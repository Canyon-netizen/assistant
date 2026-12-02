# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec — macOS .app 打包（Research Assistant / 科研助手）

跑法（别直接 `pyinstaller xxx.spec`，用 build_app.sh，它负责前置检查 + 图标 + 输出目录）：

    ./packaging/macos/build_app.sh --clean

设计约束（踩过的坑，写下来免得再犯）
------------------------------------
1. ROOT_DIR 必须从 spec 所在目录**上溯两级**才是项目根。
   旧版写 `os.path.dirname(os.path.abspath(SPEC))` 只上溯一级，拿到的是
   `packaging/macos/`，于是入口变成 `packaging/macos/app/app.py`（不存在），
   所有 datas 全部错位 —— 一跑就 fail，而且报错信息完全不指向真正原因。

2. 后端**不能**用子进程起。frozen 后 `sys.executable` 是 .app 自己的可执行文件，
   `sys.executable -m uvicorn` 等于给 GUI 传参数，会再弹一个窗口。
   app/app.py 里的 `_start_backend` 已经按 `is_frozen()` 分流成进程内线程，
   这里只管把 uvicorn 收干净。

3. 本项目大量**运行时动态 import**（server.py 里几十处函数体内 import、
   skills 按 YAML 的 module 字段反射、router_registry 用 glob 扫 *.py）。
   所以策略是：项目内包用 `collect_submodules` 兜底 + 目录再作为 datas 带一份，
   两者都要 —— 缺 datas 则 glob 扫不到 .py，缺 hiddenimports 则无法 import。

4. 资源目录（frontend / yaml 模板 / i18n / 图标）必须进 datas，
   StaticFiles 和 yaml.safe_load 都是按真实路径读的。
