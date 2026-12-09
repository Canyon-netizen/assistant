"""配额指挥中心的本地遥测、门控与 API 契约。"""
import json
import shlex
import signal
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend.quota_command_api import register_quota_command_routes
from core import quota_command_center as center


BASE = "/api/quota-center"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("RA_QUOTA_WORK_DIR", str(tmp_path / "minimax"))
    monkeypatch.setattr(center, "probe_codex_live", lambda: {"available": False})
    monkeypatch.setattr(center, "_quota_knowledge", lambda: None)
    app = FastAPI()
    register_quota_command_routes(app)
    with TestClient(app) as browser:
        yield browser


def test_defaults_atomic_reload_and_concurrent_updates(tmp_path):
    state = center.load_state(tmp_path)
    assert tuple(state["pools"]) == center.POOL_IDS
    assert [pool["user_reserve_pct"] for pool in state["pools"].values()] == [10, 40, 40, 40]
    assert {pool["mode"] for pool in state["pools"].values()} == {"reserve"}

    def add(index):
        with center.edit_state(tmp_path) as updated:
            center.add_task(updated, title=f"任务 {index}")

    with ThreadPoolExecutor(4) as executor:
        list(executor.map(add, range(16)))
    loaded = center.load_state(tmp_path)
    assert len(loaded["tasks"]) == 16
    assert json.loads((tmp_path / "quota_command_center.json").read_text()) == loaded
    with pytest.raises(RuntimeError), center.edit_state(tmp_path) as updated:
        updated["tasks"].clear()
        raise RuntimeError
    assert center.load_state(tmp_path) == loaded
    assert not list(tmp_path.glob("*.tmp"))


def test_codex_local_sqlite_and_rollout(tmp_path):
    assert center.probe_codex_live(tmp_path)["available"] is False
    assert not list(tmp_path.iterdir())
    now = center._now()
    reset = now + timedelta(days=1)
    timestamp = now.isoformat()
    event = {"timestamp": timestamp, "payload": {"rate_limits": {
        "primary": {"used_percent": 62.5, "window_minutes": 10080, "resets_at": reset.timestamp()},
        "plan_type": "pro", "credits": {"has_credits": False},
    }}}
    rollout = tmp_path / "rollout.jsonl"
    rollout.write_text("garbled\n" + json.dumps(event) + '\n{"rate_limits":\n' + "x" * 70000)
    with closing(sqlite3.connect(tmp_path / "state_5.sqlite")) as db, db:
        db.execute("CREATE TABLE threads (rollout_path TEXT, updated_at INTEGER)")
        db.executemany("INSERT INTO threads VALUES (?, ?)", [(rollout.name, 1), ("missing.jsonl", 2)])
    usage = center.probe_codex_live(tmp_path)
    assert usage["available"] and not usage["reached"]
    assert usage["used_pct"] == 62.5 and usage["remaining_pct"] == 37.5
    assert usage["window_minutes"] == 10080 and usage["plan_type"] == "pro"
    assert usage["credits"] == {"has_credits": False}
    assert usage["snapshot_at"] == timestamp and usage["next_reset_at"] == reset.isoformat()
    assert 86000 < usage["seconds_to_reset"] <= 86400
    rollout.unlink()
    assert not center.probe_codex_live(tmp_path)["available"]


def test_minimax_telemetry_and_edf(tmp_path, monkeypatch):
    monkeypatch.setattr(center.os, "kill", Mock())
    now = center._now()
    live = {
        "pid": 321, "window_id": 3, "phase": "ACTIVE",
        "window_started_at": (now - timedelta(hours=4)).isoformat(),
        "next_reset_estimate": (now + timedelta(minutes=20)).isoformat(),
        "stats": {"total_tokens": 620, "input_tokens": 100, "cache_read_tokens": 400,
                  "deliverables_written": 2, "notes_written": 1},
        "lifetime": {"total_tokens": 2440},
    }
    path = tmp_path / "STATE.json"
    path.write_text(json.dumps(live))
    probe = center.probe_minimax_live(tmp_path)
    assert probe["available"] and probe["pid_alive"] and probe["running"]
    assert probe["used_pct"] is None
    assert probe["cache_hit_rate_pct"] == 80 and probe["window_total_tokens"] == 620
    assert probe["window_deliverables"] == 2 and probe["window_notes_written"] == 1
    assert probe["lifetime_total_tokens"] == 2440
    center.os.kill.assert_called_once_with(321, 0)

    state = center.default_state()
    mini = state["pools"]["minimax_5h"]
    mini["manual_used_pct"] = 23
    telemetry = {"minimax_5h": probe}
    pools = center.effective_pools(state, telemetry)
    assert pools[0]["effective_used_pct"] == 23 and pools[0]["background_allowed_pct"] == 67
    assert pools[0]["urgent_expiring"]
    assert center.compute_allocation_plan(state, telemetry)[0]["pool_id"] == "minimax_5h"
    center.authorize_flush(state["pools"]["codex_weekly"])
    pools = center.effective_pools(state, telemetry)
    assert pools[1]["effective_reserve_pct"] == 0 and pools[1]["background_allowed_pct"] == 100
    assert center.compute_allocation_plan(state, telemetry)[0]["pool_id"] == "codex_weekly"
    live.update(phase="WAITING_FOR_RESET", completion_reason="quota_exhausted")
    path.write_text(json.dumps(live))
    assert center.probe_minimax_live(path)["used_pct"] == 100


