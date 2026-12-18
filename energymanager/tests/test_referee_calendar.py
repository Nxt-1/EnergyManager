"""Google source reconciliation and cutover against local synthetic data."""

import asyncio
from contextlib import closing
from datetime import UTC, datetime, timedelta
from hashlib import sha256

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import pytest

from energymanager.domain import Goal, instant
from energymanager.google_calendar import GoogleCalendarClient
from energymanager.service import Application
from energymanager.store import Store
from energymanager.trip_sync import TripSync
from energymanager.web import create_web
from test_trip_calendar import SyntheticRoutes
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
                return web.json_response({"items": []})  # A partial response omits the final sync token.
            return web.json_response({"items": [], "nextPageToken": "synthetic-more"})
        if self.failure == "delay":
            self.arrived.set()
            await self.release.wait()
        if self.failure == "outage":
            return web.Response(status=503)
        return web.json_response({"items": self.sources[calendar], "nextSyncToken": "synthetic-source"})


def application(store):
    app = Application(store)
    app.now = lambda: NOW
    router = SyntheticRoutes()
    app.trips.leg = lambda origin, destination, at, traffic: router.leg(origin, destination, at, traffic_aware=traffic)
    app.request_plan = lambda *a, **k: {"requested": False}
    return app


async def wait_for(predicate):
    async with asyncio.timeout(3):
        while not predicate():
            await asyncio.sleep(.01)


def sync_client(owner, session, endpoint):
    return TripSync(owner.trips, GoogleCalendarClient(session, "synthetic", str(endpoint.make_url("/calendar/v3"))))


class ReminderProvider(RefereeProvider):
    def __init__(self):
        super().__init__()
        self.writes = []
        self.interrupt = None

    async def calendar(self, request):
        if request.method not in ("POST", "PATCH"):
            return await super().calendar(request)
        assert request.match_info["calendar"] in ("synthetic-ev", "replacement-ev")
        body = await request.json()
        self.writes.append((request.method, body))
        interrupt = self.interrupt if "reminders" in body else None
        if interrupt:
            self.interrupt = None
            if interrupt == "before":
                return web.Response(status=503)
        result = await super().calendar(request)
        return web.Response(status=503) if interrupt else result


@pytest.mark.parametrize("interrupt", [None, "before", "after"])
async def test_outbound_popup_survives_delayed_export_and_respects_google_edits(tmp_path, interrupt):
    fake = ReminderProvider()
    path = tmp_path / "synthetic-reminders.sqlite"
    seed = {"key": "fixture", "start": "2026-10-24T12:00:00Z", "location": "SYNTHETIC arena", "title": "Cup"}
    with closing(Store(path)) as store:
        owner = application(store).trips
        owner.enable()
        owner.sources("referee", [seed], True)
        await owner.refresh_routes()
        match, = owner.data["matches"]
        outward = owner.leg_id(match, "out")
        # A manual drive with matching endpoints and timing must remain independent.
        manual = owner.upsert(owner.trips.state["trips"][outward])
        owner.sources("referee", [{**seed, "start": "2026-10-24T13:00:00Z"}], True)
        await owner.refresh_routes()

    async with TestServer(fake.app()) as endpoint, aiohttp.ClientSession() as session:
        with closing(Store(path)) as store:
            owner = application(store).trips
            sync = sync_client(owner, session, endpoint)
            sync.connect("synthetic-ev", NOW)
            fake.interrupt = interrupt
            await sync.reconcile()
            if interrupt:
                assert outward in owner.trips.state["pending"]
                await sync.reconcile()
            key = "em" + outward
            assert set(fake.events) == {key, "em" + owner.leg_id(match, "back"), "em" + manual["id"]}
            popup = {"useDefault": False, "overrides": [{"method": "popup", "minutes": 15}]}
            assert fake.events[key]["reminders"] == popup
            assert instant(fake.events[key]["start"]["dateTime"]) == instant("2026-10-24T10:59:00Z")
            assert sum(method == "POST" for method, _ in fake.writes) == 3 + (interrupt == "before")
            assert not owner.trips.pending()

            owner.sources("referee", [seed], True)
            await owner.refresh_routes()
            await sync.reconcile()
            assert instant(fake.events[key]["start"]["dateTime"]) == instant("2026-10-24T09:59:00Z")
            assert fake.events[key]["reminders"] == popup
            for overrides in ([{"method": "popup", "minutes": 30}], []):
                custom = {"useDefault": False, "overrides": overrides}
                fake.events[key] = fake.stamp({**fake.events[key], "reminders": custom})
                await sync.reconcile()
                owner.match_action(match, "regenerate")
                await owner.refresh_routes()
                await sync.reconcile()
                assert fake.events[key]["reminders"] == custom
                assert not owner.trips.pending()
            assert len(fake.events) == 3
            assert sum(method == "PATCH" and body["id"] == key for method, body in fake.writes) == 3
            for method, body in fake.writes:
                if method == "POST" and body["id"] == key:
                    assert body["reminders"] == popup
                else:
                    assert "reminders" not in body

            # A calendar transfer inserts provider events for already published drives.
            fake.events = {}
            sync.connect("replacement-ev", NOW)
            await sync.reconcile()
            assert key in fake.events and "reminders" not in fake.events[key]


