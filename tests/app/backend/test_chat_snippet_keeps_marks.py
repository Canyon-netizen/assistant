"""来源片段**必须保留**抽取器留下的 C0 标记 —— 那是**诊断**，不是脏东西。

## 为什么要有这一份（2026-10-21）

⚖⚠ 这一份是**反转**来的：最初的版本要求「片段里不许有控制字符」
  （理由是 D14 实测证明那批块剥掉标记后是正常散文）。
⚖⛔ **那个方向是错的**，实测当场翻车：

    ⛔ `tests/app/backend/test_formula_evidence_delivery.py::
        test_numbered_formula_and_control_diagnostic_reach_actual_request_and_history`
       断言 `'q(s)=exp(Q(s)\\x00)/Z\\n(5)' in source['snippet']`
       ⇒ **产品故意把原始标记留在片段里**
       ⇒ 因为「公式被切开 / 原式残缺」这个诊断**就是靠它**做出来的
       （`formula_evidence` 的 `fragmented_marker` 等 issue）。
    ⇒ ⇒ 剥掉标记 = **把诊断信号一起剥掉了**
    ⇒ ⇒ 「界面显示不可见字符」这个诉求 ⇒ **不是**靠剥标记解决的
       （面板腿那边也不是剥，而是**给标签**：`kind=math` ⇒ 界面说「命中在公式区」）。

## 由此得到的本轮口径（三条，别再混）

| 层 | 口径 | 为什么 |
|---|---|---|
| **取数层**（`retrieve()` 的 `text`） | **保留原文**（带标记） | 公式/参数/符号证据用**原文字符偏移**定位（实测 8 条判据会当场变红） |
| **展示层**（来源载荷的 `snippet`） | **保留原文**（带标记） | 「原式残缺」这个诊断靠它（上面那条判据） |
| **判据层**（能不能被引用） | **按剥掉标记后的内容判** | D14 实测：那批块 401/407（98.5%）剥完是**正常散文** ⇒ 不能因为「有标记」就当不可读 |

⇒ ⇒ **「剥标记」只发生在判据层**（`core/chunk_quality.py::strip_extraction_marks`
用在那儿），**不**发生在取数层与展示层。

## 本文件钉住的

① 来源片段**保留**控制字符（诊断不能被剥掉）
② 注入提示词的文本**同样保留**（同一个字段）
③ **库里的原文一个字都没动**
"""
from __future__ import annotations

import sqlite3

import pytest

from db.indexer.paper_schema import init_db
from indexer.search import PaperRetriever

#: 一块带成对抽取标记的正文（形态取自真库实测样本）
MARKED_TEXT = (
    "We set the sparserouting budget to eight experts and report the "
    "sparserouting result on the benchmark.\x00 derivation \x01 "
    "The sparserouting mixture is evaluated over five random seeds."
)


@pytest.fixture()
def marked_library(tmp_path, monkeypatch):
    from app.backend import chat
    db = tmp_path / "marked.db"
    conn = sqlite3.connect(str(db))
    init_db(conn)
    conn.execute("INSERT INTO papers(id,title) VALUES (?,?)",
                 ("target", "Marked fixture"))
    cid = conn.execute(
        "INSERT INTO chunks(paper_id,seq,section,text) VALUES (?,?,?,?)",
        ("target", 0, "3 Method", MARKED_TEXT)).lastrowid
    conn.execute("INSERT INTO chunks_fts(text,chunk_id,paper_id) VALUES (?,?,?)",
                 (MARKED_TEXT, cid, "target"))
    conn.commit()
    conn.close()
    monkeypatch.setattr(chat, "_papers_db_path", lambda: db)
    # ⚠ 没有嵌入后端 ⇒ 向量腿静默退化成纯 FTS（判据不依赖它）
    monkeypatch.setattr(PaperRetriever, "_embed_query", lambda *a, **kw: None)
    return db


def _sources(marked_library):
    from app.backend import chat
    sources, _status = chat.retrieve_sources_detailed(
        "sparserouting", paper_id="target")
    return sources


def test_来源片段_保留控制字符(marked_library):
    """⚠⚠ **本文件的主角**：标记是**诊断**，不许被剥掉。

    ⚖ 「公式被切开 / 原式残缺」这个诊断就是靠它做出来的
      （`formula_evidence` 的 `fragmented_marker` 等 issue）
    ⇒ 剥掉它 = 把诊断信号一起剥掉 ⇒ 用户看到的是一段**看不出哪里坏了**的公式。
    """
    sources = _sources(marked_library)
    assert sources, "一条来源都没召回 ⇒ 后面全白测"
    assert any("\x00" in s["snippet"] for s in sources), (
        "来源片段里的控制标记被剥掉了 ⇒ 公式残缺诊断没了依据"
        "（`test_numbered_formula_and_control_diagnostic_reach_actual_request_"
        "and_history` 钉着同一件事）")


def test_注入提示词的文本_同样保留(marked_library):
    """⚖ `snippet` 是**同一个字段**喂给界面与 RAG 提示词 ⇒ 两边一起保留。"""
    from app.backend import chat
    sources = _sources(marked_library)
    text = chat.build_context_text(sources, scoped=True)
    assert "\x00" in text, "提示词文本里的控制标记被剥掉了 ⇒ 诊断信号丢了"


def test_库里的原文没被动过(marked_library):
    """⚖ 取数层与展示层都**不许**改数据。"""
    conn = sqlite3.connect("file:%s?mode=ro" % marked_library, uri=True)
    try:
        raw = conn.execute("SELECT text FROM chunks WHERE paper_id=?",
                           ("target",)).fetchone()[0]
    finally:
        conn.close()
    assert raw == MARKED_TEXT, "库里的原文被改了 ⇒ 不许改数据层"
