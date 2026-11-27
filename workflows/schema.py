"""workflows.schema — 工作流数据模型 (C-061-1)。"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class NodeDefinition:
    """单个工作流节点。"""
    id: str
    # ⚠ 这行注释曾经**两头都错**（2026-10-01 修）：
    #   多列了 branch/loop —— 它们一直只有声明、run_workflow 零实现，
    #     模板里写 `type: branch` 会一路跑到主循环才抛「未知 step 类型」；
    #   漏列了 agent      —— method_contrast.yaml 的 verify 步一直在用它。
    # 权威清单在 workflows/engine.py 的 IMPLEMENTED_STEP_TYPES，
    # load_workflow 拿它做加载期校验。下面这行只是给人看的，别当契约。
    type: str = "skill"             # skill/prompt/human/bridge/agent
    name: str = ""
    skill: Optional[str] = None
    prompt: Optional[str] = None
    params: Dict[str, Any] = field(default_factory=dict)
    depends_on: List[str] = field(default_factory=list)
    # 同上：retry:N 与 fallback:<step_id> **声明了但引擎没实现**，
    # 用了会在运行期响亮失败（2026-10-01 起）。真正支持的只有 fail / skip。
    on_error: str = "fail"           # fail / skip（retry:N、fallback:<id> 未实现）
    condition: Optional[str] = None  # 条件表达式
    # 验收条件（2026-10-03 新增）。声明式：模板作者写下「这一步凭什么算成功」，
    # 引擎跑完自动核验。**可选**，没写就是「未声明验收」——那不等于通过。
    # 已知条件名见 `workflows/engine.py::ACCEPT_CONDITIONS`；
    # 加载期由 `engine.check_accept_spec` 校验（未知条件名会显式失败）。
    accept: Optional[Dict[str, Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        d: Dict[str, Any] = {"id": self.id, "type": self.type}
        if self.name:
            d["name"] = self.name
        if self.skill:
            d["skill"] = self.skill
        if self.prompt:
            d["prompt"] = self.prompt
        if self.params:
            d["params"] = self.params
        if self.depends_on:
            d["depends_on"] = self.depends_on
        if self.on_error != "fail":
            d["on_error"] = self.on_error
        if self.condition:
            d["condition"] = self.condition
        # ⚠ 必须写回：丢掉它就等于「YAML 里写了验收、导出后没了」。
        #   `accept` 是**声明**，往返丢失会让「验过」变成「没验过」，
        #   而这两者在界面上如果长得一样，就是一个静默的假绿灯。
        if self.accept:
            d["accept"] = self.accept
        return d


@dataclass
class WorkflowSpec:
    """完整工作流定义。"""
    version: str = "1.0"
    name: str = ""
    description: str = ""
    params: Dict[str, Any] = field(default_factory=dict)   # {name: {default, description}}
    nodes: List[NodeDefinition] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "version": self.version,
            "name": self.name,
            "description": self.description,
            "params": self.params,
            "nodes": [n.to_dict() for n in self.nodes],
        }

    def find_node(self, node_id: str) -> Optional[NodeDefinition]:
        for n in self.nodes:
            if n.id == node_id:
                return n
        return None


class WorkflowValidationError(Exception):
    """工作流定义校验失败。"""
    def __init__(self, message: str, node_id: Optional[str] = None) -> None:
        self.node_id = node_id
        super().__init__(f"[{node_id}] {message}" if node_id else message)


def validate_workflow(spec: WorkflowSpec) -> List[str]:
    """校验 spec 的合法性,返回错误列表(空=合法)。"""
    errors: List[str] = []
    if not spec.name:
        errors.append("name 缺失")
    if not spec.nodes:
        errors.append("nodes 至少要有一个节点")
    ids = [n.id for n in spec.nodes]
    if len(ids) != len(set(ids)):
        errors.append(f"节点 id 重复: {ids}")
    node_ids = set(ids)
    for node in spec.nodes:
        for dep in node.depends_on:
            if dep not in node_ids:
                errors.append(f"节点 {node.id} 依赖不存在的 {dep}")
        # 检查 fallback 引用
        if node.on_error.startswith("fallback:"):
            target = node.on_error.split(":", 1)[1].strip()
            if target not in node_ids:
                errors.append(f"节点 {node.id} fallback 目标 {target} 不存在")
    # 检测循环依赖（三色 DFS）
    #
    # ⚠ 原来这里是"DFS 途中只要再次遇到已访问节点就判环"，那是错的：
    #   它把**菱形依赖**（两个节点共同依赖同一个上游）误判成环 ——
    #   从汇聚点出发先走完 b→a，再走 c 时撞上已访问的 a，就被判成环。
    #   而"并行分支汇聚"恰恰是工作流里最常见的形状（旧代码下所有
    #   两路搜索后合并的模板都过不了校验，逼着人把依赖写成线性链，
    #   白白牺牲依赖表达的真实语义）。
    #   正确做法要区分"在当前 DFS 栈上"（真环）和"已完整访问过"（汇聚）。
    #   同项目 agents/routing_extras.py 的三色实现是对的，这里对齐它。
    adj = {n.id: list(n.depends_on) for n in spec.nodes}
    state: Dict[str, int] = {}          # 0/未设=未访问, 1=在栈上, 2=已访问完

    def visit(node: str) -> bool:
        if state.get(node) == 1:
            return True                 # 回到栈上的节点 = 真的有环
        if state.get(node) == 2:
            return False                # 已从别的路径访问过，是汇聚不是环
        state[node] = 1
        for dep in adj.get(node, []):
            if visit(dep):
                return True
        state[node] = 2
        return False

    for n in spec.nodes:
        if visit(n.id):
            errors.append(f"节点 {n.id} 存在循环依赖")
            break
    return errors