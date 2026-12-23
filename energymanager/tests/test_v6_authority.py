"""Synthetic request and approval examples. No operating integration."""

from dataclasses import replace

import pytest
from test_v6_replay import MIN, SEC
from test_v6_service import manual, search, short

from energymanager.domain import Goal
from energymanager.v6.authority import (
    Decision,
    Grant,
    applicable,
    authorized,
    check,
    covering,
    existing_ledger,
    grant,
    headroom,
)
from energymanager.v6.linear import Miss
from energymanager.v6.planning import Planner, Search
from energymanager.v6.request import Appliance, Request
from energymanager.v6.service import Scope


def mixed(automatic=3.5, ev=True, job=True):
    a = short(6.0)
    at = a["start"]
    a["policy"] = replace(a["policy"], billing_floor_kw=2.5, automatic_peak_kw=automatic)
    a["observation"] = replace(a["observation"], monthly_peak_kw=2.5)
    a["readings"] = tuple(replace(r, value=2.5) if r.field == "monthly_peak_kw" else r for r in a["readings"])
    a["goals"] = (Goal("ev", "EV", at + 15 * MIN, 100 * (10 + 0.298425) / 60),) if ev else ()
    a["appliances"] = (
        (Appliance("flex", at, at + 15 * MIN, 900.0, ((0.0, 1620.0), (900.0, 0.0)), 0.0),) if job else ()
    )
    return a


def answer(req, c):
    return Decision(c.identity, req.revision, c.support, True, req.caps.grid_connection_kw, c.expires)


def test_10_14_15_16_17_18_collective_only():
    for isolated in (mixed(ev=False), mixed(job=False)):
        s = search(isolated)
        assert s.disposition() == "verified" and not s.need
    s = search(mixed())
    req, c = s.request, s.certificate
    assert s.disposition() == "automatic" and s.best == c.witness
    assert not c.need.review and set(c.support) == {"ev", "appliance/flex"}
    assert c.need.lower == pytest.approx(0.7463333333333)
    assert c.upper_kw == pytest.approx(c.need.lower)
    assert c.excess_kwh == pytest.approx(0.1865833333333)
    assert c.lower_kwh == pytest.approx(c.excess_kwh)
    assert c.caps[1:] == c.need.existing[1:]
    assert c.caps[0][1] == pytest.approx(0.8115833333333)
    assert authorized(req, c, s.best) == s.best.audit
    assert s.best.audit.charged == pytest.approx(0.298425)
    assert not s.best.audit.goals[0].shortfall or s.best.audit.goals[0].shortfall < 1e-9


async def test_10_16_18_worker_review_refusal_and_consent():
    req = Request.capture(**mixed(3.0))
    planner = Planner()
    out = await planner.plan(req, finalization_seconds=2.0)
    c = out.evidence["certificate"]
    assert c.need.review and out.evidence["peak_status"] == "review"
    assert out.status == "partial" and out.candidate != c.witness.candidate
    assert dict(out.evidence["audit"].imports)[req.start] <= 0.625 + 1e-9
    d = answer(req, c)
    no = await planner.plan(req, finalization_seconds=2.0, decision=replace(d, accepted=False))
    assert no.evidence["peak_status"] == "refused" and no.candidate == out.candidate
    yes = await planner.plan(req, finalization_seconds=2.0, decision=d)
    assert yes.status == "consented" and yes.candidate == c.witness.candidate
    assert all(x.evidence["deadline"] == req.deadline for x in (out, no, yes))


def test_16_18_scope_and_expiry():
    s = search(mixed(3.0))
    req, c = s.request, s.certificate
    d = answer(req, c)
    assert grant(req, c, d).caps == c.caps[:1]
    assert authorized(req, c, c.witness, d) == c.witness.audit
    for invalid in (
        None,
        replace(d, proposal="different"),
        replace(d, revision=2),
        replace(d, members=("ev",)),
        replace(d, accepted=False),
        replace(d, expiry=req.start),
        replace(d, limit_kw=7.0),
        replace(d, limit_kw=3.0),
        replace(d, expiry=req.start + 9 * MIN),
    ):
        with pytest.raises(Miss):
            authorized(req, c, c.witness, invalid)
    cmd, *rest = c.witness.candidate.commands
    changed = replace(c.witness.candidate, commands=(replace(cmd, at=cmd.at + SEC), *rest))
    for corrupt in (
        replace(c, dual=bytes(len(c.dual))),
        replace(c, caps=c.caps[1:]),
        replace(c, lower_kwh=0),
        replace(c, expires=req.end),
        replace(c, need=replace(c.need, existing_bounds=())),
        replace(c, witness=replace(c.witness, candidate=changed)),
        replace(c, witness=replace(c.witness, attained_bound=0.0)),
    ):
        with pytest.raises(Miss):
            check(req, corrupt)
    with pytest.raises(Miss):
        check(replace(req, revision=req.revision + 1), c)


