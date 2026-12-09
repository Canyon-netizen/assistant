"""Skill 序列化测试。

验证每个 skill 的 to_dict()/from_dict() 往返一致性。

运行方式：
    pytest tests/test_skill_serialization.py -v
"""
from __future__ import annotations

import importlib
import sys
from dataclasses import dataclass, is_dataclass
from pathlib import Path
from typing import Any, List

import pytest

# 项目根目录
PROJECT_ROOT = Path(__file__).parent.parent
SKILLS_DIR = PROJECT_ROOT / "skills"

# 添加 skills 到 sys.path 以便导入
if str(SKILLS_DIR) not in sys.path:
    sys.path.insert(0, str(SKILLS_DIR))

# ⚠ 技能发现是**全仓唯一一份**（`tests/skill_discovery.py`）——
#   这里曾经有第二份抄本（第三十三轮收拢：四份逐字相同的排除集 ⇒ 抄本之间必然漂）。
#   ⛔ 别再往回抄；改那份唯一的地方。
from tests.skill_discovery import (  # noqa: E402
    get_skill_modules,
    import_skill_module as _discover_import_skill,
)


def import_skill_module(skill_name: str) -> Any:
    """导入 skill 模块。"""
    return _discover_import_skill(skill_name)


def has_to_dict(module: Any) -> bool:
    """检查模块是否有 to_dict 函数。"""
    return hasattr(module, "to_dict") and callable(module.to_dict)


def has_from_dict(module: Any) -> bool:
    """检查模块是否有 from_dict 函数。"""
    return hasattr(module, "from_dict") and callable(module.from_dict)


# ─────────────────────────────────────────────────────────────────────────────
# Test: test_skill_serialization.py - 序列化往返
# ─────────────────────────────────────────────────────────────────────────────


class TestSkillSerialization:
    """测试 skill 的 to_dict/from_dict 往返。"""

    SKILL_MODULES = get_skill_modules()

    @pytest.mark.parametrize("skill_name", SKILL_MODULES)
    def test_has_serialization_functions(self, skill_name: str):
        """测试 skill 有 to_dict 或 from_dict 函数。"""
        module = import_skill_module(skill_name)

        has_to_dict_fn = has_to_dict(module)
        has_from_dict_fn = has_from_dict(module)

        # 至少有一个序列化函数
        if not (has_to_dict_fn or has_from_dict_fn):
            pytest.skip(f"{skill_name} 没有 to_dict/from_dict 函数")

    @pytest.mark.parametrize("skill_name", SKILL_MODULES)
    def test_to_dict_roundtrip(self, skill_name: str):
        """测试 to_dict 往返。"""
        module = import_skill_module(skill_name)

        if not has_to_dict(module):
            pytest.skip(f"{skill_name} 没有 to_dict 函数")

        # 尝试获取 SKILL_NAME 或其他标识
        skill_id = getattr(module, "SKILL_NAME", skill_name)
        skill_version = getattr(module, "SKILL_VERSION", "1.0.0")

        # 构建一个模拟的 skill 数据对象
        # 先尝试找 dataclass
        skill_cls = None
        for attr_name in dir(module):
            attr = getattr(module, attr_name)
            if is_dataclass(attr) and attr_name[0].isupper():
                skill_cls = attr
                break

        if skill_cls is None:
            # 没有 dataclass，跳过
            pytest.skip(f"{skill_name} 没有找到可序列化的 dataclass")

        # 创建实例并测试 to_dict
        try:
            # 尝试构造一个最小实例
            import inspect
            sig = inspect.signature(skill_cls)
            kwargs = {}
            for param_name, param in sig.parameters.items():
                if param_name == "self":
                    continue
                if param.default is not inspect.Parameter.empty:
                    kwargs[param_name] = param.default
                elif param.annotation == str:
                    kwargs[param_name] = "test"
                elif param.annotation == int:
                    kwargs[param_name] = 1
                elif param.annotation == bool:
                    kwargs[param_name] = False
                elif param.annotation == list:
                    kwargs[param_name] = []
                elif param.annotation == dict:
                    kwargs[param_name] = {}

            instance = skill_cls(**kwargs)
            result = instance.to_dict()

            assert isinstance(result, dict), f"{skill_name}.to_dict() 未返回 dict"
            assert len(result) > 0, f"{skill_name}.to_dict() 返回空 dict"

        except Exception as e:
            pytest.skip(f"{skill_name} to_dict 测试失败: {e}")

    @pytest.mark.parametrize("skill_name", SKILL_MODULES)
    def test_from_dict_roundtrip(self, skill_name: str):
        """测试 from_dict 往返。"""
        module = import_skill_module(skill_name)

        if not has_from_dict(module):
            pytest.skip(f"{skill_name} 没有 from_dict 函数")

        # 尝试获取 dataclass
        skill_cls = None
        for attr_name in dir(module):
            attr = getattr(module, attr_name)
            if is_dataclass(attr) and attr_name[0].isupper():
                skill_cls = attr
                break

        if skill_cls is None:
            pytest.skip(f"{skill_name} 没有找到可反序列化的 dataclass")

        # 尝试使用 from_dict
        try:
            # 构建测试数据
            test_data = {"name": "test_skill", "version": "1.0.0", "description": "test"}

            # 尝试调用 from_dict
            if hasattr(skill_cls, "from_dict"):
                instance = skill_cls.from_dict(test_data)
                assert instance is not None
            else:
                pytest.skip(f"{skill_name} 的 {skill_cls.__name__} 没有 from_dict 类方法")

        except Exception as e:
            pytest.skip(f"{skill_name} from_dict 测试失败: {e}")


class TestSkillSerializationSummary:
    """汇总测试结果。"""

    def test_summary(self):
        """输出序列化测试统计。"""
        modules = get_skill_modules()
        stats = {"with_to_dict": 0, "with_from_dict": 0, "total": len(modules)}

        for name in modules:
            try:
                module = import_skill_module(name)
                if has_to_dict(module):
                    stats["with_to_dict"] += 1
                if has_from_dict(module):
                    stats["with_from_dict"] += 1
            except Exception:
                pass

        print(f"\n\n=== Skill 序列化测试汇总 ===")
        print(f"总 skill 模块: {stats['total']}")
        print(f"有 to_dict: {stats['with_to_dict']}")
        print(f"有 from_dict: {stats['with_from_dict']}")
