"""科研 SuperAgent 的本机同源 API，由桌面后端显式注册。"""
import logging
import sqlite3
from contextlib import asynccontextmanager
from threading import Lock
from typing import Annotated, Literal, Optional

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.backend.domain_evolution_api import _local_browser as _domain_local_browser
from app.backend.research_projects import ProjectStore
from core.superagent import SuperAgentConflict, SuperAgentKernel

_LOG = logging.getLogger(__name__)
_NO_STORE = {"Cache-Control": "no-store"}
_Id = Annotated[str, StringConstraints(min_length=1, max_length=256)]
_Channel = Literal["web_ui", "feishu", "wecom", "telegram", "github", "api"]
_Limit = Annotated[int, Query(ge=1, le=200)]


def _local_browser(request: Request) -> None:
    try:
        _domain_local_browser(request)
    except HTTPException as exc:
        raise HTTPException(403, "科研 SuperAgent 仅供本机同源页面使用") from exc


class _SuperAgentRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request: Request):
            try:
                _local_browser(request)
                response = await handler(request)
            except RequestValidationError as exc:
                details = [{"loc": list(error["loc"])[:2 if error["type"] != "extra_forbidden" else 1],
                            "msg": error["msg"], "type": error["type"]} for error in exc.errors()]
                response = JSONResponse({"detail": details}, status_code=422)
            except KeyError as exc:
                raise HTTPException(404, exc.args[0], headers=_NO_STORE) from exc
            except SuperAgentConflict as exc:
                raise HTTPException(409, str(exc), headers=_NO_STORE) from exc
            except ValueError as exc:
                raise HTTPException(422, str(exc), headers=_NO_STORE) from exc
            except (OSError, sqlite3.Error) as exc:
                _LOG.warning("科研 SuperAgent 存储或工作区不可用（%s）", type(exc).__name__)
                raise HTTPException(503, "科研 SuperAgent 暂不可用", headers=_NO_STORE) from exc
            except StarletteHTTPException as exc:
                exc.headers = {**(exc.headers or {}), **_NO_STORE}
                raise
            response.headers.update(_NO_STORE)
            return response

        return handle


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class _Message(_Body):
    text: str = Field(min_length=1, max_length=24000)
    sender_id: _Id = "default"


class _Dispatch(_Message):
    channel: _Channel = "web_ui"
    thread_id: str = Field(default="", max_length=256)
    project_id: str = Field(default="", max_length=128)
    repo_dir: str = Field(default="", max_length=4096)
    auto_split: bool = True


class _Decision(_Body):
    decision: Literal["approve", "reject", "request_revision"]
    note: str = Field(default="", max_length=24000)


def register_superagent_routes(app: FastAPI, *, kernel: Optional[SuperAgentKernel] = None,
                               start_watchdog: bool = False) -> None:
    """挂载管理路由，同一个应用实例复用同一个 Kernel。"""
    router = APIRouter(prefix="/api/superagent", tags=["科研 SuperAgent"], route_class=_SuperAgentRoute)
    lock = Lock()

    def get_kernel() -> SuperAgentKernel:
        nonlocal kernel
        with lock:
            if kernel is None:
                kernel = SuperAgentKernel()
            return kernel

    app.state.get_superagent_kernel = get_kernel
    lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def superagent_lifespan(application):
        async with lifespan(application) as state:
            try:
                if start_watchdog:
                    await run_in_threadpool(get_kernel().start_watchdog)
                yield state
            finally:
                if kernel is not None:
                    await run_in_threadpool(kernel.close)

    app.router.lifespan_context = superagent_lifespan

    Service = Annotated[SuperAgentKernel, Depends(get_kernel)]

    @router.get("/overview")
    def overview(service: Service):
        return {"status": "ok", **service.overview()}

    @router.post("/dispatch")
    def dispatch(body: _Dispatch, service: Service):
        return {"status": "ok", **service.dispatch(**body.model_dump())}

    @router.get("/tasks")
    def tasks(service: Service, status: str = "", project_id: str = "", limit: _Limit = 50):
        return {"status": "ok", "tasks": service.list_tasks(status, project_id, limit)}

    @router.get("/project-runtime/{project_id}")
    def project_runtime(project_id: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{32}$")],
                        service: Service, limit: Annotated[int, Query(ge=1, le=100)] = 30):
        project = ProjectStore().get(project_id)
        return {"status": "ok", "project_id": project["id"], "tasks": service.store.project_runtime(project_id, limit)}

    @router.get("/tasks/{task_id}")
    def task(task_id: _Id, service: Service):
        return {"status": "ok", "task": service.get_task(task_id), "messages": service.store.list_messages(task_id)}

    @router.post("/tasks/{task_id}/cancel")
    def cancel(task_id: _Id, service: Service):
        return {"status": "ok", "task": service.cancel_task(task_id)}

    @router.post("/threads/{thread_id}/message")
    def thread_message(thread_id: _Id, body: _Message, service: Service):
        return {"status": "ok", "task": service.route_thread_message(thread_id, **body.model_dump())}

    @router.get("/approvals")
    def approvals(service: Service, status: str = "pending", limit: _Limit = 50):
        return {"status": "ok", "approvals": service.list_approvals(status, limit)}

    @router.post("/approvals/{approval_id}/decide")
    def decide(approval_id: _Id, body: _Decision, service: Service):
        result = service.decide_approval(approval_id, **body.model_dump())
        return {"status": "ok", "task": result.pop("task"), "approval": result}

    @router.post("/watchdog/sweep")
    def watchdog_sweep(service: Service):
        return {"status": "ok", **service.watchdog_sweep()}

    @router.get("/watchdog/status")
    def watchdog_status(service: Service):
        return {"status": "ok", **service.watchdog_status()}

    app.include_router(router)
