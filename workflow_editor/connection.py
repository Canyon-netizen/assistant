"""工作流编辑器连线。

节点间连线逻辑。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple


def can_connect(from_node: str, from_port: str,
                to_node: str, to_port: str,
                existing_edges: List[Dict[str, Any]]) -> Dict[str, Any]:
    """检查连接是否合法。

    Returns:
        {"ok": True} 或 {"ok": False, "reason": "..."}
    """
    # 不能自连
    if from_node == to_node:
        return {"ok": False, "reason": "不能连接到自身"}

    # 输入端口只能有一条入边
    if to_port.startswith("in"):
        for edge in existing_edges:
            if edge.get("to", {}).get("node") == to_node and edge.get("to", {}).get("port") == to_port:
                return {"ok": False, "reason": "该输入端口已有连线"}

    # 检查是否形成环
    if creates_cycle(from_node, to_node, existing_edges):
        return {"ok": False, "reason": "会形成环"}

    return {"ok": True}


def creates_cycle(from_node: str, to_node: str,
                 edges: List[Dict[str, Any]]) -> bool:
    """检查是否形成环。"""
    # 构建邻接表
    adj: Dict[str, List[str]] = {}
    for edge in edges:
        from_n = edge.get("from", {}).get("node")
        to_n = edge.get("to", {}).get("node")
        if from_n and to_n:
            adj.setdefault(from_n, []).append(to_n)

    # 添加新边
    adj.setdefault(from_node, []).append(to_node)

    # 从 to_node 出发能否到达 from_node
    stack = [to_node]
    seen = set()
    while stack:
        cur = stack.pop()
        if cur == from_node:
            return True
        if cur in seen:
            continue
        seen.add(cur)
        stack.extend(adj.get(cur, []))

    return False


def calculate_bezier_path(start: Tuple[float, float],
                          end: Tuple[float, float]) -> str:
    """计算三次贝塞尔曲线路径。"""
    dx = max(40, abs(end[0] - start[0]) * 0.5)
    return (f"M {start[0]} {start[1]} "
            f"C {start[0] + dx} {start[1]}, "
            f"{end[0] - dx} {end[1]}, "
            f"{end[0]} {end[1]}")


def get_port_position(node_x: float, node_y: float,
                      port_type: str, port_index: int,
                      node_width: float = 120,
                      port_spacing: float = 30) -> Tuple[float, float]:
    """获取端口在世界坐标中的位置。"""
    if port_type == "in":
        return (node_x, node_y + port_spacing * (port_index + 1))
    else:  # out
        return (node_x + node_width, node_y + port_spacing * (port_index + 1))


class ConnectionManager:
    """连接管理器。"""

    def __init__(self):
        self.edges: List[Dict[str, Any]] = []

    def add_edge(self, edge: Dict[str, Any]) -> Dict[str, Any]:
        """添加边。"""
        check = can_connect(
            edge.get("from", {}).get("node"),
            edge.get("from", {}).get("port"),
            edge.get("to", {}).get("node"),
            edge.get("to", {}).get("port"),
            self.edges
        )
        if not check["ok"]:
            return check

        self.edges.append(edge)
        return {"ok": True, "edge": edge}

    def remove_edge(self, edge_id: str) -> bool:
        """移除边。"""
        for i, edge in enumerate(self.edges):
            if edge.get("id") == edge_id:
                self.edges.pop(i)
                return True
        return False

    def get_edges_for_node(self, node_id: str) -> Dict[str, List[Dict[str, Any]]]:
        """获取节点的所有边。"""
        incoming = []
        outgoing = []
        for edge in self.edges:
            if edge.get("to", {}).get("node") == node_id:
                incoming.append(edge)
            if edge.get("from", {}).get("node") == node_id:
                outgoing.append(edge)
        return {"incoming": incoming, "outgoing": outgoing}

    def clear(self) -> None:
        """清除所有边。"""
        self.edges.clear()
