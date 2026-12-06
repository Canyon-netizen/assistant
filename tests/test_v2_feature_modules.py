"""Nexus v2.0 Phase 1：可选功能模块注册表（core + API）单元测试。"""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend.feature_modules_api import register_feature_modules_routes
from core import feature_modules as fm


@pytest.fixture
def isolated_data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    return tmp_path


def test_default_states_hide_legacy_studios_and_keep_brainstorm(isolated_data_dir):
    snap = fm.load_feature_modules()
    assert snap["states"]["brainstorm_mindmap"] is True
    for mod_id in (
        "quota_automation",
        "paper_writing",
        "code_workflows",
        "gpu_cluster",
        "advanced_agents",
        "developer_harness",
    ):
        assert snap["states"][mod_id] is False
    assert snap["enabled_count"] == 1
    assert snap["total_count"] == len(fm.FEATURE_MODULE_SPECS)


def test_update_persist_and_reset(isolated_data_dir):
    updated = fm.update_feature_modules({"gpu_cluster": True, "developer_harness": True})
    assert updated["states"]["gpu_cluster"] is True
    assert updated["states"]["developer_harness"] is True
    assert fm.is_module_enabled("gpu_cluster") is True
    assert fm.feature_modules_path().is_file()

    # 重新读取校验持久化
    reloaded = fm.load_feature_modules()
    assert reloaded["states"]["gpu_cluster"] is True
    assert reloaded["states"]["developer_harness"] is True

    # 非法输入校验
    with pytest.raises(ValueError):
        fm.update_feature_modules({"nonexistent_module": True})
    with pytest.raises(ValueError):
        fm.update_feature_modules({"gpu_cluster": "yes"})  # type: ignore[dict-item]

    reset = fm.reset_feature_modules()
    assert reset["states"]["gpu_cluster"] is False
    assert reset["states"]["brainstorm_mindmap"] is True


def test_feature_modules_rest_api_and_origin_guard(isolated_data_dir):
    app = FastAPI()
    register_feature_modules_routes(app)
    client = TestClient(app, base_url="http://127.0.0.1:7860")

    r_get = client.get("/api/feature-modules")
    assert r_get.status_code == 200
    body = r_get.json()
    assert body["status"] == "ok"
    assert body["states"]["developer_harness"] is False

    # 跨源写请求必须拦截
    r_evil = client.put(
        "/api/feature-modules",
        json={"modules": {"developer_harness": True}},
        headers={"Origin": "https://evil.example"},
    )
    assert r_evil.status_code == 403

    # 本机写入成功
    r_put = client.put(
        "/api/feature-modules",
        json={"modules": {"developer_harness": True, "quota_automation": True}},
        headers={"Origin": "http://127.0.0.1:7860"},
    )
    assert r_put.status_code == 200
    assert r_put.json()["states"]["developer_harness"] is True
    assert r_put.json()["states"]["quota_automation"] is True

    # 未知模块返回 422
    r_bad = client.put(
        "/api/feature-modules",
        json={"modules": {"unknown_mod": True}},
        headers={"Origin": "http://127.0.0.1:7860"},
    )
    assert r_bad.status_code == 422

    # Reset 恢复默认
    r_reset = client.post(
        "/api/feature-modules/reset",
        headers={"Origin": "http://127.0.0.1:7860"},
    )
    assert r_reset.status_code == 200
    assert r_reset.json()["states"]["developer_harness"] is False
