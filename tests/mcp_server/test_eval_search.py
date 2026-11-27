"""检索评测的手算判据、输入守卫和临时库端到端检查。"""
import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from unittest.mock import call, patch

import pytest

from mcp_server.eval_search import RetrieverAdapter, evaluate, main


class RecordingRetriever:
    """按查询返回预设排名，同时记录实际调用。"""

    def __init__(self, answers=None):
        self.answers = {} if answers is None else answers
        self.calls = []

    def __call__(self, query, k):
        self.calls.append((query, k))
        return self.answers.get(query, [])


class AppendingRetriever:
    """只破坏测试自己的临时文件，验证评测会拒绝出结果。"""

    def __init__(self, path):
        self.path = path

    def __call__(self, query, k):
        with self.path.open("ab") as stream:
            stream.write(b"changed during evaluation")
        return ["p1"]


class EmptyWalRetriever:
    """模拟只读查询创建空 WAL，不向其中写入任何内容。"""

    def __init__(self, path):
        self.path = path

    def __call__(self, query, k):
        self.path.touch()
        return ["p1"]


def write_text(path, text):
    with path.open("w", encoding="utf-8", newline="\n") as stream:
        stream.write(text)


def make_query(query_id="E01", need_id="N1", lang="en", query="question"):
    return {"query_id": query_id, "need_id": need_id, "lang": lang, "query": query}


def cli_args(paths):
    return ["--papers-db", str(paths["papers_db"]), "--queries", str(paths["queries"]),
            "--qrels", str(paths["qrels"]), "--split", str(paths["split"])]


@pytest.fixture
def inputs(tmp_path):
    paths = {"papers_db": tmp_path / "injected-papers.db", "queries": tmp_path / "queries.tsv",
             "qrels": tmp_path / "qrels.tsv", "split": tmp_path / "split.tsv"}
    # 注入检索器的命令行测试不打开 SQLite，只检查文件摘要。
    paths["papers_db"].write_bytes(b"temporary database for injected retrieval")
    write_text(paths["queries"], "query_id\tneed_id\tlang\tquery\nE01\tN1\ten\tquestion\n")
    write_text(paths["qrels"], "need_id\tpaper_id\tgrade\nN1\tp1\t2\n")
    write_text(paths["split"], "need_id\tsplit\nN1\tdev\n")
    return paths


@pytest.mark.parametrize("ranking,k,paper_ids,grades,hits,recall,expected_dcg,expected_idcg", [
    # 四篇相关、多于 k；不相关占首位，1 级在第二名，2 级在第三名。
    (["noise", "b", "a", "c"], 3, ["noise", "b", "a"], [0, 1, 2], 2, 0.5,
     0.6309297535714575 + 1.5, 3 + 1.8927892607143724 + 0.5),
    # 重复先去掉，才截前 k；尾部 c 不得计分。
    (["noise", "b", "b", "a", "c"], 3, ["noise", "b", "a"], [0, 1, 2], 2, 0.5,
     0.6309297535714575 + 1.5, 3 + 1.8927892607143724 + 0.5),
    (["a", "c", "b"], 2, ["a", "c"], [2, 2], 2, 0.5,
     3 + 1.8927892607143724, 3 + 1.8927892607143724),
    (["b", "a"], 1, ["b"], [1], 1, 0.25, 1, 3),
    ([], 3, [], [], 0, 0, 0, 3 + 1.8927892607143724 + 0.5),
])
def test_hand_calculated_metrics(ranking, k, paper_ids, grades, hits, recall,
                                 expected_dcg, expected_idcg):
    retrieve = RecordingRetriever({"question": ranking})
    result = evaluate([make_query()], {"N1": {"a": 2, "b": 1, "c": 2, "d": 1}}, retrieve, k)
    row = result["queries"][0]
    assert retrieve.calls == [("question", k)]
    assert row["paper_ids"] == paper_ids
    assert row["grades"] == grades
    assert row["hits"] == hits
    assert row["relevant_count"] == 4
    assert row["recall_at_k"] == pytest.approx(recall)
    assert row["dcg"] == pytest.approx(expected_dcg)
    assert row["idcg"] == pytest.approx(expected_idcg)
    assert row["ndcg_at_k"] == pytest.approx(expected_dcg / expected_idcg)


