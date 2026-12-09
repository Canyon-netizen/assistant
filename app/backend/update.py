"""app.backend.update — 自动更新检查 (A-020-1)

版本检查逻辑：
- 当前版本定义在 CURRENT_VERSION
- check_update() 查询更新源（GitHub releases / 自定义 URL）
- 支持"跳过此版本"（用户忽略）

用法：
    result = await check_update()
    if result["has_update"]:
        print(f"新版本 {result['latest']} 可用")
"""
from __future__ import annotations

import json
import os
import sys
import plistlib
from pathlib import Path
from datetime import datetime, timezone
import urllib.request
from dataclasses import dataclass
from typing import Any, Dict, Optional

# ────────────────────────── 版本 ──────────────────────────

def _resolve_app_version() -> tuple[str, str]:
    """优先读取运行中 bundle，其次读取源码资源，最后使用发行兜底。"""
    candidates = []
    if getattr(sys, "frozen", False):
        candidates.append(Path(sys.executable).resolve().parents[1] / "Info.plist")
    candidates.append(Path(__file__).resolve().parents[2] / "packaging/macos/Info.plist")
    try:
        from core.paths import resource_root
        candidates.append(resource_root() / "packaging/macos/Info.plist")
    except Exception:
        pass
    for path in candidates:
        try:
            with path.open("rb") as stream:
                data = plistlib.load(stream)
            version = str(data.get("CFBundleShortVersionString") or "").strip()
            build = str(data.get("CFBundleVersion") or "").strip()
            if version and build:
                return version, build
        except (OSError, ValueError, TypeError, AttributeError):
            continue
    return "2.2.0", "220"


CURRENT_VERSION_STR, CURRENT_BUILD_STR = _resolve_app_version()
APP_NAME = "Nexus"
RELEASE_PAGE_URL = "https://github.com/Canyon-netizen/assistant/releases"
DEFAULT_UPDATE_CHECK_URL = "https://api.github.com/repos/Canyon-netizen/assistant/releases/latest"
UPDATE_CHECK_URL = os.environ.get("ASSISTANT_UPDATE_CHECK_URL", DEFAULT_UPDATE_CHECK_URL).strip()
if UPDATE_CHECK_URL.lower() in {"off", "none"}:
    UPDATE_CHECK_URL = ""


@dataclass(frozen=True)
class Version:
    """语义化版本号（可比较）。"""

    major: int
    minor: int
    patch: int

    def __str__(self) -> str:
        return f"{self.major}.{self.minor}.{self.patch}"

    @classmethod
    def parse(cls, s: str) -> "Version":
        """解析 "1.2.3" 格式（容忍 v 前缀和预发布后缀）。"""
        s = s.strip().lstrip("vV")
        # 去掉预发布后缀（如 1.2.3-beta.1）
        s = s.split("-")[0].split("+")[0]
        parts = s.split(".")
        nums = []
        for p in parts[:3]:
            try:
                nums.append(int(p))
            except ValueError:
                nums.append(0)
        while len(nums) < 3:
            nums.append(0)
        return cls(nums[0], nums[1], nums[2])

    def __lt__(self, other: "Version") -> bool:
        return (self.major, self.minor, self.patch) < (other.major, other.minor, other.patch)

    def __gt__(self, other: "Version") -> bool:
        return (self.major, self.minor, self.patch) > (other.major, other.minor, other.patch)


CURRENT_VERSION = Version.parse(CURRENT_VERSION_STR)


# ────────────────────────── 检查更新 ──────────────────────────

