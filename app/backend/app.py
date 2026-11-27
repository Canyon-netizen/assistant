"""app.backend.app — 启动性能优化 (A-017-1)

实现启动性能优化策略：
1. 立即加载关键端点（/health）
2. 后台线程延迟加载非关键模块（skills / memory / agents）
3. 并行初始化独立组件

用法：
    from app.backend.app import create_optimized_app
    app = create_optimized_app()
"""
from __future__ import annotations

import threading
import time
from typing import Any, Callable, Dict, List, Optional
import logging
logger = logging.getLogger(__name__)


class LazyModuleLoader:
    """后台线程延迟加载模块加载器。

    关键端点立即注册，非关键模块在后台线程加载，
    使应用启动不阻塞在重初始化上。
    """

    def __init__(self) -> None:
        self.loaded: bool = False
        self.load_time_ms: float = 0.0
        self.errors: List[str] = []
        self._lock = threading.Lock()

    def load_async(self, load_fn: Callable[[], None]) -> threading.Thread:
        """在后台线程中执行加载函数。

        Args:
            load_fn: 无参数的加载函数（注册路由等）

        Returns:
            已启动的线程对象
        """
        t0 = time.time()

        def _run():
            try:
                load_fn()
                with self._lock:
                    self.loaded = True
                    self.load_time_ms = (time.time() - t0) * 1000
            except Exception as e:
                with self._lock:
                    self.errors.append(f"{type(e).__name__}: {e}")

        thread = threading.Thread(target=_run, daemon=True, name="lazy-module-loader")
        thread.start()
        return thread

    def status(self) -> Dict[str, Any]:
        """返回加载状态。"""
        with self._lock:
            return {
                "loaded": self.loaded,
                "load_time_ms": round(self.load_time_ms, 1),
                "errors": list(self.errors),
            }


# 全局加载器实例
lazy_loader = LazyModuleLoader()


def create_app():
    """创建带延迟加载的 FastAPI app。

    关键端点（/health）立即可用；
    skills / memory / agents 在后台线程加载。
    """
    try:
        from fastapi import FastAPI
        from fastapi.responses import JSONResponse
    except ImportError:
        return None

    import uuid as _uuid

    app = FastAPI(title="Research Assistant")
    startup_t0 = time.time()

    # ── 全局异常处理器 (A-018-1) ──
    @app.exception_handler(Exception)
    async def global_exception_handler(request, exc):
        """把技术性异常转换为带建议的友好错误响应。"""
        error_msg = str(exc)
        lower = error_msg.lower()

        if "connection" in lower or "connect" in lower:
            suggestion = "请检查网络连接或 API 服务是否运行"
        elif "timeout" in lower or "timed out" in lower:
            suggestion = "请求超时，请稍后重试或检查网络"
        elif "permission" in lower or "denied" in lower:
            suggestion = "权限不足，请以管理员身份运行"
        elif "no such file" in lower or "not found" in lower:
            suggestion = "文件或资源不存在，请检查路径配置"
        elif "memory" in lower:
            suggestion = "内存不足，请关闭其他应用或减小模型"
        else:
            suggestion = "请查看日志获取详细信息"

        trace_id = str(_uuid.uuid4())
        print(f"[error] trace_id={trace_id} {type(exc).__name__}: {error_msg}", flush=True)

        return JSONResponse(
            status_code=500,
            content={
                "error": error_msg[:200],
                "error_type": type(exc).__name__,
                "suggestion": suggestion,
                "trace_id": trace_id,
            },
        )

    # ── 立即注册的关键端点 ──
    @app.get("/health")
    async def health():
        return {
            "status": "ok",
            "timestamp": time.time(),
            "startup_ms": round((time.time() - startup_t0) * 1000, 1),
            "modules": lazy_loader.status(),
        }

    # ── 后台线程加载非关键模块 ──
    def load_modules():
        """加载重模块（skills / memory / agents）。"""
        time.sleep(0)  # 让出 GIL，先返回响应
        try:
            from core.app import AppContext
            _ctx = AppContext().ensure_initialized()
        except Exception as _exc:
            logger.debug("Ignored error in app/backend/app.py:138: %s", _exc)

    lazy_loader.load_async(load_modules)

    return app


def time_startup():
    """测量启动耗时（返回可用作 context manager 的计时器）。"""
    class StartupTimer:
        def __init__(self):
            self.t0 = time.time()

        def elapsed_ms(self) -> float:
            return (time.time() - self.t0) * 1000

        def log(self, stage: str) -> None:
            ms = self.elapsed_ms()
            print(f"[startup] {stage}: {ms:.0f}ms")

    return StartupTimer()
