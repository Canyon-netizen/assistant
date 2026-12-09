#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""重建论文库的「标题/摘要」全文索引（`papers_fts`）。

## 为什么需要单独一个命令

`papers_fts` 存的是**标题 + 摘要**。在这张表加进来之前建的库没有它，
检索会**静默降级**成「只查正文」—— 功能看着正常，结果却明显更差
（真库实测：查 `attention mechanism`，库里那篇《Attention Is All You Need》
不进 top5，因为标题根本没进过索引）。

`PaperRetriever.index_status()["meta_fts"]` 会如实报出这张表的状态。

## 为什么是显式命令而不是「启动时自动补」

重建是**会改写索引的动作**，不该在每次启动时偷偷做。
而且它是幂等的、只花毫秒级，跑一次就够。

用法::

    python3 -m scripts.papers.rebuild_meta_fts                # 走默认库路径
    python3 -m scripts.papers.rebuild_meta_fts --db <路径>     # 指定库
    python3 -m scripts.papers.rebuild_meta_fts --no-backup    # 明确不要备份（不建议）

## ⚠⚠ 为什么现在默认先备份

`rebuild_papers_fts()` 的实现是 `DELETE FROM papers_fts` + 重新插入。
**中途失败就留下一个空的或半截的索引**，而检索在
`papers_fts` 查不到时会**静默退化成「只查正文」** ——
功能看着正常，结果明显更差，且**界面上没有任何地方提示**。

本项目的另一条约定也在这：真库基线常量不静改、入库前要备份
（并发会话 2026-10-06 写 CCF 论文前就留了
`.runtime/_mutbak/papers.db.bak-before-ccf`）。
⇒ 重建索引虽然「只改索引表」，它同样是**改生产库**的动作。

