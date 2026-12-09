# -*- coding: utf-8 -*-
"""把 `chunks_fts` 重建为「**rowid == chunk_id**」，并可选换成 **external content**。

## 为什么需要这个脚本（2026-10-20 实测，真库 6.09 GiB / 1,091,555 块）

⚠ `chunks_fts` 的 `chunk_id` 是 **UNINDEXED** 列 ⇒ `AND chunk_id IN (...)`
只能当过滤器，**过滤不掉任何 posting** ⇒ **每条候选都要全扫一遍 2.1 GB 的索引**。

真库实测（96 个候选，`.runtime/probe_fts_rowid.py`）：

| 口径 | 耗时 |
|---|---:|
| `AND chunk_id IN (96)`（慢路） | 0.392 s |
| 逐条 `AND chunk_id=?` × 96 | 47.007 s |
| `AND rowid IN (96)`（对齐后） | **0.020 s** |

⇒ **批量 19.5×、逐条 2330×**；检索整程实测 1.452 s / 3.572 s
⇒ 精确判定那一腿占 27% / 11%。
⚖⚠ 更关键的是**增长形状**：慢路的成本**随索引线性增长**
⇒ 对「同样磁盘装下更多论文」这个目标，它就是增长瓶颈；
对齐后变成**索引查找** ⇒ 库再大 10 倍也不涨。

⚖⚠ **为什么必须「重建」而不能只改写入路径**：
写入路径改完只保证**新**写入的块对齐；存量 109 万块仍不对齐
⇒ 快路在它们身上会取回**别的块** ⇒ 「精确命中」标签挂错
⇒ **比慢 20 倍严重得多**（慢只是慢，错是骗人）。

## ⚖ `--external-content`：顺手把「正文副本」也去掉（2026-10-20 实测）

普通 FTS5 表**自己存一份正文**（真库 `chunks_fts_content` = **1,473.7 MiB**），
而那份正文与 `chunks.text` **几乎逐块相同**（1,181.5 B/块 vs 1,182.4 B/块）
⇒ **纯副本**。

`content='chunks', content_rowid='id'` ⇒ FTS **不存正文** ⇒
真实切片（30,000 块）实测**省 40.8%**、折算全库 **≈ 1,474 MiB = 24%**，
且 MATCH 命中集合**逐条一致**、查询延迟**无差异**。

⚠⚠ **换形状要付的三笔钱**（脚本与产品都按这个口径）：
① **索引按分段文本建、内容表给原文** ⇒ `highlight()` 偏移对不上
   ⇒ 命中词改走「逐短语探针」（`app/backend/library.py`）。
② **删 `chunks` 必须先删索引** ⇒ 反序留下**索引残骸**（命中数虚高）。
③ **`chunk_id` 列没有了** ⇒ 取 chunk_id 走 rowid ⇒ **必须对齐**。

## ⚖ `--vacuum`：再把「页利用率」那部分要回来（2026-10-20 实测）

`embeddings` 表 2,509 MiB 里，向量本体只有 **1,879 MiB** ⇒ **630 MiB（25%）**
是「8 KiB 页装不下 4 条 2 KiB 记录」造成的页浪费。

| page_size | 库大小 | 相对基线 | 检索延迟（6 条查询，7 次中位数） |
|---|---:|---:|---|
| 8192（现状） | 6,547,791,872 B | 基线 | 基线 |
| **16384** | 5,989,515,264 B | **-8.5%** | **±3%（无损）** |
| 32768 | 5,762,940,928 B | -12.0% | ⚠ **+3~20%**（neural 33.3 → 40.0 ms） |

⇒ **默认建议 16384**：省 8.5% 而延迟无损；32768 多省 3.5% 但要付延迟。

## 这个脚本做什么

1. 读出 `chunks_fts` 现有的全部行（`chunk_id`, `text`, `paper_id`）—— ⚠ 读的是
   **已分段的文本**（`cjk_segment` 的结果），**不重新分词**
   （重跑 `cjk_segment` 全库要 316 s；读现成的只要 ~6 s）。
   ⚠⚠ 旧表**已经是 external content** 时例外：它的 `text` 列是**内容表里的原文**
   ⇒ 要拿到「索引里那份分段文本」只能重新分段（慢但正确）⇒ 会明确告知。
2. 建一张**目标 schema** 的新表（普通 / external content），行按 `rowid = chunk_id` 写进去。
3. **逐条校验**：行数、chunk_id 集合、抽样查询的命中集合
   —— 任一项不符 ⇒ **不动原表**、退出码非 0。
   ⚠ external content 形状下**不比较文本指纹**（新表不存正文 ⇒ 两边读到的
   文本一个是分段副本、一个是原文 ⇒ 本来就不可比）⇒ 那一层由**命中集合**兜。
4. 通过后在一个事务里 `DROP` 旧表 + `RENAME` 新表。
5. 写 `PRAGMA user_version`：普通对齐 = **1**；external content = **2**。
   （`indexer/search.py` 的快路门控是 `>= 1` ⇒ 2 也满足。）
6. `--vacuum` ⇒ 迁移后 `PRAGMA page_size=16384; VACUUM;`（把页浪费要回来）。

## 用法

```bash
# ① 先看会动什么（只读，不改任何东西）
python3 scripts/papers/align_fts_rowids.py --db memory_store/papers.db --dry-run

# ② 真做（默认先备份到 <db>.pre-align-<时间戳>）
python3 scripts/papers/align_fts_rowids.py --db memory_store/papers.db

# ③ 第八轮推荐的一次性维护窗口（对齐 + 去副本 + 回收页浪费）
python3 scripts/papers/align_fts_rowids.py --db memory_store/papers.db \
    --external-content --vacuum

# ④ 跳过备份（磁盘紧张时；⚠ 自己确保有别的备份）
python3 scripts/papers/align_fts_rowids.py --db memory_store/papers.db --no-backup
```

## ⚠⚠ 跑之前必须知道的三件事

1. **先停掉正在用这个库的后端**（`app/backend/server.py` 那个进程）：
   重建期间会拿写锁 ⇒ 别的连接要么 BUSY 报错、要么读到中间态。
2. **磁盘要空出约 2 GB**（新旧两张 FTS 同时存在）；带 `--vacuum` 时
   VACUUM 还要一份**整库**的临时空间（真库 ≈ 6.2 GB）。
3. **重建要 ~1~2 分钟**（真库实测：读 6 s + 写入 ~70 s + 校验 ~10 s）；
   带 `--vacuum` 再加 ~20 s（真库实测 VACUUM 本身 11~18 s）。

## 回退

脚本默认把原库复制一份到 `<db>.pre-align-<时间戳>` ⇒ 改回去只要把那份拷回来
（并把 `PRAGMA user_version` 改回 0）。
"""
from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import sqlite3
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

