# Workflow 开发指南

## 最小可运行示例

```yaml
name: ask-and-save
description: 问一个问题，把回答存到文件
params:
  question:
    type: string
    required: true
steps:
  - id: ask
    type: llm
    prompt: "${params.question}"
    model: claude-sonnet-4-5

  - id: save
    type: skill
    skill: filesystem-write
    args:
      path: "${env.HOME}/answer.md"
      content: "${steps.ask.output}"
```

运行：

```bash
assistant workflow run examples/workflows/ask-and-save.yaml \
  --param question="什么是 RAG？"
assistant workflow run ... --dry-run      # 只看执行计划，不实际调用
```

## 顶层字段

| 字段 | 必填 | 说明 |
|------|------|------|
| `name` | 是 | 唯一标识（小写+连字符） |
| `description` | 是 | 一句话说明，会展示在选择列表里 |
| `params` | 否 | 入参定义（JSON Schema 子集） |
| `env` | 否 | 需要的环境变量，缺失则提前报错 |
| `steps` | 是 | 步骤列表，按顺序执行 |
| `on_error` | 否 | 全局错误策略：`stop`（默认）/`continue`/`retry` |
| `schedule` | 否 | cron 表达式，例如 `"0 9 * * 1-5"` |
| `outputs` | 否 | 对外暴露的结果，供定时通知使用 |

## 步骤类型

```yaml
steps:
  # 1. 调用 Skill
  - id: search
    type: skill
    skill: arxiv-search
    args: {query: "${params.topic}", max_results: 20}
    with:
      timeout_seconds: 30
      retries: 2

  # 2. 调用模型
  - id: summarize
    type: llm
    model: claude-sonnet-4-5
    system: "你是科研助理，输出中文摘要。"
    prompt: |
      以下是今天的检索结果：
      ${steps.search.output | to_markdown}
      请按重要性挑出 5 篇并各写 2 句摘要。

  # 3. 条件分支
  - id: notify
    type: if
    condition: "${steps.summarize.usage.total_tokens} > 20000"
    then:
      - id: warn
        type: log
        level: warn
        message: "本次消耗较大: ${steps.summarize.usage.total_tokens} tokens"
    else:
      - id: quiet
        type: log
        level: info
        message: "消耗正常"

  # 4. 循环
  - id: each_paper
    type: foreach
    items: "${steps.search.output.results}"
    as: paper
    max_iterations: 10        # 必填，防止无限循环
    steps:
      - id: score
        type: skill
        skill: paper-score
        args: {title: "${paper.title}", abstract: "${paper.abstract}"}

  # 5. 人工确认（自动化流程中的人机协同）
  - id: confirm
    type: approval
    message: "即将把报告发布到团队频道，是否继续？"
    timeout_seconds: 3600
    default: reject

  # 6. 写文件 / 发通知
  - id: save
    type: skill
    skill: filesystem-write
    args:
      path: "${env.HOME}/digests/${params.date}.md"
      content: "${steps.summarize.output}"
```

## 表达式

`${...}` 内是受限表达式，只允许属性访问、下标、比较、逻辑运算与少量过滤器：

| 写法 | 含义 |
|------|------|
| `${params.topic}` | 入参 |
| `${steps.search.output.results[0].title}` | 上游步骤输出 |
| `${env.HOME}` | 环境变量（仅白名单变量） |
| `${item.name}` | foreach 当前元素 |
| `${steps.x.error.code}` | 上游错误信息 |
| `${value \| to_markdown}` | 过滤器：`to_markdown` / `to_json` / `truncate(2000)` / `strip_html` |

> 表达式**不能**调用任意函数或导入模块——需要复杂逻辑时写一个 Skill。

## 错误处理

```yaml
steps:
  - id: risky
    type: skill
    skill: http-fetch
    args: {url: "${params.url}"}
    with:
      retries: 3                 # 指数退避：1s / 2s / 4s
      retry_on: ["timeout", "5xx"]
      on_error: continue         # 失败也继续，错误写入 ${steps.risky.error}
      timeout_seconds: 20

  - id: fallback
    type: if
    condition: "${steps.risky.error != null}"
    then:
      - id: use_cache
        type: skill
        skill: filesystem-read
        args: {path: "cache/last-good.json"}
```

错误对象结构：

```json
{"code": "timeout", "message": "请求超时（20s）", "step_id": "risky", "attempts": 3}
```

## 调试

```bash
assistant workflow validate examples/workflows/daily-digest.yaml   # 静态校验
assistant workflow run <file> --dry-run                            # 打印执行计划
assistant workflow run <file> --param date=2026-09-20 --verbose     # 逐步日志
assistant workflow run <file> --resume-from <run-id>                # 从失败步骤续跑
assistant workflow runs                                            # 历史记录与耗时
assistant workflow graph <file> --output plan.mmd                   # 生成执行图
```

## 定时执行

```yaml
schedule: "0 9 * * 1-5"        # 工作日 09:00
timezone: Asia/Shanghai
```

```bash
assistant workflow install-schedule examples/workflows/daily-digest.yaml
assistant workflow schedules                 # 查看已安装的定时任务
```

定时任务走系统的调度器（macOS: launchd，Windows: 任务计划程序，
Linux: systemd timer），因此应用不必常驻。

## 设计建议

1. 单步只做一件事，步骤名用动词（`fetch_papers` 而不是 `step1`）
2. 循环必须设 `max_iterations`
3. 长流程在关键节点插入 `type: approval` 或落盘中间结果，便于续跑
4. 需要复杂数据处理的逻辑写成 Skill，Workflow 只做编排
5. 用 `--dry-run` 验证参数流向，避免真跑一次才发现引用了不存在的字段
