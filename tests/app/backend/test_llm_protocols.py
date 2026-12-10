"""LLM 两套协议客户端的测试。

覆盖：
- `LLMClient`（OpenAI 兼容）：路径 / 请求体 / 响应解析 / 错误映射
- `AnthropicClient`（Anthropic 原生）：同上，外加 base_url 归一化与
  "content 里没有文本块" 的处理
- `chat.build_llm_client`：provider → 客户端的选路，以及 `_normalize_base_url`
  不再给 anthropic 硬套 /v1
- `llm.LLMStatus.probe_chat_path`：只测试配置选中的协议与生产路径，404 不换协议

这些用例不联网：urlopen 一律打桩，断言的是**打到了哪个 URL、发了什么头和体**。
"""
from __future__ import annotations

import asyncio
import json
import sys
import urllib.error
from http.client import HTTPMessage
from pathlib import Path
from unittest.mock import patch

import pytest

_ROOT = Path(__file__).resolve().parents[3]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from app.backend.chat import _normalize_base_url, build_llm_client  # noqa: E402
from app.backend.llm import LLMStatus  # noqa: E402
from skills.router import (  # noqa: E402
    ANTHROPIC_VERSION,
    AnthropicClient,
    LLMClient,
)


# ────────────────────────── 打桩工具 ──────────────────────────


class _FakeResponse:
    """够 urllib.request.urlopen 当上下文管理器用就行。"""

    def __init__(self, payload: dict, status: int = 200):
        self._raw = json.dumps(payload).encode("utf-8")
        self.status = status

    def read(self, *_args):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


def _http_error(code: int, body: str = "") -> urllib.error.HTTPError:
    headers = HTTPMessage()
    return urllib.error.HTTPError(
        url="https://example.invalid",
        code=code,
        msg="Boom",
        hdrs=headers,
        fp=None,
    ) if not body else _http_error_with_body(code, body, headers)


def _http_error_with_body(code: int, body: str, headers: HTTPMessage):
    import io

    return urllib.error.HTTPError(
        url="https://example.invalid",
        code=code,
        msg="Boom",
        hdrs=headers,
        fp=io.BytesIO(body.encode("utf-8")),
    )


def _request_of(mock_urlopen) -> object:
    """取出打桩收到的 Request（断言 URL / 头 / 体用）。"""
    assert mock_urlopen.call_count == 1, f"期望打 1 次请求，实际 {mock_urlopen.call_count}"
    return mock_urlopen.call_args[0][0]


# ────────────────────────── OpenAI 兼容协议 ──────────────────────────


class TestLLMClientOpenAIProtocol:
    def test_posts_to_chat_completions(self):
        with patch("urllib.request.urlopen") as mock:
            mock.return_value = _FakeResponse(
                {"choices": [{"message": {"content": "你好"}}]})
            out = LLMClient(base_url="http://localhost:11434/v1",
                            api_key="ollama", model="qwen3:8b").chat("sys", "user")

        assert out == "你好"
        req = _request_of(mock)
        assert req.full_url == "http://localhost:11434/v1/chat/completions"
        payload = json.loads(req.data.decode("utf-8"))
        assert payload["messages"] == [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "user"},
        ]
        # OpenAI 兼容协议认 Bearer
        assert req.get_header("Authorization") == "Bearer ollama"

    def test_base_url_trailing_slash_does_not_double(self):
        c = LLMClient(base_url="https://api.openai.com/v1/", model="gpt-4o")
        assert c.base_url == "https://api.openai.com/v1"

    def test_404_raises_readable_error_with_url_and_body(self):
        with patch("urllib.request.urlopen") as mock:
            mock.side_effect = _http_error(404, '{"error":"no such endpoint"}')
            with pytest.raises(RuntimeError) as ei:
                LLMClient(base_url="https://api.minimaxi.com/anthropic",
                          model="x").chat("s", "u")

        msg = str(ei.value)
        assert "404" in msg
        assert "https://api.minimaxi.com/anthropic/chat/completions" in msg  # 实际打到的地址
        assert "no such endpoint" in msg  # 服务端原文
        assert "OpenAI 兼容协议" in msg  # 说明这是哪套协议

    def test_401_raises_auth_hint(self):
        with patch("urllib.request.urlopen") as mock:
            mock.side_effect = _http_error(401, '{"error":"bad key"}')
            with pytest.raises(RuntimeError) as ei:
                LLMClient(base_url="https://api.openai.com/v1", model="x").chat("s", "u")
        assert "鉴权被拒" in str(ei.value)


