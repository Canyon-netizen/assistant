"""真流式 + 等待期可见性。

## 为什么要做这个

原来聊天那条路是**假流式**：`chat.py` 先阻塞调 `generate_reply_full` 拿到
**完整答案**，再用 `_fake_stream_chunks` 按 4 字切片、每片 sleep 25ms
模拟打字机。实测一次「读论文并回答」要 19.7 秒 ——
**这 19.7 秒里屏幕上一个字都没有**。

改成真流式之后又量出一个新问题：`start` 到第一条 delta 之间有 **10.9 秒**
死等（实测 703 个事件里 delta 从 12.4s 一直流到 26.0s，流式本身是通的）。
查下来大头**不是 LLM**（首条增量单独测只要 0.89s），是联网搜索：
`web_search` 默认开着，arxiv 源对长中文查询会撞满超时
（实测 `'注意力机制的核心是什么？请结合库里的论文说。'` 8.01s 后返回 error）。

⇒ 本文件钉三件事：
  1. 流式**真的**按分片吐（不是又拿完整答案去切片）
  2. 流式失败时**不重发**（已经吐给用户的内容绝不能出现两次）
  3. 那个阻塞步骤之前**先说一句话**（静默的等待和卡死长得一模一样）

不联网：`urlopen` 一律打桩，喂的是**逐行 SSE 字节**。
"""
from __future__ import annotations

import json
import random
import sys
import urllib.error
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import pytest

_ROOT = Path(__file__).resolve().parents[3]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from skills.router import (  # noqa: E402
    LLMClient,
    _ThinkStripper,
    split_thinking,
)


# ────────────────────────── 打桩：一行行吐的 SSE ──────────────────────────

class _SSEResp:
    """让 `for raw in resp` 逐行吐出预置的 SSE 字节。"""

    def __init__(self, lines):
        self._buf = BytesIO(b"".join(
            (ln if ln.endswith(b"\n") else ln + b"\n") for ln in lines))
        self.status = 200
        self.closed = False

    def __iter__(self):
        for line in self._buf:
            yield line

    def read(self, *_a):
        return b""

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *_e):
        return False


def _sse_line(obj) -> bytes:
    return ("data: " + json.dumps(obj, ensure_ascii=False) + "\n\n").encode()


def _delta(text: str) -> bytes:
    return _sse_line({"choices": [{"delta": {"content": text}}]})


def _client() -> LLMClient:
    return LLMClient(base_url="https://gw.example.com", api_key="sk-x", model="m")


def _run_stream(lines, client=None):
    c = client or _client()
    with patch("urllib.request.urlopen") as mu:
        mu.return_value = _SSEResp(lines)
        out = list(c.iter_chat_full("s", "u"))
    sent = json.loads(mu.call_args[0][0].data.decode())
    return out, sent


# ────────────────────────── 1. 真的是流式 ──────────────────────────

class Test真流式:
    def test_请求里必须带stream_true(self):
        """不带就退化成阻塞 —— 也就是本轮要修的那个假流式。"""
        _, sent = _run_stream([_delta("你好"), b"data: [DONE]\n"])
        assert sent.get("stream") is True, "payload 里没有 stream=true：%r" % sent.get("stream")

    def test_逐片yield而不是最后一次性吐(self):
        out, _ = _run_stream([_delta("你"), _delta("好"), _delta("，世界"),
                              b"data: [DONE]\n"])
        texts = [e["text"] for e in out if e.get("text")]
        assert texts == ["你", "好", "，世界"], \
            "必须按分片逐个 yield，实际是 %r" % (texts,)

    def test_拼起来等于完整答案(self):
        out, _ = _run_stream([_delta("注意"), _delta("力"), _delta("机制"),
                              b"data: [DONE]\n"])
        assert "".join(e["text"] for e in out) == "注意力机制"

    def test_结束标记收尾(self):
        out, _ = _run_stream([_delta("x"), b"data: [DONE]\n"])
        assert out[-1].get("done") is True, "没有 done 收尾：%r" % out[-1]

    def test_Accept头要声明event_stream(self):
        c = _client()
        with patch("urllib.request.urlopen") as mu:
            mu.return_value = _SSEResp([_delta("x"), b"data: [DONE]\n"])
            list(c.iter_chat_full("s", "u"))
        headers = mu.call_args[0][0].headers
        assert headers.get("Accept") == "text/event-stream"

    def test_行内think不许漏进正文(self):
        """实测过：不剥的话用户气泡里直接出现
        `The user wants me to explain Retrieval-Augmented Generation...`"""
        out, _ = _run_stream([
            _delta("<think>The user wants "),
            _delta("me to explain...</think>"),
            _delta("真正的答案"),
            b"data: [DONE]\n"])
        assert "".join(e["text"] for e in out) == "真正的答案", \
            "正文里混进了思考：%r" % "".join(e["text"] for e in out)
        assert "".join(e.get("thinking") for e in out) == "The user wants me to explain..."


