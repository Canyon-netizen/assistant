# 请求链路

```mermaid
sequenceDiagram
    participant U as 用户
    participant G as GUI
    participant S as SessionManager
    participant R as ContextBuilder
    participant M as MemoryStore
    participant L as LLMClient
    participant P as Provider API
    participant D as SQLite

    U->>G: 输入消息 (Ctrl+Enter)
    G->>S: POST /v1/chat
    S->>D: 持久化用户消息
    S->>R: 构建上下文
    R->>M: 检索相关记忆 (top-k)
    M-->>R: 记忆片段
    R-->>S: [system, memory, history..., user]
    S->>L: 发送请求 (stream=true)
    L->>P: HTTPS 请求
    P-->>L: SSE 增量
    L-->>G: 流式 delta
    G-->>U: 逐字渲染
    P-->>L: [DONE] + usage
    L-->>S: usage / finish_reason
    S->>D: 持久化助手消息 + token 统计
    S-->>G: ChatResponse
```

## 关键决策

| 决策点 | 选择 | 原因 |
|--------|------|------|
| 上下文构建位置 | 客户端本地 | 避免对话内容经第三方中转 |
| 流式协议 | SSE 而非 WebSocket | 单向推送足够，易调试、可穿透代理 |
| 消息持久化时机 | 请求前先写用户消息 | 崩溃/断网时不丢用户输入 |
| token 统计 | 以 provider 返回值为准 | 本地估算偏差可达 20% |
