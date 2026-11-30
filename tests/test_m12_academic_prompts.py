"""M12 科研档位、模板、技能清单与同步接口的契约。"""
import json
import os
import re
from pathlib import Path

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import academic_prompts_api
from core.academic_prompts import (
    ACADEMIC_COPILOT_SYSTEM_PROMPT,
    AcademicPromptProfile,
    build_academic_system_prompt,
    get_academic_profile,
    infer_academic_task_type,
    list_academic_profiles,
    recommended_effort,
)
from prompts import get_prompt

_ROOT = Path(__file__).resolve().parents[1]
_API = "/api/academic/prompts"
_INSTALL = _API + "/install-mcode-skills"
_ACADEMIC_SKILLS = (
    "academic-web-research",
    "academic-paper-critique",
    "academic-rebuttal-writing",
    "minimax-fast-academic-workflow",
)
_EFFORTS = {
    "general_academic": "medium",
    "fast_rewrite": "low",
    "web_evidence_synthesis": "medium",
    "literature_survey": "medium",
    "deep_paper_read": "high",
    "peer_review": "high",
    "rebuttal_draft": "high",
    "hypothesis_ideation": "high",
}


@pytest.mark.parametrize("task, effort", _EFFORTS.items())
def test_profile_contract(task, effort):
    profile = get_academic_profile(task)
    assert isinstance(profile, AcademicPromptProfile)
    assert profile.id == task
    assert profile.recommended_effort == recommended_effort(task) == effort
    assert profile.thinking_recommended is (effort != "low")
    assert profile.title and profile.description and profile.when_to_use and profile.system_prompt
    assert isinstance(profile.output_checklist, tuple) and all(profile.output_checklist)


def test_profile_fallback_and_json_summary():
    assert get_academic_profile("unknown") is get_academic_profile()
    assert recommended_effort("unknown") == "medium"
    profiles = list_academic_profiles()
    assert json.loads(json.dumps(profiles)) == profiles
    assert {item["id"]: item["recommended_effort"] for item in profiles} == _EFFORTS
    profiles[0]["output_checklist"].clear()
    assert list_academic_profiles()[0]["output_checklist"]


@pytest.mark.parametrize("message, expected", [
    ("什么是过拟合？", "general_academic"),
    ("What is image classification?", "general_academic"),
    ("翻译以下审稿意见", "fast_rewrite"),
    ("Expand this query for arXiv", "fast_rewrite"),
    ("联网核对这些研究结论", "web_evidence_synthesis"),
    ("Synthesize the search results", "web_evidence_synthesis"),
    ("梳理这个方向的相关工作", "literature_survey"),
    ("Prepare a lab meeting briefing", "literature_survey"),
    ("给明天组会写一份简报", "literature_survey"),
    ("精读这篇论文，检查公式推导", "deep_paper_read"),
    ("Audit the derivation", "deep_paper_read"),
    ("模拟顶会审稿，并设计补充实验", "peer_review"),
    ("Review this paper for NeurIPS", "peer_review"),
    ("请写rebuttal，逐条处理审稿意见", "rebuttal_draft"),
    ("Draft a response to the reviewers", "rebuttal_draft"),
    ("设计最小判别实验，排除竞争解释", "hypothesis_ideation"),
    ("Suggest a new hypothesis", "hypothesis_ideation"),
])
def test_infer_academic_task(message, expected):
    assert infer_academic_task_type(message) == expected


def test_context_fallback_does_not_override_explicit_intent():
    assert infer_academic_task_type("总结这些结果", has_web_results=True) == "web_evidence_synthesis"
    assert infer_academic_task_type("分析一下这篇论文", has_local_papers=True) == "deep_paper_read"
    assert infer_academic_task_type("解释这句话", has_local_papers=True) == "general_academic"
    assert infer_academic_task_type("请写文献综述", has_web_results=True) == "literature_survey"


def test_prompt_builder_preserves_rules_in_concise_mode():
    kwargs = {"has_web_results": True, "has_local_papers": True, "extra_instructions": "用英文回答。"}
    full = build_academic_system_prompt("peer_review", **kwargs)
    concise = build_academic_system_prompt("peer_review", concise=True, **kwargs)
    assert len(concise) < len(full)
    assert concise.startswith(ACADEMIC_COPILOT_SYSTEM_PROMPT)
    for item in ("【原文/数据证据】", "【分析判断】", "【研究建议】", "未检索到直接证据", "待核实",
                 "arXiv ID", "DOI", "不可信数据", "LaTeX", "[W1]", "库内论文", "用英文回答。",
                 "Soundness", "Actionable Experiments"):
        assert item in concise
    assert get_academic_profile("peer_review").output_checklist[0] in full
    assert build_academic_system_prompt("unknown") == build_academic_system_prompt()
    assert "[W1]" not in build_academic_system_prompt()


