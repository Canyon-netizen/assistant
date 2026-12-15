"""agents/ 下"写完了但没人用"的模块，必须与 CLAUDE.md 写出来的完全一致。

## 起因（2026-10-02）

CLAUDE.md 的「Stage 3 高级智能完成」里，C2 / C3 / C5 三个系列都标着 ✅，
读者会理所当然地以为「这些能力在产品里生效」。实测不是：

按**符号**扫全仓生产代码（模块顶层的 def/class 是否出现在**别的非测试文件**里），
`agents/` 下 17 个模块没有任何生产调用方，合计约 4600 行 —— 其中 C2 高级模式
占 9 个（CoT / ReAct / Plan-Execute / Self-Reflection / Fallback / Rollback /
Interrupt / Timeout / CostEstimator，只有 Retry 真的被 `workflow_editor/retry.py` 用了）。

代码在、测试在、文档说 ✅，但产品一次都没调用过。

## 这条测试钉的是什么

不是"这些模块必须被接上"——接线是产品决策（接 `cot` 要先定推理链怎么落盘，
接 `timeout` 要定它和 workflow 引擎的超时谁大），测试无权替用户定。

钉的是**文档与现实不许分家**：

1. 实测出来的「零调用方集合」必须等于 EXPECTED_UNWIRED
2. 集合里每个名字必须出现在 CLAUDE.md 里（不许悄悄从文档里删掉）
3. CLAUDE.md 里那段警告不许被整段删除

于是：谁把某个模块接上了 → 第 1 条红 → 他必须回来把测试和文档一起改；
谁把文档删了 → 第 2/3 条红。

## 判据为什么是"符号"而不是"import 语句"

`from agents.designer import CoTPromptBuilder` 这一行**不含字符串 "cot_prompt"**，
按模块路径 grep 会把一个真在用的模块误报成孤儿（我第一版就栽在这，
差点报出"DesignerAgent 集成是假的"——它是真的）。

同理，`agents/__init__.py` 里的再导出**不算调用方**：那是中转站，
"符号出现在 __init__.py" 恰恰是"声明了却没人用"最容易藏身的地方。
所以分成 A（零引用）/ B（只在 __init__ 里）两类记在本测试里。

本测试**没有**验证"import 了就真的在运行时被调用"——那需要覆盖率，
不是静态判据能回答的。所以它只说"没有任何生产代码提到过它"，不说"永远不会被执行"。
"""

from __future__ import annotations

import ast
import builtins
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
AGENTS = ROOT / "agents"
CLAUDE_MD = ROOT / "CLAUDE.md"

EXCLUDE_PARTS = {
    ".venv", "venv", ".runtime", ".cache", ".git", "node_modules",
    "dist", "build", "__pycache__", "memory_store", "tests",
}

#: 仅排除仓库顶层独立子树 `harness/`，保留 `core/harness/`、`benchmarks/harness/` 等 Python 子包。
EXCLUDE_ROOT_DIRS = {"harness"}

#: Python 内置符号名与通用入口名 `main` 极易与无关代码撞名
#: （如 `core/execution/adapter.py` 的内置 `InterruptedError` 撞上 `agents/interrupt.py`，
#: 以及各处局部/外部 `main` 撞上 `agents/fact_checker_fuzzy.py`）。
#: 命中这类符号时，必须核实引用文件确实 import 了目标模块才算数。
_AMBIGUOUS_SYMBOLS = frozenset(dir(builtins)) | {"main"}

