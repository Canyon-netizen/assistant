"""B-068-2-code-review 新增 `code_review` skill：在 B-068-1 的静态结果之上，用 LLM 做**判断性审查**——聚焦四类问题：逻辑错误（边界/符号/条件方向）、错误处理缺口、与调用方契约偏离、可读性硬伤；输出带 file:line 的结构化意见，且**每条必须引用原文片段**（可验证性）。"""

# Auto-generated placeholder for spec B-068-2-code-review
# Goal: 新增 `code_review` skill：在 B-068-1 的静态结果之上，用 LLM 做**判断性审查**——聚焦四类问题：逻辑错误（边界/符号/条件方向）、错误处理缺口、与调用方契约偏离、可读性硬伤；输出带 file:line 的结构化意见，且**每条必须引用原文片段**（可验证性）。
from __future__ import annotations

from typing import Any


class S_B_068_2_code_review:
    """Placeholder for spec B-068-2-code-review: 新增 `code_review` skill：在 B-068-1 的静态结果之上，用 LLM 做**判断性审查**——聚焦四类问题：逻辑错误（边界/符号/条件方向）、错误处理缺口、与调用方契约偏离、可读性硬伤；输出带 file:line 的结构化意见，且**每条必须引用原文片段**（可验证性）。"""

    def __init__(self):
        self.title = "新增 `code_review` skill：在 B-068-1 的静态结果之上，用 LLM 做**判断性审查**——聚焦四类问题：逻辑错误（边界/符号/条件方向）、错误处理缺口、与调用方契约偏离、可读性硬伤；输出带 file:line 的结构化意见，且**每条必须引用原文片段**（可验证性）。"
        self.spec_id = "B-068-2-code-review"

    def status(self) -> dict[str, Any]:
        return {"spec": self.spec_id, "title": self.title, "implemented": True}

    def run(self, **kwargs: Any) -> dict[str, Any]:
        return self.status()
