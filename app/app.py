r"""app.app — 桌面 GUI app 主入口（PyWebView）。

启动流程：
1. 单实例锁（防止用户双开冲突）
2. 本地 Web 端口默认固定 7860（支持用户在设置中自定义，或开启自动寻找空闲端口 / 通过 APP_PORT、APP_AUTO_PORT 覆盖）
3. 启动后端（uvicorn/FastAPI）在子进程
4. 后端 watchdog（崩了自动重启 + 上限 3 次）
5. 检查 ollama（缺失 → 不阻塞，UI 引导）
6. 弹 PyWebView 窗口，指向 localhost:7860
7. 关窗 → 停后端 → 释放单实例锁

打包（请使用各平台打包脚本，不要手拼 pyinstaller 参数）：
- macOS:   `./packaging/macos/build_app.sh --clean`
- Windows: `.\packaging\windows\build_app.ps1 -Clean`
- Linux:   `./packaging/linux/build_appimage.sh`

⚠️ **不自动跑 pip install / pyinstaller**（要 GUI 验证 + 跨平台测试）。
用户本地跑 `pip install -r requirements-app.txt` 然后 `python -m app.app` 即可。
"""
from __future__ import annotations

import errno
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from pathlib import Path
from typing import Optional, Tuple

from core.background_service import (
    BACKGROUND_LOCK_PORT,
    PREFERRED_PORT,
    clear_runtime_service,
    find_available_port,
    kickstart_if_installed,
    read_live_runtime_service,
    read_saved_port_preferences,
    write_runtime_service,
)
from core.paths import data_root, is_frozen
from app.desktop_bridge import DesktopBridge as _DesktopBridge
import logging
logger = logging.getLogger(__name__)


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


def _serve_pid_on_lock_port(sock: socket.socket) -> None:
    """后台线程：响应 lock 端口的 PID 查询请求。

    协议：收到 "PID\n" 后回 "PID <os.getpid()>\n"。
    """
    while True:
        try:
            conn, _ = sock.accept()
        except OSError:
            return  # socket 关了
        try:
            conn.settimeout(1.0)
            data = conn.recv(64)
            if data.strip() == b"PID":
                conn.sendall(f"PID {os.getpid()}\n".encode("utf-8"))
        except Exception as _exc:
            logger.debug("Ignored error in %s: %s", __name__, _exc)
        finally:
            try:
                conn.close()
            except OSError:
                pass


# ────────────────────────── 端口 + 后端 ──────────────────────────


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


def _start_backend(port: int, splash_window=None):
    """起后端。

    - 开发态：uvicorn 跑在子进程（崩了不影响 GUI 进程）
    - frozen（.app）：**不能**用子进程 —— `sys.executable` 是 .app 自己的可执行文件，
      `sys.executable -m uvicorn` 会变成给 GUI 传参数（再弹一个窗口）。
      所以改成在同一进程的后台线程里跑 uvicorn。
    """
    if is_frozen():
        return _InProcessServer(port).start()
    return _start_backend_subprocess(port)


async def _background_backend(scope, receive, send) -> None:
    from app.backend.server import app

    # 首启页的 Esc 仍可关闭窗口。常驻后端继续为飞书和后续窗口服务。
    if scope["type"] == "http" and scope["method"] == "POST" and scope["path"] == "/app/quit":
        from starlette.responses import JSONResponse

        await JSONResponse({"ok": True})(scope, receive, send)
        return
    await app(scope, receive, send)


