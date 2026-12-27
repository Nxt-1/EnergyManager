"""Synthetic drives/routes only; no installation data or provider requests."""

from dataclasses import replace
from copy import deepcopy
from datetime import UTC, datetime, timedelta

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer

import pytest

from energymanager.adapters import HomeAssistantAdapter
from energymanager.domain import Goal
from energymanager.trip_places import TripPlaces
from energymanager.routing import RouteLeg, RoutingUnavailable
from energymanager.service import Application
from energymanager.store import Store
from energymanager.trip_recurrence import google_rule, occurrences, parse_google_rule


class SyntheticHome:
    async def entity_state(self, identity):
        assert identity == "zone.home"
        return {"attributes": {"latitude": 51.2, "longitude": 4.4}}


class SyntheticRoutes:
    def __init__(self):
        self.duration = 3600
        self.fail = False
        self.calls = []

    async def leg(self, origin, destination, at, *, traffic_aware):
        self.calls.append((origin, destination, at, traffic_aware))
        if self.fail:
            raise RoutingUnavailable("Synthetic outage")
        return RouteLeg(40, self.duration)


@pytest.fixture
def app(tmp_path):
    store = Store(tmp_path / "synthetic.sqlite")
    application = Application(store)
    application.now = lambda: datetime(2026, 11, 12, 9, tzinfo=UTC)
    application.ha = SyntheticHome()
    application.trips.router = SyntheticRoutes()
    application.goals = ()
    yield application
    store.close()


def test_connected_projection_persists_only_new_return_timestamp(app, monkeypatch):
    from energymanager.trip_calendar import TripCalendar

    old = (app.now() - timedelta(hours=2)).isoformat()
    app.trips.data.update(enabled=True, returned_through=old)
    app.trips.save()
    app.trips = TripCalendar(app)
    assert app.trips.returned_through == old
    writes = []
    put = app.store.put

    def record(key, value):
        writes.append(key)
        put(key, value)

    monkeypatch.setattr(app.store, "put", record)
    app.observation = replace(app.observation, at=app.now(), ev_state_known=True, connected=True, quality="measured")
    app.trips.project()
    app.trips.project()
    assert writes.count("trip_returned_through") == 1
    assert "trip_calendar_v1" not in writes
    assert TripCalendar(app).returned_through == app.now().isoformat()


def drive(**changes):
    return {
        "mode": "routed",
        "origin": "Home",
        "destination": "Synthetic city",
        "timing": "fixed",
        "start": "2026-11-15T09:00:00+00:00",
        "end": "2026-11-15T09:30:00+00:00",
        "manual_km": None,
        **changes,
    }


@pytest.mark.asyncio
async def test_last_good_manual_distance_warning_and_use_calculated(app):
    owner = app.trips
    first = owner.upsert(drive(manual_km=77))
    await owner.refresh_routes()
    assert app.goals[0].distance_km == 77
    last_good = app.goals[0]
    assert owner.data["resolved"][first["id"]]["warning"]
    notices = len(owner.trips.state["notices"])
    await owner.refresh_routes()
    assert len(owner.trips.state["notices"]) == notices
    app.trips.router.fail = True
    edited = owner.upsert(
        {**first, "destination": "Broken address", "revision": first["revision"]}, first["id"]
    )
    await owner.refresh_routes()
    assert app.goals[0].distance_km == 77
    assert owner.data["resolved"][first["id"]]["error"]
    assert app.goals[0] == last_good
    app.trips.router.fail = False
    owner.upsert({**edited, "manual_km": None}, first["id"])
    await owner.refresh_routes()
    assert app.goals[0].distance_km == 40


@pytest.mark.asyncio
async def test_warning_strict_threshold_and_distance_only_has_no_route(app):
    app.trips.router.duration = 2400
    first = app.trips.upsert(drive())
    await app.trips.refresh_routes()
    assert not app.trips.data["resolved"][first["id"]]["warning"]  # Exactly ten minutes.
    app.trips.router.duration = 2401
    app.trips.upsert(first, first["id"])
    await app.trips.refresh_routes()
    assert app.trips.data["resolved"][first["id"]]["warning"]
    calls = len(app.trips.router.calls)
    item = app.trips.upsert(drive(mode="distance_only", origin=None, destination=None, manual_km=30))
    await app.trips.refresh_routes()
    assert len(app.trips.router.calls) == calls
    assert app.trips.data["resolved"][item["id"]]["duration_seconds"] is None


