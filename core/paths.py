"""core.paths — 运行期路径解析：把「只读代码资源」和「可写数据」分开。

为什么需要这个模块
------------------
开发态下两种路径都落在项目根下面，所以早期代码到处写
``APP_ROOT / "memory_store" / "config.json"`` 也能跑。但打包成 .app 之后：

- **只读资源**（frontend HTML / prompts YAML / skills 模板）在 bundle 内部，
  跟着 ``sys._MEIPASS`` 走；
- **可写数据**（memory_store / papers.db / logs / profiles / monitor.json）
  **不能**写在 bundle 里 —— .app 可能装在 /Applications（无写权限），
  而且每次升级覆盖 bundle 都会把用户的记忆、论文库、配置一起抹掉。

所以这里给两个函数，全仓统一走它们：

    resource_root()  → 只读代码资源根（frozen 时 = sys._MEIPASS）
    data_root()      → 可写数据根（frozen 时 = ~/Library/Application Support/...）

开发态（未 frozen）两者行为和以前**完全一致**：
``resource_root()`` = 项目根，``data_root()`` = 项目根/memory_store。
所以本改造对现有测试和 dev 流程零影响。

覆盖优先级：
    1. 环境变量 ``ASSISTANT_DATA_DIR``（测试 / 多实例 / 便携模式都靠它）
    2. frozen → 系统标准用户数据目录
    3. 开发态 → ``<项目根>/memory_store``
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

# 应用标识（决定用户数据目录名，也用于 bundle 内部路径）
APP_NAME = "ResearchAssistant"

# 显式指定数据目录的环境变量优先级最高
DATA_DIR_ENV = "ASSISTANT_DATA_DIR"


def is_frozen() -> bool:
    """是否跑在 PyInstaller 打包环境里。"""
    return bool(getattr(sys, "frozen", False))


def resource_root() -> Path:
    """只读代码资源根：frontend / prompts / skills 模板等。

    frozen  → ``sys._MEIPASS``（PyInstaller 解包出来的只读资源目录）
    开发态  → 项目根（本文件的上一级）
    """
    if is_frozen():
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass)
    return Path(__file__).resolve().parents[1]


def _default_user_data_dir() -> Path:
    """按平台给一个标准的「用户可写」目录。"""
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_NAME
    if sys.platform.startswith("win"):
        base = os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming")
        return Path(base) / APP_NAME
    base = os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share")
    return Path(base) / APP_NAME


def data_root() -> Path:
    """可写数据根：memory_store / papers.db / logs / profiles / 配置。

    - 设了 ``ASSISTANT_DATA_DIR`` → 用它（测试、多实例、便携模式）
    - frozen → 系统用户数据目录（不写进 .app，升级不丢数据）
    - 开发态 → ``<项目根>/memory_store``（和历史行为一致）
    """
    override = os.environ.get(DATA_DIR_ENV)
    if override:
        return Path(override).expanduser()

    if is_frozen():
        return _default_user_data_dir()

    return resource_root() / "memory_store"


def ensure_data_root() -> Path:
    """确保数据根存在，返回它。创建失败不抛（降级优先，让上层自己报错）。"""
    root = data_root()
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return root


def data_path(*parts: str) -> Path:
    """``data_path("logs", "app.log")`` → 数据根下的 logs/app.log。"""
    return data_root().joinpath(*parts)


def resource_path(*parts: str) -> Path:
    """``resource_path("app", "frontend")`` → 资源根下的 app/frontend。"""
    return resource_root().joinpath(*parts)
