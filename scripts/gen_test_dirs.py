#!/usr/bin/env python3
"""生成 `tests/TEST_DIRS.txt` —— 全仓 pytest 回归对象的**唯一权威清单**。

## 为什么要有这个文件

CLAUDE.md 的「怎么跑」里原来写着「下面的目录清单是**完整**的（2026-10-03 补上
漏掉的 tests/workflows）」，那份清单有 9 项。实测 `tests/` 下有 **58** 个含
`test_*.py` 的子目录，加上 `workflows/tests` / `skills/tests` / `agents/tests` /
`memory/tests`，共 **62** 个。

那份清单漏掉的 53 个里包含 `tests/repo_hygiene`、`tests/e2e_journeys`、
`tests/benchmarks`、`tests/b3`、`tests/c1`、`tests/g1`……也就是说 CLAUDE.md
一直在教人「按这份清单跑就是全的」，而它从来不是全的。

**手写清单必然会再烂一次**（本项目已经被它坑过多轮：加一个工作流模板造成的
70 条 fixture error 一路绿灯放行，正是因为 `tests/workflows` 不在清单里）。

所以清单由脚本生成，并由 `tests/repo_hygiene/test_test_dirs_are_registered.py`
守着：谁新增了一个测试目录而忘了重跑本脚本，守卫当场判红。

## ⚠⚠ 2026-10-23：**这份清单原来只装「目录」，漏掉了 `tests/` 根下的测试文件**

第二十七轮实测（接 CI 那一轮之后）：清单里有 **67 个目录**，而
`tests/` **根目录**下还平躺着 **13 个 `test_*.py` 文件** ——
它们**既不在清单里，也不是任何清单目录的一部分**
⇒ ⇒ `make test-all` **从来没跑过它们**，CI 也从来没跑过它们。

实测规模（逐个文件单进程跑）：

| 文件 | 用例数 |
|---|---:|
| `tests/test_skill_metadata.py` | **559** |
| `tests/test_skill_auto.py` | **375** |
| `tests/test_skill_serialization.py` | **280** |
| `tests/test_dpr_source.py` | 23 |
| `tests/test_prompt_registry.py` | 17 |
| `tests/test_skill_cli.py` | 17 |
| `tests/test_context_budget.py` | 9 |
| `tests/test_core_framework.py` | 9 |
| `tests/test_degradation_resources.py` | 9 |
| `tests/test_search.py` | 6 |
| `tests/test_telemetry_pool.py` | 7 |
| `tests/test_skill_monitor.py` | （含集成用例） |
| `tests/test_workflows_sandbox.py` | （含集成用例） |

⇒ 合计 **约 1300 条判据**从来没被执行过 ——
其中 `test_skill_auto.py` 是「技能能不能被自动发现并跑起来」的那道闸门，
`test_skill_metadata.py` 是「技能元数据对不对」的那道闸门。

⚖ **为什么一直没被发现**：这份清单的**名字**和**生成器**都只谈「目录」，
守卫 `test_test_dirs_are_registered.py` 也只查目录 ⇒ ⇒
**清单、生成器、守卫三者一致地漏了同一类东西** ⇒ ⇒
「三处都对」制造出的假绿，比一处写错更难发现。

⇒ 现在清单装的是**回归条目**：目录 **和** `tests/` 根下的测试文件。
⚠ **文件名的历史包袱**：`TEST_DIRS.txt` 现在也装文件了。
没改名是因为这个名字被 **20 处**引用（Makefile / CLAUDE.md / AGENTS.md /
6 个 `__init__.py` 的注释 / 守卫 / 文档），改名的收益是纯cosmetic，
代价是 20 处改动引入漂移风险 ⇒ **决定保留名字，把清单的角色写清楚**。

## 判定「这是个回归对象」

- **目录**：里面有**至少一个** `test_*.py`（顶层，不递归）。
  这么判是为了不漏也不多：
  - `tests/ci` 里可能有配置文件但没有用例 —— 那不占回归时间，不该进清单
  - 反过来，只要里面有真用例，不登记就等于「这份清单是全的」这句话在说谎
- **文件**：`tests/` **根目录**下的 `test_*.py`（不含 `tests/` 的任何子目录 ——
  那些已经作为「目录」登记了）。

⚠ **每个条目一个进程**：`make test-all` 按条目逐个起 pytest。
⚖ 文件也必须**单独一个进程** —— `tests/test_skill_auto.py` 的 mock 会泄漏
（`m.stop()` 之后 `json.load` / `yaml.safe_load` 仍是 `MagicMock`），
和别的根目录文件放一个进程里跑会互相污染。

## ⚠⚠⚠ 2026-10-23（第三十九轮）：**原来只扫 `tests/` + 4 个硬编码包根** ⇒ ⇒ 名单不全是假的

⚖ **实测**：生成器**只扫两处** —— ① `tests/` 的**直接**子目录
② 四个硬编码的包根（`workflows/tests` · `skills/tests` · `agents/tests` · `memory/tests`）
⇒ ⇒ **仓里别的树，它一眼都看不见**。

⚖⚠ **漏掉的 5 个目录 / 266 条判据**（真跑 `pytest --collect-only` 量出来）：

| 目录 | 判据 | 清单收没收 |
|---|---:|---|
| `agents/bridge/tests` | **53** | ❌ |
| `agents/designer/tests` | **154** | ❌ |
| `app/backend/tests` | **31** | ❌ |
| `app/tests` | **10** | ❌ |
| `benchmarks/perf` | **18** | ❌ |

⚖⚠ **与在册的 16,606 条零重叠** ⇒ ⇒ 它们是**真的没跑过**，不是重复计数。

⚠⚠⚠⚠ **为什么一直没人发现** —— 这正是**本文档自己写下的那个坑**：
「清单、生成器、守卫三者一致地漏了同一类东西 ⇒ ⇒「三处都对」制造出的假绿」。

⇒ ⇒ 守卫 `test_test_dirs_are_registered.py` 的「清单与实测一致」**用的就是这个生成器**
⇒ ⇒ 两边一致地漏 ⇒ ⇒ **永远绿** ⇒ ⇒ ⇒ **假绿**。

⇒ ⇒ **现在改成扫全仓**（第三十九轮）：

- 用 `git ls-files` 取**被跟踪**的文件 ⇒ ⇒ 天然不含 `.cache/` / `.runtime/` / 草稿
- 候选目录 = 这些文件的**所在目录**
- ⚖ **「这个目录有没有真判据」用静态 `ast` 判**（不 import、不执行任何东西）
  ⇒ ⇒ **与守卫的判据不是同一把尺子**（守卫用**真跑 pytest**）
  ⇒ ⇒ ⇒ **两者互相独立** ⇒ ⇒ 一个有洞另一个会抓到
  ⇒ ⇒ ⇒ 这是刻意的：**若两边用同一把尺子，守卫就恒绿了** ⇒ ⇒ 假绿复发

## 用法
    python3 -m scripts.gen_test_dirs          # 写文件
    python3 -m scripts.gen_test_dirs --check  # 只检查是否已是最新（CI 用）
"""
from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path
from typing import Dict, List

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "tests" / "TEST_DIRS.txt"