def test_analytics_rolling_week_and_missing_fallback(tmp_path):
    gemini, other = center.POOL_IDS[2:]
    assert center.probe_analytics_pool_usage(gemini, tmp_path)["calls_7d"] == 0
    with closing(sqlite3.connect(tmp_path / "usage_analytics.db")) as db, db:
        db.execute("CREATE TABLE usage_events (ts, model_name, input_tokens, output_tokens, thinking_tokens)")
        now = time.time()
        db.executemany("INSERT INTO usage_events VALUES (?, ?, ?, ?, ?)", [
            (now, "Gemini", 10, 2, 3), (now, "Claude-Sonnet", 4, 5, 6),
            (now - 8 * 86400, "anthropic", 7, 8, 9), (now, "MiniMax", 9, 9, 9),
        ])
    for pool in (gemini, other):
        assert center.probe_analytics_pool_usage(pool, tmp_path) == {
            "source": "usage_analytics_db", "calls_7d": 1, "tokens_7d": 15,
        }


def test_overview_projects_flush_restore_and_charter(client, tmp_path):
    with closing(sqlite3.connect(tmp_path / "research_projects.db")) as db, db:
        db.execute("CREATE TABLE research_projects (id, title, objective, stage, status, revision, created_at, updated_at)")
        db.executemany("INSERT INTO research_projects VALUES (?, ?, '', '', ?, 1, 1, 1)",
                       [("p1", "量子实验", "active"), ("p2", "存档", "archived")])
    overview = client.get(BASE + "/overview").json()
    assert [pool["pool_id"] for pool in overview["pools"]] == list(center.POOL_IDS)
    assert len(overview["allocation_plan"]) == 4
    assert [project["id"] for project in overview["projects"]] == ["p1"]
    assert overview["knowledge_summary"]["indexed"] is False
    redline = "必须保存可复核证据"
    charter = client.put(BASE + "/charter", json={
        "allowed_project_ids": ["p1"], "redlines": [redline], "custom_focus": "复现实验",
    }).json()["charter"]
    assert charter["redlines"] == [redline] and charter["allow_frontier_exploration"]
    pool = "antigravity_gemini"
    path = BASE + "/pools/" + pool
    assert client.put(path, json={"mode": "granted", "manual_used_pct": 65, "grant_budget_pct": 15}).status_code == 200
    effective = next(item for item in client.get(BASE + "/overview").json()["pools"] if item["pool_id"] == pool)
    assert effective["background_allowed_pct"] == 15

    def task(title, tier, project, assigned=pool):
        return client.post(BASE + "/tasks", json={"title": title, "tier": tier, "project_id": project,
                                                  "assigned_pool": assigned}).json()["task"]

    first = task("主线复核", "main", "p1")
    second = task("探索假设", "explore", "p1")
    task("存档探索", "explore", "p2")
    task("未授权探索", "explore", "")
    cross_pool = task("另一池尚有主线", "main", "p1", "codex_weekly")
    result = client.post(path + "/flush", json={"note": "窗口快到期", "grant_tokens": 500}).json()
    dispatch = result["dispatch_plan"]
    assert result["pool"]["mode"] == "flush" and result["pool"]["flush_note"] == "窗口快到期"
    assert [item["id"] for item in dispatch["selected_tasks"]] == [first["id"]]
    assert dispatch["tier1_count"] == 1 and dispatch["tier2_count"] == 0
    assert all(value in dispatch["antigravity_prompt"] for value in (redline, "p1", "复现实验", "500"))
    client.patch(BASE + "/tasks/" + first["id"], json={"status": "done"})
    assert not client.post(path + "/flush").json()["dispatch_plan"]["selected_tasks"]
    client.patch(BASE + "/tasks/" + cross_pool["id"], json={"status": "done"})
    dispatch = client.post(path + "/flush").json()["dispatch_plan"]
    assert [item["id"] for item in dispatch["selected_tasks"]] == [second["id"]]
    assert dispatch["tier2_count"] == 1
    client.put(BASE + "/charter", json={"allow_frontier_exploration": False})
    assert client.post(path + "/flush").json()["dispatch_plan"]["tier2_count"] == 0
    restored = client.post(path + "/restore").json()["pool"]
    assert restored["mode"] == "reserve" and restored["flush_authorized_at"] is None