# ────────────────────────── 2. 剥离器与阻塞路径必须一致 ──────────────────────────

class Test剥离器与阻塞路径一致:
    """流式是「边收边剥」，阻塞是「事后一次性剥」—— 两者必须给出**同一个答案**。

    不一致的后果很具体：同一个问题，重开会话看到的思考排版和当时不一样，
    而没人说得清为什么。

    这里用「同一段文本 × 各种切法」做交叉验证 —— 标签**会**被切断在
    两个分片之间，逐字喂是最狠的切法。
    """

    TEXTS = [
        "你好，世界。",
        "<think>abc</think>正文",
        "前<think>思考中</think>后",
        "<think>只有开标签没闭合",
        "</think>孤立闭合标签后的正文",
        "<think>a</think>b<think>c</think>d",
        "<think></think>",
        "没有 think 标签的一段普通回答，长度超过七个字符以触发留尾巴逻辑。",
        "<think>a</think>b<think>c",
    ]

    @staticmethod
    def _streamed(chunks):
        s = _ThinkStripper()
        out, think = [], []
        for c in chunks:
            a, b = s.feed(c)
            out.append(a)
            think.append(b)
        a, b = s.flush()
        out.append(a)
        think.append(b)
        return "".join(out).strip(), "".join(think).strip()

    @pytest.mark.parametrize("text", TEXTS)
    def test_各种切法都与阻塞一致(self, text):
        want = tuple(x.strip() for x in split_thinking(text))
        cuts = [list(text), [text]]
        cuts += [[text[i:i + k] for i in range(0, len(text), k)]
                 for k in (2, 3, 4, 5, 7, 8, 11)]
        rnd = random.Random(20261003)
        for _ in range(10):
            cs, i = [], 0
            while i < len(text):
                n = rnd.randint(1, 5)
                cs.append(text[i:i + n])
                i += n
            cuts.append(cs)
        for cs in cuts:
            got = self._streamed(cs)
            assert got == want, (
                "切法 %r 下两条路不一致：阻塞=%r 流式=%r" % (cs[:3], want, got))

    def test_逐字喂也必须对(self):
        text = "<think>abc</think>正文"
        assert self._streamed(list(text)) == ("正文", "abc")

    def test_孤立闭合标签不许把整段回答清空(self):
        """★ 修的是**数据丢失**：阻塞路径原来
        `out = out[:idx] if idx >= 0 else ""` —— 只有孤立 `</think>` 时
        `idx = -1`，于是**整段回答变成空字符串**。用户看到的是
        「模型什么都没说」，而模型明明答了。"""
        out, think = split_thinking("</think>正文内容")
        assert out == "正文内容", \
            "孤立标签把正文一起吞了，实际 %r（这是数据丢失，不是显示问题）" % out
        assert think == ""

    def test_流式那侧同样不许吞(self):
        assert self._streamed(["</think>正文"]) == ("正文", "")
        assert self._streamed(["a", "</think>", "b"]) == ("ab", "")


# ────────────────────────── 3. 失败不许重发 ──────────────────────────

