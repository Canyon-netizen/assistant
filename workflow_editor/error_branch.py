"""工作流错误分支。

支持错误处理分支的 UI 和执行。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from workflow_editor.definition import Edge, Node, Port


class ErrorBranchManager:
    """错误分支管理器。"""

    def __init__(self):
        self._error_branches: Dict[str, str] = {}  # node_id -> error_branch_node_id

    def set_error_branch(self, node_id: str, error_branch_node_id: str) -> None:
        """设置节点的错误分支。"""
        self._error_branches[node_id] = error_branch_node_id

    def get_error_branch(self, node_id: str) -> Optional[str]:
        """获取节点的错误分支。"""
        return self._error_branches.get(node_id)

    def remove_error_branch(self, node_id: str) -> bool:
        """移除节点的错误分支。"""
        if node_id in self._error_branches:
            del self._error_branches[node_id]
            return True
        return False

    def get_error_edges(self, edges: List[Edge]) -> Dict[str, Edge]:
        """从边列表中提取错误分支边。"""
        error_edges = {}
        for edge in edges:
            if edge.condition and "error" in edge.condition.lower():
                key = edge.from_.node
                if key not in error_edges:
                    error_edges[key] = edge
        return error_edges

    def validate_error_branch(self, nodes: List[Node], edges: List[Edge]) -> List[str]:
        """验证错误分支的有效性。"""
        errors = []

        # 检查每个错误分支的目标节点是否存在
        for node_id, error_node_id in self._error_branches.items():
            node_ids = {n.id for n in nodes}
            if error_node_id not in node_ids:
                errors.append(f"节点 {node_id} 的错误分支指向不存在的节点 {error_node_id}")

        return errors

    def to_dict(self) -> Dict[str, Any]:
        """转换为字典。"""
        return dict(self._error_branches)


class ErrorBranchRenderer:
    """错误分支渲染器（生成 UI 所需的数据）。"""

    @staticmethod
    def render_branch(node: Node, error_branch_node_id: Optional[str]) -> Dict[str, Any]:
        """渲染错误分支信息。"""
        return {
            "node_id": node.id,
            "has_error_branch": error_branch_node_id is not None,
            "error_branch_id": error_branch_node_id,
            "visual": {
                "line_style": "dashed",
                "color": "#ff4444",
                "label": "on error"
            }
        }

    @staticmethod
    def get_error_branch_path(edges: List[Edge], from_node: str) -> Optional[str]:
        """获取从指定节点出发的错误分支路径。"""
        for edge in edges:
            if edge.from_.node == from_node:
                if edge.condition and "error" in edge.condition.lower():
                    return edge.to.node
        return None
