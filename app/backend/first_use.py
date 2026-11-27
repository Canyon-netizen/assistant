"""A-016-2：持久化首次配置，不把空论文库、已存配置或模型元数据当成同一状态。"""
import json
import sqlite3
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from app.backend import config as cfg


def model_url(value):
    if not isinstance(value, str):
        raise ValueError("模型服务地址须为文本")
    value = value.strip().rstrip("/")
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
        raise ValueError("请填写完整的 HTTP/HTTPS 模型服务地址，不含密钥或查询参数")
    try:
        parts.port
    except ValueError as exc:
        raise ValueError("模型服务端口无效") from exc
    return value


def setup_summary(state, db_path):
    status = state.get("setup_status")
    if state.get("state_status") == "unavailable":
        return {"status": "unavailable", "should_open": False, "reason": state.get("reason", "引导状态不可读")}
    if status in ("completed", "skipped"):
        return {"status": status, "should_open": False, "reason": ""}
    if status is not None:
        return {"status": "unavailable", "should_open": False, "reason": "引导完成状态无法判读"}
    # 兼容旧安装：已有论文或用户手动填写过模型配置时，不再弹首启模态框。
    llm = cfg.config.llm
    if state.get("step") == "done" or any(getattr(llm, key, "") for key in ("llm_base_url", "llm_model", "llm_api_key")):
        return {"status": "legacy", "should_open": False, "reason": "已有设置，可从设置重新打开引导"}
    path = Path(db_path)
    if path.exists():
        try:
            with sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True) as conn:
                count = conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
            if count:
                return {"status": "legacy", "should_open": False, "reason": "已有论文，可从设置重新打开引导"}
        except (OSError, sqlite3.Error) as exc:
            return {"status": "unavailable", "should_open": False, "reason": f"论文库状态不可读：{type(exc).__name__}"}
    return {"status": "new", "should_open": True, "reason": ""}


def configure(payload):
    provider = payload.get("provider")
    if provider not in ("ollama", "openai"):
        raise ValueError("请选择 Ollama 或 OpenAI 兼容服务")
    base = model_url(payload.get("llm_base_url", ""))
    model = payload.get("llm_model", "")
    if not isinstance(model, str) or not model.strip() or len(model) > 500 or any(ord(c) < 32 for c in model):
        raise ValueError("请选择或填写模型名称")
    model = model.strip()
    updates = {"provider": provider, "llm_base_url": base, "llm_model": model}
    if provider == "ollama":
        updates["ollama_model"] = model
    else:
        key = payload.get("llm_api_key")
        if key is not None:
            if not isinstance(key, str) or not key.strip() or cfg.is_masked(key):
                raise ValueError("请输入 API Key")
            updates["llm_api_key"] = key.strip()
        elif not (cfg.config.llm.provider == provider and cfg.config.llm.llm_base_url.rstrip("/") == base and cfg.config.llm.llm_api_key):
            raise ValueError("新服务地址需要填写 API Key，不能沿用其他服务的密钥")
    applied = cfg.apply_flat_updates(updates)
    settings = cfg.mask_secrets({**cfg._model_dict(cfg.config.general), **cfg._model_dict(cfg.config.llm)})
    return {"status": "ok", "applied": applied, "settings": settings}


def ollama_models(value):
    base = model_url(value)
    if base.endswith("/v1"):
        base = base[:-3]
    request = urllib.request.Request(base + "/api/tags", headers={"Accept": "application/json"})
    deadline = time.monotonic() + 3
    chunks, size = [], 0
    with urllib.request.urlopen(request, timeout=3) as response:
        while True:
            if time.monotonic() >= deadline:
                raise TimeoutError("模型列表读取超过时间上限")
            chunk = response.read1(min(8192, 1024 * 1024 + 1 - size))
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
            if size > 1024 * 1024:
                raise ValueError("模型列表超过读取上限")
    raw = b"".join(chunks)
    if len(raw) > 1024 * 1024:
        raise ValueError("模型列表超过读取上限")
    data = json.loads(raw)
    if not isinstance(data, dict) or not isinstance(data.get("models"), list):
        raise ValueError("模型服务没有返回可判读的模型列表")
    models = []
    for item in data["models"]:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str) or not item["name"].strip():
            raise ValueError("模型列表条目不完整")
        size = item.get("size")
        models.append({"name": item["name"], "size": size if isinstance(size, (int, float)) and size >= 0 else None})
    return {"status": "ok", "models": models, "url": base}


def register_first_use_routes(app):
    from fastapi import HTTPException
    import asyncio

    @app.post("/onboarding/configure")
    def save_first_use_config(body: dict):
        try:
            return configure(body)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except OSError as exc:
            raise HTTPException(503, str(exc)) from exc

    @app.post("/onboarding/complete")
    def complete_first_use(body: dict):
        from app.backend.onboarding import set_state
        outcome = body.get("outcome")
        if outcome not in ("completed", "skipped"):
            raise HTTPException(422, "完成状态须为 completed 或 skipped")
        try:
            state = set_state(setup_status=outcome)
            return {"status": "ok", "setup_status": state["setup_status"]}
        except (OSError, ValueError) as exc:
            raise HTTPException(503, f"引导状态未保存：{type(exc).__name__}") from exc

    @app.get("/onboarding/models")
    async def first_use_models(url: str = "http://localhost:11434"):
        try:
            model_url(url)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        try:
            return await asyncio.wait_for(asyncio.to_thread(ollama_models, url), timeout=4)
        except (OSError, ValueError) as exc:
            raise HTTPException(503, f"模型列表读取失败：{type(exc).__name__}: {exc}") from exc
