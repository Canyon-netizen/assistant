#!/bin/bash
# ResearchAssistant macOS DMG Build Script
# Usage: ./dmg_build.sh [--skip-layout]

set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

# 应用名**只有一个来源**：Info.plist 的 CFBundleName。
#
# ⚠ 2026-10-01 修。原文这里硬编码 APP_NAME="Assistant"，而 build_app.sh 硬编码
# "ResearchAssistant"、Info.plist 的 CFBundleName 也是 "ResearchAssistant"。
# 结果：build_app.sh 产出 dist/ResearchAssistant.app，dmg_build.sh 却去找
# dist/Assistant.app —— **DMG 这一步从来没成功跑过**，
# 也就是说 macOS 安装包一直没被真正构建出来，只有裸 .app。
#
# 三个地方各写一份字面量 = 迟早漂移。现在统一从 Info.plist 读，
# 顺带保证「用户在 Finder 里看到的名字」与「产物文件名」永远一致。
APP_NAME="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleName' \
    "${PROJECT_ROOT}/packaging/macos/Info.plist" 2>/dev/null || true)"
if [ -z "${APP_NAME}" ]; then
    APP_NAME="ResearchAssistant"   # PlistBuddy 不可用时的兜底
fi

PLIST_VERSION="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' \
    "${PROJECT_ROOT}/packaging/macos/Info.plist" 2>/dev/null || true)"
VERSION="${VERSION:-${PLIST_VERSION:-1.0.0}}"
APP_PATH="${PROJECT_ROOT}/dist/${APP_NAME}.app"
DMG_PATH="${PROJECT_ROOT}/dist/${APP_NAME}-${VERSION}.dmg"
VOL_NAME="${APP_NAME} ${VERSION}"
STAGE_DIR="${PROJECT_ROOT}/build/dmg-stage"
SKIP_LAYOUT="${1:-}"

# 检查 app 是否存在
if [ ! -d "${APP_PATH}" ]; then
    echo "Error: ${APP_PATH} not found. Run build_app.sh first." >&2
    echo "（build_app.sh 用的 APP_NAME 与本脚本是否一致？两者现在都读 Info.plist）" >&2
    exit 1
fi

# 解析参数
if [ "${1:-}" = "--skip-layout" ]; then
    SKIP_LAYOUT=true
fi

echo "==> Building DMG for ${APP_NAME} v${VERSION}"
echo "    App: ${APP_PATH}"
echo "    Output: ${DMG_PATH}"

# 清理旧文件
rm -rf "${STAGE_DIR}" "${DMG_PATH}"
mkdir -p "${STAGE_DIR}"

# 1. 拷贝应用 + 建立 Applications 拖拽目标
echo "==> Copying application..."
cp -R "${APP_PATH}" "${STAGE_DIR}/"
ln -s /Applications "${STAGE_DIR}/Applications"

# 2. 生成可读写 DMG（按实际体积动态留出 80MB 余量，最低 200MB）
STAGE_MB="$(du -sm "${STAGE_DIR}" | awk '{print $1}')"
DMG_SIZE_MB=$((STAGE_MB + 80))
if [ "${DMG_SIZE_MB}" -lt 200 ]; then
    DMG_SIZE_MB=200
fi
RW_DMG="${PROJECT_ROOT}/build/${APP_NAME}-rw.dmg"
rm -f "${RW_DMG}"
echo "==> Creating DMG (${DMG_SIZE_MB}m for ${STAGE_MB}MB app)..."
hdiutil create -srcfolder "${STAGE_DIR}" \
  -volname "${VOL_NAME}" \
  -fs HFS+ \
  -format UDRW \
  -size "${DMG_SIZE_MB}m" \
  "${RW_DMG}"

# 3. 挂载并设置窗口布局
MOUNT_DIR="/Volumes/${VOL_NAME}"
if [ -d "${MOUNT_DIR}" ]; then
    hdiutil detach "${MOUNT_DIR}" 2>/dev/null || true
fi
echo "==> Mounting and setting layout..."
hdiutil attach "${RW_DMG}" -mountpoint "${MOUNT_DIR}" -nobrowse

# 设置背景图（如果存在）
if [ -f "${PROJECT_ROOT}/packaging/macos/dmg_background.png" ]; then
    cp "${PROJECT_ROOT}/packaging/macos/dmg_background.png" "${MOUNT_DIR}/.background.png"
fi

# 使用 AppleScript 设置窗口布局（可选）
if [ "${SKIP_LAYOUT:-false}" != "true" ]; then
    if command -v osascript &> /dev/null; then
        echo "==> Applying window layout..."
        osascript -e "
        tell application \"Finder\"
            tell disk \"${VOL_NAME}\"
                open
                set current view of container window to icon view
                set toolbar visible of container window to false
                set statusbar visible of container window to false
                set bounds of container window to {200, 120, 860, 540}
                set theViewOptions to icon view options of container window
                set arrangement of theViewOptions to not arranged
                set icon size of theViewOptions to 100
                try
                    set background picture of theViewOptions to file \".background.png\"
                end try
                set position of item \"${APP_NAME}.app\" of container window to {160, 210}
                set position of item \"Applications\" of container window to {500, 210}
                close
                open
            end tell
        end tell
        " 2>/dev/null || true
        sync
        sleep 2
    fi
fi

# 4. 卸载后压缩为只读压缩镜像
echo "==> Compressing DMG..."
hdiutil detach "${MOUNT_DIR}"
hdiutil convert "${PROJECT_ROOT}/build/${APP_NAME}-rw.dmg" \
  -format UDZO \
  -imagekey zlib-level=9 \
  -o "${DMG_PATH}"
rm -f "${PROJECT_ROOT}/build/${APP_NAME}-rw.dmg"

# 5. 对 DMG 本身签名（无开发者证书时用 ad-hoc 签名）
echo "==> Signing DMG..."
codesign --force --sign "-" "${DMG_PATH}" 2>/dev/null || true

# 验证
echo "==> Verifying DMG..."
if hdiutil verify "${DMG_PATH}"; then
    echo "    Verification: OK"
fi

# 输出结果
echo ""
echo "==> DMG created: ${DMG_PATH}"
echo "    Size: $(du -h "${DMG_PATH}" | cut -f1)"
echo ""

# 验证签名
echo "==> Signature info:"
codesign -dv --verbose=2 "${DMG_PATH}" 2>&1 | grep -E "Authority|TeamIdentifier|flags" || echo "    (ad-hoc signature)"

echo ""
echo "==> DMG build complete!"
