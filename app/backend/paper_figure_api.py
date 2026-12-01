"""Paper Studio 本机配图 API。由应用组装点统一注册。"""

from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from starlette.datastructures import MutableHeaders
from starlette.requests import ClientDisconnect
from starlette.types import ASGIApp, Receive, Scope, Send

from app.backend.paper_studio_api import _local
from core.figure_advisor import (
    MAX_INPUT_BYTES,
    VENUE_SPECS,
    FigureInputError,
    advise_figure,
    parse_tabular_data,
    render_publication_figure,
)
from core.paths import data_root

_PREFIX = "/api/paper-studio/figures"
_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_MEDIA = {"svg": "image/svg+xml", "pdf": "application/pdf", "py": "text/x-python"}
# JSON 可用六字节转义一个 ASCII 字符，另预留选列及配置字段的空间。
_MAX_BODY = 7 * MAX_INPUT_BYTES + 64 * 1024
_MAX_RENDER_RESPONSE_BYTES = 4 * 1024 * 1024
_STORE_LOCK = Lock()
_LOG = logging.getLogger(__name__)


class _FigureAccess:
    """在反序列化前检查本机来源，并为同一前缀的所有响应禁用缓存。"""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        path = scope.get("path", "")
        raw_path = scope.get("raw_path", b"")
        if scope["type"] != "http" or not (path == _PREFIX or path.startswith(_PREFIX + "/")
                                           or raw_path.startswith(_PREFIX.encode() + b"/")):
            await self.app(scope, receive, send)
            return

        async def no_store(message):
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["Cache-Control"] = "no-store"
            await send(message)

        request = Request(scope, receive)
        try:
            _local(request)
            if request.method == "POST" and path in {_PREFIX + "/advise", _PREFIX + "/render"}:
                raw = bytearray()
                async for chunk in request.stream():
                    if len(raw) + len(chunk) > _MAX_BODY:
                        raise HTTPException(422, "配图请求过大，数据文本最多为 256 KiB。")
                    raw.extend(chunk)
                raw.decode("utf-8", errors="strict")
                body = bytes(raw)

                async def replay():
                    nonlocal body
                    if body is None:
                        return await receive()
                    data, body = body, None
                    return {"type": "http.request", "body": data, "more_body": False}

                await self.app(scope, replay, no_store)
                return
        except ClientDisconnect:
            return
        except UnicodeDecodeError:
            response = JSONResponse({"detail": "请求包含无效的 UTF-8 字符。"}, status_code=422)
            await response(scope, receive, no_store)
            return
        except HTTPException as exc:
            response = JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
            await response(scope, receive, no_store)
            return
        await self.app(scope, receive, no_store)


class _FigureRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request):
            try:
                return await handler(request)
            except RequestValidationError:
                # 解析器错误的 input、loc 和 msg 均可能含有数据原文。
                return JSONResponse({"detail": "配图请求格式无效，请检查数据文本及配置。"}, status_code=422)
            except FigureInputError as exc:
                raise HTTPException(422, str(exc)) from None
            except HTTPException:
                raise
            except Exception as exc:
                _LOG.error("配图请求执行失败 (%s)", type(exc).__name__)
                return JSONResponse({"detail": "配图请求执行失败。"}, status_code=500)

        return handle


class _AdviceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    raw_text: Annotated[str, Field(max_length=MAX_INPUT_BYTES)]
    goal: Literal["compare_groups", "trend_over_steps", "distribution", "correlation", "ablation", "matrix_heatmap"]
    venue: Literal["neurips", "icml", "cvpr", "ieee", "nature", "chinese_core"] = "neurips"
    column: Literal["single", "double"] = "single"
    requested_chart: str | None = None
    palette: str | None = None
    x_col: str | None = None
    y_col: str | None = None
    group_col: str | None = None
    error_col: str | None = None
    y_truncated: StrictBool = False
    dual_y: StrictBool = False


class _RenderRequest(_AdviceRequest):
    chart: str | None = None
    title: Annotated[str, Field(max_length=300)] = ""
    error_mode: Literal["none", "sd", "sem", "ci95", "provided"] = "sd"
    grayscale_preview: StrictBool = False
    allow_override: StrictBool = False


def _directory() -> Path:
    base = data_root().resolve()
    paper_studio = base / "paper_studio"
    folder = paper_studio / "figures"
    if paper_studio.is_symlink() or folder.is_symlink() or folder.resolve() != folder:
        raise HTTPException(404, "配图文件不存在。")
    return folder