#: ⚠⚖⚠ 2026-10-20：备份走 `db.backup`（一致快照 + 与源库比对的自检）。
#: ⚖⚖ 原来这里是「拷主文件 + 拷 `-wal` + 拷 `-shm`」（三个文件、非原子）
#: ⇒ ① 源库在 WAL 模式下**主文件落后** ⇒ 三个文件拷到一半会**对不上**；
#:    ② **从不自检** ⇒ 备份坏了要等到真要回退时才发现。
#: ⚖ 详见 `db/backup.py` 的模块 docstring。
from db.backup import make_verified_backup  # noqa: E402

#: 产品读的那个标记（`indexer/search.py::_FTS_ALIGNED_VERSION`）。
#: ⚖ 两边必须一致 ⇒ 判据 `tests/indexer/test_fts_rowid_alignment.py` 钉住。
ALIGNED_VERSION = 1

#: ⚠ external content 形状的迁移版本号（写进 `PRAGMA user_version`）。
#: ⚖ 必须与 `db.fts_shape.EXTERNAL_CONTENT_VERSION` 一致
#: ⇒ 判据 `tests/indexer/test_fts_external_content.py` 钉住。
EXTERNAL_VERSION = 2

#: VACUUM 用的页大小（实测：省 8.5% 而检索延迟 ±3% 无损；32768 要付 3~20% 延迟）。
VACUUM_PAGE_SIZE = 16384

#: external content 形状的 DDL（正文存在 `chunks` 里，FTS 不再存第二份）。
#: ⚠ `content='chunks'` 里的表名**不能**跟着新表改名 ⇒ 换表时它仍然是 `chunks`。
EXTERNAL_DDL = (
    "CREATE VIRTUAL TABLE chunks_fts USING fts5("
    "text, chunk_id UNINDEXED, paper_id UNINDEXED, content='chunks', "
    "content_rowid='id', tokenize = 'unicode61')")

#: `chunks` 表要补的**虚拟生成列**（external content 要求 FTS 的每一列
#: 都能在内容表里按名字找到 ⇒ `chunks` 必须真有一列叫 `chunk_id`）。
#: ⚖⚠ **为什么是生成列而不是普通列**：普通列要每次插入都手动填，
#: 填错就与 `id` 漂移 ⇒ 索引里那一列指向别的块 ⇒ 「精确命中」标签挂错
#: ⇒ **比慢严重得多**。⇒ 生成列恒等于 id、**零维护**、**不占空间**。
CHUNK_ID_COLUMN_SQL = (
    "ALTER TABLE chunks ADD COLUMN chunk_id INTEGER "
    "GENERATED ALWAYS AS (id) VIRTUAL")

#: 校验用的抽样查询（要能命中足够多的行，也要覆盖不同长度的文本）。
SAMPLE_QUERIES = [
    '"reinforcement"',
    '"learning"',
    '"attention"',
    '"transformer"',
    '"diffusion"',
]


