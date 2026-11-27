# -*- coding: utf-8 -*-
"""小节作用域：限定到「这一篇的这一节」——**它说的话必须是真的**。

## 缺陷（2026-10-04 实测复现，真库 2607.01525v1）

用户在全文面板读着 `1.2.1 Problem Formulation`，问一句只有别的节里
才出现过的问题（探针用 SQL 先证明该词在这一节里 **0 次**）：

    改前：整篇作用域检索 0 命中 ⇒ 退回 paper_overview
          ⇒ 返回 1.3 / 1.4 / 4.3.3 / 5.2.5 四节的正文
             （= 论文开篇，跟他正在读的那一节毫无关系）
    改后：退回 section_overview
          ⇒ 返回 4 段，**全部**来自 1.2.1
             并如实说「下面给的是**这一节**的开头」

## 为什么这一支比「0 条」更糟，也比「0 条」更该修

0 条时用户知道没查到，会换个说法。
而给一段**无关的**正文、且措辞说的是「这一篇」——
用户会得出一个**错的**结论：「这篇没讲这个」。
本项目反复治的那一族：**把「答不上来」渲染成「答了点别的」**。

## 四种状态必须各说各话

| 情形 | 标记 | 界面必须能说出 |
|---|---|---|
| 这一节里 0 命中 | `scoped_section_fallback` + `scoped_section` | 「下面给的是**这一节**的开头」 |
| 这一节不存在 | `section_missing` | 「这一篇里没有这一节」 |
| 这一节**查不成** | `scoped_fallback` + reason 含「没能确认」 | 「没查成那一节，给的是整篇开篇」 |
| 正常命中 | `scoped_section`（名字，无 fallback 标记） | 「你正在读的是哪一节」 |

⚠ 第三种最容易被漏：它**不是**「没有这一节」，
  说成后者会让用户以为论文被改过。

## ⚠⚠ 本文件最要紧的一条是「投递」

`scoped_section_fallback` 挂在 `state == ok` 上（确实返回了段落），
而 SSE 发 `local_search_status` 的条件是一张白名单 ——
**忘了加进去，载荷算得再对也永远发不出去**。
（与 `scoped_fallback` / `scoped_overview` / `diffuse` 是同一个坑的第四次。）
所以最后一组用 AST 查那个 `if` 的条件，而不是 grep 源码
（grep 会匹配到注释，而那段注释里就写着这个词）。

## ⚠⚠ 为什么自建库而不是读真库

`memory_store/papers.db` 是真库，只读。本文件只写 `tmp_path`。
（与 `test_scope_honesty.py` 同一个理由：根 conftest 会先设沙箱。）
"""
from __future__ import annotations

import ast
import re
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.backend.chat import (  # noqa: E402
    RETR_SECTION_MISSING, needs_local_search_notice)

# 照 test_scope_honesty.py 的真实契约抄（检索器里 except Exception: return []）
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

# ⚠ 每节正文必须够长：`paper_overview` / `section_overview` 都有
#   字符数下限，太短会被滤空 ⇒ 症状是「连标记都没有」，长得像产品坏了。
SEC_A = "2.1 Notation"
SEC_B = "4.3 Ablation Study"
SEC_C = "5 Conclusion"
SECTIONS = ["Abstract", SEC_A, SEC_B, SEC_C]

# 只有 alpha 出现在 A、B 两节 ⇒ 限 A 时必须 0 命中，退化成 A 的开头
ONLY_B = "quaternion"
# 只出现在 B ⇒ 限 A 时 0 命中，限 B 时命中
ONLY_B2 = "turbulence"
# 只出现在 A ⇒ 限 A 时命中，限 B 时 0 命中
ONLY_A = "hamiltonian"
# 整篇里一次都不出现：走「0 命中」那一支
NO_HIT = "完全不存在的一个词zzz"


def _body(i: int, sec: str) -> str:
    return (
        "In this section we present %s with full detail and notation. " % sec
        + "alpha beta gamma delta epsilon " * 20
        + "Paragraph %d expands on the method and reports each metric "
          "with standard deviation over five independent seeds. " % i
        + "The evaluation uses three public benchmarks and an ablation "
          "that isolates every component one at a time. " * 3
    )


