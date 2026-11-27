# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Conventional Commits](https://www.conventionalcommits.org/).

---

## [0.6.0] - 2026-09-26 (Stage 3 完成)

### Features

- **Backend**: 接线 skill router + monitor 到 FastAPI ([b5498d0](https://github.com/assistant-labs/assistant/commit/b5498d0))
- **Prompts**: 提示词快照测试 3 个（key / verify / mismatch） ([88f295b](https://github.com/assistant-labs/assistant/commit/88f295b))
- **E2E**: 用户旅程测试 5 条（科研/写作/编程/数据/记忆） ([1ad471c](https://github.com/assistant-labs/assistant/commit/1ad471c))
- **D-Stage**: 性能 benchmarks perf — 5 项 (L0/L1 关键路径) ([ffb6538](https://github.com/assistant-labs/assistant/commit/ffb6538))
- **C1**: 跨会话 state — memory.session + C1 测试套件 (~70 passed) ([6b7e707](https://github.com/assistant-labs/assistant/commit/6b7e707))
- **Telemetry**: skill_monitor — skill 调用监控 ([c9a519d](https://github.com/assistant-labs/assistant/commit/c9a519d))
- **Skills**: router_registry 统一注册中心 — 启动扫描 + dispatch + 持久化 ([22ffee2](https://github.com/assistant-labs/assistant/commit/22ffee2))
- **Registry**: skills registry 重构 — 分类/tags/全量注册 (26→63) ([64c1179](https://github.com/assistant-labs/assistant/commit/64c1179))
- **B8**: 财务金融 skills 10 个 + B8 测试 (99 passed) ([d95c3dd](https://github.com/assistant-labs/assistant/commit/d95c3dd))
- **B5-B7**: 网络 + 多媒体 + 数学 skills 27 个 (197 passed) ([51dd263](https://github.com/assistant-labs/assistant/commit/51dd263))
- **B2-B4**: 办公 + 数据 + 编程 skills 30 个 (263 passed) ([d1795f0](https://github.com/assistant-labs/assistant/commit/d1795f0))
- **A7-A10**: 多窗口/系统集成/无障碍/国际化 (82 passed) ([9a9aa0f](https://github.com/assistant-labs/assistant/commit/9a9aa0f))
- **F4**: 插件生态 SDK (plugin_sdk/) ([74ec836](https://github.com/assistant-labs/assistant/commit/74ec836))
- **F3**: 工作流编辑 (workflow_editor/) ([d284a77](https://github.com/assistant-labs/assistant/commit/d284a77))
- **F1-F2**: Skill 自建 + 市场 ([e3b76bb](https://github.com/assistant-labs/assistant/commit/e3b76bb))
- **E4-E6**: 安装脚本 + 开发者文档 (27 passed) ([519ead5](https://github.com/assistant-labs/assistant/commit/519ead5))
- **E2-E3**: Windows + Linux 打包配置 (19 passed) ([772d508](https://github.com/assistant-labs/assistant/commit/772d508))
- **Scripts**: 灰度发布 + 回滚 + 变更日志 + Makefile (57 passed) ([7544300](https://github.com/assistant-labs/assistant/commit/7544300))
- **G8-G9**: 首次价值流增强 + 框架骨架 (31 passed) ([40d854a](https://github.com/assistant-labs/assistant/commit/40d854a))
- **G4-G7**: 反馈管道 + Prompt 注册表 + 外部基准 + 合规 (38 passed) ([37fc305](https://github.com/assistant-labs/assistant/commit/37fc305))
- **E1-E5**: Mac 打包配置 + 用户文档 (72 passed) ([7bf0807](https://github.com/assistant-labs/assistant/commit/7bf0807))
- **D5-D6**: 评测协议 + 人类盲评框架 (75 passed) ([9c33a18](https://github.com/assistant-labs/assistant/commit/9c33a18))
- **D-Stage**: Stage 4 测试评估体系落地 (D1/D2/D3/D4/D7/D8) ([370c23a](https://github.com/assistant-labs/assistant/commit/370c23a))
- **Agents**: FactChecker 集成 C3 模块 + AutoPromptGenerator 去重 ([8cafca4](https://github.com/assistant-labs/assistant/commit/8cafca4))
- **Workflows**: agent step type + agent runner ([2d3debc](https://github.com/assistant-labs/assistant/commit/2d3debc))
- **Backend**: C8 主动能力 scheduler ([c571d7c](https://github.com/assistant-labs/assistant/commit/c571d7c))
- **Backend**: C9 协作 API 10 个路由 ([2034b78](https://github.com/assistant-labs/assistant/commit/2034b78))
- **C10**: CrossSessionLearner 接 memory 三层存储 ([78ed90c](https://github.com/assistant-labs/assistant/commit/78ed90c))
- **Orchestrator**: 接 MultiBridgeHub 广播 + C3 高级 fact-check ([e06af3f](https://github.com/assistant-labs/assistant/commit/e06af3f))
- **Workflows**: bridge step type + MultiBridgeHub 广播 ([a4bf0c1](https://github.com/assistant-labs/assistant/commit/a4bf0c1))
- **UI**: C8 主动能力面板 — 日报/周报/论文订阅/任务提醒 ([6f87388](https://github.com/assistant-labs/assistant/commit/6f87388))
- **UI**: citation 弹窗 + 空态页快捷统计 ([244d948](https://github.com/assistant-labs/assistant/commit/244d948))
- **Chat**: 流式响应 — 后端 SSE 推送 + 前端逐 token 渲染 ([a16d255](https://github.com/assistant-labs/assistant/commit/a16d255))
- **Onboarding**: base_url 与 provider 一致性校验 ([1e93783](https://github.com/assistant-labs/assistant/commit/1e93783))
- **UI**: C7 工作流面板 — 列表 + 运行 + 进度 ([513e896](https://github.com/assistant-labs/assistant/commit/513e896))
- **UI**: C5 Designer Agent 集成 — chat 工具栏加设计模式 ([49e9d9f](https://github.com/assistant-labs/assistant/commit/49e9d9f))
- **Skills**: C4 技能路由早期模块（语义路由 + 链式执行） ([f090bba](https://github.com/assistant-labs/assistant/commit/f090bba))
- **Agents**: C5 设计反馈 10 个子模块 ([7df3c99](https://github.com/assistant-labs/assistant/commit/7df3c99))
- **Agents**: C3 事实核查 7 个核心模块 ([d387724](https://github.com/assistant-labs/assistant/commit/d387724))

### Bug Fixes

- **Sandbox**: CPU rlimit 在 runtime import 后应用 + 最小阈值 ([67f4dae](https://github.com/assistant-labs/assistant/commit/67f4dae))
- **Sandbox**: rlimit / signal-kill 修复 ([eb3453c](https://github.com/assistant-labs/assistant/commit/eb3453c))
- **Test**: 修复脚本导入路径冲突与 consent 状态污染 ([aaa5990](https://github.com/assistant-labs/assistant/commit/aaa5990))

### Refactor

- **Skills**: O(n²) topological_order + bridge logging ([be026b9](https://github.com/assistant-labs/assistant/commit/be026b9))

### Documentation

- **CLAUDE.md**: update to reflect Stage 3 completion ([281d65b](https://github.com/assistant-labs/assistant/commit/281d65b))

### UI Improvements

- **Frontend**: keyboard shortcuts (⌘1-4 ⌘N ⌘/ ⌘B Esc) + toast feedback ([f8ef860](https://github.com/assistant-labs/assistant/commit/f8ef860))
- **Frontend**: inline display:none on monitor-modal + openMonitor toggles inline ([84d2a81](https://github.com/assistant-labs/assistant/commit/84d2a81))
- **UI**: code-block copy button + theme-aware highlight.js ([f6cad4d](https://github.com/assistant-labs/assistant/commit/f6cad4d))

---

## [0.5.0] - 2026-09-10 (Stage 2 完成)

### Features

- **Memory**: 三层记忆系统（ShortTerm/MidTerm/LongTerm）完整实现
- **C3 事实核查**: citation_graph, consistency_checker, hallucination_detector, explainer, threshold_config, false_positive_controller, online_learner
- **DPR Bridge**: 1152 篇论文索引 + 语义检索
- **科研 Skills**: arxiv_search, pdf_parser, citation_check, paper_summarizer, paper_review, code_reproduce

### Milestones

- **M2 达成**: 科研最小闭环（B1 科研 / C1 记忆 / C3 事实核查）

---

## [0.4.0] - 2026-08-20 (Stage 1 完成)

### Features

- **AppContext**: 框架层完整组装
- **FastAPI**: 86 个路由（/chat /settings /setup/* /memory /monitor /onboarding）
- **Skills**: 84 个技能（YAML 注册 + 路由 + 执行）
- **Orchestrator**: 基础调度

### Milestones

- **M1 达成**: 核心序列完成（A2-A6）

---

## [0.3.0] - 2026-08-01 (Stage 0 完成)

### Features

- **项目骨架**: Git 仓库 + 依赖管理
- **基础框架**: AppContext + Config + 接口契约

---

## Older Releases

Please see [GitHub Releases](https://github.com/assistant-labs/assistant/releases) for earlier versions.

---

*生成于：2026-09-26*
