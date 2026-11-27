"""D-010-1-report-generation 测试用例。

测试目标：app/backend/monitor.py 中的报告生成能力
- export_logs_text(): 全部日志导出为文本（A-057）
- overview(): 汇总视图
- health(): 健康视图

⚠ 这些是**本仓自己**的报告生成器（不是 pytest 的 JUnit/XML 报告）。
依赖：模块不存在时跳过。
"""
from __future__ import annotations

import pytest

try:
    from app.backend.monitor import Monitor
    _HAS_MONITOR = True
except ImportError:
    _HAS_MONITOR = False
    Monitor = None  # type: ignore


class TestExportLogsText:
    """export_logs_text()（日志文本导出）测试套件。"""

    @pytest.fixture
    def monitor(self):
        if not _HAS_MONITOR:
            pytest.skip("app.backend.monitor not available")
        mon = Monitor()
        mon.logs.clear()
        return mon

    def test_export_is_markdown_heading(self, monitor):
        """导出以 Markdown 一级标题开头，且含条数。"""
        monitor.log("info", "第一条")
        monitor.log("warn", "第二条")

        out = monitor.export_logs_text()

        assert out.startswith("# "), "export should start with a Markdown heading"
        assert "共 2 条" in out, f"export should state the count, got:\n{out[:200]}"

    def test_export_contains_each_message(self, monitor):
        """每条日志的消息都出现在导出里。"""
        monitor.log("info", "alpha message")
        monitor.log("error", "beta message")

        out = monitor.export_logs_text()

        assert "alpha message" in out
        assert "beta message" in out

    def test_export_includes_level(self, monitor):
        """导出含日志级别。

        ⚠⚠ 2026-10-23 更正：原来断言的是小写 `"error" in out` ⇒ **恒红**。
          而产品**把级别统一大写**（`Monitor.log()` 里 `level = (level or "INFO").upper()`）
          ⇒ 导出行长成 `[2026-10-22 14:39:47] [ERROR] boom`
          ⇒ ⇒ 这条判据不是"产品有缺陷"，是**判据写错了大小写**，
            而它长期红着会让人以为"日志导出丢了级别"——
            **判据说谎比缺陷更贵**（它会把下一双眼睛引到错的地方）。
          ⇒ 现在钉住**实际契约**：`[ERROR]`（带方括号的大写形式）。
        """
        monitor.log("error", "boom")

        out = monitor.export_logs_text()
        assert "[ERROR]" in out
        assert "boom" in out

    def test_export_includes_extra_json(self, monitor):
        """日志的 extra 以 JSON 形式带在行尾。"""
        monitor.log("info", "with extra", user="u1", count=3)

        out = monitor.export_logs_text()
        assert "u1" in out, f"extra should be serialized, got:\n{out}"

    def test_export_empty_is_still_valid(self, monitor):
        """没有日志时导出仍是合法文本（标题 + 0 条）。"""
        out = monitor.export_logs_text()

        assert out.startswith("# ")
        assert "共 0 条" in out

    def test_export_is_line_separated(self, monitor):
        """多条日志 ⇒ 多行输出。"""
        for i in range(5):
            monitor.log("info", f"line {i}")

        out = monitor.export_logs_text()
        assert len(out.splitlines()) >= 6, "one heading + 5 log lines expected"


class TestOverview:
    """overview()（汇总视图）测试套件。"""

    @pytest.fixture
    def monitor(self):
        if not _HAS_MONITOR:
            pytest.skip("app.backend.monitor not available")
        mon = Monitor()
        mon.counters["requests_total"] = 0
        mon.counters["requests_error"] = 0
        mon.counters["llm_calls"] = 0
        mon.counters["llm_errors"] = 0
        mon.counters["skill_calls"] = 0
        mon.llm_elapsed_total = 0.0
        mon.requests.clear()
        mon.errors.clear()
        return mon

    def test_overview_keys(self, monitor):
        """overview() 的键齐全。"""
        out = monitor.overview()

        for key in (
            "uptime_s",
            "requests",
            "llm",
            "skills",
            "llm_calls_total",
            "skill_calls_total",
            "alerts",
            "health",
            "error_groups",
        ):
            assert key in out, f"overview should have '{key}'"

    def test_overview_uptime_non_negative(self, monitor):
        """uptime_s 是非负整数。"""
        out = monitor.overview()
        assert isinstance(out["uptime_s"], int)
        assert out["uptime_s"] >= 0

    def test_overview_counts_requests(self, monitor):
        """记录请求后 total 计数增加。"""
        for i in range(3):
            monitor.record_request("GET", "/api/chat", 200, 10.0)

        out = monitor.overview()
        assert out["requests"]["total"] == 3

    def test_overview_counts_errors(self, monitor):
        """记录错误后 error_groups 增加。"""
        monitor.record_error("E", "m1", context="c")
        monitor.record_error("E2", "m2", context="c")

        out = monitor.overview()
        assert out["error_groups"] == 2

    def test_overview_is_serializable(self, monitor):
        """overview() 的结果可 JSON 序列化。"""
        import json

        monitor.record_request("GET", "/api/chat", 200, 10.0)
        json.dumps(monitor.overview())


class TestHealth:
    """health()（健康视图）测试套件。"""

    @pytest.fixture
    def monitor(self):
        if not _HAS_MONITOR:
            pytest.skip("app.backend.monitor not available")
        mon = Monitor()
        mon.counters["requests_total"] = 0
        mon.counters["requests_error"] = 0
        mon.counters["llm_calls"] = 0
        mon.counters["llm_errors"] = 0
        mon.counters["skill_calls"] = 0
        mon.llm_elapsed_total = 0.0
        mon.requests.clear()
        mon.errors.clear()
        return mon

    def test_health_returns_dict(self, monitor):
        """health() 返回 dict。"""
        out = monitor.health()
        assert isinstance(out, dict)
        assert len(out) > 0, "health should not be empty"

    def test_health_shape(self, monitor):
        """health() 的形状是 {'ok': bool, 'checks': {...}}。

        ⚠ 实现（app/backend/monitor.py:446）返回的是
        `{"ok": all(...), "checks": {...}}` —— **没有 `status` 键**。
        ⇒ 判据钉的是**实现真实的形状**，不是「应该长什么样」。
        """
        out = monitor.health()

        assert "ok" in out, f"health should have 'ok', got keys {list(out)}"
        assert isinstance(out["ok"], bool), "health['ok'] should be a bool"
        assert "checks" in out, f"health should have 'checks', got keys {list(out)}"
        assert isinstance(out["checks"], dict), "health['checks'] should be a dict"

    def test_health_checks_have_ok_field(self, monitor):
        """每个 check 都有 'ok' 布尔字段（聚合 ok 的依据）。"""
        out = monitor.health()

        for name, check in out["checks"].items():
            assert isinstance(check, dict), f"check '{name}' should be a dict"
            assert "ok" in check, f"check '{name}' should have 'ok'"
            assert isinstance(check["ok"], bool), f"check '{name}'['ok'] should be a bool"

    def test_health_ok_aggregates_checks(self, monitor):
        """顶层 ok == 所有 check 的 ok 之与。"""
        out = monitor.health()
        expected = all(c["ok"] for c in out["checks"].values())
        assert out["ok"] is expected

    def test_health_is_serializable(self, monitor):
        """health() 的结果可 JSON 序列化。"""
        import json

        json.dumps(monitor.health())
