"""可选功能模块开关 REST API（GET / PUT / reset）。"""
from __future__ import annotations

import asyncio
from typing import Any, Dict

from fastapi import APIRouter, Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.backend.security import require_local_origin
from core.feature_modules import (
    load_feature_modules,
    reset_feature_modules,
    update_feature_modules,
)


class _UpdateModulesBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    modules: Dict[str, bool] = Field(..., min_length=1)


def register_feature_modules_routes(app: FastAPI) -> None:
    router = APIRouter(prefix="/api/feature-modules", tags=["可选功能模块"])

    @router.get("")
    async def get_feature_modules() -> Dict[str, Any]:
        snap = await asyncio.to_thread(load_feature_modules)
        return {"status": "ok", **snap}

    @router.put("", dependencies=[Depends(require_local_origin)])
    async def put_feature_modules(body: _UpdateModulesBody) -> Dict[str, Any]:
        try:
            snap = await asyncio.to_thread(update_feature_modules, body.modules)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"status": "ok", **snap}

    @router.post("/reset", dependencies=[Depends(require_local_origin)])
    async def post_reset_feature_modules() -> Dict[str, Any]:
        snap = await asyncio.to_thread(reset_feature_modules)
        return {"status": "ok", **snap}

    app.include_router(router)
