#!/usr/bin/env python3
"""仅为同仓维护者 PR 审批并 Squash 合并；所有写操作绑定已检查的 SHA。"""
from __future__ import annotations

import http.client
import json
import os
import re
from typing import Any
from urllib.parse import quote, urlsplit

try:
    from scripts.ci_auto_release_on_bump import maybe_trigger_release_for_main
except ImportError:
    from ci_auto_release_on_bump import maybe_trigger_release_for_main

REQUIRED_PR_GATE_CHECKS = (
    "Lint & Hygiene", "Frontend Tests", "Backend Smoke & Route Guard", "Secret & Security Guard",
)
TRUSTED_AUTHOR_ASSOCIATIONS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})
BOT_LOGIN = "github-actions[bot]"
SHA_RE = re.compile(r"^[0-9a-f]{40}(?:[0-9a-f]{24})?$")
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
PR_NUMBER_RE = re.compile(r"^[1-9][0-9]*$")
BRANCH_RE = re.compile(r"^[A-Za-z0-9._/-]+$")


class GitHubApiError(RuntimeError):
    """API 请求失败或响应不符合契约。"""


class GitHubApiClient:
    def __init__(self, token: str):
        self.token = token

    def request_json(self, method, path, payload=None) -> tuple[int, Any, dict[str, str]]:
        if not path.startswith("/") or path.startswith("//"):
            raise GitHubApiError("API 路径无效")
        connection = http.client.HTTPSConnection("api.github.com", timeout=30)
        try:
            connection.request(method, path, body=None if payload is None else json.dumps(payload), headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "assistant-pr-auto-approve-merge",
                "Content-Type": "application/json",
            })
            response = connection.getresponse()
            raw = response.read()
            try:
                data = json.loads(raw) if raw.strip() else None
            except (ValueError, UnicodeError) as exc:
                raise GitHubApiError(f"HTTP {response.status}: JSON 响应无效") from exc
            return response.status, data, {k.lower(): v for k, v in response.getheaders()}
        finally:
            connection.close()

    def paginate_list(self, path, item_key=None, max_pages=10) -> list[dict]:
        result = []
        seen = set()
        for _ in range(max_pages):
            if path in seen:
                raise GitHubApiError("分页循环")
            seen.add(path)
            status, data, headers = self.request_json("GET", path)
            _require_success(status, data)
            items = data.get(item_key) if item_key and isinstance(data, dict) else data
            if not isinstance(items, list) or any(not isinstance(x, dict) for x in items):
                raise GitHubApiError("列表响应无效")
            result.extend(items)
            link = next((v for k, v in headers.items() if k.lower() == "link"), "")
            matches = re.findall(r'<([^>]+)>;\s*rel="next"', link)
            if not matches:
                return result
            parsed = urlsplit(matches[0])
            if (parsed.scheme != "https" or parsed.netloc != "api.github.com"
                    or not parsed.path.startswith("/") or parsed.fragment):
                raise GitHubApiError("不安全的分页 URL")
            path = parsed.path + ("?" + parsed.query if parsed.query else "")
        raise GitHubApiError("分页超过上限，拒绝使用不完整结果")

    def graphql(self, query, variables) -> dict:
        status, data, _ = self.request_json("POST", "/graphql", {"query": query, "variables": variables})
        _require_success(status, data)
        if not isinstance(data, dict) or data.get("errors"):
            raise GitHubApiError(f"GraphQL: {json.dumps(data, ensure_ascii=False)}")
        return data


def _require_success(status, data):
    if not 200 <= status < 300:
        raise GitHubApiError(f"HTTP {status}: {json.dumps(data, ensure_ascii=False)}")


def _get(client, path):
    status, data, _ = client.request_json("GET", path)
    _require_success(status, data)
    return data