def test_automatic_restore_after_manual_and_minimax_reset(client, tmp_path):
    then = center._now() - timedelta(hours=1)
    reset = then + timedelta(minutes=30)
    pool = "antigravity_other"
    state = center.default_state()
    state["pools"][pool].update(mode="flush", manual_reset_at=reset.isoformat(),
                               flush_authorized_at=then.isoformat())
    assert center.effective_pools(state, {})[-1]["reset_restore_due"]
    center.atomic_json_write(tmp_path / "quota_command_center.json", state)
    assert client.get(BASE + "/overview").json()["pools"][-1]["mode"] == "reserve"
    state["pools"]["minimax_5h"].update(mode="flush", flush_authorized_at=then.isoformat())
    center.atomic_json_write(tmp_path / "quota_command_center.json", state)
    work = tmp_path / "minimax"
    work.mkdir()
    (work / "STATE.json").write_text(json.dumps({"window_id": 3, "window_started_at": reset.isoformat()}))
    assert client.get(BASE + "/overview").json()["pools"][0]["mode"] == "reserve"


def test_dispatch_budget_and_audit_guardrails():
    state = center.default_state()
    state["charter"]["allow_codebase_audit"] = False
    state["charter"]["allow_four_part_backfill"] = False
    blocked = center.add_task(state, title="代码审计", assigned_pool="codex_weekly")
    legacy = center.add_task(state, title="four-part 回填", assigned_pool="codex_weekly")
    main = center.add_task(state, title="验证 O'Brien 的基线", assigned_pool="codex_weekly")
    result = center.build_flush_dispatch_plan("codex_weekly", state, [])
    assert [task["id"] for task in result["selected_tasks"]] == [main["id"]]
    executable, prompt = shlex.split(result["dispatch_command"])
    assert executable == "codex-run.sh" and main["title"] in prompt
    assert all(redline in prompt for redline in state["charter"]["redlines"])
    for task in (blocked, legacy, main):
        task["status"] = "done"
    pool = "antigravity_gemini"
    state["pools"][pool]["grant_tokens"] = 100
    center.add_task(state, title="预算过大", tier="explore", budget_tokens=31, priority="P0")
    eligible = center.add_task(state, title="范围内探索", tier="explore", budget_tokens=30)
    result = center.build_flush_dispatch_plan(pool, state, [])
    assert [task["id"] for task in result["selected_tasks"]] == [eligible["id"]]
    assert "探索队列总量上限 30 tokens" in result["antigravity_prompt"]


