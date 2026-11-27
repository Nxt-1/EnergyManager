"""Exercise configured inputs, real full-horizon worker, API, persistence and fake HA writes."""

from __future__ import annotations

import argparse
from typing import Any
import asyncio
import json
import socket
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import monotonic
from unittest.mock import patch

from dev_workspace import create_run

import aiohttp
from aiohttp import web
from aiohttp.abc import AbstractResolver
from aiohttp.test_utils import TestClient, TestServer

from energymanager.configuration import configured_application
from energymanager.domain import Goal, Snapshot
from energymanager.hardware import HardwareControl
from energymanager.validation import validate
from energymanager.settings import ConfigurationFile, SETTING_FIELDS
from energymanager.notifications import Notifications, NotificationTarget
from energymanager.store import Store
from energymanager.load_forecast import LoadSample
from energymanager.bosch import FIELDS
from energymanager.web import create_web
from energymanager.journeys import Journeys
from energymanager.routing import GoogleRoutesClient, RefereeJourneyRouter


class VerificationResolver(AbstractResolver):
    def __init__(self, port: int) -> None:
        self.port = port

    async def resolve(self, host: str, port: int = 0, family: int = socket.AF_INET) -> list[dict]:
        if host != "supervisor":
            raise OSError("Verification permits only the local fake Supervisor")
        return [{"hostname": host, "host": "127.0.0.1", "port": self.port,
                 "family": socket.AF_INET, "proto": 0, "flags": 0}]

    async def close(self) -> None:
        pass


