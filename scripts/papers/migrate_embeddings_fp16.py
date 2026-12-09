#!/usr/bin/env python3
# scripts/papers/migrate_embeddings_fp16.py
#
# 把 embeddings.vector 从 fp32 迁到 fp16，**省向量存储**。
#
# ## ⚠⚠ 实测账：fp16 单独只省 5%，真正的 23.8% 是两个杠杆合起来
#
# 我第一版在这个文件里写的是「fp16 省一半 ⇒ 整库 719→564MB（−21.6%）」。
# **那是错的**，错在只看了 blob 字节数、没看**磁盘上真正省了多少**。
# 实测（真库副本 67395 条 × 1024 维，VACUUM 之后量 `du`）：
#
#     配置                        库体积     embeddings btree
#     fp32 / 4K 页（基线）        686.1 MB    296.3 MB
#     fp16 / 4K 页               651.4 MB    263.9 MB   ← 只省 34.7 MB（−5.1%）
#     fp16 / 8K 页               522.8 MB    175.7 MB   ← 再省 128.6 MB
#
# **为什么 fp16 只省 5%**：blob 从 4096 字节降到 2048 字节，
# 而 SQLite 页是 4096 字节 —— 一行记录（blob + 行头 + dim + model）约 2070 字节，
# **两行塞不进一页**（2×2070 = 4140 > 4096）⇒ 仍然是**每行独占一页**，
# 每页有一半是空的。blob 字节数减半了，**占的页数没减**。
#
# **换 8K 页就回来了**：8192 ÷ 2070 ≈ 3.95 ⇒ 每页塞 3~4 行，
# embeddings 从 263.9 → 175.7 MB。
# ⚠ 这条收益**与 fp16 无关也存在**（fp32 + 8K 页同样能拿），
#   但 fp16 + 8K 页是两者叠加后的最优（实测 686.1 → 522.8 MB，−23.8%）。
#
# ## 为什么可以逐行做、随时中断
# `core/embed_codec` 靠 **`len(blob)` 无歧义区分精度**（dim*4 = fp32 /
# dim*2 = fp16），**没有新增 dtype 列** ⇒
#     · fp32 与 fp16 **同库共存**
#     · 每行独立转换，脚本被 kill 也只是「一部分迁完」，库仍然完全可读
#     · 再跑一次只补剩下的（幂等）
#
# ⚠ 反过来说：**混存期间任何仍用 `len(blob) // 4 == dim` 的读路径
#   都会把 fp16 行当成「维度不符」静默跳过。**
#   读路径已全部接上 codec（indexer/search.py、scripts/papers/score_papers.py、
#   scripts/papers/backfill_embeddings.py），判据见 tests/core/test_embed_codec.py
#   与 tests/indexer/test_search_relaxed.py::test_fp16的向量不被当成维度不符而跳过。
#
# ## ⚠ VACUUM 是必须的，而且**不会自动发生**
# 迁移只把 blob 写小，**文件不会立刻变小** —— 释放的页进 freelist，
# 文件大小原地不动（实测：迁移完 `du` 仍是 686M，freelist 33.2 MB）。
# 要真正还盘必须 VACUUM；本脚本默认**不**替你做（VACUUM 要约等于库大小的
# 临时空间，且会重建全库），要用请显式加 `--vacuum`。
#
# 用法：
#     python3 scripts/papers/migrate_embeddings_fp16.py                          # 预演
#     python3 scripts/papers/migrate_embeddings_fp16.py --apply --backup PATH    # 真写
#     ... --apply --vacuum --page-size 8192 --backup PATH                 # 再还盘
"""把 embeddings.vector 从 fp32 迁到 fp16（可中断、可重复）。"""

import argparse
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import core.embed_codec as codec  # noqa: E402

DEFAULT_MODEL = "bge-m3"


def data_path(rel: str) -> Path:
    return ROOT / "memory_store" / rel


# ───────────────────────── 读现状 ─────────────────────────

def survey(conn: sqlite3.Connection):
    """按精度把行数分桶。返回 (fp32行数, fp16行数, 认不出的行数)。"""
    n32 = n16 = nbad = 0
    for dim, blob in conn.execute("SELECT dim, vector FROM embeddings"):
        if blob is None or not codec.blob_matches_dim(blob, dim):
            nbad += 1
        elif len(blob) == codec.nbytes_for(dim, codec.FP32):
            n32 += 1
        else:
            n16 += 1
    return n32, n16, nbad


def db_size_mb(conn: sqlite3.Connection) -> float:
    pc = conn.execute("PRAGMA page_count").fetchone()[0]
    ps = conn.execute("PRAGMA page_size").fetchone()[0]
    return pc * ps / 1048576.0


# ───────────────────────── 备份 ─────────────────────────

def backup_db(src_path: Path, dst_path: Path) -> None:
    """整库快照。

    ⚠ WAL 模式下直接 `cp` 主文件会**丢掉 -wal 里尚未 checkpoint 的部分**，
      拿到的不是「当时那个库」。必须走 sqlite3 的备份 API。
    """
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect("file:%s?mode=ro" % src_path, uri=True)
    dst = sqlite3.connect(str(dst_path))
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


# ───────────────────────── 主流程 ─────────────────────────

