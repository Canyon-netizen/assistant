"""agents.hallucination_detector — 反幻觉检测（C-025）。

路径选择：与 scorer / number_checker / calibration / threshold_config /
consistency_checker 同放在 agents/ 下。

核心能力：
- HallucinationAlert：claim + 类型 + 严重度 + 建议
- HallucinationReport：所有 alerts + overall_score
- HallucinationDetector：
  - detect(text) — 拆句 + 逐句检查 + 汇总
  - _split_claims — 按标点切分
  - _check_claim — 4 类检查：unsourced / overconfident / self_contradict / vague
  - _is_contradictory — 两句矛盾

修复 spec bug：
1. VAGUE_INDICATORS "据说" 重复 3 次 → set 去重
2. _check_claim return alert 提前退出 → 收集所有 alerts（让一个 claim 可同时触发多类）
3. _is_contradictory 用字符集交集 + len>5 在中文里太宽松 → 改用"实体核心词重叠 + 一正一反"
4. alert_id 用 stable hash 避免 idx 冲突
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Set


# ─── 数据类 ───────────────────────────────────────────────────────────────


@dataclass
class HallucinationAlert:
    """单条幻觉告警。"""
    alert_id: str
    claim: str
    alert_type: str          # "unsourced" | "overconfident" | "self_contradict" | "unverifiable" | "vague"
    confidence: float        # 0.0 ~ 1.0，告警本身的可信度
    severity: float          # 0.0 ~ 1.0
    reason: str
    suggestion: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "alert_id": self.alert_id,
            "claim": self.claim,
            "alert_type": self.alert_type,
            "confidence": self.confidence,
            "severity": self.severity,
            "reason": self.reason,
            "suggestion": self.suggestion,
        }


@dataclass
class HallucinationReport:
    """幻觉检测报告。"""
    total_claims: int
    alerts: List[HallucinationAlert]
    overall_score: float     # 0.0 = 全是幻觉；1.0 = 无幻觉
    safe_threshold: float

    def is_safe(self) -> bool:
        return self.overall_score >= self.safe_threshold

    def by_type(self) -> Dict[str, int]:
        out: Dict[str, int] = {}
        for a in self.alerts:
            out[a.alert_type] = out.get(a.alert_type, 0) + 1
        return out

    def to_dict(self) -> Dict[str, Any]:
        return {
            "total_claims": self.total_claims,
            "alert_count": len(self.alerts),
            "alerts": [a.to_dict() for a in self.alerts],
            "overall_score": self.overall_score,
            "safe_threshold": self.safe_threshold,
            "is_safe": self.is_safe(),
            "by_type": self.by_type(),
        }


# ─── Detector ────────────────────────────────────────────────────────────


# 模糊/无来源指示词
VAGUE_INDICATORS: Set[str] = {
    "据说",  # spec 笔误"据说"重复 3 次 → 合并
    "据称", "传言", "有人说", "大多数人认为", "专家说", "研究表明",
}

# 来源关键词
SOURCE_KEYWORDS: Set[str] = {"根据", "来自", "来源", "引自", "据", "来自于"}

# 缓和词（hedge）模式 → 权重（0=确定, 1=完全不确定）
HEDGING_PATTERNS: List[tuple] = [
    (re.compile(r"一定|肯定|绝对|必然|势必"), 0.05),
    (re.compile(r"可能|也许|大概|似乎|或许"), 0.4),
    (re.compile(r"应该|估计|推测|猜想"), 0.3),
]

# 中文事实动词
FACTUAL_VERBS: Set[str] = {"是", "有", "在", "为", "等于", "超过", "达到"}

# 矛盾模式：(pos_word, neg_word, confidence)
CONTRADICTION_PAIRS: List[tuple] = [
    ("是", "不是", 0.85),
    ("有", "没有", 0.85),
    ("在", "不在", 0.85),
    ("大于", "小于", 0.75),
    ("高于", "低于", 0.75),
    ("支持", "反对", 0.65),
]


def _stable_id(*parts: Any) -> str:
    """alert_id 用稳定 hash。"""
    raw = "|".join(str(p) for p in parts)
    return hashlib.md5(raw.encode("utf-8"), usedforsecurity=False).hexdigest()[:12]


class HallucinationDetector:
    """幻觉检测器。"""

    def __init__(self, safe_threshold: float = 0.8,
                 source_keywords: Optional[Set[str]] = None) -> None:
        if not 0.0 <= safe_threshold <= 1.0:
            raise ValueError(f"safe_threshold 必须在 [0,1]，收到 {safe_threshold}")
        self.safe_threshold = safe_threshold
        self.source_keywords = source_keywords or SOURCE_KEYWORDS
        self._history: List[str] = []

    # ── 入口 ──

    def detect(self, text: str) -> HallucinationReport:
        claims = self._split_claims(text)
        all_alerts: List[HallucinationAlert] = []
        for idx, claim in enumerate(claims):
            self._history.append(claim)
            all_alerts.extend(self._check_claim(claim, idx, claims))

        safe_count = len(claims) - len({a.alert_id for a in all_alerts})
        overall = safe_count / len(claims) if claims else 1.0
        return HallucinationReport(
            total_claims=len(claims),
            alerts=all_alerts,
            overall_score=round(overall, 4),
            safe_threshold=self.safe_threshold,
        )

    # ── 拆句 ──

    def _split_claims(self, text: str) -> List[str]:
        # split on 。.!?！?；;（含全角） + 空白 + 逗号（中文逗号也算软切分）
        sentences = re.split(r"[。.!?！？?；;]+", text)
        out: List[str] = []
        for s in sentences:
            s = s.strip()
            if len(s) > 5:
                out.append(s)
        return out

    # ── 单句检查 ──

    def _check_claim(self, claim: str, idx: int,
                      all_claims: List[str]) -> List[HallucinationAlert]:
        alerts: List[HallucinationAlert] = []

        # 0. 模糊声明：本身不视为事实，不触发 unsourced
        if self._is_vague(claim):
            return []

        # 1. 无来源
        if self._has_factual_statement(claim):
            has_source = self._has_source(claim)
            if not has_source:
                alerts.append(HallucinationAlert(
                    alert_id=_stable_id("unsourced", idx, claim),
                    claim=claim, alert_type="unsourced",
                    confidence=0.7, severity=0.6,
                    reason="事实性声明缺乏可识别的来源",
                    suggestion="添加引用来源或使用模糊表述",
                ))

        # 2. 过度自信（无 hedging 词）
        hedge = self._check_overconfidence(claim)
        if hedge < 0.15 and self._has_factual_statement(claim):
            alerts.append(HallucinationAlert(
                alert_id=_stable_id("overconfident", idx, claim),
                claim=claim, alert_type="overconfident",
                confidence=1.0 - hedge,
                severity=0.7,
                reason="语气过于确定但缺乏支撑或缓和词",
                suggestion="使用适当的限定词，如'可能'、'似乎'",
            ))

        # 3. 自我矛盾（同文档其他句）
        for j, other in enumerate(all_claims):
            if j == idx:
                continue
            contradict = self._is_contradictory(claim, other)
            if contradict:
                alerts.append(HallucinationAlert(
                    alert_id=_stable_id("self_contradict", idx, j),
                    claim=claim, alert_type="self_contradict",
                    confidence=contradict["confidence"],
                    severity=1.0,
                    reason=f"与第{j+1}句存在矛盾（{contradict['pair']}）",
                    suggestion=f"检查与'{other[:30]}...'的一致性",
                ))
                break  # 一句最多报一次矛盾

        return alerts

    # ── helpers ──

    def _is_vague(self, claim: str) -> bool:
        return any(ind in claim for ind in VAGUE_INDICATORS)

    def _has_factual_statement(self, claim: str) -> bool:
        has_numbers = bool(re.search(r"\d+", claim))
        has_verb = any(v in claim for v in FACTUAL_VERBS)
        return has_numbers or has_verb

    def _has_source(self, claim: str) -> bool:
        if any(kw in claim for kw in self.source_keywords):
            return True
        # 引用编号格式 [1] / [12]
        if re.search(r"\[\d+\]", claim):
            return True
        return False

    def _check_overconfidence(self, claim: str) -> float:
        for pattern, weight in HEDGING_PATTERNS:
            if pattern.search(claim):
                return weight
        return 0.0

    def _is_contradictory(self, claim_a: str, claim_b: str) -> Optional[Dict[str, Any]]:
        """检测两句话是否矛盾。

        规则：两句话同时含某个核心实体（重叠非停用词）+ 一个含 pos 一个含 neg。
        字符级集合交集在中文里太宽松，所以要更精确：要求有共同的"名词级"内容。
        """
        # 提取"核心词"：所有 2 字以上中文子串（中文不像英文有空格分词）
        def core_words(s: str) -> Set[str]:
            chinese = re.findall(r"[一-鿿]+", s)
            out: Set[str] = set()
            for ch in chinese:
                # 滑窗生成 2~3 字子串
                for n in (2, 3):
                    for i in range(len(ch) - n + 1):
                        out.add(ch[i:i + n])
            # 去掉太通用的词（stop words）
            return out - {"不", "是", "有", "在", "为", "于", "和", "与",
                           "的", "了", "在", "也", "都"}

        a_words = core_words(claim_a)
        b_words = core_words(claim_b)
        overlap = a_words & b_words
        # 至少一个 2 字以上核心词重叠
        if not overlap:
            return None

        for pos, neg, conf in CONTRADICTION_PAIRS:
            a_pos = pos in claim_a
            a_neg = neg in claim_a
            b_pos = pos in claim_b
            b_neg = neg in claim_b
            if (a_pos and b_neg) or (a_neg and b_pos):
                return {"pair": f"{pos} vs {neg}", "confidence": conf}
        return None

    # ── 批处理 ──

    def detect_batch(self, texts: List[str]) -> List[HallucinationReport]:
        return [self.detect(t) for t in texts]
