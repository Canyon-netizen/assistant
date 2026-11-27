#!/usr/bin/env bash
# installer/packaging/linux/appimage.sh — AppImage 打包（E-021）
set -euo pipefail

APP_NAME="ResearchAssistant"
APP_VERSION="${APP_VERSION:-1.0.0}"
BUILD_DIR="build/appimage"

log() { echo "[$(date '+%H:%M:%S')] $*"; }

log "Building AppImage structure..."
mkdir -p "$BUILD_DIR/usr/bin"
mkdir -p "$BUILD_DIR/usr/lib/research-assistant"
mkdir -p "$BUILD_DIR/usr/share/applications"
mkdir -p "$BUILD_DIR/usr/share/icons/hicolor/256x256/apps"

cp -R dist/* "$BUILD_DIR/usr/lib/research-assistant/"

cat > "$BUILD_DIR/usr/bin/$APP_NAME" <<EOF
#!/usr/bin/env bash
exec "\$(dirname "\$0")/../lib/research-assistant/research-assistant" "\$@"
EOF
chmod +x "$BUILD_DIR/usr/bin/$APP_NAME"

# 桌面文件
cat > "$BUILD_DIR/usr/share/applications/$APP_NAME.desktop" <<EOF
[Desktop Entry]
Name=Research Assistant
Exec=$APP_NAME
Icon=$APP_NAME
Type=Application
Categories=Office;Science;
EOF

# 下载 AppImageKit（如未缓存）
if [ ! -f "build/appimagetool" ]; then
    log "Downloading appimagetool..."
    wget -O build/appimagetool "https://github.com/AppImage/AppImageKit/releases/download/continuous/appimagetool-x86_64.AppImage"
    chmod +x build/appimagetool
fi

log "Building AppImage..."
ARCH=x86_64 ./build/appimagetool "$BUILD_DIR" "${APP_NAME}-${APP_VERSION}-x86_64.AppImage"

log "Done: ${APP_NAME}-${APP_VERSION}-x86_64.AppImage"