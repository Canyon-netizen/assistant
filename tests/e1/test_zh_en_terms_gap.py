"""中→英术语表缺口：中文提问**召不回**（零召回 / 只召回 1 篇 / 零收益）。

## 起点（2026-10-03，真库 837 篇 / 51958 块，走生产路径
## `benchmarks/baselines/paper_retrieval_eval.py` 的 `retrieve_sources_detailed`）

    概念                 金标    英文提问      中文提问（改之前）
    factual consistency    11     0.25 / 4 篇   **0.00 / 0 篇**
    data contamination      8     0.50 / 4 篇   **0.00 / 0 篇**

不是"精度低"，是**零召回**：库里明明有 11 篇讲事实一致性、8 篇讲数据污染，
中文提问却一条都拿不到。用户换中文问同一个问题，得到的答案是"库里没有"。

⚠ 标题里的「缺口」在这份文件里已经被量了**五批**，四种「不收」的理由
  都各有实例 —— 所以这份文件现在不只是「补缺口的清单」，
  也是一个**选词方法**的可执行版本：

  | 批次 | 收 | 不收的理由 |
  |---|--:|---|
  | 一（2026-10-03） | 3 | 精度太差（`一致性` 0.02 / `污染` 0.14） |
  | 一补（2026-10-06） | 5 | 静态过闸但端到端变差（`奖励模型`） |
  | 二（2026-10-06） | 9 | 精度太差（`基线` 0.10 等四个） |
  | 三（2026-10-06） | 7 | 精度太差 5 个 + 端到端变差 2 个 |
  | 四（2026-10-06） | 3 | **桥接零收益**（`世界模型` `正则化` `泛化`） |
  | 合计收 | **27** | 四种不收理由：精度差 / 端到端变差 / 桥接零收益 |

⚠ 且第四批那 3 条**静态精度全部没过闸**（0.34 / 0.14 / 0.34）——
  它们是靠「两道闸并列」才量出来的，串行做法会把它们全筛掉。
  详见文末「两道闸必须并列」那节。

## 为什么是「按精度上限选」而不是「按覆盖金标多选」

补表时每个词都列了候选，逐个量「这个英文词命中的论文里有多少是真金标」：

    概念        候选                 覆盖金标   命中论文   精度上限
    事实一致性   factual consistency   5/11        5       **1.00**  ← 选它
                consistency          10/11      409        0.02
    数据污染     data contamination     8/8        8       **1.00**  ← 选它
                contamination          8/8       56        0.14
    分布外       out-of-distribution   47/60     102        0.46  ← 选它
                ood                   59/60     590        0.10

`一致性` 覆盖金标最多（10/11）却**故意不收** —— 精度上限 0.02，
加上它等于给 409 篇含 consistency 的论文开后门。产品的输出是 4 条引用，
4 条里塞错的那条是真误导（用户按 `[n]` 去引用）。

## 补完之后（同一条评测命令，21 概念 × k=4）

    指标                  改之前    改之后
    precision@4 中文       0.774    **0.869**
    unique@4 中文          3.38     **3.76**
    factual consistency 中P  0.00     **1.00**
    data contamination 中P  0.00     **1.00**
    precision@4 英文       0.821     0.821   ← 对照组，未动

英文侧纹丝不动是**对照组**：证明改动只作用在中文支路上，
没有扰动「保留原查询那一支」这条设计红线。

## 2026-10-06 补的两批，方法不一样

前 5 条是评测表里的概念，那把权威尺子照得到。第二批 9 个
（`数据泄漏` `少样本` `权重衰减` `集成` `过拟合` `早停` `损失函数`
`重排序` `对抗样本`）**一个都不在 21 条里**，所以是拿权威仪器的
**零件**自己组一把同口径尺子量的：`build_gold` 建金标、
`retrieve_ids` 走产品路径 `chat.retrieve_sources_detailed`、
precision 公式逐行抄 `evaluate` 第 197 行。

⚠ 第二批里最该记的不是那 9 条，是两个**门本身**：

1. **静态精度过闸 ≠ 该收**。`奖励模型` 静态 0.55 过闸，
   端到端 k=20 实测 Δunique **−0.14**（走 CJK 支路时碰巧命中 21 篇，
   桥到 `reward models` 之后精确但窄，21→17）。所以第二批 9 条
   **全部又走了一遍端到端**，两个 k 都量。
2. **「对 21 个既有概念 Δ 0.000」需要门有牙才可信**。零 Delta 长得
   和「没量到」一模一样，所以配了变异台 `mut_term_batch2_e2e.py`
   的 M4：故意把 `集成` 改成 `benchmark`，门 2 必须跟着动。

## 那个退化态在这批里又出现了一次

`早停` 改之前是 **precision 1.00 但 unique 只有 1 篇** ——
和上一批的 `位置编码`（u1）、`混合专家`（u2）是同一个病：
分子分母都塌到 1 篇上，比低精度更隐蔽，因为指标看着是满分。
补上之后 unique 变 4。⇒ **unique 才是这里的主指标**，
只看 precision 的人会以为这批全都调好了。

## 第三批（7 条）：唯一一个**结构性不同**的批次

38 个常用概念里表里还没有的有 14 个，过闸 7 个。这 7 条
（`卷积` `注意力` `工具调用` `记忆` `规划` `自我反思` `监督学习`）
与前两批 14 条有一个本质差别：

    **它们全部是既有词的子串。**

    卷积 ⊂ 卷积神经网络 · 注意力 ⊂ 注意力机制
    记忆 ⊂ 长短期记忆 · 监督学习 ⊂ 半监督学习

⇒ 后果是一种**只属于这一批的失效模式**：若哪天「长词优先」
  被改坏，这 7 条会**静默失效**（被整段吃掉，一条英文短语都发不出），
  而那个症状与「表里压根没这个词」**完全一样** ——
  `_scan_bridge` 都返回 `([], [])`，光靠上面那两条判据区分不了。
⇒ 所以 `test_第三批的短词不会反过来吃掉既有长词` 钉的是**可区分**的方向。

## 顺带量掉的两个「看起来该补」的

第三批里 `梯度` 与 `推理速度` **静态精度过闸**（0.49 与 **1.00**），
端到端却是：

    梯度     `gradient descent`   k=4 P0.50→0.25   k=20 P0.25→0.20
    推理速度  `inference latency`  k=4 P0.00→0.25   k=20 P0.05→0.08

⇒ 又两个「静态精度过闸 ≠ 该收」，与 `奖励模型` 同族。
`推理速度` 那个 1.00 尤其能说明问题：静态精度是**同义反复** ——
金标正则里有 `inference latency`，候选词就是 `inference latency`。

## 第四批（3 条）：**两道闸必须并列，不是串行** ← 本轮最该传下去的一条

前三批的做法是「先过静态精度闸 → 再量端到端」，即**串行**。
那个顺序有一个**系统性盲区**：

    `激活函数` 静态精度最好 0.37（relu）—— **没过** 0.45 闸，被筛掉了。
    可它的端到端现状是 k=4 P0.00/u0、k=20 P0.00/u0 —— **零召回**。

⇒ **静态闸问的是「这个英文词的纯度」，
    缺口要问的是「中文提问能不能拿到结果」。两者不是同一个问题。**
  一个词的静态精度**低**，恰恰可能是因为「让用户的中文提问去发它」
  本来就不该是那件事 —— 那正是零召回的成因。
⇒ 静态闸**没有权力**单独挡掉一个真正的零召回缺口。
  它能挡的是「覆盖高但纯度差」（`基线` 0.10、`正则化` 0.21 那类），那是对的。
⇒ 修法：**两道闸并列跑**，判据仍是端到端。

收进来的三条静态精度分别只有 0.34 / 0.14 / 0.34 —— **没有一条能过静态闸**。

⇒ 所以「先过精度闸、再最大化覆盖」那条规则（`skills/research/arxiv_search.py`
  里写了）**只管「挑哪个候选」，不管「收不收这个概念」**：
  静态精度用来在候选之间排序，端到端（两个 k）用来决定收不收。
  早期几批把两者串成一道闸，那个顺序会漏掉零召回缺口。

`推理链` 还有一个更直接的理由（先量后收）：它在表里一个词都没有，
但被 `推理` 吃掉，实测

    _scan_bridge("推理链") → (['"inference"'], ['推理'])

`inference` 是「推论」，与 chain-of-thought 毫无关系；而 `思维链`
早已正确映射。用户打「推理链」却被送去搜 inference。

⚠ 顺带记一个**假冲突**，省得下次重查：同一次检索用两套金标正则
（探针用的 `…|\bcot\b` 与 CONCEPTS 用的 `chain of thought|\bCoT\b`，
各 60 篇、交集 48 篇）算出的 precision **逐位相同**（都 0.75）。
⇒ 这一次金标差异**没有**污染结论。换个概念就未必，引用时仍要带金标口径。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


# 量出来的映射，不是凭语义顺眼写的。改动这里前请先看模块里的实测表。
# 一对一表只能选一个值：表结构决定了没有「多发几条英文」的余地 ——
# 多发会把 4 条引用变成 4 条同义噪音，那正是「一致性」被排除的原因。
MEASURED = {
    "事实一致性": "factual consistency",
    "数据污染": "data contamination",
    "分布外": "out-of-distribution",
    "长上下文": "long context",
    "上下文窗口": "context window",
    "上下文长度": "context length",
    # —— 2026-10-06 补：评测表里「中文 P 很高、却只召回 1~2 篇」的那几个 ——
    # 候选逐个量的精度上限见 `skills/research/arxiv_search.py` 里那段注释。
    "位置编码": "positional encoding",        # 覆盖 17/30 精度上限 1.00
    "灾难性遗忘": "catastrophic forgetting",   # 覆盖 37/37 精度上限 0.97
    "混合专家": "mixture of experts",          # 覆盖 44/60 精度上限 0.92
    "具身智能": "embodied agent",              # 覆盖 32/60 精度上限 0.50
    "仿真环境": "simulation environment",      # 覆盖 18/60 精度上限 0.46
    # —— 2026-10-06 补第二批：71 个常见中文概念里「完全翻不到」的那 9 个 ——
    # ⚠ 这 9 个**不在** `paper_retrieval_eval.CONCEPTS` 的 21 条里，
    #   所以权威仪器照不到它们 —— 下面的数是用它的零件
    #   （`build_gold` / `retrieve_ids` / 同一个 precision 公式）
    #   自己组一把同口径的尺子量出来的，见 `skills/research/arxiv_search.py` 注释。
    "数据泄漏": "leakage",                     # 端到端 k=4 P0.00→1.00/u0→4
    "少样本": "few-shot",                      # k=20 P0.60→0.80 · u5→20
    "权重衰减": "weight decay",                # k=4 P0.00→0.75/u0→4
    "集成": "ensemble",                        # k=20 P0.40→0.60
    "过拟合": "overfitting",                   # k=4 P0.50→0.75
    "早停": "early stopping",                  # 改前 P1.00/**u1** → u4
    "损失函数": "loss function",               # k=4 P0.75/u4
    "重排序": "reranking",                     # 改前 u3 → u4
    "对抗样本": "adversarial examples",        # k=4 P0.00→1.00/u0→4
    # —— 2026-10-06 补第三批：38 个常用概念里表里还没有的 14 个（另 24 个早已在表里）——
    # ⚠ 这 7 条与前两批 14 条有一个**结构差别**：它们**全都是既有词的子串**。
    #   所以下面除了常规的「能发短语」，还钉了「组合查询里长词优先不被破坏」。
    "卷积": "convolutional",                  # 静态 50/60·0.52 · k=4 u2→u4
    "注意力": "self-attention",                # 静态 25/60·0.50 · ⊂ `注意力机制`
    "工具调用": "tool calling",                # 静态 16/60·0.46
    "记忆": "long-term memory",                # 静态 16/60·0.64 · ⊂ `长短期记忆`
    "规划": "plan and execute",                # 静态 1/60·0.50
    "自我反思": "reflection",                  # 静态 51/60·0.47 · k=4 P0.00→1.00/u0→4
    "监督学习": "supervised learning",         # 静态 51/60·0.50 · ⊂ `半监督学习`
    # —— 2026-10-06 补第四批：**静态闸没过**、靠端到端才量出来的三条 ——
    #   前面几批是「先静态闸再端到端」的**串行**做法，会系统性漏掉这一类。
    #   `激活函数` 就是漏网的：静态 0.37 没过闸，而端到端是**零召回**。
    "激活函数": "relu",                        # 静态仅 0.34；k=4 P0.00/u0 → P0.50/u4
    "提示词": "prompt",                        # 静态仅 0.14；k=4 P0.75→1.00，k=20 u6→u20
    "推理链": "chain-of-thought",              # 静态 0.34；k=20 P0.25→0.92
}

# 覆盖金标更高、但精度上限太差而**故意不收**的词。
# 这条是守卫：有人"顺手把一致性也补上"时它会红。
DELIBERATELY_ABSENT = {
    "一致性": "覆盖 10/11 但精度上限 0.02（409 篇含 consistency）",
    "污染": "覆盖 8/8 但精度上限 0.14（56 篇）",
    # ⚠ 这条是**另一种**不收的理由，2026-10-06 加，单独记：
    #   它的静态精度上限 0.55 **是过闸的**（覆盖 47/60、命中 85 篇），
    #   但逐条加进表后 `paper_retrieval_eval` 实测 **unique 掉到 17**
    #   —— 召回不升反降。原因是它不在表里时走 CJK 支路，**碰巧**命中了
    #   21 篇金标（噪音里的巧合）；桥到 `reward models` 之后是精确但窄。
    # ⇒ 「静态精度过闸」**不等于**「该收」。那个 21 篇不是「它本来就管用」，
    #   是「没桥接时的运气」。没有它就会有人照着精度表把这条补回去。
    #
    # ⚠⚠ **2026-10-06 复核把这条的理由改准了**（结论方向没错，k 标错了一档）：
    #   逐条量 unique 随 k 的走势：
    #       k=4   无桥接 P0.75/u4  →  +reward models  **P1.00/u4**
    #       k=10  无桥接 P0.70/u10 →  +reward models  P0.70/u10
    #       k=20  无桥接 P0.65/u20 →  +reward models  P0.59/**u17**
    #       k=21  无桥接 **P0.67/u21** → P0.59/u17
    #   ① 那个「21 篇」出自 **k=21 那一档**，不是 k=20（k=20 改前就是 u20）。
    #   ② 在**产品真正给的 k=4** 上它是**净赚**（0.75→1.00，u 不变）。
    # ⚠⚠ **2026-10-23 重测（配方第一次跑起来）**：金标用 `reward model` ⇒ 60 篇
    #   · **向量腿没跑**（纯 FTS）· 真库**只读**：
    #     无桥接            k=4 **P0.25**/u4/命中 1   k=20 **P0.15**/u20/命中 3
    #     +reward model            P0.75/u4/命中 3        P0.35/u20/命中 7
    #     +reward models           P0.75/u4/命中 3        **P0.50**/u20/命中 **10**
    #     +reward modelling        P0.25/u4/命中 1        P0.15/u20/命中 3
    #   ⇒ ⇒ **k=4 的「净赚」方向复现了**（0.25→0.75）。
    #   ⚠⚠ **但 k=20 那一半「无法复算」** —— 上面写的「u20→u17」用的是**另一个金标**
    #   ⇒ ⇒ 而**当年连金标是什么、候选是哪几个都没记下来**
    #   ⇒ ⇒ ⇒ 所以**不能**拿今天的数去说「k=20 的结论被推翻了」
    #   ⇒ ⇒ ⇒ 准确的话是：**它连跟自己的基线对账都做不到**。
    #   ⚖ **今天同一个金标下**：`reward models` 在 k=20 命中 **10** 篇、
    #   `reward model` 只有 **7** 篇 ⇒ ⇒ **候选可能没选对**（账本债 **D55**）。
    #   ⇒ 当时的结论是「仍然不收」，依据是「k=20/21 档 u 从 20~21 掉到 17」，
    #     **不是**「它在 k=4 上有害」或「k=4 上中性」。
    # ⚠⚠ 2026-10-22：`奖励模型` **已从本表移走** ——
    #   它已被收进术语表（`skills/research/arxiv_search.py`：`"奖励模型": "reward model"`，
    #   上游 `ff2700b0` 收的，依据是「4000 篇真实标题里命中占比 **0.9%**」）。
    #   ⇒ 本表是「**刻意不收**」的清单 ⇒ **已经收了的词不该还留在这儿**
    #   ⇒ 留着就是「同一个词既说收了又说没收」
    #   ⇒ ⇒ **两条判据当场互相打脸**：
    #     `skills/tests/test_arxiv_zh_mainline_terms.py` 说它**该在**；
    #     本文件原来那条说它**不该在** ⇒ ⇒ **3 条红**，且那 3 条红是**对的**。
    #   ⚖ 处置照本文件**自己的先例**：`激活函数` / `提示词` / `推理链`
    #   当年也是「表里收了、本表还写着不收」⇒ 处置是**把本表里的条目移走**
    #   （不是把表里的词删回去）⇒ ⇒ **本表与产品对齐**。
    # ⚠⚠ **但端到端那份量测的配方不在仓里**：
    #   判据原文点名的 `probe_world_model.py` / `probe_reward_model_recheck.py`
    #   **仓里没有这两个文件** ⇒ ⇒ 「桥接零收益」这个结论**现在无法复算**
    #   ⇒ ⇒ 已登记为债 ⇒ ⚠ **别把它当成「已复核」的结论继续引用**。
    # ✅ **2026-10-23（第三十六轮 · 债 D54 已还）：配方进仓了** ——
    #   `scripts/probes/probe_bridge_term.py`（**真库只读**）⇒ ⇒ 「桥接有没有收益」
    #   **现在可复算** ⇒ ⇒ 下面引的那几个数从「传闻」变成「可复核的结论」。
    #   重算：`.venv/bin/python scripts/probes/probe_bridge_term.py --term 世界模型
    #   --gold-regex 'world model' --candidates 'world model' 'world models' 'world modelling'`
    #   ⚖ 它**直接用**评测 harness 的金标与检索 ⇒ ⇒ **同一把尺子不许分家**
    #   ⇒ ⇒ 守卫生成它是「配方在仓里」（`tests/e1/test_bridge_probe_recipe.py`）。
    #   ⚠⚠ 当年点名的 `probe_world_model.py` / `probe_reward_model_recheck.py`
    #   **两个仍然不在仓里**（它们只存在于那句话里）⇒ ⇒ 要重算，用上面那个配方。
    # —— 2026-10-06 第二批：覆盖金标 60/60 但精度远低于 0.45 闸的四个。
    #   共同的病是「含这个词」≠「讲这个概念」，`baseline` 尤其：
    #   627 篇命中里只有 60 篇真在讲基线。
    "学习率": "覆盖 57/60 但命中 400 篇 ⇒ 精度 0.14（最好候选也只有 0.39）",
    "消融": "覆盖 60/60 但命中 458 篇 ⇒ 精度 0.13（最好候选 0.16）",
    "零样本": "覆盖 60/60 但命中 173 篇 ⇒ 精度 0.35",
    "基线": "覆盖 60/60 但命中 627 篇 ⇒ 精度 0.10",
    # ⚠ **第三种**不收的理由：桥接它**没有任何收益**。
    #   `世界模型` 同样完全没桥接（`phrases == []`），逐条实测：
    #     无桥接      k=4 **P1.00/u4**   k=20 **P1.00/u20**
    #     +world model        P1.00/u4        P1.00/u20
    #     +world models       P1.00/u4        P1.00/u20
    #     +world modelling    P1.00/u4        P0.95/u20
    #   ⇒ 三个候选在 k=4 上与不桥接**逐位相同**，静态精度也不差
    #     （world model 0.68 / world models 0.69）。加它只是让表变长。
    #   ⇒ **「没桥接」不等于「该桥接」** —— 这是与前两种并列的第三种理由：
    #     ①精度太差 ②静态过闸但端到端变差 ③**端到端根本没有提升空间**。
    # ⚠⚠ 2026-10-22：`世界模型` **已从本表移走**（与 `奖励模型` 同一次处置）
    #   —— 它已被收进术语表（`"世界模型": "world model"`，上游 `ff2700b0`，
    #   依据是「4000 篇真实标题里命中占比 **0.5%**」）。
    #   ⇒ 「第三种理由」这段**仍然成立、仍然该记着**
    #   （端到端确实零收益 ⇒ 收它**没有精度上的好处**），
    #   ⚠ **只是产品已经收了** ⇒ ⇒ 它的成本是「表变长」，不是「精度变差」。
    #   ⚠⚠ **量它的配方不在仓里**（`probe_world_model.py` 仓里没有）
    #   ⇒ ⇒ 「零收益」这个结论**无法复算** ⇒ 已登记为债。
    #   ✅ **2026-10-23：债 D54 已还** —— 配方进了仓
    #   （`scripts/probes/probe_bridge_term.py`）⇒ ⇒ 「零收益」**可复算**了
    #   ⇒ ⇒ 重算命令见上面那段。
    # ⚠⚠⚠ **2026-10-23 重测（配方第一次跑起来）：上面那组数「世界模型」那一段
    #   **已经不复现**了** ——
    #     无桥接      k=4 **P0.50**/u4/命中 2   k=20 **P0.30**/u20/命中 6
    #     +world model        P0.25/u4/命中 1        P0.40/u20/命中 8
    #     +world models       P0.50/u4/命中 2        P0.30/u20/命中 6
    #     +world modelling    P0.50/u4/命中 2        P0.30/u20/命中 6
    #   ⇒ ⇒ 上面写的「三个候选在 k=4 上与不桥接**逐位相同**」**今天不成立**
    #   （`+world model` 在 k=4 上**更差**、在 k=20 上**更好**）。
    #   ⚖ 金标 `world model` ⇒ 60 篇 · **向量腿没跑**（纯 FTS）· 真库**只读**。
    #   ⚖⚠ **不是「当年测错了」** —— 当年那组数**对它那时的库是对的**
    #   ⇒ ⇒ 准确的说法是：**结论会过期，而没有人能发现**
    #   ⇒ ⇒ 而**这个发现本身就是靠上面那个配方做出来的**。
    # —— 2026-10-06 第三批：静态精度就没过 0.45 闸的五个。
    #   「含这个词」≠「讲这个概念」，`attention` 那种量级的问题。
    # ⚠⚠⚠ 2026-10-22 修（ruff F601 抓出来的）：`正则化` 与 `泛化`
    #   **各写了两遍** —— 第三批写一次（静态精度没过闸），第四批又写一次
    #   （桥接零收益）⇒ ⇒ **同一个 dict 字面量里出现同名键**
    #   ⇒ ⇒ **后一份把前一份静默覆盖了** ⇒ ⇒ 第三批那条理由
    #     （静态最好 0.27 / 0.19，**没过 0.45 闸**）**整个消失了**，
    #     而报告里、参数化 id 里看到的都是第四批那一条。
    # ⚖ 处置：**合并成一条**，两边的依据都留着 ——
    #   静态精度没过闸是**更决定性**的理由（连静态都过不了，
    #   根本不必看端到端）；端到端那组数说明「就算勉强要收也没有收益」。
    #   ⇒ **一条词 ⇒ 一个键 ⇒ 一条理由**（键重复就是信息丢失）。
    "正则化": "静态最好 0.27（没过 0.45 闸；regularization 0.21）· "
              "不桥接 k=4 P0.75/u4、k=20 P0.90/u20；三个候选 k=4 逐位相同、k=20 全部更差",
    "泛化": "静态最好 0.19（没过 0.45 闸；generalization 覆盖 51/60 但命中 352 篇）· "
            "不桥接 k=4 P1.00/u4、k=20 P0.40/u20；k=4 逐位相同，k=20 只 +0.10 而静态精度 0.14",
    # ⚠ 原来这里有 `激活函数` / `提示词` / `推理链` 三条 ——
    #   第四批把它们收进表了，同一个词不能既「不收」又「收」，
    #   判据当场报了 3 条红（**那 3 条红是对的**）。
    #   移走理由见上面那段注释与文末「两道闸必须并列」那节。
    # —— 第四批里「**桥接零收益**」的两个（与 `世界模型` 同族）：
    # —— 第三批里**静态过闸却端到端变差**的两个，又两个「奖励模型」同族：
    "梯度": "`gradient descent` 静态 0.49 过闸，但端到端 k=4 P0.50→0.25、k=20 P0.25→0.20",
    "推理速度": "`inference latency` 静态精度 1.00 满分，端到端 k=4 P0.00→0.25、k=20 P0.05→0.08",
    # ⚠⚠ **下面这三条在第三批时曾被写进本表，第四批又收走了。**
    #   它们留在 `DELIBERATELY_ABSENT` 里时，判据当场报红 ——
    #   **那是对的红**：同一个词不能既「不收」又「收」，
    #   判据把这次的自相矛盾摆出来了，而不是让两处注释各说各话。
    #
    #   为什么收：`激活函数` 的端到端是**零召回**（k=4 P0.00/u0），
    #   静态精度低恰恰是零召回的**成因**，不是它该被挡下的证据。
    #   详见文末「两道闸必须并列」那节。
    #
    # "激活函数": "静态最好 0.27 —— 但端到端 k=4 P0.00/u0 是零召回",
    # "提示词":   "静态最好 0.19 —— 但端到端 k=20 覆盖 u6→u20",
    # "推理链":   "静态最好 0.34 —— 但它被 `推理` 吃掉，发成了 inference",
    # —— 第四批里「**桥接零收益**」的两个（与 `世界模型` 同族）：
    #   它们不是缺口，是**已经够好了**。三个候选逐个量，端到端都不比不桥接好。
    # ⚠⚠ 2026-10-22：`正则化` / `泛化` 的第四批条目**已并进上面第三批那一条**
    #   （ruff F601：同名键 ⇒ 前一份被静默覆盖 ⇒ 第三批的理由整个丢了）
    #   ⇒ 这里**不再重复写一遍** ⇒ 一个词一个键一条理由。
}


# ── 表本身 ────────────────────────────────────────────────────────

@pytest.mark.parametrize("zh,en", sorted(MEASURED.items()))
def test_量出来的映射在表里(zh: str, en: str):
    from skills.research.arxiv_search import _ZH_EN_TERMS

    assert zh in _ZH_EN_TERMS, f"「{zh}」中文提问实测 0 召回，表里却没有"
    assert _ZH_EN_TERMS[zh] == en, (
        f"「{zh}」映射成了 {_ZH_EN_TERMS[zh]!r}，实测选的是 {en!r}。"
        f"换之前先跑 benchmarks/baselines/paper_retrieval_eval.py 重量精度上限")


@pytest.mark.parametrize("zh,why", sorted(DELIBERATELY_ABSENT.items()))
def test_高噪声词不许被补进表(zh: str, why: str):
    """守卫：覆盖金标多 ≠ 该收。产品给 4 条引用，错的比少更糟。"""
    from skills.research.arxiv_search import _ZH_EN_TERMS

    assert zh not in _ZH_EN_TERMS, (
        f"「{zh}」不该在表里（{why}）。"
        f"要收它得先拿出量过的新精度上限，不是看着覆盖高就加。")


# ── 桥接行为：一次提问只发一条英文短语 ────────────────────────────

@pytest.mark.parametrize("zh,en", sorted(MEASURED.items()))
def test_每个新词都能发出对应的英文短语(zh: str, en: str):
    from indexer.search import _scan_bridge

    phrases, hits = _scan_bridge(zh)
    assert hits == [zh], f"「{zh}」没被判为命中：{hits}"
    assert phrases == [f'"{en}"'], f"英文支路不对：{phrases}"


@pytest.mark.parametrize("zh,en", sorted(MEASURED.items()))
def test_放进句子里也能发(zh: str, en: str):
    """用户不是只打一个术语，是打一整句。"""
    from indexer.search import _scan_bridge

    phrases, hits = _scan_bridge(f"{zh}这个问题怎么解决")
    assert zh in hits, f"句子里没认出「{zh}」：{hits}"
    assert f'"{en}"' in phrases, f"英文支路缺了 {en}：{phrases}"


def test_长词优先不被新词打乱():
    """`长上下文学习` 必须只发 in-context learning。

    新加的 `长上下文`（4 字）和既有的 `上下文学习`（5 字）会撞：
    如果按字典序而不是长度优先，「长上下文学习」会先被切成
    `long context` + `学习`，in-context learning 就丢了 ——
    而用户问的显然是 in-context learning。
    """
    from indexer.search import _scan_bridge

    phrases, hits = _scan_bridge("长上下文学习怎么做")
    assert phrases == ['"in-context learning"'], f"长词消费被破坏：{phrases}"
    assert hits == ["上下文学习"], f"命中词报错了：{hits}"
    assert "长上下文" not in hits, "被消费的词不该再报一次"


# ── 「没桥接」不等于「该桥接」：把两类无桥接概念的现状钉住 ────────
#
# `世界模型` 与 `奖励模型` 都是 `phrases == []`（表里没有、走纯 CJK 支路），
# 但它们**不是同一种情况**：
#   `世界模型` 无桥接就 P1.00/u4 与 P1.00/u20 ⇒ 桥接零收益，不收
#   `奖励模型` 无桥接 P0.75/u4，桥到 reward models 在 k=4 上更好、
#              在 k=20/21 上 u 从 20~21 掉到 17 ⇒ 仍不收
#
# ⇒ 「这两个词查不到英文支路」是**事实**，「所以该补」是**推论**，
#   两者之间没有必然联系。这条守卫把事实钉住，让下一个人
#   看到 `phrases == []` 时必须先去量，而不是顺手补。

def test_刻意不收的词仍然无桥接():
    """「没桥接」不等于「该桥接」—— 把这件事**按表钉住**，而不是钉两个词。

    ⚖ 2026-10-22：原来这条只钉 `世界模型` 与 `奖励模型` **两个词**，
    而这两个词**已被收进术语表**（上游 `ff2700b0`）⇒ 本条判红
    ⇒ ⇒ 处置：那两个词已从 `DELIBERATELY_ABSENT` 移走（见上面的说明），
    **本条从「两个词」改成「表里每一个词」** ⇒ 覆盖面反而**更大**
    （10 条 ⇒ 9 条被这条守住）。

    ⚖ 这条守的是什么：
      「这些词查不到英文支路」是**事实**，「所以该补」是**推论**，
      两者之间**没有必然联系** ⇒ ⇒ 下一个人看到 `phrases == []`
      时必须**先去量**，而不是顺手补。

    ⚠⚠ **一条被刻意排除的**：`推理速度` —— 它**确实**会发出 `"inference"`，
      但那是**另一个词**（`推理`）的条目把它带出来的，
      **不是** `推理速度` 自己被加进了表
      ⇒ ⇒ 它是**另一条性质**（一个词的条目泄漏到它的子串/上位词），
      **已单独登记为债**，不混进本条
      ⇒ ⚠ **不是**「没检查」—— 它的现状写在下面那条判据里。
    """
    from indexer.search import _scan_bridge

    for zh in sorted(DELIBERATELY_ABSENT):
        if zh == "推理速度":
            continue        # ⚠ 理由见 docstring；泄漏已单独登记为债
        phrases, hits = _scan_bridge(zh)
        assert phrases == [] and hits == [], (
            f"「{zh}」现在会发 {phrases} 了 —— 如果是有人补进了表，"
            f"请先跑量测脚本量出端到端收益，没有收益就把它移出词表。"
            f"（⚠ 量测脚本的配方不在仓里这件事，本身也是一笔债。）")


def test_推理速度的英文泄漏是已知的():
    """⚠⚠ **如实记录一条已知的泄漏**，而不是把它藏起来。

    ⚖ `推理速度` **不在**术语表里（`DELIBERATELY_ABSENT` 说它不该收，
      而且量过：候选 `inference latency` 静态精度满分、端到端却更差）
    ⇒ 但 `_scan_bridge("推理速度")` 仍会发出 `"inference"`
    —— 那是**另一个词**（`推理`）的条目**顺带**把它带出来的。

    ⚖⚠ 所以本条断言的是**现状**（红 ⇒ 有人动了它 ⇒ 得重新评估），
      **不是**说「这样是对的」。
    ⇒ ⚠⚠ **量这条的脚本不在仓里** ⇒ 「端到端更差」这个结论**现在无法复算**
      ⇒ ⇒ 已登记为债 ⇒ ⚠ **别把它当成「已复核」的结论继续引用**。
    """
    from indexer.search import _scan_bridge

    phrases, hits = _scan_bridge("推理速度")
    assert phrases == ['"inference"'] and hits == ["推理"], (
        "「推理速度」的桥接现状变了（原来是被 `推理` 顺带带出 \"inference\"）"
        "：%r / %r ⇒ 请重新评估：是表被改了，还是 `_scan_bridge` 的切词改了？"
        % (phrases, hits))


# ── 第三批特有：短词是长词的子串 ⇒ 有一条**只属于这一批**的失效模式 ──
#
# 第三批那 7 条**全都是既有词的子串**（`注意力` ⊂ `注意力机制` 等），
# 而前两批 14 条一条都不是。差别不是学术性的：
#
#   若「长词优先」哪天被改坏，这 7 条会**静默失效** —— 被更长的词整段吃掉，
#   一条英文短语都发不出。而那个症状与「表里压根没这个词」**完全一样**：
#   `_scan_bridge` 返回 `([], [])`。⇒ 光靠上面两条判据区分不了这两种失效。
#
# 所以这里钉的是**可区分**的那个方向：既有长词必须**继续**压过新短词。
# 一旦它们变了，红的是这一条，指向「长词优先坏了」，而不是「短词没生效」。

_LONG_WINS_SHORT = [
    ("注意力机制", '"attention mechanism"', "注意力"),
    ("卷积神经网络", '"convolutional neural network"', "卷积"),
    ("长短期记忆", '"long short-term memory"', "记忆"),
    ("半监督学习", '"semi-supervised learning"', "监督学习"),
]


@pytest.mark.parametrize("query,expected,short", _LONG_WINS_SHORT)
def test_第三批的短词不会反过来吃掉既有长词(query, expected, short):
    from indexer.search import _scan_bridge
    from skills.research.arxiv_search import _ZH_EN_TERMS

    assert short in _ZH_EN_TERMS, (
        f"「{short}」不在表里了 —— 若是有意移除，请把这一条一起调整；"
        f"它与「{query}」是子串关系，测试前提变了")
    phrases, hits = _scan_bridge(query)
    assert phrases == [expected], (
        f"「{query}」的桥接被短词「{short}」抢走了：{phrases}。"
        f"长词优先被破坏 ⇒ 第三批那 7 条也会全部静默失效")
    assert short not in hits, f"被消费掉的短词不该被报成命中：{hits}"


def test_推理链不再被推理吃掉():
    """这一条钉的是**一个已实测到的错**，不是假想风险。

    实测（加 `推理链` 之前）：

        _scan_bridge("推理链") → (['"inference"'], ['推理'])

    `inference` 是「推论/推断」，与 chain-of-thought 毫无关系；而
    `思维链`（21 概念之一）早已正确映射。用户打「推理链」却被送去搜
    inference —— 这就是「静默地把用户指到不相干的东西」。

    ⚠ 注意这条与上面那条**方向相反**：
      上面守「长词必须压过短词」，这里守「**没有更长的词可压时，
      短词必须自己发得出短语，而不是被另一个短词吃掉**」。
      两者都是长词优先的**副作用**，缺一不可。
    """
    from indexer.search import _scan_bridge

    phrases, hits = _scan_bridge("推理链")
    assert hits == ["推理链"], f"「推理链」被切成了 {hits} —— 被别的短词吃掉了"
    assert phrases == ['"chain-of-thought"'], f"「推理链」发错了短语：{phrases}"


def test_思维链这个既有没有被推理链影响():
    """对照组：加 `推理链` 不能动 `思维链`（两者映射相同，来源不同）。"""
    from indexer.search import _scan_bridge

    phrases, hits = _scan_bridge("思维链")
    assert hits == ["思维链"] and phrases == ['"chain-of-thought"'], (
        f"「思维链」被动过：{hits} → {phrases}")


def test_既有的长词优先没被破坏():
    """加新词不能顺手搞坏 `图神经网络` → 只发 graph neural network。"""
    from indexer.search import _scan_bridge

    phrases, _ = _scan_bridge("图神经网络怎么实现的")
    assert phrases == ['"graph neural network"'], phrases


def test_英文提问不受影响():
    """对照组：纯英文查询不该被这张表改写。"""
    from indexer.search import _scan_bridge

    for q in ("out-of-distribution robustness", "data contamination in benchmarks"):
        phrases, hits = _scan_bridge(q)
        assert hits == [], f"英文查询被中文表改写了：{q} → {phrases}"


# ── ★ 端到端：真库上原本 0 召回的两个概念必须真的召回 ────────────
#
# 上面的用例用的是表和桥接函数，证明不了**生产链路上**真的好了。
# 这两条跑真库（只读），用评测里实测为 0 的那两个查询。

@pytest.mark.real_library
@pytest.mark.parametrize("zh", ["事实一致性", "数据污染"])
def test_真库_原本零召回的中文提问现在有结果(zh: str):
    db = ROOT / "memory_store/papers.db"
    if not db.exists():
        pytest.skip("真库不在，跳过（不拿假库冒充真库）")
    import os

    from app.backend import chat

    old = os.environ.get("ASSISTANT_DATA_DIR")
    os.environ["ASSISTANT_DATA_DIR"] = str(ROOT / "memory_store")
    try:
        src, st = chat.retrieve_sources_detailed(zh, 4)
    finally:
        if old is None:
            os.environ.pop("ASSISTANT_DATA_DIR", None)
        else:
            os.environ["ASSISTANT_DATA_DIR"] = old
    ids = [s["paper_id"] for s in src]
    assert st["state"] == "ok", f"{zh} 检索没成功：{st}"
    assert ids, (
        f"「{zh}」中文提问实测 0 召回（库里分别有 11 / 8 篇在讲它）。"
        f"补了术语表还是 0 条，说明桥接没通电或映射不对。")


@pytest.mark.real_library
def test_真库_英文提问仍然正常_确认没把对照组改坏():
    """守英文那条路：加中文词表不该影响英文提问。"""
    db = ROOT / "memory_store/papers.db"
    if not db.exists():
        pytest.skip("真库不在，跳过")
    import os

    from app.backend import chat

    old = os.environ.get("ASSISTANT_DATA_DIR")
    os.environ["ASSISTANT_DATA_DIR"] = str(ROOT / "memory_store")
    try:
        src, st = chat.retrieve_sources_detailed("out-of-distribution generalization", 4)
    finally:
        if old is None:
            os.environ.pop("ASSISTANT_DATA_DIR", None)
        else:
            os.environ["ASSISTANT_DATA_DIR"] = old
    assert st["state"] == "ok", st
    assert len(src) == 4, f"英文路径应当不受影响，实际 {len(src)} 条"
