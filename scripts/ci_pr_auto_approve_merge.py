#!/usr/bin/env python3
"""仅为同仓维护者 PR 审批并 Squash 合并；所有写操作绑定已检查的 SHA。

标签语义约束：
- `ai-approved` 是唯一的自动审批放行必要标签；
- `auto-merge` 仅用于重触发工作流，绝不能绕过 `ai-approved` 门槛。
"""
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
PR_GATE_WORKFLOW_NAME = "PR Gate"
PR_AUTO_MERGE_SIGNAL_WORKFLOW_NAME = "PR Auto Merge Signal"
ALLOWED_WORKFLOW_RUN_NAMES = frozenset({
    PR_GATE_WORKFLOW_NAME,
    PR_AUTO_MERGE_SIGNAL_WORKFLOW_NAME,
})
PROTECTED_BRANCHES = frozenset({"main", "master", "dev"})
TRUSTED_AUTHOR_ASSOCIATIONS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})
BOT_LOGIN = "github-actions[bot]"
# `ai-approved` 是唯一的自动审批放行必要标签；`auto-merge` 仅用于重触发工作流，绝不能绕过 `ai-approved` 门槛。
AI_APPROVED_LABEL = "ai-approved"
NEEDS_HUMAN_LABEL = "needs-human"
CHANGES_REQUESTED_LABEL = "changes-requested"
AUTO_MERGE_LABEL = "auto-merge"
BLOCKING_LABELS = (NEEDS_HUMAN_LABEL, CHANGES_REQUESTED_LABEL)
HIGH_RISK_PATH_PREFIXES = (
    ".github/workflows/",
    ".github/codeql/",
    ".github/actions/",
    "scripts/ci_",
    "scripts/release/",
    "scripts/installer/",
    "packaging/",
    "app/installer/",
    "sandbox/",
    "harness/packages/credentials/",
    "harness/scripts/release/",
    "harness/apps/desktop/scripts/",
    "harness/apps/desktop/windows-signing/",
    "harness/apps/desktop/installer/",
    "harness/apps/desktop/packaging/",
    "harness/apps/desktop/publishing/",
)
HIGH_RISK_EXACT_PATHS = frozenset({
    ".github/CODEOWNERS",
    ".github/dependabot.yml",
    "Dockerfile",
    "install.sh",
    "install.ps1",
    "uninstall.sh",
    "app/backend/security.py",
    "app/backend/openai_auth_api.py",
    "app/backend/installer.py",
    "app/backend/assets_api.py",
    "core/agent_permissions.py",
    "skills/skill_market/security_audit.py",
    "scripts/write_source_manifest.py",
    "scripts/ops/uninstall.py",
    "scripts/ops/install_embed_server.py",
    "scripts/ops/collect_install_log.sh",
    "harness/scripts/build-python-release.py",
    "harness/apps/desktop/electron-builder.config.mjs",
    "harness/apps/desktop/electron-builder.config.d.mts",
    "harness/packages/host/nexus-bridge/src/proxy.ts",
})
HIGH_RISK_CODE_PREFIXES = (
    "app/",
    "core/",
    "agents/",
    "skills/",
    "workflows/",
    "scripts/",
    "mcp_server/",
    "router/",
    "executors/",
    "harness/apps/",
    "harness/packages/",
    "harness/scripts/",
)
HIGH_RISK_SECURITY_SEGMENT_RE = re.compile(
    r"(?:^|[/_.-])(?:auth|oauth|credential|credentials|secret|secrets|security|permission|permissions|signing|keychain)(?:[._/-]|$)",
    re.IGNORECASE,
)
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


def extract_pr_labels(pr: dict[str, Any]) -> set[str]:
    raw_labels = pr.get("labels")
    if not isinstance(raw_labels, list):
        raise GitHubApiError("PR 标签字段缺失或格式无效")
    labels: set[str] = set()
    for item in raw_labels:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            raise GitHubApiError("PR 标签项格式无效")
        name = item["name"].strip().lower()
        if name:
            labels.add(name)
    return labels


def _normalize_repo_path(path: str) -> str:
    norm = path.strip().replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm.lstrip("/")


