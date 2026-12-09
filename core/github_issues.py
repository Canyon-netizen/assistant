"""共用于桌面与 IM 的脱敏 Issue 提交、浏览器降级和本机草稿。"""
from __future__ import annotations

import configparser
import json
import os
import platform
import re
import shutil
import subprocess
import threading
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from core.file_io import atomic_json_write
from core.paths import data_root

DEFAULT_GITHUB_REPO = "Canyon-netizen/assistant"
ISSUE_CATEGORIES = ("bug", "feature", "ux", "question")
_CATEGORY_META = {
    "bug": {"label": "bug", "prefix": "[Bug]", "zh": "缺陷报告"},
    "feature": {"label": "enhancement", "prefix": "[Feature]", "zh": "功能建议"},
    "ux": {"label": "enhancement", "prefix": "[UX]", "zh": "体验改进"},
    "question": {"label": "question", "prefix": "[Question]", "zh": "使用咨询"},
}
_REPO = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_LOCK = threading.RLock()
_ROOT = Path(__file__).resolve().parents[1]


def _data_dir(data_dir=None):
    return Path(data_dir) if data_dir is not None else data_root()


def _config(data_dir=None):
    try:
        value = json.loads((_data_dir(data_dir) / "github_issues_config.json").read_text())
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def resolve_target_repo(data_dir=None, *, repo_root=None) -> str:
    for value in (os.environ.get("RA_GITHUB_ISSUE_REPO"), _config(data_dir).get("repo")):
        if isinstance(value, str) and _REPO.fullmatch(value):
            return value
    try:
        parser = configparser.ConfigParser(interpolation=None)
        parser.read(Path(repo_root or _ROOT) / ".git" / "config")
        url = parser.get('remote "origin"', 'url').strip()
        match = re.fullmatch(r"(?:https://github\.com/|git@github\.com:)([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?", url)
        if match and _REPO.fullmatch(match[1]):
            return match[1]
    except (OSError, ValueError, configparser.Error):
        pass
    return DEFAULT_GITHUB_REPO


def redact_sensitive_text(text: str) -> str:
    text = str(text)
    header = re.compile(r"-----BEGIN (?:[^-]* )?PRIVATE KEY-----")
    footer = re.compile(r"-----END (?:[^-]* )?PRIVATE KEY-----")
    parts, offset = [], 0
    end_markers = iter(footer.finditer(text))
    end = next(end_markers, None)
    for begin in header.finditer(text):
        if begin.start() < offset:
            continue
        while end is not None and end.start() < begin.end():
            end = next(end_markers, None)
        if end is None:
            parts.extend((text[offset:begin.start()], "[REDACTED]"))
            offset = len(text)
            break
        parts.extend((text[offset:begin.start()], "[REDACTED]"))
        offset = end.end()
    parts.append(text[offset:])
    text = "".join(parts)
    text = re.sub(r"(?:gh[ophus]_|github_pat_)[A-Za-z0-9_]+|sk-[A-Za-z0-9_-]{8,}", "[REDACTED]", text)
    text = re.sub(r"Bearer\s+[A-Za-z0-9._\-]+", "[REDACTED]", text, flags=re.I)
    text = re.sub(
        r"\b(api[_-]?key|access[_-]?token|app[_-]?secret|bot[_-]?token|secret|password|passwd|token)(['\"]?\s*[:=]\s*['\"]?)([^\s'\",;}]+)",
        r"\1\2[REDACTED]",
        text,
        flags=re.I,
    )
    text = re.sub(r"/(?:Users|home)/[^/\s]+/", "~/", text)
    return re.sub(r"C:\\Users\\[^\\\s]+\\", lambda _: "~\\", text, flags=re.I)


