"""One continuous sparse matrix. A trial owns only its reversible bounds."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from math import inf, isfinite
from time import monotonic

import highspy as hs
import numpy as np


@dataclass(frozen=True, slots=True)
class Solution:
    values: tuple[float, ...]
    objective: float
    row_error: float
    column_error: float
    seconds: float
    iterations: int
    restricted: tuple[tuple[int, float, float], ...] = ()


OBJECTIVE_TOLERANCE = 1e-8


class Miss(Exception):
    """No usable witness in a restricted evaluation. Never a service proof."""


def checked(status: hs.HighsStatus) -> None:
    if status != hs.HighsStatus.kOk:
        raise Miss(f"HiGHS status {status}")


class Matrix:
    def __init__(self) -> None:
        self.lo: list[float] = []
        self.hi: list[float] = []
        self.cost: list[float] = []
        self.offset = 0.0
        self.lower: list[float] = []
        self.upper: list[float] = []
        self.index: list[int] = []
        self.value: list[float] = []
        self.start = [0]

    def col(self, lo: float = 0, hi: float = inf, cost: float = 0) -> int:
        if lo > hi:
            raise Miss("Empty column domain")
        self.lo.append(lo)
        self.hi.append(hi)
        self.cost.append(cost)
        return len(self.lo) - 1

    def row(self, terms: Mapping[int, float], lower: float, upper: float = inf) -> None:
        for i, value in terms.items():
            if value:
                self.index.append(i)
                self.value.append(value)
        self.start.append(len(self.index))
        self.lower.append(lower)
        self.upper.append(upper)

    def equal(self, terms: Mapping[int, float], rhs: float) -> None:
        self.row(terms, rhs, rhs)


class Session:
    """Reuse only an identical matrix and compatible basis. Discard failed trial state."""

    def __init__(self, m: Matrix):
        self.model = m
        h = self.highs = hs.Highs()
        for key, option in (
            ("output_flag", False),
            ("threads", 1),
            ("primal_feasibility_tolerance", 1e-10),
            ("dual_feasibility_tolerance", 1e-10),
        ):
            checked(h.setOptionValue(key, option))
        lp = hs.HighsLp()
        lp.num_col_, lp.num_row_ = len(m.cost), len(m.lower)
        lp.col_lower_, lp.col_upper_, lp.col_cost_ = m.lo, m.hi, m.cost
        lp.row_lower_, lp.row_upper_, lp.offset_ = m.lower, m.upper, m.offset
        a = lp.a_matrix_
        a.format_ = hs.MatrixFormat.kRowwise
        a.start_, a.index_, a.value_ = m.start, m.index, m.value
        checked(h.passModel(lp))
        self.coefficients = np.asarray(m.value)
        self.indices = np.asarray(m.index)
        self.rows = np.repeat(np.arange(len(m.lower)), np.diff(m.start))

    def audit(self, values: list[float], sol: Solution) -> None:
        m = self.model
        lo, hi = np.asarray(m.lo, dtype=float), np.asarray(m.hi, dtype=float)
        for i, lower, upper in sol.restricted:
            lo[i], hi[i] = lower, upper
        self._check(np.asarray(values), lo, hi, sol.objective)

    def _check(
        self, x: np.ndarray, lo: np.ndarray, hi: np.ndarray, objective: float
    ) -> tuple[float, float, float]:
        m = self.model
        y = np.bincount(self.rows, self.coefficients * x[self.indices], minlength=len(m.lower))
        row = max(0.0, float(np.max(m.lower - y)), float(np.max(y - m.upper)))
        col = max(0.0, float(np.max(lo - x)), float(np.max(x - hi)))
        value = float(np.sum(x * m.cost)) + m.offset
        if (
            not np.isfinite(x).all()
            or not isfinite(value)
            or max(row, col) > 1e-10
            or abs(value - objective) > OBJECTIVE_TOLERANCE
        ):
            raise Miss("Native residual or objective")
        return row, col, value

    def dual(self) -> bytes:
        return np.asarray(self.highs.getSolution().row_dual, dtype="<f8").tobytes()

    def lower_bound(self, solution: Solution) -> float:
        """Weak duality on a finite box. Price the residual of every
        column explicitly, including near-zero reduced costs."""
        if solution.restricted:
            raise Miss("Restricted proof domain")
        lower = dual_value(self.model, self.dual())
        if not isfinite(lower) or abs(lower - solution.objective) > OBJECTIVE_TOLERANCE:
            raise Miss("Unverified relaxation bound")
        return min(lower, solution.objective)

    def maximize(self, column: int, deadline: float, bounds: dict[int, tuple[float, float]]) -> float:
        """One priority stage. Restore the exact financial vector even on failure."""
        m, h = self.model, self.highs
        costs = m.cost
        ids = np.arange(len(costs), dtype=np.int32)
        try:
            m.cost = [0.0] * len(costs)
            m.cost[column] = -1.0
            checked(h.changeColsCost(len(ids), ids, np.asarray(m.cost)))
            return self.solve(deadline, bounds).values[column]
        finally:
            m.cost = costs
            checked(h.changeColsCost(len(ids), ids, np.asarray(costs)))

    def solve(self, deadline: float, bounds: dict[int, tuple[float, float]] | None = None) -> Solution:
        started = monotonic()
        h, m = self.highs, self.model
        limits = bounds or {}
        ids = np.asarray(list(limits), dtype=np.int32)
        lo, hi = np.asarray(m.lo, dtype=float), np.asarray(m.hi, dtype=float)
        if any(i < 0 or i >= len(lo) for i in limits):
            raise Miss("Unknown trial column")
        old_lo, old_hi = lo[ids], hi[ids]
        for i, (lower, upper) in limits.items():
            if not lo[i] <= lower <= upper <= hi[i]:
                raise Miss("Invalid trial restriction")
            lo[i], hi[i] = lower, upper
        success = False
        try:
            if len(ids):
                checked(h.changeColsBounds(len(ids), ids, lo[ids], hi[ids]))
            remaining = deadline - monotonic()
            if remaining <= 0 or not isfinite(remaining):
                raise Miss("Search cutoff")
            # HiGHS measures cumulative time over consecutive runs.
            checked(h.setOptionValue("time_limit", h.getRunTime() + remaining))
            status = h.run()
            if h.getModelStatus() != hs.HighsModelStatus.kOptimal:
                raise Miss(str(h.getModelStatus()))
            checked(status)
            x = np.asarray(h.getSolution().col_value)
            row, col, value = self._check(x, lo, hi, h.getObjectiveValue())
            success = True
            return Solution(
                tuple(x.tolist()),
                value,
                row,
                col,
                monotonic() - started,
                h.getInfo().simplex_iteration_count,
                tuple((i, *limits[i]) for i in limits),
            )
        finally:
            if len(ids):
                checked(h.changeColsBounds(len(ids), ids, old_lo, old_hi))
            if not success:
                checked(h.clearSolver())


def dual_value(m: Matrix, proof: bytes) -> float:
    """Check a finite-box lower bound against rebuilt rows without invoking HiGHS."""
    if len(proof) != 8 * len(m.lower):
        raise Miss("Incomplete dual proof")
    dual = np.frombuffer(proof, dtype="<f8")
    if len(dual) != len(m.lower) or not np.isfinite(dual).all() or not np.isfinite(m.hi).all():
        raise Miss("Invalid dual proof")
    indices = np.asarray(m.index)
    coefficients = np.asarray(m.value)
    row_ids = np.repeat(np.arange(len(m.lower)), np.diff(m.start))
    price = np.where(dual >= 0, m.lower, m.upper)
    # Discard multipliers on missing bounds, then recompute c - A' y.
    dual = np.where(np.isfinite(price), dual, 0.0)
    rows = dual * np.where(np.isfinite(price), price, 0.0)
    reduced = m.cost - np.bincount(indices, coefficients * dual[row_ids], minlength=len(m.cost))
    columns = reduced * np.where(reduced >= 0, m.lo, m.hi)
    from math import fsum

    lower = m.offset + fsum(rows) + fsum(columns)
    if not isfinite(lower):
        raise Miss("Invalid lower bound")
    return lower
