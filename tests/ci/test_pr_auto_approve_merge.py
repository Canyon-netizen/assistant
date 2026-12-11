"""同仓审批合并契约与无网络回归测试。"""
from copy import deepcopy
from pathlib import Path

import pytest

from scripts import ci_pr_auto_approve_merge as m

ROOT = Path(__file__).resolve().parents[2]
SHA = "c2f4071a09ab1e44ce5dc5d60a9a9129fbe80049f1c972e9c4db31d15c73c5a1"
SHA2 = "d3f5071a09ab1e44ce5dc5d60a9a9129fbe80049f1c972e9c4db31d15c73c5b2"
SHA3 = "e4f6071a09ab1e44ce5dc5d60a9a9129fbe80049f1c972e9c4db31d15c73c5c3"
SHA4 = "f5f7071a09ab1e44ce5dc5d60a9a9129fbe80049f1c972e9c4db31d15c73c5d4"
SHA5 = "16f8071a09ab1e44ce5dc5d60a9a9129fbe80049f1c972e9c4db31d15c73c5e5"
REPO = "Canyon-netizen/assistant"


def pr(*, number=11, sha=SHA, labels=None, changed_files=1, include_changed_files=True, head_ref="feat/demo"):
    label_list = [{"name": "ai-approved"}] if labels is None else [{"name": name} for name in labels]
    obj = dict(
        number=number,
        state="open",
        draft=False,
        author_association="OWNER",
        user={"login": "Canyon-netizen", "type": "User"},
        node_id=f"PR_{number}",
        labels=label_list,
        base={"ref": "main", "repo": {"full_name": REPO}},
        head={"ref": head_ref, "sha": sha, "repo": {"full_name": REPO, "fork": False}},
    )
    if include_changed_files:
        obj["changed_files"] = changed_files
    return obj


def pr_list_item(*, number=11, sha=SHA, labels=None):
    """模拟真实 GitHub /pulls 列表接口：不返回 changed_files 字段。"""
    return pr(number=number, sha=sha, labels=labels, include_changed_files=False)


def checks():
    return [dict(id=i, name=n, status="completed", conclusion="success")
            for i, n in enumerate(m.REQUIRED_PR_GATE_CHECKS, 1)]


def _gql_review_threads(nodes=(), *, review_decision="APPROVED", has_next=False, end_cursor=None):
    return {
        "data": {
            "repository": {
                "pullRequest": {
                    "reviewDecision": review_decision,
                    "reviewThreads": {
                        "pageInfo": {"hasNextPage": has_next, "endCursor": end_cursor},
                        "nodes": list(nodes),
                    },
                }
            }
        }
    }


class FakeClient:
    def __init__(
        self,
        responses=(),
        reviews=(),
        gql_error=None,
        gql_responses=(),
        commit_pulls=(),
        open_pulls=None,
        files=None,
        check_runs=None,
        pr_details_by_num=None,
        files_by_num=None,
        check_runs_by_sha=None,
    ):
        self.responses = list(responses)
        self.reviews = list(reviews)
        self.calls = []
        self.gql_error = gql_error
        self.gql_responses = list(gql_responses)
        self.commit_pulls = list(commit_pulls)
        self.open_pulls = [pr()] if open_pulls is None else list(open_pulls)
        self.files = [{"filename": "core/paper_scoring.py"}] if files is None else list(files)
        self.check_runs = checks() if check_runs is None else list(check_runs)
        self.pr_details_by_num = dict(pr_details_by_num or {})
        self.files_by_num = dict(files_by_num or {})
        self.check_runs_by_sha = dict(check_runs_by_sha or {})

    def request_json(self, method, path, payload=None):
        self.calls.append((method, path, payload))
        if method == "GET" and self.pr_details_by_num:
            parts = path.strip("/").split("/")
            if len(parts) == 5 and parts[0] == "repos" and parts[3] == "pulls" and parts[4].isdigit():
                num = int(parts[4])
                if num in self.pr_details_by_num:
                    return 200, self.pr_details_by_num[num], {}
        return self.responses.pop(0)

    def paginate_list(self, path, item_key=None, max_pages=10):
        self.calls.append(("GET", path, None))
        if "/reviews" in path:
            return self.reviews
        if "/files" in path:
            if self.files_by_num:
                num = int(path.split("/pulls/")[1].split("/")[0])
                if num in self.files_by_num:
                    return self.files_by_num[num]
            return self.files
        if "/check-runs" in path:
            if self.check_runs_by_sha:
                sha = path.split("/commits/")[1].split("/")[0]
                if sha in self.check_runs_by_sha:
                    return self.check_runs_by_sha[sha]
            return self.check_runs
        if "/jobs" in path:
            return checks()
        if "/commits/" in path and "/pulls" in path:
            return self.commit_pulls
        return self.open_pulls

    def graphql(self, query, variables):
        self.calls.append(("GRAPHQL", query, variables))
        if self.gql_error:
            raise m.GitHubApiError(self.gql_error)
        if self.gql_responses:
            return self.gql_responses.pop(0)
        if "reviewThreads" in query:
            return _gql_review_threads([])
        return {"data": {}}


def test_workflow_contract():
    yaml = pytest.importorskip("yaml")
    text = (ROOT / ".github/workflows/pr-auto-approve-merge.yml").read_text(encoding="utf-8")
    doc = yaml.safe_load(text)
    triggers = doc.get("on", doc.get(True))
    assert "pull_request_target" not in triggers
    assert triggers["workflow_run"] == {
        "workflows": ["PR Gate", "PR Auto Merge Signal"],
        "types": ["completed"],
    }
    assert triggers["workflow_dispatch"]["inputs"]["pr_number"] == {"required": False, "type": "string"}
    assert doc["permissions"] == {}
    assert doc["concurrency"] == {
        "group": "pr-auto-approve-merge-main",
        "cancel-in-progress": False,
    }
    assert list(doc["jobs"]) == ["auto-approve-and-merge"]
    job = doc["jobs"]["auto-approve-and-merge"]
    cond = job["if"]
    assert "pull_request_target" not in cond
    for snippet in (
        "github.event_name == 'workflow_dispatch'",
        "github.event.workflow_run.event == 'pull_request'",
        "github.event.workflow_run.conclusion == 'success'",
        "github.event.workflow_run.head_repository != null",
        "github.event.workflow_run.head_repository.fork == false",
        "github.event.workflow_run.head_repository.full_name == github.repository",
    ):
        assert snippet in cond, f"job if 条件缺少 {snippet}"
    assert job["permissions"] == dict(
        actions="write", checks="read", contents="write", issues="write", **{"pull-requests": "write"},
    )
    checkout, run = job["steps"]
    assert checkout["uses"] == "actions/checkout@v7"
    assert checkout["with"] == {"ref": "${{ github.event.repository.default_branch }}", "persist-credentials": False}
    assert "${{" not in run["run"]
    assert run["env"]["TARGET_BASE_BRANCH"] == "main"
    assert run["env"]["WORKFLOW_RUN_NAME"] == "${{ github.event.workflow_run.name }}"
    for obsolete in ("PR_EVENT_ACTION", "PR_EVENT_NUMBER", "PR_EVENT_HEAD_SHA", "PR_EVENT_LABEL_NAME"):
        assert obsolete not in run["env"]
    assert not any(k.startswith(("PR_EVENT_", "PULL_REQUEST_")) for k in run["env"])
    script = (ROOT / "scripts/ci_pr_auto_approve_merge.py").read_text(encoding="utf-8")
    assert "ai-approved" in text and "auto-merge" in text
    assert "绝不能绕过" in text and "绝不能绕过" in script
    assert "pull_request_target" not in script
    assert "delete-branch" not in text + script
    assert "/git/refs/heads/" in script
    assert "import subprocess" not in script and "urlopen" not in script