def test_16_17_18_no_separation_on_flexible_start_or_search_miss(monkeypatch):
    from energymanager.v6 import planning

    a = mixed()
    a["appliances"] = (replace(a["appliances"][0], deadline=a["start"] + 30 * MIN),)
    req = Request.capture(**a)
    with pytest.raises(Miss, match="No separation"):
        covering(req, Scope.capture(req), req.deadline)
    with pytest.raises(Miss, match="Incomplete"):
        covering(req, Scope.capture(req), 0.0)

    def fail(*args, **kwargs):
        raise Miss("restricted miss")

    monkeypatch.setattr(planning, "evaluate", fail)
    s = search(mixed(job=False))
    assert not s.need and not s.certificate and not s.proof
    assert s.disposition() == "unresolved" and "restricted miss" in s.misses


def test_16_mid_quarter_measured_peak_and_nonadditive_overlap():
    req = Request.capture(**mixed())
    q = req.start
    at = q + 9 * MIN
    higher = Grant("joint", 1, ("ev", "a"), q + 15 * MIN, ((q, 0.9),), "pair")
    other = Grant("run", 1, ("b",), q + 12 * MIN, ((q, 0.8),), "single")
    grants = (higher, other)
    current = {"ev": "pair", "a": "pair", "b": "single"}
    assert applicable(at, 1, current, grants) == ((q, 0.9),)
    for remaining in (
        {"a": "pair", "b": "single"},
        dict(current, ev="progress"),
        dict(current, a="cancelled"),
    ):
        live = applicable(at, 1, remaining, grants)
        assert live == ((q, 0.8),)
        assert headroom(req, at, 0.70, 2.5, 0.0, live) == pytest.approx(0.10)
        assert headroom(req, at, 0.82, 2.5, 0.0, live) == 0.0
        assert not applicable(q + 12 * MIN, 1, remaining, grants)
    assert not applicable(at, 2, current, grants)
    assert headroom(req, at, 0.70, 2.5, 0.0, ()) == 0.0
    assert headroom(req, at, 0.70, 3.4, 0.0, ()) == pytest.approx(0.15)
    assert headroom(req, at, 0.70, 2.5, 0.04, ()) == pytest.approx(0.04)
    assert req.policy.automatic_peak_kw == 3.5


def test_05_09_15_16_manual_and_recovery():
    a = mixed()
    g = a["goals"][0]
    a["caps"] = replace(a["caps"], ac_charge_kw=2.0, battery_charge_kw=2.0, ess_min_kwh=1.4)
    a["reserve"].used_at = a["start"] - 240 * MIN
    a["context"].update(
        manual=dict(
            manual()["context"]["manual"],
            goal=g.id,
            revision=g.revision,
            deadline=g.deadline.isoformat(),
            target_kwh=g.target(a["caps"], a["policy"]),
            reference_kwh=10.0,
            delivered_kwh=0.0,
        ),
        counter=dict(available=True, segment="abc", source="energy", battery_kwh=0.0),
    )
    s = search(a)
    assert s.mode == "automatic", s.misses[:5]
    assert s.manual_trials == 1 and s.best.audit.priority.remaining < 1e-9
    assert s.best.audit.charged == pytest.approx(0.298425)
    assert s.certificate.excess_kwh == pytest.approx(0.1865833333333)
    assert len(s.best.audit.runs) == 1


