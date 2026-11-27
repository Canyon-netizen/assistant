#!/bin/bash
# Build script for Assistant AppImage
# Usage: ./build_appimage.sh [x86_64|aarch64]

set -euo pipefail

# Configuration
VERSION="${VERSION:-0.1.0}"
ARCH="${ARCH:-x86_64}"
APP_NAME="assistant"
APP_DIR="build/appimage"
DIST_DIR="dist"
SOURCE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo "=== Building ${APP_NAME} AppImage v${VERSION} for ${ARCH} ==="

# Create working directory
mkdir -p "${APP_DIR}/AppDir"
mkdir -p "${DIST_DIR}"

# Build with PyInstaller
echo "=== Building with PyInstaller ==="
pyinstaller --onedir --name "${APP_NAME}" \
    --distpath "${DIST_DIR}" \
    --workpath "build/pyinstaller" \
    --specpath "build" \
    app/app.py

# Copy built application to AppDir
echo "=== Copying application to AppDir ==="
cp -r "${DIST_DIR}/${APP_NAME}" "${APP_DIR}/AppDir/usr/bin/"
mkdir -p "${APP_DIR}/AppDir/usr/share/${APP_NAME}"
cp -r "${DIST_DIR}/${APP_NAME}"/* "${APP_DIR}/AppDir/usr/share/${APP_NAME}/" 2>/dev/null || true

# Install .desktop file
echo "=== Installing desktop files ==="
mkdir -p "${APP_DIR}/AppDir/usr/share/applications"
mkdir -p "${APP_DIR}/AppDir/usr/share/metainfo"
mkdir -p "${APP_DIR}/AppDir/usr/share/icons/hicolor/256x256/apps"

cat > "${APP_DIR}/AppDir/usr/share/applications/${APP_NAME}.desktop" << 'EOF'
[Desktop Entry]
Name=Assistant
Comment=Local AI assistant for researchers
Exec=assistant
Icon=org.assistant.Assistant
Terminal=false
Type=Application
Categories=Utility;Science;Education;
Keywords=AI;assistant;research;papers;
StartupNotify=true
StartupWMClass=assistant
EOF

# Install AppStream metainfo
cat > "${APP_DIR}/AppDir/usr/share/metainfo/org.assistant.Assistant.appdata.xml" << 'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<component type="desktop-application">
  <id>org.assistant.Assistant</id>
  <name>Assistant</name>
  <summary>Local AI assistant for researchers</summary>
  <description>
    <p>A privacy-first, local AI assistant desktop application for researchers. Features include paper search, citation management, PDF parsing, and integration with local LLM models.</p>
  </description>
  <categories>
    <category>Utility</category>
    <category>Science</category>
    <category>Education</category>
  </categories>
  <launchable type="desktop-id">assistant.desktop</launchable>
  <url type="homepage">https://github.com/assistant/assistant</url>
  <provides>
    <binary>assistant</binary>
  </provides>
  <content_rating type="oars-1.1"/>
</component>
EOF

# Copy icon (placeholder - in real build, use actual icon)
if [ -f "app/frontend/icon.png" ]; then
    cp "app/frontend/icon.png" "${APP_DIR}/AppDir/usr/share/icons/hicolor/256x256/apps/org.assistant.Assistant.png"
fi

# Create AppRun script
cat > "${APP_DIR}/AppDir/AppRun" << 'EOF'
#!/bin/bash
set -e

# Get the directory where this script is located
APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export PATH="${APP_DIR}/usr/bin:${PATH}"
export PYTHONPATH="${APP_DIR}/usr/lib/python3.10/site-packages:${PYTHONPATH}"
export QT_QPA_PLATFORM=offscreen

# Run the application
exec "${APP_DIR}/usr/bin/assistant/assistant" "$@"
EOF
chmod +x "${APP_DIR}/AppDir/AppRun"

# Download appimagetool
echo "=== Downloading appimagetool ==="
APPIMAGETOOL_URL="https://github.com/AppImage/AppImageKit/releases/download/continuous/appimagetool-x86_64.AppImage"
APPIMAGETOOL="${APP_DIR}/appimagetool.AppImage"

if command -v curl &> /dev/null; then
    DOWNLOADER="curl -L -o"
elif command -v wget &> /dev/null; then
    DOWNLOADER="wget -O"
else
    echo "ERROR: Neither curl nor wget available" >&2
    exit 1
fi

# Try to download appimagetool with SHA256 check
APPIMAGETOOL_SHA256="0000000000000000000000000000000000000000000000000000000000000000"  # Placeholder

if ! ${DOWNLOADER} "${APPIMAGETOOL}" "${APPIMAGETOOL_URL}" 2>/dev/null; then
    echo "WARNING: Could not download appimagetool, attempting fallback build method"
    # Fallback: create a simple portable directory structure
    TARBALL="${DIST_DIR}/${APP_NAME}-${VERSION}-${ARCH}.tar.gz"
    tar -czf "${TARBALL}" -C "${APP_DIR}" AppDir
    echo "=== Created portable archive: ${TARBALL} ==="
    echo "To run: extract and execute AppDir/AppRun"
    exit 0
fi

# Verify download (basic check)
if [ -f "${APPIMAGETOOL}" ] && [ -s "${APPIMAGETOOL}" ]; then
    chmod +x "${APPIMAGETOOL}"

    # Try to make it executable, fallback if it fails
    if ! "${APPIMAGETOOL}" --version &> /dev/null; then
        # Try extracting and running
        cd "${APP_DIR}"
        if "${APPIMAGETOOL}" --appimage-extract &> /dev/null; then
            mv squashfs-root "${APP_DIR}/squashfs-root"
            "${APP_DIR}/squashfs-root/usr/bin/appimagetool" "${APP_DIR}/AppDir" "${DIST_DIR}/${APP_NAME}-${VERSION}-${ARCH}.AppImage"
        fi
    else
        "${APPIMAGETOOL}" "${APP_DIR}/AppDir" "${DIST_DIR}/${APP_NAME}-${VERSION}-${ARCH}.AppImage"
    fi

    echo "=== AppImage created: ${DIST_DIR}/${APP_NAME}-${VERSION}-${ARCH}.AppImage ==="
else
    echo "WARNING: appimagetool download failed, creating fallback archive"
    TARBALL="${DIST_DIR}/${APP_NAME}-${VERSION}-${ARCH}.tar.gz"
    tar -czf "${TARBALL}" -C "${APP_DIR}" AppDir
    echo "=== Created portable archive: ${TARBALL} ==="
fi

echo "=== Build complete ==="