def test_signal_workflow_contract():
    yaml = pytest.importorskip("yaml")
    text = (ROOT / ".github/workflows/pr-auto-merge-signal.yml").read_text(encoding="utf-8")
    doc = yaml.safe_load(text)
    assert doc["name"] == "PR Auto Merge Signal"
    triggers = doc.get("on", doc.get(True))
    assert list(triggers) == ["pull_request"]
    assert triggers["pull_request"] == {
        "branches": ["main"],
        "types": ["ready_for_review", "labeled"],
    }
    assert doc["permissions"] == {}
    assert doc["concurrency"]["cancel-in-progress"] is False
    assert "actions/checkout" not in text
    jobs = doc["jobs"]
    assert len(jobs) == 1
    job = next(iter(jobs.values()))
    assert "permissions" not in job
    assert isinstance(job.get("timeout-minutes"), int) and job["timeout-minutes"] <= 10
    cond = job["if"]
    for snippet in (
        "github.event.pull_request.state == 'open'",
        "github.event.pull_request.draft == false",
        "github.event.pull_request.head.repo.fork == false",
        "github.event.pull_request.head.repo.full_name == github.repository",
        "github.event.action == 'ready_for_review'",
        "github.event.action == 'labeled'",
        "github.event.label.name == 'ai-approved'",
        "github.event.label.name == 'auto-merge'",
    ):
        assert snippet in cond, f"signal job if 条件缺少 {snippet}"
    steps = job["steps"]
    assert len(steps) == 1
    step = steps[0]
    assert "uses" not in step
    assert "${{" not in step["run"]
    env = step.get("env") or {}
    assert env["PR_NUMBER"] == "${{ github.event.pull_request.number }}"
    assert env["PR_ACTION"] == "${{ github.event.action }}"
    assert env["PR_LABEL"] == "${{ github.event.label.name }}"
    assert env["PR_HEAD_SHA"] == "${{ github.event.pull_request.head.sha }}"


@pytest.mark.parametrize("sha,ok", [(SHA, True), ("a" * 40, True), ("A" * 64, False), ("a" * 41, False), ("a" * 63, False), (SHA + "\n", False)])
def test_sha(sha, ok):
    value = pr()
    value["head"]["sha"] = sha
    assert m.evaluate_pr_eligibility(value, repo=REPO)[0] is ok


@pytest.mark.parametrize(
    "change",
    [
        "fork",
        "repo",
        "missing",
        "draft",
        "draft_missing",
        "base",
        "external",
        "bot",
        "closed",
        "sha",
        "missing_ai_approved",
        "needs_human",
        "changes_requested",
        "labels_missing",
    ],
)
def test_eligibility_rejections(change):
    p = pr()
    if change == "fork":
        p["head"]["repo"]["fork"] = True
    if change == "repo":
        p["head"]["repo"]["full_name"] = "other/repo"
    if change == "missing":
        p["head"]["repo"] = None
    if change == "draft":
        p["draft"] = True
    if change == "draft_missing":
        p.pop("draft")
    if change == "base":
        p["base"]["ref"] = "dev"
    if change == "external":
        p["author_association"] = "CONTRIBUTOR"
    if change == "bot":
        p["user"] = {"login": "dependabot[bot]", "type": "Bot"}
    if change == "closed":
        p["state"] = "closed"
    if change == "sha":
        p["head"]["sha"] = "b" * 40
    if change == "missing_ai_approved":
        p["labels"] = [{"name": "auto-merge"}]
    if change == "needs_human":
        p["labels"] = [{"name": "ai-approved"}, {"name": "needs-human"}]
    if change == "changes_requested":
        p["labels"] = [{"name": "ai-approved"}, {"name": "changes-requested"}]
    if change == "labels_missing":
        p.pop("labels")
    assert not m.evaluate_pr_eligibility(p, repo=REPO, expected_head_sha=SHA)[0]


def test_checks():
    assert not m.verify_pr_gate_checks(checks()[1:])[0]
    bad = checks()
    bad[0]["conclusion"] = "failure"
    assert not m.verify_pr_gate_checks(bad)[0]
    assert not m.verify_pr_gate_checks(checks(), workflow_run_jobs=bad)[0]
    pending = checks() + [dict(id=99, name=m.REQUIRED_PR_GATE_CHECKS[0], status="in_progress")]
    assert not m.verify_pr_gate_checks(pending, require_no_pending=True)[0]
    assert m.verify_pr_gate_checks(pending, workflow_run_jobs=checks())[0]


@pytest.mark.parametrize("state,sha,posted", [("APPROVED", SHA, False), ("DISMISSED", SHA, True), ("APPROVED", "b" * 40, True), ("CHANGES_REQUESTED", SHA, True)])
def test_reviews(state, sha, posted):
    reviews = [dict(id=1, user={"login": m.BOT_LOGIN}, commit_id=sha, state=state),
               dict(id=2, user={"login": m.BOT_LOGIN}, commit_id=SHA, state="COMMENTED")]
    client = FakeClient([(200, {}, {})], reviews)
    assert m.approve_pr(client, REPO, 11, SHA) is posted
    assert any(c[0] == "POST" for c in client.calls) is posted