async def test_existing_outbound_has_no_popup_even_on_first_export(tmp_path):
    fake = ReminderProvider()
    async with TestServer(fake.app()) as endpoint, aiohttp.ClientSession() as session:
        with closing(Store(tmp_path / "synthetic-legacy.sqlite")) as store:
            owner = application(store).trips
            owner.enable()
            seed = {"key": "legacy", "start": "2026-10-24T12:00:00Z", "location": "Arena", "title": "Cup"}
            owner.sources("referee", [seed], True)
            match, = owner.data["matches"]
            outward = owner.leg_id(match, "out")
            owner.trips.edit({
                "source": match, "title": "Drive to Arena", "mode": "routed", "timing": "arrive",
                "origin": "Home", "destination": "Arena", "start": "2026-10-24T10:00:00Z",
                "end": "2026-10-24T11:00:00Z",
            }, NOW, identity=outward, actor="automatic", source_change=True)
            await owner.refresh_routes()
            sync = sync_client(owner, session, endpoint)
            sync.connect("synthetic-ev", NOW)
            await sync.reconcile()
            assert "em" + outward in fake.events
            assert all("reminders" not in body for _, body in fake.writes)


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
        with closing(Store(tmp_path / "synthetic.sqlite")) as store:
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
                # No EV page request. The ordinary background loop reads and exports the drives.
                await wait_for(lambda: len(fake.events) == 6)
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
                by_id = owner.trips.state["trips"]
                assert by_id[out]["end"] == "2026-10-24T20:15:00+00:00"
                assert by_id[back]["start"] == "2026-10-24T23:45:00+00:00"

                old = by_id[out]["revision"]
                changed = {**moved, "start": {"dateTime": "2026-10-25T00:15:00Z"}, "location": "SYNTHETIC changed"}
                fake.sources["a-referee"][-1] = changed
                fake.instances_by_id["finite"][0] = changed
                fake.failure = "b-referee"
                assert await action(action="sync") == 200
                await wait_for(lambda: owner.referee_sync == "unavailable")
                assert owner.trips.state["trips"][out]["revision"] == old
                assert not owner.data["matches"][match["id"]]["missing"]

                fake.failure = None
                assert await action(action="sync") == 200
                await wait_for(lambda: owner.trips.state["trips"][out]["revision"] > old)
                assert owner.trips.state["trips"][out]["destination"] == "SYNTHETIC changed"
                assert owner.trips.state["trips"][back]["start"] == "2026-10-25T02:45:00+00:00"

                fake.sources["a-referee"] = [open_series]
                fake.sources["b-referee"] = []
                fake.failure = "outage"
                assert await action(action="sync") == 200
                await wait_for(lambda: owner.referee_sync == "unavailable")
                assert not owner.data["matches"][match["id"]]["missing"]
                fake.failure = None
                assert await action(action="sync") == 200
                await wait_for(lambda: owner.data["matches"][match["id"]]["missing"])
                assert not owner.trips.state["trips"][out]["deleted"]
                assert await action(action="match", id=match["id"], operation="remove") == 200
                assert owner.trips.state["trips"][out]["deleted"] and owner.trips.state["trips"][back]["deleted"]

                assert await action(action="disconnect") == 200
                drive = await client.post("/api/ev/drives", headers=HEADERS, json={
                    "mode": "distance_only", "timing": "fixed", "manual_km": 14,
                    "start": "2026-10-24T11:00:00Z", "end": "2026-10-24T12:00:00Z",
                })
                assert drive.status == 201
                goal = await client.post("/api/goals", headers=HEADERS, json={
                    "title": "SYNTHETIC independent goal", "target_soc_percent": 65, "deadline": "2026-10-24T08:00:00Z",
                })
                assert goal.status == 201
                for path in ("/api/journeys", "/api/journeys/refresh", "/api/calendars/sync"):
                    assert (await client.post(path, headers=HEADERS, json={})).status == 404
                state = await (await client.get("/api/state")).json()
                assert "calendars" not in state and "routes" not in state


