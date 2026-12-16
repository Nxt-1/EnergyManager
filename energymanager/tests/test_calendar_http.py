"""Exercise the real adapters against local, explicitly synthetic HTTP endpoints."""

import asyncio
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import pytest

from energymanager.calendar_oauth import AuthorizedCalendar, CalendarOAuth
from energymanager.domain import instant
from energymanager.google_calendar import GoogleCalendarClient
from energymanager.service import Application
from energymanager.store import Store
from energymanager.trip_sync import TripSync
from energymanager.web import create_web
from tools.trip_calendar_preview import SyntheticProviders


class SwitchCalendars(SyntheticProviders):
    def __init__(self):
        super().__init__()
        self.destinations = {name: SyntheticProviders() for name in ("synthetic-a", "synthetic-b")}

    async def calendar(self, request):
        if request.path.endswith("/calendarList"):
            return web.json_response({"items": [
                {"id": "synthetic-a", "summary": "SYNTHETIC A", "accessRole": "owner"},
                {"id": "synthetic-b", "summary": "SYNTHETIC B", "accessRole": "writer",
                 "summaryOverride": "SYNTHETIC new trips"},
                {"id": "synthetic-work", "summary": "SYNTHETIC work", "accessRole": "reader"},
            ]})
        provider = self.destinations.get(request.match_info.get("calendar"), self)
        if provider is self:
            return await super().calendar(request)
        return await provider.calendar(request)


@pytest.mark.asyncio
async def test_connect_endpoint_switches_writer_and_preserves_saved_context(tmp_path):
    fake = SwitchCalendars()
    provider = fake.app()
    refreshes = []

    async def token(request):
        refreshes.append((await request.post())["grant_type"])
        return web.json_response({"access_token": "synthetic-access", "expires_in": 3600})

    provider.router.add_post("/token", token)
    store = Store(tmp_path / "synthetic.sqlite")
    app = Application(store)
    async with TestServer(provider) as endpoint, TestClient(TestServer(create_web(app))) as client:
        owner = app.trips
        owner.sync.client.base_url = str(endpoint.make_url("/calendar/v3"))
        owner.oauth.token_url = str(endpoint.make_url("/token"))
        owner.oauth.data.update(
            client_id="synthetic-client",
            client_secret="synthetic-secret",
            refresh_token="synthetic-refresh",
            webhook_uri="https://synthetic.invalid/push",
        )

        async def action(**data):
            return await client.post("/api/ev/calendar", headers={"X-EnergyManager": "1"}, json=data)

        response = await action(action="connect", calendar="synthetic-a", selected=["synthetic-work"])
        assert response.status == 200 and refreshes == ["refresh_token"]
        for invalid in ("synthetic-work", "synthetic-missing"):
            assert (await action(action="connect", calendar=invalid)).status == 400
            assert store.get("ev_trips_v1")["binding"] == "synthetic-a"
        response = await action(action="connect", calendar="synthetic-b")
        body = await response.json()
        assert response.status == 200 and body["calendar"] == "synthetic-b"
        assert body["selected"] == ["synthetic-work"] == store.get("trip_calendar_v1")["selected"]
        assert body["calendar_labels"] == {"synthetic-b": "SYNTHETIC new trips", "synthetic-work": "SYNTHETIC work"}
        calendars = (await (await action(action="calendars")).json())["calendars"]
        assert next(item for item in calendars if item["id"] == "synthetic-b")["summaryOverride"] == (
            "SYNTHETIC new trips"
        )
    store.close()


@pytest.mark.asyncio
async def test_switch_prevents_a_delayed_authorized_write_from_reaching_old_http_endpoint(tmp_path):
    store = Store(tmp_path / "synthetic.sqlite")
    fake = SwitchCalendars()
    old, new = fake.destinations.values()
    now = datetime(2026, 11, 12, 9, tzinfo=UTC)
    app = Application(store)
    app.now = lambda: now
    owner = app.trips
    owner.upsert({"mode": "distance_only", "timing": "fixed", "manual_km": 10,
                  "start": "2026-11-15T09:00:00Z", "end": "2026-11-15T10:00:00Z"})
    waiting_for_token, token_ready = asyncio.Event(), asyncio.Event()
    token_calls = 0

    async def access_token():
        nonlocal token_calls
        token_calls += 1
        if token_calls == 2:
            waiting_for_token.set()
            await token_ready.wait()
        return "synthetic-token"

    async with TestServer(fake.app()) as endpoint, aiohttp.ClientSession() as session:
        oauth = CalendarOAuth(store, session)
        oauth.access_token = access_token
        client = AuthorizedCalendar(oauth)
        client.base_url = str(endpoint.make_url("/calendar/v3"))
        sync = TripSync(owner.trips, client)
        sync.connect("synthetic-a", now)
        task = asyncio.create_task(sync.reconcile())
        await asyncio.wait_for(waiting_for_token.wait(), timeout=2)
        sync.connect("synthetic-b", now)
        token_ready.set()
        await task
        await sync.reconcile()
        assert not old.events and [method for method, _ in old.calls] == ["GET"]
        assert len(new.events) == 1 and not owner.trips.pending()
    store.close()


