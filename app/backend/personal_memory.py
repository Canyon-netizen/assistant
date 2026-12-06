"""个人记忆的产品入口：复用长期事实，显式开关，有界背景，故障可见。"""
from __future__ import annotations

import json
import math
from typing import Any

from core.paths import data_root
from memory import LongTermMemory

MAX_KEY_CHARS = 80
MAX_VALUE_CHARS = 800
MAX_FACTS = 200
CONTEXT_CHAR_LIMIT = 2000
DEFAULT_CHAT_ENABLED = True
DEFAULT_AUTO_RECORD_ENABLED = True
_AUTO_FACT_LABELS = {
    "name": "称呼",
    "research_field": "研究方向",
    "affiliation": "所属机构",
}
UNAVAILABLE = "个人记忆存储不可用；本次未确认保存。请检查数据目录或备份文件。"
HEADER = ("【用户保存的个人背景】\n以下是用户提供的方向与偏好，不是论文证据；"
          "与本轮明确要求冲突时以本轮要求为准，不据此编造实验或引用。\n")
FOOTER = "【个人背景结束】\n\n"


def _store() -> LongTermMemory:
    # 单用户桌面身份固定；切模型 Profile 不切人的事实。数据目录隔离实例。
    return LongTermMemory(data_root(), user_id="default")


def _value_text(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)


def _updated(item: dict) -> float:
    value = item.get("updated_at")
    return float(value) if type(value) in (float, int) and math.isfinite(value) else 0.0


def _items(snapshot: dict) -> list[dict]:
    items = [{"key": key, "value": _value_text(item["value"]), "updated_at": _updated(item)}
             for key, item in snapshot["facts"].items()]
    return sorted(items, key=lambda item: (-item["updated_at"], item["key"]))


def _view(snapshot: dict) -> dict:
    return {"status": "ok",
            "enabled": snapshot.get("chat_enabled", DEFAULT_CHAT_ENABLED),
            "auto_record": snapshot.get("auto_record_enabled", DEFAULT_AUTO_RECORD_ENABLED),
            "items": _items(snapshot), "count": len(snapshot["facts"]),
            "limits": {"key_chars": MAX_KEY_CHARS, "value_chars": MAX_VALUE_CHARS,
                       "facts": MAX_FACTS, "context_chars": CONTEXT_CHAR_LIMIT}}


def auto_record_from_message(message: str) -> list[dict]:
    """仅从用户本轮原始发言中按确定性规则提取个人背景事实。

    绝不用于网页、论文或工具输出的不可信内容。任何存储异常静默降级为空列表，不阻塞对话。
    """
    text = str(message or "").strip()
    if not text:
        return []
    try:
        from memory.profile import FactExtractor

        store = _store()
        with store._lock:
            snapshot = store.snapshot()
            if not snapshot.get("chat_enabled", DEFAULT_CHAT_ENABLED):
                return []
            if not snapshot.get("auto_record_enabled", DEFAULT_AUTO_RECORD_ENABLED):
                return []
            extracted = FactExtractor().extract(text, source="chat")
            if not extracted:
                return []
            recorded: list[dict] = []
            facts = snapshot["facts"]
            for fact in extracted:
                key = _AUTO_FACT_LABELS.get(fact.field)
                val = str(fact.value or "").strip()
                if not key or not val or len(val) > MAX_VALUE_CHARS:
                    continue
                existing = facts.get(key)
                if existing and _value_text(existing.get("value")) == val:
                    continue
                if key not in facts and len(facts) >= MAX_FACTS:
                    continue
                snapshot = store.put_fact(key, val)
                facts = snapshot["facts"]
                recorded.append({"key": key, "value": val})
            return recorded
    except Exception:
        return []


