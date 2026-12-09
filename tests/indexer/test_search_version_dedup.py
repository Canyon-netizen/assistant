#!/usr/bin/env python3
# tests/indexer/test_search_version_dedup.py
#
# 被测对象：indexer/search.py 的 _base_paper_id / _dedup_versions / retrieve
#
# 为什么钉：2026-10-01 在真实库（838 篇）上实测发现，DPR 数据源把同一篇
# 论文的 v1/v2/v3 存成**三行独立记录**。832 个带 arXiv ID 的条目里，
# 44 个 base ID 有多个版本，多出 48 行（5.8%）。
#
# 后果在用户看得到的地方：
#     查「Meta-Learning Preferences for Multilingual」→ 5 条命中，
#     其中 4 条是两篇论文各两个版本。top-3 的引用列表里可能
#     出现同一篇文章两次 —— 白占 1/3 的位置。
#
# 这里的用例分两类，缺一不可：
#   1. 打纯函数的（快，但**抓不住接线/取错组**）
#   2. 打真实 retrieve() 的（慢，但能抓住「整条检索路径被自己打挂」）
# 第 2 类不是冗余：实现时把正则的 group(2) 当成了版本号（实际 group(2)
# 是 "v2"、group(3) 才是数字），单测全绿、真机 /search 直接返回 0 条。
"""同一篇论文的多个 arXiv 版本只应出现一次。"""

import sqlite3
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from indexer.search import _ARXIV_ID_RE, PaperRetriever  # noqa: E402


# ────────── 语法 / 分组 ──────────

def test_正则的分组号是固定的():
    """group(1)=基础 ID，group(3)=版本数字。

    取错组会得到 int('v2') 的 ValueError，而这是在检索主路径上抛的。
    """
    m = _ARXIV_ID_RE.match("2607.12254v2")
    assert m is not None
    assert m.group(1) == "2607.12254"
    assert m.group(3) == "2"          # 不是 group(2)，那个是 'v2'


def test_无版本后缀也能匹配():
    m = _ARXIV_ID_RE.match("2607.12254")
    assert m is not None and m.group(1) == "2607.12254"
    assert m.group(3) is None


# ────────── 纯函数 ──────────

def test_基础ID_去版本后缀():
    r = PaperRetriever.__new__(PaperRetriever)
    assert r._base_paper_id("2607.12254v3") == "2607.12254"
    assert r._base_paper_id("2607.12254") == "2607.12254"


def test_非arXiv的ID原样返回():
    """本地 PDF 的路径哈希、S2 的 paperId 都不该被改写。"""
    r = PaperRetriever.__new__(PaperRetriever)
    for pid in ("abc123hash", "/tmp/papers/a.pdf", "10.1000/xyz", "", None):
        assert r._base_paper_id(pid) == (pid or "")


def test_同论文多版本_只留最新版本():
    r = PaperRetriever.__new__(PaperRetriever)
    rows = [
        {"paper_id": "2607.12254v1", "chunk_id": 1, "score": 0.50},
        {"paper_id": "2607.12254v3", "chunk_id": 2, "score": 0.90},
        {"paper_id": "2607.12254v2", "chunk_id": 3, "score": 0.70},
        {"paper_id": "2607.99999v1", "chunk_id": 4, "score": 0.60},
    ]
    out = r._dedup_versions(rows, top_k=5)
    assert [x["paper_id"] for x in out] == ["2607.12254v3", "2607.99999v1"]


def test_留最新版本_不是留分数最高那个():
    """语义上要清楚：取「最新版本」，不是「排序最高」。

    两条规则在真实数据里可能不一致，把它们混起来等于让结果不可预测。
    """
    r = PaperRetriever.__new__(PaperRetriever)
    rows = [
        {"paper_id": "2607.12254v3", "chunk_id": 1, "score": 0.10},  # 最高版本但分低
        {"paper_id": "2607.12254v1", "chunk_id": 2, "score": 0.99},  # 旧版本但分高
    ]
    out = r._dedup_versions(rows, top_k=5)
    assert len(out) == 1
    assert out[0]["paper_id"] == "2607.12254v3"


