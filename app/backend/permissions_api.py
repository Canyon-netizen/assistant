"""Antigravity 式 3 档权限与内联审批 REST API。"""
from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from app.backend.security import require_local_origin
from core.agent_permissions import (
    HARD_DENY_PATTERNS,
    MODE_SPECS,
    cli_permission_matrix,
    evaluate_command,
    evaluate_tool_call,
    get_approval_broker,
    load_policy,
    read_recent_audit,
    reset_policy,
    update_policy,
)


class _StrictBody(BaseModel):
    model_config = ConfigDict(extra="forbid")


class UpdatePolicyRequest(_StrictBody):
    default_mode: Optional[str] = Field(default=None, max_length=16)
    enforce_workspace_boundary: Optional[bool] = None
    background_readonly: Optional[bool] = None
    allow_commands: Optional[List[str]] = None
    deny_commands: Optional[List[str]] = None
    always_allowed_tools: Optional[List[str]] = None


class ApproveRequest(_StrictBody):
    approval_id: str = Field(..., min_length=4, max_length=64)
    decision: str = Field(..., min_length=3, max_length=32)


class EvaluateRequest(_StrictBody):
    command: Optional[str] = Field(default=None, max_length=1000)
    tool: Optional[str] = Field(default=None, max_length=120)
    arguments: Optional[Dict[str, Any]] = None
    read_only: bool = True
    mode: Optional[str] = Field(default=None, max_length=16)
    workspace_dir: str = Field(default="", max_length=1024)


def register_permissions_routes(app: FastAPI) -> None:
    router = APIRouter(prefix="/api/permissions", tags=["Agent 权限与审批"])

    @router.get("/policy")
    async def get_policy(audit_limit: int = Query(30, ge=1, le=200)) -> Dict[str, Any]:
        policy = await asyncio.to_thread(load_policy)
        audit = await asyncio.to_thread(read_recent_audit, audit_limit)
        broker = get_approval_broker()
        return {
            "status": "ok",
            "policy": policy,
            "modes": list(MODE_SPECS),
            "cli_mappings": cli_permission_matrix(policy),
            "hard_redlines": [
                {"id": rule_id, "reason": reason}
                for rule_id, reason, _ in HARD_DENY_PATTERNS
            ],
            "pending_approvals": broker.list_pending(),
            "recent_audit": audit,
        }

    @router.put("/policy", dependencies=[Depends(require_local_origin)])
    async def put_policy(body: UpdatePolicyRequest) -> Dict[str, Any]:
        patch = {k: v for k, v in body.model_dump(exclude_none=True).items()}
        if not patch:
            raise HTTPException(status_code=422, detail="至少需要提供一个要更新的策略字段")
        try:
            policy = await asyncio.to_thread(update_policy, patch)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {
            "status": "ok",
            "policy": policy,
            "cli_mappings": cli_permission_matrix(policy),
        }

    @router.post("/policy/reset", dependencies=[Depends(require_local_origin)])
    async def post_reset_policy() -> Dict[str, Any]:
        policy = await asyncio.to_thread(reset_policy)
        return {
            "status": "ok",
            "policy": policy,
            "cli_mappings": cli_permission_matrix(policy),
        }

    @router.post("/evaluate", dependencies=[Depends(require_local_origin)])
    async def post_evaluate(body: EvaluateRequest) -> Dict[str, Any]:
        policy = await asyncio.to_thread(load_policy)
        mode = body.mode or policy["default_mode"]
        if body.command:
            result = evaluate_command(body.command, mode=mode, workspace_dir=body.workspace_dir, policy=policy)
            return {"status": "ok", "kind": "command", "mode": mode, "result": result}
        if body.tool:
            result = evaluate_tool_call(
                body.tool,
                body.arguments,
                mode=mode,
                read_only=body.read_only,
                workspace_dir=body.workspace_dir,
                policy=policy,
            )
            return {"status": "ok", "kind": "tool", "mode": mode, "result": result}
        raise HTTPException(status_code=422, detail="必须提供 command 或 tool 进行策略预演")

    @router.get("/approvals")
    async def get_approvals(session_id: str = Query("")) -> Dict[str, Any]:
        items = get_approval_broker().list_pending(session_id=session_id)
        return {"status": "ok", "approvals": items, "count": len(items)}

    @router.post("/approve", dependencies=[Depends(require_local_origin)])
    async def post_approve(body: ApproveRequest) -> Dict[str, Any]:
        try:
            resolved = await asyncio.to_thread(
                get_approval_broker().resolve,
                body.approval_id,
                body.decision,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"status": "ok", "approval": resolved}

    app.include_router(router)
