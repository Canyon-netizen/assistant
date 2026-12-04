"""管理 macOS 后台常驻服务，以及桌面和后台进程共用的运行描述文件。"""
from __future__ import annotations

import json
import os
import plistlib
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from core.file_io import atomic_json_write
from core.paths import data_root, is_frozen

LABEL = "com.researchassistant.background"
BACKGROUND_LOCK_PORT = 47830
PREFERRED_PORT = 7860


def read_saved_port_preferences() -> tuple[int, bool]:
    """从 config.json 读取用户配置的本地端口与自动找空闲端口开关。"""
    cfg_path = data_root() / "config.json"
    port = PREFERRED_PORT
    auto_find = False
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return port, auto_find
    general = data.get("general") if isinstance(data, dict) else None
    if isinstance(general, dict):
        raw_port = general.get("server_port")
        if type(raw_port) is int and 1 <= raw_port <= 65535:
            port = raw_port
        raw_auto = general.get("auto_find_free_port")
        if isinstance(raw_auto, bool):
            auto_find = raw_auto
    return port, auto_find


def is_port_available(port: int, host: str = "127.0.0.1") -> bool:
    """探测本地 TCP 端口是否可绑定（使用 SO_REUSEADDR 避免 TIME_WAIT 误报）。"""
    if type(port) is not int or not 1 <= port <= 65535:
        return False
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, port))
            return True
        except OSError:
            return False


def find_available_port(
    preferred: int = PREFERRED_PORT,
    *,
    host: str = "127.0.0.1",
    search_span: int = 100,
) -> int:
    """从 preferred 起按序寻找可用空闲端口；范围内均被占用时回退到系统分配空闲端口。"""
    start = preferred if (type(preferred) is int and 1 <= preferred <= 65535) else PREFERRED_PORT
    end = min(65535, start + max(0, int(search_span)))
    for candidate in range(start, end + 1):
        if is_port_available(candidate, host=host):
            return candidate
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((host, 0))
        return int(s.getsockname()[1])


def plist_path(home: Path | None = None) -> Path:
    return (home or Path.home()) / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def log_path() -> Path:
    return data_root() / "logs" / "background_service.log"


def runtime_service_path() -> Path:
    return data_root() / "runtime_service.json"


def write_runtime_service(*, pid: int, port: int, mode: str) -> Path:
    if mode not in ("background", "gui"):
        raise ValueError(f"无效的服务模式: {mode}")
    path = runtime_service_path()
    atomic_json_write(path, {
        "pid": int(pid), "port": int(port), "mode": mode, "started_at": time.time(),
    })
    return path


def _read_runtime_service(path: Path) -> dict | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def clear_runtime_service(pid: int | None = None) -> None:
    path = runtime_service_path()
    if pid is not None:
        current = _read_runtime_service(path)
        if current is None or type(current.get("pid")) is not int or current["pid"] != pid:
            return
    path.unlink(missing_ok=True)


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except (ProcessLookupError, ValueError, OverflowError):
        return False
    return True


def _probe_local_backend(port: int, timeout: float = 0.8) -> bool:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://127.0.0.1:{port}/health", timeout=timeout) as response:
            return response.status == 200
    except OSError:
        return False


def read_live_runtime_service(*, verify_http: bool = True) -> dict | None:
    live = _read_runtime_service(runtime_service_path())
    if live is None:
        return None
    pid, port, mode = live.get("pid"), live.get("port"), live.get("mode")
    if type(pid) is not int or pid <= 0 or type(port) is not int or not 1 <= port <= 65535:
        return None
    if mode not in ("background", "gui") or not _pid_alive(pid):
        return None
    if verify_http and not _probe_local_backend(port):
        return None
    return live


def build_launchagent_plist(
    *, app_root: Path | None = None, executable: str | None = None,
    frozen: bool | None = None, home: Path | None = None,
) -> dict:
    home_dir = home or Path.home()
    exe = executable or sys.executable
    frozen = is_frozen() if frozen is None else frozen
    log = str(log_path())
    plist = {
        "Label": LABEL,
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},
        "ProcessType": "Background",
        "EnvironmentVariables": {
            "HOME": str(home_dir),
            "PATH": f"/opt/homebrew/bin:/opt/homebrew/sbin:/usr/local/bin:{home_dir}/.local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
            "RA_BACKGROUND_SERVICE": "1",
        },
        "StandardOutPath": log,
        "StandardErrorPath": log,
    }
    if frozen:
        installed_exe = Path("/Applications/Nexus.app/Contents/MacOS/Nexus")
        if not installed_exe.exists():
            installed_exe = Path("/Applications/ResearchAssistant.app/Contents/MacOS/ResearchAssistant")
        plist["ProgramArguments"] = [str(installed_exe) if installed_exe.exists() else exe,
                                     "--background-service"]
    else:
        plist["ProgramArguments"] = [exe, "-m", "app.app", "--background-service"]
        plist["WorkingDirectory"] = str(app_root or Path(__file__).resolve().parents[1])
    return plist