def test_idcg_with_fewer_relevant_papers_than_k():
    retrieve = RecordingRetriever({"question": ["b", "noise", "a"]})
    row = evaluate([make_query()], {"N1": {"b": 1, "a": 2}}, retrieve, 5)["queries"][0]
    assert row["relevant_count"] == 2
    assert row["recall_at_k"] == 1
    assert row["dcg"] == pytest.approx(1 + 1.5)
    assert row["idcg"] == pytest.approx(3 + 0.6309297535714575)
    assert row["ndcg_at_k"] == pytest.approx(2.5 / (3 + 0.6309297535714575))


def test_fewer_results_do_not_shrink_idcg():
    row = evaluate([make_query()], {"N1": {"a": 2, "b": 1}},
                   RecordingRetriever({"question": ["a"]}), 10)["queries"][0]
    assert row["recall_at_k"] == 0.5
    assert row["idcg"] == pytest.approx(3 + 0.6309297535714575)
    assert row["ndcg_at_k"] == pytest.approx(3 / (3 + 0.6309297535714575))


def test_language_means_and_paired_differences():
    queries = [make_query("e1", "N1", "en", "hit"), make_query("e1b", "N1", "en", "miss"),
               make_query("z1", "N1", "zh", "hit"), make_query("e2", "N2", "en", "hit"),
               make_query("z2", "N2", "zh", "miss"), make_query("e3", "N3", "en", "hit")]
    qrels = {"N1": {"p1": 2}, "N2": {"p1": 1}, "N3": {"p1": 2}}
    summary = evaluate(queries, qrels, RecordingRetriever({"hit": ["p1"]}), 10)["summary"]
    assert summary["by_lang"]["en"]["count"] == 4
    assert summary["by_lang"]["zh"]["count"] == 2
    assert summary["overall"]["count"] == 6
    for metric in ("recall_at_k", "ndcg_at_k"):
        assert summary["by_lang"]["en"][metric] == pytest.approx(0.75)
        assert summary["by_lang"]["zh"][metric] == pytest.approx(0.5)
        assert summary["overall"][metric] == pytest.approx(4 / 6)
        paired = summary["paired"]
        assert paired["need_count"] == 2
        assert paired["en"][metric] == pytest.approx(0.75)
        assert paired["zh"][metric] == pytest.approx(0.5)
        assert paired["zh_minus_en"][metric] == pytest.approx(-0.25)
        assert [pair["need_id"] for pair in paired["by_need"]] == ["N1", "N2"]
        assert paired["by_need"][0]["en"][metric] == pytest.approx(0.5)
        assert paired["by_need"][0]["zh_minus_en"][metric] == pytest.approx(0.5)
        assert paired["by_need"][1]["zh_minus_en"][metric] == pytest.approx(-1)


def test_empty_groups_are_not_reported_as_zero():
    summary = evaluate([], {}, RecordingRetriever(), 10)["summary"]
    assert summary["overall"] == {"count": 0, "recall_at_k": None, "ndcg_at_k": None}
    assert summary["by_lang"]["zh"]["count"] == 0
    assert summary["paired"]["need_count"] == 0
    assert summary["paired"]["zh_minus_en"]["recall_at_k"] is None
    summary = evaluate([make_query()], {"N1": {"p1": 2}}, RecordingRetriever(), 10)["summary"]
    assert summary["by_lang"]["en"]["recall_at_k"] == 0
    assert summary["by_lang"]["zh"]["recall_at_k"] is None
    assert summary["paired"]["by_need"] == []