备份放在 `db 同目录 / .bak-<时间戳>-<原名>`。
"""
from __future__ import annotations

import argparse
import shutil
import sqlite3
import sys
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from db.indexer.paper_schema import (init_db, papers_fts_is_stale,  # noqa: E402
                                     rebuild_papers_fts)


def backup_db(db: Path) -> Optional[Path]:
    """备份到 `db 同目录`，返回备份路径；**不可用 ⇒ 返回 `None`**。

    ⚖⚠ 2026-10-23（D62）：这里原来用 `shutil.copy2` 拷主文件
      ⇒ ⇒ **WAL 库上那份「备份」不含未 checkpoint 的提交 ⇒ 可能是空壳**
      ⇒ ⇒ 而重建是 **DELETE + 插入** ⇒ 中途失败时**全靠这份备份回退**
      ⇒ ⇒ 空壳备份 = **退不回去** ⇒ ⇒ 换成 `db.backup.safe_backup`
      （SQLite 备份 API 的一致快照 + 与源库比行数 + `integrity_check`）。

    ⚖⚠ 顺带更正一条**过时**的理由：docstring 原写「用 `shutil.copy2`
      而不是 `VACUUM INTO`，因为后者要求目标库不存在，且本仓要求**只读**
      方式打开真库」⇒ ⇒ **那条顾虑已经被 `db.backup` 解决了**
      （它同样只读地接源库 ⇒ 用的是 SQLite 的在线备份 API）。
    """
    stamp = "%Y%m%d-%H%M%S"
    from datetime import datetime
    dst = db.with_name(".bak-%s-%s" % (datetime.now().strftime(stamp),
                                      db.name))
    from db.backup import safe_backup
    if safe_backup(db, dst) is None:
        return None
    return dst


def default_db_path() -> Path:
    """默认库路径 —— 与 `indexer.search.PaperRetriever` 用的同一个解析器。

    ⚠ 刻意复用而不是自己拼路径：本项目有**两套**库路径解析
    （`library.db_path()` 认 `PAPERS_DB`，`chat._papers_db_path()` 认
    `ASSISTANT_DATA_DIR`），各写一份必然漂到某个环境里去。
    """
    from indexer.search import PaperRetriever
    return Path(PaperRetriever().db_path)


def _apply_retention(db: Path, keep: int = 2, enabled: bool = True) -> dict:
    """重建**成功后**按保留策略清旧快照 ⇒ 别让快照把磁盘攒没。

    ⚖⚠ 实现住在 `core/snapshots.py::apply_retention`（**仓里唯一一份**）
    —— `scripts/papers/align_fts_rowids.py` 用的是**同一个**函数 ⇒ 两处不会分家。

    ⚖ 只在**成功之后**调 ⇒ 失败时那份新快照仍是回退网（失败分支已打过回滚命令）。
    """
    from core.snapshots import apply_retention
    return apply_retention(db, keep=keep, enabled=enabled)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="重建标题/摘要全文索引 papers_fts")
    ap.add_argument("--db", default=None, help="数据库路径（默认走生产解析器）")
    ap.add_argument("--no-backup", action="store_true",
                    help="跳过备份（重建中途失败会留下空索引，不建议）")
    ap.add_argument("--keep-snapshots", type=int, default=2,
                    help="重建成功后保留**几份**历史快照（默认 2 ⇒ 任何时刻都有回退网）")
    ap.add_argument("--no-prune-snapshots", action="store_true",
                    help="重建成功后**不清**旧快照（默认会按保留策略清）")
    args = ap.parse_args(argv)

    db = Path(args.db) if args.db else default_db_path()
    if not db.exists():
        print("✗ 找不到库：%s" % db)
        return 1

    # ⚠ 备份放在**打开连接之前** —— 万一 init_db 或重建抛异常，
    #   我们已经有一份完好的副本可以回滚。
    bak = None
    if not args.no_backup:
        bak = backup_db(db)
        if bak is None:
            # ⚠⚠ 备份不可用 ⇒ **不许**继续重建（没有安全网）
            print("✗ 备份不可用 ⇒ 中止（重建是 DELETE + 插入，没有回退点不敢动）",
                  file=sys.stderr)
            return 3
        print("已备份：%s" % bak)

    conn = sqlite3.connect(str(db))
    try:
        init_db(conn)                      # 老库补表（IF NOT EXISTS）
        was_stale = papers_fts_is_stale(conn)
        n = rebuild_papers_fts(conn)
        print("✓ %s" % db)
        print("  重建前：%s" % (
            "缺建 / 行数对不上 / 摘要篇数对不上" if was_stale
            else "行数与摘要篇数都对得上（**未做内容哈希**，"
                 "标题被就地改写这类查不出来）"))
        print("  papers_fts：%d 行" % n)
        print("  重建后 stale? %s" % papers_fts_is_stale(conn))
        if bak:
            # ⚠⚠ 回滚命令**不许**再写 `cp 备份 库` —— 那条**退不回去**
            #   （旧 `-wal` 会被重放到新主库上 ⇒ 数据还是坏的）
            print("  回滚：python3 -m db.backup --restore %s %s" % (bak, db))
        # ── 保留策略：别让快照把磁盘攒没（2026-10-23）────────────
        # ⚖ 本脚本的备份落在**库同目录**（`.bak-<时间戳>-<库名>`）
        #   ⇒ 而仓里没有别的回收机制 ⇒ 每跑一次就多一份整库副本。
        # ⚖ 真库实测（2026-10-23）：同目录堆了 **11 份快照 = 26.00 GiB**
        #   （活库 4.29 GiB ⇒ 快照是它的 6.1 倍）⇒ ⇒ 磁盘是被**攒**没的。
        # ⚖ 只在**成功之后**清 ⇒ 失败时那份新快照仍是回退网（上面已打过回滚命令）。
        _apply_retention(db, keep=args.keep_snapshots,
                         enabled=not args.no_prune_snapshots)
        return 0
    except Exception as e:
        # ⚠⚠ 失败时**必须说清备份在哪** —— 重建是 DELETE + 插入，
        #   中途失败会留下空索引，而检索会静默退化成「只查正文」。
        print("✗ 重建失败：%s: %s" % (type(e).__name__, e), file=sys.stderr)
        if bak:
            print("  库可能已处于半重建状态，备份在：%s" % bak, file=sys.stderr)
            # ⚠⚠ 回滚命令**不许**再写 `cp 备份 库` —— 那条**退不回去**
            #   （旧 `-wal` 会被重放到新主库上 ⇒ 数据还是坏的）
            print("  回滚：python3 -m db.backup --restore %s %s" % (bak, db),
                  file=sys.stderr)
        return 1
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
