#!/bin/bash
# install/version.sh

# 版本比较：返回 0 表示 $1 >= $2
version_gte() {
    [ "$1" = "$2" ] && return 0
    local highest
    highest="$(printf '%s\n%s\n' "$1" "$2" | sort -V | tail -1)"
    [ "${highest}" = "$1" ]
}

# 去掉前缀 v，去掉 pre-release 后缀用于展示比较
normalize_version() {
    echo "${1#v}" | sed 's/[-+].*$//'
}

# 检查最新版本与升级提示
check_update() {
    local current="$1"
    local latest
    latest="$(curl -fsSL --max-time 5 https://get.assistant.dev/latest.txt 2>/dev/null | tr -d '[:space:]')"
    [ -n "${latest}" ] || { echo "无法检查更新（网络不可用）"; return 0; }

    if version_gte "${latest}" "${current}"; then
        if [ "$(normalize_version "${latest}")" = "$(normalize_version "${current}")" ]; then
            echo "已是最新版本 ${current}"
        else
            echo "有新版本可用：${current} -> ${latest}"
            echo "升级：curl -fsSL https://get.assistant.dev | bash"
        fi
    else
        echo "本地版本 ${current} 高于线上 ${latest}（开发版？）"
    fi
}

# 降级保护：不允许覆盖安装更低版本
assert_upgrade_or_equal() {
    local current="$1" target="$2"
    if version_gte "${target}" "${current}"; then
        return 0
    fi
    echo "[!] 目标版本 ${target} 低于已安装的 ${current}"
    echo "    如确需降级：ASSISTANT_ALLOW_DOWNGRADE=1 重试"
    [ "${ASSISTANT_ALLOW_DOWNGRADE:-0}" = "1" ]
}
