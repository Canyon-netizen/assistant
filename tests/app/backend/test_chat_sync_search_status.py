# -*- coding: utf-8 -*-
"""同步路径必须投递检索状态（`/api/chat` 与 `/api/chat/regenerate`）。

## 这个判据在钉什么

2026-10-03 之前，`retrieve_sources_detailed()` 把「库不存在 / 库是空的 /
检索炸了 / 没命中」四种情况全判了出来，**流式那一支**也把它发上了 SSE，
但 `send_message` / `edit_and_regenerate` 调的是列表视图
`retrieve_sources()` —— `rstat` 连同「库坏了 vs 库里没有」这个区分
一起被丢掉。

实测（真库副本 + 真实路由 + 假 LLM，不联网）：

    库健康时点 ✏️ 保存并重新生成 → done.sources 4 条、徽标 [1][2][3][4] 正常
    把库移走再点一次           → {"status":"ok","error":null,"sources":[]}
                                响应里**任何诊断字段都没有**
                                落盘消息的 sources 也被清掉

⇒ 引用徽标整排消失、模型凭参数知识照答、界面显示「✅ 已重新生成」。
三重病叠加：假绿灯 + 静默吞掉 + 故障渲染成肯定结论。

## 判据为什么打真实路由

`edit_and_regenerate` / `send_message` 与它们的路由都在闭包里，
`from ... import` 拿不到；在测试里重写一遍逻辑是**副本**，
副本测不出真代码的回归。所以这里用 `TestClient` 打真实路由 ——
顺带能抓到「函数算好了、路由手工挑键时漏挑」这一层
（实测就是它：函数返回里有 `local_search`，路由的返回体里没有）。

## 变异清单（每条都要判红）

1. 两处路由各自删掉 `"local_search": result.get("local_search")` → 红
2. `needs_local_search_notice` 去掉 `if not st.get("state"): return False`
   → `None`/`{}` 会凭空报「检索未成功」 → 红
3. 判据里 `not in (RETR_OK, RETR_SKIPPED)` 改成 `== RETR_SKIPPED`
   → 健康态也开始投递（噪声） → 红
"""
import os
import sys

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, os.getcwd())

from app.backend import chat as chat_mod  # noqa: E402
from app.backend.chat import register_chat_routes  # noqa: E402
from app.backend.session import register_session_routes  # noqa: E402


class _FakeClient:
    """假 LLM：只记录注入的 prompt，不联网。"""

    model = "judge-fake"
    seen: list = []

    def __init__(self):
        self.timeout = 30

    def _rec(self, system, user_text, **kw):
        type(self).seen.append(user_text)
        return {"text": "【判据假回复】", "thinking": "", "truncated": False}

    def chat_full(self, system, user_text, **kw):
        return self._rec(system, user_text, **kw)

    def chat(self, system, user_text, **kw):
        return self._rec(system, user_text, **kw)["text"]

    def iter_chat_full(self, system, user_text, **kw):
        self._rec(system, user_text, **kw)
        yield {"text": "【判据假回复·流式】", "done": True}


@pytest.fixture()
def cli(tmp_path, monkeypatch):
    """真路由 + 假 LLM + 空数据目录（⇒ 库不存在）。"""
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path / "data"))
    _FakeClient.seen = []
    monkeypatch.setattr(chat_mod, "build_llm_client",
                        lambda: (_FakeClient(), "判据：假客户端"))
    app = FastAPI()
    register_session_routes(app)
    register_chat_routes(app)
    return TestClient(app)


def _seed_session(cli, text="扩散模型的可控生成有哪些代表工作？"):
    sid = cli.post("/api/chat/sessions", json={"title": "判据"}).json()["session"]["id"]
    cli.post("/api/chat/sessions/%s/messages" % sid, json={"content": text})
    return sid


def _last_assistant(body):
    msgs = (body.get("session") or {}).get("messages") or []
    tail = [m for m in msgs if m.get("role") == "assistant"]
    return tail[-1] if tail else None


# ── ① 路由必须把 local_search 投出去 ────────────────────────────────

def test_regenerate_响应体带检索状态(cli):
    """库不存在时，重新生成的响应体必须带 state 与原因。"""
    sid = _seed_session(cli)
    body = cli.post("/api/chat/regenerate", json={
        "session_id": sid, "index": 0, "content": "扩散模型的可控生成有哪些代表工作？",
    }).json()
    assert body.get("status") == "ok"
    # 键必须在场（哪怕值是 None）——「缺席」与「有话说但说完了」要能区分
    assert "local_search" in body, (
        "重新生成的响应体里没有 local_search 键 ⇒ 上游算好的检索状态"
        "在这条路由被丢掉了（这就是原缺陷）")
    ls = body.get("local_search")
    assert isinstance(ls, dict) and ls.get("state"), (
        "库不存在却拿不到 state ⇒ 界面无法区分「库坏了」与「库里没有」")
    assert ls.get("state") in ("no_db", "no_index", "error")
    assert ls.get("reason"), "有状态就必须说清为什么（不能只有状态码）"


