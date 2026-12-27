"""Synthetic schedule generation and process ownership, with no live installation."""

import asyncio
import json
from dataclasses import replace
from multiprocessing import active_children
from time import monotonic

import pytest

from energymanager.domain import Goal, Policy, encode
from energymanager.ev_power import PUMA_PROFILE
from energymanager.v6.arrangements import arrangements, ranked_starts, revisit
from energymanager.v6.assessment import assess
from energymanager.v6.authority import enforce
from energymanager.v6.comparisons import Pending, Result
from energymanager.v6.planning import Planner, Search, compare_orders
from energymanager.v6.proposals import compress, placements
from energymanager.v6.request import Appliance, Period, Request
from energymanager.v6.retiming import Retiming
from energymanager.v6.scheduling import endpoint, idle_application, idle_opening, steady
from energymanager.v6.transport import _request
from energymanager.worker import PlanningWorker
from test_recalculation import synthetic_calculation
from test_v6_replay import MIN, SEC, WEEK
from test_v6_service import short


def interrupted(seconds=2170, *, fixed=True, workers=4):
    args = short()
    at = args["start"]
    args["policy"] = replace(args["policy"], worker_processes=workers)
    args["goals"] = (Goal("g", "Goal", at + seconds * SEC, 100 * 10.414 / 60),)
    args["appliances"] = (
        Appliance("cycle", at + 15 * MIN, at + (30 if fixed else 60) * MIN,
                  900.0, ((0.0, 1600.0), (900.0, 0.0)), 0.0),
    )
    args["caps"] = replace(args["caps"], maximum_current_a=6, phases=(1,))
    return Request.capture(**args)


@pytest.mark.parametrize("seconds,fixed,pauses", [
    (2169, True, None), (2170, True, 1), (2700, True, 1), (2700, False, 0), (3600, True, 0),
])
def test_first_schedule_around_cycle(seconds, fixed, pauses):
    req = interrupted(seconds, fixed=fixed)
    retained = []
    flow = Search(req, req.started + 15, retained.append, lambda _: None)
    flow.run()
    if pauses is None:
        assert not retained and not flow.best and flow.disposition() == "unresolved"
        return
    assert flow.disposition() == "verified" and flow.best is retained[-1]
    result = flow.best
    assert result.audit == assess(req, result.candidate, flow.scope, result.audit.priority)
    enforce(req, result.candidate, result.audit, flow.grants)
    assert result.audit.preferences.interruptions == pauses
    assert result.audit.charged == pytest.approx(0.414, abs=1e-8)
    if pauses:
        assert [(c.at - req.start, c.amps) for c in result.candidate.commands] == [
            (0 * SEC, 6), (900 * SEC, 0), (1800 * SEC, 6), (2170 * SEC, 0),
        ]
    if not fixed:
        assert result.audit.runs[0].start >= result.candidate.commands[1].at


def trip_chain():
    args = short(grid=2.4)
    at = args["start"]
    args["policy"] = replace(args["policy"], worker_processes=1, consumption_kwh_per_100km=20)
    args["caps"] = replace(args["caps"], maximum_current_a=6, phases=(1,))
    args["goals"] = (
        Goal("daily", "Morning", at + 15 * MIN, 100 * 10.207 / 60),
        Goal("out", "Trip", at + 30 * MIN, kind="trip", distance_km=20, return_at=at + 45 * MIN),
        Goal("errand", "Second", at + 75 * MIN, kind="trip", distance_km=1, return_at=at + 90 * MIN),
        Goal("later", "Later", at + 120 * MIN, 100 * 6.4 / 60),
    )
    args["appliances"] = (
        Appliance("cycle", at + 120 * MIN, at + 140 * MIN, 900.0,
                  ((0.0, 1600.0), (900.0, 0.0)), 0.0),
    )
    return args


def test_sequential_comparison_revisits_precharging_across_trips():
    args = trip_chain()
    at = args["start"]
    req = Request.capture(**args)
    retained = []
    flow = Search(req, req.started + 15, retained.append, lambda _: None)
    flow.comparisons.initial()
    assert flow.best and flow.best.candidate.commands[-1].at > at + 90 * MIN
    flow.comparisons.advance(finish=True)
    assert flow.best is retained[-1] and flow.prefers(flow.best, retained[0], flow.limits)
    assert flow.best.candidate.commands[-1].at < at + 30 * MIN
    assert flow.best.audit.charged == pytest.approx(0.6, abs=1e-8)
    assert flow.exploration["families"]["joint service"] >= 3


