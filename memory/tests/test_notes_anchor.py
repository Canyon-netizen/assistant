#!/usr/bin/env python3
# memory/tests/test_notes_anchor.py
#
# 被测对象：`MidTermMemory.add_note` / `notes` / `notes_for_paper`
#
# 为什么加这个（2026-10-03）
# -------------------------
# 原来的 `add_note(project_id, text, tags, source)` 只写
# `{ts, text, tags, source}` 四项。对「读论文」这个场景，
# **「这句话是从哪篇的哪一节摘的」这个信息整个丢了** ——
# 不是「没接线」，是记的时候根本没法表达。
# 而 `/api/memory/notes` 那时**只有 POST 没有 GET**，
# 所以笔记是只写不读的，整个功能等于没有。
#
# 本文件守三件容易悄悄坏掉的事：
#   ① 老笔记（没有锚点键）必须仍能读出来
#   ② `notes()` 降序 vs `notes_for_paper()` 升序 —— **方向故意相反**
#   ③ 先取全部再按 paper 筛，不是先截断再筛
"""锚定摘录：能写进哪、怎么读回来。"""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from memory.mid_term import MidTermMemory  # noqa: E402


@pytest.fixture()
def mid(tmp_path):
    return MidTermMemory(root=tmp_path / "mid")


def _raw_append(mid, project, note):
    """**绕过 add_note** 手工写一行 JSON —— 用来造「老笔记」。"""
    p = mid.ensure_project(project) / "notes.jsonl"
    with open(p, "a", encoding="utf-8") as f:
        f.write(json.dumps(note, ensure_ascii=False) + "\n")


# ───────────────── ① 锚点能写进去、读得出来 ─────────────────


def test_锚点被原样保存(mid):
    assert mid.add_note("p", "这篇的核心是 X", paper_id="2301.00001v1",
                        section="3. Method")
    n = mid.notes("p")[0]
    assert n["paper_id"] == "2301.00001v1"
    assert n["section"] == "3. Method"


def test_不传锚点时字段也在_只是空串(mid):
    """字段**恒定写出**，读侧才能无条件 `.get()`。

    反过来（只在有值时写）会让读侧每处都要判 `if "paper_id" in n`。"""
    mid.add_note("p", "无锚点笔记")
    n = mid.notes("p")[0]
    assert n.get("paper_id") == "" and n.get("section") == ""


def test_锚点被截断到合理长度(mid):
    """paper_id/source 这类 id 来自外部输入，不截断就是往 jsonl 里塞垃圾。"""
    mid.add_note("p", "x", paper_id="a" * 500, section="b" * 900)
    n = mid.notes("p")[0]
    assert len(n["paper_id"]) == 120
    assert len(n["section"]) == 200


# ───────────────── ② 向后兼容：老笔记没有锚点键 ─────────────────


def test_老笔记没有锚点键也必须读得出来(mid):
    """老笔记是 `{ts, text, tags, source}` 四键，**没有** paper_id。

    读侧一律 `.get()` ⇒ 不会 KeyError。
    这里必须造一条真的老格式，否则测的是「新代码读新数据」。"""
    _raw_append(mid, "old", {"ts": 1.0, "text": "以前写的",
                             "tags": ["x"], "source": "s"})
    rows = mid.notes("old")
    assert len(rows) == 1
    assert rows[0]["text"] == "以前写的"
    # 关键：**键就是不存在**（第一版这里我断言 `.get()` 返回 ""，
    # 判据自己写错了 —— 缺键的 `.get()` 返回的是 None）。
    # 老笔记不会被补写成空串：补写等于篡改历史。
    # 要防的是「缺键」被当成「锚在某篇论文上」，而不是「值是什么」。
    assert "paper_id" not in rows[0]
    assert mid.notes_for_paper("old", "任何一篇") == [], \
        "老笔记没有锚点，不该被算成任何一篇论文的摘录"


def test_新旧混在一起也读得出来(mid):
    _raw_append(mid, "mix", {"ts": 1.0, "text": "老的", "tags": [], "source": ""})
    mid.add_note("mix", "新的", paper_id="2401.1v1", section="1")
    assert len(mid.notes("mix")) == 2