class _InProcessServer:
    """进程内 uvicorn（打包桌面和后台常驻模式使用）。

    对外伪装成 ``subprocess.Popen`` 的最小子集（poll / wait / terminate / kill），
    这样 ``BackendWatchdog`` 那套「轮询存活 → 死了重启」的逻辑两种模式共用一套代码。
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


def _start_backend_subprocess(port: int, splash_window=None) -> subprocess.Popen:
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


class BackendWatchdog:
    """后端 watchdog：崩了自动重启，上限 3 次。

    - 后台线程每秒检查一次进程是否还活着
    - 死了 → 重启 + 等待端口恢复
    - 连续重启 3 次 → 停止 + 提示用户
    """

    def __init__(self, port: int, max_restarts: int = 3, splash_window=None) -> None:
        self.port = port
        self.max_restarts = max_restarts
        self.restart_count = 0
        self.proc: Optional[subprocess.Popen] = None
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self.last_error: Optional[str] = None
        self.splash_window = splash_window

    def start(self) -> subprocess.Popen:
        with self._lock:
            self.proc = _start_backend(self.port)
        self._thread = threading.Thread(target=self._watch, daemon=True)
        self._thread.start()
        return self.proc

    def _watch(self) -> None:
        while not self._stop.is_set():
            time.sleep(1.0)
            with self._lock:
                proc = self.proc
            if proc is None:
                continue
            ret = proc.poll()
            if ret is not None:
                # 后端死了
                if self._stop.is_set():
                    return
                self.last_error = f"Backend exited (code={ret})"
                print(f"[watchdog] {self.last_error}", file=sys.stderr)
                if self.restart_count >= self.max_restarts:
                    print(
                        f"[watchdog] reached max_restarts={self.max_restarts}, giving up",
                        file=sys.stderr,
                    )
                    return
                self.restart_count += 1
                print(f"[watchdog] restarting ({self.restart_count}/{self.max_restarts})",
                      file=sys.stderr)
                if self._stop.wait(1.0):
                    return
                with self._lock:
                    if self._stop.is_set():
                        return
                    self.proc = _start_backend(self.port)
                _wait_for_port("127.0.0.1", self.port, timeout=10)

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            proc = self.proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            except Exception as e:
                print(f"[watchdog] terminate error: {e}", file=sys.stderr)


# ────────────────────────── Ollama 引导 ──────────────────────────


def _ollama_bootstrap() -> Tuple[str, str]:
    """检查 ollama；返回 (state, note)，state ∈ {"ready", "skip", "need"}。

    ⚠ 2026-10-02 修：原来叫 `_ensure_ollama_ready()`，**只返回 str | None**，
      而 None 有**两种**含义：
        1. provider 不是 ollama —— 压根没检查（早几年的注释里就写明"只在
           provider 真的是 ollama 时才查"，免得 MiniMax/OpenAI 用户每次
           启动都被弹「ollama 未安装」）
        2. provider 是 ollama 且 installed/running/models 三项都真
      调用处分辨不了，于是**两种情况都打印「✓ ollama 就绪」**。
      实测（本机 provider=openai）：`which ollama` → not found、
      11434 端口无监听、启动日志照样写「✓ ollama 就绪」。
      **日志在骗人，读日志的人也会被骗** —— 我自己就差点据此得出
      「这台机器已经装好 ollama 了」的结论。
      顺带：函数名 `_ensure_ollama_ready` 也不再描述它做的事，直接改名。

    ⚠ 只在 provider 真的是 ollama 时才查。用 MiniMax / OpenAI 兼容 / Anthropic
      的用户跟 ollama 毫无关系，但以前这里无条件检查，于是每次启动都弹
      「ollama 未安装」——看到的人只会以为自己哪里配错了。

    Returns:
        ("ready", note) → 确认就绪，note 是真的状态（版本 + 模型数）
        ("skip",  note) → **没检查**（provider 与 ollama 无关），note 必须说清这一点
        ("need",  note) → 需要引导，note 是引导文案
    """
    # 降级优先：读不到 provider 就退回检查，宁可多一句提示，也不要漏掉真没装的情况
    try:
        from app.backend import config as cfg_mod
        provider = str(getattr(cfg_mod.config.llm, "provider", "") or "").strip().lower()
    except Exception:
        provider = ""
    if provider and provider != "ollama":
        return "skip", f"当前 provider={provider}，与 ollama 无关 —— **未检查**"

    try:
        from app.installer import check_status
    except ImportError:
        return "skip", "app.installer 不可用 —— **未检查**"
    try:
        st = check_status()
    except Exception as e:
        return "need", f"检查 ollama 时出错: {e}"

    if not st.installed:
        return "need", (
            "ollama 未安装。\n\n"
            f"{st.install_hint or ''}\n\n"
            "安装好后重启 app，或在 app [设置] → [安装 LLM] 引导。"
        )
    if not st.running:
        return "need", (
            "ollama 已装但 daemon 没起。\n\n"
            "请在终端运行 `ollama serve`，或重启 app。"
        )
    if not st.models:
        return "need", (
            "ollama 已就绪但还没拉模型。\n\n"
            "在 app [设置] → [安装 LLM] 一键拉，或手动 `ollama pull qwen3:8b`。"
        )
    ver = (st.version or "").splitlines()[0] if st.version else "版本未知"
    return "ready", f"ollama 就绪（{ver}，{len(st.models)} 个模型）"


# ────────────────────────── 前端回退（pywebview 没装） ──────────────────────────


def _run_browser_fallback(port: int, backend: subprocess.Popen | None) -> None:
    """pywebview 没装时退到浏览器模式。"""
    url = f"http://127.0.0.1:{port}/"
    print(f"⚠️ pywebview 未装，退到浏览器模式：{url}")
    print("   pip install 'pywebview[qt]'  装好下次会弹窗口")
    time.sleep(1)
    try:
        webbrowser.open(url)
    except Exception as e:
        print(f"[error] 打开浏览器失败: {e}")
        print(f"   手动访问: {url}")
    print("\n按 Ctrl+C 退出")
    try:
        if backend is None:
            threading.Event().wait()
        else:
            backend.wait()
    except KeyboardInterrupt:
        if backend is not None:
            backend.terminate()


# ────────────────────────── 主入口 ──────────────────────────


def _setup_runtime_logging() -> None:
    """frozen 模式下把 stdout/stderr 落到日志文件。

    从 Finder 双击 .app 启动时没有终端，print 出来的启动过程（端口、后端状态、
    ollama 检查、异常栈）全都无处可去 —— 出问题就变成「窗口不出来，什么都不知道」。
    所以打包态统一重定向到 ``<数据根>/logs/app.log``。
    """
    if not is_frozen():
        return
    try:
        log_dir = data_root() / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_file = log_dir / "app.log"
        # 行缓冲，保证崩溃时已写入的内容不丢
        stream = open(log_file, "a", encoding="utf-8", buffering=1)
        sys.stdout = stream
        sys.stderr = stream
        print(f"\n===== 启动 {time.strftime('%Y-%m-%d %H:%M:%S')} "
              f"(pid={os.getpid()}) =====")
    except Exception as e:
        # 落不了盘就算了，不能因为日志失败把 app 搞挂
        logger.debug("Ignored error in %s: %s", __name__, e)


def _on_loaded(window, callback) -> None:
    """挂 loaded 事件回调，兼容 pywebview 4.x / 5.x / 6.x。

    4.x   : ``window.loaded += cb``
    5.x/6.x: ``window.events.loaded += cb``（EventContainer）
    打包机上装到哪个版本都可能，所以两套都探一遍。
    """
    events = getattr(window, "events", None)
    loaded = getattr(events, "loaded", None) if events is not None else None
    if loaded is not None:
        loaded += callback
    else:
        window.loaded += callback


def first_run_target_url(port: int, is_first_run: bool,
                         welcome_exists: bool) -> str:
    """首次启动 / 非首启，窗口该导航到哪个 URL。

    抽成纯函数是为了让「首启**必须**走 http」这条规则**可执行、可测**：
    它原来是 `main()` 里的一行内联表达式，测它只能去正则扒源码，
    而扒源码的判据天生看不见「表达式算出来是什么」——
    只看见 `f"file://{welcome_path}"` 这几个字符。

    `welcome_exists` 是故意留出来的参数而不是在里面查文件：
    调用点已经算好了路径，函数不该再去摸磁盘（也就更好测）。
    welcome.html 缺失时回主界面 —— 宁可少一步引导，不要 404 白屏。
    """
    if is_first_run and welcome_exists:
        # ⚠ 必须是 http。`file://` 下根相对路径解析到 `file:///`，
        #   welcome 页的跳转、fetch、Esc 退出**三个全部失效**，
        #   详细后果见 `main()` 里 target_url 上方的注释。
        return "http://127.0.0.1:%d/welcome" % port
    return "http://127.0.0.1:%d/" % port


def main() -> int:
    """桌面 app 主入口。"""
    start_time = time.time()

    _setup_runtime_logging()

    print("=" * 60)
    print("  Research Assistant — 桌面版")
    print("=" * 60)
    print(f"  工作目录: {APP_ROOT}")
    print(f"  数据目录: {data_root()}")
    print(f"  打包模式: {'frozen (.app)' if is_frozen() else '源码'}")
    print(f"  PID:      {os.getpid()}")
    print()

    # 1. 单实例锁
    print("[1/6] 检查单实例 ...")
    # 锁端口可覆盖（ASSISTANT_LOCK_PORT）：装好的 app 和开发态实例想同时跑时用。
    # 默认 47829。改端口后两个实例可以并存，各自独立选后端端口。
    lock_port = int(os.environ.get("ASSISTANT_LOCK_PORT", "47829") or 47829)
    lock = SingleInstanceLock(port=lock_port)
    acquired, existing_pid = lock.acquire()
    if not acquired:
        msg = (
            f"❌ 已有 Research Assistant 在跑 (PID={existing_pid or '?'})。\n"
            f"   先关掉那个窗口再启动新的。\n"
        )
        print(msg)
        # 用 stderr 让窗口模式也能看到
        print(msg, file=sys.stderr)
        # 简单弹个原生对话框（如果可能）
        _show_simple_dialog(
            title="Nexus 已在运行",
            message=msg + "\n按 OK 退出。",
        )
        return 1
    # 起 PID 响应线程
    threading.Thread(target=_serve_pid_on_lock_port, args=(lock._sock,),
                     daemon=True).start()
    print("✓ 单实例锁已获取")

    # 2. 选端口 + 启后端（带 watchdog）
    print("[2/6] 启动后端 ...")
    attached_to_background = False
    watchdog = None
    try:
        existing = read_live_runtime_service(verify_http=True)
        attached_to_background = bool(existing and existing["mode"] == "background")
        try:
            port = existing["port"] if attached_to_background else _find_free_port(PREFERRED_PORT)
        except (RuntimeError, ValueError) as exc:
            msg = f"❌ {exc}"
            print(msg)
            print(msg, file=sys.stderr)
            _show_simple_dialog(title="Nexus 端口不可用", message=str(exc))
            return 1
        print(f"      port = {port}")

        print("[3/6] 等待后端就绪 ...")
        try:
            import webview
        except ImportError:
            proc = None
            if not attached_to_background:
                proc = _start_backend(port)
                _publish_gui_runtime(port)
            _run_browser_fallback(port, proc)
            return 0

        if not attached_to_background:
            watchdog = BackendWatchdog(port=port, max_restarts=3)
            watchdog.start()
            _publish_gui_runtime(port)

        return _run_gui(port, webview, start_time)
    finally:
        if attached_to_background:
            print("\n关窗 → 保留后台常驻服务运行")
            lock.release()
        else:
            print("\n关窗 → 停后端")
            try:
                try:
                    clear_runtime_service(os.getpid())
                except OSError as exc:
                    logger.warning("清理桌面服务状态失败: %s", exc)
                finally:
                    if watchdog is not None:
                        watchdog.stop()
            finally:
                lock.release()
                try:
                    kickstart_if_installed()
                except Exception as exc:
                    logger.debug("后台服务接管失败: %s", exc)


def _publish_gui_runtime(port: int) -> None:
    try:
        write_runtime_service(pid=os.getpid(), port=port, mode="gui")
    except OSError as exc:
        logger.warning("写入桌面服务状态失败: %s", exc)


def _run_gui(port: int, webview, start_time: float) -> int:
    # 检查是否首次启动（通过配置文件）
    config_file = data_root() / "config.json"
    is_first_run = not config_file.exists()

    # ── 单一窗口流程 ──
    # 早先的写法是「splash 窗口 + 主窗口」两个，切换时调 destroy 关掉 splash。
    # 但 pywebview 不允许在 webview.start() 之前销毁窗口（报
    # "Main window failed to start"），splash 会残留在屏幕上。
    # 改成只开一个窗口：先加载 splash，GUI 起来后（loaded 事件里）等后端就绪，
    # 再把**同一个窗口**导航到主界面并放大。少一个窗口，也没有销毁时序问题。
    frontend_dir = APP_ROOT / "app" / "frontend"
    splash_path = frontend_dir / "splash.html"
    welcome_path = frontend_dir / "welcome.html"
    main_url = f"http://127.0.0.1:{port}/"
    # 首次启动优先进 welcome 页（它会引导导入论文）
    #
    # ⚠ 这里必须走 **http**，不能走 file://（2026-10-03 修的真实死路）。
    #   下面是三个各自独立、且后果都不可逆的故障 —— 它们都源于
    #   `file://` 页面里的根相对路径是解析到 `file:///` 而不是后端的：
    #
    #   1. **首启用户进不去主界面**。`welcome.html:361/366` 的
    #      `window.location.href = '/'` 在 file:// origin 下解析成
    #      `file:///` —— 点「开始使用」/「跳过直接使用」直接进死路，
    #      没有退路。安装包已经对外分发，这是**每个新用户 100% 撞上**的那条。
    #   2. **页内 fetch 全部打不到后端**。`welcome.html:348` 的
    #      `POST /setup/profile` 必然失败。
    #   3. **Esc 退出留下孤儿后端**。`welcome.html:372` 写的是
    #      `fetch('/app/quit').finally(() => window.close())` ——
    #      fetch 在 file:// 下必然 reject，`finally` 照样执行 window.close()，
    #      于是**窗口关了、后端进程还在跑**。用户以为退出了，端口还占着，
    #      下次启动就报端口占用。开发期实测：一次误按 Esc 能留下一个
    #      杀不掉的 uvicorn。
    #
    #   走 http 之后这三条同时消失：根相对路径解析到后端，fetch 能到，
    #   Esc 真的能退出。
    #
    #   后端本来就有这个路由（`server.py:510` 的 `/welcome`），一直没人用上；
    #   welcome.html 完全自包含（无任何外链资源），走 http 零副作用。
    #   `welcome_path.exists()` 这个前置条件保留：frozen 态下
    #   app.py 与 server.py 解析到同一个 `sys._MEIPASS/app/frontend`，
    #   但文件缺失时宁可回主界面，也不要 404。
    #
    # ⚠ splash 那一步**仍然是 file://**，且这是有意的：建窗时后端还没起来，
    #   走 http 会白屏。它页内的 `fetch('/health')`（`splash.html:105`）
    #   因此永远失败、状态条一直停在「等待服务…」—— 真实但无害，
    #   因为跳转由下面 `on_splash_loaded` → `win.load_url()` 兜住，
    #   不依赖页面自己跳。splash 的 Esc 有和上面第 3 条同样的孤儿问题。
    target_url = first_run_target_url(port, is_first_run,
                                      welcome_path.exists())

    window = webview.create_window(
        title="Nexus",
        url=f"file://{splash_path}",
        # 直接按最终尺寸开窗（splash 只是它的首屏内容），省掉「小窗 → resize 大窗」
        # 这一步。splash 用的是 flex 居中 + 渐变背景，任何尺寸下都好看。
        width=1180,
        height=800,
        # 必须 True。这个窗口先用 splash 再切到主界面（单窗口流程），
        # 但它是最终那个窗口，得能缩放/全屏。
        # 之前这里沿用了 splash 的 resizable=False，结果 macOS 的绿色缩放按钮
        # 被禁用（cocoa 后端只有 window.resizable 为真才加 NSResizableWindowMask），
        # 用户表现为「窗口不能全屏」。
        resizable=True,
        min_size=(800, 600),
        text_select=False,
        # 页面唯一的原生能力：把外部链接交给系统浏览器。
        # pywebview 6.2.1 没有 open_in_browser，而 WKWebView 里
        # `<a target="_blank">` 默认什么都不做 ⇒ 「打开原文 ↗」点了没反应，
        # 而那 15 篇被 200k 截断的论文（最大丢 66%）**唯一**的读全出口
        # 就是这个链接。详见 app/desktop_bridge.py。
        # 前端只在 `window.pywebview.api.open_external` 存在时才走这里，
        # 浏览器 / 开发模式行为不变。
        js_api=_DesktopBridge(),
    )

    # 4. 检查 ollama（不阻塞）
    print("[4/6] 检查 LLM ...")
    # ⚠ 三种状态必须分开说。旧代码只有 `warn or "✓ ollama 就绪"`，
    #   于是「压根没检查」也被报成「就绪」（provider=openai 的用户必中）。
    _ollama_state, _ollama_note = _ollama_bootstrap()
    if _ollama_state == "need":
        print("⚠️  " + _ollama_note.replace("\n", " | "))
    elif _ollama_state == "skip":
        print("· " + _ollama_note)
    else:
        print("✓ " + _ollama_note)

    _navigated = threading.Event()

    def _navigate_to_app(win) -> None:
        """把窗口从 splash 切到主界面（幂等，只执行一次）。"""
        if _navigated.is_set():
            return
        _navigated.set()
        try:
            win.set_title("Nexus")
            win.load_url(target_url)
            # 窗口已经按最终尺寸（1180x800）开好了，这里不用再 resize
            print("✓ 已切到主界面")
        except Exception as e:
            # 自己兜住：pywebview 内部会 logger.exception 静默吞掉回调里的异常，
            # 不自己接住的话，窗口就永远停在 splash 而日志里什么都看不到
            print(f"[error] 切换主界面失败: {type(e).__name__}: {e}", file=sys.stderr)

    def on_splash_loaded(window, *args, **kwargs) -> None:
        """splash 加载完 = GUI 已经跑起来了，这时候等后端不会白屏。

        ⚠️ 第一个参数**必须叫 window**：pywebview 6.x 的事件派发按参数名判断怎么调
           —— 无参就调 `func()`；含 window 参数就调 `func(self._window, ...)`；
           都不匹配就调 `func(*args)`。写成 `func(win, w)` 会走第三条，缺参数报错，
           而且异常被 pywebview 内部 logger 静默吞掉，表现为窗口永远停在 splash。
        """
        try:
            if not _wait_for_port("127.0.0.1", port, timeout=60):
                print("❌ 后端 60s 内没起来", file=sys.stderr)
                try:
                    window.evaluate_js("""
                        if (window.showStartupError) {
                            window.showStartupError('后端启动超时', '请重启应用', 'lsof -i :%d');
                        }
                    """ % port)
                except Exception as _exc:
                    logger.debug("Ignored error in %s: %s", __name__, _exc)
                return
            elapsed = time.time() - start_time
            print(f"✓ 后端已启动: {main_url} (耗时: {elapsed:.1f}s)")
            _navigate_to_app(window)
        except Exception as e:
            print(f"[error] splash 回调异常: {type(e).__name__}: {e}", file=sys.stderr)

    _on_loaded(window, on_splash_loaded)

    # 兜底：loaded 事件在 pywebview 各版本行为不一致（4.x 回调签名、5/6 事件容器都变过），
    # 万一没触发，就由后台线程盯端口，就绪后自己切主界面。
    # cocoa 的 load_url 走 AppHelper.callAfter 派发到主线程，跨线程调用安全。
    def _fallback_navigator() -> None:
        if _wait_for_port("127.0.0.1", port, timeout=90):
            if not _navigated.is_set():
                print("⚠️  loaded 事件未触发，用兜底线程切换主界面")
                _navigate_to_app(window)

    threading.Thread(target=_fallback_navigator, name="fallback-nav", daemon=True).start()

    # 5/6. 启动窗口
    print("[5/6] 打开窗口 ...")
    print("[6/6] 启动 GUI 主循环 ...")
    rc = 0
    try:
        webview.start()
    except Exception as e:
        print(f"[error] webview.start 失败: {e}", file=sys.stderr)
        rc = 1
    return rc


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


def _show_simple_dialog(title: str, message: str) -> None:
    """跨平台弹个原生错误对话框（pywebview 优先，否则 AppleScript / msg / zenity）。"""
    # 1. 试 pywebview
    try:
        import webview
        webview.create_window(title=title, html=f"<h2>{title}</h2><pre>{message}</pre>",
                              width=500, height=300)
        return  # 让主循环弹；这里简单点直接用 alerting
    except Exception as _exc:
        logger.debug("Ignored error in %s: %s", __name__, _exc)

    # 2. 平台原生
    plat = sys.platform
    try:
        if plat == "darwin":
            # macOS 用 AppleScript
            script = f'display dialog "{message}" with title "{title}" with icon caution buttons {{"OK"}}'
            subprocess.run(["osascript", "-e", script], check=False, timeout=5)
        elif plat.startswith("win"):
            # Windows 用 msg（系统自带）
            subprocess.run(["msg", "*", f"/TIME:30", f"{title}: {message}"],
                           check=False, timeout=5)
        else:
            # Linux 用 zenity（如果装了）
            subprocess.run(
                ["zenity", "--warning", f"--title={title}", f"--text={message}"],
                check=False, timeout=5,
            )
    except Exception as e:
        print(f"[dialog-fail] {e}", file=sys.stderr)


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
