"""Nexus source launcher and headless research service entry points."""
from __future__ import annotations

import errno
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Optional

from core.background_service import (
    BACKGROUND_LOCK_PORT,
    PREFERRED_PORT,
    clear_runtime_service,
    find_available_port,
    read_live_runtime_service,
    read_saved_port_preferences,
    write_runtime_service,
)
from core.paths import data_root, is_frozen


APP_ROOT = Path(__file__).resolve().parents[1]
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))


# ────────────────────────── 单实例锁 ──────────────────────────


class SingleInstanceLock:
    """基于 socket 的单实例锁。

    - acquire() 失败时返回已有实例的 PID（如果能读到）
    - release() 在 app 退出时调用
    - 跨平台：Mac / Linux / Windows 都用 TCP socket
    """

    def __init__(self, port: int = 47829) -> None:
        self.port = port
        self._sock: Optional[socket.socket] = None
        self._acquired = False

    def acquire(self) -> tuple[bool, Optional[int]]:
        """尝试获取单实例锁。

        Returns:
            (acquired, existing_pid)
            - acquired=True → 本进程获得锁
            - acquired=False → 已有别的进程持锁（existing_pid 可能为 None）
        """
        try:
            self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self._sock.bind(("127.0.0.1", self.port))
            self._sock.listen(1)
            self._sock.settimeout(None)  # 阻塞 listen
            self._acquired = True
            return True, None
        except OSError as e:
            if e.errno in (errno.EADDRINUSE, errno.EACCES, errno.EPERM):
                # 已被占用 → 读 PID
                existing_pid = _read_pid_from_lock_port(self.port)
                if self._sock is not None:
                    try:
                        self._sock.close()
                    except OSError:
                        pass
                    self._sock = None
                return False, existing_pid
            raise

    def release(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        self._acquired = False

    @property
    def held(self) -> bool:
        return self._acquired


def _read_pid_from_lock_port(port: int) -> Optional[int]:
    """尝试从另一个正在持锁的进程读 PID。

    协议：连接到 lock 端口后发一行 "PID\n"，对端回 "PID <n>\n"。
    如果对端不是我们的 lock holder（不是我们的协议），返回 None。
    """
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5) as s:
            s.sendall(b"PID\n")
            s.settimeout(1.0)
            data = s.recv(64).decode("utf-8", errors="ignore").strip()
            if data.startswith("PID "):
                try:
                    return int(data.split()[1])
                except (ValueError, IndexError):
                    return None
        return None
    except Exception:
        return None


def _resolve_configured_port(preferred: int = PREFERRED_PORT) -> int:
    """解析本地服务端口：APP_PORT > 已保存配置 general.server_port > preferred（默认 7860）。"""
    raw = os.environ.get("APP_PORT", "").strip()
    if raw:
        try:
            port = int(raw)
        except ValueError as exc:
            raise ValueError(f"APP_PORT 必须为整数，收到: {raw!r}") from exc
        if not 1 <= port <= 65535:
            raise ValueError(f"APP_PORT 超出 1-65535 范围: {port}")
        return port
    if int(preferred) == PREFERRED_PORT:
        saved_port, _ = read_saved_port_preferences()
        return saved_port
    return int(preferred)


def _resolve_auto_find_free_port(auto_fallback: Optional[bool] = None) -> bool:
    """解析是否允许在端口被占用时自动寻找空闲端口：显式参数 > APP_AUTO_PORT > 已保存配置 > False。"""
    if auto_fallback is not None:
        return bool(auto_fallback)
    raw = os.environ.get("APP_AUTO_PORT", "").strip().lower()
    if raw:
        if raw in ("1", "true", "yes", "on"):
            return True
        if raw in ("0", "false", "no", "off"):
            return False
        raise ValueError(f"APP_AUTO_PORT 必须为布尔值（1/0/true/false），收到: {raw!r}")
    _, saved_auto = read_saved_port_preferences()
    return saved_auto


def _find_free_port(
    preferred: int = PREFERRED_PORT,
    *,
    retry_seconds: float = 1.5,
    auto_fallback: Optional[bool] = None,
) -> int:
    """校验配置的本地端口可用性；默认固定使用配置端口，仅在用户开启自动寻找空闲端口时顺延避让。

    设置 SO_REUSEADDR 避免重启瞬间的 TIME_WAIT 误报，并在端口短暂释放期间做短时间重试。
    """
    target = _resolve_configured_port(preferred)
    allow_fallback = _resolve_auto_find_free_port(auto_fallback)
    deadline = time.monotonic() + max(0.0, float(retry_seconds))
    last_err: Optional[OSError] = None
    while True:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("127.0.0.1", target))
                return target
            except OSError as exc:
                last_err = exc
        if time.monotonic() >= deadline:
            if allow_fallback:
                next_start = target + 1 if target < 65535 else 1024
                picked = find_available_port(next_start)
                print(f"⚠️ 端口 {target} 已被占用，已按设置自动选用空闲端口 {picked}")
                return picked
            raise RuntimeError(
                f"固定端口 {target} 已被占用，无法启动本地服务（{last_err}）。"
                f"请先停止占用 127.0.0.1:{target} 的进程，或在「设置 → 通用 → 本地服务」修改端口"
                f" / 开启「端口被占用时自动寻找空闲端口」（也可通过 APP_PORT 或 APP_AUTO_PORT=1 指定）。"
            ) from last_err
        time.sleep(0.1)


