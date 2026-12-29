"""SYNTHETIC Google calendar, real disposable PostgreSQL, no installation data."""

import asyncio
from contextlib import closing
from datetime import UTC, datetime, timedelta

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer
import pytest

from energymanager.domain import Goal, instant
from energymanager.forecasts import demo_snapshot
from energymanager.google_calendar import CalendarError, GoogleCalendarClient
from energymanager.service import Application
from energymanager.trip_events import google_event
from pg_fixture import open_store
from test_calendar_http import SwitchCalendars, distance
from test_trip_calendar import SyntheticHome, SyntheticRoutes, connected_calendar, drive
from tools.trip_calendar_preview import SyntheticProviders


NOW = datetime(2026, 11, 12, 9, tzinfo=UTC)


def application(store, now=NOW):
    return Application(store, snapshot=demo_snapshot(start=now, goals=()))


def external(fake, key="a", km=40):
    event = google_event({**distance(), "id": key * 32, "title": "Synthetic", "manual_km": km})
    fake.events[event["id"]] = fake.stamp(event)
    return event["id"]


async def test_cancelled_eight_days_ahead_never_reappears_in_plan_view_or_restart(tmp_path):
    """R11-2. Cancel outside the planning window, then move time until it would be due."""
    path = tmp_path / "synthetic"
    fake = SyntheticProviders()
    with closing(open_store(path)) as store:
        app = application(store)
        owner = app.trips
        async with connected_calendar(app, fake):
            await owner.edit(
                "save",
                distance(
                    rule={"weeks": 1, "weekdays": [4]},
                    start="2026-11-13T10:00:00Z",
                    end="2026-11-13T11:00:00Z",
                ),
            )
            assert len(owner.drives) == len(app.goals) == 1
            later = fake.window(NOW + timedelta(days=8), NOW + timedelta(days=9))
            (cancelled,) = later
            fake.events[cancelled["id"]] = fake.stamp({**cancelled, "status": "cancelled"})
            calls = len(fake.calls)
            view = await owner.view(NOW, NOW + timedelta(days=16))
            assert len(view["extra"]) == 1 and view["extra"][0]["start"].startswith("2026-11-27")
            assert len(app.goals) == 1
            app.now = lambda: NOW + timedelta(days=2)
            assert await owner.refresh()
            await owner.refresh_routes()
            assert not app.goals and not owner.drives
            assert all(method == "GET" for method, _ in fake.calls[calls:])
    with closing(open_store(path)) as store:
        app = application(store, NOW + timedelta(days=3))
        assert not app.goals
        async with connected_calendar(app, fake):
            await app.trips.refresh_routes()
            assert not app.goals and not app.trips.drives


async def test_outage_restart_expiry_and_manual_goals(tmp_path):
    path = tmp_path / "synthetic"
    fake = SyntheticProviders()
    external(fake)
    with closing(open_store(path)) as store:
        app = application(store)
        owner = app.trips
        async with connected_calendar(app, fake):
            await owner.refresh_routes()
            (item,) = owner.drives.values()
            manual = app.upsert_goal({"title": "Manual", "deadline": (NOW + timedelta(days=10)).isoformat()})
            assert [g["id"] for g in store.get("goals")] == [manual.id]
            assert len(app.goals) == 2
            original = owner.status()
            fake.failed = True
            assert not await owner.refresh()
            status = owner.status()
            assert not status["editable"] and status["sync"] == "unavailable"
            assert status["last_read"] == original["last_read"] and status["until"] == original["until"]
            assert len(app.goals) == 2
            calls = len(fake.calls)
            for action in ("save", "reverse", "delete"):
                with pytest.raises(ValueError, match="Google Calendar"):
                    await owner.edit(action, item, item["id"])
            with pytest.raises(ValueError):
                await owner.edit("save", distance())
            assert len(fake.calls) == calls
    with closing(open_store(path)) as store:
        app = application(store, NOW + timedelta(days=1))
        owner = app.trips
        assert not owner.editable and len(app.goals) == 2
        assert any(goal.distance_km == 40 for goal in app.goals)
        app.now = lambda: instant(original["until"])
        owner.project()
        assert app.goals == (manual,)
        assert any(goal["kind"] == "daily" for goal in app.state()["schedule_goals"])
        fake.failed = False
        fake.events.clear()
        async with connected_calendar(app, fake):
            assert owner.editable and not owner.drives and app.goals == (manual,)


