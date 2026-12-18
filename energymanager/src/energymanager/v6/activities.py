"""Optional, revision-bound electrical counterfactuals. No control output."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from hashlib import sha256
from itertools import groupby
from math import fsum
from time import monotonic
from typing import Any
from zoneinfo import ZoneInfo

from ..domain import encode
from .assessment import Assessment, assess, normal_ev_threshold
from .authority import Grant, enforce, existing_ledger
from .chronology import Order, Sources, Span, timeline
from .evaluation import Verified, evaluate
from .joint import Joint
from .linear import Miss
from .recovery import earlier
from .replay import Candidate, Dispatch
from .request import Request, quarter
from .service import Scope
from .transport import peak_resident_bytes


@dataclass(frozen=True, slots=True)
class Intervention:
    kind: str
    periods: tuple[tuple[datetime, datetime], ...]
    battery_kwh: float

    @property
    def start(self) -> datetime:
        return self.periods[0][0]

    @property
    def end(self) -> datetime:
        return self.periods[-1][1]


def hours(row: Dispatch) -> float:
    return (row.end - row.start).total_seconds() / 3600


def discover(req: Request, c: Candidate) -> list[Intervention]:
    """Group contiguous episodes before ranking by operational opportunity."""
    caps = req.caps
    src = Sources(req)
    zone = ZoneInfo(req.policy.timezone)
    stock = req.observation.ess_kwh

    def classify(row: Dispatch) -> tuple[str, datetime | None]:
        if row.discharge > 1e-9:
            return ("room", None)
        if row.ac_in > 1e-9:
            return ("store", None)
        if row.import_kw > 1e-9 and row.charge <= 1e-9 and row.ac_out <= 1e-9:
            return ("hold", quarter(row.start, zone))
        return ("", None)

    groups = []
    for (kind, _), rows in groupby(c.dispatch, classify):
        parts = list(rows)
        gain = fsum(x.charge * hours(x) for x in parts)
        output = fsum(x.discharge * hours(x) for x in parts)
        solar = fsum((src.at("pv_ac", x.start) + src.at("pv_dc", x.start)) * hours(x) for x in parts)
        amount = output
        if kind == "store":
            amount = fsum(x.ac_in * hours(x) * caps.ac_charge_efficiency for x in parts)
        elif kind == "hold":
            amount = min(
                stock - caps.ess_automatic_kwh,
                fsum(
                    hours(x)
                    * min(
                        caps.battery_discharge_kw,
                        min(caps.ac_discharge_kw, x.import_kw) / caps.ac_discharge_efficiency,
                    )
                    for x in parts
                ),
            )
        groups.append((kind, parts, amount, output, solar))
        stock += gain - output
    later = forecast = 0.0
    ranked = []
    for kind, parts, amount, output, solar in reversed(groups):
        opportunity = min(amount, forecast if kind == "room" else later)
        if kind and opportunity > 1e-9:
            ranked.append(
                (
                    opportunity,
                    Intervention(
                        kind,
                        tuple((x.start, x.end) for x in parts),
                        opportunity if kind == "hold" else amount,
                    ),
                )
            )
        later += output
        forecast += solar
    # Cover different hypotheses before using extra checks on another episode.
    ranked.sort(key=lambda pair: -pair[0])
    first: dict[str, Intervention] = {}
    rest = []
    for _, item in ranked:
        if item.kind in first:
            rest.append(item)
        else:
            first[item.kind] = item
    return [*first.values(), *rest]


def relevant(eur: float, pv_kwh: float, quarter_kw: float, *, recovery: bool = False) -> bool:
    cents = Decimal(str(eur)).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
    return recovery or cents >= Decimal(".01") or pv_kwh >= 0.1 or quarter_kw >= 0.1


def matched(
    req: Request,
    c: Candidate,
    audit: Assessment,
    scope: Scope,
    grants: tuple[Grant, ...],
    limits: dict[datetime, float],
    item: Intervention,
    other: Verified,
) -> bool:
    peer = other.candidate
    if (peer.original, peer.commands, peer.starts) != (req.digest, c.commands, c.starts):
        return False
    alternative = other.audit
    if audit.goals != alternative.goals:
        return False
    a, b = audit.priority, alternative.priority
    if bool(a) != bool(b) or (a and b and earlier(a, b, req.start)):
        return False
    amount = fsum(
        (x.ac_in if item.kind == "store" else x.discharge)
        * max(0.0, (min(x.end, item.end) - max(x.start, item.start)).total_seconds())
        / 3600
        for x in peer.dispatch
    )
    satisfies = amount >= item.battery_kwh - 1e-9 if item.kind == "hold" else amount <= 1e-9
    if not satisfies:
        return False
    if assess(req, peer, scope, alternative.priority, limits=limits) != alternative:
        return False
    enforce(req, peer, alternative, grants)
    return True


def probe(
    req: Request,
    c: Candidate,
    scope: Scope,
    limits: dict[datetime, float],
    item: Intervention,
    deadline: float,
) -> Verified:
    model = Joint(req, order=Order(c.commands, c.starts), scope=scope, limits=limits, balanced=True)
    # Fixed commands cannot retime a rounded stop. Preserve the assessed normal
    # threshold through idle spans without narrowing justified higher stock.
    normal = min(req.caps.ev_capacity_kwh, normal_ev_threshold(req))
    for piece in model.pieces:
        model.matrix.hi[piece.ev_stock] = max(model.matrix.hi[piece.ev_stock], normal)
    column = 3 if item.kind == "store" else 8
    cells = [
        p for p in model.pieces if item.start <= p.span.interval.start and p.span.interval.end <= item.end
    ]
    if not cells or cells[0].span.interval.start != item.start or cells[-1].span.interval.end != item.end:
        raise Miss("Unmatched intervention boundaries")
    terms = {p.columns[column]: 1.0 for p in cells}
    if item.kind == "hold":
        model.matrix.row(terms, item.battery_kwh)
    else:
        model.matrix.equal(terms, 0.0)
    return evaluate(model, deadline)


def effects(
    req: Request, c: Candidate, audit: Assessment, item: Intervention, other: Verified
) -> dict[str, Any]:
    src = Sources(req)

    def totals(plan: Candidate) -> tuple[float, ...]:
        buy = sale = release = unused = later_cash = early_price = 0.0
        for x in plan.dispatch:
            h = max(0.0, (min(item.end, x.end) - max(item.start, x.start)).total_seconds()) / 3600
            buy += x.import_kw * h
            sale += x.export_kw * h
            early_price += h * (
                x.import_kw * src.at("purchase", x.start) - x.export_kw * src.at("sale", x.start)
            )
            h = max(0.0, (x.end - max(item.end, x.start)).total_seconds()) / 3600
            release += x.discharge * h
            unused += (x.unused_ac + x.unused_dc) * h
            later_cash += h * (
                x.import_kw * src.at("purchase", x.start) - x.export_kw * src.at("sale", x.start)
            )
        return buy, sale, release, unused, later_cash, early_price

    buy, sale, out, unused, cash, early = totals(c)
    buy2, sale2, out2, unused2, cash2, early2 = totals(other.candidate)
    avoided = other.audit.bill.score - audit.bill.score
    imports = dict(audit.imports)
    peak, at = max(
        ((4 * (kwh - imports[t]), t) for t, kwh in other.audit.imports if t >= item.end), default=(0.0, None)
    )
    pv = unused2 - unused
    purposes = []
    if item.kind == "room" and pv > 1e-9:
        purposes.append("forecast_pv_capture")
    if item.kind == "store" and out > out2 + 1e-9 and (buy > buy2 + 1e-9 or sale2 > sale + 1e-9):
        if peak > 1e-9:
            purposes.append("anticipatory_quarter_reduction")
        if cash2 - cash > max(0.0, early - early2) + 1e-9:
            purposes.append("tariff_shift")
    if (
        item.kind == "hold"
        and buy > buy2 + 1e-9
        and out > out2 + 1e-9
        and (cash2 > cash + 1e-9 or peak > 1e-9)
    ):
        purposes.append("preserve_for_later_use")
    # Keep one estimate per comparison even for overlapping purposes.
    return dict(
        purposes=tuple(purposes),
        comparison=other,
        financial_eur=avoided,
        cash_eur=other.audit.bill.cash - audit.bill.cash,
        later_pv_kwh=pv,
        later_quarter_kw=peak,
        quarter=at,
        extra_purchase_kwh=buy - buy2,
        foregone_export_kwh=sale2 - sale,
        later_discharge_kwh=out - out2,
        visible=bool(purposes)
        and relevant(avoided, pv if item.kind == "room" else 0.0, peak if item.kind != "room" else 0.0),
    )


def protection(
    req: Request, item: Intervention, limits: dict[datetime, float], spans: list[Span]
) -> dict[str, Any] | None:
    """Optimistic stock without this AC input, fixed load, unlimited use of PV.

    Ignore all earlier drains, charge to hardware maximum everywhere else
    and credit all DC twice (inventory and direct supply). A remaining
    breach therefore needs no inference from a failed restricted LP.
    """
    if item.kind != "store":
        return None
    caps = req.caps
    stock = max(0.0, req.observation.ess_kwh - caps.ess_automatic_kwh)
    for t, parts in groupby(spans, key=lambda s: s.quarter):
        net = 0.0
        opening = stock
        for segment in parts:
            cell = segment.interval
            possible = (
                0.0 if item.start <= cell.start < item.end else caps.ac_charge_kw * caps.ac_charge_efficiency
            )
            stock += cell.hours * min(caps.battery_charge_kw, possible + cell.pv_dc_kw * caps.dc_efficiency)
            net += cell.hours * (
                cell.house_kw
                + segment.appliance
                + (segment.ev or 0.0)
                - cell.pv_ac_kw
                - cell.pv_dc_kw * caps.ac_discharge_efficiency
            )
        stock = min(stock, caps.ess_capacity_kwh - caps.ess_automatic_kwh)
        # Within this quarter AC charging cannot create net AC energy.
        # Full forecast PV is already included on the supply side.
        lower = net - opening * caps.ac_discharge_efficiency
        if t >= item.end and lower > limits[t] + 1e-9:
            return dict(
                quarter=t,
                lower_import_kwh=lower,
                limit_kwh=limits[t],
                available_upper_kwh=opening,
                net_kwh=net,
                intervention=item,
                purposes=("quarter_protection",),
                visible=True,
                source="without AC input, optimistic inventory bound",
            )
    return None


def review_coverage(req: Request, gaps: list[Intervention]) -> list[tuple[datetime, datetime]]:
    """Return reviewed plan intervals, excluding only the constituent periods of unchecked activities."""
    cursor = req.start
    coverage = []
    for start, end in sorted(period for item in gaps for period in item.periods):
        if start > cursor:
            coverage.append((cursor, start))
        cursor = max(cursor, end)
    if cursor < req.end:
        coverage.append((cursor, req.end))
    return coverage


def diagnose(
    req: Request,
    c: Candidate,
    audit: Assessment,
    scope: Scope,
    grants: tuple[Grant, ...],
    peers: tuple[Verified, ...],
    maximum: int,
    deadline: float,
) -> dict[str, Any]:
    began = monotonic()
    checks = unresolved = reused = 0
    rows: list[dict[str, Any]] = []
    limits = dict(existing_ledger(req, grants))
    if assess(req, c, scope, audit.priority, limits=limits) != audit:
        raise Miss("Unmatched diagnostic plan")
    enforce(req, c, audit, grants)
    recovery = audit.priority
    if recovery and recovery.deficit > recovery.remaining:
        rows.append(
            dict(
                purposes=("measured_deficit_forecast_recovery",),
                policy=recovery,
                start=req.start,
                end=recovery.crossing or recovery.prefixes[-1][0],
                battery_kwh=recovery.deficit - recovery.remaining,
                visible=True,
            )
        )
    items = discover(req, c)
    gaps: list[Intervention] = []
    spans, _, _ = timeline(req, c.starts, Order(c.commands, c.starts))
    used: set[int] = set()
    for i, item in enumerate(items):
        if monotonic() >= deadline:
            gaps.extend(items[i:])
            break
        bound = protection(req, item, limits, spans)
        if bound:
            rows.append(bound)
            continue
        match = None
        for peer in peers:
            if id(peer) in used:
                continue
            try:
                if matched(req, c, audit, scope, grants, limits, item, peer):
                    match = peer
                    reused += 1
                    used.add(id(peer))
                    break
            except (Miss, ValueError):
                continue
        source = "retained"
        if match is None:
            if checks >= maximum:
                gaps.append(item)
                continue
            checks += 1
            source = "probe"
            try:
                match = probe(req, c, scope, limits, item, deadline)
                if not matched(req, c, audit, scope, grants, limits, item, match):
                    raise Miss("Service, priority or intervention differs")
            except (Miss, ValueError) as err:
                rows.append(dict(intervention=item, unresolved=str(err), visible=False))
                gaps.append(item)
                unresolved += 1
                continue
        rows.append(dict(intervention=item, source=source, **effects(req, c, audit, item, match)))
    return dict(
        key=req.digest,
        revision=req.revision,
        plan=sha256(encode(c).encode()).hexdigest(),
        basis="fixed physical schedule, same caps and priority, non-additive forecast comparisons",
        rows=rows,
        probes=checks,
        reused=reused,
        unresolved=unresolved,
        omitted=len(gaps) - unresolved,
        coverage=review_coverage(req, gaps),
        elapsed=monotonic() - began,
        resident=peak_resident_bytes(),
        status="incomplete" if gaps or monotonic() >= deadline else "complete",
    )


def explain_worker(
    data: dict[str, Any],
    progress: Callable[[str], None],
    *,
    wall_deadline: float | None = None,
    on_checked: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    if wall_deadline is None:
        raise ValueError("Missing explanation limit")
    progress("diagnostics")
    return diagnose(**data, deadline=wall_deadline)
