"""Synthetic comparisons on the V6 replay clock. No live endpoints."""

from dataclasses import replace
import pytest

from energymanager.domain import Goal
from energymanager.v6.authority import Permit, authorized, certify, covering
from energymanager.v6.linear import Miss
from energymanager.v6.planning import Search
from energymanager.v6.recovery import earlier
from energymanager.v6.request import Appliance, Request
from energymanager.v6.scheduling import endpoint
from test_v6_authority import mixed, answer
from test_v6_replay import MIN, SEC
from test_v6_service import short, trade


def search(req, **kw):
    return Search(req, req.deadline - 1, lambda _: None, lambda _: None, **kw)


def order(req, times, energy, job):
    starts = (("flex", req.start + job * SEC),)
    edits = {req.start: (0, 0)}
    edits.update({req.start + t * SEC: (1, 6) if i % 2 == 0 else (0, 0) for i, t in enumerate(times)})
    result = endpoint(req, edits, starts, req.goals[0].deadline, energy)
    assert result
    return result


@pytest.mark.parametrize("deadline,fixed,interruptions", [(60, True, 0), (45, True, 1), (45, False, 0)])
def test_appliance_boundaries(deadline, fixed, interruptions):
    args = short()
    at = args["start"]
    args["goals"] = (Goal("g", "Goal", at + deadline * MIN, 100 * 10.414 / 60),)
    args["appliances"] = (
        Appliance(
            "flex", at + 15 * MIN, at + (30 if fixed else 60) * MIN, 900.0, ((0.0, 1600.0), (900.0, 0.0)), 0.0
        ),
    )
    args["caps"] = replace(args["caps"], maximum_current_a=6, phases=(1,))
    req = Request.capture(**args)
    s = search(req)
    s.trial(order(req, [0, 635, 1800], 0.414, 900), "split")
    before = s.best.audit
    assert before.preferences.interruptions == 1
    s.smooth()
    after = s.best.audit
    assert after.preferences.interruptions == interruptions
    assert after.charged == pytest.approx(before.charged, abs=1e-8)
    assert after.bill.cash == pytest.approx(before.bill.cash, abs=1e-8)
    assert s.continuity_trials <= 3
    assert after.runs[0].start == at + (15 if fixed else 45) * MIN


def test_recovery_prefix_before_finish():
    req = Request.capture(**trade(True))
    s = search(req)

    def trial(times):
        other = search(req)
        other.trial(order(req, times, 0.25, 900), "recovery")
        s.record(other.best)
        return other.best.audit.priority

    split = trial([900, 1290, 1350])
    incumbent = s.best
    immediate = trial([900])
    assert s.best is incumbent
    a, b, c, d = [trial([900 + n]) for n in (15, 18, 19, 53)]
    assert earlier(immediate, split, req.start) < 0
    assert earlier(a, split, req.start) > 0 and a.crossing > split.crossing
    assert earlier(b, c, req.start) > 0 and b.crossing > c.crossing
    assert earlier(d, a, req.start) > 0 and earlier(d, b, req.start) > 0
    assert d.crossing == req.start + 988 * SEC
    assert b.prefixes[2][0] == req.start + 953 * SEC
    assert b.prefixes[2][1] == pytest.approx(0.49990, abs=1e-5)
    assert all(p.pv == 0 and p.remaining < 1e-8 for p in (split, immediate, a, b, c, d))
    probe = search(req)
    probe.record(incumbent)
    probe.smooth()
    assert probe.continuity_trials and earlier(probe.best.audit.priority, split, req.start) >= 0


