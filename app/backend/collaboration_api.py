"""C9 前端集成 — 协作模块(权限/团队/技能分享/仪表盘/审计日志) HTTP 路由。

业务逻辑位于 agents/collaboration.py(C-081..C-090)，本模块负责 FastAPI 路由注册与进程级状态封装。
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import Depends

from app.backend.security import require_local_origin
from agents.collaboration import (
    AuditLog,
    Permission,
    PermissionManager,
    SkillShare,
    TeamDashboard,
    TeamSpace,
)


# ────────────────────────── 状态(进程级单例) ──────────────────────────

_STATE: Dict[str, Any] = {}


def _ensure_state() -> Dict[str, Any]:
    """惰性初始化协作模块状态。返回状态 dict。

    字段:
      - permission_mgr: PermissionManager 实例
      - team_space: TeamSpace 实例
      - skill_share: SkillShare 实例
      - team_dashboard: TeamDashboard 实例
      - audit_log: AuditLog 实例
    """
    if _STATE.get("__ready__"):
        return _STATE

    # 1) PermissionManager: 定义角色 + 默认用户
    pm = PermissionManager()
    pm.define_role("admin", [Permission.READ, Permission.WRITE, Permission.EXECUTE, Permission.ADMIN])
    pm.define_role("editor", [Permission.READ, Permission.WRITE])
    pm.define_role("viewer", [Permission.READ])
    pm.assign("user1", "admin")
    pm.assign("user2", "editor")
    pm.assign("user3", "viewer")

    # 2) TeamSpace: 默认团队
    ts = TeamSpace()
    ts.create_team("Research Team")
    ts.add_member("Research Team", "user1")
    ts.add_member("Research Team", "user2")
    ts.create_team("Dev Team")
    ts.add_member("Dev Team", "user3")

    # 3) SkillShare: 默认技能
    ss = SkillShare()
    ss.publish("pdf_parser", "user1", {"name": "PDF Parser", "version": "1.0"})
    ss.publish("arxiv_search", "user1", {"name": "ArXiv Search", "version": "2.0"})
    ss.publish("latex_compile", "user2", {"name": "LaTeX Compile", "version": "1.5"})

    # 4) TeamDashboard: 默认数据
    td = TeamDashboard()
    td.record("Research Team", members=2, skills=5, workflows=3)
    td.record("Dev Team", members=1, skills=3, workflows=2)

    # 5) AuditLog: 默认日志
    al = AuditLog()
    al.log("user1", "create_team", "Research Team")
    al.log("user1", "add_member", "user2", team="Research Team")
    al.log("user2", "publish_skill", "latex_compile")
    al.log("user3", "view_dashboard", "Dev Team")

    _STATE.clear()
    _STATE.update({
        "__ready__": True,
        "permission_mgr": pm,
        "team_space": ts,
        "skill_share": ss,
        "team_dashboard": td,
        "audit_log": al,
    })
    return _STATE


# ────────────────────────── 路由注册 ──────────────────────────


def register_c9_routes(app) -> None:
    """注册 /api/team/* 系列协作端点。"""
    _ensure_state()

    # ── 权限 API ──
    @app.get("/api/team/permissions/{user_id}")
    async def get_user_permissions(user_id: str):
        """列出用户权限。"""
        pm: PermissionManager = _ensure_state()["permission_mgr"]
        perms = pm.list_user_permissions(user_id)
        return {
            "user_id": user_id,
            "permissions": [p.value for p in perms],
            "module_status": "ok",
        }

    @app.post("/api/team/permissions", dependencies=[Depends(require_local_origin)])
    async def assign_permission(body: Dict[str, Any]):
        """分配权限。body: user_id, role"""
        pm: PermissionManager = _ensure_state()["permission_mgr"]
        user_id = body.get("user_id", "")
        role = body.get("role", "")
        if not user_id or not role:
            return {"status": "error", "error": "user_id and role required"}
        try:
            pm.assign(user_id, role)
            _ensure_state()["audit_log"].log(user_id, "assign_permission", role)
            return {"status": "ok", "user_id": user_id, "role": role}
        except ValueError as e:
            return {"status": "error", "error": str(e)}

    @app.delete("/api/team/permissions/{user_id}/{permission}", dependencies=[Depends(require_local_origin)])
    async def revoke_permission(user_id: str, permission: str):
        """撤销用户的角色或单个权限，并记录实际发生的变更。"""
        state = _ensure_state()
        pm: PermissionManager = state["permission_mgr"]
        try:
            revoked = pm.revoke(user_id, permission)
        except ValueError as e:
            return {"status": "error", "error": str(e), "user_id": user_id,
                    "permission": permission, "revoked": False}
        if revoked:
            state["audit_log"].log(user_id, "revoke_permission", permission)
        return {"status": "ok", "user_id": user_id, "permission": permission,
                "revoked": revoked,
                "remaining_permissions": sorted(p.value for p in pm.list_user_permissions(user_id))}

    # ── 团队 API ──
    @app.post("/api/team/teams", dependencies=[Depends(require_local_origin)])
    async def create_team(body: Dict[str, Any]):
        """创建团队。body: name"""
        ts: TeamSpace = _ensure_state()["team_space"]
        name = body.get("name", "")
        if not name:
            return {"status": "error", "error": "name required"}
        try:
            team = ts.create_team(name)
            return {"status": "ok", "name": team.name}
        except ValueError as e:
            return {"status": "error", "error": str(e)}

    @app.post("/api/team/teams/{team_id}/members", dependencies=[Depends(require_local_origin)])
    async def add_team_member(team_id: str, body: Dict[str, Any]):
        """添加成员。body: user_id"""
        ts: TeamSpace = _ensure_state()["team_space"]
        user_id = body.get("user_id", "")
        if not user_id:
            return {"status": "error", "error": "user_id required"}
        try:
            ts.add_member(team_id, user_id)
            return {"status": "ok", "team": team_id, "member": user_id}
        except Exception as e:
            return {"status": "error", "error": str(e)}

    @app.get("/api/team/teams/{team_id}")
    async def get_team(team_id: str):
        """查询团队信息。"""
        ts: TeamSpace = _ensure_state()["team_space"]
        team = ts.get_team(team_id)
        if not team:
            return {"error": "team not found"}
        return {
            "name": team.name,
            "members": list(team.members),
            "skills": list(team.skills),
            "workflows": list(team.workflows),
        }

    # ── Dashboard API ──
    @app.get("/api/team/dashboard/{team_id}")
    async def get_team_dashboard(team_id: str):
        """团队统计。"""
        ts: TeamSpace = _ensure_state()["team_space"]
        team = ts.get_team(team_id)
        members = len(team.members) if team else 0
        skills = len(team.skills) if team else 0
        workflows = len(team.workflows) if team else 0
        return {
            "team_id": team_id,
            "members": members,
            "skills": skills,
            "workflows": workflows,
            "module_status": "ok",
        }

    # ── Skill Share API ──
    @app.post("/api/team/skills/publish", dependencies=[Depends(require_local_origin)])
    async def publish_skill(body: Dict[str, Any]):
        """发布技能。body: skill, author, spec"""
        ss: SkillShare = _ensure_state()["skill_share"]
        skill = body.get("skill", "")
        author = body.get("author", "")
        spec = body.get("spec", {})
        if not skill or not author:
            return {"status": "error", "error": "skill and author required"}
        ss.publish(skill, author, spec)
        return {"status": "ok", "skill": skill, "author": author}

    @app.get("/api/team/skills/by/{author_id}")
    async def get_author_skills(author_id: str):
        """查询作者技能。"""
        ss: SkillShare = _ensure_state()["skill_share"]
        skills = ss.list_by_author(author_id)
        return {
            "author_id": author_id,
            "skills": skills,
            "module_status": "ok",
        }

    # ── Audit Log API ──
    @app.get("/api/team/audit")
    async def get_audit_log(team_id: Optional[str] = None, limit: int = 50):
        """审计日志查询。"""
        al: AuditLog = _ensure_state()["audit_log"]
        entries = al.query(limit=limit)
        return {
            "entries": [
                {
                    "actor": e.actor,
                    "action": e.action,
                    "target": e.target,
                    "timestamp": e.timestamp,
                    "metadata": e.metadata,
                }
                for e in entries
            ],
            "module_status": "ok",
        }
