"""评测门禁（benchmarks/gate.py）—— judge 不可信时判 INCONCLUSIVE，绝不当通过。

## 为什么需要这个文件

`llm_judge()` 失败时返回 **-1**，而 `score_rubric()` 原样把它当分数传下去。
后果实测::

    judge 挂掉 50 题  ->  均分 -1.0，胜率 0%
    模型答错 50 题   ->  均分  0.0，胜率 0%

**两者产出同一个「0%」**。你分不清这是「这版模型变差了」还是「judge
压根没连上」——于是要么白改一版，要么把一次环境故障当成质量回归。

这正是 agency-orchestrator v0.7.0 那条设计的直接对应：
「judge 太弱时判 INCONCLUSIVE（绝不当通过）」。门禁的价值不是「测得更准」，
而是**在测不准的时候老实说测不准**。

## 三种判定

===========  ==========================================================
``pass``     胜率达标 且 judge 可信 且 未显著低于基线
``fail``     胜率不达标（且 judge 可信），或相对基线显著退步
``inconclusive``  **判分器本身不可信 —— 不算通过，也不算失败**
===========  ==========================================================

## 判分器可信度怎么判

三条独立信号，任一不过就 INCONCLUSIVE：

1. **判分成功率** ``--min-judge-rate``（默认 0.9）：判分失败占比过高，
   说明分数是噪声。
2. **与退化打分的双向一致率**：同一批答案用「关键词覆盖」独立打一次分，
   两者结论（过/不过）一致才算数。不一致说明 judge 在乱判。
3. **区分度**：判分器必须能把「明显正确」和「明显错误」拉开距离。
   全给 1.0 或全给 0.0 的 judge 等于没判。

Usage::

    python3 -m benchmarks.gate --results runs.jsonl --baseline base.json
    python3 -m benchmarks.gate --results runs.jsonl --check-only
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

# ── 阈值（可由 CLI 覆盖）────────────────────────────────────────
DEFAULT_MIN_WIN_RATE = 0.60      # 胜率下限
DEFAULT_MIN_JUDGE_RATE = 0.90     # 判分成功率下限，低于此 INCONCLUSIVE
DEFAULT_MIN_AGREEMENT = 0.80      # 与退化打分的一致率下限
DEFAULT_MAX_DROP = 0.10           # 相对基线允许的最大退步（胜率绝对值）
DEFAULT_MIN_SPREAD = 0.20         # 判分器区分度下限


# ── 判定结果 ───────────────────────────────────────────────────

PASS = "pass"
FAIL = "fail"
INCONCLUSIVE = "inconclusive"

EXIT_CODE = {PASS: 0, FAIL: 1, INCONCLUSIVE: 2}


@dataclass
class JudgeHealth:
    """判分器健康度 —— 决定这次评测的数字能不能信。"""

    total: int = 0
    failed: int = 0                       # 判分返回 -1 的条数
    rate: float = 1.0                     # 判分成功率
    agreement: Optional[float] = None     # 与退化打分的一致率
    spread: float = 0.0                   # 区分度（最高分 - 最低分）
    saturated_high: bool = False          # 全 >= 0.5 —— 疑似「全判过」，不区分
    reasons: List[str] = field(default_factory=list)

    def trustworthy(self, min_rate: float, min_agreement: float,
                    min_spread: float) -> bool:
        # ⚠⚠ 必须**幂等**：先清空再判定。
        #   这个方法被调用**两次**（`assess_judge()` 算健康度时一次，
        #   `gate()` 下结论时又一次），而它会往 self.reasons 追加原因。
        #   不清空 ⇒ 同一条原因在报告里出现两遍（实测：门禁打印
        #   「与退化打分一致率过低：12% < 80%」两次）。
        #   看着只是难看，坏处是它**占掉了本该出现的位置** ——
        #   一次真退步 + 一次判分器不可信时，读的人会以为是同一个问题，
        #   而「模型变差了」这个结论就被「judge 乱判」盖住了。
        #   ⚠ 清空不会误伤 `assess_judge()` 那条
        #     「没有任何判分结果」：那条走的是 early return，根本不进这里。
        self.reasons = []
        if self.total == 0:
            self.reasons.append("没有任何判分结果")
            return False
        if self.rate < min_rate:
            self.reasons.append(
                "判分失败率过高：%d/%d 判不出分（成功率 %.0f%% < %.0f%%）"
                % (self.failed, self.total, self.rate * 100, min_rate * 100))
        if self.agreement is not None and self.agreement < min_agreement:
            self.reasons.append(
                "与退化打分一致率过低：%.0f%% < %.0f%%（judge 可能在乱判）"
                % (self.agreement * 100, min_agreement * 100))
        # 全 0 分不算失灵：那是「确实全错」的可信结论，应当判 fail。
        # 只有「全判过」才说明判分器没在区分。
        if self.spread < min_spread and self.saturated_high:
            self.reasons.append(
                "区分度不足：%d 条全部 >= 0.5（判分器没在区分好坏）"
                % self.total)
        return not self.reasons


@dataclass
class GateReport:
    verdict: str = INCONCLUSIVE
    win_rate: float = 0.0
    mean_score: float = 0.0
    baseline_win_rate: Optional[float] = None
    delta: Optional[float] = None
    judge: JudgeHealth = field(default_factory=JudgeHealth)
    reasons: List[str] = field(default_factory=list)
    n: int = 0
    #: 本批结果的检索语料指纹（取第一条带 `corpus` 的行）。
    #: ⚠ 2026-10-07 加 —— 两份 runner 都在逐条记它
    #: （`baselines/runner.py:65-74`），理由写得很直白：
    #: 「rag 与 bare 可能在**语料不同**的情况下被对比，而没有任何地方会提示」。
    #: 而本模块是那些指纹的**唯一消费方**，此前一个 `corpus` 字都不读。
    corpus: Optional[Dict[str, Any]] = None
    #: 基线快照里记的语料指纹。`None` = 旧快照没有这个字段。
    baseline_corpus: Optional[Dict[str, Any]] = None
    #: ⚠ 2026-10-07 加 —— INCONCLUSIVE 是个**有多种成因**的结论，
    #: 而 `render()` 原先一律印「judge 不可信，请先修判分链路」。
    #: 那句话在语料不一致时**指向的原因不是真正那个原因**：
    #: 用户会去修一条根本没坏的判分链路，而真正要做的是在同一语料上重跑。
    #: ⇒ 判决必须带着「为什么不确定」一起出去。
    #: `None` = 判分器不可信（历史行为，保持不变）。
    inconclusive_kind: Optional[str] = None   # None|judge / corpus / data

    def to_dict(self) -> Dict[str, Any]:
        return {
            "verdict": self.verdict,
            "n": self.n,
            "win_rate": round(self.win_rate, 4),
            "mean_score": round(self.mean_score, 4),
            "baseline_win_rate": (None if self.baseline_win_rate is None
                                  else round(self.baseline_win_rate, 4)),
            "delta": None if self.delta is None else round(self.delta, 4),
            "judge": {
                "total": self.judge.total,
                "failed": self.judge.failed,
                "rate": round(self.judge.rate, 4),
                "agreement": (None if self.judge.agreement is None
                              else round(self.judge.agreement, 4)),
                "spread": round(self.judge.spread, 4),
                "saturated_high": self.judge.saturated_high,
            },
            "reasons": list(self.reasons),
            "inconclusive_kind": self.inconclusive_kind,
            "corpus": self.corpus,
            "baseline_corpus": self.baseline_corpus,
        }

    def render(self) -> str:
        label = {PASS: "通过", FAIL: "未通过",
                 INCONCLUSIVE: "无法判定 (INCONCLUSIVE)"}[self.verdict]
        lines = ["评测门禁：%s" % label, ""]
        lines.append("  样本数    %d" % self.n)
        lines.append("  胜率      %.1f%%  (阈值 %.0f%%)"
                     % (self.win_rate * 100, DEFAULT_MIN_WIN_RATE * 100))
        lines.append("  均分      %.3f" % self.mean_score)
        if self.baseline_win_rate is not None:
            lines.append("  基线胜率  %.1f%%" % (self.baseline_win_rate * 100))
            lines.append("  差值      %+.1f 个百分点"
                         % ((self.delta or 0.0) * 100))
        lines.append("")
        lines.append("  判分器：%d 条中 %d 条判不出分（成功率 %.0f%%）"
                     % (self.judge.total, self.judge.failed,
                        self.judge.rate * 100))
        if self.judge.agreement is not None:
            lines.append("  一致率    %.0f%%（与退化打分）"
                         % (self.judge.agreement * 100))
        lines.append("  区分度    %.2f" % self.judge.spread)
        if self.reasons:
            lines.append("")
            lines.append("  原因：")
            for r in self.reasons:
                lines.append("    - %s" % r)
        if self.verdict == INCONCLUSIVE:
            lines.append("")
            # ⚠⚠ 三种成因，三种说法。原先一律印「judge 不可信」——
            #   语料不一致时那句会把人导向一条根本没坏的判分链路。
            if self.inconclusive_kind == "corpus":
                lines.append("  ⚠ 本次数字不可用作质量结论 —— 检索语料与基线不同。")
                lines.append("    这既不是「通过」也不是「失败」：两批跑的不是同一套语料，")
                lines.append("    任何「进步 / 退步」都无从谈起。要比较就得在同一语料上重跑基线。")
            elif self.inconclusive_kind == "data":
                lines.append("  ⚠ 本次数字不可用作质量结论 —— 这批没有可用数字。")
                lines.append("    这既不是「通过」也不是「失败」。")
            else:
                lines.append("  ⚠ 本次数字不可用作质量结论 —— judge 不可信。")
                lines.append("    这既不是「通过」也不是「失败」，请先修判分链路。")
        return "\n".join(lines)


# ── 判分失败的口径 ─────────────────────────────────────────────

_JUDGE_FAILED = -1.0

#: 「键不存在」的哨兵。用对象而不是 None，是因为 **None 本身是合法的输入**
#:   （runner 写的 `"score": null` 表示「未评测」）—— 用 None 当哨兵就分不清了。
_MISSING = object()


def _is_judge_failure(score: float) -> bool:
    """-1 是 judge 自己说「我判不出来」，不是「答案错」。

    两者混为一谈会同时制造两种假象：把环境故障当成质量回归，
    或把质量回归当成环境故障。
    """
    return score is None or score < 0


# ── 主判定 ─────────────────────────────────────────────────────

def assess_judge(scores: List[float],
                 fallback: Optional[List[float]] = None,
                 min_rate: float = DEFAULT_MIN_JUDGE_RATE,
                 min_agreement: float = DEFAULT_MIN_AGREEMENT,
                 min_spread: float = DEFAULT_MIN_SPREAD) -> JudgeHealth:
    """评估判分器是否值得信任。"""
    h = JudgeHealth(total=len(scores))
    if not scores:
        h.rate = 0.0
        h.reasons.append("没有任何判分结果")
        return h

    valid = [s for s in scores if not _is_judge_failure(s)]
    h.failed = len(scores) - len(valid)
    h.rate = len(valid) / len(scores)

    if valid:
        h.spread = round(max(valid) - min(valid), 4)
        # 区分度只对「本该有高有低」的情况有意义。
        #
        # 全 0 分（模型确实全错）与全 1 分是两种不同信号，不能一视同仁：
        # 全 0 是**可信的质量结论**（该判 fail），全 1 才是判分器失灵
        #（没在判）。混为一谈会让「模型崩了」被报成「测不出来」，
        # 于是真正的质量回归被掩盖成环境问题 —— 正好是本文件要防的那类假象。
        h.saturated_high = bool(valid) and min(valid) >= 0.5

    # 双向一致率：把两种打分都二值化（>=0.5 算「过」）再比
    if fallback is not None and len(fallback) == len(scores):
        pairs = [(s, f) for s, f in zip(scores, fallback)
                 if not _is_judge_failure(s) and not _is_judge_failure(f)]
        if pairs:
            same = sum(1 for s, f in pairs
                       if (s >= 0.5) == (f >= 0.5))
            h.agreement = round(same / len(pairs), 4)

    h.trustworthy(min_rate, min_agreement, min_spread)
    return h


def _score_of(row: Dict[str, Any]) -> float:
    """把一条结果记录的分值取成 float，**「没测」一律归到哨兵 -1**。

    ⚠⚠⚠ 必须同时处理两种「没有分数」，而它们**长得不一样**：

    ==========  ==========================================  ==========
    形态        JSON                                     含义
    ==========  ==========================================  ==========
    键不存在    ``{"qid": "x"}``                          早于三态契约的老格式
    **键在、值为 null**  ``{"qid": "x", "score": null}``    **runner 现在写的**
    ==========  ==========================================  ==========

    而 ``row.get("score", _JUDGE_FAILED)`` **只处理前一种** ——
    键存在、值为 None 时它就把 None 原样返回，于是 ``float(None)`` 直接崩。

    这不是假想：`benchmarks/results/README.md` 明写三态契约，
    「未评测」必须是 ``null`` + ``error``；
    `tests/benchmarks/test_results_files_honest.py` 也**强制**这一点
    （有 error ⇒ score 必须是 null）。
    ⇒ 门禁读不了 runner 唯一被允许写出的那种形态。

    本轮实测：跑完第一份真基线，`python3 -m benchmarks.gate` 直接崩在
    `TypeError: float() argument must be ... not 'NoneType'`。
    **旧判据 `test_load_results_treats_missing_score_as_judge_failure`
    测的是「键不存在」，所以一直是绿的。**

    ⚠ 这里与 `_is_judge_failure` 是同一个约定（-1 = 没测），
      所以判据守卫那条也要能吃到这条路径。
    """
    v = row.get("score", _MISSING)
    if v is _MISSING or v is None:
        return _JUDGE_FAILED
    # ⚠ 布尔不是分数：`float(True) == 1.0` ⇒ 一个写坏的 `true`
    #   会被读成**满分**，且在汇总里毫无异样。
    #   与 `app/backend/library.py::_score_of` 的同名守卫保持一致。
    if isinstance(v, bool):
        return _JUDGE_FAILED
    try:
        return float(v)
    except (TypeError, ValueError):
        # 值存在但不是数字 —— 那也不是「测出了个分数」。
        # ⚠ 这一段**不是**上面那些显式判断的冗余：变异验证时发现
        #   只删 `or v is None` 而留着它，判据照样全绿 —— 也就是说
        #   「显式 null」与「非数字字符串」这两条**真正兜住崩溃的就是这里**。
        return _JUDGE_FAILED


# ── 检索语料可比性 ─────────────────────────────────────────────

#: 三种状态，**不能压成两个**：
#:   ``same``      两批论文集合一致 ⇒ 可以比
#:   ``mismatch``  两边都读到了、都 ok，但**不是同一套语料** ⇒ 已知不可比
#:   ``unknown``   有一边读不到 ⇒ 不知道
_CORPUS_SAME = "same"
_CORPUS_MISMATCH = "mismatch"
_CORPUS_UNKNOWN = "unknown"


def _corpus_usable(c: Optional[Dict[str, Any]]) -> bool:
    """这份指纹**能不能拿来比**。

    ⚠⚠ `status != "ok"` 一律不可用。本项目通则：「读不到 ≠ 0」。

    ⚠⚠⚠ 但要说清一件事：**今天这两条检查是冗余的，且我钉不到它。**
    `corpus_fingerprint()` 的两条失败路径（`corpus.py:163` no_db、
    `:181` error）写死 `ids_sha256: ""`；而局部降级那条判据
    （`test_unknown_searchable_count_is_not_zero`）要求此时 `status`
    仍是 `ok` ⇒ 在真实生产者下 `status != ok` **必然**伴随空指纹。
    ⇒ 所以真正兜住「读不到 ≠ 一样」的是 `bool(ids_sha256)` 那一半，
    `status` 那一半是**为将来留的**：若 `status` 长出 `stale` 这类
    「指纹还在但已过期」的新值，只有它拦得住。

    ⚠ 我曾为 `status` 这一半写过一个变异（去掉它），
      结果判据**一条没红** —— 因为那是在测一个产品里不存在的形状。
      按「空变异宁可删」的纪律已把它撤掉，**这里不声称有判据钉它**。
    """
    return (isinstance(c, dict)
            and c.get("status") == "ok"
            and bool(c.get("ids_sha256")))


def _corpus_comparison(cur: Optional[Dict[str, Any]],
                       base: Optional[Dict[str, Any]]
                       ) -> Tuple[str, str]:
    """比两批结果的检索语料。返回 ``(状态, 给人看的说明)``。

    ⚠ 比对依据**只用 `ids_sha256`**，不用 `papers` / `chunks`：
    重新切块会让 `chunks` 变而论文集合没变，那种情况两批其实完全可比；
    按块数比会把「可比的」判成「不可比」。
    """
    if not _corpus_usable(cur) and not _corpus_usable(base):
        side = "、".join(
            n for n, c in (("本批", cur), ("基线", base))
            if not _corpus_usable(c))
        st = (cur or {}).get("status") or (base or {}).get("status") or "缺失"
        return _CORPUS_UNKNOWN, (
            "%s的语料指纹不可用（status=%s，缺失或读不到）—— 无法确认与基线同库，"
            "已**跳过退步判定**（不影响本批数字自身是否可信）" % (side, st))

    if not _corpus_usable(cur) or not _corpus_usable(base):
        return _CORPUS_UNKNOWN, (
            "只有一边有可用的语料指纹 —— 无法确认与基线同库，"
            "已**跳过退步判定**（不影响本批数字自身是否可信）")

    if cur["ids_sha256"] != base["ids_sha256"]:
        return _CORPUS_MISMATCH, (
            "语料指纹不同（基线 %s 篇 vs 本批 %s 篇，ids_sha256 不一致）—— "
            "跨两套语料的数字不可比，**不作进步/退步结论**"
            % (base.get("papers"), cur.get("papers")))

    return _CORPUS_SAME, ""


def gate(results: List[Dict[str, Any]],
         baseline: Optional[Dict[str, Any]] = None,
         min_win_rate: float = DEFAULT_MIN_WIN_RATE,
         min_judge_rate: float = DEFAULT_MIN_JUDGE_RATE,
         min_agreement: float = DEFAULT_MIN_AGREEMENT,
         max_drop: float = DEFAULT_MAX_DROP,
         min_spread: float = DEFAULT_MIN_SPREAD) -> GateReport:
    """对一批评测结果做门禁判定。

    ``results``: ``[{"qid", "score", "fallback_score"?}, ...]``
    ``baseline``: ``{"win_rate": float, "mean_score": float}`` 或 None
    """
    rep = GateReport(n=len(results))
    # ⚠ 指纹要在**任何** early return 之前取：现存那份 `bare-*.jsonl`
    #   50 行无一带 `corpus`，而 `save_baseline` 要的就是它 ——
    #   取晚了，基线快照上就永远没有这把尺子。
    rep.corpus = next((r.get("corpus") for r in results
                       if isinstance(r.get("corpus"), dict)), None)
    if not results:
        rep.reasons.append("没有结果可比（0 条）")
        rep.verdict = INCONCLUSIVE
        rep.inconclusive_kind = "data"
        return rep

    scores = [_score_of(r) for r in results]
    valid = [s for s in scores if not _is_judge_failure(s)]

    # 先问「这批数字能不能信」，再问「数字好不好」
    fallbacks = [r.get("fallback_score") for r in results]
    fallback = ([float(f) if f is not None else None for f in fallbacks]
                if any(f is not None for f in fallbacks) else None)
    rep.judge = assess_judge(scores, fallback, min_judge_rate,
                             min_agreement, min_spread)

    if not valid:
        rep.verdict = INCONCLUSIVE
        rep.inconclusive_kind = "data"
        rep.reasons.append("全部 %d 条都判不出分，没有任何可用数字"
                           % len(results))
        return rep

    rep.mean_score = sum(valid) / len(valid)
    rep.win_rate = sum(1 for s in valid if s >= 0.5) / len(valid)

    # ⚠⚠ 语料可比性**先于**「退步比较」，且**先于** judge 可信度检查 ——
    #   顺序有讲究：跨语料的数字无论 judge 状不健康都不可比，
    #   先报语料问题才不会让人误以为是判分链路坏了。
    if baseline:
        _bmeta = baseline.get("meta")
        rep.baseline_corpus = (
            _bmeta.get("corpus") if isinstance(_bmeta, dict) else None)
        state, why = _corpus_comparison(rep.corpus, rep.baseline_corpus)
        if state == _CORPUS_MISMATCH:
            # 「读到了、都 ok、但不是同一套语料」= **已知的不可比**。
            # 这不是信息缺失，不能像 unknown 那样「跳过比较」了事。
            rep.verdict = INCONCLUSIVE
            rep.inconclusive_kind = "corpus"
            rep.reasons.append(why)
            if not rep.judge.trustworthy(min_judge_rate, min_agreement,
                                         min_spread):
                rep.reasons.extend(rep.judge.reasons)
            return rep
        if state == _CORPUS_UNKNOWN:
            # 读不到 ⇒ 只**收窄结论范围**（不算 delta），不否定整批数字。
            # ⚠ `baseline_win_rate` 也一并留空：留着它，`render()` 会印出
            #   「基线胜率 x% / 差值 +0.0」—— 那是在显示一个不存在的比较。
            rep.reasons.append(why)
        else:
            rep.baseline_win_rate = float(baseline.get("win_rate", 0.0))
            rep.delta = rep.win_rate - rep.baseline_win_rate

    if not rep.judge.trustworthy(min_judge_rate, min_agreement, min_spread):
        rep.verdict = INCONCLUSIVE
        rep.inconclusive_kind = "judge"
        rep.reasons.extend(rep.judge.reasons)
        return rep

    # 到这一步数字才可信，才允许下结论
    if rep.win_rate < min_win_rate:
        rep.verdict = FAIL
        rep.reasons.append("胜率 %.1f%% 低于阈值 %.0f%%"
                           % (rep.win_rate * 100, min_win_rate * 100))
    elif rep.baseline_win_rate is not None and (rep.delta or 0.0) < -max_drop:
        rep.verdict = FAIL
        rep.reasons.append(
            "相对基线退步 %.1f 个百分点（超过允许的 %.0f）"
            % (abs(rep.delta or 0.0) * 100, max_drop * 100))
    else:
        rep.verdict = PASS
    return rep


# ── IO ─────────────────────────────────────────────────────────

def load_results(path: str) -> List[Dict[str, Any]]:
    """读 runner 产出的 jsonl。兼容只有 score 字段的老格式。"""
    out: List[Dict[str, Any]] = []
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError("结果文件不存在: %s" % path)
    with open(p, encoding="utf-8") as f:
        for ln in f:
            ln = ln.strip()
            if not ln:
                continue
            row = json.loads(ln)
            out.append({
                "qid": row.get("qid") or row.get("id") or "",
                "score": _score_of(row),
                "fallback_score": row.get("fallback_score"),
                # ⚠⚠ 必须**带上答案**：`enrich_with_fallback()` 要拿
                #   「参考答案 vs 答案」算覆盖率才算得出真实覆盖率。
                #   本轮这个字段缺失，直接导致了下面那个「传参传了两次
                #   reference」的缺陷 —— 详见 `enrich_with_fallback` 的注释。
                "answer": row.get("answer") or "",
                # ⚠⚠ 2026-10-07 加：指纹必须在这里**透出去**。
                #   runner 逐条记了它（`baselines/runner.py:65-74`，
                #   原话是「rag 与 bare 可能在语料不同的情况下被对比，
                #   而没有任何地方会提示」）—— 而本函数逐行只挑 4 个键，
                #   `corpus` 在读进来的那一刻就没了，门禁连看都看不到它。
                "corpus": row.get("corpus"),
            })
    return out


def load_baseline(path: Optional[str]) -> Optional[Dict[str, Any]]:
    if not path:
        return None
    p = Path(path)
    if not p.exists():
        return None
    data = json.loads(p.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else None


def save_baseline(path: str, report: GateReport, meta: Dict[str, Any]) -> None:
    # ⚠⚠ 快照就是**下一轮退步判定的尺子**。尺子上不记语料 ⇒
    #   下一个语料不同的 run 会拿它当同库比较，而门禁不会提示。
    merged = dict(meta or {})
    merged["corpus"] = report.corpus
    payload = {
        "win_rate": round(report.win_rate, 4),
        "mean_score": round(report.mean_score, 4),
        "n": report.n,
        "verdict": report.verdict,
        "meta": merged,
    }
    Path(path).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def enrich_with_fallback(results: List[Dict[str, Any]],
                         questions_path: Optional[str] = None) -> List[Dict[str, Any]]:
    """补上退化打分（关键词覆盖），用于一致率检验。

    没它就没有独立信号，judge 说啥就是啥 —— 门禁也就退化成「看着像」
    了。

    ⚠⚠⚠ **第二个参数必须是「答案」，不是再传一次「参考答案」。**

    本轮实测：这里原本写的是

        _keyword_coverage(q.get("reference",""), q.get("reference",""))

    也就是**拿参考答案和它自己比** —— 只要有术语覆盖率必然是 1.0。
    实测 50 条里 **13 条**的 fallback 值因此是错的。
    根因是 `load_results()` 当时**没把 `answer` 带出来**，写这段的人
    手边没有答案可传，于是传了手里有的那个。

    ⚠ 这个缺陷很难被发现：它**不崩、不报错**，只是让「独立第二意见」
      悄悄变成了「参考答案自己的一致率」，而门禁据此判了 INCONCLUSIVE。
      ⇒ 所以下面那条断言会检查「确实用了答案」而不只是「跑得通」。
    """
    try:
        from benchmarks.harness.scorer import _keyword_coverage
        from benchmarks.harness.runner import load_questions
        qs = {q["id"]: q for q in load_questions(questions_path)}
    except Exception:
        return results
    for r in results:
        if r.get("fallback_score") is not None:
            continue
        q = qs.get(r.get("qid"))
        if not q:
            continue
        answer = r.get("answer")
        if answer is None:
            # ⚠ 没有答案就没有可比的东西 —— 留 None（「不知道」），
            #   绝不用参考答案顶替（那正是本轮那个缺陷）。
            continue
        r["fallback_score"] = _keyword_coverage(q.get("reference", ""), answer)
    return results


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        description="评测门禁：judge 不可信时判 INCONCLUSIVE，绝不当通过")
    ap.add_argument("--results", help="runner 产出的 jsonl")
    ap.add_argument("--baseline", help="基线 json（不含则跳过退步判定）")
    ap.add_argument("--save-baseline", help="把本次结果存为新基线")
    ap.add_argument("--questions", help="questions.jsonl 路径（用于补退化打分）")
    ap.add_argument("--min-win-rate", type=float, default=DEFAULT_MIN_WIN_RATE)
    ap.add_argument("--min-judge-rate", type=float, default=DEFAULT_MIN_JUDGE_RATE)
    ap.add_argument("--min-agreement", type=float, default=DEFAULT_MIN_AGREEMENT)
    ap.add_argument("--max-drop", type=float, default=DEFAULT_MAX_DROP)
    ap.add_argument("--min-spread", type=float, default=DEFAULT_MIN_SPREAD)
    ap.add_argument("--json", action="store_true", help="输出 json")
    args = ap.parse_args(argv)

    if not args.results:
        ap.error("需要 --results")

    results = load_results(args.results)
    results = enrich_with_fallback(results, args.questions)
    baseline = load_baseline(args.baseline)

    report = gate(results, baseline,
                  min_win_rate=args.min_win_rate,
                  min_judge_rate=args.min_judge_rate,
                  min_agreement=args.min_agreement,
                  max_drop=args.max_drop,
                  min_spread=args.min_spread)

    if args.save_baseline:
        # 只有判分器可信时才允许写基线 —— 否则把一次 judge 故障固化成
        # 「标准答案」，之后每次都会拿着坏尺子量
        if report.verdict != INCONCLUSIVE:
            save_baseline(args.save_baseline, report, {"source": args.results})
        else:
            print("⚠ INCONCLUSIVE，拒绝写入基线 —— 坏基线比没基线更糟",
                  file=sys.stderr)

    if args.json:
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    else:
        print(report.render())

    return EXIT_CODE[report.verdict]


if __name__ == "__main__":
    raise SystemExit(main())