@pytest.mark.asyncio
async def test_referee_changes_deletions_disappearance_and_legacy_replacement(app):
    owner = app.trips
    owner.enable()
    event = {
        "key": "synthetic-match",
        "start": "2026-11-15T12:00:00+00:00",
        "location": "Synthetic stadium",
        "title": "Match",
    }
    owner.sources("referee", [event], True)
    match = next(iter(owner.data["matches"].values()))
    legacy = Goal(
        "calendar-" + match["id"],
        "Old referee",
        datetime(2026, 11, 15, 12, tzinfo=UTC),
        kind="trip",
        distance_km=80,
    )
    manual = Goal("unrelated-manual", "Keep me", datetime(2026, 11, 16, tzinfo=UTC))
    app.goals = (legacy, manual)
    app.trips.router.fail = True
    await owner.refresh_routes()
    assert legacy in app.goals
    app.trips.router.fail = False
    owner.force_routes = True
    await owner.refresh_routes()
    assert len([g for g in app.goals if g.kind == "trip"]) == 2
    assert manual in app.goals and legacy not in app.goals
    outward = owner.trips.state["trips"][owner.leg_id(match["id"], "out")]
    back = owner.trips.state["trips"][owner.leg_id(match["id"], "back")]
    assert outward["start"] == "2026-11-15T09:59:00+00:00"
    assert back["start"] == "2026-11-15T14:30:00+00:00"
    owner.delete(outward["id"])
    await owner.refresh_routes()
    assert owner.trips.state["trips"][outward["id"]]["deleted"]
    owner.sources("referee", [{**event, "location": "Other stadium"}], True)
    await owner.refresh_routes()
    assert not owner.trips.state["trips"][outward["id"]]["deleted"]
    assert any(n["kind"] == "match_changed" for n in owner.trips.state["notices"].values())
    owner.sources("referee", [], False)
    assert not match["missing"]
    owner.sources("referee", [], True)
    current = owner.data["matches"][match["id"]]
    assert current["missing"] and len([g for g in app.goals if g.kind == "trip"]) == 2
    owner.match_action(match["id"], "remove")
    assert not [g for g in app.goals if g.kind == "trip"]


@pytest.mark.asyncio
async def test_away_continuity_and_actual_home_return_survives_disconnect(app):
    owner = app.trips
    first = owner.upsert(drive(destination="Away A"))
    second = owner.upsert(
        drive(
            origin="Away A",
            destination="Away B",
            start="2026-11-16T09:00:00+00:00",
            end="2026-11-16T10:00:00+00:00",
        )
    )
    await owner.refresh_routes()
    assert all(g.return_at is None for g in app.goals)
    third = owner.upsert(
        drive(
            origin="Away B",
            destination="Home",
            start="2026-11-17T09:00:00+00:00",
            end="2026-11-17T10:00:00+00:00",
        )
    )
    await owner.refresh_routes()
    assert all(g.return_at.isoformat() == third["end"] for g in app.goals)
    now = datetime(2026, 11, 16, 12, tzinfo=UTC)
    app.now = lambda: now
    app.observation = replace(
        app.observation, at=now, connected=True, ev_state_known=True, quality="measured"
    )
    owner.project()
    assert {g.id for g in app.goals} == {"drive-" + third["id"]}
    app.observation = replace(app.observation, connected=False)
    owner.project()
    assert not {"drive-" + first["id"], "drive-" + second["id"]} & {g.id for g in app.goals}


@pytest.mark.asyncio
async def test_distant_match_routes_once_without_traffic(app):
    app.trips.enable()
    app.trips.sources(
        "referee",
        [
            {
                "key": "far",
                "start": "2027-07-01T12:00:00+00:00",
                "location": "Far stadium",
                "title": "Far match",
            }
        ],
        True,
    )
    await app.trips.refresh_routes()
    calls = len(app.trips.router.calls)
    assert calls and all(not item[3] for item in app.trips.router.calls)
    await app.trips.refresh_routes()
    assert len(app.trips.router.calls) == calls


