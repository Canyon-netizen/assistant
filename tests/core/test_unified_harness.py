"""Unified Editable Harness 闭环测试：双命名空间、一次性审批令牌、回滚审批、产物落盘与下一次真实执行生效。"""
from __future__ import annotations

import copy
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend.unified_harness_api import register_unified_harness_routes
from core.harness import (
    HarnessSecurityError,
    HarnessValidationError,
    PermissionApprovalRequired,
    UnifiedHarnessStore,
    run_safe_hooks,
)
from core.research_harness import build_default_research_tools, run_research_harness_stream


def test_unified_harness_workspace_isolation_approval_token_and_rollback(tmp_path):
    """验证 UI 补丁隔离、权限扩大一次性令牌、防重放、防篡改、回滚扩大权限审批与 Bundle 往返。"""
    store = UnifiedHarnessStore(db_path=tmp_path / "harness.db")
    initial = store.get_active()
    assert initial["is_factory"] is True

    # 1) UI 补丁只改 workspace，不能触及 execution，且拒绝 HTML/XSS 注入
    with pytest.raises(HarnessValidationError):
        store.apply_workspace_patch({"execution": {"allow_cli_delegation": True}})
    with pytest.raises(HarnessValidationError):
        store.apply_workspace_patch({"visual": {"brand_title": "<script>alert(1)</script>"}})

    v_ui = store.apply_workspace_patch({
        "overview_position": "left",
        "radius_scale": "rounded",
        "visual": {"density": "compact", "sidebar_width_px": 260},
        "widgets": [{"id": "tasks-1", "type": "cli_task_board", "title": "跨 CLI 任务看板", "span": 2, "config": {}}],
    })
    assert v_ui["workspace"]["overview_position"] == "left"
    assert v_ui["workspace"]["widgets"][0]["type"] == "cli_task_board"
    assert v_ui["execution"] == initial["execution"]

    # 2) 权限扩大必须触发服务端一次性审批令牌（无 token 抛 PermissionApprovalRequired）
    exec_wide = copy.deepcopy(v_ui["execution"])
    exec_wide["allow_cli_delegation"] = True
    exec_wide["max_steps"] = 10
    with pytest.raises(PermissionApprovalRequired) as exc_info:
        store.publish_version(execution=exec_wide, title="开启 CLI 委派并放宽步数")
    challenge = exc_info.value.challenge
    assert challenge["approval_token"]
    assert len(challenge["escalations"]) >= 2

    # 伪造 token 拒绝
    with pytest.raises(HarnessSecurityError):
        store.publish_version(execution=exec_wide, approval_token="forged-token-123")

    # 配置漂移（用旧 diff 的 token 提交更大权限）拒绝
    exec_wider = copy.deepcopy(exec_wide)
    exec_wider["max_steps"] = 15
    with pytest.raises(HarnessSecurityError):
        store.publish_version(execution=exec_wider, approval_token=challenge["approval_token"])

    # 正确 token 原子发布成功
    v_wide = store.publish_version(
        execution=exec_wide,
        title="批准开启 CLI 委派",
        approval_token=challenge["approval_token"],
    )
    assert v_wide["execution"]["allow_cli_delegation"] is True
    assert v_wide["execution"]["max_steps"] == 10

    # 重放已消费 token 拒绝
    with pytest.raises(HarnessSecurityError):
        store.publish_version(execution=exec_wide, approval_token=challenge["approval_token"])

    # 3) 收紧权限不需要审批；之后若再回滚到更宽权限版本，回滚同样必须触发审批令牌！
    exec_narrow = copy.deepcopy(v_wide["execution"])
    exec_narrow["allow_cli_delegation"] = False
    exec_narrow["max_steps"] = 4
    v_narrow = store.publish_version(execution=exec_narrow, title="收紧权限")
    assert v_narrow["execution"]["max_steps"] == 4

    with pytest.raises(PermissionApprovalRequired) as rb_exc:
        store.rollback(v_wide["version_id"])
    rb_token = rb_exc.value.challenge["approval_token"]
    v_restored = store.rollback(v_wide["version_id"], approval_token=rb_token)
    assert v_restored["execution"]["allow_cli_delegation"] is True
    assert v_restored["workspace"]["overview_position"] == "left"

    # 4) Bundle 导出/防篡改校验/回厂安全重置
    bundle = store.export_bundle()
    bad_bundle = copy.deepcopy(bundle)
    bad_bundle["execution"]["max_steps"] = 20
    with pytest.raises(HarnessSecurityError):
        store.import_bundle(bad_bundle)

    v_reset = store.reset_to_factory()
    assert v_reset["is_factory"] is True
    assert v_reset["workspace"]["overview_position"] == "right"


