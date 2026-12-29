"""Manual and Bosch-feedback captures with per-program profile averages."""

from __future__ import annotations

import asyncio
import math
import re
import unicodedata
from collections import deque
from datetime import datetime
from hashlib import sha256
from statistics import median
from typing import TYPE_CHECKING, Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import aiohttp

from . import washer
from .washer_forecast import WasherRun, load_profile
from .v6.request import quarter
from .domain import instant, encode
from .appliance_average import US_PER_SECOND, average_recordings, microseconds
from .appliance_migration import consolidate_captures
from .bosch import BoschDishwasher, FIELDS
from .store import StorageUnavailable

if TYPE_CHECKING:
    from .service import Application
    from .store import Store

SAMPLE_SECONDS = 5
MAX_GAP_SECONDS = 15
MAX_CAPTURE_SECONDS = 24 * 3600
PROGRAMS = {
    "dishwasher": {"eco": "Eco", "heavy": "Heavy (optional)"},
    "washing_machine": {"whites_60": "Whites 60°C", "darks_40": "Darks 40°C",
                        "darks_30": "Darks 30°C", "coloured_40": "Coloured 40°C"},
}
MAZAK = {"program": 2500.0, "light": 3500.0, "production": 7000.0}


def number(value: Any, name: str, minimum: float, maximum: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number")
    result = float(value)
    if not math.isfinite(result) or not minimum <= result <= maximum:
        raise ValueError(f"{name} must be between {minimum:g} and {maximum:g}")
    return result


def power_reading(state: dict[str, Any]) -> float:
    try:
        power = float(state["state"])
        unit = state["attributes"]["unit_of_measurement"]
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("Power sensor must supply an available numeric W or kW reading") from exc
    if unit not in ("W", "kW"):
        raise ValueError("Power sensor must use W or kW")
    return number(power * (1000 if unit == "kW" else 1), "Power (W)", 0, 100000)


class ApplianceProfiles:
    """Persist armed and Bosch captures. Unarmed washer observations only inform ready alerts."""

    def __init__(self, application: Application) -> None:
        self.app: Application = application
        self.store: Store = application.store
        self.mode = "demo" if application.demo else "configured"
        self.wash: WasherRun | None = None
        self.washer_ready = washer.ReadyMonitor()
        self.key = f"appliance_profiles_{self.mode}"
        self.task: asyncio.Task[None] | None = None
        self.input_changed = asyncio.Event()
        self.input_frames: deque[tuple[datetime, dict[str, dict[str, Any]]]] = deque()
        self.settings: dict[str, Any] = self.store.get(self.key, {
            "revision": 1,
            "machines": {machine: {"entity_id": "", "start_threshold_w": 10.0, "idle_timeout_minutes": 15.0} for machine in PROGRAMS},
            "mazak": dict(MAZAK), "selected": {},
        })
        self.settings = consolidate_captures(self.store, self.mode, self.key, self.settings)
        # A stopped service cannot establish what happened in its absence.
        for row in self._rows("status='recording'"):
            if row["machine"] == "washing_machine":
                self._exclude_washer(row, "Service restarted during recording")
                continue
            row.update(status="review", interrupted=True, error="Service restarted during recording")
            self._save(row)
        for row in self._rows("status='armed'"):
            row.update(idle_seen=False, idle_since=None, last_at=None,
                       error="Service restarted while armed; waiting for idle again")
            self._save(row)

        self.bosch = BoschDishwasher(self)
        self._restore_washers()

    def _restore_washers(self) -> None:
        migration_key = f"{self.key}_washer_endpoints_6112"
        migrated = self.store.get(migration_key, False)
        legacy_saved = False
        estimates: dict[str, list[tuple[dict[str, Any], float]]] = {}
        for row in reversed(self._rows("status IN ('saved','review')")):
            if row["machine"] != "washing_machine":
                continue
            if row["interrupted"]:
                if row["status"] == "review":
                    self._exclude_washer(row, row.get("error") or "Interrupted washer cycle")
                continue
            if row.get("source") == "washer" or row.get("manual_trim"):
                continue
            if row["status"] == "saved":
                if migrated:
                    continue
                legacy_saved = True
            points = self.detail(row["id"])["points"]
            state: dict[str, float] = {}
            for point in points:
                if washer.observe(state, point["seconds"], point["power_w"], 0):
                    break
            if row["status"] == "review":
                row.update(source="washer", washer_state=state)
                self._complete_washer(row, points=points)
            elif "drop" in state:
                evidence = washer.detect(points, state, 0, None, MAX_GAP_SECONDS)
                if "end_seconds" in evidence:
                    self._save_washer_endpoint(row, evidence, points)
                elif evidence.get("awaiting_delay"):
                    estimates.setdefault(row["entity_id"], []).append((row, state["drop"]))

        # Resolve estimates only after all confirmed transitions, including pending reviews, are saved.
        if estimates:
            saved = self._rows("status='saved'")
            for entity, pending in estimates.items():
                delay = self._washer_delay(saved, entity)
                if delay is None:
                    continue
                for row, spin in pending:
                    self._save_washer_endpoint(row, washer.estimate(spin, delay), self.detail(row["id"])["points"])
        if legacy_saved:
            # Successful edits already have source=washer on retry. Leave unmatched selections intact.
            self.store.put(migration_key, True)
        self._update_estimates()

    def _save_washer_endpoint(self, row: dict[str, Any], evidence: dict[str, Any],
                              points: list[dict[str, Any]]) -> None:
        first = row["status"] == "excluded"
        start = 0 if first else row["summary"]["start_seconds"]
        end = evidence["end_seconds"]
        if not points or not start < end <= points[-1]["seconds"]:
            return
        summary = self._summary(points, start, end)
        if not summary["complete"]:
            return
        row.update(source="washer", status="saved", summary=summary, saved_at=self.app.now().isoformat(),
                   error=None, suggested_end_seconds=end, detection=evidence)
        self._save(row, select=first, edit=not first)

    def _washer_delay(self, rows: list[dict[str, Any]], entity: str) -> float | None:
        delays = []
        for row in rows:
            if (row["machine"] != "washing_machine" or row["entity_id"] != entity
                    or row["interrupted"] or row.get("manual_trim") or row["status"] != "saved"
                    or row["id"] not in self.members(f"washing_machine/{row['program']}")):
                continue
            evidence = row.get("detection", {})
            if evidence.get("confidence") == "high":
                delays.append(evidence["end_seconds"] - evidence["spin_seconds"])
        return median(delays) if delays else None

    def _update_estimates(self) -> None:
        """Retry safely after restart. Never reselect an existing contributor or change a manual trim."""
        rows = self._rows("status IN ('saved','excluded')")
        delays: dict[str, float | None] = {}
        for row in rows:
            evidence = row.get("detection", {})
            if (row.get("source") != "washer" or row["interrupted"] or row.get("manual_trim")
                    or not (evidence.get("awaiting_delay") or evidence.get("confidence") == "fallback")):
                continue
            if row["status"] == "saved" and row["id"] not in self.members(f"washing_machine/{row['program']}"):
                continue
            entity = row["entity_id"]
            if entity not in delays:
                delays[entity] = self._washer_delay(rows, entity)
            delay = delays[entity]
            if delay is None or evidence.get("end_seconds") == evidence["spin_seconds"] + delay:
                continue
            self._save_washer_endpoint(row, washer.estimate(evidence["spin_seconds"], delay),
                                       self.detail(row["id"])["points"])

    def _exclude_washer(self, row: dict[str, Any], reason: str,
                        sample: tuple[float, float | None, str | None] | None = None) -> None:
        row.pop("washer_state", None)
        row.update(source="washer", status="excluded", error=reason, interrupted=True,
                   interruption_reason=reason)
        self._save(row, edit=True, sample=sample)

    def _complete_washer(self, row: dict[str, Any],
                         sample: tuple[float, float | None, str | None] | None = None,
                         points: list[dict[str, Any]] | None = None) -> None:
        state = row.pop("washer_state", {})
        row["finished_at"] = row.get("finished_at") or row["last_at"]
        if row["interrupted"] or "drop" not in state:
            self._exclude_washer(row, row.get("interruption_reason") or "No sustained final spin observed", sample)
            return
        if points is None:
            points = self.detail(row["id"])["points"]
        if sample:
            seconds = (microseconds(sample[0]) - microseconds(instant(row["started_at"]).timestamp())) / US_PER_SECOND
            points.append({"seconds": seconds, "power_w": sample[1], "error": sample[2]})
        delay = self._washer_delay(self._rows("status='saved'"), row["entity_id"])
        evidence = washer.detect(points, state, row.get("background_w", 0), delay, MAX_GAP_SECONDS)
        row.update(detection=evidence, status="excluded", error=evidence["reason"])
        if "end_seconds" in evidence:
            end = evidence["end_seconds"]
            summary = self._summary(points, 0, end)
            if summary["complete"]:
                row.update(status="saved", summary=summary, saved_at=self.app.now().isoformat(),
                           suggested_end_seconds=end, error=None)
            else:
                row["error"] = "Missing measurements through laundry readiness"
        saved = row["status"] == "saved"
        self._save(row, sample=sample, select=saved, edit=not saved)
        if saved and evidence["confidence"] == "high":
            self._update_estimates()

    def programs(self) -> dict[str, dict[str, str]]:
        return {
            **PROGRAMS,
            "washing_machine": {**PROGRAMS["washing_machine"],
                                **self.settings.get("manual_programs", {}).get("washing_machine", {})},
            "dishwasher": {**PROGRAMS["dishwasher"], **self.settings.get("bosch_programs", {})},
        }

    def save_program(self, body: dict[str, Any], *, create: bool) -> dict[str, Any]:
        """Edit washing-machine display metadata; identities and capture evidence stay stable."""
        if type(body.get("revision")) is not int or body["revision"] != self.settings["revision"]:
            raise ValueError("Profiles changed in another view; reload before saving")
        if body.get("machine") != "washing_machine":
            raise ValueError("Only washing-machine programs can be created or renamed manually")
        raw = body.get("name")
        if not isinstance(raw, str):
            raise ValueError("Supply a program name")
        name = " ".join(unicodedata.normalize("NFKC", raw).split())
        if not name or len(name) > 80 or not name.isprintable():
            raise ValueError("Program name must contain 1 to 80 printable characters")
        programs = self.programs()["washing_machine"]
        identity = "program_"+uuid4().hex if create else body.get("program")
        if not isinstance(identity, str) or (not create and identity not in programs):
            raise ValueError("Choose an existing washing-machine program")
        duplicate = any(
            key != identity and " ".join(unicodedata.normalize("NFKC", label).split()).casefold() == name.casefold()
            for key, label in programs.items())
        if duplicate:
            raise ValueError("A washing-machine program with that name already exists")
        catalogue = {**programs, identity: name}
        self._persist_settings({**self.settings, "manual_programs": {
            **self.settings.get("manual_programs", {}), "washing_machine": catalogue}})
        return {"program": {"id": identity, "name": name}, "library": self.library()}

    def start(self) -> None:
        self.task = asyncio.create_task(self._loop())

    async def close(self) -> None:
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        for row in self._rows("status='recording'"):
            if row["machine"] == "washing_machine":
                self._exclude_washer(row, "Service stopped during recording")
                continue
            row.update(status="review", interrupted=True, error="Service stopped during recording")
            self._save(row)

    def _rows(self, where: str = "TRUE", parameters: tuple[Any, ...] = (), limit: int = 1000000) -> list[dict[str, Any]]:
        return self.store.recordings(self.mode, where, parameters, limit)

    def _save(self, recording: dict[str, Any], *, select: bool = False, edit: bool = False,
              sample: tuple[float, float | None, str | None] | None = None) -> None:
        settings = None
        if select:
            key = f"{recording['machine']}/{recording['program']}"
            members = self._include_recording(key, recording)
            settings = {**self.settings, "revision": self.settings["revision"] + 1,
                        "selected": {**self.settings["selected"], key: recording["id"]},
                        "members": {**self.settings.get("members", {}), key: members}}
        if edit:
            settings = {**self.settings, "revision": self.settings["revision"] + 1}
        self.store.save_recording(self.mode, recording, (self.key, settings) if settings is not None else None, sample)
        if recording["machine"] == "washing_machine":
            if recording["status"] == "recording" and sample:
                if self.wash is None:
                    members = self.members(f"washing_machine/{recording['program']}")
                    self.wash = WasherRun(recording, members)
                self.wash.observe(sample[0], sample[1], recording.get("washer_state", {}).get("drop"))
            elif self.wash and self.wash.identity == recording["id"] and recording["status"] != "recording":
                self.wash = None
        if settings is not None:
            self.settings = settings

    def _persist_settings(self, values: dict[str, Any]) -> None:
        settings = {**values, "revision": self.settings["revision"] + 1}
        self.store.put(self.key, settings)
        self.settings = settings

    def library(self) -> dict[str, Any]:
        membership = {key: self.members(key) for key in self.settings["selected"]}
        selected = {key: self.profile_summary(key, identities) for key, identities in membership.items()}
        included = {identity for identities in membership.values() for identity in identities}
        sampler_error = None
        if self.task and self.task.done() and not self.task.cancelled() and self.task.exception():
            sampler_error = f"Recorder stopped: {self.task.exception()}"
        return {"mode": self.mode, "programs": self.programs(), **self.settings, "profiles": selected, "bosch": self.bosch.state(),
                "sampler_error": sampler_error,
                "managed": self.app.appliance_runs.view() if hasattr(self.app,"appliance_runs") else None,
                "now": self.app.now().isoformat(), "timezone": getattr(getattr(self.app,"policy",None),"timezone","Europe/Brussels"),
                "members": membership,
                "recordings": [{**row, "included": row["id"] in included}
                               for row in self._rows("status != 'discarded'")],
                "sample_seconds": SAMPLE_SECONDS, "maximum_gap_seconds": MAX_GAP_SECONDS}

    def members(self, key: str) -> list[str]:
        """An older single selection remains its sole contributor until explicitly changed."""
        values = self.settings.get("members", {}).get(key)
        if values is None:
            identity = self.settings["selected"].get(key)
            return [identity] if identity else []
        return list(values)

    def _include_recording(self, key: str, recording: dict[str, Any]) -> list[str]:
        """Include each physical capture once."""
        capture = recording.get("capture_id", recording["id"])
        members: list[str] = []
        replaced = False
        for identity in self.members(key):
            previous = self.get(identity)
            if previous.get("capture_id", identity) == capture:
                if not replaced:
                    members.append(recording["id"])
                    replaced = True
            else:
                members.append(identity)
        if not replaced:
            members.append(recording["id"])
        return members

    def profile_summary(self, key: str, identities: list[str]) -> dict[str, Any]:
        recordings = [self.get(identity) for identity in identities]
        summaries = [row["summary"] for row in recordings]
        duration = max(row["duration_seconds"] for row in summaries)
        energy = math.fsum(row["energy_kwh"] for row in summaries) / len(summaries)
        machine, program = key.split("/", 1)
        return {"id": self.settings["selected"][key], "machine": machine, "program": program,
                "averaged": True, "recording_ids": identities, "recording_count": len(identities),
                "selection_signature": sha256(encode([(row["id"], row["summary"], row.get("saved_at"))
                                                    for row in recordings]).encode()).hexdigest(),
                "summary": {"start_seconds": 0, "end_seconds": duration, "duration_seconds": duration,
                            "mean_duration_seconds": math.fsum(row["duration_seconds"] for row in summaries) / len(summaries),
                            "energy_kwh": energy, "average_w": energy * 3600000 / duration,
                            "complete": True, "peak_w": None}}

    async def profile_detail(self, machine: str, program: str) -> dict[str, Any]:
        key = f"{machine}/{program}"
        identities = self.members(key)
        if not identities:
            if machine == "washing_machine" or self.bosch.enabled:
                raise ValueError("No recordings are included in this profile")
            raise ValueError("No reviewed recordings are included in this profile")
        revision = self.settings["revision"]
        # Read large curves on a separate connection outside the control loop.
        detail = await asyncio.to_thread(average_recordings, self.store, self.mode,
                                         machine, program, identities)
        if revision != self.settings["revision"]:
            raise ValueError("Profiles changed while loading; inspect the profile again")
        return {**self.profile_summary(key, identities), **detail, "revision": revision,
                "maximum_gap_seconds": MAX_CAPTURE_SECONDS}

    def configure(self, body: dict[str, Any]) -> dict[str, Any]:
        if type(body.get("revision")) is not int or body["revision"] != self.settings["revision"]:
            raise ValueError("Profiles changed in another view; reload before saving")
        settings = {**self.settings, "machines": dict(self.settings["machines"])}
        if body.get("machine") == "mazak":
            values = body.get("powers_w")
            if not isinstance(values, dict) or set(values) != set(MAZAK):
                raise ValueError("Supply all three Mazak average powers")
            powers = {key: number(value, key + " W", 0, 100000) for key, value in values.items()}
            settings["mazak"] = powers
        else:
            machine = body.get("machine")
            if machine not in PROGRAMS:
                raise ValueError("Unknown appliance")
            if any(row["machine"] == machine for row in self._rows("status IN ('armed','recording')")):
                raise ValueError("Finish or cancel this machine's recording before changing its sensor")
            entity = str(body.get("entity_id", "")).strip()
            if entity and not re.fullmatch(r"sensor\.[a-z0-9_]+", entity):
                raise ValueError("Select a power sensor entity, or leave it empty")
            if entity and any(key != machine and value["entity_id"] == entity
                              for key, value in self.settings["machines"].items()):
                raise ValueError("Each machine needs its own dedicated power sensor")
            sensor = {**settings["machines"][machine], "entity_id": entity}
            if machine != "dishwasher" or not self.bosch.enabled:
                sensor["start_threshold_w"] = number(body.get("start_threshold_w"), "Start threshold W", 0.1, 100000)
                sensor["idle_timeout_minutes"] = number(body.get("idle_timeout_minutes"), "Idle timeout minutes", 1, 120)
            settings["machines"][machine] = sensor
        changed_washer = settings["machines"]["washing_machine"] != self.settings["machines"]["washing_machine"]
        self._persist_settings(settings)
        if changed_washer:
            self.washer_ready = washer.ReadyMonitor()
        return self.library()

    def configure_bosch(self, body: dict[str, Any]) -> dict[str, Any]:
        if type(body.get("revision")) is not int or body["revision"] != self.settings["revision"]:
            raise ValueError("Profiles changed in another view; reload before saving")
        if any(row["machine"] == "dishwasher" for row in self._rows("status IN ('armed','recording')")):
            raise ValueError("Finish this dishwasher recording before changing Bosch mappings")
        values = body.get("entities")
        if not isinstance(values, dict) or set(values) != set(FIELDS):
            raise ValueError("Supply every Bosch mapping, leaving unavailable optional entities blank")
        entities: dict[str, str] = {}
        for key, (_, domains) in FIELDS.items():
            entity = values[key]
            if not isinstance(entity, str) or (entity and (not re.fullmatch(r"[a-z_]+\.[a-z0-9_]+", entity)
                                                          or entity.split(".")[0] not in domains)):
                raise ValueError(f"Invalid Bosch {key} entity")
            entities[key] = entity
        mapped = [entity for entity in entities.values() if entity]
        if len(mapped) != len(set(mapped)):
            raise ValueError("Bosch controls/readings must use distinct entities; selected and active program are different controls")
        self._persist_settings({**self.settings, "bosch": entities})
        self.bosch.readings, self.bosch.at, self.bosch.previous = {}, None, None
        self.bosch.seen_run = False
        return self.library()

    def begin_automatic(self, program: str, observed_start: bool, *, at: datetime | None = None) -> str:
        recording = self._arm({"machine": "dishwasher", "program": program,
                               "notes": "Automatic Bosch capture"}, automatic=True)
        modifiers = {key: self.bosch.value(key) for key in ("extra_dry", "half_load", "vario_speed")}
        started_at = (at or self.app.now()).isoformat()
        recording.update(status="recording", source="bosch", started_at=started_at, armed_at=started_at,
                         modifiers=modifiers, start_observed=observed_start, interrupted=not observed_start,
                         error=None if observed_start else "Cycle already running when observation began; start not observed")
        self._save(recording)
        return recording["id"]

    def interrupt(self, identity: str, reason: str) -> None:
        rows = self._rows("id=%s", (identity,))
        if rows and rows[0]["status"] == "recording":
            recording = rows[0]
            recording.update(interrupted=True, interruption_reason=reason)
            self._save(recording)

    def end_automatic(self, identity: str, at: datetime, reason: str | None) -> None:
        rows = self._rows("id=%s", (identity,))
        if not rows or rows[0]["status"] != "recording":
            return
        recording = rows[0]
        recording.update(status="review", finished_at=at.isoformat())
        if not reason and not recording["interrupted"]:
            # Only the full interval from observed Run to Finished can enter the average.
            if recording["sample_count"] >= 2 and recording["last_at"] == recording["finished_at"]:
                summary = self.preview(identity, {})
                if summary["complete"] and not recording["invalid_samples"]:
                    recording.update(status="saved", summary=summary, saved_at=self.app.now().isoformat())
                    self._save(recording, select=True)
                    return
            reason = "Dishwasher recording has missing measurements. Excluded from the average."
        if reason:
            recording.update(interrupted=True, interruption_reason=reason, error=reason)
        self._save(recording)

    def delete(self, identity: str, body: dict[str, Any]) -> None:
        """Permanently remove exactly one recording and its membership, in one transaction."""
        identity = self.get(identity)["id"]
        if body.get("confirmed") is not True:
            raise ValueError("Confirm permanent deletion of the recording and all its samples")
        if type(body.get("revision")) is not int or body["revision"] != self.settings["revision"]:
            raise ValueError("Profiles changed in another view; reload before deleting")
        selected = dict(self.settings["selected"])
        membership = dict(self.settings.get("members", {}))
        for key in set(selected) | set(membership):
            members = [item for item in self.members(key) if item != identity]
            membership[key] = members
            if selected.get(key) == identity:
                if members:
                    selected[key] = members[-1]
                else:
                    selected.pop(key)
        settings = {**self.settings, "revision": self.settings["revision"] + 1,
                    "selected": selected, "members": membership,
                    "recording_aliases": {old: target for old, target in self.settings.get("recording_aliases", {}).items()
                                          if target != identity}}
        self.store.delete_recording(identity, self.mode, (self.key, settings))
        if self.wash and self.wash.identity == identity:
            self.wash = None
        self.settings = settings

    def get(self, identity: str) -> dict[str, Any]:
        identity = self.settings.get("recording_aliases", {}).get(identity, identity)
        rows = self._rows("id=%s", (identity,))
        if not rows:
            raise ValueError("Unknown recording")
        return rows[0]

    def arm(self, body: dict[str, Any]) -> dict[str, Any]:
        return self._arm(body)

    def _arm(self, body: dict[str, Any], *, automatic: bool = False) -> dict[str, Any]:
        machine, program = body.get("machine"), body.get("program")
        if machine not in self.programs() or program not in self.programs()[machine]:
            raise ValueError("Choose a supported appliance program")
        if self.app.demo or self.app.ha is None:
            raise ValueError("Select configured mode and a Home Assistant power sensor to record")
        if machine == "dishwasher" and self.bosch.enabled and not automatic:
            raise ValueError("Bosch captures actual runs automatically; no per-cycle arming is needed")
        settings = self.settings["machines"][machine]
        if not settings["entity_id"]:
            raise ValueError("Map this machine's power sensor first")
        if any(row["machine"] == machine for row in self._rows("status IN ('armed','recording')")):
            raise ValueError("A recording is already scheduled or running for this machine")
        notes = str(body.get("notes", "")).strip()
        if len(notes) > 500:
            raise ValueError("Recording notes must be at most 500 characters")
        recording = {"id": uuid4().hex, "machine": machine, "program": program,
                     "notes": notes, "entity_id": settings["entity_id"],
                     "start_threshold_w": settings["start_threshold_w"],
                     "idle_timeout_minutes": settings["idle_timeout_minutes"], "idle_since": None,
                     "suggested_end_seconds": None, "status": "armed",
                     "armed_at": self.app.now().isoformat(), "started_at": None, "last_at": None,
                     "idle_seen": False, "interrupted": False, "error": None,
                     "sample_count": 0, "invalid_samples": 0, "last_power_w": None}
        if machine == "washing_machine":
            recording["source"] = "washer"
        self._save(recording)
        return recording

    def ingest(self, identity: str, at: datetime, power_w: float | None, error: str | None = None) -> None:
        """Persist one read, including explicit failures; repeated HA states remain valid."""
        rows = self._rows("id=%s", (identity,))
        if not rows:
            return  # A deletion during an HA read cannot resurrect samples.
        recording = rows[0]
        if recording["status"] not in ("armed", "recording"):
            return  # An in-flight read must not resurrect a finished or discarded recording.
        if at.tzinfo is None:
            raise ValueError("Recording times must be timezone-aware")
        if power_w is not None:
            power_w = number(power_w, "Power W", 0, 100000)
        if recording["last_at"] and at <= instant(recording["last_at"]):
            return
        if at < instant(recording["armed_at"]):
            return
        previous_at = instant(recording["last_at"]) if recording["last_at"] else None
        if previous_at and (at - previous_at).total_seconds() > MAX_GAP_SECONDS:
            recording["idle_since"] = None
            if recording["status"] == "armed":
                recording["idle_seen"] = False
        if error and recording["machine"] == "washing_machine":
            power_w = None
        if power_w is None and recording["status"] == "armed":
            recording["idle_seen"] = False
        recording.update(last_at=at.isoformat(), last_power_w=power_w, error=error)
        if (at - instant(recording["armed_at"])).total_seconds() >= MAX_CAPTURE_SECONDS:
            if recording["machine"] == "washing_machine" and recording["started_at"]:
                self._exclude_washer(recording, "24-hour recording limit reached")
                return
            recording.update(status="review" if recording["started_at"] else "cancelled",
                             interrupted=True, error="24-hour recording limit reached")
            self._save(recording)
            return
        if recording["status"] == "armed":
            if power_w is not None and power_w <= recording["start_threshold_w"]:
                recording["idle_seen"] = True
                if recording["machine"] == "washing_machine":
                    recording.update(source="washer", background_w=power_w)
            elif power_w is not None and recording["idle_seen"]:
                recording.update(status="recording", started_at=at.isoformat())
        sample = None
        if recording["status"] == "recording":
            sample = (at.timestamp(), power_w, error)
            recording["sample_count"] += 1
            recording["invalid_samples"] += int(power_w is None)
            if recording.get("source") == "bosch":
                self._save(recording, sample=sample)
                return  # Bosch completion is feedback-driven, including quiet drying phases.
            if recording.get("source") == "washer":
                elapsed = (at - instant(recording["started_at"])).total_seconds()
                state = recording.setdefault("washer_state", {})
                if washer.observe(state, elapsed, power_w, recording["background_w"]):
                    self._complete_washer(recording, sample)
                    return
            if power_w is None or power_w > recording["start_threshold_w"]:
                recording["idle_since"] = None
            else:
                recording["idle_since"] = recording["idle_since"] or at.isoformat()
                idle_since = instant(recording["idle_since"])
                idle_seconds = (at - idle_since).total_seconds()
                timeout = recording["idle_timeout_minutes"] * 60
                if recording.get("source") == "washer":
                    if "drop" not in state and idle_seconds >= max(timeout, washer.MIN_TAIL_SECONDS):
                        recording["finished_at"] = at.isoformat()
                        self._exclude_washer(recording, "No sustained final spin observed or possible dryer overlap", sample)
                        return
                elif idle_seconds >= timeout:
                    recording.update(status="review", finished_at=at.isoformat(),
                                     suggested_end_seconds=(idle_since - instant(recording["started_at"])).total_seconds())
        self._save(recording, sample=sample)

    def finish(self, identity: str) -> dict[str, Any]:
        recording = self.get(identity)
        if recording["status"] != "recording":
            raise ValueError("Only a running recording can be finished")
        if recording.get("source") == "washer":
            recording["finished_at"] = self.app.now().isoformat()
            self._exclude_washer(recording, "Washer recording stopped manually")
            return self.detail(identity)
        recording.update(status="review", finished_at=self.app.now().isoformat())
        if recording.get("source") == "bosch":
            recording.update(interrupted=True, interruption_reason="Recording stopped before Bosch finished feedback")
        self._save(recording)
        return self.detail(identity)

    def discard(self, identity: str) -> None:
        recording = self.get(identity)
        if recording["status"] in ("saved", "excluded"):
            raise ValueError("Saved profile evidence is retained; select another recording to replace it")
        recording["status"] = "discarded"
        self._save(recording)

    def detail(self, identity: str) -> dict[str, Any]:
        recording = self.get(identity)
        identity = recording["id"]
        samples = self.store.recording_samples(identity)
        origin = microseconds(instant(recording["started_at"]).timestamp()) if recording["started_at"] else 0
        points = [{"seconds": (microseconds(at) - origin) / US_PER_SECOND, "power_w": power, "error": error}
                  for at, power, error in samples]
        return {**recording, "points": points}

    def preview(self, identity: str, body: dict[str, Any]) -> dict[str, Any]:
        recording = self.detail(identity)
        points = recording["points"]
        if len(points) < 2:
            raise ValueError("At least two measured samples are needed")
        maximum = points[-1]["seconds"]
        start = number(body.get("start_seconds", 0), "Trim start seconds", 0, maximum)
        suggested_end = recording.get("suggested_end_seconds")
        end = number(body.get("end_seconds", suggested_end if suggested_end is not None else maximum), "Trim end seconds", 0, maximum)
        return self._summary(points, start, end)

    @staticmethod
    def _summary(points: list[dict[str, Any]], start: float, end: float) -> dict[str, Any]:
        first, last = microseconds(start), microseconds(end)
        if last <= first:
            raise ValueError("Trim end must be after trim start")
        energy, covered = 0.0, 0
        peak: float | None = None
        for left, right in zip(points, points[1:]):
            left_us, right_us = microseconds(left["seconds"]), microseconds(right["seconds"])
            overlap = min(last, right_us) - max(first, left_us)
            if overlap <= 0:
                continue
            if (left["power_w"] is not None and right["power_w"] is not None
                    and right_us - left_us <= MAX_GAP_SECONDS * US_PER_SECOND):
                energy += overlap * left["power_w"]
                covered += overlap
                peak = max(peak or 0, left["power_w"])
        duration = last - first
        complete = abs(covered - duration) < 1_000
        return {"start_seconds": first / US_PER_SECOND, "end_seconds": last / US_PER_SECOND,
                "duration_seconds": duration / US_PER_SECOND, "covered_seconds": covered / US_PER_SECOND,
                "complete": complete, "energy_kwh": energy / (3_600_000 * US_PER_SECOND),
                "average_w": energy / covered if covered else None,
                "peak_w": peak}

    def _review_summary(self, recording: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
        if body.get("reviewed") is not True:
            raise ValueError("Confirm that the selection contains a complete cycle")
        if type(body.get("revision")) is not int or body["revision"] != self.settings["revision"]:
            raise ValueError("Profiles changed in another view; reload before saving")
        summary = self.preview(recording["id"], body)
        if not summary["complete"]:
            raise ValueError("Some readings are missing. Trim gaps from the ends or record the cycle again.")
        if recording["interrupted"]:
            raise ValueError("Recording was interrupted; record a complete cycle before selecting a profile")
        return summary

    def accept(self, identity: str, body: dict[str, Any]) -> dict[str, Any]:
        recording = self.get(identity)
        if recording["status"] != "review":
            raise ValueError("Finish and review this recording before saving it")
        summary = self._review_summary(recording, body)
        recording.update(status="saved", summary=summary, saved_at=self.app.now().isoformat())
        self._save(recording, select=True)
        return recording

    def revise(self, identity: str, body: dict[str, Any]) -> dict[str, Any]:
        """Update the reviewed selection atomically, retaining identity, raw samples and inclusion."""
        recording = self.get(identity)
        if recording["status"] != "saved":
            raise ValueError("Only saved recordings can have a revised trim")
        summary = self._review_summary(recording, body)
        if recording["machine"] == "washing_machine":
            recording["manual_trim"] = True
        recording.update(summary=summary, saved_at=self.app.now().isoformat())
        self._save(recording, edit=True)
        return recording

    def select(self, identity: str, body: dict[str, Any]) -> None:
        recording = self.get(identity)
        identity = recording["id"]
        if recording["status"] != "saved":
            raise ValueError("Only reviewed saved recordings can be selected")
        if type(body.get("revision")) is not int or body["revision"] != self.settings["revision"]:
            raise ValueError("Profiles changed in another view; reload before selecting")
        key = f"{recording['machine']}/{recording['program']}"
        included = body.get("included", True)
        if type(included) is not bool:
            raise ValueError("Profile inclusion must be true or false")
        members = self.members(key)
        if included:
            members = self._include_recording(key, recording)
        if not included and identity in members:
            members.remove(identity)
        selected = dict(self.settings["selected"])
        if members:
            selected[key] = identity if included else members[-1]
        else:
            selected.pop(key, None)
        settings = {**self.settings, "selected": selected,
                    "members": {**self.settings.get("members", {}), key: members}}
        self._persist_settings(settings)

    def push_inputs(self, at: datetime, rows: dict[str, dict[str, Any]]) -> None:
        if len(self.input_frames) >= 256:
            gap_at = self.input_frames[0][0]
            self.input_frames.clear()
            self.input_frames.append((gap_at, {}))
        self.input_frames.append((at, rows))
        self.input_changed.set()

    async def prepare_wash(self) -> None:
        run = self.wash
        if not run or not run.valid or not run.members or run.profile:
            return
        try:
            zone = ZoneInfo(getattr(getattr(self.app, "policy", None), "timezone", "Europe/Brussels"))
            first = (quarter(run.start, zone) - run.start).total_seconds()
            run.profile = await asyncio.to_thread(load_profile, self.store, self.mode, run.program, run.members, first)
        except (ValueError, TimeoutError, StorageUnavailable) as exc:
            run.valid = False
            self.store.event("washer_forecast_unavailable", {"id": run.identity, "reason": str(exc)})

    async def _sample(self, recording: dict[str, Any] | None, at: datetime | None = None,
                      rows: dict[str, dict[str, Any]] | None = None) -> None:
        """Read one mapped meter. The washer is also sampled without an armed recording."""
        if self.app.demo or self.app.ha is None:
            return
        settings = self.settings["machines"]["washing_machine"]
        entity = recording["entity_id"] if recording else settings["entity_id"]
        try:
            reading = rows.get(entity, {}) if rows is not None else await self.app.ha.current_state(entity)
            power, error = power_reading(reading), None
        except (aiohttp.ClientError, TimeoutError, ValueError, RuntimeError) as exc:
            power, error = None, f"Power read failed: {type(exc).__name__}: {str(exc)[:160]}"
        at = at or self.app.now()
        if recording:
            self.ingest(recording["id"], at, power, error)
        if entity != settings["entity_id"] or settings != self.settings["machines"]["washing_machine"]:
            return
        start = self.washer_ready.sample(
            at.timestamp(), power, settings, max_gap=MAX_GAP_SECONDS, max_duration=MAX_CAPTURE_SECONDS,
            learned_delay=lambda: self._washer_delay(self._rows("status='saved'"), entity),
        )
        if start is not None:
            self.app.notifications.enqueue(f"washer-ready:{entity}:{start}", {
                "kind": "washer_ready", "message": "The washing machine is done. Your laundry is ready to unload."
            })
        if recording:
            await self.prepare_wash()

    async def capture_frame(self, at: datetime, rows: dict[str, dict[str, Any]] | None = None) -> None:
        recordings = self._rows("status IN ('armed','recording')")
        samples = [self._sample(row, at, rows) for row in recordings if row.get("source") != "bosch"]
        # Use the same meter sample for alerts whether or not a program was armed.
        if self.settings["machines"]["washing_machine"]["entity_id"] and not any(
                row["machine"] == "washing_machine" for row in recordings):
            samples.append(self._sample(None, at, rows))
        await asyncio.gather(self.bosch.poll(at, rows), *samples)

    async def _loop(self) -> None:
        while True:
            self.input_changed.clear()
            try:
                if self.input_frames:
                    for _ in range(len(self.input_frames)):
                        if not self.input_frames:
                            break
                        await self.capture_frame(*self.input_frames.popleft())
                else:
                    await self.capture_frame(self.app.now())
            except StorageUnavailable as exc:
                self.app.error = str(exc)
            try:
                await asyncio.wait_for(self.input_changed.wait(), SAMPLE_SECONDS)
            except TimeoutError:
                pass
