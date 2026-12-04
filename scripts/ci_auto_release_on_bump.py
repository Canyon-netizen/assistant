"""检查 main 版本递增，创建 tag 并显式触发 Release。"""
from __future__ import annotations

import base64
import http.client
import os
import plistlib
import re
from urllib.parse import quote

SEMVER_RE = re.compile(r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")
TAG_SEMVER_RE = re.compile(r"^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")
SHA_RE = re.compile(r"^[0-9a-f]{40}(?:[0-9a-f]{24})?$")


def _api_types():
    # 延迟导入，避免与 PR 合并入口互相导入时形成循环。
    try:
        from scripts.ci_pr_auto_approve_merge import GitHubApiClient, GitHubApiError
    except ImportError:
        from ci_pr_auto_approve_merge import GitHubApiClient, GitHubApiError
    return GitHubApiClient, GitHubApiError


def maybe_trigger_release_for_main(client, repo: str, *, base_branch: str = 'main', release_workflow: str = 'release.yml') -> tuple[str, str]:
    _, error = _api_types()

    def request(method, path, payload=None):
        status, data, _ = client.request_json(method, f'/repos/{repo}' + path, payload)
        if not 200 <= status < 300:
            raise error(f'HTTP {status}: {data}')
        return data

    sha = request('GET', '/git/ref/heads/' + quote(base_branch, safe=''))['object']['sha']
    if not isinstance(sha, str) or not SHA_RE.fullmatch(sha):
        raise error('main SHA 无效')
    content = request('GET', '/contents/packaging/macos/Info.plist?ref=' + sha)
    try:
        version = plistlib.loads(base64.b64decode(content['content']))['CFBundleShortVersionString']
    except (ValueError, KeyError, TypeError, plistlib.InvalidFileException) as exc:
        raise error('Info.plist 无效') from exc
    if not isinstance(version, str) or not SEMVER_RE.fullmatch(version):
        raise error('版本号无效')
    target = tuple(map(int, version.split('.')))
    tags = client.paginate_list(f'/repos/{repo}/tags?per_page=100')
    existing = [tuple(map(int, match.groups())) for tag in tags
                if (match := TAG_SEMVER_RE.fullmatch(tag.get('name', '')))]
    highest = max(existing, default=None)
    if highest is not None and target <= highest:
        latest = '.'.join(map(str, highest))
        return 'skipped', f'版本未递增（main={version} <= 最新 tag v{latest}）'
    status, data, _ = client.request_json('POST', f'/repos/{repo}/git/refs',
                                         {'ref': f'refs/tags/v{version}', 'sha': sha})
    if status == 422:
        return 'already_tagged', f'tag v{version} 已存在，跳过重复触发'
    if not 200 <= status < 300:
        raise error(f'HTTP {status}: {data}')
    request('POST', '/actions/workflows/' + quote(release_workflow, safe='') + '/dispatches',
            {'ref': base_branch, 'inputs': {'tag': f'v{version}'}})
    return 'triggered', f'已创建 tag v{version} ({sha[:12]}) 并触发 {release_workflow}'


def run_from_env(environ, client=None) -> int:
    factory, error = _api_types()
    try:
        repo = environ.get('GITHUB_REPOSITORY', '').strip()
        base = environ.get('TARGET_BASE_BRANCH', 'main').strip()
        token = environ.get('GITHUB_TOKEN', '').strip()
        if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repo):
            raise error('仓库无效')
        if not re.fullmatch(r'[A-Za-z0-9._/-]+', base) or not token:
            raise error('目标分支无效或缺少 GITHUB_TOKEN')
        print(*maybe_trigger_release_for_main(client or factory(token), repo, base_branch=base))
        return 0
    except (error, OSError, http.client.HTTPException, ValueError, KeyError, TypeError) as exc:
        print(f'自动发布失败: {exc}')
        return 1


def main() -> int:
    return run_from_env(os.environ)


if __name__ == '__main__':
    raise SystemExit(main())
