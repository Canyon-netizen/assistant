"""workflows.parser — YAML 工作流解析器 (C-061-1)。"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Union

import yaml

from workflows.schema import NodeDefinition, WorkflowSpec, validate_workflow, WorkflowValidationError


class WorkflowParser:
    """YAML 工作流解析器。"""

    def parse(self, source: Union[str, Path]) -> WorkflowSpec:
        """从字符串或文件路径解析。"""
        if isinstance(source, Path) or (
            isinstance(source, str) and "\n" not in source and Path(source).exists()
        ):
            content = Path(source).read_text(encoding="utf-8")
        else:
            content = str(source)
        data = yaml.safe_load(content)
        if not isinstance(data, dict):
            raise ValueError("YAML root must be a mapping")
        return self.parse_dict(data)

    def parse_dict(self, data: Dict[str, Any]) -> WorkflowSpec:
        """从 dict 解析(便于测试)。"""
        spec = WorkflowSpec(
            version=str(data.get("version", "1.0")),
            name=data.get("name", ""),
            description=data.get("description", ""),
            params=data.get("params") or {},
        )
        for raw_node in data.get("nodes") or data.get("steps") or []:
            spec.nodes.append(self._parse_node(raw_node))

        errors = validate_workflow(spec)
        if errors:
            raise WorkflowValidationError("; ".join(errors))
        return spec

    @staticmethod
    def _parse_node(raw: Dict[str, Any]) -> NodeDefinition:
        # `condition` 在这里**照常解析保留**（`to_dict()` 也会写回去）。
        #
        # ⚠ 2026-10-02 记一笔差点走错的路：我第一版把拒绝放在**加载期**，
        #   理由是「`condition` 是结构字段，不成立时整个定义无效」。
        #   实测那条既有用例 `test_parse_dict_node_condition` 直接变红 ——
        #   它断言 condition 被解析保留。**那条测试是对的、我的方案偏了**：
        #   本仓对 `on_error: retry:N` / `fallback:<id>` 的既定范式是
        #   **解析期接受、运行期响亮失败**（见 engine.py 里 on_error 未实现
        #   策略那段，2026-10-01 定的），不是加载期拒绝。
        #   照那个范式走，条件为假的失败点在引擎里，parser 能力不变，
        #   既有用例也继续有意义。
        #
        # 拒绝的实现在 `workflows/engine.py::run_workflow`，不在这里。
        return NodeDefinition(
            id=raw["id"],
            type=raw.get("type", "skill" if "skill" in raw else (
                "prompt" if "prompt" in raw else "human"
            )),
            name=raw.get("name", ""),
            skill=raw.get("skill"),
            prompt=raw.get("prompt"),
            params=raw.get("params") or {},
            depends_on=raw.get("depends_on") or [],
            on_error=raw.get("on_error", "fail"),
            condition=raw.get("condition"),
            # ⚠ 必须显式读出来：上面那串 `raw.get(...)` 是一个**固定键集**，
            #   名单外的键**静默丢弃**（实测 2026-10-03）。若不补这一行，
            #   `accept` 块在 WorkflowParser 路径下会凭空消失 ——
            #   而「YAML 里写了验收、实际没验」正是本功能要根治的那族病。
            accept=raw.get("accept"),
        )