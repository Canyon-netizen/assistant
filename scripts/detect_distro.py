#!/usr/bin/env python3
"""Linux 发行版检测脚本。"""
import os
import sys
from pathlib import Path
import logging
logger = logging.getLogger(__name__)


def detect_distro() -> dict:
    """检测 Linux 发行版信息。"""
    result = {
        "id": "unknown",
        "id_like": "",
        "version": "",
        "pkg_family": "unknown",
        "name": "",
    }

    # 读取 /etc/os-release
    os_release = Path("/etc/os-release")
    if os_release.exists():
        for line in os_release.read_text().splitlines():
            if line.startswith("ID="):
                result["id"] = line.split("=", 1)[1].strip().strip('"')
            elif line.startswith("ID_LIKE="):
                result["id_like"] = line.split("=", 1)[1].strip().strip('"')
            elif line.startswith("VERSION_ID="):
                result["version"] = line.split("=", 1)[1].strip().strip('"')
            elif line.startswith("NAME="):
                result["name"] = line.split("=", 1)[1].strip().strip('"')

    # 归类到包管理器家族
    distro_id = result["id"]
    distro_like = result["id_like"]

    if distro_id in ("debian", "ubuntu", "linuxmint", "pop", "raspbian"):
        result["pkg_family"] = "debian"
    elif distro_id in ("fedora", "rhel", "centos", "rocky", "almalinux"):
        result["pkg_family"] = "rhel"
    elif distro_id.startswith("opensuse") or distro_id == "sles":
        result["pkg_family"] = "suse"
    elif distro_id in ("arch", "manjaro", "endeavouros"):
        result["pkg_family"] = "arch"
    elif distro_id == "alpine":
        result["pkg_family"] = "alpine"
    else:
        # 尝试从 ID_LIKE 判断
        if "debian" in distro_like:
            result["pkg_family"] = "debian"
        elif "rhel" in distro_like or "fedora" in distro_like:
            result["pkg_family"] = "rhel"
        elif "suse" in distro_like:
            result["pkg_family"] = "suse"
        elif "arch" in distro_like:
            result["pkg_family"] = "arch"
        else:
            result["pkg_family"] = "unsupported"

    return result


def get_glibc_version() -> str:
    """获取 glibc 版本。"""
    try:
        import subprocess
        result = subprocess.run(["ldd", "--version"], capture_output=True, text=True)
        first_line = result.stdout.splitlines()[0]
        # 提取版本号，如 "2.31" from "ldd (GNU libc) 2.31"
        import re
        match = re.search(r"(\d+\.\d+)", first_line)
        if match:
            return match.group(1)
    except Exception as _exc:
        logger.debug("Ignored error in scripts/detect_distro.py:72: %s", _exc)
    return "0.0"


def version_ge(v1: str, v2: str) -> bool:
    """比较版本：v1 >= v2 返回 True。"""
    import re
    def parse(v: str) -> tuple:
        nums = re.findall(r"\d+", v)
        return tuple(int(n) for n in nums[:3]) if nums else (0, 0, 0)
    return parse(v1) >= parse(v2)


def recommend_format() -> str:
    """推荐安装格式。"""
    distro = detect_distro()
    pkg_family = distro["pkg_family"]
    glibc = get_glibc_version()

    if pkg_family == "debian":
        fmt = "deb"
    elif pkg_family == "rhel":
        fmt = "rpm"
    elif pkg_family == "suse":
        fmt = "rpm"
    elif pkg_family == "arch":
        fmt = "aur"
    elif pkg_family == "alpine":
        fmt = "appimage"
    else:
        fmt = "appimage"

    # glibc 太老时退回 AppImage
    if not version_ge(glibc, "2.28"):
        fmt = "appimage"

    return fmt


def suggest_install(packages: list[str]) -> str:
    """按包管理器给出安装命令。"""
    distro = detect_distro()
    pkg_family = distro["pkg_family"]
    pkg_str = " ".join(packages)

    if pkg_family == "debian":
        return f"sudo apt-get update && sudo apt-get install -y {pkg_str}"
    elif pkg_family == "rhel":
        return f"sudo dnf install -y {pkg_str}"
    elif pkg_family == "suse":
        return f"sudo zypper install -y {pkg_str}"
    elif pkg_family == "arch":
        return f"sudo pacman -S --needed {pkg_str}"
    elif pkg_family == "alpine":
        return f"sudo apk add {pkg_str}"
    else:
        return f"请按你的发行版文档安装: {pkg_str}"


def main():
    import json

    if len(sys.argv) > 1 and sys.argv[1] == "--json":
        result = detect_distro()
        result["glibc"] = get_glibc_version()
        result["recommended_format"] = recommend_format()
        print(json.dumps(result, indent=2))
    else:
        distro = detect_distro()
        print(f"发行版: {distro['name']} {distro['version']}")
        print(f"ID: {distro['id']} (家族: {distro['pkg_family']})")
        print(f"glibc: {get_glibc_version()}")
        print(f"推荐格式: {recommend_format()}")


if __name__ == "__main__":
    main()
