"""后台服务的 LaunchAgent 配置、运行状态和桌面接管回归测试。"""
import asyncio
import json
import os
import plistlib
import signal
import stat
import subprocess
import sys
import threading
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock, call

import pytest

from app import app as desktop
from core import background_service as service


@pytest.fixture
def service_paths(monkeypatch, tmp_path):
    home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setattr(service, "data_root", lambda: tmp_path / "data")
    monkeypatch.delenv("RA_BACKGROUND_SERVICE", raising=False)
    return home


@pytest.mark.parametrize("installed", ["nexus", "legacy", "neither"])
def test_frozen_launchagent(monkeypatch, service_paths, installed):
    nexus = Path("/Applications/Nexus.app/Contents/MacOS/Nexus")
    legacy = Path("/Applications/ResearchAssistant.app/Contents/MacOS/ResearchAssistant")
    installed_exe = nexus if installed == "nexus" else legacy
    original_exists = Path.exists

    def exists(path):
        if path == nexus:
            return installed == "nexus"
        if path == legacy:
            return installed in {"nexus", "legacy"}
        return original_exists(path)

    monkeypatch.setattr(Path, "exists", exists)
    monkeypatch.setattr(service, "is_frozen", lambda: True)
    plist = service.build_launchagent_plist(executable="/tmp/ResearchAssistant")
    assert plist["Label"] == service.LABEL
    assert plist["ProgramArguments"] == [
        str(installed_exe) if installed != "neither" else "/tmp/ResearchAssistant", "--background-service",
    ]
    assert "WorkingDirectory" not in plist
    assert plist["RunAtLoad"] is True
    assert plist["KeepAlive"] == {"SuccessfulExit": False}
    assert plist["ProcessType"] == "Background"
    env = plist["EnvironmentVariables"]
    assert env["HOME"] == str(service_paths)
    assert env["RA_BACKGROUND_SERVICE"] == "1"
    assert {"/opt/homebrew/bin", str(service_paths / ".local/bin")} <= set(env["PATH"].split(":"))
    assert plist["StandardOutPath"] == plist["StandardErrorPath"] == str(service.log_path())
    assert plistlib.loads(plistlib.dumps(plist, fmt=plistlib.FMT_XML)) == plist


def test_dev_launchagent(service_paths, tmp_path):
    plist = service.build_launchagent_plist(app_root=tmp_path, executable="/tmp/python", frozen=False)
    assert plist["ProgramArguments"] == ["/tmp/python", "-m", "app.app", "--background-service"]
    assert plist["WorkingDirectory"] == str(tmp_path)
    assert service.plist_path() == service_paths / "Library/LaunchAgents" / f"{service.LABEL}.plist"


def test_runtime_descriptor(monkeypatch, service_paths):
    kill = Mock()
    probe = Mock(return_value=True)
    monkeypatch.setattr(service.os, "kill", kill)
    monkeypatch.setattr(service, "_probe_local_backend", probe)
    monkeypatch.setattr(service.time, "time", lambda: 123.5)
    expected = {"pid": 321, "port": 8790, "mode": "background", "started_at": 123.5}

    path = service.write_runtime_service(pid=321, port=8790, mode="background")
    assert path == service.runtime_service_path()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert json.loads(path.read_text()) == expected
    assert service.read_live_runtime_service() == expected
    kill.assert_called_once_with(321, 0)
    probe.assert_called_once_with(8790)

    kill.side_effect = ProcessLookupError
    assert service.read_live_runtime_service() is None
    probe.assert_called_once()
    kill.side_effect = PermissionError
    probe.return_value = False
    assert service.read_live_runtime_service() is None
    assert service.read_live_runtime_service(verify_http=False) == expected

    service.clear_runtime_service(322)
    assert path.exists()
    service.clear_runtime_service(321)
    assert not path.exists()
    service.clear_runtime_service()


