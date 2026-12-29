import pytest

from energymanager.trip_events import (
    description_with_origin, drive_from_google, event_update, google_event, read_drive, read_origin,
)


def drive():
    return {
        "id": "a" * 32,
        "revision": 1,
        "title": "Drive to Antwerp",
        "mode": "routed",
        "timing": "depart",
        "start": "2026-11-15T10:00:00+01:00",
        "end": "2026-11-15T11:00:00+01:00",
        "origin": 'Home\n"North"',
        "destination": "Antwerp",
        "manual_km": 42,
    }


def test_wire_roundtrip_and_manual_google_time_change():
    original = drive()
    event = google_event(original, "Personal notes\n")
    restored = drive_from_google(event)
    assert restored["origin"] == original["origin"]
    assert restored["manual_km"] == 42
    assert event["description"].startswith("Personal notes\n")
    event["end"]["dateTime"] = "2026-11-15T11:15:00+01:00"
    assert drive_from_google(event, original)["timing"] == "fixed"
    event["location"] = "Brussels"
    assert drive_from_google(event, original)["end"].endswith("10:15:00+00:00")


def test_origin_and_distance_only_validation():
    assert description_with_origin('Notes\nFrom: "old"\nTail', "new").startswith("Notes\nTail\n")
    with pytest.raises(ValueError):
        read_origin('From: "one"\nFrom: "two"')
    data = {**drive(), "mode": "distance_only", "timing": "fixed", "origin": None, "destination": None}
    assert drive_from_google(google_event(data))["manual_km"] == 42
    with pytest.raises(ValueError):
        google_event({**data, "manual_km": float("nan")})
    with pytest.raises(ValueError):
        google_event({**drive(), "origin": ""})
    direct = {
        "start": {"dateTime": data["start"]},
        "end": {"dateTime": data["end"]},
        "description": 'Personal notes\nEnergyManager: {"v":1,"mode":"distance_only","km":65,"timing":"fixed"}',
    }
    assert drive_from_google(direct)["manual_km"] == 65


def test_provider_instance_identity_and_private_fields_survive_edit():
    event = google_event(drive(), "Preserve this personal note\n")
    event["extendedProperties"]["private"]["unrelated"] = "keep"
    event.update(etag='"original"', recurringEventId=event["id"], originalStartTime=event["start"])
    first = read_drive("A", {**event, "id": "instance1"})
    second = read_drive("A", {**event, "id": "instance2"})
    assert first["id"] != second["id"] != drive()["id"]
    assert first["id"] != read_drive("B", {**event, "id": "instance1"})["id"]
    patch = event_update({**first, "manual_km": None}, {**event, "id": "instance1"})
    assert patch["id"] == "instance1" and patch["description"].startswith("Preserve this personal note")
    assert patch["extendedProperties"]["private"]["unrelated"] == "keep"
    assert patch["extendedProperties"]["private"]["em_km"] is None
    with pytest.raises(ValueError):
        read_drive("A", {**event, "etag": ""})
