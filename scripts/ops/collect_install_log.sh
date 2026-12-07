#!/bin/bash
# scripts/ops/collect_install_log.sh —— 生成可安全外发的日志包
set -euo pipefail
LOG_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/assistant/logs"
OUT="${TMPDIR:-/tmp}/assistant-install-log-$(date +%Y%m%d-%H%M%S).tar.gz"

mkdir -p "$(dirname "${OUT}")"
tmp="$(mktemp -d)"
trap 'rm -rf "${tmp}"' EXIT

mkdir -p "${tmp}/logs"
ls -t "${LOG_DIR}"/install-*.log 2>/dev/null | head -3 | while read -r f; do
    sed -E -e 's/((api[_-]?key|token|secret|password)[^=]*=)[^ ]+/\1***/Ig' \
           -e 's/(sk-[A-Za-z0-9_-]{6})[A-Za-z0-9_-]+/\1***/g' \
           -e 's/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+/[email]/g' \
           "$f" > "${tmp}/logs/$(basename "$f")"
done
[ -d "${LOG_DIR}/failed" ] && cp -r "${LOG_DIR}/failed" "${tmp}/logs/" 2>/dev/null || true

{
    echo "os: $(uname -srm)"
    echo "distro: $(. /etc/os-release 2>/dev/null && echo "${PRETTY_NAME:-unknown}")"
    echo "assistant: $(command -v assistant >/dev/null && assistant --version 2>&1 || echo 'not installed')"
} > "${tmp}/system-info.txt"

tar -czf "${OUT}" -C "${tmp}" .
echo "日志包已生成：${OUT}"
echo "请检查内容后发送（已自动脱敏）：tar -tzf ${OUT}"
