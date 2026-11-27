"""app.installer — ollama/ModelScope 安装 + 模型拉取 + 平台 helper。"""
from .ollama import (
    check_status,
    install_ollama,
    auto_install_supported,
    find_ollama_exe,
    pull_model,
    resolve_model_tag,
    generate_install_script,
    setup_modelscope_model,
    is_modelscope_only,
    MACOS_ZIP_URL,
    OllamaStatus,
    PullProgress,
    InstallProgress,
    InstallResult,
)
from .modelscope import (
    list_models,
    download_model,
    convert_to_ollama,
    resolve_ollama_tag,
    ModelScopeModel,
)

__all__ = [
    # ollama
    "check_status",
    # ⚠ 2026-10-06 新增：这三个是**真的执行安装**的那条路。
    #   在此之前本模块只会检测 + 给文字指引，名字叫 installer 却从不安装。
    "install_ollama",
    "auto_install_supported",
    "find_ollama_exe",
    "pull_model",
    "resolve_model_tag",
    "generate_install_script",
    "setup_modelscope_model",
    "is_modelscope_only",
    "MACOS_ZIP_URL",
    "OllamaStatus",
    "PullProgress",
    "InstallProgress",
    "InstallResult",
    # modelscope
    "list_models",
    "download_model",
    "convert_to_ollama",
    "resolve_ollama_tag",
    "ModelScopeModel",
]