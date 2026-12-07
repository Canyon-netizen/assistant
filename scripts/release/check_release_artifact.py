#!/usr/bin/env python3
"""发布产物校验闸门 —— 入库前必须先过这一关。

    python3 scripts/release/check_release_artifact.py [--app dist/ResearchAssistant.app]

为什么要有这个脚本
------------------
`tests/e1/test_packaging.py` 只验**源文件**（Info.plist 存在、是合法 plist、
spec 是合法 Python）。**产物从来没被验过。**

后果是实打实发生过的：`dist/ResearchAssistant.app` 里躺着一个
CFBundleShortVersionString=`0.0.0` 的 app，PyInstaller 造的默认模板把项目
Info.plist 的 11 个键全丢了，其中包括：

  - NSPrincipalClass        —— macOS GUI 应用的根类，配错/缺失表现各不相同
  - NSAppTransportSecurity  —— 含 NSAllowsLocalNetworking，
                               后端要 fetch 127.0.0.1:7860，丢了可能被 ATS 拦
  - LSMinimumSystemVersion  —— 装到不支持的 macOS 上，失败得很晚

这三样**都不该在源文件里存在**（PyInstaller 的 BUNDLE 会自己填一部分），
**但源文件里的每一个键都应该在产物里原样出现**。所以判据是：

    对源 Info.plist 的每个 (key, value)：产物里必须存在且相等。

反向不要求（产物允许有 PyInstaller 自己加的键）。

另外还查 GitHub 硬限制：单个文件 > 100MB 会被服务端拒绝，这直接决定
「能不能入库」，属于同一个闸门。

退出码：0 = 通过；1 = 有问题（逐条打印）。
"""

from __future__ import annotations

import argparse
import plistlib
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SOURCE_PLIST = PROJECT_ROOT / "packaging" / "macos" / "Info.plist"
DEFAULT_APP = PROJECT_ROOT / "dist" / "ResearchAssistant.app"

# GitHub 服务端硬限制：单文件 >100MB 直接拒绝（不是警告，是拒绝）
GITHUB_MAX_FILE_MB = 100

# 必须存在的目录/文件 —— 缺任何一个都说明 bundle 没拼完整
REQUIRED_ENTRIES = [
    "Contents/Info.plist",
    "Contents/MacOS",
    "Contents/Frameworks",
    "Contents/Resources",
    "Contents/_CodeSignature",
]

# 产物里值必须**逐字相等**的键（其余键按「源里每个键都得在」统一判）
# 单列出来是为了报错时能指名道姓，而不是只丢一句「有键对不上」
HIGHLIGHT_KEYS = [
    "CFBundleShortVersionString",
    "CFBundleVersion",
    "CFBundleIdentifier",
    "LSMinimumSystemVersion",
    "NSPrincipalClass",
    "NSAppTransportSecurity",
]


def _load(path: Path) -> dict:
    with open(path, "rb") as f:
        return plistlib.load(f)


def check(app: Path) -> list[str]:
    """返回问题列表；空列表 = 全部通过。"""
    problems: list[str] = []

    if not app.exists():
        return [f"产物不存在：{app}\n  先跑：./packaging/macos/build_app.sh"]

    if not app.is_dir():
        return [f"产物不是目录（.app 本该是目录包）：{app}"]

    # ── 1. bundle 结构完整性 ──
    for entry in REQUIRED_ENTRIES:
        if not (app / entry).exists():
            problems.append(f"[结构] 缺 {entry}")

    built_plist_path = app / "Contents" / "Info.plist"
    if not built_plist_path.exists():
        return problems + ["[Info.plist] 产物的 Info.plist 不存在，后面的键没法比"]

    # ── 2. 产物的 Info.plist 必须覆盖源的全部键 ──
    src = _load(SOURCE_PLIST)
    built = _load(built_plist_path)

    for key, src_val in src.items():
        if key not in built:
            problems.append(
                f"[Info.plist] 产物缺键 {key} = {src_val!r}"
                f"（{'⚠️ 高危' if key in HIGHLIGHT_KEYS else ''}）"
            )
        elif built[key] != src_val:
            problems.append(
                f"[Info.plist] 键 {key} 与源不一致：源={src_val!r} 产物={built[key]!r}"
            )

    # 额外点名高危键：产物可能没丢，但版本号被 PyInstaller 覆盖成 0.0.0
    for key in HIGHLIGHT_KEYS:
        if key in src and key in built and built[key] != src[key]:
            problems.append(f"[Info.plist] ⚠️ 高危键 {key} 被改写了")

    # ── 3. CFBundleExecutable 指向的文件必须真的在 ──
    exe_name = built.get("CFBundleExecutable")
    if exe_name:
        exe_path = app / "Contents" / "MacOS" / exe_name
        if not exe_path.exists():
            problems.append(
                f"[结构] CFBundleExecutable={exe_name}，但 {exe_path} 不存在"
            )

    # ── 4. 签名 ──
    try:
        res = subprocess.run(
            ["codesign", "-dv", str(app)],
            capture_output=True,
            text=True,
        )
        # codesign 验签失败时 returncode != 0；-dv 成功也是 0
        if res.returncode != 0:
            problems.append(
                f"[签名] codesign 验签失败 (rc={res.returncode})："
                f"{res.stderr.strip()[:200]}"
            )
    except FileNotFoundError:
        problems.append("[签名] 找不到 codesign（非 macOS？）")

    # ── 5. GitHub 单文件 100MB 硬限制 ──
    oversize = [
        (p, p.stat().st_size)
        for p in app.rglob("*")
        if p.is_file() and p.stat().st_size > GITHUB_MAX_FILE_MB * 1024 * 1024
    ]
    for p, size in sorted(oversize, key=lambda x: -x[1]):
        problems.append(
            f"[GitHub] 单文件超过 {GITHUB_MAX_FILE_MB}MB 会被服务端拒绝："
            f"{p.relative_to(app)} = {size / 1024 / 1024:.1f}MB"
        )

    return problems


def main() -> int:
    ap = argparse.ArgumentParser(description="校验可入库的 macOS 发布产物")
    ap.add_argument(
        "--app",
        type=Path,
        default=DEFAULT_APP,
        help=f"待校验的 .app 路径（默认 {DEFAULT_APP.relative_to(PROJECT_ROOT)}）",
    )
    args = ap.parse_args()

    print(f"校验产物：{args.app}")
    print(f"对照源  ：{SOURCE_PLIST.relative_to(PROJECT_ROOT)}")
    print()

    problems = check(args.app)

    if problems:
        print(f"✗ 不通过，共 {len(problems)} 项：\n")
        for i, p in enumerate(problems, 1):
            print(f"  {i:2d}. {p}")
        print()
        print("产物不可入库。先修上面的问题，重新 build 后再跑一次。")
        return 1

    built = _load(args.app / "Contents" / "Info.plist")
    total = sum(f.stat().st_size for f in args.app.rglob("*") if f.is_file())
    print("✓ 通过")
    print(f"  版本      ：{built.get('CFBundleShortVersionString')} "
          f"({built.get('CFBundleVersion')})")
    print(f"  Bundle ID ：{built.get('CFBundleIdentifier')}")
    print(f"  最低系统  ：{built.get('LSMinimumSystemVersion', '(未声明)')}")
    print(f"  体积      ：{total / 1024 / 1024:.1f}MB")
    print(f"  文件数    ：{sum(1 for f in args.app.rglob('*') if f.is_file())}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
