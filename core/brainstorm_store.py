"""Nexus v2.0 Phase 2：思维风暴与交互式思维脑图存储与发散引擎（SQLite）。

支持两类风暴场景：
1. 项目内发散（绑定 ``project_id``）：围绕当前课题的路线、防撞车对策、消融与实验计划展开；
2. 跨项目自由发散（``project_id=""``）：从任意灵感或 MiniMax 后台发散提案出发寻找全新可做课题。

所有写操作保持幂等与事务一致；AI 发散（Expand）与红队拍砖（Critique）严格以只读规划模式执行，
检索本地论文库作为证据支撑，在模型不可用时提供诚实、结构化的离线降级分支。
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from core import paths

NODE_KINDS: Tuple[str, ...] = ("root", "idea", "evidence", "critique", "kill_test", "subtopic")
NODE_STATUSES: Tuple[str, ...] = ("active", "pruned", "promoted")

_LOCK = threading.Lock()
_HEX32 = re.compile(r"^[0-9a-f]{32}$")
_NODE_ID_RE = re.compile(r"^nd_[0-9a-f]{12}$")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def brainstorm_db_path() -> Path:
    return paths.data_root() / "brainstorm_maps.db"


def _connect(db_path: Optional[Path] = None) -> sqlite3.Connection:
    target = db_path or brainstorm_db_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target), timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS brainstorm_maps (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            topic TEXT NOT NULL DEFAULT '',
            project_id TEXT NOT NULL DEFAULT '',
            mode TEXT NOT NULL DEFAULT 'free',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS brainstorm_nodes (
            id TEXT PRIMARY KEY,
            map_id TEXT NOT NULL REFERENCES brainstorm_maps(id) ON DELETE CASCADE,
            parent_id TEXT NOT NULL DEFAULT '',
            kind TEXT NOT NULL DEFAULT 'idea',
            title TEXT NOT NULL,
            summary TEXT NOT NULL DEFAULT '',
            paper_ids_json TEXT NOT NULL DEFAULT '[]',
            status TEXT NOT NULL DEFAULT 'active',
            promoted_project_id TEXT NOT NULL DEFAULT '',
            x REAL NOT NULL DEFAULT 80,
            y REAL NOT NULL DEFAULT 220,
            collapsed INTEGER NOT NULL DEFAULT 0,
            sort_order INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_brainstorm_nodes_map ON brainstorm_nodes(map_id, sort_order);
        CREATE INDEX IF NOT EXISTS idx_brainstorm_maps_project ON brainstorm_maps(project_id, updated_at);
        """
    )
    return conn


def _new_map_id() -> str:
    return uuid.uuid4().hex


def _new_node_id() -> str:
    return "nd_" + uuid.uuid4().hex[:12]


def _clean_text(val: Any, *, max_len: int = 300, fallback: str = "") -> str:
    text = " ".join(str(val or "").split()).strip()
    if not text:
        return fallback
    return text[:max_len]


def _clean_paper_ids(val: Any) -> List[str]:
    if not isinstance(val, (list, tuple)):
        return []
    out: List[str] = []
    seen = set()
    for item in val:
        pid = str(item or "").strip()
        if pid and len(pid) <= 120 and pid not in seen:
            seen.add(pid)
            out.append(pid)
        if len(out) >= 12:
            break
    return out


