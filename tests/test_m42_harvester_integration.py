"""配额自治推进的 API、定时调度与知识回流集成判据。"""
import asyncio
import sqlite3
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import proactive_scheduler
from app.backend.quota_command_api import register_quota_command_routes
from core import harvester_planner, paths, quota_harvester, quota_knowledge, scheduled_tasks

BASE = "/api/quota-center"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("RA_QUOTA_WORK_DIR", str(tmp_path / "quota"))
    app = FastAPI()
    register_quota_command_routes(app)
    with TestClient(app) as browser:
        yield browser


@pytest.mark.parametrize("transport", ["http_anthropic", "http_openai"])
def test_profile_crud(client, transport):
    url = BASE + "/harvester/profiles/custom"
    response = client.put(url, json=dict(transport=transport, base_url="https://example.com/v1",
                                        api_key_source="env", api_key_env="HARVEST_KEY"))
    assert response.status_code == 200
    assert response.json()["profile"]["transport"] == transport
    status = client.get(BASE + "/harvester/status")
    assert status.status_code == 200
    assert status.json()["status"] == "ok"
    assert client.delete(url).status_code == 200
    assert client.delete(url).status_code == 404
    assert client.delete(BASE + "/harvester/profiles/minimax_code").status_code == 422


@pytest.mark.parametrize("fields", [dict(api_key="secret"), dict(workers=True), dict(workers=13),
    dict(window_seconds=299), dict(max_units_per_run=201), dict(enabled=1), dict(name=None),
    dict(transport="unknown"), dict(user_reserve_pct=101), dict(max_tokens_per_window=0)])
def test_profile_rejects_invalid_fields(client, fields):
    assert client.put(BASE + "/harvester/profiles/custom", json=fields).status_code == 422


@pytest.mark.parametrize("frozen", [False, True])
@pytest.mark.parametrize("action", ["preview_plan", "run_once", "start", "stop"])
def test_control(client, monkeypatch, frozen, action):
    monkeypatch.setattr(paths, "is_frozen", lambda: frozen)
    manager = Mock()
    manager.start_once_async.return_value = dict(started=True)
    manager.start_continuous.return_value = dict(started=True)
    manager.stop.return_value = True
    monkeypatch.setattr(quota_harvester, "get_manager", lambda: manager)
    preview = Mock(return_value=dict(plan=[]))
    monkeypatch.setattr(quota_harvester, "run_harvest_once", preview)
    payload = dict(action=action, profile_id="minimax_code", work_mode="explore_only",
                   max_units=3, allow_explore=False)
    response = client.post(BASE + "/harvester/control", json=payload)
    assert response.status_code == 200
    assert response.json()["action"] == action
    if action == "preview_plan":
        preview.assert_called_once_with("minimax_code", work_mode="explore_only", max_units=3,
                                        allow_explore=False, dry_run=True)
    elif action == "run_once":
        manager.start_once_async.assert_called_once_with("minimax_code", work_mode="explore_only",
            max_units=3, allow_explore=False, respect_pacing=False)
    elif action == "start":
        manager.start_continuous.assert_called_once_with("minimax_code", work_mode="explore_only")
    else:
        manager.stop.assert_called_once_with("minimax_code")
        assert response.json()["stopped"] is True


@pytest.mark.parametrize(("error", "code"), [(KeyError("missing"), 404), (ValueError("invalid"), 422)])
def test_control_errors(client, monkeypatch, error, code):
    monkeypatch.setattr(quota_harvester, "run_harvest_once", Mock(side_effect=error))
    assert client.post(BASE + "/harvester/control", json=dict(action="preview_plan")).status_code == code


@pytest.mark.parametrize("verdict", ["rejected", "accepted", "deferred"])
def test_proposal_graveyard(client, verdict):
    proposal = client.post(BASE + "/proposals", json=dict(title="新的研究方向", summary="验证方案",
        source_pool="minimax_5h")).json()["proposal"]
    response = client.patch(BASE + "/proposals/" + proposal["id"],
        json=dict(status=verdict, decision_note="用户裁决", promote_to_task=False))
    assert response.status_code == 200
    entries = client.get(BASE + "/harvester/graveyard").json()["entries"]
    assert len(entries) == 1
    assert entries[0]["title"] == proposal["title"]
    assert entries[0]["verdict"] == verdict
    assert entries[0]["reason"] == "用户裁决"
    assert client.post(BASE + "/harvester/graveyard/clear").json()["cleared"] == 1
    assert harvester_planner.load_graveyard() == []


@pytest.mark.parametrize("params", [dict(profile_id="../x"), dict(profile_id=""), dict(profile_id="A"),
    dict(profile_id="a" * 49), dict(work_mode="bad"), dict(max_units=True), dict(max_units=201),
    dict(max_units=0), dict(allow_explore=1)])
def test_schedule_validation(params):
    with pytest.raises(ValueError):
        scheduled_tasks.validate_action_params("harvest_provider_quota", params)


@pytest.mark.parametrize(("result", "expected"), [(dict(started=True), "ok"),
    (dict(started=False, reason="already_running"), "skipped"), (KeyError("missing"), "error")])
def test_schedule_execution(tmp_path, monkeypatch, result, expected):
    preset = next(p for p in scheduled_tasks.SCHEDULE_PRESETS if p["id"] == "quota_harvest_rolling")
    assert preset["interval_minutes"] == 300
    job = scheduled_tasks.create_job(tmp_path, **{k: v for k, v in preset.items() if k not in ("id", "label")})
    trigger = Mock(side_effect=result) if isinstance(result, Exception) else Mock(return_value=result)
    monkeypatch.setattr(quota_harvester, "trigger_scheduled_harvest", trigger)
    _, run = scheduled_tasks.execute_job(job["id"], tmp_path)
    assert run["status"] == expected
    trigger.assert_called_once_with(data_dir=tmp_path, profile_id="minimax_code", work_mode="auto",
                                    max_units=16, allow_explore=True)


def test_scheduler_tick(monkeypatch):
    manager = Mock()
    monkeypatch.setattr(quota_harvester, "get_manager", lambda: manager)
    monkeypatch.delenv("QUOTA_HARVESTER_ENABLED", raising=False)
    asyncio.run(proactive_scheduler._maybe_tick_quota_harvester())
    manager.tick_scheduled.assert_called_once_with()
    monkeypatch.setenv("QUOTA_HARVESTER_ENABLED", "0")
    asyncio.run(proactive_scheduler._maybe_tick_quota_harvester())
    manager.tick_scheduled.assert_called_once_with()
    monkeypatch.setenv("QUOTA_HARVESTER_ENABLED", "1")
    manager.tick_scheduled.side_effect = RuntimeError("failed")
    asyncio.run(proactive_scheduler._maybe_tick_quota_harvester())
    assert manager.tick_scheduled.call_count == 2


def test_knowledge_tracks(tmp_path):
    root, db = tmp_path / "quota", tmp_path / "index.db"
    for directory in ("project_advance", "divergent"):
        folder = root / directory
        folder.mkdir(parents=True)
        (folder / "result.md").write_text("# 研究交付\n\n验证方案与实验结论。", encoding="utf-8")
    result = quota_knowledge.sync_knowledge_index(root, db)
    assert result["added"] == 2
    with sqlite3.connect(db) as conn:
        assert set(conn.execute("SELECT rel_path, track FROM knowledge_docs")) == {
            ("project_advance/result.md", "project_advance"),
            ("divergent/result.md", "divergent_ideation"),
        }
