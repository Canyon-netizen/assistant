"""每日 arXiv 拉取：研究领域 → 检索式 → 入库 → 全文落地。

这是 `skills/arxiv_daily`（订阅配置 + digest）和 `db/arxiv_source`
（入库 + 全文）之间的那一段，也是「夜间定时」真正要调用的东西。

## 研究领域从哪来

2026-10-02 实测发现两个**互相矛盾**的来源：

1. `memory_store/long_term/default/profile.json` 里
   `研究领域 = "扩散模型 + 检索增强"`；
2. 但库里 837 篇真实语料的 `categories.task` 分布是
   rl 241 / mas 212 / multi-agent 183 / self-distillation 60 / game-ai 41 …

两者说的根本不是一件事。已与用户确认 **以真实语料为准**（那 837 篇
才是实际在读的东西）。所以这里的检索式**从库里的标签分布反推**，
而不是从 profile 那句自然语言 —— 后者既是二手的、又追不上语料变化。

## 为什么每条检索式都要独立

`skills/arxiv_search` 的中英术语表只有 85 条，安全闸门是「宁可查不到
也不要查错」：一条检索式里只要残留一个不认识的检索语义，**整条**作废。
实测 `「扩散模型 + 检索增强」` 返回 `("", ["扩散模型"])` —— 因为
「检索增强」不在表里。

所以领域被拆成**若干条独立的英文检索式**分别跑再合并：
一条不认识只损失那一条，其余照常（见 `arxiv_daily.fetch_new_detailed`）。

## 不做的事

- **不用 LLM 做相关性筛选**。用户明确要求先不装本地模型；arXiv 的
  category 过滤 + 多条检索式已经足够，不需要「智能」这一层。
- **不下载已有论文的 PDF**。实测 837 篇里 834 篇已有本地全文
  （`doctor_papers.py`：本地源在 834、失效 0）。真正缺原文的是
  **以后每天新拉的这些**，那条链路由本模块负责。
"""
from __future__ import annotations

import json
import sqlite3
from functools import partial
from typing import Any, Callable, Dict, List, Optional, Tuple

