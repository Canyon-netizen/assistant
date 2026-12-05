"""Codex 官方登录与云端 API 连接预设。"""
from __future__ import annotations

from app.backend.config import _safe_client_error

import webbrowser
from ipaddress import ip_address
from typing import Literal

from fastapi import Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from core import codex_app_server as codex
from core.cli_agents import find_agent_binary

_PRESETS = (
    ("openai_official", "OpenAI", "openai", "https://api.openai.com/v1",
     ("gpt-5.4-mini", "gpt-5.4"), "使用 OpenAI API Key，API 用量独立于 ChatGPT 订阅计费。"),
    ("deepseek", "DeepSeek", "openai", "https://api.deepseek.com",
     ("deepseek-flash", "deepseek-v4-pro"), "使用 DeepSeek 开放平台的 API Key。"),
    ("minimax_api", "MiniMax API", "openai", "https://api.minimax.io/v1",
     ("MiniMax-M3.1-Flash", "MiniMax-M3"), "使用 MiniMax 开放平台的 API Key。"),
    ("anthropic", "Anthropic", "anthropic", "https://api.anthropic.com",
     ("claude-sonnet-5-5", "claude-opus-5-5"), "使用 Claude Console 的 API Key。"),
    ("gemini_compat", "Gemini（OpenAI 兼容）", "openai",
     "https://generativelanguage.googleapis.com/v1beta/openai",
     ("gemini-4-hydrogen",), "使用 Google AI Studio 的 Gemini API Key。"),
    ("openrouter", "OpenRouter", "openai", "https://openrouter.ai/api/v1",
     ("openrouter/auto",), "使用 OpenRouter 的 API Key。"),
)
_NOT_INSTALLED = "本机未安装 Codex CLI"
_AUTH_ERRORS = (codex.CodexAppServerError, TimeoutError)


class _LoginStart(BaseModel):
    mode: Literal["browser", "device_code"] = "browser"
    open_browser: bool = False


class _LoginCancel(BaseModel):
    login_id: str = Field(min_length=1)


def _local(request: Request, response: Response) -> None:
    no_store = {"Cache-Control": "no-store"}
    peer = request.client.host if request.client else ""
    try:
        host = request.url.hostname
        local = (host == "testserver" if peer == "testclient"
                 else ip_address(peer).is_loopback and host in {"localhost", "127.0.0.1", "::1"})
    except ValueError:
        local = False
    if (not local
            or any(origin != f"{request.url.scheme}://{request.url.netloc}"
                   for origin in request.headers.getlist("origin"))
            or any(site.lower() in {"cross-site", "same-site"} for site in request.headers.getlist("sec-fetch-site"))
            or "forwarded" in request.headers or "x-forwarded-for" in request.headers):
        raise HTTPException(403, "Codex 账号接口仅供本机同源页面使用", headers=no_store)
    response.headers.update(no_store)


def _status(binary, *, result=None, refresh=False, error=""):
    body = {
        "status": "ok", "installed": bool(binary), "signed_in": False,
        "auth_type": "", "email": "", "plan_type": "", "models": [], "message": "",
    }
    if not binary:
        return dict(body, status="unavailable", message=_NOT_INSTALLED)
    if error:
        return dict(body, status="error", message=error)
    if result is None:
        try:
            result = codex.read_openai_account(binary, refresh=refresh)
        except _AUTH_ERRORS:
            return dict(body, status="error", message="无法读取 Codex 登录状态")
    account = result.get("account")
    if account is None:
        return dict(body, message="Codex CLI 尚未登录")
    body.update(
        signed_in=True, auth_type=account.get("type", ""),
        email=account.get("email", ""), plan_type=account.get("planType", ""),
    )
    try:
        body["models"] = codex.list_openai_models(binary)
    except _AUTH_ERRORS:
        body["message"] = "已登录 Codex CLI，暂时无法读取模型清单"
    return body


def register_openai_auth_routes(app) -> None:
    local_only = [Depends(_local)]

    @app.get("/api/auth/openai/status", dependencies=local_only)
    def openai_status(refresh: bool = False):
        return _status(find_agent_binary("codex_cli"), refresh=refresh)

    @app.post("/api/auth/openai/login/start", dependencies=local_only)
    def openai_login_start(body: _LoginStart):
        binary = find_agent_binary("codex_cli")
        if not binary:
            return {"status": "unavailable", "message": _NOT_INSTALLED}
        try:
            result = codex.start_openai_login(binary, mode=body.mode)
        except codex.CodexAppServerError as exc:
            return {"status": "error", "message": _safe_client_error(exc)}
        except TimeoutError:
            return {"status": "error", "message": "启动 Codex 登录超时"}
        if body.open_browser:
            url = result["auth_url"] or result["verification_url"]
            try:
                webbrowser.open(url)
            except (webbrowser.Error, OSError):
                pass
        return {"status": "ok", **result}

    @app.get("/api/auth/openai/login/poll/{login_id}", dependencies=local_only)
    def openai_login_poll(login_id: str):
        return codex.poll_openai_login(login_id)

    @app.post("/api/auth/openai/login/cancel", dependencies=local_only)
    def openai_login_cancel(body: _LoginCancel):
        return codex.cancel_openai_login(body.login_id)

    @app.post("/api/auth/openai/logout", dependencies=local_only)
    def openai_logout():
        binary = find_agent_binary("codex_cli")
        if not binary:
            return _status(binary)
        try:
            result = codex.logout_openai_account(binary)
        except _AUTH_ERRORS:
            return _status(binary, error="无法确认 Codex 退出登录状态")
        return _status(binary, result=result)

    @app.get("/api/llm/presets")
    def llm_presets():
        return {"status": "ok", "presets": [
            {"id": key, "label": label, "provider": provider, "base_url": url,
             "model": models[0], "models": list(models), "auth_note": auth_note}
            for key, label, provider, url, models, auth_note in _PRESETS
        ]}
