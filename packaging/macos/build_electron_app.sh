#!/usr/bin/env bash
set -euo pipefail

# Unified macOS Electron Nexus.app + DMG packager:
# 1. Builds headless PyInstaller backend bundle (dist/Nexus)
# 2. Packages Electron Nexus.app embedding dist/Nexus under Contents/Resources/nexus-backend
# 3. Verifies DMG integrity before placing Nexus.app and the verified DMG in dist/.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
cd "${REPO_ROOT}"
unset HTTP_PROXY HTTPS_PROXY ALL_PROXY http_proxy https_proxy all_proxy NODE_EXTRA_CA_CERTS SSL_CERT_FILE REQUESTS_CA_BUNDLE

INFO_PLIST="packaging/macos/Info.plist"
VERSION="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' "${INFO_PLIST}")"
APP_NAME="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleName' "${INFO_PLIST}")"
PY="${REPO_ROOT}/.venv/bin/python"
if [ ! -x "${PY}" ]; then
  PY="python3"
fi

echo "[1/4] Generating Nexus macOS icon & building headless backend (${APP_NAME} ${VERSION})..."
if [ -f "app/assets/icon.png" ] && [ ! -f "packaging/macos/icon.icns" ]; then
  "${PY}" scripts/make_icon.py app/assets/icon.png packaging/macos/icon.icns || true
fi
rm -rf "dist/${APP_NAME}" "dist/${APP_NAME}.app" "dist/${APP_NAME}-${VERSION}-mac-arm64.dmg"
"${PY}" -m PyInstaller packaging/macos/pyinstaller.spec --noconfirm --clean

BACKEND_DIR="${REPO_ROOT}/dist/${APP_NAME}"
if [ ! -x "${BACKEND_DIR}/${APP_NAME}" ]; then
  echo "ERROR: headless backend binary missing at ${BACKEND_DIR}/${APP_NAME}" >&2
  exit 1
fi
"${PY}" scripts/write_source_manifest.py "${BACKEND_DIR}"

echo "[2/4] Building Harness & Electron Nexus.app (embedding nexus-backend)..."
export COREPACK_ENABLE_DOWNLOAD_PROMPT=0
export NEXUS_BACKEND_BUNDLE_DIR="${BACKEND_DIR}"
export NEXUS_RELEASE_VERSION="${VERSION}"
DMG_NAME="${APP_NAME}-${VERSION}-mac-arm64.dmg"
export NEXUS_RELEASE_ARTIFACT_NAME="${DMG_NAME}"
if [ -z "${CI:-}" ]; then
  export ELECTRON_MIRROR="${ELECTRON_MIRROR:-https://npmmirror.com/mirrors/electron/}"
  export DSH_DESKTOP_NPM_REGISTRY="${DSH_DESKTOP_NPM_REGISTRY:-https://registry.npmmirror.com}"
  export DSH_RESOURCE_DOWNLOAD_TIMEOUT_MS="${DSH_RESOURCE_DOWNLOAD_TIMEOUT_MS:-600000}"
fi

PNPM_MJS="$(ls "${HOME}"/Library/pnpm/package-manager-store/v11/links/@pnpm/exe/*/*/node_modules/@pnpm/exe/dist/pnpm.mjs 2>/dev/null | head -1 || true)"
cd "${REPO_ROOT}/harness"
if [ -n "${PNPM_MJS}" ] && [ -f "${PNPM_MJS}" ]; then
  node "${PNPM_MJS}" --filter @deepseek-ai/dsh-desktop run package:mac:arm64:unsigned
else
  pnpm --filter @deepseek-ai/dsh-desktop run package:mac:arm64:unsigned
fi

OUT_DIR="${REPO_ROOT}/harness/apps/desktop/.desktop-build/targets/mac-arm64/unsigned-artifacts"
BUILT_APP="${OUT_DIR}/mac-arm64/${APP_NAME}.app"
BUILT_DMG="${OUT_DIR}/${DMG_NAME}"
if [ ! -d "${BUILT_APP}" ] || [ ! -f "${BUILT_DMG}" ]; then
  echo "ERROR: expected Electron outputs missing in ${OUT_DIR}" >&2
  ls -la "${OUT_DIR}" || true
  exit 1
fi
"${PY}" "${REPO_ROOT}/scripts/write_source_manifest.py" --check-electron "${BUILT_APP}"
BUILT_VERSION="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' "${BUILT_APP}/Contents/Info.plist")"
if [ "${BUILT_VERSION}" != "${VERSION}" ]; then
  echo "ERROR: ${BUILT_APP} reports ${BUILT_VERSION}, expected ${VERSION}" >&2
  exit 1
fi

echo "[3/4] Verifying DMG..."
hdiutil verify "${BUILT_DMG}"

echo "[4/4] Collecting dist/${APP_NAME}.app and dist/${DMG_NAME}..."
cd "${REPO_ROOT}"
rm -rf "dist/${APP_NAME}.app"
cp -R "${BUILT_APP}" "dist/${APP_NAME}.app"

# Stage the verified image in dist so an interrupted copy cannot appear as a DMG.
STAGED_DMG="$(mktemp "dist/.${DMG_NAME}.XXXXXX")"
trap 'rm -f "${STAGED_DMG}"' EXIT
cp -p "${BUILT_DMG}" "${STAGED_DMG}"
mv -f "${STAGED_DMG}" "dist/${DMG_NAME}"
shasum -a 256 "dist/${DMG_NAME}"