def is_high_risk_path(path: str) -> bool:
    if not isinstance(path, str) or not path.strip():
        return True
    norm = _normalize_repo_path(path)
    if not norm or ".." in norm.split("/"):
        return True
    low = norm.lower()
    if any(low == exact.lower() for exact in HIGH_RISK_EXACT_PATHS):
        return True
    if any(low.startswith(prefix.lower()) for prefix in HIGH_RISK_PATH_PREFIXES):
        return True
    if any(low.startswith(prefix) for prefix in HIGH_RISK_CODE_PREFIXES):
        if "/tests/" not in f"/{low}" and not low.startswith("tests/"):
            if HIGH_RISK_SECURITY_SEGMENT_RE.search(low):
                return True
    return False


def _is_valid_positive_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def find_high_risk_paths(files: list[dict[str, Any]], *, expected_count: int) -> list[str]:
    if not _is_valid_positive_int(expected_count):
        raise GitHubApiError("PR changed_files 缺失或无效，拒绝自动合并")
    if not isinstance(files, list) or not files:
        raise GitHubApiError("PR 变更文件列表为空或无效，拒绝自动合并")
    if len(files) < expected_count:
        raise GitHubApiError(
            f"PR 变更文件列表不完整（获取 {len(files)} / 声明 {expected_count}），拒绝自动合并"
        )
    matched: list[str] = []
    seen: set[str] = set()
    for item in files:
        if not isinstance(item, dict):
            raise GitHubApiError("PR 变更文件项格式无效")
        filename = item.get("filename")
        if not isinstance(filename, str) or not filename.strip():
            raise GitHubApiError("PR 变更文件缺少 filename")
        candidates = [filename]
        prev = item.get("previous_filename")
        if isinstance(prev, str) and prev.strip():
            candidates.append(prev)
        for candidate in candidates:
            norm = _normalize_repo_path(candidate)
            if is_high_risk_path(norm) and norm not in seen:
                seen.add(norm)
                matched.append(norm)
    return sorted(matched)


def ensure_pr_with_changed_files(client, repo: str, pr: dict[str, Any], *, expected_sha: str) -> dict[str, Any]:
    """确保 PR 对象包含有效整数 changed_files；列表接口缺失时回查单 PR 详情并复核 head SHA。"""
    raw_count = pr.get("changed_files")
    if isinstance(raw_count, int) and not isinstance(raw_count, bool):
        return pr
    pr_num = pr.get("number")
    if isinstance(pr_num, bool) or not isinstance(pr_num, int) or pr_num <= 0:
        raise GitHubApiError("PR 编号无效，无法回查详情")
    detail = _get(client, f"/repos/{repo}/pulls/{pr_num}")
    if not isinstance(detail, dict):
        raise GitHubApiError(f"PR #{pr_num} 详情响应无效")
    detail_sha = (detail.get("head") or {}).get("sha")
    if detail_sha != expected_sha:
        raise GitHubApiError(f"PR #{pr_num} 详情 head SHA 已变化，拒绝自动合并")
    if not _is_valid_positive_int(detail.get("changed_files")):
        raise GitHubApiError(f"PR #{pr_num} 详情缺少有效的 changed_files，拒绝自动合并")
    return detail


def ensure_needs_human_label(client, repo: str, pr: dict[str, Any]) -> bool:
    """若 PR 尚未打 needs-human 标签，则幂等追加。返回是否实际发起打标。"""
    labels = extract_pr_labels(pr)
    if NEEDS_HUMAN_LABEL in labels:
        return False
    status, data, _ = client.request_json(
        "POST", f"/repos/{repo}/issues/{pr['number']}/labels",
        {"labels": [NEEDS_HUMAN_LABEL]},
    )
    _require_success(status, data)
    return True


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
        labels = extract_pr_labels(pr)
        for blocking in BLOCKING_LABELS:
            if blocking in labels:
                return False, f"存在阻断标签: {blocking}"
        if AI_APPROVED_LABEL not in labels:
            return False, f"缺少放行标签: {AI_APPROVED_LABEL}"
        return True, "符合资格"
    except (KeyError, TypeError, AttributeError, GitHubApiError) as exc:
        if isinstance(exc, GitHubApiError):
            return False, str(exc)
        return False, "PR 字段缺失或格式无效"


def evaluate_merged_pr_for_post_merge(pr, *, repo, target_base_branch="main", expected_head_sha=None):
    """校验刚刚被自动合并的同仓 PR，供 workflow_run 兜底执行关单与发布检查。"""
    try:
        if pr.get("state") != "closed" or not (pr.get("merged_at") or pr.get("merged") is True):
            return False, "PR 未合并"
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
        return True, "符合后置处理资格"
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