def _fetch_latest_remote(url: str, timeout: float = 5.0) -> Optional[Dict[str, Any]]:
    """从远程获取最新版本信息。

    支持两种格式：
    1. GitHub releases API: {"tag_name": "v1.2.3", "body": "changelog"}
    2. 自定义: {"version": "1.2.3", "changelog": "...", "download_url": "..."}
    """
    try:
        req = urllib.request.Request(url, headers={"User-Agent": f"{APP_NAME}/{CURRENT_VERSION_STR}", "Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))

        # GitHub releases 格式
        if "tag_name" in data:
            return {
                "version": data["tag_name"],
                "changelog": data.get("body", ""),
                "download_url": data.get("html_url", ""),
                "published_at": data.get("published_at", ""),
            }
        # 自定义格式
        return {
            "version": data.get("version", ""),
            "changelog": data.get("changelog", ""),
            "download_url": data.get("download_url", ""),
        }
    except Exception:
        return None


async def check_update(
    skip_version: str = "",
    check_url: str = "",
    force: bool = False,
) -> Dict[str, Any]:
    """检查是否有新版本可用。

    Args:
        skip_version: 用户选择忽略的版本（该版本不再提示）
        check_url: 更新检查 URL（空则使用模块默认 UPDATE_CHECK_URL）

    Returns:
        {
            "has_update": bool,
            "current": str,
            "latest": str（有更新时）,
            "changelog": str（有更新时）,
            "download_url": str（有更新时）,
            "error": str（失败时）
        }
    """
    checked_at = datetime.now(timezone.utc).isoformat()
    current = str(CURRENT_VERSION)
    url = check_url or UPDATE_CHECK_URL

    # 未配置更新源 → 只返回当前版本
    if not url:
        return {
            "has_update": False,
            "current": current,
            "latest": None,
            "check_url_configured": False,
        }

    import asyncio
    loop = asyncio.get_event_loop()
    remote = await loop.run_in_executor(None, lambda: _fetch_latest_remote(url))

    if remote is None:
        return {
            "has_update": False,
            "current": current,
            "error": "检查更新失败（网络不可用）",
        }

    latest_str = remote.get("version", "")
    if not latest_str:
        return {"has_update": False, "current": current, "error": "更新源格式错误"}

    latest = Version.parse(latest_str)

    # 用户已忽略该版本
    if not force and skip_version and Version.parse(skip_version) == latest:
        return {"has_update": False, "current": current, "latest": str(latest), "skipped": True, "checked_at": checked_at}

    if latest > CURRENT_VERSION:
        return {
            "has_update": True,
            "current": current,
            "latest": str(latest),
            "checked_at": checked_at,
            "published_at": remote.get("published_at", ""),
            "changelog": remote.get("changelog", ""),
            "download_url": remote.get("download_url", ""),
        }

    return {"has_update": False, "current": current, "latest": str(latest),
            "download_url": remote.get("download_url", ""), "checked_at": checked_at}


# ────────────────────────── FastAPI 路由 ──────────────────────────

def register_update_routes(app, settings_getter=None):
    """注册更新检查路由（由 server.py 调用）。

    Args:
        app: FastAPI 实例
        settings_getter: 返回 settings dict 的函数（读 skip_version）
    """
    from app.backend import config as config_module
    from fastapi import HTTPException

    if settings_getter is None:
        def settings_getter():
            return config_module._model_dict(config_module.config.general)

    @app.get("/api/update/check")
    async def update_check(force: bool = False):
        settings = settings_getter() or {}
        enabled = bool(settings.get("auto_check_update", True))
        if not force and not enabled:
            return {"has_update": False, "current": str(CURRENT_VERSION),
                    "auto_check_disabled": True, "auto_check_update": False}
        result = await check_update(
            skip_version="" if force else settings.get("skip_update_version", ""), force=force)
        return {**result, "auto_check_update": enabled}

    @app.get("/api/update/version")
    async def update_version():
        settings = settings_getter() or {}
        return {"version": CURRENT_VERSION_STR, "build": CURRENT_BUILD_STR, "name": APP_NAME,
                "auto_check_update": bool(settings.get("auto_check_update", True)),
                "skip_update_version": settings.get("skip_update_version", ""),
                "release_url": RELEASE_PAGE_URL, "check_url_configured": bool(UPDATE_CHECK_URL)}

    def persist(updates):
        try:
            config_module.apply_flat_updates(updates)
        except OSError as exc:
            raise HTTPException(503, str(exc)) from exc

    @app.post("/api/update/skip")
    async def update_skip(body: dict):
        version = str(body.get("version") or "").strip()
        persist({"skip_update_version": version})
        return {"ok": True, "skipped": version}

    @app.put("/api/update/preferences")
    @app.post("/api/update/preferences")
    async def update_preferences(body: dict):
        updates = {}
        if "auto_check_update" in body:
            if not isinstance(body["auto_check_update"], bool):
                raise HTTPException(422, "auto_check_update 必须为布尔值")
            updates["auto_check_update"] = body["auto_check_update"]
        if "skip_update_version" in body:
            updates["skip_update_version"] = str(body["skip_update_version"] or "").strip()
        persist(updates)
        general = config_module.config.general
        return {"status": "ok", "auto_check_update": bool(general.auto_check_update),
                "skip_update_version": general.skip_update_version}