@pytest.mark.parametrize("cheap", [0, 1, 2])
def test_trip_charge_tracks_prices_without_appliance_work(cheap):
    args = trip_chain()
    args["appliances"] = ()
    at = args["start"]
    times = (at, at + 30 * MIN, at + 90 * MIN, at + WEEK)
    args["series"] = tuple(
        replace(s, periods=tuple(
            Period(a, b, 0.05 if i == cheap else 0.4)
            for i, (a, b) in enumerate(zip(times, times[1:]))
        )) if s.kind == "purchase" else s for s in args["series"]
    )
    req = Request.capture(**args)
    flow = Search(req, req.started + 12, lambda _: None, lambda _: None)
    flow.run()
    assert flow.disposition() == "verified"
    assert flow.exploration["families"]["split service"]
    assert flow.best.audit.charged == pytest.approx(0.6, abs=1e-8)
    starts = [c.at for c in flow.best.candidate.commands if c.amps]
    assert starts[0] < at + 15 * MIN
    assert times[cheap] <= starts[-1] < times[cheap + 1]
    assert (len(starts) == 1) == (cheap == 0)


def test_trip_ratings_need_completed_rounds_and_reopen_on_a_win():
    args = trip_chain()
    args["appliances"] = ()
    args["caps"] = replace(args["caps"], maximum_current_a=10)
    req = Request.capture(**args)
    flow = Search(req, req.started + 12, lambda _: None, lambda _: None)
    trials = flow.comparisons
    visits = list(revisit(req, flow.open, trials.try_faster))
    slow = [offer for offer in visits if offer.visit == (1, 6)]
    assert [[int((c.at - req.start) / MIN) for c in o.order.commands if c.amps] for o in slow] == [
        [0, 90], [0, 45], [0],
    ]
    first, last = slow[0], slow[-1]
    parent = flow.checked(first.order, flow.cutoff)
    winner = flow.checked(last.order, flow.cutoff)
    assert flow.prefers(winner, parent, flow.limits)
    flow.record(parent)
    trials.retain_parent(parent, first.order)
    faster = next(o for o in visits if o.visit == (1, 7))
    for i, offer in enumerate((first, faster)):
        trials.consider(Pending(i, offer, flow.cutoff, None), Result(req.digest, i, 0.1, None))
    assert not trials.try_faster(1) and trials.try_faster(3)
    pending = Pending(2, last, flow.cutoff, None)
    trials.pending.append(pending)
    assert trials.try_faster(1)
    trials.consider(trials.pending.popleft(), Result(req.digest, 2, 0.1, winner))
    assert flow.best is winner and trials.try_faster(1)


def test_faster_setting_can_remove_a_later_visit_after_progress_stalls():
    args = trip_chain()
    args["appliances"] = ()
    args["caps"] = replace(args["caps"], maximum_current_a=10)
    last = args["goals"][-1]
    args["goals"] = (*args["goals"][:-1], Goal("later", "Later", last.deadline, 100 * 6.66 / 60))
    req = Request.capture(**args)
    choices = list(revisit(req, lambda: True, lambda phase: False))
    single = [o for o in choices if sum(bool(c.amps) for c in o.order.commands) == 1]
    assert [offer.visit for offer in single] == [(1, 9)]
    flow = Search(req, req.started + 12, lambda _: None, lambda _: None)
    candidate = flow.checked(single[0].order, flow.cutoff)
    assert candidate.audit.charged == pytest.approx(0.86, abs=1e-8)
    assert candidate.candidate.commands[-1].at < req.start + 30 * MIN