@pytest.mark.parametrize("payload", [
    "broken", "[]", '{"pid": true, "port": 7860, "mode": "gui"}',
    '{"pid": 0, "port": 7860, "mode": "gui"}',
    '{"pid": 321, "port": 65536, "mode": "gui"}',
    '{"pid": 321, "port": 7860, "mode": "other"}',
])
def test_invalid_runtime_descriptor(monkeypatch, service_paths, payload):
    kill = Mock()
    monkeypatch.setattr(service.os, "kill", kill)
    path = service.runtime_service_path()
    path.parent.mkdir()
    path.write_text(payload, encoding="utf-8")
    assert service.read_live_runtime_service() is None
    kill.assert_not_called()


def test_probe_uses_direct_health_request(monkeypatch):
    response = Mock(status=200)
    opener = Mock()
    opener.open.return_value.__enter__ = Mock(return_value=response)
    opener.open.return_value.__exit__ = Mock(return_value=False)
    build_opener = Mock(return_value=opener)
    monkeypatch.setattr(service.urllib.request, "build_opener", build_opener)

    assert service._probe_local_backend(8790)
    handler, = build_opener.call_args.args
    assert isinstance(handler, service.urllib.request.ProxyHandler)
    assert handler.proxies == {}
    opener.open.assert_called_once_with("http://127.0.0.1:8790/health", timeout=0.8)
    opener.open.side_effect = TimeoutError
    assert not service._probe_local_backend(8790)


@pytest.fixture
def launchctl(monkeypatch, service_paths):
    monkeypatch.setattr(service.sys, "platform", "darwin")
    run = Mock(return_value=subprocess.CompletedProcess([], 0, "", ""))
    monkeypatch.setattr(service.subprocess, "run", run)
    return run


def launchctl_call(*args):
    return call(["/bin/launchctl", *args], capture_output=True, text=True, timeout=8.0, check=False)


def test_enable_launchagent(launchctl):
    result = service.enable_background_service()
    path = service.plist_path()
    assert result["status"] == "ok"
    assert result["service"]["installed"] is True
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert path.read_bytes().startswith(b"<?xml")
    assert plistlib.loads(path.read_bytes()) == service.build_launchagent_plist()
    assert service.log_path().parent.is_dir()
    domain = f"gui/{os.getuid()}"
    target = f"{domain}/{service.LABEL}"
    assert launchctl.call_args_list == [
        launchctl_call("bootout", target),
        launchctl_call("bootstrap", domain, str(path)),
        launchctl_call("enable", target),
    ]


@pytest.mark.parametrize("loaded, retry_succeeds", [(True, False), (False, True), (False, False)])
def test_bootstrap_failure_checks_loaded_state(launchctl, loaded, retry_succeeds):
    ok = subprocess.CompletedProcess([], 0, "", "")
    error = subprocess.CompletedProcess([], 5, "", "测试加载错误")
    launchctl.side_effect = [
        error, error, ok if loaded else error, ok, ok if retry_succeeds else error, error,
    ]
    result = service.enable_background_service()
    assert result["status"] == ("ok" if loaded or retry_succeeds else "error")
    if not loaded and not retry_succeeds:
        assert "测试加载错误" in result["message"]
    target = f"gui/{os.getuid()}/{service.LABEL}"
    assert launchctl.call_args_list[2] == launchctl_call("print", target)


def test_unsupported_platform(monkeypatch, service_paths):
    monkeypatch.setattr(service.sys, "platform", "linux")
    run = Mock()
    monkeypatch.setattr(service, "_run_launchctl", run)
    for change in (service.enable_background_service, service.disable_background_service):
        result = change()
        assert result["status"] == "error"
        assert result["message"] == "当前仅 macOS 支持开机后台常驻"
        assert result["service"]["supported"] is False
        assert result["service"]["message"] == "当前仅 macOS 支持开机后台常驻（LaunchAgent）"
    assert not service.kickstart_if_installed()
    assert not service.plist_path().exists()
    run.assert_not_called()


@pytest.mark.parametrize("in_background", [False, True])
def test_disable_launchagent(monkeypatch, launchctl, in_background):
    path = service.plist_path()
    path.parent.mkdir(parents=True)
    path.touch()
    if in_background:
        monkeypatch.setenv("RA_BACKGROUND_SERVICE", "1")

    result = service.disable_background_service()
    assert result["status"] == "ok"
    assert result["service"]["installed"] is False
    assert not path.exists()
    target = f"gui/{os.getuid()}/{service.LABEL}"
    expected = [launchctl_call("disable", target)]
    if not in_background:
        expected.insert(0, launchctl_call("bootout", target))
    assert launchctl.call_args_list == expected


