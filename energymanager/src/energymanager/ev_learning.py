"""Isolated Recorder replay and live subscription for shadow EV consumption estimates."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
from collections.abc import Callable
from copy import deepcopy
from datetime import UTC, datetime
from hashlib import sha256
from urllib.parse import quote

import aiohttp

from .adapters import HomeAssistantAdapter
from .ev_consumption import DAY, Consumption, Record, reading, timestamp
from .ha_subscription import HASubscription
from .store import StorageUnavailable, Store

Event = tuple[float, str, Record]
Departures = list[tuple[float, float, float | None]]
FORD = ("ignitionstatus", "odometer", "elveh", "elvehcharging", "elvehplug", "outsidetemp")
SETTLE = 120


def vehicle_entities(entities: dict[str, str], charging: str) -> dict[str, str]:
    # Bind only to this installation's configured FordConnect Query vehicle.
    pattern = re.compile(r"(sensor\.fcq_[a-z0-9]{17}_)(?:soc|elvehcharging)")
    prefixes = {match[1] for entity in (entities.get("ev_soc"), charging)
                if isinstance(entity, str) and (match := pattern.fullmatch(entity))}
    if len(prefixes) != 1:
        return {}
    prefix = prefixes.pop()
    result = {prefix + role: role for role in FORD}
    for key, role in (("connected", "connected"), ("ev_total_kwh", "counter")):
        entity = entities.get(key)
        if isinstance(entity, str) and re.fullmatch(r"[a-z_]+\.[a-z0-9_]+", entity):
            result[entity] = role
    return result


def events(rows: list[Record], mapping: dict[str, str]) -> list[Event]:
    result = []
    for row in rows:
        entity = row.get("entity_id")
        role = mapping.get(entity) if isinstance(entity, str) else None
        at = timestamp(row.get("last_updated"))
        if role and at is not None:
            result.append((at, role, {**reading(role, row), "at": at}))
    return result


def replay(model: Consumption, rows: list[Event], until: float) -> None:
    """Combine asynchronous entities from the same Ford poll without crossing ignition transitions."""
    cursor = model.state.get("cursor", 0)
    frame: Record = {}
    start = 0.0
    for at, role, values in sorted(rows, key=lambda event: event[0]):
        if at <= cursor:
            continue
        if at > until:
            if frame and at - start <= 3:
                # Defer the whole poll if it crosses a page or the live settling boundary.
                until = start - 0.000001
                frame = {}
            break
        if frame and (at - start > 3 or role in frame and frame[role] != values):
            model.observe(start, frame)
            frame = {}
        if not frame:
            start = at
        frame[role] = values
    if frame:
        model.observe(start, frame)
    if "drive" in model.state and until - model.state["drive"]["start"] > DAY:
        model.exclude("Timing gap")
        del model.state["drive"]
    model.state["cursor"] = max(cursor, until)


class EVLearning:
    def __init__(self, store: Store, ha: HomeAssistantAdapter, mapping: dict[str, str],
                 capacity: float, fixed: float, departures: Callable[[float], Departures]) -> None:
        self.store = store
        self.mapping = mapping
        self.capacity = capacity
        self.fixed = fixed
        self.departures = departures
        self.subscription = HASubscription(ha.subscription.url, ha.token, ha.subscription.timeout)
        self.subscription.configure(set(mapping))
        self.url = ha.url
        vehicle = next(entity for entity in mapping if mapping[entity] == "odometer")
        self.key = "ev_consumption_v1_" + sha256(vehicle.encode()).hexdigest()
        self.buffer: list[Event] = []
        self.lock = asyncio.Lock()
        self.status: Record = {"message": "Waiting for vehicle history"}
        self.recover = True
        self.stream_start: float | None = None

    def receive(self, changed: set[str], at: datetime) -> None:
        if not self.subscription.ready:
            self.recover = True
            self.stream_start = None
            return
        initial = self.stream_start is None
        if initial:
            self.stream_start = at.timestamp()
        if len(self.buffer) > 50000:
            self.recover = True
            self.buffer.clear()
            return
        rows = [self.subscription.rows.get(entity, {"entity_id": entity, "last_updated": at})
                for entity in changed if not initial or entity in self.subscription.rows]
        self.buffer.extend(events(rows, self.mapping))

    async def history(self, session: aiohttp.ClientSession, start: float, end: float,
                      probe: bool = False) -> list[Event]:
        def iso(seconds: float) -> str:
            return datetime.fromtimestamp(seconds, UTC).isoformat()

        entities = [key for key, role in self.mapping.items() if not probe or role == "ignitionstatus"]
        async with session.get(
            self.url + "/history/period/" + quote(iso(start), safe=""),
            params={"filter_entity_id": ",".join(entities), "end_time": iso(end), "significant_changes_only": "0"},
            allow_redirects=False,
        ) as response:
            if response.status == 404:
                # HA installations without the history integration can still supply live data.
                return []
            response.raise_for_status()
            raw = await response.read()

        def parse() -> list[Event]:
            groups = json.loads(raw)
            if not isinstance(groups, list) or not all(isinstance(group, list) for group in groups):
                raise ValueError("Invalid history")
            return events([row for group in groups for row in group if isinstance(row, dict)], self.mapping)

        return await asyncio.to_thread(parse)

    def load(self) -> Record:
        with self.store.history(3) as connection:
            row = connection.execute("SELECT value FROM state WHERE key=?", (self.key,)).fetchone()
        return json.loads(row[0]) if row else {}

    async def save(self, model: Consumption, message: str) -> None:
        await asyncio.to_thread(self.store.save_ev_learning, self.key, model.state)
        fields = ("journeys", "km", "kwh", "lower_confidence", "with_air", "excluded", "errors", "legacy_fit")
        self.status = {"message": message, "fixed": self.fixed, "capacity_kwh": self.capacity,
                       **{key: deepcopy(model.stats[key]) for key in fields if key in model.stats}}

    async def reset(self, now: float) -> None:
        async with self.lock:
            await self.save(Consumption({"cursor": now}, self.capacity, self.fixed), "Waiting for new drives")

    async def update(self, session: aiohttp.ClientSession, now: float) -> bool:
        """Commit a bounded slice and its watermark together. Retry the same slice after failure."""
        async with self.lock:
            departures = self.departures(now)
            state = await asyncio.to_thread(self.load)
            model = Consumption(state, self.capacity, self.fixed)
            model.pending[:] = [p for p in model.pending if now - p["made"] < 2 * DAY]
            if (match := state.get("drive", {}).get("match")) and now - match["made"] >= 2 * DAY:
                state["drive"]["match"] = None
            if model.recalibrated or model.new_comparison:
                # Save even when Recorder is unavailable or there is no new settled frame.
                await self.save(model, "Started a new comparison for the configured capacity")
            end = now - SETTLE
            cursor = state.get("cursor")
            if cursor is None:
                cursor = end - 10 * DAY
                # HA returns the state at the left boundary if an earlier reading exists.
                while cursor > 0 and any(at <= cursor + 1 for at, _, _ in
                                         await self.history(session, cursor, cursor + 1, probe=True)):
                    cursor -= 10 * DAY
                state["cursor"] = cursor
            if end <= cursor:
                return False
            through = min(end, cursor + DAY)
            rows: list[Event] = []
            recovering = self.recover or not self.subscription.ready or through < end
            epoch = self.subscription.epoch
            if recovering:
                # The synthetic initial HA state is useful for steady counters, never a fresh Ford sample.
                rows = await self.history(session, cursor, through + 4)
                for at, role, values in rows:
                    if at == cursor and role in ("counter", "connected", "elvehplug") and role not in model.cache:
                        model.cache[role] = values
            rows.extend(self.buffer)
            await asyncio.to_thread(replay, model, rows, through)
            behind = through < end
            through = state["cursor"]
            if not behind:
                model.predict(now, departures)
            if behind:
                message = "Reading vehicle history"
            elif any(model.cache.get(role, {}).get(field) is None for role, field in (
                    ("ignitionstatus", "on"), ("odometer", "km"), ("elveh", "soc"), ("elvehcharging", "safe"))):
                message = "Waiting for Ford ignition, odometer, battery and charging readings"
            elif not self.subscription.ready:
                message = "Using Recorder while the vehicle stream reconnects"
            else:
                message = "Listening for drives"
            await self.save(model, message)
            self.buffer = [event for event in self.buffer if event[0] > through]
            self.recover = (behind or epoch != self.subscription.epoch or not self.subscription.ready
                            or self.stream_start is None or through < self.stream_start)
            return behind

    async def run(self) -> None:
        headers = {"Authorization": f"Bearer {self.subscription.token}"}
        async with aiohttp.ClientSession(headers=headers, timeout=aiohttp.ClientTimeout(total=20)) as session:
            stream = asyncio.create_task(self.subscription.run(session, self.receive))
            try:
                while True:
                    try:
                        if await self.update(session, datetime.now(UTC).timestamp()):
                            continue
                    except (aiohttp.ClientError, TimeoutError, ValueError, OSError, StorageUnavailable,
                            sqlite3.Error, TypeError, KeyError) as exc:
                        logging.getLogger(__name__).warning("EV learning paused (%s)", type(exc).__name__)
                        self.status = {**self.status, "message": "Vehicle history unavailable. Retrying."}
                    await asyncio.sleep(60)
            finally:
                stream.cancel()
                await asyncio.gather(stream, return_exceptions=True)
