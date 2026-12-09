#!/usr/bin/env python3
"""scripts/papers/dedupe_versions.py —— 同一篇 arXiv 论文的多个版本只留最新的（默认 dry-run）。

为什么需要它（2026-10-05 实测）
-------------------------------
真库 834 篇 → 去掉版本号后只有 **786 个不同论文**：

    44 个论文有多份版本（v1/v2/v3 各存一份）
    重复占用 3038 块 = 全库 5.8% 的块

对用户的后果不是「浪费磁盘」，而是**检索结果里同一篇出现两三遍**
（`2607.18597v1` / `v2` / `v3` 标题一模一样，各自有独立的块），
而「这三条是同一篇论文」这件事**界面上没有任何地方说**。
⇒ 与产品原则「显式标注降级 / 不把人指到不存在的东西」一致，
  这里要么去重，要么标注；用户选了**去重**。

⚠ **`rebuild_sections.py` 不会去重** —— 重建只重切小节，不碰 `papers` 表。
  两件事必须分开跑。

⚠ **磁盘上的 `.txt`/`.md` 一律不动**。它们是源数据，删论文是删索引派生物。
  副作用要说明白：下次若从磁盘重新导入，被去掉的旧版本会**再回来** ——
  所以去重之后正确的做法是**别再全量重导**，要增量导。

安全设计（与 `rechunk_sections.py` / `rebuild_sections.py` 同范式）
-----------------------------------------------------------------
1. **默认 dry-run**，必须显式 `--apply`
2. **`--apply` 必须配 `--backup`**；备份已存在就拒绝覆盖
3. dry-run 与 apply **都先打印**将被删的篇数 / 块数 / 版本对照表
4. 写完立刻自检：`chunks` / `chunks_fts` 数量一致、FTS 无孤儿、
   **库内不再有同论文多版本**
5. 备份是整库文件拷贝

用法
----
    python3 scripts/papers/dedupe_versions.py
    python3 scripts/papers/dedupe_versions.py --apply --backup .cache/probe/papers.bak.db
"""
from __future__ import annotations

import argparse
import hashlib
import re
import shutil
import sqlite3
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Tuple

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

# ⚠⚠ 2026-10-20：`chunks_fts` 有两种**形状**（普通 / external content）。
#   「FTS 有几条」要问索引自己的账本（`chunks_fts_docsize`），
#   删索引要走形状感知的助手（external 下按 paper_id 删慢 80×）。
from db.fts_shape import (  # noqa: E402
    fts_delete_paper, fts_index_count)

#: 尾部的版本号。arXiv 的 id 形如 `2607.18597v2`。
#: ⚠ 只吃**尾部**的 `v<数字>`：`10.1101/2025.11.14.688412v3` 去版本后是
#:   `10.1101/2025.11.14.688412`，而中间那串日期里的 `2025.11.14` 不受影响。
_VERSION_RE = re.compile(r"v(\d+)$")


def base_id(pid: str) -> str:
    return _VERSION_RE.sub("", str(pid or ""))


def version_of(pid: str) -> int:
    m = _VERSION_RE.search(str(pid or ""))
    return int(m.group(1)) if m else 0


def _行数(db_path: Path) -> tuple:
    """`(papers, chunks)` 的行数 —— **数据层**的「变没变」。

    ⚖⚠ 为什么不用 md5（2026-10-23 · D62）：
      WAL 模式下数据改动**先落在 `-wal` 里** ⇒ 主库文件的字节**可能没变**
      ⇒ ⇒ 「md5 变了」那种输出会在真改了数据时显示「没变」⇒ ⇒ 那是**撒谎**。
      ⇒ ⇒ 行数是**数据层**的量 ⇒ 不吃 WAL 那套 ⇒ 说真话。
    """
    c = sqlite3.connect("file:%s?mode=ro" % db_path, uri=True)
    try:
        return tuple(int(c.execute("SELECT COUNT(*) FROM %s" % t).fetchone()[0])
                     for t in ("papers", "chunks"))
    finally:
        c.close()


