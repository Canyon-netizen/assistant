"""核心闭环的端到端回归：提问 → 检索 → **带引用的回答**。

## 为什么必须有这个测试

「导入论文 → 提问 → 拿到带出处的回答」是这个产品**全部价值所在**的主链路。
在它写出来之前，这条链上出过三类失效，每一类都不会让任何测试变红：

1. 检索算出来的 `diffuse` / `exact_hits` / `reason` 被前端一行早退丢掉
   （`chat.js` 的 `if (st === 'ok' || st === 'skipped') return;`）。
2. 出处只活在某次请求里、不随助手消息落盘 ⇒ 重开会话引用全丢。
3. `context_text` 没真正注入提示词 ⇒ 模型答得很流畅但**根本没看库**，
   用户看不出来——这是最坏的一类：系统表现正常，内容全是编的。

这三条都不需要 LLM 参与就能测，而它们恰恰是最容易悄悄坏掉的。
所以本文件**只把 LLM 换成假的**，检索 / 注入 / 落盘 / SSE 全走生产代码。

## 论文库

默认用三篇可检索的英文测试论文执行完整闭环。可用独立的真实库快照
复跑同一条链路，应用只打开由 SQLite 备份生成的副本。

## 假 LLM 只替一件事

`build_llm_client` 被换掉，其余全是真的：真检索、真分块、真提示词拼装、
真会话落盘、真 SSE 帧。假客户端会**把收到的 user 提示词原样记下来**，
这样测试能断言「库里的内容真的进了提示词」——
这正是第 3 类失效的唯一可观测信号。
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from typing import Any, Dict, List

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

REAL_DB_MD5 = "a26e119355570fd97524b720ea72858b"
"""真库指纹（2026-10-06 补完会议源摘要 + 重建索引后重取的基线）。

⚠ 变更内容（**经用户明确确认**的合法维护，不是测试写库）：

  ① 并发会话导入会议录用清单 `source='official_proceedings'` **15207 篇**
     （aclanthology 4613 / mlr.press 6552 / openaccess.thecvf 4042）。
     ⇒ `papers` 786 → **18142**。这一步**不是本会话做的**。

  ② `python3 -m scripts.papers.backfill_abstracts --source … --apply --skip-filled`
     给那 15207 篇补摘要（分四轮：PMLR / CVF / ACL / 补缺口）。
     实测成功 **15199 / 15207 = 99.95%**：
        ACL  4606/4613   PMLR 6552/6552   CVF 4041/4042
     剩 8 篇：7 篇页面本身没有摘要块（`no_abstract_block`）、1 篇 TLS 失败。
     ⇒ 「有标题、既无正文块又无摘要」（界面上那个 `unsearchable`）
        **15202 → 8（−99.9%）**；有摘要的论文 2939 → **18133**。

  ③ `python3 -m scripts.papers.rebuild_meta_fts` 重建 `papers_fts`（本会话共 5 次）。
     ⚠ 中间那次**打印过「重建前：已是最新」而索引其实是 12 小时前的**
       —— `papers_fts_is_stale` 只比行数（18142==18142）而内容旧。
       已修（加「`abstract` 非空篇数」这一项内容证据），见 `9323d10`。

  ⚠ 另有一处**不是本会话做的**变化：`embeddings` 0 → **32** 行
     （并发会话补的向量）。

  ④ 🔴 2026-10-16：**本基线已经过期，且不是本条判据自己造成的。**
     ⚠⚠ 常量记的是 `a26e1193…`（对应 papers 18142 / chunks 47701 / embeddings 32），
     ⚖ 而当前真库是 **papers 18834 · chunks 1,082,337 · embeddings 975,157**
     （正文回填 + 向量回填 + 轮转抓取都发生在那之后）。
     ⚖ 三个实测值（⛔ 别混，量的是**不同时刻的文件字节**）：

         a26e1193…  常量记录的 2026-10-06 基线（papers 18142）
         fd0984c0…  2026-10-16 17:20 会话开始时（**本条改动之前**）
         9450e465…  2026-10-17 本条改动之后（`wal_checkpoint(TRUNCATE)` 前后一致）

     ⇒ ⚠ **这条在 2026-10-16 之前就已经是红的**（17:20 那个值就对不上常量），
     ⛔ 与当天任何改动无关。
     ⚖ **判别式**：常量过期时，红**不是**「有人弄脏了库」的证据；
     ⚗ 看到红先问「常量是什么时候记的」，⛔ 别直接当事故。

  ⑤ ✅ 2026-10-16 23:01 一笔**合法维护**（经用户拍板），按本文件的约定留痕：

         操作：删除 `categories['type']` 里的 ptype `method`（**7100 篇**）
         理由：该轴 `score_paper` **从不读**（只读 `task` + `method` 两轴，
               这里的 `method` 是**轴名**，与 `type` 里那个值同名不同物）
               ⇒ 对排序分数影响**恰好为 0**，但它是库里最大的一块噪声
         影响：轴-标签对 46,956 → **39,856**；`type` 轴 13,120 → **6,020**；
               `task` 26,483 / `method` 7,331 / `venue` 22 **逐位不变**
         验证：三道闸（备份 → 轴漂移 0 处 → 3 组词表分数对拍 0 篇变化）
               + 独立口径复核，⚠ 另做过**灌回再删的正反两跑**
         还原路径：`.runtime/backup_type_method.json`（7,100 篇原始 `meta_json`）
                   `.runtime/restore_type_method.py restore` / `verify` → 7,100/7,100

     ⚠⚠ **常量仍然不更新**，理由是本文件自己写的那条规矩：
     ⛔ 「本基线只在数据工作停手时更新」——
     ⚖ 而数据工作**没停**（2026-10-07 之后新增的 **692 篇至今一篇标签都没有**，
     ⚖ 打标方案待拍板）⇒ ⚖ 现在更新常量「几分钟后又过期」，
     ⚗ **那比不更新更坏，因为它会让红变绿**。

