"""Synthetic physical controls. No planning search, automatic approval or activation."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from time import monotonic
from zoneinfo import ZoneInfo

import pytest

from energymanager.domain import Capabilities, Goal, Observation, Policy, daily_goals
from energymanager.ess_reserve import EssReserve
from energymanager.ev_timing import CURRENT_EXECUTION_PROTOCOL, PHASE_SWITCH_SECONDS
from energymanager.v6.delivery import Allowance, PowerSpan, directional_kwh
from energymanager.v6.replay import Candidate, Command, Dispatch, replay
from energymanager.v6.request import Appliance, Event, Period, Reading, Request, Series, quarter
from energymanager.v6.transport import audit_in_worker, match_reply, pack, unpack, peak_resident_bytes
from energymanager.worker import PlanningWorker

START = datetime(2026, 10, 24, 10, 0, 30, tzinfo=UTC)
WEEK = timedelta(hours=168)
SEC = timedelta(seconds=1)
MIN = 60 * SEC


def inputs(at=START, *, ev=40.0, ess=7.0, prefix=0.0, ac=0.0, dc=0.0, house=1.0, charger=None, **options):
    observation = Observation(
        at, ev, ess, True, house, ac, dc, quarter_import_kwh=prefix, quality="SYNTHETIC"
    )
    sources = {
        "ess_kwh": "kWh",
        "ev_kwh": "kWh",
        "ev_power_kw": "kW",
        "monthly_peak_kw": "kW",
        "quarter_import_kwh": "kWh",
    }
    rates = {"house": house, "pv_ac": ac, "pv_dc": dc, "purchase": -0.1, "sale": -0.2}
    return dict(
        identity="test",
        revision=1,
        start=at,
        started=monotonic(),
        caps=Capabilities(),
        policy=Policy(),
        observation=replace(observation, **options),
        epoch="test-epoch",
        goals=(),
        reserve=EssReserve(),
        execution=dict(
            protocol=CURRENT_EXECUTION_PROTOCOL,
            phase_switch_seconds=PHASE_SWITCH_SECONDS,
            initial_phase=1,
            charger=charger or {},
            commitment_until=at.isoformat(),
            commitments=[],
        ),
        context=dict(sources={k: k for k in sources}, permissions=[], curtail_ac=False, curtail_dc=False),
        readings=tuple(
            Reading(
                k,
                k,
                "test-epoch",
                unit,
                getattr(replace(observation, **options), k),
                at - i * SEC,
                at,
                at + 30 * SEC,
            )
            for i, (k, unit) in enumerate(sources.items())
            if k != "ev_kwh" or options.get("ev_state_known", True)
        ),
        appliances=(),
        series=tuple(
            Series(
                k,
                "fixture",
                "EUR/kWh" if k in ("purchase", "sale") else "kW",
                at,
                "v1",
                (Period(at, at + WEEK, v),),
            )
            for k, v in rates.items()
        ),
    )


def idle(req, **kw):
    return Candidate(
        req.digest,
        req.digest,
        (Command("off", req.start, 0, 0),),
        (),
        (Dispatch(req.start, req.end, 0, 1, **kw),),
    )


def check(req, candidate=None):
    return replay(req, req, candidate or idle(req))


def test_01_frozen_correction_worker_roundtrip():
    args = inputs()
    req = Request.capture(**args)
    raw = req.canonical
    args["execution"]["charger"]["pending"] = {"phase": {"value": 2}}
    args["context"]["permissions"].append({"id": "new"})
    assert req.canonical == raw and not json.loads(req.context_bytes)["permissions"]
    source = req.series[0]
    corrected = replace(source, periods=(replace(source.periods[0], value=2.0),))
    eff = req.derive("bias", (corrected, *req.series[1:]))
    assert eff.previous_digest == req.digest and eff.changes and eff.deadline == req.deadline
    c = replace(idle(req), effective=eff.digest, dispatch=(Dispatch(req.start, req.end, 0, 2),))
    message = pack(req, eff, c)
    received = unpack(message, req.deadline)
    assert received == (req, eff, c)
    assert replay(*received).ess_end == 7
    for bad in (replace(eff, revision=2), replace(eff, execution_bytes="{}"), replace(eff, changes=())):
        with pytest.raises(ValueError):
            replay(req, bad, replace(c, effective=bad.digest))
    with pytest.raises(ValueError):
        req.derive("renew", (replace(corrected, issued=req.start - SEC), *req.series[1:]))
    with pytest.raises(ValueError):
        unpack(dict(message, deadline=req.deadline + 1), req.deadline)
    with pytest.raises(ValueError):
        unpack(dict(message, revision=2), req.deadline)


@pytest.mark.parametrize("at,count", [(START, 2), (datetime(2026, 3, 28, 0, 3, tzinfo=UTC), 0)])
def test_01_utc_dst_partial_month_and_endpoint(at, count):
    args = inputs(at)
    args["goals"] = (Goal("end", "closing", at + WEEK),)
    req = Request.capture(**args)
    result = check(req)
    zone = ZoneInfo("Europe/Brussels")
    day = (at + timedelta(days=1)).date()
    contacts = [q.astimezone(zone) for q, _ in result.imports_kwh]
    assert len([q for q in contacts if q.date() == day and q.hour == 2 and q.minute == 15]) == count
    assert len(contacts) == 673 and sum(v for _, v in result.imports_kwh) == pytest.approx(168)
    assert result.checkpoints[-1].at == req.end
    assert max(s.end - s.start for s in result.segments) == 15 * MIN
    assert len(daily_goals(at, at + WEEK, Policy(daily_time="02:30"), ())) == 7
    if not count:
        assert len(result.monthly_kw) == 2


def test_01_native_edges_and_distinct_contacts():
    args = inputs()
    edge = START + 127 * SEC
    tariff = args["series"][-1]
    args["series"] = (
        *args["series"][:-1],
        replace(tariff, periods=(Period(START, edge, -0.2), Period(edge, START + WEEK, -0.15))),
    )
    args["context"]["permissions"] = [dict(id="grant", expiry=edge)]
    req = Request.capture(**args, events=(Event(edge, "availability", "plug"),), hold=edge)
    result = check(req)
    assert {"availability", "expiry", "hold", "sale"} <= {e.kind for e in result.events if e.at == edge}
    assert edge not in req.opportunities and any(s.end == edge for s in result.segments)
    c = idle(req)
    split = replace(c, dispatch=(Dispatch(START, edge, 0, 1), Dispatch(edge, req.end, 0, 1)))
    assert check(req, split).imports_kwh == result.imports_kwh


@pytest.mark.parametrize(
    "fault",
    [
        "epoch",
        "available",
        "unit",
        "source",
        "valid_until",
        "issued",
        "future",
        "gap",
        "overlap",
        "missing",
        "negative",
        "nan",
        "rollover",
        "protocol",
        "phase",
        "pending",
    ],
)
def test_02_invalid_sources(fault):
    args = inputs(prefix=0.11 if fault == "rollover" else 0)
    args["caps"] = Capabilities(grid_connection_kw=12)
    reading = args["readings"][0]
    if fault in ("epoch", "available", "unit", "source", "valid_until"):
        bad = {
            "epoch": "other",
            "available": False,
            "unit": "W",
            "source": "bad",
            "valid_until": START - SEC,
        }[fault]
        args["readings"] = (replace(reading, **{fault: bad}), *args["readings"][1:])
    if fault == "protocol":
        args["execution"]["protocol"] = 2
    if fault == "phase":
        args["execution"]["initial_phase"] = 2
    if fault == "pending":
        args["execution"]["charger"]["pending"] = {"current": {"value": 99, "requested_at": START}}
    source = args["series"][0]
    if fault in ("issued", "future"):
        source = replace(source, issued=START + SEC if fault == "future" else START - WEEK)
    if fault in ("gap", "overlap"):
        source = replace(
            source,
            periods=(
                Period(START, START + MIN, 1.0),
                Period(START + (61 if fault == "gap" else 59) * SEC, START + WEEK, 1.0),
            ),
        )
    if fault in ("negative", "nan"):
        source = replace(
            source, periods=(Period(START, START + WEEK, -1.0 if fault == "negative" else float("nan")),)
        )
    args["series"] = (source, *args["series"][1:])
    if fault == "missing":
        args["series"] = args["series"][:-1]
    with pytest.raises(ValueError):
        Request.capture(**args)


def test_02_current_prefix_at_reading_not_cache_evaluation():
    args = inputs(prefix=0.1)
    args["caps"] = Capabilities(grid_connection_kw=12)
    readings = args["readings"]
    with pytest.raises(ValueError, match="quarter"):
        Request.capture(**args)
    args["readings"] = tuple(
        replace(r, sampled=START) if r.field == "quarter_import_kwh" else r for r in readings
    )
    req = Request.capture(**args)
    assert check(req).imports_kwh[0][1] == pytest.approx(0.1 + 870 / 3600)


def test_03_balance_conversion_meter_effect_and_hidden_peak():
    args = inputs(house=2.0, ac=0.2, dc=2.0)
    req = Request.capture(**args)
    edge = START + SEC
    first = Dispatch(START, edge, 0, 0.85, dc_store=1, dc_invert=1, ac_out=0.95, charge=0.98)
    rest = Dispatch(edge, req.end, 0, 0, export_kw=0.1, dc_invert=2, ac_out=1.9)
    c = replace(idle(req), dispatch=(first, rest))
    audit = check(req, c)
    assert audit.ess_end == pytest.approx(7 + 0.98 / 3600)
    assert audit.imports_kwh[0][1] == pytest.approx(0.85 / 3600)
    for fault in [
        dict(dc_store=2, charge=1.96),
        dict(charge=1),
        dict(ac_out=2.6),
        dict(ac_in=0.1),
        dict(discharge=0.1),
        dict(export_kw=0.01),
        dict(import_kw=18),
        dict(import_kw=-1),
        dict(import_kw=float("nan")),
        dict(unused_ac=0.1),
    ]:
        with pytest.raises(ValueError):
            check(req, replace(c, dispatch=(replace(first, **fault), rest)))
    with pytest.raises(ValueError, match="limit"):
        check(req, replace(c, dispatch=(first, replace(rest, export_kw=18))))


@pytest.mark.parametrize("stock", [0.1, 0.7, 1.0, 2.8, 2.80001, 4.0])
def test_04_measured_stock_and_reserve(stock):
    args = inputs(ess=stock)
    args["caps"] = Capabilities(ess_lower_soc_percent=5)
    reserve = args["reserve"]
    used = START - 10 * MIN
    reserve.requested(used, 30.0)
    reserve.observe(used, stock, 2.8, 0.0)
    assert json.loads(Request.capture(**args).context_bytes)["recovery"] is None
    reserve.observe(used, stock, 2.8, 0.5)
    args["reserve"] = EssReserve(reserve.used_at)
    req = Request.capture(**args)
    assert check(req).ess_end == stock
    recovery = json.loads(req.context_bytes)["recovery"]
    if stock < 2.8:
        assert recovery["solar_wait_until"] == (used + 180 * MIN).isoformat()
    else:
        assert recovery is None
    edge = START + MIN
    c = replace(
        idle(req),
        dispatch=(Dispatch(START, edge, 0, 0.05, ac_out=0.95, discharge=1), Dispatch(edge, req.end, 0, 1)),
    )
    if stock < 3:
        with pytest.raises(ValueError, match="reserve|stock"):
            check(req, c)
    else:
        assert check(req, c).ess_end < stock
    args["reserve"].observe(START, 2.8, 2.8, 0.0)
    assert args["reserve"].used_at is None


def test_04_08_directional_history_replacement_and_gaps():
    def span(a, b, kw):
        return PowerSpan(START + a * MIN, START + b * MIN, kw, "ac")

    measured = (span(0, 7, 3.6), span(7, 9, 3.0), span(9, 10, -3.0))
    adoption = START + 7 * MIN
    later = START + 9 * MIN
    window = Allowance.adopt("w", "support", 1, (span(0, 15, 3.0),), adoption, measured)
    assert window.full_kwh == 0.75 and window.future_kwh == 0.4
    assert window.remaining(adoption, measured) == pytest.approx(0.33)
    assert window.remaining(later, measured) == pytest.approx(0.23)
    new = Allowance.adopt(
        "w", "support", 1, tuple(span(i, i + 1, 3.0) for i in range(15)), later, measured, window
    )
    assert new.remaining(later + MIN, measured) == pytest.approx(0.23)
    assert new.remaining(later + MIN, measured[1:]) == 0.0
    assert new.remaining(later + MIN, (*measured, measured[0])) == 0.0
    assert new.remaining(later + 6 * MIN, measured) == 0.0
    assert window.remaining(adoption, (span(0, 7, 0.0),)) == 0.4
    assert directional_kwh(measured, START, later + MIN, -1) == pytest.approx(0.05)
    assert window.remaining(later, (span(0, 7, None), measured[1])) == 0
    with pytest.raises(ValueError):
        Allowance.adopt("other", "support", 1, (span(0, 15, 3.0),), later, measured, window)


@pytest.mark.parametrize("mode", ["normal", "missing", "external", "short", "unknown"])
def test_06_checkpoint_order_and_stock(mode):
    at = START + MIN
    args = inputs(ev=10.0 if mode == "short" else 40.0, ev_state_known=mode != "unknown")
    args["policy"] = Policy(consumption_kwh_per_100km=20, arrival_reserve_km=30)
    args["goals"] = (
        Goal("manual", "manual", at, target_soc_percent=100 * 32 / 60),
        Goal(
            "trip",
            "trip",
            at,
            kind="trip",
            distance_km=350 if mode == "external" else 150,
            return_at=None if mode == "missing" else at + MIN,
        ),
        Goal("return", "return", at + MIN),
    )
    req = Request.capture(**args)
    a = check(req)
    assert a.checkpoints[0].target == pytest.approx(32)
    assert a.checkpoints[1].target == (60 if mode == "external" else 36)
    assert a.checkpoints[0].before == a.checkpoints[1].before
    assert a.ev_end == (10 if mode in ("normal", "missing") else None)
    if mode != "normal":
        with pytest.raises(ValueError, match="eligible"):
            check(req, charge(req, 1, 6, 35, at + 2 * MIN))


def charge(req, phase, amps, delay, begin=START):
    edge = begin + delay * SEC
    stop = edge + 310 * SEC + SEC / 2
    power = phase * amps * 0.23
    return replace(
        idle(req),
        commands=(
            Command("open", req.start, 0, 0),
            Command("on", begin, phase, amps),
            Command("off", stop, 0, 0),
        ),
        dispatch=(
            Dispatch(req.start, edge, 0, 1),
            Dispatch(edge, stop, power, 1 + power),
            Dispatch(stop, req.end, 0, 1),
        ),
    )


@pytest.mark.parametrize(
    "phase,charger,delay", [(3, {}, 95), (1, {}, 68), (1, {"stopped_since": START - 60 * SEC}, 35)]
)
def test_07_exact_waveform(phase, charger, delay):
    req = Request.capture(**inputs(charger=charger))
    c = charge(req, phase, 6, delay)
    a = check(req, c)
    assert a.ev_end == pytest.approx(40 + 0.9 * phase * 6 * 0.23 * 310.5 / 3600)
    assert [e.identity for e in a.events if e.kind == "command"] == ["open", "on", "off"]
    for change in (-1, 1):
        left, right, tail = c.dispatch
        boundary = left.end + timedelta(microseconds=change)
        with pytest.raises(ValueError, match="charger"):
            check(
                req, replace(c, dispatch=(replace(left, end=boundary), replace(right, start=boundary), tail))
            )


def test_07_ramp_from_actual_delivery():
    req = Request.capture(**inputs(charger={"phase": 1, "current_a": 9, "force": 2}, ev_power_kw=2.07))
    cmd = (Command("down", START, 1, 6), Command("stop", START + 15 * SEC, 0, 0))
    rows = tuple(
        Dispatch(START + i * 5 * SEC, START + (i + 1) * 5 * SEC, 0.23 * a, 1 + 0.23 * a)
        for i, a in enumerate((8, 7, 6))
    )
    c = replace(idle(req), commands=cmd, dispatch=(*rows, Dispatch(START + 15 * SEC, req.end, 0, 1)))
    assert check(req, c).ev_end == pytest.approx(40 + 21 * 0.23 * 5 * 0.9 / 3600)


def test_08_worker_and_identity(tmp_path):
    import asyncio

    req = Request.capture(**inputs())
    c = idle(req)
    message = pack(req, req, c)
    worker = PlanningWorker(audit_in_worker)
    stages = []
    reply = asyncio.run(worker.run(message, stages.append, deadline=req.deadline))
    assert worker.checked_candidate is None and worker.process is None
    assert match_reply(message, reply) == c and stages == ["decode", "physical replay"]
    assert reply["metrics"]["input_bytes"] > reply["metrics"]["candidate_bytes"] > 0
    print(
        "V6 worker",
        json.dumps(
            {
                **reply["metrics"],
                "parent_peak_bytes": peak_resident_bytes(),
                "parent_elapsed_s": monotonic() - req.started,
            }
        ),
    )
    for key in ("id", "deadline", "effective", "candidate"):
        with pytest.raises(ValueError):
            match_reply(message, {**reply, key: None})


@pytest.mark.parametrize("later_goal", [False, True])
def test_11_daily_target_roundoff_creates_no_required_work(later_goal):
    args = inputs(ev=10.0)
    # Converting 10 kWh to a percentage and back gives 10.000000000000002 kWh.
    daily = Goal("daily", "Daily", START + 5 * MIN, 100 * 10 / 60, "daily")
    later = Goal("later", "Later", START + 10 * MIN, 20.0)
    args["goals"] = (daily, later) if later_goal else (daily,)
    req = Request.capture(**args)
    work = json.loads(req.work_bytes)
    assert check(req).ev_end == 10.0
    if later_goal:
        (tranche,) = work["tranches"]
        assert tranche["from_kwh"] == 0.0
        assert tranche["through_kwh"] == 2.0
        assert tranche["deadline"] == tranche["reference_deadline"] == later.deadline.isoformat()
    else:
        assert work["origins"] == work["tranches"] == []


def test_11_measured_once_references_and_reconnection():
    def data(at, counter, stock):
        args = inputs(at=at, ev=stock, ev_progress=dict(usable=True, credited_kwh=counter, entity_id="eto"))
        args["policy"] = Policy(consumption_kwh_per_100km=20, arrival_reserve_km=45)
        args["goals"] = (
            Goal("a", "first", START + 5 * MIN, 20.0),
            Goal("b", "trip", START + 10 * MIN, kind="trip", distance_km=15, return_at=START + 11 * MIN),
            Goal("c", "last", START + 20 * MIN, 100 * 11 / 60),
        )
        return args

    first = Request.capture(**data(START, 3.0, 10.0))
    history = json.loads(first.work_bytes)
    assert [r["through_kwh"] for r in history["tranches"]] == pytest.approx([2.0, 4.0])
    args = data(START + MIN, 4.5, 11.5)
    args["goals"] = (replace(args["goals"][0], deadline=START + 6 * MIN), *args["goals"][1:])
    for _ in range(2):
        second = Request.capture(**args, previous_work=history)
        history = json.loads(second.work_bytes)
        assert history["earned_kwh"] == 1.5
        assert history["tranches"][0]["reference_deadline"] == (START + 5 * MIN).isoformat()
        assert check(second).ev_end == 8.5
    args["observation"] = replace(args["observation"], connected=False)
    closed = Request.capture(**args, previous_work=history)
    returned = Request.capture(
        **data(START + 12 * MIN, 5.0, 8.0), previous_work=json.loads(closed.work_bytes)
    )
    assert json.loads(returned.work_bytes)["earned_kwh"] == 0 and check(returned).ev_end == 8.0


def test_17_overlap_standby_tail_and_opportunities():
    args = inputs()
    ready = START + 19 * SEC
    grid = START + 270 * SEC
    extra = START + 27 * SEC
    curve = ((0.0, 1200.0), (10.0, 250.0), (20.0, 0.0))
    a = Appliance("a", ready, grid + 10 * SEC, 10.0, curve, 5.0)
    b = replace(a, identity="b", actual_start=START - 5 * SEC)
    req = Request.capture(**args | {"appliances": (a, b)}, events=(Event(extra, "solver", "cut"),))
    starts = a.starts(START, req.end, START, req.opportunities)
    assert starts == (ready, grid)
    assert replace(a, asap=True).starts(START, req.end, START, req.opportunities) == (ready,)
    assert extra not in starts
    t = [START, START + 5 * SEC, START + 15 * SEC, ready, ready + 10 * SEC, ready + 20 * SEC, req.end]
    c = replace(
        idle(req),
        starts=(("a", ready), ("b", START - 5 * SEC)),
        dispatch=tuple(
            Dispatch(left, right, 0, 1 + p)
            for left, right, p in zip(t, t[1:], (1.205, 0.255, 0.01, 1.205, 0.255, 0.01))
        ),
    )
    assert check(req, c).segments[0].appliance_kw == pytest.approx(1.205)
    for bad in ((), (("a", extra), c.starts[1]), (("a", ready), ("b", ready))):
        with pytest.raises(ValueError):
            check(req, replace(c, starts=bad))
    with pytest.raises(ValueError, match="AC"):
        check(req, replace(c, dispatch=(*c.dispatch[:4], Dispatch(ready + 10 * SEC, req.end, 0, 1.01))))


def test_18_reject_tampering_empty_spans_and_gaps():
    req = Request.capture(**inputs())
    c = idle(req)
    row = c.dispatch[0]
    for bad in (
        replace(c, original="other"),
        replace(c, effective="other"),
        replace(c, commands=()),
        replace(c, commands=(Command("illegal", START, 1, 5),)),
        replace(c, dispatch=(replace(row, end=req.end - SEC),)),
        replace(c, dispatch=(replace(row, end=START), row)),
        replace(c, dispatch=(replace(row, start=START + SEC),)),
        replace(c, dispatch=(row, row)),
    ):
        with pytest.raises(ValueError):
            check(req, bad)


def test_01_fold_instants_survive_transport():
    zone = ZoneInfo("Europe/Brussels")
    a = datetime(2026, 10, 25, 2, 30, tzinfo=zone)
    b = a.replace(fold=1)
    args = inputs()
    args["goals"] = (Goal("early", "a", a), Goal("late", "b", b))
    req = Request.capture(**args)
    result = replay(*unpack(pack(req, req, idle(req)), req.deadline))
    assert result.checkpoints[1].at - result.checkpoints[0].at == 60 * MIN
    assert quarter(a, zone) != quarter(b, zone)
    bad = replace(req, events=())
    with pytest.raises(ValueError, match="mapping"):
        check(bad)


def test_03_combined_ev_running_profile_dc_and_ac():
    args = inputs(ac=0.5, dc=2.0, ev_power_kw=1.38, charger={"force": 2, "current_a": 6})
    start = START - SEC
    edge = START + SEC
    args["appliances"] = (Appliance("running", start, edge, 2.0, ((0.0, 2000.0), (2.0, 0.0)), 0.0, start),)
    req = Request.capture(**args)
    c = replace(
        idle(req),
        commands=(Command("on", START, 1, 6), Command("off", edge, 0, 0)),
        starts=(("running", start),),
        dispatch=(
            Dispatch(START, edge, 1.38, 2.93, dc_store=1, charge=0.98, dc_invert=1, ac_out=0.95),
            Dispatch(edge, req.end, 0, 0, export_kw=1.4, dc_invert=2, ac_out=1.9),
        ),
    )
    checked = check(req, c)
    assert checked.segments[0].meter_effects_kw == pytest.approx((1.38, 0.0, 2.0, 2.93))
    assert checked.ev_end == pytest.approx(40 + 1.38 * 0.9 / 3600)
    assert checked.imports_kwh[0][1] == pytest.approx(2.93 / 3600)
    assert checked.ess_end == pytest.approx(7 + 0.98 / 3600)


def test_03_ac_dc_charging_and_instantaneous_overload():
    args = inputs(dc=1.0)
    args["context"]["curtail_dc"] = True
    req = Request.capture(**args)
    edge = START + SEC
    c = replace(
        idle(req),
        dispatch=(
            Dispatch(START, edge, 0, 3, ac_in=2, dc_store=1, charge=2.88),
            Dispatch(edge, req.end, 0, 1, unused_dc=1),
        ),
    )
    assert check(req, c).ess_end == pytest.approx(7 + 2.88 / 3600)
    weak = Request.capture(**dict(args, caps=Capabilities(grid_connection_kw=2.9)))
    with pytest.raises(ValueError, match="Instantaneous"):
        check(weak, replace(c, original=weak.digest, effective=weak.digest))


def test_04_charge_at_coincident_floors_and_gap_recovery():
    args = inputs(ess=2.8)
    req = Request.capture(**args)
    edge = START + SEC
    c = replace(
        idle(req), dispatch=(Dispatch(START, edge, 0, 2, ac_in=1, charge=0.95), Dispatch(edge, req.end, 0, 1))
    )
    assert check(req, c).ess_end == pytest.approx(2.8 + 0.95 / 3600)
    window = Allowance.adopt(
        "w", "charge", -1, (PowerSpan(START, START + 30 * MIN, -2.0, "plan"),), START, ()
    )
    assert window.remaining(START + 10 * MIN, ()) == 0
    measured = (PowerSpan(START, START + 10 * MIN, -1.0, "meter"),)
    assert window.remaining(START + 10 * MIN, measured) == pytest.approx(5 / 6)


def test_06_overlapping_absence_and_exact_return():
    args = inputs()
    args["goals"] = (
        Goal("one", "a", START + MIN, kind="trip", return_at=START + 8 * MIN),
        Goal("two", "b", START + 2 * MIN, kind="trip", return_at=START + 3 * MIN),
    )
    req = Request.capture(**args)
    with pytest.raises(ValueError, match="eligible"):
        check(req, charge(req, 1, 6, 35, START + 4 * MIN))
    assert check(req, charge(req, 1, 6, 35, START + 8 * MIN)).ev_end > 40


def test_07_pending_phase_and_queued_supersession():
    sent = {
        "phase": 3,
        "acknowledged_phase": 1,
        "current_a": 6,
        "stopped_since": START - 60 * SEC,
        "pending": {"phase": {"value": 2, "requested_at": START - SEC}},
    }
    req = Request.capture(**inputs(charger=sent))
    c = charge(req, 3, 6, 31)
    result = check(req, c)
    assert any(e.kind == "selector_ready" and e.at == START + SEC for e in result.events)
    with pytest.raises(ValueError, match="charger"):
        check(req, charge(req, 3, 6, 30))
    plain = Request.capture(**inputs())
    superseded = replace(
        idle(plain), commands=(Command("queued", START, 3, 6), Command("stop", START + 10 * SEC, 0, 0))
    )
    assert check(plain, superseded).ev_end == 40
    frozen = inputs()
    frozen["execution"].update(
        commitment_until=START + 10 * SEC,
        commitments=[dict(start=START, end=START + 10 * SEC, power_kw=0.0, phases=1)],
    )
    held = Request.capture(**frozen)
    with pytest.raises(ValueError, match="committed phase"):
        check(held, replace(idle(held), commands=(Command("wrong", START, 3, 6),)))


def test_08_expired_request_never_becomes_checked():
    req = Request.capture(**inputs())
    expired = replace(req, started=req.started - 700)
    with pytest.raises(TimeoutError):
        audit_in_worker(pack(expired, expired, idle(expired)), lambda _: None, wall_deadline=expired.deadline)


def test_11_uncertain_counter_does_not_create_credit():
    initial = Request.capture(**inputs(ev_progress={"usable": True, "entity_id": "a", "credited_kwh": 3.0}))
    for progress in (
        dict(usable=True, entity_id="a", credited_kwh=4.0, uncertain=True),
        dict(usable=True, entity_id="b", credited_kwh=6.0),
        dict(usable=True, entity_id="a", credited_kwh=2.0),
    ):
        req = Request.capture(**inputs(ev_progress=progress), previous_work=json.loads(initial.work_bytes))
        assert json.loads(req.work_bytes)["earned_kwh"] == 0


def test_17_nonrepresentable_or_truncated_curve():
    args = inputs()
    ready = START + WEEK - 15 * SEC
    task = Appliance("late", ready, START + WEEK, 10.0, ((0.0, 2000.0), (20.0, 0.0)), 0.0)
    args["appliances"] = (task,)
    req = Request.capture(**args)
    assert not task.starts(START, req.end, START, req.opportunities)
    with pytest.raises(ValueError):
        check(req, replace(idle(req), starts=(("late", ready),)))
    args["appliances"] = (replace(task, points=((0.0, 2000.0), (0.0000001, 500.0), (20.0, 0.0))),)
    with pytest.raises(ValueError, match="edge"):
        Request.capture(**args)


def test_08_replacement_during_gap_keeps_all_prior_limits():
    def span(a, b, kw):
        return PowerSpan(START + a * MIN, START + b * MIN, kw, "meter")

    schedule = (span(0, 15, 3.0),)
    first = Allowance.adopt("w", "support", 1, schedule, START + 7 * MIN, ())
    next_window = Allowance.adopt("w", "support", 1, schedule, START + 9 * MIN, (), first)
    assert next_window.remaining(START + 10 * MIN, ()) == 0
    restored = (span(0, 7, 0.0), span(7, 9, 6.0), span(9, 10, 3.0))
    assert next_window.remaining(START + 10 * MIN, restored) == pytest.approx(0.15)


def test_01_replay_rejects_lost_commitment_and_missing_original_start():
    args = inputs()
    args["execution"]["commitments"] = [dict(start=START, end=START + SEC, power_kw=1.38, phases=1)]
    req = Request.capture(**args)
    with pytest.raises(ValueError, match="committed"):
        check(req)
    for bad in [
        replace(req, events=tuple(e for e in req.events if e.kind != "commitment")),
        replace(req, opportunities=req.opportunities[1:]),
    ]:
        with pytest.raises(ValueError, match="material|domain"):
            check(bad)


def test_11_invalid_or_unattributed_credit():
    for value in (1.0, -1.0, float("nan")):
        with pytest.raises(ValueError, match="credit"):
            Request.capture(**inputs(ev_progress={"usable": True, "credited_kwh": value}))


def test_07_exact_contacts_supersession_and_ack_order():
    req = Request.capture(**inputs())
    original = charge(req, 3, 6, 95)
    result = check(req, original)
    for name, delay in [
        ("stop_confirmed", 3),
        ("six_amp_ready", 8),
        ("select", 63),
        ("selector_ready", 65),
        ("start", 65),
        ("delivery_ready", 95),
    ]:
        assert any(e.kind == name and e.at == START + delay * SEC for e in result.events)
    on = Command("three", START, 3, 6)
    for delay in (63, 65):
        off = Command("supersede", START + delay * SEC, 0, 0)
        stopped = check(req, replace(idle(req), commands=(on, off)))
        assert all(e.kind != "start" for e in stopped.events)
        if delay == 63:
            assert all(e.kind != "select" for e in stopped.events)
        else:
            at = [e.kind for e in stopped.events if e.at == off.at]
            assert at.index("selector_ready") < at.index("command")


def test_01_08_explicit_connection_loss_and_measured_ac_roundtrip():
    history = (PowerSpan(START - MIN, START, -3.0, "meter"),)
    boundary = START + 40 * SEC
    connection = (Period(START, boundary, 1), Period(boundary, START + WEEK, 0))
    req = Request.capture(**inputs(), measured_ac=history, connection=connection)
    result = replay(*unpack(pack(req, req, idle(req)), req.deadline))
    assert any(segment.start == boundary for segment in result.segments)
    assert directional_kwh(req.measured_ac, START - MIN, START, -1) == pytest.approx(0.05)
    with pytest.raises(ValueError, match="eligible"):
        check(req, charge(req, 1, 6, 68))
    with pytest.raises(ValueError, match="tail"):
        Request.capture(**inputs(), connection=connection[:1])
    with pytest.raises(ValueError, match="future"):
        Request.capture(**inputs(), measured_ac=(PowerSpan(START, START + MIN, 1.0, "meter"),))
