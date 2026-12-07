"""M37 的配额、交付事务和调度测试。CLI 调用全部使用替身。"""
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from threading import Event

import pytest

from scripts.quota import antigravity_other_flush as flush


QUOTA = """Quota:
Gemini Models          Weekly Limit Remaining     63%   2026-12-08 14:05 CST
Gemini Models          Five Hour Limit Remaining  81%   2026-12-03 16:05 CST
Claude and GPT models  Weekly Limit Remaining     100%  2026-12-04 19:38 CST
Claude and GPT models  Five Hour Limit Remaining  100%  2026-12-03 20:12 CST
"""


def test_parse_quota_and_1970_window():
    usage = flush.parse_agy_usage("\x1b[2K⠋ 获取用量\r\x1b[32m" + QUOTA + "\x1b[0m")
    assert usage["available"] and usage["checked_at"]
    assert usage["weekly_remaining_pct"] == usage["five_hour_remaining_pct"] == 100.0
    assert usage["weekly_used_pct"] == usage["five_hour_used_pct"] == 0.0
    assert usage["weekly_reset_at"] == "2026-12-04T19:38:00+08:00"
    assert usage["five_hour_reset_at"] == "2026-12-03T20:12:00+08:00"
    assert usage["gemini_weekly_remaining_pct"] == 63
    assert usage["gemini_five_hour_remaining_pct"] == 81
    epoch = QUOTA.replace("2026-12-03 20:12", "1970-01-01 08:00")
    assert flush.parse_agy_usage(epoch)["five_hour_reset_at"] is None
    gemini_only = flush.parse_agy_usage(QUOTA.split("Claude")[0])
    assert not gemini_only["available"] and gemini_only["weekly_remaining_pct"] is None


def test_usage_cli_updates_only_target_pool(tmp_path, monkeypatch, capsys):
    def run(command, **kwargs):
        assert command == ["/fake/agy", "usage"]
        assert kwargs["timeout"] == 45
        assert kwargs["env"] == {"FAKE": "env"}
        return flush.subprocess.CompletedProcess(command, 0, QUOTA.replace("100%", "20%"))

    monkeypatch.setattr(flush.subprocess, "run", run)
    monkeypatch.setattr(flush.cli_agents, "build_agent_env", lambda provider: {"FAKE": "env"})
    monkeypatch.setattr(flush.cli_agents, "find_agent_binary", lambda provider: "/fake/agy")
    with flush.center.edit_state(tmp_path) as state:
        state["pools"]["antigravity_gemini"]["manual_used_pct"] = 12
    previous = flush.center.load_state(tmp_path)["pools"]
    assert flush.main(["usage", "--data-dir", str(tmp_path)]) == 0
    assert json.loads(capsys.readouterr().out)["weekly_remaining_pct"] == 20
    pools = flush.center.load_state(tmp_path)["pools"]
    assert pools.pop(flush.POOL)["manual_used_pct"] == 80
    previous.pop(flush.POOL)
    assert pools == previous


@pytest.mark.parametrize("model", ["gemini-3-pro", "claude-GEMINI-test", "Orchestrator",
                                  "claude-orchestrator-low", "auto", ""])
def test_model_guard(tmp_path, model):
    with pytest.raises(ValueError):
        flush.AgyRunner("/fake/agy", tmp_path).call("prompt", model)


def test_runner_stream_command_receipt_and_sticky_id(tmp_path, monkeypatch):
    entries = []

    def call(command, **kwargs):
        assert command[:6] == [
            "/fake/agy", "--input-format", "stream-json", "--output-format",
            "stream-json", "--disable-slash-commands",
        ]
        settings = Path(command[command.index("--settings") + 1])
        assert settings.parent.parent == tmp_path
        assert Path(kwargs["cwd"]) == tmp_path / ".agy-workspace"
        assert json.loads(settings.read_text()) == {
            "agentMode": "", "allowNonWorkspaceAccess": False, "disableSlashCommands": True,
            "notifications": False, "toolPermission": "strict",
        }
        assert command[-4:] == ["--model", flush.DEFAULT_MODELS[0], "--conversation", "existing"]
        assert json.loads(kwargs["prompt"])["message"]["content"].endswith("研究问题")
        events = [
            {"event": "init", "init": {"model": flush.DEFAULT_MODELS[0], "conversation_id": "latest"}},
            {"event": "step_update", "step_update": {"step_type": "thinking", "text_delta": "private"}},
            {"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": "证据"}},
            {"event": "result", "result": {"status": "SUCCESS", "usage": {
                "input_tokens": 30, "output_tokens": 6, "thinking_tokens": 2,
                "cache_read_tokens": 12, "total_tokens": 38,
            }}},
        ]
        return 0, "\n".join(map(json.dumps, events)), "", False

    monkeypatch.setattr(flush.cli_agents, "_run_subprocess", call)
    monkeypatch.setattr(flush.usage_analytics, "record_usage", lambda **fields: entries.append(fields))
    result = flush.AgyRunner("/fake/agy", tmp_path).call(
        "研究问题", flush.DEFAULT_MODELS[0], conversation_id="existing"
    )
    assert (result.kind, result.text, result.conversation_id) == ("ok", "证据", "latest")
    assert result.usage["cache_read_tokens"] == 12 and result.usage["total_tokens"] == 38
    assert entries[0]["caller_agent"] == "antigravity_other_flush"
    assert entries[0]["thinking_tokens"] == 2
    assert list(tmp_path.iterdir()) == [tmp_path / ".agy-workspace"]


