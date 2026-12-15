#!/usr/bin/env python3
"""判据用到的第三方包，必须在**某一份依赖清单**里声明过。

## 起因（2026-10-22 实测 · 账本 D25）

本仓此前**没有一份「跑判据要装什么」的清单** —— 只有 `requirements-app.txt`
（那是**运行期**的），而它连 `pytest` 本身都没写。

⇒ ⇒ 结果是：**判据能不能跑，由那台机器碰巧装了什么决定**。
⚖ **实测代价**：真全量（`make test-all` · 67 个目录）里 **150 条红**，
其中 **56 条**只因为**四个包没装**：

| 包 | 谁在用 | 红了几条 |
|---|---|---:|
| `scipy` | `skills/math/scipy_optimize.py` 等 8 个数值技能 | 20 |
| `sympy` | `skills/sympy_*.py` · `skills/tests/test_runstyle_audit.py` | 28 |
| `Pillow` | `skills/research/image_format.py` 等 6 处 | 6 |
| `pypandoc_binary` | `scripts/papers/extract_latex_source.py` · `tests/app/test_latex_citations.py` | 2 |

⚖ **装上这四个（并写进清单）之后 ⇒ 那 56 条红一次全绿**（实测 262 passed / 0 failed）。

⚠⚠ **这一族是 §2.6 那个形态**：「**绿是局部的**」——
在谁机器上绿，取决于谁手上有那几个包 ⇒ ⇒ 而**没人说得清 CI 装没装**
（CI 那步是 `pip install -e ".[dev]"`，而仓里**连 `pyproject.toml` 都没有**）。

## 这条判据量的是哪一段

⚖ **不是**「全仓所有第三方 import」—— 那 59 个里绝大多数是**技能各自的可选依赖**
（每个技能自己会降级并说清缺什么）⇒ ⇒ 全都要求声明是错的。

⚖ 它量的是：**判据跑得起来**这条线 ——
① 判据**直接** import 的第三方包；
② 判据 import 的**仓内模块**（**含子模块**，如 `skills.math.scipy_optimize`）再 import 的
第三方包 ⇒ ⇒ `tests/b7/*` 只 import `skills.math.scipy_optimize`，
而 **scipy 是那个技能 import 的** ⇒ ⇒ 只扫判据自己会**漏掉**它。

## 一个包算「已经声明」的五种情形

1. 它的**发行名**出现在 `requirements-app.txt` 或 `requirements-dev.txt` 里；
2. 它是某个**已声明**包**带进来的**（传递依赖，如 `starlette` 是 `fastapi` 带的
   ⇒ 不用单独写）—— ⚠ **方向要对**：问的是「**谁**要求它」，不是「它要求谁」；
3. 它是**技能各自的可选依赖**（`OPTIONAL_SKILL_DEPS`）⇒ 那个技能**自己**会降级
   并说清缺什么 ⇒ ⇒ 本仓**故意不**统一声明 ⇒ ⇒ 但**每条都登记属主**，
   守卫会核对那个属主文件**真的还 import 着它**（⇒ 清单不会烂掉）；
4. 它是**已记账的缺口**（`BOOKED_GAPS`）⇒ ⇒ 写清账本出处 ⇒ 不许悄悄烂掉；
5. 它是**仓内模块**。

## 两个写死的表（**不许靠 importlib 猜**）

⚠ 本机没装的包查不到元数据 ⇒ 猜出来就是错的 ⇒ ⇒ 模块名与发行名不同的写死在下面。

⚠⚠ **本守卫自己踩过两个假绿灯**（都是变异自证时抓到的，详见 `docs/knowledge/ledger.md`）：

- **extras 不是传递依赖**：`metadata.requires('sympy')` 里夹着
  `pytest>=7.1.0; extra == "dev"` ⇒ 那**不是** `pip install sympy` 会装的东西；
- **传递依赖的方向反了**：问「scipy 依赖了什么已声明的」⇒ `scipy` 靠 `numpy`
  蒙混过关（**numpy 不带 scipy**）⇒ ⇒ 问的必须是「**谁**要求它」。
"""
from __future__ import annotations

import ast
import re
import sys
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

