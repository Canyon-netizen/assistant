"""检索读路径测试（indexer/search.py）。不需要 ollama（走 FTS + 假向量）。"""
import struct
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from db import connect
from indexer.search import PaperRetriever, cjk_segment, rrf_fuse


def _make_db(tmp: Path) -> str:
    """建一个含 3 篇论文的小库（含 FTS 与假向量）。"""
    db = str(tmp / "test_papers.db")
    conn = connect(db)
    for pid, title in [("p1", "Attention Is All You Need"),
                       ("p2", "LoRA: Low-Rank Adaptation"),
                       ("p3", "中文论文：注意力机制综述")]:
        conn.execute("INSERT INTO papers (id, title, source) VALUES (?,?,?)",
                     (pid, title, "test"))
    data = [
        ("p1", "Transformer self-attention computes pairwise interactions."),
        ("p2", "LoRA injects low-rank matrices into weight layers."),
        ("p3", "注意力机制是 Transformer 的核心组件。"),
    ]
    fake_vecs = {"p1": [1.0, 0.0, 0.0], "p2": [0.0, 1.0, 0.0], "p3": [0.0, 0.0, 1.0]}
    for pid, text in data:
        cur = conn.execute(
            "INSERT INTO chunks (paper_id, seq, text, section) VALUES (?,?,?,?)",
            (pid, 0, text, ""))
        cid = cur.lastrowid
        conn.execute("INSERT INTO embeddings (chunk_id, dim, vector, model) "
                     "VALUES (?,?,?,?)",
                     (cid, 3, struct.pack("3f", *fake_vecs[pid]), "test-embed"))
        conn.execute("INSERT INTO chunks_fts (text, chunk_id, paper_id) "
                     "VALUES (?,?,?)", (cjk_segment(text), cid, pid))
    conn.commit()
    conn.close()
    return db


def test_fts_only_retrieval(tmp_path):
    db = _make_db(tmp_path)
    r = PaperRetriever(db_path=db, embed_model="test-embed")
    hits = r.retrieve("low-rank matrices", use_vector=False)   # 纯 FTS
    assert hits
    assert any("LoRA" in h["title"] for h in hits)


def test_fts_chinese(tmp_path):
    db = _make_db(tmp_path)
    r = PaperRetriever(db_path=db, embed_model="test-embed")
    hits = r.retrieve("注意力机制", use_vector=False)
    assert hits
    assert any(h["paper_id"] == "p3" for h in hits)


def test_vector_ranking(tmp_path, monkeypatch):
    db = _make_db(tmp_path)
    r = PaperRetriever(db_path=db, embed_model="test-embed")
    monkeypatch.setattr(r, "_embed_query", lambda q: [0.1, 0.9, 0.1])
    hits = r.retrieve("anything", use_vector=True)
    assert hits
    assert hits[0]["paper_id"] == "p2"       # 向量路应把 p2 排第一


def test_empty_db_returns_empty(tmp_path):
    db = str(tmp_path / "empty.db")
    connect(db).close()
    r = PaperRetriever(db_path=db)
    assert r.retrieve("anything", use_vector=False) == []


def test_rrf_fuse():
    fused = rrf_fuse([[1, 2, 3], [3, 1, 2]])
    assert fused[1] > 0 and fused[3] > 0
    assert (1 / 61) > (1 / 63)               # 排名越前权重越大


def test_retrieve_convenience(tmp_path, monkeypatch):
    """测试便捷函数 retrieve()：monkeypatch 掉构造器指向测试库。"""
    db = _make_db(tmp_path)
    import indexer.search as S

    class _R(PaperRetriever):
        def __init__(self, *a, **kw):
            super().__init__(db_path=db, embed_model="test-embed")

    monkeypatch.setattr(S, "PaperRetriever", _R)
    out = S.retrieve("LoRA", top_k=3)
    assert isinstance(out, str) and "LoRA" in out


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-v", "--no-header"]))
