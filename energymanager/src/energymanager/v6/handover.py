"""Current evidence checks for a previously replayed executable schedule."""

from dataclasses import dataclass, field, replace
from datetime import timedelta
from datetime import datetime
from math import isfinite
from typing import Any
from zoneinfo import ZoneInfo

from ..domain import Capabilities, Interval, Observation, Snapshot, instant, json_data
from ..ev_timing import ExecutionTimeline, routine_off_remaining
from ..execution import transition_trace, freeze_execution
from .archive import unpack
from .authority import ceilings
from .capture import capture
from .linear import OBJECTIVE_TOLERANCE
from .request import QUARTER, Request, quarter, envelope
from .service import reference


def acknowledged(before: dict[str, Any], now: dict[str, Any], at: datetime) -> bool:
    """Only retire matching submitted writes, never infer an acknowledgement from elapsed time."""
    pending = before.get("pending", {})
    left = now.get("pending", {})
    if (not now.get("read_at") or now.get("force") is None or now.get("selector_transitioning")
            or before.get("connection_epoch") != now.get("connection_epoch")):
        return False
    # The controller may issue its committed restart on the very tick
    # confirming the selector. The new force write remains pending in replay.
    restart = left.get("force", {})
    phase = pending.get("phase", {})
    follow = (
        phase
        and "phase" not in left
        and now.get("phase_restart") == now.get("phase")
        and "force" not in pending
        and restart.get("value") == 2
        and restart.get("requested_at") == now.get("start_requested_at")
        and instant(phase["requested_at"]) <= instant(restart["requested_at"]) <= at
    )
    if any(pending.get(key) != row and not (key == "force" and follow) for key, row in left.items()):
        return False
    done = pending.keys() - left.keys()
    if "force" in done and "connection_epoch" in before:
        start = pending["force"]["value"] == 2
        since = now.get("allowed_since" if start else "stopped_since")
        if now.get("allowed") is not start or not since or not instant(pending["force"]["requested_at"]) < instant(since) <= at:
            return False
    if not done or now.get("phase") != before.get("phase"):
        return False
    if "phase" not in done and any(
        before.get(k) != now.get(k)
        for k in ("phase_committed", "phase_restart", "acknowledged_phase", "selector_requested_at")
    ):
        return False
    values = {
        "current": now.get("current_a"),
        "force": now["force"],
        "phase": {1: 1, 3: 2}.get(now.get("acknowledged_phase", 0)),
    }
    return all(
        key in values
        and values[key] == pending[key]["value"]
        and instant(pending[key]["requested_at"]) <= instant(now["read_at"]) <= at
        for key in done
    )


def remaining_waveform(
    s: Snapshot, plan: dict[str, Any], o: Observation, at: datetime, state: dict[str, Any]
) -> bool:
    """Replay the remaining requests on the actual clock against every frozen power edge."""
    if not o.ev_phase_known or state.get("acknowledged_phase", state.get("phase")) != o.ev_phases:
        return False
    end = instant(plan["intervals"][-1]["end"])
    commands = plan["commands"]
    opening = next((c for c in reversed(commands) if instant(c["at"]) <= at), None)
    if not opening or at >= end:
        return False
    future = {instant(c["at"]): c for c in commands if instant(c["at"]) > at}
    targets = [opening, *future.values()]
    hold = routine_off_remaining(at, state)
    if hold:
        earliest = at + timedelta(seconds=hold)
        if end < earliest or any(c["phases"] != o.ev_phases for c in targets if instant(c["at"]) < earliest):
            return False
    edges = [at, *(instant(c["at"]) for c in targets[1:]), end]
    if not s.execution:
        s = freeze_execution(s, None, {"phase": s.observation.ev_phases})
    timeline = ExecutionTimeline(
        s.capabilities,
        replace(o, at=at),
        dict(s.execution or {}, charger=state),
        tuple(Interval(left, right, 0.0, 0.0, 0.0) for left, right in zip(edges, edges[1:])),
    )
    one, three = [[float(c["amps"]) if c["phases"] == phase else 0.0 for c in targets] for phase in (1, 3)]
    trace = transition_trace(timeline, one, three)
    rows = plan["intervals"]
    i = 0
    cursor = at
    for group in trace:
        for start, stop, power in group:
            if cursor != start:
                return False
            while cursor < stop:
                while i < len(rows) and instant(rows[i]["end"]) <= cursor:
                    i += 1
                if i == len(rows) or instant(rows[i]["start"]) > cursor or power != plan["flows"]["ev_kw"][i]:
                    return False
                cursor = min(stop, instant(rows[i]["end"]))
    return cursor == end