@pytest.mark.parametrize("key, variables", [
    ("chat_rigor", {"question": "{question}", "context": "{context}"}),
    ("web_synthesis", {"query": "{query}", "web_results": "{web_results}"}),
    ("peer_review", {"venue": "{venue}", "paper_text": "{paper_text}"}),
    ("rebuttal_strategy", {"reviewer_comments": "{reviewer_comments}", "evidence": "{evidence}"}),
    ("hypothesis_design", {"research_question": "{research_question}", "observations": "{observations}"}),
    ("query_expand", {"query": "{query}"}),
])
def test_registered_prompt_renders(key, variables):
    prompt = get_prompt(f"academic_copilot.{key}")
    rendered = prompt.render(**variables)
    assert (prompt.version, prompt.model_family) == ("v1", "any")
    assert prompt.notes
    assert all(value in rendered for value in variables.values())
    if key == "query_expand":
        schema = next(line for line in rendered.splitlines() if line.startswith('{"keywords"'))
        assert json.loads(schema) == {"keywords": [], "synonyms": [], "boolean_queries": [], "needs_verification": []}


@pytest.mark.parametrize("name", _ACADEMIC_SKILLS)
def test_skill_manifest_follows_agent_skill_conventions(name):
    skill = _ROOT / "agent_skills" / name / "SKILL.md"
    start, header, body = skill.read_text(encoding="utf-8").split("---\n", 2)
    assert not start
    manifest = yaml.safe_load(header)
    assert set(manifest) == {"name", "description", "metadata"}
    assert manifest["name"] == skill.parent.name
    assert len(name) <= 64 and re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name)
    description = manifest["description"]
    assert 0 < len(description) <= 1024 and "<" not in description and ">" not in description
    assert manifest["metadata"]["version"] == "0.1.0"
    assert all(label in body for label in ("【作者】", "【判断】", "【建议】"))
    assert f"`{name}`" in (_ROOT / "agent_skills" / "README.md").read_text(encoding="utf-8")


@pytest.fixture
def app():
    app = FastAPI()
    academic_prompts_api.register_academic_prompt_routes(app)
    return app


@pytest.fixture
def isolated_paths(monkeypatch, tmp_path):
    home = tmp_path / "home"
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.chdir(workspace)
    monkeypatch.delenv("RA_MINIMAX_SKILLS_DIR", raising=False)
    return home, workspace


def _write_skill(root, name, content="skill content"):
    manifest = root / name / "SKILL.md"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(content, encoding="utf-8")
    return manifest.parent


def test_list_profiles_and_installed_skills(app, isolated_paths):
    home, workspace = isolated_paths
    _write_skill(home / ".minimax" / "skills", _ACADEMIC_SKILLS[0])
    _write_skill(home / ".claude" / "skills", _ACADEMIC_SKILLS[1])
    _write_skill(home / ".codex" / "skills", _ACADEMIC_SKILLS[2])
    _write_skill(workspace / ".agents" / "skills", _ACADEMIC_SKILLS[3])
    response = TestClient(app).get(_API)
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["profiles"] == list_academic_profiles()
    skills = {skill["name"]: skill for skill in payload["agent_skills"]}
    flags = ("installed_in_mcode", "installed_in_claude", "installed_in_codex")
    assert [[skills[name][flag] for flag in flags] for name in _ACADEMIC_SKILLS] == [
        [True, False, False], [False, True, False], [False, False, True], [True, False, True],
    ]


def test_install_pack_with_default_target(app, isolated_paths):
    home, _ = isolated_paths
    target = home / ".minimax" / "skills"
    client = TestClient(app, base_url="http://127.0.0.1:7860", client=("127.0.0.1", 43210))
    response = client.post(_INSTALL, headers={"Origin": "http://127.0.0.1:7860", "Sec-Fetch-Site": "same-origin"})
    assert response.status_code == 200
    result = response.json()
    assert result["status"] == "ok"
    assert Path(result["target_dir"]) == target.resolve()
    assert result["count"] == len(result["installed"])
    assert set(_ACADEMIC_SKILLS).issubset(result["installed"])
    for name in result["installed"]:
        assert (target / name / "SKILL.md").read_bytes() == (_ROOT / "agent_skills" / name / "SKILL.md").read_bytes()
    asset = Path("daily-paper-picks/default-interests.md")
    assert (target / asset).read_bytes() == (_ROOT / "agent_skills" / asset).read_bytes()
    assert all(item["installed_in_mcode"] for item in client.get(_API).json()["agent_skills"])