def test_trip_charge_and_appliance_move_can_win_together_during_solar_refill():
    args = trip_chain()
    at = args["start"]
    args["policy"] = replace(args["policy"], ess_value_eur_kwh=0.0, planning_budget_seconds=30)
    args["goals"] = tuple(replace(g, kind="daily") if g.kind == "manual" else g for g in args["goals"])
    args["caps"] = replace(args["caps"], ess_min_kwh=1.5, ac_charge_kw=2.2, ac_discharge_kw=2.2,
                           battery_charge_kw=2.2, battery_discharge_kw=2.2, dc_charge_kw=2.2,
                           ac_charge_efficiency=0.93, ac_discharge_efficiency=0.93)
    args["reserve"].used_at = at - 135 * MIN
    args["context"].update(curtail_dc=True, headroom_kwh={(at + 120 * MIN).isoformat(): 0.05})
    args["series"] = tuple(
        replace(s, periods=(Period(at, at + 15 * MIN, 0.0), Period(at + 15 * MIN, at + 45 * MIN, 1.2),
                            Period(at + 45 * MIN, at + WEEK, 0.0))) if s.kind == "pv_dc" else s
        for s in args["series"]
    )
    args["original_starts"] = (at + 15 * SEC,)
    args["appliances"] = tuple(
        Appliance(key, at + 120 * MIN, at + 150 * MIN, 900.0, ((0.0, watts), (900.0, 0.0)), 0.0)
        for key, watts in (("A", 1600.0), ("B", 1800.0))
    )
    req = Request.capture(**args)
    keep = []
    flow = Search(req, req.started + 15, keep.append, lambda _: None)
    flow.comparisons.initial()
    assert flow.comparisons.first is not None
    while flow.comparisons.available() and not flow.comparisons.exhausted:
        flow.comparisons.advance()
        if flow.exploration.get("winner") == "retained placement":
            break
    assert flow.exploration["winner"] == "retained placement"
    winner = flow.best
    assert winner is keep[-1] and flow.prefers(winner, keep[0], flow.limits)
    assert winner.candidate.starts != keep[0].candidate.starts
    assert winner.candidate.commands[-1].at < at + 30 * MIN
    assert winner.audit.priority.pv == pytest.approx(0.5)
    assert winner.audit.priority.crossing < at + 41 * MIN
    assert all(g.status == "met" for g in winner.audit.goals)
    enforce(req, winner.candidate, winner.audit, flow.grants)


def test_frozen_workers_and_idle_opening():
    req = interrupted()
    assert _request(req.canonical) == req
    assert "worker_processes" not in json.loads(req.canonical)["policy"]
    single = replace(req, policy=replace(req.policy, worker_processes=1))
    assert _request(single.canonical) == single and single.digest != req.digest
    assert next(arrangements(req, lambda: False), None) is None
    assert idle_opening(req) == req.start
    execution = json.loads(req.execution_bytes)
    execution["capture"] = {"application": True}
    live = replace(req, execution_bytes=encode(execution))
    assert idle_opening(live) >= live.start + live.policy.planning_budget_seconds * SEC
    for invalid in (False, 0, -1, 1.5, "2", None):
        with pytest.raises(ValueError, match="Worker processes"):
            Policy(worker_processes=invalid)


def test_tight_service_uses_handover_boundary_and_keeps_executable_starts():
    ordinary = interrupted(2700, workers=1)
    at = ordinary.start
    data = json.loads(ordinary.execution_bytes)
    data["capture"] = {"application": True}
    series = tuple(
        replace(s, periods=(Period(at, at + 15 * MIN, 0.20), Period(at + 15 * MIN, at + WEEK, 0.21)))
        if s.kind == "purchase" else s for s in ordinary.series
    )
    req = replace(ordinary, policy=replace(ordinary.policy, planning_budget_seconds=15),
                  execution_bytes=encode(data), series=series)
    assert idle_opening(req) == at + 15 * MIN
    flow = Search(req, req.started + 10, lambda _: None, lambda _: None)
    flow.run()
    best = flow.best
    assert best and flow.disposition() == "verified"
    assert next(c.at for c in best.candidate.commands if c.amps) == at + 15 * SEC
    assert best.audit.charged == pytest.approx(0.414, abs=1e-8)
    early = next(arrangements(ordinary, lambda: True)).order
    assert not flow.comparisons.timely(early.commands)
    flow.trial(early, "elapsed start")
    assert flow.best is best
    for key, value in (("pending", {"phase": 1}), ("allowed", True), ("phase_committed", True), ("force", 2)):
        occupied = dict(data, charger={**data["charger"], key: value})
        assert not idle_application(replace(req, execution_bytes=encode(occupied)))


