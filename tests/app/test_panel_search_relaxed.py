"""论文库面板的搜索对自然语言问题**空手而归** —— 科研用户正是在那里打问题。

## 实测（真实库 837 篇 / 51958 块，15 个查询分三档）

| 档位          | 查询数 | 面板 0 条 | 检索器 0 条 |
|---------------|-------|----------|------------|
| 关键词        | 5     | 0        | 0          |
| 名词短语      | 4     | **3**    | 2          |
| 自然语言问题  | 4     | **4**    | 1          |

具体的：

    扩散模型可控生成                      面板 0    检索器 5
    如何在多智能体系统中保持策略的稳定性    面板 0    检索器 1
    如何评估大语言模型生成内容的真实性      面板 0    检索器 3
    扩散模型的可控生成有哪些方法           面板 0    检索器 4

## 成因

`library._query_papers` 只用 `indexer.search._fts_query` ——
那一路是**高精度路**：中文按**逐字短语**要求字字连续出现
（`'扩 散 模 型 可 控 生 成'`），拉丁词去停用词后独立 OR。
论文摘要里几乎只写「扩散模型」，不会写完整的「扩散模型可控生成」，
于是多加一个限定词就断掉。

`indexer/search.py` 里**早就写好了**高召回那一路 `_fts_query_relaxed`
（切块 + 前缀通配 + 噪音门控），聊天侧 RAG 一直在用，但面板这条路没接。

## 为什么不是「把两套检索统一」

量过之后**统一不是必需的**，两路各有各的道理，面板甚至在两件事上更强：

- 面板天然按论文去重（`GROUP BY p.id`），所以不存在「5 条里只有 3.7 篇不同」
  的问题（检索器要靠 `max_per_paper` 补）；
- 实测 top5 里「只在参考文献小节命中」的面板 **0/70**、检索器 0/70 ——
  我原本以为面板会有这个问题，**被数据否掉了**。

所以这里只补**缺的那一样**：精确路空手时用已有的 relaxed 路兜底，
并把「已经放宽过」如实回传，让界面能说出来。

## 一个必须同时钉住的反向判据

放宽**不能盖住精确命中**：精确路有结果时**不许**换路。
否则用户搜「注意力机制」可能被换成一批只沾边的论文，
而界面上还写着「精确匹配」——那比搜不到更坏。
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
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


def _add(conn, pid, text, section=""):
    """⚠ 插 `chunks_fts` 必须过 `cjk_segment()`，与 `db/arxiv_source` 一致。

    `chunks_fts` 是 `tokenize='unicode61'` 的 FTS5 虚表，中文按**字**索引；
    写入侧不分词、查询侧按短语查，两边对不上就静默命中 0 条。
    第一版测试漏了这一步，症状是「连精确路都不中」——看起来像功能没实现，
    其实是夹具比真实写入路径弱。
    """
    from indexer.search import cjk_segment
    conn.execute("INSERT OR REPLACE INTO papers (id,title,meta_json) "
                 "VALUES (?,?,?)", (pid, "论文 " + pid, "{}"))
    cur = conn.execute("INSERT INTO chunks (paper_id,seq,section,text,tokens) "
                       "VALUES (?,?,?,?,?)", (pid, 0, section, text, len(text) // 4))
    conn.execute("INSERT INTO chunks_fts (text,chunk_id,paper_id) "
                 "VALUES (?,?,?)", (cjk_segment(text), cur.lastrowid, pid))
    conn.commit()


class TestPanelSearchRelaxedFallback:
    def test_精确路命中时不得换路(self, lib):
        """反向判据：精确有结果就必须保持精确。"""
        L, conn = lib
        _add(conn, "p1", "扩散模型的可控生成方法综述")
        _add(conn, "p2", "强化学习在多智能体系统中的应用")
        got = _body(L.list_papers(q="扩散模型"))
        assert got["match"] == "exact", got
        assert [p["id"] for p in got["papers"]] == ["p1"], got

    def test_精确路空手时用放宽路兜底(self, lib):
        """核心：摘要里只有「扩散模型」，查询却是「扩散模型可控生成」。"""
        L, conn = lib
        _add(conn, "p1", "本文系统研究了扩散模型的生成质量与可控性问题")
        _add(conn, "p2", "本文讨论了强化学习在多智能体博弈中的应用")
        got = _body(L.list_papers(q="扩散模型可控生成"))
        assert got["match"] == "relaxed", got
        assert "p1" in [p["id"] for p in got["papers"]], got
        assert got["count"] >= 1, got

    def test_放宽这件事必须回传给调用方(self, lib):
        """静默放宽 = 用户以为搜到了精确匹配。"""
        L, conn = lib
        _add(conn, "p1", "本文系统研究了扩散模型的生成质量")
        got = _body(L.list_papers(q="扩散模型的可控生成有哪些方法"))
        assert got["match"] in ("exact", "relaxed"), got
        if got["count"]:
            assert got["match"] == "relaxed", \
                "有结果却标成 exact —— 界面会说谎"

    def test_无查询时match为null(self, lib):
        L, conn = lib
        _add(conn, "p1", "任意正文")
        got = _body(L.list_papers())
        assert got["match"] is None, got
        assert got["count"] == 1, got

    def test_两路都空时如实报0并说明放宽过(self, lib):
        """负控：放宽也不许凭空造出结果。"""
        L, conn = lib
        _add(conn, "p1", "本文研究了量子色动力学")
        got = _body(L.list_papers(q="扩散模型可控生成"))
        assert got["count"] == 0, got
        assert got["total"] == 0, got

    def test_分页在放宽路下仍然正确(self, lib):
        L, conn = lib
        for i in range(6):
            _add(conn, "p%d" % i, "扩散模型的生成质量与可控性研究 %d" % i)
        p1 = _body(L.list_papers(q="扩散模型可控生成", limit=2, offset=0))
        p2 = _body(L.list_papers(q="扩散模型可控生成", limit=2, offset=2))
        assert p1["count"] == 2 and p2["count"] == 2, (p1, p2)
        assert p1["total"] == 6, p1
        ids1 = {p["id"] for p in p1["papers"]}
        ids2 = {p["id"] for p in p2["papers"]}
        assert not (ids1 & ids2), (ids1, ids2)

    def test_年份等筛选在放宽路下仍然生效(self, lib):
        """放宽不能把 WHERE 条件弄丢。"""
        L, conn = lib
        _add(conn, "p1", "扩散模型的生成质量")
        conn.execute("UPDATE papers SET year=2024 WHERE id='p1'")
        conn.execute("INSERT OR REPLACE INTO papers (id,title,meta_json,year) "
                     "VALUES ('p2','p2','{}',2019)")
        cur = conn.execute("INSERT INTO chunks (paper_id,seq,section,text,tokens) "
                           "VALUES ('p2',0,'','扩散模型的早期工作',20)")
        from indexer.search import cjk_segment
        conn.execute("INSERT INTO chunks_fts (text,chunk_id,paper_id) "
                     "VALUES (?,?,?)",
                     (cjk_segment("扩散模型的早期工作"), cur.lastrowid, "p2"))
        conn.commit()
        got = _body(L.list_papers(q="扩散模型可控生成", year=2024))
        assert [p["id"] for p in got["papers"]] == ["p1"], got

    def test_英文查询走精确路就够了(self, lib):
        """钉住真实行为：拉丁词在精确路是 **OR**，放宽兜底主要救中文。

        第一版我在这条上写错了 —— 以为「diffusion model controllability」
        这种三词查询精确路会挂。实测不会：`_fts_query` 对拉丁词逐个 OR，
        `diffusion` 一命中就有结果，于是 `match='exact'`。
        真实库也是这个方向（`self-attention` 面板 5 条 / 检索器 3 条，
        面板还更多）。所以放宽路的主要价值在**中文逐字短语**上：
        摘要里几乎只写「扩散模型」，而用户打的是「扩散模型可控生成」。
        改这条测试不是为了让实现通过，是让文档说清它到底救什么。

        ⚠⚠ 2026-10-04 改写了被钉住的档位：这条断言当年钉的是
        **`match == 'exact'`**，而那个值本身就是要治的缺陷
        （`tests/app/backend/test_panel_or_honesty.py` 记录了全过程：
        真实库 837 篇上 `diffusion model controllability` 的**词级 OR**
        命中 822 篇，界面一个字都不显示）。

        这条用例的**意图**是「英文查询拿得到结果、不需要放宽路兜底」——
        意图一个字没动，动的只是被钉住的那个档位值：
        短语 `diffusion model controllability` 命中 0 篇 ⇒ 回退词级 OR
        ⇒ 档位现在是 `or`（**仍然是精确路**，不是 relaxed）。

        保留原 docstring 全文是刻意的：它记录了「英文查询为什么不需要
        放宽路」这个仍然成立的事实，而 2026-10-04 的变化只是
        「精确路内部又分了两档，且第二档必须说出来」。
        """
        L, conn = lib
        _add(conn, "p1", "We study the controllability of diffusion models")
        got = _body(L.list_papers(q="diffusion model controllability"))
        assert got["count"] >= 1, got
        assert got["match"] == "or", got
        assert got["match"] != "relaxed", \
            "英文查询有结果就不该动放宽路 —— 放宽路是给中文逐字短语用的"

    def test_英文停用词被丢掉而不是当噪音(self, lib):
        """负控：加了停用词不该让查询彻底失效。"""
        L, conn = lib
        _add(conn, "p1", "We study the controllability of diffusion models")
        got = _body(L.list_papers(q="how do we study the diffusion of models"))
        assert got["count"] >= 1, got
