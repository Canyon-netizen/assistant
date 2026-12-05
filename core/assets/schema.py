"""统一资产契约与有界、安全的内容解析。"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from typing import Literal

import yaml

ASSET_SCHEMA_VERSION = 1
MAX_ASSET_BYTES = 512 * 1024


class AssetError(ValueError):
    pass


class AssetValidationError(AssetError):
    pass


class AssetSecurityError(AssetError):
    pass


class AssetConflictError(AssetError):
    pass


@dataclass
class AssetPermissions:
    execution_kind: Literal['prompt_instruction', 'workflow_dag', 'declarative_tool']
    requires_network: bool = False
    requires_write: bool = False
    allowed_tools: list[str] = field(default_factory=list)
    risk_level: Literal['low', 'medium', 'high'] = 'low'


@dataclass
class AssetPackage:
    asset_id: str
    kind: Literal['skill', 'workflow']
    name: str
    schema_version: int = 1
    version: str = '1.0.0'
    description: str = ''
    source_format: str = 'nexus_canonical'
    source_origin: str = ''
    license: str = ''
    tags: list[str] = field(default_factory=list)
    dependencies: list[dict] = field(default_factory=list)
    permissions: dict = field(default_factory=dict)
    params: dict = field(default_factory=dict)
    body: str = ''
    steps: list[dict] = field(default_factory=list)
    examples: list[dict] = field(default_factory=list)
    lifecycle_state: Literal['draft', 'validated', 'published'] = 'draft'
    enabled: bool = False
    authorized: bool = False
    validation_receipt: dict = field(default_factory=dict)
    loss_disclosure: list[str] = field(default_factory=list)
    content_sha256: str = ''
    created_at: str = ''
    updated_at: str = ''

    def __post_init__(self):
        validate_asset_id(self.asset_id)
        if self.kind not in ('skill', 'workflow') or self.schema_version != 1:
            raise AssetValidationError('资产类型或版本无效')
        if not self.permissions:
            self.permissions = asdict(AssetPermissions(
                'prompt_instruction' if self.kind == 'skill' else 'workflow_dag'))


def validate_asset_id(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r'[a-zA-Z][a-zA-Z0-9_-]{0,79}', value):
        raise AssetValidationError('资产 ID 须为英文字母开头的安全 slug，最长 80 字符')
    return value


def canonical_asset_hash(data: dict) -> str:
    excluded = {'content_sha256', 'created_at', 'updated_at', 'lifecycle_state',
                'enabled', 'authorized', 'validation_receipt'}
    try:
        raw = json.dumps({k: v for k, v in data.items() if k not in excluded},
                         sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
    except (ValueError, TypeError) as exc:
        raise AssetValidationError('资产不是有效 JSON') from exc
    return hashlib.sha256(raw.encode()).hexdigest()


SECRET_PATTERNS = {
    'OpenAI 密钥': r'(?<![A-Za-z0-9_-])sk-[A-Za-z0-9_-]{12,}',
    'GitHub 密钥': r'(?<![A-Za-z0-9_-])gh[pousr]_[A-Za-z0-9_]{8,}',
    'Bearer 凭证': r'(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}',
    '私钥': r'-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)',
    'API 凭证': r'''(?i)\b["']?(?:api[_-]?key|access[_-]?token|password|secret)["']?\s*[:=]\s*["']?[^\s"',}]{4,}''',
}


def scan_asset_secrets(text: str) -> list[str]:
    return [name for name, pattern in SECRET_PATTERNS.items() if re.search(pattern, text)]


def redact_secrets(text: str) -> str:
    for pattern in SECRET_PATTERNS.values():
        text = re.sub(pattern, '[REDACTED]', text)
    return text


def preflight_yaml_safe(source: str) -> None:
    if not isinstance(source, str) or len(source.encode()) > MAX_ASSET_BYTES:
        raise AssetSecurityError('资产超过 512 KiB')
    depth = 0
    try:
        for count, event in enumerate(yaml.parse(source), 1):
            if count > 4000 or isinstance(event, yaml.AliasEvent):
                raise AssetSecurityError('YAML alias 或事件数超限')
            if isinstance(event, (yaml.MappingStartEvent, yaml.SequenceStartEvent)):
                depth += 1
                if depth > 24:
                    raise AssetSecurityError('YAML 嵌套超过 24 层')
            elif isinstance(event, (yaml.MappingEndEvent, yaml.SequenceEndEvent)):
                depth -= 1
    except yaml.YAMLError as exc:
        raise AssetValidationError('YAML 格式无效') from exc


def load_safe(text):
    preflight_yaml_safe(text)
    try:
        from workflows.definitions import _UniqueLoader
        return yaml.load(text, Loader=_UniqueLoader)
    except (ValueError, yaml.YAMLError) as exc:
        raise AssetValidationError(str(exc)) from exc
