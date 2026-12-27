"""Local-drive application owner, route projection, referee generation and sync lifecycle."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable
from copy import deepcopy
from datetime import datetime, timedelta
from hashlib import sha256
from typing import TYPE_CHECKING, Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import aiohttp

from .calendar_oauth import AuthorizedCalendar, CalendarOAuth
from .domain import Goal, instant
from .google_calendar import CalendarError, SupersededCalendarRequest, calendar_request_guard
from .referee_calendar import DETAIL_ROLES, SOURCE_WINDOW, legacy_occurrences, referee_events
from .routing import GoogleRoutesClient, Location, RouteLeg, RoutingUnavailable, home_coordinates
from .trip_events import validate_drive
from .trip_places import TripPlaces
from .trip_recurrence import google_rule, occurrences, weekly_rule
from .trip_store import TripStore
from .trip_sync import TripSync

if TYPE_CHECKING:
    from .service import Application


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
        self.trips = TripStore(app.store)
        self.data = app.store.get(
            "trip_calendar_v1",
            {"enabled": False, "series": {}, "matches": {}, "resolved": {}, "context": [], "selected": []},
        )
        self.returned_through = app.store.get("trip_returned_through", self.data.get("returned_through"))
        self.session: aiohttp.ClientSession | None = None
        self.oauth: CalendarOAuth | None = None
        self.sync: TripSync | None = None
        self.task: asyncio.Task[None] | None = None
        self.wake = asyncio.Event()
        self.lock = asyncio.Lock()
        self.router: GoogleRoutesClient | None = None
        self.last_sync: datetime | None = None
        self.force_routes = False
        self._maps_key = ""
        self.maps_revision = 0
        self.last_referee_sync: datetime | None = None
        self.referee_sync = "inactive"
        self.referee_generation = 0

    @property
    def maps_key(self) -> str:
        return self._maps_key

    @maps_key.setter
    def maps_key(self, key: str) -> None:
        if key != self._maps_key:
            self.maps_revision += 1
            self._maps_key = key

    def save(self) -> None:
        self.app.store.put("trip_calendar_v1", self.data)

    def start(self) -> None:
        self.session = aiohttp.ClientSession()
        self.oauth = CalendarOAuth(self.app.store, self.session)
        self.sync = TripSync(self.trips, AuthorizedCalendar(self.oauth))
        # One wakeup source handles both verified push notices and local mutations.
        self.sync.wake = self.wake
        self.task = asyncio.create_task(self.loop())
        self.wake.set()

    async def close(self) -> None:
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        if self.session:
            await self.session.close()

    def enable(self) -> None:
        self.data["enabled"] = True
        self.save()
        self.wake.set()

    def upsert(self, data: dict[str, Any], identity: str | None = None) -> dict[str, Any]:
        original = self.trips.state["trips"].get(identity) if identity else None
        if identity and original is None:
            raise ValueError("Unknown drive")
        expected = data.get("revision")
        if original and expected != original["revision"]:
            raise ValueError("This drive changed; reopen it before saving")
        mutable = {
            "mode",
            "origin",
            "destination",
            "origin_city",
            "destination_city",
            "timing",
            "start",
            "end",
            "manual_km",
            "rule",
            "scope",
            "revision",
        }
        data = {**(original or {}), **{key: value for key, value in data.items() if key in mutable}}
        data["title"] = (
            f"Drive · {data.get('manual_km')} km"
            if data.get("mode") == "distance_only"
            else "Drive to " + (data.get("destination_city") or data.get("destination") or "destination")
        )
        validate_drive(data)
        if data["mode"] == "routed" and data["origin"] == data["destination"] and data["timing"] != "fixed":
            raise ValueError("This trip starts and ends at the same place. Enter departure and return times.")
        if data.get("rule") and (not original or data.get("scope") == "following"):
            rule = weekly_rule(data["rule"])
            series_id = data.get("series") or uuid4().hex
            trial = {
                "id": series_id,
                "start": data["start"],
                "end": data["end"],
                "timezone": self.app.policy.timezone,
                "rule": rule,
                "template": {},
            }
            candidates = occurrences(
                trial, instant(data["start"]), instant(data["start"]) + timedelta(weeks=rule["weeks"] + 1)
            )
            if not candidates:
                raise ValueError("No recurrence occurs before the selected end date")
            data.update(start=candidates[0]["start"], end=candidates[0]["end"])
            if original and data.get("scope") == "following":
                if instant(original["start"]) <= self.app.now():
                    raise ValueError("Select a future occurrence; past drives remain unchanged")
                master = self.data["series"][original["series"]]
                master["cutoff"] = original["occurrence"]
                self.publish_master(master)
                for key, trip in list(self.trips.state["trips"].items()):
                    if (
                        trip.get("series") == original["series"]
                        and trip["occurrence"] >= original["occurrence"]
                        and instant(trip["start"]) > self.app.now()
                    ):
                        self.trips.delete(key, self.app.now())
                        self.trips.acknowledge(key, self.trips.state["trips"][key]["revision"])
                series_id = uuid4().hex
            master = {
                "id": series_id,
                "start": data["start"],
                "end": data["end"],
                "timezone": self.app.policy.timezone,
                "rule": rule,
                "template": {
                    key: value
                    for key, value in data.items()
                    if key not in ("id", "series", "occurrence", "rule", "scope", "revision")
                },
            }
            validate_drive(data)
            self.data["series"][series_id] = master
            self.publish_master(master)
            self.save()
            self.expand(self.app.now(), self.app.now() + timedelta(days=7))
            self.enable()
            return master
        data.pop("rule", None)
        data.pop("scope", None)
        if original and original.get("series"):
            data["exception"] = True
        result = self.trips.edit(data, self.app.now(), identity=identity)
        self.enable()
        return result

    def delete(self, identity: str, scope: str = "occurrence") -> None:
        original = self.trips.state["trips"][identity]
        if scope == "following" and original.get("series"):
            if instant(original["start"]) <= self.app.now():
                raise ValueError("Select a future occurrence; past drives remain unchanged")
            self.data["series"][original["series"]]["cutoff"] = original["occurrence"]
            self.publish_master(self.data["series"][original["series"]])
            for key, trip in list(self.trips.state["trips"].items()):
                if (
                    trip.get("series") == original["series"]
                    and trip["occurrence"] >= original["occurrence"]
                    and instant(trip["start"]) > self.app.now()
                ):
                    self.trips.delete(key, self.app.now())
                    self.trips.acknowledge(key, self.trips.state["trips"][key]["revision"])
        else:
            self.trips.delete(identity, self.app.now())
        self.save()
        self.project()
        self.wake.set()

    def reverse(self, identity: str, before: bool, recurring: bool) -> dict[str, Any]:
        original = self.trips.state["trips"][identity]
        duration = instant(original["end"]) - instant(original["start"])
        start = instant(original["start"]) - duration if before else instant(original["end"])
        data = {
            key: value
            for key, value in original.items()
            if key not in ("id", "revision", "series", "occurrence", "source", "deleted", "source_change")
        }
        data.update(
            origin=original.get("destination"),
            destination=original.get("origin"),
            destination_city=original.get("origin_city", ""),
            start=start.isoformat(),
            end=(start + duration).isoformat(),
            timing="fixed",
        )
        if recurring and original.get("series"):
            data["rule"] = deepcopy(self.data["series"][original["series"]]["rule"])
            zone = ZoneInfo(self.app.policy.timezone)
            shift = (start.astimezone(zone).date() - instant(original["start"]).astimezone(zone).date()).days
            data["rule"]["weekdays"] = [(day + shift) % 7 for day in data["rule"]["weekdays"]]
            if shift % 7:
                data["rule"]["week_start"] = (data["rule"].get("week_start", 0) + shift) % 7
            if data["rule"].get("until"):
                data["rule"]["until"] = (
                    datetime.fromisoformat(data["rule"]["until"]).date() + timedelta(days=shift)
                ).isoformat()
        return self.upsert(data)

    def expand(self, start: datetime, end: datetime) -> None:
        if end - start > timedelta(days=370) or end <= start:
            raise ValueError("Request at most one year of calendar occurrences")
        for master in self.data["series"].values():
            for item in occurrences(master, start, end):
                if item["id"] not in self.trips.state["trips"]:
                    self.trips.edit(item, self.app.now(), identity=item["id"], actor="automatic")
                    # Native RRULE represents untouched occurrences remotely. Only
                    # actual edits and route-derived exceptions need an instance write.
                    self.trips.acknowledge(item["id"], self.trips.state["trips"][item["id"]]["revision"])

    def publish_master(self, master: dict[str, Any]) -> None:
        if (
            master.get("cutoff")
            and master["cutoff"]
            <= instant(master["start"]).astimezone(ZoneInfo(master["timezone"])).date().isoformat()
        ):
            self.trips.delete(master["id"], self.app.now())
            master["master_revision"] = self.trips.state["trips"][master["id"]]["revision"]
            return
        trip = self.trips.edit(
            {
                **master["template"],
                "series_master": True,
                "rule": master["rule"],
                "timezone": master["timezone"],
                "recurrence": google_rule(master),
                "start": master["start"],
                "end": master["end"],
            },
            self.app.now(),
            identity=master["id"],
        )
        master["master_revision"] = trip["revision"]

    def adopt_series(self) -> None:
        for key, trip in list(self.trips.state["trips"].items()):
            if not trip.get("series_master"):
                continue
            old = self.data["series"].get(key)
            if old and old.get("master_revision") == trip["revision"]:
                continue
            if trip["deleted"]:
                if old:
                    old["cutoff"] = self.app.now().astimezone(ZoneInfo(old["timezone"])).date().isoformat()
                    old["master_revision"] = trip["revision"]
                for identity, child in list(self.trips.state["trips"].items()):
                    if child.get("series") == key and instant(child["start"]) > self.app.now():
                        self.trips.delete(identity, self.app.now())
                continue
            master = {
                "id": key,
                "start": trip["start"],
                "end": trip["end"],
                "rule": trip["rule"],
                "timezone": trip["timezone"],
                "master_revision": trip["revision"],
                "template": {
                    name: value
                    for name, value in trip.items()
                    if name not in ("id", "revision", "series_master", "recurrence", "rule", "timezone")
                },
            }
            self.data["series"][key] = master
            for identity, child in list(self.trips.state["trips"].items()):
                if child.get("series") != key or instant(child["start"]) <= self.app.now():
                    continue
                if child.get("exception") and instant(child["edited_at"]) > instant(trip["edited_at"]):
                    continue
                day = datetime.fromisoformat(child["occurrence"]).replace(tzinfo=ZoneInfo(master["timezone"]))
                expected = occurrences(master, day, day + timedelta(days=1))
                if not expected:
                    self.trips.delete(identity, self.app.now())
                elif not child["deleted"]:
                    self.trips.edit(expected[0], instant(trip["edited_at"]), identity=identity)
                self.trips.acknowledge(identity, self.trips.state["trips"][identity]["revision"])
            # Historical occurrences retain their recorded wall date and contents.
            for child in occurrences(master, self.app.now(), self.app.now() + timedelta(days=7)):
                previous = self.trips.state["trips"].get(child["id"])
                if previous is None:
                    self.trips.edit(child, self.app.now(), identity=child["id"], actor="automatic")
                    self.trips.acknowledge(child["id"], self.trips.state["trips"][child["id"]]["revision"])
            self.save()

    def referee_selection_changed(self) -> None:
        self.referee_generation += 1
        self.last_referee_sync = None
        self.wake.set()

    async def reconcile_referees(self) -> None:
        if not self.sync or not self.sync.state["connected"] or not self.data.get("referee_selected"):
            self.referee_sync = "inactive"
            return
        sync = self.sync
        generation = (self.referee_generation, sync.generation)
        refresh_token = self.oauth.data.get("refresh_token") if self.oauth else None
        selected = set(self.data["referee_selected"]) - {self.trips.state["binding"]}
        if not selected:
            self.referee_sync = "inactive"
            return

        def current() -> bool:
            return (
                generation == (self.referee_generation, sync.generation)
                and sync.state["connected"]
                and (not self.oauth or self.oauth.data.get("refresh_token") == refresh_token)
            )

        now = self.app.now()
        self.last_referee_sync = now
        guard = calendar_request_guard.set(current)
        try:
            calendars = await sync.client.calendars()
            sources = {item["id"]: item for item in calendars if item.get("accessRole") in DETAIL_ROLES}
            if not selected <= sources.keys():
                raise ValueError("Referee calendars require access to event details")
            canonical: dict[str, dict[str, Any]] = {}
            rolling: set[str] = set()
            for calendar in sorted(selected):
                events, unbounded = await referee_events(sync.client, calendar, now)
                rolling.update(unbounded)
                label = sources[calendar].get("summaryOverride") or sources[calendar].get("summary")
                for event in events:
                    item = canonical.setdefault(event["key"], {**event, "source_label": label, "calendars": []})
                    item["calendars"].append(calendar)
                    item.setdefault("calendar_events", {})[calendar] = event["provider_id"]
            if not current():
                return
            self.adopt_referee_identities(canonical.values())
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

    def adopt_referee_identities(self, events: Iterable[dict[str, Any]]) -> None:
        # Legacy feed IDs also identify provisional or routed goals that predate the trip store.
        legacy: dict[str, list[tuple[dict[str, Any], str]]] = {}
        for feed, cached in self.app.store.get("calendar_cache", {}).items():
            for event in cached.get("events", []):
                goal_id = "calendar-" + sha256(f"{feed}:{event['key']}".encode()).hexdigest()[:32]
                legacy.setdefault(event["uid"], []).append((event, goal_id))
        known: dict[str, list[tuple[dict[str, Any], str]]] = {}
        for identity, match in self.data["matches"].items():
            event = match["event"]
            if match["source"] == "referee" and event.get("uid"):
                known.setdefault(event["uid"], []).append((event, identity))

        for event in events:
            uid = event["uid"]
            occurrence = event["recurrence_id"]
            zones = {event.get("timezone") or self.app.policy.timezone}

            def corresponds(old: dict[str, Any]) -> bool:
                raw = old.get("recurrence_id", "")
                if raw == occurrence:
                    return True
                try:
                    return occurrence in legacy_occurrences(raw, zones)
                except (ValueError, KeyError):
                    return False

            adopted = [(saved, identity) for saved, identity in known.get(uid, []) if corresponds(saved)]
            if adopted:
                # The canonical Google identity takes precedence once it has been adopted.
                previous, identity = min(adopted, key=lambda pair: (not pair[0].get("calendars"), pair[1]))
                event["match_id"] = identity
                event["legacy_ids"] = previous.get("legacy_ids", ["calendar-" + identity])
            event["legacy_ids"] = sorted(set(event.get("legacy_ids", [])) | {
                identity for saved, identity in legacy.get(uid, []) if corresponds(saved)
            })

    def sources(
        self, source: str, events: list[dict[str, Any]], complete: bool,
        *, covered: Callable[[dict[str, Any]], bool] | None = None,
    ) -> None:
        known = set()
        changed = False
        for event in events:
            key = event.get("match_id") or sha256(f"{source}:{event['key']}".encode()).hexdigest()[:32]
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
            # A skipped generation must not supersede a legacy planning goal.
            match.update(regenerate=False, expired_unresolved=True)
        match.pop("retry_at", None)
        return True

    def match_action(self, identity: str, action: str) -> None:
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
            for leg in ("out", "back"):
                key = self.leg_id(identity, leg)
                if key in self.trips.state["trips"]:
                    self.trips.delete(key, self.app.now())
            match["removed"] = True
        elif action == "retain":
            match["removed"] = True  # Dismiss confirmation, retain local drives.
        else:
            raise ValueError("Unknown match action")
        self.save()
        self.project()
        self.wake.set()

    @staticmethod
    def leg_id(match: str, leg: str) -> str:
        return sha256(f"{match}:{leg}".encode()).hexdigest()[:32]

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
        event, key = match["event"], match["id"]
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
            "source": key,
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
        attempted = self.app.now()

        def current() -> bool:
            return (
                self.data["matches"].get(key) is match
                and self.maps_revision == revision
                and not match.get("missing")
                and not match.get("removed")
                and not self.expire_match(match)
            )

        if not current():
            return
        estimates = []
        for leg, drive in (("outbound", outward), ("return", back)):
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
            estimates.append(estimate)
        # Both routes must be checked before replacing either last-good drive.
        staged = TripStore(self.app.store)
        staged.state = deepcopy(self.trips.state)
        staged.defer_writes = True
        resolved = self.data["resolved"].copy()
        updated = {**match, "regenerate": False, "last_attempt": attempted.isoformat()}
        for field in ("error", "failure", "retry_at", "failures"):
            updated.pop(field, None)
        if estimates[0].get("place_warning"):
            previous = staged.state["trips"].get(self.leg_id(key, "out"), {})
            if previous.get("destination") == outward["destination"] and previous.get("destination_city"):
                estimates[0].update(
                    destination_city=previous["destination_city"],
                    title=("Drive to " + previous["destination_city"])[:1000],
                )
        for leg, drive, estimate in zip(("out", "back"), (outward, back), estimates, strict=True):
            identity = self.leg_id(key, leg)
            # First export can follow several offline revisions. Existing drives never opt in.
            if match["source"] == "referee" and leg == "out" and identity not in staged.state["trips"]:
                staged.state.setdefault("pending_departure_reminders", {})[identity] = 15
            drive.update(
                {
                    field: estimate[field]
                    for field in ("start", "end", "title", "destination_city")
                    if field in estimate
                }
            )
            trip = staged.edit(
                drive, self.app.now(), identity=identity, actor="automatic", source_change=True
            )
            resolved[identity] = {
                **estimate,
                "revision": trip["revision"],
                "checked_at": self.app.now().isoformat(),
            }
        if match["changed"]:
            staged.notice(key, match["fingerprint"], "match_changed")
        matches = {**self.data["matches"], key: updated}
        data = {**self.data, "resolved": resolved, "matches": matches}
        self.app.store.put_states({"ev_trips_v1": staged.state, "trip_calendar_v1": data})
        self.trips.state = staged.state
        self.data = data

    async def refresh_routes(self) -> None:
        force_routes, self.force_routes = self.force_routes, False
        paired = set()
        for match in list(self.data["matches"].values()):
            if self.expire_match(match) or not match.get("regenerate"):
                continue
            if match.get("removed") or match.get("missing"):
                continue
            # A forced refresh must not also republish either leg independently.
            paired.add(match["id"])
            if match.get("retry_at") and instant(match["retry_at"]) > self.app.now() and not force_routes:
                continue
            await self.generate(match)
        for key, drive in list(self.trips.state["trips"].items()):
            old = self.data["resolved"].get(key, {})
            if drive.get("source") in paired and (
                drive["actor"] == "automatic" or old.get("revision") == drive["revision"]
            ):
                continue
            anchor = drive["end"] if drive["timing"] == "arrive" else drive["start"]
            underway = (
                old.get("revision") == drive["revision"]
                and old.get("start")
                and instant(old["start"]) <= self.app.now()
            )
            if (
                drive["deleted"]
                or drive.get("series_master")
                or instant(anchor) <= self.app.now()
                or underway
            ):
                continue
            if (
                not old.get("error")
                and old.get("revision") == drive["revision"]
                and (
                    instant(drive["start"]) > self.app.now() + timedelta(days=7)
                    or self.app.now() - instant(old["checked_at"]) < timedelta(hours=4)
                )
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
                if self.trips.state["trips"][key]["revision"] != revision or self.maps_revision != maps_revision:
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
                self.trips.notice(key, revision, "invalid_endpoints")
                continue
            if self.trips.state["trips"][key]["revision"] != revision or self.maps_revision != maps_revision:
                continue
            changed = {
                field: estimate[field]
                for field in ("start", "end", "title", "destination_city")
                if field in estimate
                and estimate[field] != drive.get(field)
                and (field != "destination_city" or estimate[field])
            }
            if changed:
                drive.update(**changed, revision=revision + 1)
                self.trips.state["pending"][key] = drive["revision"]
                self.trips.save()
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
                self.trips.notice(key, drive.get("edit_revision", revision), "duration")
        self.save()
        self.project()

    def project(self) -> None:
        if not self.data["enabled"]:
            return
        checked = [
            (key, drive, self.data["resolved"].get(key, {}))
            for key, drive in self.trips.state["trips"].items()
            if not drive["deleted"]
            and not drive.get("series_master")
            and self.data["resolved"].get(key, {}).get("distance_km") is not None
        ]
        checked.sort(key=lambda item: instant(item[2]["start"]))
        now, observed = self.app.now(), self.app.observation
        if (
            observed.connected
            and observed.ev_state_known
            and observed.quality not in ("unknown", "stale", "settling")
            and (now - observed.at).total_seconds() <= self.app.policy.measurement_max_age_seconds
        ):
            stamp = observed.at.isoformat()
            if stamp != self.returned_through:
                self.app.store.put("trip_returned_through", stamp)
                self.returned_through = stamp
                self.data.pop("returned_through", None)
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
            actual_return = (
                observed.connected
                and observed.ev_state_known
                and observed.at > start
                and (now - observed.at).total_seconds() <= self.app.policy.measurement_max_age_seconds
                and observed.quality not in ("unknown", "stale", "settling")
            )
            returned_through = self.returned_through
            if (
                actual_return
                or (returned_through and start < instant(returned_through))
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
                    revision=route.get("planning_revision", route["revision"]),
                    distance_km=route["distance_km"],
                    return_at=home_return,
                )
            )
        replaced = {
            identity
            for key, match in self.data["matches"].items()
            if not match.get("regenerate") and not match.get("expired_unresolved")
            for identity in match["event"].get("legacy_ids", ["calendar-" + key])
        }
        preserved = tuple(
            goal for goal in self.app.goals if not goal.id.startswith("drive-") and goal.id not in replaced
        )
        updated = preserved + tuple(goals)
        if updated != self.app.goals:
            previous = {goal.id: goal for goal in self.app.goals}
            current = {goal.id: goal for goal in updated}
            for key in previous.keys() | current.keys():
                if previous.get(key) != current.get(key):
                    self.app.clear_goal_issues(key)
            self.app.goals = updated
            self.app.store.put("goals", updated)
            self.app.changed("drive_projection_changed", ev=True)

    def notice_active(self, key: str) -> bool:
        notice = self.trips.state["notices"].get(key)
        if not notice or notice.get("dismissed"):
            return False
        identity = notice["trip"]
        route = self.data["resolved"].get(identity, {})
        return bool(
            notice["kind"] == "match_changed"
            or notice["kind"] == "calendar_setup"
            and self.sync
            and self.sync.status == "push_unavailable_reconciling"
            or notice["kind"] == "reauthorization"
            and self.sync
            and self.sync.status == "reauthorization_required"
            or notice["kind"] == "invalid_endpoints"
            and (route.get("error") or self.sync and identity in self.sync.state["blocked"])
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
        for key, notice in self.trips.state["notices"].items():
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
            if not self.data["enabled"]:
                continue
            async with self.lock:
                self.adopt_series()
                self.expand(self.app.now(), self.app.now() + timedelta(days=7))
                if (
                    self.last_referee_sync is None
                    or self.app.now() - self.last_referee_sync >= timedelta(minutes=5)
                    or self.force_routes
                ):
                    await self.reconcile_referees()
                await self.refresh_routes()
                if (
                    self.sync
                    and self.sync.state["connected"]
                    and (
                        triggered
                        or self.last_sync is None
                        or self.app.now() - self.last_sync >= timedelta(minutes=5)
                    )
                ):
                    await self.sync.reconcile()
                    self.adopt_series()
                    self.last_sync = self.app.now()
                    if self.oauth and self.sync.status in ("synchronized", "needs_correction"):
                        try:
                            await self.sync.renew_channel(self.oauth.data["webhook_uri"], self.app.now())
                        except CalendarError as exc:
                            if exc.status in (400, 403, 404):
                                setup = sha256(self.oauth.data["webhook_uri"].encode()).hexdigest()[:16]
                                self.trips.notice("calendar", setup, "calendar_setup")
                            self.sync.status = "push_unavailable_reconciling"
                        except (aiohttp.ClientError, TimeoutError, ValueError):
                            self.sync.status = "push_unavailable_reconciling"
                await self.refresh_routes()
                if (
                    self.sync
                    and self.sync.state["connected"]
                    and self.sync.status
                    in ("synchronized", "needs_correction", "push_unavailable_reconciling")
                    and any(
                        self.sync.state["blocked"].get(item["id"]) != item["revision"]
                        for item in self.trips.pending()
                    )
                ):
                    self.wake.set()
                self.queue_notices()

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
        result["legacy_projection"] = bool(
            goal_ids.intersection(match["event"].get("legacy_ids", ["calendar-" + identity]))
        )
        return result

    def status(self) -> dict[str, Any]:
        goal_ids = {goal.id for goal in self.app.goals}
        notices = [{"key": key, **notice} for key, notice in self.trips.state["notices"].items()
                   if self.notice_active(key)]
        pending = self.trips.state["pending"]
        export_failures = self.sync.failed_exports if self.sync else {}
        blocked = self.sync.state["blocked"] if self.sync else {}
        blocked_imports: dict[str, dict[str, str]] = {identity: {} for identity in blocked}
        if blocked and self.sync:
            for mapping in self.sync.state["remote"].values():
                identity = mapping["trip"]
                if identity not in blocked or identity in self.trips.state["trips"]:
                    continue
                title = mapping["body"].get("summary")
                if isinstance(title, str):
                    blocked_imports[identity]["title"] = title[:300]
        return {
            "enabled": self.data["enabled"],
            "calendar_labels": self.data.get("calendar_labels", {}),
            "failed_exports": [
                identity for identity, revision in export_failures.items() if pending.get(identity) == revision
            ],
            "blocked_imports": blocked_imports,
            "trips": list(self.trips.state["trips"].values()),
            "resolved": self.data["resolved"],
            "matches": [self.match_status(match, goal_ids) for match in self.data["matches"].values()],
            "series": self.data["series"],
            "notices": notices,
            "sync": self.sync.status if self.sync else "disconnected",
            "pending": len(self.trips.pending()),
            "calendar": self.trips.state["binding"],
            "selected": self.data["selected"],
            "referee_selected": self.data.get("referee_selected", []),
            "referee_sync": self.referee_sync,
            "oauth": self.oauth.status() if self.oauth else {"configured": False, "authorized": False},
        }

    def places(self) -> TripPlaces:
        if not self.session:
            raise ValueError("Calendar service is starting")
        return TripPlaces(self.session, self.maps_key)
