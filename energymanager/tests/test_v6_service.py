from dataclasses import replace

import pytest
from test_v6_joint import prices
from test_v6_replay import MIN, SEC, START, WEEK, inputs

from energymanager.domain import Goal
from energymanager.v6.assessment import assess
from energymanager.v6.chronology import Order, Window
from energymanager.v6.evaluation import evaluate
from energymanager.v6.joint import Joint
from energymanager.v6.linear import Miss
from energymanager.v6.planning import Planner, Search
from energymanager.v6.replay import Command
from energymanager.v6.request import Appliance, Period, Request
from energymanager.v6.service import Scope


def search(args, seconds=15):
    req = Request.capture(**args)
    result = Search(req, req.started + seconds, lambda _: None, lambda _: None)
    result.run()
    return result


def short(grid=2.2, reverse=False):
    at = START - 30 * SEC
    args = prices(inputs(at, ev=10.0, ess=1.0, house=0.3, monthly_peak_kw=grid), 0.20)
    args["execution"]["charger"] = dict(
        force=1, phase=1, current_a=6, stopped_since=(at - 300 * SEC).isoformat()
    )
    args["caps"] = replace(
        args["caps"],
        grid_connection_kw=grid,
        ac_charge_kw=0.0,
        ac_discharge_kw=0.0,
        battery_charge_kw=0.0,
        battery_discharge_kw=0.0,
        ess_min_kwh=0.4,
    )
    args["policy"] = replace(
        args["policy"],
        billing_floor_kw=grid,
        automatic_peak_kw=grid,
        ev_value_eur_kwh=0.0,
        capacity_eur_kw_month=0.0,
    )
    goals = (
        Goal("departure", "Late", at + 15 * MIN, 100 * 10.6 / 60, priority=90),
        Goal("second", "Early", at + 10 * MIN, 17.0, priority=40),
    )
    args["goals"] = goals[::-1] if reverse else goals
    return args


def concurrent(next_target=35.0):
    at = START - 30 * SEC
    args = prices(
        inputs(
            at,
            ev=32.0,
            ess=2.5,
            house=0.4,
            monthly_peak_kw=5.0,
            ev_power_kw=1.38,
            charger={"phase": 1, "current_a": 6, "force": 2},
        )
    )
    args["reserve"].used_at = at - 240 * MIN
    g = Goal("required", "Required", at + 120 * MIN, 60.0)
    args["goals"] = (
        g,
        Goal("next", "Later", at + 240 * MIN, 100 * next_target / 60),
        Goal("trip", "Trip", at + 300 * MIN, kind="trip", distance_km=60.0, return_at=at + 400 * MIN),
    )
    args["appliances"] = (
        Appliance(
            "running", at - 60 * SEC, at + 4 * MIN, 300.0, ((0.0, 500.0), (300.0, 0.0)), 0.0, at - 60 * SEC
        ),
        Appliance("fixed", at, at + 5 * MIN, 300.0, ((0.0, 2700.0), (300.0, 0.0)), 0.0),
        Appliance("move", at, at + 10 * MIN, 300.0, ((0.0, 2100.0), (300.0, 0.0)), 0.0),
    )
    args["caps"] = replace(args["caps"], grid_connection_kw=5.0, ac_discharge_kw=0.5)
    return args


def split(args, values, minutes=15):
    at = args["start"]
    mid = at + minutes * MIN
    args["series"] = tuple(
        replace(s, periods=(Period(at, mid, values[s.kind][0]), Period(mid, at + WEEK, values[s.kind][1])))
        if s.kind in values
        else s
        for s in args["series"]
    )
    return args


