"""One budgeted planning process with finite comparisons and independently audited output."""

from __future__ import annotations

from dataclasses import replace
from hashlib import sha256
from datetime import timedelta
from time import monotonic
from typing import Any
from uuid import uuid4
from collections.abc import Callable
from copy import deepcopy

from .domain import PeakPermission, Snapshot, json_data, instant, encode
from .charging_timing import ChargingTiming
from .ev_timing import (
    CURRENT_READBACK_SECONDS, CURRENT_STEP_SECONDS, PHASE_START_DELIVERY_SECONDS, PHASE_STOP_SECONDS,
    PHASE_SWITCH_SECONDS, RESTART_SETTLE_SECONDS, SAME_PHASE_START_DELIVERY_SECONDS, SELECTOR_READY_SECONDS,
    STOP_CONFIRM_SECONDS, execution_protocol,
)
from .execution import execution_identity, freeze_execution
from .execution import transition_trace, transition_power
from .ev_path import continued_service_path
from .charging_candidates import fixed_grid_reference, reachable_deadline_bounds
from .deadline_guard import deadline_certificate
from .charging_continuity import ChargingContinuity, ChargingWindow
from .incumbent import seed
from .joint_score import COST_SCALE, JointScore
from .appliance_plan import plan_evidence, resolved_power
from .solar_capture import SolarCapture
from .optimization import JointModel
from .manual_planning import additional_instructions, advisory_context, completion_context
from .running_task import phase_lock, review_running
from .validation import TOL, accounting, rolling_comparison_errors, validate
from .reservations import reservations
from .reserve_refill import prioritize_refill
from .required_work import required_envelope
from .session_attribution import EV_CHARGING_ROUTES, attribute_ev_sessions


