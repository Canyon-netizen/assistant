# -*- coding: utf-8 -*-
"""「**库的结构**」这一组数的**唯一测量点** —— fts 形状 / page_size / user_version / rowid 对齐率。

## 为什么放在 `scripts/` 而不是 `db/`

⚖⚖ **尺子必须住在产品之外**。

⚠ `db/` 是**产品代码**（`app/backend/library.py:70` 直接 `from db.fts_shape import …`）
⇒ 把测量放进 `db/` ⇒ **产品改坏了，守卫也跟着改坏** ⇒ 守卫会一起绿。

⇒ 所以这份测量住在 `scripts/`（工具区，不在 `app/` / `core/` / `indexer/` / `db/` 的
产品路径上）⇒ **产品的 bug 不会连带改坏这把尺子**。

⚖ **同一个量只能有一个测量点** ⇒ 本模块是**唯一**一份测量实现，
**两个调用方**共用它：

* `scripts/release/update_structure_snapshot.py` —— 刷新「现状记录」
* `tests/app/backend/test_papers_library_structure_real_library.py` —— 真库守卫

⇒ 两边不会各算一份而分叉。

## ⚠⚠ 为什么「现状记录」要**按库分开**（2026-10-21 实测后改的）

⚖⚠⚠ 实测发现**同一个项目里有两份不同的论文库**：

| 库 | 在哪 | 形状 | 大小 |
|---|---|---|---:|
| **真库** | 一台 926 GiB 的机器（**从这里不可达**） | `regular`（未迁） | 6,547,791,872 B |
| **服务器副本** | zju-57 共享 NFS `~/fts_r8/papers.db` | `external`（**已迁**） | 4,962,500,608 B |

⚖⚠ **若把其中一份的数钉成「全局真相」** ⇒ 另一台机器上的守卫**永远红**
⇒ ⇒ 那不是守卫，那是噪音 ⇒ ⇒ **必须按库分开记**。

⇒ 所以现状记录是一张**按库路径分桶的表**：

    <!-- structure-snapshot: {"libraries": {"<库路径>": {"fts_shape": ..., ...}}} -->

⇒ 守卫**只核对它脚下那一份库**；脚下那一份**还没被量过** ⇒ 跳过并说清楚
（⛔ 不是「绿」）。

## 口径（与账本 §1.2.1 第 ③ 组一一对应）

| 字段 | 是什么 | 判法 |
|---|---|---|
| `fts_shape` | `chunks_fts` 的形状 | 读 `sqlite_master` 的 **DDL**（⛔ 不读 `user_version`） |
| `page_size` | 页大小 | `PRAGMA page_size` |
| `user_version` | 迁移脚本的账本 | `PRAGMA user_version` |
| `rowid_align_pct` | FTS 索引的 rowid 与内容表对不齐的比例 | 见下面「对齐口径怎么定」 |

⚖⚖ **形状看 DDL，不看 `user_version`** —— 与 `db/fts_shape.py` 的理由相同：
`user_version` 是**迁移脚本的账本**，形状是**schema 的事实**；
两者一旦对不上，拿 `user_version` 当开关就会走错分支。

## ⚠⚠ 对齐口径怎么定（2026-10-21 实测后改的，**不是**原来那个）

⚖⚠⚠ **先更正一句我自己的错**（本轮中途差点写进账本）：
⚠ 我一度以为账本那条命令是**坏的**（`chunks` 表没有 `chunk_id` 列 ⇒ 读它会报错）。
⇒ **实测否掉了**：`chunks_fts.chunk_id` **取得到值**，且**恒等于 `rowid`**
（实测前 3,000 行 **0 例外**）⇒ ⇒ **那条命令能跑**。

⚖⚠⚠ **那条命令真正的毛病是「量不到一半」**：

    SELECT ROUND(100.0*SUM(CASE WHEN f.rowid=c.chunk_id THEN 1 ELSE 0 END)/COUNT(*),4)
    FROM chunks_fts f JOIN chunks c ON c.id=f.chunk_id

⚖ 它的**分母是 JOIN 出来的行数** ⇒ **内容表里有、索引里没有**的行
（⇒ 覆盖缺口）**根本不进分母** ⇒ ⇒ **索引丢了一半它照样报 100.0%**。
⚠ 而且它贵：1,091,555 行的大 JOIN。

⚖ 新的口径把**两个方向**都量到 ⇒ **两侧 rowid 指纹**比对
（`COUNT(*)` / `MIN(id)` / `MAX(id)`）：内容表多了行或少了行，**指纹都会变**。

⚖ 口径本身：external content 下 `content_rowid='id'`
⇒ **FTS 的 rowid 就是 `chunks.id`**（`chunks.id` 是 INTEGER PRIMARY KEY ＝ 它的 rowid）
⇒ 「对不齐」= **索引里的 rowid 在内容表里已经不存在**
（⇒ 那一行被删过，索引还指着它 ⇒ 检索会读出错的块，不是「慢」，是「读错」）。

⚖⚖ **索引侧用 `chunks_fts_docsize`** —— FTS5 **恒为每个被索引的文档建一行**
⇒ 它就是「索引里有哪些 rowid」的权威名单。

⚖⚖⚖ **这一条不是本轮发明的 —— 仓库里早就写着**（2026-10-20 实测，
`db/fts_shape.py::fts_indexed_ids` / `fts_index_count` 的 docstring）：

    形状     删掉内容行后   COUNT(*) FROM chunks_fts   docsize 的 id
    regular       ——            3（自己那份副本还在）    [1,2,3]
    external      ——            **2（数的是内容表）**    [1,2,3]

⇒ external 形状下 `SELECT rowid FROM chunks_fts` 返回的是**内容表**的 rowid
⇒ 拿它算孤儿/幽灵 ⇒ **双双恒返回 0**（两个守卫一起变成恒绿摆设）。
⚖ ⇒ 所以本尺子**照抄仓库已有的口径**（索引侧 = `chunks_fts_docsize`），
⛔ 但**不调**那两个产品函数 —— **尺子住在产品之外**（产品的判据坏了，
守卫不能跟着坏）。

⚖⚖ **判法用「两侧 rowid 指纹」比对，而不是一次大 JOIN**：

    索引侧：COUNT(*) / MIN(id) / MAX(id)  FROM chunks_fts_docsize
    内容侧：COUNT(*) / MIN(id) / MAX(id)  FROM chunks

* 两侧指纹**逐项相同** ⇒ 两边的 rowid 集合一致 ⇒ 对齐率 **100.0%**
  （⚖ 这一步贵在 `COUNT(*) FROM chunks` 要扫一遍内容表；
  ⚠ 实测本地 SSD 约 4 s，网络盘上约 15 min —— **别在网络盘上频繁跑**）
* 两侧指纹**对不上** ⇒ **进精确核对**（孤儿行 join）⇒ 报真实的对齐率
  ⇒ ⇒ **贵的那条路只在出事时才走**

⚖⚠ 为什么指纹够用（**它有牙齿**）：
若有人把索引按「行号」而不是 `chunks.id` 重建 ⇒ 索引侧会变成连续的
`1..N`，而内容侧的 `MAX(id)` 实测是 **1,207,918**（中间有空洞）
⇒ ⇒ **指纹立刻对不上** ⇒ 守卫变红。

## ⚠⚖⚖ 更正（2026-10-21 自审时补的）：**索引侧要按形状选 id 空间**

⚖ 第一版尺子**只按 external 形状**取的索引侧（`chunks_fts_docsize.id`）
⇒ ⇒ **在 `regular` 形状上它在比两个根本不是同一个 id 空间的东西**：

    `db/fts_shape.py`（2026-10-20）的原话：
        「regular 形状取 `chunk_id` 列（**不能**取 rowid：**老库里两者不等**）」

⇒ 迁移之前的写入路径**没有显式给 rowid** ⇒ FTS 自分配的 rowid ≠ `chunks.id`
⇒ ⇒ 而**真库正是 `regular` 形状（未迁）** ⇒ 一旦去量它（账本 D19），
   尺子会**凭空造出「孤儿行」**、把对齐率报成假的 ⇒ ⇒ **把假数写进账本**。

⇒ 所以索引侧改成**按形状**选（`_INDEX_SOURCE`）：

    形状          索引侧                   理由
    external   chunks_fts_docsize.id   FTS 的 rowid 就是 chunks.id
    regular    chunks_fts.chunk_id     老库里 rowid ≠ chunk_id
    contentless chunks_fts_docsize.id  本仓不用这种形状

⚖ 孤儿核对那条 SQL 也**按形状**换列 ⇒ 别把「id 空间不同」当成「孤儿」。

⚗ 这条更正**是合成库判据抓出来的**（`tests/app/backend/test_papers_library_structure_ruler.py`
  的「老式 regular 库」那条）⇒ ⇒ 真库那一份还没量过，先把尺子修对再去量。
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
from pathlib import Path

#: 被盯住的四个字段（守卫与刷新脚本**逐项**核对，顺序固定）
FIELDS = ("fts_shape", "page_size", "user_version", "rowid_align_pct")

#: 允许的形状取值（与产品 `db/fts_shape.py` 的三个常量同名同义）
KNOWN_SHAPES = ("regular", "external", "contentless")

#: 机器可读快照的定位串（**必须带行锚**，否则会匹配到正文里的说明那一行）
SNAP_TEMPLATE = r"^<!--\s*%s:\s*(\{.*\})\s*-->\s*$"

#: 快照的标签名（权威行与镜像行**同一个标签** ⇒ 才能逐字比对）
SNAP_TAG = "structure-snapshot"


def snap_re(tag: str = SNAP_TAG):
    """按标签名**现编译**定位串。

    ⚠ `re.compile()` 返回的 `Pattern` **不支持 `%` 格式化**
    ⇒ 必须留模板 + 每次现编译。
    """
    return re.compile(SNAP_TEMPLATE % re.escape(tag), re.M)


def read_snapshot(text: str, tag: str = SNAP_TAG) -> dict:
    """从一段文本里读出机器可读快照（读不到 ⇒ 空 dict）。"""
    hit = snap_re(tag).search(text)
    if not hit:
        return {}
    try:
        data = json.loads(hit.group(1))
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def libraries(snapshot: dict) -> dict:
    """快照里的「按库分桶」表（⛔ 没有这一层 ⇒ 空 dict）。"""
    libs = snapshot.get("libraries")
    return libs if isinstance(libs, dict) else {}


def snapshot_key(db_path) -> str:
    """一个库的**桶键**。

    ⚖ 用 `realpath` ⇒ 同一份库不管经几个软链接指过去，键都一样
    （⚠ NFS 上 `~/…` 常常是 `/data/zju-…` 的软链接 ⇒ 不 realpath 就会分成两桶）。
    """
    return os.path.realpath(str(db_path))


def render_line(libs: dict) -> str:
    """机器可读那一行（**权威与镜像逐字相同** ⇒ 由仓库守卫逐字比对）。"""
    payload = {"libraries": {
        k: {f: libs[k][f] for f in FIELDS} for k in sorted(libs)
    }}
    return "<!-- %s: %s -->" % (SNAP_TAG, json.dumps(
        payload, ensure_ascii=False, sort_keys=True))


def fts_ddl(conn: sqlite3.Connection) -> str:
    """`chunks_fts` 的建表 DDL（**空串** = 这个库还没建过索引）。"""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE name='chunks_fts'").fetchone()
    return (row[0] if row else "") or ""


def shape_from_ddl(ddl: str) -> str:
    """⚖⚖ **尺子**：从 DDL 判形状（**本模块自己的实现**，⛔ 不调 `db/fts_shape.py`）。

    * `content=''` → `contentless`（列值取不回来；本仓不用）
    * `content=`  → `external`（正文在内容表里）
    * 都没有       → `regular`（自带正文副本）
    """
    low = (ddl or "").lower()
    if "content=''" in low.replace(" ", "") or 'content=""' in low:
        return "contentless"
    if "content=" in low:
        return "external"
    return "regular"


def shadow_tables(conn: sqlite3.Connection) -> set:
    """`chunks_fts*` 影子表名集合。"""
    return {
        r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'chunks_fts%'")
    }


def _fingerprint(conn: sqlite3.Connection, table: str, col: str = "id"):
    """`(COUNT(*), MIN(col), MAX(col))` —— 一边的 rowid 指纹。"""
    row = conn.execute(
        "SELECT COUNT(*), MIN(%s), MAX(%s) FROM %s" % (col, col, table)).fetchone()
    return (int(row[0]), row[1], row[2])


#: ⚖⚖ **索引侧该问哪一张表、哪一列** —— **按形状分**（2026-10-21 自审时补的更正）
#:
#: | 形状 | 索引侧 | 为什么 |
#: |---|---|---|
#: | `external` | `chunks_fts_docsize.id` | `content_rowid='id'` ⇒ FTS 的 rowid **就是** `chunks.id` |
#: | `regular`  | **`chunks_fts.chunk_id`** | ⚠⚠ **老库的 FTS rowid 与 `chunks.id` 不等**（`db/fts_shape.py` 2026-10-20 原话）⇒ 拿 rowid 去比 ⇒ **在比两个不同的 id 空间** ⇒ 凭空造出「孤儿行」 |
#: | `contentless` | `chunks_fts_docsize.id` | FTS5 恒建 docsize；本仓不用这种形状 |
#:
#: ⚖ 判据的来源是**产品已有的口径**（`db/fts_shape.py::fts_indexed_ids`：
#:   regular 取 `chunk_id` 列、external 取 `chunks_fts_docsize`）
#: ⇒ ⛔ 但本尺子**不调**它 —— 尺子住在产品之外（产品的判据坏了，守卫不能跟着坏）。
_INDEX_SOURCE = {
    "external": ("chunks_fts_docsize", "id"),
    "regular": ("chunks_fts", "chunk_id"),
    "contentless": ("chunks_fts_docsize", "id"),
}


def _orphan_count(conn: sqlite3.Connection, shape: str) -> int:
    """索引里指着、而内容表里**已经没有**的块 id 有多少（精确核对，**贵**）。

    ⚠ 只在指纹对不上时才走这条路 ⇒ 平时的代价是 0。
    ⚖ 问哪一列**按形状**（同 `_INDEX_SOURCE`）⇒ 别把「id 空间不同」当成「孤儿」。
    """
    if shape == "regular":
        sql = ("SELECT COUNT(*) FROM chunks_fts f "
               "WHERE NOT EXISTS (SELECT 1 FROM chunks c WHERE c.id = f.chunk_id)")
    else:
        sql = ("SELECT COUNT(*) FROM chunks_fts_docsize d "
               "WHERE NOT EXISTS (SELECT 1 FROM chunks c WHERE c.id = d.id)")
    return int(conn.execute(sql).fetchone()[0])


def measure(db_path) -> dict:
    """量出「库的结构」那一组数（**只读**）。

    ⚖ 返回的 `FIELDS` 四个字段是**被盯住的值**；
    其余以 `_` 开头的键是**旁证**（给断言用，不进快照 ⇒ 不随库长大而漂）。
    """
    db = Path(db_path)
    con = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        ddl = fts_ddl(con)
        shape = shape_from_ddl(ddl)
        page_size = con.execute("PRAGMA page_size").fetchone()[0]
        user_version = con.execute("PRAGMA user_version").fetchone()[0]
        shadows = shadow_tables(con)
        n_papers = con.execute("SELECT COUNT(*) FROM papers").fetchone()[0]

        # ⚖ 索引侧 / 内容侧 的块 id 指纹（⚠ 索引侧**按形状**选 id 空间）
        con_fp = _fingerprint(con, "chunks")
        if ddl:
            itable, icol = _INDEX_SOURCE[shape]
            idx_fp = _fingerprint(con, itable, icol)
        else:
            # ⚠ 压根没建过 `chunks_fts` ⇒ 索引侧**无从取** ⇒ 不许假装它对得上
            idx_fp = (0, None, None)
        same = idx_fp == con_fp
        if same:
            orphans = 0
        else:
            # ⚠⚠ **只有对不上才走精确核对**（贵：1.09M 次 rowid 查找）
            orphans = _orphan_count(con, shape) if ddl else 0
        n_docs = idx_fp[0]
        align_pct = round(100.0 * (n_docs - orphans) / n_docs, 4) if n_docs else 0.0
    finally:
        con.close()
    return {
        "fts_shape": shape,
        "page_size": int(page_size),
        "user_version": int(user_version),
        "rowid_align_pct": align_pct,
        # —— 以下不是「被盯住的数」，是给断言用的旁证 ——
        "_key": snapshot_key(db),
        "_fts_docs": idx_fp[0],
        "_fts_max_id": idx_fp[2],
        "_chunks": con_fp[0],
        "_chunks_max_id": con_fp[2],
        "_fingerprints_match": bool(same),
        "_orphan_rows": int(orphans),
        "_shadow_tables": sorted(shadows),
        "_has_content_copy": "chunks_fts_content" in shadows,
        "_papers": int(n_papers),
        "_db_bytes": os.path.getsize(str(db)),
    }


if __name__ == "__main__":
    import sys
    from datetime import datetime

    path = sys.argv[1] if len(sys.argv) > 1 else "memory_store/papers.db"
    if not os.path.exists(path):
        raise SystemExit("⛔ 量不到真库（%s 不存在）" % path)
    m = measure(path)
    m["measured_at"] = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S%z")
    print("<!-- %s: %s -->" % (
        SNAP_TAG, json.dumps({"libraries": {m["_key"]: {f: m[f] for f in FIELDS}}},
                             ensure_ascii=False, sort_keys=True)))
    for k in FIELDS:
        print("   %-16s %s" % (k, m[k]))
    for k in ("_key", "_fts_docs", "_fts_max_id", "_chunks", "_chunks_max_id",
              "_fingerprints_match", "_orphan_rows", "_has_content_copy", "_db_bytes"):
        print("   %-16s %s" % (k, m[k]))
