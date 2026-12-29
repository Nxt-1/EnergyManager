"""Google source reconciliation and paired writes against local synthetic data."""

import asyncio
from contextlib import closing
from datetime import UTC, datetime

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import pytest

from energymanager.domain import instant
from energymanager.google_calendar import GoogleCalendarClient
from energymanager.service import Application
from pg_fixture import open_store
from energymanager.web import create_web
from test_trip_calendar import SyntheticRoutes, connected_calendar
from tools.trip_calendar_preview import SyntheticProviders


NOW = datetime(2026, 10, 23, 9, tzinfo=UTC)
HEADERS = {"X-EnergyManager": "1"}


def event(identity, start, *, uid=None, location="SYNTHETIC arena", **fields):
    return {
        "id": identity, "iCalUID": uid or identity, "summary": "SYNTHETIC referee fixture",
        "location": location, "start": {"dateTime": start}, **fields,
    }


class RefereeProvider(SyntheticProviders):
    def __init__(self):
        super().__init__()
        self.sources = {"a-referee": [], "b-referee": [], "context": []}
        self.instances_by_id = {}
        self.reads = []
        self.failure = None
        self.arrived = asyncio.Event()
        self.release = asyncio.Event()

    async def calendar(self, request):
        if request.path.endswith("/calendarList"):
            return web.json_response({"items": [
                {"id": "synthetic-ev", "summary": "SYNTHETIC EV", "accessRole": "owner"},
                *({"id": key, "summary": key, "summaryOverride": "Personal " + key, "accessRole": "reader"}
                  for key in self.sources),
                {"id": "busy", "summary": "SYNTHETIC Free busy", "accessRole": "freeBusyReader"},
            ]})
        calendar = request.match_info.get("calendar")
        if calendar not in self.sources:
            return await super().calendar(request)
        assert request.method == "GET"
        tail = request.match_info.get("tail", "")
        self.reads.append((calendar, tail, dict(request.query)))
        if tail.endswith("/instances"):
            items = self.instances_by_id[tail.split("/")[0]]
            end = request.query.get("timeMax")
            items = [item for item in items if not end or instant(item["start"]["dateTime"]) < instant(end)]
            return web.json_response({"items": items})
        if self.failure == calendar:
            if "pageToken" in request.query:
                return web.Response(status=503)  # Only the first page succeeded.
            return web.json_response({"items": [], "nextPageToken": "synthetic-more"})
        if self.failure == "delay":
            self.arrived.set()
            await self.release.wait()
        if self.failure == "outage":
            return web.Response(status=503)
        return web.json_response({"items": self.sources[calendar]})


def application(store):
    app = Application(store)
    app.now = lambda: NOW
    app.goals = ()
    router = SyntheticRoutes()
    app.trips.leg = lambda origin, destination, at, traffic: router.leg(origin, destination, at, traffic_aware=traffic)
    app.request_plan = lambda *a, **k: {"requested": False}
    return app


async def wait_for(predicate):
    async with asyncio.timeout(3):
        while not predicate():
            await asyncio.sleep(.01)


class ReminderProvider(RefereeProvider):
    def __init__(self):
        super().__init__()
        self.writes = []
        self.interrupt = None
        self.fail_leg = "out"

    async def calendar(self, request):
        if request.method not in ("POST", "PATCH"):
            return await super().calendar(request)
        assert request.match_info["calendar"] in ("synthetic-ev", "replacement-ev")
        body = await request.json()
        self.writes.append((request.method, body))
        leg = "back" if body.get("location") == "Home" else "out"
        interrupt = self.interrupt if leg == self.fail_leg else None
        if interrupt:
            self.interrupt = None
            if interrupt == "before":
                return web.Response(status=503)
        result = await super().calendar(request)
        return web.Response(status=503) if interrupt else result



SEED = {"key": "fixture", "start": "2026-10-24T12:00:00Z", "location": "SYNTHETIC arena", "title": "Cup"}


