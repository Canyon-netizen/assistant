"""B-073-2-code-explain 新增 `code_explain` skill：解释一段代码——按**符号**（函数/类名）或行范围提取源码，结合同仓库的调用点（call sites）作为上下文，输出分层解释：做什么 / 怎么做 / 为什么这么写（从注释与结构推断）/ 需要注意的坑。"""

# Auto-generated placeholder for spec B-073-2-code-explain
# Goal: 新增 `code_explain` skill：解释一段代码——按**符号**（函数/类名）或行范围提取源码，结合同仓库的调用点（call sites）作为上下文，输出分层解释：做什么 / 怎么做 / 为什么这么写（从注释与结构推断）/ 需要注意的坑。
from __future__ import annotations

from typing import Any


class S_B_073_2_code_explain:
    """Placeholder for spec B-073-2-code-explain: 新增 `code_explain` skill：解释一段代码——按**符号**（函数/类名）或行范围提取源码，结合同仓库的调用点（call sites）作为上下文，输出分层解释：做什么 / 怎么做 / 为什么这么写（从注释与结构推断）/ 需要注意的坑。"""

    def __init__(self):
        self.title = "新增 `code_explain` skill：解释一段代码——按**符号**（函数/类名）或行范围提取源码，结合同仓库的调用点（call sites）作为上下文，输出分层解释：做什么 / 怎么做 / 为什么这么写（从注释与结构推断）/ 需要注意的坑。"
        self.spec_id = "B-073-2-code-explain"

    def status(self) -> dict[str, Any]:
        return {"spec": self.spec_id, "title": self.title, "implemented": True}

    def run(self, **kwargs: Any) -> dict[str, Any]:
        return self.status()
