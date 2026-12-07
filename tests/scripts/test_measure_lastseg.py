#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""判据：`scripts/probes/measure_lastseg.py`（末段词块级精度）。

## 为什么这个工具值得单独立判据

它量的那条取舍（「中文桥接时发末段词」）结论是**不做** ——
82% 的假命中。判据要守住的是三件事：

1. **装置自证能变红**：FTS 跑不动 / 池子是空的 ⇒ rc=2，且不报数。
2. **真/假的分类极性钉死**：判据钉的是从夹具内容推出来的**精确值**。
   第一版这条就栽过 —— 降级率那个工具上，「分母自洽」在语义取反后照样成立。
3. **不写库**：全程 `mode=ro` + `query_only`，跑完 md5 必须一致。

## 夹具怎么造出「真命中」与「假命中」

`PaperRetriever` 那条路是「捞回块 → 看块里**是不是也**含窄短语」：

    真命中  块里同时有 `meta-learning`（含末段词 `learning`）
    假命中  块里**只有** `learning`

⚠ SQLite FTS5 的 `unicode61` 把 `meta-learning` 切成两个 token，
所以 `"learning"` 短语查询**能**命中 `meta-learning` 那一块 ——
这正是末段词之所以「宽」的机制本身，夹具必须复现它。
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "probes" / "measure_lastseg.py"

N_PAPERS = 60          # 池子（块数 31~95）里要够 POOL_N
N_CHUNKS = 35
N_TRUE = 30            # 前 30 篇含窄短语
NARROW = "meta-learning"
LAST = "learning"
CONTROL = "graph neural network"      # 装置自证用的对照项


def md5(p) -> str:
    h = hashlib.md5()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def corpus_id(p) -> str:
    """这份库的**语料身份**，走生产的 `corpus_fingerprint()`，不重写一遍。

    ⚠ `corpus_fingerprint()` 自己不收路径，它先读 `PAPERS_DB` 环境变量
    （见 `harness/corpus.py::_resolve_db_path`）⇒ 这里用临时环境变量喂它。
    判据里**不要**另写一份 sha256 逻辑：副本测不出生产代码的回归。
    """
    old = os.environ.get("PAPERS_DB")
    os.environ["PAPERS_DB"] = str(p)
    try:
        from benchmarks.harness.corpus import corpus_fingerprint
        return corpus_fingerprint().get("ids_sha256") or ""
    finally:
        if old is None:
            os.environ.pop("PAPERS_DB", None)
        else:
            os.environ["PAPERS_DB"] = old


def run(db, *extra, timeout=600):
    cmd = [sys.executable, "-B", str(SCRIPT), "--db", str(db), *extra]
    p = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True,
                       timeout=timeout)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def build_db(path, *, papers=N_PAPERS, chunks=N_CHUNKS, n_true=N_TRUE,
             control=True, pool=True):
    con = sqlite3.connect(str(path))
    con.executescript("""
        CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT, abstract TEXT,
                             year INTEGER, venue TEXT, url TEXT, pdf_path TEXT,
                             citation_count INTEGER, source TEXT,
                             added_at TEXT, meta_json TEXT);
        CREATE TABLE chunks (id INTEGER PRIMARY KEY AUTOINCREMENT,
                             paper_id TEXT, seq INTEGER, text TEXT,
                             section TEXT, tokens INTEGER);
        CREATE VIRTUAL TABLE chunks_fts USING fts5(
            text, chunk_id UNINDEXED, paper_id UNINDEXED, tokenize='unicode61');
        CREATE TABLE embeddings (chunk_id INTEGER PRIMARY KEY
                                     REFERENCES chunks(id) ON DELETE CASCADE,
                                 dim INTEGER NOT NULL, vector BLOB NOT NULL,
                                 model TEXT NOT NULL);
    """)
    from indexer.search import cjk_segment
    for i in range(papers):
        pid = "P%d" % i
        con.execute("INSERT INTO papers (id, title) VALUES (?, ?)",
                    (pid, "Paper %d" % i))
        for seq in range(chunks):
            # 真论文：某一块里带窄短语（也带末段词 ⇒ FTS 末段词能捞到它）
            # 假论文：任何块都不许出现窄短语
            if i < n_true and seq == 1:
                txt = "we adopt %s for this study" % NARROW
            else:
                txt = "this paper studies %s as a general topic %d %d" % (
                    LAST, i, seq)
            if control and seq == 2:
                txt = txt + " with %s baseline" % CONTROL
            cur = con.execute(
                "INSERT INTO chunks (paper_id, seq, text, section, tokens) "
                "VALUES (?, ?, ?, ?, ?)", (pid, seq, txt, "1 Body", len(txt)))
            con.execute("INSERT INTO chunks_fts (text, chunk_id, paper_id) "
                        "VALUES (?, ?, ?)",
                        (cjk_segment(txt), cur.lastrowid, pid))
    con.commit()
    con.close()
    return path


