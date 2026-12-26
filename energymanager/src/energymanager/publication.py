"""Map only independently replayed worker results. Authority starts at archive activation."""

from __future__ import annotations
from bisect import bisect_right
from datetime import datetime
from time import monotonic
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo
from .domain import Observation, Snapshot, encode, instant, json_data
from .v6.handover import residual, acknowledged, remaining_waveform
from .ev_progress import meter_lag_kwh
from .v6.archive import pack, unpack
from .v6.capture import capture
from .v6.decisions import offer
from .session_attribution import attribute_ev_sessions
from .ess_delivery import windows
from .execution import execution_identity
from .ev_timing import execution_protocol
from .domain import Interval
from dataclasses import replace
from .v6.chronology import Sources
from .v6.linear import Miss
from .v6.planning import Outcome, inspect_reply
from .v6.replay import Candidate, replay
from .v6.request import Request, quarter


def advisory(item: dict[str, Any] | None, s: Snapshot) -> dict[str, Any]:
    if not item or item.get("status") != "hypothetical":
        return {"status": "unresolved", "executable": False}
    return dict(
        status="checked",
        executable=False,
        forecast_at=s.forecast_at,
        instructions=[
            dict(
                manual_id=item["reference"],
                would_start=a,
                instruction_end=b,
                power_kw=power,
                source="advisory",
                goal_id=item["goal"],
                revision=item["revision"],
            )
            for a, b, power in item["windows"]
        ],
    )


