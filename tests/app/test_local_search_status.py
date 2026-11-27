#!/usr/bin/env python3
# tests/app/test_local_search_status.py
#
# 被测对象：app/backend/chat.py 的 retrieve_sources_detailed
#           + RETR_* 状态常量
#
# 为什么钉：2026-10-01 实测确认，本地库检索在四种情况下**全部**塌成
# `return []`：库不存在 / 库是空的 / 索引不可用 / 检索抛异常。
# 调用方分不出来，界面上一个字都没有。
#
# 后果不是「少个功能」：用户问一个本该命中本地库的问题，拿到一份
# 凭参数知识编的、带假引用的回答，而且**无法与「库里确实没有这篇」区分**。
# 这与同一天修的 web_search_skipped 是同一类：系统没把状态传给该知道的人。
"""本地论文库检索的状态必须能被区分，不能全部塌成 []。"""

import re
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.backend import chat as chat_mod  # noqa: E402
from indexer.pipeline import cjk_segment  # noqa: E402
from app.backend.chat import (  # noqa: E402
    RETR_EMPTY, RETR_ERROR, RETR_NO_DB, RETR_NO_INDEX, RETR_OK, RETR_SKIPPED,
    retrieve_sources, retrieve_sources_detailed,
)


# schema 照抄真实库（memory_store/papers.db 里的定义）。
# 踩过两次坑，两次都是**桩的错**而不是代码的错：
#   1) 自己编了个 `fts5(text)` 简版，检索器按 chunk_id 过滤一条对不上；
#   2) schema 补对了但索引内容直接写原文 —— 真实导入走 `cjk_segment()`
#      按字分段（unicode61 不切中文），不处理就永远 0 命中。
# 造桩必须照真实契约造，否则测的是桩。而检索器里那两处
# `except Exception: return []` 会把这类错误**静默吞掉**，
# 表现为「测试全成 empty」而不是报错 —— 很容易误判成代码坏了。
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


def _make_db(path, chunks=3, fts=True):
    con = sqlite3.connect(str(path))
    for sql in _SCHEMA:
        con.execute(sql)
    fts_rows = []
    for i in range(chunks):
        pid = "p%d" % i
        con.execute("INSERT INTO papers (id,title,abstract,year,meta_json) "
                    "VALUES (?,?,?,?,?)", (pid, "可控生成 %d" % i, "abstract", 2024, "{}"))
        cur = con.execute("INSERT INTO chunks (paper_id,seq,text,section,tokens) "
                          "VALUES (?,?,?,?,?)", (pid, i, "可控生成 chunk %d" % i, "方法", 4))
        fts_rows.append((cjk_segment("可控生成 chunk %d" % i), cur.lastrowid, pid))
    # FTS 表只建一次 —— 建在插入循环里，第二轮就撞 "table already exists"
    if fts and fts_rows:
        con.execute("CREATE VIRTUAL TABLE chunks_fts USING fts5("
                    "text, chunk_id UNINDEXED, paper_id UNINDEXED, "
                    "tokenize = 'unicode61')")
        con.executemany("INSERT INTO chunks_fts(text,chunk_id,paper_id) "
                        "VALUES (?,?,?)", fts_rows)
    con.commit()
    con.close()
    return path


@pytest.fixture
def db_with_chunks(tmp_path):
    return _make_db(tmp_path / "papers.db", chunks=3)


@pytest.fixture
def db_empty(tmp_path):
    """库能打开、schema 在，但没有一行数据 —— 「没导入」的样子。"""
    path = tmp_path / "empty.db"
    _make_db(path, chunks=0, fts=False)
    return path


# ────────── 六种状态必须分得开 ──────────

def test_有命中_是_ok(db_with_chunks, monkeypatch):
    monkeypatch.setattr(chat_mod, "_papers_db_path", lambda: db_with_chunks)
    srcs, st = retrieve_sources_detailed("可控生成")
    assert st["state"] == RETR_OK
    assert st["count"] == len(srcs) >= 1
    assert srcs, "有命中时不该是空列表"


def test_库不存在_是_no_db(tmp_path, monkeypatch):
    monkeypatch.setattr(chat_mod, "_papers_db_path", lambda: tmp_path / "nope.db")
    srcs, st = retrieve_sources_detailed("可控生成")
    assert st["state"] == RETR_NO_DB
    assert srcs == []
    # 必须给得出可操作的下一步，否则「库不存在」对用户等于天书
    assert "ingest_dpr.py" in (st.get("hint") or ""), "没导入时要说清怎么导入"


