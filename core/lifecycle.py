"""core.lifecycle — 应用生命周期管理（startup/shutdown hooks）。

提供统一的生命周期管理接口，支持：
- startup hooks：应用启动时的初始化
- shutdown hooks：应用关闭时的清理
- 优雅退出信号处理
- 启动性能监控（cold start 时间）
"""
from __future__ import annotations

import atexit
import json
import os
import signal
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from functools import wraps
import logging
logger = logging.getLogger(__name__)

# 生命周期钩子存储
_startup_hooks: List[Callable[[], None]] = []
_shutdown_hooks: List[Callable[[], None]] = []
_is_running = False

# 启动性能监控
_startup_metrics: Dict[str, Any] = {
    "start_time": 0.0,
    "cold_start_ms": 0.0,
    "modules": {},
    "history": [],
}


def get_startup_metrics() -> Dict[str, Any]:
    """获取当前启动性能指标。"""
    return dict(_startup_metrics)


def record_startup(module_name: str, duration_ms: float) -> None:
    """记录模块启动耗时。"""
    _startup_metrics["modules"][module_name] = duration_ms


def finish_startup() -> float:
    """标记启动完成，返回 cold start 耗时（毫秒）。"""
    if _startup_metrics["start_time"] > 0:
        _startup_metrics["cold_start_ms"] = (time.time() - _startup_metrics["start_time"]) * 1000
        # 保存到历史
        _save_startup_history()
    return _startup_metrics["cold_start_ms"]


def _get_history_path() -> Path:
    """获取启动历史文件路径。"""
    home = Path.home()
    assistant_dir = home / ".assistant"
    assistant_dir.mkdir(exist_ok=True)
    return assistant_dir / "startup_history.jsonl"


def _save_startup_history() -> None:
    """保存启动历史到文件（最近 10 次）。"""
    history_path = _get_history_path()
    entry = {
        "timestamp": time.time(),
        "cold_start_ms": round(_startup_metrics["cold_start_ms"], 1),
        "modules": {k: round(v, 1) for k, v in _startup_metrics["modules"].items()},
    }
    # 读取现有历史
    history = []
    if history_path.exists():
        try:
            with open(history_path, "r") as f:
                for line in f:
                    line = line.strip()
                    if line:
                        history.append(json.loads(line))
        except (OSError, UnicodeError, json.JSONDecodeError) as _exc:
            logger.debug("Ignored error in core/lifecycle.py:79: %s", _exc)
    # 添加新记录
    history.append(entry)
    # 只保留最近 10 次
    history = history[-10:]
    # 写回
    try:
        with open(history_path, "w") as f:
            for entry in history:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError as e:
        print(f"[lifecycle] 保存启动历史失败: {e}", file=sys.stderr)


def get_startup_history() -> List[Dict[str, Any]]:
    """获取启动历史记录。"""
    history_path = _get_history_path()
    if not history_path.exists():
        return []
    history = []
    try:
        with open(history_path, "r") as f:
            for line in f:
                line = line.strip()
                if line:
                    history.append(json.loads(line))
    except (OSError, UnicodeError, json.JSONDecodeError) as _exc:
        logger.debug("Ignored error in core/lifecycle.py:106: %s", _exc)
    return history


def register_startup_hook(hook: Callable[[], None]) -> None:
    """注册启动钩子。"""
    global _startup_hooks
    _startup_hooks.append(hook)


def register_shutdown_hook(hook: Callable[[], None]) -> None:
    """注册关闭钩子。"""
    global _shutdown_hooks
    _shutdown_hooks.append(hook)
    # 注册 atexit 回调
    atexit.register(hook)


def run_startup_hooks() -> None:
    """执行所有启动钩子。"""
    global _is_running
    for hook in _startup_hooks:
        try:
            hook()
        except Exception as e:
            print(f"[lifecycle] 启动钩子执行失败: {e}", file=sys.stderr)
    _is_running = True


def run_shutdown_hooks() -> None:
    """执行所有关闭钩子。"""
    global _is_running
    _is_running = False
    for hook in _shutdown_hooks:
        try:
            hook()
        except Exception as e:
            print(f"[lifecycle] 关闭钩子执行失败: {e}", file=sys.stderr)


def is_running() -> bool:
    """检查应用是否正在运行。"""
    return _is_running


def setup_signal_handlers() -> None:
    """设置信号处理器（优雅退出）。"""
    def handle_sigterm(sig, frame):
        print("[lifecycle] 收到 SIGTERM，正在优雅退出...")
        run_shutdown_hooks()
        sys.exit(0)

    signal.signal(signal.SIGTERM, handle_sigterm)
    signal.signal(signal.SIGINT, handle_sigterm)


class LifecycleManager:
    """生命周期管理器（支持上下文管理器）。"""

    def __init__(self) -> None:
        self._started = False

    def __enter__(self) -> "LifecycleManager":
        run_startup_hooks()
        setup_signal_handlers()
        self._started = True
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        if self._started:
            run_shutdown_hooks()


# ────────────────────────── 常用钩子工厂 ──────────────────────────

def create_file_cleanup_hook(*files: str) -> Callable[[], None]:
    """创建清理临时文件的钩子。"""
    def cleanup() -> None:
        from pathlib import Path
        for f in files:
            try:
                p = Path(f)
                if p.exists():
                    p.unlink()
            except Exception as e:
                print(f"[lifecycle] 清理文件失败 {f}: {e}")
    return cleanup


def create_db_close_hook(connections: List[Any]) -> Callable[[], None]:
    """创建关闭数据库连接的钩子。"""
    def cleanup() -> None:
        for conn in connections:
            try:
                if conn is not None:
                    conn.close()
            except Exception as e:
                print(f"[lifecycle] 关闭数据库连接失败: {e}")
    return cleanup
