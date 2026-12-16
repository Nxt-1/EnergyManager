"""Directional dispatch windows survive publication cuts and compatible replacement."""

from datetime import datetime, timedelta
from typing import Any
from .domain import Capabilities, instant, json_data
from .v6.delivery import Allowance, PowerSpan


def windows(rows: list[dict[str, Any]], flows: dict[str, list[Any]]) -> dict[str, list[dict[str, Any]]]:
    result: dict[str, list[dict[str, Any]]] = {"ess": [], "export": []}
    for i, row in enumerate(rows):
        kw = flows["ess_kw"][i]
        export = min(max(kw, 0.0), flows["export_kw"][i])
        for key, power in (("ess", kw), ("export", export)):
            if not power:
                continue
            groups = result[key]
            purpose = "export" if key == "export" else "charge" if power < 0 else "supply"
            if not groups or groups[-1]["end"] != row["start"] or groups[-1]["purpose"] != purpose:
                groups.append(dict(start=row["start"], purpose=purpose, spans=[]))
            group = groups[-1]
            group["end"] = row["end"]
            spans = group["spans"]
            if spans and spans[-1]["kw"] == power:
                spans[-1]["end"] = row["end"]
            else:
                spans.append(dict(start=row["start"], end=row["end"], kw=power))
    return json_data(result)


class EssDelivery:
    def __init__(self, capabilities: Capabilities | None = None) -> None:
        self.capabilities = capabilities
        self.charge_kw = capabilities.ac_charge_kw if capabilities else None
        self.discharge_kw = capabilities.ac_discharge_kw if capabilities else None
        self.restored_at: datetime | None = None
        self.at: datetime | None = None
        self.power_kw: float | None = None
        self.samples: list[PowerSpan] = []
        self.limit: Allowance | None = None
        self.plan_id: str | None = None

    def observe(self, at: datetime, power_kw: float | None, max_gap_seconds: float) -> None:
        if self.at and at < self.at:
            return
        if self.at and at > self.at:
            value = self.power_kw if (at - self.at).total_seconds() <= max_gap_seconds else None
            left = self.at
            if self.samples and self.samples[-1].kw == value and self.samples[-1].end == left:
                left = self.samples.pop().start
            self.samples.append(PowerSpan(left, at, value, "measured AC"))
        self.at, self.power_kw = at, power_kw
        if self.limit and at >= self.limit.end:
            self.limit = None
        # Preserve the active window and any possible pre-adoption observations.
        oldest = min(at - timedelta(seconds=600), self.limit.start if self.limit else at)
        while self.samples and self.samples[0].end <= oldest:
            self.samples.pop(0)
        if self.restored_at and self.capabilities and self.samples and self.samples[0].start > self.restored_at:
            # All intervals that could straddle the previous configuration have aged out.
            self.charge_kw = self.capabilities.ac_charge_kw
            self.discharge_kw = self.capabilities.ac_discharge_kw
            self.restored_at = None

    def state(self) -> dict[str, Any]:
        return json_data({
            "limit": self.limit,
            "plan": self.plan_id,
            "samples": self.samples,
            "at": self.at,
            "charge_kw": self.charge_kw,
            "discharge_kw": self.discharge_kw,
        })

    def restore(self, state: dict[str, Any]) -> None:
        if not state:
            return
        self.at = instant(state["at"]) if state.get("at") else None
        self.power_kw = None  # The first new reading closes the unmeasured restart interval.
        self.restored_at = self.at
        # A lower setting after restart must never reduce the debit for an earlier gap.
        if self.charge_kw is not None:
            self.charge_kw = max(self.charge_kw, state.get("charge_kw") or 0.0)
        if self.discharge_kw is not None:
            self.discharge_kw = max(self.discharge_kw, state.get("discharge_kw") or 0.0)
        self.plan_id = state.get("plan")
        self.samples = [
            PowerSpan(instant(x["start"]), instant(x["end"]), x["kw"], x["source"]) for x in state["samples"]
        ]
        if a := state["limit"]:
            self.limit = Allowance(
                a["window_id"],
                a["purpose"],
                a["direction"],
                instant(a["start"]),
                instant(a["end"]),
                instant(a["adopted"]),
                a["full_kwh"],
                a["future_kwh"],
                tuple((instant(t), q) for t, q in a["pending_limits"]),
            )

    def remaining(self, plan: dict[str, Any], at: datetime, key: str = "ess") -> float:
        prior = self.limit
        if prior and self.plan_id == plan["id"] and prior.start <= at < prior.end:
            bound = self.charge_kw if prior.direction < 0 else self.discharge_kw
            return prior.remaining(at, tuple(self.samples), gap_limit_kw=bound)
        for group in plan["windows"][key]:
            start, end = instant(group["start"]), instant(group["end"])
            if not start <= at < end:
                continue
            schedule = tuple(
                PowerSpan(instant(x["start"]), instant(x["end"]), x["kw"], "authorized")
                for x in group["spans"]
            )
            purpose = group["purpose"]
            direction = -1 if purpose == "charge" else 1
            bound = self.charge_kw if direction < 0 else self.discharge_kw
            adopted = max(start, instant(plan["adopted_at"]))
            if adopted > at:
                return 0.0
            carry = (
                prior
                and prior.purpose == purpose
                and prior.end == end
                and prior.start <= start
                and adopted >= prior.adopted
            )
            self.limit = Allowance.adopt(
                purpose + end.isoformat(),
                purpose,
                direction,
                schedule,
                adopted,
                tuple(self.samples),
                prior if carry else None,
                gap_limit_kw=bound,
            )
            self.plan_id = plan["id"]
            return self.limit.remaining(at, tuple(self.samples), gap_limit_kw=bound)
        return 0.0
