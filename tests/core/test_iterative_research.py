"""Tests for core.quota.iterative_research and its quota center integration."""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend.quota_command_api import register_quota_command_routes
from core import quota_command_center as center
from core.quota import iterative_research as ir


@dataclass
class _DummyTask:
    task_id: str
    track: str
    title: str
    path: str
    profile: str
    instructions: str
    paper_ids: tuple[str, ...] = ()
    cache_group: str = ""
    bundle_char_budget: int = 0
    nightly_priority: int = 0


def _sample_library() -> tuple[list[dict], dict[str, tuple[str, ...]]]:
    library = [
        {"id": "p_urban_1", "title": "CityCode: Executable 3D Urban Buildings", "year": 2026, "chunk_count": 10},
        {"id": "p_urban_2", "title": "EnterCity: Observation-Grounded Building Programs", "year": 2026, "chunk_count": 9},
        {"id": "p_urban_3", "title": "GS4City: Hierarchical Urban Gaussian Splatting", "year": 2026, "chunk_count": 8},
        {"id": "p_urban_4", "title": "Mem2Code2Place: Cross-View Building Localization", "year": 2026, "chunk_count": 7},
        {"id": "p_cross_1", "title": "SpecWM: Verification-Guided Streaming World Models", "year": 2026, "chunk_count": 11},
        {"id": "p_cross_2", "title": "EPISTEME: Trustworthy Agents via Tool Intent", "year": 2026, "chunk_count": 10},
        {"id": "p_cross_3", "title": "FANE: Rule-Consistent Neural Simulation Engine", "year": 2026, "chunk_count": 9},
        {"id": "p_cross_4", "title": "One Step, Four Clocks: GUI Agent Timing Drift", "year": 2026, "chunk_count": 8},
    ]
    attached = {"proj_urban": ("p_urban_1", "p_urban_2", "p_urban_3", "p_urban_4")}
    return library, attached


def _fp(*parts: str) -> str:
    return "_".join(str(p).replace(":", "_") for p in parts)[:24]