@pytest.mark.asyncio
async def test_switch_publishes_future_trips_and_series_to_new_calendar(tmp_path, monkeypatch):
    store = Store(tmp_path / "synthetic.sqlite")
    app = Application(store)
    app.goals = ()
    app.request_plan = lambda reason, **kwargs: {"requested": False}
    app.now = lambda: datetime(2026, 11, 12, 9, tzinfo=UTC)
    owner = app.trips
    fake = SwitchCalendars()
    old, new = fake.destinations.values()
    async with TestServer(fake.app()) as endpoint, aiohttp.ClientSession() as session:
        client = GoogleCalendarClient(session, "synthetic", str(endpoint.make_url("/calendar/v3")))
        sync = owner.sync = TripSync(owner.trips, client)
        sync.connect("synthetic-a", app.now())
        drive = {"mode": "distance_only", "timing": "fixed", "manual_km": 20}

        def dated(day, start=9, end=10):
            return {**drive, "start": f"2026-11-{day:02d}T{start:02d}:00:00Z",
                    "end": f"2026-11-{day:02d}T{end:02d}:00:00Z"}

        past = owner.upsert(dated(12))
        active = owner.upsert(dated(19, 8, 10))
        future = owner.upsert(dated(29))
        removed = owner.upsert(dated(28))
        # The persisted outbox sorts by ID. Force the master after its exceptions.
        monkeypatch.setattr("energymanager.trip_calendar.uuid4", lambda: UUID("ffffffff-ffff-4fff-bfff-ffffffffffff"))
        master = owner.upsert({**dated(15), "rule": {"weeks": 1, "weekdays": [6], "until": "2026-12-13"}})
        master_id = "em" + master["id"]
        owner.expand(app.now(), app.now() + timedelta(days=35))
        children = {item["occurrence"]: item for item in owner.trips.state["trips"].values() if item.get("series")}
        moved = children["2026-11-15"]
        owner.upsert({**moved, **dated(23), "manual_km": 21}, moved["id"])
        historical = children["2026-11-22"]
        owner.upsert({**historical, **dated(18), "manual_km": 22}, historical["id"])
        exception = children["2026-11-29"]
        owner.upsert({**exception, "manual_km": 44}, exception["id"])
        await sync.reconcile()
        assert sync.status == "synchronized"
        await sync.renew_channel("https://synthetic.invalid/push", app.now() + timedelta(days=7))
        old_channel = deepcopy(sync.state["channel"])
        old_events = deepcopy(old.events)
        old_calls = list(old.calls)

        app.now = lambda: datetime(2026, 11, 19, 9, tzinfo=UTC)
        owner.delete(removed["id"])
        owner.delete(children["2026-12-06"]["id"])
        owner.upsert({**future, "manual_km": 35}, future["id"])
        owner.project()
        planned = deepcopy(app.goals)
        local = deepcopy(owner.trips.state["trips"])
        sync.connect("synthetic-b", app.now())
        assert sync.state["token"] is None and not sync.state["remote"]
        assert not sync.webhook({
            "X-Goog-Channel-ID": old_channel["id"],
            "X-Goog-Resource-ID": old_channel["resourceId"],
            "X-Goog-Channel-Token": old_channel["token"],
        })
        # Restart through the durable switch before making any request to B.
        owner.trips = type(owner.trips)(store)
        assert owner.trips.pending()[-1]["id"] == master["id"]
        sync = owner.sync = TripSync(owner.trips, client)
        await sync.reconcile()
        assert sync.status == "synchronized"
        await sync.renew_channel("https://synthetic.invalid/push", app.now())
        assert sync.state["channel"]["id"] != old_channel["id"]
        assert ("POST", "/calendar/v3/channels/stop") in fake.calls
        assert not sync.state["retired_channels"]
        assert not owner.trips.pending()
        assert old.events == old_events and old.calls == old_calls
        assert all("em" + item["id"] not in new.events for item in (past, active, removed))
        assert new.events["em" + future["id"]]["extendedProperties"]["private"]["em_km"] == "35"
        assert new.events[master_id]["start"]["dateTime"].startswith("2026-11-22")
        assert "UNTIL=" in new.events[master_id]["recurrence"][0]
        assert new.events["em" + moved["id"]]["start"]["dateTime"].startswith("2026-11-23")
        assert new.events[master_id + "_20261122"]["status"] == "cancelled"
        assert new.events[master_id + "_20261129"]["extendedProperties"]["private"]["em_km"] == "44"
        assert new.events[master_id + "_20261206"]["status"] == "cancelled"
        assert all(
            instant(event["start"]["dateTime"]) > app.now()
            for event in new.events.values() if event.get("status") != "cancelled"
        )
        writes = len([call for call in new.calls if call[0] != "GET"])
        sync.connect("synthetic-b", app.now() + timedelta(days=2))
        await sync.reconcile()
        owner.adopt_series()
        owner.project()
        assert len([call for call in new.calls if call[0] != "GET"]) == writes
        assert owner.trips.state["trips"] == local
        assert app.goals == planned

        remote = new.events[master_id]
        new.events[master_id] = new.stamp({**remote, "summary": "SYNTHETIC renamed master"})
        await sync.reconcile()
        owner.adopt_series()
        assert owner.data["series"][master["id"]]["start"] == master["start"]
        assert owner.trips.state["trips"][master["id"]]["title"] == "SYNTHETIC renamed master"
        assert owner.trips.state["trips"][past["id"]] == local[past["id"]]
        assert old.events == old_events and old.calls == old_calls
    store.close()


