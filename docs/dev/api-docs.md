# API 文档（E-051）

## REST API 概览

Research Assistant 提供 86 个 REST 端点（`app/backend/server.py`）。

### 端点分类

| 类别 | 前缀 | 示例 |
|------|------|------|
| 健康检查 | `/health` | `GET /health` |
| 聊天 | `/api/chat/*` | `POST /api/chat/sessions/{id}/messages` |
| 设置 | `/api/settings/*` | `GET /api/settings`, `POST /api/settings` |
| 记忆 | `/api/memory/*` | `GET /api/memory/search?q=...` |
| 监控 | `/api/monitor/*` | `GET /api/monitor/overview` |
| 引导 | `/onboarding/*` | `GET /onboarding/status` |
| 安装 | `/setup/*` | `GET /setup/full-check` |
| 搜索 | `/search` | `GET /search?q=retrieval` |
| 语言 | `/api/locales` | `GET /api/locales` |

### 认证

无（本地应用，所有请求来自 localhost）。

### 通用格式

请求：`Content-Type: application/json`

响应：

```json
{
  "ok": true,
  "data": { ... }
}
```

错误：

```json
{
  "ok": false,
  "error": {
    "code": "INVALID_PARAMS",
    "message": "..."
  }
}
```

## 主要端点

### `POST /api/chat/sessions/{session_id}/messages`

发送消息并流式接收回复。

请求：

```json
{
  "message": "你好",
  "stream": true,
  "skill_hint": "arxiv_search"
}
```

响应（流式）：`data: {...}\n\n`

### `GET /api/memory/search`

跨层记忆检索。

请求：`?q=query&top_k=5`

响应：

```json
{
  "results": [
    {
      "source": "long_term",
      "content": "...",
      "score": 0.92
    }
  ]
}
```

### `GET /setup/full-check`

完整安装检查（A-014）。

响应：

```json
{
  "ollama": {"status": "ok"},
  "python": {"status": "ok", "version": "3.11.6"},
  "disk": {"status": "ok", "free_gb": 38.4},
  "memory": {"status": "ok", "free_gb": 24.1}
}
```

## 内部模块 API

- `prompts.get_prompt(key)` → `Prompt`
- `core.app.AppContext` → 框架组装点
- `agents.orchestrator.Orchestrator` → 主入口
- `skills.router` → 技能路由

完整 Python API 文档：运行 `make docs`（基于 pdoc）。