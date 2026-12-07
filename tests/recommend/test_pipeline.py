"""临时数据根上的完整推荐、停止、补笔记与 CLI。"""
import copy
import json
import threading
import xml.etree.ElementTree as ET
from contextlib import closing
from datetime import date
from functools import partial
from pathlib import Path

import pytest

from app.backend import daily_papers
from db import connect
from recommend import pipeline, rank
from recommend.__main__ import cli
from recommend.profiles import migrate
from recommend.state import get_run, open_state, previous_runs, start_run, update_run
from skills.research.arxiv_search import NS
from tests.recommend.fakes import StreamClient


DAY = date(2026, 8, 17)
SAMPLE = Path(__file__).with_name("samples") / "atom_sample.xml"


class _Retriever:
    def __init__(self, path):
        self.semantic_status = {}

    def retrieve(self, query, *, paper_scope, top_k, max_per_paper):
        self.semantic_status = {"state": "no_vectors", "reason": "临时库没有向量"}
        return [{"paper_id": paper_id} for paper_id in paper_scope[:top_k]]


class _Text:
    def __init__(self, bad_id=None):
        self.bad_id = bad_id
        self.roots = []

    def get_text(self, paper_id, *, dest_root):
        self.roots.append(dest_root)
        if paper_id == self.bad_id:
            raise ValueError("测试全文不可读")
        return "完整论文正文。" * 200, "fake-fulltext"


class _Progress:
    def __init__(self):
        self.events = []

    def tick(self, phase, current, completed, total):
        self.events.append((phase, current, completed, total))


def _pages(data_dir, name, count=3):
    root = ET.fromstring(SAMPLE.read_bytes())
    template = root.find("atom:entry", NS)
    for entry in root.findall("atom:entry", NS):
        root.remove(entry)
    root.find("{http://a9.com/-/spec/opensearch/1.1/}totalResults").text = str(count)
    for index in range(count):
        entry = copy.deepcopy(template)
        paper_id = f"2608.{16000 + index}v1"
        entry.find("atom:id", NS).text = "http://arxiv.org/abs/" + paper_id
        entry.find("atom:title", NS).text = "Training paper " + paper_id
        root.append(entry)
    path = data_dir / name
    path.write_bytes(ET.tostring(root, encoding="utf-8", xml_declaration=True))
    return [path]


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    migrate(tmp_path / "arxiv_daily.json")
    monkeypatch.setattr(pipeline, "PaperRetriever", _Retriever)
    return tmp_path


def _record(data_dir, result):
    with closing(open_state(data_dir / "assistant_state.db")) as conn:
        return get_run(conn, result["recommend_run_id"])


def test_two_days_save_each_stage_exclude_seen_and_advance_carryover(data_dir, monkeypatch):
    progress = _Progress()
    first = pipeline.run_day(DAY, data_dir=data_dir, client=StreamClient(), budget_tokens=100000,
                             notes=False, pool_pages=_pages(data_dir, "first.xml", 30), progress=progress.tick)
    record = _record(data_dir, first)
    assert record["status"] == "ok"
    for field in ("config_json", "pool_json", "recall_json", "scores_json", "selection_json", "tokens_json"):
        assert record[field]
    assert record["started_at"] and record["finished_at"]
    assert {item["matched_query_tag"] for item in record["scores_json"]["scores"].values()} == {"query:rl"}
    assert len(record["selection_json"]["carryover_out"]) == 5
    assert len(first["papers"]) == 25
    assert first["status"] == "ok" and first["pipeline"] == "recommend"
    assert "向量腿没跑：" in first["reason"] and "只用关键词检索" in first["reason"]
    assert first == record["selection_json"]["result"]
    assert first["scan_id"] is None
    for paper in first["papers"]:
        assert {"id", "title", "url", "authors", "categories", "summary", "sub", "analysis", "score", "tier"} <= paper.keys()
        assert paper["id"].startswith("arxiv:")
        assert paper["sub"] == "RL"
        assert paper["analysis"]["relevance"] == "高度相关"
    assert all(event[0] in {"scanning", "analyzing", "persisting"} for event in progress.events)
    assert not (data_dir / "daily_papers.json").exists()
    # load_result 只负责读；测试自行写结果文件，不让流水线承担旧扫描的持久化职责。
    result_path = data_dir / "result.json"
    result_path.write_text(json.dumps(first), encoding="utf-8")
    monkeypatch.setattr(daily_papers, "store_path", partial(Path, result_path))
    assert daily_papers.load_result() == first
    second = pipeline.run_day(date(2026, 8, 18), data_dir=data_dir, client=StreamClient(), budget_tokens=100000,
                              notes=False, pool_pages=_pages(data_dir, "second.xml", 3))
    second_record = _record(data_dir, second)
    first_ids = {paper["id"] for paper in first["papers"]}
    assert not first_ids & {paper["id"] for paper in second["papers"]}
    carried_ids = {paper["id"] for paper in record["selection_json"]["carryover_out"]}
    assert {paper["id"] for paper in second_record["selection_json"]["deep_dive"]} == carried_ids
    assert all(paper["selection_source"] == "carryover_cache"
               for paper in second_record["selection_json"]["deep_dive"])


