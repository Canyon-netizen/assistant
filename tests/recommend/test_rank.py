"""D 需求表、提示原文、重试拆批和并发。"""
import json
import re

import pytest

from reading.llm import BudgetExceeded, Caller
from reading.prompts import SAFETY_NOTE
from recommend import rank
from recommend.profiles import load_d_profiles
from tests.recommend.fakes import StreamClient, rank_item, rank_reply


def _caller(tmp_path, client, budget=100000):
    return Caller(client, tmp_path / "state.db", "rank-test", budget_tokens=budget)


def _papers(*ids):
    return [{"id": paper_id, "title": "Paper " + paper_id, "abstract": "method " * 300} for paper_id in ids]


def test_requirements_match_d_numbering_tags_and_composite_text():
    profiles = load_d_profiles()
    requirements = rank.build_requirements(profiles)
    assert len(requirements) == 31
    # 以下期望逐项按 D build_user_requirements 和 composite 的公式计算，不导入参考文件。
    expected = []
    seen = set()
    for profile in profiles:
        for lane in profile["lanes"]:
            text = lane["requirement"].strip()
            if text.lower() in seen:
                continue
            seen.add(text.lower())
            slug = re.sub(r"[^a-z0-9]+", "-", profile["tag"].strip().lower()).strip("-")
            expected.append({"id": f"req-{len(expected) + 1}", "query": text,
                             "tag": f"query:{slug or f'q{len(expected) + 1}'}", "kind": "direct",
                             "direction": profile["tag"],
                             "description_en": f"Find papers relevant to this user requirement: {text}"})
    for profile in profiles:
        clauses = []
        for lane in profile["lanes"]:
            text = (lane["d"].get("query") or lane["d"].get("keyword") or "").strip()
            if text and text.lower() not in {clause.lower() for clause in clauses}:
                clauses.append(text)
        slug = re.sub(r"[^a-z0-9]+", "-", profile["tag"].strip().lower()).strip("-")
        focus = profile["description"]
        expected.append({"id": f"req-composite-{slug}",
                         "query": f"Papers central to {focus}, especially work that connects or combines: {'; '.join(clauses[:10])}.",
                         "tag": f"query:{slug}:composite", "kind": "composite", "direction": profile["tag"],
                         "description_en": f"Find papers central to the combined {focus} theme. "
                         f"Consider these signals together: {'; '.join(clauses[:8])}"})
    assert requirements == expected
    assert [item["id"] for item in requirements[:26]] == [f"req-{index}" for index in range(1, 27)]
    for requirement in expected:
        assert rank.direction_of(requirement["tag"], profiles) == requirement["direction"]
    assert {item["tag"] for item in requirements[:26]} == {
        "query:rl", "query:mas", "query:game-ai", "query:self-distillation", "query:intervention"}
    assert rank.direction_of("query:self-distillation:composite", profiles) == "self distillation"
    assert rank.direction_of("query:game-ai:composite", profiles) == "game ai"
    assert rank.direction_of("unknown", profiles) is None


def test_case_insensitive_requirement_deduplication():
    profiles = [{"tag": "x", "description": "X", "lanes": [
        {"requirement": "One", "d": {"query": "One"}}, {"requirement": "one", "d": {"query": "one"}}]}]
    assert len(rank.build_requirements(profiles)) == 1


def test_chinese_direction_maps_numbered_fallback_and_composite_tags():
    profiles = [{"tag": "RL", "lanes": [{"requirement": "Learning", "d": {"query": "Learning"}}]},
                {"tag": "中文方向", "lanes": [
                    {"requirement": "First", "d": {"query": "First"}},
                    {"requirement": "Second", "d": {"query": "Second"}}]}]
    requirements = rank.build_requirements(profiles)
    assert [item["tag"] for item in requirements] == ["query:rl", "query:q2", "query:q3", "query:profile-2:composite"]
    assert [item["direction"] for item in requirements] == ["RL", "中文方向", "中文方向", "中文方向"]
    for tag in ("query:q2", "query:q3", "query:profile-2:composite"):
        assert rank.direction_of(tag, profiles) == "中文方向"
    assert rank.direction_of("query:q1", profiles) is None


