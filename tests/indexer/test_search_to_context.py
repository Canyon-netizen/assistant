"""本地论文库检索 → 对话上下文：链路到底通没通、库空时有没有提示。

这个文件回答一个从来没被验证过的问题：
**用户在聊天里问一个本该命中本地库的问题时，本地库检索到底有没有
真的把内容送进上下文。**

实测结论（本机，2026-10-01，开发态）::

    data_root() = /Users/zhourui/code/assistant/memory_store
    papers.db  = 837 篇 / 837 chunk / 17.6MB / embeddings 0 条

    扩散模型可控生成 -> 5 条命中 -> context_text 4951 字
    注意力机制       -> 5 条命中 -> context_text 4987 字
    人类反馈强化学习 -> 2 条命中 -> context_text 2500 字
    检索增强生成     -> 3 条命中 -> context_text 3748 字
    大模型推理加速   -> 0 条命中 -> context_text 0 字

结论：**接上了，而且是直连**（不走 /search 端点），chunk 原文进上下文。
但有 5 个实测出来的缺陷，标了「🐛 BUG」的地方就是 —— 按要求**只锁现状、
不改代码**。

离线要求：
  - 不联网：向量那一腿统一 patch 掉（`_embed_query` -> None）
  - 不调 LLM：`generate_reply_full` 一律替换成只记录入参的探针
"""
from __future__ import annotations

import json
import sqlite3
import struct
import sys
from contextlib import closing
from pathlib import Path
from typing import Any, Dict, List

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

_REAL_DB = _ROOT / "memory_store" / "papers.db"
HAS_REAL_DB = _REAL_DB.exists()


# ────────────────────────── 夹具 ──────────────────────────

@pytest.fixture(autouse=True)
def _no_vector(monkeypatch):
    """把 ollama 嵌入那一腿关掉 —— 测试必须离线且确定。

    embeddings 表本来就是 0 条，这条腿是死的；但 `retrieve()` 每条查询
    仍会先 POST 一次 localhost:11434（15s 超时）。不 patch 掉的话
    「测试是否离线」就取决于这台机器 ollama 起没起。
    """
    from indexer.search import PaperRetriever
    monkeypatch.setattr(PaperRetriever, "_embed_query", lambda self, q: None)


def _make_db(path: Path, chunks: List[Dict[str, Any]],
             with_fts: bool = True, with_embeddings: bool = False) -> Path:
    """造一个最小可检索的库。

    刻意照抄真实 schema（chunks_fts 是 chunk_id UNINDEXED + text），
    否则测的就不是检索器而是我自己想象的 schema。
    """
    conn = sqlite3.connect(str(path))
    try:
        conn.execute("CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT, "
                     "meta_json TEXT, source TEXT)")
        conn.execute("CREATE TABLE chunks (id INTEGER PRIMARY KEY, "
                     "paper_id TEXT, text TEXT, section TEXT)")
        if with_fts:
            conn.execute("CREATE VIRTUAL TABLE chunks_fts USING fts5("
                         "chunk_id UNINDEXED, text)")
        if with_embeddings:
            conn.execute("CREATE TABLE embeddings (chunk_id INTEGER, "
                         "model TEXT, vector BLOB, dim INTEGER)")
        for i, c in enumerate(chunks, start=1):
            pid = c["paper_id"]
            conn.execute("INSERT OR REPLACE INTO papers VALUES (?,?,?,?)",
                         (pid, c.get("title", ""),
                          json.dumps({"title_zh": c.get("title_zh", "")},
                                     ensure_ascii=False),
                          "arxiv"))
            conn.execute("INSERT OR REPLACE INTO chunks VALUES (?,?,?,?)",
                         (i, pid, c["text"], c.get("section", "")))
            if with_fts:
                # 分段必须和入库侧 cjk_segment 同一套，否则中文匹配不上
                from indexer.search import cjk_segment
                conn.execute("INSERT INTO chunks_fts (chunk_id, text) "
                             "VALUES (?,?)",
                             (str(i), cjk_segment(c["text"])))
        conn.commit()
    finally:
        conn.close()
    return path


