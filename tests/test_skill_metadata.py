"""Skill 元数据完整性测试。

验证所有 skill 都有对应的 YAML 元数据文件，且包含必需字段。

运行方式：
    pytest tests/test_skill_metadata.py -v
"""
from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pytest
import yaml

# 项目根目录
PROJECT_ROOT = Path(__file__).parent.parent
SKILLS_DIR = PROJECT_ROOT / "skills"

# 添加 skills 到 sys.path 以便导入
if str(SKILLS_DIR) not in sys.path:
    sys.path.insert(0, str(SKILLS_DIR))

# ⚠ 技能发现是**全仓唯一一份**（`tests/skill_discovery.py`）——
#   这里曾经有第二份抄本（第三十三轮收拢：四份逐字相同的排除集 ⇒ 抄本之间必然漂）。
#   ⛔ 别再往回抄；改那份唯一的地方。
from tests.skill_discovery import REQUIRED_FIELDS, get_skill_modules  # noqa: E402


def _reload_yaml_safe_load(stream):
    """强制重新加载 yaml 模块后再调用 safe_load。

    原因：test_skill_auto 的 mock_all 用 patch('yaml.safe_load', return_value={})
    修改了 yaml 模块的 safe_load 属性。即使 patch.stop() 还原，调用栈里
    某些模块已缓存了旧的 yaml.safe_load 引用。
    """
    if "yaml" not in sys.modules:
        import yaml  # 确保已加载
    importlib.reload(sys.modules["yaml"])
    _yaml = sys.modules["yaml"]
    return _yaml.safe_load(stream)


def get_yaml_path(skill_name: str) -> Path | None:
    """获取 skill 的 YAML 元数据文件路径。"""
    yaml_path = SKILLS_DIR / f"{skill_name}.yaml"
    return yaml_path if yaml_path.exists() else None


# ─────────────────────────────────────────────────────────────────────────────
# Test: test_skill_metadata.py - 元数据完整性
# ─────────────────────────────────────────────────────────────────────────────

# ⚠ 必需字段住在**唯一那份**尺子里（tests/skill_discovery.py）——
#   这里曾经自己抄一份 ⇒ 抄本之间会漂。
# 推荐字段
RECOMMENDED_FIELDS = ["input_schema", "output_schema"]


class TestSkillMetadataExists:
    """测试每个 skill 都有 YAML 元数据文件。"""

    SKILL_MODULES = get_skill_modules()

    @pytest.mark.parametrize("skill_name", SKILL_MODULES)
    def test_skill_has_yaml(self, skill_name: str):
        """测试 skill 有对应的 YAML 文件。"""
        yaml_path = get_yaml_path(skill_name)
        assert yaml_path is not None, f"{skill_name} 缺少 YAML 元数据文件"
        assert yaml_path.exists(), f"{skill_name}.yaml 不存在"


class TestSkillMetadataRequiredFields:
    """测试 YAML 包含必需字段。"""

    SKILL_MODULES = get_skill_modules()

    @pytest.mark.parametrize("skill_name", SKILL_MODULES)
    def test_yaml_has_required_fields(self, skill_name: str):
        """测试 YAML 包含 name, description, version。"""
        yaml_path = get_yaml_path(skill_name)
        if yaml_path is None:
            pytest.skip(f"{skill_name} 没有 YAML 文件")

        with open(yaml_path, encoding="utf-8") as f:
            data = _reload_yaml_safe_load(f)

        for field in REQUIRED_FIELDS:
            assert field in data, f"{skill_name}.yaml 缺少必需字段: {field}"
            assert data[field], f"{skill_name}.yaml 的 {field} 字段为空"

    @pytest.mark.parametrize("skill_name", SKILL_MODULES)
    def test_yaml_name_matches_file(self, skill_name: str):
        """测试 YAML 中的 name 与文件名一致。"""
        yaml_path = get_yaml_path(skill_name)
        if yaml_path is None:
            pytest.skip(f"{skill_name} 没有 YAML 文件")

        with open(yaml_path, encoding="utf-8") as f:
            data = _reload_yaml_safe_load(f)

        assert data.get("name") == skill_name, \
            f"{skill_name}.yaml 的 name 字段应为 {skill_name}"


