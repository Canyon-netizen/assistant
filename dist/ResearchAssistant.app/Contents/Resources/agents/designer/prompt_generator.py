"""agents.designer.prompt_generator — 特化 prompt 生成 (C-042-1)。

按 C5-02 规格实现。

- TaskType: CODE_GENERATION / QA / CREATIVE_WRITING / SUMMARIZATION / TRANSLATION / ANALYSIS
- PromptConfig: 任务上下文/示例/约束/风格
- PromptGenerator: 根据 task_type 选模板生成特化 prompt
- PROMPT_TEMPLATES: 内置 6 种任务类型的模板库(可注册)
- PromptTemplate: 模板 dataclass (C-098 复用)
- auto_generate: 自动识别任务类型并生成 prompt
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional


class TaskType(str, Enum):
    CODE_GENERATION = "code_generation"
    QUESTION_ANSWER = "question_answer"
    CREATIVE_WRITING = "creative_writing"
    SUMMARIZATION = "summarization"
    TRANSLATION = "translation"
    ANALYSIS = "analysis"


@dataclass
class PromptConfig:
    task_type: TaskType
    requirement: str = ""
    language: str = "Python"
    context: Optional[str] = None
    examples: List[str] = field(default_factory=list)
    constraints: List[str] = field(default_factory=list)
    style: Optional[str] = None


@dataclass
class PromptTemplate:
    """Prompt 模板 dataclass (C-098 AutoPromptGenerator 复用)。"""
    name: str
    template: str
    description: str = ""


# 内置 prompt 模板(可注册覆盖)
PROMPT_TEMPLATES: Dict[TaskType, List[str]] = {
    TaskType.CODE_GENERATION: [
        "你是严谨的程序员。请用 {language} 写代码完成: {requirement}",
        "代码要求: 1. 可运行 2. 有注释 3. 处理边界",
    ],
    TaskType.QUESTION_ANSWER: [
        "请基于已知信息回答: {requirement}",
        "回答要求: 准确、有引用、避免编造",
    ],
    TaskType.CREATIVE_WRITING: [
        "你是富有想象力的作家。请写一段文字: {requirement}",
        "风格: {style}",
    ],
    TaskType.SUMMARIZATION: [
        "请简洁总结以下内容: {requirement}",
        "要求: 保留核心信息、去除冗余",
    ],
    TaskType.TRANSLATION: [
        "请将以下内容翻译为目标语言: {requirement}",
        "目标语言: {language}",
    ],
    TaskType.ANALYSIS: [
        "请深入分析: {requirement}",
        "输出维度: 优势 / 劣势 / 风险 / 建议",
    ],
}


class PromptGenerator:
    def __init__(self, templates: Optional[Dict[TaskType, List[str]]] = None) -> None:
        if templates is not None:
            self.templates = templates
        else:
            self.templates = {k: list(v) for k, v in PROMPT_TEMPLATES.items()}

    def register(self, task_type: TaskType, template_lines: List[str]) -> None:
        self.templates[task_type] = template_lines

    def generate(self, config: PromptConfig) -> str:
        template = self.templates.get(config.task_type)
        if template is None or not template:
            raise ValueError(f"no template for task_type={config.task_type}")
        parts: List[str] = []
        for line in template:
            try:
                parts.append(line.format(
                    requirement=config.requirement,
                    language=config.language,
                    style=config.style or "自然流畅",
                ))
            except KeyError:
                parts.append(line)
        if config.context:
            parts.append(f"\n背景: {config.context}")
        if config.examples:
            parts.append("\n示例:")
            for i, ex in enumerate(config.examples, 1):
                parts.append(f"  {i}. {ex}")
        if config.constraints:
            parts.append("\n约束:")
            for c in config.constraints:
                parts.append(f"  - {c}")
        return "\n".join(parts)


# ─────────────── Auto-prompt generation (C-098) ───────────────

# 关键词匹配模板 (供 auto_generate 使用)
AUTO_TASK_TYPE_TEMPLATES = {
    "qa": "你是一个问答助手。请根据以下问题回答：\n\n问题：{question}\n\n回答：",
    "summary": "请简洁总结以下内容：\n\n{content}\n\n摘要：",
    "translation": "请将以下文本翻译成{target_lang}：\n\n{content}",
    "code": "请生成完成以下任务的代码：\n\n{task}\n\n要求：{requirements}",
    "analysis": "请分析以下内容：\n\n{content}\n\n分析要点：",
    "reasoning": "请逐步推理解决以下问题：\n\n{problem}\n\n推理过程：",
    "default": "请处理以下任务：\n\n{task}\n\n",
}


class AutoPromptGenerator:
    """自动 prompt 生成 (C-098)。

    内部复用 designer/prompt_generator 的能力，向后兼容 C10 调用。

    用法:
        gen = AutoPromptGenerator()
        prompt = gen.generate("总结这段文字", examples=[("input", "output")])
    """

    def __init__(self) -> None:
        self._custom_templates: Dict[str, PromptTemplate] = {}

    def register_template(self, name: str, template: str, description: str = "") -> None:
        """注册自定义模板。"""
        self._custom_templates[name] = PromptTemplate(
            name=name, template=template, description=description,
        )

    def generate(self, task_description: str, examples: Optional[List[tuple]] = None) -> str:
        """根据任务类型生成 prompt。

        基于关键词匹配自动识别任务类型。
        """
        task_lower = task_description.lower()
        task_type = "default"

        for kw, ttype in [
            ("问答", "qa"), ("回答", "qa"), ("question", "qa"),
            ("总结", "summary"), ("摘要", "summary"),
            ("翻译", "translation"),
            ("代码", "code"), ("生成", "code"),
            ("分析", "analysis"),
            ("推理", "reasoning"), ("解决", "reasoning"),
        ]:
            if kw in task_lower:
                task_type = ttype
                break

        # 获取模板
        template_str = AUTO_TASK_TYPE_TEMPLATES.get(task_type, AUTO_TASK_TYPE_TEMPLATES["default"])

        # 注入示例
        if examples:
            example_text = "\n".join(f"示例：\n输入：{e[0]}\n输出：{e[1]}" for e in examples)
            template_str = f"{example_text}\n\n{template_str}"

        # 替换占位符
        prompt = template_str.replace("{task}", task_description)
        prompt = prompt.replace("{question}", task_description)
        prompt = prompt.replace("{content}", task_description)
        prompt = prompt.replace("{problem}", task_description)
        prompt = prompt.replace("{target_lang}", "中文")

        return prompt

    def generate_with_placeholder(self, task_type: str, placeholders: Dict[str, str]) -> str:
        """指定任务类型 + 占位符填充。"""
        template_str = self._custom_templates.get(task_type, PromptTemplate(
            name=task_type, template=AUTO_TASK_TYPE_TEMPLATES.get(task_type, AUTO_TASK_TYPE_TEMPLATES["default"]),
        )).template

        result = template_str
        for key, value in placeholders.items():
            result = result.replace(f"{{{key}}}", value)
        return result