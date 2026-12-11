#!/bin/bash
# Build the Nexus research backend for Linux.
# Usage: ./build_appimage.sh [x86_64|aarch64]

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"

RAW_ARCH="${1:-${ARCH:-$(uname -m)}}"
case "${RAW_ARCH}" in
    x86_64|amd64)
        ARCH="x86_64"
        ;;
    aarch64|arm64)
        ARCH="aarch64"
        ;;
    *)
        ARCH="${RAW_ARCH}"
        ;;
esac

APP_NAME="assistant"
BUILD_DIR="${ASSISTANT_BUILD_WORK_DIR:-${PROJECT_ROOT}/build/linux}"
APP_DIR="${BUILD_DIR}/appimage"
DIST_DIR="${ASSISTANT_BUILD_DIST_DIR:-${PROJECT_ROOT}/dist}"
SPEC_FILE="${SCRIPT_DIR}/pyinstaller.spec"

if [ -n "${ASSISTANT_BUILD_PYTHON:-}" ]; then
    PY="${ASSISTANT_BUILD_PYTHON}"
elif [ -x "${PROJECT_ROOT}/.venv/bin/python" ]; then
    PY="${PROJECT_ROOT}/.venv/bin/python"
else
    PY="python3"
fi

unset HTTP_PROXY HTTPS_PROXY ALL_PROXY http_proxy https_proxy all_proxy NODE_EXTRA_CA_CERTS SSL_CERT_FILE REQUESTS_CA_BUNDLE
cd "${PROJECT_ROOT}"
PRODUCT_VERSION="$("${PY}" -c 'from scripts.release.bump_version import read_current_version; print(read_current_version()[0])')"
if [ -n "${VERSION:-}" ] && [ "${VERSION}" != "${PRODUCT_VERSION}" ]; then
    echo "ERROR: Linux release ${VERSION} does not match Nexus ${PRODUCT_VERSION}" >&2
    exit 1
fi
VERSION="${PRODUCT_VERSION}"

echo "=== Building ${APP_NAME} AppImage v${VERSION} for ${ARCH} ==="

[ -f "${SPEC_FILE}" ] || { echo "ERROR: Missing PyInstaller spec: ${SPEC_FILE}" >&2; exit 1; }

rm -rf "${APP_DIR}/AppDir"
mkdir -p "${APP_DIR}/AppDir" "${BUILD_DIR}/pyi-cache" "${DIST_DIR}"
export PYINSTALLER_CONFIG_DIR="${BUILD_DIR}/pyi-cache"

cd "${PROJECT_ROOT}"

echo "=== Building with PyInstaller (${SPEC_FILE}) ==="
"${PY}" -m PyInstaller \
    --noconfirm \
    --distpath "${DIST_DIR}" \
    --workpath "${BUILD_DIR}/pyinstaller" \
    "${SPEC_FILE}"

[ -x "${DIST_DIR}/${APP_NAME}/${APP_NAME}" ] || {
    echo "ERROR: PyInstaller output missing: ${DIST_DIR}/${APP_NAME}/${APP_NAME}" >&2
    exit 1
}
"${PY}" scripts/write_source_manifest.py "${DIST_DIR}/${APP_NAME}"

echo "=== Copying application to AppDir ==="
mkdir -p "${APP_DIR}/AppDir/usr/bin" "${APP_DIR}/AppDir/usr/share"
cp -r "${DIST_DIR}/${APP_NAME}" "${APP_DIR}/AppDir/usr/bin/"
# Keep the shared-data path valid when users extract the package to any directory.
ln -s "../bin/${APP_NAME}" "${APP_DIR}/AppDir/usr/share/${APP_NAME}"

echo "=== Installing desktop files ==="
mkdir -p "${APP_DIR}/AppDir/usr/share/applications"
mkdir -p "${APP_DIR}/AppDir/usr/share/metainfo"
mkdir -p "${APP_DIR}/AppDir/usr/share/icons/hicolor/256x256/apps"

