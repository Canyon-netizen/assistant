#!/usr/bin/env python3
# tests/app/test_followup_retrieval.py
#
# 被测对象：app/backend/chat.py 的 build_search_query / is_followup_message /
#           prior_user_messages，以及三个调用点的接线
#
# 为什么钉（2026-10-01 实测）：多轮追问时引用会突然消失。
#   改造前 `retrieve_sources_detailed(message)` 只拿当轮那一句当检索词：
#     第1轮「扩散模型可控生成有哪些代表工作？」-> 命中，回复带 [1][2][3]
#     第2轮「它的第二点呢？」-> 检索词就这 7 个字 -> **0 命中**
#   界面上引用徽标整排消失且无任何说明，用户看到的是「模型在凭空回答」。
#
# 判据不能是「无脑拼历史」—— 本机 837 chunk 实测：
#   拼全部历史：检索词随轮次线性变长（10 轮 = 94 字），稀释相关性；
#               且 _MAX_TERMS=8 只取前 8 段，历史一长**当轮问句自己被截掉**
#   独立新问题被污染：「图神经网络怎么做推荐」当轮 4 条全对，
#               拼历史后 top-5 位次 [1 1 1 1] 被塞进无关 chunk；
#               「大模型推理加速」当轮 2 条，拼历史后 2 条**全被替换**（重合 [0 0]）
#
# 离线要求：不联网（向量腿 patch 掉）、不调 LLM（generate_reply_full 换成探针）。
"""多轮追问的检索词构造：当轮够用就不动，明显追问才补历史。"""

import json
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.backend import chat as chat_mod  # noqa: E402
from app.backend.chat import (  # noqa: E402
    FOLLOWUP_MAX_BACK, build_search_query, is_followup_message,
    prior_user_messages, retrieve_sources, retrieve_sources_detailed,
)
from indexer.pipeline import cjk_segment  # noqa: E402


# ────────────────────────── 夹具 ──────────────────────────

@pytest.fixture(autouse=True)
def _no_vector(monkeypatch):
    """关掉 ollama 嵌入那一腿 —— 测试必须离线且确定。"""
    from indexer.search import PaperRetriever
    monkeypatch.setattr(PaperRetriever, "_embed_query", lambda self, q: None)


_SCHEMA = [
    """CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT NOT NULL,
        abstract TEXT, year INTEGER, venue TEXT, url TEXT, pdf_path TEXT,
        citation_count INTEGER DEFAULT 0, source TEXT, meta_json TEXT)""",
    """CREATE TABLE chunks (id INTEGER PRIMARY KEY AUTOINCREMENT, paper_id TEXT,
        seq INTEGER, text TEXT NOT NULL, section TEXT, tokens INTEGER)""",
    """CREATE TABLE embeddings (chunk_id INTEGER PRIMARY KEY, dim INTEGER NOT NULL,
        vector BLOB NOT NULL, model TEXT NOT NULL)""",
]


def _make_db(path, docs):
    """造一个小库。docs = [(paper_id, 中文正文), ...]。

    schema 与索引写法照抄真实库（chunks_fts 三列 + cjk_segment），
    否则测的是我想象的 schema —— 检索器里那两处 `except: return []`
    会把桩的错静默吞掉，表现为「测试全成 empty」而不是报错。
    """
    con = sqlite3.connect(str(path))
    for sql in _SCHEMA:
        con.execute(sql)
    fts_rows = []
    for i, (pid, text) in enumerate(docs):
        con.execute("INSERT INTO papers (id,title,abstract,year,meta_json) "
                    "VALUES (?,?,?,?,?)", (pid, pid, "abs", 2024, "{}"))
        cur = con.execute("INSERT INTO chunks (paper_id,seq,text,section,tokens) "
                          "VALUES (?,?,?,?,?)", (pid, i, text, "方法", len(text)))
        fts_rows.append((cjk_segment(text), cur.lastrowid, pid))
    con.execute("CREATE VIRTUAL TABLE chunks_fts USING fts5("
                "text, chunk_id UNINDEXED, paper_id UNINDEXED, "
                "tokenize = 'unicode61')")
    con.executemany("INSERT INTO chunks_fts(text,chunk_id,paper_id) "
                    "VALUES (?,?,?)", fts_rows)
    con.commit()
    con.close()
    return path


