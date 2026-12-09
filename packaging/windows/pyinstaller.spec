# -*- mode: python ; coding: utf-8 -*-
"""Windows onedir 打包，资源收集与 macOS spec 保持一致。"""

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

APP_NAME = "Assistant"
APP_VERSION = "2.1.0"
NEXUS_BACKEND = os.environ.get("NEXUS_WINDOWS_BACKEND_BUILD") == "1"
OUTPUT_NAME = "Nexus" if NEXUS_BACKEND else APP_NAME
ICON_PATH = os.path.join(SPEC_DIR, "icon.ico")

PROJECT_PACKAGES = [
    "app", "core", "skills", "agents", "memory", "workflows",
    "db", "indexer", "telemetry", "training", "sandbox", "prompts",
    "reading", "mcp_server", "recommend", "router", "executors",
]


def _is_runtime_module(name):
    return not any(
        part in {"test", "tests"} or part.startswith("test_") or part.endswith("_test")
        for part in name.split(".")
    )


hidden_imports = [
    # uvicorn 在运行期按字符串加载 loop、protocol 和 lifespan。
    "uvicorn", "uvicorn.loops", "uvicorn.loops.auto", "uvicorn.loops.asyncio",
    "uvicorn.protocols", "uvicorn.protocols.http",
    "uvicorn.protocols.http.auto", "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.http.httptools_impl", "uvicorn.protocols.websockets",
    "uvicorn.protocols.websockets.auto", "uvicorn.protocols.websockets.websockets_impl",
    "uvicorn.protocols.websockets.websockets_sansio_impl",
    "uvicorn.lifespan", "uvicorn.lifespan.on", "uvicorn.lifespan.off", "uvicorn.logging",
    "fastapi", "fastapi.routing", "fastapi.staticfiles", "fastapi.responses",
    "fastapi.middleware.cors", "starlette", "starlette.staticfiles", "starlette.responses",
    "starlette.routing", "starlette.middleware.cors", "starlette.websockets",
    "anyio", "anyio._backends._asyncio", "pydantic", "pydantic.main", "pydantic.fields",
    "pydantic_core", "pydantic_core._pydantic_core",
    "httpx", "httpcore", "httpcore._sync", "httpcore._async",
    "h11", "certifi", "idna", "yaml", "sqlite3", "fitz", "pymupdf", "psutil",
    "websockets", "importlib.metadata", "pptx", "lxml", "lxml.etree", "lxml._elementpath",
    "defusedxml", "defusedxml.minidom", "defusedxml.ElementTree", "PIL", "PIL.Image",
    "PIL.ImageOps", "PIL.ImageDraw", "PIL.ImageFont", "pypdf", "numpy", "requests",
    "dateutil", "dateutil.parser", "python_multipart",
    # Windows 使用 WinForms 和 Edge WebView2，通过 pythonnet 加载 .NET 程序集。
    "webview", "webview.platforms.edgechromium", "webview.platforms.winforms",
    "webview.screens", "clr", "pythonnet", "winreg", "_winreg",
    "multiprocessing.popen_spawn_win32",
]
for pkg in PROJECT_PACKAGES:
    hidden_imports += collect_submodules(pkg, filter=_is_runtime_module)

# 这些资源按真实路径访问。技能路由还需要扫描 skills 下的 .py 文件。
DATA_DIRS = [
    "app/assets", "app/i18n", "app/backend/data", "app/shortcuts",
    "app/windows", "app/accessibility", "app/integration", "app/onboarding",
    "app/skills", "skills", "prompts/data", "workflows/templates", "config",
    "agents/designer",
]
_DROP_NAMES = {"__pycache__", ".git", ".pytest_cache", ".mypy_cache", ".DS_Store"}


def _add_data_tree(rel):
    for dirpath, dirnames, filenames in os.walk(os.path.join(ROOT_DIR, rel)):
        dirnames[:] = sorted(name for name in dirnames if name not in _DROP_NAMES)
        dest = os.path.relpath(dirpath, ROOT_DIR)
        for name in sorted(filenames):
            if name in _DROP_NAMES or name.endswith((".pyc", ".pyo")):
                continue
            if dest == "skills" and name == "registry.json":
                continue
            datas.append((os.path.join(dirpath, name), dest))


datas = [(os.path.join(ROOT_DIR, "db", "schema.sql"), "db")]
for rel in DATA_DIRS:
    _add_data_tree(rel)

for pkg in ("certifi", "pydantic", "webview"):
    datas += collect_data_files(pkg)
binaries = collect_dynamic_libs("webview")

if importlib.util.find_spec("pythonnet") is not None:
    datas += collect_data_files("pythonnet")
    binaries += collect_dynamic_libs("pythonnet")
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
    # 模型市场需要 hub，跳过会加载训练和视觉依赖的子包。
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
    "PyQt5", "PyQt6", "PySide2", "PySide6",
    "setuptools", "pip", "wheel",
    "xmlrpc", "pydoc_data",
]

a = Analysis(
    [os.path.join(ROOT_DIR, "app", "app.py")],
    pathex=[ROOT_DIR],
    binaries=binaries,
    datas=datas,
    hiddenimports=hidden_imports,
    excludes=excludes,
    # python-pptx 用源码目录作为相对路径基准加载模板。
    module_collection_mode={"pptx": "py"},
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=OUTPUT_NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=NEXUS_BACKEND,
    disable_windowed_traceback=False,
    icon=ICON_PATH if os.path.isfile(ICON_PATH) else None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name=OUTPUT_NAME,
)
