"""M16 Token 效率、采纳账本和本机 API 回归测试。"""
from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing
from datetime import datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend.token_efficiency_api import register_token_efficiency_routes
from core import paths
from core.token_efficiency import (
    compute_token_efficiency,
    query_adoption_stats,
    read_quota_window_efficiency,
    record_efficiency_feedback,
)
from core.usage_analytics import record_usage

API = "/api/efficiency"


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("RA_QUOTA_WORK_DIR", raising=False)
    monkeypatch.delenv("RA_DISABLE_USAGE_ANALYTICS", raising=False)
    monkeypatch.setattr(paths, "resource_root", lambda: tmp_path / "repo")
    return tmp_path


@pytest.fixture
def client():
    app = FastAPI()
    register_token_efficiency_routes(app)
    with TestClient(app) as client:
        yield client


def test_no_data_keeps_missing_metrics_and_does_not_create_databases(data_dir):
    result = compute_token_efficiency()
    assert result["efficiency_score"]["score"] is None
    assert result["efficiency_score"]["grade"] == "N/A"
    assert result["efficiency_score"]["summary"] == "暂无调用数据，完成对话或任务后自动生成 Token 使用效率评估。"
    assert result["overview"]["calls_total"] == 0
    assert result["overview"]["total_tokens"] == 0
    for key in ("effective_token_ratio_pct", "output_to_input_ratio", "thinking_overhead_pct",
                "avg_output_tok_per_sec", "exact_measurement_pct"):
        assert result["overview"][key] is None
    assert result["adoption"]["total_feedback"] == 0
    assert result["adoption"]["adoption_rate_pct"] is None
    assert result["adoption"]["avg_tokens_per_adoption"] is None
    assert result["by_model"] == result["by_caller"] == result["daily_trend"] == result["recommendations"] == []
    assert result["quota_window"] == {"available": False, "reason": "未检测到本地配额守护状态"}
    assert list(data_dir.glob("*.db")) == []


