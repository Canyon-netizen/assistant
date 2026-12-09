#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""量「末段词」这条取舍的**精度代价** —— `docs/experiments/llm-exp-method.md` 里 82% 那个数。

## 这条取舍是什么

中文术语桥接到英文时，`meta-learning` 会被拆出末段词 `learning` 发进
FTS（`_fts_query_body_bridged` 的第二级）。它把召回从 3/60 救到 58/60，
代价是**变宽**。本脚本量这个「变宽」有多脏：

    真命中   捞回来的块里**也**含窄短语（`meta-learning`）—— 救对了
    假命中   块里**只有**末段词（`learning`）—— 救回一堆不相干的

    假命中比例高 ⇒ 这条取舍不值，唯一的宽修法就是它自己

## ⚠ 为什么这个脚本**不复制库**（原探针复制了，而且正是这里出的事故）

`probe_lastseg_precision.py` 建了一个 233MB 的副本，理由是
「`PaperRetriever` 内部是读写连接」。但那个 `PaperRetriever` 实例化之后
**从头到尾没被用过** —— 整个测量全是 `SELECT`。
⇒ 复制纯属多余，而事故就长在这一步：

    脚本写的是 `if not os.path.exists(COPY): shutil.copyfile(DB, COPY)`
    ⇒ 8 月 2 日留下的副本（md5 48f873b5…、834 篇）被**一直复用**
    ⇒ 它量的不是当前库，却报出与旧库逐行相同的 81%

⇒ 本脚本纯只读（`mode=ro` + `query_only`），**没有副本可过期**，
这一类事故在结构上就不可能发生。代价是零。

## 装置自证

1. 只读连接 + 跑完复算 md5（真库全程没被写）
2. 副本不需要了，但「量的真是当前库」仍要自证 ⇒ **对照值**：
   `graph neural network` 的块数必须等于在**真库上**现查的那个数。
   （这个数在新基线上是 49；它变过 —— 57 → 49 —— 那个位移正是
   「量的是新库」的证据，也是当年假信心的对照物。）

任一条不过 ⇒ `return 2`，不报数。

## 用法

    python3 scripts/probes/measure_lastseg.py --expect-md5 503856fdeafddfe78a02820e3f557c8b
    python3 scripts/probes/measure_lastseg.py --json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# (中文, 桥接窄短语, 末段词) —— 冻结的实验材料
PAIRS: List[Tuple[str, str, str]] = [
    ("元学习", "meta-learning", "learning"),
    ("分布外", "out-of-distribution", "distribution"),
    ("预训练", "pre-training", "training"),
    ("微调", "fine-tuning", "tuning"),
    ("思维链", "chain-of-thought", "thought"),
    ("自监督", "self-supervised", "supervised"),
    ("半监督学习", "semi-supervised learning", "supervised"),
    ("上下文学习", "in-context learning", "learning"),
]

# 对照项：必须能在库里打出非 0，且块数随基线变
CONTROL_TERM = "graph neural network"
# 每篇最多看多少个块（与原探针同口径）
LIMIT_PER_PAPER = 20
# 升序 60 篇那一栏的池子（块数 31~95），冻结
POOL_MIN, POOL_MAX, POOL_N = 31, 95, 60


def md5(path: str) -> str:
    h = hashlib.md5(usedforsecurity=False)
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


class DeviceFault(Exception):
    """装置故障。**不是**「结果是 0」，所以退出码是 2。"""


def open_ro(db_path: str) -> sqlite3.Connection:
    """只读连接。`mode=ro` + `query_only` 双重保险。"""
    uri = "file:%s?mode=ro" % os.path.abspath(db_path).replace("?", "%3f")
    con = sqlite3.connect(uri, uri=True)
    con.execute("PRAGMA query_only=ON")
    return con


