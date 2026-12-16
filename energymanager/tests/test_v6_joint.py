"""F7 package 2. Synthetic seven-day controls and reduced archived native faults."""

import asyncio
from dataclasses import replace
from datetime import timedelta
from time import monotonic

import pytest
from test_v6_replay import MIN, SEC, START, WEEK, inputs

from energymanager.domain import Goal
from energymanager.v6.assessment import assess
from energymanager.v6.chronology import Order, Window
from energymanager.v6.evaluation import evaluate, verify_solution
from energymanager.v6.joint import FLOWS, Joint
from energymanager.v6.linear import Miss
from energymanager.v6.planning import Planner, Search, calculate
from energymanager.v6.proposals import bracket
from energymanager.v6.replay import Command, replay
from energymanager.v6.request import Appliance, Event, Request


def fixed(args):
    req = Request.capture(**args)
    return Joint(req, order=Order((Command("idle", req.start, 0, 0),)))


def prices(args, purchase=0.4, sale=0.04):
    args["series"] = tuple(
        replace(s, periods=(replace(s.periods[0], value=purchase if s.kind == "purchase" else sale),))
        if s.kind in ("purchase", "sale")
        else s
        for s in args["series"]
    )
    return args


def test_01_03_13_finance_prefix_and_month():
    args = inputs(START + timedelta(days=5), ev=48.0, house=4.0, prefix=0.1, monthly_peak_kw=5.0, ess=2.8)
    args["caps"] = replace(args["caps"], ac_charge_kw=0.0, battery_discharge_kw=0.0)
    m = fixed(args)
    result = evaluate(m, m.req.deadline)
    bill = result.audit.bill
    assert bill.purchase == pytest.approx(-0.1 * 4 * 168)
    assert bill.income == 0 and bill.capacity == pytest.approx(1.5 * m.req.policy.capacity_eur_kw_month)
    assert bill.cash == pytest.approx(bill.score)
    assert result.audit.imports[0][1] == pytest.approx(0.1 + 4 * 870 / 3600)
    assert abs(result.objective_delta) < 1e-8 and result.max_quarter_delta < 1e-9
    assert len(result.audit.imports) == 673 and result.candidate.dispatch[-1].end == m.req.end


def test_03_13_export_and_direct_dc():
    args = prices(inputs(ev=48.0, ac=2.0, dc=1.5), sale=0.01)
    m = fixed(args)
    result = evaluate(m, m.req.deadline)
    assert result.audit.bill.income > 0
    assert result.audit.ess > m.req.observation.ess_kwh and result.audit.bill.ess_value < 0
    assert any(d.dc_store > 0 for d in result.candidate.dispatch)
    assert abs(result.objective_delta) < 1e-8
    assert result.outer_bound <= result.original_exact + 1e-8


def test_03_18_rollback_with_failure_and_changed_direction():
    m = fixed(prices(inputs(house=2.0, dc=0.1)))
    deadline = m.req.deadline
    original = evaluate(m, deadline)
    first = m.pieces[0]
    locks = {first.columns[1]: (0.0, 0.0), first.columns[4]: (0.0, 0.0)}
    with pytest.raises(Miss, match="Infeasible"):
        m.session.solve(deadline, locks)
    with pytest.raises(Miss, match="cutoff"):
        m.session.solve(0, locks)
    after = evaluate(m, deadline)
    assert after.audit.bill.score == pytest.approx(original.audit.bill.score, abs=1e-8)
    assert after.candidate.dispatch[0].import_kw + after.candidate.dispatch[0].ac_out > 0


def test_04_recovery_does_not_enter_ordinary_route():
    with pytest.raises(Miss):
        args = inputs(ess=2.0)
        args["reserve"].used_at = START
        fixed(args)
    m = fixed(prices(inputs(ess=2.0)))
    idle = evaluate(m, m.req.deadline)
    assert idle.audit.ess == pytest.approx(2)
    assert all(not d.discharge for d in idle.candidate.dispatch)