cat > "${APP_DIR}/AppDir/usr/share/applications/${APP_NAME}.desktop" << 'EOF'
[Desktop Entry]
Name=Nexus research backend
Comment=Local research API at 127.0.0.1:7860
Exec=assistant
Icon=org.assistant.Assistant
Terminal=true
Type=Application
Categories=Utility;Science;Education;
Keywords=AI;assistant;research;papers;
StartupNotify=true
StartupWMClass=assistant
EOF
cp "${APP_DIR}/AppDir/usr/share/applications/${APP_NAME}.desktop" "${APP_DIR}/AppDir/${APP_NAME}.desktop"

cat > "${APP_DIR}/AppDir/usr/share/metainfo/org.assistant.Assistant.appdata.xml" << 'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<component type="desktop-application">
  <id>org.assistant.Assistant</id>
  <name>Nexus research backend</name>
  <summary>Local research API for Nexus</summary>
  <description>
    <p>A local research backend for paper search, citation management, PDF parsing, and model integration. Run the Nexus workbench separately to use the graphical interface.</p>
  </description>
  <categories>
    <category>Utility</category>
    <category>Science</category>
    <category>Education</category>
  </categories>
  <launchable type="desktop-id">assistant.desktop</launchable>
  <url type="homepage">https://github.com/Canyon-netizen/assistant</url>
  <provides>
    <binary>assistant</binary>
  </provides>
  <content_rating type="oars-1.1"/>
</component>
EOF

ICON_SRC="${PROJECT_ROOT}/app/assets/icon.png"
if [ -f "${ICON_SRC}" ]; then
    cp "${ICON_SRC}" "${APP_DIR}/AppDir/usr/share/icons/hicolor/256x256/apps/org.assistant.Assistant.png"
    cp "${ICON_SRC}" "${APP_DIR}/AppDir/org.assistant.Assistant.png"
    cp "${ICON_SRC}" "${APP_DIR}/AppDir/.DirIcon"
else
    echo "WARNING: Icon not found at ${ICON_SRC}" >&2
fi

cat > "${APP_DIR}/AppDir/AppRun" << 'EOF'
#!/bin/bash
set -e

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export PATH="${APP_DIR}/usr/bin:${APP_DIR}/usr/bin/assistant:${PATH}"
unset HTTP_PROXY HTTPS_PROXY ALL_PROXY http_proxy https_proxy all_proxy NODE_EXTRA_CA_CERTS SSL_CERT_FILE REQUESTS_CA_BUNDLE

case "${1:-}" in
    --mcp-server|--verify-reading-bundle)
        exec "${APP_DIR}/usr/bin/assistant/assistant" "$@"
        ;;
    *)
        exec "${APP_DIR}/usr/bin/assistant/assistant" --backend-only "$@"
        ;;
esac
EOF
chmod +x "${APP_DIR}/AppDir/AppRun"

ARTIFACT_STAGE="$(mktemp -d "${DIST_DIR}/.linux-package.XXXXXX")"
trap 'rm -rf -- "${ARTIFACT_STAGE}"' EXIT
ARTIFACT_BASENAME="Nexus-${VERSION}-linux-${ARCH}"

create_tarball_fallback() {
    local filename="${ARTIFACT_BASENAME}.tar.gz"
    tar -czf "${ARTIFACT_STAGE}/${filename}" -C "${APP_DIR}" AppDir
    [ -s "${ARTIFACT_STAGE}/${filename}" ] || {
        echo "ERROR: Portable archive is missing or empty" >&2
        return 1
    }
    mv -f "${ARTIFACT_STAGE}/${filename}" "${DIST_DIR}/${filename}"
    echo "=== Created portable archive: ${DIST_DIR}/${filename} ==="
    echo "To run: extract and execute AppDir/AppRun"
}