def test_edited_harness_takes_effect_on_next_real_run_and_spills_artifacts(tmp_path):
    """修改 Harness 规则后，下一次真实执行立即体现自定义指令、工具开关、Hook 与完整产物落盘，且运行中快照不可变。"""
    store = UnifiedHarnessStore(db_path=tmp_path / "live.db", artifacts_dir=tmp_path / "artifacts")
    active = store.get_active()

    # 配置：自定义身份规则 + 禁用 search_academic_web + pre_prompt Hook + 严格上下文上限
    new_exec = copy.deepcopy(active["execution"])
    new_exec["identity_prompt"] = "CUSTOM_HARNESS_IDENTITY_V2"
    new_exec["custom_rules"] = ["回答必须附带消融基线对照"]
    new_exec["tool_policies"] = {
        "search_academic_web": {
            "enabled": False,
            "allow_write": False,
            "require_approval": True,
            "max_output_chars": 4000,
            "timeout_s": 30,
        }
    }
    new_exec["context_output_cap"] = 512
    new_exec["preserve_full_output_artifact"] = True
    new_exec["hooks"] = [{
        "id": "h-remind",
        "stage": "pre_prompt",
        "action": "append_reminder",
        "enabled": True,
        "timeout_ms": 2000,
        "config": {"text": "HOOK_REMINDER_VERIFIED"},
    }]
    # 新增 Hook 触发审批
    with pytest.raises(PermissionApprovalRequired) as exc_info:
        store.publish_version(execution=new_exec, title="启用自定义规则与 Hook")
    store.publish_version(
        execution=new_exec,
        title="启用自定义规则与 Hook",
        approval_token=exc_info.value.challenge["approval_token"],
    )

    # 1) 快照不可变性（运行中不可被暗改）
    ver_hash, pinned = store.snapshot_for_run()
    assert ver_hash
    with pytest.raises(TypeError):
        pinned.max_steps = 99

    # 2) 工具注册表体现 disabled tool
    reg = build_default_research_tools({"unified_harness_store": store})
    names = {spec["name"] for spec in reg.dynamic_tool_specs()}
    assert "search_academic_web" not in names

    # 3) 真实运行流体现自定义身份、规则和 pre_prompt Hook
    seen_systems = []

    class _FakeClient:
        supports_text_tools = True

        def iter_chat_full(self, system, user, **kwargs):
            seen_systems.append(system)
            yield {"text": "已按自定义 Harness 回复", "thinking": "", "done": False}
            yield {"text": "", "thinking": "", "done": True, "completion_observed": True, "usage": {}}

    events = list(run_research_harness_stream(
        _FakeClient(), "BASE_SYSTEM", "请分析实验", context={"unified_harness_store": store}
    ))
    assert any("已按自定义 Harness 回复" in e.get("text", "") for e in events)
    assert seen_systems
    assert "CUSTOM_HARNESS_IDENTITY_V2" in seen_systems[0]
    assert "回答必须附带消融基线对照" in seen_systems[0]
    assert "HOOK_REMINDER_VERIFIED" in seen_systems[0]

    # 4) 完整输出产物落盘，截断仅作用于上下文
    big_output = "A" * 2000
    spilled = store.spill_tool_output_if_needed(big_output, cap=300, tool_name="read_paper_section")
    assert spilled["truncated"] is True
    assert len(spilled["context_text"]) <= 300
    artifact_file = Path(spilled["artifact_path"])
    assert artifact_file.is_file()
    assert artifact_file.read_text(encoding="utf-8") == big_output

    # 5) 隔离 Hook 故障隔离（错误 Hook 不拖垮正常 Hook）
    out_payload, traces = run_safe_hooks([
        {"id": "bad", "stage": "pre_prompt", "action": "redact_patterns", "enabled": True,
         "timeout_ms": 500, "config": {"patterns": ["[invalid-regex"]}},
        {"id": "good", "stage": "pre_prompt", "action": "tag_metadata", "enabled": True,
         "timeout_ms": 2000, "config": {"tags": {"env": "verified"}}},
    ], "pre_prompt", {"text": "hello"})
    assert traces[0]["status"] == "error"
    assert traces[1]["status"] == "ok"
    assert out_payload["metadata"]["env"] == "verified"