def test_tasks_audit_and_proposal_promotion(client, monkeypatch):
    for title, tier, pool in [
        ("精读论文", "main", "minimax_5h"), ("fix regression", "main", "codex_weekly"),
        ("构建假设", "explore", "antigravity_gemini"), ("Reviewer #2", "explore", "antigravity_other"),
    ]:
        task = client.post(BASE + "/tasks", json={"title": title, "tier": tier}).json()["task"]
        assert task["id"].startswith("qt_") and len(task["id"]) == 15
        assert task["resolved_pool"] == pool
    task_path = BASE + "/tasks/" + task["id"]
    assert client.patch(task_path, json={"assigned_pool": "minimax_5h", "status": "review"}).json()["task"][
        "resolved_pool"] == "minimax_5h"
    assert client.delete(task_path).json()["deleted_id"] == task["id"]
    assert client.delete(task_path).status_code == 404

    finding = {"dedup_key": "same", "file_path": "core/a.py", "issue": "缺失边界检查", "severity": "P0"}
    list_findings = Mock(side_effect=lambda **kwargs: {"findings": [finding] if kwargs["severity"] == "P0" else []})
    monkeypatch.setattr(center, "_quota_knowledge", lambda: SimpleNamespace(list_audit_findings=list_findings))
    imported = client.post(BASE + "/tasks/import-audit-top").json()["imported"]
    assert len(imported) == 1 and imported[0]["source_key"] == "same"
    assert client.post(BASE + "/tasks/import-audit-top").json()["skipped"] == 1
    list_findings.assert_any_call(severity="P0", deduplicate=True, limit=5)

    proposal = client.post(BASE + "/proposals", json={"title": "对照实验", "summary": "审查结果",
                                                    "source_pool": "antigravity_other"}).json()["proposal"]
    assert client.get(BASE + "/proposals").json()["proposals"] == [proposal]
    proposal_path = BASE + "/proposals/" + proposal["id"]
    first = client.patch(proposal_path, json={"status": "accepted", "promote_to_task": False}).json()
    assert first["promoted_task"] is None
    stale = client.patch(proposal_path, json={"status": "rejected", "expected_status": "pending"})
    assert stale.status_code == 409
    assert client.get(BASE + "/proposals").json()["proposals"][0]["status"] == "accepted"
    second = client.patch(proposal_path, json={"status": "accepted", "decision_note": "同意"}).json()
    promoted = second["promoted_task"]
    assert promoted["tier"] == "main" and promoted["source"] == "proposal"
    assert second["proposal"]["promoted_task_id"] == promoted["id"]
    assert client.patch(proposal_path, json={"status": "accepted"}).json()["promoted_task"] is None


def test_api_daemon_controls_and_launch_scope(client, monkeypatch):
    control = Mock(return_value={"status": "ok", "pid": 44})
    monkeypatch.setattr(center, "control_minimax_daemon", control)
    mini_flush = BASE + "/pools/minimax_5h/flush"
    result = client.post(mini_flush, json={"auto_start_minimax": True}).json()
    assert result["minimax_action"]["pid"] == 44
    assert "minimax_quota_daemon.py" in result["dispatch_plan"]["dispatch_command"]
    assert "--cache-mode" in shlex.split(result["dispatch_plan"]["dispatch_command"])
    control.assert_called_once_with("start")
    result = client.post(mini_flush, json={"auto_start_minimax": True, "grant_tokens": 200}).json()
    assert result["minimax_action"]["status"] == "blocked"
    assert control.call_count == 1
    result = client.post(BASE + "/minimax/control", json={"action": "start", "workers": 3, "restart": True})
    assert result.json()["pid"] == 44
    control.assert_called_with(action="start", workers=3, restart=True, cache_mode="max_yield", effort="low")
    assert client.post(BASE + "/minimax/control", json={"action": "stop"}).status_code == 200


def test_daemon_pid_guard_and_detached_spawn(tmp_path, monkeypatch):
    (tmp_path / "STATE.json").write_text(json.dumps({"pid": 123}))
    ps = Mock(return_value=SimpleNamespace(returncode=0, stdout="python -c other minimax_quota_daemon.py"))
    kill = Mock()
    spawn = Mock(return_value=SimpleNamespace(pid=555))
    monkeypatch.setattr(center.subprocess, "run", ps)
    monkeypatch.setattr(center.subprocess, "Popen", spawn)
    monkeypatch.setattr(center.os, "kill", kill)
    assert center.control_minimax_daemon("stop", quota_dir=tmp_path)["stopped_pid"] is None
    assert all(call.args[1] == 0 for call in kill.call_args_list)
    ps.return_value.stdout = "python3 -u /repo/scripts/quota/minimax_quota_daemon.py run --workers 2"
    assert center.control_minimax_daemon("stop", quota_dir=tmp_path)["stopped_pid"] == 123
    kill.assert_any_call(123, signal.SIGTERM)
    assert center.control_minimax_daemon("start", quota_dir=tmp_path)["already_running"]
    spawn.assert_not_called()
    ps.return_value.stdout = ""
    launched = center.control_minimax_daemon("start", quota_dir=tmp_path, data_dir=tmp_path, workers=2)
    assert launched["pid"] == 555
    command = spawn.call_args.args[0]
    assert command[command.index("--cache-mode") + 1] == launched["cache_mode"]
    assert "--probe-near-s" in command and "--probe-far-s" in command
    assert spawn.call_args.kwargs["start_new_session"]
    assert (tmp_path / "daemon_ui_control.log").is_file()