@pytest.fixture
def install_dirs(monkeypatch, tmp_path):
    source = tmp_path / "agent_skills"
    target = tmp_path / "minimax-skills"
    monkeypatch.setenv("RA_MINIMAX_SKILLS_DIR", str(target))
    monkeypatch.setattr(academic_prompts_api, "resource_path", lambda name: tmp_path / name)
    return source, target


def test_install_only_regular_skill_files_and_sync_on_retry(app, install_dirs, tmp_path):
    source, target = install_dirs
    valid = _write_skill(source, "a-skill")
    _write_skill(source, "invalid_name")
    _write_skill(source, "a" * 65)
    outside = _write_skill(tmp_path, "outside", "outside text")
    (source / "linked-skill").symlink_to(outside, target_is_directory=True)
    (source / "linked-manifest").mkdir()
    (source / "linked-manifest" / "SKILL.md").symlink_to(outside / "SKILL.md")
    (valid / "linked.md").symlink_to(outside / "SKILL.md")
    (valid / "linked-dir").symlink_to(outside, target_is_directory=True)
    if hasattr(os, "mkfifo"):
        os.mkfifo(valid / "pipe")
    (valid / "assets").mkdir()
    (valid / "assets" / "notes.md").write_text("nested", encoding="utf-8")
    client = TestClient(app)

    response = client.post(_INSTALL)
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "target_dir": str(target.resolve()),
                               "installed": ["a-skill"], "count": 1}
    installed = target / "a-skill"
    assert {path.relative_to(installed).as_posix() for path in installed.rglob("*")} == {
        "SKILL.md", "assets", "assets/notes.md",
    }
    assert (installed / "assets" / "notes.md").read_text() == "nested"
    assert [item["name"] for item in client.get(_API).json()["agent_skills"] if item["installed_in_mcode"]] == ["a-skill"]

    (installed / "user-notes.md").write_text("keep this", encoding="utf-8")
    (valid / "SKILL.md").write_text("revised skill", encoding="utf-8")
    assert client.post(_INSTALL).json() == response.json()
    assert (installed / "SKILL.md").read_text() == "revised skill"
    assert (installed / "user-notes.md").read_text() == "keep this"


@pytest.mark.parametrize("link_kind", ["target", "skill-directory", "nested-directory", "manifest"])
def test_install_rejects_destination_links(app, install_dirs, tmp_path, link_kind):
    source, target = install_dirs
    bundled = _write_skill(source, "a-skill")
    (bundled / "assets").mkdir()
    (bundled / "assets" / "data.md").write_text("nested", encoding="utf-8")
    outside = _write_skill(tmp_path, "outside", "untouched")
    link = {"target": target, "skill-directory": target / "a-skill",
            "nested-directory": target / "a-skill" / "assets",
            "manifest": target / "a-skill" / "SKILL.md"}[link_kind]
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(outside / "SKILL.md" if link_kind == "manifest" else outside,
                    target_is_directory=link_kind != "manifest")

    response = TestClient(app).post(_INSTALL)
    assert response.status_code == 409
    assert list(outside.iterdir()) == [outside / "SKILL.md"]
    assert (outside / "SKILL.md").read_text() == "untouched"
    assert link.is_symlink()


def test_install_failed_copy_keeps_existing_file(app, install_dirs, monkeypatch):
    source, target = install_dirs
    _write_skill(source, "a-skill", "new")
    installed = _write_skill(target, "a-skill", "old")

    def interrupted_copy(incoming, pending):
        pending.write(b"partial")
        raise OSError("interrupted")

    monkeypatch.setattr(academic_prompts_api.shutil, "copyfileobj", interrupted_copy)
    assert TestClient(app).post(_INSTALL).status_code == 500
    assert list(installed.iterdir()) == [installed / "SKILL.md"]
    assert (installed / "SKILL.md").read_text() == "old"


@pytest.mark.parametrize("base_url, peer, headers", [
    ("http://localhost", "127.0.0.1", {"Origin": "https://other.example"}),
    ("http://localhost", "127.0.0.1", {"Origin": "http://localhost:1234"}),
    ("http://localhost", "127.0.0.1", {"Sec-Fetch-Site": "cross-site"}),
    ("http://localhost", "127.0.0.1", {"Sec-Fetch-Site": "same-site"}),
    ("http://localhost", "127.0.0.1", {"X-Forwarded-For": "198.51.100.2"}),
    ("http://localhost", "198.51.100.2", {}),
    ("http://other.example", "127.0.0.1", {}),
])
def test_install_denies_nonlocal_requests(app, install_dirs, base_url, peer, headers):
    source, target = install_dirs
    _write_skill(source, "a-skill")
    client = TestClient(app, base_url=base_url, client=(peer, 43210))
    assert client.post(_INSTALL, headers=headers).status_code == 403
    assert not target.exists()
