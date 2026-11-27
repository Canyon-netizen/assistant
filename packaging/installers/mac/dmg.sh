#!/usr/bin/env bash
# installer/packaging/mac/dmg.sh — 创建 macOS DMG（E-006）
set -euo pipefail

APP_NAME="Research Assistant"
APP_VERSION="${APP_VERSION:-1.0.0}"
DMG_NAME="${APP_NAME}-${APP_VERSION}.dmg"
STAGING_DIR="build/dmg-staging"

log() { echo "[$(date '+%H:%M:%S')] $*"; }

log "Staging files into $STAGING_DIR..."
mkdir -p "$STAGING_DIR"
cp -R "dist/${APP_NAME}.app" "$STAGING_DIR/"

# 创建 Applications 符号链接（用户可拖到 Applications）
ln -sf /Applications "$STAGING_DIR/Applications"

log "Creating DMG: $DMG_NAME"
hdiutil create -volname "$APP_NAME" \
    -srcfolder "$STAGING_DIR" \
    -ov -format UDZO \
    "$DMG_NAME"

log "DMG created: $DMG_NAME"
log "Size: $(du -h "$DMG_NAME" | cut -f1)"