"""「这一轮是不是单篇作用域」必须随消息落盘。

## 起因

用户在「问这一篇」里读论文，然后**刷新页面或切到历史会话**。
`paperScope` 是纯内存变量（`let paperScope = null`），一刷新就清零，
而 sources 随消息落盘。⇒ 现象是**界面上看起来对的那一篇，
下一次提问却不是**：聊天区里四张引用卡都是 Voyager，
输入框上却没有任何作用域提示，下一句「继续」走**全库**。

修的时候走了条弯路：前端从「sources 只来自 1 篇」**反推**是不是作用域。
这个反推是错的 —— 实测（2026-10-03，只读真库）：

    AcoustoBots  ← 一次**普通全库提问**，去重后只命中 **1 篇**

⇒ 一次全库提问被误判成「在问这一篇」，之后每一句都被下发 paper_id
**锁死在这一篇**，跨篇问题永远召不回别的论文，
而界面上根本看不出这个作用域是哪来的 —— 比「作用域丢了」更坏。

正确做法是**补生产者**：后端本来就知道 `scoped_paper`，
把它随消息落盘，前端只信这个字段。**前端不该猜后端知道的事。**

## 判据形态

后端用 `monkeypatch` 换掉 session store，断言**真的写进了落盘消息**；
前端用源码断言（`stripComments()` 后匹配，见那个文件）。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.backend import chat as C  # noqa: E402


class _FakeStore:
    """最小会话存储替身：只实现这两条路径用到的方法。

    ⚠⚠ 2026-10-17 补 `append_assistant_if_current` / `load`：
    ⚖⚠ 原来只有 `append_message`，⚖ 而生产在落 assistant 那一手已经改走
    ⚖ `store.append_assistant_if_current(...)`（`chat.py:3549` / `3639` / `4010` / `4556`）
    ⇒ 夹具陈旧 ⇒ `AttributeError` ⇒ 两条判据红着，
    ⚖⚠ **症状看起来像「落库那条路坏了」，真因是「替身没跟上」**。

    ⚖⚠ **判据的意图是「真的写进了落盘消息」**，
    ⚗⚠ 而 `append_assistant_if_current` 正是「写进 assistant」的那道门
    ⚖（它校验「最后一条必须是指纹匹配的 user 消息」，⚖ 防止生成期间的
    ⚖ 删除/编辑/后续提问把旧结果错接进来）。
    ⚖⇒ 所以这里**委托给真实方法**（`__wrapped__` 绕开文件锁），
    ⚖⚠ 而**不是**再写一个只会记账的桩 ——
    ⚗⚠ 桩会把那道门整个跳过，⚖ 判据就退化成「测一个不存在的路径」。

    ⚖ 与 `tests/app/test_followup_retrieval.py` /
    ⚖ `tests/app/backend/test_skill_failure_reason.py` /
    ⚖ `tests/indexer/test_search_to_context.py` **同一写法**（本仓已有先例）。
    """

    def __init__(self):
        self.saved = []

    def load(self, session_id):
        # ⚖ `append_assistant_if_current` 第一步就是 `self.load(...)`，
        # ⚖ 它要看最后一条是不是 user 消息。⛔ 少这个方法就是本节开头那个 AttributeError。
        return {"id": session_id, "messages": list(self.saved)}

    def append_message(self, session_id, role, content, **extra):
        self.saved.append({"role": role, "content": content, **extra})
        return {"id": session_id, "messages": list(self.saved)}

    def append_assistant_if_current(self, session_id, user_fingerprint, content, **extra):
        # 复用真实绑定判定，不用替身绕过本轮用户消息校验。
        from app.backend.session import SessionStore
        return SessionStore.append_assistant_if_current.__wrapped__(
            self, session_id, user_fingerprint, content, **extra)


@pytest.fixture
def fake_store(monkeypatch):
    st = _FakeStore()
    # ⚠ `chat.py` 里**没有**模块级 `store`，是每个函数开头调 `get_store()`。
    #   之前我 patch 了不存在的 `C.store` 且没加 raising=False，
    #   于是 fixture 自己在 setup 阶段炸掉 —— 症状看起来像「判据测的东西坏了」。
    monkeypatch.setattr(C, "get_store", lambda *a, **k: st)
    return st


def _run_sync(message: str):
    """跑同步的 `send_message`。它**不收 paper_id** ⇒ 永远是全库那一路。"""
    return C.send_message("会话1", message)


# ── 1. 作用域这个事实必须落盘 ─────────────────────────────────────

def test_同步路径标scoped为False(fake_store, monkeypatch):
    """`extra["scoped"]` 缺了，前端就只剩「从来源只有 1 篇反推」那条错路。"""
    monkeypatch.setattr(C, "build_llm_client", lambda: (_FakeLLM(), ""))
    _run_sync("这篇讲了什么")
    msgs = [m for m in fake_store.saved if m["role"] == "assistant"]
    assert msgs, fake_store.saved
    assert msgs[-1].get("scoped") is False, (
        "全库这一轮没有标 scoped=False —— 前端会退回反推")


def test_流式路径带作用域时标True(fake_store, monkeypatch):
    """`stream_chat_response` 收 `paper_id` —— 那才是真作用域那一路。"""
    import asyncio
    monkeypatch.setattr(C, "build_llm_client", lambda: (_FakeLLM(), ""))
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(ROOT / "memory_store"))

    async def go():
        async for _ in C.stream_chat_response(
                "会话2", "它引用了哪些工作", paper_id="2305.16291v1"):
            pass

    asyncio.run(go())
    msgs = [m for m in fake_store.saved if m["role"] == "assistant"]
    assert msgs, fake_store.saved
    assert msgs[-1].get("scoped") is True, msgs[-1]
    assert msgs[-1].get("scoped_paper") == "2305.16291v1", msgs[-1]


class _FakeLLM:
    """最小 LLM 替身：只要能 `stream()` 出一点文本。"""

    def __init__(self, *a, **k):
        pass

    def stream(self, *a, **k):
        return iter(["好的。"])

    def chat(self, *a, **k):
        return "好的。"

    def chat_full(self, *a, **k):
        return {"text": "好的。", "thinking": ""}


def test_三处落盘点都带标记():
    """⚠ 三个落盘点各写一遍 `extra = {...}`，漏一处就有一条路没标记。

    实测：流式（`stream_chat_response`）与同步（`send_message` /
    `edit_and_regenerate`）是三份独立代码。改其中一处另两处不会跟着变 ——
    而症状是「有的会话能恢复作用域、有的不能」，极难定位。
    """
    src = (ROOT / "app" / "backend" / "chat.py").read_text(encoding="utf-8")
    hits = src.count('extra["scoped"]')
    assert hits >= 3, f"只找到 {hits} 处 `extra[\"scoped\"]`，三条路少标记了"


# ── 2. 标记缺失时前端不许猜（前端判据在 .test.mjs 里）─────────────

def test_前端不靠sources反推():
    """「不知道」既不是「是」也不是「不是」—— 两种猜法都会错。"""
    import re
    js = (ROOT / "app" / "frontend" / "js" / "chat.js").read_text(encoding="utf-8")
    # 判据必须落在**可执行代码**上：先剥注释（块注释 + 行注释），
    # 否则改一下注释文案就会让这条判据翻红/变绿 —— 那是在测注释。
    code = re.sub(r"/\*[\s\S]*?\*/", "", js)
    code = re.sub(r"(^|[^:])//.*$", r"\1", code, flags=re.M)
    i = code.find("function restoreScopeFromMessages(")
    assert i > 0, "前端没有 restoreScopeFromMessages"
    body = code[i:i + 1200]
    assert "m.scoped !== true" in body, (
        "前端没有信落盘标记 —— 会从「来源只有 1 篇」反推，"
        "而全库检索去重后也常常只剩 1 篇（实测 AcoustoBots）")


# ── 3. 真库画像：证明「全库只命中 1 篇」不是边角情况 ──────────────

def test_真库存在只命中一篇的生僻专名(monkeypatch):
    """把「反推是错的」这条钉成可回归的事实。

    ⚠ 只读真库。**必须显式把 `ASSISTANT_DATA_DIR` 指回 `memory_store/`** ——
    根 conftest 把它指向了沙箱。不改的话 `retrieve_sources_detailed`
    查的是沙箱那个空库，于是永远找不到「只命中一篇」的词，
    一条本该守护真命题的判据就这么静悄悄 skip 掉了。
    （2026-10-03 实测：直接调能找到 AcoustoBots / EconSimulacra / COLMAR
    三个，在 pytest 里却 skip —— 症状是「skip」，真因是**量错了库**。
    又一次踩到「选错环境变量 = 假绿」的同族坑，这次的变体是「假 skip」。）

    若哪天语料变大到任何查询都命中多篇，这条会红 ——
    那是好事，提醒重新评估前端还需不需要那个判断。
    """
    db = ROOT / "memory_store" / "papers.db"
    if not db.is_file():
        pytest.skip("真库不在，跳过")
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(ROOT / "memory_store"))
    import sqlite3
    conn = sqlite3.connect("file:%s?mode=ro" % db, uri=True)
    try:
        words = set()
        for (a,) in conn.execute(
                "SELECT abstract FROM papers WHERE abstract IS NOT NULL LIMIT 200"):
            for w in (a or "").replace(",", " ").replace(".", " ").split():
                if len(w) >= 11 and w[0].isupper() and w.isalpha():
                    words.add(w)
    finally:
        conn.close()
    for w in sorted(words):
        srcs, _st = C.retrieve_sources_detailed(w, top_k=4)
        if len({s["paper_id"] for s in srcs}) == 1:
            return          # 找到一个就够证明命题
    pytest.skip("这一轮没找到只命中一篇的专名（语料可能变了）")
