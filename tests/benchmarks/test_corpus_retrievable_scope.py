"""tests/benchmarks/test_corpus_retrievable_scope.py

守卫：语料指纹里「检索能碰到几篇」这个数，**不许用正文腿冒充**。

## 缺陷（2026-10-07 真库实测发现）

`benchmarks/harness/corpus.py` 的 docstring 白纸黑字写着：

    ⚠ ``searchable_papers`` 才是 **rag 真正能用的论文数**。

而 `searchable_papers = count(DISTINCT paper_id) FROM chunks`
——那是**正文腿**。它在 2026-10-06 成立，是因为那时
`official_proceedings` 15207 篇「有摘要 0」，正文腿**就是**全部。

⚠⚠ **摘要回填之后它就反了，而且是低报**：

| 口径 | 真库实测 | 占比 |
|---|---|---|
| `papers` | 18142 | 100% |
| `searchable_papers`（正文腿） | **799** | 4.4% |
| `abstract_papers`（摘要腿） | 18133 | 99.9% |
| **`retrievable_papers`（并集）** | **18134** | **99.9%** |

⇒ 拿 799 当「rag 能用的论文数」，是把覆盖面**低报 22.7 倍**。
⇒ 而且它低报的方向恰恰是**让读的人以为自己的库更差**，
   与它当初被造出来时治的病（高报）**同一个病、相反的方向**。

## 决定性实验（不是推理）

拿两篇「有摘要、**没有正文块**」的论文，用摘要里的词去检索自己：

    arxiv:2607.14416（CausalGraphX） → 召回自己，排 **top-1**
    arxiv:2603.10211（ViDia2Std）    → 召回自己，排 **top-1**

⇒ 摘要腿能独立交出载荷（`indexer/search.py::_fts_meta` 的 `meta_only`
通道），两腿是**并集**关系，不是包含关系。

⇒ 这个错误已经落进交付文档 `docs/experiments/llm-exp-method.md`
的语料表（写着「searchable_papers 799（4.4%）」），
所以它不只是代码里的注释问题。

## fixture 的算术（先算对，再写断言）

`abstract_heavy_db` 10 篇：

    both1 both2 both3   有正文块 + 有摘要   ⇒ 两条腿都算
    abs1 … abs5         只有摘要            ⇒ 5 篇
    none1 none2         既没摘要也没块       ⇒ **这 2 篇真搜不到**

    摘要腿  = 3 + 5   = 8
    正文腿  = 3
    并集    = 8 + 3 − 3 = **8**   （both 三个在两边都被数过一次）
    真搜不到 = 10 − 8  = **2**

⚠ 并集不能写成 8+5=13 或 9：那种数法把 `both*` 重复计了 ——
「4.4% / 22.7 倍」这类数字如果自己也站不住，
就不该拿去纠正别人。

## 本文件钉八件事

1. `retrievable_papers` 必须**把只有摘要的论文算进去**（= 8，不是 3）
2. 它必须 ≥ 两条腿各自的数量，且 ≤ 库里论文数
3. `coverage` 与 `body_coverage` 各自与**自己的分子分母**自洽
   （这次踩的是「分子分母都对、比值错」）
4. 未满不许被四舍五入成 100.0%
5. `corpus_degraded` 不得把有摘要的论文说成检索不到
6. `corpus_degraded` 必须把「能引全文几篇」当成**另一件事**单独说
7. 负控：两处都没有摘要来源 ⇒ `abstract_papers=0` 是**事实**
8. 负控：只缺 `abstract` 列但有 `meta_json` ⇒ 必须给 `None`，不许填 0
"""
from __future__ import annotations

import ast
import os
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from benchmarks.harness.corpus import (  # noqa: E402
    corpus_degraded, corpus_fingerprint, corpus_label, corpus_scope_line,
)


