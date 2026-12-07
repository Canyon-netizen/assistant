#!/usr/bin/env python3
"""合并库里同基 id 的重复 arXiv 论文（默认**只报告不动库**）。

## 缺口是怎么来的

真库同时存在两种 arXiv id 写法（2026-10-07 实测）：

| 形态 | 条数 | 有正文 |
|---|---:|---|
| `2607.01987v1`（带版本） | 784 | ✅ |
| `arxiv:2607.01987`（前缀） | **2145** | ❌ |

`known_arxiv_ids` 原来认不出前缀那一种（已由 78b9c20 修好），
于是同一篇被插了两行。**实测已有 13 对**，标题逐字相同。

这 13 对在库里的形状完全一致：

- 赢家（`v1`，9-30 入库）：33–112 个块，多数带向量；
- 输家（`arxiv:`，10-06 入库）：**0 chunks / 0 chunks_fts /
  0 paper_authors**，但**各有一行 `papers_fts`** ⇒ 按标题/摘要搜这篇
  **返回两次**。

⇒ 合并不需要改指任何子数据，只需删输家并清它的 `papers_fts`。

## ⚠ 为什么不能「留一行删一行」

**输家带着赢家没有的信号**，13 对里**每一对**都是：

| 输家独有的东西 | 例子 | 丢了会怎样 |
|---|---|---|
| `categories` 各轴的独有标签 | `model_compression`、`image_recognition` | 标签检索召不回这篇 |
| `venue_list` | `CCF-A(第七版)` / `THU-A(2019版,待核实)` | **打分器的 `venue_weight` 失去依据** |
| `list_source` | `ccf_a_thu_a_2026_arxiv_scan` | 上面那条 venue 的出处，删了不可追溯 |

⇒ 本脚本对 `meta_json` 做**并集合并**：输家有而赢家没有的键一律搬过去；
`categories` 逐轴取并集；**但 `chunk_basis` 不搬** —— 赢家既然有正文块，
就该记 `fulltext`，不能因为输家写着 `api` 就把赢家降级成没有正文。

## 用法

    # 只报告（默认，不动库）
    python3 scripts/papers/dedupe_arxiv.py
    python3 scripts/papers/dedupe_arxiv.py --db /path/to/papers.db

    # 真合并（先备份，备份路径必填）
    python3 scripts/papers/dedupe_arxiv.py --apply --backup .runtime/papers.bak.db

## 安全

- 默认 **dry-run**，不连写；
- `--apply` 必须配 `--backup`，否则拒绝执行；
- 每组一个事务，失败即回滚；
- 跑完**自检**：块数 / 向量数不变、无孤儿向量、无孤儿 `papers_fts`、
  重复组归零 —— 对不上就明说并以非 0 退出。
"""
from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from core.paths import data_root  # noqa: E402
# ⚠⚠ 2026-10-20：`chunks_fts` 有两种**形状**（普通 / external content）。
#   「FTS 有几条」问索引自己的账本（`chunks_fts_docsize`）；
#   「FTS 行指向不存在的块」用 `db.fts_ghost_count`（形状感知，且不会
#   退化成把 `chunks` 放外层去 JOIN 虚表 ⇒ O(n²)）。
from db import fts_ghost_count  # noqa: E402
from db.fts_shape import fts_index_count  # noqa: E402
from db.arxiv_source import _ARXIV_FORM_RE  # noqa: E402

#: 输家身上这几个键是「会议分级证据」，丢了这篇就打不出 venue 分。
_MUST_CARRY = ("venue_list", "list_source")


# ── 找重复 ─────────────────────────────────────────────────────────


def find_duplicate_groups(conn) -> dict:
    """{基 id: [该组里的实际主键...]}，只含**真的有重复**的组。"""
    g: dict = defaultdict(list)
    for (pid,) in conn.execute("SELECT id FROM papers WHERE source='arxiv'"):
        m = _ARXIV_FORM_RE.match(str(pid or "").strip())
        if m:
            g[m.group(1)].append(pid)
    return {base: ids for base, ids in g.items() if len(ids) > 1}


def pick_winner(conn, ids):
    """留哪一行：**块多的留**；块一样多时留带版本号的那个。

    ⚠ 为什么平手要留 `vN`：下一次拉取时 `known_arxiv_ids` 建的映射是
    基 id → **带版本号那一行**（它在论文列表里排序也更靠前）。
    留错行会让「补上正文」写进一条马上被当成重复的行。
    """
    def rank(pid):
        n = conn.execute("SELECT COUNT(*) FROM chunks WHERE paper_id=?",
                         (pid,)).fetchone()[0]
        is_versioned = bool(_ARXIV_FORM_RE.match(str(pid).strip())
                            and _ARXIV_FORM_RE.match(str(pid).strip()).group(2))
        return (n, is_versioned)
    return sorted(ids, key=rank, reverse=True)[0]