def possible_ev(c: Capabilities, o: Observation, at: datetime) -> float:
    """Upper bound only. A cumulative reading never advances on a timer."""
    progress = o.ev_progress or {}
    stamp = progress.get("counter_received_at")
    since = min(o.at, instant(stamp)) if stamp else o.at
    maximum = c.maximum_current_a * max(c.phases) * c.voltage / 1000 * c.ev_efficiency
    elapsed = max(0., (at - since).total_seconds())
    bound = progress.get("delivery_bound_kwh")
    through = progress.get("delivery_bound_at")
    if stamp and through and bound is not None and 0 <= bound and since <= instant(through) <= min(o.at, at):
        # Unobserved time after the last evidence still carries full physical exposure.
        return bound + (at - instant(through)).total_seconds() * maximum / 3600
    return elapsed * maximum / 3600


def intervening(
    s: Snapshot,
    plan: dict[str, Any],
    o: Observation,
    at: datetime,
    state: dict[str, Any],
    sample_times: tuple[datetime, datetime] | None,
) -> dict[str, Any] | None:
    """Bound unobserved use separately from the authorized service forecast."""
    c = s.capabilities
    q = quarter(at, ZoneInfo(s.policy.timezone))
    meter, ess = sample_times or (o.at, o.at)
    if (
        meter < q
        or meter < s.intervals[0].start
        or max(meter, ess) > o.at
        or (at - min(meter, ess)).total_seconds() > s.policy.measurement_max_age_seconds
    ):
        return None
    age = (at - meter).total_seconds()
    if o.at < q or age < 0 or age > s.policy.measurement_max_age_seconds:
        return None
    h = age / 3600
    stock_h = (at - ess).total_seconds() / 3600
    f = plan["flows"]
    expected = imported = before_meter = 0.0
    stamp = (o.ev_progress or {}).get("counter_received_at")
    counter = min(o.at, instant(stamp)) if stamp else o.at
    if (
        (counter < s.intervals[0].start and o.ev_power_kw >= 0.1)
        or counter < q
        or (at - counter).total_seconds() > s.policy.measurement_max_age_seconds
    ):
        return None
    # Cover the physical prefix only where an unchanged, confirmed command
    # accounts for it. Never interpret a pending start or a ramp as delivery.
    for i, row in enumerate(plan["intervals"]):
        left = instant(row["start"])
        if left >= at:
            break
        right = min(instant(row["end"]), at)
        if right <= min(meter, counter):
            continue
        if row["withdrawal_kwh"] or not row["available"]:
            return None
        if row["dishwasher_kw"] and not (plan.get("appliance") or {}).get("started_at"):
            return None
        if right > counter and (f["ev_kw"][i] or o.ev_power_kw >= 0.1):
            if (
                not o.connected
                or not o.ev_state_known
                or not o.ev_phase_known
                or state.get("pending")
                or state.get("selector_transitioning")
                or state.get("phase_committed")
                or state.get("force") != 2
                or "allowed" in state and not state["allowed"]
                or state.get("current_a") != f["amps_one"][i] + f["amps_three"][i]
                or o.ev_phases != f["one"][i] + 3 * f["three"][i]
                or state.get("acknowledged_phase", state.get("phase")) != o.ev_phases
                or o.ev_power_kw < 0.1
                or f["ev_kw"][i] <= 0
            ):
                return None
            if (
                state.get("read_at")
                and not 0
                <= (at - instant(state["read_at"])).total_seconds()
                <= s.policy.measurement_max_age_seconds
            ):
                return None
            expected += f["ev_kw"][i] * c.ev_efficiency * (right - max(left, counter)).total_seconds() / 3600
            before_meter += (
                f["ev_kw"][i]
                * c.ev_efficiency
                * max(0.0, (min(right, meter) - max(left, counter)).total_seconds())
                / 3600
            )
        imported += f["import_kw"][i] * max(0.0, (right - max(left, meter)).total_seconds()) / 3600
    upper = possible_ev(c, o, at)
    if expected > upper + 1e-9 or o.ev_kwh + upper > c.ev_capacity_kwh + 1e-9:
        return None
    return json_data(
        dict(
            at=at,
            observed=o.at,
            counter_at=counter,
            meter_at=meter,
            ess_at=ess,
            ev_max_kwh=upper,
            forecast_ev_kwh=expected,
            forecast_before_meter_kwh=before_meter,
            forecast_import_kwh=imported,
            import_max_kwh=h * c.grid_connection_kw,
            prefix_upper_kwh=o.quarter_import_kwh + h * c.grid_connection_kw,
            stock_min=max(0.0, o.ess_kwh - stock_h * c.battery_discharge_kw),
            stock_max=min(c.ess_capacity_kwh, o.ess_kwh + stock_h * c.battery_charge_kw),
        )
    )


