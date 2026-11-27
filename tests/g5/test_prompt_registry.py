"""G5 Prompt 注册表测试（10 用例）。"""
import os
import shutil
import tempfile
import pytest


TEST_DIR = tempfile.mkdtemp()


def setup_module(module):
    """设置测试环境变量。"""
    os.environ["PROMPT_SNAPSHOT_DIR"] = os.path.join(TEST_DIR, "snapshots")


def teardown_module(module):
    """清理测试目录。"""
    shutil.rmtree(TEST_DIR, ignore_errors=True)


class TestPromptRegistry:
    """Prompt 注册表核心测试。"""

    def test_get_prompt_exists(self):
        """获取已注册的 prompt。"""
        from prompts import get_prompt
        p = get_prompt("router.intent_route")
        assert p is not None
        assert p.key == "router.intent_route"

    def test_get_prompt_not_exists(self):
        """获取未注册的 prompt 应抛出 KeyError。"""
        from prompts import get_prompt
        with pytest.raises(KeyError):
            get_prompt("nonexistent.prompt")

    def test_prompt_render(self):
        """渲染 prompt 模板。"""
        from prompts import get_prompt
        p = get_prompt("router.intent_route")
        text = p.render(
            skills_description="arxiv_search: 搜索论文",
            user_query="找一下 BERT 的论文",
        )
        assert "arxiv_search" in text
        assert "BERT" in text

    def test_prompt_version(self):
        """验证版本字段。"""
        from prompts import get_prompt
        p = get_prompt("router.intent_route")
        assert p.version.startswith("v")

    def test_prompt_model_family(self):
        """验证模型族标注。"""
        from prompts import get_prompt
        p = get_prompt("router.intent_route")
        assert p.model_family in {"qwen3", "any"}

    def test_prompt_digest(self):
        """验证 digest 计算。"""
        from prompts import get_prompt
        p = get_prompt("router.intent_route")
        d = p.digest()
        assert isinstance(d, str)
        assert len(d) == 12

    def test_list_all(self):
        """列出所有 prompt。"""
        from prompts import list_all
        keys = list_all()
        assert isinstance(keys, list)
        assert len(keys) > 0
        assert any("router" in k for k in keys)

    def test_prompt_caching(self):
        """验证缓存机制。"""
        from prompts import get_prompt
        p1 = get_prompt("router.intent_route")
        p2 = get_prompt("router.intent_route")
        assert p1 is p2  # 同一实例


class TestSnapshot:
    """快照测试。"""

    def test_snapshot_save_and_get(self):
        """保存和读取快照。"""
        from prompts import snapshot
        snapshot.save_snapshot("test.key", "v1", "abc123def456")
        snap = snapshot.get_snapshot("test.key")
        assert snap is not None
        assert snap["version"] == "v1"
        assert snap["digest"] == "abc123def456"

    def test_snapshot_verify_match(self):
        """验证匹配的快照。"""
        from prompts import snapshot
        snapshot.save_snapshot("test.verify", "v1", "digest123")
        result = snapshot.verify_snapshot("test.verify", "v1", "digest123")
        assert result is True

    def test_snapshot_verify_mismatch(self):
        """验证不匹配的快照。"""
        from prompts import snapshot
        snapshot.save_snapshot("test.mismatch", "v1", "old_digest")
        result = snapshot.verify_snapshot("test.mismatch", "v2", "new_digest")
        assert result is False