def migrate(db_path: str, batch: int, apply: bool, backup: str = None,
            vacuum: bool = False, page_size: int = None) -> int:
    p = Path(db_path)
    if not p.exists():
        print("✗ 库不存在：%s" % p)
        return 2

    if apply and backup:
        bpath = Path(backup)
        backup_db(p, bpath)
        print("✓ 已备份 → %s" % bpath)

    conn = sqlite3.connect(str(p))
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        size_before = db_size_mb(conn)
        before = survey(conn)
        print("迁移前：%s · 认不出的 %d 条 · 库 %.1f MB"
              % (codec.describe(before[:2]), before[2], size_before))
        if before[2]:
            print("  ⚠ 有 %d 条 blob 长度与自己的 dim 对不上（fp32/fp16 都不是），"
                  "这些行**不会**被迁移，保持原样" % before[2])

        # ⚠⚠ 「没有 fp32 要迁」**不能直接 return**：迁移与 VACUUM 是两件
        #   独立的事。第一版在这里 early-return，于是「已经迁完的库再跑一次
        #   `--vacuum`」会打印「没有 fp32 行要迁」然后 exit 0 —— 命令说做了、
        #   实际一字节没还盘。这是本项目记过的同一族毛病（哑参数）。
        if before[0]:
            t0 = time.time()
            done = 0
            total = before[0]
            cur = conn.execute(
                "SELECT rowid, dim, vector FROM embeddings WHERE vector IS NOT NULL")
            while True:
                rows = cur.fetchmany(batch)
                if not rows:
                    break
                upd = []
                for rowid, dim, blob in rows:
                    if len(blob) == codec.nbytes_for(dim, codec.FP16):
                        continue                  # 已是 fp16，幂等跳过
                    if not codec.blob_matches_dim(blob, dim):
                        continue                  # 认不出，不碰
                    vec = codec.unpack(blob, dim)     # fp32 → list[float]
                    upd.append((codec.pack(vec, codec.FP16), rowid))
                if not upd:
                    continue
                if apply:
                    conn.executemany(
                        "UPDATE embeddings SET vector=? WHERE rowid=?", upd)
                done += len(upd)
                # 每 20 批打一次进度（`done // batch` 才是批号，用 `done` 会
                # 因批大小不同而忽快忽慢）
                if (done // batch) % 20 == 0:
                    print("  已处理 %d/%d（%.0f 条/秒）"
                          % (done, total, done / max(time.time() - t0, 1e-9)))
            if apply:
                conn.commit()
            else:
                conn.rollback()                 # 预演：什么都没写

            after = survey(conn)
            print("迁移%s：%s · 认不出的 %d 条"
                  % ("后" if apply else "预演", codec.describe(after[:2]), after[2]))
            if not apply:
                print("（预演，未写入；要真写加 --apply）")
            else:
                print("✓ fp32→fp16 共 %d 条，耗时 %.1f 秒"
                      % (after[1] - before[1], time.time() - t0))
        else:
            print("没有 fp32 行要迁（可能已经迁完，或库里本来就不是 fp32）")

        if vacuum:
            # VACUUM 本身就是写操作 ⇒ 没有 --apply 就没意义，
            #   这里说破而不是默默跳过。
            if not apply:
                print("⚠ --vacuum 需要 --apply（VACUUM 本身就要写库），本次跳过")
                return 0
            # ⚠⚠ page_size 必须在 **WAL 之外**改：WAL 模式下 `PRAGMA page_size`
            #   静默不生效（实测 8K 被无视，仍是 4096），必须先切 DELETE。
            if page_size:
                conn.execute("PRAGMA journal_mode=DELETE")
                conn.execute("PRAGMA page_size=%d" % int(page_size))
                print("  已请求 page_size=%d，VACUUM 后生效" % page_size)
            conn.execute("VACUUM")
            got_ps = conn.execute("PRAGMA page_size").fetchone()[0]
            if page_size and got_ps != int(page_size):
                print("  ⚠⚠ page_size 仍是 %d —— 要的 %d 没生效，省不到那部分空间"
                      % (got_ps, page_size))
        elif apply:
            print("⚠ 未加 --vacuum：**文件不会变小**。释放的页只进 freelist，"
                  "要真正还盘必须 VACUUM。")

        size_after = db_size_mb(conn)
        print("库体积：%.1f MB → %.1f MB（%+.1f MB，%+.1f%%）"
              % (size_before, size_after, size_after - size_before,
                 100.0 * (size_after - size_before) / size_before))
        if apply and not vacuum:
            print("  （上面这个差值是页数变化，不是磁盘占用；磁盘占用请看 `du`）")
        return 0
    finally:
        conn.close()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", default=None, help="论文库路径（默认真实库）")
    ap.add_argument("--batch", type=int, default=500, help="每批读多少行")
    ap.add_argument("--apply", action="store_true", help="真的写入（默认只预演）")
    ap.add_argument("--backup", default=None, help="写入前的整库备份路径")
    ap.add_argument("--vacuum", action="store_true",
                    help="写完立刻 VACUUM（**这一步才真的还盘**）")
    ap.add_argument("--page-size", type=int, default=None,
                    help="VACUUM 时改成多少字节页（8192 是实测有收益的那个）")
    args = ap.parse_args()

    if args.page_size and not args.vacuum:
        # page_size 只在 VACUUM 里生效 ⇒ 不加 --vacuum 时它是**哑参数**。
        # 哑参数最坏的地方在于「以为生效了」，所以在这里说破。
        print("⚠ --page-size 只在 --vacuum 时生效，本次会被忽略")

    db = args.db or str(data_path("papers.db"))
    return migrate(db, args.batch, args.apply, args.backup,
                   args.vacuum, args.page_size)


if __name__ == "__main__":
    raise SystemExit(main())