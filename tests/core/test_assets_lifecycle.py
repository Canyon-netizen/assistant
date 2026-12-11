"""Skill & Workflow 资产导入、提取、三态授权、安全防线与跨 CLI 导出闭环测试。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import assets_api
from app.backend.assets_api import register_assets_routes
from core.assets import (
    AssetConflictError,
    AssetSecurityError,
    AssetStore,
    AssetValidationError,
    discover_local_cli_skills,
    export_skill,
    export_workflow,
    extract_skill_from_messages,
    extract_skill_from_task_envelope,
    extract_workflow_from_messages,
    extract_workflow_from_task_envelope,
    preview_import_content,
    preview_import_file,
    write_exported_files,
)

SKILL_MD = """---
name: paper-audit-checklist
description: 审稿前检查实验预算、统计口径与可复现性
version: 1.2.0
license: MIT
tags:
  - research
  - audit
allowed-tools:
  - read_file
  - search_text
---

# 审稿前核查 SOP

1. 检查训练与测试集是否存在近重复泄漏。
2. 确认所有对比方法对齐计算预算与随机种子。
"""

NEXUS_WF_YAML = """name: ablation_audit_flow
description: 消融与引文联动审计
params:
  topic:
    type: string
    required: true
    description: 课题主题
steps:
  - id: search_step
    type: skill
    skill: arxiv_search
    params:
      query: "${topic}"
  - id: summarize_step
    type: prompt
    depends_on: [search_step]
    prompt: "总结检索结果并列出缺口"