@pytest.mark.parametrize("failure", ["error", "malformed", "repeated", "empty"])
async def test_only_complete_read_can_withdraw_goals(tmp_path, failure):
    class Pages(SyntheticProviders):
        partial = False

        async def calendar(self, request):
            if not self.partial:
                return await super().calendar(request)
            assert request.query["singleEvents"] == "true" and request.query["showDeleted"] == "false"
            if "pageToken" not in request.query or failure == "repeated":
                return web.json_response({"items": [], "nextPageToken": "more"})
            if failure == "error":
                return web.Response(status=503)
            if failure == "malformed":
                return web.json_response({"unexpected": "wrong document"})
            return web.json_response({"items": []})

    fake = Pages()
    external(fake)
    with closing(open_store(tmp_path / "synthetic")) as store:
        app = application(store)
        async with connected_calendar(app, fake):
            owner = app.trips
            await owner.refresh_routes()
            previous = owner.status()
            assert len(app.goals) == 1
            fake.partial = True
            complete = await owner.refresh()
            assert complete == (failure == "empty")
            assert bool(app.goals) == bool(owner.drives) == (not complete)
            if not complete:
                assert owner.status()["last_read"] == previous["last_read"]
                assert not owner.editable


async def test_failed_switch_keeps_current_selection_then_adopts_only_new_google_calendar(tmp_path):
    fake = SwitchCalendars()
    old, new = fake.destinations.values()
    external(old)
    external(new, "b", 65)
    with closing(open_store(tmp_path / "synthetic")) as store:
        app = application(store)
        owner = app.trips
        async with TestServer(fake.app()) as endpoint, aiohttp.ClientSession() as session:
            owner.client = GoogleCalendarClient(session, "synthetic", str(endpoint.make_url("/calendar/v3")))
            await owner.connect("synthetic-a", ["work"], [], {})
            await owner.refresh_routes()
            (first,) = owner.drives.values()
            new.failed = True
            with pytest.raises(CalendarError):
                await owner.connect("synthetic-b", [], [], {})
            assert app.goals[0].distance_km == 40 and owner.calendar == "synthetic-a"
            assert store.get("trip_calendar_v1")["selected"] == ["work"]
            new.failed = False
            await owner.connect("synthetic-b", [], [], {})
            await owner.refresh_routes()
            assert len(app.goals) == 1 and app.goals[0].distance_km == 65
            assert first["id"] not in owner.drives
            owner.disconnect()
            assert not owner.calendar and not owner.drives and not app.goals
            assert not application(store).goals
            assert len(old.events) == len(new.events) == 1
            assert all(method == "GET" for method, _ in old.calls + new.calls)


async def test_delayed_old_read_cannot_restore_a_disconnected_calendar(tmp_path):
    fake = SyntheticProviders()
    external(fake)
    with closing(open_store(tmp_path / "synthetic")) as store:
        app = application(store)
        owner = app.trips
        async with connected_calendar(app, fake):
            arrived, release = asyncio.Event(), asyncio.Event()
            read = owner.client.window

            async def waiting(*args):
                rows = await read(*args)
                arrived.set()
                await release.wait()
                return rows

            owner.client.window = waiting
            task = asyncio.create_task(owner.refresh())
            await asyncio.wait_for(arrived.wait(), 2)
            owner.disconnect()
            release.set()
            assert not await task
            assert not owner.calendar and not owner.drives and not app.goals