def mapped(s: Snapshot, r: Request, c: Candidate, e: dict[str, Any]) -> dict[str, Any]:
    trace = replay(r, r, c)
    audit = e["audit"]
    src = Sources(r)
    commands = [x.at for x in c.commands]
    o = r.observation
    rows: list[dict[str, Any]] = []
    f: dict[str, list[Any]] = {
        "ev_energy": [o.ev_kwh if o.ev_state_known else None],
        "ess_energy": [o.ess_kwh],
    }
    sessions: list[dict[str, Any]] = []
    drives: dict[datetime, float] = {}
    for checkpoint in trace.checkpoints:
        drives[checkpoint.at] = drives.get(checkpoint.at, 0.0) + checkpoint.withdrawal
    external = {g.identity for g in trace.checkpoints if g.requires_external}
    for x in trace.segments:
        d = c.dispatch[x.dispatch_index]
        cmd = c.commands[bisect_right(commands, x.start) - 1]
        house = src.at("house", x.start)
        rows.append(
            dict(
                start=x.start,
                end=x.end,
                house_kw=house + x.appliance_kw,
                background_kw=house,
                dishwasher_kw=x.appliance_kw,
                pv_ac_kw=src.at("pv_ac", x.start),
                pv_dc_kw=src.at("pv_dc", x.start),
                available=x.available,
                withdrawal_kwh=drives.get(x.start, 0.0),
                ev_state_known=x.ev_end_before_drive is not None,
            )
        )
        power = dict(
            ev_kw=x.ev_kw,
            ess_kw=d.ac_out - d.ac_in,
            import_kw=d.import_kw,
            export_kw=d.export_kw,
            ac_in=d.ac_in,
            ac_out=d.ac_out,
            dc_invert=d.dc_invert,
            dc_store=d.dc_store,
            charge=d.charge,
            discharge=d.discharge,
            grid_store=x.meter_effects_kw[1],
            ev_import_kw=x.meter_effects_kw[0],
            one=int(cmd.phases == 1 and cmd.amps > 0),
            three=int(cmd.phases == 3 and cmd.amps > 0),
            amps_one=cmd.amps if cmd.phases == 1 else 0,
            amps_three=cmd.amps if cmd.phases == 3 else 0,
            ev_energy=x.ev_end_before_drive,
            ess_energy=x.ess_end,
        )
        for k, value in power.items():
            f.setdefault(k, []).append(value)
        if cmd.amps:
            if not sessions or sessions[-1]["end"] != x.start:
                sessions.append(
                    dict(
                        id=cmd.identity,
                        resource="ev",
                        start=x.start,
                        title="EV charging",
                        energy_kwh=0.0,
                        goal_ids=[],
                        reason="Verified charging window",
                    )
                )
            sessions[-1]["end"] = x.end
            sessions[-1]["energy_kwh"] += (
                r.caps.ev_efficiency * x.ev_kw * (x.end - x.start).total_seconds() / 3600
            )
    if sessions:
        mapped_snapshot = replace(
            s, intervals=tuple(Interval(**{k: row[k] for k in Interval.__dataclass_fields__}) for row in rows)
        )
        attribute_ev_sessions(mapped_snapshot, f, sessions)
    by_id = {g.id: g for g in r.goals}
    goals = [
        dict(
            json_data(by_id[g.identity]),
            target_kwh=g.target,
            external_charging_required=g.identity in external,
            stock_kwh=g.stock,
            status=g.status,
            shortfall_kwh=g.shortfall,
            approval_state="unresolved",
        )
        for g in audit.goals
    ]
    bill = audit.bill
    app = None
    if audit.runs:
        a = audit.runs[0]
        app = dict(
            s.appliance or {}, planned_start=a.start, estimated_finish=a.mean_finish, accounting_end=a.tail
        )
    return json_data(
        dict(
            intervals=rows,
            flows=f,
            windows=windows(rows, f),
            events=trace.events,
            goals=goals,
            appliance=app,
            sessions=sessions,
            execution=json_data(s.execution),
            service=audit.goals,
            initial_quarter_kwh=o.quarter_import_kwh,
            commands=c.commands,
            grants=e["diagnostic_inputs"]["grants"],
            summary=dict(
                intervals=len(rows),
                import_cost_eur=bill.purchase,
                export_income_eur=bill.income,
                capacity_cost_eur=bill.capacity,
                predicted_bill_eur=bill.cash,
                inventory_change_eur=-(bill.ev_value + bill.ess_value),
                comparison_eur=bill.score,
                cash_eur=bill.cash,
                score_eur=bill.score,
                peak_kw=max(val for _, val in audit.imports) * 4,
                import_kwh=sum(val for _, val in audit.imports) - o.quarter_import_kwh,
                **json_data(bill),
            ),
            manual_advisory=advisory(e.get("advisory"), s),
        )
    )


def publish(s: Snapshot, r: Request, out: Outcome) -> dict[str, Any]:
    e = out.evidence
    result = dict(
        id=uuid4().hex,
        format=6,
        planning_model="v6",
        snapshot_id=s.id,
        revision=s.revision,
        input_digest=s.digest,
        request_id=r.identity,
        request_digest=r.digest,
        started=r.started,
        forecast_at=s.forecast_at.isoformat(),
        status=out.status,
        valid=out.candidate is not None,
        reasons=[],
        goals=[],
        stages=json_data(e.get("stages", [])),
        evidence=pack({k: v for k, v in e.items() if k not in ("diagnostic_inputs", "rival")}),
    )
    if out.candidate:
        result.update(mapped(s, r, out.candidate, e))
        result["execution_id"] = execution_identity(result)
    else:
        result["reason"] = out.status
    cert = e.get("certificate")
    if (
        cert
        and e.get("peak_status") in ("review", "refused")
        and out.status not in ("cutoff", "expired", "return_allowance_missed")
    ):
        result["proposal"] = dict(offer(r, cert), state=e["peak_status"])
    if out.status == "conflict":
        result["options"] = e["verified_options"]
        result["pending"] = json_data(e["pending"])
    result["seconds"] = monotonic() - r.started
    return result