def test_has_blocking_changes_requested():
    assert m.has_blocking_changes_requested([
        {"id": 1, "user": {"login": "reviewer-a"}, "state": "CHANGES_REQUESTED"},
        {"id": 2, "user": {"login": "reviewer-a"}, "state": "COMMENTED"},
    ])
    assert not m.has_blocking_changes_requested([
        {"id": 1, "user": {"login": "reviewer-a"}, "state": "CHANGES_REQUESTED"},
        {"id": 3, "user": {"login": "reviewer-a"}, "state": "APPROVED"},
    ])
    assert not m.has_blocking_changes_requested([
        {"id": 1, "user": {"login": "reviewer-a"}, "state": "CHANGES_REQUESTED"},
        {"id": 3, "user": {"login": "reviewer-a"}, "state": "DISMISSED"},
    ])
    assert m.has_blocking_changes_requested([
        {"id": 1, "user": {"login": "reviewer-a"}, "state": "CHANGES_REQUESTED"},
        {"id": 2, "user": {"login": "reviewer-b"}, "state": "APPROVED"},
    ])


def test_review_threads_resolved_paginated_and_fail_closed():
    ok_client = FakeClient(gql_responses=[
        _gql_review_threads([{"isResolved": True}], has_next=True, end_cursor="c1"),
        _gql_review_threads([{"isResolved": True}], has_next=False, end_cursor="c2"),
    ])
    assert m.check_review_threads_resolved(ok_client, REPO, 11)[0] is True

    unresolved_client = FakeClient(gql_responses=[
        _gql_review_threads([{"isResolved": True}], has_next=True, end_cursor="c1"),
        _gql_review_threads([{"isResolved": False}], has_next=False, end_cursor="c2"),
    ])
    ok, reason = m.check_review_threads_resolved(unresolved_client, REPO, 11)
    assert ok is False and "1" in reason

    cr_client = FakeClient(gql_responses=[
        _gql_review_threads([], review_decision="CHANGES_REQUESTED"),
    ])
    ok, reason = m.check_review_threads_resolved(cr_client, REPO, 11)
    assert ok is False and "CHANGES_REQUESTED" in reason

    # 游标循环、超页数、响应缺失与 GraphQL 异常均必须 fail-closed 抛错
    loop_client = FakeClient(gql_responses=[
        _gql_review_threads([], has_next=True, end_cursor="same"),
        _gql_review_threads([], has_next=True, end_cursor="same"),
    ])
    with pytest.raises(m.GitHubApiError, match="游标"):
        m.check_review_threads_resolved(loop_client, REPO, 11)

    overflow_client = FakeClient(gql_responses=[
        _gql_review_threads([], has_next=True, end_cursor="c1"),
        _gql_review_threads([], has_next=True, end_cursor="c2"),
    ])
    with pytest.raises(m.GitHubApiError, match="上限"):
        m.check_review_threads_resolved(overflow_client, REPO, 11, max_pages=2)

    with pytest.raises(m.GitHubApiError):
        m.check_review_threads_resolved(FakeClient(gql_responses=[{"data": {"repository": {"pullRequest": None}}}]), REPO, 11)

    with pytest.raises(m.GitHubApiError):
        m.check_review_threads_resolved(FakeClient(gql_error="GraphQL timeout"), REPO, 11)


@pytest.mark.parametrize(
    "path,expected",
    [
        (".github/workflows/pr-gate.yml", True),
        (".github/CODEOWNERS", True),
        (".github/codeql/codeql-config.yml", True),
        (".github/dependabot.yml", True),
        ("scripts/ci_pr_auto_approve_merge.py", True),
        ("scripts/ci_auto_issue_on_failure.py", True),
        ("scripts/write_source_manifest.py", True),
        ("packaging/macos/Info.plist", True),
        ("scripts/release/release.py", True),
        ("scripts/installer/install_log.py", True),
        ("install.sh", True),
        ("app/backend/security.py", True),
        ("app/backend/openai_auth_api.py", True),
        ("app/backend/assets_api.py", True),
        ("core/agent_permissions.py", True),
        ("sandbox/runner.py", True),
        ("harness/packages/credentials/index.ts", True),
        ("harness/packages/host/nexus-bridge/src/proxy.ts", True),
        ("harness/apps/desktop/scripts/notarize.mjs", True),
        ("harness/apps/desktop/windows-signing/sign.ps1", True),
        ("harness/apps/desktop/installer/nsis.nsh", True),
        ("harness/apps/desktop/packaging/dmg.json", True),
        ("harness/apps/desktop/publishing/upload.mjs", True),
        ("harness/apps/desktop/electron-builder.config.mjs", True),
        ("harness/apps/desktop/electron-builder.config.d.mts", True),
        ("harness/apps/desktop/src/oauth_client.ts", True),
        ("agents/bridge/oauth_store.py", True),
        ("../escape.py", True),
        ("", True),
        ("core/paper_scoring.py", False),
        ("core/token_efficiency.py", False),
        ("app/backend/server.py", False),
        ("harness/apps/desktop/src/ui_theme.ts", False),
        ("tests/ci/test_pr_auto_approve_merge.py", False),
        ("agents/tests/test_auth.py", False),
        ("docs/dev/security-whitepaper.md", False),
    ],
)
def test_high_risk_path_detection(path, expected):
    assert m.is_high_risk_path(path) is expected


def test_find_high_risk_paths_renames_and_incomplete_listing():
    hits = m.find_high_risk_paths(
        [
            {"filename": "core/foo.py"},
            {"filename": "core/moved.py", "previous_filename": "scripts/ci_secret_scan.py"},
            {"filename": ".github/workflows/ci.yml"},
        ],
        expected_count=3,
    )
    assert hits == [".github/workflows/ci.yml", "scripts/ci_secret_scan.py"]

    with pytest.raises(m.GitHubApiError, match="不完整"):
        m.find_high_risk_paths([{"filename": "core/foo.py"}], expected_count=5)

    with pytest.raises(m.GitHubApiError, match="为空"):
        m.find_high_risk_paths([], expected_count=1)

    for invalid_count in (None, True, False, 0, -2, "1"):
        with pytest.raises(m.GitHubApiError, match="changed_files"):
            m.find_high_risk_paths([{"filename": "core/foo.py"}], expected_count=invalid_count)


