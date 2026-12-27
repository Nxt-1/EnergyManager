"""Synthetic ESS timeline evidence through the offline measurement archive."""

from datetime import UTC, datetime, timedelta

from energymanager.control import Command
from energymanager.domain import encode, json_data
from energymanager.ess_history import StrategyHistory, ess_history
from energymanager.graph_history import graph_history
from pg_fixture import archived, open_store
from energymanager.v6.activities import Intervention
from energymanager.v6.archive import pack


def test_legacy_intent_ignores_meter_direction_but_stops_at_expiry_and_supersession(tmp_path):
    store = open_store(tmp_path / "synthetic")
    origin = datetime(2026, 12, 16, 10, tzinfo=UTC)

    def at(seconds):
        return origin + timedelta(seconds=seconds)

    def command(second, power, override=True, kind="command_intent", **peak):
        body = dict(at=at(second), plan_id="past", ess_kw=power, valid_until=at(second+10),
                    peak_protection=dict(plan_id="past", ess_peak_override=override, **peak))
        store.connection.execute("INSERT INTO events(at,kind,body) VALUES(%s,%s,%s)",
                                 (at(second).isoformat(), kind, encode(body)))


    def sample(second, power, received=None):
        source = dict(entity_id="sensor.test_ess", received_at=at(received if received is not None else second))
        store.event("measurement", dict(at=at(second), quality="measured", source_readings={"ess_kw": source},
                                        ess_power_kw=power))

    store.put("v6.details.past", pack(dict(status="complete", rows=[
        dict(visible=True, intervention=Intervention("store", ((at(0), at(15)),), 1.2),
             purposes=("quarter_protection", "tariff_shift"), comparison=dict(private="unused")),
        dict(visible=False, unresolved="not verified"),
    ])))
    command(0, -1, False)
    sample(0, -1)  # Simultaneous evidence predates the new command.
    sample(1, -1)
    command(3, -1, False)
    sample(4, -1)
    sample(6, None)
    sample(8, -1)
    command(14, 2)
    sample(14.5, 2, received=13)
    sample(15, -1)
    sample(16, 2)
    command(18, 0)
    sample(19, 0)
    command(21, 0, False, unavailable="Inputs unavailable")
    command(23, 2, kind="commanded_dry_run")
    sample(24, 2)
    command(25, 2)
    sample(25, 2)
    command(26, 2, kind="protective_command")
    sample(27, 2)
    command(28, 2)
    sample(29, 2)
    result = graph_history(archived(store), at(0), at(50), at(50), 100, 5, 60, 14, False)
    history = result["ess_history"]
    assert [(s["start"] / 1000 - origin.timestamp(), s["end"] / 1000 - origin.timestamp(),
             s["evidence"]["mode"]) for s in history["spans"]] == [
        (0, 8, "tracking"), (14, 18, "protection"), (18, 21, "paused"),
        (21, 23, "restricted"), (25, 26, "protection"), (28, 33, "protection")]
    review = history["reviews"]["past"]
    assert review["status"] == "complete"
    assert len(review["rows"]) == 1
    assert review["rows"][0]["purposes"] == ("quarter_protection", "tariff_shift")
    assert "private" not in str(history)
    assert graph_history(archived(store), at(0), at(50), at(50), 100, 5, 60, 14, True)["ess_history"] == {}
    store.close()


def test_expiry_and_incomplete_reviews_do_not_create_normal_coverage(tmp_path):
    store = open_store(tmp_path / "synthetic")
    at = datetime.now(UTC)
    store.put("v6.details.past", pack(dict(status="incomplete", rows=[])))
    store.event("command_intent", dict(at=at, plan_id="past", ess_kw=0, valid_until=at+timedelta(seconds=5),
                                      peak_protection=dict(plan_id="past", ess_peak_override=False)))
    for second in (1, 6):
        store.event("measurement", dict(at=at+timedelta(seconds=second), quality="measured",
                                        source_readings={}, ess_power_kw=0))
    end = at + timedelta(minutes=1)
    history = graph_history(archived(store), at, end, end, 100, 30, 60, 14, False)["ess_history"]
    assert len(history["spans"]) == 1
    assert history["spans"][0]["end"] == (at+timedelta(seconds=5)).timestamp()*1000
    assert history["reviews"]["past"] == dict(status="incomplete", rows=[])
    coverage = [(at, at+timedelta(seconds=2)), (at+timedelta(seconds=3), end)]
    store.put("v6.details.past", pack(dict(status="incomplete", rows=[], coverage=coverage)))
    history = graph_history(archived(store), at, end, end, 100, 30, 60, 14, False)["ess_history"]
    assert history["reviews"]["past"]["coverage"] == [[a.isoformat(), b.isoformat()] for a, b in coverage]
    store.close()


ORIGIN = datetime(2026, 12, 17, 8, tzinfo=UTC)


def clock(seconds):
    return ORIGIN + timedelta(seconds=seconds)


def tick(history, second, plan="first", override=None, enabled=True, duration=5):
    command = Command(1, plan, clock(second), 0, override or 0, 1, 0, 2.5, "Synthetic control",
                      valid_until=clock(second+duration))
    history.record(command, dict(ess_peak_override=override is not None, plan_id=plan, ess_tracking=True),
                   enabled, 30)


