# -*- coding: utf-8 -*-
"""**检索质量探针的查询集 —— 全仓唯一一份**（第四十三轮 · 2026-10-23）。

## 为什么要有这个文件

⚖⚠⚠ **2026-10-23 实测**：为了把账本 **D34** 结清
（「§6.11 那些数是在**旧闸门**下测的 ⇒ 已作废 ⇒ 必须重测」），
要在**真库 + 真向量腿**上重跑那三个探针
（`probe_leg_quality` / `probe_vector_leg` / `probe_readable_exposure`）。

⇒ ⇒ 结果发现：**同一批 15 条查询在仓里被抄了两遍**
（`probe_leg_quality.py` 一份 · `probe_vector_leg.py` 一份），
而 `probe_readable_exposure.py` 又是**另一套 6 条**
⇒ ⇒ 三个数**分别**对应三批不同的查询 ⇒ ⇒ 却都被写进账本当成一件事。

⚖⚠⚠ **抄本必然漂，而没有任何一道判据会发现** —— 这正是账本 §7 里记过的那族
事故（「**四道判据都绿**」反而是最危险的信号）：同一份事实散在两处
⇒ ⇒ 改了 A 处忘了 B 处 ⇒ ⇒ 两处报出不同的数 ⇒ ⇒ 而**谁也不知道该信哪个**。

⚖ 本仓的规矩是「**口径只留唯一一份**」（账本 §1.2）⇒ ⇒ 所以这份就是那一份。

## 为什么不放在 `core/` 或 `db/`

⚖ 因为它是**测量口径**，不是产品逻辑：
⚠ 放进 `core/` ⇒ ⇒ 看起来像「产品依赖它」⇒ ⇒ 而生产代码一行都不读它
⇒ ⇒ 以后有人「顺手清理未使用的模块」就会把它删掉
⇒ ⇒ 而删掉的正是**别人复算账本数字的唯一入口**。

⚖⚠ **守卫在** `tests/scripts/test_probe_queries_single_source.py`
⇒ ⇒ 那个文件会盯住「同族探针不许自带抄本」+「子集必须从这份里挑」。

## 这批查询是怎么挑的（口径要能被人复核）

⚖ 覆盖检索层最常被问的几类：**概念 / 主题 / 方法名 / 泛用词**，
⚖ 其中 `mixture of experts` 与 `position interpolation` 两条**历史上暴露过**
「向量腿把标题碎片排到前面」的问题 ⇒ ⇒ 留着它们 ⇒ ⇒ 复算时能盯着看。

⚖⚠ **不许偷偷改这份清单**：改了 ⇒ ⇒ 账本里那些数就再也复算不出来了
⇒ ⇒ 所以清单一改，账本里引用它的收据必须**同时**更新。
"""
from __future__ import annotations

#: 检索质量那一族探针共用的查询集（**账本 §6.11 起用的那批 15 条**）。
#:
#: ⚠⚠ **这是全仓唯一一份** ⇒ ⇒ 同族的探针只许 `import` 它
#: ⇒ ⇒ 不许自带字面量（守卫：`tests/scripts/test_probe_queries_single_source.py`）
PROBE_QUERIES = [
    "language model reasoning",
    "retrieval augmented generation",
    "activation steering",
    "chain of thought prompting",
    "speculative decoding",
    "mixture of experts",
    "reinforcement learning from human feedback",
    "attention interpretability",
    "knowledge distillation",
    "long context modeling",
    "tool use agent",
    "hallucination detection",
    "contrastive decoding",
    "position interpolation",
    "sparse autoencoder interpretability",
]

#: 泄漏探针（`scripts/probes/probe_leak_blocks.py`）用的**子集**。
#:
#: ⚖ 这两条在 `PROBE_QUERIES` 里（`activation steering` · `position interpolation`）
#: ⇒ ⇒ 它们当年各暴露过「向量腿那 2 块不是 KIND_BODY 的」⇒ ⇒ 留着单独看。
#:
#: ⚖⚠ **不许另写一份** ⇒ ⇒ 守卫会查「是不是这份的子集」
LEAK_PROBE_QUERIES = [
    "activation steering",
    "position interpolation",
]
