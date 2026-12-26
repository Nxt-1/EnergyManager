"""Event-loop owner of state, isolated planning, approval revisions and atomic adoption."""

from __future__ import annotations

import asyncio
import math
import sqlite3
from hashlib import sha256
import aiohttp
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from time import monotonic
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

from . import __version__
from .diagnostics import safe_content
from .control import Actuator, Command, FakeActuator, FastControl, GuardedActuator, required_ev_open
from .adapters import ForecastSource, HomeAssistantAdapter, JsonForecastAdapter
from .domain import Goal, Observation, Policy, Snapshot, daily_goals, instant, json_data
from .v6.handover import acknowledged, remaining_waveform, possible_ev
from .publication import admit, check_execution_context
from .ess_history import StrategyHistory
from .ev_progress import EVProgress, progress_warning
from .required_work import capture_required_work, close_required_work, credit_required_work
from .execution import freeze_execution
from .ev_timing import RESTART_SETTLE_SECONDS
from .demo_plant import DemoPlant
from .forecasts import demo_snapshot
from .store import StorageUnavailable, Store, encode
from .notifications import Notifications
from .measured_peaks import MeasuredPeaks
from .v6.capture import measurements
from .v6.decisions import compatible
from .v6.archive import pack
from .worker import PlanningOverrun, WorkerExited
from .hardware import HardwareControl
from .trip_calendar import TripCalendar
from .ev_faults import EVFaults
from .ev_learning import EVLearning
from .daily_estimates import DailyEstimates
from .plan_recovery import PlanRecovery
from .planner import Planner
from .live_peak import DirectPeak, start_fits
from .measurements import HousePowerMismatch
from .live_inputs import Reading
from .graph_history import graph_sources, graph_values
from .replanning import ReplanningEvidence
from .appliance_profiles import ApplianceProfiles
from .appliance_runs import ApplianceRuns
from .forecast_service import InstallationForecast


class QuarterMeterPending(Exception):
    """The live quarter counter cannot yet be used for this request."""


