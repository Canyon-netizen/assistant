G-006-3 单篇显式多问句增加子问题候选选段；整句已选片段在子问题的近首位候选中时优先保留，最多额外请求三次，失败立即停止并保留已有证据。检索说明随成功、失败、中断及主动停止后的片段保存，可重开会话读取。`question_coverage` 记录检索完成与候选关联；`score_basis=question_coverage` 在引用弹窗隐藏跨问句数值，不代表答案覆盖率。多篇、清单、续读、关闭或失败的语义腿沿用原流程。见 `docs/experiments/question-evidence-coverage.md`。

G-006-2 接通作用域内语义阅读：先限定论文、小节与已展示块再排名；没有当前模型向量时不请求后端，失败时保留原取段并投递降级说明。12 题本机 bge-m3 回放未串篇，MatRAG 维度细节进入正常提示词；本轮记录的 CLIMB 参数与 MatRAG 回溯缺口由后续 G-006-3 继续检验。见 `docs/experiments/scoped-semantic-reading.md`，没有生成模型理解成绩。
G-006-82首次定义写作候选不采用，原完整科学要求不变；G-006-83仅扩展method_review v1对“无法/不能/不可[直接]从<短标识符或闭合单行数学>[直接]采样”的有限定位。原字跨度/同句编号/字面候选与未知保持，不认证对象或语义；被遮掉的代码/链接不能跨接或计入遗漏预算，谨慎/疑问保护，旧报告不回算。会话导出尚不呈现这类method_review提示。见docs/experiments/paper-first-definition.md、paper-sampling-target-review.md、ADR0101/0102及docs/handoffs/2026-10-16-paper-content-review.md。


G-006-85 温度对照不采用：相同原题/六四窗/提示和模型四次单卡原生，实际采样器温度互证、完整停止，较低温度仍漏对象/条件/后续用途且有无据较弱原因与超篇幅。默认温度/提示/调用数不变；原19项不降，字面0命中非科学支持。见 `docs/experiments/paper-method-decoding.md` 与ADR0104。


G-006-84 方法可行性待核与保存篇幅随会话MD/HTML导出：新版本1报告增有界原答/来源/负载指纹，严格重绑后保留原字/同句编号/字面候选和未知/预算；旧无指纹或漂移未知、不回算。指纹非签名/科学认证，前端与默认生成保持，不新增模型调用。见 `docs/experiments/paper-method-review-export.md` 与ADR0103。

G-006-81阅读导出：桌面核查报告/草稿经现有save_text_file写用户数据目录exports，文件名分别claim-review-<report_id>.md、claim-revision-<revision_id>.md；请求开始固定编号，只有成功回执及非空路径才确认保存。桥接未就绪/失败不回退blob导航；浏览器保持原下载文件名且只确认交给浏览器处理。报告绑定与模型调用契约不变。见docs/adr/0100-save-reading-reports-through-desktop-bridge.md。

G-006-80交付检查报告version=1：`mode`区分source/frozen，只有真实打包态且所有检查通过才置`bundle_verified=true`；源码允许检查仍为false。`checks`逐项保存passed/failed/not_applicable，`attempts`保存受控接口的network/subprocess尝试计数。构建只接受本次新报告的passed、bundle_verified=true和两项零尝试；检查数据临时隔离，报告在包外。该合同不认证GUI、安装升级或科学理解。打包态默认技能缓存为用户数据目录`skills_registry.json`，包内`skills/registry.json`仅兼容旧版只读回退，新构建排除机器缓存。见docs/adr/0099-verify-reading-bundle-before-delivery.md与docs/handoffs/2026-10-15-reading-release.md。

G-006-77/78独立事项核查候选仍不采用：分开操作能核对具体缺证，但拆解丢条件；保留原字数学前提后仍过度支持范围。G-006-79追加真实字面候选也未解决，不能挑部分成功。独立采用method_qualifiers有限“不提供/不再提供/不产生/不贡献”及英文否定动词词形，沿同句引用/原字绑定与限定待核，模型支持建议保留、句级unknown；复合术语/谨慎/已有task限定守卫保持，旧报告不回算。默认生成/核查提示/调用数与原19项保持，私人材料统计本地。见 docs/experiments/paper-atomic-claim-review.md、paper-negative-provision-scope.md、ADR0096-0098及交接15/16节。完整目标active。 本轮定向153、完整app3108通过/原同3失败/1跳过（断言错误行一致）、核查前端28、提示15/规范202通过，64目录/841规格；分批交付PR92，不称全仓或完整理解通过。

G-006-76 indexed核查思考预算及简短理由合同两候选均未证明冻结的支持/缺证/范围与严格输出条件，暂不采用。简短有效JSON仍可能过度支持，提示声明长度也不保证遵守；不以数值/限定守卫后的不足认证模型辨别。生产/提示/测试源码保持PR90，普通single/evidence与indexed v1默认不改，原19项保持；公开仅合同/不采用决策，私人材料/统计本地。提示15/规范202通过，不重复全app/前端，原同3失败不消失。见 docs/experiments/paper-review-reason-budget.md、ADR0095与交接第14节，完整目标active。

G-006-75 逐句核查使用共享完整数字组，修复混合相邻组与同一行句后绑定，代码/链接/明确数学受保护、无效组未知。报告与coverage新增claim_partition_version=2；绑定旧报告默认1，单句/草稿保留原分句，主动整答才迁移，未知版本拒绝猜选。原答/来源/默认生成/既有预算保持，不认证理解。定向104、完整app3086通过/原同3失败/1跳过（断言错误行一致）、核查前端28、提示15/规范202通过，64目录；私人核查对照与原生回放留本地。见 docs/experiments/paper-claim-citation-groups.md、ADR0094和交接第13节，完整目标active。

G-006-74 论文追问主题检索保留历史，问题/方法/概述/实验/符号/验证范围按显式当前请求选段；同步/编辑/流式一致。仅明确续读排除旧片段，解释核对可重看；补更新后用途问法沿既有原句定位。新request_focus及current_message记录保存/渲染，旧历史不补算、绑定漂移未知；预算/默认生成保持，候选不认证理解。完整indexer1291、app3065通过/原同3失败/1跳过、前端148文件退出0、规范202通过，64目录；原19项科学要求保持，私人论文测试材料留本地。见 docs/experiments/paper-current-request.md、ADR0093和交接第12节。完整目标active。

G-006-70/71 原字分段因全局预算拒绝，单次结构化parts虽双长度满足仍未证明原完整内容要求，均不接默认。所有原生内容保留、不挑字段/不裁剪/不重采样，分别报告多次聚合与单次结构化形式；定义/范围/机制/原文条件继续核对，不以短载体或结构通过宣称理解。公开仅契约/不采用决策与同事交接第8节，私人代码/适配/材料/输出/实验数据本地。私有协议12/8、规范202通过；生产/测试源码未动、不重复全app/前端，不消除既有3失败。见 `paper-verbatim-fragments.md`、`paper-structured-parts.md` 与ADR0089/0090，完整目标active。

G-006-68/69 子问题原文约束候选暂不接默认写作，原句编号/角色解释/结构有效不证明子问题与最终正文完整，原19项不增词/不降标；私人实际输出与审核留档。独立采用G69否定式无/没有梯度同句task限定回看，排除复合术语/谨慎表达，新计算标题不补正文；G65建议与待核、原字来源绑定和历史不回算保持。定向app131/前端42/规范202通过，全app2984通过/原同3失败/1跳过，不宣称全仓或理解通过；原生候选与产品词形修复分别记录。见 `docs/experiments/paper-scope-checkpoints.md`、`paper-negative-gradient-scope.md`、ADR0087/0088及同事交接第7节。完整目标active。

G-006-66/67 证据骨架后写作及固定输入延长思考候选均未满足原完整科学采用条件，不接默认流程。子问题/来源绑定、范围字段和篇幅通过不代表最终范围/阶段完整，优先排查原文→草稿→正文的信息保留；不提高默认预算、不改变生成/提示/分段或已有G65守卫。公开仅流程契约与不采用决策，私人候选、材料与具体实验数据本地留档。提示15/规范202及私有协议7通过，未改生产源码、不复跑全app制造绿灯；见 `docs/experiments/paper-evidence-outline.md`、ADR0086及2026-10-15同事交接说明。完整科研助手目标继续active。

G-006-65 新单篇核查分列模型建议与限定待核：仅复用本次实际发送同句引用的task/learned有限字面定位器，支持建议保留、句级unknown，负面建议保留，字面差异不判语义错误。草稿复核/历史/导出保持绑定，原答和citation_audit不改；默认提示/分段/思考候选未启用。定向107、核查前端28、提示15、规范202通过，全app2959通过/既有3失败/1跳过，前端148文件退出0。用户授权分批推送合并与同事Markdown；PR82已合并，功能交付PR83，见 `docs/handoffs/2026-10-15-paper-reading-handoff.md`、状态契约与ADR0085。新增私人实验材料本地留档，不认证完整科研理解。

G-006-60 暂不采用均衡复核分段：八段/2000码点内的原字布局优化不证明对象类型、量词、完成状态或复合事实支持关系。运行时与判据恢复已合并main，相关原核心17/核查8通过；历史报告不重算，不关闭数值/来源/严格解析守卫来制造通过。下一步优先验证证据类别与范围的解释，门槛见 `docs/experiments/paper-review-segmentation.md` 与ADR0084。公开不含新私人实验数据，实际材料与原型本地留档。

G-006-59 主线合并交接：用户授权推送并合并已分批交付的依赖链，并要求给同事的Markdown。以远端main116ece34为基线整合PR81，主工作区未提交改动不覆盖。补测indexer1248、agents917、workflows474/1跳过、benchmarks242、scripts513/2跳过、skills1952/46跳过；e1替身/概述可见状态按真实契约修正，目标45通过，全e1仍559通过/33失败/1跳过，样本与打包边界尚未全归因，main基线缺papertext导致3收集错误，不能宣称全量无回归。交接文档见 `docs/handoffs/2026-10-14-paper-reading-handoff.md`；预算阶段全app仍有既有3失败，合并源码不等于重建桌面包或理解达标。

G-006-58 采用默认None的可选论文思考块预算：仅明确llama.cpp/thinking=true/单篇procedure方法阅读发送，严格整数0..32767且小于实际总max_tokens，同步/流式/编辑/回落和原子配置一致。请求控制单独留档execution_verified:false，不用字符推token；同一A6000真实两次1024激活/耗尽、正文529/803 stop，科学原D8仅3满足4部分1失败、F11为5满足2部分4失败，F超600不核查，D理由934>800 unknown。3次自然退出/余1终止，DB/原输入SHA保持；零推理SDK/保存/导出重放通过。全app2933通过/既有3失败/1跳过，core368、skills157/1跳过、前端148退出0、提示15/规范202通过，64目录/820规格。见 `docs/experiments/paper-reasoning-budget.md` 与ADR0083；不自动改变推理档位、不认证科学理解。

G-006-57 紧凑方法表达候选未采用：同D六/F四原窗、F保留关系原句定位，两次首次579/594字native stop在600内但D原8项4满足4部分、F原11项4满足4部分3不满足，含无据q*不可采样、输入/梯度/固定范围遗漏。两次核查D理由1157>800严格unknown、Finsufficient，四PID自然退出/DB与输入SHA保持；私有83cad904不推，公开恢复PR79运行时，相关70/提示15通过，64目录/819规格，不冒称本轮全量回归。源码只读确认同版本独立reasoning_budget_tokens/CLI--reasoning-budget，尚未调用；下一步验证最终正文预算与原19项。见 `docs/experiments/paper-compact-method-style.md` 与ADR0082。

G-006-56 采用方法关系原文卡：同篇procedure原窗完整定义/性质/固定范围/阻断操作数/后续用途原句，合并标签、原位身份/原字/独立角标绑定，漂移未知；真实F-on525五原句重放保存/导出/DOM链接，推理0。候选提示一次同卡最终675超600、原F11审核6满足3部分2不满足，余1次预算终止；私有formatter移除，默认chat.py/prompts保持PR78，D输入不变不重跑。相关154、前端147退出0、提示15/规范202通过；全量app既有生命周期关闭超时无完整汇总、该用例单跑1通过，64目录/818规格。见 `docs/experiments/paper-method-relation-evidence.md` 与ADR0081。

G-006-55 采用无独立/单独价值函数的learned原窗提示扩展，否定/已保留限定/同句来源/跨度守卫保持；真实旧D-on517重放0→1、原字320:327、重开/导出/DOM/现有草稿目标绑定，推理0，不重算旧保存报告。关系原型7802978c仅本地：同卡两次thinking=true/4096均length、最终正文0，原19项unknown、余5次预算终止，不接默认/UI。产品相关80、前端147退出0；完整app2900通过/3既有失败/1跳过，提示15/规范202，64目录/817规格。见 `docs/experiments/paper-evidence-relation-patch.md` 与ADR0080。

G-006-54 原文多处编辑未采用：原字选区/插入与同篇来源绑定、非目标字与原式保留，单A6000七次实际stop，草稿587/555字有效但learned/bootstrapping、条件密度/归一ESS/下一轮主体仍不完整。原8/11审核5满足3部分、8满足3部分，核查supported不作科学认证。私有7bd6c087仅本地，公开恢复PR76运行时，核心354/提示15/规范202通过，64目录/816规格；只分批推送审计，不接默认或UI。见 `docs/experiments/paper-evidence-anchored-patch.md` 与ADR0079。

G-006-53 已知Ollama/llama.cpp推理投递按协议区分，新增明确服务器选项/可选认证/短探测关闭推理，未知兼容保持；同步/流式一致、布尔优先，默认档位不改。四次同卡原题对照用私有观测库77d0534c真实SSE stop与字节互证，off564/723/on517/525，思考0/6646/7030；内容仍部分不完整，不给总理解率或自动启用。见 `docs/experiments/paper-reasoning-control.md` 与ADR0078。

G-006-52 单项独立写作试验未采用：同两题六/四窗单A6000七次原字组合339/429字全部协议有效，返回/TBD/无采样原因有有限改善，task/目标密度/actor log-density与梯度角色仍不完整。原8/11审核5满足3部分、6满足5部分，额外产品缺口另列，不报总体率。私有4975eba7不推送，公开恢复PR74，实际双HTTP输入/源保持，相关70/prompt15/规范202通过，64目录/814规格。见 `docs/experiments/paper-single-item-draft.md` 与ADR0077。

