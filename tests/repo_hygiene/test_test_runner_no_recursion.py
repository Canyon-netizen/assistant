#!/usr/bin/env python3
"""守卫：**判据不许在本仓根上再起一轮 pytest**（2026-10-23 实测的 CI 杀手）。

## 现场

第三十轮跑全量回归时，`tests/b4` 这个条目**超时**了：

    === tests/b4 ===
    ...............................................................Timeout
    ...
    File "skills/code/test_runner.py", line 46, in _run_pytest
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=300)

⚖ 而**单独跑** `tests/b4` 是 **0.58 秒 / 84 passed** ⇒ ⇒ 看着像「偶发慢」。

## 真因（两个叠在一起）

⚖ **① 判据侧**：`tests/b4/test_test_runner.py::test_test_runner_auto_detect`
拿 `target="."` 当目标 ⇒ ⇒ 那是**本仓根**
⇒ ⇒ `skills/code/test_runner.py` 会**再起一个 pytest**
⇒ ⇒ 子 pytest 收集到 **16,829 条**判据 ⇒ ⇒ 其中**又包含这条用例**
⇒ ⇒ 再起一个 ⇒ ⇒ **指数级展开**。

⚖ **② 产品侧**：`skills/code/test_runner.py::_run_pytest` 取 JSON 报告的那次调用
**没带 target** ⇒ ⇒ pytest 按**当前目录**跑
⇒ ⇒ **无论传哪个目录，它都会顺手把当前目录整跑一遍**。

## 为什么「本地绿、CI 挂」

⚖⚠ **决定成败的是 `pytest` 在不在 PATH 上**：

| 环境 | `pytest` 在 PATH 上？ | 症状 |
|---|---|---|
| 本地（`.venv/bin` **没进** PATH） | 否 ⇒ `FileNotFoundError` 被接住 | **0.7 秒就过** |
| 本地（`.venv/bin` **进了** PATH） | 是 ⇒ 子进程**起得来** | **超时** |
| **CI**（装了 `requirements-dev.txt`） | **是**（必然） | **超时 ⇒ CI 红** |

⇒ ⇒ 本地怎么跑都发现不了 ⇒ ⇒ **CI 会挂**，而本仓**从没有过**任何自动信号
（§10.5 记着「CI 压根没跑到测试那一步」）⇒ ⇒ 修好 CI 之后，**这颗雷才会炸**。

## 这条判据量的是哪一段

⚖ **不是**「判据写得对不对」—— 那是产品与判据各自的事。
⚖ 它量的是**那条 CI 条件**：「`pytest` 可见于 PATH 时，
`tests/b4` 这条用例**必须在有限时间内跑完**」。
⚖ ⚠ 它跑的是**真入口**（真 pytest、真 PATH、真子进程）⇒ ⇒ 不是静态扫描。
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

#: 判定「跑得慢」的墙钟上限（秒）。
#: ⚖ 实测（修好之后）：**1.1 秒** ⇒ ⇒ 给 60 秒还有 50 倍余量。
#: ⚖ 而坏掉时它会**跑到 pytest-timeout 的 120 秒**才被判红 ⇒ ⇒ 余量必须够大。
预算秒 = 60


def _pytest_所在目录() -> str:
    """哪里的 `pytest` 命令可见？（返回目录；找不到就返回空串）"""
    候选 = [Path(sys.executable).parent, _ROOT / ".venv" / "bin"]
    for d in 候选:
        if (d / "pytest").exists():
            return str(d)
    return ""


def test_判据不许在本仓根上再起一轮pytest():
    """🔴 **把 CI 的条件搬进本地**：`pytest` 在 PATH 上时，
    `tests/b4` **必须**在预算内跑完。

    ⚖⚠ 为什么必须这样测：坏掉时的症状是**超时**，
    而**本地默认 PATH 里没有 `pytest`** ⇒ ⇒ 不造这个条件就量不到。
    ⇒ ⇒ 这里**故意**把 `pytest` 放进 PATH（= CI 的样子）。

    ⚖⚠ 判据**不许**靠「等它超时」来判红（那要 120 秒）
    ⇒ ⇒ 这里用 `timeout=` 主动掐断，掐断就说明它**跑不完**。
    """
    import pytest

    目录 = _pytest_所在目录()
    if not 目录:
        pytest.skip("这台机器上找不到 pytest 命令 ⇒ 造不出 CI 的条件 ⇒ "
                    "**没检查**，不是**通过**")

    env = dict(os.environ)
    env["PATH"] = 目录 + os.pathsep + env.get("PATH", "")
    开始 = time.time()
    try:
        p = subprocess.run(
            [sys.executable, "-m", "pytest", "tests/b4/test_test_runner.py",
             "-q", "-p", "no:cacheprovider", "--tb=line"],
            cwd=str(_ROOT), env=env, capture_output=True, text=True,
            timeout=预算秒 * 2)
    except subprocess.TimeoutExpired:
        raise AssertionError(
            "`tests/b4/test_test_runner.py` 在 **pytest 可见于 PATH** 时"
            "跑了 **%d 秒还没完** ⇒ ⇒ 它在本仓根上又起了一轮 pytest"
            "（自递归）⇒ ⇒ **CI 上这条会超时 ⇒ CI 会红**" % 预算秒) from None
    用时 = time.time() - 开始
    输出 = (p.stdout or "") + (p.stderr or "")
    assert p.returncode == 0, (
        "pytest 可见于 PATH 时 `tests/b4/test_test_runner.py` 红了 ⇒ "
        "它在**有 pytest 的环境**里是坏的（而本地默认 PATH 里没有 pytest ⇒ "
        "量不到）：\n%s" % 输出[-1500:])
    assert 用时 < 预算秒, (
        "它花了 **%.1f 秒**（预算 %d 秒）⇒ ⇒ 仍然在偷偷跑一整轮：\n%s"
        % (用时, 预算秒, 输出[-1500:]))
