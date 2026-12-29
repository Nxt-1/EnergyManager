"""Exercise the real adapters against local, explicitly synthetic HTTP endpoints."""

import asyncio
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import pytest

from energymanager.calendar_oauth import AuthorizedCalendar, CalendarOAuth
from energymanager.google_calendar import GoogleCalendarClient
from energymanager.service import Application
from pg_fixture import open_store
from energymanager.google_calendar import SupersededCalendarRequest
from test_trip_calendar import connected_calendar, drive, SyntheticRoutes, SyntheticHome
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
    store = open_store(tmp_path / "synthetic")
    app = Application(store)
    async with TestServer(provider) as endpoint, TestClient(TestServer(create_web(app))) as client:
        owner = app.trips
        owner.client.base_url = str(endpoint.make_url("/calendar/v3"))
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
            assert store.get("trip_calendar_v1")["calendar"] == "synthetic-a"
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
    store = open_store(tmp_path / "synthetic")
    fake = SwitchCalendars()
    old, new = fake.destinations.values()
    now = datetime(2026, 11, 12, 9, tzinfo=UTC)
    app = Application(store)
    app.now = lambda: now
    owner = app.trips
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
        owner.client = client
        await owner.connect("synthetic-a", [], [], {})
        task = asyncio.create_task(owner.edit("save", distance()))
        await asyncio.wait_for(waiting_for_token.wait(), timeout=2)
        await owner.connect("synthetic-b", [], [], {})
        token_ready.set()
        with pytest.raises(SupersededCalendarRequest):
            await task
        assert not old.events and [method for method, _ in old.calls] == ["GET"]
        assert not new.events and not owner.drives and owner.calendar == "synthetic-b"
        with pytest.raises(ValueError, match="calendar changed"):
            await owner.edit("save", {**distance(), "calendar": "synthetic-a"})
    store.close()


def distance(**changes):
    return drive(mode="distance_only", manual_km=20, **changes)


def synthetic(store):
    app = Application(store)
    app.now = lambda: datetime(2026, 11, 12, 9, tzinfo=UTC)
    app.ha = SyntheticHome()
    app.goals = ()
    app.trips.router = SyntheticRoutes()
    return app


async def test_native_weekly_master_instance_edit_and_delete(tmp_path):
    store = open_store(tmp_path / "synthetic")
    app = synthetic(store)
    owner = app.trips
    async with connected_calendar(app) as fake:
        master = await owner.edit("save", distance(rule={"weeks": 1, "weekdays": [6]}))
        assert len(fake.events) == 1 and fake.events[master["id"]]["recurrence"]
        child, = owner.drives.values()
        assert child["series"] == master["id"]
        changed = await owner.edit("save", {**child, "manual_km": 44}, child["id"])
        instance = fake.events[child["event_id"]]
        assert instance["extendedProperties"]["private"]["em_km"] == "44"
        assert len(app.goals) == 1 and app.goals[0].distance_km == 44
        with pytest.raises(ValueError, match="changed"):
            await owner.edit("delete", child, child["id"])
        updated = await owner.edit("save", {**changed, "mode": "routed", "origin": "Home",
                                          "destination": "Synthetic city", "manual_km": None}, child["id"])
        assert "em_km" not in fake.events[instance["id"]]["extendedProperties"]["private"]
        await owner.edit("delete", updated, child["id"])
        assert fake.events[instance["id"]]["status"] == "cancelled"
        assert await owner.refresh() and not owner.drives and not app.goals
        assert fake.events[master["id"]].get("status") != "cancelled"
    store.close()


async def test_following_uses_google_original_and_keeps_independent_reverse(tmp_path):
    store = open_store(tmp_path / "synthetic")
    app = synthetic(store)
    owner = app.trips
    async with connected_calendar(app) as fake:
        rule = {"weeks": 1, "weekdays": [6, 0]}
        master = await owner.edit("save", drive(rule=rule))
        first, second = sorted(owner.drives.values(), key=lambda row: row["start"])
        assert first["series"] == second["series"] == master["id"]
        view = await owner.view(app.now(), app.now() + timedelta(days=7))
        revision = view["series"][master["id"]]["revision"]
        reverse = await owner.edit("reverse", {**first, "series_revision": revision, "recurring": True}, first["id"])
        assert reverse["id"] != master["id"]
        assert fake.events[reverse["id"]]["location"] == "Home"
        moved = await owner.edit("save", {**second, "start": "2026-11-17T09:00:00Z",
                                         "end": "2026-11-17T10:00:00Z"}, second["id"])
        assert moved["original_start"] == second["start"]
        following = {**moved, "scope": "following", "rule": rule, "destination": "New destination"}
        with pytest.raises(ValueError, match="series changed"):
            await owner.edit("save", {**following, "series_revision": "stale"}, moved["id"])
        replacement = await owner.edit("save", {**following, "series_revision": revision}, moved["id"])
        assert replacement["id"] not in (master["id"], reverse["id"])
        assert fake.events[replacement["id"]]["location"] == "New destination"
        assert "UNTIL=20261115T225959Z" in fake.events[master["id"]]["recurrence"][0]
        assert any(row["series"] == reverse["id"] for row in owner.drives.values())
        assert owner.drives[first["id"]]["destination"] == "Synthetic city"
        assert moved["id"] not in owner.drives
    store.close()


async def test_google_resolves_weekly_dates_over_clock_change(tmp_path):
    store = open_store(tmp_path / "synthetic")
    app = synthetic(store)
    app.now = lambda: datetime(2026, 10, 17, tzinfo=UTC)
    owner = app.trips
    async with connected_calendar(app) as provider:
        await owner.edit("save", distance(start="2026-10-18T07:00:00Z", end="2026-10-18T08:00:00Z",
                                          rule={"weeks": 1, "weekdays": [6], "until": "2026-11-01"}))
        calls = len(provider.calls)
        view = await owner.view(app.now(), app.now() + timedelta(days=23))
        rows = [*view["trips"], *view["extra"]]
        assert [row["start"][11:16] for row in rows] == ["07:00", "08:00", "08:00"]
        assert len(owner.drives) == len(app.goals) == 1
        assert all(method == "GET" for method, _ in provider.calls[calls:])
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
        return web.json_response({"kind": "calendar#events"})

    fake.router.add_get("/empty/calendars/{calendar}/events", empty_calendar)
    store = open_store(tmp_path / "synthetic")
    async with TestServer(fake) as endpoint, aiohttp.ClientSession() as session:
        empty = GoogleCalendarClient(session, "synthetic", str(endpoint.make_url("/empty")))
        assert await empty.window("synthetic", "2026-11-12T00:00:00Z", "2026-11-19T00:00:00Z") == []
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