G-006-51 原问题编号草稿试验未采用：同六/四原窗单A6000两次，DSGE417字编号有效但漏返回/task/TBD，FERPO688超600严格拒绝且无据不可采样；原8/11审核4满足4部分、5满足3部分3不满足，不给总体理解率。私有原型9832d9ce不推送，公开恢复PR73运行时及实际双HTTP请求原字一致，相关70/prompt15/规范202通过；下一步分项生成是假设。见 `docs/experiments/paper-requested-draft-protocol.md` 与ADR0076。

G-006-50 单篇方法+现实验证阅读结果旁保留测量/TBD/计划/数据锁定完整原句，显示独立数字角标定位、链接原片段，漂移未知；不判科学完成状态或语义遗漏。旧564字原生回答实际HTTP/历史/导出/DOM零新增推理重放四句，原答/提示/六窗不变；JSON对象/TBD等理解缺口仍在。见 `docs/experiments/paper-result-status-evidence.md` 与ADR0075。

G-006-49 限定编辑改为保存提示固定目标短语替换，模型不选跨度/整句，严格编号覆盖、非目标原字保留、CAS/缓存重绑全部目标。单A6000两次得到84字组合新句/570拟替换答、五段支持建议，原共享信号与条件保留；原8项判据不降，JSON对象/TBD等仍漏，不认证整答理解。见 `docs/experiments/paper-qualifier-targeted-patch.md` 与ADR0074。

G-006-48 支持报告下用户可从有效限定提示申请保留原文措辞草稿，专用接口/内部模式隔离普通修订，CAS/缓存/导出重验，原答报告提示不改。同卡两次生成97字/核查四p，补learned/task但省共享信号，583拟替换答不认证完整修复；新句核查不证明信息保留。见 `docs/experiments/paper-qualifier-edit-draft.md` 与ADR0073。

G-006-47 保存提示单句使用软件原字p分段，模型只回编号建议/e证据，缺乱序或非法仍unknown；旧手动/整答与默认生成保持。同卡一次1350字五项齐全可解析supported，但未专辨task/learned范围，两提示及原答保留，余两次条件预算终止，不认证理解率。见 `docs/experiments/paper-indexed-single-review.md` 与ADR0072。

G-006-46 保存限定提示可经用户点击唯一映射到单句核查；专用qualifier-run接口、防快照/原字/编号身份漂移，默认生成及原提示保持。单A6000一次668字JSON漏分项原字符，严格unknown，修订未启动、余2次预算终止；不将raw supported认证科学通过。见 `docs/experiments/paper-qualifier-single-review.md` 与 ADR0071。

G-006-45 范围词写作原型未采用：同六窗单A6000一次434字补JSON和learned限定，但省相同回报任务梯度、PPO传播及验证计划/渠道范围；零提示不等于理解完整。恢复PR67实际请求和app/tests，原型3fa25ca5仅本地；全量生命周期超时无完整汇总、单项1与恢复103通过分别记录。见 `docs/experiments/paper-range-terms-writing.md` 与 ADR0070。

G-006-44 单篇明确方法问的保存来源回看新增task/learned限定字面提示；原答不变，实时/历史/导出重新绑定原字、编号和论文块身份，来源漂移降为未知。旧服务器原生564字零新增推理重放显示两处待核对，连接已有手动逐句核查；不认证语义错误或完整理解。见 `docs/experiments/paper-method-qualifier-review.md` 与 ADR0069。

G-006-43 单篇过程问从既有原窗附最多三条方法关系/限定原字候选，不改编号或来源；FERPO请求保持。单A6000一次564字补齐输入与执行返回，JSON动作对象、learned价值函数/任务梯度限定及结果状态仍漏，只采纳定位不认证理解。见 `docs/experiments/paper-method-focus-quotes.md` 与 ADR0068。

G-006-42 默认单篇方法/现实验证问补作者结果状态与外部计划原文，显式top_k不扩展；原四方法窗与FERPO请求保持。双范围条件单A6000原生596字正确区分ECB计划/TBD，观测到动作/完整返回和任务梯度范围仍不足，不声称完整理解。源码补证、历史/导出及真实引用标签已验证。见 `docs/experiments/paper-validation-scope-evidence.md` 与 ADR0067。

G-006-41 本文位置重排实验未采用：机械顺序/优先位/预算成立，但同A6000两题原生657/648字均超600，完整性与因果表述仍不足。公开只分批推送反证与恢复，代码保留PR63；后续核对对象、条件阶段与后续关系。见 `docs/experiments/paper-method-original-order.md` 与 ADR0066。

G-006-40 单独定位观测→行动原文，四窗内补回DSGE相邻定义；实际HTTP保存/恢复原字保持，FERPO请求未改。服务器单A6000一次586字回答补出了输入/状态关系，但闭环返回字段、经济现实验证与GRPO任务梯度范围仍不完整；不是科研理解全通过。见 `docs/experiments/paper-observation-action-evidence.md` 与 ADR0065。

G-006-9 单篇模拟参数补证已完成：原12题同本机Qwen从34/38到35/38，补回N/T/场地；另外11题片段和回答逐字不变，原判据未发现退步。有限名称/单位绑定保留PDF小数及偏移，最多三段参数、总引用四段，缺失随SSE/历史保存；表格字段仍漏匹配。中文候选说明用于状态和引用弹窗，不称理解正确率；冻结条件/查询截断/百分点三项失败、超长和来源总括问题保留。见 `docs/experiments/simulation-parameter-evidence.md`。

G-006-8 单篇整篇概述增加有界只读结构选段，保留开篇/引言贡献与被问到的局限候选；具体数值、公式、方法、小节和多篇路径保留。状态与字面窗口随真实消息保存，候选不显示理解正确概率；缺结构/局限保留原取段并说明边界。六篇新留出仅 1 篇定位局限，缺口保留；同本机 Qwen 原 12 题从 31/38 到 34/38，恢复四项但新增生成器冻结遗漏，其他九题输入/回答逐字保持原结果。实际引用弹窗区分结构候选来源，不误标局限为开篇。见 `docs/experiments/overview-evidence-allocation.md`。

D-057-3 真实本地 Qwen3.6-27B 完成三篇论文正常 12 题，38 项由 agent 逐项审核，31 通过；另做三题完整本地文本诊断，10/11 通过。揭露选段、遗漏、单位与结论一致性缺口，有限样本不冒充总体理解率。见 `docs/experiments/qwen-local-paper-understanding.md`。

A-039-6 默认档将正的 max_tokens 配置发送到实际同步、流式和编辑请求；高级档倍率及旧配置回退保持原约定。见 `docs/experiments/default-output-budget.md`。

A-043-2 使用 ModelScope SDK 的 local_dir 将本次下载放到实际安装目录，避免丢弃缓存快照路径导致导入失败或借用旧权重；创建失败与取消仍不报告模型可用。见 `docs/experiments/modelscope-sdk-destination.md`。

A-039-5 在实际调用处为每条回答保存请求提供方/模型/公开端点、服务商报告名称及调用状态；历史、SSE 和导出一致。旧消息身份未知，不借当前设置补齐；逐题审核绑定完整且可归属的模型记录，名称不能验证权重。见 `docs/experiments/answer-model-provenance.md`。

C-074-13 任务库结构初始化在 SQLite 写事务内完成，冷启动并发读取不能重复加列；迁移失败整体回滚，业务 CAS 与验收回执保持原事务。A-001-5 将论文范围条放到输入容器独立一行，保留小节和整篇取消入口。见 `docs/experiments/workbench-usability.md`。

A-039-4 兼容流的 length 终态与非流式截断保存为 truncated，保留正文、原问题参数及来源；手动重试排除未完成回答和已读块，评测拒绝把截断计入完整答案审核。输出上限观测不宣称服务不可达。见 `docs/experiments/truncated-paper-answers.md`。

A-001-4 首页接入当前模型短期生成观测及论文索引库存，目录和向量计数不冒充生成/语义检索；自动过期与局部失败明确。浏览器发现并修复语义排序缺失检索器导入，读取当前嵌入模型，保留实际打分入口的回归。见 `docs/experiments/workbench-capabilities.md`。

E-001-11 纳入正文清洗依赖，保护公式与代码原始区域，并以冷启动真实文献路由验证文件、小节和片段重建。保护已有结构不等于恢复抽取时已丢失的公式；见 `docs/experiments/papertext-delivery.md`。



D-015-2 根据本地三篇论文实测修复单篇证据投递：普通问题过滤 References，显式清单与续读保留；配置上下文至少 32k 时每块上限 2400 字，小上下文和多篇仍为 1200 字。片段不足不再指示模型断言整篇不存在信息。D-057-2 提供只读快照与隔离会话评测工具，12 题的云模型理解测试仍等用户目的地授权。证据及未解决的检索缺口见 `docs/experiments/local-paper-understanding.md`。

C-041-3 将设计模式接到共享原始模型契约，真实方案、失败和个人评分保存到独立 `designer.sqlite3`；历史读取不生成，评分绑定 run 与候选，重启中的未完成请求明确中断。契约见 `docs/adr/0035-durable-designer.md`。

# 科研助手领域契约

C-041-2 将工作流方案设计与反馈接到当前模型，内置 `research_proposal` 显式绑定真实候选并保存两份报告；多视角来自同一模型，评分非实验指标，无效/截断结果不补造。计划和任务可明确选择，背景按 C-074-12 进入真实调用。契约见 `docs/adr/0034-workflow-model-agents.md`。

C-074-12 将运行受理时固定的任务/计划/文献背景接入真实 prompt 与 paper_review 模型调用，保持模板与执行参数；节点记录调用尝试及背景指纹，普通/并发/嵌套运行隔离。契约见 `docs/adr/0033-task-generation-context.md`。

C-074-11 允许明确选择、预览并确认课题文献背景材料，固定摘要/备注快照随会话、计划与任务来源保存；确认校验版本与 SHA-256，材料不冒充正文证据。契约见 `docs/adr/0032-project-literature-context.md`。

C-074-10 接入课题文献架：引用本机论文 ID，保存相关性备注与手动阅读状态，移出可恢复；变更和固定请求回执沿项目 revision 原子保存。契约见 `docs/adr/0031-project-paper-shelf.md`。

C-074-9 按用户要求参考 Polaris，统一共享明暗/系统主题的冷灰蓝配色及填充按钮前景；交互与科研契约保留。设计边界见 `docs/adr/0030-polaris-color-system.md`。

C-074-8 增加科研任务证据验收：真实终态运行与文件指纹核对，人工决定同任务完成事件原子保存；当前证据失效另行展示。实现见 `app/backend/task_reviews.py` 与 `app/frontend/js/task-reviews.js`，边界见 `docs/adr/0029-task-evidence-human-review.md`。

本文件记录已接入产品的数据与对外 API 契约。其他领域尚未在此归档，查阅对应实现与 `docs/adr/`。

## 本机节点值检查（F-030-4）

工作流配置面板默认不记录节点值。显式勾选后，运行请求携带严格布尔的
`capture_values: true`；同步与后台执行共用真实引擎，记录解析后的节点定义
及节点结果。结果分类为失败并清空之前仍保留已返回的错误对象，异常未返回
与未执行分别标记；下游参数和验收始终使用原结果，预览不参与执行。

`steps[].values` 随 SQLite 运行账本持久化，单项预览最多 32 KiB、每次有值
的预览内容最多 512 KiB（状态等元数据另计）。长文本、条目/深度限制、
非 JSON 对象、非有限数值和大整数文本化都给出部分记录标记；常见凭证
字段及本次已识别凭证的文本回显打码，不能当作通用秘密扫描器。
模型客户端密钥不作为节点输入采集，启用后仍可能含论文文本或个人数据。

即时收尾和运行历史均提供节点值展开，全部作为文本展示。旧记录明确未知，
不从当前定义或当前模型补回；查看不执行。勾选只保留本页面会话，重载后
默认关闭；已保存的值在重启后保留。预览不是完整备份，不能自动回放。
详见 `docs/adr/0017-workflow-node-values.md`。

## 可视化工作流画布（F-021-4）

定义窗口可在 YAML 与画布间切换。节点直接对应真实 `steps`，端口连线对应
`depends_on`，支持移动吸附、平移缩放、节点创建/排序/删除及完整 JSON 属性。
重命名同步依赖与上游结果表达式；仍被其他字段引用的结果节点不能删除。
依赖不会自动绑定技能参数，需在属性中显式使用 `${steps.节点ID.result}`。

`POST /api/workflows/definitions/canvas` 接受 `yaml` 及可选 `spec`，只转换、校验，
不写盘或执行。保存、校验或返回 YAML 前先应用画布；转换失败与异步冲突
保留原文和草稿。读取保存定义期间禁用编辑，避免打开或覆盖旧定义。
坐标存于 `editor.layout`，执行沿用原有内容快照与账本。未修改的源片段
保留原文，结构发生变化的片段会整理格式；YAML 锚点引用、非对象布局与
超出 JavaScript 整数精度的字段明确提示使用 YAML。详见 `docs/adr/0016-workflow-canvas.md`。

## 个人工作流定义（F-022-4）

工作流面板支持 YAML 新建、内置复制和个人定义编辑。定义存于
`data_root()/workflow_definitions/<name>.yaml`，内置资源只读；保存不运行。
定义读取/保存走 `/api/workflows/definitions/{name}`（GET/PUT），只校验走
`POST /api/workflows/definitions/validate`。更新须携带读取的 SHA-256 revision，
同名创建或旧版本覆盖返回 409。执行走原有运行入口与账本，固定到
`.revisions/<SHA-256>.yaml`，后续编辑不会改变已提交运行。
列表合并健康个人定义；损坏项在 `definition_status` 给出 partial/degraded。
校验通过只证明定义格式和引擎声明有效，技能/模型/文件可用性及科研质量
仍须实际执行验证。画布已按 F-021-4 接入，个人定义删除管理尚未接入。

## 工作流配置与会话状态（F-023-5）

卡片的“配置参数”入口只展开表单，参数区“执行工作流”才提交。搜索、折叠、
刷新及历史往返保留本页面会话的原始字段文本与运行节点，轮询/预览继续使用
同一节点；不写本地存储，重载页面后草稿消失，已执行产物仍在科研运行历史。
同一工作流请求或轮询未返回时不重复提交；失败返回后恢复执行按钮。参数声明
类型变更时采用新默认值，其余字段保留。可视化定义编辑见 F-021-4。

## 工作流运行参数类型（F-023-4）

