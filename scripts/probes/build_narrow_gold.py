#!/usr/bin/env python3
"""从真库**自动构造**窄金标检索评测集。

## 为什么必须重造（2026-10-08 实测后的否决）

`benchmarks/baselines/paper_retrieval_eval.py` 的 21 个概念**测不出腿的差异**，
实测三条硬证据（见 `docs/experiments/exp-retrieval-legs.md` §4b）：

1. **金标几乎全部触顶** `GOLD_CAP=60`：12 个概念子集里 **10 个 gold=60**
   ⇒ 每个概念只有 4 个名额（`RAG_TOP_K=4`）而「相关论文」几十到几千篇
   ⇒ precision@4 天花板天然极低，量的不是腿的能力。
2. `benchmark evaluation` **摘要口径 7041 篇 = 全库 38%**
   ⇒ 「相关」在该概念上毫无判别力，而它是子集概念之一。
3. 标题口径下 `data contamination` **0 篇**、`factual consistency` **4 篇**
   ⇒ 直接被 `MIN_GOLD=5` 跳过。

根因：**用词频定义金标**，评的是「这个词多常见」，不是「这篇是否相关」；
而召回给的是「这篇**谈到了** X」，金标要的是「这篇的**主题**是 X」。

## 本文件的做法

从 `papers.title` 里挖 **2–3 gram 专有术语**（跳过停用词边界），
只保留同时满足三条的：

| 条件 | 为什么 |
|---|---|
| 标题 n-gram 频次 20~90 | 低于 20 太稀（`MIN_GOLD` 不满），高于 90 回到「太泛」 |
| 可达集内金标规模 15~60 | 窄区间的意义就在这一层；**必须严格严于频次上界**，见下方注释 |
| 论文**有正文块** | 向量腿 / FTS 腿只能召回有块的论文 |
| 论文**有向量** | 否则 vector 臂在它上面恒 0，测的是覆盖度不是腿 |

⚠ 第三条是本文件与 `paper_retrieval_eval.py` 的关键区别：
后者建标只看词频 ⇒ 金标里混着 92.7% 的 `meta_only` 论文
⇒ 那些论文**任何臂都召不回**（`meta_only` 腿在可达集口径下被排除）
⇒ 命中数天然被压低。

⚠ **本文件不评价 `meta_only` 腿** —— 它只在全库口径下有意义（见文档 §2c）。
⚠ 可达集口径的实验因此**只评 vector / fts / meta 三条**。

用法：
    .venv/bin/python -B scripts/probes/build_narrow_gold.py            # 看概况
    .venv/bin/python -B scripts/probes/build_narrow_gold.py --out f.json # 落盘
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# ⚠ 停用词只用于「**n-gram 的首尾**」过滤：中间的词必须保留
#   （「large reasoning models」中间的 reasoning 是术语的一部分）。
STOP_EDGE = frozenset("""
the a an of for and with to in on by from is are be was were been that this these those
we our us their its it new novel more most can could may might will would shall should
based via towards toward use used using such which who whom whose what when where while
""".split())

# ⚠⚠ 两个区间**不能取齐**，否则规模上界这一层**在数学上恒不可达**。
#
#   ids ⊆「标题含该 ngram 的论文集」 ⇒  len(ids) ≤ freq ≤ MAX_FREQ
#
#   若 MAX_PAPERS == MAX_FREQ，则 `len(ids) <= MAX_PAPERS` **恒真**
#   ⇒ MAX_PAPERS 那一行判据没有任何鉴别力（实测踩到：变异台 M3 实得**绿**）。
#   ⇒ 规模上界必须**严格严于**频次上界，它才有资格筛掉「太泛」的概念。
#
# 取 60 是因为真库当前最大金标规模为 52 ⇒ 调它**不改变**真库评测集内容
# （38 个概念逐一保持），只让这一层从「不可达」变成「可达」。
MIN_PAPERS, MAX_PAPERS = 15, 60      # 金标规模区间（可达集内）
MIN_FREQ, MAX_FREQ = 20, 90          # 标题 n-gram 频次区间（全库）
NGRAM_SIZES = (2, 3)


def _ro(db: Path) -> sqlite3.Connection:
    return sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)


def candidate_terms(titles, counts):
    """标题 2–3 gram，频次落在区间内。"""
    out = []
    for term, n in counts.items():
        if not (MIN_FREQ <= n <= MAX_FREQ):
            continue
        out.append(term)
    return sorted(out)


def build(conn: sqlite3.Connection) -> dict:
    titles = {}
    for pid, t in conn.execute(
            "SELECT id, title FROM papers WHERE title IS NOT NULL"):
        titles[pid] = t or ""

    # 三腿共同可达集：既有正文块又有向量
    reachable = {p for (p,) in conn.execute(
        "SELECT DISTINCT ch.paper_id FROM chunks ch "
        "JOIN embeddings e ON e.chunk_id = ch.id")}

    counts = {}
    for pid, t in titles.items():
        toks = re.findall(r"[A-Za-z][A-Za-z\-]+", t)
        for n in NGRAM_SIZES:
            for i in range(len(toks) - n + 1):
                g = toks[i:i + n]
                if g[0].lower() in STOP_EDGE or g[-1].lower() in STOP_EDGE:
                    continue
                key = " ".join(g).lower()
                counts[key] = counts.get(key, 0) + 1

    gold = {}
    for term in candidate_terms(titles, counts):
        rx = re.compile(r"\b" + r"\s+".join(
            re.escape(w) for w in term.split()) + r"\b", re.I)
        ids = sorted(pid for pid, t in titles.items()
                    if pid in reachable and rx.search(t))
        if MIN_PAPERS <= len(ids) <= MAX_PAPERS:
            gold[term] = ids
    return {"gold": gold, "reachable": len(reachable),
            "papers_total": len(titles),
            "ngram_candidates": sum(1 for n in counts.values()
                                    if MIN_FREQ <= n <= MAX_FREQ)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=str(ROOT / "memory_store" / "papers.db"))
    ap.add_argument("--out", default="")
    args = ap.parse_args()
    db = Path(args.db)
    conn = _ro(db)
    try:
        r = build(conn)
    finally:
        conn.close()
    gold = r["gold"]
    sizes = sorted(len(v) for v in gold.values())
    print("papers 总数            %d" % r["papers_total"])
    print("三腿共同可达集（有块+有向量） %d" % r["reachable"])
    print("标题 n-gram 候选（频次 %d~%d）  %d"
          % (MIN_FREQ, MAX_FREQ, r["ngram_candidates"]))
    print("⇒ 窄金标概念数          **%d**" % len(gold))
    if sizes:
        print("  金标规模 min/中位/max  %d / %d / %d"
              % (sizes[0], sizes[len(sizes) // 2], sizes[-1]))
    if not gold:
        print("❌ 一个概念都没留下 ⇒ 区间设得太窄，先改 MIN/MAX 再谈别的",
              file=sys.stderr)
        return 2
    print("\n规模最大的 12 个：")
    for term, ids in sorted(gold.items(), key=lambda kv: -len(kv[1]))[:12]:
        print("   %-40s %3d 篇" % (term, len(ids)))
    if args.out:
        Path(args.out).write_text(json.dumps(
            {"db": str(db), **r}, ensure_ascii=False, indent=2),
            encoding="utf-8")
        print("\n已落 %s" % args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())