"""
import importlib.util
import os
import plistlib
import sys

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

# ── 路径：spec 在 packaging/macos/，上溯两级 = 项目根 ──
SPEC_DIR = os.path.dirname(os.path.abspath(SPEC))
ROOT_DIR = os.path.abspath(os.path.join(SPEC_DIR, "..", ".."))
print(f"[spec] SPEC_DIR = {SPEC_DIR}")
print(f"[spec] ROOT_DIR = {ROOT_DIR}")
assert os.path.isfile(os.path.join(ROOT_DIR, "app", "app.py")), \
    f"ROOT_DIR 算错了：{ROOT_DIR}/app/app.py 不存在"

APP_NAME = "ResearchAssistant"          # bundle 目录名（保持 ASCII，避免工具链问题）
BUNDLE_IDENTIFIER = "dev.assistant.research"
ICON_PATH = os.path.join(SPEC_DIR, "icon.icns")
INFO_PLIST = os.path.join(SPEC_DIR, "Info.plist")
ENTITLEMENTS = os.path.join(SPEC_DIR, "entitlements.plist")


def _load_info_plist(path):
    """读成 **dict** 再交给 BUNDLE 的 info_plist=。

    ⚠️ 这里不是「读个 plist 这么写比较自然」，是踩出来的：
    PyInstaller 6.22.3 的 BUNDLE.assemble() 末尾是

        if isinstance(self.info_plist, dict) and self.info_plist:
            info_plist_dict.update(self.info_plist)

    它要的是**已经解析好的 dict**，不是路径字符串。传字符串进去
    isinstance 判假 ⇒ 整段 merge 被跳过 ⇒ 静默退回 PyInstaller 的默认
    9 键模板，项目 Info.plist 的 11 个键一个都进不去。

    后果不是「少了点好看的信息」，而是丢了这几个要命的：
      NSPrincipalClass=NSApplication  → GUI 根类
      NSAppTransportSecurity.NSAllowsLocalNetworking=True
                                       → 后端要 fetch 127.0.0.1:7860，丢了可能被 ATS 拦
      LSMinimumSystemVersion=12.0     → 装到不支持的系统上，失败得很晚
      CFBundleShortVersionString      → 退回 "0.0.0"（见下）

    另外 CFBundleShortVersionString 是 BUNDLE 用
    `version` kwarg（默认 "0.0.0"）先写进模板的，随后被 merge 覆盖。
    所以只要 merge 生效，源里的版本号就能覆盖 0.0.0；不传 version kwarg 也没事。

    失败一律 raise，不给静默兜底：写 `else None` 的那版，症状是
    「构建成功、app 也能启动，只是版本号是 0.0.0」，没有任何报错指向真因。
    """
    if not os.path.isfile(path):
        raise FileNotFoundError(
            f"Info.plist 不存在：{path}\n"
            f"  它决定 NSPrincipalClass / ATS 本地放行 / 最低系统版本，"
            f"缺了会静默产出一个 0.0.0 的壳。不要改成静默跳过。"
        )
    with open(path, "rb") as fh:
        data = plistlib.load(fh)
    if not isinstance(data, dict) or not data:
        raise ValueError(f"Info.plist 解析结果不是非空 dict：{path} -> {data!r}")
    return data


INFO_PLIST_DATA = _load_info_plist(INFO_PLIST)

# ── 项目内包：运行时动态 import 的重灾区，全部兜底收集 ──
PROJECT_PACKAGES = [
    "app", "core", "skills", "agents", "memory", "workflows",
    "db", "indexer", "telemetry", "training", "sandbox", "plugin_sdk", "prompts",
    "reading", "mcp_server", "recommend", "router", "executors", "workflow_editor",
]

hidden_imports = []
for pkg in PROJECT_PACKAGES:
    # collect_submodules 会把 tests 子包一起收进来（纯浪费体积，还会引入
    # 测试专用依赖）。这里按名字过滤掉。
    for mod in collect_submodules(pkg):
        parts = mod.split(".")
        if any(p in ("tests", "test") for p in parts):
            continue
        if parts[-1].startswith("test_") or parts[-1].endswith("_test"):
            continue
        hidden_imports.append(mod)

# uvicorn：loop / protocol / lifespan 全是按字符串在运行期 import 的，
# 静态分析只能看到顶层 uvicorn，漏了就是启动时 ModuleNotFoundError
hidden_imports += [
    "uvicorn",
    "uvicorn.loops",
    "uvicorn.loops.auto",
    "uvicorn.loops.asyncio",
    "uvicorn.protocols",
    "uvicorn.protocols.http",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.http.httptools_impl",
    "uvicorn.protocols.websockets",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.protocols.websockets.websockets_impl",
    "uvicorn.protocols.websockets.websockets_sansio_impl",
    "uvicorn.lifespan",
    "uvicorn.lifespan.on",
    "uvicorn.lifespan.off",
    "uvicorn.logging",
    "uvicorn.importer_wsgi",
    # fastapi / starlette
    "fastapi",
    "fastapi.routing",
    "fastapi.staticfiles",
    "fastapi.responses",
    "fastapi.middleware.cors",
    "starlette",
    "starlette.staticfiles",
    "starlette.responses",
    "starlette.routing",
    "starlette.middleware.cors",
    "starlette.websockets",
    "anyio",
    # pydantic v2（core 扩展是二进制，必须显式）
    "pydantic",
    "pydantic.main",
    "pydantic.fields",
    "pydantic_core",
    "pydantic_core._pydantic_core",
    # HTTP 栈
    "httpx",
    "httpcore",
    "httpcore._sync",
    "httpcore._async",
    "h11",
    "certifi",
    "idna",
    "anyio._backends._asyncio",
    # pywebview：macOS 走 Cocoa/WKWebView 后端，pyobjc 绑定是运行期动态加载的
    "webview",
    "webview.platforms.cocoa",
    "webview.screens",
    "objc",
    "Foundation",
    "AppKit",
    "WebKit",
    "JavaScriptCore",
    "Quartz",
    # 其它运行期才会 import 的
    "yaml",
    "sqlite3",
    "fitz",              # PyMuPDF（pdf_parser / indexer 在函数体内 import）
    "pymupdf",
    "psutil",            # 资源监控（degradation / health 在函数体内 import）
    "websockets",        # app/backend/ws.py
    "uvicorn.logging",
    "importlib.metadata",
    # 论文对比 / 组会 PPT / 引用核查 / 以文拓文 / Idea 验证
    "pptx",
    "lxml",
    "lxml.etree",
    "lxml._elementpath",
    "defusedxml",
    "defusedxml.minidom",
    "defusedxml.ElementTree",
    "PIL",
    "PIL.Image",
    "PIL.ImageOps",
    "PIL.ImageDraw",
    "PIL.ImageFont",
    "pypdf",
    "numpy",
    "requests",
    "dateutil",
    "dateutil.parser",
    "python_multipart",
]


# ── 资源目录：按真实路径读的那些，缺了功能直接降级甚至报错 ──
# skills 必须整目录带（router_registry glob *.py + registry 读 yaml）
# prompts/data、workflows/templates 同理
DATA_DIRS = [
    "app/frontend",
    "app/assets",
    "app/i18n",
    "app/backend/data",
    "app/shortcuts",
    "app/windows",
    "app/accessibility",
    "app/integration",
    "app/onboarding",
    "app/skills",
    "skills",
    "prompts/data",
    "workflows/templates",
    "config",
    "agents/designer",
]

# ── datas 收集：整棵树，但要**剔掉构建垃圾** ──────────────────────
#
# ⚠ 2026-10-04 修。原来是 `datas.append((src, rel))` —— 整棵目录树原样拷，
#   `__pycache__` 跟着一起进产物。实测后果（不是推测，是 `git ls-files` 数出来的）：
#     `git ls-files | grep -c '\.pyc$'` = **175**
#   175 个 `.pyc` 被提交进了仓库，其中 89 个是 `skills/tests/` 的**测试字节码**。
#
#   三条代价，逐条都真实发生过：
#   ① `git status` 永远脏 → 2026-10-04 我用 `git add dist/…` 只想要本笔构建产物，
#      结果把 89 个未跟踪 `.pyc` 一起扫进提交（`git add <目录>` 在该目录内
#      与 `git add -A` 无差别）。
#   ② 产物里多出 175 个「只会被拒绝」的文件。实测产物里那份
#      `skills/__pycache__/pdf_parser.cpython-311.pyc` 头部记录的源 size 是
#      **30214**，而并排的 `pdf_parser.py` 是 **32471** 字节 ⇒ 每次都被
#      Python 的字节码校验判为过期并重编译。它不遮蔽源码，但它是纯负债。
#   ③ `.gitignore` 第 8-9 行的 `__pycache__/` 与 `*.pyc` 对 bundle 内部无效
#      （注释里自己记着「这类规则会顺着路径前缀命中 bundle 内部」），
#      所以是靠 force-add 进去的 —— 那正是「绕过 ignore 是有意的」这条纪律的破口。
#
#   ⚠ 判定式只有 (mtime 秒级整数, 字节长度)，**不看内容**。所以
#     「等长 + 同秒」的 .pyc 是能遮蔽 .py 的 —— `896b597` 那笔就是它。
#     今天没发生是因为那份 .pyc 的长度已经对不上，不是机制在保护我们。
#
# `.DS_Store` 同理：Finder 会随时在源目录里造它，进了产物就是「同一个构建
# 两次得到的文件不一样」，那种不确定性比多几 KB 更麻烦。
_DROP_DIRS = {"__pycache__", ".git", ".pytest_cache", ".mypy_cache", ".DS_Store"}
_DROP_SUFFIX = (".pyc", ".pyo", ".DS_Store")
_DROP_FILES = {"skills/registry.json"}  # 运行时生成的机器缓存不进签名包。


def _add_data_tree(src: str, rel: str):
    """把 `src` 整棵树加进 datas，剔掉 `__pycache__` / `*.pyc` / `.DS_Store`。

    逐文件加而不是整目录加：PyInstaller 的 `(src, dest)` 二元组是「整目录拷」，
    没有排除项（`Tree()` 有，但它在 spec 里的语义与 `datas` 不同名，容易看错）。
    逐文件列出来是显式的，剔了什么在代码里看得见。
    """
    kept = 0
    for dirpath, dirnames, filenames in os.walk(src):
        dirnames[:] = [d for d in sorted(dirnames) if d not in _DROP_DIRS]
        dest_dir = os.path.relpath(dirpath, ROOT_DIR)
        for fn in sorted(filenames):
            rel_file = os.path.relpath(os.path.join(dirpath, fn), ROOT_DIR).replace(os.sep, "/")
            if fn in _DROP_DIRS or fn.endswith(_DROP_SUFFIX) or rel_file in _DROP_FILES:
                continue
            datas.append((os.path.join(dirpath, fn), dest_dir))
            kept += 1
    print(f"[spec] {rel}: 收 {kept} 个文件（已剔 __pycache__/*.pyc/.DS_Store）")


datas = []
for rel in DATA_DIRS:
    src = os.path.join(ROOT_DIR, rel)
    if not os.path.isdir(src):
        print(f"[spec] ⚠️  跳过不存在的目录: {rel}")
        continue
    _add_data_tree(src, rel)
    # 顺手把第三方包的数据文件也带上（证书、yaml 模板等）

# 单文件资源：db/__init__.py:14 按 `Path(__file__).parent / "schema.sql"` 读，
# frozen 后模块在 PYZ 里没有 __file__ 同级的 .sql，必须显式作为数据带上
DATA_FILES = [
    ("db/schema.sql", "db"),
]
for rel, dest in DATA_FILES:
    src = os.path.join(ROOT_DIR, rel)
    if os.path.isfile(src):
        datas.append((src, dest))
    else:
        print(f"[spec] ⚠️  跳过不存在的文件: {rel}")

datas += collect_data_files("certifi")
datas += collect_data_files("pydantic")
datas += collect_data_files("webview")
if importlib.util.find_spec("pptx") is not None:
    hidden_imports += collect_submodules("pptx")
    datas += collect_data_files("pptx")
if importlib.util.find_spec("mcp") is not None:
    hidden_imports += collect_submodules(
        "mcp", filter=lambda name: name != "mcp.cli" and not name.startswith("mcp.cli.")
    )
    datas += collect_data_files("mcp")
if importlib.util.find_spec("lark_oapi") is not None:
    hidden_imports += ["lark_oapi", "lark_oapi.ws", "lark_oapi.ws.client", "Crypto", "Crypto.Cipher.AES"]
    datas += collect_data_files("lark_oapi")

# ModelScope SDK：模型市场的「下载」能力依赖它 —— 只有 HTTP 模式时搜索能用、
# 下载会直接失败。这包全是运行期动态 import（hub/api 走内部插件机制），
# 静态分析只能看到顶层，所以显式整包收集。
#
# 只收 hub 相关的子包：modelscope.trainers.* 会 import torch，而本项目不需要训练
# 功能，装 torch 得好几个 GB。收全量会拉进 trainers 触发一堆 torch 缺失告警。
if importlib.util.find_spec("modelscope") is not None:
    _ms_mods = collect_submodules("modelscope")
    hidden_imports += [m for m in _ms_mods
                       if not any(s in m for s in (".trainers", ".cv", ".mmcv", ".aigc"))]
    datas += collect_data_files("modelscope")
    print(f"[spec] 已收集 modelscope SDK（{len(_ms_mods)} 个模块，跳过 trainers/cv）")
else:
    print("[spec] ⚠️  未安装 modelscope SDK：模型市场只能搜索、不能下载")

# ── 明确排除：项目没用到的东西，别让它们进包（省体积 + 少一类打包期崩溃）──
# 只排第三方/重量级包。**不要**排标准库：很多库（starlette/httpx/email 解析…）
# 运行期会 import email / unittest 之类的模块，排掉会变成启动即崩，
# 而且这类"省下"的体积只有几 MB，不值得冒风险。
excludes = [
    "anthropic", "openai", "google", "cohere", "tiktoken", "transformers",
    "torch", "tensorflow", "jax",
    "tkinter",          # 项目零引用
    "IPython", "notebook", "jupyter",
    "pytest", "_pytest", "nose",
    "matplotlib",       # 只在可选 skill 里用，打包后缺失即降级
    "setuptools", "pip", "wheel",
    "xmlrpc", "pydoc_data",
]

block_cipher = None

a = Analysis(
    [os.path.join(ROOT_DIR, "app", "app.py")],
    pathex=[ROOT_DIR],
    binaries=[],
    datas=datas,
    hiddenimports=hidden_imports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    # python-pptx 在 pptx/oxml/__init__.py 和 pptx/shapes/shapetree.py 中通过
    # os.path.join(thisdir, "..", "templates", ...) 按真实磁盘目录加载 notes.xml 等模板；
    # 若 pptx 被压进 PYZ，macOS 下不存在 pptx/oxml/ 实体目录会导致 ../templates 解析报 ENOENT。
    module_collection_mode={"pptx": "py"},
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=APP_NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,          # upx 会增加签名/解压问题，且 macOS 上收益很小
    console=False,      # GUI 模式：双击不弹终端窗口（日志走 <数据根>/logs/app.log）
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=ENTITLEMENTS if os.path.exists(ENTITLEMENTS) else None,
    icon=ICON_PATH if os.path.exists(ICON_PATH) else None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name=APP_NAME,
)

app_bundle = BUNDLE(
    coll,
    name=f"{APP_NAME}.app",
    icon=ICON_PATH if os.path.exists(ICON_PATH) else None,
    bundle_identifier=BUNDLE_IDENTIFIER,
    info_plist=INFO_PLIST_DATA,
    entitlements_file=ENTITLEMENTS if os.path.exists(ENTITLEMENTS) else None,
)
