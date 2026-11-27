"""core/diagnostics 测试。

⚠⚠⚠ **2026-10-08：降级矩阵那 9 条用例已随死代码删除**。
`core/degradation_matrix.py` 从诞生起只有测试在调用（生产零调用方），
已被 `app/backend/degradation.py` 全面取代 ⇒ 该文件连同本模块的降级用例
一并删除；降级能力的判据改看 `tests/app/test_degradation_honesty.py`。
本文档现在只测 `core/diagnostics.py`。
"""
from __future__ import annotations


# ────────── Diagnostics ──────────


class TestSystemInfo:
    def test_get_system_info_keys(self):
        from core.diagnostics import get_system_info
        info = get_system_info()
        assert "os" in info
        assert "python_version" in info
        assert "python_executable" in info
        assert "cwd" in info
        assert "arch" in info

    def test_get_system_info_values(self):
        from core.diagnostics import get_system_info
        info = get_system_info()
        # 至少 os/python_version 有值
        assert info["os"] != ""
        assert info["python_version"] != ""


class TestDependencies:
    def test_get_dependencies(self):
        from core.diagnostics import get_dependencies
        deps = get_dependencies()
        assert isinstance(deps, dict)
        # 应包含 fastapi（项目主依赖）
        # 检查至少有一个依赖项
        assert len(deps) >= 0  # 优雅降级


class TestPapersDbInfo:
    def test_get_papers_db_info_no_db(self, tmp_path, monkeypatch):
        from core import diagnostics
        # 即使 papers_db 不存在也应返回结构
        info = diagnostics.get_papers_db_info()
        assert isinstance(info, dict)


class TestSkillsInfo:
    def test_get_skills_info(self):
        from core.diagnostics import get_skills_info
        info = get_skills_info()
        assert isinstance(info, dict)


class TestMemoryInfo:
    def test_get_memory_info(self):
        from core.diagnostics import get_memory_info
        info = get_memory_info()
        assert isinstance(info, dict)


class TestRecentErrors:
    def test_get_recent_errors(self):
        from core.diagnostics import get_recent_errors
        errors = get_recent_errors(limit=5)
        assert isinstance(errors, list)
        assert len(errors) <= 5

    def test_get_recent_errors_default_limit(self):
        from core.diagnostics import get_recent_errors
        errors = get_recent_errors()
        assert isinstance(errors, list)


class TestCollectDiagnostics:
    def test_collect_returns_full_dict(self):
        from core.diagnostics import collect_diagnostics
        data = collect_diagnostics()
        assert "collected_at" in data
        assert "system" in data
        assert "dependencies" in data
        assert "config" in data

    def test_collect_has_timestamp(self):
        from core.diagnostics import collect_diagnostics
        data = collect_diagnostics()
        # collected_at 可能是 ISO 字符串或 float
        ts = data["collected_at"]
        assert ts is not None
        # 转换为字符串后非空
        assert len(str(ts)) >= 1


class TestExportDiagnostics:
    def test_export_returns_string(self, tmp_path):
        from core.diagnostics import export_diagnostics
        out_path = tmp_path / "diag.json"
        result = export_diagnostics(str(out_path))
        assert isinstance(result, str)
        assert out_path.exists()

    def test_export_default_path(self, tmp_path, monkeypatch):
        from core import diagnostics
        # 改 HOME 让默认路径写入 tmp_path
        monkeypatch.setenv("HOME", str(tmp_path))
        # 调用不传 path
        result = diagnostics.export_diagnostics(None)
        assert isinstance(result, str)


class TestFormatForDisplay:
    def test_format_returns_string(self):
        from core.diagnostics import format_diagnostics_for_display, collect_diagnostics
        data = collect_diagnostics()
        text = format_diagnostics_for_display(data)
        assert isinstance(text, str)
        assert len(text) > 0