def test_unified_harness_http_api_flow(tmp_path):
    """验证 /api/unified-harness/* HTTP 409 审批挑战、跨源 403 阻断与正常发布/回滚。"""
    store = UnifiedHarnessStore(db_path=tmp_path / "api_harness.db")
    app = FastAPI()
    register_unified_harness_routes(app, store=store)
    client = TestClient(app, base_url="http://127.0.0.1:7860")
    headers = {"Origin": "http://127.0.0.1:7860"}

    r_get = client.get("/api/unified-harness/active")
    assert r_get.status_code == 200
    active = r_get.json()["active"]

    # 跨源写请求被拒
    assert client.post("/api/unified-harness/workspace/patch",
                       headers={"Origin": "https://evil.example"},
                       json={"workspace_patch": {"radius_scale": "sharp"}}).status_code == 403

    # UI 补丁无需审批直接生效
    r_ws = client.post("/api/unified-harness/workspace/patch", headers=headers,
                       json={"workspace_patch": {"radius_scale": "sharp", "overview_position": "hidden"}})
    assert r_ws.status_code == 200
    assert r_ws.json()["version"]["workspace"]["radius_scale"] == "sharp"

    # 执行权限扩大先返回 409 + challenge，再凭一次性 token 成功
    wider = copy.deepcopy(active["execution"])
    wider["max_steps"] = 12
    r_409 = client.post("/api/unified-harness/publish", headers=headers, json={"execution": wider})
    assert r_409.status_code == 409
    token = r_409.json()["challenge"]["approval_token"]

    r_ok = client.post("/api/unified-harness/publish", headers=headers,
                       json={"execution": wider, "approval_token": token})
    assert r_ok.status_code == 200
    assert r_ok.json()["version"]["execution"]["max_steps"] == 12


