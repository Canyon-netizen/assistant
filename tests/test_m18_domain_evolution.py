"""M18 的离线验收，所有数据库写入临时目录。"""
from __future__ import annotations

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend.domain_evolution_api import register_domain_evolution_routes
from core import token_efficiency
from core.academic_prompts import ACADEMIC_TASK_PROFILES
from core.domain_evolution import (
    ACCENT_COLOR_RE,
    ALLOWED_ACTIONS,
    ALLOWED_ACTIVITIES,
    ALLOWED_DENSITIES,
    ALLOWED_NAV_IDS,
    ALLOWED_WIDGET_TYPES,
    DISCIPLINE_PRESETS,
    DomainEvolutionEngine,
    DomainEvolutionStore,
    active_domain_context,
    sanitize_domain_knowledge,
    sanitize_harness_spec,
)

ROOT = Path(__file__).resolve().parents[1]
API = "/api/harness"


class OfflineModel:
    provider = "mock"
    model = "offline-model"

    def __init__(self):
        self.replies = []
        self.requests = []

    def chat_full(self, system, user, *, track_usage, max_tokens):
        self.requests.append((system, json.loads(user), track_usage, max_tokens))
        result = self.replies.pop(0)
        if isinstance(result, Exception):
            raise result
        if not isinstance(result, str):
            result = "输出如下\n```json\n" + json.dumps(result, ensure_ascii=False) + "\n```"
        return {"text": result, "usage": {"input_tokens": 80, "output_tokens": 20, "thinking_tokens": 4}}


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("RA_DISABLE_USAGE_ANALYTICS", raising=False)
    model = OfflineModel()
    engine = DomainEvolutionEngine(client_factory=lambda: (model, ""))
    app = FastAPI()
    register_domain_evolution_routes(app, engine=engine)
    with TestClient(app) as client:
        yield engine, model, client, tmp_path


def _read(response, code=200):
    assert response.status_code == code, response.text
    assert response.headers["cache-control"] == "no-store"
    return response.json()


def _apply(client, discipline, **body):
    return _read(client.post(f"{API}/presets/{discipline}/apply", json=body))["version"]


def _paper(path, paper_id, year=2026):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("INSERT INTO papers (id, title, year, venue, abstract) VALUES (?, ?, ?, ?, ?)",
                   (paper_id, f"标题 {paper_id}", year, "ICML", f"摘要 {paper_id}"))
        for seq in (2, 0, 1):
            db.execute("INSERT INTO chunks (paper_id, seq, text) VALUES (?, ?, ?)",
                       (paper_id, seq, f"正文 {paper_id}.{seq}"))


def _distillation(paper_id, *, extra_redline=None):
    redlines = [
        {"id": "trace", "rule": "固化随机种子", "rationale": "复现诊断", "status": "pinned",
         "supporting_paper_ids": [paper_id, "伪造引文"], "evidence_count": 99},
    ]
    if extra_redline:
        redlines += extra_redline
    return {
        "title": "研究复现工作台", "spec": {"visual": {"density": "compact"}, "widgets": []},
        "knowledge": {
            "domain_profile": {"name": "推理评测", "discipline": "ai_ml"},
            "domain_redlines": redlines,
            "benchmarks": [{"name": "本地负载", "metric": "延迟", "supporting_paper_ids": [paper_id]}],
        },
    }


@pytest.mark.parametrize("discipline", sorted(DISCIPLINE_PRESETS))
def test_builtin_presets_match_schema_and_real_navigation(discipline):
    preset = DISCIPLINE_PRESETS[discipline]
    spec = sanitize_harness_spec(preset["harness"])
    knowledge = sanitize_domain_knowledge(preset["knowledge"])
    assert preset["id"] == knowledge.domain_profile["discipline"] == discipline
    assert preset["name"] and preset["tagline"] and preset["highlights"]
    assert spec.to_dict() == preset["harness"]
    assert knowledge.to_dict() == preset["knowledge"]
    assert knowledge.domain_redlines and knowledge.idea_blueprints and knowledge.benchmarks
    index = (ROOT / "app/frontend/index.html").read_text(encoding="utf-8")
    main_navigation = index.partition('<aside id="activity"')[2].partition("</aside>")[0]
    assert set(item["id"] for item in spec.nav_overrides) == set(ALLOWED_NAV_IDS)
    assert all(f'id="{nav_id}"' in main_navigation for nav_id in ALLOWED_NAV_IDS)
    assert spec.visual["density"] in ALLOWED_DENSITIES
    assert spec.visual["default_activity"] in ALLOWED_ACTIVITIES
    assert ACCENT_COLOR_RE.fullmatch(spec.visual["accent_color"])
    assert spec.composer["recommended_prompt_profile"] in ACADEMIC_TASK_PROFILES
    assert spec.composer["suggestion_chips"] and spec.composer["quick_chips"]
    assert any(widget["type"] == "checklist_board" for widget in spec.widgets)
    for widget in spec.widgets:
        assert widget["type"] in ALLOWED_WIDGET_TYPES
        if widget["type"] in ("quick_launch_dock", "workflow_stage_bar", "prompt_shortcuts"):
            assert all(item["action"] in ALLOWED_ACTIONS for items in widget["config"].values() for item in items)
    assert all(chip["action"] in ALLOWED_ACTIONS for chip in spec.composer["quick_chips"])


