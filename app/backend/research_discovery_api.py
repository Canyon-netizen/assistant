"""本机同源的科研发现、快照历史与一键建课题接口。"""
from __future__ import annotations

import logging
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from threading import Lock, Thread
from time import monotonic
from uuid import uuid4

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Response
from fastapi.exception_handlers import http_exception_handler, request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import PlainTextResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, field_validator

from app.backend.config import _safe_client_error, _safe_route_errors
from app.backend.latex_audit_api import _local_browser
from app.backend.paper_matrix_api import _errors as _domain_errors
from app.backend.research_projects import ProjectConflict, ProjectStore, identifier
from core.async_stream import StreamControl
from core.paths import data_path
from core.pull_state import current_db_path
from mcp_server.state import connect_state
from reading import idea_validator, seed_to_project, topic_explorer
from reading.discovery import DiscoveryCancelledError, check_cancelled, clean_text, databases

_errors = _safe_route_errors(_domain_errors)

_API = "/api/discovery"
_IDEA_JOBS = _API + "/idea-validate/jobs"
_TOPIC_JOBS = _API + "/topic-explore/jobs"
_TOPIC_REPORTS = _API + "/topic-explorations"
_PRIVATE = {"Cache-Control": "no-store"}
_LOG = logging.getLogger(__name__)


class DiscoveryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SeedRequest(DiscoveryRequest):
    paper_id: StrictStr | None = None
    arxiv_id: StrictStr | None = None
    title: StrictStr | None = None
    max_related: StrictInt = Field(12, ge=1, le=50)
    auto_ingest: StrictBool = False
    fetch_fulltext: StrictBool = False
    use_llm: StrictBool = True


class IdeaRequest(DiscoveryRequest):
    idea: StrictStr
    project_id: StrictStr | None = None
    target_venue: StrictStr = ""
    compute_budget: StrictStr = ""
    constraints: StrictStr = ""
    max_prior_art: StrictInt = Field(12, ge=1, le=50)
    online_search: StrictBool = True
    use_llm: StrictBool = True

    @field_validator("project_id")
    @classmethod
    def validate_project_id(cls, value):
        return identifier(value) if value is not None else None


class TopicRequest(DiscoveryRequest):
    topic: StrictStr = Field(min_length=1, max_length=1000)
    constraints: StrictStr = Field("", max_length=2000)
    online_search: StrictBool = True
    use_llm: StrictBool = True
    search_queries: list[StrictStr] | None = Field(None, min_length=1, max_length=3)
    project_id: StrictStr | None = None
    parent_exploration_id: StrictStr | None = None
    direction_index: StrictInt | None = Field(None, ge=0, le=2)
    observations: StrictStr = Field("", max_length=2000)
    prior_decision: topic_explorer.PilotDecision | None = None

    @field_validator("project_id", "parent_exploration_id")
    @classmethod
    def validate_reference(cls, value):
        return identifier(value) if value is not None else None


class TopicHandoff(DiscoveryRequest):
    direction_index: StrictInt | None = Field(None, ge=0, le=2)
    project_id: StrictStr | None = None
    project_revision: StrictInt | None = None


class BuildRequest(DiscoveryRequest):
    project_title: StrictStr = ""
    objective: StrictStr = ""
    activate_direction: StrictBool = False


class SeedBuild(BuildRequest):
    direction_index: StrictInt = Field(0, ge=0, le=3)
    paper_ids: list[StrictStr] | None = None
    auto_ingest_missing: StrictBool = False


class IdeaBuild(BuildRequest):
    auto_ingest_missing: StrictBool = True


@contextmanager
def _discovery_errors():
    with _errors():
        try:
            yield
        except ProjectConflict as exc:
            raise HTTPException(409, _safe_client_error(exc)) from exc


def _state_path():
    return data_path("assistant_state.db")


@dataclass
class _DiscoveryJob:
    data: dict
    started: float = field(default_factory=monotonic)
    finished: float | None = None
    stream: StreamControl = field(default_factory=StreamControl)
    worker_stopped: bool = False

    def snapshot(self, *, include_report=True) -> dict:
        end = self.finished if self.finished is not None else monotonic()
        result = dict(self.data, elapsed_s=round(end - self.started, 1))
        if not include_report:
            result.pop("report", None)
        return result

    def finish(self, status, **fields):
        self.finished = monotonic()
        self.data.update(fields, status=status)