@pytest.fixture
def small_db(tmp_path) -> Path:
    return _make_db(tmp_path / "small.db", [
        {"paper_id": "p1", "title": "A Study of Diffusion Control",
         "title_zh": "关于扩散模型可控生成的研究",
         "text": "本文研究扩散模型的可控生成问题。扩散模型在图像生成上表现优秀，"
                 "但可控性一直难以精确控制。",
         "section": "TLDR"},
        {"paper_id": "p2", "title": "Retrieval Augmented Generation",
         "title_zh": "检索增强生成综述",
         "text": "检索增强生成把外部知识注入生成模型，缓解幻觉问题。",
         "section": "TLDR"},
    ])


# ══════════════════════════════════════════════════════════
# 1. 对话链路到底有没有接本地库检索 —— 接了，而且是直连
# ══════════════════════════════════════════════════════════

def test_chat_calls_retrieve_sources_then_feeds_context(monkeypatch, small_db):
    """`stream_chat_response` 必须：retrieve_sources → build_context_text
    → 把 context_text 交给 generate_reply_full。

    这里验证流式客户端不可用时的同步兼容分支，断言实际生成入参。
    """
    from app.backend import chat as chat_mod

    monkeypatch.setattr(chat_mod, "_papers_db_path", lambda: small_db)

    seen: Dict[str, Any] = {}

    def _fake_generate(_messages, *, context_text, paper_reasoning_budget_tokens=None, **_options):
        seen["context_text"] = context_text
        seen["paper_reasoning_budget_tokens"] = paper_reasoning_budget_tokens
        return ("回答", None, "")
    monkeypatch.setattr(chat_mod, "generate_reply_full", _fake_generate)

    def _stream_unavailable(*args, **kwargs):
        # 在调用模型之前进入兼容分支，避免测试依赖当前配置或真实联网。
        raise chat_mod.StreamUnavailable()

    monkeypatch.setattr(chat_mod, "iter_reply_deltas", _stream_unavailable)
    monkeypatch.setattr(chat_mod, "get_store", lambda: _FakeStore())
    # 关掉一切其它上下文来源，只留论文库这一条
    monkeypatch.setattr(chat_mod, "_config_reasoning_mode", lambda: "default")

    import asyncio
    events = asyncio.get_event_loop_policy().new_event_loop().run_until_complete(
        _drain(chat_mod.stream_chat_response("s1", "扩散模型可控生成")))

    ctx = seen.get("context_text", "")
    assert seen["paper_reasoning_budget_tokens"] is None, "普通检索问答不应申请论文思考预算"
    assert "扩散模型" in ctx, "论文库内容没有进 context_text：%r" % ctx[:200]
    assert any(e.get("type") == "done" and e.get("sources")
               for e in events), "done 事件里没有 sources：%s" % [e.get("type") for e in events]


async def _drain(agen) -> List[Dict[str, Any]]:
    out = []
    async for raw in agen:
        out.append(json.loads(raw.decode().split("data: ", 1)[-1].strip()))
    return out


class _FakeStore:
    """最小会话存储替身：只实现 stream/send 链路用到的方法。"""

    def __init__(self) -> None:
        self.messages: List[Dict[str, Any]] = []
        self.extra: Dict[str, Any] = {}

    def append_message(self, session_id, role, content, **extra):
        msg = {"role": role, "content": content, **extra}
        self.messages.append(msg)
        return {"id": session_id, "messages": list(self.messages)}

    def append_assistant_if_current(self, session_id, user_fingerprint, content, **extra):
        # 复用真实存储的绑定校验；单线程内存夹具无需文件锁。
        from app.backend.session import SessionStore
        return SessionStore.append_assistant_if_current.__wrapped__(
            self, session_id, user_fingerprint, content, **extra)

    def load(self, session_id):
        return {"id": session_id, "messages": list(self.messages)}

    def save(self, session):
        return session

    def derive_title(self, text):
        return text[:30]


def test_send_message_also_retrieves(monkeypatch, small_db):
    """非流式的 `POST /chat` 走 `send_message`，那条路也必须检索。

    只测流式不够 —— 两条路各自调 retrieve_sources，漏掉一条就是
    「有的入口能引用论文、有的不能」。
    """
    from app.backend import chat as chat_mod

    monkeypatch.setattr(chat_mod, "_papers_db_path", lambda: small_db)
    seen: Dict[str, Any] = {}
    def _fake_generate(_messages, *, context_text, **_options):
        seen["context_text"] = context_text
        return ("回答", None, "")

    monkeypatch.setattr(chat_mod, "generate_reply_full", _fake_generate)
    monkeypatch.setattr(chat_mod, "get_store", lambda: _FakeStore())

    out = chat_mod.send_message("s2", "扩散模型可控生成")

    assert out["sources"], "send_message 没返回 sources"
    assert "扩散模型" in seen["context_text"]