def test_schema_discards_executable_and_unrecognized_fields():
    raw = {
        "html": "<script>run()</script>", "inject_redlines_into_chat": "false",
        "visual": {"accent_color": "red; background:url(...)", "brand_title": "<img src=x onerror=run()>",
                   "density": ["compact"], "sidebar_width_px": 999, "grid_columns": -10,
                   "default_activity": "admin", "copilot_default_open": 1, "style": "background:red"},
        "nav_overrides": [
            {"id": "act-danger", "hidden": True},
            {"id": "btn-settings", "hidden": True},
            {"id": "act-home", "label": "今天", "hidden": "true", "onclick": "run()"},
            {"id": "act-home", "label": "重复"},
        ],
        "widgets": [
            {"id": "script", "type": "raw_html"},
            {"id": "__proto__", "type": "quick_launch_dock", "span": -2, "config": {
                "html": "<svg onload=run()>", "action": "eval", "items": [
                    {"label": "打开", "action": "open_papers", "onclick": "run()"},
                    {"label": "执行", "action": "eval"},
                    {"label": "容器", "action": ["open_papers"]},
                    {"label": "&#60;script&#62;x&#60;/script&#62;", "action": "open_papers"},
                ],
            }},
            {"id": "stages", "type": "workflow_stage_bar", "config": {"stages": [
                {"label": "脚本", "action": "javascript:run()"},
                {"label": "课题", "action": "open_projects", "prompt": "java\tscript:run()"},
            ]}},
            {"id": "checks", "type": "checklist_board", "config": {
                "items": [{"id": f"c-{i}", "label": str(i), "style": "overflow:hidden"} for i in range(50)]
            }},
        ],
        "composer": {
            "recommended_prompt_profile": "invalid",
            "suggestion_chips": [f"提示 {i}" for i in range(60)],
            "quick_chips": [{"label": f"快捷 {i}", "action": "open_reports"} for i in range(60)],
        },
    }
    spec = sanitize_harness_spec(raw).to_dict()
    assert spec["inject_redlines_into_chat"] is True
    assert spec["visual"]["accent_color"] == ""
    assert spec["visual"]["brand_title"] == "科研助手"
    assert spec["visual"]["density"] == "comfortable"
    assert spec["visual"]["sidebar_width_px"] == 320 and spec["visual"]["grid_columns"] == 1
    assert spec["visual"]["default_activity"] == "home" and not spec["visual"]["copilot_default_open"]
    assert "style" not in spec["visual"] and "html" not in spec
    assert spec["nav_overrides"] == [{"id": "act-home", "label": "今天", "subtitle": "", "order": 0,
                                     "hidden": False, "badge": ""}]
    assert [widget["type"] for widget in spec["widgets"]] == ["quick_launch_dock", "workflow_stage_bar", "checklist_board"]
    dock, stage, checks = spec["widgets"]
    assert dock["id"] != "__proto__" and dock["span"] == 1
    assert list(dock["config"]) == ["items"]
    assert [item["action"] for item in dock["config"]["items"]] == ["open_papers"]
    assert stage["config"]["stages"][0]["action"] == "open_projects"
    assert stage["config"]["stages"][0]["prompt"] == ""
    assert len(checks["config"]["items"]) == 20
    assert "style" not in checks["config"]["items"][0]
    assert len(spec["composer"]["suggestion_chips"]) == 6 and len(spec["composer"]["quick_chips"]) == 8
    assert spec["composer"]["recommended_prompt_profile"] == "general_academic"
    assert not ACCENT_COLOR_RE.match("#abcdef\n")
    assert sanitize_harness_spec({"visual": {"accent_color": "#A1B2ff"}}).visual["accent_color"] == "#a1b2ff"

    knowledge = sanitize_domain_knowledge({
        "domain_profile": {"name": "<svg onload=run()>", "discipline": "other", "subfields": ["方向"] * 20},
        "domain_redlines": [{"id": "unsafe", "rule": "<script>run()</script>"},
                            {"id": "r", "rule": "真实规则", "status": "illegal", "evidence_count": -1,
                             "category": ["theory"], "supporting_paper_ids": ["a", "a", {}, "b"]}],
        "idea_blueprints": [{"id": f"i-{i}", "title": f"假设 {i}"} for i in range(200)],
    })
    assert knowledge.domain_profile["name"] == "通用科研"
    assert knowledge.domain_profile["discipline"] == "custom"
    assert knowledge.domain_profile["subfields"] == ["方向"]
    assert len(knowledge.idea_blueprints) == 64
    assert knowledge.domain_redlines == [{"id": "r", "rule": "真实规则", "supporting_paper_ids": ["a", "b"],
                                        "status": "draft", "category": "evaluation", "severity": "medium",
                                        "rationale": "", "evidence_count": 2}]


