# -*- coding: utf-8 -*-
"""`chunks_fts` 的**形状**：普通（自带内容副本） vs external content（内容在 `chunks`）。

## 为什么要有这个模块（2026-10-20 实测，真库 6.09 GiB / 1,091,555 块）

`chunks_fts` 之前是**普通 FTS5 表** ⇒ 它**自己存了一份正文**
（`chunks_fts_content` = **1,473.7 MiB**），
而那份正文与 `chunks.text` **几乎逐块相同**
（1,181.5 B/块 vs 1,182.4 B/块）⇒ **纯副本**。

⚖ 改成 **external content**（`content='chunks', content_rowid='id'`）⇒
FTS **不再存正文** ⇒ 实测（真实切片 30,000 块）省 **40.8%**，
折算全库 **≈ 1,474 MiB = 全库 24%**，
且 MATCH 命中集合**逐条一致**、查询延迟**无差异**。

## ⚠⚠ 代价：**删 `chunks` 必须先删索引**

external content 形状下，FTS 的正文**存在 `chunks` 里** ⇒
先删 `chunks` 再删索引 ⇒ 引擎回内容表取正文时找不到行
⇒ 实测直接 **`database disk image is malformed`**（检索整体崩掉）。

⇒ 所以**所有删块的路径**都必须先删索引。
⇒ 本模块的 `fts_delete_paper()` 负责这件事，**调用点必须在删 `chunks` 之前**。

## ⚠⚠ 另一个代价：按 `paper_id` 删会**慢 80 倍**

external content 形状下 `paper_id` 是**内容表里的列** ⇒
`DELETE FROM chunks_fts WHERE paper_id = ?` 只能**逐行回内容表取值**再比对
⇒ 实测（折算全库 1,091,555 块）：按 paper_id 删 **4.3 s**、按 rowid 删 **55 ms**
⇒ 批量重建索引时这是 **22 小时 vs 8 分钟**的差别。
⇒ `fts_delete_paper()` 在 external 形状下**改走 rowid**。

## 形状怎么判：**读 DDL，不读 `user_version`**

⚠ `user_version` 是**迁移脚本的账本**，而形状是**schema 的事实**。
两者一旦对不上（例如有人手工建过 external content 的库），
拿 `user_version` 当开关就会走错分支 ⇒ 写在老形状的库上直接
`no such column: chunk_id` 崩在写入路径上。
⇒ **形状以 `sqlite_master` 里的 DDL 为准**；`user_version` 只管「对齐了没有」。
"""
from __future__ import annotations

import sqlite3
from typing import Iterable, List, Set

#: external content 形状的迁移版本号（写进 `PRAGMA user_version`）。
#: ⚠ 它**只**表示「这个库迁移过」，**不**用来判形状 —— 判形状看 DDL。
EXTERNAL_CONTENT_VERSION = 2

#: 普通形状（自带内容副本）的 DDL 特征：没有 `content=`。
_REGULAR = "regular"
#: external content：`content='chunks'`。
_EXTERNAL = "external"
#: contentless：`content=''` —— 列值取不回来（本仓**不用**它）。
_CONTENTLESS = "contentless"


def fts_shape(conn: sqlite3.Connection) -> str:
    """这个库的 `chunks_fts` 是什么形状：`regular` / `external` / `contentless`。

    ⚠ **真相是 DDL**，不是 `user_version`（理由见模块 docstring）。
    ⚠ 没建过 `chunks_fts` 的库 ⇒ 按 `regular` 走（写入时会被 SQLite 报错，
    那比"猜一个形状"更诚实）。
    """
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE name='chunks_fts'").fetchone()
    ddl = (row[0] if row else "") or ""
    low = ddl.lower()
    if "content=''" in low.replace(" ", "") or 'content=""' in low:
        return _CONTENTLESS
    if "content=" in low:
        return _EXTERNAL
    return _REGULAR


def fts_is_external(conn: sqlite3.Connection) -> bool:
    """是不是 external content 形状。"""
    return fts_shape(conn) == _EXTERNAL


def fts_insert_chunk(conn: sqlite3.Connection, chunk_id: int,
                     text: str, paper_id: str) -> None:
    """把一块写进 FTS 索引（**两种形状都支持**）。

    ⚠⚠ **调用顺序**：external content 形状下正文从 `chunks` 取
    ⇒ **`INSERT INTO chunks` 必须在它之前**（否则 FTS 读不到那一行）。
    ⚠⚠ **半改 = 新块形状不对** ⇒ 写入路径**必须全走这个函数**，
    别处再写裸的 `INSERT INTO chunks_fts` 就会让两种形状混在一张表里。
    """
    # 延迟导入：`indexer.search` 在模块加载期会拉起一堆东西，
    # 而 `db.*` 又被 `indexer.search` 依赖 ⇒ 顶层导入会成环。
    from indexer.search import cjk_segment

    seg = cjk_segment(text)
    if fts_shape(conn) == _CONTENTLESS:
        raise sqlite3.DatabaseError(
            "chunks_fts 是 contentless 形状：列值取不回来，"
            "产品查询面（f.paper_id）会断 ⇒ 不支持这种库")
    # ⚖⚖ **两种形状的 INSERT 形状一样**（`chunk_id`/`paper_id` 两列都在）：
    #  external content 形状下这两列映射到 `chunks.chunk_id`（**虚拟生成列**
    #  ⇒ 恒等于 id）与 `chunks.paper_id` ⇒ 引擎**忽略**这里传的值，
    #  内容表说了算 ⇒ 传错也**不会**写错索引（实测：`INSERT INTO chunks_fts(
    #  text,chunk_id,paper_id)` 在 external 形状下照样能跑）。
    conn.execute(
        "INSERT INTO chunks_fts (rowid, text, chunk_id, paper_id) "
        "VALUES (?,?,?,?)", (int(chunk_id), seg, int(chunk_id), paper_id))