def test_06_07_18_generated_recovery_and_retention():
    args = prices(inputs(ev=40.0, monthly_peak_kw=6.0))
    args["goals"] = (Goal("d", "Daily", START + 120 * MIN, 72, "daily"),)
    req = Request.capture(**args)
    saved, stages = [], []
    search = Search(req, req.deadline - 1, saved.append, stages.append)
    search.run()
    assert stages[:2] == ["LP0", "LP1"] and "recovery" in stages
    assert saved and search.best == saved[-1] and search.misses
    assert all(v.audit.ev >= 43.2 - 1e-9 for v in saved)
    assert min(search.rating(v).total for v in saved) == search.rating(search.best).total
    from energymanager.v6.linear import OBJECTIVE_TOLERANCE

    assert abs(min(v.audit.bill.score for v in saved) - search.best.audit.bill.score) <= OBJECTIVE_TOLERANCE
    assert assess(req, saved[0].candidate) == saved[0].audit
    assert any(row.start.microsecond for row in search.best.candidate.dispatch)


def test_06_known_trip_and_post_return():
    args = prices(inputs(ev=45.0, monthly_peak_kw=6.0))
    args["goals"] = (
        Goal("t", "Away", START + 90 * MIN, kind="trip", distance_km=100, return_at=START + 150 * MIN),
    )
    m = fixed(args)
    kept = evaluate(m, m.req.deadline)
    assert kept.audit.ev == pytest.approx(27)
    assert kept.audit.bill.ev_value == pytest.approx(18 * m.req.policy.ev_value_eur_kwh)
    assert abs(kept.objective_delta) < 1e-8


def test_17_appliance_tail_joint():
    args = prices(inputs(ev=48.0, monthly_peak_kw=5.0))
    start = START + 23 * SEC
    args["appliances"] = (
        Appliance("cycle", start, start + 10 * SEC, 10.0, ((0.0, 1200.0), (10.0, 900.0), (20.0, 0.0)), 0.0),
    )
    req = Request.capture(**args)
    search = Search(req, req.deadline - 1, lambda v: None, lambda s: None)
    search.run()
    assert search.best and search.best.candidate.starts == (("cycle", start),)
    result = replay(req, req, search.best.candidate)
    assert any(s.start == start + 10 * SEC and s.appliance_kw > 0 for s in result.segments)


def test_07_retained_block_both_orders():
    args = prices(
        inputs(
            ev=40.0, monthly_peak_kw=6.0, ev_power_kw=1.38, charger={"phase": 1, "current_a": 6, "force": 2}
        )
    )
    req = Request.capture(**args)
    order = Order(
        (Command("a", START, 1, 6), Command("b", START + 4 * MIN, 1, 7), Command("c", START + 10 * MIN, 0, 0))
    )
    kept = evaluate(Joint(req, order=order), req.deadline)
    siblings = list(bracket(req, kept.candidate, START, START + 10 * MIN, 1.49))
    assert len(siblings) == 2
    assert [s.commands[1].at for s in siblings] == [START + 4 * MIN, START + 6 * MIN]
    for child in siblings:
        result = evaluate(Joint(req, order=child), req.deadline)
        assert result.audit.ev == pytest.approx(kept.audit.ev)
        assert result.candidate.dispatch[-1].end == START + WEEK


