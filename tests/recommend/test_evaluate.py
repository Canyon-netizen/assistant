"""小金标的手算指标、D 重合度、笔记抽查和来源。"""
import json
import math
from contextlib import closing
from hashlib import sha256

import pytest

from mcp_server.state import add_note
from recommend.evaluate import cli, evaluate, load_qrels, ndcg_at, recall_at
from recommend.state import get_run, open_state, start_run, update_run


PROFILES = [
    {"tag": "RL", "lanes": [
        {"lane_id": "RL/k1", "requirement": "reinforcement learning", "d": {"query": "reinforcement learning"}},
        {"lane_id": "RL/i1", "requirement": "learning theory", "d": {"query": "learning theory"}}]},
    {"tag": "game ai", "lanes": [
        {"lane_id": "game ai/k1", "requirement": "game AI", "d": {"query": "game AI"}}]},
]


def _selected(paper_id, tag="query:rl"):
    return {"id": paper_id, "title": "Paper " + paper_id, "matched_query_tag": tag}


def _fixture(tmp_path):
    qrels = tmp_path / "qrels.tsv"
    qrels.write_text("day\tdirection\tpaper_id\tgrade\n"
                     "20260817\tRL\t2608.00001v1\t2\n"
                     "20260817\tRL\t2608.00002v1\t1\n"
                     "20260817\tgame ai\t2608.00003v1\t1\n"
                     "2026-08-18\tRL\t2608.00004v1\t2\n", encoding="utf-8")
    ids = [f"2608.{index:05}v1" for index in range(1, 6)]
    state_path = tmp_path / "assistant_state.db"
    with closing(open_state(state_path)) as conn:
        first = start_run(conn, "2026-08-17", {"profiles": PROFILES})
        update_run(conn, first, status="ok", pool_json={"paper_ids": ids[:3], "ids_sha256": "pool-one"},
                   recall_json={"lanes": {"RL/k1": [ids[1], ids[0]], "RL/i1": [ids[0]],
                                           "game ai/k1": [ids[2]]}, "candidates": ids[:2]},
                   scores_json={"scores": {ids[0]: {"score": 8, "matched_query_tag": "query:rl"},
                                            ids[1]: {"score": 9, "matched_query_tag": "query:rl"}}},
                   selection_json={"deep_dive": [_selected(ids[0])], "quick_skim": [_selected(ids[2], "query:rl")]},
                   tokens_json={"rank": {"calls": 1, "tokens_in": 10, "tokens_out": 5,
                                         "tokens_reasoning": 2, "failures": 0, "usage_estimated": 0}})
        second = start_run(conn, "2026-08-18", {"profiles": PROFILES})
        update_run(conn, second, status="partial", pool_json={"paper_ids": ids[3:], "ids_sha256": "pool-two"},
                   recall_json={"lanes": {"RL/k1": [ids[4], ids[3]], "RL/i1": [], "game ai/k1": []},
                                "candidates": [ids[4], ids[3]]},
                   scores_json={"scores": {ids[4]: {"score": 7, "matched_query_tag": "query:rl"},
                                            ids[3]: {"score": 7, "matched_query_tag": "query:rl"}}},
                   selection_json={"deep_dive": [_selected(ids[3])], "quick_skim": []},
                   tokens_json={"rank": {"calls": 2, "tokens_in": 20, "tokens_out": 10,
                                         "tokens_reasoning": 0, "failures": 1, "usage_estimated": 1}})
        for run_id, paper_ids in ((first, [ids[0], ids[2]]), (second, [ids[3]])):
            for paper_id in paper_ids:
                add_note(conn, paper_id, "four-part", json.dumps({"tldr": "摘要 " + paper_id}),
                         provenance={"run_id": run_id})
        add_note(conn, ids[1], "four-part", '{"tldr":"未选中"}', provenance={"run_id": first})
        add_note(conn, ids[4], "four-part", '{"tldr":"别的运行"}', provenance={"run_id": "other"})
    archive = tmp_path / "d.json"
    archive.write_text(json.dumps({"deep_dive": [{"id": "2608.00001v9"}, {"id": ids[3]}],
                                   "quick_skim": [{"id": ids[1]}, {"id": "2608.99999v1"}]}), encoding="utf-8")
    return qrels, [first, second], archive, ids


