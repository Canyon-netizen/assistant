"""小池端到端测量、统计口径、停线门槛与数据库只读守卫。"""
import argparse
import json
import os
import sqlite3
from contextlib import closing
from unittest.mock import Mock

import pytest

from app.backend import library
from core import directions
from scripts.probes import measure_direction_switch as measure


PROFILES = [
    {"tag": "D", "lanes": [{"query_en": "agent coordination"}]},
    {"tag": "E", "lanes": [{"query_en": "language model reasoning"}]},
]
PAPERS = [
    ("a", "reinforcement learning agent", "", ["rl_agents"]),
    ("b", "agent coordination", "", ["rl_agents"]),
    ("c", "reinforcement learning agent coordination", "", []),
    ("d", "agent", "coordination reinforcement learning", []),
    ("e", "language model reasoning", "", ["llm_reasoning"]),
    ("f", "neural networks", "", []),
]


def make_db(path, papers=PAPERS):
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript("""CREATE TABLE papers (
            id TEXT PRIMARY KEY, title TEXT, abstract TEXT, meta_json TEXT, added_at REAL);
            CREATE TABLE chunks (id INTEGER PRIMARY KEY, paper_id TEXT, seq INTEGER, text TEXT);""")
        for index, (pid, title, abstract, tags) in enumerate(papers):
            meta = json.dumps({"categories": {"task": tags}})
            conn.execute("INSERT INTO papers VALUES (?,?,?,?,?)", (pid, title, abstract, meta, index))
            conn.execute("INSERT INTO chunks (paper_id,seq,text) VALUES (?,0,'正文')", (pid,))
        conn.commit()


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def cli_args(args):
    result = ["--pool-db", str(args.pool_db), "--qrels", str(args.qrels),
              "--directions-json", str(args.directions_json)]
    for path in args.rank_db:
        result.extend(["--rank-db", str(path)])
    for name in ("served", "out"):
        if getattr(args, name):
            result.extend(["--" + name, str(getattr(args, name))])
    return result


@pytest.fixture()
def inputs(tmp_path, monkeypatch):
    pool, rank = tmp_path / "pool.db", tmp_path / "rank.db"
    make_db(pool)
    make_db(rank)
    qrels = tmp_path / "gold.tsv"
    qrels.write_text("day\tdirection\tpaper_id\tgrade\n"
                     "20261101\tD\ta\t2\n20261101\tD\tb\t1\n"
                     "20261101\tD\tc\t2\n20261101\tD\td\t1\n"
                     "20261101\tD\tmissing\t2\n20261101\tE\te\t2\n"
                     "2026-11-02\tD\tb\t2\n", encoding="utf-8")
    profiles, served = tmp_path / "directions.json", tmp_path / "served.json"
    write_json(profiles, {"directions": PROFILES})
    write_json(served, ["D", "rl_agents", "D"])
    monkeypatch.setenv("RESEARCH_RANK_SOURCE", "projects")
    monkeypatch.setattr(directions, "active_profiles",
                        Mock(side_effect=AssertionError("离线测量不得读取课题库")))
    return argparse.Namespace(pool_db=pool, rank_db=[rank], qrels=qrels,
                              directions_json=profiles, served=served, out=tmp_path / "result.json")