def test_mixed_statuses_models_callers_trend_and_diagnostics(data_dir):
    now = time.time()
    first, second = now - 2 * 86400, now - 86400
    events = [
        ("chat", "minimax_code", "重模型", "ok", 12000, 100, 700, "exact_cli_json", 5000, first),
        ("workflow", "minimax_code", "重模型", "error", 6500, 0, 0, "estimated", 99000, first),
        ("chat", "minimax_code", "重模型", "cancelled", 1800, 20, 80, "exact_api", 8000, second),
        ("workflow", "minimax_code", "重模型", "quota_switched", 700, 0, 0, "estimated", 8000, second),
        ("matrix", "ollama", "轻模型", "ok", 300, 200, 0, "exact_api", 2000, second),
    ]
    for caller, runtime, model, status, inp, out, think, source, latency, ts in events:
        record_usage(caller, runtime, model, project_id="论文甲", input_tokens=inp, output_tokens=out,
                     thinking_tokens=think, usage_source=source, latency_ms=latency, status=status, ts=ts)
    record_usage("chat", "ollama", "其他课题", project_id="论文乙", input_tokens=500, ts=first)
    record_usage("chat", "ollama", "旧记录", project_id="论文甲", input_tokens=100, ts=now - 31 * 86400)

    usage_path = data_dir / "usage_analytics.db"
    original_bytes = usage_path.read_bytes()
    result = compute_token_efficiency(project_id="论文甲")
    assert usage_path.read_bytes() == original_bytes
    overview = result["overview"]
    assert (overview["calls_total"], overview["calls_ok"], overview["calls_failed"]) == (5, 2, 3)
    assert (overview["total_tokens"], overview["effective_tokens"], overview["wasted_tokens"]) == (22400, 13300, 9100)
    assert overview["effective_token_ratio_pct"] == pytest.approx(100 * 13300 / 22400)
    assert overview["waste_breakdown"] == {"error": 6500, "cancelled": 1900, "quota_switched": 700}
    assert (overview["input_tokens"], overview["output_tokens"], overview["thinking_tokens"]) == (21300, 320, 780)
    assert overview["thinking_overhead_pct"] == pytest.approx(100 * 780 / 1100)
    assert overview["output_to_input_ratio"] == pytest.approx(320 / 21300)
    assert overview["avg_output_tok_per_sec"] == pytest.approx(300 / 7)
    assert overview["exact_measurement_pct"] == 60
    assert result["efficiency_score"]["score"] == 53
    assert result["efficiency_score"]["grade"] == "C"
    assert "精确计量率与产出稳定性" in result["efficiency_score"]["summary"]

    heavy, light = result["by_model"]
    assert (heavy["software_runtime"], heavy["software_label"], heavy["model_name"]) == (
        "minimax_code", "MiniMax Code (mcode CLI)", "重模型",
    )
    assert (heavy["calls"], heavy["ok_calls"], heavy["total_tokens"]) == (4, 1, 21900)
    assert (heavy["effective_tokens"], heavy["wasted_tokens"], heavy["success_rate_pct"]) == (12800, 9100, 25)
    assert heavy["effective_token_ratio_pct"] == pytest.approx(100 * 12800 / 21900)
    assert heavy["avg_output_tok_per_sec"] == 20
    assert light["model_name"] == "轻模型"
    assert light["efficiency_score"] == 100
    assert light["avg_output_tok_per_sec"] == 100
    assert light["adoption_rate_pct"] is None

    assert [(r["caller_agent"], r["label"], r["calls"], r["effective_tokens"], r["wasted_tokens"])
            for r in result["by_caller"]] == [
        ("chat", "科研对话", 2, 12800, 1900), ("workflow", "科研工作流", 2, 0, 7200),
        ("matrix", "论文对比矩阵", 1, 500, 0),
    ]
    assert result["daily_trend"] == [
        {"date": datetime.fromtimestamp(first).date().isoformat(), "calls": 2, "total_tokens": 19300,
         "effective_tokens": 12800, "wasted_tokens": 6500, "effective_token_ratio_pct": pytest.approx(100 * 12800 / 19300)},
        {"date": datetime.fromtimestamp(second).date().isoformat(), "calls": 3, "total_tokens": 3100,
         "effective_tokens": 500, "wasted_tokens": 2600, "effective_token_ratio_pct": pytest.approx(100 * 500 / 3100)},
    ]
    recs = {rec["code"]: rec for rec in result["recommendations"]}
    assert set(recs) == {"high_waste_ratio", "excessive_thinking", "heavy_input_context", "model_shift_opportunity"}
    assert recs["high_waste_ratio"]["severity"] == "high"
    assert "调用错误" in recs["high_waste_ratio"]["detail"]
    assert recs["high_waste_ratio"]["estimated_saving_pct"] == pytest.approx(100 * 6500 / 22400)
    assert "low 或 medium" in recs["excessive_thinking"]["detail"]
    assert "Top-K" in recs["heavy_input_context"]["detail"]
    assert "轻模型" in recs["model_shift_opportunity"]["detail"]
    assert compute_token_efficiency()["overview"]["calls_total"] == 6
    assert compute_token_efficiency(days=1)["overview"]["calls_total"] == 0


