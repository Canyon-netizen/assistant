# Skill 开发指南

## 30 秒版本

```bash
assistant skill new hello-world --template basic
cd ~/.config/assistant/skills/hello-world
$EDITOR skill.py            # 实现 run()
assistant skill test .      # 本地测试
assistant skill link .      # 链接到运行环境
```

## 目录结构

```
my-skill/
├── manifest.json      # 必需：元数据 + 参数 schema
├── skill.py           # 必需：实现入口
├── requirements.txt   # 可选：额外依赖（会提示用户安装）
├── tests/             # 可选：测试
│   └── test_skill.py
└── README.md          # 可选：展示在市场的说明
```

## manifest.json

```json
{
  "name": "hello-world",
  "version": "1.0.0",
  "display_name": "打招呼",
  "description": "把输入的名字拼成一句问候，用于演示最小 Skill 结构",
  "author": "your-name",
  "license": "Apache-2.0",
  "entrypoint": "skill:HelloWorldSkill",
  "runtime": {"python": ">=3.10"},
  "timeout_seconds": 10,
  "permissions": [],
  "parameters": {
    "type": "object",
    "properties": {
      "name": {"type": "string", "description": "要问候的名字", "maxLength": 64},
      "language": {"type": "string", "enum": ["zh", "en"], "default": "zh"}
    },
    "required": ["name"],
    "additionalProperties": false
  },
  "returns": {
    "type": "object",
    "properties": {
      "greeting": {"type": "string"}
    }
  }
}
```

要点：

- `permissions` 必须显式声明（`network`、`filesystem:read`、`exec` 等），
  未声明的能力在运行时会直接拒绝
- `timeout_seconds` 建议 ≤ 30；长任务用 Workflow 而不是 Skill
- `parameters` 使用标准 JSON Schema，模型会据此生成调用参数

## skill.py

```python
from assistant_sdk import Skill, SkillContext, SkillError


class HelloWorldSkill(Skill):
    """最小 Skill：无副作用、无网络、可安全自动批准。"""

    name = "hello-world"

    def run(self, ctx: SkillContext, name: str, language: str = "zh") -> dict:
        # 参数已由 SDK 按 manifest 校验，这里无需重复检查类型
        if language == "zh":
            greeting = f"你好，{name}！很高兴见到你。"
        else:
            greeting = f"Hello, {name}! Nice to meet you."

        # 结构化日志会进入统一日志，便于排查
        ctx.log.info("greeted", extra={"name_len": len(name)})
        return {"greeting": greeting}

    def dry_run(self, ctx: SkillContext, **params) -> str:
        """可选：返回人类可读的预演说明，UI 在确认弹窗里展示。"""
        return f"将对 {params['name']} 使用 {params.get('language', 'zh')} 问候"
```

## 生命周期

```mermaid
sequenceDiagram
    participant M as 模型
    participant R as SkillRegistry
    participant S as 沙箱
    M->>R: tool_call(name, params)
    R->>R: schema 校验 + 权限检查
    R->>S: 需要沙箱? -> 启动受限进程
    S->>S: run(ctx, **params)
    S-->>R: 结果或 SkillError
    R-->>M: 结构化结果（超长截断至 8K tokens）
```

要点：

1. **校验先于执行**：SDK 会用 JSON Schema 卡住非法参数，模型会收到错误并自我修正
2. **同步接口**：`run()` 必须是同步且可重入的；异步任务用 `ctx.spawn()`
3. **资源清理**：用 `ctx.tempdir()` 创建临时目录，退出时自动清理
4. **错误规范**：业务错误抛 `SkillError(code, message, hint)`，让模型能据此调整

```python
from assistant_sdk import SkillError

def run(self, ctx, url: str) -> dict:
    resp = ctx.http.get(url, timeout=10)          # 使用注入的 http 客户端
    if resp.status_code == 404:
        raise SkillError(
            code="not_found",
            message=f"资源不存在: {url}",
            hint="检查 URL 是否拼写正确，或先调用搜索接口获取有效链接",
        )
    resp.raise_for_status()
    return {"title": _extract_title(resp.text), "bytes": len(resp.content)}
```

## 测试

```python
# tests/test_skill.py
import pytest
from assistant_sdk.testing import SkillHarness

from skill import HelloWorldSkill


@pytest.fixture
def harness():
    return SkillHarness(HelloWorldSkill())


def test_basic(harness):
    result = harness.call(name="小明")
    assert result["greeting"].startswith("你好")


def test_language_en(harness):
    assert harness.call(name="Ada", language="en")["greeting"].startswith("Hello")


def test_invalid_params_rejected(harness):
    with pytest.raises(Exception):
        harness.call(name="x" * 200)          # 超出 maxLength
```

## 权限声明

| 权限 | 含义 | 审核要求 |
|------|------|----------|
| `network` | 可发起外部 HTTP 请求 | 需说明用途与域名 |
| `filesystem:read` | 读取用户指定文件 | 只能访问用户选择的路径 |
| `filesystem:write` | 写入文件 | 必须写入 `ctx.tempdir()` 或用户指定目录 |
| `exec` | 执行外部进程 | 需说明命令，默认每次调用弹窗确认 |
| `clipboard` | 读写剪贴板 | 需说明用途 |

## 发布

```bash
assistant skill pack .            # 生成 <name>-<version>.skill.tar.gz
assistant skill publish .         # 提交到市场（需登录）
```

发布前检查清单：

- [ ] `manifest.json` 通过 `assistant skill lint`
- [ ] 有 README：说明用途、示例调用、权限用途
- [ ] 测试覆盖主要分支，含错误路径
- [ ] 无硬编码密钥、无遥测、无未声明的网络请求
- [ ] 版本号遵循 semver，破坏性变更升 major

## 常见错误

| 报错 | 原因 | 修复 |
|------|------|------|
| `permission denied: network` | 未声明 `network` 权限 | 在 manifest 的 `permissions` 中声明 |
| `schema validation failed` | 参数与 JSON Schema 不符 | 对齐 `parameters` 与实现签名 |
| `timeout after 10s` | 超过 `timeout_seconds` | 优化实现或用 Workflow 拆分 |
| `SkillError` 被模型忽略 | hint 太模糊 | 在 hint 中给出明确的下一步动作 |
