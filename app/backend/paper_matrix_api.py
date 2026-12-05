"""课题与论文库共用的对比矩阵生成、历史和导出接口。"""
from __future__ import annotations

import logging
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from threading import Event, Lock, Thread
from time import monotonic
from typing import Any, Iterator, Literal
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, StrictBool, StrictStr

from app.backend.project_papers import PaperShelfStore
from app.backend.research_projects import ProjectStore, identifier
from core.paths import data_path
from core.pull_state import current_db_path, same_db
from mcp_server.state import connect_state, open_state
from reading import matrix

_API = "/api/papers/compare-matrix"
_JOBS = _API + "/jobs"
_LOG = logging.getLogger(__name__)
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
    if body.paper_ids is not None:
        if len(body.paper_ids) == 0:
            raise ValueError("paper_ids 不能为空")
        if len(body.paper_ids) > 10:
            raise ValueError("单次最多对比 10 篇论文")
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


@dataclass
class _MatrixJob:
    data: dict
    started: float = field(default_factory=monotonic)
    finished: float | None = None
    cancel_event: Event = field(default_factory=Event)
    worker_stopped: bool = False

    def snapshot(self, *, include_matrix=True) -> dict:
        end = self.finished if self.finished is not None else monotonic()
        result = dict(self.data, elapsed_s=round(end - self.started, 1))
        if not include_matrix:
            result.pop("matrix", None)
        return result

    def finish(self, status, **fields):
        self.finished = monotonic()
        self.data.update(fields, status=status, phase=status, current_paper_id="", current_title="")


class _MatrixJobManager:
    """按应用保留任务状态，后台线程各自打开论文库和状态库。"""

    MAX_ACTIVE_JOBS = 2

    def __init__(self):
        self._jobs: dict[str, _MatrixJob] = {}
        self._lock = Lock()

    def _check_capacity(self) -> None:
        # 已取消的线程可能仍在等待当前模型调用返回。
        active = sum(job.data["status"] == "running"
                     or (job.data["status"] == "cancelled" and not job.worker_stopped)
                     for job in self._jobs.values())
        if active >= self.MAX_ACTIVE_JOBS:
            raise HTTPException(429, "后台矩阵任务已满，请等待现有任务结束或取消正在运行的任务")

    def check_capacity(self) -> None:
        with self._lock:
            self._check_capacity()

    def start(self, body: MatrixRequest, ids: list[str], papers_path: str, state_path: Path) -> dict:
        key = uuid4().hex
        job = _MatrixJob(dict(
            job_id=key, status="running", project_id=body.project_id, title=body.title.strip() or "论文对比矩阵",
            total=len(ids), completed=0, phase="queued", current_paper_id="", current_title="",
            created_at=datetime.now(timezone.utc).isoformat(),
        ))
        with self._lock:
            self._check_capacity()
            if len(self._jobs) >= 50:
                oldest = next((key for key, item in self._jobs.items() if item.worker_stopped), None)
                if oldest is None:
                    raise OSError("矩阵任务已满，请等待现有任务结束")
            else:
                oldest = None
            self._jobs[key] = job
            try:
                Thread(target=self._run, args=(job, body, ids, papers_path, state_path), daemon=True).start()
            except RuntimeError as exc:
                del self._jobs[key]
                raise OSError("无法启动矩阵任务") from exc
            if oldest is not None:
                del self._jobs[oldest]
            return dict(job.data, elapsed_s=0.0)

    def _job(self, key: str) -> _MatrixJob:
        job = self._jobs.get(key)
        if job is None:
            raise LookupError(f"矩阵任务不存在：{key}")
        return job

    def get(self, key: str) -> dict:
        with self._lock:
            return self._job(key).snapshot()

    def list(self, project_id: str | None, active_only: bool) -> list[dict]:
        with self._lock:
            return [job.snapshot(include_matrix=False) for job in reversed(self._jobs.values())
                    if (project_id is None or job.data["project_id"] == project_id)
                    and (not active_only or job.data["status"] == "running")]

    def cancel(self, key: str) -> dict:
        with self._lock:
            job = self._job(key)
            if job.data["status"] == "running":
                job.cancel_event.set()
                job.finish("cancelled")
            return job.snapshot()

    def _run(self, job, body, ids, papers_path, state_path):
        def progress(update):
            with self._lock:
                if job.data["status"] == "running":
                    job.data.update(update)

        try:
            with closing(matrix.open_papers_db(papers_path)) as conn:
                result = matrix.build_matrix(
                    conn, ids, body.dimensions, body.title, body.use_llm,
                    project_id=body.project_id, state_path=state_path,
                    client_factory=None if matrix.has_model_environment() else _desktop_model,
                    on_progress=progress, cancel_event=job.cancel_event,
                )
            if job.cancel_event.is_set():
                return
            response = _full(result)
            with closing(open_state(state_path)) as conn, conn:
                # 等待写锁和准备写入时仍可查询进度或取消。提交与完成状态一起发布。
                conn.execute("BEGIN IMMEDIATE")
                matrix_id = matrix.save_matrix(conn, result)
                with self._lock:
                    if job.cancel_event.is_set():
                        raise matrix.MatrixCancelledError()
                    conn.commit()
                    job.finish("done", matrix_id=matrix_id, matrix=response, completed=job.data["total"])
        except matrix.MatrixCancelledError:
            with self._lock:
                if job.data["status"] == "running":
                    job.finish("cancelled")
        except Exception as exc:
            if isinstance(exc, (LookupError, matrix.MatrixModelError, OSError, sqlite3.Error, ValueError)):
                error = str(exc)
            else:
                _LOG.exception("矩阵任务执行失败")
                error = "矩阵任务执行失败"
            with self._lock:
                if job.data["status"] == "running":
                    job.finish("failed", error=error)
        finally:
            with self._lock:
                job.worker_stopped = True


def register_paper_matrix_routes(app: FastAPI) -> None:
    """在论文详情的贪婪路由之前注册矩阵入口。"""
    jobs = _MatrixJobManager()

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

    @app.post(_JOBS, status_code=202)
    def create_job(body: MatrixRequest) -> dict:
        jobs.check_capacity()
        with _errors():
            ids = _papers(body)
            matrix._dimensions(body.dimensions)
            state_path = data_path("assistant_state.db")
            papers_path = current_db_path()
            if same_db(str(state_path), papers_path):
                raise OSError("论文库与状态库须为不同文件")
            with closing(matrix.open_papers_db(papers_path)) as conn:
                matrix.validate_paper_sources(conn)
                ids = matrix.resolve_paper_ids(conn, ids)
            with closing(connect_state(state_path)) as conn, conn:
                matrix.ensure_matrix_table(conn)
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("SELECT matrix_id,project_id,title,paper_ids_json,dimensions_json,matrix_json,"
                             "model,created_at FROM paper_matrices LIMIT 0")
            return jobs.start(body, ids, papers_path, state_path)

    @app.get(_JOBS)
    def list_jobs(project_id: str | None = None, active_only: bool = False) -> dict:
        with _errors():
            pid = identifier(project_id) if project_id is not None else None
            return {"items": jobs.list(pid, active_only)}

    @app.get(_JOBS + "/{job_id}")
    def get_job(job_id: str) -> dict:
        with _errors():
            return jobs.get(job_id)

    @app.post(_JOBS + "/{job_id}/cancel")
    def cancel_job(job_id: str) -> dict:
        with _errors():
            return jobs.cancel(job_id)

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