def _fts_ddl(conn: sqlite3.Connection) -> str:
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='chunks_fts'"
    ).fetchone()
    if not row or not row[0]:
        raise SystemExit("⛔ 库里没有 chunks_fts（或者它不是 FTS5 虚表）")
    ddl = row[0]
    if "USING fts5" not in ddl:
        raise SystemExit("⛔ chunks_fts 的 DDL 不是 FTS5：%s" % ddl[:120])
    return ddl


def _is_external(ddl: str) -> bool:
    """DDL 是不是 external content 形状。"""
    return "content=" in ddl.lower()


def _hash_text(conn: sqlite3.Connection, table: str, external: bool = False) -> tuple:
    """整表的 (id, text) 指纹 + 行数 + id 集合的指纹。

    ⚖ 分批读（一次 1.09M 行会占内存）。
    ⚖ 排序在 SQL 里做 ⇒ 两边的顺序一致 ⇒ 指纹可比。
    ⚠ `external=True` 时取的是 **rowid**（那张表没有 `chunk_id` 列），
    而 `text` 列读出来的是**内容表里的原文** ⇒ 与普通形状的指纹**不可比**
    （普通形状读的是它自己那份分段副本）⇒ 调用方要知道自己比的是什么。
    """
    h = hashlib.sha256()
    ids = hashlib.sha256()
    n = 0
    idcol = "rowid" if external else "chunk_id"
    cur = conn.execute(
        "SELECT %s, text FROM %s ORDER BY %s" % (idcol, table, idcol))
    while True:
        rows = cur.fetchmany(5000)
        if not rows:
            break
        for cid, text in rows:
            h.update(("%d\x00%s\x00" % (int(cid), text)).encode("utf-8"))
            ids.update(("%d\x00" % int(cid)).encode("utf-8"))
            n += 1
    return n, h.hexdigest(), ids.hexdigest()


def _hit_sets(conn: sqlite3.Connection, table: str, external: bool = False) -> dict:
    """抽样查询的命中集合（chunk_id 集）。

    ⚖ 用**同样的表达式**打新旧两张表 ⇒ 命中集合必须逐个相等。
    ⚠ external content 形状下那张表**没有 `chunk_id` 列** ⇒ 取 rowid
    （而 external 形状**必须**与 chunk_id 对齐 ⇒ 两者等价）。
    """
    out = {}
    idcol = "rowid" if external else "chunk_id"
    for q in SAMPLE_QUERIES:
        rows = conn.execute(
            "SELECT %s FROM %s WHERE %s MATCH ? ORDER BY %s"
            % (idcol, table, table, idcol), (q,)).fetchall()
        out[q] = {int(r[0]) for r in rows}
    return out


def _align_rate(conn: sqlite3.Connection, table: str, external: bool = False) -> tuple:
    """(行数, 不对齐的行数)。

    ⚖ external content 形状下那张表**没有 `chunk_id` 列**
    ⇒ 「对齐」的定义变成「rowid 能对上 `chunks.id`」。
    """
    if external:
        row = conn.execute(
            "SELECT count(*), sum(CASE WHEN c.id IS NULL THEN 1 ELSE 0 END) "
            "FROM %s f LEFT JOIN chunks c ON c.id = f.rowid" % table).fetchone()
    else:
        row = conn.execute(
            "SELECT count(*), sum(CASE WHEN rowid != chunk_id THEN 1 ELSE 0 END) "
            "FROM %s" % table).fetchone()
    return int(row[0] or 0), int(row[1] or 0)


def _read_old_rows(conn: sqlite3.Connection, external_old: bool):
    """读出要搬过去的 (chunk_id, 已分段的文本, paper_id)。

    ⚖ 旧表是**普通形状**时，`text` 列读出来的是它自己那份**分段副本**
    ⇒ 直接搬过去 ⇒ 新索引与旧索引**逐字节同源**（不重新分词：全库要 316 s）。
    ⚠⚠ 旧表**已经是 external content** 时，`text` 列读出来的是**内容表里的原文**
    ⇒ 搬过去就等于**按原文建索引** ⇒ 中文检索会失效
    ⇒ 这时只能**重新分段**（慢，但正确）⇒ 这里如实做，并明确告知耗时。
    """
    if external_old:
        from indexer.search import cjk_segment
        print("  ⚠ 旧表已是 external content ⇒ 它的 text 列是**原文**"
              "⇒ 必须重新分段（真库口径 ~316 s）")
        rows = []
        cur = conn.execute("SELECT c.id, c.paper_id, c.text FROM chunks c ORDER BY c.id")
        while True:
            batch = cur.fetchmany(5000)
            if not batch:
                break
            for cid, pid, text in batch:
                rows.append((int(cid), cjk_segment(text or ""), pid))
        return rows
    rows = []
    cur = conn.execute("SELECT chunk_id, text, paper_id FROM chunks_fts")
    while True:
        batch = cur.fetchmany(5000)
        if not batch:
            break
        rows.extend(batch)
    return rows