def _row_to_node(row: sqlite3.Row) -> Dict[str, Any]:
    try:
        paper_ids = json.loads(row["paper_ids_json"] or "[]")
        if not isinstance(paper_ids, list):
            paper_ids = []
    except ValueError:
        paper_ids = []
    return {
        "id": row["id"],
        "map_id": row["map_id"],
        "parent_id": row["parent_id"],
        "kind": row["kind"],
        "title": row["title"],
        "summary": row["summary"],
        "paper_ids": [str(p) for p in paper_ids if str(p).strip()],
        "status": row["status"],
        "promoted_project_id": row["promoted_project_id"],
        "x": float(row["x"]),
        "y": float(row["y"]),
        "collapsed": bool(row["collapsed"]),
        "sort_order": int(row["sort_order"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _row_to_map_summary(row: sqlite3.Row, node_count: int = 0) -> Dict[str, Any]:
    return {
        "id": row["id"],
        "title": row["title"],
        "topic": row["topic"],
        "project_id": row["project_id"],
        "mode": row["mode"],
        "node_count": int(node_count),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def compute_tree_layout(nodes: Sequence[Mapping[str, Any]]) -> Dict[str, Tuple[float, float]]:
    """为脑图节点计算清晰、无重叠的左→右分层树坐标。"""
    if not nodes:
        return {}
    by_id = {str(n["id"]): n for n in nodes}
    children: Dict[str, List[str]] = {nid: [] for nid in by_id}
    roots: List[str] = []
    ordered = sorted(nodes, key=lambda n: (int(n.get("sort_order", 0)), str(n.get("created_at", "")), str(n["id"])))
    for n in ordered:
        nid = str(n["id"])
        pid = str(n.get("parent_id") or "")
        if pid and pid in by_id and pid != nid:
            children[pid].append(nid)
        else:
            roots.append(nid)

    col_dx = 300.0
    row_dy = 128.0
    start_x = 64.0
    start_y = 72.0
    positions: Dict[str, Tuple[float, float]] = {}
    leaf_cursor = [0]
    visited = set()

    def place(nid: str, depth: int) -> Tuple[float, float]:
        if nid in visited:
            return start_y, start_y
        visited.add(nid)
        kids = [k for k in children.get(nid, ()) if k not in visited]
        x = start_x + depth * col_dx
        if not kids:
            y = start_y + leaf_cursor[0] * row_dy
            leaf_cursor[0] += 1
            positions[nid] = (x, y)
            return y, y
        child_ys = [place(k, depth + 1) for k in kids]
        mid_y = (child_ys[0][0] + child_ys[-1][1]) / 2.0
        positions[nid] = (x, round(mid_y, 1))
        return child_ys[0][0], child_ys[-1][1]

    for r in roots:
        place(r, 0)
    # 孤立环兜底
    for n in ordered:
        nid = str(n["id"])
        if nid not in positions:
            positions[nid] = (start_x, start_y + leaf_cursor[0] * row_dy)
            leaf_cursor[0] += 1
    return positions


def _apply_layout_unlocked(conn: sqlite3.Connection, map_id: str) -> None:
    rows = conn.execute(
        "SELECT * FROM brainstorm_nodes WHERE map_id=? ORDER BY sort_order, created_at",
        (map_id,),
    ).fetchall()
    nodes = [_row_to_node(r) for r in rows]
    coords = compute_tree_layout(nodes)
    for nid, (x, y) in coords.items():
        conn.execute("UPDATE brainstorm_nodes SET x=?, y=? WHERE id=?", (x, y, nid))


def _load_map_unlocked(conn: sqlite3.Connection, map_id: str) -> Dict[str, Any]:
    mrow = conn.execute("SELECT * FROM brainstorm_maps WHERE id=?", (map_id,)).fetchone()
    if mrow is None:
        raise KeyError(f"思维风暴画布不存在：{map_id}")
    nrows = conn.execute(
        "SELECT * FROM brainstorm_nodes WHERE map_id=? ORDER BY sort_order, created_at, id",
        (map_id,),
    ).fetchall()
    nodes = [_row_to_node(r) for r in nrows]
    summary = _row_to_map_summary(mrow, len(nodes))
    summary["nodes"] = nodes
    return summary


def list_maps(*, project_id: Optional[str] = None, db_path: Optional[Path] = None) -> List[Dict[str, Any]]:
    with _LOCK, closing(_connect(db_path)) as conn:
        if project_id is None:
            rows = conn.execute(
                """
                SELECT m.*, COUNT(n.id) AS node_count
                FROM brainstorm_maps m
                LEFT JOIN brainstorm_nodes n ON n.map_id = m.id
                GROUP BY m.id
                ORDER BY m.updated_at DESC
                """
            ).fetchall()
        else:
            pid = str(project_id or "").strip()
            rows = conn.execute(
                """
                SELECT m.*, COUNT(n.id) AS node_count
                FROM brainstorm_maps m
                LEFT JOIN brainstorm_nodes n ON n.map_id = m.id
                WHERE m.project_id = ?
                GROUP BY m.id
                ORDER BY m.updated_at DESC
                """,
                (pid,),
            ).fetchall()
        return [_row_to_map_summary(r, r["node_count"]) for r in rows]


def get_map(map_id: str, *, db_path: Optional[Path] = None) -> Dict[str, Any]:
    with _LOCK, closing(_connect(db_path)) as conn:
        return _load_map_unlocked(conn, map_id)


def create_map(
    *,
    title: str,
    topic: str = "",
    project_id: str = "",
    seed_nodes: Optional[Sequence[Mapping[str, Any]]] = None,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    clean_title = _clean_text(title, max_len=140)
    if not clean_title:
        raise ValueError("画布标题不能为空")
    clean_topic = _clean_text(topic, max_len=1000)
    clean_pid = str(project_id or "").strip()
    if clean_pid and not _HEX32.fullmatch(clean_pid):
        raise ValueError("project_id 格式无效")
    mode = "project" if clean_pid else "free"
    now = _now_iso()
    map_id = _new_map_id()
    root_id = _new_node_id()

    with _LOCK, closing(_connect(db_path)) as conn:
        conn.execute(
            """
            INSERT INTO brainstorm_maps (id, title, topic, project_id, mode, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (map_id, clean_title, clean_topic, clean_pid, mode, now, now),
        )
        conn.execute(
            """
            INSERT INTO brainstorm_nodes
                (id, map_id, parent_id, kind, title, summary, paper_ids_json, status, promoted_project_id,
                 x, y, collapsed, sort_order, created_at, updated_at)
            VALUES (?, ?, '', 'root', ?, ?, '[]', 'active', '', 64, 220, 0, 0, ?, ?)
            """,
            (root_id, map_id, clean_title, clean_topic, now, now),
        )
        for idx, item in enumerate(seed_nodes or (), start=1):
            if not isinstance(item, Mapping):
                continue
            ntitle = _clean_text(item.get("title"), max_len=140)
            if not ntitle:
                continue
            kind = str(item.get("kind") or "idea").strip().lower()
            if kind not in NODE_KINDS or kind == "root":
                kind = "idea"
            nsummary = _clean_text(item.get("summary"), max_len=1200)
            npapers = _clean_paper_ids(item.get("paper_ids"))
            conn.execute(
                """
                INSERT INTO brainstorm_nodes
                    (id, map_id, parent_id, kind, title, summary, paper_ids_json, status, promoted_project_id,
                     x, y, collapsed, sort_order, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'active', '', 364, ?, 0, ?, ?, ?)
                """,
                (
                    _new_node_id(),
                    map_id,
                    root_id,
                    kind,
                    ntitle,
                    nsummary,
                    json.dumps(npapers, ensure_ascii=False),
                    72 + idx * 128,
                    idx,
                    now,
                    now,
                ),
            )
        _apply_layout_unlocked(conn, map_id)
        conn.commit()
        return _load_map_unlocked(conn, map_id)


def delete_map(map_id: str, *, db_path: Optional[Path] = None) -> bool:
    with _LOCK, closing(_connect(db_path)) as conn:
        cur = conn.execute("DELETE FROM brainstorm_maps WHERE id=?", (map_id,))
        conn.commit()
        if cur.rowcount == 0:
            raise KeyError(f"思维风暴画布不存在：{map_id}")
        return True


def add_node(
    map_id: str,
    *,
    parent_id: str,
    title: str,
    summary: str = "",
    kind: str = "idea",
    paper_ids: Sequence[str] = (),
    auto_layout: bool = True,
    db_path: Optional[Path] = None,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    clean_title = _clean_text(title, max_len=140)
    if not clean_title:
        raise ValueError("节点标题不能为空")
    clean_kind = str(kind or "idea").strip().lower()
    if clean_kind not in NODE_KINDS or clean_kind == "root":
        clean_kind = "idea"
    clean_summary = _clean_text(summary, max_len=1500)
    clean_papers = _clean_paper_ids(list(paper_ids))
    now = _now_iso()
    node_id = _new_node_id()

    with _LOCK, closing(_connect(db_path)) as conn:
        m = conn.execute("SELECT id FROM brainstorm_maps WHERE id=?", (map_id,)).fetchone()
        if m is None:
            raise KeyError(f"思维风暴画布不存在：{map_id}")
        parent = conn.execute(
            "SELECT id, x, y FROM brainstorm_nodes WHERE id=? AND map_id=?",
            (parent_id, map_id),
        ).fetchone()
        if parent is None:
            raise KeyError(f"父节点不存在：{parent_id}")
        max_order = conn.execute(
            "SELECT COALESCE(MAX(sort_order), 0) FROM brainstorm_nodes WHERE map_id=? AND parent_id=?",
            (map_id, parent_id),
        ).fetchone()[0]
        conn.execute(
            """
            INSERT INTO brainstorm_nodes
                (id, map_id, parent_id, kind, title, summary, paper_ids_json, status, promoted_project_id,
                 x, y, collapsed, sort_order, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'active', '', ?, ?, 0, ?, ?, ?)
            """,
            (
                node_id,
                map_id,
                parent_id,
                clean_kind,
                clean_title,
                clean_summary,
                json.dumps(clean_papers, ensure_ascii=False),
                float(parent["x"]) + 300.0,
                float(parent["y"]) + (int(max_order) * 120.0),
                int(max_order) + 1,
                now,
                now,
            ),
        )
        conn.execute("UPDATE brainstorm_maps SET updated_at=? WHERE id=?", (now, map_id))
        if auto_layout:
            _apply_layout_unlocked(conn, map_id)
        conn.commit()
        full_map = _load_map_unlocked(conn, map_id)
        node = next(n for n in full_map["nodes"] if n["id"] == node_id)
        return node, full_map


def update_node(
    map_id: str,
    node_id: str,
    patch: Mapping[str, Any],
    *,
    db_path: Optional[Path] = None,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    if not isinstance(patch, Mapping) or not patch:
        raise ValueError("更新内容不能为空")
    allowed = {"title", "summary", "kind", "status", "x", "y", "collapsed", "paper_ids"}
    unknown = set(patch.keys()) - allowed
    if unknown:
        raise ValueError(f"不支持的节点字段：{', '.join(sorted(unknown))}")

    now = _now_iso()
    with _LOCK, closing(_connect(db_path)) as conn:
        row = conn.execute(
            "SELECT * FROM brainstorm_nodes WHERE id=? AND map_id=?",
            (node_id, map_id),
        ).fetchone()
        if row is None:
            raise KeyError(f"节点不存在：{node_id}")
        cur = _row_to_node(row)
        if "title" in patch:
            nt = _clean_text(patch["title"], max_len=140)
            if not nt:
                raise ValueError("节点标题不能为空")
            cur["title"] = nt
        if "summary" in patch:
            cur["summary"] = _clean_text(patch["summary"], max_len=1500)
        if "kind" in patch:
            nk = str(patch["kind"] or "").strip().lower()
            if nk not in NODE_KINDS:
                raise ValueError(f"无效节点类型：{nk}")
            if cur["kind"] == "root" and nk != "root":
                raise ValueError("根节点类型不可更改")
            cur["kind"] = nk
        if "status" in patch:
            ns = str(patch["status"] or "").strip().lower()
            if ns not in NODE_STATUSES:
                raise ValueError(f"无效节点状态：{ns}")
            if cur["kind"] == "root" and ns == "pruned":
                raise ValueError("根节点不可剪枝")
            cur["status"] = ns
        if "x" in patch:
            cur["x"] = float(patch["x"])
        if "y" in patch:
            cur["y"] = float(patch["y"])
        if "collapsed" in patch:
            cur["collapsed"] = bool(patch["collapsed"])
        if "paper_ids" in patch:
            cur["paper_ids"] = _clean_paper_ids(patch["paper_ids"])

        conn.execute(
            """
            UPDATE brainstorm_nodes
            SET title=?, summary=?, kind=?, status=?, x=?, y=?, collapsed=?, paper_ids_json=?, updated_at=?
            WHERE id=? AND map_id=?
            """,
            (
                cur["title"],
                cur["summary"],
                cur["kind"],
                cur["status"],
                cur["x"],
                cur["y"],
                1 if cur["collapsed"] else 0,
                json.dumps(cur["paper_ids"], ensure_ascii=False),
                now,
                node_id,
                map_id,
            ),
        )
        if cur["kind"] == "root":
            conn.execute("UPDATE brainstorm_maps SET title=?, updated_at=? WHERE id=?", (cur["title"], now, map_id))
        else:
            conn.execute("UPDATE brainstorm_maps SET updated_at=? WHERE id=?", (now, map_id))
        conn.commit()
        full_map = _load_map_unlocked(conn, map_id)
        updated = next(n for n in full_map["nodes"] if n["id"] == node_id)
        return updated, full_map


def delete_node(map_id: str, node_id: str, *, db_path: Optional[Path] = None) -> Dict[str, Any]:
    now = _now_iso()
    with _LOCK, closing(_connect(db_path)) as conn:
        target = conn.execute(
            "SELECT id, kind FROM brainstorm_nodes WHERE id=? AND map_id=?",
            (node_id, map_id),
        ).fetchone()
        if target is None:
            raise KeyError(f"节点不存在：{node_id}")
        if target["kind"] == "root":
            raise ValueError("不能删除根节点；如需删除整张脑图请删除画布")
        rows = conn.execute("SELECT id, parent_id FROM brainstorm_nodes WHERE map_id=?", (map_id,)).fetchall()
        children: Dict[str, List[str]] = {}
        for r in rows:
            children.setdefault(r["parent_id"], []).append(r["id"])
        to_remove: List[str] = []
        stack = [node_id]
        while stack:
            nid = stack.pop()
            to_remove.append(nid)
            stack.extend(children.get(nid, ()))
        conn.executemany(
            "DELETE FROM brainstorm_nodes WHERE id=? AND map_id=?",
            [(nid, map_id) for nid in to_remove],
        )
        conn.execute("UPDATE brainstorm_maps SET updated_at=? WHERE id=?", (now, map_id))
        _apply_layout_unlocked(conn, map_id)
        conn.commit()
        return _load_map_unlocked(conn, map_id)


def auto_layout_map(map_id: str, *, db_path: Optional[Path] = None) -> Dict[str, Any]:
    with _LOCK, closing(_connect(db_path)) as conn:
        _load_map_unlocked(conn, map_id)
        _apply_layout_unlocked(conn, map_id)
        conn.execute("UPDATE brainstorm_maps SET updated_at=? WHERE id=?", (_now_iso(), map_id))
        conn.commit()
        return _load_map_unlocked(conn, map_id)


def _match_local_papers(query_text: str, limit: int = 5) -> List[Dict[str, str]]:
    """只读检索本机论文库，给脑图发散提供真实 [paper_id] 证据（不可用时静默返回空）。"""
    q = _clean_text(query_text, max_len=240)
    if not q:
        return []
    try:
        from app.backend import library

        data = library.list_papers(q=q[:80], limit=limit)
        papers = data.get("papers") if isinstance(data, dict) else []
        out = []
        for p in (papers or [])[:limit]:
            pid = str(p.get("id") or "").strip()
            title = str(p.get("title") or "").strip()
            if pid and title:
                out.append({"id": pid, "title": title[:160], "year": str(p.get("year") or "")})
        return out
    except Exception:
        return []


def _extract_json_array(raw_text: str) -> List[Dict[str, Any]]:
    text = str(raw_text or "").strip()
    if not text:
        return []
    fenced = re.search(r"```(?:json)?\s*(\[[\s\S]*?\])\s*```", text, re.I)
    if fenced:
        text = fenced.group(1)
    else:
        start = text.find("[")
        end = text.rfind("]")
        if start >= 0 and end > start:
            text = text[start : end + 1]
    try:
        parsed = json.loads(text)
    except ValueError:
        return []
    if isinstance(parsed, list):
        return [item for item in parsed if isinstance(item, dict)]
    return []


def _default_llm_generate(system_prompt: str, user_prompt: str) -> Tuple[str, str]:
    """只读规划模式调用当前配置的 LLM / CLI 客户端，返回 (text, model_note)。"""
    try:
        from app.backend.chat import build_llm_client

        client, err = build_llm_client()
        if client is None or err:
            return "", err or "模型未就绪"
        reply = client.chat(system_prompt, user_prompt, temperature=0.4)
        model_label = str(getattr(client, "model", "") or getattr(client, "provider", "") or "llm")
        return str(reply or ""), model_label
    except Exception as exc:
        return "", str(exc)


def _fallback_expand_branches(
    node: Mapping[str, Any],
    *,
    angle: str,
    count: int,
    papers: Sequence[Mapping[str, str]],
) -> List[Dict[str, Any]]:
    title = str(node.get("title") or "当前主题")
    angle_suffix = f"（视角：{angle}）" if angle else ""
    paper_ids = [p["id"] for p in papers[:2] if p.get("id")]
    paper_note = (
        f"可先对照库内相关文献：{', '.join(p['title'][:45] for p in papers[:2])}。"
        if papers
        else "建议先检索近 12 个月顶会论文补足对比基线。"
    )
    templates = [
        {
            "kind": "idea",
            "title": f"机制突破：{title[:28]} 的结构化拆解{angle_suffix}",
            "summary": f"将「{title}」拆分为可独立消融的核心机制模块，明确相比现有方法的唯一关键差异。",
            "paper_ids": paper_ids[:1],
        },
        {
            "kind": "subtopic",
            "title": f"场景迁移：{title[:28]} 的跨任务/跨模态扩展",
            "summary": "评估该方法在低资源、长程推理或跨视角场景下的泛化增益，避开拥挤主赛道撞车。",
            "paper_ids": paper_ids[1:2] or paper_ids[:1],
        },
        {
            "kind": "evidence",
            "title": f"文献证据与强基线锚定（{len(papers)} 篇命中）",
            "summary": paper_note,
            "paper_ids": [p["id"] for p in papers[:4] if p.get("id")],
        },
        {
            "kind": "kill_test",
            "title": "48 小时最小 Kill-Test 验证假设",
            "summary": f"固定计算预算构造最小对照实验，直接证伪或确认「{title[:26]}」最脆弱的前提假设。",
            "paper_ids": [],
        },
        {
            "kind": "idea",
            "title": "评测基准与防作弊指标设计",
            "summary": "设计可复现的硬指标与反捷径诊断集，把贡献从单点刷分升级为可复用评测范式。",
            "paper_ids": [],
        },
    ]
    return templates[: max(2, min(int(count or 4), 5))]


def _fallback_critique_branches(
    node: Mapping[str, Any],
    *,
    papers: Sequence[Mapping[str, str]],
) -> List[Dict[str, Any]]:
    title = str(node.get("title") or "当前方案")
    pids = [p["id"] for p in papers[:2] if p.get("id")]
    return [
        {
            "kind": "critique",
            "title": "Reviewer #2 质疑：新颖性与撞车风险",
            "summary": f"「{title[:32]}」与近期开源工作在核心叙事上可能存在重叠，需明确给出不可替代的技术增量与公平对比。",
            "paper_ids": pids,
        },
        {
            "kind": "critique",
            "title": "Reviewer #2 质疑：同预算基线与消融缺失",
            "summary": "若增益主要来自更多 token/算力或提示工程而非方法本身，审稿阶段极易被要求重跑同预算强基线。",
            "paper_ids": [],
        },
        {
            "kind": "kill_test",
            "title": "最小证伪实验（2 天 Kill-Test）",
            "summary": f"针对「{title[:28]}」设计最容易暴露失效的对抗样本或边界子集；若核心指标无显著提升则立即剪枝转向。",
            "paper_ids": [],
        },
    ]


def _lineage_text(full_map: Mapping[str, Any], node_id: str) -> str:
    by_id = {n["id"]: n for n in full_map.get("nodes") or ()}
    chain = []
    cur = by_id.get(node_id)
    guard = 0
    while cur and guard < 12:
        chain.append(f"[{cur['kind']}] {cur['title']}" + (f"：{cur['summary']}" if cur.get("summary") else ""))
        cur = by_id.get(cur.get("parent_id") or "")
        guard += 1
    return " -> ".join(reversed(chain))


def expand_node(
    map_id: str,
    node_id: str,
    *,
    angle: str = "",
    count: int = 4,
    use_llm: bool = True,
    llm_generator: Optional[Callable[[str, str], Tuple[str, str]]] = None,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """选中任意脑图节点，结合本地论文库以只读规划模式向下发散 3–5 个子分支。"""
    cap = max(2, min(int(count or 4), 5))
    full_map = get_map(map_id, db_path=db_path)
    target = next((n for n in full_map["nodes"] if n["id"] == node_id), None)
    if target is None:
        raise KeyError(f"节点不存在：{node_id}")

    lineage = _lineage_text(full_map, node_id)
    papers = _match_local_papers(f"{target['title']} {target.get('summary', '')} {angle}", limit=5)
    valid_paper_ids = {p["id"] for p in papers}
    paper_context = "\n".join(f"- [{p['id']}] {p['title']} ({p['year']})" for p in papers) or "（本地论文库暂无直接命中）"

    generated: List[Dict[str, Any]] = []
    gen_mode = "fallback"
    gen_note = ""

    if use_llm:
        sys_prompt = (
            "你是一位资深顶会科研思维风暴助手（规划只读模式）。"
            "请围绕给定脑图节点向下发散具体、差异化、可执行的研究分支。"
            "严格只输出 JSON 数组，每项包含 kind (idea|subtopic|evidence|kill_test)、"
            "title (≤36字)、summary (≤140字)、paper_ids (仅可引用上下文提供的真实 paper_id，无则 [])。"
        )
        user_prompt = (
            f"脑图主题：{full_map['title']}\n"
            f"当前节点路径：{lineage}\n"
            f"发散角度：{angle or '多角度科研创新发散（方法机制、跨领域迁移、文献锚定、最小验证）'}\n"
            f"期望分支数量：{cap}\n"
            f"本地论文库参考（仅允许引用这里出现的 id）：\n{paper_context}\n"
            "请输出严格 JSON 数组："
        )
        fn = llm_generator or _default_llm_generate
        raw, note = fn(sys_prompt, user_prompt)
        parsed = _extract_json_array(raw)
        if parsed:
            gen_mode = "llm"
            gen_note = note
            for item in parsed[:cap]:
                kind = str(item.get("kind") or "idea").strip().lower()
                if kind not in ("idea", "subtopic", "evidence", "kill_test"):
                    kind = "idea"
                pids = [p for p in _clean_paper_ids(item.get("paper_ids")) if not valid_paper_ids or p in valid_paper_ids]
                generated.append({
                    "kind": kind,
                    "title": _clean_text(item.get("title"), max_len=140),
                    "summary": _clean_text(item.get("summary"), max_len=1200),
                    "paper_ids": pids,
                })
            generated = [g for g in generated if g["title"]]
        else:
            gen_note = note or "模型返回不可解析，已降级为结构化离线发散模板"

    if not generated:
        gen_mode = "fallback"
        generated = _fallback_expand_branches(target, angle=angle, count=cap, papers=papers)

    created_nodes: List[Dict[str, Any]] = []
    updated_map = full_map
    for idx, spec in enumerate(generated):
        node, updated_map = add_node(
            map_id,
            parent_id=node_id,
            title=spec["title"],
            summary=spec["summary"],
            kind=spec["kind"],
            paper_ids=spec.get("paper_ids") or (),
            auto_layout=(idx == len(generated) - 1),
            db_path=db_path,
        )
        created_nodes.append(node)

    return {
        "mode": gen_mode,
        "note": gen_note,
        "created_nodes": created_nodes,
        "map": updated_map,
    }


def critique_node(
    map_id: str,
    node_id: str,
    *,
    focus: str = "",
    use_llm: bool = True,
    llm_generator: Optional[Callable[[str, str], Tuple[str, str]]] = None,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """对脑图节点执行 Reviewer #2 红队拍砖，挂出 critique + kill_test 警示子节点。"""
    full_map = get_map(map_id, db_path=db_path)
    target = next((n for n in full_map["nodes"] if n["id"] == node_id), None)
    if target is None:
        raise KeyError(f"节点不存在：{node_id}")

    lineage = _lineage_text(full_map, node_id)
    papers = _match_local_papers(f"{target['title']} {target.get('summary', '')} {focus}", limit=4)
    valid_paper_ids = {p["id"] for p in papers}
    paper_context = "\n".join(f"- [{p['id']}] {p['title']} ({p['year']})" for p in papers) or "（无直接命中）"

    generated: List[Dict[str, Any]] = []
    gen_mode = "fallback"
    gen_note = ""

    if use_llm:
        sys_prompt = (
            "你是极其挑剔的顶会 Reviewer #2（红队审计，只读模式）。"
            "请找出给定研究节点最致命的 2 个质疑点（kind=critique）和 1 个 48 小时最小证伪实验（kind=kill_test）。"
            "严格只输出 JSON 数组，每项含 kind (critique|kill_test)、title (≤36字)、summary (≤140字)、paper_ids。"
        )
        user_prompt = (
            f"脑图主题：{full_map['title']}\n"
            f"待拍砖节点路径：{lineage}\n"
            f"重点审视方向：{focus or '新颖性撞车、同预算公平性、核心假设漏洞与最小 Kill-Test'}\n"
            f"相关本地文献：\n{paper_context}\n"
            "请输出严格 JSON 数组："
        )
        fn = llm_generator or _default_llm_generate
        raw, note = fn(sys_prompt, user_prompt)
        parsed = _extract_json_array(raw)
        if parsed:
            gen_mode = "llm"
            gen_note = note
            for item in parsed[:4]:
                kind = str(item.get("kind") or "critique").strip().lower()
                if kind not in ("critique", "kill_test"):
                    kind = "critique"
                pids = [p for p in _clean_paper_ids(item.get("paper_ids")) if not valid_paper_ids or p in valid_paper_ids]
                generated.append({
                    "kind": kind,
                    "title": _clean_text(item.get("title"), max_len=140),
                    "summary": _clean_text(item.get("summary"), max_len=1200),
                    "paper_ids": pids,
                })
            generated = [g for g in generated if g["title"]]
        else:
            gen_note = note or "模型不可用，已使用结构化 Reviewer #2 红队清单"

    if not generated:
        gen_mode = "fallback"
        generated = _fallback_critique_branches(target, papers=papers)

    created_nodes: List[Dict[str, Any]] = []
    updated_map = full_map
    for idx, spec in enumerate(generated):
        node, updated_map = add_node(
            map_id,
            parent_id=node_id,
            title=spec["title"],
            summary=spec["summary"],
            kind=spec["kind"],
            paper_ids=spec.get("paper_ids") or (),
            auto_layout=(idx == len(generated) - 1),
            db_path=db_path,
        )
        created_nodes.append(node)

    return {
        "mode": gen_mode,
        "note": gen_note,
        "created_nodes": created_nodes,
        "map": updated_map,
    }


def import_minimax_proposals_map(
    *,
    project_id: str = "",
    title: str = "",
    limit: int = 8,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """将 MiniMax 后台发散提案或课题最新进展一键导入生成交互式思维脑图。"""
    cap = max(1, min(int(limit or 8), 16))
    seeds: List[Dict[str, Any]] = []
    map_title = _clean_text(title, max_len=140)
    topic = ""

    if project_id:
        try:
            from core.quota_knowledge import recent_docs

            docs = recent_docs(project_id=project_id, limit=cap)
            for doc in docs:
                seeds.append({
                    "kind": "evidence" if doc.get("track") == "project_mega_dossier" else "idea",
                    "title": _clean_text(doc.get("title") or doc.get("rel_path"), max_len=120),
                    "summary": _clean_text(doc.get("snippet") or doc.get("track_label") or "", max_len=400),
                    "paper_ids": [],
                })
            topic = "来自 MiniMax 后台针对本课题产出的最新调研、防撞车分析与实验建议"
        except Exception:
            pass
    else:
        try:
            from core.quota_command_center import load_state

            state = load_state()
            proposals = state.get("proposals") or []
            for prop in proposals[:cap]:
                if not isinstance(prop, dict):
                    continue
                summary_parts = [str(prop.get("summary") or "").strip()]
                if prop.get("min_verification_cost"):
                    summary_parts.append(f"最小验证成本：{prop['min_verification_cost']}")
                if prop.get("expected_gain"):
                    summary_parts.append(f"预期收益：{prop['expected_gain']}")
                seeds.append({
                    "kind": "idea",
                    "title": _clean_text(prop.get("title"), max_len=120),
                    "summary": _clean_text(" · ".join(p for p in summary_parts if p), max_len=500),
                    "paper_ids": [],
                })
            topic = "来自 MiniMax 后台跨课题发散产出的候选新课题，可继续 Expand / 红队拍砖 / 剪枝 / 一键立项"
        except Exception:
            pass

    if not seeds:
        seeds = [
            {
                "kind": "idea",
                "title": "待探索方向 A：跨领域机制迁移",
                "summary": "暂未读取到 MiniMax 提案，可直接点「继续发散」从本地论文库展开研究方向。",
                "paper_ids": [],
            },
            {
                "kind": "idea",
                "title": "待探索方向 B：可验证评测基准与诊断集",
                "summary": "围绕当前领域高频失效模式构建低成本、高信号评测基准。",
                "paper_ids": [],
            },
        ]

    final_title = map_title or ("MiniMax 课题推进脑图" if project_id else "MiniMax 发散新课题脑图")
    return create_map(
        title=final_title,
        topic=topic,
        project_id=project_id,
        seed_nodes=seeds,
        db_path=db_path,
    )


def promote_node_to_project(
    map_id: str,
    node_id: str,
    *,
    stage: str = "framing",
    project_creator: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """一键将脑图分支汇总并立项为新的活跃科研课题。"""
    full_map = get_map(map_id, db_path=db_path)
    nodes = full_map["nodes"]
    by_id = {n["id"]: n for n in nodes}
    target = by_id.get(node_id)
    if target is None:
        raise KeyError(f"节点不存在：{node_id}")

    # 汇总该节点及其活跃子节点作为新课题初始研究目标
    children_map: Dict[str, List[Dict[str, Any]]] = {}
    for n in nodes:
        if n["status"] != "pruned":
            children_map.setdefault(n["parent_id"], []).append(n)

    bullet_lines = []
    if target.get("summary"):
        bullet_lines.append(target["summary"])
    for child in children_map.get(node_id, ())[:8]:
        line = f"- [{child['kind']}] {child['title']}"
        if child.get("summary"):
            line += f"：{child['summary']}"
        bullet_lines.append(line)
    objective = "\n".join(bullet_lines).strip() or f"由思维风暴脑图「{full_map['title']}」分支衍生的新科研课题。"
    objective = objective[:2900]
    proj_title = _clean_text(target["title"], max_len=115, fallback="思维风暴衍生课题")

    if project_creator is not None:
        created_project = project_creator({"title": proj_title, "objective": objective, "stage": stage})
    else:
        from app.backend.research_projects import ProjectStore

        created_project = ProjectStore().create({
            "request_id": uuid.uuid4().hex,
            "title": proj_title,
            "objective": objective,
            "stage": stage,
        })

    new_pid = str((created_project or {}).get("id") or "").strip()
    now = _now_iso()
    with _LOCK, closing(_connect(db_path)) as conn:
        conn.execute(
            """
            UPDATE brainstorm_nodes
            SET status='promoted', promoted_project_id=?, updated_at=?
            WHERE id=? AND map_id=?
            """,
            (new_pid, now, node_id, map_id),
        )
        conn.execute("UPDATE brainstorm_maps SET updated_at=? WHERE id=?", (now, map_id))
        conn.commit()
        updated_map = _load_map_unlocked(conn, map_id)
        updated_node = next(n for n in updated_map["nodes"] if n["id"] == node_id)

    return {
        "project": created_project,
        "node": updated_node,
        "map": updated_map,
    }
