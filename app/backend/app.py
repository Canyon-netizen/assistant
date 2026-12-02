"""app.backend.app — 启动性能优化兼容壳 (A-017-1)

全局异常处理器已并入 ``app.backend.server``；本模块保留薄兼容层以兼容历史调用方。
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, Dict, List

logger = logging.getLogger(__name__)


class LazyModuleLoader:
    """后台线程延迟加载模块加载器。"""

    def __init__(self) -> None:
        self.loaded: bool = False
        self.load_time_ms: float = 0.0
        self.errors: List[str] = []
        self._lock = threading.Lock()

    def load_async(self, load_fn: Callable[[], None]) -> threading.Thread:
        """在后台线程中执行加载函数。"""
        t0 = time.time()

        def _run() -> None:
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


lazy_loader = LazyModuleLoader()


def create_app():
    """创建带全局异常处理的薄兼容 FastAPI app（委托 server.register_global_exception_handler）。"""
    try:
        from fastapi import FastAPI
    except ImportError:
        return None

    from app.backend.server import register_global_exception_handler

    app = FastAPI(title="Research Assistant")
    startup_t0 = time.time()
    register_global_exception_handler(app)

    @app.get("/health")
    async def health():
        return {
            "status": "ok",
            "timestamp": time.time(),
            "startup_ms": round((time.time() - startup_t0) * 1000, 1),
            "modules": lazy_loader.status(),
        }

    def load_modules() -> None:
        time.sleep(0)
        try:
            from core.app import AppContext

            AppContext().ensure_initialized()
        except Exception as _exc:
            logger.debug("Ignored error in app/backend/app.py load_modules: %s", _exc)

    lazy_loader.load_async(load_modules)
    return app


def time_startup():
    """测量启动耗时（返回计时器对象）。"""

    class StartupTimer:
        def __init__(self) -> None:
            self.t0 = time.time()

        def elapsed_ms(self) -> float:
            return (time.time() - self.t0) * 1000

        def log(self, stage: str) -> None:
            ms = self.elapsed_ms()
            print(f"[startup] {stage}: {ms:.0f}ms")

    return StartupTimer()
