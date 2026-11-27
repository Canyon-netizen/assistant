"""workflows.schema 模块测试 (C-061-1)。"""
import pytest

from workflows.schema import (
    NodeDefinition,
    WorkflowSpec,
    WorkflowValidationError,
    validate_workflow,
)


class TestNodeDefinition:
    """节点定义测试。"""

    def test_create_node(self):
        """创建节点。"""
        node = NodeDefinition(
            id="step1",
            type="skill",
            name="Search Step",
            skill="arxiv_search",
            params={"query": "LLM"},
            depends_on=[],
            on_error="fail",
        )
        assert node.id == "step1"
        assert node.type == "skill"
        assert node.skill == "arxiv_search"

    def test_node_to_dict(self):
        """节点转字典。"""
        node = NodeDefinition(
            id="s1",
            type="skill",
            skill="test",
            depends_on=["s0"],
        )
        d = node.to_dict()
        assert d["id"] == "s1"
        assert d["type"] == "skill"
        assert d["skill"] == "test"
        assert d["depends_on"] == ["s0"]

    def test_node_to_dict_optional_fields(self):
        """可选字段序列化。"""
        node = NodeDefinition(id="s1")
        d = node.to_dict()
        assert "name" not in d
        assert "skill" not in d
        # 默认值 "fail" 不输出
        assert "on_error" not in d

    def test_node_with_condition(self):
        """带条件的节点。"""
        node = NodeDefinition(
            id="s1",
            condition="${result.success}",
        )
        d = node.to_dict()
        assert d["condition"] == "${result.success}"


class TestWorkflowSpec:
    """工作流规格测试。"""

    def test_create_spec(self):
        """创建工作流规格。"""
        spec = WorkflowSpec(
            version="1.0",
            name="test_wf",
            description="A test workflow",
            params={"query": {"default": "test"}},
            nodes=[],
        )
        assert spec.name == "test_wf"
        assert len(spec.nodes) == 0

    def test_spec_to_dict(self):
        """规格转字典。"""
        spec = WorkflowSpec(
            version="1.0",
            name="wf",
            nodes=[NodeDefinition(id="s1")],
        )
        d = spec.to_dict()
        assert d["version"] == "1.0"
        assert d["name"] == "wf"
        assert len(d["nodes"]) == 1

    def test_find_node(self):
        """查找节点。"""
        spec = WorkflowSpec(
            name="wf",
            nodes=[
                NodeDefinition(id="s1"),
                NodeDefinition(id="s2"),
            ],
        )
        node = spec.find_node("s2")
        assert node is not None
        assert node.id == "s2"

    def test_find_node_not_found(self):
        """查找不存在的节点。"""
        spec = WorkflowSpec(name="wf", nodes=[NodeDefinition(id="s1")])
        assert spec.find_node("nonexistent") is None


