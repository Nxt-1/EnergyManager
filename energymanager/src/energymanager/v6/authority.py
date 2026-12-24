"""Required-service proof domains. No admission or operational grant writes."""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from hashlib import sha256
from math import isfinite
from time import monotonic
from typing import Any
from zoneinfo import ZoneInfo

from ..domain import encode
from .assessment import Assessment, allocation_rank, assess
from .chronology import Order, Starts
from .evaluation import Verified, evaluate
from .joint import Joint
from .linear import OBJECTIVE_TOLERANCE, Miss, dual_value
from .proposals import placements
from .recovery import earlier
from .replay import Candidate, _waveform, replay
from .startup import check_starts, contacts
from .request import QUARTER, Event, Request, envelope, quarter
from .service import Delivery, Scope, idle_commands

Ledger = tuple[tuple[datetime, float], ...]


class ExpiryMiss(Miss):
    """The collective lifetime does not cover the assessed dispatch."""


@dataclass(frozen=True, slots=True)
class Bound:
    starts: Starts
    lower_kw: float
    residuals: tuple[float, float]
    dual: bytes


@dataclass(frozen=True, slots=True)
class Need:
    request: str
    evidence: str
    existing: Ledger
    existing_bounds: tuple[Bound, ...]
    automatic_bounds: tuple[Bound, ...]

    @property
    def lower(self) -> float:
        return min(b.lower_kw for b in self.existing_bounds)

    @property
    def review(self) -> bool:
        return (
            bool(self.automatic_bounds)
            and min(b.lower_kw for b in self.automatic_bounds) > OBJECTIVE_TOLERANCE
        )


def evidence_key(req: Request) -> str:
    # Proposal identity survives a fresh calculation ID, never changed facts.
    return replace(req, identity="evidence", started=0.0).digest


def require_domain(req: Request, scope: Scope, grants: tuple[Grant, ...]) -> None:
    if (
        scope != Scope.capture(req)
        or scope.unknown
        or scope.terminal_unknown
        or (scope.manual and not scope.manual.usable)
    ):
        raise Miss("Incomplete service domain")
    # A permission descriptor alone cannot establish its residual proof.
    # Require validated evidence before comparing against existing authority.
    from ..domain import instant

    ids = {p["id"] for p in json.loads(req.context_bytes)["permissions"] if instant(p["expiry"]) > req.start}
    if ids != {g.proposal for g in grants}:
        raise Miss("Existing permission needs revalidation")
    if not req.appliances and not envelope(
        req.goals, req.start, req.end, req.observation.ev_kwh, req.caps, req.policy
    ):
        raise Miss("No required work")


def covering(req: Request, scope: Scope, deadline: float, grants: tuple[Grant, ...] = ()) -> Need:
    """Take the minimum over the full placement union, never a sampled subset.
    The LP integrates every trajectory on native cells with relaxed directions,
    continuous EV input and no recovery, timing or ordinary preference locks.
    """
    require_domain(req, scope, grants)
    deadline = min(deadline, req.deadline)
    base: dict[datetime, float] = {}
    bounds: list[Bound] = []
    higher: list[Bound] = []
    possible_review = True
    for starts in placements(req):
        for automatic in (False, True):
            if automatic and not possible_review:
                continue
            if monotonic() >= deadline:
                raise Miss("Incomplete placement cover")
            m = Joint(
                req,
                starts,
                scope=scope,
                cover=True,
                objective="peak",
                automatic=automatic,
                existing_caps=ledger(req, grants),
            )
            if base and (
                base.keys() != m.existing.keys()
                or any(abs(base[q] - x) > 1e-9 for q, x in m.existing.items())
            ):
                raise Miss("Inconsistent passive envelope")
            base = m.existing
            sol = m.session.solve(deadline)
            lower = m.session.lower_bound(sol)
            if lower <= OBJECTIVE_TOLERANCE:
                if not automatic:
                    raise Miss("No separation at existing caps")
                possible_review = False
                higher.clear()
            else:
                (higher if automatic else bounds).append(
                    Bound(starts, lower, (sol.row_error, sol.column_error), m.session.dual())
                )
    if not bounds or monotonic() >= deadline:
        raise Miss("Incomplete placement cover")
    return Need(req.digest, evidence_key(req), tuple(base.items()), tuple(bounds), tuple(higher))


