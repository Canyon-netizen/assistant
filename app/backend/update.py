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
import urllib.request
from dataclasses import dataclass
from typing import Any, Dict, Optional

# ────────────────────────── 版本 ──────────────────────────

CURRENT_VERSION_STR = "1.0.0"
APP_NAME = "Research Assistant"

# 更新检查源（可指向 GitHub releases API 或自建端点）
UPDATE_CHECK_URL = ""  # 空 = 未配置，跳过网络检查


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
        req = urllib.request.Request(url, headers={"User-Agent": APP_NAME})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))

        # GitHub releases 格式
        if "tag_name" in data:
            return {
                "version": data["tag_name"],
                "changelog": data.get("body", ""),
                "download_url": data.get("html_url", ""),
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
    if skip_version and Version.parse(skip_version) == latest:
        return {"has_update": False, "current": current, "skipped": True}

    if latest > CURRENT_VERSION:
        return {
            "has_update": True,
            "current": current,
            "latest": str(latest),
            "changelog": remote.get("changelog", ""),
            "download_url": remote.get("download_url", ""),
        }

    return {"has_update": False, "current": current, "latest": str(latest)}


# ────────────────────────── FastAPI 路由 ──────────────────────────

def register_update_routes(app, settings_getter=None):
    """注册更新检查路由（由 server.py 调用）。

    Args:
        app: FastAPI 实例
        settings_getter: 返回 settings dict 的函数（读 skip_version）
    """
    if settings_getter is None:
        def settings_getter():
            return {}

    @app.get("/api/update/check")
    async def update_check():
        """检查更新。"""
        settings = settings_getter() or {}
        return await check_update(
            skip_version=settings.get("skip_update_version", ""),
        )

    @app.get("/api/update/version")
    async def update_version():
        """返回当前版本。"""
        return {"version": str(CURRENT_VERSION), "name": APP_NAME}

    @app.post("/api/update/skip")
    async def update_skip(body: dict):
        """跳过指定版本（不再提示）。"""
        version = body.get("version", "")
        return {"ok": True, "skipped": version}