def native_fault(index, duration, seconds, grid, energy):
    """Inject only at the native/executable seam. Force an otherwise exact endpoint."""
    off = index == 341
    amps = 6 if off else 13
    args = inputs(
        ev=40.0,
        monthly_peak_kw=6.0,
        ev_power_kw=0.23 * amps,
        charger={"phase": 1, "current_a": amps, "force": 2},
    )
    anchor = START + 300 * SEC
    args["events"] = (Event(anchor, "fixed", "anchor"),)
    t = anchor - SEC if off else anchor + SEC
    req = Request.capture(**args)
    edge = Command("edge", t, 0, 0) if off else Command("edge", t, 1, 12)
    order = Order(
        (Command("on", START, 1, amps), edge, Command("stop", START + 480 * SEC, 0, 0)),
        (),
        (Window("edge", min(t, anchor), max(t, anchor)),),
    )
    m = Joint(req, order=order)
    j = m.shifts[t]
    delta = (anchor - t).total_seconds()
    bounds = {j: (delta, delta)}
    outer = m.session.solve(req.deadline, bounds)
    exact = m.session.solve(req.deadline, bounds | m.directions(outer))
    x = list(exact.values)
    x[j] += -seconds if off else seconds
    absent = next(z for z in m.pieces if z.span.interval.start == min(t, anchor))
    x[absent.duration] = duration
    for col in absent.columns:
        x[col] = 0.0
    x[absent.columns[0]] = energy
    x[absent.columns[1]] = grid
    return m, outer, replace(exact, values=tuple(x), column_error=max(0.0, -seconds))


@pytest.mark.parametrize(
    "index,duration,seconds,grid,energy",
    [
        (341, 2.8908352255206814e-12, 1.0404619388282299e-8, 1.5639418564036132e-12, 0.0),
        (
            139,
            -6.063298011819522e-15,
            -2.1827872842550278e-11,
            -2.1316282072803006e-14,
            -1.8129261055340373e-14,
        ),
    ],
)
def test_07_archived_native_faults(index, duration, seconds, grid, energy):
    m, outer, exact = native_fault(index, duration, seconds, grid, energy)
    evidence = []
    result = verify_solution(m, m.req.deadline, outer.objective, exact, evidence)
    assert result.attained_bound is not None and result.outer_bound == outer.objective
    assert result.candidate.commands[1].at == START + 300 * SEC
    row = next(z for z in evidence if z["duration_hours"] == duration)
    assert row["energy_kwh"]["import_kw"] == grid and tuple(row["energy_kwh"]) == FLOWS
    assert row["energy_kwh"]["ev_kw"] == energy
    assert row["start"]["decoded"] == row["end"]["decoded"]
    assert all(d.start < d.end for d in result.candidate.dispatch)
    assert assess(m.req, result.candidate) == result.audit


def test_07_no_second_correction(monkeypatch):
    from energymanager.v6 import evaluation

    m, outer, exact = native_fault(341, 1e-12, 3.6e-9, 1e-12, 0.0)
    project = evaluation.project
    calls = []

    def reject(model, sol, cmds, log):
        rows = project(model, sol, cmds, log)
        calls.append(model)
        if len(calls) > 1:
            log.append(dict(reason="another failure"))
        return rows

    monkeypatch.setattr(evaluation, "project", reject)
    with pytest.raises(Miss, match="unresolved"):
        verify_solution(m, m.req.deadline, outer.objective, exact, [])
    assert len(calls) == 2


def test_18_worker_checked_before_improvement():
    req = Request.capture(**inputs())
    events = []
    key = req.digest
    reply = calculate(
        dict(request=req.canonical, key=key, cutoff=req.deadline - 1),
        events.append,
        wall_deadline=req.deadline,
        on_checked=events.append,
    )
    wins = [e for e in events if isinstance(e, dict)]
    assert len(wins) >= 2 and wins[-1]["score"] < wins[0]["score"]
    assert reply["candidate"] == wins[-1]["candidate"]
    assert events.index(wins[0]) < events.index(key + "/recovery")
    with pytest.raises(ValueError):
        calculate(
            dict(request=req.canonical, key=key, cutoff=req.deadline - 1),
            events.append,
            wall_deadline=req.deadline + 1,
        )


