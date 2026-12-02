"""本地 CLI Agent 管理与任务派发路由（Claude Code / MiniMax Code / Codex CLI / Antigravity CLI）。"""
from __future__ import annotations

import asyncio
from typing import Any, Dict, Optional

from fastapi import HTTPException
from pydantic import BaseModel, Field

from core.cli_agents import (
    CLI_AGENT_PROVIDERS,
    detect_local_agents,
    is_cli_agent_provider,
    probe_agent,
    run_agent_task,
)


class ActivateAgentRequest(BaseModel):
    provider: str = Field(..., description="claude_code / minimax_code / codex_cli / antigravity_cli")
    model: str = Field(default="", description="可选自定义模型名；留空则使用 CLI 默认模型")


class RunAgentTaskRequest(BaseModel):
    agent: str = Field(..., description="claude_code / minimax_code / codex_cli / antigravity_cli")
    task: str = Field(..., min_length=1, description="交给本地 Agent 执行的具体任务描述")
    workdir: Optional[str] = Field(default=None, description="可选工作目录，默认为当前项目目录")
    allow_write: bool = Field(default=False, description="是否允许 Agent 修改工作区文件")
    timeout: int = Field(default=240, ge=10, le=900, description="超时秒数")
    model: str = Field(default="", description="可选模型覆写")


def register_cli_agent_routes(app) -> None:
    @app.get("/api/cli-agents/status")
    async def cli_agents_status() -> Dict[str, Any]:
        from app.backend import config as cfg_mod

        active_provider = str(getattr(cfg_mod.config.llm, "provider", "") or "").strip().lower()
        agents = await asyncio.to_thread(detect_local_agents)
        for item in agents:
            item["active"] = item["provider"] == active_provider
        return {
            "status": "ok",
            "active_provider": active_provider,
            "using_cli_agent": is_cli_agent_provider(active_provider),
            "agents": agents,
        }

    @app.post("/api/cli-agents/activate")
    async def cli_agents_activate(body: ActivateAgentRequest) -> Dict[str, Any]:
        from app.backend import config as cfg_mod
        from app.backend.llm import invalidate_llm_status_cache
        from app.backend.llm_runtime import clear_observations

        provider = str(body.provider or "").strip().lower()
        if not is_cli_agent_provider(provider):
            raise HTTPException(
                status_code=422,
                detail=f"不支持的本地 Agent：{provider}（可选：{', '.join(CLI_AGENT_PROVIDERS)}）",
            )
        info = await asyncio.to_thread(probe_agent, provider)
        if not info.get("installed"):
            raise HTTPException(status_code=400, detail=info.get("message") or "本地 Agent 未安装")

        cfg_mod.config.llm.provider = provider
        cfg_mod.config.llm.llm_model = str(body.model or "").strip()
        cfg_mod.save_config()
        invalidate_llm_status_cache()
        clear_observations()
        return {
            "status": "ok",
            "active_provider": provider,
            "model": cfg_mod.config.llm.llm_model or info.get("default_model", ""),
            "agent": info,
        }

    @app.post("/api/cli-agents/run")
    async def cli_agents_run(body: RunAgentTaskRequest) -> Dict[str, Any]:
        provider = str(body.agent or "").strip().lower()
        if not is_cli_agent_provider(provider):
            raise HTTPException(
                status_code=422,
                detail=f"不支持的本地 Agent：{provider}（可选：{', '.join(CLI_AGENT_PROVIDERS)}）",
            )
        try:
            result = await asyncio.to_thread(
                run_agent_task,
                provider,
                body.task,
                workdir=body.workdir,
                allow_write=body.allow_write,
                timeout=body.timeout,
                model=body.model,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except TimeoutError as exc:
            raise HTTPException(status_code=504, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return {"status": "ok" if result["ok"] else "error", **result}
