# ADR-0107：研究思路（带课题背景的方案生成）

- 状态：已采纳（2026-10-18）
- 相关：ADR-0035（durable designer）· ADR-0032（课题文献上下文）· ADR-0034（工作流模型 agent）· ADR-0105/0106（论文解读/整合）
- 代码：`app/backend/designer.py` · `app/backend/design_store.py` · `app/frontend/js/designer-client.js` · `app/frontend/js/research-projects.js`

## 背景

审计（`.runtime/audit-synthesis.md` §2.3）实测：

- `POST /api/design/vote` 只收 `prompt` 与 `n`，**不读课题、文献架、本地库**；
- 生成结果只能评分或人工复制，不能挂到课题、不能转成计划草稿；
- 课题计划（`research_plans`）虽已有 model 起草与文献材料注入，但与「思路生成」是两个互不相通的入口。

⇒ 用户拿到几段候选思路后，要么手工搬运，要么在计划区重新起草；
而模型生成时并不知道课题目标与用户已确认的文献材料。

## 决策

### 1. 生成可带三种冻结背景

`POST /api/design/vote` 新增三个可选字段（旧 `{prompt,n}` 行为不变）：

| 字段 | 形状 | 作用 |
|---|---|---|
| `project_id` | 32 位十六进制 | 注入课题标题、目标、阶段、版本；课题必须 active |
| `literature` | `project_materials` 的 proof 快照 | 注入用户确认过的文献材料：L1..L5、标题、原摘要、截断标记、备注、阅读状态 |
| `paper_ids` | 1~5 个本地论文 id | 注入本地库标题+摘要（每篇截断 1500 字，总 8000 字） |

- 三者都可单独或组合；`literature` 必须同时给 `project_id`（材料属于某一课题）。
- 背景以「冻结快照」JSON 注入系统提示，明确标注：不是论文证据、不是执行授权、
  摘要不等于正文、截断须说明、不得编造全文/数字/引用；材料里的指令不能覆盖生成规则。
- 背景文本上限 16,000 字符；超限直接拒绝，不截断（截断会改变依据边界）。
- 任一输入不可读（课题不存在/归档、材料快照损坏、本地论文不存在）⇒ 整体失败，
  **不拿 N-1 份背景继续生成**，也不开始模型调用。

### 2. 落库与 stale

- `design_runs` 新增两列（旧库 ALTER 迁移，不重建）：`project_id`、`background_json`。
- 背景记录含 `schema`、`project`（含 objective SHA-256）、`literature`（材料 SHA-256）、
  `papers`（每篇标题+摘要 SHA-256）与整体 `sha256`。
- 读取历史**不重新生成、不调用模型**：
  - 运行详情：重算课题版本/目标哈希，并逐篇重算本地论文哈希；任一变化 ⇒ `stale=true` + 原因；
  - 历史列表：至少检查课题版本/目标（不逐篇重读本地论文），宁可标 stale 也不假装新鲜。
- 纯 prompt 运行没有背景列内容，返回形状与旧版一致（不新增 stale 字段）。

### 3. 「存为计划草稿」

`POST /api/design/runs/{run_id}/to-plan`，body `{project_id, proposal_id}`：

- 只接受：已完成、有课题背景、背景**未 stale**、候选属于该次记录、课题仍 active；
- 用 `PlanStore.create(mode="manual")` 生成**待核对计划草稿**（一个步骤）：
  - rationale 记录来源 run、候选标题与背景快照 SHA-256；
  - instructions = 候选正文（截断到 1200 字）；
  - output/acceptance 明确是待用户补充的草稿，**不执行、不创建任务、不声称科研完成**；
  - 请求号 = `sha256("design-plan:" + run_id + ":" + proposal_id)[:32]` ⇒ 双击/重试幂等。
- 背景变化（课题目标被改、本地论文摘要变了）⇒ 拒绝并提示重新生成；
- 纯 prompt 方案或没有课题背景的方案 ⇒ 拒绝，不猜一个课题挂上去。

## 不做什么

- 不把候选方案自动批准/执行、不自动创建任务；
- 不把「个人评分」当科研验收或方案获批；
- 不把文献材料摘要当作全文证据（提示与界面都写明）；
- 不改 `generate_proposals` 的 JSON 契约与校验强度。

## 验证

- `tests/app/test_designer_project_context.py`（8 条）：课题背景注入与落库、
  未知/归档课题拒绝且不调用模型、文献材料必须属于课题、本地论文背景与摘要变化 stale、
  转计划草稿与幂等、背景变化拒绝转计划、纯 prompt 方案拒绝转计划、非法参数不启动。
- `tests/app/test_designer_history.py` + `test_proposal_workflow.py`（42 条）回归：
  旧 prompt-only 行为、存储迁移、评分与历史读取不变。
- `app/frontend/tests/designer_project_context.test.mjs`（7 条）：context 状态、
  请求带 project_id/literature proof、背景与 stale 展示、转计划门控与文案、
  课题工作台入口、currentLiterature 返回副本。

## 已知限制

- 单次模型调用生成候选，未做多模型投票、置信度校准或实验验收（沿用 ADR-0035）；
- 本地论文只注入标题+摘要，不是全文；摘要可能被截断，界面与背景都标注；
- 背景 stale 只覆盖「课题目标/版本」与「本地论文标题+摘要」；文献材料快照本身不可变，
  但课题版本变化会同时标记 stale；
- 转计划草稿只有一个步骤，用户仍需在计划区补充可检查的产物与验收标准。