def test_feedback_api_persists_and_immediately_changes_score(client, data_dir):
    record_usage("chat", "openai_api", "model-a", project_id="paper", input_tokens=80, output_tokens=20,
                 latency_ms=1000, usage_source="exact_api")
    params = {"project_id": "paper"}
    before = client.get(f"{API}/summary", params=params).json()
    assert before["efficiency_score"]["score"] == 100
    assert [(r["severity"], r["code"]) for r in before["recommendations"]] == [("info", "healthy_usage")]

    request = {
        "kind": "proposal_selected", "model_name": "model-a", "provider": "openai",
        "project_id": "paper", "task_type": "review", "session_id": "session-1", "proposal_id": "proposal-1",
        "option_id": "option-2", "option_count": 3, "selected_index": 1, "tokens_used": 90,
        "metadata": {"来源": ["面板"]},
    }
    response = client.post(f"{API}/feedback", json=request)
    assert response.status_code == 200
    record = response.json()["record"]
    assert record["kind"] == "proposal_selected"
    assert [record[key] for key in ("session_id", "option_id", "option_count", "selected_index")] == [
        "session-1", "option-2", 3, 1,
    ]
    with closing(sqlite3.connect(data_dir / "token_efficiency.db")) as db:
        assert db.execute("PRAGMA journal_mode").fetchone() == ("wal",)
        metadata, = db.execute("SELECT metadata_json FROM efficiency_feedback WHERE id = ?", (record["id"],)).fetchone()
        assert json.loads(metadata) == request["metadata"]

    first = client.get(f"{API}/summary", params=params).json()
    assert first["adoption"]["proposal_selections"] == 1
    assert first["by_model"][0]["adoption_rate_pct"] == 100
    assert first["by_model"][0]["software_label"] == "OpenAI 兼容 API"
    for change in ({"kind": "invalid"}, {"tokens_used": -1}, {"selected_index": 1.5}, {"option_count": True},
                   {"metadata": []}, {"tokens_used": 2**63}):
        assert client.post(f"{API}/feedback", json={**request, **change}).status_code == 422

    for kind, used in (("answer_rejected", 999), ("answer_rejected", 800), ("answer_accepted", 30)):
        record_efficiency_feedback(kind, "model-a", "openai_api", project_id="paper", tokens_used=used)
    record_efficiency_feedback("answer_rejected", "model-a", project_id="paper")
    record_efficiency_feedback("answer_accepted", "model-a", "openai", project_id="elsewhere", tokens_used=200)

    with closing(sqlite3.connect(data_dir / "token_efficiency.db")) as db, db:
        old = record_efficiency_feedback("answer_rejected", "model-a", "openai", project_id="paper")
        db.execute("UPDATE efficiency_feedback SET ts = ? WHERE id = ?", (time.time() - 40 * 86400, old["id"]))
    summary = client.get(f"{API}/summary", params=params).json()
    adoption = summary["adoption"]
    assert [adoption[key] for key in ("total_feedback", "proposal_selections", "accepted_count", "rejected_count")] == [
        5, 1, 1, 3,
    ]
    assert adoption["avg_tokens_per_adoption"] == 60
    assert adoption["adoption_rate_pct"] == summary["by_model"][0]["adoption_rate_pct"] == 40
    assert summary["efficiency_score"]["score"] == summary["by_model"][0]["efficiency_score"] == 91
    assert "用户采纳率" in summary["efficiency_score"]["summary"]
    assert adoption["by_model"][0] == {
        "provider": "", "model_name": "model-a", "adopted": 0, "rejected": 1,
        "adoption_rate_pct": 0, "avg_tokens_per_adoption": None,
    }
    assert next(r for r in adoption["by_model"] if r["provider"] == "openai_api") == {
        "provider": "openai_api", "model_name": "model-a", "adopted": 1, "rejected": 2,
        "adoption_rate_pct": pytest.approx(100 / 3), "avg_tokens_per_adoption": 30,
    }
    assert query_adoption_stats(7, "elsewhere")["total_feedback"] == 1
    assert query_adoption_stats(90, "paper")["total_feedback"] == 6
    recommendations = client.get(f"{API}/recommendations", params=params)
    assert recommendations.status_code == 200
    assert recommendations.headers["cache-control"] == "no-store"
    assert recommendations.json() == {
        "status": "ok", "days": 30, "efficiency_score": summary["efficiency_score"],
        "recommendations": summary["recommendations"],
    }
    assert [item["code"] for item in summary["recommendations"]] == ["low_adoption_rate"]


def test_feedback_model_attribution_does_not_cross_providers_with_same_model_name():
    for runtime in ("openai", "ollama"):
        record_usage("chat", runtime, "same-model", input_tokens=20, output_tokens=10)
    record_efficiency_feedback("answer_accepted", "same-model", "openai")
    record_efficiency_feedback("answer_rejected", "same-model")
    result = compute_token_efficiency()
    assert result["adoption"]["adoption_rate_pct"] == 50
    assert {row["software_runtime"]: row["adoption_rate_pct"] for row in result["by_model"]} == {
        "openai": 100, "ollama": None,
    }


@pytest.mark.parametrize(("field", "value"), [
    ("option_count", -1), ("selected_index", 2.5), ("tokens_used", True), ("tokens_used", "5"),
])
def test_direct_feedback_rejects_non_integer_counts(field, value, data_dir):
    with pytest.raises(ValueError, match=field):
        record_efficiency_feedback("answer_accepted", **{field: value})
    assert not (data_dir / "token_efficiency.db").exists()


def _write_state(directory, *, window=4, input_tokens=900, cache=100, end=1_700_000_600):
    directory.mkdir(parents=True, exist_ok=True)
    stats = {
        "calls_ok": 8, "calls_failed": 2, "input_tokens": input_tokens, "output_tokens": 450,
        "cache_read_tokens": cache, "deliverables_written": 3, "total_tokens": 1800,
    }
    state = {
        "window_id": window, "phase": "WAITING_FOR_RESET",
        "window_started_ts": 1_700_000_000, "window_started_at": "2023-11-14T22:13:20Z",
        "exhausted_at": datetime.fromtimestamp(end).astimezone().isoformat() if end is not None else None,
        "stats": stats, "lifetime": {**stats, "total_tokens": 9000}, "exhausted_models": ["MiniMax"],
    }
    path = directory / "STATE.json"
    path.write_text(json.dumps(state), encoding="utf-8")
    return path, state


