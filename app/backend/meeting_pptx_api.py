"""组会 PPT 的本机模板、版本历史和下载接口。"""
from __future__ import annotations

from app.backend.config import _safe_client_error

from contextlib import closing
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr

from app.backend.latex_audit_api import _local_browser
from app.backend.paper_matrix_api import _desktop_model, _errors as _domain_errors
from app.backend.research_projects import ProjectStore, identifier
from core.paths import data_path
from core.pull_state import current_db_path, same_db
from mcp_server.state import connect_state
from reading import matrix, meeting_pptx


from app.backend.config import _safe_route_errors

_errors = _safe_route_errors(_domain_errors)

_API = "/api/group-meeting/pptx"
_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
_PRIVATE = {"Cache-Control": "no-store"}


class InspectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    template_path: StrictStr


class GenerateRequest(InspectRequest):
    paper_ids: list[StrictStr] | None = None
    project_id: StrictStr | None = None
    title: StrictStr = ""
    presenter: StrictStr = ""
    date_str: StrictStr = ""
    instructions: StrictStr = ""
    progress: StrictStr | dict[str, Any] | None = None
    progress_path: StrictStr | None = None
    figure_map: dict[str, StrictStr | list[StrictStr]] | list[StrictStr] | None = None
    output_path: StrictStr | None = None
    limit: StrictInt = Field(5, ge=1, le=8)
    use_llm: StrictBool = True


class ReviseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    instructions: StrictStr
    output_path: StrictStr | None = None
    use_llm: StrictBool = True


def _model_factory():
    return None if matrix.has_model_environment() else _desktop_model


def _sanitize_model_note(note: Any) -> str:
    """将模型降级原因收敛为受控静态文案，避免向 HTTP 客户端暴露原始异常文本。"""
    text = str(note or "")
    if "已关闭模型" in text:
        return "已关闭模型"
    if "离线" in text:
        return "模型当前不可用，已使用离线确定性版式。"
    if "模板顺序" in text:
        return "模型输出未保持模板顺序，已使用离线确定性版式。"
    if "论文 ID" in text:
        return "模型输出包含未知论文 ID，已使用离线确定性版式。"
    if "未出现的实验数字" in text:
        return "模型输出包含未在原文出现的实验数字，已使用离线确定性版式。"
    return "模型计划未通过校验或暂不可用，已自动使用离线确定性版式。"


def _sanitize_plan(plan: Any) -> dict[str, Any]:
    if not isinstance(plan, dict):
        return {}
    clean: dict[str, Any] = {
        "cover": plan.get("cover"),
        "slides": plan.get("slides"),
        "template_outline": plan.get("template_outline"),
        "progress_context": plan.get("progress_context"),
    }
    if "progress_order" in plan:
        clean["progress_order"] = plan["progress_order"]
    if "instruction_note" in plan:
        clean["instruction_note"] = plan["instruction_note"]
    if "evidence_numbers" in plan:
        clean["evidence_numbers"] = plan["evidence_numbers"]
    if "model_note" in plan:
        clean["model_note"] = _sanitize_model_note(plan.get("model_note"))
    return clean


def _sanitize_deck(deck: dict) -> dict:
    return {
        "deck_id": deck.get("deck_id"),
        "parent_deck_id": deck.get("parent_deck_id"),
        "revision": deck.get("revision"),
        "project_id": deck.get("project_id"),
        "title": deck.get("title"),
        "presenter": deck.get("presenter"),
        "date_str": deck.get("date_str"),
        "paper_ids": deck.get("paper_ids"),
        "mode": deck.get("mode"),
        "model": deck.get("model"),
        "template_path": deck.get("template_path"),
        "output_path": deck.get("output_path"),
        "created_at": deck.get("created_at"),
        "slide_count": deck.get("slide_count"),
        "slides_summary": deck.get("slides_summary"),
        "deck_plan": _sanitize_plan(deck.get("deck_plan")),
        "qa_report": deck.get("qa_report"),
    }


def _result(deck: dict) -> dict:
    clean = _sanitize_deck(deck)
    return {"deck": clean, "qa_report": clean["qa_report"]}


def register_meeting_pptx_routes(app: FastAPI) -> None:
    router = APIRouter(prefix=_API, dependencies=[Depends(_local_browser)])

    @router.post("/inspect")
    def inspect(body: InspectRequest, response: Response) -> dict:
        response.headers.update(_PRIVATE)
        with _errors():
            try:
                return meeting_pptx.inspect_template(body.template_path)
            except FileNotFoundError as exc:
                raise LookupError(_safe_client_error(exc)) from exc

    @router.post("/generate")
    def generate(body: GenerateRequest, response: Response) -> dict:
        response.headers.update(_PRIVATE)
        with _errors():
            if body.project_id is not None:
                ProjectStore().get(identifier(body.project_id))
            state_path, papers_path = data_path("assistant_state.db"), current_db_path()
            if same_db(str(state_path), papers_path):
                raise ValueError("论文库与状态库须为不同文件")
            try:
                with closing(matrix.open_papers_db(papers_path)) as conn, closing(connect_state(state_path)) as state:
                    return _result(meeting_pptx.generate_meeting_pptx(
                        conn, state, **body.model_dump(), client_factory=_model_factory(),
                    ))
            except FileNotFoundError as exc:
                raise LookupError(_safe_client_error(exc)) from exc

    @router.post("/{deck_id}/revise")
    def revise(deck_id: str, body: ReviseRequest, response: Response) -> dict:
        response.headers.update(_PRIVATE)
        with _errors(), closing(connect_state()) as state:
            try:
                return _result(meeting_pptx.revise_meeting_pptx(
                    state, deck_id=deck_id, **body.model_dump(), client_factory=_model_factory(),
                ))
            except FileNotFoundError as exc:
                raise LookupError(_safe_client_error(exc)) from exc

    @router.get("")
    def history(response: Response, project_id: str | None = None, limit: int = Query(20, ge=1, le=100)) -> dict:
        response.headers.update(_PRIVATE)
        with _errors(), closing(connect_state()) as state:
            return {"items": meeting_pptx.list_decks(state, identifier(project_id) if project_id is not None else None, limit)}

    @router.get("/{deck_id}")
    def detail(deck_id: str, response: Response) -> dict:
        response.headers.update(_PRIVATE)
        with _errors(), closing(connect_state()) as state:
            return _sanitize_deck(meeting_pptx.get_deck(state, deck_id))

    @router.get("/{deck_id}/download")
    def download(deck_id: str) -> FileResponse:
        with _errors(), closing(connect_state()) as state:
            deck = meeting_pptx.get_deck(state, deck_id)
            path = Path(deck["output_path"])
            if path.suffix.lower() != ".pptx" or path.resolve() != path or not path.is_file():
                raise HTTPException(404, "该版本的 PPTX 文件已移动或删除")
            return FileResponse(path, media_type=_MEDIA_TYPE, filename=path.name, headers=_PRIVATE)

    app.include_router(router)