@pytest.mark.asyncio
async def test_native_weekly_master_instance_edit_and_delete(tmp_path):
    store = Store(tmp_path / "synthetic.sqlite")
    app = Application(store)
    app.now = lambda: datetime(2026, 11, 12, 9, tzinfo=UTC)
    owner = app.trips
    master = owner.upsert(
        {
            "mode": "distance_only",
            "timing": "fixed",
            "manual_km": 20,
            "start": "2026-11-15T09:00:00+00:00",
            "end": "2026-11-15T10:00:00+00:00",
            "rule": {"weeks": 1, "weekdays": [6], "until": None},
        }
    )
    fake = SyntheticProviders()
    async with TestServer(fake.app()) as endpoint, aiohttp.ClientSession() as session:
        sync = TripSync(
            owner.trips, GoogleCalendarClient(session, "synthetic", str(endpoint.make_url("/calendar/v3")))
        )
        owner.sync = sync
        sync.connect("synthetic-ev")
        await sync.reconcile()
        assert sync.status == "synchronized"
        assert len(fake.events) == 1 and fake.events["em" + master["id"]]["recurrence"]
        child = next(
            trip for trip in owner.trips.state["trips"].values() if trip.get("series") == master["id"]
        )
        owner.upsert({**child, "manual_km": 44}, child["id"])
        await sync.reconcile()
        assert sync.status == "synchronized"
        instance = next(event for event in fake.events.values() if event.get("recurringEventId"))
        assert instance["extendedProperties"]["private"]["em_km"] == "44"
        current = owner.trips.state["trips"][child["id"]]
        # A routed same-endpoint override can return to calculated distance; for
        # this distance-only fixture keep positive km until changing its mode.
        owner.upsert(
            {
                **current,
                "mode": "routed",
                "origin": "Home",
                "destination": "Synthetic city",
                "manual_km": None,
            },
            child["id"],
        )
        await sync.reconcile()
        assert "em_km" not in fake.events[instance["id"]]["extendedProperties"]["private"]
        owner.delete(child["id"])
        await sync.reconcile()
        assert fake.events[instance["id"]]["status"] == "cancelled"
        assert not owner.trips.pending()
        await sync.renew_channel("https://synthetic.invalid/push", app.now())
        assert sync.webhook(
            {
                "x-goog-channel-id": sync.state["channel"]["id"],
                "x-goog-resource-id": "synthetic-resource",
                "x-goog-channel-token": sync.state["channel"]["token"],
            }
        )
    store.close()


