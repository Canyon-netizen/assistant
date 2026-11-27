"""workflows.branching — 条件分支 (C-062-1)。"""
from __future__ import annotations

import re
from dataclasses import dataclass
# ⚠ 2026-10-02 补 `List`。原来只 import 了
#   `Any, Awaitable, Callable, Dict, Optional, Union`，
#   而下面两处**真的用到了 `List`**：
#     第 97 行  self._branches: List[tuple] = []
#     第 128 行 def evaluate(..., candidate_steps: List[str]) -> ...
#   它一直没炸**只是因为**文件头有 `from __future__ import annotations` ——
#   那让所有注解都变成不求值的字符串。
#
#   实测：把那行 future import 换成 `pass` 再 exec，整个模块在
#   `ConditionalNode` 定义处就炸：
#     File "branching.py", line 128, in <module>
#     NameError: name 'List' is not defined
#
#   也就是说这个模块**只靠 future import 才活着**。任何让它变成真注解的
#   改动（去掉 future import 让类型检查器看见真类型、
#   `typing.get_type_hints()`、文档生成工具）都会当场炸。
#   `Awaitable` / `Callable` 则相反：import 了但全文没用到，一并去掉。
from typing import Any, Dict, List, Optional, Union


@dataclass
class BranchCondition:
    """分支条件,支持简单表达式:steps.X.status == 'ok' / steps.X.score > 0.5."""
    expression: str
    description: str = ""

    def evaluate(self, context: Dict[str, Any]) -> bool:
        """安全评估表达式(白名单访问 context)。"""
        # 简单安全解析:仅允许 steps.X.attr / param.X / 常量 / ==/>/</and/or/not
        expr = self.expression.strip()
        try:
            return _safe_eval(expr, context)
        except (TypeError, ValueError):
            return False


def _safe_eval(expr: str, context: Dict[str, Any]) -> bool:
    """极简安全求值(避免 eval 风险)。"""
    # 支持:expr1 == expr2, expr1 > expr2, expr1 < expr2, expr1 != expr2
    # 左侧值、运算符、右侧值
    m = re.match(r"^(.+?)\s*(==|!=|>=|<=|>|<)\s*(.+)$", expr)
    if not m:
        return False
    left_raw, op, right_raw = m.group(1).strip(), m.group(2), m.group(3).strip()
    left = _resolve_path(left_raw, context)
    right = _resolve_literal_or_path(right_raw, context)

    if op == "==":
        return left == right
    if op == "!=":
        return left != right
    if op == ">":
        return left > right
    if op == "<":
        return left < right
    if op == ">=":
        return left >= right
    if op == "<=":
        return left <= right
    return False


def _resolve_path(path: str, context: Dict[str, Any]) -> Any:
    parts = path.split(".")
    cur: Any = context
    for p in parts:
        if isinstance(cur, dict) and p in cur:
            cur = cur[p]
        else:
            return None
    return cur


def _resolve_literal_or_path(raw: str, context: Dict[str, Any]) -> Any:
    # 字符串字面量
    if (raw.startswith("'") and raw.endswith("'")) or (
        raw.startswith('"') and raw.endswith('"')
    ):
        return raw[1:-1]
    # 数字
    try:
        if "." in raw:
            return float(raw)
        return int(raw)
    except ValueError:
        pass
    # bool
    if raw == "true":
        return True
    if raw == "false":
        return False
    if raw == "null" or raw == "None":
        return None
    # 路径
    return _resolve_path(raw, context)


class BranchRouter:
    """条件分支路由器。

    用法:
        router = BranchRouter()
        router.add_branch("success", BranchCondition("steps.search.status == 'ok'"))
        router.add_branch("failure", BranchCondition("steps.search.status == 'failed'"))
        chosen = router.route({"steps": {"search": {"status": "ok"}}})
    """

    def __init__(self, default: Optional[str] = None) -> None:
        self._branches: List[tuple] = []  # [(name, BranchCondition)]
        self._default = default

    def add_branch(self, name: str, condition: Union[BranchCondition, str]) -> "BranchRouter":
        if isinstance(condition, str):
            condition = BranchCondition(condition)
        self._branches.append((name, condition))
        return self

    def route(self, context: Dict[str, Any]) -> Optional[str]:
        """按优先级选第一个匹配的分支;都不匹配则返回 default。"""
        for name, cond in self._branches:
            if cond.evaluate(context):
                return name
        return self._default

    def list_branches(self) -> Dict[str, str]:
        return {name: cond.expression for name, cond in self._branches}


class ConditionalNode:
    """条件节点:type=conditional 时使用。

    用法:
        node = ConditionalNode(BranchRouter())
        next_step_id = node.evaluate(context, ["fallback_step", "main_step"])
    """

    def __init__(self, router: BranchRouter) -> None:
        self.router = router

    def evaluate(self, context: Dict[str, Any], candidate_steps: List[str]) -> Optional[str]:
        chosen = self.router.route(context)
        if chosen and chosen in candidate_steps:
            return chosen
        return None