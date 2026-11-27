# -*- coding: utf-8 -*-
"""作用域检索 0 命中时，**它对用户说的话必须是真的**。

## 缺陷（2026-10-04 实测复现）
传一个库里根本不存在的 `paper_id`，`retrieve_sources_detailed` 回：

    来源 0 条 / state='empty' / reason='本地论文库已检索，没有命中'
    status 的键只有 ['reason', 'state']

「**已检索**」三个字是假的：那一篇连检索范围都不存在
（`_scope_clause` 编译成 `paper_id = ?`，命中 0 行，
`paper_overview` 也取不到，于是落进 `RETR_EMPTY`）。

而 `indexer/search.py:581` 的 docstring **早就把这件事推给调用方**：

    ⚠ 这里刻意**不**校验 paper_id 是否存在：不存在的 id 会让查询命中 0 条，
    而调用方（`retrieve_sources_detailed`）需要从「0 条」里分清
    「这篇不在库里」和「这篇里没有对应段落」两种情况。

⇒ 承诺在库层、违约在调用方，而且**违约了很久没被发现**：
界面那句话读起来完全通顺，只是假的。

## 三种 0 现在必须各说各话

| 情形 | state | 措辞里不许出现 |
|---|---|---|
| 这个 id 库里没有 | `scope_missing` | 「已检索」 |
| 论文在、0 个正文块（扫描版 PDF） | `scope_no_text` | 「已检索」 |
| 片段已全部展示过 | `scoped_exhausted`（既有） | — |

⚠ `scoped_no_text` 之所以要**排在 `scoped_exhausted` 前面**：
`exclude_chunks` 是**上一个会话**带过来的 chunk_id 集合。
一篇 0 正文的论文配上非空 `exclude_chunks`，会被说成
「这一篇的可读片段已经全部看过了」—— 而事实是「这一篇一段都没有」。
用户刚导入完看到「已经全部看过了」会以为读完了，**比原谎报更难发现**。

## ⚠⚠ 为什么自建库而不是读真库
根 `tests/conftest.py` 会先把 `ASSISTANT_DATA_DIR` 设成沙箱，
本文件里的 `setdefault` 因此什么也没做 ⇒ 检索器对着空沙箱返回
`state=empty`，症状长得**完全像产品坏了**。
（`test_scoped_fallback_sections.py` 的 docstring 记了同一个坑的第一次。）
更根本的原因：`memory_store/papers.db` 是真库，只读。
"""
import os
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402

from app.backend.chat import (  # noqa: E402
    RETR_SCOPE_MISSING, RETR_SCOPE_NO_TEXT)

# 照 tests/app/backend/test_scoped_fallback_sections.py 的真实契约抄 ——
# 检索器里有 `except Exception: return []`，schema 不对会被静默吞掉。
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

# ⚠ 正文必须够长：`paper_overview` 有 `OVERVIEW_MIN_CHARS` 下限，
#   太短会被整条滤掉 ⇒ hits 空 ⇒ 症状是「status 里连 scoped 都没有」，
#   长得像产品坏了。同一份夹具缺件已经栽过一次（见上面那份文件）。
BODY = (
    "In this section we describe the method in detail. " * 12 +
    "Section %d contains experimental evidence collected on three public "
    "benchmarks. The ablation below isolates each component and reports "
    "the corresponding metric with standard deviation over five seeds."
)
SECTIONS = ["Abstract", "1 Introduction", "2 Method", "3 Setup",
            "4 Results", "10 Conclusion", "References"]

# 库里真实存在的论文（带正文）
REAL_ID = "2305.16291v1"
# 同一 base、不同后缀形态：用来验「你少打了 vN」的提示
NEAR_ID = "2307.12345v2"
# 只有 base、没有后缀的论文：用来验反方向（库里没后缀、你多打了）
BARE_ID = "2402.12939"
# 扫描件论文：papers 里有行、chunks 一行都没有
SCAN_ID = "2601.55555v1"
# 形态相近但**不是**版本号后缀的邻居：正则必须把它们排除掉
DECOY_A = "2607.12345zzz"
DECOY_B = "2607.12345vzzz"

NO_HIT = "完全不存在的一个词zzz"