def test_库是空的_是_no_index_而不是_empty(db_empty, monkeypatch):
    """空库和「库里没这篇」的现象完全一样，成因不同，修法完全不同。

    混成同一个状态 = 用户以为库里没有这篇，其实是没导入。
    """
    monkeypatch.setattr(chat_mod, "_papers_db_path", lambda: db_empty)
    srcs, st = retrieve_sources_detailed("可控生成")
    assert st["state"] == RETR_NO_INDEX
    assert srcs == []
    assert "ingest_dpr.py" in (st.get("hint") or "")


def test_库正常但没命中_是_empty(db_with_chunks, monkeypatch):
    monkeypatch.setattr(chat_mod, "_papers_db_path", lambda: db_with_chunks)
    srcs, st = retrieve_sources_detailed("完全不相干的词zzz")
    assert st["state"] == RETR_EMPTY
    assert srcs == []


def test_检索抛异常_是_error_不是静默(db_with_chunks, monkeypatch):
    monkeypatch.setattr(chat_mod, "_papers_db_path", lambda: db_with_chunks)

    class Boom:
        def __init__(self, *a, **k):
            pass

        def retrieve(self, *a, **k):
            raise RuntimeError("索引损坏")

    import indexer.search as search_mod
    monkeypatch.setattr(search_mod, "PaperRetriever", Boom)
    srcs, st = retrieve_sources_detailed("可控生成")
    assert st["state"] == RETR_ERROR
    assert "索引损坏" in st["reason"]
    assert srcs == []


def test_query_为空_是_skipped_不是失败():
    srcs, st = retrieve_sources_detailed("   ")
    assert st["state"] == RETR_SKIPPED
    assert srcs == []


def test_五种状态两两不同():
    """别把常量写成一样的值 —— 那整套判定就塌成一个分支了。"""
    vals = [RETR_OK, RETR_EMPTY, RETR_NO_DB, RETR_NO_INDEX,
            RETR_ERROR, RETR_SKIPPED]
    assert len(set(vals)) == len(vals)


# ────────── 旧契约不能破 ──────────

def test_retrieve_sources_仍然是列表(db_with_chunks, monkeypatch):
    """三个调用点 + 一堆测试都按列表用，不能为了加状态把契约改了。"""
    monkeypatch.setattr(chat_mod, "_papers_db_path", lambda: db_with_chunks)
    out = retrieve_sources("可控生成")
    assert isinstance(out, list)
    assert out and "n" in out[0]


def test_列表视图与详细视图结果一致(db_with_chunks, monkeypatch):
    monkeypatch.setattr(chat_mod, "_papers_db_path", lambda: db_with_chunks)
    a = retrieve_sources("可控生成")
    b, _ = retrieve_sources_detailed("可控生成")
    assert [x["paper_id"] for x in a] == [x["paper_id"] for x in b]


# ────────── B3：match/source 必须透传 ──────────

def test_match_source_透传到展示层(db_with_chunks, monkeypatch):
    """indexer/search.py 算出 match 就是为了不隐瞒「只命中了部分词」，
    在展示层丢掉等于白算。"""
    monkeypatch.setattr(chat_mod, "_papers_db_path", lambda: db_with_chunks)
    out = retrieve_sources("可控生成")
    assert out
    for s in out:
        assert "match" in s
        assert "source" in s
        # 2026-10-02 扩了第三个取值 `diffuse`（逐字精确命中但该词在全库
        # 泛用到没有指向性，如搜 "a" 精确路命中 826/864 块）。
        # 本用例守的是「match 透传到展示层」，枚举跟着检索层一起扩 ——
        # 小库里命中数低，diffuse 不会真的出现，行为断言在
        # tests/indexer/test_exact_match_diffuse.py。
        assert s["match"] in ("exact", "relaxed", "diffuse", "")


# ────────── SSE 事件接线 ──────────


def test_检索没命中时必须发_local_search_status():
    """不发光这条事件，前端那行提示就永远不会出现。"""
    src = (ROOT / "app" / "backend" / "chat.py").read_text(encoding="utf-8")
    assert '"type": "local_search_status"' in src
    # 不能寄生在别的分支里
    m = src.split('"type": "local_search_status"')[1][:200]
    assert "rstat" in m, "事件要带上 status 内容"