def below_reserve():
    at = START - 30 * SEC
    args = prices(inputs(at, ess=1.9, ev=10., house=0.3, monthly_peak_kw=2.4), 0.2, 0.04)
    args["policy"] = replace(
        args["policy"], ess_value_eur_kwh=0., ev_value_eur_kwh=0., automatic_peak_kw=2.4,
        billing_floor_kw=2.4, capacity_eur_kw_month=0.,
    )
    args["caps"] = replace(
        args["caps"], ess_capacity_kwh=10., ess_min_kwh=2., ess_automatic_soc_percent=20.,
        ess_lower_soc_percent=5., ess_recovery_hysteresis_pp=2., grid_connection_kw=2.4,
        ac_charge_efficiency=0.93, ac_discharge_efficiency=0.93,
    )
    args["reserve"].observe(at, 1.9, args["caps"])
    assert args["reserve"].used_at is None
    return args


@pytest.mark.parametrize("solar", [0., 0.5, 0.3 + 0.1 / (0.25 * 0.93), 2.])
def test_04_discharge_only_from_projected_surplus(solar):
    args = split(below_reserve(), {"pv_ac": (solar, 0.)})
    req = Request.capture(**args)
    model = Joint(req, order=Order((Command("idle", req.start, 0, 0),)))
    result = evaluate(model, req.deadline)
    rows = result.candidate.dispatch
    assert not rows[0].discharge and not result.audit.priority
    if solar == 2.:
        # 1.7 kW of surplus for 15 minutes, less conversion losses and the opening deficit.
        used = sum(d.discharge * (d.end - d.start).total_seconds() / 3600 for d in rows)
        assert used == pytest.approx(1.7 * 0.25 * 0.93 - 0.1)
        assert result.audit.ess == pytest.approx(2.)
    else:
        assert not any(d.discharge for d in rows)
        assert result.audit.ess == pytest.approx(1.9)
        assert not any(d.ac_in for d in rows)


def test_04_17_skip_early_discharge_and_serve_later_appliance():
    from energymanager.v6.scheduling import plausible_supply

    args = below_reserve()
    at = args["start"]
    args["caps"] = replace(args["caps"], ac_charge_kw=0.15)
    start = at + 150 * MIN
    args["appliances"] = (Appliance("wash", start, start + 15 * MIN, 900., ((0., 1800.), (900., 0.)), 0.),)
    # One quarter cannot refill the reserve in time for the expensive second quarter.
    # Two more hours of sun can support 3.1 kW of load on a 2.4 kW connection.
    cuts = [at, at + 15 * MIN, at + 30 * MIN, start, start + 15 * MIN, at + WEEK]
    values = {
        "pv_ac": (0.5, 0., 2., 0., 0.),
        "house": (0.3, 0.3, 0.3, 1.3, 0.3),
        "purchase": (0.2, 0.9, 0.2, 0.2, 0.2),
    }
    args["series"] = tuple(
        replace(s, periods=tuple(Period(a, b, v) for a, b, v in zip(cuts, cuts[1:], values[s.kind])))
        if s.kind in values else s for s in args["series"]
    )
    plan = search(args)
    assert plan.best and plan.disposition() == "verified"
    candidate = plan.best.candidate
    assert candidate.starts == (("wash", start),)
    assert plausible_supply(plan.request, Order(candidate.commands, candidate.starts))
    assert not any(d.discharge for d in candidate.dispatch if d.start < at + 30 * MIN)
    assert any(d.discharge for d in candidate.dispatch if d.start == start)
    assert max(n for _, n in plan.best.audit.imports) * 4 <= 2.4
    assert plan.best.audit.ess == pytest.approx(2.)
    assert not plan.grants


def trade(active=True):
    at = START - 30 * SEC
    args = prices(inputs(at, ev=10.0, ess=2.3, house=1.6, monthly_peak_kw=3.6))
    args["policy"] = replace(args["policy"], ev_value_eur_kwh=0.0, ess_value_eur_kwh=0.0)
    args["caps"] = replace(args["caps"], grid_connection_kw=3.6, ac_discharge_kw=0.0, phases=(1,))
    args["goals"] = (Goal("d", "Daily", at + 30 * MIN, 100 * 10.25 / 60, "daily"),)
    args["appliances"] = (Appliance("flex", at, at + 30 * MIN, 900.0, ((0.0, 1520.0), (900.0, 0.0)), 0.0),)
    if active:
        args["reserve"].used_at = at - 240 * MIN
    return split(args, {"purchase": (0.05, 0.5), "house": (1.6, 0.3)})


