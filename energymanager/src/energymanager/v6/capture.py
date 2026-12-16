"""Translate one frozen installation snapshot to the worker contract."""

from datetime import timedelta
from typing import Any, TYPE_CHECKING

if TYPE_CHECKING:
    from .chronology import Order
from ..domain import Snapshot, instant, json_data
from ..ess_reserve import EssReserve
from ..execution import freeze_execution
from .delivery import PowerSpan
from .request import Request, Reading, Series, Period, Appliance, UNITS


def measurements(s: Snapshot, epoch: str, live: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    o = s.observation
    fields = {
        "ess_kwh": "ess_soc",
        "monthly_peak_kw": "monthly_peak_kw",
        "quarter_import_kwh": "quarter_import_kwh",
        "ev_power_kw": "ev_kw",
    }
    if o.ev_state_known:
        fields["ev_kwh"] = "ev_soc"
    rows = []
    for field, key in fields.items():
        raw = (live or {}).get(key)
        prog = (o.ev_progress or {}) if field == "ev_kwh" else {}
        source = raw.entity_id if raw else s.provenance
        sampled = received = o.at
        expiry = o.at + timedelta(seconds=s.policy.measurement_max_age_seconds)
        if prog.get("valid_until") and prog.get("usable"):
            source = prog.get("entity_id") or source
            expiry = instant(prog["valid_until"])
        elif raw:
            received = raw.received_at
            sampled = raw.reported_at or received
            if raw.error:
                raise ValueError(f"Invalid source {key}")
            if raw.maximum_read_age is not None:
                expiry = min(expiry, received + timedelta(seconds=raw.maximum_read_age))
        elif live is not None:
            raise ValueError(f"Missing evidence for {key}")
        rows.append(
            json_data(
                Reading(
                    field,
                    source,
                    epoch,
                    "kWh" if field.endswith("kwh") else "kW",
                    getattr(o, field),
                    sampled,
                    received,
                    expiry,
                )
            )
        )
    return rows


def capture(s: Snapshot, identity: str, started: float) -> Request:
    o = s.observation
    if not s.execution:
        s = freeze_execution(s, None, {"phase": o.ev_phases}, carry_ev_acknowledgements=True)
    execution = s.execution or {}
    meta = execution.get("capture", {})
    epoch = meta.get("epoch", "offline")
    rows = meta.get("readings") or measurements(s, epoch)
    readings = tuple(
        Reading(**{**row, **{k: instant(row[k]) for k in ("sampled", "received", "valid_until")}})
        for row in rows
    )
    # The supported DC array feeds the hybrid converter. Its forecast is
    # available production, bounded by the tracker and storage/inverter sink.
    # The independent AC array has no corresponding dispatch capability.
    ctx: dict[str, Any] = dict(
        sources={x.field: x.source for x in readings}, permissions=[], curtail_ac=False, curtail_dc=True
    )
    prog = o.ev_progress or {}
    m = prog.get("manual") or {}
    if m.get("enabled"):
        g = m["goal"]
        ctx.update(
            manual=dict(
                m,
                identity=m["id"],
                goal=g["id"],
                deadline=g["deadline"],
                revision=g["revision"],
                confirmed=m["status"] in ("active", "completed"),
                segment=m["id"],
            ),
            counter=dict(
                segment=m["id"],
                source=prog.get("entity_id"),
                available=bool(prog.get("usable")),
                battery_kwh=m["delivered_kwh"],
            ),
        )
    a = s.appliance or {}
    tasks: tuple[Appliance, ...] = ()
    start, end = s.intervals[0].start, s.intervals[-1].end
    if a.get("id"):
        ctx["appliance_reference"] = (a["id"], a.get("revision"), a.get("ready_at"))
        tasks = (
            Appliance(
                a["id"],
                instant(a.get("ready_at") or start),
                instant(a.get("deadline") or end),
                a["mean_duration_seconds"],
                tuple((x["seconds"], x["power_w"]) for x in a["points"]),
                a["idle_w"],
                instant(a["started_at"]) if a.get("started_at") else None,
                bool(a.get("asap")),
            ),
        )
    idle = 0.0 if tasks else a.get("idle_w", 0.0) / 1000
    series = []
    for kind in ("house", "pv_ac", "pv_dc"):
        series.append(
            Series(
                kind,
                s.provenance,
                UNITS[kind],
                s.forecast_at,
                s.forecast_id,
                tuple(
                    Period(i.start, i.end, getattr(i, kind + "_kw") + (idle if kind == "house" else 0))
                    for i in s.intervals
                ),
            )
        )
    for kind, value in (("purchase", s.policy.import_eur_kwh), ("sale", s.policy.export_eur_kwh)):
        series.append(
            Series(
                kind, "configured tariff", UNITS[kind], start, str(s.revision), (Period(start, end, value),)
            )
        )
    used = (execution.get("ess_reserve_recovery") or {}).get("used_at")
    req = Request.capture(
        identity=identity,
        revision=s.revision,
        start=start,
        started=started,
        policy=s.policy,
        caps=s.capabilities,
        observation=o,
        execution=execution,
        epoch=epoch,
        readings=readings,
        series=tuple(series),
        goals=s.goals,
        appliances=tasks,
        context=ctx,
        reserve=EssReserve(instant(used) if used else None),
        measured_ac=tuple(
            PowerSpan(instant(x["start"]), instant(x["end"]), x["kw"], x["source"])
            for x in meta.get("measured_ac", ())
        ),
        previous_work=execution.get("required_work_reference"),
        hold=s.hold_until,
        original_starts=tuple(i.start for i in s.intervals),
    )
    if (
        tasks
        and meta.get("application")
        and tasks[0].asap
        and not tasks[0].actual_start
        and max(req.hold, tasks[0].ready) <= start
    ):
        # The opening is already elapsed before a queued command can be sent.
        # Keep the original readiness in the snapshot and bind the ASAP request
        # to its first future original opportunity, including goal/charger cuts.
        from dataclasses import replace

        first = req.opportunities[1]
        req = replace(
            req,
            appliances=(replace(tasks[0], ready=first),),
            events=tuple(replace(e, at=first) if e.kind == "ready" else e for e in req.events),
        )
        if not any(e.kind == "ready" for e in req.events):
            from .request import Event

            req = replace(req, events=(*req.events, Event(first, "ready", tasks[0].identity)))
        req.validate()
    return req


def continuation(req: Request) -> "Order | None":
    """Reprice a still-applicable physical proposal. No grant or dispatch is copied."""
    import json
    from .chronology import Order
    from .replay import Command

    meta = json.loads(req.execution_bytes).get("capture", {})
    rows = meta.get("prior_commands", [])
    earlier = [i for i, x in enumerate(rows) if instant(x["at"]) <= req.start]
    if not earlier:
        return None
    job = meta.get("prior_run") or {}
    starts = []
    for a in req.appliances:
        if job.get("id") != a.identity or not job.get("planned_start"):
            return None
        start = a.actual_start or instant(job["planned_start"])
        if start not in a.starts(req.start, req.end, req.hold, req.opportunities):
            return None
        starts.append((a.identity, start))
    commands = [
        Command(x["identity"], max(req.start, instant(x["at"])), x["phases"], x["amps"])
        for x in rows[earlier[-1] :]
        if instant(x["at"]) < req.end
    ]
    if commands[-1].amps and meta.get("prior_end") and req.start < instant(meta["prior_end"]) < req.end:
        commands.append(Command("previous-end", instant(meta["prior_end"]), 0, 0))
    return Order(tuple(commands), tuple(starts))
