#!/usr/bin/env python3
"""判据：`meta_json.score` 的量纲不统一，按它排序会系统性错排。

## 事实（2026-10-07 实测真库 18142 篇）

`meta_json.score` 有 **786 篇**非空，取值却分成**两套量纲**：

| 量纲 | 篇数 | 取值 |
|---|---|---|
| 0–1 | **356** | 0.8 0.82 0.85 0.88 0.9 0.92 0.93 0.95 1.0 |
| 6–10 | **430** | 6.0 7.0 8.0 9.0 10.0 |

两套都来自 DPR 数据集，但 `score` 的语义没有被统一过。

⇒ **按原值排序的后果**：356 篇 0–1 的论文**全部沉到 430 篇之后**。
实测同一篇「score 1.0」在原值排序里进不了前 8，归一化后才回到并列第一。

⚠ 危险之处在于它**看起来完全正常**：界面照常显示一个分数、
照常能排序，只是**排序整体是错的**。没有任何报错。

这与本项目反复治的那族同源：
`citation_count` 全 0 会被当成「引用数未知但排序照常」；
这里是「score 未知量纲但排序照常」。**缺失/不一致不能渲染成默认值。**

## 所以打分管线**必须**先做归一，且不得原地改原值

- 归一：`>1.0` 的除以 10
- ⚠ **不覆盖** `meta_json.score`：它是从 DPR 导入的**原始证据**，
  本项目的约定是「原始值本身是证据」（见 CLAUDE.md 接收状态判定）。
  ⇒ 归一后的值放**另一个字段**，并把「原值是什么量纲」一起记下来。
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
DB = _ROOT / "memory_store" / "papers.db"

ONE = "0.8 0.82 0.85 0.88 0.9 0.92 0.93 0.95 1.0".split()
TEN = "6.0 7.0 8.0 9.0 10.0".split()


def normalize(raw: float) -> float:
    """把 6–10 量纲折到 0–1。**不改原值**，只产出可比较的数。"""
    return raw / 10.0 if raw > 1.0 else raw


# ── 纯函数层（判别力在这层，不在「真库现在是什么样」）──────────────

def test_两套量纲都能归一到同一个刻度():
    assert normalize(0.95) == 0.95
    assert normalize(1.0) == 1.0
    assert normalize(6.0) == 0.6
    assert normalize(10.0) == 1.0
    # ⚠ 关键：归一后 10.0 必须与 1.0 **并列**，否则量纲没被真正统一
    assert normalize(10.0) == normalize(1.0), \
        "10 与 1 归一后必须相等 —— 它们说的是同一档"


def test_归一后值域落在0到1():
    for v in [float(x) for x in ONE + TEN]:
        assert 0.0 <= normalize(v) <= 1.0, "%r 归一后越界：%r" % (v, normalize(v))


def test_不归一会系统性错排():
    """⚠ 本条是判别力的核心：它在**构造数据**上证明后果。

    「真库里有多少篇是两套量纲」只是状态，会随导入变化；
    「不归一就会错排」才是那条永远为真的事实。
    """
    raw = [float(x) for x in ONE] + [float(x) for x in TEN]

    wrong = sorted(raw, reverse=True)
    right = sorted((normalize(v), v) for v in raw)[::-1]

    # 不归一：所有 0–1 的都排在 6.0 之后
    assert max(i for i, v in enumerate(wrong) if v <= 1.0) > \
           min(i for i, v in enumerate(wrong) if v > 1.0), \
        "不归一时，0–1 的论文应整体沉在 6–10 的后面（这就是错排）"

    # 归一：量纲混合但分数可比的论文不再互相压制
    best_raw = [v for _, v in right][:1][0]
    assert best_raw == 10.0, "归一后最高分应是 10.0 那一档"
    assert normalize(best_raw) == 1.0


def test_归一是幂等的且不动原值():
    """已经归一过的值再归一不能变 —— 否则重复处理会越除越小。"""
    for v in [float(x) for x in ONE]:
        assert normalize(normalize(v)) == normalize(v)
    # 6.0 → 0.6，0.6 已在 0–1 ⇒ 再归一必须是 0.6 而不是 0.06
    assert normalize(normalize(6.0)) == 0.6


# ── 真库状态层（会变；变了就要求改写本用例，不是 bug）──────────────

def test_真库两套量纲并存():
    if not DB.exists():
        print("    跳过：真库不存在")
        return
    c = sqlite3.connect("file:%s?mode=ro" % DB, uri=True)
    try:
        rows = [r[0] for r in c.execute(
            "SELECT json_extract(meta_json,'$.score') FROM papers "
            "WHERE json_extract(meta_json,'$.score') IS NOT NULL")]
    finally:
        c.close()
    if not rows:
        print("    跳过：真库无 score")
        return
    vals = [float(x) for x in rows]
    lo = sum(1 for v in vals if v <= 1.0)
    hi = sum(1 for v in vals if v > 1.0)
    print("    实测：0–1 量纲 %d 篇 · 6–10 量纲 %d 篇" % (lo, hi))
    assert lo > 0 and hi > 0, (
        "真库的 score 已经只剩一种量纲了（0–1: %d / 6–10: %d）—— "
        "归一的必要性可能已消失，请复核并改写本用例" % (lo, hi))


def test_判据文件说明了为何不覆盖原值():
    src = Path(__file__).read_text(encoding="utf-8")
    assert "原始证据" in src, "必须写清为什么不覆盖 score（原值是证据）"
    assert "看起来完全正常" in src, \
        "必须写清危险在于「无报错」，否则下一个人会以为只是小瑕疵"


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-v"]))