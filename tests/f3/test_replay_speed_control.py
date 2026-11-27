"""慢速重放与节点崩溃的判据。

## 这一份在守什么

两条**曾经整条是坏的**、而且**从来没人跑过**的路径：

1. **`ReplayEngine.replay(speed != 1.0)`** —— 界面上的 0.5x / 2x 倍速重放。
   源码里上面存的是 `original_execute`、下面用的是 `original_executor`
   ⇒ 两个名字**对不上** ⇒ 闭包里那个名字根本没绑定 ⇒
   **一调到非 1 倍速就 NameError**。
   ⇒ 而 `workflow_editor/` **整个目录没有任何判据**（实测：`ReplayEngine`
     在 `tests/` 下零命中）⇒ ⇒ 这条路径**坏了没人知道**。

2. **`ParallelScheduler` 里节点抛异常** —— `gather(..., return_exceptions=True)`
   把节点异常**当结果收回来**，而 `WorkflowExecutor.execute` 只认
   `isinstance(result, dict) and "error" in result`
   ⇒ Exception 对象**不是 dict** ⇒ 进不了 `node_errors`
   ⇒ ⇒ **节点崩了，整条工作流仍报 COMPLETED**。
   ⇒ 这正是第 1 条那个 NameError 能**藏这么久**的原因：
   **崩溃被包装成了成功**。

⚖⚠ **为什么第 1 条不能只断言 `status`**
  —— `status == COMPLETED` 在**修 scheduler 之前**对崩溃的节点**照样成立**
  ⇒ 只断言 status ⇒ 判据是**空的**（恰好被它要守的那个 bug 掩护）。
  ⇒ 所以下面**同时**断言 `node_results` 的**内容**：
  每个节点的结果必须是**那个节点自己的产出**，
  不能是 Exception、不能是 `{"error": ...}`。

⚖⚠ **为什么用同步测试 + `asyncio.run()`**
  —— 本仓没装 pytest-asyncio（见 `tests/e1/test_paper_scope_qa.py` 的同款注释）。
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from workflow_editor.definition import Edge, Node, Port, Workflow  # noqa: E402
from workflow_editor.executor import ExecutionStatus  # noqa: E402
from workflow_editor.history import HistoryEntry  # noqa: E402
from workflow_editor.replay import ReplayEngine  # noqa: E402


class _StubHistory:
    """只提供 `load` —— 重放只用到这一条。

    ⚗ **不用真的 `ExecutionHistory`**：它会往
    `data/workflow_history/` 里写文件 ⇒ 判据不该在仓库里留痕迹。
    """

    def __init__(self, entry: HistoryEntry) -> None:
        self._entry = entry

    def load(self, execution_id: str):
        return self._entry


def _两个节点的流程() -> Workflow:
    """两个**互不依赖**的节点（同层 ⇒ 并行 ⇒ 一次两个 sleep）。"""
    return Workflow(
        id="wf_replay_probe",
        name="重放判据",
        nodes=[Node(id="n1", type="trigger"), Node(id="n2", type="end")],
    )


def _历史(node_results: dict) -> HistoryEntry:
    return HistoryEntry(
        execution_id="exec_probe",
        workflow_id="wf_replay_probe",
        workflow_name="重放判据",
        status="completed",
        start_time=0.0,
        node_results=node_results,
        context={"seed": 1},
    )


def _记每步延时(monkeypatch):
    """把 `asyncio.sleep` 换成「记下延时但不真等」的版本。

    ⚗ 换的是**模块属性** ⇒ `workflow_editor.replay` 与
    `workflow_editor.scheduler` 里那两处 `asyncio.sleep(...)`
    都在**调用时**查属性 ⇒ 都会被记到。
    ⇒ 用它来分辨「慢速执行器装上了没有」：
      · 装上了 ⇒ 每步延时是 `0.01 / speed`
      · 没装 ⇒ 每步延时是默认执行器自己的 `0.01`
    ⇒ 两者在 `speed != 1` 时**不是同一个数** ⇒ 可判别。
    """
    记 = []
    真睡 = asyncio.sleep

    async def 假睡(秒, *args, **kwargs):
        记.append(秒)
        return await 真睡(0)

    monkeypatch.setattr(asyncio, "sleep", 假睡)
    return 记


# ── 1. 慢速重放走到真执行器时不许崩 ──────────────────────────────


def test_慢速重放走到真执行器时不崩(monkeypatch):
    """⚖⚠ **核心判据**：历史里**没有**该节点的结果
    ⇒ 慢速执行器必须落到 `await original_execute(node, inputs, ctx)`
    ⇒ ⇒ 那一步曾经是 `original_executor`（**未绑定**）⇒ NameError。

    ⚖ 为什么**不能**只断言 `status`：
      节点异常会被 `gather(return_exceptions=True)` 收成结果，
      而旧 `execute()` 只认 dict 里的 `"error"` ⇒
      ⇒ Exception 对象落进 `node_results` ⇒ **status 照样 COMPLETED**
      ⇒ ⇒ 只断言 status ⇒ 这条判据是空的。
    ⇒ 所以这里断言**结果的内容**：每个节点都得有自己那份产出。
    """
    _记每步延时(monkeypatch)
    engine = ReplayEngine(history=_StubHistory(_历史({})))
    ctx = asyncio.run(engine.replay("exec_probe", _两个节点的流程(), speed=2.0))

    assert ctx.status == ExecutionStatus.COMPLETED, (
        "非 1 倍速重放报了 %s —— 慢速执行器那条路是坏的：%r"
        % (ctx.status, ctx.node_errors))
    assert ctx.node_errors == {}, "重放报了节点错误：%r" % (ctx.node_errors,)

    for nid, 结果 in ctx.node_results.items():
        assert not isinstance(结果, Exception), (
            "节点 %s 的结果是个异常对象 ⇒ 崩溃被当成了成功：%r" % (nid, 结果))
        assert isinstance(结果, dict), "节点 %s 的结果不是 dict：%r" % (nid, 结果)
        assert "error" not in 结果, "节点 %s 其实是失败的：%r" % (nid, 结果)
        assert 结果.get("node_id") == nid, (
            "节点 %s 的结果是别的节点的产出 ⇒ 串位了：%r" % (nid, 结果))


def test_慢速重放用的是历史里那份结果():
    """历史里**有**该节点的结果 ⇒ 慢速执行器直接返回它，不该去跑真执行器。

    ⚖ 这一条和上一条是**同一段代码的两条分支** ——
    上一条打的是「回落到真执行器」那条，本条打的是「命中历史」那条。
    ⇒ 两条都要有，否则改坏其中一条，另一条照样绿。
    """
    历史值 = {"node_id": "n1", "type": "start", "inputs": {}, "from_history": True}
    engine = ReplayEngine(history=_StubHistory(_历史({"n1": 历史值})))
    ctx = asyncio.run(engine.replay("exec_probe", _两个节点的流程(), speed=2.0))

    assert ctx.status == ExecutionStatus.COMPLETED, ctx.status
    assert ctx.node_errors == {}, ctx.node_errors
    assert ctx.node_results.get("n1") == 历史值, (
        "重放没有用历史里那份结果：%r" % (ctx.node_results.get("n1"),))


def test_倍速真的换了每步的延时(monkeypatch):
    """⚖ 慢速执行器**确实装上了**吗？

    ⚖ 为什么不能只看「跑通了」：`speed == 1.0` 时**根本不装**慢速执行器
    （走默认执行器，每步延时 `0.01`）⇒ ⇒ 「跑通了」不能证明倍速生效。
    ⇒ 这里把 `asyncio.sleep` 换掉，**记下每一步的延时**。

    ⚖⚠ 记到的是**两次** sleep，不是一次：
      慢速执行器是**包住**默认执行器的 ⇒
      ① 它自己 `sleep(0.01 / speed)`（**这才是倍速带来的那一段**）
      ② 然后 `await original_execute(...)` ⇒ 默认执行器**自己**还 `sleep(0.01)`
    ⇒ 所以 `speed=2.0` 时应当记到 `[0.005, 0.01, 0.005, 0.01]`（两个节点并行）。
    ⇒ 判别式：**`0.005` 在不在** —— 在 ⇒ 慢速执行器装上了；
      不在 ⇒ 根本没装（倍速没生效）。
    """
    记 = _记每步延时(monkeypatch)
    engine = ReplayEngine(history=_StubHistory(_历史({})))
    asyncio.run(engine.replay("exec_probe", _两个节点的流程(), speed=2.0))

    assert 记, "一次 sleep 都没记到 ⇒ 这条判据量不到东西（恒绿 ≠ 绿）"
    assert any(abs(d - 0.005) < 1e-9 for d in 记), (
        "2 倍速应当多出一段 0.01/2.0=0.005 的延时，实际记到：%r" % (记,))
    assert not any(abs(d - 0.02) < 1e-9 for d in 记), (
        "延时算错了（0.01/speed 应当是 0.005）：%r" % (记,))

    记.clear()
    engine2 = ReplayEngine(history=_StubHistory(_历史({})))
    asyncio.run(engine2.replay("exec_probe", _两个节点的流程(), speed=1.0))
    assert 记, "一次 sleep 都没记到 ⇒ 这条判据量不到东西（恒绿 ≠ 绿）"
    assert not any(abs(d - 0.005) < 1e-9 for d in 记), (
        "1 倍速不该有 0.005 那段延时 ⇒ 慢速执行器被装上了：%r" % (记,))
    assert any(abs(d - 0.01) < 1e-9 for d in 记), (
        "1 倍速应当走默认执行器自己的 0.01，实际记到：%r" % (记,))


# ── 2. 菱形工作流（合法的 DAG）不许被误判成环 ──────────────────────


def _菱形流程() -> Workflow:
    """n1 → n2、n1 → n3、n2 → n4、n3 → n4。

    ⚖ 这是**合法**的 DAG（没有一个节点能回到自己）。
    ⚖ 之所以专门造它：汇合点 `n4` 有**两个**入边 ⇒ 它的入度要被减**两次**。
    """
    return Workflow(
        id="wf_diamond",
        name="菱形判据",
        nodes=[
            Node(id="n1", type="trigger"),
            Node(id="n2", type="skill"),
            Node(id="n3", type="skill"),
            Node(id="n4", type="end"),
        ],
        edges=[
            Edge(id="e1", from_=Port(node="n1", port="out0"), to=Port(node="n2", port="in0")),
            Edge(id="e2", from_=Port(node="n1", port="out0"), to=Port(node="n3", port="in0")),
            Edge(id="e3", from_=Port(node="n2", port="out0"), to=Port(node="n4", port="in0")),
            Edge(id="e4", from_=Port(node="n3", port="out0"), to=Port(node="n4", port="in0")),
        ],
    )


def test_菱形工作流不许被误判成环():
    """🔴 合法 DAG 被判成「工作流存在环」⇒ 用户的流程**根本跑不起来**。

    ⚖⚠ 原来 `_topological_sort` 里减入度时用的是
    `self._get_successors(node_id)` —— 而 `node_id` 是**上一个 for 循环
    漏出来的变量**，值是「本层最后一个就绪节点」
    ⇒ ⇒ 一层里有多个就绪节点时，**只有最后一个**的后继被减入度
    ⇒ ⇒ 汇合点 `n4` 的入度（2）只被减了 1 ⇒ 永远不为 0
    ⇒ ⇒ 下一层找不到就绪节点 ⇒ **抛「工作流存在环，无法执行」**。

    ⚖ 这条判据断言**两件事**：
      ① 拓扑分层**逐层正确**（菱形必须是 1 / 2 / 1 三层）；
      ② 公开路径 `scheduler.run()` **不抛异常**、四个节点都跑到了。
    ⇒ 只断言①的话，调度器整体崩掉（另一个 bug）时它照样绿；
      只断言②的话，分层错了但没崩时它照样绿。
    """
    from workflow_editor.scheduler import ParallelScheduler

    sch = ParallelScheduler(_菱形流程())
    层 = sch._topological_sort()
    # ⚖ 比**每层的集合**而不是层的顺序：`ready` 曾经直接由 `set` 迭代得出
    #   ⇒ 顺序取决于哈希种子 ⇒ 同层顺序会变 ⇒ 判据会 flaky
    #   （实测踩过：子进程里哈希种子不同 ⇒ 断言红了）。
    #   ⇒ 产品侧已改成排序（顺序确定），但判据**不依赖**那个顺序。
    assert [sorted(一层) for 一层 in 层] == [["n1"], ["n2", "n3"], ["n4"]], (
        "菱形 DAG 的分层不对（汇合点 n4 应当单独成层）：%r" % (层,))

    结果 = asyncio.run(sch.run({"seed": 1}))
    assert set(结果) == {"n1", "n2", "n3", "n4"}, (
        "菱形工作流没有把四个节点都跑到：%r" % (结果,))
    for nid, 值 in 结果.items():
        assert isinstance(值, dict) and "error" not in 值, (
            "节点 %s 失败了：%r" % (nid, 值))



# ── 3. 节点崩了不许报成功 ────────────────────────────────────────


def test_节点崩了工作流不许报成功():
    """🔴🔴 **假绿灯**：节点抛异常 ⇒ 工作流**不许**报 COMPLETED。

    ⚖ 这条守着 `ParallelScheduler.run` 那个漏掉的分叉：
      `gather(..., return_exceptions=True)` 把异常**收成结果**，
      而 `execute()` 只认 `isinstance(result, dict) and "error" in result`
      ⇒ Exception 对象**不是 dict** ⇒ 进不了 `node_errors`
      ⇒ ⇒ `node_errors` 空 ⇒ **status = COMPLETED**。
    ⇒ 一个崩掉的节点 ⇒ 界面显示「工作流成功」。

    ⚖ 断言**两件事**：状态是 FAILED **且** 错误信息**在 node_errors 里**
      —— 只断言状态不够（万一有人把失败也报成 COMPLETED 之外的别的），
      只断言错误也不够（错误可能落在别处而状态仍是成功）。
    """
    from workflow_editor.executor import WorkflowExecutor

    def _炸(node, inputs, ctx):
        raise RuntimeError("节点故意炸了")

    wf = _两个节点的流程()
    ex = WorkflowExecutor(wf)
    # ⚖ 为什么要直接改 `scheduler.executor`：
    #   `WorkflowExecutor(node_handlers={...})` 那个参数**在 `execute()` 里
    #   从来不被读**（只有另一个公开方法 `execute_node` 读它，
    #   而 `execute()` 不调 `execute_node`）⇒ 传了也不会生效。
    #   ⇒ 要让**调度器里的节点**炸掉，只能换调度器的执行器。
    #   （那条「参数收下了却没用」本身是另一笔账，不在本判据范围内。）
    ex.scheduler.executor = _炸
    ctx = asyncio.run(ex.execute({"seed": 1}, execution_id="exec_boom"))

    assert ctx.status == ExecutionStatus.FAILED, (
        "两个节点都炸了，工作流却报 %s ⇒ 崩溃被包装成了成功" % (ctx.status,))
    assert ctx.node_errors, "失败了却没有 node_errors ⇒ 失败没被记下来"
    assert any("节点故意炸了" in v for v in ctx.node_errors.values()), (
        "node_errors 里没有真实原因：%r" % (ctx.node_errors,))
    for nid, 结果 in ctx.node_results.items():
        assert not isinstance(结果, Exception), (
            "节点 %s 的结果是个异常对象 ⇒ 它本该进 node_errors：%r" % (nid, 结果))
