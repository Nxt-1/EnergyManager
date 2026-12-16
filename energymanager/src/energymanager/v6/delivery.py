"""Directional AC delivery history, independent of plan and dispatch row numbers."""

from dataclasses import dataclass
from datetime import datetime
from math import isfinite, fsum

from ..domain import instant


@dataclass(frozen=True, slots=True)
class PowerSpan:
    start: datetime
    end: datetime
    kw: float | None
    source: str

    def __post_init__(self) -> None:
        if not self.source or instant(self.end) <= instant(self.start):
            raise ValueError("Invalid AC interval")
        if self.kw is not None and not isfinite(self.kw):
            raise ValueError("Invalid AC power")


def directional_kwh(
    spans: tuple[PowerSpan, ...], start: datetime, end: datetime, direction: int, *, gap_limit_kw: float | None = None
) -> float | None:
    """Return directional kWh. Only allowance accounting may bound explicit gaps at the AC limit."""
    start, stop = instant(start), instant(end)
    cursor = start
    if direction not in (-1, 1) or cursor > stop:
        raise ValueError("Invalid directional query")
    if cursor == stop:
        return 0.0
    energies = []
    for span in spans:
        left, right = max(instant(span.start), start), min(instant(span.end), stop)
        if right <= left:
            continue
        if left != cursor:
            return None
        if span.kw is None:
            if gap_limit_kw is None or not isfinite(gap_limit_kw) or gap_limit_kw <= 0:
                return None
            power = gap_limit_kw
        else:
            power = max(0.0, direction * span.kw)
        energies.append(power * (right - left).total_seconds() / 3600)
        cursor = right
    return fsum(energies) if cursor == stop else None


@dataclass(frozen=True, slots=True)
class Allowance:
    window_id: str
    purpose: str
    direction: int
    start: datetime
    end: datetime
    adopted: datetime
    full_kwh: float
    future_kwh: float
    # Retain unresolved earlier limits when a replacement falls inside a measurement gap.
    pending_limits: tuple[tuple[datetime, float], ...] = ()

    @classmethod
    def adopt(
        cls,
        window_id: str,
        purpose: str,
        direction: int,
        schedule: tuple[PowerSpan, ...],
        at: datetime,
        measured: tuple[PowerSpan, ...],
        prior: "Allowance | None" = None,
        *,
        gap_limit_kw: float | None = None,
    ) -> "Allowance":
        if not schedule or not window_id or not purpose:
            raise ValueError("Missing dispatch window")
        start, end = instant(schedule[0].start), instant(schedule[-1].end)
        adopted = max(start, instant(at))
        if adopted >= end or any(s.kw is None or s.kw * direction < 0 for s in schedule):
            raise ValueError("Invalid directional schedule")
        full = directional_kwh(schedule, start, end, direction)
        future = directional_kwh(schedule, adopted, end, direction)
        if full is None or future is None:
            raise ValueError("Incomplete planned AC coverage")
        pending: tuple[tuple[datetime, float], ...] = ()
        if prior:
            if (window_id, purpose, direction, end) != (
                prior.window_id,
                prior.purpose,
                prior.direction,
                prior.end,
            ) or start < prior.start or adopted < prior.adopted:
                raise ValueError("Incompatible replacement")
            # A truncated replacement budgets the remaining suffix. The original
            # limit still counts every measured joule from the original opening.
            if start > prior.start:
                pending = ((start,full),)
                start, full = prior.start, prior.full_kwh
            else:
                full = min(full, prior.full_kwh)
            previous = prior._supported_remaining(adopted, measured, gap_limit_kw)
            if previous is None:
                pending = (*pending,*prior.pending_limits, (prior.adopted, prior.future_kwh))
            else:
                future = min(future, previous)
        return cls(window_id, purpose, direction, start, end, adopted, full, future, pending)

    def remaining(
        self, at: datetime, measured: tuple[PowerSpan, ...], *, gap_limit_kw: float | None = None
    ) -> float:
        at = instant(at)
        if not self.adopted <= at < self.end:
            return 0.0
        return self._supported_remaining(at, measured, gap_limit_kw) or 0.0

    def _supported_remaining(
        self, at: datetime, measured: tuple[PowerSpan, ...], gap_limit_kw: float | None
    ) -> float | None:
        remaining = self.full_kwh
        limits = ((self.start, self.full_kwh), *self.pending_limits, (self.adopted, self.future_kwh))
        for since, budget in limits:
            spent = directional_kwh(measured, since, at, self.direction, gap_limit_kw=gap_limit_kw)
            if spent is None:
                return None
            remaining = min(remaining, budget - spent)
        return max(0.0, remaining)