def test_chunk_body_enters_context_not_just_title(monkeypatch, small_db):
    """进上下文的是 **chunk 正文**，不是只有标题。

    标题进上下文没意义 —— 模型本来就能编一个标题。正文才是证据。
    """
    from app.backend import chat as chat_mod

    monkeypatch.setattr(chat_mod, "_papers_db_path", lambda: small_db)
    srcs = chat_mod.retrieve_sources("扩散模型可控生成")
    ctx = chat_mod.build_context_text(srcs)

    assert srcs, "小库里明明有扩散模型论文，却 0 命中"
    body = "扩散模型在图像生成上表现优秀"     # 只在 chunk 正文里
    assert body in ctx, "chunk 正文没进上下文，只有标题：%r" % ctx[:300]
    # 中文标题（meta_json 里的 title_zh）也要带出去
    assert "关于扩散模型可控生成的研究" in ctx, \
        "中文标题没被 _title_zh_map 补上：%r" % ctx[:200]


def test_context_text_is_prepended_to_user_message(monkeypatch):
    """context_text 必须拼在 user 文本**最前面**，不能是拼在后面。

    `generate_reply_full` 里是 `user_text = context_text + user_text`。
    顺序反了不影响测试通过但会影响模型行为，所以锁死。
    """
    from app.backend import chat as chat_mod

    captured: Dict[str, Any] = {}

    class _Client:
        model = "fake"
        base_url = "http://fake"

        def chat_full(self, system, user, temperature=None, thinking=None,
                      reasoning_effort=None, max_tokens=None):
            captured["user"] = user
            return {"text": "ok", "thinking": "", "truncated": False}

    monkeypatch.setattr(chat_mod, "build_llm_client", lambda: (_Client(), ""))
    monkeypatch.setattr(chat_mod, "_record_llm_call", lambda *a, **k: None)

    chat_mod.generate_reply_full(
        [{"role": "user", "content": "扩散模型可控生成是什么？"}],
        context_text="参考资料：\n[1] 《X》\n正文")

    user = captured["user"]
    assert user.startswith("参考资料"), "context_text 没有拼在最前面：%r" % user[:80]
    assert user.endswith("扩散模型可控生成是什么？"), \
        "用户问题被 context 挤到后面去了：%r" % user[-80:]


# ══════════════════════════════════════════════════════════
# 2. /search 端点接了，聊天用了吗 —— 没用，但聊天也不需要它
# ══════════════════════════════════════════════════════════

def test_chat_does_not_go_through_appcontext_retriever(monkeypatch, small_db):
    """🔍 实测结论（推翻「聊天可能压根不检索」的猜测）：聊天**接了**，
    但走的是自己的直连路径，**完全不经过 AppContext.retriever**。

    证据：`retrieve_sources()` 自己 `from indexer.search import PaperRetriever`
    并用当前论文库路径构造；`/search` 端点（server.py:634）才用
    `ctx.retriever`。

    后果有两面：
      - 好的一面：AppContext 装配失败 / retriever 为 None，聊天照样能检索；
      - 坏的一面：两条路径**解析库路径的规则不同**（见下一条用例）。
    """
    import core.app as core_app
    from app.backend import chat as chat_mod

    # 把 AppContext 的检索器彻底掐掉
    monkeypatch.setattr(core_app.AppContext, "_init_retriever", lambda self: None)
    monkeypatch.setattr(chat_mod, "_papers_db_path", lambda: small_db)

    ctx = core_app.AppContext(root=_ROOT).ensure_initialized()
    assert ctx.retriever is None, "本用例前提：AppContext 没有检索器"

    assert chat_mod.retrieve_sources("扩散模型可控生成"), \
        "AppContext.retriever=None 时聊天检索不了 —— 说明聊天其实依赖它"


def test_chat_and_search_use_default_database_without_override(monkeypatch, tmp_path):
    from app.backend import chat, library
    from core.app import AppContext

    override = tmp_path / "runtime"
    override.mkdir()
    database = _make_db(override / "papers.db", [])
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(override))
    monkeypatch.delenv("PAPERS_DB", raising=False)

    assert chat._papers_db_path() == library.db_path() == database
    ctx = AppContext(root=tmp_path)
    ctx._init_retriever()
    assert ctx.retriever is not None
    assert Path(ctx.retriever.db_path) == database


