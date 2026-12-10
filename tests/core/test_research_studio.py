"""Tests for core.quota.research_studio (Slide Decks, Kill Test Blueprints, Paper Writing Kits)."""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from core import quota_command_center as center
from core.quota import iterative_research as ir
from core.quota import research_studio as studio


@dataclass
class _DummyTask:
    task_id: str
    track: str
    title: str
    path: str
    profile: str
    instructions: str
    paper_ids: tuple[str, ...] = ()
    project: object = None
    cache_group: str = ""
    bundle_char_budget: int = 0
    nightly_priority: int = 0


def _fp(*parts: str) -> str:
    return "_".join(str(p).replace(":", "_") for p in parts)[:24]


def test_studio_backward_compat_disabled_by_default(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    out_dir = tmp_path / "out"
    data_dir.mkdir()
    out_dir.mkdir()
    assert studio.read_studio_policy(data_dir, out_dir)["enabled"] is False
    lib = [{"id": f"p{i}", "title": f"Urban {i}", "year": 2026, "chunk_count": 5} for i in range(6)]
    assert studio.build_research_studio_tasks(
        lib, {}, {}, 60, 500_000, 10, _fp, lambda x: x,
        task_type=_DummyTask, data_dir=data_dir, out_dir=out_dir,
    ) == []


def test_studio_sqlite_row_interleaving_cache_reuse_and_no_proposal_spam(tmp_path: Path) -> None:
    from scripts.quota import minimax_quota_daemon as daemon

    data_dir = tmp_path / "data"
    out_dir = tmp_path / "out"
    data_dir.mkdir()
    out_dir.mkdir()
    with center.edit_state(data_dir) as st:
        st["charter"]["allow_iterative_research"] = True
        st["charter"]["allow_research_studio"] = True
        st["charter"]["allow_codebase_audit"] = False
        st["charter"]["allow_four_part_backfill"] = False
        st["charter"]["allow_frontier_exploration"] = False
        st["charter"]["allowed_project_ids"] = ["proj_cwm"]

    with sqlite3.connect(data_dir / "papers.db") as conn:
        conn.execute("CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT, abstract TEXT, year INT, venue TEXT, url TEXT)")
        conn.execute("CREATE TABLE chunks (id INTEGER PRIMARY KEY, paper_id TEXT, seq INT, text TEXT)")
        for idx in range(10):
            pid = f"2612.1000{idx}v1"
            conn.execute("INSERT INTO papers VALUES (?, ?, ?, ?, ?, ?)", (pid, f"City World Model {idx}", "abstract", 2026, "arXiv", f"https://arxiv.org/abs/{pid}"))
            conn.execute("INSERT INTO chunks (paper_id, seq, text) VALUES (?, ?, ?)", (pid, 0, f"Fulltext for {pid}"))

    with sqlite3.connect(data_dir / "research_projects.db") as conn:
        conn.execute("CREATE TABLE research_projects (id TEXT PRIMARY KEY, title TEXT, objective TEXT, status TEXT)")
        conn.execute("CREATE TABLE project_papers (project_id TEXT, paper_id TEXT, state TEXT)")
        conn.execute("INSERT INTO research_projects VALUES ('proj_cwm', 'Coding World Model', 'urban modeling', 'active')")
        for idx in range(4):
            conn.execute("INSERT INTO project_papers VALUES ('proj_cwm', ?, 'active')", (f"2612.1000{idx}v1",))

    ir.upsert_direction(out_dir, {
        "id": "dir_99_other", "title": "Other Ready Dir", "thesis": "t_other",
        "status": "ready_for_experiment", "key_evidence_ids": ["2612.10000v1"],
    })
    ir.upsert_direction(out_dir, {
        "id": "dir_01_flagship", "title": "Flagship Hybrid Code x GS", "thesis": "t_flag",
        "status": "ready_for_experiment", "key_evidence_ids": ["2612.10001v1"],
    })

    queue = daemon.ResearchTaskQueue(
        data_dir, cache_mode="max_yield", ultra_bundle_papers=12, ultra_bundle_chars=600_000, out_dir=out_dir, disable_web_sweep=True,
    )
    tasks = list(queue.tasks(60, set(), set()))
    studio_tasks = [t for t in tasks if t.track in studio.STUDIO_TRACKS]
    tracks = {t.track for t in studio_tasks}
    assert tracks == set(studio.STUDIO_TRACKS)

    # Interleaving & flagship priority: first 3 distinct groups cover all 3 tracks & dir_01 precedes dir_99
    assert studio_tasks[0].track == studio.SLIDE_DECK_TRACK
    assert "dir_01_flagship" in studio_tasks[0].task_id
    assert studio_tasks[4].track == studio.EXPERIMENT_BLUEPRINT_TRACK
    assert studio_tasks[8].track == studio.PAPER_WRITING_TRACK

    # 4 lenses in a group share cache_group and session reuse returns short prompt
    group = studio_tasks[:4]
    assert len({t.cache_group for t in group}) == 1
    prep1, _, _ = queue.prepare_for_session(group[0], loaded_sources=set(), loaded_papers=set())
    prep2, _, _ = queue.prepare_for_session(group[1], loaded_sources=set(), loaded_papers=set(group[0].paper_ids))
    assert prep1 is not None and prep2 is not None
    assert "复用本周期会话内已加载的论文原文" in prep2.prompt
    assert len(prep2.prompt) < len(prep1.prompt)

    # Delivery writes artifacts + STUDIO_INDEX.md and NEVER spams proposals
    store = daemon.RunStore(out_dir, 18_000)
    store.deliver(group[1], prep2, daemon.MODELS[0], daemon.CallResult("ok", "---\nmarp: true\n---\n# Slide 1"), queue, True)
    assert (out_dir / group[1].path).is_file()
    index_md = (out_dir / studio.STUDIO_SUBDIR / studio.INDEX_FILE).read_text(encoding="utf-8")
    assert "组会Deck" in index_md
    assert json.loads((data_dir / "quota_command_center.json").read_text(encoding="utf-8"))["proposals"] == []