@pytest.mark.parametrize("profile,surplus,expected_start", [(None, 240, 40), (PUMA_PROFILE, 270, 30)])
def test_reopen_both_windows_from_checked_fragments(profile, surplus, expected_start):
    """Relative times and synthetic loads. Change both delivery rate and solar timing."""
    args = short(grid=6.0)
    at = args["start"]
    due = at + 120 * MIN
    args["caps"] = replace(args["caps"], ev_power_profile=profile)
    args["goals"] = (Goal("ready", "Ready", due, 100 * 11.2333 / 60),)
    edges = [at + i * MIN for i in range(0, 481, 5)] + [at + WEEK]
    args["series"] = tuple(
        replace(s, periods=tuple(
            Period(a, b, 2.5 if at + surplus * MIN <= a < at + (surplus + 160) * MIN else 0.0)
            for a, b in zip(edges, edges[1:])
        )) if s.kind == "pv_ac" else s for s in args["series"]
    )
    req = Request.capture(**args)
    prefix = endpoint(req, {at: (0, 0), at + 85 * MIN: (1, 16), at + 95 * MIN: (0, 0),
                            at + 100 * MIN: (1, 16)}, (), due, 1.2333, cover=True)
    assert prefix
    original = {c.at: (c.phases, c.amps) for c in prefix.commands}
    for i, minute in enumerate((220, 235, 250, 265, 280)):
        original[at + minute * MIN] = (1, 6) if not i % 2 else (0, 0)
    order = endpoint(req, original, (), req.end, 1.2333 + 2.581635)
    assert order
    flow = Search(req, req.deadline - 1, lambda _: None, lambda _: None)
    parent = flow.checked(order, flow.cutoff)
    choices = Retiming(req, parent, (), flow.open).proposals(iter(()))
    assert next(choices).kind == "single"
    pair = next(choices)
    assert pair.kind == "pair"
    assert [(c.at - at, c.phases, c.amps) for c in pair.order.commands if c.amps] == [
        (expected_start * MIN, 1, 6), (surplus * MIN, 1, 6),
    ]
    checked = flow.checked(pair.order, flow.cutoff)
    assert checked.audit.goals[0].status == "met"
    assert checked.audit.charged == pytest.approx(parent.audit.charged, abs=1e-8)
    assert flow.prefers(checked, parent, flow.limits)
    assert checked.audit.preferences.interruptions == 1


def test_consolidation_gets_a_turn_before_rebuilding_a_schedule_across_visits():
    args = short(grid=6.0)
    at = args["start"]
    args["caps"] = replace(args["caps"], maximum_current_a=6, phases=(1,))
    args["goals"] = (
        Goal("first", "First", at + 90 * MIN, 100 * 10.414 / 60),
        Goal("last", "Last", at + 240 * MIN, 100 * 10.828 / 60),
    )
    args["connection"] = (
        Period(at, at + 100 * MIN, 1),
        Period(at + 100 * MIN, at + 120 * MIN, 0),
        Period(at + 120 * MIN, at + WEEK, 1),
    )
    req = Request.capture(**args)
    commands = {at: (0, 0)}
    for offset in (10, 140):
        for minute, amps in ((0, 6), (10, 0), (20, 6), (32, 0)):
            commands[at + (offset + minute) * MIN] = (1 if amps else 0, amps)
    order = compress(commands, (), {})
    flow = Search(req, req.started + 12, lambda _: None, lambda _: None)
    parent = flow.checked(order, flow.cutoff)
    flow.record(parent)
    flow.comparisons.retain_parent(parent, order)
    offers = flow.comparisons.generator
    assert next(offers).kind == "single"
    assert next(offers).kind == "pair"
    assert any(o.kind == "split service" for o in offers)


