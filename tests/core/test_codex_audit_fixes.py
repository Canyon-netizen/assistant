"""Regression tests for verified Codex/security audit fixes (#77)."""
from __future__ import annotations

import subprocess
import sys
import threading
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.backend import paper_add, paper_digest  # noqa: E402
from core import agent_permissions, embed_limits, health  # noqa: E402
from core.assets.schema import AssetPackage, AssetValidationError  # noqa: E402
from core.assets.store import AssetStore, MAX_ASSET_BYTES  # noqa: E402
from core.execution import migration  # noqa: E402


def test_paper_write_routes_reject_untrusted_origin():
    app = FastAPI()
    paper_digest.register_digest_routes(app)
    paper_add.register_paper_add_routes(app)
    client = TestClient(app, base_url="http://127.0.0.1:7860")
    evil = {"Origin": "https://evil.example"}

    for path in (
        "/api/papers/arxiv:2501.00001/digest",
        "/api/paper-add/resolve",
        "/api/paper-add/commit",
        "/api/paper-add/start",
        "/api/paper-add/retry",
        "/api/paper-add/proposals/p1/confirm",
        "/api/paper-add/proposals/p1/dismiss",
    ):
        resp = client.post(path, json={}, headers=evil)
        assert resp.status_code == 403, f"Expected 403 for {path}, got {resp.status_code}"


def test_capture_workspace_baseline_bounded_read(tmp_path):
    (tmp_path / "exact.txt").write_bytes(b"a" * 100)
    (tmp_path / "over.txt").write_bytes(b"b" * 200)

    b = migration.capture_workspace_baseline(
        tmp_path, include_untracked=["exact.txt", "over.txt"], max_snapshot_bytes=100
    )
    assert [s["path"] for s in b.file_snapshots] == ["exact.txt"]
    assert "over.txt" in b.omitted_files


def test_restore_workspace_baseline_continues_cleanup_when_git_reset_raises(tmp_path, monkeypatch):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.name", "Tester"], cwd=tmp_path, check=True)
    target = tmp_path / "tracked.txt"
    target.write_text("original\n", encoding="utf-8")
    subprocess.run(["git", "add", "tracked.txt"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=tmp_path, check=True)

    # Modify tracked file to create unstaged patch, capture baseline, then reset
    target.write_text("updated\n", encoding="utf-8")
    baseline = migration.capture_workspace_baseline(tmp_path)
    target.write_text("original\n", encoding="utf-8")

    real_git = migration._git

    def fake_git(root, *args, **kwargs):
        if args[:2] == ("reset", "--hard"):
            raise RuntimeError("git reset timeout")
        if args[:2] == ("apply", "--binary"):
            res = real_git(root, *args, **kwargs)
            # Trigger failure after patch_applied=True by failing on a follow-up step
            raise OSError("disk full during apply follow-up")
        return real_git(root, *args, **kwargs)

    # First let apply succeed and fail on writing a snapshot file so patch_applied=True
    call_count = {"n": 0}

    def fake_git_reset_boom(root, *args, **kwargs):
        if args[:2] == ("reset", "--hard"):
            raise RuntimeError("git reset timeout")
        return real_git(root, *args, **kwargs)

    monkeypatch.setattr(migration, "_git", fake_git_reset_boom)
    real_replace = migration.os.replace

    def boom_replace(src, dst):
        call_count["n"] += 1
        if call_count["n"] == 1:
            raise OSError("injected write failure")
        return real_replace(src, dst)

    monkeypatch.setattr(migration.os, "replace", boom_replace)

    with pytest.raises(migration.MigrationRecoveryRequiredError) as exc_info:
        migration.restore_workspace_baseline(baseline, tmp_path, allow_overwrite=True)

    assert any("git reset" in err for err in exc_info.value.rollback_errors)
    assert target.read_text(encoding="utf-8") == "original\n"


def test_asset_store_enforces_size_limit_without_attachments(tmp_path):
    store = AssetStore(tmp_path)
    small = AssetPackage(
        asset_id="asset-no-files",
        kind="skill",
        name="Small Asset",
        body="initial",
        files={},
    )
    store._save(small)

    huge = AssetPackage(
        asset_id="asset-no-files",
        kind="skill",
        name="Huge Asset",
        body="x" * (MAX_ASSET_BYTES + 4096),
        files={},
    )
    with pytest.raises(AssetValidationError):
        store._save(huge)

    reloaded = store.get("skill", "asset-no-files")
    assert reloaded is not None
    assert reloaded.body == "initial"
    revs = list((tmp_path / ".revisions" / "asset-no-files").glob("*.json"))
    assert len(revs) == 1


def test_add_always_allowed_tool_atomic_under_concurrency(tmp_path):
    pol_path = tmp_path / "policy.json"
    barrier = threading.Barrier(2)

    def worker(tool_name):
        barrier.wait()
        agent_permissions.add_always_allowed_tool(tool_name, path=pol_path)

    t1 = threading.Thread(target=worker, args=("read_file",))
    t2 = threading.Thread(target=worker, args=("search_papers",))
    t1.start()
    t2.start()
    t1.join(timeout=5)
    t2.join(timeout=5)
    assert not t1.is_alive() and not t2.is_alive()

    loaded = agent_permissions.load_policy(path=pol_path)
    assert set(loaded["always_allowed_tools"]) >= {"read_file", "search_papers"}


def test_get_health_summary_runs_each_check_once(monkeypatch):
    checker = health.HealthChecker()
    calls = {"sys": 0}

    def one_check():
        calls["sys"] += 1
        return health.ComponentHealth(name="sys", status=health.HealthStatus.DEGRADED, message="slow")

    checker.register("sys", one_check)
    monkeypatch.setattr(health, "get_checker", lambda: checker)

    summary = health.get_health_summary()
    assert calls["sys"] == 1
    assert summary["status"] == health.HealthStatus.DEGRADED
    assert summary["components"]["sys"]["status"] == health.HealthStatus.DEGRADED


def test_embed_one_unknown_model_does_not_poison_backend_cache(monkeypatch):
    base = "http://127.0.0.1:19999"
    url = f"{base}/api/embeddings"
    embed_limits.clear_backend_failures(base)

    def fake_post(target_url, payload, timeout):
        model = (payload or {}).get("model")
        if model == "missing-model":
            raise RuntimeError("HTTP 404: model 'missing-model' not found")
        return {"embedding": [0.1, 0.2, 0.3]}

    monkeypatch.setattr(embed_limits, "guard_backend", lambda b: None)
    monkeypatch.setattr(embed_limits, "_post", fake_post)

    vec_bad, _, err_bad = embed_limits.embed_one(url, "missing-model", "hello", base=base)
    assert vec_bad is None
    assert "not found" in err_bad
    assert embed_limits.recent_backend_failure(base) == ""

    vec_ok, _, err_ok = embed_limits.embed_one(url, "valid-model", "hello", base=base)
    assert vec_ok == [0.1, 0.2, 0.3]
    assert err_ok == ""