@pytest.mark.asyncio
async def test_oauth_state_pkce_refresh_and_secrets_stay_server_side(tmp_path):
    calls = []

    async def token(request):
        body = dict(await request.post())
        calls.append(body)
        return web.json_response(
            {"access_token": "synthetic-access", "refresh_token": "synthetic-refresh", "expires_in": 3600}
        )

    fake = web.Application()
    fake.router.add_post("/token", token)

    async def empty_calendar(request):
        return web.json_response({"nextSyncToken": "synthetic-empty-complete"})

    fake.router.add_get("/empty/calendars/{calendar}/events", empty_calendar)
    store = Store(tmp_path / "synthetic.sqlite")
    async with TestServer(fake) as endpoint, aiohttp.ClientSession() as session:
        empty = GoogleCalendarClient(session, "synthetic", str(endpoint.make_url("/empty")))
        assert await empty.changes("synthetic") == ([], "synthetic-empty-complete")
        oauth = CalendarOAuth(store, session, str(endpoint.make_url("/token")))
        oauth.configure(
            {
                "client_id": "synthetic-client",
                "client_secret": "synthetic-secret",
                "redirect_uri": "https://synthetic.invalid/api/ev/calendar/callback",
                "webhook_uri": "https://synthetic.invalid/api/ev/calendar/push",
            }
        )
        url = oauth.begin()
        query = parse_qs(urlsplit(url).query)
        assert query["code_challenge_method"] == ["S256"] and query["access_type"] == ["offline"]
        with pytest.raises(ValueError):
            await oauth.callback("incorrect-state", "synthetic-code")
        await oauth.callback(query["state"][0], "synthetic-code")
        assert calls[0]["code_verifier"]
        with pytest.raises(ValueError):
            await oauth.callback(query["state"][0], "synthetic-code")
        assert await oauth.access_token() == "synthetic-access"
        oauth.data["expires_at"] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        assert await oauth.access_token() == "synthetic-access"
        assert calls[-1]["grant_type"] == "refresh_token"
        assert "synthetic-secret" not in str(oauth.status()) and "synthetic-refresh" not in str(
            oauth.status()
        )
    store.close()

@pytest.mark.asyncio
async def test_calendar_reports_export_failure_for_the_attempted_revision_only(tmp_path):
    class RejectExport(SyntheticProviders):
        reject_writes = False

        async def calendar(self, request):
            if self.reject_writes and request.method == "POST" and request.path.endswith("/events"):
                return web.json_response({"error": "Synthetic export failure"}, status=503)
            return await super().calendar(request)

    fake = RejectExport()
    store = Store(tmp_path / "synthetic.sqlite")
    app = Application(store)
    app.now = lambda: datetime(2026, 12, 8, 8, tzinfo=UTC)
    owner = app.trips
    async with TestServer(fake.app()) as endpoint, aiohttp.ClientSession() as session:
        client = GoogleCalendarClient(session, "synthetic", str(endpoint.make_url("/calendar/v3")))
        owner.sync = TripSync(owner.trips, client)
        owner.sync.connect("synthetic-ev", app.now())
        drive = owner.upsert({"mode": "distance_only", "timing": "fixed", "manual_km": 10,
                              "start": "2026-12-10T09:00:00Z", "end": "2026-12-10T10:00:00Z"})
        await owner.refresh_routes()
        assert owner.status()["resolved"][drive["id"]]["distance_km"] == 10
        fake.failed = True
        await owner.sync.reconcile()
        assert owner.status()["sync"] == "unavailable"
        assert owner.status()["failed_exports"] == []
        fake.failed = False
        fake.reject_writes = True
        await owner.sync.reconcile()
        assert owner.status()["failed_exports"] == [drive["id"]]
        assert owner.status()["resolved"][drive["id"]]["distance_km"] == 10
        updated = owner.upsert({**drive, "manual_km": 12}, drive["id"])
        assert updated["revision"] > drive["revision"]
        assert owner.status()["failed_exports"] == []
        await owner.sync.reconcile()
        assert owner.status()["failed_exports"] == [drive["id"]]
        fake.reject_writes = False
        await owner.sync.reconcile()
        assert not owner.status()["failed_exports"] and owner.status()["pending"] == 0

        fake.events["bad-drive"] = fake.stamp({
            "id": "bad-drive", "summary": "SYNTHETIC malformed drive",
            "start": {"dateTime": "2026-12-10T11:00:00Z"}, "end": {"dateTime": "2026-12-10T12:00:00Z"},
        })
        await owner.sync.reconcile()
        blocked = owner.status()["blocked_imports"]
        assert list(blocked.values()) == [{"title": "SYNTHETIC malformed drive"}]
        assert next(iter(blocked)) not in owner.trips.state["trips"]
    store.close()
