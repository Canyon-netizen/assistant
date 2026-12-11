"""本地提供方额度池与单次任务的探索预算控制。"""
from __future__ import annotations

import json
import math
import sys
import threading
import time
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path
from typing import Any, Literal

from core.cli_agents import CLI_AGENT_PROVIDERS, CLI_AGENT_SPECS
from core.file_io import atomic_json_write
from core.paths import data_root

try:
    import fcntl
except ImportError:
    fcntl = None

Role = Literal["orchestrator", "sut"]
_STORE_LOCK = threading.RLock()
_MAX_FLOAT = sys.float_info.max


class StorageCorruptError(Exception):
    """本地策略或额度文件无法读取或不符合存储格式。"""


def _timestamp(value: str) -> float:
    try:
        if not isinstance(value, str) or not any(sep in value for sep in ("T", "t", " ")):
            raise ValueError
        value.encode("utf-8")
        if "z" in value[:-1].lower():
            raise ValueError
        has_utc_suffix = value.endswith("Z")
        parsed = datetime.fromisoformat(value[:-1] if has_utc_suffix else value)
        if has_utc_suffix and parsed.tzinfo is not None:
            raise ValueError
        return (parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)).timestamp()
    except (ValueError, OverflowError, OSError):
        raise ValueError("deadline_iso / reset_at_iso 须为有效的 ISO-8601 日期时间") from None


def _nonnegative_int(value: int, name: str) -> None:
    if type(value) is not int or value < 0:
        raise ValueError(f"{name} 须为非负整数")


def _finite_number(value: Any) -> bool:
    # 直接比较可避免 math.isfinite 将超大整数转换成浮点数。
    return type(value) in (int, float) and -_MAX_FLOAT <= value <= _MAX_FLOAT


def normalize_provider_chain(provider_chain: Iterable[Mapping[str, str]]) -> list[dict[str, str]]:
    chain = []
    providers = set()
    for entry in provider_chain:
        if not isinstance(entry, Mapping):
            raise ValueError("接力链条目须为对象")
        provider, model = entry.get("provider"), entry.get("model", "")
        if not isinstance(provider, str) or not isinstance(model, str):
            raise ValueError("接力链中的 provider 和 model 须为字符串")
        provider = provider.strip().lower()
        if not provider or provider in providers:
            raise ValueError("接力链中的 provider 须非空且唯一")
        model = model.strip() or CLI_AGENT_SPECS.get(provider, {}).get("default_model", "")
        if not model:
            raise ValueError(f"{provider} 需要指定 model")
        provider.encode("utf-8")
        model.encode("utf-8")
        chain.append({"provider": provider, "model": model})
        providers.add(provider)
    return chain


@dataclass(frozen=True)
class ProviderQuota:
    provider: str
    label: str = ""
    cycle_total_tokens: int = 0
    used_tokens: int = 0
    reset_at_iso: str | None = None
    cost_per_1m_input: float | None = None
    cost_per_1m_output: float | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.provider, str) or not self.provider.strip():
            raise ValueError("provider 不能为空")
        if not isinstance(self.label, str):
            raise ValueError("label 须为字符串")
        self.provider.encode("utf-8")
        self.label.encode("utf-8")
        object.__setattr__(self, "provider", self.provider.strip().lower())
        _nonnegative_int(self.cycle_total_tokens, "cycle_total_tokens")
        _nonnegative_int(self.used_tokens, "used_tokens")
        if self.reset_at_iso is not None:
            _timestamp(self.reset_at_iso)
        for cost in (self.cost_per_1m_input, self.cost_per_1m_output):
            if cost is not None and (not _finite_number(cost) or cost < 0):
                raise ValueError("token 单价须为有限非负值")

    @property
    def remaining_tokens(self) -> int:
        return max(0, self.cycle_total_tokens - self.used_tokens)

    def reset_due(self, now_ts: float) -> bool:
        return self.reset_at_iso is not None and now_ts >= _timestamp(self.reset_at_iso)