#: DPR 语料的 `categories.task` 标签 → arXiv 检索式与分类。
#:
#: 左列是**实测**的标签（从真实库 837 篇统计而来），右列是手写的映射。
#: 映射手写是没法回避的：DPR 的标签是 LLM 生成的自由词（"mas"、
#: "game-ai"、"intervention"），arXiv 的分类是受控词表（cs.MA、cs.GT），
#: 两边没有可自动推导的对应关系。
#:
#: `min_count` 是这条规则生效所需的最低篇数：库里某个标签只出现 2 次，
#: 照它拉 arXiv 每天就是一堆噪音。低于阈值的标签**不进**检索式，
#: 并且这条决定要能被调用方查到（见 `queries_from_library` 的 skipped）。
#: ⚠⚠⚠ 2026-10-07 **整张表重写**。原来那 12 条的 `label` 是
#: `rl` / `mas` / `rlhf` / `rag` / `intervention` / `robotics` …，
#: 而真库 `categories.task` 的实际词表是
#: `rl_agents` / `llm_reasoning` / `rlhf_finetuning` / `interpretability` … ——
#: **零交集**。
#:
#: 实测后果（`scripts/papers/arxiv_pull.py --dry-run`）：12 条规则**全部** 0 命中、
#: 全部不过阈值 ⇒ `derived` 为空 ⇒ **永久走 `FALLBACK_SUBSCRIPTION`**，
#: 也就是每晚去拉 `reinforcement learning` / `multi-agent LLM` / `LLM agent`
#: —— 和用户真正订阅的 steering / controllability / agent_rl **毫无关系**。
#:
#: 最讽刺的一条：原表里 `{"label": "intervention", "query": "representation
#: intervention steering"}` **正是** steering 方向，它失效纯粹是因为
#: label 叫 `intervention` 而库里那个词叫 `activation_steering`。
#:
#: ⇒ `label` 必须是**词表里真实存在的字符串**。这条现在由
#:   `tests/db/test_field_rules_match_vocabulary.py` 钉住 ——
#:   原来 `test_每条规则都有query和阈值` 只查结构完整，12 条全绿，
#:   而每一条都永远拉不到东西：**全 PASS 的判据等于没有判据**。
FIELD_RULES: List[Dict[str, Any]] = [
    # ── task 轴：研究领域 ────────────────────────────────────────
    {"label": "rl_agents", "axis": "task", "query": "reinforcement learning agent",
     "categories": ["cs.LG", "cs.AI", "cs.MA"], "min_count": 30},
    {"label": "rl_algorithms", "axis": "task",
     "query": "reinforcement learning algorithm",
     "categories": ["cs.LG"], "min_count": 30},
    {"label": "llm_reasoning", "axis": "task", "query": "language model reasoning",
     "categories": ["cs.CL", "cs.AI"], "min_count": 20},
    {"label": "llm_alignment", "axis": "task", "query": "LLM alignment",
     "categories": ["cs.CL", "cs.AI"], "min_count": 20},
    {"label": "interpretability", "axis": "task", "query": "model interpretability",
     "categories": ["cs.LG", "cs.CL"], "min_count": 20},
    {"label": "ai_safety", "axis": "task", "query": "AI safety",
     "categories": ["cs.AI", "cs.LG"], "min_count": 20},
    {"label": "instruction_tuning", "axis": "task", "query": "instruction tuning",
     "categories": ["cs.CL"], "min_count": 20},
    {"label": "hallucination_factuality", "axis": "task",
     "query": "hallucination factuality LLM",
     "categories": ["cs.CL"], "min_count": 20},
    {"label": "offline_rl", "axis": "task",
     "query": "offline reinforcement learning",
     "categories": ["cs.LG"], "min_count": 10},
    {"label": "rlhf_finetuning", "axis": "task", "query": "RLHF fine-tuning LLM",
     "categories": ["cs.LG", "cs.CL"], "min_count": 10},
    # ── method 轴：**只收「方向型」方法** ────────────────────────
    #
    # ⚠ 这里刻意打破「method 一律不收」那条老规矩，理由写清楚：
    #   `pruning_distillation` / `lora_peft` / `prompt_tuning` / `quantization`
    #   是**通用工程手法** —— 照它们拉回来的多半是「怎么把模型压小」，
    #   与「用户在研究什么」无关。
    #   而 `activation_steering` / `value_alignment` / `retrieval_augmented`
    #   是**有名字的研究方向**：steering 本身就是 LLM 可控性这个课题的
    #   专名，而用户订阅的正是 steering / controllability。
    #   收它们的唯一理由是：**不收就等于这个方向永远拉不到**。
    {"label": "activation_steering", "axis": "method",
     "query": "representation steering activation",
     "categories": ["cs.LG", "cs.CL"], "min_count": 10},
    # ⚠⚠⚠ **全表唯一一条用 AND 写法的规则**（2026-10-14 实测后逐条改，不是全局改）
    #
    # 为什么不写裸短语：`skills/research/arxiv_search.py:1962` 的
    #   `if err or papers: break` 会在短语侧返回 ≥1 条时**直接停**，
    #   AND 那一档**永远跑不到**。而这条规则恰好卡在这个缺口上。
    #
    # ⚠⚠⚴ **下面的数字全部量自「生产真正发出去的那条串」**（带 `categories`），
    #   不是裸串 —— 两者**不是同一个查询**：
    #
    #     生产串（phrase 侧，改之前）
    #       (all:"value alignment language model") AND (cat:cs.LG OR cat:cs.CL)
    #         total = **1**   ← *Aligned but Blind: Alignment Increases
    #                              Implicit Bias…*，**0/1 相关**
    #     生产串（AND 侧，改之后）
    #       (all:value AND all:alignment AND all:language AND all:model)
    #         AND (cat:cs.LG OR cat:cs.CL)
    #         total = **1459** · top-20 里 **4 条相关**
    #
    #   ⚠⚠ **我第一版量的是不带 `categories` 的裸串**（AND total=2026），
    #   ⚗ 那个数被写进了 `a1e46b29` 的 commit message 与 CLAUDE.md ——
    #   **量的东西与生产发的东西不是同一个**。
    #   ⚠ 更糟的是那 4 条里点名的 *Rawlsian Alignment Scaffold for Governance*
    #   **根本不在带分类的结果里**（它属于裸串那一版）。
    #   ✅ 结论方向不变（0/1 相关 → 4/20 相关），但**数与论文名单都要按带分类的写**。
    #   ⚠ 固化：量生产查询**不许手拼串** ——
    #   `.runtime/probe_v12_replay.py` 改成「用 `_fetch_with_retry` 替身把
    #   `run()` 真正会发的 URL 截下来，再原样重放」⇒ 实测串由生产代码担保，
    #   改了 `categories` 会自动跟随，不会悄悄过期。
    #
    #   带分类后那 4 条相关的是：
    #     *Differential Privacy Protected Preference Alignment* /
    #     *Predicting Alignment Generalization with Value Representations* /
    #     *Beyond Refusal Patterns: … LLM Safety Alignment* /
    #     *Which Preferences to Train On? … Multi-Objective Alignment*
    #
    # ⇒ 现状每轮拿 **0 篇相关**，改后约 **4 篇** ⇒ **逐条改是唯一出路**。
    #
    # ⚠⚠⛔ **别把它推广到别的规则**：实测全局改会让 `LLM alignment` 55%→**0%**
    #   （全是 pixel/graph/temporal alignment 同音异义）、
    #   `model interpretability` 20%→10%（天文学/光谱学/精神病学）、
    #   `language model reasoning` 55%→35%
    #   ⇒ **为了修好 1 条而弄坏 8 条现在正确的**。
    #
    # ⚠⚠⚴ **也别拿「省一次请求」当理由**（`skills/research/arxiv_search.py` 那段
    #   「不要改写成 AND 形式来省配额」的警告依然有效）：
    #   写死 AND 确实只发 1 次请求，但那是**代理指标** —— 它保证的是配额，
    #   不是相关性。此处**唯一的理由是实测精度**：短语侧 0/1 相关。
    # ⚠⚠ **代价要一起说**：AND 侧会把约 80% 的离题论文放进库
    #   （20 条里 16 条是 pixel/geometry/distillation 的同形词命中）。
    #   ⚠ 这是**拿召回换精度**，且只在**这一条**上做；`seen` 去重让它收敛。
    {"label": "value_alignment", "axis": "method",
     # ⚠ 字段前缀逐个手写：`_is_bare_phrase` 见到 `AND` 就返回 False
     #   ⇒ `variants = [query]` ⇒ **只发这一条**，AND 档直接生效。
     "query": "all:value AND all:alignment AND all:language AND all:model",
     "categories": ["cs.LG", "cs.CL"], "min_count": 5},
    {"label": "retrieval_augmented", "axis": "method",
     "query": "retrieval augmented generation",
     "categories": ["cs.CL", "cs.IR"], "min_count": 20},
    # ⚠ `self_training`(144) 刻意不收：它和 `pruning_distillation` 一样，
    #   「量大」但更偏手法而不是方向。宁可少，不要用「量大」当「相关」。
]

