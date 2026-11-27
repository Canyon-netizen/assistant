"""
tests/e1/test_health_badge_mounted.py —— 壳，不是断言本体
=======================================================

断言全在同目录的 `test_health_badge_mounted.mjs` 里（node 写的，
与 app/frontend/tests/*.test.mjs 同一套写法）。这里只做一件事：
把那个 .mjs 用 node 跑起来，并把退出码透成 pytest 的红绿。

**为什么需要这个壳**（不是多余的一层）：
  - `pytest.ini` 里写的是 `python_files = test_*.py D-*.py`
    ⇒ pytest **根本不收 .mjs**；
  - `make test-frontend` 的循环是 `for f in app/frontend/tests/*.test.mjs`
    ⇒ 它也只跑 app/frontend/tests/ 下的文件。

两条强制命令都不收 `tests/e1/*.mjs`。只放 .mjs 的话，这个测试写了
却**没有任何一条命令会执行它** —— 正是本项目 Makefile 里注释记着的
「17 个 .test.mjs 写了却从没人跑」那一族坑，这里不重复踩。

所以：文件按要求放在 tests/e1/（它验的是 index.html 的结构，不是 js 的行为），
执行入口由这个壳接上。断言一条都不在壳里，壳里改不出绿。
"""

import subprocess
import sys
from pathlib import Path

import pytest

# ⚖⚠ 2026-10-21（第十八轮）：node 的位置**只有一个测量点** —— `tests/nodeenv.py`。
# ⚖⚠⚠ 本文件原来**自己**写了一份 `shutil.which("node")` + `pytest.skip`
#     ⇒ ⇒ 在 node 不在默认 PATH 上的机器上（本机就是这样）
#     ⇒ ⇒ 这条判据**静默 skip** ⇒ ⇒ 「没跑」在报告里长得像「跑过了」
#     ⇒ ⇒ 正是本项目反复治的那族病（账本 §3.1 D20 同一族）。
_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from tests.nodeenv import find_node  # noqa: E402

MJS = Path(__file__).parent / "test_health_badge_mounted.mjs"


def test_壳指向的_mjs_确实存在():
    """壳自己先站住：文件被挪走/改名时这条先红，而不是报一个看不懂的 node 错误"""
    assert MJS.exists(), f"断言本体不见了: {MJS}"


def test_环境健康徽章_结构与四态样式():
    """跑 test_health_badge_mounted.mjs；它红了这里就红。

    被它钉住的是（每条都在那个文件里做了变异验证）：
      · index.html 里 id="health-badge" / "health-results" / "health-panel" 各唯一
      · 三个 id 与 index.html 自身、以及与 RA_MOUNT_ONLY 白名单里已挂载的
        components/*.html 都不撞车
      · <details> 不带 open ⇒ 默认收起，且 css 的 display 只在 [open] 时给
        （无条件 display 会盖掉 UA 的 details:not([open]) 隐藏规则）
      · #health-results 是 summary 的兄弟 —— checkHealth() 整块替换 innerHTML，
        放进去会把徽章自己抹掉
      · css/cursor.css 里四态（ok/warn/error/unknown）齐全，且未知态不是绿色
      · 语义变量只用项目已定义的，--warning/--info 带兜底
      · 徽章初始 markup 不宣称任何环境状态（内容必须来自后端）
    """
    node = find_node()
    if node is None:
        # ⚖⛔ 找不到 node ⇒ **判红**，不静默 skip：
        # 「没跑」和「跑过了」在报告里长得一样，在习惯之后就没区别了。
        pytest.fail(
            "找不到 node ⇒ 这条前端结构断言**根本没跑** ⇒ 这一层**没有证据**。\n"
            "⚠ 本机 node 装在 ~/.local/node/bin/node（不在默认 PATH 上）；"
            "要么把它加进 PATH，要么装一个。\n"
            "⚖ 定位规则只有一份：tests/nodeenv.py::find_node")

    assert MJS.exists(), f"断言本体不见了: {MJS}"
    proc = subprocess.run(
        [node, str(MJS)],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, (
        "test_health_badge_mounted.mjs 有断言没过：\n"
        f"{proc.stdout}\n{proc.stderr}"
    )
