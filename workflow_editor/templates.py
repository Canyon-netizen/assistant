"""工作流模板库 - 5 个内置模板。

包含常见的科研工作流模板。
"""
from __future__ import annotations

from typing import Any, Dict

from workflow_editor.definition import Workflow, Node, Edge, Port


def _node(id: str, type: str, x: float, y: float, title: str = "", props: Dict[str, Any] = None) -> Node:
    """创建节点的简写函数。"""
    return Node(id=id, type=type, x=x, y=y, title=title or type, props=props or {})


def _edge(id: str, from_node: str, from_port: str, to_node: str, to_port: str) -> Edge:
    """创建边的简写函数。"""
    return Edge(id=id, from_=Port(node=from_node, port=from_port), to=Port(node=to_node, port=to_port))


# 模板 1: 每日论文推送
def template_daily_paper() -> Workflow:
    """每日自动推送 arXiv 最新论文的工作流。"""
    return Workflow(
        name="每日论文推送",
        description="定时抓取 arXiv 最新论文并推送",
        nodes=[
            _node("trigger_1", "trigger", 100, 100, "每日定时触发", {"cron": "0 8 * * *"}),
            _node("skill_1", "skill", 300, 100, "arXiv 搜索", {"skill": "arxiv_search", "max_results": 10}),
            _node("skill_2", "skill", 500, 100, "PDF 解析", {"skill": "pdf_parser"}),
            _node("end_1", "end", 700, 100, "完成"),
        ],
        edges=[
            _edge("e1", "trigger_1", "out0", "skill_1", "in0"),
            _edge("e2", "skill_1", "out0", "skill_2", "in0"),
            _edge("e3", "skill_2", "out0", "end_1", "in0"),
        ],
    )


# 模板 2: 文献综述生成
def template_literature_review() -> Workflow:
    """根据关键词生成文献综述的工作流。"""
    return Workflow(
        name="文献综述生成",
        description="搜索、筛选、总结相关论文",
        nodes=[
            _node("trigger_1", "trigger", 100, 150, "开始"),
            _node("skill_1", "skill", 300, 150, "Semantic Scholar 搜索", {"skill": "semantic_scholar", "max_results": 50}),
            _node("condition_1", "condition", 500, 150, "过滤低引用"),
            _node("skill_2", "skill", 300, 300, "PDF 下载", {"skill": "pdf_parser"}),
            _node("skill_3", "skill", 500, 300, "论文摘要", {"skill": "paper_summarizer"}),
            _node("skill_4", "skill", 700, 150, "生成综述", {"skill": "report_generator"}),
            _node("end_1", "end", 900, 150, "完成"),
        ],
        edges=[
            _edge("e1", "trigger_1", "out0", "skill_1", "in0"),
            _edge("e2", "skill_1", "out0", "condition_1", "in0"),
            _edge("e3", "condition_1", "out0", "skill_2", "in0"),
            _edge("e4", "skill_2", "out0", "skill_3", "in0"),
            _edge("e5", "skill_3", "out0", "skill_4", "in0"),
            _edge("e6", "skill_4", "out0", "end_1", "in0"),
            _edge("e7", "condition_1", "out1", "skill_4", "in0"),  # 不满足条件时跳过
        ],
    )


# 模板 3: 代码复现
def template_code_reproduce() -> Workflow:
    """复现 GitHub 仓库代码的工作流。"""
    return Workflow(
        name="代码复现",
        description="克隆仓库、安装依赖、运行测试",
        nodes=[
            _node("trigger_1", "trigger", 100, 100, "开始复现"),
            _node("skill_1", "skill", 300, 100, "GitHub 搜索", {"skill": "github_search"}),
            _node("http_1", "http", 500, 100, "克隆仓库", {"url": "https://api.github.com/repos/{owner}/{repo}"}),
            _node("skill_2", "skill", 700, 100, "安装依赖", {"skill": "python_sandbox", "action": "install"}),
            _node("skill_3", "skill", 900, 100, "运行测试", {"skill": "python_sandbox", "action": "test"}),
            _node("end_1", "end", 1100, 100, "完成"),
        ],
        edges=[
            _edge("e1", "trigger_1", "out0", "skill_1", "in0"),
            _edge("e2", "skill_1", "out0", "http_1", "in0"),
            _edge("e3", "http_1", "out0", "skill_2", "in0"),
            _edge("e4", "skill_2", "out0", "skill_3", "in0"),
            _edge("e5", "skill_3", "out0", "end_1", "in0"),
        ],
    )