内置模板的参数元数据、HTTP 运行入口和引擎共用 `workflows.parameters`。声明优先；未写 type 时按默认值推断 string/integer/number/boolean/array/object。科研标识逐字保留，数值形式的 ID 不强制转回文本；整数须可精确表示，列表不按逗号切分。

面板按类型生成控件并校验。HTTP 参数错误返回 422 的 `detail.errors`，在登记后台运行和组装依赖前阻止；直接引擎调用用相同解析。未声明扩展参数保持既有行为；本轮未接入 required/枚举/敏感字段管理或可视化编辑器。详见 `docs/adr/0013-workflow-parameter-types.md`。

## 论文审稿阅读范围（B-018-3）

`paper_deep_read` 的结构化审稿在 PDF 解析后执行，按字符预算读取已分离参考文献的正文。超预算按章节首尾选取；标题未识别时选取前、中、后三段。PDF 不可用时显式降级为摘要意见；无可读材料不调用模型。

- `paper_review.reading_scope` 记录提供/解析文本的 SHA-256、字符总数、实际选取比例、半开字符区间、一基解析页码与告警。比例以已提供文本为分母，不能视为论文全文覆盖率。范围由本地计算，模型不能覆盖。
- 同一范围进入模型请求、schema 修正请求与独立 markdown 审稿文件。局部阅读、未读附录和解析问题明确标注；`valid=true` 仅表示 schema 校验通过。
- 技能显式返回的非空 `markdown` 保存到统一工作流产物目录，并随历史提供预览、下载；写盘失败追加警告。读取历史不调用模型。详见 `docs/adr/0012-paper-review-reading-scope.md`。

## 探测与嵌入服务的生命周期（G-008-2）

`app/backend/degradation.py` 的后台探测由 FastAPI lifespan 启停。一轮各解析一次模型/嵌入目标；停止事件在请求之间检查，并在发布观测时与停止操作共用锁。停止后到达的成功、失败和不可测标记都不写入单例。等待线程结束时仍保留登记，避免并发启动另起一条；超时返回 false，仍可再次停止，不谎报已退出。

- 主动探测限于已有的本地模型来源与回环嵌入服务；远端 API 和远端嵌入不主动请求。嵌入端点先 `/api/tags`，只有 404 才试 `/health`，兼容 Ollama 与 llama-server。健康探测仅验证可达性，不保证模型或推理正确。
- `resolve_embed_url(stop_event=...)` 在默认端点及各本机候选之间检查取消，取消后不缓存迟到成功。单次 HTTP 的现有超时仍生效，停止不强杀请求线程。
- `PaperRetriever` 构造、FTS 和已有查询向量的矩阵搜索不联网发现服务。真正生成查询向量时按显式地址、环境变量、本机发现、默认地址选择；无服务不缓存失败，已有识别缓存过期后可发现稍后启动的服务。

## 当前模型的生成观测（G-008-3）

聊天、状态探测与手动测试按同一配置选择通道、端点和模型。Ollama 使用 `ollama_model`，其他通道使用 `llm_model`；目录可达不能证明指定模型能生成。不会因另一服务可达而自动切换客户端。

- `GET /api/llm/status` 的 `runtime` 分别报告 `configured`、`directory_status` 和生成状态 `ok/error/unknown/unconfigured`。自动轮询只读选中通道的目录，不发送生成请求。`active` 仅在当前配置有有效的短期生成成功观测时返回该通道。
- 生成观测绑定来源、规范化端点、凭证指纹和模型，最长保留 90 秒。普通聊天的有效非空回复记录成功；空正文、调用异常、未观测到结束的流不记录成功。用户取消不当成服务故障。配置变化不借旧客户端结果作证；重启与过期后恢复未知。
- 目录结论仍独立缓存 90 秒并合并并发请求。同步聊天状态、监控及环境报告只读取已有观测，不发请求；目录查询失败不等于生成失败。健康摘要统计 unknown，不把未知能力报成环境全部正常。
- 手动连接测试只向当前填写的实际聊天路径发一个短测试请求，返回 `chat_path`；不尝试生产不会使用的协议。HTTP 200 还须有协议内的非空正文；有效短回复不证明科研回答正确。已有密钥沿用仍须同来源、同地址。

## 生成失败与原问题重试（A-039-3）

普通聊天的 failed/interrupted 保存安全 `generation_error` 及原问题、论文/小节、联网、CCF、实际温度和推理档的 `generation_request`。失败不因尚未收到正文而再次请求模型；缺结束信号的流与空正文完成事件不能当成功，已有正文/思考保留为未完成。后续提示词和单篇已读块跳过 failed/interrupted/stopped 助手内容；没有回答的 failed 记录不接受断言核查。

`POST /api/chat/stream` 可携带 `retry={index,expected,expected_request}`，绑定最新 failed/interrupted 记录的快照及参数。先校验后在存储锁内再次比较并追加原问题；返回 400/409 时不生成。重试采用当前模型，新增一轮，保留新草稿和附件；历史恢复不自动请求。生成提交比较最新用户指纹，编辑、删除或已有后续消息时返回未保存，不复活旧会话。详见 `docs/adr/0011-generation-failure-retry.md`。

## 论文评分列表（A-034-2）

`GET /api/papers` 的评分来自历史 `meta_json.score`，不是本次检索分数或论文真实性结论。数字与数字字符串共用有限数解析；布尔、不可转换值、NaN/Infinity、损坏或非对象 JSON 不产生评分。

- `sort=score` 返回 `score_order=scale_groups_v1`：ratio（0≤值<1）在前、ten（1<值≤10）随后，各档内数值降序、同分按 ID。有限但范围不明的值（含恰好 1.0）标 unknown，只按 ID 列出；无可读评分最后。不同分制不归一化，不形成跨档质量排名。
- `score_coverage={total,scored}` 为全库论文数与有有限评分的篇数，含分制未知但数值可读的记录，不随查询、筛选、分页变化。缺列、库不可读或统计失败给 null；无评分是测量值 0，不能改变查询的 degraded 状态。
- SQLite 连接注册评分回调，在分页前完成排序，SQL 与卡片共用解析。排序不依赖 JSON1；旧库缺 meta_json 时评分排序返回 400，其他列表可用且覆盖未知。
- 界面在评分排序下显示全库覆盖、分制政策及每页的分组标题；没有已确认的排序政策时不生成分档标题，明确规则未知。加载期间不复用旧统计作为当前结果。

## 回复引用来源核对（C-022-2）

普通聊天的同步、流式及编辑重生成回复保存 `citation_audit`。新记录版本2核对本条回复有效数字引用组与本条 `sources` 的显式 `n`，历史版本1仍按独立数字角标解释。不按数组位置补编号，不借历史回复的来源。重复编号、缺少论文标识或地址、空原文片段均为 unresolved；引用只保存来源引用及回复中的字符位置，不重复复制片段。

- `status=resolved` 仅表示所有已识别角标可定位到本轮可读片段，不能推断论文真实、论断获得支持或数值正确。`unresolved` 明确缺口；没有角标为 `not_checked`；检查异常为 `unavailable`，数量为 null。
- `coverage=partial` 表示回复超过 1 MiB 或编号绑定超过 1000 项（版本2同组去重、跨组分别计数）；界面显示部分覆盖。代码块、行内代码、转义、Markdown链接及明确数学区域不计入版本2引用。旧会话没有报告时显示尚未核对，不能当作已通过。
- 实时与历史回放共用渲染；缺口默认展开。来源与原因只以文本渲染，不执行载荷中的 HTML。报告随会话保存，重开不重新借用当前检索结果。
- 全库按篇去重时，同篇候选中已有摘要或正文就优先保留它，避免高分标题块挤掉可读内容。只用片段与完整标题相同识别标题块，不按长度猜正文；保留原论文顺序与正文候选内的分数选择，显式单篇/多篇作用域沿用原逻辑。

## 回复逐句证据核查（C-023-2）

聊天中每条保存的助手回复可手动核查。展开面板只读取已保存报告；点击开始/重新核查才调用与聊天相同的已配置模型。云端配置会发送候选句和当轮保存片段。报告是模型建议，不认证论文真实性、引句的语义判断或科学正确性。

- 按正文及显式独立数字引用提取候选句，屏蔽代码、链接。没有引用、编号缺失/重复、无身份、空片段或仅标题保持 unknown。模型判断 supported/contradicted/insufficient/non_claim；支持或矛盾须有逐字包含于本次实际发送片段的引句，支持须覆盖所有所引编号。非法输出、伪造引句、截断、模型不可用不能变成支持。
- 最多处理前 64,000 字符的 16 段候选文本，单句不超过 2,000 字符；每来源最多 4,000 字符，总片段预算 24,000 字符。`coverage` 记录遗漏和片段限制，候选段数不是已核查事实数。`model_reviewed` 只数有效采纳的模型判断；有原文引句也不等于语义判断正确。
- C-023-3：`NumberChecker.check_literal_evidence` 用 Decimal 精确核对常规阿拉伯数值（整数、小数、符号、千分位、e 科学计数、百分数/千分数）。只在本次逐字验证的引句中找同值，不借未引用片段。独立数字角标、链接和明确识别的 P100/GPT-4 等常见型号不算实验数值；无空格的 BLEU99.9 仍核对。缺同值、超限、未判读的分数/排版指数不能采纳 supported，改为 insufficient 并保留原模型理由和证据。原容差 API 保持兼容。
- 每项 `number_check` 保存值、候选句内字符位置、缺口、未判读项和范围，面板及 Markdown 导出显示。同值出现不证明单位、指标、条件、因果或科学正确性；不推算或换算。旧报告没有此字段时显示未记录，展开/下载不自动重跑。提示词仍为 `claim_review.evidence` v1（已要求核对数值与条件），保存版本和摘要，不保存密钥或异常原文。
- 消息新增随机 `message_id`；报告绑定正文、时间、来源和 ID，模型在锁外运行，提交时重新比较。会话读改写按数据目录共用锁，原子替换文件；删除、编辑、重新生成不会复活旧报告，追加消息和改标题不丢报告。旧消息没有 ID 时按原快照比较。
- `claim_review` 随对应消息落盘。历史和流式终态都挂载同一组件；字符位置、逐字引句、论文/块标识可回查；没有全局通过、分数或置信度。失败报告仍可保存为未知并重试，写盘失败则明确未保存、不能下载。

`POST /api/chat/claim-review/{status,run,export}` 接受 `session_id`、整个消息数组的 `index`、`expected={content,ts,sources,message_id}`。快照不符返回 409，非法定位 400；运行回执区分 ok/busy/changed/storage_error。下载另带本次 `report_id`，防止同秒重算取到另一份报告。最多同时运行两次，重复核查同条回复返回 busy。

## 首次配置（A-016-2）

`onboarding.json` 的 `setup_status=completed/skipped` 与论文导入进度独立，按用户数据目录保存，跨浏览器端口及后端重启。`GET /onboarding/status` 的 `setup` 返回 `status`、`should_open`、`reason`；只有 new 自动打开。旧安装已有论文、手动模型配置或旧 done 状态返回 legacy；文件或库不可读返回 unavailable，不猜新用户，不覆盖损坏文件。

- `POST /onboarding/complete` 接受 `outcome=completed/skipped`，原子保存后才确认；保留导入字段，失败返回 503。界面仅确认成功后关闭或刷新；设置中可重新打开。
- `POST /onboarding/configure` 校验 Ollama/OpenAI 兼容来源、HTTP/HTTPS 地址和模型，显式保存 provider。聊天与科研工作流用同一已存设置构造客户端；这不证明模型实际可用。
- 此端点与普通 `POST /settings` 共用候选配置保存：磁盘原子替换成功后才更新原内存对象；写入失败保留旧内存与文件并返回 503，没有 accepted 更新返回 applied=0。成功回执密钥打码。
- 留空沿用密钥仅允许相同来源及端点；实时测试的已存密钥哨兵也由后端核对。换地址须重新填写，不将旧凭证转发到新服务。
- `GET /onboarding/models?url=...` 从后端读取 Ollama `/api/tags`，请求总等待上限 4 秒、响应体上限 1 MiB；访问失败与真实空列表分开。旧地址迟到响应不能覆盖新列表。
- 向导连接测试使用当前填写，不自动保存，35 秒后显示超时未知；字段或来源改变即撤销先前结果。当前通用探针只验证模型服务/聊天 HTTP 路径，界面明确推理结果尚未验证。

## 个人论文订阅（C-073-2）

当前订阅在 `arxiv_daily.json`，管理端与技能及每日扫描共用这一源。
`GET /api/proactive/paper-subscriptions` 返回当前 `subscriptions`、订阅
配置的 `revision`、`active_count` 及调度范围；不返回 seen。POST 创建，
PUT `/{name}` 完整编辑，写入带读取时的 revision。字段为 name、keywords、
categories、max_results（1..50 整数）和 enabled（严格布尔，默认 true）。
名称重复或配置版本变化 409，不存在 404，非法字段 422，存储不可用 503。

暂停只令 enabled=false，保留去重记录；恢复沿用 seen。保存不联网、不立即
扫描，已有论文属于最近扫描快照。应用关闭期间不执行每日调度。全部暂停
的扫描状态为 paused，配置不可读为 error，二者不能当成没有订阅。
digest 的 seen_update 为 saved/no_new/not_requested/subscription_changed；
扫描期间本订阅被修改时不回写旧配置。详见 ADR 0019。

## 可观察的论文扫描（C-073-3）

`/api/proactive/paper-scans` GET 最新记录，POST 受理（202）；GET `/{id}`
查进度，POST `/{id}/stop` 请求停止，GET `/{id}/result` 下载已存归档。
请求含 request_id（32 位小写十六进制），analyze/force（严格布尔），可选
subscription_revision。相同请求/选项幂等；活跃扫描或过期订阅 409，参数
非法 422，记录/配置不可读 503。界面默认仅检索，不构造模型。

记录位于 data_root()/paper_scans.db，自动与手动共用活跃任务。stopping
等待在途请求结束并保留结果；预算/退出为协作式中断，重启把无活线程的
未完成记录恢复为 interrupted。扫描线程独立，不占每日提醒循环。结果归档
先于 seen 合并，落盘失败不吞去重；漏分析/部分抓取失败为 partial。后续空
扫描不丢原归档，读取失败不展示缓存完成数。详见 ADR 0020。

## 扫描历史与阅读标记（C-073-4）