def check_execution_context(original: Snapshot, effective: Snapshot, result: dict[str, Any]) -> None:
    if (
        original != effective
        or result.get("format") != 6
        or result["planning_model"] != "v6"
        or not result["valid"]
        or original.id != result["snapshot_id"]
        or original.digest != result["input_digest"]
        or original.revision != result["revision"]
    ):
        raise ValueError("Mismatched V6 input")
    r = capture(original, result["request_id"], result["started"])
    e = unpack(result["evidence"])
    if (
        not isinstance(result.get("flows"), dict)
        or result.get("execution_id") != execution_identity(result)
        or r.digest != result["request_digest"]
        or r.digest != e["key"]
        or e["deadline"] != r.deadline
        or e["status"] != result["status"]
        or e["status"] not in ("verified", "independent", "partial", "automatic", "consented")
    ):
        raise ValueError("Mismatched worker reply")
    try:
        c = inspect_reply(r, {}, e)
        if not c:
            raise ValueError("No current candidate")
        expected = mapped(original, r, c, e)
        if e.get("peak_status") in ("review", "refused"):
            expected["proposal"] = dict(offer(r, e["certificate"]), state=e["peak_status"])
        elif result.get("proposal"):
            raise ValueError("Unexpected peak offer")
        if encode(expected) != encode({k: result[k] for k in expected}):
            raise ValueError("Inconsistent executable timeline")
    except Miss as err:
        raise ValueError(str(err)) from err


