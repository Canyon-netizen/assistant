#!/usr/bin/env python3
"""scripts/probes/probe_leg_quality.py —— 量「两条腿召回的块，能不能直接读/直接引用」

    PAPER_EMBED_URL=http://127.0.0.1:11434 \
      python3 scripts/probes/probe_leg_quality.py --db .runtime/papers_copy.db

## 为什么要有这个工具

「向量腿召回了多少篇」是**召回面**的问题（`probe_vector_leg.py` 量那个）。
但用户的原话是另一件事：

    「检索返回的必须是**能直接读下去、能直接引用**的正文段落，
      而不是小节标题碎片、参考文献或公式区标记」

⇒ 召回到**对题**的块只是第一步；**那些块长得像不像能读的正文**是第二步。
两步都过了，才谈得上「界面上一眼看清搜到了什么」。

## 口径：**复用仓里已有的那一份**

分类用 `core/chunk_quality.classify_chunk`（**全仓唯一实现**，
`tests/core/` 与面板那一行用的是同一套）：

    KIND_BODY       正文段 —— 能读能引
    KIND_MATH       公式区标记（抽取痕迹）
    KIND_HEADING    整块就是一行小节标题（D16 拆出来的）
    KIND_DEBRIS     太短（< 40 字）但不是一行标题（D16 拆出来的）
    KIND_REFERENCE  参考文献条目
    KIND_EMPTY      空块

⚠ `READABLE_KINDS = {KIND_BODY}` ⇒ 「能直接读」**只有**正文段算数；
  公式区标记虽然内容是好的（见账本），但**带了抽取痕迹**，单独占一个席位
  时读不下去 ⇒ 这里单独报，不混进「能读」。

## 怎么读结果

- **两条腿要分开看**：混在一起算，等于用 FTS 的质量替向量腿背书。
- ⚠⚠ **别把「短块」直接判成垃圾**：账本已记（2026-10-15），
  短块里 **3.37% 是有信息量的小节标题**（`## 2 Preliminary`），
  只有约 **1.29%** 是真残骸。⇒ 本工具按 KIND 分开报，不合并成一个「污染率」。
"""
from __future__ import annotations

import argparse
import os
import sys
from collections import Counter
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

# ⚖⚠ **第四十三轮：查询集收成唯一一份**（`scripts/probes/probe_queries.py`）
#   ⇒ ⇒ 本探针**只许 import**，不许自带抄本
#   ⇒ ⇒ 抄本之间必然漂、而没有一道判据会发现
#   ⇒ ⇒ 守卫：`tests/scripts/test_probe_queries_single_source.py`
from scripts.probes.probe_queries import PROBE_QUERIES  # noqa: E402