# ────────────────────────── Anthropic 原生协议 ──────────────────────────


class TestAnthropicClientNativeProtocol:
    def test_posts_to_v1_messages_with_anthropic_headers(self):
        with patch("urllib.request.urlopen") as mock:
            mock.return_value = _FakeResponse({
                "content": [{"type": "text", "text": "来自 Claude 的回答"}],
                "usage": {"input_tokens": 7, "output_tokens": 5},
            })
            out = AnthropicClient(base_url="https://api.minimaxi.com/anthropic",
                                  api_key="sk-real", model="claude-sonnet-4-5"
                                  ).chat("系统提示", "用户问题", temperature=0.3)

        assert out == "来自 Claude 的回答"
        req = _request_of(mock)
        assert req.full_url == "https://api.minimaxi.com/anthropic/v1/messages"
        # 认证走 x-api-key + 版本号，不靠 Bearer
        assert req.get_header("X-api-key") == "sk-real"
        assert req.get_header("Anthropic-version") == ANTHROPIC_VERSION

    def test_payload_shape_system_top_level_and_max_tokens(self):
        with patch("urllib.request.urlopen") as mock:
            mock.return_value = _FakeResponse({"content": [{"type": "text", "text": "ok"}]})
            AnthropicClient(base_url="https://api.anthropic.com",
                            model="claude").chat("系统提示", "用户问题", temperature=0.5)

        payload = json.loads(_request_of(mock).data.decode("utf-8"))
        assert payload["system"] == "系统提示"          # 顶层参数
        assert payload["messages"] == [{"role": "user", "content": "用户问题"}]  # 不是两条
        assert payload["max_tokens"] > 0                # 必填，缺了服务端会 400
        assert payload["temperature"] == 0.5

    @pytest.mark.parametrize(("host", "model", "thinking", "expected"), [
        ("api.minimaxi.com", "MiniMax-M3.1-Flash", False, None),
        ("api.minimax.cn", "MiniMax-M4", False, None),
        ("api.minimax.io", "MiniMax-M3.1-Flash", False, None),
        ("api.minimaxi.com", "MiniMax-M3.1-Flash", True, "adaptive"),
        ("api.minimaxi.com", "MiniMax-M3", False, "disabled"),
        ("api.anthropic.com", "claude-sonnet-4-5", False, "disabled"),
        ("example.org", "MiniMax-M3.1-Flash", False, "disabled"),
    ])
    def test_thinking_flag_respects_minimax_provider_requirements(self, host, model, thinking, expected):
        client = AnthropicClient(base_url=f"https://{host}/anthropic", api_key="fixture", model=model)
        with patch("urllib.request.urlopen") as mock:
            mock.return_value = _FakeResponse({"content": [{"type": "text", "text": "ok"}]})
            assert client.chat_full("", "u", thinking=thinking)["text"] == "ok"
            regular = json.loads(_request_of(mock).data)
        events = (event for event in ({"type": "message_stop"},))
        with patch("skills.router._tool_stream_frames", return_value=events) as frames:
            list(client.iter_turn_with_tools("", [{"role": "user", "content": "u"}], [], thinking=thinking))
            streaming = frames.call_args.args[1]
        for payload in (regular, streaming):
            if expected is None:
                assert "thinking" not in payload
            else:
                assert payload["thinking"] == {"type": expected}

    def test_empty_system_is_not_sent(self):
        with patch("urllib.request.urlopen") as mock:
            mock.return_value = _FakeResponse({"content": [{"type": "text", "text": "ok"}]})
            AnthropicClient(base_url="https://api.anthropic.com", model="c").chat("", "u")
        assert "system" not in json.loads(_request_of(mock).data.decode("utf-8"))

    def test_skips_non_text_blocks(self):
        """content 里混着 thinking / tool_use 时，取第一个 text，不是第一个块。"""
        with patch("urllib.request.urlopen") as mock:
            mock.return_value = _FakeResponse({"content": [
                {"type": "thinking", "thinking": "…推理中…"},
                {"type": "text", "text": "真正的答案"},
            ]})
            out = AnthropicClient(base_url="https://api.anthropic.com",
                                  model="c").chat("s", "u")
        assert out == "真正的答案"

    def test_no_text_block_raises_instead_of_returning_empty(self):
        """返回空串会被上层误判成「模型没话说」，这里必须报错。"""
        with patch("urllib.request.urlopen") as mock:
            mock.return_value = _FakeResponse({"content": [{"type": "thinking",
                                                             "thinking": "只有推理"}]})
            with pytest.raises(RuntimeError) as ei:
                AnthropicClient(base_url="https://api.anthropic.com",
                                model="c").chat("s", "u")
        assert "没有文本块" in str(ei.value)

    @pytest.mark.parametrize("raw,expected", [
        ("https://api.minimaxi.com/anthropic", "https://api.minimaxi.com/anthropic"),
        ("https://api.minimaxi.com/anthropic/", "https://api.minimaxi.com/anthropic"),
        ("https://api.anthropic.com/v1", "https://api.anthropic.com"),
        ("https://api.anthropic.com/v1/messages", "https://api.anthropic.com"),
        ("https://api.anthropic.com/messages", "https://api.anthropic.com"),
    ])
    def test_base_url_is_normalized(self, raw, expected):
        """用户把路径填全了也不该打出 /v1/v1/messages。"""
        assert AnthropicClient(base_url=raw, model="c").base_url == expected
        assert AnthropicClient(base_url=raw, model="c").chat_url == f"{expected}/v1/messages"

    def test_404_error_names_the_native_path(self):
        with patch("urllib.request.urlopen") as mock:
            mock.side_effect = _http_error(404, '{"error":"unknown url"}')
            with pytest.raises(RuntimeError) as ei:
                AnthropicClient(base_url="https://api.minimaxi.com/anthropic",
                                model="c").chat("s", "u")
        msg = str(ei.value)
        assert "https://api.minimaxi.com/anthropic/v1/messages" in msg
        assert "Anthropic 原生协议" in msg
        assert "unknown url" in msg

    def test_403_error_is_auth_hint(self):
        with patch("urllib.request.urlopen") as mock:
            mock.side_effect = _http_error(403, '{"error":"no permission"}')
            with pytest.raises(RuntimeError) as ei:
                AnthropicClient(base_url="https://api.anthropic.com",
                                model="c").chat("s", "u")
        assert "鉴权被拒" in str(ei.value)

    def test_satisfies_llmlike_contract(self):
        """与 LLMClient 同一个契约，调用方（Orchestrator / chat.py）可无差别替换。"""
        import inspect

        from core.contracts import LLMLike

        client = AnthropicClient(base_url="https://api.anthropic.com", model="c")
        assert isinstance(client, LLMLike)
        assert inspect.signature(AnthropicClient.chat) == inspect.signature(LLMClient.chat)


