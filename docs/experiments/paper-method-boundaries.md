# 方法过程原文投递与服务器单卡复测（G-006-29）

日期：2026-10-13。仅论文阅读；前置 G-006-28/草稿 PR51，代码批次 471e406debe7a596712dde1c7bb75f448048e155。

## 资料问题与实现

DSGE 的14个真实核心块仍标 Related Work，旧方法扫描整块跳过，转而给实验 TBD、扩展和局限；FERPO 的“目标分布、forward-KL actor 拟合与 SNIS 候选采样如何衔接”未激活方法路线。SQLite substr(c.text)/length(c.text) 在 NUL 截断原文和长度。先修这三个问题，仍发现普通步骤词频偏向附录/未来章节，因此增加有界的问题过程词语分配。

只读 SQL 前缀/长度使用 Python codepoint，保留原始 NUL/其它控制/ﬁ/换行。过期 Related Work 标签只能在原文明确顶层方法/操作标题后恢复候选，保留原块标签和 method_heading 身份、起止、原字符。标题跨续块仅在连续唯一 seq 且没有排除/笔记/参考/提示/未知新顶层标题时继承。代码里的标题不恢复，图轴（如50 Environment steps (millions)、1 Reference mean）不作正文锚点，未来9 Extensions清除锚点。新标题前相关工作不投递；正常相邻方法正文仍可保持原窗。

十一组有限过程线索与最多十二个问题原 ASCII 词/有限后缀提供候选分配；主正文锚点、尚缺过程/原词先于普通步骤频次，已有参数/公式/关联子问题保持优先。每主题最多六个原窗锚点、总四十八个，复用扫描/引用/字符/数学窗预算。critic/rollout 固定 actor update 线索支持原 ﬁ 连字及跨行；字符不修复。最终 process_lookup 重新从实际投递窗计算，候选不是理解认证，missing_topics=[] 不能证明细节已齐。原标题/状态随真实流式保存，user 静态要求提示逐项来源/固定条件/后续学习/未来计划区别；前端列所问主题缺口并明确不能据词语确定方法顺序。

## 冻结请求与原字证明

复用已见开发样本 DSGE arXiv:2610.01128v1 和 FERPO arXiv:2610.02198v1 的六道问题与预先固定审核项。实际 stream_chat_response 经模拟客户端捕获 system/user/来源/状态，捕获模型调用0；只有两道方法题改变，另外四道公式/作者局限完整 system/user/来源保持。所有题的 system 保持。此处不是盲测、随机代表样本或总体迁移成绩。

DSGE 方法来源从134550/134554/134551/134553改为134538/134539/134542/134544：wrapper深克隆、校验/推进/返回、无效动作惩罚和不可修复、rolling forecast与只commit首转移、GRPO共同优势与PPO critic、自举的外部动机、归因与探索初始化区别。method_heading 原字回查134537“3\nGROUNDED POLICY ENVIRONMENT”和134541“5\nCREDIT ASSIGNMENT ACROSS TURNS”。134539含NUL原1701字符，方法窗不再因NUL截短。

FERPO 方法来源从133759/133767/133763/133761改为133767/133768/133769/133772：unrestricted q*→forward-KL→SNIS、critic动作导数与值精度区别、critic/rollout逐次actor更新固定条件、目标权重/温度更新、ESS控制与critic学习。133767原903字符窗口保留“3\nMETHOD: FERPO”；133768原1588字符保留“critic and\nrollout parameters ﬁxed during each actor update”。133770完整 Lpolicy、detached乘子损失和下一轮更新步骤仍未投递，这是明确残留资料缺口，即使过程候选主题全命中。

21个实际源窗实例、8个方法标题实例只读SQL逐字核对，原绝对偏移/长度匹配；公式窗按真实 formula_snippet 原字+明确框架省略说明核对，不将说明当论文原句。库 SHA256=3c24df902d6ed09c8dff448cc87d776b4f105c4c30d1a05b75f8b0b03450a40c，未改库或重切索引。embedding检索指不提供服务的9端口，降级显式；不能推广为正常向量检索的质量结论。私有原文/完整请求/答案/凭证保留.runtime，不入公共仓库。

## 单卡推理与终态

仅两道改变的方法问题新增两次真实生成，本地模型调用0。授权服务器 zju-47 物理GPU0 RTX A6000，UUID GPU-5afc1622-d00a-35ae-c71c-a1744e6d14ec。CUDA_VISIBLE_DEVICES只该卡，逐题门槛空闲≥35000MiB/利用率≤10%；未停止他人进程。Qwen3.6-27B Q4_K_M 19095766304字节，SHA256=65b753ea835627f7b511143c6ceb976525c7f21f5df8c664bc0a9c23d1c49921。llama.cpp d81235049384534c167caea52b85a694f6103d14，CLI SHA256=0d4bd971dfd59f473b973a447178a2074f866e03dcc93995fb595d638eef7dca。

