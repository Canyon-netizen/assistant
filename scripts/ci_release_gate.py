"""按平台检查发布产物；所有版本保留为 Draft，实机测试后手动转正。"""

import os
from pathlib import Path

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


def evaluate_release_artifacts(
    artifacts_dir: Path, *, build_result: str = "success"
) -> dict:
    """递归统计非隐藏、非空文件，以安装包后缀判定平台是否齐全。"""
    platforms = {}
    for platform in PLATFORMS:
        root = artifacts_dir / ARTIFACT_DIR_NAMES[platform]
        files = []
        for path in sorted(root.rglob("*")):
            relative = path.relative_to(root)
            if any(part.startswith(".") for part in relative.parts):
                continue
            if path.is_file() and (size := path.stat().st_size) > 0:
                files.append({"name": relative.as_posix(), "size": size})
        platforms[platform] = {
            "files": files,
            "ok": any(f["name"].endswith(_SUFFIXES[platform]) for f in files),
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
    report = evaluate_release_artifacts(
        Path(environ.get("ARTIFACTS_DIR", "artifacts")),
        build_result=environ.get("BUILD_RESULT", "success"),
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
    changelog = Path(environ.get("CHANGELOG_PATH", "CHANGELOG.md"))
    if changelog.exists():
        append_to_changelog(changelog, report, environ.get("RELEASE_TAG", ""))
    return 0


def main() -> int:
    return run_from_env(os.environ)


if __name__ == "__main__":
    raise SystemExit(main())