@pytest.mark.parametrize("connected", [True, False])
async def test_existing_settings_survive_but_local_copies_cannot_restore_trips(tmp_path, connected):
    with closing(open_store(tmp_path / "synthetic")) as store:
        manual = Goal("manual", "Keep charge target", NOW + timedelta(days=2))
        store.put_states(
            {
                "ev_calendar_sync_v1": {"connected": connected, "remote": {"old": {}}},
                "ev_trips_v1": {
                    "binding": "synthetic-ev",
                    "trips": {"old": distance()},
                    "pending": {"old": 1},
                },
                "trip_calendar_v1": {"series": {"old": {}}, "resolved": {"old": {}}, "selected": ["work"]},
                "goals": [
                    manual,
                    Goal("drive-old", "Old", NOW + timedelta(days=1), kind="trip"),
                    Goal("calendar-fixture", "Old", NOW + timedelta(days=1), kind="trip"),
                    Goal("journey-fixture", "Old", NOW + timedelta(days=1), kind="trip"),
                    Goal("old-unknown-id", "Old", NOW + timedelta(days=1), kind="trip"),
                ],
            }
        )
        app = application(store)
        owner = app.trips
        assert bool(owner.calendar) == connected and owner.data["selected"] == ["work"]
        assert not owner.drives and app.goals == (manual,) and not owner.editable
        assert not store.get("ev_trips_v1") and not store.get("ev_calendar_sync_v1")
        with pytest.raises(ValueError, match="Google Calendar"):
            app.upsert_goal(
                {"title": "Local", "kind": "trip", "deadline": (NOW + timedelta(days=1)).isoformat()}
            )
        async with connected_calendar(app) as fake:
            await owner.refresh_routes()
            assert app.goals == (manual,) and not fake.events
            assert [method for method, _ in fake.calls] == ["GET"]


async def test_invalid_google_edit_keeps_last_good_only_while_event_is_present(tmp_path):
    fake = SyntheticProviders()
    key = external(fake)
    with closing(open_store(tmp_path / "synthetic")) as store:
        app = application(store)
        owner = app.trips
        async with connected_calendar(app, fake):
            await owner.refresh_routes()
            old = app.goals
            assert old[0].distance_km == 40
            fake.events[key] = fake.stamp({**fake.events[key], "description": "EnergyManager: invalid"})
            assert await owner.refresh()
            await owner.refresh_routes()
            assert app.goals == old and owner.status()["blocked_imports"]
            fake.events.pop(key)
            assert await owner.refresh()
            assert not app.goals and not owner.status()["blocked_imports"]


async def test_reading_an_existing_google_calendar_keeps_times_titles_and_notes(tmp_path):
    fake = SyntheticProviders()
    existing = google_event(
        {**drive(timing="depart"), "id": "a" * 32, "title": "Custom name"}, "Personal note"
    )
    fake.events[existing["id"]] = fake.stamp(existing)
    google = {
        "id": "google-drive",
        "summary": "My delivery",
        "description": 'From: "Home"',
        "location": "Test town",
        "start": {"dateTime": "2026-11-16T08:00:00Z"},
        "end": {"dateTime": "2026-11-16T09:00:00Z"},
    }
    fake.events[google["id"]] = fake.stamp(google)
    with closing(open_store(tmp_path / "synthetic")) as store:
        app = application(store)
        app.ha = SyntheticHome()
        owner = app.trips
        owner.router = SyntheticRoutes()
        async with connected_calendar(app, fake):
            await owner.refresh_routes()
            assert {goal.title for goal in app.goals} == {"Custom name", "My delivery"}
            assert all(method == "GET" for method, _ in fake.calls)
            assert len(app.goals) == 2
            current = next(item for item in owner.drives.values() if item["title"] == "Custom name")
            edited = await owner.edit("save", {**current, "manual_km": 75}, current["id"])
            assert edited["title"] == "Custom name"
            assert fake.events[existing["id"]]["description"].startswith("Personal note")
            assert next(goal for goal in app.goals if goal.title == "Custom name").distance_km == 75


async def test_lost_google_write_reply_never_queues_a_replacement(tmp_path):
    class LostReply(SyntheticProviders):
        async def calendar(self, request):
            result = await super().calendar(request)
            if request.method == "POST":
                return web.Response(status=503)
            return result

    with closing(open_store(tmp_path / "synthetic")) as store:
        app = application(store)
        owner = app.trips
        async with connected_calendar(app, LostReply()) as fake:
            with pytest.raises(ValueError, match="unconfirmed"):
                await owner.edit("save", distance())
            assert not app.goals and not owner.drives and not owner.editable
            assert len(fake.events) == 1
            assert await owner.refresh()
            await owner.refresh_routes()
            assert len(owner.drives) == len(app.goals) == 1
            assert sum(method == "POST" for method, _ in fake.calls) == 1
