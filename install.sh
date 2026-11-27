#!/bin/bash
# install.sh —— 入口。建议用户这样用：
#   curl -fsSL https://get.assistant.dev | bash
# 或者先审计再执行：
#   curl -fsSL https://get.assistant.dev -o install.sh && less install.sh && bash install.sh
set -euo pipefail

REPO="assistant-labs/assistant"
INSTALL_DIR="${ASSISTANT_INSTALL_DIR:-$HOME/.local/share/assistant}"
BIN_DIR="${ASSISTANT_BIN_DIR:-$HOME/.local/bin}"

log()  { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[!]\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[1;31m[x]\033[0m %s\n' "$*" >&2; exit 1; }

detect_platform() {
    case "$(uname -s)" in
        Darwin) OS="macos" ;;
        Linux)  OS="linux" ;;
        *) die "unsupported OS: $(uname -s)，请到 https://assistant.dev/download 手动下载" ;;
    esac
    case "$(uname -m)" in
        x86_64|amd64) ARCH="x86_64" ;;
        arm64|aarch64) ARCH="aarch64" ;;
        *) die "unsupported arch: $(uname -m)" ;;
    esac
}

latest_version() {
    # 优先用 GitHub API，失败则回退到静态 latest.txt
    if command -v curl >/dev/null; then
        curl -fsSL "https://api.github.com/repos/${REPO}/releases/latest" 2>/dev/null |
            sed -n 's/.*"tag_name": *"v\?\([^"]*\)".*/\1/p' | head -1
    fi
    [ -n "${VERSION:-}" ] || curl -fsSL "https://get.assistant.dev/latest.txt" 2>/dev/null | tr -d '\n'
}

verify_checksum() {
    local file="$1" expected="$2" actual
    if command -v sha256sum >/dev/null; then
        actual=$(sha256sum "$file" | awk '{print $1}')
    else
        actual=$(shasum -a 256 "$file" | awk '{print $1}')
    fi
    [ "$actual" = "$expected" ] || die "checksum mismatch: expected ${expected}, got ${actual}"
    log "checksum OK"
}

install_linux() {
    local tmp; tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
    local url="https://github.com/${REPO}/releases/download/v${VERSION}/Assistant-${VERSION}-${ARCH}.AppImage"
    log "downloading ${url}"
    curl -fL --progress-bar -o "${tmp}/assistant.AppImage" "$url"
    verify_checksum "${tmp}/assistant.AppImage" \
      "$(curl -fsSL "${url}.sha256" | awk '{print $1}')"
    mkdir -p "${INSTALL_DIR}/bin" "${BIN_DIR}"
    install -m 0755 "${tmp}/assistant.AppImage" "${INSTALL_DIR}/bin/assistant.AppImage"
    ln -sf "${INSTALL_DIR}/bin/assistant.AppImage" "${BIN_DIR}/assistant"
}

install_macos() {
    local tmp; tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
    local url="https://github.com/${REPO}/releases/download/v${VERSION}/Assistant-${VERSION}.dmg"
    log "downloading ${url}"
    curl -fL --progress-bar -o "${tmp}/Assistant.dmg" "$url"
    verify_checksum "${tmp}/Assistant.dmg" \
      "$(curl -fsSL "${url}.sha256" | awk '{print $1}')"
    local mnt="${tmp}/mnt"; mkdir -p "$mnt"
    hdiutil attach "${tmp}/Assistant.dmg" -mountpoint "$mnt" -nobrowse -quiet
    rm -rf "/Applications/Assistant.app"
    cp -R "${mnt}/Assistant.app" /Applications/
    hdiutil detach "$mnt" -quiet
    ln -sf /Applications/Assistant.app/Contents/MacOS/Assistant "${BIN_DIR}/assistant"
}

main() {
    detect_platform
    VERSION="$(latest_version)"
    [ -n "${VERSION}" ] || die "无法获取最新版本号，请检查网络或手动下载"
    log "installing Assistant ${VERSION} (${OS}/${ARCH})"

    install_"${OS}"

    case ":${PATH}:" in
        *":${BIN_DIR}:"*) ;;
        *) warn "把 ${BIN_DIR} 加入 PATH：export PATH=\"${BIN_DIR}:\$PATH\"" ;;
    esac

    log "done. 运行 'assistant --version' 验证，'assistant' 启动应用"
    log "卸载：curl -fsSL https://get.assistant.dev/uninstall | bash"
}

main "$@"