def test_recurrence_split_and_independent_reverse(app):
    owner = app.trips
    master = owner.upsert(drive(rule={"weeks": 1, "weekdays": [6], "until": None}))
    children = [t for t in owner.trips.state["trips"].values() if t.get("series") == master["id"]]
    assert children
    first = children[0]
    reverse = owner.reverse(first["id"], False, True)
    assert reverse["id"] != master["id"]
    assert reverse["template"]["origin"] == first["destination"]
    owner.upsert(
        {**first, "rule": master["rule"], "scope": "following", "destination": "New destination"}, first["id"]
    )
    assert owner.data["series"][master["id"]]["cutoff"] == first["occurrence"]
    assert reverse["id"] in owner.data["series"]


def test_wall_recurrence_dst_and_google_rule_roundtrip():
    master = {
        "id": "a" * 32,
        "start": "2026-10-18T07:00:00+00:00",
        "end": "2026-10-18T08:00:00+00:00",
        "timezone": "Europe/Brussels",
        "rule": {"weeks": 1, "weekdays": [6], "until": None},
        "template": {},
    }
    items = occurrences(master, datetime(2026, 10, 18, tzinfo=UTC), datetime(2026, 11, 2, tzinfo=UTC))
    assert [item["start"][11:16] for item in items] == ["07:00", "08:00", "08:00"]
    assert parse_google_rule(google_rule(master), "Europe/Brussels") == master["rule"]
    assert parse_google_rule(["RRULE:FREQ=WEEKLY;WKST=SU"], "Europe/Brussels", master["start"])[
        "weekdays"
    ] == [6]


@pytest.mark.asyncio
async def test_arrive_by_near_now_and_source_snapshots_do_not_self_wake(app):
    owner = app.trips
    owner.router.duration = 300
    item = owner.upsert(
        drive(timing="arrive", start="2026-11-12T08:30:00+00:00", end="2026-11-12T09:30:00+00:00")
    )
    await owner.refresh_routes()
    assert owner.data["resolved"][item["id"]]["start"] == "2026-11-12T09:24:00+00:00"
    event = {"key": "stable", "start": "2026-11-15T12:00:00+00:00", "location": "Stadium", "title": "Match"}
    owner.sources("synthetic", [event], True)
    owner.wake.clear()
    owner.sources("synthetic", [event], True)
    assert not owner.wake.is_set()


@pytest.mark.asyncio
async def test_same_endpoint_manual_distance_and_snapshot_withdrawals_count_once(app):
    app.trips.upsert(drive(origin="Home", destination="Home", manual_km=77))
    await app.trips.refresh_routes()
    snapshot = app.build_snapshot()
    assert sum(interval.withdrawal_kwh for interval in snapshot.intervals) == pytest.approx(77 * 0.18)
    with pytest.raises(ValueError, match="Enter departure and return times"):
        app.trips.upsert(drive(origin="Home", destination="Home", manual_km=77, timing="depart"))


KICKOFF = datetime(2026, 11, 15, 12, tzinfo=UTC)
PRIVATE = "https://synthetic.invalid/SECRET?address=PRIVATE-STREET"


def fixture(key="one", location="PRIVATE-STREET"):
    return {"key": key, "title": key, "start": KICKOFF.isoformat(), "location": location}