def has_blocking_changes_requested(reviews: list[dict[str, Any]]) -> bool:
    latest_by_reviewer: dict[str, tuple[int, str]] = {}
    for review in reviews:
        if not isinstance(review, dict):
            continue
        state = str(review.get("state") or "").upper()
        if state not in {"APPROVED", "CHANGES_REQUESTED", "DISMISSED"}:
            continue
        reviewer = ((review.get("user") or {}).get("login") or "").strip().lower()
        if not reviewer:
            continue
        review_id = review.get("id", 0)
        if not isinstance(review_id, int) or isinstance(review_id, bool):
            review_id = 0
        prev = latest_by_reviewer.get(reviewer)
        if prev is None or review_id >= prev[0]:
            latest_by_reviewer[reviewer] = (review_id, state)
    return any(state == "CHANGES_REQUESTED" for _, state in latest_by_reviewer.values())


def is_already_approved_for_sha(reviews, head_sha, bot_login=BOT_LOGIN):
    relevant = [r for r in reviews if (r.get("user") or {}).get("login") == bot_login
                and r.get("commit_id") == head_sha
                and r.get("state") in {"APPROVED", "CHANGES_REQUESTED", "DISMISSED"}]
    return max(relevant, key=lambda r: r.get("id", 0), default={}).get("state") == "APPROVED"


def approve_pr(client, repo, pr_number, head_sha, *, reviews=None):
    path = f"/repos/{repo}/pulls/{pr_number}/reviews"
    existing_reviews = (
        client.paginate_list(path + "?per_page=100") if reviews is None else reviews
    )
    if is_already_approved_for_sha(existing_reviews, head_sha):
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

REVIEW_THREADS_QUERY = """query($owner: String!, $name: String!, $number: Int!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      reviewDecision
      reviewThreads(first: 100, after: $cursor) {
        pageInfo { hasNextPage endCursor }
        nodes {
          isResolved
        }
      }
    }
  }
}"""

CLOSING_ISSUES_QUERY = """query($owner: String!, $name: String!, $number: Int!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      merged
      baseRefName
      closingIssuesReferences(first: 100, after: $cursor) {
        pageInfo { hasNextPage endCursor }
        nodes {
          number
          state
          repository { nameWithOwner }
        }
      }
    }
  }
}"""


def check_review_threads_resolved(client, repo: str, pr_number: int, *, max_pages: int = 10) -> tuple[bool, str]:
    """分页校验 PR 是否存在未解决 reviewThread 或 CHANGES_REQUESTED（遇错严格 fail-closed）。"""
    if not REPO_RE.fullmatch(repo):
        raise GitHubApiError("仓库无效")
    if isinstance(pr_number, bool) or not isinstance(pr_number, int) or pr_number <= 0:
        raise GitHubApiError("PR 编号无效")
    owner, name = repo.split("/", 1)
    cursor = None
    seen_cursors: set[str] = set()
    unresolved = 0
    for _ in range(max_pages):
        data = client.graphql(REVIEW_THREADS_QUERY, {
            "owner": owner, "name": name, "number": pr_number, "cursor": cursor,
        })
        pr_data = (((data or {}).get("data") or {}).get("repository") or {}).get("pullRequest")
        if not isinstance(pr_data, dict):
            raise GitHubApiError("未查询到 PR reviewThreads 信息")
        if str(pr_data.get("reviewDecision") or "").upper() == "CHANGES_REQUESTED":
            return False, "存在未解决的 CHANGES_REQUESTED 审查结论"
        threads = pr_data.get("reviewThreads")
        if not isinstance(threads, dict):
            raise GitHubApiError("reviewThreads 响应格式无效")
        nodes = threads.get("nodes")
        if not isinstance(nodes, list):
            raise GitHubApiError("reviewThreads nodes 响应格式无效")
        for node in nodes:
            if not isinstance(node, dict) or not isinstance(node.get("isResolved"), bool):
                raise GitHubApiError("reviewThread 项格式无效")
            if not node["isResolved"]:
                unresolved += 1
        page_info = threads.get("pageInfo")
        if not isinstance(page_info, dict):
            raise GitHubApiError("reviewThreads pageInfo 响应格式无效")
        if not page_info.get("hasNextPage"):
            break
        next_cursor = page_info.get("endCursor")
        if not isinstance(next_cursor, str) or not next_cursor or next_cursor in seen_cursors:
            raise GitHubApiError("reviewThreads 分页游标无效")
        seen_cursors.add(next_cursor)
        cursor = next_cursor
    else:
        raise GitHubApiError("reviewThreads 分页超过上限")
    if unresolved > 0:
        return False, f"存在 {unresolved} 个未解决的 review thread"
    return True, "所有 review thread 已解决"


