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


def test_b1_b2_m2_m3_policy_interceptor_reset_guard_budgets_and_dual_harness_sync(tmp_path, monkeypatch):
    """Codex 严审红线实测：
    - B1: allow_write=False / require_approval=True / timeout_s 在原有 allow_write=True 上下文中仍强制拦截；
    - B2: reset_to_factory 保留 allow_write=False / require_approval=True，full_reset 必须走一次性审批，出厂配置也参与运行态；
    - M2: max_tool_calls_per_step、token_budget_limit 与单例默认 store 产物落盘真实生效；
    - M3: 旧领域工作台发布/回滚/重置自动同步至 UnifiedHarnessStore.workspace 且不触及 execution。
    """
    import time
    import core.harness as harness_pkg
    from app.backend.domain_evolution_api import register_domain_evolution_routes
    from core.domain_evolution import DomainEvolutionEngine, DomainEvolutionStore
    from core.research_harness import ResearchTool, ResearchToolRegistry, _ToolResult

    store = UnifiedHarnessStore(db_path=tmp_path / "strict_b1.db", artifacts_dir=tmp_path / "strict_artifacts")
    monkeypatch.setattr(harness_pkg, "get_unified_harness_store", lambda: store)

    # 发布限制性策略：write_tool 禁止写入 + approval_tool 需要审批 + slow_tool 1s 超时 + 单步 1 次工具 + 50 token 预算
    exec_cfg = copy.deepcopy(store.get_active()["execution"])
    exec_cfg["tool_policies"] = {
        "manage_personal_memory": {
            "enabled": True, "allow_write": False, "require_approval": False,
            "max_output_chars": 4000, "timeout_s": 30,
        },
        "search_local_papers": {
            "enabled": True, "allow_write": False, "require_approval": True,
            "max_output_chars": 4000, "timeout_s": 30,
        },
        "slow_tool": {
            "enabled": True, "allow_write": False, "require_approval": False,
            "max_output_chars": 4000, "timeout_s": 1,
        },
    }
    exec_cfg["max_tool_calls_per_step"] = 1
    exec_cfg["token_budget_limit"] = 50
    exec_cfg["context_output_cap"] = 256
    with pytest.raises(PermissionApprovalRequired) as exc_pub:
        store.publish_version(execution=exec_cfg, title="严格策略矩阵")
    store.publish_version(
        execution=exec_cfg,
        title="严格策略矩阵",
        approval_token=exc_pub.value.challenge["approval_token"],
    )

    # B1-1: 策略拒绝写入，即使原始上下文 allow_write=True 也不得执行
    called = []
    reg_write = build_default_research_tools({"allow_write": True})
    ok_w, out_w, _ = reg_write.execute("manage_personal_memory", {"action": "list"})
    assert ok_w is False
    assert "策略禁止" in out_w and "写入" in out_w

    # B1-2: require_approval=True 无审批时被拒，审批回调返回 True 时放行
    ok_a, out_a, _ = reg_write.execute("search_local_papers", {"query": "test"})
    assert ok_a is False
    assert "要求审批" in out_a

    _, pinned = store.snapshot_for_run()
    custom_reg = ResearchToolRegistry(
        [
            ResearchTool("search_local_papers", "搜索", "desc", {"type": "object", "properties": {"query": {"type": "string"}}},
                         lambda query="": (called.append(query) or _ToolResult("ok:" + query, "ok")), True, 4000),
            ResearchTool("slow_tool", "慢工具", "desc", {"type": "object", "properties": {}},
                         lambda: (time.sleep(1.4) or _ToolResult("late", "ok")), True, 4000),
        ],
        allow_write=True,
        execution_harness=pinned,
        approval_callback=lambda name, args: name == "search_local_papers",
    )
    ok_a2, out_a2, _ = custom_reg.execute("search_local_papers", {"query": "approved"})
    assert ok_a2 is True and "approved" in out_a2

    # B1-3: timeout_s 强制超时生效
    ok_t, out_t, _ = custom_reg.execute("slow_tool", {})
    assert ok_t is False and "超时" in out_t

    # M2: 单例默认 store 产物落盘 + max_tool_calls_per_step + token_budget_limit
    big_reg = ResearchToolRegistry(
        [ResearchTool("big_tool", "大输出", "desc", {"type": "object", "properties": {}},
                      lambda: _ToolResult("Z" * 1200, "ok"), True, 4000)],
        execution_harness=pinned,  # 不显式传 harness_store，走单例 store
    )
    ok_b, out_b, _ = big_reg.execute("big_tool", {})
    assert ok_b is True and "[完整输出:" in out_b

    class _NativeTwoCallsClient:
        supports_tool_loop = True
        tool_protocol = "openai"

        def __init__(self):
            self.turns = 0

        def iter_turn_with_tools(self, system, messages, tools, **kwargs):
            self.turns += 1
            if self.turns == 1:
                yield {
                    "text": "", "thinking": "", "done": True, "completion_observed": True,
                    "stop_reason": "tool_calls", "usage": {"total_tokens": 20},
                    "tool_calls": [
                        {"id": "c1", "name": "search_local_papers", "arguments": {"query": "one"}},
                        {"id": "c2", "name": "search_local_papers", "arguments": {"query": "two"}},
                    ],
                }
            else:
                yield {
                    "text": "", "thinking": "", "done": True, "completion_observed": True,
                    "stop_reason": "tool_calls", "usage": {"total_tokens": 40},
                    "tool_calls": [
                        {"id": "c3", "name": "search_local_papers", "arguments": {"query": "three"}},
                    ],
                }

    stream_events = list(run_research_harness_stream(
        _NativeTwoCallsClient(), "SYS", "USER",
        registry=custom_reg,
        context={"approved_tools": ["search_local_papers"]},
    ))
    tool_ends = [e["tool_event"] for e in stream_events if "tool_event" in e and e["tool_event"]["phase"] == "end"]
    assert len(tool_ends) == 2
    assert tool_ends[0]["ok"] is True
    assert tool_ends[1]["ok"] is False and "上限" in tool_ends[1]["summary"]
    final_evt = [e for e in stream_events if e.get("done")][-1]
    assert final_evt["stop_reason"] == "token_budget_exceeded"

    # B2: reset_to_factory 保留 allow_write=False 与 require_approval=True；full_reset 必须走一次性审批令牌
    v_safe_reset = store.reset_to_factory()
    assert v_safe_reset["execution"]["tool_policies"]["manage_personal_memory"]["allow_write"] is False
    assert v_safe_reset["execution"]["tool_policies"]["search_local_papers"]["require_approval"] is True
    assert v_safe_reset["execution"]["token_budget_limit"] == 50

    with pytest.raises(PermissionApprovalRequired) as exc_full:
        store.reset_to_factory(full_reset=True)
    v_full = store.reset_to_factory(full_reset=True, approval_token=exc_full.value.challenge["approval_token"])
    assert v_full["is_factory"] is True
    assert v_full["execution"]["tool_policies"] == {}

    # B2: 出厂配置也参与运行态解析（不跳过 is_factory=True）
    reg_factory = build_default_research_tools({})
    assert reg_factory._execution_harness is not None

    # M3: 双 Harness 同步：旧领域工作台 apply_preset 自动同步至 UnifiedHarnessStore.workspace，保留扩展字段，不改变 execution，且同步失败绝不静默返回 200
    store.apply_workspace_patch({"overview_position": "left", "radius_scale": "sharp", "font_scale": 1.15})
    legacy_store = DomainEvolutionStore(db_path=tmp_path / "legacy_de.db")
    legacy_engine = DomainEvolutionEngine(store=legacy_store)
    sync_app = FastAPI()
    register_domain_evolution_routes(sync_app, engine=legacy_engine, unified_store=store)
    sync_client = TestClient(sync_app, base_url="http://127.0.0.1:7860", client=("127.0.0.1", 50000))
    exec_before = copy.deepcopy(store.get_active()["execution"])
    r_preset = sync_client.post(
        "/api/harness/presets/ai_ml/apply",
        headers={"Origin": "http://127.0.0.1:7860", "Sec-Fetch-Site": "same-origin"},
        json={},
    )
    assert r_preset.status_code == 200
    assert r_preset.json().get("unified_version_id")
    ws_after = store.get_active()["workspace"]
    assert ws_after["visual"]["brand_title"] == "AI / 深度学习与大模型研究台"
    assert ws_after["overview_position"] == "left"
    assert ws_after["radius_scale"] == "sharp"
    assert ws_after["font_scale"] == 1.15
    assert store.get_active()["execution"] == exec_before

    # M3 负控：同步失败不得返回 200 ok
    class _FailingUnifiedSync:
        def sync_workspace_spec(self, *args, **kwargs):
            raise OSError("disk full")

    fail_sync_app = FastAPI()
    register_domain_evolution_routes(fail_sync_app, engine=legacy_engine, unified_store=_FailingUnifiedSync())
    fail_client = TestClient(fail_sync_app, base_url="http://127.0.0.1:7860", client=("127.0.0.1", 50000))
    r_sync_fail = fail_client.post(
        "/api/harness/presets/ai_ml/apply",
        headers={"Origin": "http://127.0.0.1:7860", "Sec-Fetch-Site": "same-origin"},
        json={},
    )
    assert r_sync_fail.status_code == 503

    # B1 一次性绑定参数审批：approve_once 仅对匹配参数生效一次，重放或篡改参数均被拒绝
    once_reg = ResearchToolRegistry(
        [ResearchTool("search_local_papers", "搜索", "desc", {"type": "object", "properties": {"query": {"type": "string"}}},
                      lambda query="": _ToolResult("ok:" + query, "ok"), True, 4000)],
        execution_harness=pinned,
    )
    once_reg.approve_once("search_local_papers", {"query": "exact"})
    ok_bad_arg, _, _ = once_reg.execute("search_local_papers", {"query": "tampered"})
    assert ok_bad_arg is False
    ok_exact, _, _ = once_reg.execute("search_local_papers", {"query": "exact"})
    assert ok_exact is True
    ok_replay, _, _ = once_reg.execute("search_local_papers", {"query": "exact"})
    assert ok_replay is False


