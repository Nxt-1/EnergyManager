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
from energymanager.control import GuardedActuator
from energymanager.domain import Interval, Policy, Snapshot, instant
from energymanager.graph_history import graph_values
from energymanager.measurements import MeasurementOptions
from energymanager.planner import plan_joint_snapshot
from energymanager.service import Application
from energymanager.store import Store
from energymanager.worker import PlanningWorker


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
        store = Store(tmp_path / "synthetic.sqlite")
        app = Application(store, demo=False, ha=ha, forecast=Forecast(),
                          policy=replace(Policy(), control_period_seconds=3))
        app.now = ha.subscription.clock = now
        app.appliance_profiles.settings["machines"]["washing_machine"]["entity_id"] = "sensor.washer"
        app.actuator = GuardedActuator(
            ha, {"force": "select.force", "phase": "select.phase", "current": "number.current",
                 "ess_setpoint": "number.ess"}, app.snapshot.capabilities, enabled=True,
            generation=lambda: app.revision, clock=app.now, ev_guard=app.ev_command_usable,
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


@pytest.mark.parametrize("v5", [False, True])
async def test_pushed_inputs_reach_checked_publication_and_fake_ess(installation, v5):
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
                               .6, 0., 0.) for t in range(2))
    app.snapshot = Snapshot("synthetic-push-to-ess", app.revision, app.observation, origin, "synthetic-flat",
                            intervals, (), app.snapshot.capabilities, app.policy)
    if v5:
        app.worker = PlanningWorker(plan_joint_snapshot)
    app.planning = asyncio.create_task(Application.planning_loop(app))
    app.request_plan("synthetic_initial")
    accepted = await eventual(lambda: app.accepted, 12)
    assert accepted["valid"] and accepted["admission"]["passed"]
    assert (accepted.get("planning_model") == "v5_joint") is v5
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
    app.request_plan("synthetic_replan")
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
        for power in (.2, .3, .4, .5, .6):
            previous_calls = len(calls)
            await push("grid_import_kw", power)
            dispatched, body = await eventual(lambda: next(((at, body) for at, body in calls[previous_calls:]
                                                              if body["entity_id"] == "number.ess"
                                                              and body["value"] < 0), None), 1)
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
        await push("ess_kw", 0)
        await push("grid_import_kw", 0)
        await eventual(lambda: app.actuator.ess_ack and app.actuator.ess_ack[1] == 0)
        offset = len(calls)
        await push("grid_import_kw", .7)
        await eventual(lambda: any(body["entity_id"] == "number.ess" and body.get("value", 0) < 0
                                   for _, body in calls[offset:]))
    finally:
        history.cancel()
        await asyncio.gather(history, return_exceptions=True)


async def test_quiet_zero_removal_delayed_input_and_reconnect(installation):
    app, ha, rows, sockets, events, calls, ignore_ping, push = installation
    await eventual(lambda: ha.subscription.ready and app.observation.quality == "measured")
    events["release"].set()
    initial_epoch = ha.subscription.epoch
    await asyncio.sleep(.8)
    assert ha.subscription.ready and ha.inputs.number("grid_import_kw", app.now()) == 0
    assert ha.inputs.number("quarter_import_kwh", app.now()) == 0
    await push("pv_ac_kw", 1, timestamp=app.now() - timedelta(seconds=2))
    await eventual(lambda: app.observation.quality == "settling")
    assert ha.direct_peak(app.snapshot.capabilities, app.now()).import_kw == 0
    values = graph_values({**ha.peak_measurements(app.now()), "quality": "settling"}, 60, 14, False)
    assert values["grid"] == 0 and values["house"] is None and values["monthly_peak"] == 2500
    with pytest.raises(ValueError, match="validated Home Assistant planning inputs"):
        app.build_snapshot()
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
    ignore_ping.set()
    await eventual(lambda: not ha.subscription.ready)
    ignore_ping.clear()
    assert not ha.subscription.update(initial_epoch, {"a": {"sensor.ess_soc": {"s": "99"}}}, app.now())
    await eventual(lambda: ha.subscription.ready and ha.subscription.epoch != initial_epoch)
    assert app.observation.quality == "unknown"
    assert ha.inputs.readings["ess_soc"].error
    assert ha.subscription.rows.get("sensor.ess_soc") is None
    rows["sensor.ess_soc"] = {"s": "70", "a": {"unit_of_measurement": "%"}, "lc": app.now().timestamp()}
    await sockets[-1].send_json({"type": "event", "id": 1, "event": {"a": {
        "sensor.ess_soc": rows["sensor.ess_soc"],
    }}})
    await eventual(lambda: app.observation.quality == "measured")


async def test_ess_service_error_and_ev_only_input_loss(installation):
    app, ha, _, _, events, calls, _, push = installation
    await asyncio.wait_for(events["ev"].wait(), 1)
    events["ess_error"].set()
    await push("grid_import_kw", 8)
    await eventual(lambda: any(e["kind"] == "actuator_error" and e["body"]["scope"] == "ess"
                                for e in app.store.events()))
    events["release"].set()
    await eventual(lambda: "ev" not in app.dispatch_active)
    assert not any(e["kind"] == "actuator_error" and e["body"]["scope"] == "ev" for e in app.store.events())

    events["ess_error"].clear()
    offset = len(calls)
    await push("connected", "unavailable")
    await eventual(lambda: any(body.get("value", 0) < 0 for _, body in calls[offset:]))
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