def evaluate_pr_eligibility(pr, *, repo, target_base_branch="main", expected_head_sha=None):
    try:
        if pr.get("state") != "open" or pr.get("draft") is not False:
            return False, "PR 未开放或为 Draft"
        base, head = pr["base"], pr["head"]
        if base["ref"] != target_base_branch or base["repo"]["full_name"].lower() != repo.lower():
            return False, "目标仓库或分支不匹配"
        head_repo = head.get("repo")
        if (not isinstance(head_repo, dict) or not head_repo
                or head_repo.get("full_name", "").lower() != repo.lower()
                or head_repo.get("fork") is not False):
            return False, "不是同仓非 Fork PR"
        if (pr.get("author_association") not in TRUSTED_AUTHOR_ASSOCIATIONS
                or (pr.get("user") or {}).get("type") != "User"):
            return False, "作者不是受信任的人类维护者"
        sha = head["sha"]
        if not isinstance(sha, str) or not SHA_RE.fullmatch(sha):
            return False, "head SHA 无效"
        if expected_head_sha is not None and sha != expected_head_sha:
            return False, "head SHA 已变化"
        return True, "符合资格"
    except (KeyError, TypeError, AttributeError):
        return False, "PR 字段缺失或格式无效"


def verify_pr_gate_checks(check_runs, *, workflow_run_jobs=None, require_no_pending=False):
    for records, completed_only in (
        (workflow_run_jobs, False), (check_runs, not require_no_pending),
    ):
        if records is None:
            continue
        for name in REQUIRED_PR_GATE_CHECKS:
            candidates = [x for x in records if x.get("name") == name]
            if completed_only:
                candidates = [x for x in candidates if x.get("status") == "completed"]
            latest = max(candidates, key=lambda x: x.get("id", 0), default={})
            if latest.get("status") != "completed" or latest.get("conclusion") != "success":
                return False, f"必检未通过: {name}"
    if check_runs is None:
        return False, "缺少 check runs"
    return True, "必检全部通过"


def is_already_approved_for_sha(reviews, head_sha, bot_login=BOT_LOGIN):
    relevant = [r for r in reviews if (r.get("user") or {}).get("login") == bot_login
                and r.get("commit_id") == head_sha
                and r.get("state") in {"APPROVED", "CHANGES_REQUESTED", "DISMISSED"}]
    return max(relevant, key=lambda r: r.get("id", 0), default={}).get("state") == "APPROVED"


def approve_pr(client, repo, pr_number, head_sha):
    path = f"/repos/{repo}/pulls/{pr_number}/reviews"
    if is_already_approved_for_sha(client.paginate_list(path + "?per_page=100"), head_sha):
        return False
    status, data, _ = client.request_json("POST", path, {
        "commit_id": head_sha, "event": "APPROVE",
        "body": "Auto-approved: all required PR Gate checks passed for this same-repository PR.",
    })
    _require_success(status, data)
    return True


AUTO_MERGE_QUERY = """mutation($pullRequestId: ID!, $expectedHeadOid: GitObjectID!) {
  enablePullRequestAutoMerge(input: {pullRequestId: $pullRequestId,
    mergeMethod: SQUASH, expectedHeadOid: $expectedHeadOid}) {
    pullRequest { id }
  }
}"""


def squash_merge_or_arm_auto_merge(client, repo, pr, head_sha):
    path = f"/repos/{repo}/pulls/{pr['number']}"
    payload = {"sha": head_sha, "merge_method": "squash"}
    status, data, _ = client.request_json("PUT", path + "/merge", payload)
    if status == 200 and isinstance(data, dict) and data.get("merged") is True:
        return "merged"
    if status not in (405, 409):
        raise GitHubApiError(f"Squash 合并失败 HTTP {status}: {data}")
    latest = _get(client, path)
    if latest.get("merged") is True:
        return "already_merged"
    if latest.get("head", {}).get("sha") != head_sha:
        raise GitHubApiError("head SHA 已变化，中止合并")
    try:
        client.graphql(AUTO_MERGE_QUERY, {"pullRequestId": latest["node_id"], "expectedHeadOid": head_sha})
        return "auto_merge_enabled"
    except GitHubApiError as exc:
        if "clean status" not in str(exc).lower():
            if _get(client, path).get("merged") is True:
                return "already_merged"
            raise
    status, data, _ = client.request_json("PUT", path + "/merge", payload)
    if status == 200 and isinstance(data, dict) and data.get("merged") is True:
        return "merged"
    if status in (405, 409) and _get(client, path).get("merged") is True:
        return "already_merged"
    raise GitHubApiError(f"clean status 后重试合并失败 HTTP {status}: {data}")


