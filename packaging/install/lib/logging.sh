#!/bin/bash
# install/lib/logging.sh —— source 之后可用 log_info/log_warn/log_error

LOG_LEVEL="${LOG_LEVEL:-info}"     # debug|info|warn|error
LOG_QUIET="${LOG_QUIET:-0}"
LOG_FILE="${LOG_FILE:-}"

LOG_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/assistant/logs"
FAILED_LOG_DIR="${LOG_DIR}/failed"

_init_log() {
    mkdir -p "${LOG_DIR}" 2>/dev/null || true
    if [ -z "${LOG_FILE}" ]; then
        local stamp; stamp="$(date +%Y%m%d-%H%M%S)"
        LOG_FILE="${LOG_DIR}/install-${stamp}.log"
    fi
    {
        echo "==== assistant installer ===="
        echo "started:  $(date -Is)"
        echo "os:       $(uname -srm)"
        echo "shell:    ${BASH_VERSION:-unknown}"
        echo "user:     $(id -un) (uid=$(id -u))"
        echo "cwd:      $(pwd)"
        echo "pipe:     $([ -t 0 ] && echo tty || echo non-tty)"
        echo "term:     ${TERM:-unset}"
        echo "-----------------------------"
    } >>"${LOG_FILE}" 2>/dev/null

    trap '_on_exit $?' EXIT
}

_on_exit() {
    local rc="$1"
    {
        echo "-----------------------------"
        echo "finished: $(date -Is)"
        echo "exit:     ${rc}"
    } >>"${LOG_FILE}" 2>/dev/null

    if [ "${rc}" -ne 0 ]; then
        mkdir -p "${FAILED_LOG_DIR}" 2>/dev/null || true
        cp "${LOG_FILE}" "${FAILED_LOG_DIR}/" 2>/dev/null || true
        if [ "${LOG_QUIET}" -eq 0 ]; then
            printf '\n安装失败，日志：%s\n' "${LOG_FILE}" >&2
            printf '请执行以下命令把日志发给我们（自动脱敏）：\n' >&2
            printf '  curl -fsSL https://get.assistant.dev/collect-log | bash\n' >&2
        fi
    fi
    return "${rc}"
}

# 脱敏：key=value 形式的敏感值统一打码
_redact() {
    sed -E \
      -e 's/((api[_-]?key|token|secret|password|authorization)[^=]*=)[^ ]+/\1***REDACTED***/Ig' \
      -e 's/(sk-[A-Za-z0-9_-]{6})[A-Za-z0-9_-]+/\1***/g' \
      -e 's/([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+)/[email]/g'
}

# 命令包装：记录命令、耗时、退出码，失败时保留输出
run_logged() {
    local desc="$1"; shift
    local start rc
    start="$(date +%s)"
    printf '[%s] RUN  %s\n' "$(date +%H:%M:%S)" "${desc}" >>"${LOG_FILE}"
    printf '[%s] CMD  %s\n' "$(date +%H:%M:%S)" "$*" | _redact >>"${LOG_FILE}"

    set +e
    "$@" >>"${LOG_FILE}" 2>&1
    rc=$?
    set -e

    printf '[%s] DONE %s (rc=%d, %ds)\n' \
      "$(date +%H:%M:%S)" "${desc}" "${rc}" "$(( $(date +%s) - start ))" >>"${LOG_FILE}"
    return "${rc}"
}

_log() {  # _log LEVEL MESSAGE
    local level="$1"; shift
    local line; line="$(printf '[%s] %-5s %s' "$(date +%H:%M:%S)" "${level}" "$*")"
    printf '%s\n' "${line}" >>"${LOG_FILE}" 2>/dev/null
    [ "${LOG_QUIET}" -eq 1 ] && return 0
    case "${level}" in
        ERROR) printf '\033[1;31m[x]\033[0m %s\n' "$*" >&2 ;;
        WARN)  printf '\033[1;33m[!]\033[0m %s\n' "$*" ;;
        DEBUG) printf '\033[2m    %s\033[0m\n' "$*" ;;
        *)     printf '\033[1;34m==>\033[0m %s\n' "$*" ;;
    esac
}

log_debug() { [ "${LOG_LEVEL}" = "debug" ] && _log DEBUG "$@"; return 0; }
log_info()  { _log INFO  "$@"; }
log_warn()  { _log WARN  "$@"; }
log_error() { _log ERROR "$@"; }