@pytest.mark.parametrize("interrupt", [None, "before", "after"])
async def test_outbound_popup_is_insert_only_even_after_lost_reply(tmp_path, interrupt):
    fake = ReminderProvider()
    with closing(open_store(tmp_path / "synthetic-reminders")) as store:
        app = application(store)
        owner = app.trips
        async with connected_calendar(app, fake):
            fake.interrupt = interrupt
            owner.sources("referee", [SEED], True)
            await owner.refresh_routes()
            match, = owner.data["matches"]
            if interrupt:
                assert owner.status()["matches"][0]["incomplete"] == "out"
                await owner.match_action(match, "regenerate")
                await owner.refresh_routes()
            outward = owner.leg_id(match, "out")
            manual = await owner.edit("save", owner.drives[outward])
            key = "em" + outward
            assert set(fake.events) == {key, "em" + owner.leg_id(match, "back"), manual["event_id"]}
            popup = {"useDefault": False, "overrides": [{"method": "popup", "minutes": 15}]}
            assert fake.events[key]["reminders"] == popup
            assert sum(method == "POST" for method, _ in fake.writes) == 3 + (interrupt == "before")
            owner.sources("referee", [{**SEED, "start": "2026-10-24T13:00:00Z"}], True)
            await owner.refresh_routes()
            assert instant(fake.events[key]["start"]["dateTime"]) == instant("2026-10-24T10:59:00Z")
            assert fake.events[key]["reminders"] == popup
            for overrides in ([{"method": "popup", "minutes": 30}], []):
                custom = {"useDefault": False, "overrides": overrides}
                fake.events[key] = fake.stamp({**fake.events[key], "reminders": custom})
                await owner.refresh()
                await owner.match_action(match, "regenerate")
                await owner.refresh_routes()
                assert fake.events[key]["reminders"] == custom
            assert len(fake.events) == 3
            for method, body in fake.writes:
                if method == "POST" and body["id"] == key:
                    assert body["reminders"] == popup
                else:
                    assert "reminders" not in body


@pytest.mark.parametrize("interrupt", ["before", "after"])
async def test_partial_pair_keeps_only_confirmed_leg_and_regenerates_once_across_restart(tmp_path, interrupt):
    fake = ReminderProvider()
    fake.fail_leg = "back"
    fake.interrupt = interrupt
    path = tmp_path / "synthetic-pair"
    with closing(open_store(path)) as store:
        app = application(store)
        owner = app.trips
        async with connected_calendar(app, fake):
            owner.sources("referee", [SEED], True)
            await owner.refresh_routes()
            match, = owner.status()["matches"]
            assert match["incomplete"] == "back" and match["projected_legs"] == ["outbound"]
            assert len(app.goals) == 1 and app.goals[0].return_at is None
            first, = owner.drives.values()
            assert first["event_id"] in fake.events
            owner.sources("referee", [SEED], True)
            await owner.refresh_routes()
            assert len(fake.writes) == 2  # No automatic retry of an uncertain insert.
    with closing(open_store(path)) as store:
        app = application(store)
        owner = app.trips
        async with connected_calendar(app, fake):
            # An already confirmed outbound must not block recovery of a still-future return.
            if interrupt == "before":
                app.now = lambda: instant("2026-10-24T11:30:00Z")
            await owner.match_action(match["id"], "regenerate")
            await owner.refresh_routes()
            current, = owner.status()["matches"]
            assert "incomplete" not in current and current["projected_legs"] == ["outbound", "return"]
            assert all(goal.return_at is not None for goal in app.goals)
            assert len(fake.events) == 2 and fake.events[first["event_id"]]["etag"] == first["revision"]
            assert sum(method == "POST" for method, _ in fake.writes) == 2 + (interrupt == "before")


async def test_switch_does_not_copy_or_regenerate_existing_referee_drives(tmp_path):
    with closing(open_store(tmp_path / "synthetic-switch")) as store:
        app = application(store)
        owner = app.trips
        async with connected_calendar(app) as fake:
            owner.sources("referee", [SEED], True)
            await owner.refresh_routes()
            assert len(fake.events) == 2
            fake.events = {}
            fake.calls.clear()
            await owner.connect("replacement-ev", [], [], {})
            owner.sources("referee", [SEED], True)
            await owner.refresh_routes()
            assert not app.goals and not fake.events
            owner.disconnect()
            await owner.connect("replacement-ev", [], [], {})
            owner.sources("referee", [SEED], True)
            await owner.refresh_routes()
            assert [method for method, _ in fake.calls] == ["GET", "GET"]


