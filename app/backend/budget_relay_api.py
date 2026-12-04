"""本地接力链、提供方额度、预算评估与无模型调用的模拟接口。"""
from __future__ import annotations

import logging
import os
import threading
import time
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Annotated, Any
from weakref import WeakKeyDictionary

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StringConstraints, field_validator

from app.backend.token_efficiency_api import _local
from core import quota_command_center
from core.budget_governor import (
    BudgetGovernor, BudgetPolicy, ProviderQuota, Role, StorageCorruptError, normalize_provider_chain,
)
from core.model_relay import ModelRelayRouter

_PREFIX = "/api/runtime"
_Tokens = Annotated[int, Field(strict=True, ge=0)]
_RUNTIME_LOCK = threading.Lock()
_RUNTIMES: dict[Path, tuple[BudgetGovernor, ModelRelayRouter]] = {}
_QUOTA_SYNC_LOCK = threading.Lock()
_QUOTA_SYNC_TIMES: WeakKeyDictionary[ModelRelayRouter, float] = WeakKeyDictionary()
_QUOTA_SYNC_START_DELAY_S = 2.0
logger = logging.getLogger(__name__)


def _sync_chain(router: ModelRelayRouter, chain: list[dict[str, str]]) -> None:
    if router.provider_chain != chain:
        router.replace_chain(chain)


def get_runtime_relay_router() -> tuple[BudgetGovernor, ModelRelayRouter]:
    """同一数据目录的 API 和模型调用共享熔断与审计。"""
    governor = BudgetGovernor()
    key = governor.relay_path.absolute()
    with _RUNTIME_LOCK:
        runtime = _RUNTIMES.get(key)
        if runtime is not None:
            governor, router = runtime
        try:
            chain, _ = governor.load_relay_settings()
        except StorageCorruptError:
            if runtime is not None:
                return runtime  # 显式读取策略的接口仍会报告存储错误。
            chain = []
        if runtime is None:
            router = ModelRelayRouter(chain, governor=governor, persist_circuits=True)
            runtime = _RUNTIMES[key] = (governor, router)
        else:
            _sync_chain(router, chain)
        return runtime


def sync_quota_telemetry_to_router(
    router: ModelRelayRouter | None = None, *, force: bool = False, min_interval_s: float = 60.0,
) -> dict[str, Any]:
    """探测配额并同步熔断状态，按运行时路由器节流。"""
    synced = {}
    skipped = False
    try:
        if router is None:
            _, router = get_runtime_relay_router()
        with _QUOTA_SYNC_LOCK:
            now = time.monotonic()
            last_sync = _QUOTA_SYNC_TIMES.get(router)
            skipped = not force and last_sync is not None and now - last_sync < min_interval_s
            if not skipped:
                _QUOTA_SYNC_TIMES[router] = now
        if not skipped:
            synced = quota_command_center.sync_telemetry_to_relay_router(router=router)
    except Exception:
        logger.debug("无法同步配额遥测到接力路由", exc_info=True)
    result = {
        "skipped": skipped,
        "synced": synced,
        "circuit_states": router.circuit_states() if router is not None else {},
    }
    if not skipped:
        result["synced_at"] = time.time()
    return result


class _QuotaTelemetrySyncThread(threading.Thread):
    def __init__(self, router: ModelRelayRouter, interval_s: float) -> None:
        super().__init__(name="quota-telemetry-sync", daemon=True)
        self.router = router
        self.interval_s = interval_s
        self.stop_event = threading.Event()

    def run(self) -> None:
        delay = _QUOTA_SYNC_START_DELAY_S
        while not self.stop_event.wait(delay):
            sync_quota_telemetry_to_router(self.router, force=False)
            delay = self.interval_s

    def stop(self) -> None:
        self.stop_event.set()
        self.join(timeout=1.0)


def start_quota_telemetry_sync(
    router: ModelRelayRouter, interval_s: float = 180.0,
) -> _QuotaTelemetrySyncThread:
    worker = _QuotaTelemetrySyncThread(router, interval_s)
    worker.start()
    return worker


class _BudgetRelayRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request: Request):
            try:
                return await handler(request)
            except RequestValidationError as exc:
                # 原始输入可能含有 1e999 解码得到的 inf，无法放进 JSON 响应。
                details = [{key: error[key] for key in ("loc", "msg", "type")} for error in exc.errors()]
                raise HTTPException(422, details) from exc

        return handle


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RelayCandidate(_Request):
    provider: str
    model: str = ""


class RelayPolicyRequest(_Request):
    provider_chain: list[RelayCandidate]
    provider_quotas: list[ProviderQuota]

    @field_validator("provider_quotas", mode="before")
    @classmethod
    def check_quota_numbers(cls, value: Any) -> Any:
        for row in value if isinstance(value, list) else []:
            _require_raw_ints(row, "cycle_total_tokens", "used_tokens")
            _require_raw_reals(row, "cost_per_1m_input", "cost_per_1m_output")
        return value


