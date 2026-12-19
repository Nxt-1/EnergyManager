"""Durable required-work origin for the current physically connected EV episode."""

from __future__ import annotations

from typing import Any

from datetime import datetime

from .domain import Observation, Snapshot

WORK_TOLERANCE_KWH = 1e-8


def required_envelope(snapshot: Snapshot, initial_kwh: float) -> list[tuple[datetime, float]]:
    """Required charge before each deadline in the current known stock segment."""
    first, last = snapshot.intervals[0].start, snapshot.intervals[-1].end
    known_through = next((index for index in range(len(snapshot.intervals) + 1)
                          if not snapshot.ev_known_at(index)), len(snapshot.intervals) + 1)
    targets: dict[int, float] = {}
    for goal in snapshot.goals:
        if first < goal.deadline <= last:
            index = snapshot.checkpoint_index(goal.deadline)
            if 0 < index < known_through:
                target = goal.target(snapshot.capabilities, snapshot.policy)
                targets[index] = max(targets.get(index, 0.), target)
    cumulative = 0.
    withdrawals = [0.]
    for interval in snapshot.intervals:
        withdrawals.append(withdrawals[-1] + interval.withdrawal_kwh)
    envelope = []
    for index, target in sorted(targets.items()):
        need = target + withdrawals[index] - initial_kwh
        if need > cumulative + WORK_TOLERANCE_KWH:
            envelope.append((snapshot.intervals[index - 1].end, need))
            cumulative = need
    return envelope


def close_required_work(previous: dict[str, Any] | None, at: datetime) -> dict[str, Any] | None:
    if previous is None or "closed_at" in previous:
        return previous
    return {**previous, "closed_at": at.isoformat()}


def measured_credit(observation: Observation) -> tuple[float | None, str | None]:
    progress = observation.ev_progress or {}
    if observation.connected and observation.ev_state_known and progress.get("usable") and not progress.get("uncertain"):
        return progress.get("credited_kwh"), progress.get("entity_id")
    return None, None


def credit_required_work(observation: Observation, previous: dict[str, Any] | None) -> dict[str, Any] | None:
    if previous is None or "closed_at" in previous:
        return previous
    counter, source = measured_credit(observation)
    if counter is None:
        return previous
    last = previous.get("meter_credit_kwh")
    measured = 0.
    if last is not None and previous.get("meter_entity") == source:
        if counter < last:
            return previous
        measured = counter - last
    return {**previous, "earned_kwh": previous["earned_kwh"] + measured,
            "meter_credit_kwh": counter, "meter_entity": source}


def reconcile_work_windows(
    snapshot: Snapshot, reference: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Retain origins of overlapping work and release only added work now."""
    envelope = required_envelope(snapshot, reference["initial_ev_kwh"])
    return reconcile_envelope(snapshot.intervals[0].start, reference, envelope)


def reconcile_envelope(
    start: datetime, reference: dict[str, Any], envelope: list[tuple[datetime, float]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Preserve measured origins independently of the planning grid."""
    at = start.isoformat()
    previous = list(reference.get("origins", reference.get("tranches", [])))
    for deadline, through in envelope:
        already_released = previous[-1]["through_kwh"] if previous else 0.
        if through > already_released + WORK_TOLERANCE_KWH:
            release = at if "tranches" in reference else reference["released_at"]
            previous.append({"from_kwh": already_released, "through_kwh": through, "released_at": release,
                             "reference_deadline": deadline.isoformat()})
    windows: list[dict[str, Any]] = []
    left = 0.
    for deadline, right in envelope:
        # A percentage round trip can leave a positive residual too small to
        # release any work. Keep the next real window anchored at zero.
        if right <= WORK_TOLERANCE_KWH:
            continue
        boundaries = {left, right}
        for item in previous:
            end = item["through_kwh"]
            if left < end < right:
                boundaries.add(end)
        edges = sorted(boundaries)
        for lower, upper in zip(edges, edges[1:]):
            origin = next(row for row in previous
                          if row["from_kwh"] <= lower + WORK_TOLERANCE_KWH
                          and upper <= row["through_kwh"] + WORK_TOLERANCE_KWH)
            item = {**origin, "from_kwh": lower, "through_kwh": upper, "deadline": deadline.isoformat()}
            if (windows and windows[-1]["deadline"] == item["deadline"]
                    and windows[-1]["released_at"] == item["released_at"]
                    and windows[-1]["reference_deadline"] == item["reference_deadline"]):
                windows[-1]["through_kwh"] = upper
            else:
                windows.append(item)
        left = right
    return windows, previous


def capture_required_work(snapshot: Snapshot, previous: dict[str, Any] | None) -> dict[str, Any] | None:
    """Reconcile the anchor with cumulative measured charging, independent of goal IDs."""
    reference = work_origin(snapshot.observation, snapshot.intervals[0].start, previous)
    if not snapshot.observation.connected or not snapshot.observation.ev_state_known or reference is None:
        return reference
    envelope = required_envelope(snapshot, reference["initial_ev_kwh"])
    return update_windows(snapshot.intervals[0].start, reference, envelope)


def work_origin(o: Observation, start: datetime, previous: dict[str, Any] | None) -> dict[str, Any] | None:
    if not o.connected:
        return close_required_work(previous, o.at)
    if not o.ev_state_known:
        return previous
    reference: dict[str, Any]
    if previous is None or "closed_at" in previous:
        # A return without fresh stock evidence was filtered above. The new
        # measured stock enters as stock, without claiming old delivery again.
        counter, source = measured_credit(o)
        reference = {
            "released_at": start.isoformat(),
            "initial_ev_kwh": o.ev_kwh,
            "earned_kwh": 0.,
            "meter_credit_kwh": counter,
            "meter_entity": source,
            "scope_revision": 1,
        }
        if previous is not None:
            reference["prior_segment"] = {key: value for key, value in previous.items() if key != "prior_segment"}
    else:
        reference = dict(credit_required_work(o, previous) or previous)
    return reference


def update_windows(
    start: datetime, reference: dict[str, Any], envelope: list[tuple[datetime, float]],
) -> dict[str, Any]:
    windows, origins = reconcile_envelope(start, reference, envelope)
    reference["origins"] = origins
    if reference.get("tranches") != windows:
        reference["scope_revision"] = reference.get("scope_revision", 0) + int("tranches" in reference)
        reference["tranches"] = windows
    return reference