def test_hand_calculated_recall_and_ndcg():
    grades = {"a": 2, "b": 1}
    assert recall_at(["b", "x", "a"], grades, 2) == 0.5
    assert ndcg_at(["b", "a"], grades, 10) == pytest.approx(
        (1 + 2 / math.log2(3)) / (2 + 1 / math.log2(3)))
    assert recall_at([], {}, 50) is None
    assert ndcg_at([], {}, 10) is None
    assert ndcg_at([], grades, 10) == 0


def _without_sources(value):
    if isinstance(value, dict):
        return {key: _without_sources(item) for key, item in value.items() if key not in ("source", "sources")}
    if isinstance(value, list):
        return [_without_sources(item) for item in value]
    return value


def test_compact_and_iso_qrels_dates_produce_identical_results(tmp_path):
    qrels, runs, archive, ids = _fixture(tmp_path)
    compact_qrels = load_qrels(qrels)
    compact_result = evaluate(qrels, tmp_path, runs, d_archives=[archive])
    assert compact_result["units"][0]["day"] == "2026-08-17"
    assert all(value is not None for unit in compact_result["units"] if unit["day"] == "2026-08-17"
               for value in unit["metrics"].values())
    qrels.write_text(qrels.read_text(encoding="utf-8").replace("20260817", "2026-08-17"), encoding="utf-8")
    assert load_qrels(qrels) == compact_qrels
    iso_result = evaluate(qrels, tmp_path, runs, d_archives=[archive])
    # 文件内容改变会改变来源指纹；其余结果必须完全相同。
    assert _without_sources(compact_result) == _without_sources(iso_result)