class TestValidateWorkflow:
    """工作流校验测试。"""

    def test_valid_workflow(self):
        """有效工作流。"""
        spec = WorkflowSpec(
            name="valid_wf",
            nodes=[
                NodeDefinition(id="s1"),
                NodeDefinition(id="s2", depends_on=["s1"]),
            ],
        )
        errors = validate_workflow(spec)
        assert errors == []

    def test_missing_name(self):
        """缺少 name。"""
        spec = WorkflowSpec(
            name="",
            nodes=[NodeDefinition(id="s1")],
        )
        errors = validate_workflow(spec)
        assert "name 缺失" in errors

    def test_empty_nodes(self):
        """空节点列表。"""
        spec = WorkflowSpec(name="wf", nodes=[])
        errors = validate_workflow(spec)
        assert "nodes 至少要有一个节点" in errors

    def test_duplicate_node_ids(self):
        """重复节点 ID。"""
        spec = WorkflowSpec(
            name="wf",
            nodes=[
                NodeDefinition(id="s1"),
                NodeDefinition(id="s1"),
            ],
        )
        errors = validate_workflow(spec)
        assert any("重复" in e for e in errors)

    def test_nonexistent_dependency(self):
        """不存在的依赖。"""
        spec = WorkflowSpec(
            name="wf",
            nodes=[
                NodeDefinition(id="s1"),
                NodeDefinition(id="s2", depends_on=["s3"]),  # s3 不存在
            ],
        )
        errors = validate_workflow(spec)
        assert any("依赖不存在的" in e for e in errors)

    def test_nonexistent_fallback(self):
        """不存在的 fallback 目标。"""
        spec = WorkflowSpec(
            name="wf",
            nodes=[
                NodeDefinition(id="s1", on_error="fallback:s2"),  # s2 不存在
            ],
        )
        errors = validate_workflow(spec)
        assert any("fallback" in e and "不存在" in e for e in errors)

    def test_valid_fallback(self):
        """有效的 fallback。"""
        spec = WorkflowSpec(
            name="wf",
            nodes=[
                NodeDefinition(id="s1"),
                NodeDefinition(id="s2", on_error="fallback:s1"),
            ],
        )
        errors = validate_workflow(spec)
        assert errors == []

    def test_cycle_dependency(self):
        """循环依赖检测。"""
        spec = WorkflowSpec(
            name="wf",
            nodes=[
                NodeDefinition(id="s1", depends_on=["s2"]),
                NodeDefinition(id="s2", depends_on=["s1"]),
            ],
        )
        errors = validate_workflow(spec)
        assert any("循环依赖" in e for e in errors)

    def test_diamond_dependency_is_not_a_cycle(self):
        """菱形依赖（两路并行后汇聚）不是环。

        旧实现是"DFS 途中再次遇到已访问节点就判环"，从汇聚点出发
        先走完 b→a，再走 c 时撞上已访问的 a → 误判成环。
        而"并行分支汇聚"恰恰是工作流里最常见的形状：旧代码下所有
        "两路搜索后合并"的模板都过不了校验，只能把依赖写成线性链，
        白白牺牲依赖表达的真实语义。
        """
        spec = WorkflowSpec(
            name="wf",
            nodes=[
                NodeDefinition(id="a"),
                NodeDefinition(id="b", depends_on=["a"]),
                NodeDefinition(id="c", depends_on=["a"]),
                NodeDefinition(id="d", depends_on=["b", "c"]),
            ],
        )
        assert validate_workflow(spec) == []

    def test_fan_in_many_branches_is_not_a_cycle(self):
        """多路汇聚同理：三路都依赖 a，z 依赖三路，不能判成环。"""
        spec = WorkflowSpec(
            name="wf",
            nodes=[
                NodeDefinition(id="a"),
                NodeDefinition(id="b", depends_on=["a"]),
                NodeDefinition(id="c", depends_on=["a"]),
                NodeDefinition(id="d", depends_on=["a"]),
                NodeDefinition(id="z", depends_on=["b", "c", "d"]),
            ],
        )
        assert validate_workflow(spec) == []

    def test_long_cycle_still_detected(self):
        """修完菱形不能把真环漏掉：三节点成环。"""
        spec = WorkflowSpec(
            name="wf",
            nodes=[
                NodeDefinition(id="a", depends_on=["c"]),
                NodeDefinition(id="b", depends_on=["a"]),
                NodeDefinition(id="c", depends_on=["b"]),
            ],
        )
        assert any("循环依赖" in e for e in validate_workflow(spec))

    def test_diamond_with_a_real_cycle_inside_still_detected(self):
        """菱形里藏着一个真环时，仍要报出来（不能被"放行菱形"顺手放过）。"""
        spec = WorkflowSpec(
            name="wf",
            nodes=[
                NodeDefinition(id="a", depends_on=["d"]),
                NodeDefinition(id="b", depends_on=["a"]),
                NodeDefinition(id="c", depends_on=["b", "a"]),
                NodeDefinition(id="d", depends_on=["c"]),
            ],
        )
        assert any("循环依赖" in e for e in validate_workflow(spec))

    def test_self_cycle(self):
        """自循环依赖。"""
        spec = WorkflowSpec(
            name="wf",
            nodes=[
                NodeDefinition(id="s1", depends_on=["s1"]),
            ],
        )
        errors = validate_workflow(spec)
        assert any("循环依赖" in e for e in errors)


class TestWorkflowValidationError:
    """校验异常测试。"""

    def test_error_with_node_id(self):
        """带节点 ID 的错误。"""
        err = WorkflowValidationError("invalid config", node_id="s1")
        assert "s1" in str(err)
        assert "invalid config" in str(err)

    def test_error_without_node_id(self):
        """不带节点 ID 的错误。"""
        err = WorkflowValidationError("general error")
        assert "general error" in str(err)