@dataclass(frozen=True)
class BudgetPolicy:
    mode: Literal["standard", "capped", "deadline_explore"] = "standard"
    max_tokens_total: int | None = None
    max_quota_ratio: float | None = None
    deadline_iso: str | None = None
    landing_reserve_ratio: float = 0.10
    max_stagnant_rounds: int = 2
    role: Role = "orchestrator"

    def __post_init__(self) -> None:
        if self.mode not in ("standard", "capped", "deadline_explore"):
            raise ValueError("mode 无效")
        if self.role not in ("orchestrator", "sut"):
            raise ValueError("role 无效")
        if self.max_tokens_total is not None:
            _nonnegative_int(self.max_tokens_total, "max_tokens_total")
            if self.max_tokens_total == 0:
                raise ValueError("max_tokens_total 须为正整数")
        if self.max_quota_ratio is not None and (
            not _finite_number(self.max_quota_ratio) or not 0.01 <= self.max_quota_ratio <= 1
        ):
            raise ValueError("max_quota_ratio 须在 0.01 到 1 之间")
        if not _finite_number(self.landing_reserve_ratio) or not 0 <= self.landing_reserve_ratio <= 1:
            raise ValueError("landing_reserve_ratio 须在 0 到 1 之间")
        _nonnegative_int(self.max_stagnant_rounds, "max_stagnant_rounds")
        if self.max_stagnant_rounds == 0:
            raise ValueError("max_stagnant_rounds 须为正整数")
        if self.mode == "capped" and self.max_tokens_total is None and self.max_quota_ratio is None:
            raise ValueError("capped 模式需要 token 上限或额度比例")
        if self.mode == "deadline_explore" and self.deadline_iso is None:
            raise ValueError("deadline_explore 模式需要 deadline_iso")
        if self.deadline_iso is not None:
            _timestamp(self.deadline_iso)


def resolve_effective_budget(
    policy: BudgetPolicy, provider_remaining_tokens: int | None,
) -> int | None:
    """把会话开始时的额度快照换成固定上限，避免每轮重复扣减已用量。"""
    if provider_remaining_tokens is not None:
        _nonnegative_int(provider_remaining_tokens, "provider_remaining_tokens")
    if policy.mode == "standard":
        return None
    if policy.mode == "deadline_explore":
        return provider_remaining_tokens
    if policy.max_quota_ratio is None:
        return policy.max_tokens_total
    if provider_remaining_tokens is None:
        return None
    ratio_cap = math.floor(Fraction(str(policy.max_quota_ratio)) * provider_remaining_tokens)
    if policy.max_tokens_total is None:
        return ratio_cap
    return min(policy.max_tokens_total, ratio_cap)


