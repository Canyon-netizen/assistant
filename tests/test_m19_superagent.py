"""M19 离线验收，真实 SQLite 和 Git，替换模型与 Worker 边界。"""
from contextlib import closing
from pathlib import Path
from subprocess import run
from threading import Event, Lock
from time import monotonic

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend.superagent_api import register_superagent_routes
from core import multi_option, superagent
from core.superagent import SuperAgentKernel, SuperAgentStore, WorkerRunOutput


PREFIX = "/api/superagent"


@pytest.fixture
def build(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("RA_DISABLE_USAGE_ANALYTICS", "1")
    kernels = []

    def new(executor, **kwargs):
        kernel = SuperAgentKernel(worker_executor=executor, **kwargs)
        kernels.append(kernel)
        return kernel

    yield new
    for kernel in reversed(kernels):
        kernel.close()


def client_for(kernel):
    app = FastAPI()
    register_superagent_routes(app, kernel=kernel)
    return TestClient(app)


def await_task(kernel, task_id, status, *, reclaimed=None):
    until = monotonic() + 5
    pause = Event()
    while monotonic() < until:
        task = kernel.get_task(task_id)
        if task["status"] == status and (reclaimed is None or task["workspace_reclaimed"] == reclaimed):
            return task
        pause.wait(.01)
    pytest.fail(f"任务未进入 {status}，最后状态 {kernel.get_task(task_id)}")


def git(repo, *args):
    return run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, timeout=10).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-b", "main")
    git(root, "config", "user.name", "M19 Test")
    git(root, "config", "user.email", "test@example.invalid")
    (root / "experiment.py").write_text("sample = 1\n", encoding="utf-8")
    git(root, "add", "experiment.py")
    git(root, "commit", "-m", "initial")
    return root


def test_router_shortcuts_and_real_parallel_dispatch(build):
    both_started, release = Event(), Event()
    started = []
    lock = Lock()
    planning = []

    def planner(text):
        planning.append(text)
        raise ConnectionError("offline")

    def executor(task, workspace, heartbeat, cancel):
        heartbeat(20, "收集资料", "离线片段")
        with lock:
            started.append((task, workspace))
            if len(started) == 2:
                both_started.set()
        assert release.wait(4)
        return WorkerRunOutput("研究完成", "# 离线研究", tokens_used=13)

    kernel = build(executor, router_planner=planner)
    with pytest.raises(ValueError):
        kernel.dispatch("   ")
    for text in ("hi!", "ok", "收到", "谢谢。"):
        result = kernel.dispatch(text)
        assert result["decision"] == "ignored_noise" and result["task_ids"] == []
    for text in ("status", "进度"):
        result = kernel.dispatch(text)
        assert result["decision"] == "direct_reply" and "运行中 0 项" in result["reply_text"]
    assert not kernel.list_tasks() and not planning and not started

    try:
        event = kernel.dispatch("1) 检索文献 2) 分析 CSV 数据", project_id="paper-19")
        assert event["decision"] == "dispatched" and event["planning_mode"] == "rules_fallback"
        assert len(event["task_ids"]) == 2
        assert both_started.wait(3)  # 两个 Worker 都在前一轮结束前真正进入执行器。
        assert len({task.thread_id for task, _ in started}) == 2
        assert {task.kind for task, _ in started} == {"literature_research", "data_analysis"}
        assert all(workspace.is_dir() and workspace.name == task.task_id for task, workspace in started)
        assert all(task["status"] == "running" for task in kernel.list_tasks(project_id="paper-19"))
        assert "运行中 2 项" in kernel.dispatch("状态")["reply_text"]
    finally:
        release.set()

    for task_id in event["task_ids"]:
        task = await_task(kernel, task_id, "completed", reclaimed=True)
        assert task["tokens_used"] == 13 and not Path(task["workspace_path"]).exists()
        assert Path(task["artifacts"][0]).read_text(encoding="utf-8") == "# 离线研究"
        assert any(message["content"] == "离线片段" for message in kernel.store.list_messages(task_id))
    with closing(kernel.store._connect()) as db:
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert db.execute("SELECT count(*) FROM thread_subscriptions").fetchone()[0] == 2
        assert db.execute("SELECT count(*) FROM router_events").fetchone()[0] == 8


