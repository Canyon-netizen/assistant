#!/usr/bin/env bash
# installer/packaging/mac/codesign.sh — Apple 代码签名（E-007）
set -euo pipefail

DEVELOPER_ID="${DEVELOPER_ID:-Developer ID Application: Your Name (TEAMID)}"
APP_PATH="${1:-dist/Research Assistant.app}"

if [ ! -d "$APP_PATH" ]; then
    echo "ERROR: app not found: $APP_PATH"
    exit 1
fi

echo "Signing: $APP_PATH with '$DEVELOPER_ID'"

# 深度签名（含所有 frameworks）
codesign --deep --force --options=runtime \
    --sign "$DEVELOPER_ID" \
    --timestamp \
    "$APP_PATH"

# 验证签名
codesign --verify --deep --strict --verbose=2 "$APP_PATH"

echo "Signed OK"