@pytest.mark.asyncio
async def test_background_and_explicit_referee_sync_keep_last_complete_sources(tmp_path, monkeypatch):
    fake = RefereeProvider()
    fake.sources["context"] = [event("display-only", "2026-10-25T13:00:00Z")]
    original = "2026-10-24T21:15:00Z"
    moved = event("instance_1", "2026-10-24T23:15:00+02:00", uid="series", recurringEventId="finite",
                  originalStartTime={"dateTime": "2026-10-24T20:15:00Z"})
    far = event("instance_2", "2027-04-04T20:15:00Z", uid="series", recurringEventId="finite",
                originalStartTime={"dateTime": "2027-04-04T20:15:00Z"})
    finite = event("finite", original, uid="series", recurrence=["RRULE:FREQ=WEEKLY;COUNT=2"])
    open_series = event("rolling", original, uid="rolling", recurrence=["RRULE:FREQ=WEEKLY"])
    early = event("rolling_1", "2026-10-26T20:15:00Z", uid="rolling", recurringEventId="rolling",
                  originalStartTime={"dateTime": "2026-10-26T20:15:00Z"})
    late = event("rolling_2", "2027-04-05T20:15:00Z", uid="rolling", recurringEventId="rolling",
                 originalStartTime={"dateTime": "2027-04-05T20:15:00Z"})
    fake.sources["a-referee"] = [finite, open_series, moved]
    fake.sources["b-referee"] = [event("copy", moved["start"]["dateTime"], uid="series", location="Other copy",
                                      originalStartTime={"dateTime": "2026-10-24T22:15:00+02:00"})]
    fake.instances_by_id = {"finite": [moved, far], "rolling": [early, late]}

    async with TestServer(fake.app()) as endpoint:
        monkeypatch.setattr("energymanager.trip_calendar.AuthorizedCalendar", lambda oauth: GoogleCalendarClient(
            oauth.session, "synthetic", str(endpoint.make_url("/calendar/v3"))))
        with closing(open_store(tmp_path / "synthetic")) as store:
            app = application(store)
            app.goals = ()
            owner = app.trips
            async with TestClient(TestServer(create_web(app))) as client:
                owner.oauth.data["webhook_uri"] = "https://synthetic.invalid/push"
                async def action(**data):
                    response = await client.post("/api/ev/calendar", headers=HEADERS, json=data)
                    return response.status

                for invalid in ("busy", "synthetic-ev"):
                    assert await action(action="connect", calendar="synthetic-ev", referee_selected=[invalid]) == 400
                assert await action(action="connect", calendar="synthetic-ev", selected=["context"],
                                    referee_selected=["b-referee", "a-referee"]) == 200
                # No EV page request. The ordinary background loop creates the drives in Google.
                await wait_for(lambda: len(fake.events) == 6 and len(owner.drives) == 4)
                current = (await (await client.get("/api/state")).json())["trip_calendar"]
                assert current["referee_selected"] == ["a-referee", "b-referee"]
                assert current["selected"] == ["context"]
                assert {item["event"]["uid"] for item in current["matches"]} == {"series", "rolling"}
                assert len(current["matches"]) == 3
                assert not any(calendar == "context" for calendar, *_ in fake.reads)
                assert any(tail == "finite/instances" and "timeMax" not in q for _, tail, q in fake.reads)
                assert any(tail == "rolling/instances" and "timeMax" in q for _, tail, q in fake.reads)
                match = next(item for item in current["matches"] if item["event"]["calendars"] == [
                    "a-referee", "b-referee"
                ])
                assert match["event"]["location"] == "SYNTHETIC arena"
                assert match["event"]["source_label"] == "Personal a-referee"
                out, back = (owner.leg_id(match["id"], leg) for leg in ("out", "back"))
                by_id = owner.drives
                assert by_id[out]["end"] == "2026-10-24T20:15:00+00:00"
                assert by_id[back]["start"] == "2026-10-24T23:45:00+00:00"

                old = by_id[out]["revision"]
                changed = {**moved, "start": {"dateTime": "2026-10-25T00:15:00Z"}, "location": "SYNTHETIC changed"}
                fake.sources["a-referee"][-1] = changed
                fake.instances_by_id["finite"][0] = changed
                fake.failure = "b-referee"
                assert await action(action="sync") == 200
                await wait_for(lambda: owner.referee_sync == "unavailable")
                assert owner.drives[out]["revision"] == old
                assert not owner.data["matches"][match["id"]]["missing"]

                fake.failure = None
                assert await action(action="sync") == 200
                await wait_for(lambda: owner.drives[out]["revision"] != old and
                               owner.drives[back]["start"] == "2026-10-25T02:45:00+00:00")
                assert owner.drives[out]["destination"] == "SYNTHETIC changed"
                assert owner.drives[back]["start"] == "2026-10-25T02:45:00+00:00"

                fake.sources["a-referee"] = [open_series]
                fake.sources["b-referee"] = []
                fake.failure = "outage"
                assert await action(action="sync") == 200
                await wait_for(lambda: owner.referee_sync == "unavailable")
                assert not owner.data["matches"][match["id"]]["missing"]
                fake.failure = None
                assert await action(action="sync") == 200
                await wait_for(lambda: owner.data["matches"][match["id"]]["missing"])
                assert out in owner.drives
                assert await action(action="match", calendar="synthetic-ev", id=match["id"], operation="remove") == 200
                assert out not in owner.drives and back not in owner.drives

                assert await action(action="disconnect") == 200
                drive = await client.post("/api/ev/drives", headers=HEADERS, json={
                    "calendar": "", "mode": "distance_only", "timing": "fixed", "manual_km": 14,
                    "start": "2026-10-24T11:00:00Z", "end": "2026-10-24T12:00:00Z",
                })
                assert drive.status == 400
                goal = await client.post("/api/goals", headers=HEADERS, json={
                    "title": "SYNTHETIC independent goal", "target_soc_percent": 65, "deadline": "2026-10-24T08:00:00Z",
                })
                assert goal.status == 201
                for path in ("/api/journeys", "/api/journeys/refresh", "/api/calendars/sync"):
                    assert (await client.post(path, headers=HEADERS, json={})).status == 404
                state = await (await client.get("/api/state")).json()
                assert "calendars" not in state and "routes" not in state