@pytest.mark.parametrize("decision,terminal", [("reject", "rejected"), ("approve", "completed")])
def test_real_detached_worktree_diff_and_cleanup(build, repo, decision, terminal):
    def executor(task, workspace, heartbeat, cancel):
        assert task.needs_write and task.requires_approval and task.workspace_mode == "git_worktree"
        assert git(workspace, "branch", "--show-current") == ""
        assert workspace != repo
        (workspace / "experiment.py").write_text("sample = 2\n", encoding="utf-8")
        (workspace / "new_result.txt").write_text("result = 3\n", encoding="utf-8")
        heartbeat(70, "已改动实验文件")
        return WorkerRunOutput("候选实验改动", "# 实验结果", artifacts=["new_result.txt"], tokens_used=24)

    receipts = []
    kernel = build(executor, on_approve=lambda task: receipts.append((task, Path(task["workspace_path"]).is_dir())))
    main_head = git(repo, "rev-parse", "HEAD")
    task_id, = kernel.dispatch("修改实验代码文件", repo_dir=str(repo), auto_split=False)["task_ids"]
    task = await_task(kernel, task_id, "waiting_approval", reclaimed=False)
    workspace = Path(task["workspace_path"])
    assert workspace.is_dir()
    assert "+sample = 2" in task["diff_text"] and "+result = 3" in task["diff_text"]
    assert "@@" in task["diff_text"] and "deliverable.md" not in task["diff_text"]
    assert (repo / "experiment.py").read_text(encoding="utf-8") == "sample = 1\n"

    with client_for(kernel) as client:
        item, = client.get(f"{PREFIX}/approvals").json()["approvals"]
        assert item["task_id"] == task_id and item["tokens_used"] == 24
        assert "+sample = 2" in item["diff_preview"] and item["risk_level"] == "high"
        url = f"{PREFIX}/approvals/{item['approval_id']}/decide"
        response = client.post(url, json={"decision": decision, "note": "已看过"})
        assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
        result = response.json()
        assert result["approval"]["status"] == ("approved" if decision == "approve" else "rejected")
        assert result["task"]["status"] == terminal and result["task"]["workspace_reclaimed"]
        assert client.post(url, json={"decision": decision}).status_code == 409
        assert client.get(f"{PREFIX}/approvals").json()["approvals"] == []
    assert str(workspace) not in git(repo, "worktree", "list", "--porcelain") and not workspace.exists()
    assert git(repo, "status", "--porcelain") == "" and git(repo, "rev-parse", "HEAD") == main_head
    if decision == "approve":
        assert len(receipts) == 1 and receipts[0][1]
        assert [Path(path).read_text(encoding="utf-8") for path in result["task"]["artifacts"]] == [
            "# 实验结果", "result = 3\n",
        ]
    else:
        assert receipts == []


def test_subscribed_thread_dispatch_then_http_reopens_existing_task(build):
    calls, planning = [], []

    def planner(text):
        planning.append(text)
        return [{"title": "首轮文献", "brief": text}]

    def executor(task, workspace, heartbeat, cancel):
        calls.append(task)
        return WorkerRunOutput("成稿", f"# 轮次 {len(calls)}")

    kernel = build(executor, router_planner=planner)
    first = kernel.dispatch("找相关文献", channel="feishu", sender_id="researcher", thread_id="research-thread")
    task_id, = first["task_ids"]
    await_task(kernel, task_id, "completed", reclaimed=True)
    routed = kernel.dispatch("谢谢", channel="feishu", sender_id="researcher", thread_id="research-thread")
    assert routed["decision"] == "thread_routed" and routed["task_id"] == task_id and routed["task_ids"] == []
    await_task(kernel, task_id, "completed", reclaimed=True)
    with client_for(kernel) as client:
        response = client.post(f"{PREFIX}/threads/research-thread/message", json={"text": "补充年份"})
        assert response.status_code == 200 and response.json()["task"]["task_id"] == task_id
        await_task(kernel, task_id, "completed", reclaimed=True)
        detail = client.get(f"{PREFIX}/tasks/{task_id}").json()
    assert [message["content"] for message in detail["messages"] if message["role"] == "user"] == ["谢谢", "补充年份"]
    assert [task.followups for task in calls] == [(), ("谢谢",), ("补充年份",)]
    assert {task.session_key for task in calls} == {f"sa:{task_id}"}
    assert calls[2].result_markdown == "# 轮次 2"
    assert planning == ["找相关文献"] and len(kernel.list_tasks()) == 1


