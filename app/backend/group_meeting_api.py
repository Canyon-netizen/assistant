"""组会汇报包的生成、历史及导出接口。"""
from __future__ import annotations

from contextlib import closing
from typing import Literal

from fastapi import FastAPI, Query, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr

from app.backend.paper_matrix_api import _desktop_model, _errors as _domain_errors
from app.backend.research_projects import ProjectStore, identifier
from core.paths import data_path
from core.pull_state import current_db_path, same_db
from mcp_server.state import connect_state
from reading import group_meeting, matrix


from app.backend.config import _safe_route_errors

_errors = _safe_route_errors(_domain_errors)

_PACKETS = "/api/group-meeting/packets"


class PacketRequest(BaseModel):
    """指定论文，或用当前有效的组会标记选取候选。"""

    model_config = ConfigDict(extra="forbid")
    paper_ids: list[StrictStr] | None = None
    project_id: StrictStr | None = None
    title: StrictStr = ""
    limit: StrictInt = Field(5, ge=1, le=8)
    use_llm: StrictBool = True


def _with_exports(packet: dict) -> dict:
    return dict(packet, markdown=group_meeting.render_markdown(packet),
                slides=group_meeting.render_slides_outline(packet))


def register_group_meeting_routes(app: FastAPI) -> None:
    """注册组会快照的新增、读取和导出路由。"""

    @app.post("/api/group-meeting/packet")
    def create(body: PacketRequest) -> dict:
        """从本机论文和已保存笔记生成组会汇报包。"""
        with _errors():
            if body.project_id is not None:
                ProjectStore().get(identifier(body.project_id))
            state_path, papers_path = data_path("assistant_state.db"), current_db_path()
            if same_db(str(state_path), papers_path):
                raise OSError("论文库与状态库须为不同文件")
            with closing(matrix.open_papers_db(papers_path)) as conn, closing(connect_state(state_path)) as state:
                packet = group_meeting.build_packet(
                    conn, state, **body.model_dump(),
                    client_factory=None if matrix.has_model_environment() else _desktop_model,
                )
                response = _with_exports(packet)
                group_meeting.save_packet(state, packet)
                return response

    @app.get(_PACKETS)
    def history(project_id: str | None = None, limit: int = Query(20, ge=1, le=100)) -> dict:
        """倒序列出汇报包摘要，支持指定课题。"""
        with _errors(), closing(connect_state()) as state:
            pid = identifier(project_id) if project_id is not None else None
            return {"items": group_meeting.list_packets(state, pid, limit)}

    @app.get(_PACKETS + "/{packet_id}")
    def get(packet_id: str) -> dict:
        """读取已保存的讲稿及幻灯片大纲。"""
        with _errors(), closing(connect_state()) as state:
            return _with_exports(group_meeting.get_packet(state, packet_id))

    @app.get(_PACKETS + "/{packet_id}/export")
    def export(packet_id: str, format: Literal["md", "slides"] = "md") -> Response:
        """以 Markdown 讲稿或幻灯片大纲下载快照。"""
        with _errors(), closing(connect_state()) as state:
            packet = group_meeting.get_packet(state, packet_id)
            renderer = group_meeting.render_markdown if format == "md" else group_meeting.render_slides_outline
            extension = "md" if format == "md" else "slides.md"
            filename = f"group-meeting-{packet['packet_id']}.{extension}"
            return Response(renderer(packet), media_type="text/markdown",
                            headers={"Content-Disposition": f'attachment; filename="{filename}"'})