@pytest.mark.parametrize(("raw", "kind"), [
    ('{"status":"SUCCESS","response":"piece","conversation_id":"id"}', "ok"),
    ('{"event":"error","error":{"code":"RESOURCE_EXHAUSTED"}}', "quota_exhausted"),
    ('{"event":"result","result":{"status":"ERROR","error":"quota limit reached"}}', "quota_exhausted"),
    ('{"status":"ERROR","error":"HTTP 429 rate_limit"}', "rate_limited"),
    ('{"status":"ERROR","error":"deadline exceeded"}', "timeout"),
    ('{"status":"CANCELED","error":""}', "cancelled"),
    ('{"status":"ERROR","error":"invalid model selection"}', "error"),
])
def test_result_fallback_and_error_classification(raw, kind):
    result = flush._parse_call(raw, "", 0)
    assert result.kind == kind
    if kind == "ok":
        assert result.text == "piece" and result.conversation_id == "id"
        assert flush._parse_call(json.dumps(json.loads(raw), indent=2), "", 0) == result


@pytest.fixture
def queue(tmp_path):
    data, out, repo, work = (tmp_path / label for label in ("data", "out", "repo", "quota"))
    for directory in (data, out, repo, work):
        directory.mkdir()
    with closing(sqlite3.connect(data / "research_projects.db")) as db, db:
        db.executescript("""
            CREATE TABLE research_projects (id, title, objective, stage, status);
            CREATE TABLE project_papers (project_id, paper_id, state);
            INSERT INTO research_projects VALUES
                ('mem', 'Mem2Code2Place', 'Memory transfer', 'draft', 'active'),
                ('fle', 'FLE → DSP', 'Environment transfer', 'design', 'active'),
                ('cwm', 'Coding World Model', 'Test agent planning', 'design', 'active'),
                ('old', 'Archived', '', 'done', 'archived');
        """)
        db.executemany("INSERT INTO project_papers VALUES ('mem', ?, 'active')",
                       [(f"2601.{i:05}",) for i in range(7)])
    with closing(sqlite3.connect(data / "papers.db")) as db, db:
        db.executescript("""
            CREATE TABLE papers (id TEXT PRIMARY KEY, title, abstract, meta_json, added_at);
            CREATE TABLE chunks (id INTEGER PRIMARY KEY, paper_id, seq, text);
            CREATE INDEX chunks_paper ON chunks(paper_id);
        """)
        db.executemany("INSERT INTO papers VALUES (?, ?, 'Abstract', ?, '2026-12-03')", [
            (f"2601.{i:05}v1", f"Paper {i}",
             json.dumps({"keep": "original", **({"claude_score": {"total_score": 10}} if i == 0 else {})}))
            for i in range(110)
        ])
        db.executemany("INSERT INTO chunks (paper_id, seq, text) VALUES (?, 1, ?)", [
            (f"2601.{i:05}v1", f"Fulltext method evidence {i}") for i in range(110)
        ])
    (repo / "example.py").write_text("def sample():\n    return 1\n")
    (tmp_path / "outside.py").write_text("outside_data\n")
    (repo / "outside_link.py").symlink_to(tmp_path / "outside.py")
    finding = {"severity": "P1", "file_path": "example.py", "lines": "2", "title": "Check constant"}
    (work / "ACTIONABLE_CODE_AUDIT_REPORT.json").write_text(json.dumps({"findings": [
        finding, finding, dict(finding, file_path="../outside.py"),
        dict(finding, file_path="outside_link.py"), dict(finding, severity="P2"),
    ]}))
    dossier = work / "project_mega_dossiers" / "mem-deadbeef_0123"
    dossier.mkdir(parents=True)
    (dossier / "01_context.md").write_text("Existing dossier evidence")
    (work / "nightly_ingest_state.json").write_text(json.dumps({
        "last_ingest_date": flush._now()[:10], "ingested_papers": [{"paper_id": "2601.00006v1"}],
    }))
    return flush.AntigravityTaskQueue(data, out, repo, work)


