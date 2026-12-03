"""自定义子智能体与小队的本机同源 API。"""
import sqlite3
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.backend.domain_evolution_api import _local_browser as _domain_local_browser
from core.subagent_squads import (
    SUPPORTED_PROVIDERS,
    SubagentSquadService,
    _load_custom_cli,
    get_subagent_squad_service,
)

_NO_STORE = {"Cache-Control": "no-store"}
_Limit = Annotated[int, Query(ge=1, le=200)]
_FALLBACK_CLI_PRESETS = [
    {
        "id": "claude_code", "label": "Claude Code", "cli_binary": "claude",
        "cli_args": ["-p", "--output-format", "text", "--tools", "", "--no-session-persistence"],
        "cli_input_mode": "stdin", "cli_output_mode": "text", "hint": "使用本机已登录的 Claude Code",
    },
    {
        "id": "codex_cli", "label": "Codex CLI", "cli_binary": "codex",
        "cli_args": ["exec", "--ephemeral", "--skip-git-repo-check", "-s", "read-only", "--color", "never", "-"],
        "cli_input_mode": "stdin", "cli_output_mode": "text", "hint": "使用本机已登录的 Codex CLI",
    },
    {
        "id": "minimax_code", "label": "MiniMax Code", "cli_binary": "mcode",
        "cli_args": ["exec", "--input", "-", "--mode", "lightweight", "--permission", "off",
                     "--max-steps", "1", "--output-format", "text"],
        "cli_input_mode": "stdin", "cli_output_mode": "text", "hint": "使用本机已登录的 MiniMax Code",
    },
    {
        "id": "pi_cli", "label": "Pi Agent", "cli_binary": "pi",
        "cli_args": ["-p", "--no-session", "--no-tools"],
        "cli_input_mode": "arg", "cli_output_mode": "text", "hint": "使用本机已配置的 Pi Agent",
    },
]


def _local_browser(request: Request):
    try:
        _domain_local_browser(request)
    except HTTPException as exc:
        raise HTTPException(403, "子智能体与小队仅供本机同源页面使用") from exc


class _LocalRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request: Request):
            try:
                _local_browser(request)
                response = await handler(request)
            except RequestValidationError as exc:
                # 校验错误只回传字段名和错误类型，避免回显请求里的密钥。
                details = [{"loc": list(error["loc"])[:1 if error["type"] == "extra_forbidden" else 2],
                            "msg": error["msg"], "type": error["type"]} for error in exc.errors()]
                response = JSONResponse({"detail": details}, status_code=422)
            except KeyError as exc:
                raise HTTPException(404, "记录不存在", headers=_NO_STORE) from exc
            except ValueError as exc:
                raise HTTPException(422, str(exc), headers=_NO_STORE) from exc
            except (OSError, sqlite3.Error) as exc:
                raise HTTPException(503, "子智能体存储暂不可用", headers=_NO_STORE) from exc
            except StarletteHTTPException as exc:
                exc.headers = {**(exc.headers or {}), **_NO_STORE}
                raise
            response.headers.update(_NO_STORE)
            return response

        return handle


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class _CLIFields(_Body):
    cli_binary: str = ""
    cli_args: list[str] = Field(default_factory=list)
    cli_input_mode: str = "stdin"
    cli_output_mode: str = "text"


class _AgentFields(_CLIFields):
    name: str = ""
    role: str = ""
    system_prompt: str = ""
    provider: str = "active"
    model: str = ""
    base_url: str = ""
    api_key: str = ""
    reasoning_effort: str = ""
    execution_mode: str = "chat"
    tags: list[str] = Field(default_factory=list)


class _AgentCreate(_AgentFields):
    name: str
    role: str


class _SquadFields(_Body):
    name: str = ""
    description: str = ""
    coordination_mode: str = "parallel_synthesize"
    member_agent_ids: list[str] = Field(default_factory=list)
    leader_agent_id: str = ""
    max_rounds: int = 2


class _SquadCreate(_SquadFields):
    name: str
    member_agent_ids: list[str]


class _RunBody(_Body):
    task: str
    workdir: str = ""


class _MergeBody(_CLIFields):
    source_agent_ids: list[str]
    name: str
    role: str
    system_prompt: str
    provider: str = "active"
    model: str = ""
    reasoning_effort: str = ""
    execution_mode: str = "chat"
    tags: list[str] = Field(default_factory=list)


