"""`score` 落库必须是**数值**，不是字符串（2026-10-08 真库实测坐实）。

## 这条判据针对的是一个已经造成错误结果的缺陷

真库 18698 篇实测：

    typeof(json_extract(meta_json, '$.score'))  →  {'null': 17912, 'text': 786}

**786 篇全是 `text`，一个 REAL 都没有。** 根因是 DPR frontmatter 写
`score: '0.8'`（带引号），`db/dpr_source.py` 原样 `meta.get("score")` 透传。

后果不是显示难看，而是 `app/backend/library.py::_order_by` 的
`ORDER BY json_extract(meta_json,'$.score') DESC` **对 TEXT 排字典序**：

    字典序 DESC: 9.0, 8.0, 7.0, 6.0, **10.0**, 1.0, 0.95, …
    数值   DESC: **10.0**, 9.0, 8.0, 7.0, 6.0, 1.0, 0.95, …

用户点「评分」排序，**满分的排在 6 分后面**；而界面上显示的是转成 float
之后的 `10.0` —— 看到的数与排序依据不是同一个量。

⚠ 与既有处理的分工：`library.py:1097` 已认定 `score` 量纲不统一
（0-1 分制 356 篇 / 1-10 分制 430 篇）并加了 `score_scale` 标记，
但那治的是**列的含义**，治不了**列的类型**。本判据只管类型。
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Optional

import pytest

from db.dpr_source import _score_num

_SRC = Path(__file__).resolve().parents[2] / "db" / "dpr_source.py"


# ── 1. 归一函数本身 ────────────────────────────────────────────


@pytest.mark.parametrize("raw,expected", [
    ("0.8", 0.8),          # ← 本次缺陷的真实形态（带引号的字符串）
    ("7.0", 7.0),          # ← 1-10 分制那批的真实形态
    ("1.0", 1.0),
    (0.8, 0.8),            # 已经是数值
    (7, 7.0),              # 整数
    ("  0.95  ", 0.95),   # DPR frontmatter 常带空格
    (None, None),
    ("", None),
    ("abc", None),         # 读不出分数 ⇒ None，**不是 0.0**
    ("nan", None),
    ("inf", None),
])
def test_score归一成数值(raw, expected):
    got = _score_num(raw)
    assert got == expected, f"{raw!r} → {got!r}，期望 {expected!r}"


def test_读不出分数给None而不是0():
    """0.0 会被当成「真的 0 分」显示并参与排序，那是**另一件事**。

    ⚠ 这条是负控：把 `except` 分支写成 `return 0.0` 时必须转红。
    """
    assert _score_num("") is None
    assert _score_num("abc") is None
    assert _score_num(None) is None


def test_bool不当作0和1():
    """`True` 是 `int` 的子类，不特判就会变成 1.0 —— 一个凭空捏造的分数。"""
    assert _score_num(True) is None
    assert _score_num(False) is None


def test_返回值类型真的是float():
    out = _score_num("0.8")
    assert isinstance(out, float), f"类型是 {type(out).__name__}，不是 float"
    assert not isinstance(out, bool)


# ── 2. 落库后的 SQLite 行为（缺陷的核心，不是纯函数）────────────


def _建库(rows) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE papers (id TEXT PRIMARY KEY, meta_json TEXT)")
    for pid, raw in rows:
        conn.execute("INSERT INTO papers VALUES (?, ?)",
                     (pid, json.dumps({"score": raw}, ensure_ascii=False)))
    return conn


def test_归一后落库的typeof是real不是text():
    conn = _建库([("a", _score_num("0.8")), ("b", _score_num("7.0")),
                   ("c", _score_num(None))])
    got = dict(conn.execute(
        "SELECT id, typeof(json_extract(meta_json,'$.score')) FROM papers"))
    assert got["a"] == "real", f"a 的 typeof 是 {got['a']}，应为 real"
    assert got["b"] == "real", f"b 的 typeof 是 {got['b']}，应为 real"
    assert got["c"] == "null", f"c 的 typeof 是 {got['c']}，应为 null"


def test_未归一时就是text_这是被修掉的原症状():
    """负控：证明上面那条红**真的能红**。

    直接写字符串（不做归一）⇒ SQLite 认定是 text。
    若哪天这条也变 `real`，说明 SQLite 行为或本判据的装置变了。
    """
    conn = _建库([("a", "0.8")])
    t = conn.execute(
        "SELECT typeof(json_extract(meta_json,'$.score')) FROM papers").fetchone()[0]
    assert t == "text", f"未归一时 SQLite 报 {t}，预期 text"


def test_排序按数值_10分排在6分前面():
    """钉住**用户真正看到的那个顺序**，而不是函数返回值。

    ⚠ 用的是 `library.py::_order_by` 那条 ORDER BY 的原样写法 ——
      那里因为同事有未提交改动，本轮**没有**改它（改了会把他的 208 行
      卷进同一笔提交）。排序靠**数据是对的**来成立。
    """
    conn = _建库([
        ("p6", _score_num("6.0")),
        ("p10", _score_num("10.0")),
        ("p9", _score_num("9.0")),
        ("p7", _score_num("7.0")),
    ])
    order = [r[0] for r in conn.execute(
        "SELECT id FROM papers WHERE json_extract(meta_json,'$.score') IS NOT NULL "
        "ORDER BY json_extract(meta_json,'$.score') DESC, id ASC")]
    assert order == ["p10", "p9", "p7", "p6"], f"实际 {order}"


def test_字符串排序会把10分排到6分后面_原症状():
    """负控：复刻缺陷本身，证明上一条红得有道理。"""
    conn = _建库([("p6", "6.0"), ("p10", "10.0"), ("p9", "9.0")])
    order = [r[0] for r in conn.execute(
        "SELECT id FROM papers "
        "ORDER BY json_extract(meta_json,'$.score') DESC, id ASC")]
    assert order.index("p6") < order.index("p10"), (
        f"字典序下 6.0 反而排在 10.0 前（{order}）—— "
        f"若本条失败说明 SQLite 排序规则变了，负控失去意义")


# ── 3. 写入路径确实用了归一（源码面守卫）────────────────────────


def test_两处写入都经过_score_num():
    src = _SRC.read_text(encoding="utf-8")
    assert src.count('"score": _score_num(meta.get("score"))') == 2, (
        "两处 papers 写入（meta_json 构造与 row dict）都必须走 _score_num，"
        f"实得 {src.count(chr(34) + 'score' + chr(34) + ': _score_num')} 处")


def test_没有裸传meta_get_score():
    """负控：把任一处的 `_score_num(...)` 拆掉时必须转红。"""
    src = _SRC.read_text(encoding="utf-8")
    assert '"score": meta.get("score")' not in src, (
        "还有裸的 meta.get(\"score\") 直传 ⇒ 字符串又会被写回库里")