def test_15_16_17_joint_ess_precharge():
    a = mixed(4.0, False, False)
    at = a["start"]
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
    a["appliances"] = (
        Appliance("late", at + 30 * MIN, at + 45 * MIN, 900.0, ((0.0, 5500.0), (900.0, 0.0)), 0.0),
    )
    s = search(a)
    assert s.mode == "automatic", s.misses[:5]
    c = s.certificate
    assert c.need.lower == pytest.approx(1.3)
    assert c.excess_kwh == pytest.approx(0.325)
    assert c.caps[2][1] == pytest.approx(0.95)
    assert sum(x for _, x in c.witness.audit.imports[:2]) >= 0.65 - 1e-9
    assert existing_ledger(s.request) == c.need.existing


async def test_16_18_worker_existing_permission_then_cancellation():
    from energymanager.v6.authority import Permit

    a = mixed(3.0)
    s = search(a)
    c = s.certificate
    permit = Permit(s.request, c, answer(s.request, c))
    a["context"]["permissions"] = [dict(id=c.identity, expiry=c.expires)]
    req = Request.capture(**a)
    plan = await Planner().plan(req, finalization_seconds=2.0, permits=(permit,))
    assert plan.status == "verified", plan.evidence.get("misses", [])[:4]
    assert plan.candidate and not plan.evidence["need"]
    assert plan.evidence["prior_proof"] == c.identity
    from energymanager.v6.authority import current_grants

    assert not current_grants(
        req, (permit, replace(permit, decision=replace(permit.decision, accepted=False)))
    )
    with pytest.raises(Miss, match="revalidation"):
        covering(req, Scope.capture(req), req.deadline)
    a["context"]["permissions"] = []
    changed = Request.capture(**a)
    replay = Search(changed, changed.deadline, lambda _: None, lambda _: None, permits=(permit,))
    replay.run()
    assert not replay.grants and replay.mode == "review"
    assert replay.disposition() == "partial"


def test_05_09_16_17_walkthrough_withdrawal():
    a = manual()
    a["context"]["permissions"] = [dict(id="cancel", expiry=a["start"] + 15 * MIN)]
    s = search(a)
    assert s.manual_trials == 1 and s.best.audit.charged == pytest.approx(4.0)
    assert s.best.audit.priority and not s.grants
    a["context"]["permissions"] = []
    a["context"]["counter"]["segment"] = "incompatible"
    t = search(a)
    assert t.disposition() == "independent" and not t.grants and not t.certificate
    assert t.best.audit.charged == 0 and t.best.audit.priority
    assert len(t.best.audit.runs) == 3 and t.best.audit.runs[0].running


def test_16_18_independent_dual_and_attained_timing():
    from energymanager.v6 import evaluation

    s = search(mixed())
    req, c = s.request, s.certificate
    bound = c.need.existing_bounds[0]
    with pytest.raises(Miss, match="necessity"):
        check(
            req,
            replace(c, need=replace(c.need, existing_bounds=(replace(bound, dual=bytes(len(bound.dual))),))),
        )
    with pytest.raises(Miss, match="collective"):
        check(req, replace(c, dual=bytes(len(c.dual))))
    # Losing a conditional proof does not consume another timing solve.
    from energymanager.v6.authority import ceilings
    from energymanager.v6.chronology import Order
    from energymanager.v6.joint import Joint

    tape = Order(c.witness.candidate.commands, c.witness.candidate.starts)
    m = Joint(req, scope=s.scope, order=tape, objective="excess", limits=ceilings(req, c.need, c.seed.audit))
    actual = evaluation.project

    def collision(model, sol, commands, evidence):
        rows = actual(model, sol, commands, evidence)
        evidence.append({"period": 139})
        return rows

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(evaluation, "project", collision)
        with pytest.raises(Miss, match="conditional"):
            evaluation.evaluate(m, req.deadline)
    assert authorized(req, c, s.best) == s.best.audit


def test_16_passive_prefix_and_month_reset():
    from test_v6_replay import START, inputs

    a = inputs(START, house=3.0, prefix=0.04, monthly_peak_kw=2.5)
    req = Request.capture(**a)
    assert existing_ledger(req)[0][1] == pytest.approx(0.04 + 3.0 * 870 / 3600)
    assert existing_ledger(req)[1][1] == pytest.approx(0.75)
    a = inputs(START + 6 * 24 * 60 * MIN, house=0.1, monthly_peak_kw=3.4)
    req = Request.capture(**a)
    ledger = existing_ledger(req)
    assert ledger[0][1] == pytest.approx(0.85)
    assert ledger[-1][1] == pytest.approx(req.policy.billing_floor_kw / 4)
    assert ledger[-1][1] < ledger[0][1]