def md5(p: Path) -> str:
    h = hashlib.md5(usedforsecurity=False)
    with p.open("rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def find_groups(conn: sqlite3.Connection) -> Dict[str, List[Tuple[str, int, int]]]:
    """{base_id: [(pid, version, 块数), ...]}，只含有多版本的。"""
    rows = conn.execute(
        "SELECT p.id, (SELECT COUNT(*) FROM chunks c WHERE c.paper_id = p.id) "
        "FROM papers p ORDER BY p.id").fetchall()
    g: Dict[str, List[Tuple[str, int, int]]] = defaultdict(list)
    for pid, n in rows:
        g[base_id(pid)].append((pid, version_of(pid), n))
    return {b: v for b, v in g.items() if len(v) > 1}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--db", default=None, help="论文库路径（默认真实库）")
    ap.add_argument("--apply", action="store_true", help="真的删除（默认只预演）")
    ap.add_argument("--backup", default=None, help="删除前的整库备份路径")
    ap.add_argument("--dry-run-sample", type=int, default=12,
                    help="dry-run 打印几组明细")
    args = ap.parse_args()

    from core.paths import resource_root
    db_path = (Path(args.db) if args.db
               else resource_root() / "memory_store" / "papers.db")
    if not db_path.exists():
        print("✗ 找不到库：%s" % db_path, file=sys.stderr)
        return 3

    t0 = time.time()
    # ⚠⚠ 2026-10-23（D62）：**原来这里记的是主库文件的 md5** ——
    #   ⇒ ⇒ WAL 模式下数据改动**先落在 `-wal` 里** ⇒ ⇒ 主库字节**可能没变**
    #   ⇒ ⇒ 「md5 变了」这种输出**会在真改了数据时显示「没变」** ⇒ ⇒ 那是**撒谎**
    #   ⇒ ⇒ 改成**行数**（数据层 ⇒ 不吃 WAL 那套 ⇒ 说真话）
    before_rows = _行数(db_path)
    print("库 %s（%d 字节）\n  papers/chunks 行数 %d/%d"
          % (db_path, db_path.stat().st_size, before_rows[0], before_rows[1]))

    ro = sqlite3.connect("file:%s?mode=ro" % db_path.resolve().as_uri()
                         .replace("file://", ""), uri=True)
    ro.execute("PRAGMA query_only=ON")
    n_papers = ro.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
    n_chunks = ro.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    n_fts = fts_index_count(ro)
    groups = find_groups(ro)
    ro.close()

    # 决定每组留谁：**版本号最大**的。相同版本号不可能出现（id 唯一）。
    drop: List[str] = []
    keep: Dict[str, str] = {}
    for b, v in sorted(groups.items(), key=lambda kv: -sum(x[2] for x in kv[1])):
        winner = max(v, key=lambda x: x[1])
        keep[b] = winner[0]
        drop.extend(pid for pid, _ver, _n in v if pid != winner[0])

    drop_blocks = 0
    print("  重建前：论文 %d · 块 %d · FTS %d" % (n_papers, n_chunks, n_fts))
    print("  去版本号后 %d 个不同论文 · %d 个有多份版本"
          % (n_papers - len(groups), len(groups)))
    print("\n  将删除 %d 篇、保留 %d 篇（每组留版本号最大的）"
          % (len(drop), len(keep)))

    print("\n  %-20s %s" % ("base", "各版本（块数）· 留哪个"))
    for b, v in sorted(groups.items(), key=lambda kv: -sum(x[2] for x in kv[1])) \
            [:args.dry_run_sample]:
        parts = []
        for pid, ver, n in sorted(v, key=lambda x: x[1]):
            mark = "←留" if pid == keep[b] else "删"
            parts.append("%s:%d%s" % (pid.replace(b, ""), n, mark))
        print("  %-20s %s" % (b, " ".join(parts)))
    if len(groups) > args.dry_run_sample:
        print("  …（另有 %d 组）" % (len(groups) - args.dry_run_sample))

    conn = sqlite3.connect(str(db_path))
    for i in range(0, len(drop), 400):
        part = drop[i:i + 400]
        qs = ",".join("?" * len(part))
        drop_blocks += conn.execute(
            "SELECT COUNT(*) FROM chunks WHERE paper_id IN (%s)" % qs, part
        ).fetchone()[0]
    print("\n  将删除 %d 块（%.1f%% of chunks）"
          % (drop_blocks, 100.0 * drop_blocks / max(n_chunks, 1)))

    if not args.apply:
        conn.close()
        print("\n  这是 dry-run（全程只读，md5 不会变）。加 --apply 才真的删除：")
        print("    python3 scripts/papers/dedupe_versions.py --apply --backup <备份.db>")
        print("  ⚠ 磁盘上的 .txt/.md 一律不动（它们是源数据）。")
        print("  ⚠ 副作用：之后若从磁盘**全量重导**，被去掉的旧版本会再回来。")
        print("  耗时 %.0f s" % (time.time() - t0))
        return 0

    if not args.backup:
        conn.close()
        print("✗ 拒绝执行：--apply 必须配 --backup <路径>。", file=sys.stderr)
        return 3
    bk = Path(args.backup)
    if bk.exists():
        conn.close()
        print("✗ 拒绝执行：备份路径已存在，不覆盖 —— %s" % bk, file=sys.stderr)
        return 3
    bk.parent.mkdir(parents=True, exist_ok=True)
    # ⚠⚠ 2026-10-23（D62）：**不许**裸拷主文件 —— WAL 库上那份「备份」
    #   **可能是空壳** ⇒ ⇒ 统一走 `db.backup.safe_backup`（**唯一**那份策略）
    #   ⇒ ⇒ 备份不可用 ⇒ **不许**继续改库（没有安全网）
    from db.backup import safe_backup
    if safe_backup(db_path, bk) is None:
        conn.close()
        return 3
    print("\n  已备份 → %s" % bk)
    # ⚠⚠⚠ **原来那条 `md5(备份) != md5(源)` 的守卫被撤掉了** ——
    #   它比的是**主库文件** ⇒ ⇒ WAL 库上「备份少了 WAL 里的提交」它**照样通过**
    #   ⇒ ⇒ **虚假的安全感比没有守卫更坏**
    #   ⇒ ⇒ 换成 `safe_backup` 里的**真**自证：
    #      **与源库比行数**（少一行就判不可信）+ `integrity_check`

    conn.execute("PRAGMA foreign_keys=ON")
    for i in range(0, len(drop), 400):
        part = drop[i:i + 400]
        qs = ",".join("?" * len(part))
        # ⚠ 顺序要紧：embeddings 引用 chunks.id 且 ON DELETE CASCADE，
        #   FTS5 虚表**没有**外键级联，必须显式删。
        #   ⚠⚠ 2026-10-20：external content 形状下正文存在 `chunks` 里
        #   ⇒ 必须**先删索引、再删内容**（反序 ⇒ malformed），
        #   且按 paper_id 删要逐行回内容表取值（慢 80×）⇒ 走形状感知的助手。
        conn.execute("DELETE FROM embeddings WHERE chunk_id IN "
                     "(SELECT id FROM chunks WHERE paper_id IN (%s))" % qs, part)
        for pid in part:
            fts_delete_paper(conn, pid)
        conn.execute("DELETE FROM chunks WHERE paper_id IN (%s)" % qs, part)
        for tbl in ("paper_authors", "papers_fts"):
            conn.execute("DELETE FROM %s WHERE paper_id IN (%s)" % (tbl, qs), part)
        conn.execute("DELETE FROM papers WHERE id IN (%s)" % qs, part)
        conn.commit()
        print("    …已删 %d/%d 篇" % (min(i + 400, len(drop)), len(drop)), flush=True)

    after_p = conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
    after_c = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    after_f = fts_index_count(conn)
    left = find_groups(conn)
    conn.close()

    print("\n  去重后：论文 %d · 块 %d · FTS %d" % (after_p, after_c, after_f))
    print("  自检：")
    ok = True
    for label, cond, detail in (
        ("块数正好少了 drop_blocks", after_c == n_chunks - drop_blocks,
         "%d → %d（应减 %d）" % (n_chunks, after_c, drop_blocks)),
        ("chunks 与 FTS 数量一致", after_c == after_f,
         "%d vs %d" % (after_c, after_f)),
        ("论文数正好少了 len(drop)", after_p == n_papers - len(drop),
         "%d → %d" % (n_papers, after_p)),
        ("库里不再有同论文多版本", not left,
         "还剩 %d 组" % len(left)),
    ):
        print("    [%s] %s（%s）" % ("✓" if cond else "✗", label, detail))
        ok = ok and cond
    after_rows = _行数(db_path)
    print("    papers/chunks 行数 %d/%d → %d/%d"
          % (before_rows[0], before_rows[1], after_rows[0], after_rows[1]))
    # ⚠⚠ 回滚命令**不许**再写 `cp 备份 库` —— 那条**退不回去**
    #   （旧 `-wal` 会被重放到新主库上 ⇒ 数据还是坏的）
    print("\n  耗时 %.0f s · 出问题就整体回退：python3 -m db.backup --restore %s %s"
          % (time.time() - t0, bk, db_path))
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
