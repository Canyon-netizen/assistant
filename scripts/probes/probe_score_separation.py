#!/usr/bin/env python3
"""scripts/probes/probe_score_separation.py —— **向量腿的分数分不分得开**（要基线，别只看绝对值）

    PAPER_EMBED_URL=http://127.0.0.1:11434 \
      python3 scripts/probes/probe_score_separation.py --json-out .runtime/score_separation.json

## 为什么要有这个工具

账本 §2.1 有一行 **B 级**结论：「**向量腿能分得开相关与不相关**」
（`top-30` 最低条 **0.6391~0.6939** vs 随机库 p99 **0.5122~0.5709**
⇒ 分离度 **0.123~0.127**）。

⚖⚠⚠ **那个数谁也复算不了**：原来的探针在 `.runtime/` 里（**gitignore 外**）
⇒ ⇒ **下一个会话看不到它** ⇒ ⇒ ⇒ **D37 那一族**（「探针不在仓里 ⇒ 那个数谁也复算不了」）。

⚖ **为什么这条结论重要**：它决定「**向量检索这套东西成不成立**」——
若 top-30 的最低那条落在随机分布里 ⇒ ⇒ 那向量腿只是「按热度排序」⇒ ⇒ **没有语义**。

## ⚖⚠⚠ 本工具的第一版犯过的错（照抄结论的人会重犯）

**只看 top-30 的绝对分数没有意义** ⇒ 必须有**基线**。

⚖⚠ **基线不能用 `rand_max`**：随机样本是从**全库**抽的 ⇒ ⇒
**它本来就含 top-30 的成员**（实测 1 个 / 20,000）⇒ ⇒
`rand_max` **必然 ≥ top-30 最低那条** ⇒ ⇒ 看着像「随机样本赢了 top-30」
⇒ ⇒ ⇒ **只能用分位数**（p99 ≈ 第 200 高，污染 ≤30 个，不影响）。

⚖⚠ **也不能拿「论文级」口径的分布去切「块级」的分布**（账本 §6 的老教训）：
`scripts/papers/relevance_gate.py` 量的是「标题+摘要 vs 查询」，检索比的是**块正文**
⇒ ⇒ ⇒ **一个分布上定出来的阈值，不能搬到另一个分布上用**。

## 口径

* **查询集**：**全仓唯一一份** `scripts/probes/probe_queries.py::PROBE_QUERIES`（**15 条**）
  ⇒ ⇒ 同族的探针只许 import，不许自带字面量
  （守卫：`tests/scripts/test_probe_queries_single_source.py`）。
* **打分**：与生产**同口径**（两侧归一化后点积）⇒ ⇒ 用产品那把尺子
  （`indexer.search.PaperRetriever._embed_query` + `core.embed_codec.unpack_np`）。
* **判据**：**分离度 = TOP30 最低 − RAND p99** ⇒ ⇒ **> 0 ⇒ 分得开**。

## ⚠ 内存

⚠⚠ 本工具把全库向量读进内存（真库 **982,903** 条 × 1024 维 fp32 ⇒ **3.94 GB**）
⇒ ⇒ ⇒ **别和别的重活同时跑**（本轮实测：并发跑其它回填时内存吃紧）。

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
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

# ⚖⚠ **查询集收成唯一一份**（第四十三轮）⇒ ⇒ 本探针**只许 import**，不许自带抄本
from scripts.probes.probe_queries import PROBE_QUERIES  # noqa: E402


def _pct(xs, p):
    s = sorted(xs)
    if not s:
        return float("nan")
    k = min(len(s) - 1, max(0, int(round(p / 100.0 * (len(s) - 1)))))
    return float(s[k])          # ⚠ **必须转成 Python float** ——
                                # ⚠ 否则 numpy 的 float32 进 `json.dumps` 会炸
                                # （⚠⚠ 本轮真踩过：测量跑完了，写 JSON 时 TypeError）


def main() -> int:
    ap = argparse.ArgumentParser(description="向量腿的分数分离度")
    ap.add_argument("--db", default=str(_ROOT / "memory_store" / "papers.db"))
    ap.add_argument("--json-out", default="")
    ap.add_argument("--top", type=int, default=30)
    ap.add_argument("--rand", type=int, default=20000)
    ap.add_argument("--seed", type=int, default=20261015)
    args = ap.parse_args()

    os.environ.setdefault("PAPER_EMBED_URL", "http://127.0.0.1:11434")

    import numpy as np

    from core import embed_codec
    from indexer.search import PaperRetriever

    t0 = time.time()
    retriever = PaperRetriever(db_path=args.db)
    print("[%s] 读全库向量…" % time.strftime("%H:%M:%S"), flush=True)
    conn = sqlite3.connect("file:%s?mode=ro" % args.db, uri=True)
    ids, vecs = [], []
    for cid, blob, dim in conn.execute("SELECT chunk_id, vector, dim FROM embeddings"):
        ids.append(cid)
        vecs.append(embed_codec.unpack_np(blob, int(dim), np))
    conn.close()
    M = np.asarray(vecs, dtype=np.float32)
    n = M.shape[0]
    print("[%s] 向量矩阵 %s（%.2f GB）· 用时 %.1fs"
          % (time.strftime("%H:%M:%S"), M.shape, M.nbytes / 1e9, time.time() - t0),
          flush=True)
    del vecs

    rng = np.random.default_rng(args.seed)
    rand_idx = rng.choice(n, size=min(args.rand, n), replace=False)
    rand_set = set(int(i) for i in rand_idx.tolist())

    res = {}
    for q in PROBE_QUERIES:
        qv = np.asarray(list(retriever._embed_query(q)), dtype=np.float32)
        if not qv.size:
            print("  ⛔ 嵌入为空，跳过 %r" % q)
            continue
        nq = float(np.linalg.norm(qv))
        qv = qv / max(nq, 1e-9)
        S = M @ qv                       # ⚠ 与生产同口径：两边归一化后点积
        top = np.argpartition(-S, args.top)[:args.top]
        top_sorted = top[np.argsort(-S[top])]
        top_scores = sorted(float(S[i]) for i in top_sorted)
        rand_scores = S[rand_idx]
        gap = top_scores[0] - _pct(rand_scores, 99)
        contam = sum(1 for i in top_sorted if int(i) in rand_set)
        res[q] = {
            "top_min": top_scores[0], "top_max": top_scores[-1],
            "rand_p50": _pct(rand_scores, 50), "rand_p90": _pct(rand_scores, 90),
            "rand_p99": _pct(rand_scores, 99), "rand_p999": _pct(rand_scores, 99.9),
            "gap_top_min_minus_rand_p99": float(gap),
            "rand_max_contaminated": float(max(rand_scores)),
            "rand_contamination": contam,
            "top_ids": [int(ids[i]) for i in top_sorted],
        }
        print("  %-46s TOP%d低 %.4f ｜ RAND p99 %.4f ｜ **分离度 %.4f**"
              % (q[:46], args.top, top_scores[0], _pct(rand_scores, 99), gap), flush=True)

    gaps = [v["gap_top_min_minus_rand_p99"] for v in res.values()]
    print("\n" + "=" * 78)
    print("分数分离度（同一模型、同一次比较 · %d 条查询 · %s）"
          % (len(res), time.strftime("%Y-%m-%d %H:%M:%S")))
    print("=" * 78)
    print("%-46s %9s %9s %9s" % ("查询", "TOP30低", "RAND p99", "分离度"))
    for q, d in res.items():
        print("%-46s %9.4f %9.4f %9.4f"
              % (q[:46], d["top_min"], d["rand_p99"], d["gap_top_min_minus_rand_p99"]))
    print("── 分离度：最小 %.4f ｜ 中位 %.4f ｜ 最大 %.4f"
          % (min(gaps), sorted(gaps)[len(gaps) // 2], max(gaps)))
    print("⚠ 判读：**> 0 ⇒ 分得开**（top-30 全都高过 99% 的随机样本）")

    out = {
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "db": args.db, "embed_url": os.environ.get("PAPER_EMBED_URL"),
        "n_vectors": int(n), "top": args.top, "rand": int(len(rand_idx)),
        "seed": args.seed, "queries": len(res),
        "gap_min": min(gaps), "gap_median": sorted(gaps)[len(gaps) // 2],
        "gap_max": max(gaps),
        "per_query": res,
    }
    if args.json_out:
        p = Path(args.json_out)
        if not p.is_absolute():
            p = _ROOT / p
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
        print("写出 %s" % p)
    return 0


if __name__ == "__main__":
    sys.exit(main())
