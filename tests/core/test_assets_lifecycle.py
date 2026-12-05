"""Skill & Workflow 资产导入、提取、三态授权、安全防线与跨 CLI 导出闭环测试。"""
from __future__ import annotations

import json
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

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

    # 1) Nexus YAML（含必填参数与 skill）
    wf_prev = preview_import_content(NEXUS_WF_YAML, kind="workflow")
    assert wf_prev.can_commit is True
    wf_commit = store.commit_preview(wf_prev, registered_skills={"arxiv_search"})
    wf_id = wf_commit["asset"]["asset_id"]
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

    validated = store.validate_and_dry_run("workflow", wf_id, registered_skills={"arxiv_search"})
    assert validated.lifecycle_state == "validated"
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

    # 4) 默认导出接口拒绝直接写入仓库根目录
    app = FastAPI()
    register_assets_routes(app, store=win_store)
    client = TestClient(app, base_url="http://127.0.0.1:7860")
    repo_root = str(importers.Path(__file__).resolve().parents[2])
    r_denied = client.post(
        f"/api/assets/skill/{win_id}/export",
        headers={"Origin": "http://127.0.0.1:7860"},
        json={"target": "skill_md", "target_dir": repo_root, "overwrite": False},
    )
    assert r_denied.status_code == 403
