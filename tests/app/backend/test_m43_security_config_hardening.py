"""Issue #36：权限撤销、写接口同源边界与配置降级回归。"""
import logging

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agents.collaboration import Permission, PermissionManager
from app.backend import collaboration_api as collaboration
from app.backend import config as cfg


def test_permission_revocation_is_per_user_and_reassignment_restores():
    pm = PermissionManager()
    pm.define_role("admin", list(Permission))
    for user in ("alice", "bob"):
        pm.assign(user, "admin")
    assert pm.revoke("alice", Permission.WRITE) is True
    assert not pm.has_permission("alice", Permission.WRITE)
    assert pm.list_user_permissions("alice") == set(Permission) - {Permission.WRITE}
    assert pm.list_user_permissions("bob") == set(Permission)
    assert all(pm.has_permission("alice", p) for p in Permission if p != Permission.WRITE)
    assert pm.revoke_permission("alice", Permission.WRITE) is False
    pm.assign("alice", "admin")
    assert pm.has_permission("alice", Permission.WRITE)
    assert pm.revoke("alice", " WRITE ") is True
    assert pm.revoke("alice", "admin") is True
    assert pm.list_user_permissions("alice") == set()
    assert pm.revoke_role("alice", "admin") is False
    assert pm.revoke("unknown", "read") is False
    with pytest.raises(ValueError, match="unknown permission or role: 'invalid'"):
        pm.revoke("alice", "invalid")


@pytest.fixture
def api(monkeypatch, tmp_path):
    monkeypatch.setattr(collaboration, "_STATE", {})
    monkeypatch.setattr(cfg, "config", cfg.default_config())
    monkeypatch.setattr(cfg, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(cfg, "notify_change", lambda *args: None)
    monkeypatch.setattr(cfg, "_loaded_llm_keys", cfg.loaded_llm_keys())
    app = FastAPI()
    collaboration.register_c9_routes(app)
    cfg.register_config_routes(app)
    return TestClient(app, base_url="http://127.0.0.1:7860")


def test_delete_revokes_and_logs_only_actual_changes(api):
    path = "/api/team/permissions/user1/write"
    response = api.delete(path)
    assert response.status_code == 200
    result = response.json()
    assert result == {"status": "ok", "user_id": "user1", "permission": "write",
                      "revoked": True, "remaining_permissions": ["admin", "execute", "read"]}
    assert "write" not in api.get("/api/team/permissions/user1").json()["permissions"]
    assert api.delete(path).json()["revoked"] is False
    assert api.delete("/api/team/permissions/user3/write").json()["revoked"] is False
    invalid = api.delete("/api/team/permissions/user1/invalid").json()
    assert invalid == {"status": "error", "error": "unknown permission or role: 'invalid'",
                       "user_id": "user1", "permission": "invalid", "revoked": False}
    entries = api.get("/api/team/audit").json()["entries"]
    revoked = [e for e in entries if e["action"] == "revoke_permission"]
    assert len(revoked) == 1
    assert (revoked[0]["actor"], revoked[0]["target"]) == ("user1", "write")
    assert api.post("/api/team/permissions", json={"user_id": "user1", "role": "admin"}).json()["status"] == "ok"
    assert "write" in api.get("/api/team/permissions/user1").json()["permissions"]
    entries = api.get("/api/team/audit").json()["entries"]
    assert any(e["action"] == "assign_permission" and e["actor"] == "user1" and e["target"] == "admin" for e in entries)
    assert api.delete("/api/team/permissions/user1/admin").json()["remaining_permissions"] == []


SETTINGS_WRITES = [
    ("PUT", "/api/settings/general", {"theme": "dark"}),
    ("PUT", "/api/settings/llm", {"temperature": 0.3}),
    ("POST", "/api/settings/import", {"general": {"theme": "dark"}}),
    ("POST", "/api/settings/reset", None),
    ("PUT", "/api/settings/general/theme", {"value": "dark"}),
]
TEAM_WRITES = [
    ("DELETE", "/api/team/permissions/user1/write", None),
    ("POST", "/api/team/permissions", {"user_id": "new", "role": "admin"}),
    ("POST", "/api/team/teams", {"name": "New Team"}),
    ("POST", "/api/team/teams/Research%20Team/members", {"user_id": "new"}),
    ("POST", "/api/team/skills/publish", {"skill": "new", "author": "user1", "spec": {}}),
]


@pytest.mark.parametrize("method,path,body", SETTINGS_WRITES + TEAM_WRITES)
@pytest.mark.parametrize("headers", [{"Origin": "https://evil.example"}, {"X-Forwarded-For": "127.0.0.1"}])
def test_write_routes_reject_foreign_requests_without_mutation(api, method, path, body, headers):
    before = cfg._config_snapshot()
    audit_before = api.get("/api/team/audit").json()
    response = api.request(method, path, json=body, headers=headers)
    assert response.status_code == 403, response.text
    assert response.headers["Cache-Control"] == "no-store"
    assert cfg._config_snapshot() == before
    assert not cfg.CONFIG_PATH.exists()
    assert api.get("/api/team/audit").json() == audit_before
    assert "write" in api.get("/api/team/permissions/user1").json()["permissions"]
    assert api.get("/api/team/permissions/new").json()["permissions"] == []
    assert api.get("/api/team/teams/New%20Team").json() == {"error": "team not found"}
    assert "new" not in api.get("/api/team/teams/Research%20Team").json()["members"]
    assert "new" not in api.get("/api/team/skills/by/user1").json()["skills"]


@pytest.mark.parametrize("method,path,body", SETTINGS_WRITES + TEAM_WRITES)
def test_write_routes_allow_local_same_origin(api, method, path, body):
    response = api.request(method, path, json=body, headers={"Origin": "http://127.0.0.1:7860"})
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "ok"


def test_corrupt_config_warns_and_returns_defaults(tmp_path, monkeypatch, caplog):
    path = tmp_path / "config.json"
    path.write_text("{broken", encoding="utf-8")
    monkeypatch.setattr(cfg, "CONFIG_PATH", path)
    monkeypatch.setattr(cfg, "_loaded_llm_keys", cfg.loaded_llm_keys())
    with caplog.at_level(logging.WARNING, logger=cfg.__name__):
        loaded = cfg.load_config()
    assert isinstance(loaded, cfg.AppConfig)
    assert loaded == cfg.default_config()
    assert any(r.levelno == logging.WARNING and "加载配置文件失败，已回退默认配置" in r.message
               and str(path) in r.message and "JSONDecodeError" in r.message for r in caplog.records)


@pytest.mark.parametrize("existing", ["", "   ", "http://127.0.0.1:11450"])
def test_embed_url_uses_config_only_when_environment_is_blank(monkeypatch, existing):
    monkeypatch.setenv("PAPER_EMBED_URL", existing)
    config = cfg.default_config()
    config.llm.embed_url = "http://127.0.0.1:11434"
    expected = existing or config.llm.embed_url
    if not existing.strip():
        expected = config.llm.embed_url
    assert cfg.apply_embed_url_env(config) == expected
    assert cfg.os.environ["PAPER_EMBED_URL"] == expected