def test_workflow_run_backfills_pr_detail_for_changed_files_and_guards_sha(monkeypatch):
    from unittest.mock import Mock
    close_hook = Mock(return_value=("no_linked_issues", "无同仓关联 Issue"))
    delete_hook = Mock(return_value=("deleted", "已删除同仓源分支: feat/demo"))
    release_hook = Mock(return_value=("skipped", "版本未递增"))
    monkeypatch.setattr(m, "close_linked_issues_for_merged_pr", close_hook)
    monkeypatch.setattr(m, "delete_merged_pr_branch", delete_hook)
    monkeypatch.setattr(m, "maybe_trigger_release_for_main", release_hook)

    env = dict(
        GITHUB_REPOSITORY=REPO,
        GITHUB_EVENT_NAME="workflow_run",
        WORKFLOW_RUN_NAME="PR Gate",
        WORKFLOW_RUN_EVENT="pull_request",
        WORKFLOW_RUN_CONCLUSION="success",
        WORKFLOW_RUN_ID="47273324205",
        WORKFLOW_RUN_HEAD_SHA=SHA,
    )

    # 1) 真实列表接口不含 changed_files：自动补拉单 PR 详情并放行
    list_item = pr_list_item(number=11, sha=SHA)
    assert "changed_files" not in list_item
    detail_ok = pr(number=11, sha=SHA, changed_files=1)
    client_ok = FakeClient(
        responses=[(200, {}, {}), (200, {"merged": True}, {})],
        open_pulls=[list_item],
        pr_details_by_num={11: detail_ok},
    )
    assert m.run_from_env(env, client_ok) == 0
    assert ("GET", f"/repos/{REPO}/pulls/11", None) in client_ok.calls
    assert any(c[0] == "PUT" and c[1].endswith("/pulls/11/merge") for c in client_ok.calls)

    # 2) 回查详情时 head.sha 已变化：严格 fail-closed 阻断（返回 1，无写操作）
    detail_stale = pr(number=11, sha=SHA2, changed_files=1)
    client_stale = FakeClient(
        open_pulls=[pr_list_item(number=11, sha=SHA)],
        pr_details_by_num={11: detail_stale},
    )
    assert m.run_from_env(env, client_stale) == 1
    assert not any(c[0] in {"POST", "PUT"} for c in client_stale.calls)

    # 3) 回查详情声明 changed_files=3 但 /files 仅返回 1 条：严格 fail-closed 阻断
    detail_incomplete = pr(number=11, sha=SHA, changed_files=3)
    client_incomplete = FakeClient(
        open_pulls=[pr_list_item(number=11, sha=SHA)],
        pr_details_by_num={11: detail_incomplete},
        files=[{"filename": "core/paper_scoring.py"}],
    )
    assert m.run_from_env(env, client_incomplete) == 1
    assert not any(c[0] in {"POST", "PUT"} for c in client_incomplete.calls)


def test_catchup_sweep_merges_queued_ready_prs_and_skips_ineligible(monkeypatch):
    from unittest.mock import Mock
    close_hook = Mock(return_value=("no_linked_issues", "无同仓关联 Issue"))
    delete_hook = Mock(return_value=("deleted", "已删除同仓源分支: feat/demo"))
    release_hook = Mock(return_value=("skipped", "版本未递增"))
    monkeypatch.setattr(m, "close_linked_issues_for_merged_pr", close_hook)
    monkeypatch.setattr(m, "delete_merged_pr_branch", delete_hook)
    monkeypatch.setattr(m, "maybe_trigger_release_for_main", release_hook)

    # PR #11 为本次触发目标；#22/#26 为被并发顶掉遗留的就绪 PR（列表无 changed_files）；
    # #23 存在 pending 必检；#24 缺 ai-approved；#25 命中高风险路径
    pr11 = pr_list_item(number=11, sha=SHA)
    pr22 = pr_list_item(number=22, sha=SHA2)
    pr23 = pr_list_item(number=23, sha=SHA3)
    pr24 = pr_list_item(number=24, sha=SHA4, labels=["auto-merge"])
    pr25 = pr_list_item(number=25, sha=SHA5)
    pr26 = pr_list_item(number=26, sha="27f9071a09ab1e44ce5dc5d60a9a9129fbe80049f1c972e9c4db31d15c73c5f6")

    pending_for_23 = checks() + [dict(id=99, name=m.REQUIRED_PR_GATE_CHECKS[0], status="in_progress")]
    client = FakeClient(
        responses=[
            # PR #11 approve + merge
            (200, {}, {}), (200, {"merged": True}, {}),
            # PR #22 approve + merge
            (200, {}, {}), (200, {"merged": True}, {}),
            # PR #25 high-risk needs-human label
            (200, [{"name": "needs-human"}], {}),
            # PR #26 approve + merge
            (200, {}, {}), (200, {"merged": True}, {}),
        ],
        open_pulls=[pr11, pr22, pr23, pr24, pr25, pr26],
        pr_details_by_num={
            11: pr(number=11, sha=SHA, changed_files=1),
            22: pr(number=22, sha=SHA2, changed_files=1),
            25: pr(number=25, sha=SHA5, changed_files=1),
            26: pr(number=26, sha=pr26["head"]["sha"], changed_files=1),
        },
        check_runs_by_sha={
            SHA: checks(),
            SHA2: checks(),
            SHA3: pending_for_23,
            SHA5: checks(),
            pr26["head"]["sha"]: checks(),
        },
        files_by_num={
            11: [{"filename": "core/a.py"}],
            22: [{"filename": "core/b.py"}],
            25: [{"filename": "harness/apps/desktop/windows-signing/sign.ps1"}],
            26: [{"filename": "core/c.py"}],
        },
    )
    env = dict(
        GITHUB_REPOSITORY=REPO,
        GITHUB_EVENT_NAME="workflow_run",
        WORKFLOW_RUN_NAME="PR Gate",
        WORKFLOW_RUN_EVENT="pull_request",
        WORKFLOW_RUN_CONCLUSION="success",
        WORKFLOW_RUN_ID="47273324205",
        WORKFLOW_RUN_HEAD_SHA=SHA,
    )
    assert m.run_from_env(env, client) == 0

    merged_paths = [c[1] for c in client.calls if c[0] == "PUT" and c[1].endswith("/merge")]
    assert merged_paths == [
        f"/repos/{REPO}/pulls/11/merge",
        f"/repos/{REPO}/pulls/22/merge",
        f"/repos/{REPO}/pulls/26/merge",
    ]
    label_posts = [c for c in client.calls if c[0] == "POST" and c[1].endswith("/labels")]
    assert label_posts == [
        ("POST", f"/repos/{REPO}/issues/25/labels", {"labels": ["needs-human"]}),
    ]
    assert close_hook.call_count == 3
    assert delete_hook.call_count == 3
    assert release_hook.call_count == 3


