# Agent 开发指南

## Agent / Workflow / Skill 的边界

| 维度 | Skill | Workflow | Agent |
|------|-------|----------|-------|
| 步骤 | 单步 | 预定义多步 | 由模型动态决定 |
| 确定性 | 高 | 高 | 低 |
| 适用 | 原子能力 | 固定流程 | 开放目标 |
| 成本可预测性 | 高 | 高 | 低（必须设预算） |

**判断标准**：如果你能提前写出步骤清单，用 Workflow；写不出才用 Agent。

## 最小示例

```python
from assistant_sdk import Agent, AgentContext, Tool, Budget

from .tools import fetch_issue, read_file, comment_on_issue


class RepoTriageAgent(Agent):
    name = "repo-triage"
    description = "读取 issue，定位相关代码，给出排查结论并留言"

    system_prompt = """你是一名资深维护者。目标是判断 issue 是否可复现、根因在哪。
规则：
- 先用 fetch_issue 读取内容，再决定读哪些文件
- 每次读文件都要说明理由
- 最多读 12 个文件；信息足够就停止
- 结论必须包含：复现步骤、可疑文件与行号、下一步建议
- 不确定时明确说"不确定"，不要编造"""

    tools = [fetch_issue, read_file, comment_on_issue]
    budget = Budget(max_turns=12, max_tokens=120_000, max_wall_seconds=300)


agent = RepoTriageAgent()
```

运行：

```bash
assistant agent run examples/agents/repo-triage --input "issue=1234"
assistant agent run ... --dry-run            # 只规划不执行工具
assistant agent trace <run-id>               # 查看每轮决策与工具调用
```

## 生命周期

```mermaid
sequenceDiagram
    participant U as 调用方
    participant A as AgentRuntime
    participant M as 模型
    participant T as ToolExecutor
    U->>A: run(input)
    loop 直到终止条件
        A->>M: [system, 目标, 历史, 工具定义]
        M-->>A: 文本 / tool_call[]
        alt 需要工具
            A->>A: 预算与白名单检查
            A->>T: 执行（含沙箱/确认）
            T-->>A: 结果（截断后）
        else 给出结论
            A-->>U: 最终答案 + 完整 trace
        end
    end
    A-->>U: 达到预算上限，返回部分结果
```

## 工具定义

```python
from assistant_sdk import Tool, ToolResult

fetch_issue = Tool(
    name="fetch_issue",
    description="读取指定 issue 的标题、正文与评论",
    parameters={
        "type": "object",
        "properties": {"issue_id": {"type": "integer", "minimum": 1}},
        "required": ["issue_id"],
        "additionalProperties": False,
    },
    requires=["network"],          # 权限声明，与 Skill 权限体系一致
    confirm=False,                 # 只读操作，无需确认
)


@fetch_issue.implementation
def _fetch_issue(ctx, issue_id: int) -> ToolResult:
    data = ctx.http.get(f"{ctx.config['repo_api']}/issues/{issue_id}", timeout=15).json()
    return ToolResult(
        content=f"# {data['title']}\n\n{data['body']}",
        metadata={"labels": data["labels"], "state": data["state"]},
    )
```

要点：

- `description` 要写"什么时候用"，模型靠它决策
- 参数用 JSON Schema，非法调用会被 SDK 拦截并回灌错误让模型自我修正
- 有副作用的工具（写文件、发消息）设 `confirm=True`，默认弹窗人工确认
- 返回值要做长度截断（默认 8K tokens），避免一次读大文件撑爆上下文

## 规划循环的四个约束

| 约束 | 字段 | 建议值 |
|------|------|--------|
| 最大轮数 | `max_turns` | 5-15，超过说明目标定义不清 |
| token 预算 | `max_tokens` | 单次任务 50K-200K |
| 墙钟时间 | `max_wall_seconds` | 60-600 |
| 工具白名单 | `tools` | 只给必需的工具，不要"顺手都给" |