def test_spawn_detached_strips_dead_loopback_proxy_and_missing_ca(tmp_path, monkeypatch):
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as dead_sock:
        dead_sock.bind(("127.0.0.1", 0))
        dead_port = dead_sock.getsockname()[1]

    valid_ca = tmp_path / "valid.pem"
    valid_ca.write_text("-----BEGIN CERTIFICATE-----\nOK\n-----END CERTIFICATE-----\n", encoding="utf-8")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as live_sock:
        live_sock.bind(("127.0.0.1", 0))
        live_sock.listen(1)
        live_port = live_sock.getsockname()[1]

        monkeypatch.setenv("HTTPS_PROXY", f"http://127.0.0.1:{dead_port}")
        monkeypatch.setenv("HTTP_PROXY", f"http://127.0.0.1:{live_port}")
        monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "missing.pem"))
        monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(valid_ca))

        spawn = Mock(return_value=SimpleNamespace(pid=777))
        monkeypatch.setattr(center.subprocess, "Popen", spawn)
        center._spawn_detached(["python3", "-V"], tmp_path / "spawn.log")
        passed_env = spawn.call_args.kwargs["env"]
        assert "HTTPS_PROXY" not in passed_env
        assert "SSL_CERT_FILE" not in passed_env
        assert passed_env["HTTP_PROXY"] == f"http://127.0.0.1:{live_port}"
        assert passed_env["REQUESTS_CA_BUNDLE"] == str(valid_ca)


def test_daemon_restart_waits_for_verified_process_and_uses_supported_mode(tmp_path, monkeypatch):
    script = tmp_path / "minimax_quota_daemon.py"
    script.write_text('parser.add_argument("--cache-mode", choices=("standard", "ultra", "max_yield"))\n')
    monkeypatch.setattr(center, "_daemon_script", lambda: script)
    (tmp_path / "STATE.json").write_text(json.dumps({"pid": 123}))
    launched = Mock(return_value=SimpleNamespace(pid=555))
    kill = Mock()
    command = SimpleNamespace(returncode=0, stdout=f"python3 -u {script} run --workers 2")
    gone = SimpleNamespace(returncode=1, stdout="")
    monkeypatch.setattr(center.subprocess, "run", Mock(side_effect=[command, command, gone]))
    monkeypatch.setattr(center.subprocess, "Popen", launched)
    monkeypatch.setattr(center.os, "kill", kill)
    result = center.control_minimax_daemon("start", quota_dir=tmp_path, restart=True)
    kill.assert_any_call(123, signal.SIGTERM)
    assert result["cache_mode"] == "max_yield"
    assert launched.call_count == 1


@pytest.mark.parametrize(("method", "path", "payload", "expected"), [
    ("PUT", "/pools/invalid", {}, 404),
    ("POST", "/pools/invalid/flush", {}, 404),
    ("POST", "/pools/invalid/restore", None, 404),
    ("PUT", "/pools/minimax_5h", {"manual_used_pct": -1}, 422),
    ("PUT", "/pools/minimax_5h", {"user_reserve_pct": 101}, 422),
    ("PUT", "/pools/minimax_5h", {"grant_budget_pct": True}, 422),
    ("PUT", "/pools/minimax_5h", {"manual_reset_at": "tomorrow"}, 422),
    ("PUT", "/pools/minimax_5h", {"extra": "field"}, 422),
    ("POST", "/pools/minimax_5h/flush", {"grant_tokens": 0}, 422),
    ("PUT", "/charter", {"exploration_ratio_pct": 150}, 422),
    ("POST", "/tasks", {"title": ""}, 422),
    ("POST", "/tasks", {"title": "有效标题", "status": "unknown"}, 422),
    ("PATCH", "/tasks/qt_missing", {"status": "done"}, 404),
    ("POST", "/tasks/import-audit-top", {"severities": ["P9"]}, 422),
    ("POST", "/proposals", {"title": "有效标题", "source_pool": "missing"}, 422),
    ("PATCH", "/proposals/qp_missing", {"status": "accepted"}, 404),
    ("POST", "/minimax/control", {"action": "start", "workers": 13}, 422),
])
def test_invalid_requests(client, method, path, payload, expected):
    assert client.request(method, BASE + path, json=payload).status_code == expected


@pytest.mark.parametrize("number", ["NaN", "Infinity", "-Infinity"])
def test_nonfinite_percent_is_422(client, number):
    response = client.put(BASE + "/pools/minimax_5h", content='{"manual_used_pct": ' + number + '}',
                          headers={"Content-Type": "application/json"})
    assert response.status_code == 422