async def test_live_home_coordinates_avoid_http_for_both_referee_drives(app):
    reads = []

    async def read_home(request):
        reads.append(request.path)
        if len(reads) > 1:
            return web.Response(status=503)
        return web.json_response({"entity_id": "zone.home", "attributes": {"latitude": 51.2, "longitude": 4.4}})

    server = web.Application()
    server.router.add_get("/states/zone.home", read_home)
    async with TestServer(server) as endpoint, HomeAssistantAdapter(str(endpoint.make_url("")), {}) as ha:
        app.ha = ha
        ha.subscribed = True
        app.configure_input_entities()
        stream = ha.subscription
        owner = app.trips
        await owner.estimate(drive())
        assert owner.router.calls.pop()[0] == (51.2, 4.4)
        assert reads == ["/states/zone.home"]

        stream.update(stream.epoch, {"a": {"zone.home": {
            "s": "0", "a": {"latitude": 50.5, "longitude": 3.5}}}}, app.now())
        stream.ready = True
        owner.enable()
        owner.sources("referee", [fixture()], True)
        await owner.refresh_routes()
        assert len(reads) == 1
        assert [(a, b) for a, b, _, _ in owner.router.calls] == [
            ((50.5, 3.5), "PRIVATE-STREET"), ((50.5, 3.5), "PRIVATE-STREET"), ("PRIVATE-STREET", (50.5, 3.5))]

        stream.update(stream.epoch, {"c": {"zone.home": {"+": {"a": {"longitude": 4.0}}}}}, app.now())
        await owner.estimate(drive())
        assert owner.router.calls[-1][0] == (50.5, 4.0)
        assert len(reads) == 1

        # Do not use a previous connection's coordinates while a new subscription is starting.
        stream.ready = False
        with pytest.raises(RoutingUnavailable) as failure:
            await owner.estimate(drive())
        assert failure.value.code == "home_location" and len(reads) == 2


async def test_invalid_live_home_coordinates_never_reach_the_router(app):
    app.ha = HomeAssistantAdapter("http://127.0.0.1", {})
    app.ha.subscribed = app.ha.subscription.ready = True
    app.ha.subscription.rows["zone.home"] = {"entity_id": "zone.home", "attributes": {"latitude": 1000, "longitude": 5}}
    with pytest.raises(RoutingUnavailable) as failure:
        await app.trips.estimate(drive())
    assert failure.value.code == "home_location" and not app.trips.router.calls


async def test_independent_match_diagnostics_and_fixed_backoff(app, caplog):
    owner = app.trips
    owner.enable()
    owner.sources("referee", [fixture(), fixture("two", "Other"), fixture("three", "")], True)

    async def leg(origin, destination, *args, **kwargs):
        if destination == "PRIVATE-STREET":
            raise RoutingUnavailable(PRIVATE, code="access_denied", http_status=403)
        if origin == "Other":
            raise RoutingUnavailable(PRIVATE, code="quota", http_status=429)
        return RouteLeg(10, 600)

    owner.router.leg = leg
    await owner.refresh_routes()
    first, second, third = owner.status()["matches"]
    assert first["failure"] == dict(leg="outbound", stage="routes", code="access_denied", http_status=403)
    assert second["failure"] == dict(leg="return", stage="routes", code="quota", http_status=429)
    assert third["failure"]["code"] == "destination" and third["failure"]["stage"] == "venue"
    assert not app.goals and not owner.trips.pending()
    for match in (first, second, third):
        assert match.pop("event")["title"]
        assert not match["projected_legs"] and match["last_attempt"] == app.now().isoformat()
        assert match["retry_at"] == (app.now() + timedelta(minutes=5)).isoformat()
        evidence = str(match) + caplog.text + str(owner.trips.state["notices"])
        assert all(secret not in evidence for secret in ("SECRET", "PRIVATE-STREET", "synthetic.invalid"))

    now = app.now()
    app.now = lambda: now
    await owner.refresh_routes()
    assert owner.status()["matches"][0]["failures"] == 1
    for minutes in (10, 20, 40, 80, 160, 240, 240):
        now = datetime.fromisoformat(owner.status()["matches"][0]["retry_at"])
        await owner.refresh_routes()
        assert owner.status()["matches"][0]["retry_at"] == (now + timedelta(minutes=minutes)).isoformat()
    owner.match_action(first["id"], "regenerate")
    assert owner.status()["matches"][0]["queued"]
    owner.router = SyntheticRoutes()
    await owner.refresh_routes()
    recovered, unchanged, _ = owner.status()["matches"]
    assert recovered["projected_legs"] == ["outbound", "return"]
    assert not recovered["queued"] and not recovered["regenerate"]
    assert not {"failure", "error", "retry_at", "failures"}.intersection(recovered)
    assert unchanged["failure"] == second["failure"]