达到任一上限时，运行时会：

1. 停止调用工具
2. 要求模型基于已有信息输出当前结论（"预算耗尽下的最优答案"）
3. 在结果里标记 `truncated: true` 与未完成的子目标

## 记忆的使用

```python
class MemoryAwareAgent(Agent):
    memory_scope = "project:assistant"     # 读取该项目下的记忆
    memory_write = True                    # 允许写回结论

    async def before_run(self, ctx: AgentContext) -> None:
        # 只注入与目标相关的记忆，避免上下文膨胀
        ctx.recall(query=ctx.input_summary, top_k=5)

    async def after_run(self, ctx: AgentContext, result) -> None:
        if result.confidence >= 0.8:
            ctx.remember(
                content=f"issue #{ctx.input['issue']} 根因: {result.root_cause}",
                tags=["triage", "resolved"],
                ttl_days=180,
            )
```

注意事项：

- 记忆写入要设 `ttl_days`，否则会无限膨胀
- 低置信度结论不要写入记忆，避免污染后续推理
- 记忆检索按 `top_k` 限制，并记录命中了哪些条目（trace 可查）

## RSI（递归自我改进）

Agent 支持把运行轨迹反馈给提示词优化器：

```python
rsi = RSIConfig(
    enabled=True,
    min_runs=20,                 # 至少积累 20 次运行再优化
    metric="human_accept_rate",  # 以人工采纳率为优化目标
    max_prompt_growth=0.2,       # 提示词最多增长 20%
)
```

规则：

- 只在指标有统计意义时才触发（避免小样本过拟合）
- 每次优化生成新提示词版本，保留旧版本以便回滚比较
- 优化结果必须人工 review 后才会成为默认
- 不得让 RSI 修改工具权限或预算上限（安全边界不可自改）

## 测试与评估

```python
# tests/test_repo_triage.py
import pytest
from assistant_sdk.testing import AgentHarness, FakeModel

from examples.agents.repo_triage import agent

FIXTURE = '''
{"issue": {"title": "保存配置后重启丢失", "body": "步骤: 1. 改超时 2. 重启 3. 恢复默认"},
 "files": {"app/config/store.py": "def save(cfg): ...\\n"}}
'''


@pytest.fixture
def harness():
    # FakeModel 按脚本回放决策，测试无需真实 API
    model = FakeModel(script=[
        {"tool": "fetch_issue", "args": {"issue_id": 1234}},
        {"tool": "read_file", "args": {"path": "app/config/store.py"}},
        {"text": "根因: save() 未写入 schema_version"},
    ])
    return AgentHarness(agent, model=model, fixtures=FIXTURE)


def test_reaches_conclusion(harness):
    result = harness.run(input={"issue": 1234})
    assert "schema_version" in result.answer
    assert result.turns <= 12
    assert not result.truncated


def test_stops_on_budget(harness):
    harness.model.script *= 50                 # 强制触发轮数上限
    result = harness.run(input={"issue": 1234})
    assert result.truncated is True
```

评估指标（每次 CI 跑基准集）：

| 指标 | 目标 | 说明 |
|------|------|------|
| 任务成功率 | ≥ 80% | 结论被人工判定为可用 |
| 平均轮数 | ≤ 8 | 过高说明提示词不清晰 |
| 工具调用错误率 | ≤ 5% | 参数错误/权限拒绝占比 |
| 成本 | ≤ $0.15/次 | 超预算需优化提示词或缩小工具集 |

## 安全清单

- [ ] 工具最小化：只注册完成任务所必需的工具
- [ ] 有副作用的工具全部 `confirm=True`
- [ ] 文件访问限制在允许的工作目录内
- [ ] 网络访问限制在声明的域名白名单
- [ ] 预算三要素（轮数/token/时间）全部设置
- [ ] 工具输出做长度截断与敏感信息过滤
- [ ] 完整 trace 落盘，可事后审计每一次工具调用
