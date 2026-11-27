"""Prompt 快照对比（G-012）。

防止 prompt 版本静默漂移。
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Dict, Optional

SNAPSHOT_DIR = Path(os.environ.get(
    "PROMPT_SNAPSHOT_DIR",
    Path(__file__).parent.parent / "tests" / "snapshots" / "prompts"))


def compute_digest(template: str) -> str:
    """计算模板的 SHA256 摘要（12 位）。"""
    return hashlib.sha256(template.encode("utf-8")).hexdigest()[:12]


def get_snapshot(key: str) -> Optional[Dict[str, Any]]:
    """读取指定 prompt 的快照。"""
    snap_file = _get_snap_path(key)
    if not snap_file.exists():
        return None
    try:
        return json.loads(snap_file.read_text(encoding="utf-8"))
    except Exception:
        return None


def save_snapshot(key: str, version: str, digest: str) -> None:
    """保存快照。"""
    snap_file = _get_snap_path(key)
    snap_file.parent.mkdir(parents=True, exist_ok=True)
    data = {"version": version, "digest": digest}
    snap_file.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def _get_snap_path(key: str) -> Path:
    """将 key 转换为快照文件路径。"""
    safe_name = key.replace(".", "_")
    return SNAPSHOT_DIR / ("%s.json" % safe_name)


def verify_snapshot(key: str, version: str, digest: str) -> bool:
    """验证快照是否匹配。

    Returns:
        True 如果快照匹配或不存在，False 如果不匹配。
    """
    snap = get_snapshot(key)
    if snap is None:
        return True  # 无快照认为匹配
    return snap.get("version") == version and snap.get("digest") == digest


def list_changed_prompts() -> list[str]:
    """列出所有与快照不匹配的 prompt。"""
    from prompts import list_all, get_prompt

    changed = []
    for key in list_all():
        try:
            p = get_prompt(key)
            if not verify_snapshot(key, p.version, p.digest()):
                changed.append(key)
        except Exception:
            changed.append(key)
    return changed
