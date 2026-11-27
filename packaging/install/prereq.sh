#!/bin/bash
# install/prereq.sh —— 结果为 JSON，便于日志与 CI 解析
set -uo pipefail
cd "$(dirname "$0")"
. ./lib/detect.sh 2>/dev/null || true
. ./lib/logging.sh 2>/dev/null || { log_info() { echo "==> $*"; }; log_warn() { echo "[!] $*" >&2; }; }

JSON_MODE=0
[ "${1:-}" = "--json" ] && JSON_MODE=1

FAILURES=()
WARNINGS=()
RESULTS=()

record() {  # record STATUS NAME DETAIL
    RESULTS+=("{\"name\":\"$2\",\"status\":\"$1\",\"detail\":\"$3\"}")
    case "$1" in
        fail) FAILURES+=("$2|$3") ;;
        warn) WARNINGS+=("$2|$3") ;;
    esac
}

check_os() {
    if type detect_distro >/dev/null 2>&1; then
        detect_distro
        if [ "${PKG_FAMILY:-unsupported}" = "unsupported" ]; then
            record warn os "${DISTRO_ID:-unknown} 未经测试，建议使用 AppImage"
        else
            record pass os "${DISTRO_ID:-unknown} ${DISTRO_VERSION:-} (${PKG_FAMILY:-})"
        fi
    else
        record pass os "$(uname -s) $(uname -m)"
    fi
}

check_python() {
    if ! command -v python3 >/dev/null 2>&1; then
        record warn python3 "未安装（仅自定义 Skill 需要）"
        return
    fi
    local ver; ver="$(python3 -c 'import sys;print("%d.%d"%sys.version_info[:2])' 2>/dev/null || echo "unknown")"
    if [ "$ver" != "unknown" ] && [ "$(printf '%s\n%s\n' "$ver" "3.10" | sort -V | head -1)" = "3.10" ]; then
        record pass python3 "${ver}"
    else
        record fail python3 "${ver} < 3.10，升级: python3 --version"
    fi
}

check_glibc() {
    local ver; ver=$(ldd --version 2>/dev/null | head -1 | sed -n 's/.* \([0-9]\+\.[0-9]\+\)$/\1/p' || echo "0.0")
    if [ "$(printf '%s\n%s\n' "$ver" "2.28" | sort -V | head -1)" = "2.28" ]; then
        record pass glibc "${ver}"
    else
        record warn glibc "${ver} 过旧，需使用 AppImage 或升级系统"
    fi
}

check_disk() {
    local need_mb=1500
    local avail_mb
    avail_mb=$(df -Pk "${HOME}" 2>/dev/null | awk 'NR==2 {print $4}' | tr -d '[:space:]')
    if [ -z "$avail_mb" ]; then
        avail_mb=0
    fi
    avail_mb=$((avail_mb / 1024))
    if [ "${avail_mb}" -ge "${need_mb}" ]; then
        record pass disk "${avail_mb}MB 可用"
    else
        record fail disk "仅 ${avail_mb}MB 可用，需要 ${need_mb}MB"
    fi
}

check_network() {
    local host="${ASSISTANT_CDN:-get.assistant.dev}"
    if curl -fsS --max-time 8 -o /dev/null "https://${host}/latest.txt" 2>/dev/null; then
        record pass network "${host} 可达"
    else
        record fail network "无法访问 ${host}；如在内网请设置 HTTPS_PROXY"
    fi
}

check_write_perm() {
    local dir="${ASSISTANT_INSTALL_DIR:-$HOME/.local/share/assistant}"
    if mkdir -p "${dir}" 2>/dev/null && touch "${dir}/.write-test" 2>/dev/null; then
        rm -f "${dir}/.write-test"
        record pass writable "${dir}"
    else
        record fail writable "无法写入 ${dir}（检查权限或设置 ASSISTANT_INSTALL_DIR）"
    fi
}

check_install() {
    local bin="${ASSISTANT_BIN_DIR:-$HOME/.local/bin}/assistant"
    if [ -x "${bin}" ]; then
        local ver; ver=$("${bin}" --version 2>/dev/null || echo 'unknown')
        record pass installed "${ver} 已安装（将升级）"
    else
        record pass installed "全新安装"
    fi
}

main() {
    check_os; check_python; check_glibc; check_disk
    check_network; check_write_perm; check_install

    if [ "${JSON_MODE}" -eq 1 ]; then
        printf '{"results":[%s],"failures":%d,"warnings":%d}\n' \
          "$(IFS=,; echo "${RESULTS[*]}")" "${#FAILURES[@]}" "${#WARNINGS[@]}"
    else
        for r in "${RESULTS[@]}"; do
            echo "$r" | sed -E 's/.*"status":"([a-z]+)","name":"([a-z_]+)","detail":"(.*)"/[\1] \2: \3/'
        done
    fi

    if [ "${#FAILURES[@]}" -gt 0 ]; then
        echo
        echo "请先修复以下问题再安装："
        for f in "${FAILURES[@]}"; do echo "  - ${f#*|}"; done
        exit 1
    fi
    echo "所有检查通过"
}

main