@pytest.mark.parametrize("relative", [False, True])
def test_chat_and_library_use_the_same_explicit_paper_database(monkeypatch, tmp_path, relative):
    from fastapi.testclient import TestClient

    from app.backend import chat
    from app.backend.server import create_app
    from db import connect

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    chosen = tmp_path / "chosen.db"
    paper_id = "2611.12345v1"

    for database, title, label in (
        (data_dir / "papers.db", "Default notes", "默认库"),
        (chosen, "Selected notes", "选中库"),
    ):
        text = f"Quartz evidence from {title}."
        with closing(connect(str(database))) as conn, conn:
            conn.execute("INSERT INTO papers (id,title,abstract,meta_json) VALUES (?,?,?,?)",
                         (paper_id, title, text, json.dumps({"title_zh": label})))
            chunk_id = conn.execute(
                "INSERT INTO chunks (paper_id,seq,text,section) VALUES (?,?,?,?)",
                (paper_id, 0, text, "Abstract"),
            ).lastrowid
            conn.execute("INSERT INTO chunks_fts (rowid,text,chunk_id,paper_id) VALUES (?,?,?,?)",
                         (chunk_id, text, chunk_id, paper_id))

    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(data_dir))
    if relative:
        monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PAPERS_DB", chosen.name if relative else str(chosen))
    with TestClient(create_app()) as client:
        papers = client.get("/api/papers").json()["papers"]
        assert [(paper["id"], paper["title"]) for paper in papers] == [(paper_id, "Selected notes")]
        search = client.get("/search", params={"q": "quartz"}).json()
        assert search["papers_state"] == "ok", search
        assert {paper["title"] for paper in search["papers"]} == {"Selected notes"}
        sources, status = chat.retrieve_sources_detailed("quartz", paper_id=paper_id)
        assert status["state"] == chat.RETR_OK
        assert {source["title"] for source in sources} == {"选中库"}
        assert all("Selected notes" in source["snippet"] for source in sources)

    missing = tmp_path / "missing.db"
    monkeypatch.setenv("PAPERS_DB", missing.name if relative else str(missing))
    with TestClient(create_app()) as client:
        search = client.get("/search", params={"q": "quartz"}).json()
        assert search["papers_state"] == "no_db"
        assert str(missing) in search["papers_error"]
        sources, status = chat.retrieve_sources_detailed("quartz", paper_id=paper_id)
        assert sources == [] and status["state"] == chat.RETR_NO_DB
        assert str(missing) in status["reason"]
        assert not missing.exists()


# ══════════════════════════════════════════════════════════
# 3. 库空 / 检索不到时，界面和模型得到任何提示了吗 —— 没有
# ══════════════════════════════════════════════════════════

def test_missing_db_is_completely_silent(monkeypatch, tmp_path):
    """🐛 BUG：库不存在时 `retrieve_sources` **一个字符都不打印**。

    `chat.py:548` `if not query or not _papers_db_path().exists(): return []`
    —— 无日志、无 flag、无异常。调用方拿到的 [] 与「库里确实没有这篇」
    完全无法区分。
    """
    from app.backend import chat as chat_mod

    monkeypatch.setattr(chat_mod, "_papers_db_path", lambda: tmp_path / "nope.db")
    assert chat_mod.retrieve_sources("扩散模型可控生成") == []
    assert chat_mod.build_context_text([]) == ""