# ───────────────── ③ 两个函数的排序方向**故意相反** ─────────────────


def test_论文的摘录按阅读顺序_升序(mid):
    """用户是从头往下读论文的，摘录按读到的先后排才有意义。

    ⚠ 这一条最容易被下一个人「顺手改成降序」以跟 `notes()` 一致。
    方向不一致是**刻意的**，理由写在 docstring 里。"""
    for i, sec in enumerate(["1. Intro", "2. Method", "3. Results"]):
        mid.add_note("p", f"第 {i} 处", paper_id="2401.1v1", section=sec)
    rows = mid.notes_for_paper("p", "2401.1v1")
    assert [r["section"] for r in rows] == ["1. Intro", "2. Method", "3. Results"]


def test_笔记流仍然是最新在前_降序(mid):
    """另一半：不许为了对齐上一条把这个也改掉。"""
    for i in range(3):
        mid.add_note("p", f"第 {i} 条")
    assert [r["text"] for r in mid.notes("p")] == ["第 2 条", "第 1 条", "第 0 条"]


# ───────────────── ④ 先取全部再筛，不是先截断再筛 ─────────────────


def test_老论文的摘录不会被最近写的笔记挤掉(mid):
    """这是本文件最值钱的一条。

    `notes(limit=N)` 是「取**最新** N 条」。如果 `notes_for_paper`
    拿它来当数据源，就是**先截断再按 paper 筛** ——
    于是「翻不到以前摘的东西」，而且症状很像「笔记丢了」。

    ⚠ 数量必须**够大**才测得出来（第一版只放 5+3 条 ⇒ 8 条，
      把 `limit=None` 换成 `limit=100` 根本截断不到任何东西，
      变异 M2 判不出红 —— 数据没有区分度，测的是空气）。
      `notes()` 的默认 limit 是 100，所以这里要造到 100 以上。"""
    for i in range(105):                     # 旧的：A 论文 105 条
        mid.add_note("p", f"A-{i}", paper_id="A")
    for _ in range(5):                       # 新的：B 论文 5 条（压在最上面）
        mid.add_note("p", "B", paper_id="B")

    # 先把「截断」这件事本身量出来：默认 limit=100 ⇒ 只给 100 条，
    # 其中 A 只剩 95 条（105 - 被 B 压掉的 10 条）。
    # 第一版这里我写的是 `assert len(notes) == 110`，判据自己错了 ——
    # `notes()` 的默认 limit 本来就是 100。
    assert len(mid.notes("p")) == 100
    assert len(mid.notes("p", limit=None)) == 110

    # 关键：走 paper 过滤时**不能**先截断，否则 A 只能看到 95 条。
    assert len(mid.notes_for_paper("p", "A")) == 105, \
        "A 论文的摘录被 B 论文的新笔记挤掉了 —— 先截断再筛了"
    assert len(mid.notes_for_paper("p", "B")) == 5


def test_notes_limit为None时返回全部(mid):
    for i in range(120):
        mid.add_note("p", f"n{i}")
    assert len(mid.notes("p", limit=None)) == 120


# ───────────────── ⑤ 负控：没锚点的笔记不许被算成某篇的 ─────────────────


def test_没给paper_id时返回空(mid):
    mid.add_note("p", "一条普通笔记")
    assert mid.notes_for_paper("p", "") == []
    assert mid.notes_for_paper("p", "   ") == []


def test_不串到别的论文(mid):
    mid.add_note("p", "属于 A", paper_id="A")
    mid.add_note("p", "属于 B", paper_id="B")
    assert [r["text"] for r in mid.notes_for_paper("p", "A")] == ["属于 A"]


def test_项目之间不串(mid):
    mid.add_note("proj-1", "项目一的摘录", paper_id="A")
    mid.add_note("proj-2", "项目二的摘录", paper_id="A")
    assert [r["text"] for r in mid.notes_for_paper("proj-1", "A")] == ["项目一的摘录"]


# ───────────────── ⑥ 空文本仍然不写 ─────────────────


def test_空文本不写(mid):
    assert mid.add_note("p", "   ", paper_id="A") is False
    assert mid.notes("p") == []