def close_linked_issues_for_merged_pr(client, repo, pr_number, *, base_branch="main", max_pages=10):
    """兜底关闭已合入目标分支的同仓 PR 关联 Issue（幂等且严格禁止跨仓关闭）。"""
    if not REPO_RE.fullmatch(repo) or not BRANCH_RE.fullmatch(base_branch):
        raise GitHubApiError("仓库或目标分支无效")
    if isinstance(pr_number, bool) or not isinstance(pr_number, int) or pr_number <= 0:
        raise GitHubApiError("PR 编号无效")
    owner, name = repo.split("/", 1)
    cursor = None
    seen_cursors: set[str] = set()
    seen_numbers: set[int] = set()
    to_close: list[int] = []
    already_closed: list[int] = []
    for _ in range(max_pages):
        data = client.graphql(CLOSING_ISSUES_QUERY, {
            "owner": owner, "name": name, "number": pr_number, "cursor": cursor,
        })
        pr_data = (((data or {}).get("data") or {}).get("repository") or {}).get("pullRequest")
        if not isinstance(pr_data, dict):
            return "skipped", "未查询到 PR 信息"
        if pr_data.get("merged") is not True:
            return "skipped", "PR 尚未合并"
        if pr_data.get("baseRefName") != base_branch:
            return "skipped", "目标分支不匹配"
        refs = pr_data.get("closingIssuesReferences") or {}
        for node in refs.get("nodes") or ():
            if not isinstance(node, dict):
                continue
            issue_repo = ((node.get("repository") or {}).get("nameWithOwner") or "").strip()
            if issue_repo.lower() != repo.lower():
                continue
            issue_num = node.get("number")
            if isinstance(issue_num, bool) or not isinstance(issue_num, int) or issue_num <= 0:
                continue
            if issue_num in seen_numbers:
                continue
            seen_numbers.add(issue_num)
            if str(node.get("state") or "").upper() != "OPEN":
                already_closed.append(issue_num)
            else:
                to_close.append(issue_num)
        page_info = refs.get("pageInfo") or {}
        if not page_info.get("hasNextPage"):
            break
        next_cursor = page_info.get("endCursor")
        if not isinstance(next_cursor, str) or not next_cursor or next_cursor in seen_cursors:
            raise GitHubApiError("关联 Issue 分页游标无效")
        seen_cursors.add(next_cursor)
        cursor = next_cursor
    else:
        raise GitHubApiError("关联 Issue 分页超过上限")

    if not to_close:
        if already_closed:
            return "already_closed", f"关联 Issue 已关闭: {already_closed}"
        return "no_linked_issues", "无同仓关联 Issue"

    closed: list[int] = []
    failed: list[tuple[int, int]] = []
    for issue_num in to_close:
        status, _, _ = client.request_json(
            "PATCH", f"/repos/{repo}/issues/{issue_num}",
            {"state": "closed", "state_reason": "completed"},
        )
        if 200 <= status < 300:
            closed.append(issue_num)
        else:
            failed.append((issue_num, status))
    if failed:
        return ("partial_failed" if closed else "failed"), f"已关闭 {closed}，失败 {failed}"
    return "closed", f"已补录关闭关联 Issue: {closed}"