@pytest.mark.parametrize("grid,amps", [(2.2, (0, 6, 7, 8)), (1.75, (0, 6))])
def test_10_11_18_six_partial_witnesses(grid, amps):
    s = search(short(grid))
    assert s.disposition() == "partial" and s.proof.kind == "connection_and_supply"
    assert s.proof.upper < 10.6 and s.best.candidate.commands[0].amps == max(amps)
    selected = {
        a.candidate.commands[0].amps: a
        for a in s.alternatives
        if len(a.candidate.commands) == 1
        or (len(a.candidate.commands) == 2 and a.candidate.commands[-1].at == s.request.start + 15 * MIN)
    }
    assert sorted(selected) == list(amps)
    for amp, v in selected.items():
        assert assess(s.request, v.candidate, s.scope) == v.audit
        early, late = v.audit.goals
        preparation = 5 if amp > 6 else 0
        assert early.stock == pytest.approx(10 + amp * 0.23 * 0.9 * (565 - preparation) / 3600)
        assert late.stock == pytest.approx(10 + amp * 0.23 * 0.9 * (865 - preparation) / 3600)
        assert late.credited == pytest.approx(max(0.0, late.stock - 10.2))
        if amp == 6:
            assert early.credited == pytest.approx(0.194925)
            assert early.shortfall > 0 and late.shortfall > 0
    print("steady", grid, [(amp, v.audit.charged) for amp, v in selected.items()])


def test_10_11_permutation():
    args = short(reverse=True)
    args["goals"] = tuple(
        replace(g, id=str(i), priority=100 - g.priority) for i, g in enumerate(args["goals"])
    )
    s = search(args)
    assert s.best.candidate.commands[0].amps == 8


def test_05_17_recovery_changes_both():
    economic = search(trade(False))
    active = search(trade())
    assert economic.best and active.best
    newer = active.best
    assert newer.audit.priority.pv == 0
    assert newer.audit.priority.prefixes[0][1] == pytest.approx(0.475)
    assert newer.candidate.starts[0][1] > economic.best.candidate.starts[0][1]
    assert newer.audit.bill.cash > economic.best.audit.bill.cash
    # Compare against both single changes with exactly the same obligation.
    from energymanager.v6.recovery import earlier
    from energymanager.v6.scheduling import steady

    req = active.request
    for start, early in [(req.start, False), (req.start + 15 * MIN, True)]:
        orders = steady(req, (("flex", start),), False)
        order = next(
            o for o in orders if any(c.amps for c in o.commands) and bool(o.commands[0].amps) == early
        )
        sibling = evaluate(Joint(req, order=order, scope=active.scope), req.deadline)
        assert earlier(newer.audit.priority, sibling.audit.priority, req.start) == 1
        print(
            "recovery",
            early,
            start,
            sibling.audit.bill.score,
            newer.audit.bill.score,
            sibling.audit.priority.prefixes[0],
            newer.audit.priority.prefixes[0],
        )
    with pytest.raises(Miss):
        assess(req, newer.candidate, active.scope, replace(newer.audit.priority, pv=0.2))


@pytest.mark.parametrize("dc", [True, False])
def test_05_15_solar_before_residual(dc):
    at = START - 30 * SEC
    args = prices(inputs(at, ev=48.0, ess=1.8, house=0.5, monthly_peak_kw=3.0))
    args["reserve"].used_at = at - 150 * MIN
    args["caps"] = replace(args["caps"], ac_discharge_kw=0.0, ac_charge_efficiency=1.0, dc_efficiency=1.0)
    args["context"]["curtail_dc"] = True
    split(args, {"pv_dc": (0.0, 2.4)} if dc else {"pv_ac": (0.0, 2.9)})
    s = search(args)
    bound = s.best.audit.priority
    assert bound.cutoff == at + 30 * MIN and bound.pv == pytest.approx(0.6)
    assert bound.prefixes[0][1] == pytest.approx(0.4) and bound.grid == pytest.approx(0.4)
    assert bound.remaining == pytest.approx(0.0)