def test_不同论文都不受影响():
    r = PaperRetriever.__new__(PaperRetriever)
    rows = [{"paper_id": "2607.1225%d" % i, "chunk_id": i, "score": 0.1 * i}
            for i in range(1, 6)]
    assert len(r._dedup_versions(rows, top_k=5)) == 5


def test_内部字段不能泄漏给下游():
    r = PaperRetriever.__new__(PaperRetriever)
    rows = [{"paper_id": "2607.12254v1", "chunk_id": 1, "score": 0.5},
            {"paper_id": "2607.12254v2", "chunk_id": 2, "score": 0.9}]
    for x in r._dedup_versions(rows, top_k=5):
        assert "_ver" not in x


def test_去重后不足topk就照实给():
    r = PaperRetriever.__new__(PaperRetriever)
    rows = [{"paper_id": "2607.12254v1", "chunk_id": 1, "score": 0.5},
            {"paper_id": "2607.12254v2", "chunk_id": 2, "score": 0.9}]
    assert len(r._dedup_versions(rows, top_k=5)) == 1     # 2 → 1，不补齐


# ────────── 同一篇的多个 chunk ──────────
#
# 上面那 7 条全绿时，去重逻辑把「同篇不同版本」和「同篇不同 chunk」
# 混成了一件事也看不出来 —— 因为它们的输入里**每篇恰好 1 块**。
# 全文回填后 arXiv 论文平均 61 块/篇（`scripts/papers/dryrun_fulltext_chunk.py` 实测），
# 一篇的 61 个块会被折成 1 条，top_k 里其余位子全被白扔。

def test_同篇同版本的多个块_全部保留():
    r = PaperRetriever.__new__(PaperRetriever)
    rows = [{"paper_id": "2607.12254v1", "chunk_id": i, "score": 0.9 - i * 0.01}
            for i in range(1, 6)]
    out = r._dedup_versions(rows, top_k=10)
    assert len(out) == 5, f"同篇的 5 个块被折成了 {len(out)} 条"
    assert [x["chunk_id"] for x in out] == [1, 2, 3, 4, 5], "块内顺序被打乱了"


def test_同篇多块_去版本后仍留全部块():
    """v1 有 2 块、v2 有 3 块 → 只剩 v2 的 3 块，不是 1 块也不是 5 块。"""
    r = PaperRetriever.__new__(PaperRetriever)
    rows = [
        {"paper_id": "2607.12254v1", "chunk_id": 10, "score": 0.9},
        {"paper_id": "2607.12254v1", "chunk_id": 11, "score": 0.8},
        {"paper_id": "2607.12254v2", "chunk_id": 20, "score": 0.7},
        {"paper_id": "2607.12254v2", "chunk_id": 21, "score": 0.6},
        {"paper_id": "2607.12254v2", "chunk_id": 22, "score": 0.5},
    ]
    out = r._dedup_versions(rows, top_k=10)
    assert [x["chunk_id"] for x in out] == [20, 21, 22], \
        "旧版本的块没清干净，或新版本的块被折了：%s" % [x["chunk_id"] for x in out]


def test_高版本后到的顺序也正确():
    """v2 先出现、v1 后出现（按分数排序时完全可能）→ 仍以 v2 为准。"""
    r = PaperRetriever.__new__(PaperRetriever)
    rows = [
        {"paper_id": "2607.12254v2", "chunk_id": 20, "score": 0.9},
        {"paper_id": "2607.12254v1", "chunk_id": 10, "score": 0.8},
    ]
    out = r._dedup_versions(rows, top_k=10)
    assert [x["chunk_id"] for x in out] == [20]


def test_多块与topk的交互():
    """一篇 8 块 + 另一篇 2 块，top_k=4 → 前 4 条，且都来自最高分那一批。"""
    r = PaperRetriever.__new__(PaperRetriever)
    rows = ([{"paper_id": "2607.12254v1", "chunk_id": 100 + i, "score": 0.99 - i * 0.01}
             for i in range(8)]
            + [{"paper_id": "2607.99999v1", "chunk_id": 200 + i, "score": 0.5 - i * 0.01}
               for i in range(2)])
    out = r._dedup_versions(rows, top_k=4)
    assert len(out) == 4
    assert [x["chunk_id"] for x in out] == [100, 101, 102, 103]