GET `/api/proactive/paper-scans/history?limit=20&before=<游标>` 按受理顺序
分页，返回 items 与 next_cursor（末页 null）；limit 为 1..50。最新任务也
按受理顺序判定，不依赖系统时钟递增。GET `/{id}/papers` 显示已保存的
快照及当前阅读标记；下载与展示均核对归档 scan_id，缺失 404、不可读或
身份不符 503。选择旧快照不改变当前任务进度，不重新检索或分析。

PUT `/api/proactive/paper-reading` 必须完整包含 scan_id（旧版最新结果可为
null）、paper_id、is_read（严格布尔）和 revision（非负整数）。论文必须
在指定实际结果中；按保存的完整 ID 区分版本。记录在本机 paper_reading.db，
不改论文库与归档。SQLite 写事务内核对 revision，版本冲突 409；输入
非法 422，不存在 404，存储不可用 503。没有记录返回 is_read=false、revision=0，
表示“未标记”；只有明确操作和成功回执才显示“已标记已读”。点击卡片
不改变阅读状态。读取失败保留真实论文，reading=null、reading_status=unavailable，
界面显示未知并允许重读。详见 ADR 0021。

## 科研任务（C-074-2）

任务属于当前用户的数据目录，独立于论文库。任务不依赖模型、嵌入服务或网络，应用重启后保留。

- `title`：用户填写的名称，去掉首尾空白，1 至 300 字符。
- `due_at`：Unix 时间戳，单位秒。API 也接受包含时区的 ISO 日期，拒绝无时区日期；界面按设备本地时间显示和输入。
- `remind_before_minutes`：提前提醒的分钟数，整数 0 至 10080，默认 60；0 表示只在截止时提醒。
- `task_status`：持久化的任务状态，`pending` / `in_progress` / `completed`。
- `status`：显示状态。未完成且已到截止时间时为 `overdue`，其余与任务状态相同。
- `notification_stage`：当前阶段 `upcoming` / `overdue` / `null`。
- `reminded`：当前阶段的提醒已经显示或确认。提前阶段与截止阶段分别记录，确认提醒不等于完成任务。
- `revision`：安排的版本。修改截止时间、提醒提前量或重新打开任务后递增，旧版本不能确认新提醒。

| API | 请求 / 行为 |
|---|---|
| `GET /api/proactive/task-reminders` | 返回真实任务；`include_completed=true` 包含已完成任务 |
| `POST /api/proactive/task-reminders` | 必填 `title`、`due_at`；可选 `status`、`remind_before_minutes` |
| `PATCH /api/proactive/task-reminders/{id}` | 修改以上字段；完成与重新打开分别传 `status=completed`、`status=pending` |
| `DELETE /api/proactive/task-reminders/{id}` | 删除该任务 |
| `GET /api/proactive/task-reminders/due` | 查询当前需要提醒的任务，不确认、不消费提醒 |
| `POST /api/proactive/task-reminders/{id}/ack` | 确认提醒；界面传 `stage`、`due_at`、`remind_before_minutes`、`revision`，防止确认过期载荷 |

不存在返回 404，过期提醒返回 409，非法字段返回 422，存储失败返回 503。不能把读取失败当作空任务列表。

应用可见时每分钟检查，启动及恢复到前台时补查。应用关闭期间没有系统通知；未处理的到期任务在下次打开时提醒。具体选择见 `docs/adr/0002-local-task-reminders.md`。

## 论文关联科研任务（C-074-3）

创建任务可含 `source={kind:paper_scan,scan_id,paper_id}`，此时必须带 32 位
小写十六进制 `request_id`。只接受实际扫描中的完整论文 ID；标题、链接、
扫描日期和结果摘要指纹由后端读取保存，不接受客户端填写来源标题/链接。
已登记的新扫描必须提供其扫描号；旧版无号结果可传 null，后续只保留来源
信息，不把最新扫描冒充旧版快照。创建不改变阅读状态、不检索、不调用模型。

任务返回 `source`、`source_status=ok/none/unavailable`、`source_reason` 和
`request_id`（手工旧任务可为 null）。来源、任务变更与创建回执同库原子
保存。相同号与创建内容返回原任务，原任务被编辑时返回当前状态；内容变了
或原任务已删除返回 409，不重复创建。GET `/api/proactive/task-reminders/requests/{request_id}`
可核对已存回执，未找到 404，记录损坏 503。编辑不接受 source/request_id。

GET `/api/proactive/task-reminders/{id}/source` 返回已存来源，以及
`archive_status=available/unavailable/snapshot_only/none`、原因和可用的原
扫描记录。归档缺失、身份不符或摘要指纹变化均 unavailable，仍保留任务和
来源信息。来源记录缺失/损坏不伪装成手工任务，显示未知；不影响可读任务的
编辑与完成。删除任务沿用既有变更历史保留约定，来源与创建回执一起保留，
不因旧创建请求再现任务。详见 ADR 0022。

## 真实实验材料报告（B-019-3）

report_generator 保留 outline 骨架，新增 generate：从明确结果目录生成
实际配置、指标、CSV/TSV 与笔记正文和材料快照；render 支持相同内容读取，
显式 root 覆盖大纲 root。内置 experiment_report 要求 result_root，直接
调用 generate；不调用模型、不推断未跑过的实验、显著性或复现成功。

生成读取上限为 100 项、扫描 10000 项、单项 2 MiB、合计 16 MiB；文本
正文限 16000 字符、表格 30 行。来源带实际字节 SHA256，缺失、解析失败、
越界或超限明确说明。符号链接目录不递归，文件解析后须在所选目录内。

技能返回 report_delivery={directory,files,manifest} 的有界快照；引擎
验证路径、大小、摘要与清单后保存材料及 ZIP，只在成功落盘后返回
steps[].bundle_path。包内包含 report.md、sources.json 和已读取的原始
材料；图表相对链接可用。包失败保留正文并提示 partial；下载沿用已有
workflow_runs 边界。历史/任务运行从已保存路径交付，不重新读原目录。
详细契约与限制见 ADR 0024。

## 任务关联科研运行（C-074-4）

`POST /api/workflows/{name}/run` 可带 `task_id`（真实任务的 32 位号），
此时必须提供固定 `run_id`、异步模式和 `interactive_human=true`，不能
自动同意人工节点。任务入口只打开配置，保留已有参数草稿；执行按钮才提交。
论文任务在没有原草稿时预填完整 arXiv 版本和任务关注点，运行对象仍以参数为准。

关联运行保存 `task_context={id,title,source}`（受理时的任务及原始论文来源）
与 `task_request_hash`，不复制全部任务安排或默认记录节点正文。关系与运行
同库原子登记；失败时不执行引擎。对该号与原始请求内容的重试确认原运行，
不重新校验已经删除的任务或模板，不再次执行；不同请求返回 409。普通运行
沿用既有重复号拒绝和历史不可用时的降级执行约定。

`GET /api/proactive/task-reminders/{id}` 读取真实任务；`/{id}/runs`
以 limit（1..50，默认 20）和 offset（0..1000000）分页读取其已登记运行，
返回 task_id、runs、total、next_offset。缺失任务 404，损坏/缺失关联或
运行记录 503，不能当成空列表。运行状态仍为 pending/running/ok/partial/
failed/interrupted，产物复用现有预览和下载边界。运行完成不自动完成任务，
停止或应用退出后的中断也不自动重跑。受理时来源在任务后来修改/删除后保留。
来源仅表示任务的来由，不能证明本次参数、实际读取论文或模型结论正确。
详见 ADR 0023。

## 科研日报与周报（C-071-2）

`app/backend/research_reports.py` 从用户数据目录的 `sessions/*.json` 、`tasks.db/task_events` 与 `workflow_history.db` 聚合，报告存入 `research_reports.db`。不调用模型、不联网、不启用遥测。统计范围为保留的用户/助手消息与已记录的任务变更，还包含登记后的科研工作流终态，不含独立检索、反馈或已删除的对话。

- 日期按设备本地时区；旧消息无时区时按本地时间解析，包含时区的消息先换算。每日区间为当地 00:00 到下一日 00:00，周报为周一至周日。
- `metrics.conversations` 为期间活跃的不同会话数；`user_messages` / `assistant_messages` 为真实消息数。`tasks_created` / `tasks_completed` 按任务 ID 去重；`by_type.task_completed` 是完成操作次数，重开后再完成可增加操作次数，不增加同期间不同任务数。
- 任务变更与任务写入在同一 SQLite 事务内；删除任务保留历史变更，确认提醒不计完成。旧库没有变更历史，不根据 `updated_at` 猜完成日期，`sources.tasks.tracking_since` 明确记录历史起点。
- `status=ok` 为已接来源均可读，`partial` 只呈现已读记录及 `warnings`；整条来源不可读时相关 `metrics` 为 `null`（未知），不填零。尚未接入的来源始终在 `scope` 中排除。
- `finalized` 表示统计期间已结束，不表示所有来源完整。周报只有当前和上一完整周来源都完整时才返回 `comparison.delta`；本周未结束/历史缺口不计算增减。
- 应用启动及每分钟补存最近已结束的日、周；成功归档跨重启去重，临时读取失败会重试。应用关闭时不运行，重新打开补最近期间，其他日期可手动选择。`C8_SCHEDULER_ENABLED=0` 关闭自动归档。

| API | 行为 |
|---|---|
| `GET /api/proactive/daily-report?date=YYYY-MM-DD` | 默认今日；过去期间优先读已结束的归档，没有归档则生成并保存 |
| `POST /api/proactive/daily-report/generate?date=YYYY-MM-DD` | 默认今日；显式重算并覆盖指定日期，不追加活动 |
| `GET /api/proactive/weekly-report?date=YYYY-MM-DD` | 默认本周；指定日期归一到该周周一 |
| `GET /api/proactive/reports?kind=daily\|weekly` | 返回最近 100 份该类型报告的元数据 |
| `GET /api/proactive/reports/{id}/download` | 下载已保存报告的 Markdown，ID 为 `daily:日期` 或 `weekly:周一日期` |

非法日期/类型返回 422，不存在返回 404，归档存储失败返回 503，不能报生成成功。归档只保存会话标题、任务名、数量及时间，不复制完整消息；普通查看已结束归档不会因之后删除原会话而重算。

## 科研运行与产物（C-070-2）

C-065-2 人工确认：面板异步运行携带严格布尔 `interactive_human=true`，
不能同时 `auto_approve`。真实 `human` 节点暂停后续并返回活动 `approval`
（request_id / step_id / expires_at / 有界打码 preview）；
`POST /api/workflows/runs/{run_id}/approval` 接受 `step_id`、`request_id`、
布尔 `approved`。旧节点、重复、过期、停止、结束或重启后的决定返回 409。
收到决定后仍须读取真实状态，不等同于下游完成。

每步历史 `human_decision` 保存标识、状态和时间，默认不保存确认预览正文。
同意继续，拒绝/过期失败且不能被 `on_error: skip` 绕过；等待时停止即时
唤醒，关服记 shutdown，中断恢复不自动放行。默认时限 1800 秒，human
可设 `approval_timeout_seconds=1..86400` 整数秒，同时等待最多 8 次。
未知输入或不可读预览不能同意，部分预览明确说明。详见 ADR 0018。

`workflows/engine.py::run_workflow` 是统一持久化入口，聊天和面板共用 `workflows/history.py::RunHistory`。数据库 `workflow_history.db` 在用户数据目录；保存稳定 ID、模板 SHA-256、时间戳、状态、步骤验收及产物引用，不保存输入参数、prompt 或步骤正文。

- 聊天自动编排通过真实引擎快照推送运行 ID、进度与完整验收；待确认卡异步提交，回执和轮询固定绑定原消息。卡片可停止后续步骤、查看记录、预览与下载产物；历史会话只读恢复原运行，确认失败不越过确认执行。断开聊天不假报线程停止，记录仍保存于账本。详见 `docs/adr/0008-chat-workflow-lifecycle.md`。
- 面板异步提交先事务登记，立即返回句柄；重复 ID 返回 409。每步和终态保存，查询先读有上限的即时缓存，缺失时读账本。直接调用引擎也生成 ID 并记录。
- `POST /api/workflows/runs/{run_id}/stop` 请求停止后续步骤。`stop_requested` 回执表示请求已接收，当前步骤还可能执行；查询的同名布尔字段与 `current_step` 明确等待状态。当前步骤返回后保留其结果和验收，未开始的步骤标 skipped，终态为 interrupted 且 `stop_reason=user`；已有执行失败保持 failed。停止不回滚已有产物或投递。
- 停止请求幂等，已结束运行返回 `already_finished` 而不改结果；记录不存在返回 404、非法 ID 返回 422、存储不可读返回 503，进行中但没有活动控制器返回 409。终态持久化保存 `stop_requested` 与 `stop_reason`，控制器不跨重启恢复。详见 `docs/adr/0004-cooperative-workflow-stop.md`。
- 单进程桌面启动时，旧进程的 pending/running 改为 interrupted，保留已完成步骤和产物，未完成步骤标 skipped，不自动重跑。实际退出时间与执行耗时未知：`elapsed_ms=null`，`interrupted_detected_ts`/`ended_ts` 为本次发现时间。
- 同秒、同名、并发运行用独立随机后缀的目录。文件保存在 `workflow_runs/`；预览和下载共用解析符号链接后的普通文件边界。超过 4 MiB 的文件下载查看，不静默截断。文件被清理时记录仍在，读取明确报错。
- 历史失败不伪装成没有记录；存储降级通过 `history_status.state=unavailable` 返回，仍保留实际执行产物。只有早期文件、没有账本记录的产物独立列出，不猜成功或验收。
- 报告按终态时间统计不同运行，区分 ok/partial/failed/interrupted，pending/running 不计完成；中断按发现日期记录，不猜原退出日期。`sources.workflows` 提供历史起点和未知/部分覆盖；旧归档保持原始快照。报告按钮打开运行详情，不重跑。

## 复现指标核对（B-013-3）

`code_reproduce` 的用户实验命令用成功 stdout 中唯一的 `RESEARCH_METRICS: <JSON>` 行提供本次测量。`metrics_capture.state` 为 captured/missing/invalid/not_executed，captured 的 `producer` 绑定本次步骤序号、命令与退出码。安装命令、stderr、旧日志、失败执行和干跑不提供有效测量。