class TestSkillMetadataRecommendedFields:
    """测试 YAML 包含推荐字段。"""

    SKILL_MODULES = get_skill_modules()

    @pytest.mark.parametrize("skill_name", SKILL_MODULES)
    def test_yaml_has_input_schema(self, skill_name: str):
        """测试 YAML 包含 input_schema。"""
        yaml_path = get_yaml_path(skill_name)
        if yaml_path is None:
            pytest.skip(f"{skill_name} 没有 YAML 文件")

        with open(yaml_path, encoding="utf-8") as f:
            data = _reload_yaml_safe_load(f)

        # 推荐字段，检查是否存在（warning 级别）
        if "input_schema" not in data:
            pytest.skip(f"{skill_name}.yaml 缺少 input_schema（推荐字段）")
        assert data["input_schema"], f"{skill_name}.yaml 的 input_schema 为空"

    @pytest.mark.parametrize("skill_name", SKILL_MODULES)
    def test_yaml_has_output_schema(self, skill_name: str):
        """测试 YAML 包含 output_schema。"""
        yaml_path = get_yaml_path(skill_name)
        if yaml_path is None:
            pytest.skip(f"{skill_name} 没有 YAML 文件")

        with open(yaml_path, encoding="utf-8") as f:
            data = _reload_yaml_safe_load(f)

        if "output_schema" not in data:
            pytest.skip(f"{skill_name}.yaml 缺少 output_schema（推荐字段）")
        assert data["output_schema"], f"{skill_name}.yaml 的 output_schema 为空"


class TestSkillMetadataVersion:
    """测试版本号格式。"""

    SKILL_MODULES = get_skill_modules()

    @pytest.mark.parametrize("skill_name", SKILL_MODULES)
    def test_version_format(self, skill_name: str):
        """测试版本号符合语义化版本格式。"""
        yaml_path = get_yaml_path(skill_name)
        if yaml_path is None:
            pytest.skip(f"{skill_name} 没有 YAML 文件")

        # 强制重新加载 yaml（test_skill_auto 的 patch 会污染）
        with open(yaml_path, encoding="utf-8") as f:
            data = _reload_yaml_safe_load(f)

        version = data.get("version", "") if isinstance(data, dict) else ""
        # 简单检查：至少有主版本号
        parts = version.replace('"', "").split(".")
        assert len(parts) >= 1, f"{skill_name}.yaml 版本号格式错误: {version}"
        assert parts[0].isdigit(), f"{skill_name}.yaml 版本号格式错误: {version}"


class TestSkillMetadataSummary:
    """汇总测试结果。"""

    def test_summary(self):
        """输出元数据完整性统计。"""
        modules = get_skill_modules()
        stats = {"with_yaml": 0, "without_yaml": 0, "missing_required": 0}

        for name in modules:
            yaml_path = get_yaml_path(name)
            if yaml_path is None:
                stats["without_yaml"] += 1
                continue

            stats["with_yaml"] += 1
            with open(yaml_path, encoding="utf-8") as f:
                data = _reload_yaml_safe_load(f)

            for field in REQUIRED_FIELDS:
                if field not in data or not data[field]:
                    stats["missing_required"] += 1
                    break

        print(f"\n\n=== Skill 元数据完整性汇总 ===")
        print(f"总 skill 模块: {len(modules)}")
        print(f"有 YAML 文件: {stats['with_yaml']}")
        print(f"缺少 YAML 文件: {stats['without_yaml']}")
        print(f"缺少必需字段: {stats['missing_required']}")

        assert stats["with_yaml"] > 0, "没有找到任何 YAML 文件"
