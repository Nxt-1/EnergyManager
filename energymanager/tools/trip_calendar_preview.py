"""Offline-only trip UI with in-memory Calendar, Places, Routes and HA fixtures."""

from __future__ import annotations

import argparse
import asyncio
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from json import loads
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from zoneinfo import ZoneInfo

from aiohttp import web
from aiohttp.test_utils import TestServer
from dateutil.rrule import rrulestr

from energymanager.adapters import HomeAssistantAdapter
from energymanager.domain import instant
from energymanager.google_calendar import GoogleCalendarClient
from energymanager.forecasts import demo_snapshot
from energymanager.routing import RouteLeg
from energymanager.service import Application
from energymanager.store import Store
from energymanager.trip_places import TripPlaces
from energymanager.web import create_web


class SyntheticProviders:
    def __init__(self) -> None:
        self.events: dict[str, dict[str, Any]] = {}
        self.revision = 0
        self.calls: list[tuple[str, str]] = []
        self.failed = False

    def stamp(self, event: dict[str, Any]) -> dict[str, Any]:
        self.revision += 1
        return {
            **deepcopy(event),
            "etag": f'"synthetic-{self.revision}"',
            "updated": datetime.now(UTC).isoformat(),
        }

    def instances(self, event: dict[str, Any], start: datetime, end: datetime) -> list[dict[str, Any]]:
        # An independent provider-side expansion. The application sees only returned instances.
        zone = ZoneInfo(event["start"].get("timeZone", "UTC"))
        first = instant(event["start"]["dateTime"])
        duration = instant(event["end"]["dateTime"]) - first
        rule = rrulestr(event["recurrence"][0], dtstart=first.astimezone(zone))
        result = []
        for when in rule.between(start - duration, end, inc=True):
            at = when.astimezone(UTC)
            if at.astimezone(zone).replace(tzinfo=None) != when.replace(tzinfo=None):
                continue
            identity = event["id"] + at.strftime("_%Y%m%dT%H%M%SZ")
            item = {**event, "id": identity, "recurringEventId": event["id"],
                    "originalStartTime": {"dateTime": at.isoformat()},
                    "start": {"dateTime": at.isoformat(), "timeZone": zone.key},
                    "end": {"dateTime": (at + duration).isoformat(), "timeZone": zone.key}}
            item.pop("recurrence")
            result.append(item)
        return result

    def lookup(self, identity: str) -> dict[str, Any] | None:
        if identity in self.events:
            return self.events[identity]
        parent, _, suffix = identity.rpartition("_")
        master = self.events.get(parent)
        if not master or "recurrence" not in master or master.get("status") == "cancelled":
            return None
        at = datetime.strptime(suffix, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
        return next((row for row in self.instances(master, at, at) if row["id"] == identity), None)

    def window(self, start: datetime, end: datetime) -> list[dict[str, Any]]:
        rows = []
        for event in self.events.values():
            if event.get("status") == "cancelled":
                continue
            if "recurrence" in event:
                rows.extend(row for row in self.instances(event, start, end) if row["id"] not in self.events)
            elif "recurringEventId" not in event:
                rows.append(event)
            else:
                parent = self.events[event["recurringEventId"]]
                original = instant(event["originalStartTime"]["dateTime"])
                if parent.get("status") != "cancelled" and self.instances(parent, original, original):
                    rows.append(event)
        return [row for row in rows if instant(row["start"]["dateTime"]) < end
                and instant(row["end"]["dateTime"]) > start]

    async def calendar(self, request: web.Request) -> web.Response:
        self.calls.append((request.method, request.path))
        if self.failed:
            return web.json_response({"error": "Synthetic provider outage"}, status=503)
        if request.path.endswith("/calendarList"):
            return web.json_response(
                {
                    "items": [
                        {"id": "synthetic-ev", "summary": "SYNTHETIC EV drives", "accessRole": "owner"},
                        {
                            "id": "synthetic-work",
                            "summary": "SYNTHETIC appointments",
                            "summaryOverride": "SYNTHETIC personal appointments",
                            "accessRole": "reader",
                        },
                    ]
                }
            )
        if request.path.endswith("/watch"):
            channel = await request.json()
            return web.json_response(
                {
                    "id": channel["id"],
                    "resourceId": "synthetic-resource",
                    "expiration": str(channel["expiration"]),
                }
            )
        if request.path.endswith("/stop"):
            return web.Response(status=204)
        tail = request.match_info.get("tail", "").strip("/")
        if request.method == "GET" and not tail:
            if request.match_info.get("calendar") == "synthetic-work":
                start = instant(request.query.get("timeMin", datetime.now(UTC).isoformat())) + timedelta(
                    days=1, hours=10
                )
                return web.json_response(
                    {
                        "items": [
                            {
                                "id": "appointment",
                                "summary": "SYNTHETIC read-only appointment",
                                "start": {"dateTime": start.isoformat()},
                                "end": {"dateTime": (start + timedelta(hours=1)).isoformat()},
                            }
                        ],
                    }
                )
            assert request.query["singleEvents"] == "true" and request.query["showDeleted"] == "false"
            return web.json_response({"items": self.window(
                instant(request.query["timeMin"]), instant(request.query["timeMax"]))})
        old = self.lookup(tail) if tail else None
        if tail and old is None:
            return web.Response(status=404)
        if request.method == "GET":
            return web.json_response(old)
        if request.method == "DELETE":
            if request.headers.get("If-Match") != old["etag"]:
                return web.Response(status=412)
            self.events[tail] = self.stamp({**old, "status": "cancelled"})
            return web.Response(status=204)
        event = await request.json()
        identity = tail or event["id"]
        old = old or self.events.get(identity)
        if request.method == "POST" and old:
            return web.Response(status=409)
        if old and request.headers.get("If-Match") != old["etag"]:
            return web.Response(status=412)
        merged = {**(old or {}), **event}
        if "extendedProperties" in merged:
            private = {**(old or {}).get("extendedProperties", {}).get("private", {}),
                       **merged["extendedProperties"].get("private", {})}
            merged["extendedProperties"]["private"] = {
                key: value for key, value in private.items() if value is not None
            }
        self.events[identity] = self.stamp(merged)
        return web.json_response(self.events[identity])

    async def places(self, request: web.Request) -> web.Response:
        if request.method == "POST":
            return web.json_response(
                {
                    "suggestions": [
                        {
                            "placePrediction": {
                                "placeId": "synthetic-antwerp",
                                "text": {"text": "SYNTHETIC Antwerp, Belgium"},
                            }
                        }
                    ]
                }
            )
        return web.json_response(
            {
                "id": "synthetic-antwerp",
                "displayName": {"text": "SYNTHETIC Antwerp"},
                "formattedAddress": "SYNTHETIC Antwerp, Belgium",
                "addressComponents": [{"longText": "Antwerp", "types": ["locality"]}],
            }
        )

    async def home(self, identity: str) -> dict[str, Any]:
        assert identity == "zone.home"
        return {"attributes": {"latitude": 51.2, "longitude": 4.4}}

    async def leg(self, origin: Any, destination: Any, at: datetime, *, traffic_aware: bool) -> RouteLeg:
        return RouteLeg(42, 2700)

    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_route("*", "/calendar/v3/users/me/calendarList", self.calendar)
        app.router.add_route("*", "/calendar/v3/channels/stop", self.calendar)
        app.router.add_route("*", "/calendar/v3/calendars/{calendar}/events", self.calendar)
        app.router.add_route("*", "/calendar/v3/calendars/{calendar}/events/{tail:.*}", self.calendar)
        app.router.add_post("/places/v1/places:autocomplete", self.places)
        app.router.add_get("/places/v1/places/{id}", self.places)
        return app


class TripPreviewProviders(SyntheticProviders):
    def __init__(self) -> None:
        super().__init__()
        self.kickoff = (datetime.now(UTC) + timedelta(days=2)).replace(hour=12, minute=0, second=0, microsecond=0)

    async def calendar(self, request: web.Request) -> web.Response:
        if request.path.endswith("/calendarList"):
            response = await super().calendar(request)
            calendars = loads(response.text)["items"]
            calendars.append({
                "id": "synthetic-referee", "summary": "SYNTHETIC referee fixtures", "accessRole": "reader",
            })
            return web.json_response({"items": calendars})
        if request.match_info.get("calendar") == "synthetic-referee":
            return web.json_response({"items": [{
                "id": "synthetic-match", "iCalUID": "synthetic-match", "summary": "SYNTHETIC referee match",
                "start": {"dateTime": self.kickoff.isoformat()}, "location": "SYNTHETIC stadium",
                "end": {"dateTime": (self.kickoff + timedelta(hours=2)).isoformat()},
            }]})
        return await super().calendar(request)


async def run(port: int) -> None:
    from postgres_lab import database, server as lab_server

    fake = TripPreviewProviders()
    async with TestServer(fake.app()) as endpoint:
        with TemporaryDirectory(prefix="energymanager-synthetic-trips-") as temporary, lab_server() as admin, database(admin) as dsn:
            application = Application(
                Store(dsn, Path(temporary)), snapshot=demo_snapshot(start=datetime.now(UTC))
            )
            # UI fixture only. Full-horizon solver verification runs separately;
            # never compete with its serial timing checks or imply a checked plan.
            application.request_plan = lambda reason, **kwargs: {"requested": False}

            async def ui_only_planning() -> None:
                await asyncio.Event().wait()

            application.planning_loop = ui_only_planning
            application.goals = ()
            application.ha = HomeAssistantAdapter("http://127.0.0.1", {})
            application.ha.entity_state = fake.home
            owner = application.trips
            owner.router = fake
            server = create_web(application)

            async def seed(app: web.Application) -> None:
                owner.oauth.data["webhook_uri"] = "https://synthetic.invalid/api/ev/calendar/push"
                owner.client = GoogleCalendarClient(
                    owner.session, "synthetic-token", str(endpoint.make_url("/calendar/v3"))
                )
                await owner.connect("synthetic-ev", ["synthetic-work"], ["synthetic-referee"], {})
                owner.places = lambda: TripPlaces(
                    owner.session, "synthetic-key", str(endpoint.make_url("/places/v1"))
                )
                tomorrow = application.now() + timedelta(days=1)
                await owner.edit("save",
                    {
                        "mode": "routed",
                        "origin": "Home",
                        "destination": "SYNTHETIC Antwerp, Belgium",
                        "destination_city": "Antwerp",
                        "timing": "fixed",
                        "manual_km": None,
                        "start": tomorrow.replace(hour=9, minute=0, second=0, microsecond=0).isoformat(),
                        "end": tomorrow.replace(hour=10, minute=0, second=0, microsecond=0).isoformat(),
                    }
                )
                await owner.reconcile_referees()
                await owner.refresh_routes()
                print(
                    f"SYNTHETIC trip calendar: http://127.0.0.1:{port} — all providers and storage are fake/local",
                    flush=True,
                )

            server.on_startup.append(seed)
            runner = web.AppRunner(server)
            await runner.setup()
            await web.TCPSite(runner, "127.0.0.1", port).start()
            try:
                await asyncio.Event().wait()
            finally:
                await runner.cleanup()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8104)
    asyncio.run(run(parser.parse_args().port))