def run_from_env(environ, client=None):
    try:
        repo = environ.get("GITHUB_REPOSITORY", "").strip()
        base = environ.get("TARGET_BASE_BRANCH", "main").strip()
        event = environ.get("GITHUB_EVENT_NAME", "").strip()
        number = environ.get("INPUT_PR_NUMBER", "").strip()
        expected = None
        if not REPO_RE.fullmatch(repo) or not BRANCH_RE.fullmatch(base):
            raise GitHubApiError("仓库或目标分支无效")
        if event == "workflow_run":
            expected = environ.get("WORKFLOW_RUN_HEAD_SHA", "").strip()
            run_id = environ.get("WORKFLOW_RUN_ID", "").strip()
            if (environ.get("WORKFLOW_RUN_EVENT") != "pull_request"
                    or environ.get("WORKFLOW_RUN_CONCLUSION") != "success"
                    or not PR_NUMBER_RE.fullmatch(run_id) or not SHA_RE.fullmatch(expected)):
                raise GitHubApiError("workflow_run 上下文无效")
            number = ""
        elif event != "workflow_dispatch" or (number and not PR_NUMBER_RE.fullmatch(number)):
            raise GitHubApiError("触发事件或 PR 编号无效")
        if client is None:
            token = environ.get("GITHUB_TOKEN", "")
            if not token:
                raise GitHubApiError("缺少 GITHUB_TOKEN")
            client = GitHubApiClient(token)
        root = f"/repos/{repo}"
        prs = ([_get(client, f"{root}/pulls/{number}")] if number else
               client.paginate_list(f"{root}/pulls?state=open&base={quote(base, safe='')}&per_page=100"))
        if expected:
            prs = [p for p in prs if (p.get("head") or {}).get("sha") == expected]
        jobs = (client.paginate_list(f"{root}/actions/runs/{run_id}/jobs?per_page=100", "jobs")
                if event == "workflow_run" and prs else None)
        if not prs:
            print("没有匹配的开放 PR")
        for pr in prs:
            eligible, reason = evaluate_pr_eligibility(pr, repo=repo, target_base_branch=base, expected_head_sha=expected)
            if eligible:
                sha = pr["head"]["sha"]
                checks = client.paginate_list(f"{root}/commits/{sha}/check-runs?per_page=100", "check_runs")
                eligible, reason = verify_pr_gate_checks(checks, workflow_run_jobs=jobs,
                                                        require_no_pending=event == "workflow_dispatch")
            if not eligible:
                print(f"PR #{pr.get('number')}: 跳过，{reason}")
                if number:
                    return 1
                continue
            approve_pr(client, repo, pr["number"], sha)
            outcome = squash_merge_or_arm_auto_merge(client, repo, pr, sha)
            print(f"PR #{pr['number']}: {outcome}")
            if outcome in {"merged", "already_merged"}:
                print(*maybe_trigger_release_for_main(client, repo, base_branch=base))
        return 0
    except (GitHubApiError, OSError, http.client.HTTPException, ValueError, KeyError, TypeError) as exc:
        print(f"自动审批合并失败: {exc}")
        return 1


def main():
    return run_from_env(os.environ)


if __name__ == "__main__":
    raise SystemExit(main())
