"""tests/db/test_arxiv_source.py — arXiv 拉取入库层（db/arxiv_source.py）

重点不是"能不能插进去"，而是**同一篇论文不会被插两次**。
2026-10-01 实测：库里存 `2305.16291v1`，arXiv API 返回同一篇的
`2305.16291v2`。主键一当就成两篇不同的论文，每天拉一次重复行稳定增长。
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from db.arxiv_source import (
    CHUNK_BASIS_API,
    CHUNK_BASIS_FULLTEXT,
    _meta_json_for,
    base_arxiv_id,
    chunk_basis_text,
    ingest_arxiv,
    known_arxiv_ids,
    version_of,
)

_ROOT = Path(__file__).resolve().parents[2]
_ABSTRACT = ("This paper studies reinforcement learning for large language model "
             "agents in multi-agent environments. " * 3)


def _conn(tmp_path) -> sqlite3.Connection:
    from db import connect
    return connect(str(tmp_path / "p.db"))


def _paper(aid="2305.16291v2", title="Voyager: An Open-Ended Embodied Agent",
           abstract=_ABSTRACT, authors=("Alice Zhang", "Bob Li"),
           published="2023-05-28T17:59:01Z",
           categories=("cs.AI", "cs.LG")):
    return {
        "arxiv_id": aid,
        "title": title,
        "abstract": abstract,
        "authors": list(authors),
        "published": published,
        "categories": list(categories),
        "pdf_url": "https://arxiv.org/pdf/%s" % aid,
        "arxiv_url": "https://arxiv.org/abs/%s" % aid,
    }


# ── 纯函数 ────────────────────────────────────────────────────────────────


class TestIds:
    def test_去版本号(self):
        assert base_arxiv_id("2305.16291v2") == "2305.16291"
        assert base_arxiv_id("2608.14945v1") == "2608.14945"

    def test_非arXiv形态原样返回(self):
        """bioRxiv 是 DOI 形态，去后缀没有意义，原样返回才对。"""
        for s in ("10.1101/2025.11.14.688412v3", "manual-1", ""):
            assert base_arxiv_id(s) == s.strip()

    def test_版本号(self):
        assert version_of("2305.16291v2") == 2
        assert version_of("2305.16291") is None
        assert version_of("10.1101/2025.11.14.688412v3") is None

    def test_已知表只收arXiv形态(self, tmp_path):
        conn = _conn(tmp_path)
        for pid, src in (("2305.16291v1", "arxiv"),
                         ("2608.14945v2", "arxiv"),
                         ("10.1101/2025.11.14.688412v3", "biorxiv"),
                         ("manual-1", "manual")):
            conn.execute("INSERT INTO papers (id, title, source) VALUES (?,?,?)",
                         (pid, "T " + pid, src))
        conn.commit()
        known = known_arxiv_ids(conn)
        assert known == {"2305.16291": "2305.16291v1",
                         "2608.14945": "2608.14945v2"}, known
        # bioRxiv 那条不能被认领，否则 arXiv 链路会去改一篇 biorxiv 论文
        assert "10.1101/2025.11.14.688412v3" not in known


class TestChunkBasis:
    def test_无全文用标题加摘要(self):
        text, basis = chunk_basis_text(_paper())
        assert basis == CHUNK_BASIS_API
        assert "Voyager" in text and "reinforcement learning" in text

    def test_有全文就用全文(self):
        text, basis = chunk_basis_text(_paper(), "Body text about agents. " * 40)
        assert basis == CHUNK_BASIS_FULLTEXT
        assert "Body text about agents" in text

    def test_只有标题也能切(self):
        """摘要为空时不能什么都不给 —— 空 chunk 等于这篇论文搜不到。"""
        text, basis = chunk_basis_text(_paper(abstract=""))
        assert basis == CHUNK_BASIS_API
        assert text.strip() == "Voyager: An Open-Ended Embodied Agent"

    def test_标题在全文首行不重复(self):
        p = _paper()
        text, _ = chunk_basis_text(p, "Voyager: An Open-Ended Embodied Agent\n\nbody")
        assert text.count("Voyager: An Open-Ended Embodied Agent") == 1


# ── 入库 ──────────────────────────────────────────────────────────────────


class TestIngestArxiv:
    def test_新论文写进papers_chunks_fts(self, tmp_path):
        conn = _conn(tmp_path)
        stats = ingest_arxiv(conn, [_paper()])
        # 2026-10-02：返回字典多了 `kept_fulltext`（这一轮保住了已有全文块、
        # 没有用摘要重切的篇数，见 `ingest_arxiv` 里的降级守卫）。
        # 逐条论证这是**契约扩展**而不是预期写错：
        #   · 消费方 `db/arxiv_pull.py:239` 是 `report["ingest"] = stats` 整字典
        #     塞进去、按名取 `papers`/`updated`，不枚举键 → 加键不影响它；
        #   · `skipped`/`updated` 的含义一个字没改（新论文仍然是 0/0）；
        #   · 新键单列而不是并进 `skipped`：`skipped` 是「这篇没处理」，
        #     而 kept_fulltext 的论文**元数据已经刷新了**，只是块没重切。
        # 2026-10-18：又多了 `ids`（本轮实际写入/更新的论文 id 列表，
        # 供水入库后自动打标使用）。同一原则：契约扩展、按名取用、
        # 新键必须显式——这里是本批真的写了哪一篇，不是「来什么收什么」。
        # 断言保持严格：新键必须显式为 0，不是「来什么收什么」。
        assert stats == {"papers": 1, "chunks": stats["chunks"],
                         "skipped": 0, "updated": 0, "kept_fulltext": 0,
                         "ids": ["2305.16291v2"], "added_ids": ["2305.16291v2"],
                         "indexed_content": {"2305.16291v2": "abstract_only"}}
        assert conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] >= 1
        assert (conn.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0]
                == conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0])
        row = conn.execute("SELECT source, year, url FROM papers").fetchone()
        assert row[0] == "arxiv" and row[1] == 2023
        assert row[2] == "https://arxiv.org/abs/2305.16291v2"
        # 2026-10-03：标题/摘要也要进 `papers_fts`（检索的第三条腿）。
        # 原来这张表**只有全量重建一个写出口** ⇒ 每天拉回来的新论文
        # 标题和摘要一个字都进不了索引，「标题就叫 XXX 的论文」只能靠
        # 正文块里顺带提一次的那个词被检索到（真库实测 top1 因此选错）。
        # ⚠ 第一版写成 `paper_id NOT IN (SELECT paper_id FROM chunks_fts)`，
        #   想表达「它不在正文那条腿里」—— 可同一篇**同时**在两条腿里，
        #   于是这个条件恒假、断言恒红，而红的原因与被测行为无关。
        #   负控（只改注释）当场抓到：注释版也红。判据必须量「它在里面」。
        pid = conn.execute("SELECT id FROM papers").fetchone()[0]
        n_meta = conn.execute(
            "SELECT COUNT(*) FROM papers_fts WHERE paper_id=?", (pid,)).fetchone()[0]
        assert n_meta == 1, "arXiv 入库的论文必须同时在标题/摘要索引里"
        hit = conn.execute(
            "SELECT COUNT(*) FROM papers_fts WHERE papers_fts MATCH ?",
            ("Voyager",)).fetchone()[0]
        assert hit == 1, "按标题词必须 MATCH 得到（实测 %d）" % hit

    def test_重拉更新标题时第三条腿也跟着更新(self, tmp_path):
        """`reusing` 分支走 UPDATE —— 标题变了，第三条腿必须跟着变，
        否则它会一直停在上一个版本的标题上。"""
        conn = _conn(tmp_path)
        ingest_arxiv(conn, [_paper()])
        ingest_arxiv(conn, [_paper(title="Voyager: An Open-Ended Embodied Agent (v2)")])
        n = conn.execute(
            "SELECT COUNT(*) FROM papers_fts WHERE papers_fts MATCH ?",
            ('"v2"',)).fetchone()[0]
        assert n == 1, "更新后的标题必须能在索引里搜到（实测 %d）" % n
        old = conn.execute(
            "SELECT COUNT(*) FROM papers_fts WHERE papers_fts MATCH ?",
            ("Agent",)).fetchone()[0]
        assert old == 1, "同一篇在 papers_fts 里只能有一行（实测 %d）" % old

    def test_写作者(self, tmp_path):
        conn = _conn(tmp_path)
        ingest_arxiv(conn, [_paper()])
        n = conn.execute("SELECT COUNT(*) FROM paper_authors").fetchone()[0]
        assert n == 2, n
        pos = [r[0] for r in conn.execute(
            "SELECT position FROM paper_authors ORDER BY position")]
        assert pos == [0, 1], "作者顺序要保留，引用里是按序数的"

    def test_无arxiv_id被跳过(self, tmp_path):
        conn = _conn(tmp_path)
        stats = ingest_arxiv(conn, [{"title": "no id"}, _paper("2601.1v1")])
        assert stats["skipped"] == 1
        assert stats["papers"] == 1
        assert conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0] == 1

    def test_重跑幂等(self, tmp_path):
        conn = _conn(tmp_path)
        ingest_arxiv(conn, [_paper()])
        first = conn.execute(
            "SELECT id, title, added_at FROM papers").fetchall()
        n_chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        ingest_arxiv(conn, [_paper()])
        again = conn.execute(
            "SELECT id, title, added_at FROM papers").fetchall()
        assert [tuple(r) for r in first] == [tuple(r) for r in again]
        assert (conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
                == n_chunks), "重跑把 chunk 越堆越多"
        assert (conn.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0]
                == n_chunks)

    def test_limit生效(self, tmp_path):
        conn = _conn(tmp_path)
        ps = [_paper("2601.0000%dv1" % i, title="P%d" % i) for i in range(5)]
        stats = ingest_arxiv(conn, ps, limit=2)
        assert stats["papers"] == 2
        assert conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0] == 2


class TestVersionDedup:
    """同一篇论文的 v2 回来时，绝不能变成第二行。"""

    def _seed_v1(self, tmp_path, pid="2305.16291v1"):
        conn = _conn(tmp_path)
        conn.execute(
            "INSERT INTO papers (id, title, abstract, year, url, source, "
            "citation_count, meta_json) VALUES (?,?,?,?,?,?,?,?)",
            (pid, "Old Title", "old abstract", 2023,
             "https://arxiv.org/abs/%s" % pid, "arxiv", 42, '{"note": "人工笔记"}'))
        conn.commit()
        return conn

    def test_v2不新增行而是更新原行(self, tmp_path):
        conn = self._seed_v1(tmp_path)
        stats = ingest_arxiv(conn, [_paper("2305.16291v2", title="New Title")])
        assert stats["updated"] == 1 and stats["papers"] == 0
        rows = conn.execute("SELECT id, title FROM papers").fetchall()
        assert len(rows) == 1, "同一篇论文被插成了两行：%s" % rows
        assert rows[0][0] == "2305.16291v1", "主键被改了，外键会全部悬空"
        assert rows[0][1] == "New Title"

    def test_更新不冲掉人工维护的字段(self, tmp_path):
        """citation_count 是人工数的，added_at 是「什么时候入的库」。"""
        conn = self._seed_v1(tmp_path)
        before = conn.execute(
            "SELECT citation_count, added_at FROM papers").fetchone()
        ingest_arxiv(conn, [_paper("2305.16291v2")])
        after = conn.execute(
            "SELECT citation_count, added_at FROM papers").fetchone()
        assert tuple(after) == tuple(before), (before, after)

    def test_更新合并meta_json而不是重写(self, tmp_path):
        conn = self._seed_v1(tmp_path)
        ingest_arxiv(conn, [_paper("2305.16291v2")])
        meta = json.loads(
            conn.execute("SELECT meta_json FROM papers").fetchone()[0])
        assert meta.get("note") == "人工笔记", "人工补的字段被冲掉了：%s" % meta
        assert meta.get("arxiv_version_seen") == 2, meta

    def test_skip_existing关闭时当新论文插(self, tmp_path):
        conn = self._seed_v1(tmp_path)
        stats = ingest_arxiv(conn, [_paper("2305.16291v2")], skip_existing=False)
        assert stats["papers"] == 1
        assert conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0] == 2

    def test_每天重复拉不会涨行数(self, tmp_path):
        """把「每天跑一次」模拟 5 天，行数必须是 1。"""
        conn = self._seed_v1(tmp_path)
        for day in range(5):
            ingest_arxiv(conn, [_paper("2305.16291v2")])
        assert conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0] == 1


class TestFulltext:
    def test_有全文时用全文切并记chunk_basis(self, tmp_path):
        conn = _conn(tmp_path)
        base = base_arxiv_id(_paper()["arxiv_id"])
        stats = ingest_arxiv(conn, [_paper()],
                             fulltexts={base: "agents body text. " * 60})
        assert stats["chunks"] >= 1
        meta = json.loads(
            conn.execute("SELECT meta_json FROM papers").fetchone()[0])
        assert meta["chunk_basis"] == CHUNK_BASIS_FULLTEXT
        body = conn.execute("SELECT text FROM chunks ORDER BY seq").fetchall()
        assert any("agents body text" in r[0] for r in body)

    def test_无全文时chunk_basis是api(self, tmp_path):
        conn = _conn(tmp_path)
        ingest_arxiv(conn, [_paper()])
        meta = json.loads(
            conn.execute("SELECT meta_json FROM papers").fetchone()[0])
        assert meta["chunk_basis"] == CHUNK_BASIS_API


# ── 检索可见性 ────────────────────────────────────────────────────────────


class TestSearchable:
    def test_新入库论文立刻能被FTS搜到(self, tmp_path):
        """新拉的论文必须当场可检索，否则「每日拉取」对用户等于没做。"""
        from indexer.search import cjk_segment
        conn = _conn(tmp_path)
        ingest_arxiv(conn, [_paper()])
        needle = "reinforcement"
        n = conn.execute(
            "SELECT COUNT(*) FROM chunks_fts WHERE chunks_fts MATCH ?",
            (cjk_segment(needle),)).fetchone()[0]
        assert n >= 1, "新入库的论文搜不到 —— 那是假入库"

    def test_中文也能搜到(self, tmp_path):
        from indexer.search import cjk_segment
        conn = _conn(tmp_path)
        p = _paper()
        p["title"] = "多智能体强化学习"
        p["abstract"] = "大模型智能体在多智能体环境中的强化学习。" * 3
        ingest_arxiv(conn, [p])
        n = conn.execute(
            "SELECT COUNT(*) FROM chunks_fts WHERE chunks_fts MATCH ?",
            (cjk_segment("多智能体"),)).fetchone()[0]
        assert n >= 1, "中文检索不到"


class TestSectionAwareChunking:
    """钉住 `_replace_chunks` 用的是**小节感知**切分，而不是 chunk_text。

    2026-10-02 修的：`db/arxiv_source.py:_replace_chunks` 原本调 `chunk_text`
    （按空行切段落、上限 8192 字符，一块横跨 2~3 个小节），`section` 只能靠
    `_guess_section()` 猜 —— 拿真实全文实测非空率 **0%**。换成
    `chunk_by_section` 后实测 **100%**。另外两条生产链路
    （`indexer/pipeline.py:173`、`db/indexer/incremental.py:174`）早就是对的。

    为什么这值得钉：section 为空时，`?section=` 过滤、前端小节下拉框、
    「这篇论文的某节讲了什么」**全都失效**，而且界面不会报错 ——
    表现为「功能没实现」而不是「坏了」。
    """

    _全文 = (
        "A Study of Agent Coordination\n\n"
        "Abstract\nThis paper studies coordination.\n\n"
        "1 Introduction\n" + "We introduce a new framework. " * 60 + "\n\n"
        "2 Related Work\n" + "Prior work uses centralized critics. " * 60 + "\n\n"
        "3 Method\n" + "Our method combines memory and planning. " * 60 + "\n\n"
        "4 Experiments\n" + "We evaluate on three benchmarks. " * 60 + "\n\n"
        "5 Conclusion\n" + "Coordination matters. " * 60
    )

    def test_全文入库后section非空(self, tmp_path):
        conn = _conn(tmp_path)
        ingest_arxiv(conn, [_paper()], fulltexts={_paper()["arxiv_id"].rsplit("v", 1)[0]: self._全文})
        rows = conn.execute("SELECT section FROM chunks").fetchall()
        assert rows, "一篇都没入库"
        non_empty = [r[0] for r in rows if r[0]]
        # 允许 preamble 那种没有小节标题的块，但主体必须被认出来
        assert len(non_empty) >= len(rows) * 0.6, \
            f"section 非空率只有 {len(non_empty)}/{len(rows)} —— " \
            f"多半是退回 chunk_text 了"

    def test_小节名被认出来(self, tmp_path):
        conn = _conn(tmp_path)
        ingest_arxiv(conn, [_paper()], fulltexts={_paper()["arxiv_id"].rsplit("v", 1)[0]: self._全文})
        secs = {r[0] for r in conn.execute("SELECT section FROM chunks") if r[0]}
        joined = " ".join(secs).lower()
        assert "introduction" in joined or "method" in joined, \
            f"认出来的小节名不对：{sorted(secs)}"

    def test_块数被放大(self, tmp_path):
        """负控：退回 chunk_text 会把 5 个小节压成 1~2 块。

        块数是这个改动最直接的可观测后果 —— 真实全文上实测 6.9 倍。
        """
        conn = _conn(tmp_path)
        ingest_arxiv(conn, [_paper()], fulltexts={_paper()["arxiv_id"].rsplit("v", 1)[0]: self._全文})
        n = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        assert n >= 5, f"只有 {n} 块，5 个小节没被切开"


class TestCategoriesMerge:
    """`categories` 语义是**两份**，抓取不许把其中一份抹掉。

    ## 怎么发现的

    查「4,852 篇打不出分」的构成时，发现 727 篇的 `categories` 是
    **list**（`['cs.LG','cs.RO']` 这种 arXiv 原生学科码）而不是 dict。
    再查它们的顶层键，发现 **35 篇同时带 `tagger_version`**：

        tagger_version='controlled_vocab_v3'  与  categories=['cs.LG','cs.RO']
        在**同一行并存**

    ⇒ tagger 跑过，可它的产出没了。

    ## 病因

    `scripts/papers/tag_papers.py:657` 明确处理过这个形状：

        if isinstance(cats, list):
            # ⚠ arXiv API 抓进来的出版方分类，**绝不能丢**
            cats = {"arxiv": [...]}          ← 包起来，与受控词表**并存**

    而 `_meta_json_for` 原来在 `meta.update({...})` 里**无条件**写：

        "categories": list(paper.get("categories") or []),

    那个 update 在合并循环**之后** ⇒ 把 tagger 写的 dict 整片盖成 list，
    连 tagger 特意保留下来的 `arxiv` 学科码一起丢。
    实测佐证：**全库 `categories.arxiv` 存在 0 篇** —— 一篇都没活下来。

    而本函数 docstring 自己写着「**合并**而不是重写」「冲掉它等于把
    人工的劳动擦干净」⇒ 这是 2026-10-01 那次修复没修干净留下的同一个 bug 面。

    ## 影响是会复发的

    `db/arxiv_source.py:482` `if existing and skip_existing: pid = existing`
    ⇒ 抓取**复用已有行做 UPDATE**，每次都重写 meta_json
    ⇒ 某篇被打上标后，**下次它被抓取轮命中就被再抹一次**。
    ⛔ 所以不修的话，给这批重跑 tagger 是白干。
    """

    _TAGGED = {"arxiv": ["cs.LG", "cs.RO"],
               "task": ["rlhf_finetuning"],
               "method": ["reward_model"]}

    def _existing(self, categories):
        return json.dumps({"categories": categories,
                           "tagger_version": "controlled_vocab_v3",
                           "title_zh": "人工补的中文标题"}, ensure_ascii=False)

    # ── 钉住「不被抹」 ────────────────────────────────────────────────

    def test_已有受控词表不被学科码盖掉(self):
        """回归钉：这就是那 35 篇的现场。"""
        out = json.loads(_meta_json_for(
            _paper(categories=("cs.LG", "cs.RO")), "2305.16291v1", "api",
            self._existing({"task": ["rlhf_finetuning"], "method": ["reward_model"]})))
        assert out["categories"] == {"task": ["rlhf_finetuning"],
                                     "method": ["reward_model"]}, out["categories"]

    def test_tagger真实形状三键全留(self):
        """钉的是 `tag_papers.py:657-682` 真正写出的形状，不是自造的。

        ⚠ 只钉 task/method 不够：原 bug 抹掉的是**整个 dict**，
        连 tagger 特意保留下来的 `arxiv` 学科码一起没。
        """
        out = json.loads(_meta_json_for(
            _paper(categories=("cs.LG", "cs.RO")), "2305.16291v1", "api",
            self._existing(self._TAGGED)))
        assert out["categories"] == self._TAGGED, out["categories"]

    def test_人工补的其它字段仍保住(self):
        """负控的一半：`categories` 是唯一被挪出 update 的键，不是全部。"""
        out = json.loads(_meta_json_for(
            _paper(), "2305.16291v1", "api", self._existing(self._TAGGED)))
        assert out.get("title_zh") == "人工补的中文标题", out

    # ── 钉住「默认行为不变」 ──────────────────────────────────────────

    def test_新论文仍写入原生学科码(self):
        """新论文没有已有值可保，必须照旧落 arXiv 的 list。"""
        out = json.loads(_meta_json_for(_paper(), "2305.16291v1", "api"))
        assert out["categories"] == ["cs.AI", "cs.LG"], out["categories"]

    def test_已有为空对象时才填(self):
        """`{}` 是「没打上」而不是「打上了但是空的」，应当被填上。"""
        out = json.loads(_meta_json_for(
            _paper(), "2305.16291v1", "api", self._existing({})))
        assert out["categories"] == ["cs.AI", "cs.LG"], out["categories"]

    def test_已有的原生list不被换成另一份list(self):
        """已有 list 时也保留：库里 727 篇就是这个形状，不该每晚被刷新。"""
        out = json.loads(_meta_json_for(
            _paper(categories=("cs.RO",)), "2305.16291v1", "api",
            self._existing(["cs.LG", "cs.RO"])))
        assert out["categories"] == ["cs.LG", "cs.RO"], out["categories"]

    # ── 负控：证明「不是干脆不写了」 ─────────────────────────────────

    def test_其它键仍被API刷新(self):
        """⚠ 这条是防作弊的。

        本次修法是把 `categories` **挪出** `meta.update({...})`。
        若有人图省事把整个 update 删掉，上面几条照样全绿 ——
        所以必须另有一条钉住「该刷新的照旧刷新」。
        """
        old = json.dumps({"categories": self._TAGGED,
                          "pulled_via": "旧的来源", "chunk_basis": "旧的basis",
                          "authors": ["旧作者"], "arxiv_version_seen": 1})
        out = json.loads(_meta_json_for(
            _paper(authors=("Alice Zhang", "Bob Li")), "2305.16291v1",
            "api", old))
        assert out["pulled_via"] == "arxiv_api", out
        assert out["chunk_basis"] == "api", out
        assert out["authors"] == ["Alice Zhang", "Bob Li"], out
        # 旧值 1、API 是 v2 ⇒ 必须是 2（**被刷新**，不是被保留）
        assert out["arxiv_version_seen"] == 2, out

    # ── 接缝：走真 ingest，不能只测辅助函数 ──────────────────────────

    def test_重拉同一篇不会抹掉标签(self, tmp_path):
        """上面几条测的是辅助函数；这条走真 `ingest_arxiv`。

        ⚠ 辅助函数对了但写库那一步没走到它，是本项目栽过的形态
        （`--store-dtype` 那个死开关）。
        """
        conn = _conn(tmp_path)
        conn.execute(
            "INSERT INTO papers (id, title, abstract, year, url, source, "
            "citation_count, meta_json) VALUES (?,?,?,?,?,?,?,?)",
            ("2305.16291v1", "T", "a", 2023, "https://arxiv.org/abs/2305.16291v1",
             "arxiv", 1, self._existing(self._TAGGED)))
        conn.commit()

        stats = ingest_arxiv(conn, [_paper("2305.16291v2")])
        assert stats["updated"] == 1, stats
        meta = json.loads(
            conn.execute("SELECT meta_json FROM papers").fetchone()[0])
        assert meta["categories"] == self._TAGGED, \
            "重拉把标签抹了：%s" % meta["categories"]
        assert meta["arxiv_version_seen"] == 2, meta


def test_stale_lookup_does_not_count_or_overwrite_a_concurrent_insert(tmp_path, monkeypatch):
    from db import arxiv_source, connect

    conn = connect(str(tmp_path / "papers.db"))
    paper = _paper()
    ingest_arxiv(conn, [paper], fulltexts={paper["arxiv_id"]: "Published full text."})
    monkeypatch.setattr(arxiv_source, "known_arxiv_ids", lambda _: {})
    result = ingest_arxiv(conn, [{**paper, "title": "Replacement title"}])
    assert result["papers"] == result["updated"] == 0
    assert result["skipped"] == 1
    assert result["added_ids"] == []
    assert result["indexed_content"] == {}
    assert conn.execute("SELECT title FROM papers").fetchone()[0] == paper["title"]
    assert any("Published full text." in row[0] for row in conn.execute("SELECT text FROM chunks"))
    conn.close()