def test_price_and_peak_ties_use_remaining_quarter_headroom():
    args = short(2.4)
    at = args["start"]
    args["caps"] = replace(args["caps"], maximum_current_a=6, phases=(1,))
    args["goals"] = (
        Goal("a", "First", at + 30 * MIN, 100 * 10.207 / 60, kind="daily"),
        Goal("b", "Second", at + 45 * MIN, 100 * 10.295 / 60, kind="daily"),
    )
    args["appliances"] = tuple(
        Appliance(name, at, at + 120 * MIN, 900.0, ((0.0, w), (900.0, 0.0)), 0.0)
        for name, w in (("A", 1600.0), ("B", 1800.0))
    )
    args["series"] = tuple(
        replace(s, periods=(Period(at, at + 60 * MIN, 0.9), Period(at + 60 * MIN, at + 120 * MIN, 0.3),
                            Period(at + 120 * MIN, at + WEEK, 0.9))) if s.kind == "house" else s
        for s in args["series"]
    )
    args["original_starts"] = (at + 15 * SEC,)
    req = Request.capture(**args)
    order = next(o for o in steady(req, (), False) if any(c.amps for c in o.commands))
    legal = list(placements(req))
    ranked = list(ranked_starts(req, order, lambda: True))
    assert len(legal) == 529 and len(ranked) == len(set(ranked)) == 56
    assert set(ranked) == {s for s in legal if min(t for _, t in s) >= at + 60 * MIN
                           and abs(s[1][1] - s[0][1]) >= 15 * MIN}
    assert ranked[0] == (("A", at + 65 * MIN), ("B", at + 85 * MIN))
    assert next(arrangements(req, lambda: True)).order.starts == ranked[0]
    flow = Search(req, req.deadline - 1, lambda _: None, lambda _: None)
    first = flow.checked(replace(order, starts=ranked[0]), flow.cutoff)
    aligned = flow.checked(replace(order, starts=(("A", at + 60 * MIN), ("B", at + 75 * MIN))), flow.cutoff)
    assert first.audit.bill.cash == pytest.approx(aligned.audit.bill.cash, abs=1e-8)
    assert flow.prefers(first, aligned, flow.limits)


def test_equal_cost_placements_avoid_forcing_battery_discharge():
    args = short(grid=2.4)
    at = args["start"]
    args["caps"] = replace(args["caps"], ac_discharge_kw=2.2, battery_discharge_kw=2.2)
    args["goals"] = ()
    args["appliances"] = tuple(
        Appliance(key, at, at + 30 * MIN,
                  900.0, ((0.0, watts), (900.0, 0.0)), 0.0)
        for key, watts in (("A", 1600.0), ("B", 1800.0))
    )
    req = Request.capture(**args)
    first = next(arrangements(req, lambda: True)).order
    assert abs(first.starts[0][1] - first.starts[1][1]) == 15 * MIN
    others = list(ranked_starts(req, first, lambda: True))
    assert any(a[1] == b[1] for a, b in others)  # Still a legal option for the joint solve.


@pytest.mark.parametrize("workers,expected", [(1, 1), (3, 3), (7, 3)])
async def test_real_request_owns_all_workers(workers, expected, monkeypatch):
    monkeypatch.setattr("energymanager.worker.os.cpu_count", lambda: 3)
    before = {p.pid for p in active_children()}
    planner = Planner()
    req = interrupted(seconds=2700, fixed=False, workers=workers)
    outcome = await planner.plan(req, finalization_seconds=req.policy.planning_budget_seconds / 6)
    assert outcome.status == "verified" and outcome.candidate
    evidence = outcome.evidence["exploration"]
    assert evidence["requested"] == workers and evidence["workers"] == expected
    assert evidence["verified"] and not evidence["failures"]
    assert len(evidence["peak_bytes"]) == expected - 1
    assert all(value > 0 for value in evidence["peak_bytes"].values())
    assert outcome.evidence["audit"].preferences.interruptions == 0
    assert not planner.worker.helpers and planner.worker.process is None
    assert {p.pid for p in active_children()} == before


async def test_cancel_reaps_siblings_before_next_request(monkeypatch):
    monkeypatch.setattr("energymanager.worker.os.cpu_count", lambda: 3)
    worker = PlanningWorker(synthetic_calculation, compare_orders)
    started = asyncio.Event()
    work = asyncio.create_task(worker.run({"seconds": 30, "workers": 3}, lambda _: started.set()))
    await asyncio.wait_for(started.wait(), 10)
    pids = {child.pid for child, _ in worker.helpers}
    assert len(pids) == 2 and worker.process
    pids.add(worker.process.pid)
    work.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(work, 5)
    assert worker.process is None and not worker.helpers
    assert pids.isdisjoint(child.pid for child in active_children())
    assert (await worker.run({"workers": 1}, lambda _: None))["pid"] not in pids


