#!/usr/bin/env python3
# tests/f3/replay_mutant_plugin.py
#
# ⚠⚠ **变异台插件**（**不是**测试文件 —— 文件名不以 `test_` 开头 ⇒ pytest 不收集它）。
#
# ## 它干什么
#
# 由 `tests/f3/test_replay_speed_control_mutants.py` 用环境变量
# `REPLAY_MUTANT=<变异名>` 拉起 pytest 时加载 ⇒
# **在收集之前**把某个方法换成「改坏的版本」
# ⇒ ⇒ 判据（`tests/f3/test_replay_speed_control.py`）必须**当场变红**，
# 否则说明那条判据**没有牙齿**。
#
# ## ⚠⚠ 为什么用「改函数源码」而不是「原地改文件」
#
# 仓里既有的变异台（`tests/core/pull_state_mutant_plugin.py`）是
# **子进程里替换模块属性**（一个文件都不碰）。
# ⚠ 但本轮要证明的三个 bug **全都在函数体内部**：
#   · `replay.py` 的闭包里引用了一个**没绑定**的名字；
#   · `scheduler.py` 的异常结果**没被包装**成 `{"error": ...}`；
#   · `scheduler.py` 的拓扑排序**漏减入度**。
# ⇒ 换模块属性**改不到**它们 ⇒ 只能换**函数的源码**。
# ⇒ 做法：`inspect.getsource` 拿到方法源码 ⇒ 字符串替换 ⇒ `exec` 成新函数
#   ⇒ 挂回类上。
# ⚖⚠ **一个文件都不碰** ⇒ 同事在同一个工作区里并行改动时，
#   既不会看到一份不存在的「产品行为」，也不会被还原动作覆盖。
#
# ## 加一条变异
#
# 在 `MUTANTS` 里加一项：`名字` + 一个「改坏某个方法」的函数。
# ⇒ 记得同步在 `test_replay_speed_control_mutants.py` 的 `EXPECTED` 里写清
#   「这条变异应该让哪条判据变红」—— 台架**只管它红没红**，
#   「红的是不是那条对的判据」由人读台架输出确认。
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Tuple

import pytest

# ⚠ 插件是在**收集之前**加载的 ⇒ 那时仓库根**未必**在 `sys.path` 上
#   ⇒ 这里自己把仓库根插上，否则 `from workflow_editor...` 会 ImportError。
_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def _按同样缩进裁(文本: str, 缩进: int) -> str:
    """把锚点里的**文件原始缩进**裁掉与源码同样的量。

    ⚖⚠ 为什么需要这一步：`inspect.getsource` 拿到的源码里，方法体是
    **按文件里的缩进**写的（类体 ⇒ 4 空格起）；而下面 `textwrap.dedent`
    会把它**整体左移**那 4 格 ⇒ ⇒ 锚点若照文件原样写，就**永远匹配不上**。
    ⇒ 这里把锚点按**同一把尺子**裁一遍 ⇒ 锚点就能照文件原样写。
    """
    前缀 = " " * 缩进
    return "\n".join(
        (行[缩进:] if 行.startswith(前缀) else 行) for 行 in 文本.split("\n"))


def _改方法(模块: Any, 类名: str, 方法名: str,
            替换对: List[Tuple[str, str]]) -> None:
    """把 `模块.类名.方法名` 换成「源码被改过」的版本。

    ⚖⚠ 替换是**逐对精确匹配**，且每对必须**命中一次** ——
      锚点写错时这里会直接抛错 ⇒ 变异台自己崩 ⇒
      台架能分辨「判据红了」与「插件崩了」（见台架里的 `UsageError` 断言）。
    """
    import inspect
    import textwrap

    类 = getattr(模块, 类名)
    原方法 = getattr(类, 方法名)
    原始 = inspect.getsource(原方法)
    缩进 = len(原始) - len(原始.lstrip())
    源码 = textwrap.dedent(原始)
    新源码 = 源码
    for 旧, 新 in 替换对:
        旧 = _按同样缩进裁(旧, 缩进)
        新 = _按同样缩进裁(新, 缩进)
        if 旧 not in 新源码:
            raise AssertionError("变异锚点没找到：%r（方法：%s.%s）"
                                 % (旧, 类名, 方法名))
        新源码 = 新源码.replace(旧, 新, 1)
    if 新源码 == 源码:
        raise AssertionError("变异没有改动任何字符 ⇒ 它证明不了任何事")

    # ⚖ 新函数的 `__globals__` 用模块字典的**副本** ⇒
    #   方法体里的模块级名字（asyncio / Optional / …）照常解析得到。
    命名空间 = dict(模块.__dict__)
    exec(compile(新源码, "<mutant:%s.%s>" % (类名, 方法名), "exec"), 命名空间)
    setattr(类, 方法名, 命名空间[方法名])


