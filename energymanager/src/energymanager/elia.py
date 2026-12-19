"""Belgian market publications. No installation inputs or control dependencies."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import urlopen
from zoneinfo import ZoneInfo

BRUSSELS = ZoneInfo("Europe/Brussels")
HOUR = timedelta(hours=1)
QUARTER = timedelta(minutes=15)
DAY = timedelta(days=1)
PRICE_CHANGE = date(2025, 10, 1)
SOLAR_CHANGE = date(2026, 10, 26)
PRICE_URL = "https://griddata.elia.be/eliabecontrols.prod/interface/Interconnections/daily/"
OPEN_DATA = "https://opendata.elia.be/api/explore/v2.1/catalog/datasets/"
HISTORY = {"price": date(2019, 7, 3), "load": date(2015, 1, 1),
           "wind": date(2015, 1, 1), "solar": date(2020, 10, 1)}
LIVE = {"load": "ods002", "wind": "ods086", "solar": "ods210"}
ACTUAL = {"ods001": "totalload", "ods002": "measured", "ods031": "measured", "ods086": "realtime",
          "ods032": "measured", "ods209": "measured_upscaled", "ods210": "measured"}
MAX_BYTES = 6 * 1024 * 1024


def bounds(day: date) -> tuple[datetime, datetime]:
    start = datetime.combine(day, time.min, BRUSSELS)
    return start.astimezone(UTC), (start + DAY).astimezone(UTC)


def dataset(stream: str, day: date, live: bool) -> str:
    if stream == "price":
        return "auctionresultsqh" if day >= date(2024, 6, 13) else "auctionresults"
    if live:
        return LIVE[stream]
    if stream == "solar":
        return "ods209" if day >= SOLAR_CHANGE else "ods032"
    return "ods001" if stream == "load" else "ods031"


def endpoint(source: str, day: date) -> str:
    if source.startswith("auction"):
        return f"{PRICE_URL}{source}/{day}"
    filters = []
    if source not in LIVE.values():
        start, end = (t.strftime("%Y-%m-%dT%H:%M:%SZ") for t in bounds(day))
        filters.append(f"datetime>=date'{start}' AND datetime<date'{end}'")
    if source in ("ods032", "ods209", "ods210"):
        filters.append("region='Belgium'")
    params = {"limit": "4000"}
    if filters:
        params["where"] = " AND ".join(filters)
    return f"{OPEN_DATA}{source}/exports/json?{urlencode(params)}"


class RateLimit(Exception):
    def __init__(self, value: str | None) -> None:
        self.seconds = 900
        if value:
            try:
                if value.isdecimal():
                    self.seconds = max(60, int(value))
                else:
                    try:
                        until = datetime.fromisoformat(value)
                    except ValueError:
                        until = parsedate_to_datetime(value)
                    self.seconds = max(60, int((until - datetime.now(UTC)).total_seconds()))
            except (TypeError, ValueError, OverflowError):
                pass


def fetch(url: str) -> list[dict[str, Any]]:
    try:
        with urlopen(url, timeout=12) as response:
            data = response.read(MAX_BYTES + 1)
            if response.headers.get("X-RateLimit-Remaining") == "0":
                raise RateLimit(response.headers.get("X-RateLimit-Reset"))
    except HTTPError as exc:
        if exc.code == 429:
            raise RateLimit(exc.headers.get("Retry-After")) from exc
        raise
    if len(data) > MAX_BYTES:
        raise ValueError("Oversized response")
    rows = json.loads(data)
    if not isinstance(rows, list) or len(rows) >= 4000 or not all(isinstance(row, dict) for row in rows):
        raise ValueError("Invalid or truncated publication")
    return rows


@dataclass(frozen=True)
class Publication:
    source: str
    rows: list[dict[str, Any]]
    missing: int
    anomalies: int = 0


def timestamp(raw: str) -> datetime:
    value = datetime.fromisoformat(raw)
    if value.utcoffset() is None or value.minute % 15 or value.second or value.microsecond:
        raise ValueError("Invalid delivery time")
    return value.astimezone(UTC)


def number(value: Any) -> bool:
    return type(value) in (float, int) and math.isfinite(value)


def prices(source: str, day: date, raw: list[dict[str, Any]]) -> Publication:
    start, end = bounds(day)
    step = HOUR if day < PRICE_CHANGE else QUARTER
    spacing = HOUR if source == "auctionresults" else QUARTER
    observed: dict[datetime, float | None] = {}
    anomalies = 0
    for item in raw:
        at = timestamp(item["dateTime"])
        if not start <= at < end or (at - start) % spacing:
            anomalies += 1
            continue
        if not isinstance(item["isVisible"], bool):
            raise ValueError("Invalid visibility")
        if not item["isVisible"] or item["price"] is None:
            continue
        price = item["price"]
        if not number(price):
            raise ValueError("Invalid price")
        if at in observed and observed[at] != price:
            anomalies += 1
            observed[at] = None
        else:
            observed[at] = price
    rows = []
    expected = (end - start) // step
    for i in range(expected):
        at = start + i * step
        # The QH endpoint repeats the hourly auction before SDAC's delivery cutover.
        values = {observed.get(at + k * spacing) for k in range(step // spacing)}
        if None in values or len(values) != 1:
            continue
        rows.append({"starts": at.isoformat(), "minutes": step // timedelta(minutes=1),
                     "area": "Belgium", "payload": {"price": values.pop()}})
    return Publication(source, rows, expected - len(rows), anomalies)


def parse(source: str, day: date, raw: list[dict[str, Any]]) -> Publication:
    if source.startswith("auction"):
        return prices(source, day, raw)
    start, end = bounds(day)
    live = source in LIVE.values()
    if live:
        end = bounds(day + (10 if source == "ods210" else 6) * DAY)[1]
    wind = source in ("ods031", "ods086")
    solar = source in ("ods032", "ods209", "ods210")
    dimensions = 5 if wind else 3 if source in ("ods209", "ods210") else 1
    unique: dict[tuple[datetime, str], dict[str, Any]] = {}
    for item in raw:
        at = timestamp(item["datetime"])
        if not start <= at < end or item.get("resolutioncode", "PT15M") != "PT15M":
            raise ValueError("Unexpected delivery window or resolution")
        region = item["region"] if wind or solar else "Belgium"
        grid = item["gridconnectiontype"].upper() if dimensions > 1 else ""
        kind = item["offshoreonshore"] if wind else ""
        if wind:
            if not ((kind == "Offshore" and region == "Federal" and grid == "ELIA") or
                    (kind == "Onshore" and region in ("Flanders", "Wallonia") and grid in ("DSO", "ELIA"))):
                raise ValueError("Unknown wind scope")
        elif region != "Belgium" or (dimensions == 3 and grid not in ("TSO", "DSO", "TOTAL")):
            raise ValueError("Unknown geographical scope")
        area = "/".join(filter(None, (region, kind, grid)))
        payload = {k: v for k, v in item.items() if k not in
                   ("datetime", "resolutioncode", "offshoreonshore", "region", "gridconnectiontype")}
        horizon = "dayplustenforecast" if source in ("ods209", "ods210") else "weekaheadforecast"
        required = {ACTUAL[source], "mostrecentforecast", "dayaheadforecast", horizon}
        if not required <= payload.keys() or any(
            v is not None and not number(v) for k, v in payload.items() if k != "decrementalbidid"
        ):
            raise ValueError("Invalid Elia field or schema")
        if unique.setdefault((at, area), payload) != payload:
            raise ValueError("Conflicting records")
    rows = [{"starts": at.isoformat(), "minutes": 15, "area": area, "payload": payload}
            for (at, area), payload in unique.items()]
    # Future actuals and unavailable forecast vintages are not historical holes.
    present = sum(live or p[ACTUAL[source]] is not None for p in unique.values())
    return Publication(source, rows, (end - start) // QUARTER * dimensions - present)
