"""app.backend.logging — 启动日志模块 (A-019-1)

记录启动各阶段的时间戳和状态，支持：
- 内存日志（供 API 读取）
- 文件日志（持久化到 disk）
- 格式化输出（可复制）

用法：
    from app.backend.logging import startup_logger

    startup_logger.log("backend", "start", "正在启动后端...")
    startup_logger.log("backend", "success", "后端已就绪")

⚠ 文件日志的三个实情（2026-10-02 实测，写下来免得下一个人重新踩）

1. **它只写不读。** `get_logs` / `get_recent_logs` / `export_text` / `summary`
   读的全都是内存里的 `self.logs`，**没有任何代码回读这个文件**
   （全仓 grep `STARTUP_LOG_FILE` 只有下面两处：定义和写入）。
   它的用途是「用户报 bug 时把文件附上」，不是给程序消费的。
   所以别指望加个读取路径就能拿到跨重启的历史 —— 得自己解析 JSONL。

2. **名字曾经是骗人的。** 它一直叫 `startup.json`，但内容是 **JSONL**
   （每行一个 JSON 对象）。`json.load()` 读它会直接抛
   `JSONDecodeError: Extra data: line 2 column 1`（实测）。
   已改名 `startup.jsonl`，与内容对上。

3. **原来没有上限。** 每起一次后端就写一条（第 179 行在**模块导入期**就写），
   一天能起几十次。实测 13 天长到 15,976 行 / 2.5MB，其中 2026-10-01
   单日 12,326 行。照这个速度一年就是几十 MB 的纯 ballast。
   现在超限自动只留最近 `_MAX_LOG_LINES` 行。
"""
from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

# ────────────────────────── 目录 ──────────────────────────

from core.paths import data_root

APP_ROOT = Path(__file__).resolve().parents[2]
LOG_DIR = data_root() / "logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)

STARTUP_LOG_FILE = LOG_DIR / "startup.jsonl"

# 保留上限。触发条件是**字节数**（stat 是 O(1)，每写一条都查也不心疼），
# 截断时按**行数**保留（用户看日志关心的是「最近几次启动」，不是字节）。
#
# 阈值怎么定的：一次启动约写 9 行（实测 15,976 行 / 1,827 次启动）。
# 2,000 行 ≈ 最近 220 次启动 ≈ 日常用户一个多月的量。
# 512KB 的字节阈值在忙的日子（单日 12,326 行）会先触发，避免整文件被读进来。
_MAX_LOG_BYTES = 512 * 1024
_MAX_LOG_LINES = 2000


