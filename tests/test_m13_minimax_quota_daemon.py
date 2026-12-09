"""M13 回归。CLI、网络服务和信号触发后的子进程均使用替身。"""
from __future__ import annotations

import json
import os
import signal
import sqlite3
import subprocess
import threading
from collections import deque
from contextlib import closing
from pathlib import Path

import pytest

from mcp_server.state import add_note, connect_state
from scripts.quota import minimax_quota_daemon as m13
from skills.network import web_search

A, B = "minimax/MiniMax-M3.1-Flash", "minimax/MiniMax-M3"


@pytest.fixture(autouse=True)
def no_live_services(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("M13 测试不得调用真实 CLI 或网络")

    monkeypatch.setattr(m13.subprocess, "Popen", forbidden)
    monkeypatch.setattr(web_search, "run", forbidden)
    monkeypatch.setattr(m13, "record_usage", forbidden)
    monkeypatch.setattr(m13, "LAST_LAUNCH", float("-inf"))
    m13.STOP_EVENT.clear()
    yield
    m13.STOP_EVENT.clear()


@pytest.fixture
def library(tmp_path):
    data = tmp_path / "app-data ?#"
    data.mkdir()
    with closing(sqlite3.connect(data / "papers.db")) as conn, conn:
        conn.executescript("""
            CREATE TABLE papers(id TEXT PRIMARY KEY,title,abstract,year INTEGER,venue,url);
            CREATE TABLE chunks(paper_id,seq INTEGER,text);
            CREATE INDEX by_paper ON chunks(paper_id);
        """)
        for i, year in enumerate((2021, 2022, 2023, 2024, 2026, 2026, 2025, 2026)):
            conn.execute("INSERT INTO papers VALUES (?,?,?,?,?,?)",
                         (f"p{i}", f"Paper {i} on causal retrieval", f"Abstract {i} causal retrieval",
                          year, "ACL", f"https://example.org/p{i}"))
            if i != 7:
                conn.execute("INSERT INTO chunks VALUES (?,?,?)", (f"p{i}", 2, f"Later passage {i}"))
                conn.execute("INSERT INTO chunks VALUES (?,?,?)", (f"p{i}", 1, f"Original passage {i}\x00a = b\x01"))
        conn.execute("INSERT INTO chunks VALUES ('p5',3,?)", ("甲" * 35_000,))
    with closing(sqlite3.connect(data / "research_projects.db")) as conn, conn:
        conn.executescript("""
            CREATE TABLE research_projects(id TEXT PRIMARY KEY,title,objective,status);
            CREATE TABLE project_papers(project_id,paper_id,state);
            INSERT INTO research_projects VALUES ('pr1','Causal retrieval','Measure causal recall','active');
            INSERT INTO research_projects VALUES ('pr2','Archived','Old objective','archived');
            INSERT INTO project_papers VALUES ('pr1','p0','active'), ('pr1','p1','active'),
                ('pr1','p2','active'), ('pr1','p3','active'), ('pr1','p4','removed'),
                ('pr1','nonexistent','active'), ('pr2','p6','removed');
        """)
    with closing(connect_state(data / "assistant_state.db")) as db:
        add_note(db, "p1", "deep-dive", "User's own note", provenance={"run_id": "user"})
        add_note(db, "p4", "four-part", "Digest")
    return data


@pytest.fixture
def out(tmp_path):
    path = tmp_path / "out"
    path.mkdir()
    return path


def queue_for(library, *, web=False):
    return m13.ResearchTaskQueue(library, repo_root=library, disable_web_sweep=not web)


def stats_call():
    return m13.CallResult("ok", "## Evidence\n\nA grounded result.", m13.TokenUsage(11, 7, 5, 23, 2, True), 31)


def cli_args(library, out, *options):
    return ["run", "--data-dir", str(library), "--out-dir", str(out), "--disable-web-sweep", *options]


def json_file(path):
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize(("rc", "status", "stdout", "stderr", "expected"), [
    (1, "", "", "HTTP 402 Payment Required", "quota_exhausted"),
    (4, "failed", "", "已达到 Token Plan 用量上限：请升级 Token Plan 套餐或购买积分补充用量。 (2056). Retry after the connection recovers.", "quota_exhausted"),
    (402, "", "", "", "quota_exhausted"),
    (1, "insufficient_quota", "", "", "quota_exhausted"),
    (1, "", "quota_exceeded / credit_exhausted", "", "quota_exhausted"),
    (1, "", "", "usage_limit / limit_reached", "quota_exhausted"),
    (1, "", "", "Balance for this billing account is insufficient", "quota_exhausted"),
    (1, "", "", "out of credits", "quota_exhausted"),
    (1, "", "", "Quota will reset soon", "quota_exhausted"),
    (1, "", "", "Reached the 5-hour window", "quota_exhausted"),
    (1, "", "5 hour rolling budget", "", "quota_exhausted"),
    (1, "", "", "额度不足", "quota_exhausted"),
    (1, "", "", "配额达到上限", "quota_exhausted"),
    (1, "", "", "余额不足", "quota_exhausted"),
    (1, "", "", "用量已达上限", "quota_exhausted"),
    (1, "", "", "次数已用完", "quota_exhausted"),
    (1, "", "", "上限已达", "quota_exhausted"),
    (1, "error", "", "HTTP 429", "rate_limited"),
    (1, "", "HTTP 529", "", "rate_limited"),
    (529, "", "", "", "rate_limited"),
    (1, "", "", "请求过于频繁，触发限流", "rate_limited"),
    (1, "", "", "database is locked", "transient_lock"),
    (1, "", "sqlite_busy; retry after the connection recovers", "", "transient_lock"),
    (1, "timeout", "", "", "timeout"),
    (1, "", "", "operation timed out", "timeout"),
    (1, "", "", "bad request", "error"),
])
def test_failure_classification(rc, status, stdout, stderr, expected):
    assert m13.classify_mcode_failure(rc, status, stdout, stderr) == expected


@pytest.mark.parametrize("message", [
    "quota exceeded, try again in 2h 15m",
    "quota exceeded, try again in 2h15m",
    "quota exceeded, retry after 2 hours 15 minutes",
    "quota reset at 2026-11-30T12:15:00Z",
    '{"resetAt":"2026-11-30T12:15:00Z"}',
])
def test_reset_timestamp_and_duration(message):
    now = m13.parse_timestamp("2026-11-30T10:00:00Z")
    assert m13.parse_reset_estimate(message, now) == now + 8100
    assert m13.parse_reset_estimate("5-hour rolling budget reached", now) is None


def test_mcode_invocation_exact_tokens_and_analytics(tmp_path, monkeypatch):
    prompt = "真实论文材料" * 6000
    launches, telemetry = [], []

    class Finished:
        returncode = 0

        def communicate(self, *, input, timeout):
            assert input == prompt
            assert 0 < timeout <= 0.25
            return json.dumps({
                "status": "completed", "output": "Evidence about the 5-hour window",
                "durationMs": 123, "usage": {
                    "inputTokens": 20_000, "outputTokens": 55, "cacheReadTokens": 7_000,
                    "totalTokens": 27_123, "thoughtTokens": 33,
                },
            }), ""

    def popen(cmd, **kwargs):
        launches.append((cmd, kwargs))
        assert Path(kwargs["cwd"]).is_dir()
        assert not tuple(Path(kwargs["cwd"]).iterdir())
        return Finished()

    monkeypatch.setattr(m13.subprocess, "Popen", popen)
    monkeypatch.setattr(m13, "build_agent_env", lambda provider: {"PROVIDER": provider})
    monkeypatch.setattr(m13, "record_usage", lambda **kwargs: telemetry.append(kwargs))
    result = m13.McodeRunner("/fake/mcode", 150).call(A, prompt, "high", track="test", project_id="p")
    cmd, kwargs = launches[0]
    assert cmd == ["/fake/mcode", "exec", "--input", "-", "--model", A, "--mode", "lightweight",
                   "--permission", "off", "--max-steps", "1", "--effort", "high",
                   "--output-format", "json", "--timeout", "150s"]
    assert prompt not in cmd
    assert kwargs["env"] == {"PROVIDER": "minimax_code"}
    assert kwargs["stdin"] is kwargs["stdout"] is kwargs["stderr"] is subprocess.PIPE
    assert kwargs["start_new_session"] == (os.name != "nt")
    assert not Path(kwargs["cwd"]).exists()
    assert result.ok and result.output == "Evidence about the 5-hour window"
    assert result.duration_ms == 123
    assert result.usage == m13.TokenUsage(20_000, 55, 7_000, 27_123, 33, True)
    assert telemetry == [dict(
        caller_agent="minimax_quota_daemon", software_runtime="minimax_code", model_name=A,
        project_id="p", task_type="test", input_tokens=20_000, output_tokens=55, thinking_tokens=33,
        usage_source="exact_cli_json", latency_ms=123, status="ok",
    )]


@pytest.mark.parametrize("reason", ["timeout", "cancelled"])
def test_communicate_timeout_and_cancel_kill_process_group(monkeypatch, reason):
    now = [0.0]
    kill, telemetry, launches = [], [], []

    class Hanging:
        returncode = None
        stdin = stdout = stderr = None

        def communicate(self, *, input=None, timeout):
            if self.returncode is not None:
                return "", ""
            assert input == m13.PROBE_PROMPT
            now[0] += 31
            if reason == "cancelled":
                m13.STOP_EVENT.set()
            raise subprocess.TimeoutExpired("fake", timeout)

    proc = Hanging()

    def popen(cmd, **kwargs):
        launches.append(cmd)
        return proc

    def terminate(process):
        kill.append(process)
        process.returncode = -9

    monkeypatch.setattr(m13.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(m13.subprocess, "Popen", popen)
    monkeypatch.setattr(m13, "_kill_process_group", terminate)
    monkeypatch.setattr(m13, "record_usage", lambda **kw: telemetry.append(kw))
    result = m13.McodeRunner("mcode").call(A, m13.PROBE_PROMPT, "low", track=m13.PROBE)
    assert result.kind == reason
    assert launches[0][-5:] == ["low", "--output-format", "json", "--timeout", "30s"]
    assert kill == [proc]
    assert telemetry[0]["status"] == ("cancelled" if reason == "cancelled" else "error")


def test_telemetry_failure_is_contained(monkeypatch, caplog):
    def broken(**kwargs):
        raise RuntimeError("Authorization: Bearer never-print-me")

    class Finished:
        returncode = 0

        def communicate(self, **kwargs):
            return '{"status":"ok","output":"Research output"}', ""

    monkeypatch.setattr(m13, "record_usage", broken)
    monkeypatch.setattr(m13.subprocess, "Popen", lambda *args, **kwargs: Finished())
    assert m13.McodeRunner("mcode").call(A, "research", "medium", track="test").ok
    assert "never-print-me" not in caplog.text


def test_receipt_after_cli_banner_and_zero_exit_failure():
    receipt = m13.parse_mcode_result(
        0, 'mcode diagnostic\n{"status":"ok","output":"OK","durationMs":2}', "", 99,
    )
    assert receipt.ok and receipt.duration_ms == 2
    failed = m13.parse_mcode_result(0, '{"status":"failed","output":"partial"}', "529", 4)
    assert failed.kind == "rate_limited"
    runner = m13.McodeRunner("mcode")
    runner.model_available = lambda model: False
    result = runner.call(A, "research", "high", track="project_paper_deep_dive")
    assert result.kind == "model_unavailable" and not result.attempted


def test_real_database_priority_fulltext_notes_and_restart(library, out):
    queue = queue_for(library)
    paper_db = library / "papers.db"
    project_db = library / "research_projects.db"
    originals = {path: path.read_bytes() for path in (paper_db, project_db)}
    for path in originals:
        with m13.readonly_db(path) as db, pytest.raises(sqlite3.OperationalError, match="readonly"):
            db.execute("CREATE TABLE forbidden(id)")
            pytest.fail("read-only contract was bypassed")
    store = m13.RunStore(out, 18000)
    store.save()
    tasks = list(queue.tasks(1, store.completed, set()))
    assert [task.paper_ids for task in tasks[:6]] == [("p0",), ("p2",), ("p3",), ("p5",), ("p4",), ("p6",)]
    assert [task.track for task in tasks[:7]] == [
        "project_paper_deep_dive", "project_paper_deep_dive", "project_paper_deep_dive",
        "library_paper_deep_dive", "library_paper_deep_dive", "library_paper_deep_dive",
        "project_cross_synthesis",
    ]
    assert {task.profile for task in tasks if task.track == "project_cross_synthesis"} == {
        "literature_survey", "rebuttal_draft", "hypothesis_ideation",
    }
    project, library_task, synthesis = tasks[0], tasks[3], tasks[6]
    prepared = queue.prepare(project)
    assert "Measure causal recall" in prepared.prompt and "【原文/数据证据】" in prepared.prompt
    assert prepared.prompt.index("Original passage 0") < prepared.prompt.index("Later passage 0")
    assert "a = b" in prepared.prompt and "\x00" not in prepared.prompt
    assert prepared.note_input["chunks"] == 2 and not prepared.note_input["truncated"]
    library_prepared = queue.prepare(library_task)
    assert library_prepared.note_input["input_used"] == 32000 and library_prepared.note_input["truncated"]
    assert all(f"Original passage {i}" in queue.prepare(synthesis).prompt for i in range(4))

    store.deliver(project, prepared, A, stats_call(), queue, True)
    store.deliver(library_task, library_prepared, B, stats_call(), queue, False)
    with closing(sqlite3.connect(library / "assistant_state.db")) as db:
        content, provenance = db.execute("SELECT content,provenance_json FROM paper_notes "
                                         "WHERE paper_id='p0' AND kind='deep-dive'").fetchone()
        assert content == (out / project.path).read_text(encoding="utf-8")
        assert json.loads(provenance)["version"] == "deep-dive@m13-v1"
        assert db.execute("SELECT content FROM paper_notes WHERE paper_id='p1'").fetchone()[0] == "User's own note"
        assert db.execute("SELECT count(*) FROM paper_notes WHERE paper_id='p5'").fetchone()[0] == 0

    restarted = m13.RunStore(out, 18000)
    ids = {task.task_id for task in queue.tasks(2, restarted.completed, set())}
    assert project.task_id not in ids and library_task.task_id not in ids
    assert synthesis.task_id in ids
    assert all(path.read_bytes() == contents for path, contents in originals.items())


def test_frontier_sources_and_offline_fallback(library, monkeypatch):
    queue = queue_for(library, web=True)
    first = next(task for task in queue.tasks(1, {}, set()) if task.track == "frontier_web_sweep")
    second = next(task for task in queue.tasks(2, {first.task_id: {}}, set()) if task.track == "frontier_web_sweep")
    assert second.task_id != first.task_id and second.path.startswith("frontier_sweeps/W2_")

    def search(request):
        assert request.provider == "academic_fusion" and request.max_results == 8 and request.deadline_ms == 15000
        assert "Causal retrieval" in request.query
        return web_search.WebSearchOutput(ok=True, results=[
            {"url": "https://example.org/paper", "title": "Peer-reviewed article", "snippet": "Reported recall"},
            {"error": "offline"}, {"url": "javascript:example", "title": "Invalid URL"},
        ])

    monkeypatch.setattr(web_search, "run", search)
    prepared = queue.prepare(first)
    assert "[W1]" in prepared.prompt and "Reported recall" in prepared.prompt
    assert "[W1] <https://example.org/paper>" in prepared.source_appendix
    assert "javascript:" not in prepared.prompt

    def offline(request):
        raise OSError("offline")

    monkeypatch.setattr(web_search, "run", offline)
    prepared = queue.prepare(first)
    assert "联网检索无可用结果" in prepared.prompt
    assert not prepared.source_appendix


def test_tier_five_unique_cluster_sets_and_real_readonly_source(library, tmp_path):
    repo = tmp_path / "fixture-repo"
    (repo / "core").mkdir(parents=True)
    source = repo / "core" / "retrieval.py"
    source.write_text("def retrieval():\n    return 42\n", encoding="utf-8")
    queue = m13.ResearchTaskQueue(library, repo_root=repo, disable_web_sweep=True)
    tasks = list(queue.tasks(1, {}, set()))
    clusters = [task for task in tasks if task.task_id.startswith("cluster:")]
    audits = [task for task in tasks if task.task_id.startswith("audit:")]
    assert len(audits) == 3 and len(clusters) >= 2
    assert len({task.paper_ids for task in clusters}) == len(clusters)
    assert all(5 <= len(task.paper_ids) <= 8 for task in clusters)
    assert "def retrieval():" in queue.prepare(audits[0]).prompt
    assert "只提供防御性分析" in queue.prepare(audits[0]).prompt
    assert source.read_text(encoding="utf-8") == "def retrieval():\n    return 42\n"
    future = list(queue.tasks(2, {task.task_id: {} for task in clusters + audits}, set()))
    assert not ({task.task_id for task in future} & {task.task_id for task in clusters + audits})


def test_waterfall_two_windows_probes_and_status(library, out, monkeypatch, capsys):
    expected = deque([
        (A, "project_paper_deep_dive", "ok"),
        (A, "project_paper_deep_dive", "quota_exhausted"),
        (B, "project_paper_deep_dive", "ok"),
        (B, "project_paper_deep_dive", "quota_exhausted"),
        (A, m13.PROBE, "quota_exhausted"),
        (B, m13.PROBE, "ok"),
        (A, "project_paper_deep_dive", "ok"),
        (A, "library_paper_deep_dive", "quota_exhausted"),
        (B, "library_paper_deep_dive", "quota_exhausted"),
    ])
    secret = "very-sensitive-test-key-X"
    monkeypatch.setenv("MINIMAX_API_KEY", secret)
    first_prompt = None

    def call(self, model, prompt, effort, *, track, project_id=""):
        nonlocal first_prompt
        expected_model, expected_track, result = expected.popleft()
        assert (model, track) == (expected_model, expected_track)
        state = json_file(out / "STATE.json")
        if track == m13.PROBE:
            assert prompt == "Reply ONLY: OK" and effort == "low"
            assert state["phase"] == m13.WAITING
            assert "⏳ Window #1 额度已跑满" in (out / "DASHBOARD.md").read_text(encoding="utf-8")
        else:
            assert state["phase"] == m13.ACTIVE
            assert effort == ("high" if track == "project_paper_deep_dive" else "medium")
            if model == B and result == "ok":
                assert state["exhausted_models"] == [A]
                assert first_prompt == prompt
            if result == "quota_exhausted" and model == A:
                first_prompt = prompt
            if state["window_id"] == 2 and result == "ok":
                assert not state["exhausted_models"]
        if result == "quota_exhausted":
            return m13.parse_mcode_result(
                1, "", f'402 quota reset soon Authorization: Bearer {secret} api_key=opaque-test-key', 18,
            )
        return stats_call()

    monkeypatch.setattr(m13.McodeRunner, "call", call)
    monkeypatch.setattr(m13, "find_agent_binary", lambda provider: "/fake/mcode")
    args = cli_args(library, out, "--models", f"{A},{B}", "--workers", "1", "--max-windows", "2",
                    "--probe-near-s", "0.001", "--probe-far-s", "0.001")
    assert m13.main(args) == 0
    assert not expected
    assert m13.main(["status", "--out-dir", str(out)]) == 0
    state = json.loads(capsys.readouterr().out)
    assert state["phase"] == m13.STOPPED and state["window_id"] == 2
    assert state["pid"] == os.getpid() and state["pid_alive"] and not state["running"]
    assert state["stats"]["total_tokens"] == 46 and state["stats"]["deliverables_written"] == 1
    assert state["lifetime"]["total_tokens"] == 92 and state["lifetime"]["calls_failed"] == 5
    assert state["lifetime"]["notes_written"] == 3
    history = list(m13.ledger_rows(out / "WINDOW_LEDGER.jsonl"))
    assert [(row["event"], row["window_id"]) for row in history] == [
        ("window_completed", 1), ("quota_reset_detected", 2), ("window_completed", 2),
    ]
    assert history[0]["stats"]["deliverables_written"] == 2
    assert history[1]["waiting_probe_stats"]["calls_failed"] == 1
    assert history[2]["reason"] == "quota_exhausted"
    deliverables = list(m13.ledger_rows(out / "TASK_LEDGER.jsonl"))
    assert len({row["task_id"] for row in deliverables}) == 3
    assert all((out / row["path"]).exists() for row in deliverables)
    for name in ("STATE.json", "WINDOW_LEDGER.jsonl", "DASHBOARD.md", "TASK_LEDGER.jsonl"):
        body = (out / name).read_text(encoding="utf-8")
        assert secret not in body and "opaque-test-key" not in body
    assert "402" in state["evidence"][0]["detail"]
    dashboard = (out / "DASHBOARD.md").read_text(encoding="utf-8")
    assert "| #1 |" in dashboard and "| #2 |" in dashboard and "23 tokens" in dashboard

    # 相同上限重启只读取账本，已完成的窗口和任务不会追加第二遍。
    assert m13.main(args) == 0
    assert list(m13.ledger_rows(out / "WINDOW_LEDGER.jsonl")) == history
    assert list(m13.ledger_rows(out / "TASK_LEDGER.jsonl")) == deliverables


def daemon_for(library, out, *options):
    args = m13.parse_args(cli_args(library, out, "--models", A, B, *options))
    return m13.QuotaDaemon(args, m13.McodeRunner("/fake/mcode"), m13.RunStore(out, 18000), queue_for(library))


@pytest.mark.parametrize("recovering_worker", [True, False])
def test_shared_429_rounds_reset_on_sibling_success(library, out, monkeypatch, recovering_worker):
    daemon = daemon_for(library, out)
    now = [m13.time.time()]
    monkeypatch.setattr(m13.time, "time", lambda: now[0])
    monkeypatch.setattr(m13.random, "uniform", lambda lo, hi: lo)
    rate_limited = m13.parse_mcode_result(1, "", "429 Too Many Requests", 20)
    tasks = iter(daemon.queue.tasks(1, {}, set()))
    work = m13.Work(next(tasks))
    sibling = m13.Work(next(tasks))
    sibling.prepared = daemon.queue.prepare(sibling.task)
    backoffs = daemon.state.rate_backoffs

    for cycle, delay in enumerate((15, 30, 60, 120)):
        generation = backoffs[A].generation if A in backoffs else 0
        assert daemon._handle_result(work, A, generation, rate_limited)
        # 同时在途的第二个 429 属于同一轮，不会提前触发窗口耗尽。
        assert daemon._handle_result(sibling, A, generation, rate_limited)
        assert backoffs[A].completed_cycles == cycle
        assert backoffs[A].deadline == now[0] + delay
        now[0] += delay - 0.1
        daemon._advance_rate_cycle(A)
        assert not daemon.state.exhausted_models
        if recovering_worker:
            assert not daemon._handle_result(sibling, A, generation, stats_call())
            now[0] += 0.1
            daemon._advance_rate_cycle(A)
            assert backoffs[A].completed_cycles == 0
            assert backoffs[A].deadline == 0 and daemon._model() == A
            assert daemon.state.stats.calls_ok == 1
            break
        now[0] += 0.1
        daemon._advance_rate_cycle(A)
    if not recovering_worker:
        assert daemon.state.exhausted_models == [A]
        assert daemon._model() == B
        assert len([row for row in daemon.state.evidence if row["kind"] == "rate_limited"]) == 4


def test_transient_database_lock_and_timeout_do_not_exhaust_models(library, out, monkeypatch):
    daemon = daemon_for(library, out)
    task = next(daemon.queue.tasks(1, {}, set()))
    work = m13.Work(task)
    monkeypatch.setattr(m13.random, "uniform", lambda low, high: low)
    retry = m13.parse_mcode_result(1, "", "database is locked", 6)
    assert [daemon._handle_result(work, A, 0, retry) for _ in range(5)] == [True] * 4 + [False]
    timeout = m13.CallResult("timeout", retryable=True)
    assert daemon._handle_result(work, A, 0, timeout)
    assert not daemon._handle_result(work, A, 0, timeout)
    assert daemon._model() == A and not daemon.state.exhausted_models
    assert daemon.state.stats.calls_failed == 7


def test_legacy_ledger_import_exact_and_idempotent(library, out, tmp_path, monkeypatch):
    legacy = tmp_path / "LEDGER.jsonl"
    earliest = "2026-11-30T01:30:00.250000+00:00"
    rows = [
        dict(at="2026-11-30T01:31:00+00:00", status="ok", input_tokens=10, output_tokens=5,
             cache_read_tokens=8, total_tokens=23, chars=42, filename="research.md"),
        dict(at=earliest, status="error"),
        dict(ts=1796002261, status="ok", usage={"inputTokens": 9, "outputTokens": 3,
                                              "cacheReadTokens": 1, "totalTokens": 13},
             notes_written=1, deliverables_written=1),
    ]
    legacy.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    monkeypatch.setattr(m13, "find_agent_binary", lambda provider: "mcode")
    monkeypatch.setattr(m13.McodeRunner, "call", lambda *args, **kwargs: m13.CallResult("quota_exhausted"))
    args = cli_args(library, out, "--max-windows", "1", "--workers", "1",
                    "--import-legacy-ledger", str(legacy))
    assert m13.main(args) == 0
    initial = json_file(out / "STATE.json")
    assert initial["window_started_ts"] == m13.parse_timestamp(earliest)
    assert m13.parse_timestamp(initial["next_reset_estimate"]) == initial["window_started_ts"] + 18000
    assert initial["stats"] == dict(calls_ok=2, calls_failed=3, input_tokens=19, output_tokens=8,
                                    cache_read_tokens=9, total_tokens=36, total_chars=42, notes_written=1,
                                    deliverables_written=2)
    legacy.write_text("invalid now\n", encoding="utf-8")
    assert m13.main(args) == 0
    assert json_file(out / "STATE.json") == initial


def test_atomic_writes_replace_same_directory_and_status_missing(out, monkeypatch, capsys):
    calls = []
    replace = m13.os.replace

    def spy(source, destination):
        source, destination = Path(source), Path(destination)
        assert source.parent == destination.parent
        assert source.name.startswith("." + destination.name)
        assert source.read_bytes().endswith(b"\n")
        calls.append(destination.name)
        replace(source, destination)

    monkeypatch.setattr(m13.os, "replace", spy)
    assert m13.main(["status", "--out-dir", str(out)]) == 0
    assert json.loads(capsys.readouterr().out) == {"phase": "NOT_STARTED", "pid_alive": False}
    store = m13.RunStore(out, 18000)
    store.save()
    store.dashboard(m13.MODELS)
    assert calls == ["STATE.json", "DASHBOARD.md"]
    assert not list(out.glob(".*"))
    assert json_file(out / "STATE.json")["window_id"] == 1


@pytest.mark.parametrize("fail_point", ["after_note", "after_ledger", "after_state"])
def test_crash_replays_delivery_exactly_once(library, out, monkeypatch, fail_point):
    queue = queue_for(library)
    task = next(queue.tasks(1, {}, set()))
    prepared = queue.prepare(task)
    store = m13.RunStore(out, 18000)
    store.state.rate_backoffs[A] = m13.RateBackoff(2, m13.time.time() + 50, 4)
    store.save()
    original = m13.append_receipt

    with monkeypatch.context() as patch:
        if fail_point == "after_note":
            def append_then_crash(path, row):
                # 模拟 TASK_LEDGER 尾行写了一半时进程退出。
                path.write_bytes(b'{"partial":')
                raise OSError("simulated crash")
            patch.setattr(m13, "append_receipt", append_then_crash)
        elif fail_point == "after_ledger":
            def save_then_crash():
                raise OSError("simulated crash")
            patch.setattr(store, "save", save_then_crash)
        else:
            unlink = Path.unlink

            def unlink_then_crash(path, *args, **kwargs):
                if path == store.pending_path:
                    raise OSError("simulated crash")
                return unlink(path, *args, **kwargs)

            patch.setattr(Path, "unlink", unlink_then_crash)
        with pytest.raises(OSError, match="simulated crash"):
            store.deliver(task, prepared, A, stats_call(), queue, True)
    assert m13.append_receipt is original

    restarted = m13.RunStore(out, 18000)
    restarted.recover_delivery(queue)
    restarted.recover_delivery(queue)
    assert restarted.state.stats.deliverables_written == restarted.state.stats.notes_written == 1
    assert restarted.state.stats.total_tokens == 23
    assert restarted.state.rate_backoffs[A] == m13.RateBackoff(generation=5)
    assert len(list(m13.ledger_rows(out / "TASK_LEDGER.jsonl"))) == 1
    assert (out / task.path).is_file() and not restarted.pending_path.exists()
    with closing(sqlite3.connect(library / "assistant_state.db")) as db:
        assert db.execute("SELECT count(*) FROM paper_notes WHERE paper_id='p0'").fetchone()[0] == 1


def test_existing_note_race_and_db_lock_preserve_markdown(library, out, monkeypatch):
    queue = queue_for(library)
    tasks = iter(queue.tasks(1, {}, set()))
    first, second = next(tasks), next(tasks)
    store = m13.RunStore(out, 18000)
    with closing(connect_state(library / "assistant_state.db")) as db:
        add_note(db, first.note_paper_id, "deep-dive", "User wrote this after scheduling")
    store.deliver(first, queue.prepare(first), A, stats_call(), queue, True)
    with closing(sqlite3.connect(library / "assistant_state.db")) as db:
        assert db.execute("SELECT content FROM paper_notes WHERE paper_id='p0'").fetchall() == [
            ("User wrote this after scheduling",),
        ]

    def locked(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(m13.notes, "write", locked)
    store.deliver(second, queue.prepare(second), A, stats_call(), queue, True)
    assert (out / first.path).is_file() and (out / second.path).is_file()
    assert store.state.stats.notes_written == 0 and store.state.stats.deliverables_written == 2


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT])
def test_run_signal_exits_zero_and_flushes(library, out, monkeypatch, sig):
    calls = []

    def call(self, model, prompt, effort, **kwargs):
        calls.append(model)
        signal.raise_signal(sig)
        assert m13.STOP_EVENT.wait(2)
        return m13.CallResult("cancelled")

    monkeypatch.setattr(m13.McodeRunner, "call", call)
    monkeypatch.setattr(m13, "find_agent_binary", lambda provider: "mcode")
    assert m13.main(cli_args(library, out, "--workers", "1")) == 0
    assert len(calls) == 1
    assert json_file(out / "STATE.json")["phase"] == m13.STOPPED
    assert "**STOPPED**" in (out / "DASHBOARD.md").read_text(encoding="utf-8")


def test_probe_cli_checks_all_models_without_exposing_output(library, out, monkeypatch, capsys):
    calls = []

    def call(self, model, prompt, effort, *, track):
        calls.append(model)
        assert prompt == m13.PROBE_PROMPT and effort == "low" and track == m13.PROBE
        return stats_call() if model == B else m13.CallResult("quota_exhausted", evidence="402")

    monkeypatch.setattr(m13.McodeRunner, "call", call)
    monkeypatch.setattr(m13, "find_agent_binary", lambda provider: "mcode")
    assert m13.main(["probe", "--data-dir", str(library), "--out-dir", str(out)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert sorted(calls) == sorted((A, B))
    assert [row["ok"] for row in result] == [False, True]
    assert result[1]["usage"]["total_tokens"] == 23 and "output" not in result[1]
    assert not (out / "STATE.json").exists()


def test_six_workers_fill_a_task_capped_window_without_duplicates(library, out, monkeypatch):
    barrier = threading.Barrier(6, timeout=5)
    submitted = []

    def call(self, model, prompt, effort, *, track, project_id=""):
        submitted.append((model, track, prompt))
        barrier.wait()
        return stats_call()

    monkeypatch.setattr(m13.McodeRunner, "call", call)
    monkeypatch.setattr(m13, "find_agent_binary", lambda provider: "mcode")
    assert m13.main(cli_args(library, out, "--workers", "6", "--max-tasks-per-window", "6",
                            "--max-windows", "1", "--disable-db-write")) == 0
    state = json_file(out / "STATE.json")
    assert state["completion_reason"] == "task_limit" and not state["exhausted_models"]
    assert state["tasks_finished"] == state["stats"]["deliverables_written"] == 6
    assert len(submitted) == len({prompt for _, _, prompt in submitted}) == 6
    assert {model for model, _, _ in submitted} == {A}
    assert sum(track == "project_paper_deep_dive" for _, track, _ in submitted) == 3


def test_reset_wait_switches_from_far_to_near_and_can_stop(library, out, monkeypatch):
    daemon = daemon_for(library, out)
    now = [m13.time.time()]
    daemon.state.next_reset_estimate = m13.iso(now[0] + 1600)
    daemon.state.phase = m13.WAITING
    intervals, probes = [], []

    class Clock:
        def is_set(self):
            return False

        def wait(self, interval):
            intervals.append(interval)
            now[0] += interval
            return len(intervals) == 2

    def call(model, prompt, effort, *, track):
        probes.append(model)
        return m13.CallResult("rate_limited", evidence="429")

    monkeypatch.setattr(m13.time, "time", lambda: now[0])
    monkeypatch.setattr(daemon.runner, "call", call)
    with monkeypatch.context() as patch:
        patch.setattr(m13, "STOP_EVENT", Clock())
        daemon._await_reset()
    assert intervals == [600, 120]
    assert probes == [A, B]
    assert daemon.state.window_id == 1 and daemon.state.phase == m13.WAITING


def test_refresh_does_not_resubmit_a_slow_inflight_task(library, out, monkeypatch):
    daemon = daemon_for(library, out, "--workers", "2")
    task = next(daemon.queue.tasks(1, {}, set()))
    refreshed = threading.Event()
    scans = []
    submissions = []

    def scan(window_id, completed, excluded):
        scans.append(window_id)
        yield task
        if len(scans) > 1:
            refreshed.set()

    def call(model, prompt, effort, **kwargs):
        assert refreshed.wait(3)
        m13.STOP_EVENT.set()
        return stats_call()

    submit = daemon._submit

    def record_submission(pool, active, work, model):
        submissions.append(work.task.task_id)
        submit(pool, active, work, model)

    monkeypatch.setattr(m13, "QUEUE_REFRESH_S", 0.001)
    monkeypatch.setattr(daemon.queue, "tasks", scan)
    monkeypatch.setattr(daemon.runner, "call", call)
    monkeypatch.setattr(daemon, "_submit", record_submission)
    daemon.run()
    assert len(scans) >= 2 and submissions == [task.task_id]
    assert daemon.state.stats.deliverables_written == 1


@pytest.mark.parametrize("key", ["sessionId", "session_id"])
def test_m17_receipt_extracts_session_id(key):
    stdout = "mcode diagnostic\n" + json.dumps({"result": {"output": "OK", key: "  mvs_abc  "}})
    result = m13.parse_mcode_result(0, stdout, "", 12)
    assert result.ok and result.session_id == "mvs_abc"
    failed = m13.parse_mcode_result(1, json.dumps({"error": "expired", key: "mvs_abc"}), "", 12)
    assert not failed.ok and failed.session_id == "mvs_abc"


@pytest.mark.parametrize(("session_id", "flags"), [
    ("", ["--mode", "lightweight"]), ("mvs_abc", ["--session", "mvs_abc"]),
])
@pytest.mark.parametrize("model", [A, B, "minimax/MiniMax-M3", ""])
def test_m17_mcode_session_flags_and_persistent_cwd(tmp_path, monkeypatch, session_id, flags, model):
    cwd = tmp_path / "persistent cwd"
    cwd.mkdir()
    launches = []

    class Finished:
        returncode = 0

        def communicate(self, **kwargs):
            return '{"output":"OK"}', ""

    def popen(cmd, **kwargs):
        launches.append(cmd)
        assert kwargs["cwd"] == str(cwd)
        (cwd / "local marker").touch()
        return Finished()

    monkeypatch.setattr(m13.subprocess, "Popen", popen)
    monkeypatch.setattr(m13, "record_usage", lambda **kwargs: None)
    result = m13.McodeRunner("mcode").call(model, "prompt", "high", track="test",
                                          session_id=session_id, cwd=str(cwd))
    effort = ["--effort", "high"] if model != "minimax/MiniMax-M3" else []
    assert launches == [["mcode", "exec", "--input", "-", "--model", model, *flags,
                         "--permission", "off", "--max-steps", "1", *effort,
                         "--output-format", "json", "--timeout", "180s"]]
    assert result.ok and (cwd / "local marker").is_file()


@pytest.fixture
def audit_queue(library, tmp_path, monkeypatch):
    repo = tmp_path / "audit-repo"
    (repo / "core").mkdir(parents=True)
    source = repo / "core" / "worker.py"
    source.write_text("AUDIT_FIXTURE_PAYLOAD = 42\n" + "# stable source fixture\n" * 1000, encoding="utf-8")
    queue = m13.ResearchTaskQueue(library, repo_root=repo, disable_web_sweep=True)
    scan = queue.tasks
    monkeypatch.setattr(queue, "tasks", lambda *args: (task for task in scan(*args) if task.source_path))
    return queue


def run_m17_audits(audit_queue, out, monkeypatch, call, *options, workers=3, cap=3, models=(A,)):
    args = m13.parse_args(cli_args(audit_queue.data_dir, out, "--workers", str(workers),
                                  "--max-tasks-per-window", str(cap), "--max-windows", "1",
                                  "--models", *models, *options))
    runner = m13.McodeRunner("/fake/mcode")
    monkeypatch.setattr(runner, "call", call)
    daemon = m13.QuotaDaemon(args, runner, m13.RunStore(out, 18000), audit_queue)
    daemon.run()
    return daemon


def m17_turn(session_id, *, cached=0, uncached=100, kind="ok"):
    return m13.CallResult(kind, "## 完整报告" if kind == "ok" else "",
                          m13.TokenUsage(uncached, 10, cached, uncached + 10 + cached, exact=True),
                          session_id=session_id)


def test_m17_audits_use_one_slot_and_delta_and_publish_cache_rate(audit_queue, out, monkeypatch):
    calls = []

    def call(model, prompt, effort, *, session_id, cwd, **kwargs):
        assert Path(cwd).is_dir()
        calls.append((session_id, cwd, prompt))
        return m17_turn("mvs_1", cached=0 if len(calls) == 1 else 2600)

    daemon = run_m17_audits(audit_queue, out, monkeypatch, call)
    assert [sid for sid, _, _ in calls] == ["", "mvs_1", "mvs_1"]
    assert len({cwd for _, cwd, _ in calls}) == 1
    assert not Path(calls[0][1]).exists()
    tasks = list(audit_queue.tasks(1, {}, set()))
    full = calls[0][2]
    assert full.index("[待分析的材料]") < full.index("AUDIT_FIXTURE_PAYLOAD") < full.index("[本次任务指令]")
    for task, (_, _, prompt) in zip(tasks, calls, strict=True):
        assert prompt.endswith(task.instructions) and prompt.count(task.instructions) == 1
    for _, _, delta in calls[1:]:
        assert "本会话前文已完整加载的源文件 `core/worker.py`（行 1–1001）" in delta
        assert "独立输出完整 Markdown" in delta and "AUDIT_FIXTURE_PAYLOAD" not in delta
        assert len(delta) < len(full) / 10
    assert daemon.state.stats.cache_hit_rate == pytest.approx(5200 / 5500)
    assert "| cache_hit_rate | 94.55% | 94.55% |" in (out / "DASHBOARD.md").read_text(encoding="utf-8")
    assert len(list(m13.ledger_rows(out / "TASK_LEDGER.jsonl"))) == 3


@pytest.mark.parametrize(("options", "expected_sessions"), [
    (("--session-max-turns", "2"), ["", "mvs_1", ""]),
    (("--session-max-context", "1050"), ["", "mvs_1", ""]),
    (("--session-max-context", "1200"), ["", "mvs_1", "mvs_1"]),
    (("--disable-session-reuse",), ["", "", ""]),
])
def test_m17_session_rotation_restores_complete_material(audit_queue, out, monkeypatch, options, expected_sessions):
    calls = []

    def call(model, prompt, effort, *, session_id, cwd, **kwargs):
        calls.append((session_id, prompt))
        return m17_turn(session_id or f"mvs_{len(calls)}", cached=950 if session_id else 0)

    run_m17_audits(audit_queue, out, monkeypatch, call, *options)
    assert [sid for sid, _ in calls] == expected_sessions
    assert ["AUDIT_FIXTURE_PAYLOAD" in prompt for _, prompt in calls] == [not sid for sid in expected_sessions]


def test_m17_idle_session_rotates_at_ttl_and_preserves_worker_cwd(library, out, monkeypatch):
    args = m13.parse_args(cli_args(library, out))
    assert (args.session_max_turns, args.session_max_context, args.session_idle_ttl) == (20, 135_000, 240)
    manager = m13.WorkerSessionManager(args)
    clock = [1000.0]
    monkeypatch.setattr(m13.time, "monotonic", lambda: clock[0])
    cwd = manager.cwd
    try:
        session = manager.start(A)
        session.record(m17_turn("mvs_1"), {("core/worker.py", "rev", 0, 10)}, {"p0"}, {"p0": {"chunks": 1}})
        clock[0] += 239
        assert manager.start(A) is session
        clock[0] += 1
        rotated = manager.start(A)
        assert rotated is not session and not rotated.session_id and not rotated.turns
        assert not rotated.loaded_sources and not rotated.loaded_papers
        assert not rotated.paper_inputs
        assert manager.cwd == cwd
    finally:
        manager.close()
    assert not Path(cwd).exists()


def test_m17_expired_session_retries_complete_prompt_and_accounts_for_failure(audit_queue, out, monkeypatch):
    calls = []
    results = iter([m17_turn("mvs_old"), m17_turn("", cached=20, kind="error"),
                    m17_turn("mvs_new"), m17_turn("mvs_new", cached=1000)])

    def call(model, prompt, effort, *, session_id, cwd, **kwargs):
        calls.append((session_id, cwd, prompt))
        return next(results)

    daemon = run_m17_audits(audit_queue, out, monkeypatch, call)
    assert [sid for sid, _, _ in calls] == ["", "mvs_old", "", "mvs_new"]
    assert ["AUDIT_FIXTURE_PAYLOAD" in prompt for _, _, prompt in calls] == [True, False, True, False]
    assert calls[1][2].split("[本次任务指令]")[1] == calls[2][2].split("[本次任务指令]")[1]
    assert len({cwd for _, cwd, _ in calls}) == 1
    stats = daemon.state.stats
    assert (stats.calls_ok, stats.calls_failed, stats.deliverables_written) == (3, 1, 3)
    assert (stats.input_tokens, stats.cache_read_tokens) == (400, 1020)


def test_m17_quota_fallback_keeps_group_and_starts_model_specific_session(audit_queue, out, monkeypatch):
    calls = []
    results = iter([m17_turn("mvs_a"), m17_turn("", kind="quota_exhausted"),
                    m17_turn("mvs_b"), m17_turn("mvs_b")])

    def call(model, prompt, effort, *, session_id, cwd, **kwargs):
        calls.append((model, session_id, cwd, "AUDIT_FIXTURE_PAYLOAD" in prompt))
        return next(results)

    daemon = run_m17_audits(audit_queue, out, monkeypatch, call, models=(A, B))
    assert [(model, sid, full) for model, sid, _, full in calls] == [
        (A, "", True), (A, "mvs_a", False), (B, "", True), (B, "mvs_b", False),
    ]
    assert len({cwd for _, _, cwd, _ in calls}) == 1
    assert daemon.state.exhausted_models == [A]


@pytest.mark.parametrize("kind", ["rate_limited", "cancelled"])
def test_m17_resume_rate_limit_or_cancel_skips_cold_retry(audit_queue, out, monkeypatch, kind):
    calls = []
    monkeypatch.setattr(m13, "RATE_DELAYS", (0.001, 30, 60, 120))

    def call(model, prompt, effort, *, session_id, cwd, **kwargs):
        calls.append(session_id)
        if len(calls) == 2:
            if kind == "cancelled":
                m13.STOP_EVENT.set()
                return m13.parse_mcode_result(1, '{"status":"cancelled"}', "network error", 3)
            return m17_turn("", kind=kind)
        return m17_turn("mvs_1")

    daemon = run_m17_audits(audit_queue, out, monkeypatch, call)
    assert calls == (["", "mvs_1"] if kind == "cancelled" else ["", "mvs_1", "mvs_1", "mvs_1"])
    assert daemon.state.stats.calls_failed == 1


def test_m17_two_groups_run_concurrently_with_distinct_cwds(audit_queue, out, monkeypatch):
    (audit_queue.repo_root / "core" / "other.py").write_text("OTHER_FIXTURE_PAYLOAD = 42\n", encoding="utf-8")
    barrier = threading.Barrier(2, timeout=5)
    calls = {"worker.py": [], "other.py": []}

    def call(model, prompt, effort, *, session_id, cwd, **kwargs):
        name = "worker.py" if "core/worker.py" in prompt else "other.py"
        calls[name].append((session_id, cwd))
        if not session_id:
            barrier.wait()
        return m17_turn(f"mvs_{name}")

    run_m17_audits(audit_queue, out, monkeypatch, call, workers=2, cap=6)
    for name, turns in calls.items():
        assert [sid for sid, _ in turns] == ["", f"mvs_{name}", f"mvs_{name}"]
        assert len({cwd for _, cwd in turns}) == 1 and not Path(turns[0][1]).exists()
    assert calls["worker.py"][0][1] != calls["other.py"][0][1]


def test_m17_paper_and_audit_groups_preserve_ledger_ids_and_delta_material(library, tmp_path):
    repo = tmp_path / "grouping-repo"
    (repo / "core").mkdir(parents=True)
    for name in ("one.py", "two.py"):
        (repo / "core" / name).write_text("REVIEW = 1\n", encoding="utf-8")
    queue = m13.ResearchTaskQueue(library, repo_root=repo, disable_web_sweep=True)
    tasks = [task for task in queue.tasks(1, {}, set()) if task.cache_group]
    for key in ("file:core/one.py:0", "file:core/two.py:0"):
        positions = [i for i, task in enumerate(tasks) if task.cache_group == key]
        assert len(positions) == 3 and positions == list(range(positions[0], positions[0] + 3))
    clusters = [(i, task) for i, task in enumerate(tasks) if task.paper_ids]
    for _, task in clusters:
        assert task.cache_group == f"anchor:{task.paper_ids[0]}"
        assert task.task_id == f"cluster:{m13.fingerprint(*sorted(task.paper_ids))}"
    first_index, first = clusters[0]
    second_index, second = clusters[1]
    assert second_index == first_index + 1 and first.cache_group == second.cache_group
    full, new_sources, new_papers = queue.prepare_for_session(first, loaded_sources=set(), loaded_papers=set())
    assert full == queue.prepare(first) and not new_sources and new_papers == set(first.paper_ids)
    delta, _, remaining = queue.prepare_for_session(second, loaded_sources=set(), loaded_papers=new_papers)
    assert remaining == set(second.paper_ids) - new_papers
    for paper_id in set(second.paper_ids) & new_papers:
        assert f"论文 [{paper_id}] 《Paper {paper_id[1:]} on causal retrieval》已在当前会话前文完整加载" in delta.prompt
        assert f"Original passage {paper_id[1:]}" not in delta.prompt
    for paper_id in remaining:
        assert f"Original passage {paper_id[1:]}" in delta.prompt


def test_m172_lenses_have_unique_ids_and_academic_profiles():
    from core.academic_prompts import ACADEMIC_TASK_PROFILES

    lenses = m13.ULTRA_CORPUS_LENSES
    assert len(lenses) == len({lens_id for lens_id, _, _, _ in lenses}) == 25
    assert all(profile in ACADEMIC_TASK_PROFILES for _, _, profile, _ in lenses)
    assert all(text.endswith(m13.ULTRA_LENS_OUTPUT) for _, _, _, text in lenses)
    assert len({text for _, _, _, text in lenses}) == 25


def test_m172_cli_defaults_and_explicit_overrides():
    standard = m13.parse_args([])
    assert (standard.cache_mode, standard.session_max_turns, standard.session_max_context, standard.effort) == (
        "standard", 20, 135_000, None,
    )
    ultra = m13.parse_args(["--cache-mode", "ultra"])
    assert (ultra.ultra_bundle_papers, ultra.ultra_bundle_chars) == (12, 220_000)
    assert (ultra.session_max_turns, ultra.session_max_context, ultra.effort) == (30, 170_000, "low")
    explicit = m13.parse_args([
        "--cache-mode", "ultra", "--ultra-bundle-papers", "4", "--ultra-bundle-chars", "80000",
        "--session-max-turns", "20", "--session-max-context", "135000", "--effort", "medium",
    ])
    assert (explicit.ultra_bundle_papers, explicit.ultra_bundle_chars) == (4, 80_000)
    assert (explicit.session_max_turns, explicit.session_max_context, explicit.effort) == (20, 135_000, "medium")


@pytest.mark.parametrize(("flag", "value"), [
    ("--cache-mode", "unknown"), ("--ultra-bundle-papers", "3"),
    ("--ultra-bundle-papers", "21"), ("--ultra-bundle-chars", "0"),
])
def test_m172_cli_rejects_invalid_bundle_options(flag, value):
    with pytest.raises(SystemExit, match="2"):
        m13.parse_args([flag, value])


@pytest.fixture
def ultra_queue(library):
    with closing(sqlite3.connect(library / "papers.db")) as conn, conn:
        for i in range(8, 12):
            conn.execute("INSERT INTO papers VALUES (?,?,?,?,?,?)",
                         (f"p{i}", f"Paper {i} on causal retrieval", f"Abstract {i} causal retrieval",
                          2026, "ACL", f"https://example.org/p{i}"))
        for i in range(12):
            conn.execute("INSERT INTO chunks VALUES (?,?,?)",
                         (f"p{i}", 0, f"CORPUS_BODY_{i:02d} " + "full research evidence " * 1100))
    return m13.ResearchTaskQueue(library, repo_root=library, cache_mode="ultra")


def test_m172_small_library_keeps_metadata_only_papers_and_falls_back_to_audits(library):
    source = library / "core" / "fixture.py"
    source.parent.mkdir()
    source.write_text("ANSWER = 42\n", encoding="utf-8")
    queue = m13.ResearchTaskQueue(library, repo_root=library, cache_mode="ultra")
    tasks = list(queue.tasks(1, {}, set()))
    bundle, audits = tasks[:25], tasks[25:]
    assert set(bundle[0].paper_ids) == {f"p{i}" for i in range(8)}
    assert len(audits) == 3 and all(task.source_path == "core/fixture.py" for task in audits)
    assert [task.task_id for task in list(queue.tasks(2, {}, set()))[:25]] == [task.task_id for task in bundle]
    done = dict.fromkeys(task.task_id for task in bundle)
    assert {task.task_id for task in queue.tasks(2, done, set())} == {task.task_id for task in audits}
    prepared, _, loaded = queue.prepare_for_session(bundle[0], loaded_sources=set(), loaded_papers=set())
    assert "Abstract 7 causal retrieval" in prepared.prompt and "无本地全文" in prepared.prompt
    assert loaded == set(bundle[0].paper_ids)
    delta, _, new_papers = queue.prepare_for_session(bundle[1], loaded_sources=set(), loaded_papers=loaded)
    assert "8 篇" in delta.prompt and "Abstract 7" not in delta.prompt and not new_papers


def ultra_materials(prompt):
    return prompt.split("[待分析的材料]\n", 1)[1].rsplit("\n\n[本次任务指令]\n", 1)[0]


@pytest.mark.parametrize(("warm_input", "expected_rate", "reaches_target"), [
    (1800, 0.9487240539535738, False),
    (1500, 0.9501404832976098, True),
])
def test_m172_full_bundle_sticky_session_and_dashboard(ultra_queue, out, monkeypatch,
                                                     warm_input, expected_rate, reaches_target):
    calls = []
    system_profiles = []
    build_system = m13.build_academic_system_prompt

    def record_system_profile(profile, **kwargs):
        system_profiles.append(profile)
        return build_system(profile, **kwargs)

    monkeypatch.setattr(m13, "build_academic_system_prompt", record_system_profile)

    def call(model, prompt, effort, *, session_id, cwd, **kwargs):
        turn = len(calls) + 1
        calls.append((session_id, cwd, prompt))
        assert effort == "low"
        if turn == 1:
            return m17_turn("mvs_ultra", cached=128, uncached=55_000)
        return m17_turn("mvs_ultra", cached=55_000 + (turn - 2) * warm_input, uncached=warm_input)

    daemon = run_m17_audits(ultra_queue, out, monkeypatch, call, "--cache-mode", "ultra", cap=25)
    assert system_profiles == ["literature_survey"]
    tasks = list(ultra_queue.tasks(1, {}, set()))
    assert len(tasks) == len(calls) == 25
    batch = tasks[0].paper_ids
    key = m13.fingerprint(*sorted(batch))
    assert len(batch) == 12 and tasks[0].anchor_title == f"Paper {batch[0][1:]} on causal retrieval"
    assert all(task.paper_ids == batch and task.cache_group == f"ultra_bundle:{key}"
               and task.bundle_char_budget == 220_000 and task.track == "library_cluster_and_code_audit"
               for task in tasks)
    for idx, (task, (lens_id, _, _, _)) in enumerate(zip(tasks, m13.ULTRA_CORPUS_LENSES, strict=True), 1):
        assert task.task_id == f"ultra:{key}:{lens_id}"
        assert task.path == f"ultra_dossiers/{key}/{idx:02d}_{lens_id}.md"
        assert (out / task.path).is_file()
    assert [sid for sid, _, _ in calls] == [""] + ["mvs_ultra"] * 24
    assert len({cwd for _, cwd, _ in calls}) == 1
    full = calls[0][2]
    materials = ultra_materials(full)
    assert 219_000 < len(materials) <= 220_000
    assert "你是科研助手" in full and full.endswith(tasks[0].instructions)
    assert [entry.split("]", 1)[0] for entry in materials.split("论文 [")[1:]] == list(batch)
    for i in range(12):
        assert f"CORPUS_BODY_{i:02d}" in materials and f"Abstract {i} causal retrieval" in materials
    for task, (_, _, delta) in zip(tasks[1:], calls[1:], strict=True):
        assert len(delta) < 800 and "12 篇" in delta
        assert task.anchor_title in delta and f"【{task.title}】" in delta
        assert delta.endswith(f"[本次透镜任务]\n{task.instructions}")
        assert all(text not in delta for text in ("CORPUS_BODY_", "论文 [", "你是科研助手", "[待分析的材料]"))
    stats = daemon.state.stats
    assert stats.deliverables_written == 25
    assert stats.cache_hit_rate == pytest.approx(expected_rate)
    assert (stats.cache_hit_rate > 0.95) is reaches_target
    assert f"| cache_hit_rate | {expected_rate:.2%} | {expected_rate:.2%} |" in (
        out / "DASHBOARD.md"
    ).read_text(encoding="utf-8")


def test_m172_turn_five_recovers_complete_bundle_on_same_worker(ultra_queue, out, monkeypatch):
    calls = []

    def call(model, prompt, effort, *, session_id, cwd, **kwargs):
        calls.append((session_id, cwd, prompt))
        if len(calls) == 5:
            return m17_turn("", kind="error")
        return m17_turn("mvs_old" if len(calls) < 5 else "mvs_new")

    daemon = run_m17_audits(ultra_queue, out, monkeypatch, call, "--cache-mode", "ultra", cap=25)
    assert [sid for sid, _, _ in calls] == [""] + ["mvs_old"] * 4 + [""] + ["mvs_new"] * 20
    assert len({cwd for _, cwd, _ in calls}) == 1
    assert [i for i, (_, _, prompt) in enumerate(calls) if "CORPUS_BODY_" in prompt] == [0, 5]
    assert ultra_materials(calls[5][2]) == ultra_materials(calls[0][2])
    assert "你是科研助手" in calls[5][2]
    fifth = m13.ULTRA_CORPUS_LENSES[4][3]
    assert calls[4][2].endswith(fifth) and calls[5][2].endswith(fifth)
    stats = daemon.state.stats
    assert (stats.calls_failed, stats.calls_ok, stats.deliverables_written) == (1, 25, 25)
    ledger = list(m13.ledger_rows(out / "TASK_LEDGER.jsonl"))
    assert len(ledger) == len({row["task_id"] for row in ledger}) == 25


def test_m172_new_bundle_starts_cold_on_previously_used_worker(ultra_queue, out, monkeypatch):
    ultra_queue.ultra_bundle_papers = 4
    ultra_queue.ultra_bundle_chars = 80_000
    calls = []

    def call(model, prompt, effort, *, session_id, cwd, **kwargs):
        calls.append((session_id, cwd, prompt))
        return m17_turn(session_id or f"mvs_{len(calls)}")

    run_m17_audits(ultra_queue, out, monkeypatch, call, "--cache-mode", "ultra", workers=1, cap=50)
    assert [sid for sid, _, _ in calls] == [""] + ["mvs_1"] * 24 + [""] + ["mvs_26"] * 24
    assert len({cwd for _, cwd, _ in calls}) == 1
    tasks = list(ultra_queue.tasks(1, {}, set()))
    first, second = tasks[0], tasks[25]
    assert first.cache_group != second.cache_group and set(first.paper_ids) & set(second.paper_ids)
    for idx in (0, 25):
        material = ultra_materials(calls[idx][2])
        assert 79_000 < len(material) <= 80_000
        assert all(f"CORPUS_BODY_{int(paper_id[1:]):02d}" in material for paper_id in tasks[idx].paper_ids)


def test_m172_main_runs_audits_after_bundle_delivery(ultra_queue, out, monkeypatch):
    source = ultra_queue.repo_root / "core" / "fixture.py"
    source.parent.mkdir()
    source.write_text("AUDIT_AFTER_BUNDLE = 42\n", encoding="utf-8")
    calls = []

    def call(self, model, prompt, effort, *, session_id, cwd, **kwargs):
        calls.append(prompt)
        return m17_turn(session_id or f"mvs_{len(calls)}")

    monkeypatch.setattr(m13, "find_agent_binary", lambda _: "/fake/mcode")
    queue_class = m13.ResearchTaskQueue
    monkeypatch.setattr(m13, "ResearchTaskQueue", lambda data_dir, **options: queue_class(
        data_dir, repo_root=ultra_queue.repo_root, **options,
    ))
    monkeypatch.setattr(m13.McodeRunner, "call", call)
    assert m13.main(cli_args(
        ultra_queue.data_dir, out, "--cache-mode", "ultra", "--ultra-bundle-papers", "20",
        "--ultra-bundle-chars", "100000", "--workers", "2", "--max-tasks-per-window", "26", "--max-windows", "1",
    )) == 0
    assert len(calls) == 26
    assert 99_000 < len(ultra_materials(calls[0])) <= 100_000
    assert all("[本次透镜任务]" in prompt for prompt in calls[1:25])
    assert "AUDIT_AFTER_BUNDLE" in calls[25]


def test_await_reset_prunes_dead_proxy_and_logs_timeout_evidence(library, out, monkeypatch):
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        dead_port = sock.getsockname()[1]

    monkeypatch.setenv("HTTPS_PROXY", f"http://127.0.0.1:{dead_port}")
    monkeypatch.setenv("HTTP_PROXY", f"http://127.0.0.1:{dead_port}")

    daemon = daemon_for(library, out, "--probe-near-s", "0.001", "--probe-far-s", "0.001")
    daemon.state.phase = m13.WAITING
    daemon.state.completion_reason = "quota_exhausted"

    results = iter([
        m13.CallResult("timeout", duration_ms=30000, evidence="timeout"),
        m13.CallResult("error", duration_ms=1200, evidence="rc=1 | error"),
        m13.CallResult("ok", output="OK", duration_ms=500),
    ])

    def fake_call(model, prompt, effort, *, track):
        assert track == m13.PROBE
        assert "HTTPS_PROXY" not in m13.os.environ
        assert "HTTP_PROXY" not in m13.os.environ
        return next(results)

    monkeypatch.setattr(daemon.runner, "call", fake_call)
    daemon._await_reset()
    assert daemon.state.window_id == 2
    kinds = [item["kind"] for item in daemon.state.evidence]
    assert "timeout" in kinds and "error" in kinds
    dashboard = (out / "DASHBOARD.md").read_text(encoding="utf-8")
    assert "timeout" in dashboard and "error" in dashboard


def test_off_peak_window_helpers():
    from datetime import datetime

    def ts(hour: int, minute: int = 0, second: int = 0) -> float:
        return datetime(2026, 12, 7, hour, minute, second).timestamp()

    assert m13.is_full_day_window("00-23") is True
    assert m13.is_full_day_window("off") is True
    assert m13.is_full_day_window("23-8") is False

    assert m13.in_active_hours(ts(23, 0), "23-8") is True
    assert m13.in_active_hours(ts(4, 0), "23-8") is True
    assert m13.in_active_hours(ts(8, 59), "23-8") is True
    assert m13.in_active_hours(ts(9, 0), "23-8") is False
    assert m13.in_active_hours(ts(12, 0), "23-8") is False
    assert m13.in_active_hours(ts(22, 59), "23-8") is False

    assert m13.can_open_new_window(ts(23, 0), "23-8") is True
    assert m13.can_open_new_window(ts(8, 49), "23-8") is True
    assert m13.can_open_new_window(ts(8, 50), "23-8") is False
    assert m13.can_open_new_window(ts(12, 0), "23-8") is False

    assert m13.seconds_until_active_hours(ts(12, 0), "23-8") == pytest.approx(11 * 3600)
    assert m13.seconds_until_active_hours(ts(8, 55), "23-8", guard_s=600) == pytest.approx(14 * 3600 + 5 * 60)

    # 23-19：仅避开 20:00–23:00，保留白天 10:00–20:00 与夜间 23:00–09:00
    assert m13.in_active_hours(ts(15, 0), "23-19") is True
    assert m13.can_open_new_window(ts(19, 49), "23-19") is True
    assert m13.can_open_new_window(ts(19, 50), "23-19") is False
    assert m13.in_active_hours(ts(20, 0), "23-19") is False
    assert m13.in_active_hours(ts(22, 59), "23-19") is False
    assert m13.in_active_hours(ts(23, 0), "23-19") is True
    assert m13.seconds_until_active_hours(ts(20, 0), "23-19") == pytest.approx(3 * 3600)


def test_daemon_zero_probes_during_peak_and_wakes_at_off_peak(library, out, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from datetime import datetime

    clock = [datetime(2026, 12, 7, 12, 0, 0).timestamp()]

    class FakeTime:
        @staticmethod
        def time():
            return clock[0]

        @staticmethod
        def monotonic():
            return time_mod.monotonic()

    import time as time_mod

    monkeypatch.setattr(m13, "time", FakeTime)
    daemon = daemon_for(library, out, "--active-hours", "23-8", "--probe-near-s", "0.001", "--probe-far-s", "0.001")
    calls = []
    monkeypatch.setattr(daemon.runner, "call", lambda *a, **kw: calls.append((a, kw)) or stats_call())

    with ThreadPoolExecutor(max_workers=1) as pool:
        daemon._drain(pool)

    assert calls == []
    assert daemon.state.phase == m13.WAITING_OFF_PEAK
    assert daemon.state.active_hours == "23-8"
    assert daemon.state.next_active_at is not None

    daemon.state.completion_reason = "quota_exhausted"
    daemon.state.next_reset_estimate = m13.iso(clock[0] - 60)
    waits = []

    def fake_wait(seconds):
        waits.append(seconds)
        if len(waits) >= 2:
            # 模拟时间推进到 23:00 闲时窗口开启
            clock[0] = datetime(2026, 12, 7, 23, 0, 5).timestamp()
        return False

    monkeypatch.setattr(m13.STOP_EVENT, "wait", fake_wait)
    daemon._await_reset()

    assert len(calls) == 1
    assert calls[0][1]["track"] == m13.PROBE
    assert daemon.state.window_id == 2
    assert daemon.state.phase == m13.ACTIVE


def test_daemon_drain_stops_when_crossing_into_peak_without_losing_work(library, out, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from datetime import datetime

    clock = [datetime(2026, 12, 8, 8, 59, 0).timestamp()]
    import time as time_mod

    class FakeTime:
        @staticmethod
        def time():
            return clock[0]

        @staticmethod
        def monotonic():
            return time_mod.monotonic()

    monkeypatch.setattr(m13, "time", FakeTime)
    daemon = daemon_for(library, out, "--active-hours", "23-8", "--workers", "1", "--max-tasks-per-window", "5")
    calls = []

    def fake_call(model, prompt, effort, *, track, **kw):
        calls.append(track)
        clock[0] = datetime(2026, 12, 8, 9, 0, 5).timestamp()
        return stats_call()

    monkeypatch.setattr(daemon.runner, "call", fake_call)
    with ThreadPoolExecutor(max_workers=1) as pool:
        daemon._drain(pool)

    assert len(calls) == 1
    assert daemon.state.tasks_finished == 1
    assert daemon.state.phase == m13.WAITING_OFF_PEAK
    assert daemon.state.completion_reason is None


def test_daemon_flush_override_allows_peak_run(library, out, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from datetime import datetime

    clock = [datetime(2026, 12, 7, 14, 0, 0).timestamp()]
    import time as time_mod

    class FakeTime:
        @staticmethod
        def time():
            return clock[0]

        @staticmethod
        def monotonic():
            return time_mod.monotonic()

    monkeypatch.setattr(m13, "time", FakeTime)
    (library / "quota_command_center.json").write_text(
        json.dumps({
            "pools": {"minimax_5h": {"mode": "flush"}},
            "charter": {"minimax_off_peak_only": True, "minimax_active_hours": "23-8"},
        }),
        encoding="utf-8",
    )
    daemon = daemon_for(library, out, "--max-tasks-per-window", "1", "--workers", "1")
    calls = []
    monkeypatch.setattr(daemon.runner, "call", lambda *a, **kw: calls.append(a) or stats_call())
    with ThreadPoolExecutor(max_workers=1) as pool:
        daemon._drain(pool)

    assert len(calls) == 1
    assert daemon.state.tasks_finished == 1