@pytest.fixture
def small_db(tmp_path):
    return _make_db(tmp_path / "papers.db", [
        ("p_diff", "扩散模型在图像生成上表现优秀，可控生成一直难以精确控制。"),
        ("p_rag", "检索增强生成把外部知识注入生成模型，缓解幻觉问题。"),
    ])


class _FakeStore:
    # 夹具只替换 I/O；生成结果绑定仍执行实际生产方法。
    from app.backend.session import SessionStore as _Store
    append_assistant_if_current = _Store.append_assistant_if_current.__wrapped__
    def __init__(self, messages=None):
        self.messages: List[Dict[str, Any]] = list(messages or [])
        self.extra: Dict[str, Any] = {}

    def append_message(self, session_id, role, content, **extra):
        self.messages.append({"role": role, "content": content, **extra})
        return {"id": session_id, "messages": list(self.messages)}

    def load(self, session_id):
        return {"id": session_id, "messages": list(self.messages)}

    def save(self, session):
        return session

    def derive_title(self, text):
        return text[:30]


async def _drain(agen) -> List[Dict[str, Any]]:
    out = []
    async for raw in agen:
        out.append(json.loads(raw.decode().split("data: ", 1)[-1].strip()))
    return out


def _spy_query(monkeypatch, retriever=retrieve_sources_detailed):
    """记下真正传给检索器的那个字符串。

    ⚠ 2026-10-03 **默认目标改了**（判据意图一个字没动：它要守的是
    「send_message 拿什么字符串去检索」）。

    原来默认 spy 的是 `retrieve_sources`（列表视图）。这一笔把生产代码
    的三条路都改成了 `retrieve_sources_detailed`，于是这个 spy
    **一个调用点都没拦住** —— 判据从此盯的是一个没人调的函数。
    实测后果：`test_独立提问这轮_仍然只查当轮` 当场判红，
    `seen == []`（spy 一次都没被调）。

    ⇒ 通则：**判据盯的必须是生产真正调用的那个符号。**
      改调用点时不同步改 spy，判据不会「失效报错」，它会**变成空转**。
      本条判据的注释里还留着另一条同族教训
      （`test_检索状态四态常量没被动过` 记着「从 HEAD 起就一直红」）：
      同一个表达式上的文本锚点已经断了三次。
    """
    seen: List[str] = []
    real = getattr(chat_mod, retriever.__name__)

    def _spy(query, *a, **k):
        seen.append(query)
        # 原样转发返回值：`_detailed` 返回 (sources, status) 二元组，
        # 调用点要解包，这里换成自己造的值就等于把生产行为改在测试里。
        return real(query, *a, **k)

    monkeypatch.setattr(chat_mod, retriever.__name__, _spy)
    return seen


# ────────────────────── 1. 判据本身 ──────────────────────

@pytest.mark.parametrize("msg", [
    "它的第二点呢？", "第二篇讲了什么", "这个缺点怎么解决", "还有呢",
    "换个方法呢", "还能更快吗", "再详细一点", "第三点展开讲讲",
    "它怎么实现的", "第一点再说说",
])
def test_追问被判为追问(msg):
    assert is_followup_message(msg) is True, "%r 明显是追问却没判出来" % msg


@pytest.mark.parametrize("msg", [
    "扩散模型可控生成有哪些代表工作？",   # 独立新问题（长）
    "图神经网络怎么做推荐",
    "有没有评测benchmark",
    "大语言模型评测有哪些 benchmark",
    "好的", "谢谢", "收到", "明白了", "OK", "Ok", "好", "行", "行吧",
    "不错", "懂了",   # 纯应答不是提问
    "",
])
def test_独立提问与纯应答不被当成追问(msg):
    assert is_followup_message(msg) is False, "%r 不该被判为追问" % msg