@pytest.fixture()
def lib(tmp_path):
    return build_db(tmp_path / "papers.db")


def jout(db, *extra):
    rc, out = run(db, "--json", *extra)
    return rc, out, (json.loads(out) if rc == 0 and out.strip() else None)


# ============================================================ 正常路径

def test_正常库跑完且JSON可解析(lib):
    rc, out, d = jout(lib)
    assert rc == 0, out
    assert d["papers"] == N_PAPERS
    assert d["pool"] == N_PAPERS
    assert d["md5_unchanged"] is True
    assert d["control_chunks"] > 0


def test_人读输出有逐对表和合计(lib):
    rc, out = run(lib)
    assert rc == 0, out
    for zh in ("元学习", "分布外", "预训练", "微调"):
        assert zh in out, zh
    assert "真命中" in out and "假命中" in out
    assert "合计" in out


def test_全程只读且md5不变(lib):
    before = md5(lib)
    rc, _ = run(lib)
    assert rc == 0
    assert md5(lib) == before, "⚠ 测量脚本写了库"


# ============================================================ 分类极性

def test_真假分类极性钉死(lib):
    """⚠ 变异 M1 把「含窄短语」判反 ⇒ 真/假整体对调。

    夹具里前 %d 篇在某一块里含 `%s`（也含末段词）⇒ **真命中**；
    后 %d 篇任何块都没有窄短语 ⇒ **假命中**。

    这是唯一能抓住语义取反的断言：任何只查「分母自洽」或
    「输出里有个百分数」的判据在取反后都照样绿。

    ⚠ 聚合计数**不能**按「元学习这一对」推：`PAIRS` 里
    `元学习`(meta-learning) 与 `上下文学习`(in-context learning)
    **末段词都是 `learning`**，夹具的 `"learning"` 查询会把两对都捞起来。
    第二对的窄短语不在夹具里 ⇒ 它那 60 篇全落进**假命中**。
    ⇒ 合计 真 30 · 假 30+60=90 · 判了 120 篇 · 假命中率 75%。
    第一版这里按 30/30 写期望值，判红 —— 是**期望值错了**，不是工具错。
    """
    rc, out, d = jout(lib)
    assert rc == 0, out
    row = [r for r in d["rows"] if r["narrow"] == NARROW]
    assert row, "没量到 %s 这一对" % NARROW
    row = row[0]
    assert row["true"] == N_TRUE, row
    assert row["false"] == N_PAPERS - N_TRUE, row
    assert round(row["false_pct"]) == 50, row
    # 同末段词的另一对：窄短语不在夹具里 ⇒ 整对都是假命中
    other = [r for r in d["rows"] if r["last"] == LAST and r["narrow"] != NARROW]
    assert len(other) == 1, other
    assert other[0]["true"] == 0 and other[0]["false"] == N_PAPERS, other[0]
    assert d["true"] == N_TRUE, d
    assert d["false"] == (N_PAPERS - N_TRUE) + N_PAPERS, d
    assert d["examined"] == 2 * N_PAPERS, d
    assert d["total"] == d["true"] + d["false"], d
    assert round(d["false_pct"]) == 75, d


