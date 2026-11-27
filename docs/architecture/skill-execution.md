# Skill 执行与沙箱

```mermaid
flowchart LR
    LLM["模型输出 tool_call"] --> VALID{"参数校验<br/>(JSON Schema)"}
    VALID -- 失败 --> ERR["返回结构化错误<br/>模型自我修正"]
    VALID -- 通过 --> POLICY{"权限策略"}
    POLICY -- 需确认 --> ASK["UI 弹窗确认"]
    ASK -- 拒绝 --> DENY["取消调用"]
    ASK -- 同意 --> RUN["Skill.run()"]
    RUN --> SB{"是否执行外部进程?"}
    SB -- 是 --> SANDBOX["沙箱:<br/>CPU 60s / MEM 2GB<br/>只读挂载 + 网络默认关闭"]
    SB -- 否 --> INPROC["进程内执行"]
    SANDBOX --> RESULT["结果截断至 8K tokens"]
    INPROC --> RESULT
    RESULT --> LLM
```
