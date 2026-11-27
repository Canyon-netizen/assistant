"""手算合池、向量状态与真实 FTS 池内检索。"""
from contextlib import closing
from pathlib import Path

import pytest

from db import connect
from db.arxiv_source import ingest_arxiv
from indexer.search import PaperRetriever
from recommend.pool import parse_feed
from recommend.recall import dynamic_top_k, lane_ranking, merge_lanes, recall


@pytest.mark.parametrize("n, expected", [(0, 50), (1, 50), (1000, 50),
                                         (1001, 100), (2500, 150), (-1, 50)])
def test_dynamic_top_k(n, expected):
    assert dynamic_top_k(n) == expected


def test_merge_lanes_matches_hand_calculated_rrf_and_guarantees():
    # a、b 都是 1/61 + 1/62；c 是 2/63；f/e/d 分别是 1/61、1/62、1/63。
    # RRF 为 a,b,c,f,e,d；每 lane 保底一篇得到 b,a,f，最后补 c,e,d。
    lanes = {"one": ["b", "a", "c"], "two": ["a", "b", "c"],
             "three": ["f", "e", "d"]}
    assert merge_lanes(lanes, guaranteed_per_lane=0) == ["a", "b", "c", "f", "e", "d"]
    assert merge_lanes(lanes, guaranteed_per_lane=1) == ["b", "a", "f", "c", "e", "d"]
    assert merge_lanes(lanes, guaranteed_per_lane=1, limit=4) == ["b", "a", "f", "c"]
    assert merge_lanes(lanes, guaranteed_per_lane=1, limit=2) == ["b", "a"]
    assert merge_lanes(lanes, limit=0) == []
    assert merge_lanes({}) == []


def test_rrf_ties_use_lane_hit_count_before_id():
    # k=0 时 z 在两条 lane 各排第二，合计 1；a 在一条 lane 排第一也是 1。
    # z 应凭命中 lane 数胜过 a；其他同分项按 id 排。
    lanes = {"one": ["b", "z"], "two": ["c", "z"], "three": ["a"]}
    assert merge_lanes(lanes, guaranteed_per_lane=0, rrf_k=0) == ["z", "a", "b", "c"]


def test_default_limit_truncates_even_when_guarantees_exceed_200():
    lanes = {f"lane{index}": [f"p{index * 8 + rank:03d}" for rank in range(8)]
             for index in range(26)}
    assert merge_lanes(lanes) == [f"p{index:03d}" for index in range(200)]


class _Retriever:
    def __init__(self, responses):
        self.responses = responses
        self.calls = []
        self.semantic_status = None

    def retrieve(self, query, **kwargs):
        self.calls.append((query, kwargs))
        paper_ids, status = self.responses[query]
        self.semantic_status = status
        return [{"paper_id": paper_id} for paper_id in paper_ids]


def _profiles():
    return [{"tag": "RL", "lanes": [{"lane_id": "RL/k1", "query_en": "first"},
                                      {"lane_id": "RL/i1", "query_en": "second"}]}]


def test_lane_ranking_discards_outside_pool_and_duplicate_hits():
    retriever = _Retriever({"query": (["outside", "b", "b", "a"], {"state": "used"})})
    pool_ids = ["a", "b"]
    ranking, state = lane_ranking(retriever, "query", pool_ids, 50)
    assert ranking == ["b", "a"] and state == "used"
    assert retriever.calls == [("query", {"top_k": 50, "paper_scope": pool_ids, "max_per_paper": 1})]
    assert retriever.calls[0][1]["paper_scope"] is pool_ids


def test_recall_no_vectors_is_explicit_and_uses_dynamic_top_k():
    retriever = _Retriever({
        "first": (["outside", "p0", "p0", "p1"], {"state": "no_vectors", "reason": "库里没有向量"}),
        "second": (["p2", "p0"], {"state": "no_vectors", "reason": "库里没有向量"}),
    })
    pool_ids = [f"p{index}" for index in range(1001)]
    result = recall(retriever, _profiles(), pool_ids)
    assert result["top_k"] == 100
    assert result["lanes"] == {"RL/k1": ["p0", "p1"], "RL/i1": ["p2", "p0"]}
    assert result["lane_vector"] == {"RL/k1": "no_vectors", "RL/i1": "no_vectors"}
    assert result["candidates"] == ["p0", "p1", "p2"]
    assert result["vector_leg"] == {"state": "not_run", "lanes_used": 0,
                                     "reason": "no_vectors; 库里没有向量"}
    for query, kwargs in retriever.calls:
        assert kwargs == {"top_k": 100, "paper_scope": pool_ids, "max_per_paper": 1}
        assert kwargs["paper_scope"] is pool_ids


def test_one_used_lane_is_enough_even_when_last_lane_unavailable():
    retriever = _Retriever({"first": (["a"], {"state": "used"}),
                            "second": (["b"], {"state": "unavailable", "reason": "后端不可用"})})
    result = recall(retriever, _profiles(), ["a", "b"])
    assert result["lane_vector"] == {"RL/k1": "used", "RL/i1": "unavailable"}
    assert result["vector_leg"] == {"state": "used", "lanes_used": 1}


def test_failure_reasons_are_captured_per_lane_and_deduplicated():
    retriever = _Retriever({"first": ([], {"state": "no_vectors", "reason": "向量缺失"}),
                            "second": ([], {"state": "unavailable", "reason": "后端不可用"})})
    result = recall(retriever, _profiles(), [])
    assert result["vector_leg"]["state"] == "not_run"
    assert result["vector_leg"]["reason"] == "no_vectors; 向量缺失; unavailable; 后端不可用"
    assert result["candidates"] == []


def test_missing_status_and_no_profiles_are_not_reported_as_used():
    retriever = _Retriever({"first": ([], None), "second": ([], {})})
    result = recall(retriever, _profiles(), [])
    assert result["vector_leg"] == {"state": "not_run", "lanes_used": 0, "reason": "unknown"}
    retriever.calls.clear()
    result = recall(retriever, [], ["a"])
    assert result["vector_leg"]["state"] == "not_run"
    assert result["candidates"] == [] and retriever.calls == []


def test_real_retriever_only_returns_pool_papers_without_embedding(tmp_path, monkeypatch):
    path = tmp_path / "papers.db"
    sample = Path(__file__).with_name("samples") / "atom_sample.xml"
    papers, _ = parse_feed(sample.read_bytes())
    with closing(connect(str(path), ensure_schema=True)) as conn:
        ingest_arxiv(conn, papers, embed=False)
        assert conn.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0] == 0
    # 固定腿配置；向量表为空时，真实检索器应跳过嵌入调用。
    monkeypatch.setenv("PAPER_RETRIEVAL_LEGS", "vector,fts,meta")
    retriever = PaperRetriever(db_path=str(path), ollama_url="http://127.0.0.1:1")
    hits = retriever.retrieve("training", top_k=50, max_per_paper=1)
    assert {hit["paper_id"] for hit in hits} == {paper["arxiv_id"] for paper in papers}
    pool_ids = [papers[0]["arxiv_id"], papers[2]["arxiv_id"]]
    profiles = [{"tag": "test", "lanes": [{"lane_id": "test/k1", "query_en": "training"}]}]
    result = recall(retriever, profiles, pool_ids)
    assert set(result["candidates"]) == set(pool_ids)
    assert result["lane_vector"] == {"test/k1": "no_vectors"}
    assert result["vector_leg"]["state"] == "not_run"
    assert "no_vectors" in result["vector_leg"]["reason"]