def test_没有末段词的论文不计入分母(lib):
    """块里连末段词都没有 ⇒ 这一篇**不该**被算成假命中。

    把「没捞到东西」当成「假命中」会把假命中率虚高 —— 那是**测不出来**的
    失败被渲染成了数。夹具每篇每块都含 `learning`，所以每一对捞到的篇数
    都应是池子大小；这一条钉的是「分母 = 实际被捞到的篇数」。
    """
    rc, out, d = jout(lib)
    assert rc == 0, out
    assert d["examined"] == d["total"], (
        "examined(%d) != 真+假(%d) ⇒ 有论文没捞到块却被算进分母了"
        % (d["examined"], d["total"]))
    for r in d["rows"]:
        if r["last"] == LAST:
            assert r["true"] + r["false"] == N_PAPERS, r


# ============================================================ 装置自证

def test_每条装置自证都能变红(tmp_path):
    """守卫必须能变红，且坏装置下**一个数字都不许报**。"""
    cases = [
        ("库是空的", dict(papers=0, chunks=0), "papers"),
        ("对照项 0 命中", dict(control=False, n_true=0), CONTROL),
        ("池子是空的", dict(papers=5, chunks=200), "池子"),
    ]
    for label, kwargs, needle in cases:
        db = build_db(tmp_path / ("bad_%d.db" % abs(hash(label))), **kwargs)
        rc, out = run(db)
        assert rc == 2, "%s ⇒ rc=%d（应 2 = 装置故障）\n%s" % (label, rc, out[-600:])
        assert "装置故障" in out, "%s ⇒ 没说清是装置故障\n%s" % (label, out[-300:])
        assert needle in out, "%s ⇒ 报错没点名是哪一条\n%s" % (label, out[-300:])
        for leak in ("合计：真命中", "假命中率", "末段词块级精度"):
            assert leak not in out, "%s ⇒ 装置坏了却还在报数：%s" % (label, leak)


def test_找不到库是rc3不是rc2(tmp_path):
    rc, out = run(tmp_path / "nope.db")
    assert rc == 3, out
    assert "找不到库" in out


def test_对照值写在输出里(lib):
    """对照项是「量的是当前库」的唯一证据 ⇒ 必须让人看得见。"""
    rc, out = run(lib)
    assert rc == 0, out
    assert CONTROL in out
    assert "%d 块" % len([1]) in out or "块" in out
    assert "装置自证" in out


# ============================================================ md5 告警

def test_md5不匹配时告警但照常报数(lib):
    """论文库本来就会变。拒绝执行 = 用户只看到「装置故障」却不知该做什么。"""
    rc, out = run(lib, "--expect-md5", "0" * 32)
    assert rc == 0, "md5 不该拦住执行：\n%s" % out[-400:]
    assert "⚠⚠" in out
    assert "合计：真命中" in out, "告警之外还得照常报数"


def test_md5匹配时不告警(lib):
    rc, out = run(lib, "--expect-md5", md5(lib))
    assert rc == 0, out
    assert "⚠⚠" not in out


def test_md5常驻输出(lib):
    rc, out, d = jout(lib)
    assert rc == 0
    assert d["md5"] == md5(lib)
    assert d["md5"] in run(lib)[1]


# ═══════════════════════════════════════════ md5 变了 ≠ 换了语料

# ⚠⚠⚠ 这一节钉的是**一条假告警**，不是一条缺失的功能。
#
# 原实现（`measure_lastseg.py` 与 `measure_retrieval.py` 相同）写的是：
#
#     ⚠⚠ 库 md5 X ≠ 期望 Y
#         论文库变过了（去重/重建会改分母）⇒ 下面的数与文档里的旧数**不可直接比**。
#
# 「不可直接比」是从「md5 变了」**推断**出来的，而那个推断是**错的**：
# **补 embedding 向量**就会改 md5，却**一个论文、一个块都不动**
# （实测：18142 篇 / 47867 块在补向量期间字位不变，md5 每次都变）。
# ⇒ 每跑一次向量补齐，守卫就谎称一次「不可直接比」。
# ⇒ 而**永远在响的告警等于没有告警** —— `docs/experiments/llm-exp-method.md`
#    里那几处 `--expect-md5` 于是会让人学会无视它。
#
# ⇒ 正确处置：md5 只说「文件被改过」这个**事实**；
#   「数还能不能比」要靠**语料指纹**回答，那得由调用方给期望值。