def _真在索引里的(conn: sqlite3.Connection, ids: List[int]) -> List[int]:
    """筛出**真在 FTS 索引里**的那几个 rowid（external 形状专用）。

    ## ⚠⚠⚠ 为什么必须筛（2026-10-20 实测，`.runtime/probe_fts_ext_delete.py`）

    external content 形状下 `DELETE FROM chunks_fts WHERE rowid = ?` 的真实行为：

        ① 内容表有行 + 索引有条（**同步**）   ⇒ ✅ 成功
        ② 内容表有行 + 索引**无**条          ⇒ ❌ `database disk image is malformed`
        ③ 内容表无行 + 索引有条               ⇒ ✅ 成功
        ④ 两条索引删一条                      ⇒ ✅ 只删那一条

    ⚖⚖ **炸的是「索引里根本没有这一条」**（②）—— 不是「内容表缺行」，
    这与直觉相反，也是本轮踩到的那 5 条红。
    ⚖ 对照：regular 形状下删「不存在的那条」是 **no-op 成功**
    ⇒ **这个坑只属于 external 形状**（它会去内容表取那一行来定位要删的 token，
    取不到/对不上就报「磁盘镜像损坏」）。

    ⇒ 所以删之前先问索引自己的账本 **`chunks_fts_docsize`**
    （FTS5 恒为每个**被索引的**文档建一行）⇒ 只删真在里面的。
    ⚖ 代价：每个 rowid 一次主键查找（docsize 的 `id` 是 INTEGER PRIMARY KEY）
    ⇒ 实测（真库 1,091,555 块）可忽略。
    """
    if not ids:
        return []
    在 = set()
    批次 = 900          # ⛔ 别超过 SQLite 的变量上限（默认 32766，取个稳的）
    for i in range(0, len(ids), 批次):
        这一批 = [int(x) for x in ids[i:i + 批次]]
        marks = ",".join("?" * len(这一批))
        try:
            rows = conn.execute(
                "SELECT id FROM chunks_fts_docsize WHERE id IN (%s)" % marks,
                这一批).fetchall()
        except sqlite3.DatabaseError:
            # 没有 docsize（表不是 FTS5 虚表）⇒ 判不了 ⇒ 退回旧行为
            return [int(x) for x in ids]
        在.update(int(r[0]) for r in rows)
    return [int(x) for x in ids if int(x) in 在]


def fts_delete_paper(conn: sqlite3.Connection, paper_id: str) -> None:
    """删掉一篇论文在 FTS 里的**全部索引项**。

    ⚠⚠ **必须先于** `DELETE FROM chunks WHERE paper_id = ?`
    （external content 形状下顺序反了 ⇒ `database disk image is malformed`）。
    ⚠ external 形状下走 **rowid 逐个删**（按 paper_id 删慢 80×，见模块 docstring）。
    ⚠⚠ external 形状下**只删真在索引里的那条**（见 `_真在索引里的`）——
    索引里没有这一条时硬删 ⇒ `database disk image is malformed`（本轮实测）。
    """
    if fts_shape(conn) == _EXTERNAL:
        ids = [int(r[0]) for r in conn.execute(
            "SELECT id FROM chunks WHERE paper_id=?", (paper_id,))]
        for cid in _真在索引里的(conn, ids):
            conn.execute("DELETE FROM chunks_fts WHERE rowid=?", (cid,))
    else:
        conn.execute("DELETE FROM chunks_fts WHERE paper_id = ?", (paper_id,))


