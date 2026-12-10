---
description: "记录持久化类型更改及其兼容性确认。"
kind: persistence-change
---

# 2026-12-10-request-context-usage

[English](2026-12-10-request-context-usage.md) | 中文

## 概述

在持久化 token 用量中增加可选的单次请求上下文数据。

## 目录

- [声明](#declaration)
- [兼容性](#compatibility)
- [验证](#verification)
- [开发备注](#dev-note)

<a id="declaration"></a>
## 声明

```yaml persistence-change
schemaVersion: 1
id: 2026-12-10-request-context-usage
baseline: false
changes:
  - root: "event:assistant/attempt"
    previous: "2026-09-16-session-format-v4"
    after: "6b6a99135f5d3ec8d407e3e29fbb2a265654c860bc36364c2bc838169b94d1b9"
    decision: same-version
  - root: "event:assistant/message"
    previous: "2026-09-16-session-format-v4"
    after: "87a777c702d193b0f3646e32d0c975dcf03b06edae893f90c0542a0168939db7"
    decision: same-version
  - root: "event:compaction/summary"
    previous: "2026-09-16-session-format-v4"
    after: "6d646d62fcb853dbf11df2dd97b640309200351094d81ba4571c94812b4a111f"
    decision: same-version
```

<a id="compatibility"></a>
## 兼容性

已有记录保持可读。新增字段独立提供上下文数据，原有字段继续用于用量统计。旧版会话读取器保留该可选字段，旧版用量消费方可以继续使用原有统计字段。

<a id="verification"></a>
## 验证

Codex 适配器、token 计量和客户端的 199 个测试通过，覆盖累计用量旧记录回放和 JSON 投影检查点。

<a id="dev-note"></a>
## 开发备注

无。
