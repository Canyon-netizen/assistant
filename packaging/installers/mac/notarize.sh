#!/usr/bin/env bash
# installer/packaging/mac/notarize.sh — Apple 公证（E-008）
set -euo pipefail

DMG_PATH="${1:?usage: notarize.sh <dmg_path>}"
BUNDLE_ID="${BUNDLE_ID:-app.research-assistant.mac}"
APPLE_ID="${APPLE_ID:?set APPLE_ID env}"
APP_PASSWORD="${APP_PASSWORD:?set APP_PASSWORD env (app-specific)}"

echo "Notarizing: $DMG_PATH"

# 提交公证
xcrun notarytool submit "$DMG_PATH" \
    --apple-id "$APPLE_ID" \
    --password "$APP_PASSWORD" \
    --team-id "${TEAM_ID:-TEAMID}" \
    --bundle-id "$BUNDLE_ID" \
    --wait

# 装订票据
xcrun stapler staple "$DMG_PATH"

echo "Notarized + stapled: $DMG_PATH"