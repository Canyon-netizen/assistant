"""合并同基 id 的重复 arXiv 行：**行数对上了不等于信号保住了**（2026-10-07）。

## 缺口

真库同时有两种 arXiv id 写法（`2607.01987v1` 与 `arxiv:2607.01987`），
`known_arxiv_ids` 原来认不出后一种（已由 78b9c20 修好），
于是 13 对论文各占两行，**按标题/摘要搜会返回两次**。

## 为什么这条判据盯的不是「删对了几行」

删行数很容易对，13 组 → papers -13、papers_fts -13，谁都能做到。
**难的是被删那行带着赢家没有的信号**。实测 13 对**每一对**都带：

| 输家独有 | 例子 | 朴素合并的后果 |
|---|---|---|
| `venue_list` | `CCF-A(第七版)` / `THU-A(2019版,待核实)` | 这篇**打不出 venue 分** |
| `list_source` | `ccf_a_thu_a_2026_arxiv_scan` | venue 的出处，**不可追溯** |
| `categories.*` 独有标签 | `model_compression` / `image_recognition` | 标签检索**召不回** |

⇒ 一个只把行数对上的合并脚本是**假成功**：所有计数判据都绿，
而你刚把一份会议分级证据扔了。D4/D5 就是钉这个的。

## 另一个坑：FTS 虚表的 paper_id 不是外键

实测 `sqlite_master` 里**零触发器**，`papers_fts.paper_id` 是 UNINDEXED
列 ⇒ `DELETE FROM papers` **不会**清它，必然留下孤儿行，
让 `/api/papers/stats` 的 `index_legs` 永远报 `stale`
（`app/backend/library.py:2518` 的注释记了这个事故）。

| 判据 | 守什么 | 变异 |
|---|---|---|
| N1 | dry-run **不动库** | dry-run 也写 ⇒ 红 |
| N2 | `--apply` 无 `--backup` 拒绝执行 | 去掉检查 ⇒ 红 |
| N3 | 删对行数，且块/向量/chunks_fts **不变** | 连带删块 ⇒ 红 |
| **N4** | **`venue_list`/`list_source` 必须搬过去** | 不搬 ⇒ 红 |
| **N5** | **`categories` 逐轴取并集** | 整键覆盖 ⇒ 红 |
| N6 | `chunk_basis` **不得**被输家的 `api` 降级 | 照搬 ⇒ 红 |
| N7 | 三条腿都无孤儿 | 不删 `papers_fts` ⇒ 红 |
| N8 | 重复组归零 | 少删一组 ⇒ 红 |
| N9 | 赢家是**有块的那行**，平手取带版本号的 | 反过来 ⇒ 红 |
"""
from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "papers" / "dedupe_arxiv.py"


def _mkdb(path: Path):
    from db import connect
    conn = connect(str(path))
    return conn


def _seed(path: Path, *, both_have_chunks=False):
    """两对重复：一对输家带 venue 证据、一对不带。"""
    conn = _mkdb(path)
    rows = [
        # 组 1：输家带 venue 证据 + 独有标签
        ("2601.00001v1", "A", {"categories": {"task": ["llm_foundation"]},
                               "venue_status": {"status": "accepted"}}, True),
        ("arxiv:2601.00001", "A", {"categories": {"task": ["model_compression"],
                                                  "type": ["method"]},
                                   "venue_list": "CCF-A(第七版)",
                                   "list_source": "ccf_a_scan",
                                   "chunk_basis": "api"}, False),
        # 组 2：只有块差异
        ("2601.00002v1", "B", {"categories": {"task": ["ai_safety"]}}, True),
        ("arxiv:2601.00002", "B", {"categories": {"task": ["fairness_bias"]}},
         False),
    ]
    for pid, title, meta, with_chunks in rows:
        conn.execute("INSERT OR REPLACE INTO papers (id, title, source) "
                     "VALUES (?,?, 'arxiv')", (pid, title))
        conn.execute("UPDATE papers SET meta_json=? WHERE id=?",
                     (json.dumps(meta, ensure_ascii=False), pid))
        if with_chunks and not both_have_chunks:
            for i in range(3):
                cur = conn.execute(
                    "INSERT INTO chunks (paper_id, seq, text, section, tokens) "
                    "VALUES (?,?,?,?,?)", (pid, i, f"正文{i}", "S", 10))
                conn.execute("INSERT INTO chunks_fts (text, chunk_id, paper_id) "
                             "VALUES (?,?,?)", (f"正文{i}", cur.lastrowid, pid))
                conn.execute("INSERT INTO embeddings (chunk_id, dim, vector, "
                             "model) VALUES (?,?,?,?)",
                             (cur.lastrowid, 4, b"\x00" * 16, "m"))
        conn.execute("INSERT INTO papers_fts (title, abstract, paper_id) "
                     "VALUES (?,?,?)", (title, "abs", pid))
    conn.commit()
    conn.close()