def test_same_origin_guard(client):
    assert client.get(BASE + "/overview", headers={"Origin": "https://external.test"}).status_code == 403
    assert client.post(BASE + "/minimax/control", json={"action": "stop"},
                       headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    response = client.get(BASE + "/overview", headers={"Origin": "http://testserver"})
    assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"


def test_frozen_mode_blocks_daemon_spawn_and_missing_script_returns_safe_error(tmp_path, monkeypatch):
    from core import quota_harvester

    missing_script = tmp_path / "missing_minimax_quota_daemon.py"
    monkeypatch.setattr(center, "_daemon_script", lambda: missing_script)
    spawn = Mock()
    monkeypatch.setattr(center.subprocess, "Popen", spawn)

    assert center._supported_cache_mode("max_yield") == "max_yield"

    monkeypatch.setattr(center.paths, "is_frozen", lambda: True)
    started_calls = []
    stopped_calls = []

    class FakeMgr:
        def start_continuous(self, profile_id, *, data_dir=None, work_mode=None):
            started_calls.append((profile_id, data_dir))
            return {"started": True, "profile_id": profile_id}

        def stop(self, profile_id, *, data_dir=None):
            stopped_calls.append((profile_id, data_dir))
            return True

    monkeypatch.setattr(quota_harvester, "get_manager", lambda: FakeMgr())
    frozen_res = center.control_minimax_daemon("start", workers=12, quota_dir=tmp_path, data_dir=tmp_path)
    assert frozen_res["status"] == "ok"
    assert frozen_res["engine"] == "in_process_harvester"
    assert frozen_res["workers"] == 6
    assert started_calls and started_calls[0][0] == "minimax_code"
    spawn.assert_not_called()

    stop_res = center.control_minimax_daemon("stop", quota_dir=tmp_path, data_dir=tmp_path)
    assert stop_res["status"] == "ok" and stop_res["stopped_harvester"] is True
    assert stopped_calls

    plan = center.build_flush_dispatch_plan("minimax_5h", center.default_state(), [])
    argv = shlex.split(plan["dispatch_command"])
    assert argv[0] == "python3"
    assert "--cache-mode" in argv

    monkeypatch.setattr(center.paths, "is_frozen", lambda: False)
    missing_res = center.control_minimax_daemon("start", quota_dir=tmp_path, data_dir=tmp_path)
    assert missing_res["status"] == "unavailable"
    assert missing_res["reason"] == "missing_script"
    spawn.assert_not_called()


def test_windows_daemon_pid_and_stop_compatibility(tmp_path, monkeypatch):
    (tmp_path / "STATE.json").write_text(json.dumps({"pid": 4321}), encoding="utf-8")
    monkeypatch.setattr(center.sys, "platform", "win32")

    terminated = []

    class FakeKernel32:
        def OpenProcess(self, access, inherit, pid):
            return 101 if pid == 4321 else 0

        def GetExitCodeProcess(self, handle, out_ref):
            out_ref._obj.value = 259
            return 1

        def TerminateProcess(self, handle, code):
            terminated.append((handle, code))
            return 1

        def CloseHandle(self, handle):
            return 1

    monkeypatch.setattr(center.ctypes, "WinDLL", lambda *args, **kwargs: FakeKernel32(), raising=False)
    win_cmd = r'"C:\Program Files\Python311\python.exe" -u "C:\repo\scripts\minimax_quota_daemon.py" run --workers 2'
    run_mock = Mock(return_value=SimpleNamespace(returncode=0, stdout=win_cmd))
    monkeypatch.setattr(center.subprocess, "run", run_mock)

    res = center.control_minimax_daemon("stop", quota_dir=tmp_path, data_dir=tmp_path)
    assert res["stopped_pid"] == 4321
    assert terminated == [(101, 1)]
    assert all(call.args[0][0] != "ps" for call in run_mock.call_args_list)

    # 非守护进程命令绝不能被误杀
    terminated.clear()
    run_mock.return_value = SimpleNamespace(returncode=0, stdout=r"C:\Python311\python.exe -c print(1)")
    res_other = center.control_minimax_daemon("stop", quota_dir=tmp_path, data_dir=tmp_path)
    assert res_other["stopped_pid"] is None
    assert terminated == []

    # 无 WinDLL 时回退 taskkill
    monkeypatch.delattr(center.ctypes, "WinDLL", raising=False)
    monkeypatch.setattr(center.os, "kill", Mock())
    fallback_run = Mock(side_effect=[
        SimpleNamespace(returncode=0, stdout=win_cmd),
        SimpleNamespace(returncode=0, stdout=win_cmd),
        SimpleNamespace(returncode=0, stdout="SUCCESS"),
    ])
    monkeypatch.setattr(center.subprocess, "run", fallback_run)
    res_taskkill = center.control_minimax_daemon("stop", quota_dir=tmp_path, data_dir=tmp_path)
    assert res_taskkill["stopped_pid"] == 4321
    assert fallback_run.call_args_list[-1].args[0] == ["taskkill", "/PID", "4321", "/T", "/F"]


def test_quota_knowledge_frozen_empty_readonly_fallback(tmp_path, monkeypatch):
    from core import quota_knowledge as knowledge

    data_dir = tmp_path / "appdata"
    bundle_dir = tmp_path / "bundle"
    bundle_dir.mkdir()
    monkeypatch.delenv("RA_QUOTA_WORK_DIR", raising=False)
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(data_dir))
    monkeypatch.setattr(knowledge.paths, "is_frozen", lambda: True)
    monkeypatch.setattr(knowledge.paths, "resource_root", lambda: bundle_dir)

    assert knowledge.resolve_quota_work_dir() is None
    summary = knowledge.knowledge_summary()
    assert summary["status"] == "unavailable"
    assert summary["indexed"] is False
    assert summary["work_dir"] is None
    assert summary["total_docs"] == 0

    sync = knowledge.sync_knowledge_index()
    assert sync["status"] == "unavailable"
    assert sync["indexed"] is False

    search = knowledge.search_knowledge("retrieval", auto_sync=True)
    assert search["indexed"] is False
    assert search["results"] == []

    doc = knowledge.get_knowledge_document("deep_dives/note.md")
    assert doc["indexed"] is False
    assert doc["document"] is None

    findings = knowledge.list_audit_findings()
    assert findings["indexed"] is False
    assert findings["findings"] == []

    center_summary = center.read_knowledge_summary()
    assert center_summary["status"] == "unavailable"
    assert center_summary["indexed"] is False
    assert not data_dir.exists()


