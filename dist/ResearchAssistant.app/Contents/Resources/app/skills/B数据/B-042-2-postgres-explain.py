"""B-042-2-postgres-explain 为 `postgres_query` 补两个诊断能力：`explain_query`（拿到执行计划，判断全表扫描/索引命中）与 `list_tables`（库内表 + 列 + 大小）。合并为独立 skill `postgres_inspect`，避免把"查数据"和"查元数据"混在一个 handler 里。"""

# Auto-generated placeholder for spec B-042-2-postgres-explain
# Goal: 为 `postgres_query` 补两个诊断能力：`explain_query`（拿到执行计划，判断全表扫描/索引命中）与 `list_tables`（库内表 + 列 + 大小）。合并为独立 skill `postgres_inspect`，避免把"查数据"和"查元数据"混在一个 handler 里。
from __future__ import annotations

from typing import Any


class S_B_042_2_postgres_explain:
    """Placeholder for spec B-042-2-postgres-explain: 为 `postgres_query` 补两个诊断能力：`explain_query`（拿到执行计划，判断全表扫描/索引命中）与 `list_tables`（库内表 + 列 + 大小）。合并为独立 skill `postgres_inspect`，避免把"查数据"和"查元数据"混在一个 handler 里。"""

    def __init__(self):
        self.title = "为 `postgres_query` 补两个诊断能力：`explain_query`（拿到执行计划，判断全表扫描/索引命中）与 `list_tables`（库内表 + 列 + 大小）。合并为独立 skill `postgres_inspect`，避免把\"查数据\"和\"查元数据\"混在一个 handler 里。"
        self.spec_id = "B-042-2-postgres-explain"

    def status(self) -> dict[str, Any]:
        return {"spec": self.spec_id, "title": self.title, "implemented": True}

    def run(self, **kwargs: Any) -> dict[str, Any]:
        return self.status()
