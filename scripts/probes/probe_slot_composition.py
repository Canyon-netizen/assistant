#!/usr/bin/env python3
"""scripts/probes/probe_slot_composition.py —— **召回席位**里到底坐着什么（用**产品那把尺子**）

    PAPER_EMBED_URL=http://127.0.0.1:11434 \
      python3 scripts/probes/probe_slot_composition.py --json-out .runtime/slot_seats.json

## 为什么要有这个工具

账本 §2.1 有一行 **B 级**结论：「**「短块占召回席位」是真的，但只污染深检索档**」
（`top_k=10` 短块 **5.38%** vs `top_k=200` **16.17%**）。

⚖⚠⚠ **那个数谁也复算不了**，本轮实测出三件事：

1. **它的探针不在仓里** —— 原来写在 `.runtime/probe_slot_composition.py`
   ⇒ ⇒ **在 gitignore 外** ⇒ ⇒ **下一个会话看不到它**
   ⇒ ⇒ ⇒ **D37 那一族**：「探针不在仓里 ⇒ 那个数谁也复算不了」。
2. **它自带一把尺子** —— 那份探针**自己抄了一份分类规则**
   （2026-10-15 的旧口径）⇒ ⇒ **不是**产品现役的
   `core/chunk_quality.py::classify_chunk` ⇒ ⇒ ⇒
   **D16（`short` 拆成 `heading`/`debris`）与 D27（查询期过滤）之后，它量的是另一个东西**。
3. **它量的是「全库普查 + 席位」两件事** —— 而 §2.1 那行问的是**席位**。

⇒ ⇒ ⇒ 本工具只做**一件事**：**用产品现役的尺子，量召回席位里坐着什么**。

## ⚖⚠ 两个量必须分开读（这是本仓反复栽跟头的地方）

| 量 | 是什么 | 尺子 |
|---|---|---|
| **分类** | 这块**是什么**（正文 / 公式区 / 小节标题 / 残片 / 参考文献 / 空） | `classify_chunk(text, section)` |
| **判决** | 这块**能不能被直接引用** | `is_unquotable(text, section)` |

⚖⚠⚠ **分类 ≠ 能不能被引用** —— 账本 §2.1 里那条「见到 C0 控制字符就算不可读是误杀正文」
（D14）就是这一族：带抽取标记的块**分类上是公式区**，**剥掉标记后是正常散文**。
⇒ ⇒ ⇒ 所以本工具**两个都报**，不许只报一个。

## 口径（不许改，改了就不是同一个数）

* **查询集**：**全仓唯一一份** `scripts/probes/probe_queries.py::PROBE_QUERIES`（**15 条**）
  ⇒ ⇒ 同族的探针只许 import，不许自带字面量
  （守卫：`tests/scripts/test_probe_queries_single_source.py`）。
* **取数**：`indexer.search.PaperRetriever.retrieve(query, top_k=…)`
  ⇒ ⇒ **产品现役那条路**（含 D27 的查询期过滤、参考文献两档、RRF 融合）。
* **分类**：直接用**产品那把尺子** ⇒ ⇒ 探针与产品**不可能各说各话**。

⚠⚠ **为什么不再扫全库 109 万块做普查**：那要 1~2 分钟，而 §2.1 那行问的是**席位**
⇒ ⇒ ⇒ 普查是另一个问题（「库里有多少残骸」⇒ 那是 **D5/D7** 的地盘）⇒ ⇒ **本工具只答席位**。

## 读结果时必须一起看的第三个数

⚖ **`dropped_refs` / `dropped_cites` / `dropped_fragments`** —— 检索腿**剔掉**了多少
⇒ ⇒ 「席位里没有不可引的块」**可能是因为它们在进门之前就被剔了**
⇒ ⇒ ⇒ 所以**剔了多少**与**席上剩什么**必须一起读
⇒ ⇒ ⇒ 那个「不可引 0」是「**剔完之后剩 0**」，不是「没剔过」。

## 只读

⚖ 本工具**只读**打开库（`mode=ro`）⇒ ⇒ 不写库。
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from collections import Counter
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

# ⚖⚠ **查询集收成唯一一份**（第四十三轮）⇒ ⇒ 本探针**只许 import**，不许自带抄本
#   ⇒ ⇒ 守卫：`tests/scripts/test_probe_queries_single_source.py`
from scripts.probes.probe_queries import PROBE_QUERIES  # noqa: E402


def _ro(db: str) -> sqlite3.Connection:
    """只读连接 + 等锁（WAL 下 `mode=ro` 仍可能被写事务阻塞）。"""
    conn = sqlite3.connect("file:%s?mode=ro" % db, uri=True, timeout=30.0)
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def main() -> int:
    ap = argparse.ArgumentParser(description="召回席位的构成（产品现役尺子）")
    ap.add_argument("--db", default=str(_ROOT / "memory_store" / "papers.db"))
    ap.add_argument("--json-out", default="")
    ap.add_argument("--top-k", type=int, nargs="*", default=[10, 200])
    args = ap.parse_args()

    os.environ.setdefault("PAPER_EMBED_URL", "http://127.0.0.1:11434")

    # ⚖ **产品那把尺子**（不是抄本）⇒ ⇒ 探针与产品不可能各说各话
    from core.chunk_quality import classify_chunk, is_unquotable
    from indexer.search import PaperRetriever

    retriever = PaperRetriever(db_path=args.db)
    rows = []
    t0 = time.time()
    for q in PROBE_QUERIES:
        row = {"query": q}
        for k in args.top_k:
            hits = retriever.retrieve(q, top_k=k)
            kinds = Counter()
            unquotable = 0
            for h in hits:
                text = h.get("text") or ""
                section = h.get("section") or ""
                kinds[classify_chunk(text, section)] += 1
                if is_unquotable(text, section):
                    unquotable += 1
            row["top%d" % k] = {
                "n": len(hits),
                "kinds": dict(kinds),
                "unquotable": unquotable,
                # ⚖ 检索腿**自己记账**剔掉了多少 ⇒ ⇒ 与「席上剩什么」一起读
                "dropped_refs": hits[0].get("dropped_refs") if hits else 0,
                "dropped_cites": hits[0].get("dropped_cites") if hits else 0,
                "dropped_fragments": hits[0].get("dropped_fragments") if hits else 0,
            }
            print("  %-44s top_k=%-4d n=%-4d ｜ %s ｜ 不可引 %d"
                  % (q[:44], k, len(hits), dict(kinds), unquotable), flush=True)
        rows.append(row)

    print("\n" + "=" * 78)
    print("召回席位构成（产品现役尺子 · %d 条查询 · %s）"
          % (len(rows), time.strftime("%Y-%m-%d %H:%M:%S")))
    print("=" * 78)
    summary = {}
    for k in args.top_k:
        agg = Counter()
        tot = unq = 0
        for r in rows:
            agg.update(r["top%d" % k]["kinds"])
            tot += r["top%d" % k]["n"]
            unq += r["top%d" % k]["unquotable"]
        tot = max(1, tot)
        print("top_k=%d ｜ 席位 %d" % (k, tot))
        for kind, n in sorted(agg.items(), key=lambda kv: -kv[1]):
            print("   %-12s %6d  (%5.2f%%)" % (kind, n, 100.0 * n / tot))
        short = sum(agg.get(x, 0) for x in ("heading", "debris"))
        print("   ── 短块合计（heading+debris）= %.2f%%" % (100.0 * short / tot))
        print("   ── 不可引（is_unquotable）    = %.2f%%" % (100.0 * unq / tot))
        worst = max(rows, key=lambda r: (
            r["top%d" % k]["kinds"].get("heading", 0)
            + r["top%d" % k]["kinds"].get("debris", 0)) / max(1, r["top%d" % k]["n"]))
        wpct = 100.0 * (worst["top%d" % k]["kinds"].get("heading", 0)
                        + worst["top%d" % k]["kinds"].get("debris", 0)) / max(
                            1, worst["top%d" % k]["n"])
        print("   ── 短块最差那条：%s（%.1f%%）" % (worst["query"][:36], wpct))
        summary[str(k)] = {
            "seats": tot,
            "kinds": dict(agg),
            "short_pct": round(100.0 * short / tot, 2),
            "unquotable_pct": round(100.0 * unq / tot, 2),
            "worst_short": {"query": worst["query"], "pct": round(wpct, 1)},
        }

    out = {
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "db": args.db,
        "embed_url": os.environ.get("PAPER_EMBED_URL"),
        "ruler": "core.chunk_quality.classify_chunk + is_unquotable（产品现役）",
        "queries": len(rows),
        "topks": list(args.top_k),
        "summary": summary,
        "rows": rows,
    }
    if args.json_out:
        p = Path(args.json_out)
        if not p.is_absolute():
            p = _ROOT / p
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
        print("\n写出 %s" % p)
    return 0


if __name__ == "__main__":
    sys.exit(main())
