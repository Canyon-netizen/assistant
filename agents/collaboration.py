"""agents.collaboration — C9 协作 10 个模块 (C-081~C-090)。

包括:权限/团队空间/共享技能/模板市场/agent 消息/
异步队列/优先级/依赖队列/团队仪表盘/审计日志。
"""
from __future__ import annotations

import time
from collections import defaultdict
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, List, Optional, Union
import logging
logger = logging.getLogger(__name__)


# ────────────────────────── C-081 权限 ──────────────────────────


class Permission(str, Enum):
    READ = "read"
    WRITE = "write"
    EXECUTE = "execute"
    ADMIN = "admin"


@dataclass
class Role:
    name: str
    permissions: set = field(default_factory=set)


class PermissionManager:
    """基于角色的权限管理。"""

    def __init__(self) -> None:
        self._roles: Dict[str, Role] = {}
        self._user_roles: Dict[str, set] = defaultdict(set)
        self._revoked_permissions: Dict[str, set] = defaultdict(set)

    def define_role(self, name: str, permissions: List[Permission]) -> None:
        self._roles[name] = Role(name=name, permissions=set(permissions))

    def assign(self, user: str, role: str) -> None:
        if role not in self._roles:
            raise ValueError(f"role '{role}' not defined")
        self._user_roles[user].add(role)
        self._revoked_permissions[user].difference_update(self._roles[role].permissions)

    def has_permission(self, user: str, perm: Permission) -> bool:
        if perm in self._revoked_permissions.get(user, set()):
            return False
        for role_name in self._user_roles[user]:
            if perm in self._roles[role_name].permissions:
                return True
        return False

    def list_user_permissions(self, user: str) -> set:
        perms: set = set()
        for role_name in self._user_roles[user]:
            perms.update(self._roles[role_name].permissions)
        return perms - self._revoked_permissions.get(user, set())

    def revoke_role(self, user: str, role: str) -> bool:
        if role in self._user_roles.get(user, set()):
            self._user_roles[user].remove(role)
            return True
        return False

    def revoke_permission(self, user: str, perm: Permission) -> bool:
        if self.has_permission(user, perm):
            self._revoked_permissions[user].add(perm)
            return True
        return False

    def revoke_checked(self, user: str, target: Union[str, Permission]) -> tuple[bool, Optional[str]]:
        if isinstance(target, Permission):
            return self.revoke_permission(user, target), None
        if target in self._roles:
            return self.revoke_role(user, target), None
        try:
            perm = Permission(str(target).strip().lower())
        except ValueError:
            return False, f"unknown permission or role: '{target}'"
        return self.revoke_permission(user, perm), None

    def revoke(self, user: str, target: Union[str, Permission]) -> bool:
        revoked, err = self.revoke_checked(user, target)
        if err is not None:
            raise ValueError(err)
        return revoked


# ────────────────────────── C-082 团队空间 ──────────────────────────


@dataclass
class Team:
    name: str
    members: set = field(default_factory=set)
    skills: set = field(default_factory=set)
    workflows: set = field(default_factory=set)


class TeamSpace:
    """团队空间:成员/技能/工作流共享。"""

    def __init__(self) -> None:
        self._teams: Dict[str, Team] = {}

    def create_team(self, name: str) -> Team:
        if name in self._teams:
            raise ValueError(f"team '{name}' exists")
        team = Team(name=name)
        self._teams[name] = team
        return team

    def add_member(self, team: str, user: str) -> None:
        self._teams[team].members.add(user)

    def share_skill(self, team: str, skill: str) -> None:
        self._teams[team].skills.add(skill)

    def share_workflow(self, team: str, workflow: str) -> None:
        self._teams[team].workflows.add(workflow)

    def get_team(self, name: str) -> Optional[Team]:
        return self._teams.get(name)

    def list_teams(self) -> List[str]:
        return list(self._teams.keys())


# ────────────────────────── C-083 共享技能 ──────────────────────────


class SkillShare:
    """团队内技能共享注册表。"""

    def __init__(self) -> None:
        self._skills: Dict[str, Dict[str, Any]] = {}

    def publish(self, skill: str, author: str, spec: Dict[str, Any]) -> None:
        self._skills[skill] = {
            "author": author,
            "spec": spec,
            "published_at": time.time(),
        }

    def get(self, skill: str) -> Optional[Dict[str, Any]]:
        return self._skills.get(skill)

    def list_by_author(self, author: str) -> List[str]:
        return [n for n, info in self._skills.items() if info["author"] == author]


# ────────────────────────── C-084 模板市场 ──────────────────────────


@dataclass
class TemplateListing:
    name: str
    author: str
    description: str = ""
    rating: float = 0.0
    downloads: int = 0


class TemplateMarket:
    """模板市场:发布/下载/评分。"""

    def __init__(self) -> None:
        self._listings: Dict[str, TemplateListing] = {}

    def publish(self, listing: TemplateListing) -> None:
        self._listings[listing.name] = listing

    def download(self, name: str) -> Optional[TemplateListing]:
        listing = self._listings.get(name)
        if listing is not None:
            listing.downloads += 1
        return listing

    def rate(self, name: str, score: float) -> None:
        if name not in self._listings:
            raise ValueError("template not found")
        listing = self._listings[name]
        # 简单移动平均
        listing.rating = (listing.rating + score) / 2 if listing.rating > 0 else score

    def search(self, min_rating: float = 0.0) -> List[TemplateListing]:
        return sorted(
            (l for l in self._listings.values() if l.rating >= min_rating),
            key=lambda x: -x.rating,
        )