def test_内部字段在多块场景下也不泄漏():
    r = PaperRetriever.__new__(PaperRetriever)
    rows = [{"paper_id": "2607.12254v1", "chunk_id": i, "score": 0.5} for i in range(4)]
    for x in r._dedup_versions(rows, top_k=10):
        assert "_ver" not in x


def test_非arXiv的本地PDF仍按块独立():
    """路径哈希不匹配 arXiv 正则 → 每块独立，这条不能被这次改动碰坏。"""
    r = PaperRetriever.__new__(PaperRetriever)
    rows = [{"paper_id": "abc123hash", "chunk_id": i, "score": 0.5} for i in range(4)]
    assert len(r._dedup_versions(rows, top_k=10)) == 4


# ────────── 端到端：打真实的 retrieve() ──────────
#
# 上面 7 条全绿，int(group(2)) 那个错也能全绿 —— 它们不碰 SQL、不碰
# _hydrate、不碰主路径。真正会红的是这一段。

@pytest.fixture()
def dup_db(tmp_path):
    """一个只含两篇论文、其中一篇有 v1/v2 的最小真库。

    两篇都含 "meta agent" 这个词元，所以同一条查询能把它们都召回来 ——
    否则「只命中 1 条」会被误当成检索打空，而去重逻辑的问题就验不出来。
    """
    from db import connect
    path = tmp_path / "dup.db"
    conn = connect(str(path))
    rows = [
        ("2607.12254v1", "Recursive Self Improving Agents", "meta agent recursion loop"),
        ("2607.12254v2", "Recursive Self Improving Agents", "meta agent recursion loop"),
        ("2607.99999v1", "Something Else Entirely", "meta agent scheduling policy"),
    ]
    for pid, title, text in rows:
        conn.execute("INSERT OR IGNORE INTO papers (id, title) VALUES (?,?)", (pid, title))
        cur = conn.execute(
            "INSERT INTO chunks (paper_id, seq, text, section, tokens) VALUES (?,0,?,'',?)",
            (pid, text, len(text) // 4))
        conn.execute("INSERT INTO chunks_fts (text, chunk_id, paper_id) VALUES (?,?,?)",
                     (text, cur.lastrowid, pid))
    conn.commit()
    conn.close()
    return str(path)


def test_真实检索_同一篇不会返回两次(dup_db):
    r = PaperRetriever(db_path=dup_db)
    hits = r.retrieve("meta agent", top_k=5)
    ids = [h["paper_id"] for h in hits]
    bases = [r._base_paper_id(i) for i in ids]
    assert len(bases) == len(set(bases)), \
        "同一篇论文返回了多个版本：%s" % ids


def test_真实检索_去重不能把结果打空(dup_db):
    """最要紧的一条：去重逻辑自身出异常时，不能让整条检索路径返回 0 条。

    实现时把正则 group(2) 当版本号（实际 group(2)=='v2'），int() 抛
    ValueError 正好抛在主路径上 —— 结果是 /search 一条都不返回，
    而且不报任何错。本条就是那个 bug 的守门人。
    """
    r = PaperRetriever(db_path=dup_db)
    hits = r.retrieve("meta agent", top_k=5)
    assert len(hits) > 0, "检索被去重逻辑打空了 —— 用户会看到「没搜到」"
    # 两条 chunk 都在，去重后应恰好是两篇不同的论文
    assert {r._base_paper_id(h["paper_id"]) for h in hits} == {
        "2607.12254", "2607.99999"}


def test_真实检索_结果字段保持原样(dup_db):
    """去重不能顺手改掉 source / match / score 这些下游要用的字段。"""
    r = PaperRetriever(db_path=dup_db)
    for h in r.retrieve("meta agent", top_k=5):
        assert set(("chunk_id", "paper_id", "text", "section", "title",
                    "score", "source", "match")) <= set(h)


# ── 非 arXiv 的 paper_id：一篇多 chunk 不能被折成一条 ──
#
# 2026-10-01 加。上面那个 fixture 用的是 arXiv ID，去重是对的；
# 但 `_dedup_versions` 的 docstring 写着「非 arXiv ID **不去重**」，
# 而实现对**所有**结果都按 `_base_paper_id` 建 key（对非 arXiv 原样返回 id），
# 于是本地 PDF 库（一篇论文 = 多个 chunk = 同一个 paper_id）
# 整篇被折成一条。文档和实现正好相反，且当时没有任何用例守它 ——
# 补这一节就是因为变异自测发现「改回去依然全绿」。


@pytest.fixture()
def local_pdf_db(tmp_path):
    """两篇本地 PDF，各 5 个 chunk，全部含同一个词元。

    paper_id 长得像本地 PDF 的路径哈希（非 arXiv 形态）。
    """
    from db import connect
    from indexer.search import cjk_segment
    path = tmp_path / "local.db"
    conn = connect(str(path))
    for pid in ("d41d8cd98f00b204e9800998ecf8427e", "da39a3ee5e6b4b0d3255bfef95601890"):
        conn.execute("INSERT OR IGNORE INTO papers (id, title) VALUES (?,?)",
                     (pid, "Local PDF"))
        for seq in range(5):
            cur = conn.execute(
                "INSERT INTO chunks (paper_id, seq, text, section, tokens) VALUES (?,?,?,'',?)",
                (pid, seq, "credit assignment approach %d" % seq, 4))
            conn.execute("INSERT INTO chunks_fts (text, chunk_id, paper_id) VALUES (?,?,?)",
                         (cjk_segment("credit assignment approach %d" % seq),
                          cur.lastrowid, pid))
    conn.commit()
    conn.close()
    return str(path)


def test_本地PDF一篇多chunk不该被折成一条(local_pdf_db):
    """两篇各 5 个 chunk 全命中同一关键词，top_k=5 应当回 5 条。

    旧实现把同一 paper_id 的所有 chunk 折成一条 → 只回 2 条，
    召回直接损失 60%。
    """
    r = PaperRetriever(db_path=local_pdf_db)
    r._embed_query = lambda q: None            # 隔离 ollama，只看去重逻辑
    hits = r.retrieve("credit assignment", top_k=5)
    assert len(hits) == 5, \
        "同一篇本地 PDF 的多个 chunk 被折成了一条：只回了 %d 条" % len(hits)
    assert len({h["chunk_id"] for h in hits}) == 5, "回的不是 5 个不同的 chunk"


def test_去重只对arXiv生效_两族行为必须同时成立(local_pdf_db):
    """同一条代码路径上，arXiv 仍然要去重。

    这是上面那条的**反向钉**：只钉「不折」而不钉「arXiv 仍折」的话，
    把去重整个关掉也能过。
    """
    from db import connect
    from indexer.search import cjk_segment
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        from pathlib import Path
        p = Path(td) / "mixed.db"
        conn = connect(str(p))
        for pid in ("2607.55555v1", "2607.55555v2"):
            conn.execute("INSERT OR IGNORE INTO papers (id, title) VALUES (?,?)",
                         (pid, "ArXiv Paper"))
            cur = conn.execute(
                "INSERT INTO chunks (paper_id, seq, text, section, tokens) VALUES (?,0,?,'',?)",
                (pid, "credit assignment from arxiv", 4))
            conn.execute("INSERT INTO chunks_fts (text, chunk_id, paper_id) VALUES (?,?,?)",
                         (cjk_segment("credit assignment from arxiv"), cur.lastrowid, pid))
        conn.commit()
        conn.close()
        r = PaperRetriever(db_path=str(p))
        r._embed_query = lambda q: None
        hits = r.retrieve("credit assignment", top_k=5)
    assert len(hits) == 1, "arXiv 的 v1/v2 应当去重成 1 条，实际 %d 条" % len(hits)


# ────────── 同一篇多块：top_k 保持「N 篇不同论文」 ──────────
#
# `_dedup_versions` 解决的是「同篇不同版本」，解决不了「同篇不同 chunk」。
# 2026-10-02 实测真实库 837 篇知识卡：换成 chunk_by_section 后
# 837 块 → 3514 块（平均 4.2 块/篇，小节名 4 种，section 0% → 100%）。
# 不加这道闸，top_k=4 就会变成同一篇文章的 前言/方法/结果/结论。

def _mk(pid, cid, score):
    return {"paper_id": pid, "chunk_id": cid, "score": score}


def test_默认不限制每篇条数():
    """默认必须是 0（不限），不是 1。

    限定 1 会把 2026-10-01 修好的回归请回来：
    `test_本地PDF一篇多chunk不该被折成一条` 实测「2 篇各 5 chunk、
    top_k=5 应当回 5 条」，限定 1 就只剩 2 条 —— 召回损失 60%。
    本地导入 PDF 的用户要的是「最相关的几段」，不是「几篇不同的」。
    """
    r = PaperRetriever.__new__(PaperRetriever)
    pool = [_mk("2607.00001v1", 1, 0.99), _mk("2607.00001v1", 2, 0.95),
            _mk("2607.00001v1", 3, 0.90), _mk("2607.00002v1", 4, 0.80)]
    out = r._select_distinct_papers(pool, top_k=4)   # 不传 max_per_paper
    assert [x["chunk_id"] for x in out] == [1, 2, 3, 4], \
        "默认就不该限制每篇条数：%s" % [x["chunk_id"] for x in out]


def test_显式要求时才按篇去重():
    r = PaperRetriever.__new__(PaperRetriever)
    pool = [_mk("2607.00001v1", 1, 0.99), _mk("2607.00001v1", 2, 0.95),
            _mk("2607.00001v1", 3, 0.90), _mk("2607.00002v1", 4, 0.80)]
    out = r._select_distinct_papers(pool, top_k=4, max_per_paper=1)
    assert [x["chunk_id"] for x in out] == [1, 4], \
        "同一篇占了多条：%s" % [x["chunk_id"] for x in out]


def test_取的是该篇分数最高的那一块():
    r = PaperRetriever.__new__(PaperRetriever)
    pool = [_mk("2607.00001v1", 1, 0.99), _mk("2607.00001v1", 2, 0.95),
            _mk("2607.00002v1", 3, 0.80)]
    out = r._select_distinct_papers(pool, top_k=4, max_per_paper=1)
    assert out[0]["chunk_id"] == 1
    assert out[0]["score"] == 0.99


def test_每篇多条时给够top_k():
    r = PaperRetriever.__new__(PaperRetriever)
    pool = [_mk("a%dv1" % i, 10 + j, 0.9 - i * 0.1 - j * 0.01)
            for i in range(2) for j in range(4)]
    out = r._select_distinct_papers(pool, top_k=4, max_per_paper=2)
    assert len(out) == 4
    ids = [x["chunk_id"] for x in out]
    assert ids[:2] in ([10, 11], [11, 10]) or set(ids[:2]) == {10, 11}, ids


def test_不限篇数时保留全部块():
    r = PaperRetriever.__new__(PaperRetriever)
    pool = [_mk("2607.00001v1", i, 0.9 - i * 0.01) for i in range(5)]
    assert len(r._select_distinct_papers(pool, top_k=3, max_per_paper=0)) == 3


def test_不同版本仍算同一篇():
    r = PaperRetriever.__new__(PaperRetriever)
    pool = [_mk("2607.00001v1", 1, 0.99), _mk("2607.00001v2", 2, 0.95)]
    out = r._select_distinct_papers(pool, top_k=5, max_per_paper=1)
    assert len(out) == 1, "v1/v2 被当成两篇了"


def test_非arXiv的本地PDF同样按篇去重():
    r = PaperRetriever.__new__(PaperRetriever)
    pool = [_mk("hashA", 1, 0.99), _mk("hashA", 2, 0.90), _mk("hashB", 3, 0.80)]
    out = r._select_distinct_papers(pool, top_k=5, max_per_paper=1)
    assert [x["chunk_id"] for x in out] == [1, 3]