class Planner:
    def __init__(self, progress: Callable[[str], None] | None = None, budget_seconds: float | None = None,
                 *, wall_deadline: float | None = None,
                 on_checked: Callable[[dict[str, Any]], None] | None = None) -> None:
        self.budget_seconds = budget_seconds
        self.wall_deadline = wall_deadline
        self.on_checked = on_checked
        self.started = 0.0
        self.deadline = 0.0
        self.stages: list[dict[str, Any]] = []
        self.progress = progress
        self.validation_seconds = 0.0
        self.solar_reserve = 0.0
        self.continuity_reserve = 0.0
        self.solver_overrun = 0.0
        self.reference_flows: dict[str, list[float]] | None = None
        self.active_reserve = 0.0
        self.guard_reserve = 0.0
        self.coherent_scope: dict[str, Any] = {}
        self.running_phase_lock = False
        self.running_phase_necessity: dict[str, Any] = {}

    def model(self, snapshot: Snapshot, **options: Any) -> JointModel:
        model = JointModel(snapshot, **options)
        running = (snapshot.execution or {}).get("running_task")
        if self.running_phase_lock and running:
            phase_lock(model, running["phase"], running["deadline"])
        return model

    def remaining(self) -> float:
        reserved = self.solar_reserve + self.continuity_reserve + self.active_reserve + self.guard_reserve + (self.validation_seconds + self.solver_overrun) * 1.25
        return max(0.0, self.deadline - monotonic() - 0.25 - reserved)

    def validate_candidate(self, snapshot: Snapshot, flows: dict[str, list[float]],
                           service: dict[str, float] | None = None) -> list[str]:
        """Reserve measured audit time so a late solver stage cannot consume the wall budget."""
        started = monotonic()
        errors = validate(snapshot, flows, service)
        self.validation_seconds = max(self.validation_seconds, monotonic() - started)
        return errors

    def starting_point(self, model: JointModel) -> list[float] | None:
        s = model.snapshot
        baseline = max(s.policy.billing_floor_kw, s.observation.monthly_peak_kw)
        limits = [baseline, (baseline + max(baseline, s.policy.automatic_peak_kw)) / 2, None]
        best = None
        for limit in limits:
            candidate = seed(model, limit)
            if candidate is not None and (
                best is None or model.value(model.economic, candidate) < model.value(model.economic, best)
            ):
                best = candidate
            if self.remaining() < 2:
                break
        if best is not None and 1 in s.capabilities.phases and self.remaining() > 2:
            steady = seed(model, baseline, preferred_phase=1)
            if (steady is not None
                    and model.value(model.economic, steady) <= model.value(model.economic, best) + 1e-6
                    and model.value(model.cash, steady) <= model.value(model.cash, best) + 1e-6
                    and model.value(model.continuity_objective(), steady)
                    < model.value(model.continuity_objective(), best)):
                best = steady
        return best

    def run_model(
        self, name: str, model: JointModel, allowance: float, warm: list[float] | None = None, **kwargs: Any
    ) -> dict[str, Any]:
        if model.deadline_bounds is None:
            model.deadline_bounds = reachable_deadline_bounds(model)
        economic_search = "objective" not in kwargs
        if self.progress:
            self.progress(name)
        started = monotonic()
        allowance = max(0., min(allowance, self.remaining()))
        solver_allowance = allowance * .8 if economic_search else allowance
        result: dict[str, Any]
        if solver_allowance < .1:
            # Even a nominal one-millisecond run can pay seconds of presolve.
            # Keep any checked warm fallback, including all requested bounds.
            for terms, upper in kwargs.get("bounds", []):
                model.linear.row(list(terms.items()), upper=upper)
            result = {"feasible": False, "status": "Time limit reached", "seconds": 0.,
                      "columns": len(model.linear.lower), "rows": len(model.linear.row_lower),
                      "integers": len(model.linear.integer), "objective": None, "bound": None,
                      "gap": None, "skipped_budget": True}
        else:
            result = model.run(solver_allowance, warm=warm, **kwargs)
            self.solver_overrun = max(self.solver_overrun, monotonic() - started - solver_allowance)
        self.stages.append(
            {"name": name, **{k: v for k, v in result.items() if k not in ("flows", "values")}}
        )
        # A bounded solve may fail to return its valid warm start, or return a worse one.
        # Keep the raw solver evidence in stages and retain only a fully checked candidate.
        if warm is not None:
            values = model.canonical_values(warm)
            objective = kwargs.get("objective", model.economic)
            timed_out = not result["feasible"] and (result["status"] == "Time limit reached"
                or result["status"] == "Transition candidate unresolved" and "Time limit reached" in
                    (result.get("raw_search_status"), result.get("repair_status")))
            better_start = (result["feasible"] and model.value(objective, values)
                            < model.value(objective, result["values"]) - 1e-6)
            if model.linear.accepts(values) and (timed_out or better_start):
                self.stages[-1]["retained_starting_candidate"] = True
                result = {**result, "feasible": True, "values": values, "retained_starting_candidate": True,
                          "canonical_objective": model.value(objective, values),
                          "flows": {name: [values[index] for index in indexes]
                                    for name, indexes in model.linear.variables.items()}}
        if economic_search and result["feasible"]:
            remaining = min(self.remaining(), allowance - (monotonic() - started))
            result = self.prefer_continuity(name, model, result, remaining)
        return result

    def review_active_continuation(self, model: JointModel, result: dict[str, Any],
                                   economic: float, cash: float) -> tuple[dict[str, Any], dict[str, Any]]:
        """Review a frozen replacement's near-term stop/restart at equal delivered energy."""
        s, flows = model.snapshot, result["flows"]
        record: dict[str, Any] = {"state": "not_applicable", "window_minutes": 15}
        if s.observation.ev_power_kw < .1 or not s.observation.connected:
            return result, record
        on = [flows["one"][t] + flows["three"][t] > .5 for t in range(len(s.intervals))]
        phase_stop = next((t for t, active in enumerate(on) if active
                           and (3 if flows["three"][t] > .5 else 1) != s.observation.ev_phases), None)
        stop = next((t for t, active in enumerate(on) if not active), None)
        phase_interruption = phase_stop is not None and (stop is None or phase_stop < stop)
        if phase_interruption:
            stop = phase_stop
        if stop is None:
            return result, record
        restart = stop if phase_interruption else next((t for t in range(stop + 1, len(on)) if on[t]), None)
        if restart is None or s.intervals[restart].start - s.intervals[stop].start > timedelta(minutes=15):
            return result, record
        end = restart + 1
        while end < len(on) and on[end]:
            end += 1
        record.update(state="unverified", stop=s.intervals[stop].start.isoformat(),
                      restart=s.intervals[restart].start.isoformat(), same_energy_end=end)
        if self.remaining() < .3:
            record["reason"] = "Global planning budget exhausted; checked replacement retained"
            return result, record
        review = ChargingContinuity(model, flows)
        candidate = review.candidate(ChargingWindow(0, end, True), s.observation.ev_phases)
        phase = "three" if s.observation.ev_phases == 3 else "one"
        for t in range(end):
            # The general quick candidate fixes fractional slots. Active continuation
            # must allow their unused capacity; the original hold rows remain binding.
            if abs(s.intervals[t].hours - 5 / 60) > 1e-9:
                for name in ("one", "three", "amps_one", "amps_three"):
                    index = candidate.linear.variables[name][t]
                    candidate.linear.lower[index] = model.linear.lower[index]
                    candidate.linear.upper[index] = model.linear.upper[index]
            candidate.linear.lower[candidate.linear.variables[phase][t]] = 1.0
        candidate.linear.row(list(candidate.economic.items()), upper=economic + s.policy.polish_tolerance_eur + TOL)
        candidate.linear.row(list(candidate.cash.items()), upper=cash + s.policy.polish_tolerance_eur + TOL)
        proposed = self.run_model("active_continuation", candidate, min(6., self.remaining() - .2),
                                  objective=candidate.continuity_objective())
        record["solver_status"] = proposed["status"]
        if proposed["feasible"]:
            errors = self.continuity_errors(model, proposed["flows"])
            record["errors"] = errors
            if not errors:
                record["state"] = "continued"
                proposed["economic_baseline"], proposed["cash_baseline"] = economic, cash
                return proposed, record
        record["state"] = "infeasible" if proposed["status"] == "Infeasible" else "unverified"
        return result, record

    def prefer_continuity(self, name: str, model: JointModel, result: dict[str, Any],
                          allowance: float, *, single_only: bool = False) -> dict[str, Any]:
        """Choose charger continuity within the same carried economic/cash allowance."""
        actual = (model.value(model.economic, result["values"]), model.value(model.cash, result["values"]))
        carried = (result.get("economic_baseline", actual[0]), result.get("cash_baseline", actual[1]))
        economic, cash = min(actual, carried)
        result["economic_baseline"], result["cash_baseline"] = economic, cash
        if allowance < 0.3:
            return result
        if single_only:
            return self.review_continuity(name, model, result, allowance)
        started = monotonic()
        guided = deepcopy(model)
        guided.add_continuity_limits()
        # ESS and source allocations remain decisions in the original physical model.
        # A fragmented ESS incumbent must not dictate fragmented EV charging.
        for variable, indexes in guided.linear.variables.items():
            if variable.startswith("margin_shortfall_"):
                guided.linear.upper[indexes[0]] = result["values"][indexes[0]] + 1e-6
        ev = guided.linear.variables["ev_energy"]
        guided.linear.lower[ev[-1]] = result["flows"]["ev_energy"][-1] - 1e-6
        tolerance = model.snapshot.policy.polish_tolerance_eur
        bounds = [(guided.economic, economic + tolerance), (guided.cash, cash + tolerance)]
        result = self.review_continuity(name, model, result, allowance * .35)
        continuity = guided.continuity_objective()
        guided.linear.row(list(continuity.items()), upper=model.value(
            model.continuity_objective(), result["values"]) + 1e-6)
        refined = self.run_model(name + "_joint_continuity", guided, allowance - (monotonic() - started),
                                 guided.warm_from(result["flows"]), objective=guided.continuity_objective(),
                                 bounds=bounds)
        if (refined["feasible"] and not self.continuity_errors(model, refined["flows"])
                and guided.value(guided.continuity_objective(), refined["values"])
                < model.value(model.continuity_objective(), result["values"]) - 1e-6):
            refined["values"] = model.warm_from(refined["flows"])
            refined["status"] = result["status"]  # Refinement optimality is not economic optimality.
            refined["economic_baseline"], refined["cash_baseline"] = economic, cash
            return refined
        result["economic_baseline"], result["cash_baseline"] = economic, cash
        return result

    def continuity_errors(self, model: JointModel, flows: dict[str, list[float]]) -> list[str]:
        errors = self.validate_candidate(model.snapshot, flows, model.service)
        if model.optional and self.reference_flows is not None:
            errors += rolling_comparison_errors(model.snapshot, self.reference_flows, flows)
        return errors

    def review_continuity(self, name: str, model: JointModel, result: dict[str, Any],
                          allowance: float) -> dict[str, Any]:
        """Visit every charging window, retaining valid plans when bounded work is unfinished."""
        deadline = monotonic() + max(0., min(allowance, self.remaining()))
        review = ChargingContinuity(model, result["flows"])
        actual = (model.value(model.economic, result["values"]), model.value(model.cash, result["values"]))
        economic, cash = min(actual, (result.get("economic_baseline", actual[0]),
                                     result.get("cash_baseline", actual[1])))
        tolerance = model.snapshot.policy.polish_tolerance_eur
        coverage: list[dict[str, Any]] = []
        revision = 0
        # A second sweep reuses time saved by easy windows for unfinished work.
        # The partition and all accepted window bounds remain unchanged.
        for sweep in range(2):
            current = ChargingContinuity(model, result["flows"], review.windows)
            pending = sum(w.available and (current.sessions(w) > 1 or len(current.phases(w)) > 1)
                          for w in review.windows)
            for number, window in enumerate(review.windows):
                current = ChargingContinuity(model, result["flows"], review.windows)
                before = current.sessions(window)
                if sweep == 0:
                    record: dict[str, Any] = {"first": window.first, "last": window.last, "available": window.available,
                        "start": model.snapshot.intervals[window.first].start.isoformat(),
                        "end": model.snapshot.intervals[window.last - 1].end.isoformat(),
                        "sessions_before": before, "sessions_after": before}
                    coverage.append(record)
                else:
                    record = coverage[number]
                if not window.available:
                    if sweep == 0:
                        record["outcome"] = "unavailable"
                    continue
                if not before:
                    if sweep == 0:
                        record["outcome"] = "no_charging"
                    continue
                if before == 1 and len(current.phases(window)) == 1:
                    if sweep == 0:
                        record["outcome"] = "already_continuous"
                    continue
                remaining = min(deadline - monotonic(), self.remaining())
                window_deadline = monotonic() + remaining / max(1, pending)
                pending -= 1
                if sweep == 0:
                    record["outcome"] = "not_checked_budget"
                if remaining < .3:
                    continue
                phase = min(model.snapshot.capabilities.phases)
                if model.snapshot.hold_ev_kw > TOL and window.first == 0:
                    phase = model.snapshot.hold_phases
                record.setdefault("attempts", [])
                # A single session can be impossible (for example, a partial departure
                # interval fixes an energy residue). Still minimize the remaining gaps.
                infeasible_profiles: set[str] = set()
                relaxed_starts: dict[str, dict[str, list[float]]] = {}
                for kind in ("packed_relaxed", "packed", "consolidated_relaxed", "consolidated", "single", "flexible"):
                    if kind in infeasible_profiles:
                        continue
                    if min(window_deadline - monotonic(), self.remaining()) < .3:
                        break
                    current = ChargingContinuity(model, result["flows"], review.windows)
                    chosen_phase: int | None = phase if kind == "single" else None
                    profile_kind = kind.removesuffix("_relaxed")
                    relaxed = kind.endswith("_relaxed")
                    if profile_kind in ("packed", "consolidated"):
                        packed = current.packed_candidate(window, longest_run=profile_kind == "consolidated")
                        if packed is None:
                            continue
                        local, chosen_phase = packed
                    else:
                        local = current.candidate(window, chosen_phase)
                    integer_model = local
                    if relaxed:
                        # Fixed EV currents need no integer search. Try unrestricted
                        # source dispatch first, then certify it against the integer model.
                        local = deepcopy(local)
                        local.linear.integer = []
                    remaining = min(window_deadline - monotonic(), self.remaining())
                    seconds = (min(2., remaining * .8) if relaxed else
                               min(6., remaining * .8) if profile_kind in ("packed", "consolidated") else
                               remaining * .65 if kind == "single" else remaining)
                    if seconds < .1:
                        break
                    objective = local.economic if profile_kind in ("packed", "consolidated") else local.continuity_objective()
                    warm_flows = relaxed_starts.get(kind, result["flows"])
                    trial = self.run_model(f"{name}_window:{window.first}:{kind}", local, seconds,
                        local.warm_from(warm_flows), objective=objective,
                        bounds=[(local.economic, economic + tolerance), (local.cash, cash + tolerance)])
                    attempt = {"kind": kind, "phase": chosen_phase, "status": trial["status"],
                               "seconds": trial["seconds"], "basis_revision": revision}
                    if kind in relaxed_starts:
                        attempt["warm_from_relaxation"] = True
                    record["attempts"].append(attempt)
                    if not trial["feasible"]:
                        if relaxed and trial["status"] == "Infeasible":
                            # The identical integer profile is a subset of this LP.
                            # Try a different profile rather than proving it again.
                            infeasible_profiles.add(profile_kind)
                        continue
                    flows = (current.integer_dispatch(integer_model, trial["flows"])
                             if relaxed else trial["flows"])
                    values = model.warm_from(flows)
                    errors = []
                    if not integer_model.linear.accepts(integer_model.warm_from(flows)):
                        errors.append("integer_dispatch")
                    if not local.linear.accepts(local.warm_from(flows)):
                        errors.append("candidate_model")
                    if not model.linear.accepts(values):
                        errors.append("original_model")
                    errors += self.continuity_errors(model, flows)
                    if errors:
                        attempt["rejected"] = True
                        attempt["rejection_errors"] = errors[:3]
                        if relaxed:
                            # An invalid point is only a solver hint. The following
                            # integer solve remains free to change every source decision.
                            relaxed_starts[profile_kind] = flows
                        continue
                    improved = ChargingContinuity(model, flows)
                    old_score = model.value(model.continuity_objective(), result["values"])
                    score = model.value(model.continuity_objective(), values)
                    if improved.sessions(window) > before:
                        attempt["rejected"] = True
                        attempt["rejection_errors"] = ["session_count"]
                        continue
                    attempt["valid"] = True
                    attempt["result_revision"] = revision
                    if score >= old_score - 1e-6:
                        continue
                    result = {**result, "flows": flows, "values": values}
                    revision += 1
                    attempt["result_revision"] = revision
                    record["sessions_after"] = improved.sessions(window)
                    record["improvement_retained"] = True
                    if improved.sessions(window) == 1 and len(improved.phases(window)) == 1:
                        break
        final = ChargingContinuity(model, result["flows"], review.windows)
        for window, record in zip(review.windows, coverage):
            final.summarize(window, record, revision)
        unresolved = sum(record["unresolved"] for record in coverage)
        result["economic_baseline"], result["cash_baseline"] = economic, cash
        result["continuity_review"] = {"intervals": len(model.snapshot.intervals), "windows": coverage,
                                     "coverage_complete": True, "unresolved_windows": unresolved,
                                     "complete": unresolved == 0}
        return result

    @staticmethod
    def prefer_result(current: dict[str, Any], current_model: JointModel,
                      trial: dict[str, Any], trial_model: JointModel) -> bool:
        """Do not discard a known continuous session for a sub-allowance cost improvement."""
        def evidence(result: dict[str, Any], model: JointModel) -> tuple[float, float, float]:
            values = model.warm_from(result["flows"])
            return (model.value(model.economic, values), model.value(model.cash, values),
                    model.value(model.continuity_objective(), values))

        old_cost, old_cash, old_score = evidence(current, current_model)
        cost, cash, score = evidence(trial, trial_model)
        references = [(current.get("economic_baseline", old_cost), current.get("cash_baseline", old_cash)),
                      (trial.get("economic_baseline", cost), trial.get("cash_baseline", cash))]
        reference, cash_reference = min(references)
        tolerance = current_model.snapshot.policy.polish_tolerance_eur
        old_allowed = old_cost <= reference + tolerance + 1e-6 and old_cash <= cash_reference + tolerance + 1e-6
        allowed = cost <= reference + tolerance + 1e-6 and cash <= cash_reference + tolerance + 1e-6
        preferred = allowed and (not old_allowed or score < old_score - 1e-6
                                or abs(score - old_score) <= 1e-6 and cost < old_cost - TOL)
        chosen = trial if preferred else current
        # Carry the same reference forward: comparing stages must not stack allowances.
        chosen["economic_baseline"], chosen["cash_baseline"] = reference, cash_reference
        return preferred

    def prefer_solar(self, model: JointModel, result: dict[str, Any], allowance: float) -> dict[str, Any]:
        """Retain checked solar alternatives before the full search and before certification."""
        if allowance < .3:
            return result
        deadline = monotonic() + min(allowance, self.remaining())
        allocation_deadline = deadline

        def consider(values: list[float]) -> None:
            nonlocal result
            if not model.linear.accepts(values):
                return
            flows = {name: [values[index] for index in indexes]
                     for name, indexes in model.linear.variables.items()}
            if self.continuity_errors(model, flows):
                return
            candidate = {"status": result["status"], "feasible": True, "values": values, "flows": flows}
            if self.prefer_result(result, model, candidate, model):
                result = candidate

        capture = SolarCapture(model, result["flows"])
        consider(capture.export_seed())
        windows = capture.windows()
        for number, (first, last) in enumerate(windows):
            remaining = min(allocation_deadline - monotonic(), self.remaining())
            if remaining < .3:
                break
            local = SolarCapture(model, result["flows"]).neighborhood(first, last)
            remaining = min(allocation_deadline - monotonic(), self.remaining())
            if remaining < .1:
                break
            # Do not split a tiny budget into searches shorter than presolve. The
            # immediate window gets first priority; farther windows use what remains.
            share = remaining * .65 if number == 0 else remaining / (len(windows) - number)
            trial = self.run_model(f"solar_capture:{first}", local, min(remaining, max(.75, share)),
                                   local.warm_from(result["flows"]), objective=local.economic)
            if trial["feasible"] and local.linear.accepts(local.warm_from(trial["flows"])):
                consider(model.warm_from(trial["flows"]))
        return result

    def prefer_dispatch(self, model: JointModel, result: dict[str, Any], allowance: float) -> dict[str, Any]:
        """Refine source/ESS economics for the selected EV schedule before smoothing."""
        if allowance < .3:
            return result
        started = monotonic()
        dispatch = deepcopy(model)
        for name in ("one", "three", "amps_one", "amps_three"):
            for index, value in zip(dispatch.linear.variables[name], result["flows"][name]):
                dispatch.linear.lower[index] = dispatch.linear.upper[index] = value
        trial = self.run_model("selected_ev_dispatch", dispatch, allowance - (monotonic() - started),
                               dispatch.warm_from(result["flows"]), objective=dispatch.economic)
        if not trial["feasible"]:
            return result
        values = model.warm_from(trial["flows"])
        if (not dispatch.linear.accepts(dispatch.warm_from(trial["flows"]))
                or not model.linear.accepts(values) or self.continuity_errors(model, trial["flows"])):
            return result
        candidate = {**trial, "values": values, "status": result["status"]}
        return candidate if self.prefer_result(result, model, candidate, model) else result

    def prefer_earlier(self, model: JointModel, result: dict[str, Any], allowance: float) -> dict[str, Any]:
        """Resolve equal-benefit required timings on this snapshot before grid certification."""
        if allowance < .3 or not any(value > TOL for value in result["flows"]["grid_ev"]):
            return result
        started = monotonic()
        timing = ChargingTiming(model, result["flows"])
        warm = timing.earlier_seed(min(2.0, max(0, allowance - (monotonic() - started)) * .4))
        trial = self.run_model("earlier_required_charging", timing.model,
                               allowance - (monotonic() - started), warm, objective=timing.objective)
        # The checked seed is a candidate even when the timed solver has no incumbent.
        candidates = [warm]
        if trial["feasible"]:
            candidates.append(trial["values"])
        original = timing.model.warm_from(result["flows"])
        best_score = timing.model.value(timing.objective, original)
        for values in sorted(candidates, key=lambda v: timing.model.value(timing.objective, v)):
            score = timing.model.value(timing.objective, values)
            if score >= best_score - 1e-6 or not timing.model.linear.accepts(values):
                continue
            flows = {name: [values[index] for index in indexes]
                     for name, indexes in timing.model.linear.variables.items()}
            original_values = model.warm_from(flows)
            if not model.linear.accepts(original_values) or self.continuity_errors(model, flows):
                continue
            return {**result, "flows": flows, "values": original_values}
        return result

    def plan(self, snapshot: Snapshot) -> dict[str, Any]:
        execution_protocol(snapshot)
        manual = (snapshot.observation.ev_progress or {}).get("manual") or {}
        if (manual.get("enabled") and manual.get("status") == "active" and snapshot.observation.ev_state_known
                and snapshot.observation.ev_kwh < manual["limit_kwh"] - TOL):
            result = self.manual_plan(snapshot)
        else:
            result = self.regular_plan(snapshot)
        if result.get("valid") and manual.get("enabled"):
            result["manual_advisory"] = self.manual_advisory(snapshot)
            result["seconds"] = monotonic() - self.started
        return result

    def plan_default(self, snapshot: Snapshot) -> dict[str, Any]:
        """Use the V5 ordinary solve and keep explicit approval workflows at their triggers."""
        self.wall_deadline = min(monotonic() + 120., self.wall_deadline or float("inf"))
        manual = (snapshot.observation.ev_progress or {}).get("manual") or {}
        if manual.get("enabled"):
            result = self.plan(snapshot)
            result["planning_route"] = "manual_completion_and_advisory"
            return result

        result = self.plan_joint(snapshot)
        result["planning_route"] = "v5_ordinary"
        if result["status"] != "Infeasible" or monotonic() >= self.deadline:
            return result

        execution = snapshot.execution or {}
        legacy = snapshot
        if execution.get("carry_ev_acknowledgements"):
            legacy = freeze_execution(snapshot, None, execution["charger"], guarded_prefix=True)
            legacy = replace(legacy, execution={**(legacy.execution or {}), "running_task": execution.get("running_task")})
        compatibility = Planner(self.progress, wall_deadline=self.deadline)
        compatibility.deadline = self.deadline
        task = snapshot.appliance or {}
        if task.get("points") and not task.get("started_at"):
            guarded = compatibility.resolve_appliance_conflict(legacy, dict(result))
            route = "guarded_appliance_conflict"
            if not guarded.get("appliance_conflict"):
                return result
        elif snapshot.goals:
            guarded = compatibility.calculate(legacy)
            route = "guarded_required_peak"
            if not guarded.get("permission_proposals") and not guarded.get("service"):
                return result
        else:
            return result

        if guarded.get("valid") and not guarded.get("effective_snapshot"):
            guarded["effective_snapshot"] = json_data(legacy)
        stages = result["stages"] + compatibility.stages
        final_stages = guarded.get("stages")
        if final_stages is not result["stages"] and final_stages is not compatibility.stages:
            stages += final_stages or []
        guarded.update(planning_route=route, input_digest=snapshot.digest, snapshot_id=snapshot.id, stages=stages)
        return guarded

    def plan_joint(self, snapshot: Snapshot) -> dict[str, Any]:
        """Run the calibrated joint objective on the full physical planning horizon."""
        execution_protocol(snapshot)
        self.started = monotonic()
        budget = min(snapshot.policy.planning_budget_seconds, self.budget_seconds or float("inf"), 120.)
        self.deadline = min(self.started + budget, self.wall_deadline or float("inf"))
        compiled_at = monotonic()
        try:
            model = JointModel(snapshot, optional=True, joint_routes=True, exact_ev_deadline=self.deadline)
        except TimeoutError as exc:
            self.stages = [{"name": "joint_construction", "seconds": monotonic() - compiled_at}]
            return self.failure(snapshot, "unresolved", str(exc))
        score = JointScore(model)
        self.stages = [{"name": "joint_construction", "seconds": monotonic() - compiled_at}]
        if model.exact_ev:
            refill_blocker = prioritize_refill(model, self.deadline, self.stages)
            if refill_blocker:
                return self.failure(snapshot, "unresolved", refill_blocker)
        # Native solves can return after their own limit. Reserve part of the
        # request for that delay, the audit, serialization and parent admission.
        finalization_seconds = min(8., max(.25, len(snapshot.intervals) * .004))
        remaining = self.deadline - monotonic()
        if remaining <= finalization_seconds:
            return self.failure(snapshot, "unresolved", "Joint model construction exhausted the request budget")
        p, o = snapshot.policy, snapshot.observation
        peak_baselines = max(p.billing_floor_kw, o.monthly_peak_kw) + (len(model.months) - 1) * p.billing_floor_kw
        starting_stock = (o.ess_kwh - snapshot.ess_stock_origin_kwh) * p.ess_value_eur_kwh
        if snapshot.ev_known_at(0):
            starting_stock += o.ev_kwh * p.ev_value_eur_kwh
        fixed_score = starting_stock - peak_baselines * p.capacity_eur_kw_month + score.readiness_offset_eur
        best_objective = float("inf")
        best_checked: dict[str, Any] | None = None

        def agrees_with_native(values: list[float], evaluated: float) -> bool:
            return abs(evaluated - (model.value(score.coefficients, values) / COST_SCALE + fixed_score)) <= 1e-5

        def retain(values: list[float], *, seed: JointModel | None = None) -> None:
            nonlocal best_checked, best_objective
            if monotonic() >= self.deadline:
                return
            columns_by_name = (seed or model).linear.variables
            flows = {name: [max(0., values[column]) for column in columns]
                     for name, columns in columns_by_name.items() if not name.startswith("quarter_")}
            if validate(snapshot, flows, joint_routes=True, exact_ev=True):
                return
            evaluated = score.evaluate(flows)
            objective = evaluated["objective_eur"]
            if seed is None and not agrees_with_native(values, objective):
                return
            if monotonic() >= self.deadline or objective >= best_objective - 1e-9:
                return
            best_objective = objective
            best_checked = {"values": values, "flows": flows}
            if self.on_checked is None:
                return
            witness = self.failure(snapshot, "checked_joint_incumbent", "Required goals and timed joint path verified")
            witness.update(input_digest=snapshot.digest, flows=flows, summary=accounting(snapshot, flows),
                           joint_objective=evaluated,
                           validation={"passed": True, "scope": "joint_feasibility_seed" if seed else "joint_primary_incumbent"})
            if monotonic() < self.deadline:
                self.on_checked(witness)

        warm = None
        partial_warm = None
        envelope = required_envelope(snapshot, o.ev_kwh)
        last_service = snapshot.checkpoint_index(envelope[-1][0]) if envelope else 0
        # Try a service-only EV path when the last increment of required work
        # is due early. Later checkpoints can depend on charge already delivered.
        # The full joint objective still considers every EV slot.
        execution = snapshot.execution or {}
        seed_prefix = None
        recovery = execution.get("ess_reserve_recovery")
        running_task = execution.get("running_task")
        large_grid = len(snapshot.intervals) * .0015 >= 1.
        if large_grid and last_service < len(snapshot.intervals) // 2 and not recovery:
            seed_prefix = last_service
        # For late required work on a large cold-start grid, fix only the
        # continuation commands and optimize the rest of the seed trajectory.
        late_service_seed = large_grid and last_service >= len(snapshot.intervals) // 2 and not running_task and not recovery
        if model.exact_ev and (running_task or seed_prefix is not None or late_service_seed):
            seed_limit = 20. if seed_prefix is not None or late_service_seed else 12.
            seed_seconds = min(seed_limit, remaining * .255)
            seed_cutoff = min(monotonic() + seed_seconds, self.deadline - finalization_seconds)
            continued = continued_service_path(snapshot) if not recovery else None
            attempts: list[tuple[str, list[tuple[int, int]] | None, bool]] = []
            if continued:
                attempts.append(("joint_continued_service_seed", continued, not late_service_seed))
                if not late_service_seed:
                    # Preserve the quantized EV path when the idle ESS restriction
                    # prevents a joint allocation within the physical source limits.
                    attempts.append(("joint_continued_service_seed_with_ess", continued, False))
            if not late_service_seed:
                attempts.append(("joint_feasibility_seed", None, False))
            for name, commands, idle_ess in attempts:
                seed_started = monotonic()
                bounded_path = commands is not None and not late_service_seed
                seed_deadline = min(seed_cutoff, seed_started + 8.) if bounded_path else seed_cutoff
                if seed_deadline - seed_started <= .1:
                    break
                if self.progress:
                    self.progress(name)
                seed: dict[str, Any]
                try:
                    seed_model = (JointModel(snapshot, optional=True, joint_routes=True, exact_ev_deadline=seed_deadline,
                                             ev_off_from=seed_prefix, ev_commands=commands)
                                  if seed_prefix is not None or commands is not None else model)
                except TimeoutError:
                    seed = {"status": "Construction time limit reached", "feasible": False}
                else:
                    if idle_ess:
                        # This candidate leaves ESS stock alone and uses available PV
                        # directly. A zero-objective seed otherwise permits avoidable
                        # storage losses or curtailment. The primary model stays open.
                        idle_routes = ("grid_store", "pv_store", "dc_store", "curtail",
                                       *seed_model.ess_ev_sources, *seed_model.ess_other_sources)
                        for route in idle_routes:
                            for column in seed_model.linear.variables[route]:
                                seed_model.linear.upper[column] = 0.
                    seed_objective = JointScore(seed_model).coefficients if late_service_seed else {}
                    seed_remaining = seed_deadline - monotonic()
                    seed = (seed_model.run(seed_remaining, objective=seed_objective) if seed_remaining > 0. else
                            {"status": "Construction time limit reached", "feasible": False})
                    if seed["feasible"]:
                        retain(seed["values"], seed=seed_model)
                        if best_checked is not None:
                            if seed_model is model:
                                warm = seed["values"]
                            else:
                                # The restricted path changes the order and count of internal EV arcs.
                                hint_names = (tuple(name for name in seed_model.linear.variables
                                                    if not name.startswith("_ev_"))
                                              if commands else ("amps_one", "amps_three"))
                                partial_warm = {
                                    column: seed["values"][hint]
                                    for flow in hint_names
                                    for column, hint in zip(model.linear.variables[flow], seed_model.linear.variables[flow])
                                }
                self.stages.append({"name": name, "ev_off_from_interval": seed_prefix, "ess_idle_seed": idle_ess,
                                    "total_seconds": monotonic() - seed_started,
                                    **{key: value for key, value in seed.items() if key not in ("flows", "values")}})
                if best_checked is not None:
                    break
        remaining = self.deadline - monotonic() - finalization_seconds
        if remaining <= 0.:
            return self.failure(snapshot, "unresolved", "Feasibility search exhausted the joint request budget")
        if self.progress:
            self.progress("joint_primary")
        result = model.run(remaining, objective=score.coefficients, warm=warm,
                           on_candidate=retain if model.exact_ev else None, partial_warm=partial_warm)
        self.stages.append({"name": "joint_primary",
                            **{key: value for key, value in result.items() if key not in ("flows", "values")}})
        if not result["feasible"] and best_checked is None:
            if model.exact_ev and result["status"] == "Infeasible":
                return self.failure(snapshot, "Infeasible", "Full joint model is infeasible with current authority")
            return self.failure(snapshot, "unresolved", "Restricted joint search returned no checked incumbent")
        audited_at = monotonic()
        errors = validate(snapshot, result["flows"], joint_routes=True, exact_ev=model.exact_ev) if result["feasible"] else []
        final_score = float("inf")
        if result["feasible"] and not errors:
            score_eur = score.evaluate(result["flows"])["objective_eur"]
            if agrees_with_native(result["values"], score_eur):
                final_score = score_eur
            else:
                errors = ["Solver score disagrees with the trajectory score"]
                self.stages.append({"name": "joint_primary_score_check", "errors": errors})
        if best_checked is not None and final_score > best_objective + 1e-9:
            result.update(best_checked, feasible=True, status="Checked joint incumbent retained", gap=None)
            errors = []
            self.stages.append({"name": "joint_checked_fallback"})
        self.stages.append({"name": "joint_validation", "seconds": monotonic() - audited_at, "errors": errors})
        if errors:
            return self.failure(snapshot, "invalid_solution", "; ".join(errors))
        flows = result["flows"]
        evaluated = score.evaluate(flows)
        event_score = score.audit_timing(flows, full_intervals=model.exact_ev)
        native_bound = result["bound"]
        bound = native_bound / COST_SCALE + fixed_score if native_bound is not None else None
        candidate = self.output(snapshot, snapshot, result, None, {}, [], [])
        candidate["planning_model"] = "v5_joint" if model.exact_ev else "v5_offline"
        candidate["ev_meter_ceiling_kwh"] = snapshot.metered_ev_ceilings_kwh()
        candidate["joint_objective"] = {
            **evaluated, **event_score,
            "protocol_model": "interval command path with forecast acknowledgement clocks" if model.exact_ev else "historical",
            "solver_cost_scale": COST_SCALE,
            "quadrature": "interval endpoint trapezoids for required credit and battery care",
            "readiness_scope": "observed connection episode",
            "original_work_release": score.released_at.isoformat(),
            "credited_before_snapshot_kwh": score.entered_credit,
            "bound_eur": bound,
            "gap_eur": max(0., evaluated["objective_eur"] - bound) if bound is not None else None,
            "native_relative_gap": result["gap"], "status": result["status"],
        }
        if monotonic() >= self.deadline:
            return self.failure(snapshot, "unresolved", "Checked joint candidate exceeded the request budget")
        if self.on_checked:
            self.on_checked({**candidate, "validation": {"passed": True, "scope": "offline_joint_routes"}})
        return candidate

    def manual_plan(self, snapshot: Snapshot) -> dict[str, Any]:
        # One seed and one refined full-joint calculation share the original wall
        # deadline. The uncapped seed is provenance, never executable authority.
        started = monotonic()
        budget = min(snapshot.policy.planning_budget_seconds, self.budget_seconds or snapshot.policy.planning_budget_seconds)
        deadline = min(started + budget, self.wall_deadline or float("inf"))
        manual = dict((snapshot.observation.ev_progress or {})["manual"])
        ordinary = replace(snapshot, observation=replace(snapshot.observation,
            ev_progress={**(snapshot.observation.ev_progress or {}), "manual": {**manual, "enabled": False}}))
        seed_planner = Planner(self.progress, max(0, (deadline - monotonic()) * .55), wall_deadline=deadline)
        seed_result = seed_planner.regular_plan(ordinary)
        if not seed_result.get("valid"):
            seed_result.update(valid=False, manual_refinement={"status":"seed_unverified"}, input_digest=snapshot.digest)
            return seed_result
        seed = Snapshot.from_dict(seed_result["effective_snapshot"]) if seed_result.get("effective_snapshot") else ordinary
        refined = completion_context(snapshot, seed, seed_result["flows"])
        remaining = deadline - monotonic() - .1
        if remaining < .3:
            self.started = started
            return self.failure(snapshot, "unverified", "Manual completion refinement has no remaining wall budget")
        final_planner = Planner(self.progress, remaining, wall_deadline=deadline)
        result = final_planner.regular_plan(refined)
        result.update(input_digest=snapshot.digest, snapshot_id=snapshot.id, seconds=monotonic()-started,
            manual_refinement={"status":"checked" if result.get("valid") else "unverified",
                "seed_digest":seed.digest, "seed_snapshot":json_data(seed), "seed_flows":seed_result["flows"],
                "seed_service":seed_result["service"], "original_digest":snapshot.digest},
            stages=seed_result["stages"] + result["stages"])
        if result.get("valid") and not result.get("effective_snapshot"):
            result["effective_snapshot"] = json_data(refined)
        # Expose the same bounded clock to any optional advisory stage.
        self.started, self.deadline = started, deadline
        self.validation_seconds = final_planner.validation_seconds
        self.solver_overrun = max(seed_planner.solver_overrun, final_planner.solver_overrun)
        self.stages = result["stages"]
        return result

    def manual_advisory(self, snapshot: Snapshot) -> dict[str, Any]:
        # Optional diagnostic work uses only the authoritative calculation's remaining
        # wall budget and audit reserve. No candidate means no invented prompt time.
        if self.remaining() < .5:
            return {"status": "unverified", "reason": "No remaining advisory/audit budget"}
        context = advisory_context(snapshot)
        if context is None:
            return {"status": "not_applicable"}
        if self.remaining() < .4:
            return {"status": "unverified", "reason": "Advisory construction consumed remaining budget"}
        model = self.model(context)
        allowance = min(3.0, self.remaining() * .5)
        if allowance < .2:
            return {"status": "unverified", "reason": "No remaining advisory solve budget"}
        candidate = self.run_model("manual_blocked_advisory", model, allowance, objective=model.economic)
        if not candidate["feasible"]:
            return {"status": "unverified", "reason": candidate["status"]}
        errors = self.validate_candidate(context, candidate["flows"])
        if errors:
            return {"status": "unverified", "errors": errors}
        instructions = additional_instructions(snapshot, context, candidate["flows"])
        return {"status": "checked" if instructions else "no_additional_instruction", "executable": False,
                "context": json_data(context), "context_digest": context.digest,
                "flows": candidate["flows"], "service": {}, "instruction": instructions[0] if instructions else None,
                "instructions": instructions,
                "source_snapshot_id": snapshot.id, "revision": snapshot.revision,
                "forecast_at": snapshot.forecast_at.isoformat()}

    def regular_plan(self, snapshot: Snapshot) -> dict[str, Any]:
        return self.resolve_appliance_conflict(snapshot, self.calculate(snapshot))

    def resolve_appliance_conflict(self, snapshot: Snapshot, result: dict[str, Any]) -> dict[str, Any]:
        task = snapshot.appliance
        if result.get("valid") or not task or not task.get("points") or task.get("started_at"):
            return result
        # Keep EV/ESS usable while a queued appliance awaits a user choice. Alternatives
        # are counterfactuals, not authority, and share the original wall-clock budget.
        conflict: dict[str, Any] = {"id":task["id"],"revision":task["revision"],
                                    "reason":result.get("reason",result["status"]),"later":None,"on_time":None}
        if result["status"] == "Infeasible":
            for name,change in (("on_time",{"approved_peak_kw":snapshot.capabilities.grid_connection_kw}),
                                ("later",{"deadline":(snapshot.intervals[-1].end-timedelta(seconds=task["curve_seconds"]-task["mean_duration_seconds"])).isoformat(),"asap":False})):
                allowance = min(6.0,max(0,(self.deadline-monotonic())*.2))
                if allowance < .3:
                    break
                proposal_started = monotonic()
                trial = replace(snapshot,appliance={**task,**change})
                model = self.model(trial)
                remaining = allowance - (monotonic() - proposal_started)
                if remaining <= .02:
                    break
                candidate = model.run(remaining)
                self.stages.append({"name": f"appliance_proposal:{name}",
                                    "total_seconds": monotonic() - proposal_started,
                                    **{key: value for key, value in candidate.items() if key not in ("flows", "values")}})
                if candidate["feasible"] and not validate(trial,candidate["flows"]):
                    evidence = plan_evidence(trial,candidate["flows"])
                    assert evidence is not None
                    conflict[name] = {"planned_start":evidence["planned_start"],"estimated_finish":evidence["estimated_finish"],
                                      **accounting(trial,candidate["flows"])}
        conflict["proposal_id"] = sha256(encode(conflict).encode()).hexdigest()
        left = self.deadline-monotonic()-.5
        if left < .3:
            result["appliance_conflict"] = conflict
            return result
        fallback = replace(snapshot,appliance={"id":None,"idle_w":task["idle_w"],"points":[]})
        base = Planner(self.progress, left, wall_deadline=self.deadline).calculate(fallback)
        base.update(appliance_conflict=conflict,input_digest=snapshot.digest,snapshot_id=snapshot.id)
        if base.get("valid") and not base.get("effective_snapshot"):
            base["effective_snapshot"] = json_data(fallback)
        return base

    def calculate(self, snapshot: Snapshot) -> dict[str, Any]:
        execution_protocol(snapshot)
        self.started = monotonic()
        self.deadline = self.started + min(snapshot.policy.planning_budget_seconds,self.budget_seconds if self.budget_seconds is not None else snapshot.policy.planning_budget_seconds)
        if self.wall_deadline is not None:
            self.deadline = min(self.deadline, self.wall_deadline)
        self.validation_seconds = 0.0
        self.solar_reserve = 0.0
        self.continuity_reserve = 0.0
        self.solver_overrun = 0.0
        self.reference_flows = None
        self.guard_reserve = 0.0
        self.coherent_scope = {}
        self.active_reserve = (min(30., max(0., self.deadline - monotonic()) * .28)
                               if (snapshot.execution or {}).get("running_task") else
                               min(6., max(0., self.deadline - monotonic()) * .08) if snapshot.observation.ev_power_kw > .1 else 0.)
        self.stages = []
        s = snapshot
        self.running_phase_lock = bool((s.execution or {}).get("running_task"))
        self.running_phase_necessity = {}
        service: dict[str, float] = {}
        permission_proposals: list[dict[str, Any]] = []
        reasons: list[dict[str, Any]] = []
        required_support = False
        same_phase_support_infeasible = False
        reference_model = self.model(s)
        reference_seed = self.starting_point(reference_model)
        reference = self.run_model(
            "required_reference",
            reference_model,
            max(1, self.remaining() * 0.10),
            reference_seed,
        )
        if (not reference["feasible"] and reference["status"] == "Time limit reached"
                and self.remaining() > 2):
            # A stage allowance is not the whole planning budget. Find a usable
            # required schedule before spending time on optional refinements.
            reference = self.run_model("required_reference_recovery", reference_model, self.remaining() - 2,
                                       reference_seed)
        if not reference["feasible"] and reference["status"] == "Infeasible" and self.remaining() > 3:
            # A late EV window can need ESS household support to avoid a larger necessary peak.
            support_model = self.model(s, grid_ess=True)
            support = self.run_model("required_ess_support", support_model, min(5, self.remaining() * 0.15))
            same_phase_support_infeasible = support["status"] == "Infeasible"
            higher = replace(
                s,
                appliance={**s.appliance,"approved_peak_kw":s.capabilities.grid_connection_kw} if s.appliance else None,
                goals=tuple(
                    replace(
                        g,
                        approval_state="granted",
                        approval_revision=g.revision,
                        approved_peak_kw=s.capabilities.grid_connection_kw,
                    )
                    for g in s.goals
                ),
            )
            alternative_model = self.model(higher)
            alternative = self.run_model(
                "required_support_counterfactual",
                alternative_model,
                min(5, self.remaining() * 0.15),
                self.starting_point(alternative_model),
            )
            if (
                support["feasible"]
                and alternative["feasible"]
                and not self.validate_candidate(s, support["flows"])
                and not self.validate_candidate(higher, alternative["flows"])
            ):
                supported, without = accounting(s, support["flows"]), accounting(higher, alternative["flows"])
                if (
                    supported["peak_kw"] < without["peak_kw"] - TOL
                    and supported["comparison_eur"] < without["comparison_eur"] - TOL
                ):
                    reference, reference_model = support, support_model
                    required_support = True
                    reasons.append(
                        {
                            "kind": "peak_precharge",
                            "counterfactual_peak_kw": without["peak_kw"],
                            "counterfactual_comparison_eur": without["comparison_eur"],
                            "text": "ESS household support restores the required EV goal while avoiding a larger necessary peak within 24 hours; losses and both inventories are included.",
                        }
                    )
        if not reference["feasible"] and reference["status"] == "Infeasible" and self.running_phase_lock:
            # The required reference and eligible joint ESS support were searched
            # in the current phase family first. Price/optional capture cannot
            # introduce a phase switch; unfinished searches never reach this path.
            running = (s.execution or {})["running_task"]
            self.running_phase_necessity = {"status":"Infeasible", "phase":running["phase"],
                "deadline":running["deadline"], "input_digest":s.digest, "service":{},
                "joint_support_infeasible":same_phase_support_infeasible}
            self.running_phase_lock = False
            reference_model = self.model(s)
            reference = self.run_model("required_reference_necessary_phase", reference_model,
                min(10.,self.remaining()*.3), self.starting_point(reference_model))
        if not reference["feasible"]:
            if reference["status"] != "Infeasible":
                return self.failure(
                    snapshot, reference["status"],
                    "Required schedule search ended without a feasible candidate; previous instructions continue only while valid"
                )
            relaxed = self.model(s, relaxed_service=True)
            physical = self.run_model(
                "travel_feasibility",
                relaxed,
                min(8.0, self.remaining() * 0.15),
                self.starting_point(relaxed),
                objective={},
            )
            if not physical["feasible"]:
                if physical["status"] != "Infeasible":
                    return self.failure(
                        snapshot,
                        physical["status"],
                        "Travel feasibility not established; timeout is not impossibility",
                    )
                trips = sorted(
                    (g for g in s.goals if g.kind == "trip"), key=lambda g: g.deadline, reverse=True
                )
                for trip in trips:
                    effective = tuple(
                        replace(i, withdrawal_kwh=0.0, available=False, ev_state_known=False)
                        if i.start >= trip.deadline
                        else i
                        for i in snapshot.intervals
                    )
                    trial = replace(snapshot, intervals=effective)
                    relaxed = self.model(trial, relaxed_service=True)
                    physical = self.run_model(
                        f"conditional_travel:{trip.id}",
                        relaxed,
                        min(8.0, self.remaining() * 0.15),
                        self.starting_point(relaxed),
                        objective={},
                    )
                    if physical["feasible"]:
                        s = trial
                        reasons.append(
                            {
                                "kind": "conditional_return",
                                "text": "This journey may lack departure energy. Preserve useful charging before it; subsequent battery state requires measured reconciliation.",
                            }
                        )
                        break
                    if physical["status"] != "Infeasible":
                        return self.failure(
                            snapshot, physical["status"], "Conditional travel diagnostic timed out"
                        )
                if not physical["feasible"]:
                    return self.failure(snapshot, "Infeasible", "No physical best-effort trajectory")
            achieved = None
            service_warm = physical["values"]
            tiers = sorted(s.goals, key=lambda g: (-g.priority, g.deadline, g.id))
            for goal in tiers:
                if goal.id not in relaxed.goal_slack or self.remaining() < 0.2:
                    continue
                slack = relaxed.goal_slack[goal.id]
                result = self.run_model(
                    f"service:{goal.id}",
                    relaxed,
                    self.remaining() * 0.25,
                    service_warm,
                    objective={slack: 1.0},
                )
                if not result["feasible"]:
                    return self.failure(snapshot, result["status"], "Best-effort model has no incumbent")
                achieved = result
                service_warm = result["values"]
                value = result["values"][slack]
                relaxed.linear.row([(slack, 1)], upper=value + 1e-6)
            if achieved is None:
                return self.failure(snapshot, "Infeasible", "No attainable goal profile")
            service = {
                g.id: min(
                    g.target(s.capabilities, s.policy),
                    achieved["flows"]["ev_energy"][s.checkpoint_index(g.deadline)],
                )
                for g in tiers
                if s.intervals[0].start <= g.deadline <= s.intervals[-1].end
            }
            reference_model = self.model(s, service=service)
            reference = self.run_model(
                "best_effort_economics",
                reference_model,
                self.remaining() * 0.3,
                self.starting_point(reference_model) or reference_model.warm_from(achieved["flows"]),
            )
            if not reference["feasible"]:
                return self.failure(snapshot, reference["status"], "No authorized best-effort incumbent")
            reasons.append(
                {
                    "kind": "shortfall",
                    "text": "Original goals preserved; executable service is best effort within current permissions.",
                }
            )
        errors = self.validate_candidate(s, reference["flows"], service)
        if errors:
            return self.failure(snapshot, "invalid_solution", "; ".join(errors))
        if self.on_checked and s == snapshot and not service:
            # Checkpoint the independently verified physical and required-service
            # witness before the remaining legacy economic and admission stages.
            flows = reference["flows"]
            witness = self.failure(snapshot, "checked_required_candidate", "Required goals and physical path verified")
            witness.update(input_digest=snapshot.digest, flows=flows, summary=accounting(snapshot, flows),
                           validation={"passed": True, "scope": "required_service"})
            if monotonic() < self.deadline:
                self.on_checked(witness)
        self.guard_reserve = min(12., self.remaining() * .18)
        for goal in sorted(s.goals, key=lambda g: (-g.priority, g.deadline)):
            achieved_energy = service.get(goal.id, goal.target(s.capabilities, s.policy))
            if not s.ev_known_at(s.checkpoint_index(goal.deadline)):
                continue
            if achieved_energy >= goal.target(s.capabilities, s.policy) - TOL or self.remaining() < 1:
                continue
            if goal.approval_state == "rejected":
                continue
            diagnostic_goal = replace(
                goal,
                approved_peak_kw=s.capabilities.grid_connection_kw,
                approval_state="granted",
                approval_revision=goal.revision,
            )
            trial = replace(s, goals=tuple(diagnostic_goal if g.id == goal.id else g for g in s.goals))
            diagnostic_service = {**service, goal.id: goal.target(s.capabilities, s.policy)}
            permission_model = self.model(trial, service=diagnostic_service)
            permission_result = self.run_model(
                f"permission_diagnostic:{goal.id}",
                permission_model,
                min(4.0, self.remaining() * 0.2),
                seed(permission_model),
            )
            if permission_result["feasible"] and not self.validate_candidate(
                trial, permission_result["flows"], diagnostic_service
            ):
                required_peak = accounting(trial, permission_result["flows"])["peak_kw"]
                automatic = max(
                    s.policy.automatic_peak_kw, s.observation.monthly_peak_kw, s.policy.billing_floor_kw
                )
                if required_peak > automatic + TOL:
                    if goal.rejected_peak_kw is not None and required_peak <= goal.rejected_peak_kw + TOL:
                        continue
                    permission_proposals.append(
                        {
                            "goal_id": goal.id,
                            "revision": goal.revision,
                            "proposed_peak_kw": required_peak,
                            "shortfall_kwh": goal.target(s.capabilities, s.policy) - achieved_energy,
                            "state": "pending",
                            "text": "A feasible diagnostic meets this goal with a higher task-specific ceiling. This is forecast evidence, not an unavoidable realized peak.",
                            "diagnostic_status": permission_result["status"],
                        }
                    )
        selected, selected_model = reference, reference_model
        reference_flows = reference["flows"]
        self.reference_flows = reference_flows
        self.continuity_reserve = min(6.0, self.remaining() * .06)
        exceptional_windows: list[tuple[int, int]] = []
        normal_ceilings = [
            max(
                s.policy.normal_soc_percent / 100 * s.capabilities.ev_capacity_kwh,
                reference_flows["ev_energy"][t + 1],
            )
            for t in range(len(s.intervals))
        ]
        if self.remaining() > 1:
            normal_model = self.model(
                s,
                optional=True,
                service=service,
                ceilings=normal_ceilings,
                tight_ceilings=True,
                grid_ess=required_support,
            )
            normal_model.add_optional_peak_limits(reference_flows)
            coherent_model, coherent_scope = fixed_grid_reference(normal_model, reference_flows)
            self.coherent_scope = coherent_scope
            self.coherent_scope["outcome"] = "skipped_budget" if coherent_model is not None else "not_applicable"
            if coherent_model is not None and self.remaining() > 2:
                coherent = self.run_model("coherent_grid_reference", coherent_model,
                                          min(8., self.remaining() * .08),
                                          coherent_model.warm_from(reference_flows))
                self.coherent_scope["solver_status"] = coherent["status"]
                self.coherent_scope["outcome"] = "unverified" if not coherent["feasible"] else "checked"
                if coherent["feasible"]:
                    candidate_errors = self.continuity_errors(normal_model, coherent["flows"])
                    self.coherent_scope["audit_errors"] = candidate_errors
                    if not candidate_errors and self.prefer_result(selected, selected_model, coherent, normal_model):
                        selected, selected_model = coherent, normal_model
                        self.coherent_scope["outcome"] = "retained"
            # The normal model below has no fixed-prefix restriction, including on timeout.
            # Preserve time for one final solar pass before optional probes consume the budget.
            self.solar_reserve = min(6.0, self.remaining() * .10)
            solar_start = {**selected, "values": normal_model.warm_from(selected["flows"])}
            solar_start = self.prefer_solar(normal_model, solar_start,
                                            min(8.0, max(2.0, self.remaining() * .18)))
            if self.prefer_result(selected, selected_model, solar_start, normal_model):
                selected, selected_model = solar_start, normal_model
                reasons.append({"kind": "joint_capture", "text":
                                "Checked bounded solar allocation retained before the full joint search."})
            normal_seed = self.starting_point(normal_model) or normal_model.warm_from(selected["flows"])
            seed_result: dict[str, Any] = {
                "status": "Feasible incumbent",
                "feasible": True,
                "values": normal_seed,
                "flows": {
                    name: [normal_seed[i] for i in indexes]
                    for name, indexes in normal_model.linear.variables.items()
                },
            }
            if (normal_model.linear.accepts(normal_seed)
                    and not self.validate_candidate(s, seed_result["flows"], service)
                    and not rolling_comparison_errors(s, reference_flows, seed_result["flows"])):
                if self.prefer_result(selected, selected_model, seed_result, normal_model):
                    selected, selected_model = seed_result, normal_model
            normal_seed = normal_model.warm_from(selected["flows"])
            normal = self.run_model(
                "normal_ceiling_joint",
                normal_model,
                self.remaining() * 0.50,
                normal_seed,
            )
            seed_result["status"] = normal["status"]
            rolling_errors = (
                rolling_comparison_errors(s, reference_flows, normal["flows"]) if normal["feasible"] else []
            )
            if rolling_errors and self.remaining() > 2:
                time_indexes = {i.start.isoformat(): t for t, i in enumerate(s.intervals)}
                bad_origins = {
                    time_indexes[error.rsplit(" at ", 1)[-1]]
                    for error in rolling_errors
                    if error.rsplit(" at ", 1)[-1] in time_indexes
                }
                normal_model.add_rolling_limits(reference_flows, origins=bad_origins)
                normal = self.run_model(
                    "rolling_window_repair",
                    normal_model,
                    self.remaining() * 0.45,
                    normal_model.complete_warm(normal_seed),
                )
            if (
                normal["feasible"]
                and not self.validate_candidate(s, normal["flows"], service)
                and not rolling_comparison_errors(s, reference_flows, normal["flows"])
            ):
                if self.prefer_result(selected, selected_model, normal, normal_model):
                    selected, selected_model = normal, normal_model
                    reasons.append(
                        {
                            "kind": "joint_capture",
                            "text": "Normal-ceiling EV and ESS capture selected together; cash and both residual inventories pass rolling 24-hour comparisons.",
                        }
                    )
        if self.remaining() > 1:
            candidate_model = self.model(s, optional=True, service=service, grid_ess=required_support)
            candidate_model.add_optional_peak_limits(reference_flows)
            candidate = self.run_model(
                "exceptional_opportunity_probe",
                candidate_model,
                self.remaining() * 0.20,
                candidate_model.warm_from(selected["flows"]),
            )
            if candidate["feasible"] and not self.validate_candidate(s, candidate["flows"], service):
                ceilings = [
                    max(
                        s.policy.normal_soc_percent / 100 * s.capabilities.ev_capacity_kwh,
                        reference_flows["ev_energy"][t + 1],
                    )
                    for t in range(len(s.intervals))
                ]
                # Group contiguous actual solar availability; later diagnostics may use physical 100%.
                windows: list[tuple[int, int]] = []
                left = None
                for t, interval in enumerate(s.intervals):
                    useful = interval.available and interval.pv_ac_kw + interval.pv_dc_kw > 0.05
                    if useful and left is None:
                        left = t
                    if left is not None and (not useful or t == len(s.intervals) - 1):
                        windows.append((left, t if not useful else t + 1))
                        left = None
                rejected: set[int] = set()
                for left, right in windows:
                    if not any(
                        candidate["flows"]["ev_energy"][t + 1] > ceilings[t] + TOL
                        and candidate["flows"]["amps_one"][t] + candidate["flows"]["amps_three"][t] > TOL
                        for t in range(left, right)
                    ):
                        # Later smoothing/certification must not create an unproven exception here.
                        rejected.update(range(left, right))
                        continue
                    if self.remaining() < 2:
                        rejected.update(range(left, right))
                        continue
                    diagnostic_ceilings = [s.capabilities.ev_capacity_kwh] * len(s.intervals)
                    for t in range(0, right):
                        diagnostic_ceilings[t] = ceilings[t]
                    diagnostic = self.model(
                        s,
                        optional=True,
                        service=service,
                        ceilings=diagnostic_ceilings,
                        grid_ess=required_support,
                    )
                    v = diagnostic.linear.variables
                    for name in ("ev_energy", "ess_solar", "ess_grid"):
                        diagnostic.linear.row([(v[name][-1], 1)], lower=candidate["flows"][name][-1] - TOL)
                    imports = [
                        (v[name][t], i.hours)
                        for t, i in enumerate(s.intervals)
                        for name in ("grid_ev", "grid_house", "grid_store")
                    ]
                    diagnostic.linear.row(
                        imports, upper=accounting(s, candidate["flows"])["imports_kwh"] + TOL
                    )
                    result = self.run_model(
                        f"later_replacement:{left}", diagnostic, min(2.0, self.remaining() * 0.15)
                    )
                    if result["feasible"] or result["status"] != "Infeasible":
                        # A timeout cannot establish scarcity; keep unvalidated extra energy disabled.
                        rejected.update(range(left, right))
                    else:
                        exceptional_windows.append((left, right))
                        reasons.append(
                            {
                                "kind": "scarce_solar",
                                "start": s.intervals[left].start.isoformat(),
                                "text": "This additional solar opportunity cannot be replaced later with matching EV/ESS inventories and no additional imports.",
                            }
                        )
                if rejected:
                    final_ceilings = [
                        ceilings[t] if t in rejected else s.capabilities.ev_capacity_kwh
                        for t in range(len(s.intervals))
                    ]
                    candidate_model = self.model(
                        s, optional=True, service=service, ceilings=final_ceilings, grid_ess=required_support
                    )
                    candidate_model.add_optional_peak_limits(reference_flows)
                    candidate = self.run_model(
                        "health_constrained_joint",
                        candidate_model,
                        self.remaining() * 0.45,
                        candidate_model.warm_from(selected["flows"]),
                    )
                if candidate["feasible"] and not self.validate_candidate(s, candidate["flows"], service):
                    rolling_errors = rolling_comparison_errors(s, reference_flows, candidate["flows"])
                    if not rolling_errors and self.prefer_result(selected, selected_model, candidate, candidate_model):
                        selected, selected_model = candidate, candidate_model
                        reasons.append(
                            {
                                "kind": "joint_capture",
                                "text": "EV and ESS capture selected together; combined cash and both residual inventories pass the rolling 24-hour comparison.",
                            }
                        )
                    elif rolling_errors:
                        reasons.append({"kind": "optional_rejected", "text": rolling_errors[0]})
        # One authorized ESS peak-intervention candidate; no standing reserve or price arbitrage.
        if self.remaining() > 2 and any(
            i.house_kw - i.pv_ac_kw > max(s.policy.billing_floor_kw, s.observation.monthly_peak_kw)
            for i in s.intervals[: min(288, len(s.intervals))]
        ):
            support_model = self.model(s, optional=selected_model.optional, service=service, grid_ess=True)
            for t, interval in enumerate(s.intervals):
                future_peak = any(
                    j.house_kw - j.pv_ac_kw > max(s.policy.billing_floor_kw, s.observation.monthly_peak_kw)
                    for j in s.intervals[t:]
                    if interval.start < j.start <= interval.start + timedelta(hours=24)
                )
                if not future_peak:
                    support_model.linear.upper[support_model.linear.variables["grid_store"][t]] = 0
            support = self.run_model(
                "specific_peak_precharge",
                support_model,
                self.remaining() * 0.4,
                support_model.warm_from(selected["flows"]),
            )
            if (
                support["feasible"]
                and not self.validate_candidate(s, support["flows"], service)
                and not rolling_comparison_errors(s, reference_flows, support["flows"])
            ):
                if self.prefer_result(selected, selected_model, support, support_model):
                    selected, selected_model = support, support_model
                    reasons.append(
                        {
                            "kind": "peak_precharge",
                            "text": "Deliberately allow a smaller peak now to avoid a larger forecast peak within 24 hours; comparison includes losses and inventories.",
                        }
                    )
            # Show a task-specific ESS request only when the expanded strategy improves the executable one.
            future_peaks = [
                i
                for i in s.intervals
                if i.house_kw - i.pv_ac_kw
                > max(s.policy.automatic_peak_kw, s.observation.monthly_peak_kw, s.policy.billing_floor_kw)
            ]
            if future_peaks and self.remaining() > 2:
                peak = max(future_peaks, key=lambda i: i.house_kw - i.pv_ac_kw)
                identity = f"ess-peak-{peak.start.isoformat()}"
                previous = next(
                    (g for g in s.peak_permissions if g.id == identity and g.forecast_id == s.forecast_id),
                    None,
                )
                if previous is None or previous.state != "rejected":
                    grant = PeakPermission(
                        identity, s.forecast_id, peak.start, s.capabilities.grid_connection_kw, "granted"
                    )
                    trial = replace(s, peak_permissions=s.peak_permissions + (grant,))
                    expanded_model = self.model(
                        trial, optional=selected_model.optional, service=service, grid_ess=True
                    )
                    expanded = self.run_model(
                        "ess_permission_diagnostic",
                        expanded_model,
                        min(3, self.remaining() * 0.2),
                        expanded_model.warm_from(selected["flows"]),
                    )
                    if (
                        expanded["feasible"]
                        and not self.validate_candidate(trial, expanded["flows"])
                        and not rolling_comparison_errors(trial, reference_flows, expanded["flows"])
                    ):
                        current, proposed = (
                            accounting(s, selected["flows"]),
                            accounting(trial, expanded["flows"]),
                        )
                        automatic = max(
                            s.policy.automatic_peak_kw,
                            s.observation.monthly_peak_kw,
                            s.policy.billing_floor_kw,
                        )
                        purchase_peak = max(
                            (
                                sum(
                                    expanded["flows"][name][t] * s.intervals[t].hours * 4
                                    for name in ("grid_ev", "grid_house", "grid_store")
                                    for t in slots
                                )
                                + (s.observation.quarter_import_kwh * 4 if slots[0] == 0 else 0)
                                for slots in expanded_model.quarters.values()
                                if any(expanded["flows"]["grid_store"][t] > TOL for t in slots)
                            ),
                            default=0,
                        )
                        if (
                            purchase_peak > automatic + TOL
                            and proposed["comparison_eur"] < current["comparison_eur"] - TOL
                            and proposed["peak_kw"] < current["peak_kw"] - TOL
                        ):
                            permission_proposals.append(
                                {
                                    "goal_id": identity,
                                    "kind": "ess_peak",
                                    "title": "ESS peak prevention",
                                    "revision": 1,
                                    "forecast_id": s.forecast_id,
                                    "deadline": peak.start.isoformat(),
                                    "proposed_peak_kw": purchase_peak,
                                    "shortfall_kwh": 0,
                                    "state": "pending",
                                    "text": "A smaller peak during this specific precharge avoids a larger forecast household peak within 24 hours. The automatic portion continues while approval is pending.",
                                }
                            )
        before_dispatch = selected
        selected = self.prefer_dispatch(selected_model, selected, min(8.0, self.remaining() * .5))
        if selected is not before_dispatch:
            reasons.append({"kind": "joint_dispatch", "text":
                            "Sources and ESS dispatch refined for the selected EV schedule before continuity review."})
        reserved = self.solar_reserve
        self.solar_reserve = 0.0
        if selected_model.optional:
            before_solar = selected
            selected = self.prefer_solar(selected_model, selected, min(reserved, self.remaining() * .75))
            if selected is not before_solar:
                reasons.append({"kind": "solar_allocation", "text":
                                "Checked bounded solar allocation improved the plan before source certification."})
        selected = self.prefer_earlier(selected_model, selected, min(8.0, self.remaining() * .35))
        self.continuity_reserve = 0.0
        selected = self.review_continuity("final_continuity", selected_model, selected,
                                           min(24.0, self.remaining() * .85))
        continuity_review = selected["continuity_review"]
        protected = ChargingContinuity(selected_model, selected["flows"], [
            ChargingWindow(r["first"], r["last"], r["available"]) for r in continuity_review["windows"]])
        economic_status = selected["status"]
        polish_reference_summary = accounting(s, selected["flows"])
        before_score = selected.get("economic_baseline", selected_model.value(
            selected_model.economic, selected["values"]))
        before_cash = selected.get("cash_baseline", selected_model.value(
            selected_model.cash, selected["values"]))
        planning_status = economic_status
        source_certificate = False
        if self.remaining() > 0.5:
            source_model = self.model(
                s,
                optional=True,
                service=service,
                ceilings=selected_model.ceilings,
                tight_ceilings=selected_model.tight_ceilings,
                grid_ess=any(v > TOL for v in selected["flows"]["grid_store"]),
            )
            source_model.add_continuity_limits()
            protected.protect(source_model)
            timing = protected.timing_terms(source_model)
            source_model.linear.row(list(timing.items()), upper=source_model.value(
                timing, source_model.warm_from(selected["flows"])) + 1e-6)
            continuity = source_model.continuity_objective()
            source_model.linear.row(list(continuity.items()), upper=source_model.value(
                continuity, source_model.warm_from(selected["flows"])) + 1e-6)
            source_model.linear.row(list(source_model.economic.items()),
                                    upper=before_score + s.policy.polish_tolerance_eur + TOL)
            source_model.linear.row(list(source_model.cash.items()),
                                    upper=before_cash + s.policy.polish_tolerance_eur + TOL)
            for _, slots in source_model.quarters.items():
                original_import = sum(
                    sum(selected["flows"][name][t] for name in ("grid_ev", "grid_house", "grid_store"))
                    * s.intervals[t].hours
                    for t in slots
                )
                source_model.linear.row(
                    [
                        (source_model.linear.variables[name][t], s.intervals[t].hours)
                        for t in slots
                        for name in ("grid_ev", "grid_house", "grid_store")
                    ],
                    upper=original_import + 1e-7,
                )
            adjustable = {
                "ev_energy",
                "grid_ev",
                "grid_cumulative",
                "amps_one",
                "amps_three",
                "start",
                "phase_change",
                "phase_restart",
                "variation",
                "phase_setting",
                "causal_witness",
                "grid_direction",
                "restart_wait",
                "execution_loss",
            }
            for name, indexes in source_model.linear.variables.items():
                if name in adjustable or name.startswith(("peak_", "quarter_")):
                    continue
                for index, value in zip(indexes, selected["flows"][name]):
                    source_model.linear.lower[index] = value
                    source_model.linear.upper[index] = value
            for t, index in enumerate(source_model.linear.variables["ev_energy"]):
                source_model.linear.upper[index] = selected["flows"]["ev_energy"][t] + TOL
            for goal in s.goals:
                at = max(
                    s.intervals[0].start,
                    goal.deadline - timedelta(minutes=s.policy.completion_margin_minutes),
                )
                k = s.checkpoint_index(at)
                source_model.linear.lower[source_model.linear.variables["ev_energy"][k]] = min(
                    goal.target(s.capabilities, s.policy), selected["flows"]["ev_energy"][k]
                )
            source_result = self.run_model(
                "minimum_necessary_grid_certificate",
                source_model,
                self.remaining() - 0.3,
                source_model.warm_from(selected["flows"]),
                objective={source_model.linear.variables["grid_cumulative"][-1]: 1.0},
            )
            if (source_result["feasible"]
                    and source_model.linear.accepts(source_model.warm_from(source_result["flows"]))
                    and not self.validate_candidate(s, source_result["flows"], service)):
                if not selected_model.optional or not rolling_comparison_errors(
                    s, reference_flows, source_result["flows"]
                ):
                    selected = source_result
                    source_certificate = source_result["status"] == "Optimal"
        self.active_reserve = 0.0
        before_active = selected
        if (s.execution or {}).get("running_task"):
            reviewed, active_review = review_running(self, selected_model, selected, before_score, before_cash)
            if reviewed is None:
                failed = self.failure(snapshot, "unverified", "Running-task phase-preserving replacement unverified; prior execution retains only its existing authority")
                failed["running_task_review"] = active_review
                return failed
            selected = reviewed
        else:
            selected, active_review = self.review_active_continuation(selected_model, selected, before_score, before_cash)
        if selected is not before_active:
            source_certificate = False
        guard_budget, self.guard_reserve = self.guard_reserve, 0.0
        if self.progress:
            self.progress("cautious_deadline")
        deadline_guard = deadline_certificate(s, selected["flows"], min(guard_budget, self.remaining() - .1), service)
        if deadline_guard.get("attempts"):
            self.stages.append({"name": "cautious_deadline", "status": deadline_guard["status"],
                                "seconds": deadline_guard.get("seconds", 0), "scope": deadline_guard.get("scope")})
        output = self.output(snapshot, s, selected, reference, service, reasons, exceptional_windows)
        output["active_continuation_review"] = active_review
        output["running_task_review"] = active_review if (s.execution or {}).get("running_task") else {"status":"not_applicable"}
        if active_review.get("allowance"):
            output["running_allowance"] = active_review["allowance"]
        output["coherent_candidate"] = self.coherent_scope
        output["deadline_guard"] = deadline_guard
        output["reference_fingerprint"] = sha256(encode(reference["flows"]).encode()).hexdigest()
        output["status"] = ("Transition candidate checked" if s.execution is not None
                            and output.get("execution_transition", {}).get("has_transitions")
                            else planning_status)
        output["minimum_grid_certified"] = source_certificate
        output["permission_proposals"] = permission_proposals
        output["polish_reference_summary"] = polish_reference_summary
        final_continuity = ChargingContinuity(selected_model, selected["flows"])
        for window, record in zip(protected.windows, continuity_review["windows"]):
            record["sessions_final"] = final_continuity.sessions(window)
        output["continuity_review"] = continuity_review
        return output

    def failure(self, s: Snapshot, status: str, reason: str) -> dict[str, Any]:
        return {
            "id": uuid4().hex,
            "snapshot_id": s.id,
            "revision": s.revision,
            "status": status,
            "valid": False,
            "reason": reason,
            "stages": self.stages,
            "summary": {},
            "seconds": monotonic() - self.started,
        }

    def output(
        self,
        original: Snapshot,
        s: Snapshot,
        result: dict[str, Any],
        reference: dict[str, Any] | None,
        service: dict[str, float],
        reasons: list[dict[str, Any]],
        exceptional: list[tuple[int, int]],
    ) -> dict[str, Any]:
        flows = result["flows"]
        goals = []
        for goal in original.goals:
            if not s.intervals[0].start <= goal.deadline <= s.intervals[-1].end:
                continue
            k = s.checkpoint_index(goal.deadline)
            target = goal.target(s.capabilities, s.policy)
            actual = flows["ev_energy"][k]
            known_state = s.ev_known_at(k)
            ready_index = k
            if actual >= target - TOL and known_state:
                while ready_index > 0 and flows["ev_energy"][ready_index - 1] >= target - TOL:
                    ready_index -= 1
            ready_at = s.intervals[0].start if ready_index == 0 else s.intervals[ready_index - 1].end
            margin = (
                (goal.deadline - ready_at).total_seconds() / 60
                if actual >= target - TOL and known_state
                else None
            )
            goals.append(
                {
                    **json_data(goal),
                    "target_kwh": target,
                    "planned_kwh": actual if known_state else None,
                    "shortfall_kwh": max(0, target - actual) if known_state else None,
                    "status": ("scheduled" if actual >= target - TOL else "shortfall")
                    if known_state
                    else "manual_reference_required" if ((original.observation.ev_progress or {}).get("manual") or {}).get("enabled")
                    else "progress_unavailable" if original.observation.ev_progress
                    and not original.observation.ev_progress["usable"] else "unknown_return_state",
                    "completion_at": ready_at.isoformat() if margin is not None else None,
                    "completion_margin_minutes": margin,
                    "desired_margin_met": margin is not None and margin >= s.policy.completion_margin_minutes,
                    "external_charging_required": goal.kind == "trip"
                    and goal.withdrawal(s.policy)
                    + s.policy.arrival_reserve_km * s.policy.consumption_kwh_per_100km / 100
                    > s.capabilities.ev_capacity_kwh,
                }
            )
        sessions: list[dict[str, Any]] = []
        left = None
        for t in range(len(s.intervals) + 1):
            power = (
                (flows["amps_one"][t] + 3 * flows["amps_three"][t]) * s.capabilities.voltage / 1000
                if t < len(s.intervals)
                else 0
            )
            if power > TOL and left is None:
                left = t
            if left is not None and power <= TOL:
                sessions.append(
                    {
                        "id": f"ev-{s.intervals[left].start.isoformat()}",
                        "resource": "ev",
                        "title": "EV charging",
                        "start": s.intervals[left].start.isoformat(),
                        "end": s.intervals[t - 1].end.isoformat(),
                        "energy_kwh": sum(
                            sum(flows[name][k] for name in EV_CHARGING_ROUTES
                                if name in flows)
                            * s.intervals[k].hours
                            * s.capabilities.ev_efficiency
                            for k in range(left, t)
                        ),
                        "goal_ids": [],
                        "reason": "Required goal progress and/or jointly selected eligible solar inventory",
                    }
                )
                left = None
        attribute_ev_sessions(s, flows, sessions)
        extra = max(0.0, flows["ev_energy"][-1] - reference["flows"]["ev_energy"][-1]) if reference else 0.
        conditional_tasks: list[dict[str, Any]] = []
        remaining_optional = extra
        for session in sessions:
            if reference is None or remaining_optional <= TOL:
                break
            slots = [
                t
                for t, i in enumerate(s.intervals)
                if i.start.isoformat() >= session["start"] and i.end.isoformat() <= session["end"]
            ]
            eligible = sum(
                max(
                    0,
                    flows["pv_ev"][t]
                    + flows["solar_dis_ev"][t]
                    - reference["flows"]["pv_ev"][t]
                    - reference["flows"]["solar_dis_ev"][t],
                )
                * s.intervals[t].hours
                * s.capabilities.ev_efficiency
                for t in slots
            )
            quantity = min(remaining_optional, eligible)
            if quantity <= TOL:
                continue
            conditional_tasks.append(
                {
                    "id": f"solar-capture-{session['start']}",
                    "title": "EV solar capture",
                    "origin": "catalogue.ev_surplus_capture",
                    "scheduled_start": session["start"],
                    "deadline": session["end"],
                    "quantity_kwh": quantity,
                    "target_ev_kwh": flows["ev_energy"][slots[-1] + 1],
                    "source": "eligible solar/ESS only",
                    "allowed_modes": list(s.capabilities.phases),
                    "reason": "Selected jointly with ESS; cash and both residual inventories pass rolling 24-hour comparisons",
                    "forecast_id": s.forecast_id,
                }
            )
            session["title"] = "EV charging · solar capture"
            remaining_optional -= quantity
        if extra > TOL and not any(r["kind"] == "joint_capture" for r in reasons):
            reasons.append(
                {
                    "kind": "joint_capture",
                    "text": "Selected solar inventory and required service share one trajectory; all rolling comparisons passed.",
                }
            )
        ev_session_count = len(sessions)
        ess_left = None
        previous_mode = 0
        for t in range(len(s.intervals) + 1):
            incoming = (
                (flows["pv_store"][t] + flows["grid_store"][t]) * s.capabilities.ac_charge_efficiency
                + flows["dc_store"][t] * s.capabilities.dc_efficiency
                if t < len(s.intervals)
                else 0
            )
            outgoing = (
                sum(flows[name][t] for name in ("solar_dis_ev", "solar_dis_house", "grid_dis_house", "grid_dis_ev",
                                                "solar_dis_export", "grid_dis_export") if name in flows)
                / s.capabilities.ac_discharge_efficiency
                if t < len(s.intervals)
                else 0
            )
            mode = 1 if incoming > 0.05 else -1 if outgoing > 0.05 else 0
            if ess_left is not None and mode != previous_mode:
                sessions.append(
                    {
                        "id": f"ess-{s.intervals[ess_left].start.isoformat()}",
                        "resource": "ess",
                        "title": "ESS charging" if previous_mode == 1 else "ESS supplying loads",
                        "start": s.intervals[ess_left].start.isoformat(),
                        "end": s.intervals[t - 1].end.isoformat(),
                        "energy_kwh": sum(
                            abs(
                                (flows["pv_store"][k] + flows["grid_store"][k])
                                * s.capabilities.ac_charge_efficiency
                                + flows["dc_store"][k] * s.capabilities.dc_efficiency
                                - sum(
                                    flows[name][k]
                                    for name in ("solar_dis_ev", "solar_dis_house", "grid_dis_house", "grid_dis_ev",
                                                 "solar_dis_export", "grid_dis_export") if name in flows
                                )
                                / s.capabilities.ac_discharge_efficiency
                            )
                            * s.intervals[k].hours
                            for k in range(ess_left, t)
                        ),
                        "goal_ids": [],
                        "reason": "Joint household/EV support and surplus capture; source and peak permissions remain binding",
                    }
                )
                ess_left = None
            if mode and ess_left is None:
                ess_left = t
            previous_mode = mode
        sessions.sort(key=lambda item: item["start"])
        grouped = []
        last_ess = None
        for session in sessions:
            if session["resource"] == "ess":
                if (
                    last_ess is not None
                    and session["title"] == last_ess["title"]
                    and (instant(session["start"]) - instant(last_ess["end"])).total_seconds() <= 1800
                ):
                    last_ess["end"] = session["end"]
                    last_ess["energy_kwh"] += session["energy_kwh"]
                    last_ess["contains_pauses"] = True
                    continue
                last_ess = session
            grouped.append(session)
        sessions = sorted(grouped, key=lambda item: item["start"])
        summary: dict[str, Any] = dict(accounting(s, flows))
        last_phase = s.observation.ev_phases
        phase_switches = 0
        for t in range(len(s.intervals)):
            mode = 3 if flows["three"][t] > 0.5 else 1 if flows["one"][t] > 0.5 else 0
            if mode:
                phase_switches += mode != last_phase
                last_phase = mode
        summary.update(
            {
                "ev_terminal_state_known": s.ev_known_at(len(s.intervals)),
                "optional_ev_kwh": extra,
                "sessions": ev_session_count,
                "ess_sessions": len(sessions) - ev_session_count,
                "phase_changes": phase_switches,
                "three_phase_activation_changes": sum(
                    abs(flows["three"][t] - flows["three"][t - 1]) > 0.5 for t in range(1, len(s.intervals))
                ),
                "validation": "passed",
                "intervals": len(s.intervals),
                "provenance": s.provenance,
            }
        )
        output = {
            "id": uuid4().hex,
            "snapshot_id": original.id,
            "revision": original.revision,
            "status": result["status"],
            "valid": True,
            "goals": goals,
            "flows": flows,
            "intervals": [{**json_data(i),"background_kw":i.house_kw,"dishwasher_kw":power,"house_kw":i.house_kw+power}
                          for i,power in zip(s.intervals,resolved_power(s,flows))] if s.appliance else json_data(s.intervals),
            "appliance": plan_evidence(s,flows),
            "sessions": sessions,
            "conditional_tasks": conditional_tasks,
            "reservations": reservations(s, flows),
            "ess_stock_origin_kwh": s.ess_stock_origin_kwh,
            "initial_quarter_kwh": s.observation.quarter_import_kwh,
            "forecast_at": s.forecast_at.isoformat(),
            "execution": json_data(s.execution),
            "peak_permissions": json_data(s.peak_permissions),
            "summary": summary,
            "reasons": reasons,
            "service": service,
            "exceptional_windows": exceptional,
            "stages": self.stages,
            "seconds": monotonic() - self.started,
            "input_digest": original.digest,
            "effective_snapshot": json_data(s) if s != original else None,
        }
        if reference is not None:
            output["reference_summary"] = accounting(s, reference["flows"])
            output["reference_flows"] = reference["flows"]
        if s.execution is not None:
            endpoints = flows["ev_energy"] if reference is not None else None
            trace = transition_trace(s, flows["amps_one"], flows["amps_three"], endpoints)
            powers = transition_power(s, flows["amps_one"], flows["amps_three"], endpoints)
            output["execution_transition"] = {
                "protocol": execution_protocol(s),
                "kind": "calculated_transition_forecast",
                "measured": False,
                "input_digest": s.digest, "trace_digest": sha256(encode(trace).encode()).hexdigest(),
                "has_transitions": any(len(segments) > 1 for segments in trace),
                "interval_peak_kw": [peak for _, peak in powers],
                "scope": "fixed requested profile; joint source/stock/peak allocation, independently audited",
                "assumptions": {
                    "phase_forecast_seconds": PHASE_SWITCH_SECONDS,
                    "phase_stop_seconds": PHASE_STOP_SECONDS,
                    "same_phase_settle_seconds": RESTART_SETTLE_SECONDS,
                    "minimum_downward_step_seconds": CURRENT_STEP_SECONDS,
                    "stop_confirmation_seconds": STOP_CONFIRM_SECONDS,
                    "selector_readiness_seconds": SELECTOR_READY_SECONDS,
                    "pending_current_readback_seconds": CURRENT_READBACK_SECONDS,
                    "phase_start_delivery_seconds": PHASE_START_DELIVERY_SECONDS,
                    "same_phase_start_delivery_seconds": SAME_PHASE_START_DELIVERY_SECONDS,
                    "quantity_endpoint": "existing task quantity; measured counter stops live execution",
                },
            }
        output["execution_id"] = execution_identity(output)
        return output


