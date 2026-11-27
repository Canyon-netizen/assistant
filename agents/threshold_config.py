"""agents.threshold_config — 用户阈值配置与决策路由（C-028）。

路径选择：与 scorer / number_checker / calibration 同放在 agents/ 下。

核心能力：
- ThresholdConfig：每维度阈值 + 特殊规则（幻觉容忍 / 数字容差 / 最少引用数）
- ThresholdManager：4 个预设（strict / standard / creative / realtime）+ override + evaluate
- evaluate(score, dimension) → "pass" / "warn" / "fail" 三档决策

修复 spec bug：
1. to_dict 用 dataclasses.asdict 比 __dict__ 更标准
2. evaluate("overall", ...) 时直接读 overall_pass，维度分支配维度阈值
3. warn 区下界用 max(threshold * 0.9, 0) 避免 threshold=0 时退化为全 fail
"""
from __future__ import annotations

import copy
from dataclasses import asdict, dataclass, field, fields
from typing import Any, Dict, List, Literal, Optional


Verdict = Literal["pass", "warn", "fail"]


# ─── ThresholdConfig ──────────────────────────────────────────────────────


@dataclass
class ThresholdConfig:
    """阈值配置：每维度独立阈值 + 特殊规则 + 严重性阈值。"""
    overall_pass: float = 0.80
    accuracy_threshold: float = 0.80
    completeness_threshold: float = 0.70
    consistency_threshold: float = 0.85
    verifiability_threshold: float = 0.60
    coherence_threshold: float = 0.75

    # 特殊规则
    hallucination_tolerance: float = 0.10
    numeric_tolerance: float = 0.01
    min_citations: int = 1

    # 严重性阈值
    critical_severity: float = 0.80
    high_severity: float = 0.60

    _DIMENSION_FIELDS = (
        "accuracy", "completeness", "consistency", "verifiability", "coherence",
    )

    def get_dimension_threshold(self, dimension: str) -> float:
        key = f"{dimension}_threshold"
        return float(getattr(self, key, self.overall_pass))

    def validate(self) -> List[str]:
        errors: List[str] = []
        for fname in ("overall_pass", "accuracy_threshold", "completeness_threshold",
                       "consistency_threshold", "verifiability_threshold",
                       "coherence_threshold"):
            val = getattr(self, fname, None)
            if val is None or not (0.0 <= float(val) <= 1.0):
                errors.append(f"{fname} must be in [0.0, 1.0], got {val}")
        if not (0.0 <= float(self.hallucination_tolerance) <= 1.0):
            errors.append("hallucination_tolerance must be in [0.0, 1.0]")
        if not (0.0 <= float(self.critical_severity) <= 1.0):
            errors.append("critical_severity must be in [0.0, 1.0]")
        if not (0.0 <= float(self.high_severity) <= 1.0):
            errors.append("high_severity must be in [0.0, 1.0]")
        if self.min_citations < 0:
            errors.append("min_citations must be >= 0")
        return errors

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ThresholdConfig":
        known = {f.name for f in fields(cls)}
        filtered = {k: v for k, v in data.items() if k in known}
        return cls(**filtered)


# ─── 预设 ────────────────────────────────────────────────────────────────


def _strict() -> ThresholdConfig:
    return ThresholdConfig(
        overall_pass=0.95, accuracy_threshold=0.95, completeness_threshold=0.90,
        consistency_threshold=0.98, verifiability_threshold=0.90,
        coherence_threshold=0.90, hallucination_tolerance=0.05,
        numeric_tolerance=0.001, min_citations=3,
        critical_severity=0.70, high_severity=0.50,
    )


def _standard() -> ThresholdConfig:
    return ThresholdConfig(
        overall_pass=0.80, accuracy_threshold=0.80, completeness_threshold=0.70,
        consistency_threshold=0.85, verifiability_threshold=0.60,
        coherence_threshold=0.75, hallucination_tolerance=0.10,
        numeric_tolerance=0.01, min_citations=1,
        critical_severity=0.80, high_severity=0.60,
    )


def _creative() -> ThresholdConfig:
    return ThresholdConfig(
        overall_pass=0.60, accuracy_threshold=0.60, completeness_threshold=0.50,
        consistency_threshold=0.70, verifiability_threshold=0.40,
        coherence_threshold=0.60, hallucination_tolerance=0.25,
        numeric_tolerance=0.05, min_citations=0,
        critical_severity=0.90, high_severity=0.70,
    )


def _realtime() -> ThresholdConfig:
    return ThresholdConfig(
        overall_pass=0.70, accuracy_threshold=0.70, completeness_threshold=0.60,
        consistency_threshold=0.75, verifiability_threshold=0.50,
        coherence_threshold=0.65, hallucination_tolerance=0.20,
        numeric_tolerance=0.02, min_citations=1,
        critical_severity=0.85, high_severity=0.65,
    )


