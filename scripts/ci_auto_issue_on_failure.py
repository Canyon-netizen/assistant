#!/usr/bin/env python3
"""主干 CI/安全检查失败时按稳定指纹去重自动创建或追加 Issue 评论。"""
from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
from typing import Any
from urllib.parse import quote, urlsplit

try:
    from scripts.ci_pr_auto_approve_merge import (
        BRANCH_RE,
        PR_NUMBER_RE,
        REPO_RE,
        SHA_RE,
        GitHubApiClient,
        GitHubApiError,
        _require_success,
    )
except ImportError:
    from ci_pr_auto_approve_merge import (
        BRANCH_RE,
        PR_NUMBER_RE,
        REPO_RE,
        SHA_RE,
        GitHubApiClient,
        GitHubApiError,
        _require_success,
    )

ISSUE_LABELS = ("bug", "ci-failure", "source:auto")
IGNORED_EVENTS = frozenset({"pull_request", "pull_request_target"})
SLUG_RE = re.compile(r"[^a-z0-9]+")
MATRIX_SUFFIX_RE = re.compile(r"\s*\([^()]*\)\s*$")
CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
WHITESPACE_RE = re.compile(r"\s+")
MAX_JOBS_IN_SUMMARY = 10
MAX_STEPS_PER_JOB = 10


def _sanitize_text(text: str, *, max_len: int = 160) -> str:
    cleaned = CONTROL_CHAR_RE.sub("", str(text or ""))
    cleaned = cleaned.replace("-->", "- ->").replace("<!--", "<! - -")
    cleaned = WHITESPACE_RE.sub(" ", cleaned).strip()
    if len(cleaned) > max_len:
        cleaned = cleaned[: max_len - 3].rstrip() + "..."
    return cleaned


def _slugify(text: str, *, default: str = "unknown", max_len: int = 40) -> str:
    slug = SLUG_RE.sub("-", str(text or "").strip().lower()).strip("-")
    if not slug:
        return default
    return slug[:max_len].strip("-") or default


def _normalize_job_name_for_fingerprint(job_name: str) -> str:
    """剥离 job 名尾部的矩阵括号后缀（如 `test (3.11)` -> `test`），若剥离后为空则回退原始值。"""
    cleaned = _sanitize_text(job_name, max_len=120)
    stripped = MATRIX_SUFFIX_RE.sub("", cleaned).strip()
    return stripped or cleaned


def _normalize_attempt(run_attempt: str | int | None) -> str:
    raw = str(run_attempt or "").strip()
    if raw and PR_NUMBER_RE.fullmatch(raw):
        return raw
    return "1"


def _safe_run_url(repo: str, run_id: str, raw_url: str) -> str:
    fallback = f"https://github.com/{repo}/actions/runs/{run_id}"
    candidate = str(raw_url or "").strip()
    if not candidate:
        return fallback
    parsed = urlsplit(candidate)
    expected_prefix = f"/{repo}/actions/runs/{run_id}"
    if (parsed.scheme == "https"
            and parsed.netloc.lower() == "github.com"
            and parsed.path.lower().startswith(expected_prefix.lower())
            and not parsed.fragment):
        return candidate
    return fallback


