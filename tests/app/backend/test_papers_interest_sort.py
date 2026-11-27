# -*- coding: utf-8 -*-
"""`sort=interest`（按语义相关度排序）——「有限空间放足够多论文」的正面那半。

## 这个功能解决什么

面板原有的四档排序里，`sort=relevance` 走的是 **FTS 的 BM25 名次**，
找的是「含这些词的论文」。但库里 95% 的正文是英文、中文提问先要靠桥接，
而近义/跨语言那一面（中文问「多智能体」↔ 英文写 multi-agent）BM25 看不见。
⇒ 真实库实测同一个查询：

    sort=date      前 5 条是最新入库的，其中 5/5 与「多智能体」无关
    sort=interest  前 5 条全是 multi-agent 论文

## ⚠ 三条「不许悄悄降级」的硬约束

本项目反复栽在同一族毛病上：功能在、界面在、不出声地退化成别的样子。
所以这三条各自钉死：

1. **没有查询词就不许排**。没有 q 就没有「兴趣」，此时退回 date 排序
   = 用户点了「按相关度」却拿到时间序，且界面一个字都不提示。
2. **后端不可用不许排**。同上，且更隐蔽 —— 用户会以为
   「按相关度搜过了，最新的就是最相关的」。
3. **没有向量的论文不许被丢掉**。真库 18749 篇里只有 18741 篇有向量，
   那 8 篇必须留在结果里排到最后，而不是消失。
   静默丢论文比排后面更坏：用户以为库里没有。

## 变异清单（`.runtime/mut_interest_sort.py`）
1. 删掉「没有 q 就报错」那道门 → 判红
2. 后端不可用时改成照常返回 → 判红
3. `_interest_slice` 里把「无分数」当成 -inf 之外的特殊值直接过滤 → 判红
4. 排序不按分数降序（升序）→ 判红
"""
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.backend import library  # noqa: E402

SEED = ["p%d" % i for i in range(1, 7)]


def _make_db(path):
    c = sqlite3.connect(str(path))
    c.executescript(
        """
        CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT, abstract TEXT,
                             year INTEGER, url TEXT, source TEXT,
                             meta_json TEXT, added_at REAL);
        CREATE TABLE chunks (id INTEGER PRIMARY KEY, paper_id TEXT, seq INTEGER,
                             text TEXT);
        CREATE VIRTUAL TABLE chunks_fts USING fts5(
            text, paper_id UNINDEXED, tokenize='unicode61');
        """)
    # ⚠⚠ FTS 里必须存 **cjk_segment 之后**的文本（生产入库就是这么做的）。
    #   直接存原文 ⇒ `unicode61` 把中文当一整词，「多 智 能 体」这种
    #   逐字短语查询一条都不中 —— 本文件第一版就栽在这里，
    #   症状是「连 sort=date 都返回 0 条」，看着像功能坏了，其实是夹具。
    from indexer.search import cjk_segment
    for i, pid in enumerate(SEED):
        c.execute("INSERT INTO papers VALUES (?,?,?,?,?,?,?,?)",
                  (pid, "论文 %s" % pid, "摘要：多智能体协作研究", 2026,
                   "u", "arxiv", None, float(i)))
        body = "多智能体 body %s" % pid
        c.execute("INSERT INTO chunks (paper_id, seq, text) VALUES (?,?,?)",
                  (pid, 0, body))
        c.execute("INSERT INTO chunks_fts (text, paper_id) VALUES (?,?)",
                  (cjk_segment(body), pid))
    c.commit()
    c.close()


@pytest.fixture()
def db(tmp_path, monkeypatch):
    p = tmp_path / "papers.db"
    _make_db(p)
    monkeypatch.setenv("PAPERS_DB", str(p))
    return p


def _stub_scores(monkeypatch, scores, state="ok", error=None):
    """把打分函数换掉：本文件要验的是**排序**，不是嵌入后端。"""
    def fake(db_path, query_text):
        return scores, {"state": state, "error": error, "scored_papers": len(scores)}
    monkeypatch.setattr(library, "_semantic_scores", fake)