def required_limit(req: Request, scope: Scope) -> float:
    """Credit only unavoidable delivery that precedes the respective target."""
    if scope.manual:
        return scope.manual.allowance
    wave = _waveform(req, idle_commands(req), [])

    def delivered(end: datetime) -> float:
        return sum(
            (min(right, end) - left).total_seconds() * power * req.caps.ev_efficiency / 3600
            for left, right, power in wave
            if left < end
        )

    needs = envelope(req.goals, req.start, req.end, req.observation.ev_kwh, req.caps, req.policy)
    return delivered(req.end) + max([0.0, *(amount - delivered(t) for t, amount in needs)])


def month_peaks(req: Request, audit: Assessment) -> dict[str, float]:
    zone = ZoneInfo(req.policy.timezone)
    peaks: dict[str, float] = {}
    for q, amount in audit.imports:
        month = q.astimezone(zone).strftime("%Y-%m")
        peaks[month] = max(amount, peaks.get(month, 0.0))
    return peaks


def ceilings(req: Request, need: Need, seed: Assessment) -> dict[datetime, float]:
    zone = ZoneInfo(req.policy.timezone)
    peaks = month_peaks(req, seed)
    imports = dict(seed.imports)
    uplift = max(imports[q] - base for q, base in need.existing)
    if uplift * 4 < need.lower - OBJECTIVE_TOLERANCE:
        raise Miss("Inconsistent peak bounds")
    return {q: min(base + uplift, peaks[q.astimezone(zone).strftime("%Y-%m")]) for q, base in need.existing}


def trial_limits(req: Request, need: Need) -> dict[datetime, float]:
    connection = req.caps.grid_connection_kw / 4
    return {
        q: connection if need.review else min(connection, max(base, req.policy.automatic_peak_kw / 4))
        for q, base in need.existing
    }


@dataclass(frozen=True, slots=True)
class Certificate:
    need: Need
    seed: Verified
    witness: Verified
    caps: Ledger
    dual: bytes
    lower_kwh: float
    excess_kwh: float
    upper_kw: float
    expires: datetime
    support: tuple[str, ...]

    @property
    def identity(self) -> str:
        # Repeated calculation timings and native iteration counts are
        # diagnostic, never part of a decision identity.
        return sha256(
            encode((self.need.evidence, self.support, self.caps, self.expires)).encode()
        ).hexdigest()


def service_end(
    req: Request, scope: Scope, candidate: Candidate, *, ev_only: bool = False
) -> tuple[datetime, tuple[str, ...]]:
    # EV service is cumulative. A group of appliance and EV obligations
    # requires revalidation on a change to any member.
    starts = dict(candidate.starts)
    ends = {
        f"appliance/{a.identity}": starts[a.identity] + timedelta(seconds=a.points[-1][0])
        for a in req.appliances
        if not ev_only
    }
    goals = envelope(req.goals, req.start, req.end, req.observation.ev_kwh, req.caps, req.policy)
    if goals or (scope.manual and scope.manual.allowance > scope.manual.dose):
        required = (
            min(
                required_limit(req, scope),
                sum(
                    row.ev_kw * req.caps.ev_efficiency * (row.end - row.start).total_seconds() / 3600
                    for row in candidate.dispatch
                ),
            )
            if scope.manual
            else required_limit(req, scope)
        )
        # Later optional energy must not extend the life of EV support.
        cumulative = 0.0
        for row in candidate.dispatch:
            rate = row.ev_kw * req.caps.ev_efficiency / 3600
            amount = rate * (row.end - row.start).total_seconds()
            if required > 1e-9 and rate and cumulative + amount >= required - 1e-9:
                ends["ev"] = min(
                    row.end, row.start + timedelta(seconds=max(0.0, required - cumulative) / rate)
                )
                break
            cumulative += amount
        else:
            if required > 1e-9:
                raise Miss("Missing required endpoint")
    if not ends:
        raise Miss("No support")
    return min(ends.values()), tuple(sorted(ends))


def peak_seed(
    req: Request,
    scope: Scope,
    need: Need,
    order: Order,
    deadline: float,
    grants: tuple[Grant, ...] = (),
    *,
    evidence: list[dict[str, Any]] | None = None,
) -> Verified:
    if need.request != req.digest or need.lower <= OBJECTIVE_TOLERANCE or scope != Scope.capture(req):
        raise Miss("Invalid proof scope")
    deadline = min(deadline, req.deadline)
    return evaluate(
        Joint(
            req,
            order=order,
            scope=scope,
            limits=trial_limits(req, need),
            existing_caps=ledger(req, grants),
            objective="peak",
        ),
        deadline,
        evidence=evidence,
    )


