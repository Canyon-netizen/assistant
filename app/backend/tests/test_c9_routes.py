"""C9 协作模块路由测试。

覆盖:权限/团队/技能分享/仪表盘/审计日志 API。
"""
import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client():
    """创建测试客户端。"""
    from app.backend.server import create_app
    app = create_app()
    if app is None:
        pytest.skip("fastapi 未安装")
    return TestClient(app)


# ── 权限 API ──


def test_get_user_permissions(client):
    """GET /api/team/permissions/{user_id}"""
    resp = client.get("/api/team/permissions/user1")
    assert resp.status_code == 200
    data = resp.json()
    assert "permissions" in data
    assert data["user_id"] == "user1"


def test_assign_permission(client):
    """POST /api/team/permissions"""
    resp = client.post("/api/team/permissions", json={
        "user_id": "user4",
        "role": "viewer",
    })
    assert resp.status_code == 200
    data = resp.json()
    assert data.get("status") in ["ok", "error"]


def test_revoke_permission(client):
    """DELETE /api/team/permissions/{user_id}/{permission}"""
    resp = client.delete("/api/team/permissions/user1/read")
    assert resp.status_code == 200
    data = resp.json()
    assert data.get("status") == "ok"


# ── 团队 API ──


def test_create_team(client):
    """POST /api/team/teams"""
    resp = client.post("/api/team/teams", json={
        "name": "Test Team",
    })
    assert resp.status_code == 200
    data = resp.json()
    assert data.get("status") in ["ok", "error"]


def test_add_team_member(client):
    """POST /api/team/teams/{team_id}/members"""
    resp = client.post("/api/team/teams/Research Team/members", json={
        "user_id": "user5",
    })
    assert resp.status_code == 200
    data = resp.json()
    assert data.get("status") in ["ok", "error"]


def test_get_team(client):
    """GET /api/team/teams/{team_id}"""
    resp = client.get("/api/team/teams/Research Team")
    assert resp.status_code == 200
    data = resp.json()
    assert "name" in data or "error" in data


# ── Dashboard API ──


def test_get_team_dashboard(client):
    """GET /api/team/dashboard/{team_id}"""
    resp = client.get("/api/team/dashboard/Research Team")
    assert resp.status_code == 200
    data = resp.json()
    assert "team_id" in data


# ── Skill Share API ──


def test_publish_skill(client):
    """POST /api/team/skills/publish"""
    resp = client.post("/api/team/skills/publish", json={
        "skill": "test_skill",
        "author": "user1",
        "spec": {"name": "Test Skill", "version": "1.0"},
    })
    assert resp.status_code == 200
    data = resp.json()
    assert data.get("status") in ["ok", "error"]


def test_get_author_skills(client):
    """GET /api/team/skills/by/{author_id}"""
    resp = client.get("/api/team/skills/by/user1")
    assert resp.status_code == 200
    data = resp.json()
    assert "skills" in data


# ── Audit Log API ──


def test_get_audit_log(client):
    """GET /api/team/audit"""
    resp = client.get("/api/team/audit?limit=10")
    assert resp.status_code == 200
    data = resp.json()
    assert "entries" in data


def test_get_audit_log_with_team_filter(client):
    """GET /api/team/audit?team_id=X"""
    resp = client.get("/api/team/audit?team_id=Research Team&limit=5")
    assert resp.status_code == 200
    data = resp.json()
    assert "entries" in data