def _require_raw_ints(value: Any, *keys: str) -> None:
    if isinstance(value, dict):
        for key in keys:
            if value.get(key) is not None and type(value[key]) is not int:
                raise ValueError(f"{key} 须为整数")


def _require_raw_reals(value: Any, *keys: str) -> None:
    if isinstance(value, dict):
        for key in keys:
            if value.get(key) is not None and type(value[key]) not in (int, float):
                raise ValueError(f"{key} 须为数值")


def parse_budget_policy(value: Any) -> BudgetPolicy:
    """在 Pydantic 类型转换前用预算契约校验原始 JSON 值。"""
    if not isinstance(value, dict):
        raise ValueError("预算策略须为 JSON 对象")
    try:
        return BudgetPolicy(**value)
    except (TypeError, OverflowError, OSError) as exc:
        raise ValueError("预算策略字段无效") from exc


class BudgetEvaluateRequest(_Request):
    policy: BudgetPolicy
    provider_kind: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    spent_tokens: _Tokens = 0
    provider_remaining_tokens: _Tokens | None = None
    now_ts: float | None = Field(default=None, strict=True, allow_inf_nan=False)
    elapsed_s: float = Field(default=0, ge=0, strict=True, allow_inf_nan=False)
    stagnant_rounds: _Tokens = 0

    @field_validator("policy", mode="before")
    @classmethod
    def check_policy_numbers(cls, value: Any) -> Any:
        _require_raw_ints(value, "max_tokens_total", "max_stagnant_rounds")
        _require_raw_reals(value, "max_quota_ratio", "landing_reserve_ratio")
        return value


class HandoffContext(_Request):
    goal: str = ""
    frozen_redlines: list[str] = Field(default_factory=list)
    completed_facts: list[str] = Field(default_factory=list)
    failed_attempts: list[str] = Field(default_factory=list)
    open_queue: list[str] = Field(default_factory=list)
    exact_next_action: str = ""


class RelaySimulateRequest(_Request):
    role: Role = "orchestrator"
    provider_chain: list[RelayCandidate] | None = None
    fail_provider: str | None = None
    error_text: str = ""
    status_code: int | None = Field(default=None, strict=True, ge=100, le=599)
    handoff_context: HandoffContext = Field(default_factory=HandoffContext)


def _quota_view(quotas: list[ProviderQuota], now: float) -> list[dict[str, Any]]:
    return [
        dict(asdict(quota), remaining_tokens=quota.remaining_tokens, reset_due=quota.reset_due(now))
        for quota in quotas
    ]


def _request_chain(candidates: list[RelayCandidate]) -> list[dict[str, str]]:
    try:
        return normalize_provider_chain(candidate.model_dump() for candidate in candidates)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


class _SimulatedFault(RuntimeError):
    def __init__(self, text: str, status_code: int | None) -> None:
        super().__init__(text)
        self.status_code = status_code


