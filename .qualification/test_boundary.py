"""Additional offline checks on the frozen candidate."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path.cwd() / "tests"))
from dataclasses import replace
import pytest
from test_v6_replay import START, MIN, inputs, idle, Request
from test_v6_economics import setup
from test_v6_service import search
from energymanager.domain import Goal
from energymanager.v6.assessment import assess
from energymanager.v6.linear import Miss


def test_06_18_tiny_shortfall():
    a = inputs(ev=10.0)
    a["goals"] = (Goal("tiny", "Tiny", START + 15 * MIN, 100 * (10.0 + 5e-7) / 60, "daily"),)
    req = Request.capture(**a)
    with pytest.raises(Miss, match="Incomplete service"):
        assess(req, idle(req))


@pytest.mark.parametrize("held", [True, False])
def test_07_12_18_required_three_phase(held):
    a = setup(amount=0.828, minutes=15)
    a["caps"] = replace(a["caps"], maximum_current_a=6, phases=(1, 3))
    if held:
        a["execution"]["charger"] = dict(force=2, phase=3, current_a=6)
        a["execution"]["initial_phase"] = 3
        a["observation"] = replace(a["observation"], ev_power_kw=4.14)
        a["readings"] = tuple(
            replace(x, value=4.14) if x.field == "ev_power_kw" else x for x in a["readings"]
        )
    s = search(a)
    assert s.best and s.disposition() == "verified", s.misses[:3]
    rows = s.best.candidate.dispatch
    assert max(r.ev_kw for r in rows) == pytest.approx(4.14)
    assert s.best.audit.goals[0].stock >= 10.828 - 1e-9
    if held:
        assert rows[0].ev_kw == pytest.approx(4.14)
        assert not any(r.ev_kw and r.ev_kw < 4.14 - 1e-9 for r in rows)
        assert sum(r.ev_kw > 0 and (i == 0 or rows[i - 1].ev_kw == 0) for i, r in enumerate(rows)) == 1


def test_06_13_16_late_required_precharge():
    from test_v6_service import split
    from test_v6_replay import Period, WEEK

    a = setup(amount=0.28, minutes=30)
    at = a["start"]
    a["connection"] = (Period(at, at + 15 * MIN, 0.0), Period(at + 15 * MIN, at + WEEK, 1.0))
    # Only the second quarter is connected. It cannot deliver the target under 1 kW without stored energy.
    # A late solar window still leaves a deficit at minimum current.
    a["caps"] = replace(
        a["caps"],
        maximum_current_a=6,
        phases=(1,),
        ac_charge_kw=1.0,
        ac_discharge_kw=2.0,
        battery_charge_kw=1.0,
        battery_discharge_kw=2.0,
        ess_min_kwh=1.0,
        grid_connection_kw=3.0,
    )
    a["policy"] = replace(a["policy"], billing_floor_kw=1.0, automatic_peak_kw=1.0)
    a["observation"] = replace(a["observation"], monthly_peak_kw=1.0)
    a["readings"] = tuple(replace(x, value=1.0) if x.field == "monthly_peak_kw" else x for x in a["readings"])
    split(a, {"pv_ac": (0.0, 0.4)}, 15)
    s = search(a)
    assert s.best and s.disposition() == "verified" and not s.certificate, s.misses[:3]
    assert all(v <= 0.25 + 1e-9 for _, v in s.best.audit.imports)
    rows = s.best.candidate.dispatch
    assert any(r.ac_in > 0.0 and r.end <= a["start"] + 15 * MIN for r in rows)
    assert any(r.ev_kw > 0 and r.ac_out > 0 for r in rows if r.start >= a["start"] + 15 * MIN)
    assert s.best.audit.goals[0].stock >= 10.28 - 1e-9


def test_06_12_18_two_day_service():
    from datetime import timedelta

    a = setup(amount=0.207, minutes=30)
    t = a["start"]
    first = a["goals"][0]
    a["goals"] = (
        first,
        Goal("away", "Away", t + 45 * MIN, kind="trip", distance_km=5.0, return_at=t + timedelta(days=1)),
        Goal("next", "Next", t + timedelta(days=1, minutes=30), 100 * 11.0 / 60),
    )
    s = search(a)
    assert s.best and s.disposition() == "verified", s.misses[:4]
    rows = s.best.candidate.dispatch
    assert all(g.status == "met" for g in s.best.audit.goals)
    assert any(r.ev_kw > 0 for r in rows if r.end <= first.deadline)
    assert any(r.ev_kw > 0 for r in rows if r.start >= t + timedelta(days=1))
    assert all(r.ev_kw == 0 for r in rows if t + 45 * MIN <= r.start < t + timedelta(days=1))