# ────────────────────────── provider → 客户端 选路 ──────────────────────────


class TestBuildLLMClientRouting:
    def _set(self, monkeypatch, **fields):
        from app.backend import config as cfg_mod

        for k, v in fields.items():
            monkeypatch.setattr(cfg_mod.config.llm, k, v, raising=False)

    def test_anthropic_provider_builds_anthropic_client(self, monkeypatch):
        self._set(monkeypatch, provider="anthropic",
                  llm_base_url="https://api.minimaxi.com/anthropic",
                  llm_api_key="sk-x", llm_model="claude-sonnet-4-5", max_tokens=2048)
        client, reason = build_llm_client()
        assert reason == ""
        assert isinstance(client, AnthropicClient)
        assert client.chat_url == "https://api.minimaxi.com/anthropic/v1/messages"
        assert client.max_tokens == 2048  # 配置里的值被用上

    def test_openai_provider_still_builds_openai_client(self, monkeypatch):
        self._set(monkeypatch, provider="openai",
                  llm_base_url="https://api.openai.com/v1",
                  llm_api_key="sk-x", llm_model="gpt-4o")
        client, reason = build_llm_client()
        assert reason == ""
        assert isinstance(client, LLMClient)
        assert not isinstance(client, AnthropicClient)

    def test_ollama_provider_still_builds_openai_client_with_v1(self, monkeypatch):
        self._set(monkeypatch, provider="ollama",
                  llm_base_url="http://localhost:11434",
                  ollama_model="qwen3:8b")
        client, reason = build_llm_client()
        assert reason == ""
        assert isinstance(client, LLMClient)
        assert client.base_url == "http://localhost:11434/v1"

    @pytest.mark.parametrize("raw,provider,expected", [
        ("https://api.minimaxi.com/anthropic", "anthropic", "https://api.minimaxi.com/anthropic"),
        ("https://api.openai.com/v1", "openai", "https://api.openai.com/v1"),
        ("https://api.deepseek.com", "openai", "https://api.deepseek.com"),
        ("http://localhost:11434", "ollama", "http://localhost:11434/v1"),
    ])
    def test_normalize_base_url_per_provider(self, raw, provider, expected):
        """anthropic 不补 /v1 —— 补了就变成 /v1/v1/messages。"""
        assert _normalize_base_url(provider, raw) == expected

    def test_missing_fields_still_reported(self, monkeypatch):
        self._set(monkeypatch, provider="anthropic", llm_base_url="", llm_api_key="k",
                  llm_model="m")
        client, reason = build_llm_client()
        assert client is None and "Base URL" in reason