def test_聊天端点也带检索状态(cli):
    """`/api/chat` 是手工挑键的第二个路由，容易只改一处。"""
    sid = cli.post("/api/chat/sessions", json={"title": "判据"}).json()["session"]["id"]
    body = cli.post("/chat", json={
        "session_id": sid, "message": "扩散模型的可控生成有哪些代表工作？",
    }).json()
    assert body.get("status") == "ok", body
    assert "local_search" in body, "POST /chat 的返回体漏了 local_search"
    assert (body.get("local_search") or {}).get("state"), (
        "库不存在时 /chat 也必须报出状态，否则它和 regenerate 行为不一致")


# ── ② 状态必须随消息落盘（历史回放时才还在） ───────────────────────

def test_检索状态随助手消息落盘(cli):
    sid = _seed_session(cli)
    body = cli.post("/api/chat/regenerate", json={
        "session_id": sid, "index": 0, "content": "扩散模型的可控生成有哪些代表工作？",
    }).json()
    msg = _last_assistant(body)
    assert msg is not None, "没有落盘助手消息"
    assert msg.get("local_search"), (
        "检索状态没随消息落盘 ⇒ 重开历史会话时这句话就没了"
        "（这正是 papers.js 那段注释里说的 SSE-only 缺陷）")


# ── ③ 健康时必须**不**投递（不能为了修一个缺陷制造噪声） ────────────

@pytest.mark.parametrize("rstat", [
    {"state": "ok"},
    {"state": "ok", "count": 4, "query": "x"},
    {"state": "skipped"},
])
def test_健康态不投递(rstat):
    assert chat_mod.needs_local_search_notice(rstat) is False, (
        "%r 不该投递：检索正常时多说一句就是噪声" % (rstat,))
    assert chat_mod.local_search_notice(rstat) is None, (
        "不投递时必须返回 None，**不能**返回空 dict —— "
        "空 dict 与「键不存在」在消费端 .get() 之后完全一样")


# ── ④ ok 态里也必须说话的情况（载荷算对了不等于投递了） ──────────────

@pytest.mark.parametrize("rstat", [
    {"state": "ok", "diffuse": True, "exact_hits": 42138, "reason": "该词过于常见"},
    {"state": "ok", "scoped_fallback": True, "reason": "退回开篇"},
    {"state": "ok", "scoped_overview": True, "reason": "你问的是整篇"},
    {"state": "ok", "scoped_exhausted": True, "reason": "这一篇读完了"},
])
def test_ok态里必须投递的情况(rstat):
    assert chat_mod.needs_local_search_notice(rstat) is True, (
        "%r 是 state=ok 但仍必须让用户知道的情况，漏了它就是死代码" % (rstat,))
    out = chat_mod.local_search_notice(rstat)
    assert isinstance(out, dict) and out.get("state") == "ok"


# ── ⑤ 故障态：state 与 reason 都要在 ───────────────────────────────

@pytest.mark.parametrize("rstat,expect", [
    ({"state": "no_db", "reason": "库不存在"}, "no_db"),
    ({"state": "no_index", "reason": "库是空的"}, "no_index"),
    ({"state": "error", "reason": "检索出错"}, "error"),
    ({"state": "empty", "reason": "已检索，没有命中"}, "empty"),
])
def test_故障态必须投递(rstat, expect):
    assert chat_mod.needs_local_search_notice(rstat) is True
    out = chat_mod.local_search_notice(rstat)
    assert out.get("state") == expect
    assert out.get("reason"), "故障态必须带 reason：只给状态等于让界面自己编原因"


# ── ⑥ 「不知道」不能渲染成「故障」 ────────────────────────────────
#
# 这一条是**修的过程中真的踩到**的：第一版判据写成
#   `st.get("state") not in (RETR_OK, RETR_SKIPPED)`
# 而 `{}` / `None` 的 state 都是 None ⇒ 空状态被判成「有话说」
# ⇒ 前端会凭空渲染「本地论文库检索未成功」。

@pytest.mark.parametrize("empty", [None, {}, {"count": 3}, {"reason": "只有原因"}])
def test_空状态不得凭空报故障(empty):
    assert chat_mod.needs_local_search_notice(empty) is False, (
        "%r 没有 state ⇒ 这是「不知道」，不是「检索失败」。"
        "投递它会让界面凭空指控用户" % (empty,))
    assert chat_mod.local_search_notice(empty) is None


# ── ⑦ 生产代码不许再走列表视图（它就是那个缺陷的形状） ─────────────

def test_生产代码不再调列表视图():
    """`retrieve_sources` 是原缺陷的入口：它拿得到 []，拿不到「为什么」。

    ⚠ 这条判据第一版用 `grep 'retrieve_sources('` 扫源码，**当场判红**——
      但红的原因不是有调用点，而是它把**注释和 docstring 里的提及**
      也算进去了（实测命中 3 行全是注释）。
      ⇒ grep 匹配源码分不清「调用」与「提到」，这类判据天生带假阳性。
      改用 AST：只看真正被调用的 `Name`/`Attribute` 节点。
    """
    import ast
    import inspect

    tree = ast.parse(inspect.getsource(chat_mod))
    calls = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        name = None
        if isinstance(fn, ast.Name):
            name = fn.id
        elif isinstance(fn, ast.Attribute):
            name = fn.attr
        if name == "retrieve_sources":
            calls.append(getattr(node, "lineno", "?"))
    assert not calls, (
        "chat.py 第 %s 行还在调 retrieve_sources()（列表视图）—— "
        "那个视图丢掉 rstat，调用它就等于把「库坏了 vs 库里没有」"
        "重新合并掉" % calls)