def _make_db(path: Path, rows, *, with_abstract_col=True, with_meta_col=True):
    """造一份库。``rows`` = ``[(id, has_chunk, abstract), ...]``。"""
    colnames = ["id", "title"]
    if with_abstract_col:
        colnames.append("abstract")
    if with_meta_col:
        colnames.append("meta_json")

    conn = sqlite3.connect(path)
    try:
        conn.execute("CREATE TABLE papers (%s)"
                     % ", ".join("%s TEXT" % c for c in colnames))
        conn.execute(
            "CREATE TABLE chunks (id INTEGER, paper_id TEXT, text TEXT)")
        papers, chunks = [], []
        for pid, has_chunk, abstract in rows:
            vals = {"id": pid, "title": "t-" + pid,
                    "abstract": abstract, "meta_json": None}
            papers.append(tuple(vals[c] for c in colnames))
            if has_chunk:
                chunks.append((pid, "body"))
        conn.executemany(
            "INSERT INTO papers (%s) VALUES (%s)"
            % (", ".join(colnames), ", ".join("?" * len(colnames))),
            papers)
        conn.executemany("INSERT INTO chunks (paper_id, text) VALUES (?, ?)",
                         chunks)
        conn.commit()
    finally:
        conn.close()


#: 10 篇：3 篇两条腿都有 · 5 篇只有摘要 · 2 篇什么都没有
_ABSTRACT_HEAVY = [
    ("both1", True, "we propose a counterfactual graph network"),
    ("both2", True, "we study dialectal variation in vietnamese"),
    ("both3", True, "we detect out of distribution graphs reliably"),
    ("abs1", False, "a new benchmark for systemic financial risk"),
    ("abs2", False, "low resource speech translation corpus design"),
    ("abs3", False, "policy guided outlier synthesis for graphs"),
    ("abs4", False, "token language features strengthen alignment"),
    ("abs5", False, "currency bias and syntax gap in multilingual"),
    ("none1", False, None),
    ("none2", False, ""),
]


@pytest.fixture()
def abstract_heavy_db(tmp_path, monkeypatch):
    p = tmp_path / "abstract_heavy.db"
    _make_db(p, _ABSTRACT_HEAVY)
    monkeypatch.setenv("PAPERS_DB", str(p))
    return p


def test_fixture本身必须是那个形态(abstract_heavy_db):
    """⚠ 正控：先证明 fixture 造出了「正文腿只覆盖 30%」的形态。

    造不出这个形态，后面几条对真缺陷就失明了 ——
    「全文四档全过是可疑信号」的同一族：先证明尺子能量出东西。
    """
    fp = corpus_fingerprint()
    assert (fp["papers"], fp["searchable_papers"],
            fp["abstract_papers"], fp["retrievable_papers"]) == (10, 3, 8, 8), fp


def test_只有摘要的论文必须算进可检索数(abstract_heavy_db):
    """⚠⚠ 核心：`retrievable_papers` **不许退回成正文腿**。

    旧实现压根没这个字段；第一版加它时若图省事写成
    `searchable_papers` 的别名，这一条照样绿 ⇒ 必须有独立的变异臂。
    """
    fp = corpus_fingerprint()
    assert fp["retrievable_papers"] == 8, (
        f"整体可检索数算成了 {fp['retrievable_papers']}，应为 8 —— "
        f"有摘要的 8 篇（both1..3 + abs1..5）。若等于 3，"
        f"说明它退化成了正文腿。got={fp}"
    )


def test_可检索数必须不小于两条腿各自的数量(abstract_heavy_db):
    """⚠ 并集的铁律：`retrievable ≥ max(abstract, body)`。"""
    fp = corpus_fingerprint()
    r = fp["retrievable_papers"]
    assert r >= fp["abstract_papers"], \
        f"整体 {r} 比摘要腿 {fp['abstract_papers']} 还小 —— 那不是并集"
    assert r >= fp["searchable_papers"], \
        f"整体 {r} 比正文腿 {fp['searchable_papers']} 还小 —— 那不是并集"
    assert r <= fp["papers"], f"整体可检索数超过了库里论文数：{fp}"


def test_两栏百分比必须各自与自己的分子分母自洽(abstract_heavy_db):
    """⚠⚠⚠ 这次踩的是「分子分母都对、比值错」。

    只有一个 `coverage` 键、拿正文腿算、挂到整体那一栏 ⇒
    真库上打出 `retrievable=18134(4.4%)`：两个数各自成立，比值错。
    ⇒ 断言**交叉核对**，不信 `coverage` 自己说什么。
    """
    fp = corpus_fingerprint()
    tot = fp["papers"]
    assert fp["coverage"] == round(100.0 * fp["retrievable_papers"] / tot, 1), \
        f"coverage 与「整体可检索/总数」不自洽：{fp}"
    assert fp["body_coverage"] == round(100.0 * fp["searchable_papers"] / tot, 1), \
        f"body_coverage 与「正文腿/总数」不自洽：{fp}"
    assert fp["coverage"] != fp["body_coverage"], \
        f"两栏百分比相同 ⇒ 多半是共用了同一个键：{fp}"