def test_running_thread_followups_are_drained_after_current_turn(build):
    started, release = Event(), Event()
    calls = []

    def executor(task, workspace, heartbeat, cancel):
        calls.append((task.followups, workspace))
        if not task.followups:
            started.set()
            assert release.wait(4)
        return WorkerRunOutput("可用结果", "# 调研")

    kernel = build(executor)
    task_id, = kernel.dispatch("检索文献", auto_split=False)["task_ids"]
    assert started.wait(3)
    try:
        task = kernel.get_task(task_id)
        assert kernel.route_thread_message(task["thread_id"], "补充两个对照")["status"] == "running"
        assert kernel.route_thread_message(task["thread_id"], "也补充发表年份")["status"] == "running"
        assert len(calls) == 1
    finally:
        release.set()
    await_task(kernel, task_id, "completed", reclaimed=True)
    assert [entry[0] for entry in calls] == [(), ("补充两个对照", "也补充发表年份")]
    assert calls[0][1] == calls[1][1]


def test_watchdog_relay_fences_late_results_and_escalates(build):
    first_started, cancelled, release_old = Event(), Event(), Event()
    calls = []

    def executor(task, workspace, heartbeat, cancel):
        calls.append((task.provider, task.attempt, workspace))
        if task.attempt == 0:
            heartbeat(10, "等待模拟停滞")
            first_started.set()
            assert cancel.wait(4)
            cancelled.set()
            assert release_old.wait(4)
            heartbeat(100, "过期回执", "过期片段")
            return WorkerRunOutput("过期回执", "旧轮结果")
        heartbeat(80, "接力成功")
        return WorkerRunOutput("接力成功", "新轮结果")

    kernel = build(executor, timeout_s=100, stall_timeout_s=5, max_recoveries=1)
    task_id, = kernel.dispatch("调研一篇论文", project_id="watchdog-project", auto_split=False)["task_ids"]
    assert first_started.wait(3)
    try:
        before = kernel.get_task(task_id)
        assert kernel.watchdog_sweep(now=before["last_heartbeat_ts"] + 5)["actions"] == []
        action, = kernel.watchdog_sweep(now=before["last_heartbeat_ts"] + 6)["actions"]
        assert action == {"task_id": task_id, "detection": "stall_detected", "action": "auto_recovered",
                          "from_provider": "minimax_code", "to_provider": "claude_code"}
        assert cancelled.wait(3)
        task = await_task(kernel, task_id, "completed", reclaimed=True)
        assert task["attempt"] == 1 and task["result_markdown"] == "新轮结果"
        assert calls[0][:2] == ("minimax_code", 0) and calls[1][:2] == ("claude_code", 1)
        assert calls[0][2] != calls[1][2]
    finally:
        release_old.set()
    kernel.close()
    assert not calls[0][2].exists()
    assert all("过期" not in msg["content"] for msg in kernel.store.list_messages(task_id))
    task_report, = kernel.store.project_runtime("watchdog-project")
    assert [(run["status"], run["error_kind"]) for run in task_report["runs"]] == [
        ("completed", ""), ("interrupted", "stall_detected"),
    ]

    entered_first, entered_next = Event(), Event()

    def hung(task, workspace, heartbeat, cancel):
        (entered_first if task.attempt == 0 else entered_next).set()
        cancel.wait(4)
        return WorkerRunOutput("过期结果")

    service = build(hung, timeout_s=10, stall_timeout_s=5, max_recoveries=1)
    task_id, = service.dispatch("复核旧实验", auto_split=False)["task_ids"]
    assert entered_first.wait(3)
    start = service.get_task(task_id)["started_ts"]
    assert service.watchdog_sweep(now=start + 11)["actions"][0]["action"] == "auto_recovered"
    assert entered_next.wait(3)
    start = service.get_task(task_id)["started_ts"]
    escalation, = service.watchdog_sweep(now=start + 11)["actions"]
    assert (escalation["detection"], escalation["action"]) == ("timeout_detected", "escalated")
    assert service.get_task(task_id)["status"] == "needs_attention"
    item, = service.list_approvals()
    assert item["task_id"] == task_id and item["risk_level"] == "high"
    assert service.watchdog_sweep(now=start + 50)["actions"] == []
    assert [entry["action"] for entry in service.watchdog_status()["recent_log"][:4]] == [
        "escalated", "timeout_detected", "auto_recovered", "timeout_detected",
    ]


