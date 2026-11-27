"""
Skill Editor - Skill 可视化编辑器

提供基于表单的 YAML 编辑界面，支持实时预览、字段验证和保存功能。
"""

from typing import Dict, Any, List, Optional, Tuple
from dataclasses import dataclass, field
from enum import Enum


class TriggerType(Enum):
    """触发类型"""
    KEYWORD = "keyword"
    PREFIX = "prefix"
    REGEX = "regex"
    EVENT = "event"


class ResponseType(Enum):
    """响应类型"""
    TEXT = "text"
    MARKDOWN = "markdown"
    JSON = "json"
    HTML = "html"
    TEMPLATE = "template"


class ActionType(Enum):
    """动作类型"""
    HTTP = "http"
    PYTHON = "python"
    TRANSFORM = "transform"
    STORAGE = "storage"
    LLM = "llm"


@dataclass
class Action:
    """执行动作"""
    action_type: ActionType
    params: Dict[str, Any] = field(default_factory=dict)
    on_error: str = "continue"  # continue, stop, fallback


@dataclass
class SkillConfig:
    """Skill 配置"""
    name: str = ""
    version: str = "1.0.0"
    description: str = ""
    trigger_type: TriggerType = TriggerType.KEYWORD
    trigger_pattern: str = ""
    trigger_case_sensitive: bool = False
    response_type: ResponseType = ResponseType.TEMPLATE
    response_template: str = ""
    response_fallback: str = ""
    actions: List[Action] = field(default_factory=list)
    config_timeout: int = 30
    config_retry: int = 0
    config_sandbox: bool = True

    def to_dict(self) -> Dict[str, Any]:
        """转换为字典"""
        return {
            "name": self.name,
            "version": self.version,
            "description": self.description,
            "trigger": {
                "type": self.trigger_type.value,
                "pattern": self.trigger_pattern,
                "caseSensitive": self.trigger_case_sensitive
            },
            "response": {
                "type": self.response_type.value,
                "template": self.response_template,
                "fallback": self.response_fallback
            },
            "actions": [
                {
                    "type": a.action_type.value,
                    "params": a.params,
                    "onError": a.on_error
                } for a in self.actions
            ],
            "config": {
                "timeout": self.config_timeout,
                "retry": self.config_retry,
                "sandbox": self.config_sandbox
            }
        }


class SkillEditor:
    """Skill 编辑器"""

    def __init__(self):
        self.config = SkillConfig()
        self.errors: List[str] = []

    def update_field(self, field_path: str, value: Any) -> bool:
        """更新字段"""
        try:
            if field_path == "name":
                self.config.name = value
            elif field_path == "version":
                self.config.version = value
            elif field_path == "description":
                self.config.description = value
            elif field_path == "trigger_type":
                self.config.trigger_type = TriggerType(value)
            elif field_path == "trigger_pattern":
                self.config.trigger_pattern = value
            elif field_path == "trigger_case_sensitive":
                self.config.trigger_case_sensitive = value
            elif field_path == "response_type":
                self.config.response_type = ResponseType(value)
            elif field_path == "response_template":
                self.config.response_template = value
            elif field_path == "response_fallback":
                self.config.response_fallback = value
            elif field_path == "timeout":
                self.config.config_timeout = value
            elif field_path == "retry":
                self.config.config_retry = value
            elif field_path == "sandbox":
                self.config.config_sandbox = value

            self.errors = []
            return True
        except Exception as e:
            self.errors.append(str(e))
            return False

    def add_action(self, action_type: ActionType, params: Optional[Dict[str, Any]] = None) -> bool:
        """添加动作"""
        try:
            action = Action(
                action_type=action_type,
                params=params or {}
            )
            self.config.actions.append(action)
            return True
        except Exception as e:
            self.errors.append(str(e))
            return False

    def remove_action(self, index: int) -> bool:
        """移除动作"""
        if 0 <= index < len(self.config.actions):
            self.config.actions.pop(index)
            return True
        return False

    def validate(self) -> Tuple[bool, List[str]]:
        """验证配置"""
        errors = []

        if not self.config.name:
            errors.append("名称不能为空")
        elif not self._is_valid_name(self.config.name):
            errors.append("名称只能包含小写字母、数字和连字符，且以字母开头")

        if not self.config.version:
            errors.append("版本号不能为空")
        elif not self._is_valid_version(self.config.version):
            errors.append("版本号格式应为 x.y.z")

        if not self.config.trigger_pattern:
            errors.append("触发模式不能为空")

        if not self.config.response_template:
            errors.append("响应模板不能为空")

        return len(errors) == 0, errors

    def _is_valid_name(self, name: str) -> bool:
        """验证名称格式"""
        import re
        return bool(re.match(r'^[a-z][a-z0-9-]*$', name))

    def _is_valid_version(self, version: str) -> bool:
        """验证版本格式"""
        import re
        return bool(re.match(r'^\d+\.\d+\.\d+$', version))

    def get_yaml(self) -> str:
        """生成 YAML"""
        import yaml
        return yaml.dump(self.config.to_dict(), allow_unicode=True, default_flow_style=False)

    def load_from_yaml(self, yaml_content: str) -> bool:
        """从 YAML 加载"""
        import yaml
        try:
            data = yaml.safe_load(yaml_content)
            if not data:
                return False

            self.config.name = data.get("name", "")
            self.config.version = data.get("version", "1.0.0")
            self.config.description = data.get("description", "")

            trigger = data.get("trigger", {})
            self.config.trigger_type = TriggerType(trigger.get("type", "keyword"))
            self.config.trigger_pattern = trigger.get("pattern", "")
            self.config.trigger_case_sensitive = trigger.get("caseSensitive", False)

            response = data.get("response", {})
            self.config.response_type = ResponseType(response.get("type", "template"))
            self.config.response_template = response.get("template", "")
            self.config.response_fallback = response.get("fallback", "")

            self.config.actions = []
            for a in data.get("actions", []):
                action = Action(
                    action_type=ActionType(a.get("type", "http")),
                    params=a.get("params", {}),
                    on_error=a.get("onError", "continue")
                )
                self.config.actions.append(action)

            config = data.get("config", {})
            self.config.config_timeout = config.get("timeout", 30)
            self.config.config_retry = config.get("retry", 0)
            self.config.config_sandbox = config.get("sandbox", True)

            return True
        except Exception as e:
            self.errors.append(str(e))
            return False

    def new_skill(self):
        """新建 Skill"""
        self.config = SkillConfig()
        self.errors = []
