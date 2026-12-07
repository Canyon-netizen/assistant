# -*- coding: utf-8 -*-
"""**检索质量探针的查询集：全仓唯一一份**（第四十三轮加 · D34 结清那轮）。

## 为什么要有这个文件

⚖⚠⚠ **2026-10-23 实测**：为了把 D34 结清（账本 §6.29 那一轮开的债），
要在**真库 + 真向量腿**上重跑「检索返回的块能不能直接读/直接引用」
⇒ ⇒ 三个探针都得用**同一批查询**，否则三个数没法互相解释。

⇒ ⇒ 结果发现：**同一批 15 条查询在仓里被抄了两遍**
（`probe_leg_quality.py` 一份 · `probe_vector_leg.py` 一份），
而 `probe_readable_exposure.py` 又是**另一套 6 条**
⇒ ⇒ 三个数**分别**对应三批不同的查询 ⇒ ⇒ 却都被写进账本当成一件事。

⚖⚠⚠ **抄本必然漂，而没有任何一道判据会发现** —— 这正是账本 §7 里记过的那族
事故（「**四道判据都绿**」反而是最危险的信号）：同一份事实散在两处
⇒ ⇒ 改了 A 处忘了 B 处 ⇒ ⇒ 两处报出不同的数 ⇒ ⇒ 而**谁也不知道该信哪个**。

⚖ 本仓的规矩是「**口径只留唯一一份**」（账本 §1.2）⇒ ⇒ 所以：

- ✅ 唯一来源 = `scripts/probes/probe_queries.py`
- ✅ 同族的探针**只许 import**，不许自带字面量
- ✅ 子集（泄漏探针那 2 条）**必须从那一份里挑**，不许另写

## 判据不覆盖的（边界是**故意**划的）

⚖ `scripts/probes/probe_local_retrieval.py`（5 条**中文**查询）与
`scripts/papers/align_fts_rowids.py`（FTS rowid 对齐用的采样词）
**自带查询集是合理的** ⇒ ⇒ 它们量的不是同一件事
⇒ ⇒ 本守卫**故意不碰它们** ⇒ ⇒ 边界写在这里，免得后人以为漏了。
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

#: 盯「同族」的那几个探针（⚠ 边界是**故意**划的，见文件末尾）
SAME_FAMILY = [
    "scripts/probes/probe_leg_quality.py",
    "scripts/probes/probe_vector_leg.py",
    "scripts/probes/probe_readable_exposure.py",
    "scripts/probes/probe_leak_blocks.py",
    # ⚖⚖ **第四十二轮加**：账本 §2.1 的两行 **B 级**结论（分数分得开 · 短块占席位）
    #   原来的探针**不在仓里**（在 `.runtime/` ⇒ gitignore 外）⇒ ⇒ **谁也复算不了**
    #   ⇒ ⇒ 这两个入仓的探针**就是那两行的复核入口** ⇒ ⇒ ⇒ 必须被本守卫盯着
    #   ⇒ ⇒ 否则它们哪天自带一份查询集抄本，又会变成「三个探针三个数」。
    "scripts/probes/probe_score_separation.py",
    "scripts/probes/probe_slot_composition.py",
]

#: 模块顶层赋值成**字面量列表** ⇒ 就是一份抄本
QUERY_LIST_NAMES = {"QUERIES", "DEFAULT_QUERIES", "SAMPLE_QUERIES"}

#: 唯一来源的模块名（`scripts.probe_queries` 或直接 `probe_queries`）
SOURCE_MODULES = {"scripts.probes.probe_queries", "probe_queries"}


def _literal_query_lists(src: str) -> list:
    """⚖ 返回「模块顶层、被赋成字符串字面量列表」的变量名。

    ⚖⚠ **只看模块顶层**（`tree.body`）⇒ ⇒ 函数内部的局部变量不算
    ⇒ ⇒ 否则判据会误伤「在函数里拼一条临时查询」那种正当写法。
    """
    tree = ast.parse(src)
    out = []
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        if not isinstance(node.value, (ast.List, ast.Tuple)):
            continue
        has_str = any(isinstance(e, ast.Constant) and isinstance(e.value, str)
                      for e in node.value.elts)
        if not has_str:
            continue
        for tgt in node.targets:
            if isinstance(tgt, ast.Name) and tgt.id in QUERY_LIST_NAMES:
                out.append(tgt.id)
    return out


def _imports_from_source(src: str) -> set:
    """⚖ 返回「从唯一来源 import 进来的名字」。"""
    tree = ast.parse(src)
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module in SOURCE_MODULES:
            for alias in node.names:
                out.add(alias.name)
    return out


def _probe(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


# ─────────── 唯一来源本身 ───────────

def test_唯一来源必须存在() -> None:
    """⚖ 没有唯一来源 ⇒ 「口径只留一份」这条规矩无处落地。"""
    src = ROOT / "scripts" / "probes" / "probe_queries.py"
    assert src.is_file(), "scripts/probes/probe_queries.py 不存在 ⇒ 查询集没有唯一来源"


def test_唯一来源必须导出查询集() -> None:
    """⚖ 唯一来源必须给出**一批**查询（15 条这一档是账本 §6.11 用的那批）。"""
    sys.path.insert(0, str(ROOT))
    from scripts.probes.probe_queries import PROBE_QUERIES  # noqa: PLC0415

    assert isinstance(PROBE_QUERIES, list), type(PROBE_QUERIES)
    assert len(PROBE_QUERIES) >= 10, (
        "唯一来源只有 %d 条查询 ⇒ ⇒ 账本里那些数（15 条那批）就没法复算了"
        % len(PROBE_QUERIES))
    assert all(isinstance(q, str) and q.strip() for q in PROBE_QUERIES), PROBE_QUERIES
    # ⚠ 不许有重复（重复 ⇒ 那个查询被量两遍 ⇒ 分母被算歪）
    assert len(set(PROBE_QUERIES)) == len(PROBE_QUERIES), "唯一来源里有重复查询"


# ─────────── 同族探针不许自带抄本 ───────────

def test_同族探针不许自带查询集抄本() -> None:
    """⚖⚠ **本文件的核心一条**。

    ⚖ 抄本 ⇒ 两处报不同的数 ⇒ ⇒ 而**没有一道判据会发现**
    ⇒ ⇒ 所以每个同族探针的模块顶层都不许有查询集字面量。
    """
    bad = {}
    for rel in SAME_FAMILY:
        names = _literal_query_lists(_probe(rel))
        if names:
            bad[rel] = names
    assert not bad, (
        "这些探针自带了一份查询集抄本（%r）⇒ ⇒ 同一份事实散在多处 ⇒ ⇒ "
        "抄本之间必然漂 ⇒ ⇒ 唯一来源是 scripts/probes/probe_queries.py" % bad)


def test_同族探针必须从唯一来源取() -> None:
    """⚖ 判据的反面：光「不许抄」不够 ⇒ ⇒ 还得**真的去取**那份。"""
    missing = []
    for rel in SAME_FAMILY:
        names = _imports_from_source(_probe(rel))
        if not (names & {"PROBE_QUERIES", "LEAK_PROBE_QUERIES"}):
            missing.append(rel)
    assert not missing, (
        "这些探针没有从 scripts/probes/probe_queries.py 取查询：%r" % missing)


def test_子集必须从那一份里挑() -> None:
    """⚖ 泄漏探针那 2 条是那 15 条的**子集** ⇒ ⇒ 不许另写一份。"""
    from scripts.probes.probe_queries import (LEAK_PROBE_QUERIES,  # noqa: PLC0415
                                       PROBE_QUERIES)

    assert LEAK_PROBE_QUERIES, "泄漏探针的子集空了"
    missing = [q for q in LEAK_PROBE_QUERIES if q not in PROBE_QUERIES]
    assert not missing, (
        "这 %d 条不在唯一来源里 ⇒ ⇒ 它们是**另抄的一份**：%r" % (len(missing),
                                                              missing))


# ─────────── 牙齿自证（不许只搜字符串） ───────────

def test_守卫自己必须能判红() -> None:
    """⚠⚠ **每条判据都要有一条对应的变异** ⇒ ⇒ 否则它可能只是个恒真的摆设。

    ⚖ 本条自证**判据本身**：拿一段**造出来的**源码喂给同一个检查函数
    ⇒ ⇒ 带字面量列表的 ⇒ 必须被抓出来；只 import 的 ⇒ 必须放过。
    """
    bad_src = "QUERIES = ['a', 'b']\n"
    good_src = "from scripts.probes.probe_queries import PROBE_QUERIES\n"

    assert _literal_query_lists(bad_src), "守卫对「自带抄本」的源码没反应"
    assert not _literal_query_lists(good_src), "守卫把「只 import」误判成抄本"
    # ⚖ 函数内部的局部变量不算抄本（正当写法）
    local_src = "def f():\n    QUERIES = ['x']\n    return QUERIES\n"
    assert not _literal_query_lists(local_src), (
        "守卫把函数内的局部变量误判成模块级抄本")


def test_名字白名单外的赋值不算抄本() -> None:
    """⚖ 守卫只盯「查询集」那几种名字 ⇒ ⇒ 别把无关的模块级常量误伤。"""
    src = "OTHER_THING = ['a', 'b']\n"
    assert not _literal_query_lists(src), "守卫把无关常量误判成查询集抄本"
