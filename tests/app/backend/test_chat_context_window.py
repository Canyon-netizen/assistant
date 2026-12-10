"""/api/chat/context 的上下文上限取值逻辑（A-038 补强）。

覆盖：
- 服务商返回的多种字段名都能认（`context_length` / `max_input_tokens` / vLLM 的
  `max_model_len` / ollama 那种带架构前缀的 `qwen3.context_length`）
- 认不出的值（"N/A"、0、超范围）不当成上限，宁可返回 None
- 只认**当前模型**那条记录，不会拿别的模型的长度来报
- 探测失败（连接拒绝 / 401 / 返回不是 JSON）静默降级，绝不抛异常
- 取值来源（provider / config / default）与人话 note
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

from app.backend import chat as chat_mod  # noqa: E402


class _FakeResponse:
    def __init__(self, payload, status: int = 200):
        self._raw = json.dumps(payload).encode("utf-8")
        self.status = status

    def read(self, *_args):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


def _http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("http://x", code, "err", HTTPMessage(), None)


class _LLM:
    """最小 config.llm 替身。"""

    def __init__(self, provider="openai", base="https://api.example.com/v1",
                 key="sk-x", model="some-model"):
        self.provider = provider
        self.llm_base_url = base
        self.llm_api_key = key
        self.llm_model = model
        self.ollama_model = "qwen3:8b"
        self.context_window = 32768


@pytest.fixture(autouse=True)
def _clear_probe_cache():
    chat_mod._CONTEXT_PROBE_CACHE.clear()
    yield
    chat_mod._CONTEXT_PROBE_CACHE.clear()


# ── 字段名兼容 ──


@pytest.mark.parametrize("payload,expected", [
    ({"id": "m", "context_length": 131072}, 131072),
    ({"id": "m", "max_context_tokens": 1000000}, 1000000),
    ({"id": "m", "max_input_tokens": 200000}, 200000),
    ({"id": "m", "max_model_len": 8192}, 8192),            # vLLM
    ({"id": "m", "context_window": 32768}, 32768),
    ({"id": "m", "context_length": "200k"}, 204800),        # 字符串 + 单位
    ({"id": "m", "capabilities": {"context_length": 65536}}, 65536),   # 嵌一层
])
def test_find_context_length_field_variants(payload, expected):
    assert chat_mod._find_context_length(payload) == expected


@pytest.mark.parametrize("payload", [
    {"id": "m"},                        # OpenAI 兼容最常见：只有 id
    {"id": "m", "context_length": "N/A"},
    {"id": "m", "context_length": 0},
    {"id": "m", "max_input_tokens": 999_999_999},   # 超出可信范围
])
def test_find_context_length_rejects_nonsense(payload):
    assert chat_mod._find_context_length(payload) is None


def test_ollama_model_info_prefixed_key():
    """ollama 的 model_info 键名带架构前缀，只能按叶子名匹配。"""
    data = {"model_info": {"general.architecture": "qwen3", "qwen3.context_length": 40960}}
    assert chat_mod._find_context_length(data) == 40960


# ── 只认当前模型那条 ──


def test_pick_model_entry_matches_id_and_prefixed():
    models = [{"id": "other"}, {"id": "MiniMax-M3", "context_length": 1000000}]
    assert chat_mod._pick_model_entry(models, "MiniMax-M3") == models[1]
    assert chat_mod._pick_model_entry([{"id": "models/gpt-4o"}], "gpt-4o") is not None


def test_pick_model_entry_missing_model_returns_none():
    """列出来的模型里没有当前模型 → 不拿别人的长度来顶替。"""
    assert chat_mod._pick_model_entry([{"id": "other", "context_length": 999999}], "want") is None


# ── 探测：成功 / 失败 / 缓存 ──


def test_probe_openai_compatible_hits_models_endpoint():
    called = {}

    def fake_urlopen(req, timeout=None):
        called["url"] = req.full_url
        return _FakeResponse({"data": [{"id": "some-model", "max_input_tokens": 200000}]})

    with patch.object(chat_mod.urllib.request, "urlopen", fake_urlopen):
        got = asyncio.run(chat_mod.probe_provider_context_window(_LLM()))

    assert got == 200000
    assert called["url"] == "https://api.example.com/v1/models"


def test_probe_retries_with_v1_suffix_on_404():
    urls = []

    def fake_urlopen(req, timeout=None):
        urls.append(req.full_url)
        if req.full_url == "https://api.example.com/models":
            raise _http_error(404)
        return _FakeResponse({"data": [{"id": "m", "context_length": 65536}]})

    llm = _LLM(base="https://api.example.com", model="m")
    with patch.object(chat_mod.urllib.request, "urlopen", fake_urlopen):
        got = asyncio.run(chat_mod.probe_provider_context_window(llm))

    assert got == 65536
    assert urls == ["https://api.example.com/models", "https://api.example.com/v1/models"]


def test_probe_ollama_uses_api_show():
    called = {}

    def fake_urlopen(req, timeout=None):
        called["url"] = req.full_url
        called["method"] = req.get_method()
        return _FakeResponse({"model_info": {"qwen3.context_length": 40960}})

    llm = _LLM(provider="ollama", base="", key="")
    with patch.object(chat_mod.urllib.request, "urlopen", fake_urlopen):
        got = asyncio.run(chat_mod.probe_provider_context_window(llm))

    assert got == 40960
    assert called["url"] == "http://localhost:11434/api/show"
    assert called["method"] == "POST"


@pytest.mark.parametrize("boom", [
    urllib.error.URLError("connection refused"),
    _http_error(401),
    json.JSONDecodeError("bad", "<html>", 0),
    RuntimeError("boom"),
], ids=[
    # 必须显式给 id：pytest 默认要为每个参数生成 test id，而
    # urllib.error.HTTPError 把属性访问委托到 self['file']，
    # 未设置时 pytest 一 introspect 就炸 `KeyError: 'file'`，
    # 整个模块直接收集失败（跟被测代码无关）。
    "urlerror", "httperror401", "jsondecodeerror", "runtimeerror",
])
def test_probe_failure_is_silent(boom):
    """探测失败只返回 None —— 不能让 /api/chat/context 跟着炸。"""

    def fake_urlopen(req, timeout=None):
        raise boom

    with patch.object(chat_mod.urllib.request, "urlopen", fake_urlopen):
        assert asyncio.run(chat_mod.probe_provider_context_window(_LLM())) is None


def test_probe_skips_when_config_incomplete():
    """没填模型/Key 就不去打扰服务商（必然失败的那种请求）。"""
    assert asyncio.run(chat_mod.probe_provider_context_window(_LLM(model=""))) is None
    assert asyncio.run(chat_mod.probe_provider_context_window(_LLM(key=""))) is None


def test_probe_result_is_cached():
    calls = []

    def fake_urlopen(req, timeout=None):
        calls.append(req.full_url)
        return _FakeResponse({"data": [{"id": "m", "context_length": 65536}]})

    llm = _LLM(model="m")
    with patch.object(chat_mod.urllib.request, "urlopen", fake_urlopen):
        first = asyncio.run(chat_mod.probe_provider_context_window(llm))
        second = asyncio.run(chat_mod.probe_provider_context_window(llm))

    assert first == second == 65536
    assert len(calls) == 1, "第二次应命中缓存，不该再打服务商"


def test_probe_failure_is_negative_cached_short():
    calls = []

    def fake_urlopen(req, timeout=None):
        calls.append(req.full_url)
        raise urllib.error.URLError("down")

    llm = _LLM()
    with patch.object(chat_mod.urllib.request, "urlopen", fake_urlopen):
        asyncio.run(chat_mod.probe_provider_context_window(llm))
        asyncio.run(chat_mod.probe_provider_context_window(llm))

    assert len(calls) == 1, "失败也要缓存，否则每次开面板都重试一遍"


# ── 来源判定 ──


def test_source_provider_wins():
    out = chat_mod.resolve_context_limit(200000, 32768, True, "MiniMax-M3")
    assert out["max_tokens"] == 200000
    assert out["max_tokens_source"] == "provider"
    assert "探测" in out["max_tokens_note"]


def test_source_config_when_user_set():
    out = chat_mod.resolve_context_limit(None, 200000, True)
    assert out["max_tokens"] == 200000
    assert out["max_tokens_source"] == "config"
    assert "context_window" in out["max_tokens_note"]


def test_source_default_when_untouched():
    """值等于出厂默认、且用户从没设过 → 报 default，并提醒可能偏小。"""
    out = chat_mod.resolve_context_limit(None, 32768, False)
    assert out["max_tokens"] == 32768
    assert out["max_tokens_source"] == "default"
    assert "可能小于模型真实上限" in out["max_tokens_note"]


def test_source_default_when_config_broken():
    out = chat_mod.resolve_context_limit(None, 0, False)
    assert out["max_tokens"] == 32768
    assert out["max_tokens_source"] == "default"


# ── 端点层：字段一个都不能少，探测失败也不能报错 ──


@pytest.fixture
def context_client():
    """带一个假会话的测试客户端（不打真实会话存储）。"""
    from fastapi.testclient import TestClient

    from app.backend.server import create_app

    store = type("S", (), {
        "load": staticmethod(lambda sid: {"id": sid, "messages": [
            {"role": "user", "content": "hello"},
            {"role": "assistant", "content": "world"},
        ]}),
    })()
    with patch.object(chat_mod, "get_store", lambda: store):
        yield TestClient(create_app())


def test_endpoint_reports_provider_value(context_client):
    with patch.object(chat_mod, "probe_provider_context_window",
                      _async_returning(200000)):
        data = context_client.get("/api/chat/context?session_id=s1").json()

    assert data["status"] == "ok"
    assert data["max_tokens"] == 200000
    assert data["max_tokens_source"] == "provider"
    assert data["max_tokens_note"]
    # 老字段一个都不能少（前端在用）
    for key in ("token_count", "message_count", "percent"):
        assert key in data, f"不能删字段 {key}"
    assert data["message_count"] == 2
    assert data["percent"] == round(data["token_count"] / 200000 * 100, 1)


def test_endpoint_survives_probe_exception(context_client):
    """探测彻底炸掉也必须正常返回，只是来源退回设置/默认值。"""

    async def boom(_llm):
        raise RuntimeError("probe exploded")

    with patch.object(chat_mod, "probe_provider_context_window", boom):
        resp = context_client.get("/api/chat/context?session_id=s1")

    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert data["max_tokens_source"] in ("config", "default")
    assert data["max_tokens"] > 0


def test_endpoint_rejects_unknown_session(context_client):
    assert context_client.get("/api/chat/context").json()["status"] == "error"


def _async_returning(value):
    async def _probe(_llm):
        return value
    return _probe


# ── 「用户设过」与「出厂默认」的区分 ──


@pytest.fixture
def temp_config_path(tmp_path, monkeypatch):
    """使用临时配置文件，并还原调用方共享的配置对象和字段标记。"""
    from app.backend import config as cfg_mod

    path = tmp_path / "config.json"
    monkeypatch.setattr(cfg_mod, "CONFIG_PATH", path)
    monkeypatch.setattr(cfg_mod, "config", cfg_mod.default_config())
    monkeypatch.setattr(cfg_mod, "_loaded_llm_keys", frozenset())
    return path


def _reload(path, **llm):
    from app.backend import config as cfg_mod

    path.write_text(json.dumps({"llm": llm}), encoding="utf-8")
    cfg_mod.config = cfg_mod.load_config()   # 模块级单例就是这么接返回值的
    return cfg_mod


def test_value_equal_to_factory_default_is_not_user_set(temp_config_path):
    """32768 就是出厂默认值 —— 用户没动过，不能说成「取自你设置的」。"""
    cfg_mod = _reload(temp_config_path, context_window=32768)
    assert "context_window" not in cfg_mod.loaded_llm_keys()


def test_changed_context_window_counts_as_user_set(temp_config_path):
    """回归：早期版本用 hasattr(LLMSettings, k) 判 pydantic 字段，恒为 False，
    于是用户明明在面板里设了 200000，来源却永远报 default。"""
    cfg_mod = _reload(temp_config_path, context_window=200000)
    assert "context_window" in cfg_mod.loaded_llm_keys()


def test_saving_another_field_does_not_mark_context_window(temp_config_path):
    """save_config 写的是整份模型；不能因此把所有键都算成「用户设过」。"""
    cfg_mod = _reload(temp_config_path, context_window=32768)
    cfg_mod.config.llm.temperature = 0.5
    cfg_mod.save_config()

    assert "context_window" not in cfg_mod.loaded_llm_keys()
    assert "temperature" in cfg_mod.loaded_llm_keys()


def test_edit_then_save_marks_it_without_restart(temp_config_path):
    """面板里改完就保存 → 同一次运行里就该报 config，不必重启 app。"""
    cfg_mod = _reload(temp_config_path, context_window=32768)
    cfg_mod.config.llm.context_window = 262144
    cfg_mod.save_config()
    assert "context_window" in cfg_mod.loaded_llm_keys()


def test_reset_clears_explicit_marks(temp_config_path):
    cfg_mod = _reload(temp_config_path, context_window=200000)
    assert "context_window" in cfg_mod.loaded_llm_keys()

    cfg_mod.reset_to_defaults()
    assert cfg_mod.loaded_llm_keys() == frozenset()
    assert cfg_mod.config.llm.context_window == cfg_mod.DEFAULT_CONTEXT_WINDOW
