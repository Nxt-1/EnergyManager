"""Online commands for Google's EV calendar. Only Google can create an occurrence."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import uuid4
from zoneinfo import ZoneInfo

from .domain import instant
from .google_calendar import check_calendar
from .trip_events import drive_id, event_update, google_event, read_drive, validate_drive
from .trip_recurrence import google_rule, parse_google_rule, series_start

if TYPE_CHECKING:
    from .trip_calendar import TripCalendar


def default_title(drive: dict[str, Any]) -> str:
    if drive.get("mode") == "distance_only":
        return f"Drive · {drive.get('manual_km')} km"
    return "Drive to " + (drive.get("destination_city") or drive.get("destination") or "destination")


def form_drive(data: dict[str, Any], previous: dict[str, Any]) -> dict[str, Any]:
    fields = (
        "mode",
        "origin",
        "destination",
        "origin_city",
        "destination_city",
        "timing",
        "start",
        "end",
        "manual_km",
    )
    drive = {**previous, **{key: data[key] for key in fields if key in data}}
    if not previous or previous["title"] == default_title(previous):
        drive["title"] = default_title(drive)
    if drive["mode"] == "routed" and drive["origin"] == drive["destination"] and drive["timing"] != "fixed":
        raise ValueError("This trip starts and ends at the same place. Enter departure and return times.")
    return validate_drive(drive)


def reverse(
    original: dict[str, Any], before: bool, rule: dict[str, Any] | None, timezone: str
) -> dict[str, Any]:
    duration = instant(original["end"]) - instant(original["start"])
    start = instant(original["start"]) - duration if before else instant(original["end"])
    data = {
        "mode": original["mode"],
        "manual_km": original.get("manual_km"),
        "timing": "fixed",
        "origin": original.get("destination"),
        "destination": original.get("origin"),
        "origin_city": original.get("destination_city", ""),
        "destination_city": original.get("origin_city", ""),
        "start": start.isoformat(),
        "end": (start + duration).isoformat(),
    }
    if rule:
        zone = ZoneInfo(timezone)
        shift = (start.astimezone(zone).date() - instant(original["start"]).astimezone(zone).date()).days
        data["rule"] = deepcopy(rule)
        data["rule"]["weekdays"] = [(day + shift) % 7 for day in rule["weekdays"]]
        data["rule"]["week_start"] = (rule.get("week_start", 0) + shift) % 7
        if rule.get("until"):
            data["rule"]["until"] = (
                datetime.fromisoformat(rule["until"]).date() + timedelta(days=shift)
            ).isoformat()
    return data


async def edit_drive(
    owner: TripCalendar,
    action: str,
    data: dict[str, Any],
    identity: str | None,
) -> dict[str, Any]:
    calendar, client = owner.calendar, owner.client
    timezone = owner.app.policy.timezone
    previous: dict[str, Any] = {}
    current: dict[str, Any] = {}
    master: dict[str, Any] = {}
    following = data.get("scope") == "following"
    if identity:
        cached = owner.drives.get(identity)
        provider = data.get("event_id") or (cached or {}).get("event_id")
        if not provider or drive_id(calendar, provider) != identity:
            raise ValueError("Reopen the drive on the selected calendar")
        current = await client.get(calendar, provider)
        if (
            current.get("status") == "cancelled"
            or current.get("id") != provider
            or not current.get("etag")
            or current["etag"] != data.get("revision")
        ):
            raise ValueError("This drive changed. Refresh the calendar before editing.")
        previous = read_drive(calendar, current, cached)
        if following or action == "reverse" and data.get("recurring") and previous.get("series"):
            if not previous.get("series"):
                raise ValueError("Choose a recurring drive")
            master = await client.get(calendar, previous["series"])
            if not master.get("etag") or master["etag"] != data.get("series_revision"):
                raise ValueError("This series changed. Refresh the calendar before editing.")
            timezone = master["start"].get("timeZone", timezone)
            rule = parse_google_rule(master["recurrence"], timezone, master["start"]["dateTime"])
            if action == "reverse":
                data = reverse(previous, data.get("before", False), rule, timezone)
                master = {}
            else:
                cutoff = instant(previous["original_start"])
                if cutoff <= owner.app.now():
                    raise ValueError("Select a future occurrence. Past drives remain unchanged.")
                zone = ZoneInfo(timezone)
                rule_end = cutoff.astimezone(zone).date().isoformat()
                trim = google_rule({"rule": rule, "cutoff": rule_end, "timezone": timezone})
                if action != "delete" and not data.get("rule"):
                    raise ValueError("Choose the repeat pattern for this and following drives")
        elif action == "reverse":
            data = reverse(previous, data.get("before", False), None, timezone)
        if action == "reverse":
            previous, current = {}, {}

    if action != "delete":
        drive = form_drive(data, previous)
        if not previous or following:
            drive["id"] = uuid4().hex
            if data.get("rule"):
                drive["rule"] = data["rule"]
                series_start(drive, timezone)
        drive["edit_revision"] = uuid4().hex
        body = event_update(drive, current) if previous and not following else google_event(drive)

    if master:
        if cutoff <= instant(master["start"]["dateTime"]):
            await client.delete(calendar, master["id"], master["etag"])
        else:
            await client.write(calendar, {"id": master["id"], "recurrence": trim}, master["etag"])
        check_calendar()
        owner.withdraw_series(master["id"], cutoff)
    if action == "delete":
        if not master:
            await client.delete(calendar, current["id"], current["etag"])
            check_calendar()
            owner.forget(previous["id"])
        return {"deleted": True}

    saved = await client.write(calendar, body, current.get("etag") if not following else None)
    check_calendar()
    if saved.get("recurrence"):
        return {"id": saved["id"], "revision": saved["etag"]}
    return owner.confirm(saved)
