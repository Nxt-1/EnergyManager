"""Synthetic washer observations and isolated V6 planning. No live endpoints."""

from dataclasses import replace
from datetime import timedelta
from time import monotonic
from zoneinfo import ZoneInfo

import pytest
from test_v6_joint import fixed, prices
from test_v6_replay import START as AT, inputs
from test_washer_recording import START, SPIN, recorder, cycle  # noqa: F401

from energymanager.background import MeasuredBackground
from energymanager.domain import json_data, Snapshot
from energymanager.forecasts import demo_snapshot
from energymanager.service import Application
from energymanager.v6.assessment import retained_headroom
from energymanager.v6.capture import capture
from energymanager.v6.chronology import Sources
from energymanager.v6.evaluation import evaluate
from energymanager.v6.request import quarter
from energymanager.washer_forecast import WasherProfile, WasherRun

ZONE = ZoneInfo("Europe/Brussels")


async def test_manual_start_only_frozen_mean_and_no_request(recorder):  # noqa: F811
    first = cycle(recorder)
    app = Application(recorder.store)
    app.appliance_profiles = recorder
    before = app.planning_request_id
    identity = recorder.arm(dict(machine="washing_machine", program="whites_60"))["id"]
    recorder.ingest(identity, START, 2)
    assert recorder.wash is None
    t = START + timedelta(seconds=5)
    recorder.ingest(identity, t, 2002)
    await recorder.prepare_wash()
    run = recorder.wash
    assert run.members == [first]
    for seconds in range(5, 606, 5):
        recorder.ingest(identity, t + timedelta(seconds=seconds), 2002 if seconds < 300 else 60)
    app.now = lambda: t + timedelta(seconds=605)
    app.observation = replace(app.observation, at=app.now())
    background = MeasuredBackground(app.store)
    background.bosch = recorder.bosch
    measured = replace(app.observation, house_kw=.46)
    await background.record(measured)
    from energymanager.store import read_history
    with read_history(app.store, 10) as db:
        row = db.execute("SELECT house_w, background_w FROM background_samples").fetchone()
        assert tuple(row) == pytest.approx((460., 400.))
    snap = app.build_snapshot()
    request = capture(snap, "wash", monotonic())
    assert request.headroom() and not request.appliances
    assert run.forecast(app.now() + timedelta(seconds=16), ZONE) is None
    original = request.digest
    recorder.delete(first, {"confirmed": True, "revision": recorder.settings["revision"]})
    assert recorder.wash is run and run.profile and request.digest == original
    assert request.canonical == capture(Snapshot.from_dict(json_data(snap)), "wash", request.started).canonical
    assert request.execution_bytes.find(identity) >= 0
    assert app.planning_request_id == before
    for seconds in range(610, SPIN+1, 5):
        watts = 242 if SPIN-210 <= seconds < SPIN else 60 if seconds < SPIN else 3
        recorder.ingest(identity, t + timedelta(seconds=seconds), watts)
    after = run.forecast(t + timedelta(seconds=SPIN), ZONE)
    assert not after["points"] and sum(after["reserve_kwh"].values()) == pytest.approx(.001)
    assert app.planning_request_id == before and request.headroom()
    recorder.discard(identity)
    assert recorder.wash is None


async def test_missing_history_and_gap(recorder):  # noqa: F811
    identity = recorder.arm(dict(machine="washing_machine", program="whites_60"))["id"]
    recorder.ingest(identity, START, 2)
    t = START + timedelta(seconds=5)
    recorder.ingest(identity, t, 50)
    await recorder.prepare_wash()
    assert recorder.wash.forecast(t, ZONE) is None
    recorder.ingest(identity, t + timedelta(seconds=20), 120)
    assert not recorder.wash.valid
    recorder.delete(identity, {"confirmed": True, "revision": recorder.settings["revision"]})
    assert recorder.wash is None


def test_release_only_after_heater_settles_and_debit_prefix_once():
    curve = [(0., 2000.), (300., 40.), (2550., 0.)]
    p = WasherProfile([dict(seconds=t,power_w=w) for t,w in curve], [curve])
    run = WasherRun(dict(id="test",program="test",started_at=START), ["past"])
    run.profile = p
    def margin(seconds):
        return run.forecast(START+timedelta(seconds=seconds),ZONE)["reserve_kwh"][START.isoformat()]

    for t in range(0, 605, 5):
        run.observe(START.timestamp()+t, 2000 if t < 300 else 40, None)
        if t in (0, 300, 595):
            assert margin(t) == pytest.approx(.125)
    reduced = margin(600)
    assert reduced == pytest.approx(p.budget(600,900)) and reduced < .125
    run.observe(START.timestamp()+605, 400, None)
    run.observe(START.timestamp()+615, 40, None)
    assert margin(615) == pytest.approx(reduced-.001)
    run.observe(START.timestamp()+620, None, None)
    assert run.forecast(START+timedelta(seconds=620), ZONE) is None