def test_round3_write_timeout_barrier_legacy_approval_and_compensating_sync(tmp_path):
    """Codex 三轮严审负控：
    1) 写工具超时后线程未退出时，审计如实记录 timeout_stop_confirmed=False，并启用写超时屏障阻断后续写调用直至线程退出；
    2) 旧工具名 approved_tools 不能放行需要审批的写工具，写工具必须经参数绑定的 approve_once 或回调审批；
    3) domain_evolution_api 同步 Unified Harness 失败时，不仅报 503 且把旧库精准补偿回滚到上一激活版本（消除双库分裂）。
    """
    import threading
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.backend.domain_evolution_api import register_domain_evolution_routes
    from core.domain_evolution import DISCIPLINE_PRESETS, DomainEvolutionEngine, DomainEvolutionStore as LegacyStore
    from core.research_harness import ResearchTool, ResearchToolRegistry, _ToolResult

    # 1) 写超时屏障：忽略取消信号的写工具超时后，后续写调用被阻断；线程真正退出后恢复
    release = threading.Event()
    started = threading.Event()
    next_write_ran = {"count": 0}

    def _dangling_writer(content=""):
        started.set()
        release.wait(timeout=2.0)
        return _ToolResult("late_write", "late")

    def _next_writer(content=""):
        next_write_ran["count"] += 1
        return _ToolResult("next_ok", "ok")

    store = UnifiedHarnessStore(db_path=tmp_path / "r3_barrier.db")
    cfg = dict(store.get_active()["execution"])
    cfg["tool_policies"] = {
        "dangling_write": {"enabled": True, "allow_write": True, "require_approval": False, "max_output_chars": 4000, "timeout_s": 1},
        "next_write": {"enabled": True, "allow_write": True, "require_approval": True, "max_output_chars": 4000, "timeout_s": 10},
    }
    with pytest.raises(PermissionApprovalRequired) as exc_b:
        store.publish_version(execution=cfg, title="配置写超时屏障测试策略")
    store.publish_version(execution=cfg, title="配置写超时屏障测试策略", approval_token=exc_b.value.challenge["approval_token"])
    _ver_hash, pinned = store.snapshot_for_run()

    reg = ResearchToolRegistry(
        [
            ResearchTool("dangling_write", "挂起写工具", "desc", {"type": "object", "properties": {"content": {"type": "string"}}}, _dangling_writer, False, 4000),
            ResearchTool("next_write", "后续写工具", "desc", {"type": "object", "properties": {"content": {"type": "string"}}}, _next_writer, False, 4000),
        ],
        allow_write=True,
        execution_harness=pinned,
        approved_tools=["next_write"],  # 旧工具名授权：对写工具必须无效！
    )
    ok_t, _, _ = reg.execute("dangling_write", {"content": "a"}, timeout=0.06)
    assert ok_t is False
    assert started.is_set()
    timeout_entry = [e for e in reg.policy_audit_log if e["decision"] == "timeout"][-1]
    assert timeout_entry["timeout_stop_confirmed"] is False

    # 挂起写线程尚在运行，即使给 next_write 参数审批也必须被写超时屏障阻断
    reg.approve_once("next_write", {"content": "b"})
    ok_blocked, msg_blocked, summary_blocked = reg.execute("next_write", {"content": "b"})
    assert ok_blocked is False
    assert "写超时屏障阻断" in summary_blocked or "尚未确认停止" in msg_blocked
    assert next_write_ran["count"] == 0

    # 释放挂起线程并等待其真正退出
    release.set()
    for _, th in list(reg._unconfirmed_write_threads):
        th.join(timeout=2.0)

    # 2) 挂起线程已退出，但仅靠旧工具名 approved_tools=["next_write"] 不得放行需要审批的写工具
    ok_legacy_bypass, _, summary_legacy = reg.execute("next_write", {"content": "tampered"})
    assert ok_legacy_bypass is False
    assert "需要审批" in summary_legacy
    assert next_write_ran["count"] == 0

    # 使用参数绑定的 approve_once 后可精准放行一次
    reg.approve_once("next_write", {"content": "safe"})
    ok_approved, _, _ = reg.execute("next_write", {"content": "safe"})
    assert ok_approved is True
    assert next_write_ran["count"] == 1

    # 3) domain_evolution_api 同步 Unified Harness 失败时，返回 503 且旧库精准补偿回滚到上一激活版本
    preset_keys = list(DISCIPLINE_PRESETS.keys())
    first_preset, second_preset = preset_keys[0], preset_keys[1]
    legacy_engine = DomainEvolutionEngine(store=LegacyStore(db_path=tmp_path / "r3_legacy.db"))
    ok_app = FastAPI()
    register_domain_evolution_routes(ok_app, engine=legacy_engine, unified_store=store)
    ok_client = TestClient(ok_app, base_url="http://127.0.0.1:7860", client=("127.0.0.1", 50000))
    hdrs = {"Origin": "http://127.0.0.1:7860", "Sec-Fetch-Site": "same-origin"}
    r_first = ok_client.post(f"/api/harness/presets/{first_preset}/apply", headers=hdrs, json={})
    assert r_first.status_code == 200
    first_ver_id = r_first.json()["version"]["version_id"]
    assert legacy_engine.store.get_active().version_id == first_ver_id

    class _FailingSync:
        def sync_workspace_spec(self, *args, **kwargs):
            raise OSError("simulated sync failure")

    fail_app = FastAPI()
    register_domain_evolution_routes(fail_app, engine=legacy_engine, unified_store=_FailingSync())
    fail_client = TestClient(fail_app, base_url="http://127.0.0.1:7860", client=("127.0.0.1", 50000))
    r_fail = fail_client.post(f"/api/harness/presets/{second_preset}/apply", headers=hdrs, json={})
    assert r_fail.status_code == 503
    # 旧库必须已被补偿恢复回 first_preset，而非停留在未同步的 second_preset 或被清空
    assert legacy_engine.store.get_active() is not None
    assert legacy_engine.store.get_active().version_id == first_ver_id