def _run(*args):
    return subprocess.run([sys.executable, str(SCRIPT), *args],
                          cwd=ROOT, capture_output=True, text=True, timeout=300)


def _fp(conn):
    return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in ("papers", "chunks", "embeddings", "papers_fts", "chunks_fts")}


@pytest.fixture()
def db(tmp_path):
    p = tmp_path / "p.db"
    _seed(p)
    return p


def _apply(db):
    p = _run("--db", str(db), "--apply", "--backup", str(db) + ".bak")
    assert p.returncode == 0, p.stdout + p.stderr
    assert "RESULT OK" in p.stdout, p.stdout
    return p


# ── N1 / N2：安全阀 ──────────────────────────────────────────────
def test_N1_dry_run_changes_nothing(db):
    conn = sqlite3.connect(str(db))
    before = _fp(conn)
    conn.close()
    p = _run("--db", str(db))
    assert p.returncode == 0, p.stdout + p.stderr
    conn = sqlite3.connect(str(db))
    assert _fp(conn) == before, "dry-run 改了库"
    conn.close()


def test_N2_apply_without_backup_refuses(db):
    p = _run("--db", str(db), "--apply")
    assert p.returncode != 0, "没有备份竟执行了不可逆删行"
    assert "backup" in (p.stdout + p.stderr).lower()


# ── N3：删对行数，不伤块与向量 ────────────────────────────────────
def test_N3_counts(db):
    conn = sqlite3.connect(str(db))
    before = _fp(conn)
    conn.close()
    _apply(db)
    conn = sqlite3.connect(str(db))
    after = _fp(conn)
    conn.close()
    assert after["papers"] == before["papers"] - 2, after
    assert after["papers_fts"] == before["papers_fts"] - 2, after
    for k in ("chunks", "embeddings", "chunks_fts"):
        assert after[k] == before[k], f"{k} 被误伤：{before[k]} → {after[k]}"


# ── N4（承重）：会议证据必须搬过去 ────────────────────────────────
def test_N4_venue_evidence_carried_over(db):
    """删掉那行之前，它带着赢家**没有**的 venue 分级与出处。"""
    _apply(db)
    conn = sqlite3.connect(str(db))
    m = json.loads(conn.execute(
        "SELECT meta_json FROM papers WHERE id='2601.00001v1'"
    ).fetchone()[0])
    conn.close()
    assert m.get("venue_list") == "CCF-A(第七版)", \
        f"会议分级证据被丢了：{m.get('venue_list')!r}（打分器的 venue_weight 靠它）"
    assert m.get("list_source") == "ccf_a_scan", \
        f"venue 出处被丢了：{m.get('list_source')!r}"