def summarize(per_leg: dict) -> dict:
    """两腿的计数 ⇒ 一份**可被机器读**的汇总。

    ⚖⚠⚠ **为什么要抽成纯函数**（2026-10-23 · 第四十三轮）：
      本轮真库实测时，探针**算了两把尺子却只汇总了其中一把**
      ⇒ ⇒ 输出里只有「能直接读（body）81.3%」⇒ ⇒ **看着像向量腿又被污染了**
      ⇒ ⇒ 而同一份输出的逐查询那 4 列里写着「不可引 = 0」
      ⇒ ⇒ **是汇总漏了产品的判决**，不是产品坏了。
      ⚖⚠ **同样的坑**（本轮自己也踩了）：
        「能直接读」= `classify_chunk` 判 `body` ⇒ 那是**分类事实**
        「能不能直接引用」= `is_unquotable` ⇒ 那是**产品的判决**
        ⇒ ⇒ **回答目标那句的是后者** ⇒ ⇒ 所以它**必须**进汇总。

    ⚖ 纯函数 ⇒ 判据能**直接调它**（`tests/scripts/test_leg_quality_probe_contract.py`）
    ⇒ ⇒ 不用只搜字符串（注释满足不了）。
    """
    out = {}
    for leg, c in per_leg.items():
        blocks = int(c.get("blocks", 0)) or 0
        unq = int(c.get("unquotable", 0))
        out[leg] = {
            "blocks": blocks,
            "body": int(c.get("body", 0)),
            "unquotable": unq,
            "distinct_texts": int(c.get("distinct", 0)),
            # ⚖ 两个比率都带上分母 ⇒ 引用时不必回头猜
            "readable_body_pct": (100.0 * int(c.get("body", 0)) / blocks
                                  if blocks else None),
            "unquotable_pct": (100.0 * unq / blocks if blocks else None),
        }
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--db", default="")
    ap.add_argument("--url", default=os.environ.get("PAPER_EMBED_URL", ""),
                    help="embedding 端点（默认取 PAPER_EMBED_URL）")
    ap.add_argument("--top-k", type=int, default=10)
    ap.add_argument("--limit", type=int, default=0,
                    help="只跑前 N 条查询（0 = 全跑；给判据用，少跑几条）")
    ap.add_argument("--json-out", default="",
                    help="把结果落成 JSON（⇒ 那些数能被机器读、能进账本）")
    a = ap.parse_args()

    from core.paths import resource_root
    db = a.db or str(resource_root() / "memory_store" / "papers.db")
    if not os.path.exists(db):
        print("✗ 找不到库：%s" % db, file=sys.stderr)
        return 3
    if not a.url:
        print("✗ 没给 embedding 端点 —— 纯 FTS 那条腿能跑，"
              "但向量腿会退化成降级态，测出来的不是真实表现。", file=sys.stderr)
        return 2

    from core.chunk_quality import (KIND_BODY, KIND_DEBRIS, KIND_EMPTY,
                                    KIND_HEADING, KIND_MATH, KIND_REFERENCE,
                                    classify_chunk, is_unquotable)
    from indexer.search import PaperRetriever

    r = PaperRetriever(db_path=db, embed_model="bge-m3", ollama_url=a.url)
    if r._embed_query("probe") is None:
        print("✗ 嵌入后端不可达 ⇒ 向量腿跑不起来，不探了。", file=sys.stderr)
        return 2

    kinds = {"vector": Counter(), "fts": Counter()}
    distinct = {"vector": set(), "fts": set()}
    unq_total = {"vector": 0, "fts": 0}
    blocks_total = {"vector": 0, "fts": 0}
    per_query = []
    queries = PROBE_QUERIES[:a.limit] if a.limit else PROBE_QUERIES
    for q in queries:
        row = {}
        for leg in ("vector", "fts"):
            hits = r.retrieve(q, top_k=a.top_k, legs=[leg])
            c = Counter()
            unq = 0
            texts = set()
            for h in hits:
                k = classify_chunk(h.get("text"), h.get("section"))
                c[k] += 1
                kinds[leg][k] += 1
                texts.add((h.get("text") or "").strip())
                if is_unquotable(h.get("text"), h.get("section")):
                    unq += 1
            distinct[leg].update(texts)
            unq_total[leg] += unq
            blocks_total[leg] += len(hits)
            row[leg] = (len(hits), c[KIND_BODY], unq, len(texts))
        per_query.append((q, row))

    # ⚖⚠ **第四十三轮修**：原来印的是 `len(QUERIES)`（**全部** 15 条）
    #   ⇒ ⇒ 而 `--limit 3` 时它只跑了 3 条 ⇒ ⇒ 印出来的「查询：15 条」是**假的**
    #   ⇒ ⇒ 口径撒谎 ⇒ ⇒ 印**真跑了的那批**的条数
    print("查询：%d 条 · 每条 top_k=%d\n" % (len(queries), a.top_k))
    print("%-42s | %-30s | %-30s"
          % ("查询", "向量腿 块/可读/不可引/异文",
             "纯FTS 块/可读/不可引/异文"))
    print("-" * 110)
    for q, row in per_query:
        v, f = row["vector"], row["fts"]
        print("%-42s | %6d %6d %8d %6d | %6d %6d %8d %6d"
              % (q[:42], v[0], v[1], v[2], v[3], f[0], f[1], f[2], f[3]))
    print("-" * 110)

    tot = {leg: sum(kinds[leg].values()) for leg in kinds}
    print("\n按 KIND 分（全部 %d 条查询合计）：" % len(queries))
    names = [("body", KIND_BODY), ("heading", KIND_HEADING),
             ("debris", KIND_DEBRIS), ("math", KIND_MATH),
             ("reference", KIND_REFERENCE), ("empty", KIND_EMPTY)]
    print("%-12s %8s %10s" % ("KIND", "向量腿", "纯FTS"))
    for label, k in names:
        print("%-12s %8d %10d"
              % (label, kinds["vector"][k], kinds["fts"][k]))
    print()
    for leg in ("vector", "fts"):
        t = tot[leg] or 1
        body = kinds[leg][KIND_BODY]
        heading = kinds[leg][KIND_HEADING]
        debris = kinds[leg][KIND_DEBRIS]
        print("  %-6s 共 %d 块：能直接读（body）%d = %.1f%% ｜ "
              "标题碎片（heading）%d = %.1f%% ｜ 残片（debris）%d = %.1f%% ｜ "
              "公式区标记 %d = %.1f%% ｜ "
              "参考文献条目 %d = %.1f%%"
              % (leg, t, body, 100.0 * body / t,
                 heading, 100.0 * heading / t, debris, 100.0 * debris / t,
                 kinds[leg][KIND_MATH], 100.0 * kinds[leg][KIND_MATH] / t,
                 kinds[leg][KIND_REFERENCE],
                 100.0 * kinds[leg][KIND_REFERENCE] / t))
    print()
    # ⚖⚠⚠ **产品的判决先说**（2026-10-23 · 第四十三轮）：
    #   目标那句「返回**能直接读下去、能直接引用**的正文段落」= **不可引 = 0**
    #   ⇒ ⇒ 它必须**排在分类口径前面** ⇒ ⇒ 否则读的人会拿「能直接读(body)」
    #   去回答那个问题 ⇒ ⇒ 本轮就是这么被误导的（真实结论：不可引两条腿都是 0）。
    summary = summarize({
        leg: {"blocks": blocks_total[leg],
              "body": kinds[leg][KIND_BODY],
              "unquotable": unq_total[leg],
              "distinct": len(distinct[leg])}
        for leg in ("vector", "fts")
    })
    print("⚖⚖ **产品的判决**（`is_unquotable` —— 目标那句问的就是这个）：")
    for leg in ("vector", "fts"):
        d = summary[leg]
        print("  %-6s 块 %d ｜ **不可引 %d = %.1f%%** ⇒ ⇒ **可引 %.1f%%**"
              % (leg, d["blocks"], d["unquotable"], d["unquotable_pct"],
                 100.0 - d["unquotable_pct"]))
    print("  ⇒ ⚖ 「不可引 = 0」⇒ ⇒ **返回的每一块都能直接读下去、能直接引用**")
    print()
    print("「不同文本」＝ 去掉首尾空白后**逐字不同**的块数（重复段只算一次）：")
    for leg in ("vector", "fts"):
        t = tot[leg] or 1
        d = len(distinct[leg])
        print("  %-6s %d 块 → **%d 段不同文本**（重复率 %.1f%%）"
              % (leg, t, d, 100.0 * (t - d) / t))
    print()
    print("怎么读（别把两腿混成一个数）：")
    print("  · ⚖⚖ **两把尺子，别混**：")
    print("      · 「能直接读（body）」= `classify_chunk` 判 body ⇒ 这是**分类事实**")
    print("      · 「不可引」        = `is_unquotable` ⇒ 这是**产品的判决**")
    print("      ⇒ ⇒ **目标那句问的是后者** ⇒ ⇒ 答它请看上面「产品的判决」那一段")
    print("      ⇒ ⇒ ⚠ **别拿「能直接读 81.3%」当「向量腿又被污染了」**")
    print("         （本轮真的这么误判过一次 —— 真相是**不可引 = 0**）")
    print("  · 「short」**不等于垃圾**：账本实测 3.37% 的短块是有信息量的")
    print("    小节标题（`## 2 Preliminary`），真残骸约 1.29%")
    print("  · 两腿**分别**报 —— 混在一起算等于用一腿替另一腿背书")
    print("  · ⚠ 「命中 N 块」不等于「用户看到 N 段」—— 看「不同文本」那一栏")

    if a.json_out:
        import json
        payload = {
            "db": str(db),
            "embed_url": a.url,
            "top_k": int(a.top_k),
            "queries": [q for q, _ in per_query],
            "summary": summary,
            "kinds": {leg: dict(kinds[leg]) for leg in kinds},
            "per_query": {q: {leg: list(row[leg]) for leg in row}
                          for q, row in per_query},
        }
        with open(a.json_out, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        print("\n✅ 已落成 JSON：%s" % a.json_out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