def test_high_risk_blocks_and_labels_needs_human_idempotently(capsys):
    # 命中高风险路径时拒绝审批和合并，并自动追加 needs-human 标签
    client = FakeClient(
        responses=[(200, [{"name": "needs-human"}], {})],
        files=[{"filename": ".github/workflows/pr-gate.yml"}],
    )
    env = dict(
        GITHUB_REPOSITORY=REPO,
        GITHUB_EVENT_NAME="workflow_run",
        WORKFLOW_RUN_NAME="PR Gate",
        WORKFLOW_RUN_EVENT="pull_request",
        WORKFLOW_RUN_CONCLUSION="success",
        WORKFLOW_RUN_ID="47273324205",
        WORKFLOW_RUN_HEAD_SHA=SHA,
    )
    assert m.run_from_env(env, client) == 0
    out = capsys.readouterr().out
    assert ".github/workflows/pr-gate.yml" in out
    assert "needs-human" in out
    posts = [c for c in client.calls if c[0] == "POST"]
    assert posts == [("POST", f"/repos/{REPO}/issues/11/labels", {"labels": ["needs-human"]})]
    assert not any(c[0] == "PUT" for c in client.calls)

    # 已有 needs-human 时幂等不重复打标
    already_labeled = pr(labels=["ai-approved", "needs-human"])
    assert m.ensure_needs_human_label(FakeClient(), REPO, already_labeled) is False


@pytest.mark.parametrize("mode,outcome", [("direct", "merged"), ("auto", "auto_merge_enabled"), ("clean", "merged"), ("merged", "already_merged"), ("changed", None)])
def test_merge(mode, outcome):
    latest = deepcopy(pr())
    latest["merged"] = mode == "merged"
    if mode == "changed":
        latest["head"]["sha"] = "b" * 40
    responses = [(200, {"merged": True}, {})] if mode == "direct" else [(405, {}, {}), (200, latest, {}), (200, {"merged": True}, {})]
    client = FakeClient(responses, gql_error="Pull request is in clean status" if mode == "clean" else None)
    if outcome is None:
        with pytest.raises(m.GitHubApiError, match="SHA"):
            m.squash_merge_or_arm_auto_merge(client, REPO, pr(), SHA)
    else:
        assert m.squash_merge_or_arm_auto_merge(client, REPO, pr(), SHA) == outcome
    if mode == "auto":
        assert "mergeMethod: SQUASH" in client.calls[-1][1]
        assert client.calls[-1][2]["expectedHeadOid"] == SHA


@pytest.mark.parametrize(
    "event,extra_env,needs_get_pr,expect_jobs_fetch",
    [
        ("workflow_run", {"WORKFLOW_RUN_NAME": "PR Gate"}, False, True),
        ("workflow_run", {"WORKFLOW_RUN_NAME": "PR Auto Merge Signal"}, False, False),
        ("workflow_dispatch", {"INPUT_PR_NUMBER": "11"}, True, False),
        ("workflow_dispatch", {"INPUT_PR_NUMBER": ""}, False, False),
    ],
)
def test_entrypoint(event, extra_env, needs_get_pr, expect_jobs_fetch, monkeypatch):
    from unittest.mock import Mock
    close_hook = Mock(return_value=("already_closed", "关联 Issue 已关闭: [34]"))
    delete_hook = Mock(return_value=("deleted", "已删除同仓源分支: feat/demo"))
    hook = Mock(return_value=("skipped", "版本未递增"))
    monkeypatch.setattr(m, "close_linked_issues_for_merged_pr", close_hook)
    monkeypatch.setattr(m, "delete_merged_pr_branch", delete_hook)
    monkeypatch.setattr(m, "maybe_trigger_release_for_main", hook)
    env = dict(
        GITHUB_REPOSITORY=REPO,
        GITHUB_EVENT_NAME=event,
        WORKFLOW_RUN_EVENT="pull_request",
        WORKFLOW_RUN_CONCLUSION="success",
        WORKFLOW_RUN_ID="47273324205",
        WORKFLOW_RUN_HEAD_SHA=SHA,
        **extra_env,
    )
    responses = ([(200, pr(), {})] if needs_get_pr else []) + [(200, {}, {}), (200, {"merged": True}, {})]
    client = FakeClient(responses)
    assert m.run_from_env(env, client) == 0
    jobs_calls = [c for c in client.calls if "/actions/runs/" in c[1] and "/jobs" in c[1]]
    assert bool(jobs_calls) is expect_jobs_fetch
    merge_calls = [c for c in client.calls if c[0] == "PUT" and c[1].endswith("/merge")]
    assert len(merge_calls) == 1
    assert merge_calls[0][2] == {"sha": SHA, "merge_method": "squash"}
    close_hook.assert_called_once_with(client, REPO, 11, base_branch="main")
    delete_hook.assert_called_once_with(client, REPO, 11, base_branch="main")
    hook.assert_called_once_with(client, REPO, base_branch="main")


@pytest.mark.parametrize("bad_name", ["", "   ", "CI", "CodeQL", "PR Gate 2", "pr gate", "Untrusted Workflow"])
def test_workflow_run_name_whitelist_fail_closed(bad_name, capsys):
    client = FakeClient()
    env = dict(
        GITHUB_REPOSITORY=REPO,
        GITHUB_EVENT_NAME="workflow_run",
        WORKFLOW_RUN_NAME=bad_name,
        WORKFLOW_RUN_EVENT="pull_request",
        WORKFLOW_RUN_CONCLUSION="success",
        WORKFLOW_RUN_ID="47273324205",
        WORKFLOW_RUN_HEAD_SHA=SHA,
    )
    assert m.run_from_env(env, client) == 1
    assert client.calls == []
    assert "白名单" in capsys.readouterr().out


def test_workflow_run_missing_name_and_removed_pull_request_target_fail_closed():
    # 缺少 WORKFLOW_RUN_NAME 必须 fail-closed
    missing_env = dict(
        GITHUB_REPOSITORY=REPO,
        GITHUB_EVENT_NAME="workflow_run",
        WORKFLOW_RUN_EVENT="pull_request",
        WORKFLOW_RUN_CONCLUSION="success",
        WORKFLOW_RUN_ID="47273324205",
        WORKFLOW_RUN_HEAD_SHA=SHA,
    )
    client_missing = FakeClient()
    assert m.run_from_env(missing_env, client_missing) == 1
    assert client_missing.calls == []

    # pull_request_target 已废弃移除，传入必须 fail-closed
    prt_env = dict(
        GITHUB_REPOSITORY=REPO,
        GITHUB_EVENT_NAME="pull_request_target",
        PR_EVENT_ACTION="ready_for_review",
        PR_EVENT_NUMBER="11",
        PR_EVENT_HEAD_SHA=SHA,
    )
    client_prt = FakeClient()
    assert m.run_from_env(prt_env, client_prt) == 1
    assert client_prt.calls == []