@pytest.mark.parametrize("k", [0, -1, True, 1.5])
def test_evaluate_rejects_invalid_k(k):
    with pytest.raises(ValueError, match="k 必须是正整数"):
        evaluate([], {}, RecordingRetriever(), k)


@pytest.mark.parametrize("name,text,line,reason", [
    ("queries", "need_id\tquery_id\tlang\tquery\n", 1, "表头"),
    ("qrels", "need_id\tpaper_id\tscore\n", 1, "表头"),
    ("split", "need_id\tpartition\n", 1, "表头"),
    ("queries", "", 1, "表头"),
    ("queries", "query_id\tneed_id\tlang\tquery\nE01\tN1\tfr\tquestion\n", 2, "lang"),
    ("qrels", "need_id\tpaper_id\tgrade\nN1\tp1\t0\n", 2, "grade"),
    ("qrels", "need_id\tpaper_id\tgrade\nN1\tp1\t3\n", 2, "grade"),
    ("qrels", "need_id\tpaper_id\tgrade\nN1\tp1\t1.0\n", 2, "grade"),
    ("qrels", "need_id\tpaper_id\tgrade\nN1\tp1\tx\n", 2, "grade"),
    ("split", "need_id\tsplit\nN1\ttest\n", 2, "split"),
    ("queries", "query_id\tneed_id\tlang\tquery\nE01\tN1\ten\tfirst\nE01\tN1\tzh\t第二条\n",
     3, "query_id 重复"),
    ("split", "need_id\tsplit\nN2\tdev\n", 2, "找不到"),
    ("qrels", "need_id\tpaper_id\tgrade\n", 2, "没有相关论文"),
    ("qrels", "need_id\tpaper_id\tgrade\nN2\tp2\t1\n", 2, "没有相关论文"),
    ("qrels", "need_id\tpaper_id\tgrade\nN1\tp1\t2\nN1\tp1\t1\n", 3, "重复判断"),
    ("queries", "query_id\tneed_id\tlang\tquery\nE01\tN1\ten\n", 2, "列数"),
    ("qrels", "need_id\tpaper_id\tgrade\nN1\tp1\t2\textra\n", 2, "列数"),
    ("queries", "query_id\tneed_id\tlang\tquery\nE01\tN1\ten\t\n", 2, "query 不能为空"),
    ("split", "need_id\tsplit\nN1\tdev\nN1\tholdout\n", 3, "need_id 重复"),
])
def test_invalid_tsv_exits_two_with_file_line_and_reason(inputs, capsys, name, text, line, reason):
    write_text(inputs[name], text)
    retrieve = RecordingRetriever()
    with pytest.raises(SystemExit) as exc:
        main(cli_args(inputs), retrieve_fn=retrieve)
    assert exc.value.code == 2
    error = capsys.readouterr().err
    # 跨文件关联错误定位到 queries 中引用需求的那一行。
    source = "queries" if reason in ("找不到", "没有相关论文") else name
    assert str(inputs[source]) in error
    assert f"第 {line} 行" in error
    assert reason in error
    assert retrieve.calls == []


def test_quotes_are_literal_and_same_paper_can_belong_to_multiple_needs(inputs, capsys):
    write_text(inputs["queries"],
               'query_id\tneed_id\tlang\tquery\nE01\tN1\ten\t"quoted question"\n')
    write_text(inputs["qrels"], "need_id\tpaper_id\tgrade\nN1\tp1\t2\nN2\tp1\t1\n")
    retrieve = RecordingRetriever({'"quoted question"': ["p1"]})
    main(cli_args(inputs), retrieve_fn=retrieve)
    report = json.loads(capsys.readouterr().out)
    assert retrieve.calls == [('"quoted question"', 10)]
    assert report["queries"][0]["recall_at_k"] == 1


def prepare_holdout(paths, include_qrels=True):
    write_text(paths["queries"], "query_id\tneed_id\tlang\tquery\n"
               "E01\tN1\ten\tdevelopment\nZ02\tN2\tzh\t留出查询\n")
    write_text(paths["split"], "need_id\tsplit\nN1\tdev\nN2\tholdout\n")
    judgments = "need_id\tpaper_id\tgrade\nN1\tp1\t2\n"
    if include_qrels:
        judgments += "N2\tp2\t1\n"
    write_text(paths["qrels"], judgments)