@pytest.mark.parametrize("configured", [6, 8])
def test_05_10_partial_before_recovery(configured):
    args = short()
    args["execution"]["charger"]["current_a"] = configured
    args["caps"] = replace(args["caps"], ac_charge_kw=2.0, battery_charge_kw=2.0, ess_min_kwh=1.4)
    args["reserve"].used_at = args["start"] - 230 * MIN
    s = search(args)
    assert s.best.candidate.commands[0].amps == 8 and s.disposition() == "partial"
    six = next(v for v in s.alternatives if v.candidate.commands[0].amps == 6)
    from energymanager.v6.recovery import earlier

    # Stopped current preparation gives the other setting five additional
    # seconds for recovery. Service must win with both recovery orderings.
    assert earlier(six.audit.priority, s.best.audit.priority, s.request.start) == (1 if configured == 8 else -1)


@pytest.mark.parametrize("target", [35.0, 39.0])
def test_05_17_automatic_walkthrough(target):
    a = concurrent(target)
    s = search(a)
    assert s.disposition() == "verified"
    plan = s.best.candidate
    assert plan.commands[0].amps == 0 and dict(plan.starts)["move"] >= s.request.start + 5 * MIN
    assert dict(plan.starts)["running"] < s.request.start and s.best.audit.priority
    assert s.best.audit.charged >= max(36, target) - 32 - 1e-9
    assert all(g.status == "met" for g in s.best.audit.goals)


@pytest.mark.parametrize("location", ["context", "observation"])
def test_09_retired_one_goal_override_never_becomes_automatic_authority(location):
    a = concurrent()
    legacy = {"enabled": True, "reference_kwh": 30, "limit_kwh": 36}
    if location == "context":
        a["context"]["manual"] = legacy
    else:
        a["observation"] = replace(a["observation"], ev_progress={"manual": legacy})
    with pytest.raises(ValueError, match="Manual SoC"):
        Request.capture(**a)


def remove_vehicle_reading(args):
    args["observation"] = replace(args["observation"], ev_state_known=False)
    args["readings"] = tuple(r for r in args["readings"] if r.field != "ev_kwh")


def test_06_unknown_stock_independent():
    a = inputs(ev_state_known=False)
    a["goals"] = (Goal("g", "Goal", START + 60 * MIN),)
    s = search(a)
    assert s.disposition() == "independent" and s.best.audit.goals[0].stock is None
    assert not s.best.audit.charged and s.best.audit.bill.ev_value == 0


def test_06_external_stops_terminal_credit():
    a = prices(inputs(ev=60.0))
    a["goals"] = (
        Goal("far", "Far", START + 30 * MIN, kind="trip", distance_km=400.0, return_at=START + 60 * MIN),
        Goal("later", "Later", START + 120 * MIN),
    )
    s = search(a)
    assert s.disposition() == "independent" and s.best.audit.ev is None
    assert s.best.audit.goals[-1].status == "unknown"
    assert s.best.audit.bill.ev_value == pytest.approx(60 * s.request.policy.ev_value_eur_kwh)


def test_10_17_forced_competition_and_resolution():
    a = short()
    a["goals"] = (Goal("d", "Daily", a["start"] + 15 * MIN, 100 * 10.30 / 60, "daily"),)
    a["appliances"] = (
        Appliance("flex", a["start"], a["start"] + 15 * MIN, 900.0, ((0.0, 900.0), (900.0, 0.0)), 0.0),
    )
    s = search(a)
    assert s.disposition() == "conflict" and not s.best and s.proof.kind == "competing_load"
    assert s.resolutions and s.resolutions[0]["change"] == "flex"
    assert s.resolutions[0]["candidate"].original != s.request.digest
    assert {x["change"] for x in s.resolutions} == {"flex", "d"}
    assert s.pending()["withheld"] == ("flex",)
    assert len({dict(x["candidate"].starts)["flex"] for x in s.resolutions}) == 2


