"""实机测试后，将三端齐全的 Draft 发布为 Latest。"""

import os
import re

try:
    from scripts.ci_pr_auto_approve_merge import GitHubApiClient, GitHubApiError
    from scripts.ci_release_gate import DRAFT_CANDIDATE_NOTE, SHA256SUMS_NAME, native_artifact_names
except ImportError:
    from ci_pr_auto_approve_merge import GitHubApiClient, GitHubApiError
    from ci_release_gate import DRAFT_CANDIDATE_NOTE, SHA256SUMS_NAME, native_artifact_names

TAG_RE = re.compile(r"^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


def classify_release_assets(assets: list[dict], *, tag: str = '') -> dict:
    """只将非空安装包计入三端完整性。"""
    platforms = {p: [] for p in ("macos", "windows", "linux")}
    required_names = native_artifact_names(tag)
    checksum_present = False
    for asset in assets:
        if not isinstance(asset, dict) or not isinstance(asset.get("name"), str):
            continue
        name = asset["name"]
        try:
            size = int(asset.get("size") or 0)
        except (TypeError, ValueError, OverflowError):
            continue
        if not name or size <= 0:
            continue
        if required_names:
            if name == SHA256SUMS_NAME:
                checksum_present = True
            for platform, names in required_names.items():
                if name in names:
                    platforms[platform].append(name)
            continue
        lower = name.lower()
        if lower.endswith(".dmg") or ("macos" in lower and lower.endswith(".tar.gz")):
            platforms["macos"].append(name)
        elif lower.endswith((".msi", ".exe")):
            platforms["windows"].append(name)
        elif lower.endswith(".appimage") or (lower.endswith(".tar.gz") and "macos" not in lower):
            platforms["linux"].append(name)
    result = {"platforms": platforms, "missing_platforms": [p for p in platforms if not platforms[p]]}
    if required_names:
        result['checksum_present'] = checksum_present
    return result


def strip_draft_candidate_banner(body: str) -> str:
    """移除开头候选提示，保留变更记录及产物表。"""
    if body.startswith(DRAFT_CANDIDATE_NOTE):
        return body[len(DRAFT_CANDIDATE_NOTE):].lstrip("\r\n")
    lines = body.splitlines(keepends=True)
    if lines and lines[0].strip() == "> [!NOTE]":
        end = 1
        while end < len(lines) and lines[end].startswith(">"):
            end += 1
        if "Draft 待实机测试候选版" in "".join(lines[:end]):
            return "".join(lines[end:]).lstrip("\r\n")
    return body


def promote_draft_release(client, repo: str, tag: str) -> dict:
    """先检查 Draft 与附件，再执行唯一一次发布写入。"""
    if not TAG_RE.fullmatch(tag):
        raise GitHubApiError("非法 tag，应为 vX.Y.Z")
    releases = client.paginate_list(f"/repos/{repo}/releases?per_page=100")
    release = next((r for r in releases if r.get("tag_name") == tag), None)
    if release is None:
        raise GitHubApiError(f"找不到 Release：{tag}")
    if release.get("draft") is not True:
        raise GitHubApiError("Release 不是 Draft，拒绝重复发布")
    assets = classify_release_assets(release.get("assets") or [], tag=tag)
    if assets["missing_platforms"]:
        raise GitHubApiError("缺少有效安装包的平台：" + ", ".join(assets["missing_platforms"]))
    if assets.get('checksum_present') is False:
        raise GitHubApiError(f'缺少非空校验清单：{SHA256SUMS_NAME}')
    release_id = release.get("id")
    if type(release_id) is not int or release_id <= 0:
        raise GitHubApiError("Release ID 无效")
    status, data, _ = client.request_json("PATCH", f"/repos/{repo}/releases/{release_id}", {
        "draft": False, "prerelease": False, "make_latest": "true",
        "body": strip_draft_candidate_banner(release.get("body") or ""),
    })
    if not 200 <= status < 300 or not isinstance(data, dict):
        raise GitHubApiError(f"发布失败：HTTP {status}")
    return {"tag": tag, "release_id": release_id, "html_url": data.get("html_url"),
            "platforms": assets["platforms"]}


def run_from_env(environ, client=None) -> int:
    try:
        repo = environ.get("GITHUB_REPOSITORY", "").strip()
        tag = environ.get("INPUT_TAG", "").strip()
        token = environ.get("GITHUB_TOKEN", "").strip()
        if not REPO_RE.fullmatch(repo) or not TAG_RE.fullmatch(tag) or not token:
            raise GitHubApiError("必须提供有效 GITHUB_REPOSITORY、INPUT_TAG 和 GITHUB_TOKEN")
        result = promote_draft_release(client if client is not None else GitHubApiClient(token), repo, tag)
        print(f"已发布 {result['tag']}：{result['html_url']}")
        return 0
    except (GitHubApiError, OSError, ValueError) as exc:
        print(f"发布 Draft 失败：{exc}")
        return 1


def main() -> int:
    return run_from_env(os.environ)


if __name__ == "__main__":
    raise SystemExit(main())