def _build(path: Path):
    con = sqlite3.connect(str(path))
    for sql in _SCHEMA:
        con.execute(sql)
    con.execute(
        "INSERT INTO papers (id,title,abstract,year,meta_json) "
        "VALUES (?,?,?,?,?)", ("2607.01525v1", "P", "abstract", 2026, "{}"))
    # 4 块 A / 4 块 B / 3 块 C，另加 Abstract 2 块（= 论文开篇）
    plan = ([("Abstract", i) for i in range(2)]
            + [(SEC_A, i) for i in range(4)]
            + [(SEC_B, i) for i in range(4)]
            + [(SEC_C, i) for i in range(3)])
    fts_rows = []
    for sec, i in plan:
        body = _body(i, sec)
        if sec == SEC_A:
            body += ONLY_A
        elif sec == SEC_B:
            body += ONLY_B + " " + ONLY_B2
        cur = con.execute(
            "INSERT INTO chunks (paper_id,seq,text,section,tokens) "
            "VALUES (?,?,?,?,?)",
            ("2607.01525v1", i, body, sec, len(body) // 4))
        fts_rows.append((body, cur.lastrowid, "2607.01525v1"))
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


def _run(db_path, query, paper_id="", section="", top_k=4,
         exclude_chunks=None):
    import app.backend.chat as C
    C._papers_db_path = lambda: Path(db_path)
    return C.retrieve_sources_detailed(
        query, top_k=top_k, paper_id=paper_id, section=section,
        exclude_chunks=exclude_chunks)


# ── 装置自证：先证明「这个词只在一节里」是真的 ────────────────────

def test_装置前提_夹具里的词确实只出现在指定小节(db):
    """装置不对 = 后面全白测：降级路径可能根本没被走到。"""
    con = sqlite3.connect("file:%s?mode=ro" % db, uri=True)
    try:
        n_a = con.execute("SELECT COUNT(*) FROM chunks WHERE paper_id=? "
                          "AND section=? AND text LIKE ?",
                          ("2607.01525v1", SEC_A, "%" + ONLY_B2 + "%")
                          ).fetchone()[0]
        n_b = con.execute("SELECT COUNT(*) FROM chunks WHERE paper_id=? "
                          "AND section=? AND text LIKE ?",
                          ("2607.01525v1", SEC_B, "%" + ONLY_B2 + "%")
                          ).fetchone()[0]
        n_a2 = con.execute("SELECT COUNT(*) FROM chunks WHERE paper_id=? "
                           "AND section=? AND text LIKE ?",
                           ("2607.01525v1", SEC_A, "%" + ONLY_A + "%")
                           ).fetchone()[0]
    finally:
        con.close()
    assert n_a == 0 and n_b > 0, f"夹具坏了：{ONLY_B2} 应只在 {SEC_B}"
    assert n_a2 > 0, f"夹具坏了：{ONLY_A} 应在 {SEC_A}"


# ── ① 收窄真的生效 ───────────────────────────────────────────────

def test_限定小节时命中全部落在那一节(db):
    out, st = _run(db, ONLY_A, paper_id="2607.01525v1", section=SEC_A)
    assert out, "这一节里明明有这个词，不该 0 段"
    assert {s["section"] for s in out} == {SEC_A}, (
        "限定小节后命中跑到别的节去了：" + str({s["section"] for s in out}))


def test_限定小节比整篇更窄(db):
    """同一个词在两节里都有：限 A 时不能把 B 的段落也带进来。"""
    out_paper, _ = _run(db, "alpha", paper_id="2607.01525v1")
    out_sec, _ = _run(db, "alpha", paper_id="2607.01525v1", section=SEC_A)
    assert {s["section"] for s in out_paper} - {SEC_A}, (
        "夹具没造出「整篇能命中多节」的场景，降窄验不到")
    assert {s["section"] for s in out_sec} == {SEC_A}


def test_不设小节时与不传参完全一致(db):
    a, sa = _run(db, "alpha", paper_id="2607.01525v1")
    b, sb = _run(db, "alpha", paper_id="2607.01525v1", section="")
    assert [x["paper_id"] for x in a] == [x["paper_id"] for x in b]
    assert sa.get("count") == sb.get("count")
    assert "scoped_section" not in sb, "没设小节时不该带出小节名"


def test_零命中且不设小节时走整篇降级_不炸(db):
    """⚠⚠ 这条是**补一个洞**，不是加新功能。

    实测：`sec_why` 这个变量只在 status 的 `elif scoped_fallback:` 分支里
    被读，而那一支要求「先走进 `if not hits:` 那一块」。
    加上小节作用域之后，本文件原有的用例要么查询**有命中**（`alpha` 在
    每一段正文里都有），要么**一定带 section** ——
    ⇒ 「0 命中 + 不设小节」这条**最常见**的路径一条都没走过。
    于是一个 `UnboundLocalError` 藏在里面，
    是 `test_scoped_fallback_sections.py`（别人的判据）先撞出来的：
    `tests/app/backend` 与 `tests/e1` 两个目录整片红，
    报错指向 `chat.py:1515`，离真正的原因十万八千里。
    ⇒ 覆盖率不是「测过的条数」，是**走过的分支**。
    """
    out, st = _run(db, NO_HIT, paper_id="2607.01525v1")
    assert st.get("scoped_fallback") is True, (
        "0 命中且不设小节 = 普通的整篇降级，标记必须打上：" + str(st))
    assert st.get("scoped_section_fallback") not in (True,)
    assert "scoped_section" not in st
    assert "没能确认" not in str(st.get("reason") or ""), (
        "没设小节时说「没能确认这一节」= 凭空多出一层")
    assert "这一节" not in str(st.get("reason") or ""), (
        "没设小节却说「这一节」：" + str(st.get("reason")))
    assert out, "整篇降级必须仍然给得出内容"


def test_零命中且不设小节时走整篇降级_不设section参数也走同一条(db):
    """连参数都不传（老调用方）与传空串，行为必须一致。"""
    a, sa = _run(db, NO_HIT, paper_id="2607.01525v1")
    b, sb = _run(db, NO_HIT, paper_id="2607.01525v1", section="")
    assert sa.get("scoped_fallback") == sb.get("scoped_fallback") is True
    assert len(a) == len(b)


def test_没有paper_id时小节被整个丢弃(db):
    """否则就成了「按小节名过滤全库」—— 那个名字有一万个同名兄弟。"""
    out, st = _run(db, "alpha", section="ZZZ 不存在的小节 ZZZ")
    assert out, "没有 paper_id 时不该受小节影响"
    assert st.get("state") not in (RETR_SECTION_MISSING, "scope_missing")
    assert "scoped_section" not in st


# ── ② 小节级降级：这一节的开头，不是整篇的开头 ────────────────────

def test_这一节0命中时降级到这一节(db):
    out, st = _run(db, ONLY_B2, paper_id="2607.01525v1", section=SEC_A)
    assert st.get("scoped_section_fallback") is True, (
        "这一节里 0 命中却没标小节级降级：" + str(st))
    assert st.get("scoped_section") == SEC_A, "必须报出是哪一节"
    assert out, "小节级降级必须真的给内容"
    assert {s["section"] for s in out} == {SEC_A}, (
        "给的不是这一节的开头，混进了别的节：" + str({s["section"] for s in out}))


def test_小节降级与整篇降级两个标记互斥(db):
    """两个标记同时出现 ⇒ 界面只能说其中一句，另一半是谎报。"""
    out, st = _run(db, ONLY_B2, paper_id="2607.01525v1", section=SEC_A)
    assert st.get("scoped_fallback") not in (True,)
    assert st.get("scoped_section_fallback") is True
    assert "scoped_exhausted" not in st


def test_小节降级的措辞必须说的是这一节(db):
    _, st = _run(db, ONLY_B2, paper_id="2607.01525v1", section=SEC_A)
    why = str(st.get("reason") or "")
    assert SEC_A in why, f"措辞里没有小节名：{why!r}"
    assert "这一节" in why, f"措辞没说清给的是这一节：{why!r}"
    # ⚠ 反向：不能出现「开篇」那套措辞 —— 那是整篇降级的话
    assert "开篇" not in why, (
        f"小节级降级却说成整篇开篇 —— 用户会以为整篇都搜过了：{why!r}")


def test_小节降级时hint指向的按钮必须真的存在(db):
    """⚠ 指向不存在的控件 = 把人指到虚空（本项目反复治的那一族）。"""
    _, st = _run(db, ONLY_B2, paper_id="2607.01525v1", section=SEC_A)
    hint = str(st.get("hint") or "")
    assert "取消小节" in hint, f"没告诉用户怎么退回整篇：{hint!r}"
    html = (ROOT / "app" / "frontend" / "index.html").read_text("utf-8")
    assert "paper-scope-section-clear" in html, (
        "hint 让用户点「✕ 取消小节」，而 index.html 里没有这个按钮 —— "
        "这是在把人指到一个不存在的控件")


# ── ③ 这一节不存在 ───────────────────────────────────────────────

def test_这一节不存在时如实说(db):
    out, st = _run(db, "alpha", paper_id="2607.01525v1",
                   section="ZZZ 不存在的小节 ZZZ")
    assert st.get("state") == RETR_SECTION_MISSING
    assert out == [], "这一节不存在时给别的节 = 让用户以为论文里有这么一节"
    assert "这一篇里没有" in str(st.get("reason") or "")
    assert "已检索" not in str(st.get("reason") or ""), (
        "这一节根本不在库里，说「已检索」是谎报")


def test_小节不存在时不退回整篇(db):
    """与「这一节存在但 0 命中」必须分开 —— 两者的下一步动作不同。"""
    out, st = _run(db, "alpha", paper_id="2607.01525v1",
                   section="ZZZ 不存在的小节 ZZZ")
    assert st.get("state") != "ok"
    assert st.get("scoped_fallback") not in (True,)


# ── ④ 诊断不许抛（查不动 ≠ 不存在） ───────────────────────────────

def test_has_section抛异常时整条路不炸且说得准(db, monkeypatch):
    """诊断的存在意义是「把谎报换成实话」，它自己一炸就升级成整条路挂掉。

    ⚠ 查询词必须用 `ONLY_B2`（在 A 节里 0 次）：第一版用 `"alpha"`，
      而 `"alpha"` 在**每一段**正文里都有 ⇒ 检索直接命中、降级分支
      根本没走到，于是断言读到的是 diffuse 那条 reason ——
      症状是「判据红了」，而其实它压根没测到它声称的那条路径。
    """
    import indexer.search as S
    real = S.PaperRetriever

    class Boom(real):
        def has_section(self, paper_id, section):
            raise RuntimeError("模拟库打不开")

    monkeypatch.setattr(S, "PaperRetriever",
                        lambda db_path="", embed_model="bge-m3":
                        Boom(db_path=db_path))
    out, st = _run(db, ONLY_B2, paper_id="2607.01525v1", section=SEC_A)
    assert out, "降级路径必须仍然给得出内容"
    assert st.get("scoped_section_fallback") not in (True,), (
        "这一节没查成，不能声称「给了这一节的开头」")
    assert "没能确认" in str(st.get("reason") or ""), (
        "必须说清「没查成这一节」，而不能说成「没有这一节」："
        + str(st.get("reason")))
    assert st.get("state") != RETR_SECTION_MISSING, (
        "查不动不是「没有这一节」—— 说成后者会让用户以为论文被改过")


# ── ⑤ 投递：标记算对了，还要真的发出去 ────────────────────────────

def test_小节级降级会通过SSE投递(db):
    _, st = _run(db, ONLY_B2, paper_id="2607.01525v1", section=SEC_A)
    assert needs_local_search_notice(st) is True, (
        "载荷算得好好的却不投递 —— 界面那一支成了永远执行不到的死代码")


def test_投递门里必须真的有这个字段():
    """AST 查条件表达式，不 grep 源码。

    ⚠ grep 会匹配到注释，而 `needs_local_search_notice` 上方那段注释
      里就写着这个字段名 —— grep 一定「通过」，什么也没验到。
    """
    src = (ROOT / "app" / "backend" / "chat.py").read_text("utf-8")
    tree = ast.parse(src)
    fn = next(n for n in ast.walk(tree)
              if isinstance(n, ast.FunctionDef)
              and n.name == "needs_local_search_notice")
    ret = next(n for n in ast.walk(fn)
               if isinstance(n, ast.Return) and n.value is not None)
    # ⚠ 那个条件写的是 `st.get("字段名")` —— 字段名是**字符串字面量**，
    #   不是属性。第一版收 `ast.Attribute`，结果只收到一个 `get`，
    #   判据红的原因是自己抓错了节点类型（与产品无关）。
    #   ⇒ 收 `Call(func=Attribute(attr='get'))` 的第一个字符串实参。
    fields = set()
    for node in ast.walk(ret):
        if (isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "get"
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)):
            fields.add(node.args[0].value)
    assert fields, "没从那个 return 里解析出任何字段名 —— 判据自己失效了"
    assert "scoped_section_fallback" in fields, (
        "投递门里没有 scoped_section_fallback —— "
        "state 是 ok 时这个事件根本不发")


def test_小节名本身不带fallback标记时仍要说清是哪一节(db):
    out, st = _run(db, ONLY_A, paper_id="2607.01525v1", section=SEC_A)
    assert st.get("scoped_section") == SEC_A, (
        "正常命中也要报出小节名 —— 否则界面无法显示「只搜了哪一节」")
    assert st.get("scoped_section_fallback") not in (True,)


def test_状态字面值是线上契约_前后端必须逐字一致():
    """⚠ 常量**改名**是观察不到的行为变化（生产方与断言方一起变），
    所以「把它改名」那条变异是**无效变异**，不该列进变异台。
    真正会坏的是**字面值**：前端那张文案表是按字符串查的。
    ⇒ 这里钉字面值本身。
    """
    import app.backend.chat as C
    assert C.RETR_SECTION_MISSING == "section_missing"

    js = (ROOT / "app" / "frontend" / "js" / "chat.js").read_text("utf-8")
    assert "section_missing:" in js, (
        "前端文案表里没有 section_missing —— "
        "后端发这个状态时界面会落进「检索未成功」那句兜底")

    # 前端查表用的键，必须与后端发的值**逐字相同**。
    # ⚠ 第一版断言「这一行里必须有 `'section_missing'`（带引号）」——
    #   而对象字面量里写的是**不带引号的标识符** `section_missing: '文案'`。
    #   于是连**只改注释**的负控都判红：守卫在要求一种它没写的写法。
    #   （判据因为「写法不对」而红 ≠ 产品有问题，这里是守卫需要修。）
    # ⇒ 解析出键本身再比对，两种写法都接受。
    line = next((l for l in js.splitlines()
                 if re.match(r"\s*['\"]?section_missing['\"]?\s*:", l)), "")
    assert line, "前端文案表里没有 section_missing 这一项"
    key = re.match(r"\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1\s*:", line)
    assert key, f"没解析出这一项的键：{line!r}"
    assert key.group(2) == C.RETR_SECTION_MISSING, (
        f"前端查表的键 {key.group(2)!r} 与后端发的值 "
        f"{C.RETR_SECTION_MISSING!r} 对不上 —— "
        "运行时 st === 'section_missing' 永远不成立")


def test_section_missing状态不进告警色():
    """库是好的、论文也在，错的只是小节名 ⇒ 不能染成「库坏了」。"""
    src = (ROOT / "app" / "frontend" / "js" / "chat.js").read_text("utf-8")
    line = next(l for l in src.splitlines()
                if "const broken = (st === 'no_db'" in l)
    assert "section_missing" not in line, (
        "section_missing 被算进 broken（告警色）—— "
        "会让用户去查自己的论文库，而他的库完全正常")


# ── ⑥ 真路由那一层：section 必须真的流到检索器 ────────────────────
#
# ⚠⚠ 上面 ①~⑤ 全部**直接调** `retrieve_sources_detailed`，
#   于是「路由从请求体读 section」「流式那层把它转给检索器」这两处
#   在它们眼里是不存在的。
#   实测：把这两处删掉，①~⑤ **16 条全绿** ——
#   前端点小节、界面显示「正在问：…这一节」、后端算得出小节级降级，
#   而真实请求里**从来没有 section 这个字段**。
#   ⇒ 这就是本项目吃了七次的「载荷对、没投递」，
#     而且这一次连「投递」两个字都不成立：**中间那一段没人走过**。
#
# 装置沿用 `test_real_streaming.py`：真 FastAPI app + TestClient，
# 只把 `retrieve_sources_detailed` 换成记录器。
# ⚠ 记录器必须返回 **rstat 字典**而不是 None ——
#   聊天路径里 `rstat.get("state")` 会 AttributeError
#   （那份文件的注释记着第一版就栽在这）。

@pytest.fixture
def sse_client(monkeypatch):
    from fastapi.testclient import TestClient
    import app.backend.chat as C
    from app.backend.server import app as fastapi_app

    seen = []

    def _recorder(*a, **k):
        seen.append(dict(k))
        return [], {"state": C.RETR_SKIPPED, "reason": "测试打桩"}

    monkeypatch.setattr(C, "retrieve_sources_detailed", _recorder,
                        raising=False)
    monkeypatch.setattr(C, "search_web",
                        lambda *a, **k: {"status": "error", "query": "x",
                                         "results": [], "error": "未启用"},
                        raising=False)
    monkeypatch.setattr(C, "build_skill_catalog_prompt",
                        lambda: "", raising=False)
    return TestClient(fastapi_app), C, seen


def _post(client, **extra):
    body = {"message": "这一节在讲什么", "web_search": False}
    body.update(extra)
    r = client.post("/api/chat/stream", json=body, timeout=120)
    assert r.status_code == 200, r.text[:300]
    return r


def test_section_overview抛异常时说的是这一节读不出来而非查不成(db, monkeypatch):
    """⚠ 两种「这一节没给成」必须分开说。

    第一版只做了 `has is None` 那一支，`section_overview` 抛异常时
    静默落进整篇降级、reason 写的是「在这一篇里没找到」——
    那句话漏了「你选的那一节我没给成」，用户会以为整篇都搜过了。
    """
    import indexer.search as S
    real = S.PaperRetriever

    class Boom(real):
        def section_overview(self, paper_id, section, top_k=4, skip_ids=None):
            raise RuntimeError("模拟取段失败")

    monkeypatch.setattr(S, "PaperRetriever",
                        lambda db_path="", embed_model="bge-m3":
                        Boom(db_path=db_path))
    out, st = _run(db, ONLY_B2, paper_id="2607.01525v1", section=SEC_A)
    assert out, "整篇降级路径必须仍然给得出内容"
    assert st.get("scoped_section_fallback") not in (True,)
    why = str(st.get("reason") or "")
    assert "取不出它的正文" in why, (
        "这一节存在却取段失败，措辞必须说清「这一节读不出来」：%r" % why)
    assert "没能确认" not in why, (
        "「查不成」与「取不出」是不同的事，混起来会误导排查方向：%r" % why)


def test_装置自证_真路由真的调到了检索器(sse_client):
    client, C, seen = sse_client
    _post(client, paper_id="2607.01525v1", section=SEC_A)
    assert seen, "装置没通：路由压根没调 retrieve_sources_detailed —— "
    "后面所有「section 有没有流过去」的断言都会假绿"


def test_真路由把section流到检索器(sse_client):
    client, C, seen = sse_client
    _post(client, paper_id="2607.01525v1", section=SEC_A)
    assert seen[0].get("section") == SEC_A, (
        "请求体里的 section 没流到检索器 —— 前端那整条接线是哑的。"
        "实际收到：%r" % seen[0].get("section"))


def test_真路由没有paper_id时不带section(sse_client):
    """带着 section 却没 paper_id = 按小节名过滤全库。"""
    client, C, seen = sse_client
    _post(client, section=SEC_A)
    assert not str(seen[0].get("section") or "").strip(), (
        "没有论文作用域时仍然下发了小节名")

