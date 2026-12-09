import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
from itertools import groupby

import pytest

from app.backend.project_directions import DirectionStore
from app.backend.research_projects import ProjectStore
from core import quota_knowledge
from core.quota_command_center import probe_minimax_live
from db import arxiv_source, connect
from scripts.quota import minimax_quota_daemon as daemon
from scripts.quota import nightly_paper_ingest as nightly
from scripts.quota.quota_tracks_max_yield import NIGHTLY_LENSES, NIGHTLY_SYNTHESIS


def profile(tag, query, *, description="", exclude=()):
    return dict(tag=tag, description=description or query, categories=["cs.AI"],
                lanes=[dict(query_en=query)], exclude=list(exclude))


def paper(aid, title, abstract="", published="2025-01-02"):
    return dict(arxiv_id=aid, title=title, published=published,
                abstract=abstract or title, authors=["Test Author"])


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("测试不可访问网络或启动 MiniMax")

    monkeypatch.setattr("skills.research.arxiv_search.run", unexpected)
    monkeypatch.setattr(arxiv_source, "_http_get", unexpected)
    monkeypatch.setattr(daemon.subprocess, "Popen", unexpected)
    daemon.STOP_EVENT.clear()
    yield
    daemon.STOP_EVENT.clear()


@pytest.fixture
def library(tmp_path):
    data, out = tmp_path / "data", tmp_path / "out"
    directions = [
        profile("urban", "urban 3D building reconstruction", exclude=["medical imaging"]),
        profile("game", "Factorio automation planning"),
    ]
    store = ProjectStore(data / "research_projects.db")
    with store.connection() as conn:
        DirectionStore._prepare(conn)
        for index, direction in enumerate(directions):
            pid = f"pr{index}"
            conn.execute(
                "INSERT INTO research_projects(id,title,objective,stage,status,revision,created_at,updated_at,request_hash) "
                "VALUES (?,?,?,'research','active',1,?,?,?)",
                (pid, direction["tag"], direction["description"], index, index, pid),
            )
            conn.execute(
                "INSERT INTO project_directions(project_id,version,status,body,source,created_at) "
                "VALUES (?,1,'active',?,'user',?)",
                (pid, json.dumps({"directions": [direction]}), index),
            )
    with closing(connect(str(data / "papers.db"))) as conn, conn:
        conn.execute("INSERT INTO papers(id,title,abstract,year) VALUES "
                     "('arxiv:2501.00001v1','Old building paper','existing urban reconstruction',2025),"
                     "('manual-title','Urban 3D Building Duplicate','existing',2025)")
    return data, out


def test_expand_keeps_all_originals_and_preserves_phrases():
    first = "3D building reconstruction from incomplete point cloud with visual feedback"
    second = "Learning world model for Factorio game agent with spatial memory"
    direction = profile("test", f" {first} ")
    direction["lanes"] += [{"query_en": second}, {"query_en": first.upper()}]
    queries = nightly.expand_queries_for_profile(direction)
    assert queries[:2] == [first, second]
    assert "3D building reconstruction" in queries
    assert any("point cloud" in query for query in queries[2:])
    assert any("world model" in query for query in queries[2:])
    assert len(queries) <= 8
    assert all(2 <= len(query.split()) <= 4 for query in queries[2:])
    assert len({query.casefold() for query in queries}) == len(queries)


def test_score_weights_distinct_terms_filters_and_recency():
    direction = profile("urban", "urban 3D building reconstruction", exclude=["medical imaging"])
    recent = f"{datetime.now().year}-01-01"
    matching = paper("1", "Urban 3D", "Urban building reconstruction", recent)
    assert nightly.score_paper_for_profile(matching, direction) == (
        True, 6.5, ["3d", "urban", "building", "reconstruction"],
    )
    assert nightly.score_paper_for_profile(
        paper("1", "An unrelated title", "Urban building"), direction,
    )[0] is False
    assert nightly.score_paper_for_profile(paper("1", "Learning Methods", "Neural approach"), direction)[0] is False
    assert nightly.score_paper_for_profile(
        paper("1", "Urban 3D medical IMAGING"), direction,
    ) == (False, 0.0, ["excluded:medical imaging"])
    assert nightly.score_paper_for_profile(paper("1", "Factorio"), profile("one", "Factorio"))[0]