def test_backward_compat_disabled_without_explicit_flag_or_file(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    out_dir = tmp_path / "out"
    data_dir.mkdir()
    out_dir.mkdir()
    policy = ir.read_charter_iterative_policy(data_dir, out_dir)
    assert policy["enabled"] is False
    lib, attached = _sample_library()
    tasks = ir.build_iterative_research_tasks(
        lib, {}, attached, 1, 400_000, 6, _fp, lambda x: x,
        task_type=_DummyTask, data_dir=data_dir, out_dir=out_dir, disable_web_sweep=True,
    )
    assert tasks == []


def test_five_stage_progression_context_and_cross_domain_isolation(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    out_dir = tmp_path / "out"
    data_dir.mkdir()
    with center.edit_state(data_dir) as st:
        st["charter"]["allow_iterative_research"] = True
        st["charter"]["allowed_project_ids"] = ["proj_urban"]
    ir.upsert_direction(out_dir, {
        "id": "dir_city_cwm",
        "title": "Hybrid Code x GS City World Model",
        "thesis": "初始论点：代码骨架 + 高斯外观绑定",
        "key_evidence_ids": ["p_urban_1"],
    })
    # Add 2 more active directions so seed_discovery isn't triggered
    ir.upsert_direction(out_dir, {"id": "dir_2", "title": "Part RLVR", "thesis": "t2"})
    ir.upsert_direction(out_dir, {"id": "dir_3", "title": "TTT Urban", "thesis": "t3"})

    lib, attached = _sample_library()

    # Round 1: keypoint_synthesis (main domain)
    tasks1 = ir.build_iterative_research_tasks(
        lib, {}, attached, 10, 400_000, 4, _fp, lambda x: x,
        task_type=_DummyTask, data_dir=data_dir, out_dir=out_dir, disable_web_sweep=True,
    )
    t1 = next(t for t in tasks1 if t.task_id.startswith("iter:dir_city_cwm:"))
    assert "R1:keypoint_synthesis" in t1.task_id
    assert any(pid.startswith("p_urban_") for pid in t1.paper_ids)

    r1_file = out_dir / t1.path
    r1_file.parent.mkdir(parents=True, exist_ok=True)
    r1_body = (
        "## R1 分析\n代码骨架解决了物理碰撞。\n\n"
        '```json\n{"updated_thesis": "R1凝练论点：局部锚点绑定", "open_questions": ["如何防止跨步撕裂？"], "rejected_hype": []}\n```'
    )
    r1_file.write_text(r1_body, encoding="utf-8")
    ir.handle_iterative_delivery(data_dir, out_dir, t1.task_id, t1.track, t1.path, t1.title, r1_body, t1.paper_ids)

    # Round 2: cross_domain_transfer MUST exclude main-domain attached papers
    tasks2 = ir.build_iterative_research_tasks(
        lib, {}, attached, 10, 400_000, 4, _fp, lambda x: x,
        task_type=_DummyTask, data_dir=data_dir, out_dir=out_dir, disable_web_sweep=True,
    )
    t2 = next(t for t in tasks2 if t.task_id.startswith("iter:dir_city_cwm:"))
    assert "R2:cross_domain_transfer" in t2.task_id
    assert set(t2.paper_ids).isdisjoint({"p_urban_1", "p_urban_2", "p_urban_3", "p_urban_4"})
    assert "R1凝练论点：局部锚点绑定" in t2.instructions
    assert "如何防止跨步撕裂？" in t2.instructions

    r2_file = out_dir / t2.path
    r2_file.parent.mkdir(parents=True, exist_ok=True)
    r2_body = '## R2 跨域借鉴\n\n```json\n{"updated_thesis": "R2融合SpecWM验证信号", "open_questions": ["如何评估热点？"], "rejected_hype": []}\n```'
    r2_file.write_text(r2_body, encoding="utf-8")
    ir.handle_iterative_delivery(data_dir, out_dir, t2.task_id, t2.track, t2.path, t2.title, r2_body, t2.paper_ids)

    # Advance through R3, R4, and R5 redteam ready_for_experiment -> proposal persisted
    for expected_stage, verdict in (
        ("trending_concept_transfer", None),
        ("formulation_and_killtest", None),
        ("redteam_and_evolve", "ready_for_experiment"),
    ):
        cur_tasks = ir.build_iterative_research_tasks(
            lib, {}, attached, 10, 400_000, 4, _fp, lambda x: x,
            task_type=_DummyTask, data_dir=data_dir, out_dir=out_dir, disable_web_sweep=True,
        )
        tk = next(t for t in cur_tasks if t.task_id.startswith("iter:dir_city_cwm:"))
        assert expected_stage in tk.task_id
        p_out = out_dir / tk.path
        p_out.parent.mkdir(parents=True, exist_ok=True)
        payload = {"updated_thesis": f"updated_{expected_stage}", "open_questions": ["next_q"], "rejected_hype": ["空洞元宇宙"]}
        if verdict:
            payload["verdict"] = verdict
            payload["proposal"] = {
                "title": "锚点绑定高斯代码世界模型验证",
                "summary": "在6栋建筑上测局部改建PSNR与物理净空",
                "min_verification_cost": "1人日CPU+渲染",
                "expected_gain": "证明双轨表征可行性",
            }
        body = f"## {expected_stage}\n\n```json\n{json.dumps(payload, ensure_ascii=False)}\n```"
        p_out.write_text(body, encoding="utf-8")
        ir.handle_iterative_delivery(data_dir, out_dir, tk.task_id, tk.track, tk.path, tk.title, body, tk.paper_ids)

    state = ir.load_directions_state(out_dir)
    d = next(x for x in state["directions"] if x["id"] == "dir_city_cwm")
    assert d["current_round"] == 5
    assert d["next_stage_idx"] == 0
    assert d["status"] == "ready_for_experiment"
    assert "空洞元宇宙" in d["rejected_hype"]
    assert (ir.directions_dir(out_dir) / ir.DASHBOARD_FILE).is_file()

    qcc = center.load_state(data_dir)
    assert any(p["title"] == "锚点绑定高斯代码世界模型验证" for p in qcc["proposals"])


def test_seed_discovery_and_radar_delivery(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    out_dir = tmp_path / "out"
    data_dir.mkdir()
    (data_dir / "quota_command_center.json").write_text(
        json.dumps({"charter": {"allow_iterative_research": True, "allow_trending_web_radar": True}}),
        encoding="utf-8",
    )
    lib, attached = _sample_library()
    tasks = ir.build_iterative_research_tasks(
        lib, {}, attached, 56, 400_000, 4, _fp, lambda x: x,
        task_type=_DummyTask, data_dir=data_dir, out_dir=out_dir, disable_web_sweep=False,
    )
    tracks = {t.track for t in tasks}
    assert ir.TRENDING_RADAR_TRACK in tracks
    assert ir.ITERATIVE_RESEARCH_TRACK in tracks

    radar_task = next(t for t in tasks if t.track == ir.TRENDING_RADAR_TRACK)
    ir.handle_iterative_delivery(
        data_dir, out_dir, radar_task.task_id, radar_task.track, radar_task.path, radar_task.title,
        '```json\n{"concepts": ["RLVR", "4DGS"], "summary": "2026热点"}\n```',
    )
    assert ir.load_trending_radar(out_dir)["concepts"] == ["RLVR", "4DGS"]

    seed_task = next(t for t in tasks if t.task_id.startswith("seed_discovery:"))
    ir.handle_iterative_delivery(
        data_dir, out_dir, seed_task.task_id, seed_task.track, seed_task.path, seed_task.title,
        '```json\n{"directions": [{"id": "dir_auto_1", "title": "自动发现方向1", "thesis": "核心论点"}]}\n```',
    )
    assert any(d["id"] == "dir_auto_1" for d in ir.load_directions_state(out_dir)["directions"])


def test_api_iterative_directions_endpoints(tmp_path: Path, monkeypatch) -> None:
    data_dir = tmp_path / "data"
    out_dir = tmp_path / "out"
    data_dir.mkdir()
    out_dir.mkdir()
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(data_dir))
    monkeypatch.setenv("RA_QUOTA_WORK_DIR", str(out_dir))

    app = FastAPI()
    register_quota_command_routes(app)
    client = TestClient(app)

    resp = client.post("/api/quota-center/iterative-directions", json={
        "action": "upsert", "id": "dir_api_1", "title": "API方向", "thesis": "初始",
    })
    assert resp.status_code == 200
    assert resp.json()["direction"]["id"] == "dir_api_1"

    resp_status = client.post("/api/quota-center/iterative-directions", json={
        "action": "status", "id": "dir_api_1", "status": "paused", "note": "人工暂停",
    })
    assert resp_status.status_code == 200
    assert resp_status.json()["direction"]["status"] == "paused"

    resp_concepts = client.post("/api/quota-center/iterative-directions", json={
        "action": "concepts", "trending_concepts": ["Test-Time Compute", "RLVR"],
    })
    assert resp_concepts.status_code == 200
    assert resp_concepts.json()["trending_concepts"] == ["Test-Time Compute", "RLVR"]

    resp_get = client.get("/api/quota-center/iterative-directions")
    assert resp_get.status_code == 200
    body = resp_get.json()
    assert len(body["directions"]) == 1
    assert body["policy"]["trending_concepts"] == ["Test-Time Compute", "RLVR"]


def test_real_sqlite_row_and_daemon_queue_integration(tmp_path: Path, monkeypatch) -> None:
    from scripts.quota import minimax_quota_daemon as daemon

    data_dir = tmp_path / "data"
    out_dir = tmp_path / "out"
    data_dir.mkdir()
    out_dir.mkdir()
    with center.edit_state(data_dir) as st:
        st["charter"]["allow_iterative_research"] = True
        st["charter"]["allow_trending_web_radar"] = True
        st["charter"]["allow_codebase_audit"] = False
        st["charter"]["allow_four_part_backfill"] = False
        st["charter"]["allowed_project_ids"] = ["proj_1"]

    with sqlite3.connect(data_dir / "papers.db") as conn:
        conn.execute("CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT, abstract TEXT, year INT, venue TEXT, url TEXT)")
        conn.execute("CREATE TABLE chunks (id INTEGER PRIMARY KEY, paper_id TEXT, seq INT, text TEXT)")
        for idx in range(6):
            pid = f"2612.0000{idx}v1"
            title = f"Urban World Model Paper {idx}" if idx < 3 else f"Cross Domain RLVR Paper {idx}"
            conn.execute("INSERT INTO papers VALUES (?, ?, ?, ?, ?, ?)", (pid, title, "abstract text", 2026, "arXiv", f"https://arxiv.org/abs/{pid}"))
            conn.execute("INSERT INTO chunks (paper_id, seq, text) VALUES (?, ?, ?)", (pid, 0, f"Fulltext chunk for {title}"))

    with sqlite3.connect(data_dir / "research_projects.db") as conn:
        conn.execute("CREATE TABLE research_projects (id TEXT PRIMARY KEY, title TEXT, objective TEXT, status TEXT)")
        conn.execute("CREATE TABLE project_papers (project_id TEXT, paper_id TEXT, state TEXT)")
        conn.execute("INSERT INTO research_projects VALUES ('proj_1', 'coding world model', 'urban 3d', 'active')")
        for idx in range(3):
            conn.execute("INSERT INTO project_papers VALUES ('proj_1', ?, 'active')", (f"2612.0000{idx}v1",))

    ir.upsert_direction(out_dir, {"id": "dir_sqlite_test", "title": "Urban Code x GS", "thesis": "t"})
    monkeypatch.setattr(ir, "fetch_trending_web_snippets", lambda *a, **kw: ("mock radar", ""))

    queue = daemon.ResearchTaskQueue(
        data_dir, cache_mode="max_yield", ultra_bundle_papers=4, ultra_bundle_chars=120_000, out_dir=out_dir,
    )
    tasks = list(queue.tasks(58, set(), set()))
    tracks = {t.track for t in tasks}
    assert ir.TRENDING_RADAR_TRACK in tracks
    assert ir.ITERATIVE_RESEARCH_TRACK in tracks

    for task in tasks[:2]:
        prep, _, _ = queue.prepare_for_session(task, loaded_sources=set(), loaded_papers=set())
        assert prep is not None and prep.prompt


def test_hashed_dir_slug_delivery_advances_round_and_dashboard(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    out_dir = tmp_path / "out"
    data_dir.mkdir()
    with center.edit_state(data_dir) as st:
        st["charter"]["allow_iterative_research"] = True

    ir.upsert_direction(out_dir, {"id": "dir_01_hybrid", "title": "Hybrid Code x GS", "thesis": "init"})
    ir.upsert_direction(out_dir, {"id": "dir_02_rlvr", "title": "Part RLVR", "thesis": "init2"})
    ir.upsert_direction(out_dir, {"id": "dir_03_ttt", "title": "TTT Urban", "thesis": "init3"})

    lib, attached = _sample_library()
    tasks = ir.build_iterative_research_tasks(
        lib, {}, attached, 58, 400_000, 4, _fp, lambda x: f"{x}-abcdef123456",
        task_type=_DummyTask, data_dir=data_dir, out_dir=out_dir, disable_web_sweep=True,
    )
    t1 = next(t for t in tasks if t.task_id.startswith("iter:dir_01_hybrid:"))
    assert "dir_01_hybrid-abcdef123456/R01_keypoint_synthesis.md" in t1.path

    body = '## R1\n```json\n{"updated_thesis": "hashed_thesis", "open_questions": ["q_hash"], "rejected_hype": ["h1"]}\n```'
    ir.handle_iterative_delivery(data_dir, out_dir, "legacy_task_id", t1.track, t1.path, t1.title, body, t1.paper_ids)

    d = next(x for x in ir.load_directions_state(out_dir)["directions"] if x["id"] == "dir_01_hybrid")
    assert d["current_round"] == 1
    assert d["next_stage_idx"] == 1
    assert d["thesis"] == "hashed_thesis"
    assert "hashed_thesis" in (ir.directions_dir(out_dir) / ir.DASHBOARD_FILE).read_text(encoding="utf-8")