def test_notes_limit_failures_and_supplement_skip_existing(data_dir, monkeypatch):
    text = _Text(bad_id="2608.16001v1")
    monkeypatch.setattr(pipeline.fulltext, "get_text", text.get_text)
    client = StreamClient()
    result = pipeline.run_day(DAY, data_dir=data_dir, client=client, budget_tokens=100000,
                              notes=True, deep_dive_limit=1, pool_pages=_pages(data_dir, "notes.xml"))
    record = _record(data_dir, result)
    assert record["status"] == "partial"
    assert record["notes_json"]["papers"]["2608.16001v1"]["fulltext"]["status"] == "error"
    with closing(open_state(data_dir / "assistant_state.db")) as conn:
        assert conn.execute("SELECT COUNT(*) FROM paper_notes WHERE kind='four-part'").fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM paper_notes WHERE kind='deep-dive'").fetchone()[0] == 1
    text.bad_id = None
    supplemented = pipeline.supplement_notes(record["run_id"], data_dir=data_dir, client=client,
                                              budget_tokens=100000, deep_dive_limit=1)
    assert _record(data_dir, supplemented)["status"] == "partial"
    assert supplemented["partial"] is True
    before = len(client.requests)
    pipeline.supplement_notes(record["run_id"], data_dir=data_dir, client=client,
                               budget_tokens=100000, deep_dive_limit=1)
    assert len(client.requests) == before
    with closing(open_state(data_dir / "assistant_state.db")) as conn:
        assert conn.execute("SELECT COUNT(*) FROM paper_notes WHERE kind='four-part'").fetchone()[0] == 3
        assert conn.execute("SELECT COUNT(*) FROM paper_notes WHERE kind='deep-dive'").fetchone()[0] == 1
    assert all(root == data_dir / "papers" for root in text.roots)


def test_supplement_keeps_empty_budget_stopped_run_out_of_history(data_dir):
    client = StreamClient()
    result = pipeline.run_day(DAY, data_dir=data_dir, client=client, budget_tokens=0,
                              notes=False, pool_pages=_pages(data_dir, "empty-budget.xml"))
    record = _record(data_dir, result)
    assert record["status"] == "budget_stopped"
    assert record["scores_json"]["scores"] == {}
    assert result["papers"] == []
    supplemented = pipeline.supplement_notes(record["run_id"], data_dir=data_dir, client=client,
                                              budget_tokens=100000)
    assert _record(data_dir, supplemented)["status"] == "budget_stopped"
    assert supplemented["status"] == "stopped"
    assert client.requests == []
    with closing(open_state(data_dir / "assistant_state.db")) as conn:
        assert previous_runs(conn, date(2026, 8, 18)) == []


@pytest.mark.parametrize(("original", "expected"), [
    ("ok", "ok"), ("partial", "partial"), ("budget_stopped", "budget_stopped"),
    ("stopped", "stopped"), ("error", "error"), ("running", "error"),
])
def test_supplement_writes_selected_notes_without_upgrading_run(data_dir, monkeypatch, original, expected):
    monkeypatch.setattr(pipeline.fulltext, "get_text", _Text().get_text)
    client = StreamClient()
    result = pipeline.run_day(DAY, data_dir=data_dir, client=client, budget_tokens=100000,
                              notes=False, pool_pages=_pages(data_dir, "supplement.xml"))
    run_id = result["recommend_run_id"]
    with closing(open_state(data_dir / "assistant_state.db")) as conn:
        update_run(conn, run_id, status=original, error="已有中断说明" if original == "running" else None)
    supplemented = pipeline.supplement_notes(run_id, data_dir=data_dir, client=client,
                                              budget_tokens=100000)
    record = _record(data_dir, supplemented)
    assert record["status"] == expected
    assert record["notes_json"]["status"] == "ok"
    assert len(record["notes_json"]["papers"]) == 3
    with closing(open_state(data_dir / "assistant_state.db")) as conn:
        assert conn.execute("SELECT COUNT(*) FROM paper_notes").fetchone()[0] == 6
        eligible = [item["run_id"] for item in previous_runs(conn, date(2026, 8, 18))]
        assert eligible == ([run_id] if expected in ("ok", "partial") else [])
    if original == "running":
        assert "running" in supplemented["reason"]
        assert "未正常结束" in supplemented["reason"]
        assert "已有中断说明" in supplemented["reason"]