def test_ingest_round_robin_fulltext_attachment_and_daily_idempotency(library, monkeypatch):
    data, out = library
    queries, downloads, canonical = [], [], []
    real_ingest = arxiv_source.ingest_arxiv

    def search(query, *, categories, max_results):
        assert categories == ["cs.AI"] and max_results == 8
        queries.append(query)
        if query.startswith("urban"):
            return [
                paper("2501.00001v2", "Urban 3D Building Reconstruction v2"),
                paper("2501.00002", " urban  3D building DUPLICATE "),
                paper("2501.00003", "Urban 3D Building Reconstruction Atlas"),
                paper("2501.00003v2", "Urban Building Reconstruction"),
                paper("2501.00004", "Urban Building Study"),
                paper("2501.00005", "Medical imaging for urban building reconstruction"),
            ]
        return [paper("2501.00101", "Factorio Automation Planning"),
                paper("2501.00102", "Factorio Planning for Logistics")]

    def download(url):
        downloads.append(url)
        if "00101" in url:
            raise OSError("模拟全文不可用")
        return b"%PDF fixture"

    def ingest(conn, selected, *, fulltexts, embed):
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 30000
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        canonical.append(([p["arxiv_id"] for p in selected], set(fulltexts), embed))
        return real_ingest(conn, selected, fulltexts=fulltexts, embed=embed)

    monkeypatch.setattr(arxiv_source, "extract_pdf_text", lambda _: "AtlasFulltext evidence. " * 50)
    monkeypatch.setattr(arxiv_source, "ingest_arxiv", ingest)
    kwargs = dict(max_new_papers=2, today="2026-10-01", window_id=3, arxiv_runner=search, http_get=download)
    result = nightly.run_nightly_ingest(data, out, **kwargs)
    assert result["status"] == "ok" and result["ingested_ids"] == ["2501.00003", "2501.00101"]
    assert result["ingested_count"] == 2 and result["fulltext_count"] == 1
    assert canonical == [(["2501.00003", "2501.00101"], {"2501.00003"}, False)]
    assert len(downloads) == len(queries) == 2
    assert result["errors"][0]["arxiv_id"] == "2501.00101"
    with closing(connect(str(data / "papers.db"))) as conn:
        assert conn.execute("SELECT count(*) FROM papers").fetchone()[0] == 4
        assert "AtlasFulltext" in conn.execute(
            "SELECT text FROM chunks WHERE paper_id='2501.00003' LIMIT 1",
        ).fetchone()[0]
    with ProjectStore(data / "research_projects.db").connection() as conn:
        assert [tuple(row) for row in conn.execute(
            "SELECT project_id,paper_id,reading_status,state FROM project_papers ORDER BY project_id",
        )] == [("pr0", "2501.00003", "unread", "active"), ("pr1", "2501.00101", "unread", "active")]
        assert [row[0] for row in conn.execute("SELECT revision FROM research_projects ORDER BY id")] == [2, 2]
        assert "【自动拉取 2026-10-01】方向：urban｜命中：" in conn.execute(
            "SELECT note FROM project_papers WHERE project_id='pr0'",
        ).fetchone()[0]
    assert "Reconstruction Atlas" in (out / result["report_path"]).read_text()
    state = nightly.read_ingest_state(out)
    assert state["last_ingest_date"] == "2026-10-01" and state["window_id"] == 3
    assert nightly.run_nightly_ingest(data, out, **kwargs)["status"] == "skipped_already_done_today"
    assert len(queries) == 2
    forced = nightly.run_nightly_ingest(data, out, force=True, **kwargs)
    assert set(forced["ingested_ids"]) == {"2501.00003", "2501.00101", "2501.00004", "2501.00102"}
    assert canonical[1][0] == ["2501.00004", "2501.00102"]
    assert quota_knowledge.search_knowledge(
        "Atlas", track="nightly_ingest", db_path=data / "quota_knowledge.db",
    )["results"][0]["rel_path"] == result["report_path"]
    assert probe_minimax_live(out)["nightly_ingest"] == nightly.read_ingest_state(out)
    assert probe_minimax_live(out)["nightly_ingest_window"] == "19:00–23:59"