def _files(folder, figure_id):
    return {ext: folder / f"{figure_id}.{ext}" for ext in _MEDIA}


def _publish(figure_id, rendered):
    contents = {"svg": rendered["svg"].encode("utf-8"), "pdf": rendered["pdf_bytes"],
                "py": rendered["matplotlib_script"].encode("utf-8")}
    try:
        with _STORE_LOCK:
            folder = _directory()
            folder.mkdir(parents=True, exist_ok=True)
            files = _files(folder, figure_id)
            published = []
            try:
                with TemporaryDirectory(prefix=".figure-", dir=folder) as staging:
                    for ext, content in contents.items():
                        temp = Path(staging) / ext
                        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                        with os.fdopen(fd, "wb") as handle:
                            handle.write(content)
                            handle.flush()
                            os.fsync(handle.fileno())
                    for ext, target in files.items():
                        os.replace(Path(staging) / ext, target)
                        published.append(target)
            except OSError:
                for target in published:
                    target.unlink(missing_ok=True)
                raise
    except (OSError, RuntimeError):
        raise HTTPException(503, "无法写入本地配图文件。") from None


def _render_response(payload):
    # 在写文件前按实际的 UTF-8 JSON 字节数计量。超限时不创建任何导出文件。
    encoder = json.JSONEncoder(ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    body = bytearray()
    message = "配图响应超出大小上限，请减少数据、缩短标签或分图。"
    for part in encoder.iterencode(payload):
        remaining = _MAX_RENDER_RESPONSE_BYTES - len(body)
        if len(part) > remaining:
            raise HTTPException(422, message)
        chunk = part.encode("utf-8")
        if len(chunk) > remaining:
            raise HTTPException(422, message)
        body.extend(chunk)
    return Response(bytes(body), media_type="application/json")


def register_paper_figure_routes(app: FastAPI) -> None:
    routes = APIRouter(prefix=_PREFIX, route_class=_FigureRoute)

    @routes.post("/advise")
    def advise(body: _AdviceRequest):
        profile = parse_tabular_data(body.raw_text)
        fields = {"x_col", "y_col", "group_col", "error_col"} & body.model_fields_set
        advice = advise_figure(profile, body.goal, body.requested_chart, body.palette,
                               body.y_truncated, body.dual_y, columns={key: getattr(body, key) for key in fields})
        # 剖析返回列统计和样本量。原始行留在请求端。
        profile.pop("rows")
        return {"profile": profile, **advice, "venue": VENUE_SPECS[body.venue],
                "width_in": VENUE_SPECS[body.venue][body.column]}

    @routes.post("/render")
    def render(body: _RenderRequest):
        figure_id = uuid4().hex
        result = render_publication_figure({**body.model_dump(exclude_unset=True), "figure_id": figure_id})
        if "error" in result:
            return JSONResponse(result, status_code=422)
        downloads = {ext: f"{_PREFIX}/{figure_id}.{ext}" for ext in _MEDIA}
        payload = {key: value for key, value in result.items() if key != "pdf_bytes"}
        response = _render_response({"figure_id": figure_id, "download_urls": downloads, **payload})
        _publish(figure_id, result)
        return response

    @routes.get("/{fig_id}.{ext}")
    def download(fig_id: str, ext: str):
        if not _ID.fullmatch(fig_id):
            raise HTTPException(422, "图 ID 格式无效。")
        if ext not in _MEDIA:
            raise HTTPException(404, "配图文件不存在。")
        try:
            with _STORE_LOCK:
                folder = _directory()
                files = _files(folder, fig_id)
                # 只有三份均发布成功的 ID 对下载端可见。
                if any(path.is_symlink() or path.resolve().parent != folder or not path.is_file()
                       for path in files.values()):
                    raise HTTPException(404, "配图文件不存在。")
        except (OSError, RuntimeError):
            raise HTTPException(404, "配图文件不存在。") from None
        headers = {"X-Content-Type-Options": "nosniff"}
        if ext == "svg":
            headers["Content-Security-Policy"] = "sandbox; default-src 'none'"
        return FileResponse(files[ext], filename=files[ext].name, media_type=_MEDIA[ext], headers=headers)

    app.include_router(routes)
    app.add_middleware(_FigureAccess)
