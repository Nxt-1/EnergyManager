"""Validate a frozen calculation and check whether its instructions can be admitted."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from typing import Any

from .appliance_plan import resolved_power
from .domain import Observation, Snapshot, instant, json_data
from .deadline_audit import validate_certificate
from .ev_timing import execution_protocol, require_current_execution
from .execution import execution_identity
from .validation import validate, rolling_comparison_errors


def check_execution_context(original: Snapshot, effective: Snapshot, result: dict[str, Any]) -> None:
    """Check all calculation and dispatch identities before a result can acquire authority."""
    execution_protocol(original)
    execution_protocol(effective)
    if (original.execution is None) != (effective.execution is None):
        raise ValueError("A calculation cannot replace its original EV execution protocol.")
    if original.execution is not None and effective.execution is not None:
        if original.execution.get("charger") != effective.execution.get("charger"):
            raise ValueError("The effective forecast differs from the original frozen charger evidence.")
    if result.get("execution") != effective.execution:
        raise ValueError("The dispatch EV execution protocol differs from the audited snapshot.")
    if candidate := result.get("effective_snapshot"):
        embedded = Snapshot.from_dict(candidate)
        execution_protocol(embedded)
        if embedded.digest != effective.digest:
            raise ValueError("The recorded effective snapshot differs from the audited snapshot.")
    source = result
    require_version = effective.execution is not None
    while True:
        guard = source.get("deadline_guard") or {}
        if guard.get("status") == "certified":
            for key in ("nominal_context", "context"):
                execution = guard[key].get("execution")
                if require_version or execution is not None:
                    require_current_execution(execution or {})
        handover = source.get("execution_handover")
        if not handover:
            break
        source = handover["plan"]
        require_current_execution(source.get("execution") or {})
        require_version = True


def admit(
    snapshot: Snapshot, result: dict[str, Any], observation: Observation, at: datetime, *,
    previous_plan: dict[str, Any] | None = None, original_snapshot: Snapshot | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Preserve the calculated schedule; current readings gate authority, not its economics."""
    original = original_snapshot or snapshot
    try:
        check_execution_context(original, snapshot, result)
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        errors = [str(exc)]
        return {**result, "admission": {"at": at.isoformat(), "passed": False, "errors": errors}}, errors
    joint = result.get("planning_model") == "v5_joint"
    errors = validate(snapshot, result["flows"], result.get("service"), joint_routes=joint, exact_ev=joint)
    if (joint or original_snapshot is not None) and result.get("input_digest") != original.digest:
        errors.append("Candidate does not match its original input snapshot.")
    if joint:
        if snapshot.execution is None or result.get("input_digest") != snapshot.digest:
            errors.append("V5 candidate does not match its frozen execution snapshot")
        ceilings = snapshot.metered_ev_ceilings_kwh()
        if result.get("ev_meter_ceiling_kwh") != ceilings:
            errors.append("V5 meter authority does not match the input requirements")
        if not errors:
            intervals = json_data(snapshot.intervals)
            if snapshot.appliance:
                for interval, power in zip(intervals, resolved_power(snapshot, result["flows"])):
                    interval.update(background_kw=interval["house_kw"], dishwasher_kw=power,
                                    house_kw=interval["house_kw"] + power)
            if result.get("intervals") != intervals or result.get("execution") != snapshot.execution:
                errors.append("V5 dispatch grid or protocol differs from the audited snapshot")
            if result.get("peak_permissions") != json_data(snapshot.peak_permissions):
                errors.append("V5 peak permissions differ from the audited snapshot")
    guard = result.get("deadline_guard", {})
    if guard.get("status") == "certified":
        errors.extend(validate_certificate(guard))
        scope = guard.get("scope", {})
        matching = next((g for g in snapshot.goals if g.id == scope.get("goal_id")
                         and g.revision == scope.get("revision") and g.deadline.isoformat() == scope.get("deadline")), None)
        if matching is None or matching.target(snapshot.capabilities, snapshot.policy) != scope.get("target_kwh"):
            errors.append("Cautious certificate authority does not match the current goal")
    reference = result.get("reference_flows")
    if reference:
        reference_errors = validate(snapshot, reference, result.get("service"))
        errors.extend("Reference: " + error for error in reference_errors)
        if not errors:
            errors.extend(rolling_comparison_errors(snapshot, reference, result["flows"]))

    if at < snapshot.intervals[0].start:
        errors.append("Publication clock precedes the input snapshot")
    first = next((t for t, interval in enumerate(snapshot.intervals) if interval.end > at), None)
    if first is None:
        errors.append("Candidate horizon has elapsed")
    age = (at - observation.at).total_seconds()
    if not 0 <= age <= snapshot.policy.measurement_max_age_seconds or observation.quality in (
        "unknown", "stale", "settling"
    ):
        errors.append("Current measurements are unavailable or stale")
    if (at - snapshot.forecast_at).total_seconds() > snapshot.policy.forecast_max_age_seconds:
        errors.append("Planning forecast is stale")
    if observation.connected != snapshot.observation.connected:
        errors.append("Connection state changed since calculation")
    if observation.ev_state_known != snapshot.observation.ev_state_known:
        errors.append("EV state availability changed since calculation")
    c = snapshot.capabilities
    if not (
        0 <= observation.ev_kwh <= c.ev_capacity_kwh
        and 0 <= observation.ess_kwh <= c.ess_capacity_kwh
        and 0 <= observation.ess_grid_kwh <= max(0., observation.ess_kwh - c.ess_automatic_kwh) + 1e-8
    ):
        errors.append("Current battery measurements violate physical bounds or provenance")

    admitted = deepcopy(result)
    admitted["publication_at"] = at.isoformat()
    admitted["admission"] = {
        "at": at.isoformat(), "passed": not errors, "errors": list(errors),
        "snapshot_id": snapshot.id, "input_digest": snapshot.digest,
        "observation": json_data(observation), "first_interval": first,
    }
    if not errors:
        admitted["adopted_at"] = at.isoformat()
        admitted["execution_id"] = execution_identity(admitted)
        if snapshot.execution is not None:
            admitted["execution_admission"] = {"acknowledged_phase": observation.ev_phases,
                "measured_ev_kw": observation.ev_power_kw, "at": at.isoformat(),
                "previous_plan_id": previous_plan.get("id") if previous_plan else None}
    # Fast control selects the interval containing the current time. Keep every original
    # rate, stock, withdrawal, reservation and comparison on that same calculation grid.
    return admitted, errors


def execution_source(plan: dict[str, Any], at: datetime) -> dict[str, Any]:
    """Retain only dispatch evidence; do not nest obsolete calculations indefinitely."""
    keys = ("id", "execution_id", "intervals", "flows", "goals", "sessions", "reservations", "reasons",
            "conditional_tasks", "forecast_at", "deadline_guard", "execution", "peak_permissions",
            "running_allowance", "polish_reference_summary", "planning_model", "ev_meter_ceiling_kwh")
    source = {key: deepcopy(plan[key]) for key in keys if key in plan}
    handover = plan.get("execution_handover")
    if handover and at < instant(handover["until"]):
        source["execution_handover"] = {**handover, "plan": execution_source(handover["plan"], at)}
    return source
