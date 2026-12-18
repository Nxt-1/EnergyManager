"""Synthetic executable comparisons and diagnostics, with no operating authority."""

from dataclasses import replace
from time import monotonic

import pytest
from test_v6_authority import mixed
from test_v6_replay import MIN, SEC, WEEK
from test_v6_service import search, short, split, trade

from energymanager.domain import Goal
from energymanager.v6.chronology import Order
from energymanager.v6.linear import Miss
from energymanager.v6.planning import Planner, Search
from energymanager.v6.preferences import pressure
from energymanager.v6.request import Period, Request
from energymanager.v6.scheduling import endpoint


def setup(lead=0, amount=0.207, stock=10.0, minutes=60):
    a = short(10.0)
    a["policy"] = replace(a["policy"], completion_margin_minutes=lead)
    if stock != 10.0:
        a["observation"] = replace(a["observation"], ev_kwh=stock)
        a["readings"] = tuple(replace(r, value=stock) if r.field == "ev_kwh" else r for r in a["readings"])
    a["goals"] = (
        (Goal("work", "Charge", a["start"] + minutes * MIN, 100 * (stock + amount) / 60),) if amount else ()
    )
    return a


def compare(a, alternatives, amount=0.207):
    req = Request.capture(**a)
    kept = []
    s = Search(req, req.deadline - 1, kept.append, lambda _: None)
    verified = []
    for steps in alternatives:
        plan = {req.start: (0, 0)}
        plan.update({req.start + t * SEC: (p, i) for t, p, i in steps})
        if steps:
            order = endpoint(req, plan, (), req.end, amount)
        else:
            from energymanager.v6.service import idle_commands

            order = Order(idle_commands(req))
        assert order
        s.trial(order, "paired")
        assert not s.misses, s.misses
        assert s.best
        verified.append(s.best if s.best.candidate.commands == order.commands else s.rival)
    assert all(verified)
    print(
        "choice", [(v.audit.bill.score, s.rating(v).total, v.audit.preferences) for v in verified], flush=True
    )
    return s, verified


@pytest.mark.parametrize("lead,premium,index", [(0, 0.003, 1), (20, 0.003, 0), (20, 0.006, 1), (0, 0.001, 0)])
def test_11_12_lead_changes_selection(lead, premium, index):
    a = split(setup(lead), {"purchase": (0.2 + premium / 0.23, 0.2)}, 40)
    s, (early, late) = compare(a, [[(1765, 1, 6)], [(2365, 1, 6)]])
    assert s.best == (early, late)[index]
    assert early.audit.preferences.margins[0][1] == pytest.approx(20)
    assert late.audit.preferences.margins[0][1] == pytest.approx(10)
    assert s.rating(late).total - s.rating(early).total == pytest.approx(
        (0.0045 if lead else 0.002) - premium
    )
    assert early.audit.charged == pytest.approx(late.audit.charged)


@pytest.mark.parametrize(
    "edits,component",
    [
        ([(0, 1, 6), (275, 0, 0), (995, 1, 6)], "interruptions"),
        ([(0, 1, 6), (335, 1, 7)], "amperes"),
        ([(0, 1, 6), (335, 3, 6)], "phases"),
    ],
)
@pytest.mark.parametrize("price", [0.2, 2.0])
def test_12_changes_and_continuity(edits, component, price):
    a = split(setup(amount=0), {"purchase": (0.2, price)}, 6)
    if component in ("interruptions", "phases"):
        a = split(a, {"purchase": (price, 0.2)}, 6)
    s, (flat, alternative) = compare(a, [[(0, 1, 6)], edits])
    assert getattr(alternative.audit.preferences, component) > 0
    assert s.best == (flat if price == 0.2 else alternative)


@pytest.mark.parametrize("early_rate", [0.2, 0.01])
def test_12_14_care(early_rate):
    a = split(setup(amount=0.9936, stock=57.0, minutes=1440), {"purchase": (early_rate, 0.2)}, 100)
    s, (early, late) = compare(a, [[(0, 1, 6)], [(22 * 3600, 1, 6)]], 0.9936)
    assert early.audit.preferences.exposure_days > late.audit.preferences.exposure_days
    assert s.best == (early if early_rate < 0.2 else late)


