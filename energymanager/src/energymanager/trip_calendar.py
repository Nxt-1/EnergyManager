"""Google-confirmed drives, referee generation and charging requirements."""

from __future__ import annotations

import asyncio
import hmac
import secrets
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from hashlib import sha256
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import aiohttp

from .calendar_oauth import AuthorizedCalendar, CalendarOAuth
from .domain import Goal, instant
from .google_calendar import CalendarError, GoogleCalendarClient, SupersededCalendarRequest, calendar_request_guard
from .referee_calendar import DETAIL_ROLES, SOURCE_WINDOW, referee_events
from .routing import GoogleRoutesClient, Location, RouteLeg, RoutingUnavailable, home_coordinates
from .trip_editor import default_title, edit_drive
from .trip_events import drive_id, event_update, google_event, read_drive
from .trip_places import TripPlaces
from .trip_recurrence import parse_google_rule

if TYPE_CHECKING:
    from .service import Application


CALENDAR_ERRORS = (CalendarError, aiohttp.ClientError, TimeoutError, ValueError, KeyError, TypeError, OverflowError)
MATCH_LIFETIME = timedelta(hours=3)
ROUTE_ERRORS = (RoutingUnavailable, ValueError, aiohttp.ClientError, TimeoutError, OverflowError)


def route_issue(exc: Exception, leg: str, stage: str) -> dict[str, Any]:
    """Only allow fixed categories and validated HTTP status across the storage and UI boundary."""
    status = None
    if isinstance(exc, RoutingUnavailable):
        code, status = exc.code, exc.http_status
    elif isinstance(exc, TimeoutError):
        code = "timeout"
    elif isinstance(exc, aiohttp.ClientError):
        code = "connection"
    else:
        code = "invalid_response"
    if code == "home_location":
        stage = "home"
    elif code == "destination":
        stage = "venue"
    elif code in ("traffic_timing", "past_departure", "past_arrival", "invalid_journey"):
        stage = "timing"
    return {"leg": leg, "stage": stage, "code": code, "http_status": status}


