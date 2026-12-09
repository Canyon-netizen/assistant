"""桌面端本地配额产物查询与手动刷新接口。"""
from __future__ import annotations

import sqlite3
from ipaddress import ip_address
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, Response

from core import quota_knowledge

_Limit = Annotated[int, Query(ge=1, le=100)]
_NonEmpty = Annotated[str, Query(min_length=1)]


def _local_browser(request: Request, response: Response) -> None:
    peer = request.client.host if request.client else ""
    host = request.url.hostname
    origin = request.headers.get("origin")
    try:
        loopback = ip_address(peer).is_loopback and host in {"localhost", "127.0.0.1", "::1"}
    except ValueError:
        loopback = False
    in_process = peer == "testclient" and host == "testserver"
    if (not (loopback or in_process)
            or (origin is not None and origin != f"{request.url.scheme}://{request.url.netloc}")
            or request.headers.get("sec-fetch-site") in {"cross-site", "same-site"}
            or any(name in request.headers for name in
                   ("forwarded", "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto"))):
        raise HTTPException(403, "配额知识库接口仅供本机同源页面使用。")
    response.headers["Cache-Control"] = "no-store"


def _query(operation, *args, **kwargs) -> dict:
    try:
        return operation(*args, **kwargs)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except (OSError, sqlite3.Error) as exc:
        raise HTTPException(503, "本机配额知识索引暂时不可用。") from exc


def register_quota_knowledge_routes(app: FastAPI) -> None:
    routes = APIRouter(prefix="/api/quota-knowledge", dependencies=[Depends(_local_browser)])

    @routes.get("/summary")
    def summary() -> dict:
        return _query(quota_knowledge.knowledge_summary)

    @routes.get("/search")
    def search(q: _NonEmpty, track: str | None = None,
               project_hint: str | None = None, source: str | None = None,
               limit: _Limit = 20) -> dict:
        if not q.strip():
            raise HTTPException(422, "q 须包含查询文本。")
        return _query(quota_knowledge.search_knowledge, q, track=track,
                      project_hint=project_hint, source=source, limit=limit)

    @routes.get("/doc")
    def document(path: _NonEmpty) -> dict:
        result = _query(quota_knowledge.get_knowledge_document, path)
        if result["status"] == "not_found":
            raise HTTPException(404, "未找到配额产物。")
        return result

    @routes.get("/audit-findings")
    def audit_findings(severity: str | None = None, category: str | None = None,
                       file_prefix: str | None = None, deduplicate: bool = True,
                       limit: _Limit = 50) -> dict:
        return _query(quota_knowledge.list_audit_findings, severity=severity, category=category,
                      file_prefix=file_prefix, deduplicate=deduplicate, limit=limit)

    @routes.get("/recent")
    def recent(track: str | None = None, project_id: str | None = None,
               project_hint: str | None = None, source: str | None = None,
               limit: _Limit = 30, offset: Annotated[int, Query(ge=0)] = 0) -> dict:
        return _query(
            quota_knowledge.list_knowledge_documents,
            track=track, project_id=project_id, project_hint=project_hint,
            source=source, limit=limit, offset=offset,
        )

    @routes.get("/project-progress")
    def project_progress(project_id: str | None = None) -> dict:
        return _query(quota_knowledge.summarize_project_progress, project_id=project_id)

    @routes.post("/sync")
    def sync() -> dict:
        # FastAPI 在线程池执行同步路由，扫描期间事件循环可继续处理查询。
        return _query(quota_knowledge.sync_knowledge_index)

    app.include_router(routes)