# ⚠⚠ 2026-10-03 补：上面那批纯应答样本**全是「整条就是这个词」**，
#    没有一条是「以它开头、后面还有内容」——
#    而 `FOLLOWUP_FILLER_RE` 当时是**前缀匹配** `^(好+|…|不错)`。
#
#    中文没有词边界 ⇒ 真实提问被整批吞掉（实测 15 条里 13 条），
#    而 `is_followup_message` 命中就 `return False` ⇒ **关掉历史回溯**
#    ⇒ 用户问「好的，实验怎么复现」，`build_search_query` 只拿当轮那 9 个字
#    去检索 ⇒ 命不中，而用户看到的是「系统没听懂」。
#
#    ⇒ 这组断言守的是「前缀相同 ≠ 纯应答」这条边界。
#    ⚠ 期望值不是全 True：其中几条是**独立新问题**（不该带历史），
#      判据真正要钉的是「**它不是纯应答**」—— 而这恰恰是原来看不见的，
#      因为 `is_followup_message` 把它们一并返回了 False，
#      与「纯应答」**同值**。
#      ⇒ 所以要直接断言**正则不匹配**，再额外钉住整体行为。
FOLLOWUP_REAL_QUESTIONS = [
    "好奇心很强",
    "好奇的是不是这样",
    "行不行",
    "行不行？我需要一个判断",
    "明白之后下一步做什么",
    "明白为什么吗",
    "不错的方法还有哪些",
    "收到数据之后呢",
    "收到的是哪一版",
    "谢谢你，顺便说说误差来源",
    "好的话下一步怎么走",
    "好的，实验怎么复现",
]


@pytest.mark.parametrize("msg", FOLLOWUP_REAL_QUESTIONS)
def test_以应答词开头但后面有内容_不得被当成纯应答(msg):
    """这些消息以前**和纯应答返回同一个值**（False）——分不出来。"""
    from app.backend.chat import FOLLOWUP_FILLER_RE
    m = FOLLOWUP_FILLER_RE.match(msg.strip())
    assert m is None, "%r 以应答词开头但后面有内容，却被当成纯应答" % msg


@pytest.mark.parametrize("msg", FOLLOWUP_REAL_QUESTIONS)
def test_极短的真追问仍然算追问_历史回溯不许被关掉(msg):
    """反方向：也不许把它一律当成新问题。

    「行不行」三个字是明确在问「刚才那个方案行不行」，
    关掉回溯就等于让检索词只剩「行不行」三个字。
    ⚠ 只钉 ≤6 字的那些 —— 更长的（「好的，实验怎么复现」9 字）
    本来就该是独立新问题，把历史带进去反而会污染检索。
    """
    if len(msg) <= 6:
        assert is_followup_message(msg) is True, \
            "%r 是省略主语的追问，历史回溯被关掉了" % msg


def test_纯应答仍然不会被当成追问_防止修过头(monkeypatch):
    """负控：这一笔不能把「好的」反过来变成追问 ——
    那会让纯应答去检索库里的话（正是这条规则当初要防的）。"""
    for msg in ("好", "好的", "好好", "谢谢", "谢谢！", "行", "行吧",
                "行吧？", "好？", "好吧", "ok", "OK", "Ok",
                "收到", "明白", "懂了", "不错"):
        assert is_followup_message(msg) is False, \
            "%r 是纯应答却被当成追问 ⇒ 会去检索库里的话" % msg


