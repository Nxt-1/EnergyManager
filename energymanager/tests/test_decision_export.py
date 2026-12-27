"""Synthetic rejected-decision diagnostics and exact offline replay exports."""

import hashlib
import json
import sys

import pytest
from aiohttp.test_utils import TestClient, TestServer

from energymanager.__main__ import main
from energymanager.domain import encode
from energymanager.service import Application
from pg_fixture import open_store, alter_evidence
from energymanager.web import create_web
from test_first_slice import tiny


async def test_rejected_decision_lists_failure_and_downloads_complete_replay(tmp_path):
    snapshot = tiny()
    store = open_store(tmp_path / "synthetic")
    result = {"id": "synthetic-rejected", "valid": False, "status": "Time limit reached",
              "reason": "Synthetic first stage timed out", "seconds": 12.0, "summary": {},
              "stages": [{"name": "required_reference", "feasible": False, "seconds": 12.0}]}
    store.record(snapshot, result, "rejected")
    alter_evidence(store, "UPDATE decisions SET at='2026-10-25T01:15:40Z' WHERE id='synthetic-rejected'")
    application = Application(store, snapshot=snapshot)
    async with TestClient(TestServer(create_web(application))) as client:
        rows = await (await client.get("/api/decisions")).json()
        row = next(item for item in rows if item["id"] == result["id"])
        assert row["reason"] == result["reason"]
        assert row["status"] == result["status"]
        assert row["seconds"] == result["seconds"]
        assert "snapshot" not in row and "stages" not in row
        response = await client.get("/api/decisions/synthetic-rejected?download=1")
        assert response.status == 200
        assert response.headers["Content-Disposition"] == (
            'attachment; filename="energymanager-attempt-2026-10-25-021540+0100.json"'
        )
        assert response.headers["Cache-Control"] == "no-store"
        data = json.loads(await response.text())
        assert data == await (await client.get("/api/decisions/synthetic-rejected")).json()
        assert data["result"] == result
        assert data["disposition"] == "rejected"
        assert hashlib.sha256(encode(data["snapshot"]).encode()).hexdigest() == data["digest"]
        assert type(data["snapshot"]["observation"]["quarter_import_kwh"]) is float
        assert (await client.get("/api/decisions/missing?download=1")).status == 404


async def test_19_nonempty_ess_explanation_survives_restart_and_export(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock

    from energymanager.domain import json_data
    from energymanager.v6.archive import unpack
    from energymanager.v6.planning import Outcome
    from test_v6_economics import diagnostic, scenario

    request, search, report = diagnostic(scenario("store"))
    row = next(r for r in report["rows"] if "tariff_shift" in r["purposes"])
    assert row["visible"] and len(row["intervention"].periods) == 2

    # Exercise the post-admission boundary with a real comparison and a synthetic archive identity.
    path = tmp_path / "strategic"
    store = open_store(path)
    snapshot = tiny()
    plan = {"id": "accepted", "format": 6, "request_id": request.identity}
    store.record(snapshot, dict(plan, id="stage", candidate_for=plan["id"]), "adoption_candidate")
    plan["activation"] = {"candidate_id": "stage", "request_id": request.identity}
    store.record(snapshot, plan, "accepted")
    alter_evidence(store, "UPDATE decisions SET at='2026-10-25T00:15:40Z'")
    app = Application(store, snapshot=snapshot)
    app.engine.request = request
    inputs = dict(audit=search.best.audit, scope=search.scope, grants=(), peers=(row["comparison"],))
    app.engine.runtime.latest = Outcome("verified", search.best.candidate, {"diagnostic_inputs": inputs})
    try:
        await app.explain_plan(plan["id"])
        assert app.error is None
        assert app.accepted == plan == store.get("accepted")
    finally:
        store.close()

    reopened = Application(open_store(path), snapshot=snapshot)
    # Keep the saved decision current while exercising the download endpoint.
    monkeypatch.setattr(reopened, "start", AsyncMock())
    async with TestClient(TestServer(create_web(reopened))) as client:
        summary = reopened.store.get("v6.strategic")
        assert summary["plan_id"] == plan["id"] and summary["status"] == "complete"
        assert summary["coverage"] == json_data([(request.start, request.end)])
        visible = next(r for r in summary["rows"] if "tariff_shift" in r["purposes"])
        assert visible["intervention"] == json_data(row["intervention"])
        assert "comparison" not in visible
        candidate = await client.get("/api/decisions/stage?download=1")
        assert 'energymanager-candidate-2026-10-25-021540+0200.json' in candidate.headers["Content-Disposition"]
        assert (await candidate.json())["disposition"] == "adoption_candidate"
        response = await client.get("/api/decisions/accepted?download=1")
        assert 'energymanager-schedule-2026-10-25-021540+0200.json' in response.headers["Content-Disposition"]
        assert response.status == 200
        data = await response.json()
        assert data["result"] == plan
        details = unpack(data["strategic"])
        assert json_data(details["coverage"]) == summary["coverage"]
        assert details["plan"] == report["plan"] and details["key"] == request.digest
        saved = next(r for r in details["rows"] if "tariff_shift" in r["purposes"])
        assert saved["intervention"] == row["intervention"]
        assert saved["comparison"] == row["comparison"]


def test_offline_replay_checks_export_digest_even_when_failed_result_has_no_digest(tmp_path, monkeypatch, capsys):
    payload = {"snapshot": json.loads(encode(tiny())), "digest": "corrupted", "result": {"valid": False}}
    path = tmp_path / "synthetic-export.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["energymanager", "--fixture", str(path), "--solve", str(tmp_path / "result.json")])
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2
    assert "input checksum mismatch" in capsys.readouterr().err


def test_rejected_publication_reason_is_present_in_history_list(tmp_path):
    store = open_store(tmp_path / "synthetic")
    errors = ["Unapproved EV peak SYNTHETIC: 5532 W quarter-hour average exceeds 5490 W allowance"]
    store.record(tiny(), {"id": "synthetic-rebase", "valid": True, "status": "Optimal",
                          "publication_errors": errors}, "rejected")
    assert store.decisions()[0]["reason"] == errors[0]
    store.close()
