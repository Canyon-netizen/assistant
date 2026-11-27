"""D-070-1-dashboard-ui 测试用例。

测试目标：app/backend/monitoring/monitoring.py 中的 DashboardData 和 DashboardRenderer
- DashboardData: Dashboard 数据结构
- DashboardRenderer: Dashboard 渲染器

依赖：无外部依赖，纯 Python dataclass + json。
"""
from __future__ import annotations

import json
import pytest


# ⚠ **直接导入**：import 失败要**响**（收集期报错），⛔ 不能静默 skip
# ⇒ 否则「模块改名 / 依赖缺失」会让整个文件**绿着但一条没跑**
# （本仓 `agents/tests/`、`tests/d5_per_spec/` 都是直接导入 —— 照它）
from app.backend.monitoring.monitoring import DashboardData, DashboardRenderer

_HAS_MONITORING = True  # 保留标记：各用例里的 skip 分支读起来统一


@pytest.fixture
def dashboard_renderer():
    """创建独立的 DashboardRenderer 实例。"""
    return DashboardRenderer()


class TestDashboardData:
    """DashboardData 测试套件。"""

    def test_dashboard_data_instantiation(self):
        """验证 DashboardData 可以正常实例化。"""
        data = DashboardData(title="My Dashboard")
        assert data.title == "My Dashboard"
        assert data.sections == []
        assert data.last_updated is not None

    def test_dashboard_data_with_sections(self):
        """验证 DashboardData 可以包含 sections。"""
        sections = [
            {"name": "stats", "kind": "stat", "payload": {"value": 42}}
        ]
        data = DashboardData(title="Test", sections=sections)
        assert len(data.sections) == 1
        assert data.sections[0]["name"] == "stats"


class TestDashboardRenderer:
    """DashboardRenderer 测试套件。"""

    def test_renderer_instantiation(self, dashboard_renderer):
        """验证 DashboardRenderer 可以正常实例化。"""
        assert dashboard_renderer._data is not None
        assert dashboard_renderer._data.title == "Assistant Dashboard"

    def test_renderer_add_section(self, dashboard_renderer):
        """验证可以添加 section。"""
        dashboard_renderer.add_section(
            name="CPU Usage",
            kind="stat",
            payload={"value": 45.5, "unit": "%"}
        )

        assert len(dashboard_renderer._data.sections) == 1
        sec = dashboard_renderer._data.sections[0]
        assert sec["name"] == "CPU Usage"
        assert sec["kind"] == "stat"
        assert sec["payload"]["value"] == 45.5

    def test_renderer_add_multiple_sections(self, dashboard_renderer):
        """验证可以添加多个 sections。"""
        dashboard_renderer.add_section("Requests", "stat", {"total": 100})
        dashboard_renderer.add_section("Latency", "graph", {"p50": 150, "p95": 500})
        dashboard_renderer.add_section("Errors", "table", [{"type": "timeout", "count": 5}])

        assert len(dashboard_renderer._data.sections) == 3

    def test_renderer_to_dict(self, dashboard_renderer):
        """验证 to_dict() 返回正确结构。"""
        dashboard_renderer.add_section("Test", "stat", {"value": 42})

        result = dashboard_renderer.to_dict()

        assert "title" in result
        assert "sections" in result
        assert "last_updated" in result
        assert "last_updated_iso" in result
        assert result["title"] == "Assistant Dashboard"

    def test_renderer_to_dict_serializable(self, dashboard_renderer):
        """验证 to_dict() 结果可序列化。"""
        dashboard_renderer.add_section("Stats", "stat", {"count": 10})

        result = dashboard_renderer.to_dict()

        # 验证可以被 JSON 序列化
        json_str = json.dumps(result)
        assert json_str is not None

        # 验证反序列化后数据完整
        parsed = json.loads(json_str)
        assert parsed["title"] == "Assistant Dashboard"
        assert len(parsed["sections"]) == 1

    def test_renderer_to_json(self, dashboard_renderer):
        """验证 to_dict() 返回可转为 JSON 的结构。"""
        dashboard_renderer.add_section("Test", "stat", {"value": 1})

        result = dashboard_renderer.to_dict()

        # 应该能解析为 Python 对象
        json_str = json.dumps(result)
        parsed = json.loads(json_str)
        assert isinstance(parsed, dict)
        assert "title" in parsed
        assert "sections" in parsed

    def test_renderer_to_json_indent(self, dashboard_renderer):
        """验证 to_dict() 返回可序列化的结构（可加 indent）。"""
        dashboard_renderer.add_section("Test", "stat", {"value": 1})

        result = dashboard_renderer.to_dict()

        # 验证可以添加缩进序列化
        json_str = json.dumps(result, indent=2)
        assert "\n" in json_str or "  " in json_str

    def test_renderer_to_html_fragment(self, dashboard_renderer):
        """验证 to_html_fragment() 返回 HTML 片段。"""
        dashboard_renderer.add_section("CPU", "stat", {"value": 50})
        dashboard_renderer.add_section("Memory", "stat", {"value": 2048})

        html = dashboard_renderer.to_html_fragment()

        assert "<h1>" in html
        assert "Assistant Dashboard" in html
        assert "<section>" in html
        assert "<h2>CPU</h2>" in html
        assert "<h2>Memory</h2>" in html

    def test_renderer_empty_dashboard(self, dashboard_renderer):
        """验证空 dashboard 的输出。"""
        result = dashboard_renderer.to_dict()

        assert result["title"] == "Assistant Dashboard"
        assert result["sections"] == []

    def test_renderer_section_kinds(self, dashboard_renderer):
        """验证支持不同类型的 section kind。"""
        kinds = ["stat", "graph", "table"]
        for i, kind in enumerate(kinds):
            dashboard_renderer.add_section(f"Section {i}", kind, {"data": i})

        result = dashboard_renderer.to_dict()
        sections = result["sections"]

        assert len(sections) == 3
        assert sections[0]["kind"] == "stat"
        assert sections[1]["kind"] == "graph"
        assert sections[2]["kind"] == "table"

    def test_renderer_timestamp_updated(self, dashboard_renderer):
        """验证 last_updated 随时间更新。"""
        import time

        renderer1 = DashboardRenderer()
        ts1 = renderer1._data.last_updated

        time.sleep(0.01)

        renderer2 = DashboardRenderer()
        ts2 = renderer2._data.last_updated

        # 新实例应该有更新的时间戳
        assert ts2 >= ts1

    def test_renderer_payload_preserved(self, dashboard_renderer):
        """验证 payload 数据被完整保留。"""
        complex_payload = {
            "metrics": [
                {"name": "cpu", "value": 45.5},
                {"name": "memory", "value": 2048}
            ],
            "metadata": {
                "source": "monitor",
                "interval": "30s"
            }
        }
        dashboard_renderer.add_section("Complex", "graph", complex_payload)

        result = dashboard_renderer.to_dict()
        section = result["sections"][0]

        assert section["payload"]["metrics"][0]["name"] == "cpu"
        assert section["payload"]["metadata"]["source"] == "monitor"
