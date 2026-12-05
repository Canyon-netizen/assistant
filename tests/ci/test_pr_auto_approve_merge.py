"""同仓审批合并契约与无网络回归测试。"""
from copy import deepcopy
from pathlib import Path

import pytest

from scripts import ci_pr_auto_approve_merge as m

ROOT = Path(__file__).resolve().parents[2]
SHA = "c2f4071a09ab1e44ce5dc5d60a9a9129fbe80049f1c972e9c4db31d15c73c5a1"
REPO = "Canyon-netizen/assistant"


def pr():
    return dict(number=11, state="open", draft=False, author_association="OWNER",
                user={"login": "Canyon-netizen", "type": "User"}, node_id="PR_11",
                base={"ref": "main", "repo": {"full_name": REPO}},
                head={"sha": SHA, "repo": {"full_name": REPO, "fork": False}})


def checks():
    return [dict(id=i, name=n, status="completed", conclusion="success")
            for i, n in enumerate(m.REQUIRED_PR_GATE_CHECKS, 1)]


class FakeClient:
    def __init__(self, responses=(), reviews=(), gql_error=None, gql_responses=(), commit_pulls=(), open_pulls=None):
        self.responses = list(responses)
        self.reviews = list(reviews)
        self.calls = []
        self.gql_error = gql_error
        self.gql_responses = list(gql_responses)
        self.commit_pulls = list(commit_pulls)
        self.open_pulls = [pr()] if open_pulls is None else list(open_pulls)

    def request_json(self, method, path, payload=None):
        self.calls.append((method, path, payload))
        return self.responses.pop(0)

    def paginate_list(self, path, item_key=None):
        self.calls.append(("GET", path, None))
        if "/reviews" in path:
            return self.reviews
        if "/check-runs" in path or "/jobs" in path:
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
        return {"data": {}}


def test_workflow_contract():
    yaml = pytest.importorskip("yaml")
    text = (ROOT / ".github/workflows/pr-auto-approve-merge.yml").read_text()
    doc = yaml.safe_load(text)
    triggers = doc.get("on", doc.get(True))
    assert triggers["workflow_run"] == {"workflows": ["PR Gate"], "types": ["completed"]}
    assert triggers["workflow_dispatch"]["inputs"]["pr_number"] == {"required": False, "type": "string"}
    assert doc["permissions"] == {}
    assert doc["concurrency"]["cancel-in-progress"] is False
    assert list(doc["jobs"]) == ["auto-approve-and-merge"]
    job = doc["jobs"]["auto-approve-and-merge"]
    assert job["permissions"] == dict(
        actions="write", checks="read", contents="write", issues="write", **{"pull-requests": "write"},
    )
    checkout, run = job["steps"]
    assert checkout["uses"] == "actions/checkout@v7"
    assert checkout["with"] == {"ref": "${{ github.event.repository.default_branch }}", "persist-credentials": False}
    assert "${{" not in run["run"]
    assert run["env"]["TARGET_BASE_BRANCH"] == "main"
    script = (ROOT / "scripts/ci_pr_auto_approve_merge.py").read_text()
    for forbidden in ("delete-branch", "git/refs/heads"):
        assert forbidden not in text + script
    assert "import subprocess" not in script and "urlopen" not in script


@pytest.mark.parametrize("sha,ok", [(SHA, True), ("a" * 40, True), ("A" * 64, False), ("a" * 41, False), ("a" * 63, False), (SHA + "\n", False)])
def test_sha(sha, ok):
    value = pr()
    value["head"]["sha"] = sha
    assert m.evaluate_pr_eligibility(value, repo=REPO)[0] is ok


@pytest.mark.parametrize("change", ["fork", "repo", "missing", "draft", "draft_missing", "base", "external", "bot", "closed", "sha"])
def test_eligibility_rejections(change):
    p = pr()
    if change == "fork": p["head"]["repo"]["fork"] = True
    if change == "repo": p["head"]["repo"]["full_name"] = "other/repo"
    if change == "missing": p["head"]["repo"] = None
    if change == "draft": p["draft"] = True
    if change == "draft_missing": p.pop("draft")
    if change == "base": p["base"]["ref"] = "dev"
    if change == "external": p["author_association"] = "CONTRIBUTOR"
    if change == "bot": p["user"] = {"login": "dependabot[bot]", "type": "Bot"}
    if change == "closed": p["state"] = "closed"
    if change == "sha": p["head"]["sha"] = "b" * 40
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