def test_prompt_original_rubric_repetition_and_safety(tmp_path):
    client = StreamClient()
    result = rank.score(_caller(tmp_path, client), load_d_profiles(), _papers("a"), concurrency=1)
    assert result["scores"]["a"]["score"] == 8.5
    system, user, options = client.requests[0]
    assert system == ("You are an intelligent Research Relevance Evaluator. "
                      "Score papers (0-10) based purely on relevance to ANY item in user's requirement list. "
                      "Prioritize conceptual/method relevance over exact term overlap. "
                      "Use the rubric and return JSON only. " + SAFETY_NOTE)
    rubric = ("SCORING RUBRIC:\n"
              "9-10: Direct Requirement Match (same problem target and same evaluation intent)\n"
              "8-9: Strong Method Match (different wording but equivalent objective/technical core)\n"
              "6-8: Methodological Bridge (transferable method/approach likely useful for requirement)\n"
              "3-4: Tangential (same broad discipline, weak link)\n"
              "0-2: Noise (irrelevant)")
    assert user.count(rubric) == 2
    assert "[tag=query:rl; type=direct]" in user
    assert "[tag=query:self-distillation; type=direct]" in user
    assert "[tag=query:RL; type=direct]" not in user
    assert "direction" not in user
    assert "7) Do not over-score generic LLM-for-science or infrastructure papers" in user
    first, repeated = user.split("\n\nLet me repeat that:\n")
    assert repeated == first + "\n\nOutput must be strict JSON only, no markdown, no fences, no extra text."
    docs, _ = json.JSONDecoder().raw_decode(first.split("Papers:\n", 1)[1])
    assert len(docs[0]["content"]) == 850
    assert docs[0]["content"].startswith("Title: Paper a\nAbstract: ")
    assert options == {"max_tokens": 4096, "temperature": 0.1, "thinking": False}


@pytest.mark.parametrize("bad", [rank_reply("a"), rank_reply("a", "b", "extra"),
                                  rank_reply("a", "a"), "bad JSON"])
def test_invalid_ids_and_json_trigger_correction_note(tmp_path, bad):
    client = StreamClient([bad, rank_reply("a", "b")])
    result = rank.score(_caller(tmp_path, client), load_d_profiles(), _papers("a", "b"), concurrency=1)
    assert set(result["scores"]) == {"a", "b"}
    assert not result["failed_batches"]
    assert len(client.requests) == 2
    assert "Retry attempt 2." in client.requests[1][1]
    assert "these ids only: a, b" in client.requests[1][1]


def test_truncation_splits_immediately(tmp_path):
    client = StreamClient([{"text": '{"results":', "truncated": True}, rank_reply("a"), rank_reply("b")])
    result = rank.score(_caller(tmp_path, client), load_d_profiles(), _papers("a", "b"), concurrency=1)
    assert set(result["scores"]) == {"a", "b"}
    assert len(client.requests) == 3
    assert '"id": "b"' not in client.requests[1][1]
    assert '"id": "a"' not in client.requests[2][1]


def test_bad_singleton_is_recorded_without_abandoning_sibling(tmp_path):
    client = StreamClient([{"text": "", "truncated": True}, "bad", "bad", "bad", rank_reply("b")])
    result = rank.score(_caller(tmp_path, client), load_d_profiles(), _papers("a", "b"), concurrency=1)
    assert set(result["scores"]) == {"b"}
    assert result["failed_batches"][0]["paper_ids"] == ["a"]
    assert result["failed_batches"][0]["attempts"] == 3


