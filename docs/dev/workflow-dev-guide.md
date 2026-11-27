# Workflow 开发指南（E-054）

## 什么是 Workflow

Workflow 是多个 Skill 的链式组合，支持：

- 顺序执行
- 条件分支
- 并行
- 重试
- 事件触发

## 文件位置

`workflows/<name>.yaml`

## 简单 Workflow

```yaml
name: research_to_report
description: "检索 → 总结 → 报告"

steps:
  - id: search
    skill: arxiv_search
    params:
      query: "{input.topic}"
  
  - id: summarize
    skill: semantic
    params:
      text: "{{steps.search.results}}"
  
  - id: report
    skill: report_generator
    params:
      summary: "{{steps.summarize.summary}}"
      format: markdown
```

## 条件分支

```yaml
steps:
  - id: classify
    skill: semantic_router
    params:
      query: "{input.query}"

  - id: arxiv_branch
    skill: arxiv_search
    when: "{{steps.classify.intent == 'research'}}"
    params:
      query: "{input.query}"

  - id: chat_branch
    skill: chat
    when: "{{steps.classify.intent == 'casual'}}"
    params:
      message: "{input.query}"
```

## 重试

```yaml
- id: flaky_skill
  skill: external_api
  retry:
    max_attempts: 3
    backoff: exponential
    initial_delay_s: 1
```

## 并行

```yaml
- id: parallel_search
  parallel: true
  branches:
    - id: arxiv
      skill: arxiv_search
      params: {query: "{input.topic}"}
    - id: google
      skill: web_search
      params: {query: "{input.topic}"}
```

## 事件钩子

```yaml
on_success:
  - skill: notification
    params: {title: "完成", body: "Workflow succeeded"}
on_failure:
  - skill: alert
    params: {severity: error}
```

## 触发方式

```bash
# CLI
research-assistant workflow run research_to_report --input '{"topic": "transformer"}'

# API
POST /api/workflows/run {"name": "research_to_report", "input": {...}}
```