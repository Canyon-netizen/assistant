#!/bin/bash
# build_app.sh — 在 macOS 上把项目打成 ResearchAssistant.app
#
#   ./packaging/macos/build_app.sh              # 增量构建
#   ./packaging/macos/build_app.sh --clean      # 先清 build/ dist/ 再构建
#   ./packaging/macos/build_app.sh --run        # 构建完顺便启动一下验证
#
# 设计要点：
#   - 默认用项目内 .venv；隔离工作区可用 ASSISTANT_BUILD_PYTHON 指向已准备的venv。
#     不自动安装依赖；ASSISTANT_BUILD_WORK_DIR / ASSISTANT_BUILD_DIST_DIR 可隔离输出。系统 python3 是 3.9，
#     没有 pywebview/PyInstaller，且装第三方包会污染 ~/Library/Python。
#   - 图标从 app/assets/icon.png 生成 .icns（仓库里只存 png）。
#   - 跑 packaging/macos/pyinstaller.spec，不在命令行堆参数（那份 spec 里有
#     大量 hidden-imports，命令行写不下也维护不动）。
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
VENV="${PROJECT_ROOT}/.venv"
PY="${ASSISTANT_BUILD_PYTHON:-${VENV}/bin/python}"
BUILD_DIR="${ASSISTANT_BUILD_WORK_DIR:-${PROJECT_ROOT}/build/macos}"
DIST_DIR="${ASSISTANT_BUILD_DIST_DIR:-${PROJECT_ROOT}/dist}"

# 应用名**只有一个来源**：Info.plist 的 CFBundleName。
# 原��这里硬编码 "ResearchAssistant"，而 dmg_build.sh / Makefile 各写一份
# "Assistant" —— 三处漂移导致 `make dmg` 永远找不到本脚本的产物
# （见 dmg_build.sh 里的说明）。
APP_NAME="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleName' \
    "${PROJECT_ROOT}/packaging/macos/Info.plist" 2>/dev/null || true)"
if [ -z "${APP_NAME}" ]; then
    APP_NAME="$(awk '
        /<key>CFBundleName<\/key>/ { found=1; next }
        found && /<string>/ {
            sub(/.*<string>/, ""); sub(/<\/string>.*/, ""); print; exit
        }
    ' "${PROJECT_ROOT}/packaging/macos/Info.plist" 2>/dev/null || true)"
fi
if [ -z "${APP_NAME}" ]; then
    APP_NAME="Nexus"   # PlistBuddy 与 Info.plist 均不可用时的兜底
fi
APP_PATH="${DIST_DIR}/${APP_NAME}.app"

CLEAN=false
RUN_AFTER=false
for arg in "$@"; do
    case "$arg" in
        --clean) CLEAN=true ;;
        --run)   RUN_AFTER=true ;;
        -h|--help) sed -n '2,12p' "$0"; exit 0 ;;
        *) echo "未知参数: $arg"; exit 1 ;;
    esac
done

