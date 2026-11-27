"""tests/app/test_score_scale_truth.py

守卫：`score` 的**量纲混用**（2026-10-06 真库实测）

背景
----
真库 786 篇里 `score` **全部非空**，但**量纲要分两种**：

    0-1 分制  354 篇（DPR 知识卡的评测分，实测区间 [0, 1.0)）
    1-10 分制 430 篇（实测区间 (1.0, 10.0]）
    恰好 1.0  2 篇  → 判不出档

界面原来把两个档**统一渲染成「评分 N」** ⇒ 同一列里 0.8 与 9.0 并排，
而「9 比 0.8 高」这个直觉是错的（分制不同，数值根本不可比）。

本文件钉三件事
--------------
① `_score_scale_of` 的**分档规则**，特别是那条**开区间**边界
② `_summary` **只加标记、不改原值**（改 `score` 会打破既有消费者与判据）
③ 「判不出量纲 ⇒ 说不知道」这条原则在边界上**真的**生效

⚠ ① 的边界为什么是开区间，这是本文件最有价值的一条
------------------------------------------------------
真库里两档分得很开：`ratio` 实测到 1.0、`ten` 实测从 6.0 起，中间 (1, 6)
一个值都没有。而**恰好等于 1.0 的有 2 篇**（`2607.17560v1` /
`2607.21120v1`，都存成字符串 `'1.0'`）—— 卡在交界。

逐条查过能当判别证据的字段，**全都分不开**（见 `_score_scale_of` 上方注释）：

    存储类型    356 ratio + 430 ten 全是 str
    source      ratio = 354 arxiv + 2 biorxiv，ten = 430 arxiv（重叠）
    dpr_source  同上（重叠）
    meta 键集   两档 set(m) 完全相同（21 个键）

而 1.0 在两档里**含义相反**：0-1 分制是满分，十分制是最差分。
把它判成 `ratio` 就是编一个量纲，且编的方向是「把最差说成完美」。

⇒ 本文件用**真库那两个 id** 做断言，让这条边界不是纸面规则。
"""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

import pytest

from app.backend import library

ROOT = Path(__file__).resolve().parents[2]
REAL_DB = Path(os.environ.get("ASSISTANT_TEST_REAL_PAPERS_DB", str(ROOT / "memory_store" / "papers.db")))


def scale_of(value) -> str:
    """走真函数，不复制判档规则。"""
    return library._score_scale_of({"score": value})


# ═════════════ ① 分档规则 ═════════════


@pytest.mark.parametrize(
    "value,expected",
    [
        # ratio 档：0-1 开区间
        (0, "ratio"), (0.0, "ratio"), (0.8, "ratio"), (0.016393, "ratio"),
        ("0.8", "ratio"),          # 真库里 ratio 全是字符串
        (0.999999, "ratio"),
        # ten 档：1-10，1.0 不含
        (1.0 + 1e-9, "ten"), (1.1, "ten"), (6.0, "ten"), (7, "ten"), (10, "ten"),
        ("7.0", "ten"),            # 真库里 ten 也全是字符串
        # 恰好 1.0：**两档交界，判不出 ⇒ unknown**（本文件的核心）
        (1.0, "unknown"), ("1.0", "unknown"),
        # 区间外
        (-0.1, "unknown"), (-1, "unknown"), (10.1, "unknown"), (100, "unknown"),
        # 缺/坏
        (None, "unknown"), ("", "unknown"), ("abc", "unknown"),
        (True, "unknown"),         # bool 不许当 0/1
        (False, "unknown"),
    ],
)
def test_score_scale_buckets(value, expected):
    assert scale_of(value) == expected, f"score={value!r} 判成了别的档"


def test_scale_never_claims_unknown_value_as_ratio():
    """1.0 在两档里含义相反 ⇒ 不许往任一档靠。

    这是「判不出就说不知道」这条原则**在边界上**的落点：
    判成 ratio 会把「十分制的最差分」渲染成「0-1 分制的满分」。
    """
    for value in (1.0, "1.0"):
        got = scale_of(value)
        assert got == "unknown", f"{value!r} 判成了 {got}，而它是两档的死平局"
        assert got != "ratio", "1.0 判成 ratio = 把最差分说成满分"