- 测量与用户参照均为 `schema_version=1`、非空 `conditions` 和 1 至 100 项 `metrics`。条件包含非空 dataset/split，最多 32 项平铺文本或有限数字；按完整条件及类型严格比对。每项含唯一 name、显式 unit、有限数字 value。参照还必填 source、非负有限 atol/rtol，不推测单位、不转换百分比。
- 核对计算 `delta=observed-reference` 和 `allowed_delta=atol+rtol*abs(reference)`，绝对差不超过界限才为 in_tolerance。返回 verified/deviation/partial/unverified/invalid，逐项标明缺测量或单位不一致；条件不一致时不比较。多标记、重复 JSON 键、空指标、非法数字、布尔值或数字字符串均拒绝。文档最多 64 KiB。
- `repro_bench` 增加 `reference_metrics`（参照 JSON 的绝对路径，默认空）与 `repro_venv`（是否建立隔离环境，默认 true）。metrics_check 为独立的确定性 agent 步骤，无 LLM 也保存 Markdown 核对表；agent 的结构化结果可通过 `markdown` 字段指定人读产物，验收仍针对结构化结果。后续报告只引用核对结果。
- 核对范围为 numeric_consistency_only，参照 status=user_provided 并保存文件 SHA-256。数值符合不能证明论文出处真实、实验协议正确、环境一致或统计显著性。参照之外的测量独立列为未核对。详见 `docs/reproduction-metrics.md` 与 ADR 0005。

## 复现命令环境（B-013-4）

`code_reproduce` 增加 `python_executable`，原模板通过 `repro_python` 传入。用于创建 `.venv`，源码态默认当前解释器，打包态默认外部 python3；缺失或不可执行时返回明确错误。工作目录与环境目录为绝对路径，默认不升级 pip。conda 声明不能作为 Python venv 依赖安装，须使用明确准备好的 conda 环境。

- `steps[].venv_dir` 绑定依赖及实验的目标环境。真实执行时校验环境存在，再设置子进程 PATH/VIRTUAL_ENV、关闭用户 site，去除继承的 PYTHONHOME/PYTHONPATH/PIP_TARGET/PIP_PREFIX/PIP_USER；pip 要求虚拟环境。父进程环境不变。环境不可用时停止，不回退到全局命令。
- `execution_environment` 含 mode=venv/current、state=planned/configured/unavailable、scope=command_context、venv_dir/base_python/notice。configured 只说明命令上下文已配置；用户的绝对解释器、conda run、显式 pip 配置或命令内环境覆盖不重写，不能据此认定实际实验环境与论文等价。关闭 venv 使用现有上下文。
- 干跑只保存清单日志，不执行环境创建、安装或实验。日志标明目标环境，不能声称没有写任何文件。详见 ADR 0006 与 `docs/reproduction-metrics.md`。

## 复现仓库绑定（B-013-5）

`core/reproduction_repository.py` 以本地 Git 核对目录自身、origin 身份、完整 HEAD、请求版本与已跟踪文件，返回 scope=origin_head_and_tracked_files_before_commands 的绑定。已有目录不自动 checkout/fetch/清空；新克隆支持 branch/tag/完整 SHA，SHA 定向取回后 detached checkout。tracked 改动或 assume-unchanged/skip-worktree 无法绑定。

- `code_reproduce` 增 prepared_repository/require_repository。原模板 require_repository=true，传入 prepare 的绑定及当前来源/ref。准备绑定缺失、请求不一致、目录/source/HEAD 在交接后变化时不执行；每条命令启动前重验，安装后 tracked 改动阻止实验。未声明来源的直接本地执行保留为 repository.state=unverified。
- 核对表附仓库证据，完整 commit 与脱敏来源可追溯。仍只判断指标数值一致性；官方来源、远端最新、未跟踪文件、执行中的自修改与外部代码未验证。
- 流程产物参数头的 repo_url 去除 URL 用户信息、查询和片段，不修改执行参数，不声称 shell 命令及脚本输出已通用脱敏。详见 ADR 0007。

## 可管理的个人记忆（C-005-2）

设置 → 个人记忆可手动保存、修改、删除跨会话的方向与偏好，并控制新生成是否
使用。默认关闭，记录在用户数据目录 `long_term/default/profile.json`，复用旧
长期事实；切换模型 Profile 不切换个人身份。每项内容最多 800 字符，新增最多
200 项，每轮完整背景最多 2000 字符；整项放不下就略过，状态明确显示条数。

- `GET /api/personal-memory`，`PUT /api/personal-memory/settings`（严格布尔 enabled），
  `PUT /api/personal-memory/facts`（key/value 文本），`DELETE /api/personal-memory/facts`（key）。
  输入拒绝 422、不存在删除 404、存储故障 503；不静默截断或伪装空库。
- 同进程跨实例锁和原子替换保护事实与开关，损坏文件不覆盖。普通发送、编辑重答、
  SSE 与兼容回退使用同轮快照；失败继续聊天但明确没有使用个人记忆。
- 使用状态随助手消息保存，历史恢复同轮状态；事实不冒充论文证据，不额外复制进
  状态载荷。开启后随当前模型请求发送，云端模型也会收到；关闭/删除影响之后的
  新生成，已经生成的会话保留。本批不自动从聊天提取。详见 ADR 0025。

## 科研项目工作台（C-074-5）

主动 → 科研项目保存目标与用户维护的六阶段研究安排，关联已有科研任务。
项目跟随数据目录，位于 `research_projects.db`，不随模型 Profile 改变。
项目阶段/归档、任务的用户完成标记均不代表科研验收通过；执行状态由运行账本读取。

- `/api/research-projects` GET/POST，`/{id}` GET/PATCH，`/{id}/tasks` PUT/DELETE。
  创建固定 request_id，重复同内容不另建；修改与关联必须携带当前 revision。
  旧版本 409，存储损坏 503；任务缺失与读取失败分开显示，保留关联时标题。
- 六阶段：literature/idea/idea_review/experiment/writing/paper_review。归档可恢复，
  关联移除不删任务；最多 200 项目（含归档）、50 任务/项目，目标最多 3000 字符。
- 详情读取真实任务及最新关联运行，沿已有工作流入口配置、查看全部运行与产物。
  不自动执行、不混合课题；独立课题会话接线见 C-074-6。详见 ADR 0026。

## 课题会话背景（C-074-6）

主动 → 科研项目 → 开始课题会话，使用已保存目标创建独立会话，普通会话不继承
工作台选择。会话保存固定课题身份，每轮读该项目最新目标与手动阶段；目标随
当前配置模型请求发送，入口明确说明云端模型也会收到。

- `POST /api/chat/sessions` 课题分支仅接受 project_id/request_id，固定请求号幂等；
  普通/其他课题会话冲突 409，坏文件和保存失败 503，不覆盖已存身份与历史。
- 普通、编辑、SSE、兼容回退和停止保存共用当轮快照，状态记录实际目标 revision。
  归档/缺失/不可读明确不使用目标，继续回答；普通会话 state=none。
- 背景以 JSON 字段呈现，总长最多 7000 字符，保持目标原 3000 字符限制。
  不冒充论文来源，不改变研究阶段、不授权任务执行，也不收窄论文库检索。
- 失败重试核对原课题绑定，读取同课题最新目标；历史显示当时使用的版本。
  范围未确认时阻止发送，迟到的会话读取不覆盖当前会话。详见 ADR 0027。

## 课题行动计划到真实任务（C-074-7）

主动 → 科研项目 → 课题行动计划。当前模型按单个已保存目标异步起草，
或离线手工编写 1–7 个步骤；每步保留说明、预期产物、验收要求和工作流建议。
模型失败、截断或坏结构明确失败；停止接收和重启中断不冒充已取得计划。

- 计划持久化在 research_projects.db，固定请求号、目标与计划 CAS；目标变化
  后需核对当前目标重新保存，归档课题禁止生成/确认新任务。
- 明确截止时间后点击「确认创建 N 个科研任务」，SQLite 同事务写真实任务、
  事件、批准时快照、课题关联和确认回执。重试不重复，失败全回滚。
- task_plan_sources 与创建回执来源登记共同判读。工作流受理和历史保留批准时
  目标/说明/产物/验收，不自动填入代码或文件路径，不自动执行或标记科研完成。
- 计划卡片读实际任务和运行账本，验收失败或产物缺失不会变成科研成功。
  普通任务保持原上下文；跨库原子提交需回滚日志，WAL/memory 明确拒绝。
  详见 ADR 0028。

## 长生成期间的聊天响应（A-039-2）

同步模型流经 `core/async_stream.py` 在线程迭代，32 项有限队列保序传递文本、思考与 usage；满队列等待，不丢片。检索、会话写入、普通 `/chat`、编辑重答和非流式回退在线程运行。模型尚未完成时，其它 API 与科研任务停止请求仍可响应。

- 聊天断连关闭已建立的 urllib 流 socket，读取线程负责响应和迭代器收尾；响应头之前与非流式请求仍受原超时约束，不宣称远端计算已停止。
- 已产生片段以助手消息保存 `generation_status=stopped`，保留 thinking/sources/scoped/scoped_paper/workflows；重开显示「已停止 · 内容未完成」。没有片段不制造空助手消息。完整回复在 perf/done 之前写盘。
- 生成观测 `error_code=cancelled` 对应 unknown、reachable=null、evidence=generation_cancelled；监控 `llm_stats.cancelled` 单列，主动停止不计模型故障。
- 并发判据从独立 HTTP 客户端发请求并计时，必须在模型闸门未释放前收到响应。旧心跳首次运行发生于同步阻塞之后，不能作为不阻塞的证据。详见 ADR 0009。

## 科研工作台与界面层级（A-001-3）

默认首页改为科研工作台：真实课题、待推进任务与近期运行。主导航有文字标签，课题与文献独立入口；课题详情分目标、计划、文献、任务与产物四页。切页保留草稿，所有进入仍经 Chat.setActivity。聊天独立显示输入区，高级选项折叠且保留启用提示。沿用 Polaris 冷灰蓝主题；读取失败和未核对科研证据的边界保留。旧主动项目子页仍可被程序调用。详见 ADR 0036。

## 单篇明确参数证据（G-006-4）

限定单篇的参数问题新增只读符号赋值候选。窗口与引用/提示词一致，状态区分查找不足和语义降级，失败消息保存同一状态。赋值候选不证明默认值；明确 TLDR/笔记标记不当作核实正文。固定题与迁移边界见 `docs/experiments/parameter-evidence.md`。


## 自然语言参数与阶段证据（G-006-5）

单篇参数补证增加有限名称别名和明确训练阶段；回执按最终窗口中的名称/阶段组合记录，不以一阶段命中覆盖两阶段比较。References 混块只恢复明确字母附录设置标题后区间，保留原标签、偏移和恢复提示；范围、未知阶段、摘要/笔记及扫描限制不冒充完整依据。LatentSkill 四项数值进入引用，TransMem 只增加说明；这些不是模型理解评分。详见 `docs/experiments/named-parameter-evidence.md`。


## 公式原字符与损伤提示（G-006-6）

明确数学环境在正文清洗时逐字保留；识别空白断裂仅用于边界和诊断，不猜修复。引用/参数/全文窗口不投递已识别的半截公式；参数条件按实际窗口重新核算。来源诊断随提示词、来源卡、弹窗和会话历史保存，全文边界使用 UTF-16 显示坐标。未识别或未验证不意味着没有公式或推导正确。固定题保留原证据，但 MMR 公式专问在前后版本都未召回原式，理解成绩仍未获得。详见 `docs/experiments/formula-evidence-fidelity.md`。


## 公式专问的正文候选（G-006-7）

单篇明确公式问题加入有限数学表达式候选，复用已有子问题向量；指定符号必须出现在实际表达式中，定义问题优先定位赋值原式。未标记的表达式行是线索，不证明原式完整或推导正确。参数与公式同块时仍以实际参数窗核算关联，预算删掉的候选不报为已投递。SSE、来源卡、弹窗及重开历史保留候选/缺失与损伤提示。真实 MMR 专问补回原式；MatRAG Sl(ei) 和 HiComm qi 原本已有来源，不冒充新增召回。原固定/迁移 16 题的 64 个来源 ID/顺序保持，理解仍未评分。详见 `docs/experiments/formula-evidence-recall.md`。


## 本地论文答案审核回执（G-001-2）

真实论文评测脚本将空答、EOF、超时和保存的中断状态区分为失败/未完成，保留已收片段、实际来源及运行指纹。生成后输出绑定题集、结果和模型元数据的逐项审核模板；已核对结论需声明 human/agent 身份并提供答案与原文引用。未评不算零分，完整文本诊断单列，不自动调用判分模型或生成总体理解分。原12题真实本机失败链路记录0成功、38条未评，48个来源保持；不是模型理解成绩。独立CLI可重开审核包，见 `docs/experiments/paper-qa-review.md`。


## 科研引用可读与模型身份（G-006-10）

长引用弹窗约束在视窗内，标题/关闭固定，正文原文滚动可读；页面滚动及窗口变化关闭，正文滚动保留，重新打开从开头阅读。当前配置模型通过生成端相同解析器读取，与保存档案及历史请求身份分开；两级身份端点都携带依据字段，旧接口/错误响应不冒充当前，设置保存成功后才刷新徽标。真实历史原文首尾与同小节全文跳转已核验，当前模型临时变化不覆盖历史身份。既有三篇12问35/38保持，不把UI修复当理解增益。详见 `docs/experiments/research-evidence-ui.md`。


## 单篇方法理解与数值解释（G-006-11）

明确方法专问选择该子问题自己的语义候选，单问也适用；限定单篇的受信任提示保留原文明示的输入变换、训练/固定条件及停止规则，区分百分点与相对提升，不注入论文答案。原三篇12问所有回答重新生成和逐项审核，冻结关键点35/38→38/38；扩展四篇仍暴露方法正文漏选、空标题/派生总结/参考文献混杂和未经支持的冻结声明。结果只证明定向改进，未生成全库理解分。详见 `docs/experiments/paper-method-understanding.md`。


## 方法正文定位与迁移边界（G-006-12）

明确单篇方法问句有界只读扫描，恢复明确结构标题并过滤已识别空标题、派生笔记、相关工作/参考列表和示例提示续页。方法引文是原字符窗，参数/公式优先级与指定范围保留；候选/缺失状态经过请求、SSE和历史，未提训练不证明冻结。原12问重新生成审核38/38保持，四篇开发样本关键输入有所恢复，但两篇冻结新样本出现取段和梯度状态解释退步，不称迁移成功或全库理解率。详见 `docs/experiments/paper-method-body-evidence.md`。