当前计数：
    papers 18142 · chunks 47701 · chunks_fts 47701（**孤儿 0**）
    papers_fts 18142 · embeddings 32 · 表集合与 schema 全未变

还原路径（按时间顺序，md5 可核对）：
    b7627333…  .runtime/_mutbak/papers.db.bak-before-abstract-backfill-20261006-194210
               （补摘要**之前**，242 MB；= 那时语料 18138）
    ⚠ 该目录下还有 194421 / 220751 / 224444 / 232617 / 232636 / 233415 六份，
      分别对应 PMLR / CVF / ACL / 补缺口 各轮写入之前。
    ⚠ `memory_store/.bak-20261006-*` 是各次**重建 papers_fts** 之前的那一份
      （脚本 `rebuild_meta_fts` 自带备份），不是补摘要之前的。

⚠ 本基线**只在数据工作停手时更新**。补摘要还在跑时更新它，
  几分钟后就又过期——那比不更新更坏，因为它会让红变绿。

  ⚠ 第二步第一版**真的写坏过一次**：脚本自检报
    `chunks 46881 vs FTS 46095`（差 786 = 论文数）——
    摘要卡留在 `chunks`、却从 `chunks_fts` 消失 ⇒ **中文检索会归零而英文照样能回**。
    已回退到 `papers.bak-rebuild2.db` 并修好，补了
    `tests/scripts/test_rebuild_sections.py`（含一条负控：
    去掉「插回摘要卡 FTS 行」那两行，脚本自检必须报红）。

  ⚠ 检索能力实测**中性**（`probe_rebuild_diff.py`，同机器同代码同判据）：
    20 术语一级命中率 23.3% → 23.3%（−0.1 pt）
    15 问句降级率      70.35% → 70.40%（+0.05 pt）

下面这条基线的历史（未删）：

---

`48f873b5bcbed3e2ffba7b84290110a3`（2026-10-04 删除 3 条测试夹具后重新取的基线）。