@pytest.mark.parametrize("benefit", [0.00005, 0.01])
def test_12_13_allocation(benefit):
    a = setup(amount=0)
    a["policy"] = replace(a["policy"], ev_value_eur_kwh=0.2 / 0.9 - benefit)
    s, (idle, on) = compare(a, [[], [(0, 1, 6)]])
    assert idle.audit.bill.score < on.audit.bill.score
    assert s.best == (on if benefit < 0.0001 else idle)
    # No externally supplied waveform in this check.
    generated = search(a)
    assert generated.best
    assert (generated.best.audit.charged > 0) == (benefit < 0.0001)


def storage(a):
    a["caps"] = replace(
        a["caps"],
        ess_min_kwh=1.0,
        ess_capacity_kwh=1.5,
        ac_charge_efficiency=1.0,
        ac_charge_kw=2.0,
        battery_charge_kw=2.0,
    )
    a["policy"] = replace(a["policy"], ess_value_eur_kwh=0.5)
    return a


@pytest.mark.parametrize("later", [0.2001, 0.3])
def test_12_13_pressure(later):
    a = storage(short(2.5))
    a["goals"] = ()
    s = search(split(a, {"purchase": (0.2, later)}))
    assert s.best, s.misses
    first = s.best.audit.imports[0][1]
    assert first == pytest.approx(0.375 if later < 0.21 else 0.575)
    assert pressure({a["start"]: 0.625}, {a["start"]: 0.625}, 0.6) == pytest.approx(0.025)


def test_11_partial_credit_clipped():
    s = search(short(1.75))
    best = s.best.audit
    assert best.charged == pytest.approx(0.298425)
    # First 0.20 kWh retains its original 10 minute deadline. The
    # last part of the second window starts only at that credit boundary.
    rate = 1.38 * 0.9 / 3600
    expected = (rate * 565**2 / 1200 + 0.5 * rate * (865 - 0.2 / rate) ** 2 / 1800) / 0.6
    assert best.preferences.readiness == pytest.approx(expected)


@pytest.mark.parametrize("improve", [True, False])
def test_16_18_keep_witness(monkeypatch, improve):
    import energymanager.v6.planning as planning

    req = Request.capture(**storage(mixed()))
    kept = []
    s = Search(req, req.deadline - 1, kept.append, lambda _: None)
    orig = planning.evaluate

    def wrapped(m, *args, **kw):
        if m.limits and m.balanced:
            assert kept
            if not improve:
                raise Miss("interrupted comparison")
        return orig(m, *args, **kw)

    monkeypatch.setattr(planning, "evaluate", wrapped)
    s.run()
    assert s.best and s.certificate, s.misses
    witness = s.certificate.witness
    assert kept[0] == witness
    assert s.best.candidate.commands == witness.candidate.commands
    assert (s.rating(s.best).total < s.rating(witness).total) == improve
    assert improve or s.best == witness


def scenario(kind, stock=10.0):
    a = setup(amount=0, stock=stock)
    # Two early quarters followed by a single demand quarter.
    a["caps"] = replace(
        a["caps"],
        ess_min_kwh=0.5,
        ess_capacity_kwh=1.5,
        ac_charge_efficiency=1.0,
        ac_discharge_efficiency=1.0,
        ac_charge_kw=1.0,
        battery_charge_kw=1.0,
        ac_discharge_kw=2.0,
        battery_discharge_kw=2.0,
    )
    a["policy"] = replace(a["policy"], ess_value_eur_kwh=0.0)
    a["context"]["curtail_ac"] = True
    rates = {"house": (0.0, 0.0, 4.0, 0.0), "purchase": (0.1, 0.1, 0.6, 0.1), "sale": (0.0, 0.0, 0.0, 0.0)}
    if kind == "store":
        a["caps"] = replace(a["caps"], ess_min_kwh=1.0)
    if kind == "hold":
        rates["house"] = (1.0, 1.0, 4.0, 0.0)
        a["caps"] = replace(a["caps"], ac_charge_kw=0.0, battery_charge_kw=0.0)
    elif kind == "room":
        # Valuable future inventory, otherwise equal-valued early load.
        rates.update(
            house=(1.0, 1.0, 0.0, 0.0),
            pv_ac=(0.0, 0.0, 4.0, 0.0),
            sale=(-0.2,) * 4,
            purchase=(0.0, 0.0, 0.5, 0.5),
        )
        a["policy"] = replace(a["policy"], ess_value_eur_kwh=0.1)
        a["caps"] = replace(a["caps"], ac_charge_kw=4.0, battery_charge_kw=4.0)
    t = a["start"]
    points = [t, t + 15 * MIN, t + 30 * MIN, t + 45 * MIN, t + WEEK]
    a["series"] = tuple(
        replace(
            s, periods=tuple(Period(points[i], points[i + 1], float(x)) for i, x in enumerate(rates[s.kind]))
        )
        if s.kind in rates
        else s
        for s in a["series"]
    )
    return a


