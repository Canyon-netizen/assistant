"""Registry-based autostart for Windows.

Manages the Windows Run key (HKCU) to enable/disable auto-start
of the Research Assistant application on login.

Usage:
    python registry_autostart.py enable
    python registry_autostart.py disable
    python registry_autostart.py status
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

# ─── Frozen-mode detection ────────────────────────────────────────────────────
def _get_exe_path() -> str:
    """Return the path to the current executable (frozen or dev)."""
    if getattr(sys, "frozen", False):
        # PyInstaller onedir: sys.executable points to Assistant.exe
        return sys.executable
    # Development mode: pythonw -m app.app
    return ""

# ─── Registry helpers ─────────────────────────────────────────────────────────
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
APP_NAME = "Assistant"


def _open_run_key(write: bool = False) -> object | None:
    """Open the HKCU Run key for reading or writing.

    Returns the registry key handle or None on non-Windows / error.
    """
    try:
        import winreg
    except ImportError:
        return None

    hkcu = winreg.HKEY_CURRENT_USER
    access = winreg.KEY_READ
    if write:
        access |= winreg.KEY_WRITE

    try:
        key = winreg.OpenKey(hkcu, RUN_KEY, 0, access)
        return key
    except OSError:
        return None


def _close_key(key: object | None) -> None:
    """Safely close a registry key handle."""
    if key is None:
        return
    try:
        import winreg
        winreg.CloseKey(key)
    except OSError:
        pass


# ─── Public API ───────────────────────────────────────────────────────────────

def is_enabled() -> bool:
    """Return True if the Assistant autostart entry exists in the registry."""
    if sys.platform != "win32":
        return False

    key = _open_run_key(write=False)
    if key is None:
        return False
    try:
        import winreg
        value, _ = winreg.QueryValueEx(key, APP_NAME)
        return bool(value)
    except OSError:
        # Key does not exist
        return False
    finally:
        _close_key(key)


def enable() -> bool:
    """Write the Run key to enable autostart.

    In frozen mode (exe), uses sys.executable.
    In dev mode, uses ``pythonw -m app.app`` from the project root.

    Returns True on success, False on non-Windows or error.
    """
    if sys.platform != "win32":
        return False

    exe_path = _get_exe_path()

    if exe_path:
        # Frozen — executable is already the app
        command = exe_path
    else:
        # Development mode — find the project root
        # registry_autostart.py lives in packaging/windows/
        project_root = Path(__file__).resolve().parent.parent.parent
        pythonw = sys.executable
        command = f'"{pythonw}" -m app.app'

    key = _open_run_key(write=True)
    if key is None:
        return False
    try:
        import winreg
        winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, command)
        return True
    except OSError as e:
        print(f"[registry_autostart] Failed to enable autostart: {e}", file=sys.stderr)
        return False
    finally:
        _close_key(key)


def disable() -> bool:
    """Remove the Run key entry to disable autostart.

    Returns True on success (or already absent), False on non-Windows or error.
    """
    if sys.platform != "win32":
        return False

    key = _open_run_key(write=True)
    if key is None:
        return False
    try:
        import winreg
        winreg.DeleteValue(key, APP_NAME)
        return True
    except OSError:
        # Value did not exist — treat as success
        return True
    finally:
        _close_key(key)


def set_enabled(enabled: bool) -> bool:
    """Enable or disable autostart based on the boolean argument."""
    if enabled:
        return enable()
    return disable()


# ─── CLI ─────────────────────────────────────────────────────────────────────

def main() -> int:
    """Simple CLI for manual testing / scripting."""
    if len(sys.argv) < 2:
        print(f"Usage: python {sys.argv[0]} enable|disable|status")
        return 1

    action = sys.argv[1].lower()

    if action == "status":
        if sys.platform != "win32":
            print("Not on Windows — autostart not supported")
            return 0
        enabled = is_enabled()
        print(f"Autostart: {'ENABLED' if enabled else 'DISABLED'}")
        return 0

    if action == "enable":
        if sys.platform != "win32":
            print("Not on Windows — autostart not supported")
            return 1
        if enable():
            print("Autostart ENABLED")
            return 0
        print("Failed to enable autostart", file=sys.stderr)
        return 1

    if action == "disable":
        if sys.platform != "win32":
            print("Not on Windows — autostart not supported")
            return 0
        if disable():
            print("Autostart DISABLED")
            return 0
        print("Failed to disable autostart", file=sys.stderr)
        return 1

    print(f"Unknown action: {action}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