def test_同意加疑问语气仍是纯应答_但行不行是真问题():
    """⚠ 这一对是被变异逼出来的：第一版把句末问号排除了，
    于是「行吧？」「好？」被当成追问 ⇒ 去检索「行吧」三个字。
    ⇒ 问号**该允许**。区别与问号无关，在「应答词之后跟的是不是语气助词」：

        行吧？  = 行 + 吧 + ？   → 纯应答（同意，带疑问语气）
        行不行？ = 行 + 不行 + ？ → 真问题（「不行」不是语气助词）
    """
    from app.backend.chat import FOLLOWUP_FILLER_RE
    assert FOLLOWUP_FILLER_RE.match("行吧？"), "「行吧？」是同意，不该被当成提问"
    assert FOLLOWUP_FILLER_RE.match("好？"), "「好？」是同意，不该被当成提问"
    assert not FOLLOWUP_FILLER_RE.match("行不行？"), \
        "「行不行？」是真问题，被当成纯应答了"
    assert not FOLLOWUP_FILLER_RE.match("明白为什么？"), \
        "「明白为什么？」是真问题，被当成纯应答了"
    # 整体行为
    assert is_followup_message("行吧？") is False
    assert is_followup_message("行不行？") is True, \
        "「行不行？」被当成独立提问了 —— 历史回溯被关掉，检索词只剩三个字"


def test_空消息不崩():
    assert is_followup_message(None) is False
    assert is_followup_message("   ") is False


# ────────────────────── 2. 检索词构造 ──────────────────────

def test_首轮无历史_检索词就是当轮原文():
    """首轮不能崩，且不能凭空造检索词。"""
    assert build_search_query("扩散模型可控生成", []) == "扩散模型可控生成"
    assert build_search_query("扩散模型可控生成", None) == "扩散模型可控生成"


def test_当轮本来就够_一个字都不加历史():
    """独立的新问题必须**只**用当轮 —— 拼历史会污染结果
    （实测「图神经网络怎么做推荐」当轮 4 条全对，拼历史后位次被改）。"""
    hist = [{"role": "user", "content": "扩散模型可控生成有哪些代表工作？"}]
    q = build_search_query("图神经网络怎么做推荐", hist)
    assert q == "图神经网络怎么做推荐", "独立提问被拼了历史：%r" % q


def test_明显追问_拼上一条实质历史():
    hist = [
        {"role": "user", "content": "扩散模型可控生成有哪些代表工作？"},
        {"role": "assistant", "content": "第一点…第二点…"},
    ]
    q = build_search_query("它的第二点呢？", hist)
    assert q == "扩散模型可控生成有哪些代表工作？ 它的第二点呢？", \
        "追问没拼上历史：%r" % q


def test_只加一条历史_不是全部():
    """加全部会稀释相关性，且当轮问句会被 _MAX_TERMS=8 截掉。"""
    hist = [
        {"role": "user", "content": "注意力机制有哪些代表工作？"},
        {"role": "assistant", "content": "…"},
        {"role": "user", "content": "检索增强生成怎么做的"},
        {"role": "assistant", "content": "…"},
    ]
    q = build_search_query("它有什么缺点", hist)
    assert q.count("检索增强生成") == 1
    assert "注意力机制" not in q, "把**全部**历史拼进去了：%r" % q


def test_上一轮也是空追问时_继续往前回溯():
    """深追问链实测：只拼上一轮在第 3 轮就断 ——
    上一轮自己也是空追问（"再详细一点"），拿它当检索词仍然是 0 命中。"""
    hist = [
        {"role": "user", "content": "注意力机制有哪些代表工作？"},
        {"role": "assistant", "content": "…"},
        {"role": "user", "content": "它怎么实现的"},
        {"role": "assistant", "content": "…"},
        {"role": "user", "content": "第二点呢"},
    ]
    q = build_search_query("再详细一点", hist)
    assert "注意力机制" in q, "没跳过空追问轮：%r" % q
    assert "再详细一点" in q


def test_回溯有上限():
    """回溯越远越可能拼上一条完全无关的旧消息（FOLLOWUP_MAX_BACK 是判断值）。"""
    hist = [{"role": "user", "content": "旧话题%d" % i} for i in range(10)]
    hist += [{"role": "user", "content": "再详细一点"},
             {"role": "user", "content": "展开讲讲"}]
    q = build_search_query("还有呢", hist)
    # 只有最后 FOLLOWUP_MAX_BACK 条在窗口内
    assert "旧话题0" not in q, "回溯得太远了：%r" % q