def test_stream_emits_no_event_when_library_is_empty(monkeypatch, tmp_path, capsys):
    """🐛 BUG（严重）：库空时 SSE **不发任何事件**告诉用户。

    对比：联网那条路有 `web_search_skipped` 事件明说「这次没联网」；
    论文这条路**没有对应的事件**。于是：

      - 界面：不显示任何「论文库不可用」提示
      - 模型：context_text 是空串，**不知道有个本地库**，直接凭参数知识答

    用户的体验是「搜不到论文」，而真实成因是「库没导入」—— 两者修法完全不同。
    """
    import asyncio
    from app.backend import chat as chat_mod

    monkeypatch.setattr(chat_mod, "_papers_db_path", lambda: tmp_path / "nope.db")
    monkeypatch.setattr(chat_mod, "get_store", lambda: _FakeStore())
    monkeypatch.setattr(
        chat_mod, "generate_reply_full",
        lambda *a, **k: ("凭记忆编的回答", None, ""))
    monkeypatch.setattr(chat_mod, "_config_reasoning_mode", lambda: "default")

    events = asyncio.get_event_loop_policy().new_event_loop().run_until_complete(
        _drain(chat_mod.stream_chat_response("s3", "扩散模型可控生成")))

    types = [e.get("type") for e in events]
    # 现状（锁死，不修）：除了 web_search_skipped 之外没有任何库相关事件
    assert "papers" not in types and "paper_search" not in types \
        and "papers_unavailable" not in types, \
        "库空时居然有论文相关事件了？那说明代码被改过，本用例要重写：%s" % types
    done = [e for e in events if e.get("type") == "done"][0]
    assert done["sources"] == [], "done.sources 应为空数组：%r" % done["sources"]
    # 连一个「0 命中」的计数都没有
    assert not any(k in done for k in ("papers_count", "papers_available",
                                       "papers_note")), \
        "done 事件里不该出现任何库状态字段：%s" % sorted(done)


def test_model_gets_no_hint_that_library_exists(monkeypatch, tmp_path):
    """🐛 BUG：库空时提示词里**连「有个本地论文库」这句话都没有**。

    模型无从知道它本可以引用本地库，于是会自信地给出凭训练数据编的
    参考文献 —— 恰恰是本项目最想避免的幻觉形态。
    """
    from app.backend import chat as chat_mod

    monkeypatch.setattr(chat_mod, "_papers_db_path", lambda: tmp_path / "nope.db")
    captured: Dict[str, Any] = {}

    class _Client:
        model, base_url = "fake", "http://fake"

        def chat_full(self, system, user, temperature=None, thinking=None,
                      reasoning_effort=None, max_tokens=None):
            captured["user"] = user
            return {"text": "ok", "thinking": "", "truncated": False}

    monkeypatch.setattr(chat_mod, "build_llm_client", lambda: (_Client(), ""))
    monkeypatch.setattr(chat_mod, "_record_llm_call", lambda *a, **k: None)

    chat_mod.generate_reply_full([{"role": "user", "content": "介绍一下扩散模型"}],
                                 context_text=chat_mod.build_context_text(
                                     chat_mod.retrieve_sources("介绍一下扩散模型")))
    assert "论文库" not in captured["user"], \
        "现状是「不提论文库」；若已修，本用例的注释需更新：%r" % captured["user"][:200]


def test_broken_fts_index_is_indistinguishable_from_empty_library(tmp_path):
    """🐛 BUG：`chunks_fts` 缺失时静默返回 0 条。

    `_fts_exact` / `_fts_relaxed` 都是 `except Exception: return []`。
    于是「导入时忘了建 FTS 索引」和「库里真的没有这篇」返回**同一个 []**。

    2026-09-30 修中文检索时只验证了「有 FTS 索引的库」，没验证过没索引的库 ——
    而 ingest_dpr.py 才是决定建不建索引的那一步。
    """
    from indexer.search import PaperRetriever

    db = _make_db(tmp_path / "no_fts.db",
                  [{"paper_id": "p1", "title": "T", "text": "扩散模型可控生成"}],
                  with_fts=False)
    hits = PaperRetriever(db_path=str(db)).retrieve("扩散模型可控生成", top_k=5)
    assert hits == [], "没有 FTS 索引时现状是静默 0 条；若已修请更新本用例"


# ══════════════════════════════════════════════════════════
# 4. 真库上的端到端行为（需要 memory_store/papers.db）
# ══════════════════════════════════════════════════════════

@pytest.mark.skipif(not HAS_REAL_DB, reason="需要 memory_store/papers.db")
def test_real_db_chinese_query_reaches_context(monkeypatch):
    """真库 + 对话真实入口：中文查询必须有命中，且正文真的进上下文。

    2026-09-30 修过中文检索（`tests/indexer/test_search_relaxed.py` 锁的是
    检索器层）。这个用例锁的是**检索器 → 对话上下文**这一段 ——
    之前没有任何测试覆盖过这段。
    """
    from app.backend import chat as chat_mod

    monkeypatch.setattr(chat_mod, "_papers_db_path", lambda: _REAL_DB)
    srcs = chat_mod.retrieve_sources("扩散模型可控生成")
    assert srcs, "真库上中文查询 0 命中 —— 中文检索的修复没穿透到对话链路"
    ctx = chat_mod.build_context_text(srcs)
    assert len(ctx) > 500, "context_text 太短（%d 字），chunk 正文多半没进去" % len(ctx)
    assert srcs[0]["title"], "第一条没有标题"