def test_10_restricted_failure_never_conflict():
    a = inputs(ev=48.0)
    a["caps"] = replace(a["caps"], grid_connection_kw=0.5, ac_discharge_kw=0.0)
    s = search(a)
    assert s.disposition() == "unresolved" and s.misses and not s.proof


def test_14_known_later_service_only():
    a = prices(
        inputs(
            ev=30.0, monthly_peak_kw=7.0, charger={"phase": 1, "current_a": 16, "force": 2}, ev_power_kw=3.68
        )
    )
    a["policy"] = replace(a["policy"], consumption_kwh_per_100km=16.0)
    a["caps"] = replace(a["caps"], ev_capacity_kwh=46.8)
    trip = Goal(
        "trip", "Trip", START + 330 * MIN, kind="trip", distance_km=200.0, return_at=START + 360 * MIN
    )
    a["goals"] = (trip, Goal("next", "Later", START + 500 * MIN, 50.0))
    stop = START + SEC * (16.58 * 3600 / 3.68 / 0.9)
    order = Order(
        (
            Command("on", START, 1, 16),
            Command("off", stop, 0, 0),
            Command("later", START + 370 * MIN, 1, 16),
            Command("done", START + 540 * MIN, 0, 0),
        )
    )
    # The second opportunity must actually complete the later goal.
    a["goals"] = (trip, replace(a["goals"][1], deadline=START + 550 * MIN))
    req = Request.capture(**a)
    z = evaluate(Joint(req, order=order, scope=Scope.capture(req)), req.deadline)
    assert z.audit.above[-1].goal == "next" and z.audit.above[-1].residual == pytest.approx(8.82)
    a["goals"] = (trip,)
    req = Request.capture(**a)
    with pytest.raises(Miss):
        evaluate(Joint(req, order=order, scope=Scope.capture(req)), req.deadline)


def test_17_adjacent_request_domains():
    args = prices(
        inputs(
            ev=40.0, ev_power_kw=1.38, monthly_peak_kw=6.0, charger={"phase": 1, "force": 2, "current_a": 6}
        )
    )
    req = Request.capture(**args)
    order = Order(
        (
            Command("a", START, 1, 6),
            Command("b", START + 100 * SEC, 1, 7),
            Command("c", START + 200 * SEC, 0, 0),
        ),
        (),
        (Window("b", START + 80 * SEC, START + 180 * SEC), Window("c", START + 120 * SEC, START + 250 * SEC)),
    )
    m = Joint(req, order=order)
    result = evaluate(m, req.deadline)
    assert result.candidate.commands[1].at <= result.candidate.commands[2].at


async def test_18_worker_partial_round_trip():
    req = Request.capture(**short(1.75))
    answer = await Planner().plan(req, finalization_seconds=2.0)
    assert answer.status == "partial" and answer.candidate.commands[0].amps == 6
    assert answer.evidence["proof"].request == req.digest


def test_10_18_withdraw_incomparable_timeout_fallback():
    req = Request.capture(**short())
    at = req.start
    history = []
    s = Search(req, req.deadline, history.append, lambda _: None, invalidate=lambda: history.append(None))
    s.scope = Scope.capture(req, True)
    early = Order((Command("a", at, 1, 8), Command("b", at + 490 * SEC, 0, 0)))
    late = Order(
        (Command("idle", at, 0, 0), Command("a", at + 280 * SEC, 1, 8), Command("b", at + 900 * SEC, 0, 0))
    )
    both = Order((Command("a", at, 1, 8), Command("b", at + 900 * SEC, 0, 0)))
    for order in (early, late):
        s.trial(order, "service")
    assert len(s.frontier) == 2 and history[0] and history[-1] is None
    assert s.disposition() == "unresolved" and s.best is None
    s.trial(both, "service")
    assert history[-1] and s.best and len(s.frontier) == 1