@pytest.mark.parametrize("enabled", [True, False])
def test_nightly_charter_overview_and_daemon_commands(client, tmp_path, monkeypatch, enabled):
    defaults = center.default_state()["charter"]
    assert defaults["nightly_ingest_enabled"] is True
    assert defaults["nightly_ingest_window"] == "19-23"
    assert defaults["nightly_ingest_max_papers"] == 24
    response = client.put(BASE + "/charter", json=dict(
        nightly_ingest_enabled=enabled, nightly_ingest_window=" 20-23 ", nightly_ingest_max_papers=12,
    ))
    assert response.status_code == 200
    state = center.load_state(tmp_path)
    assert state["charter"]["nightly_ingest_window"] == "20-23"
    overview = client.get(BASE + "/overview").json()
    live = next(pool["live"] for pool in overview["pools"] if pool["pool_id"] == "minimax_5h")
    assert live["nightly_ingest_enabled"] is enabled
    assert live["nightly_ingest_window_raw"] == "20-23"
    assert live["nightly_ingest_window"] == ("20:00–23:59" if enabled else "已关闭")
    assert live["nightly_ingest_max_papers"] == 12
    assert center.minimax_autostart_in_scope(state)

    dispatch = center.build_flush_dispatch_plan("minimax_5h", state, [])
    spawn = Mock(return_value=SimpleNamespace(pid=555))
    monkeypatch.setattr(center.subprocess, "Popen", spawn)
    assert center.control_minimax_daemon("start", data_dir=tmp_path)["pid"] == 555
    for command in (shlex.split(dispatch["dispatch_command"]), spawn.call_args.args[0]):
        assert command[command.index("--nightly-ingest-window") + 1] == ("20-23" if enabled else "off")
        assert command[command.index("--nightly-ingest-max-papers") + 1] == "12"


@pytest.mark.parametrize(("field", "value"), [
    ("nightly_ingest_window", "25-26"), ("nightly_ingest_window", "bad"),
    ("nightly_ingest_max_papers", 0), ("nightly_ingest_max_papers", 61),
])
def test_invalid_nightly_charter(client, field, value):
    assert client.put(BASE + "/charter", json={field: value}).status_code == 422