def test_stalled_helper_cannot_hide_a_verified_lead_schedule():
    retained = []
    waits = []

    class Stalled:
        def send(self, value):
            pass

        def poll(self, timeout):
            assert retained
            waits.append(timeout)
            return False

    req = interrupted(seconds=2700, fixed=False, workers=2)
    flow = Search(req, req.started + 15, retained.append, lambda _: None, channels=(Stalled(),))
    flow.comparisons.initial()
    assert flow.best is retained[-1] and flow.disposition() == "verified"
    assert flow.exploration["failures"] == 1
    assert len(waits) == 1 and 0 < waits[0] <= 7.5
    assert not flow.comparisons.channels and flow.comparisons.queue


def abandon_comparison(channel):
    channel.recv()
    channel.recv()
    channel.close()


async def test_lost_helper_does_not_count_as_infeasibility(monkeypatch):
    monkeypatch.setattr("energymanager.worker.os.cpu_count", lambda: 2)
    planner = Planner()
    planner.worker.compare = abandon_comparison
    req = interrupted(workers=2)
    outcome = await planner.plan(req, finalization_seconds=req.policy.planning_budget_seconds / 6)
    assert outcome.status == "verified" and outcome.candidate
    assert outcome.evidence["exploration"]["failures"] == 1
    assert not planner.worker.helpers and planner.worker.process is None


async def test_partial_spawn_failure_drains_all_processes(monkeypatch):
    import energymanager.worker as workers

    before = {p.pid for p in active_children()}
    monkeypatch.setattr(workers.os, "cpu_count", lambda: 3)
    process_type = workers.get_context("spawn").Process
    original = process_type.start
    launched = []

    def fail_lead(process):
        if len(launched) == 2:
            raise OSError("synthetic lead spawn failure")
        original(process)
        launched.append(process.pid)

    worker = PlanningWorker(synthetic_calculation, compare_orders)
    with monkeypatch.context() as patch:
        patch.setattr(process_type, "start", fail_lead)
        with pytest.raises(OSError, match="lead spawn failure"):
            await worker.run({"workers": 3}, lambda _: None)
    assert not worker.helpers and not worker.process
    assert {p.pid for p in active_children()} == before
    assert (await worker.run({}, lambda _: None))["synthetic"]


def test_comparison_identity_includes_both_request_and_order():
    req = interrupted()
    flow = Search(req, req.deadline - 1, lambda _: None, lambda _: None)
    offer = next(arrangements(req, lambda: True))
    task = Pending(7, offer, flow.cutoff, None)
    for key, number in (("other", 7), (req.digest, 5)):
        with pytest.raises(ValueError, match="Stale comparison result"):
            flow.comparisons.consider(task, Result(key, number, 0.1, None))
    assert not flow.exploration["completed"] and not flow.best


def test_expired_comparison_cannot_replace_checked_parent():
    req = interrupted()
    kept = []
    flow = Search(req, req.deadline - 1, kept.append, lambda _: None)
    first = next(arrangements(req, lambda: True))
    flow.trial(first.order, "first")
    assert len(kept) == 1
    flow.comparisons.retain_parent(kept[0], first.order)
    flow.cutoff = monotonic()
    flow.comparisons.advance(finish=True)
    assert flow.best is kept[0] and not flow.exploration["attempts"]


def test_review_requires_a_full_round_and_counts_small_wins_together(monkeypatch):
    req = interrupted(workers=3)
    flow = Search(req, req.started + 20, lambda _: None, lambda _: None, channels=(object(), object()))
    first = next(arrangements(req, lambda: True))
    flow.trial(first.order, "first")
    original = flow.best
    assert original
    search = flow.comparisons
    search.retain_parent(original, first.order)
    tick = req.started + 9
    monkeypatch.setattr("energymanager.v6.comparisons.monotonic", lambda: tick)
    search.stats["completed"] = 3
    assert not search.reviewed()
    tick += 1
    search.stats["completed"] = 2
    assert not search.reviewed()
    search.stats["completed"] = 3
    assert search.reviewed()

    def cheaper(saving):
        bill = original.audit.bill
        return replace(original, audit=replace(original.audit, bill=replace(bill, purchase=bill.purchase - saving)))

    small = cheaper(0.006)
    assert flow.prefers(small, original, flow.limits)
    search.improved(original, small, first.order)
    assert search.reviewed()
    search.improved(small, cheaper(0.011), first.order)
    assert search.recent and not search.reviewed()
    search.recent = False
    search.stats["completed"] += 2
    assert not search.reviewed()
    search.stats["completed"] += 1
    assert search.reviewed()
    search.longest = 3
    tick = flow.cutoff - 2
    assert not search.available()
