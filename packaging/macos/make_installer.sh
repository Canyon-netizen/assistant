#!/bin/bash
# packaging/macos/make_installer.sh —— 一键造出可分发的 macOS 安装包
#
#   bash packaging/macos/make_installer.sh [--skip-build]
#
# 做四件事，每一件失败都**说清是哪一件**，并指出下一步：
#   ① 前置检查（工具、源文件、上一轮的 .app）
#   ② 构建 .app（除 --skip-build 外）
#   ③ 把引导内容放进 dmg：安装指引 / 快速上手 / 卸载说明
#   ④ 造 dmg + 签名 + 验完整性 + 打印安装指引
#
# ── 为什么这个脚本存在 ────────────────────────────────────────────
# 分两步造包是有原因的：
#   · `.app` 由 build_app.sh 造（PyInstaller）
#   · `.dmg` 必须**挂载**卷才能放引导文件 —— `hdiutil` 在受限环境
#     （无虚拟磁盘设备）下会失败，但 `cp` 进 app 资源目录不会。
#   ⇒ 先把引导文件放进 .app/Contents/Resources/，再造 dmg，
#     这样引导内容在**两种形态下都在**（拖 .app 用也有，dmg 用也有）。
#
# ⚠ 引导内容放进 .app 后，它就是产物的一部分，会被 SOURCE_MANIFEST
#   记进去。若之后改了引导文件却没重跑本脚本，产物闸会红 —— 这是对的。
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
ONBOARD_DIR="${SCRIPT_DIR}/onboarding"

# APP_NAME 的唯一来源在下面的前置检查段（那里先验证 PlistBuddy 可用）。
# ⚠ 不要在这里提前读一遍：本文件第一版在这里就读了 PlistBuddy，
#   而检查段又用 command -v 查它 —— 两处不一致，于是每次都误报「缺工具」。
APP_NAME=""   # 占位，前置检查段会填
VERSION="${VERSION:-1.0.0}"
SKIP_BUILD="${1:-}"
# ⚠ APP_PATH/DMG_PATH **必须在 APP_NAME 赋值之后**算。
#   第一版把它们紧跟在占位下面，于是路径变成 dist//.app —— 后面每一步都在错的路径上找。

R=$'\033[0m'; G=$'\033[32m'; Y=$'\033[33m'; RD=$'\033[31m'; B=$'\033[1m'
ok()   { echo "${G}✓${R} $*"; }
warn() { echo "${Y}!${R} $*"; }
die()  { echo "${RD}✗ $*${R}" >&2; exit 1; }

echo "${B}==> 造安装包：v${VERSION}${R}"
echo "    项目根：${ROOT}"
echo "    （应用名从前置检查段读出，下面会打印）"
echo ""

# ─────────────────────────────────────────────────────────────────
# ① 前置检查
# ─────────────────────────────────────────────────────────────────
echo "${B}[1/4] 前置检查${R}"

missing=()
for t in hdiutil pkgbuild codesign; do
    command -v "$t" >/dev/null 2>&1 || missing+=("$t")
done
# ⚠ PlistBuddy 在 /usr/libexec/ 下，**不在 PATH 里** ⇒ 不能用 command -v 查。
#   第一版用 command -v 查它，于是每次都误报「缺工具」——
#   装置自己判红自己，还没走到打包就退出。这类错只在真跑时才暴露。
PLISTBUDDY="/usr/libexec/PlistBuddy"
[ -x "$PLISTBUDDY" ] || missing+=("PlistBuddy(/usr/libexec)")

