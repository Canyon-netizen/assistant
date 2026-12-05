"""本机 Token 效率查询与采纳反馈接口。"""
from __future__ import annotations

import os

import sqlite3
from ipaddress import ip_address
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from core.token_efficiency import compute_token_efficiency, record_efficiency_feedback

_Days = Annotated[int, Query(ge=1, le=365)]
_Count = Annotated[int, Field(ge=0, strict=True)]


class _FeedbackRequest(BaseModel):
    kind: Literal["proposal_selected", "answer_accepted", "answer_rejected"]
    model_name: str = ""
    provider: str = ""
    task_type: str = ""
    project_id: str = ""
    session_id: str = ""
    proposal_id: str = ""
    option_id: str = ""
    option_count: _Count = 0
    selected_index: _Count = 0
    tokens_used: _Count = 0
    metadata: dict[str, Any] = Field(default_factory=dict)


def _local(request: Request, response: Response) -> None:
    """用量、反馈和配额文件查询限于本机同源页面。"""
    response.headers["Cache-Control"] = "no-store"
    peer = request.client.host if request.client else ""
    host = request.url.hostname
    origin = request.headers.get("origin")
    try:
        loopback = ip_address(peer).is_loopback
    except ValueError:
        loopback = False
    in_process = peer == "testclient" and host == "testserver"
    if (not (in_process or (loopback and host in {"localhost", "127.0.0.1", "::1"}))
            or (origin is not None and origin != f"{request.url.scheme}://{request.url.netloc}")
            or request.headers.get("sec-fetch-site") in {"cross-site", "same-site"}
            or any(name in request.headers for name in
                   ("forwarded", "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto"))):
        raise HTTPException(403, "Token 效率接口仅供本机同源页面使用。")


def _quota_path(value: str) -> Path | None:
    if not value:
        return None
    try:
        from app.backend.security import validate_agent_workdir
        raw_str = os.path.normpath(str(value).strip())
        is_state_file = os.path.basename(raw_str) == "STATE.json"
        base_raw = os.path.dirname(raw_str) if is_state_file else raw_str
        approved = validate_agent_workdir(base_raw)
        if approved is None:
            raise ValueError("路径无效")
        if is_state_file:
            root = os.path.realpath(str(approved))
            candidate = os.path.normpath(os.path.join(root, "STATE.json"))
            if not candidate.startswith(root + os.sep):
                raise ValueError("路径越界")
            target = Path(candidate)
            if target.is_file():
                return target
        elif approved.is_dir():
            return approved
    except (OSError, ValueError, RuntimeError, HTTPException):
        pass
    raise HTTPException(422, "quota_dir 须为已存在的本机目录或 STATE.json 文件。")


def register_token_efficiency_routes(app: FastAPI) -> None:
    routes = APIRouter(prefix="/api/efficiency", dependencies=[Depends(_local)])

    @routes.get("/summary")
    def summary(days: _Days = 30, project_id: str = "", quota_dir: str = "") -> dict:
        return compute_token_efficiency(days, project_id, _quota_path(quota_dir))

    @routes.get("/recommendations")
    def recommendations(days: _Days = 30, project_id: str = "") -> dict:
        result = compute_token_efficiency(days, project_id)
        return {
            "status": "ok", "days": days, "efficiency_score": result["efficiency_score"],
            "recommendations": result["recommendations"],
        }

    @routes.post("/feedback")
    def feedback(body: _FeedbackRequest) -> dict:
        try:
            record = record_efficiency_feedback(**body.model_dump())
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except (OSError, sqlite3.Error) as exc:
            raise HTTPException(503, "采纳反馈暂时无法写入本机账本。") from exc
        return {"status": "ok", "record": record}

    app.include_router(routes)
