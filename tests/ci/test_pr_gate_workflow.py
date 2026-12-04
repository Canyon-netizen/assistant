"""PR 门禁、CodeQL 与密钥扫描工作流契约测试。"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")
ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"


def _load(name: str) -> dict:
    doc = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    assert isinstance(doc, dict) and doc.get("jobs"), f"{name} 解析失败"
    return doc


def test_pr_gate_and_codeql_workflows_structure():
    pr_gate = _load("pr-gate.yml")
    triggers = pr_gate.get("on") or pr_gate.get(True) or {}
    assert "pull_request" in triggers and "push" in triggers
    assert pr_gate.get("permissions") == {"contents": "read"}
    jobs = pr_gate["jobs"]
    names = {job["name"] for job in jobs.values()}
    assert names == {
        "Lint & Hygiene",
        "Frontend Tests",
        "Backend Smoke & Route Guard",
        "Secret & Security Guard",
    }
    runs = "\n".join(
        str(step.get("run", ""))
        for job in jobs.values()
        for step in (job.get("steps") or [])
    )
    for required in ("ruff check .", "make test-frontend", "_assert_route_integrity",
                     "gen_test_dirs --check", "ci_secret_scan.py"):
        assert required in runs, f"pr-gate.yml 缺少 {required}"

    codeql = _load("codeql.yml")
    codeql_triggers = codeql.get("on") or codeql.get(True) or {}
    assert "pull_request" in codeql_triggers and "push" in codeql_triggers
    assert codeql["permissions"]["security-events"] == "write"
    assert codeql["permissions"]["contents"] == "read"

    security = _load("security.yml")
    sec_triggers = security.get("on") or security.get(True) or {}
    assert "pull_request" in sec_triggers
    assert security.get("permissions") == {"contents": "read"}


def test_new_workflows_have_no_untrusted_inline_expressions():
    unsafe = re.compile(r"\$\{\{\s*github\.event\.")
    for name in ("pr-gate.yml", "codeql.yml", "security.yml"):
        doc = _load(name)
        for job in doc["jobs"].values():
            for step in job.get("steps") or []:
                run = str(step.get("run", ""))
                assert not unsafe.search(run), f"{name} 不得在 run 块内联 github.event 表达式"


def test_ci_secret_scan_detects_leaks_and_passes_clean_text():
    from scripts import ci_secret_scan

    fake_gh = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2"
    fake_sk = "sk-" + "proj-" + "1234567890abcdefghijklmnop"
    assert ci_secret_scan.scan_text(f"TOKEN = '{fake_gh}'\n", "app/demo.py")
    assert ci_secret_scan.scan_text(f"API = '{fake_sk}'\n", "core/demo.py")
    assert not ci_secret_scan.scan_text(f"TOKEN = '{fake_gh}'  # ci-secret-allow\n", "app/demo.py")
    assert not ci_secret_scan.scan_text("print('hello research')\n", "core/demo.py")
