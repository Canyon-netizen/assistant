"""高产模式的本地分包、交付与并发回归。"""
import json
import sqlite3
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from itertools import groupby

import pytest

from mcp_server.state import add_note, connect_state
from reading.four_part import REQUIRED
from reading.prompts import FOUR_PART_SYSTEM
from scripts.quota import minimax_quota_daemon as daemon
from scripts.quota import quota_tracks_max_yield as tracks

B, C, A = tracks.MAX_YIELD_TRACKS
VALID = {key: f"{key} 的论文证据" for key in REQUIRED}
FENCE = chr(96) * 3


@pytest.fixture(autouse=True)
def local_only(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("测试不得启动真实 CLI")

    monkeypatch.setattr(daemon.subprocess, "Popen", forbidden)
    daemon.STOP_EVENT.clear()
    yield
    daemon.STOP_EVENT.clear()


@pytest.fixture
def queue(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    with closing(sqlite3.connect(data / "papers.db")) as conn, conn:
        conn.executescript("""
            CREATE TABLE papers(id TEXT PRIMARY KEY,title,abstract,year INTEGER,venue,url);
            CREATE TABLE chunks(paper_id,seq INTEGER,text);
            CREATE INDEX chunks_by_paper ON chunks(paper_id);
        """)
        for i in range(17):
            paper_id = f"p{i:02d}"
            conn.execute("INSERT INTO papers VALUES (?,?,?,?,?,?)",
                         (paper_id, f"Paper {i}", f"Abstract {i}", 2025, "ACL", ""))
            conn.execute("INSERT INTO chunks VALUES (?,?,?)", (paper_id, 1, f"Excerpt for {paper_id}"))
    with closing(sqlite3.connect(data / "research_projects.db")) as conn, conn:
        conn.executescript("""
            CREATE TABLE research_projects(id TEXT PRIMARY KEY,title,objective,status);
            CREATE TABLE project_papers(project_id,paper_id,state);
        """)
        for i in range(5):
            conn.execute("INSERT INTO research_projects VALUES (?,?,?,?)",
                         (f"pr{i}", f"Project {i}", f"Objective {i}", "active" if i < 4 else "archived"))
            conn.execute("INSERT INTO project_papers VALUES (?,?,'active')", (f"pr{i}", f"p{i:02d}"))
        conn.execute("INSERT INTO project_papers VALUES ('pr0','absent','active'), ('pr0','p16','removed')")
    with closing(connect_state(data / "assistant_state.db")) as db:
        add_note(db, "p16", "four-part", "已有速览")
        add_note(db, "p00", "deep-dive", "已有精读")
    repo = tmp_path / "repo"
    for subsystem in ("core", "app/backend", "reading", "workflows", "skills"):
        directory = repo / subsystem
        directory.mkdir(parents=True)
        (directory / "worker.py").write_text("first = 1\nsecond = 2\n")
    (repo / "core" / "helper.py").write_text("def helper():\n    return 42\n")
    return daemon.ResearchTaskQueue(data, repo_root=repo, cache_mode="max_yield",
                                    ultra_bundle_papers=4, ultra_bundle_chars=20_000)


def grouped(queue, window=1, completed=None):
    tasks = queue.tasks(window, completed or {}, set())
    return [list(group) for _, group in groupby(tasks, key=lambda task: task.cache_group)]


@pytest.mark.parametrize(("mode", "expected"), [
    ("standard", (6, 12, 220_000, 220_000, 20, 135_000, 240.0, None)),
    ("ultra", (6, 12, 220_000, 220_000, 30, 170_000, 240.0, "low")),
    ("max_yield", (12, 20, 980_000, 920_000, 60, 460_000, 240.0, "low")),
])
def test_cli_defaults(mode, expected):
    args = daemon.parse_args(["--cache-mode", mode])
    assert (args.workers, args.ultra_bundle_papers, args.ultra_bundle_chars, args.code_bundle_chars,
            args.session_max_turns, args.session_max_context, args.session_idle_ttl, args.effort) == expected


def test_cli_defaults_m4_uses_high_cache_profile():
    args = daemon.parse_args(["--cache-mode", "max_yield", "--models", "minimax/MiniMax-M4"])
    assert (args.workers, args.ultra_bundle_papers, args.ultra_bundle_chars, args.code_bundle_chars,
            args.session_max_turns, args.session_max_context, args.session_idle_ttl, args.effort) == (
        3, 20, 450_000, 280_000, 60, 375_000, 600.0, "low",
    )


def test_cli_overrides():
    args = daemon.parse_args(["--cache-mode", "max_yield", "--workers", "2", "--ultra-bundle-papers", "5",
                              "--ultra-bundle-chars", "60000", "--code-bundle-chars", "40000",
                              "--session-max-turns", "11", "--session-max-context", "90000",
                              "--session-idle-ttl", "180", "--effort", "medium"])
    assert (args.workers, args.ultra_bundle_papers, args.ultra_bundle_chars, args.code_bundle_chars,
            args.session_max_turns, args.session_max_context, args.session_idle_ttl, args.effort) == (
        2, 5, 60_000, 40_000, 11, 90_000, 180.0, "medium",
    )


def test_four_part_groups_and_prompt(queue):
    queue.ultra_bundle_papers = 7
    packs = [group for group in grouped(queue) if group[0].track == B]
    assert [len(group) for group in packs] == [7, 9]
    assert queue._noted_papers() == {"p00"}
    assert {task.note_paper_id for group in packs for task in group} == {f"p{i:02d}" for i in range(16)}
    assert all(tuple(task.target_paper_id for task in group) == group[0].paper_ids for group in packs)
    first, second = packs[0][:2]
    with closing(sqlite3.connect(queue.papers_db)) as conn, conn:
        conn.execute("UPDATE chunks SET text=? WHERE paper_id=?", ("Long excerpt " * 3000, first.target_paper_id))
    prepared, sources, papers = queue.prepare_for_session(first, loaded_sources=set(), loaded_papers=set())
    assert prepared.prompt.startswith(FOUR_PART_SYSTEM)
    assert not sources and papers == set(first.paper_ids)
    assert all(f"论文 [{paper_id}]" in prepared.prompt for paper_id in papers)
    assert prepared.note_input["input_used"] > queue.ultra_bundle_chars // len(papers)
    assert prepared.note_input["truncated"]
    delta, sources, new = queue.prepare_for_session(second, loaded_sources=set(), loaded_papers=papers)
    assert len(delta.prompt) < 400 and f"[{second.target_paper_id}]" in delta.prompt and "严格 JSON" in delta.prompt
    assert "Excerpt for" not in delta.prompt and not sources and not new


@pytest.mark.parametrize("raw", ["[]", "garbage", '{"tldr":"only"}', json.dumps(
    {**VALID, "result": "  结果与对比结论请参考摘要与正文。  "}, ensure_ascii=False,
), json.dumps({**VALID, "result": 1})])
def test_validator_rejects_invalid_notes(raw):
    assert tracks.validate_four_part_output(raw) is None


def test_delivery_validation_and_idempotent_replay(queue, tmp_path, monkeypatch):
    first, second = grouped(queue)[0][:2]
    out = tmp_path / "out"
    store = daemon.RunStore(out, 18_000)
    raw = f"<think>{{ignore}}</think>\n{FENCE}json\n" + json.dumps({
        **VALID, "title": "password=example-secret", "contributions": ["一个贡献"],
        "follow_up_questions": [3], "other": "unused",
    }, ensure_ascii=False) + f"\n{FENCE}"
    expected = {**VALID, "title": "password=example-secret", "contributions": ["一个贡献"]}
    assert json.loads(tracks.validate_four_part_output(raw)) == expected

    # 模拟笔记已写入、任务回执尚未落盘时中断。
    def interrupted(*args):
        raise OSError("interrupted before receipt")

    with monkeypatch.context() as patch:
        patch.setattr(daemon, "append_receipt", interrupted)
        with pytest.raises(OSError, match="interrupted"):
            store.deliver(first, queue.prepare(first), daemon.MODELS[0], daemon.CallResult("ok", raw), queue, True)
    pending = json.loads(store.pending_path.read_text())
    assert pending["note"]["kind"] == "four-part"
    store.recover_delivery(queue)
    assert store.completed[first.task_id]["notes_written"] == 1
    assert json.loads((out / first.path).read_text()) == {**expected, "title": "password=[REDACTED]"}

    result = daemon.CallResult("ok", "Invalid JSON password=example-secret")
    store.deliver(second, queue.prepare(second), daemon.MODELS[0], result, queue, True)
    assert store.completed[second.task_id]["notes_written"] == 0
    assert (out / second.path).read_text() == "Invalid JSON password=[REDACTED]\n"
    with closing(sqlite3.connect(queue.state_db)) as conn:
        rows = conn.execute(
            "SELECT paper_id,content,provenance_json FROM paper_notes WHERE kind='four-part' AND paper_id!='p16'"
        ).fetchall()
    assert len(rows) == 1 and rows[0][:2] == (first.target_paper_id, (out / first.path).read_text())
    provenance = json.loads(rows[0][2])
    assert provenance["run_id"] == pending["note"]["run_id"]
    assert provenance["version"] == "four-part@m30-v1"


def test_project_packs_anchor_overlap_and_delta(queue):
    with closing(sqlite3.connect(queue.projects_db)) as conn, conn:
        conn.executemany("INSERT INTO project_papers VALUES ('pr0',?,'active')",
                         [(f"p{i:02d}",) for i in range(1, 8)])
    groups = [group for group in grouped(queue) if group[0].track == C]
    assert {group[0].project.id for group in groups} == {"pr0", "pr1", "pr2", "pr3"}
    packs = [group for group in groups if group[0].project.id == "pr0"]
    assert [group[0].paper_ids for group in packs] == [
        ("p00", "p01", "p02", "p03"), ("p00", "p01", "p04", "p05"), ("p00", "p01", "p06", "p07"),
    ]
    assert all(len(group) == 30 and len({task.task_id for task in group}) == 30 for group in packs)
    first, second = packs[0][:2]
    initial, _, loaded = queue.prepare_for_session(first, loaded_sources=set(), loaded_papers=set())
    delta, _, new = queue.prepare_for_session(second, loaded_sources=set(), loaded_papers=loaded)
    assert "Excerpt for p00" in initial.prompt
    assert "课题：Project 0\n目标：Objective 0" in delta.prompt
    assert "[paper_id]" in delta.prompt and "Excerpt for" not in delta.prompt and not new
    assert first.path.startswith("project_mega_dossiers/")
    with closing(sqlite3.connect(queue.papers_db)) as conn, conn:
        conn.execute("UPDATE chunks SET text=? WHERE paper_id IN ('p02','p03')", ("长" * 15_000,))
    packs = [group[0].paper_ids for group in grouped(queue) if group[0].track == C and group[0].project.id == "pr0"]
    assert len(packs) > 3 and all(len(pack) <= 4 for pack in packs)
    assert set().union(*map(set, packs)) == {f"p{i:02d}" for i in range(8)}


def test_code_pack_material_and_revision_check(queue):
    core = queue.repo_root / "core"
    (core / "linked.py").symlink_to(core / "worker.py")
    (core / "linked_dir").symlink_to(queue.repo_root / "skills", target_is_directory=True)
    for ignored in ("tests", "__pycache__"):
        (core / ignored).mkdir()
        (core / ignored / "ignored.py").write_text("forbidden = 1\n")
    (core / "empty.py").write_text(" ")
    (core / "invalid.py").write_bytes(bytes([255]))
    groups = [group for group in grouped(queue) if group[0].track == A]
    assert len(groups) == 4 and all(len(group) == 24 for group in groups)
    first, second = groups[0][:2]
    assert {key[0] for key in first.code_pack_files} == {"core/helper.py", "core/worker.py"}
    assert len(groups[2][0].code_pack_files) == 2
    prepared, loaded, papers = queue.prepare_for_session(first, loaded_sources=set(), loaded_papers=set())
    assert loaded == set(first.code_pack_files) and not papers
    assert "=== FILE: core/helper.py (lines 1..2) ===\n   1 def helper():" in prepared.prompt
    assert "=== FILE: core/worker.py (lines 1..2) ===\n   1 first = 1\n   2 second = 2" in prepared.prompt
    delta, new, _ = queue.prepare_for_session(second, loaded_sources=loaded, loaded_papers=set())
    assert "first = 1" not in delta.prompt and not new
    assert "sqlite_locking_tx" in delta.prompt and "防御性只读" in delta.prompt and len(delta.prompt) < 650
    assert first.path.startswith("mega_code_audits/")
    (core / "worker.py").write_text("new_revision = 1\n")
    args = daemon.parse_args(["--cache-mode", "max_yield"])
    store = daemon.RunStore(queue.data_dir / "out", 18_000)
    worker = daemon.QuotaDaemon(args, daemon.McodeRunner("/fake/mcode"), store, queue)
    try:
        result = worker._do_work(daemon.Work(first), daemon.MODELS[0])
    finally:
        worker.worker_sessions[0].close()
    assert result.kind == "source_missing" and not result.attempted


def test_large_code_file_packs_stay_within_budget(queue):
    source = queue.repo_root / "core" / "large.py"
    source.write_text("value = 42  # padded line\n" * 1300)
    packs = [group[0] for group in grouped(queue) if group[0].track == A]
    ranges = [(start, end) for task in packs for path, _, start, end in task.code_pack_files
              if path == "core/large.py"]
    assert len(ranges) > 1
    assert [i for start, end in ranges for i in range(start, end)] == list(range(1300))
    for task in packs:
        prompt = queue.prepare(task).prompt
        material = prompt.split("[待分析的材料]\n", 1)[1].split("\n\n[本次任务指令]", 1)[0]
        assert len(material) <= task.bundle_char_budget


def test_code_bundle_chars_tighter_cap_splits_m4_code_packs(queue):
    queue.ultra_bundle_chars = 450_000
    queue.code_bundle_chars = 6_000
    (queue.repo_root / "core" / "large_m4.py").write_text("value = 42  # padded m4 line\n" * 400)
    packs = [group[0] for group in grouped(queue) if group[0].track == A]
    core_packs = [task for task in packs if any(path == "core/large_m4.py" for path, *_ in task.code_pack_files)]
    assert len(core_packs) >= 2
    for task in core_packs:
        assert task.bundle_char_budget == 6_000
        prompt = queue.prepare(task).prompt
        material = prompt.split("[待分析的材料]\n", 1)[1].split("\n\n[本次任务指令]", 1)[0]
        assert len(material) <= 6_000


def test_project_first_divergent_then_codebase_and_opt_in_ultra(queue):
    D = tracks.DIVERGENT_IDEATION
    groups = grouped(queue)
    track_seq = [group[0].track for group in groups]
    # 默认停用 #4 ultra_dossiers，顺序为：四段回填 -> 课题 30 视角档案 -> 新课题发散推荐 -> 代码库审计。
    assert not any(group[0].path.startswith("ultra_dossiers/") for group in groups)
    assert track_seq == [B] * 4 + [C] * 4 + [D] * 2 + [A] * 4
    assert all(group[0].path.startswith("divergent/W1_") and len(group) == 8 for group in groups[8:10])
    completed = {task.task_id: {} for group in groups for task in group}
    assert not grouped(queue, completed=completed)
    # 下一窗口产生新一轮不重复的发散新课题种子。
    next_groups = grouped(queue, window=2, completed=completed)
    assert len(next_groups) == 2 and all(g[0].track == D and g[0].path.startswith("divergent/W2_") for g in next_groups)

    # 在宪章显式开启 allow_ultra_dossiers 后才重新启用 #4 兜底池；并遵守 allowed_project_ids 与开关。
    (queue.data_dir / "quota_command_center.json").write_text(json.dumps({
        "charter": {
            "allowed_project_ids": ["pr0"],
            "allow_four_part_backfill": False,
            "allow_frontier_exploration": False,
            "allow_codebase_audit": False,
            "allow_ultra_dossiers": True,
        },
        "proposals": [],
    }), encoding="utf-8")
    scoped = grouped(queue)
    assert scoped[0][0].track == C and scoped[0][0].project.id == "pr0"
    assert sum(1 for g in scoped if g[0].track == C) == 1
    assert not any(g[0].track in (B, D, A) for g in scoped)
    assert any(g[0].path.startswith("ultra_dossiers/W1_") for g in scoped)


def test_divergent_delivery_persists_proposals_and_syncs_knowledge(queue, tmp_path):
    D = tracks.DIVERGENT_IDEATION
    div_groups = [g for g in grouped(queue) if g[0].track == D]
    assert div_groups
    task = div_groups[0][-1]  # 08_redteam_tournament
    out = tmp_path / "out"
    store = daemon.RunStore(out, 18_000)
    cards_payload = json.dumps([{
        "title": "跨视角动态物理语义编译基准",
        "core_insight": "融合程序化建筑与时序验证",
        "evidence_ids": ["p00", "p01"],
        "why_unsolved": "缺乏统一评测协议",
        "kill_test": "2 天小样本对照",
        "min_verification_cost": "2 days",
        "expected_gain": "验证跨视角泛化增益",
        "novelty_score": 0.85,
        "impact_score": 0.8,
        "feasibility_score": 0.9,
    }], ensure_ascii=False)
    raw = f"# 红队精选\n\n{FENCE}json\n{cards_payload}\n{FENCE}\n"
    store.deliver(task, queue.prepare(task), daemon.MODELS[0], daemon.CallResult("ok", raw), queue, True)
    saved = json.loads((queue.data_dir / "quota_command_center.json").read_text(encoding="utf-8"))
    assert len(saved["proposals"]) == 1
    prop = saved["proposals"][0]
    assert prop["title"] == "跨视角动态物理语义编译基准"
    assert prop["project_id"] == ""
    assert prop["source_pool"] == "minimax_5h"
    assert task.path in prop["evidence_paths"]
    assert (queue.data_dir / "quota_knowledge.db").is_file()


def test_drained_fallback_finishes_window(queue, tmp_path, monkeypatch):
    store = daemon.RunStore(tmp_path / "out", 18_000)
    args = daemon.parse_args(["--cache-mode", "max_yield"])
    worker = daemon.QuotaDaemon(args, daemon.McodeRunner("/fake/mcode"), store, queue)
    store.state.tasks_finished = 1
    monkeypatch.setattr(queue, "tasks", lambda *args: iter(()))
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        worker._drain(pool)
    assert store.state.completion_reason == "queue_exhausted"


def test_daemon_run_uses_all_slots_and_sticky_sessions(queue, tmp_path):
    D = tracks.DIVERGENT_IDEATION
    out = tmp_path / "out"
    args = daemon.parse_args(["--cache-mode", "max_yield", "--workers", "12",
                              "--max-tasks-per-window", "24", "--max-windows", "1"])
    turns = Counter()
    cold_tracks = Counter()
    barrier = threading.Barrier(12)
    lock = threading.Lock()

    class Runner:
        def call(self, model, prompt, effort, *, track, project_id, session_id, cwd):
            with lock:
                turns[cwd] += 1
                turn = turns[cwd]
                if not session_id:
                    cold_tracks[track] += 1
            assert effort == "low" and bool(session_id) == (turn > 1)
            if turn == 1:
                assert "[待分析的材料]" in prompt
            else:
                assert session_id == cwd and "[待分析的材料]" not in prompt
                if track == C:
                    assert project_id and "课题：" in prompt and "目标：" in prompt
            barrier.wait(timeout=10)
            body = {
                A: f"{FENCE}json\n[]\n{FENCE}",
                B: json.dumps(VALID),
                C: "## 有证据的综合 [p00]",
                D: f"## 跨领域新课题\n{FENCE}json\n[]\n{FENCE}",
            }[track]
            usage = daemon.TokenUsage(200 if session_id else 245_000, 600, 245_000 if session_id else 0, exact=True)
            return daemon.CallResult("ok", body, usage, session_id=cwd)

    store = daemon.RunStore(out, 18_000)
    daemon.QuotaDaemon(args, Runner(), store, queue).run()
    # 12 路槽位按新优先级认领：4 组四段 + 4 组课题深度档案 + 2 组发散新课题 + 2 组代码审计。
    assert cold_tracks == {B: 4, C: 4, D: 2, A: 2}
    assert len(turns) == 12 and set(turns.values()) == {2}
    assert store.state.stats.notes_written == 8 and store.state.stats.deliverables_written == 24
    assert store.state.stats.cache_read_tokens == 12 * 245_000
    dashboard = (out / "DASHBOARD.md").read_text()
    assert f"| {tracks.MAX_YIELD_ALL_TRACKS[B]} | 8 | 0 |" in dashboard
    assert f"| {tracks.MAX_YIELD_ALL_TRACKS[C]} | 8 | 0 |" in dashboard
    assert f"| {tracks.MAX_YIELD_ALL_TRACKS[D]} | 4 | 0 |" in dashboard
    assert f"| {tracks.MAX_YIELD_ALL_TRACKS[A]} | 4 | 0 |" in dashboard
    assert len(list((out / "project_mega_dossiers").glob("*/*.md"))) == 8
    assert len(list((out / "divergent").glob("*/*.md"))) == 4
    assert len(list((out / "mega_code_audits").glob("*/*.md"))) == 4
    with closing(sqlite3.connect(queue.state_db)) as conn:
        rows = conn.execute("SELECT provenance_json FROM paper_notes WHERE kind='four-part' AND paper_id!='p16'").fetchall()
    assert len(rows) == 8 and all("chunks=1" in json.loads(row[0])["note"] for row in rows)


def test_fallback_runs_after_primary_delivery(queue, tmp_path, monkeypatch):
    (queue.data_dir / "quota_command_center.json").write_text(
        json.dumps({"charter": {"allow_ultra_dossiers": True}, "proposals": []}),
        encoding="utf-8",
    )
    groups = grouped(queue)
    primary = [groups[index][0] for index in range(3)]
    fallback = next(g[0] for g in groups if g[0].path.startswith("ultra_dossiers/"))
    tasks = (*primary, fallback)
    monkeypatch.setattr(queue, "tasks", lambda *args: iter(tasks))
    args = daemon.parse_args(["--cache-mode", "max_yield", "--max-windows", "1"])
    store = daemon.RunStore(tmp_path / "out", 18_000)

    class Runner:
        def call(self, model, prompt, effort, *, track, **options):
            if track == fallback.track:
                assert all(task.task_id in store.completed for task in primary)
            output = json.dumps(VALID) if track == B else "本地交付"
            return daemon.CallResult("ok", output)

    daemon.QuotaDaemon(args, Runner(), store, queue).run()
    assert set(store.completed) == {task.task_id for task in tasks}
    assert store.state.completion_reason == "queue_exhausted"
