"""工作流编辑器测试。"""
import pytest
from workflow_editor.definition import (
    Workflow, Node, Edge, Port, validate_workflow, WorkflowStore
)
from workflow_editor.templates import get_template, list_templates
from workflow_editor.scheduler import ParallelScheduler, Task
from workflow_editor.executor import WorkflowExecutor, ExecutionStatus
from workflow_editor.history import ExecutionHistory, HistoryEntry
from workflow_editor.param_schema import ParamSchema, validate_params
from workflow_editor.param_binding import ParamBinder
from workflow_editor.breaker import CircuitBreaker, RateLimiter, BreakerManager
from workflow_editor.retry import RetryStrategy, RetryConfig


class TestWorkflowDefinition:
    """测试工作流定义。"""

    def test_create_workflow(self):
        """测试创建工作流。"""
        wf = Workflow(name="测试工作流")
        assert wf.name == "测试工作流"
        assert wf.version == "1.0.0"

    def test_add_node(self):
        """测试添加节点。"""
        wf = Workflow()
        node = Node(id="n1", type="trigger", x=100, y=100)
        wf.nodes.append(node)
        assert len(wf.nodes) == 1
        assert wf.nodes[0].id == "n1"

    def test_add_edge(self):
        """测试添加边。"""
        wf = Workflow()
        wf.nodes = [
            Node(id="n1", type="trigger", x=100, y=100),
            Node(id="n2", type="skill", x=300, y=100),
        ]
        edge = Edge(
            id="e1",
            from_=Port(node="n1", port="out0"),
            to=Port(node="n2", port="in0")
        )
        wf.edges.append(edge)
        assert len(wf.edges) == 1


class TestWorkflowValidation:
    """测试工作流校验。"""

    def test_validate_valid_workflow(self):
        """测试有效工作流通过校验。"""
        wf = Workflow(
            nodes=[
                Node(id="n1", type="trigger", x=100, y=100),
                Node(id="n2", type="skill", x=300, y=100),
            ],
            edges=[
                Edge(
                    id="e1",
                    from_=Port(node="n1", port="out0"),
                    to=Port(node="n2", port="in0")
                )
            ]
        )
        validate_workflow(wf)  # 不应该抛异常

    def test_validate_missing_trigger(self):
        """测试缺少触发器应报错。"""
        wf = Workflow(
            nodes=[Node(id="n1", type="skill", x=100, y=100)],
            edges=[]
        )
        with pytest.raises(Exception):
            validate_workflow(wf)

    def test_validate_duplicate_node_id(self):
        """测试重复节点 ID 应报错。"""
        wf = Workflow(
            nodes=[
                Node(id="n1", type="trigger", x=100, y=100),
                Node(id="n1", type="skill", x=300, y=100),
            ],
            edges=[]
        )
        with pytest.raises(Exception):
            validate_workflow(wf)


class TestTemplates:
    """测试模板。"""

    def test_list_templates(self):
        """测试列出模板。"""
        templates = list_templates()
        assert len(templates) == 5
        assert "daily_paper" in templates

    def test_get_template(self):
        """测试获取模板。"""
        wf = get_template("daily_paper")
        assert wf.name == "每日论文推送"
        assert len(wf.nodes) > 0


class TestParamSchema:
    """测试参数 Schema。"""

    def test_validate_params_valid(self):
        """测试有效参数通过校验。"""
        schema = {
            "count": ParamSchema(name="count", type="number", min_value=1, max_value=100)
        }
        params = {"count": 50}
        errors = validate_params(params, schema)
        assert len(errors) == 0

    def test_validate_params_invalid(self):
        """测试无效参数应报错。"""
        schema = {
            "count": ParamSchema(name="count", type="number", min_value=1, max_value=100)
        }
        params = {"count": 200}
        errors = validate_params(params, schema)
        assert len(errors) > 0


class TestParamBinder:
    """测试参数绑定。"""

    def test_bind_variable(self):
        """测试变量绑定。"""
        binder = ParamBinder()
        binder.set_variable("name", "world")
        result = binder.bind("hello ${name}")
        assert result == "hello world"

    def test_bind_dict(self):
        """测试字典绑定。"""
        binder = ParamBinder()
        binder.set_variable("value", 42)
        result = binder.bind({"key": "${value}"})
        assert result["key"] == 42


class TestCircuitBreaker:
    """测试熔断器。"""

    def test_circuit_state_transitions(self):
        """测试熔断器状态转换。"""
        from workflow_editor.breaker import CircuitBreakerConfig
        config = CircuitBreakerConfig(failure_threshold=2)
        cb = CircuitBreaker("test", config)

        assert cb.state.value == "closed"

        # 记录失败
        cb.record_failure()
        cb.record_failure()
        assert cb.state.value == "open"

        # 记录成功
        cb.record_success()
        cb.record_success()
        assert cb.state.value == "closed"


class TestRateLimiter:
    """测试限流器。"""

    def test_acquire_tokens(self):
        """测试获取令牌。"""
        import asyncio
        # 使用唯一名称避免 BreakerManager 跨测试污染
        import uuid
        limiter = RateLimiter(f"test-{uuid.uuid4().hex[:8]}", {"max_calls": 10, "period": 60})

        async def run():
            result = await limiter.acquire(1)
            assert result is True
            assert limiter._tokens < 10

        asyncio.run(run())


class TestRetryStrategy:
    """测试重试策略。"""

    def test_calculate_delay(self):
        """测试计算延迟。"""
        config = RetryConfig(initial_delay=1.0, backoff_factor=2.0, jitter=False)
        strategy = RetryStrategy(config)

        assert strategy.calculate_delay(0) == 1.0
        assert strategy.calculate_delay(1) == 2.0
        assert strategy.calculate_delay(2) == 4.0
