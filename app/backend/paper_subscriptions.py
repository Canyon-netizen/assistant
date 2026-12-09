"""个人论文订阅：与 arxiv_daily 共用配置、锁及去重历史。"""
from __future__ import annotations

import hashlib
import json
import os
import re

from skills.research import arxiv_daily as ad


class SubscriptionConflict(ValueError):
    """配置已变化或名称已存在，不能覆盖当前订阅。"""


def _fields(name, body):
    if not isinstance(name, str) or not re.fullmatch(r"\w[\w .-]{0,63}", name):
        raise ValueError("订阅名称须为 1 至 64 个文字、数字、空格、点、横线或下划线，首字符须为文字、数字或下划线")
    if not isinstance(body, dict) or set(body) - {"name", "keywords", "categories", "max_results", "enabled", "revision"}:
        raise ValueError("订阅含不支持的字段")
    if body.get("name", name) != name:
        raise ValueError("名称与当前订阅不一致")
    keywords = body.get("keywords")
    if not isinstance(keywords, str) or not 1 <= len(keywords.strip()) <= 2000:
        raise ValueError("检索词或查询式须为 1 至 2000 字符")
    categories = body.get("categories", [])
    if (not isinstance(categories, list) or len(categories) > 20
            or any(not isinstance(c, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9.-]{0,39}", c) for c in categories)):
        raise ValueError("分类须为至多 20 个 arXiv 分类代码，如 cs.AI；不判断分类实际存在")
    maximum = body.get("max_results", 5)
    if type(maximum) is not int or not 1 <= maximum <= 50:
        raise ValueError("每次检索上限须为 1 至 50 的整数")
    enabled = body.get("enabled", True)
    if type(enabled) is not bool:
        raise ValueError("enabled 须为布尔值")
    return {"name": name, "keywords": keywords.strip(), "categories": list(dict.fromkeys(categories)),
            "max_results": maximum, "enabled": enabled}


def _revision(subscriptions):
    # seen 更新不制造配置冲突，但所有订阅修改均改变版本。
    raw = json.dumps(subscriptions, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


class SubscriptionStore:
    def __init__(self, path=None):
        self.path = ad._config_path(path)
        self.explicit_path = bool(path or os.environ.get("ARXIV_DAILY_CONFIG"))

    def _load(self):
        seeded = None if self.explicit_path else ad._migrate_legacy_once(self.path)
        data = ad._load(self.path) if seeded is None else seeded
        if not isinstance(data.get("subscriptions"), dict) or not isinstance(data.get("seen"), dict):
            raise ad.ConfigCorruptError("subscriptions 与 seen 须为对象，已拒绝写入")
        for name, meta in data["subscriptions"].items():
            if not isinstance(meta, dict):
                raise ad.ConfigCorruptError("订阅条目无法判读，已拒绝写入")
            try:
                _fields(name, {k: v for k, v in meta.items() if k in {"name", "keywords", "categories", "max_results", "enabled"}})
            except ValueError as e:
                raise ad.ConfigCorruptError("订阅字段无法判读，已拒绝写入：" + str(e)) from e
        return data

    @staticmethod
    def _payload(data):
        subscriptions = [_fields(name, {k: v for k, v in meta.items() if k in {"name", "keywords", "categories", "max_results", "enabled"}})
                         for name, meta in data["subscriptions"].items()]
        notice = ("应用运行时按现有每日调度扫描；保存修改不立即扫描，下一次扫描采用当前配置。应用关闭期间不扫描。"
                  if os.environ.get("C8_SCHEDULER_ENABLED", "1") != "0"
                  else "应用内每日扫描已关闭（C8_SCHEDULER_ENABLED=0）；仍可管理订阅，保存不触发扫描。")
        return {"status": "ok", "revision": _revision(data["subscriptions"]),
                "subscriptions": subscriptions,
                "active_count": sum(s["enabled"] for s in subscriptions),
                "notice": notice}

    def read(self):
        with ad._CONFIG_LOCK:
            if not self.explicit_path:
                from core.directions import active_profiles, to_subscription, active_rows
                profiles = active_profiles()
                if profiles:
                    subscriptions = [to_subscription(p) for p in profiles]
                    payload = self._payload({'subscriptions': {}, 'seen': {}})
                    payload.update(subscriptions=subscriptions, active_count=len(subscriptions),
                                   revision=_revision(subscriptions), managed_by='projects',
                                   direction_projects=[{'project_id': row['project_id'], 'title': row['title'],
                                                        'version': row['version']} for row in active_rows()])
                    return payload
            return self._payload(self._load())

    def save(self, name, body, *, create=False):
        if not self.explicit_path:
            from core.directions import active_profiles
            if active_profiles():
                raise SubscriptionConflict('方向已由课题管理，请在课题里修改；本次没有保存')
        fields = _fields(name, body)
        expected = body.get("revision")
        if not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected):
            raise ValueError("保存须包含读取时的订阅 revision")
        with ad._CONFIG_LOCK:
            data = self._load()
            if _revision(data["subscriptions"]) != expected:
                raise SubscriptionConflict("订阅已变化，请刷新当前配置后重新编辑；本次没有保存")
            existing = data["subscriptions"].get(name)
            if create and existing is not None:
                raise SubscriptionConflict("名称已存在，请编辑已有订阅或使用新名称")
            if not create and existing is None:
                raise KeyError(name)
            if create and len(data["subscriptions"]) >= 64:
                raise ValueError("最多新建 64 条订阅，请编辑已有方向")
            data["subscriptions"][name] = {**(existing or {}), **fields}
            ad._save(self.path, data)
            return self._payload(data)


def register_subscription_routes(app):
    from fastapi import HTTPException
    from starlette.concurrency import run_in_threadpool

    def handle(action):
        try:
            return action()
        except SubscriptionConflict as e:
            raise HTTPException(409, str(e)) from e
        except KeyError as e:
            raise HTTPException(404, "订阅不存在") from e
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        except (ad.ConfigCorruptError, OSError) as e:
            raise HTTPException(503, "订阅存储不可用，本次没有保存：" + str(e)) from e

    @app.get("/api/proactive/paper-subscriptions")
    async def read_subscriptions():
        return await run_in_threadpool(handle, lambda: SubscriptionStore().read())

    @app.post("/api/proactive/paper-subscriptions")
    async def create_subscription(body: dict):
        return await run_in_threadpool(handle, lambda: SubscriptionStore().save(body.get("name"), body, create=True))

    @app.put("/api/proactive/paper-subscriptions/{name}")
    async def update_subscription(name: str, body: dict):
        return await run_in_threadpool(handle, lambda: SubscriptionStore().save(name, body))