## 方法相关性保持与训练状态区分（G-006-13）

普通单篇方法问保留有正文边界的专问语义候选，恢复混合大小写Roman方法标题，排除未明确请求的artifact/逐种子诊断。有效明确参数/公式原窗仍保留优先级，非法偏移不能绕过过滤。可信提示区分训练梯度阻断、其它损失更新和全部参数冻结。

原三篇12问真实重答审核38/38冻结关键点保持，六篇已见开发样本中的规划取段与梯度解释改善；两篇新选样本仍有训练阶段依赖解释错误和方法正文未投递。无总体理解分，不宣称迁移或复现成功。20问生成于a04e0476，审核后参数边界修正d0eb7fa3的20个上下文逐字未变，未重新生成答案。最终索引1026、应用2402通过/1跳过；详见 `docs/experiments/paper-method-relevance.md`。用户明确授权后已停止本轮18769专用模型，11450嵌入服务保持可达。


## 未识别方法章节与候选状态（G-006-14）

普通方法问在明确编号/Markdown/Roman正文边界内使用操作或递推线索，未知小节不继承方法身份；提示示例/参考/开发附录续页仍受保护，实验图表分行标签保持辅助上下文。相邻可读正文可共用有界原字符窗，拒绝边界断开；参数/公式与指定范围保持优先级。`method_section_basis=literal_body_boundary`仅说明正文边界线索，角色按实际窗核算，条件/训练线索不自动计流程。

已见11篇20问仅做真实检索对照，没有重新生成答案或新理解分。原三篇12个模型上下文逐字保持，22条旧检索锚点仍投递；理论论文方法正文恢复，扩展窗口仍有变化和缺口。最终索引1038、应用2404通过/1跳过；专用生成模型保持停止。详细边界见 `docs/experiments/paper-method-semantic-retention.md`。


## 课题索引文本选段交接（C-074-14）

活跃课题在架文献支持本机索引文本浏览、连续窗口和明确选择。至多四段以原始字符位置、整块与选段指纹固定进入会话、计划、批准任务和工作流背景；旧摘要 schema 1 保持兼容。新确认时源变化拒绝替代，历史不依赖当前库。索引可能含生成摘要，不能当作 PDF/事实核查或完成实验。JSON 下载明确放入报告目录后保存于实际 ZIP，普通预览沿用 Polaris 中性灰蓝卡片。

三篇已见本地论文真实 API 来源链通过，缺配置/指标报告如实 partial、任务仍 pending，无模型生成或新理解率。最终应用2432通过/1跳过，两套工作流目录474通过/1跳过与503通过，前端143文件退出码0；卫生201通过/1失败为基线既有 ccf_only 漂移。独立包的387项目模块与256前端文件匹配，原生桌面窗口未验收，用户应用未替换。详见 docs/experiments/project-paper-excerpts.md。


## 批准时文献材料进入报告包（C-074-15）

关联任务的 experiment_report 增加默认关闭的「将批准时文献材料纳入报告与材料包」。请求 report_literature=true 时服务器只读取受理时任务的已验证固定快照，正文与真实 ZIP 保存相同材料，不写结果输入目录，不重读当前库。普通运行/其它工作流/坏快照拒绝；选择纳入请求指纹，false/省略保留旧指纹。未知回执冻结原号原体，选中请求须得到明确确认；历史记录保留实际选择。

steps[].task_literature 只保存指纹、数量及交付状态，state=saved 且真实 bundle_path 才显示已入包。附件遵循单项 2 MiB、总量 16 MiB、100 项和名称不覆盖守卫；背景不能改变实验缺失判定或自动完成任务。本轮三篇已见论文均 partial/pending、模型调用为 0，没有新理解评分或桌面应用替换。web_search 的 ccf_only 在本分支缺分类器时明确失败，不能视为筛选能力。详见 ADR 0038 与 docs/experiments/task-report-materials.md。


## 已登记科研产物目录（C-074-16）

GET /api/research-artifacts 接受可选 project_id、每页 limit=1–20 和键集 cursor；只读真实终态运行的 output_path/bundle_path。首页近期产物和课题独立成果页共用目录。课题范围来自当前任务关联；任务删除仍保留历史引用，移出只改变可见范围。游标绑定范围/revision，新增运行不挤乱旧页，跨课题/版本变化/坏游标 422；项目缺失 404；坏账本/索引/来源身份 503，不能读成空目录。

每项含真实运行/步骤/任务身份、引用类型和当前 file.state（available/empty/missing/unavailable）、人工 review 状态。仅 stat 与边界身份，不重验历史字节；历史验收或其它运行结论不能当作当前科研通过。步骤机器验收已声明但未求值仍显示未确认。打开/下载/人工核对沿原接口，不生成、不执行或自动完成任务。布局用纵向灰蓝卡片；课题会话说明只在目标页。详见 ADR 0039 与 docs/experiments/research-artifact-catalog.md。


## 训练细节按原文窗口取证（G-006-15）

仅明确单篇阶段/损失/更新/梯度/固定对象/推理问题按字面主题分配有界原文窗；参数/公式、指定章节、多篇、续读保持已有优先级。training_lookup 使用 literal_window_cues，按实际投递窗口记录候选与缺口，不裁定冻结、梯度语义或论文没有交代。单篇提示要求逐项引用、区分阶段和对象；SSE 与失败历史保存同一来源及缺口。

11 篇已见论文的 28 问只读取段对照，原有 20 个模型上下文逐字保持；8 个训练细节问题发生重排，73 个显式来源窗按 SQL 原字符复核。无新模型调用或理解成绩，不宣称全库或迁移成功。本轮仅论文阅读，未打包/替换桌面应用。详见 ADR 0040 与 docs/experiments/paper-training-evidence.md。


## 指定表格与作者局限取证（G-006-16）

明确单篇标准数字表号或独立局限问使用有界只读原文扫描。标题窗与相邻数字块分别引用；后者仅是线索，不确认表内归属、列映射或布局完整性。局限只用明确作者陈述，止于下一标题。References 混块只恢复连续明确设置附录的区间，遇其它附录即停。参数/公式窗、指定章节、多篇及续读保持原优先级。

study_lookup 按实际投递窗记录表号标题、作者局限候选与缺口；layout_verified=false、adjacent_membership=unverified，不是理解审核。缺失不证明全文没有。明确 ID 解析出的单篇范围进入可信模型提示与保存会话，SSE/失败历史/前端提示一致。

13 篇本地论文 35 问只读取段对照，94 个显式窗与 SQL 原字符/身份一致；旧 28 问中 26 个上下文相同，2 个实验问改用指定表原文。两篇新增样本失败后已用于开发，不能称盲测。模型调用为 0，无新理解分。最终索引 1075、应用 2483 通过/4 既有失败/1 跳过、卫生 202、前端 145 文件退出 0；4 个失败在基线 59e1e605 复现。详见 ADR 0041 与 docs/experiments/paper-results-evidence.md。


## 实际模型重答与局限分类（G-006-17）

冻结三篇十九题的生产取段与请求，用已有本地 Qwen3.6-27B Q4_K_M 单轮 CLI 生成；并非真实 HTTP/SSE 模型链，不使用先前 38/38 作为当前成绩。CLI 默认转义造成的一个公式试验被输入一致性拦截，保留失败并在禁用转义后重跑。十九个基线和两轮三题复测共二十五个有效题目输出，另有无效试验与预检，共二十七次原生生成；无总体理解分。

通用提示区别作者局限、框架特性、缓解及未来工作，尊重所问范围；不补样本独立/互不重叠/种子；关系未核实与列头/数值未投递分别说明。同题复测改善局限分类与统计说明，但表格关系/引用及局限完整性未全部达标；两个 U 问未投递库内 132827 定义，跨块变量选择待做。PDF 自动表提取也有合并行与漏表，不认证布局。

最终措辞的真实投递判据 11 passed；初版提示完整应用 2483 passed/4 既有 failed/1 skipped、卫生 202 passed、登记 64 项通过。用户应用未替换、原文/答案/DB 未公开。详见 ADR 0042 与 docs/experiments/paper-reading-model-evaluation.md。


## 跨块符号定义保留原文引用（G-006-18）

明确单篇符号含义/概率解释问增加有界只读定义句式扫描；合法参数、公式、方法和指定实验原窗优先保留。保留大小写、原块身份与字符偏移，排除笔记/代码/提示/相关工作/参考尾部。symbol_lookup 按最终投递窗计候选与缺口，meaning_verified=false，未投递不证明论文未定义。逐项引用与残缺说明进入可信提示，SSE/历史和阅读界面保持一致。

两道已见 CLIMB 题补入库内已有 U 定义，两轮四个本地单次 CLI 输出显示核心区分和主要引用改善；仍有未请求全篇缺失判断与 K 术语混同，不判整题或总体理解通过。十九题投递字段对照仅两题重排，其余十七题不变，DB 哈希未变。最终索引1105通过、应用2487通过/4既有失败/1跳过、卫生202通过、登记64项和前端146文件退出0。详见 ADR 0043 与 docs/experiments/paper-symbol-evidence.md；仍只推进论文阅读，未部署用户桌面应用。


## PDF 坐标表格证据（G-006-19）

明确单篇指定表号问在原标题窗旁增加身份核对后的 PDF 坐标候选。只处理唯一标准标题、有边界线和稳定数值列的水平表；跨列标题须有真实规则边界。保留页、词框、行/列身份、分组跨度及 PDF 哈希，机器列转写与原 snippet 分开。歧义、缺列、网络/资产不可用或预算受限保留原证据并提示缺口；不核实语义、全部表外脚注或跨页内容。生产请求、SSE、历史和引用预览保留相同候选/状态。

六个原窗与 SQL 逐字一致，四份投递表的220个词单元/词框与两份原 PDF 一致。初轮本地四个有限输出发生在用户改为服务器之前，此后没有本地模型运行。最终在zju-47共享A6000 GPU0单卡完成相同四题：65/65层卸载，逐题输入回显一致，本轮模型PID显存峰值20214 MiB，原生单轮24.17/28.50/23.90/45.00秒，全部本轮进程终态且显存释放。数值、主要列关系及标题/脚注区分改善；错误来源编号、漏页码、方法行列举不完整仍需修复，不判整题或总体理解通过。重新核对原PDF更正了人的Retrieval Model审核标签，正确原文为Retrieval Mode；原冻结记录保留，不把审核更正算作模型提升。

最终索引1120通过、应用2502通过/4既有失败/1跳过、卫生202通过、登记64项、前端147文件退出0。两个生产投递判据在父版本均因候选/状态缺失失败。代码、阶段验证说明和最终服务器审核分批推送；没有新理解总分、部署或其它功能扩展。详见 ADR 0044 与 docs/experiments/paper-table-layout-evidence.md。


## 引句出处与编号定位分开（G-006-20）

citation_audit新增quote_attribution，比较规定引句与本轮保存字符，原偏移与原字保留，片段/PDF标题/机器转写分开。编号存在不证明引句属于该编号；另一来源匹配不代填编号、改写原答或认证语义。同行/紧邻线索、字符/数量预算、短引句/其它引法及省略限制明确；缺来源/歧义/异常显示未知。普通、编辑、SSE/回退、停止和历史共用报告，前端纯文本显示出处缺口及页候选；旧报告未核查。

前轮四份真实服务器输出只做规则回放，识别两处错误编号、三段无编号长引句和三份漏PDF页码的回复，原答不变，模型调用0，没有新理解分。两个核心判据在父版本失败，最终应用2524通过/4既有失败/1跳过、卫生202通过、登记64项、前端147文件退出0；代码与验证说明分批推送。方法完整性、非引号断言及科学正确性仍待继续处理。详见ADR0045与docs/experiments/paper-quote-attribution.md。


## 表格字段归属与完整比较行提纲（G-006-21）

明确单篇已投递PDF候选在原文之外增加动态来源编号/PDF页/表号、层级列头及完整原始左侧标签提纲；不猜方法/骨干/检索字段分割，不改原snippet或source身份。数值题与结构题分别组织，编号/结构/预算失败明确提纲未知，不截出假完整行列表。提纲为生成提示，不强制保证引用、语义或量纲正确。

十九固定投递上下文中十五非PDF不变，四份表格上下文增加提纲。两变体共八个服务器单卡有效输出，第四题因预算门槛启动前中止后只补未生成题；全部自有CLI进程终态释放。最终四份编号/页码齐，表结构题完整保留10/4条比较行、标题条件归属改善，但原值量纲猜测、标准差遗漏、段落式引用及内部字段措辞仍存在，不给整题或总体理解分。最终应用2539通过/4既有失败/1跳过，卫生202通过，登记64项；代码与文档分批推送草稿PR。详见ADR0046与docs/experiments/paper-table-answer-outline.md；下一步仅继续单位与不确定性原文核对。


## 表格原值、单位边界与计算依据（G-006-22）

明确单篇/表号/两条唯一字面行及层级列的数值问新增来源驱动Decimal计算注，保留原单元格与±后项。原值标度只取选中列头/单元格显式百分号，不从指标名、范围或相对提升百分号推断；未知时百分点解释有条件，首次提问行顺序只是算术约定。有限标题均值/标准差声明保留原字符跨度，未认证±的一般含义、差值不确定性或显著性。普通/编辑/SSE及失败/停止/历史保存独立报告，阅读面板绑定真实保存来源后展示；原模型回答不改写。

十九固定上下文仅两道数值题变化，其余十七不变。两次真实生成均在服务器单A6000，本地模型0；MatRAG保留±及条件单位说明，CLIMB仍猜百分比标度，独立面板如实提示待核实。算术已包含于输入，不能算模型独立能力或总体理解分。定向后端95/前端22通过，最终应用2567通过/4既有失败/1跳过、卫生202、登记64项、完整前端147文件退出0；真实保存报告DOM核对通过，浏览器视觉/部署未验收。代码与验证文档分批推送草稿PR45。详见ADR0047与docs/experiments/paper-table-quantities.md；仅继续论文阅读。


## 表格问追加指标定义原文（G-006-23）

明确单篇标准表号及数值/指标问，在原表格/相邻数值来源后追加有限同篇Metrics定义或作者同句评估协议原窗，保留独立编号、chunk与原字符跨度。按最终投递记候选词/缺口，重复词覆盖不占另一个来源；多篇、指定章节、续读、缺标题或预算受限保持原范围。比例定义不证明结果表显示标度，普通/编辑/SSE和历史保存同一候选。