def _build(path: Path):
    con = sqlite3.connect(str(path))
    for sql in _SCHEMA:
        con.execute(sql)
    con.executemany(
        "INSERT INTO papers (id,title,abstract,year,meta_json) VALUES (?,?,?,?,?)",
        [(REAL_ID, "A Controlled Paper", "abstract", 2024, "{}"),
         (NEAR_ID, "Another Paper", "abstract", 2024, "{}"),
         (BARE_ID, "Bare Id Paper", "abstract", 2024, "{}"),
         # ⚠ 扫描件：**只插 papers 行，不插任何 chunk**
         (SCAN_ID, "A Scanned Paper", "no text layer", 2024, "{}"),
         (DECOY_A, "Decoy", "abstract", 2024, "{}"),
         (DECOY_B, "Decoy", "abstract", 2024, "{}")])
    fts_rows = []
    for pid in (REAL_ID, NEAR_ID, BARE_ID, DECOY_A, DECOY_B):
        for i, sec in enumerate(SECTIONS):
            body = BODY % i
            cur = con.execute(
                "INSERT INTO chunks (paper_id,seq,text,section,tokens) "
                "VALUES (?,?,?,?,?)", (pid, i, body, sec, len(body) // 4))
            fts_rows.append((body, cur.lastrowid, pid))
    con.execute("CREATE VIRTUAL TABLE chunks_fts USING fts5("
                "text, chunk_id UNINDEXED, paper_id UNINDEXED, "
                "tokenize = 'unicode61')")
    con.executemany("INSERT INTO chunks_fts(text,chunk_id,paper_id) "
                    "VALUES (?,?,?)", fts_rows)
    con.commit()
    con.close()
    return path


@pytest.fixture
def db(tmp_path, monkeypatch):
    path = _build(tmp_path / "papers.db")
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    return path


def _run(db_path, query=NO_HIT, paper_id="", exclude_chunks=None, top_k=3):
    import app.backend.chat as C
    C._papers_db_path = lambda: Path(db_path)
    return C.retrieve_sources_detailed(
        query, top_k=top_k, paper_id=paper_id, exclude_chunks=exclude_chunks)


# ── ① 核心：库里没有这一篇，不再说「已检索」 ──────────────────────

def test_装置前提_库里确实没有这个id(db):
    """先证明「这个 id 不在库里」——否则后面测的就不是这条路径了。"""
    import indexer.search as S
    r = S.PaperRetriever(db_path=str(db))
    d = r.scope_diagnosis("9999.99999v9")
    assert d.get("state") == "missing", d
    assert d.get("near") == [], d


def test_不存在的id必须报scope_missing而不是empty(db):
    _out, st = _run(db, paper_id="9999.99999v9")
    assert st.get("state") == "scope_missing", \
        "库里没有这一篇，却被说成「已检索，没有命中」：%r" % st
    assert st.get("scoped_paper") == "9999.99999v9", st


@pytest.mark.parametrize("bad", ["scope_missing", "scope_no_text"])
def test_作用域零命中时措辞里不许说已检索(db, bad):
    """「已检索」对这两种情形都是假的：一个没范围，一个没有正文。"""
    pid = "9999.99999v9" if bad == "scope_missing" else SCAN_ID
    _out, st = _run(db, paper_id=pid)
    assert st.get("state") == bad, st
    blob = "%s %s" % (st.get("reason", ""), st.get("hint", ""))
    assert "已检索" not in blob, \
        "对「%s」说「已检索」是谎报：%r" % (bad, blob)


def test_必须给出下一步而不只是一句否定(db):
    _out, st = _run(db, paper_id="9999.99999v9")
    assert (st.get("hint") or "").strip(), \
        "只说「没有」不给下一步，用户干瞪眼：%r" % st


# ── ② 相近 id：最常见的是少打了 vN 后缀 ──────────────────────────

def test_少打了版本号后缀时必须指出库里那个真实id(db):
    _out, st = _run(db, paper_id="2307.12345")
    assert st.get("state") == "scope_missing", st
    assert NEAR_ID in (st.get("scoped_near") or []), \
        ("库里有 %s，而用户问的是 %s —— 差一档可用性，"
         "用户看到就能立刻知道是自己少打了后缀：%r"
         % (NEAR_ID, "2307.12345", st.get("scoped_near")))
    assert NEAR_ID in (st.get("reason") or ""), \
        "相近 id 必须出现在给用户看的那句话里：%r" % st.get("reason")


def test_多打了后缀时也要能指出真实id(db):
    _out, st = _run(db, paper_id="2402.12939v9")
    assert st.get("state") == "scope_missing", st
    assert BARE_ID in (st.get("scoped_near") or []), st.get("scoped_near")


def test_形态相近但不是版本号后缀的邻居不许被当成候选(db):
    """`%s` / `vzzz` 都不是 `base v<数字>` ⇒ 列出来就是在误导用户。"""
    _out, st = _run(db, paper_id="2607.12345")
    near = st.get("scoped_near") or []
    assert DECOY_A not in near and DECOY_B not in near, \
        "把 %s / %s 当成「你少打了后缀」是假的：%r" % (DECOY_A, DECOY_B, near)
    assert near == [], near


def test_没有相近id时不给候选(db):
    _out, st = _run(db, paper_id="9999.99999v9")
    assert not (st.get("scoped_near") or []), st


# ── ③ 扫描件：论文在、0 正文块 ───────────────────────────────────

def test_0正文的论文必须报scope_no_text(db):
    _out, st = _run(db, paper_id=SCAN_ID)
    assert st.get("state") == "scope_no_text", \
        "论文在库里但没有正文，却被说成「已检索，没有命中」：%r" % st


def test_0正文时必须点出最可能的原因(db):
    """扫描版 PDF 是主因；不给线索用户只会反复重导同一个文件。"""
    _out, st = _run(db, paper_id=SCAN_ID)
    blob = "%s %s" % (st.get("reason", ""), st.get("hint", ""))
    assert "扫描" in blob and "OCR" in blob, \
        "没说清「多半是扫描件、可以 OCR」：%r" % blob


def test_0正文不许被说成已全部看过(db):
    """⚠ 排序守卫：exclude_chunks 来自**上一个会话**，非空不代表读过。
    0 正文的论文配上它，会被说成「片段已全部展示过」——
    用户刚导入完看到「已经全部看过了」会以为读完了。"""
    import indexer.search as S
    r = S.PaperRetriever(db_path=str(db))
    other = r.paper_overview(REAL_ID, top_k=2)
    seen = [h["chunk_id"] for h in other]
    assert seen, "夹具缺件：拿不到任何已展示过的 chunk_id，测不到排序"

    _out, st = _run(db, paper_id=SCAN_ID, exclude_chunks=seen)
    assert st.get("state") != "scoped_exhausted", \
        "一篇 0 正文的论文被说成「片段已全部看过了」：%r" % st
    assert st.get("state") == "scope_no_text", st


# ── ④ 回归：正常路径一个字都不能变 ───────────────────────────────

def test_有正文的论文仍然走降级而不是新状态(db):
    """夹具里 `REAL_ID` 有 7 段正文，NO_HIT 查不到 ⇒ 必须仍是 scoped_fallback。
    这条守住「新增诊断别把既有降级路径吃掉」。"""
    _out, st = _run(db, paper_id=REAL_ID)
    assert st.get("scoped_fallback"), \
        "既有降级路径被新分支吃掉了：%r" % sorted(st)
    assert st.get("state") != "scope_missing", st
    assert st.get("state") != "scope_no_text", st


def test_能命中的提问照常给来源(db):
    out, st = _run(db, query="experimental evidence benchmarks",
                   paper_id=REAL_ID)
    assert st.get("state") == "ok", st
    assert out, "能命中的提问却没给来源：%r" % sorted(st)
    assert all(s.get("paper_id") == REAL_ID for s in out), \
        "作用域检索跑到了别的论文：%r" % [s.get("paper_id") for s in out]


def test_没有作用域时不受影响(db):
    """全库检索 0 命中仍是 `empty` —— 那句话在那里**是真的**
    （库确实正常、确实查了、确实没命中）。不该被新状态劫持。"""
    out, st = _run(db, query=NO_HIT)
    assert st.get("state") in ("ok", "empty"), \
        "无作用域的 0 命中被改成了别的状态：%r" % st


def test_空的paper_id不触发诊断(db):
    _out, st = _run(db, paper_id="")
    assert st.get("state") in ("ok", "empty"), st


# ── ⑤ 库层诊断本身的三态 + 降级 ───────────────────────────────

@pytest.mark.parametrize("pid,expect", [
    (REAL_ID, "ok"),
    (SCAN_ID, "no_text"),
    ("9999.99999v9", "missing"),
    ("", "no_scope"),
])
def test_scope_diagnosis三态(db, pid, expect):
    import indexer.search as S
    r = S.PaperRetriever(db_path=str(db))
    assert r.scope_diagnosis(pid).get("state") == expect, \
        (pid, r.scope_diagnosis(pid))


def test_scope_diagnosis有正文时给出块数(db):
    import indexer.search as S
    r = S.PaperRetriever(db_path=str(db))
    d = r.scope_diagnosis(REAL_ID)
    assert d.get("chunks") == len(SECTIONS), d


def test_库连papers表都没有时必须说error而不是missing(tmp_path):
    """混成 `missing` 会把 schema 问题说成「用户的 id 打错了」——
    两者的修法完全相反。"""
    import indexer.search as S
    p = tmp_path / "empty.db"
    con = sqlite3.connect(str(p))
    con.execute("CREATE TABLE chunks (id INTEGER PRIMARY KEY, paper_id TEXT, "
                "seq INTEGER, text TEXT, section TEXT, tokens INTEGER)")
    con.commit()
    con.close()
    d = S.PaperRetriever(db_path=str(p)).scope_diagnosis(REAL_ID)
    assert d.get("state") == "error", d


def test_诊断自己查不动时chat层说error且不装懂(db, monkeypatch):
    """诊断炸了就说查不动 —— 不能顺着落到「已检索，没有命中」。"""
    import indexer.search as S
    real = S.PaperRetriever.scope_diagnosis

    def boom(self, paper_id):
        return {"state": "error", "chunks": 0, "near": [],
                "detail": "OperationalError: database is locked"}

    monkeypatch.setattr(S.PaperRetriever, "scope_diagnosis", boom)
    _out, st = _run(db, paper_id="9999.99999v9")
    assert st.get("state") == "error", st
    assert "已检索" not in (st.get("reason") or ""), st
    assert real is not boom, "monkeypatch 没生效，这条测了个寂寞"


# ── ⑥ 诊断方法自己不许把事情弄得更糟 ────────────────────────────

def test_诊断方法缺失时不能崩掉整条路(db, monkeypatch):
    """⚠ 真实踩到过：`tests/e1/test_overview_not_degraded.py` 的
    `_FakeRetriever` 替身没有 `scope_diagnosis` ⇒ `AttributeError`
    从 chat.py 那一行直接冒出去，整个 `retrieve_sources_detailed` 炸掉。

    诊断的存在意义是「把谎报换成实话」，它自己抛异常就把
    「说得不准」升级成「整条路挂掉」—— 那比原来更糟。
    ⇒ 判据钉住：诊断炸了也要返回一个**状态**，不是异常。
    """
    import indexer.search as S

    def gone(self, paper_id):
        raise AttributeError("'_FakeRetriever' object has no attribute "
                             "'scope_diagnosis'")

    monkeypatch.setattr(S.PaperRetriever, "scope_diagnosis", gone)
    _out, st = _run(db, paper_id="9999.99999v9")
    assert st.get("state") == "error", \
        "诊断方法自己抛异常时必须回一个状态，不能把异常冒出去：%r" % st
    assert "已检索" not in (st.get("reason") or ""), st


# ── ⑦ 投递：载荷算对了，事件还得真的发得出去 ──────────────────────
#
# ⚠⚠ `scoped_fallback` 当年踩过这个坑（`test_overview_not_degraded.py`
#   的白名单那条记着）：条件算对了，而 `if` 里的白名单没列那个字段，
#   界面那行提示**从来没执行过**，且没有任何报错。
#   新状态必须同样过 `needs_local_search_notice` 这一关，
#   且 `local_search_notice` 是**整份**透传（不是白名单裁剪）。

@pytest.mark.parametrize("st", [RETR_SCOPE_MISSING, RETR_SCOPE_NO_TEXT])
def test_新状态必须过投递门(st):
    import app.backend.chat as C
    rstat = {"state": st, "reason": "因为", "hint": "下一步"}
    assert C.needs_local_search_notice(rstat), \
        "%s 不会被投递 ⇒ 后端算对了、界面永远收不到（死代码）" % st


@pytest.mark.parametrize("st", [RETR_SCOPE_MISSING, RETR_SCOPE_NO_TEXT])
def test_投递的载荷必须带上原因和下一步(st):
    import app.backend.chat as C
    rstat = {"state": st, "reason": "因为", "hint": "下一步",
             "scoped_near": ["2305.16291v1"]}
    out = C.local_search_notice(rstat)
    assert out, "%s 拿到 None ⇒ 界面什么都不显示" % st
    for k in ("state", "reason", "hint"):
        assert k in out, "载荷被裁剪掉了 %s：%r" % (k, sorted(out))


def test_ok与skipped仍然不投递():
    """既有行为一个字不许变。"""
    import app.backend.chat as C
    assert not C.needs_local_search_notice({"state": "ok"})
    assert not C.needs_local_search_notice({"state": "skipped"})
    assert not C.needs_local_search_notice({})


def test_新状态常量没有混进ok或skipped那档():
    """把新状态写成 'ok' 会让投递门直接跳过 —— 一行字的不小心。"""
    assert RETR_SCOPE_MISSING not in ("ok", "skipped")
    assert RETR_SCOPE_NO_TEXT not in ("ok", "skipped")
    # 且两个新状态必须**不同**：相同的话界面没法区分那两种情况
    assert RETR_SCOPE_MISSING != RETR_SCOPE_NO_TEXT