class _CustomCLIProbeBody(_Body):
    cli_binary: str


def register_subagent_squads_routes(app: FastAPI, *, service: SubagentSquadService | None = None) -> None:
    router = APIRouter(prefix="/api/subagents", tags=["子智能体与小队"], route_class=_LocalRoute)
    current = service

    def get_service():
        nonlocal current
        current = service if service is not None else get_subagent_squad_service()
        return current

    lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def subagent_lifespan(application):
        async with lifespan(application) as state:
            try:
                yield state
            finally:
                if current is not None:
                    await run_in_threadpool(current.close)

    app.router.lifespan_context = subagent_lifespan
    Service = Annotated[SubagentSquadService, Depends(get_service)]

    @router.get("/overview")
    def overview(store: Service):
        module = _load_custom_cli()
        presets = module.CUSTOM_CLI_PRESETS if module is not None else _FALLBACK_CLI_PRESETS
        return {"status": "ok", "agents": store.list_agents(), "squads": store.list_squads(),
                "runs": store.list_runs(), "providers": list(SUPPORTED_PROVIDERS),
                "custom_cli_presets": presets}

    @router.post("/probe-custom-cli")
    def probe_custom_cli(body: _CustomCLIProbeBody):
        module = _load_custom_cli()
        if module is None:
            raise HTTPException(503, "自定义 CLI 探测模块暂不可用")
        return {"status": "ok", "probe": module.probe_custom_cli(body.cli_binary)}

    @router.get("/agents")
    def agents(store: Service, include_archived: bool = False):
        return {"status": "ok", "agents": store.list_agents(include_archived)}

    @router.post("/agents")
    def create_agent(body: _AgentCreate, store: Service):
        return {"status": "ok", "agent": store.create_agent(**body.model_dump())}

    @router.put("/agents/{agent_id}")
    def update_agent(agent_id: str, body: _AgentFields, store: Service):
        return {"status": "ok", "agent": store.update_agent(agent_id, **body.model_dump(exclude_unset=True))}

    @router.delete("/agents/{agent_id}")
    def delete_agent(agent_id: str, store: Service):
        return {"status": "ok", "deleted": store.delete_agent(agent_id)}

    @router.post("/agents/{agent_id}/run")
    def run_agent(agent_id: str, body: _RunBody, store: Service):
        return {"status": "ok", "run": store.start_agent_run(agent_id, **body.model_dump())}

    @router.get("/squads")
    def squads(store: Service):
        return {"status": "ok", "squads": store.list_squads()}

    @router.post("/squads")
    def create_squad(body: _SquadCreate, store: Service):
        return {"status": "ok", "squad": store.create_squad(**body.model_dump())}

    @router.put("/squads/{squad_id}")
    def update_squad(squad_id: str, body: _SquadFields, store: Service):
        return {"status": "ok", "squad": store.update_squad(squad_id, **body.model_dump(exclude_unset=True))}

    @router.delete("/squads/{squad_id}")
    def delete_squad(squad_id: str, store: Service):
        return {"status": "ok", "deleted": store.delete_squad(squad_id)}

    @router.post("/squads/{squad_id}/run")
    def run_squad(squad_id: str, body: _RunBody, store: Service):
        return {"status": "ok", "run": store.start_squad_run(squad_id, **body.model_dump())}

    @router.get("/runs")
    def runs(store: Service, limit: _Limit = 30):
        return {"status": "ok", "runs": store.list_runs(limit)}

    @router.get("/runs/{run_id}")
    def get_run(run_id: str, store: Service):
        return {"status": "ok", **store.get_run(run_id)}

    @router.post("/runs/{run_id}/cancel")
    def cancel(run_id: str, store: Service):
        return {"status": "ok", "run": store.cancel_run(run_id)}

    @router.post("/recommend-organization")
    def recommend(store: Service):
        return {"status": "ok", "recommendation": store.recommend_organization()}

    @router.post("/apply-merge")
    def apply_merge(body: _MergeBody, store: Service):
        return {"status": "ok", **store.apply_merge(**body.model_dump())}

    @router.post("/apply-squad")
    def apply_squad(body: _SquadCreate, store: Service):
        return {"status": "ok", **store.apply_squad(**body.model_dump())}

    app.include_router(router)