#: 库为空（刚装、还没导入语料）时的兜底。宁可少而准。
FALLBACK_SUBSCRIPTION: Dict[str, Any] = {
    "name": "default",
    "keywords": ["reinforcement learning", "multi-agent LLM", "LLM agent"],
    "categories": [],
    "max_results": 20,
}


def _tag_counts(conn: sqlite3.Connection, axis: str = "task") -> Dict[str, int]:
    """统计库里 `categories[axis]` 标签的篇数。

    ⚠ 2026-10-07：原来只数 `task`（函数名就叫 `_task_counts`），
    理由写在旧 docstring 里：「method/type 是**手段/体裁**，不是研究领域」。
    这条对 `pruning_distillation` / `lora_peft` 成立，
    但 `activation_steering` / `value_alignment` / `retrieval_augmented`
    是**有名字的研究方向**，只数 task 就等于**这些方向永远拉不到** ——
    而 steering 正是用户订阅的方向（见 `FIELD_RULES` 的说明）。

    ⇒ 改成按轴统计，`FIELD_RULES` 每条自带 `axis`。
    老函数名保留为薄封装，免得别处 import 断掉。
    """
    counts: Dict[str, int] = {}
    for (raw,) in conn.execute("SELECT meta_json FROM papers"):
        try:
            meta = json.loads(raw or "{}")
        except (TypeError, ValueError):
            continue
        # 解析成功**不等于**是对象：meta_json 可能是 `[]` 或 `"x"`
        # （手写行、外部导入）。`meta.get` 直接炸 —— 只 catch 解析异常不够。
        if not isinstance(meta, dict):
            continue
        cats = meta.get("categories")
        if not isinstance(cats, dict):
            continue
        val = cats.get(axis)
        items = [val] if isinstance(val, str) else (val or [])
        for t in items:
            t = str(t or "").strip()
            if t:
                counts[t] = counts.get(t, 0) + 1
    return counts