@pytest.mark.parametrize("excess", [0.0, 5e-10, 1e-9, 1.01e-9])
def test_fixed_ev_normal_boundary_in_ess_comparison(excess):
    from energymanager.v6.activities import diagnose
    from energymanager.v6.assessment import assess
    from energymanager.v6.evaluation import evaluate
    from energymanager.v6.joint import Joint
    from energymanager.v6.service import Scope

    # Generate a feasible dispatch, then replay its exact commands against a 10.5 kWh normal target.
    a = scenario("store", stock=10.5 + excess - 0.207)
    seed = Request.capture(**a)
    order = endpoint(seed, {seed.start: (0, 0), seed.start + MIN: (1, 6)}, (), seed.end, 0.207)
    fixed = evaluate(Joint(seed, order=order, balanced=True), monotonic() + 10).candidate
    a["policy"] = replace(a["policy"], normal_soc_percent=17.5)
    req = Request.capture(**a)
    candidate = replace(fixed, original=req.digest, effective=req.digest)
    scope = Scope.capture(req)
    if excess > 1e-9:
        with pytest.raises(Miss, match="Unjustified above-normal increment"):
            assess(req, candidate, scope)
        return

    audit = assess(req, candidate, scope)
    assert audit.ev == 10.5 + excess
    report = diagnose(req, candidate, audit, scope, (), (), 1, monotonic() + 10)
    assert report["status"] == "complete" and report["probes"] == 1
    peer = report["rows"][0]["comparison"]
    assert peer.candidate.commands == candidate.commands
    assert peer.audit.ev == audit.ev
    ordinary = Joint(req, order=order)
    assert ordinary.matrix.hi[ordinary.pieces[-1].ev_stock] == 10.5


def diagnostic(a, maximum=3, peers=()):
    from energymanager.v6.activities import diagnose
    from energymanager.v6.service import idle_commands

    req = Request.capture(**a)
    s = Search(req, req.deadline - 1, lambda _: None, lambda _: None)
    s.trial(Order(idle_commands(req)), "joint")
    assert s.best, s.misses
    return (
        req,
        s,
        diagnose(req, s.best.candidate, s.best.audit, s.scope, (), peers, maximum, monotonic() + 15),
    )


@pytest.mark.parametrize(
    "kind,purpose",
    [("hold", "preserve_for_later_use"), ("store", "tariff_shift"), ("room", "forecast_pv_capture")],
)
def test_19_grouped_discovery(kind, purpose):
    from energymanager.v6.activities import diagnose

    req, s, report = diagnostic(scenario(kind))
    assert report["status"] == "complete", str(report)[:500]
    visible = [x for x in report["rows"] if x["visible"]]
    assert len(visible) >= 1, str(report)[:400]
    item = next(x for x in visible if purpose in x["purposes"])
    if kind == "room":
        assert item["later_pv_kwh"] >= 0.1 and abs(item["financial_eur"]) < 0.005
    if kind == "store":
        assert len(item["intervention"].periods) == 2
        assert "anticipatory_quarter_reduction" in item["purposes"]
    peer = item["comparison"]
    repeat = diagnose(req, s.best.candidate, s.best.audit, s.scope, (), (peer,), 0, monotonic() + 5)
    assert repeat["reused"] and not repeat["probes"]
    wrong = replace(peer, candidate=replace(peer.candidate, original="old"))
    rejected = diagnose(req, s.best.candidate, s.best.audit, s.scope, (), (wrong,), 0, monotonic() + 5)
    assert rejected["status"] == "incomplete" and not rejected["reused"]