def test_revision_requires_note_and_preserves_worktree_for_same_worker(build, repo):
    notes = []

    def executor(task, workspace, heartbeat, cancel):
        notes.append(task.followups)
        file = workspace / "experiment.py"
        if task.followups:
            assert file.read_text(encoding="utf-8") == "sample = 2\n"
        sample = 3 if task.followups else 2
        file.write_text(f"sample = {sample}\n", encoding="utf-8")
        return WorkerRunOutput(f"样本 {sample}", f"# 试验 {sample}")

    kernel = build(executor)
    task_id, = kernel.dispatch("修改实验代码", repo_dir=str(repo), auto_split=False)["task_ids"]
    first = await_task(kernel, task_id, "waiting_approval")
    item, = kernel.list_approvals()
    with client_for(kernel) as client:
        url = f"{PREFIX}/approvals/{item['approval_id']}/decide"
        invalid = client.post(url, json={"decision": "request_revision", "note": "  "})
        assert invalid.status_code == 422 and invalid.headers["Cache-Control"] == "no-store"
        assert kernel.list_approvals()[0]["approval_id"] == item["approval_id"]
        response = client.post(url, json={"decision": "request_revision", "note": "将样本量改为 3"})
        assert response.status_code == 200
        assert response.json()["approval"]["status"] == "revision_requested"
        latest = await_task(kernel, task_id, "waiting_approval")
        new, = kernel.list_approvals()
        assert new["approval_id"] != item["approval_id"] and new["task_id"] == task_id
        assert "+sample = 3" in new["diff_preview"] and "deliverable.md" not in new["diff_preview"]
        assert latest["workspace_path"] == first["workspace_path"]
        assert Path(latest["artifacts"][0]).read_text(encoding="utf-8") == "# 试验 3"
        assert notes == [(), ("将样本量改为 3",)]
        assert client.post(f"{PREFIX}/approvals/{new['approval_id']}/decide", json={"decision": "reject"}).status_code == 200
    assert git(repo, "status", "--porcelain") == ""


def test_crash_recovery_and_cross_origin_no_store(build):
    kernel = build(lambda *args: WorkerRunOutput("已完成"))
    task_id, = kernel.dispatch("文献调研", auto_split=False)["task_ids"]
    await_task(kernel, task_id, "completed", reclaimed=True)
    kernel.close()
    # 保留原事件与外键，模拟进程在下一轮处于 running 时突然退出。
    with kernel.store._write() as db:
        db.execute("UPDATE worker_tasks SET status='running', finished_ts=NULL, workspace_path='', workspace_reclaimed=0")
    service = build(lambda *args: pytest.fail("崩溃任务必须经人工处理"))
    assert service.get_task(task_id)["status"] == "needs_attention"
    assert service.watchdog_status()["recent_log"][0]["action"] == "crash_recovered"
    assert service.recover_orphaned_tasks() == 0
    assert service.list_approvals()[0]["risk_level"] == "high"
    with client_for(service) as client:
        for method, path in (("GET", "/overview"), ("POST", "/dispatch"), ("GET", "/tasks"),
                             ("GET", f"/tasks/{task_id}"), ("POST", f"/tasks/{task_id}/cancel"),
                             ("POST", "/threads/missing/message"), ("GET", "/approvals"),
                             ("POST", "/approvals/missing/decide"), ("POST", "/watchdog/sweep"),
                             ("GET", "/watchdog/status")):
            response = client.request(method, PREFIX + path, headers={"Origin": "https://other.invalid"}, content=b"bad")
            assert response.status_code == 403 and response.headers["Cache-Control"] == "no-store"
        same_origin = client.get(f"{PREFIX}/overview", headers={"Origin": "http://testserver"})
        assert same_origin.status_code == 200 and same_origin.json()["pending_approval_count"] == 1
        assert client.get(f"{PREFIX}/watchdog/status").json()["recent_log"][0]["action"] == "crash_recovered"
        assert client.post(f"{PREFIX}/watchdog/sweep").json()["actions"] == []
        bad = client.post(f"{PREFIX}/dispatch", json={"text": " "})
        assert bad.status_code == 422 and bad.headers["Cache-Control"] == "no-store"
        missing = client.get(f"{PREFIX}/tasks/missing")
        assert missing.status_code == 404 and missing.headers["Cache-Control"] == "no-store"


