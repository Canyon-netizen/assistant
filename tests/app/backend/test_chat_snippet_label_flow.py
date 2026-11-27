"""来源片段里**不许有图内标签流** —— 用户看得见的那条契约（2026-10-22 · D48）。

## 为什么要有这一份

⚖ 目标要求「检索返回的必须是**能直接读下去、能直接引用的正文段落**」。
⚖ 而 PDF 抽取时**图里的文字**也会进正文层（markdown 里是 `>` 开头）：

    > 0.0
    > 0.2
    > 0.4
    > Eval Success Rate

⚖ 那是**坐标轴刻度**和**图例** ⇒ 用户拿到的是「`0.0 0.2 0.4`」这种
**读不下去、更不能引**的东西。
⚖⚠ 实测（真库 chunk 60087）它在两条内容查询里**都排第 1**
⇒ ⇒ 它不是「少数边角」，它会**占住第一席位**。

## 三层的口径（与 `test_chat_snippet_keeps_marks.py` 互补，不重叠）

| 层 | 口径 | 为什么 |
|---|---|---|
| **取数层**（`retrieve()` 的 `text`） | **保留原文** | 公式/参数证据用**原文字符偏移**定位 |
| **展示层**（`snippet`） | ⚠ **剥掉图内标签流**，但**保留 C0 标记** | 标签流读不得；C0 标记是**诊断信号** |
| **判据层** | 按剥掉标记后的内容判 | D14 实测：那批块 98.5% 剥完是正常散文 |

⚖⚠ **两件要分开**：
  · **图内标签流**（可见的行）⇒ **剥掉**（读不得）
  · **C0 抽取标记**（不可见的字符）⇒ **保留**（`formula_evidence` 的诊断靠它）
⇒ ⇒ 这两条由 `core/chunk_quality.py::is_label_line` **构造上**分开：
**带 C0 标记的行永远不算标签行**。

## ⚠⚠ 本文件改过两次夹具 —— 两次都是「判据红而产品是对的」

⚖ **第一次**（2026-10-22 收尾时才发现）：夹具与断言**各写了一份字面量**
   （夹具写 `"Fig. 2:"`，断言写 `"Figure 2:"`；夹具写 `"> x9"`，断言写 `"> x1"`）
   ⇒ ⇒ 改夹具时忘了改断言 ⇒ ⇒ 判据红，**产品其实是对的**。
   ⇒ ✅ 改成**夹具与断言共用同一份常量** ⇒ 这类漂移在结构上不可能再发生。

⚖ **第二次**（变异台 M5 打倒它时才发现）：重构夹具时把**图注的 `> ` 前缀弄丢了**
   ⇒ ⇒ 图注变成**普通行** ⇒ ⇒ 判据「图注还在」就**分不出**
   「图注在 `>` 游程里」与「图注在 `>` 游程外」这两种形态
   ⇒ ⇒ **端到端那一层等于没测真库里最难的那一种**。
   ⇒ ✅ 改成**两种形态都进夹具**（形态 A 取自真库 chunk 56853，
     形态 B 取自真库 chunk 60087）⇒ ⇒ 分不出就红。
"""
from __future__ import annotations

import sqlite3

import pytest

from db.indexer.paper_schema import init_db
from indexer.search import PaperRetriever

#: 图注散文本体（**可读可引**）—— 形态取自真库 chunk **56853**
#:
#: ⚖⚠ **为什么夹具与断言共用常量**（2026-10-22 实测踩到）：
#: 各写一份字面量 ⇒ ⇒ 改夹具时忘了改断言 ⇒ ⇒ 判据红而**产品是对的**
#: ⇒ ⇒ 共用常量 ⇒ ⇒ 这类漂移在结构上**不可能再发生**。
CAPTION_TEXT = (
    "Fig. 2: Here we show how the steering vector can be injected into a "
    "transformer-based language model. The steering vector is applied at "
    "every decoding step to shift the hidden states."
)

