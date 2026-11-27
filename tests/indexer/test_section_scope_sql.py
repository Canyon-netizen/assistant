# -*- coding: utf-8 -*-
"""库层：小节过滤真的生效，且**不设小节时逐字节等价于改之前**。

## 为什么要钉「逐字节等价」

`_scope_clause` 是**所有** FTS 查询共用的那一段。未设小节时如果它
多出一个 `AND section = ''` 之类的东西，全库检索的行为就会变 ——
而那正是「一个收窄参数顺手改坏了默认路径」最常见的形状。
⇒ 断言的是**返回的那一串 SQL 与参数**本身，不只是「结果看起来一样」。

## 为什么用子查询而不是 JOIN

`chunks_fts` 只有 `text / chunk_id / paper_id` 三列，**没有 section**。
JOIN `chunks` 会让 `paper_id = ?` 变成歧义列名（SQLite 直接报错），
而修它就得让 `_scope_clause` 同时改写 paper 那一段 ——
把返回形状从 2 元组改成 3 元组，而 e1 判据钉死了 2 元组。
⇒ 判据钉住「子查询形态」这个**选择**，不只钉住结果。

## 三态与「不退回整篇」

`has_section` 是三态（True / False / None=查不到）；
`section_overview` 在小节不存在时**返回空**而不是退回整篇 ——
退回整篇会让界面说「下面给的是这一节」而它压根不存在。
"""
from __future__ import annotations

import inspect
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from indexer.search import (  # noqa: E402
    PaperRetriever, _scope_clause)

_SCHEMA = [
    """CREATE TABLE papers (
        id TEXT PRIMARY KEY, title TEXT NOT NULL, abstract TEXT,
        year INTEGER, venue TEXT, url TEXT, pdf_path TEXT,
        citation_count INTEGER DEFAULT 0, source TEXT, meta_json TEXT)""",
    """CREATE TABLE chunks (
        id INTEGER PRIMARY KEY AUTOINCREMENT, paper_id TEXT, seq INTEGER,
        text TEXT NOT NULL, section TEXT, tokens INTEGER)""",
    """CREATE TABLE embeddings (
        chunk_id INTEGER PRIMARY KEY, dim INTEGER NOT NULL,
        vector BLOB NOT NULL, model TEXT NOT NULL)""",
]

SEC_A = "2.1 Notation"
SEC_B = "4.3 Ablation Study"
PID = "2607.01525v1"
PID2 = "2401.00001v1"   # 第二篇：验 paper 那一维没被小节过滤挤掉

# 只在 B 里 / 只在 A 里
ONLY_B = "quaternion"
ONLY_A = "hamiltonian"