def test_可见历史全是追问_保持原样():
    """全是空追问时拼上去也只是拼另一句空话，不该造出无意义的检索词。"""
    hist = [{"role": "user", "content": "还有呢"},
            {"role": "user", "content": "再详细一点"}]
    assert build_search_query("展开讲讲", hist) == "展开讲讲"


def test_助手消息不能当历史():
    """只有 assistant 消息可供回溯时，不能拿它当检索词 ——
    助手里那些内容是模型自己写的，不是用户的检索意图。"""
    hist = [
        {"role": "user", "content": "还有呢"},
        {"role": "assistant", "content": "扩散模型可控生成有哪些代表工作？"},
    ]
    assert build_search_query("它的第二点呢？", hist) == "它的第二点呢？"


def test_回溯只认用户消息():
    """近处是 assistant、远处是 user 时，应该跳过 assistant 抓到 user。"""
    hist = [
        {"role": "user", "content": "扩散模型可控生成有哪些代表工作？"},
        {"role": "assistant", "content": "第一点…第二点…"},
    ]
    q = build_search_query("它的第二点呢？", hist)
    assert q.startswith("扩散模型可控生成"), \
        "该抓用户消息却抓了别处：%r" % q


def test_畸形历史不崩():
    assert build_search_query("它的第二点呢？", ["裸字符串", None, 42]) \
        == "它的第二点呢？"
    assert build_search_query("它的第二点呢？", [{"role": "user"}]) \
        == "它的第二点呢？"


# ────────────────────── 3. 历史切片 ──────────────────────

def test_排除刚写入的当轮消息():
    """send_message / stream_chat_response 都是**先 append 再检索**，
    不排除的话「它」会拿自己当历史。"""
    msgs = [
        {"role": "user", "content": "扩散模型可控生成"},
        {"role": "assistant", "content": "…"},
        {"role": "user", "content": "它的第二点呢？"},
    ]
    prior = prior_user_messages(msgs, exclude_last_user=True)
    assert [m["content"] for m in prior] == ["扩散模型可控生成"]


def test_不排除时取全部用户消息():
    msgs = [{"role": "user", "content": "A"}, {"role": "assistant", "content": "B"}]
    assert [m["content"] for m in prior_user_messages(msgs)] == ["A"]
    assert prior_user_messages(None) == []
    assert prior_user_messages([]) == []


# ────────────────────── 4. 端到端：引用不再消失 ──────────────────────

def test_多轮追问第二轮_引用不再整排消失(monkeypatch, small_db):
    """本轮的核心断言：第 2 轮是追问时，context_text 里必须还有论文内容。

    改造前这里必然是空串（检索词"它的第二点呢？"在库里 0 命中），
    于是用户看到「模型在凭空回答」。
    """
    monkeypatch.setattr(chat_mod, "_papers_db_path", lambda: small_db)
    seen: Dict[str, Any] = {}
    monkeypatch.setattr(
        chat_mod, "generate_reply_full",
        lambda *a, **k: (seen.__setitem__("context_text", k.get("context_text")),
                         ("回答", None, ""))[1])
    store = _FakeStore([{"role": "user", "content": "扩散模型可控生成"},
                        {"role": "assistant", "content": "第一点…第二点…"}])
    monkeypatch.setattr(chat_mod, "get_store", lambda: store)

    out = chat_mod.send_message("s1", "它的第二点呢？")

    assert out["sources"], "追问这轮仍然 0 命中，引用徽标还是会整排消失"
    assert "扩散模型" in seen["context_text"], \
        "chunk 正文没进上下文：%r" % seen["context_text"][:200]


def test_首轮检索结果与改造前逐字一致(monkeypatch, small_db):
    """硬约束：首轮检索结果不能变。"""
    monkeypatch.setattr(chat_mod, "_papers_db_path", lambda: small_db)
    a = retrieve_sources("扩散模型可控生成")
    b = retrieve_sources(build_search_query("扩散模型可控生成", []))
    assert a == b
    assert a, "小库里明明有扩散模型论文"