# ────────────────────────── probe_chat_path ──────────────────────────


class TestProbeChatPath:
    def test_anthropic_tries_native_messages_first(self):
        responses = []

        def fake_urlopen(req, timeout=None):
            responses.append(req.full_url)
            return _FakeResponse({"content": [{"type": "text", "text": "pong"}]})

        with patch("app.backend.llm._PROBE_OPENER.open", side_effect=fake_urlopen):
            out = asyncio.run(LLMStatus.probe_chat_path(
                provider="anthropic", base_url="https://api.minimaxi.com/anthropic",
                api_key="sk-x", model="claude"))

        assert out["status"] == "ok"
        assert out["url"] == "https://api.minimaxi.com/anthropic/v1/messages"
        assert out["protocol"] == "anthropic"
        assert responses == ["https://api.minimaxi.com/anthropic/v1/messages"]  # 一次就通，不多试

    def test_anthropic_probe_uses_native_headers(self):
        with patch("app.backend.llm._PROBE_OPENER.open") as mock:
            mock.return_value = _FakeResponse({"content": [{"type": "text", "text": "ok"}]})
            asyncio.run(LLMStatus.probe_chat_path(
                provider="anthropic", base_url="https://api.anthropic.com",
                api_key="sk-x", model="claude"))

        req = _request_of(mock)
        assert req.get_header("X-api-key") == "sk-x"
        assert req.get_header("Anthropic-version") == ANTHROPIC_VERSION
        assert json.loads(req.data.decode("utf-8"))["max_tokens"] == 1

    def test_anthropic_404_does_not_test_unused_protocol(self):
        seen = []
        def fake_urlopen(req, timeout=None):
            seen.append(req.full_url)
            if req.full_url.endswith('/v1/messages'):
                raise _http_error(404)
            return _FakeResponse({'choices': [{'message': {'content': 'ok'}}]})
        with patch("app.backend.llm._PROBE_OPENER.open", side_effect=fake_urlopen):
            out = asyncio.run(LLMStatus.probe_chat_path(
                provider='anthropic', base_url='https://gw.example.com', api_key='sk-x', model='m'))
        assert out['status'] == 'error'
        assert out['protocol'] == 'anthropic'
        assert seen == ['https://gw.example.com/v1/messages']

    def test_anthropic_401_stops_immediately_as_auth(self):
        """401/403 说明路径是对的（地址存在），不该继续试下一个候选。"""
        calls = []

        def fake_urlopen(req, timeout=None):
            calls.append(req.full_url)
            raise _http_error(401, '{"error":"login fail"}')

        with patch("app.backend.llm._PROBE_OPENER.open", side_effect=fake_urlopen):
            out = asyncio.run(LLMStatus.probe_chat_path(
                provider="anthropic", base_url="https://api.minimaxi.com/anthropic",
                api_key="sk-fake", model="claude"))

        assert out["status"] == "auth"
        assert out["url"] == "https://api.minimaxi.com/anthropic/v1/messages"
        assert len(calls) == 1

    def test_openai_probe_unchanged(self):
        seen = []

        def fake_urlopen(req, timeout=None):
            seen.append(req.full_url)
            return _FakeResponse({"choices": [{"message": {"content": "ok"}}]})

        with patch("app.backend.llm._PROBE_OPENER.open", side_effect=fake_urlopen):
            out = asyncio.run(LLMStatus.probe_chat_path(
                provider="openai", base_url="https://api.openai.com/v1",
                api_key="sk-x", model="gpt-4o"))

        assert out["status"] == "ok"
        assert out["protocol"] == "openai"
        assert seen == ["https://api.openai.com/v1/chat/completions"]

    def test_all_candidates_404_reports_tried_list(self):
        def fake_urlopen(req, timeout=None):
            raise _http_error(404)

        with patch("app.backend.llm._PROBE_OPENER.open", side_effect=fake_urlopen):
            out = asyncio.run(LLMStatus.probe_chat_path(
                provider="anthropic", base_url="https://gw.example.com",
                api_key="sk-x", model="m"))

        assert out["status"] == "error"
        assert out['tried'] == ['https://gw.example.com/v1/messages']


