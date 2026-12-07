#!/usr/bin/env python3
# tests/scripts/test_build_narrow_gold.py
#
# 被测对象：`scripts/probes/build_narrow_gold.py`（窄金标检索评测集的自动构造）
#
# ## 为什么这个文件存在
#
# `benchmarks/baselines/paper_retrieval_eval.py` 的 21 个概念**测不出腿的差异**
# （证据见 `docs/experiments/exp-retrieval-legs.md` §4b）：金标 10/12 触顶 60、
# `benchmark evaluation` 摘要口径覆盖全库 38%、`data contamination`
# 标题口径 0 篇。而「向量腿有没有价值」这个问题**只有换金标才答得了**。
#
# ## 本文件钉的四条（每条都对应上面那四个失效形态）
#
#   ① 金标规模必须落在窄区间     ← 否则又回到 10/12 触顶
#   ② 金标论文必须**有块且有向量** ← 否则 92.7% 的 meta_only 混进来
#   ③ 概念必须来自**标题**       ← 「主题」而非「谈到」
#   ④ 天花板 = min(k, gold) / gold 必须算得出来且不为零
#
# ⚠ 判据全部**行为化**：跑生产 `build()`，不重写逻辑。
# ⚠ 库是 `tmp_path` 造的合成库 ⇒ 不碰真库、不依赖网络。

import sqlite3
import struct
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from db.indexer.paper_schema import init_db, rebuild_papers_fts  # noqa: E402
from scripts.probes import build_narrow_gold as BNG  # noqa: E402


@pytest.fixture()
def synth(tmp_path):
    """造一个**可控**的合成库。

    ⚠ 三组刻意设计的论文，⚠⚠ **三个概念词必须互不为子串**
      （第一版三个词都以 "graph neural networks" 开头 ⇒ 短词是长词的子串
      ⇒ 短词匹配到全部 180 篇、反而被区间剔掉 ⇒ M2/M3 两个变异都测不出来）。
      改成三个**首词就不同**的概念：
        · `quantized attention kernels × 25`   ⇒ 落在窄区间内
        · `sparse mixture routing tables × 100` ⇒ 标题频次 100 > MAX_FREQ ⇒ 频次层拦
        · `sparse mixture routing variant × 85` ⇒ 频次 85 ≤ MAX_FREQ 但规模 85 >
                                              MAX_PAPERS ⇒ **规模层拦**（M3 钉这层）
        · `brief token pruning rules × 25`（仅 5 有向量）⇒ 可达集内 5 < MIN_PAPERS
        · `latent cache eviction × 20` 无向量   ⇒ 必须被可达集条件剔掉
    """
    db = tmp_path / "synth.db"
    conn = sqlite3.connect(str(db))
    init_db(conn)
    cid = 0

    def add(pid, title, with_vec=True, with_chunk=True):
        nonlocal cid
        conn.execute("INSERT INTO papers (id, title, abstract, year) "
                     "VALUES (?,?,?,2024)", (pid, title, "abs " + title))
        if not with_chunk:
            return
        for _ in range(2):
            cid += 1
            conn.execute(
                "INSERT INTO chunks (id, paper_id, seq, section, text) "
                "VALUES (?,?,?,?,?)", (cid, pid, cid, "S", "body of " + title))
            conn.execute("INSERT INTO chunks_fts (text, chunk_id, paper_id) "
                         "VALUES (?,?,?)", ("body of " + title, cid, pid))
            if with_vec:
                conn.execute(
                    "INSERT INTO embeddings (chunk_id, dim, vector, model) "
                    "VALUES (?,?,?,?)",
                    (cid, 4, struct.pack("%df" % 4, 0.1, 0.2, 0.3, 0.4),
                     "bge-m3"))

    for i in range(25):
        add("midsized%d" % i, "Quantized Attention Kernels %d" % i)
    # ⚠⚠ 两组**只能各自被一层门槛拦住**，否则其中一层是恒绿的。
    #
    #   `too_many` 100 篇 ⇒ 标题频次 100 > MAX_FREQ(90) ⇒ **频次层**拦，
    #     它**轮不到** MAX_PAPERS。
    #   `toowide` 85 篇 ⇒ 标题频次 85 ≤ MAX_FREQ(90) ✓ 通过频次层，
    #     但可达集内 85 > MAX_PAPERS(60) ⇒ **规模层**拦。
    #
    # ⚠ 第一版只有 `too_many`，于是测试 docstring 声称「钉 MAX_PAPERS」
    #   而实际钉的是频次层（恒绿），变异台 M3 实得**绿**。
    #   根因是被测代码 `MAX_PAPERS == MAX_FREQ == 90` ⇒ 由
    #   `len(ids) ≤ freq ≤ MAX_FREQ` 可证规模上界**恒不可达**。
    #   修法是改被测代码（MAX_PAPERS 收到 60），不是删变异臂。
    for i in range(100):
        add("too_many%d" % i, "Sparse Mixture Routing Tables %d" % i)
    for i in range(85):
        add("toowide%d" % i, "Sparse Mixture Routing Variant %d" % i)
    for i in range(25):
        add("sparse%d" % i, "Brief Token Pruning Rules %d" % i,
            with_vec=(i < 5))
    for i in range(20):
        add("novec%d" % i, "Latent Cache Eviction Policies %d" % i,
            with_vec=False)
    # 干扰：标题里含停用词开头 ⇒ n-gram 边界必须被过滤
    for i in range(30):
        add("stop%d" % i, "The Sparse Mixture Routing of i %d" % i)

    rebuild_papers_fts(conn)
    conn.commit()
    conn.close()
    return db