@pytest.mark.parametrize("splits", ["holdout", "dev,holdout"])
def test_holdout_is_sealed_without_explicit_flag(inputs, capsys, splits):
    prepare_holdout(inputs)
    retrieve = RecordingRetriever()
    with pytest.raises(SystemExit) as exc:
        main(cli_args(inputs) + ["--splits", splits], retrieve_fn=retrieve)
    assert exc.value.code == 2
    assert "留出集是封存的" in capsys.readouterr().err
    assert retrieve.calls == []


@pytest.mark.parametrize("splits,expected", [
    ("holdout", [("留出查询", 10)]),
    ("dev,holdout", [("development", 10), ("留出查询", 10)]),
])
def test_allow_holdout_evaluates_only_selected_splits(inputs, capsys, splits, expected):
    prepare_holdout(inputs)
    retrieve = RecordingRetriever({"development": ["p1"], "留出查询": ["p2"]})
    main(cli_args(inputs) + ["--splits", splits, "--allow-holdout"], retrieve_fn=retrieve)
    report = json.loads(capsys.readouterr().out)
    assert retrieve.calls == expected
    assert report["splits"] == splits.split(",")
    assert report["summary"]["overall"]["recall_at_k"] == 1


def test_default_dev_does_not_require_holdout_judgments(inputs, capsys):
    prepare_holdout(inputs, include_qrels=False)
    retrieve = RecordingRetriever()
    main(cli_args(inputs) + ["--allow-holdout"], retrieve_fn=retrieve)
    report = json.loads(capsys.readouterr().out)
    assert report["splits"] == ["dev"]
    assert retrieve.calls == [("development", 10)]
    assert [row["query_id"] for row in report["queries"]] == ["E01"]


def test_unselected_query_still_requires_split_assignment(inputs, capsys):
    prepare_holdout(inputs)
    write_text(inputs["split"], "need_id\tsplit\nN1\tdev\n")
    with pytest.raises(SystemExit) as exc:
        main(cli_args(inputs), retrieve_fn=RecordingRetriever())
    assert exc.value.code == 2
    error = capsys.readouterr().err
    assert "第 3 行" in error and "N2" in error and "找不到" in error


@pytest.mark.parametrize("extra,reason", [
    (["--k", "0"], "k 必须是正整数"),
    (["--k", "-2"], "k 必须是正整数"),
    (["--splits", "test"], "--splits"),
    (["--splits", ""], "--splits"),
    (["--splits", "dev,"], "--splits"),
])
def test_invalid_cli_options(inputs, capsys, extra, reason):
    with pytest.raises(SystemExit) as exc:
        main(cli_args(inputs) + extra, retrieve_fn=RecordingRetriever())
    assert exc.value.code == 2
    assert reason in capsys.readouterr().err


def test_adapter_constructs_once_and_uses_service_retrieval_settings(tmp_path):
    with patch("indexer.search.PaperRetriever", autospec=True) as factory:
        factory.return_value.retrieve.return_value = [{"paper_id": "p2"}, {"paper_id": "p1"}]
        adapter = RetrieverAdapter(tmp_path / "papers.db")
        assert adapter("first", 10) == ["p2", "p1"]
        assert adapter("第二条", 3) == ["p2", "p1"]
        factory.assert_called_once_with(db_path=str((tmp_path / "papers.db").resolve()))
        assert factory.return_value.retrieve.call_args_list == [
            call("first", top_k=10, use_vector=False, max_per_paper=1),
            call("第二条", top_k=3, use_vector=False, max_per_paper=1),
        ]


