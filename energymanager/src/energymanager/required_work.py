"""Durable required-work origin for the current physically connected EV episode."""

from __future__ import annotations

from typing import Any

from .domain import Snapshot


def capture_required_work(snapshot: Snapshot, previous: dict[str, Any] | None) -> dict[str, Any] | None:
    """Reconcile the anchor with cumulative measured charging, independent of goal IDs."""
    o = snapshot.observation
    if not o.connected:
        return None
    if not o.ev_state_known:
        return previous
    progress = o.ev_progress or {}
    usable = progress.get("usable") and not progress.get("uncertain")
    counter = progress.get("credited_kwh") if usable else None
    source = progress.get("entity_id") if counter is not None else None
    if previous is None:
        return {
            "released_at": snapshot.intervals[0].start.isoformat(),
            "initial_ev_kwh": o.ev_kwh,
            "earned_kwh": 0.,
            "meter_credit_kwh": counter,
            "meter_entity": source,
        }
    if counter is None:
        return previous
    last_credit = previous.get("meter_credit_kwh")
    measured = (
        max(0., counter - last_credit)
        if last_credit is not None and previous.get("meter_entity") == source else 0.
    )
    return {**previous, "earned_kwh": previous["earned_kwh"] + measured,
            "meter_credit_kwh": counter, "meter_entity": source}