def test_未满不许被舍入成100(tmp_path, monkeypatch):
    """⚠⚠ 99.95% 四舍五入成 100.0% ⇒ 「有缺口」被渲染成「没缺口」。

    ⚠ 规模是量出来的不是猜的：`round(100*(n-1)/n, 1)` 要真的等于 100.0
       最少需要 n=2000（实测 200/400/1000 都还是 99.5/99.8/99.9）。
       这也是为什么这条判据的 fixture 不能随手写小一点。
    """
    p = tmp_path / "almost.db"
    rows = [("p%d" % i, i == 0, "abstract %d" % i) for i in range(2000)]
    rows.append(("empty", False, None))       # 2001 篇里 2000 篇可检索
    _make_db(p, rows)
    monkeypatch.setenv("PAPERS_DB", str(p))
    fp = corpus_fingerprint()
    assert fp["retrievable_papers"] == 2000, fp
    assert fp["papers"] == 2001, fp
    assert fp["coverage"] < 100.0, (
        f"2000/2001 = 99.95% 被舍入成 {fp['coverage']} —— "
        f"「读的人以为没有缺口」，而这个键**只在该有缺口时才出现**")


def test_降级说明不许把有摘要的论文说成检索不到(abstract_heavy_db):
    """⚠⚠ 原文案是「其余 N 篇检索不到 —— rag 的覆盖面就是这个 x%」。

    在真库形态上那是**假话**：那批论文有摘要、实测能召回自己。
    ⇒ 这条钉的是「不得用正文腿的差值去描述整体」。
    """
    msg = corpus_degraded(corpus_fingerprint())
    assert msg, "有缺口却什么都不说"
    # 真搜得到的 8 篇绝不能进「检索不到」那一类
    assert "其余 5 篇检索不到" not in msg, \
        f"把有摘要的 5 篇说成检索不到：{msg}"
    assert "检索能碰到 8 篇" in msg, f"没说出真正的整体可检索数：{msg}"
    # 真的搜不到的那 2 篇必须被点名
    assert "2 篇" in msg, f"没点名真正搜不到的 2 篇：{msg}"


def test_降级说明必须区分全文口径与可检索口径(abstract_heavy_db):
    """⚠ 「能引全文几篇」是真的，但它是**另一件事**，不能混进可检索。"""
    msg = corpus_degraded(corpus_fingerprint())
    assert "全文" in msg, \
        f"没把「能引全文只有 3 篇」作为**单独**的一件事说出来：{msg}"
    assert "可检索口径" in msg, \
        f"没说清 4.4% 是全文口径而不是可检索口径：{msg}"


def test_负控_两处都没有摘要来源时0是事实不是不知道(tmp_path, monkeypatch):
    """⚠⚠ 没有 `abstract` 列 **不等于** 没有摘要（真库 meta_json 里也有）。

    ⇒ 只缺一列时必须给 `None`；
      **两列都没有**时这个 schema 里没地方存摘要，0 是推断出的事实。
    """
    p = tmp_path / "noabs_nometa.db"
    _make_db(p, [("a", True, "x"), ("b", False, None)],
              with_abstract_col=False, with_meta_col=False)
    monkeypatch.setenv("PAPERS_DB", str(p))
    fp = corpus_fingerprint()
    assert fp["abstract_papers"] == 0, \
        f"这个 schema 里没有摘要来源，0 是事实：{fp}"
    assert fp["retrievable_papers"] == 1, \
        f"没摘要 ⇒ 可检索就等于正文腿：{fp}"


def test_负控_只缺abstract列但有meta_json时必须说不知道(tmp_path, monkeypatch):
    """⚠⚠ **不许**因为「没有 abstract 列」就填 0。

    真库实测 823 篇的 `meta_json` 里也含摘要内容 ⇒ 填 0 是编数字。
    """
    p = tmp_path / "nometa_abs.db"
    _make_db(p, [("a", True, "x"), ("b", False, None)],
              with_abstract_col=False, with_meta_col=True)
    monkeypatch.setenv("PAPERS_DB", str(p))
    fp = corpus_fingerprint()
    assert fp["abstract_papers"] is None, \
        f"摘要可能藏在 meta_json 里，却填了数：{fp['abstract_papers']}"
    assert fp["retrievable_papers"] is None, \
        f"摘要腿未知 ⇒ 整体可检索数也未知，却填了数：{fp}"
    lab = corpus_label(fp)
    assert "abstract=?" in lab, f"「不知道」没在标签上说明：{lab}"
    assert "retrievable=?" in lab, f"「不知道」没在标签上说明：{lab}"
    assert "corpus=" in lab and "=error" not in lab, \
        f"局部降级不该把整个指纹打成 error：{lab}"