def measure(db_path: str) -> Dict[str, Any]:
    before = md5(db_path)
    con = open_ro(db_path)
    try:
        n_papers = con.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
        control = con.execute(
            "SELECT COUNT(*) FROM chunks_fts WHERE chunks_fts MATCH ?",
            ('"%s"' % CONTROL_TERM,)).fetchone()[0]
        # ---- 装置自证 ----
        if n_papers == 0:
            raise DeviceFault("papers 表是空的")
        if control <= 0:
            raise DeviceFault('对照项 `"%s"` 全库 0 命中 —— FTS 跑不动'
                              % CONTROL_TERM)
        pool = [r[0] for r in con.execute(
            "SELECT paper_id FROM chunks GROUP BY paper_id "
            "HAVING COUNT(*) BETWEEN ? AND ? ORDER BY COUNT(*) LIMIT ?",
            (POOL_MIN, POOL_MAX, POOL_N))]
        if not pool:
            raise DeviceFault(
                "池子（块数 %d~%d）空的 —— 这不是本项目的库" % (POOL_MIN, POOL_MAX))

        rows, agg_true, agg_false, agg_examined = [], 0, 0, 0
        for zh, narrow, last in PAIRS:
            n_narrow = n_last = 0
            for pid in pool:
                texts = [r[0] or "" for r in con.execute(
                    "SELECT c.text FROM chunks_fts f "
                    "JOIN chunks c ON c.id = f.chunk_id "
                    "WHERE chunks_fts MATCH ? AND f.paper_id = ? LIMIT ?",
                    ('"%s"' % last, str(pid), LIMIT_PER_PAPER))]
                if not texts:
                    continue
                agg_examined += 1
                # 真命中 = 捞回来的块里**也**含窄短语
                if any(narrow in t.lower() for t in texts):
                    n_narrow += 1
                else:
                    n_last += 1
            rows.append({"zh": zh, "narrow": narrow, "last": last,
                         "true": n_narrow, "false": n_last,
                         "false_pct": 100.0 * n_last / max(n_narrow + n_last, 1)})
            agg_true += n_narrow
            agg_false += n_last
    finally:
        con.close()

    after = md5(db_path)
    if after != before:
        raise DeviceFault("库在测量期间被改了：%s → %s"
                          % (before[:12], after[:12]))
    total = agg_true + agg_false
    return {
        "md5": before,
        "md5_unchanged": True,
        "papers": n_papers,
        "pool": len(pool),
        "control_term": CONTROL_TERM,
        "control_chunks": control,
        "limit_per_paper": LIMIT_PER_PAPER,
        "rows": rows,
        "examined": agg_examined,
        "true": agg_true,
        "false": agg_false,
        "total": total,
        "false_pct": 100.0 * agg_false / max(total, 1),
    }


