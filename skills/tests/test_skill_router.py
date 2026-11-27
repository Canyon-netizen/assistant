"""Test skill router registry.

12 用例：
- register/dispatch/list_skills/category_for
- 优雅降级（不存在的 skill）
- 性能测试（1000 次 dispatch）
"""
import pytest
import time


class TestSkillRouter:
    """SkillRouter 测试用例。"""

    def test_register(self):
        """测试注册 skill。"""
        from skills.router_registry import SkillRouterRegistry

        reg = SkillRouterRegistry()

        def dummy_run(x, y):
            return x + y

        reg.register("dummy_add", dummy_run, {"description": "加法"})

        assert "dummy_add" in reg.list_skills()
        assert reg.get_skill("dummy_add") is not None

    def test_register_duplicate(self):
        """测试重复注册覆盖。"""
        from skills.router_registry import SkillRouterRegistry

        reg = SkillRouterRegistry()

        def run_v1():
            return "v1"

        def run_v2():
            return "v2"

        reg.register("test_skill", run_v1)
        reg.register("test_skill", run_v2)

        # 后注册的覆盖
        result = reg.dispatch("test_skill")
        assert result["result"] == "v2"

    def test_dispatch(self):
        """测试调度 skill。"""
        from skills.router_registry import SkillRouterRegistry

        reg = SkillRouterRegistry()

        def multiply(a, b):
            return a * b

        reg.register("multiply", multiply)

        result = reg.dispatch("multiply", {"a": 3, "b": 4})
        assert result["result"] == 12
        assert "error" not in result

    def test_dispatch_no_args(self):
        """测试无参数调度。"""
        from skills.router_registry import SkillRouterRegistry

        reg = SkillRouterRegistry()

        def hello():
            return "hello"

        reg.register("hello", hello)

        result = reg.dispatch("hello")
        assert result["result"] == "hello"

    def test_list_skills(self):
        """测试列出所有 skills。"""
        from skills.router_registry import SkillRouterRegistry

        reg = SkillRouterRegistry()

        reg.register("skill_a", lambda: "a")
        reg.register("skill_b", lambda: "b")
        reg.register("skill_c", lambda: "c")

        skills = reg.list_skills()
        assert len(skills) >= 3
        assert "skill_a" in skills
        assert "skill_b" in skills
        assert "skill_c" in skills

    def test_category_for(self):
        """测试分类查询。"""
        from skills.router_registry import SkillRouterRegistry

        reg = SkillRouterRegistry()

        # 注册一些 skills
        reg.register("pdf_parser", lambda: None)
        reg.register("stock_quote", lambda: None)
        reg.register("web_search", lambda: None)
        reg.register("matrix_calc", lambda: None)

        assert reg.category_for("pdf_parser") == "research"
        assert reg.category_for("stock_quote") == "finance"
        assert reg.category_for("web_search") == "network"
        assert reg.category_for("matrix_calc") == "math"

    def test_category_for_unknown(self):
        """测试未知 skill 的默认分类。"""
        from skills.router_registry import SkillRouterRegistry, DEFAULT_CATEGORY

        reg = SkillRouterRegistry()

        # 未注册的 skill
        assert reg.category_for("unknown_skill_xyz") == DEFAULT_CATEGORY

    def test_graceful_degradation_nonexistent(self):
        """测试优雅降级：skill 不存在。"""
        from skills.router_registry import SkillRouterRegistry

        reg = SkillRouterRegistry()

        result = reg.dispatch("nonexistent_skill_xyz")
        assert "error" in result
        assert "not found" in result["error"].lower()

    def test_graceful_degradation_exception(self):
        """测试优雅降级：skill 抛异常。"""
        from skills.router_registry import SkillRouterRegistry

        reg = SkillRouterRegistry()

        def failing_skill():
            raise ValueError("Intentional error")

        reg.register("failing_skill", failing_skill)

        result = reg.dispatch("failing_skill")
        assert "error" in result
        assert "ValueError" in result["error"]

    def test_get_metadata(self):
        """测试获取元数据。"""
        from skills.router_registry import SkillRouterRegistry

        reg = SkillRouterRegistry()

        metadata = {"inputs": {"x": "int"}, "outputs": {"result": "str"}}
        reg.register("test_meta", lambda: None, metadata)

        meta = reg.get_metadata("test_meta")
        assert "error" not in meta
        assert meta["inputs"] == {"x": "int"}
        assert meta["outputs"] == {"result": "str"}
        assert "category" in meta

    def test_get_metadata_nonexistent(self):
        """测试获取不存在 skill 的元数据。"""
        from skills.router_registry import SkillRouterRegistry

        reg = SkillRouterRegistry()

        meta = reg.get_metadata("nonexistent_skill_xyz")
        assert "error" in meta

    def test_performance_dispatch(self):
        """性能测试：1000 次 dispatch。"""
        from skills.router_registry import SkillRouterRegistry

        reg = SkillRouterRegistry()

        def simple_skill(x):
            return x * 2

        reg.register("perf_skill", simple_skill)

        # 预热
        for _ in range(10):
            reg.dispatch("perf_skill", {"x": 1})

        # 计时
        start = time.perf_counter()
        for _ in range(1000):
            reg.dispatch("perf_skill", {"x": 42})
        elapsed = time.perf_counter() - start

        # 1000 次应该在 1 秒内完成
        assert elapsed < 1.0, f"1000 dispatches took {elapsed:.2f}s"
        # 验证结果正确性
        result = reg.dispatch("perf_skill", {"x": 5})
        assert result["result"] == 10


class TestSkillRouterRegistrySingleton:
    """测试全局单例。"""

    def test_get_router_registry(self):
        """测试获取全局单例。"""
        from skills.router_registry import get_router_registry, init_router_registry

        # 初始化（强制扫描）
        reg = init_router_registry(force=True)

        # 获取单例
        reg2 = get_router_registry()
        assert reg is reg2

    def test_list_by_category(self):
        """测试按分类列出 skills。"""
        from skills.router_registry import SkillRouterRegistry

        reg = SkillRouterRegistry()

        reg.register("pdf_parser", lambda: None)
        reg.register("stock_quote", lambda: None)
        reg.register("web_search", lambda: None)

        research = reg.list_by_category("research")
        finance = reg.list_by_category("finance")
        network = reg.list_by_category("network")

        assert "pdf_parser" in research
        assert "stock_quote" in finance
        assert "web_search" in network


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