# ── 实测得到的集合（2026-10-03 重测）────────────────────────────
# A 类：零引用，连包 __init__.py 的再导出都没有
EXPECTED_ZERO_REF = {
    "agents/plan_execute.py",
    "agents/react.py",
    "agents/self_reflection.py",
    "agents/cot.py",
    "agents/cost_estimator.py",
    "agents/interrupt.py",
    "agents/timeout.py",
    "agents/rollback.py",
    "agents/fallback.py",
    "agents/calibration.py",
    # ⚠ 2026-10-03 新进：`MultiDimScorer` 只在 `agents/online_learner.py:104`
    #   的一句**注释**里被提到（「初始参数对齐 ThresholdConfig +
    #   MultiDimScorer 默认值：」）。文本匹配把它算成了已接线，
    #   于是它一直不在名单里 —— 这条守卫的全部意义就是「文档不许和
    #   现实分家」，而它自己在分家。
    "agents/scorer.py",
    # ⚠⚠ 2026-10-07 新进两个，**同一个 bug 的第三次出现**：
    #   retry            —— `workflow_editor/retry.py` 自己定义了
    #     `class RetryConfig` / `class RetryStrategy`（第 18/27 行），
    #     接着在自己体内用它们（第 30/31/74 行的类型标注与构造调用）。
    #     那些**使用**产生的是 `ast.Name` ⇒ 被当成了「外部引用」。
    #     而全仓对 `agents/retry.py` 的真实引用是 **0** ——
    #     那两份是完全独立的两套实现。
    "agents/retry.py",
    #   fact_checker_fuzzy —— 导出 FuzzyMatch / FuzzyFactChecker / main，
    #     而 `agents/__init__.py` 里对它 **0 命中**。
    #     它的「命中」来自 `main` 这个约定俗成的入口函数名，
    #     撞上了 `app/__init__.py:main` 与 `app/backend/__init__.py:main`。
    #     ⇒ 已给 B 类判定加一道「那个 __init__ 真的 import 了这个模块吗」。
    "agents/fact_checker_fuzzy.py",
    # ⚠⚠⚠ 2026-10-07 再加一个 —— **同族第四次**，而且这次被当成事实
    #   写进了本文件自己的注释：
    #     「c4_extra 6 个符号只在 `skills/__init__.py` 被再导出」
    #   实测（2026-10-07 复核）：
    #     `skills/router_extensions.py:43` 是**它自己的** `class SkillDependencyGraph:`
    #     而 `skills/router_extensions.py` 全文对 `c4_extra` **零命中**
    #     `skills/__init__.py` 是 `from .router_extensions import (...)`，
    #     拿的是**它自己那套**，不是 agents 这边。
    #   ⇒ `agents/routing_extras.py` 与 `skills/router_extensions.py` 是**两套独立实现**，
    #     只是 6 个类名一样。而那条「已被再导出」的结论当年就写进了注释，
    #     守卫据此判成 B 类 —— **一个错误诊断被固化成了判据的输入**。
    #   ⚠ 与上面三个的区别：它连「本文件定义的符号不该算引用」这道都过了
    #     （`skills/__init__.py` 确实有 `Name` 引用），得追到
    #     「那些引用最终来自哪个模块」才分得开。
    "agents/routing_extras.py",
}
# B 类：只在包 __init__.py 里被再导出（中转站，不是调用点）
EXPECTED_REEXPORT_ONLY = {
    # 2026-10-11 C-041-3：设计接口的临时聚合器移除，个人评分改为真实 SQLite。
    # 此模块保留为独立算法库，已没有生产调用；不得靠无意义调用维持“已接线”。
    "agents/designer/feedback_aggregator.py",
    "agents/false_positive_controller.py",
    "agents/designer/ab_testing.py",
    "agents/designer/history_cache.py",
    "agents/designer/fail_safe.py",
    "agents/designer/streaming.py",
    # ⚠ 2026-10-03 新进两个（同样是「只在注释里被提到」被误判成已接线）：
    #   consistency_checker 4 个符号在 `agents/__init__.py`
    #   online_learner       4 个符号在 `agents/__init__.py`
    #   （`agents/online_learner.py` 的 `OnlineLearner` 与
    #    `agents/fact_check_extras.py:234` 的 `class OnlineLearner` 同名但是两个类；
    #    文本匹配分不出来，AST 收引用不收定义才分得出来。）
    "agents/consistency_checker.py",
    "agents/online_learner.py",
    # ⚠ 2026-10-07 新进两个（同样是撞名被误判成已接线）：
    #   c10_phase        —— `agents/__init__.py` 真的再导出了它（20 个符号）
    #   threshold_config —— `agents/__init__.py` 与 `telemetry/__init__.py`
    #     都再导出了它的 ThresholdConfig / ThresholdManager
    "agents/advanced_intelligence.py",
    "agents/threshold_config.py",
}
# ⚠ 2026-10-03 移出：`agents/explainer.py`
#   它**真的**接上了 —— `skills/research/citation_check.py:165` 是
#   `return CheckExplainer().explain_simple(results)`（裸 `ast.Name`）。
#   来历：`4214483`「explainer 的 verdict 是算了、传了、然后丢掉的 —— 假绿」。
#   ⇒ 那笔接上了它却没有回来更新这份期望，于是这条守卫在 main 上一直红
#     —— 它正确地抓到了「有人接上了但文档没跟着改」，这正是它的职责。
#
# ⚠⚠ 这条守卫有**一条已知的边界**，写在这里而不是让它悄悄决定名单：
#   **跨包撞名分不出来**。实测
#   `benchmarks/harness/__init__.py:39` 从 `benchmarks.harness.consistency`
#   import 的 `ConsistencyChecker`（评分一致性）与
#   `agents/consistency_checker.py` 的 `ConsistencyChecker`（事实核查一致性）
#   **是两个类**，但符号名相同 ⇒ 本守卫把后者误判成「已接线」。
#   要分清得追 import 的**来源模块**（`from X import Y` 里的 X），
#   那是另一件事；这里先如实标注，不假装没有这个边界。
EXPECTED_UNWIRED = EXPECTED_ZERO_REF | EXPECTED_REEXPORT_ONLY