#: 判据所在的目录（**只扫这些**）—— 技能各自的可选依赖不在其中。
TEST_TREES = [
    "tests", "skills/tests", "memory/tests", "agents/tests",
    "agents/designer/tests", "agents/bridge/tests", "workflows/tests", "app/tests",
]

#: 仓内的「单文件模块」目录：`skills/math/scipy_optimize.py` 可以被 `import scipy_optimize`。
PKGROOTS = [
    "skills", "scripts", "db", "core", "app", "indexer", "workflows",
    "agents", "memory", "telemetry", "bridge", "tests", "plugins", "config",
]

#: 模块名 → 发行名（**只有不同名或大小写不同的才写在这里**）。
DIST_ALIAS = {
    "fitz": "pymupdf",                 # PyMuPDF 的模块名是 fitz
    "yaml": "pyyaml",                  # 发行名是 pyyaml
    "PIL": "pillow",                   # 发行名是 pillow
    "webview": "pywebview",            # 发行名是 pywebview
    "pypandoc": "pypandoc_binary",     # ⚠ 必须带二进制的那份（见 requirements-dev.txt）
    "opentelemetry": "opentelemetry-api",   # 命名空间包，provider 是它
    "dateutil": "python-dateutil",     # 发行名是 python-dateutil
    "graspologic_native": "graspologic-native",  # Python < 3.12 依赖，3.12 未安装时无元数据
    "AppKit": "pyobjc-framework-cocoa",          # macOS 专属 pywebview 传递依赖，Linux 未安装
}

#: **技能各自的可选依赖** —— 本仓**故意不**统一声明（每个技能自己会降级并说清缺什么）。
#: ⚖ 值是**属主文件**：守卫会核对那个文件**真的还 import 着它** ⇒ 清单不会烂掉。
OPTIONAL_SKILL_DEPS = {
    "bs4": "skills/network/web_scrape.py",
    "datasets": "skills/research/hf_dataset_loader.py",
    "feedparser": "skills/network/rss_monitor.py",
    "markdown": "skills/research/markdown_render.py",
    "markdownify": "skills/research/html_to_markdown.py",
    "mistune": "skills/research/markdown_render.py",
    "pint": "skills/math/unit_convert.py",
    "playwright": "skills/network/web_scrape.py",
    "pypdf": "scripts/release/gen_ccf_venues.py",
    "pytesseract": "skills/research/pdf_parser.py",
    "sklearn": "skills/research/semantic.py",
    "trafilatura": "skills/network/web_scrape.py",
    "twscrape": "skills/network/twitter_monitor.py",
    "whisper": "skills/media/audio_transcribe.py",
}

#: **已记账的缺口** —— 不是「可选」，是「本仓知道它没接上，账上写着」。
#: ⚖ 值是**账本出处** ⇒ ⇒ 谁想关掉它，先去账本上划账。
BOOKED_GAPS = {
    "ollama": "D24（增量索引那条路的向量腿从来没接过 · ⛔ 待拍板）",
}

#: 仓内模块 ⇒ 不是第三方依赖。
LOCAL_NAMES = {
    "arxiv_pull", "backup", "benchmarks", "changelog", "check_license",
    "config_migrate", "dependency_check", "distro_detect", "gray_release",
    "install_arxiv_pull", "install_log", "papers_stats_mutant_plugin",
    "prompts", "pull_state_mutant_plugin", "release",
    "rollback", "sandbox", "score_papers",
    "training", "version_check",
}

SKIP_DIRS = {
    ".git", ".venv", "venv", "node_modules", "__pycache__", "dist", "build",
    ".cache", ".runtime", "memory_store", ".mypy_cache", ".pytest_cache",
}

MANIFESTS = ("requirements-app.txt", "requirements-dev.txt")


def _norm_dist(name: str) -> str:
    """PEP 503 发行名归一化（小写 + 连续 `-`/`.`/`_` 折叠为 `-`）。"""
    return re.sub(r"[-_.]+", "-", name.strip().lower())