def extract_failed_jobs(jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """提取失败的 job 与 step 摘要，并按确定性顺序排序。"""
    if not isinstance(jobs, list):
        raise GitHubApiError("workflow jobs 响应无效")
    failed = [
        job for job in jobs
        if isinstance(job, dict) and str(job.get("conclusion") or "").lower() == "failure"
    ]
    if not failed:
        failed = [
            job for job in jobs
            if isinstance(job, dict)
            and str(job.get("conclusion") or "").lower() in {"timed_out", "startup_failure", "action_required"}
        ]
    normalized: list[dict[str, Any]] = []
    for job in failed:
        name = _sanitize_text(job.get("name") or "unknown-job", max_len=120) or "unknown-job"
        steps_raw = job.get("steps") or []
        failed_steps: list[str] = []
        if isinstance(steps_raw, list):
            for step in steps_raw:
                if isinstance(step, dict) and str(step.get("conclusion") or "").lower() == "failure":
                    step_name = _sanitize_text(step.get("name") or "unknown-step", max_len=120)
                    if step_name and step_name not in failed_steps:
                        failed_steps.append(step_name)
        normalized.append({
            "name": name,
            "conclusion": _sanitize_text(job.get("conclusion") or "failure", max_len=32),
            "failed_steps": sorted(failed_steps),
        })
    normalized.sort(key=lambda item: (item["name"].lower(), tuple(s.lower() for s in item["failed_steps"])))
    return normalized


def build_fingerprint(workflow_name: str, failed_jobs: list[dict[str, Any]]) -> str:
    """构造稳定去重指纹：<!-- auto-issue-fingerprint:<workflow>:<job>:<sig> -->。"""
    wf_slug = _slugify(workflow_name, default="workflow")
    normalized_entries: list[tuple[str, tuple[str, ...]]] = []
    seen_entries: set[tuple[str, tuple[str, ...]]] = set()
    for job in failed_jobs:
        norm_name = _normalize_job_name_for_fingerprint(job.get("name") or "").lower()
        steps = tuple(sorted(
            _sanitize_text(step, max_len=120).lower()
            for step in (job.get("failed_steps") or [])
        ))
        key = (norm_name, steps)
        if key not in seen_entries:
            seen_entries.add(key)
            normalized_entries.append(key)
    normalized_entries.sort()
    primary_job = normalized_entries[0][0] if normalized_entries else "workflow"
    job_slug = _slugify(primary_job, default="job")
    canonical = {
        "workflow": _sanitize_text(workflow_name, max_len=120).lower(),
        "jobs": [
            {"name": name, "steps": list(steps)}
            for name, steps in normalized_entries
        ],
    }
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    sig = hashlib.sha256(encoded).hexdigest()[:12]
    return f"<!-- auto-issue-fingerprint:{wf_slug}:{job_slug}:{sig} -->"


def build_run_marker(run_id: str, run_attempt: str | int | None = "1") -> str:
    attempt = _normalize_attempt(run_attempt)
    return f"<!-- auto-issue-run:{run_id}:{attempt} -->"


def build_legacy_run_marker(run_id: str) -> str:
    return f"<!-- auto-issue-run:{run_id} -->"


def format_failure_summary(failed_jobs: list[dict[str, Any]]) -> str:
    if not failed_jobs:
        return "- 无法定位具体失败 Job（工作流以 `failure` 结束，请查看运行日志）。"
    lines: list[str] = []
    for job in failed_jobs[:MAX_JOBS_IN_SUMMARY]:
        steps = job.get("failed_steps") or []
        if steps:
            step_text = ", ".join(f"`{step}`" for step in steps[:MAX_STEPS_PER_JOB])
            if len(steps) > MAX_STEPS_PER_JOB:
                step_text += f" 等共 {len(steps)} 个步骤"
            lines.append(f"- Job `{job['name']}`: 失败步骤 {step_text}")
        else:
            lines.append(f"- Job `{job['name']}`: 结论 `{job.get('conclusion') or 'failure'}`")
    if len(failed_jobs) > MAX_JOBS_IN_SUMMARY:
        lines.append(f"- 其余 {len(failed_jobs) - MAX_JOBS_IN_SUMMARY} 个失败 Job 已省略，请查看运行日志。")
    return "\n".join(lines)


def find_open_issue_by_fingerprint(client, repo: str, fingerprint: str, *, max_pages: int = 10) -> dict[str, Any] | None:
    label_q = quote("ci-failure", safe="")
    issues = client.paginate_list(
        f"/repos/{repo}/issues?state=open&labels={label_q}&per_page=100",
        max_pages=max_pages,
    )
    for issue in issues:
        if "pull_request" in issue:
            continue
        body = issue.get("body") or ""
        if isinstance(body, str) and fingerprint in body:
            return issue
    return None


def is_run_already_recorded(
    client,
    repo: str,
    issue: dict[str, Any],
    run_markers: str | tuple[str, ...] | list[str],
    *,
    max_pages: int = 10,
) -> bool:
    markers = (run_markers,) if isinstance(run_markers, str) else tuple(run_markers)
    body = issue.get("body") or ""
    if isinstance(body, str) and any(marker in body for marker in markers):
        return True
    issue_num = issue.get("number")
    if isinstance(issue_num, bool) or not isinstance(issue_num, int) or issue_num <= 0:
        raise GitHubApiError("已有 Issue 编号无效")
    comments = client.paginate_list(
        f"/repos/{repo}/issues/{issue_num}/comments?per_page=100",
        max_pages=max_pages,
    )
    return any(
        isinstance(comment.get("body"), str) and any(marker in comment["body"] for marker in markers)
        for comment in comments
    )


def report_main_failure(
    client,
    *,
    repo: str,
    workflow_name: str,
    run_id: str,
    head_sha: str,
    run_url: str,
    run_event: str,
    target_branch: str = "main",
    run_attempt: str = "",
) -> tuple[str, str]:
    jobs = client.paginate_list(f"/repos/{repo}/actions/runs/{run_id}/jobs?per_page=100", "jobs", max_pages=10)
    failed_jobs = extract_failed_jobs(jobs)
    fingerprint = build_fingerprint(workflow_name, failed_jobs)
    attempt = _normalize_attempt(run_attempt)
    run_marker = build_run_marker(run_id, attempt)
    dedup_markers = (run_marker, build_legacy_run_marker(run_id)) if attempt == "1" else (run_marker,)
    safe_wf = _sanitize_text(workflow_name, max_len=80) or "Workflow"
    safe_event = _sanitize_text(run_event, max_len=40) or "unknown"
    safe_url = _safe_run_url(repo, run_id, run_url)
    summary_md = format_failure_summary(failed_jobs)
    attempt_suffix = f" (attempt {attempt})"

    existing = find_open_issue_by_fingerprint(client, repo, fingerprint)
    if existing is not None:
        issue_num = existing["number"]
        if is_run_already_recorded(client, repo, existing, dedup_markers):
            return "dedup_skipped", f"Issue #{issue_num} 已记录运行 {run_id} (attempt {attempt})，跳过重复评论"
        comment_body = "\n".join([
            run_marker,
            f"### 主干 `{target_branch}` 再次检测到相同 CI 失败",
            "",
            f"- **Workflow**: `{safe_wf}`",
            f"- **Run**: {safe_url}{attempt_suffix}",
            f"- **Commit**: `{head_sha}`",
            f"- **Trigger**: `{safe_event}`",
            "",
            "#### 失败摘要",
            summary_md,
        ])
        status, data, _ = client.request_json(
            "POST", f"/repos/{repo}/issues/{issue_num}/comments",
            {"body": comment_body},
        )
        _require_success(status, data)
        return "commented", f"已向已有 Issue #{issue_num} 追加失败记录 ({run_id} attempt {attempt})"

    primary_job = failed_jobs[0]["name"] if failed_jobs else "workflow"
    title = _sanitize_text(f"ci({target_branch}): {safe_wf} failed ({primary_job})", max_len=120)
    issue_body = "\n".join([
        fingerprint,
        run_marker,
        f"## 主干 `{target_branch}` 自动化失败告警",
        "",
        f"- **Workflow**: `{safe_wf}`",
        f"- **Branch**: `{target_branch}`",
        f"- **Commit**: `{head_sha}`",
        f"- **Trigger**: `{safe_event}`",
        f"- **Run**: {safe_url}{attempt_suffix}",
        "",
        "### 失败摘要",
        summary_md,
        "",
        "---",
        "_由 `.github/workflows/auto-issue-on-failure.yml` 自动创建；相同指纹的后续失败将自动追加评论。_",
    ])
    status, data, _ = client.request_json(
        "POST", f"/repos/{repo}/issues",
        {"title": title, "body": issue_body, "labels": list(ISSUE_LABELS)},
    )
    _require_success(status, data)
    created_num = data.get("number") if isinstance(data, dict) else "?"
    return "created", f"已自动创建 Issue #{created_num} ({fingerprint})"


def run_from_env(environ, client=None) -> int:
    try:
        repo = environ.get("GITHUB_REPOSITORY", "").strip()
        target_branch = environ.get("TARGET_BRANCH", "main").strip() or "main"
        head_branch = environ.get("WORKFLOW_RUN_HEAD_BRANCH", "").strip()
        conclusion = environ.get("WORKFLOW_RUN_CONCLUSION", "").strip().lower()
        run_event = environ.get("WORKFLOW_RUN_EVENT", "").strip().lower()
        head_repo = environ.get("WORKFLOW_RUN_HEAD_REPO", "").strip()
        workflow_name = environ.get("WORKFLOW_NAME", "").strip()
        run_id = environ.get("WORKFLOW_RUN_ID", "").strip()
        run_attempt = environ.get("WORKFLOW_RUN_ATTEMPT", "").strip()
        head_sha = environ.get("WORKFLOW_RUN_HEAD_SHA", "").strip()
        run_url = environ.get("WORKFLOW_RUN_HTML_URL", "").strip()

        if not REPO_RE.fullmatch(repo) or not BRANCH_RE.fullmatch(target_branch):
            raise GitHubApiError("仓库或目标分支无效")
        if run_event in IGNORED_EVENTS:
            print(f"跳过：PR 事件 ({run_event}) 失败不自动建单")
            return 0
        if head_branch != target_branch:
            print(f"跳过：非目标分支 {target_branch}（当前 {head_branch or '<empty>'}）")
            return 0
        if conclusion != "failure":
            print(f"跳过：运行结论为 {conclusion or '<empty>'}，非 failure")
            return 0
        if not head_repo or head_repo.lower() != repo.lower():
            print(f"跳过：缺少或非同仓运行（{head_repo or '<empty>'} != {repo}）")
            return 0
        if not workflow_name or not PR_NUMBER_RE.fullmatch(run_id) or not SHA_RE.fullmatch(head_sha):
            raise GitHubApiError("workflow_run 元数据无效")

        if client is None:
            token = environ.get("GITHUB_TOKEN", "").strip()
            if not token:
                raise GitHubApiError("缺少 GITHUB_TOKEN")
            client = GitHubApiClient(token)

        action, detail = report_main_failure(
            client,
            repo=repo,
            workflow_name=workflow_name,
            run_id=run_id,
            head_sha=head_sha,
            run_url=run_url,
            run_event=run_event,
            target_branch=target_branch,
            run_attempt=run_attempt,
        )
        print(action, detail)
        return 0
    except (GitHubApiError, OSError, http.client.HTTPException, ValueError, KeyError, TypeError) as exc:
        print(f"主干失败自动建单异常: {exc}")
        return 1


def main() -> int:
    return run_from_env(os.environ)


if __name__ == "__main__":
    raise SystemExit(main())
