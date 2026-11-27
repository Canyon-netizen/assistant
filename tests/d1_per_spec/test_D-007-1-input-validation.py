"""D-007-1-input-validation 测试用例。

测试目标：验证用户输入校验逻辑（chat query / API 参数 / profile 名称）

依赖：
- app.backend.profile.validate_profile_name
- app.backend.chat.retrieve_sources (基本空检查)
- core.contracts (Protocol 定义)
"""
from __future__ import annotations

import pytest

# ⚠ **直接导入**：import 失败要**响**（收集期报错），⛔ 不能静默 skip
# ⇒ 否则「模块改名 / 依赖缺失」会让整个文件**绿着但一条没跑**
# （本仓 `agents/tests/`、`tests/d5_per_spec/` 都是直接导入 —— 照它）
from app.backend.chat import retrieve_sources
from app.backend.profile import validate_profile_name
from core.contracts import LLMLike, RouterLike

_HAS_PROFILE = True  # 保留标记：各用例里的 skip 分支读起来统一
_HAS_CHAT = True
_HAS_CONTRACTS = True


class TestInputValidationProfile:
    """Profile 名称输入验证测试。"""

    @pytest.mark.skipif(not _HAS_PROFILE, reason="profile module not available")
    def test_input_validates_non_empty(self):
        """验证非空名称通过验证。"""
        # 合法名称应该通过
        ok, msg = validate_profile_name("my_profile")
        assert ok is True, f"Expected valid name to pass: {msg}"

    @pytest.mark.skipif(not _HAS_PROFILE, reason="profile module not available")
    def test_input_rejects_empty_string(self):
        """验证空字符串被拒绝。"""
        ok, msg = validate_profile_name("")
        assert ok is False, "Empty name should be rejected"
        assert len(msg) > 0, "Should provide error message"

    @pytest.mark.skipif(not _HAS_PROFILE, reason="profile module not available")
    def test_input_rejects_oversized(self):
        """验证超长名称被拒绝或截断（> 64 字符）。"""
        long_name = "a" * 100
        ok, msg = validate_profile_name(long_name)
        # 应该拒绝或截断
        assert ok is False or len(msg) > 0, "Oversized name should be rejected"

    @pytest.mark.skipif(not _HAS_PROFILE, reason="profile module not available")
    def test_input_sanitizes_control_characters(self):
        """验证控制字符被拒绝。"""
        # 包含 null byte 或其他控制字符
        invalid_names = [
            "profile\x00name",  # null byte
            "profile\x01name",  # control char
            "profile\nname",    # newline
            "profile\rname",    # carriage return
        ]
        for name in invalid_names:
            ok, msg = validate_profile_name(name)
            assert ok is False, f"Control character in '{repr(name)}' should be rejected"


class TestInputValidationChat:
    """Chat 输入验证测试。"""

    @pytest.mark.skipif(not _HAS_CHAT, reason="chat module not available")
    def test_input_validates_non_empty(self):
        """验证非空查询通过验证。"""
        # 有效的非空查询应该返回空列表（而非抛异常）
        result = retrieve_sources("machine learning")
        assert isinstance(result, list), "Should return list for valid query"

    @pytest.mark.skipif(not _HAS_CHAT, reason="chat module not available")
    def test_input_rejects_empty_query(self):
        """验证空查询返回空列表（优雅降级）。"""
        result = retrieve_sources("")
        assert result == [], "Empty query should return empty list"

    @pytest.mark.skipif(not _HAS_CHAT, reason="chat module not available")
    def test_input_rejects_none_query(self):
        """验证 None 查询返回空列表（优雅降级）。"""
        result = retrieve_sources(None)  # type: ignore
        assert result == [], "None query should return empty list"

    @pytest.mark.skipif(not _HAS_CHAT, reason="chat module not available")
    def test_input_sanitizes_control_characters(self):
        """验证控制字符被处理（不抛异常）。"""
        # 包含控制字符的查询应该被处理（sanitize）
        result = retrieve_sources("test\x00query")
        assert isinstance(result, list), "Should handle control characters gracefully"


class TestInputValidationContracts:
    """core.contracts 协议验证测试。"""

    @pytest.mark.skipif(not _HAS_CONTRACTS, reason="contracts module not available")
    def test_contracts_exist(self):
        """验证 contracts 模块存在所需协议。"""
        assert LLMLike is not None
        assert RouterLike is not None

    @pytest.mark.skipif(not _HAS_CONTRACTS, reason="contracts module not available")
    def test_llm_like_protocol(self):
        """验证 LLMLike 协议可实例化为运行时检查。"""
        # 创建符合协议的非 Protocol 实例
        class FakeLLM:
            model = "test-model"
            def chat(self, system, user, temperature=0.0):
                return "response"

        # 运行时检查
        assert isinstance(FakeLLM(), LLMLike), "FakeLLM should satisfy LLMLike protocol"


class TestInputValidationPlaceholder:
    """占位测试：当真正的输入验证实现后，这些测试应被替换。"""

    def test_validate_query_interface_exists(self):
        """占位：validate_query 接口应在某处实现。"""
        # 期望接口：
        # def validate_query(query: str) -> tuple[bool, str]:
        #     """验证用户查询，返回 (is_valid, error_message)"""
        pytest.skip("validate_query 接口待实现")

    def test_sanitize_input_interface_exists(self):
        """占位：sanitize 输入接口应在某处实现。"""
        # 期望接口：
        # def sanitize_input(text: str) -> str:
        #     """清理输入中的恶意字符"""
        pytest.skip("sanitize_input 接口待实现")

    def test_length_limit_interface_exists(self):
        """占位：length_limit 接口应在某处实现。"""
        # 期望接口：
        # MAX_QUERY_LENGTH = 2000
        # def enforce_length_limit(text: str) -> str:
        #     """截断或拒绝超长输入"""
        pytest.skip("length_limit 接口待实现")