# 除 tests/ 之外，仓库里还散落着这几个测试目录（按包就位，跟 tests/ 不是一个树）
EXTRA_ROOTS = ("workflows/tests", "skills/tests", "agents/tests", "memory/tests")

# 这些目录有 test_*.py 但**不是**回归目录（守卫/配置/夹具目录）。
# 现在是空的 —— 以后真出现时必须在这里写清**为什么**排除，否则直接删掉这条。
EXCLUDE = ()

#: 扫全仓时**不碰**的树（构建产物 / 缓存 / 依赖）。
#:
#: ⚠ `dist/` **是被 git 跟踪的** ⇒ ⇒ 必须**显式**排除
#: ⇒ ⇒ 否则产物里的文件会被当判据来源。
SKIP_DIRS = frozenset({
    ".git", "dist", "build", ".runtime", ".cache", ".venv", "venv",
    "node_modules", "__pycache__", ".mypy_cache", ".pytest_cache", ".ruff_cache",
    "harness",
})

#: pytest 的 `python_files`（照 `pytest.ini`）：`test_*.py` 与 `D-*.py`。
PY_FILE_PREFIXES = ("test_", "D-")


def _tracked_files() -> List[str]:
    """仓里**被跟踪**的文件（一次 `git ls-files`）。"""
    try:
        proc = subprocess.run(["git", "ls-files"], cwd=str(ROOT),
                              capture_output=True, text=True)
    except OSError:
        return []
    if proc.returncode != 0:
        return []
    return [ln for ln in proc.stdout.splitlines() if ln.strip()]