class _DiscoveryJobManager:
    """任务和取消信号按应用隔离，后台线程各自打开数据库。"""

    MAX_ACTIVE_JOBS = 2
    MAX_HISTORY = 50

    def __init__(self, *, label, run, history):
        self._label = label
        self._discover = run
        self._history = history
        self._jobs: dict[str, _DiscoveryJob] = {}
        self._lock = Lock()

    def start(self, body: DiscoveryRequest, papers_path, state_path, **fields) -> dict:
        key = uuid4().hex
        job = _DiscoveryJob(dict(job_id=key, status="running", stage="queued", progress=5,
                                 stage_label=f"已排队，准备启动{self._label}…",
                                 created_at=datetime.now(timezone.utc).isoformat(), **fields))
        with self._lock:
            if sum(not item.worker_stopped for item in self._jobs.values()) >= self.MAX_ACTIVE_JOBS:
                raise HTTPException(429, f"后台{self._label}已满，请等待现有任务结束后重试")
            oldest = None
            if len(self._jobs) >= self.MAX_HISTORY:
                oldest = next(key for key, item in self._jobs.items() if item.worker_stopped)
            self._jobs[key] = job
            try:
                Thread(target=self._run, args=(job, body, papers_path, state_path), daemon=True).start()
            except RuntimeError as exc:
                del self._jobs[key]
                raise OSError(f"无法启动{self._label}任务") from exc
            if oldest is not None:
                del self._jobs[oldest]
            return dict(job.data, elapsed_s=0.0)

    def _get(self, key: str) -> _DiscoveryJob:
        job = self._jobs.get(key)
        if job is None:
            raise LookupError(f"{self._label}任务不存在：{key}")
        return job

    def get(self, key: str) -> dict:
        with self._lock:
            return self._get(key).snapshot()

    def list(self, project_id: str | None, active_only: bool) -> list[dict]:
        with self._lock:
            return [job.snapshot(include_report=False) for job in reversed(self._jobs.values())
                    if (project_id is None or job.data.get("project_id") == project_id)
                    and (not active_only or job.data["status"] == "running")]

    def cancel(self, key: str) -> dict:
        with self._lock:
            job = self._get(key)
            running = job.data["status"] == "running"
            if running:
                job.stream.stopped.set()
                job.finish("cancelled")
            receipt = job.snapshot()
        if running:
            job.stream.stop()
        return receipt

    def _run(self, job, body, papers_path, state_path):
        def progress(update):
            with self._lock:
                if job.data["status"] == "running":
                    job.data.update(update)

        def save(state, report):
            # 等待写锁期间仍可取消。提交快照和发布完成状态在同一临界区。
            with state:
                state.execute("BEGIN IMMEDIATE")
                with self._lock:
                    check_cancelled(job.stream.stopped)
                    result = self._history.save(state, report)
                    key = self._history.key
                    job.finish("done", progress=100, report=result, **{key: result[key]})
                    return result

        try:
            if job.stream.stopped.is_set():
                return
            with _discovery_errors(), databases(papers_path, state_path) as (conn, state):
                self._discover(conn, state, job.stream, **body.model_dump(), on_progress=progress, _save_report=save)
        except DiscoveryCancelledError:
            with self._lock:
                if job.data["status"] == "running":
                    job.finish("cancelled")
        except Exception as exc:
            error = f"{self._label}执行失败"
            if isinstance(exc, HTTPException):
                error = _safe_client_error(exc)
            else:
                _LOG.exception(error)
            with self._lock:
                if job.data["status"] == "running":
                    job.finish("failed", error=error)
        finally:
            with self._lock:
                job.worker_stopped = True


class _PrivateDiscoveryRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def private(request):
            try:
                response = await handler(request)
            except HTTPException as exc:
                response = await http_exception_handler(request, exc)
            except RequestValidationError as exc:
                response = await request_validation_exception_handler(request, exc)
            response.headers.update(_PRIVATE)
            return response

        return private


def _register_job_actions(router, path, jobs):
    @router.get(path + "/{job_id}")
    def get_job(job_id: str) -> dict:
        with _discovery_errors():
            return jobs.get(job_id)

    @router.post(path + "/{job_id}/cancel")
    def cancel_job(job_id: str) -> dict:
        with _discovery_errors():
            return jobs.cancel(job_id)


def _register_idea_jobs(app, local):
    def run(conn, state, control, **kwargs):
        return idea_validator.validate_idea(conn, state, cancel_event=control.stopped, **kwargs)

    jobs = _DiscoveryJobManager(label="红队审计", history=idea_validator.HISTORY,
                                run=run)
    router = APIRouter(route_class=_PrivateDiscoveryRoute, dependencies=local)

    @router.post(_IDEA_JOBS, status_code=202)
    def create_idea_job(body: IdeaRequest) -> dict:
        with _discovery_errors():
            clean_text(body.idea, 8000, required=True)
            if body.project_id is not None:
                with ProjectStore().connection() as projects:
                    ProjectStore.read(projects, body.project_id)
            return jobs.start(body, current_db_path(), _state_path(), project_id=body.project_id)

    @router.get(_IDEA_JOBS)
    def list_idea_jobs(project_id: str | None = None, active_only: bool = False) -> dict:
        with _discovery_errors():
            pid = identifier(project_id) if project_id is not None else None
            return {"items": jobs.list(pid, active_only)}

    _register_job_actions(router, _IDEA_JOBS, jobs)
    app.include_router(router)


