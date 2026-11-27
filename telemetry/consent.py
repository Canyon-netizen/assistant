"""用户遥测同意管理（G-010）。

提供统一的同意状态查询与设置接口，支撑 telemetry 与 training 的门控。
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Optional

TELEMETRY_DIR = Path(os.environ.get(
    "TELEMETRY_DIR", os.path.expanduser("~/.assistant/telemetry")))
CONSENT_FILE = TELEMETRY_DIR / "consent.json"


def is_consent_given() -> bool:
    """查询用户是否已同意遥测。默认关闭。"""
    try:
        if not CONSENT_FILE.exists():
            return False
        return bool(json.loads(CONSENT_FILE.read_text(encoding="utf-8")).get("enabled", False))
    except Exception:
        return False


def set_consent(enabled: bool, reason: Optional[str] = None) -> None:
    """设置用户同意状态。"""
    TELEMETRY_DIR.mkdir(parents=True, exist_ok=True)
    data = {
        "enabled": bool(enabled),
        "changed_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    if reason:
        data["reason"] = reason
    CONSENT_FILE.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def get_consent_info() -> dict:
    """获取完整的同意状态信息。"""
    try:
        if not CONSENT_FILE.exists():
            return {"enabled": False, "changed_at": None}
        return json.loads(CONSENT_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {"enabled": False, "changed_at": None}


def withdraw_consent() -> None:
    """撤回同意（删除遥测数据）。"""
    set_consent(False, reason="user_withdraw")
    # 删除遥测数据
    if TELEMETRY_DIR.exists():
        for f in TELEMETRY_DIR.glob("events*.jsonl"):
            f.unlink()