def test_aggregated_passive_load_and_reserve_are_separate():
    snap = demo_snapshot(start=AT)
    at = snap.intervals[0].start
    q = quarter(at, ZONE)
    ref = capture(snap, "ref", monotonic())
    entries = [dict(id=str(n), start=at.isoformat(), points=[[0, 100], [10, 0]],
                    reserve_kwh={q.isoformat(): .02}) for n in range(2)]
    from energymanager.execution import freeze_execution
    snap = freeze_execution(snap, None, {"phase": 1}, carry_ev_acknowledgements=True)
    s = replace(snap, execution=dict(snap.execution, capture={"fixed_loads":entries}))
    req = capture(s, "mixed", monotonic())
    assert req.headroom() == {q: .04}
    assert req.opportunities == ref.opportunities
    assert Sources(req).at("house",at) == pytest.approx(Sources(ref).at("house",at)+.2)
    assert Sources(req).at("house",at+timedelta(seconds=10)) == Sources(ref).at("house",at)
    entries[1]["reserve_kwh"][q.isoformat()] = -1
    with pytest.raises(ValueError):
        capture(s, "bad", monotonic())


def test_single_trace_floor_and_partial_heater_window():
    curve = [(0., 2000.), (300., 40.), (2550., 0.)]
    p = WasherProfile([dict(seconds=t,power_w=w) for t,w in curve], [curve])
    assert p.budget(0,900) == pytest.approx(.125)
    partial = WasherProfile([dict(seconds=t,power_w=w) for t,w in curve], [curve], -895)
    assert 0 < partial.budget(-895,5) < p.budget(0,900)


def test_opposite_power_changes_preserve_historical_excess():
    points = [dict(seconds=0., power_w=1000.), dict(seconds=900., power_w=0.)]
    traces = [[(0., 2000.), (450., 0.), (900., 0.)], [(0., 0.), (450., 2000.), (900., 0.)]]
    profile = WasherProfile(points, traces)
    assert profile.excess[0.] == pytest.approx(.125)
    assert profile.excess[600.] == pytest.approx(300 / 3600)
    assert profile.budget(0, 900) == pytest.approx(.125 + .05 * .375 + .0125)


@pytest.mark.parametrize("movable", [True,False])
def test_maximum_headroom_within_physical_limits(movable):
    args = prices(inputs(house=2.4, ess=7, monthly_peak_kw=2.5), .3)
    if not movable:
        args["caps"] = replace(args["caps"], battery_discharge_kw=0., ac_charge_kw=0.)
    q = quarter(AT, ZONE)
    args["context"]["headroom_kwh"] = {q.isoformat(): .1}
    model = fixed(args)
    result = evaluate(model, model.req.deadline)
    remaining = retained_headroom(model.req, result.audit, model.caps)
    assert remaining == pytest.approx(.1 if movable else .625-2.4*870/3600)
    assert model.caps[q] == pytest.approx(.625)
    assert result.audit.bill.capacity == 0
    assert result.objective_delta == pytest.approx(0.,abs=1e-8)


def test_uncertainty_does_not_change_peak_proof_or_start_domain():
    from energymanager.v6.joint import Joint
    from energymanager.v6.request import Request
    from energymanager.v6.scheduling import steady
    from test_v6_service import trade

    args = trade()
    baseline = Request.capture(**args)
    args["context"]["headroom_kwh"] = {baseline.start.isoformat(): .3}
    req = Request.capture(**args)
    assert req.opportunities == baseline.opportunities
    from energymanager.v6.service import Scope
    assert Joint(req, (("flex", req.start),), scope=Scope.capture(req), objective="peak", cover=True).retained is None
    orders = list(steady(req, (("flex", req.start),), False))
    assert any(any(c.amps and c.at == req.start+timedelta(minutes=15) for c in order.commands) for order in orders)
    assert any(any(c.amps and c.at == req.start for c in order.commands) for order in orders)