def plan_snapshot(data: dict[str, Any], progress: Callable[[str], None] | None = None, *,
                  wall_deadline: float | None = None,
                  on_checked: Callable[[dict[str, Any]], None] | None = None) -> dict[str, Any]:
    """Spawn-safe worker entry point; imports no HA client or controller."""
    return Planner(progress, wall_deadline=wall_deadline, on_checked=on_checked).plan(Snapshot.from_dict(data))


def plan_joint_snapshot(data: dict[str, Any], progress: Callable[[str], None] | None = None, *,
                        wall_deadline: float | None = None,
                        on_checked: Callable[[dict[str, Any]], None] | None = None) -> dict[str, Any]:
    """Spawn-safe V5 planning entry point for staged application verification."""
    return Planner(progress, wall_deadline=wall_deadline, on_checked=on_checked).plan_joint(Snapshot.from_dict(data))


def plan_default_snapshot(data: dict[str, Any], progress: Callable[[str], None] | None = None, *,
                          wall_deadline: float | None = None,
                          on_checked: Callable[[dict[str, Any]], None] | None = None) -> dict[str, Any]:
    """Production calculation with ordinary V5 planning and guarded exceptions."""
    return Planner(progress, wall_deadline=wall_deadline, on_checked=on_checked).plan_default(Snapshot.from_dict(data))