def certify(
    req: Request,
    scope: Scope,
    need: Need,
    order: Order,
    deadline: float,
    grants: tuple[Grant, ...] = (),
    *,
    evidence: list[dict[str, Any]] | None = None,
) -> Certificate:
    seed = peak_seed(req, scope, need, order, deadline, grants, evidence=evidence)
    return fixed_excess(req, scope, need, seed, deadline, grants, evidence=evidence)


def fixed_excess(
    req: Request,
    scope: Scope,
    need: Need,
    seed: Verified,
    deadline: float,
    grants: tuple[Grant, ...],
    *,
    evidence: list[dict[str, Any]] | None,
) -> Certificate:
    deadline = min(deadline, req.deadline)
    candidate = seed.candidate
    fixed = Order(candidate.commands, candidate.starts)
    if seed.audit.charged > required_limit(req, scope) + 1e-9:
        raise Miss("Optional delivery in required witness")
    # Rebuild after projection, including any attained contact. No second
    # timing correction and no transfer of the earlier objective bound.
    limits = ceilings(req, need, seed.audit)
    m = Joint(
        req, order=fixed, scope=scope, limits=limits, existing_caps=ledger(req, grants), objective="excess"
    )
    witness = evaluate(m, deadline, evidence=evidence)
    if m.excess_lower is None:
        raise Miss("Missing conditional proof")
    imports = dict(witness.audit.imports)
    caps = tuple((q, max(base, imports[q])) for q, base in need.existing)
    excess = sum(max(0.0, imports[q] - base) for q, base in need.existing)
    seed_imports = dict(seed.audit.imports)
    upper = max(4 * (seed_imports[q] - base) for q, base in need.existing)
    end, support = service_end(req, scope, candidate)
    cert = Certificate(need, seed, witness, caps, m.excess_dual, m.excess_lower, excess, upper, end, support)
    return cert


def validate_need(req: Request, need: Need, grants: tuple[Grant, ...] = ()) -> None:
    if (
        need.request != req.digest
        or need.evidence != evidence_key(req)
        or not need.existing_bounds
        or need.lower <= OBJECTIVE_TOLERANCE
    ):
        raise Miss("Invalid necessity evidence")
    from itertools import zip_longest

    if any(
        not x or x.starts != starts for x, starts in zip_longest(need.existing_bounds, placements(req))
    ) or any(
        not isfinite(b.lower_kw)
        or b.lower_kw <= OBJECTIVE_TOLERANCE
        or len(b.residuals) != 2
        or any(not isfinite(x) or not 0 <= x <= 1e-10 for x in b.residuals)
        for b in (*need.existing_bounds, *need.automatic_bounds)
    ):
        raise Miss("Incomplete necessity proof")
    scope = Scope.capture(req)
    require_domain(req, scope, grants)
    for automatic, bounds in ((False, need.existing_bounds), (True, need.automatic_bounds)):
        for b in bounds:
            model = Joint(
                req,
                b.starts,
                scope=scope,
                cover=True,
                objective="peak",
                automatic=automatic,
                existing_caps=ledger(req, grants),
            )
            value = dual_value(model.matrix, b.dual)
            if value <= OBJECTIVE_TOLERANCE or b.lower_kw > value + OBJECTIVE_TOLERANCE:
                raise Miss("Unsupported necessity bound")
    # Rebuild the passive ledger independently of the optimizer rows.
    actual_base = existing_ledger(req, grants)
    if len(actual_base) != len(need.existing) or any(
        t != q or not isfinite(b) or abs(b - x) > 1e-9
        for (q, b), (t, x) in zip(need.existing, actual_base, strict=True)
    ):
        raise Miss("Stale quarter ledger")
    if need.automatic_bounds and tuple(x.starts for x in need.automatic_bounds) != tuple(
        x.starts for x in need.existing_bounds
    ):
        raise Miss("Incomplete automatic proof")