def _body(sec: str, i: int) -> str:
    return ("In %s we detail the notation used throughout. " % sec
            + "alpha beta gamma delta epsilon " * 15
            + "Paragraph %d reports every metric with five seeds. " % i
            + "The benchmark suite covers three public datasets and the "
              "ablation isolates each component. " * 3)


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "papers.db"
    con = sqlite3.connect(str(path))
    for sql in _SCHEMA:
        con.execute(sql)
    con.executemany(
        "INSERT INTO papers (id,title,abstract,year,meta_json) "
        "VALUES (?,?,?,?,?)",
        [(PID, "P", "a", 2026, "{}"), (PID2, "Q", "a", 2024, "{}")])
    fts = []
    plan = ([(PID, "Abstract", i) for i in range(2)]
            + [(PID, SEC_A, i) for i in range(4)]
            + [(PID, SEC_B, i) for i in range(4)]
            # 第二篇的同名小节：验「限小节」不会把别的论文的同名节也收进来
            + [(PID2, SEC_A, i) for i in range(3)])
    for pid, sec, i in plan:
        body = _body(sec, i)
        if pid == PID and sec == SEC_A:
            body += ONLY_A
        if pid == PID and sec == SEC_B:
            body += ONLY_B
        cur = con.execute(
            "INSERT INTO chunks (paper_id,seq,text,section,tokens) "
            "VALUES (?,?,?,?,?)", (pid, i, body, sec, len(body) // 4))
        fts.append((body, cur.lastrowid, pid))
    con.execute("CREATE VIRTUAL TABLE chunks_fts USING fts5("
                "text, chunk_id UNINDEXED, paper_id UNINDEXED, "
                "tokenize = 'unicode61')")
    con.executemany("INSERT INTO chunks_fts(text,chunk_id,paper_id) "
                    "VALUES (?,?,?)", fts)
    con.commit()
    con.close()
    return path


def _r(path) -> PaperRetriever:
    return PaperRetriever(db_path=str(path))


# ── ① 编译出来的 SQL 形状 ─────────────────────────────────────────

def test_两个都空时返回空片段():
    assert _scope_clause("", "") == ("", ())


def test_只有论文时逐字节等于改之前的形态(db):
    """⚠ 这是本文件最要紧的一条：默认路径一个字都不能变。"""
    sql, args = _scope_clause(PID)
    assert sql == " AND paper_id = ?", (
        "未设小节时的 SQL 变了 —— 全库检索的默认路径被顺手改坏：%r" % sql)
    assert args == (PID,)


def test_小节走子查询而不是JOIN():
    sql, args = _scope_clause(PID, SEC_A)
    assert "JOIN" not in sql.upper(), (
        "JOIN chunks 会让 paper_id 变成歧义列名（chunks_fts 与 chunks 都有）"
    )
    assert "SELECT id FROM chunks" in sql
    assert "section = ?" in sql
    assert args == (PID, PID, SEC_A), (
        "参数个数与占位符对不上 —— SQLite 会直接报错，或静默绑错列")


def test_只有小节没有论文时也要能编译():
    sql, args = _scope_clause("", SEC_A)
    assert args == (SEC_A,) and "section = ?" in sql


def test_子查询必须同时限定paper_id():
    """否则同名小节会把**别的论文**的段落也收进来。"""
    sql, _ = _scope_clause(PID, SEC_A)
    assert sql.count("?") == 3, "paper 维 + 子查询里两个占位符都要在"


def test_空白小节等同没设():
    assert _scope_clause(PID, "   ") == _scope_clause(PID, "")


# ── ② 端到端：小节过滤真的生效 ────────────────────────────────────

def test_限定小节时召回全部落在那一节(db):
    r = _r(db)
    out = r.retrieve(ONLY_A, top_k=8, paper_scope=PID, section=SEC_A)
    assert out, "这一节里明明有这个词"
    assert {h["section"] for h in out} == {SEC_A}


def test_小节过滤不误伤别的论文的同名小节(db):
    """`SEC_A` 在第二篇里也存在 —— 限定时不能把它收进来。"""
    r = _r(db)
    out = r.retrieve("alpha", top_k=20, paper_scope=PID, section=SEC_A)
    assert out, "至少要有命中才谈得上'没误伤'"
    assert {h["paper_id"] for h in out} == {PID}


def test_不设小节时两篇都能进(db):
    r = _r(db)
    out = r.retrieve("alpha", top_k=20, paper_scope="")
    assert {h["paper_id"] for h in out} == {PID, PID2}


def test_小节里没有的词召回为空(db):
    """0 命中是**正常结果**，不是故障 —— 降级由调用方处理。"""
    r = _r(db)
    assert r.retrieve(ONLY_B, top_k=8, paper_scope=PID, section=SEC_A) == []


# ── ③ has_section 三态 ────────────────────────────────────────────

def test_has_section_存在时为True(db):
    assert _r(db).has_section(PID, SEC_A) is True


def test_has_section_不存在时为False(db):
    assert _r(db).has_section(PID, "ZZZ 没有这一节 ZZZ") is False


def test_has_section_查不动时为None_不是False(db, tmp_path):
    """⚠「查不到」与「没有」必须分开（`paper_exists` / `paper_exists_flag` 同族）。

    合成 False 的后果：论文刚导入完、库锁住的瞬间，界面会说
    「这一篇里没有这一节」—— 让用户以为论文被改过了。
    """
    missing = tmp_path / "nope.db"          # 文件根本不存在
    assert _r(missing).has_section(PID, SEC_A) is None


def test_has_section_库路径根本打不开时也是None(db, tmp_path):
    """⚠⚠ 这一条不是重复，是补上**另一条**走得到 `except` 的路。

    实测：`sqlite3.connect("不存在的路径")` **不抛异常** ——
    它会当场建一个空库文件，然后走「表里没有 chunks」那一支返回 None。
    ⇒ 变异台把 `except: return None` 改成 `return False` 时，
      只靠上面那条判据**根本不会红**（那条压根没进那个 except）。
    「查不动」的另一条真实成因是路径根本打不开
    （数据根指向目录、权限不足、磁盘满），那才会抛。
    """
    as_dir = tmp_path / "not_a_file"
    as_dir.mkdir()
    try:
        got = _r(as_dir).has_section(PID, SEC_A)
    except Exception as e:      # 装置不忠实时要看得见
        pytest.skip("sqlite3.connect 对目录的行为与预期不符：%s" % e)
    assert got is None, (
        "库路径打不开时返回了 %r —— 「查不到」被渲染成「没有这一节」" % (got,))


def test_has_section_参数为空时是None_不是False(db):
    r = _r(db)
    assert r.has_section(PID, "") is None
    assert r.has_section("", SEC_A) is None


# ── ④ section_overview：小节的开头，不是整篇的开头 ────────────────

def test_section_overview只给那一节(db):
    r = _r(db)
    out = r.section_overview(PID, SEC_A, 4)
    assert out, "这一节存在却返回空"
    assert {h["section"] for h in out} == {SEC_A}


def test_section_overview必须标出自己不是命中(db):
    r = _r(db)
    out = r.section_overview(PID, SEC_A, 4)
    assert all(h.get("match") == "section_overview" for h in out), (
        "调用方靠这个标记如实说「这是这一节的原文，不是按问题定位的段落」")


def test_section_overview小节不存在时返回空_不退回整篇(db):
    r = _r(db)
    assert r.section_overview(PID, "ZZZ 没有这一节 ZZZ", 4) == [], (
        "退回整篇会让界面说「下面给的是这一节」而它压根不存在")


def test_section_overview尊重skip_ids(db):
    r = _r(db)
    first = r.section_overview(PID, SEC_A, 2)
    ids = {h["chunk_id"] for h in first}
    second = r.section_overview(PID, SEC_A, 4, ids)
    assert not (ids & {h["chunk_id"] for h in second}), (
        "多轮追问时把刚给过的段又给一遍 —— 实测 5 轮里 3 轮新增 0 段")


def test_section_overview与paper_overview给的不是同一类内容(db):
    """核心区别：这一节的开头 ≠ 论文的开头。

    ⚠ 第一版写的是「两者块集合不相交」，**实测不成立**：
      `paper_overview` 按文档序取前 N 块，而一篇论文的前 N 块里
      **天然包含每一节的首块**（实测交集 = SEC_A 的第 0 块）。
      那是文档顺序的性质，不是缺陷。
    ⇒ 真正要钉的性质是「退化目标换了个地方」：
      · section_overview 全部来自那一节（不含 Abstract、不含别节）
      · paper_overview 里**有**那一节以外的块
      两条合起来才说明「跳到这一节」与「跳到论文开篇」是不同的结果。
    """
    r = _r(db)
    sec = r.section_overview(PID, SEC_A, 4)
    pap = r.paper_overview(PID, 4)
    assert sec and pap
    assert {h["section"] for h in sec} == {SEC_A}
    assert {h["section"] for h in pap} - {SEC_A}, (
        "整篇开篇里没有任何别的节 —— 那说明夹具退化成了只有一节，"
        "验不出两个降级目标的区别")


# ── ⑤ 签名纪律：section 必须默认空 ───────────────────────────────

def test_签名纪律_section该必填的必填_该默认空的默认空():
    """⚠ 第一版写的是 `default == empty or fn is has_section` ——
    两个新函数的 `section` 都是必填，于是那个 `or` 右边恒真、
    整条断言近乎恒真。恒真判据比没有判据更坏：它占着一个绿位。
    ⇒ 拆成三条各自能红的断言。
    """
    for fn in (PaperRetriever.has_section, PaperRetriever.section_overview):
        sig = inspect.signature(fn)
        assert "section" in sig.parameters, f"{fn.__name__} 没有 section 参数"
        # 这两个是「关于某一个具体小节」的查询，没有 section 无从谈起
        assert sig.parameters["section"].default is inspect.Parameter.empty, (
            f"{fn.__name__} 的 section 应该必填 —— "
            "空小节名会让它在全篇里乱匹配")

    # 但 `retrieve` 是通用入口：section 必须是**可选**的，
    # 否则每一个既有调用方都要改（而且它们不传就等于全库检索）。
    sig = inspect.signature(PaperRetriever.retrieve)
    assert sig.parameters["section"].default == "", (
        "retrieve 的 section 必须默认空串 —— "
        "默认非空会让不传参的调用方行为突变")
