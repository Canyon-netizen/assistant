"""思维风暴与交互式思维脑图 REST API（Phase 2）。"""
from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from app.backend.security import require_local_origin
from core import brainstorm_store as store


class _StrictBody(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreateMapRequest(_StrictBody):
    title: str = Field(..., min_length=1, max_length=140)
    topic: str = Field(default="", max_length=1000)
    project_id: str = Field(default="", max_length=32)
    seed_nodes: Optional[List[Dict[str, Any]]] = None


class ImportMinimaxRequest(_StrictBody):
    project_id: str = Field(default="", max_length=32)
    title: str = Field(default="", max_length=140)
    limit: int = Field(default=8, ge=1, le=16)


class AddNodeRequest(_StrictBody):
    parent_id: str = Field(..., min_length=1, max_length=40)
    title: str = Field(..., min_length=1, max_length=140)
    summary: str = Field(default="", max_length=1500)
    kind: str = Field(default="idea", max_length=24)
    paper_ids: List[str] = Field(default_factory=list)


class UpdateNodeRequest(_StrictBody):
    title: Optional[str] = Field(default=None, max_length=140)
    summary: Optional[str] = Field(default=None, max_length=1500)
    kind: Optional[str] = Field(default=None, max_length=24)
    status: Optional[str] = Field(default=None, max_length=24)
    x: Optional[float] = None
    y: Optional[float] = None
    collapsed: Optional[bool] = None
    paper_ids: Optional[List[str]] = None


class ExpandNodeRequest(_StrictBody):
    node_id: str = Field(..., min_length=1, max_length=40)
    angle: str = Field(default="", max_length=300)
    count: int = Field(default=4, ge=2, le=5)
    use_llm: bool = True


class CritiqueNodeRequest(_StrictBody):
    node_id: str = Field(..., min_length=1, max_length=40)
    focus: str = Field(default="", max_length=300)
    use_llm: bool = True


class PromoteNodeRequest(_StrictBody):
    stage: str = Field(default="framing", max_length=32)


def _raise_http(exc: Exception) -> None:
    if isinstance(exc, KeyError):
        raise HTTPException(status_code=404, detail=str(exc.args[0] if exc.args else exc)) from exc
    if isinstance(exc, ValueError):
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    raise HTTPException(status_code=500, detail="思维风暴服务异常") from exc


def register_brainstorm_routes(app: FastAPI) -> None:
    router = APIRouter(prefix="/api/brainstorm", tags=["思维风暴与脑图"])

    @router.get("/maps")
    async def get_maps(project_id: Optional[str] = Query(default=None)) -> Dict[str, Any]:
        maps = await asyncio.to_thread(store.list_maps, project_id=project_id)
        return {"status": "ok", "maps": maps, "count": len(maps)}

    @router.post("/maps", dependencies=[Depends(require_local_origin)])
    async def post_map(body: CreateMapRequest) -> Dict[str, Any]:
        try:
            created = await asyncio.to_thread(
                store.create_map,
                title=body.title,
                topic=body.topic,
                project_id=body.project_id,
                seed_nodes=body.seed_nodes,
            )
            return {"status": "ok", "map": created}
        except Exception as exc:
            _raise_http(exc)

    @router.post("/maps/import-minimax", dependencies=[Depends(require_local_origin)])
    async def post_import_minimax(body: ImportMinimaxRequest) -> Dict[str, Any]:
        try:
            created = await asyncio.to_thread(
                store.import_minimax_proposals_map,
                project_id=body.project_id,
                title=body.title,
                limit=body.limit,
            )
            return {"status": "ok", "map": created}
        except Exception as exc:
            _raise_http(exc)

    @router.get("/maps/{map_id}")
    async def get_single_map(map_id: str) -> Dict[str, Any]:
        try:
            found = await asyncio.to_thread(store.get_map, map_id)
            return {"status": "ok", "map": found}
        except Exception as exc:
            _raise_http(exc)

    @router.delete("/maps/{map_id}", dependencies=[Depends(require_local_origin)])
    async def del_map(map_id: str) -> Dict[str, Any]:
        try:
            await asyncio.to_thread(store.delete_map, map_id)
            return {"status": "ok", "deleted": map_id}
        except Exception as exc:
            _raise_http(exc)

    @router.post("/maps/{map_id}/layout", dependencies=[Depends(require_local_origin)])
    async def post_layout(map_id: str) -> Dict[str, Any]:
        try:
            updated = await asyncio.to_thread(store.auto_layout_map, map_id)
            return {"status": "ok", "map": updated}
        except Exception as exc:
            _raise_http(exc)

    @router.post("/maps/{map_id}/nodes", dependencies=[Depends(require_local_origin)])
    async def post_node(map_id: str, body: AddNodeRequest) -> Dict[str, Any]:
        try:
            node, updated = await asyncio.to_thread(
                store.add_node,
                map_id,
                parent_id=body.parent_id,
                title=body.title,
                summary=body.summary,
                kind=body.kind,
                paper_ids=body.paper_ids,
            )
            return {"status": "ok", "node": node, "map": updated}
        except Exception as exc:
            _raise_http(exc)

    @router.patch("/maps/{map_id}/nodes/{node_id}", dependencies=[Depends(require_local_origin)])
    async def patch_node(map_id: str, node_id: str, body: UpdateNodeRequest) -> Dict[str, Any]:
        patch = {k: v for k, v in body.model_dump(exclude_none=True).items()}
        try:
            node, updated = await asyncio.to_thread(store.update_node, map_id, node_id, patch)
            return {"status": "ok", "node": node, "map": updated}
        except Exception as exc:
            _raise_http(exc)

    @router.delete("/maps/{map_id}/nodes/{node_id}", dependencies=[Depends(require_local_origin)])
    async def del_node(map_id: str, node_id: str) -> Dict[str, Any]:
        try:
            updated = await asyncio.to_thread(store.delete_node, map_id, node_id)
            return {"status": "ok", "map": updated}
        except Exception as exc:
            _raise_http(exc)

    @router.post("/maps/{map_id}/expand", dependencies=[Depends(require_local_origin)])
    async def post_expand(map_id: str, body: ExpandNodeRequest) -> Dict[str, Any]:
        try:
            res = await asyncio.to_thread(
                store.expand_node,
                map_id,
                body.node_id,
                angle=body.angle,
                count=body.count,
                use_llm=body.use_llm,
            )
            return {"status": "ok", **res}
        except Exception as exc:
            _raise_http(exc)

    @router.post("/maps/{map_id}/critique", dependencies=[Depends(require_local_origin)])
    async def post_critique(map_id: str, body: CritiqueNodeRequest) -> Dict[str, Any]:
        try:
            res = await asyncio.to_thread(
                store.critique_node,
                map_id,
                body.node_id,
                focus=body.focus,
                use_llm=body.use_llm,
            )
            return {"status": "ok", **res}
        except Exception as exc:
            _raise_http(exc)

    @router.post("/maps/{map_id}/nodes/{node_id}/promote", dependencies=[Depends(require_local_origin)])
    async def post_promote(map_id: str, node_id: str, body: PromoteNodeRequest) -> Dict[str, Any]:
        try:
            res = await asyncio.to_thread(store.promote_node_to_project, map_id, node_id, stage=body.stage)
            return {"status": "ok", **res}
        except Exception as exc:
            _raise_http(exc)

    app.include_router(router)