def _repo_files() -> List[str]:
    """仓里所有应扫描的文件：已跟踪 + 磁盘上未 `git add` 且未被 `.gitignore` 忽略的文件。"""
    try:
        proc = subprocess.run(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
            cwd=str(ROOT), capture_output=True, text=True,
        )
    except OSError:
        proc = None
    if proc is not None and proc.returncode == 0:
        seen = set()
        out = []
        for ln in proc.stdout.splitlines():
            item = ln.strip()
            if item and item not in seen:
                seen.add(item)
                out.append(item)
        return out

    # 非 git 环境兜底：遍历磁盘并跳过 SKIP_DIRS。
    out = []
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        rel_dir = Path(dirpath).relative_to(ROOT)
        for fn in sorted(filenames):
            rel = (rel_dir / fn).as_posix()
            out.append(rel)
    return out


def _judgments_in(path: Path) -> int:
    """这个文件里 pytest 会收走几条判据（**静态 `ast` 解析**）。

    ⚖ **只数 pytest 真会收的那几种**（照 pytest 的收集规则）：

    - 模块层的 `def test*` / `async def test*`
    - `class Test*` 里的 `def test*` 方法
    - `unittest.TestCase` 的子类里的 `def test*` 方法

    ⚠ **不 `import`、不执行** ⇒ ⇒ 这个判断**没有副作用**、也**不依赖环境**
    ⇒ ⇒ 生成器可以放心地跑在任何机器上。
    """
    try:
        tree = ast.parse(path.read_text(encoding="utf8", errors="replace"))
    except (OSError, SyntaxError, ValueError):
        return 0
    n = 0
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name.startswith("test"):
                n += 1
        elif isinstance(node, ast.ClassDef):
            is_testcase = any(
                (isinstance(b, ast.Attribute) and b.attr == "TestCase")
                or (isinstance(b, ast.Name) and b.id == "TestCase")
                for b in node.bases)
            if node.name.startswith("Test") or is_testcase:
                for sub in node.body:
                    if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                            and sub.name.startswith("test"):
                        n += 1
    return n


def _covered_by(directory: str, entries) -> bool:
    """这个目录**是不是已经被某个条目盖住了**。

    ⚖ pytest 收目录是**递归**的 ⇒ ⇒ 条目是目录的**祖先** ⇒ ⇒ 盖住了；
    ⚠ 条目是目录的**子目录** ⇒ ⇒ **盖不住**（`tests/` 的根文件不在 `tests/app` 里）。
    """
    for e in entries:
        e = e.rstrip("/")
        if directory == e:
            return True
        if directory.startswith(e + "/"):
            return True
        if e.startswith(directory.rstrip("/") + "/"):
            return True
    return False


def find_extra_test_dirs(entries) -> List[str]:
    """**全仓**扫一遍 ⇒ 找出「有真判据、却没被任何条目盖住」的目录。

    同时扫描已跟踪文件与磁盘上尚未 `git add` 的 `test_*.py`（仍尊重 `SKIP_DIRS` 与 `.gitignore`），
    防止新建测试目录在 `git add` 前逃过 `--check`。
    """
    by_dir: Dict[str, List[Path]] = {}
    for f in _repo_files():
        p = Path(f)
        if p.suffix != ".py":
            continue
        if not p.name.startswith(PY_FILE_PREFIXES):
            continue
        if any(part in SKIP_DIRS for part in p.parts):
            continue
        by_dir.setdefault(p.parent.as_posix(), []).append(ROOT / p)

    out = []
    for d in sorted(by_dir):
        if d in entries or _covered_by(d, entries):
            continue
        if d in EXCLUDE:
            continue
        if sum(_judgments_in(f) for f in by_dir[d]) > 0:
            out.append(d)
    return out


