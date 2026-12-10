#!/usr/bin/env python3
"""给「有摘要但没有块」的论文补切摘要块 + 向量化。

## 为什么需要（2026-10-08 真库实测）

    论文 18698 · 有块 1368 · **无块 17330**
    其中 17322 篇**有摘要**（平均 1381 字），却一块都没有

⚠ 更糟的是**声明与实际不符**：`chunk_basis = 'api'` 的 17330 篇
**声称切过块，实际零块**（同批只有 547 篇真有）。这批论文的语义腿
（近义 / 跨语言匹配）因此是缺的 —— 它们的向量腿压根不存在，
不是「覆盖不足」而是「没开始」。

## 为什么复用 `_replace_chunks`，但提交责任在本脚本
⚠⚠ 不要再写「`_replace_chunks` 内部每篇自己 `conn.commit()`，所以断点续跑
天然成立」—— **那句话是错的**（2026-08 实测证伪）：那个函数 216–269 行
**没有 commit**，提交责任在调用方 `ingest_arxiv`。

    实测（同一连接 vs 另一只读连接对照）：
        同连接 chunks 52471 · 另连接 52470   ⇒ 写了但没提交

进程退出时 Python 回滚，而日志照报「成块 N 篇」⇒ **数据全部消失**。
⇒ 所以下面每篇**显式 `conn.commit()`**，断点续跑是靠 commit 建立的，
  不是靠被调函数的内部行为。

⚠ 断点续跑本身仍然免费：重跑时「有块的论文」自动被 `NOT EXISTS` 跳过。

⚠ **实测：逐篇比批量快**（逐篇 0.82 秒/篇 vs 批量 1.43 秒/条）
⇒ 走逐篇，不要自作聪明改批量。

## 成本（2026-10-08 在本机实测，**别当常数**）

    17322 篇 × 约 0.82 秒 ≈ **3.5–4 小时**

⚠ 我曾按 CLAUDE.md 里「4.24 块/s」估成 68 分钟，**错了 3.5 倍** ——
那个 4.24 块/s 是**全文块**（3000+ 字符）回填时的速度，摘要块完全不同。
⚠ 又一次栽在「拿旧记录当本次实测」。
⚠⚠ 我还一度归因「两个 llama-server 抢 CPU」，实测单实例反而更慢
（0.70 vs 0.80 条/s）⇒ **那个因果是编的**。

用法：
    python3 scripts/papers/backfill_abstract_chunks.py --limit 50     # 小批试跑
    python3 scripts/papers/backfill_abstract_chunks.py                # 跑到完
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))

from db.arxiv_source import chunk_basis_text, _replace_chunks  # noqa: E402

DEFAULT_DB = _ROOT / "memory_store" / "papers.db"
BATCH = 200          # 每批重新查一次「还剩多少」，让断点续跑保持准


def _剩多少(conn) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM papers p "
        "WHERE NOT EXISTS(SELECT 1 FROM chunks ch WHERE ch.paper_id = p.id) "
        "  AND p.abstract IS NOT NULL AND trim(p.abstract) <> ''").fetchone()[0]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", type=Path, default=DEFAULT_DB)
    ap.add_argument("--limit", type=int, default=0, help="0 = 跑到完")
    ap.add_argument("--max-consecutive-failures", type=int, default=8,
                    help="连败到这条数就退出（默认 8）—— 后端没了就别白跑")
    args = ap.parse_args()

    conn = sqlite3.connect(str(args.db))
    conn.row_factory = sqlite3.Row

    剩 = _剩多少(conn)
    print("待补：%d 篇（跑之前已完成的自动跳过）" % 剩, flush=True)
    if not 剩:
        print("✓ 没有要补的")
        return 0

    已处理 = 已成块 = 失败 = 连败 = 0
    t0 = time.time()
    while True:
        rows = conn.execute(
            "SELECT p.id, p.title, p.abstract FROM papers p "
            "WHERE NOT EXISTS(SELECT 1 FROM chunks ch WHERE ch.paper_id = p.id) "
            "  AND p.abstract IS NOT NULL AND trim(p.abstract) <> '' "
            "ORDER BY p.id LIMIT ?", (BATCH,)).fetchall()
        if not rows:
            break
        for r in rows:
            if args.limit and 已处理 >= args.limit:
                break
            try:
                text, _ = chunk_basis_text(
                    {"title": r["title"], "abstract": r["abstract"]}, None)
                if _replace_chunks(conn, r["id"], text, embed=True, body_grade="abstract_only") > 0:
                    # ⚠⚠⚠ **必须验向量真的产出了**，不能只看「块插进去了」。
                    #   `_replace_chunks` 在 embedding 不可用时会**降级为纯 FTS
                    #   继续插块**（打一行 warn，不抛异常）—— 实测过。
                    #   ⇒ 若只信返回值：后端一死，每篇都会「成功」插出**没有
                    #     向量的块**，而它们下次就不再出现在「无块」查询里
                    #     ⇒ **永远补不上向量**，且从外面看一切正常
                    #     （这正是本项目反复治的那族：跑完了 ≠ 达标）。
                    #   ⇒ 这里逐篇反查向量；缺向量就**把这篇的块删掉**，
                    #     让它回到「未处理」状态，等后端回来重跑。
                    有向量 = conn.execute(
                        "SELECT COUNT(*) FROM chunks c "
                        "JOIN embeddings e ON e.chunk_id = c.id "
                        "WHERE c.paper_id = ?", (r["id"],)).fetchone()[0]
                    if 有向量:
                        已成块 += 1
                        连败 = 0
                        # ⚠⚠⚠ **必须在这里 commit** —— 这条是本脚本修过
                        #   的**最严重**一个缺陷。
                        #
                        #   `db/arxiv_source.py::_replace_chunks` 里
                        #   **没有 `conn.commit()`**（提交责任在调用方
                        #   `ingest_arxiv`）。我原先在 docstring 里写
                        #   「它内部每篇自己 commit ⇒ 断点续跑天然成立」
                        #   —— **那是凭印象写的，没读到底**。
                        #
                        #   实测（同一连接 vs 另一连接对照）：
                        #       同连接 chunks 52471 · 另连接 52470
                        #   ⇒ **写了但没提交**；进程退出时 Python 回滚，
                        #   而脚本日志仍报「成块 N 篇」，**数据全部消失**。
                        #
                        #   ⚠ 更恶劣的是它一度**看起来是对的**：
                        #   第一、三轮跑到后端死 → 连败 → 走进下面那个
                        #   「回滚无向量块」分支 → 该分支里的 `conn.commit()`
                        #   **顺手把整个挂起事务一起提交了** ⇒ 数据碰巧进去。
                        #   于是「碰巧提交」掩盖了「从来没提交」。
                        conn.commit()
                    else:
                        conn.execute("DELETE FROM chunks WHERE paper_id=?", (r["id"],))
                        conn.commit()
                        失败 += 1
                        连败 += 1
                        if 失败 <= 5:
                            print("  ⚠ %s 块插入了但**没有向量**（后端不可用？）"
                                  "⇒ 已回滚这篇的块，等后端回来重跑"
                                  % r["id"][:24], flush=True)
                else:
                    连败 += 1
            except Exception as exc:                # noqa: BLE001
                # ⚠ 单篇失败**不中断整批** —— 17322 篇里有一篇坏文件
                #   不该让剩下几千篇永远补不上。
                失败 += 1
                连败 += 1
                if 失败 <= 5:
                    print("  ⚠ %s 失败：%s" % (r["id"][:24], str(exc)[:70]),
                          flush=True)
            已处理 += 1

            # ⚠⚠⚠ **连败就停** —— 这一条是本脚本最要紧的健壮性。
            #   后端随会话/重启消失（CLAUDE.md 实测过两次），而
            #   `_replace_chunks` 每篇都要 embedding ⇒ 后端一死，
            #   **每一篇都会失败**。若继续跑，它会把剩下几千篇
            #   全部 all-fail，白占几个小时且一条数据也补不上。
            #   ⇒ 连败到上限就退出，等后端回来重跑（断点续跑是免费的）。
            if 连败 >= args.max_consecutive_failures:
                print("\n✗ 连续失败 %d 次 —— **后端多半已经不在了**"
                      % 连败, flush=True)
                print("  停止。已成功的 %d 篇都已提交，重跑本脚本会从那里继续。"
                      % 已成块)
                print("  先起后端再重跑（沙箱内只能手动起，见 CLAUDE.md）。")
                return 3

            if 已处理 % 25 == 0:
                dt = time.time() - t0
                print("  %5d/%d · 成块 %d · 失败 %d · %.2f 秒/篇 · 剩约 %.0f 分钟"
                      % (已处理, 剩, 已成块, 失败, dt / 已处理,
                         (剩 - 已处理) * dt / 已处理 / 60), flush=True)
        if args.limit and 已处理 >= args.limit:
            break

    print("\n完成：处理 %d · 成块 %d · 失败 %d · 耗时 %.1f 分钟"
          % (已处理, 已成块, 失败, (time.time() - t0) / 60))
    print("复核：还剩 %d 篇（重跑本脚本会从这里继续）" % _剩多少(conn))
    return 0


if __name__ == "__main__":
    sys.exit(main())