@pytest.mark.parametrize("error,code", [
    (TimeoutError(PRIVATE), "timeout"),
    (aiohttp.ClientConnectionError(PRIVATE), "connection"),
    (ValueError(PRIVATE), "invalid_response"),
    (RoutingUnavailable(PRIVATE, code="provider", http_status=503), "provider"),
    (RoutingUnavailable(PRIVATE, code="request_rejected", http_status=400), "request_rejected"),
    (RoutingUnavailable(PRIVATE, code="no_route"), "no_route"),
    (RoutingUnavailable(PRIVATE, code=PRIVATE, http_status=999), "unavailable"),
])
async def test_match_route_error_allowlist(app, error, code):
    owner = app.trips
    owner.sources("referee", [fixture()], True)

    async def leg(*args, **kwargs):
        raise error

    owner.router.leg = leg
    await owner.refresh_routes()
    failure = owner.status()["matches"][0]["failure"]
    assert failure["code"] == code and failure["stage"] == "routes"
    assert PRIVATE not in str(failure)


async def test_coordinates_key_timing_and_legacy_match(app):
    owner = app.trips
    owner.sources("referee", [fixture()], True)
    match, = owner.data["matches"].values()
    match.update(error="Routes unavailable", retry_at=(app.now() + timedelta(hours=2)).isoformat())
    await owner.refresh_routes()
    legacy, = owner.status()["matches"]
    assert "failure" not in legacy and "last_attempt" not in legacy
    home = app.ha
    app.ha = None
    owner.match_action(match["id"], "regenerate")
    await owner.refresh_routes()
    assert owner.status()["matches"][0]["failure"]["stage"] == "home"

    class InvalidHome:
        async def entity_state(self, identity):
            return {"attributes": {"latitude": 1000, "longitude": 5}}

    app.ha = InvalidHome()
    owner.force_routes = True
    await owner.refresh_routes()
    assert owner.status()["matches"][0]["failure"]["code"] == "home_location"
    app.ha = home
    owner.router = None
    owner.force_routes = True
    await owner.refresh_routes()
    assert owner.status()["matches"][0]["failure"]["code"] == "credentials"

    class Unstable:
        duration = 0

        async def leg(self, *args, **kwargs):
            self.duration += 180
            return RouteLeg(10, self.duration)

    owner.router = Unstable()
    owner.force_routes = True
    await owner.refresh_routes()
    assert owner.status()["matches"][0]["failure"]["code"] == "traffic_timing"
    app.now = lambda: KICKOFF - timedelta(hours=1, minutes=5)
    owner.router = SyntheticRoutes()
    await owner.refresh_routes()
    failure = owner.status()["matches"][0]["failure"]
    assert failure["stage"] == "timing" and failure["code"] == "past_departure"
    assert not owner.trips.pending()


