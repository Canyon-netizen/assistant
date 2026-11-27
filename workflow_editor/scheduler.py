"""并行调度器 - 支持并行执行工作流节点。

基于 DAG 的拓扑排序实现并行调度。
"""
from __future__ import annotations

import asyncio
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Set

from workflow_editor.definition import Workflow, Node, Edge


@dataclass
class Task:
    """执行任务。"""
    node_id: str
    node: Node
    inputs: Dict[str, Any] = field(default_factory=dict)
    outputs: Optional[Any] = None
    status: str = "pending"  # pending, running, completed, failed
    error: Optional[str] = None


class ParallelScheduler:
    """基于 DAG 的并行调度器。"""

    def __init__(self, workflow: Workflow, executor: Optional[Callable] = None):
        self.workflow = workflow
        self.executor = executor or self._default_executor
        self.tasks: Dict[str, Task] = {}
        self._build_task_graph()

    def _build_task_graph(self) -> None:
        """构建任务依赖图。"""
        for node in self.workflow.nodes:
            self.tasks[node.id] = Task(node_id=node.id, node=node)

    def _get_dependencies(self, node_id: str) -> List[str]:
        """获取节点的前置依赖节点列表。"""
        deps = []
        for edge in self.workflow.edges:
            if edge.to.node == node_id:
                deps.append(edge.from_.node)
        return deps

    def _get_successors(self, node_id: str) -> List[str]:
        """获取节点的后继节点列表。"""
        succs = []
        for edge in self.workflow.edges:
            if edge.from_.node == node_id:
                succs.append(edge.to.node)
        return succs

    def _topological_sort(self) -> List[List[str]]:
        """拓扑排序，返回按层级分组的节点列表。"""
        in_degree = defaultdict(int)
        for node in self.workflow.nodes:
            in_degree[node.id] = 0

        for edge in self.workflow.edges:
            in_degree[edge.to.node] += 1

        levels: List[List[str]] = []
        # ⚠⚠⚠ 原来这里是 `remaining = set(self.workflow.nodes)`
        # ⇒ `Node` 是 **pydantic BaseModel** ⇒ pydantic v2 给了它 `__eq__`
        #   ⇒ 连带 `__hash__ = None` ⇒ **不可哈希**
        # ⇒ ⇒ `set(...)` 直接 `TypeError: unhashable type: 'Node'`
        # ⇒ ⇒ 🔴 **只要工作流里有节点，调度器就跑不起来** ——
        #   一执行就崩 ⇒ ⇒ 整条执行路径**从来没有跑通过**。
        # ⚖ 改成按 **节点 id** 集合做拓扑（层里要的是 id，本来也不需要对象）。
        remaining = {node.id for node in self.workflow.nodes}

        while remaining:
            # 找出入度为 0 的节点
            # ⚖⚠ **必须排序**：`remaining` 是 `set` ⇒ 迭代顺序**取决于哈希种子**
            #   ⇒ 同一份工作流，**两次运行里同层的节点顺序可能不同**
            #   ⇒ ⇒ 同层并行执行的先后不定 ⇒ 行为不确定（实测：判据因此 flaky）。
            #   ⇒ 排序后层内顺序稳定 ⇒ 可复现。
            ready = sorted(nid for nid in remaining if in_degree[nid] == 0)
            if not ready:
                raise ValueError("工作流存在环，无法执行")
            levels.append(ready)
            for nid in ready:
                remaining.discard(nid)
            # ⚠⚠⚠ 原来这里是 `for succ in self._get_successors(node_id)`
            #   —— 而 `node_id` 是**上面那个 for 循环漏出来的变量**，
            #   值是 `ready` 的**最后一个** ⇒ ⇒ 一层里有多个就绪节点时，
            #   **只有最后一个**的后继被减入度
            # ⇒ ⇒ 任何带**汇合节点**的合法 DAG（菱形 n1→n2,n3→n4）
            #   都会被判成「工作流存在环」⇒ ⇒ **合法工作流被误报成环**。
            # ⚖ 改成对**每个**就绪节点都减它的后继。
            for nid in ready:
                for succ in self._get_successors(nid):
                    in_degree[succ] -= 1

        return levels

    async def run(self, context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """运行工作流，返回所有节点的输出。"""
        context = context or {}
        levels = self._topological_sort()

        results: Dict[str, Any] = {}

        for level in levels:
            # 并行执行同一层级的节点
            tasks = []
            for node_id in level:
                task = self.tasks[node_id]
                # 收集输入
                deps = self._get_dependencies(node_id)
                inputs = {dep_id: results.get(dep_id) for dep_id in deps}
                task.inputs = inputs

                # 创建协程任务
                async def run_node(t: Task = task):
                    try:
                        t.status = "running"
                        t.outputs = await self.executor(t.node, t.inputs, context)
                        t.status = "completed"
                        return t.outputs
                    except Exception as e:
                        t.status = "failed"
                        t.error = str(e)
                        raise

                tasks.append(run_node())

            # 等待所有同级节点完成
            level_results = await asyncio.gather(*tasks, return_exceptions=True)

            for i, node_id in enumerate(level):
                # ⚠⚠⚠ **这一行原来漏了「异常结果」这一种**。
                #
                # `gather(..., return_exceptions=True)` 的语义是：
                # **节点抛的异常被当成结果收回来**，不会往上抛。
                # ⇒ 原来这里无条件 `results[node_id] = level_results[i]`
                # ⇒ ⇒ 节点崩了，那个 **Exception 对象**被塞进了 `results`
                # ⇒ ⇒ 回到 `WorkflowExecutor.execute`：
                #       if isinstance(result, dict) and "error" in result
                #     —— Exception **不是 dict** ⇒ 进不了 `node_errors`
                # ⇒ ⇒ `node_errors` 为空 ⇒ **整条工作流报 COMPLETED**
                # ⇒ ⇒ 🔴🔴 **一个节点崩了，工作流说「成功」**。
                #
                # ⚗ 这正是「假绿灯」：它不是"报错了没人看"，
                #   而是**根本没报错** —— 崩溃被包装成了成功。
                # ⚗ 而 `execute()` 期待的形状**本来就是** `{"error": ...}`
                #   （`isinstance(result, dict) and "error" in result`）
                #   ⇒ ⇒ 下面这个 `except` 分支**造的就是那个形状**，
                #     可它**根本走不到**（`gather` 配了 `return_exceptions=True`
                #     ⇒ 不会抛）⇒ ⇒ 契约在，实现漏了一步。
                #   ⇒ 现在补上：异常 ⇒ 造出那个形状。
                r = level_results[i]
                if isinstance(r, Exception):
                    results[node_id] = {"error": str(r)}
                else:
                    results[node_id] = r

        return results

    async def _default_executor(self, node: Node, inputs: Dict[str, Any],
                                context: Dict[str, Any]) -> Any:
        """默认执行器，仅模拟执行。"""
        await asyncio.sleep(0.01)  # 模拟异步执行
        return {"node_id": node.id, "type": node.type, "inputs": inputs}

    def get_status(self) -> Dict[str, str]:
        """获取所有任务的状态。"""
        return {tid: t.status for tid, t in self.tasks.items()}

    def get_results(self) -> Dict[str, Any]:
        """获取所有任务的输出。"""
        return {tid: t.outputs for tid, t in self.tasks.items() if t.outputs is not None}
