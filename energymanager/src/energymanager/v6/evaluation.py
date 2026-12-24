"""LP2 projection, attained contacts and independent executable eligibility."""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from math import isclose
from time import monotonic
from typing import Any
from zoneinfo import ZoneInfo

from .assessment import Assessment, assess
from .chronology import Order
from .joint import FLOWS, PAIRS, Joint, baseline
from .linear import OBJECTIVE_TOLERANCE, Miss, Solution
from .preferences import ALLOCATION, PRESSURE, pressure
from .replay import Candidate, Command, Dispatch, _check_power, _waveform


@dataclass(frozen=True, slots=True)
class Verified:
    candidate: Candidate
    audit: Assessment
    outer_bound: float
    original_exact: float
    attained_bound: float | None
    objective_delta: float
    max_quarter_delta: float
    max_energy_delta: float
    rejected: tuple[dict[str, Any], ...]
    projection_changes: tuple[tuple[int, float, float], ...]
    residuals: tuple[float, float]
    replay_seconds: float


def decode(model: Joint, sol: Solution) -> tuple[Command, ...]:
    assert model.order
    return tuple(
        replace(cmd, at=cmd.at + timedelta(seconds=sol.values[model.shifts[cmd.at]]))
        if cmd.at in model.shifts
        else cmd
        for cmd in model.order.commands
    )


def project(
    model: Joint, sol: Solution, cmds: tuple[Command, ...], log: list[dict[str, Any]]
) -> list[Dispatch]:
    """Never redivide by rounded elapsed time. Reject collapsed energy even at sub-ulp scale."""
    assert model.order
    req, m, x = model.req, model.matrix, sol.values
    commands = model.order.commands
    forbidden = {i for i, _, upper in sol.restricted if upper == 0}
    actual = {c.identity: c.at for c in cmds}
    moved = {t: actual[model.windows[at].identity] + (t - at) for t, at in model.owners.items()}
    wave = _waveform(req, cmds, [])
    wave_times = [s[0] for s in wave]
    rows = []

    def edge(t: datetime) -> dict[str, Any]:
        idx = model.shifts.get(t)
        return dict(
            anchor=t,
            decoded=moved.get(t, t),
            delta_seconds=x[idx] if idx is not None else 0.0,
            request=model.windows[model.owners[t]] if t in model.owners else None,
            contacts=tuple(c.identity for c in commands if c.at == model.owners.get(t, t)),
            events=tuple(e for e in req.events if e.at == t),
        )

    for i, part in enumerate(model.pieces):
        s = part.span.interval
        left, right = moved.get(s.start, s.start), moved.get(s.end, s.end)
        h = part.hours(x)
        energies = tuple(x[j] for j in part.columns)
        reason = ""
        if any(
            not m.lo[k] <= x[k] <= m.hi[k]
            for k in (model.shifts[t] for t in (s.start, s.end) if t in model.shifts)
        ):
            if any(
                not model.windows[t].earliest <= moved[t] <= model.windows[t].latest
                for t in (s.start, s.end)
                if t in model.windows
            ):
                raise Miss("Illegal decoded request")
            reason = "native request outside bounds"
        elif right <= left or h <= 0:
            if right == left and h == 0 and not any(energies):
                continue
            reason = "absent period with duration or energy"
        else:
            rates = [min(limit, max(0.0, e / h)) for e, limit in zip(energies, part.limits)]
            for a, b in PAIRS:
                for j in (a, b):
                    if part.columns[j] in forbidden:
                        rates[j] = 0.0
            power = tuple(rates)
            if any(abs(v - e / h) > 1e-9 for v, e in zip(power, energies)):
                raise Miss("Native power limit")
            if part.span.ev is None or abs(power[0] - part.span.ev) > 1e-9:
                raise Miss("Native charger power")
            native = Dispatch(left, right, *power)
            _check_power(native, req.caps)
            if (
                abs(native.dc_store + native.dc_invert + native.unused_dc - s.pv_dc_kw) > 1e-9
                or abs(
                    native.import_kw
                    + s.pv_ac_kw
                    - native.unused_ac
                    + native.ac_out
                    - (s.house_kw + part.span.appliance + native.ev_kw + native.ac_in + native.export_kw)
                )
                > 1e-9
            ):
                raise Miss("Native power conservation")
            k = bisect_right(wave_times, left) - 1
            while k < len(wave) and wave[k][0] < right:
                if abs(wave[k][2] - part.span.ev) > 1e-9:
                    reason = "attained waveform"
                    break
                k += 1
            rows.append(replace(native, ev_kw=wave[bisect_right(wave_times, left) - 1][2]))
        if reason:
            log.append(
                dict(
                    index=i,
                    reason=reason,
                    start=edge(s.start),
                    end=edge(s.end),
                    requests=tuple(model.windows.values()),
                    duration_hours=h,
                    duration_column=part.duration,
                    energy_kwh=dict(zip(FLOWS, energies)),
                    ev_kw=part.span.ev,
                    row_residual=sol.row_error,
                    column_residual=sol.column_error,
                    affine_seconds=(s.end - s.start).total_seconds()
                    + edge(s.end)["delta_seconds"]
                    - edge(s.start)["delta_seconds"],
                )
            )
    return rows