def test_kickstart_bootstraps_unloaded_agent(launchctl):
    assert not service.kickstart_if_installed()
    launchctl.assert_not_called()
    path = service.plist_path()
    path.parent.mkdir(parents=True)
    path.touch()
    launchctl.side_effect = [
        subprocess.CompletedProcess([], 3, "", "未加载"),
        subprocess.CompletedProcess([], 0, "", ""),
    ]
    assert service.kickstart_if_installed()
    domain = f"gui/{os.getuid()}"
    assert launchctl.call_args_list == [
        launchctl_call("kickstart", "-k", f"{domain}/{service.LABEL}"),
        launchctl_call("bootstrap", domain, str(path)),
    ]


def test_daemon_standby_and_handoff(monkeypatch, service_paths):
    actions = Mock()
    lock = actions.lock.return_value
    lock.acquire.return_value = (True, None)
    server = actions.server.return_value
    server.poll.return_value = None
    actions.read.side_effect = [{"mode": "gui", "pid": os.getpid() + 1}, None]
    actions.ready.return_value = True
    stop_event = threading.Event()
    event = Mock(wraps=stop_event)
    monkeypatch.setattr(desktop.threading, "Event", lambda: event)
    original_handlers = {signal.SIGTERM: signal.SIG_DFL, signal.SIGINT: signal.default_int_handler}
    handlers = original_handlers.copy()

    def set_handler(sig, handler):
        previous = handlers[sig]
        handlers[sig] = handler
        return previous

    monkeypatch.setattr(desktop.signal, "signal", set_handler)

    def wait(timeout):
        actions.wait(timeout)
        if timeout == 0.5:
            handlers[signal.SIGTERM](signal.SIGTERM, None)

    event.wait.side_effect = wait
    for name, mock in {
        "_hide_macos_dock_icon": actions.hide,
        "SingleInstanceLock": actions.lock,
        "read_live_runtime_service": actions.read,
        "_find_free_port": actions.find_port,
        "_InProcessServer": actions.server,
        "_wait_for_port": actions.ready,
        "write_runtime_service": actions.write,
        "clear_runtime_service": actions.clear,
    }.items():
        monkeypatch.setattr(desktop, name, mock)
    actions.find_port.return_value = 8790

    assert desktop.main_background_service() == 0
    assert os.environ["RA_BACKGROUND_SERVICE"] == "1"
    assert actions.mock_calls == [
        call.hide(), call.lock(port=47830), call.lock().acquire(),
        call.read(verify_http=True), call.wait(1.5), call.read(verify_http=True),
        call.find_port(7860), call.server(8790), call.server().start(),
        call.ready("127.0.0.1", 8790, timeout=60, stop_event=event), call.server().poll(),
        call.write(pid=os.getpid(), port=8790, mode="background"),
        call.server().poll(), call.wait(0.5), call.server().request_stop(),
        call.server().terminate(), call.clear(os.getpid()), call.lock().release(),
    ]
    assert handlers == original_handlers


def test_duplicate_daemon_exits_successfully(monkeypatch, service_paths):
    lock_class = Mock()
    lock_class.return_value.acquire.return_value = (False, 321)
    server = Mock()
    monkeypatch.setattr(desktop, "SingleInstanceLock", lock_class)
    monkeypatch.setattr(desktop, "_hide_macos_dock_icon", Mock())
    monkeypatch.setattr(desktop, "_InProcessServer", server)

    assert desktop.main_background_service() == 0
    server.assert_not_called()


def test_readiness_wait_stops_on_shutdown(monkeypatch):
    stop_event = threading.Event()

    def connection(*args, **kwargs):
        stop_event.set()
        raise ConnectionRefusedError

    connect = Mock(side_effect=connection)
    monkeypatch.setattr(desktop.socket, "create_connection", connect)
    assert not desktop._wait_for_port("127.0.0.1", 8790, stop_event=stop_event)
    connect.assert_called_once()


