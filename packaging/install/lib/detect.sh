#!/bin/bash
# install/lib/detect.sh —— 被 install.sh source 使用

# shellcheck disable=SC2034
detect_distro() {
    DISTRO_ID="unknown"; DISTRO_LIKE=""; DISTRO_VERSION=""
    if [ -r /etc/os-release ]; then
        # shellcheck disable=SC1091
        . /etc/os-release
        DISTRO_ID="${ID:-unknown}"
        DISTRO_LIKE="${ID_LIKE:-}"
        DISTRO_VERSION="${VERSION_ID:-}"
    elif [ -r /etc/lsb-release ]; then
        . /etc/lsb-release
        DISTRO_ID="${DISTRIB_ID:-unknown}"
    fi

    # 归类到包管理器家族
    case "${DISTRO_ID}" in
        debian|ubuntu|linuxmint|pop|raspbian) PKG_FAMILY="debian" ;;
        fedora|rhel|centos|rocky|almalinux)   PKG_FAMILY="rhel" ;;
        opensuse*|sles)                       PKG_FAMILY="suse" ;;
        arch|manjaro|endeavouros)             PKG_FAMILY="arch" ;;
        alpine)                               PKG_FAMILY="alpine" ;;
        *)
            case " ${DISTRO_LIKE} " in
                *" debian "*) PKG_FAMILY="debian" ;;
                *" rhel "*|*" fedora "*) PKG_FAMILY="rhel" ;;
                *" suse "*)   PKG_FAMILY="suse" ;;
                *" arch "*)   PKG_FAMILY="arch" ;;
                *)            PKG_FAMILY="unsupported" ;;
            esac
            ;;
    esac
}

glibc_version() {
    if command -v ldd >/dev/null 2>&1; then
        ldd --version 2>/dev/null | head -1 | sed -n 's/.* \([0-9]\+\.[0-9]\+\)$/\1/p'
    else
        echo "0.0"
    fi
}

version_ge() {  # version_ge 2.31 2.17 => true
    [ "$(printf '%s\n%s\n' "$2" "$1" | sort -V | head -1)" = "$2" ]
}

# 依赖可执行文件是否存在
require_cmd() {
    local binary="$1" pkg="$2"
    command -v "${binary}" >/dev/null 2>&1 && return 0
    echo "[!] 缺少 ${binary}（${pkg}）"
    return 1
}

# Tk 运行库检查：PyInstaller 产物仍依赖系统 libtk
check_tk() {
    local missing=0
    for lib in libtk8.6.so libtcl8.6.so libX11.so.6; do
        ldconfig -p 2>/dev/null | grep -q "${lib}" || { echo "[!] 缺少 ${lib}"; missing=1; }
    done
    return ${missing}
}

# 按家族给出安装命令
suggest_install() {
    local packages="$*"
    case "${PKG_FAMILY}" in
        debian) echo "sudo apt-get update && sudo apt-get install -y ${packages}" ;;
        rhel)   echo "sudo dnf install -y ${packages}" ;;
        suse)   echo "sudo zypper install -y ${packages}" ;;
        arch)   echo "sudo pacman -S --needed ${packages}" ;;
        alpine) echo "sudo apk add ${packages}" ;;
        *)      echo "请按你的发行版文档安装: ${packages}" ;;
    esac
}

# 推荐安装格式
recommend_format() {
    local glibc; glibc="$(glibc_version)"
    case "${PKG_FAMILY}" in
        debian) echo "deb" ;;
        rhel)   echo "rpm" ;;
        suse)   echo "rpm" ;;
        arch)   echo "aur" ;;
        alpine) echo "appimage" ;;   # musl 环境，优先免依赖的 AppImage
        *)      echo "appimage" ;;
    esac
    # glibc 太老时一律退回 AppImage（构建机上已固定较老 glibc）
    if ! version_ge "${glibc}" "2.28"; then
        echo "appimage"
    fi
}
