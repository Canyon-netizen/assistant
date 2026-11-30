"""本地接力链、提供方额度、预算评估与无模型调用的模拟接口。"""
from __future__ import annotations

import threading
import time
from dataclasses import asdict
from typing import Annotated, Any

from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from core.budget_governor import (
    BudgetGovernor, BudgetPolicy, ProviderQuota, Role, StorageCorruptError, normalize_provider_chain,
)
from core.model_relay import ModelRelayRouter

_PREFIX = "/api/runtime"
_Tokens = Annotated[int, Field(strict=True, ge=0)]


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
    governor = BudgetGovernor()
    lock = threading.Lock()
    routes = APIRouter(route_class=_BudgetRelayRoute)

    def load_settings() -> tuple[list[dict[str, str]], list[ProviderQuota]]:
        try:
            return governor.load_relay_settings()
        except StorageCorruptError as exc:
            raise HTTPException(503, "无法读取本地接力策略或额度池") from exc

    try:
        initial_chain, _ = governor.load_relay_settings()
    except StorageCorruptError:
        initial_chain = []  # 读取失败通过接口报告，应用仍可启动。
    router = ModelRelayRouter(initial_chain, governor=governor)
    app.state.budget_relay_router = router

    def policy_view(chain: list[dict[str, str]], quotas: list[ProviderQuota], now: float) -> dict:
        return {
            "provider_chain": chain,
            "circuit_states": router.circuit_states(),
            "provider_quotas": _quota_view(quotas, now),
        }

    @routes.get(f"{_PREFIX}/relay-policy")
    def get_relay_policy() -> dict:
        with lock:
            chain, quotas = load_settings()
            router.replace_chain(chain)
            return policy_view(chain, quotas, time.time())

    @routes.put(f"{_PREFIX}/relay-policy")
    def put_relay_policy(body: RelayPolicyRequest) -> dict:
        chain = _request_chain(body.provider_chain)
        quotas = body.provider_quotas
        if len({quota.provider for quota in quotas}) != len(quotas):
            raise HTTPException(422, "provider_quotas 中存在重复提供方")
        with lock:
            try:
                governor.save_relay_settings(chain, quotas)
            except OSError as exc:
                raise HTTPException(503, "无法保存本地接力策略或额度池") from exc
            router.replace_chain(chain)
            return policy_view(chain, quotas, time.time())

    @routes.get(f"{_PREFIX}/budget/status")
    def get_budget_status() -> dict:
        policy = get_relay_policy()
        quotas = {quota["provider"]: quota for quota in policy["provider_quotas"]}
        providers = dict.fromkeys(
            [entry["provider"] for entry in policy["provider_chain"]] + list(quotas)
        )
        health = {}
        for provider in providers:
            quota = quotas.get(provider)
            cooling = bool(policy["circuit_states"].get(provider, {}).get("tripped_until_iso"))
            if quota is None or quota["reset_due"]:
                state = "unknown"
            else:
                state = "available" if quota["remaining_tokens"] else "exhausted"
            health[provider] = {"quota_state": state, "circuit_open": cooling}
        return dict(policy, health=health)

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
            with lock:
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
        )
        return dict(simulation, simulated=True, attempts=attempts)

    app.include_router(routes)