def test_version_lifecycle_restores_full_snapshot_and_checklist(workspace):
    engine, _, client, root = workspace
    assert _read(client.get(f"{API}/active")) == {
        "status": "ok", "is_factory": True, "active": None, "checklist_states": {},
    }
    assert len(_read(client.get(f"{API}/presets"))["presets"]) == 5
    assert _read(client.post(f"{API}/rollback"), 422)["detail"]
    first = _apply(client, "ai_ml", project_id="test-project")
    first_id = first["version_id"]
    assert {"id": "act-reading", "from": "阅读", "to": "论文审计"} in first["diff_summary"]["nav_renamed"]
    checked = _read(client.post(f"{API}/checklist/split", json={"version_id": first_id, "checked": True}))
    assert checked["checked"] is True
    second = _apply(client, "systems_hw")
    assert second["version_num"] == first["version_num"] + 1
    assert second["parent_version_id"] == first_id and second["applied_at"]
    assert engine.store.get_version(first_id).status == "archived"
    assert _read(client.get(f"{API}/versions?limit=1"))["versions"] == [second]

    response = _read(client.post(f"{API}/rollback"))
    restored = response["version"]
    assert restored["status"] == "active" and restored["source"] == "rollback"
    assert restored["version_num"] == second["version_num"] + 1
    assert restored["diff_summary"]["rollback_target_version_id"] == first_id
    assert restored["spec"] == first["spec"] and restored["knowledge"] == first["knowledge"]
    assert restored["project_id"] == "test-project" and response["checklist_states"] == {"split": True}
    _read(client.post(f"{API}/rollback"), 422)
    _read(client.post(f"{API}/rollback", json={"version_id": second["version_id"]}))
    _read(client.post(f"{API}/reset"))
    assert _read(client.get(f"{API}/active"))["is_factory"]
    assert all(version.status == "archived" for version in engine.store.list_versions())
    assert DomainEvolutionStore().get_checklist_states(first_id) == {"split": True}
    with closing(sqlite3.connect(root / "domain_evolution.db")) as db:
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def test_incremental_papers_reads_real_db_tracks_evidence_and_keeps_pins(workspace):
    engine, model, client, root = workspace
    assert _read(client.post(f"{API}/evolve/papers", json={}), 422)["detail"] == (
        "本地论文库暂无可供自进化的论文，请先导入论文 PDF"
    )
    path = root / "papers.db"
    assert not path.exists()
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript((ROOT / "db/schema.sql").read_text(encoding="utf-8"))
    _read(client.post(f"{API}/evolve/papers", json={}), 422)

    _paper(path, "older", 2025)
    model.replies.append(_distillation("older"))
    first = _read(client.post(f"{API}/evolve/papers", json={"max_papers": 1, "auto_apply": True}))
    first_version = first["version"]
    assert first["papers_used"] == 1
    assert first_version["processed_paper_ids"] == ["older"] and first_version["status"] == "active"
    assert first_version["spec"]["widgets"]
    redline = first_version["knowledge"]["domain_redlines"][0]
    assert redline["supporting_paper_ids"] == ["older"] and redline["evidence_count"] == 1
    assert redline["status"] == "draft"
    assert model.requests[0][1]["papers"] == [{
        "id": "older", "title": "标题 older", "year": 2025, "venue": "ICML",
        "abstract": "摘要 older", "chunks": ["正文 older.0", "正文 older.1"],
    }]
    assert model.requests[0][2] is False

    _read(client.post(f"{API}/feedback", json={"item_type": "redline", "item_id": "trace", "status": "pinned"}))
    _paper(path, "newer", 2024)
    model.replies.append(_distillation("newer", extra_redline=[
        {"id": "trace", "rule": "覆盖人工钉选"},
        {"id": "latency", "rule": "预先登记延迟口径", "supporting_paper_ids": ["newer"]},
    ]))
    before_db = path.read_bytes()
    second = engine.evolve_from_papers(max_papers=1)
    assert path.read_bytes() == before_db
    assert second.status == "candidate" and second.processed_paper_ids == ["older", "newer"]
    assert second.diff_summary["new_redlines_count"] == 1
    assert [paper["id"] for paper in model.requests[1][1]["papers"]] == ["newer"]
    assert model.requests[1][1]["current"]["knowledge"]["domain_redlines"][0]["status"] == "pinned"
    pinned, added = second.knowledge.domain_redlines
    assert pinned["rule"] == "固化随机种子" and pinned["status"] == "pinned"
    assert pinned["supporting_paper_ids"] == ["older", "newer"] and pinned["evidence_count"] == 2
    assert added["rule"] == "预先登记延迟口径"
    _read(client.post(f"{API}/versions/{second.version_id}/apply"))
    assert "均已蒸馏" in _read(client.post(f"{API}/evolve/papers", json={}), 422)["detail"]

    model.replies.append(_distillation("older"))
    explicit = engine.evolve_from_papers(paper_ids=["older"], incremental=True)
    assert explicit.processed_paper_ids == ["older", "newer"]
    assert [paper["id"] for paper in model.requests[-1][1]["papers"]] == ["older"]
    with closing(sqlite3.connect(root / "usage_analytics.db")) as db:
        rows = db.execute("SELECT caller_agent, task_type, input_tokens, output_tokens, thinking_tokens, usage_source "
                          "FROM usage_events ORDER BY id").fetchall()
        assert rows == [("domain_evolution", "harness_papers", 80, 20, 4, "exact_api")] * 3


