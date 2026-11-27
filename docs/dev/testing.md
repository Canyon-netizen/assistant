# 测试规范

## 测试原则

- **新功能必须带测试**：任何新增功能必须有对应的单元测试或集成测试
- **覆盖率不低于 80%**：核心模块（agents、skills、memory）需要更高覆盖率
- **测试隔离**：每个测试独立运行，不依赖其他测试的执行顺序
- **可重复**：测试在任何环境下运行结果一致

## 测试分类

| 类型 | 说明 | 运行方式 |
|------|------|----------|
| 单元测试 | 测试单个函数/类 | `pytest tests/` |
| 集成测试 | 测试多模块协作 | `pytest tests/ -m "integration"` |
| 端到端测试 | 完整用户场景 | `bash scripts/e2e.sh` |
| 性能测试 | 基准与压力测试 | `pytest benchmarks/` |

## 标记用法

```python
import pytest

# 需要真实 API 的测试
@pytest.mark.requires_api
def test_llm_call():
    ...

# 慢速测试
@pytest.mark.slow
def test_full_pipeline():
    ...

# 集成测试
@pytest.mark.integration
def test_workflow_execution():
    ...
```

## 运行测试

```bash
# 全部测试
pytest -q

# 跳过需要 API 的测试
pytest -m "not requires_api"

# 仅运行快速测试
pytest -m "not slow"

# 带覆盖率
pytest --cov=app --cov-fail-under=80

# 指定文件
pytest tests/test_agents.py -v
```

## 断言最佳实践

```python
# 正确：断言具体值
assert response.status_code == 200
assert "error" not in result

# 错误：弱断言
assert result  # 任何 truthy 值都通过
```

## Mock 使用

- 使用 `unittest.mock` 或 `pytest-mock`
- 对外部服务（API、文件系统）进行 mock
- 避免 mock 业务逻辑，只 mock 基础设施

```python
@pytest.fixture
def mock_llm(mocker):
    return mocker.patch("app.llm.client", return_value=MockResponse())
```
