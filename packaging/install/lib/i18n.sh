#!/bin/bash
# install/lib/i18n.sh
# 语言探测优先级：--lang 参数 > ASSISTANT_LANG > LC_ALL > LC_MESSAGES > LANG > en
# 消息表用关联数组，键缺失时回退英文并在 debug 模式下告警。

declare -A MSG_EN MSG_ZH MSG_JA
LANG_CODE=""

detect_lang() {
    local requested="${1:-}"
    local raw="${requested:-${ASSISTANT_LANG:-${LC_ALL:-${LC_MESSAGES:-${LANG:-en}}}}}"
    raw="${raw%%.*}"          # zh_CN.UTF-8 -> zh_CN
    raw="${raw%%@*}"          # sr_RS@latin -> sr_RS

    case "${raw}" in
        zh*|*_CN|*_Hans) LANG_CODE="zh_CN" ;;
        ja*)             LANG_CODE="ja" ;;
        *)               LANG_CODE="en" ;;
    esac
}

t() {  # t KEY [ARGS...]
    local key="$1"; shift || true
    local fmt
    case "${LANG_CODE}" in
        zh_CN) fmt="${MSG_ZH[$key]:-${MSG_EN[$key]:-$key}}" ;;
        ja)    fmt="${MSG_JA[$key]:-${MSG_EN[$key]:-$key}}" ;;
        *)     fmt="${MSG_EN[$key]:-$key}" ;;
    esac
    # shellcheck disable=SC2059
    printf -- "${fmt}" "$@"
}

load_messages() {
    local dir; dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/locale"
    for f in en zh_CN ja; do
        [ -r "${dir}/${f}.sh" ] && . "${dir}/${f}.sh"
    done
}

# 键完整性检查：CI 里用来防止新增文案漏翻译
check_message_keys() {
    local missing=0
    for key in "${!MSG_EN[@]}"; do
        [ -n "${MSG_ZH[$key]:-}" ] || { echo "zh_CN missing: ${key}"; missing=1; }
        [ -n "${MSG_JA[$key]:-}" ] || { echo "ja missing: ${key}"; missing=1; }
    done
    return "${missing}"
}