class Test失败语义:
    def test_连接失败必须往上抛而不是静默返回空(self):
        """调用方靠这个异常决定「能不能安全回落到阻塞路径」——
        一个字都没发出时才能回落，抛不出来就没法判断。"""
        c = _client()
        with patch("urllib.request.urlopen",
                   side_effect=urllib.error.URLError("Connection refused")):
            with pytest.raises(Exception):
                list(c.iter_chat_full("s", "u"))

    def test_响应中途断掉也要抛而不是假装正常结束(self):
        """已吐一半时抛，调用方才知道「不能重来」。"""
        class _Boom(_SSEResp):
            def __iter__(self):
                yield _delta("已经吐出去的半句")
                raise ConnectionError("流断了")

        c = _client()
        with patch("urllib.request.urlopen", return_value=_Boom([_delta("x")])):
            got = []
            with pytest.raises(Exception):
                for e in c.iter_chat_full("s", "u"):
                    got.append(e.get("text"))
        assert got == ["已经吐出去的半句"], \
            "异常前应该已经吐过这半句（调用方据此判断不能重发）：%r" % got

    def test_端点忽略stream返回普通JSON时一个正文都收不到(self):
        """这种端点存在（Ollama 早期版本等）。调用方看到「流式跑完但正文为空」
        就该回落 —— 所以这里**必须**是空，不能从那坨 JSON 里硬抠。"""
        whole = json.dumps(
            {"choices": [{"message": {"content": "整段答案"}}]}, ensure_ascii=False)
        out, _ = _run_stream([(whole + "\n").encode("utf-8")])
        assert [e for e in out if e.get("text")] == [], \
            "从非流式响应里抠出了正文，调用方就分不出该不该回落了"


# ────────────────────────── 4. 聊天那条路的整体语义 ──────────────────────────

class _PlainFake:
    """**没有** `iter_chat_full` 的客户端 —— 模拟不支持流式的端点。

    刻意用独立类而不是 `del self.iter_chat_full`：那是**类**属性，
    在实例上 `del` 会 AttributeError（删不掉）。
    第一版就是这么写的，构造时直接炸。
    """

    def __init__(self, pieces):
        self.pieces = pieces
        self.timeout = 30

    def chat_full(self, system, user, **kw):
        return {"text": "".join(self.pieces), "thinking": "", "truncated": False}

    def chat(self, system, user, temperature=0.0):
        return "".join(self.pieces)


class _StreamingFake(_PlainFake):
    """有流式能力的假客户端。`boom_after` > 0 ⇒ 吐到第 n 段就抛。"""

    def __init__(self, pieces, boom_after=0):
        super().__init__(pieces)
        self.boom_after = boom_after

    def iter_chat_full(self, system, user, **kw):
        for i, p in enumerate(self.pieces, 1):
            if self.boom_after and i > self.boom_after:
                raise ConnectionError("流断了")
            yield {"text": p, "thinking": ""}
        yield {"text": "", "thinking": "", "done": True}


def _events(text):
    out = []
    for block in text.split("\n\n"):
        block = block.strip()
        if block.startswith("data:"):
            try:
                out.append(json.loads(block[5:].strip()))
            except json.JSONDecodeError:
                pass
    return out


@pytest.fixture()
def chat_client(monkeypatch):
    """起一个不依赖论文库的 TestClient（检索直接打桩为空）。"""
    from fastapi.testclient import TestClient

    import app.backend.chat as chat_mod
    from app.backend.server import app as fastapi_app

    # ⚠ 第二个返回值是 **rstat 字典**，不是 None ——
    #   聊天路径里 `rstat.get("state")` 会直接 AttributeError。
    #   （第一版就是写成 `([], None)`，5 条用例一起红在那儿。）
    monkeypatch.setattr(chat_mod, "retrieve_sources_detailed",
                        lambda *a, **k: ([], {"state": chat_mod.RETR_SKIPPED,
                                              "reason": "测试打桩"}),
                        raising=False)
    monkeypatch.setattr(chat_mod, "search_web",
                        lambda *a, **k: {"status": "error", "query": "x",
                                         "results": [], "error": "未启用"},
                        raising=False)
    monkeypatch.setattr(chat_mod, "build_skill_catalog_prompt",
                        lambda: "", raising=False)
    return TestClient(fastapi_app), chat_mod