def test_16_17_two_certificates_require_joint_extension():
    from energymanager.v6.authority import Permit, current_grants

    a = mixed(3.0, ev=False)
    (first,) = a["appliances"]
    jobs = tuple(
        replace(first, identity=name, points=((0.0, watts), (900.0, 0.0)))
        for name, watts in (("x", 2400.0), ("y", 2650.0))
    )
    permits = []
    for job in jobs:
        s = search(dict(a, appliances=(job,)))
        assert s.mode == "automatic"
        permits.append(Permit(s.request, s.certificate))
    a["appliances"] = jobs
    a["context"]["permissions"] = [
        dict(id=x.certificate.identity, expiry=x.certificate.expires) for x in permits
    ]
    req = Request.capture(**a)
    live = current_grants(req, tuple(permits))
    assert len(live) == 2
    assert existing_ledger(req, live)[0][1] == pytest.approx(2.95 / 4)
    s = Search(req, req.deadline, lambda _: None, lambda _: None, permits=tuple(permits))
    s.run()
    assert s.mode == "review" and s.best is None and s.need.review
    assert s.need.lower == pytest.approx(2.4)
    assert s.certificate.excess_kwh == pytest.approx(0.6)
    assert len(s.certificate.support) == 2
    refuse = replace(answer(req, s.certificate), accepted=False)
    other = Search(req, req.deadline, lambda _: None, lambda _: None, permits=tuple(permits), decision=refuse)
    other.run()
    assert other.mode == "refused" and other.grants == live and not other.best
    a["context"]["permissions"].pop()
    smaller = Request.capture(**a)
    left = current_grants(smaller, tuple(permits))
    assert len(left) == 1 and existing_ledger(smaller, left)[0][1] == pytest.approx(2.7 / 4)


def test_16_18_attained_waveform_recovers_and_recertifies(monkeypatch):
    from energymanager.v6 import chronology
    from energymanager.v6.authority import certify
    from energymanager.v6.chronology import Order, Window
    from energymanager.v6.replay import Command, _waveform

    a = mixed()
    start = a["start"]
    # A shortened opening in the native model changes the attained stop.
    # Align service with an exact physical 6 A tape at the quarter edge.
    req = Request.capture(**a)
    scope = Scope.capture(req)
    need = covering(req, scope, req.deadline)
    stop = start + 15 * MIN
    cmds = (Command("on", start, 1, 6), Command("off", stop - SEC, 0, 0))

    def optimistic(req, commands, events):
        first, second, *rest = _waveform(req, commands, events)
        return [(start, first[1] - SEC, 0.0), (second[0] - SEC, second[0], second[2]), second, *rest]

    original = chronology._waveform

    def once(req, commands, events):
        monkeypatch.setattr(chronology, "_waveform", original)
        return optimistic(req, commands, events)

    monkeypatch.setattr(chronology, "_waveform", once)
    order = Order(cmds, (("flex", start),), (Window("off", stop - 2 * SEC, stop),))
    c = certify(req, scope, need, order, req.deadline)
    assert c.seed.attained_bound is not None and c.seed.rejected
    assert c.witness.candidate.commands[-1].at == stop
    assert c.witness.attained_bound is None
    assert authorized(req, c, c.witness) == c.witness.audit