def collect_diagnostics(source: str = "desktop", *, extra_context: str = "") -> dict:
    result = {"source": source if re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", source) else "unknown"}
    readers = {
        "timestamp": lambda: datetime.now().astimezone().isoformat(),
        "platform": lambda: f"{platform.system()} {platform.release()} ({platform.machine()})",
        "python_version": platform.python_version,
        "extra_context": lambda: redact_sensitive_text(extra_context)[:1200],
    }
    for key, reader in readers.items():
        try:
            result[key] = reader()
        except Exception:
            result[key] = "unknown"
    try:
        from app.backend.config import config
        provider = str(getattr(config.llm, "provider", "") or "").strip()
        model_val = (getattr(config.llm, "ollama_model", "") if provider.lower() == "ollama"
                     else getattr(config.llm, "llm_model", "") or getattr(config.llm, "model", ""))
        result['llm_provider'] = redact_sensitive_text(provider or "unknown")
        result['llm_model'] = redact_sensitive_text(str(model_val or "unknown"))
    except Exception:
        result['llm_provider'] = "unknown"
        result['llm_model'] = "unknown"
    result['app_version'] = "local"
    try:
        version = os.environ.get("RA_APP_VERSION")
        if not version:
            match = re.search(r"^##\s+\[?(\d+\.\d+[^\]\s]*)", (_ROOT / "CHANGELOG.md").read_text(), re.M)
            version = match[1] if match else "local"
        result['app_version'] = redact_sensitive_text(version)[:100]
    except Exception:
        pass
    return result


def format_issue_body(description: str, *, steps_to_reproduce: str = "", expected_behavior: str = "", source: str = "desktop", extra_context: str = "", include_diagnostics: bool = True, data_dir=None, template=None) -> str:
    from core.format_templates import get_template, render_sections
    tpl = template or get_template('github_issue', data_dir)
    if template is not None or tpl.get('customized') or tpl.get('preset_id') != 'standard':
        diagnostics = json.dumps(collect_diagnostics(source, extra_context=extra_context),ensure_ascii=False,indent=2) if include_diagnostics else ''
        contents = dict(description=description,steps_to_reproduce=steps_to_reproduce,expected_behavior=expected_behavior,diagnostics=('```json\n' + diagnostics + '\n```') if diagnostics else '')
        active = dict(tpl, sections=[s for s in tpl['sections'] if s['key'] != 'diagnostics' or include_diagnostics])
        body = render_sections(active,contents,{'title':''}).lstrip('\n')
        return redact_sensitive_text(body)
    body = "## 问题描述\n\n" + description
    for heading, value in (("复现步骤", steps_to_reproduce), ("期望行为", expected_behavior)):
        if value.strip():
            body += f"\n\n## {heading}\n\n{value}"
    if include_diagnostics:
        diagnostics = json.dumps(collect_diagnostics(source, extra_context=extra_context), ensure_ascii=False, indent=2)
        body += '\n\n<details><summary>环境诊断信息（已脱敏）</summary>\n\n```json\n' + diagnostics + '\n```\n</details>'
    return redact_sensitive_text(body)


def build_web_issue_url(repo: str, title: str, body: str, *, labels: list[str] | None = None) -> str:
    if not _REPO.fullmatch(repo):
        raise ValueError("仓库名格式无效")
    body = redact_sensitive_text(body)
    if len(body) > 1800:
        body = body[:1760] + "\n\n完整内容见本机 Issue 草稿记录"
    params = {"title": redact_sensitive_text(title), "body": body}
    if labels:
        params['labels'] = ','.join(labels)
    return f"https://github.com/{repo}/issues/new?" + urllib.parse.urlencode(params)


def _token(data_dir=None):
    for value in [os.environ.get(k) for k in ("RA_GITHUB_ISSUE_TOKEN", "GITHUB_TOKEN", "GH_TOKEN")] + [_config(data_dir).get('token')]:
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _gh_authenticated():
    try:
        return subprocess.run(['gh', 'auth', 'status'], capture_output=True, timeout=5).returncode == 0
    except Exception:
        return False


def detect_submission_mode(data_dir=None) -> dict:
    token = bool(_token(data_dir))
    installed = bool(shutil.which('gh'))
    authenticated = installed and not token and _gh_authenticated()
    mode = 'token' if token else 'gh_cli' if authenticated else 'web_fallback'
    return dict(repo=resolve_target_repo(data_dir), mode=mode, direct_submit_available=mode != 'web_fallback', gh_installed=installed, gh_authenticated=authenticated, token_configured=token)


def list_issue_history(data_dir=None, *, limit: int = 20) -> list[dict]:
    with _LOCK:
        try:
            records = json.loads((_data_dir(data_dir) / 'github_issues_history.json').read_text())
            return [r for r in records if isinstance(r, dict)][:max(0, min(limit, 50))] if isinstance(records, list) else []
        except (OSError, ValueError):
            return []


def get_issue_reporter_status(data_dir=None, *, source: str = 'desktop') -> dict:
    return {**detect_submission_mode(data_dir), 'diagnostics_preview': redact_sensitive_text(json.dumps(collect_diagnostics(source), ensure_ascii=False, indent=2)), 'recent_issues': list_issue_history(data_dir)}


def _submit_via_api(repo, title, body, labels, token):
    for attempt in range(2):
        payload = dict(title=title, body=body)
        if labels and attempt == 0:
            payload['labels'] = labels
        request = urllib.request.Request(f'https://api.github.com/repos/{repo}/issues', data=json.dumps(payload).encode(), headers={'Authorization': f'Bearer {token}', 'Accept': 'application/vnd.github+json', 'User-Agent': 'ResearchAssistant', 'Content-Type': 'application/json'}, method='POST')
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                data = json.load(response)
            return data['html_url'], int(data['number'])
        except urllib.error.HTTPError as exc:
            if exc.code not in (403, 422) or not labels or attempt:
                raise


def _submit_via_gh_cli(repo, title, body, labels):
    for attempt in range(2):
        args = ['gh', 'issue', 'create', '--repo', repo, '--title', title, '--body-file', '-']
        if labels and attempt == 0:
            for label in labels:
                args += ['--label', label]
        result = subprocess.run(args, input=body, text=True, capture_output=True, timeout=20)
        if result.returncode == 0:
            match = re.search(r'https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/issues/(\d+)\b', result.stdout)
            if match:
                return match[0], int(match[1])
            raise ValueError('GitHub 未返回 Issue 链接')
        failure = result.stderr or ''
        if not labels or attempt or re.search(r'\b502\b|connection closed', failure, flags=re.I):
            raise ValueError('gh 提交失败')


@dataclass(frozen=True)
class PreparedIssue:
    repo: str
    title: str
    body: str
    labels: tuple[str, ...]
    category: str
    source: str


def prepare_github_issue(title: str, description: str, category: str = 'bug', source: str = 'desktop', steps_to_reproduce: str = '', expected_behavior: str = '', extra_context: str = '', include_diagnostics: bool = True, labels: list[str] | None = None, data_dir=None) -> PreparedIssue:
    """Build the redacted draft and fix its destination without network or writes."""
    if not isinstance(title, str) or not 2 <= len(title.strip()) <= 160:
        raise ValueError('标题须为 2..160 字')
    if not isinstance(description, str) or not 4 <= len(description.strip()) <= 8000:
        raise ValueError('问题描述须为 4..8000 字')
    if category not in ISSUE_CATEGORIES:
        raise ValueError('问题类型无效')
    title = title.strip()
    title = redact_sensitive_text(title if title.startswith('[') else _CATEGORY_META[category]['prefix'] + ' ' + title)
    labels = tuple(redact_sensitive_text(str(value)) for value in labels) if labels is not None else (_CATEGORY_META[category]['label'],)
    repo = resolve_target_repo(data_dir)
    body = format_issue_body(description.strip(), steps_to_reproduce=steps_to_reproduce, expected_behavior=expected_behavior, source=source, extra_context=extra_context, include_diagnostics=include_diagnostics, data_dir=data_dir)
    return PreparedIssue(repo, title, body, labels, category, redact_sensitive_text(source))


def submit_prepared_issue(issue: PreparedIssue, *, data_dir=None) -> dict:
    """Deliver the reviewed content and save the result without switching transports on failure."""
    repo, title, body, labels = issue.repo, issue.title, issue.body, list(issue.labels)
    fallback_url = build_web_issue_url(repo, title, body, labels=labels)
    url, number, mode = None, None, 'web_fallback'
    token = _token(data_dir)
    attempted_direct = bool(token)
    if token:
        try:
            url, number = _submit_via_api(repo, title, body, labels, token)
            mode = 'token'
        except Exception:
            pass  # 不回显可能含凭证的异常或服务响应。
    elif shutil.which('gh') and _gh_authenticated():
        attempted_direct = True
        try:
            url, number = _submit_via_gh_cli(repo, title, body, labels)
            mode = 'gh_cli'
        except Exception:
            pass
    status = 'created' if url else 'fallback'
    detail = 'Issue 已创建。' if url else '直连认证不可用或提交失败，请在浏览器确认并提交；草稿已保存在本机。'
    record = dict(id=uuid.uuid4().hex, created_at=datetime.now().astimezone().isoformat(), repo=repo, category=issue.category, source=issue.source, title=title, status=status, mode=mode, issue_url=url, issue_number=number, fallback_url=fallback_url, detail=detail, body=body)
    with _LOCK:
        atomic_json_write(_data_dir(data_dir) / 'github_issues_history.json', [record, *list_issue_history(data_dir, limit=50)][:50])
    return dict(status=status, mode=mode, repo=repo, title=title, issue_url=url, issue_number=number,
                fallback_url=fallback_url, submission_uncertain=attempted_direct and not url, detail=detail, record=record)


def submit_github_issue(title: str, description: str, category: str = 'bug', source: str = 'desktop', steps_to_reproduce: str = '', expected_behavior: str = '', extra_context: str = '', include_diagnostics: bool = True, labels: list[str] | None = None, data_dir=None, dry_run: bool = False) -> dict:
    issue = prepare_github_issue(title, description, category, source, steps_to_reproduce, expected_behavior,
                                 extra_context, include_diagnostics, labels, data_dir)
    if dry_run:
        return dict(status='dry_run', repo=issue.repo, title=issue.title, body=issue.body, labels=list(issue.labels),
                    fallback_url=build_web_issue_url(issue.repo, issue.title, issue.body, labels=list(issue.labels)))
    return submit_prepared_issue(issue, data_dir=data_dir)