def _run_launchctl(args: list[str], timeout: float = 8.0) -> tuple[int, str]:
    try:
        result = subprocess.run(
            ["/bin/launchctl", *args], capture_output=True, text=True,
            timeout=timeout, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, str(exc)
    return result.returncode, (result.stderr or result.stdout).strip()


def get_status() -> dict:
    supported = sys.platform == "darwin"
    path = plist_path()
    installed = path.is_file()
    live = read_live_runtime_service()
    running = bool(live and live["mode"] == "background")
    if not supported:
        message = "当前仅 macOS 支持开机后台常驻（LaunchAgent）"
    elif running:
        message = "后台常驻服务正在运行"
    elif installed:
        message = "已开启开机后台常驻，后台服务尚未运行"
    else:
        message = "未开启开机后台常驻"
    return {
        "supported": supported,
        "label": LABEL,
        "installed": installed,
        "running": running,
        "pid": live["pid"] if running else None,
        "port": live["port"] if running else None,
        "mode": live["mode"] if live else "stopped",
        "plist_path": str(path),
        "message": message,
    }


def _service_result(status: str, message: str) -> dict:
    return {"status": status, "message": message, "service": get_status()}


def _write_plist(path: Path) -> None:
    content = plistlib.dumps(build_launchagent_plist(), fmt=plistlib.FMT_XML)
    path.parent.mkdir(parents=True, exist_ok=True)
    log_path().parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.",
                                         delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(content)
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def enable_background_service() -> dict:
    if sys.platform != "darwin":
        return _service_result("error", "当前仅 macOS 支持开机后台常驻")
    path = plist_path()
    try:
        _write_plist(path)
    except OSError as exc:
        return _service_result("error", f"写入 LaunchAgent 配置失败：{exc}")

    domain = f"gui/{os.getuid()}"
    target = f"{domain}/{LABEL}"
    _run_launchctl(["bootout", target])
    bootstrap = ["bootstrap", domain, str(path)]
    rc, _ = _run_launchctl(bootstrap)
    retry_bootstrap = rc != 0 and _run_launchctl(["print", target])[0] != 0
    enable_rc, enable_detail = _run_launchctl(["enable", target])
    if enable_rc != 0:
        return _service_result("error", f"开启 LaunchAgent 失败（{enable_rc}）：{enable_detail}")
    if retry_bootstrap:
        # launchctl disable 的状态会保留，重新启用后需要再试一次加载。
        rc, detail = _run_launchctl(bootstrap)
        if rc != 0 and _run_launchctl(["print", target])[0] != 0:
            return _service_result("error", f"加载 LaunchAgent 失败（{rc}）：{detail}")
    return _service_result("ok", "已开启开机后台常驻，开机后将自动连接飞书并在关闭窗口后保持在线。")


def disable_background_service() -> dict:
    if sys.platform != "darwin":
        return _service_result("error", "当前仅 macOS 支持开机后台常驻")
    try:
        plist_path().unlink(missing_ok=True)
    except OSError as exc:
        return _service_result("error", f"移除 LaunchAgent 配置失败：{exc}")

    target = f"gui/{os.getuid()}/{LABEL}"
    is_background = os.environ.get("RA_BACKGROUND_SERVICE") == "1"
    if not is_background:
        stop_rc, stop_detail = _run_launchctl(["bootout", target])
    rc, detail = _run_launchctl(["disable", target])
    if rc != 0:
        return _service_result("error", f"关闭 LaunchAgent 自启失败（{rc}）：{detail}")
    if is_background:
        return _service_result("ok", "已关闭开机后台自启；当前后台服务将在下次退出或重启后停止。")
    if stop_rc != 0 and _run_launchctl(["print", target])[0] == 0:
        return _service_result("error", f"停止后台服务失败（{stop_rc}）：{stop_detail}")
    return _service_result("ok", "已关闭开机后台常驻并停止后台服务。")


def kickstart_if_installed() -> bool:
    if sys.platform != "darwin":
        return False
    path = plist_path()
    if not path.is_file():
        return False
    domain = f"gui/{os.getuid()}"
    rc, _ = _run_launchctl(["kickstart", "-k", f"{domain}/{LABEL}"])
    if rc == 0:
        return True
    return _run_launchctl(["bootstrap", domain, str(path)])[0] == 0
