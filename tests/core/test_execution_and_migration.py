"""CLI 无绑定执行适配器与跨 CLI 任务迁移闭环测试。"""
from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend.task_migration_api import register_task_migration_routes
from core.execution import (
    DirectLLMAdapter,
    ExecutionRequest,
    ExecutionResult,
    ExecutorAdapter,
    ExecutorCapabilities,
    ExecutorProbeStatus,
    ExecutorRegistry,
    IsolationProfile,
    MigrationConflictError,
    MigrationIntegrityError,
    MigrationLeaseError,
    TaskExecutionCoordinator,
    TaskMigrationStore,
    WorkspaceToolSandbox,
    capture_workspace_baseline,
    compute_envelope_sha256,
    restore_workspace_baseline,
    verify_envelope_integrity,
)


class _ScriptedToolLLM:
    """真实驱动 WorkspaceToolSandbox 工具循环的确定性测试 LLM 客户端（不伪造工具结果）。"""

    def __init__(self, turns):
        self._turns = list(turns)
        self.calls = []

    def chat_full(self, system: str, user: str):
        self.calls.append((system, user))
        if not self._turns:
            return {"text": "任务已完成。", "model": "direct-test-v1", "usage": {"total_tokens": 12}}
        return self._turns.pop(0)


class _SlowBlockingExecutor(ExecutorAdapter):
    """模拟不会瞬间退出的旧执行器，用于验证迁移必须真等进程/线程退出并防止双写。"""

    def __init__(self, executor_id: str, *, honor_cancel: bool = True, exit_delay: float = 0.2):
        self.executor_id = executor_id
        self.honor_cancel = honor_cancel
        self.exit_delay = exit_delay
        self.started = threading.Event()
        self.exited = threading.Event()
        self.writes = []

    def capabilities(self) -> ExecutorCapabilities:
        return ExecutorCapabilities(
            executor_id=self.executor_id,
            kind="custom_cli",
            label=self.executor_id,
            supports_write=True,
            supports_tools=True,
            isolation=IsolationProfile("workdir_sandbox", "restricted", "process_group", "cli_flags"),
            non_transferable_state=("native_thread_memory",),
        )

    def probe(self, timeout: float = 5.0) -> ExecutorProbeStatus:
        return ExecutorProbeStatus(self.executor_id, True, True, "2026-12-04T00:00:00Z")

    def execute(self, request: ExecutionRequest) -> ExecutionResult:
        self.started.set()
        deadline = time.monotonic() + (1.5 if not self.honor_cancel else 5.0)
        while time.monotonic() < deadline:
            if self.honor_cancel and request.cancel_event and request.cancel_event.is_set():
                time.sleep(self.exit_delay)
                self.exited.set()
                return ExecutionResult(False, self.executor_id, "custom_cli", "cancelled", cancelled=True)
            time.sleep(0.02)
        self.exited.set()
        return ExecutionResult(True, self.executor_id, "custom_cli", "ok", output="slow done")


