"""Tests for agents.collaboration — C9 协作 10 个模块。"""
from __future__ import annotations

import asyncio
import pytest

from agents.collaboration import (
    AgentMailbox,
    AgentMessage,
    AsyncQueue,
    AuditEntry,
    AuditLog,
    DependencyQueue,
    Permission,
    PermissionManager,
    PriorityQueue,
    SkillShare,
    TeamDashboard,
    TeamSpace,
    TemplateListing,
    TemplateMarket,
    TeamStats,
)


# ────────── C-081 Permissions ──────────


class TestPermissions:
    def test_role_and_assignment(self):
        m = PermissionManager()
        m.define_role("admin", [Permission.READ, Permission.WRITE])
        m.assign("alice", "admin")
        assert m.has_permission("alice", Permission.READ)

    def test_no_permission(self):
        m = PermissionManager()
        m.define_role("viewer", [Permission.READ])
        m.assign("alice", "viewer")
        assert m.has_permission("alice", Permission.WRITE) is False

    def test_undefined_role_raises(self):
        m = PermissionManager()
        with pytest.raises(ValueError):
            m.assign("alice", "ghost")

    def test_list_user_permissions(self):
        m = PermissionManager()
        m.define_role("admin", [Permission.READ, Permission.WRITE, Permission.EXECUTE])
        m.assign("alice", "admin")
        perms = m.list_user_permissions("alice")
        assert Permission.READ in perms
        assert Permission.WRITE in perms


# ────────── C-082 Team Space ──────────


class TestTeamSpace:
    def test_create_team(self):
        s = TeamSpace()
        t = s.create_team("alpha")
        assert t.name == "alpha"
        assert s.list_teams() == ["alpha"]

    def test_duplicate_raises(self):
        s = TeamSpace()
        s.create_team("alpha")
        with pytest.raises(ValueError):
            s.create_team("alpha")

    def test_add_member_and_skills(self):
        s = TeamSpace()
        s.create_team("alpha")
        s.add_member("alpha", "alice")
        s.share_skill("alpha", "arxiv_search")
        s.share_workflow("alpha", "daily_digest")
        team = s.get_team("alpha")
        assert "alice" in team.members
        assert "arxiv_search" in team.skills
        assert "daily_digest" in team.workflows


# ────────── C-083 Skill Share ──────────


class TestSkillShare:
    def test_publish_and_get(self):
        s = SkillShare()
        s.publish("arxiv_search", "alice", {"name": "arxiv_search"})
        info = s.get("arxiv_search")
        assert info["author"] == "alice"

    def test_list_by_author(self):
        s = SkillShare()
        s.publish("a", "alice", {})
        s.publish("b", "alice", {})
        s.publish("c", "bob", {})
        assert sorted(s.list_by_author("alice")) == ["a", "b"]


# ────────── C-084 Template Market ──────────


class TestTemplateMarket:
    def test_publish_and_download(self):
        m = TemplateMarket()
        m.publish(TemplateListing(name="x", author="alice"))
        listing = m.download("x")
        assert listing is not None
        assert listing.downloads == 1

    def test_rate(self):
        m = TemplateMarket()
        m.publish(TemplateListing(name="x", author="alice"))
        m.rate("x", 5.0)
        m.rate("x", 3.0)
        # (5 + 3) / 2 = 4.0
        assert m._listings["x"].rating == pytest.approx(4.0, abs=1e-6)

    def test_search(self):
        m = TemplateMarket()
        m.publish(TemplateListing(name="high", author="a"))
        m.publish(TemplateListing(name="low", author="a"))
        m.rate("high", 5.0)
        m.rate("low", 2.0)
        results = m.search()
        assert results[0].name == "high"


# ────────── C-085 Agent Mailbox ──────────


