"""Configured HA/forecast boundaries. Defaults permit local verification endpoints only."""

from __future__ import annotations

import math
import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from urllib.parse import quote, urlsplit
from uuid import uuid4

import aiohttp

from .domain import Capabilities, Goal, Interval, Observation, Policy, Snapshot, instant, time_grid
from .forecasts import apply_requirements, daily_goals
from .ha_subscription import HASubscription
from .measurements import MeasurementOptions, QuarterReset, plausible_quarter_import
from .live_inputs import LiveInputs, Reading
from .live_peak import DirectPeak


class HAServiceError(RuntimeError):
    """Safe failure detail for the operator. Never include request or response content."""


class TemporaryServiceRejection(HAServiceError):
    """Home Assistant explicitly returned an HTTP status that permits another OFF attempt."""


def service_error(status: int) -> HAServiceError:
    if 300 <= status < 400:
        return HAServiceError(f"Home Assistant redirected the request (HTTP {status}). Execution is unconfirmed.")
    reason = {
        400: "rejected the request as invalid",
        401: "could not authenticate the request",
        403: "denied access",
        404: "could not find the requested resource",
        408: "timed out waiting for the request",
        429: "received too many requests",
        500: "reported an internal error",
        502: "reported a gateway error",
        503: "is temporarily unavailable",
        504: "reported a gateway timeout",
    }.get(status, "returned a server error" if 500 <= status < 600 else "did not accept the request")
    message = f"Home Assistant {reason} (HTTP {status})."
    if status in (408, 429) or 500 <= status < 600:
        return TemporaryServiceRejection(message)
    return HAServiceError(message)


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
        self.quarter_reset: QuarterReset | None = None
        self.ess_response: Reading | None = None
        self.p1_sample: Reading | None = None
        self.ess_at_meter_kw: float | None = None
        self.ess_at_meter_time: datetime | None = None
        self.net_demand_at_meter_kw: float | None = None
        self.ev_at_meter_kw = 0.
        self.confirmed_supply: tuple[datetime, float] | None = None
        self.export_sample: tuple[float, float, float] | None = None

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
            raise HAServiceError("Home Assistant is not connected.")
        try:
            async with self.session.post(
                f"{self.url}/services/{quote(domain, safe='_')}/{quote(service, safe='_')}",
                json=data,
                allow_redirects=False,
            ) as response:
                if not 200 <= response.status < 300:
                    raise service_error(response.status)
        except TimeoutError:
            raise HAServiceError("No response from Home Assistant before timeout. Execution is unconfirmed.") from None
        except aiohttp.ClientError:
            raise HAServiceError("Home Assistant connection failed. Execution is unconfirmed.") from None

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
            self.inputs.readings.clear()
            self.quarter_reset = None
            self.ess_response = self.p1_sample = None
            self.ess_at_meter_kw = self.ess_at_meter_time = None
            self.net_demand_at_meter_kw = None
            self.ev_at_meter_kw = 0.
            self.confirmed_supply = None
            self.export_sample = None
            return

        previous_ess = self.inputs.readings.get("ess_kw")
        previous_meter = self.inputs.readings.get("grid_import_kw")
        previous_quarter = self.inputs.readings.get("quarter_import_kwh")
        values = {
            key: self.subscription.rows.get(entity, {"state": "unavailable"})
            for key, entity in self.entities.items()
            if entity in entities or key not in self.inputs.readings
        }
        self.inputs.update(values, at, pushed=True)
        if "quarter_import_kwh" in values:
            self.observe_quarter_reset(previous_quarter, at)
        new_import = values.get("grid_import_kw", {}).get("state_received_at") == at
        new_export = values.get("grid_export_kw", {}).get("state_received_at") == at
        # Ordinary household support follows signed grid power. A later inverter
        # response must not add the same import or subtract the same export again.
        if self.options.house_source == "separate_grid" and (
            new_import or new_export or self.net_demand_at_meter_kw is None
        ):
            try:
                grid_kw = self.inputs.number("grid_import_kw", at) - self.inputs.number("grid_export_kw", at)
                self.net_demand_at_meter_kw = grid_kw + self.inputs.number("ess_kw", at)
            except (KeyError, ValueError):
                self.net_demand_at_meter_kw = None
        if "grid_export_kw" in values:
            # Pair export with the converter and loads seen at that meter update.
            # A later charging readback alone must never increase the available surplus.
            if new_export:
                try:
                    readings = self.inputs.readings
                    meter_at = readings["grid_export_kw"].reported_at or at
                    ess_kw = self.inputs.number("ess_kw", at)
                    if (readings["ess_kw"].reported_at or at) > meter_at:
                        # A newer charge cannot already have reduced this export.
                        ess_kw = max(0., ess_kw)
                    self.export_sample = (
                        self.inputs.number("grid_export_kw", at) - ess_kw,
                        self.inputs.number("ev_kw", at), self.inputs.number("pv_ac_kw", at),
                    )
                except (KeyError, ValueError):
                    self.export_sample = None
            elif self.inputs.readings["grid_export_kw"].error:
                self.export_sample = None
        if "ess_kw" in values:
            ess = self.inputs.readings["ess_kw"]
            if ess.error is not None:
                self.ess_response = None
            elif previous_ess is None or previous_ess.error is not None or ess.value != previous_ess.value:
                self.ess_response = ess if values["ess_kw"].get("state_received_at") == at else None
        # On an exporting connection the import channel can stay at zero
        # through a charge reduction. A fresh positive P1 export confirms that
        # zero, never extra import capacity. Keep the same response ordering.
        export = self.inputs.readings.get("grid_export_kw")
        confirms_zero = (
            previous_meter is not None and previous_meter.error is None and previous_meter.value == 0.
            and export is not None and isinstance(export.value, float) and export.value > 0.
            and self.export_sample is not None and self.export_sample[0] > 0.
            and new_export
            and (previous_meter.reported_at or previous_meter.received_at) <= (export.reported_at or at) <= at
        )
        if "grid_import_kw" in values or confirms_zero:
            meter = self.inputs.readings["grid_import_kw"]
            if meter.error is not None:
                self.p1_sample = None
            # An attribute-only HA update alone is not a new power sample.
            elif new_import or (confirms_zero and meter.value == 0.):
                if not new_import and export is not None:
                    meter = export
                self.p1_sample = meter
                # A later EV ramp is not yet included in this import sample.
                ev = self.inputs.readings.get("ev_kw")
                self.ev_at_meter_kw = (max(0., ev.value) if ev and ev.error is None and isinstance(ev.value, float)
                                       and (ev.reported_at or ev.received_at) <= (meter.reported_at or at) else 0.)
                measured_ess = self.inputs.readings.get("ess_kw")
                if measured_ess and measured_ess.error is None and isinstance(measured_ess.value, float) and (
                    self.ess_response is None or self.p1_after(self.ess_response, at)
                ):
                    self.ess_at_meter_kw = measured_ess.value
                    response = self.ess_response
                    self.ess_at_meter_time = (min(response.received_at, response.reported_at or response.received_at)
                                              if response else None)
            elif previous_meter is not None and meter.value != previous_meter.value:
                self.p1_sample = None

    def p1_after(self, response: Reading, at: datetime) -> bool:
        meter = self.p1_sample
        if meter is None or meter.received_at < response.received_at:
            return False
        if meter.reported_at is not None and response.reported_at is not None:
            return response.reported_at < meter.reported_at <= at
        return meter.received_at > response.received_at

    def ess_setting_w(self, entity: str) -> float | None:
        """Read the signed AC target from the current subscription, including unchanged values."""
        if not self.subscription.ready:
            return None
        row = self.subscription.rows.get(entity)
        if not row or row.get("entity_id") != entity:
            return None
        reading = Reading.parse(entity, row, self.subscription.clock(), "W", None)
        return reading.value if isinstance(reading.value, float) else None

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

    def live_view(self, at: datetime, capabilities: Capabilities) -> dict[str, Any]:
        view = self.inputs.view(at, capabilities)
        if self.subscribed:
            view["connection"] = {"ready": self.subscription.ready, "issue": self.subscription.error or None}
        return view

    def observe_quarter_reset(self, previous: Reading | None, at: datetime) -> None:
        current = self.inputs.readings["quarter_import_kwh"]
        if (not previous or previous.error or current.error or self.options.house_source != "separate_grid"
                or self.options.quarter_source == "elapsed_average"
                or not isinstance(previous.value, float) or not isinstance(current.value, float)):
            self.quarter_reset = None
            return
        if current.value >= previous.value:
            return
        self.quarter_reset = None
        if self.subscription.rows[current.entity_id].get("state_received_at") != at:
            return
        before = min(previous.received_at, previous.reported_at or previous.received_at)
        sampled = self.meter_time(at)
        reset = QuarterReset(before, self.options.quarter_energy(previous.value, before),
                             sampled, self.options.quarter_energy(current.value, sampled))
        if (reset.boundary - timedelta(minutes=15) <= before < sampled <= at < reset.boundary
                and (reset.boundary - sampled).total_seconds() <= self.measurement_max_age_seconds):
            self.quarter_reset = reset

    def meter_time(self, at: datetime) -> datetime:
        if self.quarter_reset and at < self.quarter_reset.boundary:
            return self.quarter_reset.previous_at
        # Attribute-only pushes and rereads do not advance the P1 clock.
        counter = self.inputs.readings["quarter_import_kwh"]
        row = self.subscription.rows.get(counter.entity_id, {})
        received = row.get("state_received_at", counter.received_at)
        return min(at, received, counter.reported_at or received)

    def quarter_import(self, value: float, at: datetime) -> float:
        if self.quarter_reset and at < self.quarter_reset.boundary:
            return self.quarter_reset.previous_kwh
        return self.options.quarter_energy(value, self.meter_time(at) if self.subscribed else at)

    def next_quarter_import(self, at: datetime) -> float:
        if self.quarter_reset and at < self.quarter_reset.boundary:
            return self.options.quarter_energy(self.inputs.number("quarter_import_kwh", at), at)
        return 0.

    def planning_quarter_pending(self, c: Capabilities, at: datetime, observation: Observation) -> bool:
        """Wait for a usable quarter counter before freezing the live worker inputs."""
        if not self.subscription.ready or observation.quality != "measured":
            return False
        if self.quarter_reset and observation.at < self.quarter_reset.boundary:
            return True  # Wait for the clock boundary before freezing the new meter total.
        sampled = self.meter_time(at)
        value = self.inputs.number("quarter_import_kwh", at)
        energy = self.options.quarter_energy(value, sampled)
        start = at.replace(minute=at.minute // 15 * 15, second=0, microsecond=0)
        # Match the worker's bound at sample time. Never pair an older observation
        # with the timestamp of an unapplied push. A steady zero remains valid.
        return energy != observation.quarter_import_kwh or not plausible_quarter_import(
            start, sampled, energy, c.grid_connection_kw, self.measurement_max_age_seconds, self.quarter_reset
        )

    def direct_peak(
        self, c: Capabilities, at: datetime, ess_sent_at: datetime | None = None, *,
        ev_sent_at: datetime | None = None, ess_requested_kw: float | None = None,
    ) -> DirectPeak | None:
        if not self.subscription.ready or self.options.house_source != "separate_grid":
            return None
        keys = ("grid_import_kw", "quarter_import_kwh", "monthly_peak_kw", "ess_kw", "ess_soc", "pv_dc_kw")
        try:
            imported, quarter, monthly, ess, soc, dc = (self.inputs.number(key, at) for key in keys)
        except (KeyError, ValueError):
            self.confirmed_supply = None
            return None
        if not 0 <= soc <= 100:
            self.confirmed_supply = None
            return None
        quarter_at = at.replace(minute=at.minute // 15 * 15, second=0, microsecond=0)
        counter_at = self.meter_time(at)
        prefix = self.quarter_import(quarter, at)
        prefix_known = plausible_quarter_import(
            quarter_at, counter_at, prefix, c.grid_connection_kw, self.measurement_max_age_seconds, self.quarter_reset
        )
        if not prefix_known:
            prefix = 0.0  # Keep direct grid power available for LivePeak's import estimate.
        meter = self.p1_sample
        response = self.ess_response
        confirmed = prefix_known and meter is not None
        ev_meter_ready = False
        unassisted_import = None
        retained_supply = 0.
        if meter is not None:
            meter_at = meter.reported_at or meter.received_at
            confirmed = confirmed and meter_at <= at
            if ev_sent_at is not None:
                confirmed = confirmed and meter.received_at > ev_sent_at and meter_at > ev_sent_at
            if (confirmed and ess_sent_at is not None and meter_at >= quarter_at
                    and (at - meter_at).total_seconds() <= self.measurement_max_age_seconds):
                # A P1 sample taken after the write may already include its response.
                # Add back unverified output. A pre-write sample already excludes the increase.
                paired = ess if self.ess_at_meter_kw is None else self.ess_at_meter_kw
                allowance = max(0., paired)
                if meter_at >= ess_sent_at or meter.received_at >= ess_sent_at:
                    requested = c.ac_discharge_kw if ess_requested_kw is None else ess_requested_kw
                    # A reduction in battery charging can also lower P1 before inverter confirmation.
                    allowance = max(allowance, ess, requested) - min(0., paired)
                unassisted_import = imported + allowance
            # A settled discharge command stays settled when the inverter reports again.
            # Only a later P1 sample can confirm additional assistance.
            ev_meter_ready = (confirmed and meter_at >= quarter_at and self.ess_at_meter_kw is not None
                              and self.ess_at_meter_time is not None
                              and (ess_sent_at is None or self.ess_at_meter_time > ess_sent_at))
            if ess > 0:
                confirmed = confirmed and meter_at >= quarter_at
            if ess > 0 or ess_sent_at is not None:
                confirmed = confirmed and response is not None and self.p1_after(response, at)
            if ess_sent_at is not None:
                confirmed = (confirmed and response is not None and response.received_at > ess_sent_at
                             and (response.reported_at or response.received_at) > ess_sent_at)
        reference = ess if self.ess_at_meter_kw is None else self.ess_at_meter_kw
        if meter and (confirmed or ev_meter_ready):
            self.confirmed_supply = (meter.reported_at or meter.received_at, max(0., min(reference, ess)))
        elif unassisted_import is not None and self.confirmed_supply:
            verified_at, previous = self.confirmed_supply
            if quarter_at <= verified_at <= at and (at - verified_at).total_seconds() <= self.measurement_max_age_seconds:
                retained_supply = max(0., min(previous, reference, ess))
                self.confirmed_supply = (verified_at, retained_supply)
        else:
            self.confirmed_supply = None
        surplus = None
        if self.export_sample is not None and not imported:
            base, ev, pv = self.export_sample
            try:
                # The two P1 magnitudes and the device readings arrive independently.
                surplus = min(
                    self.inputs.number("grid_export_kw", at) - ess,
                    base - max(0., self.inputs.number("ev_kw", at) - ev)
                    - max(0., pv - self.inputs.number("pv_ac_kw", at)),
                )
            except (KeyError, ValueError):
                pass  # Export evidence is optional for independent peak protection.
        return DirectPeak(imported, prefix, monthly, reference, soc * c.ess_capacity_kwh / 100, dc, confirmed,
                          next_prefix_kwh=self.next_quarter_import(at),
                          solar_surplus_kw=surplus,
                          net_demand_at_meter_kw=self.net_demand_at_meter_kw,
                          measured_ess_kw=ess, prefix_at=counter_at if prefix_known else None,
                          ev_meter_ready=ev_meter_ready, ev_at_meter_kw=self.ev_at_meter_kw,
                          unassisted_import_kw=unassisted_import if not (confirmed or ev_meter_ready) else None,
                          retained_supply_kw=retained_supply)

    def cached_ev_observation(self, c: Capabilities, at: datetime, previous: Observation) -> Observation:
        if not self.subscription.ready:
            raise ValueError(self.subscription.error)
        entity = self.entities.get("ev_soc", "")
        base = replace(previous, at=at, quality="unknown", ev_power_kw=self.inputs.number("ev_kw", at))
        return self.with_ev_readings(base, c, self.subscription.rows.get(entity, {}))

    def with_ev_readings(self, base: Observation, c: Capabilities, ev_row: dict[str, Any]) -> Observation:
        at = base.at
        try:
            connected = str(self.inputs.readings["connected"].require(at)).lower()
            if connected not in ("on", "off", "true", "false", "connected", "disconnected"):
                raise ValueError(f"{self.entities['connected']}: unknown EV connection state {connected!r}")
        except (ValueError, KeyError):
            if not self.subscribed:
                raise
            connected = None
        try:
            phases = self.options.phase_count(str(self.inputs.readings["ev_phases"].require(at)))
        except (ValueError, KeyError):
            phases = None
        ev_known = True
        ev_at = None
        try:
            ev_kwh = self.inputs.number("ev_soc", at) / 100 * c.ev_capacity_kwh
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
            ev_kwh = base.ev_kwh
            ev_known = False
        return replace(
            base, connected=connected in ("on", "true", "connected"),
            ev_kwh=min(c.ev_capacity_kwh, max(0, ev_kwh)), ev_phases=phases or base.ev_phases,
            ev_state_known=ev_known and connected is not None, ev_observed_at=ev_at,
            ev_phase_known=phases is not None, ev_phase_source=self.options.phase_source,
        )

    def observation(self, c: Capabilities, at: datetime, ev_row: dict[str, Any]) -> Observation:
        def number(key: str) -> float:
            return self.inputs.number(key, at)

        ev_kw, ess_kw = number("ev_kw"), number("ess_kw")
        pv_ac_kw = number("pv_ac_kw")
        house_kw = self.inputs.house_power(at)
        quarter_kwh = self.quarter_import(number("quarter_import_kwh"), at)
        ess_kwh = number("ess_soc") / 100 * c.ess_capacity_kwh
        if not 0 <= ess_kwh <= c.ess_capacity_kwh:
            raise ValueError("ESS state of charge outside physical bounds")
        prior = self.last_observation
        base = Observation(
            at, prior.ev_kwh if prior else 0., ess_kwh, False, house_kw, pv_ac_kw, number("pv_dc_kw"),
            ev_kw, ess_kw, quarter_kwh, number("monthly_peak_kw"),
            prior.ev_phases if prior else c.phases[0],
        )
        observation = self.with_ev_readings(base, c, ev_row)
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
        grid = tuple(sorted(set(grid) | {a for a, _, _ in source if grid[0] < a < grid[-1]}))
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