def test_19_threshold_and_negative_control():
    from energymanager.v6.activities import relevant

    assert relevant(0.005, 0.0, 0.0) and relevant(0.0, 0.1, 0.0) and relevant(-0.01, 0.0, 0.1)
    assert not relevant(0.00499, 0.09999, 0.09999)
    assert relevant(0.0, 0.0, 0.0, recovery=True)
    req, _, report = diagnostic(setup(amount=0))
    assert report["status"] == "complete" and not report["rows"]
    assert report["coverage"] == [(req.start, req.end)]
    req, _, report = diagnostic(scenario("store"), maximum=0)
    assert report["status"] == "incomplete" and report["omitted"] and not report["rows"]
    assert report["coverage"] == [(req.start + 30 * MIN, req.end)]


def test_19_unresolved_probe_only_excludes_its_own_periods(monkeypatch):
    from energymanager.v6 import activities

    def inconclusive(*args):
        raise activities.Miss("Synthetic unresolved comparison")

    monkeypatch.setattr(activities, "probe", inconclusive)
    req, _, report = diagnostic(scenario("store"))
    assert report["status"] == "incomplete" and report["unresolved"] == 1 and not report["omitted"]
    assert report["coverage"] == [(req.start + 30 * MIN, req.end)]


def test_19_review_coverage_follows_time_not_rank_and_preserves_gaps():
    from energymanager.v6.activities import Intervention, review_coverage

    req = Request.capture(**scenario("room"))
    a, b, c, d = (req.start + i * MIN for i in (5, 10, 15, 20))
    gaps = [Intervention("room", ((c, d), (d, req.end)), 1.0), Intervention("hold", ((a, b),), 0.1)]
    assert review_coverage(req, gaps) == [(req.start, a), (b, c)]
    assert review_coverage(req, [Intervention("room", ((req.start, b), (c, req.end)), 1.0)]) == [(b, c)]


async def test_05_08_19_worker_and_preemption(monkeypatch):
    import asyncio

    planner = Planner()
    req = Request.capture(**trade())
    result = await planner.plan(req, finalization_seconds=2.0)
    assert result.candidate and planner.diagnostics.process is None
    report = await planner.explain(req, result, maximum=0, seconds=8.0)
    assert report["rows"][0]["policy"] == result.evidence["audit"].priority
    assert report["rows"][0]["visible"]
    started = asyncio.Event()
    real = planner.diagnostics.run

    async def diagnostics(data, progress, deadline):
        return await real(data, lambda name: started.set(), deadline=deadline)

    monkeypatch.setattr(planner.diagnostics, "run", diagnostics)
    task = asyncio.create_task(planner.explain(req, result, maximum=2, seconds=8.0))
    await asyncio.wait_for(started.wait(), 5.0)
    replacement = await planner.plan(Request.capture(**setup(amount=0)), finalization_seconds=2.0)
    assert task.cancelled() and planner.diagnostics.process is None and replacement.candidate
    with pytest.raises(ValueError, match="current"):
        await planner.explain(req, result, maximum=2, seconds=8.0)


async def test_16_18_19_parent_checks_dispatch_and_tape(monkeypatch):
    from energymanager.domain import encode
    from energymanager.v6.planning import calculate

    req = Request.capture(**storage(mixed()))
    reply = calculate(
        dict(request=req.canonical, key=req.digest, cutoff=req.deadline - 3),
        lambda _: None,
        wall_deadline=req.deadline,
    )
    p = Planner()

    async def receive(data, progress, deadline):
        return reply.copy()

    monkeypatch.setattr(p.worker, "run", receive)
    out = await p.plan(req, finalization_seconds=1.0)
    witness = reply["certificate"].witness
    assert out.status == "automatic" and out.candidate.dispatch != witness.candidate.dispatch
    assert out.candidate.commands == witness.candidate.commands
    reply["candidate"] = encode(replace(out.candidate, commands=witness.candidate.commands[:-1])).encode()
    with pytest.raises(Miss, match="physical"):
        await p.plan(req, finalization_seconds=1.0)
    reply["candidate"] = encode(out.candidate).encode()
    reply["selection"] = replace(reply["selection"], financial=-100.0)
    with pytest.raises(ValueError, match="selection"):
        await p.plan(req, finalization_seconds=1.0)