def delete_merged_pr_branch(client, repo, pr_number, *, base_branch="main"):
    """安全幂等清理已合入目标分支的同仓非保护源分支。"""
    if not REPO_RE.fullmatch(repo) or not BRANCH_RE.fullmatch(base_branch):
        raise GitHubApiError("仓库或目标分支无效")
    if isinstance(pr_number, bool) or not isinstance(pr_number, int) or pr_number <= 0:
        raise GitHubApiError("PR 编号无效")
    pr = _get(client, f"/repos/{repo}/pulls/{pr_number}")
    if not isinstance(pr, dict):
        return "skipped", "未查询到 PR 详情"
    if pr.get("merged") is not True:
        return "skipped", "PR 尚未合并"
    base = pr.get("base")
    base_repo = base.get("repo") if isinstance(base, dict) else None
    if (not isinstance(base, dict) or not isinstance(base_repo, dict)
            or base.get("ref") != base_branch
            or str(base_repo.get("full_name") or "").lower() != repo.lower()):
        return "skipped", "目标仓库或分支不匹配"
    head = pr.get("head")
    head_repo = head.get("repo") if isinstance(head, dict) else None
    if (not isinstance(head, dict) or not isinstance(head_repo, dict)
            or str(head_repo.get("full_name") or "").lower() != repo.lower()
            or head_repo.get("fork") is not False):
        return "skipped", "不是同仓非 Fork 分支"
    head_ref = head.get("ref")
    if (not isinstance(head_ref, str) or not head_ref
            or head_ref in PROTECTED_BRANCHES or head_ref == base_branch
            or not BRANCH_RE.fullmatch(head_ref)
            or ".." in head_ref
            or head_ref.startswith("/") or head_ref.endswith("/")
            or "//" in head_ref
            or "." in head_ref.split("/")):
        return "skipped", f"源分支受保护或无效: {head_ref!r}"
    head_sha = head.get("sha")
    if not isinstance(head_sha, str) or not SHA_RE.fullmatch(head_sha):
        return "skipped", f"源分支 head SHA 无效: {head_sha!r}"
    encoded_ref = quote(head_ref, safe="/")
    ref_status, ref_data, _ = client.request_json("GET", f"/repos/{repo}/git/ref/heads/{encoded_ref}")
    if ref_status == 404:
        return "already_deleted", f"源分支已不存在（HTTP 404）: {head_ref}"
    if not 200 <= ref_status < 300:
        raise GitHubApiError(
            f"查询源分支 {head_ref} 当前 SHA 失败 HTTP {ref_status}: {json.dumps(ref_data, ensure_ascii=False)}"
        )
    if not isinstance(ref_data, dict) or ref_data.get("ref") != f"refs/heads/{head_ref}":
        return "already_deleted", f"源分支精确引用已不存在: {head_ref}"
    obj = ref_data.get("object")
    if not isinstance(obj, dict) or obj.get("sha") != head_sha:
        return "skipped", f"源分支 {head_ref} 当前 SHA 已变化，拒绝误删"
    status, data, _ = client.request_json("DELETE", f"/repos/{repo}/git/refs/heads/{encoded_ref}")
    if 200 <= status < 300:
        return "deleted", f"已删除同仓源分支: {head_ref}"
    if status in (404, 422):
        return "already_deleted", f"源分支已不存在（HTTP {status}）: {head_ref}"
    raise GitHubApiError(f"删除源分支 {head_ref} 失败 HTTP {status}: {json.dumps(data, ensure_ascii=False)}")


def _run_post_merge_hooks(client, repo, pr_number, *, base_branch="main"):
    try:
        print(*close_linked_issues_for_merged_pr(client, repo, pr_number, base_branch=base_branch))
    except (GitHubApiError, OSError, http.client.HTTPException, ValueError, KeyError, TypeError) as exc:
        print(f"PR #{pr_number}: 补录关闭关联 Issue 失败（不阻断发布检查）: {exc}")
    try:
        print(*delete_merged_pr_branch(client, repo, pr_number, base_branch=base_branch))
    except (GitHubApiError, OSError, http.client.HTTPException, ValueError, KeyError, TypeError) as exc:
        print(f"PR #{pr_number}: 清理已合并源分支失败（不阻断发布检查）: {exc}")
    print(*maybe_trigger_release_for_main(client, repo, base_branch=base_branch))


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


