"""Offline EV acceptance replays; archives remain private and are never live inputs."""

from __future__ import annotations

import argparse
import json
from dataclasses import replace
from pathlib import Path
from time import monotonic

from energymanager.domain import Snapshot, encode, json_data
from energymanager.planner import Planner
from energymanager.publication import check_execution_context


def run() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--budget", type=float, default=120)
    args = parser.parse_args()
    archive = json.loads(args.dataset.read_bytes())
    snapshot = Snapshot.from_dict(archive.get("snapshot", archive))
    if archive.get("digest"):
        assert snapshot.digest == archive["digest"]
    snapshot = replace(snapshot, policy=replace(snapshot.policy, planning_budget_seconds=args.budget))
    started = monotonic()
    result = Planner().plan(snapshot)
    elapsed = monotonic() - started
    errors = []
    if result.get("valid"):
        check_execution_context(snapshot, snapshot, result)
    else:
        errors.append(result.get("reason", "No verified result"))
    report = dict(
        scope="fresh V6 request",
        snapshot_digest=snapshot.digest,
        wall_seconds=elapsed,
        budget_seconds=args.budget,
        horizon_hours=sum(i.hours for i in snapshot.intervals),
        errors=errors,
        valid=result["valid"],
        status=result["status"],
        metrics=result.get("summary"),
        stages=result.get("stages", []),
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(encode({"snapshot": json_data(snapshot), "result": result}), encoding="utf-8")
    args.output.with_suffix(".report.json").write_text(encode(report), encoding="utf-8")
    print(json.dumps({key: value for key, value in report.items() if key not in ("stages",)}), flush=True)
    if errors or elapsed > args.budget + 0.5:
        raise SystemExit(1)


if __name__ == "__main__":
    run()
