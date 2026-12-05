"""统一可编辑 Harness 控制面接口（Execution + Workspace 双命名空间、一次性审批令牌、回滚与 Bundle 导入导出）。"""
from __future__ import annotations

import asyncio
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from app.backend.security import require_local_origin
from core.domain_evolution import ALLOWED_NAV_IDS
from core.harness import (
    ALLOWED_COMPOSER_TOOLBAR_IDS,
    ALLOWED_HOOK_ACTIONS,
    EXTENDED_WIDGET_TYPES,
    ISOLATION_RANK,
    HarnessSecurityError,
    HarnessValidationError,
    PermissionApprovalRequired,
    UnifiedHarnessStore,
    get_unified_harness_store,
)


class _StrictBody(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PreviewPatchRequest(_StrictBody):
    execution_patch: Optional[Dict[str, Any]] = None
    workspace_patch: Optional[Dict[str, Any]] = None
    execution: Optional[Dict[str, Any]] = None
    workspace: Optional[Dict[str, Any]] = None
    title: str = Field(default="", max_length=120)
    summary: str = Field(default="", max_length=400)


class WorkspacePatchRequest(_StrictBody):
    workspace_patch: Dict[str, Any]
    title: str = Field(default="更新工作台界面", max_length=120)
    summary: str = Field(default="", max_length=400)
    source: str = Field(default="ui_editor", max_length=64)


class PublishHarnessRequest(_StrictBody):
    execution: Optional[Dict[str, Any]] = None
    workspace: Optional[Dict[str, Any]] = None
    title: str = Field(default="更新 Harness 配置", max_length=120)
    summary: str = Field(default="", max_length=400)
    source: str = Field(default="harness_editor", max_length=64)
    approval_token: Optional[str] = Field(default=None, max_length=128)


class RollbackHarnessRequest(_StrictBody):
    version_id: str = Field(..., min_length=1, max_length=64)
    approval_token: Optional[str] = Field(default=None, max_length=128)


class ImportBundleRequest(_StrictBody):
    bundle: Dict[str, Any]
    approval_token: Optional[str] = Field(default=None, max_length=128)


class ResetHarnessRequest(_StrictBody):
    approval_token: Optional[str] = Field(default=None, max_length=128)
    full_reset: bool = False


def _handle_harness_error(exc: Exception):
    if isinstance(exc, PermissionApprovalRequired):
        return JSONResponse(
            status_code=409,
            content={
                "status": "approval_required",
                "detail": "权限扩大需要一次性审批令牌",
                "challenge": exc.challenge,
            },
        )
    if isinstance(exc, HarnessSecurityError):
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if isinstance(exc, (HarnessValidationError, ValueError)):
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    raise HTTPException(status_code=500, detail="Unified Harness 服务异常") from exc


def register_unified_harness_routes(
    app: FastAPI,
    *,
    store: Optional[UnifiedHarnessStore] = None,
) -> None:
    router = APIRouter(prefix="/api/unified-harness", tags=["统一可编辑Harness"])

    def get_store() -> UnifiedHarnessStore:
        return store if store is not None else get_unified_harness_store()

    @router.get("/active")
    async def get_active() -> Dict[str, Any]:
        active = await asyncio.to_thread(get_store().get_active)
        return {
            "status": "ok",
            "active": active,
            "schema_meta": {
                "isolation_levels": list(ISOLATION_RANK.keys()),
                "allowed_hook_actions": list(ALLOWED_HOOK_ACTIONS),
                "widget_types": list(EXTENDED_WIDGET_TYPES),
                "allowed_nav_ids": list(ALLOWED_NAV_IDS),
                "allowed_toolbar_ids": list(ALLOWED_COMPOSER_TOOLBAR_IDS),
            },
        }

    @router.get("/versions")
    async def list_versions(limit: int = Query(30, ge=1, le=200)) -> Dict[str, Any]:
        versions = await asyncio.to_thread(get_store().list_versions, limit)
        return {"status": "ok", "versions": versions, "count": len(versions)}

    @router.post("/preview", dependencies=[Depends(require_local_origin)])
    async def preview_patch(body: PreviewPatchRequest):
        try:
            result = await asyncio.to_thread(
                get_store().preview_patch,
                execution_patch=body.execution_patch,
                workspace_patch=body.workspace_patch,
                execution=body.execution,
                workspace=body.workspace,
                title=body.title,
                summary=body.summary,
            )
        except Exception as exc:
            return _handle_harness_error(exc)
        return {"status": "ok", "preview": result}

    @router.post("/workspace/patch", dependencies=[Depends(require_local_origin)])
    async def patch_workspace_only(body: WorkspacePatchRequest):
        """物理隔离的 UI 补丁路径：绝不能触及 execution 命名空间或提升执行权限。"""
        try:
            version = await asyncio.to_thread(
                get_store().apply_workspace_patch,
                body.workspace_patch,
                title=body.title,
                summary=body.summary,
                source=body.source,
            )
        except Exception as exc:
            return _handle_harness_error(exc)
        return {"status": "ok", "version": version}

    @router.post("/publish", dependencies=[Depends(require_local_origin)])
    async def publish_version(body: PublishHarnessRequest):
        try:
            version = await asyncio.to_thread(
                get_store().publish_version,
                execution=body.execution,
                workspace=body.workspace,
                title=body.title,
                summary=body.summary,
                source=body.source,
                approval_token=body.approval_token,
            )
        except Exception as exc:
            return _handle_harness_error(exc)
        return {"status": "ok", "version": version}

    @router.post("/rollback", dependencies=[Depends(require_local_origin)])
    async def rollback_version(body: RollbackHarnessRequest):
        try:
            version = await asyncio.to_thread(
                get_store().rollback,
                body.version_id,
                approval_token=body.approval_token,
            )
        except Exception as exc:
            return _handle_harness_error(exc)
        return {"status": "ok", "version": version}

    @router.post("/reset", dependencies=[Depends(require_local_origin)])
    async def reset_factory(body: Optional[ResetHarnessRequest] = None):
        req = body or ResetHarnessRequest()
        try:
            version = await asyncio.to_thread(
                get_store().reset_to_factory,
                approval_token=req.approval_token,
                full_reset=req.full_reset,
            )
        except Exception as exc:
            return _handle_harness_error(exc)
        return {"status": "ok", "version": version}

    @router.get("/export")
    async def export_bundle(version_id: Optional[str] = Query(None)):
        try:
            bundle = await asyncio.to_thread(get_store().export_bundle, version_id)
        except Exception as exc:
            return _handle_harness_error(exc)
        return {"status": "ok", "bundle": bundle}

    @router.post("/import", dependencies=[Depends(require_local_origin)])
    async def import_bundle(body: ImportBundleRequest):
        try:
            version = await asyncio.to_thread(
                get_store().import_bundle,
                body.bundle,
                approval_token=body.approval_token,
            )
        except Exception as exc:
            return _handle_harness_error(exc)
        return {"status": "ok", "version": version}

    app.include_router(router)