async def test_08_18_spawned_result_and_deadline():
    req = Request.capture(**inputs())
    parent = Planner()
    result = await parent.plan(req, finalization_seconds=2.0)
    assert result.status == "verified" and result.evidence["key"] == req.digest
    assert result.evidence["score"] == assess(req, result.candidate).bill.score
    assert parent.worker.process is None and monotonic() < req.deadline - 2.0
    late = replace(req, started=monotonic() - req.policy.planning_budget_seconds)
    denied = await parent.plan(late, finalization_seconds=1.0)
    assert denied.candidate is None and denied.status == "cutoff"


@pytest.mark.parametrize("supersede", [False, True])
async def test_08_18_cancel_and_supersede(supersede):
    req = Request.capture(**inputs())
    parent = Planner()
    task = asyncio.create_task(
        parent.plan(
            req,
            finalization_seconds=1.0,
            progress=lambda _: parent.supersede() if supersede else task.cancel(),
        )
    )
    with pytest.raises(asyncio.CancelledError):
        await task
    assert parent.worker.process is None and parent.active is None


def test_01_canonical_cache_does_not_cross_requests():
    from energymanager.domain import encode

    req = Request.capture(**inputs())
    replaced = replace(req, revision=req.revision + 1)
    assert req.canonical == encode(req).encode() and req.canonical is req.canonical
    assert replaced.digest != req.digest and replaced.canonical == encode(replaced).encode()


def test_03_18_connection_and_unresolved():
    args = inputs(house=2.0, ev=48.0)
    args["caps"] = replace(args["caps"], grid_connection_kw=1.0, ac_discharge_kw=0.0)
    req = Request.capture(**args)
    result = calculate(
        dict(request=req.canonical, key=req.digest, cutoff=req.deadline - 1),
        lambda _: None,
        wall_deadline=req.deadline,
    )
    assert not result["candidate"] and result["misses"]


def test_03_07_empty_period_with_energy_is_not_deleted():
    m, outer, exact = native_fault(341, 0.0, 0.0, 1e-14, 0.0)
    evidence = []
    result = verify_solution(m, m.req.deadline, outer.objective, exact, evidence)
    assert result.attained_bound is not None
    assert any(z["duration_hours"] == 0.0 and z["energy_kwh"]["import_kw"] == 1e-14 for z in evidence)


def test_07_004_unrelated_edge_can_reopen(monkeypatch):
    # Reduced historical conflict. An optimistic order supplies five seconds
    # at excess power. Rebuild the waveform and free the independent stop.
    from energymanager.v6 import chronology
    from energymanager.v6.replay import _waveform

    args = prices(
        inputs(
            ev=40.0, monthly_peak_kw=6.0, ev_power_kw=1.38, charger={"phase": 1, "current_a": 6, "force": 2}
        )
    )
    stop = START + 10 * MIN
    needed = 40.0 + (600 * 1.38 + 5 * 0.69) * 0.9 / 3600
    args["goals"] = (Goal("d", "Goal", START + 12 * MIN, 100 * needed / 60, "daily"),)
    req = Request.capture(**args)
    cmds = (Command("on", START, 1, 6), Command("off", stop, 0, 0))

    def optimistic(req, commands, events):
        first, *rest = _waveform(req, commands, events)
        return [(START, START + 5 * SEC, 2.07), (START + 5 * SEC, first[1], 1.38), *rest]

    with monkeypatch.context() as scoped:
        scoped.setattr(chronology, "_waveform", optimistic)
        pinned = Joint(req, order=Order(cmds))
        movable = Joint(req, order=Order(cmds, (), (Window("off", stop - 30 * SEC, stop + 30 * SEC),)))
    with pytest.raises(Miss, match="Infeasible"):
        evaluate(pinned, req.deadline)
    result = evaluate(movable, req.deadline)
    assert result.rejected and result.attained_bound is not None
    assert result.candidate.commands[-1].at == stop + 2.5 * SEC
    assert result.audit.ev == pytest.approx(needed, abs=1e-9)


