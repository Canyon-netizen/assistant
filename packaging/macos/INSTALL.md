# 安装与首次运行（macOS）

本文针对**仓库里随源码一起提供的** `dist/ResearchAssistant.app`（commit `61aeff3` 起入库）。

如果你只是想**从源码跑**，不用管本文：

```bash
python3 -m app.backend.server     # 后端，端口 7860
python3 -m app.app                 # 桌面应用
```

---

## 装之前先看这两条

| 项目 | 当前值 | 意味着 |
|---|---|---|
| 架构 | **arm64（Apple Silicon）** | **Intel Mac 跑不了**，双击没反应或直接闪退 |
| 最低系统 | macOS 12.0（Monterey） | 更老的系统装不上 |
| 签名 | **ad-hoc 自签名** | 没有 Apple 公证，首次打开会被 Gatekeeper 拦 |
| 体积 | 约 170MB | 含完整 Python 运行时，不需要另装 Python |
| Bundle ID | `dev.assistant.research` | |
| 版本 | `1.0.0` | |

**确认自己是 Apple Silicon**：左上角  → 关于本机 → 芯片是「Apple M 系列」即是。
Intel Mac 暂时没有可用的构建（需要另一套 x86_64 的 Python 运行时才能打出来）。

---

## 安装

1. 把 `dist/ResearchAssistant.app` **拖进「应用程序」文件夹**。
   **必须先拖过去** —— 在下载目录里直接双击是不行的。
2. 首次打开大概率会被拦。见下一节。

---

## 「已损坏，无法打开」/「无法检查其是否包含恶意软件」

**这两句话是同一件事的两种文案。** 这是未签名应用的正常提示，
**不是文件真的损坏，也没有恶意软件。**

解除办法：

```bash
# 先拖进 /Applications 再执行这一条，在下载目录里执行无效
sudo xattr -cr "/Applications/ResearchAssistant.app"
```

**然后再双击一次。** 两条容易踩的坑：

- 命令执行完**不会自动打开**应用，之前那个弹窗也**不会自己消失**。
  很容易误以为没生效。
- 想确认命令是否奏效：

  ```bash
  xattr -l "/Applications/ResearchAssistant.app"
  ```

  **没有输出**就说明隔离属性已经清掉了。

> 换成有 Apple Developer 证书的正式签名 + 公证版本后，
> 以上步骤全部不需要。

---

## 怎么确认拿到的是哪一版

不用装就能查：

```bash
# 版本 / 最低系统 / Bundle ID
/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' \
  -c 'Print :LSMinimumSystemVersion' \
  -c 'Print :CFBundleIdentifier' \
  "dist/ResearchAssistant.app/Contents/Info.plist"

# 架构（应输出 arm64 或含 arm64）
lipo -archs "dist/ResearchAssistant.app/Contents/MacOS/ResearchAssistant"

# 签名类型（应输出 Signature=adhoc）
codesign -dv "dist/ResearchAssistant.app"
```

### 完整性校验

产物入库前必须过这道闸门，它会验产物的 `Info.plist` 是否覆盖源的全部键
（`NSPrincipalClass` / `NSAppTransportSecurity` 本地放行 / `LSMinimumSystemVersion` /
版本号），并验单文件没有超过 GitHub 的 100MB 硬限制：

```bash
python3 scripts/check_release_artifact.py
```

> 这道闸门不是形式。修复之前，PyInstaller 收到的是 Info.plist 的**路径字符串**
> 而不是解析好的 dict，`isinstance(self.info_plist, dict)` 判假 ⇒ 整段 merge
> **静默跳过** ⇒ 产出一个 `version=0.0.0`、丢掉 11 个键的壳，**构建全程零报错**。
> 详见 `packaging/macos/pyinstaller.spec` 里的 `_load_info_plist()`。

#### 「我拿到的这份完不完整？」

> **这里刻意没有 `SHA256SUMS-macOS.txt`。**
> 参考项目那种发布件是**单文件**（`.dmg` / `.exe` / `.AppImage`），
> `shasum -a 256 那个文件` 一条就够。我们的产物是 `.app` **目录**，
> 目录没有「一个摘要」这回事；硬凑一个形式上像的清单文件是**假的**，
> 查不出任何东西反而给人虚假的安全感。
>
> 真正的两道：
>
> 1. **产物是进 git 的** ⇒ 完整性由 git 自己的对象哈希保证，
>    `git fsck` 可验，不需要另造一套。
> 2. **来源可追溯**：构建时把当时 1516 个一手源码的 sha256 写进了产物里的
>    `Contents/Resources/SOURCE_MANIFEST.json`。在仓库里可以反查
>    「这份 .app 是不是用当前源码构建的」：
>
>    ```bash
>    # 源码改了但没重建 ⇒ 这里会列出变化的文件
>    PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -B -m pytest \
>      tests/e1/test_release_artifact_freshness.py -q -p no:cacheprovider
>    ```
>
>    它防的是「忘了重建」——真踩到过：入库的产物比源码旧了 8 个前端修复，
>    用户下载到的是一个修复都没进的版本，而后端改动它**根本看不见**
>    （核心后端 .py 被编译进 PYZ 归档，产物里没有可比对的散文件）。
>    ⚠️ 别把这句话读成「产物里一个 .py 都没有」（2026-10-03 实测纠正）：
>    `Contents/Resources/app/` 下**有 363 个 .py** —— `skills/*/B-*.py`（80+ 个
>    科研/办公 skill 的脚本）、`windows/`、`frontend/ui/`、`shortcuts/`。
>    PyInstaller 把它们当**数据文件**原样拷进去，因为 skill 是当脚本执行的。
>    只有核心后端（`indexer/`、`app/backend/`、`db/` 等）进了 PYZ。
>    ⇒ 判读办法：拿不准某个 .py 属于哪一类时，直接 `ls` 产物里那个路径，
>    别从「编译进 PYZ 了」推。
>    ⚠️ 局限：清单由构建脚本自己写入，手改它能让这道检查变绿。

---

## 自己重新构建

```bash
./packaging/macos/build_app.sh --clean    # 约 2-5 分钟
python3 scripts/check_release_artifact.py  # 必须通过
```

要求 Python 3.11：

```bash
/usr/bin/env python3.11 -m venv .venv
.venv/bin/pip install -r requirements-app.txt
.venv/bin/pip install pyinstaller
```

### 想打 DMG

```bash
make dmg
```

需要 `hdiutil`（macOS 自带）。**受限环境 / 沙箱里 `hdiutil create` 会报
「设备未配置」** —— 这时退回上传裸 `.app`。

### Windows / Linux

本机（macOS）打不出跨平台安装包。仓库里有构建脚本
（`packaging/windows/build_app.ps1`、`packaging/linux/build_appimage.sh`），
真正的产出在 `.github/workflows/release.yml` 的三平台矩阵里。

---

## 数据存在哪

打包成 .app 后，**不是**存在项目目录里，而是：

```
~/Library/Application Support/ResearchAssistant/
```

所以如果你之前在项目根用 `python3 scripts/ingest_dpr.py` 导过论文，
**那个库和 .app 读的不是同一个文件**。论文库为空时，界面会直接告诉你
该往哪个确切路径导入（`/api/papers/stats` 的 `db_path` 字段就是干这个的）。