def test_16_19_zero_cash_limit_protection():
    from test_v6_joint import prices

    from energymanager.v6.activities import diagnose
    from energymanager.v6.authority import grant
    from energymanager.v6.request import Appliance

    a = prices(mixed(4.0, False, False), 0.0, 0.0)
    a["caps"] = replace(
        a["caps"],
        ess_min_kwh=1.0,
        ac_charge_kw=2.0,
        battery_charge_kw=2.0,
        ac_discharge_kw=2.0,
        battery_discharge_kw=2.0,
        ac_charge_efficiency=1.0,
        ac_discharge_efficiency=1.0,
    )
    a["policy"] = replace(a["policy"], ess_value_eur_kwh=0.0)
    at = a["start"]
    a["appliances"] = (
        Appliance("late", at + 30 * MIN, at + 45 * MIN, 900.0, ((0.0, 5500.0), (900.0, 0.0)), 0.0),
    )
    s = search(a)
    report = diagnose(
        s.request,
        s.best.candidate,
        s.best.audit,
        s.scope,
        (grant(s.request, s.certificate),),
        (),
        0,
        monotonic() + 5,
    )
    proof = next(x for x in report["rows"] if x.get("purposes") == ("quarter_protection",))
    assert proof["visible"] and proof["lower_import_kwh"] > proof["limit_kwh"]
    assert s.best.audit.bill.cash == 0.0 and report["probes"] == 0


def test_11_12_retained_origin_and_subdivision():
    import json

    from energymanager.v6.assessment import assess

    a = setup(lead=20, amount=0.414)
    work = json.loads(Request.capture(**a).work_bytes)
    b = setup(lead=20, amount=0.207, stock=10.207)
    work["earned_kwh"] = 0.207
    work["released_at"] = (a["start"] - 60 * MIN).isoformat()
    for tr in work["origins"] + work["tranches"]:
        tr["released_at"] = work["released_at"]
    b["previous_work"] = work
    s, (v,) = compare(b, [[(1765, 1, 6)]])
    assert v.audit.preferences.readiness == pytest.approx(0.5 * ((6 / 7) * 25 / 120 + 1 / 7))
    assert v.audit.preferences.interruptions == 1
    rows = list(v.candidate.dispatch)
    i = next(i for i, row in enumerate(rows) if row.ev_kw)
    d = rows[i]
    cut = d.start + (d.end - d.start) / 2
    rows[i : i + 1] = [replace(d, end=cut), replace(d, start=cut)]
    split_audit = assess(s.request, replace(v.candidate, dispatch=tuple(rows)))
    assert split_audit.preferences.readiness == pytest.approx(v.audit.preferences.readiness)
    assert split_audit.preferences.variation_kw == v.audit.preferences.variation_kw


@pytest.mark.parametrize("premium", [0.00005, 0.01])
def test_13_joint_choice_between_stores(premium):
    a = storage(setup(amount=0))
    a["caps"] = replace(a["caps"], ac_charge_kw=1.38, battery_charge_kw=1.38)
    a["policy"] = replace(a["policy"], ess_value_eur_kwh=0.25, ev_value_eur_kwh=(0.25 - premium) / 0.9)
    # A finite shared PV slice. Outside it importing is more expensive than either stock.
    t = a["start"]
    edges = (t, t + 35 * SEC, t + 635 * SEC, t + WEEK)
    values = {"purchase": (0.5, 0.5, 0.5), "pv_ac": (0.0, 1.68, 0.0)}
    a["series"] = tuple(
        replace(x, periods=tuple(Period(edges[i], edges[i + 1], q) for i, q in enumerate(values[x.kind])))
        if x.kind in values
        else x
        for x in a["series"]
    )
    s, (ess, ev) = compare(a, [[], [(0, 1, 6)]])
    assert ess.audit.ess - ev.audit.ess == pytest.approx(0.23)
    assert s.best == (ev if premium < 0.00009 else ess)
    generated = search(a)
    assert generated.best and generated.best.audit.charged == pytest.approx(s.best.audit.charged)
    assert generated.best.audit.ess == pytest.approx(s.best.audit.ess)


