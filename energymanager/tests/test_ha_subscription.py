"""Synthetic local HA transport, device readbacks and command timing."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from statistics import median
from time import monotonic

from aiohttp import web
from aiohttp.test_utils import TestServer
import pytest

from energymanager.adapters import HomeAssistantAdapter
from energymanager.notifications import NotificationTarget
from energymanager.control import Command, FastControl, GuardedActuator
from energymanager.domain import Interval, Policy, Snapshot, instant
from energymanager.measurements import MeasurementOptions
from energymanager.service import Application
from pg_fixture import open_store
from test_first_slice import tiny
from energymanager.domain import json_data


async def eventual(predicate, seconds=4):
    async with asyncio.timeout(seconds):
        while not (result := predicate()):
            await asyncio.sleep(.005)
    return result


@pytest.fixture
async def installation(tmp_path, unused_tcp_port):
    origin = datetime(2026, 11, 26, 12, 6, tzinfo=UTC)
    started = monotonic()

    def now():
        return origin + timedelta(seconds=monotonic() - started)

    measurements = {
        "grid_import_kw": (0, "kW"), "grid_export_kw": (0, "kW"), "quarter_import_kwh": (0, "kWh"),
        "monthly_peak_kw": (2.5, "kW"), "ess_kw": (0, "kW"), "ess_soc": (70, "%"),
        "pv_ac_kw": (0, "kW"), "pv_dc_kw": (0, "kW"), "ev_kw": (0, "kW"),
        "ev_soc": (70, "%"), "ev_phases": (1, None), "connected": ("off", None),
        "grid_import_kwh": (400, "kWh"), "grid_export_kwh": (200, "kWh"),
    }
    entities = {key: f"sensor.{key}" for key in measurements}
    rows = {entities[key]: {"s": str(value), "lc": (origin - timedelta(hours=2)).timestamp(),
                            "a": {"unit_of_measurement": unit} if unit else {}}
            for key, (value, unit) in measurements.items()}
    rows["sensor.washer"] = {"s": "0", "a": {"unit_of_measurement": "W"}}
    sockets = []
    events = {key: asyncio.Event() for key in (
        "forecast", "solver", "history", "ev", "release", "ev_error", "ess_error",
        "phone_error",
    )}
    calls = []
    ignore_ping = asyncio.Event()

    async def websocket(request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await ws.send_json({"type": "auth_required"})
        assert (await ws.receive_json())["access_token"] == "synthetic-token"
        await ws.send_json({"type": "auth_ok"})
        subscribe = await ws.receive_json()
        assert subscribe["type"] == "subscribe_entities"
        assert set(entities.values()) <= set(subscribe["entity_ids"])
        assert "sensor.washer" in subscribe["entity_ids"]
        await ws.send_json({"type": "result", "success": True, "id": subscribe["id"]})
        await ws.send_json({"type": "event", "id": 1, "event": {"a": rows}})
        sockets.append(ws)
        async for message in ws:
            data = message.json()
            if data["type"] == "ping" and not ignore_ping.is_set():
                await ws.send_json({"type": "pong", "id": data["id"]})
        return ws

    async def service(request):
        body = await request.json()
        calls.append((now(), body))
        if request.match_info["domain"] == "notify":
            return web.Response(status=503 if events["phone_error"].is_set() else 200)
        if body["entity_id"] == "select.force":
            events["ev"].set()
            await events["release"].wait()
            return web.Response(status=503 if events["ev_error"].is_set() else 200)
        if events["ess_error"].is_set() and body["entity_id"] == "number.ess":
            return web.Response(status=503)
        return web.Response()

    async def history(request):
        events["history"].set()
        await events["release"].wait()
        return web.json_response([])

    class Forecast:
        async def read(self, observation, at):
            events["forecast"].set()
            await asyncio.Event().wait()

        async def close(self):
            pass

    async def solver():
        events["solver"].set()
        await asyncio.Event().wait()

    http = web.Application()
    http.router.add_get("/api/websocket", websocket)
    http.router.add_get("/api/history/period/{start}", history)
    http.router.add_post("/api/services/{domain}/{service}", service)
    async with TestServer(http, host="127.0.0.1", port=unused_tcp_port):
        ha = HomeAssistantAdapter(f"http://127.0.0.1:{unused_tcp_port}/api", entities, "synthetic-token",
                                  measurement_options=MeasurementOptions(house_source="separate_grid"),
                                  measurement_max_age_seconds=.5)
        store = open_store(tmp_path / "synthetic")
        app = Application(store, demo=False, ha=ha, forecast=Forecast(),
                          policy=replace(Policy(), control_period_seconds=3))
        app.now = ha.subscription.clock = now
        app.appliance_profiles.settings["machines"]["washing_machine"]["entity_id"] = "sensor.washer"
        from energymanager.goe import GoEReadings
        app.actuator = GuardedActuator(
            ha, {"force": "select.force", "phase": "select.phase", "current": "number.current",
                 "ess_setpoint": "number.ess"}, app.snapshot.capabilities, enabled=True,
            generation=lambda: app.revision, clock=app.now, ev_guard=app.ev_command_usable,
            charger=GoEReadings({}, {}),  # Missing diagnostics requests a protective stop on the fake HA.
            connection_epoch=lambda: ha.subscription.epoch if ha.subscription.ready else None,
        )
        app.planning_loop = solver
        await app.start()

        async def push(key, value, *, timestamp=None):
            entity = entities.get(key, key)
            changed = str(value)
            timestamp = timestamp or now()
            rows[entity] = {**rows[entity], "s": changed, "lc": timestamp.timestamp()}
            await sockets[-1].send_json({"type": "event", "id": 1,
                                        "event": {"c": {entity: {"+": {"s": changed, "lc": timestamp.timestamp()}}}}})

        try:
            yield app, ha, rows, sockets, events, calls, ignore_ping, push
        finally:
            events["release"].set()
            await app.close()
            store.close()


@pytest.mark.parametrize("reset, replace_request", [(0., False), (.001, True)])
async def test_quarter_rollover_resumes_latest_request_on_meter_push(installation, reset, replace_request):
    app, ha, _, _, events, _, _, push = installation
    await eventual(lambda: ha.subscription.ready and app.observation.quality == "measured")
    events["release"].set()
    for task in (app.planning, app.forecast_task):
        task.cancel()
    await asyncio.gather(app.planning, app.forecast_task, return_exceptions=True)
    app.forecast = None
    at = app.now()
    start = at.replace(minute=0, second=0, microsecond=0)
    # A quiet zero can span the boundary. A positive prior-quarter sample cannot.
    caps = app.snapshot.capabilities
    assert not ha.planning_quarter_pending(caps, at, app.observation)
    await push("quarter_import_kwh", .00025, timestamp=start - timedelta(seconds=5))
    await eventual(lambda: app.observation.quarter_import_kwh == .00025)
    app.snapshot = replace(app.snapshot, intervals=(Interval(at, at + timedelta(minutes=15), .6, 0., 0.),))
    calls = []

    async def record(snapshot, deadline):
        calls.append((app.planning_request_id, snapshot.observation.quarter_import_kwh, deadline - monotonic()))
        await asyncio.Event().wait()

    app.run_calculation = record
    previous = app.accepted
    app.planning = asyncio.create_task(Application.planning_loop(app))
    request = app.request_plan("synthetic_rollover")["planning_activity"]
    await eventual(lambda: app.planning_activity.get("stage") == "quarter_meter")
    assert app.planning_activity["started_at"] is None
    assert app.accepted is previous and not app.store.get("planning_issue")
    # Old total stamped one second after reset. Wall time alone must not make it usable.
    await push("quarter_import_kwh", 1., timestamp=start + timedelta(seconds=1))
    await eventual(lambda: app.observation.quarter_import_kwh == 1.)
    assert not app.requested.is_set() and not calls
    assert ha.direct_peak(caps, app.now()).prefix_at is None
    if replace_request:
        request = app.request_plan("synthetic_replacement", restart=True)["planning_activity"]
        await eventual(lambda: app.planning_activity.get("stage") == "quarter_meter")
    await push("quarter_import_kwh", reset)
    await eventual(lambda: calls)
    assert len(calls) == 1
    assert calls[0][:2] == (request["request_id"], reset)
    assert 0 < calls[0][2] <= request["budget_seconds"]
    assert app.planning_activity["state"] == "calculating" and not app.store.get("planning_issue")


async def test_pushed_inputs_reach_checked_publication_and_fake_ess(installation):
    app, ha, _, _, events, calls, _, push = installation
    await eventual(lambda: ha.subscription.ready and app.observation.quality == "measured")
    events["release"].set()
    await push("grid_import_kw", .6)
    await eventual(lambda: app.observation.house_kw == pytest.approx(.6))
    # Use a short, explicit synthetic forecast to exercise the production worker
    # and publication loop without a full-horizon performance dependency.
    for task in (app.planning, app.forecast_task):
        task.cancel()
    await asyncio.gather(app.planning, app.forecast_task, return_exceptions=True)
    app.forecast = None
    app.policy = replace(app.policy, planning_budget_seconds=8, import_eur_kwh=.8)
    origin = app.now()
    intervals = tuple(Interval(origin + timedelta(minutes=5 * t), origin + timedelta(minutes=5 * (t + 1)),
                               .6, 0., 0.) for t in range(2016))
    app.snapshot = Snapshot("synthetic-push-to-ess", app.revision, app.observation, origin, "synthetic-flat",
                            intervals, (), app.snapshot.capabilities, app.policy)
    calculation_started, resume = asyncio.Event(), asyncio.Event()
    run_calculation = app.run_calculation

    async def interleave_solar(snapshot, deadline):
        calculation_started.set()
        await resume.wait()
        return await run_calculation(snapshot, deadline)

    app.run_calculation = interleave_solar
    app.planning = asyncio.create_task(Application.planning_loop(app))
    app.request_plan("synthetic_initial")
    await asyncio.wait_for(calculation_started.wait(), 3)
    await push("pv_ac_kw", .05)
    await eventual(lambda: app.observation.house_kw == pytest.approx(.65))
    assert app.observation.quality == "measured"
    assert ha.live_view(app.now(), app.snapshot.capabilities)["cards"]["grid"]["value"] == .6
    resume.set()
    accepted = await eventual(lambda: app.accepted, 12)
    assert accepted["valid"] and accepted["admission"]["passed"]
    assert accepted["planning_model"]=="v6"
    assert instant(accepted["adopted_at"]) >= origin and "execution_handover" not in accepted
    decision = app.store.decision(accepted["id"])
    assert decision["snapshot"]["observation"]["house_kw"] == pytest.approx(.6)
    assert decision["snapshot"]["observation"]["ess_kwh"] == pytest.approx(.7 * app.snapshot.capabilities.ess_capacity_kwh)
    _, write = await eventual(lambda: next(((at, body) for at, body in calls
                                           if body["entity_id"] == "number.ess" and body["value"] < 0), None))
    assert app.observation.ess_power_kw == 0  # Fake successful HA write is not delivered power.
    delivered = -write["value"] / 1000
    await push("ess_kw", delivered)
    await push("grid_import_kw", max(0., .6 - delivered))
    await eventual(lambda: app.controller.ess_delivery.power_kw == pytest.approx(delivered)
                   and app.observation.quality == "measured")
    # The live forecast must be sliced at resumption, after the new reading.
    origin = app.now()
    app.forecast_data = dict(issued_at=origin, revision="replacement", provenance="synthetic-flat",
                             intervals=[dict(start=origin, end=origin+timedelta(days=8),
                                             house_kw=.6, pv_ac_kw=0., pv_dc_kw=0.)])
    await push("quarter_import_kwh", .00025, timestamp=origin - timedelta(minutes=10))
    await eventual(lambda: app.observation.quarter_import_kwh == .00025)
    authority = app.control_permissions(app.now())
    app.request_plan("synthetic_replan")
    await eventual(lambda: app.planning_activity.get("stage") == "quarter_meter")
    assert app.accepted is accepted and app.control_permissions(app.now()) == authority
    assert not app.store.get("planning_issue")
    await push("quarter_import_kwh", 0.)
    replacement = await eventual(lambda: app.accepted if app.accepted["id"] != accepted["id"] else None, 12)
    assert replacement["admission"]["passed"] and replacement["execution_admission"]["previous_plan_id"] == accepted["id"]


async def test_p1_to_ess_while_independent_paths_stall(installation):
    app, ha, _, _, events, calls, _, push = installation
    await eventual(lambda: ha.subscription.ready and app.observation.quality == "measured")
    initial_revision = app.revision
    app.requested.clear()
    history = asyncio.create_task(ha.entity_history("sensor.grid_import_kwh", app.now(), app.now()))
    try:
        for key in ("ev", "forecast", "history", "solver"):
            await asyncio.wait_for(events[key].wait(), 6)
        sent = []
        responses = []
        await push("quarter_import_kwh", .625)
        previous_watts = 0
        for power in (.2, .3, .4, .5, .6):
            previous_calls = len(calls)
            await push("grid_import_kw", power)
            dispatched, body = await eventual(lambda: next(((at, body) for at, body in calls[previous_calls:]
                                                              if body["entity_id"] == "number.ess"
                                                              and body["value"] < previous_watts), None), 1)
            previous_watts = body["value"]  # An earlier target can repeat before its readback arrives.
            meter = ha.inputs.readings["grid_import_kw"]
            sent.append((dispatched - meter.received_at).total_seconds() * 1000)
            response_at = app.now() + timedelta(milliseconds=40)
            await asyncio.sleep(.04)
            await push("ess_kw", -body["value"] / 1000, timestamp=response_at)
            response = await eventual(lambda: ha.inputs.readings["ess_kw"]
                                      if ha.inputs.readings["ess_kw"].reported_at == response_at else None)
            responses.append((response.received_at - dispatched).total_seconds() * 1000)
            assert not ha.direct_peak(app.snapshot.capabilities, app.now(), app.actuator.ess_sent_at).response_confirmed
            assert ha.direct_peak(app.snapshot.capabilities, app.now(), meter.received_at).import_kw == power
        print(f"SYNTHETIC {len(sent)} P1 receipt to ESS service ms, median={median(sent):.3f}, max={max(sent):.3f}")
        print(f"SYNTHETIC ESS service to fake readback ms, median={median(responses):.3f}, max={max(responses):.3f}")
        assert min(sent) >= 0 and max(sent) < 1000
        assert app.revision == initial_revision and not app.requested.is_set()
        events["ev_error"].set()
        events["release"].set()
        await eventual(lambda: any(e["kind"] == "actuator_error" and e["body"]["scope"] == "ev"
                                    for e in app.store.events()))
        failure = app.state()["error"]
        assert "EV stop" in failure and "HTTP 503" in failure and "temporarily unavailable" in failure
        await push("ess_kw", 0)
        await push("grid_import_kw", 0)
        await eventual(lambda: app.actuator.ess_ack and app.actuator.ess_ack[1] == 0)
        offset = len(calls)
        await push("grid_import_kw", .7)
        await eventual(lambda: any(body["entity_id"] == "number.ess" and body.get("value", 0) < 0
                                   for _, body in calls[offset:]))
        assert "EV stop" in app.state()["error"]
    finally:
        history.cancel()
        await asyncio.gather(history, return_exceptions=True)


@pytest.mark.parametrize("tight", [False, True])
async def test_ev_headroom_requires_post_ess_response_p1(installation, tight):
    app, ha, _, sockets, events, calls, _, push = installation
    events["release"].set()
    await eventual(lambda: ha.subscription.ready)
    app.control_task.cancel()
    await asyncio.gather(app.control_task, return_exceptions=True)
    # Six minutes elapsed. 466 Wh leaves ~3.56 kW for the rest of the quarter,
    # enough only once the P1 actually sees the 1 kW battery response.
    if tight:
        await push("quarter_import_kwh", .466)
    await push("grid_import_kw", 3.5)
    await push("ev_kw", 1.38)
    await push("connected", "on")
    await eventual(lambda: ha.inputs.number("ev_kw", app.now()) == 1.38
                   and ha.inputs.readings["connected"].value == "on")
    at = app.now()
    c = app.snapshot.capabilities
    before = ha.cached_observation(c, at)
    s = tiny(house=before.house_kw)
    intervals = tuple(replace(i, start=i.start + (at - s.observation.at), end=i.end + (at - s.observation.at))
                      for i in s.intervals)
    s = replace(s, capabilities=c, observation=before, intervals=intervals, forecast_at=at)
    # Synthetic verified command and sampled monthly baseline isolate the
    # post-acknowledgement P1 gate from peak certification.
    n=len(intervals)
    plan=dict(id="direct",format=6,revision=app.revision,grants=[],goals=[],sessions=[],execution={"protocol":6},
        intervals=json_data(intervals),forecast_at=at.isoformat(),flows=dict(ess_kw=[0.]*n,ev_kw=[2.3]*n,
        ev_import_kw=[2.3]*n,import_kw=[2.3+before.house_kw]*n,export_kw=[0.]*n,grid_store=[0.]*n,
        dc_store=[0.]*n,one=[1]*n,three=[0]*n,amps_one=[10]*n,amps_three=[0]*n,
        ev_energy=[before.ev_kwh+i*2.3*c.ev_efficiency/12 for i in range(n+1)]))

    def current():
        now = app.now()
        o = ha.cached_observation(c, now)
        direct, required = app.live_peak_inputs(now)
        command = FastControl(c,s.policy).tick(replace(o,monthly_peak_kw=4.),now,plan,app.revision,direct=replace(direct,monthly_peak_kw=4.),require_direct=required)
        return direct, command.ev_kw

    def check_pending():
        direct, ev = current()
        assert not direct.response_confirmed and direct.ev_support(before) == 0
        if tight:
            assert ev <= 1.38
        else:
            assert ev == pytest.approx(2.3)

    wanted = Command(app.revision, plan["id"], at, 0, 1., 1, 0, 4., "Synthetic ESS discharge")
    await app.actuator.apply_ess(wanted, app.revision)
    assert app.actuator.ess_ack[1] == -1000
    check_pending()

    # HA's number can match before the inverter responds. Skip the duplicate
    # without using the setting as evidence of extra headroom.
    await sockets[-1].send_json({"type": "event", "id": 1, "event": {"a": {
        "number.ess": {"s": "-1000", "a": {"unit_of_measurement": "W"}},
    }}})
    await eventual(lambda: ha.ess_setting_w("number.ess") == -1000)
    count = len(calls)
    await app.actuator.apply_ess(wanted, app.revision)
    assert len(calls) == count
    check_pending()

    # A P1 update after successful acknowledgement but before the inverter readback still lacks response evidence.
    await push("grid_import_kw", 2.6)
    await eventual(lambda: ha.inputs.number("grid_import_kw", app.now()) == 2.6)
    check_pending()
    await push("ess_kw", 1.)
    await eventual(lambda: ha.inputs.number("ess_kw", app.now()) == 1.)
    check_pending()

    # An attribute-only state diff cannot use its metadata time as a new meter reading.
    metadata_at = app.now()
    await sockets[-1].send_json({"type": "event", "id": 1, "event": {"c": {
        "sensor.grid_import_kw": {"+": {"lu": metadata_at.timestamp(), "a": {"icon": "mdi:flash"}}}
    }}})
    await eventual(lambda: ha.inputs.readings["grid_import_kw"].reported_at == metadata_at)
    check_pending()

    # A new P1 sample can report the same value as the pre-response sample.
    await push("grid_import_kw", 2.6)
    direct, ev = await eventual(lambda: reading if (reading := current())[0].response_confirmed else None)
    assert direct.import_kw == 2.6
    assert 1.38 < ev <= 2.3
    assert direct.import_kw + ev - 1.38 <= max(direct.monthly_peak_kw, s.policy.automatic_peak_kw)

    # After the response has been metered, inverter fluctuations leave existing room usable.
    await push("ess_kw", 1.005)
    await eventual(lambda: ha.inputs.number("ess_kw", app.now()) == 1.005)
    changed, available = current()
    assert not changed.response_confirmed and changed.ev_support_confirmed
    assert changed.import_kw == 2.6 and available == ev
    assert changed.ev_support(ha.cached_observation(c, app.now())) == 1.
    sent = app.now()
    waiting = ha.direct_peak(c, app.now(), ess_sent_at=sent, ess_requested_kw=1.2)
    assert not waiting.ev_support_confirmed and waiting.can_increase_ev
    assert waiting.ev_support(ha.cached_observation(c, app.now())) == 1.
    assert waiting.non_ev_import(ha.cached_observation(c, app.now())) == pytest.approx(2.6 - 1.38)
    await push("ess_kw", .8)
    await eventual(lambda: ha.inputs.number("ess_kw", app.now()) == .8)
    waiting = ha.direct_peak(c, app.now(), ess_sent_at=sent, ess_requested_kw=1.2)
    assert waiting.ev_support(ha.cached_observation(c, app.now())) == .8
    assert waiting.non_ev_import(ha.cached_observation(c, app.now())) == pytest.approx(2.8 - 1.38)
    # P1 follows a larger request before the inverter has reported a response.
    sent = app.now()
    await push("grid_import_kw", 2.61)
    await eventual(lambda: ha.inputs.number("grid_import_kw", app.now()) == 2.61)
    waiting = ha.direct_peak(c, app.now(), ess_sent_at=sent, ess_requested_kw=2.2)
    o = ha.cached_observation(c, app.now())
    assert not waiting.ev_support_confirmed
    assert waiting.non_ev_import(o) > 2.61 - 1.38
    assert waiting.non_ev_import(o, {"force": 2}) == pytest.approx(2.61 - 1.38)
    assert not ha.direct_peak(c, app.now(), ess_sent_at=sent, ev_sent_at=app.now()).can_increase_ev
    stale = ha.direct_peak(c, app.now()+timedelta(seconds=31), ess_sent_at=sent)
    assert not stale.can_increase_ev


async def test_quiet_zero_removal_delayed_input_and_reconnect(installation):
    app, ha, rows, sockets, events, calls, ignore_ping, push = installation
    await eventual(lambda: ha.subscription.ready and app.observation.quality == "measured")
    events["release"].set()
    initial_epoch = ha.subscription.epoch
    await asyncio.sleep(.8)
    assert ha.subscription.ready and ha.inputs.number("grid_import_kw", app.now()) == 0
    assert ha.inputs.number("quarter_import_kwh", app.now()) == 0
    await push("pv_ac_kw", 1, timestamp=app.now() - timedelta(seconds=2))
    await eventual(lambda: app.observation.house_kw == 1)
    assert app.observation.quality == "measured"
    assert ha.direct_peak(app.snapshot.capabilities, app.now()).import_kw == 0
    await push("ev_kw", "nan")
    await eventual(lambda: app.observation.quality == "unknown")
    await eventual(lambda: app.observed[-1]["graph_values"]["house"] is None)
    values = app.observed[-1]["graph_values"]
    assert values["grid"] == 0 and values["house"] is None and values["monthly_peak"] == 2500
    assert values["solar"] == 1000 and values["ess"] == 0 and values["ev"] is None
    with pytest.raises(ValueError, match="validated Home Assistant planning inputs"):
        app.build_snapshot()
    await push("ev_kw", 0)
    await eventual(lambda: app.observation.house_kw == 1 and app.observation.quality == "measured")
    await push("pv_ac_kw", 0)
    await push("grid_import_kw", .1)
    await eventual(lambda: app.observation.quality == "measured")
    await sockets[-1].send_json({"type": "event", "id": 1,
                                "event": {"c": {"sensor.grid_import_kw": {"+": {
                                    "s": "9", "lc": (app.now() - timedelta(seconds=5)).timestamp()}}}}})
    await asyncio.sleep(.03)
    assert ha.inputs.number("grid_import_kw", app.now()) == .1

    await push("grid_import_kw", 8)
    await eventual(lambda: any(body.get("value", 0) < 0 for _, body in calls))
    rows.pop("sensor.ess_soc")
    await sockets[-1].send_json({"type": "event", "id": 1, "event": {"r": ["sensor.ess_soc"]}})
    await eventual(lambda: app.observation.quality == "unknown")
    await eventual(lambda: calls[-1][1].get("value") == 0)
    assert ha.direct_peak(app.snapshot.capabilities, app.now()) is None
    assert not app.ha_lost_at
    app.notifications.client = ha
    app.notifications.target = NotificationTarget("notify.synthetic", "action")
    events["phone_error"].set()
    ignore_ping.set()
    await eventual(lambda: not ha.subscription.ready)
    assert "heartbeat" in ha.subscription.error
    await eventual(lambda: any(e["kind"] == "notification_failed" and
                               e["body"]["key"].startswith("ha-connection:") for e in app.store.events()))
    assert app.ha_lost_at and not app.ev_valid and not app.ess_valid
    events["phone_error"].clear()
    ignore_ping.clear()
    assert not ha.subscription.update(initial_epoch, {"a": {"sensor.ess_soc": {"s": "99"}}}, app.now())
    await eventual(lambda: ha.subscription.ready and ha.subscription.epoch != initial_epoch)
    await eventual(lambda: any("restored" in data.get("message", "") for _, data in calls))
    connection_messages = [data["message"] for _, data in calls if "Home Assistant connection" in data.get("message", "")]
    assert len(connection_messages) == 2 and "restored" not in connection_messages[0]
    assert "restored" in connection_messages[1] and "Duration" in connection_messages[1]
    assert not app.ha_lost_at and not any(k.startswith("ha-connection:") for k in app.notifications.pending)
    assert app.observation.quality == "unknown"
    assert ha.inputs.readings["ess_soc"].error
    assert ha.subscription.rows.get("sensor.ess_soc") is None
    rows["sensor.ess_soc"] = {"s": "70", "a": {"unit_of_measurement": "%"}, "lc": app.now().timestamp()}
    await sockets[-1].send_json({"type": "event", "id": 1, "event": {"a": {
        "sensor.ess_soc": rows["sensor.ess_soc"],
    }}})
    await eventual(lambda: app.observation.quality == "measured")


async def test_subscription_loss_clears_active_ess_over_http(installation):
    app, ha, _, _, events, calls, ignore_ping, push = installation
    events["release"].set()
    await eventual(lambda: ha.subscription.ready and app.observation.quality == "measured")
    await push("grid_import_kw", 8)
    await eventual(lambda: app.actuator.ess_ack and app.actuator.ess_ack[1] < 0)
    ignore_ping.set()
    await eventual(lambda: app.ha_lost_at and app.current_command.at >= instant(app.ha_lost_at)
                   and "ess" not in app.dispatch_tasks)
    assert not ha.subscription.ready and app.current_command.ess_kw == 0.
    assert [body["value"] for at, body in calls
            if at >= instant(app.ha_lost_at) and body["entity_id"] == "number.ess"] == [0]
    assert app.actuator.ess_ack is None

    ignore_ping.clear()
    await eventual(lambda: ha.subscription.ready and app.actuator.ess_ack and app.actuator.ess_ack[1] < 0)
    assert app.actuator.ess_ack[0] == ha.subscription.epoch


async def test_remapping_an_established_subscription_is_not_a_connection_loss(installation):
    app, ha, _, _, events, _, _, _ = installation
    await eventual(lambda: ha.subscription.ready)
    initial_epoch = ha.subscription.epoch
    events["release"].set()
    ha.subscription.configure({*ha.subscription.entities, "sensor.synthetic_extra"})
    await eventual(lambda: ha.subscription.ready and ha.subscription.epoch != initial_epoch)
    assert not app.ha_lost_at
    assert not any(e["kind"].startswith("ha_connection_") for e in app.store.events())


@pytest.mark.parametrize("status,reason,temporary", [
    (302, "redirected", False), (400, "invalid", False), (401, "authenticate", False),
    (403, "denied access", False), (404, "could not find", False), (408, "timed out", True),
    (429, "too many requests", True), (500, "internal error", True), (503, "temporarily unavailable", True),
])
async def test_ha_stop_rejections_distinguish_temporary_responses(status, reason, temporary):
    from energymanager.adapters import HAServiceError, TemporaryServiceRejection
    from energymanager.domain import Capabilities

    calls = []

    async def reject(request):
        calls.append(request.path)
        return web.Response(status=status, text="SYNTHETIC private response", reason="SYNTHETIC reason",
                            headers={"Location": "/SYNTHETIC-redirect"})

    http = web.Application()
    http.router.add_route("*", "/{path:.*}", reject)
    async with TestServer(http, host="127.0.0.1") as server:
        async with HomeAssistantAdapter(str(server.make_url("")), {}, "SYNTHETIC-token") as ha:
            receipts = []
            actuator = GuardedActuator(ha, {"force": "select.SYNTHETIC"}, Capabilities(), True,
                                       on_write=receipts.append)
            with pytest.raises(HAServiceError) as failure:
                await actuator.write("select", "select_option", "force", "option", "1")
            detail = str(failure.value)
            assert "EV stop" in detail and f"HTTP {status}" in detail and reason in detail
            assert ("unconfirmed" in detail) == (status == 302)
            assert "SYNTHETIC" not in detail and "http://" not in detail
            assert isinstance(failure.value, TemporaryServiceRejection) == temporary
            assert calls == ["/services/select/select_option"] and not receipts


@pytest.mark.parametrize("status", [200, 201, 202, 204, 299])
async def test_only_success_responses_record_a_service_receipt(status):
    from energymanager.domain import Capabilities

    async def accept(request):
        return web.Response(status=status)

    http = web.Application()
    http.router.add_post("/services/number/set_value", accept)
    async with TestServer(http) as server:
        async with HomeAssistantAdapter(str(server.make_url("")), {}) as ha:
            receipts = []
            actuator = GuardedActuator(ha, {"current": "number.current"}, Capabilities(), True,
                                       on_write=receipts.append)
            await actuator.write("number", "set_value", "current", "value", 6)
            assert len(receipts) == 1 and receipts[0]["value"] == 6


@pytest.mark.parametrize("key,value,label", [
    ("force", "2", "EV start"), ("phase", "2", "EV phase change"), ("current", 6, "EV current change"),
])
async def test_missing_service_response_never_claims_rejection(monkeypatch, key, value, label):
    from aiohttp import ClientConnectionError
    from energymanager.adapters import HAServiceError, TemporaryServiceRejection
    from energymanager.domain import Capabilities

    async with HomeAssistantAdapter("http://127.0.0.1", {}) as ha:
        actuator = GuardedActuator(ha, {key: "synthetic.private"}, Capabilities(), True)
        for error, reason in [(TimeoutError, "timeout"), (ClientConnectionError, "connection failed")]:
            def fail(*args, **kwargs):
                raise error("SYNTHETIC private connection detail")

            monkeypatch.setattr(ha.session, "post", fail)
            with pytest.raises(HAServiceError) as failure:
                if key == "current":
                    await actuator.write("number", "set_value", key, "value", value)
                else:
                    await actuator.write("select", "select_option", key, "option", value)
            assert not isinstance(failure.value, TemporaryServiceRejection)
            detail = str(failure.value)
            assert label in detail and "unconfirmed" in detail and reason in detail
            assert "SYNTHETIC" not in detail and "rejected" not in detail


@pytest.mark.parametrize("stage,reason", [
    ("handshake", "HTTP 403"), ("challenge", "request authentication"), ("auth", "rejected authentication"),
    ("auth_missing", "did not confirm authentication"),
    ("subscribe", "rejected the entity subscription"), ("result", "did not confirm the entity subscription"),
    ("initial", "initial entity states"), ("malformed", "invalid live update"),
])
async def test_subscription_reports_the_failing_step_without_server_text(stage, reason):
    private = "SYNTHETIC private response"

    async def websocket(request):
        if stage == "handshake":
            return web.Response(status=403, text=private)
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        if stage == "malformed":
            await ws.send_str(private)
            return ws
        await ws.send_json({"type": "unexpected" if stage == "challenge" else "auth_required", "message": private})
        if stage == "challenge":
            return ws
        await ws.receive_json()
        auth = {"auth": "auth_invalid", "auth_missing": "unexpected"}.get(stage, "auth_ok")
        await ws.send_json({"type": auth, "message": private})
        if auth != "auth_ok":
            return ws
        await ws.receive_json()
        await ws.send_json({"type": "result", "success": stage != "subscribe", "id": 2 if stage == "result" else 1,
                            "error": {"message": private}})
        if stage == "initial":
            await ws.send_json({"type": "event", "id": 1, "event": {}, "message": private})
        return ws

    http = web.Application()
    http.router.add_get("/websocket", websocket)
    async with TestServer(http) as server:
        async with HomeAssistantAdapter(str(server.make_url("")), {}, "SYNTHETIC-token") as ha:
            updated = asyncio.Event()
            subscription = ha.subscription
            task = asyncio.create_task(subscription.run(ha.session, lambda *_: updated.set()))
            try:
                await asyncio.wait_for(updated.wait(), 2)
                assert not subscription.ready and not subscription.rows
                assert reason in subscription.error
                assert "SYNTHETIC" not in subscription.error and "http://" not in subscription.error
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)


async def test_ess_service_error_and_ev_only_input_loss(installation):
    app, ha, _, _, events, calls, _, push = installation
    await asyncio.wait_for(events["ev"].wait(), 1)
    events["ess_error"].set()
    await push("grid_import_kw", 8)
    await eventual(lambda: any(e["kind"] == "actuator_error" and e["body"]["scope"] == "ess"
                                for e in app.store.events()))
    failure = app.state()["error"]
    assert "ESS setpoint" in failure and "HTTP 503" in failure and "temporarily unavailable" in failure
    events["release"].set()
    await eventual(lambda: "ev" not in app.dispatch_active)
    assert not any(e["kind"] == "actuator_error" and e["body"]["scope"] == "ev" for e in app.store.events())

    events["ess_error"].clear()
    offset = len(calls)
    await push("connected", "unavailable")
    await eventual(lambda: any(body.get("value", 0) < 0 for _, body in calls[offset:]))
    await eventual(lambda: "ess" not in app.actuator.errors)
    assert "ESS setpoint" not in (app.state()["error"] or "")
    assert any(e["kind"] == "actuator_error" and e["body"]["scope"] == "ess" for e in app.store.events())
    assert not app.observation.ev_state_known and app.observation.quality == "measured"
    assert ha.direct_peak(app.snapshot.capabilities, app.now()).import_kw == 8
    app.requested.clear()
    await push("connected", "on")
    await eventual(lambda: app.observation.connected and app.requested.is_set())
    assert any(e["kind"] == "planning_requested" and e["body"]["reason"] == "reconnected"
               for e in app.store.events())


async def test_capture_preserves_short_gap_between_pushed_appliance_values(installation):
    app, ha, _, _, events, _, _, push = installation
    await eventual(lambda: ha.subscription.ready)
    events["release"].set()
    profiles = app.appliance_profiles
    recording = profiles.arm({"machine": "washing_machine", "program": "whites_60"})
    identity = recording["id"]
    await push("sensor.washer", 0)
    await eventual(lambda: profiles.get(identity)["idle_seen"])
    await push("sensor.washer", 1400)
    await eventual(lambda: profiles.get(identity)["status"] == "recording")
    await push("sensor.washer", "unavailable")
    await push("sensor.washer", 1300)
    await eventual(lambda: profiles.get(identity)["last_power_w"] == 1300)
    samples = app.store.recording_samples(identity)
    assert [sample[1] for sample in samples] == [1400, None, 1300]
    assert samples[0][0] < samples[1][0] < samples[2][0]