def _count_rule_occurrences_in_code():
    """数「通知规则」在**真实代码**里出现几次（注释/docstring 不算）。

    判据：`state not in (RETR_OK, RETR_SKIPPED)` 这条比较运算。
    用 AST 找 `ast.Compare` 节点，天然排除字符串与注释。
    """
    import ast

    src = (ROOT / "app" / "backend" / "chat.py").read_text(encoding="utf-8")
    hits = 0
    for node in ast.walk(ast.parse(src)):
        if not isinstance(node, ast.Compare):
            continue
        seg = ast.get_source_segment(src, node) or ""
        if "RETR_OK" in seg and "RETR_SKIPPED" in seg and "not in" in seg:
            hits += 1
    return hits


def test_ok_与_skipped_不发事件():
    """正常路径发「没检索到」是噪声。

    ⚠ 2026-10-03 **锚点重指 + 按本意加强**（判据意图一个字没动：
    「这个条件必须只有一处，复制到别的分支就会在正常路径上也发事件」）。

    ## 为什么改锚点

    原来数的是 `rstat.get("state") not in` 出现几次。2026-10-03 把这条规则
    从流式那一支的**内联表达式**抽成了 `needs_local_search_notice(rstat)` ——
    因为同步的两条路（`/chat`、`/api/chat/regenerate`）压根没有这条规则，
    「只有一处」的前提是「只有一条路需要它」。只有一路时「只有一处」
    等于「就这一处有」，一旦有三路，「只有一处」必须升级成
    「**规则只有一份，三路都调它**」。

    ⇒ 旧锚点数的不是「规则」，是「规则在某一个函数里的写法」。
      抽成函数后它数到 0 处，判红的是**锚点失效**，不是判据坏了。

    ## 为什么比重写前更强

    旧版只断「某一行长得像某个形状」（三处文本断言）。
    现在加了**行为**断言：健康态逐个返回 False、`ok` 态里必须说话的情况
    逐个返回 True。文本形状对不对，由这两组行为兜住 ——
    判据问的是「正常路径会不会发事件」，不是「某行字面量长什么样」。

    （旧版的第 2 条 `re.match` 形状断言是被真实变异逼出来的：
    注释记着「把条件短路成 `if (True or …)` 之后旧判据照样绿」。
    那种变异现在会被行为断言抓住 —— `True or …` 意味着
    `{"state": "ok"}` 也返回 True。）
    """
    from app.backend.chat import needs_local_search_notice

    src = (ROOT / "app" / "backend" / "chat.py").read_text(encoding="utf-8")

    # ① 规则本体只有一份
    #
    # ⚠ 这里**必须用 AST，不能数文本** —— 本轮第三次栽在同一个坑：
    #   docstring 里引用了「第一版长什么样」就会让 `src.count(marker)`
    #   多算一处，于是判红报的是「锚点失效」，而规则其实只有一份。
    #   数文本天生分不清「代码」与「提到这段代码的话」。
    #   （前两次分别是本文件旧版锚点、`.cache/probe/mvs_mut_sync_status.py` 的 M4。）
    assert _count_rule_occurrences_in_code() == 1, (
        "规则本体必须**只有一处**：复制到别的分支就会在正常路径上也发事件。实测代码里 %d 处"
        % _count_rule_occurrences_in_code())

    # ② 三条路都调**这一份**，而不是各自抄一遍条件
    assert "if needs_local_search_notice(rstat):" in src, (
        "流式那一支必须调共享判据，而不是自己再抄一遍条件")

    # ③ 行为：正常路径不投递（逐个 healthy 形态）
    for rstat in ({"state": "ok"}, {"state": "ok", "count": 4},
                  {"state": "skipped"}):
        assert needs_local_search_notice(rstat) is False, (
            "%r 是正常路径，不该投递 —— 否则界面白挨一句「没检索到」" % (rstat,))

    # ④ 行为：state=ok 但仍必须说的几种情况（漏一条就是死代码）
    for rstat in ({"state": "ok", "diffuse": True},
                  {"state": "ok", "scoped_fallback": True},
                  {"state": "ok", "scoped_overview": True},
                  {"state": "ok", "scoped_exhausted": True}):
        assert needs_local_search_notice(rstat) is True, (
            "%r 是 state=ok 但必须让用户知道的情况，漏了它前端那行就是死代码"
            % (rstat,))