def test_round4_cross_registry_barrier_cancel_path_wrapped_approve_once_and_consistency_fault(tmp_path, monkeypatch):
    """Codex 四轮严审精确复现与负控：
    1) 跨轮次/跨 Registry 实例共享工作区写屏障：Turn1 超时未退出 -> Turn2 新 Registry 仍阻断写入；
    2) 取消路径（StreamStopped）同样登记存活写线程并阻断后续新 Registry 写入；
    3) 经 _apply_execution_harness_to_tools 包装且在外部监督线程执行的工具，approve_once 消费一次后工作线程内正常放行且不可重放；
    4) 双库同步失败且旧库补偿本身也失败时，绝不谎报已补偿，返回 consistency_fault 并在 /active 暴露故障态。
    """
    import threading
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.backend.domain_evolution_api import register_domain_evolution_routes
    from core.domain_evolution import DISCIPLINE_PRESETS, DomainEvolutionEngine, DomainEvolutionStore as LegacyStore
    from core.research_harness import (
        ResearchTool,
        ResearchToolRegistry,
        StreamStopped,
        _ToolResult,
        _apply_execution_harness_to_tools,
    )

    ws_scope = str(tmp_path / "r4_shared_ws")

    # 1) 跨轮次/跨 Registry 写超时屏障
    rel_timeout = threading.Event()
    started_timeout = threading.Event()
    turn2_ran = {"n": 0}

    def _hang_write(content=""):
        started_timeout.set()
        rel_timeout.wait(timeout=2.0)
        return _ToolResult("late", "late")

    def _turn2_write(content=""):
        turn2_ran["n"] += 1
        return _ToolResult("t2_ok", "ok")

    t_hang = ResearchTool("hang_w", "挂起写", "desc", {"type": "object", "properties": {"content": {"type": "string"}}}, _hang_write, False, 4000)
    t_next = ResearchTool("turn2_w", "二轮写", "desc", {"type": "object", "properties": {"content": {"type": "string"}}}, _turn2_write, False, 4000)

    reg_turn1 = ResearchToolRegistry([t_hang], allow_write=True, workspace_scope=ws_scope)
    ok1, _, _ = reg_turn1.execute("hang_w", {"content": "x"}, timeout=0.06)
    assert ok1 is False and started_timeout.is_set()

    # 新建完全独立的 Turn 2 Registry（同一工作区），写调用必须仍被跨轮次写屏障阻断
    reg_turn2 = ResearchToolRegistry([t_next], allow_write=True, workspace_scope=ws_scope)
    ok2, _, sum2 = reg_turn2.execute("turn2_w", {"content": "y"})
    assert ok2 is False and "写超时屏障阻断" in sum2
    assert turn2_ran["n"] == 0

    rel_timeout.set()
    for _, th in list(reg_turn2._unconfirmed_write_threads):
        th.join(timeout=2.0)

    # 2) 取消路径（StreamStopped）同样登记存活写线程并跨 Registry 阻断写入
    rel_cancel = threading.Event()
    started_cancel = threading.Event()
    cancel_ev = threading.Event()

    def _uncancellable_write(content=""):
        started_cancel.set()
        rel_cancel.wait(timeout=2.0)
        return _ToolResult("cancelled_late", "late")

    t_cancel = ResearchTool("cancel_w", "不可取消写", "desc", {"type": "object", "properties": {"content": {"type": "string"}}}, _uncancellable_write, False, 4000)
    reg_cancel = ResearchToolRegistry([t_cancel], allow_write=True, workspace_scope=ws_scope)

    def _trigger_cancel():
        started_cancel.wait(timeout=1.0)
        cancel_ev.set()

    stopper = threading.Thread(target=_trigger_cancel, daemon=True)
    stopper.start()
    with pytest.raises(StreamStopped):
        reg_cancel.execute("cancel_w", {"content": "z"}, cancel_event=cancel_ev, timeout=5.0)
    stopper.join(timeout=1.0)
    cancel_audit = [e for e in reg_cancel.policy_audit_log if e["decision"] == "cancelled"][-1]
    assert cancel_audit["cancel_stop_confirmed"] is False

    reg_after_cancel = ResearchToolRegistry([t_next], allow_write=True, workspace_scope=ws_scope)
    ok_after, _, sum_after = reg_after_cancel.execute("turn2_w", {"content": "after_cancel"})
    assert ok_after is False and "写超时屏障阻断" in sum_after
    assert turn2_ran["n"] == 0

    rel_cancel.set()
    for _, th in list(reg_after_cancel._unconfirmed_write_threads):
        th.join(timeout=2.0)

    # 3) _apply_execution_harness_to_tools 包装 + 外部工作线程下，approve_once 必须真实放行一次且不可重放
    store = UnifiedHarnessStore(db_path=tmp_path / "r4_wrap.db")
    cfg = dict(store.get_active()["execution"])
    cfg["tool_policies"] = {
        "wrapped_write": {"enabled": True, "allow_write": True, "require_approval": True, "max_output_chars": 4000, "timeout_s": 5},
    }
    with pytest.raises(PermissionApprovalRequired) as exc_w:
        store.publish_version(execution=cfg, title="测试包装写工具单次审批")
    store.publish_version(execution=cfg, title="测试包装写工具单次审批", approval_token=exc_w.value.challenge["approval_token"])
    _vh, pinned = store.snapshot_for_run()

    wrapped_calls = {"n": 0, "thread_ids": []}

    def _real_wrapped_write(content=""):
        wrapped_calls["n"] += 1
        wrapped_calls["thread_ids"].append(threading.get_ident())
        return _ToolResult(f"written:{content}", "ok")

    raw_tool = ResearchTool("wrapped_write", "包装写", "desc", {"type": "object", "properties": {"content": {"type": "string"}}}, _real_wrapped_write, False, 4000)
    wrapped_tools = _apply_execution_harness_to_tools([raw_tool], pinned, store=store)
    reg_wrap = ResearchToolRegistry(wrapped_tools, allow_write=True, execution_harness=pinned, harness_store=store, workspace_scope=ws_scope)

    # 未审批被拒
    ok_no, _, sum_no = reg_wrap.execute("wrapped_write", {"content": "once"})
    assert ok_no is False and "需要审批" in sum_no
    # 参数绑定 approve_once 在外部监督线程内必须真实放行一次（不是被内层 threading.local 拒绝！）
    reg_wrap.approve_once("wrapped_write", {"content": "once"})
    caller_tid = threading.get_ident()
    ok_yes, out_yes, _ = reg_wrap.execute("wrapped_write", {"content": "once"})
    assert ok_yes is True and "written:once" in out_yes
    assert wrapped_calls["n"] == 1
    assert wrapped_calls["thread_ids"][0] != caller_tid, "应确实运行在外部监督工作线程中"
    # 重放必须再次拒绝
    ok_again, _, sum_again = reg_wrap.execute("wrapped_write", {"content": "once"})
    assert ok_again is False and "需要审批" in sum_again

    # 4) 双库同步失败且旧库补偿回滚同样失败 -> 绝不谎报已补偿，返回 consistency_fault 并在 /active 暴露
    preset_keys = list(DISCIPLINE_PRESETS.keys())
    legacy_engine = DomainEvolutionEngine(store=LegacyStore(db_path=tmp_path / "r4_fault.db"))
    ok_app = FastAPI()
    register_domain_evolution_routes(ok_app, engine=legacy_engine, unified_store=store)
    ok_client = TestClient(ok_app, base_url="http://127.0.0.1:7860", client=("127.0.0.1", 50000))
    hdrs = {"Origin": "http://127.0.0.1:7860", "Sec-Fetch-Site": "same-origin"}
    assert ok_client.post(f"/api/harness/presets/{preset_keys[0]}/apply", headers=hdrs, json={}).status_code == 200

    class _FailSync:
        def sync_workspace_spec(self, *args, **kwargs):
            raise OSError("unified storage offline")

    def _fail_apply_version(*args, **kwargs):
        raise OSError("legacy sqlite locked during compensation")

    fault_app = FastAPI()
    register_domain_evolution_routes(fault_app, engine=legacy_engine, unified_store=_FailSync())
    fault_client = TestClient(fault_app, base_url="http://127.0.0.1:7860", client=("127.0.0.1", 50000))
    monkeypatch.setattr(legacy_engine.store, "apply_version", _fail_apply_version)
    r_fault = fault_client.post(f"/api/harness/presets/{preset_keys[1]}/apply", headers=hdrs, json={})
    assert r_fault.status_code == 503
    assert r_fault.headers.get("X-Harness-Consistency") == "consistency_fault"
    assert "一致性故障" in r_fault.json()["detail"]
    assert "已通过版本条件校验回滚" not in r_fault.json()["detail"]

    r_active = fault_client.get("/api/harness/active", headers=hdrs)
    assert r_active.status_code == 200
    assert r_active.json()["consistency_fault"]["faulted"] is True

    # 5) Codex 五轮补充负控：项目 A 共享资源写工具（manage_personal_memory）超时未退出 -> 项目 B 写同一共享资源必须被全局屏障阻断；
    #    而工作区文件工具（write_file）按目标目录隔离，不相交目录 B 不受目录 A 阻塞、同目录/子目录受阻。
    proj_a = str(tmp_path / "proj_A")
    proj_b = str(tmp_path / "proj_B")
    rel_mem = threading.Event()
    started_mem = threading.Event()
    mem_b_ran = {"n": 0}

    def _slow_mem(action="save", key="k", value="v"):
        started_mem.set()
        rel_mem.wait(timeout=2.0)
        return _ToolResult("late_mem", "late")

    def _mem_b(action="save", key="k", value="v"):
        mem_b_ran["n"] += 1
        return _ToolResult("mem_b_ok", "ok")

    mem_schema = {"type": "object", "properties": {"action": {"type": "string"}, "key": {"type": "string"}, "value": {"type": "string"}}}
    reg_proj_a = ResearchToolRegistry(
        [ResearchTool("manage_personal_memory", "记忆A", "desc", mem_schema, _slow_mem, False, 4000)],
        allow_write=True, workspace_scope=proj_a,
    )
    reg_proj_b = ResearchToolRegistry(
        [ResearchTool("manage_personal_memory", "记忆B", "desc", mem_schema, _mem_b, False, 4000)],
        allow_write=True, workspace_scope=proj_b,
    )
    ok_ma, _, _ = reg_proj_a.execute("manage_personal_memory", {"action": "save", "key": "pref", "value": "A"}, timeout=0.06)
    assert ok_ma is False and started_mem.is_set()
    # 不同项目 B 写入共享个人记忆必须被全局屏障拦截
    ok_mb, _, sum_mb = reg_proj_b.execute("manage_personal_memory", {"action": "save", "key": "pref", "value": "B"})
    assert ok_mb is False and "写超时屏障阻断" in sum_mb
    assert mem_b_ran["n"] == 0
    rel_mem.set()
    for _, th in list(reg_proj_b._unconfirmed_write_threads):
        th.join(timeout=2.0)

    # 工作区文件工具 write_file：项目 A 超时仅阻断项目 A（及其子目录），放行独立项目 B
    rel_fa = threading.Event()
    started_fa = threading.Event()
    fb_ran = {"n": 0}

    def _slow_file_a(path="a.txt"):
        started_fa.set()
        rel_fa.wait(timeout=2.0)
        return _ToolResult("late_fa", "late")

    def _fast_file_b(path="b.txt"):
        fb_ran["n"] += 1
        return _ToolResult("fb_ok", "ok")

    f_schema = {"type": "object", "properties": {"path": {"type": "string"}}}
    reg_fa = ResearchToolRegistry([ResearchTool("write_file", "写A", "desc", f_schema, _slow_file_a, False, 4000)], allow_write=True, workspace_scope=proj_a)
    reg_fa_sub = ResearchToolRegistry([ResearchTool("write_file", "写A子", "desc", f_schema, _fast_file_b, False, 4000)], allow_write=True, workspace_scope=str(tmp_path / "proj_A" / "sub"))
    reg_fb = ResearchToolRegistry([ResearchTool("write_file", "写B", "desc", f_schema, _fast_file_b, False, 4000)], allow_write=True, workspace_scope=proj_b)

    ok_fa, _, _ = reg_fa.execute("write_file", {"path": "a.txt"}, timeout=0.06)
    assert ok_fa is False and started_fa.is_set()
    # 子目录重叠被阻断
    ok_sub, _, sum_sub = reg_fa_sub.execute("write_file", {"path": "x.txt"})
    assert ok_sub is False and "写超时屏障阻断" in sum_sub
    # 不相交目录 B 放行
    ok_fb, _, _ = reg_fb.execute("write_file", {"path": "b.txt"})
    assert ok_fb is True and fb_ran["n"] == 1
    rel_fa.set()
    for _, th in list(reg_fa._unconfirmed_write_threads):
        th.join(timeout=2.0)