def register_budget_relay_routes(app: FastAPI) -> None:
    """注册路由并提供同一应用实例内的实时熔断状态。"""
    governor, router = get_runtime_relay_router()
    routes = APIRouter(route_class=_BudgetRelayRoute)

    def load_settings() -> tuple[list[dict[str, str]], list[ProviderQuota]]:
        try:
            return governor.load_relay_settings()
        except StorageCorruptError as exc:
            raise HTTPException(503, "无法读取本地接力策略或额度池") from exc

    app.state.budget_governor = governor
    app.state.budget_relay_router = router
    lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def quota_sync_lifespan(application):
        async with lifespan(application) as state:
            worker = None
            if os.environ.get("RA_DISABLE_QUOTA_SYNC") != "1" and "PYTEST_CURRENT_TEST" not in os.environ:
                worker = start_quota_telemetry_sync(router)
            try:
                yield state
            finally:
                if worker is not None:
                    worker.stop()

    app.router.lifespan_context = quota_sync_lifespan

    @routes.post(f"{_PREFIX}/relay/sync-telemetry", dependencies=[Depends(_local)])
    def sync_relay_telemetry() -> dict:
        return {"status": "ok", **sync_quota_telemetry_to_router(router, force=True)}

    def policy_view(chain: list[dict[str, str]], quotas: list[ProviderQuota], now: float) -> dict:
        return {
            "provider_chain": chain,
            "circuit_states": router.circuit_states(),
            "provider_quotas": _quota_view(quotas, now),
        }

    @routes.get(f"{_PREFIX}/relay-policy")
    def get_relay_policy() -> dict:
        with _RUNTIME_LOCK:
            chain, quotas = load_settings()
            _sync_chain(router, chain)
            return policy_view(chain, quotas, time.time())

    @routes.put(f"{_PREFIX}/relay-policy")
    def put_relay_policy(body: RelayPolicyRequest) -> dict:
        chain = _request_chain(body.provider_chain)
        quotas = body.provider_quotas
        if len({quota.provider for quota in quotas}) != len(quotas):
            raise HTTPException(422, "provider_quotas 中存在重复提供方")
        with _RUNTIME_LOCK:
            try:
                governor.save_relay_settings(chain, quotas)
            except (OSError, StorageCorruptError, UnicodeError) as exc:
                raise HTTPException(503, "无法保存本地接力策略或额度池") from exc
            _sync_chain(router, chain)
            return policy_view(chain, quotas, time.time())

    @routes.get(f"{_PREFIX}/budget/policy")
    def get_budget_policy() -> dict:
        try:
            policy = governor.load_budget_policy()
        except StorageCorruptError as exc:
            raise HTTPException(503, "无法读取本地预算策略") from exc
        return {"status": "ok", "active_budget_policy": asdict(policy)}

    @routes.put(f"{_PREFIX}/budget/policy")
    def put_budget_policy(body: Annotated[BudgetPolicy, BeforeValidator(parse_budget_policy)]) -> dict:
        try:
            saved = governor.save_budget_policy(body)
        except (OSError, StorageCorruptError, UnicodeError) as exc:
            raise HTTPException(503, "无法保存本地预算策略") from exc
        return {"status": "ok", "active_budget_policy": asdict(saved)}

    @routes.get(f"{_PREFIX}/budget/status")
    def get_budget_status() -> dict:
        now = time.time()
        policy = get_relay_policy()
        circuits = {
            provider: {
                **state,
                "remaining_s": max(0, int(round(float(state["tripped_until"]) - now)))
                if state.get("tripped_until_iso") and state.get("tripped_until") else 0,
            }
            for provider, state in policy["circuit_states"].items()
        }
        quotas = {quota["provider"]: quota for quota in policy["provider_quotas"]}
        providers = dict.fromkeys(
            [entry["provider"] for entry in policy["provider_chain"]]
            + list(quotas)
            + list(circuits)
        )
        health = {}
        for provider in providers:
            quota = quotas.get(provider)
            cooling = bool(circuits.get(provider, {}).get("tripped_until_iso"))
            if quota is None or quota["reset_due"]:
                state = "unknown"
            else:
                state = "available" if quota["remaining_tokens"] else "exhausted"
            health[provider] = {"quota_state": state, "circuit_open": cooling}
        return dict(
            policy,
            circuit_states=circuits,
            rolling_windows=router.window_states(),
            health=health,
            active_budget_policy=get_budget_policy()["active_budget_policy"],
            relay_audit=router.audit_log[-25:],
        )

    @routes.post(f"{_PREFIX}/budget/evaluate")
    def evaluate_budget(body: BudgetEvaluateRequest) -> dict:
        try:
            return governor.evaluate(
                body.policy, provider_kind=body.provider_kind, spent_tokens=body.spent_tokens,
                provider_remaining_tokens=body.provider_remaining_tokens, now_ts=body.now_ts,
                elapsed_s=body.elapsed_s, stagnant_rounds=body.stagnant_rounds,
            )
        except StorageCorruptError as exc:
            raise HTTPException(503, "无法读取本地预算额度") from exc

    @routes.post(f"{_PREFIX}/relay/simulate")
    def simulate_relay(body: RelaySimulateRequest) -> dict:
        if body.provider_chain is None:
            with _RUNTIME_LOCK:
                chain, _ = load_settings()
        else:
            chain = _request_chain(body.provider_chain)
        simulate_failure = bool(body.error_text or body.status_code is not None)
        fail_provider = body.fail_provider.strip().lower() if body.fail_provider is not None else None
        if fail_provider is not None and not any(entry["provider"] == fail_provider for entry in chain):
            raise HTTPException(422, "fail_provider 须在接力链中")
        if fail_provider is None and chain:
            fail_provider = chain[0]["provider"]
        attempts = []

        def fake_call(provider: str, model: str, packet: dict | None) -> dict:
            attempts.append({"provider": provider, "model": model, "handoff_packet": packet})
            if simulate_failure and provider == fail_provider:
                raise _SimulatedFault(body.error_text, body.status_code)
            return {"provider": provider, "model": model, "simulated": True}

        simulation = ModelRelayRouter(chain, governor=governor).execute_with_relay(
            fake_call, role=body.role, handoff_context=body.handoff_context.model_dump(),
            record_successful_use=False,
        )
        return dict(simulation, simulated=True, attempts=attempts)

    app.include_router(routes)