def test_invalid_repo_downgrade_and_http_cancel(build, tmp_path):
    entered, stopped = Event(), Event()

    def executor(task, workspace, heartbeat, cancel):
        assert task.workspace_mode == "sandbox_dir"
        assert workspace.is_dir()
        entered.set()
        assert cancel.wait(4)
        stopped.set()
        return WorkerRunOutput("过期")

    kernel = build(executor)
    event = kernel.dispatch("修改代码文件", repo_dir=str(tmp_path / "missing"), auto_split=False)
    task_id, = event["task_ids"]
    assert entered.wait(3)
    with client_for(kernel) as client:
        assert client.get(f"{PREFIX}/tasks", params={"status": "running", "limit": 1}).json()["tasks"][0]["task_id"] == task_id
        response = client.post(f"{PREFIX}/tasks/{task_id}/cancel")
        assert response.status_code == 200 and response.json()["task"]["status"] == "cancelled"
    assert stopped.wait(3)
    await_task(kernel, task_id, "cancelled", reclaimed=True)
    assert not kernel.list_approvals()
    with closing(kernel.store._connect()) as db:
        notice, = db.execute("SELECT notice FROM router_events WHERE event_id = ?", (event["event_id"],)).fetchone()
    assert "已降级" in notice


def test_default_planner_and_model_worker_use_fenced_json_session_and_ledger(build, monkeypatch):
    keys, ledger = [], []

    class Client:
        _runtime_provider = "minimax_code"
        model = "mock-model"

        def iter_chat_full(self, system, user, *, session_key="", track_usage=True, stream_control=None, **opts):
            assert not track_usage and stream_control is not None
            keys.append(session_key)
            if not session_key:
                yield {"text": '```json\n{"tasks":[{"brief":"文献概述"}]}\n```'}
            else:
                yield {"text": "# 文献汇总"}
            yield {"done": True, "usage": {"input_tokens": 7, "output_tokens": 4, "source": "exact_api"}}

    from core import cli_agents

    monkeypatch.setattr(multi_option, "_build_client", lambda **opts: (Client(), ""))
    monkeypatch.setattr(cli_agents, "find_agent_binary", lambda provider: "/mock/agent")
    monkeypatch.setattr(superagent.usage_analytics, "record_usage", lambda *args, **opts: ledger.append((args, opts)))
    kernel = build(None)
    with client_for(kernel) as client:
        response = client.post(f"{PREFIX}/dispatch", json={"text": "整理文献", "project_id": "test"})
        assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
        event = response.json()
        assert event["planning_mode"] == "llm"
        task_id, = event["task_ids"]
        task = await_task(kernel, task_id, "completed", reclaimed=True)
    assert keys == ["", f"sa:{task_id}"]
    assert task["model_name"] == "mock-model" and task["tokens_used"] == 11
    assert Path(task["artifacts"][0]).read_text(encoding="utf-8") == "# 文献汇总"
    assert [entry[0][0] for entry in ledger] == ["superagent_router", "superagent_worker"]
    assert all(entry[0][3] == "test" and entry[0][5:8] == (7, 4, 0) for entry in ledger)


def test_default_write_worker_uses_cli_with_isolated_cwd(build, repo, monkeypatch):
    from core import cli_agents

    invoked = []

    def run_cli(provider, prompt, *, workdir, allow_write, cancel_event, on_chunk, session_key, **kwargs):
        assert provider == "minimax_code" and allow_write and not cancel_event.is_set()
        assert workdir != repo and git(workdir, "branch", "--show-current") == ""
        assert "修改实验代码" in prompt and kwargs["track_usage"] is False
        invoked.append(session_key)
        on_chunk("stdout", "实验代码已修改")
        (workdir / "experiment.py").write_text("sample = 8\n", encoding="utf-8")
        return {"ok": True, "output": "# 实验草案", "usage": {"input_tokens": 9, "output_tokens": 3}}

    monkeypatch.setattr(cli_agents, "find_agent_binary", lambda provider: "/mock/agent")
    monkeypatch.setattr(cli_agents, "run_agent_task", run_cli)
    kernel = build(None)
    task_id, = kernel.dispatch("修改实验代码", repo_dir=str(repo), auto_split=False)["task_ids"]
    task = await_task(kernel, task_id, "waiting_approval")
    assert invoked == [f"sa:{task_id}"]
    assert task["tokens_used"] == 12 and "+sample = 8" in task["diff_text"]
    assert any(message["content"] == "实验代码已修改" for message in kernel.store.list_messages(task_id))
    approval, = kernel.list_approvals()
    kernel.decide_approval(approval["approval_id"], "reject")
    assert git(repo, "status", "--porcelain") == ""


