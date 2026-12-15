# -*- coding: utf-8 -*-
"""守卫：回归清单必须**真的是全仓的** —— 每一个「pytest 真收得起判据」的目录都要在清单里。

## 病根（第三十九轮实测 · **不是推测**）

`tests/TEST_DIRS.txt` 的名字叫「**全仓** pytest 回归清单」，守卫
`tests/repo_hygiene/test_test_dirs_are_registered.py` 也守着它 ⇒ ⇒
**读的人会以为「仓里所有判据都在里面」**。

⚠⚠⚠ **但生成器 `scripts/gen_test_dirs.py` 只扫两处**：

    ① `tests/` 的**直接**子目录（顶层有 `test_*.py` 的）
    ② 四个硬编码的包根：`workflows/tests` · `skills/tests` · `agents/tests` · `memory/tests`

⇒ ⇒ **仓里别的树，它一眼都看不见。**

⚖⚠⚠ **第三十九轮实测（`git ls-files` 全量扫 + 真跑 pytest）**：

| 目录 | 真判据 | 清单收没收 |
|---|---:|---|
| `agents/bridge/tests` | **53** | ❌ |
| `agents/designer/tests` | **154** | ❌ |
| `app/backend/tests` | **31** | ❌ |
| `app/tests` | **10** | ❌ |
| `benchmarks/perf` | **18** | ❌ |

⇒ ⇒ **合计 266 条判据从来没在 `make test-all` / CI 里跑过**
（与 80 个条目收起来的 16,606 条**零重叠** ⇒ ⇒ 它们是**真的没跑过**，不是重复计数）
⇒ ⇒ 而 `app/backend/tests/test_server.py` 是「**独立脚本被 pytest 误收**」
⇒ ⇒ 那 8 条 HTTP 检查**从没被任何自动信号核过**（本机真跑：**5 红**，多半依赖本机 LLM）。

⚠⚠⚠⚠ **为什么一直没人发现** —— 这正是生成器 docstring 里
**自己写下的那个坑**：

    「清单、生成器、守卫三者一致地漏了同一类东西 ⇒ ⇒「三处都对」制造出的假绿，
      比一处写错更难发现。」

⇒ ⇒ **守卫 `test_test_dirs_are_registered.py` 的「清单与实测一致」用的就是同一个生成器**
⇒ ⇒ 两边一致地漏 ⇒ ⇒ 那条判据**永远绿** ⇒ ⇒ **假绿**。

## 这条守卫钉的是什么

| 判据 | 钉的是 |
|---|---|
| **G1** | 每一个「pytest **真收得起**判据」的目录，**都必须在清单里** |
| **G2** | 回归条目之间**不许互相嵌套**（否则同一条判据跑两遍 ⇒「passed=N」虚高） |
| **G3** | **变异自证**：从清单里抽掉一个条目 ⇒ G1 必须抓到 |
| **G4** | **变异自证**：往清单里塞一条嵌套条目 ⇒ G2 必须抓到 |

⚖⚠ **G1 的结论是**经验**的，不是启发式的**：
候选目录靠「文件名模式」找（照 `pytest.ini` 的 `python_files`），
但「这个目录到底收不收得起判据」**由 pytest 自己回答**（真跑 `--collect-only`）
⇒ ⇒ **与生成器的判据（静态 `ast` 解析）不是同一把尺子**
⇒ ⇒ ⚖ **生成器的 `ast` 判据若有洞，G1 会抓到** ⇒ ⇒ 两者**互相独立**。

⚖⚠ **为什么只查「没被清单覆盖」的候选**：
已被覆盖的目录**不需要**再跑一遍 pytest ⇒ ⇒ 修完之后 G1 的成本 ≈ **0**；
今天（5 个漏网的）成本 ≈ 5 次 `--collect-only`（**约 1 秒**）。

⚖ **G2 为什么要有**：pytest 收集目录时是**递归**的
⇒ ⇒ 两个条目一旦嵌套（`tests/app` 与 `tests/app/backend`），
同一条判据会被**跑两遍** ⇒ ⇒ 「passed=N」那个头号数字**虚高**
⇒ ⇒ 而**没有任何东西能发现**（第三十九轮实测：今天嵌套对数 = **0**）。

## 跑法

    .venv/bin/python -m pytest tests/repo_hygiene/test_regression_covers_whole_repo.py -q
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Callable, Dict, List, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[2]
LIST_FILE = ROOT / "tests" / "TEST_DIRS.txt"

#: pytest 的 `python_files`（照 `pytest.ini`）：`test_*.py` 与 `D-*.py`。
#:
#: ⚖ **必须照抄 pytest 的口径** ⇒ ⇒ 否则候选集与 pytest 实际收的东西**对不上**
#: ⇒ ⇒ 那种目录既不会被登记，也不会被判红 ⇒ ⇒ **又是假绿**。
_PY_PREFIXES = ("test_", "D-")

#: 不扫的树（**构建产物 / 缓存 / 依赖**）。
#:
#: ⚖ `dist/` **是被跟踪的** ⇒ ⇒ 必须**显式**排除
#: ⇒ ⇒ 否则产物里的文件会被当判据来源。
#: ⚖ 顶层独立子树 `harness/` 在 `_candidate_files()` 中按首段路径单独排除，
#:   避免按任意路径段误伤 `core/harness/`、`benchmarks/harness/` 等 Python 子包。
_SKIP_DIRS = frozenset({
    ".git", "dist", "build", ".runtime", ".cache", ".venv", "venv",
    "node_modules", "__pycache__", ".mypy_cache", ".pytest_cache", ".ruff_cache",
})

#: 「这个目录收得起几条判据」的量法（真跑 pytest ⇒ 经验，不是启发式）。
_CollectFn = Callable[[str], int]


# ── 装置 ────────────────────────────────────────────────────────────

def _tracked() -> List[str]:
    """仓里**被跟踪**的文件（⇒ 天然不含 `.cache/` / `.runtime/` / 未跟踪的草稿）。"""
    proc = subprocess.run(["git", "ls-files"], cwd=str(ROOT),
                          capture_output=True, text=True)
    assert proc.returncode == 0, (
        "读不到 `git ls-files`（退出码 %d）⇒ ⇒ 本守卫无法判断 ⇒ ⇒ "
        "**不许**因此就放过 ⇒ ⇒ 先把 git 修好" % proc.returncode)
    return [ln for ln in proc.stdout.splitlines() if ln.strip()]


def _entries() -> List[str]:
    """回归清单里的条目（跳过空行与 `#` 注释）。"""
    out = []
    for line in LIST_FILE.read_text(encoding="utf8").splitlines():
        s = line.strip()
        if s and not s.startswith("#"):
            out.append(s)
    return out


def _candidate_files() -> Dict[str, List[str]]:
    """仓里所有「pytest 会收的文件」⇒ `{目录: [文件…]}`。

    ⚖ 只收**被跟踪**的（`git ls-files`）⇒ ⇒ 天然不含 `.cache/` / `.runtime/`
    ⇒ ⇒ 也不会把本机的草稿文件算成「仓里的判据」。
    """
    out: Dict[str, List[str]] = {}
    for f in _tracked():
        p = Path(f)
        if p.suffix != ".py":
            continue
        if not p.name.startswith(_PY_PREFIXES):
            continue
        if p.parts and p.parts[0] == "harness":
            continue
        if any(part in _SKIP_DIRS for part in p.parts):
            continue
        out.setdefault(str(p.parent), []).append(f)
    return out


def _file_covered(path: str, entries: Sequence[str]) -> bool:
    """这个文件**会不会被某个条目真的收走**？

    ⚖⚠ **覆盖关系是「条目 ⊇ 文件」**（pytest 收目录是**递归**的）：

    - 条目 == 那个文件 ⇒ 覆盖（文件型条目）
    - 条目是那个文件的**祖先目录** ⇒ 覆盖（目录型条目，递归收）
    - ⚠ **条目是那个文件的子目录 ⇒ 不覆盖** ——
      `tests/` 的根文件不在 `tests/app` 里 ⇒ ⇒ 子目录条目**盖不住**父目录的文件
    """
    for e in entries:
        e = e.rstrip("/")
        if path == e or path.startswith(e + "/"):
            return True
    return False


def _collects(paths: Sequence[str]) -> int:
    """**真跑一次** `pytest --collect-only` ⇒ 这些文件收得起几条判据。

    ⚖ **这是本守卫的关键** ⇒ ⇒ 「收不收得起」这件事由 **pytest 自己**回答
    ⇒ ⇒ 与生成器的静态 `ast` 判据**不是同一把尺子** ⇒ ⇒ 两者互相独立。
    """
    if not paths:
        return 0
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", *paths, "--collect-only", "-q",
         "-p", "no:cacheprovider", "--no-header"],
        cwd=str(ROOT), capture_output=True, text=True)
    n = 0
    for line in proc.stdout.splitlines():
        s = line.strip()
        if "::" in s and not s.startswith("="):
            n += 1
    return n


# ── 检查写成纯函数（好让变异台直接调用）────────────────────────────

def _find_uncovered(candidates: Dict[str, List[str]],
                     entries: Sequence[str],
                     collect_fn: _CollectFn) -> List[Tuple[str, int]]:
    """**清单外**、却**真收得起判据**的文件 ⇒ `[(目录, 判据数)]`。

    ⚖ **按目录分组**跑一次 pytest ⇒ ⇒ 成本 ≈ 目录数（不是文件数）。
    ⚖ **只看「没被覆盖」的文件** ⇒ ⇒ 已覆盖的**不需要**再跑 pytest
    ⇒ ⇒ 修完之后成本 ≈ 0。
    """
    bad: List[Tuple[str, int]] = []
    for d in sorted(candidates):
        uncovered = [f for f in candidates[d] if not _file_covered(f, entries)]
        if not uncovered:
            continue
        n = collect_fn(uncovered)
        if n > 0:
            bad.append((d, n))
    return bad


def _find_nested(entries: Sequence[str]) -> List[Tuple[str, str]]:
    """互相嵌套的条目对 ⇒ `[(外层, 内层)]`。

    ⚖ pytest 收目录是**递归**的 ⇒ ⇒ 嵌套 ⇒ 同一条判据跑两遍。
    """
    out = []
    for a in entries:
        a = a.rstrip("/")
        for b in entries:
            b = b.rstrip("/")
            if a != b and b.startswith(a + "/"):
                out.append((a, b))
    return out


# ── G1：清单外的真判据目录 ─────────────────────────────────────────

def test_每个收得起判据的目录都必须在回归清单里():
    """⚠⚠⚠ **这条守卫盯的不是「清单对不对」，是「清单**全不全**」**。

    ⚖ 病根：生成器只扫 `tests/` 的直接子目录 + 四个硬编码包根
    ⇒ ⇒ 别的树它**一眼都看不见**
    ⇒ ⇒ 而旧守卫的「清单与实测一致」**用的就是同一个生成器**
    ⇒ ⇒ 两边一致地漏 ⇒ ⇒ **永远绿** ⇒ ⇒ **假绿**。
    """
    entries = _entries()
    bad = _find_uncovered(_candidate_files(), entries, _collects)
    assert not bad, (
        "这些目录**真收得起判据**，却**不在回归清单里** ⇒ ⇒ "
        "它们的判据**从来没在 `make test-all` / CI 里跑过** ⇒ ⇒ "
        "「全仓回归清单」这句话在**说谎**：\n"
        + "\n".join("  · %s（%d 条判据）" % (d, n) for d, n in bad)
        + "\n⇒ 处置：把生成器改成**扫全仓**（`scripts/gen_test_dirs.py`）"
          "⇒ ⇒ 重跑 `python3 -m scripts.gen_test_dirs`。")


# ── G2：条目不许互相嵌套 ───────────────────────────────────────────

def test_回归条目之间不许互相嵌套():
    """⚖ 嵌套 ⇒ 同一条判据**跑两遍** ⇒ ⇒ 「passed=N」那个数**虚高**。

    ⚖ **今天实测：嵌套对数 = 0** ⇒ ⇒ 这条是**结构不变量**
    ⇒ ⇒ 它不会随时间过期（不像「快照」那种数）。
    """
    nested = _find_nested(_entries())
    assert not nested, (
        "这些条目**互相嵌套** ⇒ ⇒ pytest 收目录是**递归**的 ⇒ ⇒ "
        "同一条判据会**跑两遍** ⇒ ⇒ 「passed=N」**虚高**：\n"
        + "\n".join("  · %s ⊃ %s" % (a, b) for a, b in nested))


# ── G3 / G4：变异自证 ───────────────────────────────────────────────

def test_变异自证_抽掉一个条目必须被抓出来():
    """从清单**抽掉**一个条目 ⇒ ⇒ G1 那条检查必须抓到它。

    ⚖ **为什么这一条必要**：G1 靠的是「候选目录没被覆盖」这个条件
    ⇒ ⇒ 如果检查逻辑写坏了（比如「没被覆盖」算成「总被覆盖」），
    它会**永远绿** ⇒ ⇒ ⇒ 必须证明它**会红**。
    """
    entries = _entries()
    # 找一个**小**的条目（跑一次 --collect-only 很便宜）
    target = None
    for e in entries:
        if (ROOT / e).is_dir() and e.count("/") <= 1:
            target = e
            break
    assert target, "清单里连一个顶层目录条目都没有 ⇒ ⇒ 挑不出变异目标"

    mutated = [e for e in entries if e != target]
    bad = _find_uncovered(_candidate_files(), mutated, _collects)
    hit = [d for d, _n in bad if d == target or d.startswith(target.rstrip("/") + "/")]
    assert hit, (
        "⚠⚠ 把 %r 从清单里抽掉之后，G1 那条检查**什么都没抓到** ⇒ ⇒ "
        "它**根本没有牙齿** ⇒ ⇒ 「清单全不全」这件事**没人看着**。" % target)


def test_变异自证_塞一条嵌套条目必须被抓出来():
    """往清单里**塞一条嵌套的条目** ⇒ ⇒ G2 那条检查必须抓到它。"""
    entries = _entries()
    outer = None
    for e in entries:
        if (ROOT / e).is_dir():
            outer = e
            break
    assert outer, "清单里连一个目录条目都没有 ⇒ ⇒ 挑不出变异目标"
    inner = outer.rstrip("/") + "/__假装在里面__.py"

    mutated = list(entries) + [inner]
    nested = _find_nested(mutated)
    assert nested, (
        "⚠⚠ 往清单里塞了一条嵌套条目（%s ⊃ %s），G2 那条检查**什么都没抓到**"
        "⇒ ⇒ 它**根本没有牙齿** ⇒ ⇒ 「passed=N 会不会虚高」没人看着。"
        % (outer, inner))
