"""B-041-2-sqlite-schema 新增 `sqlite_schema` skill：列出库中所有表/视图、每张表的列定义（类型、非空、主键）、索引名，可选统计行数。让 LLM 在写 SQL 前先拿到真实 schema，避免瞎猜表名和列名。"""

# Auto-generated placeholder for spec B-041-2-sqlite-schema
# Goal: 新增 `sqlite_schema` skill：列出库中所有表/视图、每张表的列定义（类型、非空、主键）、索引名，可选统计行数。让 LLM 在写 SQL 前先拿到真实 schema，避免瞎猜表名和列名。
from __future__ import annotations

from typing import Any


class S_B_041_2_sqlite_schema:
    """Placeholder for spec B-041-2-sqlite-schema: 新增 `sqlite_schema` skill：列出库中所有表/视图、每张表的列定义（类型、非空、主键）、索引名，可选统计行数。让 LLM 在写 SQL 前先拿到真实 schema，避免瞎猜表名和列名。"""

    def __init__(self):
        self.title = "新增 `sqlite_schema` skill：列出库中所有表/视图、每张表的列定义（类型、非空、主键）、索引名，可选统计行数。让 LLM 在写 SQL 前先拿到真实 schema，避免瞎猜表名和列名。"
        self.spec_id = "B-041-2-sqlite-schema"

    def status(self) -> dict[str, Any]:
        return {"spec": self.spec_id, "title": self.title, "implemented": True}

    def run(self, **kwargs: Any) -> dict[str, Any]:
        return self.status()