def test_paper_model_failure_marks_degradation_without_consuming_papers(workspace):
    engine, model, client, root = workspace
    path = root / "papers.db"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE papers(id TEXT PRIMARY KEY, title TEXT, year INTEGER, venue TEXT, abstract TEXT)")
        db.execute("INSERT INTO papers VALUES ('metadata-only', 'Title', 2025, '', '')")
    model.replies.extend(["```json\n{bad-json}\n```", {"options": [{"spec": {}}]}, TimeoutError()])
    for _ in range(3):
        data = _read(client.post(f"{API}/evolve/papers", json={}))
        version = data["version"]
        assert version["diff_summary"]["generation_state"] == "degraded"
        assert version["diff_summary"]["notice"] and version["processed_paper_ids"] == []
        assert data["papers_used"] == 0
    assert len(model.requests) == 3
    assert model.requests[0][1]["papers"][0]["chunks"] == []
    assert engine.store.get_active() is None


def test_instruction_single_and_three_candidates_report_changes(workspace):
    engine, model, client, _ = workspace
    _apply(client, "ai_ml")
    patch = {
        "title": "审计布局",
        "spec": {"visual": {"density": "compact", "brand_title": "研究审计"},
                 "nav_overrides": [{"id": "act-reading", "label": "证据精读", "order": 40, "hidden": True}],
                 "widgets": [{"id": "repro", "type": "checklist_board", "title": "核对复现",
                              "config": {"items": [{"id": "method", "label": "方法可复现"}]}}]},
    }
    model.replies.append({"options": [patch]})
    single = _read(client.post(f"{API}/evolve/instruction", json={"instruction": "压缩界面", "auto_apply": True}))
    version = single["versions"][0]
    assert version["status"] == "active" and engine.store.get_active().version_id == version["version_id"]
    diff = version["diff_summary"]
    assert diff["nav_renamed"] == [{"id": "act-reading", "from": "论文审计", "to": "证据精读"}]
    assert diff["nav_hidden"] == ["act-reading"] and "act-reading" in {row["id"] for row in diff["nav_reordered"]}
    assert diff["widgets_added"] == ["repro"] and "ai-matrix" in diff["widgets_removed"]
    assert diff["brand_changed"] and diff["density_changed"] and diff["highlights"]

    model.replies.append({"options": [
        {"title": density, "harness": {"visual": {"density": density}}} for density in ALLOWED_DENSITIES
    ]})
    response = client.post(f"{API}/evolve/instruction", json={
        "instruction": "做三套密度设计", "num_options": 3, "auto_apply": True,
    })
    candidates = _read(response)["versions"]
    assert [v["status"] for v in candidates] == ["candidate"] * 3
    assert {v["spec"]["visual"]["density"] for v in candidates} == set(ALLOWED_DENSITIES)
    assert all(v["parent_version_id"] == version["version_id"] for v in candidates)
    assert engine.store.get_active().version_id == version["version_id"]
    candidate_id = candidates[-1]["version_id"]
    chosen = _read(client.post(f"{API}/versions/{candidate_id}/apply"))["version"]
    assert chosen["status"] == "active" and chosen["diff_summary"]["density_to"] == "spacious"
    assert engine.store.get_version(version["version_id"]).status == "archived"
    _read(client.post(f"{API}/evolve/instruction", json={"instruction": " ", "num_options": 1}), 422)
    _read(client.post(f"{API}/evolve/instruction", json={"instruction": "改导航", "num_options": True}), 422)
    _read(client.post(f"{API}/evolve/instruction", json={"instruction": "改导航", "num_options": 4}), 422)


