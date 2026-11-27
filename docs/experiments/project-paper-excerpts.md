# 课题索引文本选段的来源交接验证

2026-10-12 · C-074-14 · 功能提交 `0e050954` · 草稿 PR #35，基线为 PR #34 的 `a3dea64`。

本轮补齐课题索引文本的明确选择、确认和固定交接。验证的是保存和传递软件行为；没有启动生成模型，没有重新回答论文问题，也没有新增论文理解分或复现结果。既有问答评测边界仍以此前方法理解报告为准。

## 实际本地论文流程

使用已有论文库只读快照，三篇都是先前已见材料。本轮选段按实际关键词命中，属于功能验证样本，不是盲测或全库随机抽样。通过生产 FastAPI 组装、生产 Session/Plan/Task 存储、内置 experiment_report 模板和实际 report_generator 执行：选择 → 预览 → 保存课题会话 → 手工计划 → 批准任务 → 工作流受理 → 报告包下载。

| 文献 | 块 ID | 原始字符窗（末端不含） | 运行状态 | 任务状态 |
|---|---:|---:|---|---|
| CLIMB: Confidence-Guided Complementary Evidence for Multimodal Retrieval-Augmented Generation (`2610.03421v1`) | 132812 | 0–1709 | partial | pending |
| Principled Authority Switching for Shared Autonomy in Human-Robot Teams (`2608.16293v1`) | 100638 | 493–1783 | partial | pending |
| Social Information Quality and Environmental Volatility Shape Collective Foraging (`10.1101/2025.11.14.688412v3`) | 4225 | 133–2068 | partial | pending |

每个保存选段逐字等于对应 SQLite 块的原始字符切片，整块指纹一致；会话、计划、任务和落盘运行账本携带同一材料 SHA-256。执行了生产前端 materialHTML 导出函数，解析实际下载链接生成 JSON；该文件被明确放入报告输入目录，ZIP 中的文件字节与输入完全一致，sources.json 的指纹正确。运行请求回放不重复执行，任务没有自动变为已完成。

目录仅提供材料 JSON 与说明笔记，没有实验配置或测量指标。三次报告都正确标为 partial，报告步骤实际成功，警告为 setup/results 缺少数据源。partial 是该输入边界的预期结果，不能改写为实验成功。生成上下文状态 not_used，模型调用尝试为 0；带材料进入会话也不等于模型已理解材料。

验证前后只读快照 SHA-256 为 `3c24df902d6ed09c8dff448cc87d776b4f105c4c30d1a05b75f8b0b03450a40c`，用户论文库 SHA-256 为 `f4bb5eb2f8a33eba03eec98103d8e017bbef17c4a3734b39f1856c065279b221`，均未变化。私有 JSON、原文、ZIP 和运行日志留在本机 runtime，没有推送论文正文或凭据。

## 行为判据与回归

原实现对新增后端 21 条基线判据全部失败（缺少选段端点），初次测试导入错误单独保留，未计作功能基线。最终新增后端 28 条：真实 SQLite/Unicode 原窗、跨课题与跨论文身份、范围/数量/容量、源变更拒绝新确认、冻结历史、损坏索引、连续窗口和分页。旧摘要材料 23 条一起运行为 51 passed；没有新增测试目录，目录登记仍为 64 项。

新增前端 10 条执行生产模块，核对选择→会话/计划、取消与迟到响应、跨课题、无原文与不可读区分、连续窗口、容器单次绑定、JSON 下载与展开位置持续性。浏览器还在隔离的 18770 预览中打开真实论文、定位 backward 正文、勾选并预览、从真实按钮创建带选段的课题会话；阅读状态保持待阅读。浅色与深色布局均检查，默认逐段展开，普通材料为中性灰蓝卡片。此浏览器验证不是桌面 PyWebView 原生窗口验收。

逐目录、逐进程运行最终代码，计数互不合并：

| 目录或命令 | 最终结果 |
|---|---|
| tests/app | 2432 passed，1 skipped |
| tests/workflows | 474 passed，1 skipped |
| workflows/tests | 503 passed |
| tests/repo_hygiene | 201 passed，1 failed |
| make test-frontend | 143 文件，退出码 0 |
| scripts.gen_test_dirs --check | 64 目录登记一致 |

仓库卫生唯一失败是 web_search 的 input_schema 声明 ccf_only，但 Input dataclass 没有该字段。用 git show 检查 `a3dea64` 的两个文件已存在同样漂移，文件在本轮未改；没有放宽守卫或声称整仓全绿。该联网检索缺陷仍待独立修复。

新增前端数据窗口曾被旧源码固定字符窗口守卫误识别；明确命名数据窗口末端后守卫通过。实际导出脚本首次未模拟浏览器对 HTML 属性中撇号实体的解码，修正脚本并保留失败记录后才得到真实材料包匹配。首次误要求材料报告 ok 的检查也保留，最终按明确缺少配置/指标的输入核对 partial 及精确警告。

## 打包与剩余边界

本轮独立 .app 在私有 runtime 构建，严格 deep 签名验证通过；实际 PYZ 的 387 个可定位项目模块逐编译核对，其中包含 project_excerpts，256 个前端文件逐字匹配。源码清单在两批提交后更新并复核；不会用清单匹配代替实际字节码检查。用户应用没有替换，未启动原生桌面窗口，未合并 main。

选段来源仍是本机索引，可能包含生成摘要和提取损坏；不是对 PDF、公式或科研事实的认证。关键词目前区分大小写，选段选择是人工动作，报告包需要用户明确提供下载 JSON 作为目录材料。模型计划协议由软件用例验证，真实论文流程使用手工计划，不声称实际模型计划质量通过。当前边界下，完整科研 personal agent 目标继续推进。