@pytest.mark.parametrize("automatic", [3.0, 3.5])
def test_shared_end_and_fresh_proof(automatic):
    args = mixed(automatic)
    args["goals"] = (replace(args["goals"][0], target_soc_percent=100 * 10.2484 / 60),)
    req = Request.capture(**args)
    s = search(req)
    need = covering(req, s.scope, s.cutoff, s.grants)
    split = order(req, [0, 395, 505], 0.2484, 0)
    old = certify(req, s.scope, need, split, s.cutoff)
    decision = answer(req, old) if need.review else None
    s.need = need
    s.decision = decision
    s.elevate(split)
    assert s.best and s.best.audit.preferences.interruptions == 0, (s.misses, s.continuity_notes)
    assert s.certificate.identity == old.identity
    assert s.continuity_trials == 2
    assert s.best.candidate.commands[1].at == req.start + 145 * SEC
    with pytest.raises(Miss, match="Changed physical proof domain"):
        authorized(req, old, s.best, decision)
    early = certify(req, s.scope, need, order(req, [0], 0.2484, 0), s.cutoff)
    with pytest.raises(Miss):
        authorized(req, early, early.witness, answer(req, early) if need.review else None)
    args["context"]["permissions"] = [dict(id=old.identity, expiry=old.expires)]
    current = Request.capture(**args)
    granted = search(current, permits=(Permit(req, old, decision),))
    granted.trial(split, "split")
    granted.smooth()
    assert granted.best.audit.preferences.interruptions == 0
    assert granted.best.candidate.commands[1].at == req.start + 145 * SEC


def test_active_horizon_tail_and_trip_split():
    from energymanager.v6.proposals import compress

    args = short(10.0)
    at = args["start"]
    args["goals"] = (
        Goal("away", "Trip", at + 60 * MIN, kind="trip", distance_km=1.0, return_at=at + 90 * MIN),
    )
    req = Request.capture(**args)
    commands = {
        at: (1, 6),
        at + 300 * SEC: (0, 0),
        at + 600 * SEC: (1, 6),
        at + 900 * SEC: (0, 0),
        req.end - 900 * SEC: (1, 6),
        req.end - 600 * SEC: (0, 0),
        req.end - 300 * SEC: (1, 6),
    }
    s = search(req)
    s.trial(compress(commands, (), {}), "tail")
    before = s.best.audit
    assert before.preferences.interruptions == 2
    s.smooth()
    after = s.best.audit
    assert after.preferences.interruptions == 0
    assert after.goals[0].stock == pytest.approx(before.goals[0].stock, abs=1e-8)
    assert after.charged == pytest.approx(before.charged, abs=1e-8)
    assert len([c for c in s.best.candidate.commands if c.amps]) == 2


@pytest.mark.parametrize("required", [0, 0.18, 0.3657])
def test_optional_mixed_and_required_daily_energy(required):
    from energymanager.v6.proposals import compress

    args = short(10.0)
    at = args["start"]
    args["observation"] = replace(args["observation"], ev_kwh=12.0)
    args["readings"] = tuple(replace(x, value=12.0) if x.field == "ev_kwh" else x for x in args["readings"])
    args["goals"] = (Goal("daily", "Daily", at + 60 * MIN, 100 * (12 + required) / 60, "daily"),)
    req = Request.capture(**args)
    edits = {at + i * MIN: (1, 6) if i % 10 == 0 else (0, 0) for i in range(0, 40, 5)}
    s = search(req)
    s.trial(compress(edits, (), {}), "daily")
    assert s.best.audit.preferences.interruptions == 3
    amount = s.best.audit.charged
    s.smooth()
    assert s.best.audit.preferences.interruptions == 0
    assert s.best.audit.charged == pytest.approx(amount, abs=1e-8)
    assert s.best.audit.goals[0].status == "met"
    assert 0 < s.continuity_trials <= 3


def test_rejected_comparisons_and_cutoff_keep_verified(monkeypatch):
    from energymanager.v6 import planning
    from energymanager.v6.proposals import compress

    args = short(10.0)
    args["goals"] = ()
    req = Request.capture(**args)
    edits = {req.start + i * MIN: (1, 6) if i % 10 == 0 else (0, 0) for i in range(0, 40, 5)}
    s = search(req)
    s.trial(compress(edits, (), {}), "split")
    before = s.best
    assert before.audit.preferences.interruptions == 3
    calls = []

    def reject(model, deadline, **kw):
        calls.append(deadline)
        raise Miss("interrupted comparison")

    monkeypatch.setattr(planning, "evaluate", reject)
    s.smooth()
    assert s.best is before and 0 < len(calls) == s.continuity_trials <= 3
    assert set(calls) == {s.cutoff} and s.misses == ["interrupted comparison"] * len(calls)
    s.cutoff = req.started
    s.smooth()
    assert s.best is before and len(calls) == s.continuity_trials


