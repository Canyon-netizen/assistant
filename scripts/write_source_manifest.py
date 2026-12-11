#!/usr/bin/env python3
"""算出一手源码的指纹清单，供「产物新鲜度」守卫用。

## 为什么需要这个

`tests/e1/test_release_artifact_freshness.py` 原来只能逐字节比对
**前端散文件**（`Resources/app/frontend/**`）。但后端 Python
（`app/backend/*.py`、`core/`、`agents/`、`indexer/`…）在 PyInstaller 里
被**编译进 PYZ 归档**，产物里没有对应的 .py 文件可比对 ——
父会话实测：产物 `Resources/app/` 下只有 frontend / assets / i18n /
shortcuts / windows / accessibility / integration / onboarding / skills
这些**数据目录**，一个后端 .py 都没有。

⇒ 后端改了源码，守卫**一声不响**。本会话就踩到过：
`proactive_api.py`（周报假数据修复）提交后，产物仍是修复前的。

特征串方案也走过，**走不通**（否定结论，别再试）：
搜 `data_available` / `不认识的命令行参数` 这类新代码独有的字面量，
重建前后在 `Contents/MacOS/ResearchAssistant` 里都搜不到 ——
PYZ 归档是 zlib 压缩的，明文字符串不在裸二进制里。

所以改成：构建时把「当时所有一手源码的 sha256」写进产物，
测试重算一遍比对。任一源码变了而没重建 ⇒ 红。

## 收录范围：从「全部 git 跟踪文件」改成「**真会被装进 .app 的那批**」

⚠⚠ **2026-10-23 改（账本 D44）**。改之前的口径是
「`git ls-files` 的全部文件，只排掉顶层 `tests/` 与 `dist/ build/ scripts/`」，
实测收进 **2,100 条** ⇒ ⇒ 里面绝大多数**根本不会进 .app**：

    .github/workflows/ci.yml   docs/…   plans/…   benchmarks/…
    app/backend/c_c1/C-001-1-lru-eviction.py   skills/tests/…

⇒ **改一次 CI 配置就把入库产物判成「过期」** ⇒ ⇒ 这条判据会**永久红**，
而它指的不是真问题 ⇒ ⇒ 更糟的是：它把「产物确实过期」这条**真信号**淹没了。

⇒ 现在改成：**按 `packaging/macos/pyinstaller.spec` 静态派生**
「真会被装进 .app 的那批文件」⇒ 实测从 2,100 条收到 **1,496 条**。

⚖⚠ **为什么不用「拍脑袋列一份目录清单」**（D44 处方①原话：
「要按**打包脚本实际拷了什么**来定」）：
清单会漂 —— spec 改了、清单没改 ⇒ 判据默默变瞎。
⇒ 所以口径**从 spec 里派生**（`ast` 解析字面量）⇒ 单一真相源。

## 派生出来的三条规则（**都有实测支撑**，别凭直觉改）

⚖⚠⚠ **规则一：datas 部分 = spec 的 `DATA_DIRS` 整树 + `DATA_FILES` 单文件**
（剔掉 spec 自己剔掉的东西：`__pycache__` / `*.pyc` / `*.pyo` / `.DS_Store` /
`skills/registry.json`）。
⚖ 这部分**是精确的** —— spec 怎么拷，指纹就怎么收。

⚖⚠⚖ **规则二：PYZ 部分 = 包根下的 `.py`，且**
  ① **模块名必须是合法 Python 标识符**
  ② **不在 `tests/` 或 `test/` 目录里**

⚖⚠⚖ **这两条都是实测出来的，而且推翻了「照抄 spec 的过滤规则」这个直觉**：

    解剖产物 PYZ（`PyInstaller.archive.readers`，5,335 个模块）实测：
    · `app/backend/c_c1/C-001-1-lru-eviction.py` —— **模块名带连字符**，
      不是合法标识符 ⇒ Python 根本 import 不了 ⇒ **收不进 PYZ**。
      同类共 **556** 个文件。
    · `app/backend/tests/**` 共 **211** 个文件 ⇒ PYZ 里 **0** 个。
    · `app/backend/proactive_api.py` ⇒ **在** PYZ 里
      （`c_c8` 没有 `__init__.py`，但 Python 3 的**命名空间包**让它照样可导入）
      ⇒ ⇒ **「有没有 `__init__.py`」不是判据**。

⚖⚠⚠⚠ **而 spec 里 `hidden_imports` 的过滤规则**（`test_*` 前缀 / `*_test` 后缀）
**不是真相** —— 实测这三个文件**都在 PYZ 里**：

    skills/code/test_runner.py            （test_ 前缀）
    skills/skill_builder/test_runner.py
    skills/code/regex_test.py             （_test 后缀）

⇒ 原因：`hidden_imports` 只是**补充**，PyInstaller 的**静态 import 分析**
照样会把它们收进来 ⇒ ⇒ 所以口径里**不抄**这两条过滤。

⇒ **规则二的净效果**：PYZ 部分与产物实测**逐条对上**
（差集只有「构建之后新加的模块」与「构建之后被挪走的模块」，
那两个正是判据该报的）。

⚖ **软链**：`plugin_sdk` 在仓库根是**软链** → `sdk/plugin_sdk`。
spec 里的包名是 `plugin_sdk`，而 git 跟踪的路径是 `sdk/plugin_sdk/…`
⇒ ⇒ 指纹的 key 必须是**仓库里真实跟踪的那条路径**，否则
「产物里有」与「源码里有」对不上号。
⚖ 另有一份 `sdk/plugin/plugin_sdk/`（11 个文件）**不进产物**，也不该进指纹
（账本 D32① 记着「两份 SDK 以哪份为准」还没拍板）。

## 文件清单从哪来：`git ls-files`，不是自己手写排除规则

第一版是自己 walk 目录 + 一串 SKIP_DIRS，**漏了 185 个条目**，实测：
  · `pytest-of-zhourui/pytest-921/**` —— pytest 的临时目录就在项目根下，
    每跑一次测试就换一批目录名、内容也变
  · `memory_store/logs/*.jsonl`、`memory_store/monitor.json` —— 运行时数据，
    每次启动应用都变
这些进了清单 ⇒ 守卫会在「谁跑过测试 / 谁启动过应用」之后无故变红，
最后所有人都会开始无视这个守卫 —— **一个会误报的守卫比没有守卫更糟**。

改成 `git ls-files`：git 的忽略规则是唯一真相，
`pytest-of-zhourui/` 和 `memory_store/` 本来就在 .gitignore 里。
附带好处是「产物对应的是**提交进仓库**的那份源码」，
这正是发布物该有的语义。

⚖ **实测**：spec 的 `config/` 里有个 `gray_release.json` 是**运行时生成**的
（不在 git 跟踪里）⇒ 靠「∩ git 跟踪」这一刀把它排掉。

## 这个清单能证明什么、不能证明什么

能：构建那一刻用的确实是这批源码（任何一个文件被改过而没重建都会红）。
不能：它不是密码学证明 —— 清单是构建脚本自己写的，
谁都可以手改它让守卫变绿。它防的是**忘了重建**（真实且高频的失效），
不是防恶意篡改。前端那部分另有逐字节比对，是更强的真证明。

## 用法

    python3 scripts/write_source_manifest.py dist/Nexus
    python3 scripts/write_source_manifest.py --check-electron dist/Nexus.app
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, FrozenSet, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
MANIFEST_NAME = "SOURCE_MANIFEST.json"
_MANIFEST_REL = Path("Contents", "Resources", MANIFEST_NAME)
_ELECTRON_MANIFEST_REL = Path("Contents", "Resources", "nexus-backend") / _MANIFEST_REL
_SHA256 = re.compile(r"[0-9a-f]{64}")

#: 打包口径的**唯一真相源** —— spec 自己说了算，不另抄一份。
SPEC_REL = "packaging/macos/pyinstaller.spec"

#: spec 里那几段「打包口径」的字面量。
#: ⚠ 改名 ⇒ 这里的解析会失败 ⇒ **响亮地失败**（见 `ScopeSpecError`）。
_SPEC_LITERAL_NAMES = (
    "PROJECT_PACKAGES",   # 编译进 PYZ 的包
    "DATA_DIRS",          # 整目录拷进 datas 的数据目录
    "DATA_FILES",         # 单文件资源
    "_DROP_DIRS",         # 打包时剔掉的目录名
    "_DROP_SUFFIX",       # 打包时剔掉的后缀
    "_DROP_FILES",        # 打包时剔掉的具体文件
)

#: 包根下的目录名命中这两个 ⇒ 该目录**不进 PYZ**（实测 211 个文件，PYZ 里 0 个）。
#: ⚠ 与之相对：`test_*` 前缀 / `*_test` 后缀**不在这里** ——
#:   实测 `skills/code/test_runner.py` 与 `skills/code/regex_test.py` **都在 PYZ 里**
#:   （静态 import 分析绕过了 spec 的 `hidden_imports` 过滤）。
_MODULE_EXCLUDED_DIR_NAMES = frozenset({"tests", "test"})


class ScopeSpecError(RuntimeError):
    """spec 的打包口径解析不出来。

    ⛔ 这里**必须响亮地失败**：悄悄退回「全部 git 跟踪文件」= 把 D44 的病原
    原样装回来 ⇒ 产物新鲜度判据会永久红，而没人知道为什么。
    """


@dataclass(frozen=True)
class PackagedScope:
    """「真会被装进 .app 的那批文件」的口径（从 spec 派生）。"""

    pkg_roots: Tuple[str, ...]
    data_roots: Tuple[str, ...]
    data_files: Tuple[str, ...]
    drop_dirs: FrozenSet[str]
    drop_suffixes: Tuple[str, ...]
    drop_files: FrozenSet[str]


def _spec_literals(spec_path: Path) -> Dict[str, object]:
    """从 spec 里把打包口径那几个字面量抠出来。"""
    if not spec_path.is_file():
        raise ScopeSpecError(f"打包口径的真相源不存在：{spec_path}")
    try:
        tree = ast.parse(spec_path.read_text(encoding="utf-8"), filename=str(spec_path))
    except SyntaxError as e:
        raise ScopeSpecError(f"{spec_path} 解析失败：{e}") from e

    found: Dict[str, object] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if isinstance(target, ast.Name) and target.id in _SPEC_LITERAL_NAMES:
                try:
                    found[target.id] = ast.literal_eval(node.value)
                except (ValueError, SyntaxError) as e:
                    raise ScopeSpecError(
                        f"{spec_path} 里的 {target.id} 不是字面量"
                        f"（{e.__class__.__name__}）⇒ 打包口径无法静态派生"
                    ) from e
    missing = [n for n in _SPEC_LITERAL_NAMES if n not in found]
    if missing:
        raise ScopeSpecError(f"{spec_path} 里找不到 {missing} ⇒ 打包口径无法静态派生")
    return found


def packaged_scope(root: Path = ROOT) -> PackagedScope:
    """返回「真会被装进 .app 的那批文件」的口径。"""
    lit = _spec_literals(root / SPEC_REL)
    return PackagedScope(
        pkg_roots=tuple(lit["PROJECT_PACKAGES"]),
        data_roots=tuple(lit["DATA_DIRS"]),
        data_files=tuple(rel for rel, _dest in lit["DATA_FILES"]),
        drop_dirs=frozenset(lit["_DROP_DIRS"]),
        drop_suffixes=tuple(lit["_DROP_SUFFIX"]),
        drop_files=frozenset(lit["_DROP_FILES"]),
    )


def _repo_rel(base: Path, path: Path) -> Optional[str]:
    """绝对路径 → 仓库相对路径（**解析软链**）。

    ⚠ 仓库根的 `plugin_sdk` 是软链 → `sdk/plugin_sdk`。
    产物里装的是 `sdk/plugin_sdk/*.py`（spec 里写的包名是 `plugin_sdk`），
    而 git 跟踪的路径也是 `sdk/plugin_sdk/…`
    ⇒ ⇒ 指纹的 key 必须是这条真实路径，否则「产物里有」与「源码里有」对不上号。
    """
    try:
        return path.resolve().relative_to(base).as_posix()
    except (ValueError, OSError):
        return None


def _packaged_candidates(root: Path, scope: PackagedScope) -> Dict[str, Path]:
    """返回 {仓库相对路径: 绝对路径} —— spec 真会装进 .app 的源文件。"""
    base = root.resolve()
    out: Dict[str, Path] = {}

    def _keep(rel: str, name: str) -> bool:
        if name in scope.drop_dirs:
            return False
        if name.endswith(scope.drop_suffixes):
            return False
        return rel not in scope.drop_files

    # ── ① datas：整目录（spec 的 _add_data_tree）─────────────────────
    for rel in scope.data_roots:
        src = root / rel
        if not src.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(src):
            dirnames[:] = [d for d in sorted(dirnames) if d not in scope.drop_dirs]
            for fn in sorted(filenames):
                f = Path(dirpath) / fn
                r = _repo_rel(base, f)
                if r is None or not _keep(r, fn):
                    continue
                out[r] = f

    # ── ② datas：单文件资源（db/schema.sql 等）───────────────────────
    for rel in scope.data_files:
        f = root / rel
        if not f.is_file():
            continue
        r = _repo_rel(base, f)
        if r is not None and _keep(r, f.name):
            out[r] = f

    # ── ③ PYZ：包根下的 .py ───────────────────────────────────────────
    #    ⚠ 判据是「**能当模块导入**」，不是「在不在包目录里」——
    #    实测（2026-10-23，解剖产物 PYZ）：
    #    · `C-001-1-lru-eviction` 这种带连字符的文件名不是合法标识符
    #      ⇒ import 不了 ⇒ PyInstaller 收不进 PYZ ⇒ 不该进指纹
    #      （否则改一个死文件就要重建一次 .app）。
    #    · `app/backend/c_c8/` 没有 `__init__.py`，但命名空间包让它照样可导入
    #      ⇒ 「有没有 `__init__.py`」不是判据。
    for pkg in scope.pkg_roots:
        src = root / pkg
        if not src.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(src):
            dirnames[:] = [d for d in sorted(dirnames) if d not in scope.drop_dirs]
            here = Path(dirpath)
            rel_dir = _repo_rel(base, here)
            if rel_dir is None:
                continue
            if any(p in _MODULE_EXCLUDED_DIR_NAMES for p in rel_dir.split("/")):
                continue
            for fn in sorted(filenames):
                if not fn.endswith(".py"):
                    continue
                if not fn[:-3].isidentifier():
                    continue
                f = here / fn
                r = _repo_rel(base, f)
                if r is None or not _keep(r, fn):
                    continue
                out[r] = f
    return out


def _git_tracked_files(root: Path) -> Optional[List[str]]:
    """返回 git 跟踪的文件列表（相对路径）；不是 git 仓库时返回 None。"""
    try:
        out = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z"],
            capture_output=True, timeout=60, check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    if not out:
        return []
    return [p for p in out.decode("utf-8", "replace").split("\0") if p]


def _iter_source_files(root: Path) -> List[Tuple[Path, str]]:
    """返回 [(绝对路径, 相对路径)]，覆盖 spec 真会装进 .app 的源文件与数据文件。"""
    candidates = _packaged_candidates(root, packaged_scope(root))
    tracked = _git_tracked_files(root)
    if tracked is not None:
        tracked_set = set(tracked)
        # 产物对应的是「**提交进仓库**的那份源码」⇒ 只收 git 跟踪的。
        # ⚖ 实测：spec 的 `config/gray_release.json` 是运行时生成的，不在跟踪里
        #   ⇒ 这一刀正好把它排掉（否则它每次变一下就要重建）。
        candidates = {k: v for k, v in candidates.items() if k in tracked_set}
    return [(p, rel) for rel, p in sorted(candidates.items())]


def compute_manifest(root: Path = ROOT) -> Dict[str, str]:
    """返回 {相对路径: sha256}，覆盖 spec 真会装进 .app 的源文件与数据文件。"""
    out: Dict[str, str] = {}
    for path, rel in _iter_source_files(root):
        h = hashlib.sha256()
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        out[rel] = h.hexdigest()
    return out


def write_manifest(app_path: Path, root: Path = ROOT) -> Path:
    dest = app_path / _MANIFEST_REL
    dest.parent.mkdir(parents=True, exist_ok=True)
    man = compute_manifest(root)
    dest.write_text(
        json.dumps(man, ensure_ascii=False, indent=1, sort_keys=True),
        encoding="utf-8",
    )
    return dest


def check_electron_manifest(app_path: Path, root: Path = ROOT) -> List[str]:
    """对照 Electron 应用内的 PyInstaller 后端源码指纹。"""
    manifest_path = app_path / _ELECTRON_MANIFEST_REL
    if not manifest_path.is_file():
        return [f"嵌入后端缺少源码指纹：{manifest_path}"]
    if not manifest_path.resolve().is_relative_to(app_path.resolve()):
        return [f"嵌入后端的源码指纹位于应用包外：{manifest_path}"]
    try:
        shipped = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        return [f"无法读取嵌入后端的源码指纹：{manifest_path}（{error}）"]
    if not isinstance(shipped, dict) or not shipped or any(
        not isinstance(value, str) or not _SHA256.fullmatch(value) for value in shipped.values()
    ):
        return [f"嵌入后端的源码指纹必须包含有效的 SHA-256 摘要：{manifest_path}"]

    try:
        current = compute_manifest(root)
    except (OSError, ScopeSpecError) as error:
        return [f"无法计算当前源码指纹：{error}"]
    if not current:
        return [f"当前源码指纹为空：{root}"]

    return [
        *(f"包内清单缺少源码：{key}" for key in sorted(current.keys() - shipped.keys())),
        *(f"源码已修改：{key}" for key in sorted(current.keys() & shipped.keys())
          if current[key] != shipped[key]),
        *(f"包内清单仍包含已移除的源码：{key}" for key in sorted(shipped.keys() - current.keys())),
    ]


def main() -> int:
    if len(sys.argv) == 3 and sys.argv[1] == "--check-electron":
        app = Path(sys.argv[2]).resolve()
        problems = check_electron_manifest(app)
        if problems:
            for problem in problems[:30]:
                print(problem, file=sys.stderr)
            if len(problems) > 30:
                print(f"共 {len(problems)} 项问题", file=sys.stderr)
            return 1
        print(f"嵌入后端的源码指纹与当前源码一致：{app}")
        return 0
    if len(sys.argv) != 2 or sys.argv[1] == "--check-electron":
        print(__doc__)
        print("用法: write_source_manifest.py <backend_dir> | --check-electron <app_path>")
        return 2
    app = Path(sys.argv[1]).resolve()
    if not app.is_dir():
        print(f"不是目录: {app}")
        return 1
    dest = write_manifest(app)
    n = len(json.loads(dest.read_text(encoding="utf-8")))
    print(f"已写 {n} 个文件的指纹 -> {dest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