# 模板 4: 批量引用检查
def template_citation_check() -> Workflow:
    """批量检查论文引用的工作流。"""
    return Workflow(
        name="批量引用检查",
        description="检查 BibTeX 中引用的有效性",
        nodes=[
            _node("trigger_1", "trigger", 100, 100, "开始"),
            _node("skill_1", "skill", 300, 100, "BibTeX 管理", {"skill": "bibtex_manager"}),
            _node("parallel_1", "parallel", 500, 100, "并行检查"),
            _node("skill_2", "skill", 300, 250, "引用网络", {"skill": "citation_network"}),
            _node("skill_3", "skill", 500, 250, "在线核查", {"skill": "citation_check"}),
            _node("skill_4", "skill", 700, 100, "生成报告", {"skill": "report_generator"}),
            _node("end_1", "end", 900, 100, "完成"),
        ],
        edges=[
            _edge("e1", "trigger_1", "out0", "skill_1", "in0"),
            _edge("e2", "skill_1", "out0", "parallel_1", "in0"),
            _edge("e3", "parallel_1", "out0", "skill_2", "in0"),
            _edge("e4", "parallel_1", "out1", "skill_3", "in0"),
            _edge("e5", "skill_2", "out0", "skill_4", "in0"),
            _edge("e6", "skill_3", "out0", "skill_4", "in0"),
            _edge("e7", "skill_4", "out0", "end_1", "in0"),
        ],
    )


# 模板 5: 实验基准测试
def template_benchmark() -> Workflow:
    """运行模型基准测试的工作流。"""
    return Workflow(
        name="实验基准测试",
        description="在数据集上运行模型并生成报告",
        nodes=[
            _node("trigger_1", "trigger", 100, 150, "开始测试"),
            _node("skill_1", "skill", 300, 150, "加载数据集", {"skill": "hf_dataset_loader"}),
            _node("skill_2", "skill", 500, 150, "运行基准", {"skill": "benchmark_runner"}),
            _node("condition_1", "condition", 700, 150, "检查通过率"),
            _node("skill_3", "skill", 900, 50, "生成报告", {"skill": "report_generator"}),
            _node("skill_4", "skill", 900, 250, "记录结果", {"skill": "bibtex_manager"}),
            _node("end_1", "end", 1100, 150, "完成"),
        ],
        edges=[
            _edge("e1", "trigger_1", "out0", "skill_1", "in0"),
            _edge("e2", "skill_1", "out0", "skill_2", "in0"),
            _edge("e3", "skill_2", "out0", "condition_1", "in0"),
            _edge("e4", "condition_1", "out0", "skill_3", "in0"),
            _edge("e5", "condition_1", "out1", "skill_4", "in0"),
            _edge("e6", "skill_3", "out0", "end_1", "in0"),
            _edge("e7", "skill_4", "out0", "end_1", "in0"),
        ],
    )


# 模板字典
TEMPLATES: Dict[str, Workflow] = {
    "daily_paper": template_daily_paper,
    "literature_review": template_literature_review,
    "code_reproduce": template_code_reproduce,
    "citation_check": template_citation_check,
    "benchmark": template_benchmark,
}


def get_template(name: str) -> Workflow:
    """获取指定名称的模板。"""
    if name not in TEMPLATES:
        raise ValueError(f"未知模板: {name}，可用: {list(TEMPLATES.keys())}")
    return TEMPLATES[name]()


def list_templates() -> Dict[str, str]:
    """列出所有可用模板（名称 -> 描述）。"""
    return {name: wf().description for name, wf in TEMPLATES.items()}