def test_signal_workflow_run_differential_verification_and_guards(monkeypatch):
    from unittest.mock import Mock
    close_hook = Mock(return_value=("no_linked_issues", "无同仓关联 Issue"))
    delete_hook = Mock(return_value=("deleted", "已删除同仓源分支: feat/demo"))
    release_hook = Mock(return_value=("skipped", "版本未递增"))
    monkeypatch.setattr(m, "close_linked_issues_for_merged_pr", close_hook)
    monkeypatch.setattr(m, "delete_merged_pr_branch", delete_hook)
    monkeypatch.setattr(m, "maybe_trigger_release_for_main", release_hook)

    pending_checks = checks() + [dict(id=99, name=m.REQUIRED_PR_GATE_CHECKS[0], status="in_progress")]

    # 1) 来自 PR Gate 时：读取 run jobs 且允许同 SHA 上存在其它 pending rerun（require_no_pending=False）
    gate_env = dict(
        GITHUB_REPOSITORY=REPO,
        GITHUB_EVENT_NAME="workflow_run",
        WORKFLOW_RUN_NAME="PR Gate",
        WORKFLOW_RUN_EVENT="pull_request",
        WORKFLOW_RUN_CONCLUSION="success",
        WORKFLOW_RUN_ID="47273324205",
        WORKFLOW_RUN_HEAD_SHA=SHA,
    )
    gate_client = FakeClient([(200, {}, {}), (200, {"merged": True}, {})], check_runs=pending_checks)
    assert m.run_from_env(gate_env, gate_client) == 0
    assert any("/actions/runs/47273324205/jobs" in c[1] for c in gate_client.calls)
    assert any(c[0] == "PUT" and c[1].endswith("/pulls/11/merge") for c in gate_client.calls)

    # 2) 来自 PR Auto Merge Signal 时：绝不拉信号 run jobs 且 require_no_pending=True，存在 pending 必检必须阻断
    signal_env = dict(gate_env, WORKFLOW_RUN_NAME="PR Auto Merge Signal")
    pending_client = FakeClient(check_runs=pending_checks)
    assert m.run_from_env(signal_env, pending_client) == 0
    assert not any("/jobs" in c[1] for c in pending_client.calls)
    assert not any(c[0] in {"POST", "PUT"} for c in pending_client.calls)

    # 3) 来自 PR Auto Merge Signal 且存在未解决 review thread 或 CHANGES_REQUESTED 时必须跳过
    unresolved_client = FakeClient(gql_responses=[_gql_review_threads([{"isResolved": False}])])
    assert m.run_from_env(signal_env, unresolved_client) == 0
    assert not any("/jobs" in c[1] for c in unresolved_client.calls)
    assert not any(c[0] in {"POST", "PUT"} for c in unresolved_client.calls)

    cr_review_client = FakeClient(
        reviews=[{"id": 5, "user": {"login": "maintainer"}, "state": "CHANGES_REQUESTED"}],
    )
    assert m.run_from_env(signal_env, cr_review_client) == 0
    assert not any("/jobs" in c[1] for c in cr_review_client.calls)
    assert not any(c[0] in {"POST", "PUT"} for c in cr_review_client.calls)


def test_pagination_and_graphql_errors():
    client = m.GitHubApiClient("test")
    fake = FakeClient([(200, [{"id": 1}], {"Link": '<https://evil.example/x>; rel="next"'})])
    client.request_json = fake.request_json
    with pytest.raises(m.GitHubApiError, match="URL"):
        client.paginate_list("/items")
    fake.responses = [(200, {"errors": [{"message": "full error detail"}]}, {})]
    with pytest.raises(m.GitHubApiError, match="full error detail"):
        client.graphql("query", {})


def test_race_merged_during_graphql_and_dispatch_ineligible():
    unmerged, merged = deepcopy(pr()), deepcopy(pr())
    unmerged["merged"], merged["merged"] = False, True
    client = FakeClient([(405, {}, {}), (200, unmerged, {}), (200, merged, {})],
                        gql_error="Pull request is already merged")
    assert m.squash_merge_or_arm_auto_merge(client, REPO, pr(), SHA) == "already_merged"

    fork_pr = deepcopy(pr())
    fork_pr["head"]["repo"]["fork"] = True
    dispatch_client = FakeClient([(200, fork_pr, {})])
    env = dict(GITHUB_REPOSITORY=REPO, GITHUB_EVENT_NAME="workflow_dispatch", INPUT_PR_NUMBER=" 11 ")
    assert m.run_from_env(env, dispatch_client) == 1


@pytest.mark.parametrize('outcome', ['merged', 'already_merged', 'auto_merge_enabled', 'skipped'])
def test_release_hook_outcomes(monkeypatch, outcome):
    from unittest.mock import Mock
    close_hook = Mock(return_value=('no_linked_issues', '无同仓关联 Issue'))
    delete_hook = Mock(return_value=('deleted', '已删除同仓源分支: feat/demo'))
    hook = Mock(return_value=('skipped', '版本未递增'))
    monkeypatch.setattr(m, 'close_linked_issues_for_merged_pr', close_hook)
    monkeypatch.setattr(m, 'delete_merged_pr_branch', delete_hook)
    monkeypatch.setattr(m, 'maybe_trigger_release_for_main', hook)
    monkeypatch.setattr(m, 'squash_merge_or_arm_auto_merge', Mock(return_value=outcome))
    if outcome == 'skipped':
        monkeypatch.setattr(m, 'evaluate_pr_eligibility', lambda *a, **kw: (False, '跳过'))
    client = FakeClient([(200, {}, {})])
    assert m.run_from_env(dict(GITHUB_REPOSITORY=REPO, GITHUB_EVENT_NAME='workflow_dispatch'), client) == 0
    expected_calls = int(outcome in {'merged', 'already_merged'})
    assert close_hook.call_count == expected_calls
    assert delete_hook.call_count == expected_calls
    assert hook.call_count == expected_calls


def _gql_pr(nodes, *, merged=True, base_ref="main", has_next=False, end_cursor=None):
    return {
        "data": {
            "repository": {
                "pullRequest": {
                    "merged": merged,
                    "baseRefName": base_ref,
                    "closingIssuesReferences": {
                        "pageInfo": {"hasNextPage": has_next, "endCursor": end_cursor},
                        "nodes": nodes,
                    },
                }
            }
        }
    }


