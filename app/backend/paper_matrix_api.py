"""课题与论文库共用的对比矩阵生成、历史和导出接口。"""
from __future__ import annotations

import sqlite3
from contextlib import closing, contextmanager
from typing import Any, Iterator, Literal

from fastapi import FastAPI, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, StrictBool, StrictStr

from app.backend.project_papers import PaperShelfStore
from app.backend.research_projects import ProjectStore, identifier
from core.paths import data_path
from core.pull_state import current_db_path, same_db
from mcp_server.state import connect_state
from reading import matrix

_API = "/api/papers/compare-matrix"
_EXPORT_HEADERS = {
    "md": ("text/markdown", "md"),
    "latex": ("application/x-latex; charset=utf-8", "tex"),
    "csv": ("text/csv", "csv"),
}


class MatrixRequest(BaseModel):
    """显式论文列表，或以课题文献架的在架论文作为输入。"""

    model_config = ConfigDict(extra="forbid")
    paper_ids: list[StrictStr] | None = None
    project_id: StrictStr | None = None
    dimensions: list[StrictStr] | None = None
    title: StrictStr = ""
    use_llm: StrictBool = True


@contextmanager
def _errors() -> Iterator[None]:
    try:
        yield
    except LookupError as exc:
        raise HTTPException(404, str(exc.args[0])) from exc
    except (matrix.MatrixModelError, OSError, sqlite3.Error) as exc:
        raise HTTPException(503, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def _desktop_model() -> Any:
    from app.backend.chat import build_llm_client

    client, reason = build_llm_client()
    if client is None:
        raise matrix.MatrixModelError(reason or "未配置对比矩阵使用的模型")
    return client


def _papers(body: MatrixRequest) -> list[str]:
    pid = body.project_id
    if pid is None:
        if body.paper_ids is None:
            raise ValueError("须提供 paper_ids 或 project_id")
        return body.paper_ids
    identifier(pid)
    if body.paper_ids is not None:
        ProjectStore().get(pid)
        return body.paper_ids
    shelf = PaperShelfStore().list(pid)
    if shelf["library_state"] == "unavailable":
        raise OSError("本机论文库不可读：" + shelf["library_reason"])
    return [item["paper_id"] for item in shelf["items"] if item["state"] == "active"][:10]


def _full(result: dict) -> dict:
    return dict(result, markdown=matrix.render_markdown(result))


def register_paper_matrix_routes(app: FastAPI) -> None:
    """在论文详情的贪婪路由之前注册矩阵入口。"""
    @app.post(_API)
    def create(body: MatrixRequest) -> dict:
        """从本机库生成矩阵，并保存一份历史快照。"""
        with _errors():
            ids = _papers(body)
            state_path = data_path("assistant_state.db")
            papers_path = current_db_path()
            if same_db(str(state_path), papers_path):
                raise OSError("论文库与状态库须为不同文件")
            with closing(matrix.open_papers_db(papers_path)) as conn:
                result = matrix.build_matrix(
                    conn, ids, body.dimensions, body.title, body.use_llm,
                    project_id=body.project_id, state_path=state_path,
                    client_factory=None if matrix.has_model_environment() else _desktop_model,
                )
            response = _full(result)
            with closing(connect_state(state_path)) as conn:
                matrix.save_matrix(conn, result)
            return response

    @app.get(_API)
    def history(project_id: str | None = None, limit: int = Query(20, ge=1, le=100)) -> dict:
        """从新到旧读取矩阵摘要，可按课题过滤。"""
        with _errors():
            pid = identifier(project_id) if project_id else None
            with closing(connect_state()) as conn:
                return {"items": matrix.list_matrices(conn, pid, limit)}

    @app.get(_API + "/{matrix_id}")
    def get(matrix_id: str) -> dict:
        """返回矩阵、原文证据和 Markdown。"""
        with _errors(), closing(connect_state()) as conn:
            return _full(matrix.get_matrix(conn, matrix_id))

    @app.get(_API + "/{matrix_id}/export")
    def export(matrix_id: str, format: Literal["md", "latex", "csv"] = "md") -> Response:
        """从已保存的矩阵导出 Markdown、LaTeX 或 CSV。"""
        with _errors(), closing(connect_state()) as conn:
            result = matrix.get_matrix(conn, matrix_id)
            content = matrix.EXPORTERS[format](result)
            media_type, extension = _EXPORT_HEADERS[format]
            filename = f"paper-matrix-{result['matrix_id']}.{extension}"
            return Response(content, media_type=media_type,
                            headers={"Content-Disposition": f'attachment; filename="{filename}"'})