def _merge_categories(a, b):
    """逐轴取并集。任一侧不是 dict 就原样交给调用方处理。"""
    if not isinstance(a, dict) or not isinstance(b, dict):
        return a if a else b
    out = dict(a)
    for axis, vals in (b or {}).items():
        cur = out.get(axis)
        if isinstance(vals, list) and isinstance(cur, list):
            merged = list(cur)
            for v in vals:
                if v not in merged:
                    merged.append(v)
            out[axis] = merged
        elif axis not in out or not out[axis]:
            out[axis] = vals
    return out


def merge_meta(winner_meta: dict, loser_meta: dict) -> tuple:
    """并集合并。返回 `(新 meta, 搬过来的键列表)`。"""
    out = dict(winner_meta or {})
    carried = []
    for k, v in (loser_meta or {}).items():
        if k == "chunk_basis":
            continue                      # ⚠ 不让输家把赢家降级成 api
        if k == "categories":
            out["categories"] = _merge_categories(out.get("categories"), v)
            carried.append(k)
            continue
        if k in _MUST_CARRY:
            if not out.get(k):
                out[k] = v
                carried.append(k)
            continue
        if k not in out or out.get(k) in (None, "", [], {}):
            out[k] = v
            carried.append(k)
    return out, carried


def _load_meta(row):
    try:
        m = json.loads(row or "{}")
        return m if isinstance(m, dict) else {}
    except (TypeError, ValueError):
        return {}


# ── 统计与自检 ─────────────────────────────────────────────────────


def fingerprint(conn):
    return {
        "papers": conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0],
        "chunks": conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0],
        "embeddings": conn.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0],
        "papers_fts": conn.execute("SELECT COUNT(*) FROM papers_fts").fetchone()[0],
        "chunks_fts": fts_index_count(conn),
    }


def integrity_checks(conn):
    return {
        "orphan_embeddings": conn.execute(
            "SELECT COUNT(*) FROM embeddings e LEFT JOIN chunks c "
            "ON c.id=e.chunk_id WHERE c.id IS NULL").fetchone()[0],
        "orphan_papers_fts": conn.execute(
            "SELECT COUNT(*) FROM papers_fts f LEFT JOIN papers p "
            "ON p.id=f.paper_id WHERE p.id IS NULL").fetchone()[0],
        "orphan_chunks_fts": fts_ghost_count(conn),
    }


