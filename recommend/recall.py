"""池内逐 lane 召回与 D 的保底加跨 lane RRF 合池。"""
from __future__ import annotations


def dynamic_top_k(n) -> int:
    return 50 if n <= 0 else 50 * ((n - 1) // 1000 + 1)


def lane_ranking(retriever, query, pool_ids, top_k) -> tuple[list[str], str | None]:
    hits = retriever.retrieve(query, top_k=top_k, paper_scope=pool_ids, max_per_paper=1)
    allowed = set(pool_ids)
    paper_ids = list(dict.fromkeys(hit["paper_id"] for hit in hits
                                   if hit.get("paper_id") in allowed))
    return paper_ids, (retriever.semantic_status or {}).get("state")


def _rrf_order(item) -> tuple:
    paper_id, values = item
    score, hits = values
    return -score, -hits, paper_id


def merge_lanes(lanes, *, guaranteed_per_lane=8, limit=200, rrf_k=60) -> list[str]:
    """lanes 为按 lane 顺序保存的 {lane_id: [paper_id, ...]}。"""
    # 8 来自 D 的 <1000 篇档 round(30 × 0.25)；总数 200 是 A 的设计上限，
    # D 原来在合池后还靠 rerank 筛选。这里先保底、再全局排序、最后截断。
    guaranteed = []
    scores = {}
    for paper_ids in lanes.values():
        guaranteed.extend(paper_ids[:max(0, guaranteed_per_lane)])
        for rank, paper_id in enumerate(paper_ids, start=1):
            score, hits = scores.get(paper_id, (0.0, 0))
            scores[paper_id] = (score + 1.0 / (rrf_k + rank), hits + 1)
    ranked = [paper_id for paper_id, values in sorted(scores.items(), key=_rrf_order)]
    return list(dict.fromkeys(guaranteed + ranked))[:max(0, limit)]


def recall(retriever, profiles, pool_ids) -> dict:
    top_k = dynamic_top_k(len(pool_ids))
    lanes = {}
    lane_vector = {}
    reasons = []
    for profile in profiles:
        for lane in profile["lanes"]:
            lane_id = lane["lane_id"]
            ranking, vector_state = lane_ranking(retriever, lane["query_en"], pool_ids, top_k)
            lanes[lane_id] = ranking
            lane_vector[lane_id] = vector_state
            if vector_state != "used":
                reasons.append(vector_state or "unknown")
                reason = (retriever.semantic_status or {}).get("reason")
                if reason:
                    reasons.append(reason)
    lanes_used = sum(state == "used" for state in lane_vector.values())
    vector_leg = {"state": "used" if lanes_used else "not_run", "lanes_used": lanes_used}
    if not lanes_used:
        vector_leg["reason"] = "; ".join(dict.fromkeys(reasons)) or "没有可运行的 lane"
    return {"top_k": top_k, "lanes": lanes, "lane_vector": lane_vector,
            "vector_leg": vector_leg, "candidates": merge_lanes(lanes)}
