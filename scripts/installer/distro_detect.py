"""平台识别脚本（E-033）。"""
from __future__ import annotations

import platform
import sys
from pathlib import Path


def detect_distro() -> dict[str, str]:
    """返回 {os, distro, arch, package_manager}。"""
    info = {"os": platform.system().lower(), "arch": platform.machine().lower()}
    info["distro"] = _read_distro()
    info["package_manager"] = _detect_package_manager(info["os"], info["distro"])
    return info


def _read_distro() -> str:
    os_release = Path("/etc/os-release")
    if os_release.exists():
        for line in os_release.read_text().splitlines():
            if line.startswith("ID="):
                return line.split("=", 1)[1].strip().strip('"').lower()
    if platform.system().lower() == "darwin":
        return "macos"
    if platform.system().lower() == "windows":
        return "windows"
    return "unknown"


def _detect_package_manager(os_name: str, distro: str) -> str:
    candidates: list[Path] = []
    if os_name == "darwin":
        candidates = [Path("/opt/homebrew/bin/brew"), Path("/usr/local/bin/brew")]
    elif os_name == "linux":
        candidates = [
            Path("/usr/bin/apt"),       # debian/ubuntu
            Path("/usr/bin/dnf"),       # fedora/rhel
            Path("/usr/bin/yum"),       # rhel legacy
            Path("/usr/bin/pacman"),    # arch
            Path("/usr/bin/zypper"),    # suse
        ]
    elif os_name == "windows":
        candidates = [
            Path("C:/ProgramData/chocolatey/bin/choco.exe"),
            Path("C:/Program Files/scoop/shims/scoop.ps1"),
        ]
    for c in candidates:
        if c.exists():
            return c.stem
    return "unknown"


def main() -> int:
    info = detect_distro()
    for k, v in info.items():
        print(f"{k}={v}")
    return 0


if __name__ == "__main__":
    sys.exit(main())