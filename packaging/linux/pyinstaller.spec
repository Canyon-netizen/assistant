# -*- mode: python ; coding: utf-8 -*-
"""Linux onedir 打包，资源收集与 macOS / Windows spec 保持一致。"""

import importlib.util
import os

from PyInstaller.utils.hooks import (
    collect_data_files,
    collect_dynamic_libs,
    collect_submodules,
)

SPEC_DIR = os.path.dirname(os.path.abspath(SPEC))
ROOT_DIR = os.path.abspath(os.path.join(SPEC_DIR, "..", ".."))
assert os.path.isfile(os.path.join(ROOT_DIR, "app", "app.py")), (
    f"ROOT_DIR 算错了：{ROOT_DIR}/app/app.py 不存在"
)

APP_NAME = "assistant"
ICON_PATH = os.path.join(ROOT_DIR, "app", "assets", "icon.png")

PROJECT_PACKAGES = [
    "app", "core", "skills", "agents", "memory", "workflows",
    "db", "indexer", "telemetry", "training", "sandbox", "plugin_sdk", "prompts",
    "reading", "mcp_server", "recommend", "router", "executors", "workflow_editor",
]


def _is_runtime_module(name):
    return not any(
        part in {"test", "tests"} or part.startswith("test_") or part.endswith("_test")
        for part in name.split(".")
    )


hidden_imports = [
    # uvicorn 在运行期按字符串加载 loop、protocol 和 lifespan。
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
    "anyio._backends._asyncio",
    # pydantic v2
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
    # Linux 桌面端 PyWebView 后端（Qt / GTK）
    "webview",
    "webview.platforms.qt",
    "webview.platforms.gtk",
    "webview.screens",
    # 其它运行期动态导入依赖
    "yaml",
    "sqlite3",
    "fitz",
    "pymupdf",
    "psutil",
    "websockets",
    "importlib.metadata",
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
for pkg in PROJECT_PACKAGES:
    hidden_imports += collect_submodules(pkg, filter=_is_runtime_module)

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
DATA_FILES = [
    ("db/schema.sql", "db"),
]

_DROP_DIRS = {"__pycache__", ".git", ".pytest_cache", ".mypy_cache", ".DS_Store"}
_DROP_SUFFIX = (".pyc", ".pyo", ".DS_Store")
_DROP_FILES = {"skills/registry.json"}


def _add_data_tree(src, rel):
    for dirpath, dirnames, filenames in os.walk(src):
        dirnames[:] = [d for d in sorted(dirnames) if d not in _DROP_DIRS]
        dest_dir = os.path.relpath(dirpath, ROOT_DIR)
        for fn in sorted(filenames):
            rel_file = os.path.relpath(os.path.join(dirpath, fn), ROOT_DIR).replace(os.sep, "/")
            if fn in _DROP_DIRS or fn.endswith(_DROP_SUFFIX) or rel_file in _DROP_FILES:
                continue
            datas.append((os.path.join(dirpath, fn), dest_dir))


datas = []
for rel in DATA_DIRS:
    src = os.path.join(ROOT_DIR, rel)
    if os.path.isdir(src):
        _add_data_tree(src, rel)

for rel, dest in DATA_FILES:
    src = os.path.join(ROOT_DIR, rel)
    if os.path.isfile(src):
        datas.append((src, dest))

for pkg in ("certifi", "pydantic", "webview"):
    datas += collect_data_files(pkg)
binaries = collect_dynamic_libs("webview")

if importlib.util.find_spec("PyQt5") is not None:
    hidden_imports += collect_submodules("PyQt5", filter=_is_runtime_module)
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
if importlib.util.find_spec("modelscope") is not None:
    hidden_imports += collect_submodules(
        "modelscope",
        filter=lambda name: not any(
            part in {"trainers", "cv", "mmcv", "aigc"} for part in name.split(".")
        ),
    )
    datas += collect_data_files("modelscope")

excludes = [
    "anthropic", "openai", "google", "cohere", "tiktoken", "transformers",
    "torch", "tensorflow", "jax",
    "tkinter",
    "IPython", "notebook", "jupyter",
    "pytest", "_pytest", "nose",
    "matplotlib",
    "PyQt6", "PySide2", "PySide6",
    "setuptools", "pip", "wheel",
    "xmlrpc", "pydoc_data",
]

a = Analysis(
    [os.path.join(ROOT_DIR, "app", "app.py")],
    pathex=[ROOT_DIR],
    binaries=binaries,
    datas=datas,
    hiddenimports=hidden_imports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    # python-pptx 用源码目录作为相对路径基准加载模板。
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
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    icon=ICON_PATH if os.path.isfile(ICON_PATH) else None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name=APP_NAME,
)