def test_running_and_queued_profiles_preserve_tail():
    args = short()
    at = args["start"]
    args["goals"] = (Goal("g", "Required", at + 75 * MIN, 100 * 10.414 / 60),)
    args["caps"] = replace(args["caps"], maximum_current_a=6, phases=(1,))
    args["appliances"] = (
        Appliance(
            "running",
            at - 10 * MIN,
            at + 10 * MIN,
            900.0,
            ((0.0, 1600.0), (900.0, 1500.0), (1200.0, 0.0)),
            0.0,
            actual_start=at - 5 * MIN,
        ),
        Appliance(
            "queued", at + 30 * MIN, at + 45 * MIN, 600.0, ((0.0, 1600.0), (600.0, 1500.0), (900.0, 0.0)), 0.0
        ),
    )
    req = Request.capture(**args)
    starts = (("running", at - 5 * MIN), ("queued", at + 30 * MIN))
    edits = {at: (0, 0), at + 15 * MIN: (1, 6), at + 15 * MIN + 635 * SEC: (0, 0), at + 45 * MIN: (1, 6)}
    s = search(req)
    s.trial(endpoint(req, edits, starts, req.end, 0.414), "split")
    before = s.best
    assert before.audit.preferences.interruptions == 1
    s.smooth()
    assert s.best.audit.preferences.interruptions == 0
    assert s.best.candidate.starts == starts
    assert s.best.audit.runs == before.audit.runs
    assert s.best.audit.runs[0].tail == at + 15 * MIN


def test_partial_with_blocked_recovery_keeps_each_checkpoint():
    from energymanager.v6.proposals import compress
    from energymanager.v6.service import Scope, supply_proof

    args = short()
    at = args["start"]
    args["caps"] = replace(args["caps"], ess_min_kwh=1.4, maximum_current_a=6, phases=(1,))
    args["reserve"].used_at = at - 230 * MIN
    req = Request.capture(**args)
    s = search(req)
    s.proof = supply_proof(req)
    s.scope = Scope.capture(req, True)
    edits = {at + i * MIN: (1, 6) if i % 10 == 0 else (0, 0) for i in range(0, 20, 5)}
    s.trial(compress(edits, (), {}), "partial")
    before = s.best.audit
    assert s.disposition() == "partial" and before.preferences.interruptions == 1
    s.smooth()
    after = s.best.audit
    assert after.preferences.interruptions == 0 and s.disposition() == "partial"
    assert after.priority.remaining == before.priority.remaining > 0
    assert after.priority.pv == before.priority.pv == 0
    assert all(x.shortfall <= y.shortfall + 1e-9 for x, y in zip(after.goals, before.goals, strict=True))


def test_review_only_does_not_replace_lower_service():
    args = mixed(3.0)
    args["goals"] = (replace(args["goals"][0], target_soc_percent=100 * 10.2484 / 60),)
    req = Request.capture(**args)
    split = order(req, [0, 395, 505], 0.2484, 0)
    s = search(req, prior=split)
    s.run()
    assert s.disposition() == "partial" and s.mode == "review"
    assert s.certificate.witness.audit.preferences.interruptions == 0
    assert s.best.candidate != s.certificate.witness.candidate
    assert max(x for _, x in s.best.audit.imports) <= 0.625 + 1e-9
    refusal = replace(answer(req, s.certificate), accepted=False)
    declined = search(req, prior=split, decision=refusal)
    declined.run()
    assert declined.mode == "refused" and declined.disposition() == "partial"
    assert declined.best.candidate == s.best.candidate