def residual(
    s: Snapshot,
    plan: dict[str, Any],
    o: Observation,
    at: datetime,
    state: dict[str, Any],
    sample_times: tuple[datetime, datetime] | None,
) -> dict[str, Any] | None:
    """Recertify from actual observations, then check the continuation at adoption."""
    old = s.observation
    zone = ZoneInfo(s.policy.timezone)
    q = quarter(at, zone)
    same_quarter = q == quarter(old.at, zone)
    if (
        not old.at <= o.at <= at
        or o.at < s.intervals[0].start
        or (o.at == old.at and o != old)
        or (same_quarter and o.quarter_import_kwh < old.quarter_import_kwh)
        or o.monthly_peak_kw != old.monthly_peak_kw
        or any(instant(g.deadline) <= at for g in s.goals)
        or any(instant(row["start"]) < at and row["withdrawal_kwh"] for row in plan["intervals"])
    ):
        return None
    gap = intervening(s, plan, o, at, state, sample_times)
    if gap is None:
        return None
    # The meter bound is a debit for live protection, never a new cap.
    # Require a full remaining connection budget for the unobserved prefix.
    upper = o.quarter_import_kwh + gap["import_max_kwh"]
    grants = [g for g in plan["grants"] if instant(g["expiry"]) > at and g["revision"] == s.revision]
    if not grants or len({g["proposal"] for g in grants}) != len(grants):
        return None
    # Reconstruct the complete suffix once. Test each supporting scope
    # separately, then check every quarter against the maximum live grant.
    req = capture(s, plan["request_id"], plan["started"])
    meter = instant(gap["meter_at"])
    c = s.capabilities
    progress, original = o.ev_progress or {}, old.ev_progress or {}
    credit = (progress.get("credited_kwh") or 0.0) - (original.get("credited_kwh") or 0.0)
    if not isfinite(credit) or credit < 0 or abs(credit - (o.ev_kwh - old.ev_kwh)) > 1e-9:
        return None
    # For an unchanged opening outside every raised quarter, the original
    # embedding also handles future trip withdrawals and varying dispatch.
    if (
        len(plan["grants"]) == 1
        and same_quarter
        and meter == o.at
        and not gap["forecast_ev_kwh"]
        and not (s.execution or {}).get("ess_reserve_recovery")
        and not (original.get("manual") or {}).get("enabled")
        and all(instant(k) > q for k, _ in grants[0]["caps"])
        and not any(
            instant(row["start"]) < at
            and instant(row["end"]) > o.at
            and (plan["flows"]["charge"][i] or plan["flows"]["discharge"][i])
            for i, row in enumerate(plan["intervals"])
        )
    ):
        contained = restricted_prefix(s, plan, o, meter, q)
        if contained and upper <= min(contained["baseline"], c.grid_connection_kw / 4) + 1e-9:
            return dict(
                contained,
                by_proposal={contained["proposal"]: contained["caps"]},
                checks=[contained],
                intervening=gap,
            )
    if any(g.kind == "trip" for g in s.goals):
        return None
    work = envelope(s.goals, at, req.end, o.ev_kwh, c, s.policy)
    manual = progress.get("manual") or {}
    dose = 0.0
    if manual.get("enabled"):
        before = original.get("manual") or {}
        ref = reference(req)
        keys = (
            "id",
            "goal",
            "quantity_kwh",
            "limit_kwh",
            "reference_kwh",
            "target_kwh",
            "capacity_kwh",
            "efficiency",
            "counter_source",
        )
        if (
            not ref
            or not ref.usable
            or any(manual.get(k) != before.get(k) for k in keys)
            or manual["status"] != "active"
            or abs(manual["delivered_kwh"] - before["delivered_kwh"] - credit) > 1e-9
        ):
            return None
        dose = ref.dose
        amount = min(
            manual["quantity_kwh"] - manual["delivered_kwh"], ref.ceiling - o.ev_kwh, ref.allowance - credit
        )
        if amount <= dose or amount <= gap["ev_max_kwh"]:
            return None
        work = [(due, kwh) for due, kwh in work if due < ref.end] + [(ref.end, amount)]
    elif (original.get("manual") or {}).get("enabled"):
        return None
    need = work[-1][1] if work else 0.0
    recovery = (s.execution or {}).get("ess_reserve_recovery")
    if recovery and (o.ess_kwh >= c.ess_automatic_kwh or o.ess_kwh != old.ess_kwh):
        return None
    f = plan["flows"]
    counter = instant(gap["counter_at"])
    cells: dict[datetime, Balance] = {}
    delivered = before_counter = 0.0
    low, high = gap["stock_min"], gap["stock_max"]
    for i, row in enumerate(plan["intervals"]):
        # A changed recovery prefix needs a fresh priority comparison.
        if recovery and instant(row["start"]) < at and (f["charge"][i] or f["discharge"][i]):
            return None
        left, right = max(meter, instant(row["start"])), instant(row["end"])
        if right <= left:
            continue
        opening = quarter(left, zone)
        if right > opening + QUARTER:
            return None
        cell = cells.setdefault(opening, Balance(left))
        cell.end = right
        hours = (right - left).total_seconds() / 3600
        future = max(0.0, (right - max(left, at)).total_seconds()) / 3600
        rate = f["charge"][i] - f["discharge"][i]
        low += future * rate
        high += future * rate
        if high > c.ess_capacity_kwh + 1e-9 or (future and rate < 0 and low < c.ess_automatic_kwh - 1e-9):
            return None
        power = f["ev_kw"][i]
        delivered += power * hours * c.ev_efficiency
        before_counter += (
            power * c.ev_efficiency * max(0.0, (min(right, counter) - left).total_seconds()) / 3600
        )
        if any(
            left < due <= right
            and delivered
            - power * (right - due).total_seconds() * c.ev_efficiency / 3600
            + gap["forecast_before_meter_kwh"]
            - before_counter
            < amount - (dose if due == work[-1][0] else 0.0) - 1e-9
            for due, amount in work
        ):
            return None
        if manual.get("enabled") and power and right > work[-1][0]:
            return None
        net = row["background_kw"] - row["pv_ac_kw"]
        passive = max(0.0, net - min(c.ac_discharge_kw, c.ac_discharge_efficiency * row["pv_dc_kw"]))
        cell.net += hours * net
        cell.dc += hours * row["pv_dc_kw"]
        cell.passive += hours * passive
        cell.total += hours * f["import_kw"][i]
        cell.segments.append((left, right, f["import_kw"][i], passive))
    forecast = need - gap["forecast_before_meter_kwh"] + before_counter
    if before_counter > credit + 1e-9 or delivered > forecast + 1e-9 or delivered < forecast - dose - 1e-9:
        return None
    if q not in cells:
        return None
    cells[q].measured = o.quarter_import_kwh
    cells[q].total += o.quarter_import_kwh
    cells[q].net += o.quarter_import_kwh
    cells[q].passive += o.quarter_import_kwh
    for opening, cell in cells.items():
        current = opening.astimezone(zone).strftime("%Y-%m") == q.astimezone(zone).strftime("%Y-%m")
        cell.floor = max(s.policy.billing_floor_kw, o.monthly_peak_kw if current else 0.0) / 4
        cell.base = max(cell.floor, cell.passive)
    proofs = []
    for grant in grants:
        proof = certify_scope(
            req, grant, at, work, delivered, dose, gap, cells, plan["status"] == "consented"
        )
        if proof is not None:
            proofs.append(proof)
    if not proofs:
        return None
    limits: dict[datetime, list[tuple[datetime, float]]] = {}
    for proof in proofs:
        for opening, value in proof["caps"]:
            limits.setdefault(instant(opening), []).append((instant(proof["expiry"]), value))
    for opening, cell in cells.items():
        active = limits.get(opening, [])
        cap = min(c.grid_connection_kw / 4, max([cell.base] + [value for _, value in active]))
        if cell.total > cap + 1e-9 or (opening == q and upper > cap + 1e-9):
            return None
        for expiry, _ in active:
            if expiry >= cell.end:
                continue
            remaining = passive_tail = 0.0
            for left, right, kw, background in cell.segments:
                h = max(0.0, (right - max(left, expiry)).total_seconds()) / 3600
                remaining += h * kw
                passive_tail += h * background
            surviving = max([cell.floor] + [v for end, v in active if end > expiry])
            if remaining > max(passive_tail, surviving - cell.total + remaining) + 1e-9:
                return None
    return dict(
        proofs[0],
        by_proposal={r["proposal"]: r["caps"] for r in proofs},
        checks=proofs,
        intervening=gap,
        remaining_kwh=need,
        forecast_remaining_kwh=need - gap["forecast_ev_kwh"],
        recovery_origin=recovery["used_at"] if recovery else None,
    )


