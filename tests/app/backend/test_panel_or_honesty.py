"""论文库搜索框的**召回口径**：短语优先 + OR 口径必须如实标出来。

## 缺陷（2026-10-04 实测，真实库 837 篇 / 51958 块，只读副本）

同一个端点 `GET /api/papers?q=`，同一个概念，两种打字语言：

    查询                  表达式                              命中   旧档位
    attention mechanism   "attention" OR "mechanism"         689   exact ← 假精确
    注意力机制            ("注 意 力 机 制") OR ("attention…")  38   exact ← 真精确

689 是「**含 attention 这个词**的论文」，不是「讲注意力机制的论文」——
18 倍的差距，而界面在两种情况下**都一个字都不显示**。
`indexer/search.py::_fts_query_bridged` 的 docstring 里早就记着 689 vs 38
并说「用词级 OR 去喂一个叫『精确』的入口，是拿召回换了一个没人要的假精确」，
但那条结论只应用到了**中文支路**：用户直接打英文时走的是未桥接的
`_fts_query`，仍然是词级 OR。

## 修法是两件事，缺一件就是半个修复

① **短语优先**：词级 OR 时先试整串短语，命中就用它。
   实测 `attention mechanism` 38 = 「注意力机制」38，**逐位相同**；
   `graph neural network` 33 = 「图神经网络」33。
② **OR 口径必须说出来**：短语一条都不中时回退词级 OR，档位是 `or`。
   静默回退仍然是假精确，只是换了个人看不出来。

## 夹具说明

本文件用**小库**（tmp_path）而不是真库：真库 211MB 不可进 git，
且判据必须**在 CI 上也能跑**。中英对称那条用真库量过的数字写进注释，
判据本身在同构的小库上验证「短语 vs OR 会给出不同结果集」这个性质。
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]   # ← 本文件在 tests/app/backend/ 下，是三级
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _body(r):
    if hasattr(r, "body"):
        return json.loads(bytes(r.body).decode())
    return r


@pytest.fixture()
def lib(tmp_path, monkeypatch):
    db = tmp_path / "papers.db"
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    from db.indexer.paper_schema import init_db
    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    init_db(conn)
    from app.backend import library as L
    monkeypatch.setattr(L, "db_path", lambda: db, raising=False)
    return L, conn


def _add(conn, pid, text, title=None):
    """⚠ 插 `chunks_fts` 必须过 `cjk_segment()`，与真实写入路径一致。

    `chunks_fts` 是 `tokenize='unicode61'` 的虚表，中文按**字**索引；
    写入侧不分词、查询侧按短语查，两边对不上会静默命中 0 条。
    夹具比真实写入路径弱的话，症状是「功能没实现」，很容易误判。
    """
    from indexer.search import cjk_segment
    conn.execute("INSERT OR REPLACE INTO papers (id,title,meta_json) "
                 "VALUES (?,?,?)", (pid, title or ("论文 " + pid), "{}"))
    cur = conn.execute("INSERT INTO chunks (paper_id,seq,section,text,tokens) "
                       "VALUES (?,?,?,?,?)", (pid, 0, "", text, len(text) // 4))
    conn.execute("INSERT INTO chunks_fts (text,chunk_id,paper_id) "
                 "VALUES (?,?,?)", (cjk_segment(text), cur.lastrowid, pid))
    conn.commit()


class Test短语优先:
    def test_词级OR但整串短语有命中时用短语(self, lib):
        """核心：库里有一篇真写了 `graph neural network` 整串。

        改之前这篇和 796 篇「各含一个词」的混在一起，标 exact。
        """
        L, conn = lib
        _add(conn, "p_phrase", "we study graph neural network for traffic forecasting")
        _add(conn, "p_1", "graph is a word that appears here")
        _add(conn, "p_2", "neural networks are widely used")
        _add(conn, "p_3", "the network topology matters")
        got = _body(L.list_papers(q="graph neural network"))
        assert got["match"] == "exact", got
        assert [p["id"] for p in got["papers"]] == ["p_phrase"], \
            "短语口径下只有真写了整串的那篇该留下，实际：%s" % got["papers"]

    def test_短语零命中才回退OR并标or(self, lib):
        L, conn = lib
        _add(conn, "p1", "the controllability of diffusion models is studied here")
        _add(conn, "p2", "a diffusion process in physics")
        got = _body(L.list_papers(q="diffusion model controllability"))
        assert got["match"] == "or", got
        assert got["total"] >= 1, got
        assert got["count"] >= 1, got

    def test_中英同一概念给出同一批论文(self, lib):
        """真实库上实测 38=38 / 33=33。判据在同构小库上验这个性质。

        中文走桥接（两片都是短语），英文改前走词级 OR ⇒ 18 倍差距。
        改后英文也先试短语 ⇒ 两边应当一致。
        """
        L, conn = lib
        _add(conn, "p1", "we study the attention mechanism in transformers")
        _add(conn, "p2", "attention is discussed in isolation here")
        _add(conn, "p3", "a mechanism for routing packets")
        en = _body(L.list_papers(q="attention mechanism"))
        zh = _body(L.list_papers(q="注意力机制"))
        assert en["total"] == zh["total"], (en["total"], zh["total"])
        assert [p["id"] for p in en["papers"]] == [p["id"] for p in zh["papers"]], \
            "同一个概念两种语言给出不同论文列表"

    def test_单词查询不给短语也标exact(self, lib):
        """`BM25` 拼短语等于把自己改成空串；13 篇就是最紧的形态。"""
        L, conn = lib
        _add(conn, "p1", "we compare BM25 against dense retrieval")
        got = _body(L.list_papers(q="BM25"))
        assert got["match"] == "exact", got
        assert got["total"] == 1, got

    def test_停用词查询不失效(self, lib):
        L, conn = lib
        _add(conn, "p1", "we study the controllability of diffusion models")
        got = _body(L.list_papers(q="how do we study the diffusion of models"))
        assert got["count"] >= 1, got


class TestOR口径不得被冤判:
    """冤判的代价是训练用户忽略标记 —— 标记一旦撒谎就没有价值。"""

    def test_中文桥接两片都是短语时标exact(self, lib):
        L, conn = lib
        _add(conn, "p1", "we study the attention mechanism in transformers")
        got = _body(L.list_papers(q="注意力机制"))
        assert got["match"] == "exact", \
            "桥接的两片都是短语，精度没丢，标 or 是冤判"

    def test_含汉字的混合查询标or但仍给结果(self, lib):
        """`graph 神经网络` 是「必须标 OR 但不给短语」的那一类。

        短语形态只应在**全拉丁**时给（跨中英打不中，且会丢掉中文限定），
        但口径判定与短语生成是**两件不同的事** —— 混起来会漏标。
        """
        L, conn = lib
        _add(conn, "p1", "graph structured memory for agents")
        got = _body(L.list_papers(q="graph 神经网络"))
        assert got["match"] == "or", got
        assert got["total"] >= 1, got

    def test_无查询时match为null(self, lib):
        L, conn = lib
        _add(conn, "p1", "arbitrary body text")
        got = _body(L.list_papers())
        assert got["match"] is None, got

    def test_两路都空时如实报0(self, lib):
        L, conn = lib
        _add(conn, "p1", "we study quantum chromodynamics")
        got = _body(L.list_papers(q="diffusion model controllability"))
        assert got["count"] == 0, got
        assert got["total"] == 0, got
        # 空结果时档位没有意义，但**不许**是 relaxed 之外的谎报
        assert got["match"] in ("exact", "or", "relaxed"), got


class Test两条兜底路互不吞掉:
    def test_短语优先在放宽路之前(self, lib):
        """顺序反了会怎样：放宽路是切块 + 前缀通配，命中率高得多，
        会把本该给短语的查询先吃掉，`match` 永远是 relaxed。"""
        L, conn = lib
        _add(conn, "p1", "we study graph neural network for forecasting")
        got = _body(L.list_papers(q="graph neural network"))
        assert got["match"] == "exact", got
        assert got["total"] == 1, got

    def test_筛选条件在or口径下仍然生效(self, lib):
        L, conn = lib
        _add(conn, "p1", "the controllability of diffusion models")
        conn.execute("UPDATE papers SET year=2024 WHERE id='p1'")
        conn.execute("INSERT OR REPLACE INTO papers (id,title,meta_json,year) "
                     "VALUES ('p2','p2','{}',2019)")
        cur = conn.execute("INSERT INTO chunks (paper_id,seq,section,text,tokens) "
                           "VALUES ('p2',0,'','diffusion models in the early work',20)")
        from indexer.search import cjk_segment
        conn.execute("INSERT INTO chunks_fts (text,chunk_id,paper_id) VALUES (?,?,?)",
                     (cjk_segment("diffusion models in the early work"),
                      cur.lastrowid, "p2"))
        conn.commit()
        got = _body(L.list_papers(q="diffusion model controllability", year=2024))
        assert [p["id"] for p in got["papers"]] == ["p1"], got

    def test_分页在or口径下仍然正确(self, lib):
        L, conn = lib
        for i in range(6):
            _add(conn, "p%d" % i, "diffusion model and controllability study %d" % i)
        p1 = _body(L.list_papers(q="diffusion model controllability", limit=2, offset=0))
        p2 = _body(L.list_papers(q="diffusion model controllability", limit=2, offset=2))
        assert p1["count"] == 2 and p2["count"] == 2, (p1, p2)
        assert p1["total"] == 6, p1
        assert not ({p["id"] for p in p1["papers"]} &
                    {p["id"] for p in p2["papers"]}), (p1, p2)

    def test_翻过精确结果最后一页不许换口径(self, lib):
        """2026-10-03 修过一次：判据误用当页 rows，翻过末页被当成
        「精确路一条都拿不到」而整体换路。

        ⚠ 夹具必须有**放宽路命中更多论文**的那一批，否则复现不出来：
        6 篇都写整串时，精确与放宽在 offset=6 都返回 0 行，
        `if r_rows:` 不成立、档位不变，判据于是恒绿。
        实测：变异把 `if not total` 退回 `if not rows` 时，
        这个「6 篇都是整串」的夹具**逃掉了**。
        """
        L, conn = lib
        for i in range(6):
            _add(conn, "exact%d" % i, "graph neural network application %d" % i)
        for i in range(10):
            # 只含一个词 ⇒ 精确路的 OR 能中、放宽路也能中，但**短语打不中**。
            # 精确 total=6、放宽 total=16 ⇒ 翻过第 6 条之后放宽路还有货，
            # 这正是用户会遇到的形态（第 3 页开始内容突然变了）。
            _add(conn, "or%d" % i, "the network topology matters %d" % i)
        p1 = _body(L.list_papers(q="graph neural network", limit=2, offset=0))
        p_past = _body(L.list_papers(q="graph neural network", limit=2, offset=6))
        assert p1["match"] == "exact", p1
        assert p_past["count"] == 0, p_past
        assert p_past["match"] == "exact", \
            "越过末页后当页 0 行，但全局还有 6 篇 —— 换口径是谎报"
        assert p_past["total"] == 6, p_past
        assert p_past["total"] == p1["total"], \
            "同一查询因翻页给出两套 total 和两套档位"


class Test导出同源义务:
    def test_导出响应带match档位(self, lib):
        """`.bib` 是要直接写进论文的：一份 822 篇的 .bib 看上去和
        一份 33 篇的毫无区别。"""
        L, conn = lib
        _add(conn, "p1", "we study the controllability of diffusion models")
        got = _body(L.export_papers_bibtex(q="diffusion model controllability"))
        assert got.get("match") == "or", got