def test_partial_failure_recovers_attachments(library, monkeypatch):
    data, out = library
    options = dict(max_new_papers=1, today="2026-10-01", download_fulltext=False,
                   arxiv_runner=lambda *args, **kwargs: [paper("2501.00888", "Urban building reconstruction")])
    with monkeypatch.context() as patch:
        def fail(*args):
            raise OSError("模拟论文库提交后的项目库写入中断")

        patch.setattr(nightly, "_attach", fail)
        with pytest.raises(OSError):
            nightly.run_nightly_ingest(data, out, **options)
    result = nightly.run_nightly_ingest(data, out, **options)
    assert result["status"] == "skipped_already_done_today" and result["ingested_ids"] == ["2501.00888"]
    with ProjectStore(data / "research_projects.db").connection() as conn:
        assert conn.execute("SELECT count(*) FROM project_papers").fetchone()[0] == 1
        assert conn.execute("SELECT revision FROM research_projects WHERE id='pr0'").fetchone()[0] == 2


def local_ts(hour):
    return datetime(2026, 10, 1, hour, 30).timestamp()


@pytest.mark.parametrize(("spec", "hour", "expected"), [
    ("19-23", 19, True), ("19-23", 23, True), ("19-23", 0, False),
    ("22-2", 23, True), ("22-2", 2, True), ("22-2", 3, False), ("off", 20, False),
])
def test_hours(spec, hour, expected):
    assert daemon.in_nightly_ingest_window(local_ts(hour), spec) is expected


def test_cli_defaults_and_validation():
    assert daemon.parse_args([]).nightly_ingest_window == "off"
    assert daemon.parse_args(["--cache-mode", "ultra"]).nightly_ingest_window == "off"
    args = daemon.parse_args(["--cache-mode", "max_yield"])
    assert (args.nightly_ingest_window, args.nightly_ingest_max_papers) == ("19-23", 24)
    for flags in (["--nightly-ingest-window", "19-24"], ["--nightly-ingest-window", "n/a"],
                  ["--nightly-ingest-max-papers", "-1"]):
        with pytest.raises(SystemExit):
            daemon.parse_args(flags)


@pytest.mark.parametrize(("hour", "fails", "called"), [(20, False, True), (13, False, False), (20, True, True)])
def test_drain_runs_ingest_once_and_survives_failure(library, monkeypatch, caplog, hour, fails, called):
    data, out = library
    args = daemon.parse_args(["--cache-mode", "max_yield", "--max-tasks-per-window", "1",
                              "--nightly-ingest-max-papers", "4", "--workers", "1"])
    queue = daemon.ResearchTaskQueue(data, out_dir=out, cache_mode=args.cache_mode)
    store = daemon.RunStore(out, 18_000)
    store.state.window_started_ts = local_ts(hour)
    store.state.tasks_finished = 1
    worker = daemon.QuotaDaemon(args, daemon.McodeRunner("unused"), store, queue)
    calls = []

    def ingest(*args, **kwargs):
        calls.append((args, kwargs))
        if fails:
            raise RuntimeError("模拟离线")
        return {"status": "no_active_profiles"}

    monkeypatch.setattr(nightly, "run_nightly_ingest", ingest)
    with ThreadPoolExecutor(max_workers=1) as pool:
        worker._drain(pool)
        worker._drain(pool)
    assert calls == ([((data, out), dict(max_new_papers=4, window_id=store.state.window_id))] if called else [])
    assert ("夜间新论文入库失败" in caplog.text) is fails
    assert store.state.completion_reason == "task_limit"