[ ${#missing[@]} -eq 0 ] || die "缺这些系统工具：${missing[*]}
  它们都是 macOS 自带的。若报缺，说明当前 shell 不是正常登录环境。
  试试：/bin/bash packaging/macos/make_installer.sh"

[ -f "${SCRIPT_DIR}/Info.plist" ] || die "找不到 ${SCRIPT_DIR}/Info.plist"

APP_NAME="$("$PLISTBUDDY" -c 'Print :CFBundleName' \
    "${SCRIPT_DIR}/Info.plist" 2>/dev/null || true)"
[ -n "$APP_NAME" ] || die "读不出 CFBundleName（${SCRIPT_DIR}/Info.plist）"

# 依赖路径的变量在此才算 —— APP_NAME 现在有真值了
APP_PATH="${ROOT}/dist/${APP_NAME}.app"
DMG_PATH="${ROOT}/dist/${APP_NAME}-${VERSION}.dmg"

# 引导内容：缺一份都不该出包 —— 出了就是「装了却没人知道怎么用」
for f in INSTALL.md QUICKSTART.md UNINSTALL.md; do
    [ -s "${ONBOARD_DIR}/${f}" ] || die "引导文件缺失或为空：${ONBOARD_DIR}/${f}"
done
ok "系统工具齐备（hdiutil / pkgbuild / codesign）"
ok "应用名：${APP_NAME}"
ok "三份引导内容就位（安装指引 / 快速上手 / 卸载说明）"

if [ "$SKIP_BUILD" != "--skip-build" ]; then
    echo "       构建 .app（几分钟）..."
    bash "${SCRIPT_DIR}/build_app.sh" --clean >/dev/null 2>&1 \
        || die ".app 构建失败。单独跑一遍看报错：
       bash packaging/macos/build_app.sh --clean"
    ok ".app 构建完成"
else
    warn "跳过 .app 构建（--skip-build）"
fi

[ -d "$APP_PATH" ] || die "找不到 ${APP_PATH}
  先构建：bash packaging/macos/build_app.sh --clean
  或去掉 --skip-build 重跑本脚本。"
ok ".app 存在：${APP_PATH}"

# ─────────────────────────────────────────────────────────────────
# ② 把引导内容放进 .app
# ─────────────────────────────────────────────────────────────────
echo ""
echo "${B}[2/4] 打包引导内容${R}"

RES="${APP_PATH}/Contents/Resources/引导"
mkdir -p "$RES"
for f in INSTALL.md QUICKSTART.md UNINSTALL.md; do
    cp "${ONBOARD_DIR}/${f}" "${RES}/${f}"
done
# 中文目录名在某些工具链下会被 mangle，用 ASCII 镜像一份兜底
MIRROR="${APP_PATH}/Contents/Resources/getting-started"
mkdir -p "$MIRROR"
for f in INSTALL.md QUICKSTART.md UNINSTALL.md; do
    cp "${ONBOARD_DIR}/${f}" "${MIRROR}/${f}"
done
# 写一份一眼能看到的入口
# ⚠ 必须写在**校验之前**（2026-10-06 修）。
#   原来顺序是「先 [ -s README.txt ] 再 cat > README.txt」——
#   于是在一个**全新的** .app 上（`build_app.sh --clean` 之后正是如此）
#   文件当然不存在，脚本当场 die。
#   它上一次「跑通」只是因为上一轮已经把 README.txt 留在那儿了：
#   **遗留物把一个顺序 bug 伪装成了通过**，和上一版「数目录文件数」的病同源。
#   教训：校验只能证明「此刻状态对」，证明不了「这一步真的跑过」。
cat > "${MIRROR}/README.txt" <<'TXT'
Research Assistant — 从这里开始
================================

  INSTALL.md     先读这个。安装 + 为什么必须右键打开 + 数据在哪
  QUICKSTART.md  5 分钟走通：导入论文 → 提问 → 带引用的回答
  UNINSTALL.md   卸载前先看，会告诉你哪些删了救不回来

作者：时光从客
TXT
ok "已生成 README.txt 入口"

# ⚠ 逐个查文件在不在，**不要数目录里有几个文件**。
#   第一版数 `ls -1 | wc -l` 期望 ==3 —— 于是第二次运行必然失败：
#   README.txt 已经躺在那儿了，计数变成 4。
#   「三份都在」和「目录里只有三份」是两回事，前者才是要保证的。
#   两个目录都要查：中文那份是主入口，ASCII 镜像是兜底，
#   只查镜像就等于放任主入口悄悄空着。
for f in INSTALL.md QUICKSTART.md UNINSTALL.md; do
    [ -s "${RES}/${f}" ]     || die "引导文件没进 .app（中文目录）：${RES}/${f}"
    [ -s "${MIRROR}/${f}" ]  || die "引导文件没进 .app（ASCII 镜像）：${MIRROR}/${f}"
done
[ -s "${MIRROR}/README.txt" ] || die "入口 README.txt 没生成：${MIRROR}/README.txt"
ok "引导内容已放进 .app（三份齐全 + 入口，中文目录与 ASCII 镜像都查过）"

# ─────────────────────────────────────────────────────────────────
# ③ 重新签（.app 被改过，签名已失效）
# ─────────────────────────────────────────────────────────────────
echo ""
echo "${B}[3/4] 签名${R}"
codesign --force --deep --sign - "$APP_PATH" 2>/dev/null \
    || warn "重新签名失败（不影响本机使用，但 Gatekeeper 会更严格）"
if codesign -v "$APP_PATH" 2>/dev/null; then
    ok "签名有效"
else
    warn "签名校验没过 —— 本机可用，拷给别人时可能需要右键打开"
fi

# ─────────────────────────────────────────────────────────────────
# ④ 造 dmg
# ─────────────────────────────────────────────────────────────────
echo ""
echo "${B}[4/4] 造 DMG${R}"

rm -f "$DMG_PATH"
ZIP_PATH="${ROOT}/dist/${APP_NAME}-${VERSION}.zip"
DMG_LOG="${ROOT}/build/dmg.log"
mkdir -p "${ROOT}/build"
DMG_OK=0
if bash "${SCRIPT_DIR}/dmg_build.sh" --skip-layout >"$DMG_LOG" 2>&1; then
    ok "DMG 生成：${DMG_PATH}"
    DMG_OK=1
else
    warn "DMG 造不出来。原因在这："
    sed 's/^/      /' "$DMG_LOG" | tail -10
    warn "最常见是无虚拟磁盘设备（hdiutil 受限/CI 环境）—— 那是**环境**限制，不是包坏了"
fi

# ── 降级：造不出 dmg 就给 zip ──────────────────────────────────
# ⚠ 为什么要降级而不是 exit 1：
#   「hdiutil 不可用」不等于「用户拿不到可安装的东西」。
#   第一版在这里 exit 1，于是在受限环境里脚本空手而归 ——
#   而 .app 明明是好的、能双击。失败该降级到**能做到的最好形态**，
#   并说清为什么不是最优形态。
if [ "$DMG_OK" -eq 0 ]; then
    echo ""
    echo "  ${Y}降级：改出 zip（拖拽安装，与 dmg 等价）${R}"
    rm -f "$ZIP_PATH"
    # ⚠⚠ `--sequesterRsrc` 是**承重**的，不许当成杂物删掉（2026-10-06 实测）
    #
    #   实测：去掉它之后包照样造得出来、体积还小一点、引导文件也齐，
    #   **看起来一切正常** —— 但解压出来的 app 直接签名失效：
    #
    #     a sealed resource is missing or invalid
    #     file added: .../Contents/MacOS/._ResearchAssistant
    #     file added: .../Contents/Resources/._pip-26.2.1.dist-info
    #     file added: .../Contents/Resources/._objc
    #
    #   根因：不带这个开关时，ditto 把 AppleDouble（扩展属性/资源叉）写成
    #   `._*` 文件放在 **app 包内部**。而代码签名封的就是包内资源集合，
    #   这些多出来的文件不在 seal 里 ⇒ 签名判定失败 ⇒ **别人机器上根本起不来**。
    #   带上它，这些数据被赶到 bundle **外面**的 `__MACOSX/` 目录，seal 保持干净。
    #
    #   `__MACOSX/` 看着是垃圾，实际是承重件。判据守着这一行。
    ditto -c -k --sequesterRsrc --keepParent "$APP_PATH" "$ZIP_PATH" \
        || die "dmg 与 zip 都造不出来。.app 本身可用：${APP_PATH}"

    # ── 顶层放一份「装之前先读这个」 ────────────────────────────
    # ⚠ 为什么放**在 zip 顶层**，而不是只放在 app 里面（2026-10-06 补）：
    #   引导内容一直只在 app 内部。收到 zip 的人双击看到的是
    #   一个 app 和一个 __MACOSX 文件夹 —— **装之前没有任何可读的东西**。
    #   而「别人如何安装」恰恰发生在这个阶段：他还没装，读不到 app 里的文档。
    #   ⇒ 顶层这份只讲最短路径（拖进 Applications + 右键打开），
    #     详细的仍然指回 app 里的 getting-started/，不重复维护。
    #
    # ⚠ 文件名用 ASCII（实测：中文名存进 zip 后 unzip -l 里是乱码，
    #   与 `__MACOSX` 条目同一个编码毛病）。与 getting-started 镜像同一个理由。
    TOP_README="${ROOT}/build/READ-ME-FIRST.txt"
    mkdir -p "${ROOT}/build"
    cat > "$TOP_README" <<'TXT'
Research Assistant — 装之前先读这个
================================

1. 解压本 zip
2. 把 ResearchAssistant.app 拖进 Applications
3. ⚠️ 第一次务必「右键 → 打开」（不要直接双击）
   本包是 ad-hoc 签名，不是 App Store 签名，Gatekeeper 会拦直接双击。
   报「已损坏」是话术，不是文件真坏了。仍打不开再看 app 里的安装指引。

完整的安装说明 / 快速上手 / 卸载与数据位置都在：
    ResearchAssistant.app/Contents/Resources/getting-started/
    （INSTALL.md · QUICKSTART.md · UNINSTALL.md · README.txt）

作者：时光从客
TXT
    ( cd "${ROOT}/build" && zip -q "$ZIP_PATH" "$(basename "$TOP_README")" ) \
        && ok "顶层已放入 READ-ME-FIRST.txt（装之前就能看到）" \
        || warn "顶层说明没放进去 —— 包仍然可用，只是装之前看不到引导"
    rm -f "$TOP_README"

    ok "ZIP 生成：${ZIP_PATH}（$(du -h "$ZIP_PATH" | cut -f1)）"
fi

echo ""
if [ "$DMG_OK" -eq 1 ]; then
    hdiutil verify "$DMG_PATH" >/dev/null 2>&1 && ok "DMG 完整性校验通过" \
        || warn "DMG 校验未过，试着重新挂载打开"
fi

# ── 回读产物：引导文件**实际**在哪个目录 ────────────────────────
# ⚠ 2026-10-06 实测：`ditto -c -k` 造 zip 时**丢掉了中文目录名 `引导/`**，
#   只有 ASCII 镜像 `getting-started/` 活下来（zip 的文件名编码问题）。
#   镜像当初就是为了兜这个底，它确实兜住了。
#   但收尾文案原来写死「引导 / getting-started 目录」——
#   对拿到 zip 的人，第一半是**不存在的东西**。
#   ⇒ 不再假设，造完包**回读一遍**再报实际位置。
ONBOARD_SEEN=""
if [ "$DMG_OK" -eq 1 ]; then
    # dmg 里装的就是 .app 本身，直接查目录树
    for d in "引导" "getting-started"; do
        [ -s "${APP_PATH}/Contents/Resources/${d}/INSTALL.md" ] && ONBOARD_SEEN="${ONBOARD_SEEN} ${B}${d}${R}"
    done
else
    # ⚠ zip 必须查**包内清单**，不能查 .app 源树：
    #   `ditto -c -k` 会丢掉中文目录名 `引导/`，源树里有、包里没有。
    #   查源树会把「用户拿到手的东西」说错 —— 这正是要回读的原因。
    #
    # ⚠⚠ 这里用 bash 内建 `case` 而不是 `echo "$LIST" | grep -q`（2026-10-06 踩过）：
    #   包清单有 3000+ 行 / 250KB。`grep -q` 一匹配就退出 ⇒ 写侧的 `echo` 收到
    #   SIGPIPE（141）⇒ 本脚本开着 `set -o pipefail` ⇒ **整条管道状态变成非零** ⇒
    #   「确实找到了」被渲染成「没找到」，然后 die 报「产物里没有引导内容」。
    #   一句话说清：**它报的正好是真相的反面**。
    #   内建匹配没有子进程，也就没有 SIGPIPE。
    ZIP_LIST="$(unzip -l "$ZIP_PATH" 2>/dev/null | awk '{print $4}')"
    for d in "引导" "getting-started"; do
        case "$ZIP_LIST" in
            *"/${d}/INSTALL.md"*) ONBOARD_SEEN="${ONBOARD_SEEN} ${B}${d}${R}" ;;
        esac
    done
    case "$ZIP_LIST" in
        *"/引导/"*) : ;;
        *) warn "zip 里中文目录名被 ditto 丢掉了（ZIP 文件名的编码问题）—— 这是格式的已知行为，ASCII 镜像 getting-started/ 已兜住，用户看得到引导" ;;
    esac
