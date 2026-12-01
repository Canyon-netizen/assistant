"""多方案工作台路由，由应用显式注册。"""
from __future__ import annotations

from dataclasses import asdict
from ipaddress import ip_address
from typing import Annotated, Literal, Optional

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field, StringConstraints

from core.multi_option import PROPOSAL_PRESETS, SINGLE_MODE, MultiOptionEngine, format_adopted_prompt


class _Model(BaseModel):
    provider: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
    model: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200,
                                            pattern=r"^(?:[^-\x00-\x1f\x7f][^\x00-\x1f\x7f]*)?$")]


class _Generate(BaseModel):
    prompt: str = Field(min_length=1, max_length=12000)
    num_options: int = Field(default=3, ge=2, le=4, strict=True)
    preset: str = "general"
    mode: Literal["single_model_diverse", "multi_model_parallel"] = SINGLE_MODE
    models: list[_Model] | None = Field(default=None, min_length=2, max_length=4)
    context: str = Field(default="", max_length=20000)
    project_id: str = ""
    session_id: str = ""


class _Select(BaseModel):
    option_id: str = Field(min_length=1)
    note: str = ""


class _Synthesize(BaseModel):
    option_ids: list[str] = Field(min_length=2)
    instruction: str = ""


def _local_browser(request: Request) -> None:
    # 桌面服务的通用 CORS 设置允许跨站访问，科研草稿和模型调用需要同源保护。
    peer = request.client.host if request.client else ""
    host = request.url.hostname
    origin = request.headers.get("origin")
    in_process = peer == "testclient" and host == "testserver"
    try:
        loopback = ip_address(peer).is_loopback and host in {"localhost", "127.0.0.1", "::1"}
    except ValueError:
        loopback = False
    if (not (in_process or loopback)
            or (origin is not None and origin != f"{request.url.scheme}://{request.url.netloc}")
            or request.headers.get("sec-fetch-site") in {"cross-site", "same-site"}
            or "forwarded" in request.headers or "x-forwarded-for" in request.headers):
        raise HTTPException(403, "多方案工作台仅供本机同源页面使用")


def register_multi_option_routes(app: FastAPI, *, engine: Optional[MultiOptionEngine] = None) -> None:
    """注册生成、采纳、融合及历史查询接口。"""
    engine = engine if engine is not None else MultiOptionEngine()
    router = APIRouter(prefix="/api/proposals", tags=["多方案工作台"], dependencies=[Depends(_local_browser)])

    @router.get("/presets")
    def presets(response: Response):
        response.headers["Cache-Control"] = "no-store"
        return {"presets": PROPOSAL_PRESETS}

    @router.post("/generate")
    def generate(body: _Generate):
        try:
            return asdict(engine.generate(**body.model_dump()))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(503, str(exc)) from exc

    @router.get("/history")
    def history(response: Response, limit: int = Query(20, ge=1, le=100), project_id: str = ""):
        response.headers["Cache-Control"] = "no-store"
        return [asdict(proposal) for proposal in engine.store.list_recent(limit, project_id)]

    @router.get("/{proposal_id}")
    def detail(proposal_id: str, response: Response):
        proposal = engine.store.get(proposal_id)
        if proposal is None:
            raise HTTPException(404, "方案记录不存在")
        response.headers["Cache-Control"] = "no-store"
        return asdict(proposal)

    @router.post("/{proposal_id}/select")
    def select(proposal_id: str, body: _Select):
        try:
            proposal = engine.select_option(proposal_id, body.option_id, body.note)
        except KeyError as exc:
            raise HTTPException(404, exc.args[0]) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        selected = next(option for option in proposal.options if option.option_id == body.option_id)
        return {"status": "ok", "proposal": asdict(proposal), "selected_option": asdict(selected),
                "adopted_prompt": format_adopted_prompt(selected)}

    @router.post("/{proposal_id}/synthesize")
    def synthesize(proposal_id: str, body: _Synthesize):
        try:
            synthesis = engine.synthesize_options(proposal_id, body.option_ids, body.instruction)
        except KeyError as exc:
            raise HTTPException(404, exc.args[0]) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(503, str(exc)) from exc
        return {"status": "ok", "proposal_id": proposal_id, "synthesis": synthesis}

    app.include_router(router)
