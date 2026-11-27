"""工作流定义模型与持久化存储。

定义工作流的 JSON 存储格式与校验规则。
"""
from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, field_validator
import logging
logger = logging.getLogger(__name__)

DATA_DIR = Path(__file__).resolve().parents[2] / "data" / "workflows"
DATA_DIR.mkdir(parents=True, exist_ok=True)

NODE_TYPES = {"trigger", "skill", "condition", "parallel", "http", "end"}


class Port(BaseModel):
    """连接端口。"""
    node: str
    port: str


class Edge(BaseModel):
    """工作流边（连接）。"""
    id: str
    from_: Port = Field(alias="from")
    to: Port
    condition: Optional[str] = None  # 条件分支的表达式

    model_config = {"populate_by_name": True}


class Node(BaseModel):
    """工作流节点。"""
    id: str
    type: str
    x: float = 0
    y: float = 0
    title: str = ""
    props: Dict[str, Any] = Field(default_factory=dict)

    @field_validator("type")
    @classmethod
    def _known_type(cls, v: str) -> str:
        if v not in NODE_TYPES:
            raise ValueError(f"未知节点类型: {v}，可选 {sorted(NODE_TYPES)}")
        return v


class Workflow(BaseModel):
    """工作流定义。"""
    id: str = Field(default_factory=lambda: f"wf_{uuid.uuid4().hex[:10]}")
    name: str = "未命名工作流"
    version: str = "1.0.0"
    description: str = ""
    nodes: List[Node] = Field(default_factory=list)
    edges: List[Edge] = Field(default_factory=list)
    params: Dict[str, Any] = Field(default_factory=dict)  # 参数化
    created_at: float = Field(default_factory=time.time)
    updated_at: float = Field(default_factory=time.time)


class WorkflowValidationError(Exception):
    """工作流校验错误。"""

    def __init__(self, errors: List[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


def validate_workflow(wf: Workflow) -> None:
    """结构校验：id 唯一 / 边端点存在 / 无环。返回 None 或抛异常。"""
    errors: List[str] = []

    ids = [n.id for n in wf.nodes]
    dup = {i for i in ids if ids.count(i) > 1}
    if dup:
        errors.append(f"节点 id 重复: {sorted(dup)}")

    known = set(ids)
    for e in wf.edges:
        for side, p in (("from", e.from_), ("to", e.to)):
            if p.node not in known:
                errors.append(f"边 {e.id} 的 {side} 指向不存在的节点 {p.node}")

    adj: Dict[str, List[str]] = {}
    for e in wf.edges:
        adj.setdefault(e.from_.node, []).append(e.to.node)
    color: Dict[str, int] = {}  # 0 未访问 1 访问中 2 完成

    def dfs(u: str) -> bool:  # True 表示发现环
        color[u] = 1
        for v in adj.get(u, []):
            if color.get(v) == 1:
                return True
            if color.get(v, 0) == 0 and dfs(v):
                return True
        color[u] = 2
        return False

    for nid in ids:
        if color.get(nid, 0) == 0 and dfs(nid):
            errors.append("工作流中存在环（不允许成环）")
            break

    if not any(n.type == "trigger" for n in wf.nodes):
        errors.append("缺少触发器节点：工作流必须有一个入口")

    if errors:
        raise WorkflowValidationError(errors)


class WorkflowStore:
    """文件级存储。单进程桌面应用，够用且便于用户直接查看/备份。"""

    def save(self, wf: Workflow) -> Workflow:
        validate_workflow(wf)
        wf.updated_at = time.time()
        path = DATA_DIR / f"{wf.id}.json"
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(wf.model_dump_json(indent=2, by_alias=True), encoding="utf-8")
        os.replace(tmp, path)  # 原子写
        return wf

    def load(self, wf_id: str) -> Optional[Workflow]:
        path = DATA_DIR / f"{wf_id}.json"
        if not path.exists():
            return None
        return Workflow.model_validate_json(path.read_text(encoding="utf-8"))

    def list(self) -> List[Dict[str, Any]]:
        out = []
        for p in sorted(DATA_DIR.glob("wf_*.json")):
            try:
                wf = Workflow.model_validate_json(p.read_text(encoding="utf-8"))
            except Exception as _exc:
                logger.debug("Skipped item after error in workflow_editor/definition.py:141: %s", _exc)
                continue
            out.append({
                "id": wf.id,
                "name": wf.name,
                "description": wf.description,
                "node_count": len(wf.nodes),
                "updated_at": wf.updated_at,
            })
        return sorted(out, key=lambda d: d["updated_at"], reverse=True)

    def delete(self, wf_id: str) -> bool:
        path = DATA_DIR / f"{wf_id}.json"
        if path.exists():
            path.unlink()
            return True
        return False


# 全局单例
workflow_store = WorkflowStore()