class Application:
    def __init__(
        self,
        store: Store,
        *,
        policy: Policy | None = None,
        snapshot: Snapshot | None = None,
        demo: bool = True,
        ha: HomeAssistantAdapter | None = None,
        forecast: ForecastSource | None = None,
    ) -> None:
        self.store, self.demo = store, demo
        self.archive_meters: dict[str, str] = {}
        self.ess_history = StrategyHistory(store)
        self.ha, self.forecast = ha, forecast
        self.forecast_data: dict[str, Any] | None = None
        self.input_task: asyncio.Task[None] | None = None
        self.forecast_task: asyncio.Task[None] | None = None
        self.learning_task: asyncio.Task[None] | None = None
        self.ev_learning: EVLearning | None = None
        self.ev_learning_task: asyncio.Task[None] | None = None
        self.control_changed = asyncio.Event()
        self.control_inputs_pending = False
        self.forecast_inputs_ready = asyncio.Event()
        self.dispatch_tasks: dict[str, asyncio.Task[None]] = {}
        self.dispatch_pending: dict[str, tuple[Command, Observation]] = {}
        self.dispatch_active: dict[str, tuple[Command, Observation]] = {}
        self.feedback_notifications: asyncio.Task[None] | None = None
        self.policy = policy or Policy()
        self.revision = int(store.get("revision", 1))
        saved_goals = store.get("goals")
        self.goals = tuple(Goal.from_dict(g) for g in saved_goals or [])
        self.snapshot = snapshot or demo_snapshot(
            policy=self.policy, goals=self.goals if saved_goals is not None else None, revision=self.revision
        )
        if saved_goals is None:
            self.goals = tuple(g for g in self.snapshot.goals if g.kind != "daily")
        self.observation = self.snapshot.observation
        self.ev_progress = EVProgress(store)
        self.required_work_reference: dict[str, Any] | None = store.get("ev_required_work")
        self.demo_season = "winter" if "winter" in self.snapshot.forecast_id else "mixed"
        self.demo_plant = DemoPlant(self.snapshot)
        self.current_command: Command | None = None
        self.ev_phase_request: tuple[int, int, int] | None = None
        self.pending_decision:dict[str,Any]=store.get("v6.pending") or {}
        if self.pending_decision:
            self.pending_decision=dict(self.pending_decision,withdrawn=True,prior=None)  # await fresh restart evidence
        self.accepted: dict[str, Any] | None = store.get("accepted")
        self.plan_accepted_at: str | None = None
        if self.accepted and self.accepted.get("format")!=6:
            self.accepted=None
        self.ev_valid = False  # Restart must reconcile measured state before using recorded commands.
        self.ess_valid = False
        self.conditional_valid = False
        self.live_residual: tuple[str,dict[str,Any]] | None = None
        self.grant_revision: int | None = None
        self.revoked_members: set[str] = set()
        self.protective_tasks: set[asyncio.Task[None]] = set()
        self.status = "starting"
        self.error: str | None = None
        self.controller = FastControl(self.snapshot.capabilities, self.snapshot.policy, store.get("ev_task"))
        delivery=store.get("v6.delivery",{})
        self.controller.ess_delivery.restore(delivery.get("ess",{}))
        self.controller.ess_export_delivery.restore(delivery.get("export",{}))
        self.saved_ev_task = json_data(self.controller.ev_task)
        reserve_use = store.get("ess_reserve_used_at")
        self.saved_reserve_used_at = reserve_use
        self.controller.ess_reserve.used_at = instant(reserve_use) if reserve_use else None
        self.actuator: Actuator = FakeActuator()
        self.engine = Planner()
        self.worker = self.engine.runtime.worker
        self.explanation: asyncio.Task[None]|None = None
        self.active_calculation: asyncio.Task[dict[str, Any]] | None = None
        self.calculating_revision: int | None = None
        self.planning_request_id = uuid4().hex
        self.planning_failure: dict[str, Any] | None = store.get("planning_failure")
        self.planning_activity: dict[str, Any] = {"state": "idle", "request_id": self.planning_request_id}
        self.planning: asyncio.Task[None] | None = None
        self.control_task: asyncio.Task[None] | None = None
        self.requested = asyncio.Event()
        self.shutdown = False
        self.last_command: dict[str, Any] | None = None
        self.response_seconds: list[float] = []
        self.observed: list[dict[str, Any]] = store.get("observed", [])
        self.started = monotonic()
        self.demo_origin = self.observation.at
        self.control_replan_key: tuple[str | None, str] | None = None
        self.replanning = ReplanningEvidence()
        self.run_correction: tuple[tuple[str, str], ReplanningEvidence] | None = None
        self.notifications = Notifications(store)
        self.measured_peaks = MeasuredPeaks(self)
        self.hardware: HardwareControl | None = None
        self.configuration_error: str | None = None
        self.trips = TripCalendar(self)
        self.ev_faults: EVFaults | None = None
        self.daily_estimates = DailyEstimates(self)
        self.last_live_sample: datetime | None = None
        self.last_live_values: dict[str, Any] | None = None
        self.last_ev_sample: datetime | None = None
        self.ev_inputs_changed = True
        self.input_appliance_revision: int | None = None
        self.plan_recovery = PlanRecovery(self)
        self.appliance_profiles = ApplianceProfiles(self)
        self.appliance_runs = ApplianceRuns(self)
        if isinstance(self.forecast, InstallationForecast):
            self.forecast.background.bosch = self.appliance_profiles.bosch

    def now(self) -> datetime:
        return (
            self.demo_origin + timedelta(seconds=monotonic() - self.started)
            if self.demo
            else datetime.now(UTC)
        )

    @property
    def live_ha(self) -> HomeAssistantAdapter | None:
        return self.ha if isinstance(self.ha, HomeAssistantAdapter) and self.ha.subscribed else None

    async def start(self) -> None:
        self.trips.start()
        self.daily_estimates.start()
        if self.hardware:
            self.hardware.start()
        self.control_task = asyncio.create_task(self.control_loop())
        self.feedback_notifications = asyncio.create_task(self.feedback_notification_loop())
        self.planning = asyncio.create_task(self.planning_loop())
        if isinstance(self.ha, HomeAssistantAdapter):
            await self.ha.__aenter__()
            self.ha.subscribed = True
            self.observation = replace(self.observation, quality="unknown")
            self.configure_input_entities()
            self.plan_recovery.start_archive_read()
            self.input_task = asyncio.create_task(self.input_loop())
            if self.forecast:
                self.forecast_task = asyncio.create_task(self.forecast_loop())
            if isinstance(self.forecast, InstallationForecast):
                self.learning_task = asyncio.create_task(self.learning_loop(self.forecast))
            if self.ev_learning:
                self.ev_learning_task = asyncio.create_task(self.ev_learning.run())
        elif not self.configuration_error:
            self.request_plan("startup")
        if self.ev_faults:
            self.ev_faults.start()
        self.appliance_profiles.start()
        self.measured_peaks.start()

    async def close(self) -> None:
        self.shutdown = True
        await self.trips.close()
        await self.measured_peaks.close()
        self.engine.runtime.supersede()
        if self.explanation:
            await asyncio.gather(self.explanation,return_exceptions=True)
        await self.appliance_profiles.close()
        await self.daily_estimates.close()
        if self.ev_faults:
            await self.ev_faults.close()
        if self.hardware:
            await self.hardware.close()
        self.revision += 1
        at = self.now()
        live_tasks = (self.control_task, self.input_task, self.forecast_task,
                      self.learning_task, self.ev_learning_task, self.plan_recovery.archive_task,
                      *self.dispatch_tasks.values())
        for task in live_tasks:
            if task:
                task.cancel()
        await asyncio.gather(
            *(t for t in live_tasks if t),
            return_exceptions=True,
        )
        if not self.demo and self.current_command:
            self.ess_history.record(replace(self.current_command, at=at), {}, False, 0)
        if isinstance(self.actuator, GuardedActuator) and self.actuator.enabled and self.live_ha:
            try:
                await self.actuator.stop(self.revision, at=at)
            except (OSError, RuntimeError) as exc:
                self.store.event("shutdown_dispatch_error", {"reason": str(exc)})
        else:
            await self.actuator.apply(
                Command(self.revision, None, at, 0, 0, self.observation.ev_phases, 0,
                        self.policy.billing_floor_kw, "Application shutdown"),
                self.revision, self.observation,
            )
        for task in (self.planning, self.feedback_notifications, *self.protective_tasks):
            if task:
                task.cancel()
        await asyncio.gather(
            *(t for t in (self.planning, self.feedback_notifications, *self.protective_tasks) if t),
            return_exceptions=True,
        )
        if self.forecast:
            await self.forecast.close()
        if self.ha:
            await self.ha.__aexit__()
        if not self.store.postgres:
            self.store.put("observed", self.observed)
        if self.worker:
            await self.worker.close()

    def invalidate(self, kind: str, *, ev: bool, ess: bool) -> None:
        if ev:
            self.ev_valid = False
        if ess:
            self.ess_valid = False
        self.store.event("invalidation", {"reason": kind, "ev": ev, "ess": ess, "revision": self.revision})

    def changed(self, kind: str, *, ev: bool = False, ess: bool = False) -> None:
        if kind not in ("hardware_control_enabled", "inputs_ready", "goe_current_limits") and (ev or ess):
            self.plan_recovery.cancel("Startup instructions revoked: " + kind)
        # Only removal of work can leave an unrelated proof unchanged.
        # A broader change still requires a fresh certificate.
        plan = self.accepted or {}
        if plan.get("grants") and self.revision in (plan["revision"], self.grant_revision):
            if kind in ("goal_cancelled", "manual_goal_scope_changed", "goals_archived"):
                self.revoked_members.add("ev")
                self.grant_revision = self.revision + 1
            elif kind in ("dishwasher_cancelled", "dishwasher_execution_ended", "dishwasher_completion_observed",
                          "dishwasher_fault"):
                self.revoked_members.add("appliance/" + (plan.get("appliance") or {}).get("id", ""))
                self.grant_revision = self.revision + 1
        self.revision += 1
        self.invalidate(kind, ev=ev, ess=ess)
        self.request_plan(kind)
        self.control_changed.set()
        if (ev or ess) and not self.live_ha:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                pass  # Synchronous goal editing before the service is started.
            else:
                task = loop.create_task(self.protect(kind))
                self.protective_tasks.add(task)
                task.add_done_callback(self.protective_tasks.discard)
        try:
            self.store.put("revision", self.revision)
        except StorageUnavailable as exc:
            self.error = str(exc)

    async def protect(self, reason: str) -> None:
        at = self.now()
        direct, require_direct = self.live_peak_inputs(at)
        command = self.controller.tick(
            self.observation,
            at,
            self.control_plan(at),
            self.revision,
            *self.control_permissions(at),
            direct=direct, require_direct=require_direct, charger=self.charger_at(at),
        )
        command = replace(command, reason=f"Affected instruction revoked: {reason}", required_stop=True)
        if not self.demo:
            self.ess_history.record(command, self.controller.peak_evidence, getattr(self.actuator, "enabled", False),
                                    self.policy.measurement_max_age_seconds)
        self.save_ev_task()
        try:
            await self.actuator.apply(command, self.revision, self.observation)
        except (OSError, RuntimeError) as exc:
            self.store.event("protective_dispatch_error", {"reason": str(exc)})
        if command.generation == self.revision:
            self.current_command = command
            self.last_command = json_data(command)
            self.store.event("protective_command", command)

    def save_ess_reserve(self) -> bool:
        used_at = self.controller.ess_reserve.used_at
        stamp = used_at.isoformat() if used_at else None
        if stamp == self.saved_reserve_used_at or not self.store.save_ess_reserve_use(stamp):
            return False
        self.saved_reserve_used_at = stamp
        return True

    @property
    def ev_faulted(self) -> bool:
        return isinstance(self.actuator, GuardedActuator) and self.actuator.delivery_fault

    def build_snapshot(self) -> Snapshot:
        if self.configuration_error:
            raise ValueError("Complete the highlighted settings")
        ha = self.live_ha
        if ha and (
            not ha.subscription.ready or self.observation.quality != "measured"
        ):
            raise ValueError("Waiting for validated Home Assistant planning inputs")
        if not self.demo and self.forecast and self.forecast_data is None:
            raise ValueError("Configured forecasts are not ready")
        at = self.now()
        if ha and ha.planning_quarter_pending(self.snapshot.capabilities, at, self.observation):
            raise QuarterMeterPending
        if self.forecast_data is not None:
            prepared = JsonForecastAdapter.snapshot(
                self.forecast_data,
                self.observation,
                self.snapshot.capabilities,
                self.policy,
                self.goals,
                self.revision,
                at,
            )
        elif self.demo:
            prepared = demo_snapshot(
                season=self.demo_season,
                start=self.now(),
                goals=self.goals,
                revision=self.revision,
                policy=self.policy,
            )
        else:
            prepared = replace(
                self.snapshot, id=uuid4().hex, revision=self.revision, observation=self.observation
            )
        native_digest=prepared.digest
        prepared = self.planning_evidence().adjusted(prepared)
        if not self.observation.ev_state_known:
            prepared = replace(prepared, intervals=tuple(replace(i, available=False,
                withdrawal_kwh=0.0, ev_state_known=False) for i in prepared.intervals))
        appliance = self.appliance_runs.context()
        if (appliance and isinstance(self.forecast,InstallationForecast)
                and (self.forecast_data is None or self.forecast_data.get("background_meter") != self.forecast.background.meter)):
            raise ValueError("Waiting for a measured dishwasher-separated background forecast")
        prepared = replace(
            prepared,
            observation=self.observation,
            peak_permissions=(),
            appliance=appliance,
        )
        at = prepared.intervals[0].start
        charger = (self.actuator.goe_control.planning_state(at, self.observation)
                   if isinstance(self.actuator, GuardedActuator) and self.actuator.goe_control
                   else {"phase": self.observation.ev_phases})
        # A first plan can be captured before the first control tick.
        reserve_state = self.controller.ess_reserve
        if (self.observation.quality == "measured"
                and -5 <= (at - self.observation.at).total_seconds() <= self.policy.measurement_max_age_seconds):
            reserve_state.observe(at, self.observation.ess_kwh, prepared.capabilities)
            self.save_ess_reserve()
        reserve = reserve_state.snapshot(at, self.observation.ess_kwh, prepared.capabilities.ess_automatic_kwh)
        # Archive actual charger evidence separately while its changing acknowledgement
        # clocks cannot authorize any part of this household schedule.
        isolated = self.ev_faulted
        planning_charger = {"phase": self.observation.ev_phases} if isolated else charger
        frozen = freeze_execution(prepared, None, planning_charger, carry_ev_acknowledgements=True)
        reference=capture_required_work(frozen,self.required_work_reference)
        self.save_required_work(reference)
        epoch=str(ha.subscription.epoch) if ha else "offline"
        prior=self.accepted or {}
        until=at+timedelta(seconds=self.policy.planning_budget_seconds)
        expected=[]
        if prior.get("format")==6:
            for i,row in enumerate(prior["intervals"]):
                left,right=max(at,instant(row["start"])),min(until,instant(row["end"]))
                if right>left:
                    expected.append(dict(start=left,end=right,ev=prior["flows"]["ev_kw"][i] if self.ev_valid else 0.,
                        ess=prior["flows"]["ess_kw"][i] if self.ess_valid else 0.))
        readings = measurements(frozen, epoch, ha.inputs.readings if ha else None, include_ev_stock=not isolated)
        meta=dict(epoch=epoch,version=6,application=True,native_digest=native_digest,readings=readings,
            measured_ac=json_data([x for x in self.controller.ess_delivery.samples if x.end<=at]),
            previous_execution=prior.get("execution_id"),
            prior_end=prior["intervals"][-1]["end"] if prior.get("intervals") else None,
            prior_commands=prior.get("commands",[]) if self.ev_valid and prior.get("revision")==self.revision else [],
            prior_run=prior.get("appliance") if prior.get("revision")==self.revision else None,
            previous=prior.get("id"),expected=json_data(expected),answer=self.store.get("v6.answer"))
        if isolated:
            meta["excluded_ev"] = {"charger": charger, "reason": "EV charging fault"}
            meta["prior_commands"] = []
        wash = self.appliance_profiles.wash
        if wash:
            demand = wash.forecast(at, ZoneInfo(prepared.policy.timezone))
            if demand:
                meta["fixed_loads"] = [demand]
        execution=dict(frozen.execution or {},capture=meta)
        if reference and "closed_at" not in reference:
            execution["required_work_reference"]=reference
        if reserve:
            execution["ess_reserve_recovery"]=reserve
        return replace(frozen,execution=execution)

    async def explain_plan(self,identity:str)->None:
        engine=self.engine
        req=engine.request
        out=engine.runtime.latest
        if req is None or out is None or not out.candidate:
            return
        try:
            response=await engine.runtime.explain(req,out,seconds=req.policy.planning_budget_seconds/6,maximum=8)
            if identity==(self.accepted or {}).get("id"):
                self.store.put("v6.details."+identity,pack(response))
                rows=[{k:v for k,v in row.items() if k!="comparison"} for row in response.get("rows",[]) if row["visible"]]
                summary = dict(plan_id=identity, status=response["status"], rows=json_data(rows),
                               coverage=json_data(response.get("coverage", [])))
                self.store.put("v6.strategic", summary)
                self.ess_history.review(summary)
        except (ValueError,RuntimeError,StorageUnavailable,TypeError) as err:
            self.error=str(err)

    def save_required_work(self, reference: dict[str, Any] | None) -> None:
        if reference != self.required_work_reference and self.store.save_required_work(reference):
            self.required_work_reference = reference

    def configure_input_entities(self) -> None:
        ha = self.live_ha
        if not ha:
            return
        entities = {*ha.entities.values(), *self.archive_meters.values(), "zone.home"}
        if isinstance(self.actuator, GuardedActuator):
            entities.update(self.actuator.entities.values())
            if self.actuator.charger:
                entities.update(self.actuator.charger.entities.values())
        if self.ev_faults:
            entities.update(self.ev_faults.diagnostics.values())
        settings = self.appliance_profiles.settings
        self.input_appliance_revision = settings["revision"]
        entities.update(machine["entity_id"] for machine in settings["machines"].values())
        entities.update(settings.get("bosch", {}).values())
        ha.subscription.configure(entities)

    async def input_loop(self) -> None:
        assert self.ha and self.ha.session
        await self.ha.subscription.run(self.ha.session, self.inputs_changed)

    def archive_meter_changes(self, entities: set[str], at: datetime) -> None:
        """Keep source changes even between control frames or during unrelated input failures."""
        assert self.ha
        subscription = self.ha.subscription
        readings = {}
        for key in ("grid_import_kwh", "grid_export_kwh", "ev_total_kwh", *self.archive_meters):
            entity = self.archive_meters.get(key) or self.ha.entities.get(key)
            if not entity or entity not in entities:
                continue
            reading = self.ha.inputs.readings.get(key)
            if reading is None or key in self.archive_meters:
                row = subscription.rows.get(entity, {"state": "unavailable"}) if subscription.ready else {}
                reading = Reading.parse(entity, row or {"state": "unavailable"}, at,
                                        "kWh" if key.endswith("_kwh") else "kW", None, nonnegative=True)
            readings[key] = reading
        if readings:
            self.store.event("meter_readings", {"at": at, "source_readings": readings})

    def inputs_changed(self, entities: set[str], received_at: datetime) -> None:
        if self.shutdown or not self.ha:
            return
        self.ha.update_inputs(entities, received_at)
        if self.store.postgres:
            self.archive_meter_changes(entities, received_at)
        if not self.ha.subscription.ready:
            self.ev_valid = self.ess_valid = self.conditional_valid = False
            self.observation = replace(self.observation, quality="unknown")
            self.dispatch_pending.clear()
            if isinstance(self.actuator, GuardedActuator):
                self.actuator.ev_epoch += 1
                self.actuator.ess_ack = None
                self.actuator.ess_sent_at = self.actuator.ev_sent_at = None
                if self.actuator.goe_control:
                    self.actuator.goe_control.lose_evidence()
                if self.actuator.charger:
                    self.actuator.charger.update({}, received_at, {})
        if entities.intersection(self.ha.entities.get(key, "") for key in
                                 ("connected", "ev_kw", "ev_soc", "ev_total_kwh", "ev_phases")):
            self.ev_inputs_changed = True
        appliance = {*self.appliance_profiles.bosch.config.values(),
                     *(m["entity_id"] for m in self.appliance_profiles.settings["machines"].values())}
        if entities.intersection(appliance) or not self.ha.subscription.ready:
            rows = {entity: self.ha.subscription.rows[entity] for entity in appliance
                    if entity in self.ha.subscription.rows}
            self.appliance_profiles.push_inputs(received_at, rows)
        if self.ev_faults:
            self.ev_faults.inputs_changed(entities)
        if entities.intersection(self.ha.entities.values()) or not self.ha.subscription.ready:
            self.control_inputs_pending = True
            self.control_changed.set()

    def refresh_live_observation(self, at: datetime) -> None:
        assert self.ha
        previous = self.observation
        sample_ev = (self.ev_inputs_changed or self.last_ev_sample is None
                     or (at - self.last_ev_sample).total_seconds() >= 5)
        try:
            observation = self.ha.cached_observation(self.snapshot.capabilities, at)
        except (ValueError, KeyError) as exc:
            self.ev_progress.delivery.interrupt()
            self.observation = replace(previous, quality="unknown")
            if self.planning_activity.get("stage") == "quarter_meter":
                self.requested.set()  # Surface genuine input loss through the normal path.
            # A missing meter or power reading need not invalidate the independent SoC.
            if self.ha.subscription.ready:
                try:
                    soc = self.ha.inputs.number("ess_soc", at)
                except (KeyError, ValueError):
                    pass
                else:
                    caps = self.snapshot.capabilities
                    self.controller.ess_reserve.observe(at, soc * caps.ess_capacity_kwh / 100, caps)
            reason = f"Inputs unavailable: {exc}"
            if self.status != "inputs_unavailable" or self.error != reason:
                self.status, self.error = "inputs_unavailable", reason
                self.store.event("input_error", {"reason": reason})
            if (previous.quality != "unknown" and self.ha.subscription.ready
                    and not isinstance(exc, HousePowerMismatch)):
                # The independent P1 path remains eligible during mixed or partial data loss.
                self.ev_valid = False
                self.conditional_valid = False
            if self.ha.subscription.ready and sample_ev:
                # The cumulative charger counter and vehicle readings have their own validity.
                try:
                    ev_observation = self.ha.cached_ev_observation(self.snapshot.capabilities, at, previous)
                except (KeyError, ValueError):
                    return
                self.sample_live_ev(ev_observation, at)
            return
        if sample_ev:
            self.sample_live_ev(observation, at)
        else:
            self.observation = replace(observation, ev_kwh=previous.ev_kwh,
                                       ev_state_known=previous.ev_state_known, ev_progress=previous.ev_progress)
        if isinstance(self.actuator, GuardedActuator) and self.actuator.goe_control:
            self.observation = self.ev_progress.delivery.observe(
                self.observation, self.charger_at(at), self.snapshot.capabilities, self.policy
            )
        if (self.planning_activity.get("stage") == "quarter_meter"
                and not self.ha.planning_quarter_pending(self.snapshot.capabilities, at, self.observation)):
            self.requested.set()
        if self.status == "inputs_unavailable":
            self.status, self.error = "inputs_ready", None
        if previous.quality != "measured":
            self.forecast_inputs_ready.set()
        if previous.quality == "unknown" and self.forecast_data is not None:
            self.request_plan("inputs_recovered")

    def sample_live_ev(self, observation: Observation, at: datetime) -> None:
        self.observe(observation, live=True)
        self.ev_inputs_changed = False
        self.last_ev_sample = at

    def planning_evidence(self) -> ReplanningEvidence:
        """Select evidence at capture time too, since a cycle can finish between forecast reads."""
        run = self.appliance_runs.correction_run()
        if not run or not isinstance(self.forecast, InstallationForecast) or not self.forecast.background.meter:
            self.run_correction = None
            return self.replanning
        key = (run["id"], run["program"])
        if self.run_correction is None or self.run_correction[0] != key:
            self.run_correction = (key, self.replanning.fork())
        return self.run_correction[1]

    def observe_forecast(self, observation: Observation, prepared: Snapshot) -> dict[str, Any] | None:
        wash = self.appliance_profiles.wash
        load = wash.matched_power(observation.at) if wash else None
        if load is not None:
            observation = replace(observation, house_kw=max(0., observation.house_kw - load / 1000))
        if not isinstance(self.forecast, InstallationForecast) or not self.forecast.background.meter:
            return self.replanning.forecast(observation, prepared)
        evidence = self.planning_evidence()
        background = self.forecast.background.matched(observation)
        separated = (replace(observation, house_kw=background) if background is not None
                     else replace(observation, quality="unknown"))
        # Keep the ordinary correction current so finishing a cycle drops only its contribution.
        correction = self.replanning.forecast(separated, prepared)
        if evidence is self.replanning:
            return correction
        idle = self.appliance_runs.saved["idle"]
        if background is None or not idle or idle["entity"] != self.forecast.background.meter:
            return evidence.forecast(replace(observation, quality="unknown"), prepared)
        # Capture adds measured standby once outside the background series.
        house_kw = max(background, observation.house_kw - idle["power_w"] / 1000)
        return evidence.forecast(replace(observation, house_kw=house_kw), prepared)

    async def forecast_loop(self) -> None:
        assert self.forecast
        last_forecast = None
        while not self.shutdown:
            observation = self.observation
            if observation.quality != "measured":
                self.forecast_inputs_ready.clear()
                await self.forecast_inputs_ready.wait()
                continue
            try:
                initial = self.forecast_data is None
                try:
                    data = await self.forecast.read(observation, self.now())
                except (
                    ValueError,
                    KeyError,
                    OSError,
                    RuntimeError,
                    aiohttp.ClientError,
                    TimeoutError,
                ) as exc:
                    self.conditional_valid = False
                    self.error = f"Forecast unavailable: {type(exc).__name__}: {exc}"
                    self.status = "forecast_unavailable"
                    self.store.event("forecast_error", {"reason": self.error})
                    await asyncio.sleep(5)
                    continue
                try:
                    prepared = JsonForecastAdapter.snapshot(
                        data,
                        observation,
                        self.snapshot.capabilities,
                        self.policy,
                        self.goals,
                        self.revision,
                        self.now(),
                    )
                except (ValueError, KeyError, TypeError) as exc:
                    self.conditional_valid = False
                    self.error = f"Forecast rejected: {exc}"
                    self.status = "forecast_unavailable"
                    self.store.event("forecast_error", {"reason": self.error})
                    await asyncio.sleep(5)
                    continue
                if data["revision"] != last_forecast:
                    await asyncio.to_thread(self.store.record_forecast, data)
                self.forecast_data = data
                correction = self.observe_forecast(observation, prepared)
                self.snapshot = self.planning_evidence().adjusted(prepared)
                recovered = self.status == "forecast_unavailable"
                if recovered:
                    self.error = None
                if data["revision"] != last_forecast:
                    self.store.event("forecast_updated", {"forecast_id": data["revision"], "queued_for_planning": True})
                    last_forecast = data["revision"]
                if correction:
                    self.store.event("forecast_bias", {**correction, "queued_for_planning": True})
                if initial or recovered:
                    # Availability recovery is a planning event. New forecast values and
                    # measured bias otherwise belong to the next periodic snapshot.
                    self.changed("inputs_ready" if initial else "forecast_recovered", ess=not initial)
            except StorageUnavailable as exc:
                self.error = str(exc)
            await asyncio.sleep(5)

    async def learning_loop(self, forecast: InstallationForecast) -> None:
        while not self.shutdown:
            observation = self.observation
            if observation.quality == "measured":
                try:
                    await forecast.record_live(observation)
                except StorageUnavailable as exc:
                    self.error = str(exc)
            await asyncio.sleep(5)

    def request_plan(self, reason: str, *, restart: bool = False) -> dict[str, Any]:
        """Replace obsolete work; routine same-revision requests never build a queue."""
        active = self.active_calculation is not None and not self.active_calculation.done()
        if self.shutdown:
            return {"requested": False}
        if active and not restart and self.calculating_revision == self.revision:
            return {"requested": False, "planning_activity": json_data(self.planning_activity)}
        self.planning_request_id = uuid4().hex
        self.planning_activity = {
            "request_id": self.planning_request_id, "state": "restarting" if active else "requested",
            "requested_at": self.now(), "started_at": None, "finished_at": None,
            "stage": "inputs", "reason": reason, "budget_seconds": self.policy.planning_budget_seconds,
        }
        self.requested.set()
        self.store.event("planning_requested", {"request_id": self.planning_request_id,
                                               "reason": reason, "replacing_active": active,
                                               "budget_seconds": self.planning_activity["budget_seconds"]})
        return {"requested": True, "planning_activity": json_data(self.planning_activity)}

    def start_planning(self, budget_seconds: float) -> float:
        started = monotonic()
        self.planning_activity.update(state="calculating", started_at=self.now(), finished_at=None, stage="inputs",
                                      budget_seconds=budget_seconds)
        return started + budget_seconds

    def finish_planning(self, state: str) -> None:
        self.planning_activity.update(state=state, finished_at=self.now())

    def record_failure(
        self, snapshot: Snapshot | None, status: str, reason: str, *,
        error: Exception | None = None, result: dict[str, Any] | None = None,
        disposition: str = "failed",
    ) -> dict[str, Any]:
        """Retain the terminal cause independently of sensor health and the retry incident."""
        activity = self.planning_activity
        end = activity.get("finished_at") or self.now()
        start = activity.get("started_at") or end
        message = reason or (type(error).__name__ if error else status)
        if not safe_content(message):
            message = "Sensitive error details withheld"
        attempt = dict(result or {})
        attempt.setdefault("id", uuid4().hex)
        attempt.setdefault("valid", False)
        attempt.setdefault("status", status)
        attempt.setdefault("seconds", (end - start).total_seconds())
        if attempt.get("request_id") and attempt["request_id"] != self.planning_request_id:
            attempt["returned_request_id"] = attempt["request_id"]
        attempt.update(reason=message, failure_status=status, request_id=self.planning_request_id,
                       stage=activity.get("stage", "inputs"), requested_at=activity.get("requested_at"),
                       started_at=start, finished_at=end, budget_seconds=activity.get("budget_seconds"),
                       exception_type=type(error).__name__ if error else None,
                       previous_plan_id=(self.accepted or {}).get("id"))
        if snapshot is None:
            attempt["available_inputs"] = dict(observation=self.observation, policy=self.policy,
                                               capabilities=self.snapshot.capabilities, goals=self.goals,
                                               revision=self.revision, forecast_id=(self.forecast_data or {}).get("revision"))
        elif "input_digest" not in attempt:
            attempt["input_digest"] = snapshot.digest
        failure = dict(reason=message, status=status, stage=attempt["stage"], last_at=end.isoformat(),
                       exception_type=attempt["exception_type"],
                       request_id=self.planning_request_id, decision_id=None)
        self.planning_failure = failure
        try:
            self.store.record(snapshot, attempt, disposition)
            failure["decision_id"] = attempt["id"]
            self.store.put("planning_failure", failure)
            self.store.event("planning_failure", failure)
        except (StorageUnavailable, sqlite3.Error) as exc:
            self.error = f"Unable to save planning failure evidence ({type(exc).__name__})"
            if disposition in ("rejected", "expired") or result is not None:
                self.status = "storage_unavailable"
                self.requested.set()
        return attempt

    async def calculate_plan(self, snapshot: Snapshot, request_id: str, deadline: float) -> dict[str, Any]:
        def progress(stage: str) -> None:
            if request_id == self.planning_request_id:
                self.planning_activity.update(stage=stage)
        return await self.engine.calculate(snapshot,request_id,deadline,progress)

    async def run_calculation(self, snapshot: Snapshot, deadline: float | None = None) -> dict[str, Any] | None:
        if deadline is None:
            deadline = self.start_planning(snapshot.policy.planning_budget_seconds)
        request_id = self.planning_request_id
        if self.worker:
            self.worker.checked_candidate = None
        if monotonic() >= deadline:
            raise PlanningOverrun("Time ran out before the calculation started")
        self.calculating_revision = snapshot.revision
        work = asyncio.create_task(self.calculate_plan(snapshot, request_id, deadline))
        self.active_calculation = work
        replaced = asyncio.create_task(self.requested.wait())
        try:
            await asyncio.wait((work, replaced), timeout=max(0., deadline - monotonic()),
                               return_when=asyncio.FIRST_COMPLETED)
            if self.requested.is_set() or request_id != self.planning_request_id:
                work.cancel()
                await asyncio.gather(work, return_exceptions=True)
                if self.worker:
                    await self.worker.close()
                await self.archive_checked_candidate(snapshot, "superseded_candidate")
                self.store.event("planning_cancelled", {"request_id": request_id, "snapshot_id": snapshot.id,
                                                        "revision": snapshot.revision,
                                                        "replacement_request_id": self.planning_request_id})
                return None
            if monotonic() >= deadline or not work.done():
                raise PlanningOverrun("The calculation took too long")
            return work.result()
        finally:
            replaced.cancel()
            if not work.done():
                work.cancel()
            await asyncio.gather(work, replaced, return_exceptions=True)
            if self.worker:
                await self.worker.close()
            self.active_calculation = None
            self.calculating_revision = None

    async def planning_loop(self) -> None:
        while not self.shutdown:
            try:
                await asyncio.wait_for(self.requested.wait(), timeout=300)
            except TimeoutError:
                self.request_plan("periodic")
            self.requested.clear()
            await asyncio.sleep(0.05)  # Coalesce event bursts, never queue independent full solves.
            self.requested.clear()  # Start with the latest request from the burst.
            ha = self.live_ha
            input_epoch = ha.subscription.epoch if ha else None
            request_id = self.planning_request_id
            budget = self.planning_activity.get("budget_seconds", self.policy.planning_budget_seconds)
            deadline = self.start_planning(budget)
            try:
                snapshot = self.build_snapshot()
                if snapshot.policy.planning_budget_seconds != budget:
                    snapshot = replace(snapshot, policy=replace(snapshot.policy, planning_budget_seconds=budget))
            except QuarterMeterPending:
                # The next valid control observation wakes the latest request with a fresh budget.
                self.planning_activity.update(state="waiting", stage="quarter_meter", started_at=None)
                continue
            except StorageUnavailable as exc:
                self.status, self.error = "storage_unavailable", str(exc)
                self.finish_planning("error")
                self.record_failure(None, self.status, str(exc), error=exc)
                self.requested.set()
                await asyncio.sleep(5)
                continue
            except (ValueError, KeyError, TypeError) as exc:
                self.status, self.error = "inputs_unavailable", str(exc)
                self.finish_planning("error")
                self.record_failure(None, "snapshot_error", str(exc), error=exc)
                self.store.event("snapshot_error", {"reason": self.error})
                await self.planning_retry_failed(self.error)
                continue
            self.status = "planning"
            try:
                result = await self.run_calculation(snapshot, deadline)
            except PlanningOverrun as exc:
                await self.planning_overrun(snapshot, str(exc), error=exc)
                continue
            except WorkerExited as exc:
                self.status, self.error = "solver_error", str(exc)
                self.finish_planning("error")
                await self.archive_checked_candidate(snapshot, "interrupted_candidate")
                self.record_failure(snapshot, "worker_restarted", str(exc), error=exc)
                self.store.event("worker_restarted", {"reason": str(exc)})
                await self.planning_retry_failed(self.error)
                await asyncio.sleep(1)
                if not self.requested.is_set() and not self.store.get("planning_issue"):
                    self.request_plan("worker_restarted")
                continue
            except (RuntimeError, ValueError, OSError, TypeError, KeyError) as exc:
                self.status, self.error = "solver_error", str(exc)
                self.finish_planning("error")
                await self.archive_checked_candidate(snapshot, "interrupted_candidate")
                self.record_failure(snapshot, "solver_error", str(exc), error=exc)
                self.store.event("solver_error", {"type": type(exc).__name__, "reason": str(exc)})
                await self.planning_retry_failed(self.error)
                continue
            if result is None:
                continue
            result["planning_request"] = {"request_id": request_id, "budget_seconds": budget}
            # Structural revisions supersede work; ordinary measurement drift does not.
            if (request_id != self.planning_request_id or snapshot.revision != self.revision
                    or (ha and input_epoch != ha.subscription.epoch)):
                await self.record_decision(snapshot, result, "rejected_stale")
                if request_id == self.planning_request_id:
                    self.status = "superseded"
                    self.request_plan("superseded")
                continue
            if result.get("request_id")!=request_id:
                self.finish_planning("error")
                failed = self.record_failure(snapshot, "rejected_stale", "Different planning request",
                                             result=result, disposition="rejected_stale")
                await self.reject_plan(failed,["Different planning request"])
                continue
            if not result.get("valid"):
                self.status=result["status"]
                self.finish_planning(self.status)
                if self.status in ("review", "conflict", "refused"):
                    recorded = await self.record_decision(snapshot, result, self.status)
                else:
                    self.record_failure(snapshot, self.status, result.get("reason") or self.status,
                                        result=result, disposition=self.status)
                    recorded = bool(self.planning_failure and self.planning_failure["decision_id"])
                    if self.status == "storage_unavailable":
                        await asyncio.sleep(5)
                        continue
                if recorded and request_id == self.planning_request_id:
                    await self.publish_choices(snapshot,result)
                    await self.planning_retry_failed(self.status)
                continue
            self.planning_activity.update(state="checking", stage="validation")
            effective = snapshot
            validation_error = None
            try:
                if result.get("valid"):
                    await asyncio.to_thread(check_execution_context, snapshot,effective,result)
                    at = self.now()
                    result, errors = admit(effective,result,self.observation,at,previous_plan=self.accepted,
                                           checked=True,charger=self.charger_at(at),sample_times=self.observation_times())
                else:
                    errors = [result.get("reason", "No incumbent")]
            except (ValueError, KeyError, TypeError, AttributeError) as exc:
                validation_error = exc
                errors = [str(exc)]
            if monotonic() >= deadline:
                await self.planning_overrun(snapshot, "Planning request expired during admission", result)
                continue
            if errors:
                await self.archive_checked_candidate(snapshot, "rejected_request_candidate")
                result["publication_errors"] = errors
                self.finish_planning("error")
                self.record_failure(snapshot, "publication_rejected", errors[0], error=validation_error,
                                    result=result, disposition="rejected")
                if self.status == "storage_unavailable":
                    await asyncio.sleep(5)
                    continue
                self.status, self.error = (
                    "publication_rejected" if result.get("valid") else result["status"],
                    errors[0],
                )
                await self.reject_plan(result, errors)
                continue
            if request_id != self.planning_request_id or not await self.record_admission(snapshot,result,deadline,input_epoch,effective):
                continue
            if request_id != self.planning_request_id:
                continue
            if not self.admission_current(snapshot, input_epoch):
                self.request_plan("acceptance_authority_changed")
                continue
            self.plan_recovery.accepted(result)
            self.accepted, self.snapshot = result, snapshot
            self.plan_accepted_at = self.now().isoformat()
            self.dispatch_pending.pop("ess", None)
            # Acceptance transfers target ownership, even within the same revision.
            # Preserve acknowledgement/transition clocks; the next control event
            # follows the new plan's currently applicable target without an overlay.
            self.ev_phase_request = None
            if isinstance(self.actuator, GuardedActuator):
                self.actuator.target_epoch += 1
            self.appliance_runs.accepted(result)
            if self.demo:
                self.demo_plant.snapshot = effective
            self.ev_valid = not self.ev_faulted and self.observation.connected and self.observation.ev_state_known
            self.ess_valid = True
            self.conditional_valid = True
            self.grant_revision = None
            self.revoked_members.clear()
            self.control_changed.set()
            self.status, self.error = "ready", None
            self.finish_planning("ready")
            self.resolve_planning_issue(result["id"])
            self.update_issues(result)
            self.ess_history.review({})
            self.store.put("v6.strategic",dict(plan_id=result["id"],status="incomplete",rows=[]))
            self.explanation=asyncio.create_task(self.explain_plan(result["id"]))
            await self.publish_choices(snapshot,result)

    def observation_times(self) -> tuple[datetime,datetime] | None:
        ha=self.live_ha
        if not ha or self.observation.quality!="measured":
            return None
        return ha.meter_time(self.observation.at), ha.inputs.readings["ess_soc"].received_at

    def charger_at(self, at: datetime) -> dict[str, Any] | None:
        if isinstance(self.actuator, GuardedActuator) and self.actuator.goe_control:
            return self.actuator.goe_control.planning_state(at, self.observation)
        return None

    def transition_errors(self, snapshot:Snapshot,result:dict[str,Any],at:datetime)->list[str]:
        if snapshot.execution is None:
            return []
        errors=[]
        captured=snapshot.execution.get("capture",{})
        if captured and captured.get("answer")!=self.store.get("v6.answer"):
            errors.append("Permission revision changed")
        run=result.get("appliance")
        if run:
            actual=self.appliance_runs.run or {}
            if any(run.get(k)!=actual.get(k) for k in ("id","revision","started_at")) or actual.get("phase") not in ("queued","running"):
                errors.append("Appliance commitment changed")
        state=snapshot.execution["charger"]
        isolated = "excluded_ev" in captured
        if isolated != self.ev_faulted:
            errors.append("EV fault state changed")
        if not isolated and isinstance(self.actuator,GuardedActuator) and self.actuator.goe_control:
            state=self.actuator.goe_control.planning_state(at,self.observation)
            before=snapshot.execution["charger"]
            if before.get("connection_epoch") != state.get("connection_epoch"):
                errors.append("Charger connection changed")
            elif any(before.get(k)!=state.get(k) for k in ("phase","acknowledged_phase","phase_committed","phase_restart","pending","selector_transitioning","start_requested_at","selector_requested_at","allowed_since","stopped_since","allowed","force") if k in before):
                if not (acknowledged(before, state, at)
                        and remaining_waveform(snapshot, result, self.observation, at, state)):
                    errors.append("Charger change unconfirmed")
        current=self.controller.ess_reserve.snapshot(at,self.observation.ess_kwh,snapshot.capabilities.ess_automatic_kwh)
        if captured and (current or {}).get("used_at")!=(snapshot.execution.get("ess_reserve_recovery") or {}).get("used_at"):
            errors.append("Reserve event changed")
        if "execution_admission" in result:
            result["execution_admission"].update(charger=json_data(state), reserve=json_data(current),
              measured_work=json_data(self.required_work_reference),prior_allowance=json_data(self.controller.ess_delivery.limit))
        return errors

    def admission_current(self, snapshot: Snapshot, input_epoch: int | None) -> bool:
        ha = self.live_ha
        captured = (snapshot.execution or {}).get("capture", {})
        return (not self.shutdown and self.revision == snapshot.revision
                and ("excluded_ev" in captured) == self.ev_faulted
                and (ha is None or (ha.subscription.ready and ha.subscription.epoch == input_epoch
                                   and self.observation.quality == "measured")))

    async def record_admission(
        self, snapshot: Snapshot, result: dict[str, Any], deadline: float, input_epoch: int | None,
        effective: Snapshot | None = None,
    ) -> bool:
        """Give restart authority only after observing the candidate archive in time."""
        request_id = self.planning_request_id
        audited = effective or snapshot
        if result.get("request_id")!=request_id:
            return False
        if effective is None:
            await asyncio.to_thread(check_execution_context, snapshot,audited,result)
            if request_id!=self.planning_request_id:
                return False

        def current() -> bool:
            return request_id == self.planning_request_id and self.admission_current(snapshot, input_epoch)

        def activation_authorized() -> bool:
            return monotonic() < deadline and current()

        candidate = {**result, "id": uuid4().hex, "candidate_for": result["id"]}
        writer = asyncio.create_task(asyncio.to_thread(
            self.store.record_admission, snapshot, candidate, deadline, current,
        ))
        replacement = asyncio.create_task(self.requested.wait())
        archive_acknowledged = False
        try:
            await asyncio.wait({writer, replacement}, timeout=max(0., deadline - monotonic()),
                               return_when=asyncio.FIRST_COMPLETED)
            if request_id != self.planning_request_id:
                return False
            archive_acknowledged = writer.done() and monotonic() < deadline
            disposition = writer.result() if archive_acknowledged else "expired"
        except StorageUnavailable as exc:
            self.status, self.error = "storage_unavailable", str(exc)
            self.finish_planning("error")
            self.record_failure(snapshot, self.status, str(exc), error=exc)
            self.request_plan("adoption_storage_unavailable")
            await asyncio.sleep(5)
            return False
        finally:
            replacement.cancel()
            if not archive_acknowledged:
                writer.add_done_callback(self.finish_late_decision_write)
        if disposition == "expired" or monotonic() >= deadline:
            await self.planning_overrun(snapshot, "Planning request expired while archiving its admission")
            return False
        if disposition == "rejected_stale":
            self.request_plan("acceptance_authority_changed")
            return False
        at = self.now()
        admitted, errors = admit(audited, result, self.observation, at, previous_plan=self.accepted,
                                 original_snapshot=snapshot,checked=True,charger=self.charger_at(at),sample_times=self.observation_times())
        errors.extend(self.transition_errors(audited,admitted,at))
        if monotonic() >= deadline:
            await self.planning_overrun(snapshot, "Planning request expired during final admission validation")
            return False
        if errors:
            self.finish_planning("error")
            failure = self.record_failure(snapshot, "publication_rejected", errors[0], disposition="rejected",
                                          result=dict(candidate, id=uuid4().hex, publication_errors=errors))
            await self.reject_plan(failure,errors)
            return False
        if not current():
            self.request_plan("acceptance_authority_changed")
            return False
        admitted["activation"] = {"candidate_id": candidate["id"], "request_id": request_id,
                                  "authorized_at": at.isoformat()}
        self.plan_recovery.stamp(admitted)
        if monotonic() >= deadline:
            await self.planning_overrun(snapshot, "Planning request expired before activation authorization")
            return False
        try:
            activated = await asyncio.to_thread(self.store.activate_admission, snapshot, admitted, activation_authorized)
        except StorageUnavailable:
            # Only a matching, durably activated decision can resolve an unknown commit.
            try:
                activated = await asyncio.to_thread(self.store.activation_matches, snapshot.digest, admitted)
            except (StorageUnavailable, TimeoutError):
                activated = False
        if request_id != self.planning_request_id:
            return False
        # An authorized commit may have a delayed acknowledgement. Reconcile its
        # durable outcome instead of discarding it based on the acknowledgement time.
        if not activated and monotonic() >= deadline:
            await self.planning_overrun(snapshot, "Planning request expired before durable activation")
            return False
        if not activated or not current():
            if not activated and current():
                self.record_failure(snapshot, "activation_unconfirmed", "Schedule activation could not be confirmed")
            self.request_plan("activation_unconfirmed")
            return False
        if admitted.get("execution_admission"):
            # A commit can be authorized in time yet acknowledged after the
            # handover segment changed. Never reuse the old readback.
            now=self.now()
            final, errors=admit(audited,admitted,self.observation,now,previous_plan=self.accepted,checked=True,charger=self.charger_at(now),sample_times=self.observation_times())
            errors.extend(self.transition_errors(audited, final, now))
            # The committed envelope can never depend on an obsolete or
            # larger pre-commit allowance.
            proof = final["execution_admission"].get("residual")
            staged = admitted["execution_admission"].get("residual")
            if proof or staged:
                committed = staged["by_proposal"] if staged else {g["proposal"]:g["caps"] for g in admitted["grants"]}
                if not proof or any(
                    value > dict(committed.get(key, ())).get(q, 0.) + 1e-9
                    for key, caps in proof["by_proposal"].items() for q,value in caps
                ):
                    errors.append("Residual authority changed during activation")
                elif proof != staged:
                    self.store.event("activation_revalidated", dict(id=admitted["id"], at=now, proof=proof))
            if errors:
                self.store.event("activation_withheld",dict(id=admitted["id"],at=now,errors=errors))
                self.ev_valid=self.ess_valid=self.conditional_valid=False
                self.control_changed.set()
                self.finish_planning("error")
                failure = self.record_failure(snapshot, "publication_rejected", errors[0], disposition="rejected",
                                              result=dict(admitted, id=uuid4().hex, publication_errors=errors))
                await self.reject_plan(failure,errors)
                return False
            self.live_residual = (admitted["id"],proof) if proof else None
        result.update(admitted)
        return True

    def finish_late_decision_write(self, writer: asyncio.Task[str]) -> None:
        if not writer.cancelled() and (error := writer.exception()) is not None:
            writer.get_loop().call_exception_handler({"message": "Checked decision archive failed", "exception": error})

    async def planning_overrun(
        self, snapshot: Snapshot, reason: str, result: dict[str, Any] | None = None, *,
        error: Exception | None = None,
    ) -> None:
        self.status, self.error = "planning_overrun", reason
        self.finish_planning("unresolved")
        self.store.event("planning_overrun", {"reason": reason, "snapshot_id": snapshot.id,
                                             "request_id": self.planning_request_id,
                                             "budget_seconds": snapshot.policy.planning_budget_seconds})
        if result is None:
            await self.archive_checked_candidate(snapshot, "expired_candidate")
        self.record_failure(snapshot, "planning_overrun", reason, error=error, result=result, disposition="expired")
        await self.planning_retry_failed(reason)

    async def archive_checked_candidate(self, snapshot: Snapshot, disposition: str) -> None:
        if not self.worker or (witness := self.worker.checked_candidate) is None:
            return
        self.worker.checked_candidate = None
        req=self.engine.request
        if req and witness.get("key")==req.digest and witness.get("candidate"):
            await self.record_decision(snapshot,dict(id=uuid4().hex,valid=False,status=disposition,
                format=6,input_digest=snapshot.digest,request_id=req.identity,evidence=pack(witness)),disposition)

    async def record_decision(self, snapshot: Snapshot, result: dict[str, Any], disposition: str) -> bool:
        try:
            self.store.record(snapshot, result, disposition)
        except StorageUnavailable as exc:
            self.status, self.error = "storage_unavailable", str(exc)
            self.finish_planning("error")
            self.record_failure(snapshot, self.status, str(exc), error=exc)
            self.requested.set()
            await asyncio.sleep(5)
            return False
        return True

    def resolve_planning_issue(self, decision_id: str) -> None:
        if self.planning_failure or self.store.get("planning_issue"):
            self.planning_failure = None
            self.store.put("planning_failure", None)
            self.store.event("planning_recovered", {"decision_id": decision_id, "at": self.now()})
            self.store.put("planning_issue", None)

    async def planning_retry_failed(self, reason: str) -> None:
        """An input/worker failure must not leave the promised retry waiting silently."""
        if issue := self.store.get("planning_issue"):
            await self.reject_plan({"id": issue["decision_id"]}, [reason])

    async def reject_plan(self, result: dict[str, Any], errors: list[str]) -> None:
        """Expose rejection immediately; retry once before escalating a persistent failure."""
        previous = self.store.get("planning_issue")
        if previous is None:
            previous = {"id": uuid4().hex, "first_revision": self.revision, "attempts": 0,
                        "first_at": self.now().isoformat(), "first_reason": errors[0]}
        attempts = previous["attempts"] + 1
        issue = {**previous, "revision": self.revision,
                 "kind": "planning", "title": "Charging plan could not be updated",
                 "state": "retrying" if attempts == 1 else "attention_required",
                 "attempts": attempts, "last_at": self.now().isoformat(),
                 "decision_id": result["id"], "reason": errors[0],
                 "text": ("Retrying the plan update." if attempts == 1 else
                          "The retry failed. No higher peak was approved."),
                 "notification": previous.get("notification", "waiting_for_retry")}
        self.store.put("planning_issue", issue)
        self.store.event("planning_rejected", issue)
        if attempts == 1:
            self.request_plan("planning_retry")
        else:
            delivered = await self.notifications.inform(f"planning:{issue['id']}", {
                "kind": "planning_rejected",
                "message": ("Plan update failed after an automatic retry. No higher peak was approved. "
                            "Open Diagnostics for details.")})
            issue["notification"] = ("delivered" if self.notifications.target else "local_only") if delivered else "retrying"
            self.store.put("planning_issue", issue)

    async def notify_permission_issues(self)->None:
        for item in self.current_choices(self.now()):
            if item["state"]=="pending":
                title = item["title"]
                if not title.endswith((".", "?")):
                    title += "."
                await self.notifications.inform("decision:" + item["question"], {
                    "kind": item["kind"], "message": f"{title} {item['text']} Open Diagnostics to review."
                })

    async def publish_choices(self,s:Snapshot,result:dict[str,Any])->None:
        zone = ZoneInfo(self.policy.timezone)

        def local(at: str) -> str:
            return instant(at).astimezone(zone).strftime("%d/%m/%Y %H:%M:%S")

        rows=[]
        proposal=result.get("proposal")
        if proposal:
            kw=proposal["limit_kw"]
            names = ["EV" if key == "ev" else "dishwasher" if key.startswith("appliance/") else key
                     for key in proposal["members"]]
            periods = ", ".join(f"{local(start)} ({cap * 4000:.0f} W)" for start, cap in proposal.get("caps", []))
            requested = proposal["state"] == "review"
            title = "Allow a higher grid peak?" if requested else "Higher peak declined"
            text = f"Up to {kw*1000:.0f} W for {' and '.join(names)} until {local(proposal['expiry'])}."
            if periods:
                text += f" 15-minute periods starting at {periods}."
            rows.append(dict(kind="collective", title=title, goal_id=proposal["id"], revision=s.revision,
                             offer=proposal, expiry=proposal["expiry"], state="pending" if requested else "refused",
                             proposed_peak_kw=kw, text=text))
        for opt in result.get("options",[]):
            if opt["kind"]=="target" and not any(g.id==opt["change"] for g in self.goals):
                continue
            name = next((g.title for g in self.goals if g.id == opt["change"]), "Dishwasher")
            rows.append(dict(kind="conflict", title="These deadlines can’t all be met", goal_id=opt["id"],
                             revision=s.revision, expiry=opt["first_action"], option=opt, state="pending",
                             text=f"Move the deadline for {name} to {local(opt['deadline'])}? "
                                  f"Estimated cost €{opt['cost']:.2f} · peak {opt['peak_kw'] * 1000:.0f} W. "
                                  f"Decide by {local(opt['first_action'])}."))
        at = self.now()
        conflict = result.get("status") == "conflict"
        rows = [row for row in rows if at < instant(row["expiry"])]
        if rows or conflict:
            for row in rows:
                # The proof ID changes on recalculation. The question is defined by the
                # work and terms shown to the operator. Answers still need the exact proof ID.
                offer = row.get("offer", {})
                option = row.get("option", {})
                terms = (s.revision, row["kind"], offer.get("scope"), offer.get("members"),
                         offer.get("caps"), offer.get("limit_kw"), row["expiry"],
                         option.get("kind"), option.get("change"), option.get("deadline"))
                row["question"] = sha256(encode(terms).encode()).hexdigest()
            pending = dict(revision=s.revision, basis=self.decision_basis(s.observation),
                           choices=rows, decision=result["id"], scope=self.decision_scope(s.observation),
                           conflict=conflict, options=result.get("options", []))
            if conflict:
                pending["prior"] = (self.accepted or {}).get("id")
                pending["reference"] = json_data(s.observation)
                pending["run_revision"] = self.appliance_runs.saved["revision"]
            self.pending_decision = pending
            self.refresh_decisions(at, publishing=True)
        else:
            self.pending_decision = {}
            self.store.put("v6.pending", None)
        self.control_changed.set()
        if conflict and not rows and self.pending_decision["basis"] == self.decision_basis():
            await self.notifications.inform("conflict:" + str(s.revision), {
                "kind": "conflict",
                "message": "These deadlines can’t all be met. No alternative is available. Check the remaining deadlines.",
            })
        else:
            await self.notify_permission_issues()

    def update_issues(self, plan: dict[str, Any]) -> None:
        issues = self.store.get("issues", {})
        for goal in plan["goals"]:
            key = f"{goal['id']}:{goal['revision']}"
            if "excluded_ev" in (plan.get("execution") or {}).get("capture", {}):
                issues[key] = {
                    "goal_id": goal["id"], "revision": goal["revision"], "state": "reconciliation_required",
                    "progress_cause": "ev_fault", "shortfall_kwh": None, "proposed_peak_kw": None,
                    "text": "EV fault. This goal is on hold until charging can resume.",
                }
                continue
            if goal.get("status") == "reference_required":
                continue  # Scope-limited future results are not separate source incidents.
            if goal["shortfall_kwh"] is None:
                issues[key] = {
                    "goal_id": goal["id"],
                    "revision": goal["revision"],
                    "state": "reconciliation_required",
                    "progress_cause": "progress" if goal["status"] == "progress_unavailable" else "post_trip",
                    "shortfall_kwh": None,
                    "proposed_peak_kw": None,
                    "text": ("EV charging paused. Check the SoC and go-e Total energy sensors. ESS is unaffected."
                             if goal["status"] == "progress_unavailable" else
                             "Waiting for updated EV SoC after the trip. Check the connection and SoC sensor."),
                }
            elif goal["shortfall_kwh"] > 2e-5:
                issues[key] = {
                    "goal_id": goal["id"],
                    "revision": goal["revision"],
                    "state": goal["approval_state"],
                    "shortfall_kwh": goal["shortfall_kwh"],
                    "text": "The plan falls short of this goal within the current limits.",
                    "proposed_peak_kw": None,
                }
            elif key in issues:
                del issues[key]
        active = {f"{g['id']}:{g['revision']}" for g in plan["goals"]}
        self.store.put("issues", {key: value for key, value in issues.items() if key in active})

    def ev_start_covered(self, command: Command) -> bool:
        """Repeat the exposure calculation at the actual force write, after stopped preparation."""
        at = self.now()
        plan = self.control_plan(at)
        direct, required = self.live_peak_inputs(at)
        if (not plan or plan["id"] != command.plan_id or (required and not direct)
                or not isinstance(self.actuator, GuardedActuator) or not self.actuator.goe_control):
            return False
        control = self.actuator.goe_control
        if (control.connection != self.actuator.ev_epoch or control.readings.issue(at)
                or control.readings.allowed() or abs(self.observation.ev_power_kw) >= .1
                or control.readings.code("force") != 1
                or control.readings.code("phase") != (2 if command.phases == 3 else 1)
                or control.readings.number("current") > command.current_a):
            return False
        if control.restart_phase is None and (
            not control.readings.stopped() or not control.stopped_since
            or at < control.stopped_since + timedelta(seconds=RESTART_SETTLE_SECONDS)
            or control.readings.stop_lost and control.readings.stop_lost > control.stopped_since
        ):
            return False
        index = next((i for i, row in enumerate(plan["intervals"])
                      if instant(row["start"]) <= at < instant(row["end"])), None)
        grants = plan["grants"] if self.control_permissions(at)[2] else []
        return index is not None and self.controller.covered(
            self.observation, at, plan, index, command.ev_kw, grants, direct
        )

    def ev_command_usable(self, command: Command) -> bool:
        """Recheck freshly observed cancellation/quantity boundaries around each awaited EV write."""
        observation, at = self.observation, self.now()
        ha = getattr(self, "ha", None)
        if isinstance(ha, HomeAssistantAdapter) and ha.subscribed and (
            not ha.subscription.ready or self.control_inputs_pending
        ):
            return False
        if (not observation.connected or observation.quality != "measured"
                or not -5 <= (at - observation.at).total_seconds() <= self.policy.measurement_max_age_seconds):
            return False
        if command.ev_kw and not self.control_permissions(at)[0]:
            return False
        if command.ev_kw and (self.accepted or {}).get("grants"):
            baseline = max(self.policy.billing_floor_kw, observation.monthly_peak_kw)
            if command.peak_limit_kw > baseline and not any(
                instant(q) <= at < instant(q) + timedelta(minutes=15) and 4 * energy >= command.peak_limit_kw
                for grant in self.applicable_grants(at) for q, energy in grant["caps"]
            ):
                return False
        if command.target_kwh is not None and observation.ev_kwh >= command.target_kwh - 1e-6:
            return False
        if command.prepare_phase:
            return True
        progress = observation.ev_progress
        if progress is not None and (not progress.get("usable") or not progress.get("valid_until")
                                     or at > instant(progress["valid_until"])):
            return False
        manual = (progress or {}).get("manual") or {}
        if manual.get("enabled") and (manual["status"] != "active" or at >= instant(manual["goal"]["deadline"])
                or min(manual["quantity_kwh"]-manual["delivered_kwh"],manual["limit_kwh"]-observation.ev_kwh)
                   <= possible_ev(self.snapshot.capabilities,observation,at)):
            return False
        return observation.ev_state_known and observation.ev_phase_known

    def phase_target(self, command: Command, phase: int) -> Command:
        """A one-time phase choice may redistribute, but never enlarge, existing power authority."""
        current = math.floor((command.ev_kw + 1e-9) * 1000 / (phase * self.snapshot.capabilities.voltage))
        current = min(current, self.snapshot.capabilities.maximum_current_a)
        if current < self.snapshot.capabilities.minimum_current_a:
            current = 0
        return replace(command, phases=phase, current_a=current,
                       ev_kw=current * phase * self.snapshot.capabilities.voltage / 1000,
                       prepare_phase=not bool(current), target_kwh=command.target_kwh if current else None,
                       reason="Guarded one-time fixed-phase request" if current else
                       "Available charging power is below the minimum for the selected phase mode")

    async def request_ev_phase(self, phase: int) -> None:
        """Prepare or charge using current authority; the next ordinary control target supersedes this request."""
        hardware = self.hardware
        if hardware is None or not hardware.ev_state()["enabled"] or hardware.readiness_reason():
            raise ValueError("EV hardware control is unavailable")
        if not isinstance(self.actuator, GuardedActuator) or self.actuator.goe_control is None:
            raise ValueError("EV hardware adapter is unavailable")
        at = self.now()
        direct, require_direct = self.live_peak_inputs(at)
        if require_direct and direct is None:
            raise ValueError("EV hardware control is waiting for direct P1 inputs")
        self.ev_phase_request = (phase, self.revision, self.actuator.ev_epoch)
        command = self.controller.tick(self.observation, at, self.control_plan(at), self.revision,
                                       *self.control_permissions(at),
                                       direct=direct, require_direct=require_direct, charger=self.charger_at(at))
        command = self.phase_target(command, phase)
        await self.actuator.apply_ev(command, self.revision, self.observation)
        self.current_command = command

    def queue_dispatch(self, command: Command) -> None:
        if not isinstance(self.actuator, GuardedActuator):
            return
        for scope in ("ess", "ev"):
            active = self.dispatch_active.get(scope)
            if scope == "ev" and active:
                running = active[0]
                fields = ("generation", "plan_id", "current_a", "phases", "prepare_phase", "target_kwh", "required_stop")
                if any(getattr(command, field) != getattr(running, field) for field in fields):
                    if self.actuator.dispatch_target_epoch == self.actuator.target_epoch:
                        self.actuator.target_epoch += 1
            self.dispatch_pending[scope] = (command, self.observation)
            if scope not in self.dispatch_tasks:
                self.dispatch_tasks[scope] = asyncio.create_task(self.dispatch(scope, self.actuator))

    async def dispatch(self, scope: str, actuator: GuardedActuator) -> None:
        try:
            while scope in self.dispatch_pending:
                command, observation = self.dispatch_pending.pop(scope)
                self.dispatch_active[scope] = (command, observation)
                try:
                    if scope == "ess":
                        await actuator.apply_ess(command, self.revision)
                    else:
                        control = actuator.goe_control
                        wake = control.next_wake(command.at) if control else None
                        await actuator.apply_ev(command, self.revision, observation)
                        if control and control.next_wake(command.at) != wake:
                            self.control_changed.set()
                except (OSError, RuntimeError, ValueError) as exc:
                    self.error = f"{scope.upper()} actuator unavailable: {type(exc).__name__}: {exc}"
                    self.store.event("actuator_error", {"scope": scope, "reason": str(exc),
                                                        "generation": command.generation})
        finally:
            self.dispatch_active.pop(scope, None)
            self.dispatch_tasks.pop(scope, None)

    def live_peak_inputs(self, at: datetime) -> tuple[DirectPeak | None, bool]:
        ha = self.live_ha
        if not ha or ha.options.house_source != "separate_grid":
            return None, False
        ess_sent_at = ev_sent_at = None
        requested_kw = None
        if isinstance(self.actuator, GuardedActuator):
            ess_sent_at, ev_sent_at = self.actuator.ess_sent_at, self.actuator.ev_sent_at
            requested_kw = self.actuator.ess_requested_kw
        return ha.direct_peak(self.snapshot.capabilities, at, ess_sent_at, ev_sent_at=ev_sent_at,
                              ess_requested_kw=requested_kw), True

    async def control_loop(self) -> None:
        while not self.shutdown:
            self.control_changed.clear()
            before = monotonic()
            at = self.now()
            pushed = self.live_ha is not None
            if self.ha and pushed:
                if self.input_appliance_revision != self.appliance_profiles.settings["revision"]:
                    self.configure_input_entities()
                try:
                    self.refresh_live_observation(at)
                except StorageUnavailable as exc:
                    self.error = str(exc)
            direct, require_direct = self.live_peak_inputs(at)
            if self.demo:
                # Explicitly synthetic device feed; never presented as measured installation history.
                observation = self.demo_plant.step(at, self.current_command)
                if (
                    observation.connected != self.observation.connected
                    or observation.monthly_peak_kw > self.observation.monthly_peak_kw + 0.05
                ):
                    self.observe(observation)
                else:
                    self.observation = observation
            try:
                self.archive_finished_goals(at)
            except StorageUnavailable as exc:
                self.error = str(exc)
            self.plan_recovery.attempt()
            self.refresh_decisions(at)
            self.retire_completed_ev_grant(at)
            command = self.controller.tick(
                self.observation,
                at,
                self.control_plan(at),
                self.revision,
                *self.control_permissions(at),
                direct=direct,
                require_direct=require_direct,
                charger=self.charger_at(at),
                ess_setpoint_kw=self.actuator.ess_setpoint_kw() if isinstance(self.actuator, GuardedActuator) else None,
            )
            if not self.demo:
                self.ess_history.record(command, self.controller.peak_evidence, getattr(self.actuator, "enabled", False),
                                        self.policy.measurement_max_age_seconds)
            self.control_inputs_pending = False
            phase_request = getattr(self, "ev_phase_request", None)
            if phase_request is not None and isinstance(self.actuator, GuardedActuator):
                phase, revision, epoch = phase_request
                control = self.actuator.goe_control
                if (revision != self.revision or epoch != self.actuator.ev_epoch or not self.actuator.ev_enabled
                        or not self.actuator.enabled or control is None or self.actuator.delivery_fault):
                    self.ev_phase_request = None
                elif (self.observation.ev_phases == phase and control.phase_started is None
                      and control.restart_phase is None and "phase" not in control.pending):
                    self.ev_phase_request = None
                else:
                    command = self.phase_target(command, phase)
            self.save_ev_task()
            try:
                self.store.put("v6.delivery",dict(ess=self.controller.ess_delivery.state(),export=self.controller.ess_export_delivery.state()))
            except StorageUnavailable as exc:
                self.ess_valid=False
                self.error=str(exc)
            try:
                if self.save_ess_reserve() and (self.accepted or self.active_calculation):
                    self.request_plan("ess_reserve_changed", restart=True)
            except StorageUnavailable as exc:
                self.error = str(exc)
            if pushed and isinstance(self.actuator, GuardedActuator):
                self.queue_dispatch(command)
            else:
                try:
                    await self.actuator.apply(command, self.revision, self.observation)
                except (OSError, RuntimeError) as exc:
                    self.error = f"Actuator unavailable: {type(exc).__name__}: {exc}"
                    self.store.event("actuator_error", {"reason": self.error, "generation": self.revision})
            key = (command.plan_id, command.reason)
            if not command.replan:
                self.control_replan_key = None
            elif key != self.control_replan_key:
                if self.request_plan("control_unavailable")["requested"]:
                    self.control_replan_key = key
            self.last_command = json_data(command)
            self.current_command = command
            self.response_seconds.append(monotonic() - before)
            if len(self.response_seconds) > 10000:
                self.response_seconds = self.response_seconds[-10000:]
            kind = "command_intent" if getattr(self.actuator, "enabled", False) else "commanded_dry_run"
            evidence = {**self.last_command, "peak_protection": self.controller.peak_evidence}
            live = self.ha.inputs.measurement(at, self.snapshot.capabilities) if pushed and self.ha else {}
            live_values = {key: value for key, value in live.items() if key != "source_readings"}
            live_values["quality"] = self.observation.quality
            if (not pushed or self.last_live_sample is None or live_values != self.last_live_values
                    or (at - self.last_live_sample).total_seconds() >= 5):
                self.last_live_sample = at
                self.last_live_values = live_values
                measurement = {**json_data(self.observation), **live, "at": at.isoformat() if pushed else
                               self.observation.at.isoformat(), "provenance": self.snapshot.provenance,
                               "ev_capacity_kwh": self.snapshot.capabilities.ev_capacity_kwh,
                               "ess_capacity_kwh": self.snapshot.capabilities.ess_capacity_kwh}
                self.store.archive_control(kind, evidence, measurement)
                if pushed:
                    recent = {key: value for key, value in measurement.items() if key != "source_readings"}
                    recent["graph_values"] = graph_values(measurement, self.snapshot.capabilities.ev_capacity_kwh,
                                                          self.snapshot.capabilities.ess_capacity_kwh, self.demo)
                    recent["graph_sources"] = graph_sources(measurement)
                    self.observed.append(recent)
                else:
                    self.observed.append(measurement)
                if len(self.observed) > 2000:
                    self.observed = self.observed[-2000:]
            else:
                self.store.archive_intent(kind, evidence)
            elapsed = (self.now() - at).total_seconds()
            quarter_left = 900 - at.minute % 15 * 60 - at.second - at.microsecond / 1e6
            wait_seconds = min(self.policy.control_period_seconds, quarter_left)
            if self.controller.discharge_increase_due:
                wait_seconds = min(wait_seconds, (self.controller.discharge_increase_due - at).total_seconds())
            if isinstance(self.actuator, GuardedActuator) and self.actuator.goe_control:
                wake = self.actuator.goe_control.next_wake(at)
                if wake:
                    wait_seconds = min(wait_seconds, (wake - at).total_seconds())
            if command.valid_until:
                until = (command.valid_until - at).total_seconds()
                if until > 0:
                    wait_seconds = min(wait_seconds, until)
            delay = max(0., wait_seconds - elapsed)
            if not pushed:
                await asyncio.sleep(delay)
                continue
            try:
                await asyncio.wait_for(self.control_changed.wait(), delay)
            except TimeoutError:
                pass

    def save_ev_task(self) -> None:
        task = json_data(self.controller.ev_task)
        if task != self.saved_ev_task:
            try:
                saved = self.store.save_ev_task(task)
            except StorageUnavailable as exc:
                self.error = str(exc)
            else:
                if saved:
                    self.saved_ev_task = task

    def goal_is_current(self, goal: Goal, at: datetime) -> bool:
        """Past departures remain relevant only while their away/unknown state continues."""
        if goal.deadline > at:
            return True
        if goal.kind != "trip":
            return False
        external = goal.withdrawal(self.policy) + (
            self.policy.arrival_reserve_km * self.policy.consumption_kwh_per_100km / 100
        ) > self.snapshot.capabilities.ev_capacity_kwh
        return external or goal.return_at is None or goal.return_at > at

    def archive_finished_goals(self, at: datetime, observed: Observation | None = None) -> None:
        """Retire manual requirements durably; calendar and routed sources own their records."""
        completed = []
        for goal in self.goals:
            if goal.id.startswith(("calendar-", "journey-", "drive-")):
                continue
            reconnected = (
                goal.kind == "trip" and observed is not None and observed.connected
                and observed.ev_state_known and goal.deadline < observed.at <= at
                and (at - observed.at).total_seconds() <= self.policy.measurement_max_age_seconds
                and observed.quality not in ("unknown", "stale", "settling")
            )
            if reconnected or not self.goal_is_current(goal, at):
                reason = "measured_return" if reconnected else "time_elapsed"
                completed.append(goal.id)
                self.store.event("goal_archived", {"goal": json_data(goal), "at": at, "reason": reason})
                self.clear_goal_issues(goal.id)
        if completed:
            self.goals = tuple(goal for goal in self.goals if goal.id not in completed)
            self.store.put("goals", self.goals)
            # Removing elapsed work does not revoke useful instructions for other goals.
            self.changed("goals_archived")

    def upsert_goal(self, data: dict[str, Any]) -> Goal:
        old = next((g for g in self.goals if g.id == data.get("id")), None)
        if str(data.get("id", "")).startswith(("calendar-", "journey-", "drive-")):
            raise ValueError("Use the Drive editor for managed trips")
        allowed = {
            "id",
            "title",
            "deadline",
            "target_soc_percent",
            "kind",
            "priority",
            "distance_km",
            "return_at",
            "earliest",
        }
        if set(data) - allowed:
            raise ValueError("Goal fields do not include authority or approval settings")
        new = Goal.from_dict(
            {**data, "id": old.id if old else uuid4().hex, "revision": old.revision + 1 if old else 1}
        )
        if new.deadline <= self.now():
            raise ValueError("Deadline must be in the future")
        self.goals = tuple(g for g in self.goals if g.id != new.id) + (new,)
        self.store.event("goal_revised" if old else "goal_created", new)
        self.store.put("goals", self.goals)
        self.clear_goal_issues(new.id)
        self.changed("goal_changed", ev=old is not None)
        return new

    def delete_goal(self, identity: str) -> None:
        if identity.startswith("drive-"):
            self.trips.delete(identity[6:])
            return
        if identity.startswith(("calendar-", "journey-")):
            raise ValueError("This trip is source-managed")
        if not any(g.id == identity for g in self.goals):
            raise KeyError(identity)
        self.store.event("goal_cancelled", next(g for g in self.goals if g.id == identity))
        self.goals = tuple(g for g in self.goals if g.id != identity)
        self.store.put("goals", self.goals)
        self.clear_goal_issues(identity)
        self.changed("goal_cancelled", ev=True)

    def clear_goal_issues(self, identity: str) -> None:
        self.store.put(
            "issues",
            {
                key: value
                for key, value in self.store.get("issues", {}).items()
                if value["goal_id"] != identity
            },
        )

    def refresh_decisions(self, at: datetime, *, publishing: bool = False) -> None:
        pending = self.pending_decision
        if not pending or pending.get("withdrawn"):
            return
        expired = any(at >= instant(row["expiry"]) for row in pending["choices"])
        changed = pending["revision"] != self.revision or pending["basis"] != self.decision_basis()
        if not pending["choices"] or expired or changed:
            self.pending_decision = dict(pending, withdrawn=True)
            self.store.put("v6.pending", self.pending_decision)
            self.store.event("options_withdrawn", dict(id=pending["decision"], at=at))
            # One follow-up to a normal solve, including readings changed during publication.
            # A moving meter must never turn that follow-up into a loop of new solves.
            if ((expired or changed) and not self.requested.is_set() and self.status != "planning"
                    and self.planning_activity.get("reason") != "options_changed"):
                self.request_plan("options_changed")
        elif publishing:
            self.store.put("v6.pending", pending)

    def ev_progress_current(self, at: datetime) -> bool:
        o = self.observation
        progress = o.ev_progress
        return bool(self.ev_valid and o.connected and o.ev_state_known
                    and (progress is None or progress.get("usable") and progress.get("valid_until")
                         and at <= instant(progress["valid_until"])))

    def retire_completed_ev_grant(self, at: datetime) -> None:
        """Only the controller retires spent permission. A dashboard read cannot consume it."""
        plan = self.accepted
        if (plan and self.conditional_valid and plan.get("grants")
                and self.revision in (plan["revision"], self.grant_revision)
                and self.ev_progress_current(at) and not required_ev_open(plan, self.observation, at)):
            self.revoked_members.add("ev")

    def applicable_grants(self, at: datetime) -> list[dict[str, Any]]:
        plan = self.accepted or {}
        if (not self.conditional_valid or not plan.get("grants")
                or self.revision not in (plan["revision"], self.grant_revision)):
            return []
        run = self.appliance_runs.run or {}
        active = set()
        if self.ev_progress_current(at) and required_ev_open(plan, self.observation, at):
            active.add("ev")
        task = plan.get("appliance") or {}
        if (run.get("id") and run["id"] == task.get("id") and run.get("revision") == task.get("revision")
                and run.get("phase") in ("queued", "starting", "running")):
            active.add("appliance/" + run["id"])
        active.difference_update(self.revoked_members)
        pending = self.pending_decision
        if pending.get("conflict"):
            if not self.common_continuation(plan, at):
                return []
            for option in pending["options"]:
                active.discard("ev" if option["kind"] == "target" else "appliance/" + option["change"])
        proof = (plan.get("execution_admission") or {}).get("residual")
        if self.live_residual and self.live_residual[0] == plan.get("id"):
            proof = self.live_residual[1]
        caps = proof.get("by_proposal", {}) if proof else {}
        return [dict(g, caps=caps[g["proposal"]]) if proof else g
                for g in plan["grants"] if g["revision"] == plan["revision"] and at < instant(g["expiry"])
                and g["members"] and active.issuperset(g["members"]) and (not proof or g["proposal"] in caps)]

    def common_continuation(self, plan: dict[str, Any], at: datetime) -> bool:
        pending = self.pending_decision
        # The options were checked under baseline caps. Match the independent
        # admission first. No proposed permission participates in that proof.
        if (self.revision != pending["revision"] or plan.get("revision") != self.revision
                or not all(at < instant(o["first_action"]) for o in pending["options"])
                or not compatible(dict(plan, grants=[]), pending["options"], at)):
            return False
        if not pending.get("reference"):
            return bool(not pending.get("withdrawn") and self.decision_basis()==pending["basis"])
        # The answer is stale. The already admitted action can survive only
        # if the common prefix still reaches every alternative with at least
        # the same quarter headroom and the same available stocks.
        ref = pending.get("reference")
        o = self.observation
        if (not ref or not pending.get("prior") or pending["prior"] != plan.get("id")
                or pending["run_revision"] != self.appliance_runs.saved["revision"]
                or not self.ess_valid or o.quality != "measured"
                or not 0 <= (at-o.at).total_seconds() <= self.policy.measurement_max_age_seconds
                or o.connected != ref["connected"] or o.ev_state_known != ref["ev_state_known"]
                or o.ev_phases != ref["ev_phases"] or not o.ev_phase_known
                or o.monthly_peak_kw != ref["monthly_peak_kw"] or o.ev_kwh != ref["ev_kwh"]
                or (o.ev_progress or {}).get("manual") != (ref.get("ev_progress") or {}).get("manual")):
            return False
        opening = instant(pending["options"][0]["opening"]["start"])
        if any(instant(option["opening"]["start"])!=opening for option in pending["options"]):
            return False
        quarter = at.replace(minute=at.minute//15*15, second=0, microsecond=0)
        if not quarter <= instant(ref["at"]) <= opening <= at or o.at < instant(ref["at"]) or o.quarter_import_kwh < ref["quarter_import_kwh"]:
            return False
        stock, prefix = ref["ess_kwh"],ref["quarter_import_kwh"]
        cursor = opening
        f = plan["flows"]
        for i,row in enumerate(plan["intervals"]):
            if instant(row["end"]) <= cursor:
                continue
            if instant(row["start"]) > cursor or row["withdrawal_kwh"] or f["ev_kw"][i]:
                return False
            until = min(at,instant(row["end"]))
            hours = (until-cursor).total_seconds()/3600
            prefix += hours*f["import_kw"][i]
            stock += hours*(f["charge"][i]-f["discharge"][i])
            cursor = until
            if cursor == at:
                break
        meter, ess = self.observation_times() or (o.at, o.at)
        if (meter < quarter or max(meter, ess) > o.at
                or (at-min(meter,ess)).total_seconds() > self.policy.measurement_max_age_seconds):
            return False
        upper = o.quarter_import_kwh + self.controller.c.grid_connection_kw*(at-meter).total_seconds()/3600
        return bool(cursor==at and upper<=prefix+1e-9 and abs(stock-o.ess_kwh)<=1e-9)

    def control_plan(self, at: datetime) -> dict[str, Any] | None:
        plan = self.accepted
        if not plan or not plan.get("grants"):
            return plan
        # The original evidence and generation stay immutable.
        proof = (plan.get("execution_admission") or {}).get("residual")
        if self.live_residual and self.live_residual[0] == plan.get("id"):
            proof = self.live_residual[1]
        return dict(plan, grants=self.applicable_grants(at), grant_generation=self.revision,
                    handover_bound=proof.get("intervening") if proof else None)

    def control_permissions(self, at: datetime) -> tuple[bool, bool, bool]:
        pending = self.pending_decision
        plan = self.accepted or {}
        conditional = self.conditional_valid and (not plan.get("grants") or bool(self.applicable_grants(at)))
        if pending.get("conflict"):
            if not self.common_continuation(plan, at):
                return False, False, False
            conditional = conditional and bool(plan.get("grants"))
            if pending.get("withdrawn") or self.decision_basis()!=pending["basis"]:
                return False, self.ess_valid, conditional
        return self.ev_valid and not self.ev_faulted, self.ess_valid, conditional

    def start_permitted(self,run:dict[str,Any],at:datetime)->bool:
        plan=self.accepted or {}
        if not plan.get("activation") or not self.ess_valid:
            return False
        if self.pending_decision.get("conflict"):
            if not self.current_choices(at) or not self.control_permissions(at)[1]:
                return False
            for option in self.pending_decision["options"]:
                if option["change"]==run["id"] or dict(option["starts"]).get(run["id"])!=run["planned_start"]:
                    return False
        outstanding = max(0., self.observation.ev_power_kw)
        if isinstance(self.actuator, GuardedActuator) and self.actuator.goe_control:
            state = self.actuator.goe_control.planning_state(at, self.observation)
            pending = state["pending"]
            if pending.get("force") or state["force"] == 2:
                amps = max(state["current_a"] or 0, pending.get("current", {}).get("value", 0))
                outstanding = max(outstanding, amps * state["phase"] * self.controller.c.voltage / 1000)
        if not plan.get("grants") and not outstanding:
            return True
        grants = self.applicable_grants(at)
        task = plan.get("appliance") or {}
        if (run.get("id"), run.get("revision")) != (task.get("id"), task.get("revision")):
            return False
        if not outstanding and len(grants) == len(plan.get("grants", ())):
            return True
        # A noninterruptible start must still fit after losing part of the envelope.
        observation = self.observation
        samples = self.observation_times()
        if samples:
            observation = replace(observation, at=min(samples[0], observation.at))
        return bool(task.get("accounting_end") and task.get("planned_start")
                    and start_fits(plan, grants, at, observation, self.policy, self.controller.c.grid_connection_kw,
                                   outstanding_ev_kw=outstanding))

    def decision_scope(self, observed: Observation | None = None) -> str:
        o = observed or self.observation
        manual = (o.ev_progress or {}).get("manual") or {}
        return encode((self.revision, self.appliance_runs.saved["revision"], o.connected,
                       o.ev_state_known, manual.get("id"), manual.get("status")))

    def visible_choices(self, at: datetime) -> list[dict[str, Any]]:
        """Only Diagnostics may show a question while its proof is being replaced."""
        pending = self.pending_decision
        if not pending or pending["revision"] != self.revision or pending.get("scope") != self.decision_scope():
            return []
        current = self.current_choices(at)
        if current:
            return current
        return [dict(row, state="rechecking") for row in pending["choices"]
                if row["state"] == "pending" and at < instant(row["expiry"])]

    def current_choices(self,at:datetime)->list[dict[str,Any]]:
        pending=self.pending_decision
        if pending.get("withdrawn"):
            return []
        if pending.get("revision")!=self.revision or pending.get("basis")!=self.decision_basis():
            return []
        return [x for x in pending["choices"] if at<instant(x["expiry"])]

    def decision_basis(self,observed:Observation|None=None)->str:
        o=observed or self.observation
        return sha256(encode((self.revision,o.connected,o.ev_state_known,o.ev_kwh,o.ess_kwh,o.monthly_peak_kw,o.quarter_import_kwh,
            (o.ev_progress or {}).get("manual"),self.appliance_runs.saved["revision"])).encode()).hexdigest()

    def approve(self,identity:str,state:str,peak:float|None,revision:int)->dict[str,Any]:
        issue=next((x for x in self.current_choices(self.now()) if x["goal_id"]==identity),None)
        if not issue or type(revision) is not int or revision!=self.revision or issue["state"]!="pending":
            raise ValueError("This option has expired or changed. Recalculate to see the latest options.")
        if issue["kind"]=="collective":
            if state not in ("granted","rejected") or peak!=issue["proposed_peak_kw"]:
                raise ValueError("The response doesn’t match the proposed limit")
            answer=dict(issue["offer"],state=state)
            previous=self.store.get("v6.answer") or {}
            grant=previous if previous.get("state")=="granted" else previous.get("grant")
            if state=="rejected" and grant and instant(grant["expiry"])>self.now():
                answer["grant"]=grant
            self.pending_decision={}
            self.store.put_states({"v6.answer":answer,"v6.pending":None})
            self.store.event("collective_response",answer)
            self.request_plan("collective_response",restart=True)
        else:
            if state!="granted" or peak is not None:
                raise ValueError("Choose only the verified deadline change")
            opt=issue["option"]
            key=opt["change"]
            if opt["kind"]=="finish":
                run=self.appliance_runs.run
                if not run or run["phase"]!="queued" or run["id"]!=key:
                    raise ValueError("Cycle changed")
                self.appliance_runs.saved["revision"]+=1
                run.update(deadline=opt["deadline"],revision=self.appliance_runs.saved["revision"],planned_start=None,plan_id=None)
                self.appliance_runs.changed("accepted_deadline")
            else:
                if not any(g.id==key and g.kind!="trip" for g in self.goals):
                    raise ValueError("Requirement changed")
                self.goals=tuple(replace(g,deadline=instant(opt["deadline"]),revision=g.revision+1) if g.id==key else g for g in self.goals)
                self.store.put("goals",self.goals)
                self.changed("accepted_deadline",ev=True)
            self.pending_decision={}
            self.store.put("v6.pending",None)
        return dict(id=identity,state=state)

    def observe(self, observation: Observation, *, live: bool = False) -> None:
        previous = self.observation
        connection = self.ha.inputs.readings.get("connected") if self.ha else None
        connection_known = not live or (connection is not None and connection.error is None and
            str(connection.value).lower() in ("on", "off", "true", "false", "connected", "disconnected"))
        if not connection_known:
            observation = replace(observation, connected=previous.connected, ev_state_known=False)
        elif not self.demo and self.ha:
            observation = self.ev_progress.update(observation, self.ha.inputs.readings.get("ev_total_kwh"),
                self.ha.entities.get("ev_total_kwh", ""), self.snapshot.capabilities, self.policy,
                self.ev_requirements(observation.at))
        self.observation = observation
        if self.demo:
            self.demo_plant.observation = observation
            if observation.connected and not previous.connected:
                self.demo_plant.unknown_return = False
        if not live:
            self.store.event("observed", observation)
        if connection_known and not observation.connected:
            earned = credit_required_work(previous, self.required_work_reference)
            self.save_required_work(close_required_work(earned, observation.at))
        elif connection_known:
            self.save_required_work(credit_required_work(observation, self.required_work_reference))
        if previous.connected != observation.connected:
            self.changed(
                "reconnected" if observation.connected else "disconnected",
                ev=True,
                ess=previous.ess_kwh > observation.ess_kwh + 0.1,
            )
        elif previous.ev_state_known != observation.ev_state_known:
            self.changed("ev_state_reconciled" if observation.ev_state_known else "ev_state_unknown", ev=True)
        elif (observation.ev_progress and previous.ev_progress
              and observation.ev_progress.get("baseline_revision", 0)
                  != previous.ev_progress.get("baseline_revision", 0)):
            # A valid new stock reference changes remaining work, not the accepted
            # task's permission. Live guards and endpoint checks still apply now.
            self.changed("ev_stock_reconciled", ev=not observation.ev_state_known)
        elif (observation.ev_progress and previous.ev_progress
              and (observation.ev_progress.get("manual") or {}).get("status")
                  != (previous.ev_progress.get("manual") or {}).get("status")):
            self.changed("manual_goal_scope_changed", ev=True)

        self.archive_finished_goals(self.now(), observed=observation)
        self.trips.project()

    def ev_requirements(self, at: datetime) -> tuple[Goal, ...]:
        requirements = {g.id: g for g in daily_goals(at, at + timedelta(hours=168), self.policy, self.goals)}
        requirements.update({g.id: g for g in self.goals if g.deadline > at})
        return tuple(sorted(requirements.values(), key=lambda g: (g.deadline, g.id)))

    def manual_view(self, at: datetime) -> dict[str, Any]:
        goals = self.ev_requirements(at)
        manual = self.ev_progress.feedback.state.get("manual")
        choices = [{**json_data(g), "target_kwh":g.target(self.snapshot.capabilities, self.policy),
                    "target_percent":g.target(self.snapshot.capabilities, self.policy) / self.snapshot.capabilities.ev_capacity_kwh * 100}
                   for g in goals]
        # Stable through ordinary counter advances; changed reference, goals or source
        # context invalidates a human draft without treating display updates as edits.
        context = sha256(encode({"revision": self.revision,
            "manual": {k: (manual or {}).get(k) for k in ("id", "enabled", "status")},
            "vehicle_kwh": self.ev_progress.feedback.state.get("vehicle_kwh"),
            "segments": self.ev_progress.state.get("segments"), "connected": self.observation.connected,
            "counter_source": self.ha.entities.get("ev_total_kwh", "") if self.ha else "",
            "capacity": self.snapshot.capabilities.ev_capacity_kwh,
            "efficiency": self.snapshot.capabilities.ev_efficiency}).encode()).hexdigest()
        return {"reference": manual, "context": context, "goals":choices, "next_goal":choices[0] if choices else None,
                "refresh": self.ev_progress.feedback.state.get("refresh"),
                "reference_age_seconds": max(0, (at - instant(manual["entered_at"])).total_seconds()) if manual else None}

    def manual_soc(self, data: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(data, dict) or type(data.get("enabled")) is not bool:
            raise ValueError("Choose a Manual SoC state")
        at = self.now()
        if not data["enabled"]:
            if set(data) != {"enabled"}:
                raise ValueError("Manual SoC off does not accept a reference")
            self.ev_progress.feedback.disable()
        else:
            if set(data) != {"enabled", "confirmed", "soc_percent", "goal_id", "goal_revision", "target_kwh", "deadline", "reference_context"} or data["confirmed"] is not True:
                raise ValueError("Enter the current SoC and confirm the next goal")
            if data["reference_context"] != self.manual_view(at)["context"]:
                raise ValueError("EV SoC or goal changed. Check both and enter the SoC again")
            value = data["soc_percent"]
            if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 100:
                raise ValueError("Enter the actual current SoC between 0 and 100%")
            reference = value / 100 * self.snapshot.capabilities.ev_capacity_kwh
            goals = self.ev_requirements(at)
            if not goals:
                raise ValueError("Add a charging goal before using Manual SoC")
            goal = next((g for g in goals if g.target(self.snapshot.capabilities, self.policy) > reference), goals[0])
            if (data["goal_id"] != goal.id or type(data["goal_revision"]) is not int
                    or data["goal_revision"] != goal.revision or data["deadline"] != goal.deadline.isoformat()
                    or type(data["target_kwh"]) not in (int, float)
                    or data["target_kwh"] != goal.target(self.snapshot.capabilities, self.policy)):
                raise ValueError("The next goal changed; review and confirm it again")
            self.ev_progress.feedback.confirm(data["soc_percent"], goal, self.observation,
                self.ha.inputs.readings.get("ev_total_kwh") if self.ha else None,
                self.ha.entities.get("ev_total_kwh", "") if self.ha else "",
                self.snapshot.capabilities, self.policy, at)
        automatic = self.ev_progress.automatic_observation
        if automatic is not None:
            self.observation = self.ev_progress.feedback.apply(automatic, at, self.policy)
        self.changed("manual_soc_confirmed" if data["enabled"] else "manual_soc_disabled", ev=True)
        return self.manual_view(at)

    def check_manual_demand(self, at: datetime) -> None:
        manual = self.ev_progress.feedback.state.get("manual", {})
        if (not manual.get("enabled") or not self.observation.connected or manual.get("status") == "unplugged"
                or manual.get("status") == "active" and manual["delivered_kwh"] < manual["quantity_kwh"] - 1e-6):
            return
        progress = self.observation.ev_progress or {}
        if (self.observation.quality == "unknown" or (at - self.observation.at).total_seconds() > self.policy.measurement_max_age_seconds
                or progress.get("counter_issue") or progress.get("counter_stalled")):
            return
        plan = self.accepted or {}
        advisory = plan.get("manual_advisory") or {}
        demand = next((d for d in advisory.get("instructions", [advisory.get("instruction")])
                       if d and instant(d["would_start"]) <= at < instant(d["instruction_end"])), None)
        if (advisory.get("status") == "checked" and demand and plan.get("revision") == self.revision
                and (at - instant(advisory["forecast_at"])).total_seconds() <= self.policy.forecast_max_age_seconds
                and instant(demand["would_start"]) <= at < instant(demand["instruction_end"])
                and any(g.id == demand["goal_id"] and g.revision == demand["revision"]
                        for g in self.ev_requirements(at))):
            self.ev_progress.feedback.request_refresh(at, demand)
            return
        # An already accepted, currently due extra instruction is direct evidence,
        # even while manual quantity guards correctly withhold its execution.
        if plan.get("revision") != self.revision:
            return
        position = next((t for t, i in enumerate(plan.get("intervals", []))
                         if instant(i["start"]) <= at < instant(i["end"])), None)
        if (position is not None and plan["flows"]["ev_kw"][position] > 1e-5):
            self.ev_progress.feedback.request_refresh(at, {"manual_id":manual["id"],
                "would_start":plan["intervals"][position]["start"], "source":"accepted", "plan_id":plan["id"]})

    async def notify_ev_feedback(self) -> None:
        self.check_manual_demand(self.now())
        feedback = self.ev_progress.feedback
        for key, body in tuple(feedback.state.get("notices", {}).items()):
            if await self.notifications.inform(key, body):
                feedback.state["notices"].pop(key, None)
                feedback.save()

    async def feedback_notification_loop(self) -> None:
        while not self.shutdown:
            await self.notify_ev_feedback()
            await asyncio.sleep(5)

    def state(self) -> dict[str, Any]:
        now = self.now()
        ha = self.live_ha
        live_inputs = (ha.live_view(now, self.snapshot.capabilities) if ha
                       else self.ha.inputs.view(now, self.snapshot.capabilities) if self.ha else None)
        activity = dict(self.planning_activity)
        started = activity.get("started_at")
        finished = activity.get("finished_at") or now
        activity["elapsed_seconds"] = max(0, (finished - started).total_seconds()) if started else 0
        planning_issue = self.store.get("planning_issue")
        ev_allowed,ess_allowed,conditional_allowed=self.control_permissions(now)
        display_plan = self.control_plan(now)
        current_goals = tuple(goal for goal in self.goals if self.goal_is_current(goal, now))
        requirements = []
        for goal in daily_goals(now, now + timedelta(hours=168), self.policy, self.goals):
            requirements.append(goal)
        warning = progress_warning(self.observation, now, (*current_goals, *requirements),
                                   self.ha.entities.get("ev_soc") if self.ha else None)
        issues = self.visible_choices(now)+list(self.store.get("issues", {}).values()) + (
            [planning_issue] if planning_issue else [])
        statuses = {(g["id"], g["revision"]): g.get("status") for g in (self.accepted or {}).get("goals", [])}
        display_issues = []
        for issue in issues:
            status = statuses.get((issue.get("goal_id"), issue.get("revision")))
            dependency = issue.get("state") == "reconciliation_required" and (
                issue.get("progress_cause") == "progress" or status in ("progress_unavailable", "reference_required")
                or warning is not None and warning["cause"] == "post_trip"
                and (issue.get("progress_cause") == "post_trip" or status == "unknown"))
            if not dependency:
                display_issues.append(issue)
        if warning:
            display_issues.insert(0, warning)
        return {
            "version": __version__,
            "daily_estimate": self.daily_estimates.view(now),
            "status": self.status,
            "planning_activity": json_data(activity),
            "planning_failure": self.planning_failure,
            "plan_accepted_at": self.plan_accepted_at,
            "error": self.error or self.store.archive_error,
            "revision": self.revision,
            "now": now.isoformat(),
            "demo": self.demo,
            "control_enabled": bool(getattr(self.actuator, "enabled", False)),
            "hardware_control": self.hardware.state() if self.hardware else None,
            "ev_control": self.hardware.ev_state() if self.hardware else None,
            "actuator_health": {
                "delivery_fault": bool(getattr(self.actuator, "delivery_fault", False)),
                "preparing_phase": (getattr(self.actuator, "target_phase", None)
                                    or getattr(self.actuator, "awaiting_phase", None)),
            },
            "ev_incident": self.ev_faults.current if self.ev_faults else None,
            "phase_selector": ({"value": self.actuator.charger.rows.get("phase", {}).get("state"),
                                "options": ["1", "2"] if self.actuator.charger.issue(now) is None else []}
                               if isinstance(self.actuator, GuardedActuator) and self.actuator.charger else None),
            "charger": ({**self.actuator.charger.view(now), "control": self.actuator.goe_control.status,
                         "activity": self.actuator.goe_control.view(now, self.observation, self.current_command)}
                        if isinstance(self.actuator, GuardedActuator) and self.actuator.charger
                        and self.actuator.goe_control else None),
            "provenance": self.snapshot.provenance,
            "forecast_status": getattr(self.forecast, "status", {}),
            "appliance_run": self.appliance_runs.view(),
            "observation": json_data(self.observation),
            "live_inputs": live_inputs,
            "capabilities": json_data(self.snapshot.capabilities),
            "policy": json_data(self.policy),
            "goals": [json_data(goal) for goal in current_goals],
            "schedule_goals": [json_data(goal) for goal in (*current_goals, *requirements)],
            "trip_calendar": self.trips.status(),
            "accepted": {k:v for k,v in display_plan.items() if k not in ("evidence","execution","events","windows")} if display_plan else None,
            "ev_plan_valid": ev_allowed,
            "plan_authority": {"ev": ev_allowed, "ess": ess_allowed,
                               "conditional": conditional_allowed},
            "strategic": self.store.get("v6.strategic",{}),
            "strategic_pending": self.explanation is not None and not self.explanation.done(),
            "ev_manual": self.manual_view(now),
            "ev_progress_usable": None if self.observation.ev_progress is None else bool(
                self.observation.ev_progress.get("usable") and self.observation.ev_progress.get("valid_until")
                and now <= instant(self.observation.ev_progress["valid_until"])) ,
            "display_issues": display_issues,
            "plan_recovery": self.plan_recovery.view(),
            "issues": issues,
            "command": self.last_command,
            "observed": self.observed,
            "ess_strategies": self.ess_history.recent,
            "control_max_seconds": max(self.response_seconds, default=0),
        }
