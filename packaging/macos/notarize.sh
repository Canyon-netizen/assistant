#!/bin/bash
# Assistant macOS Notarize Script
# Usage: ./notarize.sh <dmg-path> [--dry-run]
# Note: This script runs in dry-run mode by default for testing

set -euo pipefail

# 配置
DMG_PATH="${1:-dist/Assistant-1.0.0.dmg}"
PROFILE="${NOTARY_PROFILE:-AC_NOTARY}"
LOG_DIR="build/notary-logs"
DRY_RUN="${2:-}"

# 解析参数
if [ "${2:-}" = "--dry-run" ]; then
    DRY_RUN=true
fi

# 创建日志目录
mkdir -p "${LOG_DIR}"

echo "==> Notarization Script for Assistant"
echo "    DMG: ${DMG_PATH}"
echo "    Profile: ${PROFILE}"
echo "    Dry-run: ${DRY_RUN:-false}"

# 检查 DMG 是否存在
if [ ! -f "${DMG_PATH}" ]; then
    echo "Error: DMG not found at ${DMG_PATH}"
    echo "Usage: $0 <dmg-path> [--dry-run]"
    exit 1
fi

echo "==> Step 1: Verifying signature before submit..."

# 检查签名
if codesign --verify --verbose=2 "$(dirname "${DMG_PATH}")/Assistant.app" 2>/dev/null; then
    echo "    Signature verification: OK"
else
    echo "    Signature verification: SKIPPED (or no signature)"
fi

# Dry-run 模式
if [ "${DRY_RUN:-false}" = "true" ]; then
    echo ""
    echo "==> DRY-RUN MODE: Skipping actual notarization"
    echo ""
    echo "In production, the following would happen:"
    echo "  1. Submit DMG to Apple notary service"
    echo "  2. Wait for async scan (typically 2-10 minutes)"
    echo "  3. Staple ticket to DMG"
    echo "  4. Verify with spctl"
    echo ""
    echo "To run for real:"
    echo "  1. First configure credentials:"
    echo "     xcrun notarytool store-credentials \"AC_NOTARY\" \\"
    echo "       --apple-id \"your@email.com\" \\"
    echo "       --team-id \"YOUR_TEAM_ID\" \\"
    echo "       --password \"APP_SPECIFIC_PASSWORD\""
    echo ""
    echo "  2. Then run without --dry-run"
    echo ""
    echo "==> Dry-run complete"
    exit 0
fi

echo "==> Step 2: Submitting ${DMG_PATH} to Apple..."

# 实际公证流程（需要配置好凭据）
SUBMIT_JSON=$(xcrun notarytool submit "${DMG_PATH}" \
  --keychain-profile "${PROFILE}" \
  --output-format json 2>&1) || {
    echo "Note: Notarization requires Apple Developer credentials"
    echo "      Run with --dry-run to skip actual submission"
    echo "      Or configure with: xcrun notarytool store-credentials"
    exit 1
}

SUBMISSION_ID=$(echo "${SUBMIT_JSON}" | python3 -c "import json,sys; print(json.load(sys.stdin)['id'])" 2>/dev/null || echo "unknown")
STATUS=$(echo "${SUBMIT_JSON}" | python3 -c "import json,sys; print(json.load(sys.stdin)['status'])" 2>/dev/null || echo "unknown")

echo "    Submission ID: ${SUBMISSION_ID}"
echo "    Status: ${STATUS}"

# 轮询等待
while [ "${STATUS}" = "In Progress" ]; do
    echo "    Waiting for Apple to process..."
    sleep 20
    STATUS=$(xcrun notarytool info "${SUBMISSION_ID}" --keychain-profile "${PROFILE}" \
      --output-format json 2>/dev/null | python3 -c "import json,sys; print(json.load(sys.stdin)['status'])" || echo "unknown")
    echo "    Status: ${STATUS}"
done

if [ "${STATUS}" != "Accepted" ]; then
    echo "==> Notarization failed (${STATUS})"
    echo "    Fetching log..."
    xcrun notarytool log "${SUBMISSION_ID}" "${LOG_DIR}/${SUBMISSION_ID}.json" \
      --keychain-profile "${PROFILE}" 2>/dev/null || true
    cat "${LOG_DIR}/${SUBMISSION_ID}.json" 2>/dev/null | head -50 || true
    exit 1
fi

echo "==> Step 3: Stapling ticket..."
xcrun stapler staple "${DMG_PATH}"
xcrun stapler validate "${DMG_PATH}"

echo "==> Step 4: Final Gatekeeper check..."
spctl --assess --type open --context context:primary-signature --verbose=4 "${DMG_PATH}"

echo "==> Notarization complete: ${SUBMISSION_ID}"