def check(req: Request, cert: Certificate, grants: tuple[Grant, ...] = ()) -> None:
    need = cert.need
    validate_need(req, need, grants)
    scope = Scope.capture(req)
    seed, witness = cert.seed, cert.witness
    if witness.attained_bound is not None or (seed.candidate.commands, seed.candidate.starts) != (
        witness.candidate.commands,
        witness.candidate.starts,
    ):
        raise Miss("Changed physical proof domain")
    if (cert.expires, cert.support) != service_end(req, scope, witness.candidate):
        raise Miss("Stale support")
    if seed.audit.charged > required_limit(req, scope) + 1e-9 or any(
        not supported(scope, g) for g in seed.audit.goals
    ):
        raise Miss("Invalid required-only witness")
    for result, limits in ((seed, trial_limits(req, need)), (witness, ceilings(req, need, seed.audit))):
        if assess(req, result.candidate, scope, result.audit.priority, limits=limits) != result.audit:
            raise Miss("Failed witness replay")
    imports = dict(witness.audit.imports)
    actual = tuple((q, max(base, imports[q])) for q, base in need.existing)
    if cert.caps != actual:
        raise Miss("Changed certificate ledger")
    excess = sum(max(0.0, imports[q] - base) for q, base in need.existing)
    seed_imports = dict(seed.audit.imports)
    upper = max(4 * (seed_imports[q] - base) for q, base in need.existing)
    if need.review:
        attained = max(
            4 * (seed_imports[q] - max(base, req.policy.automatic_peak_kw / 4)) for q, base in need.existing
        )
        if attained < min(b.lower_kw for b in need.automatic_bounds) - OBJECTIVE_TOLERANCE:
            raise Miss("Inconsistent automatic proof")
    if not isfinite(cert.upper_kw) or abs(upper - cert.upper_kw) > OBJECTIVE_TOLERANCE:
        raise Miss("Invalid physical peak")
    tape = Order(witness.candidate.commands, witness.candidate.starts)
    proof = Joint(
        req,
        order=tape,
        scope=scope,
        limits=ceilings(req, need, seed.audit),
        existing_caps=ledger(req, grants),
        objective="excess",
    )
    lower = dual_value(proof.matrix, cert.dual)
    if any(
        not isfinite(x) or abs(x - excess) > OBJECTIVE_TOLERANCE
        for x in (lower, cert.lower_kwh, witness.outer_bound, witness.original_exact, cert.excess_kwh)
    ):
        raise Miss("Unresolved collective gap")


@dataclass(frozen=True, slots=True)
class Decision:
    proposal: str
    revision: int
    members: tuple[str, ...]
    accepted: bool
    limit_kw: float
    expiry: datetime


@dataclass(frozen=True, slots=True)
class Grant:
    proposal: str
    revision: int
    members: tuple[str, ...]
    expiry: datetime
    caps: Ledger
    # Match the checked residual work exactly. Partial progress or a
    # changed scope needs a new check, never automatic renewal.
    evidence: str


def grant(
    req: Request, cert: Certificate, answer: Decision | None = None, grants: tuple[Grant, ...] = ()
) -> Grant:
    check(req, cert, grants)
    identity = cert.identity
    expiry = cert.expires
    limit = req.policy.automatic_peak_kw
    if cert.need.review:
        if (
            answer is None
            or answer.proposal != identity
            or answer.revision != req.revision
            or answer.members != cert.support
            or answer.accepted is not True
            or type(answer.limit_kw) not in (int, float)
            or type(answer.revision) is not int
            or not isinstance(answer.expiry, datetime)
            or answer.expiry.tzinfo is None
            or not isfinite(answer.limit_kw)
            or not 0 < answer.limit_kw <= req.caps.grid_connection_kw
            or answer.expiry <= req.start
        ):
            raise Miss("Current complete consent required")
        expiry = min(expiry, answer.expiry)
        limit = answer.limit_kw
    existing = dict(cert.need.existing)
    caps = tuple((q, min(cap, max(existing[q], limit / 4))) for q, cap in cert.caps if cap > existing[q])
    return Grant(identity, req.revision, cert.support, expiry, caps, req.digest)


