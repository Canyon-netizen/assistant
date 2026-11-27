"""D-062-1-grafana-dashboard 测试用例。

测试目标：app/backend/monitoring/monitoring.py 中的 GrafanaDashboard
验证 JSON dashboard 结构符合 Grafana API 规范。

依赖：无外部依赖，纯 Python dataclass + json。
"""
from __future__ import annotations

import json
import pytest


@pytest.fixture
def dashboard():
    """创建 GrafanaDashboard 实例。"""
    from app.backend.monitoring.monitoring import GrafanaDashboard
    return GrafanaDashboard(
        title="Test Dashboard",
        panels=[
            {"id": 1, "title": "Test Panel", "type": "graph"}
        ]
    )


@pytest.fixture
def default_dashboard():
    """创建默认 dashboard。"""
    from app.backend.monitoring.monitoring import build_default_dashboard
    return build_default_dashboard()


class TestGrafanaDashboard:
    """GrafanaDashboard 测试套件。"""

    def test_dashboard_instantiation(self):
        """验证 GrafanaDashboard 可以正常实例化。"""
        from app.backend.monitoring.monitoring import GrafanaDashboard

        dash = GrafanaDashboard(title="My Dashboard", panels=[])
        assert dash.title == "My Dashboard"
        assert dash.panels == []
        assert dash.schema_version == 38
        assert dash.refresh == "30s"

    def test_dashboard_to_dict_structure(self, dashboard):
        """验证 to_dict() 返回正确结构。"""
        result = dashboard.to_dict()

        assert "title" in result
        assert "schemaVersion" in result
        assert "refresh" in result
        assert "panels" in result
        assert result["title"] == "Test Dashboard"
        assert result["schemaVersion"] == 38
        assert result["refresh"] == "30s"

    def test_dashboard_to_json_valid(self, dashboard):
        """验证 to_json() 返回有效 JSON 字符串。"""
        json_str = dashboard.to_json()

        # 应该能解析为 Python 对象
        parsed = json.loads(json_str)
        assert isinstance(parsed, dict)
        assert "title" in parsed
        assert "panels" in parsed

    def test_build_default_dashboard(self, default_dashboard):
        """验证 build_default_dashboard 返回有效 dashboard。"""
        from app.backend.monitoring.monitoring import GrafanaDashboard

        assert isinstance(default_dashboard, GrafanaDashboard)
        assert default_dashboard.title == "Assistant Overview"
        assert len(default_dashboard.panels) == 4

        # 验证每个 panel 有必要字段
        for panel in default_dashboard.panels:
            assert "id" in panel
            assert "title" in panel
            assert "type" in panel

    def test_default_dashboard_to_dict(self, default_dashboard):
        """验证默认 dashboard 可转为 dict 并包含所有 panel。"""
        result = default_dashboard.to_dict()

        assert result["title"] == "Assistant Overview"
        assert "panels" in result
        panels = result["panels"]
        assert len(panels) == 4

        # 验证已知 panel 标题存在
        panel_titles = [p.get("title") for p in panels]
        assert "Request Rate" in panel_titles
        assert "Error Rate" in panel_titles
        assert "Latency p99" in panel_titles
        assert "Memory Usage" in panel_titles

    def test_dashboard_panel_gridpos(self, default_dashboard):
        """验证 panel 包含 gridPos（布局必需）。"""
        for panel in default_dashboard.panels:
            assert "gridPos" in panel
            grid = panel["gridPos"]
            assert "x" in grid and "y" in grid and "w" in grid and "h" in grid

    def test_dashboard_refresh_interval(self, dashboard):
        """验证 refresh 可以自定义。"""
        from app.backend.monitoring.monitoring import GrafanaDashboard

        dash = GrafanaDashboard(title="Custom", panels=[], refresh="5s")
        assert dash.refresh == "5s"

        result = dash.to_dict()
        assert result["refresh"] == "5s"