def admit(
    s: Snapshot,
    result: dict[str, Any],
    o: Observation,
    at: datetime,
    *,
    previous_plan: dict[str, Any] | None = None,
    original_snapshot: Snapshot | None = None,
    checked: bool = False,
    charger: dict[str, Any] | None = None,
    sample_times: tuple[datetime,datetime] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    if not checked:
        check_execution_context(original_snapshot or s, s, result)
    errors = []
    if checked:
        execution_protocol(original_snapshot or s)
        execution_protocol(s)
        if result.get("execution") != json_data(s.execution):
            errors.append("Changed execution context")
    if not (
        s.intervals[0].start <= at < s.intervals[-1].end
        and 0 <= (at - o.at).total_seconds() <= s.policy.measurement_max_age_seconds
        and (at - s.forecast_at).total_seconds() <= s.policy.forecast_max_age_seconds
    ):
        errors.append("Expired forecast, observation or coverage")
    old = s.observation
    frozen = (s.execution or {}).get("charger", {})
    isolated = "excluded_ev" in (s.execution or {}).get("capture", {})
    if isolated:
        if (any(c["amps"] for c in result["commands"])
                or any(any(result["flows"][key]) for key in ("ev_kw", "amps_one", "amps_three"))
                or any("ev" in grant["members"] for grant in result["grants"])):
            errors.append("EV work during charging fault")
        charger = None
    if charger is not None and "connection_epoch" in frozen and (
        charger.get("connection_epoch") != frozen["connection_epoch"]
        or (any(frozen.get(k) != charger.get(k) for k in ("allowed", "allowed_since", "stopped_since"))
            or (frozen.get("pending") or {}) != (charger.get("pending") or {}))
        and not (acknowledged(frozen, charger, at) and remaining_waveform(s, result, o, at, charger))
    ):
        errors.append("Changed charger confirmation")
    phase_ok = isolated or o.ev_phases == old.ev_phases or (
        charger is not None and "phase" in (frozen.get("pending") or {})
        and acknowledged(frozen, charger, at) and remaining_waveform(s, result, o, at, charger))
    if o.connected != old.connected or o.ev_state_known != old.ev_state_known or not phase_ok:
        errors.append("Connection or charger transition changed")
    m = (o.ev_progress or {}).get("manual") or {}
    before = (old.ev_progress or {}).get("manual") or {}
    if m.get("id") != before.get("id") or m.get("status") != before.get("status"):
        errors.append("Changed manual reference")
    if o.quality in ("unknown", "stale", "settling") or not (
        0 <= o.ev_kwh <= s.capabilities.ev_capacity_kwh and 0 <= o.ess_kwh <= s.capabilities.ess_capacity_kwh
    ):
        errors.append("Unusable handover measurement")
    active_ev = any(cmd["amps"] for cmd in result.get("commands", ()))
    current_progress = o.ev_progress or {}
    original_progress = old.ev_progress or {}
    if active_ev and (original_progress or current_progress):
        if (
            not current_progress.get("usable")
            or not current_progress.get("valid_until")
            or at > instant(current_progress["valid_until"])
            or current_progress.get("entity_id") != original_progress.get("entity_id")
            or current_progress.get("segments") != original_progress.get("segments")
            or (current_progress.get("credited_kwh") or 0.0) < (original_progress.get("credited_kwh") or 0.0)
        ):
            errors.append("Changed or expired EV progress evidence")
    if m.get("enabled") and active_ev:
        pending = meter_lag_kwh(o, at, s.capabilities, s.policy)
        if (
            m.get("goal") != before.get("goal")
            or m["quantity_kwh"] != before["quantity_kwh"]
            or m["limit_kwh"] != before["limit_kwh"]
            or m["delivered_kwh"] < before["delivered_kwh"]
            or not (o.ev_progress or {}).get("usable")
            or m["status"] != "active"
            or at >= instant(m["goal"]["deadline"])
            or m["quantity_kwh"] <= m["delivered_kwh"] + pending
            or o.ev_kwh + pending >= m["limit_kwh"]
        ):
            errors.append("Manual delivery no longer supported")
    if o.ev_state_known and not o.ev_phase_known and any(c["amps"] for c in result.get("commands", ())):
        errors.append("Unconfirmed phase")
    proof = None
    if result.get("grants") and (
        at > s.intervals[0].start or o.at != old.at or at > o.at
        or (sample_times is not None and min(sample_times)<at)
        or any(at >= instant(g["expiry"]) for g in result["grants"])
        or current_progress.get("credited_kwh") != original_progress.get("credited_kwh")
        or m.get("delivered_kwh") != before.get("delivered_kwh")
        or (o.ev_kwh, o.ess_kwh, o.monthly_peak_kw, o.quarter_import_kwh)
        != (old.ev_kwh, old.ess_kwh, old.monthly_peak_kw, old.quarter_import_kwh)
    ):
        if not errors:
            if remaining_waveform(s, result, o, at, charger or frozen):
                proof = residual(s, result, o, at, charger or frozen, sample_times)
        if proof is None:
            errors.append("Conditional authority requires current residual certification")
    a = result.get("appliance")
    if a and not a.get("started_at") and instant(a["planned_start"]) < at:
        errors.append("Unsent appliance start elapsed")
    zone = ZoneInfo(s.policy.timezone)
    if quarter(at, zone) != quarter(old.at, zone) and o.at < quarter(at, zone):
        errors.append("Missing current quarter evidence")
    stamp = at.isoformat()
    handover = dict(
        at=stamp,
        passed=not errors,
        observation=json_data(o),
        residual=proof,
        previous_execution=(previous_plan or {}).get("execution_id"),
        previous=(previous_plan or {}).get("id"),
        ev_progress_kwh=(o.ev_progress or {}).get("credited_kwh"),
        quarter_kwh=o.quarter_import_kwh,
        previous_plan_id=(previous_plan or {}).get("id"),
        first_remaining=next(
            (x["start"] for x in result["intervals"] if instant(x["start"]) <= at < instant(x["end"])), None
        ),
        measured_ev_change=o.ev_kwh - old.ev_kwh if o.ev_state_known else None,
        measured_ess_change=o.ess_kwh - old.ess_kwh,
    )
    return dict(
        result,
        execution_admission=handover,
        admission=handover,
        adopted_at=stamp,
        publication_at=stamp,
        execution_id=result.get("execution_id") or execution_identity(result),
    ), errors