class StartupLogger:
    """启动阶段日志记录器。

    记录每个启动阶段的：阶段名、状态、消息、时间戳（相对启动时刻）。
    内存中保留最新一次启动的完整日志，可通过 API 读取。
    """

    def __init__(self) -> None:
        self.start_time = time.time()
        self.logs: List[Dict[str, Any]] = []

    def log(
        self,
        stage: str,
        status: str,
        message: str = "",
        detail: Optional[str] = None,
    ) -> None:
        """记录一条日志。

        Args:
            stage: 阶段名，如 "splash", "backend", "ollama", "main_window"
            status: 状态，"start" | "progress" | "success" | "error" | "warn"
            message: 简短描述
            detail: 详细信息（如有）
        """
        elapsed_ms = (time.time() - self.start_time) * 1000
        entry = {
            "stage": stage,
            "status": status,
            "message": message,
            "detail": detail,
            "elapsed_ms": round(elapsed_ms, 1),
            "timestamp": datetime.now().isoformat(timespec="milliseconds"),
        }
        self.logs.append(entry)
        self._write_to_file(entry)

    def _write_to_file(self, entry: Dict[str, Any]) -> None:
        """追加到文件（失败不影响主流程）。"""
        try:
            with open(STARTUP_LOG_FILE, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
            # 截断也放进同一个 try：它是可选的维护动作，
            # 万一它自己炸了，不该把「写日志」这件事整个变成会抛异常的调用。
            self._truncate_if_oversized()
        except (OSError, ValueError):
            pass

    def _truncate_if_oversized(self) -> None:
        """超限就只留最近 _MAX_LOG_LINES 行（失败不影响主流程）。

        为什么**先判断再截断**而不是每次都重写：一次启动要写 ~9 条，
        无条件重写等于每次启动都把整个文件读一遍再写一遍，
        而文件能到几百 KB —— 那是启动路径上白给的开销。

        为什么用 ``.tmp`` + ``replace`` 而不是直接覆写：
        直接 ``write_text`` 会先清空原文件，中途崩了就把**全部**历史弄没；
        先写临时文件再原子替换，崩了最坏是留下一个 .tmp，原文件完好。

        截断只保留**尾部**（最近的启动），因为用户要排查的是刚出现的问题。
        """
        try:
            if STARTUP_LOG_FILE.stat().st_size <= _MAX_LOG_BYTES:
                return
            lines = STARTUP_LOG_FILE.read_text(encoding="utf-8").splitlines()
            if len(lines) <= _MAX_LOG_LINES:
                return
            tmp = STARTUP_LOG_FILE.with_name(STARTUP_LOG_FILE.name + ".tmp")
            tmp.write_text("\n".join(lines[-_MAX_LOG_LINES:]) + "\n", encoding="utf-8")
            tmp.replace(STARTUP_LOG_FILE)
        except OSError:
            # 截断是「锦上添花」，失败就让它继续长，绝不能因此影响启动。
            pass

    def get_logs(self) -> List[Dict[str, Any]]:
        """获取当前启动会话的所有日志。"""
        return self.logs

    def get_recent_logs(self, limit: int = 100) -> List[Dict[str, Any]]:
        """获取最近 limit 条日志。"""
        return self.logs[-limit:]

    def export_text(self) -> str:
        """导出为纯文本格式（便于复制）。"""
        lines = [
            f"[{e['elapsed_ms']:>8.1f}ms] [{e['stage']:<12}] [{e['status']:<8}] {e['message']}"
            + (f" — {e['detail']}" if e.get("detail") else "")
            for e in self.logs
        ]
        return "\n".join(lines)

    def clear(self) -> None:
        """清空内存日志。"""
        self.logs = []

    def reset(self) -> None:
        """重置：清空 + 重置计时。"""
        self.clear()
        self.start_time = time.time()

    def summary(self) -> Dict[str, Any]:
        """获取启动摘要。"""
        if not self.logs:
            return {"status": "unknown", "stages": [], "total_ms": 0,
                    "error_count": 0, "warn_count": 0, "errors": []}

        errors = [l for l in self.logs if l["status"] == "error"]
        warns = [l for l in self.logs if l["status"] == "warn"]
        total_ms = self.logs[-1]["elapsed_ms"] if self.logs else 0

        return {
            "status": "error" if errors else "warn" if warns else "success",
            "stages": list({l["stage"] for l in self.logs}),
            "error_count": len(errors),
            "warn_count": len(warns),
            "total_ms": round(total_ms, 1),
            "errors": [f"{e['stage']}: {e['message']}" for e in errors],
        }


# ────────────────────────── 全局单例 ──────────────────────────

startup_logger = StartupLogger()


def log_startup_stage(
    stage: str,
    status: str,
    message: str = "",
    detail: Optional[str] = None,
) -> None:
    """快捷函数：记录启动阶段。"""
    startup_logger.log(stage, status, message, detail)


# ────────────────────────── FastAPI 路由 ──────────────────────────

def register_startup_routes(app):
    """注册启动日志相关路由（由 server.py 调用）。"""
    @app.get("/api/startup/logs")
    async def get_startup_logs(limit: int = 100):
        """获取启动日志。"""
        return {
            "logs": startup_logger.get_recent_logs(limit),
            "summary": startup_logger.summary(),
        }

    @app.get("/api/startup/logs/text")
    async def get_startup_logs_text():
        """获取启动日志（纯文本，可复制）。"""
        return {
            "text": startup_logger.export_text(),
            "summary": startup_logger.summary(),
        }

    @app.post("/api/startup/log")
    async def post_startup_log(body: dict):
        """手动记录一条启动日志（供前端调用）。"""
        startup_logger.log(
            stage=body.get("stage", "frontend"),
            status=body.get("status", "info"),
            message=body.get("message", ""),
            detail=body.get("detail"),
        )
        return {"ok": True}

    @app.post("/api/startup/reset")
    async def reset_startup_logs():
        """重置日志（新启动时调用）。"""
        startup_logger.reset()
        return {"ok": True}


# 模块加载时记录一条
log_startup_stage("logger", "start", "日志模块初始化")