def _process_single_pr(
    client,
    repo: str,
    pr: dict[str, Any],
    *,
    base: str,
    expected_head_sha: str | None,
    jobs: list[dict[str, Any]] | None,
    require_no_pending: bool,
) -> bool:
    """对单条开放 PR 执行完整资格、必检、文件完整性/高风险、审查会话校验及审批合并。"""
    root = f"/repos/{repo}"
    eligible, reason = evaluate_pr_eligibility(
        pr, repo=repo, target_base_branch=base, expected_head_sha=expected_head_sha
    )
    if not eligible:
        print(f"PR #{pr.get('number')}: 跳过，{reason}")
        return False
    sha = pr["head"]["sha"]
    checks = client.paginate_list(f"{root}/commits/{sha}/check-runs?per_page=100", "check_runs")
    eligible, reason = verify_pr_gate_checks(
        checks, workflow_run_jobs=jobs, require_no_pending=require_no_pending
    )
    if not eligible:
        print(f"PR #{pr.get('number')}: 跳过，{reason}")
        return False
    detailed_pr = ensure_pr_with_changed_files(client, repo, pr, expected_sha=sha)
    if detailed_pr is not pr:
        eligible, reason = evaluate_pr_eligibility(
            detailed_pr, repo=repo, target_base_branch=base, expected_head_sha=sha
        )
        if not eligible:
            print(f"PR #{detailed_pr.get('number')}: 跳过，{reason}")
            return False
    files = client.paginate_list(f"{root}/pulls/{detailed_pr['number']}/files?per_page=100", max_pages=30)
    high_risk = find_high_risk_paths(files, expected_count=detailed_pr.get("changed_files"))
    if high_risk:
        added = ensure_needs_human_label(client, repo, detailed_pr)
        label_note = "已自动添加 needs-human 标签" if added else "已存在 needs-human 标签"
        print(
            f"PR #{detailed_pr['number']}: 阻断自动审批合并，命中高风险路径: "
            f"{', '.join(high_risk)}（{label_note}）"
        )
        return False
    reviews = client.paginate_list(f"{root}/pulls/{detailed_pr['number']}/reviews?per_page=100")
    if has_blocking_changes_requested(reviews):
        print(f"PR #{detailed_pr['number']}: 跳过，存在未解决的 CHANGES_REQUESTED 审查结论")
        return False
    threads_ok, threads_reason = check_review_threads_resolved(client, repo, detailed_pr["number"])
    if not threads_ok:
        print(f"PR #{detailed_pr['number']}: 跳过，{threads_reason}")
        return False
    approve_pr(client, repo, detailed_pr["number"], sha, reviews=reviews)
    outcome = squash_merge_or_arm_auto_merge(client, repo, detailed_pr, sha)
    print(f"PR #{detailed_pr['number']}: {outcome}")
    if outcome in {"merged", "already_merged"}:
        _run_post_merge_hooks(client, repo, detailed_pr["number"], base_branch=base)
    return True


def _sweep_remaining_open_prs(
    client,
    repo: str,
    open_pulls: list[dict[str, Any]],
    *,
    base: str,
    processed_numbers: set[int],
) -> None:
    """兜底扫描本仓其余已就绪开放 PR，防止超过 2 个并发排队事件被 GitHub Actions 取消丢单。"""
    for cand in open_pulls:
        num = cand.get("number")
        if isinstance(num, bool) or not isinstance(num, int) or num <= 0:
            continue
        if num in processed_numbers:
            continue
        processed_numbers.add(num)
        eligible, _ = evaluate_pr_eligibility(cand, repo=repo, target_base_branch=base, expected_head_sha=None)
        if not eligible:
            continue
        try:
            _process_single_pr(
                client,
                repo,
                cand,
                base=base,
                expected_head_sha=None,
                jobs=None,
                require_no_pending=True,
            )
        except (GitHubApiError, OSError, http.client.HTTPException, ValueError, KeyError, TypeError) as exc:
            print(f"PR #{num}: 兜底扫描跳过（{exc}）")


