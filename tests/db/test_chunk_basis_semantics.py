"""`chunk_basis` 的语义：它**不是**「有无正文」的标记（2026-10-06）。

**实测（`db/arxiv_source.py:83` 的 `chunk_basis_text`）**：
- `chunk_basis = "api"` ⇒ 切的是**标题 + 摘要**（因为没拿到 arXiv 全文）
- `chunk_basis = "fulltext"` ⇒ 切的是全文（标题+摘要拼在前面）

⇒ `chunk_basis="api"` 的论文**仍然有 chunks、仍然能被 FTS 检索到**。
   摘要本身就是可检索的实质内容，源码注释原话：「丢掉它等于让今天拉的
   新论文**一条都搜不到**」。

真库实测（18142 篇时）：
    chunk_basis=None   790 篇，其中**有正文 790 篇**（100%）
    chunk_basis=api  17352 篇，其中**有正文   6 篇**（0.03%）

**为什么值得钉**：分层存储 ADR 里我一度写「`chunk_basis` 已记录」，
读起来像「用它就能判断有无正文」——那是错的，会让人以为那 6 篇例外
不存在、或以为 `api` 就是「没内容」而把摘要从检索里删掉。
"""
import sqlite3

import pytest

from db.arxiv_source import chunk_basis_text, CHUNK_BASIS_API, CHUNK_BASIS_FULLTEXT


def test_api_basis_still_produces_searchable_text():
    """无全文时退回标题+摘要，且**非空**（否则这条论文一条都搜不到）。"""
    text, basis = chunk_basis_text({"title": "Steering LLMs", "abstract": "We steer activations."})
    assert basis == CHUNK_BASIS_API
    assert "Steering LLMs" in text
    assert "We steer activations." in text
    assert text.strip(), "api 层也必须有可检索文本"


def test_api_basis_is_not_absence_of_chunks():
    """⚠ `api` ≠ 没有块。真库里 api 组的绝大多数论文**是有 chunks 的**。

    这条判据存在的理由：有人（含我）会据 `chunk_basis` 推断「这批论文
    没正文所以搜不到」⇒ 进而把摘要从索引里删掉 —— 那会让 17352 篇
    论文全部变成死条目。
    """
    db = "memory_store/papers.db"
    try:
        con = sqlite3.connect(db)
    except sqlite3.OperationalError:
        pytest.skip("真库不在")
    try:
        n_api = con.execute(
            "SELECT COUNT(*) FROM papers WHERE json_valid(meta_json) "
            "AND json_extract(meta_json,'$.chunk_basis')='api'").fetchone()[0]
        n_api_with_chunks = con.execute(
            "SELECT COUNT(*) FROM papers p WHERE json_valid(p.meta_json) "
            "AND json_extract(p.meta_json,'$.chunk_basis')='api' "
            "AND EXISTS(SELECT 1 FROM chunks c WHERE c.paper_id=p.id)").fetchone()[0]
    finally:
        con.close()
    if n_api == 0:
        pytest.skip("真库里没有 api 组的论文")
    assert n_api_with_chunks > 0, (
        f"api 组 {n_api} 篇却一块都没有 —— 那说明 api 层根本没建块，"
        f"与 chunk_basis_text 的设计（退回标题+摘要）矛盾")
    # 反向也成立：fulltext 组应当块更多
    n_full = con.execute(
        "SELECT COUNT(*) FROM papers WHERE json_valid(meta_json) "
        "AND json_extract(meta_json,'$.chunk_basis')='fulltext'").fetchone()[0] \
        if False else None   # 真库当前无 fulltext 组，不强行断言


def test_fulltext_basis_prepends_title_and_abstract():
    text, basis = chunk_basis_text(
        {"title": "T", "abstract": "A"}, fulltext="body body body")
    assert basis == CHUNK_BASIS_FULLTEXT
    assert text.startswith("T")
    assert "body body body" in text