十九受控同库生产取段中三题追加原文，其余十六上下文不变，旧来源前缀与DB哈希保持；五个投递窗来自两个不同原块，逐字SQL一致。四次服务器单A6000实答，本地模型0、全部自有进程终态：协议与Recall分母/平均/不可比系统解释有原文依据，仍有自行0–1换算、显示标度暗示与坐标候选误归[2]，不判总体理解通过。最终索引1137通过、应用2571通过/4既有失败/1跳过、卫生202通过、登记64项；未改前端/部署。代码与验证文档分批推送草稿PR46。详见ADR0048与docs/experiments/paper-metric-evidence.md。


## 非引句PDF字段编号归属（G-006-24）

独立field_attribution报告对有限明确坐标候选/PDF标题/页码声明，按同行或紧邻编号核对本轮保存字段；保存原句码点跨度、来源身份与实际位置。字段存在不认证语义、数值、原PDF或科学正确性，未记录不证明论文没有。否定/疑问/禁止、歧义、坏来源和预算受限保持未判断/未知，不代填引用或改原答。普通/编辑/SSE/停止/失败/历史共用报告，面板绑定原回复及实际来源；旧历史未核对。并修正[1][2]角标被当作Markdown引用链接的误屏蔽。

前轮四份真实服务器实答只作回放，识别MatRAG坐标候选误归[2]的保存记录缺口；四份实际报告通过真实面板函数DOM核对，原答不变。21个固定完整system/user请求逐字保持，模型调用0，本地模型0，无新理解分或浏览器视觉/桌面部署。父版本四个后端行为判据和一个面板判据失败。专项后端82/前端27通过；最终应用2605通过/4既有失败/1跳过，卫生202，登记64项；完整前端147文件退出0且最终前端源码SHA相同。代码与文档两批推送草稿PR47。详见ADR0049与docs/experiments/paper-field-attribution.md；下一步只继续数值解释与原文依据。


## 原值计算与显示标度分别作答（G-006-25）

仅对数值或已投递指标定义上下文替换冲突指导，未知标度不由指标/范围/相对百分号补出，明确单位依据与用户变换分别说明。percentage_points_requested按有限问题线索决定百分点解释，不对原值/差值/相对专问主动加百分点假设；旧报告保持默认。来源驱动提纲给所问完整原值/±与引用、所请求算术、单位依据；框架已给的算术不是模型独立能力，不重写原答或认证科学正确性。

21份固定完整输入中5份数值/指标定义上下文变化，其余16份不变，system/原来源保持。初版服务器首题仍编0.391，下一题门槛启动前中止；保留失败并修正后，最终4题服务器单A6000复答，共5个原生输出、全部自有PID终态，本地模型0。最终原值/±及主要算术保持，不再出现0.391/0.054分支，MatRAG数值归[1]；仍有惯例动机、未询问相对计算、漏列不适用系统名与冗长（原始字符均>500），不给整题/总体理解分。专项58通过，父版7行为谓词失败；最终应用2616通过/4既有失败/1跳过、卫生202、登记64项、完整前端147文件退出0。四份报告通过真实面板函数DOM核对，未部署或做浏览器视觉验收。代码/文档两批推送草稿PR48。详见ADR0050与docs/experiments/paper-scale-contract.md；下一步仍只继续论文阅读的范围、必要条件和完整性。


## 生成入口的论文回答范围（G-006-26）

明确单篇数值/指标问题在真实普通、编辑、SSE流式及未开始输出的兼容回退入口传软件静态system要求；资料事实/标签/原值留user，原基础system保留。当前问题决定计算范围、有界明确篇幅及所问系统名称/必要条件；未知标度不由惯例、比例定义或作者相对提升补出。非法/跨论文/斜杠/预算/异常保持原路径，不硬截或重写原答、不改检索/模型设置。

21份固定资料/状态代入实际同步入口，5份system变更、16份不变，全部user/来源/状态保持；父版四入口行为断言因要求缺席失败。最终服务器单A6000四个有限原生输出均≤500原始字符（402/367/393/344），未询问相对计算减少，MatRAG四个不可比系统名/原因补齐；其作者14.48%/13.37%相对声明已从SQL原窗确认，仍不是原值单位依据。条件百分点对应及KGP粒度措辞可更清楚，不给总体/独立算术/迁移成绩。10个投递窗实例逐字SQL一致，四份实际报告DOM核对通过；全部自有服务器PID已退出，本地模型0，未部署/视觉验收。

专项67通过；最终应用2640通过/4既有失败/1跳过、卫生202、登记64项、完整前端147文件退出0。代码与文档两批推送草稿PR49（基于PR48）。详见ADR0051与docs/experiments/paper-generation-policy.md；完整目标仍active，下一步仍仅论文阅读，验证其它本地论文的方法、公式与作者局限。


## 联合局限标题与其它论文实答（G-006-27）

两篇其它本地全文的联合Limitations标题原先未识别，两个真实阅读问空资料；现在有限字面联合标题+最多三个紧邻唯一seq原文续块，保持独立来源/字符及study_heading锚点，不跨缺序/重复/排除/笔记/参考/新标题。联合节不是整节局限语义认证，硬件/验证/方法/未来方向分别理解。两个局限問变为2/3窗，另四个方法/公式问完整system/user/来源保持；21窗实例及锚点只读SQL逐字一致，原库SHA不变。

六份服务器单A6000完整输入证明的实答，加一次NUL回显失败保留输出，共七次原生生成；NUL原文未改，私有CLI输出库仅修复%s回显，共享源码/CLI/库未改，不算产品理解提升。全部自有PID终态，本地模型0。局限核心边界及分类有原文依据，仍有方法关键段漏投、公式6/ℓi/权重消去未投递、未标记控制字符原式not_assessed、规范引用及篇幅问题；六份均>600字符，不给总体/独立推导/迁移/科学通过结论。本轮embedding离线降级，不推广为正常向量检索结论。

新增索引20/实际流式保存1判据；父版6索引+1真实入口行为失败。专项索引59/后端12通过，最终完整索引1157、应用2641通过/4既有失败/1跳过、卫生202、登记64项、完整前端147文件退出0。代码/文档分两批推送草稿PR50（基于PR49），未部署/视觉验收。详见ADR0052与docs/experiments/paper-reading-transfer.md；下一步仍只补公式/方法原文证据及缺口报告，完整目标active。


## 主文公式号定位与控制字符缺口（G-006-28）

单篇明确标准整数公式号按独立整行号+有界关系线索定位原窗，最多两个候选；不受所有变量同窗的旧要求限制、不猜变量别名。保留源字符、来源与绝对偏移；扫描中不同表达式重复号不选首条，最终候选/缺失与含义未验证状态经实际请求/SSE历史/前端显示。未标记数学邻近控制字符也标needs_review，合法空白/代码排除、检查有界，未修复原式。

六份冻结实际请求中两公式题变化、四方法/局限题保持，21源窗逐字只读SQL一致、库SHA不变；主文FERPO公式6/ℓi/权重归一已投递。服务器单A6000两次有效有限CLI（28.16/30.82秒、1076/1153原始字符、峰值20214MiB），原始含控制输入回显核对、65/65层与GPU分配/自有PID终态留证，本地模型0。DSGE说明抽取残缺，FERPOℓi/归一有依据；τ=0、字符完整性断言、理论条件、引用/篇幅仍不足，不判总体理解或科学通过；已见开发样本/离线embedding路径。

新增35行为用例，父版4核心+1索引+1真实入口+1前端断言失败。完整核心219、索引1178、应用2642通过/4既有失败/1跳过、卫生202、登记64项。首次前端漏冒号失败记录保留，修正后完整147文件退出0；后端最终专项8通过，源码SHA复验绑定。代码/验证文档两批推送草稿PR51（基于PR50），未部署/原PDF或浏览器视觉验收。详见ADR0053与docs/experiments/paper-numbered-formula.md；下一步仍只补方法原文、必要条件与生成范围，完整目标active。


## 方法过程原窗与正文锚点（G-006-29）

仅论文阅读。只读SQL保留NUL/原codepoint长度；明确目标分布/拟合/采样衔接问激活方法路线。过期Related Work仅在原完整顶层操作/方法标题后恢复原窗，记录method_heading原身份/偏移/字符；缺序/重复/排除/代码/笔记/提示/参考/未知新顶层清除继承，图轴不作正文锚点。有限十一主题/十二原ASCII词与有界窗锚点优先主正文及缺失过程，原ﬁ连字/actor跨行不改字符。候选主题全命中不证明语义、固定条件或步骤齐；原来源/状态经真实请求/SSE/历史/前端显示。

六份冻结请求只有两方法题变化、四公式/局限全保持，21源窗及8方法标题实例只读SQL原字一致，原库SHA保持。服务器单A6000两次原生实答输入字节/回显/65层/分配/终态均验证，本地模型0，复用私有仅输出回显库且共享运行时未改。方法关系有部分原文依据，仍有DSGE无效不推进无依据、现实验证边界不足、FERPO stopgrad方向错误/q*不可直接采样过推断、133770完整actor步骤未投递和篇幅问题，不给总体理解分/独立推导认证，不改原答。

新增25判据，父版7行为失败；最终索引1200、应用2643通过/4既有失败/1跳过、卫生202、登记64项，完整前端147文件退出0且JS源SHA保持。缺字段新测试断言修正后完整app再复验，临时链接清理。代码/文档两批推送草稿PR 52（基于PR51），未部署/合并。详见ADR0054与docs/experiments/paper-method-boundaries.md；下一步仍只补完整步骤、冻结条件与梯度方向，完整科研助手目标active。


## 方法后续步骤与阶段固定条件（G-006-30）

仅论文阅读。新增第十二有限主题update_sequence，明确固定/后续学习关系时定位下一目标/权重原字；剩余预算补同一原method_heading两端之间原块，仍四来源/原字符，不跨原恢复边界。FERPO完整objective与后续权重进入实际资料，目标构造原段保留，critic训练细节让位。沿用make_prompt四个真实生成入口，合法单篇procedure候选与当前方法问才加静态system，事实仍user；核对局部detach/算子外参数、推导暂固定与完整损失学习、估计不证明不可行、缩写原字和当前篇幅，不后处理原答。

六题仅两方法system变化，DSGE user/来源保持，FERPO方法分配变化，四公式/局限完整保持；21源窗/8方法标题实例只读原字核对，原库保持。服务器单A6000两轮共四有限生成，首轮固定阶段混淆及SNIS错误保留；最终FERPO已分清固定目标权重与学习乘子/下一轮，但仍q*不可采样过推断、梯度细项欠完整和723字符超600；DSGE414字符无无效不推进断言，现实效力边界仍欠明确。所有自有PID自然终态，输入原生回显/单卡/65层核对，本地模型0，无总体理解/盲测/独立推导认证或部署。

新增17判据，父版9行为失败；最终索引1203、应用2656通过/4既有失败/1跳过、卫生202、登记64项，完整前端147文件退出0且JS源SHA保持。阶段要求更新后完整app再复验，测试临时链接清理。代码/记录两批推送草稿PR 53（基于PR52）。详见ADR0055与docs/experiments/paper-update-context.md；继续只优化论文阅读，完整目标active。


## 方法单篇范围与可行性断言回看（G-006-31）

仅论文阅读。方法ID解析已出method_lookup，但普通/编辑/无显式paper_id流式兼容入口漏认，现统一保留明确范围及停止保存，不按来源篇数推断。前轮方法四入口fixture错用study_lookup/显式paper_id，不能证明仅方法范围；本轮纠正并增加实际临时库/ID解析/检索四入口判据，父版8入口行为失败。

citation_audit可选method_review以有限字词定位不可采样/求解/计算、同句编号与对应保存片段字面候选；即便候选存在仍需核对对象/否定/条件，不认证语义。代码/链接/问句/不确定提法排除、预算/异常未知或partial。原回复/原片段码点保留，前端候选绑定原字，漂移未知；当前保存字数独立提示、不认证生成完整，原答不重写。

六题显式单篇完整system/user/来源/状态保持，原库SHA不变。已有服务器单A6000最终两原答回放四入口/历史/DOM共8份：FERPO不可采样及[1,3]原窗字面缺口提示需核对，723>600；DSGE414未触发明确其它论断未核对。新增服务器/本地模型0，无服务启动、新理解成绩/盲测/独立推导/浏览器视觉或部署。原过度推断/梯度细项与现实验证边界仍待内容提升。

新增36行为用例，纠正4既有fixture不计新增；父版11条行为断言失败，非签名/导入错误。最终应用2688通过/4既有失败/1跳过、卫生202、登记64、完整前端147文件退出0；八源SHA复验，临时链接清理。代码b35b8a251c16dfd7b3f44d9139f260974bb2c07e及记录两批推送草稿PR54（基于PR53），未合并main。详见ADR0056及docs/experiments/paper-method-claim-review.md；完整科研助手目标active，继续只优化论文阅读。


## 成组来源与唯一原字候选的实际复核（G-006-32）

仅论文阅读。逐句核查原先漏成组[1,3]，数值守卫又把组编号当数值；补有限编号组和原码点绑定，遮数值副本不改原句/来源。真实模型复核暴露PDF换行复制差异，增加唯一原窗候选，仅折ASCII空白、保留原字/模型引句及匹配类型；数字/符号/连字/控制字符不修复，多处匹配未知。界面/导出区别出处候选与模型复制，历史读取不重新推理。

服务器单A6000实际评审两次，复用首份成功模型输出后只运行另一题；首份回显失败来自原生CLI去软件提示末尾一个LF，源JSON字符保持、共享源码未改，保留失败和适配凭证。两自有PID自然退出，本地模型0。最终5句模型建议通过出处守卫，13候选段未知；FERPO“q*不可采样”原答保留，评审模型仍错误建议supported，因引句其它字改动未被采纳，不能将此当语义审查成功。真实HTTP/保存/历史/导出/完整前端模块回放，不作总体科学理解或盲测结论。

新增63行为判据，父版13行为断言失败；最终核心258、评审器895、仓库卫生202通过，目录登记64项；完整前端147文件退出0。最终应用2705通过/4既有失败/1跳过，失败名称与前轮一致；另外app-full-final.log保留一次test_personal_memory_chat.py::test_full_application_registers_product_routes的TestClient退出阶段120秒超时，无完整汇总，不算通过。该文件新进程20通过，随后完整目录新进程225.24秒完成；超时原因未确认，不凭复验通过声称已修复。 临时解释器链接清理，10源SHA和原库SHA保持。代码ff2c1853b441f54edec160a726b10e129d6521a0与记录两批推送草稿PR55（基于PR54），未合并main或部署；详见ADR0057及docs/experiments/paper-grouped-claim-review.md。完整目标active，继续只改善论文阅读复合断言与方法支持关系。