#: 图里的元素标签（**读不得、更不能引**）
LABEL_LINES = ("> (a)", "> (c)", "> (b)", "> (d)")

#: **形态 A**（真库 chunk **56853**）：图注**就在**那堆 `>` 行里面
#: ⇒ ⇒ 规则若「整段删」就会把图注一起删掉 ⇒ ⇒ 这才是**难的那一种**
CAPTION_IN_QUOTE = "> " + CAPTION_TEXT
LABEL_AND_CAPTION = "\n".join(LABEL_LINES + (CAPTION_IN_QUOTE,))

#: **形态 B**（真库 chunk **60087**）：标签流之后，图注是**普通行**
CAPTION_PLAIN = CAPTION_TEXT
LABEL_THEN_PLAIN_CAPTION = "\n".join(LABEL_LINES + ("", CAPTION_PLAIN))

#: **整块**都是图内标签 ⇒ 剥完什么都不剩 ⇒ 不可读不可引 ⇒ 不该端给用户
PURE_LABEL_FLOW = "> x9\n> y9\n> z9\n> w9\n> v9\n> u9\n> t9\n> s9"

#: 夹具里那三块，按 `seq` 排
CHUNKS = (LABEL_AND_CAPTION, LABEL_THEN_PLAIN_CAPTION, PURE_LABEL_FLOW)


@pytest.fixture()
def label_library(tmp_path, monkeypatch):
    from app.backend import chat
    db = tmp_path / "label.db"
    conn = sqlite3.connect(str(db))
    init_db(conn)
    conn.execute("INSERT INTO papers(id,title) VALUES (?,?)",
                 ("target", "Label flow fixture"))
    ids = []
    for seq, text in enumerate(CHUNKS):
        cid = conn.execute(
            "INSERT INTO chunks(paper_id,seq,section,text) VALUES (?,?,?,?)",
            ("target", seq, "1 Introduction", text)).lastrowid
        conn.execute(
            "INSERT INTO chunks_fts(text,chunk_id,paper_id) VALUES (?,?,?)",
            (text, cid, "target"))
        ids.append(cid)
    conn.commit()
    conn.close()
    monkeypatch.setattr(chat, "_papers_db_path", lambda: db)
    # ⚠ 没有嵌入后端 ⇒ 向量腿静默退化成纯 FTS（判据不依赖它）
    monkeypatch.setattr(PaperRetriever, "_embed_query", lambda *a, **kw: None)
    return db, ids


def _sources(label_library, query):
    from app.backend import chat
    sources, _status = chat.retrieve_sources_detailed(query, paper_id="target")
    return sources


def test_来源片段里没有图内标签流(label_library):
    """⚖ **主角**：端到端 —— 走真检索 ⇒ 返回的片段**读得下去**。

    ⚖ 这条判据验的是**用户拿到的东西**，不是某个内部函数。
    """
    from core.chunk_quality import has_label_flow
    sources = _sources(label_library, "steering")
    assert sources, "一条来源都没召回 ⇒ 后面全白测"
    for s in sources:
        assert not has_label_flow(s.get("snippet") or ""), (
            "来源片段里还有图内标签流 ⇒ 用户拿到的是读不下去的东西：\n%r"
            % (s.get("snippet") or ""))