def _ids(res):
    return [p["id"] for p in res["papers"]]


# ─────────────────── ① 排序真的按分数降序 ───────────────────

def test_按分数降序排(db, monkeypatch):
    # SQL 的默认次序是 p.added_at DESC ⇒ p6..p1
    _stub_scores(monkeypatch, {"p1": 0.9, "p2": 0.5, "p6": 0.7})
    res = library.list_papers(q="多智能体", sort="interest", limit=3)
    assert res["degraded"] is False
    assert _ids(res) == ["p1", "p6", "p2"], _ids(res)


def test_并列时保持SQL次序而不是随机跳(db, monkeypatch):
    """三篇同分（0.5）⇒ 必须按 SQL 给的次序 p6,p5,p4 排。
    排序不稳定的话，翻页时同分的论文会来回跳，用户点两次结果不一样。"""
    _stub_scores(monkeypatch, {"p4": 0.5, "p5": 0.5, "p6": 0.5})
    res = library.list_papers(q="多智能体", sort="interest", limit=3)
    assert _ids(res) == ["p6", "p5", "p4"], _ids(res)


def test_没分数的论文排最后但一个都不许丢(db, monkeypatch):
    """⚠ 这条是「静默丢论文」的对立面：真库有 8 篇只有元数据没有向量。"""
    _stub_scores(monkeypatch, {"p2": 0.9})
    res = library.list_papers(q="多智能体", sort="interest", limit=10)
    assert _ids(res)[:2] == ["p2", "p6"] or _ids(res)[0] == "p2"
    assert len(res["papers"]) == 6, "论文被丢了：%d" % len(res["papers"])
    assert set(_ids(res)) == set(SEED), "论文集变了：%s" % sorted(_ids(res))


# ─────────────────── ② 分页不许乱 ───────────────────

def test_翻页零重叠且不漏(db, monkeypatch):
    _stub_scores(monkeypatch, {"p%d" % i: i / 10.0 for i in range(1, 7)})
    pages = []
    for off in (0, 3, 6):
        res = library.list_papers(q="多智能体", sort="interest", limit=3, offset=off)
        pages.extend(_ids(res))
    assert len(pages) == 6, pages
    assert len(set(pages)) == 6, "翻页出现重复（说明排序后再切页那段没生效）：%s" % pages
    assert pages[0] == "p6", "分数最高的应排最前：%s" % pages


def test_total与实际能翻出的条数一致(db, monkeypatch):
    _stub_scores(monkeypatch, {"p1": 1.0})
    res = library.list_papers(q="多智能体", sort="interest", limit=2)
    assert res["total"] == 6, res["total"]


# ─────────────────── ③ 三条硬约束 ───────────────────

def test_没有查询词时如实报错而不是退回时间序(db, monkeypatch):
    _stub_scores(monkeypatch, {"p1": 0.9})
    res = library.list_papers(sort="interest", limit=5)
    assert res["degraded"] is True
    assert res["degraded_kind"] == "interest_needs_query"
    assert res["papers"] == [], "降级时不该还塞一批按时间排的结果"
    assert "查询词" in res["degraded_reason"]


def test_后端不可用时如实报错而不是退回时间序(db, monkeypatch):
    """⚠ 这是最容易骗过人的一条：照常返回一批结果，界面看不出任何异常，
    而用户会把「最新的」当成「最相关的」。"""
    _stub_scores(monkeypatch, {}, state="no_backend", error="连不上后端")
    res = library.list_papers(q="多智能体", sort="interest", limit=5)
    assert res["degraded"] is True
    assert res["degraded_kind"] == "interest_no_backend"
    assert "连不上后端" in res["degraded_reason"], res["degraded_reason"]
    assert res["papers"] == [], "后端挂了却还返回 6 篇 —— 那就是在骗人"


def test_库里没向量时也要说清是哪一种(db, monkeypatch):
    _stub_scores(monkeypatch, {}, state="no_vectors", error="库里没有 bge-m3 的向量")
    res = library.list_papers(q="多智能体", sort="interest", limit=5)
    assert res["degraded"] is True
    assert res["degraded_kind"] == "interest_no_backend"
    assert "bge-m3" in res["degraded_reason"]