class TripCalendar:
    def __init__(self, app: Application) -> None:
        self.app = app
        self.data: dict[str, Any] = app.store.get("trip_calendar_v1", {})
        if channel := self.data.get("channel"):
            saved = app.store.credentials.get(app.store.channel_key, {})
            if saved.get("id") == channel.get("id") and saved.get("token"):
                channel["token"] = saved["token"]
            else:
                # After manual credential re-entry an old channel cannot authenticate.
                self.data.pop("channel")
        self.returned_through = app.store.get("trip_returned_through", self.data.get("returned_through"))
        # Keep the existing calendar selection and match history, never import an editable trip or queued edit.
        if "calendar" not in self.data:
            old_sync = app.store.get("ev_calendar_sync_v1", {})
            old_trips = app.store.get("ev_trips_v1", {})
            binding = old_trips.get("binding") if old_sync.get("connected") else None
            existing = bool(self.data or old_sync or old_trips)
            self.data = {key: self.data[key] for key in ("selected", "referee_selected", "calendar_labels", "matches")
                         if key in self.data}
            self.data.update(calendar=binding or "", drives={}, resolved={}, blocked={})
            self.reset_binding(self.data)
            if existing:
                app.store.put_states({"trip_calendar_v1": self.data, "ev_calendar_sync_v1": {}, "ev_trips_v1": {},
                                      "trip_returned_through": self.returned_through})
        self.data.setdefault("selected", [])
        self.data.setdefault("matches", {})
        self.session: aiohttp.ClientSession | None = None
        self.oauth: CalendarOAuth | None = None
        self.client: GoogleCalendarClient
        self.task: asyncio.Task[None] | None = None
        self.wake = asyncio.Event()
        self.lock = asyncio.Lock()
        self.router: GoogleRoutesClient | None = None
        self.last_sync: datetime | None = None
        self.sync_status = "synchronizing" if self.calendar else "disconnected"
        self.generation = 0
        self.force_routes = False
        self._maps_key = ""
        self.maps_revision = 0
        self.last_referee_sync: datetime | None = None
        self.referee_sync = "inactive"
        self.referee_generation = 0

    @property
    def calendar(self) -> str:
        return str(self.data["calendar"])

    @property
    def drives(self) -> dict[str, dict[str, Any]]:
        return self.data["drives"]

    @property
    def covered(self) -> bool:
        return bool(self.calendar and self.data.get("until")
                    and instant(self.data["from"]) <= self.app.now() < instant(self.data["until"]))

    @property
    def editable(self) -> bool:
        return self.covered and self.sync_status in ("synchronized", "push_unavailable_reconciling")

    @property
    def maps_key(self) -> str:
        return self._maps_key

    @maps_key.setter
    def maps_key(self, key: str) -> None:
        if key != self._maps_key:
            self.maps_revision += 1
            self._maps_key = key

    def save(self) -> None:
        self.app.store.put("trip_calendar_v1", self.app.store.calendar_state(self.data))

    def start(self) -> None:
        self.session = aiohttp.ClientSession()
        self.oauth = CalendarOAuth(self.app.store, self.session)
        self.client = AuthorizedCalendar(self.oauth)
        self.task = asyncio.create_task(self.loop())
        self.wake.set()

    async def close(self) -> None:
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        if self.session:
            await self.session.close()

    @contextmanager
    def bound(self) -> Iterator[None]:
        generation = self.generation
        guard = calendar_request_guard.set(lambda: self.generation == generation and bool(self.calendar))
        try:
            yield
        finally:
            calendar_request_guard.reset(guard)

    def unavailable(self, error: BaseException) -> None:
        auth = isinstance(error, CalendarError) and error.status in (401, 403)
        if auth and self.sync_status != "reauthorization_required":
            self.notice("calendar", self.data.get("last_read", "initial"), "reauthorization")
        self.sync_status = "reauthorization_required" if auth else "unavailable"

    def snapshot(self, calendar: str, events: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
        drives: dict[str, Any] = {}
        blocked: dict[str, Any] = {}
        for event in events:
            if event.get("status") == "cancelled":
                continue
            key = drive_id(calendar, event["id"])
            previous = self.drives.get(key) if calendar == self.calendar else None
            try:
                drives[key] = read_drive(calendar, event, previous)
            except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
                blocked[key] = {"title": str(event.get("summary") or "Google drive")[:300]}
                if previous:
                    drives[key] = previous  # Invalid edit of a present event retains the last valid route.
        return drives, blocked

    async def read_window(self, calendar: str, now: datetime) -> dict[str, Any]:
        # Preserve a still-away journey across refreshes until actual or projected return.
        start = min((
            goal.deadline for goal in self.app.goals
            if calendar == self.calendar and goal.id.startswith("drive-")
            and goal.deadline < now and (goal.return_at is None or goal.return_at > now)
        ), default=now)
        end = now + timedelta(days=7)
        events = await self.client.window(calendar, start.isoformat(), end.isoformat())
        drives, blocked = self.snapshot(calendar, events)
        resolved = self.data["resolved"] if calendar == self.calendar else {}
        return {"drives": drives, "blocked": blocked, "last_read": now.isoformat(),
                "until": end.isoformat(), "from": start.isoformat(),
                "resolved": {key: resolved[key] for key in drives if key in resolved}}

    def install(self, data: dict[str, Any]) -> None:
        self.app.store.put("trip_calendar_v1", self.app.store.calendar_state(data))
        self.data = data
        self.sync_status = "synchronized" if self.calendar else "disconnected"
        self.last_sync = self.app.now()
        for key in data["blocked"]:
            self.notice(key, "google", "invalid_endpoints")
        self.project()

    async def connect(self, calendar: str, selected: list[str], referee: list[str], labels: dict[str, str]) -> None:
        generation = self.generation
        window = await self.read_window(calendar, self.app.now())
        if self.generation != generation:
            raise SupersededCalendarRequest
        data = {**self.data, **window, "calendar": calendar, "selected": selected,
                "referee_selected": sorted(set(referee)), "calendar_labels": labels}
        if calendar != self.calendar:
            self.reset_binding(data)
        self.install(data)
        self.generation += 1
        self.referee_selection_changed()

    def reset_binding(self, data: dict[str, Any]) -> None:
        data["notices"] = {}
        if channel := data.pop("channel", None):
            data["retired_channels"] = {**data.get("retired_channels", {}), channel["id"]: channel}
        # A new calendar never inherits a pending generation, event ID or removal from the old destination.
        data["matches"] = {
            key: {**{field: match[field] for field in ("id", "source", "event", "fingerprint", "removed", "missing")
                     if field in match}, "regenerate": False, "changed": False}
            for key, match in data.get("matches", {}).items()
        }

    def disconnect(self) -> None:
        data = {**self.data, "calendar": "", "drives": {}, "resolved": {}, "blocked": {}}
        self.reset_binding(data)
        for key in ("last_read", "from", "until"):
            data.pop(key, None)
        self.install(data)
        self.generation += 1
        self.referee_sync = "inactive"
        self.referee_selection_changed()

    async def refresh(self) -> bool:
        if not self.calendar:
            return False
        self.last_sync = self.app.now()
        generation = self.generation
        try:
            with self.bound():
                window = await self.read_window(self.calendar, self.last_sync)
        except SupersededCalendarRequest:
            return False
        except CALENDAR_ERRORS as exc:
            if generation == self.generation:
                self.unavailable(exc)
            return False
        if generation != self.generation:
            return False
        self.install({**self.data, **window})
        return True


    async def view(self, start: datetime, end: datetime) -> dict[str, Any]:
        """Additional dates are display only. Viewing another week cannot change charging requirements."""
        if start >= end or end - start > timedelta(days=370):
            raise ValueError("Request at most one year of calendar events")
        series: dict[str, Any] = {}
        context: list[dict[str, Any]] = []
        extra: dict[str, Any] = {}
        blocked: dict[str, Any] = {}
        generation = self.generation
        calendar = self.calendar
        if self.editable:
            try:
                with self.bound():
                    if start < instant(self.data["from"]) or end > instant(self.data["until"]):
                        events = await self.client.window(calendar, start.isoformat(), end.isoformat())
                        extra, blocked = self.snapshot(calendar, events)
                        for key in self.drives:
                            extra.pop(key, None)
                    for drive in (*self.drives.values(), *extra.values()):
                        identity = drive.get("series")
                        if not identity or identity in series:
                            continue
                        series[identity] = {}
                        master = await self.client.get(calendar, identity)
                        try:
                            zone = master["start"].get("timeZone", self.app.policy.timezone)
                            rule = parse_google_rule(master["recurrence"], zone, master["start"]["dateTime"])
                            series[identity] = {"rule": rule, "revision": master["etag"]}
                        except (KeyError, ValueError, TypeError):
                            continue  # Non-weekly series can still be displayed and edited per occurrence.
            except CALENDAR_ERRORS as exc:
                if generation == self.generation:
                    self.unavailable(exc)
            try:
                with self.bound():
                    for source in self.data["selected"]:
                        if source == calendar:
                            continue
                        events = await self.client.window(source, start.isoformat(), end.isoformat())
                        context.extend({"id": source + ":" + item["id"], "calendar_id": source,
                                        "title": item.get("summary", "Appointment"),
                                        "start": item["start"].get("dateTime", item["start"].get("date")),
                                        "end": item["end"].get("dateTime", item["end"].get("date")), "editable": False}
                                       for item in events if item.get("status") != "cancelled")
            except CALENDAR_ERRORS:
                context.clear()
        if self.generation != generation:
            raise SupersededCalendarRequest
        return {**self.status(), "context": context, "series": series, "extra": list(extra.values()),
                "blocked_imports": {**blocked, **self.data["blocked"]}}

    def forget(self, identity: str) -> None:
        self.drives.pop(identity, None)
        self.data["blocked"].pop(identity, None)
        self.data["resolved"].pop(identity, None)

    def withdraw_series(self, master: str, cutoff: datetime) -> None:
        for key, trip in list(self.drives.items()):
            if trip.get("series") == master and instant(trip["original_start"]) >= cutoff:
                self.forget(key)

    def confirm(self, event: dict[str, Any]) -> dict[str, Any]:
        """Accept only a confirmed Google response, and never extend the last read's coverage."""
        if event.get("status") == "cancelled":
            raise ValueError("Google did not confirm the drive")
        drive = read_drive(self.calendar, event)
        key = drive["id"]
        if (instant(drive["start"]) < instant(self.data["until"])
                and instant(drive["end"]) > instant(self.data["from"])):
            self.drives[key] = drive
            self.data["blocked"].pop(key, None)
        else:
            self.forget(key)
        return drive

    async def edit(self, action: str, data: dict[str, Any], identity: str | None = None) -> dict[str, Any]:
        generation = self.generation
        async with self.lock:
            if generation != self.generation or data.get("calendar", self.calendar) != self.calendar:
                raise ValueError("The calendar changed. Reopen the drive.")
            if not self.editable:
                raise ValueError("Connect and refresh Google Calendar before editing drives.")
            with self.bound():
                try:
                    result = await edit_drive(self, action, data, identity)
                except (CalendarError, aiohttp.ClientError, TimeoutError) as exc:
                    if generation != self.generation:
                        raise SupersededCalendarRequest from None
                    if isinstance(exc, CalendarError) and exc.status in (404, 409, 410, 412):
                        self.wake.set()
                        raise ValueError("This drive changed. Refresh Google Calendar before editing.") from None
                    self.unavailable(exc)
                    raise ValueError("Change unconfirmed. Check Google Calendar before trying again.") from None
                finally:
                    if generation == self.generation:
                        self.save()
                        self.project()
                if data.get("rule") or data.get("scope") == "following" or data.get("recurring"):
                    await self.refresh()
                await self.refresh_routes(submitted=result.get("id"))
                return self.drives.get(result.get("id", ""), result)

    def referee_selection_changed(self) -> None:
        self.referee_generation += 1
        self.last_referee_sync = None
        self.wake.set()

    async def reconcile_referees(self) -> None:
        if not self.editable or not self.data.get("referee_selected"):
            self.referee_sync = "inactive"
            return
        generation = (self.referee_generation, self.generation)
        refresh_token = self.oauth.data.get("refresh_token") if self.oauth else None
        selected = set(self.data["referee_selected"]) - {self.calendar}
        if not selected:
            self.referee_sync = "inactive"
            return

        def current() -> bool:
            return (
                generation == (self.referee_generation, self.generation)
                and self.editable
                and (not self.oauth or self.oauth.data.get("refresh_token") == refresh_token)
            )

        now = self.app.now()
        self.last_referee_sync = now
        guard = calendar_request_guard.set(current)
        try:
            calendars = await self.client.calendars()
            sources = {item["id"]: item for item in calendars if item.get("accessRole") in DETAIL_ROLES}
            if not selected <= sources.keys():
                raise ValueError("Referee calendars require access to event details")
            canonical: dict[str, dict[str, Any]] = {}
            rolling: set[str] = set()
            for calendar in sorted(selected):
                events, unbounded = await referee_events(self.client, calendar, now)
                rolling.update(unbounded)
                label = sources[calendar].get("summaryOverride") or sources[calendar].get("summary")
                for event in events:
                    item = canonical.setdefault(event["key"], {**event, "source_label": label, "calendars": []})
                    item["calendars"].append(calendar)
                    item.setdefault("calendar_events", {})[calendar] = event["provider_id"]
            if not current():
                return

        except SupersededCalendarRequest:
            return
        except (CalendarError, aiohttp.ClientError, TimeoutError, ValueError, KeyError, TypeError, AttributeError):
            if current():
                self.referee_sync = "unavailable"
            return
        finally:
            calendar_request_guard.reset(guard)

        def covered(event: dict[str, Any]) -> bool:
            source_calendars = set(event.get("calendars", []))
            if not source_calendars <= selected:
                return False  # Deselecting a calendar supplies no evidence about its events.
            if source_calendars and not event.get("rolling") and event.get("uid") not in rolling:
                return True
            limit = now + SOURCE_WINDOW
            return instant(event["start"]) < limit and (
                not event.get("recurrence_id") or not source_calendars or instant(event["recurrence_id"]) < limit
            )

        for event in canonical.values():
            event["rolling"] = event["uid"] in rolling
        self.sources("referee", list(canonical.values()), True, covered=covered)
        self.referee_sync = "synchronized"

    def sources(
        self, source: str, events: list[dict[str, Any]], complete: bool,
        *, covered: Callable[[dict[str, Any]], bool] | None = None,
    ) -> None:
        matches = self.data["matches"]
        identities = {(match["event"].get("uid"), match["event"].get("recurrence_id")): key
                      for key, match in matches.items() if match["event"].get("uid")}
        known = set()
        changed = False
        for event in events:
            key = identities.get((event.get("uid"), event.get("recurrence_id"))) or sha256(f"{source}:{event['key']}".encode()).hexdigest()[:32]
            known.add(key)
            previous = self.data["matches"].get(key)
            start = instant(event["start"])
            fingerprint = sha256(f"{start.isoformat()}:{event['location']}".encode()).hexdigest()
            if previous is None or (
                instant(previous["event"]["start"]), previous["event"]["location"]
            ) != (start, event["location"]):
                changed = True
                self.data["matches"][key] = {
                    "id": key,
                    "source": source,
                    "event": event,
                    "fingerprint": fingerprint,
                    "regenerate": True,
                    "changed": previous is not None,
                    "legs": previous.get("legs", {}) if previous else {},
                    "outbound_created": bool(previous and previous.get("outbound_created")),
                    "missing": False,
                    "removed": False,
                }
            elif previous.get("missing") or previous["event"] != event:
                if previous.get("missing"):
                    previous["missing"] = False
                previous["event"] = event
                changed = True
        if complete:
            for key, item in self.data["matches"].items():
                if (
                    item["source"] == source
                    and key not in known
                    and not item.get("removed")
                    and (covered is None or covered(item["event"]))
                    and instant(item["event"]["start"]) + MATCH_LIFETIME > self.app.now()
                ):
                    if not item.get("missing"):
                        item["missing"] = True
                        changed = True
        if changed:
            self.save()
            self.wake.set()

    def expire_match(self, match: dict[str, Any]) -> bool:
        if self.app.now() < instant(match["event"]["start"]) + MATCH_LIFETIME:
            return False
        if match.get("regenerate"):
            match["regenerate"] = False
        match.pop("retry_at", None)
        return True

    async def match_action(self, identity: str, action: str) -> None:
        if not self.editable:
            raise ValueError("Refresh Google Calendar before changing a match")
        match = self.data["matches"][identity]
        if action == "regenerate":
            if self.expire_match(match):
                self.save()
                raise ValueError("Regeneration ends three hours after kickoff.")
            if match.get("missing") or match.get("removed"):
                raise ValueError("The source match is missing.")
            # Invalidate any previous attempt still awaiting a provider response.
            match = self.data["matches"][identity] = {**match, "regenerate": True}
            match.pop("retry_at", None)
            match.pop("failures", None)
        elif action == "remove":
            if not match.get("missing"):
                raise ValueError("Match is still present; delete individual drives instead")
            with self.bound():
                for leg in ("out", "back"):
                    key = self.leg_id(identity, leg)
                    event = await self.existing_event(key)
                    if event and event.get("status") != "cancelled":
                        await self.client.delete(self.calendar, event["id"], event["etag"])
                    self.forget(key)
                    self.save()
                    self.project()
            match["removed"] = True
        elif action == "retain":
            match["removed"] = True  # Dismiss confirmation, keep Google drives.
        else:
            raise ValueError("Unknown match action")
        self.save()
        self.project()
        self.wake.set()

    def leg_id(self, match: str, leg: str) -> str:
        known = self.data["matches"].get(match, {}).get("legs", {})
        return str(known.get(leg) or sha256(f"{match}:{leg}".encode()).hexdigest()[:32])

    async def existing_event(self, key: str) -> dict[str, Any] | None:
        try:
            return await self.client.get(self.calendar, "em" + key)
        except CalendarError as exc:
            if exc.status == 404:
                return None
            if exc.status == 410:
                return {"status": "cancelled"}
            raise

    async def leg(self, origin: str, destination: str, at: datetime, traffic: bool) -> RouteLeg:
        router = self.router or GoogleRoutesClient(self.maps_key, allow_requests=bool(self.maps_key))
        left: Location = origin
        right: Location = destination
        if "Home" in (origin, destination):
            if self.app.ha is None:
                raise RoutingUnavailable("Home not available", code="home_location")
            try:
                live = self.app.live_ha
                if live and live.subscription.ready:
                    zone = await live.current_state("zone.home")
                else:
                    # Calendar refresh can start before HA sends the initial live states.
                    zone = await self.app.ha.entity_state("zone.home")
                home = home_coordinates(zone)
            except (ValueError, OverflowError, TimeoutError, aiohttp.ClientError) as exc:
                raise RoutingUnavailable("Home not available", code="home_location") from exc
            if origin == "Home":
                left = home
            if destination == "Home":
                right = home
        return await router.leg(left, right, at, traffic_aware=traffic)

    async def estimate(self, drive: dict[str, Any]) -> dict[str, Any]:
        start, end = instant(drive["start"]), instant(drive["end"])
        if drive["mode"] == "distance_only":
            return {
                "start": start.isoformat(),
                "end": end.isoformat(),
                "distance_km": drive["manual_km"],
                "duration_seconds": None,
                "origin": "Home",
                "destination": "Home",
            }
        traffic = start <= self.app.now() + timedelta(days=7)
        seed = end if drive["timing"] == "arrive" else start
        route = await self.leg(drive["origin"], drive["destination"], seed, traffic)
        if drive["timing"] == "arrive":
            budget = route.duration_seconds + (60 if traffic else 0)
            start = end - timedelta(seconds=budget)
            if start <= self.app.now():
                raise RoutingUnavailable("Required departure has passed", code="past_departure")
            if traffic:
                for _ in range(2):
                    route = await self.leg(drive["origin"], drive["destination"], start, True)
                    if route.duration_seconds <= budget:
                        break
                    budget = route.duration_seconds + 60
                    start = end - timedelta(seconds=budget)
                    if start <= self.app.now():
                        raise RoutingUnavailable("Required departure has passed", code="past_departure")
                else:
                    raise RoutingUnavailable("Arrival could not be confirmed", code="traffic_timing")
        elif drive["timing"] == "depart":
            end = start + timedelta(seconds=route.duration_seconds)
        if end <= start:
            raise RoutingUnavailable(
                "Enter a return time after departure", code="invalid_journey"
            )
        city = drive.get("destination_city") or ("Home" if drive["destination"] == "Home" else "")
        warning = None
        if not city and route.destination_place_id:
            try:
                place = await self.places().details(route.destination_place_id)
                city = place["city"] or place["label"]
            except ROUTE_ERRORS as exc:
                if drive.get("source") not in self.data["matches"]:
                    raise
                warning = route_issue(exc, "outbound", "places")
        return {
            "start": start.isoformat(),
            "end": end.isoformat(),
            "distance_km": drive.get("manual_km")
            if drive.get("manual_km") is not None
            else route.distance_km,
            "duration_seconds": route.duration_seconds,
            "calculated_km": route.distance_km,
            "origin": drive["origin"],
            "destination": drive["destination"],
            "destination_city": city,
            "title": ("Drive to " + (city or drive["destination"]))[:1000],
            **({"place_warning": warning} if warning else {}),
        }

    async def generate(self, match: dict[str, Any]) -> None:
        event, match_id = match["event"], match["id"]
        start = instant(event["start"])
        outward = {
            "mode": "routed",
            "origin": "Home",
            "destination": event["location"],
            "timing": "arrive",
            "start": (start - timedelta(hours=2)).isoformat(),
            "end": (start - timedelta(hours=1)).isoformat(),
            "manual_km": None,
            "title": "Drive to " + event["location"],
            "source": match_id,
        }
        back = {
            **outward,
            "origin": event["location"],
            "destination": "Home",
            "timing": "depart",
            "title": "Drive to Home",
            "start": (start + timedelta(hours=2.5)).isoformat(),
            "end": (start + timedelta(hours=3.5)).isoformat(),
        }
        revision = self.maps_revision
        generation = self.generation
        attempted = self.app.now()

        def current() -> bool:
            return (
                self.data["matches"].get(match_id) is match
                and self.maps_revision == revision and self.generation == generation and self.editable
                and not match.get("missing")
                and not match.get("removed")
                and not self.expire_match(match)
            )

        if not current():
            return
        legs = {"out": outward, "back": back}
        if match.get("incomplete") == "back":
            # The outbound may already have departed. Verify and preserve it before fixing just the return.
            try:
                existing = await self.existing_event(self.leg_id(match_id, "out"))
                if not current():
                    return
                if existing and existing.get("status") != "cancelled":
                    self.confirm(existing)
                    del legs["out"]
            except CALENDAR_ERRORS as exc:
                if current():
                    match["regenerate"] = False
                    self.unavailable(exc)
                    self.save()
                return
        estimates = {}
        for suffix, drive in legs.items():
            leg = "outbound" if suffix == "out" else "return"
            try:
                if not event["location"].strip():
                    raise RoutingUnavailable("Missing venue", code="destination")
                if leg == "outbound" and instant(outward["end"]) <= self.app.now():
                    raise RoutingUnavailable("Required departure has passed", code="past_departure")
                estimate = await self.estimate(drive)
            except ROUTE_ERRORS as exc:
                if not current():
                    return
                failures = match.get("failures", 0) + 1
                delay = min(14400, 300 * 2 ** min(6, failures - 1))
                match.update(
                    error="Route unresolved",
                    failure=route_issue(exc, leg, "routes"),
                    last_attempt=attempted.isoformat(),
                    failures=failures,
                    retry_at=(self.app.now() + timedelta(seconds=delay)).isoformat(),
                )
                return
            if not current():
                return
            estimates[suffix] = estimate
        # Validate both routes first. Google can still accept one event and reject the other.
        match.update(last_attempt=attempted.isoformat(), regenerate=False)
        for field in ("error", "failure", "retry_at", "failures", "place_warning"):
            match.pop(field, None)
        if warning := estimates.get("out", {}).get("place_warning"):
            match["place_warning"] = warning
        for leg, drive in legs.items():
            estimate = estimates[leg]
            if not current():
                return
            try:
                key = self.leg_id(match_id, leg)
                existing = await self.existing_event(key)
                if not current():
                    return
                if existing and existing.get("status") == "cancelled":
                    # Google retains cancelled IDs. Only explicit regeneration or a changed match gets here.
                    self.forget(key)
                    key, existing = uuid4().hex, None
                drive.update({name: estimate[name] for name in ("start", "end", "title", "destination_city")
                              if name in estimate})
                drive["id"] = key
                body = event_update(drive, existing) if existing else google_event(drive)
                if leg == "out" and not existing and not match.get("outbound_created"):
                    body["reminders"] = {"useDefault": False, "overrides": [{"method": "popup", "minutes": 15}]}
                match.setdefault("legs", {})[leg] = key
                match["incomplete"] = leg
                self.save()
                saved = await self.client.write(self.calendar, body, existing["etag"] if existing else None)
                if not current():
                    return
                confirmed = self.confirm(saved)
                if leg == "out":
                    match["outbound_created"] = True
                    match["incomplete"] = "back"
                else:
                    match.pop("incomplete", None)
                if key in self.drives:
                    self.remember_route(confirmed, estimate)
                self.save()
                self.project()
            except CALENDAR_ERRORS as exc:
                if current():
                    match["incomplete"] = leg
                    if isinstance(exc, CalendarError) and exc.status in (401, 403):
                        self.unavailable(exc)
                    self.save()
                return
        if match["changed"]:
            self.notice(match["id"], match["fingerprint"], "match_changed")
        self.save()

    async def refresh_routes(self, *, submitted: str | None = None) -> None:
        if not self.editable:
            self.project()
            return
        generation = self.generation
        force_routes, self.force_routes = self.force_routes, False
        paired: set[str] = set()
        for match in list(self.data["matches"].values()):
            if self.expire_match(match) or not match.get("regenerate"):
                continue
            if match.get("removed") or match.get("missing"):
                continue
            paired.add(match["id"])
            if match.get("retry_at") and instant(match["retry_at"]) > self.app.now() and not force_routes:
                continue
            with self.bound():
                await self.generate(match)
            if self.generation != generation:
                return
        for key, drive in list(self.drives.items()):
            old = self.data["resolved"].get(key, {})
            if key in self.data["blocked"] or drive.get("source") in paired:
                continue
            anchor = drive["end"] if drive["timing"] == "arrive" else drive["start"]
            underway = (
                old.get("revision") == drive["revision"]
                and old.get("start")
                and instant(old["start"]) <= self.app.now()
            )
            if instant(anchor) <= self.app.now() or underway:
                continue
            if (
                not old.get("error")
                and old.get("revision") == drive["revision"]
                and self.app.now() - instant(old["checked_at"]) < timedelta(hours=4)
                and not force_routes
            ):
                continue
            revision = drive["revision"]
            if (
                old.get("attempt_revision") == revision
                and old.get("retry_at")
                and instant(old["retry_at"]) > self.app.now()
                and not force_routes
            ):
                continue
            maps_revision = self.maps_revision
            try:
                estimate = await self.estimate(drive)
            except ROUTE_ERRORS:
                if self.drives.get(key) is not drive or generation != self.generation or self.maps_revision != maps_revision:
                    continue
                failures = old.get("failures", 0) + 1 if old.get("attempt_revision") == revision else 1
                delay = min(14400, 300 * 2 ** min(6, failures - 1))
                self.data["resolved"][key] = {
                    **old,
                    "error": "Route needs correction or Maps is unavailable",
                    "attempt_revision": revision,
                    "failures": failures,
                    "retry_at": (self.app.now() + timedelta(seconds=delay)).isoformat(),
                }
                self.notice(key, revision, "invalid_endpoints")
                continue
            if self.drives.get(key) is not drive or generation != self.generation or self.maps_revision != maps_revision:
                continue
            # Reading an existing calendar must not rewrite its events. Only an explicit edit or
            # later automatic routing refinement can update calculated times and generated names.
            if not old and not (submitted and submitted in (key, drive.get("series"))):
                estimate.update(start=drive["start"], end=drive["end"])
                self.remember_route(drive, estimate)
                continue
            fields = ["start", "end"]
            if drive.get("edit_revision") and drive["title"] == default_title(drive):
                fields.extend(("title", "destination_city"))
            changes = {field: estimate[field] for field in fields
                       if estimate.get(field) and estimate[field] != drive.get(field)}
            if changes:
                try:
                    with self.bound():
                        patch: dict[str, Any] = {"id": drive["event_id"]}
                        for field in ("start", "end"):
                            if field in changes:
                                patch[field] = {"dateTime": changes[field]}
                        if "title" in changes:
                            patch["summary"] = changes["title"]
                        if "destination_city" in changes:
                            patch["extendedProperties"] = {"private": {"em_destination_city": changes["destination_city"]}}
                        event = await self.client.write(self.calendar, patch, revision)
                    if generation != self.generation:
                        return
                    drive = self.confirm(event)
                except CALENDAR_ERRORS as exc:
                    if generation == self.generation:
                        self.unavailable(exc)
                    break
            if key in self.drives:
                self.remember_route(drive, estimate)
        self.save()
        self.project()

    def remember_route(self, drive: dict[str, Any], estimate: dict[str, Any]) -> None:
        key, revision = drive["id"], drive["revision"]
        old = self.data["resolved"].get(key, {})
        duration = estimate["duration_seconds"]
        warning = (
            drive["timing"] == "fixed"
            and duration is not None
            and (duration - (instant(drive["end"]) - instant(drive["start"])).total_seconds() > 600)
        )
        self.data["resolved"][key] = {
            **estimate,
            "revision": drive["revision"],
            "planning_revision": (
                old.get("planning_revision", 0) + 1
                if any(
                    old.get(field) != estimate.get(field)
                    for field in ("start", "end", "distance_km", "destination")
                )
                else old.get("planning_revision", 1)
            ),
            "title": drive["title"],
            "warning": warning,
            "checked_at": self.app.now().isoformat(),
        }
        if warning:
            self.notice(key, drive.get("edit_revision", revision), "duration")
        source = drive.get("source")
        if source and source in self.data["matches"] and key == self.leg_id(source, "out"):
            self.data["matches"][source].pop("place_warning", None)

    def project(self, *, restoring: bool = False) -> None:
        covered = self.covered
        checked = [
            (key, drive, self.data["resolved"][key])
            for key, drive in self.drives.items()
            if covered and self.data["resolved"].get(key, {}).get("distance_km") is not None
        ]
        checked.sort(key=lambda item: instant(item[2]["start"]))
        now, observed = self.app.now(), self.app.observation
        if (
            covered and not restoring and observed.connected
            and observed.ev_state_known
            and observed.quality not in ("unknown", "stale", "settling")
            and 0 <= (now - observed.at).total_seconds() <= self.app.policy.measurement_max_age_seconds
        ):
            stamp = observed.at.isoformat()
            if stamp != self.returned_through:
                self.app.store.put("trip_returned_through", stamp)
                self.returned_through = stamp
        goals = []
        for key, drive, route in checked:
            start = instant(route["start"])
            home_return = next(
                (
                    instant(other[2]["end"])
                    for other in checked
                    if instant(other[2]["start"]) >= start and other[2]["destination"] == "Home"
                ),
                None,
            )
            if (
                (self.returned_through and start < instant(self.returned_through))
                or home_return
                and home_return <= now
            ):
                continue
            goals.append(
                Goal(
                    "drive-" + key,
                    route.get("title", drive["title"]),
                    start,
                    kind="trip",
                    revision=route["planning_revision"],
                    distance_km=route["distance_km"],
                    return_at=home_return,
                )
            )
        preserved = tuple(goal for goal in self.app.goals if not goal.id.startswith("drive-"))
        updated = preserved + tuple(goals)
        if restoring:
            self.app.goals = updated
        elif updated != self.app.goals:
            previous = {goal.id: goal for goal in self.app.goals}
            current = {goal.id: goal for goal in updated}
            self.app.goals = updated
            self.app.changed("drive_projection_changed", ev=True)
            for key in previous.keys() | current.keys():
                if previous.get(key) != current.get(key):
                    self.app.clear_goal_issues(key)

    def notice(self, identity: str, revision: int | str, kind: str) -> bool:
        """Claim one durable notification intent per edit, before asynchronous delivery."""
        key = f"{identity}:{revision}:{kind}"
        if key in self.data["notices"]:
            return False
        self.data["notices"][key] = {
            "trip": identity,
            "revision": revision,
            "kind": kind,
            "delivered": False,
        }
        self.save()
        return True

    def notice_active(self, key: str) -> bool:
        notice = self.data["notices"].get(key)
        if not notice or notice.get("dismissed"):
            return False
        identity = notice["trip"]
        route = self.data["resolved"].get(identity, {})
        return bool(
            notice["kind"] == "match_changed"
            or notice["kind"] == "calendar_setup"
            and self.sync_status == "push_unavailable_reconciling"
            or notice["kind"] == "reauthorization"
            and self.sync_status == "reauthorization_required"
            or notice["kind"] == "invalid_endpoints"
            and (route.get("error") or identity in self.data["blocked"])
            or notice["kind"] == "duration"
            and route.get("warning")
        )

    def queue_notices(self) -> None:
        messages = {
            "duration": "A drive's calculated travel time exceeds its allotted duration by more than 10 minutes.",
            "invalid_endpoints": "A drive needs correction. Open the EV trip calendar; last valid planning data is retained.",
            "match_changed": "A referee match changed time or location. Both drives were regenerated.",
            "reauthorization": "Google Calendar authorization needs attention. Reconnect in the EV trip calendar.",
            "calendar_setup": "Google Calendar push setup was rejected. Check the webhook URL and reverse proxy; periodic synchronization continues.",
        }
        for key, notice in self.data["notices"].items():
            if not notice["delivered"] and self.notice_active(key):
                self.app.notifications.enqueue("drive:" + key, {
                    "kind": notice["kind"], "message": messages[notice["kind"]]
                })

    async def loop(self) -> None:
        while True:
            try:
                await asyncio.wait_for(self.wake.wait(), timeout=60)
            except TimeoutError:
                pass
            triggered = self.wake.is_set()
            self.wake.clear()
            if not self.calendar:
                continue
            async with self.lock:
                try:
                    now = self.app.now()
                    if triggered or self.last_sync is None or now - self.last_sync >= timedelta(minutes=5):
                        if await self.refresh():
                            await self.watch_calendar()
                    if self.last_referee_sync is None or now - self.last_referee_sync >= timedelta(minutes=5) or self.force_routes:
                        await self.reconcile_referees()
                    await self.refresh_routes()
                except SupersededCalendarRequest:
                    continue
                self.queue_notices()

    async def watch_calendar(self) -> None:
        if not self.oauth or not self.oauth.data.get("webhook_uri"):
            return
        try:
            await self.renew_channel(self.oauth.data["webhook_uri"], self.app.now())
        except CALENDAR_ERRORS as exc:
            self.sync_status = "push_unavailable_reconciling"
            if isinstance(exc, CalendarError) and exc.status in (400, 403, 404):
                setup = sha256(self.oauth.data["webhook_uri"].encode()).hexdigest()[:16]
                self.notice("calendar", setup, "calendar_setup")

    async def renew_channel(self, webhook: str, now: datetime) -> None:
        if not self.calendar:
            return
        with self.bound():
            channel = self.data.get("channel")
            retired = self.data.setdefault("retired_channels", {})
            if not channel or int(channel.get("expiration", 0)) <= (now.timestamp() + 3600) * 1000:
                request = {
                    "id": uuid4().hex,
                    "type": "web_hook",
                    "address": webhook,
                    "token": secrets.token_urlsafe(32),
                    "expiration": int((now.timestamp() + 86400) * 1000),
                }
                created = await self.client.watch(self.calendar, request)
                if created.get("id") != request["id"] or not created.get("resourceId"):
                    raise ValueError("Google did not confirm the push channel")
                self.data["channel"] = {**created, "token": request["token"]}
                if channel:
                    retired[channel["id"]] = channel
                self.save()
            for identity, old in list(retired.items()):
                try:
                    if int(old.get("expiration", 0)) > now.timestamp() * 1000:
                        await self.client.stop(identity, old["resourceId"])
                except (CalendarError, aiohttp.ClientError, TimeoutError) as exc:
                    if not isinstance(exc, CalendarError) or exc.status not in (404, 410):
                        continue
                retired.pop(identity)
                self.save()

    def webhook(self, headers: dict[str, str]) -> bool:
        normalized = {key.lower(): value for key, value in headers.items()}
        channel = self.data.get("channel", {})
        if not self.calendar or not channel:
            return False
        for header, key in (
            ("X-Goog-Channel-ID", "id"),
            ("X-Goog-Resource-ID", "resourceId"),
            ("X-Goog-Channel-Token", "token"),
        ):
            expected, actual = channel.get(key, ""), normalized.get(header.lower(), "")
            if not expected or not hmac.compare_digest(expected, actual):
                return False
        self.wake.set()
        return True

    def match_status(self, match: dict[str, Any], goal_ids: set[str]) -> dict[str, Any]:
        result = match.copy()
        result["expired"] = self.expire_match(result)
        cutoff = instant(match["event"]["start"]) + MATCH_LIFETIME
        result["queued"] = bool(
            result.get("regenerate") and not result.get("retry_at")
            and not result.get("removed") and not result.get("missing")
        )
        if result.get("retry_at") and (
            instant(result["retry_at"]) >= cutoff or result.get("removed") or result.get("missing")
        ):
            result.pop("retry_at")
        identity = match["id"]
        # A routine route refresh can recover the optional name independently.
        outward = self.data["resolved"].get(self.leg_id(identity, "out"), {})
        if not result.get("regenerate") and not result.get("error") and outward.get("place_warning"):
            result["place_warning"] = outward["place_warning"]
        result["projected_legs"] = [
            leg for leg, suffix in (("outbound", "out"), ("return", "back"))
            if "drive-" + self.leg_id(identity, suffix) in goal_ids
        ]
        return result

    def status(self) -> dict[str, Any]:
        goal_ids = {goal.id for goal in self.app.goals}
        notices = [{"key": key, **notice} for key, notice in self.data["notices"].items()
                   if self.notice_active(key)]
        return {
            "calendar_labels": self.data.get("calendar_labels", {}),
            "blocked_imports": self.data["blocked"],
            "trips": list(self.drives.values()),
            "resolved": self.data["resolved"],
            "matches": [self.match_status(match, goal_ids) for match in self.data["matches"].values()]
                       if self.calendar else [],
            "notices": notices,
            "sync": self.sync_status,
            "editable": self.editable,
            "last_read": self.data.get("last_read"),
            "until": self.data.get("until"),
            "calendar": self.calendar,
            "selected": self.data["selected"],
            "referee_selected": self.data.get("referee_selected", []),
            "referee_sync": self.referee_sync,
            "oauth": self.oauth.status() if self.oauth else {"configured": False, "authorized": False},
        }

    def places(self) -> TripPlaces:
        if not self.session:
            raise ValueError("Calendar service is starting")
        return TripPlaces(self.session, self.maps_key)