log()  { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[!]\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[1;31m[x]\033[0m %s\n' "$*" >&2; exit 1; }

# 隔离输出用新目录增量构建，不对任意覆盖路径执行递归清理。
if [ "$CLEAN" = true ] && { [ -n "${ASSISTANT_BUILD_WORK_DIR:-}" ] || [ -n "${ASSISTANT_BUILD_DIST_DIR:-}" ]; }; then
    die "隔离构建输出不支持 --clean；请指定新的构建目录"
fi

# ── 1. 前置检查 ──
[ "$(uname -s)" = "Darwin" ] || die "这个脚本只支持 macOS"

if [ ! -x "$PY" ]; then
    die "找不到 venv 里的 python: $PY
先建环境：
    /usr/bin/env python3.11 -m venv .venv
    .venv/bin/pip install -r requirements-app.txt .venv/bin/pip install pyinstaller"
fi
log "构建用解释器: $("$PY" -V)  ($PY)"

"$PY" - <<'EOF' || die "关键依赖缺失，先 .venv/bin/pip install -r requirements-app.txt"
import importlib.util, sys
# modelscope 是「模型市场能下载」的前提：只有它时搜索走 HTTP 也能用，
# 但下载会失败（HTTP 模式不支持下载），所以这里当关键依赖检查。
missing = [m for m in ("webview", "fastapi", "uvicorn", "yaml", "modelscope")
           if importlib.util.find_spec(m) is None]
if missing:
    print(f"缺依赖: {missing}", file=sys.stderr)
    sys.exit(1)
print("关键依赖齐全")
EOF
"$PY" -c "import PyInstaller" 2>/dev/null || die "缺 PyInstaller：$PY -m pip install pyinstaller"

# ── 2. 清目录 ──
if [ "$CLEAN" = true ]; then
    log "清理 build/ dist/"
    rm -rf "$BUILD_DIR" "$DIST_DIR"
fi
mkdir -p "$BUILD_DIR" "$DIST_DIR"

# ── 3. 图标：icon.svg → .icns ──
# 之前这里用 iconutil，在受限环境（CI 沙箱 / 受限 TMPDIR）下会失败：
#   Failed to generate ICNS / Cannot write to file /var/folders/...
# 于是图标这步从来没成功过，.app 一直用的是 macOS 默认图标。
# 改成 scripts/make_icon.py 直接拼 .icns 容器（纯 stdlib + pymupdf，无外部工具依赖），
# 顺带消除了「iconutil 失败 → 静默用默认图标」这个坑。
ICNS="${SCRIPT_DIR}/icon.icns"
SRC_SVG="${PROJECT_ROOT}/app/assets/icon.svg"

if [ -f "$SRC_SVG" ] && [ -f "${PROJECT_ROOT}/scripts/make_icon.py" ]; then
    if "$PY" "${PROJECT_ROOT}/scripts/make_icon.py" "$SRC_SVG" "$ICNS"; then
        log "图标已生成: $ICNS"
    else
        # 半成品 icns 会让 PyInstaller 直接报错，务必清掉
        [ -f "$ICNS" ] && : > "$ICNS"
        warn "图标生成失败，用系统默认图标继续"
    fi
else
    warn "缺少 $SRC_SVG 或 scripts/make_icon.py，用系统默认图标继续"
fi

# ── 4. 跑 PyInstaller ──
# PyInstaller 默认把缓存写到 ~/Library/Application Support/pyinstaller，
# 受限环境（CI 沙箱 / 受限 HOME）下会 PermissionError 直接中断构建。
# 用 PYINSTALLER_CONFIG_DIR 指到项目内的可写目录，绕开。
export PYINSTALLER_CONFIG_DIR="${BUILD_DIR}/pyi-cache"
mkdir -p "$PYINSTALLER_CONFIG_DIR"

log "PyInstaller 打包中（首次 2-5 分钟，analysis 阶段最慢）..."
cd "$PROJECT_ROOT"
"$PY" -m PyInstaller \
    --noconfirm \
    --distpath "$DIST_DIR" \
    --workpath "${BUILD_DIR}/work" \
    "${SCRIPT_DIR}/pyinstaller.spec"

[ -d "$APP_PATH" ] || die "构建结束但没找到 $APP_PATH"
log "构建完成: $APP_PATH"
log "体积: $(du -sh "$APP_PATH" | cut -f1)"

# ── 5. 先完成资源与源码指纹，再签名 ──
log "写源码指纹..."
"$PY" "$PROJECT_ROOT/scripts/write_source_manifest.py" "$APP_PATH" | sed 's/^/    /' \
    || die "写源码指纹失败"

# ── 6. ad-hoc 签名及严格验证 ──
log "ad-hoc 签名..."
codesign --force --deep --sign - "$APP_PATH" 2>&1 | sed 's/^/    /' || die "签名失败，未生成可验证发布包"
codesign --verify --deep --strict "$APP_PATH" 2>&1 | sed 's/^/    /' || die "签名验证失败"

# ── 7. 实际执行包内阅读代码；不启动GUI、网络、子进程或模型 ──
log "离线验证包内论文阅读..."
rm -f "$BUILD_DIR/reading-verification.json"
"$APP_PATH/Contents/MacOS/$APP_NAME" --verify-reading-bundle \
    --report "$BUILD_DIR/reading-verification.json" || die "包内论文阅读验证失败"
"$PY" - "$BUILD_DIR/reading-verification.json" <<'EOF' || die "阅读验证报告缺失或不是包内通过结果"
import json, sys
with open(sys.argv[1], encoding="utf-8") as f:
    report = json.load(f)
assert report.get("state") == "passed" and report.get("bundle_verified") is True
assert report.get("attempts") == {"network": 0, "subprocess": 0}
EOF
# 验证过程不得写入已签名的bundle。
codesign --verify --deep --strict "$APP_PATH" 2>&1 | sed 's/^/    /' || die "离线验证后签名失效"
log "阅读验证报告: $BUILD_DIR/reading-verification.json"

if [ "$RUN_AFTER" = true ]; then
    log "启动 $APP_NAME.app ..."
    open "$APP_PATH"
    log "已启动。日志: ~/Library/Application Support/ResearchAssistant/logs/app.log"
fi
