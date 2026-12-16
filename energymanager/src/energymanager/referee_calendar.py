"""Read Google referee fixtures and translate their durable occurrence identities."""

from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import re
from typing import Any
from zoneinfo import ZoneInfo

from .domain import instant
from .google_calendar import GoogleCalendarClient

DETAIL_ROLES = ("reader", "writer", "owner")
SOURCE_WINDOW = timedelta(days=90)


def occurrence_key(uid: str, occurrence: str) -> str:
    return sha256(f"{uid}\n{occurrence}".encode()).hexdigest()[:32]


def legacy_occurrences(raw: str, zones: Iterable[str]) -> set[str]:
    """The legacy parser serialized floating or TZID recurrence IDs without their zone."""
    if not raw:
        return {""}
    utc = raw.endswith("Z")
    wall = datetime.strptime(raw.removesuffix("Z"), "%Y%m%dT%H%M%S")
    if utc:
        return {wall.replace(tzinfo=UTC).isoformat()}
    return {wall.replace(tzinfo=ZoneInfo(zone)).astimezone(UTC).isoformat() for zone in zones}


def event_time(value: dict[str, Any]) -> datetime | None:
    if isinstance(value.get("date"), str):
        return None
    raw = value.get("dateTime")
    if not isinstance(raw, str):
        raise ValueError("Missing Calendar event time")
    time = datetime.fromisoformat(raw)
    if time.tzinfo is None and value.get("timeZone"):
        time = time.replace(tzinfo=ZoneInfo(value["timeZone"]))
    return instant(time)


def unbounded(rule: list[str]) -> bool:
    return any(
        line.startswith("RRULE:") and not re.search(r"(?:^|;)(?:COUNT|UNTIL)=", line[6:])
        for line in rule
    )


def parse_event(item: dict[str, Any], master: dict[str, Any] | None) -> dict[str, Any] | None:
    private = item.get("extendedProperties", {}).get("private", {})
    if item.get("status") == "cancelled" or "em_id" in private or "em_trip" in private:
        return None
    start = event_time(item.get("start", {}))
    if start is None:
        return None
    original = item.get("originalStartTime")
    if item.get("recurringEventId") and not original:
        raise ValueError("Missing original Calendar occurrence time")
    occurrence = event_time(original) if original else None
    if original and occurrence is None:
        return None
    uid = item.get("iCalUID") or (master or {}).get("iCalUID")
    if not isinstance(uid, str) or not uid:
        raise ValueError("Missing Calendar event UID")
    recurrence_id = occurrence.isoformat() if occurrence else ""
    zone = (master or {}).get("start", {}).get("timeZone") or (original or {}).get("timeZone")
    return {
        "key": occurrence_key(uid, recurrence_id),
        "uid": uid,
        "recurrence_id": recurrence_id,
        "start": start.isoformat(),
        "end": item.get("end", {}).get("dateTime"),
        "provider_id": item["id"],
        "location": item.get("location", "").strip()[:1000],
        "title": item.get("summary", "Calendar event")[:300],
        "timezone": zone,
    }


async def referee_events(
    client: GoogleCalendarClient, calendar: str, now: datetime
) -> tuple[list[dict[str, Any]], set[str]]:
    """Read raw items for one-offs, exceptions and rules, then expand each timed master in Google."""
    raw, _ = await client.changes(calendar)
    masters = {item["id"]: item for item in raw if item.get("recurrence") and item.get("status") != "cancelled"}
    rolling_uids = {item["iCalUID"] for item in masters.values() if unbounded(item["recurrence"])}
    events = []
    explicit = {item["id"] for item in raw if item.get("recurringEventId")}
    for item in raw:
        if not item.get("recurrence"):
            event = parse_event(item, masters.get(item.get("recurringEventId")))
            if event:
                events.append(event)

    start = (now - timedelta(days=1)).isoformat()
    end = (now + SOURCE_WINDOW).isoformat()
    for identity, master in sorted(masters.items()):
        if event_time(master.get("start", {})) is None:
            continue
        instances = await client.referee_instances(
            calendar, identity, start, end if master["iCalUID"] in rolling_uids else None
        )
        for item in instances:
            if item["id"] not in explicit:
                event = parse_event(item, master)
                if event:
                    events.append(event)
    eligible = [event for event in events if instant(event["start"]) + timedelta(days=1) > now]
    if len({event["key"] for event in eligible}) != len(eligible):
        raise ValueError("Duplicate occurrence in one Calendar")
    return eligible, rolling_uids