def _declared_distributions() -> set:
    """两份清单里声明过的发行名（PEP 503 归一化、去掉版本号与 extras）。"""
    out = set()
    for name in MANIFESTS:
        path = ROOT / name
        if not path.is_file():
            continue
        for raw in path.read_text(encoding="utf-8").splitlines():
            line = raw.split("#", 1)[0].strip()
            if not line:
                continue
            dist = line.split(";", 1)[0].strip()      # 去掉环境标记
            dist = dist.split("[", 1)[0]                # 去掉 extras
            dist = dist.split("=", 1)[0].split(">", 1)[0].split("<", 1)[0].split("~", 1)[0]
            dist = _norm_dist(dist)
            if dist:
                out.add(dist)
    return out


def _is_local(name: str) -> bool:
    if name in LOCAL_NAMES:
        return True
    if (ROOT / name).exists():
        return True
    for root in PKGROOTS:
        p = ROOT / root
        if (p / (name + ".py")).exists() or (p / name).is_dir():
            return True
    return False


def _imports_of(path: Path) -> set:
    """这个文件 import 的**完整点号路径**（不是只取顶层）。

    ⚠⚠ **必须留全路径** —— 否则会漏掉一整类依赖（变异自证时抓到）：
    判据写的是 `from skills.math.scipy_optimize import run` ⇒ 顶层是 `skills`
    ⇒ ⇒ 若只跟到 `skills/__init__.py`，就**看不见** `skills/math/scipy_optimize.py`
    里那句 `from scipy.optimize import ...` ⇒ ⇒ **scipy 整个隐形** ⇒ ⇒
    把清单里的 `scipy` 删掉，这条判据**照样绿**。
    """
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    except (SyntaxError, OSError):
        return set()
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                names.add(a.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                names.add(node.module)
    return names


def _repo_files_for(dotted: str):
    """把一个点号路径解析成仓内的文件（可能不止一个命中）。"""
    parts = dotted.split(".")
    hits = []

    def _walk(prefix, rest):
        if not rest:
            if prefix.is_file():
                hits.append(prefix)
            return
        head, rest = rest[0], rest[1:]
        cand = prefix / head
        if rest:
            if cand.is_dir():
                _walk(cand, rest)
            return
        # 末段：文件（`skills/math/scipy_optimize.py`）或包（`skills/__init__.py`）
        if cand.is_file():
            hits.append(cand)
        elif (prefix / (head + ".py")).is_file():
            hits.append(prefix / (head + ".py"))
        elif cand.is_dir() and (cand / "__init__.py").is_file():
            hits.append(cand / "__init__.py")

    _walk(ROOT, parts)
    # 「单文件模块」目录：`skills/math/scipy_optimize.py` 可以被 `import scipy_optimize`
    if len(parts) == 1:
        for root in PKGROOTS:
            cand = ROOT / root / (parts[0] + ".py")
            if cand.is_file():
                hits.append(cand)
    return hits


def _collect():
    """判据那条线上的第三方 import（含经由仓内模块的那一跳）。"""
    stdlib = set(sys.stdlib_module_names)
    seen_files = set()
    extern: dict = {}          # 模块名 → 用它的文件（第一个）

    def visit(path: Path):
        key = str(path)
        if key in seen_files:
            return
        seen_files.add(key)
        for dotted in _imports_of(path):
            if dotted.startswith("_"):
                continue
            top = dotted.split(".")[0]
            if top in stdlib:
                continue
            if _is_local(top):
                # 跟进去：判据用的仓内模块，它自己 import 的东西也得算
                for hit in _repo_files_for(dotted):
                    visit(hit)
                continue
            extern.setdefault(top, str(path.relative_to(ROOT)))

    for tree in TEST_TREES:
        base = ROOT / tree
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.py")):
            if any(part in SKIP_DIRS for part in path.parts):
                continue
            visit(path)
    return extern


def _candidate_dists(module: str):
    """这个模块**可能**由哪些发行名提供（**按优先级**，PEP 503 归一化）。"""
    if module in DIST_ALIAS:
        return [_norm_dist(DIST_ALIAS[module])]
    try:
        dists = metadata.packages_distributions().get(module) or []
        if dists:
            return sorted({_norm_dist(d) for d in dists})
    except Exception:                          # pragma: no cover
        pass
    # ⚠ 装不上 ⇒ 没有元数据 ⇒ 按**同名**算 ⇒ ⇒ 也就是「必须显式声明」
    return [_norm_dist(module)]


def _is_transitive_of_declared(module: str, declared: set) -> bool:
    """有没有**已声明**的包**要求**它？（⚠ 方向：问「谁要求它」）

    ⚠ **extras 不算** —— `extra == "dev"` 那种是**可选**依赖，
    `pip install X` **不会**装它。
    """
    want = {_norm_dist(d) for d in _candidate_dists(module)}
    if not want:
        return False
    for d in declared:
        try:
            reqs = metadata.requires(d) or []
        except Exception:
            continue
        for r in reqs:
            if "extra ==" in r.replace("'", '"'):
                continue
            base = _norm_dist(re.split(r"[\s\[<>=!;(]", r.strip(), 1)[0])
            if base and base in want:
                return True
    return False


def test_两份清单都在():
    """**清单本身**不许缺 —— 缺了就等于「没声明」。"""
    for name in MANIFESTS:
        path = ROOT / name
        assert path.is_file(), (
            "缺 %s ⇒ ⇒ 「判据要装什么」就没人写得下了 ⇒ ⇒ 判据能不能跑"
            "由机器碰巧装了什么决定" % name)


def test_技能可选依赖的属主还活着():
    """`OPTIONAL_SKILL_DEPS` 的每一条，**属主文件必须还在 import 它**。

    ⇒ 否则那条登记就**过期**了（包早就没人用了，却还占着一个「已知例外」）
    ⇒ ⇒ 例外清单会慢慢变成垃圾桶 ⇒ ⇒ 所以每条都要**活着**。
    """
    stale = []
    for module, owner in sorted(OPTIONAL_SKILL_DEPS.items()):
        path = ROOT / owner
        if not path.is_file():
            stale.append("%s（属主文件 %s 不存在）" % (module, owner))
            continue
        tops = {d.split(".")[0] for d in _imports_of(path)}
        if module not in tops:
            stale.append("%s（属主 %s 已经不 import 它了）" % (module, owner))
    assert not stale, (
        "`OPTIONAL_SKILL_DEPS` 里有几条**过期**了 ⇒ ⇒ 例外清单会变成垃圾桶"
        "⇒ ⇒ 要么删掉那一条，要么把属主改对：\n  %s" % "\n  ".join(stale))


def test_判据用到的第三方包都在清单里():
    declared = _declared_distributions()
    extern = _collect()

    missing = {}
    for module, where in sorted(extern.items()):
        if any(d in declared for d in _candidate_dists(module)):
            continue
        if _is_transitive_of_declared(module, declared):
            continue
        if module in OPTIONAL_SKILL_DEPS:
            continue
        if module in BOOKED_GAPS:
            continue
        missing.setdefault(module, []).append(where)

    assert not missing, (
        "判据用到的这些第三方包，**两份清单里都没有**，也不在「技能可选依赖」"
        "或「已记账的缺口」里 ⇒ ⇒ 装不装的机器「碰巧决定判据能不能跑」"
        "⇒ ⇒ 引用判据结果前先看这一行。\n"
        "  · 缺的模块 → 出现在哪\n%s\n"
        "⚠ 修法三选一：\n"
        "  ① 写进 `requirements-app.txt`（运行期要用）或 `requirements-dev.txt`（只有判据要）\n"
        "  ② 它是某个**技能的可选依赖** ⇒ 加进本文件的 `OPTIONAL_SKILL_DEPS`（**带属主文件**）\n"
        "  ③ 它是**已记账的缺口** ⇒ 加进 `BOOKED_GAPS`（**带账本出处**）\n"
        "⚠ 模块名与发行名不同的（`fitz`→`pymupdf` · `yaml`→`pyyaml` · `PIL`→`pillow` · "
        "`webview`→`pywebview` · `pypandoc`→`pypandoc_binary` · `dateutil`→`python-dateutil`）"
        "写在本文件顶部的 `DIST_ALIAS` 里"
        % "\n".join("  %-22s %s" % (m, "; ".join(v[:3])) for m, v in missing.items()))