def _预检(conn: sqlite3.Connection, db: Path, args) -> str:
    """迁移前的预检。

    ⚖ **返回一条人话理由 = 不该开始**；返回 `""` = 可以开始。

    ## ⚠⚠ 为什么必须在**备份之前**

    备份要拷**整库**（真库 6.5 GB / 拷贝 ≈ 1 分钟）
    ⇒ 「先拷完 6.5 GB，再发现库正被占着」= 白等白拷。
    ⇒ ⚖ 用户第一次跑这条命令时，**两个后端大概率还开着**
    （本项目实测：7860 / 7862 两个进程同时读着库）
    ⇒ 这个检查是**最常被撞上**的那一个。

    ## 两条检查

    ① **写锁探测**：`BEGIN IMMEDIATE` 拿 RESERVED 锁
       ⇒ 拿不到 = 有人正在写这个库 ⇒ **立刻停**。
       ⚖ 只读者不挡迁移（WAL 模式允许并发读）⇒ 探测的是**写**占用。
    ② **磁盘余量**：备份 1 份 + VACUUM 临时 1 份 ≈ **2 × 库体积**
       ⇒ 不够就明说差多少 ⇒ 别等 VACUVM 中途报 "database or disk is full"。
    """
    # ── ① 库正被别的进程用着？ ──
    try:
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("ROLLBACK")
    except sqlite3.OperationalError as e:
        return ("库正被别的进程占着（拿不到写锁：%s）"
                "⇒ **先把后端停掉**（本项目有两个：7860 / 7862），"
                "再跑这一条。" % e)
    finally:
        try:
            conn.execute("PRAGMA busy_timeout = 30000")
        except sqlite3.Error:
            pass

    # ── ①b 提示：`-wal` 非空 = **有人最近写过**（不挡路，但是个信号）──
    # ⚖ 写锁探测只能回答「**此刻**能不能拿写锁」；
    #   WAL 模式下**并发读不挡写** ⇒ 后端开着但只在读时，探测照样通过。
    # ⚖ 而「用户以为后端关了、其实还在写」⇒ 迁移中途撞上写锁 ⇒ 白跑。
    # ⇒ 这里**明说**当前 `-wal` 的状态（不是断言，是事实）。
    wal = db.with_name(db.name + "-wal")
    try:
        wal_size = wal.stat().st_size if wal.exists() else 0
    except OSError:
        wal_size = 0
    if wal_size > 0:
        print("  ⚠ `-wal` 有 %d B ⇒ **有人在写这个库**（或刚写过）"
              "⇒ 建议先停后端再跑（读锁不挡迁移，写锁会）。" % wal_size)
    else:
        print("  · `-wal` 是空的 ⇒ 此刻没有未落盘的写入")

    # ── ② 磁盘余量 ──
    try:
        大小 = db.stat().st_size
        余量 = shutil.disk_usage(db.parent).free
    except OSError as e:
        return "磁盘余量查不到（%s）⇒ 请自己确认空间够不够再跑。" % e
    需要 = 0
    账 = []
    if not args.no_backup:
        需要 += 大小
        账.append("备份 %d B" % 大小)
    if args.vacuum:
        # ⚖ VACUUM 要**整库**的临时空间（与库同目录）
        需要 += 大小
        账.append("VACUUM 临时 %d B" % 大小)
    if 需要 > 余量:
        return ("磁盘不够：需要 %d B（%s），%s 只有 %d B 可用"
                "⇒ 清理空间后再跑（⛔ 别在 VACUUM 中途才炸）。"
                % (需要, " + ".join(账), db.parent, 余量))
    return ""