# ───────────────── ① 窄区间 ───────────────────────────────────────

def test_金标规模落在窄区间(synth):
    """10/12 触顶 60 是旧评测集废掉的原因 ⇒ 新构造器不许再产出那种。"""
    conn = sqlite3.connect(str(synth))
    try:
        gold = BNG.build(conn)["gold"]
    finally:
        conn.close()
    assert gold, "一个概念都没留下 ⇒ 区间把可用概念全筛掉了"
    for term, ids in gold.items():
        assert BNG.MIN_PAPERS <= len(ids) <= BNG.MAX_PAPERS, \
            "%s 的金标 %d 篇，落在 [%d,%d] 之外 ⇒ 又回到「太泛/太稀」" % (
                term, len(ids), BNG.MIN_PAPERS, BNG.MAX_PAPERS)


def test_太稀的概念被MIN_PAPERS剔掉(synth):
    """⚠ 必须造一个**频次够、但金标规模不够**的概念。

    第一版让 `sparse × 5` 直接决定 MIN_PAPERS 失效，实得绿 —— 根因是
    **门槛有两层**：
        `MIN_FREQ=20`（标题 n-gram 频次）先筛 → 5 篇在候选阶段就没了
        `MIN_PAPERS=15`（可达集内的金标规模）才是本判据要钉的那一层
    ⇒ 只造 5 篇，钉不到 `MIN_PAPERS`；必须让**标题频次 ≥ MIN_FREQ**
      而**可达集内 < MIN_PAPERS**。

    做法：25 篇同一概念，但其中 20 篇**不造向量** ⇒ 标题频次 25 ✓，
    可达集内只剩 5 篇 ✗ ⇒ 只调 MIN_PAPERS 就能放它进来。
    """
    conn = sqlite3.connect(str(synth))
    try:
        gold = BNG.build(conn)["gold"]
    finally:
        conn.close()
    # ⚠⚠ 断言必须落在 **paper_id** 上。gold 的**键**是概念词、**值**才是 id；
    #   第一版写 `" ".join(gold)`（拿键当 id 查）⇒ 永远查不到 ⇒ 恒绿。
    #   这与「恒绿比恒红更危险」同族：它看起来在钉东西。
    ids = {pid for v in gold.values() for pid in v}
    assert not any(p.startswith("sparse") for p in ids), \
        "5 篇的概念没被 MIN_PAPERS 剔掉"


def test_频次上界拦下过于常见的概念(synth):
    """钉 `MAX_FREQ` 这一层：`too_many` 标题频次 100 > 90 ⇒ 必须被拦。

    ⚠ 这条**只管频次层**。第一版它叫「频次门槛与规模门槛是两层」，
      docstring 写着「可达集内也是 120 ⇒ 只被 `MAX_PAPERS` 拦」——
      那是**错的**：频次 100 > MAX_FREQ(90)，它在候选阶段就没了，
      根本轮不到规模层。⇒ 判据实际钉的是频次层，声称钉的是规模层。
      规模层由下面 `test_规模上界…` 单独钉，两组论文也必须分开造。
    """
    conn = sqlite3.connect(str(synth))
    try:
        gold = BNG.build(conn)["gold"]
    finally:
        conn.close()
    ids = {pid for v in gold.values() for pid in v}
    assert not any(p.startswith("too_many") for p in ids), \
        "标题频次 100 > MAX_FREQ(90) 的概念没被频次上界剔掉"


