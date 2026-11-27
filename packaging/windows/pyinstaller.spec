# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for Windows — based on packaging/macos/pyinstaller.spec."""

import os
import sys

block_cipher = None

# Project root (parent of packaging/)
ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(SPEC)))

# Application config
APP_NAME = "Assistant"
APP_VERSION = "1.0.0"

# Hidden imports (PyInstaller cannot auto-detect dynamic imports)
# Base imports from macOS spec + Windows-specific additions
hidden_imports = [
    # Anthropic SDK
    "anthropic",
    "anthropic._client",
    "anthropic._errors",
    "anthropic._utils",
    "anthropic._models",
    "anthropic._tokenizer",
    "anthropic.lib",
    "anthropic.lib.chat",
    "anthropic.lib.chat_completions",
    "anthropic._beta",
    "anthropic._legacy_api",
    "anthropic.resources",
    "anthropic.resources.beta",
    "anthropic.resources.messages",
    "anthropic.resources.messages.beta",
    "anthropic.types",
    "anthropic.types.beta",
    "anthropic._api_requestor",
    # Pydantic
    "pydantic",
    "pydantic.main",
    "pydantic.fields",
    "pydantic.types",
    "pydantic_core",
    # HTTP
    "httpx",
    "httpx._client",
    "httpx._transports",
    "httpx._transports.default",
    "httpcore",
    "httpcore._sync",
    "httpcore._synchroni",
    "certifi",
    "charset_normalizer",
    "idna",
    "urllib3",
    "socksio",
    # PyQt5 (Windows UI backend)
    "PyQt5",
    "PyQt5.QtCore",
    "PyQt5.QtGui",
    "PyQt5.QtWidgets",
    "PyQt5.sip",
    # Pillow
    "PIL",
    "PIL.Image",
    "PIL.ImageTk",
    # Standard library
    "importlib.metadata",
    "importlib.metadata.version",
    "concurrent.futures",
    "json",
    "threading",
    "subprocess",
    "os.path",
    "pkg_resources",
    "pkg_resources.resource_string",
    # Project modules
    "app",
    "app.app",
    "app.backend",
    "app.backend.server",
    "app.backend.utils",
    "core",
    "core.app",
    "skills",
    "skills.registry",
    "memory",
    "memory.manager",
    "agents",
    "agents.orchestrator",
    "workflows",
    # Windows-specific standard library
    "winreg",
    "_winreg",
    "multiprocessing.popen_spawn_win32",
    "encodings",
    "encodings.idna",
    "encodings.utf_8",
    "encodings.ascii",
    "encodings.latin_1",
]

# Data files (resource packing)
datas = [
    # Project code modules
    (os.path.join(ROOT_DIR, "app"), "app"),
    (os.path.join(ROOT_DIR, "core"), "core"),
    (os.path.join(ROOT_DIR, "skills"), "skills"),
    (os.path.join(ROOT_DIR, "memory"), "memory"),
    (os.path.join(ROOT_DIR, "agents"), "agents"),
    (os.path.join(ROOT_DIR, "workflows"), "workflows"),
    # Config
    (os.path.join(ROOT_DIR, "config"), "config"),
    (os.path.join(ROOT_DIR, "prompts"), "prompts"),
]

# Binary files
binaries = []

# Collect all dependencies via PyInstaller hooks
from PyInstaller.utils.hooks import collect_all, collect_submodules

# Collect pydantic data
datas += collect_all("pydantic")
datas += collect_all("pydantic_core")

# Collect httpx
datas += collect_all("httpx")
datas += collect_all("httpcore")

# Collect anthropic
datas += collect_all("anthropic")

# Collect PyQt5
datas += collect_all("PyQt5")

# Collect PIL
datas += collect_all("PIL")

# Build Analysis — entry point is main.py at project root
a = Analysis(
    [os.path.join(ROOT_DIR, "main.py")],
    pathex=[ROOT_DIR],
    binaries=binaries,
    datas=datas,
    hiddenimports=hidden_imports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter",  # Not used on Windows (PyQt5 instead)
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

# Windows: onedir, windowed (no console)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=APP_NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,  # windowed mode — no console window
    disable_windowed_traceback=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=os.path.join(ROOT_DIR, "packaging", "windows", "icon.ico")
    if os.path.exists(os.path.join(ROOT_DIR, "packaging", "windows", "icon.ico"))
    else None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name=APP_NAME,
)
