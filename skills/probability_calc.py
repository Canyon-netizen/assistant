"""probability_calc skill — 常见分布的 pdf/cdf/ppf/区间概率 + 组合计数与贝叶斯。"""
from __future__ import annotations

import math
from typing import Any, Dict, Sequence

try:
    from scipy import stats
    _SCIPY_AVAILABLE = True
except ImportError:
    _SCIPY_AVAILABLE = False

SKILL_NAME = "probability_calc"
SKILL_VERSION = "1.0.0"

_REQUIRED = {
    "normal": ("mu", "sigma"),
    "binomial": ("n", "p"),
    "poisson": ("mu",),
    "exponential": ("scale",),
    "t": ("df",),
    "chi2": ("df",),
    "uniform": ("a", "b"),
    "beta": ("a", "b"),
}


def _build(name: str, params: Dict[str, float]):
    """把参数字典映射成 scipy 的冻结分布对象。"""
    if not _SCIPY_AVAILABLE:
        raise RuntimeError(
            "需要 scipy 包：pip install scipy（未安装时无法计算分布函数）"
        )
    missing = [k for k in _REQUIRED[name] if k not in params]
    if missing:
        raise ValueError(f"{name} requires params: {', '.join(missing)}")
    if name == "normal":
        return stats.norm(loc=params["mu"], scale=params["sigma"])
    if name == "binomial":
        return stats.binom(n=int(params["n"]), p=params["p"])
    if name == "poisson":
        return stats.poisson(mu=params["mu"])
    if name == "exponential":
        return stats.expon(scale=params["scale"])
    if name == "t":
        return stats.t(df=params["df"])
    if name == "chi2":
        return stats.chi2(df=params["df"])
    if name == "uniform":
        return stats.uniform(loc=params["a"], scale=params["b"] - params["a"])
    return stats.beta(a=params["a"], b=params["b"])


def run(
    distribution: str | None = None,
    params: Dict[str, float] | None = None,
    operation: str = "cdf",
    x: float | None = None,
    q: float | None = None,
    bounds: Sequence[float | None] | None = None,
    mode: str = "distribution",
    count_op: str | None = None,
    n: int | None = None,
    k: int | None = None,
    groups: Sequence[int] | None = None,
    priors: Dict[str, float] | None = None,
    likelihoods: Dict[str, float] | None = None,
) -> Dict[str, Any]:
    """计算指定分布的统计量。"""
    if mode == "combinatorics":
        return combinatorics(count_op or "factorial", n or 0, k, groups)
    if mode == "bayes":
        return bayes_update(priors or {}, likelihoods or {})

    if distribution is None or params is None:
        raise ValueError("distribution and params are required for distribution mode")

    if distribution not in _REQUIRED:
        raise ValueError(f"unsupported distribution: {distribution}")
    dist = _build(distribution, params)
    out: Dict[str, Any] = {"distribution": distribution, "params": dict(params)}

    if operation == "stats":
        mean, var = dist.stats(moments="mv")
        out.update({"mean": float(mean), "variance": float(var), "std": float(var ** 0.5)})
    elif operation in ("pdf", "pmf"):
        if x is None:
            raise ValueError(f"{operation} requires 'x'")
        out["value"] = float(dist.pmf(x) if distribution in ("binomial", "poisson") else dist.pdf(x))
    elif operation == "cdf":
        if x is None:
            raise ValueError("cdf requires 'x'")
        out["value"] = float(dist.cdf(x))
    elif operation == "ppf":
        if q is None:
            raise ValueError("ppf requires 'q' in [0, 1]")
        out["value"] = float(dist.ppf(q))
    elif operation == "interval":
        if not bounds or len(bounds) != 2:
            raise ValueError("interval requires bounds=[low, high] (null means infinite)")
        low = float(dist.ppf(0.0) if bounds[0] is None else bounds[0])
        high = float(dist.ppf(1.0) if bounds[1] is None else bounds[1])
        lo = -float("inf") if bounds[0] is None else low
        hi = float("inf") if bounds[1] is None else high
        out["value"] = float(dist.cdf(hi) - dist.cdf(lo))
    else:
        raise ValueError(f"unsupported operation: {operation}")
    return out


def combinatorics(
    count_op: str, n: int, k: int | None = None, groups: Sequence[int] | None = None
) -> Dict[str, Any]:
    """排列 / 组合 / 阶乘 / 多项式系数。"""
    n = int(n)
    if count_op == "factorial":
        return {"value": math.factorial(n)}
    if count_op == "permutation":
        k = int(k if k is not None else n)
        return {"value": math.perm(n, k), "formula": f"P({n},{k}) = {n}!/({n}-{k})!"}
    if count_op == "combination":
        k = int(k if k is not None else n)
        return {"value": math.comb(n, k), "formula": f"C({n},{k}) = {n}!/({k}!·({n}-{k})!)"}
    if count_op == "multinomial":
        if not groups:
            raise ValueError("multinomial requires 'groups'")
        total = math.factorial(sum(groups))
        denom = math.prod(math.factorial(g) for g in groups)
        return {"value": total // denom, "formula": f"{sum(groups)}!/({'!·'.join(map(str, groups))}!)"}
    raise ValueError(f"unsupported count_op: {count_op}")


def bayes_update(
    priors: Dict[str, float],
    likelihoods: Dict[str, float],
) -> Dict[str, Any]:
    """按 P(H|E) = P(E|H)P(H) / Σ P(E|H')P(H') 更新后验。"""
    if not priors:
        raise ValueError("priors must not be empty")
    missing = [h for h in priors if h not in likelihoods]
    if missing:
        raise ValueError(f"missing likelihoods for hypotheses: {', '.join(missing)}")

    prior_sum = float(sum(priors.values()))
    weights = {h: float(likelihoods[h]) * float(p) / prior_sum for h, p in priors.items()}
    evidence = float(sum(weights.values()))
    if evidence <= 0:
        raise ValueError("evidence probability is zero: all likelihoods are 0")

    posterior = {h: w / evidence for h, w in weights.items()}
    ranked = sorted(posterior.items(), key=lambda kv: kv[1], reverse=True)
    return {
        "posterior": {h: round(v, 10) for h, v in posterior.items()},
        "normalized": abs(prior_sum - 1.0) > 1e-12,
        "prior_sum": round(prior_sum, 10),
        "evidence_probability": round(evidence, 10),
        "most_likely": ranked[0][0],
        "likelihood_ratios": {
            h: round(posterior[h] / priors[h] * prior_sum, 6) for h in posterior if priors[h] > 0
        },
    }


def to_dict() -> Dict[str, Any]:
    return {"name": SKILL_NAME, "version": SKILL_VERSION}


def from_dict(data: Dict[str, Any]) -> Dict[str, Any]:
    """反序列化**技能身份**。

    ⚠⚠ 2026-10-22 修：这里原来写的是 `return probability_calc()`
    ⇒ 而**本模块没有 `probability_calc` 这个东西**（它是**函数式**技能，不是类）
    ⇒ ⇒ **一调就 NameError** ⇒ 11 个技能模块都是这个模板 ⇒ 全部坏了。
    ⇒ ⚖ 这些技能是**无状态**的（没有实例可还原）⇒ 只回**身份**。
    """
    return {"name": str(data.get("name") or SKILL_NAME),
            "version": str(data.get("version") or SKILL_VERSION)}