def test_queued_tasks_recover_on_startup_and_watchdog_lifecycle(build, monkeypatch):
    store = SuperAgentStore()
    service = build(lambda *args: WorkerRunOutput("占位"), store=store)
    # 事务已经落盘，但进程在把任务交给线程池之前退出。
    monkeypatch.setattr(service, "_submit", lambda task_id: None)
    task_id, = service.dispatch("文献调研", auto_split=False)["task_ids"]
    service.close()
    recovered = build(lambda *args: WorkerRunOutput("已恢复"), store=store)
    assert await_task(recovered, task_id, "completed", reclaimed=True)["result_summary"] == "已恢复"
    recovered.start_watchdog(interval_s=.01)
    assert recovered.watchdog_status()["running"]
    recovered.stop_watchdog()
    assert recovered.watchdog_status()["running"] is False


def test_restart_finishes_approved_artifact_copy_and_reclaim(build, repo, monkeypatch):
    def executor(task, workspace, heartbeat, cancel):
        (workspace / "experiment.py").write_text("sample = 4\n", encoding="utf-8")
        return WorkerRunOutput("结果", "# 新样本")

    service = build(executor)
    task_id, = service.dispatch("修改 experiment.py", repo_dir=str(repo), auto_split=False)["task_ids"]
    initial = await_task(service, task_id, "waiting_approval")
    item, = service.list_approvals()

    def unavailable(*args):
        raise OSError("模拟复制失败")

    monkeypatch.setattr(service, "_archive_approval", unavailable)
    decision = service.decide_approval(item["approval_id"], "approve")
    assert decision["status"] == "approved" and not decision["task"]["workspace_reclaimed"]
    assert Path(initial["workspace_path"]).is_dir()
    service.close()

    restarted = build(executor)
    task = await_task(restarted, task_id, "completed", reclaimed=True)
    approved, = restarted.list_approvals("approved")
    assert approved["artifacts"] == task["artifacts"]
    assert Path(approved["artifacts"][0]).read_text(encoding="utf-8") == "# 新样本"
    assert not Path(initial["workspace_path"]).exists() and git(repo, "status", "--porcelain") == ""


def test_project_runtime_keeps_failed_attempt_and_approval_after_model_relay(build, monkeypatch):
    from app.backend.research_projects import ProjectStore

    project_id = "a" * 32
    other_id = "b" * 32
    projects = ProjectStore()
    projects.create({"request_id": project_id, "title": "Active"})
    projects.create({"request_id": other_id, "title": "Unrelated"})
    attempts = []

    def executor(task, workspace, heartbeat, cancel):
        attempts.append((task.project_id, task.brief, task.provider))
        if task.provider == "minimax_code":
            raise RuntimeError("HTTP 402 insufficient_quota")
        return WorkerRunOutput("已保存交付", "# 已完成分析", model_name="reported-model",
                               actual_provider="codex_cli", execution_source="cli")

    kernel = build(executor, max_recoveries=1)
    monkeypatch.setattr(kernel, "_initial_provider", lambda: "minimax_code")
    monkeypatch.setattr(kernel, "_next_provider", lambda *args, **kwargs: "codex_cli")

    with client_for(kernel) as client:
        dispatch = kernel.dispatch("分析数据并准备提交实验", project_id=project_id, auto_split=False)
        task_id, = dispatch["task_ids"]
        await_task(kernel, task_id, "waiting_approval")
        route = f"/api/superagent/project-runtime/{project_id}"
        response = client.get(route)
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        task, = response.json()["tasks"]
        assert task["status"] == "waiting_approval" and task["channel"] == "web_ui"
        assert task["approval"]["status"] == "pending"
        current, failed = task["runs"]
        assert current["run_id"] != failed["run_id"]
        assert current["source"] == "cli" and current["actual_model"] == "reported-model"
        assert current["actual_provider"] == "codex_cli" and current["status"] == "completed"
        assert failed["requested_provider"] == "minimax_code" and failed["source"] == "unknown"
        assert failed["error_kind"] == "quota_exhausted" and failed["status"] == "failed"
        assert all(run["started_ts"] <= run["finished_ts"] for run in task["runs"])
        assert attempts[0][:2] == attempts[1][:2] and attempts[0][0] == project_id
        assert client.get(route.replace(project_id, other_id)).json()["tasks"] == []
        assert client.get(route.replace(project_id, "c" * 32)).status_code == 404
        assert client.get(route, headers={"Origin": "https://example.com"}).status_code == 403

        approval_id = task["approval"]["approval_id"]
        assert client.post(f"/api/superagent/approvals/{approval_id}/decide",
                           json={"decision": "approve"}).status_code == 200
        updated, = client.get(route).json()["tasks"]
        assert updated["status"] == "completed" and updated["approval"]["status"] == "approved"
        assert updated["runs"] == task["runs"]
        assert kernel.store.__class__(kernel.store.db_path).project_runtime(project_id)[0]["runs"] == task["runs"]