@pytest.mark.asyncio
async def test_cutover_adopts_legacy_ids_mappings_and_pending_manual_edit_after_restart(tmp_path):
    fake = RefereeProvider()
    seed = {
        "uid": "legacy-series", "recurrence_id": "20261024T221500",
        "start": "2026-10-24T21:15:00+00:00", "location": "SYNTHETIC arena", "title": "Original feed",
    }
    seed["key"] = sha256(f"{seed['uid']}\n{seed['recurrence_id']}".encode()).hexdigest()[:32]
    legacy_ids = ["calendar-" + sha256(f"{feed}:{seed['key']}".encode()).hexdigest()[:32] for feed in ("one", "two")]
    seed["legacy_ids"] = legacy_ids
    path = tmp_path / "upgrade.sqlite"
    async with TestServer(fake.app()) as endpoint, aiohttp.ClientSession() as session:
        with closing(Store(path)) as store:
            app = application(store)
            app.goals = ()
            owner = app.trips
            owner.enable()
            owner.sources("referee", [seed], True)
            await owner.refresh_routes()
            match, = owner.data["matches"].values()
            trip_ids = {owner.leg_id(match["id"], leg) for leg in ("out", "back")}
            owner.sync = sync_client(owner, session, endpoint)
            owner.sync.connect("synthetic-ev", NOW)
            await owner.sync.reconcile()
            previous_provider_ids = set(fake.events)
            assert len(previous_provider_ids) == 2

            outward_id = owner.leg_id(match["id"], "out")
            out = owner.trips.state["trips"][outward_id]
            edit = owner.upsert({**out, "manual_km": 56, "timing": "fixed"}, outward_id)
            historical = owner.trips.edit({
                "title": "SYNTHETIC past drive", "mode": "distance_only", "timing": "fixed", "manual_km": 9,
                "origin": "Home", "destination": "Home",
                "start": "2026-10-19T11:00:00Z", "end": "2026-10-19T12:00:00Z",
            }, NOW)
            owner.trips.acknowledge(historical["id"], historical["revision"])
            app.goals += (
                Goal("synthetic-soc", "SYNTHETIC unrelated goal", NOW + timedelta(hours=4)),
                *(Goal(identity, "SYNTHETIC legacy projection", NOW + timedelta(hours=36), kind="trip", distance_km=50)
                  for identity in legacy_ids),
            )
            store.put("goals", app.goals)
            store.put("calendar_cache", {feed: {"events": [seed]} for feed in ("one", "two")})
            owner.data["referee_selected"] = ["a-referee"]
            owner.save()

        fake.sources["a-referee"] = [
            event("google_master", "2026-10-24T22:15:00+02:00", uid=seed["uid"], recurrence=["RRULE:FREQ=WEEKLY;COUNT=1"]),
            event("google_instance", "2026-10-24T23:15:00+02:00", uid=seed["uid"], recurringEventId="google_master",
                  originalStartTime={"dateTime": "2026-10-24T22:15:00+02:00", "timeZone": "Europe/Brussels"}),
        ]
        fake.instances_by_id["google_master"] = []
        for attempt in range(2):
            with closing(Store(path)) as store:
                app = application(store)
                owner = app.trips
                owner.sync = sync_client(owner, session, endpoint)
                assert owner.data["referee_selected"] == ["a-referee"]
                if attempt == 0:
                    assert outward_id in owner.trips.state["pending"]
                    assert set(legacy_ids) <= {goal.id for goal in app.goals}
                    fake.failure = "outage"
                    await owner.reconcile_referees()
                    assert owner.referee_sync == "unavailable"
                    assert trip_ids <= owner.trips.state["trips"].keys()
                    fake.failure = None

                await owner.reconcile_referees()
                assert owner.referee_sync == "synchronized"
                assert list(owner.data["matches"]) == [match["id"]]
                assert not owner.data["matches"][match["id"]]["regenerate"]
                await owner.refresh_routes()
                await owner.sync.reconcile()
                assert set(fake.events) == previous_provider_ids
                assert owner.trips.state["trips"][outward_id]["revision"] == edit["revision"]
                assert owner.trips.state["trips"][outward_id]["manual_km"] == 56
                assert owner.trips.state["trips"][historical["id"]] == historical
                assert {goal.id for goal in app.goals} == {"synthetic-soc", *("drive-" + key for key in trip_ids)}
                assert not owner.trips.pending()
        creations = [path for method, path in fake.calls if method == "POST" and path.endswith("/events")]
        assert len(creations) == 2


@pytest.mark.asyncio
async def test_superseded_source_selection_cannot_confirm_disappearance(tmp_path):
    fake = RefereeProvider()
    fake.sources["a-referee"] = [event("original", "2026-10-26T14:00:00Z")]
    async with TestServer(fake.app()) as endpoint, aiohttp.ClientSession() as session:
        with closing(Store(tmp_path / "superseded.sqlite")) as store:
            owner = application(store).trips
            owner.sync = sync_client(owner, session, endpoint)
            owner.sync.connect("synthetic-ev", NOW)
            owner.data["referee_selected"] = ["a-referee"]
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