def test_harness_hardening_reset_tool_policies_post_tool_hook_default_store_and_widget_order(tmp_path, monkeypatch):
    """回归：reset_to_factory 保留禁用工具且运行态生效、默认 store 触发落盘与 post_tool Hook、混合 Widget 保序与工具删除预览。"""
    import core.harness as harness_pkg
    from core.harness.models import sanitize_workspace_config
    from core.research_harness import ResearchTool, _apply_execution_harness_to_tools

    # 1) 混合基础与扩展 Widget 保持原顺序，同时去重并限制 <= 16
    ws = sanitize_workspace_config({
        "widgets": [
            {"id": "w-ext-1", "type": "cli_task_board", "title": "任务板", "span": 2, "config": {}},
            {"id": "w-std-1", "type": "idea_blueprints", "title": "蓝图", "span": 1, "config": {}},
            {"id": "w-ext-2", "type": "custom_markdown", "title": "笔记", "span": 1, "config": {"text": "hi"}},
            {"id": "w-ext-1", "type": "cli_task_board", "title": "重复项", "span": 1, "config": {}},
        ]
    })
    assert [w["id"] for w in ws["widgets"]] == ["w-ext-1", "w-std-1", "w-ext-2"]

    many = [{"id": f"m-{i}", "type": "custom_markdown", "title": f"M{i}", "span": 1, "config": {}} for i in range(25)]
    ws_capped = sanitize_workspace_config({"widgets": many})
    assert len(ws_capped["widgets"]) == 16

    # 2) reset_to_factory 保留已禁用工具且 is_factory=False，确保运行态不跳过约束
    store = UnifiedHarnessStore(db_path=tmp_path / "hardening.db", artifacts_dir=tmp_path / "hard_artifacts")
    monkeypatch.setattr(harness_pkg, "get_unified_harness_store", lambda: store)

    exec_cfg = copy.deepcopy(store.get_active()["execution"])
    exec_cfg["tool_policies"] = {
        "search_academic_web": {
            "enabled": False,
            "allow_write": False,
            "require_approval": True,
            "max_output_chars": 4000,
            "timeout_s": 30,
        }
    }
    exec_cfg["safe_skills"] = ["nonexistent_only_skill"]
    exec_cfg["context_output_cap"] = 300
    exec_cfg["hooks"] = [{
        "id": "h-post-redact",
        "stage": "post_tool",
        "action": "redact_patterns",
        "enabled": True,
        "timeout_ms": 2000,
        "config": {"patterns": [r"SECRET_TOKEN_[0-9]+"]},
    }]
    with pytest.raises(PermissionApprovalRequired) as exc_info:
        store.publish_version(execution=exec_cfg, title="配置禁用工具与 post_tool Hook")
    store.publish_version(
        execution=exec_cfg,
        title="配置禁用工具与 post_tool Hook",
        approval_token=exc_info.value.challenge["approval_token"],
    )

    # 生产默认 store 路径（不手动传 unified_harness_store）：safe_skills 不回退放行全部内置技能，post_tool Hook + 产物落盘均生效
    reg = build_default_research_tools({})
    names = {spec["name"] for spec in reg.dynamic_tool_specs()}
    assert "search_academic_web" not in names
    assert "run_research_skill" not in names

    from core.research_harness import _ToolResult
    dummy_tool = ResearchTool(
        "dummy_reader", "读取测试", "测试工具", {"type": "object", "properties": {}},
        lambda: _ToolResult("前文 SECRET_TOKEN_42 " + ("X" * 600), "ok", True),
        True, 2000,
    )
    _, pinned = store.snapshot_for_run()
    wrapped = _apply_execution_harness_to_tools([dummy_tool], pinned, store=store)[0]
    res = wrapped.handler()
    assert "SECRET_TOKEN_42" not in res.output
    assert "[REDACTED]" in res.output
    assert "[完整输出:" in res.output

    # 全量 execution 预览准确体现工具策略删除
    app = FastAPI()
    register_unified_harness_routes(app, store=store)
    client = TestClient(app, base_url="http://127.0.0.1:7860")
    exec_deleted_tool = copy.deepcopy(store.get_active()["execution"])
    exec_deleted_tool["tool_policies"] = {}
    r_prev = client.post(
        "/api/unified-harness/preview",
        headers={"Origin": "http://127.0.0.1:7860"},
        json={"execution": exec_deleted_tool},
    )
    assert r_prev.status_code == 200
    assert "tool_policies" in r_prev.json()["preview"]["diff_summary"]["execution"]
    assert r_prev.json()["preview"]["diff_summary"]["execution"]["tool_policies"]["after"] == {}

    # reset_to_factory 保留禁用工具，不将 is_factory 标为 True，且生产默认解析仍屏蔽该工具
    v_reset = store.reset_to_factory()
    assert v_reset["is_factory"] is False
    assert v_reset["execution"]["tool_policies"]["search_academic_web"]["enabled"] is False
    reg_after_reset = build_default_research_tools({})
    assert "search_academic_web" not in {spec["name"] for spec in reg_after_reset.dynamic_tool_specs()}