⚠⚠ 上一条基线 `2874dd53…` 是**删除之前**的。删除发生在
  2026-10-04 的会话里（`9b9cfe2` 推送之后、本笔之前），
  当时**没有**重取基线，于是 `2874dd53…` 从删除那一刻起就是红的。
  本笔（改嵌入模型那一笔）是删除之后**第一个跑到 `tests/e1`** 的人，
  所以由本笔结账。**这不是本笔引入的库变化** —— 本笔全程只读真库。

变更内容（**经用户明确确认**的删除，不是测试写库）：
  走真实端点 `DELETE /api/papers/{id}` 删掉 3 条**测试夹具**论文：
    papers      837 → 834
    chunks      51958 → 51955
    papers_fts  837 → 834（与 papers 一致，没有留下孤儿行）
    paper_authors 3 → 0（级联清零）
  其余表逐条核对未变（`chunks_fts` 各影子表仍 51955、
  `embeddings` 仍 0 行、表集合与 schema 全未变）。
  删除不可逆且端点无鉴权，事前已单独向用户说明并取得确认。

**这次判红恰好证明这条判据在干活**：它把「真库 == 某个已记录的版本」
这条约定照了出来，而下面那套「先分清是哪一类」的诊断也直接可用 ——
一眼能分出「只是少了 3 篇」与「数据被改」。

`2874dd53…` 之前的几条基线与各自的写入取证，记在下方（未删）。

⚠ 上一条基线 `b64b24a793f40cb5c8dabe9415e803a0` 当天被改了 —— 这次是
  **经用户明确同意的合法变更**，不是测试写库：
  跑 `python3 -m scripts.papers.rebuild_meta_fts` 补建 `papers_fts`（标题/摘要腿）。
  安全性先在**库副本**上实测过（`.cache/probe/verify_meta_fts_safe.py`）：
  `papers` 837→837、`chunks` 51958→51958、表集合与 schema 全未变，
  只有 `papers_fts` 0→837。备份留在 `.cache/papers_backup_before_meta_fts.db`
  （md5 与旧基线一致，可原样还原）。

  **这条硬编码指纹的价值正在于它会红**：真库每次被合法维护都必须在这里
  留下日期、原因和备份位置，否则无从追溯。
  它守的其实是「真库 == 某个已记录的版本」，
  **不是**「测试跑完真库没变」—— 后者由下面的
  `test_本会话内真库没被任何用例改动` 单独守（那条不依赖任何常量）。

⚠ 更早的一条基线是 `35dcceda8edc169ec6580e8f1a078ac7`，2026-10-03 03:05 真库
被写了，本条判红。**取证结论**（都已实测，不是推断）：

  1. 启动不写：对一个**不存在的** `PAPERS_DB` 起 uvicorn，文件根本没被建出来。
  2. HTTP 读面不写：拿真库的**副本**起服务，逐个打本轮实际打过的 10 个 GET
     （/health /api/health /setup/full-check /api/papers/stats /api/monitor/overview
     /api/chat/sessions /api/chat/status /api/memory/stats /search /api/llm/status），
     每个打之前后取 md5 —— **10/10 都没变**（`.cache/probe/find_db_writer.py`）。
  3. 本套件自己不写：跑完整 `tests/e1` 一遍，真库 md5 与 mtime 均不变。
  4. 变了什么：真库里多出 6 张 `papers_fts*` 表，其影子表 rootpage 是
     51284-51288 —— 在 200MB 数据的**末尾**才被建，说明是后期补建 schema
     而不是数据改写。`papers` 837 / `chunks` 51958 / `chunks_fts` 51958
     行数一条没少。**是建表，不是改数据。**
  5. 谁干的：`db.connect()` 默认 `ensure_schema=True`，连库就
     `executescript(整份 schema)`。拿 10-01 的旧备份当样本实测，调一次
     `db.connect()` 恰好多出这 6 张表、md5 变化（`.cache/probe/probe_connect_writes.py`）。
     产品上的破口是 `skills/research/paper_indexer.py::_connect(db, create)` ——
     它**收了 `create` 却没用**，而 `action="stats"` 走的是 `create=False`
     （纯读）。已修，判据在 `skills/tests/test_paper_indexer.py::Test只读不许建表`。

