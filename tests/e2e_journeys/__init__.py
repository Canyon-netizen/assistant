"""E2E 旅程测试套件。

本模块包含端到端用户旅程测试，覆盖：
- 科研用户场景 (test_research_journey.py)
- 写作场景 (test_writing_journey.py)
- 编程场景 (test_coding_journey.py)
- 数据分析场景 (test_data_journey.py)
- 记忆系统场景 (test_memory_journey.py)

运行方式：
    pytest tests/e2e_journeys/ -m e2e_journey -v
"""

import pytest


def pytest_configure(config):
    """注册 e2e_journey 标记"""
    config.addinivalue_line("markers", "e2e_journey: 端到端用户旅程测试")