async def run(*, serve: bool = False, preview_fault: str | None = None,
              history_fixture: bool = False, calendar_fixture: bool = False, routing_fixture: bool = False,
              ev_fault_fixture: bool = False, planner_failure_fixture: bool = False,
              profiles_fixture: bool = False, deadline_margin_fixture: bool = False,
              feedback_fixture: bool = False, port: int = 8102, artifacts_dir: Path | None = None) -> None:
    issued = datetime.now(UTC)
    calls = []
    weather_queries = []
    active_fault: str | None = None
    values = {
        "ev_soc": (45, "%"),
        "ev_total_kwh": (100000, "Wh"),
        "ess_soc": (50, "%"),
        "connected": ("on", None),
        "grid_import_kw": (0, "W"),
        "grid_export_kw": (600, "W"),
        "grid_import_kwh": (10025.5, "kWh"),
        "grid_export_kwh": (513.75, "kWh"),
        "pv_ac_kw": (1, "kW"),
        "pv_dc_kw": (1, "kW"),
        "ev_kw": (0, "kW"),
        "ess_kw": (0, "kW"),
        "quarter_import_kwh": (0, "kW"),
        "monthly_peak_kw": (2.5, "kW"),
        "phase": (1, None),
        "force": (1, None), "current": (6, "A"), "ess_setpoint": (0, "W"),
        "ev_status": (2, None), "charger_status": (4, None), "charger_error": (0, None),
        "heartbeat": (0, "s"), "charge_allowed": ("on", None),
        "vehicle_charging": ("IN_PROGRESS", None),
    }
    bosch_entities = {key: domains[0] + ".synthetic_bosch_" + key for key, (_, domains) in FIELDS.items()}
    synthetic_run_started = None
    if profiles_fixture:
        values.update(synthetic_dishwasher=(0, "W"), synthetic_washing_machine=(0, "W"))
        values.update({entity.split(".")[1]: ("off", None) for entity in bosch_entities.values()})
        for key, value in {"selected_program": "synthetic_eco_50", "active_program": "synthetic_eco_50",
                           "operation": "ready", "power": "on", "remote_control": "on", "remote_start": "on",
                           "finish": "unavailable", "progress": "0"}.items():
            values[bosch_entities[key].split(".")[1]] = value, "%" if key == "progress" else None
        values["synthetic_bosch_delay"] = 0, "s"
    if calendar_fixture:
        values["ev_soc"] = (90, "%")  # Enough measured energy for both provisional trips and daily readiness.

    def state_row(entity: str) -> dict:
        key = entity.split(".", 1)[-1]
        if profiles_fixture and synthetic_run_started is not None:
            elapsed = monotonic() - synthetic_run_started
            values["synthetic_bosch_operation"] = ("run" if elapsed < 60 else "finished"), None
            values["synthetic_dishwasher"] = (1800 if elapsed < 20 else 100 if elapsed < 60 else 0), "W"
            values["synthetic_bosch_progress"] = min(100, round(elapsed / 60 * 100)), "%"
        if profiles_fixture and key in ("grid_import_kw","grid_export_kw"):
            dishwasher = float(values["synthetic_dishwasher"][0])
            values["grid_import_kw"] = max(0,dishwasher-600),"W"
            values["grid_export_kw"] = max(0,600-dishwasher),"W"
        value, unit = values[key]
        now = datetime.now(UTC)
        if key == "heartbeat":
            value = int((now - issued).total_seconds())
        reported_at = issued - timedelta(hours=3)
        if active_fault == "quarter" and key == "quarter_import_kwh":
            reported_at = now.replace(minute=now.minute // 15 * 15, second=0, microsecond=0) - timedelta(seconds=1)
        elif active_fault == "stale" and key == "pv_ac_kw":
            reported_at = now - timedelta(seconds=45)
        elif active_fault == "unavailable" and key == "pv_dc_kw":
            value = "unavailable"
        elif active_fault == "charger" and key == "charger_status":
            value = "unavailable"
        elif active_fault == "progress" and key == "ev_total_kwh":
            value = "unavailable"
        attributes = {"unit_of_measurement": unit, "friendly_name": key.replace("_", " ")}
        if profiles_fixture and key in ("synthetic_bosch_selected_program", "synthetic_bosch_active_program"):
            attributes["options"] = ["synthetic_eco_50", "synthetic_intensive_70"]
        if key == "current":
            attributes.update(min=6, max=16)
        if key == "vehicle_charging":
            attributes.update(chargingStatus=value, stateOfCharge=values["ev_soc"][0])
        return {"entity_id": entity, "state": str(value),
                "attributes": attributes,
                "last_updated": (issued - timedelta(hours=2)).isoformat(), "last_reported": reported_at.isoformat()}

    async def states(request: web.Request) -> web.Response:
        assert request.headers.get("Authorization") == "Bearer synthetic-supervisor-credential"
        entities = [entity for group in ("measurements", "actuators", "ev_diagnostics")
                    for entity in config[group].values() if entity]
        if profiles_fixture:
            entities.extend(["sensor.synthetic_dishwasher", "sensor.synthetic_washing_machine", *bosch_entities.values()])
        return web.json_response([state_row(entity) for entity in entities])

    async def websocket(request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await ws.send_json({"type": "auth_required"})
        assert await ws.receive_json() == {
            "type": "auth", "access_token": "synthetic-supervisor-credential",
        }
        await ws.send_json({"type": "auth_ok"})
        subscription = await ws.receive_json()
        assert subscription["type"] == "subscribe_entities"
        subscription_id = subscription["id"]
        entities = [entity for entity in subscription["entity_ids"] if entity == "zone.home" or entity.split(".", 1)[-1] in values]
        assert set(config["measurements"].values()) - {""} <= set(entities)
        await ws.send_json({"type": "result", "success": True, "id": subscription_id})

        def compressed(entity: str, now: datetime) -> dict:
            if entity == "zone.home":
                return {"s": "0", "a": {"latitude": 50, "longitude": 4}, "lu": now.timestamp()}
            row = state_row(entity)
            key = entity.split(".", 1)[-1]
            if ((active_fault == "quarter" and key == "quarter_import_kwh")
                    or (active_fault == "stale" and key == "pv_ac_kw")):
                now = datetime.fromisoformat(row["last_reported"])
            return {"s": row["state"], "a": row["attributes"], "lu": now.timestamp()}

        initial_at = issued - timedelta(hours=3)
        rows = {entity: compressed(entity, initial_at) for entity in entities}
        await ws.send_json({"type": "event", "id": subscription_id, "event": {"a": rows}})

        async def push_changes() -> None:
            while not ws.closed:
                await asyncio.sleep(.1)
                if active_fault == "read_failure":
                    await ws.close()
                    return
                now = datetime.now(UTC)
                changes = {}
                for entity in entities:
                    row = compressed(entity, now)
                    old = rows[entity]
                    if row["s"] != old["s"] or row["a"] != old["a"]:
                        rows[entity] = row
                        changes[entity] = {"+": row}
                if changes:
                    await ws.send_json({"type": "event", "id": subscription_id, "event": {"c": changes}})

        sender = asyncio.create_task(push_changes())
        try:
            async for message in ws:
                data = message.json()
                assert data["type"] == "ping"
                await ws.send_json({"type": "pong", "id": data["id"]})
        finally:
            sender.cancel()
            await asyncio.gather(sender, return_exceptions=True)
        return ws

    async def services(request: web.Request) -> web.Response:
        return web.json_response([{"domain": "notify", "services": {
            "mobile_app_verification_phone": {"name": "Verification phone"}}}])

    async def state(request: web.Request) -> web.Response:
        if active_fault == "read_failure":
            raise web.HTTPServiceUnavailable()
        if request.match_info["key"] == "zone.home":
            return web.json_response({"attributes": {"latitude": 50, "longitude": 4}})
        return web.json_response(state_row(request.match_info["key"]))

    async def meter_history(request: web.Request) -> web.Response:
        assert request.headers.get("Authorization") == "Bearer synthetic-supervisor-credential"
        entity = request.query["filter_entity_id"]
        row = state_row(entity)
        row["state"] = str(float(row["state"]) - (2.5 if "import" in entity else .75))
        row["last_changed"] = request.match_info["start"]
        return web.json_response([[row]])

    async def weather(request: web.Request) -> web.Response:
        weather_queries.append(dict(request.query))
        beginning = issued.replace(hour=0, minute=0, second=0, microsecond=0)
        hours = 9 * 24
        return web.json_response({"hourly": {
            "time": [(beginning + timedelta(hours=i)).timestamp() for i in range(hours)],
            "global_tilted_irradiance": [150] * hours,
            "temperature_2m": [15] * hours,
            "cloud_cover": [25] * hours,
            "direct_radiation": [100] * hours,
            "diffuse_radiation": [50] * hours,
        }})

    async def service(request: web.Request) -> web.Response:
        nonlocal synthetic_run_started
        body = await request.json()
        if profiles_fixture and body.get("entity_id") in bosch_entities.values():
            key = body["entity_id"].split(".")[1]
            value = body.get("option", "on" if request.match_info["service"] == "turn_on" else "off")
            values[key] = value, None
            if body["entity_id"] == bosch_entities["active_program"]:
                synthetic_run_started = monotonic()
                values["synthetic_bosch_selected_program"] = value, None
        if body.get("entity_id") == "select.phase":
            values["phase"] = (int(body["option"]), None)
        if body.get("entity_id") == "select.force":
            values["force"] = (int(body["option"]), None)
            values["charger_status"] = (4 if str(body["option"]) == "1" else 3, None)
        if body.get("entity_id") == "number.current":
            values["current"] = (int(body["value"]), "A")
        calls.append(
            {
                "domain": request.match_info["domain"],
                "service": request.match_info["service"],
                **body,
            }
        )
        return web.json_response([])

    fake = web.Application()
    route_queries = []
    async def google_routes(request: web.Request) -> web.Response:
        assert routing_fixture and request.headers.get("X-Goog-Api-Key") == "synthetic-routing-key"
        body = await request.json()
        assert body["routingPreference"] == "TRAFFIC_AWARE"
        route_queries.append(body)
        distance = 47000 if "address" in body["origin"] else 42000
        return web.json_response({"routes": [{"distanceMeters": distance, "duration": "1800s"}]})

    async def calendar_feed(request: web.Request) -> web.Response:
        def item(uid: str, hours: int) -> str:
            start = (issued + timedelta(hours=hours)).strftime("%Y%m%dT%H%M%SZ")
            return f"BEGIN:VEVENT\r\nUID:{uid}\r\nDTSTART:{start}\r\nSUMMARY:SYNTHETIC {uid}\r\nLOCATION:Fixture hall, Test town\r\nEND:VEVENT\r\n"
        events = item("referee-match", 24)
        if request.match_info["name"] == "second":
            events += item("second-match", 48)
        return web.Response(text="BEGIN:VCALENDAR\r\nVERSION:2.0\r\n" + events + "END:VCALENDAR\r\n")
    fake.add_routes(
        [
            web.get("/core/websocket", websocket),
            web.get("/core/api/states/{key}", state),
            web.get("/core/api/history/period/{start}", meter_history),
            web.get("/core/api/states", states),
            web.get("/core/api/services", services),
            web.get("/weather", weather),
            web.get("/calendar/{name}", calendar_feed),
            web.post("/synthetic-google-routes", google_routes),
            web.post("/core/api/services/{domain}/{service}", service),
        ]
    )
    run_directory = create_run("e2e", artifacts_dir)
    stem = run_directory / "fixture"
    print(f"SYNTHETIC run output: {run_directory}", flush=True)
    async with TestServer(fake) as endpoint:
        config = json.loads(Path("configuration.example.json").read_text(encoding="utf-8"))
        config["home_assistant_url"] = str(endpoint.make_url("/api"))
        config["forecast_url"] = "http://127.0.0.1:1/unused-legacy-feed"
        for field in SETTING_FIELDS:
            if field.kind == "entity" and field.required:
                group, key = field.path.split(".")
                config[group][key] = f"{field.domains[0]}.{key}"
        config["measurements"].update(grid_import_kwh="sensor.grid_import_kwh",
                                      grid_export_kwh="sensor.grid_export_kwh", ev_total_kwh="sensor.ev_total_kwh")
        config["token_environment"] = "UNUSED_LEGACY_TOKEN"
        config["allow_remote"] = False
        config["ev_diagnostics"] = {key: f"sensor.{key}" for key in
                                    ("ev_status", "charger_status", "charger_error", "heartbeat", "charge_allowed", "vehicle_charging")}
        if calendar_fixture:
            config["calendars"] = [{"id": name, "label": f"SYNTHETIC {name}",
                                     "url": f"https://calendar.example/{name}",
                                     **({"routing": True} if routing_fixture else {})} for name in ("referee", "second")]
        path = stem.with_suffix(".json")
        path.write_text(json.dumps(config), encoding="utf-8")
        store = Store(stem.with_suffix(".sqlite"))
        # Explicit deterministic one-hour measurement coverage for the constant model.
        for index in range(13):
            store.record_load(LoadSample(issued-timedelta(minutes=5*(12-index)),400))
        original_session = aiohttp.ClientSession

        def local_session(*args, **kwargs):
            kwargs.setdefault("connector", aiohttp.TCPConnector(resolver=VerificationResolver(endpoint.port)))
            return original_session(*args, **kwargs)

        async def local_calendar(url: str) -> bytes:
            assert calendar_fixture and url in ("https://calendar.example/referee", "https://calendar.example/second")
            async with original_session() as session:
                async with session.get(endpoint.make_url("/calendar/" + url.rsplit("/", 1)[-1])) as response:
                    assert response.status == 200
                    return await response.read()

        with patch("energymanager.routing.ROUTES_URL", str(endpoint.make_url("/synthetic-google-routes"))), patch("aiohttp.ClientSession", local_session), patch("energymanager.calendars.fetch_calendar", local_calendar), patch.dict("os.environ", {
            "SUPERVISOR_TOKEN": "synthetic-supervisor-credential"
        }):
            application = configured_application(path, store, addon=True,
                                                  weather_url=str(endpoint.make_url("/weather")))
            if history_fixture:
                from graph_history_fixture import seed_history

                seeded = seed_history(store, issued, application.snapshot.capabilities)
                print(f"SYNTHETIC archived graph fixture: {seeded} records; intentional gaps", flush=True)
            assert application.goals == ()
            assert not application.actuator.enabled
            assert application.ha.url == "http://supervisor/core/api"
            configuration = ConfigurationFile(path, addon=True, mode="configured")
            before = monotonic()
            server_app = create_web(application, configuration=configuration)
            if serve and preview_fault == "progress":
                async def progress_fixture(request: web.Request) -> web.Response:
                    nonlocal active_fault
                    data = await request.json()
                    if type(data.get("available")) is not bool:
                        raise web.HTTPBadRequest(text="SYNTHETIC boolean availability required")
                    active_fault = None if data["available"] else "progress"
                    return web.json_response({"synthetic": True, "available": data["available"]})
                server_app.router.add_post('/synthetic/progress', progress_fixture)
            if serve and feedback_fixture:
                manual_api = {"delay": 0.0, "fail": False}

                @web.middleware
                async def synthetic_manual_api(request: web.Request, handler: Any) -> web.StreamResponse:
                    if request.method == "POST" and request.path == "/api/ev/manual-soc":
                        await asyncio.sleep(float(manual_api["delay"]))
                        if manual_api["fail"]:
                            return web.json_response({"error":"SYNTHETIC manual reference rejection"}, status=503)
                    return await handler(request)

                server_app.middlewares.append(synthetic_manual_api)

                async def feedback_preview(request: web.Request) -> web.Response:
                    nonlocal active_fault
                    data = await request.json()
                    action = data.get("action")
                    if action == "manual_api":
                        delay = data.get("delay", 0)
                        if type(delay) not in (float, int) or not 0 <= delay <= 10 or type(data.get("fail")) is not bool:
                            raise web.HTTPBadRequest(text="SYNTHETIC manual API delay/failure required")
                        manual_api.update(delay=float(delay), fail=data["fail"])
                    elif action == "problem":
                        # Explicitly synthetic prior delivery/grace history, for UI
                        # previews only. Deterministic detector tests prove its maths.
                        feedback = application.ev_progress.feedback
                        feedback.state.update(delivery_kwh=application.snapshot.capabilities.ev_capacity_kwh*.03,
                            threshold_at=(application.now()-timedelta(seconds=901)).isoformat())
                        feedback.save()
                    elif action == "recover":
                        value = data.get("soc_percent")
                        if type(value) not in (int,float) or not 0 <= value <= 100:
                            raise web.HTTPBadRequest(text="SYNTHETIC SoC required")
                        values["ev_soc"] = (value,"%")
                    elif action == "counter" and type(data.get("available")) is bool:
                        active_fault = None if data["available"] else "progress"
                    elif action == "connect" and type(data.get("connected")) is bool:
                        values["connected"] = ("on" if data["connected"] else "off",None)
                    elif action == "complete":
                        manual = application.ev_progress.feedback.state.get("manual",{})
                        if not manual.get("enabled"):
                            raise web.HTTPBadRequest(text="Confirm a SYNTHETIC manual reference first")
                        remaining = max(0,manual["quantity_kwh"]-manual["delivered_kwh"])
                        values["ev_total_kwh"] = (values["ev_total_kwh"][0]+remaining/manual["efficiency"]*1000,"Wh")
                    else:
                        raise web.HTTPBadRequest(text="Unknown SYNTHETIC feedback fixture action")
                    return web.json_response({"synthetic":True,"action":action})
                server_app.router.add_post('/synthetic/feedback', feedback_preview)
            if routing_fixture:
                application.journeys = Journeys(application, router=RefereeJourneyRouter(
                    GoogleRoutesClient("synthetic-routing-key", allow_requests=True)))
            async with TestClient(TestServer(server_app, port=port if serve else None)) as client:
                # Cancel an actual full-horizon HiGHS solve through the public button API.
                async with asyncio.timeout(30):
                    while (application.planning_activity.get("state") != "calculating"
                           or application.planning_activity.get("stage") == "inputs"
                           or routing_fixture and (len(application.journeys.requests) != 2
                                                       or application.journeys.needs_attention)):
                        await asyncio.sleep(.05)
                cancelled_request = application.planning_request_id
                cancelled_pid = application.worker.process.pid
                for _ in range(2):
                    response = await client.post("/api/replan", json={}, headers={"X-EnergyManager": "1"})
                    assert response.status == 202
                    replacement = (await response.json())["planning_activity"]["request_id"]
                    assert replacement != cancelled_request
                # Let the replacement use the same whole-request budget as the
                # shipped configuration. Application admission still enforces it.
                deadline = monotonic() + application.policy.planning_budget_seconds + 5
                while monotonic() < deadline and (
                        application.accepted is None or routing_fixture and (
                            application.accepted["revision"] != application.revision
                            or application.journeys.needs_attention)):
                    await asyncio.sleep(0.2)
                assert application.accepted is not None, (application.status, application.error)
                energy = await (await client.get("/api/daily-energy")).json()
                assert abs(energy["kwh"]["import"] - 2.5) < 1e-9
                assert abs(energy["kwh"]["export"] - .75) < 1e-9
                assert not energy["channels"]["import"]["partial"]
                response = await client.get("/api/state")
                assert response.status == 200, await response.text()
                current = await response.json()
                assert current["observation"]["ev_state_known"]
                assert current["observation"]["ev_progress"]["usable"]
                assert current["observation"]["ev_progress"]["entity_id"] == "sensor.ev_total_kwh"
                assert current["plan_authority"] == {"ev": True, "ess": True, "conditional": True}
                assert isinstance(current["display_issues"], list)
                assert current["planning_activity"]["request_id"] == replacement
                assert current["planning_activity"]["state"] == "ready"
                from multiprocessing import active_children
                assert cancelled_pid not in {child.pid for child in active_children()}
                # A full routed solve can outlive the recent-event display window.
                cancelled = store.connection.execute(
                    "SELECT 1 FROM events WHERE kind='planning_cancelled' "
                    "AND json_extract(body,'$.request_id')=? LIMIT 1", (cancelled_request,)).fetchone()
                assert cancelled is not None
                if calendar_fixture:
                    assert len([goal for goal in current["goals"] if goal.get("calendar")]) == 2
                    assert len(current["calendars"]) == 2 and not any(item["error"] for item in current["calendars"])
                    assert all(goal["distance_km"] == (89 if routing_fixture else 50) for goal in current["goals"])
                    if routing_fixture:
                        assert len(route_queries) == 6
                        assert all(item["state"] == "resolved" for item in current["routes"]["items"])
                assert current["accepted"]["valid"] and current["provenance"].startswith("SYNTHETIC")
                assert abs(current["observation"]["house_kw"] - 0.4) < 1e-9
                assert current["observation"]["ev_phase_source"] == "goe_selector"
                assert current["observation"]["ev_phase_known"]
                assert current["observation"]["ev_state_known"]
                assert len(weather_queries) == 4
                assert all(q["models"] == "knmi_seamless" and q["forecast_days"] == "9" for q in weather_queries)
                assert current["forecast_status"]["load_stage"] == "measured constant"
                assert current["forecast_status"]["load_samples"] >= 1
                assert current["forecast_status"]["weather_error"] is None
                assert application.forecast_data["intervals"][0]["pv_ac_kw"] > 0
                assert application.forecast_data["intervals"][0]["pv_dc_kw"] > 0
                vehicle = current["charger"]["vehicle_charging"]
                assert vehicle["configured"] and vehicle["state"] == "IN_PROGRESS"
                assert vehicle["vehicle_observed_at"] is None and vehicle["attributes"]["chargingStatus"] == "IN_PROGRESS"
                assert datetime.fromisoformat(vehicle["reported_at"]) == issued - timedelta(hours=3)
                assert not calls  # Startup and planning do not enable hardware.
                baseline_control_max = max(application.response_seconds, default=0)
                baseline_ticks = len(application.response_seconds)
                headers = {"X-EnergyManager": "1"}
                response = await client.post("/api/control", json={"enabled": True}, headers=headers)
                assert response.status == 200, await response.text()
                await asyncio.sleep(0.05)
                assert application.actuator.enabled
                assert calls and any(call.get("entity_id") == "number.ess_setpoint" for call in calls)
                response = await client.post("/api/control", json={"enabled": False}, headers=headers)
                assert response.status == 200
                assert not application.actuator.enabled
                assert calls[-2]["entity_id"] == "select.force" and calls[-2]["option"] == "1"
                assert calls[-1]["entity_id"] == "number.ess_setpoint" and calls[-1]["value"] == 0
                stop_deadline = monotonic() + 20
                while application.actuator.goe_control.disabled_stop_at is not None and monotonic() < stop_deadline:
                    await asyncio.sleep(.05)
                assert application.actuator.goe_control.disabled_stop_at is None
                assert application.ev_faults.current is None
                # Observe a completed tick after switching; zero samples must not imply zero latency.
                async with asyncio.timeout(10):
                    while len(application.response_seconds) == baseline_ticks:
                        await asyncio.sleep(0.05)
                application.notifications = Notifications(store, application.ha,
                    NotificationTarget("notify.mobile_app_verification_phone", "action"))
                await application.notifications.inform("verification-only", {"message": "SYNTHETIC local test only"})
                assert calls[-1]["domain"] == "notify"
                assert application.store.decisions()[0]["disposition"] == "accepted"
                decision = store.decision(application.accepted["id"])
                assert decision is not None
                accepted = decision["result"]
                frozen = Snapshot.from_dict(accepted.get("effective_snapshot") or decision["snapshot"])
                assert accepted["valid"] and accepted["admission"]["passed"]
                assert accepted["admission"]["input_digest"] == frozen.digest
                assert accepted["intervals"] == (accepted.get("effective_snapshot") or decision["snapshot"])["intervals"]
                assert accepted["planning_route"] == "v5_ordinary"
                assert accepted["planning_model"] == "v5_joint"
                assert not validate(frozen, accepted["flows"], accepted.get("service"), joint_routes=True, exact_ev=True)
                assert "adoption_snapshot" not in accepted and "publication_repair" not in accepted
                # Reconcile a cloned synthetic archive without starting an input, solver or actuator task.
                recovery_store = Store(stem.with_name(stem.name + "-recovery").with_suffix(".sqlite"))
                try:
                    store.connection.backup(recovery_store.connection)
                    recovery_store.put("hardware_control_enabled", True)
                    recovered = configured_application(path, recovery_store, addon=True, weather_url=str(endpoint.make_url("/weather")))
                    recovered.hardware = HardwareControl(recovered, ConfigurationFile(path, addon=True, mode="configured"))
                    recovered.observation = application.observation
                    recovered.actuator.charger = application.actuator.charger
                    recovered.actuator.goe_control.readings = application.actuator.charger
                    recovered.actuator.enabled = True
                    recovered.policy = replace(recovered.policy, control_enabled=True)
                    recovered.controller.p = recovered.policy
                    before_recovery = monotonic()
                    calls_before_recovery = len(calls)
                    assert recovered.plan_recovery.attempt(), recovered.plan_recovery.view()
                    recovery_seconds = monotonic() - before_recovery
                    assert recovered.ev_valid and recovered.ess_valid
                    assert recovered.accepted == accepted and recovered.worker is None
                    assert len(calls) == calls_before_recovery
                finally:
                    recovery_store.close()
                for session in accepted["sessions"]:
                    if session["resource"] != "ev":
                        continue
                    allocation = session["energy_attribution"]
                    assigned = sum(row["energy_kwh"] for row in allocation["driving"])
                    assert abs(assigned + allocation["stored_kwh"] + allocation["unresolved_kwh"]
                               - session["energy_kwh"]) < 2e-5
                    named = {row["goal_id"] for kind in ("driving", "targets") for row in allocation[kind]}
                    assert set(session["goal_ids"]) == named
                report = {
                    "version": current["version"],
                    "startup_recovery_seconds": recovery_seconds,
                    "provenance": current["provenance"],
                    "accepted_seconds": current["planning_activity"]["elapsed_seconds"],
                    "fixture_seconds": monotonic() - before,
                    "intervals": len(current["accepted"]["intervals"]),
                    "planning_route": accepted["planning_route"],
                    "planning_budget_seconds": application.policy.planning_budget_seconds,
                    "control_max_seconds": max(application.response_seconds, default=0),
                    "baseline_control_max_seconds": baseline_control_max,
                    "switch_control_max_seconds": max(application.response_seconds[baseline_ticks:], default=0),
                    "switch_control_ticks": len(application.response_seconds) - baseline_ticks,
                    "fake_service_calls": len(calls),
                    "calendar_imports": len([goal for goal in current["goals"] if goal.get("calendar")]),
                    "calendar_fixture": calendar_fixture,
                    "routing_fixture": routing_fixture,
                    "synthetic_route_queries": len(route_queries),
                    "initial_ev_soc_percent": values["ev_soc"][0],
                    "weather_queries": weather_queries,
                    "forecast_status": current["forecast_status"],
                    "result": "passed",
                    "normalization": asdict(application.ha.options),
                    "checks": [
                        "configured JSON and authenticated Supervisor WebSocket subscription",
                        "no hardware calls before the Overview switch; immediate enable and stop/clear on disable",
                        "phone notification action delivered only to local fake HA",
                        "built-in Open-Meteo pipeline with four original planes and correction tables",
                        "persisted measured household baseline; no prepared forecast endpoint",
                        "separate P1 powers, kW quarter demand and go-e selector readback",
                        "daily import/export use synthetic cumulative P1 counters and midnight HA history",
                        "the initial state has three-hour-old HA metadata; current push deltas drive updates",
                        "go-e numeric states, advancing seconds heartbeat and current/force/phase readbacks on fake HA",
                        "configured optional vehicle status and bounded attributes from fake HA; vehicle measurement age remains unknown",
                        "hardware-off stop confirmed by new device and zero-power observations before injecting preview faults",
                        "spawned real full-horizon HiGHS plan",
                    "genuine mapped fake go-e total-energy progress remains usable; EV goals are not bypassed as unknown",
                        "manual replan cancels and reaps real HiGHS; only the latest replacement is adopted",
                        "frozen-snapshot validation with separate current admission evidence",
                        "independent guarded calls to local fake only",
                        "API state",
                        "persisted input checksum and accepted result",
                        "named EV-session contributions conserve delivered energy",
                        "cloned accepted archive regains authority with no solver, provider or actuator call",
                    ],
                }
                (run_directory / "offline-e2e.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
                print(json.dumps(report, indent=2), flush=True)
                if serve:
                    if deadline_margin_fixture:
                        if application.planning:
                            application.planning.cancel()
                            await asyncio.gather(application.planning, return_exceptions=True)
                        goal = Goal("synthetic-margin", "SYNTHETIC PV margin display fixture",
                                    application.now() + timedelta(days=1), 100)
                        application.goals = (*application.goals, goal)
                        application.deadline_warnings.update({"deadline_guard": {
                            "status": "margin_shortfall", "scope": {
                                "goal_id": goal.id, "revision": goal.revision, "title": goal.title,
                                "deadline": goal.deadline.isoformat(),
                                "target_kwh": goal.target(application.snapshot.capabilities, application.policy)}}})
                    if planner_failure_fixture:
                        # Freeze only the background planner so an accepted refresh
                        # cannot clear this explicitly labelled attention preview.
                        if application.planning:
                            application.planning.cancel()
                            await asyncio.gather(application.planning, return_exceptions=True)
                        rejected = {
                            "id": "synthetic-planner-rejection", "valid": False, "status": "publication_rejected",
                            "reason": "SYNTHETIC measured-state peak rejection; diagnostic display fixture only",
                            "publication_errors": ["SYNTHETIC quarter-hour import 5532 W exceeds 5490 W allowance"],
                            "seconds": 12.5, "summary": {},
                            "stages": [{"name": "required_reference", "status": "Time limit reached",
                                        "feasible": False, "seconds": 12.0}],
                        }
                        store.record(application.build_snapshot(), rejected, "rejected")
                        await application.reject_plan(rejected, rejected["publication_errors"])
                        await application.reject_plan(rejected, rejected["publication_errors"])
                        application.status, application.error = "publication_rejected", rejected["publication_errors"][0]
                    if profiles_fixture:
                        profiles = application.appliance_profiles
                        for machine in ("dishwasher", "washing_machine"):
                            profiles.configure({"revision": profiles.settings["revision"], "machine": machine,
                                "entity_id": f"sensor.synthetic_{machine}", "start_threshold_w": 10,
                                "idle_timeout_minutes": 15})
                        beginning = application.now() - timedelta(hours=3)
                        with patch.object(application, "now", return_value=beginning):
                            washer = profiles.arm({"machine": "washing_machine", "program": "whites_60",
                                "notes": "SYNTHETIC short legacy washer fixture; not an installation cycle"})
                        for seconds, power in ((0, 0), (5, 1800), (10, 80), (15, 0)):
                            profiles.ingest(washer["id"], beginning+timedelta(seconds=seconds), power)
                        with patch.object(application, "now", return_value=beginning+timedelta(seconds=15)):
                            profiles.finish(washer["id"])
                            profiles.accept(washer["id"], {"revision": profiles.settings["revision"], "reviewed": True})
                        for cycle in range(4):
                            with patch.object(application, "now", return_value=beginning):
                                recording = profiles.arm({"machine": "dishwasher", "program": "eco",
                                    "notes": f"SYNTHETIC reviewed example {cycle + 1}; not installation data"})
                            for seconds in range(0, 5400, 5):
                                power = 0 if seconds == 0 or seconds >= (3900 if cycle == 1 else 4200) else (
                                    2100 if seconds < 600 or 2600 < seconds < 3000 else 80)
                                if cycle == 3 and seconds == 1200:
                                    power = None
                                profiles.ingest(recording["id"], beginning + timedelta(seconds=seconds), power)
                            if cycle < 2:
                                profiles.accept(recording["id"], {"revision": profiles.settings["revision"], "reviewed": True})
                        profiles.configure_bosch({"revision": profiles.settings["revision"], "entities": bosch_entities})
                        with store.connection:
                            for index in range(13):
                                store.connection.execute("INSERT INTO background_samples VALUES (?,?,?,?,?,?)",(
                                    (issued-timedelta(minutes=5*(12-index))).timestamp(),400,0,400,
                                    "sensor.synthetic_dishwasher","SYNTHETIC matched idle measurements"))
                        profiles._persist_settings({**profiles.settings, "bosch_programs": {
                            "synthetic_eco_50": "synthetic_eco_50", "synthetic_intensive_70": "synthetic_intensive_70"}})
                        for cycle in range(2):
                            with patch.object(application, "now", return_value=beginning):
                                identity = profiles.begin_automatic("synthetic_eco_50", observed_start=True)
                            for seconds in range(0, 65, 5):
                                profiles.ingest(identity, beginning + timedelta(seconds=seconds), 1800 if seconds < 20 else 100)
                            with patch.object(application, "now", return_value=beginning + timedelta(seconds=60)):
                                profiles.end_automatic(identity, None)
                            if cycle == 0:
                                profiles.accept(identity, {"revision": profiles.settings["revision"], "reviewed": True})
                    if ev_fault_fixture:
                        from energymanager.control import Command

                        detected = application.now()
                        incident_command = Command(application.revision, None, detected, 1.38, 0, 1, 6, 4,
                                                   "SYNTHETIC EV non-delivery fixture")
                        for seconds in range(300, 0, -5):
                            at = detected - timedelta(seconds=seconds)
                            body = {"at": at.isoformat(), "provenance": "SYNTHETIC EV incident fixture",
                                    "entities": {"sensor.ev_kw": {"state": "0", "unit": "kW"},
                                                 "select.force": {"state": "2"}}}
                            with store.connection:
                                store.connection.execute("INSERT INTO events(at,kind,body) VALUES (?,'ev_diagnostics',?)",
                                                         (at.isoformat(), json.dumps(body)))
                        application.ev_faults.capture(incident_command, application.observation,
                                                      detected - timedelta(seconds=90))
                        application.ev_faults.unresolved("SYNTHETIC verification incident; no real device fault")
                    active_fault = preview_fault
                    print(f"SYNTHETIC forecast verification preview: http://127.0.0.1:{port}/", flush=True)
                    await asyncio.Event().wait()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--artifacts-dir", type=Path, help="External parent for the unique synthetic run directory")
    parser.add_argument("--port", type=int, default=8102, help="Local synthetic preview port")
    parser.add_argument("--serve", action="store_true", help="Keep synthetic verification UI on localhost:8102")
    parser.add_argument("--profiles-fixture", action="store_true",
                        help="Seed labelled synthetic appliance recordings and fake power sensors; requires --serve")
    parser.add_argument("--history-fixture", action="store_true",
                        help="Seed explicitly SYNTHETIC old graph measurements, including gaps")
    parser.add_argument("--calendar-fixture", action="store_true",
                        help="Sync two SYNTHETIC calendar feeds served only by the local fake endpoint")
    parser.add_argument("--routing-fixture", action="store_true",
                        help="Route two calendar journeys through a local fake Google endpoint")
    parser.add_argument("--ev-fault-fixture", action="store_true",
                        help="Show a SYNTHETIC unresolved EV incident and five-minute diagnostic trace")
    parser.add_argument("--planner-failure-fixture", action="store_true",
                        help="Record a SYNTHETIC rejected decision for diagnostic/export UI checks")
    parser.add_argument("--deadline-margin-fixture", action="store_true",
                        help="Show a SYNTHETIC deadline-margin warning; display evidence only, requires --serve")
    parser.add_argument("--feedback-fixture", action="store_true",
                        help="Enable local-only SYNTHETIC vehicle feedback/manual-reference preview controls")
    parser.add_argument("--input-fault", choices=("quarter", "stale", "unavailable", "read_failure", "charger", "progress"),
                        help="Inject old metadata, unavailability or HA read failure after local verification")
    arguments = parser.parse_args()
    if arguments.feedback_fixture and not arguments.serve:
        parser.error("--feedback-fixture requires --serve")
    if arguments.profiles_fixture and not arguments.serve:
        parser.error("--profiles-fixture requires --serve")
    if arguments.input_fault and not arguments.serve:
        parser.error("--input-fault requires --serve")
    if arguments.ev_fault_fixture and not arguments.serve:
        parser.error("--ev-fault-fixture requires --serve")
    if arguments.planner_failure_fixture and not arguments.serve:
        parser.error("--planner-failure-fixture requires --serve")
    if arguments.deadline_margin_fixture and not arguments.serve:
        parser.error("--deadline-margin-fixture requires --serve")
    asyncio.run(run(serve=arguments.serve, preview_fault=arguments.input_fault,
                    history_fixture=arguments.history_fixture,
                    calendar_fixture=arguments.calendar_fixture or arguments.routing_fixture,
                    routing_fixture=arguments.routing_fixture,
                    ev_fault_fixture=arguments.ev_fault_fixture,
                    planner_failure_fixture=arguments.planner_failure_fixture,
                    profiles_fixture=arguments.profiles_fixture, deadline_margin_fixture=arguments.deadline_margin_fixture,
                    feedback_fixture=arguments.feedback_fixture, port=arguments.port,
                    artifacts_dir=arguments.artifacts_dir))