# ── 主流程 ─────────────────────────────────────────────────────────


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--db", default="", help="目标库（默认 <data_root>/papers.db）")
    ap.add_argument("--apply", action="store_true",
                    help="**真的合并**（默认只报告）")
    ap.add_argument("--backup", default="",
                    help="--apply 时的备份路径（必填）")
    ap.add_argument("--json", action="store_true", help="机器可读输出")
    args = ap.parse_args(argv)

    db_path = Path(args.db) if args.db else data_root() / "papers.db"
    if not db_path.exists():
        print("❌ 库不存在：%s" % db_path)
        return 2

    if args.apply and not args.backup:
        print("❌ --apply 必须配 --backup。这是一步不可逆的删行操作，"
              "没有备份就没有回头路。")
        return 2

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row

    groups = find_duplicate_groups(conn)
    before = fingerprint(conn)

    plan = []
    for base, ids in sorted(groups.items()):
        w = pick_winner(conn, ids)
        losers = [i for i in ids if i != w]
        mw = _load_meta(conn.execute("SELECT meta_json FROM papers WHERE id=?",
                                     (w,)).fetchone()[0])
        for l in losers:
            ml = _load_meta(conn.execute("SELECT meta_json FROM papers WHERE id=?",
                                         (l,)).fetchone()[0])
            _, carried = merge_meta(mw, ml)
            nchunks = conn.execute("SELECT COUNT(*) FROM chunks WHERE paper_id=?",
                                   (l,)).fetchone()[0]
            nfts = conn.execute("SELECT COUNT(*) FROM papers_fts WHERE paper_id=?",
                                (l,)).fetchone()[0]
            plan.append({"base": base, "winner": w, "loser": l,
                         "loser_chunks": nchunks, "loser_papers_fts": nfts,
                         "carry_keys": carried})

    def emit(obj):
        if args.json:
            print(json.dumps(obj, ensure_ascii=False, indent=2))

    if not args.apply:
        print("库：%s" % db_path)
        print("重复组：%d · 待删行：%d" % (len(groups), len(plan)))
        print("（dry-run：没动库。确认无误再加 --apply --backup <路径>）")
        print()
        for p in plan:
            print("  %s" % p["base"])
            print("    留 %-22s（块在此）" % p["winner"])
            print("    删 %-22s chunks=%d papers_fts=%d"
                  % (p["loser"], p["loser_chunks"], p["loser_papers_fts"]))
            if p["carry_keys"]:
                print("    ⚠ 需从输家搬过来：%s" % "、".join(p["carry_keys"]))
        if not plan:
            print("  （没有重复）")
        emit({"dry_run": True, "groups": len(groups), "plan": plan})
        return 0

    # ── 真合并 ────────────────────────────────────────────────────
    bak = Path(args.backup)
    bak.parent.mkdir(parents=True, exist_ok=True)
    # ⚠⚠ 2026-10-23（D62）：**不许**裸拷主文件 —— WAL 库上那份「备份」
    #   **可能是空壳** ⇒ ⇒ 统一走 `db.backup.safe_backup`（**唯一**那份策略）
    #   ⇒ ⇒ 备份不可用 ⇒ **不许**继续改库（没有安全网）
    from db.backup import safe_backup
    if safe_backup(db_path, bak) is None:
        return 3
    print("已备份 → %s" % bak)

    merged = 0
    for p in plan:
        conn.execute("BEGIN")
        try:
            # 1) 并集 meta（先搬，后删；顺序反了就拿不到了）
            mw = _load_meta(conn.execute("SELECT meta_json FROM papers WHERE id=?",
                                         (p["winner"],)).fetchone()[0])
            ml = _load_meta(conn.execute("SELECT meta_json FROM papers WHERE id=?",
                                         (p["loser"],)).fetchone()[0])
            merged_meta, _ = merge_meta(mw, ml)
            conn.execute("UPDATE papers SET meta_json=? WHERE id=?",
                         (json.dumps(merged_meta, ensure_ascii=False),
                          p["winner"]))
            # 2) papers_fts 的 paper_id 是 UNINDEXED 列、**不是外键** ⇒
            #    删 papers 行不会清它，**必须显式删**（零触发器，实测）
            conn.execute("DELETE FROM papers_fts WHERE paper_id=?",
                         (p["loser"],))
            # 3) chunks / chunks_fts / paper_authors 靠外键级联；
            #    实测输家这三种都是 0 行，但仍然显式删一遍，
            #    兼容外键被关掉的连接（PRAGMA 是 per-connection 的）
            for t in ("chunks", "chunks_fts", "paper_authors"):
                try:
                    conn.execute("DELETE FROM %s WHERE paper_id=?" % t,
                                 (p["loser"],))
                except sqlite3.OperationalError:
                    pass
            conn.execute("DELETE FROM papers WHERE id=?", (p["loser"],))
            conn.commit()
            merged += 1
        except Exception:
            conn.rollback()
            print("❌ %s 合并失败，已回滚" % p["base"])
            conn.close()
            return 1

    # ── 自检 ──────────────────────────────────────────────────────
    after = fingerprint(conn)
    checks = integrity_checks(conn)
    left = find_duplicate_groups(conn)
    conn.close()

    print()
    print("=== 自检 ===")
    print("已合并组数：%d" % merged)
    for k in ("chunks", "embeddings", "chunks_fts"):
        same = before[k] == after[k]
        print("  %-12s %d → %d %s" % (k, before[k], after[k],
                                       "✓ 不变" if same else "❌ 变了"))
    print("  %-12s %d → %d（应减 %d）"
          % ("papers", before["papers"], after["papers"], merged))
    print("  %-12s %d → %d（应减 %d）"
          % ("papers_fts", before["papers_fts"], after["papers_fts"], merged))
    for k, v in checks.items():
        print("  %-20s %d %s" % (k, v, "✓" if v == 0 else "❌"))
    print("  剩余重复组：%d %s" % (len(left), "✓" if not left else "❌"))

    ok = (before["chunks"] == after["chunks"]
          and before["embeddings"] == after["embeddings"]
          and before["chunks_fts"] == after["chunks_fts"]
          and not any(checks.values()) and not left)

    if args.json:
        emit({"dry_run": False, "merged": merged, "before": before,
              "after": after, "checks": checks, "remaining_groups": len(left),
              "ok": ok, "backup": str(bak)})
    print()
    print("RESULT", "OK" if ok else "MISMATCH")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())