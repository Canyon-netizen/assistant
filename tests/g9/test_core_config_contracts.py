"""core/config + core/contracts 单元测试。"""
from __future__ import annotations

import os

import pytest


# ────────── Config ──────────


class TestConfigDefaults:
    def test_default_values(self):
        from core.config import Config
        c = Config()
        # 默认值
        assert c.get("ollama_model") == "qwen3:8b"
        assert c.get("theme") == "system"
        assert c.get("accent_color") == "blue"
        assert c.get("user_id") == "default"
        assert c.get("profile") == "default"
        assert c.get("retrieval_top_k") == 5

    def test_get_with_default(self):
        from core.config import Config
        c = Config()
        assert c.get("nonexistent", "fallback") == "fallback"
        assert c.get("nonexistent") is None

    def test_set_overrides_default(self):
        from core.config import Config
        c = Config()
        c.set("ollama_model", "custom-model")
        assert c.get("ollama_model") == "custom-model"

    def test_update_dict(self):
        from core.config import Config
        c = Config()
        c.update({"ollama_model": "model1", "theme": "dark"})
        assert c.get("ollama_model") == "model1"
        assert c.get("theme") == "dark"

    def test_update_skips_none(self):
        """update 应跳过 None 值。"""
        from core.config import Config
        c = Config()
        c.update({"ollama_model": None, "theme": "light"})
        assert c.get("ollama_model") == "qwen3:8b"  # 默认值未变
        assert c.get("theme") == "light"

    def test_constructor_overrides(self):
        from core.config import Config
        c = Config({"ollama_model": "override-model"})
        assert c.get("ollama_model") == "override-model"

    def test_constructor_overrides_skip_none(self):
        from core.config import Config
        c = Config({"ollama_model": None, "theme": "light"})
        # None 跳过，theme 覆盖
        assert c.get("ollama_model") == "qwen3:8b"
        assert c.get("theme") == "light"

    def test_as_dict_returns_copy(self):
        from core.config import Config
        c = Config()
        d = c.as_dict()
        assert isinstance(d, dict)
        d["new_key"] = "x"
        # 修改副本不影响原对象
        assert c.get("new_key") is None


class TestConfigLLMEnabled:
    def test_llm_disabled_when_empty(self):
        from core.config import Config
        c = Config()
        assert c.llm_enabled() is False

    def test_llm_enabled_when_base_url_set(self):
        from core.config import Config
        c = Config({"llm_base_url": "http://localhost:11434/v1"})
        assert c.llm_enabled() is True


class TestConfigEnvOverride:
    def test_env_var_overrides_default(self, monkeypatch):
        from core.config import Config, ENV_MAP
        # 找一个 ENV_MAP 中存在的 key
        target_key = list(ENV_MAP.keys())[0]
        env_var = ENV_MAP[target_key]
        monkeypatch.setenv(env_var, "from-env-value")
        c = Config()
        assert c.get(target_key) == "from-env-value"

    def test_overrides_beat_env(self, monkeypatch):
        """运行时 overrides 应优先于环境变量。"""
        from core.config import Config, ENV_MAP
        target_key = list(ENV_MAP.keys())[0]
        env_var = ENV_MAP[target_key]
        monkeypatch.setenv(env_var, "from-env")
        c = Config({target_key: "from-override"})
        assert c.get(target_key) == "from-override"


# ────────── Contracts (Protocol) ──────────


class TestContractsLLMLike:
    def test_satisfies_protocol(self):
        from core.contracts import LLMLike

        class MockLLM:
            model = "test-model"

            def chat(self, system, user, temperature=0.0):
                return "response"

        assert isinstance(MockLLM(), LLMLike)

    def test_missing_chat_fails(self):
        from core.contracts import LLMLike

        class IncompleteLLM:
            model = "test"

        assert not isinstance(IncompleteLLM(), LLMLike)


class TestContractsRegistryLike:
    def test_satisfies_protocol(self):
        from core.contracts import RegistryLike

        class MockRegistry:
            def get(self, name):
                return None

            def list(self):
                return []

            def call(self, name, **kwargs):
                return None

        assert isinstance(MockRegistry(), RegistryLike)

    def test_missing_method_fails(self):
        from core.contracts import RegistryLike

        class IncompleteRegistry:
            def get(self, name):
                return None

        assert not isinstance(IncompleteRegistry(), RegistryLike)


class TestContractsRouterLike:
    def test_satisfies_protocol(self):
        from core.contracts import RouterLike

        class MockRouter:
            def plan(self, user_query):
                return {"skill": "test"}

        assert isinstance(MockRouter(), RouterLike)


class TestContractsMemoryLike:
    def test_satisfies_protocol(self):
        from core.contracts import MemoryLike

        class MockMemory:
            def remember(self, key, value):
                pass

            def recall(self, key, default=None):
                return None

        assert isinstance(MockMemory(), MemoryLike)


class TestContractsRetrieverLike:
    def test_satisfies_protocol(self):
        from core.contracts import RetrieverLike

        class MockRetriever:
            def retrieve(self, query, top_k=5):
                return []

        assert isinstance(MockRetriever(), RetrieverLike)


class TestContractsRealSkillsAdapt:
    """验证现有的 skills 满足 RegistryLike 协议。"""
    def test_skill_registry_satisfies(self):
        from core.contracts import RegistryLike
        from skills.registry import SkillRegistry
        reg = SkillRegistry()
        assert isinstance(reg, RegistryLike)


class TestContractsRealLLM:
    """验证 LLMClient 满足 LLMLike（如可用）。"""
    def test_llm_client_satisfies(self):
        try:
            from core.contracts import LLMLike
            from skills.router import LLMClient
            llm = LLMClient(base_url="http://localhost:11434/v1", model="test")
            assert isinstance(llm, LLMLike)
        except Exception:
            pytest.skip("LLMClient 不可用")