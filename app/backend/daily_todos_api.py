"""本机同源今日待办与简报接口。"""
import sqlite3
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict
from app.backend.token_efficiency_api import _local
from app.backend.quota_command_api import _safe_error_value
from core import daily_todos, scheduled_tasks, feishu_calendar

class _Input(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

class _Add(_Input):
    title: str
    due_time: str | None = None
    due_at: float | str | None = None
    remind_before_minutes: int | None = None

class _Accept(_Input):
    title: str | None = None
    due_time: str | None = None
    remind_before_minutes: int | None = None

class _Briefing(_Input):
    focus_prompt: str = ""
    max_tasks: int | None = None
    push_im: bool = False

def _local_browser(request: Request, response: Response):
    _local(request, response)

class _Route(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()
        async def handle(request):
            try:
                return await handler(request)
            except RequestValidationError as exc:
                raise HTTPException(422, _safe_error_value(exc.errors())) from exc
            except ValueError as exc:
                raise HTTPException(422, "今日待办参数无效。") from exc
            except KeyError as exc:
                raise HTTPException(404, "今日待办或推荐项不存在。") from exc
            except (OSError, sqlite3.Error) as exc:
                raise HTTPException(503, "本机今日待办暂不可用。") from exc
        return handle

def register_daily_todos_routes(app: FastAPI):
    routes = APIRouter(prefix="/api/daily-todos", dependencies=[Depends(_local_browser)], route_class=_Route)
    def state():
        return daily_todos.get_today_todo_state()
    @routes.get("")
    def get(include_completed: bool = True):
        return dict(status="ok", **daily_todos.get_today_todo_state(include_completed=include_completed))
    @routes.post("", status_code=201)
    def add(body: _Add):
        return dict(status="ok", task=daily_todos.add_today_todo(**body.model_dump()), state=state())
    @routes.post("/recommendations/{rec_id}/accept")
    def accept(rec_id: str, body: _Accept | None = None):
        result = daily_todos.accept_recommendation(rec_id, **(body.model_dump() if body else {}))
        return {**result, "accept_status": result["status"], "status": "ok", "state": state()}
    @routes.post("/recommendations/{rec_id}/dismiss")
    def dismiss(rec_id: str):
        return dict(status="ok", recommendation=daily_todos.dismiss_recommendation(rec_id), state=state())
    @routes.patch("/settings")
    def settings(body: dict):
        return dict(status="ok", settings=daily_todos.update_settings(body))
    @routes.post("/briefing/generate")
    def briefing(body: _Briefing | None = None):
        result = scheduled_tasks.run_briefing_once(**(body or _Briefing()).model_dump())
        return {**result, "status": "ok", "state": state()}
    @routes.post("/export-ics")
    def export():
        todos = daily_todos.list_today_todos(include_completed=False)
        return dict(status="ok", ics_path=str(feishu_calendar.export_todos_ics(todos)), count=len(todos))
    app.include_router(routes)