def _register_topic_jobs(app, local):
    def run(conn, state, control, **kwargs):
        return topic_explorer.explore_topic(conn, state, cancel_event=control.stopped, stream_control=control, **kwargs)

    jobs = _DiscoveryJobManager(label="领域探索", history=topic_explorer.HISTORY,
                                run=run)
    router = APIRouter(route_class=_PrivateDiscoveryRoute, dependencies=local)

    @router.post(_TOPIC_JOBS, status_code=202)
    def create_topic_job(body: TopicRequest) -> dict:
        with _discovery_errors():
            topic = clean_text(body.topic, 1000, required=True)
            topic_explorer.explicit_queries(body.search_queries)
            if body.prior_decision is not None and body.parent_exploration_id is None:
                raise ValueError("提供预实验判定时须指定来源报告")
            if body.project_id is not None:
                project = ProjectStore().get(body.project_id)
                if project["status"] != "active":
                    raise ProjectConflict("归档课题请先恢复，再从课题继续探索")
            if body.parent_exploration_id is not None or body.direction_index is not None:
                with closing(connect_state(_state_path())) as state:
                    topic_explorer.previous_round(state, body.parent_exploration_id, body.direction_index)
            return jobs.start(body, current_db_path(), _state_path(), title=" ".join(topic.split())[:120],
                              project_id=body.project_id)

    @router.get(_TOPIC_JOBS)
    def list_topic_jobs() -> dict:
        with _discovery_errors():
            return {"items": jobs.list(None, active_only=True)}

    _register_job_actions(router, _TOPIC_JOBS, jobs)

    @router.get(_TOPIC_REPORTS + "/{snapshot_id}/export")
    def export_topic(snapshot_id: str) -> Response:
        with _discovery_errors(), closing(connect_state(_state_path())) as state:
            report = topic_explorer.HISTORY.get(state, snapshot_id)
            return PlainTextResponse(topic_explorer.render_markdown(report), media_type="text/markdown",
                                     headers={"Content-Disposition": f'attachment; filename="exploration-{snapshot_id}.md"'})

    @router.post(_TOPIC_REPORTS + "/{snapshot_id}/project-plan")
    def save_topic_plan(snapshot_id: str, body: TopicHandoff) -> dict:
        from app.backend.topic_handoff import adopt_report

        with _discovery_errors(), closing(connect_state(_state_path())) as state:
            report = topic_explorer.HISTORY.get(state, snapshot_id)
            return adopt_report(report, **body.model_dump())

    app.include_router(router)


def _register_history(app, path, history):
    @app.get(path, dependencies=[Depends(_local_browser)])
    def list_reports(response: Response, limit: int = Query(20, ge=1, le=100)) -> dict:
        response.headers.update(_PRIVATE)
        with _discovery_errors(), closing(connect_state(_state_path())) as state:
            return {"items": history.list(state, limit)}

    @app.get(path + "/{snapshot_id}", dependencies=[Depends(_local_browser)])
    def get_report(snapshot_id: str, response: Response) -> dict:
        response.headers.update(_PRIVATE)
        with _discovery_errors(), closing(connect_state(_state_path())) as state:
            return history.get(state, snapshot_id)


def register_research_discovery_routes(app: FastAPI) -> None:
    local = [Depends(_local_browser)]
    _register_idea_jobs(app, local)
    _register_topic_jobs(app, local)
    _register_history(app, _API + "/seed-expansions", seed_to_project.HISTORY)
    _register_history(app, _API + "/idea-validations", idea_validator.HISTORY)
    _register_history(app, _TOPIC_REPORTS, topic_explorer.HISTORY)

    @app.post(_API + "/seed-expand", dependencies=local)
    def seed_expand(body: SeedRequest, response: Response) -> dict:
        response.headers.update(_PRIVATE)
        with _discovery_errors(), databases(current_db_path(), _state_path(),
                                           writable_library=body.auto_ingest) as (conn, state):
            return seed_to_project.analyze_seed_paper(conn, state, **body.model_dump())

    @app.post(_API + "/seed-expansions/{expansion_id}/build-project", dependencies=local)
    def build_seed(expansion_id: str, response: Response, body: SeedBuild | None = None) -> dict:
        response.headers.update(_PRIVATE)
        body = body or SeedBuild()
        with _discovery_errors(), databases(current_db_path(), _state_path(),
                                           writable_library=body.auto_ingest_missing) as (conn, state):
            return seed_to_project.create_project_from_expansion(conn, state, expansion_id=expansion_id, **body.model_dump())

    @app.post(_API + "/idea-validate", dependencies=local)
    def idea_validate(body: IdeaRequest, response: Response) -> dict:
        response.headers.update(_PRIVATE)
        with _discovery_errors(), databases(current_db_path(), _state_path()) as (conn, state):
            return idea_validator.validate_idea(conn, state, **body.model_dump())

    @app.post(_API + "/idea-validations/{validation_id}/build-project", dependencies=local)
    def build_idea(validation_id: str, response: Response, body: IdeaBuild | None = None) -> dict:
        response.headers.update(_PRIVATE)
        body = body or IdeaBuild()
        with _discovery_errors(), databases(current_db_path(), _state_path(),
                                           writable_library=body.auto_ingest_missing) as (conn, state):
            return idea_validator.promote_idea_to_project(conn, state, validation_id=validation_id, **body.model_dump())