def test_nightly_queue_orders_notes_and_reuses_sticky_synthesis_corpus(library):
    data, out = library
    store = daemon.RunStore(out, 18_000)
    fresh = "2501.00888"
    result = nightly.run_nightly_ingest(
        data, out, max_new_papers=1, window_id=store.state.window_id, download_fulltext=False,
        arxiv_runner=lambda *args, **kwargs: [paper(fresh, "Urban building reconstruction Atlas")],
    )
    with ProjectStore(data / "research_projects.db").connection() as conn:
        conn.execute("INSERT INTO project_papers VALUES ('pr0','arxiv:2501.00001v1','Core','','read','active',0,0)")
    queue = daemon.ResearchTaskQueue(data, out_dir=out, cache_mode="max_yield",
                                     repo_root=data, ultra_bundle_chars=980_000)
    tasks = list(queue.tasks(store.state.window_id, {}, set()))
    assert [t.track for t in tasks[:8]] == ["four_part_backfill", "project_paper_deep_dive", *([NIGHTLY_SYNTHESIS] * 6)]
    assert [t.note_paper_id for t in tasks[:2]] == [fresh, fresh]
    lenses = tasks[2:8]
    assert len(list(groupby(lenses, key=lambda task: task.cache_group))) == 1
    assert all(t.paper_ids == (fresh, "arxiv:2501.00001v1") for t in lenses)
    assert [t.path.rsplit("/", 1)[1] for t in lenses] == [
        f"{index:02d}_{lens}.md" for index, (lens, *_) in enumerate(NIGHTLY_LENSES, 1)
    ]
    first, _, papers = queue.prepare_for_session(lenses[0], loaded_sources=set(), loaded_papers=set())
    later, _, added = queue.prepare_for_session(lenses[1], loaded_sources=set(), loaded_papers=papers)
    assert "Urban building reconstruction Atlas" in first.prompt and "Old building paper" in first.prompt
    assert "复用首轮文献包" in later.prompt and "Old building paper" not in later.prompt and not added
    assert "400–650 tokens" in later.prompt
    output = daemon.CallResult("ok", "AtlasLensEvidence")
    store.deliver(lenses[0], first, daemon.MODELS[0], output, queue, write_db=True)
    store.dashboard(daemon.MODELS)
    assert f"夜间新论文专窗：{result['date']} 新增 1 篇（全文 0 篇）" in (out / "DASHBOARD.md").read_text()
    indexed = quota_knowledge.search_knowledge(
        "AtlasLensEvidence", track="nightly_ingest", quota_dir=out, db_path=data / "quota_knowledge.db",
        auto_sync=True,
    )
    assert [hit["rel_path"] for hit in indexed["results"]] == [lenses[0].path]


def test_nightly_drain_persists_notes_before_running_six_lenses(library, monkeypatch):
    from reading.four_part import REQUIRED

    data, out = library
    args = daemon.parse_args(["--cache-mode", "max_yield", "--workers", "2", "--max-tasks-per-window", "8"])
    queue = daemon.ResearchTaskQueue(data, out_dir=out, cache_mode=args.cache_mode, repo_root=data)
    store = daemon.RunStore(out, 18_000)
    store.state.window_started_ts = local_ts(20)
    run_ingest = nightly.run_nightly_ingest
    fresh = "2501.00888"
    ingest_calls = []

    def ingest(data, out, **options):
        ingest_calls.append(options)
        return run_ingest(data, out, **options, download_fulltext=False,
                          arxiv_runner=lambda *args, **kwargs: [paper(fresh, "Urban building reconstruction")])

    monkeypatch.setattr(nightly, "run_nightly_ingest", ingest)
    calls = []

    class Runner:
        def call(self, model, prompt, effort, *, track, project_id, session_id, cwd):
            calls.append((track, session_id, cwd))
            if track == "four_part_backfill":
                body = json.dumps({key: f"{key} 的论文证据" for key in REQUIRED})
            elif track == "project_paper_deep_dive":
                assert queue._noted_papers("four-part") == {fresh}
                body = "UrbanDeepDiveEvidence"
            else:
                assert track == NIGHTLY_SYNTHESIS and project_id == "pr0"
                assert queue._noted_papers("deep-dive") == {fresh}
                body = "UrbanTriageEvidence"
            return daemon.CallResult("ok", body, session_id=cwd)

    worker = daemon.QuotaDaemon(args, Runner(), store, queue)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            worker._drain(pool)
    finally:
        for manager in worker.worker_sessions:
            manager.close()
    assert len(ingest_calls) == 1
    assert [track for track, _, _ in calls] == [
        "four_part_backfill", "project_paper_deep_dive", *([NIGHTLY_SYNTHESIS] * 6),
    ]
    assert calls[2][1] == "" and all(session_id == calls[2][2] for _, session_id, _ in calls[3:])
    assert len(list((out / "deep_dives").glob("*.md"))) == 1
    assert len(list((out / "nightly_ingests").glob("*/*.md"))) == 6
    indexed = quota_knowledge.search_knowledge("UrbanTriageEvidence", track="nightly_ingest",
                                               db_path=data / "quota_knowledge.db")
    assert len(indexed["results"]) == 6


