#!/usr/bin/env python3
"""DPR（daily-paper-reader）论文库 → 本助手 papers.db 导入 CLI。

用法：
    python3 scripts/papers/ingest_dpr.py --dry-run          # 只统计不写库
    python3 scripts/papers/ingest_dpr.py --limit 50         # 先试 50 篇
    python3 scripts/papers/ingest_dpr.py                    # 全量导入
    python3 scripts/papers/ingest_dpr.py --db <path>        # 指定库
    python3 scripts/papers/ingest_dpr.py --dpr-root <path>  # 指定 DPR 根目录
    python3 scripts/papers/ingest_dpr.py --stats            # 打印当前库统计

导入逻辑全部走 `db/dpr_source.py`（`ingest_dpr`），本文件只负责参数、进度、
统计和 dry-run 报告，不重新实现任何入库逻辑。

安全约定：本脚本**只会** INSERT OR IGNORE / UPDATE / DELETE(chunks|chunks_fts)，
不 DROP、不重建、不清库；任何异常都 rollback 后以非零码退出，已有的行原样保留。
重复执行幂等（`ingest_dpr` 内部先删 chunks 再插，papers 用 INSERT OR IGNORE）。
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from core.paths import data_path  # noqa: E402
from db import connect  # noqa: E402
# ⚠⚠ 2026-10-20：「FTS 有几条」问索引自己的账本（`chunks_fts_docsize`）——
#   external content 形状下 `COUNT(*) FROM chunks_fts` 数的是**内容表**的行数。
from db.fts_shape import fts_index_count  # noqa: E402
from db.dpr_source import (  # noqa: E402
    CARD_MIN_CHARS,
    DEFAULT_DPR_ROOT,
    # _CARD_FIELDS 是模块内部常量，这里只为在 dry-run 里说清「缺哪些字段」
    _CARD_FIELDS,
    chunk_source,
    ingest_dpr,
    iter_papers,
    iter_unique_papers,
)

# ⚠ 2026-10-01 修：原来写死相对路径，按**当前工作目录**解析。
# 打包态下 core.paths.data_path 指向 ~/Library/Application Support/ResearchAssistant/，
# 而这个脚本默认写 memory_store/papers.db —— 导入成功，app 照样看不到论文。
# 仍可用 --db 或 PAPERS_DB 环境变量覆盖。
DEFAULT_DB = str(data_path("papers.db"))
PROGRESS_EVERY = 100


# ── 统计 ──────────────────────────────────────────────────────────────────


def _scalar(conn, sql: str, args: Tuple = ()) -> int:
    try:
        return int(conn.execute(sql, args).fetchone()[0])
    except Exception:
        return -1  # 表还没建 / 库是空的


def _db_size_mb(db_path: str) -> float:
    """库文件大小（含 WAL）。"""
    total = 0
    for suffix in ("", "-wal"):
        p = Path(db_path + suffix)
        if p.exists():
            total += p.stat().st_size
    return total / 1048576.0


def _rows(conn, sql: str) -> List[Tuple]:
    try:
        return conn.execute(sql).fetchall()
    except Exception:
        return []


def print_stats(db_path: str) -> None:
    """打印当前论文库统计。"""
    if not Path(db_path).exists():
        print("库不存在：%s（先跑一次导入）" % db_path)
        return
    conn = connect(db_path)
    try:
        dpr = _scalar(conn, "SELECT COUNT(*) FROM papers WHERE meta_json LIKE '%dpr_md%'")
        print("库：%s（%.1f MB）" % (db_path, _db_size_mb(db_path)))
        print("  papers      %d（其中 DPR 来源 %d）" % (
            _scalar(conn, "SELECT COUNT(*) FROM papers"), dpr))
        print("  chunks      %d" % _scalar(conn, "SELECT COUNT(*) FROM chunks"))
        print("  chunks_fts  %d" % fts_index_count(conn))
        emb = _scalar(conn, "SELECT COUNT(*) FROM embeddings")
        print("  embeddings  %d%s" % (emb, "（空 = 纯 FTS，无向量检索）" if emb <= 0 else ""))
        null_year = _scalar(conn, "SELECT COUNT(*) FROM papers WHERE year IS NULL")
        null_abs = _scalar(
            conn, "SELECT COUNT(*) FROM papers WHERE abstract IS NULL OR abstract=''")
        print("  year 为空 %d · abstract 为空 %d" % (null_year, null_abs))
        by_src = _rows(conn, "SELECT source, COUNT(*) FROM papers "
                              "GROUP BY source ORDER BY 2 DESC")
        if by_src:
            print("  按 source：" + " · ".join("%s=%d" % (s or "?", n) for s, n in by_src))
        by_year = _rows(conn, "SELECT year, COUNT(*) FROM papers WHERE year IS NOT NULL "
                               "GROUP BY year ORDER BY year DESC LIMIT 8")
        if by_year:
            print("  按 year（近 8）：" + " · ".join("%s=%d" % (y, n) for y, n in by_year))
    finally:
        conn.close()


# ── dry-run ───────────────────────────────────────────────────────────────


def dry_run(dpr_root: Path, limit: Optional[int] = None) -> Dict[str, int]:
    """只走解析与组卡，不碰数据库。报告：会导入多少 / 跳过多少 / 为什么跳。"""
    t0 = time.time()
    n_files = 0
    for _ in iter_papers(dpr_root):
        n_files += 1
    unique = list(iter_unique_papers(dpr_root))
    if limit is not None:
        unique = unique[:limit]

    ok = 0
    skips: List[str] = []
    card_lens: List[int] = []
    for md_path, meta in unique:
        text = chunk_source(md_path, meta)
        if text:
            ok += 1
            card_lens.append(len(text))
        else:
            missing = [label for key, label in _CARD_FIELDS
                       if not str(meta.get(key) or "").strip()]
            skips.append("%s（缺字段：%s）" % (md_path.name, "、".join(missing) or "无"))
    card_lens.sort()
    median = card_lens[len(card_lens) // 2] if card_lens else 0

    print("dry-run（不写库）：%s" % dpr_root)
    print("  .md 文件        %d" % n_files)
    print("  去重后论文      %d（按 papers.id 折叠 %d 份重复拷贝）"
          % (len(unique), n_files - len(unique)))
    print("  会导入          %d" % ok)
    print("  跳过            %d" % len(skips))
    if skips:
        print("  ── 跳过明细（最多列 20 条）──")
        for s in skips[:20]:
            print("    · %s" % s)
        if len(skips) > 20:
            print("    … 另有 %d 条" % (len(skips) - 20))
    print("  卡片字符数      min=%d median=%d max=%d（阈值 %d，每篇 1 个 chunk）"
          % (card_lens[0] if card_lens else 0, median,
             card_lens[-1] if card_lens else 0, CARD_MIN_CHARS))
    print("  耗时            %.1fs" % (time.time() - t0))
    return {"papers": ok, "skipped": len(skips)}


# ── 真导入 ────────────────────────────────────────────────────────────────


def do_ingest(db_path: str, dpr_root: Path, limit: Optional[int],
              embed: bool) -> Dict[str, int]:
    if not (dpr_root / "docs" / "papers").is_dir():
        print("✗ DPR 根目录没有 docs/papers：%s" % dpr_root, file=sys.stderr)
        sys.exit(2)
    conn = connect(db_path)          # 只 CREATE TABLE IF NOT EXISTS，不动已有数据
    try:
        before = {
            "papers": _scalar(conn, "SELECT COUNT(*) FROM papers"),
            "chunks": _scalar(conn, "SELECT COUNT(*) FROM chunks"),
        }
        size_before = _db_size_mb(db_path)
        print("目标库：%s（%.1f MB，已有 papers %d / chunks %d）"
              % (db_path, size_before, before["papers"], before["chunks"]))
        print("语料源：%s%s" % (dpr_root, "（限 %d 篇）" % limit if limit else ""))
        print("embedding：%s" % ("开（失败自动降级纯 FTS）" if embed else "关（纯 FTS）"))
        print("-" * 60)

        t0 = time.time()
        state = {"n": 0, "t": t0}

        def progress(papers: int, chunks: int, skipped: int) -> None:
            if papers - state["n"] < PROGRESS_EVERY:
                return
            state["n"] = papers
            dt = time.time() - t0
            rate = papers / dt if dt else 0
            eta = (limit - papers) / rate if rate and limit else 0
            print("  已入库 %d/%s 篇 · chunk %d · 跳过 %d · %.1fs（%.1f 篇/秒%s）"
                  % (papers, limit or "?", chunks, skipped, dt, rate,
                     "，预计还要 %.0fs" % eta if eta else ""))

        stats = ingest_dpr(conn, dpr_root=dpr_root, embed=embed, limit=limit,
                           progress=progress)
        elapsed = time.time() - t0
        after = {
            "papers": _scalar(conn, "SELECT COUNT(*) FROM papers"),
            "chunks": _scalar(conn, "SELECT COUNT(*) FROM chunks"),
            "fts": fts_index_count(conn),
        }
        print("-" * 60)
        print("本次：%d 篇 · %d chunk · 跳过 %d · 耗时 %.1fs（%.1f 篇/秒）"
              % (stats["papers"], stats["chunks"], stats["skipped"], elapsed,
                 stats["papers"] / elapsed if elapsed else 0))
        # 源文本本地化必须在导入当场就报出来。这批 .md/.txt 是库能不能脱离
        # DPR 仓库独立活着的唯一凭据 —— 少复制一篇，就有一篇将来打不开原文，
        # 而那要等到用户点开某篇论文时才会发现，那时已经没法追溯是哪次导入漏的。
        loc_n = stats.get("localized", 0)
        miss_n = stats.get("missing_local", 0)
        if loc_n or miss_n:
            print("源文本：已复制进应用目录 %d 篇%s"
                  % (loc_n,
                     "，缺源 %d 篇（跑 doctor_papers.py 看明细）" % miss_n
                     if miss_n else "，缺源 0 篇"))
        print("库内：papers %d（+%d）· chunks %d（%+d）· chunks_fts %d"
              % (after["papers"], after["papers"] - before["papers"],
                 after["chunks"], after["chunks"] - before["chunks"], after["fts"]))
        print("大小：%.1f MB → %.1f MB（+%.1f MB）"
              % (size_before, _db_size_mb(db_path),
                 _db_size_mb(db_path) - size_before))
        if _scalar(conn, "SELECT COUNT(*) FROM embeddings") <= 0:
            print("提示：embeddings 为空 → 现在只有 FTS5 全文检索（按字分词），"
                  "没有向量语义召回；装上 ollama + bge-m3 后重跑本命令即可补向量。")
        return stats
    except Exception as e:
        conn.rollback()
        print("✗ 导入失败已回滚（%s: %s）；库中已有数据未改动。" % (type(e).__name__, e),
              file=sys.stderr)
        sys.exit(1)
    finally:
        conn.close()


def main() -> None:
    ap = argparse.ArgumentParser(
        description="DPR 论文库 → papers.db 导入（幂等，可重复执行）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__)
    ap.add_argument("--db", default=os.environ.get("PAPERS_DB", DEFAULT_DB),
                    help="目标 SQLite 路径（默认 %s）" % DEFAULT_DB)
    ap.add_argument("--dpr-root", default=str(DEFAULT_DPR_ROOT),
                    help="DPR 仓库根目录（含 docs/papers）")
    ap.add_argument("--limit", type=int, default=None, help="只处理前 N 篇（试跑用）")
    ap.add_argument("--dry-run", action="store_true", help="只统计/报告跳过原因，不写库")
    ap.add_argument("--stats", action="store_true", help="打印当前库统计后退出")
    ap.add_argument("--no-embed", action="store_true",
                    help="不调 ollama 算 embedding（等价于强制降级纯 FTS）")
    args = ap.parse_args()

    dpr_root = Path(args.dpr_root).expanduser()
    if args.stats:
        print_stats(args.db)
        return
    if args.dry_run:
        dry_run(dpr_root, args.limit)
        return
    do_ingest(args.db, dpr_root, args.limit, embed=not args.no_embed)


if __name__ == "__main__":
    main()
