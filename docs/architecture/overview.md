# 系统架构

## 分层

```mermaid
flowchart TB
    subgraph UI["表现层"]
        GUI["桌面 GUI<br/>(PyWebView)"]
        CLI["命令行<br/>assistant ..."]
        WEB["本地 Web<br/>127.0.0.1:8765"]
    end
    subgraph CORE["核心层"]
        SESSION["会话管理"]
        ROUTER["模型路由"]
        SKILLREG["Skill 注册表"]
        WF["Workflow 引擎"]
        AGENT["Agent 运行时"]
        MEM["记忆系统"]
    end
    subgraph INFRA["基础设施层"]
        LLMC["LLM 客户端"]
        SANDBOX["沙箱执行器"]
        STORE["SQLite 存储"]
        VAULT["凭据保险箱"]
        BUS["事件总线"]
    end
    GUI --> SESSION
    WEB --> SESSION
    CLI --> SESSION
    SESSION --> ROUTER
    SESSION --> SKILLREG
    SESSION --> MEM
    WF --> SKILLREG
    AGENT --> SKILLREG
    AGENT --> ROUTER
    SKILLREG --> SANDBOX
    ROUTER --> LLMC
    LLMC --> VAULT
    SESSION --> STORE
    MEM --> STORE
    SKILLREG -.-> BUS
    BUS -.-> GUI
```

## 设计原则

1. **本地优先**：数据默认只存本机；出网内容限于用户显式请求
2. **能力可插拔**：Skill / Workflow / Agent 三者都是外部可扩展的
3. **失败可观测**：所有跨层调用经事件总线发出结构化事件
4. **默认最小权限**：沙箱、凭据、文件访问都需显式授权
