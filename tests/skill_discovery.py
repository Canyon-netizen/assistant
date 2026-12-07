"""技能发现：**全仓唯一一份**「哪些模块算技能」的判定。

## 为什么要有这一份（2026-10-22 实测）

⚠⚠ **同一把尺子曾经有四份抄本**：

    tests/test_skill_auto.py          :196
    tests/test_skill_metadata.py      : 26
    tests/test_skill_cli.py           : 31
    tests/test_skill_serialization.py : 27

四份**逐字相同**的排除集（`{"__init__", "cli", ..., "_sandbox_runtime"}`），
四份**逐字相同**的扫描逻辑（`glob("*.py")` + 排除 + `_` 前缀）。

⇒ ⇒ 抄本之间**必然会漂**：改一处忘了改三处 ⇒ ⇒ 四道判据就会对
「同一个技能目录」给出**不同的答案** ⇒ ⇒ 而**没有一道判据会发现这件事**
（它们各自都自洽）。

⚖ 判别式：**尺子分家时，「四道判据都绿」是最危险的信号** ——
它意味着这四道判据其实在看**四个不同的目录**。

⇒ ⇒ 本模块是那**一份**尺子；上面四个文件改为 `from tests.skill_discovery import ...`。

## 契约：`skills/` 下什么算「技能」

一条技能的形状是三件套：

    skills/<name>.py   ← 实现
    skills/<name>.yaml ← 元数据（`tests/test_skill_metadata.py` 钉）
    def run(...)       ← 入口（`tests/test_skill_auto.py` 钉）

⇒ ⇒ **`skills/` 下不以 `_` 开头、又没有同名 yaml 的模块，就不是技能**
⇒ ⇒ 那种模块**不该待在 `skills/` 下**（第三十三轮把三个这样的模块挪去了 `core/`）。

⚖⚠ **但 `skills/` 里确实有一些不是技能的模块** —— 它们是**路由层**与**包自身**的零件：

| 模块 | 为什么它不是技能 |
|---|---|
| `__init__` | 包入口，导出本包公开 API |
| `cli` | 命令行入口（console_scripts 的落点） |
| `registry` | 读 `skills/registry.yaml` 的注册表（C4 技能注册表） |
| `router` | 技能路由接口 + `LLMClient` |
| `router_registry` | 路由注册表（扫 `skills/` 目录做自动发现） |
| `executor` | C-032 链式执行器（**路由层**，不是技能） |
| `router_extensions` | C-033~C-040 依赖图/反馈学习等子模块（**路由层**，不是技能） |
| `_sandbox_runtime` | 进程级沙箱运行时（内部模块，按 `_` 前缀约定） |

⇒ ⇒ 这份名单是**登记在案的例外**，不是「随便加的名字」：
守卫 `tests/repo_hygiene/test_skills_dir_contract.py` 把它**冻结**，
**新增一条要改两处**（这里 + 守卫里那份冻结清单）并写清理由。

⚖⚠ **`_sandbox_runtime` 两条都占**：它既在名单里，又天然被 `_` 前缀规则排除
⇒ ⇒ 名单记的是「**它不是技能**」这个事实，前缀规则是另一道保险。

## 用法

    from tests.skill_discovery import get_skill_modules
    for name in get_skill_modules():
        ...
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

#: 仓库根目录（`tests/` 的上一级）。
ROOT = Path(__file__).resolve().parents[1]

#: 技能目录。
SKILLS_DIR = ROOT / "skills"

#: 8 大规范技能领域子包。
SKILL_DOMAINS = (
    "code",
    "data",
    "finance",
    "math",
    "media",
    "network",
    "office",
    "research",
)

#: `skills/` 下**不是技能**的模块 —— 每一行都要写清「为什么它不是技能」。
#:
#: ⚠⚠ 这是一份**登记在案的例外清单**，不是「随便加的名字」：
#: 守卫 `tests/repo_hygiene/test_skills_dir_contract.py` 冻结了它 ⇒
#: ⇒ 新增一条**必须**同时改守卫里那份冻结清单，并写清理由。
NON_SKILL_MODULES: Dict[str, str] = {
    "__init__": "包入口：导出本包的公开 API，不是技能",
    "cli": "命令行入口：console_scripts 的落点，不是技能",
    "registry": "读 skills/registry.yaml 的注册表（C4 技能注册表），不是技能",
    "router": "技能路由接口 + LLMClient（路由层），不是技能",
    "router_registry": "路由注册表：扫 skills/ 目录做自动发现（路由层），不是技能",
    "executor": "C-032 链式执行器（路由层），不是技能",
    "router_extensions": "C-033~C-040 依赖图/反馈学习等子模块（路由层），不是技能",
    "_sandbox_runtime": "进程级沙箱运行时（内部模块，按 `_` 前缀约定），不是技能",
}


#: 技能元数据 yaml 的**必需字段**。
#:
#: ⚖ 这份清单是「**这是不是一个技能的元数据**」的判据 ——
#: `tests/test_skill_metadata.py` 用它验技能，守卫 `test_skills_dir_contract.py`
#: 用它判「排除集里那个模块是不是**偷偷藏着**一个真技能」⇒ ⇒ **同一把尺子**。
REQUIRED_FIELDS = ["name", "description", "version"]


def is_skill_metadata(path: Path) -> bool:
    """这份 yaml 是不是**某个技能的元数据**（而不是清单、别的说明、或空文件）。

    ⚖ 判据：必需字段齐全（`REQUIRED_FIELDS`）。
    ⚖⚠ 为什么要有这个判别：`skills/registry.yaml` **也**叫一个 yaml，
    但它是**清单**（`{version, description, skills: [...]}`，缺 `name`）
    ⇒ ⇒ 「有同名 yaml ⇒ 是技能」是**错的** ⇒ ⇒ 必须看**内容**。
    """
    try:
        import yaml
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except Exception:
        return False
    if not isinstance(data, dict):
        return False
    return all(data.get(field) for field in REQUIRED_FIELDS)


def get_skill_module_map() -> Dict[str, str]:
    """返回 `{skill_name: dotted_module_path}`（覆盖根目录与 8 大领域子包）。"""
    excluded = set(NON_SKILL_MODULES)
    mapping: Dict[str, str] = {}
    for f in SKILLS_DIR.glob("*.py"):
        name = f.stem
        if name not in excluded and not name.startswith("_"):
            mapping[name] = f"skills.{name}"
    for dom in SKILL_DOMAINS:
        dom_dir = SKILLS_DIR / dom
        if not dom_dir.is_dir():
            continue
        for f in dom_dir.glob("*.py"):
            name = f.stem
            if not name.startswith("_"):
                mapping[name] = f"skills.{dom}.{name}"
    return dict(sorted(mapping.items()))


def get_skill_file_path(skill_name: str, suffix: str = ".py") -> Optional[Path]:
    """查找技能对应的 `.py` 或 `.yaml` 文件路径（兼容根目录与领域子包）。"""
    root_path = SKILLS_DIR / f"{skill_name}{suffix}"
    if root_path.is_file():
        return root_path
    for dom in SKILL_DOMAINS:
        cand = SKILLS_DIR / dom / f"{skill_name}{suffix}"
        if cand.is_file():
            return cand
    return None


def import_skill_module(skill_name: str) -> Any:
    """按唯一发现映射导入技能模块。"""
    import importlib
    dotted = get_skill_module_map().get(skill_name, f"skills.{skill_name}")
    return importlib.import_module(dotted)


def get_skill_modules() -> List[str]:
    """自动发现 `skills/` 下所有**技能**模块（不含非技能模块）。

    判据：**不以 `_` 开头**（内部模块约定）且**不在** `NON_SKILL_MODULES` 里。

    ⚖ 这就是那道「每个模块都要有 `run` + yaml」的判据所用的集合 ——
    改了这里，四道判据（auto / metadata / cli / serialization）**一起**变。
    """
    return list(get_skill_module_map())
