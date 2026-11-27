#!/usr/bin/env python3
"""判据：786 篇 `score` 与「官方收录」是两批**不相交**的数据。

## 实测（2026-10-07，真库）

786 篇有 `meta_json.score` 的论文，其 `venue_status` 分布：

| level | 篇数 |
|---|---|
| unknown | 650 |
| accepted | 123 |
| mentioned | 6 |
| （无 venue_status） | 7 |

**其中「官方 proceedings 收录」的：0 篇。**

对照全库：`accepted` 17475 篇里 **87%** 有官方证据。

⇒ 这两批**完全不相交**：score 那批全是 preprint/未知，
而官方收录那批基本没有 score（score 只覆盖 18142 篇的 4.3%）。

## 为什么这条必须钉住

我上一轮以为「score 高 ⇒ 会议好 ⇒ 两个信号叠加更可信」。
实测是**反的** —— 它们指向两批完全不同的论文：

| | 有 score 的 786 篇 | 官方收录 15207 篇 |
|---|---|---|
| 来源 | DPR 精选（784 arxiv + 2 biorxiv） | 官方 proceedings 索引 |
| 收录状态 | 83% unknown | 87% 官方收录 |
| 互有交集 | **0 篇** | |

⇒ 打分时把两者**相加**会得到一个没有意义的数：
   高分的那批根本没被任何会议收录过，而有官方收录的那批根本没有分数。
   这不是「重复计权」，是**两批异质的论文被当成同质的两个维度**。

⚠ 尤其危险的表述：「DPR 精选的 score 高，说明质量已被验证过」。
实测它们 **0 篇有官方收录证据** ⇒ 这个「验证」不存在。
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
DB = _ROOT / "memory_store" / "papers.db"

OFFICIAL = ("pmlr_official", "acl_anthology_official", "cvf_open_access",
            "官方 proceedings", "官方索引")


def _is_official(ev):
    e = (ev or "").lower()
    return any(k.lower() in e for k in OFFICIAL)


def test_有score的论文里没有官方收录():
    """判别力：这是一个**事实断言**，且它直接决定打分能不能相加。

    变异目标：把 `_is_official` 改成恒 True ⇒ 这条要红。
    """
    if not DB.exists():
        print("    跳过：真库不存在")
        return
    c = sqlite3.connect("file:%s?mode=ro" % DB, uri=True)
    try:
        rows = [r[0] for r in c.execute(
            "SELECT meta_json FROM papers "
            "WHERE json_extract(meta_json,'$.score') IS NOT NULL")]
    finally:
        c.close()
    if not rows:
        print("    跳过：真库无 score")
        return
    n_off = sum(
        1 for s in rows
        if _is_official((json.loads(s).get("venue_status") or {}).get("evidence")))
    print("    实测：有 score %d 篇，其中官方收录 %d 篇" % (len(rows), n_off))
    assert n_off == 0, (
        "有 score 的论文里出现 %d 篇官方收录 —— "
        "「两批不相交」这个前提失效了，打分方案的权重设计要重做" % n_off)


def test_官方收录那批基本没有score():
    """反向核对。两个方向都要钉，否则只能证「A 无 B」不能证「B 无 A」。"""
    if not DB.exists():
        print("    跳过：真库不存在")
        return
    c = sqlite3.connect("file:%s?mode=ro" % DB, uri=True)
    try:
        rows = [r[0] for r in c.execute(
            "SELECT meta_json FROM papers "
            "WHERE json_extract(meta_json,'$.venue_status.level')='accepted'")]
    finally:
        c.close()
    if not rows:
        print("    跳过：真库无 accepted")
        return
    n_with_score = sum(1 for s in rows if json.loads(s).get("score") is not None)
    n_off = sum(1 for s in rows if _is_official(
        (json.loads(s).get("venue_status") or {}).get("evidence")))
    print("    实测：accepted %d 篇（官方 %d），其中有 score 的 %d 篇"
          % (len(rows), n_off, n_with_score))
    assert n_with_score < len(rows) * 0.05, (
        "accepted 里 %d/%d 有 score（%.1f%%）—— 两批开始重叠了，"
        "本用例的前提失效" % (n_with_score, len(rows),
                             100.0 * n_with_score / len(rows)))


# ⚠ 本文件**刻意不含**「文档里有某个词」那类断言（`assert "结论" in src`）。
#   那种判据本轮实测**无判别力**：精确改掉字面量后照样全绿 ——
#   它只证明作者写了某个词，与被测系统无关。
#   同型判据已在 `test_venue_evidence_strength.py` 里删掉一条，留了注释。


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-v"]))