def test_queue_tracks_dedupe_priority_and_resume(queue):
    tasks = list(queue.iter_tasks())
    assert Counter(t.track for t in tasks) == {
        flush.REVIEW: 30, flush.SCORE: 2, flush.AUDIT: 1, flush.DEEP: 338,
    }
    assert len({t.relative_path for t in tasks}) == len(tasks)
    reviews = [t for t in tasks if t.group_key == "review:mem"]
    assert len(reviews) == 10 and reviews[-1].relative_path.name == flush.PROPOSALS
    assert "Existing dossier evidence" in reviews[0].prompt
    assert "Fulltext method evidence 0" in reviews[0].prompt
    assert "Existing dossier evidence" not in reviews[1].continuation
    scores = [t for t in tasks if t.track == flush.SCORE]
    assert [len(t.papers) for t in scores] == [5, 1]
    assert scores[0].papers[0]["arxiv_id"] == "2601.00006"
    assert "Paper 0" not in scores[0].prompt
    fix = next(t for t in tasks if t.track == flush.AUDIT)
    assert "2:     return 1" in fix.prompt and "outside_data" not in fix.prompt
    deep = [t for t in tasks if t.track == flush.DEEP]
    assert "Mem2Code2Place" in deep[0].prompt and "Coding World Model" in deep[0].prompt
    assert "Fulltext method evidence 0" in deep[8].prompt
    for task in (reviews[0], scores[0], fix, deep[0], deep[8]):
        path = queue.output_path(task.relative_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("complete")
    assert len(list(queue.iter_tasks())) == len(tasks) - 5


def test_proposals_survive_replay_without_duplicates(queue):
    task = next(t for t in queue.iter_tasks() if t.relative_path.name == flush.PROPOSALS)
    proposals = [dict(title=f"Proposal {i}", summary="Evidence",
                      min_verification_cost="1 CPU hour", expected_gain="Disambiguate") for i in range(3)]
    result = flush.CallResult("ok", json.dumps(proposals))
    queue.save(task, result, flush.DEFAULT_MODELS[0])
    queue.save(task, result, flush.DEFAULT_MODELS[0])
    path = queue.output_path(task.relative_path)
    assert json.loads(path.read_text()) == proposals
    state = flush.center.load_state(queue.data_dir)
    assert len(state["proposals"]) == 3
    assert all(p["project_id"] == task.project_id and p["source_pool"] == flush.POOL
               for p in state["proposals"])
    assert task.relative_path not in {t.relative_path for t in queue.iter_tasks()}


def test_score_merge_recovery_keeps_metadata(queue, monkeypatch):
    task = next(t for t in queue.iter_tasks() if t.track == flush.SCORE)
    response = json.dumps([
        dict(arxiv_id=paper["arxiv_id"], dimensions={d["key"]: 7 for d in task.rubric["dimensions"]})
        for paper in task.papers
    ])
    atomic = flush.atomic_json_write

    def fail_after_commit(path, value):
        if path == queue.output_path(task.relative_path):
            raise OSError("simulated interruption")
        atomic(path, value)

    monkeypatch.setattr(flush, "atomic_json_write", fail_after_commit)
    with pytest.raises(OSError):
        queue.save(task, flush.CallResult("ok", response), flush.DEFAULT_MODELS[1])
    assert not queue.output_path(task.relative_path).exists()
    monkeypatch.setattr(flush, "atomic_json_write", atomic)
    queue.recover()
    assert not list((queue.out_dir / ".pending").glob("*.json"))
    saved = json.loads(queue.output_path(task.relative_path).read_text())
    with closing(sqlite3.connect(queue.paper_db)) as db:
        for pid, score in saved["scores"].items():
            meta = json.loads(db.execute("SELECT meta_json FROM papers WHERE id=?", (pid,)).fetchone()[0])
            assert meta["keep"] == "original"
            assert meta["claude_score"] == score
            assert score["total_score"] == 7.0 and score["model"] == flush.DEFAULT_MODELS[1]
    assert len([t for t in queue.iter_tasks() if t.track == flush.SCORE]) == 1


def _live(weekly, five):
    return flush.parse_agy_usage(
        QUOTA.replace("100%  2026-12-04", f"{weekly}%  2026-12-04")
        .replace("100%  2026-12-03", f"{five}%  2026-12-03")
    )


def test_daemon_short_reset_then_weekly_complete(queue, monkeypatch):
    snapshots = iter([_live(100, 100), _live(75, 0), _live(75, 0), _live(75, 100), _live(0, 60)])
    timeline = []
    phases = []

    def probe(binary):
        assert binary == "/fake/agy"
        snapshot = next(snapshots)
        timeline.append(("probe", snapshot["five_hour_remaining_pct"]))
        return snapshot

    class Runner:
        binary = "/fake/agy"

        def call(self, prompt, model, **kwargs):
            timeline.append(("call", kwargs["conversation_id"]))
            return flush.CallResult("ok", "Verified artifact\r\n", "sticky")

    def save_state(path, state):
        if path.name == "STATE.json":
            phases.append(state["phase"])
        atomic(path, state)

    # 单项目使重置前后的两次任务复用同一会话。
    with closing(sqlite3.connect(queue.data_dir / "research_projects.db")) as db, db:
        db.execute("UPDATE research_projects SET status='archived' WHERE id != 'mem'")
    with flush.center.edit_state(queue.data_dir) as state:
        flush.center.authorize_flush(state["pools"][flush.POOL])
    atomic = flush.atomic_json_write
    monkeypatch.setattr(flush, "atomic_json_write", save_state)
    monkeypatch.setattr(flush, "probe_agy_usage", probe)
    daemon = flush.FlushDaemon(queue, Runner(), workers=2, usage_check_interval=1,
                               sleep_poll_s=0.001, stop=Event())
    assert daemon.run() == 0
    assert timeline == [
        ("probe", 100), ("call", ""), ("probe", 0), ("probe", 0),
        ("probe", 100), ("call", "sticky"), ("probe", 60),
    ]
    assert list(dict.fromkeys(phases)) == [
        "STARTING", "ACTIVE_FLUSH", "WAITING_FOR_5H_RESET", "WEEKLY_FLUSH_COMPLETE",
    ]
    assert phases.count("ACTIVE_FLUSH") >= 2
    state = json.loads((queue.out_dir / "STATE.json").read_text())
    assert state["phase"] == "WEEKLY_FLUSH_COMPLETE" and state["completed_tasks"] == 2
    ledger = (queue.out_dir / "LEDGER.jsonl").read_text().splitlines()
    assert [json.loads(line)["kind"] for line in ledger] == ["ok", "ok"]
    assert "WEEKLY_FLUSH_COMPLETE" in (queue.out_dir / "FLUSH_SUMMARY.md").read_text()
    assert flush.center.load_state(queue.data_dir)["pools"][flush.POOL]["mode"] == "reserve"


def test_all_models_exhausted_waits_with_stale_positive_meter(queue, monkeypatch):
    before = _live(60, 3)
    reset = dict(_live(60, 100), five_hour_reset_at="2026-12-04T01:12:00+08:00")
    samples = iter([before, before, before, before, reset, _live(0, 98)])
    calls = []
    phases = []

    def probe(_):
        phases.append(json.loads((queue.out_dir / "STATE.json").read_text())["phase"])
        return next(samples)

    class Runner:
        binary = "/fake/agy"

        def call(self, prompt, model, **kwargs):
            calls.append(model)
            if len(calls) <= 2:
                return flush.CallResult("quota_exhausted")
            return flush.CallResult("ok", "Done")

    monkeypatch.setattr(flush, "probe_agy_usage", probe)
    daemon = flush.FlushDaemon(queue, Runner(), workers=1, sleep_poll_s=0.001,
                               usage_check_interval=1, stop=Event())
    assert daemon.run() == 0
    assert calls == [*flush.DEFAULT_MODELS, flush.DEFAULT_MODELS[0]]
    assert phases.count("WAITING_FOR_5H_RESET") == 2


def test_daemon_resumes_saved_conversation_and_skips_artifact(queue, monkeypatch):
    calls = []

    class Runner:
        binary = "/fake/agy"

        def call(self, prompt, model, **kwargs):
            calls.append((prompt, kwargs["conversation_id"]))
            return flush.CallResult("ok", "Done", "saved-conversation")

    with closing(sqlite3.connect(queue.data_dir / "research_projects.db")) as db, db:
        db.execute("UPDATE research_projects SET status='archived' WHERE id != 'mem'")
    monkeypatch.setattr(flush, "probe_agy_usage", lambda _: _live(90, 90))
    for _ in range(2):
        daemon = flush.FlushDaemon(queue, Runner(), max_tasks=1, stop=Event())
        assert daemon.run() == 0
    assert calls[0][1] == "" and "Memory transfer" in calls[0][0]
    assert calls[1][1] == "saved-conversation" and "Go/No-Go" in calls[1][0]
    artifacts = sorted(p.name for p in (queue.out_dir / flush.REVIEW).glob("*/*.md"))
    assert artifacts == ["01_reviewer2_fatal_flaws.md", "02_kill_test_protocol.md"]