def test_06_10_short_trip_cannot_fund_later_delivery():
    a = short()
    at = a["start"]
    a["policy"] = replace(a["policy"], consumption_kwh_per_100km=20.0)
    a["goals"] = (
        Goal("trip", "Trip", at + 15 * MIN, kind="trip", distance_km=60.0, return_at=at + 60 * MIN),
        Goal("next", "Later", at + 80 * MIN, 40.0),
    )
    s = search(a)
    assert s.disposition() == "partial" and s.best.audit.ev is None
    assert s.best.audit.goals[0].shortfall > 0 and s.best.audit.goals[1].status == "unknown"
    assert s.best.candidate.commands[0].amps == 8


def test_05_10_17_tightened_deadline():
    from energymanager.v6.transport import _request

    a = concurrent()
    a["appliances"] = (*a["appliances"][:2], replace(a["appliances"][2], deadline=a["start"] + 4 * MIN))
    s = search(a)
    assert s.disposition() == "conflict" and not s.best and s.proof.kind == "mean_finish"
    assert len(s.resolutions) == 1
    option = s.resolutions[0]
    assert s.pending()["running"] == (("running", a["start"] - 60 * SEC),)
    assert "move" in s.pending()["withheld"]
    assert option["original"] == s.request.digest and option["change"] == "move"
    alt = _request(option["effective"])
    assert alt.started == s.request.started and alt.deadline == s.request.deadline
    assert assess(alt, option["candidate"], Scope.capture(alt), option["audit"].priority) == option["audit"]
    with pytest.raises(ValueError):
        assess(s.request, option["candidate"])


def test_05_18_priority_is_schedule_specific():
    s = search(trade())
    old = s.best.candidate
    changed = replace(old, commands=(replace(old.commands[0], identity="edited"), *old.commands[1:]))
    with pytest.raises(Miss, match="Stale recovery schedule"):
        assess(s.request, changed, s.scope, s.best.audit.priority)


def test_06_unknown_vehicle_keeps_running_cycle():
    a = concurrent()
    remove_vehicle_reading(a)
    s = search(a)
    assert s.disposition() == "independent" and not s.best.audit.charged
    assert dict(s.best.candidate.starts)["running"] < s.request.start


def test_11_coincident_goals_credit_once():
    a = short()
    a["goals"] = (*a["goals"], replace(a["goals"][1], id="duplicate"))
    s = search(a)
    assert len(s.best.audit.goals) == 3
    assert sum(g.credited for g in s.best.audit.goals) == pytest.approx(s.best.audit.charged)


def test_05_17_permuted_walkthrough_preserves_service():
    a = concurrent()
    a["appliances"] = tuple(replace(j, identity=str(i)) for i, j in enumerate(reversed(a["appliances"])))
    a["goals"] = a["goals"][::-1]
    s = search(a)
    assert s.disposition() == "verified"
    assert dict(s.best.candidate.starts)["0"] == s.request.start + 5 * MIN
    assert s.best.audit.charged == pytest.approx(4.0, abs=1e-9)


def reserve_placement(active):
    a = concurrent()
    deadline = a["start"] + 15 * MIN
    a["appliances"] = (*a["appliances"][:2], replace(a["appliances"][2], deadline=deadline))
    if not active:
        a["reserve"].used_at = None
    a["caps"] = replace(a["caps"], ac_charge_kw=4.0, battery_charge_kw=4.0, ess_min_kwh=3.0)
    return split(a, {"purchase": (0.05, 0.5)}, 10)