@pytest.mark.parametrize("infra_attempt", [1, 2, 3])
def test_infra_error_records_whole_batch_without_retry_or_split(infra_attempt):
    docs = _papers(*(f"p{index}" for index in range(10)))
    failure = RuntimeError("HTTP 429 @ https://x —— 限流")
    failure.infra_error = True
    calls, failed_batches = [], []

    def runner(batch, attempt, retry_note):
        calls.append(([doc["id"] for doc in batch], attempt))
        if attempt < infra_attempt:
            raise ValueError("格式不合法")
        raise failure

    assert rank.recover_filter_results(docs, runner, debug_tag="test_batch",
                                       failed_batches=failed_batches) == []
    paper_ids = [doc["id"] for doc in docs]
    assert calls == [(paper_ids, attempt) for attempt in range(1, infra_attempt + 1)]
    assert failed_batches == [{"batch": "test_batch", "paper_ids": paper_ids,
                               "attempts": infra_attempt, "error": str(failure)}]


def test_value_error_still_retries_three_times_then_splits_to_singletons():
    calls, failed_batches = [], []

    def runner(batch, attempt, retry_note):
        calls.append(([doc["id"] for doc in batch], attempt))
        raise ValueError("格式不合法")

    assert rank.recover_filter_results(_papers("a", "b"), runner, debug_tag="test_batch",
                                       failed_batches=failed_batches) == []
    assert calls == [(ids, attempt) for ids in (["a", "b"], ["a"], ["b"])
                     for attempt in range(1, 4)]
    assert failed_batches == [
        {"batch": "test_batch_left", "paper_ids": ["a"], "attempts": 3, "error": "格式不合法"},
        {"batch": "test_batch_right", "paper_ids": ["b"], "attempts": 3, "error": "格式不合法"},
    ]


def test_infra_error_does_not_abandon_pending_sibling_batch():
    docs = _papers(*(f"p{index}" for index in range(20)))
    failure = RuntimeError("HTTP 503 @ https://x —— 服务不可用")
    failure.infra_error = True
    calls, failed_batches = [], []

    def runner(batch, attempt, retry_note):
        calls.append(([doc["id"] for doc in batch], attempt))
        # 先由截断生成两个待处理批，验证首批基础设施失败后仍继续下一批。
        if len(batch) == 20:
            raise rank.FilterOutputTruncatedError("精排输出被截断")
        if batch[0]["id"] == "p0":
            raise failure
        return [rank_item(doc["id"]) for doc in batch]

    results = rank.recover_filter_results(docs, runner, debug_tag="test_batch",
                                          failed_batches=failed_batches)
    paper_ids = [doc["id"] for doc in docs]
    assert calls == [(paper_ids, 1), (paper_ids[:10], 1), (paper_ids[10:], 1)]
    assert results == [rank_item(paper_id) for paper_id in paper_ids[10:]]
    assert failed_batches == [{"batch": "test_batch_left", "paper_ids": paper_ids[:10],
                               "attempts": 1, "error": str(failure)}]


def test_merge_keeps_higher_score():
    merged = {}
    requirements = {1: {"id": "req-1", "tag": "query:rl", "query": "reinforcement learning"}}
    for value in (7, 9, 8):
        rank.merge_filter_result(merged, rank_item("a", value), requirements)
    assert merged["a"]["score"] == 9
    assert merged["a"]["matched_query_tag"] == "query:rl"
    assert merged["a"]["canonical_evidence"] == "方法相关"


def test_concurrency_four_matches_serial_results(tmp_path):
    papers = _papers(*(f"p{index}" for index in range(40)))
    serial = rank.score(_caller(tmp_path / "serial", StreamClient()), load_d_profiles(), papers, concurrency=1)
    parallel = rank.score(_caller(tmp_path / "parallel", StreamClient()), load_d_profiles(), papers, concurrency=4)
    assert serial == parallel


def test_budget_exception_preserves_completed_batches(tmp_path):
    caller = _caller(tmp_path, StreamClient(), budget=30)
    with pytest.raises(BudgetExceeded) as caught:
        rank.score(caller, load_d_profiles(), _papers("a", "b", "c"), batch_size=1, concurrency=1)
    assert set(caught.value.score_result["scores"]) == {"a", "b"}
