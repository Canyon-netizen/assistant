"""Issue #41：打包冻静态夜间论文入库、paper_scoring 去 scripts 依赖与遥测状态回归测试。"""
from __future__ import annotations

import builtins
import json
import threading
import time
from types import SimpleNamespace

import pytest

from core import mcode_result, nightly_paper_ingest, paper_scoring, quota_command_center as center, quota_harvester


def test_paper_scoring_and_nightly_ingest_do_not_require_scripts_package(monkeypatch):
    real_import = builtins.__import__

    def block_scripts(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "scripts" or name.startswith("scripts."):
            raise ModuleNotFoundError("simulated frozen bundle without scripts")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", block_scripts)
    rubric = paper_scoring.default_rubric()
    papers = [dict(arxiv_id="2604.12345v1", title="Frozen Scoring Paper")]
    mcode_envelope = json.dumps({
        "status": "ok",
        "output": json.dumps([{
            "arxiv_id": "2604.12345v1",
            "dimensions": {dim["key"]: 8.5 for dim in rubric["dimensions"]},
            "reason": "高相关",
            "tags": ["3d"],
        }]),
    })
    scores = paper_scoring.parse_and_score_response(mcode_envelope, papers, rubric)
    assert "2604.12345" in scores
    assert scores["2604.12345"]["total_score"] == pytest.approx(8.5)

    monkeypatch.setattr(paper_scoring.cli_agents, "find_agent_binary", lambda provider: "/mock/mcode")
    monkeypatch.setattr(paper_scoring.cli_agents, "build_agent_env", lambda provider: {})
    monkeypatch.setattr(
        paper_scoring.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(returncode=0, stdout=mcode_envelope, stderr=""),
    )
    out = paper_scoring.invoke_mcode_scoring("score prompt", model="minimax/MiniMax-M3.1-Flash")
    assert "2604.12345v1" in out


def test_frozen_trigger_nightly_ingest_runs_in_process_and_deduplicates(tmp_path, monkeypatch):
    monkeypatch.setattr(center.paths, "is_frozen", lambda: True)
    with center._IN_PROCESS_NIGHTLY_LOCK:
        center._IN_PROCESS_NIGHTLY_THREADS.clear()

    with pytest.raises(ValueError):
        center.trigger_nightly_ingest(data_dir=tmp_path, quota_dir=tmp_path, max_new_papers=0)
    with pytest.raises(ValueError):
        center.trigger_nightly_ingest(data_dir=tmp_path, quota_dir=tmp_path, max_new_papers=61)

    entered = threading.Event()
    release = threading.Event()
    calls = []

    def fake_run(data_dir, out_dir, *, max_new_papers=24, force=False, **kwargs):
        calls.append((data_dir, out_dir, max_new_papers, force))
        entered.set()
        release.wait(timeout=5.0)
        return dict(status="ok", ingested_count=3, fulltext_count=2, rejected_count=1)

    monkeypatch.setattr(nightly_paper_ingest, "run_nightly_ingest", fake_run)

    first = center.trigger_nightly_ingest(data_dir=tmp_path, quota_dir=tmp_path, force=True, max_new_papers=9)
    assert first["status"] == "ok"
    assert first["engine"] == "in_process_nightly_ingest"
    assert first["already_running"] is False
    assert first["max_new_papers"] == 9
    assert entered.wait(timeout=3.0)

    live_running = center.probe_minimax_live(quota_dir=tmp_path, data_dir=tmp_path)
    assert live_running["nightly_ingest_running"] is True
    assert live_running["nightly_ingest_pid"] == first["pid"]

    second = center.trigger_nightly_ingest(data_dir=tmp_path, quota_dir=tmp_path, force=True, max_new_papers=9)
    assert second["status"] == "ok"
    assert second["engine"] == "in_process_nightly_ingest"
    assert second["already_running"] is True
    assert len(calls) == 1

    release.set()
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and center._in_process_nightly_running(tmp_path):
        time.sleep(0.02)

    live_done = center.probe_minimax_live(quota_dir=tmp_path, data_dir=tmp_path)
    assert live_done["nightly_ingest_running"] is False
    log_lines = (tmp_path / "nightly_ingest_ui.log").read_text(encoding="utf-8").splitlines()
    assert len(log_lines) == 1
    assert json.loads(log_lines[0])["ingested_count"] == 3


def test_probe_pool_telemetry_preserves_waiting_and_paused_phases_while_running(tmp_path, monkeypatch):
    state_dir = tmp_path / "harvester"
    state_dir.mkdir(parents=True)
    (state_dir / "state.json").write_text(
        json.dumps({
            "minimax_code": {
                "window_id": 2,
                "phase": "PAUSED_USER_ACTIVE",
                "exhausted": False,
                "stats": {"input_tokens": 1000, "cache_read_tokens": 9000, "total_tokens": 10500},
                "lifetime": {"total_tokens": 25000},
            }
        }),
        encoding="utf-8",
    )

    class AliveThread:
        def is_alive(self):
            return True

    mgr = quota_harvester.HarvesterManager()
    mgr.jobs[(str(tmp_path.resolve()), "minimax_code")] = (AliveThread(), threading.Event())
    monkeypatch.setattr(quota_harvester, "get_manager", lambda: mgr)

    telemetry = quota_harvester.probe_pool_telemetry("minimax_5h", data_dir=tmp_path)
    assert telemetry is not None
    assert telemetry["running"] is True
    assert telemetry["phase"] == "PAUSED_USER_ACTIVE"
    assert telemetry["cache_hit_rate_pct"] == 90.0


def test_scripts_reexport_backward_compatibility():
    from scripts.quota import minimax_quota_daemon as daemon
    from scripts.quota import nightly_paper_ingest as script_nightly

    assert daemon.parse_mcode_result is mcode_result.parse_mcode_result
    assert daemon.atomic_text is mcode_result.atomic_text
    assert daemon.daemon_lock is mcode_result.daemon_lock
    assert script_nightly.run_nightly_ingest is nightly_paper_ingest.run_nightly_ingest
    assert script_nightly.STATE_FILE == nightly_paper_ingest.STATE_FILE