@pytest.mark.parametrize(
    "active, amps, stop_seconds, expected_kwh",
    [
        (False, 11, 6964.110672, 4.00000000004),
        (False, 11, 6964.110681, 4.0000000057325),
        (True, 15, 5577.681161, 4.0000000013625),
    ],
)
def test_05_17_fixed_commands_replay_ev_energy(active, amps, stop_seconds, expected_kwh):
    # The two ordinary stops are nine microseconds apart. Each has its own exact energy.
    req = Request.capture(**reserve_placement(active))
    at = req.start
    charge = at + (15 if active else 10) * MIN
    order = Order(
        (
            Command("idle", at, 0, 0),
            Command("charge", charge, 1, amps),
            Command("stop", at + stop_seconds * SEC, 0, 0),
        ),
        (("running", at - MIN), ("fixed", at), ("move", charge - 5 * MIN)),
    )
    result = evaluate(Joint(req, order=order, scope=Scope.capture(req)), req.deadline)
    assert result.candidate.commands == order.commands
    assert result.audit.charged == pytest.approx(expected_kwh, abs=1e-9)


def test_05_17_reserve_reconsiders_costlier_placement():
    results = []
    for active in (False, True):
        s = search(reserve_placement(active))
        assert s.disposition() == "verified"
        at = s.request.start
        audit = s.best.audit
        assert [g.status for g in audit.goals] == ["met", "met", "met"]
        assert sum(g.credited for g in audit.goals) == pytest.approx(4.0, abs=1e-9)
        # Alternate stop times must preserve delivery at the binding goal (v6.continuity).
        required = audit.goals[0]
        assert abs(required.stock - required.target) < 1e-8
        assert audit.charged == pytest.approx(required.stock - s.request.observation.ev_kwh, abs=1e-9)
        results.append(s.best)
    ordinary, priority = results
    assert ordinary.audit.priority is None
    assert dict(ordinary.candidate.starts)["move"] == at + 5 * MIN
    assert dict(priority.candidate.starts)["move"] == at + 10 * MIN
    assert priority.candidate.commands[1].at > ordinary.candidate.commands[1].at
    assert priority.audit.bill.cash > ordinary.audit.bill.cash
    assert priority.audit.priority.prefixes[2][1] == pytest.approx(0.4354166666666667)
    print("combined automatic cash", ordinary.audit.bill.cash, priority.audit.bill.cash)


def test_05_10_17_partial_must_keep_queued_run():
    a = short()
    a["appliances"] = (
        Appliance("needed", a["start"], a["start"] + 15 * MIN, 900.0, ((0.0, 450.0), (900.0, 0.0)), 0.0),
    )
    a["caps"] = replace(a["caps"], ac_charge_kw=2.0, battery_charge_kw=2.0, ess_min_kwh=1.4)
    a["reserve"].used_at = a["start"] - 230 * MIN
    s = search(a)
    assert s.disposition() == "partial" and s.best.candidate.commands[0].amps == 6
    assert all(dict(v.candidate.starts)["needed"] == a["start"] for v in s.alternatives)
    # Still recovering at departure. A sub-ulp terminal remainder is not a shortfall.
    priority = s.best.audit.priority
    assert priority.crossing > a["start"] + 15 * MIN and priority.remaining == pytest.approx(0.0)


def test_17_later_combination_after_two_misses():
    a = prices(inputs(START - 30 * SEC, ev=48.0, house=0.3, monthly_peak_kw=2.0))
    at = a["start"]
    a["caps"] = replace(a["caps"], grid_connection_kw=2.0, ac_discharge_kw=0.0)
    a["appliances"] = tuple(
        Appliance(name, at, at + 10 * MIN, 300.0, ((0.0, 1300.0), (300.0, 0.0)), 0.0)
        for name in ("left", "right")
    )
    s = search(a)
    assert s.disposition() == "verified" and not s.proof
    assert len(s.misses) >= 2 and len(set(dict(s.best.candidate.starts).values())) == 2


