# -*- coding: utf-8 -*-
"""降级横幅里那份「这篇的小节」必须真的可用、真的不夸大。

## 缺陷背景（2026-10-03）
降级时横幅一直建议「带上论文里的原词（**章节名**）」，却**从不列出那些词**。
用户被建议「带上章节名」，得自己退出对话去翻目录 ——
而「这篇的结论是什么」恰恰是读论文时最常问的一句。

## 为什么不改成「自动定位到小节」（重要）
真库 12 篇实测（PID 含 conclusion 段），加章节词后的精度：

    结论    12/12 命中 精度 1.00  ← 做得来
    超参     7/12 命中 精度 0.00
    未来工作  7/12 命中 精度 0.14
    基线    10/12 命中 精度 0.00

⇒ 统一加进去会让「作者承认的局限」命中引言里讲**别人**局限的段落，
**看起来有依据、实则答非所问**，比老实退回开篇坏得多
（`skills/research/arxiv_search.py:191-193` 当初拒绝「方法/贡献」就是同一理由）。

⇒ 所以本笔**只列出来让用户自己挑**，不做自动定位。

## ⚠⚠ 为什么自建库而不是读真库
第一版这个文件用 `os.environ.setdefault("ASSISTANT_DATA_DIR", …memory_store)`
然后直查真库 —— **在 pytest 下必然读不到**：

    tests/../conftest.py:56  os.environ.setdefault("ASSISTANT_DATA_DIR", _SANDBOX)
    conftest.py:33  「带着 ASSISTANT_DATA_DIR 跑 pytest 会绕开整个沙箱」

根 conftest **先**设了沙箱，文件里的 `setdefault` 因此什么也没做
⇒ 检索器对着空沙箱返回 `state=empty`，而症状是「判据红」，
**长得完全像产品坏了**。⇒ 照 `tests/app/test_local_search_status.py`
  的 `_SCHEMA` 自建一份可控的库。
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402

# 照 tests/app/test_local_search_status.py 的真实契约抄 ——
# 检索器里有 `except Exception: return []`，schema 不对会被**静默吞掉**
# 表现为「全是 empty」而不是报错。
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

# ⚠⚠ 正文必须够长：`paper_overview`（`indexer/search.py:2176`）有
#   `if len(t) < self.OVERVIEW_MIN_CHARS: continue` —— 正文太短会被
#   **整条滤掉**，于是 `hits` 空 → 走到 `RETR_EMPTY`，
#   现象是「status 里连 scoped 都没有」，长得完全像产品坏了。
#   ⇒ 这是**夹具缺件**，第一版就栽在这里。
BODY = (
    "In this section we describe the method in detail. " * 12 +
    "Section %d contains experimental evidence collected on three public "
    "benchmarks. The ablation below isolates each component and reports "
    "the corresponding metric with standard deviation over five seeds."
)

# 故意用**非字典序**的小节名：真库里就有 '10 Conclusion' 与 '2 Method'，
# 用 DISTINCT 的默认字典序会把 10 排到 2 前面（library.py:1839 的原话）。
# ⚠⚠ 夹具必须**多于 cap=12 节**，否则「排序」与「不排序」在结果上完全一样 ——
#   第一版只有 6 节，全在 cap 内，于是「排序方向反了」与「完全不排序」
#   两个变异都 rc=0。**夹具缺件，不是守卫失效。**
#   结论段刻意放在 **seq 20**（正文顺序的最后），
#   模拟真库里「结论在论文末尾」的真实分布。
SECTIONS = (
    ["Abstract", "1 Introduction", "2 Related Work", "3 Method",
     "4 Setup", "5 Dataset", "6 Metrics", "7 Implementation",
     "8 Training", "9 Ablation", "10 Baselines", "11 Results",
     "12 Threats", "13 Ethics", "14 Reproducibility", "15 Cost",
     "16 Limitations", "17 Future Work", "18 Acknowledgement",
     "19 Appendix Index"]
    + ["10 Conclusion"] + ["References"]
)


@pytest.fixture
def db(tmp_path, monkeypatch):
    import sqlite3
    path = tmp_path / "papers.db"
    con = sqlite3.connect(str(path))
    for sql in _SCHEMA:
        con.execute(sql)
    con.execute("INSERT INTO papers (id,title,abstract,year,meta_json) "
                "VALUES (?,?,?,?,?)",
                ("p1", "A Controlled Paper", "abstract", 2024, "{}"))
    fts_rows = []
    for i, sec in enumerate(SECTIONS):
        cur = con.execute(
            "INSERT INTO chunks (paper_id,seq,text,section,tokens) "
            "VALUES (?,?,?,?,?)", ("p1", i, BODY % i, sec, len(BODY % i) // 4))
        fts_rows.append((BODY % i, cur.lastrowid, "p1"))
    con.execute("CREATE VIRTUAL TABLE chunks_fts USING fts5("
                "text, chunk_id UNINDEXED, paper_id UNINDEXED, "
                "tokenize = 'unicode61')")
    con.executemany("INSERT INTO chunks_fts(text,chunk_id,paper_id) "
                    "VALUES (?,?,?)", fts_rows)
    con.commit()
    con.close()
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    return path


# 检索词刻意与任何一块正文都不匹配 ⇒ 必须触发 scoped_fallback
NO_HIT = "完全不存在的一个词zzz"


def _run(db_path, query=NO_HIT, top_k=3):
    import app.backend.chat as C
    C._papers_db_path = lambda: Path(db_path)
    return C.retrieve_sources_detailed(query, top_k=top_k, paper_id="p1")


# ── ① 降级时真的列出了本篇的小节 ───────────────────────────────

def test_装置前提_这条提问确实触发降级(db):
    _out, st = _run(db)
    assert st.get("scoped_fallback"), \
        "装置前提不成立：status=%r —— 测的就不是降级那条路径" % sorted(st)


def test_降级时必须给出可选的小节名(db):
    _out, st = _run(db)
    secs = st.get("scoped_sections")
    assert secs, ("降级时一个可选的小节名都没给 —— 而横幅正建议用户"
                  "「带上论文里的原词（章节名）」")
    assert all(isinstance(s, str) and s.strip() for s in secs), secs


def test_清单必须来自本篇而不是别处(db):
    # ⚠ 用**问结论**那条查询：夹具里结论段在正文第 20 位，
    #   而 cap=12 ⇒ 用无提示词的查询时它本就不该露出来。
    #   （第一版夹具只有 6 节时这条不需要考虑，改夹具后必须跟着改。）
    _out, st = _run(db, query="这篇的结论是什么")
    assert st.get("scoped_paper") == "p1", st.get("scoped_paper")
    assert "10 Conclusion" in (st.get("scoped_sections") or []), \
        "本篇明明有 '10 Conclusion' 段：" + str(st.get("scoped_sections"))


# ── ② 与 papers 端点的 sections 同源、顺序是正文顺序 ───────────

def test_与papers端点的sections同源(db):
    import app.backend.chat as C
    import app.backend.library as L
    _out, st = _run(db)
    C._papers_db_path = lambda: Path(db)
    conn = L._connect(Path(db))
    try:
        ref = L._sections_of(conn, "p1")
    finally:
        conn.close()
    got = st.get("scoped_sections") or []
    assert got == ref[:len(got)], \
        "横幅清单与「按小节浏览」不是同一份：横幅=%r 端点=%r" % (got, ref)
    assert st.get("scoped_sections_total") == len(ref), (
        "总数对不上：横幅说 %s，端点有 %d"
        % (st.get("scoped_sections_total"), len(ref)))


def test_顺序必须是正文顺序而不是字典序(db):
    _out, st = _run(db)
    secs = st.get("scoped_sections") or []
    # SECTIONS 里 '10 Conclusion' 排在 '3 Experiments' 之后（seq 更大），
    # 字典序会把它排到 '1 Introduction' 前面。
    # ⚠ 夹具扩到 21 节后，这里用仍在正文里、且字典序会排错的那一对：
    #   '10 Baselines'（seq 9）在 '2 Related Work'（seq 2）**之后**，
    #   字典序却会把 '1…' '10…' '11…' 全挤到 '2…' 前面。
    assert secs.index("2 Related Work") < secs.index("10 Baselines"), \
        "小节顺序是字典序，不是正文顺序：" + str(secs[:8])


# ── ③ 截断如实报总数，且 cap 只截展示 ─────────────────────────

def test_cap不得改变总数只截展示(db):
    import app.backend.chat as C
    C._papers_db_path = lambda: Path(db)
    a, ta = C._paper_sections("p1", cap=12)
    b, tb = C._paper_sections("p1", cap=3)
    assert ta == tb, "总数随 cap 变了 ⇒ cap 参与了统计而不只是截展示"
    assert b == a[:3], "cap 截断不是取前缀"


def test_截断时必须报出藏起来的小节数(db):
    # ⚠ 旧版这里还会额外插 14 个 Appendix 块；夹具扩到 21 节后
    #   那是**重复**（36 ≠ 21）。留着会让「总数」这个判据测的是
    #   两份数据的和。删掉，让总数就是夹具自己的节数。
    import app.backend.chat as C
    C._papers_db_path = lambda: Path(db)
    _out, st = _run(db)
    secs = st.get("scoped_sections") or []
    total = st.get("scoped_sections_total")
    # ⚠ 节数**不抄常量**，直接从夹具常量算 ——
    #   我手写 21 而实际是 22，白红了一轮。
    assert total == len(SECTIONS), (total, len(SECTIONS))
    assert len(secs) == 12, len(secs)
    assert total > len(secs), "截断了却没有可比对的总数"


# ── ④ 相关度排序（2026-10-03 补：排序不是锦上添花，是必要的）────
#
# 真库实测：横幅给的是**正文顺序的前 cap 节**，而结论/局限/讨论都在
# **论文末尾** ⇒ 照第一版横幅做，12 篇里只有 **4 篇**的结论段露得出来。
# 按问题相关度排序后变成 **11/12**。
#
# ⚠ 排序**只排序、不筛选**：不相关的那些仍在列表里，只是靠后。
#   排错的后果 = 那一节排后面，用户仍能看到；
#   拿同一张表去**决定答案**的后果 = 无关内容冒充答案（最坏）。
#   这条边界写在 `_SECTION_NAME_HINTS` 的注释里。

def test_问结论时结论段必须落进可见的前cap(db):
    import app.backend.chat as C
    C._papers_db_path = lambda: Path(db)
    _out, st = _run(db, query="这篇的结论是什么")
    secs = st.get("scoped_sections") or []
    assert secs, st
    # 夹具里结论段在**正文顺序第 20 位**，而 cap=12
    unranked, _ = C._paper_sections("p1", "", cap=12)
    assert "10 Conclusion" not in unranked, (
        "夹具前提失效：结论段本就在前 12 位，排序与否看不出差别")
    assert "10 Conclusion" in secs, (
        "问的是结论，结论段却没出现在可见清单里：" + str(secs))


def test_排序不得丢掉任何小节(db):
    import app.backend.chat as C
    C._papers_db_path = lambda: Path(db)
    unranked, total = C._paper_sections("p1", "", cap=1000)
    ranked, total2 = C._paper_sections("p1", "这篇的结论是什么", cap=1000)
    assert total == total2 == len(unranked)
    assert sorted(ranked) == sorted(unranked), \
        "排序**丢**了小节 —— 只该重排，不该筛掉"
    assert len(ranked) == len(unranked)


def test_与问题无关的查询必须保持正文顺序(db):
    import app.backend.chat as C
    C._papers_db_path = lambda: Path(db)
    a, _ = C._paper_sections("p1", "", cap=1000)
    b, _ = C._paper_sections("p1", "完全无关的一个问题", cap=1000)
    assert a == b, "不相关的查询不该改变顺序（默认应是正文顺序）"


def test_排序函数是纯函数_不改原列表(db):
    import app.backend.chat as C
    src = ["Abstract", "1 Introduction", "5 Conclusion"]
    copy = list(src)
    C._rank_sections_for_query(src, "这篇的结论是什么")
    assert src == copy, "排序就地改了入参"


def test_负控_排序只影响排序_不影响是否给结果(db):
    """问一个完全无关的词时，结论段可能排后面，但**不能消失**。"""
    import app.backend.chat as C
    C._papers_db_path = lambda: Path(db)
    secs, total = C._paper_sections("p1", "误差来源", cap=1000)
    assert "10 Conclusion" in secs, "无关查询不该让任何小节消失"
    assert total == len(secs) == len(SECTIONS), (total, len(secs))


# ── 负控 ─────────────────────────────────────────────────────

def test_负控_拿不到库时降级不得炸(db, tmp_path, monkeypatch):
    """本笔在降级分支里多了一次库查询（`_paper_sections`）。
    那一层自己 `except Exception: return [], 0`，所以最坏情况是
    **没有清单**，而不是整条检索炸掉。

    ⚠⚠ 第一版这条**测不到那个 except 分支**：
      它把 `_papers_db_path` 指到不存在的库，而
      `retrieve_sources_detailed`（`chat.py:843`）有
          if not db.exists(): return [], {"state": RETR_NO_DB, ...}
      在**更早一层**就 return 了 ⇒ `_paper_sections` 压根没被调用。
      变异「把 `except Exception` 换成 `except ValueError`」因此 rc=0。
      **rc=0 的第一解释是变异无效** —— 而这次确实是：夹具没走到那条路。
    ⇒ 改成**直接测那个 helper**，让它自己撞上一个坏库。
    """
    import app.backend.chat as C
    bad = tmp_path / "corrupt.db"
    bad.write_bytes(b"this is definitely not a sqlite file")
    C._papers_db_path = lambda: Path(bad)
    secs, total = C._paper_sections("p1")
    assert secs == [] and total == 0, \
        "库读不了时必须安静地返回空清单，而不是抛异常：%r" % (secs,)

    # 整条链路在同样情形下也必须说得出发生了什么
    out, st = C.retrieve_sources_detailed(NO_HIT, top_k=3, paper_id="p1")
    assert isinstance(st, dict) and st.get("state"), st
    assert st.get("reason"), "拿不到库也必须说清发生了什么，不能只有状态码"
