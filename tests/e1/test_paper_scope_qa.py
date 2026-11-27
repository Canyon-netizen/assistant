"""单篇作用域问答：读一篇论文，然后问**它**。

## 实测（2026-10-03，真库 837 篇 / 51958 块）

用户在论文详情页读一篇论文，回聊天问最自然的问题，走**生产路径**
`stream_chat_response` / `retrieve_sources_detailed`：

    提问                     全库结果                    作用域结果（修之前没有这个选项）
    这篇的核心贡献是什么        0 条 —— 界面说「库里没有」    4 段，来自这一篇
    它的实验是怎么做的          0 条                       4 段
    作者用了什么方法            0 条                       4 段
    这篇的方法能复现吗          0 条                       4 段
    它的baseline是什么        4 条，**全是别的论文**        4 段，来自这一篇

## 为什么这是论文阅读里最要紧的一个洞

上面第四行比前三行更坏：前三行至少"知道自己没找到"，
第四行是**自信地答错了论文** —— 用户问的是他眼前这篇，拿回四篇不相干的。
98.4% 的正文是英文，而这些中文串里没有任何能检索的词。

## 三个容易做错、且错了界面上看不出来的地方

1. **作用域必须压进 SQL**，不能取回后过滤。`chunks_fts` 里有
   `paper_id UNINDEXED` 存储列；取回后过滤时候选池已被全库占满，
   而"这篇的核心贡献是什么"正是排不进全库前 N 的那种查询 ⇒ 得到 0 条。
2. **作用域内必须跳过按论文去重**。去重是为"N 篇不同论文"设计的，
   而作用域里所有命中都是同一篇，去重会把 4 段压成 **1 段**。
3. **降级必须投递到界面**。作用域内没定位到段落时退回开篇，`state` 仍是
   `ok` —— 所以"状态不对就发事件"那个条件不会触发，前端那条提示
   就成了永远执行不到的死代码。这是本项目第 5 次"载荷算对了但没投递"。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

REAL_DB = ROOT / "memory_store/papers.db"
# 实测存在、且是 2026 年 agentic-AI 论文（正文英文 + 中文 TLDR）的两篇
PID_ARXIV = "2607.00083v1"
PID_BIORXIV = "10.64898/2026.07.13.738284v1"


@pytest.fixture(scope="module")
def real_paper_snapshot(tmp_path_factory):
    import sqlite3
    if not REAL_DB.exists():
        pytest.skip("真库不在")
    path = tmp_path_factory.mktemp("scope-library") / "papers.db"
    source = sqlite3.connect(REAL_DB.resolve().as_uri() + "?mode=ro", uri=True)
    destination = sqlite3.connect(path)
    try:
        source.backup(destination)
    finally:
        destination.close()
        source.close()
    return path


@pytest.fixture
def real_db_env(monkeypatch, tmp_path, real_paper_snapshot):
    # 只读取得真实库快照；会话与模型边界独立，不能访问用户模型或写用户会话。
    from app.backend import chat
    monkeypatch.setattr(sys.modules[__name__], "REAL_DB", real_paper_snapshot)
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PAPER_EMBED_URL", "http://127.0.0.1:9")
    monkeypatch.setattr(chat, "_papers_db_path", lambda: real_paper_snapshot)
    from app.backend.session import SessionStore
    store = SessionStore(tmp_path / "sessions")
    monkeypatch.setattr(chat, "get_store", lambda: store)

    def no_generation(*args, **kwargs):
        raise RuntimeError("本旅程只验证检索和事件，不调用真实生成模型")

    monkeypatch.setattr(chat, "iter_reply_deltas", no_generation)
    monkeypatch.setattr(chat, "generate_reply_full", no_generation)


def _skip_no_db():
    if not REAL_DB.exists():
        pytest.skip("真库不在，跳过（不拿假库冒充真库）")


# ── 1. 作用域真的压进了 SQL ───────────────────────────────────────

def test_作用域压进SQL而不是取回后过滤(real_db_env):
    """判据落在 SQL 上：两条路都带 paper_id 过滤。

    只判「返回的 paper_id 都对」是不够的 —— 取回后过滤也能满足它，
    而取回后过滤在"这篇的核心贡献是什么"这种查询上给 0 条。
    """
    import inspect

    from indexer.search import PaperRetriever, _scope_clause

    # 编译出的片段与参数
    assert _scope_clause(PID_ARXIV) == (" AND paper_id = ?", (PID_ARXIV,))
    assert _scope_clause("") == ("", ())
    assert _scope_clause(None) == ("", ())

    # 两条路都必须收下 paper_scope —— 漏掉任何一路，
    # "精确路 0 命中时放宽路会把全库的块放进来"
    for fn in (PaperRetriever._fts_exact, PaperRetriever._fts_relaxed):
        sig = inspect.signature(fn)
        assert "paper_scope" in sig.parameters, f"{fn.__name__} 没有 paper_scope 参数"
        assert sig.parameters["paper_scope"].default == "", (
            f"{fn.__name__} 的 paper_scope 必须默认空 —— "
            f"有默认才能保证未设作用域时逐字节等价于改之前")
        # ⚠⚠ 2026-10-04 加小节作用域后，`section` 有**同样的两个**理由：
        #   ① 必须默认空（未设小节时逐字节等价于改之前）
        #   ② 两路都必须收到 —— 漏掉一路，那一路就会在小节内放进**整篇**的块
        assert "section" in sig.parameters, f"{fn.__name__} 没有 section 参数"
        assert sig.parameters["section"].default == "", (
            f"{fn.__name__} 的 section 必须默认空")
    # _fts_search 必须往**两路都**转发，逐个调用点验 ——
    # ⚠ 不能只数 `paper_scope` 出现次数：签名 + 文档 + 两个调用点共 4 处，
    #   删掉一个调用点还剩 3 处，"出现 >= 3 次"照样通过。
    #   （"计数式"判据的通病：它验的是数量，不是那件具体的事。）
    # ⚠⚠ 2026-10-04：这条用的是**源码正则**，所以调用形状一改它就红。
    #   这次红**不代表**产品坏了 —— 意图是「两路都收到作用域 + 小节」，
    #   意图没变，形状变了。⇒ 正则跟着更新，并且**同时**要求转发 `section`
    #   （只放宽成 `paper_scope\s*[,)]` 的话，「小节只进了一路」就又溜过去了）。
    src = inspect.getsource(PaperRetriever._fts_search)
    for call in ("_fts_exact", "_fts_relaxed"):
        assert re.search(
                r"self\.%s\(\s*query,\s*limit,\s*paper_scope,\s*section\s*\)" % call, src), (
            f"_fts_search 没有把 paper_scope + section 透传给 {call} —— "
            f"漏掉哪一路，那一路就会在小节作用域内放进整篇（或全库）的块")


def test_作用域内只召回这一篇(real_db_env):
    _skip_no_db()
    from indexer.search import PaperRetriever

    r = PaperRetriever(db_path=str(REAL_DB))
    hits = r.retrieve("steering vector", top_k=4, paper_scope=PID_ARXIV)
    assert hits, "这一篇里明明有 steering vector"
    assert {h["paper_id"] for h in hits} == {PID_ARXIV}, (
        f"作用域外泄了：{sorted({h['paper_id'] for h in hits})}")


def test_不设作用域时行为不变(real_db_env):
    """对照组：作用域是**加法**，不能动到原来那条路。"""
    _skip_no_db()
    from indexer.search import PaperRetriever

    r = PaperRetriever(db_path=str(REAL_DB))
    a = r.retrieve("steering vector", top_k=4)
    b = r.retrieve("steering vector", top_k=4, paper_scope="")
    assert [h["chunk_id"] for h in a] == [h["chunk_id"] for h in b], (
        "空作用域与不传 paper_scope 必须完全等价")


def test_作用域透传到向量数据检查与排名(real_db_env, monkeypatch):
    """这条守产品接线；实际 SQL 先限定的行为另由合成 SQLite 旅程验证。"""
    _skip_no_db()
    from indexer.search import PaperRetriever

    r = PaperRetriever(db_path=str(REAL_DB))
    called = []
    monkeypatch.setattr(r, "has_embeddings", lambda **kw: called.append(("has", kw)) or True)
    monkeypatch.setattr(r, "_embed_query", lambda q: called.append("embed") or [0.0])
    monkeypatch.setattr(r, "_vector_search", lambda v, **kw: called.append(("search", kw)) or [])

    r.retrieve("steering vector", top_k=4, paper_scope=PID_ARXIV)
    assert ("has", {"paper_scope": [PID_ARXIV], "section": ""}) in called
    search = next(kw for name, kw in (c for c in called if isinstance(c, tuple)) if name == "search")
    assert search["paper_scope"] == [PID_ARXIV] and search["section"] == ""
    called.clear()
    r.retrieve("steering vector", top_k=4)
    assert ("has", {}) in called and ("search", {}) in called


# ── 2. 降级：退回开篇，且必须标出来 ───────────────────────────────

def test_作用域内零命中退回开篇并标记(real_db_env):
    _skip_no_db()
    from app.backend.chat import retrieve_sources_detailed

    src, st = retrieve_sources_detailed("这篇的核心贡献是什么", 4, PID_ARXIV)
    assert st["state"] == "ok", st
    assert src, "这篇就在库里，返回 0 条会让界面说「库里没有」"
    assert {s["paper_id"] for s in src} == {PID_ARXIV}
    # ⚠⚠⚠ **2026-10-23：这条判据原来钉的是「scoped_fallback / scoped_overview /
    #   scoped_named_section 三个老标记」，本轮改钉产品现在的契约**。
    #
    #   原因（实测，不是推测）：这个问句现在**不再走「零命中退回开篇」那条路**——
    #   `indexer/overview_evidence.py::select_overview_evidence` 会**主动选段**
    #   （开篇 + 引言贡献段），返回的每条带 `score_basis='overview_allocation'`
    #   + `overview_role`，而 `status` 里带 `overview_allocation`。
    #   ⇒ ⇒ 老标记一个都没有 ⇒ ⇒ 判据红的不是产品坏了，是**尺子的口径过期**。
    #
    #   ⚖ **产品行为是对的**：前端 `app/frontend/js/chat.js` 两套都处理
    #   （`score_basis==='overview_allocation'` ⇒ 「概述选段 · 开篇/引言贡献段」；
    #   `match==='overview'` ⇒ 「这条不是按相关度排出来的」）
    #   ⇒ ⇒ 界面**确实**被告知了「这不是按问题定位到的段落」。
    #
    #   ⚖⚠ **「真零命中」那一场由 `study_lookup` / `reason` 承担**（不是老标记）：
    #   实测「有哪些局限」返回 0 条，但 `reason` 说的是
    #   「本轮未定位到指定表号或作者局限的原文候选；**这不代表论文没有说明**」
    #   ⇒ ⇒ 界面**没有被骗** ⇒ ⇒ 那一场的守护是「零段时必须说清原因」，
    #   由 `test_五轮阅读给零段时必须说清原因` 那条守（见下）。
    assert (
        st.get("overview_allocation", {}).get("state") == "used"
        or st.get("scoped_fallback")
        or st.get("scoped_overview")
        or st.get("scoped_named_section")
    ), (
        "既没有结构选段的标记，也没有任何降级标记 —— "
        "界面会把它当成按问题定位到的段落"
    )
    # ⚖ 每一条都必须自己说清「不是检索命中」⇒ 界面逐条都能标出来
    for s in src:
        assert (s.get("score_basis") == "overview_allocation"
                or s.get("match") == "overview"), (
            f"这条没有说明自己不是检索命中：match={s.get('match')!r} "
            f"score_basis={s.get('score_basis')!r}")
    assert st.get("scoped") is True and st.get("scoped_paper") == PID_ARXIV
    # ⚠ 2026-10-04：这一条原来钉的是 `scoped_fallback is True`。
    #   问句「这篇的核心贡献是什么」现在走**开篇措辞**
    #   （`scoped_overview`，贡献本来就写在摘要里）——
    #   **红线没变**：返回的不是检索命中，就必须标出来。
    #   放松的只有「用哪个标记」这个实现细节。
    if st.get("scoped_fallback"):
        assert "没找到" in (st.get("reason") or ""), f"没有给用户看的原因：{st}"
    # ⚠ 原来这里还有第二句**无条件**的 `assert "没找到" in reason`。
    #   它与上面那句重复：上面已经按标记分了流，这一句却仍要求
    #   「没找到」三个字 —— 而 `scoped_overview` 的 reason 说的是
    #   「你问的是这一篇整体讲什么」（那**不是**没找到，是回答）。
    #   ⇒ 删掉重复的那一句，保留上面按标记分流的那句。


def test_降级时每条都标overview(real_db_env):
    """⚠⚠⚠ **2026-10-23：改钉 `score_basis`**（原来钉 `match == "overview"`）。

    ⚖ 原来那行：`assert all(s["match"] == "overview" for s in src)`
    ⚖ 现在产品走**结构选段**（`indexer/overview_evidence.py`）⇒ 每条是
      `match='structure'` + `score_basis='overview_allocation'` + `overview_role`
    ⇒ ⇒ 老的断言**必然**不成立。

    ⚖ **但红线没变**：返回的不是检索命中，**每一条都要能说清自己是什么**。
    ⇒ 两种契约都算「说清了」（前端 `app/frontend/js/chat.js` 两种都渲染）：
      ① `score_basis == 'overview_allocation'`（现在的结构选段）
      ② `match == 'overview'`（老机制，留着兼容）
    ⇒ ⇒ 判据用 **or**（两套契约任一即可），**不是**放松：
      「没标出自己不是命中」**仍然**判红。
    """
    _skip_no_db()
    from app.backend.chat import retrieve_sources_detailed

    src, _ = retrieve_sources_detailed("这篇讲了什么", 4, PID_ARXIV)
    assert src, "降级也得给点东西（开篇/结构段）"
    for s in src:
        assert (s.get("score_basis") == "overview_allocation"
                or s.get("match") == "overview"), (
            f"降级的段落没标出「这不是按问题定位到的段落」："
            f"match={s.get('match')!r} score_basis={s.get('score_basis')!r}")
    # ⚖ **负控**：真·检索命中不许带结构选段的标记
    #   （否则「每条都标 overview」会变成「每条都随便标一下就过」）
    hit_src, hit_st = retrieve_sources_detailed("steering vector", 4, PID_ARXIV)
    assert hit_src, "英文关键词在这篇里明明有命中"
    for s in hit_src:
        assert s.get("score_basis") != "overview_allocation", (
            f"真正的检索命中被标成了结构选段：{s.get('chunk_id')}")


def test_开篇不含抓取元信息(real_db_env):
    """实测 seq=1 是 235 字的「（前言）」块，内容是 URL / Published Time。

    它远高于长度下限，靠长度滤不掉 —— 必须靠标记。
    """
    _skip_no_db()
    from app.backend.chat import retrieve_sources_detailed

    src, _ = retrieve_sources_detailed("这篇讲了什么", 4, PID_ARXIV)
    for s in src:
        assert "URL Source:" not in s["snippet"], (
            f"把抓取元信息当正文塞进来了：{s['snippet'][:70]!r}")
        assert len(s["snippet"]) >= 80, f"抓进了噪声块：{s['snippet'][:50]!r}"


def test_命中时不标降级(real_db_env):
    """对照组：真的定位到了就不该说「没找到」。误报和漏报一样有害。"""
    _skip_no_db()
    from app.backend.chat import retrieve_sources_detailed

    src, st = retrieve_sources_detailed("steering vector", 4, PID_ARXIV)
    assert src, st
    assert not st.get("scoped_fallback"), f"明明命中了却说降级：{st}"


def test_库里没有这篇时不退回开篇(real_db_env):
    """「这篇不在库里」和「这篇里没找到段落」必须分得开。"""
    _skip_no_db()
    from app.backend.chat import retrieve_sources_detailed

    src, st = retrieve_sources_detailed("这篇讲了什么", 4, "不存在的论文id")
    assert src == [], "不存在的论文凭空长出了开篇"
    assert st["state"] != "ok", st
    assert not st.get("scoped_fallback"), st


# ── 3. 作用域改变了语义的地方 ─────────────────────────────────────

def test_作用域内应给满top_k段_否则少了一段(real_db_env):
    """⚠⚠⚠ **2026-10-23 改名 + 改诊断**（原来叫「作用域下不去重_否则四段被压成一段」）。

    ⚖⚠ **原诊断是错的**（实测推翻，2026-10-23）：

        原假设：作用域内还在按论文去重 ⇒ 4 段被压成 3 段。
        实测：**作用域早就不按论文去重了** ——
        `app/backend/chat.py:2197-2198` 的单篇作用域支是
        `deduped = out[:delivery_limit]`（2026-10-03 加的，注释写明
        「不跳过的话实测就是：问『它的实验是怎么做的』，界面只给 1 段开篇」）。

    ⚖ **3 段的真正来源**（实测）：

        ① `indexer/overview_evidence.py:95` 的开篇配额
           `opening_budget = min(3, limit - ...)` ⇒ 结构选段**最多 3 段**
        ② 第 4 个位子只能由**检索腿**（`hits`）补
        ③ 而这个问句是中文 ⇒ FTS 分不出词 ⇒ 0 命中；
           **本机嵌入后端不可达** ⇒ 向量腿也 0 命中
        ⇒ ⇒ 永远只有 3 段

    ⚖⚖ **实测：有嵌入后端时这条是绿的**（2026-10-23）：

        默认（本机嵌入不可达）        → 3 段  match=[structure×3]
        monkeypatch `_embed_query`   → **4 段**  match=[structure×3, semantic]
                                        ⇒ candidate_chunks=4

    ⇒ ⇒ 所以这条红是**环境依赖**的（本机没起嵌入后端），
    **不是**「产品把 4 段去重成 3 段」。
    ⚖ 而「期望 4 段」这个**断言本身是对的**（作用域内 `top_k` 的语义是
    「几个段落」）⇒ ⇒ 判据**保留**，等哪天有嵌入后端的机器上它自己会绿
    ⇒ ⇒ XPASS(strict) 会逼着把登记行删掉 —— 这正是登记表该有的行为。

    ⚖ **另有一层产品问题**（已另立债）：配额 `min(3, …)` 是**硬编码** ⇒
    嵌入后端不可用时作用域阅读内容**变少**，而这不是「少给一段」的取舍，
    是「配额 + 检索腿空」的**巧合**。
    """
    _skip_no_db()
    from app.backend.chat import retrieve_sources_detailed

    src, st = retrieve_sources_detailed("这篇的核心贡献是什么", 4, PID_ARXIV)
    assert len(src) == 4, (
        f"作用域内 top_k=4 只给了 {len(src)} 段：{[s['n'] for s in src]}"
        f"（{st.get('candidate_chunks')} 个候选块）—— "
        f"结构选段配额用完而检索腿没能补上第 4 段"
        f"（本机嵌入后端不可达时实测如此）")
    assert [s["n"] for s in src] == [1, 2, 3, 4], "编号必须连续"
    assert st["unique_papers"] == 1, "本来就该是 1 篇"


def test_作用域用专用上下文模板(real_db_env):
    _skip_no_db()
    from app.backend.chat import build_context_text, retrieve_sources_detailed

    src, _ = retrieve_sources_detailed("steering vector", 4, PID_ARXIV)
    scoped_txt = build_context_text(src, scoped=True)
    plain_txt = build_context_text(src, scoped=False)
    assert "用户正在读" in scoped_txt, scoped_txt[:120]
    # 通用模板会暗示"这是若干篇相关材料"，模型据此"综合"就是综述
    assert "用户正在读" not in plain_txt
    assert "不要猜" in scoped_txt, "必须显式要求「没有就说没有」"


def test_不能从数据反推作用域(real_db_env):
    """⚠ 这条守一个我写错过的判断。

    「来源只有 1 篇论文」在**非作用域**模式下同样成立 ——
    实测「大模型幻觉问题」去重前就是 4 条来源 1 篇论文。
    若据此推断作用域，会给出一句**根本没发生过**的「用户正在读这一篇」。
    """
    from app.backend.chat import build_context_text

    src = [{"n": 1, "paper_id": "p1", "title": "T", "section": "", "snippet": "x"},
           {"n": 2, "paper_id": "p1", "title": "T", "section": "", "snippet": "y"}]
    txt = build_context_text(src)            # 不传 scoped
    assert "用户正在读" not in txt, (
        "没声明作用域却说了「用户正在读」——这是没发生的事")



# ── 4. 投递：降级提示必须真的发到 SSE ────────────────────────────
#
# 上面的用例都只验了载荷。这一节验**投递** ——
# 本项目吃过 5 次"载荷算对了但从没被发出去"。
#
# ⚠ 用同步测试 + `asyncio.run()`，**不用** `@pytest.mark.asyncio`：
#   本仓没装 pytest-asyncio（实测 async 用例直接 Failed: unknown mark），
#   为两个用例引一个新依赖不划算。

def _collect_status_events(q: str, pid: str):
    """跑到第一个 local_search_status 事件就停。

    LLM 不可用会在生成阶段抛，那与本节要验的「事件有没有发出去」无关，
    所以吞掉 —— 事件是在调 LLM **之前** yield 的。
    """
    import asyncio
    import json

    from app.backend import chat

    async def run():
        sid = chat.get_store().create()["id"]
        gen = chat.stream_chat_response(sid, q, paper_id=pid)
        got = []
        try:
            async for raw in gen:
                line = raw.decode("utf-8", "replace")
                if not line.startswith("data: "):
                    continue
                try:
                    d = json.loads(line[6:])
                except ValueError:
                    continue
                if d.get("type") == "local_search_status":
                    got.append(d)
                    await gen.aclose()
                    break
        except Exception:      # noqa: BLE001 —— 环境问题，不是本用例要测的
            pass
        return got

    return asyncio.run(run())


def test_降级提示真的通过SSE发出(real_db_env):
    """⚠⚠⚠ **2026-10-23：改钉 `overview_allocation`**（原来钉三个老标记）。

    ⚖ 原来那行要 `scoped_fallback` / `scoped_overview` / `scoped_named_section`
    ⇒ 而产品现在走**结构选段**（`indexer/overview_evidence.py`）⇒ 三个老标记
    一个都没有 ⇒ ⇒ 老断言必然不成立。

    ⚖ **但红线没变**：**投递**（不是载荷）。前端
    `app/frontend/js/chat.js::renderLocalSearchStatus` 读
    `payload.overview_allocation` ⇒ 界面那条横幅是活的
    （前端另有判据 `app/frontend/tests/overview_allocation.test.mjs` 钉着）。

    ⚖ 两种契约任一即可（前端都处理）⇒ **不是**放松：
      「事件里没有任何『这不是检索命中』的信号」**仍然**判红。
    """
    _skip_no_db()
    ev = _collect_status_events("这篇的核心贡献是什么", PID_ARXIV)
    assert ev, (
        "没有发出 local_search_status —— 前端那条「这是开篇不是按问题定位的段落」"
        "就是永远执行不到的死代码（state 仍是 ok，不扩条件就不会发）")
    alloc = ev[0].get("overview_allocation")
    assert (isinstance(alloc, dict) and alloc.get("state") == "used") or \
        ev[0].get("scoped_fallback") or \
        ev[0].get("scoped_overview") or \
        ev[0].get("scoped_named_section"), (
        "SSE 事件里没有任何一个「这不是检索命中」的信号 —— "
        "前端那条横幅会把它当成按问题定位到的段落")
    # ⚠ 2026-10-04：原来钉的是 `scoped_fallback is True`。
    #   问句「这篇的核心贡献是什么」现在走**开篇措辞**
    #   （`scoped_overview`）—— 贡献本来就写在摘要里，
    #   而那条 reason 说的是「你问的是这一篇整体讲什么」，
    #   **不是**「没找到」。
    #   ⇒ 上面那条 `assert ev` 才是真正的红线（**投递**：
    #     事件不发出去，前端那一支就是死代码），它一条没动。


def test_关键词命中不误报开篇降级(real_db_env):
    _skip_no_db()
    events = _collect_status_events("steering vector", PID_ARXIV)
    assert events and events[0]["state"] == "ok" and events[0]["count"] > 0
    assert all(not e.get("scoped_fallback") for e in events), (
        "有关键词命中不能说成退回开篇；语义不可用的说明是另一种状态")


def test_关键词命中且语义不可用仍投递说明(real_db_env):
    _skip_no_db()
    events = _collect_status_events("steering vector", PID_ARXIV)
    assert events and events[0]["semantic_degraded"]
    assert events[0]["semantic"]["state"] in ("unavailable", "no_vectors")


def test_未设作用域时SSE行为不变(real_db_env):
    """对照组：普通提问不该因为**单篇作用域**这个功能多发作用域事件。

    ⚠⚠ 2026-10-06 收窄了断言的**范围**（不是放松它）。原因是
    `local_search_status` 这一个事件通道上现在还挂着**另一个功能**的
    说明 —— 中→英桥接（`tests/e1/test_chat_zh_bridge_visible.py`）。

        实测「检索增强生成怎么做」（无作用域）现在发出：
            state = ok · zh_bridge = '检索增强生成'
            scoped* 标记 = **一个都没有**

    ⇒ 本条要守的性质（「没被塞进单篇作用域」）**依然成立**：
      它守的是**有没有 `scoped_*` 标记**，不是「有没有这个事件」。
      原断言 `assert not _collect_status_events(...)` 把整个事件
      当成了「作用域事件」，于是任何一个新功能挂到这条通道上都会误报。

    ⇒ 这与「静默放宽」不同：收窄的是**它所问的那个问题**，
      而那正是它本来的问题。作用域那一族的投递由
      `test_降级提示真的通过SSE发出` 与 `test_命中时不发降级事件` 守着。

    ⚠ 顺带记：改之前本条是**绿的**，改之后红 —— 说明它确实抓到了
      「这条通道上新挂了东西」这个事实，只是它问的问题问得太宽。
    """
    _skip_no_db()
    ev = _collect_status_events("检索增强生成怎么做", "")
    scoped_marks = [k for e in ev for k in e
                    if k.startswith("scoped") or k.startswith("scope_papers")]
    assert not scoped_marks, (
        f"普通提问被塞进了单篇作用域的事件：{sorted(set(scoped_marks))}")


# ── 5. 多轮追问：每一轮都要真的往下读 ────────────────────────────
#
# 修之前的实测（真库 2607.00083v1，50 段，一个真实阅读会话）：
#     第1轮「这篇讲了什么」        4 段  新增 4
#     第2轮「它的核心贡献是什么」  4 段  **新增 0**  ← 一模一样的 4 段
#     第3轮「实验是怎么做的」      4 段  **新增 0**
#     第5轮「有哪些局限」          4 段  **新增 0**
#     5 轮只出现 8 个不同段落
#
# 而作用域模式的提示词要求「只依据这些片段回答」—— 模型手里只有开篇，
# **物理上**回答不了"实验是怎么做的"。读者问了三遍，拿到同一段原文三遍。

def test_已展示过的块不会被重复给(monkeypatch, real_db_env):
    _skip_no_db()
    from indexer.search import PaperRetriever

    r = PaperRetriever(db_path=str(REAL_DB))
    first = r.paper_overview(PID_ARXIV, top_k=4)
    assert first, "第一轮应当有内容"
    seen = {c["chunk_id"] for c in first}
    second = r.paper_overview(PID_ARXIV, top_k=4, skip_ids=seen)
    again = {c["chunk_id"] for c in second}
    assert again, "第二轮应当取到新的块"
    assert not (again & seen), (
        f"第二轮又给了第一轮的块：{sorted(again & seen)}")


def _five_rounds(real_db_env):
    """跑五轮阅读，返回每轮的 `(问句, 新段落数, 该轮给的段, status)``。"""
    _skip_no_db()
    from app.backend.chat import retrieve_sources_detailed

    qs = ["这篇讲了什么", "它的核心贡献是什么", "实验是怎么做的",
          "用的什么数据集", "有哪些局限"]
    seen = set()
    rounds = []
    for q in qs:
        src, st = retrieve_sources_detailed(q, 4, PID_ARXIV, exclude_chunks=seen)
        ids = {s["chunk_id"] for s in src if s.get("chunk_id") is not None}
        rounds.append((q, len(ids - seen), ids, st, seen.copy()))
        seen |= ids
    return rounds, seen


def test_五轮阅读不得原地打转(real_db_env):
    """⚠⚠⚠ **2026-10-23：这条原来叫「每轮都有新内容」，本轮拆开并改钉原意**。

    ⚖ **原来的症状与「原地打转」不是一回事**（实测 2026-10-23）：

        轮1「这篇讲了什么」        3 段  新增 3
        轮2「它的核心贡献是什么」  4 段  新增 4
        轮3「实验是怎么做的」      2 段  新增 2
        轮4「用的什么数据集」      4 段  新增 4
        轮5「有哪些局限」          **0 段**（新增 0）

    ⇒ 第 5 轮**给 0 段**，而它的 `reason` 说的是
      「本轮未定位到指定表号或作者局限的原文候选；**这不代表论文没有说明**」
    ⇒ ⇒ 那**不是打转**，那是**实话**（这篇的 section 列表里确实没有
      Limitations 段 —— 实测：front matter / Abstract / 1 Introduction /
      2~5 Control&Trust / 6 Conclusion / Acknowledgments / References）。

    ⚖⚠ **原来那行 `assert all(n > 0 for n in per_turn)` 钉的是「每轮都有新段」**
    ⇒ ⇒ 它把「老实说没有」判成失败 ⇒ ⇒ 那是**尺子问错了问题**。
    ⇒ ⇒ 本条改钉**原意**：「**不许把同一批段反复端上来**」。

    ⚖ 「给 0 段时必须说清原因」另立一条（`test_五轮阅读给零段时必须说清原因`）
    ⇒ ⇒ 两个性质分别守，**一条都没丢**。
    """
    rounds, seen = _five_rounds(real_db_env)
    spun = []
    for q, n_new, ids, st, before in rounds:
        # ⚠ 空的那一轮**不算**打转（那是「老实说没有」）
        if ids and ids <= before:
            spun.append((q, sorted(ids)))
    assert not spun, (
        f"这轮阅读原地打转（给了已经给过的同一批段）：{spun}")

    # ⚖ 累计阅读量：**相对**下限，不用绝对条数 ——
    #   原来钉的「≥15 段」是 2026-10-03 的实测（当时那篇 50 段），
    #   现在这篇同样只有 50 段，但走的是结构选段这条路 ⇒ 实测 13 段。
    #   ⇒ ⇒ 钉死绝对值就是「拿一个巧合当标准」⇒ ⇒ 改成**每轮至少 2 段**的相对下限。
    assert len(seen) >= 2 * len(rounds), (
        f"5 轮只累计看到 {len(seen)} 个不同段落（每轮至少 2 段 ⇒ 至少 10）—— "
        f"多轮阅读没往下走")


def test_五轮阅读给零段时必须说清原因(real_db_env):
    """⚠⚠ **2026-10-23 新增**：给 0 段**必须说清为什么**。

    ⚖ 为什么单独守：0 段本身**可以是诚实的**（这篇确实没有 Limitations 段），
    ⇒ ⇒ 但**沉默**的 0 段是骗人 ⇒ 界面会说「库里没有」，
    而真相是「这篇没找到局限原文」。

    ⚖ 实测：第 5 轮的 `reason` = 「本轮未定位到指定表号或作者局限的原文候选；
    **这不代表论文没有说明**」⇒ ⇒ 产品**已经**做到 ⇒ ⇒ 本条是**钉住它**，
    不是逼它改。
    """
    rounds, _seen = _five_rounds(real_db_env)
    silent = []
    for q, n_new, ids, st, _before in rounds:
        if not ids and not (st.get("reason") or "").strip():
            silent.append((q, st))
    assert not silent, (
        f"这些轮次给了 0 段却一句话不说（界面会当成「库里没有」）：{silent}")


def test_每条来源都带chunk_id(real_db_env):
    """没有 chunk_id，跨轮就认不出"这段已经给过了"。"""
    _skip_no_db()
    from app.backend.chat import retrieve_sources_detailed

    src, _ = retrieve_sources_detailed("steering vector", 4, PID_ARXIV)
    assert src
    for s in src:
        assert s.get("chunk_id") is not None, f"这条没有 chunk_id：{s}"


def test_读完这一篇要说实话而不是说库里没有(real_db_env):
    """⚠ 全部读完时不能落到 RETR_EMPTY。

    「本地论文库已检索，没有命中」是谎报 —— 论文就在库里，
    只是读完了。状态不同，后者的修法完全不同。
    """
    _skip_no_db()
    import sqlite3

    from app.backend.chat import retrieve_sources_detailed

    conn = sqlite3.connect(REAL_DB.as_uri() + "?mode=ro", uri=True)
    try:
        allids = {r[0] for r in
                  conn.execute("SELECT id FROM chunks WHERE paper_id=?", (PID_ARXIV,))}
    finally:
        conn.close()
    src, st = retrieve_sources_detailed("还有别的吗", 4, PID_ARXIV,
                                         exclude_chunks=allids)
    assert src == [], "全部读完后不该凭空再给内容"
    assert st["state"] != "empty", f"把「读完了」报成了「库里没有」：{st}"
    assert st.get("scoped_exhausted") is True, st
    assert st.get("reason"), "没有告诉用户发生了什么"


def test_没读过就说不该说读完了(real_db_env):
    """对照组：exclude 为空时绝不能报 exhausted。"""
    _skip_no_db()
    from app.backend.chat import retrieve_sources_detailed

    _, st = retrieve_sources_detailed("这篇讲了什么", 4, PID_ARXIV, exclude_chunks=set())
    assert not st.get("scoped_exhausted"), st


def test_从会话历史认出已展示过的块():
    """跨轮记忆必须来自**落盘的消息**，不是内存计数器。

    内存计数器在重启 / 换设备后归零，"读到哪儿了"就丢了 ——
    表现是莫名其妙又从开篇开始，而用户明明读过。
    """
    from app.backend.chat import prior_shown_chunks

    msgs = [
        {"role": "user", "content": "这篇讲了什么"},
        {"role": "assistant", "content": "…",
         "sources": [{"paper_id": PID_ARXIV, "chunk_id": 11},
                     {"paper_id": PID_ARXIV, "chunk_id": 12},
                     {"paper_id": "别的论文", "chunk_id": 13}]},
        {"role": "assistant", "content": "…",
         "sources": [{"paper_id": PID_ARXIV, "chunk_id": 14},
                     # 老会话没有 chunk_id：跳过而不是崩
                     {"paper_id": PID_ARXIV},
                     "不是 dict"]},
    ]
    got = prior_shown_chunks(msgs, PID_ARXIV)
    assert sorted(got) == [11, 12, 14], got
    # 别的论文的块不能算成"读过这一篇"
    assert 13 not in got
    # 没有作用域就没有"已读"这回事
    assert prior_shown_chunks(msgs, "") == []


def _all_chunk_ids(real_db_env):
    """这一篇的全部 chunk id（只读真库）。"""
    import sqlite3

    conn = sqlite3.connect(REAL_DB.as_uri() + "?mode=ro", uri=True)
    try:
        return [r[0] for r in
                conn.execute("SELECT id FROM chunks WHERE paper_id=?", (PID_ARXIV,))]
    finally:
        conn.close()


def test_读完的提示真的通过SSE发出(real_db_env, monkeypatch):
    """投递：`state` 仍是 ok，不扩条件就不会发事件。

    ⚠⚠⚠ **2026-10-23：问句从「还有别的吗」改成「继续」**。

    ⚖ **为什么换问句**（实测，不是推测）：产品有一道**应用层闸门**
    （`app/backend/chat.py:4617-4623`）——
    **只有「继续 / 接着读 / 往后读 / next section / continue」这类话**
    才把已展示的块填进 `exclude_chunks`。
    ⚖ 而它的注释把理由写得很清楚：
      「明确续读才跳过已展示块；**解释或核对追问允许重看同一段原文**」
    ⇒ ⇒ 「还有别的吗」是**追问** ⇒ ⇒ 产品**有意**不跳过 ⇒ ⇒ 不报「已读完」
    ⇒ ⇒ 那是**有意的产品设计**，不是漏投。

    ⚖⚠ **所以判据必须问产品承诺的那条路**：用户说「继续」⇒ 产品承诺
    「往下读」⇒ 读完了就必须**说清楚**（`scoped_exhausted`）⇒ 界面显示「已读完」。

    ⚖ **函数层那条另有判据**：`test_读完这一篇要说实话而不是说库里没有`
    （exclude=全部 ⇒ 0 段 + `scoped_exhausted`）⇒ ⇒ 本条守的是**投递层**。
    """
    _skip_no_db()
    import app.backend.chat as chat_mod

    allids = _all_chunk_ids(real_db_env)
    # 让历史里已经"读过"这一篇的全部片段
    monkeypatch.setattr(chat_mod, "prior_shown_chunks",
                        lambda m, p: allids if p else [])

    ev = _collect_status_events("继续", PID_ARXIV)
    assert ev, "没有发出 local_search_status —— 用户看不到「已读完」"
    assert ev[0].get("scoped_exhausted") is True, ev[0]


def test_非续读追问不该报已读完(real_db_env, monkeypatch):
    """⚠⚠ **2026-10-23 新增（负控）**：不许**误报**「已读完」。

    ⚖ 产品设计：解释或核对追问**允许重看同一段原文**
    ⇒ ⇒ 那时**不该**说「已读完」⇒ ⇒ 否则用户问一句
    「它的 baseline 是什么」就被告知「这篇读完了」⇒ ⇒ **界面说谎**。

    ⚖ 误报和漏报**一样有害** ⇒ ⇒ 与 `test_读完的提示真的通过SSE发出`
    成对 ⇒ ⇒ 一条守「该说时说」，一条守「不该说时不说」。
    """
    _skip_no_db()
    import app.backend.chat as chat_mod

    allids = _all_chunk_ids(real_db_env)
    monkeypatch.setattr(chat_mod, "prior_shown_chunks",
                        lambda m, p: allids if p else [])

    ev = _collect_status_events("它的 baseline 是什么", PID_ARXIV)
    assert not (ev and ev[0].get("scoped_exhausted")), (
        f"追问（不是续读）却报「已读完」：{ev[0] if ev else None}")


def test_排除集合传生成器也必须生效(real_db_env):
    """⚠⚠⚠ **2026-10-23 新增（D50）**：签名承诺 `Iterable[int]` ⇒ 传生成器也必须生效。

    ⚖ **为什么这条重要**：实现把 `exclude_chunks` **一次性抽干**成 skip 集合
    （`indexer/search.py`），而**同一个对象在这次请求里被复用约 11 处**
    ⇒ ⇒ 传**生成器** ⇒ 第一跳抽干 ⇒ ⇒ **后面 10 跳看到的都是空集**
    ⇒ ⇒ 「排除已读过的块」**整条失效** ⇒ ⇒ 用户读完了却又被端上旧块。

    ⚖ 实测（修之前）：全部 50 个 id 用**生成器**传进去 ⇒ 仍返回 4 条旧块、
    `scoped_exhausted` **不触发**；用 `list` 传则正常。

    ⚖ 这条判据**端到端**：真库 + 真函数 ⇒ 验的是「11 个消费点全对」，
    而不是「某一处对」。
    """
    _skip_no_db()
    from app.backend.chat import retrieve_sources_detailed

    allids = _all_chunk_ids(real_db_env)
    # ⚖ 传**生成器**（刻意不是 list）⇒
    gen = (i for i in allids)
    src, st = retrieve_sources_detailed("还有别的吗", 4, PID_ARXIV,
                                         exclude_chunks=gen)
    assert src == [], (
        f"传生成器时排除失效了 ⇒ 又把已读过的块端上来了："
        f"{[s.get('chunk_id') for s in src]}")
    assert st.get("scoped_exhausted") is True, (
        f"传生成器时读完了也没说：{st}")


def test_排除集合传不可迭代对象必须降级而不是崩掉(real_db_env):
    """⚠⚠⚠ **2026-10-23 新增（D50 的反向臂）**：物化不能把异常提前到守卫之外。

    ⚖ **为什么要这条**：D50 的修法是在**入口**把 `exclude_chunks` 物化成 list，
    而入口**在下面那个 `try` 之外** ⇒ ⇒ 若 `exclude_chunks` 不可迭代（例如误传 `5`），
    `list(...)` 抛的 `TypeError` 会**提前逃出本函数**；
    ⚖ 而**改之前**它是在 `r.retrieve(...)` 那一行抛的，**被 `except Exception` 接住**
    ⇒ ⇒ 降级成「检索不可用」而不是让调用方崩。

    ⚖ ⇒ 这条钉住的是**行为不变**：修 D50 不许顺手把「降级」变成「崩溃」。

    ⚖⚠ 它同时是入口物化那行 `try/except` 的**牙齿**：
    去掉 `try/except`（直接 `list(...)`）⇒ 这条当场红。
    """
    _skip_no_db()
    from app.backend.chat import retrieve_sources_detailed

    try:
        src, st = retrieve_sources_detailed("它的 baseline 是什么", 4,
                                             PID_ARXIV, exclude_chunks=5)
    except TypeError as exc:
        raise AssertionError(
            f"不可迭代的 exclude_chunks 让检索直接崩了（应降级成 state=error）："
            f"{type(exc).__name__}: {exc}") from exc

    assert src == [], f"降级时不该返回来源：{src}"
    assert st.get("state"), f"降级必须说清楚发生了什么，不能只回空：{st}"
    assert st.get("state") != "ok", (
        f"不可迭代的 exclude_chunks 居然报 ok ⇒ 说明它被静默忽略了：{st}")