# ────────────────────────── C-085 Agent 消息 ──────────────────────────


@dataclass
class AgentMessage:
    sender: str
    recipient: str
    topic: str
    payload: Dict[str, Any] = field(default_factory=dict)
    timestamp: float = field(default_factory=time.time)


class AgentMailbox:
    """Agent 间消息总线(发布订阅)。"""

    def __init__(self) -> None:
        self._inboxes: Dict[str, List[AgentMessage]] = defaultdict(list)

    def send(self, msg: AgentMessage) -> None:
        self._inboxes[msg.recipient].append(msg)

    def receive(self, agent: str, topic: Optional[str] = None) -> List[AgentMessage]:
        msgs = list(self._inboxes[agent])
        self._inboxes[agent] = []
        if topic is not None:
            msgs = [m for m in msgs if m.topic == topic]
        return msgs

    def peek(self, agent: str) -> List[AgentMessage]:
        return list(self._inboxes.get(agent, []))


# ────────────────────────── C-086 异步队列 ──────────────────────────


class AsyncQueue:
    """简单异步任务队列。"""

    def __init__(self) -> None:
        self._items: List[Any] = []
        self._results: Dict[int, Any] = {}

    def push(self, item: Any) -> int:
        idx = len(self._items)
        self._items.append(item)
        return idx

    async def worker(self, processor: Callable[[Any], Any]) -> None:
        while self._items:
            item = self._items.pop(0)
            try:
                result = await processor(item) if asyncio.iscoroutinefunction(processor) else processor(item)
                # 简化:不存结果
            except Exception as _exc:
                logger.debug("Ignored error in agents/collaboration.py:216: %s", _exc)

    def size(self) -> int:
        return len(self._items)


import asyncio  # C9 模块需要

# ────────────────────────── C-087 优先级 ──────────────────────────


class PriorityQueue:
    """优先级队列(数字越小优先级越高)。"""

    def __init__(self) -> None:
        self._items: List[tuple] = []  # (priority, item)

    def push(self, item: Any, priority: int = 5) -> None:
        # 插入排序
        i = 0
        while i < len(self._items) and self._items[i][0] <= priority:
            i += 1
        self._items.insert(i, (priority, item))

    def pop(self) -> Optional[Any]:
        if not self._items:
            return None
        return self._items.pop(0)[1]

    def size(self) -> int:
        return len(self._items)


# ────────────────────────── C-088 依赖队列 ──────────────────────────


class DependencyQueue:
    """任务依赖队列(完成依赖后才执行)。"""

    def __init__(self) -> None:
        self._pending: Dict[str, List[str]] = defaultdict(list)  # dep -> tasks
        self._completed: set = set()

    def add_task(self, task: str, depends_on: List[str]) -> None:
        for dep in depends_on:
            self._pending[dep].append(task)

    def mark_complete(self, task: str) -> List[str]:
        """返回新可执行的任务列表。"""
        self._completed.add(task)
        ready: List[str] = []
        for dep_task in self._pending.get(task, []):
            # 简化:dep_task 无其它依赖时即可执行
            ready.append(dep_task)
        return ready

    def is_ready(self, task: str, depends_on: List[str]) -> bool:
        return all(dep in self._completed for dep in depends_on)


# ────────────────────────── C-089 团队仪表盘 ──────────────────────────


@dataclass
class TeamStats:
    total_teams: int
    total_members: int
    shared_skills: int
    shared_workflows: int


class TeamDashboard:
    """团队仪表盘数据汇总。"""

    def __init__(self) -> None:
        self._teams_data: Dict[str, Dict[str, int]] = {}

    def record(self, team: str, members: int, skills: int, workflows: int) -> None:
        self._teams_data[team] = {
            "members": members, "skills": skills, "workflows": workflows,
        }

    def summary(self) -> TeamStats:
        total_members = sum(t["members"] for t in self._teams_data.values())
        total_skills = sum(t["skills"] for t in self._teams_data.values())
        total_wf = sum(t["workflows"] for t in self._teams_data.values())
        return TeamStats(
            total_teams=len(self._teams_data),
            total_members=total_members,
            shared_skills=total_skills,
            shared_workflows=total_wf,
        )


# ────────────────────────── C-090 审计日志 ──────────────────────────


@dataclass
class AuditEntry:
    actor: str
    action: str
    target: str
    timestamp: float = field(default_factory=time.time)
    metadata: Dict[str, Any] = field(default_factory=dict)


class AuditLog:
    """不可变审计日志(append-only)。"""

    def __init__(self) -> None:
        self._entries: List[AuditEntry] = []

    def log(self, actor: str, action: str, target: str, **metadata: Any) -> None:
        self._entries.append(AuditEntry(
            actor=actor, action=action, target=target,
            metadata=dict(metadata),
        ))

    def query(
        self,
        actor: Optional[str] = None,
        action: Optional[str] = None,
        limit: int = 100,
    ) -> List[AuditEntry]:
        result = self._entries
        if actor:
            result = [e for e in result if e.actor == actor]
        if action:
            result = [e for e in result if e.action == action]
        return result[-limit:]

    def count(self) -> int:
        return len(self._entries)