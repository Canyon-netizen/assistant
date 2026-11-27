"""命中标签：`exact` 必须名副其实 —— 多词拉丁查询要**整串相邻**才算。

## 要治的缺陷（2026-10-04 实测，真实库 837 篇 / 51958 块，只读副本）

`_matched_exactly` 判的是「chunk 命中了精确路**表达式**」，而对拉丁词那个
表达式是**词级 OR**（`"attention" OR "mechanism"`）⇒ 「只含其中一个词」也过
⇒ 标成 `exact`。界面上 `chat.js` 的 `SOURCE_MATCH_LABEL` 写着「精确命中」。

把 chunk 原文抽出来逐条看用户打的那几个词到底在不在（真库实测）：

    查询                  表达式                        标 exact 的命中
    attention mechanism   "attention" OR "mechanism"   4/4 **不含整串**
    dense retrieval       "dense" OR "retrieval"       4/4 **不含整串**
    image segmentation    "image" OR "segmentation"    4/4 **不含整串**
    speech recognition    "speech" OR "recognition"    4 条里 2 条不含
    BM25                  "BM25"                       4/4 含（单词查询）

⇒ `attention mechanism` 那 4 条里，有一条的正文是
「A Controlled Study of Feature-Based Knowledge Distillation Across Student …」
（只含 "attention"、不含 "mechanism"）。**这不是静默放宽，是谎报高精度**，
而这些命中会变成**答案里的引用** —— 用户据此判断「这篇讲了注意力机制」。

## 三条不能省的语义

1. **只收紧 `exact`，放过 `diffuse`**。两者层级不同：
   `relaxed`/`exact` 说的是「**这一条**命中到什么程度」（块级），
   `diffuse` 说的是「**这个查询**有没有区分度」（查询级）。
   两者同时成立时（`graph neural network` 实测 796/837 篇都含），
   若让短语判据先改 `_matched_exactly`，4 条 diffuse 会全掉成 relaxed，
   `chat.js:1619` 那个「该词在库里过于常见」的横幅就不再出现 ——
   而**那才是更可操作的提示**（用户该换个更具体的词）。一次查询只能带一个值。
2. **落进已有的 `relaxed`，不新造枚举值**。`chat.js` 里 `relaxed` 的文案
   **已经**是「宽放命中（只命中部分词）」—— 字面上正是这批命中该有的标签。
   本项目加枚举值的历史成本不小（`chat.js:288` 记着 `overview` /
   `references_section` 曾因漏改渲染分支而直接在中文界面上露出英文）。
3. **不该收紧的三种查询逐位不变**：含汉字（走逐字短语）、去停用词后不足 2 词
   （单词）、无拉丁词。判定复用 `app/backend/library.py::_query_papers`
   用的同一个 `_fts_query_phrase` —— 两处问同一个问题，不各写一份。

## 夹具为什么是 100 块

`_label_noise_limit` 是**纯比例**（7.2%）且**没有 60 的下界**
（与 `_noise_limit` 刻意不同，见它的 docstring）。小库里「命中了 3/3 = 100%」
会被判成 diffuse，于是所有命中都是 diffuse、`exact` 那一档根本走不到 ——
判据会恒绿但什么都没测到。100 块里命中 3 块 = 3% < 7.2% ⇒ 判 discriminating。
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

FILLER = "unrelated filler text about compilers and databases %d"


def _mkdb(tmp_path, name="lib.db", n_filler=97):
    """建一个能走到 `exact` 那一档的小库。"""
    p = tmp_path / name
    conn = sqlite3.connect(str(p))
    conn.executescript("""
        CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT, meta_json TEXT);
        CREATE TABLE chunks (id INTEGER PRIMARY KEY, paper_id TEXT, seq INTEGER,
                            section TEXT, text TEXT, tokens INTEGER);
        CREATE VIRTUAL TABLE chunks_fts USING fts5(
            text, chunk_id UNINDEXED, paper_id UNINDEXED, tokenize='unicode61');
    """)

    def add(pid, text):
        conn.execute("INSERT OR REPLACE INTO papers VALUES (?,?,?)",
                     (pid, "paper " + pid, "{}"))
        cur = conn.execute("INSERT INTO chunks (paper_id,seq,section,text,tokens) "
                           "VALUES (?,?,?,?,?)", (pid, 0, "", text, len(text) // 4))
        # ⚠ 插 chunks_fts 必须过 cjk_segment()：unicode61 中文按**字**索引，
        # 写入侧不分词、查询侧按短语查，不一致会静默命中 0 条。
        from indexer.search import cjk_segment
        conn.execute("INSERT INTO chunks_fts (text,chunk_id,paper_id) VALUES (?,?,?)",
                     (cjk_segment(text), cur.lastrowid, pid))
        return cur.lastrowid

    ids = {
        "phrase": add("p_phrase", "we study the attention mechanism in transformers"),
        "one_word": add("p_one", "feature based knowledge distillation with attention only"),
        "other_word": add("p_other", "a routing mechanism for packet scheduling"),
        "bm25": add("p_bm25", "we compare BM25 against learned sparse retrieval"),
        "zh": add("p_zh", "本文系统研究了图神经网络在交通预测中的应用"),
        # ⚠ 正文里**首字母大写**的术语是常态（摘要/小节标题里都是
        #   "Attention Mechanism" 这种写法）。判据必须两边都归一大小写，
        #   否则用户小写提问、正文大写出现 ⇒ 整条被误降级成 relaxed。
        #   这条是被变异 M4 逼出来的：第一版夹具全是小写文本，
        #   「`_need` 不 `.lower()`」这条变异**整条逃掉**，判据看着有牙其实没牙。
        "caps": add("p_caps", "The Attention Mechanism of large models is unclear"),
    }
    for i in range(n_filler):
        add("f%d" % i, FILLER % i)
    conn.commit()
    conn.close()
    return str(p), ids


@pytest.fixture()
def lib(tmp_path, monkeypatch):
    path, ids = _mkdb(tmp_path)
    from indexer.search import PaperRetriever
    from app.backend import chat as C
    # ⚠ 必须给 **Path**：`_papers_db_path()` 的生产实现返回 Path，
    # `retrieve_sources_detailed` 上来就 `db.exists()`。
    # 夹具给 str ⇒ AttributeError: 'str' object has no attribute 'exists'，
    # 症状看着像产品坏了，其实是夹具与生产契约不符。
    monkeypatch.setattr(C, "_papers_db_path", lambda: Path(path), raising=False)
    return PaperRetriever(path), ids, C


def _by_id(hits, ids):
    out = {}
    for h in hits:
        pid = h.get("paper_id")
        for key, cid in ids.items():
            if h.get("chunk_id") == cid:
                out[key] = h
    return out


class TestExact必须名副其实:
    def test_只含一个词的chunk不得标精确命中(self, lib):
        """缺陷本体：`"attention" OR "mechanism"` 里只中一个词也标 exact。"""
        r, ids, _C = lib
        hits = r.retrieve("attention mechanism", top_k=5)
        got = _by_id(hits, ids)
        assert got, "一条都没召回，判据恒绿"
        assert got["one_word"]["match"] != "exact", \
            "只含 attention、不含 mechanism 的 chunk 被标成 exact：%r" % got["one_word"]["text"]
        assert got["other_word"]["match"] != "exact", \
            "只含 mechanism、不含 attention 的 chunk 被标成 exact：%r" % got["other_word"]["text"]

    def test_整串相邻的chunk仍然标精确命中(self, lib):
        """收紧不许过头：真写了整串的那条必须还是 exact。"""
        r, ids, _C = lib
        hits = r.retrieve("attention mechanism", top_k=5)
        got = _by_id(hits, ids)
        assert got["phrase"]["match"] == "exact", \
            "真写了 attention mechanism 整串的却被降级：%r" % got["phrase"]["text"]
        assert "attention mechanism" in got["phrase"]["text"]

    def test_正文里首字母大写的术语仍然是精确命中(self, lib):
        """文档侧大写、用户小写 —— 不能因此被误降级。

        摘要与小节标题里 "Attention Mechanism" 这种写法是常态。
        """
        r, ids, _C = lib
        hits = r.retrieve("attention mechanism", top_k=8)
        got = _by_id(hits, ids)
        assert got.get("caps"), "大写那条没被召回：%s" % sorted(got)
        assert "Attention Mechanism" in got["caps"]["text"]
        assert got["caps"]["match"] == "exact", \
            "正文写了 'Attention Mechanism' 却被降级：%r" % got["caps"]["text"]

    def test_用户自己打了首字母大写时仍然是精确命中(self, lib):
        """⚠ 方向是**查询侧**大写，不是文档侧。

        判据写的是 `_need not in text.lower()` —— 文档侧**永远**被归一，
        所以「不给 `_need` 做 `.lower()`」这条变异在文档大写时**看不出来**
        （第一版夹具正是这样，变异 M4 整条逃掉，判据看着有牙其实没牙）。

        真正会炸的是**用户自己打了大写**：`Attention Mechanism` 进 FTS
        没问题（unicode61 本身大小写不敏感），但拿它去做**子串比对**时
        `"Attention Mechanism" in "...attention mechanism..."` 恒为 False
        ⇒ 精确命中被无端打成 relaxed ⇒ 又一处谎报，方向还与本次相反。
        中文用户打英文术语、用户从论文里复制术语，都是这个形态。
        """
        r, ids, _C = lib
        hits = r.retrieve("Attention Mechanism", top_k=8)
        got = _by_id(hits, ids)
        assert got.get("phrase"), "小写那条没被召回：%s" % sorted(got)
        assert got["phrase"]["match"] == "exact", \
            "用户打了 'Attention Mechanism'、正文小写，却被降级：%r" % got["phrase"]["text"]
        assert got.get("caps", {}).get("match") == "exact", \
            "两边都大写的那条被降级了：%r" % got.get("caps", {}).get("text")

    def test_判据确实有判别力而不是一刀切(self, lib):
        """同一批命中里必须同时存在 exact 与非 exact ——
        「全部降级」和「完全不降级」同样是不合格的实现。"""
        r, _ids, _C = lib
        hits = r.retrieve("attention mechanism", top_k=5)
        labels = {h.get("match") for h in hits}
        assert "exact" in labels, "真精确的那条被误伤了：%s" % labels
        assert labels - {"exact"}, "一刀切全降级，没有判别力：%s" % labels


class Test不该被收紧的三类查询:
    def test_单词查询仍然标精确命中(self, lib):
        """`BM25` 拼短语等于把自己改成空串；它本来就是最紧的形态。"""
        r, ids, _C = lib
        hits = r.retrieve("BM25", top_k=5)
        got = _by_id(hits, ids)
        assert got["bm25"]["match"] == "exact", got["bm25"]["match"]

    def test_中文逐字短语仍然标精确命中(self, lib):
        r, ids, _C = lib
        hits = r.retrieve("图神经网络", top_k=5)
        got = _by_id(hits, ids)
        assert got["zh"]["match"] == "exact", \
            "中文逐字短语被拉丁那套判据误伤：%r" % got["zh"]["text"]

    def test_停用词查询不会把整串拆散(self, lib):
        """`the` / `of` 不该让短语少词，否则真实短语打不中。"""
        r, ids, _C = lib
        hits = r.retrieve("the attention mechanism", top_k=5)
        got = _by_id(hits, ids)
        assert got["phrase"]["match"] == "exact", got["phrase"]["match"]


class Test无区分度的标签不许被顶掉:
    def test_命中面过大的查询仍然是diffuse而不是relaxed(self, lib):
        """⚠ 这条是本改动最容易踩坏的地方。

        `diffuse` 说的是**查询**没有区分度，`relaxed` 说的是**这一条**
        命中到什么程度。两者同时成立时一次查询只能带一个值，
        必须挑**用户更能据以行动**的那个 —— 是 `diffuse`
        （`chat.js:1619` 的「该词在库里过于常见」横幅告诉用户换个词）。

        所以短语判据只能作用在 `exact` 那一档。
        """
        path = str(Path(lib[0].db_path))
        r, _ids, _C = lib
        # 把 97 块填充改成大半含同一个词 ⇒ 该查询命中面远超 7.2% ⇒ diffuse
        conn = sqlite3.connect(path)
        from indexer.search import cjk_segment
        for i in range(60):
            conn.execute("INSERT INTO chunks (paper_id,seq,section,text,tokens) "
                         "VALUES (?,?,?,?,?)",
                         ("f%d" % i, 1, "", "graph based survey number %d" % i, 8))
            cur = conn.execute("SELECT id FROM chunks WHERE paper_id=? AND seq=1",
                               ("f%d" % i,)).fetchone()
            conn.execute("INSERT INTO chunks_fts (text,chunk_id,paper_id) "
                         "VALUES (?,?,?)",
                         (cjk_segment("graph based survey number %d" % i),
                          cur[0], "f%d" % i))
        conn.commit()
        conn.close()

        hits = r.retrieve("graph based survey", top_k=5)
        assert hits, "一条都没召回"
        labels = {h.get("match") for h in hits}
        assert labels == {"diffuse"}, \
            "命中面 %d/%d 远超 7.2%% 阈值，却标成了 %s —— " \
            "「该词在库里过于常见」这个可操作提示被顶掉了" % (
                sum(1 for h in hits if h.get("match") == "diffuse"), len(hits), labels)


class Test与面板同源且零额外查询:
    def test_两处用的是同一个判定函数(self):
        """各自写一份判定就是双份漂移源。"""
        import indexer.search as S
        from app.backend import library as L
        assert L._fts_query_phrase is S._fts_query_phrase, \
            "面板那条路换了一个短语判定函数 ⇒ 两处口径会悄悄分家"

    def test_判据用的是hydrate已经带出来的正文(self):
        """这道判据如果每次再查一次库，就是把一个标签变成一次 I/O。"""
        import inspect
        import indexer.search as S
        src = inspect.getsource(S.PaperRetriever.retrieve)
        assert '_need not in (r.get("text") or "")' in src, \
            "标签循环没用 r['text'] —— 要么多查一次库，要么判据被挪走了"
        assert "SELECT c.id, c.paper_id, c.text" in inspect.getsource(S.PaperRetriever._hydrate), \
            "_hydrate 不再带出正文 ⇒ 那道判据要么空转要么要额外查询"


class Test端到端到引用载荷:
    def test_retrieve_sources的match也守住了(self, lib):
        """判据不能只停在 indexer 层 —— 界面读的是 `retrieve_sources` 的载荷。"""
        _r, _ids, C = lib
        out = C.retrieve_sources_detailed("attention mechanism")[0]
        assert out, "一条都没返回"
        for s in out:
            assert s.get("match") != "exact" or "attention mechanism" in (
                    s.get("snippet") or "").lower(), \
                "标成 exact 的引用里没有整串：%r" % (s.get("snippet") or "")[:60]