def test_老指纹不带新字段时不得编造数字():
    """⚠⚠ 负控：没有 `retrievable_papers` 的指纹，**不许**替它算一个。

    老基线（2026-10-06 之前）存的就是这种字典。
    ⇒ 标签不打 `retrievable=`，降级说明必须明说「这个字段没有」。
    """
    fp = {"db": "/x/papers.db", "papers": 10, "chunks": 15,
          "searchable_papers": 3, "meta_indexed": None,
          "ids_sha256": "deadbeef", "status": "ok"}
    lab = corpus_label(fp)
    assert "retrievable=" not in lab, \
        f"老记录被凭空补了一个可检索数：{lab}"
    assert "body=3" in lab, f"老记录原有的正文腿口径不该丢：{lab}"
    msg = corpus_degraded(fp)
    assert msg and "没有「整体可检索数」" in msg, \
        f"老指纹该明说自己缺这个口径，而不是拿正文腿顶替：{msg}"
    # ⚠ 第一句是**诚实声明**，它当然会提到「可检索」这三个字 ——
    #   真正要禁的是**带百分比的结论**。第一句里不许出现任何 %。
    #   （第一版这条写成 `'可检索' not in msg.split('；')[0]`，
    #     结果把「没有整体可检索数」这句诚实话也判红了 ——
    #     判据自己的错，不是代码的错。）
    head = msg.split("；")[0]
    assert "%" not in head, f"老指纹上却给出了可检索百分比：{head}"
    assert "无法判断" in head, \
        f"老指纹的第一句该说的是「判断不了」：{head}"


def test_两处口径的数字都不许在老记录上被重新解释():
    """⚠ 只读一次，确认函数不修改传入的字典（报告层会复用它）。"""
    fp = {"db": "/x/papers.db", "papers": 10, "chunks": 15,
          "searchable_papers": 3, "abstract_papers": 8,
          "retrievable_papers": 8, "meta_indexed": None,
          "ids_sha256": "deadbeef", "status": "ok"}
    before = dict(fp)
    corpus_label(fp)
    corpus_degraded(fp)
    assert fp == before, f"渲染过程改了指纹本身：{before} -> {fp}"


def test_模块文档不再宣称searchable是整体可检索数():
    """⚠⚠ 源码结构守卫：那句错主张就在模块 docstring 里。

    ⚠ 用 AST 找**赋值**而不是裸子串 ——
      同一个名字天然会同时出现在「构造处」和「读取处」，
      只匹配字符串会被自己的引用骗过去。
    """
    src = (ROOT / "benchmarks" / "harness" / "corpus.py").read_text(
        encoding="utf-8")
    assert "才是 **rag 真正能用的论文数**" not in src, \
        "模块里还留着「searchable_papers 才是 rag 真正能用的论文数」这句错主张"
    assert "低报" in src, "更正的理由（低报 22.7 倍）必须留在代码里"
    assert "22.7" in src, "实测倍数要留在代码里，否则下一个人又会改回去"

# ─────────────────────────────────────────────────────────────────────
# `corpus_scope_line`：给 measure_retrieval.py / measure_lastseg.py 用的
# 那一行「语料规模」文案。
#
# ⚠ 它原来在两个脚本里**各抄了一份**，而且抄的是同一句错话：
#     "语料指纹 %s · %s 篇 / %s 块 · 可检索 %s 篇"
#                                          ↑ 取 `searchable_papers`
#   ⇒ 真库上打出「可检索 799 篇」，而实际能碰到 18134 篇。
# ─────────────────────────────────────────────────────────────────────

def test_规模文案必须把两条腿分开报(abstract_heavy_db):
    """⚠⚠ 核心：整体数与全文数**都必须出现**，且措辞不能含混。"""
    line = corpus_scope_line(corpus_fingerprint())
    assert "整体可检索 8 篇" in line, \
        f"没报整体可检索数：{line}"
    assert "全文腿 3 篇" in line, \
        f"没报全文腿数：{line}"
    # ⚠ 反向：旧措辞「可检索 3 篇」会把 3 读成整体 ⇒ 不许回来
    assert "· 可检索 3 篇" not in line, \
        f"旧的误导性措辞还在（3 是全文腿）：{line}"


