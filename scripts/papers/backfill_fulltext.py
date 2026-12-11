#!/usr/bin/env python3
"""给**已经在库里**的 arXiv 论文补正文（全文回填）。

## 为什么需要这个脚本（2026-10-07 实测）

量完占用才发现真正的瓶颈不是空间（679 GB 空闲 / 355 MB 库），
而是**正文覆盖率**：18142 篇里只有 **796 篇（4.4%）**有正文块，
而 arXiv 系的 2929 篇里有 **2145 篇没有**。

能力其实早就有 —— `db.arxiv_source.fetch_fulltexts()` 会节流、重试、
落缓存。但**没有任何驱动拿它去跑那 2145 篇**：
`db/arxiv_pull.py` 只处理「这一轮检索到的」论文，
而那 2145 篇早就不再出现在检索结果里了。

⇒ 「模块写完了 ≠ 产品用上了」的又一个实例。

## 为什么**不**调用 `ingest_arxiv`

`ingest_arxiv` 会 `UPDATE papers SET title=?, abstract=?, ...`。
本脚本手里只有从库里读出来的**残缺** paper 字典（arXiv 检索结果的字段
比库里全），拿它去刷新就是**拿半空数据覆盖权威字段** ——
本仓 2026-10-01 刚踩过同族事故（见 `_meta_json_for` 的 docstring）。

⇒ 本脚本只做两件最小的事：`_replace_chunks()` + 把
  `meta_json.chunk_basis` 记成 `fulltext`。**标题/摘要/作者一个字节都不动。**

## 节流

`fetch_fulltexts` 内部按 arXiv Terms of Use 强制两次请求间隔 ≥3 秒
（违反立刻 429，且要等约 3 分钟恢复）。**实测吞吐约 10 秒/篇**
（含 PDF 下载 + 解析，本机 load average 14+ 的条件下），
2145 篇约 **6–9 小时**。

## 用法

    # 先看会动哪些（不联网、不写库）
    .venv/bin/python scripts/papers/backfill_fulltext.py --dry-run

    # 补前 50 篇（可反复跑；已有正文的会自动跳过）
    .venv/bin/python scripts/papers/backfill_fulltext.py --limit 50

    # 全量（后台，日志落盘）
    .venv/bin/python scripts/papers/backfill_fulltext.py --limit 100000 \
        2>&1 | tee .runtime/fulltext_backfill.log

## 诚实性（这项目的老规矩）

- 失败的篇目**逐个列出 arXiv_id 与原因**，不静默跳过；
- 跑完做**自检**：重新查一遍还有多少篇没正文，把「声称补了 N 篇」
  和「库里实际多了 N 块」摆在一起，对不上就明说；
- 默认**不算向量**（`--embed` 才算）。向量那条腿由
  `scripts/papers/backfill_embeddings.py` 负责，两条腿分开跑、分开验。
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path
from typing import Dict

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.paths import data_root  # noqa: E402
from db.arxiv_source import (  # noqa: E402
    CHUNK_BASIS_API,
    CHUNK_BASIS_FULLTEXT,
    base_arxiv_id,
    fetch_fulltexts,
    _replace_chunks,
)


# ── 选篇：库里 arXiv 论文中，一块都没有的那些 ──────────────────────
#
# ⚠ `source` 在 **`papers.source` 列**里，`meta_json.source` 全表 18142 行
# 都是 NULL（2026-10-07 实测）。我第一版按 `json_extract(meta_json,'$.source')`
# 查，跑出来是「arXiv 论文 **0 篇**」 —— 而十分钟前刚量过是 2929 篇。
# 判据/查询返回 0 而已知事实非 0 时，先怀疑**查询本身**，别急着下结论。
#
# ⚠ `papers.id` 存的是**带版本号**的 id（`2507.16473v1`），
# 而 `fetch_fulltexts` 返回的字典是按**基 id**（`2507.16473`）作键 ——
# 查候选与取正文两处都必须过 `base_arxiv_id()`，否则 0 篇命中。
# ── 口径（唯一一份）：「这篇有正文」≡ `chunk_basis == 'fulltext'` ──
#
# ⚖⚠⚖ **2026-10-23 修正（第四十五轮）**：原来这里的选篇是
# `LEFT JOIN chunks c ON c.paper_id=p.id WHERE c.id IS NULL`
# ⇒ ⇒ 也就是「**一块都没有**的 arXiv 论文」。
# ⚖ 而真库里那 **2,512 篇「只有摘要」的论文每篇都有 1~3 个块**
#   （摘要卡 / tldr 卡）⇒ ⇒ **一篇都选不出来**
# ⇒ ⇒ 配套的自检也是按「**有块**」数「已有正文」⇒ ⇒ 于是对着真库报
#   「arXiv 论文 3749 篇，其中已有正文 3749 篇（**100.0%**）· 待补 **0** 篇」
# ⇒ ⇒ **假绿灯** ⇒ ⇒ D8 那笔债就藏在这个绿灯后面
# ⇒ ⇒ 工具对着 100% 说自己干完了 ⇒ ⇒ 所以「没人拿它去跑那批」。
#
# ⚖⚠ **两处口径必须同一份** ⇒ ⇒ 下面这个表达式被**选篇**与**自检**共用
# ⇒ ⇒ 不许任何一处再写回「有没有块」⇒ ⇒ 判据：
#   `tests/scripts/test_backfill_fulltext_selection.py`（4 条，含真库级那条）
#
# ⚖ `CASE WHEN json_valid(...)` 是**必须的**：`json_extract` 碰上**坏 JSON**
#   会直接**报错**（不是返回 NULL）⇒ ⇒ 而真库的 meta_json 允许是坏 JSON
#   （账本 §6.21 那次「meta_json 损坏不崩」的判据就是为它写的）。
_BASIS_SQL = ("(CASE WHEN json_valid(p.meta_json)=1 "
              "THEN json_extract(p.meta_json,'$.chunk_basis') END)")


#: 待补 = arXiv 论文 **且** `chunk_basis='api'`（**明确标成「只有摘要」的那批**）
#:
# ⚖⚠⚖ **为什么不是「!= 'fulltext'」**（2026-10-23 当场收窄过一次）：
#:   真库里还有 **762 篇 `chunk_basis` 缺失**的 arXiv 论文
#:   ⇒ ⇒ 那是 **legacy DPR 论文**（D5：**44,879 块 · 58.4 块每篇**）
#:   ⇒ ⇒ 它们**读过正文**，只是**没打标记**（那是 **D15**：768 篇缺失，不是「未知取值」）
#:   ⇒ ⇒ 若把它们也卷进来，这条腿就会用 PDF 文本**替换掉**它们的 DPR 卡
#:   ⇒ ⇒ **那就是 D7 的「治本重切」** ⇒ ⇒ 而 D5/D7 **要先拍板**
#:   ⇒ ⇒ ⛔ **拍板前不许跑** ⇒ ⇒ 所以选篇**必须收窄到 `api` 这一档**。
#:
# ⚖ 于是三个档正好把 arXiv 论文分完（真库实测 3,749 = 475 + 2,512 + 762）：
#:   `fulltext` = 有正文 · `api` = **只有摘要**（这条腿管的就是它）· 缺失 = 读过正文但没标记
_BASIS_SQL = ("(CASE WHEN json_valid(p.meta_json)=1 "
              "THEN json_extract(p.meta_json,'$.chunk_basis') END)")

_NEED_FULLTEXT = """
SELECT p.id, p.title, p.meta_json
  FROM papers p
 WHERE p.source = 'arxiv'
   AND %s = 'api'
 ORDER BY p.id