@pytest.mark.parametrize("status,expected", [
    (403, "access_denied"), (429, "quota"), (400, "request_rejected"),
    (500, "provider"), (200, "invalid_response"),
])
async def test_optional_places_and_atomic_return_failure(app, status, expected, caplog):
    owner = app.trips
    owner.enable()
    owner.sources("referee", [fixture()], True)
    calls = []
    fail_return = True
    recovered = False

    async def leg(origin, destination, *args, **kwargs):
        calls.append("back" if isinstance(origin, str) else "out")
        if calls[-1] == "back" and fail_return:
            raise RoutingUnavailable(PRIVATE, code="no_route")
        return RouteLeg(40, 1800, "synthetic-place")

    async def details(request):
        calls.append("places")
        if recovered:
            return web.json_response({"id": "test", "formattedAddress": "Venue", "displayName": {"text": "City"}})
        return web.json_response({"error": PRIVATE, "addressComponents": [None]}, status=status)

    server = web.Application()
    server.router.add_get("/places/synthetic-place", details)
    owner.router.leg = leg
    async with TestServer(server) as endpoint, aiohttp.ClientSession() as session:
        owner.places = lambda: TripPlaces(session, "SECRET", str(endpoint.make_url("/")).rstrip("/"))
        await owner.refresh_routes()
        match, = owner.status()["matches"]
        assert match["failure"]["leg"] == "return" and not owner.trips.pending() and not app.goals
        assert not owner.data["resolved"] and not owner.trips.state["trips"]
        fail_return = False
        calls.clear()
        owner.force_routes = True
        await owner.refresh_routes()
        assert calls == ["out", "out", "places", "back"]
        match, = owner.status()["matches"]
        assert "error" not in match and match["projected_legs"] == ["outbound", "return"]
        assert match["place_warning"] == dict(
            leg="outbound", stage="places", code=expected, http_status=status if status != 200 else None
        )
        assert "SECRET" not in str(match) + str(owner.trips.state["notices"]) + caplog.text
        assert len(app.goals) == len(owner.trips.pending()) == 2
        assert any(t["title"] == "Drive to PRIVATE-STREET" for t in owner.trips.pending())
        for trip in owner.trips.pending():
            owner.trips.acknowledge(trip["id"], trip["revision"])
        before = deepcopy((owner.trips.state, owner.data["resolved"], app.goals))
        fail_return = True
        owner.sources("referee", [fixture(location="New venue")], True)
        owner.force_routes = True
        await owner.refresh_routes()
        match, = owner.status()["matches"]
        assert match["failure"]["leg"] == "return" and "place_warning" not in match
        assert match["projected_legs"] == ["outbound", "return"]
        assert before == (owner.trips.state, owner.data["resolved"], app.goals)
        assert not owner.trips.pending()
        fail_return = False
        owner.match_action(match["id"], "regenerate")
        await owner.refresh_routes()
        assert owner.status()["matches"][0]["place_warning"]["code"] == expected
        recovered = True
        owner.force_routes = True
        await owner.refresh_routes()
        assert "place_warning" not in owner.status()["matches"][0]
        assert any(t["title"] == "Drive to City" for t in owner.trips.pending())


@pytest.mark.parametrize("seconds", [0, 1])
async def test_expiry_rejects_regeneration_and_clears_queued_work(app, seconds):
    owner = app.trips
    owner.sources("referee", [fixture()], True)
    owner.router.fail = True
    await owner.refresh_routes()
    match, = owner.status()["matches"]
    cutoff = KICKOFF + timedelta(hours=3)
    app.now = lambda: cutoff - timedelta(microseconds=1)
    owner.match_action(match["id"], "regenerate")
    assert owner.status()["matches"][0]["queued"]
    app.now = lambda: cutoff + timedelta(seconds=seconds)
    await owner.refresh_routes()
    with pytest.raises(ValueError, match="three hours"):
        owner.match_action(match["id"], "regenerate")
    stored = app.store.get("trip_calendar_v1", {})["matches"][match["id"]]
    assert not stored["regenerate"] and "retry_at" not in stored and stored["failure"] == match["failure"]
    assert owner.status()["matches"][0]["expired"] and len(owner.router.calls) == 1


@pytest.mark.parametrize("change", ["source", "key", "expired", "missing"])
@pytest.mark.parametrize("fails", [True, False])
async def test_stale_match_attempt_is_discarded(app, change, fails):
    owner = app.trips
    owner.sources("referee", [fixture()], True)

    async def leg(origin, destination, *args, **kwargs):
        if isinstance(origin, str):
            if change == "source":
                owner.sources("referee", [fixture(location="New venue")], True)
            elif change == "key":
                owner.maps_key = "replacement"
                owner.maps_key = ""
            elif change == "missing":
                owner.sources("referee", [], True)
            else:
                app.now = lambda: KICKOFF + timedelta(hours=3)
            if fails:
                raise TimeoutError(PRIVATE)
        return RouteLeg(10, 1800)

    owner.router.leg = leg
    await owner.refresh_routes()
    match, = owner.status()["matches"]
    assert not {"error", "failure", "retry_at"}.intersection(match)
    assert not owner.trips.pending() and not owner.data["resolved"]
    if change == "expired":
        assert match["expired"] and not match["queued"] and not match["regenerate"]
