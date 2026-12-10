"""本机同源的自定义定时任务 API。"""
from __future__ import annotations

import sqlite3
from typing import Literal

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict

from app.backend.quota_command_api import _safe_error_value
from app.backend.token_efficiency_api import _local
from core import scheduled_tasks

ScheduleKind = Literal["daily", "weekly", "interval", "minimax_window"]
ActionKind = Literal[
    "nightly_paper_ingest", "sync_knowledge_and_audit", "generate_report",
    "enqueue_quota_task", "scan_blogs", "broadcast_reminder", "daily_work_briefing",
    "harvest_provider_quota", "project_task_reminders",
]


class _Input(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    enabled: bool = True
    time_of_day: str = "20:00"
    weekdays: list[int] | None = None
    interval_minutes: int = 300
    window_hours: str = "19-23"
    action_params: dict | None = None
    notes: str = ""


class _Create(_Input):
    name: str
    schedule_kind: ScheduleKind
    action_kind: ActionKind


class _Update(_Input):
    name: str = ""
    schedule_kind: ScheduleKind = "daily"
    action_kind: ActionKind = "generate_report"


def _local_browser(request: Request, response: Response) -> None:
    _local(request, response)


class _ScheduledRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request):
            try:
                return await handler(request)
            except RequestValidationError as exc:
                raise HTTPException(422, _safe_error_value(exc.errors())) from exc
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            except KeyError as exc:
                raise HTTPException(404, "定时任务不存在。") from exc
            except (OSError, sqlite3.Error) as exc:
                raise HTTPException(503, "本机定时任务状态暂不可用。") from exc

        return handle


def register_scheduled_tasks_routes(app: FastAPI) -> None:
    routes = APIRouter(prefix="/api/scheduled-tasks", dependencies=[Depends(_local_browser)],
                       route_class=_ScheduledRoute)

    @routes.get("")
    def list_tasks():
        return dict(status="ok", generated_at=scheduled_tasks._now().isoformat(),
                    **scheduled_tasks.list_state())

    @routes.post("")
    def create_task(body: _Create):
        return dict(status="ok", job=scheduled_tasks.create_job(**body.model_dump()))

    @routes.patch("/{job_id}")
    def update_task(job_id: str, body: _Update):
        job = scheduled_tasks.update_job(job_id=job_id, **body.model_dump(exclude_unset=True))
        return dict(status="ok", job=job)

    @routes.delete("/{job_id}")
    def delete_task(job_id: str):
        return dict(status="ok", deleted_id=scheduled_tasks.delete_job(job_id=job_id))

    @routes.post("/{job_id}/run")
    def run_task(job_id: str):
        job, run = scheduled_tasks.execute_job(job_id)
        return dict(status="ok", job=job, run=run)

    @routes.post("/tick")
    def tick():
        return dict(status="ok", executed=scheduled_tasks.run_due_jobs())

    app.include_router(routes)