def run_from_env(environ, client=None):
    try:
        repo = environ.get("GITHUB_REPOSITORY", "").strip()
        base = environ.get("TARGET_BASE_BRANCH", "main").strip()
        event = environ.get("GITHUB_EVENT_NAME", "").strip()
        number = environ.get("INPUT_PR_NUMBER", "").strip()
        expected = None
        run_id = ""
        workflow_run_name = ""
        explicit_dispatch_pr = False
        require_no_pending = False
        if not REPO_RE.fullmatch(repo) or not BRANCH_RE.fullmatch(base):
            raise GitHubApiError("仓库或目标分支无效")
        if event == "workflow_run":
            workflow_run_name = environ.get("WORKFLOW_RUN_NAME", "").strip()
            if workflow_run_name not in ALLOWED_WORKFLOW_RUN_NAMES:
                raise GitHubApiError(
                    f"workflow_run 来源工作流不在白名单内: {workflow_run_name or '<empty>'}"
                )
            expected = environ.get("WORKFLOW_RUN_HEAD_SHA", "").strip()
            run_id = environ.get("WORKFLOW_RUN_ID", "").strip()
            if (environ.get("WORKFLOW_RUN_EVENT") != "pull_request"
                    or environ.get("WORKFLOW_RUN_CONCLUSION") != "success"
                    or not PR_NUMBER_RE.fullmatch(run_id) or not SHA_RE.fullmatch(expected)):
                raise GitHubApiError("workflow_run 上下文无效")
            number = ""
            require_no_pending = workflow_run_name != PR_GATE_WORKFLOW_NAME
        elif event == "workflow_dispatch":
            if number and not PR_NUMBER_RE.fullmatch(number):
                raise GitHubApiError("触发事件或 PR 编号无效")
            explicit_dispatch_pr = bool(number)
            require_no_pending = True
        else:
            raise GitHubApiError("触发事件或 PR 编号无效")
        if client is None:
            token = environ.get("GITHUB_TOKEN", "")
            if not token:
                raise GitHubApiError("缺少 GITHUB_TOKEN")
            client = GitHubApiClient(token)
        root = f"/repos/{repo}"
        all_open_pulls: list[dict[str, Any]] | None = None
        if number:
            prs = [_get(client, f"{root}/pulls/{number}")]
        else:
            all_open_pulls = client.paginate_list(
                f"{root}/pulls?state=open&base={quote(base, safe='')}&per_page=100"
            )
            prs = list(all_open_pulls)
        if expected:
            prs = [p for p in prs if (p.get("head") or {}).get("sha") == expected]
        merged_prs = []
        if not prs and event == "workflow_run" and expected:
            candidates = client.paginate_list(f"{root}/commits/{expected}/pulls?per_page=100")
            merged_prs = [
                p for p in candidates
                if evaluate_merged_pr_for_post_merge(
                    p, repo=repo, target_base_branch=base, expected_head_sha=expected
                )[0]
            ]
        jobs = (
            client.paginate_list(f"{root}/actions/runs/{run_id}/jobs?per_page=100", "jobs")
            if event == "workflow_run"
            and workflow_run_name == PR_GATE_WORKFLOW_NAME
            and (prs or merged_prs)
            else None
        )
        if not prs and not merged_prs:
            print("没有匹配的开放 PR")
        processed_numbers: set[int] = set()
        if number and PR_NUMBER_RE.fullmatch(number):
            processed_numbers.add(int(number))
        for pr in prs:
            pr_num = pr.get("number")
            if isinstance(pr_num, int) and not isinstance(pr_num, bool):
                processed_numbers.add(pr_num)
            ok = _process_single_pr(
                client,
                repo,
                pr,
                base=base,
                expected_head_sha=expected,
                jobs=jobs,
                require_no_pending=require_no_pending,
            )
            if not ok and explicit_dispatch_pr:
                return 1
        for pr in merged_prs:
            pr_num = pr.get("number")
            if isinstance(pr_num, int) and not isinstance(pr_num, bool):
                processed_numbers.add(pr_num)
            sha = pr["head"]["sha"]
            checks = client.paginate_list(f"{root}/commits/{sha}/check-runs?per_page=100", "check_runs")
            eligible, reason = verify_pr_gate_checks(
                checks, workflow_run_jobs=jobs, require_no_pending=require_no_pending
            )
            if not eligible:
                print(f"PR #{pr.get('number')}: 已合并但跳过后置处理，{reason}")
                continue
            print(f"PR #{pr['number']}: already_merged")
            _run_post_merge_hooks(client, repo, pr["number"], base_branch=base)
        if not explicit_dispatch_pr:
            if all_open_pulls is None:
                all_open_pulls = client.paginate_list(
                    f"{root}/pulls?state=open&base={quote(base, safe='')}&per_page=100"
                )
            _sweep_remaining_open_prs(
                client,
                repo,
                all_open_pulls,
                base=base,
                processed_numbers=processed_numbers,
            )
        return 0
    except (GitHubApiError, OSError, http.client.HTTPException, ValueError, KeyError, TypeError) as exc:
        print(f"自动审批合并失败: {exc}")
        return 1


def main():
    return run_from_env(os.environ)


if __name__ == "__main__":
    raise SystemExit(main())