def test_前端接了这个事件():
    js = (ROOT / "app" / "frontend" / "js" / "chat.js").read_text(encoding="utf-8")
    assert "local_search_status" in js
    assert "renderLocalSearchStatus" in js


def test_前端必须分情况_不能一句话打发():
    """「库里没有这篇」是正常结果，「库不存在」是故障，
    用户要做的下一步完全不同。"""
    js = (ROOT / "app" / "frontend" / "js" / "chat.js").read_text(encoding="utf-8")
    for st in ("no_db", "no_index", "error", "empty"):
        assert st in js, "缺少 %s 的文案" % st


# ────────── B4：索引没建 与 库里没这篇 必须分得开 ──────────
#
# 检索器里 _fts_exact / _fts_relaxed 的 `except Exception: return []`
# 会把「索引表缺失 / schema 不对 / 查询语法错 / 库锁住」全吞成同一个 []，
# 现象和「库里确实没有这篇」一模一样 —— 而两者的修法完全相反。


def _db_no_schema(tmp_path):
    import sqlite3
    p = tmp_path / "wrong.db"
    con = sqlite3.connect(str(p))
    con.execute("CREATE TABLE unrelated (x INTEGER)")
    con.commit(); con.close()
    return p


def test_索引正常_ok(db_with_chunks):
    from indexer.search import PaperRetriever
    st = PaperRetriever(db_path=str(db_with_chunks)).index_status()
    assert st["ok"] is True
    assert st["state"] == "ok"


def test_库文件不存在(tmp_path):
    from indexer.search import PaperRetriever
    st = PaperRetriever(db_path=str(tmp_path / "nope.db")).index_status()
    assert (st["ok"], st["state"]) == (False, "no_db")


def test_schema不对(tmp_path):
    from indexer.search import PaperRetriever
    st = PaperRetriever(db_path=str(_db_no_schema(tmp_path))).index_status()
    assert (st["ok"], st["state"]) == (False, "no_schema")


def test_库是空的(tmp_path):
    from indexer.search import PaperRetriever
    p = _make_db(tmp_path / "e.db", chunks=0, fts=False)
    st = PaperRetriever(db_path=str(p)).index_status()
    assert (st["ok"], st["state"]) == (False, "empty")


def test_有chunk但没建FTS_是no_fts(tmp_path):
    """这就是 B4 本体：导入时跳过了索引，现象是「搜不到论文」，
    真因是「索引没建」，修法是重新导入。"""
    from indexer.search import PaperRetriever
    p = _make_db(tmp_path / "nf.db", chunks=3, fts=False)
    st = PaperRetriever(db_path=str(p)).index_status()
    assert (st["ok"], st["state"]) == (False, "no_fts")
    assert "索引" in st["detail"]


def test_探针自己炸了不能把检索带崩(tmp_path):
    """探针是诊断用的，它炸了不该让对话挂掉。"""
    from app.backend import chat as chat_mod
    monkey = tmp_path / "gone.db"
    chat_mod._papers_db_path = lambda: monkey
    srcs, st = chat_mod.retrieve_sources_detailed("可控生成")
    assert st["state"] == RETR_NO_DB
    assert srcs == []


def test_索引不可用时不能报成_库里没命中(db_with_chunks, tmp_path, monkeypatch):
    """最关键的一条：这两种情况的现象一样，但含义相反。
    混起来会让用户以为库里没有那篇论文，其实他从来没导入过。"""
    p = _make_db(tmp_path / "nf2.db", chunks=3, fts=False)
    monkeypatch.setattr(chat_mod, "_papers_db_path", lambda: p)
    _, st = chat_mod.retrieve_sources_detailed("可控生成")
    assert st["state"] == RETR_NO_INDEX
    assert st["state"] != RETR_EMPTY
    assert "ingest_dpr.py" in (st.get("hint") or "")


def test_索引可用但没命中_仍然是_empty(db_with_chunks, monkeypatch):
    """反向钉：别为了修 B4 把正常的「没命中」也报成故障。"""
    monkeypatch.setattr(chat_mod, "_papers_db_path", lambda: db_with_chunks)
    _, st = chat_mod.retrieve_sources_detailed("完全不相干的词zzz")
    assert st["state"] == RETR_EMPTY
    assert st.get("hint") is None, "正常没命中不该让用户去导入库"