class TestAgentMailbox:
    def test_send_and_receive(self):
        m = AgentMailbox()
        m.send(AgentMessage(sender="a", recipient="b", topic="task"))
        msgs = m.receive("b")
        assert len(msgs) == 1
        assert msgs[0].sender == "a"

    def test_receive_filters_topic(self):
        m = AgentMailbox()
        m.send(AgentMessage(sender="a", recipient="b", topic="task"))
        m.send(AgentMessage(sender="c", recipient="b", topic="alert"))
        tasks = m.receive("b", topic="task")
        assert len(tasks) == 1

    def test_peek_doesnt_consume(self):
        m = AgentMailbox()
        m.send(AgentMessage(sender="a", recipient="b", topic="x"))
        assert len(m.peek("b")) == 1
        assert len(m.peek("b")) == 1  # peek 不消费

    def test_receive_consumes(self):
        m = AgentMailbox()
        m.send(AgentMessage(sender="a", recipient="b", topic="x"))
        m.receive("b")
        assert m.peek("b") == []


# ────────── C-086 Async Queue ──────────


class TestAsyncQueue:
    def test_push_size(self):
        q = AsyncQueue()
        q.push("a")
        q.push("b")
        assert q.size() == 2


# ────────── C-087 Priority ──────────


class TestPriorityQueue:
    def test_priority_order(self):
        q = PriorityQueue()
        q.push("low", priority=10)
        q.push("high", priority=1)
        q.push("mid", priority=5)
        assert q.pop() == "high"
        assert q.pop() == "mid"
        assert q.pop() == "low"

    def test_empty_pop(self):
        q = PriorityQueue()
        assert q.pop() is None


# ────────── C-088 Dependency ──────────


class TestDependencyQueue:
    def test_ready_when_deps_done(self):
        q = DependencyQueue()
        q.add_task("b", depends_on=["a"])
        assert q.is_ready("b", ["a"]) is False
        q.mark_complete("a")
        assert q.is_ready("b", ["a"]) is True

    def test_no_deps_ready_immediately(self):
        q = DependencyQueue()
        q.add_task("a", depends_on=[])
        assert q.is_ready("a", []) is True


# ────────── C-089 Team Dashboard ──────────


class TestTeamDashboard:
    def test_summary(self):
        d = TeamDashboard()
        d.record("alpha", members=3, skills=5, workflows=2)
        d.record("beta", members=5, skills=10, workflows=4)
        s = d.summary()
        assert s.total_teams == 2
        assert s.total_members == 8
        assert s.shared_skills == 15

    def test_empty_dashboard(self):
        d = TeamDashboard()
        s = d.summary()
        assert s.total_teams == 0
        assert s.total_members == 0


# ────────── C-090 Audit Log ──────────


class TestAuditLog:
    def test_log_and_count(self):
        log = AuditLog()
        log.log("alice", "create", "wf-1")
        log.log("bob", "delete", "wf-2")
        assert log.count() == 2

    def test_query_by_actor(self):
        log = AuditLog()
        log.log("alice", "create", "x")
        log.log("bob", "delete", "y")
        entries = log.query(actor="alice")
        assert len(entries) == 1
        assert entries[0].actor == "alice"

    def test_query_by_action(self):
        log = AuditLog()
        log.log("alice", "create", "x")
        log.log("alice", "delete", "y")
        log.log("bob", "create", "z")
        creates = log.query(action="create")
        assert len(creates) == 2

    def test_query_with_limit(self):
        log = AuditLog()
        for i in range(10):
            log.log("alice", "test", f"target-{i}")
        assert len(log.query(limit=3)) == 3

    def test_metadata_preserved(self):
        log = AuditLog()
        log.log("alice", "create", "x", source="cli", version="1.0")
        entry = log.query()[0]
        assert entry.metadata["source"] == "cli"
        assert entry.metadata["version"] == "1.0"


class TestIntegrationSmoke:
    def test_full_team_workflow(self):
        """C-081 + C-082 + C-085 + C-090 联合。"""
        # 1. 权限
        pm = PermissionManager()
        pm.define_role("dev", [Permission.READ, Permission.WRITE])
        pm.assign("alice", "dev")

        # 2. 团队
        ts = TeamSpace()
        ts.create_team("alpha")
        ts.add_member("alpha", "alice")

        # 3. 消息
        mb = AgentMailbox()
        mb.send(AgentMessage(sender="system", recipient="alice", topic="task"))

        # 4. 审计
        log = AuditLog()
        log.log("alice", "join", "alpha", role="dev")

        # 验证
        assert pm.has_permission("alice", Permission.WRITE)
        assert "alice" in ts.get_team("alpha").members
        assert len(mb.receive("alice")) == 1
        assert log.count() == 1