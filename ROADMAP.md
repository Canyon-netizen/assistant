# 产品路线图

本文档为用户版本，概述项目的开发阶段和未来规划。

---

## 阶段概览

| 阶段 | 名称 | 状态 | 里程碑 |
|------|------|------|--------|
| **Stage 0** | 地基 | ✅ 完成 | 框架层 + 86 路由 |
| **Stage 1** | 日常可用（M1）| ✅ 完成 | 核心序列 + 84 Skills |
| **Stage 2** | 科研闭环（M2）| ✅ 完成 | 三层记忆 + 论文检索 |
| **Stage 3** | 高级智能（M3）| ✅ 完成 | Agents 框架 + 工作流 |
| **Stage 4** | 测试评估（M4）| 🔄 进行中 | 评测金字塔 L0-L5 |
| **Stage 5** | 用户扩展 | ⏳ 规划中 | 插件市场 + 社区 |

---

## Stage 0: 地基（已完成）

**目标**：搭建项目骨架和核心框架

- 项目初始化和环境配置
- AppContext 框架层组装
- FastAPI 路由（86 个）
- 基础接口契约和配置系统

**产出**：可运行的桌面应用基础框架

---

## Stage 1: 日常可用 - M1（已完成）

**目标**：实现日常可用版本

- **A2**: 技能系统 MVP（8 个核心技能）
- **A3**: 对话路由 + 会话管理
- **A4**: LLM 集成（ollama + 流式响应）
- **A5**: 模型管理（pull/列表/状态）
- **A6**: 桌面 GUI（PyWebView）

**里程碑 M1 达成**：日常使用可用

**产出**：
- 84 个技能（科研/数据/编程/数学/金融/办公/网络/多媒体）
- 完整桌面应用
- CLI 工具

---

## Stage 2: 科研闭环 - M2（已完成）

**目标**：实现科研场景完整闭环

- **B1 科研**: arxiv_search, pdf_parser, citation_check, paper_summarizer, paper_review, code_reproduce
- **C1 记忆**: 三层记忆系统（ShortTerm/MidTerm/LongTerm）+ 增强层
- **C3 事实核查**: 7 个模块（citation_graph, consistency_checker, hallucination_detector...）

**里程碑 M2 达成**：科研最小闭环

**产出**：
- DPR 论文库（1152 篇索引）
- 引用核查功能
- 跨会话记忆
- 事实核查能力

---

## Stage 3: 高级智能 - M3（已完成）

**目标**：实现高级 Agents 能力

| 子阶段 | 模块 | 说明 |
|--------|------|------|
| **C2** | 高级模式 | CoT / ReAct / Plan-Execute / Self-Reflection / Retry / Fallback / Rollback / Interrupt / Timeout / CostEstimator |
| **C4** | 技能路由 | SemanticRouter / ChainExecutor / DependencyGraph / MultiLLMRouter / ContextAwareRouter |
| **C5** | 设计反馈 | voting / prompt_generator / confidence / schema / ab_testing / feedback_aggregator |
| **C6** | 桥接 | DPR / Feishu / Slack / Discord / Telegram / OAuthFlow / CredentialStore |
| **C7** | 工作流引擎 | 10 模块 + YAML 模板 + 沙箱执行 |
| **C8** | 主动能力 | DailyReport / WeeklyReport / PaperAlert / TaskReminder / DataAlert / MeetingBrief |
| **C9** | 协作 | PermissionManager / TeamSpace / SkillShare / AgentMailbox / AsyncQueue |
| **C10** | 高级智能 | WebSearchFusion / PreferenceLearner / ABFramework / CausalReasoner / MetaLearner |

**里程碑 M3 达成**：高级智能完成

**产出**：
- ~70 个 Agents 模块
- 完整工作流引擎
- 多平台桥接（飞书/Slack/Discord/Telegram）
- 主动能力（日报/周报/论文提醒）
- 团队协作功能

---

## Stage 4: 测试评估 - M4（进行中）

**目标**：建立评测体系

- **D1**: 评测协议定义
- **D2**: L0-L5 金字塔
- **D3**: 自动化 harness
- **D4**: 50 题基线
- **D7**: 人类盲评框架
- **D8**: 性能 benchmarks

**RSI 评估金字塔**：

```
       L5  超越人类：创新发现
       L4  自主决策：复杂推理
       L3  工具使用：多技能协作
       L2  指令遵循：单任务执行
       L1  基础响应：简单问答
       L0  无能力
```

**当前进度**：
- 5 项 L0/L1 关键路径性能测试已完成
- 评测协议框架已建立
- 50 题基线筹备中

---

## Stage 5: 用户扩展（规划中）

**目标**：扩展生态和用户群体

- **插件市场**: Skill/Agent 自由市场
- **社区建设**: 模板分享、用户案例
- **多语言**: 国际化支持
- **企业版**: 私有部署方案

---

## 路线图时间线

```
2026-08     Stage 0 地基 ✅
2026-08     Stage 1 M1 ✅
2026-09     Stage 2 M2 ✅
2026-09     Stage 3 M3 ✅
2026-10     Stage 4 M4 🔄
2026-11+    Stage 5 用户扩展 ⏳
```

---

## 更多信息

- 详细技术路线：[plans/01-战略路线/00-overall-roadmap.md](./plans/01-战略路线/00-overall-roadmap.md)
- 完整变更日志：[CHANGELOG.md](./CHANGELOG.md)
- 项目状态：[CLAUDE.md](./CLAUDE.md)

---

*最后更新：2026-09-26*