ctx32768/n_predict4096/threads及batch6、65/65层、CUDA0/split none/main0、flash on/fit off、jinja/thinking false/seed20261012/temperature0.7/单轮禁转义均保持。复用 G27 的私有输出库，仅修复 USER %s 回显遇NUL截断，SHA256=5a53031c9b79ef7261738bc65d24cfc2705f9258f00e49dd5e5e06bf54980f49；本轮重测哈希、ldd实际私有路径，以及共享源码/库/CLI前后哈希未变。不改请求、tokenization或生成逻辑，不能当产品理解提升。完整 system/user 字节与冻结生产捕获一致，原生 USER 回显逐字节匹配（含NUL），原答未改。

| 问题 | PID | 秒 | 原始字符 | 自有峰值 MiB |
| --- | ---: | ---: | ---: | ---: |
| dsge-method | 341721 | 22.03 | 663 | 20214 |
| ferpo-method | 342062 | 25.59 | 921 | 20214 |

两题原生退出码0，实际GPU采样只在该UUID分配；两自有PID及进程树自然终态，最终/proc均不存在。GPU0空闲39970MiB、利用率0。有限 CLI 内受管临时loopback线程，无本地/服务器常驻模型服务；没有实际产品HTTP/SSE接模型全链路验收。原始字符含Markdown/英文/公式，663/921不是正式中文字数，但也不能据此称已满足600字题设。

## 原答人工核对与残留问题

DSGE 对wrapper、JSON惩罚/不修复、首转移commit历史、GRPO组相对信号、PPO critic/bootstrapping外部动机有[1][2][3]依据，并明确59%/2%是TextWorld外部结果，不是本文DSGE实验。仍将“无效则不推进”说成事实，当前片段未明确；输入观测/隐藏状态和新观测内容未展开，PPO“更精准归因”是机制概括，不能当本文验证。经济现实验证边界仍欠明确，外部TextWorld归属区分不能替代现实验证说明。逐项有编号但仍有合并引用。

FERPO 的q*、forward-KL、rollout K候选SNIS、动作导数≠无critic/无需actor训练、critic值精度/TD/HL-Gauss/辅助训练、逐次critic/rollout/权重固定均有相应原文依据。但“由于q*无法直接采样”超出当前片段的估计说明；stopgrad方向错误：原文固定熵差而仍对τ求导，回答说阻断其参数对熵估计梯度的反向传播。未完整列冻结droll、完整Lpolicy的detached乘子损失以及更新后作用于下一轮权重，133770仍是候选分配缺口。没有后处理、改写或硬截原答；软件提示和字面缺口状态不能保证模型遵守。

不给整题科学通过、总体理解分、独立推导/算术或盲测迁移结论。没有原PDF视觉、浏览器视觉、打包或用户应用部署。下一步仍仅论文阅读，先补完整操作步骤与冻结/梯度方向核对；完整personal agent目标保持active。

## 回归与分批交付

新增25个行为用例：索引22、实际流式/历史1、前端2。专项索引65与后端17通过。父版1cffee9569有七个行为判据失败：索引2、过程问题路线3、真实SSE保存1、真实前端渲染1，均为AssertionError，非导入/签名/收集错误。第一次父版后端反证因保存sources不存在触发KeyError，保留该记录；将新测试改为显式存在性断言，重跑后以行为断言失败，不算接口异常证据。

按目录独立进程的最终完整索引1200通过、应用2643通过/4既有失败/1跳过、卫生202通过，登记64目录校验通过。应用四项仍为tag_papers generic verb、score_scale_truth真实库分布、zh_bridge_traceable面板说明、zh_unbridged_truth状态，基线59e1e605/前轮已复现，不能称全绿。完整前端147文件退出0；其后仅修改Python实现/索引测试，重跑完整Python目录，JS及其测试SHA保持。最后只修新增后端测试的缺字段断言，生产源不变，再独立重跑完整app目录并记录最终SHA。临时.venv链接已清理。

代码第一批 471e406debe7a596712dde1c7bb75f448048e155 推送，ADR/验证记录/上下文第二批推送草稿PR 52（基于PR51）；没有合并main。完整请求、原始答复、父版失败、源字/GPU/输入/终态证据在.runtime/paper_method_boundaries_20261013，保留私有。
