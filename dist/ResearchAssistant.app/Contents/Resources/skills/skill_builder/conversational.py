"""
Conversational Extractor - 对话式 Skill 提取

通过多轮对话逐步引导用户完善 Skill 配置。
"""

import re
import yaml
from typing import Dict, Any, List, Optional, Callable
from dataclasses import dataclass, field
from enum import Enum
from datetime import datetime


class ConversationState(Enum):
    """对话状态"""
    GREETING = "greeting"
    COLLECT_NAME = "collect_name"
    COLLECT_TRIGGER = "collect_trigger"
    COLLECT_RESPONSE = "collect_response"
    COLLECT_ACTIONS = "collect_actions"
    CONFIRM = "confirm"
    COMPLETED = "completed"


@dataclass
class SkillContext:
    """Skill 上下文"""
    name: str = ""
    version: str = "1.0.0"
    description: str = ""
    trigger_type: str = "keyword"
    trigger_pattern: str = ""
    trigger_case_sensitive: bool = False
    response_type: str = "template"
    response_template: str = ""
    response_fallback: str = ""
    actions: List[Dict] = field(default_factory=list)
    config: Dict = field(default_factory=lambda: {"timeout": 30, "retry": 0, "sandbox": True})

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "description": self.description,
            "trigger": {
                "type": self.trigger_type,
                "pattern": self.trigger_pattern,
                "caseSensitive": self.trigger_case_sensitive
            },
            "response": {
                "type": self.response_type,
                "template": self.response_template,
                "fallback": self.response_fallback
            },
            "actions": self.actions,
            "config": self.config
        }

    def to_yaml(self) -> str:
        return yaml.dump(self.to_dict(), allow_unicode=True, default_flow_style=False)


@dataclass
class Message:
    """对话消息"""
    role: str  # "user" or "assistant"
    content: str
    state: ConversationState
    suggestions: List[str] = field(default_factory=list)
    timestamp: float = field(default_factory=lambda: datetime.now().timestamp())