def test_05_09_16_17_18_real_grant_counter_and_meter_change(monkeypatch):
    from energymanager.v6.authority import Permit

    a = manual()
    a["goals"] = (replace(a["goals"][0], deadline=a["start"] + 150 * MIN), *a["goals"][1:])
    a["context"]["manual"]["deadline"] = a["goals"][0].deadline.isoformat()
    a["caps"] = replace(a["caps"], maximum_current_a=12, phases=(1,), ac_discharge_kw=0.0)
    at = a["start"]
    a["observation"] = replace(a["observation"], monthly_peak_kw=3.5)
    a["readings"] = tuple(replace(r, value=3.5) if r.field == "monthly_peak_kw" else r for r in a["readings"])
    a["policy"] = replace(a["policy"], billing_floor_kw=3.5, automatic_peak_kw=3.6)
    running, fixed, move = a["appliances"]
    a["appliances"] = (
        replace(running, points=((0.0, 3300.0), (960.0, 0.0)), mean_seconds=960.0, deadline=at + 15 * MIN),
        replace(fixed, points=((0.0, 2200.0), (300.0, 0.0)), ready=at + 15 * MIN, deadline=at + 20 * MIN),
        replace(move, ready=at + 15 * MIN, deadline=at + 25 * MIN),
    )
    s = search(a)
    assert s.mode == "review" and s.manual_trials == 1 and not s.best
    c = s.certificate
    permit = Permit(s.request, c, answer(s.request, c))
    a["context"]["permissions"] = [dict(id=c.identity, expiry=c.expires)]
    req = Request.capture(**a)
    from energymanager.v6 import planning

    kept = []
    t = Search(req, req.deadline, kept.append, lambda _: None, permits=(permit,))

    def fail(model, deadline, **kwargs):
        raise Miss("miss after retained proof")

    with monkeypatch.context() as patch:
        patch.setattr(planning, "evaluate", fail)
        t.run()
    assert "miss after retained proof" in t.misses and kept == [t.best] and t.retained == permit
    assert t.disposition() == "verified" and len(t.grants) == 1 and t.manual_trials == 1
    assert t.best.audit.charged == pytest.approx(4.0) and t.best.audit.priority
    assert t.best.audit.runs[0].running and len(t.best.audit.runs) == 3
    assert t.best.audit.imports[0][1] > 0.875
    a["context"]["permissions"] = []
    a["context"]["counter"]["segment"] = "incompatible"
    a["observation"] = replace(a["observation"], monthly_peak_kw=4.0)
    a["readings"] = tuple(replace(r, value=4.0) if r.field == "monthly_peak_kw" else r for r in a["readings"])
    req = Request.capture(**a)
    z = Search(req, req.deadline, lambda _: None, lambda _: None, permits=(permit,))
    z.run()
    assert z.disposition() == "independent" and not z.grants and z.manual_trials == 0
    assert z.best.audit.charged == 0 and z.best.audit.priority
    assert len(z.best.audit.runs) == 3 and z.best.audit.runs[0].running
    assert existing_ledger(req)[0][1] == 1.0 and req.policy.automatic_peak_kw == 3.6
    with pytest.raises(Miss):
        check(req, c)


async def test_08_16_18_review_only_contract(monkeypatch):
    from energymanager.v6 import planning

    s = search(mixed(3.0))
    req, c = s.request, s.certificate
    parent = Planner()
    clock = [req.started]
    reply = dict(
        key=req.digest,
        deadline=req.deadline,
        candidate=None,
        need=c.need,
        certificate=c,
        status="review",
        peak_status="review",
    )

    async def immediate(data, progress, deadline):
        return reply.copy()

    monkeypatch.setattr(parent.worker, "run", immediate)
    monkeypatch.setattr(planning, "monotonic", lambda: clock[0])
    for mode, decision in [("review", None), ("refused", replace(answer(req, c), accepted=False))]:
        reply.update(peak_status=mode, status=mode, decision=decision)

        async def receive():
            return await parent.plan(req, finalization_seconds=2.0, decision=decision)

        assert (await receive()).status == mode
        for changes in (
            dict(certificate=None),
            dict(need=None),
            dict(peak_status=""),
            dict(certificate=replace(c, need=replace(c.need, request="wrong"))),
            dict(candidate=b"x", status="partial", certificate=None),
        ):
            with monkeypatch.context() as patch:
                for key, value in changes.items():
                    patch.setitem(reply, key, value)
                with pytest.raises(ValueError, match="review"):
                    await receive()
    reply["decision"] = None
    with pytest.raises(ValueError, match="refusal"):
        await parent.plan(req, finalization_seconds=2.0)
    reply.update(status="review", peak_status="review")
    actual = planning.authorized

    def late(*args):
        result = actual(*args)
        clock[0] = req.deadline - 1
        return result

    monkeypatch.setattr(planning, "authorized", late)
    out = await parent.plan(req, finalization_seconds=2.0)
    assert out.status == "return_allowance_missed" and out.candidate is None
    assert (
        out.evidence["certificate"] == c and out.evidence["finish"] < out.evidence["inspected"] < req.deadline
    )
