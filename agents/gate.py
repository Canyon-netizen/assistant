"""Gate — 对 candidate 列表做阈值分桶（promoted / candidate / skipped / rejected）。

设计参考：
- dpr astro-src/lib/agents/gate.ts + gate-policy.ts
- Agent 3 调研报告推荐的多 agent 配置

MVP 规则（可配置）：
    score >= promote_threshold        → promote
    score >= candidate_threshold    → candidate
    score >= skip_threshold         → skip
    score <  skip_threshold         → reject

默认值：
    promote=9.0, candidate=7.0, skip=5.0

输入 candidate 格式：
    {
        "id": "prop_001",
        "title": "...",
        "score": 8.5,
        "confidence": 0.9,
        "rationale": "...",
        ...
    }

输出 GateResult：
    {
        "buckets": {"promote": [...], "candidate": [...], "skip": [...], "reject": [...]},
        "stats": {"total": N, "promote": a, "candidate": b, ...},
        "policy": {...}
    }
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


# ────────────────────────── Types ──────────────────────────

@dataclass
class GatePolicy:
    """阈值策略。"""
    promote_threshold: float = 9.0
    candidate_threshold: float = 7.0
    skip_threshold: float = 5.0
    require_high_confidence: bool = False
    min_confidence: float = 0.5  # 当 require_high_confidence=True 时用


@dataclass
class GateDecision:
    """单个 candidate 的判定结果。"""
    candidate_id: str
    bucket: str  # promote / candidate / skip / reject
    score: float
    confidence: Optional[float]
    reasons: List[str] = field(default_factory=list)


@dataclass
class GateResult:
    """整个 batch 的分桶结果。"""
    buckets: Dict[str, List[Dict[str, Any]]]
    decisions: List[GateDecision]
    stats: Dict[str, int]
    policy: GatePolicy

    def promoted(self) -> List[Dict[str, Any]]:
        return self.buckets.get("promote", [])

    def to_dict(self) -> Dict[str, Any]:
        return {
            "buckets": self.buckets,
            "decisions": [
                {
                    "candidate_id": d.candidate_id,
                    "bucket": d.bucket,
                    "score": d.score,
                    "confidence": d.confidence,
                    "reasons": d.reasons,
                } for d in self.decisions
            ],
            "stats": self.stats,
            "policy": {
                "promote_threshold": self.policy.promote_threshold,
                "candidate_threshold": self.policy.candidate_threshold,
                "skip_threshold": self.policy.skip_threshold,
            },
        }


# ────────────────────────── Gate ──────────────────────────

class Gate:
    """阈值分桶器。"""

    def __init__(self, policy: Optional[GatePolicy] = None):
        self.policy = policy or GatePolicy()

    def decide_one(self, candidate: Dict[str, Any]) -> GateDecision:
        """判定单个 candidate。"""
        cid = str(candidate.get("id", candidate.get("candidate_id", "?")))
        score = float(candidate.get("score", 0))
        confidence = candidate.get("confidence")
        reasons: List[str] = []

        # 阈值
        if score >= self.policy.promote_threshold:
            bucket = "promote"
            reasons.append(f"score {score} ≥ promote_threshold {self.policy.promote_threshold}")
        elif score >= self.policy.candidate_threshold:
            bucket = "candidate"
            reasons.append(f"score {score} ≥ candidate_threshold {self.policy.candidate_threshold}")
        elif score >= self.policy.skip_threshold:
            bucket = "skip"
            reasons.append(f"score {score} ≥ skip_threshold {self.policy.skip_threshold}")
        else:
            bucket = "reject"
            reasons.append(f"score {score} < skip_threshold {self.policy.skip_threshold}")

        # Confidence 检查
        if self.policy.require_high_confidence:
            if confidence is None or confidence < self.policy.min_confidence:
                # 降级 bucket
                bucket = "reject" if bucket == "promote" else bucket
                reasons.append(
                    f"confidence {confidence} < min {self.policy.min_confidence} → 降级"
                )
            else:
                reasons.append(f"confidence {confidence} ≥ min {self.policy.min_confidence} ✓")

        return GateDecision(
            candidate_id=cid,
            bucket=bucket,
            score=score,
            confidence=confidence,
            reasons=reasons,
        )

    def decide(self, candidates: List[Dict[str, Any]]) -> GateResult:
        """判定一批 candidates。"""
        decisions = [self.decide_one(c) for c in candidates]
        buckets: Dict[str, List[Dict[str, Any]]] = {
            "promote": [], "candidate": [], "skip": [], "reject": []
        }
        for cand, dec in zip(candidates, decisions):
            entry = {**cand, "_gate": {
                "bucket": dec.bucket,
                "reasons": dec.reasons,
            }}
            buckets[dec.bucket].append(entry)
        stats = {k: len(v) for k, v in buckets.items()}
        stats["total"] = len(candidates)
        return GateResult(
            buckets=buckets,
            decisions=decisions,
            stats=stats,
            policy=self.policy,
        )


# ────────────────────────── CLI ──────────────────────────


def main():
    import argparse, json, sys

    ap = argparse.ArgumentParser(description="Gate — 阈值分桶")
    ap.add_argument("--input", help="JSON 文件，含 candidates 数组；否则 stdin")
    ap.add_argument("--promote", type=float, default=9.0)
    ap.add_argument("--candidate", type=float, default=7.0)
    ap.add_argument("--skip", type=float, default=5.0)
    ap.add_argument("--require-high-confidence", action="store_true",
                    dest="require_high")
    ap.add_argument("--min-confidence", type=float, default=0.5,
                    dest="min_conf")
    args = ap.parse_args()

    if args.input:
        data = json.loads(open(args.input).read())
    else:
        data = json.loads(sys.stdin.read())

    policy = GatePolicy(
        promote_threshold=args.promote,
        candidate_threshold=args.candidate,
        skip_threshold=args.skip,
        require_high_confidence=args.require_high,
        min_confidence=args.min_conf,
    )
    gate = Gate(policy=policy)
    result = gate.decide(data.get("candidates", data if isinstance(data, list) else []))
    print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()