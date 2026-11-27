"""插件清单模型：plugin.yaml 的结构定义与校验。"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, field_validator

SDK_API_VERSION = "1.0"          # 宿主与插件之间的协议版本
_NAME_RE = re.compile(r"^[a-z][a-z0-9\-]{1,63}$")     # PEP 503 风格包名


class Permission(BaseModel):
    """声明式权限。"""
    name: str                     # filesystem.read / network.http / storage.write ...
    scope: str = "*"              # 具体范围，如路径前缀或域名
    reason: str = ""              # 面向用户的说明（安装时必须展示）


class ToolSpec(BaseModel):
    """工具规范。"""
    name: str
    description: str = ""
    parameters: Dict[str, Any] = Field(default_factory=dict)   # JSON Schema
    returns: Optional[Dict[str, Any]] = None
    dangerous: bool = False        # 需要用户确认才执行


class UIExtensionSpec(BaseModel):
    """UI 扩展规范。"""
    point: str                     # 菜单 / 设置页 / 结果面板 ...
    title: str = ""
    entry: str = "index.html"      # 相对插件包的前端资源路径
    placement: str = "panel"


class Manifest(BaseModel):
    """plugin.yaml 对应的模型。"""
    name: str
    version: str = "0.1.0"
    sdk_api: str = f">={SDK_API_VERSION}"
    description: str = ""
    author: str = ""
    homepage: str = ""
    license: str = "MIT"
    entry: str = "plugin:Plugin"          # module:ClassName
    python_requires: str = ">=3.10"
    permissions: List[Permission] = Field(default_factory=list)
    tools: List[ToolSpec] = Field(default_factory=list)
    ui_extensions: List[UIExtensionSpec] = Field(default_factory=list)
    hooks: List[str] = Field(default_factory=list)     # 订阅的事件
    settings_schema: Dict[str, Any] = Field(default_factory=dict)

    @field_validator("name")
    @classmethod
    def _valid_name(cls, v: str) -> str:
        if not _NAME_RE.match(v):
            raise ValueError("插件名必须是小写字母开头、仅含小写字母/数字/连字符，长度 2-64")
        return v

    @field_validator("entry")
    @classmethod
    def _valid_entry(cls, v: str) -> str:
        if ":" not in v:
            raise ValueError("entry 必须是 'module:ClassName' 形式")
        return v

    @classmethod
    def from_yaml(cls, path: str) -> "Manifest":
        """从 YAML 文件加载清单。"""
        import yaml
        with open(path, "r", encoding="utf-8") as fh:
            return cls.model_validate(yaml.safe_load(fh))

    def permission_names(self) -> List[str]:
        """获取权限名称列表。"""
        return [p.name for p in self.permissions]