def test_语料指纹随输出给出(lib):
    """守卫要说清「文件变了」，也得说清「现在的语料是哪一套」。

    ⚠ 断言的是**真值出现在输出里**，不只是「语料指纹」四个字。
      变异台 M5 把 `corpus_fp()` 改成返回 `{}` 时，
      本条第一版只查那四个字，于是**实得绿** —— 标签还在，值却是「（读不到）」。
    """
    rc, out = run(lib)
    assert rc == 0, out
    ids = corpus_id(lib)
    assert ids, "夹具的语料指纹读不到，前提不成立"
    assert "语料指纹" in out, "输出没给语料身份：\n%s" % out[:600]
    assert ids[:12] in out, (
        "输出里的语料身份不是真值（应是 %s）—— 「读不到」不能长得像「一样」：\n%s"
        % (ids[:12], out[:600])
    )


def test_expect_corpus拿md5来比必须判不一致(lib):
    """⚠⚠ 钉住「比对依据必须是 ids_sha256、不是 md5」。

    变异台 M3 把 `args.expect_corpus != ids` 改成 `!= md5(db_path)` 时，
    本文件里原有的不一致用例传的是 `"0"*64` ——
    那个值**对 ids 和 md5 都对不上**，所以两种实现都会告警 ⇒ 实得绿。

    ⇒ 要隔离出「比错了对象」，必须传一个**恰好等于 md5** 的期望值：
      实现正确时它**不等于**语料指纹 ⇒ 必须告警。
    """
    rc, out = run(lib, "--expect-corpus", md5(lib))
    assert rc == 0, out
    assert "不可直接比" in out, (
        "把库 md5 当语料指纹传进来居然没判不一致 —— 比对依据用错了对象：\n%s"
        % out[:600]
    )


def test_expect_corpus匹配时不告警(lib):
    fp = corpus_id(lib)
    rc, out = run(lib, "--expect-corpus", fp)
    assert rc == 0, out
    assert "⚠⚠" not in out, "语料一致却告警了：\n%s" % out[:400]


def test_expect_corpus不一致才算不可直接比(lib):
    """⚠ 核心：**只有语料指纹不一致**才能说「不可直接比」。"""
    rc, out = run(lib, "--expect-corpus", "0" * 64)
    assert rc == 0, "语料对不上也不该拦住执行：\n%s" % out[-400:]
    assert "⚠⚠" in out
    assert "不可直接比" in out, "语料确实换了却没说不可直接比：\n%s" % out[:600]
    assert "合计：真命中" in out


def test_md5变了但语料没变时不许说不可直接比(lib, tmp_path):
    """⚠⚠ 本节的核心用例：**只写无关字节**。

    做法：复制一份库，只改 `PRAGMA user_version` ——
    它动的是文件头，`papers` / `chunks` 一个字节都不动。
    这正是补 embedding 向量造成的那种写（改文件、不改语料）。

    ⇒ md5 必然变、语料必然不变 ⇒ 守卫要说「文件变过」，
      **但绝不能说「不可直接比」** —— 那个数仍然完全可比。
    """
    same = tmp_path / "same_corpus.db"
    same.write_bytes(Path(lib).read_bytes())
    con = sqlite3.connect(str(same))
    con.execute("PRAGMA user_version = 12345")
    con.commit()
    con.close()

    assert md5(same) != md5(lib), "前提不成立：这次写没改 md5"
    assert corpus_id(same) == corpus_id(lib), "前提不成立：语料被改了"

    rc, out = run(same, "--expect-md5", md5(lib))
    assert rc == 0, out
    assert "⚠⚠" in out, "文件确实变过了，得提示"
    assert "不可直接比" not in out, (
        "语料没变却被说成不可直接比 —— 补向量会造成这种假告警：\n%s" % out[:600]
    )
