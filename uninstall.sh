#!/usr/bin/env bash
# uninstall.sh — 卸载脚本（E-034）
set -euo pipefail

APP_NAME="research-assistant"
INSTALL_DIR="${INSTALL_DIR:-$HOME/.local/share/$APP_NAME}"
BIN_DIR="${BIN_DIR:-$HOME/.local/bin}"
LOG_FILE="${LOG_FILE:-/tmp/$APP_NAME-uninstall.log}"

log() {
    local ts
    ts=$(date "+%Y-%m-%d %H:%M:%S")
    echo "[$ts] $*" | tee -a "$LOG_FILE"
}

log "Uninstalling $APP_NAME"

# 移除可执行 wrapper
if [ -f "$BIN_DIR/$APP_NAME" ]; then
    rm -f "$BIN_DIR/$APP_NAME"
    log "Removed wrapper: $BIN_DIR/$APP_NAME"
fi

# 询问是否删除数据目录
if [ -d "$INSTALL_DIR" ]; then
    read -p "Remove $INSTALL_DIR? [y/N] " -n 1 -r
    echo
    if [[ $REPLY =~ ^[Yy]$ ]]; then
        rm -rf "$INSTALL_DIR"
        log "Removed $INSTALL_DIR"
    else
        log "Preserved $INSTALL_DIR (data)"
    fi
fi

# pip uninstall
python3 -m pip uninstall -y "$APP_NAME" 2>/dev/null || true

log "Uninstall complete."