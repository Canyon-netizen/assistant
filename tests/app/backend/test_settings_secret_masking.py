"""设置读路径的 API Key 遮蔽测试。

背景：``export_settings`` 一直有打码逻辑，但两条更常用的读路径
（``GET /api/settings/llm`` 和 ``GET /settings``）此前是**原样返回**
``config.llm.dict()`` / ``_settings_as_flat_dict()``，等于把用户的
API Key 明文交给任何能访问本机端口的进程或网页。

这里锁两件事：
1. 读路径**绝不**返回明文密钥
2. 写入路径把打码占位符 ``***`` 当作「沿用原值」，**不是**「把 Key 改成 ***」
   —— 只加读路径的打码、不补写入路径的保护，会造成更严重的数据丢失：
   用户随手改个温度并保存，Key 就被洗没了。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[3]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from app.backend import config as cfg_mod  # noqa: E402
from app.backend.config import (  # noqa: E402
    MASKED_SECRET,
    is_masked,
    mask_secrets,
)


_REAL_KEY = "sk-cp-THIS-IS-A-FAKE-KEY-FOR-TESTS-ONLY"


# ────────────────────────── 纯函数 ──────────────────────────


class TestMaskSecrets:
    def test_masks_key(self):
        out = mask_secrets({"llm_api_key": _REAL_KEY, "temperature": 0.7})
        assert out["llm_api_key"] == MASKED_SECRET
        assert "sk-cp-" not in str(out)

    def test_keeps_other_fields(self):
        out = mask_secrets({"llm_api_key": _REAL_KEY, "llm_model": "MiniMax-M3"})
        assert out["llm_model"] == "MiniMax-M3"
        assert out["temperature"] if "temperature" in out else True

    def test_does_not_mutate_input(self):
        """返回新 dict：原对象仍持有真值（内部还要用），但不会外泄。"""
        src = {"llm_api_key": _REAL_KEY}
        out = mask_secrets(src)
        assert src["llm_api_key"] == _REAL_KEY
        assert out is not src

    def test_empty_key_stays_empty(self):
        """没配 Key 时不要凭空造出 ***，否则前端会误判成「已配置」。"""
        assert mask_secrets({"llm_api_key": ""})["llm_api_key"] == ""


class TestIsMasked:
    def test_masked(self):
        assert is_masked(MASKED_SECRET) is True

    def test_real_key_not_masked(self):
        assert is_masked(_REAL_KEY) is False

    def test_empty_not_masked(self):
        """空字符串是「明确清空」，不能被当成「沿用原值」。"""
        assert is_masked("") is False


# ────────────────────────── 写入路径 ──────────────────────────


class TestApplyFlatSettingsKeepsKey:
    """``server._apply_flat_settings`` 是 GET /settings 的对端写入口。"""

    def _patched(self, monkeypatch, stored_key=_REAL_KEY):
        from app.backend import server

        class _Llm:
            llm_api_key = stored_key
            temperature = 0.7

        class _Cfg:
            llm = _Llm()
            general = type("G", (), {"theme": "light"})()

        monkeypatch.setattr(cfg_mod, "config", _Cfg())
        monkeypatch.setattr(cfg_mod, "save_config", lambda candidate=None: True)
        return server

    def test_masked_value_keeps_original(self, monkeypatch):
        server = self._patched(monkeypatch)
        applied = server._apply_flat_settings({"llm_api_key": MASKED_SECRET, "temperature": 0.3})

        assert cfg_mod.config.llm.llm_api_key == _REAL_KEY, "打码值把真 Key 洗掉了"
        assert cfg_mod.config.llm.temperature == 0.3, "同一批里的正常字段应该写进去"
        assert applied == 1, "打码值不该计入 applied"

    def test_explicit_key_overwrites(self, monkeypatch):
        server = self._patched(monkeypatch)
        server._apply_flat_settings({"llm_api_key": "sk-new-value"})

        assert cfg_mod.config.llm.llm_api_key == "sk-new-value"

    def test_explicit_empty_clears(self, monkeypatch):
        """空串是「用户明确要清空」，必须真的清掉。"""
        server = self._patched(monkeypatch)
        server._apply_flat_settings({"llm_api_key": ""})

        assert cfg_mod.config.llm.llm_api_key == ""


# ────────────────────────── 端点级 ──────────────────────────
#
# 纯函数测试锁不住「哪个端点调用了它」——revert 掉 GET 里的 mask_secrets()
# 的话上面全绿。下面这组直接打真实路由，断言**响应体**里没有明文。


@pytest.fixture
def client(monkeypatch):
    from fastapi.testclient import TestClient

    from app.backend.server import create_app

    class _Llm:
        """最小可用的 LLM 设置替身：要能被 `.dict()` 摊平（config.py 走 pydantic 分支）。"""

        llm_api_key = _REAL_KEY
        llm_model = "MiniMax-M3"
        llm_base_url = "https://api.minimaxi.com/anthropic"
        temperature = 0.7
        provider = "anthropic"

        def dict(self):
            return {
                "llm_api_key": self.llm_api_key,
                "llm_model": self.llm_model,
                "llm_base_url": self.llm_base_url,
                "temperature": self.temperature,
                "provider": self.provider,
            }

    class _General:
        theme = "light"

        def dict(self):
            return {"theme": self.theme}

    class _Cfg:
        llm = _Llm()
        general = _General()

    monkeypatch.setattr(cfg_mod, "config", _Cfg())
    monkeypatch.setattr(cfg_mod, "save_config", lambda candidate=None: True)
    return TestClient(create_app())


class TestGetEndpointsMaskKey:
    def test_api_settings_llm(self, client):
        r = client.get("/api/settings/llm")
        assert r.status_code == 200
        assert r.json()["llm_api_key"] == MASKED_SECRET
        assert _REAL_KEY not in r.text

    def test_settings_flat(self, client):
        r = client.get("/settings")
        assert r.status_code == 200
        assert r.json()["settings"]["llm_api_key"] == MASKED_SECRET
        assert _REAL_KEY not in r.text

    def test_both_endpoints_agree(self, client):
        """两个端点看到的 Key 状态必须一致（前端会交叉使用它们）。"""
        a = client.get("/api/settings/llm").json()["llm_api_key"]
        b = client.get("/settings").json()["settings"]["llm_api_key"]
        assert a == b


class TestRoundTripKeepsKey:
    def test_save_settings_with_masked_key_survives(self, client):
        """端到端：拿到 *** → 原样存回 → 真 Key 还在。

        这是最贴近真实使用的一步：前端加载设置后，用户改个别的字段就保存，
        此时 payload 里带着从 GET 拿到的 ***。

        ⚠ payload 里的 Key **显式写死成 MASKED_SECRET**，不从 GET 现取。
          早期版本用 `client.get(...).json()["settings"]` 构造 payload，结果
          GET 一旦坏了（回退成明文），这个用例会拿到真 Key 再存回去，
          断言照样通过 —— 写入侧的保护因此完全没被测到。
        """
        payload = dict(client.get("/settings").json()["settings"])
        payload["llm_api_key"] = MASKED_SECRET      # 强制模拟「前端拿到的是打码值」
        payload["temperature"] = 0.11

        r = client.post("/settings", json=payload)
        assert r.status_code == 200
        assert cfg_mod.config.llm.llm_api_key == _REAL_KEY, "回传 *** 把真 Key 洗掉了"
        assert cfg_mod.config.llm.temperature == 0.11

    def test_put_llm_settings_with_masked_key_survives(self, client):
        """PUT /api/settings/llm 这条路径也要挡住打码值。"""
        r = client.put("/api/settings/llm", json={"llm_api_key": MASKED_SECRET, "temperature": 0.9})
        assert r.status_code == 200
        assert cfg_mod.config.llm.llm_api_key == _REAL_KEY
        assert "llm_api_key" in r.json().get("skipped", [])[0] or r.json().get("skipped")

    def test_put_response_never_echoes_plaintext(self, client):
        """写入后的回显同样不能把刚存进去的真 Key 吐出来。"""
        r = client.put("/api/settings/llm", json={"llm_api_key": _REAL_KEY})
        assert r.status_code == 200
        assert _REAL_KEY not in r.text


class TestInternalGetterKeepsRealKey:
    """同一份数据的两个出口不能混。

    ``_settings_as_flat_dict`` 同时被 LLM 连通性探测当 state_getter 用
    （``register_llm_routes``）和被 HTTP 响应用。打码若做在前者上，
    探测就会拿着 ``***`` 去认证 → 401 → 状态栏永远红叉，
    而实际对话是通的。假警报比不修更糟。
    """

    def test_internal_getter_returns_plaintext(self, client):
        from app.backend import server

        flat = server._settings_as_flat_dict()
        assert flat["llm_api_key"] == _REAL_KEY, "内部 getter 被打码了，探测会 401"

    def test_response_getter_masks(self, client):
        from app.backend import server

        assert server._settings_for_response()["llm_api_key"] == MASKED_SECRET

    def test_llm_routes_getter_is_the_internal_one(self, client, monkeypatch):
        """注册进 llm 路由的必须是明文版。

        打桩 ``check_all`` 抓它**实际收到**的 key —— 不发真实网络请求。
        （早先一版直接打 /api/llm/status 断言"不含认证失败"，那会拿测试假 key
        去连真服务端，401 是必然的，跟被测代码无关。）
        """
        import asyncio

        from app.backend.llm import LLMStatus

        seen = {}

        async def _fake_check_all(**kw):
            seen.update(kw)
            return {"ollama": {}, "openai": {}, "active": None,
                    "model": kw.get("llm_model", ""), "cached": False,
                    "age_seconds": 0, "checked_at": 0, "ttl_seconds": 0}

        monkeypatch.setattr(LLMStatus, "check_all", _fake_check_all)
        r = client.get("/api/llm/status")
        assert r.status_code == 200

        assert seen.get("llm_api_key") == _REAL_KEY, (
            "LLM 探测用上了打码后的 Key —— 状态栏会误报不可用"
        )
        assert seen.get("provider") == "anthropic", "provider 没传下去，探测会走错协议"
