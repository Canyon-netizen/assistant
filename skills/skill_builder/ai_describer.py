"""
AI Describer - AI 自动生成 Skill 描述

使用 LLM 自动生成 Skill 描述，无 LLM 时降级为模板。
"""

import re
import yaml
from typing import Dict, Any, Optional, List
from dataclasses import dataclass
import logging
logger = logging.getLogger(__name__)


@dataclass
class GeneratedSkill:
    """生成的 Skill"""
    name: str
    description: str
    yaml_content: str
    trigger_type: str
    trigger_pattern: str
    response_type: str
    response_template: str


class AIDescriber:
    """AI 描述生成器"""

    # Prompt 模板
    PROMPT_TEMPLATE = """你是一个 Skill 配置专家。请根据用户的需求描述，生成符合规范的 Skill YAML 配置。

## 可用的配置字段：
- name: Skill 名称（小写字母、数字、连字符）
- version: 版本号（x.y.z 格式）
- description: 功能描述
- trigger.type: 触发类型 (keyword/prefix/regex/event)
- trigger.pattern: 匹配模式
- response.type: 响应类型 (text/markdown/json/template)
- response.template: 响应模板
- actions: 执行动作列表
- config: 配置项

## 用户需求：
{user_query}

请生成 YAML 配置（只输出 YAML，不要其他内容）："""

    # Fallback 模板
    FALLBACK_TEMPLATES = {
        "weather": {
            "name": "weather-query",
            "trigger_type": "keyword",
            "trigger_pattern": "天气",
            "response_type": "template",
            "response_template": "今天{{city}}的天气是{{weather}}，温度{{temp}}度"
        },
        "reminder": {
            "name": "reminder",
            "trigger_type": "prefix",
            "trigger_pattern": "/提醒",
            "response_type": "template",
            "response_template": "已设置提醒：{{time}}，内容：{{content}}"
        },
        "translate": {
            "name": "translator",
            "trigger_type": "keyword",
            "trigger_pattern": "翻译",
            "response_type": "template",
            "response_template": "原文：{{text}}\n翻译：{{translated}}"
        },
        "search": {
            "name": "search",
            "trigger_type": "keyword",
            "trigger_pattern": "搜索",
            "response_type": "markdown",
            "response_template": "搜索结果：{{query}}\n\n{{results}}"
        },
        "calculator": {
            "name": "calculator",
            "trigger_type": "regex",
            "trigger_pattern": "^[0-9+\\-*/(). ]+$",
            "response_type": "template",
            "response_template": "{{expression}} = {{result}}"
        }
    }

    def __init__(self, llm_client=None):
        """
        初始化

        Args:
            llm_client: LLM 客户端，如果为 None 则使用 fallback 模式
        """
        self.llm_client = llm_client

    def generate(self, user_query: str) -> GeneratedSkill:
        """
        根据用户需求生成 Skill 配置

        Args:
            user_query: 用户自然语言描述

        Returns:
            GeneratedSkill: 生成的 Skill 对象
        """
        # 尝试使用 LLM
        if self.llm_client:
            try:
                return self._generate_with_llm(user_query)
            except Exception as _exc:
                logger.debug("Ignored error in skills/skill_builder/ai_describer.py:109: %s", _exc)

        # Fallback 到模板
        return self._generate_with_template(user_query)

    def _generate_with_llm(self, user_query: str) -> GeneratedSkill:
        """使用 LLM 生成"""
        prompt = self.PROMPT_TEMPLATE.format(user_query=user_query)

        response = self.llm_client.chat.completions.create(
            model="claude-3-5-sonnet-20241022",
            messages=[
                {"role": "system", "content": "你是一个专业的 Skill 配置专家，擅长生成 YAML 格式的配置文件。"},
                {"role": "user", "content": prompt}
            ],
            temperature=0.7,
            max_tokens=2000,
        )

        yaml_content = self._extract_yaml(response.choices[0].message.content)
        data = yaml.safe_load(yaml_content)

        return GeneratedSkill(
            name=data.get("name", "my-skill"),
            description=data.get("description", ""),
            yaml_content=yaml_content,
            trigger_type=data.get("trigger", {}).get("type", "keyword"),
            trigger_pattern=data.get("trigger", {}).get("pattern", ""),
            response_type=data.get("response", {}).get("type", "template"),
            response_template=data.get("response", {}).get("template", "")
        )

    def _generate_with_template(self, user_query: str) -> GeneratedSkill:
        """使用模板生成"""
        query_lower = user_query.lower()

        # 匹配关键词 - 支持中英文
        matched_template = None
        for keyword, template in self.FALLBACK_TEMPLATES.items():
            # 检查关键词是否在查询中（中文或英文）
            if keyword in query_lower:
                matched_template = template
                break
            # 也检查中文变体
            chinese_map = {
                "weather": "天气",
                "reminder": "提醒",
                "translate": "翻译",
                "search": "搜索",
                "calculator": "计算"
            }
            if keyword in chinese_map and chinese_map[keyword] in user_query:
                matched_template = template
                break

        if not matched_template:
            # 默认模板
            keywords = re.findall(r'[一-龥a-zA-Z]+', user_query)
            name = "-".join(keywords[:2]).lower() if keywords else "my-skill"
            name = re.sub(r'[^a-z0-9-]', '', name) or "my-skill"

            matched_template = {
                "name": name[:32],
                "trigger_type": "keyword",
                "trigger_pattern": keywords[0] if keywords else "hello",
                "response_type": "template",
                "response_template": f"收到您的请求：{{{{user_input}}}}"
            }

        # 生成 YAML
        yaml_content = f"""name: {matched_template['name']}
version: 1.0.0
description: {user_query}
trigger:
  type: {matched_template['trigger_type']}
  pattern: {matched_template['trigger_pattern']}
response:
  type: {matched_template['response_type']}
  template: |
    {matched_template['response_template']}
"""

        return GeneratedSkill(
            name=matched_template['name'],
            description=user_query,
            yaml_content=yaml_content,
            trigger_type=matched_template['trigger_type'],
            trigger_pattern=matched_template['trigger_pattern'],
            response_type=matched_template['response_type'],
            response_template=matched_template['response_template']
        )

    def _extract_yaml(self, content: str) -> str:
        """从 LLM 输出中提取 YAML 部分"""
        # 尝试找到 ```yaml ``` 包裹的内容
        yaml_block_match = re.search(r'```yaml\n(.*?)```', content, re.DOTALL)
        if yaml_block_match:
            return yaml_block_match.group(1).strip()

        # 尝试找到 ``` ``` 包裹的内容
        code_block_match = re.search(r'```\n(.*?)```', content, re.DOTALL)
        if code_block_match:
            return code_block_match.group(1).strip()

        # 如果没有代码块，返回整个内容
        return content.strip()

    def generate_from_conversation(self, conversation_history: List[Dict[str, str]]) -> GeneratedSkill:
        """
        基于对话历史生成 Skill

        Args:
            conversation_history: 对话历史 [{"role": "user/assistant", "content": "..."}, ...]

        Returns:
            GeneratedSkill: 生成的 Skill 对象
        """
        # 构建对话上下文
        context = self._build_conversation_context(conversation_history)

        prompt = f"""根据以下对话历史，生成最终的 Skill YAML 配置：

{context}

请生成完整的 YAML 配置："""

        # 尝试使用 LLM
        if self.llm_client:
            try:
                response = self.llm_client.chat.completions.create(
                    model="claude-3-5-sonnet-20241022",
                    messages=[
                        {"role": "system", "content": "你是一个专业的 Skill 配置专家。"},
                        {"role": "user", "content": prompt}
                    ],
                    temperature=0.3,
                    max_tokens=2000,
                )

                yaml_content = self._extract_yaml(response.choices[0].message.content)
                data = yaml.safe_load(yaml_content)

                return GeneratedSkill(
                    name=data.get("name", "my-skill"),
                    description=data.get("description", ""),
                    yaml_content=yaml_content,
                    trigger_type=data.get("trigger", {}).get("type", "keyword"),
                    trigger_pattern=data.get("trigger", {}).get("pattern", ""),
                    response_type=data.get("response", {}).get("type", "template"),
                    response_template=data.get("response", {}).get("template", "")
                )
            except Exception as _exc:
                logger.debug("Ignored error in skills/skill_builder/ai_describer.py:261: %s", _exc)

        # Fallback
        return self._generate_with_template("从对话生成")

    def _build_conversation_context(self, history: List[Dict[str, str]]) -> str:
        """构建对话上下文"""
        lines = []
        for msg in history:
            role = "用户" if msg.get("role") == "user" else "助手"
            lines.append(f"{role}: {msg.get('content', '')}")
        return "\n".join(lines)