@pytest.mark.parametrize("bad_day", ["2026/08/17", "2026-8-17", "20260230", "2026-02-30"])
def test_invalid_qrels_date_reports_line_number(tmp_path, bad_day):
    path = tmp_path / "bad-qrels.tsv"
    path.write_text("day\tdirection\tpaper_id\tgrade\n"
                    "20260817\tRL\t2608.00001v1\t2\n"
                    f"{bad_day}\tRL\t2608.00002v1\t1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="第 3 行日期无效"):
        load_qrels(path)


def test_units_direction_rrf_rank_ties_nulls_and_selection(tmp_path):
    qrels, runs, archive, ids = _fixture(tmp_path)
    result = evaluate(qrels, tmp_path, runs, d_archives=[archive])
    assert len(result["units"]) == 4
    first_rl, first_game, second_rl, second_game = result["units"]
    assert first_rl["recall_ranking"] == ids[:2]
    assert first_rl["rank_ranking"] == [ids[1], ids[0]]
    assert first_rl["metrics"]["recall@50"] == 1
    assert first_rl["metrics"]["recall@pool"] == 1
    assert first_rl["metrics"]["ndcg@10"] == 1
    reversed_ndcg = (1 + 2 / math.log2(3)) / (2 + 1 / math.log2(3))
    assert first_rl["metrics"]["rank_ndcg@10"] == pytest.approx(reversed_ndcg)
    assert first_game["metrics"]["recall@50"] == 1
    assert first_game["metrics"]["recall@pool"] == 0
    assert first_game["metrics"]["rank_recall@10"] == 0
    assert second_rl["rank_ranking"] == [ids[4], ids[3]]  # 同分保持合池顺序。
    assert second_rl["metrics"]["ndcg@10"] == pytest.approx(1 / math.log2(3))
    assert second_game["metrics"] == {name: None for name in first_rl["metrics"]}
    assert result["mean"]["null_units"] == 1
    assert result["mean"]["metrics"]["recall@pool"] == pytest.approx(2 / 3)
    assert result["mean"]["metrics"]["rank_ndcg@10"] == pytest.approx(
        (reversed_ndcg + 1 / math.log2(3)) / 3)
    assert result["supplement_without_game_ai"]["units"] == 2
    assert result["supplement_without_game_ai"]["label"].startswith("补充")
    days = result["selection"]["days"]
    assert days[0]["precision@selected"] == 0.5  # 第三篇属于 game ai，被判 RL 不算相关。
    assert days[0]["recall_grade2@selected"] == 1
    assert days[1]["precision@selected"] == 1
    assert result["selection"]["mean"]["precision@selected"] == 0.75
    assert first_rl["source"]["run_id"] == runs[0]
    assert first_rl["source"]["qrels"]["sha256"] == sha256(qrels.read_bytes()).hexdigest()


def test_d_overlap_audit_sort_and_token_totals(tmp_path):
    qrels, runs, archive, ids = _fixture(tmp_path)
    result = evaluate(qrels, tmp_path, runs, d_archives=[archive])
    first, second = result["d_overlap"]["days"]
    assert all("d_outside_pool" not in day for day in result["d_overlap"]["days"])
    assert (first["d_in_pool"], first["a_selected_d"], first["d_relevant_fraction"]) == (2, 1, 1)
    assert (second["d_in_pool"], second["a_selected_d"]) == (1, 1)
    assert result["d_overlap"]["total"]["d_in_pool"] == 3
    assert result["d_overlap"]["total"]["a_selected_d"] == 2
    assert result["d_overlap"]["total"]["d_outside_all_pools"] == 1
    assert first["source"]["d_archives"][0]["file"] == str(archive)
    expected_audit = sorted([ids[0], ids[2], ids[3]], key=_id_hash)
    assert [item["paper_id"] for item in result["note_audit"]] == expected_audit
    assert all(item["four_part"]["tldr"].startswith("摘要") for item in result["note_audit"])
    assert all(item["sources"][0]["table"] == "paper_notes" for item in result["note_audit"])
    assert result["tokens"]["total"]["rank"] == {"calls": 3, "tokens_in": 30, "tokens_out": 15,
                                                    "tokens_reasoning": 2, "failures": 1, "usage_estimated": 1}


def _id_hash(paper_id):
    return sha256(paper_id.encode("utf-8")).hexdigest()


def test_cli_writes_same_report_and_rejects_duplicate_days(tmp_path):
    qrels, runs, archive, ids = _fixture(tmp_path)
    out = tmp_path / "result.json"
    cli(["--qrels", str(qrels), "--data-dir", str(tmp_path), "--runs", *runs,
         "--d-archives", str(archive), "--out", str(out)])
    result = json.loads(out.read_text(encoding="utf-8"))
    assert result["mean"]["units"] == 4
    with pytest.raises(ValueError, match="同一提交日"):
        evaluate(qrels, tmp_path, [runs[0], runs[0]])


def test_audit_is_capped_at_ten_after_hash_sort(tmp_path):
    qrels, runs, archive, ids = _fixture(tmp_path)
    extra_ids = [f"2608.{index:05}v1" for index in range(20, 32)]
    with closing(open_state(tmp_path / "assistant_state.db")) as conn:
        record = get_run(conn, runs[0])
        selection = record["selection_json"]
        selection["quick_skim"].extend(_selected(paper_id) for paper_id in extra_ids)
        update_run(conn, runs[0], selection_json=selection)
        for paper_id in extra_ids:
            add_note(conn, paper_id, "four-part", '{"tldr":"抽查摘要"}', provenance={"run_id": runs[0]})
    result = evaluate(qrels, tmp_path, runs)
    expected = sorted([ids[0], ids[2], ids[3], *extra_ids], key=_id_hash)[:10]
    assert [item["paper_id"] for item in result["note_audit"]] == expected