async def test_08_18_internal_cutoff_keeps_checked_only_for_matching_request(monkeypatch):
    args = inputs(ev=48.0)
    m = fixed(args)
    req = m.req
    parent = Planner()
    data = dict(request=req.canonical, key=req.digest, cutoff=req.deadline - 1)
    reply = calculate(data, lambda _: None, wall_deadline=req.deadline)

    async def stalled(data, progress, deadline):
        parent.worker.checked_candidate = reply
        raise TimeoutError

    monkeypatch.setattr(parent.worker, "run", stalled)
    kept = await parent.plan(req, finalization_seconds=2.0)
    assert kept.status == "verified"
    with pytest.raises(ValueError, match="Stale"):
        await parent.plan(replace(req, revision=2), finalization_seconds=2.0)


def test_18_optional_cutoff_after_first():
    req = Request.capture(**inputs())
    saved = []

    def first(v):
        saved.append(v)
        search.cutoff = monotonic()

    search = Search(req, req.deadline - 1, first, lambda _: None)
    search.run()
    assert len(saved) == 1 and saved[0] is search.best and len(search.seen) == 1


async def test_08_18_parent_inspection_misses_return_boundary(monkeypatch):
    from energymanager.v6 import planning

    req = Request.capture(**inputs(ev=48.0))
    parent = Planner()
    reply = calculate(
        dict(request=req.canonical, key=req.digest, cutoff=req.deadline - 2),
        lambda _: None,
        wall_deadline=req.deadline,
    )
    clock = [req.started]

    async def immediate(data, progress, deadline):
        return reply

    def inspect(request, candidate):
        result = assess(request, candidate)
        clock[0] = req.deadline - 1
        return result

    monkeypatch.setattr(planning, "monotonic", lambda: clock[0])
    monkeypatch.setattr(planning, "assess", inspect)
    monkeypatch.setattr(parent.worker, "run", immediate)
    result = await parent.plan(req, finalization_seconds=2)
    assert result.status == "return_allowance_missed" and result.candidate is None
    assert result.evidence["candidate"] == reply["candidate"]
    assert (
        result.evidence["finish"] < result.evidence["inspected"] < result.evidence["deadline"] == req.deadline
    )


@pytest.mark.parametrize("fault", ["energy", "quarter", "objective"])
def test_03_13_projection_contract(fault):
    from energymanager.v6.evaluation import compare, decode, project

    m = fixed(inputs(ev=48.0))
    seed = m.session.solve(m.req.deadline)
    sol = m.session.solve(m.req.deadline, m.directions(seed))
    rows = project(m, sol, decode(m, sol), [])
    audit = evaluate(m, m.req.deadline).audit
    if fault == "energy":
        rows[0] = replace(rows[0], import_kw=rows[0].import_kw + 0.01)
    elif fault == "quarter":
        q, kwh = audit.imports[0]
        audit = replace(audit, imports=((q, kwh + 0.01), *audit.imports[1:]))
    else:
        sol = replace(sol, objective=sol.objective + 0.01)
    with pytest.raises(Miss, match="Projection " + fault):
        compare(m, sol, rows, audit)


def test_06_07_11_opening_shortfall_keeps_guided_suffix():
    from energymanager.v6.scheduling import opening_block

    args = prices(inputs(ev=20.0, monthly_peak_kw=6.0))
    args["goals"] = (Goal("morning", "SYNTHETIC", START + 90 * MIN, 35.0, "daily"),)
    req = Request.capture(**args)
    late = START + 120 * MIN
    missed = Order(
        (
            Command("a", START, 1, 6),
            Command("b", START + MIN, 0, 0),
            Command("c", late, 1, 6),
            Command("d", late + 10 * MIN, 0, 0),
        )
    )
    with pytest.raises(Miss):
        evaluate(Joint(req, order=missed), req.deadline)
    amended = opening_block(req, missed)
    assert amended and any(x.at == late and x.amps == 6 for x in amended.commands)
    kept = evaluate(Joint(req, order=amended), req.deadline)
    assert kept.audit.goals[0].status == "met"
    assert assess(req, kept.candidate) == kept.audit