def test_coverage_per_day_direction_and_missing_gold(inputs):
    report = measure.measure(inputs)
    old, new = report["coverage"]["fields"], report["coverage"]["projects"]
    assert old["hit_rate"] == new["hit_rate"] == 0.5
    assert old["matched"] == new["matched"] == 3
    assert old["grade2"] == new["grade2"] == {"covered": 3, "total": 5, "rate": 0.6}
    old_units = {(u["day"], u["direction"]): u for u in old["units"]}
    new_units = {(u["day"], u["direction"]): u for u in new["units"]}
    first = new_units[("2026-11-01", "D")]
    assert first["matched"] == 2
    assert first["hit_rate"] == pytest.approx(2 / 6)
    assert first["grade2"] == {"covered": 1, "total": 3, "rate": 1 / 3}
    assert first["grade1"] == {"covered": 1, "total": 2, "rate": 0.5}
    assert old_units[("2026-11-01", "D")]["grade1"]["covered"] == 0
    assert new_units[("2026-11-01", "E")]["grade2"]["rate"] == 1
    assert new_units[("2026-11-02", "D")]["grade2"]["rate"] == 1
    assert old_units[("2026-11-02", "D")]["grade2"]["rate"] == 0
    # FIELD_RULES 只能报整个来源并集，各金标方向的池命中篇数相同。
    assert {unit["matched"] for unit in old["units"]} == {3}
    assert report["verdict"] == "pass"
    assert report["triggers"] == []


def test_each_lane_is_alternative_and_unknown_tag_is_uncovered(inputs):
    write_json(inputs.directions_json, {"profiles": [{"tag": "D", "lanes": [
        {"lane_id": "D/k1", "query_en": "agent coordination"},
        {"lane_id": "D/k2", "query_en": "neural networks"},
    ]}]})
    report = measure.measure(inputs)
    units = report["coverage"]["projects"]["units"]
    first = next(unit for unit in units if unit["direction"] == "D")
    assert first["matched"] == 3  # b、c、f；不同 lane 不能合成一个超长 AND。
    missing = next(unit for unit in units if unit["direction"] == "E")
    assert missing["matched"] == 0
    assert missing["grade2"] == {"covered": 0, "total": 1, "rate": 0}


def test_rankings_use_backend_with_injected_profiles_and_same_sql_order(inputs, monkeypatch):
    original = library._research_bundle
    wrapped = Mock(wraps=original)
    monkeypatch.setattr(library, "_research_bundle", wrapped)
    report = measure.measure(inputs)
    assert wrapped.call_count == 2
    assert all(call.kwargs["profiles"][0]["tag"] == "D" for call in wrapped.call_args_list)
    ranks = report["rankings"][0]
    assert ranks["ranked"] == {"fields": 4, "projects": 3}
    assert ranks["old_only"] == 1
    assert ranks["new_only"] == 0
    assert ranks["common_ranked"] == 3
    assert ranks["top20"] == ranks["top50"] == {"common": 3, "denominator": 4, "rate": 0.75}
    assert ranks["spearman"] is None  # 新来源共同三篇同分，相关系数未定义。
    assert ranks["sources"]["fields"] == {"mode": "fields", "directions": None}
    assert ranks["sources"]["projects"]["mode"] == "projects"
    assert os.environ["RESEARCH_RANK_SOURCE"] == "projects"


def test_rank_changes_include_newly_ranked_and_multiple_databases(inputs, tmp_path):
    second = tmp_path / "second.db"
    make_db(second, [
        ("old", "reinforcement learning agent", "", ["rl_agents"]),
        ("new", "agent coordination", "", []),
    ])
    inputs.rank_db.append(second)
    report = measure.measure(inputs)
    assert len(report["rankings"]) == 2
    ranks = report["rankings"][1]
    assert ranks["old_only"] == ranks["new_only"] == 1
    assert ranks["ranked"] == {"fields": 1, "projects": 1}
    assert ranks["top20"]["rate"] == 0
    assert report["verdict"] == "stop"
    assert report["triggers"] == [{"rule": 1, "rank_db": str(second), "top20_overlap": 0}]


@pytest.mark.parametrize("old,new,expected", [
    ({"a": 1, "b": 2, "c": 3}, {"a": 10, "b": 20, "c": 30}, 1),
    ({"a": 1, "b": 2, "c": 3}, {"a": 3, "b": 2, "c": 1}, -1),
    ({"a": 1, "b": 1, "c": 3}, {"a": 1, "b": 2, "c": 3}, 0.8660254037844386),
    ({"a": 1, "b": 1}, {"a": 2, "b": 3}, None),
    ({"a": 1}, {"b": 2}, None),
    ({"a": 1, "b": 2, "x": 99}, {"a": 3, "b": 4, "y": -99}, 1),
])
def test_spearman_uses_common_ids_and_average_tied_ranks(old, new, expected):
    actual = measure.spearman(old, new)
    if expected is None:
        assert actual is None
    else:
        assert actual == pytest.approx(expected)