def test_close_linked_issues_same_repo_paginated_and_idempotent():
    page1 = _gql_pr([
        {"number": 18, "state": "OPEN", "repository": {"nameWithOwner": REPO}},
        {"number": 19, "state": "CLOSED", "repository": {"nameWithOwner": REPO}},
        {"number": 99, "state": "OPEN", "repository": {"nameWithOwner": "other/repo"}},
        {"number": True, "state": "OPEN", "repository": {"nameWithOwner": REPO}},
    ], has_next=True, end_cursor="cursor-1")
    page2 = _gql_pr([
        {"number": 18, "state": "OPEN", "repository": {"nameWithOwner": REPO}},
        {"number": 22, "state": "OPEN", "repository": {"nameWithOwner": REPO.upper()}},
    ], has_next=False, end_cursor="cursor-2")
    client = FakeClient(
        responses=[(200, {"state": "closed"}, {}), (200, {"state": "closed"}, {})],
        gql_responses=[page1, page2],
    )
    status, detail = m.close_linked_issues_for_merged_pr(client, REPO, 25)
    assert status == "closed"
    assert "[18, 22]" in detail
    patches = [c for c in client.calls if c[0] == "PATCH"]
    assert patches == [
        ("PATCH", f"/repos/{REPO}/issues/18", {"state": "closed", "state_reason": "completed"}),
        ("PATCH", f"/repos/{REPO}/issues/22", {"state": "closed", "state_reason": "completed"}),
    ]


def test_close_linked_issues_guards_and_partial_failure():
    # 未合并、目标分支不匹配、全已关、无关联均不得发 PATCH
    for gql, expected_status in [
        (_gql_pr([{"number": 18, "state": "OPEN", "repository": {"nameWithOwner": REPO}}], merged=False), "skipped"),
        (_gql_pr([{"number": 18, "state": "OPEN", "repository": {"nameWithOwner": REPO}}], base_ref="dev"), "skipped"),
        (_gql_pr([{"number": 18, "state": "CLOSED", "repository": {"nameWithOwner": REPO}}]), "already_closed"),
        (_gql_pr([]), "no_linked_issues"),
        ({"data": {"repository": {"pullRequest": None}}}, "skipped"),
    ]:
        client = FakeClient(gql_responses=[gql])
        status, _ = m.close_linked_issues_for_merged_pr(client, REPO, 29)
        assert status == expected_status
        assert not [c for c in client.calls if c[0] == "PATCH"]

    # 单条 PATCH 失败不阻断其余 Issue 关闭
    client = FakeClient(
        responses=[(502, {"message": "bad gateway"}, {}), (200, {"state": "closed"}, {})],
        gql_responses=[_gql_pr([
            {"number": 31, "state": "OPEN", "repository": {"nameWithOwner": REPO}},
            {"number": 32, "state": "OPEN", "repository": {"nameWithOwner": REPO}},
        ])],
    )
    status, detail = m.close_linked_issues_for_merged_pr(client, REPO, 29)
    assert status == "partial_failed"
    assert "[32]" in detail and "(31, 502)" in detail

    for bad_repo, bad_num in [("bad repo", 1), (REPO, 0), (REPO, True)]:
        with pytest.raises(m.GitHubApiError):
            m.close_linked_issues_for_merged_pr(FakeClient(), bad_repo, bad_num)


def test_post_merge_close_error_does_not_block_release(monkeypatch):
    from unittest.mock import Mock
    delete_hook = Mock(return_value=("deleted", "已删除同仓源分支: feat/demo"))
    hook = Mock(return_value=("triggered", "已触发发布"))
    monkeypatch.setattr(m, "close_linked_issues_for_merged_pr", Mock(side_effect=m.GitHubApiError("HTTP 502")))
    monkeypatch.setattr(m, "delete_merged_pr_branch", delete_hook)
    monkeypatch.setattr(m, "maybe_trigger_release_for_main", hook)
    client = FakeClient([(200, {}, {}), (200, {"merged": True}, {})])
    assert m.run_from_env(dict(GITHUB_REPOSITORY=REPO, GITHUB_EVENT_NAME="workflow_dispatch"), client) == 0
    delete_hook.assert_called_once_with(client, REPO, 11, base_branch="main")
    hook.assert_called_once_with(client, REPO, base_branch="main")


def test_delete_merged_pr_branch_preserves_slashes_and_is_idempotent():
    merged_pr = pr(number=304, head_ref="codex/foo-bar")
    merged_pr["merged"] = True
    merged_pr["state"] = "closed"
    matching_ref = {"ref": "refs/heads/codex/foo-bar", "object": {"sha": SHA}}

    # 1) SHA 一致时正常删除包含 `/` 的同仓特性分支（保留 `/` 路径分隔符）
    client = FakeClient([(200, merged_pr, {}), (200, matching_ref, {}), (204, None, {})])
    status, detail = m.delete_merged_pr_branch(client, REPO, 304)
    assert status == "deleted" and "codex/foo-bar" in detail
    assert client.calls == [
        ("GET", f"/repos/{REPO}/pulls/304", None),
        ("GET", f"/repos/{REPO}/git/ref/heads/codex/foo-bar", None),
        ("DELETE", f"/repos/{REPO}/git/refs/heads/codex/foo-bar", None),
    ]

    # 2) DELETE 返回 HTTP 404 与 422 均按幂等已删除处理
    for code in (404, 422):
        idem_client = FakeClient([
            (200, merged_pr, {}),
            (200, matching_ref, {}),
            (code, {"message": "Reference does not exist"}, {}),
        ])
        status, detail = m.delete_merged_pr_branch(idem_client, REPO, 304)
        assert status == "already_deleted" and str(code) in detail

    # 3) GET /git/ref 返回 404 时直接视为 already_deleted 且不发 DELETE
    ref_404_client = FakeClient([(200, merged_pr, {}), (404, {"message": "Not Found"}, {})])
    status, detail = m.delete_merged_pr_branch(ref_404_client, REPO, 304)
    assert status == "already_deleted" and "404" in detail
    assert not any(c[0] == "DELETE" for c in ref_404_client.calls)

    # 4) GET /git/ref 返回前缀匹配 list 或 ref 不匹配 dict 时视为 already_deleted 且不发 DELETE
    for non_exact_ref in (
        [{"ref": "refs/heads/codex/foo-bar-next", "object": {"sha": SHA}}],
        {"ref": "refs/heads/codex/foo-bar-next", "object": {"sha": SHA}},
    ):
        prefix_client = FakeClient([(200, merged_pr, {}), (200, non_exact_ref, {})])
        status, _ = m.delete_merged_pr_branch(prefix_client, REPO, 304)
        assert status == "already_deleted"
        assert not any(c[0] == "DELETE" for c in prefix_client.calls)

    # 5) 远端分支 SHA 漂移或 object 缺失时跳过拒绝误删，绝不发 DELETE
    for drifted_ref in (
        {"ref": "refs/heads/codex/foo-bar", "object": {"sha": SHA2}},
        {"ref": "refs/heads/codex/foo-bar", "object": None},
    ):
        drifted_client = FakeClient([(200, merged_pr, {}), (200, drifted_ref, {})])
        status, detail = m.delete_merged_pr_branch(drifted_client, REPO, 304)
        assert status == "skipped" and "SHA" in detail
        assert not any(c[0] == "DELETE" for c in drifted_client.calls)


