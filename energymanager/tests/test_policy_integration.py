from dataclasses import replace
from datetime import timedelta

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from energymanager.adapters import HomeAssistantAdapter
from energymanager.control import Command, GuardedActuator
from energymanager.forecasts import demo_snapshot
from energymanager.service import Application
from energymanager.store import Store
from energymanager.web import create_web
from test_first_slice import tiny


async def test_ha_measurements_and_actuator_calls_against_local_http_server():
    from test_goe import ChargerFixture

    f = ChargerFixture()
    s = demo_snapshot(start=f.at, hours=1, goals=())
    calls = []
    vals = {
        "ev_soc": (42, "%"),
        "ess_soc": (50, "%"),
        "connected": ("on", None),
        "house_kw": (420, "W"),
        "pv_ac_kw": (2000, "W"),
        "pv_dc_kw": (1.5, "kW"),
        "ev_kw": (0, "kW"),
        "ess_kw": (0, "kW"),
        "quarter_import_kwh": (0.1, "kWh"),
        "monthly_peak_kw": (2.5, "kW"),
        "ev_phases": (1, None),
    }

    async def state(request):
        value, unit = vals[request.match_info["key"]]
        return web.json_response(
            {
                "state": str(value),
                "attributes": {"unit_of_measurement": unit},
                "last_updated": s.observation.at.isoformat(),
            }
        )

    async def service(request):
        calls.append(await request.json())
        return web.json_response([])

    fake = web.Application()
    fake.add_routes([web.get("/states/{key}", state), web.post("/services/{domain}/{service}", service)])
    async with TestServer(fake) as server:
        async with HomeAssistantAdapter(
            str(server.make_url("")).rstrip("/"), {key: key for key in vals}
        ) as adapter:
            observation = await adapter.observe(s.capabilities, at=s.observation.at)
            assert observation.house_kw == pytest.approx(0.42)
            f.set("current", 8)
            f.set("force", 0)
            f.refresh(0)
            actuator = GuardedActuator(
                adapter,
                {
                    "force": "fake.force",
                    "phase": "fake.phase",
                    "current": "fake.current",
                    "ess_setpoint": "fake.ess",
                },
                s.capabilities,
                enabled=True, charger=f.readings,
            )
            command = Command(1, "fake-plan", observation.at, 1.38, -0.5, 1, 6, 4, "local verification")
            await actuator.apply(command, 1, observation)
            assert calls == [
                {"entity_id": "fake.ess", "value": 500},
                {"entity_id": "fake.force", "option": "1"},
            ]
            calls.clear()
            f.set("force", 1)
            f.refresh(5)
            await actuator.apply(replace(command, at=f.at), 1, replace(observation, at=f.at))
            assert calls == [{"entity_id": "fake.ess", "value": 500}, {"entity_id": "fake.current", "value": 6}]
            calls.clear()
            f.set("current", 6)
            f.refresh(5)
            await actuator.apply(replace(command, at=f.at), 1, replace(observation, at=f.at))
            assert calls == [{"entity_id": "fake.ess", "value": 500}, {"entity_id": "fake.force", "option": "2"}]
            vals["ev_soc"] = ("unavailable", "%")
            unknown = await adapter.observe(s.capabilities, at=s.observation.at)
            assert not unknown.ev_state_known
            assert (
                unknown.ev_kwh == observation.ev_kwh
            )  # explicitly labelled last-known, never current evidence
            assert unknown.ess_grid_kwh==0.
            from energymanager.control import FastControl

            command = FastControl(s.capabilities, s.policy).tick(unknown, unknown.at, None, 2)
            assert command.ev_kw == 0
            assert command.ess_kw == 0  # Fresh shared power does not grant an ESS allowance.


async def test_goal_edit_approval_delete_round_trip_api_and_same_origin(tmp_path):
    s = tiny(hours=2)
    s = replace(s, policy=replace(s.policy, planning_budget_seconds=2))
    application = Application(Store(tmp_path / "api.sqlite"), snapshot=s, policy=s.policy, demo=False)
    async with TestClient(TestServer(create_web(application))) as client:
        headers = {"X-EnergyManager": "1"}
        response = await client.post(
            "/api/goals",
            json={
                "title": "API goal",
                "deadline": (s.observation.at + timedelta(hours=1)).isoformat(),
                "target_soc_percent": 60,
            },
            headers=headers,
        )
        # Frozen fixture clock uses real time when demo=False; choose a future goal for API validation.
        if response.status == 400:
            from datetime import UTC, datetime

            response = await client.post(
                "/api/goals",
                json={
                    "title": "API goal",
                    "deadline": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
                    "target_soc_percent": 60,
                },
                headers=headers,
            )
        assert response.status == 201, await response.text()
        goal = await response.json()
        response = await client.post(
            f"/api/goals/{goal['id']}/approval",
            json={"state": "granted", "peak_kw": 6, "revision": goal["revision"]},
            headers=headers,
        )
        assert response.status == 400  # no scoped offer
        response = await client.get("/api/state")
        assert (await response.json())["goals"][0]["approval_state"] == "none"
        response = await client.post(
            "/api/replan", json={}, headers={**headers, "Origin": "http://evil.invalid"}
        )
        assert response.status == 403
        response = await client.delete(f"/api/goals/{goal['id']}", json={}, headers=headers)
        assert response.status == 200
        assert application.goals == ()
