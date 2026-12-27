"""One filtered Home Assistant state stream with a connection-level watchdog."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import aiohttp


class SubscriptionError(ValueError):
    """Fixed local explanation safe to surface when a subscription fails."""


def state_time(value: Any) -> datetime | None:
    try:
        return datetime.fromtimestamp(value, UTC)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


class HASubscription:
    def __init__(self, url: str, token: str, timeout: float) -> None:
        self.url = url
        self.token = token
        self.clock: Callable[[], datetime] = lambda: datetime.now(UTC)
        self.timeout = timeout
        self.entities: frozenset[str] = frozenset()
        self.mapping_changed = asyncio.Event()
        self.rows: dict[str, dict[str, Any]] = {}
        self.received: dict[str, datetime] = {}
        self.ready = False
        self.disconnected = False
        self.epoch = 0
        self.error = "Waiting for HA subscription"

    def configure(self, entities: set[str]) -> None:
        selected = frozenset(filter(None, entities))
        if selected != self.entities:
            self.entities = selected
            self.mapping_changed.set()

    def state(self, entity: str) -> dict[str, Any]:
        if not self.ready:
            raise ValueError(self.error)
        if entity not in self.rows:
            raise ValueError(f"{entity} is absent from the HA subscription")
        return self.rows[entity]

    def update(self, epoch: int, event: dict[str, Any], received_at: datetime) -> set[str]:
        if epoch != self.epoch:
            return set()
        changed = set()
        for entity in event.get("r", ()):
            if entity in self.entities:
                self.rows.pop(entity, None)
                self.received[entity] = received_at
                changed.add(entity)
        for entity, state in event.get("a", {}).items():
            if entity in self.entities:
                updated = state_time(state.get("lu", state.get("lc")))
                self.rows[entity] = {"entity_id": entity, "state": state.get("s", "unknown"),
                                     "attributes": state.get("a", {}), "last_updated": updated,
                                     "state_received_at": received_at}
                self.received[entity] = received_at
                changed.add(entity)
        for entity, diff in event.get("c", {}).items():
            if entity not in self.entities:
                continue
            previous = self.rows.get(entity)
            if previous is None:
                raise SubscriptionError("Home Assistant sent a change before the initial state.")
            additions = diff.get("+", {})
            updated = state_time(additions.get("lu", additions.get("lc")))
            if updated and previous["last_updated"] and updated < previous["last_updated"]:
                continue
            attributes = {**previous["attributes"], **additions.get("a", {})}
            for key in diff.get("-", {}).get("a", ()):
                attributes.pop(key, None)
            self.rows[entity] = {**previous, "state": additions.get("s", previous["state"]),
                                 "attributes": attributes, "last_updated": updated or previous["last_updated"],
                                 "state_received_at": received_at if "s" in additions else previous["state_received_at"]}
            self.received[entity] = received_at
            changed.add(entity)
        return changed

    async def run(self, session: aiohttp.ClientSession, changed: Callable[[set[str], datetime], None]) -> None:
        while True:
            self.mapping_changed.clear()
            self.epoch += 1
            connection = asyncio.create_task(self.listen(session, self.epoch, changed))
            reconfigure = asyncio.create_task(self.mapping_changed.wait())
            try:
                done, _ = await asyncio.wait((connection, reconfigure), return_when=asyncio.FIRST_COMPLETED)
                if connection in done:
                    connection.result()
                self.error = "HA subscription mapping changed"
            except (aiohttp.ClientError, TimeoutError, ValueError, TypeError, KeyError, AttributeError) as exc:
                if self.ready and not self.mapping_changed.is_set():
                    self.disconnected = True
                if isinstance(exc, SubscriptionError):
                    self.error = str(exc)
                elif isinstance(exc, aiohttp.ClientResponseError):
                    self.error = f"Home Assistant live connection refused (HTTP {exc.status})."
                elif isinstance(exc, TimeoutError):
                    self.error = "Home Assistant live connection timed out."
                elif isinstance(exc, aiohttp.ClientError) or self.ready and isinstance(exc, TypeError):
                    self.error = "Home Assistant live connection interrupted."
                else:
                    self.error = "Home Assistant sent an invalid live update."
            finally:
                self.epoch += 1
                self.ready = False
                self.rows.clear()
                self.received.clear()
                connection.cancel()
                reconfigure.cancel()
                changed(set(self.entities), self.clock())
                await asyncio.gather(connection, reconfigure, return_exceptions=True)
            if not self.mapping_changed.is_set():
                await asyncio.sleep(1)

    async def listen(self, session: aiohttp.ClientSession, epoch: int,
                     changed: Callable[[set[str], datetime], None]) -> None:
        async with session.ws_connect(self.url, max_msg_size=4 * 1024 * 1024) as socket:
            async with asyncio.timeout(self.timeout):
                if (await socket.receive_json()).get("type") != "auth_required":
                    raise SubscriptionError("Home Assistant did not request authentication.")
                await socket.send_json({"type": "auth", "access_token": self.token})
                auth = (await socket.receive_json()).get("type")
                if auth == "auth_invalid":
                    raise SubscriptionError("Home Assistant rejected authentication for live updates.")
                if auth != "auth_ok":
                    raise SubscriptionError("Home Assistant did not confirm authentication for live updates.")
                await socket.send_json({"id": 1, "type": "subscribe_entities", "entity_ids": sorted(self.entities)})
                result = await socket.receive_json()
                if (result.get("id") != 1 or result.get("type") != "result"
                        or not isinstance(result.get("success"), bool)):
                    raise SubscriptionError("Home Assistant did not confirm the entity subscription.")
                if not result["success"]:
                    raise SubscriptionError("Home Assistant rejected the entity subscription.")
                initial = await socket.receive_json()
                if (initial.get("id") != 1 or initial.get("type") != "event"
                        or not isinstance(initial.get("event", {}).get("a"), dict)):
                    raise SubscriptionError("Home Assistant did not send the initial entity states.")
            if epoch != self.epoch:
                return
            at = self.clock()
            self.update(epoch, initial["event"], at)
            self.ready = True
            self.disconnected = False
            self.error = ""
            changed(set(self.entities), at)

            # Check HA itself even when state messages keep arriving and postpone a transport ping.
            loop = asyncio.get_running_loop()
            ping_id = 1
            waiting_for_pong = False
            deadline = loop.time() + self.timeout / 2
            while True:
                remaining = deadline - loop.time()
                if remaining > 0:
                    try:
                        message = await socket.receive_json(timeout=remaining)
                    except TimeoutError:
                        continue
                    if message.get("type") == "pong" and message.get("id") == ping_id:
                        waiting_for_pong = False
                        deadline = loop.time() + self.timeout / 2
                    elif message.get("id") == 1 and message.get("type") == "event":
                        at = self.clock()
                        entities = self.update(epoch, message["event"], at)
                        if entities:
                            changed(entities, at)
                    continue
                if waiting_for_pong:
                    raise SubscriptionError("Home Assistant did not answer the connection heartbeat.")
                ping_id += 1
                await socket.send_json({"type": "ping", "id": ping_id})
                waiting_for_pong = True
                deadline = loop.time() + self.timeout / 2