def ranges(spans):
    return [((s["start"]/1000 - ORIGIN.timestamp()), (s["end"]/1000 - ORIGIN.timestamp()),
             s["evidence"]["mode"], s["evidence"].get("purposes")) for s in spans]


def test_restart_replacements_and_renewals_are_independent_of_meter_and_details(tmp_path, monkeypatch):
    path = tmp_path / "synthetic"
    store = open_store(path)
    archive = StrategyHistory(store)
    for i in range(18):
        archive.review(dict(plan_id=str(i), status="complete", rows=[]))
        for second in range(i*5, i*5+5):
            tick(archive, second, str(i))
    assert len(archive.recent) == 1
    assert archived(store).connection.execute("SELECT count(*) FROM state WHERE key LIKE 'ess.strategy.%'").fetchone() == (1,)
    store.close()
    store = open_store(path)
    archive = StrategyHistory(store)
    archive.review(dict(plan_id="later", status="complete", rows=[
        dict(purposes=["tariff_shift"], start=clock(-60), end=clock(120))]))
    tick(archive, 90, "later")
    tick(archive, 91, "later", 2)
    tick(archive, 93, "later", 0)
    tick(archive, 95, "later", enabled=False)
    tick(archive, 96, "later")
    tick(archive, 110, "later")
    store.close()

    def unexpected(*args):
        raise AssertionError("Compact history must not read legacy events or detailed reviews")

    monkeypatch.setattr("energymanager.ess_history._commands", unexpected)
    monkeypatch.setattr("energymanager.ess_history._reviews", unexpected)
    graph = graph_history(open_store(path), clock(20), clock(130), clock(111), 100, 30, 60, 14, False)
    assert graph["sample_count"] == 0
    assert ranges(graph["ess_history"]["spans"]) == [
        (20, 90, "tracking", []), (90, 91, "tracking", ["tariff_shift"]),
        (91, 93, "protection", ["tariff_shift"]), (93, 95, "paused", ["tariff_shift"]),
        (95, 96, "unknown", None), (96, 101, "tracking", ["tariff_shift"]),
        (110, 111, "tracking", ["tariff_shift"])]


def test_delayed_matching_review_preserves_constituent_periods_and_unreviewed_gaps(tmp_path):
    store = open_store(tmp_path / "synthetic")
    history = StrategyHistory(store)
    tick(history, 0)
    tick(history, 5)
    tick(history, 7, override=0)
    history.review(json_data(dict(plan_id="first", status="incomplete",
        coverage=[(clock(0), clock(6)), (clock(9), clock(12))], rows=[
            dict(purposes=["forecast_pv_capture"], intervention=Intervention(
                "room", ((clock(1), clock(2)), (clock(4), clock(6))), 1.5))])))
    spans = ess_history(archived(store), clock(0), clock(12), 30)["spans"]
    assert ranges(spans) == ranges(history.recent) == [
        (0, 1, "tracking", []), (1, 2, "tracking", ["forecast_pv_capture"]),
        (2, 4, "tracking", []), (4, 6, "tracking", ["forecast_pv_capture"]),
        (6, 7, "tracking", []), (7, 9, "paused", []), (9, 12, "paused", [])]
    assert [s["evidence"]["reviewed"] for s in spans] == [True]*4 + [False, False, True]
    store.close()


async def test_live_strategy_changes_on_peak_override_with_unchanged_setpoint(tmp_path, monkeypatch):
    import asyncio
    from dataclasses import replace
    from energymanager.live_peak import DirectPeak
    from energymanager.service import Application
    from test_first_slice import tiny
    from test_publication_closed_loop import result_for, scheduled_flows

    snapshot = tiny(hours=.25)
    plan = result_for(snapshot, scheduled_flows(snapshot, [0.] * len(snapshot.intervals)))
    store = open_store(tmp_path / "synthetic")
    store.put("v6.strategic", dict(plan_id=plan["id"], status="complete", rows=[]))
    app = Application(store, snapshot=snapshot, demo=False)
    app.accepted = plan
    app.ess_valid = True
    app.actuator.enabled = True  # FakeActuator only
    start = snapshot.observation.at
    app.now = lambda: app.observation.at
    direct = DirectPeak(.4, 0., 2.5, 0., snapshot.observation.ess_kwh, 0., True)
    monkeypatch.setattr(app, "live_peak_inputs", lambda at: (direct, True))
    targets = iter([None, 0., 1., None])
    monkeypatch.setattr(app.controller.peak, "reserve", lambda *args: (next(targets), 2.5))

    async def advance(seconds):
        app.observation = replace(app.observation, at=app.now()+timedelta(seconds=1), ess_power_kw=-.004)
        app.shutdown = app.now() == start + timedelta(seconds=4)

    monkeypatch.setattr(asyncio, "sleep", advance)
    await app.control_loop()
    assert [c.ess_kw for c in app.actuator.commands] == [0, 0, 1, 0]
    spans = ess_history(archived(store), start, app.now(), 30)["spans"]
    assert [s["evidence"]["mode"] for s in spans] == ["tracking", "paused", "protection", "tracking"]
    assert [s["evidence"] for s in app.state()["ess_strategies"]] == [s["evidence"] for s in spans]
    store.close()