@pytest.mark.parametrize(("original", "expected"), [
    ("ok", "budget_stopped"), ("error", "error"),
])
def test_supplement_budget_exceeded_preserves_worse_status(data_dir, monkeypatch, original, expected):
    monkeypatch.setattr(pipeline.fulltext, "get_text", _Text().get_text)
    client = StreamClient()
    result = pipeline.run_day(DAY, data_dir=data_dir, client=client, budget_tokens=100000,
                              notes=False, pool_pages=_pages(data_dir, "supplement-budget.xml"))
    record = _record(data_dir, result)
    with closing(open_state(data_dir / "assistant_state.db")) as conn:
        update_run(conn, record["run_id"], status=original)
    before = len(client.requests)
    supplemented = pipeline.supplement_notes(record["run_id"], data_dir=data_dir, client=client,
                                              budget_tokens=record["config_json"]["budget_used_tokens"])
    updated = _record(data_dir, supplemented)
    assert updated["notes_json"]["status"] == "budget_stopped"
    assert updated["status"] == expected
    assert len(client.requests) == before
    with closing(open_state(data_dir / "assistant_state.db")) as conn:
        assert previous_runs(conn, date(2026, 8, 18)) == []


def test_budget_stops_before_third_batch_and_keeps_first_two(data_dir, monkeypatch):
    # 固定串行只为精确验证第三批闸门；生产并发允许已在途请求完成。
    monkeypatch.setattr(pipeline.rank, "score", partial(rank.score, concurrency=1))
    result = pipeline.run_day(DAY, data_dir=data_dir, client=StreamClient(), budget_tokens=30,
                              notes=True, pool_pages=_pages(data_dir, "budget.xml", 25))
    record = _record(data_dir, result)
    assert record["status"] == "budget_stopped"
    assert len(record["scores_json"]["scores"]) == 20
    assert result["papers"] and result["partial"] and result["status"] == "stopped"
    assert record["tokens_json"]["rank"]["calls"] == 2
    assert not record["notes_json"]


def test_budget_during_notes_stops_all_later_calls(data_dir, monkeypatch):
    monkeypatch.setattr(pipeline.fulltext, "get_text", _Text().get_text)
    client = StreamClient()
    result = pipeline.run_day(DAY, data_dir=data_dir, client=client, budget_tokens=15,
                              notes=True, pool_pages=_pages(data_dir, "note-budget.xml"))
    record = _record(data_dir, result)
    assert record["status"] == "budget_stopped"
    assert len(result["papers"]) == 3
    assert len(client.requests) == 1
    assert record["notes_json"]["status"] == "budget_stopped"
    assert len(record["notes_json"]["papers"]) == 1


def test_stop_between_batches_keeps_completed_scores(data_dir, monkeypatch):
    monkeypatch.setattr(pipeline.rank, "score", partial(rank.score, concurrency=1))
    event = threading.Event()
    result = pipeline.run_day(DAY, data_dir=data_dir,
                              client=StreamClient(stop_event=event, stop_after=1), budget_tokens=100000,
                              notes=False, stop_event=event, pool_pages=_pages(data_dir, "stop.xml", 25))
    record = _record(data_dir, result)
    assert record["status"] == "stopped"
    assert len(record["scores_json"]["scores"]) == 10
    assert len(result["papers"]) == 10


def test_same_day_pool_cached_and_no_subscription_result(data_dir, tmp_path):
    pages = _pages(data_dir, "cached.xml")
    first = pipeline.run_day(DAY, data_dir=data_dir, client=StreamClient(), budget_tokens=100000,
                             notes=False, pool_pages=pages)
    second = pipeline.run_day(DAY, data_dir=data_dir, client=StreamClient(), budget_tokens=100000,
                              notes=False, pool_pages=pages)
    assert _record(data_dir, first)["pool_json"]["fetched_at"] == _record(data_dir, second)["pool_json"]["fetched_at"]
    with closing(connect(str(data_dir / "papers.db"))) as conn:
        assert conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0] == 3
    result = pipeline.run_day(DAY, data_dir=tmp_path / "empty", client=StreamClient(), budget_tokens=100)
    assert result["status"] == "no_subscription" and not result["papers"]