@pytest.mark.parametrize(("provider", "endpoint", "source"), [
    ("ollama", "http://127.0.0.1:11434/v1", "loopback"),
    ("ollama", "http://[::1]:11434/v1", "loopback"),
    ("openai", "https://provider.example.invalid/v1", "api"),
    ("codex_cli", "cli://codex_cli", "cli"),
])
def test_execution_source_uses_the_constructed_transport(provider, endpoint, source, monkeypatch):
    from app.backend.llm_runtime import LLMTarget

    class Client:
        def __init__(self, **kwargs):
            self.model = kwargs["model"]

    monkeypatch.setattr("skills.router.LLMClient", Client)
    monkeypatch.setattr("core.cli_agents.CLIAgentClient", Client)
    client, reason = LLMTarget(provider, "fixture-model", endpoint, "synthetic").build_client()
    assert not reason
    assert client._runtime_provider == provider
    assert client._runtime_source == source


def test_foreground_chat_defers_same_project_worker_until_the_turn_ends(build, monkeypatch, tmp_path):
    import asyncio
    from concurrent.futures import ThreadPoolExecutor

    from app.backend import chat
    from app.backend.project_chat import create_project_session
    from app.backend.research_projects import ProjectStore
    from app.backend.session import SessionStore
    from core import foreground_projects

    project_id, other_id = "a" * 32, "b" * 32
    entered, release = Event(), Event()
    executions = []

    def executor(task, workspace, heartbeat, cancel):
        executions.append(task.project_id)
        return WorkerRunOutput("Benchmark report saved", "# Verified artifact")

    async def stream(session_id, message, *args, **kwargs):
        assert foreground_projects.busy(project_id)
        entered.set()
        yield 'data: {"status":"streaming"}\n\n'
        assert await asyncio.to_thread(release.wait, 5)
        yield 'data: {"status":"done"}\n\n'

    kernel = build(executor)
    projects = ProjectStore()
    projects.create({"request_id": project_id, "title": "Foreground project"})
    projects.create({"request_id": other_id, "title": "Independent project"})
    store = SessionStore(tmp_path / "sessions")
    binding = create_project_session(store, {"project_id": project_id, "request_id": "c" * 32})
    monkeypatch.setattr(chat, "get_store", lambda: store)
    monkeypatch.setattr(chat, "stream_chat_response", stream)
    app = FastAPI()
    chat.register_chat_routes(app)
    register_superagent_routes(app, kernel=kernel, start_watchdog=False)

    with TestClient(app) as client, ThreadPoolExecutor(max_workers=1) as pool:
        holder = pool.submit(
            client.post, "/api/chat/stream", json={"session_id": binding["id"], "message": "Check the benchmark"}
        )
        try:
            assert entered.wait(3)
            held = kernel.dispatch("Summarize the benchmark", project_id=project_id, auto_split=False)
            task_id, = held["task_ids"]
            separate, = kernel.dispatch("Summarize notes", project_id=other_id, auto_split=False)["task_ids"]
            await_task(kernel, separate, "completed")
            report = client.get(f"{PREFIX}/project-runtime/{project_id}").json()["tasks"][0]
            assert report["task_id"] == task_id
            assert report["status"] == "queued" and report["pause_reason"] == "foreground_chat"
            assert report["runs"] == [] and executions == [other_id]
            kernel.watchdog_sweep()
            assert kernel.get_task(task_id)["pause_reason"] == "foreground_chat"
        finally:
            release.set()
        assert holder.result(timeout=5).status_code == 200
        assert not foreground_projects.busy(project_id)

        kernel.watchdog_sweep()
        done = await_task(kernel, task_id, "completed")
        assert done["project_id"] == project_id and done["pause_reason"] == ""
        report = client.get(f"{PREFIX}/project-runtime/{project_id}").json()["tasks"][0]
        assert len(report["runs"]) == 1 and report["runs"][0]["status"] == "completed"
        assert executions == [other_id, project_id]