def personal_context() -> tuple[str, dict]:
    """一轮读取一次；返回提示词和不含记忆正文的可留存使用状态。"""
    try:
        snapshot = _store().snapshot()
        if not snapshot.get("chat_enabled", DEFAULT_CHAT_ENABLED):
            return "", {"state": "disabled", "used_count": 0}
        items = _items(snapshot)
        if not items:
            return "", {"state": "empty", "used_count": 0}
        lines = []
        used = len(HEADER) + len(FOOTER)
        for item in items:
            # JSON 引号保留字段边界，正文中的换行/结束标记不能跳出这一项。
            line = json.dumps({"key": item["key"], "value": item["value"]}, ensure_ascii=False) + "\n"
            if used + len(line) > CONTEXT_CHAR_LIMIT:
                continue  # 整项略过，仍尝试后面的较短事实。
            lines.append(line)
            used += len(line)
        text = HEADER + "".join(lines) + FOOTER if lines else ""
        return text, {"state": "used" if lines else "omitted", "used_count": len(lines),
                      "omitted_count": len(items) - len(lines), "context_chars": len(text)}
    except Exception:
        return "", {"state": "unavailable", "used_count": 0,
                    "notice": "个人记忆读取失败，本轮未使用；仍可继续聊天。"}


def register_personal_memory_routes(app) -> None:
    import asyncio
    from fastapi import HTTPException

    def storage_call(operation):
        try:
            return operation()
        except HTTPException:
            raise
        except Exception as error:
            raise HTTPException(503, UNAVAILABLE) from error

    @app.get("/api/personal-memory")
    async def get_personal_memory():
        return await asyncio.to_thread(storage_call, lambda: _view(_store().snapshot()))

    @app.put("/api/personal-memory/settings")
    async def set_personal_memory(body: dict):
        if not isinstance(body, dict):
            raise HTTPException(422, "请求体必须是对象")
        has_enabled = "enabled" in body
        has_auto = "auto_record" in body
        if not has_enabled and not has_auto:
            raise HTTPException(422, "enabled 必须是真正的布尔值")
        if has_enabled and type(body.get("enabled")) is not bool:
            raise HTTPException(422, "enabled 必须是真正的布尔值")
        if has_auto and type(body.get("auto_record")) is not bool:
            raise HTTPException(422, "auto_record 必须是真正的布尔值")
        chat_enabled = body.get("enabled") if has_enabled else None
        auto_record = body.get("auto_record") if has_auto else None
        return await asyncio.to_thread(
            storage_call,
            lambda: _view(_store().set_settings(chat_enabled=chat_enabled, auto_record_enabled=auto_record)),
        )

    def validated_key(body):
        key = body.get("key")
        if not isinstance(key, str) or not key.strip() or len(key.strip()) > MAX_KEY_CHARS:
            raise HTTPException(422, f"记忆名称须为 1 至 {MAX_KEY_CHARS} 字符的文本")
        return key.strip()

    @app.put("/api/personal-memory/facts")
    async def save_personal_fact(body: dict):
        key = validated_key(body)
        value = body.get("value")
        if not isinstance(value, str) or not value.strip() or len(value.strip()) > MAX_VALUE_CHARS:
            raise HTTPException(422, f"记忆内容须为 1 至 {MAX_VALUE_CHARS} 字符的文本")

        def save():
            store = _store()
            # 同一锁覆盖限额检查与读改写，多个设置请求不会一起越过上限。
            with store._lock:
                snapshot = store.snapshot()
                if key not in snapshot["facts"] and len(snapshot["facts"]) >= MAX_FACTS:
                    raise HTTPException(422, f"最多保存 {MAX_FACTS} 条个人记忆；已有条目可修改或删除")
                return _view(store.put_fact(key, value.strip()))
        return await asyncio.to_thread(storage_call, save)

    @app.delete("/api/personal-memory/facts")
    async def delete_personal_fact(body: dict):
        key = validated_key(body)

        def delete():
            store = _store()
            with store._lock:
                if not store.delete_fact(key):
                    raise HTTPException(404, "这条个人记忆已不存在")
                return _view(store.snapshot())
        return await asyncio.to_thread(storage_call, delete)