build_appimage_or_fallback() {
    local tool="$1"
    local filename="${ARTIFACT_BASENAME}.AppImage"
    local staged_image="${ARTIFACT_STAGE}/${filename}"
    if ARCH="${ARCH}" "${tool}" "${APP_DIR}/AppDir" "${staged_image}" && [ -s "${staged_image}" ]; then
        mv -f "${staged_image}" "${DIST_DIR}/${filename}"
        echo "=== AppImage created: ${DIST_DIR}/${filename} ==="
    else
        echo "WARNING: AppImage build did not produce an image; creating portable archive fallback" >&2
        create_tarball_fallback
    fi
}

sha256_of_file() {
    local file="$1"
    if command -v sha256sum >/dev/null 2>&1; then
        sha256sum "${file}" | awk '{print $1}'
    elif command -v shasum >/dev/null 2>&1; then
        shasum -a 256 "${file}" | awk '{print $1}'
    else
        "${PY}" -c "import hashlib, sys; print(hashlib.sha256(open(sys.argv[1], 'rb').read()).hexdigest())" "${file}"
    fi
}

verify_appimagetool_sha256() {
    local bin="$1"
    local expected="${APPIMAGETOOL_SHA256:-}"
    local actual=""

    if [ -n "${expected}" ]; then
        actual="$(sha256_of_file "${bin}")"
        if [ "${actual}" != "${expected}" ]; then
            echo "ERROR: appimagetool SHA256 mismatch (expected ${expected}, got ${actual})" >&2
            return 1
        fi
        echo "=== Verified appimagetool SHA256: ${actual} ==="
        return 0
    fi

    if [ "${ALLOW_UNVERIFIED_APPIMAGETOOL:-0}" = "1" ]; then
        echo "WARNING: APPIMAGETOOL_SHA256 unset; continuing because ALLOW_UNVERIFIED_APPIMAGETOOL=1" >&2
        return 0
    fi

    echo "WARNING: APPIMAGETOOL_SHA256 not set and ALLOW_UNVERIFIED_APPIMAGETOOL!=1; refusing unverified appimagetool" >&2
    return 1
}

if command -v appimagetool >/dev/null 2>&1; then
    echo "=== Using system appimagetool ==="
    build_appimage_or_fallback appimagetool
    exit 0
fi

APPIMAGETOOL_URL="${APPIMAGETOOL_URL:-https://github.com/AppImage/AppImageKit/releases/download/continuous/appimagetool-${ARCH}.AppImage}"
APPIMAGETOOL="${APP_DIR}/appimagetool.AppImage"

if command -v curl >/dev/null 2>&1; then
    DOWNLOAD_OK=0
    curl -fsSL -o "${APPIMAGETOOL}" "${APPIMAGETOOL_URL}" || DOWNLOAD_OK=1
elif command -v wget >/dev/null 2>&1; then
    DOWNLOAD_OK=0
    wget -q -O "${APPIMAGETOOL}" "${APPIMAGETOOL_URL}" || DOWNLOAD_OK=1
else
    echo "WARNING: Neither curl nor wget available; creating portable archive fallback" >&2
    create_tarball_fallback
    exit 0
fi

if [ "${DOWNLOAD_OK}" -ne 0 ] || [ ! -s "${APPIMAGETOOL}" ]; then
    echo "WARNING: Could not download appimagetool; creating portable archive fallback" >&2
    create_tarball_fallback
    exit 0
fi

if ! verify_appimagetool_sha256 "${APPIMAGETOOL}"; then
    rm -f "${APPIMAGETOOL}"
    create_tarball_fallback
    exit 0
fi

chmod +x "${APPIMAGETOOL}"
if ARCH="${ARCH}" "${APPIMAGETOOL}" --version >/dev/null 2>&1; then
    build_appimage_or_fallback "${APPIMAGETOOL}"
else
    rm -rf "${APP_DIR}/squashfs-root"
    if (cd "${APP_DIR}" && "${APPIMAGETOOL}" --appimage-extract >/dev/null); then
        build_appimage_or_fallback "${APP_DIR}/squashfs-root/AppRun"
    else
        echo "WARNING: Could not extract appimagetool; creating portable archive fallback" >&2
        create_tarball_fallback
    fi
fi