fi
if [ -z "$ONBOARD_SEEN" ]; then
    die "产物里找不到任何一份引导文件 —— 用户拿到手的东西里没有引导内容"
fi
ONBOARD_SEEN="$(echo "$ONBOARD_SEEN" | sed 's/^ //')"
ok "引导文件实际在产物里的：${ONBOARD_SEEN}"

echo ""
echo "${G}${B}==> 完成${R}"
echo ""
if [ "$DMG_OK" -eq 1 ]; then
    ARTIFACT="$DMG_PATH"
    HOW="双击 dmg → 把 app 拖进 Applications"
else
    ARTIFACT="$ZIP_PATH"
    HOW="双击 zip → 解压 → 把 app 拖进 Applications（与 dmg 等价）"
fi
echo "  ${B}${ARTIFACT}${R}"
echo "  $(du -h "$ARTIFACT" | cut -f1)"
echo ""
echo "  ${B}装的人会看到什么${R}"
echo "   1. ${HOW}"
echo "   2. ⚠️ 第一次必须${B}右键 → 打开 → 再点打开${R}（ad-hoc 签名，见 INSTALL.md）"
echo "   3. 引导文件在 app 里的 ${ONBOARD_SEEN} 目录（先看 README.txt）"
echo ""
echo "  ${B}要别人零摩擦安装${R}（不点右键）：需要 Apple Developer Program（\$99/年）"
echo "  + ${ROOT}/packaging/macos/notarize.sh 做公证。"