"""配额知识索引、查询接口与报告的本地端到端判据。"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend.quota_knowledge_api import register_quota_knowledge_routes
from core import quota_knowledge as knowledge

_ROUTE = "/api/quota-knowledge"
_REPORT = "ACTIONABLE_CODE_AUDIT_REPORT"


@pytest.fixture
def store(tmp_path, monkeypatch):
    root = tmp_path / "quota"
    root.mkdir()
    data = tmp_path / "data"
    monkeypatch.setenv("RA_QUOTA_WORK_DIR", str(root))
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(data))
    monkeypatch.setattr(knowledge.paths, "resource_root", lambda: tmp_path / "resources")
    return root, data / "quota_knowledge.db"


def _write(root: Path, relative: str, text: str) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _card(**changes):
    return {
        "file": "core/demo.py", "lines": "12-15", "category": "correctness",
        "severity": "high", "issue": "Missed Paper Update", "symbol": "run",
        "impact": "Stale document", "fix": "Save atomically", "regression_test": "Test updates",
        **changes,
    }


def _fence(payload):
    return "```json\n" + json.dumps(payload, ensure_ascii=False) + "\n```\n"


def _seed_audits(root):
    first = "mega_code_audits/first audit.md"
    second = "code_audits/second.json"
    _write(root, first, "# Audit Paper\n\n" + _fence([
        _card(),
        _card(file="core/abtest.py", severity="medium", category="perf", issue="Slow"),
        _card(file="core/a_test.py", severity="info", category="style", issue="Clarity"),
    ]))
    _write(root, second, json.dumps({"findings": [
        _card(file="CORE/demo.py", category="Correctness",
              issue="  missed   paper UPDATE ", severity="critical"),
        _card(file="core/other.py", severity="P1", issue="Other"),
    ]}))
    return first, second


def test_resolution_priority(store, tmp_path, monkeypatch):
    root, db = store
    explicit = tmp_path / "explicit"
    explicit.mkdir()
    bundled = tmp_path / "resources/docs/minimax_quota_work"
    bundled.mkdir(parents=True)
    daemon = db.parent / "minimax_quota_daemon"
    daemon.mkdir(parents=True)
    assert knowledge.index_db_path() == db
    assert knowledge.index_db_path(tmp_path / "custom.db") == tmp_path / "custom.db"
    assert knowledge.resolve_quota_work_dir(explicit) == explicit
    assert knowledge.resolve_quota_work_dir(tmp_path / "missing") == root
    monkeypatch.delenv("RA_QUOTA_WORK_DIR")
    assert knowledge.resolve_quota_work_dir() == bundled
    bundled.rmdir()
    assert knowledge.resolve_quota_work_dir() == daemon
    daemon.rmdir()
    assert knowledge.resolve_quota_work_dir() is None
    assert knowledge.sync_knowledge_index()["status"] == "unavailable"
    assert not db.exists()


def test_indexes_all_tracks_and_filters_files(store, tmp_path):
    root, db = store
    for directory in knowledge.SUBDIR_TRACKS:
        _write(root, f"{directory}/topic/note.md", "# Retrieval\nvector evidence")
    json_path = "project_mega_dossiers/paper.json"
    _write(root, json_path, '{"title_en":"Research Memo","project_key":"P42","body":"vector"}')
    _write(root, "project_syntheses/topic/extra.md", "# Extra\n课题：实证项目\nvector")
    _write(root, "deep_dives/noheading.md", "plain text")
    _write(root, "deep_dives/large.md", "A" * 65_000)
    _write(root, "random/note.md", "# Ignore")
    _write(root, "DASHBOARD.md", "# Ignore")
    _write(root, "code_audits/STATE.json", "{}")
    _write(root, f"code_audits/{_REPORT}.md", "# Ignore")
    _write(root, "ultra_dossiers/events.log", "Ignore")
    outside = _write(tmp_path, "outside/no.md", "outside secret")
    (root / "deep_dives/link.md").symlink_to(outside)
    (root / "deep_dives/linkdir").symlink_to(outside.parent, target_is_directory=True)
    (root / "deep_dives/internal.md").symlink_to(root / "deep_dives/noheading.md")

    expected = len(knowledge.SUBDIR_TRACKS) + 4
    stats = knowledge.sync_knowledge_index()
    assert stats["added"] == stats["scanned"] == expected
    assert stats["updated"] == stats["findings_extracted"] == 0
    summary = knowledge.knowledge_summary()
    assert summary["total_docs"] == expected
    assert set(summary["by_track"]) == set(knowledge.SUBDIR_TRACKS.values())
    assert summary["work_dir"] == str(root) and summary["last_sync_ts"] > 0
    assert knowledge.get_knowledge_document("deep_dives/noheading.md")["document"]["title"] == "noheading"
    assert len(knowledge.get_knowledge_document("deep_dives/large.md")["document"]["body"]) == 60_000
    assert knowledge.get_knowledge_document("deep_dives/link.md")["status"] == "not_found"
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone() == ("wal",)

    result = knowledge.search_knowledge('vector -*("evidence")', track="deep_dive", project_hint="topic")
    assert result["search_mode"] == "fts5"
    assert [item["rel_path"] for item in result["results"]] == ["deep_dives/topic/note.md"]
    assert "【vector】" in result["results"][0]["snippet"]
    assert knowledge.search_knowledge("Memo", project_hint="P42")["results"][0]["rel_path"] == json_path
    assert knowledge.search_knowledge("vector", project_hint="实证项目")["results"][0]["title"] == "Extra"
    snippet = knowledge.build_knowledge_context_snippet("vector", project_hint="topic", max_chars=150)
    assert snippet.startswith("[1] Retrieval") and "【vector】" in snippet and len(snippet) <= 150


def test_cjk_substring_and_search_syntax(store):
    root, _ = store
    rel = "four_part_notes/chinese.md"
    _write(root, rel, "# 大规模机器学习综述\n跨学科文献检索方法")
    punctuation = "four_part_notes/punctuation.md"
    _write(root, punctuation, "# 大规模机器%学习实践")
    assert not knowledge.search_knowledge("机器学习")["indexed"]
    result = knowledge.search_knowledge("机器学习", auto_sync=True)
    assert result["search_mode"] == "fts5"
    assert result["results"][0]["rel_path"] == rel
    assert result["results"][0]["score"] is not None
    assert "【机器学习】" in result["results"][0]["snippet"]
    punct_res = knowledge.search_knowledge("机器%学习")
    assert punct_res["search_mode"] == "fts5"
    assert [row["rel_path"] for row in punct_res["results"]] == [
        punctuation,
    ]
    lit_res = knowledge.search_knowledge("文献检索")
    assert lit_res["search_mode"] == "fts5"
    assert "【文献检索】" in lit_res["results"][0]["snippet"]
    assert not knowledge.search_knowledge("文献检索", track="deep_dive")["results"]
    for query in ('-*":()', 'foo" OR (bar* NEAR baz): -column', "\x00", "%"):
        assert knowledge.search_knowledge(query)["results"] == []


def test_incremental_update_deletion_and_limited_scan(store, monkeypatch):
    root, db = store
    rel = "code_audits/a.md"
    path = _write(root, rel, "# Original\n" + _fence([_card()]))
    removed = _write(root, "ultra_dossiers/z.md", "# DeletedToken")
    assert knowledge.sync_knowledge_index()["added"] == 2
    with closing(sqlite3.connect(db)) as conn:
        original_id = conn.execute("SELECT id FROM knowledge_docs WHERE rel_path=?", (rel,)).fetchone()[0]

    with monkeypatch.context() as patch:
        def unexpected_read(*args):
            pytest.fail("未变化的文档被再次读取")
        patch.setattr(knowledge, "_read_deliverable", unexpected_read)
        unchanged = knowledge.sync_knowledge_index()
    assert unchanged["skipped"] == 2 and unchanged["findings_extracted"] == 0

    path.write_text("# Replacement\n" + _fence([_card(severity="p0", issue="Different")]), encoding="utf-8")
    removed.unlink()
    limited = knowledge.sync_knowledge_index(max_files=1)
    assert limited["updated"] == 1 and limited["removed"] == 0
    assert knowledge.search_knowledge("DeletedToken")["results"]
    assert not knowledge.search_knowledge("Original")["results"]
    assert knowledge.search_knowledge("Replacement")["results"]
    items = knowledge.list_audit_findings()["findings"]
    assert [(item["severity"], item["issue"]) for item in items] == [("P0", "Different")]
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT id FROM knowledge_docs WHERE rel_path=?", (rel,)).fetchone()[0] == original_id

    assert knowledge.sync_knowledge_index()["removed"] == 1
    assert not knowledge.search_knowledge("DeletedToken")["results"]
    path.unlink()
    assert knowledge.sync_knowledge_index()["removed"] == 1
    assert knowledge.list_audit_findings()["total"] == 0
    assert knowledge.build_knowledge_context_snippet("Replacement") == ""


def test_concurrent_sync_keeps_document_and_fts_counts(store, monkeypatch):
    root, _ = store
    monkeypatch.setattr(knowledge, "_BATCH_SIZE", 2)
    for number in range(9):
        _write(root, f"deep_dives/{number}.md", "# Consistency\nbody")
    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(knowledge.sync_knowledge_index) for _ in range(2)]
        results = [future.result(timeout=10) for future in futures]
    assert sorted((result["added"], result["skipped"]) for result in results) == [(0, 9), (9, 0)]
    assert len(knowledge.search_knowledge("Consistency")["results"]) == 9


def test_extract_multiple_fences_and_raw_json():
    rel = "code_audits/test.md"
    alias_card = {"file_path": "core/a.py", "summary": "Some issue", "severity": "medium", "lines": 4}
    text = "```JSON\r\nnot JSON\r\n```\r\n" + _fence({"findings": [
        alias_card, {"file": "", "issue": "invalid"}, None, {"file": "missing_issue"},
    ]}) + _fence([_card(severity="LOW")])
    rows = knowledge.extract_audit_findings(rel, text)
    assert [(row["severity"], row["severity_rank"]) for row in rows] == [("P2", 2), ("P3", 3)]
    assert rows[0]["file_path"] == "core/a.py" and rows[0]["lines"] == "4"
    assert rows[0]["issue"] == "Some issue" and rows[0]["doc_rel_path"] == rel
    assert knowledge.extract_audit_findings(rel, json.dumps([alias_card])) == rows[:1]
    assert knowledge.extract_audit_findings(rel, json.dumps({"findings": [alias_card]})) == rows[:1]


def test_dedup_severity_filters_and_summary(store):
    root, _ = store
    first, second = _seed_audits(root)
    knowledge.sync_knowledge_index()
    findings = knowledge.list_audit_findings()["findings"]
    assert [item["severity"] for item in findings] == ["P0", "P1", "P2", "P3"]
    assert findings[0]["occurrences"] == 2
    assert set(findings[0]["source_docs"]) == {first, second}
    assert len(findings[0]["dedup_key"]) == 24
    assert findings[0]["doc_rel_path"] == second
    assert knowledge.list_audit_findings(deduplicate=False)["total"] == 5
    assert knowledge.list_audit_findings(severity="p1", category="CORRECTNESS")["total"] == 2
    assert [item["file_path"] for item in knowledge.list_audit_findings(file_prefix="core/a_")["findings"]] == [
        "core/a_test.py",
    ]
    summary = knowledge.knowledge_summary()
    assert summary["total_audit_findings"] == 5
    assert summary["deduplicated_audit_findings"] == 4
    assert summary["by_severity"] == {"P0": 1, "P1": 1, "P2": 1, "P3": 1}


@pytest.mark.parametrize("path", [
    "", "../secret.md", "/tmp/secret.md", "deep_dives/../secret.md",
    "deep_dives/./note.md", "deep_dives//note.md", "deep_dives\\note.md",
    "C:/secret.md", "deep_dives/zero\x00.md",
])
def test_document_rejects_unsafe_paths_in_core_and_api(store, path):
    with pytest.raises(ValueError):
        knowledge.get_knowledge_document(path)
    app = FastAPI()
    register_quota_knowledge_routes(app)
    with TestClient(app) as client:
        assert client.get(f"{_ROUTE}/doc", params={"path": path}).status_code == 422


def test_api_missing_then_indexed(store):
    root, db = store
    first, _ = _seed_audits(root)
    app = FastAPI()
    register_quota_knowledge_routes(app)
    with TestClient(app) as client:
        for path, params in [
            ("summary", {}), ("search", {"q": "Paper"}), ("doc", {"path": first}),
            ("audit-findings", {}),
        ]:
            response = client.get(f"{_ROUTE}/{path}", params=params)
            assert response.status_code == 200 and response.json()["indexed"] is False
        assert not db.exists()
        assert client.post(f"{_ROUTE}/sync", headers={"Origin": "https://outside.invalid"}).status_code == 403
        sync = client.post(f"{_ROUTE}/sync")
        assert sync.status_code == 200 and sync.json()["added"] == 2
        assert client.get(f"{_ROUTE}/summary").json()["total_docs"] == 2
        query = {"q": "Paper", "track": "codebase_mega_audit", "project_hint": "mega_code_audits", "limit": 1}
        response = client.get(f"{_ROUTE}/search", params=query)
        assert response.json()["results"][0]["rel_path"] == first
        assert response.headers["Cache-Control"] == "no-store"
        for params in ({}, {"q": ""}, {"q": "  "}, {"q": "Paper", "limit": 0}, {"q": "Paper", "limit": 101}):
            assert client.get(f"{_ROUTE}/search", params=params).status_code == 422
        response = client.get(f"{_ROUTE}/doc", params={"path": first})
        assert response.json()["document"]["body"].startswith("# Audit Paper")
        assert knowledge.get_knowledge_document(first, max_chars=7)["document"]["body"] == "# Audit"
        assert client.get(f"{_ROUTE}/doc", params={"path": "code_audits/none.md"}).status_code == 404
        params = {"severity": "p1", "category": "correctness", "file_prefix": "core/",
                  "deduplicate": "false", "limit": 1}
        response = client.get(f"{_ROUTE}/audit-findings", params=params)
        assert response.json()["total"] == 2 and len(response.json()["findings"]) == 1
        for params in ({"limit": 101}, {"severity": "bogus"}):
            assert client.get(f"{_ROUTE}/audit-findings", params=params).status_code == 422


def test_cli_writes_full_counts_ranked_items_and_relative_links(store, tmp_path):
    root, db = store
    first, second = _seed_audits(root)
    out = tmp_path / "reports"
    script = Path(__file__).resolve().parents[1] / "scripts" / "quota" / "aggregate_quota_audit.py"
    command = [sys.executable, str(script), "--quota-dir", str(root), "--db-path", str(db)]
    subprocess.run([*command, "--out-dir", str(out), "--top", "2"], cwd=tmp_path, check=True,
                   capture_output=True, text=True, timeout=20)

    payload = json.loads((out / f"{_REPORT}.json").read_text(encoding="utf-8"))
    assert payload["total"] == 4 and payload["sync"]["added"] == 2
    assert [item["severity"] for item in payload["findings"]] == ["P0", "P1"]
    markdown = (out / f"{_REPORT}.md").read_text(encoding="utf-8")
    assert markdown.index("## P0") < markdown.index("## P1") < markdown.index("## P2") < markdown.index("## P3")
    assert "| P2 | perf | 1 |" in markdown
    assert "CORE/demo.py:12-15" in markdown
    assert "Stale document" in markdown and "Save atomically" in markdown and "Test updates" in markdown
    assert f"../quota/{second}" in markdown and f"../quota/{first.replace(' ', '%20')}" in markdown

    (root / second).unlink()
    subprocess.run([*command, "--skip-sync"], cwd=tmp_path, check=True, capture_output=True, text=True, timeout=20)
    skipped = json.loads((root / f"{_REPORT}.json").read_text(encoding="utf-8"))
    assert skipped["sync"] is None and skipped["total"] == 4
    assert knowledge.sync_knowledge_index()["removed"] == 1
    assert knowledge.knowledge_summary()["total_docs"] == 1
    assert sorted(os.listdir(out)) == [f"{_REPORT}.json", f"{_REPORT}.md"]


def test_cjk_fts5_multi_term_and_mixed_query(store):
    root, _ = store
    rel = "deep_dives/mixed.md"
    _write(root, rel, "# 扩散模型 Diffusion 综述\n本文对比了多智能体协作与强化学习基准。")
    _write(root, "deep_dives/other.md", "# 量子计算基础\n仅讨论量子比特。")
    knowledge.sync_knowledge_index()

    res = knowledge.search_knowledge("扩散模型 Diffusion")
    assert res["search_mode"] == "fts5"
    assert [r["rel_path"] for r in res["results"]] == [rel]
    assert "【扩散模型】" in res["results"][0]["snippet"] or "【Diffusion】" in res["results"][0]["snippet"]

    multi = knowledge.search_knowledge("多智能体 强化学习")
    assert multi["search_mode"] == "fts5"
    assert [r["rel_path"] for r in multi["results"]] == [rel]


def test_legacy_unmigrated_db_falls_back_then_upgrades_to_cjk_fts5(store):
    """未迁移旧库（无 fts_version）查中文可回退 LIKE，sync 后自动升级直走 FTS5。"""
    root, db = store
    rel = "four_part_notes/legacy.md"
    _write(root, rel, "# 注意力机制演进\n自注意力在长上下文中的稀疏近似。")
    knowledge.sync_knowledge_index()

    # 模拟旧版未分词的 FTS 索引（清掉 fts_version 并写入未分词文本）
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("DELETE FROM meta WHERE key=?", ("fts_version",))
        conn.execute("INSERT INTO knowledge_fts(knowledge_fts) VALUES ('delete-all')")
        conn.execute(
            "INSERT INTO knowledge_fts(rowid, title, body, rel_path, track, project_hint) "
            "SELECT id, title, body, rel_path, track, project_hint FROM knowledge_docs"
        )
        conn.commit()

    legacy = knowledge.search_knowledge("注意力机制")
    assert legacy["search_mode"] == "like"
    assert [r["rel_path"] for r in legacy["results"]] == [rel]

    # 再次同步后自动升级为 CJK FTS5（即使文件未变）
    knowledge.sync_knowledge_index()
    upgraded = knowledge.search_knowledge("注意力机制")
    assert upgraded["search_mode"] == "fts5"
    assert [r["rel_path"] for r in upgraded["results"]] == [rel]
    assert "【注意力机制】" in upgraded["results"][0]["snippet"]


def test_reader_handles_wal_db_without_shm_in_readonly_dir(store, tmp_path):
    """WAL 库只拷主文件且所在目录只读（无 `-shm`）时，`_reader` 仍可安全只读查询。"""
    import shutil

    root, db = store
    _write(root, "deep_dives/wal.md", "# 强化学习探索\n策略梯度收敛性分析。")
    knowledge.sync_knowledge_index()

    # 强制 checkpoint 并仅复制主库 .db（不含 -wal/-shm）到只读目录
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    ro_dir = tmp_path / "ro_copy"
    ro_dir.mkdir()
    copied = ro_dir / "quota_knowledge.db"
    shutil.copy2(db, copied)
    copied.chmod(0o444)
    ro_dir.chmod(0o555)
    try:
        res = knowledge.search_knowledge("强化学习", db_path=copied)
        assert res["indexed"] is True
        assert res["search_mode"] == "fts5"
        assert [r["rel_path"] for r in res["results"]] == ["deep_dives/wal.md"]
        summary = knowledge.knowledge_summary(db_path=copied)
        assert summary["total_docs"] == 1
    finally:
        ro_dir.chmod(0o755)
        copied.chmod(0o644)


def test_list_recent_and_project_progress_endpoints(store, tmp_path, monkeypatch):
    """验证免关键词浏览 /recent 与课题进度聚合 /project-progress。"""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.backend.quota_knowledge_api import register_quota_knowledge_routes

    root, db = store
    data_dir = db.parent
    data_dir.mkdir(parents=True, exist_ok=True)
    pid = "a" * 32
    with closing(sqlite3.connect(data_dir / "research_projects.db")) as conn, conn:
        conn.executescript("""
            CREATE TABLE research_projects(id TEXT PRIMARY KEY,title,objective,stage,status,updated_at);
            CREATE TABLE project_papers(project_id,paper_id,state);
        """)
        conn.execute("INSERT INTO research_projects VALUES (?,?,?,?,?,?)",
                     (pid, "实验课题 Alpha", "验证目标", "experiment", "active", 100.0))
        conn.executemany("INSERT INTO project_papers VALUES (?,?,'active')",
                         [(pid, "2612.00001"), (pid, "2612.00002")])
    with closing(sqlite3.connect(data_dir / "assistant_state.db")) as conn, conn:
        conn.execute("CREATE TABLE paper_notes(paper_id TEXT, kind TEXT, content TEXT)")
        conn.executemany("INSERT INTO paper_notes VALUES (?, ?, 'note')",
                         [("2612.00001", "deep-dive"), ("2612.00001", "four-part"), ("2612.00002", "deep-dive")])

    _write(root, f"project_mega_dossiers/{pid}-aaaa_1111/01_objective_gap.md", "# 目标对齐\n核心证据摘要内容。")
    _write(root, f"nightly_ingests/2026-12-05_{pid}-aaaa/06_nightly_exec_brief.md", "# 夜间执行简报\n高优先级行动项。")
    _write(root, f"nightly_ingests/2026-12-05_{pid}-aaaa/01_scoop_alert.md", "# 抢先风险\n发现强竞品需要收缩边界。")
    _write(root, "divergent/W28_abcd1234/08_redteam_tournament.md", "# 新课题红队精选\n推荐跨领域新课题。")
    knowledge.sync_knowledge_index()

    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(data_dir))
    app = FastAPI()
    register_quota_knowledge_routes(app)
    with TestClient(app) as client:
        recent_all = client.get("/api/quota-knowledge/recent?limit=10").json()
        assert recent_all["indexed"] is True and recent_all["total"] == 4
        assert all("track_label" in item and "excerpt" in item for item in recent_all["items"])

        recent_proj = client.get(f"/api/quota-knowledge/recent?project_id={pid}&track=nightly_ingest").json()
        assert recent_proj["total"] == 2
        assert all(item["track"] == "nightly_ingest" for item in recent_proj["items"])

        recent_div = client.get("/api/quota-knowledge/recent?track=divergent_ideation").json()
        assert recent_div["total"] == 1
        assert recent_div["items"][0]["track_label"] == "新课题发散推荐"

        prog = client.get(f"/api/quota-knowledge/project-progress?project_id={pid}").json()
        assert prog["indexed"] is True and len(prog["projects"]) == 1
        p = prog["projects"][0]
        assert p["papers_total"] == 2 and p["deep_dive_count"] == 2 and p["four_part_count"] == 1
        assert p["mega_dossier_count"] == 1 and p["nightly_brief_count"] == 2
        assert p["latest_exec_brief"]["rel_path"].endswith("06_nightly_exec_brief.md")
        assert p["latest_scoop_alert"]["rel_path"].endswith("01_scoop_alert.md")
        assert prog["divergent"]["total_docs"] == 1
