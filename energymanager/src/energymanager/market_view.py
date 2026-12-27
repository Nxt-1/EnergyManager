"""Read-only delivery and meter evidence, plus a separate informational import preset."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from typing import Any

from . import elia
from .store import Store

PRESET = {
    "multiplier": 1.02, "margin": 0.49, "vat": 6, "gsc": 1.17, "wkk": 0.39,
    "excise": 4.4732, "contribution": 0, "network": 5.35,
    "fixed": 15, "management": 18.92, "capacity": 52.37,
}
TARIFF_KEY = "market.import_estimates"
METER_KEYS = ("grid_import_kwh", "grid_export_kwh", "ev_total_kwh", "heat_pump_indoor_kw", "heat_pump_outdoor_kw")


def tariff(history: list[dict[str, Any]]) -> dict[str, Any]:
    return {"revision": len(history), "preset": PRESET, "values": history[-1]["values"] if history else PRESET,
            "saved_at": history[-1]["saved_at"] if history else None}


def save_tariff(store: Store, body: dict[str, Any], now: datetime) -> dict[str, Any]:
    values = body.get("values")
    if not isinstance(values, dict) or values.keys() != PRESET.keys() or not all(
        type(value) in (float, int) and abs(value) <= 1e9 for value in values.values()
    ):
        raise ValueError("Provide a number for each tariff field.")
    if not 0 <= values["vat"] <= 100:
        raise ValueError("Enter VAT as a percentage between 0 and 100.")
    # Compare and swap the complete dated record so concurrent editors cannot overwrite one another.
    conflict = "The tariff has changed. Reopen settings to review the saved values."
    with store.decision_writer(5) as db, db:
        row = db.execute("SELECT value FROM state WHERE key=%s", (TARIFF_KEY,)).fetchone()
        history = json.loads(row[0]) if row else []
        if type(body.get("revision")) is not int or body["revision"] != len(history):
            raise ValueError(conflict)
        history.append({"saved_at": now.isoformat(), "values": values})
        written = db.execute(
            "INSERT INTO state(key,value) VALUES (%s,%s) ON CONFLICT(key) DO UPDATE SET value=excluded.value "
            "WHERE state.value=%s",
            (TARIFF_KEY, json.dumps(history), row[0] if row else None),
        )
        if written.rowcount != 1:
            raise ValueError(conflict)
    return tariff(history)


def market_view(store: Store, now: datetime, selected: str | None) -> dict[str, Any]:
    today = now.astimezone(elia.BRUSSELS).date()
    day = date.fromisoformat(selected) if selected else today
    if not elia.HISTORY["price"] <= day <= today:
        raise ValueError("Select a day within the market history.")
    collector = getattr(store, "market", None)
    tomorrow = collector.status.get("current_tomorrow", {}) if collector else {}
    result: dict[str, Any] = dict(today=str(today), day=str(day), now=now.isoformat(),
                                  earliest=str(elia.HISTORY["price"]), enabled=bool(collector), days=[])
    if tomorrow.get("day") == str(today + elia.DAY) or tomorrow.get("failed_day") == str(today + elia.DAY):
        result["publication"] = tomorrow.get("state")
    with store.history(5) as db:
        row = db.execute("SELECT value FROM state WHERE key=%s", (TARIFF_KEY,)).fetchone()
        result["tariff"] = tariff(json.loads(row[0]) if row else [])
        if not collector:
            return result
        for delivery in (day, day + elia.DAY):
            start, end = elia.bounds(delivery)
            step = elia.HOUR if delivery < elia.PRICE_CHANGE else elia.QUARTER
            minutes = step // timedelta(minutes=1)
            # Restrict the revision index to one price dataset and local day. Ignore unacknowledged writes.
            rows = db.execute(
                "SELECT DISTINCT ON (r.starts) r.starts,r.payload FROM market_revisions r "
                "JOIN market_batches b ON b.id=r.batch WHERE r.dataset=%s AND r.area='Belgium' "
                "AND r.starts>=%s AND r.starts<%s AND r.minutes=%s AND b.available_at<=%s AND b.retrieved_at<=%s "
                "ORDER BY r.starts,r.batch DESC",
                (elia.dataset("price", delivery, False), start, end, minutes, now, now),
            ).fetchall()
            prices = {at: payload["price"] for at, payload in rows}
            result["days"].append(dict(date=str(delivery), start=start.isoformat(), minutes=minutes,
                                       eur_mwh=[prices.get(start + i * step) for i in range((end - start) // step)]))
    return result


def meter_evidence(store: Store, mappings: dict[str, str]) -> dict[str, Any]:
    targets = {key: mappings[key] for key in METER_KEYS if mappings.get(key) and
               mappings[key] != f"sensor.replace_{key}"}
    if not targets:
        return {"meters": []}
    # Each event can cover a different subset. Match the current entity as well as the meter role.
    with store.history(5) as db:
        rows = db.execute("""
            SELECT target.key, target.value, latest.recorded_at, latest.reading
              FROM jsonb_each_text(%s::jsonb) target
              LEFT JOIN LATERAL (
                  SELECT recorded_at, readings -> target.key AS reading
                    FROM energy_analysis.meters_v1
                   WHERE readings -> target.key ->> 'entity_id' = target.value
                   ORDER BY event_id DESC LIMIT 1
              ) latest ON true
        """, (json.dumps(targets),)).fetchall()
    meters = {key: dict(key=key, entity=entity, recorded_at=at.isoformat() if at else None, reading=reading)
              for key, entity, at, reading in rows}
    return {"meters": [meters[key] for key in targets]}
