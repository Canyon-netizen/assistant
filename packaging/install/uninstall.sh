#!/bin/bash
# install/uninstall.sh
set -euo pipefail

DRY_RUN=0
PURGE=0
YES=0
for arg in "$@"; do
    case "$arg" in
        --dry-run) DRY_RUN=1 ;;
        --purge)   PURGE=1 ;;
        --yes|-y)  YES=1 ;;
        --help|-h)
            cat <<'EOF'
用法: uninstall.sh [--dry-run] [--purge] [--yes]
  --dry-run  只打印将要删除的内容，不执行
  --purge    同时删除用户数据（对话记录、配置、缓存）
  --yes      跳过确认
EOF
            exit 0 ;;
        *) echo "未知参数: $arg" >&2; exit 2 ;;
    esac
done

INSTALL_DIR="${ASSISTANT_INSTALL_DIR:-$HOME/.local/share/assistant}"
BIN_DIR="${ASSISTANT_BIN_DIR:-$HOME/.local/bin}"
CONFIG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/assistant"
DATA_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/assistant"
CACHE_DIR="${XDG_CACHE_HOME:-$HOME/.cache}/assistant"

TARGETS=(
    "${INSTALL_DIR}"
    "${BIN_DIR}/assistant"
    "$HOME/.local/share/applications/assistant.desktop"
    "$HOME/.local/share/applications/assistant-url-handler.desktop"
    "$HOME/.config/systemd/user/assistant.service"
)
[ "${PURGE}" -eq 1 ] && TARGETS+=("${CONFIG_DIR}" "${DATA_DIR}" "${CACHE_DIR}")

act() {
    if [ "${DRY_RUN}" -eq 1 ]; then
        echo "[dry-run] would remove: $*"
    else
        rm -rf -- "$@"
        echo "removed: $*"
    fi
}

# 1. 停止并注销用户服务
if command -v systemctl >/dev/null 2>&1; then
    if systemctl --user is-active assistant.service >/dev/null 2>&1; then
        [ "${DRY_RUN}" -eq 1 ] || systemctl --user stop assistant.service || true
        echo "stopped user service"
    fi
    [ "${DRY_RUN}" -eq 1 ] || systemctl --user disable assistant.service 2>/dev/null || true
fi

# 2. 停掉可能仍在运行的进程
if pgrep -f "${INSTALL_DIR}/bin" >/dev/null 2>&1; then
    [ "${DRY_RUN}" -eq 1 ] || pkill -f "${INSTALL_DIR}/bin" || true
    echo "terminated running processes"
fi

# 3. 确认
if [ "${DRY_RUN}" -eq 0 ] && [ "${YES}" -eq 0 ]; then
    printf '将删除以下内容：\n'
    printf '  %s\n' "${TARGETS[@]}"
    [ "${PURGE}" -eq 1 ] && printf '  (含用户数据！)\n'
    printf '确认卸载？[y/N] '
    read -r reply
    case "${reply}" in [yY]*) ;; *) echo "已取消"; exit 1 ;; esac
fi

# 4. 删除
for t in "${TARGETS[@]}"; do
    [ -e "$t" ] || [ -L "$t" ] || continue
    act "$t"
done

# 5. macOS 特有清理
if [ "$(uname -s)" = "Darwin" ]; then
    [ -d "/Applications/Assistant.app" ] && act "/Applications/Assistant.app"
    launchctl bootout "gui/$(id -u)/com.assistant.app" 2>/dev/null || true
fi

# 6. 刷新桌面缓存
[ "${DRY_RUN}" -eq 0 ] && {
    update-desktop-database "${HOME}/.local/share/applications" 2>/dev/null || true
    gtk-update-icon-cache -q -t -f "${HOME}/.local/share/icons/hicolor" 2>/dev/null || true
}

echo
if [ "${PURGE}" -eq 1 ]; then
    echo "已完全卸载（含用户数据）"
else
    echo "已卸载程序。用户数据保留在：${DATA_DIR}"
    echo "如需彻底清除：$0 --purge"
fi