def _wait_for_port(host: str, port: int, timeout: float = 15.0, *,
                   stop_event: threading.Event | None = None) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if stop_event is not None and stop_event.is_set():
            return False
        try:
            with socket.create_connection((host, port), timeout=0.5):
                return True
        except OSError:
            if stop_event is None:
                time.sleep(0.2)
            elif stop_event.wait(0.2):
                return False
    return False


def _start_backend(port: int):
    """起后端。

    - 开发态：uvicorn 跑在子进程
    - frozen（.app）：**不能**用子进程 —— `sys.executable` 是 .app 自己的可执行文件，
      `sys.executable -m uvicorn` 会把参数传给当前可执行文件。
      所以改成在同一进程的后台线程里跑 uvicorn。
    """
    if is_frozen():
        return _InProcessServer(port).start()
    return _start_backend_subprocess(port)


async def _background_backend(scope, receive, send) -> None:
    from app.backend.server import app

    # 兼容早期客户端的退出请求，常驻服务继续提供 API。
    if scope["type"] == "http" and scope["method"] == "POST" and scope["path"] == "/app/quit":
        from starlette.responses import JSONResponse

        await JSONResponse({"ok": True})(scope, receive, send)
        return
    await app(scope, receive, send)


class _InProcessServer:
    """进程内 uvicorn（打包桌面和后台常驻模式使用）。

    对外伪装成 ``subprocess.Popen`` 的最小子集（poll / wait / terminate / kill），
    使常驻服务可以使用相同的进程生命周期接口。
    """

    def __init__(self, port: int, host: str = "127.0.0.1") -> None:
        self.port = port
        self.host = host
        self._server = None
        self._thread: Optional[threading.Thread] = None
        self._exited = False

    def start(self) -> "_InProcessServer":
        import uvicorn

        config = uvicorn.Config(
            _background_backend if os.environ.get("RA_BACKGROUND_SERVICE") == "1"
            else "app.backend.server:app",
            host=self.host,
            port=self.port,
            log_level="warning",
        )
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._run, name="uvicorn-inproc", daemon=True)
        self._thread.start()
        return self

    def _run(self) -> None:
        try:
            self._server.run()
        except Exception as e:  # 后端起不来不能带崩 GUI
            print(f"[backend] 进程内 uvicorn 异常: {e}", file=sys.stderr)
        finally:
            self._exited = True

    def poll(self) -> Optional[int]:
        """仿 Popen：还在跑返回 None，退出返回非 None。"""
        return 0 if self._exited else None

    def wait(self, timeout: Optional[float] = None) -> int:
        if self._thread is not None:
            self._thread.join(timeout=timeout)
        return 0

    def request_stop(self) -> None:
        """通知 uvicorn 退出。"""
        if self._server is not None:
            self._server.should_exit = True

    def terminate(self) -> None:
        """让 uvicorn 自己优雅退出（设 should_exit，走 lifespan shutdown）。"""
        self.request_stop()
        if self._thread is not None:
            self._thread.join(timeout=5)
            if self._thread.is_alive():
                print("[backend] 优雅退出超时，仍在运行", file=sys.stderr)
        self._exited = True

    def kill(self) -> None:
        self.terminate()


def _start_backend_subprocess(port: int) -> subprocess.Popen:
    """开发态：uvicorn 跑在子进程。"""
    env = os.environ.copy()
    env["APP_PORT"] = str(port)
    env["PYTHONPATH"] = str(APP_ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.backend.server:app",
         "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"],
        cwd=str(APP_ROOT),
        env=env,
        stdout=subprocess.PIPE,  # 留着可读 stderr（不打 DEVNULL，方便排查）
        stderr=subprocess.STDOUT,
        bufsize=1,
        text=True,
    )
    return proc


def main(argv: list[str] | None = None) -> int:
    """Open the source Nexus Workbench with its normal backend supervisor."""
    args = list(sys.argv[1:] if argv is None else argv)
    harness = APP_ROOT / "harness"
    if is_frozen() or not (harness / "package.json").is_file():
        print("请打开 Nexus 桌面应用，或从源码启动 Nexus 工作台。"
              "如需单独启动科研 API，请使用 --backend-only。", file=sys.stderr)
        return 1

    env = os.environ.copy()
    env.setdefault("NEXUS_PYTHON_BIN", sys.executable)
    env["ASSISTANT_DATA_DIR"] = str(data_root().resolve())
    if not (env.get("NEXUS_BACKEND_URL") or env.get("APP_PORT")):
        live = read_live_runtime_service(verify_http=True)
        if live and live["mode"] == "background":
            env["APP_PORT"] = str(live["port"])

    if sys.platform == "win32":
        pnpm = shutil.which("pnpm")
        if not pnpm:
            print("找不到 pnpm。请按安装指南准备 Node.js 和 pnpm，再启动 Nexus 工作台。", file=sys.stderr)
            return 1
        env["NO_PROXY"] = env["no_proxy"] = "127.0.0.1,localhost,::1"
        command = [pnpm, "--dir", str(harness), "run", "start:web", *args]
    else:
        command = ["bash", str(APP_ROOT / "scripts" / "dev" / "start_nexus.sh"), *args]

    try:
        return subprocess.run(command, cwd=APP_ROOT, env=env, check=False).returncode
    except KeyboardInterrupt:
        return 130
    except OSError as exc:
        print(f"Nexus 工作台启动失败，请检查安装步骤和本机依赖。{exc.strerror}", file=sys.stderr)
        return 1


