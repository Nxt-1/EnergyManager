"""Configured HA/forecast boundaries. Defaults permit local verification endpoints only."""

from __future__ import annotations

import math
import asyncio
from datetime import UTC, datetime
from typing import Any, Protocol
from urllib.parse import quote, urlsplit
from uuid import uuid4

import aiohttp

from .domain import Capabilities, Goal, Interval, Observation, Policy, Snapshot, instant, time_grid
from .forecasts import apply_requirements, daily_goals
from .ha_subscription import HASubscription
from .measurements import HousePowerMismatch, MeasurementOptions
from .live_inputs import LiveInputs
from .live_peak import DirectPeak


def checked_url(url: str, allow_remote: bool = False) -> str:
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or parsed.username or parsed.password or not parsed.hostname:
        raise ValueError("Configured endpoints require HTTP(S), without embedded credentials")
    if not allow_remote and parsed.hostname not in ("localhost", "127.0.0.1", "::1"):
        raise ValueError("Remote integration access is disabled; use a local fake endpoint")
    return url.rstrip("/")


class HomeAssistantAdapter:
    def __init__(
        self, base_url: str, entities: dict[str, str], token: str = "", *, allow_remote: bool = False,
        measurement_options: MeasurementOptions | None = None, phase_entity: str | None = None,
        measurement_max_age_seconds: float = 30,
        websocket_url: str | None = None,
    ) -> None:
        self.url = checked_url(base_url, allow_remote)
        self.entities = dict(entities)
        self.options = measurement_options or MeasurementOptions()
        if self.options.phase_source == "goe_selector":
            if not phase_entity:
                raise ValueError("The go-e phase source requires the charger phase selector")
            self.entities["ev_phases"] = phase_entity
        self.measurement_max_age_seconds = measurement_max_age_seconds
        self.token = token
        self.session: aiohttp.ClientSession | None = None
        self.last_observation: Observation | None = None
        self.inputs = LiveInputs(self.entities, self.options, measurement_max_age_seconds)
        self.subscription = HASubscription(
            checked_url(websocket_url, allow_remote) if websocket_url else self.url + "/websocket",
            self.token, measurement_max_age_seconds,
        )
        self.subscribed = False
        self.power_transitions: dict[str, datetime] = {}
        self.skewed_power: set[str] = set()
        self.ess_at_meter_kw: float | None = None
        self.p1_change_at: datetime | None = None

    async def __aenter__(self) -> HomeAssistantAdapter:
        headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        self.session = aiohttp.ClientSession(headers=headers, timeout=aiohttp.ClientTimeout(total=5))
        return self

    async def __aexit__(self, *args: Any) -> None:
        if self.session:
            await self.session.close()

    async def state(self, key: str) -> dict[str, Any]:
        return await self.entity_state(self.entities[key])

    async def entity_state(self, entity: str) -> dict[str, Any]:
        if self.session is None:
            raise RuntimeError("Adapter is not open")
        async with self.session.get(
            f"{self.url}/states/{quote(entity, safe='._-')}", allow_redirects=False
        ) as response:
            response.raise_for_status()
            return await response.json()

    async def entity_history(self, entity: str, start: datetime, end: datetime) -> list[list[dict[str, Any]]]:
        """Read the recorder's initial state, including unchanged counters at midnight."""
        if self.session is None:
            raise RuntimeError("Adapter is not open")
        async with self.session.get(
            f"{self.url}/history/period/{quote(start.isoformat(), safe='')}",
            params={"filter_entity_id": entity, "end_time": end.isoformat(),
                    "significant_changes_only": "0"},
            allow_redirects=False,
        ) as response:
            response.raise_for_status()
            result = await response.json()
            if not isinstance(result, list) or any(not isinstance(group, list) for group in result):
                raise ValueError("Invalid HA history response")
            return result

    async def service(self, domain: str, service: str, data: dict[str, Any]) -> None:
        if self.session is None:
            raise RuntimeError("Adapter is not open")
        try:
            async with self.session.post(
                f"{self.url}/services/{quote(domain, safe='_')}/{quote(service, safe='_')}",
                json=data,
                allow_redirects=False,
            ) as response:
                response.raise_for_status()
        except (aiohttp.ClientError, TimeoutError) as exc:
            raise RuntimeError(f"HA service failed: {type(exc).__name__}") from exc

    async def observe(self, c: Capabilities, *, at: datetime | None = None) -> Observation:
        """Perform an explicit read for verification and callers outside the live service."""
        keys = self.observation_keys()

        async def read(key: str) -> dict[str, Any] | Exception:
            try:
                return await self.state(key)
            except (aiohttp.ClientError, TimeoutError, KeyError, ValueError) as exc:
                return exc

        responses = dict(zip(keys, await asyncio.gather(*(read(key) for key in keys))))
        read_at = at or datetime.now(UTC)
        self.inputs.options = self.options
        self.inputs.update(responses, read_at)
        row = responses["ev_soc"]
        return self.observation(c, read_at, row if isinstance(row, dict) else {})

    def observation_keys(self) -> tuple[str, ...]:
        required = (
            "ev_soc",
            "ess_soc",
            "connected",
            "house_kw",
            "pv_ac_kw",
            "pv_dc_kw",
            "ev_kw",
            "ess_kw",
            "quarter_import_kwh",
            "monthly_peak_kw",
            "ev_phases",
        )
        shared = tuple(key for key in required if key not in ("ev_soc", "ev_phases"))
        if self.options.house_source == "separate_grid":
            shared = tuple(key for key in shared if key != "house_kw") + ("grid_import_kw", "grid_export_kw")
        keys = (*shared, "ev_soc", "ev_phases")
        if self.entities.get("ev_total_kwh"):
            keys += ("ev_total_kwh",)
        return keys

    def update_inputs(self, entities: set[str], at: datetime) -> None:
        if not self.subscription.ready:
            self.last_observation = None
            self.power_transitions.clear()
            self.skewed_power.clear()
            self.ess_at_meter_kw = None
            self.p1_change_at = None
        previous_import = self.inputs.readings.get("grid_import_kw")
        values: dict[str, Any] = {}
        for key, entity in self.entities.items():
            if entity not in entities and self.subscription.ready and key in self.inputs.readings:
                continue
            row = self.subscription.rows.get(entity)
            values[key] = row if row is not None else {"state": "unavailable"}
        for key in ("ev_kw", "ess_kw", "pv_ac_kw", "grid_import_kw", "grid_export_kw"):
            previous = self.inputs.readings.get(key)
            row = values.get(key)
            if row and previous and self.last_observation is not None and previous.raw_state != str(row["state"]):
                reported = row.get("last_updated")
                if reported is not None and not -5 <= (at - reported).total_seconds() <= self.measurement_max_age_seconds:
                    self.skewed_power.add(key)
                else:
                    self.skewed_power.discard(key)
                    if key in ("ev_kw", "ess_kw", "pv_ac_kw"):
                        self.power_transitions[key] = reported or at
        self.inputs.update(values, at, pushed=True)
        if "grid_import_kw" in values and "grid_import_kw" not in self.skewed_power:
            meter = self.inputs.readings["grid_import_kw"]
            meter_at = meter.reported_at or at
            if meter.error is None and (self.p1_change_at is None
                    or previous_import is None or meter.value != previous_import.value):
                self.p1_change_at = meter_at
            if self.p1_change_at == meter_at and meter_at >= self.power_transitions.get(
                "ess_kw", datetime.min.replace(tzinfo=UTC)
            ):
                try:
                    self.ess_at_meter_kw = self.inputs.number("ess_kw", at)
                except (KeyError, ValueError):
                    self.ess_at_meter_kw = None

    async def current_state(self, entity: str) -> dict[str, Any]:
        """Read a live consumer's state from the shared cache."""
        if self.subscribed:
            return self.subscription.state(entity)
        return await self.entity_state(entity)

    def cached_observation(self, c: Capabilities, at: datetime) -> Observation:
        if not self.subscription.ready:
            raise ValueError(self.subscription.error)
        entity = self.entities.get("ev_soc", "")
        return self.observation(c, at, self.subscription.rows.get(entity, {}))

    def balance_timing_issue(self) -> str | None:
        if not self.subscribed or self.options.house_source != "separate_grid":
            return None
        if self.skewed_power:
            return "Delayed or future-dated power change: " + ", ".join(sorted(self.skewed_power))
        if self.power_transitions:
            meter_at = max(self.inputs.readings[key].reported_at or self.inputs.readings[key].received_at
                           for key in ("grid_import_kw", "grid_export_kw") if key in self.inputs.readings)
            if meter_at < max(self.power_transitions.values()):
                return "P1 has not corroborated the latest EV, PV or ESS power transition"
        return None

    def live_view(self, at: datetime, capabilities: Capabilities) -> dict[str, Any]:
        view = self.inputs.view(at, capabilities)
        if self.subscribed:
            view["connection"] = {"ready": self.subscription.ready, "issue": self.subscription.error or None}
            if issue := self.balance_timing_issue():
                view["cards"]["house"]["value"] = None
                view["cards"]["house"]["issues"].append(issue)
        return view

    def peak_measurements(self, at: datetime) -> dict[str, float | bool | None]:
        values: dict[str, float | bool | None] = {}
        for key in ("grid_import_kw", "grid_export_kw", "monthly_peak_kw"):
            reading = self.inputs.readings.get(key)
            values[key] = (reading.value if self.subscription.ready and reading and reading.issue(at) is None
                           and isinstance(reading.value, float) else None)
        values["monthly_peak_valid"] = values["monthly_peak_kw"] is not None
        return values

    def direct_peak(self, c: Capabilities, at: datetime, sent_at: datetime | None = None) -> DirectPeak | None:
        if not self.subscription.ready or self.options.house_source != "separate_grid":
            return None
        keys = ("grid_import_kw", "quarter_import_kwh", "monthly_peak_kw", "ess_kw", "ess_soc", "pv_dc_kw")
        try:
            imported, quarter, monthly, ess, soc, dc = (self.inputs.number(key, at) for key in keys)
        except (KeyError, ValueError):
            return None
        if not 0 <= soc <= 100:
            return None
        counter = self.inputs.readings["quarter_import_kwh"]
        quarter_at = at.replace(minute=at.minute // 15 * 15, second=0, microsecond=0)
        prefix = self.options.quarter_energy(quarter, at)
        prefix_known = not quarter or (counter.reported_at or counter.received_at) >= quarter_at
        if not prefix_known:
            # A carried nonzero counter cannot be attributed to this quarter.
            prefix = 0.0
        meter = self.inputs.readings["grid_import_kw"]
        confirmed = not self.skewed_power and prefix_known and (meter.reported_at or meter.received_at) >= max(
            self.power_transitions.values(), default=datetime.min.replace(tzinfo=UTC)
        )
        confirmed = confirmed and (sent_at is None or (
            meter.received_at > sent_at and self.p1_change_at is not None and self.p1_change_at > sent_at
        ))
        reference = ess if self.ess_at_meter_kw is None else self.ess_at_meter_kw
        return DirectPeak(imported, prefix, monthly, reference, soc * c.ess_capacity_kwh / 100, dc, confirmed,
                          measured_ess_kw=ess)

    def observation(self, c: Capabilities, at: datetime, ev_row: dict[str, Any]) -> Observation:
        def number(key: str) -> float:
            return self.inputs.number(key, at)

        try:
            connected = str(self.inputs.readings["connected"].require(at)).lower()
            if connected not in ("on", "off", "true", "false", "connected", "disconnected"):
                raise ValueError(f"{self.entities['connected']}: unknown EV connection state {connected!r}")
        except (ValueError, KeyError):
            if not self.subscribed:
                raise
            connected = None
        ev_kw, ess_kw = number("ev_kw"), number("ess_kw")
        pv_ac_kw = number("pv_ac_kw")
        house_keys: tuple[str, ...]
        if self.options.house_source == "separate_grid":
            imported, exported = number("grid_import_kw"), number("grid_export_kw")
            house_input_kw = imported - exported
            house_keys = ("grid_import_kw", "grid_export_kw")
            if issue := self.balance_timing_issue():
                raise HousePowerMismatch(issue)
        else:
            house_input_kw = number("house_kw")
            house_keys = ("house_kw",)
        try:
            house_kw = self.options.house_power(house_input_kw, ev_kw, pv_ac_kw, ess_kw)
        except ValueError as exc:
            if self.options.house_source == "total_consumption":
                house_keys += ("ev_kw",)
            elif self.options.house_source in ("signed_grid", "separate_grid"):
                house_keys += ("ev_kw", "pv_ac_kw", "ess_kw")
            context = "; ".join(f"{self.inputs.readings[key].entity_id} ({self.inputs.readings[key].context()})"
                                for key in house_keys)
            message = f"{exc}; contributing inputs: {context}"
            if isinstance(exc, HousePowerMismatch):
                raise HousePowerMismatch(message) from exc
            raise ValueError(message) from exc
        quarter_kwh = self.options.quarter_energy(number("quarter_import_kwh"), at)
        try:
            phases = self.options.phase_count(str(self.inputs.readings["ev_phases"].require(at)))
        except (ValueError, KeyError):
            phases = None
        ev_known = True
        ev_at = None
        try:
            ev_kwh = number("ev_soc") / 100 * c.ev_capacity_kwh
            # HA report/change metadata is not the vehicle's measurement time.
            # A source can explicitly supply that time; absent evidence stays unknown.
            attributes = ev_row.get("attributes", {})
            if isinstance(attributes, dict) and attributes.get("vehicle_observed_at"):
                try:
                    ev_at = instant(attributes["vehicle_observed_at"])
                except (ValueError, TypeError, AttributeError):
                    pass  # Invalid optional timing never becomes a fabricated sample time.
            ev_known = 0 <= ev_kwh <= c.ev_capacity_kwh
        except (ValueError, KeyError, TypeError):
            ev_kwh = self.last_observation.ev_kwh if self.last_observation else 0
            ev_known = False
        ess_kwh = number("ess_soc") / 100 * c.ess_capacity_kwh
        if not 0 <= ess_kwh <= c.ess_capacity_kwh:
            raise ValueError("ESS state of charge outside physical bounds")
        usable = max(0, ess_kwh - c.ess_automatic_kwh)
        # Unknown initial inventory is conservatively restricted. New solar is proven only
        # across fresh, import-free observations; restart never invents an eligible stock.
        restricted = usable
        if self.last_observation:
            previous = self.last_observation
            elapsed = (at - previous.at).total_seconds()
            if 0 <= elapsed <= 30:
                net_import = max(
                    0,
                    house_kw + ev_kw - pv_ac_kw - ess_kw,
                )
                restricted = min(
                    usable, previous.ess_grid_kwh + net_import * elapsed / 3600 * c.ac_charge_efficiency
                )
        observation = Observation(
            at,
            min(c.ev_capacity_kwh, max(0, ev_kwh)),
            ess_kwh,
            connected in ("on", "true", "connected"),
            house_kw,
            pv_ac_kw,
            number("pv_dc_kw"),
            ev_kw,
            ess_kw,
            quarter_kwh,
            number("monthly_peak_kw"),
            phases or (self.last_observation.ev_phases if self.last_observation else c.phases[0]),
            ess_grid_kwh=restricted,
            ev_state_known=ev_known and connected is not None,
            ev_observed_at=ev_at,
            ev_phase_known=phases is not None,
            ev_phase_source=self.options.phase_source,
        )
        self.last_observation = observation
        return observation


class ForecastSource(Protocol):
    async def read(self, observation: Observation, at: datetime) -> dict[str, Any]: ...

    async def close(self) -> None: ...


class JsonForecastAdapter:
    """Energy-preserving resampling of issued AC/DC/background forecasts onto the planning grid."""

    def __init__(self, url: str, *, allow_remote: bool = False) -> None:
        self.url = checked_url(url, allow_remote)

    async def read(self, observation: Observation | None = None, at: datetime | None = None) -> dict[str, Any]:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
            async with session.get(self.url, allow_redirects=False) as response:
                response.raise_for_status()
                if response.content_length and response.content_length > 8 * 1024 * 1024:
                    raise ValueError("Forecast too large")
                return await response.json()

    async def close(self) -> None:
        pass

    @staticmethod
    def snapshot(
        data: dict[str, Any],
        observation: Observation,
        c: Capabilities,
        p: Policy,
        goals: tuple[Goal, ...],
        revision: int,
        at: datetime,
    ) -> Snapshot:
        issued = instant(data["issued_at"])
        if (at - issued).total_seconds() > p.forecast_max_age_seconds or issued > at:
            raise ValueError("Forecast issuance is stale or in the future")
        horizon = at.timestamp() + 168 * 3600
        end = datetime.fromtimestamp(horizon, at.tzinfo)
        all_goals = goals + daily_goals(at, end, p, goals)
        boundaries = tuple(t for g in all_goals for t in (g.deadline, g.return_at, g.earliest) if t)
        grid = time_grid(at, boundaries=boundaries)
        source = [(instant(i["start"]), instant(i["end"]), i) for i in data["intervals"]]
        source.sort(key=lambda item: item[0])
        for index, (left, right, row) in enumerate(source):
            if right <= left or index and left != source[index - 1][1]:
                raise ValueError("Forecast intervals must be consecutive without overlap")
            for key in ("house_kw", "pv_ac_kw", "pv_dc_kw"):
                value = float(row[key])
                if not math.isfinite(value) or value < 0:
                    raise ValueError(f"Invalid {key}")
        intervals = []
        source_index = 0
        for left, right in zip(grid, grid[1:]):
            duration = (right - left).total_seconds()
            covered = 0.0
            values = {key: 0.0 for key in ("house_kw", "pv_ac_kw", "pv_dc_kw")}
            # Sweep overlapping source rows once, keeping five-second input polling responsive.
            while source_index < len(source) and source[source_index][1] <= left:
                source_index += 1
            position = source_index
            while position < len(source) and source[position][0] < right:
                a, b, row = source[position]
                seconds = max(0, (min(b, right) - max(a, left)).total_seconds())
                if seconds:
                    covered += seconds
                    for key in values:
                        values[key] += float(row[key]) * seconds / duration
                position += 1
            if abs(covered - duration) > 1e-5:
                raise ValueError("A complete seven-day forecast is required; missing data is not zero")
            intervals.append(
                Interval(left, right, values["house_kw"], values["pv_ac_kw"], values["pv_dc_kw"])
            )
        prepared = apply_requirements(tuple(intervals), all_goals, observation, c, p)
        return Snapshot(
            uuid4().hex,
            revision,
            observation,
            issued,
            str(data["revision"]),
            prepared,
            all_goals,
            c,
            p,
            str(data["provenance"]),
        )