class ConversationalExtractor:
    """对话式提取器"""

    # 系统提示
    SYSTEM_PROMPTS = {
        ConversationState.GREETING: """你是一个友好的 Skill 创建助手。用户想要创建一个自定义的 Skill，你需要通过对话帮助用户完成配置。

你的任务是：
1. 友好地问候用户
2. 询问用户想要创建什么类型的 Skill
3. 引导用户逐步完善配置

请用简洁友好的语言回复，每次只问一个关键问题。""",

        ConversationState.COLLECT_NAME: """用户已经表达了想要创建的 Skill 类型。现在你需要：
1. 询问 Skill 的名称（用于唯一标识）
2. 确认功能描述

名称规则：小写字母、数字、连字符，例如 "weather-query"

请询问名称并给出示例。""",

        ConversationState.COLLECT_TRIGGER: """用户已经提供了名称和描述。现在你需要确定触发方式：
1. 关键词触发 - 用户说出特定词时触发
2. 命令前缀 - 用户输入特定命令时触发（如 /weather）
3. 正则表达式 - 更灵活的匹配模式
4. 事件触发 - 特定事件发生时触发

请询问用户想要哪种触发方式。""",

        ConversationState.COLLECT_RESPONSE: """用户已经选择了触发方式。现在你需要确定响应格式：
1. 纯文本 - 简单文本回复
2. Markdown - 支持富文本格式
3. JSON - 结构化数据返回
4. 模板 - 使用模板引擎，支持变量替换

请询问用户想要哪种响应格式。""",

        ConversationState.COLLECT_ACTIONS: """用户已经配置了基本的响应。现在你可以询问是否需要添加执行动作：
- HTTP 请求 - 调用外部 API
- Python 脚本 - 执行自定义逻辑
- 数据转换 - 处理和转换数据

如果用户不需要额外动作，直接进入确认环节。""",

        ConversationState.CONFIRM: """现在展示收集到的配置，确认是否正确。""",
    }

    def __init__(self):
        self.sessions: Dict[str, SkillContext] = {}
        self.message_history: Dict[str, List[Message]] = {}

    def create_session(self, session_id: str) -> Dict[str, Any]:
        """创建新会话"""
        self.sessions[session_id] = SkillContext()
        self.message_history[session_id] = []

        # 初始消息
        initial_message = Message(
            role="assistant",
            content=self._get_greeting_message(),
            state=ConversationState.GREETING,
            suggestions=["创建一个天气查询 Skill", "创建一个提醒工具", "创建一个翻译助手"]
        )
        self.message_history[session_id].append(initial_message)

        return {
            "session_id": session_id,
            "state": ConversationState.GREETING.value,
            "message": initial_message.content,
            "suggestions": initial_message.suggestions
        }

    def _get_greeting_message(self) -> str:
        return """你好！我是 Skill 创建助手。

我可以帮助你创建一个自定义的 Skill，通过对话的方式逐步完善配置。

请告诉我你想要创建什么类型的 Skill？例如：
- "我想创建一个查询天气的 Skill"
- "我需要一个定时提醒的工具"
- "帮我做一个翻译助手"

选择一个你想做的，或者直接告诉我你的需求！"""

    def process_message(self, session_id: str, user_message: str) -> Dict[str, Any]:
        """处理用户消息"""

        if session_id not in self.sessions:
            return self.create_session(session_id)

        context = self.sessions[session_id]
        history = self.message_history[session_id]

        # 获取当前状态
        current_state = self._determine_state(context, history)

        # 记录用户消息
        history.append(Message(
            role="user",
            content=user_message,
            state=current_state
        ))

        # 解析用户输入，更新上下文
        self._update_context(context, current_state, user_message)

        # 确定下一状态
        next_state = self._get_next_state(context, current_state)

        # 生成助手回复
        assistant_reply = self._generate_reply(context, current_state, next_state, user_message)

        # 记录助手消息
        history.append(Message(
            role="assistant",
            content=assistant_reply["message"],
            state=next_state,
            suggestions=assistant_reply.get("suggestions", [])
        ))

        result = {
            "session_id": session_id,
            "state": next_state.value,
            "message": assistant_reply["message"],
            "suggestions": assistant_reply.get("suggestions", []),
            "completed": next_state == ConversationState.COMPLETED
        }

        if next_state == ConversationState.COMPLETED:
            result["context"] = context.to_dict()
            result["yaml"] = context.to_yaml()

        return result

    def _determine_state(self, context: SkillContext, history: List[Message]) -> ConversationState:
        """确定当前状态"""
        if not context.name:
            return ConversationState.COLLECT_NAME
        elif not context.trigger_pattern:
            return ConversationState.COLLECT_TRIGGER
        elif not context.response_template:
            return ConversationState.COLLECT_RESPONSE
        elif len(context.actions) < 3:
            return ConversationState.COLLECT_ACTIONS
        else:
            return ConversationState.CONFIRM

    def _update_context(self, context: SkillContext, state: ConversationState, user_message: str):
        """更新上下文"""
        msg_lower = user_message.lower()

        if state in [ConversationState.GREETING, ConversationState.COLLECT_NAME]:
            # 提取或设置名称
            name_match = re.search(r'name[:\s]+([a-z][a-z0-9-]*)', msg_lower)
            if name_match:
                context.name = name_match.group(1)
            else:
                context.description = user_message
                words = user_message.split()[:2]
                name = "-".join(words).lower()
                name = "".join(c if c.isalnum() or c == '-' else '' for c in name)
                if not context.name:
                    context.name = name[:32] or "my-skill"

        elif state == ConversationState.COLLECT_TRIGGER:
            # 解析触发方式
            if any(kw in msg_lower for kw in ["关键词", "keyword", "触发"]):
                context.trigger_type = "keyword"
            elif any(kw in msg_lower for kw in ["命令", "prefix", "/"]):
                context.trigger_type = "prefix"
            elif any(kw in msg_lower for kw in ["正则", "regex"]):
                context.trigger_type = "regex"
            elif any(kw in msg_lower for kw in ["事件", "event"]):
                context.trigger_type = "event"

            # 提取触发词
            patterns = re.findall(r'["\']?([^"\'\s,，]+)["\']?', user_message)
            if patterns:
                context.trigger_pattern = patterns[0]

        elif state == ConversationState.COLLECT_RESPONSE:
            # 解析响应类型
            if any(kw in msg_lower for kw in ["纯文本", "text"]):
                context.response_type = "text"
            elif any(kw in msg_lower for kw in ["markdown", "md"]):
                context.response_type = "markdown"
            elif any(kw in msg_lower for kw in ["json"]):
                context.response_type = "json"
            else:
                context.response_type = "template"

            context.response_template = user_message

        elif state == ConversationState.COLLECT_ACTIONS:
            if any(kw in msg_lower for kw in ["不需要", "没有", "不用", "no"]):
                pass
            elif "http" in msg_lower or "请求" in msg_lower:
                context.actions.append({
                    "type": "http",
                    "params": {"url": "https://api.example.com"}
                })
            elif "python" in msg_lower or "脚本" in msg_lower:
                context.actions.append({
                    "type": "python",
                    "params": {"code": "# Python code here"}
                })

        elif state == ConversationState.CONFIRM:
            if any(kw in msg_lower for kw in ["确认", "生成", "yes", "是", "好", "确定"]):
                context.version = "1.0.0"

    def _get_next_state(self, context: SkillContext, current_state: ConversationState) -> ConversationState:
        """获取下一状态"""
        state_map = {
            ConversationState.GREETING: ConversationState.COLLECT_NAME,
            ConversationState.COLLECT_NAME: ConversationState.COLLECT_TRIGGER,
            ConversationState.COLLECT_TRIGGER: ConversationState.COLLECT_RESPONSE,
            ConversationState.COLLECT_ACTIONS: ConversationState.CONFIRM,
            ConversationState.CONFIRM: ConversationState.COMPLETED,
        }
        return state_map.get(current_state, ConversationState.COMPLETED)

    def _generate_reply(self, context: SkillContext, current_state: ConversationState,
                       next_state: ConversationState, user_message: str) -> Dict[str, Any]:
        """生成回复"""

        if next_state == ConversationState.COMPLETED:
            return {
                "message": f"""太好了！你的 Skill 已经配置完成！

以下是生成的 YAML 配置：

```
{context.to_yaml()}
```

你可以：
- 说"确认生成"完成创建
- 说"修改 XXX"来调整配置
- 说"重新开始"创建新的 Skill""",
                "suggestions": ["确认生成", "修改触发词", "重新开始"]
            }

        replies = {
            ConversationState.COLLECT_NAME: f"""好的，你想创建一个 **{context.description[:20] if context.description else '...'}** 的 Skill。

请问这个 Skill 的名称是什么？（小写字母、数字、连字符）
例如：`weather-query`、`reminder-bot`""",

            ConversationState.COLLECT_TRIGGER: f"""好的，名称设为 **「{context.name}」**。

现在告诉我，用户说什么时触发这个 Skill？
- 关键词：如"天气"
- 命令：如 `/weather`
- 正则：更复杂的匹配模式

请告诉我你的触发方式。""",

            ConversationState.COLLECT_RESPONSE: f"""明白了，触发方式是 **{context.trigger_type}**，匹配词是 **「{context.trigger_pattern}」**。

接下来，用户触发后，你希望如何回复？
- 纯文本：简单直接的回答
- Markdown：支持加粗、链接等格式
- 模板：可以使用变量，如 `{{.user_input}}`

请告诉我你想要的形式。""",

            ConversationState.COLLECT_ACTIONS: f"""好的，响应方式已配置为 **{context.response_type}**。

{('目前已添加的动作: ' + ', '.join(a['type'] for a in context.actions)) if context.actions else ''}

需要我添加执行动作吗？
如果不需要，直接说"不需要"即可。""",

            ConversationState.CONFIRM: f"""请确认以下配置是否正确：

**名称**: {context.name}
**描述**: {context.description}
**触发方式**: {context.trigger_type} - {context.trigger_pattern}
**响应类型**: {context.response_type}

请确认是否正确，或者告诉我需要修改的部分。"""
        }

        return {
            "message": replies.get(next_state, "请继续告诉我更多信息。"),
            "suggestions": []
        }

    def get_session(self, session_id: str) -> Optional[Dict[str, Any]]:
        """获取会话"""
        if session_id not in self.sessions:
            return None

        context = self.sessions[session_id]
        history = self.message_history[session_id]

        return {
            "session_id": session_id,
            "context": context.to_dict(),
            "history": [{"role": m.role, "content": m.content} for m in history]
        }

    def reset_session(self, session_id: str) -> bool:
        """重置会话"""
        if session_id in self.sessions:
            del self.sessions[session_id]
            del self.message_history[session_id]
            return True
        return False


# 全局实例
_conversational_extractor = None


def get_conversational_extractor() -> ConversationalExtractor:
    """获取对话提取器实例"""
    global _conversational_extractor
    if _conversational_extractor is None:
        _conversational_extractor = ConversationalExtractor()
    return _conversational_extractor