# ────────────────────────── 超时按生成量缩放 ──────────────────────────


def _ok_body() -> dict:
    return {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
            "usage": {"total_tokens": 10}}


class Test超时按生成量缩放:
    """`LLMClient` 的超时原来写死 `self.timeout = 30`，只有 `AnthropicClient` 会缩放。

    根因：`app/backend/chat.py:1779` 用 **duck-typing** 找 `_timeout_for`
    （写死类方法会在 OpenAI 兼容端点上抛 AttributeError），
    `LLMClient` 没有这个方法 ⇒ 那一步静默什么都不做
    ⇒ **OpenAI 兼容与 ollama 两条路的超时永远 30 秒**。

    30 秒对「读一篇论文并回答」必然不够，而这条路上**没有真流式**
    （`chat.py` 的 `_fake_stream_chunks` 是拿到完整答案之后按 4 字切片的
    打字机模拟）⇒ 用户盯屏 30 秒 → 超时 → 期间屏幕上什么都没出现。
    """

    def _timeout_used(self, client: LLMClient, **kwargs) -> float:
        """真打一次 urlopen（打桩），把**实际传进去的** timeout 抓出来。

        断言的是打桩收到的实参，不是「某个函数返回了什么」——
        中间隔了几层，函数对了但没用上，一样是坏的。
        """
        with patch("urllib.request.urlopen") as mu:
            mu.return_value = _FakeResponse(_ok_body())
            client.chat_full("s", "u", **kwargs)
        assert mu.call_count == 1, f"期望打 1 次，实际 {mu.call_count}"
        t = mu.call_args.kwargs.get("timeout")
        assert t is not None, "urlopen 没收到 timeout 实参"
        return t

    def _client(self) -> LLMClient:
        return LLMClient(base_url="https://gw.example.com", api_key="sk-x", model="m")

    def test_没有max_tokens时落到基值(self):
        """负控。判不出生成量（`get_default_client()`、探测路径都不传
        `max_tokens`）时，走的就是基值这一支。

        ⚠ 2026-10-03：原来写死 `== 30`、注释写「基值必须还是 30」——
        那条把**基值本身**当成了要保护的东西，于是基值永远锁死在 30。
        而实测（36 次真实调用）证明 30 会把能成功的任务判死：最慢成功
        一次 72 秒、58% 的成功调用 ≥30 秒。
        ⇒ 守卫改为「走基值这一支」（跟基线走）+ 另一条
        `test_基值不得低于实测需要` 钉住基值的**下限**。
        两者合起来才是完整守卫，缺一条都会漏。
        """
        assert self._timeout_used(self._client()) == LLMClient.TIMEOUT_BASE

    def test_大生成量不再被基值卡死(self):
        """★ 这条才是真缺陷：读一篇论文的回答要几千 token，基值必然超时。

        ⚠ 原来断言 `== 30 + 4000 // 20`：那个 `30` 是把基值抄了一遍 ——
          基值一改就红，而它要守的其实是「**缩放公式与 Anthropic 那套一致**」。
          ⇒ 改成跟 `TIMEOUT_BASE` 走，并把「明显高于基值」也钉住。
        """
        base = LLMClient.TIMEOUT_BASE
        got = self._timeout_used(self._client(), max_tokens=4000)
        assert got > base, f"传了 4000 token 的生成量，超时仍是 {got}s（基值 {base}）"
        assert got == base + 4000 // 20, "缩放公式要与 Anthropic 那套一致，实际 %r" % got

    def test_手滑配超大值时封顶而不是挂死(self):
        got = self._timeout_used(self._client(), max_tokens=10_000_000)
        assert got == LLMClient.TIMEOUT_CEILING, \
            "没封顶，配成 1000 万 token 就会挂死 %s 秒（实际 %r）" % (
                LLMClient.TIMEOUT_CEILING, got)

    def test_显式抬高的timeout不被按回去(self):
        """`chat.py:1783` 会按档位把 `client.timeout` 显式抬高，
        客户端不该用自己的公式把它按回去（那等于让档位失效）。"""
        c = self._client()
        c.timeout = 600
        assert self._timeout_used(c, max_tokens=100) == 600

    def test_非法max_tokens给基值不给假缩放(self):
        """判不了就是判不了：不该假装知道要等多久。

        ⚠ 这条**直接调方法**而不是走 `chat_full`：`router.py:353` 的
        `int(max_tokens)` 会先抛 `ValueError`，走不到超时那一步 ——
        那是另一件事（下面那条用例钉住它），别把两件事混成一条断言。
        """
        # ⚠ 2026-10-03：这四条原本硬编码 `== 30`。基值从 30 提到 120 之后
        #   照抄字面量是不行的 —— 照抄会变成「基值永远锁死在 30」，
        #   而**基值本身才是那个需要被守的东西**（它决定「判不出来时等多久」）。
        #   按本意重写，并**加一条**比原来更强的守卫：
        #     ① 「判不出来 → 给基值」这件事本身（跟着基线走，不是钉死数字）
        #     ② 基值不得低于**实测**证明需要的下限（新增）
        #   ② 是原守卫没有的：原来只说「是 30」，没说「30 够不够」。
        #   36 次真实调用实测最慢成功 72s，基值 30 会把那些判死。
        base = LLMClient.TIMEOUT_BASE
        for bad in ("不是数字", None, 0, -5):
            assert LLMClient._timeout_for(bad) == base, \
                "判不出生成量时应给基值 %s，实际 %r" % (base, LLMClient._timeout_for(bad))

    def test_基值不得低于实测需要(self):
        """**新增守卫**：基值不是「越大越好」，但也不能小到砍掉能成功的任务。

        下限 90 的依据（2026-10-03 实测，36 次真实调用 MiniMax-M3）：
        成功调用的耗时最慢 **72 秒**，且 58% ≥ 30 秒。
        基值低于 90 就一定会砍掉实测已证明「能跑完」的任务 ——
        那不是保守，是把功能判死。真正的上限由 `TIMEOUT_CEILING` 管。
        """
        assert LLMClient.TIMEOUT_BASE >= 90, \
            ("基值只有 %s 秒，而实测最慢成功调用是 72 秒 "
             "（58%% 的成功调用 ≥30s）⇒ 这个基值会把它们判死"
             % LLMClient.TIMEOUT_BASE)

    def test_两个客户端的基值不许再分叉(self):
        """**新增守卫**：`LLMClient` 与 `AnthropicClient` 曾经是 30 vs 60。

        工作流的 prompt 步骤经 `get_default_client()` 走，**provider 换一下
        就落到另一个类**。基值不一致 = 用户一换设置就踩同一个坑，
        而没人说得清哪个才是对的。
        """
        from skills.router import AnthropicClient
        assert AnthropicClient.TIMEOUT_BASE == LLMClient.TIMEOUT_BASE, (
            "两个客户端的基值又分叉了：LLMClient=%s AnthropicClient=%s"
            % (LLMClient.TIMEOUT_BASE, AnthropicClient.TIMEOUT_BASE))

    def test_非法max_tokens在发请求前就炸_而不是发出去(self):
        """既有行为，如实钉住：构造 payload 时就拒绝。

        顺带说明为什么上一条不能走 `chat_full` —— 它到不了超时那步。
        真要改成「容忍脏配置」是另一件事（调用方该负责），这里不擅自改。
        """
        with patch("urllib.request.urlopen") as mu:
            with pytest.raises(ValueError):
                self._client().chat_full("s", "u", max_tokens="不是数字")
        assert mu.call_count == 0, "**请求已经发出去了**才抛 —— 那才是真问题"

    def test_chat_py的duck_typing找得到这个方法(self):
        """钉住「为什么以前是坏的」这件事本身。

        `chat.py` 用 `getattr(type(client), "_timeout_for", None)` +
        `callable(...)` 判断，缺了方法它**不报错**，只是什么都不做 ——
        所以「没有异常」不等于「生效了」。
        """
        tof = getattr(LLMClient, "_timeout_for", None)
        assert callable(tof), \
            "chat.py 靠 duck-typing 找它，找不到就静默跳过（这正是原缺陷）"
        # ⚠ 原来这里跟着写死 `== 30`。基值从 30 提到 120（实测：能成功的
        #   调用最慢 72 秒，30 会把它们判死）之后照抄字面量毫无意义。
        #   本意是「**找得到**」+「判不出生成量时给基值」，两样都跟基线走。
        assert tof(0) == LLMClient.TIMEOUT_BASE
        assert tof(2000) > LLMClient.TIMEOUT_BASE, \
            "给了生成量却没缩放 —— duck-typing 找到了方法但没真正用上"
