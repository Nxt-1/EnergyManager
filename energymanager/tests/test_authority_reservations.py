from dataclasses import replace
from datetime import timedelta


from energymanager.control import Command, GuardedActuator
from energymanager.service import Application
from energymanager.store import Store
from test_first_slice import tiny


def ess_permission_case():
    s = tiny(hours=0.5, ev=50, house=3.8, planning_budget_seconds=15)
    # Only five minutes remain in the current quarter; its ten-minute prefix is real input.
    at = s.observation.at + timedelta(minutes=10)
    intervals = tuple(
        replace(i, house_kw=5 if i.start >= s.observation.at + timedelta(minutes=15) else 3.8)
        for i in s.intervals
        if i.end > at
    )
    return replace(
        s,
        observation=replace(s.observation, at=at, house_kw=3.8, quarter_import_kwh=3.8 / 6),
        intervals=intervals,
    )


async def test_revocation_between_service_writes_blocks_force_start_and_phase_cancel_recovers():
    s = tiny()
    generation = 1

    class Client:
        def __init__(self):
            self.calls = []

        async def service(self, domain, service, data):
            nonlocal generation
            self.calls.append(data)
            if data["entity_id"] == "current":
                generation = 2

    client = Client()
    actuator = GuardedActuator(
        client,
        {k: k for k in ("force", "phase", "current", "ess_setpoint")},
        s.capabilities,
        True,
        generation=lambda: generation,
    )
    command = Command(1, "plan", s.observation.at, 1.38, 0, 1, 6, 4, "test")
    await actuator.apply(command, 1, s.observation)
    assert not any(c.get("option") == "2" for c in client.calls)
    generation = 3
    stopped = replace(command, generation=3, phases=3, current_a=0, ev_kw=0)
    await actuator.apply(stopped, 3, s.observation)
    assert actuator.target_phase == 3
    await actuator.apply(replace(command, generation=3), 3, s.observation)
    assert actuator.target_phase is None
    assert actuator.phase == 1


async def test_rejecting_a_proposed_extension_preserves_an_existing_grant(tmp_path):
    from contextlib import closing
    s=tiny(hours=2)
    with closing(Store(tmp_path/"reject.sqlite")) as store:
        app=Application(store,snapshot=s)
        for limit,state in [(5,"granted"),(6,"rejected")]:
            offer=dict(id=str(limit),members=["ev"],state="review",limit_kw=limit,expiry=s.intervals[-1].end.isoformat())
            await app.publish_choices(s,dict(proposal=offer,id=str(limit)))
            app.approve(str(limit),state,limit,app.revision)
        answer=store.get("v6.answer")
        assert answer["state"]=="rejected" and answer["limit_kw"]==6
        assert answer["grant"]["limit_kw"]==5
        assert not app.accepted