def fts_indexed_ids(conn: sqlite3.Connection) -> Set[int]:
    """索引里覆盖到的 chunk_id 集合（两种形状各取各的那一列）。

    ⚠ regular 形状取 `chunk_id` 列（**不能**取 rowid：老库里两者不等）。
    ⚠ external 形状取 **`chunks_fts_docsize`**（见下）。

    ## ⚠⚠⚠ external 形状：**不能**用 `SELECT rowid FROM chunks_fts`

    2026-10-20 实测（`.runtime/probe_fts_index_view.py`）：

        形状     删掉内容行后   COUNT(*) FROM chunks_fts   docsize 的 id
        regular       ——            3（自己那份副本还在）    [1,2,3]
        external      ——            **2（数的是内容表）**    [1,2,3]

    ⇒ external 形状下 `SELECT rowid FROM chunks_fts` 返回的是
    **内容表**的 rowid，**不是**「索引里有哪几条」⇒
    拿它算孤儿/幽灵 ⇒ **`fts_orphan_count` 与 `fts_ghost_count` 双双恒返回 0**
    （两个守卫一起变成恒绿摆设，2026-10-20 实测复现）。

    ⇒ 索引自己的账本是 **`chunks_fts_docsize`**（FTS5 恒为每个**被索引的**
    文档建一行；两种形状都在）⇒ 用它。
    ⚖ external 形状下 docsize 的 id 就是被索引的 rowid（= chunk_id）。
    """
    if fts_shape(conn) == _EXTERNAL:
        try:
            return {int(r[0]) for r in conn.execute(
                "SELECT id FROM chunks_fts_docsize")}
        except sqlite3.DatabaseError:
            # 没有 FTS 索引（表被换成同名普通表 / 被删）⇒ 一条都没被索引
            return set()
    sql = "SELECT chunk_id FROM chunks_fts"
    return {int(r[0]) for r in conn.execute(sql)}


def fts_index_count(conn: sqlite3.Connection) -> int:
    """索引里**有几条**（= 索引自己的账本，不是内容表的行数）。

    ⚖⚖ **为什么要单独一个函数**（2026-10-20 实测）：
    `SELECT COUNT(*) FROM chunks_fts` 在 external 形状下数的是**内容表**的
    行数（实测删掉一行内容后从 3 变 2，而索引条目还在）⇒
    拿它当「索引大小」会得到一个**看起来正常但答非所问**的数
    （自检里 `fts == total` 恒成立 ⇒ 判据变摆设）。

    ⇒ 两种形状都用 `chunks_fts_docsize`（FTS5 的影子表，恒为每个被索引的
    文档建一行）⇒ 口径统一，且**比扫内容表快**（regular 形状下
    `COUNT(*) FROM chunks_fts` 要扫 1.47 GiB 的正文副本）。

    ⚖ 拿不到 docsize（表不是 FTS5 虚表）⇒ 退回 `COUNT(*) FROM chunks_fts`，
    并在 docstring 里写明这一层的口径差异。
    """
    try:
        return int(conn.execute(
            "SELECT COUNT(*) FROM chunks_fts_docsize").fetchone()[0])
    except sqlite3.DatabaseError:
        return int(conn.execute(
            "SELECT COUNT(*) FROM chunks_fts").fetchone()[0])


def fts_delete_chunks(conn: sqlite3.Connection, chunk_ids: Iterable[int]) -> None:
    """删掉若干块的索引项。

    ⚠ regular 形状下走 `chunk_id` 列（**不能**走 rowid：老库里两者不等）；
    external 形状下走 rowid（快 80×，见模块 docstring）。
    ⚠⚠ external 形状下**只删真在索引里的**（见 `_真在索引里的`）——
    索引里没有这一条时硬删 ⇒ `database disk image is malformed`（本轮实测）。
    """
    external = fts_shape(conn) == _EXTERNAL
    ids = [int(c) for c in chunk_ids]
    if external:
        ids = _真在索引里的(conn, ids)
        for cid in ids:
            conn.execute("DELETE FROM chunks_fts WHERE rowid=?", (cid,))
    else:
        for cid in ids:
            conn.execute("DELETE FROM chunks_fts WHERE chunk_id=?", (cid,))


def fts_delete_chunk(conn: sqlite3.Connection, chunk_id: int) -> None:
    """删掉**一块**的索引项（形状感知）。"""
    fts_delete_chunks(conn, [chunk_id])


def fts_probe_phrases(conn: sqlite3.Connection, phrase_exprs: List[str],
                      rowids: List[int]) -> dict:
    """逐短语问 FTS「哪些 rowid 命中它」。

    ⚖ 这是 `highlight()` 的**替代品**：external content 形状下
    `highlight()` 的字节偏移对不上（索引按分段文本建、内容表给原文）
    ⇒ 标记位置乱（实测中文查询的命中词被切成错位碎片）。
    ⇒ 改成逐短语探针：**命中与否仍由 FTS 决定**（不是 Python 猜）。
    """
    out: dict = {}
    if not phrase_exprs or not rowids:
        return out
    marks = ",".join("?" * len(rowids))
    for pe in phrase_exprs:
        try:
            rows = conn.execute(
                "SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ? "
                "AND rowid IN (%s)" % marks, [pe] + list(rowids)).fetchall()
        except sqlite3.DatabaseError:
            continue
        for (rid,) in rows:
            out.setdefault(int(rid), []).append(pe)
    return out


__all__ = [
    "EXTERNAL_CONTENT_VERSION", "fts_shape", "fts_is_external",
    "fts_insert_chunk", "fts_delete_paper", "fts_delete_chunks",
    "fts_delete_chunk", "fts_indexed_ids", "fts_index_count",
    "fts_probe_phrases",
]