def test_old_worker_store_migrates_pause_field_and_preserves_receipts(build):
    from sqlite3 import connect

    kernel = build(lambda *args: WorkerRunOutput("Report saved", "# Result"))
    project_id = "a" * 32
    task_id, = kernel.dispatch("Summarize notes", project_id=project_id, auto_split=False)["task_ids"]
    await_task(kernel, task_id, "completed", reclaimed=True)
    before, = kernel.store.project_runtime(project_id)
    kernel.close()
    with closing(connect(kernel.store.db_path)) as db, db:
        db.execute("ALTER TABLE worker_tasks DROP COLUMN pause_reason")

    migrated = SuperAgentStore(kernel.store.db_path)
    after, = migrated.project_runtime(project_id)
    assert after == before
    assert migrated.get_task(task_id)["pause_reason"] == ""


@pytest.mark.parametrize("damage", [None, "modified", "missing"])
def test_archived_delivery_recovers_after_worker_process_exits(build, tmp_path, damage):
    import json
    import sys

    project_id = "a" * 32
    marker = tmp_path / "provider-called"
    child = r"""
import os
import sys
from pathlib import Path
from threading import Event

from core.superagent import SuperAgentKernel, WorkerRunOutput

project_id, marker = sys.argv[1:]

def worker(*args):
    with Path(marker).open("a", encoding="utf-8") as stream:
        stream.write("model called\n")
    return WorkerRunOutput(
        "Report saved", "# Verified output from the original model",
        model_name="observed-model", actual_provider="minimax_code", execution_source="api",
    )

kernel = SuperAgentKernel(worker_executor=worker)
kernel._complete = lambda *args, **kwargs: os._exit(23)
kernel.dispatch("Summarize benchmark measurements", project_id=project_id, auto_split=False)
Event().wait(15)
raise RuntimeError("Worker did not reach the saved delivery")
"""
    process = run([sys.executable, "-c", child, project_id, str(marker)], capture_output=True, timeout=25)
    assert process.returncode == 23, process.stderr.decode(errors="replace")
    store = SuperAgentStore()
    task, = store.list_tasks(project_id=project_id)
    original_run_id = store.project_runtime(project_id)[0]["runs"][0]["run_id"]
    assert task["status"] == "running"
    with closing(store._connect()) as db:
        saved = db.execute(
            "SELECT output_json FROM worker_delivery_checkpoints WHERE run_id = ?", (original_run_id,),
        ).fetchone()
    path = Path(json.loads(saved[0])["artifacts"][0])
    assert path.read_text(encoding="utf-8") == "# Verified output from the original model"
    if damage == "modified":
        path.write_text("Changed archived bytes", encoding="utf-8")
    if damage == "missing":
        path.unlink()

    calls = []
    kernel = build(lambda *args: calls.append(args))
    result = kernel.get_task(task["task_id"])
    runtime, = kernel.store.project_runtime(project_id)
    receipt, = runtime["runs"]
    assert calls == []
    assert marker.read_text(encoding="utf-8").splitlines() == ["model called"]
    assert receipt["run_id"] == original_run_id
    with closing(kernel.store._connect()) as db:
        assert db.execute("SELECT count(*) FROM worker_delivery_checkpoints").fetchone()[0] == 0

    if damage is None:
        assert result["status"] == "completed"
        assert result["artifacts"] == [str(path)] and result["workspace_reclaimed"]
        assert receipt["status"] == "completed" and receipt["actual_model"] == "observed-model"
        assert receipt["source"] == "api" and kernel.list_approvals() == []
        assert any("核对上次保存的交付物" in row["content"]
                   for row in kernel.store.list_messages(task["task_id"]))
    else:
        assert result["status"] == "needs_attention" and receipt["status"] == "interrupted"
        assert "无法核对" in receipt["reason"]
        approval, = kernel.list_approvals()
        assert approval["task_id"] == task["task_id"]