def find_test_dirs() -> list[str]:
    """回归对象里的**目录**部分。"""
    found: list[str] = []
    tests_root = ROOT / "tests"
    for d in sorted(tests_root.iterdir()):
        if not d.is_dir() or d.name.startswith((".", "__")):
            continue
        if any(p.name.startswith("test_") and p.suffix == ".py" for p in d.iterdir() if p.is_file()):
            found.append(f"tests/{d.name}")
    for rel in EXTRA_ROOTS:
        d = ROOT / rel
        if d.is_dir() and any(p.name.startswith("test_") and p.suffix == ".py"
                              for p in d.iterdir() if p.is_file()):
            found.append(rel)
    return [x for x in found if x not in EXCLUDE]


def find_test_files() -> list[str]:
    """回归对象里的**文件**部分：`tests/` 根目录下的 `test_*.py`。

    ⚠ 只收**根目录**的 —— 子目录里的文件已经由「目录」那个条目覆盖了，
    重复登记会让同一个文件跑两遍（一次在目录里、一次单独跑），
    而 `test_skill_auto.py` 的 mock 泄漏会让第二遍的结论不可信。
    """
    tests_root = ROOT / "tests"
    return [
        f"tests/{p.name}"
        for p in sorted(tests_root.iterdir())
        if p.is_file() and p.name.startswith("test_") and p.suffix == ".py"
    ]


def render(dirs: list[str], files: list[str]) -> str:
    head = (
        "# 全仓 pytest 回归清单 —— **由 scripts/gen_test_dirs.py 生成，别手改**\n"
        "#\n"
        "# 守卫：tests/repo_hygiene/test_test_dirs_are_registered.py\n"
        "# 新增回归对象而忘了重跑 `python3 -m scripts.gen_test_dirs` ⇒ 守卫判红。\n"
        "#\n"
        "# ⚠ 清单里装的是**回归条目**：既有目录，也有 `tests/` 根目录下的测试文件。\n"
        "#   （第二十七轮实测：根目录下那 13 个文件、约 1300 条判据\n"
        "#     此前**从未**被 `make test-all` 或 CI 执行过。）\n"
        "#\n"
        f"# 共 {len(dirs)} 个目录 + {len(files)} 个文件 = {len(dirs) + len(files)} 个条目。\n"
        "#\n"
        "# ── 目录 ──\n"
    )
    body = "".join(f"{d}\n" for d in dirs)
    body += "\n# ── tests/ 根目录下的测试文件 ──\n"
    body += "".join(f"{f}\n" for f in files)
    return head + body


def main() -> int:
    dirs = find_test_dirs()
    files = find_test_files()
    # ⚖ 第三十九轮：再扫**全仓** ⇒ 把「有真判据却没被盖住」的目录收进来
    # ⇒ ⇒ 清单才真的是**全仓**的（原来只扫 `tests/` + 4 个硬编码包根）
    dirs = sorted(set(dirs) | set(find_extra_test_dirs(dirs + files)))
    text = render(dirs, files)
    if "--check" in sys.argv:
        cur = OUT.read_text(encoding="utf8") if OUT.exists() else ""
        if cur != text:
            print("✗ tests/TEST_DIRS.txt 已过期 —— 跑 python3 -m scripts.gen_test_dirs")
            missing = sorted((set(dirs) | set(files)) - set(cur.split("\n")))
            if missing:
                print("  新增未登记：" + "、".join(missing))
            return 1
        print(f"✓ 清单已是最新（{len(dirs)} 个目录 + {len(files)} 个文件）")
        return 0
    OUT.write_text(text, encoding="utf8")
    print(f"✓ 已写 {len(dirs)} 个目录 + {len(files)} 个文件 -> {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
