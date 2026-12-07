"""core.snapshots — 论文库的**磁盘占用口径**（**单一来源**）。

## 为什么要有这个模块

⚠⚠ 目标原话：「**空间上要能在同样磁盘里装下更多论文**」，
以及「这库里还有什么问题（……**空间占用**……）这些欠账要看得见，**而不是藏起来**」。

⚖ 而 2026-10-23 真库实测（本机 `memory_store/`）：

    主库 papers.db                     **4.29 GB**
    同目录的历史快照合计             **≈25.4 GB**
    目录总占用                        **30 GB**

⇒ **面板上的「空间占用」那一行报的是 4.29 GB**（只量主库文件）
⇒ ⇒ **真实占用是报出来的 6.9 倍** ⇒ ⇒ 那 25.4 GB **在界面上一个字都看不到**。

⚠⚠ **病根不是「备份太大」，是「没有保留策略」**：

| 造副本的地方 | 命名 | 回收？ |
|---|---|---|
| `scripts/papers/align_fts_rowids.py` | `<db>.pre-align-<时间戳>` | ⛔ 无 |
| `scripts/papers/backfill_embeddings.py` | `<db>.pre-embed*` | ⛔ 无 |
| `scripts/papers/rebuild_meta_fts.py` | `.bak-<时间戳>-<db>` | ⛔ 无 |
| `scripts/papers/rechunk_fulltext.py` 等 6 个 | 各自不同 | ⛔ 无 |

⇒ 每跑一次迁移就多一份 **4~10 GB** ⇒ ⇒ **磁盘被吃光只是时间问题**。

⚗⇒ 本模块给三样东西：

1. **什么算快照** —— 识别口径，**仓里唯一一份**
   （与 `core/sections.py` 同类角色：那份是「什么算小节标题」的唯一来源）。
2. **这个库族在磁盘上到底占了多少** —— 活库 + 快照 + 各自的边车。
3. **保留策略** —— 留最新 N 份，其余**可回收**；**默认只报告不删**。

## 口径的边界（⚠ 引用数字时必须带这句话）

⚖ 本模块量的是**「论文库族」**：

    主库文件 + 主库的边车（-wal / -shm）+ 全部历史快照（各带自己的边车）

⛔ **不含**：`memory_store/` 下别的库（`paper_digests.db` 等）、
日志、会话、以及 `memory_store/papers/` 那个**全文语料目录**（131 MB）。
⚠ 那部分**不是**这块账要管的 ⇒ 混进来会让「快照占了多少」这个数失真。

## 三条不许

1. ⛔ **不许把快照的边车算成独立快照** —— 它们是那份快照的一部分
   ⇒ 删快照必须连边车一起删 ⇒ 不然会留下孤儿文件。
2. ⛔ **不许删主库** —— 主库永远不在快照集合里。
3. ⛔ **默认不许删**（`dry_run=True`）—— 删备份是**数据操作**、不可逆
   ⇒ 必须显式 `--apply` 才动手。
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

__all__ = [
    "SIDECAR_SUFFIXES",
    "SNAPSHOT_KEEP_DEFAULT",
    "is_snapshot_name",
    "list_snapshots",
    "library_footprint",
    "prune_snapshots",
    "apply_retention",
    "main",
]

#: SQLite 的边车后缀（WAL 模式下的 `-wal` / `-shm`）
SIDECAR_SUFFIXES = ("-wal", "-shm")

#: 保留策略：**留最新几份**。默认 2 ⇒ 任何时刻都有**一份回退网**。
SNAPSHOT_KEEP_DEFAULT = 2


# ── ① 识别口径 ────────────────────────────────────────────────────────


def is_snapshot_name(db_name: str, filename: str) -> bool:
    """这个文件名是不是「论文库的一份快照」？

    ⚖ **纯名字判定** ⇒ 不碰磁盘（面板那条路径要快）⇒ 也不依赖文件是否存在。

    ## 认得的两套命名约定（仓里**实际存在**的）

    | 约定 | 形状 | 实例 |
    |---|---|---|
    | A | `<库名>.<后缀>` | `papers.db.pre-align-20261022-104550` |
    | B | `.bak-<时间戳>-<库名>` | `.bak-20261006-194452-papers.db` |

    ## 刻意不认的

    - **主库自己**、主库的 `-wal` / `-shm` ⇒ 那是**活库**，不是快照。
    - `<库名>.tmp*` ⇒ **在途**临时文件（回填脚本用）⇒ 不是快照，
      更不是「可回收的历史」。
    - 目录里**别的**文件（`config.json` / `paper_digests.db`）⇒ 与本库无关。
    """
    if not db_name or not filename:
        return False
    if filename == db_name:
        return False
    # 主库的边车 = 活库的一部分
    if filename in {db_name + s for s in SIDECAR_SUFFIXES}:
        return False
    # 在途临时文件
    if filename.startswith(db_name + ".tmp"):
        return False
    # 约定 A：<库名>.<后缀>
    if filename.startswith(db_name + "."):
        return True
    # 约定 B：.bak-<时间戳>-<库名>
    if filename.startswith(".bak-") and filename.endswith(db_name):
        return True
    return False


# ── ② 扫描 ────────────────────────────────────────────────────────────


def _size(path: Path) -> int:
    """文件大小。**读不到就是 0**（不该让整个盘点崩掉）。"""
    try:
        return int(path.stat().st_size)
    except OSError:
        return 0


def _mtime(path: Path) -> float:
    try:
        return float(path.stat().st_mtime)
    except OSError:
        return 0.0


def _scan(db_path: Path) -> Optional[Dict[str, Any]]:
    """把库目录扫一遍：活库 / 快照（各带边车）。

    ⚖ 返 `None` = **量不到**（目录不存在）⇒ 调用方不许把它当 0。
    """
    db_path = Path(db_path)
    directory = db_path.parent
    db_name = db_path.name
    try:
        if not directory.is_dir():
            return None
        entries = [p for p in directory.iterdir() if p.is_file()]
    except OSError:
        return None

    by_name = {p.name: p for p in entries}

    snapshot_names = {n for n in by_name if is_snapshot_name(db_name, n)}

    # ⚖ 边车归并：`X-wal` / `X-shm` 且 `X` 本身也是快照 ⇒ 它是 X 的边车，
    #   **不是**独立的一份快照（否则「有几份快照」会数错、删的时候会留孤儿）。
    sidecars: Dict[str, List[str]] = {}
    roots: List[str] = []
    for name in snapshot_names:
        for suffix in SIDECAR_SUFFIXES:
            if name.endswith(suffix):
                base = name[:-len(suffix)]
                if base in snapshot_names:
                    sidecars.setdefault(base, []).append(name)
                    break
        else:
            roots.append(name)

    live_names = [db_name] + [db_name + s for s in SIDECAR_SUFFIXES]
    live_bytes = sum(_size(by_name[n]) for n in live_names if n in by_name)

    snaps: List[Dict[str, Any]] = []
    for name in roots:
        p = by_name[name]
        side = sorted(sidecars.get(name, []))
        snaps.append({
            "name": name,
            "bytes": _size(p) + sum(_size(by_name[s]) for s in side),
            "own_bytes": _size(p),
            "mtime": _mtime(p),
            "sidecars": side,
        })
    # ⚖ 排序：**新的在前**；mtime 相同用名字兜底 ⇒ 顺序**确定**（可复算）。
    snaps.sort(key=lambda s: (-float(s["mtime"]), str(s["name"])))

    return {"live_bytes": int(live_bytes), "snapshots": snaps}


# ── ③ 对外：快照清单与占用 ────────────────────────────────────────────


def list_snapshots(db_path: Path) -> Optional[List[Dict[str, Any]]]:
    """全部历史快照（**新的在前**）。量不到 ⇒ `None`。"""
    scanned = _scan(Path(db_path))
    if scanned is None:
        return None
    return scanned["snapshots"]


def library_footprint(db_path: Path,
                       keep: int = SNAPSHOT_KEEP_DEFAULT) -> Dict[str, Any]:
    """这个**库族**在磁盘上到底占了多少。

    ⚖ 返回的每个数都带口径（`scope`）⇒ 引用时不必再猜「这算的是什么」。

    ⚖⚠ `keep` 只影响 `reclaimable_*`（**按策略可回收的量**），
    **不影响** `total_bytes`（那是**实占**，与策略无关）。
    """
    scanned = _scan(Path(db_path))
    if scanned is None:
        return {
            "live_bytes": None, "snapshot_bytes": None, "total_bytes": None,
            "snapshots": None, "reclaimable_bytes": None,
            "keep": int(keep), "scope": _SCOPE,
        }

    snaps = list(scanned["snapshots"])
    snapshot_bytes = sum(int(s["bytes"]) for s in snaps)
    # ⚖ 可回收 = 超出保留份数的那些（**新的在前** ⇒ 砍掉最老的）
    over = snaps[int(keep):] if keep >= 0 else []
    for s in snaps:
        s["reclaimable"] = s in over
    reclaimable = sum(int(s["bytes"]) for s in over)

    live_bytes = int(scanned["live_bytes"])
    return {
        "live_bytes": live_bytes,
        "snapshot_bytes": int(snapshot_bytes),
        "total_bytes": int(live_bytes + snapshot_bytes),
        "snapshots": snaps,
        "reclaimable_bytes": int(reclaimable),
        "keep": int(keep),
        "scope": _SCOPE,
    }


#: 口径说明（面板与 CLI 都原样带着它 ⇒ 引用数字的人不用回头猜）
_SCOPE = ("论文库族 = 主库文件 + 它的边车(-wal/-shm) + 全部历史快照"
          "（各带自己的边车）；不含 memory_store/ 下别的库、日志与会话、"
          "以及 memory_store/papers/ 那个全文语料目录")


# ── ④ 保留策略 ────────────────────────────────────────────────────────


def prune_snapshots(db_path: Path,
                    keep: int = SNAPSHOT_KEEP_DEFAULT,
                    dry_run: bool = True) -> Dict[str, Any]:
    """按保留策略清旧快照 —— **默认只报告不删**。

    ⚠⚠ **删备份是不可逆的数据操作** ⇒ 默认 `dry_run=True`
    ⇒ 真要删必须显式 `dry_run=False`（CLI 上是 `--apply`）。

    ⚖ 三条硬规矩：
      ① **永远至少留一份**（`keep < 1` ⇒ 报错）—— 回退网不许被清空；
      ② **主库不在快照集合里** ⇒ 主库不可能被删；
      ③ 删一份快照 ⇒ **连它的边车一起删**（不留孤儿）。

    ⚖ 删不掉的（权限/占用）**不抛异常** ⇒ 记进 `errors` ⇒ 报告里看得见。
    """
    keep = int(keep)
    if keep < 1:
        raise ValueError("保留份数至少为 1 —— 回退网不许被清空（keep=%d）" % keep)

    scanned = _scan(Path(db_path))
    if scanned is None:
        return {"dry_run": bool(dry_run), "keep": keep, "deleted": [],
                "deleted_bytes": 0, "reclaimable_bytes": 0,
                "errors": [], "scope": _SCOPE}

    snaps = list(scanned["snapshots"])
    over = snaps[keep:]
    reclaimable = sum(int(s["bytes"]) for s in over)

    deleted: List[str] = []
    deleted_bytes = 0
    errors: List[str] = []
    if not dry_run:
        for s in over:
            targets = [Path(db_path).parent / str(s["name"])]
            targets += [Path(db_path).parent / str(sc) for sc in s.get("sidecars", [])]
            for t in targets:
                try:
                    if t.exists():
                        size = _size(t)
                        t.unlink()
                        deleted_bytes += size
                        if t.name == str(s["name"]):
                            deleted.append(str(s["name"]))
                except OSError as e:
                    errors.append("删不掉 %s：%s" % (t.name, type(e).__name__))

    return {
        "dry_run": bool(dry_run),
        "keep": keep,
        "deleted": deleted,
        "deleted_bytes": int(deleted_bytes),
        "reclaimable_bytes": int(reclaimable),
        "errors": errors,
        "scope": _SCOPE,
    }


# ── ⑤ 迁移成功后清旧快照（两个造快照的脚本共用**这一份**）────────────


def apply_retention(db_path: Path,
                    keep: int = SNAPSHOT_KEEP_DEFAULT,
                    enabled: bool = True) -> Dict[str, Any]:
    """迁移**成功后**按保留策略清旧快照 ⇒ 别让快照把磁盘攒没。

    ⚖⚠ 为什么要有这一步（2026-10-23 真库实测）：
      本机同目录堆了 **11 份历史快照 = 26.00 GiB**（活库 4.29 GiB）
      ⇒ 每跑一次这样的迁移就多一份 4~10 GB ⇒ ⇒ 磁盘是被**攒**没的。

    ⚖ 三条不许：
      ① **只在成功之后调**（失败时那份新快照仍是回退网）；
      ② **至少留一份**（`keep < 1` ⇒ `prune_snapshots` 会报错 ⇒ 这里吞掉并说明）；
      ③ **清不掉不算迁移失败**（空间是次要的，数据迁移已经成功了）。

    ⚖⚠ **仓里唯一一份实现** —— `scripts/papers/align_fts_rowids.py` 与
      `scripts/papers/rebuild_meta_fts.py` 都调它 ⇒ ⇒ 两处不会分家
      （抄一份必然漂 —— 本仓记过不止一次「同一个概念散在两处」）。
    """
    if not enabled:
        return {"skipped": True}
    try:
        rep = prune_snapshots(Path(db_path), keep=keep, dry_run=False)
    except Exception as e:  # ⚖ 清不掉不算迁移失败
        print("   ⚠ 保留策略没跑成（%s）—— 迁移本身已完成" % type(e).__name__)
        return {"error": type(e).__name__}
    if rep["deleted"]:
        print("   ♻️ 保留策略：清掉 %d 份旧快照，回收 %.2f GiB（保留最新 %d 份）"
              % (len(rep["deleted"]),
                 rep["deleted_bytes"] / float(2 ** 30), rep["keep"]))
    for e in rep["errors"]:
        print("     ⚠ %s" % e)
    return rep


# ── ⑥ CLI（补救命令必须真存在）────────────────────────────────────────


def main(argv: Optional[List[str]] = None) -> int:
    """`python3 -m core.snapshots [--db PATH] [--keep N] [--apply]`

    ⚖ **默认只报告**；`--apply` 才真删。
    ⚖ 退出码：**0 = 没有可回收的**；**1 = 有可回收的但没删**（提醒）；
    **2 = 参数错**。
    """
    ap = argparse.ArgumentParser(
        prog="python3 -m core.snapshots",
        description="论文库历史快照的占用盘点与保留策略（默认只报告，不删）")
    ap.add_argument("--db", default="memory_store/papers.db",
                    help="论文库路径（默认 memory_store/papers.db）")
    ap.add_argument("--keep", type=int, default=SNAPSHOT_KEEP_DEFAULT,
                    help="保留最新几份快照（默认 %d）" % SNAPSHOT_KEEP_DEFAULT)
    ap.add_argument("--apply", action="store_true",
                    help="真删（默认只报告）")
    args = ap.parse_args(argv)

    if args.keep < 1:
        print("保留份数至少为 1 —— 回退网不许被清空", file=sys.stderr)
        return 2

    db = Path(args.db)
    fp = library_footprint(db, keep=args.keep)
    if fp["total_bytes"] is None:
        print("量不到：%s 的父目录不存在" % db, file=sys.stderr)
        return 2

    def gb(n: Optional[int]) -> str:
        return "?" if n is None else "%.2f GB" % (int(n) / float(2 ** 30))

    print("论文库族占用（%s）" % db)
    print("  活库（主库 + 边车）      %s" % gb(fp["live_bytes"]))
    print("  历史快照 %d 份           %s" % (len(fp["snapshots"] or []),
                                            gb(fp["snapshot_bytes"])))
    print("  合计                     %s" % gb(fp["total_bytes"]))
    print("  按保留 %d 份可回收        %s" % (args.keep, gb(fp["reclaimable_bytes"])))
    for s in (fp["snapshots"] or []):
        mark = "可回收" if s.get("reclaimable") else "保留"
        print("    [%s] %-46s %s" % (mark, s["name"], gb(s["bytes"])))

    if not args.apply:
        if fp["reclaimable_bytes"]:
            print("\n（只报告模式。要真删请加 --apply）")
            return 1
        print("\n没有可回收的快照。")
        return 0

    rep = prune_snapshots(db, keep=args.keep, dry_run=False)
    print("\n已删 %d 份，回收 %s" % (len(rep["deleted"]), gb(rep["deleted_bytes"])))
    for e in rep["errors"]:
        print("  ⚠ %s" % e)
    return 0 if not rep["errors"] else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
