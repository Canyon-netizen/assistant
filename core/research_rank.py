"""core.research_rank —— 「研究相关名次」的**唯一实现**。

## 为什么放在 `core/`（2026-10-19）

⚖ 这个模块的公式要**同时**被两个地方用：
⚖ ① `scripts/papers/score_papers.py`（CLI 打分榜）；
⚖ ② `app/backend/library.py`（论文库列表新增的「研究相关名次」排序档）。

⚠⚠ **抄一份必然漂移** —— 本项目记过不止一次「同一个概念散在两处、
每处都要修一遍」的真实事故（向量 blob 的编解码就是为此才被搬进
`core/embed_codec.py`）。
⚗⇒ 定义只留在这里，两边都 import。

## 口径（2026-10-19 用户拍板「A 相关优先」）

    total = 0.6 × 标签匹配度 + 0.25 × venue 证据强度 + 0.15 × 证据档

⚖ **venue 不是门槛**（它只是辅轴）—— 旧口径「venue 权重 > 0 才给分」
的代价实测是 **660 篇标签命中了却拿不到名次**。
⚖ **相关性仍是门槛**：没有标签 ⇒ `total=None`
（「缺信号 ≠ 0 分」不许破）。
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

OFFICIAL_MARKERS = (
    "pmlr_official",
    "acl_anthology_official",
    "cvf_open_access",
    "官方 proceedings",
    "官方索引",
)

# venue 权重：按**证据强度**，不按 level 布尔。
# ⚠ 0.0 表示「该档不进合成」，而不是「该档得 0 分」。
VENUE_WEIGHT = {
    "official": 1.00,       # 官方 proceedings / CVF 索引里真有
    "self_reported": 0.30,  # arXiv comment，作者自述（撤稿也留着）
    "unknown": 0.0,         # 未知 ⇒ 不参与，不惩罚
    "none": 0.0,
}

#: 证据档这一轴的权重（2026-10-19 加，见「A 相关优先」口径）。
#:
#: ⚖ 为什么它是**第三轴**而不是主轴：产品承诺是「能直接读下去、能直接引用」，
#: ⚖ 所以「读过正文」必须能体现在名次上；
#: ⚖ 但它**不该压过相关性** ⇒ 0.15。
#:
#: ⚖ 为什么 `abstract` 不是 0：「只有摘要」**不等于**「没读过」——
#: ⚖ 实测真库 2,997 篇落在这一档（15.9%），把它们当成 0 等于说「这批是残骸」。
#:
#: ⚠ `unknown` 是 **0**（不是「没信号」而是「**不知道**」）：
#: ⚠ 抓取路径没记块来源 ⇒ 不能承诺「能读」⇒ 权重 0；
#: ⚠ 但⛔ **不许**因此说它「没读过正文」（理由里分开说）。
BASIS_WEIGHT = {
    "fulltext": 1.00,       # 读过正文
    "abstract": 0.35,       # 只有标题+摘要，块由摘要切出
    "metadata": 0.0,        # 连摘要块都没有
    "unknown": 0.0,         # ⚠ 抓取路径没记块来源 ⇒ 不知道
}

#: `total` 的三个权重（**加起来 = 1.0**）。
#:
#: ⚖⚠ 2026-10-19 改过一次（用户拍板「A 相关优先」）：
#: ⚖ 旧口径是 `0.6×标签 + 0.4×venue`，且**要求两档都有信号**才给 `total`。
#: ⚖ ⇒ 实测 660 篇「标签命中了却因 venue 未知而拿不到名次」。
#: ⚖ ⇒ 新口径：venue **不再当门槛**，降为 0.25 的辅轴；证据档进 0.15。
#: ⚖ ⚠ **相关性仍是门槛**：没有标签 ⇒ `total=None`（「缺信号 ≠ 0 分」不许破）。
#:
#: ⚖⚠ 2026-10-21 补：没有标签时**不是**就此无名次 ⇒ 走**文本提及**信号
#:   （`mention_labels`）—— 但它是**弱信号**，按 `MENTION_DISCOUNT` 折算，
#:   并且在理由里**明说**「这篇没有人工标签」（见 `score_paper`）。
W_TAG = 0.60
W_VENUE = 0.25
W_BASIS = 0.15

#: **正文档**这一维的阈值（**块数 ≥ 它 ⇒ 算读过正文**）。
#:
#: ⚖ 阈值是量出来的：真库块数分布是**双峰**，谷底在 4~19 块之间
#: （4~19 块只有 24 篇），而 1~3 块共 2,999 篇、≥20 块共 15,939 篇。
#: ⇒ 改它必须**重新量**（口径见 `app/backend/library.py::_summary` 的 `body_grade`）。
#:
#: ⚖⚠ **2026-10-23 重测**（`scripts/probes/probe_body_coverage.py` · 真库 · 1,188,047 块）：
#:   1~3 块 **1,387** 篇 · 4~19 块 **60** 篇 · ≥20 块 **17,515** 篇
#:   ⇒ ⇒ **谷底仍然极清晰**（60 / 18,962 = 0.3%）⇒ ⇒ **阈值 4 不变**
#:   ⇒ ⚠⚠ **这几个数会随正文回填漂**（回填把「只有摘要」变成「读了正文」）
#:   ⇒ ⇒ **改阈值之前重跑那个探针**，⛔ 别抄这一行的数。
#:
#: ⚖⚖ **为什么搬到这里**（2026-10-21）：名次那一轴换成「正文档」之后，
#:   「按块数现算档位」这件事有**两个**调用方（卡片的 `body_grade` 与
#:   名次那一轴）⇒ 阈值与档位判定必须**只有一份**
#:   （抄一份必然漂 —— 本项目记过不止一次「同一个概念散在两处」的事故）。
BODY_FULLTEXT_MIN_CHUNKS = 4

#: 「**正文档**」这一维的三个取值（`none` / `abstract_only` / `body`）。
#: ⚖ 与前端同一套词（`body_grade` 字段 / URL 参数 / facet 维度名）。
BODY_GRADES = ("body", "abstract_only", "none")

#: 名次那一轴的**两种口径** ⇒ 理由句里要说得清是哪一轴。
#:
#: ⚖ **证据档**（`evidence`）= 入库那一刻记下的抽取来源（`meta_json.chunk_basis`）。
#: ⚖ **正文档**（`body`）    = **按块数现算**的「库里现在有没有正文」。
#: ⚖⚠ 2026-10-21 用户拍板：名次那一轴**换成正文档**
#:   （⇒ 与卡片徽章永远同源，不再出现「徽章说只有摘要、名次说读过正文」）。
BASIS_AXIS_LABEL = {"evidence": "证据档", "body": "正文档"}

#: ⚖⚖⚖ **当前生效的那一轴**（2026-10-21 用户拍板 ⇒ `"body"`）——**唯一一份**。
#:
#: ⚖⚠⚖ **为什么必须有这一个常量**（2026-10-21 实测出来的真事故）：
#:   名次那一轴**换过**（证据档 → 正文档）⇒ 而**同一个事实散在三处**：
#:     ① `app/backend/library.py` 里两处 `basis_axis="body"`（字面量）
#:     ② `app/frontend/js/papers.js` 的口径行里字面量「0.15×**证据档**」
#:     ③ `core/research_rank.py::BASIS_AXIS_LABEL`（标签表）
#:   ⇒ ⇒ 换轴时**只改了 ① 和 ③，忘了 ②** ⇒ ⇒ 界面说的名字与算的轴
#:   **不是一回事**（判据 `papers_rank_honesty.test.mjs` 6 条红当场抓住）。
#:
#: ⚖ 纪律：**换轴 = 改这一个常量**（+ 在账本里记下拍板与影响面）
#: ⇒ 前端**不许**再硬写轴的名字（由后端下发，见 `_research_summary`）。
BASIS_AXIS = "body"

#: **文本提及**信号的折算系数（2026-10-21 真库实测，zju-53，18,962 篇）。
#:
#: ⚖⚖ 提到「没标签的论文也要有名次」，先量的是**这个信号准不准**：
#: ⚖ 拿 **7,506 篇只打非关注标签的论文**当**干净负集**
#:   （`diffusion_models` / `image_recognition` / `object_detection` …）
#:   ⇒ 「标题或摘要里出现关注方向的检索式词」在负集上的触发率 = **假阳性率**。
#:
#: ⚖ 折算系数 = **严格精确率**（真检 / (真检 + 负集假触发)）⇒
#: ⚖ 「提及」只值这么多「标签」—— **弱信号不许冒充强信号**。
#:
#: ⚖⚖ 真库实测（zju-53，18,962 篇，2026-10-21，`.runtime/probe_tier_precision.py`）：
#: ⚖   A 层（标题/摘要里检索式词共现）：假阳性率 **6.83%** · 严格精确率
#: ⚖   **82.65%** ⇒ 折算取 **0.83**（向下取整，更保守）。
#: ⚖   对照：B 层（正文里连续出现）严格精确率 **53.69%**、
#: ⚖        C 层（正文里共现）**59.84%** ⇒ ≈抛硬币 ⇒ **不采用**
#: ⚖        （仓库自己的规矩：「宁可少，不要用『量大』当『相关』」）。
#: ⚖⚠ 这个数是**实测来的**，改它必须重跑 `.runtime/probe_tier_precision.py`。
MENTION_DISCOUNT = 0.83


def body_grade_of(n_chunks: int) -> str:
    """按**块数现算**「正文档」这一维 —— `none` / `abstract_only` / `body`。

    ⚖⚖ 这是**唯一一份**档位判定（卡片徽章与名次那一轴共用）。
    ⚖ 阈值 `BODY_FULLTEXT_MIN_CHUNKS` 是量出来的（见上面常量的注释）。
    """
    n = int(n_chunks or 0)
    if n <= 0:
        return "none"
    if n < BODY_FULLTEXT_MIN_CHUNKS:
        return "abstract_only"
    return "body"


@dataclass
class ScoreBreakdown:
    """一份打分及其**依据**。

    ⚠ `basis` 与 `evidence` 不是装饰 —— 没有它们，
    「0.82 分」和「0.12 分」在界面上是无法区分「有依据」与「没依据」的。
    """

    paper_id: str
    basis: str                       # "fulltext" | "abstract" | "metadata" | "unknown"
    tag_score: Optional[float]       # 标签匹配度 0-1；无标签时为 None
    matched_tags: List[str] = field(default_factory=list)
    venue_level: Optional[str] = None      # official / self_reported / unknown
    venue_weight: float = 0.0
    basis_weight: float = 0.0              # ⚠ 证据档这一轴的权重（2026-10-19 加）
    dpr_backed: bool = False              # ⚠ 仅标记，不进 total
    total: Optional[float] = None         # ⚠ 只有相关性有信号时才有值
    reasons: List[str] = field(default_factory=list)
    # ⚖⚖ 2026-10-21 加：**相关性信号是哪来的**。
    #: ⚖ `label`   = 人工标签命中（强信号）
    #: ⚖ `mention` = **文本提及**（弱信号，按 `MENTION_DISCOUNT` 折算）
    #: ⚖ `none`    = 没有相关性信号（⇒ `total=None`，无名次）
    #: ⚖⚠ 界面必须**照实说**是哪种 —— 把「提及」说成「标签」就是撒谎。
    tag_source: str = "none"
    mention_labels: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, object]:
        return {
            "paper_id": self.paper_id, "basis": self.basis,
            "tag_score": self.tag_score, "matched_tags": self.matched_tags,
            "venue_level": self.venue_level, "venue_weight": self.venue_weight,
            "basis_weight": self.basis_weight,
            "dpr_backed": self.dpr_backed, "total": self.total,
            "reasons": self.reasons,
            "tag_source": self.tag_source,
            "mention_labels": list(self.mention_labels),
        }


# ── venue 证据分档 ────────────────────────────────────────────────

def venue_evidence_level(venue_status: Optional[Dict]) -> str:
    """accepted 的证据强度。缺证据**不解析成默认值**。

    ## ⚠⚠ 权威判定优先（2026-10-19 真库实测修掉的真 bug）

    `db/venue_status.py::classify` 是**生产方**，它把结论落在
    `venue_status.level` / `venue_status.pending` 上。
    ⛔ **本函数原来根本不读这两个字段** —— 它从 `evidence` 残片里
    找官方标记**重新推断**档位 ⇒ 于是生产方明说「这是 pending，
    不算 venue 信号」，消费方看到一句残片就说「有弱信号」。

    ⚖ 真库实测（18,131 篇有 `venue_status`）：
    ⚠ **25 篇**（`level=unknown` + `pending=True`，
    占有 `venue_status` 的 **0.14%**）被误判成 `self_reported`
    ⇒ 拿到 venue 权重 0.30 ⇒ 界面上是一个**假分数**
    加一句**假理由**（「venue 依据是作者自述，已降权」），
    而诚实的答案是「**还没中，没有 venue 信号**」。

    ⚗⇒ **凡有权威判定的字段，消费方就不该重推** ——
    重推不是「兜底」，是**开一条不受测的旁路**。

    ## ⚠ `level` 缺席时**必须回退**（实测踩到的，不是设想的）

    `tests/scripts/test_score_papers_ranking.py:84` 与
    `tests/scripts/test_score_papers_vector_tiebreak.py:63` 的夹具写的是
    `{"evidence": evidence}` —— **完全没有 `level` 字段**
    ⇒ 一律当 unknown 会把这两条既有判据打红
    ⇒ **权威不在场时，按 `evidence` 推断（现状）**。

    ⚖ 修法的**影响面精确**：真库 625 篇 `level=unknown` 且
    `pending=False` 的，`evidence` 本来就是空 ⇒ 本来就判 unknown
    ⇒ **只有那 25 篇 pending 的口径变了**。
    """
    if not venue_status:
        return "none"
    # ⚠ 权威判定：`level` 归一化（真库实测只有 accepted/unknown/mentioned，
    #   但**不猜**将来不会有别的写法 ⇒ 未知取值走下面的 evidence 回退）。
    level = str(venue_status.get("level") or "").strip().lower()
    pending = bool(venue_status.get("pending"))
    if pending or level == "unknown":
        # 「还在审稿中」不是弱信号，是**没有信号**。
        return "unknown"
    ev = (venue_status.get("evidence") or "").lower()
    if any(m.lower() in ev for m in OFFICIAL_MARKERS):
        return "official"
    if ev.strip():
        return "self_reported"
    return "unknown"


# ── 标签匹配度 ────────────────────────────────────────────────────

def tag_match(tags: Sequence[str], wanted: Sequence[str],
               weights: Optional[Dict[str, float]] = None) -> tuple:
    """标签匹配度 0-1。

    返回 `(score, matched, note)`。

    ⚠ **无标签时返回 None 而不是 0**：
    0 分意味着「测过了，不匹配」；None 意味着「没测过」。
    两者混起来就是本项目反复治的那族——缺失被渲染成默认值。
    """
    have = [t for t in (tags or []) if t]
    if not have:
        return None, [], "无标签，未测"
    want = [w for w in (wanted or []) if w]
    if not want:
        return None, [], "没有指定关注方向，未评分"
    w = weights or {}
    matched = [t for t in want if t in have]
    # 权重和以「关注的标签数」为分母，而不是全库标签总数 ——
    # 否则分母会随库增长而变大，得分被越拉越低。
    denom = sum(w.get(t, 1.0) for t in want) or 1.0
    got = sum(w.get(t, 1.0) for t in matched)
    return min(1.0, got / denom), matched, ""


# ── 单篇打分 ──────────────────────────────────────────────────────

def score_paper(meta_json: Optional[str], has_fulltext: bool,
                wanted_tags: Sequence[str],
                tag_weights: Optional[Dict[str, float]] = None,
                paper_id: str = "",
                chunk_basis: Optional[str] = None,
                basis_axis: str = "evidence",
                mention_labels: Optional[Sequence[str]] = None,
                mention_discount: float = MENTION_DISCOUNT) -> ScoreBreakdown:
    """`chunk_basis` 是调用方算好的那一档（fulltext/abstract/metadata/unknown），
    **生产路径必须传** —— 它优先于 `has_fulltext`。

    ⚠ `has_fulltext` 保留下来只为兼容既有调用方（既有判据直接传 bool）。
      它单独用时等价于「两档」，会把 `abstract` 和 `fulltext` 混成一档 ——
      而那正是摘要块回填之后真库 95.3% 论文的处境。

    ## ⚖ `basis_axis`（2026-10-21 加）：**那一轴是哪一个**

    ⚖ `evidence`（默认）= **证据档**（`meta_json.chunk_basis`，入库那一刻记的）
    ⚖ `body`             = **正文档**（按块数现算 ⇒ 与卡片徽章同源）
    ⚖⚠ 理由句里**必须说清是哪一轴** —— 否则同一句「读过正文」
       在两条轴上意思不同，读者无从判断。

    ## ⚖ `mention_labels`（2026-10-21 加）：**文本提及**信号

    ⚖⚖ 没有人工标签的论文（真库 3,650 篇 / 19.3%）本来 `total=None`
    ⇒ 没有任何名次（老规矩：「缺信号 ≠ 0 分」）。
    ⚖ 引入**文本提及**（标题/摘要里出现了关注方向的检索式词）后，
    ⚖ 它们也能进排名 —— 但这是**弱信号**：
    ⚖   ① 按 `mention_discount` 折算（默认 `MENTION_DISCOUNT`）；
    ⚖   ② `tag_source` 标成 `"mention"`（⛔ 不许冒充 `"label"`）；
    ⚖   ③ 理由里**明说**「这篇没有人工标签」。
    ⚖⚠ 折算系数是**实测**出来的（负集上的假阳性率）⇒ 改它必须重测。
    """
    m = json.loads(meta_json) if meta_json else {}
    # ⚠ 走归一化入口，**不要**再直接 `m.get("categories") or {}`：
    #   真库有 591 篇的 categories 是数组，直接 .get() 会崩（见 _categories_dict）
    cat, cat_note = _categories_dict(m)

    # tags：task 与 method 合起来算（两轴正交，不该二选一）
    tags: List[str] = []
    for key in ("task", "method"):
        v = cat.get(key)
        if isinstance(v, list):
            tags.extend(str(x) for x in v)
        elif v:
            tags.append(str(v))

    tag_score, matched, note = tag_match(tags, wanted_tags, tag_weights)

    # ── 文本提及信号（只在**没有标签信号**时接管） ──────────────────
    提及 = [str(x) for x in (mention_labels or []) if str(x)]
    # ⚖⚠ 三态：标签信号 / 提及信号 / **没有信号**
    #   ⚖ `label`   = 有 task/method 标签（命中了或一条没中，**都算测过了**）
    #   ⚖ `mention` = 没标签，但文本里提到了关注方向（弱信号）
    #   ⚖ `none`    = **什么都没测到** ⇒ `total=None` ⇒ 没有名次
    tag_source = "label" if tag_score is not None else "none"
    if tag_score is None and 提及:
        # ⚖⚖ **同一把尺子**：分母与标签那一轴**完全相同**
        #   （关注的标签数 ⇒ 关注集多大要跟着名次一起给，界面才写得清）
        denom = sum((tag_weights or {}).get(t, 1.0)
                    for t in (wanted_tags or [])) or 1.0
        tag_score = round(min(1.0, len(提及) * mention_discount / denom), 4)
        matched = list(提及)
        note = ""
        tag_source = "mention"

    vlevel = venue_evidence_level(m.get("venue_status"))
    vweight = VENUE_WEIGHT.get(vlevel, 0.0)

    raw_score = m.get("score")
    dpr = raw_score is not None

    # ⚠ `basis` 是四档，不是两档：`abstract`（读过摘要、没读正文）必须
    #   独立成档 —— 真库 95.3% 的论文落在这里，混进 `fulltext` 就是谎称。
    basis = chunk_basis or ("fulltext" if has_fulltext else "metadata")
    bweight = BASIS_WEIGHT.get(basis, 0.0)
    轴名 = BASIS_AXIS_LABEL.get(basis_axis, basis_axis)
    r = ScoreBreakdown(
        paper_id=paper_id,
        basis=basis,
        tag_score=tag_score, matched_tags=matched,
        venue_level=vlevel, venue_weight=vweight,
        basis_weight=bweight,
        dpr_backed=dpr,
        tag_source=tag_source,
        mention_labels=list(提及),
    )

    if note:
        r.reasons.append(note)
    if cat_note:
        r.reasons.append(cat_note)
    # ⚠⚠ 2026-10-19 加：界面要「逐项显示名次来源」⇒ **标签这一项也得说话**。
    #   原来 `tag_match` 只在「有标签但没指定关注方向」时给 note，
    #   正常命中时**一句都不说** ⇒ 界面上「为什么是这个名次」就少了一半。
    if tag_score is not None and matched:
        if tag_source == "mention":
            # ⚠⚠ 2026-10-21：**提及**不是**标签** ⇒ 理由句不许混为一谈。
            #   「标签命中 1/13」会被读成「打标器认为它属于这个方向」
            #   ⇒ 而真相是「它的标题/摘要里出现了这个方向的检索式词」。
            r.reasons.append(
                "按**文本提及**排（这篇**没有人工标签**）：标题/摘要里出现了 "
                "%d/%d 个关注方向的检索式词：%s（按 %.0f%% 折算）"
                % (len(matched), len(wanted_tags), "、".join(matched),
                   mention_discount * 100))
        else:
            r.reasons.append("标签命中 %d/%d：%s"
                             % (len(matched), len(wanted_tags),
                                "、".join(matched)))
    elif tag_score == 0.0:
        r.reasons.append("标签一条没中（测过了，不匹配）")
    if vlevel == "official":
        r.reasons.append("venue 有官方收录证据（权重 1.00）")
    elif vlevel == "self_reported":
        r.reasons.append("venue 依据是作者自述（arXiv comment），已降权")
    if vlevel == "unknown":
        # ⚠⚠ 「还在审稿中」与「查不到」是**两件不同的事**，
        #   理由必须分开说（2026-10-19 真库 25 篇）：
        #   前者是有明确状态（pending），后者是**没有状态**。
        #   ⚖ 混成一句「venue 未知」⇒ 用户以为这 25 篇是「没查过」，
        #   而真相是「查过了，作者自己说还没中」⇒ 处方完全不同。
        _vs = m.get("venue_status") or {}
        if bool(_vs.get("pending")):
            r.reasons.append("venue 还在审稿中（pending）⇒ 没有 venue 信号，"
                             "不参与加权")
        else:
            r.reasons.append("venue 未知，不参与加权")
    if basis == "fulltext":
        # ⚠⚠ 2026-10-19 加：证据档这一轴现在**进分数**了 ⇒ 它必须说话。
        #   原来 `fulltext` 这一档**一句理由都没有** ⇒ 界面上看不出
        #   「这篇能直接读正文」是名次的一部分。
        r.reasons.append("读过正文（%s fulltext，权重 %.2f）" % (轴名, bweight))
    elif basis == "abstract":
        r.reasons.append("只有标题+摘要，未读正文（块由摘要切出，%s权重 %.2f）"
                         % (轴名, bweight))
    elif basis == "metadata":
        # ⚠ 保留「未读正文」这四个字：`tests/scripts/test_score_papers.py`
        #   的既有判据按它断言，而它在两档里都成立（metadata 是更极端的一种）。
        r.reasons.append("只有元数据，连摘要块都没有，未读正文")
    elif basis == "unknown":
        # ⚠ 两个信号都没有时**不猜**：说读过正文是编的，说没读过也是编的。
        if basis_axis == "body":
            # ⚖ 正文档那一轴的「不知道」= **量不到块数**（表读不了）
            r.reasons.append("量不到块数（chunks 表读不了）"
                             "⇒ 无法判断是否读过正文，不替它下结论")
        else:
            r.reasons.append("抓取路径未记录块来源（chunk_basis 缺失）"
                             "⇒ 无法判断是否读过正文，不替它下结论")
    if dpr:
        r.reasons.append(
            "有 DPR score（**不计入 total**：与官方收录交集为 0）")

    # ⚠⚠ 2026-10-19 改口径（用户拍板「A 相关优先」）：
    #    `total = 0.6×标签 + 0.25×venue + 0.15×证据档`
    # ⚖ **venue 不再是门槛**（它只是 0.25 的辅轴）——
    #    旧口径「venue 权重 > 0 才给 total」的代价实测是
    #    **660 篇标签命中了却拿不到名次**。
    # ⚖ **相关性仍是门槛**：没有标签 ⇒ `total=None`
    #    （「缺信号 ≠ 0 分」这条老规矩不许破）。
    if tag_score is not None:
        r.total = round(W_TAG * tag_score + W_VENUE * vweight
                        + W_BASIS * bweight, 4)
    else:
        r.reasons.append("缺 标签 信号 ⇒ 不给 total（避免假排序）")
    return r


def _basis_of(meta_json: Optional[str], has_chunk: bool) -> str:
    """这篇论文的证据到底来自正文还是摘要 —— **`basis` 的唯一判据**。

    ## ⚠⚠ 为什么不能用「有没有 chunk」当代理（2026-10-08 真库实测）

    `arxiv_pull` 的 `_replace_chunks` **无全文时也用摘要切块**，
    2026-10-07 那轮摘要块回填又把 3473 篇补了进来。于是：

        papers            18698
        有块的论文        18690   ← 旧口径据此判「读了正文」
        真有全文（local_txt）  871
        ⇒ 被谎称「读了正文」  17819 篇（95.3%）

    块数分布把这件事坐实了：真全文均值 **58 块/篇**，
    摘要块只有 **1.09 块/篇**。

    ## 判据优先级（`db/arxiv_source.py::chunk_basis_text` 当场记的）

    - `chunk_basis == "fulltext"` → 读过正文
    - `chunk_basis == "api"`      → 只有标题+摘要
    - `chunk_basis` 缺失 + `local_txt` 有声明 → 正文
      （走非 arXiv 路径进来的，那条路径不写 `chunk_basis`）
    - `chunk_basis` 缺失 + `local_txt` 也没有 + 有块 → **`unknown`**
      ⚠ **不猜**。真库有 4 篇落在这里；说「读过正文」是编的，
      说「没读过」也是编的。
    - 没有任何块 → `metadata`

    ⚠ `chunk_basis` 比 `local_txt` 可靠：前者是抓取时**当场**记下的决定，
    后者会残留。真库实测有 59 篇 `local_txt` 有声明却 `chunk_basis='api'`，
    且只有 87 块（1.5 块/篇）⇒ **是 local_txt 残留，不是全文**。
    """
    if not has_chunk:
        return "metadata"
    m = json.loads(meta_json) if meta_json else {}
    cb = m.get("chunk_basis")
    if cb == "fulltext":
        return "fulltext"
    if cb == "api":
        return "abstract"
    if cb is not None:                      # 形态未知的新值：不猜
        return "unknown"
    return "fulltext" if m.get("local_txt") else "unknown"


#: **正文档**（`body_grade`）→ **证据档**口径的映射。
#:
#: ⚖ 两轴是什么（它们不是一回事）：
#: - **证据档**（`chunk_basis`）：`meta_json` 里**入库那一刻**记的
#:   「这篇的块是从正文切的还是从摘要切的」⇒ **来源**。
#: - **正文档**（`body_grade`）：**按块数现算**的「库里现在有没有正文」⇒ **当前能力**。
#:
#: ⚖⚖ 2026-10-20 真库实测（zju-53，18,962 篇，两条轴逐篇对照）：
#:     打架的只有 **7 篇**（0.037%）
#:     · 4 篇：证据档说「读过正文」而徽章说「只有摘要」
#:     · 3 篇：证据档说「只有摘要」而徽章说「读了正文」
#: ⇒ **99.96% 的论文两条轴一致** ⇒ 换轴是**低风险**的。
#:
#: ⚠⚠ 但换轴**不是**「零影响」（2026-10-20 同一次实测）：
#:     分值变 **11 篇**（0.058%）
#:     名次号变 **13,822 篇**（90.27%）· 位置变 **12,839 篇**（83.85%）
#:     先后被调换 **44,540 对**
#: ⇒ 因为名次分只有 **32** 个取值、最大同分组 **6,137** 篇
#: ⇒ **一篇论文改分就能跨过整个同分组** ⇒ 后面全体平移。
#: ⇒ ⚖ **「分数只变 0.06% ⇒ 影响很小」是错的推论**（本轮最重要的一条）。
#:
#: ⚖ **换不换是产品决定**：本函数只把**能力**备好，
#: ⚖ **不擅自改**生效的那一轴（判据 `tests/app/backend/test_research_rank_axis.py`
#: 钉住「当前生效的是哪一轴」⇒ 改了必须同步改判据并记下拍板）。
GRADE_TO_BASIS = {
    "body": "fulltext",           # 库里现在有正文
    "abstract_only": "abstract",  # 只有摘要级内容
    "none": "metadata",           # 什么都没有
}


def basis_from_body_grade(grade: str) -> str:
    """**正文档**那一维 → **证据档**口径（`fulltext`/`abstract`/`metadata`）。

    ⚖ 这是**换轴**要用的唯一入口：调用方把 `body_grade` 交进来，
    拿回同一套权重口径 ⇒ **公式仍是这一份**（`score_paper`），
    ⛔ 不许在调用方另写一份换算（抄一份必然漂）。

    ⚖⚖ 为什么要它（2026-10-20 实测）：
    生效的那一轴现在是**证据档**（`meta_json.chunk_basis`），
    而卡片徽章显示的是**正文档**（按块数现算）⇒ 两条路 ⇒ **7 篇打架**
    ⇒ 同一张卡片上可能出现「徽章：只有摘要」＋「名次来源：读过正文 1.00」。
    ⇒ 换到正文档 ⇒ 名次那一轴与徽章**永远同源**。

    ⚖ 未知档位**不猜**：返回 `"unknown"`（权重 0，且理由里如实说「不知道」）。
    """
    g = (grade or "").strip()
    if g in GRADE_TO_BASIS:
        return GRADE_TO_BASIS[g]
    return "unknown"


def _categories_dict(m: Dict[str, Any]) -> Tuple[Dict[str, Any], str]:
    """把 `meta['categories']` 归一成 dict，并返回**为什么**不是 dict。

    ⚠⚠ 真库里 `categories` 有**两种形态**——

        2026-10-08 实测（打标补齐前）:
            object   18107 篇   {"task": [...], "method": [...]}
            array      591 篇   ["cs.LG","cs.RO"]   ← arXiv 学科代码

        2026-10-18 实测（`--only-untagged` 补标 727 篇之后）:
            object   18834 篇   ← 全部
            array         0 篇

    ⚠⚠⚠ **array 归零 ≠ 这个分支死了 —— 恰恰相反，它还是活的**（2026-10-18 记）

        归零是**本轮补标的结果**，不是「数组形态从此绝迹」：
        `scripts/papers/tag_papers.py::merge_categories` 把数组折成
        `{"arxiv": [...]}` 存回，才让这 727 篇不再是数组。
        ⚠ 其中 727 篇**全带 `arxiv` 键**（原生学科码没丢，这是设计）。

        而**下一次拉新论文就会重新产生数组形态** ——
        `db/arxiv_source.py:222-223` 写的是：
            if not meta.get("categories"):
                meta["categories"] = list(paper.get("categories") or [])
        ⛔ 任何新论文 `categories` 都是空的 ⇒ 落成 `list(...)` 数组。

        ⚗ 所以**别拿「库里现在 0 篇是数组」当「可以删这条分支」的依据** ——
        那是把「**当前状态**」当「**设计事实**」，
        下一次夜间 arXiv 调度跑完就会回来。⛔ 本分支必须留。

    原实现有两条读同一字段的路径，只有 `_categories_of` 做了
    `isinstance(..., dict)` 防护，而 `score_paper` **直接** `.get()` ⇒
    真库上 `AttributeError: 'list' object has no attribute 'get'`，
    打分器**完全不可用**。
    ⇒ 两条路径现在共用这一个函数，形状判断只有一处。

    ⚠ 数组形态**不折算成标签**：`cs.LG` 与 `llm_reasoning` 是**两套词表**
    （arXiv 学科码 vs 项目自己的 task/method 分类），硬折算等于凭空造词。
    ⇒ 按本脚本「缺信号不等于 0 分」的原则，返回空 dict（⇒ tag_score=None）
    并把原因写进 `reasons`，让界面能说清「为什么这篇没有相关性分」。
    """
    cats = m.get("categories")
    if cats is None:
        return {}, ""
    if isinstance(cats, dict):
        return cats, ""
    if isinstance(cats, list):
        sample = ", ".join(str(x) for x in cats[:3])
        return {}, ("categories 是**数组**（arXiv 学科代码，如 [%s]），"
                    "不是 task/method 分类 ⇒ 视为无标签信号，不参与相关性打分" % sample)
    return {}, "categories 形态未知（%s）⇒ 不参与相关性打分" % type(cats).__name__

#: 公开别名（`scripts/papers/score_papers.py` 与 `app/backend/library.py` 都用这些）。
basis_of = _basis_of
categories_dict = _categories_dict


def rank_source() -> str:
    """名次方向来源；未设置、空串或非法值都保留 FIELD_RULES 默认口径。"""
    value = os.environ.get("RESEARCH_RANK_SOURCE", "fields")
    return value if value in ("fields", "projects") else "fields"


def research_focus_labels(profiles=None) -> List[str]:
    """产品自己的**研究方向词表** —— 「研究相关名次」的关注集。

    默认 fields；projects 有 active 方向时标签集为空，无方向时回退。
    profiles 显式传入（包括 []）时不读课题库。

    ⚖ 唯一来源：`db/arxiv_pull.py::FIELD_RULES` 的 `label` 列
    （每日 arXiv 推送轮转的方向，也是库里 `categories.task` / `method`
    用的同一套词表）⇒ ⛔ **不在这里另抄一份**（抄一份必然漂移）。

    ⚠ **为什么是这 13 个而不是「用户订阅的关键词」**：
    ⚖ 订阅里存的是 arXiv 查询串（`abs:"activation steering" OR …`），
    ⚖ **不是库里的标签** ⇒ 拿它当关注集等于拿查询串去比标签词表，
    ⚖ 一个都对不上。
    ⚖ 而 `FIELD_RULES` 的 label **就是**库里的标签词表里的词
    （实测 13 个，与 `served_labels` 的 13 个去重值一致）✅

    ⚠ 懒加载 `db.arxiv_pull`：`core` 是底层，`db` 依赖 `core` ⇒
    ⛔ 模块级 import 会成环。
    """
    if rank_source() == "projects":
        from core.directions import active_profiles
        directions = profiles if profiles is not None else active_profiles()
        if directions:
            return []  # 课题方向没有库里的人工标签词表。
    from db.arxiv_pull import FIELD_RULES      # noqa: PLC0415  懒加载防环
    out: List[str] = []
    for rule in FIELD_RULES:
        label = str(rule.get("label") or "").strip()
        if label and label not in out:
            out.append(label)
    return out


#: 检索式里的词怎么从查询串里取出来（`all:` / `AND` / `OR` 都是噪声）。
#:
#: ⚠⚠ **AND / OR 必须按词边界清**（`\b(and|or)\b`）——
#: ⚠ 按**子串**清会把 `reinforcement` 劈成 `reinf` + `cement`
#: ⚠（本轮探针踩过：整张逐词画像因此全是 0 命中，测量作废）。
_QUERY_BOOL = re.compile(r"\b(and|or)\b")
_QUERY_FIELD = re.compile(r"\b(all|abs|ti):")
_QUERY_WORD = re.compile(r"[a-z0-9]+")


def research_focus_queries(profiles=None) -> Dict[str, List[str]]:
    """关注方向 → **检索式词表**（同源 `FIELD_RULES` 的 `query` 列）。

    projects 有方向时每条 lane 单独取词；profiles 注入与标签关注集相同。

    ⚖ 唯一来源仍是 `db/arxiv_pull.py::FIELD_RULES`（与 `research_focus_labels`
    同一个懒加载）⇒ ⛔ **不另抄一份词表**（抄一份必然漂）。

    ⚖⚖ **为什么用检索式当方向信号**（2026-10-21 实测）：
    那串查询式**就是产品自己发给 arXiv 的那句** ⇒ 它是「这个方向」在产品里
    的**既有定义** ⇒ 用它当文本级信号，等于「你的订阅检索词出现在这篇里」。
    ⚖ 实测（zju-53 真库，18,962 篇）：**词面词元**级信号在干净负集上
    假阳性率 29%~99%（分不开方向）；**检索式共现**级信号假阳性率 **6.83%**
    ⇒ 差了一个数量级 ⇒ 差别不在「有没有词」，在「是不是那**一串**词」。
    """
    if rank_source() == "projects":
        from core.directions import active_profiles
        directions = profiles if profiles is not None else active_profiles()
        if directions:
            out = {}
            for profile in directions:
                for index, lane in enumerate(profile["lanes"], 1):
                    lane_id = lane.get("lane_id") or f'{profile["tag"]}/k{index}'
                    q = str(lane.get("query_en") or "").lower()
                    q = _QUERY_BOOL.sub(" ", q)
                    q = _QUERY_FIELD.sub(" ", q)
                    out[lane_id] = _QUERY_WORD.findall(q)
            return out
    from db.arxiv_pull import FIELD_RULES      # noqa: PLC0415  懒加载防环
    out: Dict[str, List[str]] = {}
    for rule in FIELD_RULES:
        label = str(rule.get("label") or "").strip()
        if not label or label in out:
            continue
        q = str(rule.get("query") or "").lower()
        q = _QUERY_BOOL.sub(" ", q)
        q = _QUERY_FIELD.sub(" ", q)
        words = [w for w in _QUERY_WORD.findall(q) if w]
        if words:
            out[label] = words
    return out


#: 「词表 → 一个正则」的缓存（避免每篇重编一次）。
#:
#: ⚖⚖ **为什么要正则而不是分词**（2026-10-21 真库计时，zju-53，3 遍中位数）：
#: ⚖   分词（`[a-z0-9]+` findall 整篇标题+摘要）⇒ **66 µs/篇** ⇒ 全库 1.26 s
#: ⚖   只找**词表里那 27 个词**（一个带 `\b` 的正则）⇒ 量级小一个数量级
#: ⚖ ⚖ 顺带更准：`\b` 让 `ai` **只**匹配整词（`said` / `training` 不算），
#: ⚖   而前缀匹配会误伤。
_VOCAB_CACHE: Dict[Tuple[str, ...], Any] = {}


def _词表正则(词表: Dict[str, List[str]]):
    key = tuple(sorted({w for ws in 词表.values() for w in ws}))
    rx = _VOCAB_CACHE.get(key)
    if rx is None:
        if not key:
            rx = re.compile(r"(?!)")
        else:
            rx = re.compile(r"\b(?:%s)\b" % "|".join(re.escape(w) for w in key))
        _VOCAB_CACHE[key] = rx
    return rx


def mention_directions(title: str, abstract: str,
                        queries: Optional[Dict[str, List[str]]] = None
                        ) -> List[str]:
    """这篇的标题/摘要里**提到了哪些关注方向**（文本级信号）。

    ⚖ 判据 = **该方向的检索式词在标题或摘要里全部出现**（共现，顺序不限）——
    ⚖ 与探针 `.runtime/probe_tier_precision.py` 的 A 层**逐位一致**
    （同一个实现 ⇒ 判据与产品读同一份定义）。

    ⚖⚠ **标题与摘要分开判**（不是拼起来判）：
    ⚖   拼起来会允许「词一半在标题、一半在摘要」也算命中
    ⚖   ⇒ 实测 388 篇会变成 394 篇 ⇒ **量的东西与生产发的东西不是同一个**
    ⚖   （本仓 `FIELD_RULES` 那条注释记过同族的真实事故）⇒ 分开判。

    ⚖⚠ **只用标题 + 摘要，不扫正文**：实测（zju-53 真库）
    ⚖   · 标题/摘要共现：假阳性率 **6.83%**、严格精确率 **82.65%**
    ⚖   · 正文里共现：假阳性率 **46.44%**、严格精确率 **59.84%**
    ⚖   ⇒ 正文那一层≈抛硬币 ⇒ **不采用**
    ⚖   （⇒ 正文扫描还贵：1,091,555 块 / 1.29 GB 文本，不可能进请求路径）
    """
    词表 = queries if queries is not None else research_focus_queries()
    标题 = (title or "").lower()
    摘要 = (abstract or "").lower()
    if not (标题.strip() or 摘要.strip()):
        return []
    正则 = _词表正则(词表)
    标题词 = set(正则.findall(标题))
    摘要词 = set(正则.findall(摘要))
    if not (标题词 or 摘要词):
        return []
    命中: List[str] = []
    for label, words in 词表.items():
        if not words:
            continue
        if all(w in 标题词 for w in words) or all(w in 摘要词 for w in words):
            命中.append(label)
    return 命中