def test_独立提问这轮_仍然只查当轮(monkeypatch, small_db):
    """反向钉：不能为了修追问把**所有**轮次都拼上历史。"""
    monkeypatch.setattr(chat_mod, "_papers_db_path", lambda: small_db)
    seen = _spy_query(monkeypatch)
    store = _FakeStore([{"role": "user", "content": "扩散模型可控生成有哪些代表工作？"},
                        {"role": "assistant", "content": "…"}])
    monkeypatch.setattr(chat_mod, "get_store", lambda: store)
    monkeypatch.setattr(chat_mod, "generate_reply_full",
                        lambda *a, **k: ("回答", None, ""))

    chat_mod.send_message("s2", "检索增强生成怎么做的")
    assert seen == ["检索增强生成怎么做的"], \
        "独立提问被拼了历史：%r" % seen


def test_编辑重生成也走追问补历史(monkeypatch, small_db, tmp_path):
    """第三条调用点同样要接上，否则「有的入口能引用、有的不能」。"""
    monkeypatch.setattr(chat_mod, "_papers_db_path", lambda: small_db)
    seen: Dict[str, Any] = {}
    monkeypatch.setattr(
        chat_mod, "generate_reply_full",
        lambda *a, **k: (seen.__setitem__("context_text", k.get("context_text")),
                         ("回答", None, ""))[1])
    from app.backend.session import SessionStore
    store = SessionStore(tmp_path / "sessions")
    store.create(session_id="s3")
    store.append_message("s3", "user", "扩散模型可控生成")
    store.append_message("s3", "assistant", "…")
    store.append_message("s3", "user", "旧问法")
    monkeypatch.setattr(chat_mod, "get_store", lambda: store)

    # index=2 才是那条 user 消息（index=1 是 assistant，会被拒）
    out = chat_mod.edit_and_regenerate("s3", index=2, new_content="它的第二点呢？")
    assert out["sources"], "编辑重生成这轮没召回，引用还是会消失"
    assert "扩散模型" in seen["context_text"]
    assert store.load("s3")["messages"][2]["content"] == "它的第二点呢？"


def test_流式路径_追问第二轮带出处(monkeypatch, small_db):
    monkeypatch.setattr(chat_mod, "_papers_db_path", lambda: small_db)
    monkeypatch.setattr(chat_mod, "generate_reply_full",
                        lambda *a, **k: ("回答", None, ""))
    monkeypatch.setattr(chat_mod, "_config_reasoning_mode", lambda: "default")
    store = _FakeStore([{"role": "user", "content": "扩散模型可控生成"},
                        {"role": "assistant", "content": "…"}])
    monkeypatch.setattr(chat_mod, "get_store", lambda: store)

    import asyncio
    loop = asyncio.new_event_loop()
    events = loop.run_until_complete(
        _drain(chat_mod.stream_chat_response("s4", "它的第二点呢？")))
    loop.close()
    done = [e for e in events if e.get("type") == "done"][0]
    assert done["sources"], "流式这轮 0 命中：%s" % [e.get("type") for e in events]


# ────────────────────── 5. 状态上报不能退化 ──────────────────────

def test_追问仍搜不到时_照旧发_local_search_status(monkeypatch, tmp_path):
    """补历史没救回来时，必须仍然如实上报「没命中」——
    不能因为多试了一轮就把 empty 吞掉。

    构造：库里只有扩散模型，话题切到图神经网络，且当轮不是追问
    （所以不会补历史）—— 无论走哪条路都必须发事件。
    """
    db = _make_db(tmp_path / "p.db", [("p1", "扩散模型可控生成")])
    monkeypatch.setattr(chat_mod, "_papers_db_path", lambda: db)
    monkeypatch.setattr(chat_mod, "generate_reply_full",
                        lambda *a, **k: ("回答", None, ""))
    monkeypatch.setattr(chat_mod, "_config_reasoning_mode", lambda: "default")
    store = _FakeStore([{"role": "user", "content": "扩散模型可控生成"},
                        {"role": "assistant", "content": "…"}])
    monkeypatch.setattr(chat_mod, "get_store", lambda: store)

    import asyncio
    loop = asyncio.new_event_loop()
    events = loop.run_until_complete(
        _drain(chat_mod.stream_chat_response("s5", "图神经网络怎么做推荐")))
    loop.close()
    types = [e.get("type") for e in events]
    assert "local_search_status" in types, \
        "检索没命中却没发状态事件，上一轮的修复退化了：%s" % types
    st = [e for e in events if e.get("type") == "local_search_status"][0]
    assert st["state"] == chat_mod.RETR_EMPTY


