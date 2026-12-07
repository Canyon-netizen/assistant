"""Regression tests for multi-source non-destructive quota_knowledge indexing (#79)."""
from __future__ import annotations

import sys
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.backend.quota_knowledge_api import register_quota_knowledge_routes  # noqa: E402
from core import quota_knowledge as knowledge  # noqa: E402


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_minimax_and_codex_coexist_across_incremental_syncs(tmp_path, monkeypatch):
    mm_dir = tmp_path / "docs" / "minimax_quota_work"
    data_dir = tmp_path / "data"
    codex_dir = data_dir / "harvester" / "deliverables" / "codex_cli"
    db = data_dir / "quota_knowledge.db"

    _write(mm_dir / "ultra_dossiers" / "W50_abc" / "01_summary.md", "# MiniMax Dossier\nworld model insights")
    _write(mm_dir / "project_mega_dossiers" / "p1" / "02_gap.md", "# MiniMax Mega\nstructured gap")
    _write(codex_dir / "mega_code_audits" / "core_1" / "01_audit.md", "# Codex Audit\ncodebase reliability")

    monkeypatch.setenv("RA_QUOTA_WORK_DIR", str(mm_dir))
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(data_dir))

    # 1. Sync MiniMax explicit, then Codex explicit -> BOTH must coexist!
    r_mm = knowledge.sync_knowledge_index(mm_dir, db)
    assert r_mm["added"] == 2
    r_cx = knowledge.sync_knowledge_index(codex_dir, db, source_id="harvester:codex_cli")
    assert r_cx["added"] == 1

    summary = knowledge.knowledge_summary(db_path=db, quota_dir=mm_dir)
    assert summary["total_docs"] == 3
    assert summary["by_source"] == {"minimax": 2, "codex": 1}

    # 2. Delete 1 MiniMax file & re-sync MiniMax -> Codex file stays untouched!
    (mm_dir / "project_mega_dossiers" / "p1" / "02_gap.md").unlink()
    r_mm2 = knowledge.sync_knowledge_index(mm_dir, db)
    assert r_mm2["removed"] == 1

    summary2 = knowledge.knowledge_summary(db_path=db, quota_dir=mm_dir)
    assert summary2["total_docs"] == 2
    assert summary2["by_source"] == {"minimax": 1, "codex": 1}

    # 3. Default full sync (quota_dir=None) discovers BOTH MiniMax and Codex automatically
    _write(codex_dir / "divergent" / "idea1.md", "# Codex Idea\nnew hypothesis")
    r_full = knowledge.sync_knowledge_index(None, db)
    assert r_full["added"] == 1
    assert "primary" in r_full["sources_synced"]
    assert "harvester:codex_cli" in r_full["sources_synced"]

    # 4. API filtering by source & doc retrieval
    app = FastAPI()
    register_quota_knowledge_routes(app)
    with TestClient(app) as client:
        all_docs = client.get("/api/quota-knowledge/recent?limit=10").json()
        assert all_docs["total"] == 3

        mm_docs = client.get("/api/quota-knowledge/recent?source=minimax&limit=10").json()
        assert mm_docs["total"] == 1
        assert mm_docs["items"][0]["source"] == "minimax"
        assert mm_docs["items"][0]["source_label"] == "MiniMax"

        cx_docs = client.get("/api/quota-knowledge/recent?source=codex&limit=10").json()
        assert cx_docs["total"] == 2
        assert all(it["source"] == "codex" for it in cx_docs["items"])

        doc = client.get(
            "/api/quota-knowledge/doc",
            params={"path": "harvester/codex_cli/mega_code_audits/core_1/01_audit.md"},
        ).json()
        assert doc["document"]["source"] == "codex"
        assert "Codex Audit" in doc["document"]["body"]
