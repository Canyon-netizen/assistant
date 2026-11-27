# 架构图（E-052）

## 分层架构

```
┌──────────────────────────────────────────────┐
│         Desktop GUI (PyWebView)              │
│   ┌──────────────────────────────────┐       │
│   │   Frontend (HTML/CSS/JS)        │       │
│   └──────────────────────────────────┘       │
└──────────────────┬───────────────────────────┘
                   │ HTTP (localhost:7860)
┌──────────────────▼───────────────────────────┐
│         FastAPI Backend (server.py)          │
│   ┌──────────┐  ┌────────────┐  ┌────────┐  │
│   │  /chat   │  │ /settings  │  │ /api/* │  │
│   └──────────┘  └────────────┘  └────────┘  │
└──────────────────┬───────────────────────────┘
                   │
   ┌───────────────┼───────────────────┐
   ▼               ▼                   ▼
┌─────────┐  ┌──────────┐       ┌────────────┐
│ Agents  │  │  Skills  │       │   Memory   │
│ (orch.) │  │ (router) │       │ (3 layers) │
└────┬────┘  └─────┬────┘       └─────┬──────┘
     │             │                 │
     └─────────────┴─────────────────┘
                   │
        ┌──────────┴──────────┐
        ▼                     ▼
   ┌─────────┐          ┌──────────┐
   │  LLM    │          │   DB     │
   │ (ollama)│          │ (SQLite)  │
   └─────────┘          └──────────┘
```

## 核心数据流

### 聊天消息流

```
User → Frontend → POST /chat/{sid}/messages
                  ↓
            Orchestrator.run()
                  ↓
        ┌─────────┴─────────┐
        ▼                   ▼
   Skill Router         RAG Retrieval
        │                   │
        └─────────┬─────────┘
                  ▼
            LLM Generation (streaming)
                  ↓
       SSE → Frontend (token by token)
                  ↓
            Memory.record()
                  ↓
             SQLite.persist()
```

### 检索流

```
User query → Embedding model → Vector store
                                       │
                                       ├──→ top-K chunks → LLM context
                                       │
            Keyword index → BM25 ──────┤
                                       │
        History memory → reranker ────┘
```

## 模块依赖

- `core/app.py` → AppContext 组装
- `agents/` → 编排 + 推理 + 反思
- `skills/` → 可执行单元（YAML 描述 + Python 实现）
- `memory/` → 三层记忆 + 冲突解决 + 衰减
- `workflows/` → 引擎 + 分支 + 重试
- `bridge/` → 跨平台消息桥接
- `benchmarks/` → 评测 harness
- `db/` → SQLite 模式 + 迁移

完整架构文档：`plans/01-战略路线/25-system-architecture.md`