def attained(model: Joint, cmds: tuple[Command, ...], log: list[dict[str, Any]]) -> Joint:
    """Fix only involved contacts. Preserve original domains of independent requests."""
    assert model.order
    affected = {cmd for item in log for side in ("start", "end") for cmd in item[side]["contacts"]}
    # A translated ramp may hit a fixed anchor at a later step.
    fixed = {
        part.span.interval.start for part in model.pieces if part.span.interval.start not in model.shifts
    }
    fixed.add(model.req.end)
    times = {cmd.identity: cmd.at for cmd in cmds}
    for edge, owner in model.owners.items():
        key = model.windows[owner].identity
        if times[key] + (edge - owner) in fixed:
            affected.add(key)
    # A bound alone is not a contact.
    remaining = tuple(w for w in model.windows.values() if w.identity not in affected)
    return Joint(
        model.req,
        order=Order(cmds, model.order.starts, remaining),
        scope=model.scope,
        limits=model.limits,
        existing_caps=model.existing_caps,
        objective=model.objective,
        balanced=model.balanced,
    )


def inherited(
    model: Joint, corrected: Joint, seed: Solution, cmds: tuple[Command, ...]
) -> dict[int, tuple[float, float]]:
    """Transfer only discrete directions by attained overlap. No dispatch quantities are fixed."""
    times = {cmd.identity: cmd.at for cmd in cmds}
    starts = [
        times[model.windows[model.owners[t]].identity] + (t - model.owners[t]) if t in model.owners else t
        for t in (part.span.interval.start for part in model.pieces)
    ]
    result = {}
    for part in corrected.pieces:
        old = model.pieces[bisect_right(starts, part.span.interval.start) - 1]
        for left, right in PAIRS:
            j = right if seed.values[old.columns[left]] >= seed.values[old.columns[right]] else left
            result[part.columns[j]] = (0.0, 0.0)
    return result


def compare(
    model: Joint, sol: Solution, rows: list[Dispatch], audit: Assessment
) -> tuple[float, float, float, tuple[tuple[int, float, float], ...]]:
    native = dict.fromkeys(model.caps, 0.0)
    native[next(iter(native))] = model.req.observation.quarter_import_kwh
    for part in model.pieces:
        native[part.span.quarter] += sol.values[part.columns[1]]
    quarter_error = max(abs(native[q] - amount) for q, amount in audit.imports)
    # Compute the *explained* projection independently, including a possible
    # change of the maximizing billing quarter. Keep the existing replay and
    # objective tolerances on unexplained residuals, not on total clock drift.
    req = model.req
    zone = ZoneInfo(req.policy.timezone)
    shifts = {t: timedelta(seconds=sol.values[j]) for t, j in model.shifts.items()}
    projected = native.copy()
    cash = ev = ess = energy_error = 0.0
    canonical = list(sol.values)
    changes = []
    k = 0
    for part in model.pieces:
        if not part.hours(sol.values):
            continue
        row = rows[k]
        k += 1
        interval = part.span.interval
        left = interval.start + shifts.get(interval.start, timedelta())
        right = interval.end + shifts.get(interval.end, timedelta())
        if (row.start, row.end) != (left, right):
            raise Miss("Projection chronology")
        h = (right - left).total_seconds() / 3600
        dt = h - part.hours(sol.values)
        expected = [sol.values[j] / part.hours(sol.values) * dt for j in part.columns]
        projected[part.span.quarter] += expected[1]
        cash += expected[1] * part.span.purchase - expected[2] * part.span.sale
        ev += expected[0] * req.caps.ev_efficiency
        ess += expected[7] - expected[8]
        for key, j, drift in zip(FLOWS, part.columns, expected, strict=True):
            if not isclose(getattr(row, key) * h - sol.values[j], drift, rel_tol=0, abs_tol=1e-9):
                raise Miss("Projection energy")
            energy_error = max(energy_error, abs(getattr(row, key) * h - sol.values[j]))
            native_hours = part.hours(sol.values)
            power = getattr(row, key)
            if power != sol.values[j] / native_hours:
                canonical[j] = power * native_hours
                changes.append((j, sol.values[j], canonical[j]))
    if tuple(projected) != tuple(q for q, _ in audit.imports) or any(
        not isclose(projected[q], amount, rel_tol=0, abs_tol=1e-9) for q, amount in audit.imports
    ):
        raise Miss("Projection quarter")

    def peaks(imports: dict[datetime, float]) -> float:
        months: dict[str, float] = {}
        for q, amount in imports.items():
            month = q.astimezone(zone).strftime("%Y-%m")
            if month not in months:
                months[month] = baseline(req, month)
            months[month] = max(months[month], 4 * amount)
        return sum(months.values())

    cash += (peaks(projected) - peaks(native)) * req.policy.capacity_eur_kw_month
    explained = (
        cash
        - (ev * req.policy.ev_value_eur_kwh if audit.ev is not None else 0.0)
        - ess * req.policy.ess_value_eur_kwh
    )
    value = audit.bill.score
    if model.balanced:
        spent = req.observation.quarter_import_kwh
        value += PRESSURE * pressure(dict(audit.imports), model.caps, spent) - ALLOCATION * audit.charged
        explained += (
            PRESSURE * (pressure(projected, model.caps, spent) - pressure(native, model.caps, spent))
            - ALLOCATION * ev
        )
    if model.objective != "financial":

        def objective(imports: dict[datetime, float]) -> float:
            excess = [max(0.0, amount - model.existing[q]) for q, amount in imports.items()]
            return 4 * max(excess) if model.objective == "peak" else sum(excess)

        value = objective(dict(audit.imports))
        explained = objective(projected) - objective(native)
    if not isclose(value - sol.objective, explained, rel_tol=0, abs_tol=OBJECTIVE_TOLERANCE):
        raise Miss("Projection objective")
    if changes:
        model.session.audit(canonical, sol)
    return value - sol.objective, quarter_error, energy_error, tuple(changes)