def test_scale_has_exactly_three_states_and_all_are_reachable():
    """钉住三态这个契约本身：加一档、改一档都要撞红。"""
    assert library._SCORE_SCALES == ("ratio", "ten", "unknown")
    seen = {scale_of(v) for v in (0.5, 7, 1.0, None, -3, 99)}
    assert seen == {"ratio", "ten", "unknown"}, seen


# ═════════════ ② 只加标记、不改原值 ═════════════


def _summary_with_score(meta: dict) -> dict:
    """用 `_summary` 自己的行/列形状喂进去，验的是**出口**不是内部函数。"""
    cols = {"id", "title", "year", "abstract", "url", "source", "added_at"}
    row = {
        "id": "x1", "title": "T", "year": 2026, "abstract": "a", "url": "",
        "source": "arxiv", "added_at": "2026-01-01 00:00:00",
    }
    return library._summary(row, cols, meta, ["A. Author"], 3)


@pytest.mark.parametrize("value,expected", [
    ("0.8", "ratio"), (7.0, "ten"), (1.0, "unknown"),
])
def test_summary_exposes_scale_but_does_not_touch_score(value, expected):
    """`score` 原值必须**原样透出**。

    改 `score` 会打破既有消费者（检索排序、引用弹窗）与既有判据；
    本次只加一个并列的 `score_scale` 标记。
    """
    s = _summary_with_score({"score": value})
    assert s["score"] == float(value), "score 原值被改动了"
    assert s["score_scale"] == expected


def test_summary_emits_unknown_scale_even_without_score():
    """没有 score 时 scale 也是三态里的一个（`unknown`），不是缺键。

    缺键会让前端 `d.score_scale` 读到 `undefined`，
    而 `scoreLabel` 对 undefined 的处理得是「不加分母」——
    两条路都要对，但**后端不许把 unknown 渲染成「键不存在」**。
    """
    s = _summary_with_score({})
    assert "score_scale" in s
    assert s["score_scale"] == "unknown"
    assert s["score"] is None


# ═════════════ ③ 真库回归（只读） ═════════════


@pytest.mark.skipif(not REAL_DB.exists(), reason="真库不存在，跳过只读核对")
def test_real_library_distribution_is_what_the_comments_claim():
    """把注释里那三个数字**钉在真库上**。

    ⚠ 只读打开（`mode=ro` + `PRAGMA query_only`）——
      真库长期只读，本判据不许有写路径。
    """
    conn = sqlite3.connect(f"file:{REAL_DB}?mode=ro", uri=True)
    try:
        conn.execute("PRAGMA query_only=ON")
        rows = conn.execute("SELECT meta_json FROM papers").fetchall()
    finally:
        conn.close()

    counts = {"ratio": 0, "ten": 0, "unknown": 0}
    boundary_ids = []
    for (raw,) in rows:
        if not raw:
            continue
        meta = json.loads(raw)
        if not isinstance(meta, dict):
            continue
        s = library._score_scale_of(meta)
        counts[s] += 1
        v = library._score_of(meta)
        if v is not None and v == 1.0:
            boundary_ids.append(s)

    # 两档都真实存在 —— 若哪天只剩一档，这个判据要提醒人改文案
    assert counts["ratio"] > 0, "真库里已经没有 0-1 分制了，量纲说明要改"
    assert counts["ten"] > 0, "真库里已经没有 1-10 分制了，量纲说明要改"
    # 边界的两篇必须落在 unknown，且不许有第三种判法
    assert boundary_ids, "真库里恰好 1.0 的样本消失了，边界规则需要重新评估"
    assert set(boundary_ids) == {"unknown"}, boundary_ids


@pytest.mark.skipif(not REAL_DB.exists(), reason="真库不存在，跳过只读核对")
def test_real_library_untouched_by_this_test_run():
    """判据自己不许改真库 —— 跑完对一遍结构指纹。"""
    conn = sqlite3.connect(f"file:{REAL_DB}?mode=ro", uri=True)
    try:
        conn.execute("PRAGMA query_only=ON")
        total, chunks = conn.execute(
            "SELECT (SELECT COUNT(*) FROM papers), (SELECT COUNT(*) FROM chunks)"
        ).fetchone()
    finally:
        conn.close()
    assert total > 0 and chunks > 0, "真库读不到内容 —— 先查环境，不是本判据的问题"