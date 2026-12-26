"""Report vehicle feedback problems independently of charging authority."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import uuid4

from .domain import Capabilities, Observation, encode, instant
from .notifications import Notifications
from .store import Store


class EVFeedback:
    def __init__(self, store: Store, notifications: Notifications) -> None:
        self.store, self.notifications = store, notifications
        self.state: dict[str, Any] = store.get("ev_feedback", {})
        self.last_saved = encode(self.state)
        # Older versions could queue requests for a user-entered reference or
        # describe a usable estimate as paused. Keep the evidence, retire those notices.
        obsolete = {"manual", "refresh", "automatic_reference_suspended", "counter", "report_reference_kwh"}
        if obsolete.intersection(self.state):
            for key in obsolete | {"notices"}:
                self.state.pop(key, None)
            self.save()
        elif "notices" in self.state:
            for key, body in self.state.pop("notices").items():
                if key.startswith("ev-feedback-recovered:"):
                    body = dict(body, kind="ev_feedback_recovered")
                    key = "ev-feedback:" + key.split(":", 1)[1]
                self.notifications.enqueue(key, body)
            self.save()

    def save(self) -> None:
        encoded = encode(self.state)
        if encoded != self.last_saved:
            self.store.put("ev_feedback", self.state)
            self.last_saved = encoded

    def changed_vehicle(self, value: float | None) -> bool:
        previous = self.state.get("vehicle_kwh")
        return value is not None and previous is not None and value != previous

    def notice(self, identity: str, kind: str, message: str) -> None:
        self.notifications.enqueue("ev-feedback:" + identity, {"kind": kind, "message": message},
                                   states={"ev_feedback": self.state})
        self.last_saved = encode(self.state)

    def report(self, cause: str | None, at: datetime, value: float | None, usable: bool) -> None:
        issue = self.state.get("incident")
        if issue and cause:
            if cause != issue["cause"]:
                self.state["incident"] = dict(issue, cause=cause)
            return
        if issue:
            self.state.pop("incident")
            self.notice(issue["id"], "ev_feedback_recovered", "EV readings restored.")
            self.store.event("ev_feedback_recovered", {"id": issue["id"], "reported_kwh": value, "at": at})
        elif cause:
            issue = {"id": uuid4().hex, "cause": cause, "at": at.isoformat()}
            self.state["incident"] = issue
            self.store.event("ev_feedback_problem", issue)
            message = ("Check the vehicle SoC sensor. EnergyManager is using the charging estimate."
                       if usable else "EV progress unavailable. Check the SoC and energy readings on the EV tab.")
            self.notice(issue["id"], "ev_feedback", message + " ESS is unaffected.")

    def update(self, observation: Observation, value: float | None, gain: float, reset: bool,
               c: Capabilities, progress: dict[str, Any]) -> None:
        """Track the unchanged-reading threshold using the progress ledger's measured gain."""
        s, at = self.state, observation.at
        if (reset or s.get("capacity_kwh", c.ev_capacity_kwh) != c.ev_capacity_kwh
                or s.get("efficiency", c.ev_efficiency) != c.ev_efficiency):
            s.update(delivery_kwh=0.0, threshold_at=None)
        s.update(capacity_kwh=c.ev_capacity_kwh, efficiency=c.ev_efficiency)
        new_value = value is not None and value != s.get("vehicle_kwh")
        if new_value:
            s.update(vehicle_kwh=value, delivery_kwh=0.0, threshold_at=None)
        elif s.get("vehicle_kwh") is not None:
            room = max(0.0, c.ev_capacity_kwh - s["vehicle_kwh"])
            s["delivery_kwh"] = min(room, s.get("delivery_kwh", 0.0) + gain)
            if s["delivery_kwh"] + 1e-9 >= .03 * c.ev_capacity_kwh and not s.get("threshold_at"):
                s["threshold_at"] = at.isoformat()

        # A meter reset restarts the gain test. Only a new vehicle reading
        # can resolve an already established stuck-reading warning.
        stuck = not new_value and (s.get("incident", {}).get("cause") == "stuck_soc"
                                   or s.get("threshold_at") and (at - instant(s["threshold_at"])).total_seconds() >= 900)
        if observation.connected:
            cause = ("stuck_soc" if stuck else "vehicle_unavailable" if value is None
                     else progress["cause"])
            self.report(cause, at, value, progress["usable"])
        elif value is not None and not stuck and progress["usable"]:
            self.report(None, at, value, True)
        if s.get("incident"):
            progress["uncertain"] = True
        progress.update(feedback_incident=s.get("incident"), feedback_delivery_kwh=s.get("delivery_kwh", 0),
                        feedback_threshold_at=s.get("threshold_at"))
        self.save()