# ─────────────────── ④ 其它四档排序不受影响 ───────────────────

def test_其它排序档位照旧工作(db):
    for s in ("date", "relevance", "score", "title"):
        res = library.list_papers(q="多智能体", sort=s, limit=3)
        assert res["degraded"] is False, (s, res.get("degraded_reason"))
        assert len(res["papers"]) == 3, s


def test_非法排序档位仍然被拦(db):
    res = library.list_papers(q="多智能体", sort="nope", limit=3)
    assert getattr(res, "status_code", None) == 400

# 入口连线守卫：保留真实 _semantic_scores/构造器/向量聚合/列表查询，
# 仅注入查询向量或传输失败；防止排序测试整段替换打分后漏掉缺失导入。
@pytest.fixture()
def wired_db(db, monkeypatch):
    import struct
    from app.backend import config as cfg_mod
    monkeypatch.setattr(cfg_mod.config.llm, "embed_model", "fixture-embed")
    monkeypatch.setenv("PAPER_EMBED_URL", "http://127.0.0.1:9")
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE embeddings (chunk_id INTEGER, model TEXT, dim INTEGER, vector BLOB)")
    for cid, model, vector in [(1,"fixture-embed",[1.,0.]),(2,"fixture-embed",[0.,1.]),
                               (6,"bge-m3",[1.,0.])]:
        conn.execute("INSERT INTO embeddings VALUES (?,?,?,?)", (cid,model,2,struct.pack('<2f',*vector)))
    conn.commit();conn.close()
    return db


def test_真实打分入口按当前配置模型读取库存(wired_db, monkeypatch):
    from indexer.search import PaperRetriever
    seen = []
    def query(self, text):
        seen.append((self.embed_model,text))
        return [1.,0.]
    monkeypatch.setattr(PaperRetriever,"_embed_query",query)
    scores, status = library._semantic_scores(str(wired_db),"多智能体")
    assert status["state"] == "ok"
    assert status["model"] == "fixture-embed"
    assert set(scores) == {"p1","p2"}  # 出厂bge-m3那一篇不能被借来证明配置通。
    assert scores["p1"] > scores["p2"]
    res = library.list_papers(q="多智能体",sort="interest",limit=6)
    assert res["degraded"] is False
    assert _ids(res)[:2] == ["p1","p2"]
    assert len(res["papers"]) == 6
    assert seen == [("fixture-embed","多智能体")]*2
    assert library.stats()["index_legs"]["vector"]["rows"] == 2


def test_真实入口传输失败如实说明且关键词仍可用(wired_db, monkeypatch):
    from indexer.search import PaperRetriever
    def failed(self, text):
        self._vector_error = "测试传输边界不可达"
        return None
    monkeypatch.setattr(PaperRetriever,"_embed_query",failed)
    res = library.list_papers(q="多智能体",sort="interest",limit=6)
    assert res["degraded"] is True
    assert res["degraded_kind"] == "interest_no_backend"
    assert "测试传输边界不可达" in res["degraded_reason"]
    assert "NameError" not in res["degraded_reason"]
    assert res["papers"] == []
    keyword = library.list_papers(q="多智能体",sort="relevance",limit=6)
    assert keyword["degraded"] is False
    assert len(keyword["papers"]) == 6


def test_当前模型缺向量不借默认模型的成功(wired_db, monkeypatch):
    from indexer.search import PaperRetriever
    from app.backend import config as cfg_mod
    monkeypatch.setattr(cfg_mod.config.llm,"embed_model","missing-model")
    monkeypatch.setattr(PaperRetriever,"_embed_query",lambda self,text:[1.,0.])
    res = library.list_papers(q="多智能体",sort="interest",limit=6)
    assert res["degraded"] is True
    assert res["degraded_kind"] == "interest_no_backend"
    assert "没有 missing-model 的向量" in res["degraded_reason"]
    assert res["papers"] == []