def test_failed_query_does_not_block_shared_paper_attachment(library):
    data, out = library
    shared = paper("2501.00888", "Urban building reconstruction for Factorio automation planning")
    attempts = []

    def search(query, **kwargs):
        attempts.append(query)
        if len(attempts) == 1:
            raise TimeoutError("模拟某条检索式超时")
        return [shared]

    with ProjectStore(data / "research_projects.db").connection() as conn:
        row = conn.execute("SELECT body FROM project_directions WHERE project_id='pr0'").fetchone()
        body = json.loads(row[0])
        body["directions"][0]["lanes"].append({"query_en": "building reconstruction"})
        conn.execute("UPDATE project_directions SET body=? WHERE project_id='pr0'", (json.dumps(body),))
    result = nightly.run_nightly_ingest(data, out, arxiv_runner=search, download_fulltext=False)
    assert attempts == ["urban 3D building reconstruction", "Factorio automation planning", "building reconstruction"]
    assert result["ingested_count"] == 1
    assert result["errors"] == [{"query": attempts[0], "error": "TimeoutError"}]
    assert [(p["project_id"], p["matched_query"]) for p in result["ingested_papers"]] == [
        ("pr0", attempts[2]), ("pr1", attempts[1]),
    ]


def test_read_charter_nightly_policy(tmp_path):
    path = tmp_path / "quota_command_center.json"
    assert daemon.read_charter_nightly_policy(tmp_path) == (None, None)
    for saved, expected in [
        ('{', (None, None)),
        ('{"charter": []}', (None, None)),
        ('{"charter": {"custom_focus": "test"}}', (None, None)),
        ('{"charter": {"nightly_ingest_enabled": true, "nightly_ingest_window": " 20-23 ", '
         '"nightly_ingest_max_papers": 9}}', ("20-23", 9)),
        ('{"charter": {"nightly_ingest_enabled": false}}', ("off", None)),
        ('{"charter": {"nightly_ingest_window": "25-26", "nightly_ingest_max_papers": true}}', (None, None)),
    ]:
        path.write_text(saved, encoding="utf-8")
        assert daemon.read_charter_nightly_policy(tmp_path) == expected


def test_nightly_daemon_reloads_charter_and_respects_explicit_off(library, monkeypatch):
    data, out = library
    args = daemon.parse_args(["--cache-mode", "max_yield", "--workers", "1"])
    queue = daemon.ResearchTaskQueue(data, out_dir=out, cache_mode=args.cache_mode)
    store = daemon.RunStore(out, 18_000)
    worker = daemon.QuotaDaemon(args, daemon.McodeRunner("unused"), store, queue)
    store.state.window_started_ts = local_ts(20)
    calls = []

    def ingest(data_dir, out_dir, *, max_new_papers, window_id):
        calls.append(max_new_papers)
        return {"status": "ok"}

    monkeypatch.setattr(nightly, "run_nightly_ingest", ingest)
    path = data / "quota_command_center.json"
    for enabled, hours, limit, expected in [
        (True, "21-23", 7, []),
        (True, "20-23", 7, [7]),
        (True, "20-23", 11, [7, 11]),
        (False, "20-23", 13, [7, 11]),
    ]:
        path.write_text(json.dumps({"charter": dict(
            nightly_ingest_enabled=enabled, nightly_ingest_window=hours, nightly_ingest_max_papers=limit,
        )}), encoding="utf-8")
        store.state.window_id += 1
        worker._maybe_run_nightly_ingest()
        assert calls == expected
    path.write_text('{"charter": {"nightly_ingest_window": "20-23"}}', encoding="utf-8")
    worker.args = daemon.parse_args(["--cache-mode", "max_yield", "--nightly-ingest-window", "off"])
    worker._maybe_run_nightly_ingest()
    assert not queue.nightly_window
    assert calls == [7, 11]