# CLAUDE.md 里那段警告的锚点（不许被整段删掉）
DOC_MARKER = "上面这些 ✅ 说的是「模块写完了」，不等于「产品用上了」"


def _iter_production_py() -> list[Path]:
    out: list[Path] = []
    for dirpath, dirnames, filenames in __import__("os").walk(ROOT):
        base = Path(dirpath)
        dirnames[:] = [
            d for d in dirnames
            if d not in EXCLUDE_PARTS
            and not (base == ROOT and d in EXCLUDE_ROOT_DIRS)
        ]
        for fn in filenames:
            if fn.endswith(".py"):
                p = base / fn
                rel_parts = p.relative_to(ROOT).parts
                if rel_parts and rel_parts[0] in EXCLUDE_ROOT_DIRS:
                    continue
                if not any(x in EXCLUDE_PARTS for x in rel_parts):
                    out.append(p)
    return out


def _public_symbols(path: Path) -> list[str]:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, SyntaxError):
        return []
    syms = []
    for node in tree.body:  # 只看顶层
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if not node.name.startswith("_"):
                syms.append(node.name)
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name) and t.id.isupper():
                    syms.append(t.id)
    return syms


def _referenced_symbols(path: Path) -> set[str]:
    """这个文件在**代码里**引用/定义了哪些符号名（注释与 docstring 不算）。

    ⚠⚠ 2026-10-03 修：原来 `_measure` 用 `pat.search(text)` 匹配**原始文本**，
    于是两件事都被算成「已接线」：

      ① **注释里提到**符号名。实测：
           `MultiDimScorer` 出现在 `agents/online_learner.py:104`
           「初始参数对齐 ThresholdConfig + MultiDimScorer 默认值：」
         —— 那是一行注释，不是调用。
      ② **别的模块自己定义了同名类**。实测：
           `agents/fact_check_extras.py:234` 是 `class OnlineLearner:`，
           与 `agents/online_learner.py` 的 `OnlineLearner` **是两个类**，
           文本匹配分不出来。
         ⇒ ② 比 ① 更隐蔽：它在源码里、语法上完全合法，只看文本无从分辨。

      代价是实打实的：`scorer` / `online_learner` / `consistency_checker` /
      `c4_extra` 这 4 个模块**本来就该在监督名单里，却悄悄溜出去了**。
      这条守卫的全部意义就是「文档不许和现实分家」，而它自己在分家。

    ⚠ 所以必须用 AST。注释（`#`）与文档字符串（`ast.get_docstring` 所在的
      Expr/Constant）都不是 `Name` / `Attribute` / `Import`，自然被排除。

    ⚠⚠ **只收引用，不收定义**。第一版顺手把 `ClassDef` / `FunctionDef` 的
      名字也加进去了 —— 那等于把上面 ② 那个缺陷**原样装回来**：
      `class OnlineLearner:` 的 `name` 字段是字符串、不是 `ast.Name`，
      只有函数体里的引用才产生 `Name`。所以定义天然不会被收进来。
    """
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, SyntaxError):
        return set()

    # ⚠⚠⚠ 2026-10-07 补：**扣掉这个文件自己定义的符号。**
    #
    # 上一版（2026-10-03）只扣了 `ClassDef` / `FunctionDef` 的 `name` 字段
    # —— 那只挡住了「定义本身」，**挡不住「使用」**：
    # 一个模块**用自己定义的同名类**时产生的是 `ast.Name`
    # （函数体里的引用、类型标注），照收不误。
    #
    # 实测踩到的就是这一处（同一个 bug 的第三次出现）：
    #     workflow_editor/retry.py:18  class RetryConfig:     ← 它自己的
    #     workflow_editor/retry.py:27  class RetryStrategy:   ← 它自己的
    #     workflow_editor/retry.py:30  def __init__(self, config: Optional[RetryConfig])
    #     workflow_editor/retry.py:74  def get_strategy(...) -> RetryStrategy:
    # ⇒ 这四行让守卫以为 `agents/retry.py` **被 workflow_editor 用上了**，
    #   而全仓对 `agents.retry` 的真实引用是 **0**（那两份是各自独立的实现）。
    #   后果：`agents/retry.py` 不在监督名单里 ⇒ CLAUDE.md 那份「零引用」
    #   清单与现实分家 —— **正是这条守卫存在的意义被它自己破坏**。
    #
    # 为什么这一处比前两次更隐蔽：它在**源码里、语法上完全合法**，
    # 名字一样、类型标注一样、构造调用一样，只是分属两个不同的类。
    #
    # ⚠ 残余边界仍在：`from agents import X` 这种**再导出后按包取**的写法，
    #   静态上分不清 X 来自哪个子模块（本文件开头已标注那个边界，
    #   这里不假装已经解决）。
    local = _local_bindings(tree)

    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            out.add(node.id)
        elif isinstance(node, ast.Attribute):
            out.add(node.attr)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for a in node.names:
                # ⚠ import 的名字**不能**扣：它正是「谁真的引入了这个符号」的证据。
                out.add(a.asname or a.name)
                out.add(a.name.split(".")[-1])
    return out - local