def applicable(now: datetime, revision: int, remaining: dict[str, str], grants: tuple[Grant, ...]) -> Ledger:
    """Only independently checked evidence keys may enter remaining.
    Losing one member voids its inseparable decision, never another grant.
    """
    live: dict[datetime, float] = {}
    for g in grants:
        if (
            now >= g.expiry
            or revision != g.revision
            or not g.members
            or any(remaining.get(k) != g.evidence for k in g.members)
        ):
            continue
        for q, cap in g.caps:
            if q < g.expiry and q + QUARTER > now:
                live[q] = max(live.get(q, 0.0), cap)
    return tuple(sorted(live.items()))


def headroom(
    req: Request, now: datetime, imported: float, measured_kw: float, passive_remaining: float, live: Ledger
) -> float:
    """All-load balance at the actual instant. Monthly meter supplied for
    the current local month only. Never infer it from projected import."""
    if any(not isfinite(x) or x < 0 for x in (imported, measured_kw, passive_remaining)):
        raise Miss("Invalid meter evidence")
    q = quarter(now, ZoneInfo(req.policy.timezone))
    total = max(
        req.policy.billing_floor_kw / 4, measured_kw / 4, imported + passive_remaining, dict(live).get(q, 0.0)
    )
    return max(0.0, min(total, req.caps.grid_connection_kw / 4) - imported)


def authorized(
    req: Request,
    cert: Certificate,
    result: Verified,
    answer: Decision | None = None,
    grants: tuple[Grant, ...] = (),
) -> Assessment:
    """Check actual service and conditional exposure, including within a quarter."""
    checked = grants + (grant(req, cert, answer, grants),)
    return dispatch_audit(req, cert, result.candidate, result.audit, checked)


def independent_domain(req: Request, member: str, tape: Candidate) -> tuple[Request, Order]:
    """Remove only uncommitted competing demand. Preserve physical openings and deadlines."""
    scope = Scope.capture(req)
    if (
        scope.manual
        or any(a.actual_start or a.standby_w for a in req.appliances)
        or any(g.kind == "trip" for g in req.goals)
    ):
        raise Miss("Cannot isolate committed work")
    jobs = tuple(a for a in req.appliances if member == "appliance/" + a.identity)
    vehicle = member == "ev"
    keys = {a.identity for a in jobs}
    child = replace(req, goals=req.goals if vehicle else (), appliances=jobs)
    # Keep every original boundary, including the removed service's opportunities.
    child.validate()
    order = Order(
        tape.commands if vehicle else idle_commands(child),
        tuple(pair for pair in tape.starts if pair[0] in keys),
    )
    return child, order


def separate(req: Request, joint: Certificate, deadline: float) -> tuple[Certificate, ...]:
    """One bounded attempt to establish independent automatic scopes on the attained tape."""
    if joint.need.review or len(joint.support) < 2:
        return ()
    parts = []
    for member in joint.support:
        if monotonic() >= deadline:
            raise Miss("Scope proof cutoff")
        child, order = independent_domain(req, member, joint.witness.candidate)
        scope = Scope.capture(child)
        need = covering(child, scope, deadline)
        if need.review:
            raise Miss("Independent permission would require consent")
        parts.append(certify(child, scope, need, order, deadline))
    return tuple(parts)


def independent_grants(req: Request, joint: Certificate, parts: tuple[Certificate, ...]) -> tuple[Grant, ...]:
    """Reconstruct each proof domain from the parent, never from supplied child inputs."""
    if joint.need.review or len(parts) != len(joint.support) or len(parts) < 2:
        raise Miss("Incomplete independent proof")
    check(req, joint)
    grants = []
    maximum = dict(joint.caps)
    for member, cert in zip(joint.support, parts, strict=True):
        child, order = independent_domain(req, member, joint.witness.candidate)
        tape = cert.witness.candidate
        if (
            cert.support != (member,)
            or cert.need.review
            or (tape.commands, tape.starts) != (order.commands, order.starts)
        ):
            raise Miss("Changed independent scope")
        g = grant(child, cert)
        dispatch_audit(child, cert, tape, cert.witness.audit, (g,))
        if any(value > maximum[q] + 1e-9 for q, value in g.caps):
            raise Miss("Independent envelope exceeds combined witness")
        grants.append(
            replace(g, evidence=req.digest, caps=tuple((q, min(value, maximum[q])) for q, value in g.caps))
        )
    active = tuple(grants)
    dispatch_audit(req, joint, joint.witness.candidate, joint.witness.audit, active)
    return active