def _task_counts(conn: sqlite3.Connection) -> Dict[str, int]:
    """⚠ 保留旧名，等价于 `_tag_counts(conn, "task")`。"""
    return _tag_counts(conn, "task")


def rotation_priority(hist):
    """共享轮转键；改这里先跑 tests/db/test_arxiv_sub_rotation.py。
    hist 最新服务的标签在前，下标越大代表越久没拉，越应优先。
    同一标签可重复出现，必须取最近一次，即首次出现的下标。
    不能用字典推导构造 rank：后写会覆盖先写，留下最旧的下标。
    2026-10-15 曾因此专挑刚拉过的方向，反复让久未服务的方向让位。
    排序键越小越优先，所以已服务的用 len(hist) - i，别把方向写反。
    从没服务过的给 -1，优先于所有历史项。
    """
    rank = {}
    for i, label in enumerate(hist):
        if label not in rank:
            rank[label] = i
    return rank, partial(_rotation_key, rank=rank, history_size=len(hist))


def _rotation_key(item, *, rank, history_size):
    index = rank.get(item['label'])
    priority = -1 if index is None else history_size - index
    return priority, -item['count'], item['label']


def queries_from_directions(profiles, max_subs=8, recently_served=None) -> dict:
    hist = [str(x) for x in (recently_served or []) if str(x or '')]
    rank, priority = rotation_priority(hist)
    profiles = {profile['tag']: profile for profile in profiles}
    derived = [dict(label=p['tag'], axis='direction', count=0,
                    query=' OR '.join(lane['query_en'] for lane in p['lanes']),
                    categories=list(p['categories'])) for p in profiles.values()]
    derived.sort(key=priority)
    kept, rest = derived[:max_subs], derived[max_subs:]
    skipped = []
    for item in rest:
        label = item['label']
        reason = ("超过单订阅上限 %d；它在最近 %d 次服务里排第 %d 位"
                  "（1 = 刚拉过，⚠ 按**服务次数**记不是轮数），本轮让位给更久没拉的方向"
                  % (max_subs, len(hist), rank[label]+1)) if label in rank else \
                 '超过单订阅上限 %d，按篇数排在后面' % max_subs
        skipped.append(dict(label=label, axis='direction', count=0, reason=reason))
    previous = set(hist[:max_subs])
    return dict(subscription=dict(name='from-directions',
                                  keywords=[lane['query_en'] for item in kept for lane in profiles[item['label']]['lanes']],
                                  categories=[], max_results=20),
                derived=kept, skipped=skipped, missing=[], total_papers=0,
                rotation=dict(history=hist, prev_served=hist[:max_subs],
                              displaced_by_rotation=[d['label'] for d in rest if d['label'] in previous],
                              promoted_by_rotation=[d['label'] for d in kept if d['label'] not in previous]))