## 完整原句的逐项片段复核（G-006-33，首次交付记录）

仅论文阅读。上一轮FERPO评审错误支持不可采样，不能把引句守卫恰好拒绝当语义正确。本轮中央提示v2要求逐项核对事实/否定/对象/条件/因果，原字parts按序拼回全部原句、独立建议/理由/1起始引句索引；省略/改写/非法绑定/非断言跳过含文字事实未知。整句由逐项派生，任一不足不能支持；逐项数值不向其它引句借同值，原引句及全部声明引用守卫保持。保存model_verdict、显示具体分项及引句序号，历史读取不重新推理，旧报告保持可读但不伪称逐项核对。

新增36行为用例，父版15行为断言失败；旧受控夹具迁移，首轮三项旧协议失败保留，迁移后专项50与完整应用相应位置通过。最终核心279、评审器905、提示注册表11+10、卫生202通过，测试目录登记64项；完整前端147文件退出0。最终完整应用2709通过/4既有失败/1跳过，230.03秒完成；四失败名称与前轮一致，未归为绿灯。 15源SHA及原库SHA保持，临时解释器链接清理。两份最终真实生产请求捕获，资料与前轮服务器请求相同，仅静态评审指令变化；两次SCP自动审批拒绝，已询问用户具体目的地及再次传输授权，没有绕过上传。本阶段服务器/本地模型均0，实际纠正语义误判尚未评估，不能以受控测试报理解提升。

代码0f57943749e833559e09f06664c7314fd04e35ca和记录分两批推送草稿PR56（基于PR55），未合并main/部署。详见ADR0058及docs/experiments/paper-compound-claim-review.md。完整目标active，G-006-33仅实现交付；从同一阶段继续待授权的服务器单卡验收。


## 数学符号非断言守卫与授权后的实际评审（G-006-34 / G33续验）

仅论文阅读。真实HTTP受控复现“采用候选采样；∞ ≠ ∞ [1]。”被错标supported；non_claim改仅容许空白、Unicode标点和已绑定遮罩的编号，数学/其它符号/非空白控制字符不能借标签跳过，整句未知，原答/原文不改。不是数学语义认证。新增20行为判据、父版14实际行为失败；真实HTTP保存/历史/status/导出及实际前端模块未知显示验证。

最终核心293、评审器905、卫生202、登记64；完整应用2715通过/4既有失败/1跳过，225.95秒。另两次完整应用退出120秒超时无汇总保留，不记通过；isolated文件20通过，新增HTTP客户端用上下文完整关闭后最终目录完成，但根因未确认，不声称已修复产品退出。前端/中央提示SHA保持，本轮完整前端不重跑，上一轮147文件退出0为历史记录，本轮为实际模块DOM。

G33原先两次SCP拒绝后，用户明确授权相同两篇数据到指定zju-47目录和两次单卡测试。冻结请求及当前捕获逐字相同，实际单A6000有限原生54.12/75.67秒、峰值20214MiB，输入/模型/运行时SHA、GPU分配及自有PID自然终态核对，本地模型0。13送审句全给supported且全保持完整句为单项，FERPO不可采样仍由SNIS过推断；不能把引句守卫拒绝当语义成功。生产报告18候选2supported/16unknown，含5无可判读引用，受采纳两条在提供片段有依据；HTTP保存/历史/导出/整个前端显示保持原字符，读历史不推理。原答414/723不改，超篇幅和过推断仍在原答，不给总体理解/盲测/原PDF认证。

代码03c235b393a6c99716a451b7e1de7f07a245a8ff与记录分两批推送草稿PR57（基于PR56），未合并main/部署。详见ADR0059、docs/experiments/paper-symbol-claim-guard.md及G33实验续验节。G34守卫交付，G33真实模型语义验收失败；完整科研助手目标active，下一步仍仅论文阅读，缩小单次复核到单一断言及明确原文关系。


## 单句选择与原文目录复核（G-006-35）

仅论文阅读。首次打开status只读原字候选即可“单独核查这句”，不需先整条推理；每次只发该句及所引当轮来源，程序按800字符/换行原跨度生成e目录，模型只选编号，程序保留原字与身份。目录能定位重复文字，不认证语义；原分项/引用/数值/非断言守卫保持，旧批量请求两份冻结system/user及参数不变。只更新选中句，其它绑定历史建议保留；逐条提示/模型身份及累计/本次计数分开，离线未知不抹其它结果，原答/原文不改。

新增38行为判据、父版18实际行为失败（HTTP16/前端2）；最终核心308、评审器909、提示11+11、卫生202、登记64，应用2732通过/4既有失败/1跳过、228.39秒；完整前端147文件退出0。首轮应用退出120秒超时无完整汇总、前端缺临时venv链接失败保留，不算通过；隔离退出文件20通过，根因未确认。10源SHA及原库SHA保持，临时链接清理。

用户另明确授权两份冻结单句请求到指定zju-47目录，各在同一A6000运行一次，原输入/运行时SHA、65层、实际分配/自有PID自然终态核对，本地模型0。DSGE受罚句14.68秒/435字符/supported；FERPO23.59秒/963字符，拆3项并将“由于q*不可采样”判insufficient，原生与保存一致，确实指出采样估计不能证明不可采样，不是字符守卫偶然拒绝。仅两个已见开发样例，不给总体科学/盲测成绩；原答414/723及超篇幅/无据原句不自动重写，旧全量路径质量未改变。

实际HTTP/保存/历史/导出及整个前端模块点击回放保持原字/目录/其它4或12条旧结果，含本次单句与历史累计区别；未部署/浏览器视觉或原PDF认证。代码20b815e3d249cdd4982f37e60315621e56655143与验证文档分两批推送草稿PR58（基于PR57）。详见ADR0060与docs/experiments/paper-single-claim-review.md。完整目标active，继续仅论文阅读生成内容与证据关系。


## 基于原文的论文单句修订草稿（G-006-36）

仅论文阅读。对单篇scoped保存回复中已核查insufficient/contradicted句增加“按证据修订这句”：只用其已保存原窗和有界核查建议生成候选，再调用单句目录复核。严格输出/引用与长度检查；首次失败无草稿、再次失败明确unknown。原答/来源/原核查报告不改，每回复最近草稿单独保存、只读恢复和下载，拟替换全文明确其它段落未重新核查。原子检查消息指纹、scoped及报告ID，删除/编辑/来源或报告漂移不能写旧结果；报告变化隐藏旧稿。历史不推理，支持关系仍同一模型建议。

新增42行为判据（core12/API26/前端4），父版29实际HTTP/界面行为失败；core320、提示11+12、卫生202、清单64、完整前端147文件退出0。最终应用2758通过/相同4既有失败/1跳过，230.69秒；此前本轮2757版本在最后防御新增后完整重跑，均不算全绿。10源SHA及原库SHA保持，临时环境链接清理。

用户另明确授权同一A6000两次运行到指定zju-47独立目录，模型/CLI/库/输入SHA、65层、实际分配/自有PID自然终态均核对，本地模型0。FERPO修订11.84秒删除无据不可采样原因，复核17.60秒建议支持/e1,e3，原生与实际HTTP保存/历史/导出及完整前端显示一致；原句118→106，原答723不改，拟替换全文711仍超600，公式转义和其它段落未修，初次生成路径未修改。仅一个已见开发样例，不给总体科学或盲测结论。

代码cb4952c95e126a788a0dde3e201e40efedf428af与验证记录分两批推送草稿PR59（基于PR58），未合并main/部署。详见ADR0061与docs/experiments/paper-claim-revision.md。完整目标active，继续仅论文阅读初次生成内容和证据关系。


## 方法首次回答软提纲实测拒绝（G-006-37）

仅论文阅读。原型按原问句/尾部任务分配540软目标，并缩小未询问的固定/梯度规则；原文/原问不改，四条真实生成路径通过。但另授权的同A6000两次首次生成中，DSGE394新增经济现实验证混淆、For GRPO克隆范围丢失；FERPO690仍超600、仍推断不可直接采样并遗漏新乘子用于下一轮权重。19项调用前要点由agent逐项绑定原窗审核，两题均拒绝，无总体分数。

候选28行为判据与旧政策合跑65通过、全应用2786/4既有失败/1跳过236.51秒，5实际契约父版行为失败；不冒充理解通过。实验代码4fe55b425768ce4dafbfe26f2f826284473f3aee仅本地codex/paper-method-outline-experiment，不推送。公开audit从PR59基线afba70e4恢复，app/core/prompts/agents/tests逐字相同；两实际生成请求与原G30system/user/原窗一致，原政策及G36修订63项通过，复验不推理。

两个原生PID568332/568664自然退出，18.04/25.05秒、实际65层/单卡分配、输入与运行时SHA核对，本地模型0；原生/SSE/保存/重读/历史/下载保留394/690，不截断或重跑伪装达标。原库SHA保持。调用签名、旧conftest导入、回放配置及导出接口的初次检查失败保留，只计修正后的对应最终验证。

验收与失败记录分两批推送文档草稿PR60（基于PR59），不包含失败运行时代码或原论文/模型输出。详见ADR0062、docs/experiments/paper-method-answer-acceptance.md和paper-method-outline.md。当前生成仍有旧缺口，既有修订功能保留；完整目标active，下一步继续论文阅读问题/条件/原文逐项关系与保条件的草稿复核修订，不能仅靠软提示宣称成功。


## 论文回答前逐项核对实验拒绝（G-006-38）

同DSGE/FERPO原问题与各四窗，授权最多13次、实际7次服务器同A6000原生调用；本地没有启动模型。FERPO草稿JSON未闭合并引未投递编号，停止；DSGE复核2–4错回id1，第一项覆盖混淆整题，唯一修订304字符超过293剩余预算，无再复核。此前19点对照未达标，两份最后保存正文均为未完成提示，不能把守卫绿灯视为科研理解改善。

候选代码仅在本地实验分支c76f97d5，当前app/core/prompts/agents/tests恢复a78d34d1基线。实际HTTP/SSE、原字来源、保存/独立恢复/只读导出/实际前端DOM记录验证新增推理0；恢复后原两题实际system/user/source等于G30，相关63项通过。候选完整回归2795通过/4既有失败/1跳过，前端148文件、core320等结果仅适用本地实验；当前无新产品核对入口。见 `docs/experiments/paper-checked-answer.md` 与 `docs/adr/0063-reject-checked-paper-answer.md`。下一轮优先分开来源/目录与当前事项/整题，重新冻结实测，不能修补旧输出冒充通过。


## 论文阅读请求范围改善但内容未达标（G-006-39）

仅论文阅读。写作去掉e目录、保留实际n/原窗，示例按实际事项编号；评审/修订仅当前单项，不附整题。实际两题八项HTTP行为约束满足，G38父版同样行为约束不满足；候选专项111、前端148文件、core320等只证明流程，不称科研成绩。应用2796/4既有失败/1跳过为请求修改版本，后补失败原因区分另由专项111及仓库202验证。

新授权最多13次同A6000，实际9次（DSGE5/FERPO4）自然退出，本地模型0。两草稿JSON/n/字数合格，七评审编号正确；最终partial241/239，未知项守卫保留且无有效修订候选，剩余4次不重分配。FERPO将target固定条件推广到actor update仍获模型支持，DSGE观测到行动/现实验证没完整回答。旧19要点仍未达标。

只读相邻块查实DSGE观测/动作定义在前一块134537而未入当前第一窗134538；元数据有method heading，但输入定义漏投递。新查内容未上传、不替旧答补证。下一步方法窗口自包含与逐项引用/阶段对应；不能只增加格式提醒或信supported/complete。

候选3e959a5c仅本地实验分支；当前app/core/prompts/agents/tests恢复PR61基线b271e38c。九份原生HTTP/SSE/保存/独立恢复/历史/导出/实际前端DOM回放新增推理0，源库SHA保持；恢复两实际请求等于G30原system/user/原窗，相关63通过。记录见 `docs/experiments/paper-reading-request-scope.md`、ADR0064。完整科研助手目标继续。


## 论文原文回看编号组（G-006-72）

来源摘要、`method_relation_evidence`和`reading_status_evidence`新记录版本2共用有界数字编号组解析，支持逗号/中文逗号/顿号/空白及相邻组；`citation_spans`指向完整原组码点区间，同组重复编号只绑定一次。无效、范围、零、超8编号或超130字符组不展开。`checked/resolved/unresolved`按编号绑定项计数，不是科学论断数，界面标出组内实际编号。

两类原文卡的版本1记录按原独立角标规则重绑/导出；不静默改写成新版本，不用当前检索结果补旧来源。未知版本、原字/偏移/身份漂移显示未知。编号存在不证明所问机制、方法关系、完成状态或科学支持。默认写作、提示词、模型及调用次数未变。同事入口见 `docs/handoffs/2026-10-15-paper-reading-handoff.md`，契约见 `docs/experiments/paper-reading-citation-groups.md`。


## 论文检索请求保留（G-006-73）

`local_search.question_coverage`新计算可带`request_parts_version:1`、`request_text`（实际检索输入，追问时可能含历史上下文）、`request_parts`（最多16项`id/text/span/kind`）、`request_parts_omitted`及`answer_coverage_verified:false`。跨度为原输入Unicode码点，`kind`为`question/trailing_request/whole_request`；不改写问题或推断语义事项。历史缺字段不回算，前端版本/原字/跨度漂移显示未知。

问号后的有限动词明确请求不再丢弃，格式/致谢不自动算内容项；代码、明确数学、引号与URL内问号不作分界。原6000字符、最多3次额外语义查询和5秒预算保持，末尾项可能使用原先未使用的额度；默认生成调用不增加。`searched`是额外语义查询完成数，参数/公式/符号查找有独立状态；语义不可用的多项请求保留原文并明确partial。

新记录的`candidate_questions`及来源`question_indices`以最终投递可读原文为准，排除裁空/标题/笔记/参考文献；只记录候选关联，不认证所问关系或回答覆盖率。未记录关联不能推断论文没有，不能用拆分项数作为理解分数。见 `docs/experiments/paper-request-tail.md`、ADR0092与同事交接。