@pytest.mark.parametrize("mode,outcome", [("direct", "merged"), ("auto", "auto_merge_enabled"), ("clean", "merged"), ("merged", "already_merged"), ("changed", None)])
def test_merge(mode, outcome):
    latest = deepcopy(pr())
    latest["merged"] = mode == "merged"
    if mode == "changed": latest["head"]["sha"] = "b" * 40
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


@pytest.mark.parametrize("event,number", [("workflow_run", ""), ("workflow_dispatch", "11"), ("workflow_dispatch", "")])
def test_entrypoint(event, number, monkeypatch):
    from unittest.mock import Mock
    close_hook = Mock(return_value=("already_closed", "关联 Issue 已关闭: [34]"))
    hook = Mock(return_value=("skipped", "版本未递增"))
    monkeypatch.setattr(m, "close_linked_issues_for_merged_pr", close_hook)
    monkeypatch.setattr(m, "maybe_trigger_release_for_main", hook)
    env = dict(GITHUB_REPOSITORY=REPO, GITHUB_EVENT_NAME=event, INPUT_PR_NUMBER=number,
               WORKFLOW_RUN_EVENT="pull_request", WORKFLOW_RUN_CONCLUSION="success",
               WORKFLOW_RUN_ID="47273324205", WORKFLOW_RUN_HEAD_SHA=SHA)
    responses = ([(200, pr(), {})] if number else []) + [(200, {}, {}), (200, {"merged": True}, {})]
    client = FakeClient(responses)
    assert m.run_from_env(env, client) == 0
    assert client.calls[-1][2] == {"sha": SHA, "merge_method": "squash"}
    close_hook.assert_called_once_with(client, REPO, 11, base_branch="main")
    hook.assert_called_once_with(client, REPO, base_branch="main")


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
    hook = Mock(return_value=('skipped', '版本未递增'))
    monkeypatch.setattr(m, 'close_linked_issues_for_merged_pr', close_hook)
    monkeypatch.setattr(m, 'maybe_trigger_release_for_main', hook)
    monkeypatch.setattr(m, 'squash_merge_or_arm_auto_merge', Mock(return_value=outcome))
    if outcome == 'skipped':
        monkeypatch.setattr(m, 'evaluate_pr_eligibility', lambda *a, **kw: (False, '跳过'))
    client = FakeClient([(200, {}, {})])
    assert m.run_from_env(dict(GITHUB_REPOSITORY=REPO, GITHUB_EVENT_NAME='workflow_dispatch'), client) == 0
    expected_calls = int(outcome in {'merged', 'already_merged'})
    assert close_hook.call_count == expected_calls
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
    hook = Mock(return_value=("triggered", "已触发发布"))
    monkeypatch.setattr(m, "close_linked_issues_for_merged_pr", Mock(side_effect=m.GitHubApiError("HTTP 502")))
    monkeypatch.setattr(m, "maybe_trigger_release_for_main", hook)
    client = FakeClient([(200, {}, {}), (200, {"merged": True}, {})])
    assert m.run_from_env(dict(GITHUB_REPOSITORY=REPO, GITHUB_EVENT_NAME="workflow_dispatch"), client) == 0
    hook.assert_called_once_with(client, REPO, base_branch="main")


def test_workflow_run_already_auto_merged_fallback(monkeypatch):
    from unittest.mock import Mock
    close_hook = Mock(return_value=("closed", "已补录关闭关联 Issue: [34]"))
    release_hook = Mock(return_value=("skipped", "版本未递增"))
    monkeypatch.setattr(m, "close_linked_issues_for_merged_pr", close_hook)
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
        WORKFLOW_RUN_EVENT="pull_request", WORKFLOW_RUN_CONCLUSION="success",
        WORKFLOW_RUN_ID="47273324205", WORKFLOW_RUN_HEAD_SHA=SHA,
    )
    assert m.run_from_env(env, client) == 0
    close_hook.assert_called_once_with(client, REPO, 29, base_branch="main")
    release_hook.assert_called_once_with(client, REPO, base_branch="main")