def queries_from_library(conn: sqlite3.Connection,
                         max_subs: int = 8,
                         recently_served: Optional[List[str]] = None
                         ) -> Dict[str, Any]:
    """按库里的标签分布生成订阅。

    返回::

        {"subscription": {...}, "derived": [{label, count, query, ...}],
         "skipped": [{label, count, reason}], "total_papers": N}

    `skipped` 必须一起返回：调用方要能回答「为什么没有 xxx 的订阅」。
    只给结果不给理由，用户会以为是自己配错了。

    ## `recently_served`：轮转（2026-10-12 加）

    ⚠⚠ 原实现按篇数降序取前 `max_subs`，那会造成**永久饿死**：
    库里篇数是**静态存量**，排序结果几乎不变 ⇒ 每轮都是同样那 8 条，
    排在第 9 名之后的方向**一次都轮不上**。

    实测本机 13 条合格规则、上限 8 ⇒ 5 条**每轮都被跳过**：
    `retrieval_augmented` 360 篇、`activation_steering` 148、
    `rlhf_finetuning` 88、`value_alignment` 63、`offline_rl` 54。
    ⚠ 其中 `activation_steering` 是**用户订阅的方向**（见 `FIELD_RULES`
    的说明），也就是「用户明确要的」被一个排序规则悄悄挤出去了。

    ⇒ 更糟的是这个排序**问错了问题**：它用「我库里哪个方向存量最多」
    决定「下一轮拉什么」，于是富者愈富 —— 越读越多的方向越被优先拉，
    而「还没读过的方向」永远排在后面。

    `recently_served` = **上一轮服务过的标签，最新的在前**。
    排序改为 `(在历史里的次序, -篇数, 标签)`：
    从没服务过的（`len(hist)`）排在所有历史项**前面** ⇒
    最久没拉的方向优先，被挤掉的下一轮自动上来。

    ⚠ **默认 `None` 时排序与旧行为逐条相同**（次序全相等 ⇒ 退回
    `-篇数, 标签`），既有判据 `test_按篇数降序并受上限约束` 不受影响。
    """
    # ⚠ 两轴分别统计。`FIELD_RULES` 每条自带 `axis`，
    #   所以一条 method 规则不会去 task 表里找（那永远找不到）。
    by_axis: Dict[str, Dict[str, int]] = {}
    for rule in FIELD_RULES:
        ax = rule.get("axis", "task")
        if ax not in by_axis:
            by_axis[ax] = _tag_counts(conn, ax)
    counts = by_axis.get("task", {})
    total = sum(counts.values())
    if not counts and not any(by_axis.get(a) for a in by_axis):
        return {"subscription": dict(FALLBACK_SUBSCRIPTION),
                "derived": [], "skipped": [],
                "total_papers": 0,
                "note": "库里还没有任何 task 标签，用兜底订阅"}

    derived, skipped, missing = [], [], []
    for rule in FIELD_RULES:
        ax = rule.get("axis", "task")
        n = by_axis.get(ax, {}).get(rule["label"], 0)
        if n < rule["min_count"]:
            # ⚠ 0 命中也要说「词表里没有这个词」，而不只是「篇数不够」——
            #   前者是**表与词表对不上**（要改代码），后者是阈值问题
            #   （数据涨上来就好）。混成一句话就永远查不出前者。
            reason = ("词表里没有 %s.%s 这个标签（规则与词表对不上）"
                      % (ax, rule["label"])) if n == 0 else \
                     ("只有 %d 篇，低于阈值 %d" % (n, rule["min_count"]))
            if n:
                skipped.append({"label": rule["label"], "axis": ax,
                                "count": n, "reason": reason})
            else:
                missing.append({"label": rule["label"], "axis": ax,
                                "reason": reason})
            continue
        derived.append({"label": rule["label"], "axis": ax, "count": n,
                        "query": rule["query"],
                        "categories": list(rule["categories"])})

    if not derived:
        return {"subscription": dict(FALLBACK_SUBSCRIPTION),
                "derived": [], "skipped": skipped, "missing": missing,
                "total_papers": total,
                "note": "没有标签达到阈值，用兜底订阅"}

    # ⚠ 排序键第一项是「最近服务过没有」，**不是篇数**。
    #   没有 `recently_served`（首轮 / 旧调用方）时全部次序相等，
    #   自然退回按篇数降序 ⇒ 行为与旧版逐条一致。
    hist = [str(x) for x in (recently_served or []) if str(x or "")]
    rank, priority = rotation_priority(hist)

    # ⚠⚠⚴ 2026-10-16 修：`promoted_by_rotation` 在**稳态下恒为空**。
    #
    # 原来的定义是「本轮选上的、**从没被服务过**的」：
    #
    #     "promoted_by_rotation": [d["label"] for d in kept
    #                              if d["label"] not in rank]
    #
    # ⚠ 一旦**所有**方向都至少被服务过一次（本库 13 条规则此刻全在历史里），
    #   `kept` 里每一条都在 `rank` 里 ⇒ 这个列表**永远是空的**
    #   ⇒ 日志永远打「本轮上位 无」。
    #
    # 🔴 而这恰恰发生在**轮转修复生效的那一刻**：那 5 个等了两轮的方向
    #   真的上位了，日志却说「无」。
    # ⚗⇒ 与其说这个字段坏了，不如说它**答的不是日志问的那个问题**：
    #   日志那一行是个三元组 ——
    #     上轮服务 / 本轮让位 / 本轮上位
    #   —— 后两个必须是**互为镜像**的一对。
    #   「让位」答的是「上轮选上、这轮没选上」，
    #   那「上位」就必须答「上轮没选上、这轮选上了」，
    #   **而不是**「历史上第一次」。
    #
    # ✅ 上一轮真正服务过的那批 = `hist[:max_subs]`：
    #   `_state_update` 每轮把本轮 `served` **一次性前置**进 `served_labels`
    #   （上限 64 条），所以最新的 `max_subs` 条就是上一轮的全集。
    #   ⚗ 实测佐证：真库 `served_labels[:8]` 与抓取日志里
    #     「那一轮真的服务过的 8 个」**逐条相同**
    #     （抄在 `.runtime/probe_rotation_blindspot.py:59-62`）。
    # ⚠ 已知近似：若上一轮服务数**少于** `max_subs`，窗口会跨到再上一轮。
    #   本项目 13 条规则 ≥ 上限 8 ⇒ 常态下不发生。
    prev_served = set(hist[:max_subs])

    derived.sort(key=priority)
    kept = derived[:max_subs]
    for d in derived[max_subs:]:
        lb = d["label"]
        # ⚠ 两种落选原因要分开说，否则用户会去调 `max_subs`
        #   （调大确实能解决「篇数不够」那种，但解决不了「刚拉过」这种）。
        if lb in rank:
            # ⚠⚠⚠ 2026-10-15 更正：这里原来写的是 **「%d 轮前」**，
            #   而 `rank[lb] + 1` 是**服务次数**（`hist` 里的下标），**不是轮数**
            #   —— `scripts/papers/arxiv_pull.py::_state_update` 每轮把本轮那
            #   `max_subs` 条 label **一次性追加**进 `served_labels`（上限 64 条），
            #   所以它混着好几轮。
            #   ⇒ 真库 `--dry-run` 实测：消息说「21 轮前」，真值 **约 3.5 轮前**
            #     （虚高 8×，因为 `max_subs=8`）。
            #   ⚗ **排序本身没错**：`rank` 只当单调序用（`_prio` 取
            #     `len(hist) - i`），与真实轮次**同序** ⇒ 错的是给人看的那句话。
            #     真库实测：生产键选出的 8 条与「按真实轮数」口径**逐条相同**。
            #   ⚠⚠ 这句是**唯一**能看出「为什么这个方向这轮没被拉」的地方，
            #     而虚高 8× 会把人推向「轮转窗口很长、有方向在被饿死」的误诊
            #     ⇒ 再去调大 `--max_subs`（那会让每晚多拉近 3 倍论文）。
            reason = ("超过单订阅上限 %d；它在最近 %d 次服务里排第 %d 位"
                      "（1 = 刚拉过，⚠ 按**服务次数**记不是轮数），"
                      "本轮让位给更久没拉的方向"
                      % (max_subs, len(hist), rank[lb] + 1))
        else:
            reason = "超过单订阅上限 %d，按篇数排在后面" % max_subs
        skipped.append({"label": lb, "axis": d.get("axis", "task"),
                        "count": d["count"], "reason": reason})

    return {
        "subscription": {
            "name": "from-library",
            # ⚠⚠⚠ 2026-10-14 更正本段注释（**原话是反的**）：
            #
            #   原注释写「统一加一个 categories 等于用最小公倍数去筛，
            #   会把绝大多数论文滤掉」。
            #   ⚗ **在 `skills/research/arxiv_search.py:1848` 的实际拼法下这句不成立**：
            #   cat_query 是 `" OR ".join("cat:%s")`，最终查询是
            #   `(原检索式) AND (cat:A OR cat:B)` ⇒ **并集只会更宽、不会更窄**。
            #   ⇒ 「会滤掉绝大多数」这个理由是**假的**。
            #
            # ⚠ 真正的理由是**语义**的，不是数量的：
            #   各条检索式的领域不同（cs.MA vs cs.CL），给全部检索式套同一个并集，
            #   等于让 `cs.MA` 那条也捞回 `cs.CL` 的论文 ⇒ **相关性被稀释**。
            #
            # ⚠⚠ 而**真正的障碍是粒度**：`FIELD_RULES` 的 `categories` 是**逐条**的，
            #   而订阅只有一个 subscription 级 `categories`；
            #   `skills/research/arxiv_daily.py::fetch_new_detailed` 只读
            #   `subscription.get("categories")` ⇒ 逐条分类**没有下游消费者**，
            #   于是它们在 `derived` 里带着、在订阅里丢掉（**死配置**）。
            #   ⇒ 要用上得改抓取链路的粒度，是架构决策，不是这里补一行。
            "keywords": [d["query"] for d in kept],
            "categories": [],
            "max_results": 20,
        },
        "derived": kept,
        "skipped": skipped,
        # ⚠ `missing` 单独一路：这些是**规则与词表对不上**（要改代码），
        #   与 `skipped` 的「篇数不够」（等数据涨上来就好）是两种病因。
        #   混在一起就永远查不出前者 —— 2026-10-07 那次 12 条规则全废，
        #   `skipped` 里一条记录都没有，因为 0 命中被 `if n:` 跳过了。
        "missing": missing,
        # ⚠ 轮转状态要**看得见**：没有它，「这次为什么少了一个方向」
        #   只能靠翻状态文件猜，而这正是当初饿死没人发现的原因。
        "rotation": {
            "history": hist,
            # ⚠ 上一轮真正服务过的那批（见上面 `prev_served` 的推导）
            "prev_served": [lb for lb in hist[:max_subs]],
            # ⚠⚠ 只有「上位」这一条曾经是坏的，「让位」不是 ——
            #   改动前实测：`displaced` 的两个定义（`in rank` /
            #   `in prev_served`）**结果完全相同**。
            #   为什么必然相同：`_prio = len(hist) - i`，i 越大越优先
            #   ⇒ **落选的就是刚被服务过的那几个** ⇒ 恒有
            #   `displaced ⊆ hist[:max_subs]`。
            #   ⚗ 写在这里，免得后人以为「两个字段成对，改一个就得改另一个」
            #   —— 那是**推测**，实测下来只有一个真的错。
            "displaced_by_rotation": [
                d["label"] for d in derived[max_subs:]
                if d["label"] in prev_served],
            # ⚠ 这个才是坏的那个：「从没被服务过」⇒ **稳态下恒为空**。
            #   「上位」要答的是「上轮没选上、这轮选上了」，
            #   而日志那一行是三元组：上轮服务 / 本轮让位 / 本轮上位。
            "promoted_by_rotation": [
                d["label"] for d in kept if d["label"] not in prev_served],
        },
        "total_papers": total,
    }