def test_两种形态的图注都还在片段里(label_library):
    """⚖⚠ **反向那一半**：剥的**只是标签**，图注（可读可引的散文）**必须留着**。

    ⚖ 没有这一条，判据会退化成「把整段图都删掉」⇒ ⇒ 那是**扔好内容**。

    ⚖⚠ **两种形态都要在**（真库 chunk 56853 / 60087）：
      · **形态 A**：图注**就在**那堆 `>` 行里面 ⇒ 规则若「整段删」就会连图注一起没；
      · **形态 B**：图注是标签流之后的**普通行**。
    ⇒ ⇒ 只测一种 ⇒ ⇒ 判据就**分不出**「图注在游程里」与「图注在游程外」
    ⇒ ⇒ 而那正是真库里两种都有、且**形态 A 更难**的原因。
    """
    sources = _sources(label_library, "steering")
    带图注 = [s for s in sources if CAPTION_TEXT in (s.get("snippet") or "")]
    assert len(带图注) >= 2, (
        "两种形态的图注没有都保住（形态 A：图注在 `>` 游程里 / 形态 B：普通行）：\n%r"
        % [s.get("snippet") for s in sources])
    for s in 带图注:
        assert LABEL_LINES[0] not in (s.get("snippet") or ""), (
            "标签行还留在片段里 ⇒ 用户拿到的是读不下去的东西：\n%r"
            % (s.get("snippet") or ""))


def test_剥空的那段不端给用户(label_library):
    """⚖ 整块都是图内标签 ⇒ 剥完没剩什么 ⇒ **不可读不可引** ⇒ 不给。

    ⚖ 全库实测：这样的块**只有 2 块** ⇒ ⇒ 极少触发，
    但它必须**明确**：给一段空片段比不给更糟。

    ⚠⚠ **先证明「它本来会被检索到」** ——
    否则「没端给用户」是**空判**（东西根本没出现过，判据当然绿）。
    """
    db, ids = label_library
    r = PaperRetriever(db_path=str(db), embed_model="bge-m3")
    hits = r.retrieve("x9", top_k=5, paper_scope="target")
    assert any(h.get("chunk_id") == ids[2] for h in hits), (
        "检索层根本没召回那块 ⇒ 「没端给用户」是**空判** ⇒ 判据没有牙齿")
    sources = _sources(label_library, "x9")
    assert all(s.get("chunk_id") != ids[2] for s in sources), (
        "剥空的那段仍然端给了用户 ⇒ 用户看到的是空片段：\n%r" % sources)


def test_取数层保留原文(label_library):
    """⚖ **取数层**不许被剥 —— 公式/参数证据要用**原文字符偏移**定位。

    ⚖ 与 `test_chat_snippet_keeps_marks.py` 同一层口径：
    **改的是展示层，不是取数层**。
    ⚖⚠ 这里断言的是**逐字节相等**（而不是「含有某个子串」）
    ⇒ ⇒ 「剥了没剥」这件事没有解释空间。
    """
    db, ids = label_library
    r = PaperRetriever(db_path=str(db), embed_model="bge-m3")
    hits = r.retrieve("steering", top_k=5, paper_scope="target")
    assert hits, "检索层一条都没召回"
    for 原文 in (LABEL_AND_CAPTION, LABEL_THEN_PLAIN_CAPTION):
        assert any(h.get("text") == 原文 for h in hits), (
            "取数层的原文被剥了 ⇒ 字符偏移会错位 ⇒ 公式证据会指错地方：\n%r"
            % [h.get("text") for h in hits])


def test_库里的原文没被动过(label_library):
    """⚖ **数据层一个字都不许改**（与同目录那份判据同一件事）。

    ⚠⚠ **必须先跑一遍产品路径**（2026-10-22 实测补的）——
    原版这条判据**只读库、不跑产品** ⇒ ⇒ 库里当然没人改过 ⇒ ⇒ **恒绿**
    ⇒ ⇒ 它证明不了「产品不会写回库」。
    ⇒ ⇒ 现在先让产品跑一遍（`retrieve_sources_detailed`），
    再检查原文**逐字节**未变。
    """
    db, ids = label_library
    _sources(label_library, "steering")          # ⚠ 先跑产品路径
    conn = sqlite3.connect("file:%s?mode=ro" % db, uri=True)
    try:
        raw = conn.execute("SELECT text FROM chunks WHERE paper_id=? ORDER BY seq",
                           ("target",)).fetchall()
    finally:
        conn.close()
    assert [r[0] for r in raw] == list(CHUNKS), (
        "库里的原文被改了 ⇒ 不许改数据层")