def _hide_macos_dock_icon() -> None:
    if sys.platform == "darwin":
        try:
            from AppKit import NSApplication

            NSApplication.sharedApplication().setActivationPolicy_(2)
        except Exception:
            pass


def main_background_service() -> int:
    """后台常驻入口。桌面后端运行期间等待，接管后在本进程内运行后端。"""
    _hide_macos_dock_icon()
    os.environ.setdefault("RA_BACKGROUND_SERVICE", "1")
    lock = SingleInstanceLock(port=BACKGROUND_LOCK_PORT)
    acquired, _ = lock.acquire()
    if not acquired:
        print("后台常驻服务已在运行")
        return 0

    stop_event = threading.Event()
    server = None

    def request_stop(signum, frame) -> None:
        stop_event.set()
        if server is not None:
            server.request_stop()

    previous_handlers = {}
    try:
        for sig in (signal.SIGTERM, signal.SIGINT):
            previous_handlers[sig] = signal.signal(sig, request_stop)

        pid = os.getpid()
        while not stop_event.is_set():
            live = read_live_runtime_service(verify_http=True)
            if not (live and live["mode"] == "gui" and live["pid"] != pid):
                break
            stop_event.wait(1.5)
        if stop_event.is_set():
            return 0

        try:
            port = _find_free_port(PREFERRED_PORT)
        except (RuntimeError, ValueError) as exc:
            print(f"❌ 后台常驻服务启动失败: {exc}", file=sys.stderr)
            return 1
        server = _InProcessServer(port)
        server.start()
        ready = _wait_for_port("127.0.0.1", port, timeout=60, stop_event=stop_event)
        if ready and not stop_event.is_set() and server.poll() is None:
            write_runtime_service(pid=pid, port=port, mode="background")
            while not stop_event.is_set() and server.poll() is None:
                stop_event.wait(0.5)
        elif not stop_event.is_set():
            print("后台常驻服务启动超时", file=sys.stderr)
    finally:
        try:
            if server is not None:
                server.terminate()
        finally:
            try:
                clear_runtime_service(os.getpid())
            finally:
                lock.release()
                for sig, handler in previous_handlers.items():
                    signal.signal(sig, handler)
    return 0 if stop_event.is_set() else 1


def main_mcp_server(argv: list[str] | None = None) -> int:
    """无头 MCP 服务模式（供 Electron 冻结态内置零 Python 依赖启动 17 工具 MCP）。"""
    args = [token for token in (sys.argv[1:] if argv is None else argv) if token != "--mcp-server"]
    from mcp_server.server import serve
    serve(args)
    return 0


def main_dev(argv: list[str] | None = None) -> int:
    """开发模式：不弹窗，只起后端。访问 http://127.0.0.1:7860"""
    args = list(sys.argv[1:] if argv is None else argv)
    requested_port = PREFERRED_PORT
    for i, token in enumerate(args):
        if token.startswith("--port="):
            requested_port = int(token.split("=", 1)[1])
        elif token == "--port" and i + 1 < len(args):
            requested_port = int(args[i + 1])

    if is_frozen():
        os.environ["APP_PORT"] = str(requested_port)
        sys.argv = [sys.argv[0], "--port", str(requested_port)]
        from app.backend.server import main as backend_main
        backend_main()
        return 0

    try:
        port = requested_port if ("--port" in args or any(a.startswith("--port=") for a in args)) else _find_free_port(PREFERRED_PORT)
    except (RuntimeError, ValueError) as exc:
        print(f"❌ {exc}", file=sys.stderr)
        return 1
    print(f"Dev mode: 后端在 http://127.0.0.1:{port}/")
    backend = _start_backend(port)
    if not _wait_for_port("127.0.0.1", port):
        backend.terminate()
        print("后端起不来")
        return 1
    print("按 Ctrl+C 停止")
    try:
        backend.wait()
        return 0
    except KeyboardInterrupt:
        backend.terminate()
        return 0


if __name__ == "__main__":
    if "--verify-reading-bundle" in sys.argv:
        from app.bundle_verify import main as verify_bundle_main
        sys.exit(verify_bundle_main(sys.argv[1:]))
    elif "--mcp-server" in sys.argv:
        sys.exit(main_mcp_server(sys.argv[1:]))
    elif "--dev" in sys.argv or "--backend-only" in sys.argv:
        sys.exit(main_dev(sys.argv[1:]))
    elif "--background-service" in sys.argv:
        sys.exit(main_background_service())
    else:
        sys.exit(main())