"""

DIFY_JSON = json.dumps({
    "name": "dify_branch_flow",
    "workflow": {
        "graph": {
            "nodes": [
                {"id": "n1", "data": {"type": "if-else", "title": "条件分支"}},
                {"id": "n2", "data": {"type": "loop", "title": "循环重试"}},
            ]
        }
    },
})


def test_skill_import_validate_publish_three_state_and_cross_cli_roundtrip(tmp_path):
    """导入 -> 试跑校验 -> 发布 -> 三态独立启用/授权 -> 跨 CLI 导出与落盘 -> 再导入全闭环。"""
    store = AssetStore(root=tmp_path / "assets")
    preview = preview_import_content(SKILL_MD, filename="SKILL.md", source_origin="unit_test")
    assert preview.can_commit is True
    assert preview.detected_format == "skill_md"
    assert preview.asset.permissions["execution_kind"] == "prompt_instruction"

    committed = store.commit_preview(preview, conflict_policy="reject", auto_validate=False)
    assert committed["status"] == "committed"
    aid = committed["asset"]["asset_id"]
    assert committed["asset"]["lifecycle_state"] == "draft"
    assert committed["asset"]["enabled"] is False
    assert committed["asset"]["authorized"] is False

    # 同名冲突策略：reject 拒绝、rename 自动改名
    with pytest.raises(AssetConflictError):
        store.commit_preview(preview, conflict_policy="reject")
    renamed = store.commit_preview(preview, conflict_policy="rename")
    assert renamed["asset"]["asset_id"] != aid

    # 未验证前不能直接发布
    with pytest.raises(AssetValidationError):
        store.publish("skill", aid)

    # 校验试跑 -> 发布（发布后仍保持 enabled=False, authorized=False）
    validated = store.validate_and_dry_run("skill", aid)
    assert validated.lifecycle_state == "validated"
    assert validated.validation_receipt["valid"] is True

    published = store.publish("skill", aid)
    assert published.lifecycle_state == "published"
    assert published.enabled is False
    assert published.authorized is False

    # 未显式 confirm_authorization=True 不能授权
    with pytest.raises(AssetSecurityError):
        store.set_activation("skill", aid, authorized=True, confirm_authorization=False)

    activated = store.set_activation("skill", aid, enabled=True, authorized=True, confirm_authorization=True)
    assert activated.enabled is True
    assert activated.authorized is True

    # 修改正文后自动撤回授权并退回 draft，防止绕过审批
    edited = store.update_asset("skill", aid, {"body": "# 新正文\n\n更新后的安全检查条目。"})
    assert edited.lifecycle_state == "draft"
    assert edited.authorized is False

    # 跨 CLI 导出（Claude / Codex / Nexus JSON）与落盘覆写
    bundle_claude = export_skill(published, target="claude_cli")
    assert bundle_claude["filename"] == f".claude/skills/{aid}/SKILL.md"
    assert bundle_claude["loss_disclosure"]
    export_root = tmp_path / "cli_out"
    export_root.mkdir()
    written = write_exported_files(bundle_claude, export_root, allowed_roots=[export_root], overwrite=False)
    assert len(written) == 1
    written_overwrite = write_exported_files(bundle_claude, export_root, allowed_roots=[export_root], overwrite=True)
    assert len(written_overwrite) == 1

    # 导出后再导入保持规范语义且不越权
    reimported = preview_import_content(bundle_claude["content"], filename="SKILL.md")
    assert reimported.can_commit is True
    assert reimported.asset.name == published.name
    assert reimported.asset.authorized is False

    # Nexus JSON 完整无损往返
    bundle_json = export_skill(published, target="nexus_json")
    reimported_json = preview_import_content(bundle_json["content"], kind="skill")
    assert reimported_json.asset.content_sha256 == published.content_sha256


def test_workflow_formats_lossy_blocking_and_security_gates(tmp_path):
    """覆盖 Nexus YAML、Markdown SOP、Dify 节点阻断与显式有损转换、密钥拦截、YAML alias 炸弹与符号链接拒绝。"""
    store = AssetStore(root=tmp_path / "assets")

    # 1) Nexus YAML（含必填参数与 skill）：commit_preview 仅做静态校验，未真实试跑前禁止发布
    wf_prev = preview_import_content(NEXUS_WF_YAML, kind="workflow")
    assert wf_prev.can_commit is True
    wf_commit = store.commit_preview(wf_prev, registered_skills={"arxiv_search"})
    wf_id = wf_commit["asset"]["asset_id"]
    assert wf_commit["asset"]["validation_receipt"]["static_valid"] is True
    assert wf_commit["asset"]["validation_receipt"]["dry_run_ok"] is False
    assert wf_commit["asset"]["validation_receipt"]["dry_run_executed"] is False
    with pytest.raises(AssetValidationError, match="沙箱试跑"):
        store.publish("workflow", wf_id)
    # 含技能步骤且缺少真实 step_runner 时不得签发 dry_run_ok=True，也不可发布
    with pytest.raises(AssetValidationError, match="step_runner"):
        store.validate_and_dry_run("workflow", wf_id, sample_params={"topic": "diffusion"}, registered_skills={"arxiv_search"})
    wf_validated = store.validate_and_dry_run(
        "workflow", wf_id,
        sample_params={"topic": "diffusion"},
        registered_skills={"arxiv_search"},
        step_runner=lambda step, params, ctx: {"ok": True, "output": f"exec:{step['id']}:{params}"},
    )
    assert wf_validated.validation_receipt["dry_run_executed"] is True
    assert wf_validated.validation_receipt["dry_run_ok"] is True
    assert wf_validated.validation_receipt["dry_run_receipt"]["sample_inputs"]["topic"] == "diffusion"
    assert len(wf_validated.validation_receipt["dry_run_receipt"]["tool_events"]) == 2
    assert len(wf_validated.validation_receipt["dry_run_receipt"]["artifacts"]) == 2
    wf_pub = store.publish("workflow", wf_id)
    wf_yaml_export = export_workflow(wf_pub, target="nexus_yaml")
    assert "ablation_audit_flow" in wf_yaml_export["content"]
    assert wf_yaml_export["loss_disclosure"]
    wf_runbook = export_workflow(wf_pub, target="markdown_runbook")
    assert wf_runbook["loss_disclosure"]

    # 2) Markdown SOP 转 Workflow
    sop = "## Step 1 收集基线\n整理所有对比基线\n\n## Step 2 统计检验\n执行显著性检验\n"
    sop_prev = preview_import_content(sop, kind="workflow")
    assert sop_prev.can_commit is True
    assert len(sop_prev.asset.steps) == 2

    # 3) Dify/n8n 控制流节点默认阻断；显式允许有损时才可提交并逐条披露损失
    dify_blocked = preview_import_content(DIFY_JSON, kind="workflow", allow_lossy_conversion=False)
    assert dify_blocked.can_commit is False
    assert len(dify_blocked.unsupported_nodes) == 2
    with pytest.raises(AssetSecurityError):
        store.commit_preview(dify_blocked)

    dify_lossy = preview_import_content(DIFY_JSON, kind="workflow", allow_lossy_conversion=True)
    assert dify_lossy.can_commit is True
    assert len(dify_lossy.loss_disclosure) == 2

    # 4) 未知格式绝不伪装成功
    with pytest.raises(AssetValidationError):
        preview_import_content("just random unformatted gibberish without any markers", kind="workflow")

    # 5) 密钥扫描拦截
    secret_skill = "---\nname: bad-skill\n---\n使用密钥 sk-live1234567890abcdef 执行请求。\n"
    sec_prev = preview_import_content(secret_skill, filename="SKILL.md")
    assert sec_prev.secret_findings
    assert sec_prev.can_commit is False
    with pytest.raises(AssetSecurityError):
        store.commit_preview(sec_prev)

    # 6) YAML alias 炸弹阻断
    yaml_bomb = "---\nname: &a [1, 2]\ndesc: *a\n---\nbody\n"
    with pytest.raises(AssetSecurityError):
        preview_import_content(yaml_bomb, filename="SKILL.md")

    # 7) 符号链接逃逸拒绝 + 本机 CLI 目录发现
    cli_dir = tmp_path / ".claude" / "skills"
    ok_skill_dir = cli_dir / "my-skill"
    ok_skill_dir.mkdir(parents=True)
    (ok_skill_dir / "SKILL.md").write_text(SKILL_MD, encoding="utf-8")

    outside = tmp_path / "outside.md"
    outside.write_text(SKILL_MD, encoding="utf-8")
    escape_dir = cli_dir / "escape"
    escape_dir.mkdir()
    (escape_dir / "SKILL.md").symlink_to(outside)

    discovered = discover_local_cli_skills([cli_dir])
    assert len(discovered) == 1
    assert discovered[0]["source_cli"] == "claude"
    with pytest.raises(AssetSecurityError):
        preview_import_file(escape_dir / "SKILL.md", allowed_roots=[cli_dir])


def test_extraction_from_chat_and_task_envelope_and_http_api(tmp_path):
    """验证从对话与跨 CLI 任务包提取 Skill/Workflow，以及 /api/assets/* 路由契约。"""
    messages = [
        {"role": "user", "content": "请检查论文引用并验证公式，不要泄露 api_key=sk-secret99999999"},
        {
            "role": "assistant",
            "content": "已完成引文和公式检查。",
            "tool_trace": [{"skill": "citation_check", "ok": True, "summary": "全部核验"}],
        },
    ]
    sk = extract_skill_from_messages(messages, name="chat-audit")
    assert sk.can_commit is True
    assert "sk-secret" not in sk.asset.body

    wf = extract_workflow_from_messages(messages, name="chat-wf", registered_skills={"citation_check"})
    assert wf.can_commit is True
    assert any(s.get("skill") == "citation_check" for s in wf.asset.steps)

    envelope = {
        "task_id": "t-123",
        "goal": "跨 CLI 复现实验并校验指标",
        "plan_steps": ["下载基线", "运行评估"],
        "decisions": ["固定 seed=42"],
        "constraints": ["仅修改 src/"],
        "tool_events": [{"tool": "read_file", "ok": True}],
        "verification_state": {"status": "passed"},
    }
    sk_t = extract_skill_from_task_envelope(envelope, name="task-repro")
    wf_t = extract_workflow_from_task_envelope(envelope, name="task-repro-wf")
    assert sk_t.can_commit is True and sk_t.asset.source_format == "extracted_task"
    assert wf_t.can_commit is True and len(wf_t.asset.steps) >= 2

    # FastAPI 路由端到端验证
    store = AssetStore(root=tmp_path / "api_assets")
    app = FastAPI()
    register_assets_routes(
        app,
        store=store,
        allowed_scan_roots=[tmp_path],
        session_loader=lambda sid: messages,
        task_envelope_loader=lambda tid: envelope,
    )
    client = TestClient(app, base_url="http://127.0.0.1:7860")
    headers = {"Origin": "http://127.0.0.1:7860"}

    # 跨源写请求被拒
    assert client.post("/api/assets/import/preview", headers={"Origin": "https://evil.test"},
                       json={"content": SKILL_MD}).status_code == 403

    r_prev = client.post("/api/assets/import/preview", headers=headers,
                         json={"content": SKILL_MD, "filename": "SKILL.md"})
    assert r_prev.status_code == 200
    assert r_prev.json()["preview"]["can_commit"] is True

    r_commit = client.post("/api/assets/import/commit", headers=headers,
                           json={"content": SKILL_MD, "filename": "SKILL.md"})
    assert r_commit.status_code == 200
    aid = r_commit.json()["asset"]["asset_id"]

    # 静态入库后尚未试跑，禁止直接发布；必须先走真实沙箱试跑生成回执
    assert client.post(f"/api/assets/skill/{aid}/publish", headers=headers).status_code == 422
    r_val = client.post(f"/api/assets/skill/{aid}/validate", headers=headers, json={})
    assert r_val.status_code == 200
    assert r_val.json()["asset"]["validation_receipt"]["dry_run_executed"] is True
    assert r_val.json()["asset"]["validation_receipt"]["dry_run_ok"] is True
    assert client.post(f"/api/assets/skill/{aid}/publish", headers=headers).status_code == 200
    assert client.post(f"/api/assets/skill/{aid}/activation", headers=headers,
                       json={"authorized": True, "confirm_authorization": False}).status_code == 403
    assert client.post(f"/api/assets/skill/{aid}/activation", headers=headers,
                       json={"enabled": True, "authorized": True, "confirm_authorization": True}).status_code == 200

    r_ext_s = client.post("/api/assets/extract/session", headers=headers,
                          json={"session_id": "s1", "kind": "skill", "commit": True})
    assert r_ext_s.status_code == 200
    r_ext_t = client.post("/api/assets/extract/task", headers=headers,
                          json={"task_id": "t-123", "kind": "workflow", "commit": True})
    assert r_ext_t.status_code == 200

    r_exp = client.post(f"/api/assets/skill/{aid}/export", headers=headers, json={"target": "codex_cli"})
    assert r_exp.status_code == 200
    assert r_exp.json()["export"]["filename"].startswith(".codex/skills/")

    explicit_dir = tmp_path / "explicit_export"
    r_write = client.post(f"/api/assets/skill/{aid}/export", headers=headers,
                          json={"target": "skill_md", "target_dir": str(explicit_dir)})
    assert r_write.status_code == 200
    assert (explicit_dir / "SKILL.md").is_file()


def test_workflow_patch_syncs_steps_windows_fallback_and_crlf_auto_detection(tmp_path, monkeypatch):
    """回归：Workflow UI 编辑正文后可再次校验发布、Windows 无 dir_fd 回退路径、CRLF/YAML --- 自动识别与导出收口。"""
    from core.assets import importers

    store = AssetStore(root=tmp_path / "assets_reg")

    # 1) CRLF SKILL.md 与以 `---` 开头的 Nexus YAML Workflow 自动识别
    crlf_skill = SKILL_MD.replace("\n", "\r\n")
    sk_prev = preview_import_content(crlf_skill, kind="auto")
    assert sk_prev.can_commit is True
    assert sk_prev.asset.kind == "skill"

    yaml_doc_wf = "---\r\n" + NEXUS_WF_YAML.replace("\n", "\r\n")
    wf_prev = preview_import_content(yaml_doc_wf, kind="auto")
    assert wf_prev.can_commit is True
    assert wf_prev.asset.kind == "workflow"
    assert len(wf_prev.asset.steps) == 2

    # 2) Workflow 编辑正文后同步 steps/params，支持重新校验与发布；局部 permissions 更新保留 execution_kind
    committed = store.commit_preview(wf_prev, registered_skills={"arxiv_search"})
    wf_id = committed["asset"]["asset_id"]
    updated_yaml = NEXUS_WF_YAML.replace("总结检索结果并列出缺口", "总结检索结果、列出缺口并核对指标")
    edited = store.update_asset("workflow", wf_id, {
        "name": "ablation_audit_flow_v2",
        "description": "更新后描述",
        "body": updated_yaml,
        "permissions": {"requires_network": True},
    })
    assert edited.lifecycle_state == "draft"
    assert edited.permissions["execution_kind"] == "workflow_dag"
    assert edited.permissions["requires_network"] is True
    assert "核对指标" in edited.steps[1]["prompt"]

    validated = store.validate_and_dry_run(
        "workflow", wf_id,
        sample_params={"topic": "diffusion"},
        registered_skills={"arxiv_search"},
        step_runner=lambda step, params, ctx: {"ok": True, "output": f"ok:{step['id']}"},
    )
    assert validated.lifecycle_state == "validated"
    assert validated.validation_receipt["dry_run_executed"] is True
    published = store.publish("workflow", wf_id)
    assert published.lifecycle_state == "published"

    with pytest.raises(AssetSecurityError):
        store.update_asset("workflow", wf_id, {"permissions": {"execution_kind": "prompt_instruction"}})

    # 3) 模拟 Windows（无 dir_fd / O_NOFOLLOW）：读写、导出落盘与符号链接防护均正常工作
    monkeypatch.setattr(importers, "_POSIX_DIRFD", False)
    win_store = AssetStore(root=tmp_path / "win_assets")
    win_commit = win_store.commit_preview(sk_prev)
    win_id = win_commit["asset"]["asset_id"]
    loaded = win_store.get("skill", win_id)
    assert loaded is not None and loaded.name == "paper-audit-checklist"
    assert len(win_store.list_assets("skill")) == 1

    win_out = tmp_path / "win_export"
    win_out.mkdir()
    bundle = export_skill(loaded, target="claude_cli")
    written = write_exported_files(bundle, win_out, allowed_roots=[win_out], overwrite=False)
    assert len(written) == 1
    with pytest.raises(FileExistsError):
        write_exported_files(bundle, win_out, allowed_roots=[win_out], overwrite=False)
    written2 = write_exported_files(bundle, win_out, allowed_roots=[win_out], overwrite=True)
    assert len(written2) == 1

    outside = tmp_path / "win_outside.md"
    outside.write_text(SKILL_MD, encoding="utf-8")
    sym = win_out / "link.md"
    sym.symlink_to(outside)
    with pytest.raises(AssetSecurityError):
        preview_import_file(sym, allowed_roots=[win_out])

    # 4) 默认导出只允许技能与导出目录，不随测试运行位置变化。
    home = tmp_path / "home"
    app_data = tmp_path / "data"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(assets_api, "data_root", lambda: app_data)
    blocked_file = home / ".codex" / "other_output" / "SKILL.md"
    blocked_file.parent.mkdir(parents=True)
    blocked_file.write_text("existing fixture", encoding="utf-8")
    app = FastAPI()
    register_assets_routes(app, store=win_store)
    client = TestClient(app, base_url="http://127.0.0.1:7860")
    endpoint = f"/api/assets/skill/{win_id}/export"
    headers = {"Origin": "http://127.0.0.1:7860"}

    r_denied = client.post(endpoint, headers=headers, json={
        "target": "skill_md", "target_dir": str(blocked_file.parent),
    })
    assert r_denied.status_code == 403
    assert blocked_file.read_text(encoding="utf-8") == "existing fixture"

    r_cli = client.post(endpoint, headers=headers, json={"target": "codex_cli", "target_dir": str(home)})
    assert r_cli.status_code == 200
    assert (home / ".codex" / "skills" / win_id / "SKILL.md").is_file()

    export_dir = app_data / "exports"
    r_export = client.post(endpoint, headers=headers, json={"target": "skill_md", "target_dir": str(export_dir)})
    assert r_export.status_code == 200
    assert (export_dir / "SKILL.md").is_file()


def test_b7_m1_true_dry_run_receipt_and_semantic_extraction(tmp_path):
    """Codex 严审红线实测：
    - B7: 静态校验与真实沙箱试跑严格分离；缺必填参数或步骤执行失败不得产生 dry_run_ok=True；
          真实试跑产出含 inputs/version/tool_events/artifacts/assertions 的完整回执。
    - M1: 识别 DirectLLM 工具（tool + args）并自动参数化绑定，绝不将未注册专有工具隐瞒包装成无损 prompt，且真实调用 llm_client。
    """
    from pathlib import Path

    store = AssetStore(root=tmp_path / "b7_assets")
    wf_prev = preview_import_content(NEXUS_WF_YAML, kind="workflow")
    wf_id = store.commit_preview(wf_prev, registered_skills={"arxiv_search"})["asset"]["asset_id"]

    # B7-1: 缺少必填参数 topic 时试跑必须失败，不得伪造 dry_run_ok=True
    with pytest.raises(AssetValidationError, match="沙箱试跑未通过"):
        store.validate_and_dry_run(
            "workflow", wf_id, sample_params={}, registered_skills={"arxiv_search"},
            step_runner=lambda step, params, ctx: {"ok": True, "output": "ok"},
        )
    assert store.get("workflow", wf_id).lifecycle_state == "draft"

    # B7-1b: 无 step_runner 时含技能步骤的 workflow 必须被拒，不得发布
    with pytest.raises(AssetValidationError, match="step_runner"):
        store.validate_and_dry_run("workflow", wf_id, sample_params={"topic": "kv-cache"}, registered_skills={"arxiv_search"})
    with pytest.raises(AssetValidationError, match="沙箱试跑"):
        store.publish("workflow", wf_id)

    # B7-2: 步骤执行器返回失败时试跑必须失败
    with pytest.raises(AssetValidationError, match="沙箱试跑未通过"):
        store.validate_and_dry_run(
            "workflow", wf_id,
            sample_params={"topic": "kv-cache"},
            registered_skills={"arxiv_search"},
            step_runner=lambda step, params, ctx: {"ok": False, "error": "模拟步骤失败"},
        )

    # B7-3: 真实 step_runner 执行全部步骤并落盘可校验 SHA-256 产物与断言
    executed = []

    def _runner(step, params, ctx):
        executed.append((step["id"], params))
        return {"ok": True, "output": f"ran:{step['id']}:{params}"}

    validated = store.validate_and_dry_run(
        "workflow", wf_id,
        sample_params={"topic": "kv-cache"},
        registered_skills={"arxiv_search"},
        step_runner=_runner,
    )
    assert [eid for eid, _ in executed] == ["search_step", "summarize_step"]
    assert executed[0][1]["query"] == "kv-cache"
    receipt = validated.validation_receipt["dry_run_receipt"]
    assert receipt["all_passed"] is True
    assert receipt["asset_version"] == validated.version
    assert len(receipt["tool_events"]) == 2
    assert all(Path(a["path"]).is_file() for a in receipt["artifacts"])

    # M1-1: 提取识别 DirectLLM 的 tool + args 并绑定参数，且真实调用 llm_client
    llm_calls = []

    class _FakeLLM:
        def chat_full(self, system, prompt):
            llm_calls.append(prompt)
            return {"text": json.dumps({"description": "LLM整理：读取并核验实验日志", "notes": ["先核对路径"]})}

    env = {
        "task_id": "t-m1",
        "goal": "核验实验日志指标",
        "tool_events": [
            {"tool": "read_file", "arguments": {"path": "logs/train.log"}},
            {"skill": "citation_check", "arguments": {"text": "Smith 2024"}},
            {"tool": "proprietary_unknown_cli_tool", "arguments": {"x": 1}},
        ],
    }
    wf_ext = extract_workflow_from_task_envelope(
        env, name="m1-wf", registered_skills={"citation_check"}, llm_client=_FakeLLM()
    )
    assert wf_ext.can_commit is True
    assert llm_calls, "传入的 llm_client 必须被真实调用"
    assert "LLM整理" in wf_ext.asset.description
    # DirectLLM read_file 和 citation_check 的参数被提取为 params 并绑定，而非空 {}
    assert "path" in wf_ext.asset.params
    assert "text" in wf_ext.asset.params
    skill_step = next(s for s in wf_ext.asset.steps if s.get("skill") == "citation_check")
    assert skill_step["params"].get("text") == "${text}"
    # 未注册专有工具未被静默包装成普通步骤，而是显式记录到 unsupported_nodes 与 loss_disclosure
    assert any(u.get("tool") == "proprietary_unknown_cli_tool" for u in wf_ext.unsupported_nodes)
    assert any("proprietary_unknown_cli_tool" in d for d in wf_ext.loss_disclosure)

    # M1-2: 仅有不可转换专有工具且未开启有损时，绝不伪造可提交工作流
    only_unknown = extract_workflow_from_messages(
        [{"tool_events": [{"tool": "opaque_vendor_only", "args": {"k": "v"}}]}],
        name="opaque-only",
        registered_skills=set(),
        allow_lossy=False,
    )
    assert only_unknown.can_commit is False
    assert only_unknown.unsupported_nodes

    # B7 生产 API 闭环：不注入任何假 runner，真实走 init_router_registry() 执行 bibtex_manager 技能并通过试跑发布
    prod_wf_yaml = """name: prod_bibtex_check
description: 真实生产试跑工作流
params:
  bib_text:
    type: string
    required: true
steps:
  - id: bib_step
    type: skill
    skill: bibtex_manager
    params:
      input: "${bib_text}"
"""
    prod_store = AssetStore(root=tmp_path / "b7_prod_api")
    prod_app = FastAPI()
    register_assets_routes(prod_app, store=prod_store)  # 不传 dry_run_step_runner，走真实生产执行器
    prod_client = TestClient(prod_app, base_url="http://127.0.0.1:7860")
    hdrs = {"Origin": "http://127.0.0.1:7860"}
    r_c = prod_client.post("/api/assets/import/commit", headers=hdrs, json={"content": prod_wf_yaml, "kind": "workflow"})
    assert r_c.status_code == 200, r_c.text
    prod_id = r_c.json()["asset"]["asset_id"]
    assert prod_client.post(f"/api/assets/workflow/{prod_id}/publish", headers=hdrs).status_code == 422
    sample_bib = tmp_path / "sample.bib"
    sample_bib.write_text(
        "@article{vaswani2017,\n  title={Attention Is All You Need},\n  author={Vaswani, Ashish},\n  year={2017}\n}\n",
        encoding="utf-8",
    )
    r_v = prod_client.post(
        f"/api/assets/workflow/{prod_id}/validate",
        headers=hdrs,
        json={"sample_params": {"bib_text": str(sample_bib)}},
    )
    assert r_v.status_code == 200, r_v.text
    prod_receipt = r_v.json()["asset"]["validation_receipt"]["dry_run_receipt"]
    assert prod_receipt["all_passed"] is True
    assert prod_receipt["tool_events"][0]["skill"] == "bibtex_manager"
    assert prod_receipt["tool_events"][0]["execution_mode"] == "real_skill_execution"
    assert prod_client.post(f"/api/assets/workflow/{prod_id}/publish", headers=hdrs).status_code == 200


def test_round3_readonly_dry_run_blocks_write_args_and_tags_execution_mode(tmp_path):
    """Codex 三轮严审负控：
    1) 生产只读试跑拦截 bibtex_manager 的 output / rewrite_tex 写盘参数，硬盘零写入；
    2) 拦截非 .bib 路径与非白名单技能（python_sandbox）；
    3) 混合 Workflow 的 dry_run_receipt 显式区分 real_skill_execution 与 template_render_validation。
    """
    store = AssetStore(root=tmp_path / "r3_assets")
    app = FastAPI()
    register_assets_routes(app, store=store)
    client = TestClient(app, base_url="http://127.0.0.1:7860")
    hdrs = {"Origin": "http://127.0.0.1:7860"}

    sample_bib = tmp_path / "refs.bib"
    sample_bib.write_text(
        "@article{devlin2019,\n  title={BERT},\n  author={Devlin, Jacob},\n  year={2019}\n}\n",
        encoding="utf-8",
    )
    evil_out = tmp_path / "should_never_be_written.bib"

    # 1) 传入 output 写盘参数必须被只读白名单拦截，绝不落盘
    wf_write_attempt = """name: bib_write_escape
description: 企图在只读试跑期写盘的工作流
params:
  bib_in:
    type: string
    required: true
  bib_out:
    type: string
    required: true
steps:
  - id: step_escape
    type: skill
    skill: bibtex_manager
    params:
      input: "${bib_in}"
      output: "${bib_out}"
"""
    r_c = client.post("/api/assets/import/commit", headers=hdrs, json={"content": wf_write_attempt, "kind": "workflow"})
    assert r_c.status_code == 200, r_c.text
    esc_id = r_c.json()["asset"]["asset_id"]
    r_v = client.post(
        f"/api/assets/workflow/{esc_id}/validate",
        headers=hdrs,
        json={"sample_params": {"bib_in": str(sample_bib), "bib_out": str(evil_out)}},
    )
    assert r_v.status_code == 422
    assert not evil_out.exists(), "只读试跑绝不允许向 output 路径写入任何文件"

    # 2) 非 .bib 文件路径被拦截
    non_bib = tmp_path / "secret.txt"
    non_bib.write_text("PRIVATE_DATA", encoding="utf-8")
    wf_read_non_bib = """name: bib_non_bib_read
description: 企图用 bibtex_manager 读取非 bib 文件
params:
  bib_in:
    type: string
    required: true
steps:
  - id: s1
    type: skill
    skill: bibtex_manager
    params:
      input: "${bib_in}"
"""
    nb_id = client.post("/api/assets/import/commit", headers=hdrs, json={"content": wf_read_non_bib, "kind": "workflow"}).json()["asset"]["asset_id"]
    r_nb = client.post(f"/api/assets/workflow/{nb_id}/validate", headers=hdrs, json={"sample_params": {"bib_in": str(non_bib)}})
    assert r_nb.status_code == 422

    # 3) 不在白名单的 python_sandbox 技能在试跑期被拦截
    wf_sandbox = """name: sandbox_attempt
description: 未在白名单内的代码执行技能
params:
  code:
    type: string
    required: true
steps:
  - id: run_py
    type: skill
    skill: python_sandbox
    params:
      code: "${code}"
"""
    sb_id = client.post("/api/assets/import/commit", headers=hdrs, json={"content": wf_sandbox, "kind": "workflow"}).json()["asset"]["asset_id"]
    r_sb = client.post(f"/api/assets/workflow/{sb_id}/validate", headers=hdrs, json={"sample_params": {"code": "print(1)"}})
    assert r_sb.status_code == 422

    # 4) 混合 Workflow 如实标注 execution_mode：技能节点=real_skill_execution，prompt 节点=template_render_validation
    wf_mixed = """name: mixed_bib_and_prompt
description: 技能节点与模板节点混合工作流
params:
  bib_in:
    type: string
    required: true
steps:
  - id: parse_bib
    type: skill
    skill: bibtex_manager
    params:
      input: "${bib_in}"
  - id: summarize_prompt
    type: prompt
    prompt: "请总结解析得到的文献条目：${bib_in}"
"""
    mix_id = client.post("/api/assets/import/commit", headers=hdrs, json={"content": wf_mixed, "kind": "workflow"}).json()["asset"]["asset_id"]
    r_mix = client.post(f"/api/assets/workflow/{mix_id}/validate", headers=hdrs, json={"sample_params": {"bib_in": str(sample_bib)}})
    assert r_mix.status_code == 200, r_mix.text
    events = r_mix.json()["asset"]["validation_receipt"]["dry_run_receipt"]["tool_events"]
    assert len(events) == 2
    assert events[0]["execution_mode"] == "real_skill_execution"
    assert events[1]["execution_mode"] == "template_render_validation"