def test_库不存在时_追问也不能崩(monkeypatch, tmp_path):
    """首轮之外的所有轮次在无库环境下必须照旧报 no_db，不能抛异常。"""
    monkeypatch.setattr(chat_mod, "_papers_db_path", lambda: tmp_path / "nope.db")
    store = _FakeStore([{"role": "user", "content": "扩散模型可控生成"},
                        {"role": "assistant", "content": "…"}])
    monkeypatch.setattr(chat_mod, "get_store", lambda: store)
    monkeypatch.setattr(chat_mod, "generate_reply_full",
                        lambda *a, **k: ("回答", None, ""))

    out = chat_mod.send_message("s6", "它的第二点呢？")
    assert out["sources"] == []
    assert out["error"] is None, "无库不该报错：%r" % out["error"]


def test_补历史用的是_retrieve_sources_detailed_本体未被改动():
    """保护上一轮的成果：查询构造只能发生在**调用点之前**，
    不得渗进 retrieve_sources_detailed 内部。"""
    src = (ROOT / "app" / "backend" / "chat.py").read_text(encoding="utf-8")
    body = src.split("def retrieve_sources_detailed")[1].split("\ndef retrieve_sources(")[0]
    for name in ("build_search_query", "is_followup_message", "prior_user_messages"):
        assert name not in body, \
            "%s 渗进了 retrieve_sources_detailed 内部（应只在调用点构造）" % name
    # 三个调用点都接上了
    assert src.count("build_search_query(") >= 4, "有调用点漏改"


def test_检索状态四态常量没被动过():
    """local_search_status 的判定分支不能被这次改动挪走。

    ⚠ 2026-10-03 **第二次改锚点**。这条判据在这个表达式上已经断过两次：
      ① 「从 HEAD 起就一直红」—— 代码被折成多行，单行字符串匹配不上；
      ② 这一笔把规则抽成 `needs_local_search_notice(rstat)`，
         正则锚的 `rstat.get("state")` 变成 `st.get("state")` ⇒ 又断。
      两次都是**同一个病**：拿变量名和换行当锚点。

    ⇒ 这次不再用正则找那行字面量，改成**直接问那个判据**：
      常量没被动（断言原样保留，这是行为），
      判定规则确实还在、且语义没松（逐个状态问一遍）。
      锚点从「某行长什么样」换成「它还对不对」——
      前者每次重构都会断，后者只在语义真的变了才断。
    """
    assert (chat_mod.RETR_OK, chat_mod.RETR_EMPTY, chat_mod.RETR_NO_DB,
            chat_mod.RETR_NO_INDEX, chat_mod.RETR_ERROR, chat_mod.RETR_SKIPPED) == (
        "ok", "empty", "no_db", "no_index", "error", "skipped")

    needs = chat_mod.needs_local_search_notice
    # 故障四态：必须都要说话（挪走或改语义 ⇒ 这里会红）
    for st in ("no_db", "no_index", "error", "empty"):
        assert needs({"state": st}) is True, \
            "状态 %r 原本必须让用户知道，现在判据说不用说了" % st
    # 正常两态：必须不說话（不放松语义）
    for st in ("ok", "skipped"):
        assert needs({"state": st}) is False, \
            "状态 %r 是正常路径，判据却开始说话了（噪声）" % st


def test_回溯上限是常量_不是散落的字面量():
    """「最多回溯几轮」是产品判断，必须有名有据，不能是裸数字。"""
    assert isinstance(FOLLOWUP_MAX_BACK, int) and FOLLOWUP_MAX_BACK >= 1