@pytest.mark.parametrize("lead,premium,start", [(0, 0.0085, 40), (20, 0.0085, 0), (20, 0.012, 40)])
def test_11_12_generated_choice(lead, premium, start):
    a = setup(lead=lead)
    a["caps"] = replace(a["caps"], maximum_current_a=6, phases=(1,))
    s = search(split(a, {"purchase": (0.2 + premium / 0.23, 0.2)}, 40))
    assert s.best and s.rival
    assert next(c.at for c in s.best.candidate.commands if c.amps) == a["start"] + start * MIN
    assert s.best.audit.charged == pytest.approx(0.207)
    assert s.disposition() == "verified" and s.rating(s.best).total <= s.rating(s.rival).total


def test_19_failed_probe_never_proves_breach(monkeypatch):
    from energymanager.v6 import activities

    def fail(*args):
        raise Miss("restricted")

    monkeypatch.setattr(activities, "probe", fail)
    _, _, report = diagnostic(scenario("store"))
    assert report["unresolved"] and report["status"] == "incomplete"
    assert all(not x["visible"] and "purposes" not in x for x in report["rows"])


def active_tariff(kind, premium):
    a = setup(amount=0.42435 if kind == "current" else 0.414, minutes=45)
    t = a["start"]
    a["caps"] = replace(
        a["caps"], maximum_current_a=7 if kind == "current" else 6, phases=(1, 3) if kind == "phase" else (1,)
    )
    a["observation"] = replace(a["observation"], ev_power_kw=1.38)
    a["readings"] = tuple(replace(x, value=1.38) if x.field == "ev_power_kw" else x for x in a["readings"])
    a["execution"]["charger"] = dict(force=2, phase=1, current_a=6)
    if kind == "pause":
        times = [t, t + 6 * MIN, t + 23 * MIN, t + WEEK]
        rates = [0.2, 0.2 + premium, 0.2]
    else:
        times = [t, t + (18 if kind == "current" else 12) * MIN, t + WEEK]
        rates = [0.2, 0.2 + premium]
    a["series"] = tuple(
        replace(
            x,
            periods=tuple(Period(left, right, price) for left, right, price in zip(times, times[1:], rates)),
        )
        if x.kind == "purchase"
        else x
        for x in a["series"]
    )
    return a


@pytest.mark.parametrize(
    "kind,metric", [("phase", "phases"), ("pause", "interruptions"), ("current", "amperes")]
)
def test_12_generated_active_session(kind, metric, monkeypatch):
    # Observe the real search without injecting orders or modifying scoring.
    records = []
    original = Search.record

    def observe(self, result):
        records.append(result)
        return original(self, result)

    monkeypatch.setattr(Search, "record", observe)
    for premium in (0.001, 0.55):
        records.clear()
        s = search(active_tariff(kind, premium))
        assert s.best and s.disposition() == "verified"
        peers = [
            r for r in records if abs(r.audit.charged - (0.42435 if kind == "current" else 0.414)) < 1e-9
        ]
        assert s.best in peers
        changed = [r for r in peers if getattr(r.audit.preferences, metric)]
        continuous = [r for r in peers if not getattr(r.audit.preferences, metric)]
        assert continuous and any(getattr(r.audit.preferences, metric) for r in records)
        if premium == 0.001:
            assert s.best in continuous
        else:
            assert s.best in changed
            assert s.best.audit.bill.score < min(r.audit.bill.score for r in continuous)
        print(kind, premium, s.best.audit.preferences, s.rating(s.best))