""" % _BASIS_SQL


def select_pending(conn: sqlite3.Connection, limit=None):
    rows = conn.execute(_NEED_FULLTEXT).fetchall()
    return rows[:limit] if limit else rows


def _basis_breakdown(conn: sqlite3.Connection) -> Dict[str, int]:
    """arXiv 论文按 `chunk_basis` 分三档（真库自检要报的三个数）。

    ⚖⚠ **为什么必须把第三档单独报出来**：缺失那一档（真库 762 篇）是
    **读过正文但没打标记**的 legacy DPR 论文 ⇒ ⇒ 它们**不是**「只有摘要」
    ⇒ ⇒ 若只报「有正文 / 总数」，那个覆盖率会**低得离谱**
    ⇒ ⇒ 而若只报「有正文 / 待补」，又会**看起来已经补完了** ⇒ ⇒ 三个数一起报。
    """
    rows = conn.execute(
        "SELECT CASE WHEN %s = 'fulltext' THEN 'fulltext' "
        "            WHEN %s = 'api' THEN 'api' ELSE 'unmarked' END AS b, "
        "       COUNT(*) FROM papers p WHERE p.source='arxiv' GROUP BY b"
        % (_BASIS_SQL, _BASIS_SQL)).fetchall()
    out = {"fulltext": 0, "api": 0, "unmarked": 0}
    for b, n in rows:
        out[str(b)] = int(n)
    return out


def _current_stats(conn: sqlite3.Connection):
    """(arXiv 总数, 已有正文的 arXiv 数) —— 自检的两端都要用到。

    ⚖⚠⚖ **口径与选篇同一份**（2026-10-23 改）：「已有正文」= `chunk_basis='fulltext'`
    ⇒ ⇒ 原来这里数的是「**有块的**」⇒ ⇒ 摘要卡块被当成了正文块
    ⇒ ⇒ 自检于是报「100% 完成」⇒ ⇒ **那是个假绿灯**。
    """
    total = conn.execute(
        "SELECT COUNT(*) FROM papers WHERE source='arxiv'"
    ).fetchone()[0]
    done = conn.execute(
        "SELECT COUNT(*) FROM papers p WHERE p.source='arxiv' AND %s = 'fulltext'"
        % _BASIS_SQL).fetchone()[0]
    return total, done


def _mark_basis(conn: sqlite3.Connection, pid: str, basis: str) -> None:
    """只改 meta_json.chunk_basis，其余字段读出来原样写回。"""
    raw = conn.execute("SELECT meta_json FROM papers WHERE id=?",
                       (pid,)).fetchone()
    try:
        meta = json.loads(raw[0] or "{}") if raw else {}
    except (TypeError, ValueError):
        meta = {}
    if meta.get("chunk_basis") == basis:
        return
    meta["chunk_basis"] = basis
    conn.execute("UPDATE papers SET meta_json=? WHERE id=?",
                 (json.dumps(meta, ensure_ascii=False), pid))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--db", default="", help="目标库（默认 <data_root>/papers.db）")
    ap.add_argument("--limit", type=int, default=50,
                    help="本次最多补几篇（默认 50；0 = 不限）")
    ap.add_argument("--batch", type=int, default=25,
                    help="每批多少篇（批间提交，便于中断续跑）")
    ap.add_argument("--embed", action="store_true",
                    help="同时算向量（默认不算：向量那条腿由 "
                         "backfill_embeddings.py 负责）")
    ap.add_argument("--dry-run", action="store_true",
                    help="只列出将处理的篇目，不联网、不写库")
    ap.add_argument("--json", action="store_true", help="输出机器可读报告")
    args = ap.parse_args()

    db_path = Path(args.db) if args.db else data_root() / "papers.db"
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        total, done_before = _current_stats(conn)
        pending = select_pending(conn, args.limit or None)
        bk = _basis_breakdown(conn)

    def log(msg):
        if not args.json:
            print(msg, flush=True)

    log("库 %s" % db_path)
    log("arXiv 论文 %d 篇 = 有正文（`chunk_basis='fulltext'`）**%d**"
        " + 只有摘要（`'api'`）**%d** + 未标档（缺失）**%d**"
        % (total, bk["fulltext"], bk["api"], bk["unmarked"]))
    log("待补 %d 篇（口径：`chunk_basis='api'` ⇒ ⇒ **只管「只有摘要」那一档**）"
        % len(pending))

    if args.dry_run:
        log("--- dry-run：以下只是候选，不联网不写库 ---")
        for pid, title, _ in pending[:20]:
            log("  %s  %s" % (pid, (title or "")[:60]))
        if len(pending) > 20:
            log("  … 还有 %d 篇" % (len(pending) - 20))
        return 0

    if not pending:
        log("没有待补的篇目。")
        return 0

    # ── 安全网：改库前必须有可回滚的备份（2026-10-23 · D62 那一族）────────
    #
    # ⚖⚠⚠ **这个脚本本来是「没安全网」的那一批**（第四十五轮实测时才发现）：
    #   它 `DELETE` 掉一篇论文的全部块 ⇒ ⇒ 万一抓回来的正文有问题
    #   ⇒ ⇒ **没有回退的办法** ⇒ ⇒ 「不可用就不许改库」那条规矩在这儿是空的。
    #
    # ⚖ **不许裸拷主文件** —— WAL 库上那份「备份」**可能是空壳**
    # ⇒ ⇒ 统一走 `db.backup.safe_backup`（**唯一**那份策略）
    # ⇒ ⇒ 备份不可用 ⇒ **不许**继续改库（没有安全网就不许动真库）
    from db.backup import safe_backup
    bak = db_path.with_name(db_path.name + ".bak-fulltext-%s"
                             % time.strftime("%Y%m%d-%H%M%S"))
    if bak.exists():
        log("✗ 拒绝执行：备份路径已存在，不覆盖 —— %s" % bak)
        return 3
    bak.parent.mkdir(parents=True, exist_ok=True)
    if safe_backup(str(db_path), bak) is None:
        log("✗ 拒绝执行：安全备份不可用（详见 stderr）⇒ ⇒ 没有安全网就不许改库")
        return 3
    log("  已备份 → %s" % bak)

    from db import connect
    conn = connect(str(db_path), ensure_schema=True)
    t0 = time.time()
    got_text = chunks_written = 0
    failures: list = []
    attempted = 0

    for i in range(0, len(pending), args.batch):
        batch = pending[i:i + args.batch]
        papers = [{"arxiv_id": pid, "title": title} for pid, title, _ in batch]
        attempted += len(batch)

        # 节流/重试/缓存全在 fetch_fulltexts 里，不在这里重造一遍
        texts, summary = fetch_fulltexts(papers, dest_root=None)
        for e in summary.get("errors", []):
            failures.append(e)

        for pid, title, _ in batch:
            text = texts.get(base_arxiv_id(pid)) or texts.get(pid)
            if not text or not str(text).strip():
                continue
            n = _replace_chunks(conn, pid, str(text), args.embed, body_grade="body")
            _mark_basis(conn, pid, CHUNK_BASIS_FULLTEXT)
            chunks_written += n
            got_text += 1

        conn.commit()
        dt = time.time() - t0
        rate = dt / max(attempted, 1)
        log("  %d/%d 篇 · 有正文 %d · 失败 %d · 写入块 %d · %.1fs（%.1f 秒/篇）"
            % (attempted, len(pending), got_text, len(failures),
               chunks_written, dt, rate))

    # ── 自检：声称的和实际的必须能对上 ────────────────────────────
    total_after, done_after = _current_stats(conn)
    gained = done_after - done_before
    log("")
    log("=== 自检 ===")
    log("有正文的 arXiv 论文：%d → %d（+%d）" % (done_before, done_after, gained))
    log("写入块数            ：%d" % chunks_written)
    log("声明有正文 / 实际有：%d / %d" % (got_text, gained))
    log("覆盖率              ：%.1f%% → %.1f%%"
        % (100.0 * done_before / max(total_after, 1),
           100.0 * done_after / max(total_after, 1)))

    if got_text != gained:
        log("⚠️ 声称 %d 篇与实际 %d 篇**对不上** —— 不要相信「跑完了」"
            % (got_text, gained))

    if failures:
        log("")
        log("=== 失败 %d 篇（逐条列出，不静默跳过）===" % len(failures))
        for e in failures[:40]:
            log("  %s：%s" % (e.get("arxiv_id"), e.get("error")))
        if len(failures) > 40:
            log("  … 还有 %d 篇" % (len(failures) - 40))

    remaining = conn.execute(_NEED_FULLTEXT).fetchall()
    log("")
    log("还剩 %d 篇没正文（重复跑本脚本即可续跑）" % len(remaining))

    if args.json:
        print(json.dumps({
            "attempted": attempted,
            "with_fulltext": got_text,
            "chunks_written": chunks_written,
            "gained": gained,
            "failures": failures,
            "remaining": len(remaining),
            "ok": got_text == gained and not failures,
        }, ensure_ascii=False, indent=2))

    return 0 if (got_text == gained and not failures) else 1


if __name__ == "__main__":
    sys.exit(main())