def test_top_overlap_uses_requested_cutoff_and_reports_empty_cases():
    old = [str(i) for i in range(60)]
    new = [str(i) for i in range(10, 70)]
    assert measure.top_overlap(old, new, 20) == {"common": 10, "denominator": 20, "rate": 0.5}
    assert measure.top_overlap(old, new, 50) == {"common": 40, "denominator": 50, "rate": 0.8}
    assert measure.top_overlap(["a"], ["a"], 20)["rate"] == 1
    assert measure.top_overlap(["a"], [], 20)["rate"] == 0
    assert measure.top_overlap([], [], 20)["rate"] is None


@pytest.mark.parametrize("overlap,old_cover,new_cover,old_hit,new_hit,rules", [
    (0.5, 0.6, 0.6, 0.1, 0.2, []),
    (0.49, 0.6, 0.6, 0.1, 0.2, [1]),
    (0.8, 0.8, 0.7, 0.1, 0.2, [2]),
    (0.8, 0.8, 0.71, 0.1, 0.2, []),
    (0.8, 0.8, 0.8, 0.1, 0.21, [3]),
    (0.8, None, None, 0, 0.01, [3]),
    (None, None, None, 0, 0, []),
    (0.1, 1, 0, 0.1, 0.3, [1, 2, 3]),
])
def test_stop_thresholds_including_boundaries(overlap, old_cover, new_cover, old_hit, new_hit, rules):
    coverage = {"fields": {"grade2": {"rate": old_cover}, "hit_rate": old_hit},
                "projects": {"grade2": {"rate": new_cover}, "hit_rate": new_hit}}
    rankings = [{"rank_db": "test.db", "top20": {"rate": overlap}}]
    assert [t["rule"] for t in measure.stop_triggers(coverage, rankings)] == rules


def test_stop_verdict_still_exits_zero_and_prints_rotation(inputs, capsys):
    write_json(inputs.directions_json, {"profiles": [
        {"tag": "D", "lanes": [{"query_en": "neural networks"}]},
    ]})
    assert measure.main(cli_args(inputs)) == 0
    report = json.loads(inputs.out.read_text(encoding="utf-8"))
    assert report["verdict"] == "stop"
    assert [t["rule"] for t in report["triggers"]] == [1, 2]
    output = capsys.readouterr().out
    assert "夜间轮转" in output
    assert "fields:" in output and "projects: neural networks" in output
    assert "判定：stop" in output


def test_wide_queries_trigger_hit_rate_gate(inputs):
    write_json(inputs.directions_json, {"directions": [
        {"tag": "D", "lanes": [{"query_en": "agent"}]},
        {"tag": "E", "lanes": [{"query_en": "model"}]},
    ]})
    with closing(sqlite3.connect(inputs.pool_db)) as conn:
        for index in range(7):
            conn.execute("INSERT INTO papers VALUES (?,?,'','{}',0)",
                         (f"extra-{index}", "agent coordination"))
        conn.commit()
    report = measure.measure(inputs)
    assert report["coverage"]["fields"]["hit_rate"] == 3 / 13
    assert report["coverage"]["projects"]["hit_rate"] == 12 / 13
    assert [trigger["rule"] for trigger in report["triggers"]] == [3]
    assert report["verdict"] == "stop"


