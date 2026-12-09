#!/usr/bin/env python3
"""论文打分器 v1：tag 匹配度为主，venue 按证据分档加权。

## 为什么是这个结构（2026-10-07 真库实测得出）

四档信号实测下来，只有两档能进合成：

| 信号 | 覆盖 | 结论 |
|---|---|---|
| `citation_count` | **0 / 18142** | ❌ 完全不可用（排序=常量函数） |
| `score`（DPR） | 786 篇 (4.3%) | ⚠ 与 venue **不相交**（0 篇官方收录） |
| `venue_status` | 87% 官方 + 13% 自述 | ✅ 需按 evidence 分档 |
| `categories.*` | 100%（task 46 种 / method 16 种） | ✅ **区分度最好** |

⇒ 打分 = **「与研究方向的标签匹配度」为主 + 「venue 证据强度」为辅**。

⚠⚠ `score` **不进合成**，只作为独立的 `dpr_backed` 标记：
实测它与官方收录**交集为 0**（786 篇里 0 篇有官方 proceedings 证据），
把它当数值加进去，等于把两批异质论文当成同质的两个维度。

## 三条不能省的语义

1. **得分必须自带「凭什么」**（`evidence` / `basis`）。
   一个没有依据的分数，界面上与有依据的长得一模一样。
2. **缺信号不等于 0 分。** 没 venue 的论文是「无 venue 证据」，
   不是「venue 差」。缺一律降权并标注，不参与排序优势。
3. **全文 vs 摘要必须分开。** 全库只有 796 篇（4.4%）有正文块；
   其余 17346 篇只能按标题+摘要评。混排会让摘要级的低质量论文
   与正文级的高质量论文**看起来一样可信** ⇒ `basis` 字段必须暴露这件事。

## 不做什么

- 不重算 `meta_json.score`（那是 DPR 的**原始证据**，见 CLAUDE.md）
- 不覆盖 `meta_json.venue_status`（同上）
- 不产出「总分」这种会掩盖缺失的单一数字（`total` 单独给出，
  且**只在所有档都有信号时**才有意义）
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import struct
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

# ⚠ 作为脚本直接跑时 `sys.path[0]` 是 `scripts/`，不是仓库根 ⇒
# `import core.paths` 会 ModuleNotFoundError。照 scripts/papers/arxiv_pull.py 的写法补。
_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from core.paths import data_root  # noqa: E402
# ⚠ 2026-10-09：向量 blob 的唯一编解码入口（fp32/fp16 靠长度区分）。
#   刻意放 core/：本脚本在模块级不 import `indexer.search`
#   （那会把整条检索栈拉起来），而 core 是两边都已经依赖的。
import core.embed_codec as _embed_codec  # noqa: E402

# ⚠⚠ 2026-10-19：公式与判据搬进 `core/research_rank.py`。
# ⚖ 搬的理由：同一份「研究相关名次」要同时被
# ⚖ ① 本脚本（CLI 打分榜）与 ② `app/backend/library.py`
# ⚖    （论文库列表的「研究相关名次」排序档）用
# ⚖ ⇒ **抄一份必然漂移**（本项目的真实事故：向量 blob 编解码也是为此才搬进 core/）。
# ⚗⇒ 定义只留一份，这里**再导出**一遍，⛔ 不是再写一遍。
from core.research_rank import (  # noqa: E402
    BASIS_WEIGHT, OFFICIAL_MARKERS, VENUE_WEIGHT, W_BASIS, W_TAG, W_VENUE,
    ScoreBreakdown, _basis_of, _categories_dict, score_paper, tag_match,
    venue_evidence_level,
)
#: 公开别名（与 `core.research_rank` 同一份定义）
basis_of = _basis_of
categories_dict = _categories_dict

# ⚠ 2026-10-07 删掉紧随其上的 `_ROOT = Path(__file__).resolve().parents[2]`。
#   它把上一行刚算对的 `_ROOT`（仓库根）覆盖成**根的上一级**，
#   而 `_ROOT` 在那之后**再没被用过** ⇒ 运行上无害，却长期让
#   `tests/repo_hygiene/test_syspath_insert_depth.py` 判红
#   （「parents[2]，但根是 parents[1]」），从提交 `f6ccf38` 起一直没处理。
#   ⇒ 留着它的人多半以为它在用；删掉它不改变任何行为。

# venue 的官方来源标记。**正向列举**，不写「不含某些词」——
# 反向写法在多出新格式的那天会静默把真证据降级。






def _ro(db_path: Path) -> sqlite3.Connection:
    """只读连接，**并且会等锁**。

    ⚠⚠ 2026-10-11 补 `busy_timeout`。
    原来三处都直接 `sqlite3.connect("file:…?mode=ro", uri=True)`
    —— 没有 busy_timeout ⇒ 后端正在写库时**立刻**抛
    `OperationalError: database is locked`，一个查询都不做。

    实测：ACL 全量补全跑着的时候，打分脚本**完全不可用**：
        OperationalError: database is locked
    而它明明是**只读**的（还设了 `query_only=ON`）⇒
    **只读不代表不等锁**，写事务未提交期间它照样拿不到读锁。

    ⇒ 给它 30 秒：写方每 20 篇提交一次（`backfill_proceedings.COMMIT_EVERY`），
    于是打分会在下一个提交点拿到读锁，而不是直接失败。
    """
    conn = sqlite3.connect("file:%s?mode=ro" % db_path, uri=True)
    conn.execute("PRAGMA busy_timeout=30000")   # 毫秒
    return conn


def score_db(db_path: Path, wanted_tags: Sequence[str],
             tag_weights: Optional[Dict[str, float]] = None,
             limit: Optional[int] = None) -> List[ScoreBreakdown]:
    conn = _ro(db_path)
    try:
        conn.execute("PRAGMA query_only=ON")
        body = {r[0] for r in conn.execute("SELECT DISTINCT paper_id FROM chunks")}
        rows = conn.execute("SELECT id, meta_json FROM papers").fetchall()
    finally:
        conn.close()
    # ⚠ `has_chunk` 只是「有没有块」，**不能**当「有没有正文」——
    #   块可能只是摘要切的。真正决定 basis 的是 `_basis_of`。
    #
    # ⚠ 这里每行 `meta_json` 被 `json.loads` **解析两次**（`_basis_of` 一次、
    #   `score_paper` 一次）。实测代价 **+43 ms**（单遍 0.042s → 双遍 0.085s），
    #   而 `score_db` 全库 18698 篇实测 0.163 s ≈ **11.4 万篇/秒**。
    #   ⇒ **刻意不优化**：要省这 43 ms 就得给 `score_paper` 加第二个
    #   「传已解析 dict」的入口 —— 那正是本文件刚拆掉的第二路径
    #   （见 `_categories_dict` 的来历）。别为 0.045 s 把它请回来。
    out = [score_paper(mj, pid in body, wanted_tags, tag_weights, pid,
                       chunk_basis=_basis_of(mj, pid in body))
           for pid, mj in rows]
    # ⚠ 排序口径要说清：**None 不参与排序**，不是当 0
    out.sort(key=lambda r: (r.total is not None, r.total or 0.0),
             reverse=True)
    return out[:limit] if limit else out


# ── 并列内的连续量：向量余弦（2026-10-08 新增）──────────────────────
#
# ## 为什么需要它（实测，不是推断）
# `total = 0.6×tag + 0.4×venue`，而两个输入都是**离散小词表**
# （tag 62 个 / venue 2 档非零）⇒ 实测 18698 篇只产生 **6 个 total 值**，
# 最大一块**并列 9334 篇（49.9%）**。脚本自己早就写明「要更细的排序，
# 得换连续量（本库当时没有）」。
#
# ## 现在有了
# 本库 67395 条向量、字符覆盖 99.9% ⇒ **块余弦就是那个连续量**。
#
# ## 为什么只当「并列内」的次级键，**不改 total**
# 1. `total` 的口径与语义已经写进 docstring、被既有判据钉住
#    （`tests/scripts/test_score_papers_ranking.py` 等 31 条），换口径
#    就要重写一批判据 —— 那是「为了让数字好看」而不是修缺陷。
# 2. tag/venue 是**离散证据**，余弦是**连续相似度**；直接相加等于
#    把「有没有证据」与「像不像」当成同一种量。
# 3. 余弦会随 `embed_model` 变；`total` 不会。混进 total 后，
#    换嵌入模型会静默改变分数含义。
#
# ⇒ 处置：保留 total 原样，**只在同分块内**用余弦定序，且**必须显示出来**
#   （本脚本第一条语义就是「得分必须自带凭什么」）。


def vector_scores_for(db_path: Path, paper_ids: Sequence[str], query: str,
                      embed_model: str = "bge-m3",
                      embed_url: Optional[str] = None) -> Dict[str, float]:
    """给一批论文算「与 query 的**最大块余弦**」，用作并列内的连续排序量。

    返回 `{paper_id: cosine}`。取论文**各块的最大值**而不是平均：
    平均会把「一个块极相关、其余不相关」的论文拉平，而检索场景里
    正是这种论文最有用。

    ⚠ 端点不可用时**抛异常**，绝不静默返回空 dict ——
      空 dict 会让调用方以为「这些论文余弦都是 0」，于是并列全部退回原序，
      而输出里看不出「连续量其实没生效」。这正是本脚本要治的那族。
    """
    from indexer.search import PaperRetriever           # 延迟：纯打分不需要它
    r = PaperRetriever(str(db_path), embed_model=embed_model, ollama_url=embed_url)
    qv = r._embed_query(query)
    if qv is None:
        raise RuntimeError(
            "拿不到查询向量（端点 %s）—— 不能用余弦做并列排序。"
            "请设 PAPER_EMBED_URL 指向可用的嵌入后端。" % r.ollama_url)

    ids = list(paper_ids)
    if not ids:
        return {}
    conn = _ro(db_path)
    try:
        conn.execute("PRAGMA query_only=ON")
        qs = ",".join("?" * len(ids))
        rows = conn.execute(
            "SELECT c.paper_id, e.vector, e.dim FROM embeddings e "
            "JOIN chunks c ON c.id = e.chunk_id WHERE c.paper_id IN (%s)" % qs,
            ids).fetchall()
    finally:
        conn.close()

    best: Dict[str, float] = {}
    try:
        import numpy as np
    except ImportError:                                   # 没有 numpy 也能跑
        for pid, blob, dim in rows:
            # ⚠ 原来写死 `struct.unpack("<%df" % dim, blob)` —— 只认 fp32。
            #   库若存成 fp16，这行会抛 "unpack requires a buffer of N bytes"
            #   （或更糟：拿到半截数）。⇒ 交给唯一编解码入口按长度判精度。
            v = _embed_codec.unpack(blob, dim)
            d = sum(a * b for a, b in zip(qv, v))
            n = (sum(x * x for x in qv) ** .5) * (sum(x * x for x in v) ** .5)
            cs = d / n if n else 0.0
            if cs > best.get(pid, -1.0):
                best[pid] = cs
        return best

    q = np.asarray(qv, dtype=np.float32)
    qn = float(np.linalg.norm(q)) or 1.0
    q /= qn
    for pid, blob, dim in rows:
        v = _embed_codec.unpack_np(blob, dim, np)     # fp32/fp16 都认，一律解成 fp32
        n = float(np.linalg.norm(v))
        if not n:
            continue
        cs = float(np.dot(q, v / n))          # q 已归一 ⇒ 这里的点积就是余弦
        if cs > best.get(pid, -1.0):
            best[pid] = cs
    return best


# ── 词表查询：让人用得上库里的标签 ────────────────────────────────


def library_vocabulary(db_path: Path) -> Dict[str, List[Tuple[str, int]]]:
    """库里实际存在的标签，按频次降序。`{"task": [...], "method": [...]}`。"""
    conn = _ro(db_path)
    task: Counter = Counter()
    method: Counter = Counter()
    try:
        conn.execute("PRAGMA query_only=ON")
        for (mj,) in conn.execute("SELECT meta_json FROM papers"):
            cats = _categories_of(mj)
            for t in (cats.get("task") or []):
                if t:
                    task[str(t)] += 1
            for t in (cats.get("method") or []):
                if t:
                    method[str(t)] += 1
    finally:
        conn.close()
    return {"task": task.most_common(), "method": method.most_common()}




def _categories_of(meta_json: Optional[str]) -> Dict[str, Any]:
    if not meta_json:
        return {}
    try:
        m = json.loads(meta_json)
    except (TypeError, ValueError):
        return {}
    if not isinstance(m, dict):
        return {}
    return _categories_dict(m)[0]


# ── 中文/别名 → 英文词根 ─────────────────────────────────────────
#
# ⚠⚠ 这张表**只做「词 → 英文词根」的展开**，不改变命中判定：
#    展开出来的词根仍走 `suggest_terms` 原有的双向子串匹配，
#    且返回值**只从真词表里取**。
#    ⇒ 所以它**在构造上就不可能凭空造词**
#    （判据「每条建议都真实存在于词表」由这个约束保证，不靠自觉）。
#
# 为什么需要（2026-10-07 实测）：词表是英文 snake_case，匹配是子串
# 双向命中 ⇒ 中文输入**必然匹配不上**：
#
#     suggest_terms(["大模型对齐"], vocab) → []   （库里有 llm_alignment）
#     suggest_terms(["检索增强"],   vocab) → []   （库里有 retrieval_augmented）
#     suggest_terms(["多模态"],     vocab) → []   （库里有 multimodal_fusion）
#
# ⇒ `suggest_terms` 存在的全部意义（"直接告诉他该用哪个词"），
#   在它唯一真正需要的场景 —— 中文科研用户描述自己的兴趣 —— 里没做成。
#
# ⚠ 键的纪律（违反就把「无关词不得瞎猜」那条判据变成废话）：
#   ① 只收**语义专属**的多字词，不收单字/通用词
#      （「模型」「学习」「图」一律不收，否则「量子拓扑色动力学」
#       里的「模型」也会命中）；
#   ② 词根必须**能真的在词表里命中**，否则这一行是纯噪声；
#   ③ 中文键只做「包含」判定，不做全等 —— 「多模态大模型」也该命中。
ZH_ROOTS: Dict[str, Tuple[str, ...]] = {
    # —— task ——
    "大模型": ("llm_foundation",), "大语言模型": ("llm_foundation",),
    "基座": ("llm_foundation",), "预训练": ("llm_foundation",),
    "推理": ("llm_reasoning",), "思维链": ("llm_reasoning",),
    "评测": ("llm_evaluation",), "评估": ("llm_evaluation",),
    "基准": ("llm_evaluation",),
    "扩散模型": ("diffusion",), "扩散": ("diffusion",),
    "对齐": ("alignment",), "价值对齐": ("value_alignment",),
    "图像识别": ("image_recognition",), "视觉识别": ("image_recognition",),
    "多模态": ("multimodal", "vision_language"),
    "视觉语言": ("vision_language",),
    "智能体": ("agents",), "代理": ("agents",),
    "强化学习": ("reinforcement",), "离线强化": ("offline_rl",),
    "模型压缩": ("model_compression", "token_compression",
                 "pruning_distillation"),
    "剪枝": ("pruning_distillation",), "蒸馏": ("pruning_distillation",),
    "专家混合": ("mixture_of_experts",),
    "目标检测": ("object_detection",),
    "公平": ("fairness",), "偏见": ("fairness",),
    "安全": ("ai_safety",),
    "高效推理": ("efficient_inference", "llm_inference_optimization"),
    "推理加速": ("llm_inference_optimization",),
    "量化": ("quantization",),
    "高斯泼溅": ("gaussian_splatting",),
    "指令微调": ("instruction_tuning",),
    "可解释性": ("interpretability",), "机制可解释": ("interpretability",),
    "语义分割": ("semantic_segmentation",),
    "幻觉": ("hallucination",), "事实性": ("hallucination",),
    "参数高效": ("parameter_efficient",), "lora": ("lora_peft",),
    "peft": ("lora_peft",),
    "隐私": ("privacy",), "安全隐私": ("privacy",),
    "音视频": ("audio_visual",),
    "语音": ("audio_processing", "speech_recognition", "text_to_speech",
             "speaker_diarization"),
    "图像生成": ("image_generation",),
    "流模型": ("flow_models",),
    "问答": ("question_answering",),
    "解析": ("parsing",),
    "视频生成": ("video_generation",),
    "三维": ("3d_scene_understanding", "nerf_3d", "point_cloud"),
    "场景理解": ("3d_scene_understanding",), "点云": ("point_cloud",),
    "图神经网络": ("graph_neural_networks",), "图生成": ("graph_generation",),
    "图文匹配": ("image_text_matching",),
    "位姿": ("pose_estimation",), "姿态估计": ("pose_estimation",),
    "人类反馈": ("rlhf",), "rlhf": ("rlhf",),
    "摘要": ("summarization",),
    "机器翻译": ("machine_translation",),
    "推荐系统": ("recommendation",),
    "命名实体": ("named_entity",),
    "自训练": ("self_training",),
    "对比学习": ("contrastive_learning",),
    "检索增强": ("retrieval",), "检索": ("retrieval",),
    "激活引导": ("activation_steering",),
    "课程学习": ("curriculum",),
    "提示微调": ("prompt_tuning",),
}


def expand_query_words(wanted: Sequence[str]) -> List[str]:
    """把中文/别名**展开**成可直接子串匹配的词根。

    返回「原词（小写）+ 命中的所有词根」，去重保序。展开是**纯增**的：
    英文词原样保留，原有子串匹配照旧生效（判据里有一条负控守着）。
    """
    out: List[str] = []
    for w in (wanted or []):
        lw = str(w).lower()
        if lw not in out:
            out.append(lw)
        for zh, roots in ZH_ROOTS.items():
            if zh in str(w):
                for r in roots:
                    if r not in out:
                        out.append(r)
    return out


def suggest_terms(wanted: Sequence[str], vocab: Dict[str, List[Tuple[str, int]]],
                  limit: int = 8) -> List[str]:
    """想找的词库里没有 ⇒ 给出**实际存在**的相近词。

    ⚠ 为什么必须有这个：标签是**封闭词表**（实测 46 个 task + 16 个
    method，全是 `llm_alignment` 这类 snake_case）。用自然语言兴趣词
    去打分，`tag_score` 对**每一篇**都是 0，于是 `total` 退化成
    `0.4 × venue` —— 排序看着像相关性排序，**实际上与相关性无关**。
    与其让用户盯着一个假排序猜，不如直接告诉他该用哪个词。

    匹配方式：子串双向命中（`alignment` ↔ `llm_alignment`），
    故意做得很粗 —— 它只用来**指路**，不用来算分。

    ⚠ 中文/别名先过 `expand_query_words()` 展开成英文词根，否则
      中文输入一条都命中不了（实测 3/3 全空）。
    """
    terms = [t for group in ("task", "method") for t, _ in vocab.get(group, [])]
    hits: List[str] = []
    for lw in expand_query_words(wanted):
        for t in terms:
            if t in hits:
                continue
            if lw in t.lower() or t.lower() in lw:
                hits.append(t)
    return hits[:limit]


def _tie_blocks(scored: Sequence[ScoreBreakdown]) -> List[Dict[str, object]]:
    """同分块列表（按名次顺序），每个含 total / size / at_rank。"""
    blocks: List[Dict[str, object]] = []
    if not scored:
        return blocks
    run_total, run_start = scored[0].total, 0
    for i in range(1, len(scored) + 1):   # 末位是收尾哨兵
        closed = i == len(scored)
        if closed or scored[i].total != run_total:
            blocks.append({"total": run_total, "size": i - run_start,
                           "at_rank": run_start + 1})
            if not closed:
                run_total, run_start = scored[i].total, i
    return blocks


def head_tie_block(results: Sequence[ScoreBreakdown],
                   shown: int = 0) -> Optional[Dict[str, object]]:
    """**用户正在看的那个**同分块 —— 头部块，不是最大的块。

    ⚠⚠ 为什么不是「最大的块」：真库实测 `--tags llm_foundation`，
       最大同分块在**第 2988 名**（9427 条，total=0.4），
       而用户盯着的前 3 名**全在第 1 名的块里**（2437 条 total=1.0）。
       只报最大块 ⇒ 提示写着「第 2988 名起……（本次打印 0 条）」，
       用户看完不知道自己眼前这三条算不算并列。
       ⇒ 报头部块；更大的块另附在 `largest` 里，一并说破。

    ⚠⚠ 必须从**全量** `results` 算，不能只从 top-N 算：
       top-8 全是 1.0，那不是「8 篇并列」，而是 2437 篇挤在同一格。
       只看 top-N 会**系统性低报并列规模**，而低报的恰恰是最该被看见的。

    返回 `{"total", "size", "at_rank", "in_shown", "largest": {...}|None}`；
    头部块不并列时返回 `None`。
    """
    scored = [r for r in results if r.total is not None]
    if len(scored) < 2:
        return None
    blocks = [b for b in _tie_blocks(scored) if b["size"] >= 2]
    if not blocks:
        return None
    head = dict(blocks[0])
    biggest = max(blocks, key=lambda b: b["size"])
    head["in_shown"] = max(0, min(head["size"], shown - (head["at_rank"] - 1)))
    head["largest"] = None if biggest is head else {
        "total": biggest["total"], "size": biggest["size"],
        "at_rank": biggest["at_rank"]}
    return head


def is_degenerate(results: Sequence[ScoreBreakdown]) -> bool:
    """排序是否已经与「相关性」无关。

    判据：请求了标签，且**没有任何一篇**拿到过 `tag_score > 0`。
    此时 `total = 0.4 × venue`，榜单由 venue 单独决定。
    """
    if not results:
        return True
    return not any((r.tag_score or 0.0) > 0 for r in results)


# ── CLI ───────────────────────────────────────────────────────────
#
# ⚠⚠ 2026-10-07 加。原来这个文件**只有 `score_db()`，没有 `main()`** ——
# `python3 scripts/papers/score_papers.py` 输出 **0 字节**（实测），
# 而 `tests/scripts/test_score_papers.py` 直接调函数，**全绿**。
# 判据证明的是「函数对」，没有任何一条证明「人拿得到结果」。
# 这就是本项目记过无数次的那个形状：判据全绿，产物没有。


def _resolve_embed_url(explicit: Optional[str]) -> str:
    """决定打分这一次用哪个嵌入后端：显式参数 > 环境变量 > 配置 > 空。

    ⚠ 抽成命名函数（而不是内联在 `main`）是为了**可测** ——
      `main` 要连库、要建检索器，而本仓库判据惯例是直接测辅助函数。
      这与 `scripts/papers/arxiv_pull.py::_propagate_embed_url` 同一个理由。

    ⚠⚠ 2026-10-09 补：原来 `--embed-url` 的默认值**直接读环境变量**，
      而脚本不在 `AppContext` / `server.lifespan` 那两条路上
      ⇒ `PAPER_EMBED_URL` 从没被落成 ⇒ `--tiebreak-vector` 打默认 11434。
      ⚠ 原默认值还写在 help 里（"默认取环境变量"）——
        而那个环境变量在**没有手动 export 的机器上根本不存在**。

    ⚠ 本项目**连续第四次**栽在同一个根因
      （「我验过的那条路有 ⇒ 我以为所有路都有」）：
      ① 配置桥只接一条入口 → ② 补 arXiv 没回头查 incremental
      → ③ 补 incremental 没查脚本 → ④ 脚本里漏了打分与回填。
    """
    if explicit:
        return explicit
    import os as _os
    env_url = _os.environ.get("PAPER_EMBED_URL", "") or ""
    if env_url:
        return env_url
    try:
        from app.backend.config import apply_embed_url_env
        return apply_embed_url_env() or ""
    except Exception:
        return ""


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        description="给论文库打相关性分（tag 匹配 + venue 证据强度）")
    ap.add_argument("--tags", nargs="+", default=None,
                    help="关注的标签，取自库里的词表（先跑 --list-tags 看有哪些）")
    ap.add_argument("--db", default="", help="目标库（默认 <data_root>/papers.db）")
    ap.add_argument("--top", type=int, default=20, help="打印前 N 条（默认 20）")
    ap.add_argument("--list-tags", action="store_true",
                    help="只列库里真实存在的标签，不打分")
    ap.add_argument("--json", action="store_true", help="输出机器可读结果")
    ap.add_argument("--tiebreak-vector", action="store_true",
                    help="并列块内用向量余弦（块最大）二次排序。"
                         "不改变 total 的口径，只定同分块的先后")
    ap.add_argument("--embed-url", default=None,
                    help="嵌入后端（优先级：--embed-url > 已有环境变量 > "
                         "配置里的 llm.embed_url）")
    ap.add_argument("--tiebreak-top", type=int, default=200,
                    help="只对前 N 条做余弦（默认 200）。"
                         "⚠ 这是**显示范围**，不是精度上限："
                         "超出 N 的同分块仍按原序")
    args = ap.parse_args(argv)

    # ⚠⚠ 2026-10-09：原来 `--embed-url` 的默认值**直接读环境变量**，
    #   而脚本不在 `AppContext` / `server.lifespan` 那两条路上
    #   ⇒ `PAPER_EMBED_URL` 从没被落成 ⇒ `--tiebreak-vector` 打默认 11434。
    #   ⚠ 原默认值还写在 help 里（"默认取环境变量"）——
    #     而那个环境变量在**没有手动 export 的机器上根本不存在**。
    #
    #   本项目**连续第四次**栽在同一个根因
    #   （「我验过的那条路有 ⇒ 我以为所有路都有」）：
    #   ① 配置桥只接一条入口 → ② 补 arXiv 没回头查 incremental
    #   → ③ 补 incremental 没查脚本 → ④ 脚本里漏了打分与回填。
    #
    #   ⇒ 回落到配置那一格（`setdefault` 语义：显式参数仍然优先）。
    args.embed_url = _resolve_embed_url(args.embed_url)

    # ⚠ `--tags` 不能用 argparse 的 `required=True`：那会让
    #   `--list-tags` **单独跑都起不来**，而它的全部用途就是
    #   「让人先看清词表、再决定打什么分」—— 那时还没有标签。
    #   （我自己第一版就踩了：文档里写着「先跑 --list-tags」，
    #   实测 `score_papers.py --list-tags` 直接报 required 错误。）
    if not args.list_tags and not args.tags:
        ap.error("需要 --tags（或用 --list-tags 先看词表）")

    db_path = Path(args.db) if args.db else data_root() / "papers.db"
    if not db_path.exists():
        print("❌ 库不存在：%s" % db_path)
        return 2

    vocab = library_vocabulary(db_path)

    if args.list_tags:
        for group in ("task", "method"):
            terms = vocab.get(group) or []
            print("== %s（%d 个）==" % (group, len(terms)))
            for t, n in terms:
                print("  %-40s %d" % (t, n))
        return 0

    # ⚠ 全量扫一次就好：`score_db` 要遍历全部 18142 行。
    #   我第一版为拿 `total_papers` 又调了一遍 —— 同一件事做两次。
    all_results = score_db(db_path, args.tags)
    results = all_results[:args.top] if args.top else all_results
    degenerate = is_degenerate(all_results)
    hits = suggest_terms(args.tags, vocab)

    # ── 并列内的向量二次排序（显式开关；不改 total 口径）────────────
    vecs: Dict[str, float] = {}
    vec_err = ""          # ⚠ 只装**错误**。第一版让它兼装「成功说明」，
    vec_ok = False        #   而并列警告的判据是 `not vec_note` ⇒ 成功时非空
                          #   ⇒ 永远走 else 分支，文案与实际相反。
    #: ⚠ 真正**算到余弦**的篇数。渲染层必须拿它说清「排到第几名为止」——
    #:   只说「已按余弦排序」而不说范围，等于把 200 条的成绩说成 2437 篇的。
    vec_covered = 0
    if args.tiebreak_vector:
        scope = all_results[:max(args.tiebreak_top, args.top or 0)]
        try:
            vecs = vector_scores_for(db_path, [r.paper_id for r in scope],
                                     " ".join(args.tags), embed_url=args.embed_url or None)
        except Exception as e:                            # noqa: BLE001
            # ⚠⚠ 拿不到就**说破**，不静默退回原序 ——
            #   静默退回时输出与不开开关**一模一样**，用户无从判断
            #   「连续量生效了」还是「它根本没跑」。
            vec_err = "向量二次排序**未生效**：%s" % e
            print(vec_err)
        else:
            # ⚠⚠ **不要用 `reverse=True`**（2026-10-08 判据实测揪出）：
            #   单个 reverse 会**同时反转所有键分量**。原写法把
            #   `-cos` 配 `reverse=True` ⇒ 实际按 `+cos` **升序**排 ——
            #   并列块内余弦**最小**的排最前，而输出照旧宣称
            #   「已按块最大余弦排序」。**文案与实际相反**。
            #   ⇒ 改成**全升序**：所有「要大的在前」的分量自己取负。
            #
            # ⚠ **稳定排序**：三个键都相同时必须退回原序，
            #   否则同分论文的名次会随运行跳动。
            results = sorted(results, key=lambda r: (
                0 if r.total is not None else 1,          # 有 total 的在前
                -(r.total or 0.0),                       # total 大的在前
                -vecs.get(r.paper_id, 0.0)))              # 余弦大的在前
            仍并列 = sum(1 for i in range(len(results) - 1)
                         if results[i].total == results[i + 1].total
                         and abs(vecs.get(results[i].paper_id, 0.0)
                                 - vecs.get(results[i + 1].paper_id, 0.0)) < 1e-6)
            vec_ok = True
            vec_err = ""      # 成功时**清空**：错误文案与「生效说明」不能共用一个变量
            # ⚠ 只统计**真的拿到余弦**的：库里没向量的论文不在 `vecs` 里，
            #   它们被当 0.0 参与排序，却没有被余弦「排过」。
            vec_covered = len(vecs)
            # ⚠⚠ 2026-10-15 修：**必须走 stderr，不能走 stdout。**
            #   下面 `args.json` 分支也用 `print(json.dumps(...))` 写 stdout，
            #   而 `--json` 的用途就是**给机器解析** ⇒ 状态行混进 stdout
            #   ⇒ `json.loads(读整个文件)` 在 char 0 就炸：
            #     `JSONDecodeError: Expecting value: line 1 column 1 (char 0)`
            #   ⚗ 实测：`--json` 单独用没事（这条不打印），
            #     `--json --tiebreak-vector` 组合 100% 产出**非法 JSON**。
            #   ⚠ 而它恰好是**最该被机器读**的组合
            #   （tie-break 信息只在 JSON 里给，文本模式那行只是提示）
            #   ⇒ 静默失效、没有任何报错，直到下游解析时才炸。
            #   ⇒ 状态行属「给人看的」⇒ 归 stderr；终端照样看得见。
            print("同分块内已按块最大余弦排序（算到余弦 %d 条；其中 %d 处余弦也相同、仍并列）"
                  % (vec_covered, 仍并列), file=sys.stderr)
    tie = head_tie_block(all_results, shown=len(results))
    # ⚠ 并列块**实际排到**第几名为止。`vec_covered` 是真的拿到余弦的篇数，
    #   库里没向量的论文不在其中 —— 它们被当 0.0 参与排序，却没被余弦排过。
    tie_end = (tie["at_rank"] - 1 + tie["size"]) if tie else 0
    tie_fully_covered = bool(tie) and vec_ok and tie_end <= vec_covered

    if args.json:
        print(json.dumps({
            "tags": list(args.tags),
            "degenerate": degenerate,
            "degenerate_reason": (
                "没有任何一篇匹配到请求的标签；榜单由 venue 单独决定，"
                "**不是相关性排序**" if degenerate else ""),
            "tie": tie,
            # ⚠⚠ 「块内无相关性差异」只在**没排过**或**没排全**时成立。
            #   排全了还说这句，等于把「有余弦可用」说成「没救了」。
            "tie_reason": (
                ("第 %d 名起有 %d 篇并列 %.4g 分，%s"
                 "（`total = 0.6×tag + 0.4×venue`，两档都到顶就会撞成一片）%s"
                 % (tie["at_rank"], tie["size"], tie["total"],
                    ("**块内 total 无差异，但先后已按块最大余弦定过**"
                     if tie_fully_covered else
                     "**块内无相关性差异**"
                     + ("；⚠ 只有前 %d 条算过余弦，第 %d~%d 名仍是原序"
                        % (vec_covered, vec_covered + 1, tie_end)
                        if vec_ok else "")),
                    ("；另有更大的并列块：第 %d 名起 %d 篇并列 %.4g 分"
                     % (tie["largest"]["at_rank"], tie["largest"]["size"],
                        tie["largest"]["total"])) if tie.get("largest") else ""))
                if tie else ""),
            "suggestions": hits,
            "tiebreak_vector": vec_ok,
            # ⚠ 光有 `tiebreak_vector: true` 不足以判断「排到哪」——
            #   消费方必须同时看这个数，否则会把 200 条的成绩当成全块。
            "tiebreak_covered": vec_covered,
            "tiebreak_note": vec_err,
            "total_papers": len(all_results),
            "results": [dict(r.to_dict(), vector_cos=vecs.get(r.paper_id))
                        for r in results],
        }, ensure_ascii=False, indent=2))
        return 1 if degenerate else 0

    print("库：%s" % db_path)
    print("关注标签：%s" % "、".join(args.tags))
    print("")

    if degenerate:
        print("=" * 68)
        print("⚠️  这份榜单**不是相关性排序**。")
        print("    库里没有任何一篇匹配到你指定的标签，所以")
        print("    total = 0.6×0 + 0.4×venue —— 实际由 venue 单独决定。")
        print("    标签是**封闭词表**（task %d 个 / method %d 个），"
              % (len(vocab.get("task") or []), len(vocab.get("method") or [])))
        print("    用自然语言词直接匹配是匹配不上的。")
        if hits:
            print("    库里实际存在的相近词，可改用：%s" % "、".join(hits))
        else:
            print("    先跑 `--list-tags` 看完整词表。")
        print("=" * 68)
        print("")

    if tie:
        print("=" * 68)
        print("⚠️  **第 %d 名起有 %d 篇并列 %.4g 分**（本次打印 %d 条）。"
              % (tie["at_rank"], tie["size"], tie["total"], tie["in_shown"]))
        # ⚠⚠ 这两句不能一起出现（2026-10-08 实测读到过）：
        #   「编号不表示优劣顺序…块内没有任何相关性差异」
        #   与「编号顺序已按块最大余弦定过」**自相矛盾**，
        #   而后者比事实说得更强 —— 那个并列块有 2437 篇，
        #   `--tiebreak-top` 默认只算前 **200** 条的余弦。
        #   ⚠ 而「前 200 条」这句披露被放在整个输出的**最顶上**
        #   （在「库：/关注标签：」之前），滚走之后就没人看见了。
        #   ⇒ 覆盖范围必须在**并列块旁边**再说一遍。
        if vec_ok:
            print("    编号 1..N 的 **total 完全相同**（块内 `tag_score` 全相同），")
            print("    但**先后**已由块最大余弦定过 —— 下面说清排到了第几名为止。")
        else:
            print("    编号 1..N **不表示优劣顺序** —— 块内 `tag_score` 全相同，")
            print("    块内没有任何相关性差异。")
        print("    原因：`total = 0.6×tag + 0.4×venue`，两个输入都是")
        print("    离散小词表（tag %d 个 / venue 2 档非零），到顶就撞成一片。"
              % (len(vocab.get("task") or []) + len(vocab.get("method") or [])))
        if tie.get("largest"):
            lg = tie["largest"]
            print("    另有更大的并列块：第 %d 名起 %d 篇并列 %.4g 分。"
                  % (lg["at_rank"], lg["size"], lg["total"]))
        if vec_ok:
            tie_end = tie["at_rank"] - 1 + tie["size"]
            if tie_end <= vec_covered:
                print("    → 这个并列块的 %d 篇**全部**算过余弦并定过序（见每条 cos 列）。"
                      % tie["size"])
            else:
                print("    → ⚠ **只有前 %d 条算过余弦并定过序**（见每条 cos 列）。"
                      % vec_covered)
                print("      第 %d~%d 名**仍是原序，余弦没算** —— 那 %d 篇里谁在前，"
                      % (vec_covered + 1, tie_end, tie_end - vec_covered))
                print("      取决于**入库顺序，不是相关性**。")
                print("      要全排，加 `--tiebreak-top %d`（代价：余弦查询变多）。"
                      % tie_end)
            print("      余弦也相同处仍并列，那是真的没有可分的差异。")
        else:
            print("    要更细的排序，得换**连续量**（`total` 本身给不了）。")
            # ⚠ 已经传了开关就别再提示「加这个开关」——那句话此时是废话，
            #   而且会让人以为开关没生效（第一版就踩过：文案与实际相反）。
            if not args.tiebreak_vector:
                print("    ⇒ 加 `--tiebreak-vector`：用块最大余弦在同分块内二次排序")
                print("      （需 PAPER_EMBED_URL 指向可用的嵌入后端）。")
            else:
                print("    ⇒ 你已经传了 `--tiebreak-vector`，但它没生效，见上方错误。")
        print("=" * 68)
        print("")

    if vec_err and not tie:
        print(vec_err)
        print("")

    if not degenerate and not hits and args.tags:
        print("💡 提示：这 %d 个词在封闭词表里一个都没命中。"
              % len(args.tags))
        print("    库里实际存在的词：跑 `--list-tags`（task %d / method %d）。"
              % (len(vocab.get("task") or []), len(vocab.get("method") or [])))
        print("")

    for i, r in enumerate(results, 1):
        print("%2d. %-42s total=%s  tag=%s venue=%s%s%s"
              % (i, r.paper_id[:42],
                 r.total if r.total is not None else "—",
                 r.tag_score if r.tag_score is not None else "—",
                 r.venue_level or "—",
                 ("  cos=%.4f" % vecs[r.paper_id]) if r.paper_id in vecs else "",
                 "  [DPR]" if r.dpr_backed else ""))
        if r.matched_tags:
            print("     命中标签：%s" % "、".join(r.matched_tags))
        for reason in r.reasons:
            print("     · %s" % reason)

    return 1 if degenerate else 0


if __name__ == "__main__":
    import sys as _sys
    _sys.exit(main())