#!/usr/bin/env python3
"""量「面板命中块那一档」的构成 —— **账本 D16 那些数的复核入口**。

## 它为什么在仓里

⚖ 账本 D16 写着「面板命中块那一档 `short` 的**标签贴错了**」，
并列了几个数（短档 53,193 · 真·标题碎片 39,175 · **标签贴错 14,018**）
⇒ ⇒ **那些数必须能被别人重算** ⇒ ⇒ 探针**入仓**
（照 `scripts/probes/probe_d48_label_flow.py` / `scripts/probes/probe_leak_blocks.py` 的先例）。

⚖ 判别规则**直接 import 仓里那一份** `core.chunk_quality`
⇒ ⇒ 探针与产品**不可能各说各话**。

## 它量什么

1. 全库各档的分布（正文 / 公式区 / 参考文献 / 标题碎片 / 残片 / 空）。
2. **短块那一档**内部：多少是「整块就是一行标题」、多少是「太短但不是标题」。
3. **「短句」到底有多少**：账本第十二轮写过「15,043 块里有 **1,588（10.6%）**
   读起来像完整句子」⇒ ⇒ 本探针用**四个候选判据**分别量一遍
   ⇒ ⇒ **看哪个判据能复现那个数** ⇒ ⇒ 复现不了就说明**那个数不可复算**
   （⚖ 复现不出来的数不能拿来当依据）。

## 用法

    .venv/bin/python scripts/probes/probe_short_label.py                  # 用真库
    .venv/bin/python scripts/probes/probe_short_label.py --db <路径>       # 用副本
    .venv/bin/python scripts/probes/probe_short_label.py --samples 20      # 多打些样本
"""
from __future__ import annotations

import argparse
import random
import re
import sqlite3
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))

from core.chunk_quality import (  # noqa: E402
    KIND_BODY,
    KIND_DEBRIS,
    KIND_EMPTY,
    KIND_HEADING,
    KIND_MATH,
    KIND_REFERENCE,
    SHORT_CHARS,
    classify_chunk,
    looks_like_heading_fragment,
)

#: 「读起来像完整句子」的**候选判据**（⚖ 账本那个 1,588 是用其中之一量的）
#: —— 本探针**逐个**量一遍，看哪个能复现 ⇒ 复现不了就说明不可复算。
_词 = re.compile(r"[A-Za-z]{3,}")


def _句号收尾(s: str) -> bool:
    return s.rstrip().endswith((".", "!", "?"))


def _n词(s: str) -> int:
    return len(_词.findall(s))