def _vacuum(conn: sqlite3.Connection) -> int:
    """把页利用率浪费要回来，**并把页大小改成 `VACUUM_PAGE_SIZE`**。

    ⚠ VACUUM 需要**整库**的临时空间（真库 ≈ 6.2 GB）。
    ⚠ VACUUM **不能在事务里**跑 ⇒ 调用方要先 commit。

    ## ⚠⚠ 2026-10-20 服务器实测：**WAL 模式下页大小改不动**

    `PRAGMA page_size = 16384` + `VACUUM` 之后**读出来仍是 8192**
    （zju-53 上真库副本实测：设完、VACUUM 完、读回来 = 8192 ⇒ 没变）。
    ⇒ SQLite 在 **WAL 模式**下不允许改页大小（要改必须先切 `journal_mode=DELETE`）。

    ## ✅ 本函数现在**自己**走那条路（2026-10-20 实测依据）

    zju-53 上真库副本的 `page_experiment` 收据：

        wal_vacuum   → page_size 8192,  4,962,500,608 B（WAL 模式：只回收空页）
        delete_mode  → page_size 16384, 4,493,934,592 B（**小 468,566,016 B = −9.44%**）
                       且 journal_mode **已切回 wal**

    ⇒ 切 `DELETE` 模式 ⇒ 改页大小 ⇒ VACUUM ⇒ 切回原模式。

    ## ⚖⚠ 延迟：**测不出差别**（这是敢上的前提）

    同一台机、同一批查询、两种页大小、**均预热 3 次后取 5 次中位**的 A/B
    ⇒ 五条查询的差异（−17.1% ~ +25.2%）**全部落在噪声底内**：
    同页大小连测 3 轮的**轮内极差 14.4% ~ 22.6%**。
    ⇒ 结论是「**没有可测的延迟差**」⇒ 换 16384 只要空间，不要拿延迟换。
    """
    旧页 = int(conn.execute("PRAGMA page_size").fetchone()[0])
    旧模式 = (conn.execute("PRAGMA journal_mode").fetchone()[0] or "").lower()
    size0 = conn.execute("PRAGMA page_count").fetchone()[0] * 旧页
    t0 = time.perf_counter()
    切过_delete = False
    try:
        if 旧模式 == "wal":
            # ⚠ WAL 模式下改不了页大小 ⇒ 先切 DELETE
            # ⚠ 切模式前必须**没有活跃事务**，否则报 "cannot change out of wal mode"
            conn.commit()
            try:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                conn.execute("PRAGMA journal_mode = DELETE")
                切过_delete = True
            except sqlite3.DatabaseError as e:
                print("  ⚠⚠ **切不到 `DELETE` 模式**（%s）⇒ 页大小保持 %d 不变，"
                      "本次 VACUUM 只回收空页。" % (e, 旧页))
        conn.execute("PRAGMA page_size = %d" % VACUUM_PAGE_SIZE)
        conn.execute("VACUUM")
    finally:
        if 切过_delete:
            # ⚠⚠ 必须**还原**原模式（否则用户的库会停在 DELETE 模式）
            try:
                conn.commit()
                conn.execute("PRAGMA journal_mode = WAL")
            except sqlite3.DatabaseError as e:
                print("  ⚠⚠⚠ **没能切回 WAL 模式**（%s）⇒ 请手工执行 "
                      "`PRAGMA journal_mode = WAL;`" % e)
    dt = time.perf_counter() - t0
    新页 = int(conn.execute("PRAGMA page_size").fetchone()[0])
    现模式 = (conn.execute("PRAGMA journal_mode").fetchone()[0] or "").lower()
    size1 = conn.execute("PRAGMA page_count").fetchone()[0] * 新页
    print("  VACUUM 完成：%d B → %d B（%+.1f%%，%.1f s，页大小 %d → %d）"
          % (size0, size1, 100.0 * (size1 - size0) / max(1, size0), dt,
             旧页, 新页))
    if 现模式 != 旧模式:
        print("  ⚠⚠⚠ **journal 模式被留在了 `%s`**（原来是 `%s`）"
              "⇒ 请手工改回来。" % (现模式, 旧模式))
    if 新页 != VACUUM_PAGE_SIZE:
        print("  ⚠⚠ **页大小没改成 %d**（仍是 %d）⇒ 本库当时是 `%s` 模式，"
              "而 SQLite 在 WAL 模式下不允许改页大小"
              "（要改得先切 `journal_mode=DELETE`）"
              "⇒ 本次 VACUUM **只回收了空页**，页大小保持原样。"
              % (VACUUM_PAGE_SIZE, 新页, 旧模式))
    return 0