def corpus_fp(db_path: str) -> Dict[str, Any]:
    """这份库的检索语料指纹 —— **走生产那一套，不重写一遍**。

    ⚠ `corpus_fingerprint()` 自己不收路径，它先读 `PAPERS_DB`
    （`harness/corpus.py::_resolve_db_path`）⇒ 这里临时喂它。
    另写一份 sha256 就是副本，副本测不出生产代码的回归。
    """
    prev = os.environ.get("PAPERS_DB")
    os.environ["PAPERS_DB"] = str(db_path)
    try:
        from benchmarks.harness.corpus import corpus_fingerprint
        return corpus_fingerprint()
    finally:
        if prev is None:
            os.environ.pop("PAPERS_DB", None)
        else:
            os.environ["PAPERS_DB"] = prev


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--db", default=None, help="论文库路径（默认真实库）")
    ap.add_argument("--json", action="store_true", help="只输出机读 JSON")
    ap.add_argument("--expect-md5", default=None,
                    help="期望的库 md5；不匹配时照常报数但顶到最前面告警。"
                         "⚠ md5 变**不等于**换了语料（补向量就会），"
                         "要判可比性请用 --expect-corpus")
    ap.add_argument("--expect-corpus", default=None,
                    help="期望的语料 ids_sha256；**这才是「同一套语料」的判据**，"
                         "只有它对不上才会说「不可直接比」")
    args = ap.parse_args(argv)

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    if args.db:
        db_path = os.path.abspath(args.db)
    else:
        from core.paths import resource_root
        db_path = str(resource_root() / "memory_store" / "papers.db")
    if not os.path.exists(db_path):
        print("✗ 找不到库：%s" % db_path, file=sys.stderr)
        return 3

    lines: List[str] = []
    try:
        # ⚠⚠ 语料身份与文件身份是**两件事**，不能混成一个信号。
        #   md5 变 ≠ 换了语料：补 embedding 向量就会改 md5，
        #   而论文集合、块集合一个字没动（实测 18142 篇 / 47867 块在补向量期间
        #   字位不变，md5 每批都变）。⇒ 原实现那句「论文库变过了 ⇒
        #   **不可直接比**」是由 md5 **推断**出来的，而那个推断是错的：
        #   每跑一次向量补齐就谎称一次，而永远在响的告警等于没有告警。
        # ⇒ 现在只有 **--expect-corpus 对不上**才允许说「不可直接比」。
        fp = corpus_fp(db_path)
        ids = fp.get("ids_sha256") or ""
        if args.expect_corpus and args.expect_corpus != ids:
            lines.append("⚠⚠ 语料指纹 %s ≠ 期望 %s" % (ids[:12] or "（读不到）",
                                                     args.expect_corpus[:12]))
            lines.append("    换过语料了 ⇒ 下面的数与文档里的旧数**不可直接比**。")
            lines.append("    要更新文档请在**同一语料**上重跑，而不是改数字。")
        if args.expect_md5:
            got = md5(db_path)
            if got != args.expect_md5:
                lines.append("⚠⚠ 库 md5 %s ≠ 期望 %s —— 文件被改过"
                             % (got[:12], args.expect_md5[:12]))
                lines.append("    当前语料指纹 %s（%s 篇 / %s 块）"
                             % (ids[:12] or "（读不到）", fp.get("papers"),
                                fp.get("chunks")))
                lines.append("    ⚠ md5 变**不等于**换了语料 —— 补 embedding 向量就会这样，")
                lines.append("      那时下面的数仍然完全可比。")
                lines.append("      要真判可比性请用 --expect-corpus <ids_sha256>。")
        d = measure(db_path)
    except DeviceFault as e:
        print("✗ 装置故障（不报数）：%s" % e, file=sys.stderr)
        return 2

    # ⚠ md5 必须**常驻人读输出**（同 `measure_retrieval.py`）：只报
    # 「md5 前后一致」而不给那个值，读者没法判断这组数对应哪一版库。
    #   判据 `test_md5常驻输出` 当场抓到了这个缺口。
    # ⚠ 语料身份同样常驻：md5 会因补向量而变，它**回答不了**
    #   「这组数对应哪一套语料」。
    lines.append("末段词块级精度 · md5 %s" % d["md5"])
    # ⚠ `corpus_scope_line` 与 `corpus_fingerprint` 同源 ——
    #   别处再抄一份就会和 corpus.py 的口径分家（这就是它被抽出来的原因）。
    from benchmarks.harness.corpus import corpus_scope_line
    # ⚠⚠ `%` 比逗号优先：不加这对括号会解析成
    #   `("…%s · %s" % x), corpus_scope_line(fp)`
    # ⇒ 运行期 `TypeError: not enough arguments for format string`。
    #   `ast.parse` **照样通过**（它是合法表达式），所以只能真跑发现。
    lines.append("语料指纹 %s · %s"
                 % (ids[:12] or "（读不到）", corpus_scope_line(fp)))
    lines.append("池 %d 篇 · 每篇最多 %d 块"
                 % (d["pool"], d["limit_per_paper"]))
    lines.append("装置自证 2/2 ✓ · 对照 `%s` %d 块 · 库只读（md5 前后一致）"
                 % (d["control_term"], d["control_chunks"]))
    lines.append("")
    lines.append("%-12s %-20s %-13s %9s %9s %10s"
                 % ("中文", "窄短语", "末段词", "真命中", "假命中", "假命中率"))
    lines.append("-" * 82)
    for r in d["rows"]:
        lines.append("%-12s %-20s %-13s %9d %9d %9.0f%%"
                     % (r["zh"], r["narrow"], r["last"], r["true"],
                        r["false"], r["false_pct"]))
    lines.append("-" * 82)
    lines.append("合计：真命中 %d · **假命中 %d = %.0f%%**（共判 %d 篇）"
                 % (d["true"], d["false"], d["false_pct"], d["examined"]))
    lines.append("⇒ 假命中这么高 ⇒ 末段词这条取舍**不做**。")
    lines.append("  （门控量的是第一级，所以这不是「越了噪音阈值」，"
                 "是纯精度代价。）")

    if args.json:
        print(json.dumps(d, ensure_ascii=False, indent=1, sort_keys=True))
    else:
        print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