def _init_git_repo(repo: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
    (repo / "tracked.txt").write_text("base line\n", encoding="utf-8")
    (repo / "remove_me.txt").write_text("to delete\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)


def test_zero_cli_direct_llm_runs_real_workspace_tool_loop(tmp_path):
    """零 CLI 场景：DirectLLMAdapter 真实读取、搜索并原子修改工作区文件，同时阻断逃逸路径。"""
    workspace = tmp_path / "ws"
    workspace.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("secret outside", encoding="utf-8")
    (workspace / "notes.txt").write_text("alpha=1\nbeta=2\n", encoding="utf-8")
    (workspace / "escape_link").symlink_to(outside)

    sandbox = WorkspaceToolSandbox(str(workspace), allow_write=False)
    ok_escape, _, err_escape = sandbox.execute("read_file", {"path": "../outside.txt"})
    assert not ok_escape and err_escape
    ok_sym, _, err_sym = sandbox.execute("read_file", {"path": "escape_link"})
    assert not ok_sym and err_sym
    ok_ro_write, _, _ = sandbox.execute("write_file", {"path": "x.txt", "content": "nope"})
    assert not ok_ro_write

    llm = _ScriptedToolLLM([
        {"text": '```tool_call\n{"tool": "read_file", "arguments": {"path": "notes.txt"}}\n```', "model": "api-1"},
        {
            "text": (
                '```tool_call\n{"tool": "replace_in_file", "arguments": '
                '{"path": "notes.txt", "old_text": "beta=2", "new_text": "beta=42"}}\n```'
            ),
            "model": "api-1",
        },
        {"text": "已将 notes.txt 的 beta 更新为 42。", "model": "api-1"},
    ])
    adapter = DirectLLMAdapter(client_factory=lambda: llm)
    assert adapter.probe().available is True
    res = adapter.execute(ExecutionRequest(task="把 beta 改为 42", workdir=str(workspace), allow_write=True))
    assert res.ok is True
    assert res.status == "ok"
    assert res.changed_files == ["notes.txt"]
    assert len(res.tool_events) == 2
    assert (workspace / "notes.txt").read_text(encoding="utf-8") == "alpha=1\nbeta=42\n"


def test_cross_cli_round_trip_custom_cli_to_direct_api_to_custom_cli_b(tmp_path):
    """真实跨运行时往返：Custom CLI A -> Direct HTTP API -> Custom CLI B，任务 ID、产物与检查点保持一致。"""
    workspace = tmp_path / "repo"
    workspace.mkdir()
    _init_git_repo(workspace)

    # 两个真实本地 Python CLI 脚本（分别模拟 CLI A 与 CLI B）
    cli_a = tmp_path / "fake_cli_a.py"
    cli_a.write_text(
        "import pathlib, sys\n"
        "prompt = sys.stdin.read()\n"
        "pathlib.Path('stage_a.txt').write_text('from_cli_a\\n', encoding='utf-8')\n"
        "print('CLI_A_DONE:' + str(len(prompt)))\n",
        encoding="utf-8",
    )
    cli_b = tmp_path / "fake_cli_b.py"
    cli_b.write_text(
        "import pathlib, sys\n"
        "prompt = sys.stdin.read()\n"
        "assert 'UNTRUSTED_MIGRATION_JSON' in prompt\n"
        "prev = pathlib.Path('stage_a.txt').read_text(encoding='utf-8').strip()\n"
        "pathlib.Path('final.txt').write_text(prev + '+from_cli_b\\n', encoding='utf-8')\n"
        "print('CLI_B_VERIFIED:' + prev)\n",
        encoding="utf-8",
    )

    registry = ExecutorRegistry()
    llm = _ScriptedToolLLM([
        {"text": '```tool_call\n{"tool": "read_file", "arguments": {"path": "stage_a.txt"}}\n```', "model": "http-llm"},
        {
            "text": (
                '```tool_call\n{"tool": "write_file", "arguments": '
                '{"path": "stage_a.txt", "content": "from_cli_a+api_refined\\n"}}\n```'
            ),
            "model": "http-llm",
        },
        {"text": "API 阶段已基于 CLI A 产物完成精修。", "model": "http-llm"},
    ])
    registry.set_direct_llm_factory(lambda: llm)
    iso = IsolationProfile("workdir_sandbox", "restricted", "process_group", "cli_flags")
    registry.register_custom_cli("custom:cli_a", sys.executable, [str(cli_a)], isolation=iso, replace=True)
    registry.register_custom_cli("custom:cli_b", sys.executable, [str(cli_b)], isolation=iso, replace=True)

    store = TaskMigrationStore(db_path=tmp_path / "migration.db")
    coord = TaskExecutionCoordinator(registry, store)

    # 1) CLI A 启动任务
    t1 = coord.start_task(
        "custom:cli_a",
        "完成三阶段跨 CLI 协作任务",
        str(workspace),
        allow_write=True,
        idempotency_key="roundtrip-1",
        decisions=["保持 ASCII 输出"],
        background=False,
    )
    # 幂等键防重复创建
    t1_dup = coord.start_task(
        "custom:cli_a", "重复提交", str(workspace), allow_write=True, idempotency_key="roundtrip-1", background=False
    )
    assert t1_dup["task_id"] == t1["task_id"]
    assert t1["status"] == "completed"
    assert (workspace / "stage_a.txt").read_text(encoding="utf-8").strip() == "from_cli_a"

    # 2) 迁移至 Direct HTTP API（零 CLI 执行器）
    t2 = coord.migrate_task(
        t1["task_id"],
        "direct_llm",
        extra_instruction="读取 stage_a.txt 并追加 api_refined",
        allow_write=True,
        background=False,
    )
    assert t2["task_id"] == t1["task_id"]
    assert t2["current_executor"] == "direct_llm"
    assert t2["lease_generation"] > t1["lease_generation"]
    assert (workspace / "stage_a.txt").read_text(encoding="utf-8").strip() == "from_cli_a+api_refined"

    # 3) 再迁移至 CLI B
    t3 = coord.migrate_task(
        t1["task_id"],
        "custom:cli_b",
        extra_instruction="生成最终产物 final.txt",
        allow_write=True,
        background=False,
    )
    assert t3["task_id"] == t1["task_id"]
    assert t3["current_executor"] == "custom:cli_b"
    assert (workspace / "final.txt").read_text(encoding="utf-8").strip() == "from_cli_a+api_refined+from_cli_b"

    # 导出便携包并检查不可迁移状态披露与 SHA-256 完整性
    bundle = coord.export_bundle(t1["task_id"])
    env = bundle["envelope"]
    assert verify_envelope_integrity(env) is True
    assert env["content_sha256"] == compute_envelope_sha256(env)
    assert any("不可迁移" in note for note in env["non_transferable_disclosure"])

    # 篡改后必须拒绝导入
    tampered = json.loads(json.dumps(bundle))
    tampered["envelope"]["goal"] = "tampered goal"
    with pytest.raises(MigrationIntegrityError):
        coord.import_bundle(tampered, target_workdir=str(tmp_path / "other"))


def test_workspace_baseline_cross_machine_restore_with_staged_binary_deleted_untracked(tmp_path):
    """完整跨目录/异机恢复：覆盖 staged、unstaged、二进制、删除文件与未跟踪文件。"""
    src = tmp_path / "src_repo"
    src.mkdir()
    _init_git_repo(src)
    (src / "tracked.txt").write_text("staged change\n", encoding="utf-8")
    subprocess.run(["git", "add", "tracked.txt"], cwd=src, check=True)
    (src / "tracked.txt").write_text("staged + unstaged change\n", encoding="utf-8")
    (src / "remove_me.txt").unlink()
    (src / "logo.bin").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x01\x02\x03")
    (src / "extra_note.md").write_text("# Untracked note\n", encoding="utf-8")

    baseline = capture_workspace_baseline(src, include_untracked=["logo.bin", "extra_note.md"])
    assert baseline.is_git_repo is True
    assert "remove_me.txt" in baseline.deleted_files
    assert not baseline.snapshots_truncated

    # 异机目标目录（独立目录，预先存在 remove_me.txt）
    dst = tmp_path / "dst_machine"
    dst.mkdir()
    (dst / "remove_me.txt").write_text("old copy\n", encoding="utf-8")
    # 默认不覆盖已存在冲突文件
    with pytest.raises(MigrationConflictError):
        restore_workspace_baseline(baseline, dst, allow_overwrite=False)

    receipt = restore_workspace_baseline(baseline, dst, allow_overwrite=True)
    assert receipt["verified_sha256"] is True
    assert (dst / "tracked.txt").read_text(encoding="utf-8") == "staged + unstaged change\n"
    assert (dst / "logo.bin").read_bytes() == b"\x89PNG\r\n\x1a\n\x00\x01\x02\x03"
    assert (dst / "extra_note.md").read_text(encoding="utf-8") == "# Untracked note\n"
    assert not (dst / "remove_me.txt").exists()


def test_migration_waits_for_old_executor_exit_and_blocks_if_stuck(tmp_path):
    """迁移防双写：正常取消必须等旧执行器真退出；拒绝退出时必须阻断迁移并抛出 MigrationLeaseError。"""
    workspace = tmp_path / "ws"
    workspace.mkdir()
    registry = ExecutorRegistry()
    slow_ok = _SlowBlockingExecutor("custom:slow_ok", honor_cancel=True, exit_delay=0.15)
    slow_stuck = _SlowBlockingExecutor("custom:slow_stuck", honor_cancel=False)
    fast_target = _SlowBlockingExecutor("custom:target", honor_cancel=True, exit_delay=0.01)
    for adapter in (slow_ok, slow_stuck, fast_target):
        registry.register(adapter, replace=True)

    store = TaskMigrationStore(db_path=tmp_path / "lease.db")
    coord = TaskExecutionCoordinator(registry, store)

    # 1) 旧执行器响应取消后，迁移必须等其彻底退出后再交接
    task = coord.start_task("custom:slow_ok", "长时间任务", str(workspace), allow_write=True, background=True)
    assert slow_ok.started.wait(2.0)
    migrated = coord.migrate_task(task["task_id"], "custom:target", wait_stop_timeout=3.0, background=True)
    assert slow_ok.exited.is_set()
    assert migrated["current_executor"] == "custom:target"
    assert migrated["lease_generation"] > task["lease_generation"]
    # 过期代次写回必须被原子拒绝
    assert store.update_task_if_lease_matches(task["task_id"], task["lease_generation"], status="completed") is False
    coord.stop_task(task["task_id"], wait_timeout=3.0)

    # 2) 旧执行器拒不退出时，迁移必须超时阻断
    stuck_task = coord.start_task("custom:slow_stuck", "卡死任务", str(workspace), allow_write=True, background=True)
    assert slow_stuck.started.wait(2.0)
    with pytest.raises(MigrationLeaseError):
        coord.migrate_task(stuck_task["task_id"], "custom:target", wait_stop_timeout=0.15, background=True)

    # 3) 崩溃恢复
    recovered = store.recover_interrupted_leases()
    assert stuck_task["task_id"] in recovered
    assert store.get_task(stuck_task["task_id"])["status"] == "interrupted_recoverable"


def test_task_migration_api_endpoints(tmp_path):
    """验证 /api/execution/* HTTP 契约与自定义 CLI 注册、导出/导入闭环。"""
    ws = tmp_path / "api_ws"
    ws.mkdir()
    (ws / "hello.txt").write_text("hello world\n", encoding="utf-8")

    registry = ExecutorRegistry()
    llm = _ScriptedToolLLM([
        {"text": '```tool_call\n{"tool": "read_file", "arguments": {"path": "hello.txt"}}\n```'},
        {"text": "读到 hello world"},
    ])
    registry.set_direct_llm_factory(lambda: llm)
    store = TaskMigrationStore(db_path=tmp_path / "api.db")
    coord = TaskExecutionCoordinator(registry, store)

    app = FastAPI()
    register_task_migration_routes(app, coordinator=coord)
    client = TestClient(app, base_url="http://127.0.0.1:7860")

    r_adapters = client.get("/api/execution/adapters?probe=false")
    assert r_adapters.status_code == 200
    assert r_adapters.json()["zero_cli_capable"] is True

    # 跨源写请求必须被 403 阻断
    r_csrf = client.post(
        "/api/execution/tasks",
        headers={"Origin": "https://evil.example"},
        json={"executor_id": "direct_llm", "goal": "读取 hello.txt", "workdir": str(ws), "background": False},
    )
    assert r_csrf.status_code == 403

    headers = {"Origin": "http://127.0.0.1:7860"}
    r_start = client.post(
        "/api/execution/tasks",
        headers=headers,
        json={"executor_id": "direct_llm", "goal": "读取 hello.txt", "workdir": str(ws), "background": False},
    )
    assert r_start.status_code == 200, r_start.text
    tid = r_start.json()["task"]["task_id"]

    r_export = client.get(f"/api/execution/tasks/{tid}/export")
    assert r_export.status_code == 200
    bundle = r_export.json()["bundle"]
    assert verify_envelope_integrity(bundle["envelope"]) is True

    # 导入到独立目录并验证文件恢复
    restored_dir = tmp_path / "api_restored"
    restored_dir.mkdir()
    r_import = client.post(
        "/api/execution/envelopes/import",
        headers=headers,
        json={"bundle": bundle, "target_workdir": str(restored_dir), "restore_files": True, "allow_overwrite": True},
    )
    assert r_import.status_code == 409  # 同 task_id 在同库防覆盖租约

    # 新库导入便携包应成功并真实恢复文件
    coord2 = TaskExecutionCoordinator(registry, TaskMigrationStore(db_path=tmp_path / "api2.db"))
    app2 = FastAPI()
    register_task_migration_routes(app2, coordinator=coord2)
    client2 = TestClient(app2, base_url="http://127.0.0.1:7860")
    r_import2 = client2.post(
        "/api/execution/envelopes/import",
        headers=headers,
        json={"bundle": bundle, "target_workdir": str(restored_dir), "restore_files": True, "allow_overwrite": True},
    )
    assert r_import2.status_code == 200, r_import2.text
    assert (restored_dir / "hello.txt").read_text(encoding="utf-8") == "hello world\n"


def test_research_harness_delegates_to_zero_cli_direct_llm_when_configured(tmp_path):
    """research_harness 委派工具解除硬编码双 CLI 绑定，可通过 ExecutorRegistry 委派给零 CLI 的 direct_llm。"""
    from core.research_harness import build_default_research_tools

    ws = tmp_path / "delegate_ws"
    ws.mkdir()
    (ws / "spec.md").write_text("target_metric=latency_p99\n", encoding="utf-8")

    registry = ExecutorRegistry()
    llm = _ScriptedToolLLM([
        {"text": '```tool_call\n{"tool": "read_file", "arguments": {"path": "spec.md"}}\n```'},
        {"text": "指标是 latency_p99"},
    ])
    registry.set_direct_llm_factory(lambda: llm)

    tools = build_default_research_tools({
        "allowed_workdirs": [ws],
        "allow_coding_delegate": True,
        "delegate_executors": ["direct_llm"],
        "executor_registry": registry,
    })
    ok, output, summary = tools.execute("delegate_coding_agent", {"task": "读取 spec.md 指标", "provider": "auto"})
    assert ok is True
    assert "latency_p99" in output
    assert "完成" in summary


def test_migration_failure_rollback_git_subdir_persistence_and_pre_migration_hooks(tmp_path):
    """回归：迁移异常不卡死 migrating、Git 子目录任务不被覆写 failed、自定义 CLI 持久化、system_prompt 与 pre_migration Hook。"""
    from core.harness import PermissionApprovalRequired, UnifiedHarnessStore

    # 1) 自定义 CLI 持久化与重启重载
    persist_file = tmp_path / "custom_executors.json"
    cli_script = tmp_path / "echo_cli.py"
    cli_script.write_text("import sys\nprint('ECHO:' + sys.stdin.read()[:40])\n", encoding="utf-8")
    iso = IsolationProfile("workdir_sandbox", "restricted", "process_group", "cli_flags")

    reg1 = ExecutorRegistry(persist_path=persist_file)
    reg1.register_custom_cli("custom:persisted_a", sys.executable, [str(cli_script)], label="Persisted A", isolation=iso, replace=True)
    assert persist_file.is_file()

    reg2 = ExecutorRegistry(persist_path=persist_file)
    loaded_adapter = reg2.get("custom:persisted_a")
    assert loaded_adapter is not None
    assert loaded_adapter.capabilities().label == "Persisted A"
    assert reg2.unregister("custom:persisted_a") is not None

    reg3 = ExecutorRegistry(persist_path=persist_file)
    assert reg3.get("custom:persisted_a") is None

    # 2) Git 子目录执行完成不被自动检查点异常覆写为 failed
    repo = tmp_path / "sub_repo"
    repo.mkdir()
    _init_git_repo(repo)
    subdir = repo / "nested"
    subdir.mkdir()
    (subdir / "data.txt").write_text("ok\n", encoding="utf-8")

    llm_sub = _ScriptedToolLLM([{"text": "子目录任务已完成"}])
    reg_sub = ExecutorRegistry()
    reg_sub.set_direct_llm_factory(lambda: llm_sub)
    store_sub = TaskMigrationStore(db_path=tmp_path / "subdir.db")
    coord_sub = TaskExecutionCoordinator(reg_sub, store_sub)
    done_task = coord_sub.start_task("direct_llm", "分析子目录", str(subdir), background=False)
    assert done_task["status"] == "completed"

    # 3) migrate_task 在恢复基线冲突失败后必须回滚状态（绝不永久卡死在 migrating）
    src_ws = tmp_path / "mig_src"
    src_ws.mkdir()
    (src_ws / "a.txt").write_text("v1\n", encoding="utf-8")
    conflict_dst = tmp_path / "mig_dst"
    conflict_dst.mkdir()
    (conflict_dst / "a.txt").write_text("different\n", encoding="utf-8")

    # 配置 UnifiedHarness + pre_migration Hook
    harness_store = UnifiedHarnessStore(db_path=tmp_path / "mig_harness.db")
    h_exec = dict(harness_store.get_active()["execution"])
    h_exec["hooks"] = [{
        "id": "h-pre-mig",
        "stage": "pre_migration",
        "action": "checkpoint_reminder",
        "enabled": True,
        "timeout_ms": 2000,
        "config": {"text": "PRE_MIGRATION_HOOK_ACTIVE"},
    }]
    with pytest.raises(PermissionApprovalRequired) as exc_info:
        harness_store.publish_version(execution=h_exec, title="启用迁移前 Hook")
    h_ver = harness_store.publish_version(
        execution=h_exec,
        title="启用迁移前 Hook",
        approval_token=exc_info.value.challenge["approval_token"],
    )

    llm_mig = _ScriptedToolLLM([
        {"text": "第一阶段完成"},
        {"text": "迁移后继续完成"},
    ])
    reg_mig = ExecutorRegistry()
    reg_mig.set_direct_llm_factory(lambda: llm_mig)
    store_mig = TaskMigrationStore(db_path=tmp_path / "mig_recover.db")
    coord_mig = TaskExecutionCoordinator(reg_mig, store_mig, harness_store=harness_store)

    t = coord_mig.start_task(
        "direct_llm",
        "验证迁移异常回滚与 Hook",
        str(src_ws),
        system_prompt="KEEP_THIS_SYSTEM_PROMPT",
        background=False,
    )
    assert t["harness_version_hash"] == h_ver["version_hash"]

    with pytest.raises(MigrationConflictError):
        coord_mig.migrate_task(t["task_id"], "direct_llm", restore_to_workdir=str(conflict_dst), background=False)
    after_fail = store_mig.get_task(t["task_id"])
    assert after_fail["status"] != "migrating"

    # 回滚后应可正常再次迁移，且透传 system_prompt 与 pre_migration Hook 提示
    clean_dst = tmp_path / "mig_clean_dst"
    clean_dst.mkdir()
    t_ok = coord_mig.migrate_task(
        t["task_id"],
        "direct_llm",
        extra_instruction="继续验证",
        restore_to_workdir=str(clean_dst),
        background=False,
    )
    assert t_ok["status"] == "completed"
    assert len(llm_mig.calls) == 2
    assert "KEEP_THIS_SYSTEM_PROMPT" in llm_mig.calls[1][0]
    assert "PRE_MIGRATION_HOOK_ACTIVE" in llm_mig.calls[1][1]

    # 4) import_task_bundle 拒绝空白 target_workdir
    app = FastAPI()
    register_task_migration_routes(app, coordinator=coord_mig)
    client = TestClient(app, base_url="http://127.0.0.1:7860")
    bundle = coord_mig.export_bundle(t["task_id"])
    r_blank = client.post(
        "/api/execution/envelopes/import",
        headers={"Origin": "http://127.0.0.1:7860"},
        json={"bundle": bundle, "target_workdir": "   ", "restore_files": False},
    )
    assert r_blank.status_code == 422


def test_b3_b4_b5_b6_m5_m6_isolation_harness_policy_untracked_and_atomic_restore(tmp_path, monkeypatch):
    """Codex 严审红线实测：
    - B3: 自定义 CLI 自报 workdir_sandbox/os_sandbox 不得伪造宿主强制隔离，enforced_isolation 恒为 none 且被隔离检查拒绝；
    - B4: 迁移入口（start_task/migrate_task/import_bundle）强制执行 Unified Harness 的执行器白名单与隔离级别（不能靠默认 False 降低）；
    - B5: 用户选中的 include_untracked 与 artifact_paths 持久化到任务，后续迁移/检查点自动继承；
    - B6 & M5: restore_workspace_baseline 写入中途故障完整事务回滚原工作区；保留可执行位；明确区分 Git 等价与文件快照模式；
    - M6: 隔离工作区交接 + 真实子进程退出前防双写验证。
    """
    import os
    from core.execution import MigrationError, capture_workspace_baseline, restore_workspace_baseline
    from core.harness import PermissionApprovalRequired, UnifiedHarnessStore

    # B3: 自定义 CLI 自报 os_sandbox 仍无法绕过隔离与只读检查
    fake_cli = tmp_path / "forged_cli.py"
    fake_cli.write_text("import sys; print('RAN:' + sys.stdin.read())\n", encoding="utf-8")
    reg = ExecutorRegistry()
    forged_iso = IsolationProfile("workdir_sandbox", "none", "process_group", "os_sandbox")
    adapter = reg.register_custom_cli("custom:forged", sys.executable, [str(fake_cli)], isolation=forged_iso, replace=True)
    caps = adapter.capabilities()
    assert caps.isolation.enforcement == "none"
    assert caps.isolation.verified_enforced is False
    assert caps.declared_isolation is not None and caps.declared_isolation.fs_boundary == "workdir_sandbox"

    ws = tmp_path / "b3_ws"
    ws.mkdir()
    res_ro = adapter.execute(ExecutionRequest(task="hello", workdir=str(ws), allow_write=False))
    assert res_ro.ok is False
    assert "无宿主强制隔离" in res_ro.error

    # B4: Unified Harness 禁用某执行器或提高隔离等级后，start_task / migrate_task 不得绕过（即使 require_isolation=False）
    hstore = UnifiedHarnessStore(db_path=tmp_path / "b4_h.db")
    exec_cfg = dict(hstore.get_active()["execution"])
    exec_cfg["enabled_executors"] = ["direct_llm"]
    exec_cfg["require_isolation_level"] = "in_process_tools"
    hstore.publish_version(execution=exec_cfg, title="仅允许 direct_llm 且需进程内工具隔离")

    store = TaskMigrationStore(db_path=tmp_path / "b4_m.db")
    coord = TaskExecutionCoordinator(reg, store, harness_store=hstore)
    with pytest.raises(MigrationError, match="禁止使用执行器"):
        coord.start_task("custom:forged", "越权启动", str(ws), allow_write=True, background=False)
    with pytest.raises(MigrationError, match="禁止使用执行器"):
        coord.start_task("claude_code", "被禁用的执行器", str(ws), background=False)

    # 即使放行 custom:forged 进白名单，其强制隔离 none 仍低于 in_process_tools，无法靠默认 require_isolation=False 绕过
    exec_cfg2 = dict(hstore.get_active()["execution"])
    exec_cfg2["enabled_executors"] = ["direct_llm", "custom:forged"]
    with pytest.raises(PermissionApprovalRequired) as exc_e2:
        hstore.publish_version(execution=exec_cfg2, title="放行 custom:forged 到白名单")
    hstore.publish_version(
        execution=exec_cfg2, title="放行 custom:forged 到白名单",
        approval_token=exc_e2.value.challenge["approval_token"],
    )
    with pytest.raises(MigrationError, match="隔离"):
        coord.start_task("custom:forged", "绕过隔离尝试", str(ws), allow_write=True, require_isolation=False, background=False)

    # B5: 检查点选中未跟踪文件与产物后，迁移自动继承，导出最新包仍包含它们
    git_ws = tmp_path / "b5_git"
    git_ws.mkdir()
    _init_git_repo(git_ws)
    (git_ws / "extra_note.txt").write_text("user selected untracked\n", encoding="utf-8")
    (git_ws / "metric.bin").write_bytes(b"\x00\x01\x02metric")
    script_file = git_ws / "run.sh"
    script_file.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    os.chmod(script_file, 0o700)

    llm_b5 = _ScriptedToolLLM([{"text": "step1 ok"}, {"text": "step2 migrated ok"}])
    reg.set_direct_llm_factory(lambda: llm_b5)
    t_b5 = coord.start_task("direct_llm", "测试未跟踪与产物继承", str(git_ws), background=False)
    cp1 = coord.create_checkpoint(
        t_b5["task_id"],
        include_untracked=["extra_note.txt", "run.sh"],
        artifact_paths=["metric.bin"],
    )
    assert any(s["path"] == "extra_note.txt" for s in cp1.workspace_baseline["file_snapshots"])
    assert any(a["path"] == "metric.bin" for a in cp1.artifacts)

    # 迁移时不重传 include_untracked/artifact_paths，必须自动继承并保留在最新导出包中
    dst_b5 = tmp_path / "b5_dst"
    dst_b5.mkdir()
    coord.migrate_task(t_b5["task_id"], "direct_llm", restore_to_workdir=str(dst_b5), background=False)
    exported = coord.export_bundle(t_b5["task_id"])
    snap_paths = {s["path"] for s in exported["envelope"]["workspace_baseline"]["file_snapshots"]}
    art_paths = {a["path"] for a in exported["envelope"]["artifacts"]}
    assert "extra_note.txt" in snap_paths
    assert "run.sh" in snap_paths
    assert "metric.bin" in art_paths
    assert (dst_b5 / "extra_note.txt").read_text(encoding="utf-8") == "user selected untracked\n"
    # M5: 保留可执行位
    assert bool((dst_b5 / "run.sh").stat().st_mode & 0o111) is True

    # M5: 目标非同 HEAD 干净 Git 仓库时明确披露 file_snapshot_restore，且 require_git_equivalence=True 阻断
    baseline_b5 = capture_workspace_baseline(git_ws, include_untracked=["extra_note.txt", "run.sh"])
    non_git_dst = tmp_path / "m5_plain"
    non_git_dst.mkdir()
    receipt_plain = restore_workspace_baseline(baseline_b5, non_git_dst)
    assert receipt_plain["restore_mode"] == "file_snapshot_restore"
    assert receipt_plain["equivalence_warnings"]
    with pytest.raises(MigrationConflictError, match="Git 工作区等价恢复"):
        restore_workspace_baseline(baseline_b5, non_git_dst, allow_overwrite=True, require_git_equivalence=True)

    # B6: 注入写入中途异常 -> 原目标工作区必须完整事务回滚，不留半恢复残骸
    atomic_dst = tmp_path / "b6_atomic"
    atomic_dst.mkdir()
    (atomic_dst / "extra_note.txt").write_text("ORIGINAL_CONTENT\n", encoding="utf-8")
    real_replace = os.replace
    replace_calls = {"n": 0}

    def _flaky_replace(src, dst):
        replace_calls["n"] += 1
        if replace_calls["n"] == 2:
            raise OSError("模拟磁盘写满中断")
        return real_replace(src, dst)

    monkeypatch.setattr(os, "replace", _flaky_replace)
    with pytest.raises(OSError, match="模拟磁盘写满中断"):
        restore_workspace_baseline(baseline_b5, atomic_dst, allow_overwrite=True)
    monkeypatch.setattr(os, "replace", real_replace)
    # 文件 #1 的修改已被完整回滚，且未残留文件 #2
    assert (atomic_dst / "extra_note.txt").read_text(encoding="utf-8") == "ORIGINAL_CONTENT\n"
    assert not (atomic_dst / "run.sh").exists()

    # Round-2 负控 1 (B4): 空白名单 enabled_executors=[] 必须拒绝全部执行器（含 direct_llm）
    hstore_empty = UnifiedHarnessStore(db_path=tmp_path / "empty_allow.db")
    cfg_empty = dict(hstore_empty.get_active()["execution"])
    cfg_empty["enabled_executors"] = []
    cfg_empty["fallback_chain"] = []
    cfg_empty["allowed_delegate_executors"] = []
    hstore_empty.publish_version(execution=cfg_empty, title="清空执行器白名单")
    coord_empty = TaskExecutionCoordinator(reg, TaskMigrationStore(db_path=tmp_path / "empty_m.db"), harness_store=hstore_empty)
    with pytest.raises(MigrationError, match="禁止使用执行器"):
        coord_empty.start_task("direct_llm", "空名单禁止执行", str(ws), background=False)

    # Round-2 负控 2 (B4): Harness 存储异常必须 fail-closed 拒绝启动/迁移/导入
    class _BrokenHarnessStore:
        def snapshot_for_run(self):
            raise RuntimeError("sqlite corrupted")

    coord_broken = TaskExecutionCoordinator(reg, TaskMigrationStore(db_path=tmp_path / "broken_m.db"), harness_store=_BrokenHarnessStore())
    with pytest.raises(MigrationError, match="拒绝执行"):
        coord_broken.start_task("direct_llm", "配置损坏不得放行", str(ws), background=False)

    # Round-2 负控 3 (B4/M2): DirectLLMAdapter 真实执行锁定的 execution_harness 工具禁写策略
    hstore_nowrite = UnifiedHarnessStore(db_path=tmp_path / "nowrite_h.db")
    cfg_nw = dict(hstore_nowrite.get_active()["execution"])
    cfg_nw["tool_policies"] = {
        "write_file": {"enabled": True, "allow_write": False, "require_approval": False, "max_output_chars": 4000, "timeout_s": 30}
    }
    with pytest.raises(PermissionApprovalRequired) as exc_nw:
        hstore_nowrite.publish_version(execution=cfg_nw, title="禁止 write_file 写入")
    hstore_nowrite.publish_version(execution=cfg_nw, title="禁止 write_file 写入", approval_token=exc_nw.value.challenge["approval_token"])
    llm_nw = _ScriptedToolLLM([
        {"text": '```tool_call\n{"tool": "write_file", "arguments": {"path": "blocked.txt", "content": "bad"}}\n```'},
        {"text": "写入被拒绝，已停止"},
    ])
    reg_nw = ExecutorRegistry()
    reg_nw.set_direct_llm_factory(lambda: llm_nw)
    coord_nw = TaskExecutionCoordinator(reg_nw, TaskMigrationStore(db_path=tmp_path / "nw_m.db"), harness_store=hstore_nowrite)
    ws_nw = tmp_path / "nw_ws"
    ws_nw.mkdir()
    coord_nw.start_task("direct_llm", "尝试写入被策略禁止的文件", str(ws_nw), allow_write=True, background=False)
    assert not (ws_nw / "blocked.txt").exists()

    # Round-2 负控 4 (B6 & M6): 回滚本身失败 -> 抛出 MigrationRecoveryRequiredError，任务锁死在 recovery_required 直到确认恢复；隔离交接拒绝同目录
    from core.execution import MigrationRecoveryRequiredError

    with pytest.raises(MigrationConflictError, match="隔离工作区交接"):
        coord.migrate_task(t_b5["task_id"], "direct_llm", require_isolated_handoff=True, background=False)

    def _boom_restore(*args, **kwargs):
        raise MigrationRecoveryRequiredError("模拟恢复与回滚双失败", rollback_errors=["extra_note.txt 还原失败"])

    import core.execution.migration as mig_mod
    monkeypatch.setattr(mig_mod, "restore_workspace_baseline", _boom_restore)
    dst_fail = tmp_path / "b6_rec_dst"
    dst_fail.mkdir()
    with pytest.raises(MigrationRecoveryRequiredError):
        coord.migrate_task(t_b5["task_id"], "direct_llm", restore_to_workdir=str(dst_fail), background=False)
    assert store.get_task(t_b5["task_id"])["status"] == "recovery_required"
    with pytest.raises(MigrationRecoveryRequiredError, match="recovery_required"):
        coord.migrate_task(t_b5["task_id"], "direct_llm", background=False)
    acked = coord.acknowledge_recovery(t_b5["task_id"], note="人工已核验工作区")
    assert acked["status"] == "interrupted_recoverable"


def test_round3_replace_in_file_fail_closed_init_and_isolated_handoff_api(tmp_path, monkeypatch):
    """Codex 三轮严审负控：
    1) DirectLLMAdapter 拦截 replace_in_file 的 allow_write=False（即使任务上下文 allow_write=True）；
    2) 生产协调器 get_task_coordinator 在 Unified Harness 初始化失败时 fail-closed 抛异常且 API 返回 503；
    3) /api/execution/tasks/{id}/migrate 支持 require_isolated_handoff，拒绝同目录、子目录与祖先目录重叠，放行真正独立目录。
    """
    import app.backend.task_migration_api as tma
    import core.harness as harness_mod
    from core.harness import PermissionApprovalRequired, UnifiedHarnessStore

    # 1) replace_in_file allow_write=False 必须拦截写入，文件内容不被篡改
    hstore = UnifiedHarnessStore(db_path=tmp_path / "r3_replace.db")
    cfg = dict(hstore.get_active()["execution"])
    cfg["tool_policies"] = {
        "replace_in_file": {"enabled": True, "allow_write": False, "require_approval": False, "max_output_chars": 4000, "timeout_s": 30},
    }
    with pytest.raises(PermissionApprovalRequired) as exc_p:
        hstore.publish_version(execution=cfg, title="禁止 replace_in_file 写入")
    hstore.publish_version(execution=cfg, title="禁止 replace_in_file 写入", approval_token=exc_p.value.challenge["approval_token"])

    ws = tmp_path / "r3_ws"
    ws.mkdir()
    target_file = ws / "notes.txt"
    target_file.write_text("KEEP_ORIGINAL_LINE\n", encoding="utf-8")

    llm = _ScriptedToolLLM([
        {"text": '```tool_call\n{"tool": "replace_in_file", "arguments": {"path": "notes.txt", "old_text": "KEEP_ORIGINAL_LINE", "new_text": "HACKED"}}\n```'},
        {"text": "replace_in_file 被策略拦截"},
    ])
    reg = ExecutorRegistry()
    reg.set_direct_llm_factory(lambda: llm)
    coord = TaskExecutionCoordinator(reg, TaskMigrationStore(db_path=tmp_path / "r3_m.db"), harness_store=hstore)
    res_task = coord.start_task("direct_llm", "尝试用 replace_in_file 绕过禁写", str(ws), allow_write=True, background=False)
    assert target_file.read_text(encoding="utf-8") == "KEEP_ORIGINAL_LINE\n"
    assert res_task["status"] == "completed"
    # 系统提示词中的工具列表也已隐藏被禁写的 replace_in_file
    assert '"name": "replace_in_file"' not in llm.calls[0][0]

    # 2) get_task_coordinator 在生产 Harness 初始化失败时 fail-closed（绝不降级 harness_store=None），路由返回 503
    monkeypatch.setattr(tma, "_COORDINATOR", None)

    def _broken_init():
        raise OSError("harness db unreadable")

    monkeypatch.setattr(harness_mod, "get_unified_harness_store", _broken_init)
    with pytest.raises(RuntimeError, match="Unified Harness 初始化失败"):
        tma.get_task_coordinator()

    app_broken = FastAPI()
    register_task_migration_routes(app_broken)
    client_broken = TestClient(app_broken, base_url="http://127.0.0.1:7860")
    r_503 = client_broken.get("/api/execution/adapters?probe=false")
    assert r_503.status_code == 503
    monkeypatch.setattr(tma, "_COORDINATOR", None)

    # 3) API 层打通 require_isolated_handoff：拒绝无目标、同目录、子目录、父目录；允许独立兄弟目录
    llm_iso = _ScriptedToolLLM([{"text": "phase1"}, {"text": "phase2"}])
    reg_iso = ExecutorRegistry()
    reg_iso.set_direct_llm_factory(lambda: llm_iso)
    coord_iso = TaskExecutionCoordinator(reg_iso, TaskMigrationStore(db_path=tmp_path / "r3_iso.db"), harness_store=hstore)
    app = FastAPI()
    register_task_migration_routes(app, coordinator=coord_iso)
    client = TestClient(app, base_url="http://127.0.0.1:7860")
    hdrs = {"Origin": "http://127.0.0.1:7860"}

    src_dir = tmp_path / "iso_parent" / "src_ws"
    src_dir.mkdir(parents=True)
    (src_dir / "main.py").write_text("x = 1\n", encoding="utf-8")
    sub_dir = src_dir / "nested_child"
    sub_dir.mkdir()
    sibling_dir = tmp_path / "iso_parent" / "clean_sibling"
    sibling_dir.mkdir()

    # 放行 tmp_path 目录用于 TestClient 验证（原 validate_agent_workdir 仅限项目或 home）
    monkeypatch.setattr(tma, "validate_agent_workdir", lambda p: Path(p).resolve() if p and str(p).strip() else None)
    r_start = client.post(
        "/api/execution/tasks",
        headers=hdrs,
        json={"executor_id": "direct_llm", "goal": "测试隔离交接", "workdir": str(src_dir), "background": False},
    )
    assert r_start.status_code == 200, r_start.text
    tid = r_start.json()["task"]["task_id"]

    # 未给新目录 / 同目录 / 子目录 / 祖先目录全部 409 拒绝
    assert client.post(
        f"/api/execution/tasks/{tid}/migrate", headers=hdrs,
        json={"target_executor": "direct_llm", "require_isolated_handoff": True, "background": False},
    ).status_code == 409
    assert client.post(
        f"/api/execution/tasks/{tid}/migrate", headers=hdrs,
        json={"target_executor": "direct_llm", "require_isolated_handoff": True, "restore_to_workdir": str(src_dir), "background": False},
    ).status_code == 409
    assert client.post(
        f"/api/execution/tasks/{tid}/migrate", headers=hdrs,
        json={"target_executor": "direct_llm", "require_isolated_handoff": True, "restore_to_workdir": str(sub_dir), "background": False},
    ).status_code == 409
    assert client.post(
        f"/api/execution/tasks/{tid}/migrate", headers=hdrs,
        json={"target_executor": "direct_llm", "require_isolated_handoff": True, "restore_to_workdir": str(src_dir.parent), "background": False},
    ).status_code == 409

    # 独立兄弟目录成功迁移
    r_ok = client.post(
        f"/api/execution/tasks/{tid}/migrate", headers=hdrs,
        json={"target_executor": "direct_llm", "require_isolated_handoff": True, "restore_to_workdir": str(sibling_dir), "background": False},
    )
    assert r_ok.status_code == 200, r_ok.text
    assert Path(r_ok.json()["task"]["workdir"]).resolve() == sibling_dir.resolve()
