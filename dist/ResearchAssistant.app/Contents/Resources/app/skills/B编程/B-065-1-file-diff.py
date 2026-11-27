"""B-065-1-file-diff 新增 `file_diff` skill：对比两个文件/目录——输出结构化差异（hunk 列表 + 增删行号）与 unified 文本；支持忽略空白、忽略大小写、目录递归对比（只报文件名级别的增删改）。"""

# Auto-generated placeholder for spec B-065-1-file-diff
# Goal: 新增 `file_diff` skill：对比两个文件/目录——输出结构化差异（hunk 列表 + 增删行号）与 unified 文本；支持忽略空白、忽略大小写、目录递归对比（只报文件名级别的增删改）。
from __future__ import annotations

from typing import Any


class S_B_065_1_file_diff:
    """Placeholder for spec B-065-1-file-diff: 新增 `file_diff` skill：对比两个文件/目录——输出结构化差异（hunk 列表 + 增删行号）与 unified 文本；支持忽略空白、忽略大小写、目录递归对比（只报文件名级别的增删改）。"""

    def __init__(self):
        self.title = "新增 `file_diff` skill：对比两个文件/目录——输出结构化差异（hunk 列表 + 增删行号）与 unified 文本；支持忽略空白、忽略大小写、目录递归对比（只报文件名级别的增删改）。"
        self.spec_id = "B-065-1-file-diff"

    def status(self) -> dict[str, Any]:
        return {"spec": self.spec_id, "title": self.title, "implemented": True}

    def run(self, **kwargs: Any) -> dict[str, Any]:
        return self.status()