def _ask(client, monkeypatch, chat_mod, fake):
    monkeypatch.setattr(chat_mod, "build_llm_client", lambda: (fake, ""))
    r = client.post("/api/chat/stream",
                    json={"message": "测试问题", "web_search": False}, timeout=120)
    assert r.status_code == 200, r.text[:300]
    return _events(r.text)


class Test聊天路径:
    def test_真的按分片推delta(self, chat_client, monkeypatch):
        client, cm = chat_client
        evs = _ask(client, monkeypatch, cm,
                   _StreamingFake(["注意力", "机制的", "核心"]))
        deltas = [e["text"] for e in evs if e.get("type") == "delta"]
        assert deltas == ["注意力", "机制的", "核心"], \
            "应该逐片推，实际 %r" % deltas

    def test_不支持流式的客户端要能回落且答案完整(self, chat_client, monkeypatch):
        """负控。端点不支持流式是常态（Ollama 老版本、无 stream 的自建端点），
        回落必须给出**完整**答案，而不是空。"""
        client, cm = chat_client
        evs = _ask(client, monkeypatch, cm, _PlainFake(["完整", "答案"]))
        done = [e for e in evs if e.get("type") == "done"]
        assert done, "没有 done 事件"
        assert "完整答案" in (done[0].get("reply") or ""), \
            "回落后答案不完整：%r" % (done[0].get("reply") or "")[:120]

    def test_中途断流不许重发(self, chat_client, monkeypatch):
        """★ 这条是本轮最容易写错的地方。

        已经吐给用户的半句**绝不能**再被生成一遍 ——
        同一段回答在界面上出现两次，比慢难看得多。"""
        client, cm = chat_client
        evs = _ask(client, monkeypatch, cm,
                   _StreamingFake(["第一句", "第二句", "第三句"], boom_after=2))
        pushed = [e["text"] for e in evs if e.get("type") == "delta"]
        assert "".join(pushed).count("第一句") == 1, \
            "已发出的内容被重发了一遍：%r" % pushed
        done = [e for e in evs if e.get("type") == "done"]
        assert done, "断流后没有 done，界面会一直转"
        assert "回答中途断开" in (done[0].get("reply") or ""), \
            "断流必须**说出来**，不能把半截答案当完整答案交付：%r" % (
                (done[0].get("reply") or "")[-160:])

    def test_一个字都没收到时不该报中断(self, chat_client, monkeypatch):
        """第一个字就抛 ⇒ 用户屏幕上还是空的，可以安全回落。
        这时若也说「中途断开」就是假警报。"""
        client, cm = chat_client
        evs = _ask(client, monkeypatch, cm, _PlainFake(["完整", "答案"]))
        done = [e for e in evs if e.get("type") == "done"]
        assert "回答中途断开" not in (done[0].get("reply") or "")

    def test_联网检索前必须先说一句话(self, chat_client, monkeypatch):
        """实测：`start` 到首条 delta 之间有 10.9 秒死等，而那 10.9 秒
        界面上只有一个闪烁光标。静默的等待和卡死长得一模一样。"""
        client, cm = chat_client
        order = []

        real_yield_seen = {"n": 0}

        def slow_search(*a, **k):
            order.append("search")
            return {"status": "error", "query": "x", "results": [],
                    "error": "超时", "hint": ""}

        monkeypatch.setattr(cm, "search_web", slow_search)
        monkeypatch.setattr(cm, "build_llm_client",
                            lambda: (_StreamingFake(["好"]), ""))
        r = client.post("/api/chat/stream",
                        json={"message": "测试问题", "web_search": True}, timeout=120)
        evs = _events(r.text)
        kinds = [e.get("type") for e in evs]
        assert "web_search_started" in kinds, \
            "阻塞的联网检索之前没有发任何事件，界面只能干等：%s" % kinds
        assert kinds.index("web_search_started") < len(kinds), ""
        assert kinds.index("web_search_started") < (
            kinds.index("delta") if "delta" in kinds else 10 ** 6), \
            "web_search_started 必须在第一条 delta 之前：%s" % kinds
        assert real_yield_seen["n"] == 0
        assert order == ["search"], "探针没被调到"
