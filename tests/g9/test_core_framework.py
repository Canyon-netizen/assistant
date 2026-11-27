"""tests/g9/test_core_framework.py — G9 框架骨架测试。

测试覆盖：
1. 生命周期管理
2. 健康检查
3. 配置管理
4. 诊断信息收集
"""
import pytest
import tempfile
import sys
from pathlib import Path
from unittest.mock import patch, MagicMock

# 添加项目根到路径
# ⚠ 原先是 parents[3] —— 本文件在 tests/g9/ 下（[0]=g9 [1]=tests [2]=根），
# 那个索引指向仓库根的**上一级**。同 tests/g8/test_onboarding_enhanced.py，
# 一起被 tests/repo_hygiene/test_syspath_insert_depth.py 新增的
# 「先赋值再 insert」那一遍扫出来（原先那条规则只认写在 insert 实参里的写法）。
PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))


class TestLifecycle:
    """测试生命周期管理。"""

    def test_register_startup_hook(self):
        """测试注册启动钩子。"""
        from core import lifecycle

        called = []

        def hook():
            called.append(1)

        lifecycle.register_startup_hook(hook)
        lifecycle.run_startup_hooks()

        assert len(called) == 1

    def test_register_shutdown_hook(self):
        """测试注册关闭钩子。"""
        from core import lifecycle

        called = []

        def hook():
            called.append(1)

        lifecycle.register_shutdown_hook(hook)
        lifecycle.run_shutdown_hooks()

        assert len(called) == 1

    def test_lifecycle_manager(self):
        """测试生命周期管理器上下文管理器。"""
        from core.lifecycle import LifecycleManager, register_startup_hook, register_shutdown_hook

        startup_called = []
        shutdown_called = []

        register_startup_hook(lambda: startup_called.append(1))
        register_shutdown_hook(lambda: shutdown_called.append(1))

        with LifecycleManager():
            pass

        assert len(startup_called) == 1
        assert len(shutdown_called) == 1

    def test_is_running(self):
        """测试运行状态检查。"""
        from core.lifecycle import is_running, run_startup_hooks

        run_startup_hooks()
        assert is_running() is True


class TestHealthChecker:
    """测试健康检查。"""

    def test_health_checker_register(self):
        """测试注册健康检查。"""
        from core.health import HealthChecker

        checker = HealthChecker()

        def my_check():
            return True

        checker.register("test", my_check)
        result = checker.check("test")
        assert result.status == "healthy"

    def test_health_checker_aggregate(self):
        """测试聚合健康状态。"""
        from core.health import HealthChecker, HealthStatus

        checker = HealthChecker()
        checker.register("ok", lambda: True)
        # 两个都是 healthy 应该返回 healthy
        checker.register("also_ok", lambda: True)

        status = checker.get_aggregate_status()
        assert status == HealthStatus.HEALTHY

    def test_get_health_summary(self):
        """测试获取健康摘要。"""
        from core.health import get_health_summary

        summary = get_health_summary()
        assert "status" in summary
        assert "components" in summary
        assert "timestamp" in summary


class TestConfig:
    """测试配置管理。"""

    def test_config_defaults(self):
        """测试默认配置。"""
        from core.config import Config

        cfg = Config()
        assert cfg.get("llm_base_url") == ""
        assert cfg.get("embed_model") == "bge-m3"

    def test_config_env_override(self):
        """测试环境变量覆盖。"""
        with patch.dict("os.environ", {"LLM_BASE_URL": "http://test:8080"}):
            from core.config import Config
            cfg = Config()
            assert cfg.get("llm_base_url") == "http://test:8080"

    def test_config_runtime_override(self):
        """测试运行时覆盖。"""
        from core.config import Config

        cfg = Config(overrides={"llm_base_url": "http://runtime:8080"})
        assert cfg.get("llm_base_url") == "http://runtime:8080"

    def test_config_llm_enabled(self):
        """测试 LLM 启用检测。"""
        from core.config import Config

        cfg = Config()
        assert cfg.llm_enabled() is False

        cfg.set("llm_base_url", "http://localhost:11434")
        assert cfg.llm_enabled() is True


class TestDiagnostics:
    """测试诊断信息。"""

    def test_get_system_info(self):
        """测试系统信息收集。"""
        from core.diagnostics import get_system_info

        info = get_system_info()
        assert "os" in info
        assert "python_version" in info

    def test_get_dependencies(self):
        """测试依赖版本收集。"""
        from core.diagnostics import get_dependencies

        deps = get_dependencies()
        assert "python_version" not in deps  # 这是系统信息
        assert "sqlite3" in deps

    def test_collect_diagnostics(self):
        """测试完整诊断信息收集。"""
        from core.diagnostics import collect_diagnostics

        data = collect_diagnostics()
        assert "system" in data
        assert "dependencies" in data
        assert "collected_at" in data

    def test_format_diagnostics(self):
        """测试诊断信息格式化。"""
        from core.diagnostics import collect_diagnostics, format_diagnostics_for_display

        data = collect_diagnostics()
        formatted = format_diagnostics_for_display(data)
        assert "系统环境" in formatted
        assert "OS:" in formatted


class TestAppContext:
    """测试 AppContext。"""

    def test_build_context(self):
        """测试构建上下文。"""
        from core import build_context

        ctx = build_context()
        assert ctx is not None
        health = ctx.health()
        assert "initialized" in health

    def test_app_context_repr(self):
        """测试上下文字符串表示。"""
        from core.app import AppContext

        ctx = AppContext()
        repr_str = repr(ctx)
        assert "AppContext" in repr_str


class TestCLI:
    """测试 CLI 入口。"""

    def test_cli_no_args(self):
        """测试 CLI 无参数输出帮助。"""
        from core.__main__ import main
        import io
        import sys

        old_argv = sys.argv
        sys.argv = ["core"]

        # 捕获输出
        old_stdout = sys.stdout
        sys.stdout = io.StringIO()

        try:
            result = main()
            output = sys.stdout.getvalue()
            assert "python3 -m core" in output or "用法" in output or "usage" in output.lower()
        finally:
            sys.argv = old_argv
            sys.stdout = old_stdout

    def test_cli_status_command(self):
        """测试 status 命令。"""
        from core.__main__ import main
        import io
        import sys

        old_argv = sys.argv
        sys.argv = ["core", "status"]

        old_stdout = sys.stdout
        sys.stdout = io.StringIO()

        try:
            result = main()
            output = sys.stdout.getvalue()
            assert "系统状态" in output or "status" in output.lower()
        finally:
            sys.argv = old_argv
            sys.stdout = old_stdout


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