def test_quota_reads_window_stats_and_stops_burn_clock_at_exhaustion(client, data_dir):
    path, state = _write_state(data_dir / "quota")
    for source in (path.parent, path):
        quota = read_quota_window_efficiency(source)
        assert quota["available"] is True
        for key in ("window_id", "phase", "window_started_at", "stats", "lifetime", "exhausted_models"):
            assert quota[key] == state[key]
        assert quota["effective_call_rate_pct"] == 80
        assert quota["cache_hit_rate_pct"] == 10
        assert quota["output_yield_ratio"] == 0.5
        assert quota["tokens_per_deliverable"] == 600
        assert quota["burn_rate_tok_per_min"] == 180
    result = client.get(f"{API}/summary", params={"quota_dir": str(path.parent)}).json()
    assert result["quota_window"] == quota
    assert result["efficiency_score"]["score"] is None
    assert result["recommendations"] == []


def test_quota_path_precedence_and_unknown_metrics(client, data_dir, monkeypatch):
    explicit = data_dir / "explicit"
    env_path = data_dir / "env"
    repo_path = paths.resource_root() / "docs" / "minimax_quota_work"
    runtime_path = data_dir / "minimax_quota_daemon"
    e, _ = _write_state(explicit, window=1)
    v, _ = _write_state(env_path, window=2, cache=5)
    r, _ = _write_state(repo_path, window=3, cache=3)
    p, partial = _write_state(runtime_path, window=4, cache=0, input_tokens=0, end=None)
    partial["stats"]["calls_ok"] = partial["stats"]["calls_failed"] = partial["stats"]["deliverables_written"] = 0
    p.write_text(json.dumps(partial))
    monkeypatch.setenv("RA_QUOTA_WORK_DIR", str(env_path))

    assert read_quota_window_efficiency(explicit)["window_id"] == 1
    e.write_text("不完整的状态")
    assert read_quota_window_efficiency(explicit)["window_id"] == 2
    assert compute_token_efficiency()["recommendations"][0]["code"] == "quota_low_cache_hit"
    v.unlink()
    assert read_quota_window_efficiency()["window_id"] == 3
    r.unlink()
    now = time.time()
    quota = read_quota_window_efficiency()
    assert quota["window_id"] == 4
    assert quota["burn_rate_tok_per_min"] == pytest.approx(1800 / ((now - partial["window_started_ts"]) / 60))
    assert quota["cache_hit_rate_pct"] is quota["effective_call_rate_pct"] is quota["tokens_per_deliverable"] is None
    assert quota["output_yield_ratio"] == 450
    p.write_text('{"window_id": 4, "stats": {"input_tokens": 10}}')
    partial_quota = read_quota_window_efficiency()
    assert partial_quota["available"] is True
    assert partial_quota["cache_hit_rate_pct"] is partial_quota["output_yield_ratio"] is None
    assert partial_quota["burn_rate_tok_per_min"] is None
    assert client.get(f"{API}/summary", params={"quota_dir": str(data_dir / "missing")}).status_code == 422


def test_local_routes_and_query_validation(client):
    for endpoint in ("/summary", "/recommendations"):
        assert client.get(API + endpoint, params={"days": 0}).status_code == 422
        assert client.get(API + endpoint, params={"days": 366}).status_code == 422
        assert client.get(API + endpoint, headers={"Origin": "https://example.invalid"}).status_code == 403
    response = client.get(f"{API}/summary", params={"days": 7, "quota_dir": ""})
    assert response.status_code == 200
    assert response.json()["days"] == 7
    assert client.post(f"{API}/feedback", json={"kind": "answer_accepted"},
                       headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert query_adoption_stats()["total_feedback"] == 0


def test_existing_unreadable_storage_is_distinct_from_an_empty_window(data_dir):
    (data_dir / "usage_analytics.db").write_text("not a database")
    (data_dir / "token_efficiency.db").write_text("not a database")
    result = compute_token_efficiency()
    assert result["overview"]["usage_status"] == result["adoption"]["status"] == "error"
    assert result["efficiency_score"]["score"] is None
    assert "暂时无法读取" in result["efficiency_score"]["summary"]