def run_pull(conn: sqlite3.Connection, subscription: Dict[str, Any],
             *, seen: Optional[List[str]] = None,
             download_fulltext: bool = True,
             fulltext_limit: Optional[int] = None,
             embed: bool = False,
             dest_root=None,
             arxiv_runner: Optional[Callable] = None,
             http_get: Optional[Callable[[str], bytes]] = None,
             min_interval: Optional[float] = None,
             relevance: Optional[Any] = None,
             post_ingest: Optional[Callable[[sqlite3.Connection, List[str]],
                                            Dict[str, Any]]] = None,
             progress=None) -> Dict[str, Any]:
    """跑一次完整拉取：检索 → 去重 → **相关性把关** → 全文 → 入库。

    顺序是刻意的：**先下全文再入库**。反过来的话，中途崩溃会留下
    无论文行的孤儿 .txt（实测探针踩到过 2 篇 161KB），而
    `doctor_papers.py` 只逐篇核对 papers 行，**孤儿文件查不出来**。
    先下后入库最坏情况是浪费一次下载（下次命中缓存），不会留垃圾。

    ## `relevance` 门槛（2026-10-07 加）

    实测那场事故：裸词检索式 `language model reasoning` 拉回
    「收入分布模型 / 引力波噪声 / 中微子磁矩」并报 **✅ 新增 3**。
    `b05cafc` 修了**检索式**（补字段前缀），但**结果本身没有第二道闸** ——
    任何未来的检索式退化（分类过滤失效、arXiv 排序变化、
    派生词表与用户意图漂移）仍会原样入库。

    ⇒ `relevance` 是一个可调用对象 `relevance(paper) -> (bool, reason)`，
    返回 False 的**照常下载全文**（省一次网络往返）但**不入库**，
    并在 `report["rejected"]` 里**逐条记明原因** ——
    被拒的必须看得见，否则就是「静默不抓」这种反向失败。

    ⚠ 默认 `None` = **不把关**（保持既有行为）。门槛需要 embedding 端点，
      而夜间跑批时那个端点可能不在线 ⇒ 默认不把关，
      **但报告里必须说明「本次未做相关性把关」**。
    """
    from db.arxiv_source import (ARXIV_MIN_INTERVAL, fetch_fulltexts,
                                 ingest_arxiv)
    from skills.research.arxiv_daily import fetch_new_detailed

    report: Dict[str, Any] = {
        "subscription": subscription.get("name"),
        "queries": [], "fetched": 0, "new_count": 0,
        "fulltext": {}, "ingest": {}, "ok": False, "errors": [],
        "rejected": [],
    }

    papers, problems = fetch_new_detailed(subscription, seen or [],
                                          arxiv_runner=arxiv_runner)
    report["query_errors"] = problems
    report["fetched"] = len(papers)
    if problems:
        report["errors"].extend(
            "检索式 %r 失败：%s" % (p.get("query"), p.get("error"))
            for p in problems)
    if not papers:
        report["errors"].append("一条新论文都没拉到")
        return report
    report["queries"] = sorted({str(p.get("matched_query") or "") for p in papers})

    # ── 相关性把关：入库之前 ────────────────────────────────────────
    if relevance is not None:
        kept = []
        for p in papers:
            try:
                ok, why = relevance(p)
            except Exception as e:                          # noqa: BLE001
                # ⚠ 门槛自己出错时**放行并记账**，不静默丢弃：
                #   一个坏门槛会让人以为「今天一条都没抓到」。
                kept.append(p)
                report["rejected"].append(
                    {"arxiv_id": p.get("arxiv_id"), "kept": True,
                     "reason": "门槛异常，按放行处理：%s: %s"
                               % (type(e).__name__, e)})
                continue
            if ok:
                kept.append(p)
            else:
                report["rejected"].append(
                    {"arxiv_id": p.get("arxiv_id"), "kept": False,
                     "reason": why or "低于相关性门槛"})
        report["kept_count"] = len(kept)
        if not kept:
            report["errors"].append(
                "拉到了 %d 篇，但全部未过相关性门槛" % len(papers))
        papers = kept
    else:
        report["relevance_checked"] = False
        # ⚠ 放 `notes` 不放 `errors`：`errors` 会进 `last_errors`
        #   （`scripts/papers/arxiv_pull.py:_state_update` 取前 10 条），
        #   而它同时装「真失败」⇒ 塞进提醒会**淹没真错误**，
        #   让「一条都没入库」被「本次没把关」顶掉。
        report.setdefault("notes", []).append(
            "本次**未做**相关性把关（没给 relevance 门槛）"
            "—— 检索式退化会原样入库")

    # 先给空值：download_fulltext=False 时下面那个分支不执行，
    # 而 ingest 仍要用 fulltexts —— 忘了初始化就是 UnboundLocalError
    # （2026-10-02 首轮跑就被抓到 9 条红）。
    fulltexts: Dict[str, str] = {}
    if download_fulltext and papers:
        fulltexts, fsummary = fetch_fulltexts(
            papers, dest_root=dest_root, limit=fulltext_limit,
            min_interval=ARXIV_MIN_INTERVAL if min_interval is None else min_interval,
            http_get=http_get, progress=progress)
        report["fulltext"] = {k: v for k, v in fsummary.items() if k != "errors"}
        report["errors"].extend(
            "全文未落地 %s：%s" % (e["arxiv_id"], e["error"])
            for e in fsummary.get("errors", []))

    stats = ingest_arxiv(conn, papers, embed=embed, fulltexts=fulltexts)
    report["ingest"] = stats
    report["new_count"] = stats["papers"]
    report["ok"] = bool(stats["papers"] or stats["updated"])
    if not report["ok"]:
        report["errors"].append("拉到了论文但一篇都没能入库")
    # 入库后处理（自动打标等）由调用方注入：db 层不 import app/scripts 的模块，
    # CLI 与 app 可各选各的实现。回调失败不许把「已经入库成功」判成失败
    # —— report 里单列 post_ingest。
    ids = [str(x) for x in (stats.get("ids") or []) if str(x or "")]
    if post_ingest is not None:
        if not ids:
            report["post_ingest"] = {"state": "skipped",
                                     "reason": "本轮没有论文入库"}
        else:
            try:
                report["post_ingest"] = post_ingest(conn, ids)
            except Exception as exc:  # noqa: BLE001 —— 后处理失败不连累入库
                report["post_ingest"] = {
                    "state": "error",
                    "reason": "%s: %s" % (type(exc).__name__, str(exc)[:200]),
                }
    return report
