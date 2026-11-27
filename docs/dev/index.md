# 开发者文档索引

欢迎参与 Assistant 开发！本目录包含开发所需的全部文档。

> ⚠⚠ **链接的相对路径必须从本文件所在目录算**（`docs/dev/`），
> 指向 `docs/` 上层的文档要写 `../`。
> ⚠ 本文件曾经 **13 条链接里 7 条是断链**（全部漏了 `../`），
> 现由 `tests/repo_hygiene/test_docs_index_links.py` 守卫，
> ⚠ **再断链会当场判红**。

## 快速入口

- [账本：现在是什么状况](../knowledge/ledger.md) - **接手这个项目的第一份读物**：现在是什么状况 / 哪些结论有实测支撑 / 哪些是欠着的债 / 下一步能动什么
- [工作流水线：五个 skill](../agents/skills/README.md) - 找一手依据 → 写规格 → 先写会红的判据 → 审改动 → 交接
- [API 参考](../api/index.md) - HTTP API 端点与示例
- [系统架构](../architecture/overview.md) - 整体设计与模块关系
- [Skill 开发指南](../skill-dev/index.md) - 如何编写自定义 Skill
- [Workflow 开发指南](../workflow-dev/index.md) - 如何编写工作流
- [Agent 开发指南](../agent-dev/index.md) - 如何编写 Agent

⚠⚠ **这 5 条与本目录下的 `api-docs.md` / `architecture-diagram.md` /
`skill-dev-guide.md` / `workflow-dev-guide.md` / `agent-dev-guide.md`
是**两套并存**的同题材文档**（前者 2026-09-25 且多数更长，
后者 2026-09-21 且被 `README.md` / `CONTRIBUTING.md` 引用）。
⛔ **合并/删除哪一套属内容决策，未擅自做** ——
判据 `test_docs_index_links.py` **只管链接能不能打开，不管两套谁留**。

## 开发规范

- [代码风格](./code-style.md) - 格式化、命名、类型注解
- [Git 工作流](./git-workflow.md) - 分支、提交、发布流程
- [贡献指南](./contributing.md) - 如何提交代码与 PR
- [测试规范](./testing.md) - 测试要求与覆盖率标准
- [绿着不等于有问题：四例实测](./false-green-patterns.md) -
  判据的绿灯常来自一个**它没检查的前提**（WAL 指纹守卫 / 拉丁切分判据 / 全局桩泄漏 / 「跑完了」≠「这批能用」）；§9 另讲**兄弟病**：判据对了、**报出来的数错了**

## 调试与部署

- [调试指南](./debugging.md) - 本地调试、日志分析
- [发布 SOP](./release_process.md) - 正式发布流程
- [部署 SOP](./deployment-sop.md) - 打包与安装
- [安全白皮书](../security/whitepaper.md) - 安全模型与最佳实践

## 交接

- [交接说明（2026-10-14）](./handoff-colleague-2026-10-14.md) -
  与同事未提交改动相关的四处发现，以及 References 占召回名额的实测

## 专题：界面与状态说真话

- [拉取状态与「当前这个库」的绑定](./pull-state-truth.md) -
  「今天新来了什么」那一格说的**是不是我们正在用的这个库**：
  四档判决（`ok` / `other_db` / `missing_db` / `unknown_db`）、
  2026-10-21 的实测证据与复核命令、判据与变异台在哪
- [面板①「库里有什么」说同一套话](./panel-one-truth.md) -
  第十九轮抠出并修掉的三处假话/自相矛盾
  （「后端没返回 facets」是指控不是描述 · 统计行与卡片徽章两套口径说同一件事 ·
  「能不能引用」又回到按分类说）＋ 欠账盘点代价的**冷 6.77 s / 热 2.64 s** 口径更正
  ＋ **浏览器级首验验到了什么、没验到什么**（不把「没做到」写成「做到了」）
- [向量腿：怎么把它接上，以及接上之后量到的数](./vector-leg-live.md) -
  第二十一轮**推翻了账本里的旧事实**「嵌入后端不可达」⇒ 那台机上有服务、有模型、有空闲卡，
  只是没在跑 ⇒ ⇒ 远端 GPU 那条路的**运行手册**（UUID 钉卡 · NFS 慢启动 · SSH 隧道）
  ＋ **同源验证**（余弦 1.000000 ⇒ 回填安全）＋ 补齐缺口的**代价模型**
  （129,356 块 · 505.3 MiB · 18.8 块/秒 ⇒ ≈115 分钟）＋ **真库回填待拍板**
  ＋ **第二十二轮**：向量腿**召回到对题的东西，但排出来的位次里塞着标题碎片**
  （能直接读 81.9% vs 纯 FTS 96.6% · 短块 16.8% vs 0%）
  ＋ **快路在源码安装路径上是断的**（numpy 没声明 ⇒ 约 94 秒/查询，而打包版是快的）
  ＋ 余弦打分的 3.46 秒原来是**一份 3.94 GB 的临时数组**（分块后冷启动 4.55 s → 2.50 s，
  **分数逐位相同**；⚠ **点积不许分块** —— 实测差 1e-06）
  ＋ **第二十三轮**：用户拍板的**可读性闸门**已落地 ⇒ **能直接读 81.9% → 96.7%**
  （追平纯 FTS）· 短块 **16.8% → 0%** · **去重论文 95 → 98 篇** · **新增 14 → 19 篇**
  ⇒ **可读性与召回面同时变好，没有取舍**（用户 2026-10-22 拍板「查询期过滤」）

## 常见问题

- [FAQ](./FAQ.md) - 常见问题与解答

## 开始开发

```bash
# 克隆项目
git clone https://github.com/assistant-labs/assistant.git
cd assistant

# 创建开发环境
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"

# 运行测试
pytest -q

# 启动开发服务器
python -m app.backend.server
```