def dispatch_audit(
    req: Request, cert: Certificate, c: Candidate, expected: Assessment, checked: tuple[Grant, ...]
) -> Assessment:
    """Compare dispatch only after authenticating the grant and fixing the complete physical tape."""
    scope = Scope.capture(req)
    original = cert.witness.candidate
    if (original.commands, original.starts) != (c.commands, c.starts):
        raise Miss("Changed physical proof domain")
    _, support = service_end(req, scope, c)
    if support != cert.support:
        raise Miss("Changed support")
    limits = dict(existing_ledger(req, checked))
    audit = assess(req, c, scope, expected.priority, limits=limits)
    witness = cert.witness.audit
    if bool(audit.priority) != bool(witness.priority):
        raise Miss("Changed recovery scope")
    rank = earlier(audit.priority, witness.priority, req.start) if audit.priority and witness.priority else 0
    if rank < 0 or (rank == 0 and allocation_rank(req, audit, limits) > allocation_rank(req, witness, limits)):
        raise Miss("Inferior dispatch under certificate")
    if expected != audit or any(not supported(scope, x) for x in audit.goals):
        raise Miss("Invalid supported work")
    enforce(req, c, audit, checked)
    return audit


def suffix(
    req: Request,
    c: Candidate,
    audit: Assessment,
    expiry: datetime,
    base: dict[datetime, float],
    limits: dict[datetime, float],
    surviving: dict[datetime, float],
) -> None:
    q = quarter(expiry, ZoneInfo(req.policy.timezone))
    if q in limits and q < expiry < q + QUARTER and limits[q] > max(base[q], surviving.get(q, 0.0)):
        prefix = req.observation.quarter_import_kwh if q <= req.start else 0.0
        for row in c.dispatch:
            left = max(q, row.start)
            right = min(row.end, expiry)
            if right > left:
                prefix += (right - left).total_seconds() * row.import_kw / 3600
        # The prefix is sunk. No sharing beyond expiry. Rebuild the passive
        # exception over the *remaining* part of the quarter only.
        from .chronology import Sources

        src = Sources(req)
        cuts = sorted(
            {
                expiry,
                min(q + QUARTER, req.end),
                *(
                    p.start
                    for s in req.series
                    for p in s.periods
                    if expiry < p.start < min(q + QUARTER, req.end)
                ),
            }
        )
        passive = sum(
            (b - a).total_seconds()
            / 3600
            * max(
                0.0,
                src.at("house", a)
                - src.at("pv_ac", a)
                - min(req.caps.ac_discharge_kw, src.at("pv_dc", a) * req.caps.ac_discharge_efficiency),
            )
            for a, b in zip(cuts, cuts[1:])
        )
        zone = ZoneInfo(req.policy.timezone)
        measured = (
            req.observation.monthly_peak_kw
            if q.astimezone(zone).strftime("%Y-%m") == req.start.astimezone(zone).strftime("%Y-%m")
            else 0.0
        )
        if (
            dict(audit.imports)[q] - prefix
            > headroom(req, expiry, prefix, measured, passive, tuple(surviving.items())) + 1e-9
        ):
            raise ExpiryMiss("Expired conditional capacity")
        # A grant can lapse during startup even when no nominal energy is
        # delivered until later. Recompute the sunk prefix on that branch.
        events: list[Event] = []
        _waveform(req, c.commands, events)
        if any(s.at < q + QUARTER and s.end > q for s in contacts(req, c.commands, events)):
            try:
                check_starts(req, c, replay(req, req, c), Scope.capture(req),
                             {t: max(v, limits.get(t, 0.)) for t, v in base.items()},
                             expiry=expiry, passive=passive,
                             surviving=max(req.policy.billing_floor_kw / 4, measured / 4, surviving.get(q, 0.)))
            except Miss as error:
                raise ExpiryMiss(str(error)) from error