@pytest.mark.skipif(not HAS_REAL_DB, reason="需要 memory_store/papers.db")
def test_no_embeddings_so_retrieve_does_not_call_embed(monkeypatch, small_db):
    """库里 0 条向量时，`retrieve()` 不该再去 POST 嵌入端点。

    附带锁一个浪费：拿到的 embedding 去查一张空表，结果必然是空，纯属白跑。
    当时实测每条查询多一次 15 秒超时往返。

    ## ⚠ 2026-10-07：这条从「真库」搬到临时夹具

    它原来断言真库 `embeddings == 0`，并在失败时写着
    「真库 embeddings=%d，若已导入向量请更新本用例」——
    **判据自带过期通知**，这次就是这么触发的：
    向量回填跑起来之后真库有了 26976 条，判据当场判红，
    而**红的是它的前提，不是被测行为**。

    ⇒ 但只把断言改成 `n > 0` 是错的：那样「库里没有向量时不白跑」
      这条行为就彻底没人守了。
    ⇒ 正确处置是让它**自给自足**：用临时库造 0 向量，
      行为断言一字不动，也不再随真库状态腐烂。
    """
    from indexer.search import PaperRetriever

    # 前提用**向量腿的状态**表达，不直接 COUNT 表：
    # `_make_db` 建不建 `embeddings` 表取决于它跑没跑 schema.sql，
    # 而「表不存在」与「表在但 0 行」对被测行为是同一件事
    # （都不会去问嵌入端点）—— 那正是 `index_status` 区分 `missing`/`none` 的原因。
    r = PaperRetriever(db_path=str(small_db))
    st = r.index_status()["vector"]
    assert st["state"] in ("none", "missing"), \
        "夹具前提不成立：临时库本该没有向量，实际 %r" % (st,)

    calls: List[str] = []
    monkeypatch.setattr(PaperRetriever, "_embed_query",
                        lambda self, q: (calls.append(q), None)[1])
    r.retrieve("注意力机制", top_k=3)
    # 回归钉（2026-10-01 修复 B6）。原断言是
    # `calls == ["注意力机制"]` —— 那把「库是空的还去问 ollama」钉成了预期。
    assert calls == [], "库里没有向量就不该去问嵌入端点"


@pytest.mark.parametrize("data_source", ["partial_fixture", "local_library"])
def test_vector_leg_reports_coverage_without_probing(monkeypatch, tmp_path, data_source):
    """同库且均未探测后端时，健康检查和论文库面板应报告一致的向量状态。"""
    import app.backend.library as lib
    from indexer.search import PaperRetriever

    model = lib._configured_embed_model()
    monkeypatch.setenv("PAPER_EMBED_URL", "http://embedding.fixture.invalid")
    if data_source == "local_library":
        db_path = _REAL_DB
        if not db_path.is_file():
            pytest.skip("需要 memory_store/papers.db")
    else:
        db_path = _make_db(tmp_path / "partial.db", [
            {"paper_id": "p1", "text": "An indexed passage"},
            {"paper_id": "p2", "text": "A passage awaiting indexing"},
        ], with_embeddings=True)
        with closing(sqlite3.connect(db_path)) as conn, conn:
            conn.execute(
                "INSERT INTO embeddings VALUES (?, ?, ?, ?)",
                (1, model, struct.pack("3f", 1.0, 0.0, 0.0), 3),
            )

    monkeypatch.setenv("PAPERS_DB", str(db_path))
    monkeypatch.setattr(lib, "_probe_embed_backend", lambda: (None, "测试未探测"))
    assert lib.db_path() == db_path
    with closing(lib._connect(lib.db_path())) as conn:
        n_chunks = conn.execute("SELECT count(*) FROM chunks").fetchone()[0]
        n_emb = conn.execute(
            "SELECT count(*) FROM embeddings WHERE model = ?", (model,)
        ).fetchone()[0]
        if data_source == "local_library" and n_emb == 0:
            pytest.skip("真实语料库尚无当前嵌入模型的向量")
        tables = {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table','view')"
        )}
        n_papers = conn.execute("SELECT count(*) FROM papers").fetchone()[0]
        panel = lib._index_legs(conn, tables, n_chunks, n_papers)["vector"]

    st = PaperRetriever(db_path=str(db_path), embed_model=model).index_status()["vector"]
    assert st["backend_probed"] is False
    assert panel["backend_state"] == "unknown"
    assert st["state"] != "ok" or n_emb >= n_chunks * 0.99, (n_emb, n_chunks, st)
    assert panel["state"] == st["state"]
    assert panel["rows"] == st["rows"]
    if data_source == "partial_fixture":
        assert st["state"] == "partial"
        assert st["rows"] == 1