def test_json_stdout_hashes_and_three_decimal_table(inputs, capsys):
    main(cli_args(inputs), retrieve_fn=RecordingRetriever({"question": ["p1"]}))
    captured = capsys.readouterr()
    report = json.loads(captured.out)
    assert report["k"] == 10
    assert report["retrieval_settings"] == {"use_vector": False, "max_per_paper": 1}
    assert report["database_unchanged"] is True
    for name, path in inputs.items():
        assert report["files"][name]["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    db = report["files"]["papers_db"]
    assert db["sha256_before"] == db["sha256_after"] == db["sha256"]
    assert "查询ID\t语言\trecall@10\tnDCG@10\t命中数/相关数" in captured.err
    assert "E01\ten\t1.000\t1.000\t1/1" in captured.err
    assert "全部均值" in captured.err and "配对差值(zh − en)" in captured.err


def test_real_retriever_end_to_end_does_not_change_library(library, inputs, tmp_path, capsys):
    inputs["papers_db"] = library["papers_db"]
    write_text(inputs["queries"], "query_id\tneed_id\tlang\tquery\n"
               "E01\tN1\ten\tgamma research\nE02\tN2\ten\talpha beta\n"
               "Z01\tN1\tzh\t研究 gamma\n")
    judgments = "need_id\tpaper_id\tgrade\n"
    for need_id in ("N1", "N2"):
        for index, paper_id in enumerate(library["ids"]):
            judgments += f"{need_id}\t{paper_id}\t{2 if index == 0 else 1}\n"
    write_text(inputs["qrels"], judgments)
    write_text(inputs["split"], "need_id\tsplit\nN1\tdev\nN2\tdev\n")
    before = hashlib.sha256(library["papers_db"].read_bytes()).hexdigest()
    out = tmp_path / "result.json"
    main(cli_args(inputs) + ["--out", str(out)])
    captured = capsys.readouterr()
    report = json.loads(out.read_text(encoding="utf-8"))
    assert len(report["queries"]) == 3
    assert report["database_unchanged"] is True
    assert report["files"]["papers_db"]["sha256_before"] == before
    assert report["files"]["papers_db"]["sha256_after"] == before
    assert hashlib.sha256(library["papers_db"].read_bytes()).hexdigest() == before
    for row in report["queries"]:
        assert len(row["paper_ids"]) == len(set(row["paper_ids"]))
        assert set(row["paper_ids"]) <= set(library["ids"])
        assert 0 <= row["recall_at_k"] <= 1
        assert 0 <= row["ndcg_at_k"] <= 1
    # 英文查询必须真的召回，避免把整条链路失效误当作评测通过。
    assert report["queries"][0]["hits"] > 0
    assert report["queries"][1]["hits"] > 0
    assert report["summary"]["paired"]["need_count"] == 1
    with closing(sqlite3.connect(f"{library['papers_db'].as_uri()}?mode=ro", uri=True)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM retrieval_log").fetchone()[0] == 0
    assert not library["state_db"].exists()
    assert "E01\ten\t" in captured.out and "Z01\tzh\t" in captured.out
    assert "全部均值" in captured.out
    assert not out.read_bytes().startswith(b"\xef\xbb\xbf")
    assert b"\r" not in out.read_bytes()


def test_database_mutation_exits_three_and_does_not_publish_result(inputs, tmp_path, capsys):
    out = tmp_path / "result.json"
    before = inputs["papers_db"].read_bytes()
    with pytest.raises(SystemExit) as exc:
        main(cli_args(inputs) + ["--out", str(out)],
             retrieve_fn=AppendingRetriever(inputs["papers_db"]))
    assert exc.value.code == 3
    captured = capsys.readouterr()
    assert "在评测时被改了" in captured.err and "sha256" in captured.err
    assert str(inputs["papers_db"]) in captured.err
    assert captured.out == ""
    assert not out.exists()
    assert inputs["papers_db"].read_bytes() != before


@pytest.mark.parametrize("initial_wal", [None, b"previous WAL content"])
def test_wal_mutation_exits_three_and_does_not_publish_result(inputs, tmp_path, capsys, initial_wal):
    wal = Path(str(inputs["papers_db"]) + "-wal")
    if initial_wal is not None:
        wal.write_bytes(initial_wal)
    before = inputs["papers_db"].read_bytes()
    out = tmp_path / "result.json"
    with pytest.raises(SystemExit) as exc:
        main(cli_args(inputs) + ["--out", str(out)], retrieve_fn=AppendingRetriever(wal))
    assert exc.value.code == 3
    captured = capsys.readouterr()
    assert "在评测时被改了" in captured.err
    assert "WAL 里有没合并的写入" in captured.err
    assert captured.out == ""
    assert not out.exists()
    assert inputs["papers_db"].read_bytes() == before
    assert wal.stat().st_size > 0


def test_empty_wal_creation_does_not_count_as_database_mutation(inputs, tmp_path, capsys):
    wal = Path(str(inputs["papers_db"]) + "-wal")
    assert not wal.exists()
    before = inputs["papers_db"].read_bytes()
    out = tmp_path / "result.json"
    main(cli_args(inputs) + ["--out", str(out)], retrieve_fn=EmptyWalRetriever(wal))
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["database_unchanged"] is True
    db = report["files"]["papers_db"]
    assert db["wal_before"] == {"exists": False, "size": 0, "sha256": None}
    assert db["wal_after"] == {"exists": True, "size": 0,
                               "sha256": hashlib.sha256(b"").hexdigest()}
    assert db["sha256_before"] == db["sha256_after"]
    assert inputs["papers_db"].read_bytes() == before
    assert wal.stat().st_size == 0
    assert "E01\ten\t1.000\t1.000\t1/1" in capsys.readouterr().out


def test_real_retriever_in_wal_mode_keeps_database_unchanged(library, inputs, tmp_path, capsys):
    inputs["papers_db"] = library["papers_db"]
    with closing(sqlite3.connect(str(library["papers_db"]))) as conn:
        assert conn.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
    write_text(inputs["queries"], "query_id\tneed_id\tlang\tquery\n"
               "E01\tN1\ten\tgamma research\nE02\tN1\ten\talpha beta\n")
    judgments = "need_id\tpaper_id\tgrade\n"
    for paper_id in library["ids"]:
        judgments += f"N1\t{paper_id}\t2\n"
    write_text(inputs["qrels"], judgments)
    before = hashlib.sha256(library["papers_db"].read_bytes()).hexdigest()
    out = tmp_path / "result.json"
    main(cli_args(inputs) + ["--out", str(out)])
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["database_unchanged"] is True
    db = report["files"]["papers_db"]
    assert db["sha256_before"] == db["sha256_after"] == before
    assert hashlib.sha256(library["papers_db"].read_bytes()).hexdigest() == before
    assert not db["wal_after"]["exists"] or db["wal_after"]["size"] == 0
    wal = Path(str(library["papers_db"]) + "-wal")
    assert not wal.exists() or wal.stat().st_size == 0
    assert len(report["queries"]) == 2
    assert all(row["hits"] > 0 for row in report["queries"])
    with closing(sqlite3.connect(f"{library['papers_db'].as_uri()}?mode=ro", uri=True)) as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert conn.execute("SELECT COUNT(*) FROM retrieval_log").fetchone()[0] == 0
    assert not library["state_db"].exists()
    assert "全部均值" in capsys.readouterr().out


@pytest.mark.parametrize("name", ["papers_db", "queries", "qrels", "split"])
def test_output_cannot_overwrite_database_or_gold_inputs(inputs, capsys, name):
    before = inputs[name].read_bytes()
    retrieve = RecordingRetriever()
    with pytest.raises(SystemExit) as exc:
        main(cli_args(inputs) + ["--out", str(inputs[name])], retrieve_fn=retrieve)
    assert exc.value.code == 2
    assert "不得覆盖" in capsys.readouterr().err
    assert inputs[name].read_bytes() == before
    assert retrieve.calls == []
