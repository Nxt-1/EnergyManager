"""Persistent Ready handoff, conflict decisions and feedback-reconciled Bosch execution."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import uuid4
from zoneinfo import ZoneInfo

from .bosch import IDLE
from .domain import instant

if TYPE_CHECKING:
    from .service import Application


class ApplianceRuns:
    def __init__(self, app: Application) -> None:
        self.app = app
        self.key = "appliance_run_"+("demo" if app.demo else "configured")
        self.saved: dict[str,Any] = app.store.get(self.key,{"revision":1,"run":None,"idle":None})
        run = self.run
        if run and run["phase"] == "queued" and (profile := run.get("profile")):
            # Reuse normal profile refresh for old curves the planner cannot put on its clock.
            if any(timedelta(seconds=p["seconds"]).total_seconds() != p["seconds"] for p in profile["points"]):
                profile.pop("selection_signature", None)
        self.reconciled = False
        self.last_eligibility: tuple[Any,...] | None = None
        self.last_notice: datetime | None = None
        self.error: str | None = None
        self.manual: dict[str,Any] | None = None

    @property
    def run(self) -> dict[str,Any] | None:
        return self.saved["run"]

    def persist(self) -> None:
        self.app.store.put(self.key,self.saved)

    def changed(self, reason: str) -> None:
        self.persist()
        self.app.changed(reason)
        self.app.request_plan(reason)

    def revision(self, body: dict[str,Any]) -> None:
        if type(body.get("revision")) is not int or body["revision"] != self.saved["revision"]:
            raise ValueError("Dishwasher request changed; refresh before editing")

    def active_run(self) -> dict[str, Any] | None:
        if self.run and self.run["phase"] in ("queued", "starting", "running", "attention"):
            return self.run
        return self.manual

    def usable_profile(self, run: dict[str, Any]) -> dict[str, Any] | None:
        profile = run.get("profile")
        if run["phase"] == "queued":
            return profile if self.operation() in IDLE and self.standby_w() is not None else None
        if not profile or run["phase"] != "running" or not run.get("started_at") or run.get("timing_known") is False:
            return None
        elapsed = (self.app.now() - instant(run["started_at"])).total_seconds()
        return profile if 0 <= elapsed < profile["summary"]["duration_seconds"] else None

    def operation(self) -> str | None:
        bosch = self.app.appliance_profiles.bosch
        if not self.reconciled or not bosch.at or not 0 <= (self.app.now() - instant(bosch.at)).total_seconds() <= 15:
            return None
        return bosch.value("operation")

    def standby_w(self) -> float | None:
        idle = self.saved["idle"]
        entity = self.app.appliance_profiles.settings["machines"]["dishwasher"]["entity_id"]
        return idle["power_w"] if idle and idle["entity"] == entity else None

    def correction_key(self) -> tuple[str, str] | None:
        """Keep ordinary demand separate from a timed profile, even without a run ID."""
        run = self.active_run()
        if run and run["phase"] == "running":
            return None if self.usable_profile(run) else (run["id"], run["program"])
        if self.operation() in IDLE and self.standby_w() is not None:
            return None
        if run:
            return run["id"], run["program"]
        return "household", self.app.appliance_profiles.settings["machines"]["dishwasher"]["entity_id"]

    def view(self) -> dict[str,Any]:
        row = deepcopy(self.run)
        if row:
            row.pop("profile",None)
            if row["phase"] == "running" and self.run and not self.usable_profile(self.run):
                row["estimated_finish"] = None
        active = self.active_run()
        return {"revision":self.saved["revision"],"run":row,"error":self.error,
                "unprofiled_running": bool(active and active["phase"] == "running" and not self.usable_profile(active)),
                "reconciled":self.reconciled,"idle":self.saved["idle"],
                "notification":"phone configured" if self.app.notifications.target else "phone not configured"}

    async def preview(self, body: dict[str,Any]) -> dict[str,Any]:
        if self.app.demo:
            raise ValueError("Managed appliance runs require configured mode")
        program = body.get("program")
        if not isinstance(program,str):
            raise ValueError("Choose a program")
        if not isinstance(body.get("deadline"), str):
            raise ValueError("Choose a latest finish with a timezone offset")
        deadline = instant(body["deadline"])
        zone = ZoneInfo(self.app.policy.timezone)
        today = self.app.now().astimezone(zone).date()
        if not today <= deadline.astimezone(zone).date() <= today+timedelta(days=7):
            raise ValueError("Choose a local date from today through seven days ahead")
        profile = await self.app.appliance_profiles.profile_detail("dishwasher",program)
        duration = profile["summary"]["mean_duration_seconds"]
        earliest = self.app.now()+timedelta(seconds=duration)
        return {"program":program,"deadline":deadline.isoformat(),"earliest_finish":earliest.isoformat(),
                "asap":earliest>deadline,"mean_duration_seconds":duration,"energy_kwh":profile["summary"]["energy_kwh"],
                "profile":profile,"warning":"This deadline cannot be met. Ready with this deadline authorizes starting as soon as possible." if earliest>deadline else None}

    async def action(self, action: str, body: dict[str,Any]) -> dict[str,Any]:
        if action == "preview":
            result = await self.preview(body)
            result.pop("profile")
            return result
        self.revision(body)
        if action == "ready":
            if self.run and self.run["phase"] in ("queued","starting","running","attention"):
                raise ValueError("Cancel or finish the current request first")
            preview = await self.preview(body)
            if preview["asap"] and body.get("accept_asap") is not True:
                raise ValueError("Review the earliest-finish warning before confirming Ready for ASAP")
            bosch = self.app.appliance_profiles.bosch
            await bosch.read()
            if bosch.value("operation") not in IDLE or bosch.value("power") != "on":
                raise ValueError("Power on the idle dishwasher before confirming Ready")
            if bosch.value("selected_program") != body["program"]:
                raise ValueError("Select the program on the dishwasher and wait for feedback first")
            self.native_delay()
            self.revision(body)  # Reads/profile derivation may yield to another request.
            self.last_eligibility = None
            self.saved["revision"] += 1
            self.saved["run"] = {"id":uuid4().hex,"revision":self.saved["revision"],"program":body["program"],
                "ready_at":self.app.now().isoformat(),"deadline":preview["deadline"],"original_deadline":preview["deadline"],
                "asap":preview["asap"],"profile":preview["profile"],"phase":"queued","approved_peak_kw":None,
                "planned_start":None,"conflict":None,"blocked":None,"command_at":None,"started_at":None}
            self.changed("dishwasher_ready")
        elif action == "cancel":
            if not self.run:
                raise ValueError("No queued request")
            if self.run["phase"] in ("running","starting"):
                raise ValueError("Cancelling the request won’t stop a running cycle")
            self.saved["revision"] += 1
            self.run.update(phase="cancelled",planned_start=None,estimated_finish=None,plan_id=None,conflict=None)
            self.changed("dishwasher_cancelled")
        elif action in ("edit","choose"):
            run = self.run
            if not run or run["phase"] != "queued":
                raise ValueError("Only a queued run can be changed")
            if action == "edit":
                preview = await self.preview({"program":run["program"],"deadline":body["deadline"]})
                if preview["asap"] and body.get("accept_asap") is not True:
                    raise ValueError("Review the impossible-deadline warning and confirm ASAP")
                self.revision(body)
                if self.run is not run or run["phase"] != "queued":
                    raise ValueError("Dishwasher request changed; refresh before editing")
                run.update(deadline=preview["deadline"],asap=preview["asap"],approved_peak_kw=None)
            else:
                raise ValueError("Use the current shared decision")
            self.saved["revision"] += 1
            run.update(revision=self.saved["revision"],planned_start=None,estimated_finish=None,plan_id=None,conflict=None,blocked=None)
            self.changed("dishwasher_request_changed")
        else:
            raise ValueError("Unknown managed run action")
        return self.view()

    def native_delay(self) -> None:
        bosch = self.app.appliance_profiles.bosch
        try:
            zero = float(bosch.value("delay") or "nan") == 0
        except ValueError:
            zero = False
        if not zero or bosch.readings.get("delay",{}).get("unit") not in ("s","seconds"):
            raise ValueError("Turn off delayed start on the dishwasher")

    def attention(self, reason: str) -> None:
        run = self.run
        if not run:
            return
        run.update(phase="attention", blocked=reason, planned_start=None, estimated_finish=None,
                   plan_id=None, conflict=None)
        self.persist()
        self.app.changed("dishwasher_fault")

    def context(self) -> dict[str,Any] | None:
        bosch = self.app.appliance_profiles.bosch
        if not bosch.enabled or self.app.demo:
            return None
        run = self.active_run()
        idle = self.standby_w()
        # Missing standby adds no separate allowance. The household correction then
        # uses the whole measured demand, without recording an invented idle sample.
        idle_w = idle if idle is not None else 0.
        profile = self.usable_profile(run) if run else None
        if not run or not profile:
            context: dict[str, Any] = {"id": None, "idle_w": idle_w, "points": []}
            if run and run["phase"] == "attention":
                context.update(excluded_run=run["id"], reason=run.get("blocked"),
                               measured_w=bosch.readings.get("meter", {}).get("power_w"))
            elif run and run["phase"] == "running":
                context["unprofiled_program"] = run["program"]
            return context
        summary = profile["summary"]
        return {"id":run["id"],"revision":run["revision"],"program":run["program"],"ready_at":run["ready_at"],
                "deadline":run["deadline"],"asap":run["asap"],"approved_peak_kw":run.get("approved_peak_kw"),
                "started_at":run.get("started_at"),"idle_w":idle_w,"points":deepcopy(profile["points"]),
                "mean_duration_seconds":summary["mean_duration_seconds"],"curve_seconds":summary["duration_seconds"],
                "profile_revision":profile["revision"],"profile_signature":profile.get("selection_signature"),
                "recording_ids":profile["recording_ids"],
                "profile_energy_kwh":summary["energy_kwh"]}

    async def reconcile(self) -> None:
        bosch = self.app.appliance_profiles.bosch
        now = self.app.now()
        self.reconciled = True
        operation, program = self.operation(), bosch.value("active_program")
        meter = bosch.readings.get("meter",{}).get("power_w")
        if operation in IDLE and meter is not None:
            self.saved["idle"] = {"power_w":meter,"at":now.isoformat(),
                                   "entity":bosch.profiles.settings["machines"]["dishwasher"]["entity_id"]}
        run = self.run
        if operation == "run" and program:
            active_recording = bosch.profiles._rows("status='recording'",limit=10)
            recording = next((r for r in active_recording if r["machine"]=="dishwasher" and r["program"]==program),None)
            started = recording["started_at"] if recording else now.isoformat()
            timing_known = bool(recording and recording.get("start_observed", not recording["interrupted"]))
            if run and run["phase"] in ("queued","starting","running","attention"):
                if run["phase"] != "running" or run["program"] != program:
                    if run["program"] != program:
                        run["approved_peak_kw"] = None
                        run["profile"] = await self.profile(program)
                        run.update(planned_start=None, estimated_finish=None, plan_id=None)
                    run.update(program=program,phase="running",started_at=started,timing_known=timing_known,blocked=None,conflict=None)
                    self.changed("dishwasher_execution_observed")
            elif not self.manual or self.manual["program"] != program:
                self.manual = {"id":"observed-"+(recording["id"] if recording else uuid4().hex),"revision":1,
                    "program":program,"profile":await self.profile(program),"phase":"running","ready_at":started,
                    "started_at":started,"timing_known":timing_known,"deadline":(now+timedelta(days=1)).isoformat(),"asap":False}
                self.app.changed("manual_dishwasher_observed")
                self.app.request_plan("manual_dishwasher_observed")
        else:
            # A gap is neither an interruption nor confirmation that a start was received.
            missing = operation is None or operation == "run"  # Run without an active program.
            if missing and (not run or run["phase"] not in ("starting", "queued")):
                return
            if self.manual and not missing:
                self.manual = None
                self.app.changed("manual_dishwasher_changed")
                self.app.request_plan("manual_dishwasher_changed")
            if run and operation == "finished" and (
                run["phase"] in ("running", "starting") or
                run["phase"] == "attention" and run.get("started_at") and (not program or program == run["program"])
            ):
                run.update(phase="finished", blocked=None)
                self.changed("dishwasher_execution_ended" if run.get("started_at") else "dishwasher_completion_observed")
            elif run and run["phase"] == "running":
                self.attention("Cycle interrupted; EnergyManager will not resume it automatically")
            elif run and run["phase"] == "starting":
                if run["command_at"] and (now-instant(run["command_at"])).total_seconds()>=30:
                    self.attention("Start unconfirmed. Check the dishwasher. To retry, cancel this request and create a new one.")
            elif run and run["phase"] == "queued":
                if operation not in IDLE or self.standby_w() is None:
                    # Withdraw the placement once. Returning feedback needs a fresh plan.
                    if self.last_eligibility != ():
                        self.last_eligibility = ()
                        run.update(blocked=self.start_reason(), planned_start=None, estimated_finish=None,
                                   plan_id=None, conflict=None)
                        self.changed("dishwasher_eligibility_changed")
                    return
                selected = bosch.value("selected_program")
                if selected and selected != run["program"]:
                    run.update(program=selected,profile=await self.profile(selected),approved_peak_kw=None,planned_start=None,estimated_finish=None,plan_id=None,conflict=None)
                    self.saved["revision"] += 1
                    run["revision"] = self.saved["revision"]
                    self.changed("dishwasher_program_changed")
                members = self.app.appliance_profiles.members("dishwasher/"+run["program"])
                previous_members = run["profile"]["recording_ids"] if run.get("profile") else []
                signature = (self.app.appliance_profiles.profile_summary("dishwasher/"+run["program"], members)["selection_signature"]
                             if members else None)
                if members != previous_members or signature != (run.get("profile") or {}).get("selection_signature"):
                    run["profile"] = await self.profile(run["program"])
                    self.saved["revision"] += 1
                    run.update(revision=self.saved["revision"],approved_peak_kw=None,planned_start=None,estimated_finish=None,plan_id=None,conflict=None)
                    self.changed("dishwasher_profile_changed")
                eligible = (operation,bosch.value("door"),bosch.value("remote_control"),bosch.value("remote_start"),bool(run.get("profile")))
                if self.last_eligibility is not None and eligible != self.last_eligibility:
                    self.app.changed("dishwasher_eligibility_changed")
                    self.app.request_plan("dishwasher_eligibility_changed")
                self.last_eligibility = eligible
                run["blocked"] = self.start_reason()
                await self.execute()
        self.error = None
        self.persist()

    async def profile(self, program: str) -> dict[str,Any] | None:
        if not self.app.appliance_profiles.members("dishwasher/"+program):
            return None
        return await self.app.appliance_profiles.profile_detail("dishwasher",program)

    def start_reason(self) -> str | None:
        bosch = self.app.appliance_profiles.bosch
        if self.operation() not in IDLE or bosch.value("power") != "on":
            return "Appliance is not confirmed powered on and idle"
        if self.standby_w() is None:
            return "Waiting for a standby power reading from the dishwasher"
        if bosch.value("door") not in ("off","closed"):
            return "Door open or unavailable; readiness is retained"
        if bosch.value("remote_start") != "on" or bosch.value("remote_control") != "on":
            return "Waiting for remote permissions"
        if not self.run or not self.run.get("profile"):
            return "No usable profile. Use Start now and record"
        if bosch.value("selected_program") != self.run["program"]:
            return "Waiting for confirmed selected program"
        try:
            self.native_delay()
        except ValueError as exc:
            return str(exc)
        return bosch.authority_reason()

    def accepted(self, plan: dict[str,Any]) -> None:
        run = self.run
        if not run or run["phase"] != "queued":
            return
        evidence = plan.get("appliance") or {}
        if evidence.get("id")==run["id"] and evidence.get("revision")==run["revision"]:
            run.update(conflict=None,planned_start=evidence.get("planned_start"),estimated_finish=evidence.get("estimated_finish"),plan_id=plan["id"])
        self.persist()

    async def execute(self) -> None:
        run = self.run
        if not run or run["phase"] != "queued" or not run.get("planned_start") or self.start_reason():
            return
        plan = self.app.accepted
        if (not plan or plan["id"] != run.get("plan_id") or self.app.revision not in (plan["revision"], getattr(self.app, "grant_revision", None))
                or not plan.get("admission",{}).get("passed")):
            return

        def fresh(at: datetime) -> bool:
            observation = self.app.observation
            policy = self.app.policy
            return (observation.quality == "measured"
                    and 0 <= (at - observation.at).total_seconds() <= policy.measurement_max_age_seconds
                    and (at - instant(plan["forecast_at"])).total_seconds() <= policy.forecast_max_age_seconds)

        now = self.app.now()
        if not fresh(now):
            run["blocked"] = "Waiting for updated readings and forecast"
            return
        planned = instant(run["planned_start"])
        if now < planned:
            return
        latest = planned + timedelta(seconds=15)
        if now > latest:
            run.update(planned_start=None,estimated_finish=None,plan_id=None)
            self.app.request_plan("dishwasher_start_reconcile")
            return
        if not self.app.start_permitted(run, now):
            return
        self.native_delay()
        bosch = self.app.appliance_profiles.bosch
        generation = self.app.revision
        previous_command = bosch.last_command
        run.update(phase="starting",command_at=now.isoformat())
        self.persist()  # An ambiguous write is never automatically repeated, including after restart.

        def authorized() -> bool:
            at = self.app.now()
            return (self.run is run and run["phase"] == "starting" and self.app.revision == generation
                    and self.app.accepted is plan and at <= latest and fresh(at) and self.app.start_permitted(run, at))

        try:
            await bosch.command({"command":"start","program":run["program"]}, authorize=authorized)
        except ValueError as exc:
            if bosch.last_command is previous_command:
                run.update(phase="queued",command_at=None,planned_start=None,estimated_finish=None,plan_id=None,blocked=str(exc))
                self.app.request_plan("dishwasher_start_guard_changed")
            else:
                self.attention(str(exc))
                return
            self.persist()