# ══════════════════════════════════════════════════════════
# 5. 引用信息在对话链路里被丢掉
# ══════════════════════════════════════════════════════════

def test_match_field_is_dropped_by_retrieve_sources(monkeypatch, small_db):
    """🐛 BUG：`match`（exact / relaxed）字段在对话链路里被丢弃。

    `indexer/search.py:365-367` 特意算出这个字段，理由写得很清楚：
    「悄悄放宽却不说是隐瞒」。但 `retrieve_sources()` 重新组 dict 时
    只挑了 n / paper_id / title / title_en / section / snippet / score，
    `match` 和 `source` 一起没了。

    后果：用户搜「扩散模型可控生成」拿到 5 条，界面上无从判断库里
    到底有没有这篇 —— 可能是逐字命中，也可能是只命中「扩散模型」的前缀。
    """
    from app.backend import chat as chat_mod
    from indexer.search import PaperRetriever

    monkeypatch.setattr(chat_mod, "_papers_db_path", lambda: small_db)

    raw = PaperRetriever(db_path=str(small_db)).retrieve("可控性", top_k=3)
    assert raw and all("match" in h for h in raw), "检索器层应带 match 字段"

    srcs = chat_mod.retrieve_sources("可控性")
    assert srcs, "小库应至少有 1 条命中"
    # 回归钉（2026-10-01 修复 B3）。原断言是「match 被丢掉了」，
    # 那把 B3 钉成了预期 —— 而 indexer/search.py 特意算出 match 的
    # 理由原文就是「悄悄放宽却不说是隐瞒」，在展示层丢掉等于白算。
    assert all("match" in s for s in srcs), "match 必须透传到展示层"
    assert all("source" in s for s in srcs), "source 也必须透传"
    # 取值本身要合理：只能是检索器算出来的那几个
    # 2026-10-02 扩了第三个取值 `diffuse`（逐字精确命中但该词在全库
    # 泛用到没有指向性）。这里改的是**枚举**，不是判据 ——
    # 本用例守的是「值必须来自检索层，不能是展示层自己编的」，
    # `diffuse` 正是检索层产出的值，把它排除在枚举外等于
    # 把新行为判成 bug。真正的行为断言在 tests/indexer/test_exact_match_diffuse.py。
    assert all(s["match"] in ("exact", "relaxed", "diffuse", "") for s in srcs), \
        "match 取值应来自检索层：%s" % [s["match"] for s in srcs]


def test_rag_top_k_is_4(monkeypatch, small_db):
    """一次对话最多注入 4 块（RAG_TOP_K），即使检索到更多。

    锁这个数字是因为它直接决定「引用卡最多几个」—— 改它是产品决定，
    改完这个用例会提醒你同步改文档。
    """
    from app.backend import chat as chat_mod

    assert chat_mod.RAG_TOP_K == 4
    assert chat_mod.RAG_BLOCK_CHARS == 1200

    monkeypatch.setattr(chat_mod, "_papers_db_path", lambda: small_db)
    # 造 6 条都能命中的 chunk
    for i in range(4):
        conn = sqlite3.connect(str(small_db))
        try:
            from indexer.search import cjk_segment
            conn.execute("INSERT INTO chunks VALUES (?,?,?,?)",
                         (100 + i, "px%d" % i, "扩散模型可控生成 第%d版" % i, "S"))
            conn.execute("INSERT INTO chunks_fts (chunk_id, text) VALUES (?,?)",
                         (str(100 + i), cjk_segment("扩散模型可控生成 第%d版" % i)))
            conn.commit()
        finally:
            conn.close()

    srcs = chat_mod.retrieve_sources("扩散模型可控生成")
    assert len(srcs) <= chat_mod.RAG_TOP_K, \
        "注入的块数必须被 RAG_TOP_K 卡住，实际 %d" % len(srcs)