def test_规模上界拦下频次够但规模过大的概念(synth):
    """钉 `MAX_PAPERS` 这一层 —— 变异台 M3 测的就是它。

    `toowide` 85 篇：标题频次 85 ≤ MAX_FREQ(90) ⇒ **过了频次层**；
    可达集内 85 > MAX_PAPERS(60) ⇒ 只可能被规模层拦住。
    ⇒ 调大 MAX_PAPERS 就该放它进来（M3 的期望）。
    """
    conn = sqlite3.connect(str(synth))
    try:
        gold = BNG.build(conn)["gold"]
    finally:
        conn.close()
    assert BNG.MAX_PAPERS < BNG.MAX_FREQ, \
        "MAX_PAPERS(%d) 必须严格小于 MAX_FREQ(%d)：由 len(ids) ≤ freq ≤ MAX_FREQ，\
        取齐时规模上界在数学上恒不可达，它那一层判据零鉴别力" % (
            BNG.MAX_PAPERS, BNG.MAX_FREQ)
    ids = {pid for v in gold.values() for pid in v}
    assert not any(p.startswith("toowide") for p in ids), \
        "85 篇（频次 85 ≤ MAX_FREQ）的概念没被规模上界剔掉"


# ───────────────── ② 可达集：必须既有块又有向量 ────────────────────

def test_无向量的论文不进金标(synth):
    """⚠ 这是与旧评测集的关键区别。

    旧的金标只按词频建 ⇒ 混进 92.7% 的 `meta_only` 论文（真库口径）
    ⇒ 那些论文**任何正文腿都召不回** ⇒ 命中数天然被压低。
    """
    conn = sqlite3.connect(str(synth))
    try:
        gold = BNG.build(conn)["gold"]
    finally:
        conn.close()
    all_ids = {pid for ids in gold.values() for pid in ids}
    assert all_ids, "金标空了"
    assert not any(p.startswith("novec") for p in all_ids), \
        "没有向量的论文进了金标 ⇒ 向量腿在它上面恒 0"


def test_可达集口径数得出来(synth):
    conn = sqlite3.connect(str(synth))
    try:
        r = BNG.build(conn)
    finally:
        conn.close()
    assert r["reachable"] > 0
    assert r["reachable"] <= r["papers_total"], \
        "可达集不可能大于论文总数"


# ───────────────── ③ 概念必须来自标题 ────────────────────────────

def test_概念取自标题而非正文(synth):
    """金标判据是 `rx.search(title)` ⇒ 正文中出现该词不算数。"""
    conn = sqlite3.connect(str(synth))
    try:
        gold = BNG.build(conn)["gold"]
    finally:
        conn.close()
    titles = {}
    c2 = sqlite3.connect(str(synth))
    try:
        for pid, t in c2.execute("SELECT id, title FROM papers"):
            titles[pid] = t or ""
    finally:
        c2.close()
    import re
    for term, ids in gold.items():
        rx = re.compile(r"\b" + r"\s+".join(re.escape(w) for w in term.split())
                        + r"\b", re.I)
        for pid in ids:
            assert rx.search(titles[pid]), \
                "%s 里的 %s 标题不含该术语 ⇒ 金标口径错了" % (term, pid)


def test_停用词开头的ngram被过滤(synth):
    """「The Graph Neural Networks」不能因「the」开头就算一个术语。"""
    conn = sqlite3.connect(str(synth))
    try:
        gold = BNG.build(conn)["gold"]
    finally:
        conn.close()
    for term in gold:
        assert not term.split()[0] in BNG.STOP_EDGE, \
            "术语 %r 以停用词开头 ⇒ 停用词过滤失效" % term
        assert not term.split()[-1] in BNG.STOP_EDGE, \
            "术语 %r 以停用词结尾 ⇒ 停用词过滤失效" % term


# ───────────────── ④ 天花板可算 ───────────────────────────────────

@pytest.mark.parametrize("k", [4, 10, 20])
def test_指标天花板非零且可解释(synth, k):
    """precision@k 的理论上限 = min(k, |gold|) / |gold|，必须 > 0。

    ⚠ 旧评测集里 10/12 个概念 gold=60 而 k=4 ⇒ 天花板 4/60 ≈ 0.067，
    数字再「好看」也只是在天花板附近抖。
    """
    conn = sqlite3.connect(str(synth))
    try:
        gold = BNG.build(conn)["gold"]
    finally:
        conn.close()
    for term, ids in gold.items():
        cap = min(k, len(ids)) / len(ids)
        assert cap > 0, "%s 在 k=%d 下天花板为 0" % (term, k)
    # 窄区间下 k=4 的天花板应明显高于旧评测集
    # ⚠ 这里的 4/90 原来硬编码成 MAX_PAPERS 的旧值；改参数时它会变成
    #   一个「数字看着合理但已经过期」的常数 ⇒ 直接引用，不重复写。
    best = max(min(4, len(v)) / len(v) for v in gold.values())
    assert best > 4 / BNG.MAX_PAPERS + 1e-9, \
        "k=4 的最好天花板只有 %.3f ⇒ 金标还是太宽" % best