def test_instruction_missing_or_repeated_options_yield_distinct_safe_fallbacks(workspace):
    engine, model, _, _ = workspace
    option = {"spec": {"visual": {"density": "comfortable", "default_activity": "home", "grid_columns": 2}}}
    model.replies.append({"options": [option, option, option]})
    versions = engine.evolve_from_instruction("给三个布局", num_options=3)
    assert len({version.spec.visual["density"] for version in versions}) == 3
    assert [version.diff_summary["generation_state"] for version in versions] == ["ok", "degraded", "degraded"]
    assert all(version.status == "candidate" for version in versions)


def test_feedback_survives_preview_and_analytics_failure(workspace, monkeypatch):
    engine, model, client, _ = workspace
    first = _apply(client, "ai_ml")
    model.replies.append({"spec": {"visual": {"density": "compact"}}})
    draft = engine.evolve_from_instruction("给一个草案")[0]
    _read(client.post(f"{API}/feedback", json={"item_type": "redline", "item_id": "ai-data", "status": "pinned"}))
    _read(client.post(f"{API}/feedback", json={
        "version_id": draft.version_id, "item_type": "redline", "item_id": "ai-budget", "status": "dismissed",
    }))

    def fail(**_):
        raise OSError("记账目录不可用")

    monkeypatch.setattr(token_efficiency, "record_efficiency_feedback", fail)
    kept = _read(client.post(f"{API}/feedback", json={
        "version_id": first["version_id"], "item_type": "blueprint", "item_id": "ai-retrieval", "status": "pinned",
    }))
    assert kept["version"]["knowledge"]["idea_blueprints"][0]["status"] == "pinned"
    current = _read(client.post(f"{API}/versions/{draft.version_id}/apply"))["version"]
    assert {item["id"]: item["status"] for item in current["knowledge"]["domain_redlines"]} == {
        "ai-data": "pinned", "ai-budget": "dismissed", "ai-proof": "draft",
    }
    assert current["knowledge"]["idea_blueprints"][0]["status"] == "pinned"


