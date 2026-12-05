"""LaTeX 草稿引用核查的本机生成、历史及导出接口。"""
from __future__ import annotations

from app.backend.config import _safe_client_error

import json
from contextlib import ExitStack, closing
from ipaddress import ip_address
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, StrictBool, StrictStr

from app.backend.paper_matrix_api import _desktop_model, _errors as _domain_errors
from core.paths import data_path
from core.pull_state import current_db_path, same_db
from mcp_server.state import connect_state
from reading import latex_citation_audit as audit, matrix


from app.backend.config import _safe_route_errors

_errors = _safe_route_errors(_domain_errors)

_API = "/api/latex/citation-audit"
_PRIVATE = {"Cache-Control": "no-store"}


class AuditRequest(BaseModel):
    """为草稿和 BibTeX 分别指定粘贴内容或本机路径。"""

    model_config = ConfigDict(extra="forbid")
    tex_content: StrictStr | None = None
    bib_content: StrictStr | None = None
    tex_path: StrictStr | None = None
    bib_path: StrictStr | None = None
    title: StrictStr = ""
    use_llm: StrictBool = True


def _local_browser(request: Request) -> None:
    # 桌面服务器开放通用 CORS。草稿内容及本地文件读取仅向同源浏览器开放。
    host = request.url.hostname
    origin = request.headers.get("origin")
    fetch_site = request.headers.get("sec-fetch-site")
    try:
        peer = ip_address(request.client.host) if request.client else None
    except ValueError:
        peer = None  # ASGI 本机测试客户端可能没有网络地址。
    if (fetch_site in ("cross-site", "same-site")
            or (origin is not None and origin != f"{request.url.scheme}://{request.url.netloc}")
            or (peer is not None and not peer.is_loopback)
            or ((peer is not None or origin is not None or fetch_site is not None)
                and host not in ("localhost", "127.0.0.1", "::1"))):
        raise HTTPException(403, "草稿核查仅供本机同源页面使用")


def _with_markdown(report: dict) -> dict:
    return dict(report, markdown=audit.render_markdown(report))


def register_latex_audit_routes(app: FastAPI) -> None:
    """注册 LaTeX 草稿核查与历史路由。"""
    local = [Depends(_local_browser)]

    @app.post(_API, dependencies=local)
    def create(body: AuditRequest, response: Response) -> dict:
        """读取提交的草稿和 BibTeX，生成并保存审计快照。"""
        response.headers.update(_PRIVATE)
        try:
            tex, bib, inputs = audit.load_draft(
                tex_content=body.tex_content, bib_content=body.bib_content,
                tex_path=body.tex_path, bib_path=body.bib_path,
            )
        except FileNotFoundError as exc:
            raise HTTPException(404, "草稿或 BibTeX 文件不存在") from exc
        except PermissionError as exc:
            raise HTTPException(403, "当前进程无权读取草稿或 BibTeX 文件") from exc
        except (OSError, ValueError) as exc:
            raise HTTPException(422, _safe_client_error(exc)) from exc

        with _errors(), ExitStack() as stack:
            state_path, papers_path = data_path("assistant_state.db"), current_db_path()
            if same_db(str(state_path), papers_path):
                raise OSError("论文库与状态库须为不同文件")
            try:
                conn = stack.enter_context(closing(matrix.open_papers_db(papers_path)))
            except FileNotFoundError:
                conn = None
            state = stack.enter_context(closing(connect_state(state_path)))
            report = audit.build_audit(
                conn, state, tex, bib, inputs=inputs, title=body.title, use_llm=body.use_llm,
                client_factory=None if matrix.has_model_environment() else _desktop_model,
                library_note="本机论文库文件不存在。" if conn is None else "",
            )
            result = _with_markdown(report)
            audit.save_audit(state, report)
            return result

    @app.get(_API, dependencies=local)
    def history(response: Response, limit: int = Query(20, ge=1, le=100)) -> dict:
        """倒序列出审计记录的标题与统计。"""
        response.headers.update(_PRIVATE)
        with _errors(), closing(connect_state()) as state:
            return {"items": audit.list_audits(state, limit)}

    @app.get(_API + "/{audit_id}", dependencies=local)
    def get(audit_id: str, response: Response) -> dict:
        """读取已保存的草稿核查详情。"""
        response.headers.update(_PRIVATE)
        with _errors(), closing(connect_state()) as state:
            return _with_markdown(audit.get_audit(state, audit_id))

    @app.get(_API + "/{audit_id}/export", dependencies=local)
    def export(audit_id: str, format: Literal["md", "json"] = "md") -> Response:
        """下载 Markdown 报告或结构化 JSON。"""
        with _errors(), closing(connect_state()) as state:
            report = audit.get_audit(state, audit_id)
            if format == "md":
                content, media_type = audit.render_markdown(report), "text/markdown"
            else:
                content = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
                media_type = "application/json"
            filename = f"latex-audit-{report['audit_id']}.{format}"
            return Response(content, media_type=media_type,
                            headers={**_PRIVATE, "Content-Disposition": f'attachment; filename="{filename}"'})
