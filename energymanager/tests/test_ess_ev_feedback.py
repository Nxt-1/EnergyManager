"""Synthetic 8 A session and pulsed household demand. No hardware connections."""
from dataclasses import replace
from datetime import timedelta
from unittest.mock import AsyncMock, Mock

import pytest

from energymanager.control import GuardedActuator, ess_target_w
from energymanager.live_peak import DirectPeak
from test_ess_surplus import scenario


def fixture():
    ctl, o, plan = scenario(ess=2.4, ev=1.84)
    o = replace(o, house_kw=2.246, pv_ac_kw=0., pv_dc_kw=0., ess_power_kw=.39, monthly_peak_kw=4.429)
    meter = DirectPeak(1.856, 0., 4.429, .39, 6., 0., False, prefix_at=o.at,
                       unassisted_import_kw=4.106, ev_at_meter_kw=0.)
    return ctl, o, plan, meter


@pytest.mark.parametrize("state,expected", [
    (dict(force=1), 0),
    (dict(force=1, pending={"force": dict(value=2)}), 8),
    (dict(force=2, allowed=True), 8),
    (dict(force=2, pending={"force": dict(value=1)}), 0),
])
def test_only_issued_session_keeps_meter_headroom(state, expected):
    ctl, o, plan, meter = fixture()
    if "pending" in state:
        state["pending"]["force"]["requested_at"] = o.at
    cmd = ctl.tick(o, o.at, plan, 1, direct=meter, require_direct=True, charger=state)
    assert cmd.current_a == expected
    assert cmd.required_stop == (not expected)
    # Tighter independent baseline at the force write fails even the short exposure check.
    tight = replace(meter, unassisted_import_kw=4.4)
    assert not ctl.covered(o, o.at, plan, 0, 1.84, [], tight)
    assert ctl.covered(o, o.at, plan, 0, 1.84, [], tight, dict(force=2))
    assert meter.unassisted_import_kw == 4.106
    assert meter.ev_support(o) == 0.
    high = replace(meter, import_kw=4.2, unassisted_import_kw=6.45)
    assert ctl.tick(o, o.at, plan, 1, direct=high, charger=state).required_stop


def test_issued_ev_keeps_actual_supply_loss_and_outstanding_ev_draw():
    _, o, _, meter = fixture()
    issued = dict(force=2)
    m = replace(meter, measured_ess_kw=.09, ev_at_meter_kw=.5)
    assert m.non_ev_import(replace(o, ev_power_kw=1.84), issued) == pytest.approx(1.856 + .30 - .5)
    assert m.non_ev_import(o, issued) == pytest.approx(1.856 + .30)
    assert replace(m, prefix_at=None).non_ev_import(o, issued) >= 4.106


async def test_filter_holds_last_successful_write_then_uses_latest_demand():
    ctl, o, plan, meter = fixture()
    client = AsyncMock()
    client.ess_setting_w = Mock(return_value=0.)

    async def report_setting(domain, service, body):
        client.ess_setting_w.return_value = body["value"]

    client.service.side_effect = report_setting
    epoch = 1
    actuator = GuardedActuator(client, {"ess_setpoint": "number.synthetic"}, ctl.c,
                               enabled=True, connection_epoch=lambda: epoch, clock=lambda: o.at)
    async def tick(seconds, house):
        at = o.at + timedelta(seconds=seconds)
        m = replace(meter, import_kw=max(0., house - .39), prefix_at=at)
        cmd = ctl.tick(replace(o, at=at, house_kw=house), at, plan, 1, direct=m,
                       charger=dict(force=2), ess_setpoint_kw=actuator.ess_setpoint_kw())
        await actuator.apply_ess(cmd, 1)
        return cmd.ess_kw

    await tick(0, .39)
    await tick(1, 2.2)
    await tick(2, 2.2)
    await tick(3, .39)
    assert ctl.discharge_increase_due is None
    await tick(4, 2.2)
    await tick(6.999, 2.1)
    assert client.service.await_count == 1
    await tick(7, 2.01)
    await tick(8, 2.3)
    await tick(9, .4)
    assert [call.args[2]["value"] for call in client.service.await_args_list] == [-390, -2010, -400]
    epoch += 1
    assert actuator.ess_setpoint_kw() is None
    assert ess_target_w(2.0399) == 2030
    assert ess_target_w(-1.019) == -1010


def test_no_wait_on_loss_or_pressure_and_no_credit_for_pending_support():
    ctl, o, plan, meter = fixture()
    def tick(sec, m):
        at = o.at + timedelta(seconds=sec)
        return ctl.tick(replace(o, at=at), at, plan, 1, direct=m, require_direct=True,
                        charger=dict(force=2), ess_setpoint_kw=.39)
    assert tick(0, meter).ess_kw == .39
    assert ctl.discharge_increase_due
    missing = tick(1, None)
    assert missing.required_stop and missing.ess_kw == 0. and ctl.discharge_increase_due is None
    assert tick(2, meter).ess_kw == .39
    assert tick(3, meter).ess_kw == .39
    urgent = tick(4, replace(meter, import_kw=6., unassisted_import_kw=8.25))
    assert urgent.required_stop and urgent.ess_kw > .39 and ctl.discharge_increase_due is None