def evaluate_step_controls(
    policy: BudgetPolicy,
    *,
    spent_tokens: int,
    provider_remaining_tokens: int | None,
    provider_kind: str,
    now_ts: float | None = None,
    elapsed_s: float = 0.0,
    stagnant_rounds: int = 0,
    provider_available_tokens: int | None = None,
) -> dict[str, Any]:
    """按会话起点计算门槛，实时可用额度可进一步限制本轮输出。"""
    _nonnegative_int(spent_tokens, "spent_tokens")
    _nonnegative_int(stagnant_rounds, "stagnant_rounds")
    if not _finite_number(elapsed_s) or elapsed_s < 0:
        raise ValueError("elapsed_s 须为有限非负值")
    cap = resolve_effective_budget(policy, provider_remaining_tokens)
    remaining = None if cap is None else max(0, cap - spent_tokens)
    if provider_remaining_tokens is not None:
        quota_left = max(0, provider_remaining_tokens - spent_tokens)
        remaining = quota_left if remaining is None else min(remaining, quota_left)
    if provider_available_tokens is not None:
        _nonnegative_int(provider_available_tokens, "provider_available_tokens")
    seconds = None
    if policy.mode == "deadline_explore":
        now_ts = time.time() if now_ts is None else now_ts
        if not _finite_number(now_ts):
            raise ValueError("now_ts 须为有限值")
        seconds = max(0.0, _timestamp(policy.deadline_iso) - now_ts)

    used_percent = spent_tokens * 100
    hard_stop_reason = None
    if cap is None and policy.mode != "standard":
        hard_stop_reason = "缺少计算预算所需的提供方额度快照"
    elif seconds == 0:
        hard_stop_reason = "探索截止时间已到，请保存检查点"
    elif remaining == 0 or provider_available_tokens == 0 or (cap is not None and used_percent >= 95 * cap):
        hard_stop_reason = "额度已用尽或预算已达 95%，请保存检查点"

    utilization = min(spent_tokens, cap) / cap if cap else float(cap == 0)
    pacer = None
    reserve = 0
    if seconds is not None:
        reserve = math.ceil(Fraction(str(policy.landing_reserve_ratio)) * (cap or 0))
        exploration_left = max(0, (remaining or 0) - reserve)
        target_rate = actual_rate = 0.0
        pacing_ratio = None
        action = "landing_now"
        if hard_stop_reason is None:
            # 用分数计算相对速率，避免超大 token 数或极小耗时导致浮点溢出。
            target = exploration_left / Fraction(seconds)
            actual = spent_tokens / Fraction(elapsed_s) if elapsed_s else Fraction(0)
            target_rate = float(min(target, _MAX_FLOAT))
            actual_rate = float(min(actual, _MAX_FLOAT))
            if target:
                pacing_ratio = float(min(actual / target, _MAX_FLOAT))
                if pacing_ratio < 0.7:
                    action = "accelerate_explore"
                elif pacing_ratio > 1.2:
                    action = "throttle_breadth"
                else:
                    action = "steady"
        pacer = {
            "remaining_seconds": seconds,
            "landing_reserve_tokens": reserve,
            "target_burn_rate_tps": target_rate,
            "actual_burn_rate_tps": actual_rate,
            "pacing_ratio": pacing_ratio,
            "action": action,
            "prune_branch": stagnant_rounds >= policy.max_stagnant_rounds,
        }

    if hard_stop_reason is not None:
        stage, reason = "HARD_STOP", hard_stop_reason
    elif (pacer and pacer["action"] == "landing_now") or (
        cap is not None and used_percent >= 85 * cap
    ):
        stage, reason = "LANDING", "进入收尾阶段，只生成完整交付物"
    elif cap is not None and used_percent >= 60 * cap:
        stage, reason = "CONSERVE", "预算已达 60%，收窄分支与工具输出"
    else:
        stage = "EXPLORE" if pacer else "NORMAL"
        reason = "在预算内继续探索" if pacer else "按正常档位运行"
    if pacer and pacer["prune_branch"]:
        reason += f"。连续 {stagnant_rounds} 轮无新增信息，停止当前分支"

    exploring = stage in ("NORMAL", "EXPLORE")
    thinking = exploring or stage == "CONSERVE"
    branches = 2 if exploring else 1
    if exploring and pacer:
        branches = {"accelerate_explore": 3, "steady": 2, "throttle_breadth": 1}[pacer["action"]]
    if stage == "HARD_STOP":
        branches = 0
    max_tokens = {"NORMAL": 16384, "EXPLORE": 16384, "CONSERVE": 4096,
                  "LANDING": 16384, "HARD_STOP": 0}[stage]
    if remaining is not None:
        max_tokens = min(max_tokens, remaining)
    if provider_available_tokens is not None:
        max_tokens = min(max_tokens, provider_available_tokens)
    if thinking and cap is not None:
        landing_at = min((85 * cap + 99) // 100, cap - reserve)
        max_tokens = min(max_tokens, landing_at - spent_tokens)
    thinking_budget = min(8192 if exploring else 2048, max(0, max_tokens - 1)) if thinking else 0
    effort = "high" if exploring else "medium" if thinking else "low"

    provider = provider_kind.strip().lower()
    request_kwargs = {"thinking": thinking, "reasoning_effort": effort, "max_tokens": max_tokens}
    if provider == "llama_cpp" and thinking:
        request_kwargs["reasoning_budget_tokens"] = thinking_budget
    controls = {
        "allow_call": stage != "HARD_STOP",
        "allow_new_tools": thinking,
        "allow_new_branches": exploring,
        "max_parallel_branches": branches,
        "tool_output_max_chars": 16000 if exploring else 4000 if thinking else 0,
        "final_only": stage == "LANDING",
        "thinking": thinking,
        "thinking_budget_tokens": thinking_budget,
        "reasoning_effort": effort,
        "max_tokens": max_tokens,
        "request_kwargs": request_kwargs,
        "adapter_supports_request_limits": provider not in CLI_AGENT_PROVIDERS,
    }
    result = {
        "stage": stage,
        "utilization_pct": utilization * 100,
        "effective_cap": cap,
        "spent_tokens": spent_tokens,
        "remaining_tokens": remaining,
        "controls": controls,
        "reason": reason,
    }
    if pacer is not None:
        controls["prune_branch"] = pacer["prune_branch"]
        controls["remaining_seconds"] = pacer["remaining_seconds"]
        result["pacer"] = pacer
    if stage == "HARD_STOP":
        result["checkpoint"] = {key: result[key] for key in (
            "stage", "effective_cap", "spent_tokens", "remaining_tokens", "reason",
        )}
    return result


class BudgetGovernor:
    """管理本机额度记录。额度由调用方上报，周期到期后等待刷新。"""

    def __init__(self, root: Path | None = None) -> None:
        root = data_root() if root is None else Path(root)
        self.quota_path = root / "budget_quotas.json"
        self.relay_path = root / "relay_policy.json"

    @staticmethod
    def _read(path: Path) -> dict[str, Any] | None:
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(value, dict):
                raise ValueError("须为 JSON 对象")
        except FileNotFoundError:
            return None
        except (OSError, ValueError, TypeError, RecursionError) as exc:
            raise StorageCorruptError(f"无法读取 {path.name}") from exc
        return value

    @staticmethod
    def _unique_quotas(quotas: Iterable[ProviderQuota]) -> list[ProviderQuota]:
        items = list(quotas)
        if len({item.provider for item in items}) != len(items):
            raise ValueError("provider_quotas 中存在重复提供方")
        return items

    @classmethod
    def _decode_quotas(cls, rows: Any) -> list[ProviderQuota]:
        if not isinstance(rows, list):
            raise ValueError("provider_quotas 须为列表")
        return cls._unique_quotas(ProviderQuota(**row) for row in rows)

    @contextmanager
    def _write_lock(self) -> Iterator[None]:
        with _STORE_LOCK:
            if fcntl is None:
                yield
                return
            self.relay_path.parent.mkdir(parents=True, exist_ok=True)
            # 快照会被替换，文件锁使用单独的固定文件。
            lock_path = self.relay_path.with_suffix(".lock")
            with lock_path.open("a+b") as lock_file:
                fcntl.flock(lock_file, fcntl.LOCK_EX)
                yield

    def _write_snapshot(self, chain: list[dict[str, str]], quotas: list[ProviderQuota]) -> None:
        stored = self._read(self.relay_path) or {}
        stored.update(provider_chain=chain, provider_quotas=[asdict(quota) for quota in quotas])
        atomic_json_write(self.relay_path, stored)

    def load_budget_policy(self) -> BudgetPolicy:
        stored = self._read(self.relay_path) or {}
        if "active_budget_policy" not in stored:
            return BudgetPolicy()
        try:
            return BudgetPolicy(**stored["active_budget_policy"])
        except (ValueError, TypeError, OverflowError, OSError) as exc:
            raise StorageCorruptError(f"{self.relay_path.name} 中的 active_budget_policy 格式无效") from exc

    def save_budget_policy(self, policy: BudgetPolicy) -> BudgetPolicy:
        with self._write_lock():
            stored = self._read(self.relay_path)
            if stored is None:
                # 首次保存预算时也迁移旧额度池，避免提交空快照覆盖旧数据。
                chain, quotas = self.load_relay_settings()
                stored = {"provider_chain": chain, "provider_quotas": [asdict(quota) for quota in quotas]}
            stored["active_budget_policy"] = asdict(policy)
            atomic_json_write(self.relay_path, stored)
        return policy

    def record_provider_usage(
        self, provider: str, tokens: int, *, now_ts: float | None = None,
    ) -> ProviderQuota | None:
        if type(tokens) is not int or tokens <= 0:
            return None
        if not self.relay_path.exists() and not self.quota_path.exists():
            return None
        provider = provider.strip().lower()
        with self._write_lock():
            chain, quotas = self.load_relay_settings()
            now = time.time() if now_ts is None else now_ts
            for index, quota in enumerate(quotas):
                if quota.provider == provider and not quota.reset_due(now):
                    increment = min(tokens, quota.remaining_tokens)
                    if not increment:
                        return quota
                    updated = replace(quota, used_tokens=quota.used_tokens + increment)
                    quotas[index] = updated
                    self._write_snapshot(chain, quotas)
                    return updated
        return None

    def load_quota_pool(self) -> list[ProviderQuota]:
        return self.load_relay_settings()[1]

    def save_quota_pool(self, quotas: Iterable[ProviderQuota]) -> None:
        items = self._unique_quotas(quotas)
        with self._write_lock():
            chain, _ = self.load_relay_settings()
            self._write_snapshot(chain, items)

    def load_relay_settings(self) -> tuple[list[dict[str, str]], list[ProviderQuota]]:
        path = self.relay_path
        stored = self._read(path)
        legacy = stored is None
        if legacy:
            path = self.quota_path
            stored = self._read(path)
            if stored is None:
                return [], []
        try:
            if legacy:
                revision = stored.get("relay_revision")
                if revision is not None and not isinstance(revision, str):
                    raise ValueError("relay_revision 须为字符串")
                # 旧版先写额度文件。策略文件缺失时，带 revision 的更新尚未提交。
                quota_key = "previous_quotas" if revision is not None else "provider_quotas"
                return [], self._decode_quotas(stored.get(quota_key))
            chain = stored.get("provider_chain")
            if not isinstance(chain, list):
                raise ValueError("provider_chain 须为列表")
            return normalize_provider_chain(chain), self._decode_quotas(stored.get("provider_quotas"))
        except (OSError, ValueError, TypeError, RecursionError) as exc:
            raise StorageCorruptError(f"{path.name} 格式无效") from exc

    def save_relay_settings(
        self, provider_chain: list[dict[str, str]], quotas: Iterable[ProviderQuota],
    ) -> None:
        chain = normalize_provider_chain(provider_chain)
        items = self._unique_quotas(quotas)
        with self._write_lock():
            self._write_snapshot(chain, items)

    def evaluate(
        self,
        policy: BudgetPolicy,
        *,
        provider_kind: str,
        spent_tokens: int = 0,
        provider_remaining_tokens: int | None = None,
        now_ts: float | None = None,
        elapsed_s: float = 0.0,
        stagnant_rounds: int = 0,
    ) -> dict[str, Any]:
        """使用显式会话快照，或从本地额度池取一个新的会话起点。"""
        now_ts = time.time() if now_ts is None else now_ts
        if provider_remaining_tokens is None:
            provider = provider_kind.strip().lower()
            for quota in self.load_quota_pool():
                if quota.provider == provider and not quota.reset_due(now_ts):
                    provider_remaining_tokens = quota.remaining_tokens
                    break
        return evaluate_step_controls(
            policy, spent_tokens=spent_tokens, provider_remaining_tokens=provider_remaining_tokens,
            provider_kind=provider_kind, now_ts=now_ts, elapsed_s=elapsed_s,
            stagnant_rounds=stagnant_rounds,
        )