@dataclass
class Balance:
    start: datetime
    end: datetime = field(init=False)
    measured: float = 0.0
    net: float = 0.0
    dc: float = 0.0
    passive: float = 0.0
    total: float = 0.0
    floor: float = 0.0
    base: float = 0.0
    segments: list[tuple[datetime, datetime, float, float]] = field(default_factory=list)


def certify_scope(
    req: Request,
    grant: dict[str, Any],
    adoption: datetime,
    work: list[tuple[datetime, float]],
    forecast: float,
    dose: float,
    gap: dict[str, Any],
    cells: dict[datetime, Balance],
    consented: bool,
) -> dict[str, Any] | None:
    """Conservation over the entire prefix through the last supported quarter.

    Even a continuous alternative must fund all checkpoints and minimum
    profile overlap by this edge. For conditional excess, hold the verified
    tape fixed. Its battery delivery can differ from a minimum manual dose.
    Count usable ESS supply and DC once across the entire prefix.
    """
    expiry = instant(grant["expiry"])
    allowed = {instant(k): val for k, val in grant["caps"] if instant(k) in cells and instant(k) < expiry}
    if not allowed:
        return None
    members = set(grant["members"])
    jobs = {"appliance/" + task.identity: task for task in req.appliances}
    if not members or members - ({"ev"} | jobs.keys()):
        return None
    last = max(allowed)
    first = next(iter(cells)) if "ev" in members else min(allowed)
    prefix = [(k, v) for k, v in cells.items() if first <= k <= last]
    start = prefix[0][1].start
    end = prefix[-1][1].end
    c = req.caps
    lower = sum(v.net for _, v in prefix)
    uncertainty = gap["import_max_kwh"]
    if "ev" in members:
        if not work or work[-1][0] > end or work[-1][1] <= gap["ev_max_kwh"] + dose + 1e-9:
            return None
        # A counter newer than the meter may already include some delivery
        # inside this prefix. Remove that entire difference for necessity.
        lower += forecast / c.ev_efficiency
        uncertainty += (gap["ev_max_kwh"] + dose + max(0.0, forecast - work[-1][1])) / c.ev_efficiency
    for name in members - {"ev"}:
        task = jobs[name]
        curve = task.curve()
        starts = task.starts(req.start, req.end, req.hold, req.opportunities)
        if not task.actual_start:
            starts = (*starts, *task.starts(adoption, req.end, req.hold, req.opportunities))
        if not starts or (
            task.actual_start and task.actual_start + timedelta(seconds=task.points[-1][0]) <= adoption
        ):
            return None
        lower += (
            min(curve.mean_kw(t, start, end, task.standby_w) for t in starts)
            * (end - start).total_seconds()
            / 3600
        )
    stock = max(
        0.0, (gap["stock_max"] if first == next(iter(cells)) else c.ess_capacity_kwh) - c.ess_automatic_kwh
    )
    supply = min(
        c.ac_discharge_kw * (end - start).total_seconds() / 3600,
        (stock + sum(v.dc for _, v in prefix)) * c.ac_discharge_efficiency,
    )
    lower -= supply
    comparison = sum(
        max(v.base, req.policy.automatic_peak_kw / 4) if consented else v.base for _, v in prefix
    )
    if lower - uncertainty <= comparison + OBJECTIVE_TOLERANCE:
        return None
    # Other scopes can only share headroom. Attribute no optional excess to
    # this proof. A binding fixed tape must attain the conservation bound.
    caps = []
    attained = 0.0
    for k, v in prefix:
        attained += v.total
        if k not in allowed or v.total <= v.base:
            continue
        limit = allowed[k]
        if v.total > limit + 1e-9 or (not consented and v.total > req.policy.automatic_peak_kw / 4 + 1e-9):
            return None
        caps.append((k, min(v.total, limit)))
    if (
        not caps
        or abs(sum(v.base for _, v in prefix) + sum(val - cells[k].base for k, val in caps) - lower)
        > OBJECTIVE_TOLERANCE
    ):
        return None
    return json_data(
        dict(
            method="prefix_conservation",
            proposal=grant["proposal"],
            quarter=prefix[0][0],
            prefix=prefix[0][1].measured,
            measured_at=gap["meter_at"],
            comparison=comparison,
            lower=lower,
            conservative_lower=lower - uncertainty,
            attained=attained,
            caps=caps,
            expiry=expiry,
        )
    )