# ─── ThresholdManager ────────────────────────────────────────────────────


class ThresholdManager:
    """阈值管理器：4 个内置预设 + 自定义预设注册 + override patch。"""

    BUILTIN_PRESETS = {
        "strict": _strict,
        "standard": _standard,
        "creative": _creative,
        "realtime": _realtime,
    }

    def __init__(self, config: Optional[ThresholdConfig] = None,
                 preset: str = "standard") -> None:
        if config is not None:
            self._current = config
        else:
            self._current = self._build_preset(preset)
        self._custom_presets: Dict[str, ThresholdConfig] = {}

    @classmethod
    def _build_preset(cls, name: str) -> ThresholdConfig:
        if name in cls.BUILTIN_PRESETS:
            return cls.BUILTIN_PRESETS[name]()
        raise ValueError(f"Unknown preset: {name}. Available: {list(cls.BUILTIN_PRESETS)}")

    # ── 预设管理 ──

    def use_preset(self, name: str) -> ThresholdConfig:
        """切换到预设；返回新配置便于链式调用。"""
        if name in self.BUILTIN_PRESETS:
            self._current = self.BUILTIN_PRESETS[name]()
        elif name in self._custom_presets:
            # 自定义预设要 deepcopy 避免共享
            self._current = copy.deepcopy(self._custom_presets[name])
        else:
            raise ValueError(
                f"Unknown preset: {name}. Available: {list(self.BUILTIN_PRESETS)} "
                f"+ custom: {list(self._custom_presets)}"
            )
        return self._current

    def register_preset(self, name: str, config: ThresholdConfig) -> None:
        """注册自定义预设（不会覆盖内置预设）。"""
        if name in self.BUILTIN_PRESETS:
            raise ValueError(f"不能覆盖内置 preset: {name}")
        errors = config.validate()
        if errors:
            raise ValueError(f"Invalid config: {errors}")
        self._custom_presets[name] = copy.deepcopy(config)

    def list_presets(self) -> List[str]:
        return list(self.BUILTIN_PRESETS) + list(self._custom_presets)

    # ── Override ──

    def override(self, **kwargs: Any) -> ThresholdConfig:
        """基于当前配置 patch 部分字段；校验失败抛异常。"""
        data = self._current.to_dict()
        data.update(kwargs)
        new_cfg = ThresholdConfig.from_dict(data)
        errors = new_cfg.validate()
        if errors:
            raise ValueError(f"Invalid config: {errors}")
        self._current = new_cfg
        return self._current

    # ── 查询 ──

    def get(self) -> ThresholdConfig:
        """当前配置（返回 deepcopy 防外部修改）。"""
        return copy.deepcopy(self._current)

    # ── 决策路由 ──

    def evaluate(self, score: float, dimension: str = "overall") -> Verdict:
        """根据 score 与对应维度阈值，决策 pass / warn / fail。

        三档规则：
            - score >= threshold → "pass"
            - threshold * 0.9 <= score < threshold → "warn"
            - score < threshold * 0.9 → "fail"
        """
        if dimension == "overall":
            threshold = self._current.overall_pass
        else:
            threshold = self._current.get_dimension_threshold(dimension)
        # 下界截到 [0, 1]，避免 threshold=0 时 warn 区退化为 [0,0]（无意义）
        warn_lower = max(0.0, threshold * 0.9)
        if score >= threshold:
            return "pass"
        if score >= warn_lower:
            return "warn"
        return "fail"

    def evaluate_batch(
        self,
        scores: Dict[str, float],
    ) -> Dict[str, Verdict]:
        """批量评估：{dimension: score} → {dimension: verdict}。"""
        return {dim: self.evaluate(s, dim) for dim, s in scores.items()}

    def routing_summary(self, scores: Dict[str, float]) -> Dict[str, Any]:
        """批量评估 + 汇总：返回每维度 verdict + 整体结论。"""
        verdicts = self.evaluate_batch(scores)
        overall_score = scores.get("overall")
        if overall_score is not None:
            overall = self.evaluate(overall_score, "overall")
        else:
            # 用最差维度作为 overall 兜底
            ranks = {"pass": 2, "warn": 1, "fail": 0}
            min_rank = min(ranks[v] for v in verdicts.values()) if verdicts else 0
            overall = {0: "fail", 1: "warn", 2: "pass"}[min_rank]
        return {
            "verdicts": verdicts,
            "overall": overall,
            "passed_all": all(v == "pass" for v in verdicts.values()),
            "any_fail": any(v == "fail" for v in verdicts.values()),
            "any_warn": any(v == "warn" for v in verdicts.values()),
        }