CANDIDATES = {
    "单行": lambda s: "\n" not in s,
    "单行且≥3个词": lambda s: "\n" not in s and _n词(s) >= 3,
    "句号收尾且≥3个词": lambda s: _句号收尾(s) and _n词(s) >= 3,
    "句号收尾": lambda s: _句号收尾(s),
}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="量「面板命中块那一档」的构成")
    ap.add_argument("--db", default=str(_ROOT / "memory_store" / "papers.db"),
                    help="要量的库（默认真库）")
    ap.add_argument("--samples", type=int, default=8, help="打几条例样本")
    args = ap.parse_args(argv)

    db = Path(args.db)
    if not db.exists():
        print("✗ 库不存在：%s" % db)
        return 2

    print("库 = %s（%.2f GB）" % (db, db.stat().st_size / 1024 ** 3))
    uri = db.resolve().as_uri() + "?mode=ro"
    con = sqlite3.connect(uri, uri=True)
    con.execute("PRAGMA query_only=ON")

    total = con.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    papers = con.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
    print("块数 = %d，篇数 = %d" % (total, papers))
    print("SHORT_CHARS = %d" % SHORT_CHARS)

    counts = {}
    短块 = []          # 短档（太短但不是一行标题）⇒ 应落在「残片」
    标题碎片 = []       # 整块就是一行标题 ⇒ 应落在「标题碎片」
    for cid, pid, sec, text in con.execute(
            "SELECT id, paper_id, section, text FROM chunks"):
        kind = classify_chunk(text, sec)
        counts[kind] = counts.get(kind, 0) + 1
        if kind in (KIND_HEADING, KIND_DEBRIS):
            s = text.strip()
            if looks_like_heading_fragment(s):
                标题碎片.append((cid, s))
            else:
                短块.append((cid, s))

    print("\n--- 全库各档 ---")
    for kind, 名 in ((KIND_BODY, "正文段"), (KIND_HEADING, "标题碎片"),
                     (KIND_DEBRIS, "残片"), (KIND_MATH, "公式区标记"),
                     (KIND_REFERENCE, "参考文献条目"), (KIND_EMPTY, "空块")):
        n = counts.get(kind, 0)
        print("  %-10s %-8s %7d (%.3f%%)"
              % (kind, 名, n, 100.0 * n / max(1, total)))

    print("\n--- 短档内部（< %d 字）---" % SHORT_CHARS)
    短档 = len(标题碎片) + len(短块)
    print("  整块就是一行标题 ⇒ 标题碎片 = %d (%.1f%%)"
          % (len(标题碎片), 100.0 * len(标题碎片) / max(1, 短档)))
    print("  太短但不是一行标题 ⇒ 残片   = %d (%.1f%%)"
          % (len(短块), 100.0 * len(短块) / max(1, 短档)))
    多行 = sum(1 for _, s in 短块 if "\n" in s)
    print("  └ 残片里**多行**的 = %d (%.1f%%) ⇒ 单行的只有 %d 条"
          % (多行, 100.0 * 多行 / max(1, len(短块)), len(短块) - 多行))

    print("\n--- 「读起来像完整句子」有多少（⚖ 账本那个 1,588 的复核）---")
    for 名, f in CANDIDATES.items():
        n = sum(1 for _, s in 短块 if f(s))
        print("  %-16s ⇒ %6d (%.1f%% of 残片)"
              % (名, n, 100.0 * n / max(1, len(短块))))
    print("  ⚖ 账本第十二轮记的是「**1,588（10.6%）**」⇒ ⇒ 上面**哪个判据能复现它**？")
    print("  ⚖⇒⇒ 复现不了 ⇒ **那个数不可复算** ⇒ 不能拿来当依据（详见账本 §6.19）")

    # ⚖⚠ **不变式**：拆档**不许**改变「哪些块是正文」
    #   ⇒ 把**旧规则**（太短 → 像标题）原样再算一遍，逐块比对。
    print("\n--- 不变式：旧规则 vs 新规则，**正文集合**是否一模一样 ---")
    from core.chunk_quality import (  # noqa: E402
        is_reference_section, looks_like_citation, _MATH_MARK_RE,
    )

    def _旧规则(text, section):
        """⚖ **第三十二轮之前**的 `classify_chunk`（只用于比对）。"""
        raw = text or ""
        if not raw.strip():
            return KIND_EMPTY
        if _MATH_MARK_RE.search(raw):
            return KIND_MATH
        if is_reference_section(section):
            return KIND_REFERENCE
        if looks_like_citation(raw):
            return KIND_REFERENCE
        s = raw.strip()
        if len(s) < SHORT_CHARS:
            return "short"
        if looks_like_heading_fragment(s):
            return "short"
        return KIND_BODY

    差 = 0
    正文差 = 0
    档位差 = 0
    for cid, sec, text in con.execute("SELECT id, section, text FROM chunks"):
        新 = classify_chunk(text, sec)
        旧 = _旧规则(text, sec)
        if 新 == 旧:
            continue
        档位差 += 1
        if (新 == KIND_BODY) != (旧 == KIND_BODY):
            正文差 += 1
            if 正文差 <= 3:
                print("  ⚠ 正文判定变了：chunk %d 旧=%s 新=%s  %r"
                      % (cid, 旧, 新, str(text)[:80]))
    print("  档位变了的块 = %d（预期 = 短档的 %d：%d + %d）"
          % (档位差, len(标题碎片) + len(短块), len(标题碎片), len(短块)))
    print("  **正文判定变了**的块 = %d ⇒ ⇒ %s"
          % (正文差, "不变 ✅（拆档只动展示）" if 正文差 == 0 else "⚠⚠ 变了！"))

    random.seed(20261022)
    if 短块:
        print("\n--- 残片样本（%d 条）---" % args.samples)
        for cid, s in random.sample(短块, min(args.samples, len(短块))):
            print("  %8d  %r" % (cid, s.replace("\n", " ⏎ ")[:150]))
    if 标题碎片:
        print("\n--- 标题碎片样本（%d 条）---" % args.samples)
        for cid, s in random.sample(标题碎片, min(args.samples, len(标题碎片))):
            print("  %8d  %r" % (cid, s.replace("\n", " ⏎ ")[:150]))

    con.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