def test_规模文案在老指纹上必须打问号(abstract_heavy_db):
    """⚠⚠ 没有 `retrievable_papers` 时**不许拿全文腿顶替**。

    老基线（2026-10-06 之前）存的就是这种字典；报告层会拿它渲染。
    填 799 会让**历史记录**在今天被重新解释成一个假的覆盖面。
    """
    line = corpus_scope_line({"papers": 10, "chunks": 15,
                             "searchable_papers": 3, "status": "ok"})
    assert "整体可检索 ? 篇" in line, \
        f"老指纹上却给出了整体可检索数：{line}"
    assert "没有该口径" in line, \
        f"没说明这个数为什么是问号：{line}"
    assert "全文腿 3 篇" in line, \
        f"老指纹原有的全文腿口径不该丢：{line}"


def test_规模文案在局部降级时各栏独立(abstract_heavy_db):
    """⚠ 局部降级（正文腿读不到）不许把整体数也打成 0 或问号以外的数。"""
    line = corpus_scope_line({"papers": 2, "chunks": None,
                             "searchable_papers": None,
                             "abstract_papers": 0,
                             "retrievable_papers": 0, "status": "ok"})
    assert "整体可检索 0 篇" in line, \
        f"这个库里确实一篇都检索不到，0 是事实不该变问号：{line}"
    assert "全文腿 ? 篇" in line, \
        f"正文腿读不到就该是问号：{line}"


# ─────────────────────────────────────────────────────────────────────
# ⚠⚠⚠ 调用点守卫 —— 上一组判据的**作用域缺口**
#
# 上面 3 条只验 `corpus_scope_line` 这个**函数**。
# 但真正把错话打进报告的是**两个脚本的调用点** ——
# 把它们改回内联的旧字符串，上面 3 条**照样全绿**。
#
# 这就是「守卫只覆盖被修改的行，不覆盖修改的副作用」：
# helper 是我改的，调用点也是我改的，但判据只站在 helper 那一边。
# ⇒ 这组用 AST 钉「调用点真的在用这个 helper」。
#
# ⚠ 用 AST 不用子串：同一个名字天然会同时出现在 import 处与调用处，
#   只匹配字符串会把自己骗过去（见 corpus.py 的模块守卫那条备注）。
# ─────────────────────────────────────────────────────────────────────

_SCRIPTS = ("scripts/probes/measure_retrieval.py", "scripts/probes/measure_lastseg.py")


@pytest.mark.parametrize("rel", _SCRIPTS, ids=lambda s: s.split("/")[-1])
def test_两个脚本必须真的调用那个helper(rel):
    """⚠ 调用点不许被改回内联文本（那是这次要治的错话的原始形态）。"""
    path = ROOT / rel
    tree = ast.parse(path.read_text(encoding="utf-8"))

    imported = [a.name for n in ast.walk(tree)
                if isinstance(n, ast.ImportFrom)
                and n.module == "benchmarks.harness.corpus"
                for a in n.names]
    called = [n.func.id for n in ast.walk(tree)
              if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)]

    assert imported.count("corpus_scope_line") == 1, \
        f"{rel} 没有从 corpus 导入 corpus_scope_line：{imported}"
    assert called.count("corpus_scope_line") == 1, \
        f"{rel} 导入后没真的调用（或调用了不止一次）：{called}"


@pytest.mark.parametrize("rel", _SCRIPTS, ids=lambda s: s.split("/")[-1])
def test_两个脚本里不再留那句误导性的内联文案(rel):
    """⚠⚠ 反向守卫：旧的错话不许以**字符串常量**的形式留在脚本里。

    ⚠ 只查 `ast.Constant`（真正的字面量），不查注释 ——
      注释里必须能解释「以前这句是错的」，那是有价值的。
      查注释会逼着人把解释删掉。
    """
    tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
    bad = [n.value for n in ast.walk(tree)
           if isinstance(n, ast.Constant) and isinstance(n.value, str)
           and "可检索 %s 篇" in n.value]
    assert not bad, \
        f"{rel} 里还留着把正文腿叫「可检索」的文案：{bad}"
