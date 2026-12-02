"""飞书离线消息筛选与共享去重游标。"""
from __future__ import annotations

import json
import logging
import threading
import time

from core.file_io import atomic_json_write
from core.paths import data_root

DEFAULT_CATCHUP_WINDOW_SEC = 86400
DEFAULT_MAX_BATCH = 10
_MAX_PROCESSED_PER_CHAT = 200
_MAX_CHATS = 200
logger = logging.getLogger(__name__)


def _read_object(path):
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, RecursionError):
        logger.warning("无法读取飞书补拉状态文件 %s", path.name)
        return {}
    return value if isinstance(value, dict) else {}


def parse_create_time_ms(value) -> int:
    if type(value) not in (int, str):
        return 0
    try:
        return max(0, int(value))
    except ValueError:
        return 0


class FeishuCatchupStore:
    def __init__(self):
        root = data_root()
        self._path = root / "im_bot_feishu_cursor.json"
        self._sessions_path = root / "im_bot_sessions.json"
        self._lock = threading.Lock()
        self._in_flight: set[tuple[str, str]] = set()
        self._chats = {}
        chats = _read_object(self._path).get("chats")
        if isinstance(chats, dict):
            for chat_id, state in list(chats.items())[-_MAX_CHATS:]:
                if not chat_id or not isinstance(state, dict):
                    continue
                processed = state.get("processed_ids")
                if not isinstance(processed, list):
                    processed = []
                ids = [value for value in processed if isinstance(value, str) and value]
                self._chats[chat_id] = {
                    "last_create_time_ms": parse_create_time_ms(state.get("last_create_time_ms")),
                    "processed_ids": list(dict.fromkeys(ids))[-_MAX_PROCESSED_PER_CHAT:],
                    "updated_at": state.get("updated_at"),
                }

    def known_chat_ids(self, extra_chat_ids=()) -> list[str]:
        with self._lock:
            known = dict.fromkeys(self._chats)
        for key in _read_object(self._sessions_path):
            channel, _, chat_id = key.partition(":")
            if channel == "feishu" and chat_id.startswith("oc_"):
                known.setdefault(chat_id, None)
        for chat_id in extra_chat_ids:
            if isinstance(chat_id, str) and chat_id.startswith("oc_"):
                known.setdefault(chat_id, None)
        return list(known)

    def get_chat_state(self, chat_id: str) -> dict:
        with self._lock:
            state = self._chats.get(chat_id, {})
            return {"last_create_time_ms": state.get("last_create_time_ms", 0),
                    "processed_ids": list(state.get("processed_ids", ()))}

    def claim_message(self, chat_id: str, message_id: str) -> bool:
        if not chat_id or not message_id:
            return True
        key = (chat_id, message_id)
        with self._lock:
            if key in self._in_flight or message_id in self._chats.get(chat_id, {}).get("processed_ids", ()):
                return False
            self._in_flight.add(key)
            return True

    def commit_message(self, chat_id: str, message_id: str, create_time_ms: int = 0) -> None:
        if not chat_id:
            return
        with self._lock:
            self._in_flight.discard((chat_id, message_id))
            state = self._chats.pop(chat_id, {})
            ids = state.get("processed_ids", [])
            if message_id and message_id not in ids:
                ids.append(message_id)
            self._chats[chat_id] = {
                "last_create_time_ms": max(state.get("last_create_time_ms", 0), create_time_ms),
                "processed_ids": ids[-_MAX_PROCESSED_PER_CHAT:],
                "updated_at": time.time(),
            }
            if len(self._chats) > _MAX_CHATS:
                del self._chats[next(iter(self._chats))]
            try:
                atomic_json_write(self._path, {"chats": self._chats})
            except OSError:
                logger.warning("无法保存飞书补拉游标")

    def release_message(self, chat_id: str, message_id: str) -> None:
        with self._lock:
            self._in_flight.discard((chat_id, message_id))

    def record_chat_cursor(self, chat_id: str, create_time_ms: int) -> None:
        self.commit_message(chat_id, "", create_time_ms)


def select_missed_messages(
    items, *, chat_id, allowed_senders, processed_ids=(), last_create_time_ms=0,
    now_ms=None, window_sec=DEFAULT_CATCHUP_WINDOW_SEC, max_batch=DEFAULT_MAX_BATCH,
) -> list[dict]:
    if max_batch <= 0:
        return []
    if now_ms is None:
        now_ms = int(time.time() * 1000)
    window_start = now_ms - window_sec * 1000
    allowed = set(allowed_senders)
    seen = set(processed_ids)
    ordered = []
    last_app_ms = 0
    for item in items:
        if not isinstance(item, dict) or item.get("deleted") is True:
            continue
        create_time = parse_create_time_ms(item.get("create_time"))
        sender = item.get("sender")
        if not create_time or not isinstance(sender, dict):
            continue
        if sender.get("sender_type") == "app":
            last_app_ms = max(last_app_ms, create_time)
        ordered.append((create_time, item, sender))

    after_ms = max(last_create_time_ms, last_app_ms)
    selected = []
    # Python 的稳定排序保留同一毫秒内的原始顺序。
    for create_time, item, sender in sorted(ordered, key=lambda entry: entry[0]):
        if create_time < window_start or create_time <= after_ms or item.get("msg_type") != "text":
            continue
        sender_id = sender.get("id")
        message_id = item.get("message_id")
        if (sender.get("sender_type") != "user" or sender.get("id_type") != "open_id"
                or not isinstance(sender_id, str) or sender_id not in allowed
                or not isinstance(message_id, str) or not message_id or message_id in seen):
            continue
        seen.add(message_id)
        body = item.get("body")
        mentions = item.get("mentions")
        selected.append({
            "header": {"event_type": "im.message.receive_v1", "event_id": message_id},
            "event": {
                "sender": {"sender_type": "user", "sender_id": {"open_id": sender_id}},
                "message": {
                    "message_id": message_id,
                    "chat_id": chat_id,
                    "message_type": "text",
                    "content": body.get("content") if isinstance(body, dict) else None,
                    "mentions": mentions if isinstance(mentions, list) else [],
                    "create_time": str(create_time),
                },
            },
            "_catchup_meta": {"chat_id": chat_id, "message_id": message_id, "create_time_ms": create_time},
        })
    return selected[-max_batch:]