def _apply_retention(db: Path, keep: int = 2, enabled: bool = True) -> dict:
    """迁移**成功后**按保留策略清旧快照 ⇒ 别让快照把磁盘攒没。

    ⚖⚠ 实现住在 `core/snapshots.py::apply_retention`（**仓里唯一一份**）
    —— `scripts/papers/rebuild_meta_fts.py` 用的是**同一个**函数 ⇒ 两处不会分家。

    ⚖ 三条不许：
      ① **只在成功之后调**（失败时那份新快照仍是回退网）；
      ② **至少留一份**（`keep < 1` ⇒ 会报错 ⇒ 吞掉并说明）；
      ③ **清不掉不算迁移失败**（空间是次要的，数据迁移已经成功了）。

    ⚖ 抽成独立函数 ⇒ 判据能**真执行它**（不许只搜源码字符串）。
    """
    from core.snapshots import apply_retention
    return apply_retention(db, keep=keep, enabled=enabled)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="把 chunks_fts 重建为 rowid == chunk_id（可选换成 external content）")
    ap.add_argument("--db", default="memory_store/papers.db", help="论文库路径")
    ap.add_argument("--dry-run", action="store_true", help="只报告，不改任何东西")
    ap.add_argument("--no-backup", action="store_true", help="不备份原库")
    ap.add_argument("--keep-backup", action="store_true",
                    help="（默认就是保留）迁移完成后仍留着备份")
    ap.add_argument("--keep-snapshots", type=int, default=2,
                    help="迁移成功后保留**几份**历史快照（默认 2 ⇒ 任何时刻都有回退网）")
    ap.add_argument("--no-prune-snapshots", action="store_true",
                    help="迁移成功后**不清**旧快照（默认会按保留策略清）")
    ap.add_argument("--external-content", action="store_true",
                    help="同时把 chunks_fts 换成 external content 形状"
                         "（正文不再存第二份 ⇒ 省 ~1,474 MiB）")
    ap.add_argument("--vacuum", action="store_true",
                    help="迁移后 VACUUM 一次并把 page_size 调到 %d"
                         % VACUUM_PAGE_SIZE)
    ap.add_argument("--check", default="integrity",
                    choices=("integrity", "quick", "none"),
                    help="备份的自检档位（⚠ 默认 integrity = 安全网，宁可慢）：\n"
                         "  integrity  全库逐页验（含索引）—— 备份是唯一的安全网\n"
                         "  quick      只验页结构与 b-tree，**不验索引**\n"
                         "  none       跳过结构扫描，**只与源库比行数**\n"
                         "⚖⚖ 为什么要这个出口：`integrity_check` 要**再读一遍整库**\n"
                         "  ⇒ 库越大越贵（真库 6.5 GB）。**把论文库放网络盘上的人**\n"
                         "  用 `quick` 换时间（⚠ 行数比对**照做**，只跳过结构扫描）。\n"
                         "⚖ 用了哪一档**必须出现在输出里** ⇒ 不许默默换档。")
    args = ap.parse_args(argv)

    db = Path(args.db)
    if not db.exists():
        print("⛔ 库不存在：%s" % db)
        return 2

    target_version = EXTERNAL_VERSION if args.external_content else ALIGNED_VERSION

    conn = sqlite3.connect(str(db))
    conn.execute("PRAGMA busy_timeout = 30000")
    try:
        # ── 0. 预检（**必须在备份之前**）──
        print("=== 0. 预检 ===")
        预检理由 = _预检(conn, db, args)
        if 预检理由:
            print("  ⛔ %s" % 预检理由)
            if not args.dry_run:
                print("  ⇒ 预检没过，**不改任何东西**（⛔ 连备份都没做）")
                return 2
            print("  （--dry-run ⇒ 只报告）")
        else:
            print("  ✅ 库没被占着、磁盘够用")

        ddl = _fts_ddl(conn)
        old_external = _is_external(ddl)
        n0, bad0 = _align_rate(conn, "chunks_fts", external=old_external)
        # ⚖ 收据要用「迁移前」的数 ⇒ 在**动任何东西之前**取。
        页0 = int(conn.execute("PRAGMA page_size").fetchone()[0])
        大小0 = db.stat().st_size
        print("\n=== 迁移前 ===")
        print("  chunks_fts 行数        : %d" % n0)
        print("  形状                   : %s"
              % ("external content" if old_external else "普通（自带内容副本）"))
        print("  rowid != chunk_id 的行 : %d" % bad0)
        print("  PRAGMA user_version    : %d"
              % int(conn.execute("PRAGMA user_version").fetchone()[0]))
        if args.external_content:
            print("  目标                   : external content"
                  "（省掉内容副本 ≈ 1,474 MiB）")

        # ── 已经是对的目标状态 ⇒ 幂等 ──
        if bad0 == 0 and old_external == args.external_content:
            ver = int(conn.execute("PRAGMA user_version").fetchone()[0])
            if ver >= target_version:
                print("✅ 已经是目标状态（对齐 + 形状 + 标记）⇒ 不用动（幂等）")
                return 0
            if args.dry_run:
                print("\n=== --dry-run：不改任何东西 ===")
                print("  形状与对齐都已就位 ⇒ 只差标记 ⇒ 会写 "
                      "`PRAGMA user_version = %d`" % target_version)
                return 0
            conn.execute("PRAGMA user_version = %d" % target_version)
            conn.commit()
            print("\n✅ 形状与对齐都已就位 ⇒ 只补写了标记"
                  "（`PRAGMA user_version = %d`）" % target_version)
            return 0

        if args.dry_run:
            print("\n=== --dry-run：不改任何东西 ===")
            print("  预计：重建 %d 行（读现成文本，不重新分词）" % n0)
            if old_external:
                print("  ⚠ 旧表已是 external content ⇒ 要**重新分段**（真库 ~316 s）")
            print("  预计耗时：读 ~6 s + 写入 ~70 s + 校验 ~10 s（真库口径）")
            print("  迁移后会写 `PRAGMA user_version = %d`" % target_version)
            if args.vacuum:
                print("  之后还会 VACUUM 一次（page_size=%d，需整库临时空间）"
                      % VACUUM_PAGE_SIZE)
            return 0

        # ── 备份 ──
        if not args.no_backup:
            bak = db.with_name(db.name + ".pre-align-" +
                               time.strftime("%Y%m%d-%H%M%S"))
            print("\n=== 备份（一致快照 + 与源库比对的自检）===")
            print("  自检档位：%s%s"
                  % (args.check,
                     "（默认档；`quick`/`none` 是给网络盘用户的出口）"
                     if args.check != "integrity" else ""))
            rec = make_verified_backup(db, bak, check=args.check)
            if not rec["ok"]:
                print("  ⛔ 备份不可信：%s" % rec["reason"])
                print("  ⇒ **没有安全网就不改库** ⇒ 已中止，原库一个字节都没动")
                return 4
            print("  ✅ 已备份到 %s（%.1f s，%d B）"
                  % (bak, rec["elapsed"], rec["bytes"]))
            print("     自检档位：%s；integrity=%s；备份行数 %s"
                  % (rec["check"], rec["integrity"], rec["backup_counts"]))
            print("     与源库比：delta %s（负数 = 丢数据 ⇒ 判不可信）" % rec["delta"])
            print("   回退：把它拷回 %s，并把 `PRAGMA user_version` 改回 0" % db)

        # ── 1. 读出旧表全部行 ──
        print("\n=== 1. 读出旧表 ===")
        t0 = time.perf_counter()
        rows = _read_old_rows(conn, old_external)
        print("  读了 %d 行（%.1f s）" % (len(rows), time.perf_counter() - t0))

        # ── 1b. external content 需要 `chunks` 有一列叫 `chunk_id` ──
        if args.external_content:
            # ⚠⚠ **必须用 `table_xinfo`**：`table_info` **不列虚拟生成列**
            # ⇒ 用它判断会以为「列不存在」⇒ 重复 ADD COLUMN ⇒
            #   `duplicate column name: chunk_id`（判据 D10b 抓到的真 bug）。
            cols = {r[1] for r in conn.execute("PRAGMA table_xinfo(chunks)")}
            if "chunk_id" in cols:
                print("\n=== 1b. `chunks.chunk_id` 已存在 ⇒ 不用补 ===")
            else:
                print("\n=== 1b. 给 `chunks` 补虚拟生成列 `chunk_id` ===")
                if args.dry_run:
                    print("  会执行：%s" % CHUNK_ID_COLUMN_SQL)
                else:
                    t0 = time.perf_counter()
                    conn.execute(CHUNK_ID_COLUMN_SQL)
                    conn.commit()
                    print("  ✅ 补好（%.1f s；VIRTUAL 生成列**不重写表**、不占空间）"
                          % (time.perf_counter() - t0))

        # ── 2. 建新表并按 rowid = chunk_id 写进去 ──
        print("\n=== 2. 建新表（rowid = chunk_id）===")
        t0 = time.perf_counter()
        conn.execute("DROP TABLE IF EXISTS chunks_fts_new")
        if args.external_content:
            # ⚠ `content='chunks'` 里的表名**不能**跟着新表改名
            conn.execute(EXTERNAL_DDL.replace("chunks_fts", "chunks_fts_new", 1))
        else:
            conn.execute(ddl.replace("chunks_fts", "chunks_fts_new", 1))
        # ⚖⚖ **两种形状的 INSERT 形状一样**（external 形状下引擎忽略
        # chunk_id/paper_id 这两个值，内容表说了算）⇒ 只有一条语句。
        ins_sql = ("INSERT INTO chunks_fts_new (rowid, text, chunk_id, paper_id) "
                   "VALUES (?,?,?,?)")
        ins = conn.cursor()
        for row in rows:
            cid, text = int(row[0]), row[1]
            ins.execute(ins_sql, (cid, text, cid, row[2]))
        conn.commit()
        print("  写入完成（%.1f s）" % (time.perf_counter() - t0))

        new_external = args.external_content

        # ── 3. 逐条校验 ──
        print("\n=== 3. 校验 ===")
        n_new, bad_new = _align_rate(conn, "chunks_fts_new", external=new_external)
        print("  新表行数 %d（应等于 %d）" % (n_new, n0))
        if n_new != n0:
            print("⛔ 行数对不上 ⇒ 不动原表")
            conn.execute("DROP TABLE IF EXISTS chunks_fts_new")
            conn.commit()
            return 3
        print("  新表不对齐的行：%d（必须 0）" % bad_new)
        if bad_new != 0:
            print("⛔ 新表没对齐 ⇒ 不动原表")
            conn.execute("DROP TABLE IF EXISTS chunks_fts_new")
            conn.commit()
            return 3

        t0 = time.perf_counter()
        n_a, h_a, i_a = _hash_text(conn, "chunks_fts", external=old_external)
        n_b, h_b, i_b = _hash_text(conn, "chunks_fts_new", external=new_external)
        print("  id 集合指纹：旧 %s / 新 %s（%.1f s）"
              % (i_a[:16], i_b[:16], time.perf_counter() - t0))
        if i_a != i_b:
            print("⛔ 覆盖的 chunk_id 集合对不上 ⇒ 不动原表")
            conn.execute("DROP TABLE IF EXISTS chunks_fts_new")
            conn.commit()
            return 3
        if old_external == new_external:
            print("  文本指纹：旧 %s / 新 %s" % (h_a[:16], h_b[:16]))
            if h_a != h_b:
                print("⛔ 文本内容对不上 ⇒ 不动原表")
                conn.execute("DROP TABLE IF EXISTS chunks_fts_new")
                conn.commit()
                return 3
        else:
            print("  ⚠ 文本指纹**不比**：新形状不存正文 ⇒ 两边读到的文本"
                  "（分段副本 vs 原文）本来就不可比 ⇒ 那层由**命中集合**兜")

        old_hits = _hit_sets(conn, "chunks_fts", external=old_external)
        new_hits = _hit_sets(conn, "chunks_fts_new", external=new_external)
        for q in SAMPLE_QUERIES:
            if old_hits[q] != new_hits[q]:
                print("⛔ 查询 %s 的命中集合变了（少 %s / 多 %s）⇒ 不动原表"
                      % (q, sorted(old_hits[q] - new_hits[q])[:3],
                         sorted(new_hits[q] - old_hits[q])[:3]))
                conn.execute("DROP TABLE IF EXISTS chunks_fts_new")
                conn.commit()
                return 3
        print("  %d 条抽样查询的命中集合：逐个一致 ✅" % len(SAMPLE_QUERIES))

        # ── 4. 换表 ──
        print("\n=== 4. 换表 ===")
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DROP TABLE chunks_fts")
        conn.execute("ALTER TABLE chunks_fts_new RENAME TO chunks_fts")
        conn.execute("PRAGMA user_version = %d" % target_version)
        conn.commit()
        n_f, bad_f = _align_rate(conn, "chunks_fts", external=new_external)
        print("  换完：行数 %d，不对齐 %d，user_version=%d"
              % (n_f, bad_f,
                 int(conn.execute("PRAGMA user_version").fetchone()[0])))
        if bad_f != 0:
            print("⛔ 换完竟然还有不对齐的行 ⇒ 请用备份回退")
            return 3

        # ── 5.（可选）VACUUM ──
        if args.vacuum:
            print("\n=== 5. VACUUM ===")
            _vacuum(conn)

        # ── 6. 收据：迁移后的现状（**能自己核对**的一张纸）──
        print("\n=== 6. 收据 ===")
        n_fin, bad_fin = _align_rate(conn, "chunks_fts", external=new_external)
        n_fin2, h_fin, i_fin = _hash_text(conn, "chunks_fts", external=new_external)
        页1 = int(conn.execute("PRAGMA page_size").fetchone()[0])
        大小1 = db.stat().st_size
        print("  形状              : %s"
              % ("external content" if new_external else "普通（自带内容副本）"))
        print("  对齐率            : %d/%d（rowid != chunk_id 的行：%d）"
              % (n_fin - bad_fin, n_fin, bad_fin))
        print("  id 集合指纹       : %s" % i_fin[:16])
        print("  命中集合          : %d 条抽样查询逐条一致 ✅"
              % len(SAMPLE_QUERIES))
        print("  页大小            : %d → %d" % (页0, 页1))
        print("  库体积            : %d B → %d B（%+.1f%%）"
              % (大小0, 大小1, 100.0 * (大小1 - 大小0) / max(1, 大小0)))
        print("  PRAGMA user_version: %d"
              % int(conn.execute("PRAGMA user_version").fetchone()[0]))
        if args.vacuum and 页1 != VACUUM_PAGE_SIZE:
            print("  ⚠⚠ 页大小**没改成** %d（仍是 %d）⇒ 本库当时是 WAL 模式"
                  "（SQLite 在 WAL 下不允许改页大小）⇒ 这次只回收了空页。"
                  % (VACUUM_PAGE_SIZE, 页1))

        print("\n✅ 完成。")
        if new_external:
            print("   · 形状：external content（正文不再存第二份 ⇒ 省 ~1,474 MiB）")
            print("   · rowid == chunk_id ⇒ 产品走快路"
                  "（`AND rowid IN (...)`）⇒ 实测 0.392 s → 0.020 s（96 个候选）")
        else:
            print("   · rowid == chunk_id ⇒ 产品走快路"
                  "（`AND rowid IN (...)`）⇒ 实测 0.392 s → 0.020 s（96 个候选）")

        # ── 保留策略：别让快照把磁盘吃光 ──────────────────────────
        # ⚠⚠ 为什么这一步存在（2026-10-23 实测）：
        #   本机真库同目录堆了 **11 份历史快照 = 26.00 GiB**
        #   （活库只有 4.29 GiB ⇒ 快照是它的 6.1 倍）
        #   ⇒ 每跑一次这样的迁移就多一份 4~10 GB ⇒ 磁盘是被**攒**没的。
        # ⚖ 只在**迁移成功之后**清 ⇒ 失败时那份新快照仍是回退网。
        # ⚖ 保留份数由 `--keep-snapshots` 给（默认 2 ⇒ 至少有一份回退网）。
        _apply_retention(db, keep=args.keep_snapshots,
                         enabled=not args.no_prune_snapshots)
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
