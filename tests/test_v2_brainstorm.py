"""Nexus v2.0 Phase 2：思维风暴与交互式思维脑图（SQLite 存储、AI 发散/拍砖、一键立项与 API）单元测试。"""
from __future__ import annotations

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend.brainstorm_api import register_brainstorm_routes
from app.backend.research_projects import ProjectStore
from core import brainstorm_store as bs


@pytest.fixture
def isolated_data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    return tmp_path


def test_map_crud_layout_prune_and_subtree_delete(isolated_data_dir):
    created = bs.create_map(
        title="Code World Model 路线风暴",
        topic="如何规避撞车并建立不可替代的验证闭环",
        seed_nodes=[{"title": "路线 A：反事实执行轨迹", "kind": "idea", "summary": "对比错误修复前后的轨迹差异"}],
    )
    assert created["mode"] == "free"
    assert len(created["nodes"]) == 2
    root = created["nodes"][0]
    child = created["nodes"][1]
    assert root["kind"] == "root"
    assert child["x"] > root["x"]

    # 手动添加孙子节点与更新坐标
    grand, after_add = bs.add_node(
        created["id"],
        parent_id=child["id"],
        title="最小消融测试",
        kind="kill_test",
        summary="24 小时验证核心指标增益",
        paper_ids=["arxiv:2501.00001"],
    )
    assert len(after_add["nodes"]) == 3
    assert grand["paper_ids"] == ["arxiv:2501.00001"]

    updated_child, _ = bs.update_node(created["id"], child["id"], {"x": 420.5, "y": 180.0, "status": "pruned"})
    assert updated_child["status"] == "pruned"
    assert updated_child["x"] == 420.5

    # 根节点禁止剪枝与删除
    with pytest.raises(ValueError):
        bs.update_node(created["id"], root["id"], {"status": "pruned"})
    with pytest.raises(ValueError):
        bs.delete_node(created["id"], root["id"])

    # 删除中间节点级联删除其子树
    after_del = bs.delete_node(created["id"], child["id"])
    assert len(after_del["nodes"]) == 1
    assert after_del["nodes"][0]["id"] == root["id"]


def test_expand_critique_and_promote_to_real_project(isolated_data_dir):
    created = bs.create_map(title="记忆驱动 3D 场景定位", topic="残缺记忆到跨视角检索")
    root_id = created["nodes"][0]["id"]

    # 1. Expand（使用注入 LLM 生成器返回结构化分支）
    def fake_expand_llm(sys_prompt: str, user_prompt: str):
        payload = [
            {"kind": "idea", "title": "双阶段拓扑对齐", "summary": "先语义图匹配再几何重排", "paper_ids": []},
            {"kind": "subtopic", "title": "缺失视野鲁棒性基准", "summary": "构造 30%-70% 遮挡评测集", "paper_ids": []},
            {"kind": "kill_test", "title": "48h 零样本对照实验", "summary": "对比纯 VLM 与结构化 3D 代码表示", "paper_ids": []},
        ]
        return json.dumps(payload, ensure_ascii=False), "mock-model"

    exp = bs.expand_node(created["id"], root_id, angle="差异化实验", count=3, llm_generator=fake_expand_llm)
    assert exp["mode"] == "llm"
    assert len(exp["created_nodes"]) == 3
    idea_node = exp["created_nodes"][0]

    # 2. Critique（离线降级分支同样完整可用）
    crit = bs.critique_node(created["id"], idea_node["id"], use_llm=False)
    assert crit["mode"] == "fallback"
    assert any(n["kind"] == "critique" for n in crit["created_nodes"])
    assert any(n["kind"] == "kill_test" for n in crit["created_nodes"])

    # 3. 一键立项为真实活跃科研课题
    promoted = bs.promote_node_to_project(created["id"], idea_node["id"], stage="framing")
    proj = promoted["project"]
    assert proj["id"]
    assert proj["title"] == "双阶段拓扑对齐"
    assert promoted["node"]["status"] == "promoted"
    assert promoted["node"]["promoted_project_id"] == proj["id"]

    # 验证课题已真实写入 ProjectStore
    stored_proj = ProjectStore().get(proj["id"])
    assert stored_proj["title"] == "双阶段拓扑对齐"
    assert "先语义图匹配再几何重排" in stored_proj["objective"]


def test_brainstorm_rest_api_and_origin_guard(isolated_data_dir):
    app = FastAPI()
    register_brainstorm_routes(app)
    client = TestClient(app, base_url="http://127.0.0.1:7860")
    local = {"Origin": "http://127.0.0.1:7860"}

    # 跨源写请求拦截
    r_evil = client.post(
        "/api/brainstorm/maps",
        json={"title": "Evil"},
        headers={"Origin": "https://evil.example"},
    )
    assert r_evil.status_code == 403

    # 本机创建脑图 + 离线发散 + 红队拍砖 + 自动排版 + MiniMax 导入
    r_create = client.post("/api/brainstorm/maps", json={"title": "工厂智能体发散"}, headers=local)
    assert r_create.status_code == 200
    bmap = r_create.json()["map"]
    root_id = bmap["nodes"][0]["id"]

    r_exp = client.post(
        f"/api/brainstorm/maps/{bmap['id']}/expand",
        json={"node_id": root_id, "count": 3, "use_llm": False},
        headers=local,
    )
    assert r_exp.status_code == 200
    assert len(r_exp.json()["created_nodes"]) == 3

    child_id = r_exp.json()["created_nodes"][0]["id"]
    r_crit = client.post(
        f"/api/brainstorm/maps/{bmap['id']}/critique",
        json={"node_id": child_id, "use_llm": False},
        headers=local,
    )
    assert r_crit.status_code == 200
    assert len(r_crit.json()["created_nodes"]) >= 2

    r_layout = client.post(f"/api/brainstorm/maps/{bmap['id']}/layout", headers=local)
    assert r_layout.status_code == 200

    r_imp = client.post("/api/brainstorm/maps/import-minimax", json={"limit": 4}, headers=local)
    assert r_imp.status_code == 200
    assert len(r_imp.json()["map"]["nodes"]) >= 2

    r_list = client.get("/api/brainstorm/maps")
    assert r_list.status_code == 200
    assert r_list.json()["count"] == 2
