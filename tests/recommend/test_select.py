"""D 的优先精读、方向轮转、分层速览和结转。"""
import copy

from recommend.select import (
    CARRYOVER_DAYS, build_scored, next_carryover, round_robin_select, select,
    select_deep_with_carryover, select_quick_skim,
)


def _paper(paper_id, score, tag="a", **extra):
    return {"id": paper_id, "title": paper_id, "llm_score": score,
            "llm_tags": ["query:" + tag], "matched_query_tag": "query:" + tag, **extra}


def test_twelve_priority_papers_all_enter_deep_beyond_cap():
    scored = [_paper(f"priority{index:02}", 9.1) for index in range(12)]
    scored += [_paper(f"regular{index:02}", 8.5) for index in range(20)]
    scored += [_paper(f"mid{index:02}", 7.5) for index in range(10)]
    scored += [_paper(f"low{index:02}", 6.5) for index in range(10)]
    original = copy.deepcopy(scored)
    result = select(scored, carryover=[], seen_ids=set(), tag_count=5)
    assert result["stats"]["deep_cap"] == 10
    assert len(result["deep_dive"]) == 12
    assert all(paper["llm_score"] >= 9 for paper in result["deep_dive"])
    assert [paper["quick_tier"] for paper in result["quick_skim"]] == ["8plus", "7", "6"] * 5
    assert len(result["carryover_out"]) == 15
    assert all(paper["llm_score"] >= 8 and paper["carry_days"] == 1 for paper in result["carryover_out"])
    recommended = {paper["id"] for paper in result["deep_dive"] + result["quick_skim"]}
    assert all(paper["id"] not in recommended for paper in result["carryover_out"])
    assert scored == original


def test_standard_cap_and_round_robin_order():
    papers = [_paper("a1", 8.9, "a"), _paper("a2", 8.8, "a"),
              _paper("b1", 8.7, "b"), _paper("b2", 8.6, "b")]
    assert [paper["id"] for paper in round_robin_select(papers, 4)] == ["a1", "b1", "a2", "b2"]
    result = select([_paper(str(index), 8.5) for index in range(30)], carryover=[], seen_ids=set(), tag_count=2)
    assert len(result["deep_dive"]) == 7
    assert len(result["quick_skim"]) == 12


def test_regular_carryover_occupies_half_when_fresh_supply_is_sufficient():
    fresh = [_paper(f"n{index}", 8.2, _source="new") for index in range(10)]
    carried = [_paper(f"c{index}", 8.8, _source="carryover", carry_days=2) for index in range(10)]
    selected = select_deep_with_carryover(fresh + carried, cap=10, carryover_ratio=0.5)
    assert len(selected) == 10
    assert sum(paper["_source"] == "carryover" for paper in selected) == 5


def test_d_allows_carryover_to_fill_when_fresh_supply_is_insufficient():
    carried = [_paper(f"c{index}", 8.8, _source="carryover") for index in range(10)]
    assert len(select_deep_with_carryover(carried, cap=10, carryover_ratio=0.5)) == 10


def test_seen_ids_removed_fresh_overwrites_carryover_and_expiration():
    fresh = [_paper("seen", 10), _paper("same", 8.7)]
    carried = [_paper("seen", 9.5, carry_days=2), _paper("same", 8.1, carry_days=3),
               _paper("carry", 8.6, carry_days=2)]
    result = select(fresh, carryover=carried, seen_ids={"seen"}, tag_count=1)
    selected = result["deep_dive"] + result["quick_skim"]
    assert {paper["id"] for paper in selected} == {"same", "carry"}
    assert next(paper for paper in selected if paper["id"] == "same")["llm_score"] == 8.7
    assert all("_source" not in paper and "carry_days" not in paper for paper in selected)
    advanced = next_carryover([_paper("a", 8, carry_days=4), _paper("b", 8, carry_days=5)], 1)
    assert [(paper["id"], paper["carry_days"]) for paper in advanced] == [("a", CARRYOVER_DAYS)]
    assert next_carryover(advanced, 1) == []


def test_quick_uniform_and_low_bias_layers():
    papers = [_paper(f"high{index}", 8.5) for index in range(20)]
    papers += [_paper(f"mid{index}", 7.5) for index in range(20)]
    papers += [_paper(f"low{index}", 6.5) for index in range(20)]
    uniform = select_quick_skim(papers, 15, "uniform")
    assert [paper["quick_tier"] for paper in uniform] == ["8plus", "7", "6"] * 5
    low = select_quick_skim(papers, 10, "low_bias")
    assert sum(paper["quick_tier"] == "6" for paper in low) == 7


def test_build_scored_only_uses_successful_ids_and_matched_tag():
    papers = [{"id": "a", "title": "A"}, {"id": "b", "title": "B"}]
    scores = {"a": {"score": 8, "evidence_en": "method", "evidence_cn": "方法",
                     "tldr_en": "summary", "tldr_cn": "摘要", "matched_query_tag": "query:RL",
                     "matched_requirement_id": "req-1", "matched_query_text": "RL", "tags": ["ignored"]}}
    result = build_scored(papers, scores)
    assert len(result) == 1
    assert result[0]["llm_tags"] == ["query:RL"]
    assert result[0]["llm_evidence"] == "方法" and result[0]["llm_tldr"] == "摘要"
    assert result[0]["matched_requirement_id"] == "req-1"