@pytest.mark.parametrize(("live", "override", "expected_port"), [
    (None, None, None),
    ({"mode": "background", "port": 8790}, None, "8790"),
    ({"mode": "gui", "port": 8790}, None, None),
    ({"mode": "background", "port": 8790}, "7979", "7979"),
])
def test_source_entry_delegates_backend_to_workbench(monkeypatch, tmp_path, live, override, expected_port):
    monkeypatch.setattr(desktop, "is_frozen", lambda: False)
    monkeypatch.setattr(desktop, "data_root", lambda: tmp_path)
    monkeypatch.setattr(desktop.sys, "platform", "darwin")
    monkeypatch.delenv("NEXUS_PYTHON_BIN", raising=False)
    monkeypatch.delenv("NEXUS_BACKEND_URL", raising=False)
    monkeypatch.delenv("APP_PORT", raising=False)
    if override:
        monkeypatch.setenv("APP_PORT", override)
    find_backend = Mock(return_value=live)
    monkeypatch.setattr(desktop, "read_live_runtime_service", find_backend)
    run = Mock(return_value=subprocess.CompletedProcess([], 7))
    monkeypatch.setattr(desktop.subprocess, "run", run)
    start_backend = Mock()
    monkeypatch.setattr(desktop, "_start_backend", start_backend)

    assert desktop.main(["--no-open", "--port", "4321"]) == 7
    expected_script = desktop.APP_ROOT / "scripts" / "dev" / "start_nexus.sh"
    assert run.call_args.args == (["bash", str(expected_script), "--no-open", "--port", "4321"],)
    kwargs = run.call_args.kwargs
    assert kwargs["cwd"] == desktop.APP_ROOT
    assert kwargs["env"]["NEXUS_PYTHON_BIN"] == sys.executable
    assert kwargs["env"]["ASSISTANT_DATA_DIR"] == str(tmp_path.resolve())
    assert kwargs["env"].get("APP_PORT") == expected_port
    if override:
        find_backend.assert_not_called()
    else:
        find_backend.assert_called_once_with(verify_http=True)
    start_backend.assert_not_called()


def test_windows_source_entry_uses_pnpm_without_bash(monkeypatch, tmp_path):
    monkeypatch.setattr(desktop, "is_frozen", lambda: False)
    monkeypatch.setattr(desktop, "data_root", lambda: tmp_path)
    monkeypatch.setattr(desktop.sys, "platform", "win32")
    monkeypatch.setattr(desktop, "read_live_runtime_service", lambda **kwargs: None)
    monkeypatch.setenv("NEXUS_PYTHON_BIN", "custom-python")
    package_manager = str(tmp_path / "pnpm.cmd")
    monkeypatch.setattr(desktop.shutil, "which", lambda name: package_manager if name == "pnpm" else None)
    run = Mock(return_value=subprocess.CompletedProcess([], 0))
    monkeypatch.setattr(desktop.subprocess, "run", run)

    assert desktop.main(["--no-open"]) == 0
    assert run.call_args.args == ([
        package_manager, "--dir", str(desktop.APP_ROOT / "harness"), "run", "start:web", "--no-open",
    ],)
    assert run.call_args.kwargs["env"]["NEXUS_PYTHON_BIN"] == "custom-python"


def test_frozen_backend_direct_launch_explains_application_entry(monkeypatch, capsys):
    monkeypatch.setattr(desktop, "is_frozen", lambda: True)
    run = Mock()
    monkeypatch.setattr(desktop.subprocess, "run", run)

    assert desktop.main([]) == 1
    assert "Nexus 桌面应用" in capsys.readouterr().err
    run.assert_not_called()


def test_background_handles_quit_without_exiting(monkeypatch):
    async def exercise():
        backend = ModuleType("app.backend.server")
        backend.app = Mock(side_effect=AssertionError("请求交给后端会退出后台进程"))
        monkeypatch.setitem(sys.modules, "app.backend.server", backend)
        messages = []

        async def send(message):
            messages.append(message)

        await desktop._background_backend(
            {"type": "http", "method": "POST", "path": "/app/quit"}, None, send,
        )
        assert messages[0]["status"] == 200
        assert json.loads(messages[1]["body"]) == {"ok": True}
        backend.app.assert_not_called()

    asyncio.run(exercise())
