"""Reconcile local trips with the dedicated calendar without coupling control to I/O."""

from __future__ import annotations

import asyncio
import hmac
import secrets
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import aiohttp

from .domain import instant
from .google_calendar import CalendarError, GoogleCalendarClient, SupersededCalendarRequest, calendar_request_guard
from .trip_events import drive_from_google, google_event
from .trip_recurrence import occurrences, parse_google_rule
from .trip_store import TripStore


class TripSync:
    def __init__(self, trips: TripStore, client: GoogleCalendarClient) -> None:
        self.trips = trips
        self.client = client
        self.state = trips.store.get("ev_calendar_sync_v1", {"token": None, "remote": {}, "connected": False})
        self.state.setdefault("blocked", {})
        self.lock = asyncio.Lock()
        self.wake = asyncio.Event()
        self.status = "synchronizing" if self.state["connected"] else "disconnected"
        self.generation = 0
        self.failed_exports: dict[str, int] = {}

    def save(self) -> None:
        self.trips.store.put_states({"ev_calendar_sync_v1": self.state, "ev_trips_v1": self.trips.state})

    def disconnect(self) -> None:
        self.trips.store.put("ev_calendar_sync_v1", {**self.state, "connected": False})
        self.state["connected"] = False
        self.generation += 1
        self.status = "disconnected"

    def connect(
        self, calendar: str, at: datetime | None = None, *, calendar_data: dict[str, Any] | None = None
    ) -> None:
        binding = self.trips.state["binding"]
        switching = binding is not None and binding != calendar
        trip_state = {**self.trips.state, "binding": calendar}
        sync_state = {**self.state, "connected": True}
        if switching:
            cutoff = instant(at or datetime.now(UTC))
            retired = self.retired_channels()
            if channel := self.state.get("channel"):
                retired[channel["id"]] = channel
            sync_state = {
                "connected": True,
                "token": None,
                "remote": {},
                "blocked": {},
                "switched_at": cutoff.isoformat(),
                "retained": dict.fromkeys(trip_state["trips"], True),
                "retired_channels": retired,
                "auth_epoch": self.state.get("auth_epoch", 0),
            }
            trip_state["pending"] = self.switch_outbox(cutoff)
        states = {"ev_trips_v1": trip_state, "ev_calendar_sync_v1": sync_state}
        if calendar_data is not None:
            states["trip_calendar_v1"] = calendar_data
        self.trips.store.put_states(states)
        if switching or not self.state["connected"]:
            self.generation += 1
            self.status = "synchronizing"
        self.trips.state, self.state = trip_state, sync_state
        if switching:
            self.failed_exports.clear()
        self.wake.set()

    def current(self, generation: int) -> bool:
        return generation == self.generation and self.state["connected"]

    def retired_channels(self) -> dict[str, Any]:
        retired = dict(self.state.get("retired_channels", {}))
        if legacy := self.state.get("retired_channel"):
            retired[legacy["id"]] = legacy
        return retired

    @staticmethod
    def future_master(master: dict[str, Any], cutoff: datetime) -> dict[str, Any] | None:
        if master["deleted"]:
            return None
        # The wire rule includes the end of a locally split series.
        rule = parse_google_rule(master["recurrence"], master["timezone"], master["start"])
        schedule = {**master, "rule": rule, "template": {}}
        first = occurrences(schedule, cutoff + timedelta(microseconds=1), datetime(9999, 1, 1, tzinfo=UTC), limit=1)
        return {**master, "start": first[0]["start"], "end": first[0]["end"]} if first else None

    @staticmethod
    def original_occurrence(master: dict[str, Any], child: dict[str, Any]) -> dict[str, Any] | None:
        day = datetime.fromisoformat(child["occurrence"]).replace(tzinfo=ZoneInfo(master["timezone"]))
        rule = parse_google_rule(master["recurrence"], master["timezone"], master["start"])
        candidates = occurrences({**master, "rule": rule, "template": {}}, day, day + timedelta(days=1))
        return candidates[0] if candidates else None

    def switch_outbox(self, cutoff: datetime) -> dict[str, int]:
        trips = self.trips.state["trips"]
        masters = {
            key: self.future_master(trip, cutoff) for key, trip in trips.items() if trip.get("series_master")
        }
        pending = {key: trips[key]["revision"] for key, master in masters.items() if master is not None}
        for key, trip in trips.items():
            if trip.get("series_master"):
                continue
            future = instant(trip["start"]) > cutoff
            if series := trip.get("series"):
                master = masters.get(series)
                original = self.original_occurrence(master, trip) if master else None
                if trip["deleted"] or not future:
                    if original:
                        pending[key] = trip["revision"]
                    continue
                # Materialized copies of the rule need no instance write. Include
                # prior route refinements as well as manual and Google exceptions.
                if original and master and not trip.get("exception") and all(
                    trip.get(field) == master.get(field)
                    for field in ("title", "mode", "timing", "manual_km", "origin", "destination")
                ) and all(instant(trip[field]) == instant(original[field]) for field in ("start", "end")):
                    continue
            if future and not trip["deleted"]:
                pending[key] = trip["revision"]
        return pending

    def transfer_cutoff(self, trip: dict[str, Any]) -> datetime | None:
        retained = self.state.get("retained", {})
        if trip["id"] in retained or trip.get("series") in retained:
            return instant(self.state["switched_at"])
        return None

    def published_drive(self, trip: dict[str, Any]) -> dict[str, Any] | None:
        if trip.get("series_master") and (cutoff := self.transfer_cutoff(trip)):
            return self.future_master(trip, cutoff)
        return trip

    async def renew_channel(self, webhook: str, now: datetime) -> None:
        generation = self.generation
        if not self.current(generation):
            return
        calendar = self.trips.state["binding"]
        channel = self.state.get("channel", {})
        if not channel or int(channel.get("expiration", 0)) <= (now.timestamp() + 3600) * 1000:
            request = {
                "id": uuid4().hex,
                "type": "web_hook",
                "address": webhook,
                "token": secrets.token_urlsafe(32),
                "expiration": int((now.timestamp() + 86400) * 1000),
            }
            guard = calendar_request_guard.set(lambda: self.current(generation))
            try:
                created = await self.client.watch(calendar, request)
            except SupersededCalendarRequest:
                return
            except (CalendarError, aiohttp.ClientError, TimeoutError, ValueError):
                if self.current(generation):
                    raise
                return
            finally:
                calendar_request_guard.reset(guard)
            retired = self.retired_channels()
            if self.current(generation):
                self.state["channel"] = {**created, "token": request["token"]}
                if channel:
                    retired[channel["id"]] = channel
            else:
                retired[created["id"]] = created
            self.state["retired_channels"] = retired
            self.state.pop("retired_channel", None)
            self.save()
        for identity, retired_channel in self.retired_channels().items():
            if not self.current(generation):
                return
            try:
                if int(retired_channel.get("expiration", 0)) > now.timestamp() * 1000:
                    await self.client.stop(identity, retired_channel["resourceId"])
            except (CalendarError, aiohttp.ClientError, TimeoutError) as exc:
                if not isinstance(exc, CalendarError) or exc.status not in (404, 410):
                    continue
            self.state.setdefault("retired_channels", {}).pop(identity, None)
            if self.state.get("retired_channel", {}).get("id") == identity:
                del self.state["retired_channel"]
            self.save()

    def webhook(self, headers: dict[str, str]) -> bool:
        normalized = {key.lower(): value for key, value in headers.items()}
        channel = self.state.get("channel", {})
        if not self.state["connected"] or not channel:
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

    def ingest(self, event: dict[str, Any]) -> None:
        self.ingest_batch([event])

    def ingest_batch(self, events: list[dict[str, Any]], token: str | None = None) -> None:
        trip_state, sync_state = deepcopy(self.trips.state), deepcopy(self.state)
        self.trips.defer_writes = True
        try:
            for event in events:
                self._ingest(event)
            if token is not None:
                self.state["token"] = token
            self.save()
        except (ValueError, KeyError, TypeError):
            self.trips.state, self.state = trip_state, sync_state
            raise
        finally:
            self.trips.defer_writes = False

    def _ingest(self, event: dict[str, Any]) -> None:
        provider_id = event["id"]
        remote = self.state["remote"].get(provider_id)
        if remote and remote.get("etag") == event.get("etag"):
            return
        identity = (
            remote["trip"]
            if remote
            else event.get("extendedProperties", {}).get("private", {}).get("em_trip")
        )
        series = None
        occurrence = None
        if event.get("recurringEventId"):
            series = self.state["remote"].get(event["recurringEventId"], {}).get("trip")
            master = self.trips.state["trips"].get(series, {})
            if not master:
                raise ValueError("Recurring instance arrived without its master")
            original = event["originalStartTime"]["dateTime"]
            occurrence = instant(original).astimezone(ZoneInfo(master["timezone"])).date().isoformat()
            identity = sha256(f"{series}:{occurrence}".encode()).hexdigest()[:32]
        if (
            not isinstance(identity, str)
            or len(identity) != 32
            or any(c not in "0123456789abcdef" for c in identity)
            or (
                not series
                and any(
                    key != provider_id and item["trip"] == identity
                    for key, item in self.state["remote"].items()
                )
            )
        ):
            # Advanced direct creations get a durable mapping, never a title/time heuristic.
            identity = sha256(f"google:{self.trips.state['binding']}:{provider_id}".encode()).hexdigest()[:32]
        old = self.trips.state["trips"].get(identity)
        # A provider copy also settles an insert whose response was lost.
        self.trips.state.get("pending_departure_reminders", {}).pop(identity, None)
        at = instant(event.get("updated", datetime.now(UTC).isoformat()))
        pending = identity in self.trips.state["pending"]
        published = self.published_drive(old) if old else None
        cancelled = event.get("status") == "cancelled"
        if published and not published["deleted"] and not cancelled:
            expected = google_event(published, remote.get("body", {}).get("description", "") if remote else "")
            # Recover a response lost after a successful write without manufacturing
            # a human edit, changing provenance or issuing another warning.
            fields = ("summary", "location", "description", "recurrence")
            same_times = all(
                event.get(key, {}).get("dateTime") and instant(event[key]["dateTime"]) == instant(published[key])
                for key in ("start", "end")
            )
            if (
                same_times
                and all(event.get(key) == expected.get(key) for key in fields)
                and {
                    key: value
                    for key, value in event.get("extendedProperties", {}).get("private", {}).items()
                    if key.startswith("em_")
                }
                == expected["extendedProperties"]["private"]
            ):
                self.state["remote"][provider_id] = {
                    "trip": identity,
                    "etag": event.get("etag"),
                    "body": event,
                }
                self.trips.acknowledge(identity, old["revision"])
                return
        cutoff = self.transfer_cutoff(old) if old else None
        if old and cutoff:
            if old["deleted"]:
                # A provider copy cannot resurrect a local tombstone.
                self.state["remote"][provider_id] = {"trip": identity, "etag": event.get("etag"), "body": event}
                if cancelled:
                    self.trips.acknowledge(identity, old["revision"])
                return
            if not remote and self.state["token"] is None:
                # Initial destination snapshots can contain an older copy of a
                # retained trip. Only an exact echo above clears transfer work.
                if not cancelled:
                    self.state["remote"][provider_id] = {
                        "trip": identity, "etag": event.get("etag"), "body": event, "passive": not pending,
                    }
                return
            if cancelled and (
                published is None or old.get("series") and instant(old["start"]) <= cutoff
            ):
                # The destination may omit this historical occurrence.
                self.state["remote"][provider_id] = {"trip": identity, "etag": event.get("etag"), "body": event}
                self.trips.acknowledge(identity, old["revision"])
                return
        if (
            old
            and pending
            and (old.get("source_change") or old["actor"] == "manual" and instant(old["edited_at"]) > at)
        ):
            self.state["remote"][provider_id] = {"trip": identity, "etag": event.get("etag"), "body": event}
            return
        if event.get("status") == "cancelled":
            if old and not old["deleted"]:
                self.trips.delete(identity, at)
                self.trips.acknowledge(identity, self.trips.state["trips"][identity]["revision"])
        else:
            try:
                previous = published or old
                if series and previous is None:
                    duration = instant(master["end"]) - instant(master["start"])
                    previous = {
                        **master,
                        "start": original,
                        "end": (instant(original) + duration).isoformat(),
                    }
                data = drive_from_google(event, previous)
                if event.get("recurrence"):
                    zone = event["start"].get("timeZone", "UTC")
                    rule = parse_google_rule(event["recurrence"], zone, event["start"]["dateTime"])
                    if (
                        old and published and old.get("series_master") and cutoff
                        and all(instant(data[key]) == instant(published[key]) for key in ("start", "end"))
                        and zone == published["timezone"]
                        and rule == parse_google_rule(published["recurrence"], zone, published["start"])
                    ):
                        # A provider edit to the template keeps the local series
                        # anchor when its projected schedule is unchanged.
                        data.update(start=old["start"], end=old["end"])
                    data.update(
                        series_master=True,
                        recurrence=event["recurrence"],
                        timezone=zone,
                        rule=rule,
                    )
                elif series:
                    data.update(series=series, occurrence=occurrence, series_master=False, exception=True)
            except (ValueError, KeyError, TypeError):
                # A malformed remote edit is evidence needing correction, never a new route.
                revision = event.get("etag") or event.get("updated") or provider_id
                self.trips.notice(identity, revision, "invalid_endpoints")
                self.state["blocked"][identity] = old["revision"] if old else 0
            else:
                updated = self.trips.edit(data, at, identity=identity)
                self.trips.acknowledge(identity, updated["revision"])
                mirrored = google_event(updated, event.get("description", ""))["extendedProperties"][
                    "private"
                ]
                private = event.get("extendedProperties", {}).get("private", {})
                if any(
                    private.get(key) != mirrored.get(key)
                    for key in ("em_schema", "em_trip", "em_mode", "em_km", "em_timing")
                ):
                    self.trips.state["pending"][identity] = updated["revision"]
                self.state["blocked"].pop(identity, None)
        self.state["remote"][provider_id] = {"trip": identity, "etag": event.get("etag"), "body": event}

    async def reconcile(self) -> None:
        generation = self.generation
        if not self.current(generation):
            return
        async with self.lock:
            if not self.current(generation):
                return
            calendar = self.trips.state["binding"]
            pending = self.trips.state["pending"]
            self.failed_exports = {
                identity: revision for identity, revision in self.failed_exports.items()
                if pending.get(identity) == revision
            }
            guard = calendar_request_guard.set(lambda: self.current(generation))
            exporting: dict[str, Any] | None = None
            try:
                full_read = self.state["token"] is None
                try:
                    events, token = await self.client.changes(calendar, self.state["token"])
                except CalendarError as exc:
                    if not self.current(generation):
                        return
                    if exc.status != 410:
                        raise
                    events, token = await self.client.changes(calendar)
                    full_read = True
                if not self.current(generation):
                    return
                # No mutation or inferred deletion happens before every page succeeds.
                if full_read:
                    found = {event["id"] for event in events}
                    events.extend(
                        {
                            "id": key,
                            "status": "cancelled",
                            "updated": datetime.now(UTC).isoformat(),
                            "etag": "missing:" + token,
                        }
                        for key, mapping in self.state["remote"].items()
                        if key not in found and not mapping.get("passive")
                    )
                events.sort(key=lambda item: bool(item.get("recurringEventId")))
                self.ingest_batch(events, token)
                # Durable state may restore the outbox in identifier order.
                for trip in sorted(self.trips.pending(), key=lambda item: bool(item.get("series"))):
                    if not self.current(generation):
                        return
                    if self.state["blocked"].get(trip["id"]) == trip["revision"]:
                        continue
                    exporting = trip
                    await self.publish(calendar, trip, generation)
                    if not self.current(generation):
                        return
                    self.failed_exports.pop(trip["id"], None)
                    exporting = None
                if not self.current(generation):
                    return
                self.state["auth_required"] = False
                self.save()
                self.status = "needs_correction" if self.state["blocked"] else "synchronized"
            except SupersededCalendarRequest:
                return
            except (CalendarError, TimeoutError, OSError, ValueError, aiohttp.ClientError) as exc:
                if not self.current(generation):
                    return
                if exporting is not None:
                    self.failed_exports[exporting["id"]] = exporting["revision"]
                authorization_failed = isinstance(exc, CalendarError) and exc.status in (401, 403)
                self.status = "reauthorization_required" if authorization_failed else "unavailable"
                if self.status == "reauthorization_required":
                    if not self.state.get("auth_required"):
                        self.state["auth_epoch"] = self.state.get("auth_epoch", 0) + 1
                    self.state["auth_required"] = True
                    self.save()
                    self.trips.notice("calendar", self.state["auth_epoch"], "reauthorization")
            finally:
                calendar_request_guard.reset(guard)

    async def publish(self, calendar: str, trip: dict[str, Any], generation: int) -> None:
        identity = trip["id"]
        if self.trips.state["pending"].get(identity) != trip["revision"]:
            return
        mapping = next(
            ((key, item) for key, item in self.state["remote"].items() if item["trip"] == identity), None
        )
        provider_id = mapping[0] if mapping else "em" + identity
        metadata = mapping[1] if mapping else {}
        etag = metadata.get("etag")
        published = self.published_drive(trip)
        cutoff = self.transfer_cutoff(trip)
        deleted = trip["deleted"] or published is None
        if trip.get("series") and not mapping:
            master = self.trips.state["trips"][trip["series"]]
            if trip["series"] in self.trips.state["pending"]:
                return  # Master must exist before looking up an occurrence.
            master_provider_id = next(
                (key for key, item in self.state["remote"].items() if item["trip"] == trip["series"]), None
            )
            parent = self.published_drive(master)
            original = self.original_occurrence(parent, trip) if parent and master_provider_id else None
            if original and master_provider_id:
                original_start = original["start"]
                instances = await self.client.instance(calendar, master_provider_id, original_start)
                if not self.current(generation) or self.trips.state["pending"].get(identity) != trip["revision"]:
                    return
                matching = [
                    item
                    for item in instances.get("items", [])
                    if instant(item["originalStartTime"]["dateTime"]) == instant(original_start)
                ]
                if len(matching) != 1:
                    raise ValueError("Could not resolve recurring occurrence")
                remote_instance = matching[0]
                provider_id, etag = remote_instance["id"], remote_instance["etag"]
                metadata = {"trip": identity, "etag": etag, "body": remote_instance}
                self.state["remote"][provider_id] = metadata
                self.save()
            elif not cutoff and not deleted:
                raise ValueError("Could not resolve recurring occurrence")
            # A future drive moved from an excluded original date is exported
            # under its stable trip ID without inserting a historical instance.
        if cutoff and metadata.get("body", {}).get("recurringEventId") and instant(trip["start"]) <= cutoff:
            deleted = True  # Cancel the new instance of a drive moved into the past.
        if not etag and cutoff and published and instant(published["start"]) <= cutoff:
            self.trips.acknowledge(identity, trip["revision"])
            return
        if deleted:
            body = metadata.get("body", {})
            if etag and body.get("status") != "cancelled":
                try:
                    if cutoff and body.get("recurringEventId"):
                        # Record the cancelled exception even for a generated instance.
                        result = await self.client.write(calendar, {"id": provider_id, "status": "cancelled"}, etag)
                        if self.current(generation):
                            self.state["remote"][provider_id] = {
                                "trip": identity, "etag": result["etag"], "body": result,
                            }
                            self.save()
                    else:
                        await self.client.delete(calendar, provider_id, etag)
                except CalendarError as exc:
                    if exc.status not in (404, 410):
                        raise
            if self.current(generation):
                self.trips.acknowledge(identity, trip["revision"])
            return
        assert published is not None
        event = google_event(published, metadata.get("body", {}).get("description", ""))
        event["id"] = provider_id
        minutes = self.trips.state.get("pending_departure_reminders", {}).get(identity)
        if not mapping and minutes is not None:
            event["reminders"] = {"useDefault": False, "overrides": [{"method": "popup", "minutes": minutes}]}
        if cutoff and etag and metadata.get("body", {}).get("status") == "cancelled":
            event["status"] = "confirmed"
        if etag:
            old_private = metadata.get("body", {}).get("extendedProperties", {}).get("private", {})
            private = event["extendedProperties"]["private"]
            event["extendedProperties"]["private"] = {
                **{key: value for key, value in old_private.items() if not key.startswith("em_")},
                **{key: None for key in old_private if key.startswith("em_") and key not in private},
                **private,
            }
        try:
            result = await self.client.write(calendar, event, etag)
        except CalendarError as exc:
            if not self.current(generation):
                return
            if exc.status not in (409, 412):
                raise
            # Includes lost insert responses: discover the stable provider identity, then
            # resolve its latest contents before retrying with an etag on the next pass.
            result = await self.client.get(calendar, provider_id)
            if self.current(generation):
                self.ingest(result)
            return
        if not self.current(generation):
            return
        self.state["remote"][provider_id] = {"trip": identity, "etag": result["etag"], "body": result}
        self.trips.state.get("pending_departure_reminders", {}).pop(identity, None)
        self.state["blocked"].pop(identity, None)
        self.save()
        self.trips.acknowledge(identity, trip["revision"])