@pytest.mark.parametrize(
    "case,mutate",
    [
        ("protected_main", lambda p: p["head"].__setitem__("ref", "main")),
        ("protected_master", lambda p: p["head"].__setitem__("ref", "master")),
        ("protected_dev", lambda p: p["head"].__setitem__("ref", "dev")),
        ("fork_flag", lambda p: p["head"]["repo"].__setitem__("fork", True)),
        ("other_head_repo", lambda p: p["head"]["repo"].__setitem__("full_name", "other/assistant")),
        ("missing_head_repo", lambda p: p["head"].__setitem__("repo", None)),
        ("other_base_ref", lambda p: p["base"].__setitem__("ref", "dev")),
        ("other_base_repo", lambda p: p["base"]["repo"].__setitem__("full_name", "other/assistant")),
        ("unmerged", lambda p: p.__setitem__("merged", False)),
        ("merged_missing", lambda p: p.pop("merged", None)),
        ("dotdot_ref", lambda p: p["head"].__setitem__("ref", "feat/../main")),
        ("leading_slash", lambda p: p["head"].__setitem__("ref", "/feat/x")),
        ("trailing_slash", lambda p: p["head"].__setitem__("ref", "feat/x/")),
        ("double_slash", lambda p: p["head"].__setitem__("ref", "feat//x")),
        ("dot_segment", lambda p: p["head"].__setitem__("ref", "feat/./x")),
        ("empty_ref", lambda p: p["head"].__setitem__("ref", "")),
        ("invalid_chars", lambda p: p["head"].__setitem__("ref", "feat bad?ref")),
        ("invalid_head_sha", lambda p: p["head"].__setitem__("sha", "not-a-sha")),
        ("missing_head_sha", lambda p: p["head"].pop("sha", None)),
    ],
)
def test_delete_merged_pr_branch_skips_protected_fork_unmerged_or_invalid(case, mutate):
    merged_pr = pr(number=309, head_ref="ci/automation-issue-309")
    merged_pr["merged"] = True
    merged_pr["state"] = "closed"
    mutate(merged_pr)

    client = FakeClient([(200, merged_pr, {})])
    status, _ = m.delete_merged_pr_branch(client, REPO, 309)
    assert status == "skipped", f"case={case} 应跳过删除"
    assert not any("/git/ref" in c[1] or c[0] == "DELETE" for c in client.calls)


def test_post_merge_branch_delete_500_warns_without_blocking_release(monkeypatch, capsys):
    from unittest.mock import Mock
    close_hook = Mock(return_value=("no_linked_issues", "无同仓关联 Issue"))
    release_hook = Mock(return_value=("triggered", "已触发发布"))
    monkeypatch.setattr(m, "close_linked_issues_for_merged_pr", close_hook)
    monkeypatch.setattr(m, "maybe_trigger_release_for_main", release_hook)

    merged_pr = pr(number=309, head_ref="ci/automation-issue-309")
    merged_pr["merged"] = True
    merged_pr["state"] = "closed"
    matching_ref = {"ref": "refs/heads/ci/automation-issue-309", "object": {"sha": SHA}}

    # 1) DELETE 返回 HTTP 500 时记录警告但不阻断 release_hook
    client = FakeClient([
        (200, merged_pr, {}),
        (200, matching_ref, {}),
        (500, {"message": "Internal Server Error"}, {}),
    ])
    m._run_post_merge_hooks(client, REPO, 309, base_branch="main")
    out = capsys.readouterr().out
    assert "清理已合并源分支失败（不阻断发布检查）" in out
    assert "HTTP 500" in out
    close_hook.assert_called_once_with(client, REPO, 309, base_branch="main")
    release_hook.assert_called_once_with(client, REPO, base_branch="main")

    # 2) GET /git/ref 返回 HTTP 502 时同样记录警告且不阻断 release_hook
    close_hook.reset_mock()
    release_hook.reset_mock()
    ref_err_client = FakeClient([
        (200, merged_pr, {}),
        (502, {"message": "Bad Gateway"}, {}),
    ])
    m._run_post_merge_hooks(ref_err_client, REPO, 309, base_branch="main")
    out2 = capsys.readouterr().out
    assert "清理已合并源分支失败（不阻断发布检查）" in out2
    assert "HTTP 502" in out2
    assert not any(c[0] == "DELETE" for c in ref_err_client.calls)
    close_hook.assert_called_once_with(ref_err_client, REPO, 309, base_branch="main")
    release_hook.assert_called_once_with(ref_err_client, REPO, base_branch="main")


def test_workflow_run_already_auto_merged_fallback(monkeypatch):
    from unittest.mock import Mock
    close_hook = Mock(return_value=("closed", "已补录关闭关联 Issue: [34]"))
    delete_hook = Mock(return_value=("deleted", "已删除同仓源分支: feat/demo"))
    release_hook = Mock(return_value=("skipped", "版本未递增"))
    monkeypatch.setattr(m, "close_linked_issues_for_merged_pr", close_hook)
    monkeypatch.setattr(m, "delete_merged_pr_branch", delete_hook)
    monkeypatch.setattr(m, "maybe_trigger_release_for_main", release_hook)

    merged_pr = deepcopy(pr())
    merged_pr["number"] = 29
    merged_pr["state"] = "closed"
    merged_pr["merged_at"] = "2026-12-05T03:37:49Z"

    # 同提交关联的非法 PR（未合并 / fork / 非 main）必须被过滤
    unmerged = deepcopy(merged_pr)
    unmerged["number"] = 90
    unmerged["merged_at"] = None
    fork_merged = deepcopy(merged_pr)
    fork_merged["number"] = 91
    fork_merged["head"]["repo"]["fork"] = True
    dev_merged = deepcopy(merged_pr)
    dev_merged["number"] = 92
    dev_merged["base"]["ref"] = "dev"

    client = FakeClient(open_pulls=[], commit_pulls=[unmerged, fork_merged, dev_merged, merged_pr])
    env = dict(
        GITHUB_REPOSITORY=REPO, GITHUB_EVENT_NAME="workflow_run",
        WORKFLOW_RUN_NAME="PR Gate",
        WORKFLOW_RUN_EVENT="pull_request", WORKFLOW_RUN_CONCLUSION="success",
        WORKFLOW_RUN_ID="47273324205", WORKFLOW_RUN_HEAD_SHA=SHA,
    )
    assert m.run_from_env(env, client) == 0
    close_hook.assert_called_once_with(client, REPO, 29, base_branch="main")
    delete_hook.assert_called_once_with(client, REPO, 29, base_branch="main")
    release_hook.assert_called_once_with(client, REPO, base_branch="main")