def restricted_prefix(
    s: Snapshot, plan: dict[str, Any], o: Observation, at: datetime, q: datetime
) -> dict[str, Any] | None:
    """Prove containment for an elapsed EV-only opening within baseline.

    Any cheaper residual witness could be prefixed by the replayed electrical
    and EV actions with the original (no larger) import, contradicting the
    original excess proof. The same embedding applies to the covering proof.
    No baseline, attained ceiling or service boundary may have relaxed.
    """
    g = plan["grants"][0]
    if (
        g["members"] != ["ev"]
        or s.appliance
        or not o.ev_state_known
        or any(instant(goal.deadline) <= at for goal in s.goals)
        or any(instant(k) <= q for k, _ in g["caps"])
    ):
        return None
    caps = s.capabilities
    old = s.observation
    prefix = old.quarter_import_kwh
    charge = 0.0
    ess = old.ess_kwh
    passive = 0.0
    flows = plan["flows"]
    for i, row in enumerate(plan["intervals"]):
        left, right = instant(row["start"]), instant(row["end"])
        if left >= q + QUARTER:
            break
        if row["withdrawal_kwh"] or not row["available"]:
            return None
        elapsed = max(0.0, (min(at, right) - left).total_seconds()) / 3600
        prefix += elapsed * flows["import_kw"][i]
        charge += elapsed * flows["ev_kw"][i] * caps.ev_efficiency
        ess += elapsed * (flows["charge"][i] - flows["discharge"][i])
        remaining = max(0.0, (right - max(left, at)).total_seconds()) / 3600
        passive += remaining * max(
            0.0,
            row["background_kw"]
            - row["pv_ac_kw"]
            - min(caps.ac_discharge_kw, caps.ac_discharge_efficiency * row["pv_dc_kw"]),
        )
    credit = ((o.ev_progress or {}).get("credited_kwh") or 0.0) - (
        (old.ev_progress or {}).get("credited_kwh") or 0.0
    )
    delta = o.quarter_import_kwh - prefix
    if (
        delta < -1e-9
        or not isfinite(credit)
        or abs(credit - charge) > 1e-9
        or abs(o.ev_kwh - old.ev_kwh - charge) > 1e-9
        or abs(o.ess_kwh - ess) > 1e-9
    ):
        return None
    e = unpack(plan["evidence"])
    cert = e.get("certificate")
    if not cert or cert.identity != g["proposal"] or e["audit"].priority:
        return None
    base = dict(cert.need.existing)
    imports = dict(e["audit"].imports)
    imports[q] += delta
    measured = max(s.policy.billing_floor_kw, o.monthly_peak_kw) / 4
    if (
        base[q] != measured
        or o.quarter_import_kwh + passive > measured
        or imports[q] > measured + 1e-9
        or abs(e["audit"].charged - cert.witness.audit.charged) > 1e-9
    ):
        return None
    req = capture(s, plan["request_id"], plan["started"])
    limits = ceilings(req, cert.need, cert.seed.audit)
    excess = sum(max(0.0, x - base[k]) for k, x in imports.items())
    upper = max(4 * (x - base[k]) for k, x in imports.items())
    if (
        any(x > limits[k] + 1e-9 for k, x in imports.items())
        or abs(excess - cert.lower_kwh) > OBJECTIVE_TOLERANCE
        or upper < cert.need.lower - OBJECTIVE_TOLERANCE
    ):
        return None
    return json_data(
        dict(
            method="prefix_containment",
            proposal=g["proposal"],
            quarter=q,
            measured_at=at,
            prefix=o.quarter_import_kwh,
            delta=delta,
            opening_import=imports[q],
            baseline=measured,
            charged=charge,
            lower_kw=cert.need.lower,
            attained_kw=upper,
            lower_kwh=cert.lower_kwh,
            attained_kwh=excess,
            caps=g["caps"],
            expiry=g["expiry"],
        )
    )
