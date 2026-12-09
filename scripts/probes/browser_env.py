# -*- coding: utf-8 -*-
"""**浏览器在哪** —— 全仓**唯一一份**规则（2026-10-23 立）。

## 为什么要有这一份

⚖ 视觉层那条观察通道（`scripts/probes/probe_ui_visual.py`）要驱动一个**真浏览器**
⇒ ⇒ 「浏览器在哪」这件事必须**只有一处**说了算。

⚖⚠ **前例**：node 那次找过三处（`tests/e1/test_health_badge_mounted.py` 自己一份
`shutil.which` · `tests/app/test_workflow_warning_visible.py` 硬写路径 ·
`Makefile` 硬写 `node`）⇒ ⇒ 后果是「**找得到就绿、找不到就静默 skip**」
⇒ ⇒ 「跑过了」与「没跑」在报告里**长得一样**（账本 **D21**）
⇒ ⇒ 本仓后来把 node 的规则收成 `tests/nodeenv.py` 一份
⇒ ⇒ 浏览器这一份照抄那个先例。

## 找的顺序（**先到先得**）

| 优先级 | 来源 | 说明 |
|:-:|---|---|
| ① | env `MAVIS_CHROMIUM_BIN` / `CHROMIUM_BIN` / `CHROME_BIN` | 显式指定最优先 ⇒ 换机器时不用改代码 |
| ② | **Playwright 的浏览器缓存** | 本机实测：`~/Library/Caches/ms-playwright/`（Linux 是 `~/.cache/ms-playwright/`）⇒ **不用再下一份** |
| ③ | 系统装着的 Chrome / Chromium | `/Applications/Google Chrome.app/…` 等 |
| ④ | `PATH` 上的 `chromium` / `google-chrome` / `chrome-headless-shell` | 最后兜底 |

⚖ **为什么先找 Playwright 的缓存**：那里面已经有 Chromium（**148.0.7778.96**，
本机实测 2026-10-23）⇒ ⇒ 视觉通道**零下载**、**零新依赖**就能用
⇒ ⇒ ⛔ 就不必往仓里加几十 MB 的浏览器依赖（那要人拍板，见账本 **D52** 那一族）。

## ⚠⚠ macOS 沙箱里**必须**带 `--single-process`

⚖⚠⚠ **实测（2026-10-23）**：不带它 ⇒ Chromium **起不来**，直接 FATAL：

    FATAL:base/apple/mach_port_rendezvous_mac.cc:159] Check failed: kr == KERN_SUCCESS.
    bootstrap_check_in org.chromium.Chromium.MachPortRendezvousServer: Permission denied (1100)

⇒ ⇒ 而 `--single-process` 之后**起得来**，导航 / 执行 JS / 截图**都成**
⇒ ⇒ 本仓这一层是**沙箱环境**的坑（不是产品代码的坑）⇒ ⇒ 写在这里，
免得下一个人以为「浏览器起不来 = 这条路走不通」。

⚖ **要关掉它**：`MAVIS_CHROMIUM_SINGLE_PROCESS=0`。
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import List, Optional, Tuple

#: env 优先级（①）
_ENV_KEYS = ("MAVIS_CHROMIUM_BIN", "CHROMIUM_BIN", "CHROME_BIN")

#: ② Playwright 的浏览器缓存（macOS / Linux 两套；版本号用 `*` ⇒ 取排序后的最后一个）
_CACHE_GLOBS = (
    "Library/Caches/ms-playwright/chromium_headless_shell-*/chrome-headless-shell-mac-*/chrome-headless-shell",
    "Library/Caches/ms-playwright/chromium_headless_shell-*/chrome-headless-shell-linux-*/chrome-headless-shell",
    "Library/Caches/ms-playwright/chromium-*/chrome-mac*/Chromium.app/Contents/MacOS/Chromium",
    "Library/Caches/ms-playwright/chromium-*/chrome-linux*/chrome",
    ".cache/ms-playwright/chromium_headless_shell-*/chrome-headless-shell-linux-*/chrome-headless-shell",
    ".cache/ms-playwright/chromium-*/chrome-linux*/chrome",
)

#: ③ 系统装着的（macOS / Linux）
_SYSTEM_PATHS = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
    "/usr/bin/google-chrome",
    "/usr/bin/google-chrome-stable",
)

#: ④ PATH 上的名字
_WHICH_NAMES = ("chromium", "chromium-browser", "google-chrome",
                "google-chrome-stable", "chrome-headless-shell")


def _candidates() -> List[Tuple[Path, str]]:
    """所有可能的位置 ⇒ `[(路径, 来源说明)]`（**按优先级**）。"""
    out: List[Tuple[Path, str]] = []

    for key in _ENV_KEYS:
        raw = (os.environ.get(key) or "").strip()
        if raw:
            out.append((Path(raw).expanduser(), "env:%s" % key))

    home = Path.home()
    for pattern in _CACHE_GLOBS:
        # ⚠ 多个版本并存时取**排序后的最后一个** ⇒ ⇒ 新版本优先
        hits = sorted(home.glob(pattern))
        for hit in hits:
            out.append((hit, "缓存:%s" % pattern))

    for raw in _SYSTEM_PATHS:
        out.append((Path(raw), "系统:%s" % raw))

    for name in _WHICH_NAMES:
        found = shutil.which(name)
        if found:
            out.append((Path(found), "PATH:%s" % name))

    return out


def find_chromium() -> Optional[Tuple[Path, str]]:
    """找得到 ⇒ `(路径, 来源)`；找不到 ⇒ `None`。

    ⚖⚠ **找不到就是找不到** ⇒ ⇒ 调用方**必须大声报出来**
    （⛔ 不许静默 skip —— 照 D21 的纪律）。
    """
    for path, source in _candidates():
        try:
            if path.is_file() and os.access(str(path), os.X_OK):
                return path, source
        except OSError:
            continue
    return None


def launch_flags(user_data_dir: Path) -> List[str]:
    """起浏览器要带的参数（**唯一一份** ⇒ 别处不许自己拼一套）。"""
    flags = [
        "--remote-debugging-port=0",
        "--user-data-dir=%s" % user_data_dir,
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-gpu",
        "--disable-dev-shm-usage",
        "--hide-scrollbars",
        "--mute-audio",
        "--no-sandbox",
    ]
    # ⚠⚠ `--single-process` 是**沙箱里必须**的（模块 docstring 有实测记录）：
    #   不带它 ⇒ macOS 上 FATAL（mach_port_rendezvous ⇒ Permission denied 1100）
    #   ⇒ ⇒ 带它就起得来。
    if (os.environ.get("MAVIS_CHROMIUM_SINGLE_PROCESS") or "1") != "0":
        flags.append("--single-process")
    return flags