@pytest.mark.asyncio
async def test_superseded_source_selection_cannot_confirm_disappearance(tmp_path):
    fake = RefereeProvider()
    fake.sources["a-referee"] = [event("original", "2026-10-26T14:00:00Z")]
    async with TestServer(fake.app()) as endpoint, aiohttp.ClientSession() as session:
        with closing(open_store(tmp_path / "superseded")) as store:
            owner = application(store).trips
            owner.client = GoogleCalendarClient(session, "synthetic", str(endpoint.make_url("/calendar/v3")))
            await owner.connect("synthetic-ev", [], ["a-referee"], {})
            await owner.reconcile_referees()
            match, = owner.data["matches"].values()
            far = event("moved", "2027-04-04T20:15:00Z", uid="rolling", recurringEventId="open",
                        originalStartTime={"dateTime": "2027-04-11T20:15:00Z"})
            fake.sources["a-referee"] += [
                event("open", "2026-10-24T11:00:00Z", uid="rolling", recurrence=["RRULE:FREQ=WEEKLY"]), far,
            ]
            fake.instances_by_id["open"] = []
            await owner.reconcile_referees()
            out_of_window = next(item for item in owner.data["matches"].values() if item["event"]["uid"] == "rolling")
            fake.sources["a-referee"] = fake.sources["a-referee"][:-1]
            await owner.reconcile_referees()
            assert not out_of_window["missing"]
            fake.sources["a-referee"] = []
            fake.failure = "delay"
            reading = asyncio.create_task(owner.reconcile_referees())
            await asyncio.wait_for(fake.arrived.wait(), 2)
            owner.data["referee_selected"] = ["b-referee"]
            owner.referee_selection_changed()
            fake.release.set()
            await reading
            assert not match["missing"]
            fake.failure = None
            await owner.reconcile_referees()
            assert not match["missing"]