def evaluate(
    model: Joint, deadline: float, *, evidence: list[dict[str, Any]] | None = None, reverse: bool = False
) -> Verified:
    if not model.order:
        raise Miss("Guidance cannot be retained")
    if model.objective == "excess":
        proof = model.session.solve(deadline)
        model.excess_lower = model.session.lower_bound(proof)
        model.excess_dual = model.session.dual()
    if model.objective != "financial" and model.restoration:
        # Recovery may never create authority. Establish the peak or
        # excess ceiling first, then seek priority within that ceiling.
        from .linear import Session

        pure = proof if model.objective == "excess" else model.session.solve(deadline)
        m = model.matrix
        m.row({i: -x for i, x in enumerate(m.cost) if x}, -pure.objective)
        model.session = Session(m)
    if model.restoration:
        model.priority = model.restoration.establish(model.session, model.pieces, deadline)
    outer = model.allocate(deadline, model.priority)
    locks = model.directions(outer, reverse)
    try:
        exact = model.allocate(deadline, model.priority | locks)
    except Miss as error:
        # Only a genuinely different direction assignment can justify a sibling.
        # This is before projection and cannot renew a correction.
        alternative = model.directions(outer, not reverse)
        if alternative == locks or "Infeasible" not in str(error):
            raise
        exact = model.allocate(deadline, model.priority | alternative)
    return verify_solution(model, deadline, outer.objective, exact, [] if evidence is None else evidence)


def verify_solution(
    model: Joint, deadline: float, bound: float, exact: Solution, evidence: list[dict[str, Any]]
) -> Verified:
    original = exact.objective
    start = len(evidence)
    cmds = decode(model, exact)
    rows = project(model, exact, cmds, evidence)
    correction = None
    if len(evidence) > start:
        if model.objective == "excess":
            raise Miss("Changed conditional proof domain")
        if model.restoration:
            raise Miss("New recovery proof required")
        revised = attained(model, cmds, evidence[start:])
        locks = inherited(model, revised, exact, cmds)
        model = revised
        exact = model.allocate(deadline, model.priority | locks)
        correction = exact.objective
        n = len(evidence)
        cmds = decode(model, exact)
        rows = project(model, exact, cmds, evidence)
        if len(evidence) > n:
            raise Miss("Attained order still unresolved")
    assert model.order
    key = model.req.digest
    candidate = Candidate(key, key, cmds, model.order.starts, tuple(rows))
    started = monotonic()
    audit = assess(
        model.req,
        candidate,
        model.scope,
        model.restoration.bounds if model.restoration else None,
        limits=model.limits,
    )
    elapsed = monotonic() - started
    if model.retained is not None:
        from .assessment import retained_headroom

        actual = retained_headroom(model.req, audit, model.caps)
        if abs(actual - exact.values[model.retained]) > OBJECTIVE_TOLERANCE:
            raise Miss("Unverified forecast headroom")
    diffs = compare(model, exact, rows, audit)
    return Verified(
        candidate,
        audit,
        bound,
        original,
        correction,
        *diffs[:3],
        tuple(evidence[start:]),
        diffs[3],
        (exact.row_error, exact.column_error),
        elapsed,
    )