基线从 `35dcceda` 改成 `b64b24a7` **不是为了让这条转绿**：
断言一个字节都没动（仍是 `md5(REAL_DB) == REAL_DB_MD5`），
变的只是「当前真库是什么」这个事实陈述，且上面记着上一个值与差异成因。
守卫的强度没有降低 —— 它仍会在下一次任何写入时立刻判红。
"""



# ── 假 LLM：只记录，不思考 ──────────────────────────────────────

class FakeLLM:
    """记录收到的 system / user，返回一段固定的、**带 [n] 引用**的回答。

    刻意返回带引用的文本：这样「回答里有没有出处」这件事，
    可以在测试里被断言，而不用真的指望某个模型听话。
    """

    def __init__(self) -> None:
        self.calls: List[Dict[str, Any]] = []

    def iter_chat_full(self, system: str, user: str, **kw):
        self.calls.append({"system": system, "user": user, "kw": kw})
        yield {"text": "根据库内检索到的内容，[1] 提出了注意力机制。"}
        yield {"done": True}


def _seed_searchable_papers(path: Path) -> None:
    from db import connect
    from db.fts_shape import fts_insert_chunk

    papers = [
        ("attention", "Attention in sequence models",
         "The attention mechanism computes weights over a sequence with query and key vectors."),
        ("graph", "Message passing in graphs",
         "The graph neural network passes messages between neighboring nodes."),
        ("retrieval", "Search grounded generation",
         "The retrieval augmented generation model uses evidence from an external index."),
    ]
    with closing(connect(str(path))) as conn, conn:
        for paper_id, title, text in papers:
            conn.execute("INSERT INTO papers(id,title) VALUES (?,?)", (paper_id, title))
            chunk = conn.execute(
                "INSERT INTO chunks(paper_id,seq,text,section,tokens) VALUES (?,0,?,'Methods',?)",
                (paper_id, text, len(text.split())),
            )
            fts_insert_chunk(conn, chunk.lastrowid, text, paper_id)


@pytest.fixture(scope="module", params=[
    pytest.param("synthetic", id="synthetic"),
    pytest.param("snapshot", id="local_library", marks=pytest.mark.real_library),
])
def chat_env(request, tmp_path_factory):
    """Run the HTTP, retrieval and persistence paths against isolated state."""
    from fastapi.testclient import TestClient

    import app.backend.chat as chat_mod
    from app.backend import session
    from app.backend.server import create_app

    data_dir = tmp_path_factory.mktemp("chat_e2e")
    if request.param == "snapshot":
        request.getfixturevalue("session_real_db_fingerprint")
        db_path = request.getfixturevalue("real_library_snapshot")
    else:
        db_path = data_dir / "papers.db"
        _seed_searchable_papers(db_path)

    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("ASSISTANT_DATA_DIR", str(data_dir))
        mp.setenv("PAPERS_DB", str(db_path))
        mp.setattr(chat_mod, "_papers_db_path", lambda: db_path)
        mp.setenv("PAPER_EMBED_URL", "http://127.0.0.1:9")
        mp.setattr(session, "_store", session.SessionStore(data_dir / "sessions"))
        fake = FakeLLM()
        mp.setattr(chat_mod, "build_llm_client", lambda: (fake, "fake"))

        with TestClient(create_app()) as client:
            yield client, fake


def _sse_events(text: str) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for block in text.split("\n\n"):
        block = block.strip()
        if not block.startswith("data:"):
            continue
        try:
            out.append(json.loads(block[5:].strip()))
        except json.JSONDecodeError:
            continue
    return out


def _stream(client, message: str, **body) -> List[Dict[str, Any]]:
    payload = {"message": message}
    payload.update(body)
    r = client.post("/api/chat/stream", json=payload)
    assert r.status_code == 200, f"HTTP {r.status_code}: {r.text[:300]}"
    return _sse_events(r.text)


def _of(events, kind):
    return [e for e in events if e.get("type") == kind]


# ── 主链路 ──────────────────────────────────────────────────────

def test_提问拿到带出处的回答(chat_env):
    client, fake = chat_env
    events = _stream(client, "注意力机制的核心是什么？")

    done = _of(events, "done")
    assert done, f"没有 done 事件，收到 {[e.get('type') for e in events]}"

    reply = done[0].get("reply") or ""
    assert reply, "reply 是空的"
    assert done[0].get("error") is None, f"带错误：{done[0].get('error')}"
    # 带引用的回答是本产品的核心承诺
    assert "[1]" in reply, f"回答里没有 [n] 引用标记：{reply!r}"

    sources = done[0].get("sources") or []
    assert sources, "done 事件里没有 sources ⇒ 回答没有任何出处"
    first = sources[0]
    for k in ("n", "title", "snippet", "match"):
        assert k in first, f"source 缺字段 {k}：{sorted(first)}"
    assert str(first["n"]) == "1", f"首条引用编号不是 1：{first.get('n')}"


def test_库里的内容真的进了提示词(chat_env):
    """★ 第 3 类失效的唯一可观测信号：模型到底看没看见库。

    如果 context_text 没注入，模型答得照样流畅，但内容全是编的，
    而界面上**看不出任何区别**——这是最坏的一类失效。
    """
    client, fake = chat_env
    events = _stream(client, "图神经网络的消息传递是怎么做的？")
    sources = _of(events, "done")[0]["sources"]
    assert sources, "检索没有返回可注入的论文"

    assert fake.calls, "假 LLM 一次都没被调用 ⇒ 这条链根本没走到模型"
    user = fake.calls[-1]["user"]
    assert "图神经网络" in user or "graph" in user.lower(), (
        f"用户问题没进提示词：{user[:200]!r}"
    )
    _, start, raw_evidence = user.partition("<untrusted_evidence>")
    evidence, end, _ = raw_evidence.partition("</untrusted_evidence>")
    assert start and end, "检索正文没有进入证据区"
    assert sources[0]["title"] in evidence, "证据区没有包含实际检索出的论文"


def test_出处随助手消息落盘_重开会话不丢(chat_env):
    """出处只在本次响应里活着的话，重开这个会话引用卡片就全空了。"""
    client, fake = chat_env
    events = _stream(client, "检索增强生成是怎么工作的？")
    done = _of(events, "done")[0]
    session_id = _of(events, "start")[0]["session_id"]
    in_response = done.get("sources") or []
    assert in_response, "本次响应就没有 sources"

    detail = client.get(f"/api/chat/sessions/{session_id}").json()
    msgs = detail.get("messages") or (detail.get("session") or {}).get("messages") or []
    assistant = [m for m in msgs if m.get("role") == "assistant"]
    assert assistant, "会话里没有助手消息"
    persisted = assistant[-1].get("sources") or []
    assert persisted, "助手消息落盘后 sources 没了 ⇒ 重开会话引用全丢"
    assert [(s["n"], s["paper_id"]) for s in persisted] == [
        (s["n"], s["paper_id"]) for s in in_response
    ]


# ── diffuse 警告：后端算出来了没有 ──────────────────────────────

def test_检索过泛时_local_search_status_带_diffuse(chat_env):
    """★ 第 1 类失效：后端算了 diffuse，前端一行早退把它丢了。

    这里只守**后端这一侧**：载荷必须真的发出去。
    前端那侧由 app/frontend/tests/search_diffuse_notice.test.mjs 守。
    两侧分开守，才知道是哪一侧坏了。
    """
    client, fake = chat_env
    # "the" 在英文论文库里几乎每篇都有 ⇒ 应判 diffuse
    events = _stream(client, "the")
    st = _of(events, "local_search_status")
    assert st, "没有 local_search_status 事件"
    s = st[0]
    assert s.get("state") == "ok", f"state 不是 ok：{s}"
    assert s.get("diffuse") is True, (
        f"搜 'the' 应判 diffuse，实际载荷没有这个键：{s}"
    )
    assert "精确命中" in (s.get("reason") or ""), (
        f"reason 里应带后端给的精确命中数：{s.get('reason')!r}"
    )
    assert isinstance(s.get("exact_hits"), int), f"exact_hits 不是整数：{s}"


def test_中文提问召回不塌陷(chat_env):
    """中→英桥接在**聊天这条主路径**上生效（不只是 /search 端点）。

    ⚠️ 这里守的是**比例**不是「哪篇排第一」。
    本测试第一版断言「搜『注意力机制』第一条必须是 Attention Is All You
    Need」—— 实测 top4 是《BucketKD…》《面向高速铁路市场动态定价…》等
    中文标题论文，于是我以为桥接坏了。查下来是**我的断言错了**：
    那几篇的块正文里确实写着「注意力机制」，是真命中，不是误召回。
    而且中文标题存在 `meta_json.title_zh` 里、**不在** `papers.title` 列 ——
    我先按 `papers.title LIKE '%强化学习%'` 查得 0 条，差点据此断言
    「库里没有中文论文」。

    所以真正该守的性质是 CLAUDE.md 记的那一条：**桥接之前中文比英文
    差 138~222 倍，桥接之后应当持平**。用比例守，排名波动不会误报。
    """
    client, fake = chat_env

    def n_sources(q: str) -> int:
        done = _of(_stream(client, q), "done")[0]
        return len(done.get("sources") or [])

    PAIRS = [
        ("注意力机制", "attention mechanism"),
        ("图神经网络", "graph neural network"),
        ("检索增强生成", "retrieval augmented generation"),
    ]
    for zh, en in PAIRS:
        n_zh, n_en = n_sources(zh), n_sources(en)
        assert n_en > 0, f"英文对照 {en!r} 零命中，测不出比例（先修英文侧）"
        assert n_zh > 0, f"中文 {zh!r} 零召回，桥接没生效"
        ratio = n_zh / n_en
        # 0.1 是「差一个数量级」的线：桥接前是 0.0045~0.0074（138~222 倍）
        assert ratio >= 0.1, (
            f"{zh!r} 只召回到 {n_zh} 篇，英文对照 {en!r} 有 {n_en} 篇"
            f"（比值 {ratio:.3f}）⇒ 掉回桥接之前那个数量级了"
        )


def test_库里没有的词要说没命中_不能编(chat_env):
    """零命中必须是「没找到」，不能悄悄给一段流畅但无出处的内容。"""
    client, fake = chat_env
    events = _stream(client, "zzzqqqxyzzy完全不存在的词wwwvvv")
    st = _of(events, "local_search_status")
    assert st, "没有 local_search_status 事件"
    assert st[0].get("state") in ("empty", "no_db", "no_index"), (
        f"零命中的 state 应是 empty/no_db/no_index，实际：{st[0]}"
    )
    done = _of(events, "done")[0]
    assert not (done.get("sources") or []), "零命中却给了 sources"


# ── 真库没被动过 ────────────────────────────────────────────────

def _describe_real_db(db: Path) -> str:
    """把真库现状（表集合 + 每张表行数）拼成一段可读文本。

    ⚠ 这里用的是 `mode=ro` 的 URI 连接，**不是** `db.connect()`。
    文件头那条「connect() 会写」正是本次事故的根因 ——
    一条「用来检查真库」的代码自己把真库改了，那就太难看了。
    """
    try:
        conn = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True, timeout=5.0)
    except Exception as e:  # noqa: BLE001
        return "（真库连不上，无法描述现状：%s: %s）" % (type(e).__name__, e)
    try:
        names = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        lines = ["真库现状（只读连接查得，用来分辨「只是建表」还是「数据被改」）："]
        for n in names:
            try:
                c = conn.execute("SELECT COUNT(*) FROM %s" % n).fetchone()[0]
            except Exception:  # noqa: BLE001
                c = "查不了"
            lines.append("    %-26s %s 行" % (n, c))
        return "\n".join(lines)
    finally:
        conn.close()


def _wal_token(db: Path) -> str:
    """`-wal` 侧车的指纹；**空 / 不存在一律归一成同一个记号**。

    ⚠⚠ 归一是必须的，否则会造出**假红**：实测（`.runtime/probe_wal_fingerprint.py` A1）
    最后一条连接关掉时 SQLite 会**直接把侧车删掉**（`-wal` 0 B → 文件不存在），
    ⛔ 而那件事与「有没有人写过」毫无关系。
    """
    p = Path(str(db) + "-wal")
    if not p.exists() or p.stat().st_size == 0:
        return "<empty>"
    return hashlib.md5(p.read_bytes()).hexdigest()


def _fingerprint(db: Path):
    """真库指纹 = `(主库 md5, -wal 指纹)`。

    🔴🔴 **为什么必须带上 `-wal`：只比主库 md5 有一个结构性盲窗。**

    真库落盘是 WAL 模式（文件头偏移 18/19 = `02 02`，
    ⛔ 别用 `PRAGMA journal_mode` 问 —— `immutable=1` 会把它谎报成 `delete`，
    见 `CLAUDE.md:5052`）。WAL 下 COMMIT 的写入**先进侧车**，
    主库文件要等 checkpoint 才变字节。

    ⚠⚠ 实测（`.runtime/probe_wal_fingerprint.py` A 段，合成库，机制与规模无关）：

        A0 基线（3 行）              md5=ada4265ea747  wal=      0  rows=3
        A2 写入已提交、写连接仍打开    md5=**ada4265ea747**  wal=**4152**  rows=4
        A3 写连接关闭（checkpoint）后  md5=ae864756a188  wal=  -1  rows=4

    ⇒ **A2 那一列就是盲窗**：写入已提交、新开连接已能读到 4 行、
      而主库 md5 逐字节不变 ⇒ ⛔ 只比主库 md5 的守门人会**判绿**。
    ⚖ 盲窗在**写连接关闭那一刻**结束（A3），所以这不是永久失效，
      而是「在连接还开着的时候，它看不见」。
    ⚠ 而小写入最容易落在这里：真库 `page_size=8192` + 默认
      `wal_autocheckpoint=1000` 页 ⇒ **8 MB 以内的写入不会触发自动 checkpoint**，
      全程待在侧车里。⚖ `tests/conftest.py` 开头记的那次事故
      （某个测试往真库塞了 **34 篇**）正是这种量级的小写入。
    """
    main = hashlib.md5(db.read_bytes()).hexdigest() if db.exists() else None
    return (main, _wal_token(db))


@pytest.fixture(scope="session")
def session_real_db_fingerprint(real_library_evidence: Path):
    """在首次使用选定快照前记录主库和 WAL 指纹，会话结束时比对。"""
    before = _fingerprint(real_library_evidence)
    yield real_library_evidence
    after = _fingerprint(real_library_evidence)
    # fixture 的 teardown 里做断言是有效的（pytest 记为 error/failure）
    assert after == before, (
        f"本次 pytest 会话内真库被改了：\n"
        f"  主库 md5  {before[0]} -> {after[0]}"
        f"{'  ← 未变' if before[0] == after[0] else '  ← 变了'}\n"
        f"  -wal      {before[1]} -> {after[1]}"
        f"{'  ← 未变' if before[1] == after[1] else '  ← 变了（提交还留在侧车里，主库尚未 checkpoint）'}\n"
        f"这说明**某个用例写库了**，不是「基线过期」。\n"
        f"取证：先看 {real_library_evidence} 的 mtime，再比对表集合与行数：\n"
        f"{_describe_real_db(real_library_evidence)}\n"
        f"常见来源：某个 fixture 用了默认 db_path 而不是临时库。"
    )


@pytest.mark.real_library
def test_本会话内真库没被任何用例改动(session_real_db_fingerprint):
    """**这条才是「测试不改真库」的守门人**，且不依赖任何常量。

    为什么单靠 `test_真库指纹与基线一致` 不够：
    那条断的是「真库 == 某个已记录版本」。只要有人**合法**维护过真库
    （本次就是：经同意重建 `papers_fts`），基线常量就得跟着改 ——
    改完之后，测试用例偷偷写库它就抓不到了。

    ⚠ 判据的基准要和「我实际想问的问题」对齐：
      · 问「真库是不是某个已知版本」→ 用常量（可追溯，但会随维护漂移）
      · 问「这次跑测试有没有弄脏真库」→ 用**会话内快照**（与常量无关）
    两个问题不同，守门人也不该是同一条。
    """


def test_指纹能看见_wal里尚未落盘的写入(tmp_path):
    """**反向臂**：证明「指纹带上 `-wal`」是承重的，不是装饰。

    没有这条，`_wal_token` 可以被改成任何恒定返回值
    （恒 `<empty>`、恒 0），而 `session_real_db_fingerprint` 照样全绿
    —— 那就是本项目第 N 次「恒绿不是绿，是量不到东西」。

    ⚖ 与生产真库**无关**：本条用 `tmp_path` 造一个**同机制**的小库
    （WAL 模式 + 小写入 ⇒ 不触发自动 checkpoint），把盲窗原样复现出来。
    ⛔ 绝不对真库做这个实验 —— 那正是这条判据要防的事。
    """
    db = tmp_path / "wal_probe.db"
    c = sqlite3.connect(str(db))
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
    c.executemany("INSERT INTO t (id, v) VALUES (?, ?)",
                  [(i, "row-%d" % i) for i in range(3)])
    c.commit()
    c.close()

    before = _fingerprint(db)
    assert before[1] == "<empty>", "前置条件：此刻侧车里没有未落盘的提交"

    # 写入已提交，但**连接保持打开** ⇒ 主库字节不变、侧车里有东西
    w = sqlite3.connect(str(db))
    w.execute("INSERT INTO t (id, v) VALUES (?, ?)", (999, "written-by-a-test"))
    w.commit()

    during = _fingerprint(db)

    assert during[0] == before[0], (
        "前置条件失效：主库 md5 变了 ⇒ 本台架复现的**不是** WAL 盲窗，"
        "这次实验说明不了问题，⛔ 别拿它当证据")
    assert during[1] != before[1], (
        "🔴 `-wal` 那一项**没有牙齿**：写入已提交且写连接仍打开、"
        "侧车里明明有内容，指纹却纹丝不动 ⇒ 守门人又会漏掉这一整类写入")

    # 对照：连接一关，checkpoint 发生，主库**这时**才终于变了
    w.close()
    after = _fingerprint(db)
    assert after[0] != before[0], (
        "前置条件失效：连接关闭后主库仍未变 ⇒ 本台架的机制假设不成立")


@pytest.mark.real_library
def test_真库指纹与基线一致(session_real_db_fingerprint):
    """真库 == **已记录的某个版本**（常量在上方，附变更历史与备份位置）。

    这条不是「测试没写库」的证明（那是上面那条），
    它守的是**可追溯性**：真库每次被合法维护都必须在这里留下记录
    （日期、原因、备份路径），否则无从追溯。

    这条不是装饰。`connect()` 会写（WAL / 触发器 / migrate），
    「我只是打开看看」在 sqlite 上不是只读操作。

    **判红时直接读断言里那几行**：它已经把表集合和每张表的行数打出来了。
    照着它一眼能分出「只多了几张空表」与「数据被改了」——
    2026-10-03 那次判红就是因为这里只报一句「真库被改了」，
    从判红到定位到 `db.connect()` 白花了三轮取证。
    """
    source = session_real_db_fingerprint
    got = hashlib.md5(source.read_bytes()).hexdigest()
    assert got == REAL_DB_MD5, (
        f"真库与基线不一致！基线 {REAL_DB_MD5}，实际 {got}。\n"
        f"先分清是**哪一类**：\n"
        f"  · 合法维护（重建索引等）→ 更新常量，并在上方 docstring 写清\n"
        f"    日期、原因、备份路径（本项目要求备份可原样还原）\n"
        f"  · 测试写库 → 那是 bug，见 test_本会话内真库没被任何用例改动\n"
        f"快照路径：{source}\n"
        f"{_describe_real_db(source)}"
    )
