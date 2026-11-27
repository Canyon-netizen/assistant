# -*- coding: utf-8 -*-
"""**node 在哪** —— 全仓**唯一一份**规则（2026-10-21 实测后立的）。

## 为什么要有这个模块

⚖⚠⚠ **本仓的判据有一半是 node 写的**：
`app/frontend/tests/*.test.mjs`（**170 个**）+ `tests/e1/*.test.mjs`。
它们**不在** pytest 的收集范围（`pytest.ini` 的 `python_files = test_*.py D-*.py`），
只有 `make test-frontend`（CI 里那一步）会跑 ⇒ ⇒ **本机最常跑的那条路（`make test`）
从来看不见它们**。

⚖ 而「找 node」这件事本仓散在各处，各写一份 `shutil.which("node")`
⇒ ⇒ 找得到就找得到，找不到就**静默 skip** ⇒ ⇒ 「没跑」和「跑过了」在报告里长得一样
⇒ ⇒ 那正是本项目反复治的那族病（**「读不到」被说成「没有」**）。

## ⚖⚠ 自审更正（第十八轮，2026-10-21 实测）

⚖⚠⚠⚠ **本模块写下的时候，那句「唯一一份」是假的。**
写它的时候只改了本轮新加的那个壳（`tests/app/test_frontend_criteria.py`），
**没去查别处** ⇒ ⇒ 同一轮的全量回归立刻把漏网的三处顶出来：

| 位置 | 原来怎么找 node | 后果 |
|---|---|---|
| `tests/app/test_workflow_warning_visible.py` | 硬写 `["node", "-e", …]` | ⛔ **硬报错** ⇒ **8 条红** |
| `tests/e1/test_health_badge_mounted.py` | **自己**一份 `shutil.which("node")` | ⚠ **静默 skip** ⇒ 「没跑」像「跑过了」 |
| `Makefile` 的 `test-frontend` | 硬写 `node "$$f"` | ⚠ 整步全红，报的却是「node 不存在」 |

⇒ ⇒ **三处已改用本模块**，且加了一条守卫
（`tests/repo_hygiene/test_node_lookup_single_source.py`）
**把「只有一份」这句话钉成可复核的**（否则它只是一句愿望）。

## ⚖⚠ 口径（2026-10-21 实测）

⚖ **node 装着**，只是**不在默认 PATH** 上：

    /Users/zr/.local/node/bin/node   →  v24.22.0

⇒ ⇒ 账本 §4.1 那句「⚠ 本机**没装 node** ⇒ 前端判据跑不了 ⇒ 风险高」是**错的**
⇒ ⇒ 本模块把「找 node」的规则收成**一份**，按下面这个顺序找：

    ① PATH 上的 node（CI 走这条）
    ② ~/.local/node/bin/node（本机走这条）
    ③ nvm 的默认版本
    ④ Homebrew / MacPorts 的常见位置

⇒ 找不到 ⇒ **返回 None**（由调用方**大声报错**，⛔ 不许静默跳过）。
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import List, Optional


def _candidates() -> List[Path]:
    """可能装着 node 的地方（**按优先级**）。"""
    out: List[Path] = []
    home = Path.home()
    # ② 本机实测的位置（2026-10-21）
    out.append(home / ".local" / "node" / "bin" / "node")
    # ③ nvm：取「当前版本」与「默认版本」
    nvm = home / ".nvm" / "versions" / "node"
    if nvm.is_dir():
        try:
            versions = sorted((p for p in nvm.iterdir() if p.is_dir()),
                              key=lambda p: p.name)
        except OSError:                                     # pragma: no cover
            versions = []
        out.extend(v / "bin" / "node" for v in reversed(versions))
    # ④ Homebrew / MacPorts
    out.append(Path("/opt/homebrew/bin/node"))
    out.append(Path("/usr/local/bin/node"))
    out.append(Path("/opt/local/bin/node"))
    return out


def find_node() -> Optional[str]:
    """找到 node 的可执行文件路径；**找不到就返回 None**（⛔ 不许假造一个）。

    ⚖⚠ 顺序：PATH → `~/.local/node/bin` → nvm → Homebrew/MacPorts。
    ⚠ **本机装在 `~/.local/node/bin/node`（v24.22.0）但不在默认 PATH 上**
    （2026-10-21 实测）⇒ ⇒ 只写 `shutil.which("node")` 会**漏掉它**
    ⇒ ⇒ 账本 §4.1 那句「本机没装 node」就是这么来的。
    """
    which = shutil.which("node")
    if which:
        return which
    for cand in _candidates():
        try:
            if cand.is_file() and os.access(str(cand), os.X_OK):
                return str(cand)
        except OSError:                                     # pragma: no cover
            continue
    return None


def node_version(node: Optional[str] = None) -> str:
    """node 的版本号（取不到 ⇒ 空串）。**只用于报告**，不用于判定。"""
    exe = node or find_node()
    if not exe:
        return ""
    try:
        import subprocess
        out = subprocess.run([exe, "--version"], capture_output=True,
                             text=True, timeout=30)
        return (out.stdout or "").strip()
    except Exception:                                      # noqa: BLE001
        return ""


if __name__ == "__main__":
    found = find_node()
    print(found or "（没找到 node）")
    if found:
        print(node_version(found))
