"""按平台检查发布产物；所有版本保留为 Draft，实机测试后手动转正。"""

import hashlib
import os
from pathlib import Path
import re

DRAFT_CANDIDATE_NOTE = (
    "> [!NOTE]\n"
    "> 三端（macOS / Windows / Linux）安装包已构建齐全。当前为 **Draft 待实机测试候选版**"
    "（未标记为 `Latest`，不会触发客户端自动更新）。"
    "请在目标设备完成装机实测后，运行 `Publish Draft Release` 工作流或在 GitHub 页面点击 **Publish release** 转为正式 `Latest`。\n\n"
)

PLATFORMS = ("macos", "windows", "linux")
ARTIFACT_DIR_NAMES = {
    "macos": "researchassistant-macos",
    "windows": "researchassistant-windows",
    "linux": "researchassistant-linux",
}
_SUFFIXES = {
    "macos": (".dmg", ".tar.gz"),
    "windows": (".msi", ".exe"),
    "linux": (".AppImage", ".tar.gz"),
}
SHA256SUMS_NAME = 'SHA256SUMS.txt'


def native_artifact_names(tag: str) -> dict[str, tuple[str, ...]]:
    """Return the versioned desktop and backend artifact names required since Nexus 2.2."""
    match = re.fullmatch(r'v(\d+)\.(\d+)\.(\d+)', tag)
    if not match or tuple(map(int, match.groups())) < (2, 2, 0):
        return {}
    version = tag[1:]
    return {
        'macos': (f'Nexus-{version}-mac-arm64.dmg',),
        'windows': (f'Nexus-{version}-windows-x64.exe',),
        'linux': (f'Nexus-{version}-linux-x86_64.AppImage', f'Nexus-{version}-linux-x86_64.tar.gz'),
    }


def _artifact_files(root: Path):
    for path in sorted(root.rglob('*')):
        if path.is_file() and not any(part.startswith('.') for part in path.relative_to(root).parts):
            yield path


def write_artifact_checksums(artifacts_dir: Path) -> Path:
    """Hash every uploaded payload using its basename, as GitHub Release assets do."""
    checksums = {}
    for directory in ARTIFACT_DIR_NAMES.values():
        for path in _artifact_files(artifacts_dir / directory):
            if path.name in checksums or path.name == SHA256SUMS_NAME or any(c in path.name for c in ('\r', '\n', '\\')):
                raise ValueError(f'Invalid or duplicate release asset name: {path.name!r}')
            digest = hashlib.sha256()
            with path.open('rb') as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                    digest.update(chunk)
            checksums[path.name] = digest.hexdigest()
    manifest = artifacts_dir / SHA256SUMS_NAME
    manifest.write_text(''.join(f'{digest}  {name}\n' for name, digest in sorted(checksums.items())), encoding='utf-8')
    return manifest


def evaluate_release_artifacts(
    artifacts_dir: Path, *, build_result: str = "success", tag: str = ""
) -> dict:
    """递归统计非隐藏、非空文件，以安装包后缀判定平台是否齐全。"""
    required_names = native_artifact_names(tag)
    platforms = {}
    for platform in PLATFORMS:
        root = artifacts_dir / ARTIFACT_DIR_NAMES[platform]
        files = []
        for path in _artifact_files(root):
            if (size := path.stat().st_size) > 0:
                files.append({"name": path.relative_to(root).as_posix(), "size": size})
        if required_names:
            has_installer = any(Path(f['name']).name in required_names[platform] for f in files)
        else:
            has_installer = any(f['name'].endswith(_SUFFIXES[platform]) for f in files)
        platforms[platform] = {
            "files": files,
            "ok": has_installer,
        }
    total_files = sum(len(p["files"]) for p in platforms.values())
    missing = [p for p in PLATFORMS if not platforms[p]["ok"]]
    complete = build_result == "success" and not missing and total_files > 0
    return {
        "total_files": total_files,
        "platforms": platforms,
        "missing_platforms": missing,
        "build_result": build_result,
        "is_complete": complete,
        "draft": True,
        "make_latest": "false",
    }


def _warning(report: dict) -> str:
    return (
        "> [!WARNING]\n"
        f"> 缺少有效安装包的平台：{', '.join(report['missing_platforms']) or '无'}；"
        f"build 结果：{report['build_result']}。本次 Release 已自动降级为 **Draft 草稿**，"
        "且未标记为 `Latest`，避免向桌面客户端推送残缺版本。\n\n"
    )


def _escape(value: str) -> str:
    return value.replace("&", "&amp;").replace("<", "&lt;").replace(
        "|", "&#124;"
    ).replace("\n", " ").replace("\r", " ")


def render_release_summary_markdown(report: dict, tag: str = "") -> str:
    """列出实际产物、字节大小和每个平台的安装包状态。"""
    lines = [
        f"### 三端产物清单 {_escape(tag)}",
        "",
        "| 平台 | 状态 | 实际产物（大小） |",
        "| --- | --- | --- |",
    ]
    for platform in PLATFORMS:
        entry = report["platforms"][platform]
        files = "<br>".join(
            f"{_escape(f['name'])} ({f['size']} bytes)" for f in entry["files"]
        ) or "无"
        lines.append(f"| {platform} | {'✅' if entry['ok'] else '❌'} | {files} |")
    prefix = DRAFT_CANDIDATE_NOTE if report["is_complete"] else _warning(report)
    return prefix + "\n".join(lines) + "\n"


def append_to_changelog(changelog_path: Path, report: dict, tag: str = "") -> None:
    """候选提示或残缺警示置顶，产物清单追加到原有变更记录末尾。"""
    original = changelog_path.read_text(encoding="utf-8")
    summary = render_release_summary_markdown(report, tag)
    warning = DRAFT_CANDIDATE_NOTE if report["is_complete"] else _warning(report)
    if warning:
        summary = summary.removeprefix(warning)
    changelog_path.write_text(warning + original.rstrip() + "\n\n" + summary, encoding="utf-8")


def run_from_env(environ) -> int:
    artifacts_dir = Path(environ.get("ARTIFACTS_DIR", "artifacts"))
    tag = environ.get("RELEASE_TAG", "")
    report = evaluate_release_artifacts(
        artifacts_dir,
        build_result=environ.get("BUILD_RESULT", "success"),
        tag=tag,
    )
    if output := environ.get("GITHUB_OUTPUT"):
        values = {
            "total_files": str(report["total_files"]),
            "is_complete": str(report["is_complete"]).lower(),
            "draft": str(report["draft"]).lower(),
            "make_latest": report["make_latest"],
            "missing_platforms": ",".join(report["missing_platforms"]),
        }
        with Path(output).open("a", encoding="utf-8") as stream:
            stream.write("".join(f"{key}={value}\n" for key, value in values.items()))
    print(render_release_summary_markdown(report, environ.get("RELEASE_TAG", "")))
    if report["total_files"] == 0:
        print("::error::三个平台都没产出任何文件 —— 不要发布空 Release")
        return 1
    if native_artifact_names(tag):
        try:
            write_artifact_checksums(artifacts_dir)
        except (OSError, ValueError) as exc:
            print(f'::error::Failed to generate {SHA256SUMS_NAME}: {exc}')
            return 1
    changelog = Path(environ.get("CHANGELOG_PATH", "CHANGELOG.md"))
    if changelog.exists():
        append_to_changelog(changelog, report, environ.get("RELEASE_TAG", ""))
    return 0


def main() -> int:
    return run_from_env(os.environ)


if __name__ == "__main__":
    raise SystemExit(main())