def existing_ledger(req: Request, grants: tuple[Grant, ...] = ()) -> Ledger:
    live = ledger(req, grants)
    zone = ZoneInfo(req.policy.timezone)
    from .chronology import Sources
    from .joint import baseline

    src = Sources(req)
    q = quarter(req.start, zone)
    points = {
        req.start,
        req.end,
        *(p.start for s in req.series for p in s.periods if req.start < p.start < req.end),
    }
    while q + QUARTER < req.end:
        q += QUARTER
        points.add(q)
    times = sorted(points)
    passive = {quarter(req.start, zone): req.observation.quarter_import_kwh}
    for t, end in zip(times, times[1:]):
        q = quarter(t, zone)
        residual = (
            src.at("house", t)
            - src.at("pv_ac", t)
            - min(req.caps.ac_discharge_kw, src.at("pv_dc", t) * req.caps.ac_discharge_efficiency)
        )
        passive[q] = passive.get(q, 0.0) + max(0.0, residual) * (end - t).total_seconds() / 3600
    return tuple(
        (
            q,
            min(
                req.caps.grid_connection_kw / 4,
                max(value, live.get(q, 0.0), baseline(req, q.astimezone(zone).strftime("%Y-%m")) / 4),
            ),
        )
        for q, value in passive.items()
    )


@dataclass(frozen=True, slots=True)
class Permit:
    """A retained independent proof and its own decision, never a naked cap."""

    source: Request
    certificate: Certificate
    decision: Decision | None = None


def current_grants(req: Request, permits: tuple[Permit, ...]) -> tuple[Grant, ...]:
    """Reuse only when supporting work and physical inputs still match.
    Additional unsent appliance requests have their own joint service test.
    Changed evidence or a dependent extension needs recertification.
    """
    from ..domain import instant

    ctx = json.loads(req.context_bytes)
    entries = {p["id"]: instant(p["expiry"]) for p in ctx["permissions"] if instant(p["expiry"]) > req.start}
    live = []
    # Ambiguous or conflicting versions of the same consent cannot be
    # combined as though they were independent permissions.
    from collections import Counter

    multiplicity = Counter(item.certificate.identity for item in permits)
    for item in permits:
        if multiplicity[item.certificate.identity] != 1:
            continue
        source, c = item.source, item.certificate
        if c.identity not in entries or source.revision != req.revision:
            continue
        if json.loads(source.context_bytes)["permissions"]:
            continue
        # Compare all observations, series, holds, manual evidence, EV work
        # and opportunities. Omit only the new permission descriptors and
        # genuinely additional queued work from the prior proof comparison.
        added = {a.identity for a in req.appliances if a not in source.appliances and not a.actual_start}
        normalized = replace(
            req,
            identity=source.identity,
            started=source.started,
            context_bytes=encode(dict(ctx, permissions=[])),
            events=tuple(
                e
                for e in req.events
                if e.kind != "expiry" and not (e.identity in added and e.kind in ("ready", "finish"))
            ),
            appliances=tuple(a for a in req.appliances if a.identity not in added),
        )
        if normalized.digest != source.digest:
            continue
        try:
            g = grant(source, c, item.decision)
            if g.expiry <= req.start:
                continue
        except (Miss, ValueError):
            continue
        live.append(replace(g, expiry=min(g.expiry, entries[c.identity]), evidence=req.digest))
    return tuple(live)


def ledger(req: Request, grants: tuple[Grant, ...]) -> dict[datetime, float]:
    return dict(
        applicable(req.start, req.revision, {k: req.digest for g in grants for k in g.members}, grants)
    )


def enforce(req: Request, c: Candidate, audit: Assessment, grants: tuple[Grant, ...]) -> None:
    if not grants:
        return
    scope = Scope.capture(req)
    ends = {f"appliance/{a.identity}": a.tail for a in audit.runs}
    if any("ev" in g.members for g in grants):
        if any(not supported(scope, x) for x in audit.goals):
            raise Miss("Incomplete supported service")
        ev_end, _ = service_end(req, scope, c, ev_only=True)
        ends["ev"] = ev_end
    if any(key not in ends for g in grants for key in g.members):
        raise Miss("Missing support")
    clipped = tuple(replace(g, expiry=min(g.expiry, *(ends[k] for k in g.members))) for g in grants)
    base = dict(existing_ledger(req))
    live = ledger(req, clipped)
    if any(value > max(base[q], live.get(q, 0.0)) + 1e-9 for q, value in audit.imports):
        raise ExpiryMiss("Conditional authority exceeded")
    for expiry in {g.expiry for g in clipped}:
        surviving = ledger(req, tuple(g for g in clipped if g.expiry > expiry))
        suffix(req, c, audit, expiry, base, live, surviving)


def supported(scope: Scope, goal: Delivery) -> bool:
    return goal.status in ("met", "dose_guard") or bool(
        scope.manual and goal.at > scope.manual.end and goal.status == "reference_required"
    )