def test_manual_nightly_ingest_reports_verified_process(client, tmp_path, monkeypatch):
    spawn = Mock(return_value=SimpleNamespace(pid=555))
    monkeypatch.setattr(center.subprocess, "Popen", spawn)
    route = BASE + "/nightly-ingest/run"
    result = client.post(route, json={"max_new_papers": 8}).json()
    assert result["status"] == "ok" and result["already_running"] is False
    assert result["pid"] == 555
    command = spawn.call_args.args[0]
    assert command[2].endswith("/nightly_paper_ingest.py")
    assert command[command.index("--max-new-papers") + 1] == "8"
    assert command[-1] == "--force"
    assert spawn.call_args.kwargs["start_new_session"]
    monkeypatch.setattr(center, "pid_alive", lambda pid: pid == 555)
    monkeypatch.setattr(center, "_process_command_line", lambda pid: shlex.join(command))
    assert client.post(route).json()["already_running"] is True
    spawn.assert_called_once()
    live = center.probe_minimax_live(data_dir=tmp_path)
    assert live["nightly_ingest_running"] and live["nightly_ingest_pid"] == 555
    monkeypatch.setattr(center, "_process_command_line", lambda pid: "python -c nightly_paper_ingest.py")
    assert center.probe_minimax_live(data_dir=tmp_path)["nightly_ingest_pid"] is None
    assert not (tmp_path / "quota_command_center.json").exists()


def test_minimax_off_peak_charter_overview_and_daemon_command(client, tmp_path, monkeypatch):
    defaults = center.default_state()["charter"]
    assert defaults["minimax_off_peak_only"] is True
    assert defaults["minimax_active_hours"] == "23-19"
    assert center.format_active_window("23-19", True) == "23:00–20:00"
    assert center.format_active_window("23-8", True) == "23:00–09:00"
    assert center.format_active_window("23-19", False) == "全天不限（含高峰 1×）"

    assert client.put(BASE + "/charter", json={"minimax_active_hours": "25-26"}).status_code == 422

    response = client.put(BASE + "/charter", json=dict(minimax_off_peak_only=True, minimax_active_hours="23-19"))
    assert response.status_code == 200
    overview = client.get(BASE + "/overview").json()
    live = next(pool["live"] for pool in overview["pools"] if pool["pool_id"] == "minimax_5h")
    assert live["minimax_off_peak_only"] is True
    assert live["minimax_active_hours_raw"] == "23-19"
    assert live["minimax_active_hours"] == "23:00–20:00"
    assert isinstance(live["minimax_in_off_peak"], bool)
    assert isinstance(live["minimax_in_active_window"], bool)
    assert center.minimax_autostart_in_scope(center.load_state(tmp_path))

    spawn = Mock(return_value=SimpleNamespace(pid=666))
    monkeypatch.setattr(center.subprocess, "Popen", spawn)
    assert center.control_minimax_daemon("start", data_dir=tmp_path)["pid"] == 666
    cmd = spawn.call_args.args[0]
    assert cmd[cmd.index("--active-hours") + 1] == "23-19"

    client.put(BASE + "/charter", json=dict(minimax_off_peak_only=True, minimax_active_hours="23-8"))
    dispatch_8 = center.build_flush_dispatch_plan("minimax_5h", center.load_state(tmp_path), [])
    tokens_8 = shlex.split(dispatch_8["dispatch_command"])
    assert tokens_8[tokens_8.index("--active-hours") + 1] == "23-8"

    client.put(BASE + "/charter", json=dict(minimax_off_peak_only=False))
    dispatch = center.build_flush_dispatch_plan("minimax_5h", center.load_state(tmp_path), [])
    tokens = shlex.split(dispatch["dispatch_command"])
    assert tokens[tokens.index("--active-hours") + 1] == "00-23"


def test_probe_minimax_live_waiting_off_peak_reached_respects_reset(tmp_path):
    from datetime import datetime, timedelta, timezone

    future = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    past = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    state_file = tmp_path / "minimax_quota_daemon" / "STATE.json"
    state_file.parent.mkdir(parents=True)

    state_file.write_text(json.dumps({
        "window_id": 10, "phase": "WAITING_OFF_PEAK", "completion_reason": "quota_exhausted",
        "next_reset_estimate": future, "next_active_at": future,
    }), encoding="utf-8")
    assert center.probe_minimax_live(quota_dir=state_file.parent, data_dir=tmp_path)["reached"] is True

    state_file.write_text(json.dumps({
        "window_id": 10, "phase": "WAITING_OFF_PEAK", "completion_reason": "quota_exhausted",
        "next_reset_estimate": past, "next_active_at": future,
    }), encoding="utf-8")
    assert center.probe_minimax_live(quota_dir=state_file.parent, data_dir=tmp_path)["reached"] is False
