"""core.diagnostics — 诊断信息收集。

用于反馈和支持场景的诊断信息收集：
- 系统环境信息
- 配置状态
- 模块状态
- 错误日志摘要
"""
from __future__ import annotations

import json
import logging
import os
import platform
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.paths import data_root

logger = logging.getLogger(__name__)


def get_system_info() -> Dict[str, Any]:
    """收集系统环境信息。"""
    return {
        "os": platform.system(),
        "os_version": platform.version(),
        "os_release": platform.release(),
        "arch": platform.machine(),
        "python_version": sys.version,
        "python_executable": sys.executable,
        "cwd": os.getcwd(),
    }


def get_dependencies() -> Dict[str, str]:
    """收集关键依赖版本。"""
    deps = {}
    for name in ["fastapi", "uvicorn", "pydantic", "httpx", "psutil", "sqlite3"]:
        try:
            if name == "sqlite3":
                deps[name] = "builtin"
            else:
                mod = __import__(name)
                deps[name] = getattr(mod, "__version__", "unknown")
        except ImportError:
            deps[name] = "not installed"
    return deps


def get_config_snapshot() -> Dict[str, Any]:
    """获取配置快照（脱敏后）。"""
    try:
        from core.config import Config
        cfg = Config()
        data = cfg.as_dict()

        # 脱敏处理
        sensitive_keys = {"llm_api_key", "password", "token", "secret"}
        for key in sensitive_keys:
            if key in data and data[key]:
                data[key] = "***"

        return data
    except Exception as e:
        return {"error": str(e)}


def get_papers_db_info() -> Dict[str, Any]:
    """获取论文数据库信息。"""
    db_path = data_root() / "papers.db"

    if not db_path.exists():
        return {"exists": False}

    try:
        from db import connect
        conn = connect(str(db_path))

        # 表信息
        tables = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()

        # 论文数量
        paper_count = 0
        try:
            paper_count = conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
        except sqlite3.Error as _exc:
            logger.debug("Ignored error in core/diagnostics.py:88: %s", _exc)

        conn.close()

        return {
            "exists": True,
            "path": str(db_path),
            "size_bytes": db_path.stat().st_size,
            "table_count": len(tables),
            "paper_count": paper_count,
        }
    except Exception as e:
        return {"exists": True, "error": str(e)}


def get_skills_info() -> Dict[str, Any]:
    """获取 skills 注册信息。"""
    try:
        from skills.registry import SkillRegistry

        root = Path(__file__).resolve().parents[1]
        registry = SkillRegistry.from_dir(str(root / "skills"))
        skills = registry.list()

        return {
            "count": len(skills),
            "names": list(skills.keys()),
        }
    except Exception as e:
        return {"error": str(e)}


def get_memory_info() -> Dict[str, Any]:
    """获取 memory 模块信息。"""
    try:
        memory_root = data_root()

        if not memory_root.exists():
            return {"exists": False}

        # 统计各层记忆文件数
        layers = {}
        for layer in ["short_term", "mid_term", "long_term"]:
            layer_dir = memory_root / layer
            if layer_dir.exists():
                layers[layer] = len(list(layer_dir.glob("*")))

        return {
            "exists": True,
            "root": str(memory_root),
            "layers": layers,
        }
    except Exception as e:
        return {"error": str(e)}


def get_recent_errors(limit: int = 10) -> List[Dict[str, Any]]:
    """获取最近的错误日志摘要。"""
    # 从 memory_store 读取错误日志
    log_file = data_root() / "error.log"

    if not log_file.exists():
        return []

    try:
        lines = log_file.read_text(encoding="utf-8").splitlines()
        # 简单处理：返回最后 N 行
        recent = []
        for line in lines[-limit:]:
            if "ERROR" in line or "Exception" in line:
                recent.append({
                    "line": line[:200],  # 截断
                    "timestamp": "unknown",
                })
        return recent
    except (OSError, UnicodeError):
        return []


def collect_diagnostics() -> Dict[str, Any]:
    """收集完整诊断信息（用于反馈/支持）。"""
    return {
        "collected_at": time.time(),
        "system": get_system_info(),
        "dependencies": get_dependencies(),
        "config": get_config_snapshot(),
        "papers_db": get_papers_db_info(),
        "skills": get_skills_info(),
        "memory": get_memory_info(),
        "recent_errors": get_recent_errors(),
    }


def export_diagnostics(path: Optional[str] = None) -> str:
    """导出诊断信息到文件（用于支持）。"""
    data = collect_diagnostics()

    if path is None:
        memory_root = data_root()
        memory_root.mkdir(parents=True, exist_ok=True)
        path = str(memory_root / f"diagnostics_{int(time.time())}.json")

    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

    return path


def format_diagnostics_for_display(data: Dict[str, Any]) -> str:
    """格式化诊断信息为可读文本（用于终端显示）。"""
    lines = ["=" * 50, "诊断信息", "=" * 50, ""]

    # 系统信息
    sys_info = data.get("system", {})
    lines.append("系统环境:")
    lines.append(f"  OS: {sys_info.get('os')} {sys_info.get('os_release')}")
    lines.append(f"  Python: {sys_info.get('python_version', 'unknown')[:50]}")
    lines.append("")

    # 依赖
    deps = data.get("dependencies", {})
    lines.append("关键依赖:")
    for name, version in deps.items():
        lines.append(f"  {name}: {version}")
    lines.append("")

    # 数据库
    db = data.get("papers_db", {})
    lines.append("论文数据库:")
    if db.get("exists"):
        lines.append(f"  论文数: {db.get('paper_count', 0)}")
        lines.append(f"  大小: {db.get('size_bytes', 0) / 1024 / 1024:.1f} MB")
    else:
        lines.append("  未初始化")
    lines.append("")

    # Skills
    skills = data.get("skills", {})
    lines.append(f"Skills: {skills.get('count', 0)} 个注册")
    lines.append("")

    return "\n".join(lines)
