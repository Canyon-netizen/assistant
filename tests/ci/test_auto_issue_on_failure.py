"""主干 CI/安全失败自动指纹去重提 Issue 工作流与脚本测试。"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from scripts import ci_auto_issue_on_failure as m

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
REPO = "Canyon-netizen/assistant"
SHA = "a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4e5f6a1b2"
MONITORED_FILES = (
    "ci.yml",
    "coverage.yml",
    "security.yml",
    "codeql.yml",
    "project-recovery-smoke.yml",
)


class FakeIssueClient:
    def __init__(self, *, jobs=(), issues=(), comments=(), responses=()):
        self.jobs = list(jobs)
        self.issues = list(issues)
        self.comments = list(comments)
        self.responses = list(responses)
        self.calls = []

    def request_json(self, method, path, payload=None):
        self.calls.append((method, path, payload))
        return self.responses.pop(0)

    def paginate_list(self, path, item_key=None, max_pages=10):
        self.calls.append(("GET", path, None))
        if "/jobs" in path:
            return self.jobs
        if "/comments" in path:
            return self.comments
        if "/issues" in path:
            return self.issues
        return []


def _base_env(**overrides):
    env = dict(
        GITHUB_REPOSITORY=REPO,
        WORKFLOW_NAME="CI",
        WORKFLOW_RUN_ID="987654321",
        WORKFLOW_RUN_ATTEMPT="1",
        WORKFLOW_RUN_EVENT="push",
        WORKFLOW_RUN_CONCLUSION="failure",
        WORKFLOW_RUN_HEAD_BRANCH="main",
        WORKFLOW_RUN_HEAD_SHA=SHA,
        WORKFLOW_RUN_HEAD_REPO=REPO,
        WORKFLOW_RUN_HTML_URL=f"https://github.com/{REPO}/actions/runs/987654321",
        TARGET_BRANCH="main",
    )
    env.update(overrides)
    return env


def test_auto_issue_workflow_contract_and_hardening():
    yaml = pytest.importorskip("yaml")
    wf_path = WORKFLOWS / "auto-issue-on-failure.yml"
    doc = yaml.safe_load(wf_path.read_text(encoding="utf-8"))
    triggers = doc.get("on", doc.get(True))
    wf_run = triggers["workflow_run"]
    assert wf_run["types"] == ["completed"]

    expected_names = [
        yaml.safe_load((WORKFLOWS / fname).read_text(encoding="utf-8"))["name"]
        for fname in MONITORED_FILES
    ]
    assert wf_run["workflows"] == expected_names
    assert doc["permissions"] == {}
    assert doc["concurrency"] == {
        "group": "auto-issue-on-failure-${{ github.event.workflow_run.name }}",
        "cancel-in-progress": False,
    }

    assert list(doc["jobs"]) == ["report-main-failure"]
    job = doc["jobs"]["report-main-failure"]
    cond = job["if"]
    for snippet in (
        "head_branch == 'main'",
        "conclusion == 'failure'",
        "event != 'pull_request'",
        "event != 'pull_request_target'",
        "head_repository.full_name == github.repository",
    ):
        assert snippet in cond, f"job if 条件缺少 {snippet}"
    assert job["permissions"] == {
        "actions": "read",
        "contents": "read",
        "issues": "write",
    }
    checkout, run_step = job["steps"]
    assert checkout["uses"] == "actions/checkout@v7"
    assert checkout["with"] == {
        "ref": "${{ github.event.repository.default_branch }}",
        "persist-credentials": False,
    }
    assert "${{" not in run_step["run"]
    assert run_step["env"]["WORKFLOW_RUN_ATTEMPT"] == "${{ github.event.workflow_run.run_attempt }}"
    for env_key in (
        "GITHUB_TOKEN",
        "GITHUB_REPOSITORY",
        "WORKFLOW_NAME",
        "WORKFLOW_RUN_ID",
        "WORKFLOW_RUN_ATTEMPT",
        "WORKFLOW_RUN_EVENT",
        "WORKFLOW_RUN_CONCLUSION",
        "WORKFLOW_RUN_HEAD_BRANCH",
        "WORKFLOW_RUN_HEAD_SHA",
        "WORKFLOW_RUN_HEAD_REPO",
        "WORKFLOW_RUN_HTML_URL",
        "TARGET_BRANCH",
    ):
        assert env_key in run_step["env"]

    script_text = (ROOT / "scripts/ci_auto_issue_on_failure.py").read_text(encoding="utf-8")
    assert "import subprocess" not in script_text and "urlopen" not in script_text


def test_fingerprint_stability_matrix_normalization_and_format():
    jobs_310 = [
        {
            "name": "test (3.10)",
            "conclusion": "failure",
            "steps": [
                {"name": "Run pytest", "conclusion": "failure"},
                {"name": "Checkout", "conclusion": "success"},
                {"name": "Lint", "conclusion": "failure"},
            ],
        },
        {"name": "lint", "conclusion": "success", "steps": []},
    ]
    jobs_311 = [
        {"name": "lint", "conclusion": "success", "steps": []},
        {
            "name": "test (3.11)",
            "conclusion": "failure",
            "steps": [
                {"name": "Lint", "conclusion": "failure"},
                {"name": "Run pytest", "conclusion": "failure"},
            ],
        },
    ]
    jobs_both_legs = [
        {
            "name": "test (3.10)",
            "conclusion": "failure",
            "steps": [
                {"name": "Lint", "conclusion": "failure"},
                {"name": "Run pytest", "conclusion": "failure"},
            ],
        },
        {
            "name": "test (3.11)",
            "conclusion": "failure",
            "steps": [
                {"name": "Run pytest", "conclusion": "failure"},
                {"name": "Lint", "conclusion": "failure"},
            ],
        },
    ]
    fp_310 = m.build_fingerprint("CI", m.extract_failed_jobs(jobs_310))
    fp_311 = m.build_fingerprint("CI", m.extract_failed_jobs(jobs_311))
    fp_both = m.build_fingerprint("CI", m.extract_failed_jobs(jobs_both_legs))
    assert fp_310 == fp_311 == fp_both
    assert fp_310.startswith("<!-- auto-issue-fingerprint:ci:test:")
    assert re.fullmatch(r"<!-- auto-issue-fingerprint:[a-z0-9-]+:[a-z0-9-]+:[0-9a-f]{12} -->", fp_310)

    # 剥离矩阵括号后为空时回退原始 job 名
    assert m._normalize_job_name_for_fingerprint("(3.11)") == "(3.11)"

    jobs_other_step = [
        {
            "name": "test (3.12)",
            "conclusion": "failure",
            "steps": [{"name": "Install deps", "conclusion": "failure"}],
        }
    ]
    fp_other = m.build_fingerprint("CI", m.extract_failed_jobs(jobs_other_step))
    assert fp_other != fp_310


def test_creates_new_issue_when_no_open_match():
    jobs = [
        {
            "name": "bandit",
            "conclusion": "failure",
            "steps": [{"name": "Gate high-severity Python findings", "conclusion": "failure"}],
        }
    ]
    # 返回里夹带一个带相同指纹的 PR 条目（含 pull_request 字段），应被忽略
    fp = m.build_fingerprint("Security Scan", m.extract_failed_jobs(jobs))
    fake_pr_item = {"number": 50, "body": fp, "pull_request": {"url": "https://api.github.com/..."}}
    client = FakeIssueClient(
        jobs=jobs,
        issues=[fake_pr_item],
        responses=[(201, {"number": 401}, {})],
    )
    env = _base_env(WORKFLOW_NAME="Security Scan", WORKFLOW_RUN_EVENT="schedule")
    assert m.run_from_env(env, client) == 0
    posts = [c for c in client.calls if c[0] == "POST"]
    assert len(posts) == 1
    _, path, payload = posts[0]
    assert path == f"/repos/{REPO}/issues"
    assert payload["labels"] == ["bug", "ci-failure", "source:auto"]
    assert fp in payload["body"]
    assert "<!-- auto-issue-run:987654321:1 -->" in payload["body"]
    assert SHA in payload["body"]
    assert f"https://github.com/{REPO}/actions/runs/987654321" in payload["body"]
    assert "Gate high-severity Python findings" in payload["body"]


def test_appends_comment_on_matching_open_issue_and_attempt_idempotency():
    jobs = [
        {
            "name": "coverage",
            "conclusion": "failure",
            "steps": [{"name": "Run pytest with coverage", "conclusion": "failure"}],
        }
    ]
    fp = m.build_fingerprint("Coverage", m.extract_failed_jobs(jobs))
    # 向后兼容旧格式 run marker（不含 attempt）
    legacy_issue = {
        "number": 388,
        "body": f"{fp}\n<!-- auto-issue-run:111111111 -->\ninitial failure",
    }

    # 新的 run_id (attempt=1)：追加一条评论
    client_new = FakeIssueClient(
        jobs=jobs,
        issues=[legacy_issue],
        comments=[{"body": "<!-- auto-issue-run:222222222:1 -->\nolder rerun"}],
        responses=[(201, {"id": 99}, {})],
    )
    assert m.run_from_env(
        _base_env(WORKFLOW_NAME="Coverage", WORKFLOW_RUN_ID="333333333", WORKFLOW_RUN_ATTEMPT="1"),
        client_new,
    ) == 0
    posts = [c for c in client_new.calls if c[0] == "POST"]
    assert len(posts) == 1
    assert posts[0][1] == f"/repos/{REPO}/issues/388/comments"
    assert "<!-- auto-issue-run:333333333:1 -->" in posts[0][2]["body"]
    assert SHA in posts[0][2]["body"]

    # 同一 run_id 在 attempt=1 已评论后，attempt=2 再次失败：应追加新评论
    client_attempt2 = FakeIssueClient(
        jobs=jobs,
        issues=[legacy_issue],
        comments=[{"body": "<!-- auto-issue-run:333333333:1 -->\nfirst attempt"}],
        responses=[(201, {"id": 100}, {})],
    )
    assert m.run_from_env(
        _base_env(WORKFLOW_NAME="Coverage", WORKFLOW_RUN_ID="333333333", WORKFLOW_RUN_ATTEMPT="2"),
        client_attempt2,
    ) == 0
    posts2 = [c for c in client_attempt2.calls if c[0] == "POST"]
    assert len(posts2) == 1
    assert posts2[0][1] == f"/repos/{REPO}/issues/388/comments"
    assert "<!-- auto-issue-run:333333333:2 -->" in posts2[0][2]["body"]
    assert "attempt 2" in posts2[0][2]["body"]

    # 重复投递同一 run_id + attempt=2：幂等跳过
    client_dup_attempt2 = FakeIssueClient(
        jobs=jobs,
        issues=[legacy_issue],
        comments=[
            {"body": "<!-- auto-issue-run:333333333:1 -->\nfirst attempt"},
            {"body": "<!-- auto-issue-run:333333333:2 -->\nsecond attempt"},
        ],
    )
    assert m.run_from_env(
        _base_env(WORKFLOW_NAME="Coverage", WORKFLOW_RUN_ID="333333333", WORKFLOW_RUN_ATTEMPT="2"),
        client_dup_attempt2,
    ) == 0
    assert not any(c[0] == "POST" for c in client_dup_attempt2.calls)

    # 旧格式标记（无 attempt）对 attempt=1 向后兼容去重，但 attempt=2 仍可追加
    client_legacy_attempt1 = FakeIssueClient(jobs=jobs, issues=[legacy_issue])
    assert m.run_from_env(
        _base_env(WORKFLOW_NAME="Coverage", WORKFLOW_RUN_ID="111111111", WORKFLOW_RUN_ATTEMPT="1"),
        client_legacy_attempt1,
    ) == 0
    assert not any(c[0] == "POST" for c in client_legacy_attempt1.calls)


@pytest.mark.parametrize(
    "overrides",
    [
        {"WORKFLOW_RUN_HEAD_BRANCH": "feature/x"},
        {"WORKFLOW_RUN_CONCLUSION": "success"},
        {"WORKFLOW_RUN_CONCLUSION": "cancelled"},
        {"WORKFLOW_RUN_EVENT": "pull_request"},
        {"WORKFLOW_RUN_EVENT": "pull_request_target"},
        {"WORKFLOW_RUN_HEAD_REPO": "external-fork/assistant"},
        {"WORKFLOW_RUN_HEAD_REPO": ""},
    ],
)
def test_skips_non_main_non_failure_or_pr_runs(overrides):
    client = FakeIssueClient()
    assert m.run_from_env(_base_env(**overrides), client) == 0
    assert client.calls == []


def test_missing_head_repo_fails_closed():
    env = _base_env()
    env.pop("WORKFLOW_RUN_HEAD_REPO")
    client = FakeIssueClient()
    assert m.run_from_env(env, client) == 0
    assert client.calls == []


def test_sanitizes_untrusted_text_and_spoofed_run_url():
    jobs = [
        {
            "name": "job --> evil\x00name",
            "conclusion": "failure",
            "steps": [{"name": "step <!-- bad -->", "conclusion": "failure"}],
        }
    ]
    client = FakeIssueClient(jobs=jobs, issues=[], responses=[(201, {"number": 402}, {})])
    env = _base_env(WORKFLOW_RUN_HTML_URL="https://evil.example/phish")
    assert m.run_from_env(env, client) == 0
    payload = next(c[2] for c in client.calls if c[0] == "POST")
    assert "https://evil.example" not in payload["body"]
    assert f"https://github.com/{REPO}/actions/runs/987654321" in payload["body"]
    assert "\x00" not in payload["body"]
    # 除了我们自己构造的合法 HTML 注释标记外，job/step 内容里的 --> 必须被转义
    lines_without_markers = [
        line for line in payload["body"].splitlines()
        if not line.startswith("<!-- auto-issue-")
    ]
    assert all("-->" not in line for line in lines_without_markers)