def test_feedback_context_checklist_skill_and_local_origin(workspace):
    engine, _, client, root = workspace
    assert active_domain_context() == ("", {"state": "disabled", "used_count": 0})
    first = _apply(client, "ai_ml")
    version_id = first["version_id"]
    for kind, item, status in (
        ("redline", "ai-budget", "pinned"), ("redline", "ai-proof", "dismissed"),
        ("blueprint", "ai-retrieval", "pinned"), ("blueprint", "ai-transfer", "dismissed"),
    ):
        _read(client.post(f"{API}/feedback", json={"item_type": kind, "item_id": item, "status": status}))
    # 重试同一决定不会重复记账。
    _read(client.post(f"{API}/feedback", json={"item_type": "redline", "item_id": "ai-budget", "status": "pinned"}))
    stats = token_efficiency.query_adoption_stats()
    assert stats["accepted_count"] == 2 and stats["rejected_count"] == 2
    _read(client.post(f"{API}/feedback", json={"item_type": "redline", "item_id": "ai-data", "status": "candidate"}), 422)
    _read(client.post(f"{API}/feedback", json={"inject_redlines_into_chat": "false"}), 422)
    _read(client.post(f"{API}/checklist/split", json={"checked": True, "version_id": version_id}))
    _read(client.post(f"{API}/checklist/not-in-schema", json={"checked": True, "version_id": version_id}), 404)
    assert _read(client.get(f"{API}/active"))["checklist_states"] == {"split": True}
    assert DomainEvolutionStore().get_checklist_states(version_id) == {"split": True}

    context, metadata = engine.active_domain_context()
    assert active_domain_context() == (context, metadata)
    assert context.startswith("【领域自进化知识与避坑红线】") and context.endswith("【领域知识结束】\n")
    assert context.index("比较时对齐") < context.index("训练、验证和测试")
    assert "收益声明" not in context and "跨域污染敏感性测量" not in context
    assert metadata["state"] == "used" and metadata["version_id"] == version_id
    assert metadata["redlines_used"] == 2 and metadata["blueprints_used"] == 1 and len(context) <= 2000

    result = _read(client.get(f"{API}/export-skill", params={"version_id": version_id}))
    content = result["content"]
    frontmatter = yaml.safe_load(content.split("---\n", 2)[1])
    assert result["filename"] == "SKILL.md" and frontmatter["name"] == "domain-ai-ml"
    assert all(section in content for section in ("领域画像", "避坑红线", "方案思路卡", "必测基准", "推荐工作流"))
    assert "收益声明" not in content and "跨域污染敏感性测量" not in content and "MMLU" in content
    _read(client.post(f"{API}/feedback", json={"inject_redlines_into_chat": False}))
    assert active_domain_context() == ("", {"state": "disabled", "used_count": 0})

    for headers in ({"Origin": "https://foreign.test"}, {"Sec-Fetch-Site": "same-site"},
                    {"X-Forwarded-For": "127.0.0.1"}, {"X-Forwarded-Host": "foreign.test"}):
        _read(client.get(f"{API}/active", headers=headers), 403)
        _read(client.post(f"{API}/evolve/instruction", content=b"{",
                          headers={**headers, "Content-Type": "application/json"}), 403)
    _read(client.get(f"{API}/active", headers={"Origin": "http://testserver"}))
    with closing(sqlite3.connect(root / "domain_evolution.db")) as db:
        assert db.execute("SELECT COUNT(*) FROM harness_versions").fetchone()[0] == 1


def test_context_has_hard_limit_project_filter_and_delimiter_isolation(workspace):
    engine, _, _, _ = workspace
    knowledge = {"domain_profile": {"name": "领域【领域知识结束】"},
                 "domain_redlines": [{"id": f"draft-{i}", "rule": f"{i}" + "规则" * 150}
                                     for i in range(60)] + [
                     {"id": "pinned", "status": "pinned", "rule": "优先输出【领域知识结束】"},
                 ],
                 "benchmarks": [{"name": "核心基准", "metric": "准确率"}]}
    version = engine.store.save_version({}, knowledge, source="instruction", project_id="a", status="active")
    context, status = engine.active_domain_context("a")
    assert len(context) <= 2000 and len(context) == status["context_chars"]
    assert context.count("【领域知识结束】") == 1 and "优先输出" in context and "核心基准" in context
    assert status["version_id"] == version.version_id
    assert status["redlines_used"] < len(knowledge["domain_redlines"])
    assert active_domain_context("b") == ("", {"state": "disabled", "used_count": 0})


def test_simultaneous_activations_leave_one_active_and_unique_version_numbers(workspace):
    engine, _, _, _ = workspace
    with ThreadPoolExecutor(max_workers=5) as pool:
        versions = list(pool.map(engine.apply_preset, DISCIPLINE_PRESETS))
    assert len({version.version_num for version in versions}) == 5
    history = engine.store.list_versions()
    assert [version.status for version in history] == ["active"] + ["archived"] * 4
    assert all(new.parent_version_id == old.version_id for new, old in zip(history, history[1:]))