def test_rotation_uses_same_history_and_first_rank_database(inputs, monkeypatch):
    old = Mock(wraps=measure.queries_from_library)
    new = Mock(wraps=measure.queries_from_directions)
    monkeypatch.setattr(measure, "queries_from_library", old)
    monkeypatch.setattr(measure, "queries_from_directions", new)
    report = measure.measure(inputs)
    history = ["D", "rl_agents", "D"]
    assert old.call_args.kwargs["recently_served"] == history
    assert new.call_args.kwargs["recently_served"] == history
    assert report["rotation"]["rank_db"] == str(inputs.rank_db[0])
    assert report["rotation"]["projects"]["subscription"]["keywords"] == [
        "language model reasoning", "agent coordination"]


def test_main_is_readonly_and_pass_exits_zero(inputs):
    paths = [inputs.pool_db, *inputs.rank_db, inputs.qrels, inputs.directions_json, inputs.served]
    before = {path: path.read_bytes() for path in paths}
    assert measure.main(cli_args(inputs)) == 0
    assert {path: path.read_bytes() for path in paths} == before
    report = json.loads(inputs.out.read_text(encoding="utf-8"))
    assert report["verdict"] == "pass"
    with closing(measure.open_readonly(inputs.rank_db[0])) as conn:
        conn.execute("PRAGMA query_only=OFF")  # 确认连接本身 mode=ro，也不能写。
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute("DELETE FROM papers")


def test_default_served_and_stdout_json(inputs, capsys):
    inputs.served, inputs.out = None, None
    assert measure.main(cli_args(inputs)) == 0
    output = capsys.readouterr().out
    report = json.loads(output[output.index('{\n  "pool_db"'):])
    assert report["rotation"]["served"] == []
    assert report["verdict"] == "pass"


@pytest.mark.parametrize("body", [[], {}, {"directions": None}, {"profiles": [None]},
    {"directions": [{"tag": "D", "lanes": []}]},
    {"directions": [{"tag": "D", "lanes": [{"query_en": 1}]}]},
    {"profiles": [{"tag": "D", "lanes": [{"query_en": "AND OR"}]}]},
    {"profiles": [PROFILES[0], PROFILES[0]]},
])
def test_invalid_direction_inputs_exit_three_without_output(inputs, body):
    write_json(inputs.directions_json, body)
    assert measure.main(cli_args(inputs)) == 3
    assert not inputs.out.exists()


def test_missing_db_does_not_get_created(inputs, tmp_path):
    inputs.pool_db = tmp_path / "missing.db"
    assert measure.main(cli_args(inputs)) == 3
    assert not inputs.pool_db.exists()
    assert not inputs.out.exists()


def test_bad_qrels_and_served_exit_three(inputs):
    inputs.qrels.write_text("not a tsv", encoding="utf-8")
    assert measure.main(cli_args(inputs)) == 3
    write_json(inputs.served, {"labels": []})
    assert measure.main(cli_args(inputs)) == 3


def test_out_cannot_overwrite_any_input(inputs):
    for path in (inputs.pool_db, *inputs.rank_db, inputs.qrels, inputs.directions_json, inputs.served):
        before = path.read_bytes()
        inputs.out = path
        assert measure.main(cli_args(inputs)) == 3
        assert path.read_bytes() == before


def test_empty_profiles_fall_back_and_restore_absent_source(inputs, monkeypatch):
    write_json(inputs.directions_json, {"directions": []})
    monkeypatch.delenv("RESEARCH_RANK_SOURCE", raising=False)
    report = measure.measure(inputs)
    assert report["coverage"]["projects"]["mode"] == "fields"
    assert report["rankings"][0]["sources"]["projects"]["mode"] == "fields"
    assert report["rankings"][0]["top20"]["rate"] == 1
    assert report["verdict"] == "pass"
    assert "RESEARCH_RANK_SOURCE" not in os.environ


def test_rank_mode_restores_environment_even_after_error(monkeypatch):
    monkeypatch.setenv("RESEARCH_RANK_SOURCE", "invalid")
    with pytest.raises(ValueError):
        with measure.rank_mode("fields"):
            raise ValueError("中断测量")
    assert os.environ["RESEARCH_RANK_SOURCE"] == "invalid"


def test_cli_missing_arguments_exit_three():
    assert measure.main([]) == 3