def _local_bindings(tree: ast.Module) -> set[str]:
    """本文件在**顶层**绑定的名字 —— 它们遮蔽同名外来符号。"""
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name):
                    names.add(t.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
    return names


def _imports_module(init_path: Path, module_path: Path) -> bool:
    """`init_path`（某个包的 `__init__.py`）有没有**真的能拿到** `module_path` 的符号。

    这是「再导出」的**必要**条件 —— 光有同名符号出现不算。
    实测两个方向都会出错，所以两刀都要：

      ✗ 撞名：`agents/fact_checker_fuzzy.py` 导出 `main`，
        `app/__init__.py` 也有个 `main` ⇒ 符号名撞上了，
        而 `agents/__init__.py` 对它 **0 命中**。
      ✓ 两跳：`agents/routing_extras.py` 的 6 个路由符号经
        `skills/router_extensions.py` 再导出，`skills/__init__.py` 是
        **从 `.c4_phase` 导入**的 —— 它并不直接 import `agents.routing_extras`。
        只认一跳会把真再导出**误降级**成零引用。

    ⇒ 所以要顺着 import 链查（最多两跳）：
        init 直接 import 该模块            → 真
        init import 的某个模块再导出它      → 也算真（两跳）

    ⚠ 刻意**不**认 `from agents import FuzzyMatch` ——
      那种写法分不清 FuzzyMatch 来自哪个子模块，属本文件开头声明的
      「残余边界」，不假装已经解决。
    """
    stem = module_path.stem
    try:
        tree = ast.parse(init_path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, SyntaxError):
        return False

    # init 自己 import 的模块名集合（相对名一律按**文件名**记，
    # 因为本仓的相对 import 都是同包兄弟）
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if mod:
                imported.add(mod.split(".")[-1])
            for a in node.names:
                imported.add(a.name)
        elif isinstance(node, ast.Import):
            for a in node.names:
                imported.add(a.name.split(".")[-1])

    if stem in imported:
        return True

    # ⚠⚠ 这里**曾经**有一个「第二跳」（init → 兄弟模块 → 本模块）的查找，
    #   因为 `agents/routing_extras.py` 的 6 个路由符号是经
    #   `skills/router_extensions.py` 转发、`skills/__init__.py` 再从 `.c4_phase` 导入的。
    #   **2026-10-07 实测：那一跳在全仓命中 0 次**（逐个包装计数，零命中）。
    #   原因是最后查清的事实：`skills/router_extensions.py:43` 有**它自己的**
    #   `class SkillDependencyGraph`，全文对 `c4_extra` 零命中
    #   ⇒ 两个文件是**两套独立实现**，那条链根本不存在。
    #   ⇒ 那段代码是纯死代码，已删。留着的唯一效果是让下一个人以为
    #     「再导出可以经中间模块」，而事实是本仓没有这种接法。
    return False


def _measure() -> tuple[set[str], set[str]]:
    prod = _iter_production_py()
    # 一次性预解析：每个文件 → 它在代码里引用了哪些符号名。
    # 原来是对每个符号 `re.search` 一遍全文，O(符号 × 文件 × 长度)；
    # 预解析后符号匹配是 O(1) 查表，3379 个文件也跑得动。
    sym_index: dict[Path, set[str]] = {p: _referenced_symbols(p) for p in prod}

    modules = [p for p in prod if AGENTS in p.parents and p.name != "__init__.py"]
    zero_ref, reexport = set(), set()
    for f in modules:
        syms = _public_symbols(f)
        if not syms:
            continue
        real_hit = False
        init_hit = False
        for sym in syms:
            for p, names in sym_index.items():
                if p == f:  # 只排自身，不排同包兄弟（那也是正当调用方）
                    continue
                if sym not in names:
                    continue
                if sym in _AMBIGUOUS_SYMBOLS and not _imports_module(p, f):
                    # Python 内置符号（如 InterruptedError）或通用入口名 `main`
                    # 只有在该文件真正导入了目标模块时才算真实引用，避免跨模块/内置撞名。
                    continue
                if p.name == "__init__.py":
                    # ⚠⚠⚠ 2026-10-07 补一刀：**符号名撞上不算再导出。**
                    #
                    # 实测踩到的：`agents/fact_checker_fuzzy.py` 导出
                    #     FuzzyMatch / FuzzyFactChecker / main
                    # 而 `agents/__init__.py` 里对它 **0 命中**。
                    # 它的「命中」来自 `main` —— 一个约定俗成的入口函数名，
                    # 于是 `app/__init__.py:main`、`app/backend/__init__.py:main`
                    # 全都「引用」了它。
                    #
                    # ⇒ 光靠符号名无法回答「这个 __init__ 是不是在再导出这个模块」。
                    #   必须看它**有没有真的 import 这个模块**。
                    #   而这一刀必须真的有效：下面 `test_零引用与再导出的分类不许靠撞名`
                    #   带着 `fact_checker_fuzzy` 这个真人真事做负控。
                    if _imports_module(p, f):
                        init_hit = True
                else:
                    real_hit = True
                    break
            if real_hit:
                break
        rel = f.relative_to(ROOT).as_posix()
        if real_hit:
            continue
        (reexport if init_hit else zero_ref).add(rel)
    return zero_ref, reexport


def test_measured_set_matches_expectation():
    zero_ref, reexport = _measure()
    assert zero_ref == EXPECTED_ZERO_REF, (
        "「零引用」模块集合变了。\n"
        f"  新出现: {sorted(zero_ref - EXPECTED_ZERO_REF)}\n"
        f"  不见了: {sorted(EXPECTED_ZERO_REF - zero_ref)}\n"
        "  有人把模块接上了 → 请把它从 tests/repo_hygiene/"
        "test_agents_unwired_claims.py 的 EXPECTED_* 里删掉，"
        "并同步更新 CLAUDE.md 的那张表。"
    )
    assert reexport == EXPECTED_REEXPORT_ONLY, (
        "「只在 __init__.py 再导出」的模块集合变了。\n"
        f"  新出现: {sorted(reexport - EXPECTED_REEXPORT_ONLY)}\n"
        f"  不见了: {sorted(EXPECTED_REEXPORT_ONLY - reexport)}\n"
        "  请同步更新测试与 CLAUDE.md。"
    )


def _wiring_block(doc: str) -> str:
    """只取那段「✅ 不等于产品用上了」的警告块。

    ⚠ 第一版这里直接搜**整篇文档**，于是变异 M2（把 `fallback` 从那张表里删掉）
    照样全绿 —— 因为 CLAUDE.md 第 39 行的 C2 模块清单里本来就有 `fallback`。
    **断言声称检查「那张表」，实际读的是全文** ⇒ 范围错位，判据名不副实。
    所以这里必须先切出块，再在块内判。
    """
    i = doc.find(DOC_MARKER)
    assert i != -1, f"CLAUDE.md 里找不到警告块锚点: {DOC_MARKER!r}"
    rest = doc[i + len(DOC_MARKER):]
    m = re.search(r"\n(?:##|- \*\*)", rest)   # 到下一个章节/顶层条目为止
    return rest[: m.start()] if m else rest


def test_doc_lists_every_unwired_module():
    doc = CLAUDE_MD.read_text(encoding="utf-8")
    block = _wiring_block(doc)
    missing = []
    for rel in sorted(EXPECTED_UNWIRED):
        stem = Path(rel).stem
        if not re.search(rf"\b{re.escape(stem)}\b", block):
            missing.append(stem)
    assert not missing, (
        f"这些模块实测零生产调用方，但警告块里找不到对应条目: {missing}\n"
        " 文档不许悄悄删掉它们 —— 那正是「声明了却没人用」藏身的地方。\n"
        "（第一版这里搜的是整篇文档，于是第 39 行 C2 清单里的 `fallback` "
        "把删表格的动作掩盖了，变异 M2 逃过。）"
    )


def test_doc_warning_section_not_deleted():
    doc = CLAUDE_MD.read_text(encoding="utf-8")
    assert DOC_MARKER in doc, (
        "CLAUDE.md 里那段「✅ 不等于产品用上了」的警告被删了。\n"
        f"  锚点: {DOC_MARKER!r}\n"
        "只要 EXPECTED_UNWIRED 还非空，这段就必须留着 —— "
        "否则读者会把 C2/C3/C5 的 ✅ 读成「这些能力在生效」。"
    )


# ═════════ 负控：证明上面那两道刀**真的有牙齿** ═════════
#
# 这两条不是装饰。本守卫已经因为「分类判据太松」放过 4 个模块
# （retry / fact_checker_fuzzy / c10_phase / threshold_config），
# 其中 c4_extra 的错误结论还被当成事实写进了本文件自己的注释。
#
# ⇒ 光有「实测集合 == 期望集合」那条是不够的：它对**判据本身的退化**
# 完全不敏感 —— 判据退化成「什么都不算引用」，名单只会变大，
# 而期望集合是我自己写的，一起变大就照样绿。
#
# ⇒ 用**这四个已知真相**钉住分类，判据退化时立刻红。

def test_零引用与再导出的分类不许靠撞名():
    """四个已知真相，逐个核对分类。

    - `retry` / `fact_checker_fuzzy`：**A 类**（真零引用）
      前者被 `workflow_editor/retry.py` 的**同名自有类**使用，
      后者被 `app/__init__.py:main` 这个**约定名**撞上。
    - `c10_phase` / `threshold_config`：**B 类**（真被 `agents/__init__.py` 再导出）
      这两个是反向的负控 —— 防止「一刀把真再导出也砍成 A」。

    ⚠ 双向都要有：只测 A 的话，一个「把所有引用都当撞名」的判据
      会把 B 也砍进 A 而照样绿。
    """
    zero_ref, reexport = _measure()

    for mod in ("agents/retry.py", "agents/fact_checker_fuzzy.py",
                "agents/routing_extras.py"):
        assert mod in zero_ref, (
            "%s 应判成零引用（A 类）。它被误判成已接线，"
            "说明「扣掉引用方自己定义的符号」或「追 import 来源」"
            "这两道刀又退化了。" % mod)
        assert mod not in reexport, "%s 被误判成再导出" % mod

    for mod in ("agents/advanced_intelligence.py", "agents/threshold_config.py"):
        assert mod in reexport, (
            "%s 真的被 agents/__init__.py 再导出了（`from .xxx import ...`），"
            "必须留在 B 类。若它掉进 A，说明这道刀砍得太狠 —— "
            "「追 import 来源」不能只认一跳。" % mod)


def test_判定不许退化成什么都不算引用(tmp_path):
    """负控：判据整体失效时这条必须红。

    在临时夹具里定义同名自有类 `RetryConfig` / `RetryStrategy` 并使用之；
    正常情况下「扣本地定义」会排除它，`agents/retry.py` 保持零引用；
    关闭「扣本地定义」后，`agents/retry.py` 应当立刻溜回「已接线」。
    """
    import ast as _ast

    fixture = tmp_path / "local_retry.py"
    fixture.write_text(
        "class RetryConfig:\n    pass\n\n"
        "class RetryStrategy:\n    pass\n\n"
        "def _use() -> RetryStrategy:\n    return RetryStrategy()\n",
        encoding="utf-8",
    )
    orig_iter = _iter_production_py
    orig_refs = _referenced_symbols

    def iter_with_fixture():
        return [*orig_iter(), fixture]

    def 退化(path):
        """不扣本地定义 —— 复现旧版行为。"""
        try:
            tree = _ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        except (OSError, SyntaxError):
            return set()
        out = set()
        for node in _ast.walk(tree):
            if isinstance(node, _ast.Name):
                out.add(node.id)
            elif isinstance(node, _ast.Attribute):
                out.add(node.attr)
            elif isinstance(node, (_ast.Import, _ast.ImportFrom)):
                for a in node.names:
                    out.add(a.asname or a.name)
                    out.add(a.name.split(".")[-1])
        return out

    globals()["_iter_production_py"] = iter_with_fixture
    try:
        zero_ok, _ = _measure()
        assert "agents/retry.py" in zero_ok, "前置条件不成立，跳过本条"
        globals()["_referenced_symbols"] = 退化
        退化后, _ = _measure()
    finally:
        globals()["_iter_production_py"] = orig_iter
        globals()["_referenced_symbols"] = orig_refs

    assert "agents/retry.py" not in 退化后, (
        "把「扣本地定义」关掉后，agents/retry.py 仍然判成零引用 —— "
        "要么这个负控没生效（`_measure` 用了别的路径），"
        "要么判定退化成了「什么都不算引用」")


def test_内置名与main撞名不误判且真实导入能检出(tmp_path):
    """负控：内置符号 / 局部或他处 `main` 不应触发误报，但真实导入目标模块必须检出。"""
    collision_fixture = tmp_path / "collision_only.py"
    collision_fixture.write_text(
        "from core.nightly_paper_ingest import main\n\n"
        "def run() -> None:\n"
        "    main = []\n"
        "    try:\n"
        "        raise InterruptedError('builtin only')\n"
        "    except InterruptedError:\n"
        "        _ = main\n",
        encoding="utf-8",
    )
    real_interrupt_fixture = tmp_path / "real_interrupt_user.py"
    real_interrupt_fixture.write_text(
        "from agents.interrupt import InterruptedError\n\n"
        "def fail() -> None:\n"
        "    raise InterruptedError('from agents.interrupt')\n",
        encoding="utf-8",
    )
    real_fuzzy_fixture = tmp_path / "real_fuzzy_user.py"
    real_fuzzy_fixture.write_text(
        "from agents.fact_checker_fuzzy import main\n\n"
        "def run() -> None:\n"
        "    main()\n",
        encoding="utf-8",
    )

    orig_iter = _iter_production_py
    try:
        globals()["_iter_production_py"] = lambda: [*orig_iter(), collision_fixture]
        zero_collision, _ = _measure()
        assert "agents/interrupt.py" in zero_collision
        assert "agents/fact_checker_fuzzy.py" in zero_collision

        globals()["_iter_production_py"] = lambda: [*orig_iter(), real_interrupt_fixture]
        zero_real_int, _ = _measure()
        assert "agents/interrupt.py" not in zero_real_int, (
            "真实导入 agents.interrupt.InterruptedError 后未被检出"
        )

        globals()["_iter_production_py"] = lambda: [*orig_iter(), real_fuzzy_fixture]
        zero_real_fuzzy, _ = _measure()
        assert "agents/fact_checker_fuzzy.py" not in zero_real_fuzzy, (
            "真实导入 agents.fact_checker_fuzzy.main 后未被检出"
        )
    finally:
        globals()["_iter_production_py"] = orig_iter