def test_previous_runs_latest_eligible_per_day_and_partial_update(tmp_path):
    with closing(open_state(tmp_path / "state.db")) as conn:
        first = start_run(conn, DAY, {"x": 1})
        update_run(conn, first, status="ok", selection_json={"deep_dive": []})
        later = start_run(conn, DAY)
        update_run(conn, later, status="partial", scores_json={"scores": {"p": {"score": 8}}})
        broken = start_run(conn, DAY)
        update_run(conn, broken, status="error")
        future = start_run(conn, date(2026, 8, 19))
        update_run(conn, future, status="ok")
        assert [record["run_id"] for record in previous_runs(conn, date(2026, 8, 18))] == [later]
        assert get_run(conn, first)["config_json"] == {"x": 1}
        assert get_run(conn, later)["scores_json"]["scores"]["p"]["score"] == 8
        with pytest.raises(ValueError):
            update_run(conn, later, invalid_column=1)
        with pytest.raises(ValueError):
            update_run(conn, later, status="invalid")


def test_selection_can_be_replayed_from_saved_stages(data_dir):
    result = pipeline.run_day(DAY, data_dir=data_dir, client=StreamClient(), budget_tokens=100000,
                              notes=False, pool_pages=_pages(data_dir, "replay.xml", 30))
    record = _record(data_dir, result)
    with closing(connect(str(data_dir / "papers.db"))) as conn:
        papers = pipeline._load_papers(conn, record["recall_json"]["candidates"])
    replayed = pipeline.select(pipeline.build_scored(papers, record["scores_json"]["scores"]),
                               carryover=[], seen_ids=set(), tag_count=len(record["config_json"]["profiles"]))
    assert replayed == {key: value for key, value in record["selection_json"].items() if key != "result"}


def test_cli_run_does_not_print_or_persist_key(data_dir, monkeypatch, capsys):
    from recommend import __main__ as command
    client = StreamClient()
    monkeypatch.setattr(command, "LLMClient", partial(_client_factory, client))
    key_path = data_dir / "secret.key"
    secret = "fake-known-key-must-stay-in-memory"
    key_path.write_text("  " + secret + "\n", encoding="utf-8")
    pages = _pages(data_dir, "cli.xml")
    cli(["run", "--day", DAY.isoformat(), "--data-dir", str(data_dir), "--no-notes",
         "--pool-pages", str(pages[0]), "--budget-tokens", "100000", "--base-url", "http://unused/v1",
         "--model", client.model, "--api-key-file", str(key_path)])
    output = capsys.readouterr()
    assert secret not in output.out + output.err
    assert "池 3 篇" in output.out and "run_id=" in output.out
    result_path, = (data_dir / "recommend_runs").glob("*.json")
    assert secret not in result_path.read_text(encoding="utf-8")
    with closing(open_state(data_dir / "assistant_state.db")) as conn:
        records = list(conn.iterdump())
        assert secret not in "\n".join(records)


def _client_factory(client, *, base_url, api_key, model):
    assert api_key == "fake-known-key-must-stay-in-memory"
    return client


def test_run_day_uses_explicit_profile_config(data_dir):
    original_path = data_dir / "arxiv_daily.json"
    config = json.loads(original_path.read_text(encoding="utf-8"))
    config["subscriptions"] = {"intervention": config["subscriptions"]["intervention"]}
    custom_path = data_dir / "custom-profiles.json"
    custom_path.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
    result = pipeline.run_day(DAY, data_dir=data_dir, config_path=custom_path,
                              client=StreamClient(), budget_tokens=100000, notes=False,
                              pool_pages=_pages(data_dir, "custom-config.xml"))
    record = _record(data_dir, result)
    assert record["status"] == "ok"
    assert [profile["tag"] for profile in record["config_json"]["profiles"]] == ["intervention"]
    assert [subscription["name"] for subscription in result["subs"]] == ["intervention"]
    assert result["papers"] and all(paper["sub"] == "intervention" for paper in result["papers"])
    assert len(json.loads(original_path.read_text(encoding="utf-8"))["subscriptions"]) == 5
