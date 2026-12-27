"""Durable, deduplicated notices. Only the delivery worker contacts Home Assistant."""

from __future__ import annotations

import asyncio
import re
import sqlite3
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any
from weakref import WeakValueDictionary

from .adapters import HAServiceError
from .domain import encode
from .store import StorageUnavailable, Store

if TYPE_CHECKING:
    from .control import ServiceClient
    from .service import Application

RETRY_SECONDS = 5


@dataclass(frozen=True)
class NotificationTarget:
    id: str
    kind: str

    @classmethod
    def from_data(cls, value: Any) -> NotificationTarget | None:
        if value is None or value == "":
            return None
        if (not isinstance(value, dict) or set(value) != {"id", "kind"}
                or not isinstance(value["id"], str) or not re.fullmatch(r"notify\.[a-z0-9_]+", value["id"])
                or value["kind"] not in ("entity", "action")):
            raise ValueError("Choose a phone notification destination")
        if value["kind"] == "action" and value["id"] in ("notify.notify", "notify.send_message"):
            raise ValueError("Choose a specific notification destination")
        return cls(value["id"], value["kind"])


class Notifications:
    def __init__(self, store: Store, client: ServiceClient | None = None,
                 target: NotificationTarget | None = None) -> None:
        self.store, self.client, self.target = store, client, target
        self.changed = asyncio.Event()
        self._new: set[str] = set()
        self._sending: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()

    @property
    def pending(self) -> dict[str, dict[str, Any]]:
        return self.store.get("notification_queue", {})

    def enqueue(self, key: str, body: dict[str, Any], *, states: dict[str, Any] | None = None) -> None:
        """Commit a notice with any related state, replacing an unsent update to the same issue."""
        pending = self.pending
        if pending.get(key) == body:
            if states:
                self.store.put_states(states)
            return
        pending[key] = body
        self.store.put_states({**(states or {}), "notification_queue": pending})
        self._new.add(key)
        self.changed.set()
        self.store.event("notification_queued", {"key": key, **body})

    def signature(self, body: dict[str, Any]) -> str:
        # Tenths of kW and the affected peak identify material updates, not solver IDs.
        material = {
            k: (round(v, 1) if isinstance(v, float) else v)
            for k, v in body.items()
            if k not in ("forecast_id", "plan_id")
        }
        return encode({"destination": asdict(self.target) if self.target else None, "notice": material})

    async def send_pending(self, app: Application, *, new_only: bool = False) -> None:
        keys = self._new if new_only else self.pending.keys()
        self._new = set()
        self.changed.clear()
        await asyncio.gather(*(self._deliver(app, key) for key in keys))

    async def _deliver(self, app: Application, key: str) -> None:
        async with self._sending.setdefault(key, asyncio.Lock()):
            await self._send_current(app, key)

    async def _send_current(self, app: Application, key: str) -> None:
        pending = self.pending
        body = pending.get(key)
        if body is None:
            return
        if body.get("kind") == "ha_connection_lost" and app.ha and not app.ha.subscription.disconnected:
            # At startup the first live subscription can replace the saved loss with its duration.
            return
        if not current(app, key, body):
            del pending[key]
            self.store.put("notification_queue", pending)
            self.store.event("notification_withdrawn", {"key": key})
            return
        signature = self.signature(body)
        if self.store.get("notices", {}).get(key) != signature:
            if self.target:
                try:
                    if self.client is None:
                        raise HAServiceError("Home Assistant is not connected.")
                    data = {"title": "EnergyManager", "message": self.message(body)}
                    service = self.target.id.split(".", 1)[1]
                    if self.target.kind == "entity":
                        data["entity_id"] = self.target.id
                        service = "send_message"
                    await self.client.service("notify", service, data)
                except (OSError, RuntimeError) as exc:
                    reason = str(exc) if isinstance(exc, HAServiceError) else "Delivery is unconfirmed."
                    self.store.event("notification_failed", {"key": key, "error": f"Phone alert — {reason}"})
                    return
            self.store.event("local_notification" if self.target is None else "notification_delivered",
                             {"key": key, **body})
        # Another notice, recovery or acknowledgement can arrive during the HA request.
        pending = self.pending
        receipts = self.store.get("notices", {})
        receipts[key] = signature
        if pending.get(key) == body:
            del pending[key]
            self.store.put_states({"notices": receipts, "notification_queue": pending})
            if current(app, key, body):
                record_delivery(app, key, body, self.target is not None)
        else:
            self.store.put("notices", receipts)

    async def run(self, app: Application) -> None:
        """Wake immediately for new work. Other traffic does not accelerate failed retries."""
        loop = asyncio.get_running_loop()
        retry = loop.time()
        while not app.shutdown:
            try:
                due = loop.time() >= retry
                await self.send_pending(app, new_only=not due)
                if due:
                    retry = loop.time() + RETRY_SECONDS
                timeout = max(0., retry - loop.time()) if self.pending else None
                await asyncio.wait_for(self.changed.wait(), timeout)
            except TimeoutError:
                continue
            except (StorageUnavailable, sqlite3.Error) as exc:
                app.error = f"Notification storage unavailable: {exc}"
                await asyncio.sleep(RETRY_SECONDS)

    @staticmethod
    def message(body: dict[str, Any]) -> str:
        if body.get("kind") == "peak_precharge":
            return (f"Battery charging is planned with a {float(body['peak_kw']):.1f} kW import peak "
                    f"to avoid an estimated {float(body['avoided_peak_kw']):.1f} kW peak later.")
        return str(body.get("message", "Open Diagnostics to review a pending decision."))


def current(app: Application, key: str, body: dict[str, Any]) -> bool:
    """Recheck actionable alerts at delivery. Measured events and recovery summaries are historical."""
    scope, _, identity = key.partition(":")
    if scope == "planning" and body["kind"] == "planning_rejected":
        return (app.store.get("planning_issue") or {}).get("id") == identity
    if scope == "ev-delivery":
        fault = app.ev_faults
        return bool(fault and fault.actuator.ev_enabled and fault.current
                    and fault.current["id"] == identity and fault.current["status"] == "unresolved")
    if scope == "ev-feedback":
        incident = app.ev_progress.feedback.state.get("incident")
        if body["kind"] == "ev_feedback_recovered":
            return not incident
        return bool(incident and incident["id"] == identity)
    if scope == "decision":
        return any(item["state"] == "pending" and item["question"] == identity
                   for item in app.current_choices(app.now()))
    if scope == "conflict":
        decision = app.pending_decision
        return bool(decision.get("conflict") and not decision["choices"]
                    and str(app.revision) == identity and decision["revision"] == app.revision
                    and decision["basis"] == app.decision_basis())
    if scope == "drive":
        return app.trips.notice_active(identity)
    return True


def record_delivery(app: Application, key: str, body: dict[str, Any], phone: bool) -> None:
    scope, _, identity = key.partition(":")
    if scope == "planning" and body["kind"] == "planning_rejected":
        issue = app.store.get("planning_issue")
        issue["notification"] = "delivered" if phone else "local_only"
        app.store.put("planning_issue", issue)
    elif scope == "ev-delivery":
        fault = app.ev_faults
        assert fault and fault.current
        fault.current["notification"] = "delivered" if phone else "phone not configured"
        fault.save()
    elif scope == "drive":
        app.trips.trips.state["notices"][identity]["delivered"] = True
        app.trips.trips.save()
