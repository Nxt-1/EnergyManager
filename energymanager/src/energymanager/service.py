"""Event-loop owner of state, isolated planning, approval revisions and atomic adoption."""

from __future__ import annotations

import asyncio
import math
from hashlib import sha256
import aiohttp
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from time import monotonic
from typing import Any
from uuid import uuid4

from . import __version__
from .control import Actuator, Command, FakeActuator, FastControl, GuardedActuator
from .adapters import ForecastSource, HomeAssistantAdapter, JsonForecastAdapter
from .domain import Goal, Observation, PeakPermission, Policy, Snapshot, daily_goals, instant, json_data
from .publication import admit, check_execution_context
from .ev_progress import EVProgress, progress_warning
from .required_work import capture_required_work, close_required_work, credit_required_work
from .execution import freeze_execution
from .demo_plant import DemoPlant
from .forecasts import demo_snapshot
from .store import StorageUnavailable, Store, encode
from .notifications import Notifications
from .measured_peaks import MeasuredPeaks
from .deadline_warnings import DeadlineWarnings, retain_checked_fallback
from .worker import PlanningWorker, PlanningOverrun, WorkerExited
from .hardware import HardwareControl
from .calendars import CalendarSync
from .journeys import Journeys
from .trip_calendar import TripCalendar
from .ev_faults import EVFaults
from .daily_estimates import DailyEstimates
from .plan_recovery import PlanRecovery
from .planner import plan_default_snapshot, plan_joint_snapshot
from .live_peak import DirectPeak
from .measurements import HousePowerMismatch
from .graph_history import graph_sources, graph_values
from .replanning import ReplanningEvidence
from .appliance_profiles import ApplianceProfiles
from .appliance_runs import ApplianceRuns
from .forecast_service import InstallationForecast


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
        self.ha, self.forecast = ha, forecast
        self.forecast_data: dict[str, Any] | None = None
        self.input_task: asyncio.Task[None] | None = None
        self.forecast_task: asyncio.Task[None] | None = None
        self.learning_task: asyncio.Task[None] | None = None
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
        self.accepted: dict[str, Any] | None = store.get("accepted")
        self.ev_valid = False  # Restart must reconcile measured state before using recorded commands.
        self.ess_valid = False
        self.conditional_valid = False
        self.protective_tasks: set[asyncio.Task[None]] = set()
        self.status = "starting"
        self.error: str | None = None
        self.controller = FastControl(self.snapshot.capabilities, self.snapshot.policy, store.get("ev_task"))
        self.saved_ev_task = json_data(self.controller.ev_task)
        reserve_use = store.get("ess_reserve_used_at")
        self.saved_reserve_used_at = reserve_use
        self.controller.ess_reserve.used_at = instant(reserve_use) if reserve_use else None
        self.actuator: Actuator = FakeActuator()
        self.worker: PlanningWorker | None = None
        self.active_calculation: asyncio.Task[dict[str, Any]] | None = None
        self.calculating_revision: int | None = None
        self.planning_request_id = uuid4().hex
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
        self.notifications = Notifications(store)
        self.measured_peaks = MeasuredPeaks(self)
        self.deadline_warnings = DeadlineWarnings(self)
        self.deadline_activation_key: str | None = None
        self.hardware: HardwareControl | None = None
        self.configuration_error: str | None = None
        self.journeys: Journeys | None = None
        self.calendars: CalendarSync | None = None
        self.trips = TripCalendar(self)
        self.calendar_items: dict[str, dict[str, Any]] = {}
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
        if self.calendars:
            self.calendars.start()
        self.worker = PlanningWorker(plan_default_snapshot)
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
        elif not self.configuration_error:
            self.request_plan("startup")
        if self.journeys:
            self.journeys.start()
        if self.ev_faults:
            self.ev_faults.start()
        self.appliance_profiles.start()
        self.measured_peaks.start()
        self.deadline_warnings.start()

    async def close(self) -> None:
        self.shutdown = True
        await self.trips.close()
        await self.measured_peaks.close()
        await self.deadline_warnings.close()
        await self.appliance_profiles.close()
        await self.daily_estimates.close()
        if self.journeys:
            await self.journeys.close()
        if self.ev_faults:
            await self.ev_faults.close()
        if self.calendars:
            await self.calendars.close()
        if self.hardware:
            await self.hardware.close()
        self.revision += 1
        at = self.now()
        live_tasks = (self.control_task, self.input_task, self.forecast_task,
                      self.learning_task, self.plan_recovery.archive_task, *self.dispatch_tasks.values())
        for task in live_tasks:
            if task:
                task.cancel()
        await asyncio.gather(
            *(t for t in live_tasks if t),
            return_exceptions=True,
        )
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
        command = self.controller.tick(
            self.observation,
            at,
            self.accepted,
            self.revision,
            self.ev_valid,
            self.ess_valid,
            self.conditional_valid,
        )
        command = replace(command, reason=f"Affected instruction revoked: {reason}")
        self.save_ev_task()
        try:
            await self.actuator.apply(command, self.revision, self.observation)
        except (OSError, RuntimeError) as exc:
            self.store.event("protective_dispatch_error", {"reason": str(exc)})
        if command.generation == self.revision:
            self.current_command = command
            self.last_command = json_data(command)
            self.store.event("protective_command", command)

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
        if self.forecast_data is not None:
            prepared = JsonForecastAdapter.snapshot(
                self.forecast_data,
                self.observation,
                self.snapshot.capabilities,
                self.policy,
                self.goals,
                self.revision,
                self.now(),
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
        daily_approvals = self.store.get("daily_approvals", {})
        goals = tuple(
            Goal.from_dict(daily_approvals[g.id])
            if g.id in daily_approvals and daily_approvals[g.id]["revision"] == g.revision
            else g
            for g in prepared.goals
        )
        prepared = self.replanning.adjusted(prepared)
        if not self.observation.ev_state_known:
            prepared = replace(prepared, intervals=tuple(replace(i, available=False,
                withdrawal_kwh=0.0, ev_state_known=False) for i in prepared.intervals))
        manual = (self.observation.ev_progress or {}).get("manual") or {}
        if manual.get("enabled"):
            deadline = instant(manual["goal"]["deadline"])
            prepared = replace(prepared, intervals=tuple(replace(i, available=False,
                withdrawal_kwh=0.0, ev_state_known=False) if i.start >= deadline else i for i in prepared.intervals))
        appliance = self.appliance_runs.context()
        if (appliance and isinstance(self.forecast,InstallationForecast)
                and (self.forecast_data is None or self.forecast_data.get("background_meter") != self.forecast.background.meter)):
            raise ValueError("Waiting for a measured dishwasher-separated background forecast")
        prepared = replace(
            prepared,
            observation=self.observation,
            goals=goals,
            peak_permissions=tuple(
                PeakPermission.from_dict(g) for g in self.store.get("peak_permissions", {}).values()
            ),
            appliance=appliance,
        )
        at = prepared.intervals[0].start
        charger = (self.actuator.goe_control.planning_state(at, self.observation)
                   if isinstance(self.actuator, GuardedActuator) and self.actuator.goe_control
                   else {"phase": self.observation.ev_phases})
        old = self.accepted if self.ev_valid and self.accepted and "flows" in self.accepted else None
        if self.controller.ev_task and self.controller.ev_task.get("completed"):
            old = None  # A completed task cannot reappear as frozen positive delivery after a stock correction.
        if old and self.controller.deadline_execution.active:
            old = self.controller.deadline_execution.select(old, self.observation, at, self.ev_valid)
        reserve = self.controller.ess_reserve.snapshot(at, prepared.observation.ess_kwh,
                                                       prepared.capabilities.ess_automatic_kwh)
        v5 = (self.worker is None or self.worker.calculate in (plan_default_snapshot, plan_joint_snapshot))
        v5 = v5 and not manual.get("enabled")
        previous_work = self.required_work_reference or {}
        boundaries = tuple(instant(item["reference_deadline"])
                           for item in previous_work.get("origins", ())) if v5 else ()
        if reserve:
            boundaries += (instant(reserve["solar_wait_until"]),)
        frozen = freeze_execution(prepared, old, charger, decision_boundaries=boundaries,
                                  carry_ev_acknowledgements=v5)
        reference = capture_required_work(frozen, self.required_work_reference)
        self.save_required_work(reference)
        open_reference = reference if reference and "closed_at" not in reference else None
        if frozen.execution is not None and (open_reference or reserve):
            execution = dict(frozen.execution)
            if open_reference:
                execution["required_work_reference"] = open_reference
            if reserve:
                execution["ess_reserve_recovery"] = reserve
            return replace(frozen, execution=execution)
        return frozen

    def save_required_work(self, reference: dict[str, Any] | None) -> None:
        if reference != self.required_work_reference and self.store.save_required_work(reference):
            self.required_work_reference = reference

    def configure_input_entities(self) -> None:
        ha = self.live_ha
        if not ha:
            return
        entities = {*ha.entities.values(), "zone.home"}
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

    def inputs_changed(self, entities: set[str], received_at: datetime) -> None:
        if self.shutdown or not self.ha:
            return
        self.ha.update_inputs(entities, received_at)
        if not self.ha.subscription.ready:
            self.ev_valid = self.ess_valid = self.conditional_valid = False
            self.observation = replace(self.observation, quality="unknown")
            self.dispatch_pending.clear()
            if isinstance(self.actuator, GuardedActuator):
                self.actuator.ev_epoch += 1
                self.actuator.ess_ack = None
                self.actuator.ess_sent_at = self.actuator.ev_sent_at = None
                if self.actuator.goe_control:
                    self.actuator.zero_since = self.actuator.goe_control.stop_observed_at = None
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
            self.observation = replace(previous, quality="unknown")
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
                correction_observation = observation
                if isinstance(self.forecast, InstallationForecast) and self.forecast.background.meter:
                    background = self.forecast.background.matched(observation)
                    correction_observation = (replace(observation, house_kw=background) if background is not None
                                              else replace(observation, quality="unknown"))
                correction = self.replanning.forecast(correction_observation, prepared)
                self.snapshot = self.replanning.adjusted(prepared)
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

    async def calculate_plan(self, snapshot: Snapshot, request_id: str, deadline: float) -> dict[str, Any]:
        if self.worker is None:
            self.worker = PlanningWorker(plan_default_snapshot)

        def progress(stage: str) -> None:
            if request_id == self.planning_request_id:
                self.planning_activity.update(stage=stage)

        return await self.worker.run(json_data(snapshot), progress, deadline=deadline)

    async def run_calculation(self, snapshot: Snapshot, deadline: float | None = None) -> dict[str, Any] | None:
        if deadline is None:
            deadline = self.start_planning(snapshot.policy.planning_budget_seconds)
        request_id = self.planning_request_id
        if self.worker:
            self.worker.checked_candidate = None
        if monotonic() >= deadline:
            raise PlanningOverrun("Planning request exhausted its budget before the worker started")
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
                raise PlanningOverrun("Planning request exceeded the whole-request time limit")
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
            except StorageUnavailable as exc:
                self.status, self.error = "storage_unavailable", str(exc)
                self.finish_planning("error")
                self.requested.set()
                await asyncio.sleep(5)
                continue
            except (ValueError, KeyError) as exc:
                self.status, self.error = "inputs_unavailable", str(exc)
                self.finish_planning("error")
                self.store.event("snapshot_error", {"reason": self.error})
                await self.planning_retry_failed(self.error)
                continue
            self.status = "planning"
            try:
                result = await self.run_calculation(snapshot, deadline)
            except PlanningOverrun as exc:
                await self.planning_overrun(snapshot, str(exc))
                continue
            except WorkerExited as exc:
                self.status, self.error = "solver_error", str(exc)
                self.finish_planning("error")
                await self.archive_checked_candidate(snapshot, "interrupted_candidate")
                self.store.event("worker_restarted", {"reason": str(exc)})
                await self.planning_retry_failed(self.error)
                await asyncio.sleep(1)
                if not self.requested.is_set():
                    self.request_plan("worker_restarted")
                continue
            except (RuntimeError, ValueError, OSError) as exc:
                self.status, self.error = "solver_error", str(exc)
                self.finish_planning("error")
                await self.archive_checked_candidate(snapshot, "interrupted_candidate")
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
            self.planning_activity.update(state="checking", stage="validation")
            effective = snapshot
            try:
                if result.get("valid"):
                    if result.get("effective_snapshot"):
                        effective = Snapshot.from_dict(result["effective_snapshot"])
                    check_execution_context(snapshot, effective, result)
                    retain_checked_fallback(result, self.accepted, effective)
                    result, errors = admit(effective, result, self.observation, self.now(),
                                           previous_plan=self.accepted, original_snapshot=snapshot)
                else:
                    errors = [result.get("reason", "No incumbent")]
            except (ValueError, KeyError, TypeError, AttributeError) as exc:
                errors = [str(exc)]
            if monotonic() >= deadline:
                await self.planning_overrun(snapshot, "Planning request expired during admission", result)
                continue
            if errors:
                await self.archive_checked_candidate(snapshot, "rejected_request_candidate")
                if result.get("appliance_conflict"):
                    self.appliance_runs.accepted(result)
                result["publication_errors"] = errors
                if not await self.record_decision(snapshot, result, "rejected"):
                    continue
                self.finish_planning("error")
                self.status, self.error = (
                    "publication_rejected" if result.get("valid") else result["status"],
                    errors[0],
                )
                await self.reject_plan(result, errors)
                continue
            if result.get("planning_model") == "v5_joint" or result.get("planning_route"):
                if not await self.record_admission(snapshot, result, deadline, input_epoch, effective):
                    continue
            else:
                self.plan_recovery.stamp(result)
                if not await self.record_decision(snapshot, result, "accepted"):
                    continue
            if request_id != self.planning_request_id:
                continue
            if not self.admission_current(snapshot, input_epoch):
                self.request_plan("acceptance_authority_changed")
                continue
            self.plan_recovery.accepted(result)
            self.accepted, self.snapshot = result, snapshot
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
            self.ev_valid = self.observation.connected and self.observation.ev_state_known
            self.ess_valid = True
            self.conditional_valid = True
            self.control_changed.set()
            self.status, self.error = "ready", None
            self.finish_planning("ready")
            self.resolve_planning_issue(result["id"])
            self.update_issues(result)
            self.deadline_warnings.update(result)
            await self.deadline_warnings.deliver()
            await self.notify_permission_issues()
            for reason in result["reasons"]:
                if reason["kind"] == "peak_precharge":
                    await self.notifications.inform(
                        "peak-precharge",
                        {
                            **reason,
                            "peak_kw": result["summary"]["peak_kw"],
                            "avoided_peak_kw": reason.get(
                                "counterfactual_peak_kw", result["reference_summary"]["peak_kw"]
                            ),
                            "day": result["intervals"][0]["start"][:10],
                        },
                    )

    def admission_current(self, snapshot: Snapshot, input_epoch: int | None) -> bool:
        ha = self.live_ha
        return (not self.shutdown and self.revision == snapshot.revision
                and (ha is None or (ha.subscription.ready and ha.subscription.epoch == input_epoch
                                   and self.observation.quality == "measured")))

    async def record_admission(
        self, snapshot: Snapshot, result: dict[str, Any], deadline: float, input_epoch: int | None,
        effective: Snapshot | None = None,
    ) -> bool:
        """Give restart authority only after observing the candidate archive in time."""
        request_id = self.planning_request_id
        audited = effective or snapshot
        try:
            check_execution_context(snapshot, audited, result)
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            self.status, self.error = "publication_rejected", str(exc)
            self.finish_planning("error")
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
                                 original_snapshot=snapshot)
        if monotonic() >= deadline:
            await self.planning_overrun(snapshot, "Planning request expired during final admission validation")
            return False
        if errors or not current():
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
                saved = await asyncio.to_thread(self.store.decision, admitted["id"], separate_connection=True)
            except (StorageUnavailable, TimeoutError):
                saved = None
            activated = bool(saved and saved["disposition"] == "accepted" and saved["result"] == admitted)
        if request_id != self.planning_request_id:
            return False
        # An authorized commit may have a delayed acknowledgement. Reconcile its
        # durable outcome instead of discarding it based on the acknowledgement time.
        if not activated and monotonic() >= deadline:
            await self.planning_overrun(snapshot, "Planning request expired before durable activation")
            return False
        if not activated or not current():
            self.request_plan("activation_unconfirmed")
            return False
        result.update(admitted)
        return True

    def finish_late_decision_write(self, writer: asyncio.Task[str]) -> None:
        if not writer.cancelled() and (error := writer.exception()) is not None:
            writer.get_loop().call_exception_handler({"message": "Checked decision archive failed", "exception": error})

    async def planning_overrun(self, snapshot: Snapshot, reason: str, result: dict[str, Any] | None = None) -> None:
        self.status, self.error = "planning_overrun", reason
        self.finish_planning("unresolved")
        self.store.event("planning_overrun", {"reason": reason, "snapshot_id": snapshot.id,
                                             "request_id": self.planning_request_id,
                                             "budget_seconds": snapshot.policy.planning_budget_seconds})
        if result is not None:
            await self.record_decision(snapshot, result, "expired")
        else:
            await self.archive_checked_candidate(snapshot, "expired_candidate")
        await self.planning_retry_failed(reason)

    async def archive_checked_candidate(self, snapshot: Snapshot, disposition: str) -> None:
        if not self.worker or (witness := self.worker.checked_candidate) is None:
            return
        self.worker.checked_candidate = None
        if (witness.get("input_digest") == snapshot.digest and witness.get("snapshot_id") == snapshot.id
                and witness.get("validation", {}).get("passed")):
            await self.record_decision(snapshot, witness, disposition)

    async def record_decision(self, snapshot: Snapshot, result: dict[str, Any], disposition: str) -> bool:
        try:
            self.store.record(snapshot, result, disposition)
        except StorageUnavailable as exc:
            self.status, self.error = "storage_unavailable", str(exc)
            self.finish_planning("error")
            self.requested.set()
            await asyncio.sleep(5)
            return False
        return True

    def resolve_planning_issue(self, decision_id: str) -> None:
        if self.store.get("planning_issue"):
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
                 "text": (f"Plan could not be updated: {errors[0]}. Previous instructions continue only while valid. "
                          + ("One automatic recalculation is in progress." if attempts == 1 else
                             "Automatic recalculation did not resolve this. Inspect the decision evidence. "
                             "This rejection is not a request to approve a higher peak.")),
                 "notification": previous.get("notification", "waiting_for_retry")}
        self.store.put("planning_issue", issue)
        self.store.event("planning_rejected", issue)
        if attempts == 1:
            self.request_plan("planning_retry")
        else:
            delivered = await self.notifications.inform(f"planning:{issue['id']}", {
                "kind": "planning_rejected",
                "message": ("EnergyManager could not update the charging plan after an automatic retry: "
                            f"{issue['first_reason']}. Previous instructions continue only while valid. "
                            "Open Decisions needing attention for details; no higher peak has been approved.")})
            issue["notification"] = ("delivered" if self.notifications.target else "local_only") if delivered else "retrying"
            self.store.put("planning_issue", issue)

    async def notify_permission_issues(self) -> None:
        """Notify only for demonstrated, revision-scoped permission proposals."""
        issues = self.store.get("issues", {})
        for issue in issues.values():
            if issue.get("state") != "pending" or not issue.get("proposed_peak_kw"):
                continue
            title = next((g.title for g in self.snapshot.goals if g.id == issue["goal_id"]),
                         "Battery peak strategy" if issue.get("kind") == "ess_peak" else "EV goal")
            peak = round(issue["proposed_peak_kw"], 1)
            delivered = await self.notifications.inform(f"permission:{issue['goal_id']}:{issue['revision']}", {
                "kind": "permission_required", "goal_id": issue["goal_id"], "revision": issue["revision"],
                "peak_kw": peak, "message": (f"{title} needs your decision about a {peak * 1000:.0f} W "
                    "quarter-hour import ceiling. Open Decisions needing attention to approve or reject. "
                    "Permitted charging continues while waiting.")})
            issue["notification"] = ("delivered" if self.notifications.target else "local_only") if delivered else "retrying"
        self.store.put("issues", issues)

    def update_issues(self, plan: dict[str, Any]) -> None:
        issues = self.store.get("issues", {})
        proposals = {p["goal_id"]: p for p in plan.get("permission_proposals", [])}
        for goal in plan["goals"]:
            key = f"{goal['id']}:{goal['revision']}"
            if goal.get("status") == "manual_reference_required":
                continue  # Scope-limited future results are not separate source incidents.
            if goal["shortfall_kwh"] is None:
                issues[key] = {
                    "goal_id": goal["id"],
                    "revision": goal["revision"],
                    "state": "reconciliation_required",
                    "progress_cause": "progress" if goal["status"] == "progress_unavailable" else "post_trip",
                    "shortfall_kwh": None,
                    "proposed_peak_kw": None,
                    "text": ("EV progress unavailable. Restore the total-energy sensor or fresh vehicle SoC; ESS continues."
                             if goal["status"] == "progress_unavailable" else
                             "Post-trip battery state is unknown. Reconnection measurement is required before dependent charging can execute."),
                }
            elif goal["shortfall_kwh"] > 2e-5:
                issues[key] = {
                    "goal_id": goal["id"],
                    "revision": goal["revision"],
                    "state": goal["approval_state"],
                    "shortfall_kwh": goal["shortfall_kwh"],
                    "text": "Forecast shortfall. No higher-permission plan has been demonstrated to meet this goal; useful permitted work continues.",
                    "proposed_peak_kw": None,
                }
                if goal["id"] in proposals:
                    issues[key] = proposals[goal["id"]]
            elif key in issues:
                del issues[key]
        active = {f"{g['id']}:{g['revision']}" for g in plan["goals"]}
        for proposal in plan.get("permission_proposals", []):
            if proposal.get("kind") == "ess_peak":
                key = f"{proposal['goal_id']}:{proposal['revision']}"
                issues[key] = proposal
                active.add(key)
        self.store.put("issues", {key: value for key, value in issues.items() if key in active})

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
                or manual["delivered_kwh"] >= manual["quantity_kwh"] or observation.ev_kwh >= manual["limit_kwh"]):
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
                       reason="Guarded one-time fixed-phase request")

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
        command = self.controller.tick(self.observation, at, self.accepted, self.revision,
                                       self.ev_valid, self.ess_valid, self.conditional_valid,
                                       direct=direct, require_direct=require_direct)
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
                fields = ("generation", "plan_id", "current_a", "phases", "prepare_phase", "target_kwh")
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
                        await actuator.apply_ev(command, self.revision, observation)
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
        if isinstance(self.actuator, GuardedActuator):
            ess_sent_at, ev_sent_at = self.actuator.ess_sent_at, self.actuator.ev_sent_at
        return ha.direct_peak(self.snapshot.capabilities, at, ess_sent_at, ev_sent_at=ev_sent_at), True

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
            self.controller.appliance_peak_limit = self.appliance_runs.peak_limit()
            command = self.controller.tick(
                self.observation,
                at,
                self.accepted,
                self.revision,
                self.ev_valid,
                self.ess_valid,
                self.conditional_valid,
                direct=direct,
                require_direct=require_direct,
            )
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
            used_at = self.controller.ess_reserve.used_at
            reserve_use = used_at.isoformat() if used_at else None
            if reserve_use != self.saved_reserve_used_at:
                try:
                    if self.store.save_ess_reserve_use(reserve_use):
                        self.saved_reserve_used_at = reserve_use
                        if self.accepted and self.accepted.get("planning_model") == "v5_joint":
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
            activation = self.controller.deadline_execution.activation_key
            if activation is not None and activation != self.deadline_activation_key:
                self.deadline_activation_key = activation
                self.store.event("deadline_fallback_activated", {"scope": activation, "plan_id": command.plan_id, "at": at})
                self.request_plan("deadline_fallback_activated")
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
            if command.valid_until and command.ess_kw:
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
            if goal.id.startswith(("calendar-", "journey-")) or (
                self.journeys and goal.id in self.journeys.requests
            ):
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
        if (str(data.get("id", "")).startswith(("calendar-", "journey-", "drive-"))
                or self.journeys and data.get("id") in self.journeys.requests):
            raise ValueError("Use the routed journey editor for managed trips")
        if old and old.id.startswith("calendar-"):
            raise ValueError("This journey is managed by its calendar; change the source event or calendar link")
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
        if self.journeys and identity in self.journeys.requests and not identity.startswith("calendar-"):
            self.journeys.delete(identity)
            return
        if identity.startswith("calendar-"):
            raise ValueError("This journey is managed by its calendar; remove the source event or calendar link")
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

    def approval_issue_state(self, identity: str, state: str) -> None:
        issues = self.store.get("issues", {})
        for issue in issues.values():
            if issue["goal_id"] == identity:
                issue["state"] = state
        self.store.put("issues", issues)

    def approve(self, identity: str, state: str, peak: float | None, revision: int) -> Goal | PeakPermission:
        if state not in ("granted", "rejected"):
            raise ValueError("Unknown approval action")
        if identity.startswith("ess-peak-"):
            issue = next((i for i in self.store.get("issues", {}).values() if i["goal_id"] == identity), None)
            if issue is None:
                raise KeyError(identity)
            if revision != issue["revision"] or issue["forecast_id"] != self.snapshot.forecast_id:
                raise ValueError("ESS permission belongs to an obsolete forecast")
            if peak is None or not 0 < peak <= self.snapshot.capabilities.grid_connection_kw:
                raise ValueError("Invalid ESS approved ceiling")
            permission = PeakPermission.from_dict(
                {
                    "id": identity,
                    "forecast_id": issue["forecast_id"],
                    "deadline": issue["deadline"],
                    "peak_kw": peak,
                    "state": state,
                    "revision": revision,
                }
            )
            permissions = self.store.get("peak_permissions", {})
            permissions[identity] = json_data(permission)
            self.store.put("peak_permissions", permissions)
            self.store.event("ess_approval", permission)
            self.approval_issue_state(identity, state)
            self.changed("ess_approval_changed", ess=state == "rejected")
            return permission
        old = next((g for g in self.goals + self.snapshot.goals if g.id == identity), None)
        if old is None:
            raise KeyError(identity)
        if old.revision != revision:
            raise ValueError("Approval belongs to an obsolete goal revision")
        if state == "granted" and (
            peak is None or not 0 < peak <= self.snapshot.capabilities.grid_connection_kw
        ):
            raise ValueError("Invalid approved peak")
        new = replace(
            old,
            approval_state=state if state == "granted" or old.approval_state != "granted" else "granted",
            approved_peak_kw=peak if state == "granted" else old.approved_peak_kw,
            rejected_peak_kw=peak if state == "rejected" else None,
            approval_revision=old.revision,
        )
        self.goals = tuple(new if g.id == identity else g for g in self.goals)
        if old.kind == "daily":
            approvals = self.store.get("daily_approvals", {})
            approvals[identity] = json_data(new)
            self.store.put("daily_approvals", approvals)
        self.store.put("goals", self.goals)
        self.store.event("approval", new)
        self.approval_issue_state(identity, state)
        self.changed("approval_changed", ev=state == "rejected")
        return new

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
                raise ValueError("Enter current SoC and explicitly confirm the displayed next goal")
            if data["reference_context"] != self.manual_view(at)["context"]:
                raise ValueError("EV reference context changed; review current feedback and enter a new value")
            value = data["soc_percent"]
            if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 100:
                raise ValueError("Enter the actual current SoC between 0 and 100%")
            reference = value / 100 * self.snapshot.capabilities.ev_capacity_kwh
            goals = self.ev_requirements(at)
            if not goals:
                raise ValueError("No existing future EV goal to confirm")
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
        advisory = plan.get("manual_advisory", {})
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
        if (position is not None and sum(plan["flows"][k][position] for k in ("pv_ev", "grid_ev", "solar_dis_ev")) > 1e-5):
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
        daily_approvals = self.store.get("daily_approvals", {})
        current_goals = tuple(goal for goal in self.goals if self.goal_is_current(goal, now))
        requirements = []
        for goal in daily_goals(now, now + timedelta(hours=168), self.policy, self.goals):
            approved = daily_approvals.get(goal.id)
            requirements.append(Goal.from_dict(approved) if approved and approved["revision"] == goal.revision else goal)
        warning = progress_warning(self.observation, now, (*current_goals, *requirements),
                                   self.ha.entities.get("ev_soc") if self.ha else None)
        issues = list(self.store.get("issues", {}).values()) + self.deadline_warnings.view() + (
            [planning_issue] if planning_issue else [])
        statuses = {(g["id"], g["revision"]): g.get("status") for g in (self.accepted or {}).get("goals", [])}
        display_issues = []
        for issue in issues:
            status = statuses.get((issue.get("goal_id"), issue.get("revision")))
            dependency = issue.get("state") == "reconciliation_required" and (
                issue.get("progress_cause") == "progress" or status in ("progress_unavailable", "manual_reference_required")
                or warning is not None and warning["cause"] == "post_trip"
                and (issue.get("progress_cause") == "post_trip" or status == "unknown_return_state"))
            if not dependency:
                display_issues.append(issue)
        if warning:
            display_issues.insert(0, warning)
        return {
            "version": __version__,
            "daily_estimate": self.daily_estimates.view(now),
            "status": self.status,
            "planning_activity": json_data(activity),
            "error": self.error or self.store.archive_error,
            "revision": self.revision,
            "now": now.isoformat(),
            "demo": self.demo,
            "control_enabled": bool(getattr(self.actuator, "enabled", False)),
            "hardware_control": self.hardware.state() if self.hardware else None,
            "ev_control": self.hardware.ev_state() if self.hardware else None,
            "actuator_health": {
                "delivery_fault": bool(getattr(self.actuator, "delivery_fault", False)),
                "write_failures": getattr(self.actuator, "failures", 0),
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
            "goals": [{**json_data(goal), **({"calendar": self.calendar_items[goal.id]}
                       if goal.id in self.calendar_items else {})} for goal in current_goals],
            "schedule_goals": [{**json_data(goal), **({"calendar": self.calendar_items[goal.id]}
                                if goal.id in self.calendar_items else {})} for goal in (*current_goals, *requirements)],
            "calendars": self.calendars.status() if self.calendars else [],
            "trip_calendar": self.trips.status(),
            "routes": self.journeys.status() if self.journeys else {"items": []},
            "accepted": self.accepted,
            "ev_plan_valid": self.ev_valid,
            "plan_authority": {"ev": self.ev_valid, "ess": self.ess_valid,
                               "conditional": self.conditional_valid},
            "deadline_execution": {"active": self.controller.deadline_execution.active,
                                   "plan_id": self.controller.deadline_execution.plan_id},
            "ev_manual": self.manual_view(now),
            "ev_progress_usable": None if self.observation.ev_progress is None else bool(
                self.observation.ev_progress.get("usable") and self.observation.ev_progress.get("valid_until")
                and now <= instant(self.observation.ev_progress["valid_until"])) ,
            "display_issues": display_issues,
            "plan_recovery": self.plan_recovery.view(),
            "issues": issues,
            "command": self.last_command,
            "observed": self.observed,
            "control_max_seconds": max(self.response_seconds, default=0),
        }