# ── N5（承重）：categories 逐轴取并集 ────────────────────────────
def test_N5_categories_unioned_per_axis(db):
    _apply(db)
    conn = sqlite3.connect(str(db))
    m = json.loads(conn.execute(
        "SELECT meta_json FROM papers WHERE id='2601.00001v1'"
    ).fetchone()[0])
    g2 = json.loads(conn.execute(
        "SELECT meta_json FROM papers WHERE id='2601.00002v1'"
    ).fetchone()[0])
    conn.close()
    task = (m.get("categories") or {}).get("task") or []
    assert set(task) == {"llm_foundation", "model_compression"}, \
        f"标签没取并集（整键覆盖了赢家）：{task}"
    assert (m.get("categories") or {}).get("type") == ["method"], \
        "输家独有的轴整个丢了"
    assert set((g2.get("categories") or {}).get("task") or []) == \
        {"ai_safety", "fairness_bias"}, \
        (g2.get("categories") or {}).get("task")


# ── N6：chunk_basis 不得被降级 ───────────────────────────────────
def test_N6_chunk_basis_not_downgraded(db):
    """赢家有正文块，不能因为输家写着 `api` 就被降级成「没有正文」。"""
    _apply(db)
    conn = sqlite3.connect(str(db))
    m = json.loads(conn.execute(
        "SELECT meta_json FROM papers WHERE id='2601.00001v1'"
    ).fetchone()[0])
    n = conn.execute("SELECT COUNT(*) FROM chunks WHERE paper_id='2601.00001v1'"
                     ).fetchone()[0]
    conn.close()
    assert n > 0, "前提不成立：赢家没有块"
    assert m.get("chunk_basis") != "api", \
        f"赢家明明有 {n} 个块，chunk_basis 却写成了 api"


# ── N7：三条腿都无孤儿 ───────────────────────────────────────────
def test_N7_no_orphans_anywhere(db):
    _apply(db)
    conn = sqlite3.connect(str(db))
    o1 = conn.execute("SELECT COUNT(*) FROM embeddings e LEFT JOIN chunks c "
                      "ON c.id=e.chunk_id WHERE c.id IS NULL").fetchone()[0]
    o2 = conn.execute("SELECT COUNT(*) FROM papers_fts f LEFT JOIN papers p "
                      "ON p.id=f.paper_id WHERE p.id IS NULL").fetchone()[0]
    o3 = conn.execute("SELECT COUNT(*) FROM chunks_fts f LEFT JOIN chunks c "
                      "ON c.id=f.chunk_id WHERE c.id IS NULL").fetchone()[0]
    conn.close()
    assert (o1, o2, o3) == (0, 0, 0), \
        f"孤儿 嵌入={o1} 标题FTS={o2} 正文FTS={o3}"


# ── N8：重复组归零 ───────────────────────────────────────────────
def test_N8_no_groups_left(db):
    _apply(db)
    p = _run("--db", str(db), "--json")
    assert '"dry_run": true' in p.stdout, p.stdout
    assert '"groups": 0' in p.stdout, f"还有重复没清干净：{p.stdout}"


# ── N9：赢家选取规则 ─────────────────────────────────────────────
def test_N9_winner_is_the_one_with_chunks(db, tmp_path):
    from scripts.papers.dedupe_arxiv import find_duplicate_groups, pick_winner
    conn = sqlite3.connect(str(db))
    g = find_duplicate_groups(conn)
    assert set(g) == {"2601.00001", "2601.00002"}, g
    for base, ids in g.items():
        w = pick_winner(conn, ids)
        n = conn.execute("SELECT COUNT(*) FROM chunks WHERE paper_id=?",
                         (w,)).fetchone()[0]
        assert n > 0, f"{base} 选了没有块的 {w} —— 合并会把正文丢掉"
        assert not w.startswith("arxiv:"), \
            f"{base} 选了带前缀的行 {w}，而下次拉取认的是带版本号那行"
    conn.close()


def test_N9b_tie_prefers_versioned(tmp_path):
    """两边块一样多时，取带版本号的 —— 下次拉取更新的是那一行。"""
    from scripts.papers.dedupe_arxiv import pick_winner
    p = tmp_path / "tie.db"
    _seed(p, both_have_chunks=True)
    conn = sqlite3.connect(str(p))
    w = pick_winner(conn, ["2601.00001v1", "arxiv:2601.00001"])
    conn.close()
    assert w == "2601.00001v1", w