# ══════════════════════════════════════════════════════════
# 6. 多轮追问的检索词（2026-10-01 修复 B5，原先锁的是「只用当轮」那个现状）
# ══════════════════════════════════════════════════════════

def test_followup_question_retrieves_with_current_message_only(monkeypatch, small_db):
    """现状：每一轮只用**当轮**那一句去检索，历史不进检索词。

    `retrieve_sources(message)` 传的是当轮 message。所以第 2 轮问
    「它的第二点呢？」时，检索词就是「它的第二点呢？」—— 查不到任何东西。

    这不算硬 bug（拼历史进去会把无关轮次也带进检索），但它意味着
    **多轮追问时引用会突然消失**，而界面上没有任何说明。
    """
    from app.backend import chat as chat_mod

    seen: List[str] = []
    # ⚠ 2026-10-03：spy 的目标从 `retrieve_sources` 换成
    #   `retrieve_sources_detailed`。生产代码这一笔把 send_message
    #   改调 `_detailed`（为了不再丢掉 rstat），于是旧 spy 一次都没被调 ——
    #   判据不是「失效报错」，是**变成空转**：`seen == []`，
    #   下面那句 `assert len(seen) == 1` 抓到的也不是它本要抓的东西。
    #   ⇒ spy 必须挂在生产真正调用的符号上。
    real = chat_mod.retrieve_sources_detailed

    def _spy(query, *a, **k):
        seen.append(query)
        return real(query, *a, **k)

    monkeypatch.setattr(chat_mod, "_papers_db_path", lambda: small_db)
    monkeypatch.setattr(chat_mod, "retrieve_sources_detailed", _spy)
    monkeypatch.setattr(chat_mod, "get_store", lambda: _FakeStore())
    monkeypatch.setattr(
        chat_mod, "generate_reply_full",
        lambda *a, **k: ("回答", None, ""))

    store = _FakeStore()
    store.messages = [
        {"role": "user", "content": "扩散模型可控生成"},
        {"role": "assistant", "content": "第一点…"},
    ]
    monkeypatch.setattr(chat_mod, "get_store", lambda: store)

    chat_mod.send_message("s4", "它的第二点呢？")
    # 回归钉（2026-10-01 修复 B5）。原断言是
    # `seen == ["它的第二点呢？"]` —— 那把「多轮追问时引用突然消失」
    # 钉成了预期。
    #
    # 实测：真实库上「它的第二点呢」「第二篇讲了什么」「它有什么缺点」
    # 「还能更快吗」四类追问**全部 0 命中**，界面引用整排消失且无任何说明。
    #
    # 现在检索词会带上**最近一条非追问**的用户消息。关键是「只加一条、
    # 且只在该加时加」：实测强制给独立新问题也拼历史，会让
    # 「图神经网络怎么做推荐」的结果从 3/4 重合掉到 1/4、
    # 「大模型推理加速有哪些方法」2 条全被替换 —— 污染比断链更糟。
    assert len(seen) == 1, "本轮应只检索一次：%r" % seen
    assert seen[0].startswith("扩散模型可控生成"), \
        "追问必须带上原问题作为上下文：%r" % seen[0]
    assert seen[0].endswith("它的第二点呢？"), \
        "当轮问句必须保留：%r" % seen[0]


# ══════════════════════════════════════════════════════════
# 7. 不进 context_text 的东西（防止下一个人误以为都在里面）
# ══════════════════════════════════════════════════════════

def test_memory_never_enters_chat_context():
    """🔍 实测：`/search` 端点会同时返回 papers + memories，
    但**三层记忆完全不进对话上下文**（chat.py 里没有任何 memory 检索）。

    记在这里是为了不让下一个人误以为 `/search` 已经把记忆接进对话了 ——
    它没有，两者是完全独立的两套东西。
    """
    import inspect
    from app.backend import chat as chat_mod

    src = inspect.getsource(chat_mod)
    assert "retrieve_sources" in src
    # chat.py 里没有记忆检索的入口
    for marker in ("MemoryManager", "memory.search", "_mem("):
        assert marker not in src, \
            "chat.py 里出现了 %r —— 记忆可能已经接进对话，本用例要重写" % marker


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v", "--no-header"]))