@pytest.mark.parametrize("guarded", [True, False])
def test_05_17_commitment_is_counted(guarded):
    a = concurrent()
    at = a["start"]
    a["appliances"] = (
        a["appliances"][0],
        *(replace(j, ready=at + 5 * MIN, deadline=j.deadline + 5 * MIN) for j in a["appliances"][1:]),
    )
    # A phase guard entails zero delivery. A running hold
    # without that guard retains actual charging.
    a["hold"] = at + 60 * SEC
    power = 0.0 if guarded else 1.38
    if guarded:
        a["execution"]["commitment_until"] = at + 60 * SEC
    a["execution"]["commitments"] = [dict(start=at, end=at + 60 * SEC, power_kw=power, phases=1)]
    s = search(a)
    assert s.disposition() == "verified"
    assert s.best.candidate.dispatch[0].ev_kw == pytest.approx(power)
    # Both automatic schedules meet the 4 kWh target at the same projected endpoint.
    assert s.best.audit.charged == pytest.approx(4.0000000013625, abs=1e-9)


def test_06_10_partial_reopens_after_known_return():
    a = short()
    at = a["start"]
    a["policy"] = replace(a["policy"], consumption_kwh_per_100km=20.0)
    a["goals"] = (
        Goal("trip", "Trip", at + 15 * MIN, kind="trip", distance_km=25.0, return_at=at + 30 * MIN),
        Goal("next", "Later", at + 45 * MIN, 100 * 6.5 / 60),
    )
    s = search(a)
    assert s.disposition() == "partial" and all(g.shortfall > 0 for g in s.best.audit.goals)
    assert s.best.audit.goals[0].stock == pytest.approx(10 + 8 * .23 * .9 * (900 - 5 - 35) / 3600)
    assert s.best.audit.goals[1].stock > 5.7
    assert len([c for c in s.best.candidate.commands if c.amps]) == 2


def test_10_17_elapsed_no_automatic_start():
    from energymanager.v6.decisions import alternatives

    a = short()
    at = a["start"]
    a["goals"] = ()
    a["execution"] = dict(a["execution"], capture=dict(application=True))
    a["appliances"] = (Appliance("late", at - 30 * MIN, at - MIN, 900.0, ((0.0, 500.0), (900.0, 0.0)), 0.0),)
    s = search(a)
    assert s.proof.kind == "mean_finish" and s.disposition() == "conflict" and not s.best
    assert not any(e.kind == "finish" for e in s.request.events)
    options = alternatives(s.request, dict(proof=s.proof, options=s.resolutions))
    assert len(options) == 1 and options[0]["change"] == "late"
    start = dict(s.resolutions[0]["candidate"].starts)["late"]
    assert start > at and start + 15 * MIN == s.resolutions[0]["deadline"]
    assert s.request.appliances[0].deadline == at - MIN


def test_06_12_16_two_visits_under_cap():
    from test_v6_economics import setup

    a = setup(amount=0.5, minutes=45)
    at = a["start"]
    a["caps"] = replace(a["caps"], maximum_current_a=6, phases=(1,))
    a["policy"] = replace(a["policy"], billing_floor_kw=1.6, automatic_peak_kw=1.6)
    a["observation"] = replace(a["observation"], monthly_peak_kw=1.6)
    a["readings"] = tuple(replace(x, value=1.6) if x.field == "monthly_peak_kw" else x for x in a["readings"])
    edge = [at, at + 15 * MIN, at + 30 * MIN, at + WEEK]
    a["series"] = tuple(
        replace(
            x,
            periods=tuple(Period(left, right, v) for left, right, v in zip(edge, edge[1:], (0.3, 1.6, 0.3))),
        )
        if x.kind == "house"
        else x
        for x in a["series"]
    )
    s = search(a)
    assert s.best and s.disposition() == "verified" and not s.certificate, s.misses[:4]
    rows = s.best.candidate.dispatch
    assert all(v <= 0.4 + 1e-9 for _, v in s.best.audit.imports)
    assert all(r.ev_kw == 0 for r in rows if edge[1] <= r.start < edge[2])
    assert any(r.ev_kw > 0 for r in rows if r.start < edge[1])
    assert any(r.ev_kw > 0 for r in rows if edge[2] <= r.start < at + 45 * MIN)