# ── M1：闭包引用了一个没绑定的名字 ──────────────────────────────
def _m1_replay_名字对不上() -> None:
    """⚖ 变异：`slow_executor` 里用回**没绑定**的 `original_executor`。

    ⇒ ⇒ `speed != 1.0` 时闭包里那个名字找不到 ⇒ NameError
    ⇒ ⇒ 正是 2026-10-22 之前 `workflow_editor/replay.py` 里的那个错。
    """
    from workflow_editor import replay as rp

    _改方法(rp, "ReplayEngine", "replay", [(
        "return await original_execute(node, inputs, ctx)",
        "return await original_executor(node, inputs, ctx)",
    )])


# ── M2：节点异常没被包装成失败 ──────────────────────────────────
def _m2_scheduler_异常不当失败() -> None:
    """⚖ 变异：节点抛的异常**原样**塞进结果，不包装成 `{"error": ...}`。

    ⇒ ⇒ `execute()` 只认 dict 里的 `"error"` 键 ⇒ Exception 进不了
    `node_errors` ⇒ ⇒ **工作流报 COMPLETED** ⇒ 🔴 崩溃被包装成了成功。
    """
    from workflow_editor import scheduler as sch

    _改方法(sch, "ParallelScheduler", "run", [(
        '                r = level_results[i]\n'
        '                if isinstance(r, Exception):\n'
        '                    results[node_id] = {"error": str(r)}\n'
        '                else:\n'
        '                    results[node_id] = r',
        '                r = level_results[i]\n'
        '                results[node_id] = r',
    )])


# ── M3：拓扑排序把 pydantic 模型塞进 set ───────────────────────
def _m3_scheduler_set节点不可哈希() -> None:
    """⚖ 变异：`remaining` 改回 `set(self.workflow.nodes)`。

    ⇒ ⇒ `Node` 是 pydantic BaseModel ⇒ **不可哈希** ⇒ TypeError
    ⇒ ⇒ 调度器**跑不了任何工作流**。
    """
    from workflow_editor import scheduler as sch

    _改方法(sch, "ParallelScheduler", "_topological_sort", [(
        "remaining = {node.id for node in self.workflow.nodes}",
        "remaining = set(self.workflow.nodes)",
    )])


# ── M4：拓扑排序只减「最后一个就绪节点」的后继 ──────────────────
def _m4_scheduler_只减最后一个后继() -> None:
    """⚖ 变异：减入度时用**上一层漏出来的** `node_id`（只有最后一个就绪节点）。

    ⚖⚠ 复原的是**原版的确切形状**，不是「差不多」：
      原版把后继递减**整段放在循环外**，用的是上面那个 `for` 循环漏出来的
      `node_id`（= `ready` 的最后一个）⇒ ⇒ 汇合点的入度永远减不下来。
      ⚠ 只把 `for nid in ready:` 改成 `for node_id in ready:` **复现不了这个 bug**
      （那样每层还是每个节点都减了一遍）⇒ ⇒ 必须把递减那段**移出循环**。
    """
    from workflow_editor import scheduler as sch

    _改方法(sch, "ParallelScheduler", "_topological_sort", [
        # ① 那个 for 循环的变量名改回 `node_id`（它才是漏出来的那个）
        ("            for nid in ready:\n"
         "                remaining.discard(nid)",
         "            for node_id in ready:\n"
         "                remaining.discard(node_id)"),
        # ② 后继递减**移出循环**，只减 `node_id`（= 本层最后一个就绪节点）
        ("            for nid in ready:\n"
         "                for succ in self._get_successors(nid):\n"
         "                    in_degree[succ] -= 1",
         "            for succ in self._get_successors(node_id):\n"
         "                in_degree[succ] -= 1"),
    ])


MUTANTS: Dict[str, Callable[[], None]] = {
    "M1_replay_名字对不上": _m1_replay_名字对不上,
    "M2_scheduler_异常不当失败": _m2_scheduler_异常不当失败,
    "M3_scheduler_set节点不可哈希": _m3_scheduler_set节点不可哈希,
    "M4_scheduler_只减最后一个后继": _m4_scheduler_只减最后一个后继,
}


def pytest_configure(config) -> None:                    # noqa: D401
    """pytest 插件钩子：按环境变量施加变异。"""
    name = os.environ.get("REPLAY_MUTANT", "").strip()
    if not name:
        return
    fn = MUTANTS.get(name)
    if fn is None:
        raise pytest.UsageError(
            "未知的变异名 %r（可选：%s）" % (name, "、".join(sorted(MUTANTS))))
    fn()
