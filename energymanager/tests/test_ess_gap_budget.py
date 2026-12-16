"""Synthetic ESS measurements. No device or installation access."""

from dataclasses import replace
from datetime import timedelta
import json

import pytest

from energymanager.control import FastControl
from energymanager.domain import Capabilities, encode
from energymanager.ess_delivery import EssDelivery, windows
from energymanager.v6.delivery import PowerSpan, directional_kwh
from test_first_slice import tiny
from test_publication_closed_loop import result_for, scheduled_flows

START = tiny().observation.at
SECOND = timedelta(seconds=1)
CAPS = Capabilities(ac_charge_kw=1.5, ac_discharge_kw=2.5)


def plan(name, start, adopted, power, export=False):
    row = dict(start=START + start * SECOND, end=START + 360 * SECOND)
    flows = dict(ess_kw=[power], export_kw=[power if export else 0.0])
    return dict(id=name, adopted_at=START + adopted * SECOND, windows=windows([row], flows))


def test_short_gap_blocks_live_control_only_until_fresh_then_charges_the_budget():
    snapshot = tiny(hours=.25, house=2.4, ess=10)
    control = FastControl(CAPS, snapshot.policy)
    flows = scheduled_flows(snapshot, [0.] * len(snapshot.intervals))
    flows["ess_kw"] = [.8] * len(snapshot.intervals)
    accepted = result_for(snapshot, flows)
    start = snapshot.observation
    assert control.tick(start, START, accepted, 1).ess_kw == pytest.approx(2.4)
    gap_start = START + SECOND
    missing = replace(start, at=gap_start, quality="stale")
    assert control.tick(missing, gap_start, accepted, 1).ess_kw == 0
    restored = gap_start + timedelta(seconds=1.824734)
    fresh = replace(start, at=restored, ess_power_kw=2.4)
    assert control.tick(fresh, restored, accepted, 1).ess_kw == pytest.approx(2.4)
    left = .8 * .25 - 2.5 * 1.824734 / 3600
    assert control.peak_evidence["ess_allowance_kwh"] == pytest.approx(left)
    assert directional_kwh(tuple(control.ess_delivery.samples), START, restored, 1) is None
    now = restored + SECOND
    control.tick(replace(fresh, at=now), now, accepted, 1)
    assert control.peak_evidence["ess_allowance_kwh"] == pytest.approx(left - 2.4 / 3600)


@pytest.mark.parametrize("rate, key, bound", [(1., "ess", 2.5), (-1., "ess", 1.5), (1., "export", 2.5)])
def test_directional_gap_across_adoption_and_replacement(rate, key, bound):
    first = plan("first", 0, 10, rate, key == "export")
    meter = EssDelivery(CAPS)
    meter.observe(START, rate, 30)
    meter.observe(START + 8 * SECOND, None, 30)
    meter.observe(START + 12 * SECOND, -rate, 30)
    meter.observe(START + 14 * SECOND, rate, 30)
    now = START + 15 * SECOND
    meter.observe(now, rate, 30)
    # Full budget covers all four missing seconds. Future budget covers only two.
    expected = min(360 - 9 - 4 * bound, 350 - 1 - 2 * bound) / 3600
    assert meter.remaining(first, now, key) == pytest.approx(expected)
    replacement = plan("next", 11, 15, rate, key == "export")
    assert meter.remaining(replacement, now, key) == pytest.approx(expected)
    assert meter.limit.pending_limits == ((START + 11 * SECOND, 349 / 3600),)
    assert meter.samples[1].kw is None
    meter.observe(now + SECOND, rate, 30)
    assert meter.remaining(replacement, now + SECOND, key) == pytest.approx(expected - 1 / 3600)


def test_persisted_budget_counts_restart_and_never_renews_a_tighter_future_slice():
    meter = EssDelivery(CAPS)
    first = plan("first", 0, 60, .5)
    adopted = START + 60 * SECOND
    meter.observe(START, 0., 120)
    meter.observe(adopted, 2., 120)
    assert meter.remaining(first, adopted) == pytest.approx(150 / 3600)
    meter.observe(adopted + 10 * SECOND, 0., 30)
    resumed = EssDelivery(replace(CAPS, ac_discharge_kw=2.))
    resumed.restore(json.loads(encode(meter.state())))
    at = adopted + 14 * SECOND
    resumed.observe(at, 1., 30)
    # Four unobserved seconds at the previous higher AC maximum, plus 20 kW seconds measured.
    expected = (150 - 20 - 4 * 2.5) / 3600
    assert resumed.remaining(first, at) == pytest.approx(expected)
    replacement = plan("cut", 74, 74, 1.)
    assert resumed.remaining(replacement, at) == pytest.approx(expected)
    assert resumed.samples[-1].kw is None
    resumed.observe(at + 10 * SECOND, 0., 30)
    assert resumed.remaining(replacement, at + 10 * SECOND) == pytest.approx(expected - 10 / 3600)
    assert resumed.remaining(replacement, START + 360 * SECOND) == 0


def test_long_gap_can_exhaust_allowance_without_creating_delivery_credit():
    meter = EssDelivery(CAPS)
    first = plan("first", 0, 0, .2)
    meter.observe(START, 0., 30)
    now = START + 31 * SECOND
    meter.observe(now, 0., 30)
    assert meter.remaining(first, now) == 0
    assert directional_kwh(tuple(meter.samples), START, now, 1) is None
    assert meter.remaining(plan("replacement", 31, 31, 1.), now) == 0


def test_accounting_rejects_missing_prefix_overlap_and_unknown_limit():
    now = START + 10 * SECOND
    gap = PowerSpan(START, now, None, "synthetic")
    partial = replace(gap, start=START + SECOND)
    for samples in ((), (partial,), (gap, partial)):
        assert directional_kwh(samples, START, now, 1, gap_limit_kw=2.5) is None
    for limit in (None, 0., -1., float("nan"), float("inf")):
        assert directional_kwh((gap,), START, now, 1, gap_limit_kw=limit) is None


def test_legacy_pending_limits_survive_upgrade_then_collapse_on_replacement():
    # 6.0.1 retained the old future slice unresolved across the missing interval.
    first = plan("first", 0, 60, .5)
    legacy = EssDelivery()
    legacy.observe(START, 0., 120)
    legacy.observe(START + 60 * SECOND, None, 120)
    legacy.remaining(first, START + 60 * SECOND)
    now = START + 62 * SECOND
    legacy.observe(now, 1., 30)
    second = plan("second", 61, 62, 1.)
    assert legacy.remaining(second, now) == 0
    state = json.loads(encode(legacy.state()))
    del state["charge_kw"], state["discharge_kw"]
    meter = EssDelivery(CAPS)
    meter.restore(state)
    assert meter.remaining(second, now) == pytest.approx((150 - 5) / 3600)
    meter.observe(now, 1., 30)
    meter.observe(now + SECOND, 1., 30)
    third = plan("third", 62, 63, 1.)
    assert meter.remaining(third, now + SECOND) == pytest.approx((150 - 5 - 1) / 3600)
    assert len(meter.limit.pending_limits) == 1
    assert meter.remaining(third, START + 360 * SECOND) == 0


def test_repeated_outages_and_charge_reversal_do_not_refund_discharge():
    meter = EssDelivery(CAPS)
    first = plan("first", 0, 0, 1.)
    for seconds, power in [(0, None), (2, -1.5), (4, None), (7, 2.), (10, 0.)]:
        meter.observe(START + seconds * SECOND, power, 30)
    assert meter.remaining(first, START + 10 * SECOND) == pytest.approx((360 - 5 * 2.5 - 3 * 2.) / 3600)
