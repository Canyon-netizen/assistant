"""在实际模型调用边界执行预算控制、接力和用量记账。"""
from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import closing, suppress
from copy import deepcopy
from inspect import Parameter, signature
from threading import Lock
from typing import Any

from core import cli_agents, usage_analytics
from core.async_stream import StreamStopped
from core.budget_governor import (
    BudgetGovernor, BudgetPolicy, Role, StorageCorruptError, evaluate_step_controls,
    normalize_provider_chain,
)
from core.model_relay import ModelRelayRouter, classify_relay_error

_LOG = logging.getLogger(__name__)
_LANDING_PROMPT = "当前已进入预算收尾阶段，请直接收敛核心结论与可验证产物，不再展开新分支探索。"
_LANDING_MAX_TOKENS = 2048
_LANDING_STOP = "当前候选模型无法限制收尾请求的输出或思考，请保存检查点并整理已有成果。"
_SECRET_PATTERN = re.compile(
    r"\bsk-[A-Za-z0-9_-]{4,}|\bBearer[ \t]+[A-Za-z0-9._~+/=-]+"
    r"|(?<![\w-])(?:[\w-]*[_-])?(?:api[ _-]?key|access[ _-]?token|refresh[ _-]?token|"
    r"id[ _-]?token|session[ _-]?token|auth[ _-]?token|token|client[ _-]?secret|secret|password|"
    r"passwd|authorization|(?:secret[ _-]?)?access[ _-]?key|session[ _-]?cookie|cookie)[\"']?[ \t]*[:=][ \t]*"
    r"(?:\"(?:[^\"\\\r\n]|\\.)*\"|'(?:[^'\\\r\n]|\\.)*'|"
    r"(?:(?:Bearer|Basic)[ \t]+)?[^\s\"'`&;,<>{}\[\]#]+)",
    re.IGNORECASE,
)
_PUBLIC_ERRORS = {
    "quota_exhausted": "模型服务额度已用尽",
    "rate_limited": "模型服务触发限流",
    "transient": "模型服务暂时不可用",
    "context_overflow": "模型服务的上下文长度已超限",
    "deterministic_error": "模型请求校验或执行失败",
    "handoff_redlines_too_large": "接力无法保留全部冻结约束，请保存检查点",
    "no_provider": "没有可用的接力提供方",
}


class BudgetHardStopError(RuntimeError):
    def __init__(self, budget_decision: dict):
        self.budget_decision = budget_decision
        super().__init__(budget_decision.get("reason") or "模型调用预算已耗尽，请保存检查点")


class SutFailClosedError(RuntimeError):
    def __init__(self, relay_outcome: dict):
        self.relay_outcome = dict(relay_outcome, ok=False, error_kind="sut_fail_closed",
                                  failover=False, paused_for_sut=True)
        super().__init__("SUT 当前模型不可用，按严格策略已停止调用。请保留当前模型并检查服务状态。")


class _CandidateUnavailable(ConnectionError):
    """供路由跳过无本机配置的接力候选。"""


class _LandingControlsUnavailable(_CandidateUnavailable):
    """当前候选缺少收尾所需的请求限制。"""


def redact_relay_secrets(text: str, *, known_secrets=()) -> str:
    credentials = {secret for secret in known_secrets if isinstance(secret, str) and secret.strip()
                   and secret not in {"ollama", "llama_cpp", "cli"}}
    for secret in sorted(credentials, key=len, reverse=True):
        text = text.replace(secret, "[REDACTED]")
    return _SECRET_PATTERN.sub("[REDACTED]", text)


def _handoff_context(context: dict, user: str, secrets: tuple) -> dict:
    safe = {"goal": redact_relay_secrets(user, known_secrets=secrets),
            "exact_next_action": "继续完成当前请求"}
    for key in ("goal", "exact_next_action"):
        if isinstance(value := context.get(key), str):
            safe[key] = redact_relay_secrets(value, known_secrets=secrets)
    for key in ("frozen_redlines", "completed_facts", "failed_attempts", "open_queue"):
        if isinstance(items := context.get(key), (tuple, list)):
            safe[key] = [redact_relay_secrets(item, known_secrets=secrets) for item in items if isinstance(item, str)]
    return safe


class _CallAudit:
    def __init__(self, shared):
        self.shared = shared
        self.events: list[dict] = []

    def append(self, event: dict) -> None:
        self.shared.append(event)
        self.events.append(dict(event))

    def __iter__(self):
        return iter(self.shared)


class _CallRouter(ModelRelayRouter):
    """给 M8 路由一个调用局部的候选顺序，共用原路由的熔断和审计。"""

    def __init__(self, router: ModelRelayRouter, chain: list[dict[str, str]], governor: BudgetGovernor):
        # M8 的 replace_chain 会替换熔断字典，因此这里按需读取共享字典。
        self._shared = router
        self._lock = router._lock
        self._audit = _CallAudit(router._audit)
        self._governor = governor
        self._chain = chain
        self.landing_skips: set[str] = set()

    @property
    def _circuits(self):
        return self._shared._circuits

    @property
    def handoffs(self) -> list[dict]:
        return self._audit.events

    def _record_failure(self, provider, fault, monotonic_fn, wall_now):
        # 收尾能力不足属于本轮策略选择，不能作为提供方故障写入熔断状态。
        if provider not in self.landing_skips:
            super()._record_failure(provider, fault, monotonic_fn, wall_now)


def _estimate(text: str) -> int:
    return (len(text.encode("utf-8", errors="replace")) + 3) // 4


def _token_count(data: Mapping, *keys: str) -> int | None:
    for key in keys:
        count = data.get(key)
        if type(count) is int and count >= 0:
            return count
    return None


def _usage(result: Mapping, system: str, user: str, *, estimate: bool) -> tuple[int, int, int, int, str]:
    raw = result.get("usage")
    if not isinstance(raw, Mapping):
        raw = result
    prompt = _token_count(raw, "input_tokens", "prompt_tokens")
    output = _token_count(raw, "output_tokens", "completion_tokens")
    thinking = _token_count(raw, "thinking_tokens", "reasoning_tokens")
    nested_thinking = None
    for key in ("completion_tokens_details", "output_tokens_details"):
        if isinstance(details := raw.get(key), Mapping):
            nested_thinking = _token_count(details, "reasoning_tokens")
            if nested_thinking is not None:
                break
    if nested_thinking is not None:
        thinking = min(nested_thinking, output) if output is not None else nested_thinking
        if output is not None:
            output -= thinking
    total = _token_count(raw, "total_tokens")
    source = raw.get("source", "exact_api")
    if source not in ("exact_api", "exact_cli_json", "estimated"):
        source = "exact_api"
    if total is not None:
        # 总量是记账依据。上游只报告总量时，把未拆分的部分计入输出。
        prompt = min(prompt or 0, total)
        thinking = min(thinking or 0, total - prompt)
        return total, prompt, total - prompt - thinking, thinking, source
    if any(count is not None for count in (prompt, output, thinking)):
        prompt, output, thinking = prompt or 0, output or 0, thinking or 0
        return prompt + output + thinking, prompt, output, thinking, source
    if not estimate:
        return 0, 0, 0, 0, "estimated"
    prompt = _estimate(system) + _estimate(user)
    output = _estimate(str(result.get("text") or ""))
    thinking = _estimate(str(result.get("thinking") or ""))
    return prompt + output + thinking, prompt, output, thinking, "estimated"


def _invoke(method, system: str, user: str, options: dict):
    """按签名过滤可选参数，避免一次付费调用抛 TypeError 后重复请求。"""
    try:
        sig = signature(method)
    except (TypeError, ValueError):
        return method(system, user, **options)
    if not any(p.kind == Parameter.VAR_KEYWORD for p in sig.parameters.values()):
        options = {key: value for key, value in options.items() if key in sig.parameters}
    try:
        sig.bind(system, user, **options)
    except TypeError:
        if "system" in sig.parameters and "user" in sig.parameters:
            return method(system=system, user=user, **options)
        prompt = "\n\n".join(filter(None, (system, user)))
        return method(prompt, **options)
    return method(system, user, **options)


def _candidate_method(client, stream_methods):
    for name in (*stream_methods, "chat_full", "chat"):
        if callable(method := getattr(client, name, None)):
            return method, name in stream_methods
    raise _CandidateUnavailable("接力提供方缺少可调用的模型接口")


def _supports_landing(client, method) -> bool:
    support = getattr(client, "supports_budget_controls", None)
    if isinstance(client, cli_agents.CLIAgentClient) or support is False:
        return False
    try:
        params = signature(method).parameters
    except (TypeError, ValueError):
        return support is True
    accepted = {name for name, param in params.items() if param.kind != Parameter.POSITIONAL_ONLY}
    return any(param.kind == Parameter.VAR_KEYWORD for param in params.values()) or (
        "max_tokens" in accepted and bool({"thinking", "reasoning_effort"} & accepted)
    )


def _limited_options(options: dict, controls: dict, client: Any) -> dict:
    limited = dict(options)
    ceiling = limited.get("max_tokens")
    if ceiling is None:
        ceiling = getattr(client, "max_tokens", None)
    maximum = controls["max_tokens"]
    if controls["final_only"]:
        maximum = min(maximum, _LANDING_MAX_TOKENS)
    if type(ceiling) is int and ceiling > 0:
        maximum = min(maximum, ceiling)
    limited["max_tokens"] = maximum

    if controls["thinking"] is False:
        limited.update(thinking=False, reasoning_effort="low")
        limited.pop("reasoning_budget_tokens", None)
    elif (controls["reasoning_effort"] == "medium" and limited.get("thinking") is not False
          and limited.get("reasoning_effort") not in ("none", "minimal", "low")):
        limited["reasoning_effort"] = "medium"
    if "reasoning_budget_tokens" in limited and limited["reasoning_budget_tokens"] is not None:
        limited["reasoning_budget_tokens"] = min(
            limited["reasoning_budget_tokens"], controls["thinking_budget_tokens"], max(0, maximum - 1),
        )
    if isinstance(client, cli_agents.CLIAgentClient):
        limited["track_usage"] = False
    return limited


def _public_error(kind: str, error: Exception | None = None) -> RuntimeError:
    if isinstance(error, _CandidateUnavailable) and kind == "transient":
        return RuntimeError(str(error))
    status = getattr(error, "status_code", None) or getattr(error, "code", None)
    cause = getattr(error, "__cause__", None)
    if status is None and cause is not None:
        status = getattr(cause, "code", None)
    if type(status) is int and 100 <= status <= 599:
        return RuntimeError(f"HTTP {status} @ 模型服务")
    return RuntimeError(_PUBLIC_ERRORS.get(kind, "模型调用失败，请检查当前模型服务"))


class RelayBudgetLLMClient:
    """跨调用累计任务用量。收尾只调用能约束输出和思考的模型，否则保存检查点。"""

    supports_stream_control = True
    records_usage = True

    def __init__(
        self,
        primary_client: Any,
        primary_provider: str,
        primary_model: str,
        router: ModelRelayRouter,
        governor: BudgetGovernor,
        budget_policy: BudgetPolicy | None = None,
        role: Role = "orchestrator",
        client_factory: Callable[[str, str], Any] | None = None,
        handoff_context: dict | None = None,
        on_event: Callable[[dict], None] | None = None,
    ):
        # 未配置模型名时仍保留主提供方身份，让备用方生成可审计的接力包。
        if (primary_client is None and primary_provider.strip() and not primary_model.strip()
                and not cli_agents.is_cli_agent_provider(primary_provider)):
            primary = {"provider": primary_provider.strip().lower(), "model": ""}
        else:
            primary, = normalize_provider_chain([{"provider": primary_provider, "model": primary_model}])
        self.primary_provider, self.primary_model = primary["provider"], primary["model"]
        self.router, self.governor = router, governor
        self.policy = budget_policy or BudgetPolicy()
        if role not in ("orchestrator", "sut"):
            raise ValueError("role 无效")
        self.role = "sut" if self.policy.role == "sut" else role
        self._clients = {(self.primary_provider, self.primary_model): primary_client}
        self._factory = client_factory or self._default_client
        self._context = dict(handoff_context or {})
        self._on_event = on_event
        self._last_emitted: dict | None = None
        self._call_lock = Lock()
        self._state_lock = Lock()
        self._starting_quota: int | None = None
        self._quota_captured = False
        self._last_text: str | None = None
        self._active_client = primary_client
        self.active_provider, self.active_model = self.primary_provider, self.primary_model
        self.spent_tokens = self.stagnant_rounds = 0
        self.started_monotonic = time.monotonic()
        self.relay_events: list[dict] = []
        self.last_budget_decision: dict | None = None

    @property
    def model(self) -> str:
        return self.active_model

    @property
    def _runtime_provider(self) -> str:
        return self.active_provider

    def __getattr__(self, name: str):
        # 供生成留档和运行时监控读取实际候选的连接元数据。
        if name in {"api_key", "base_url", "_runtime_status_key"}:
            return getattr(self._active_client, name)
        raise AttributeError(name)

    def _default_client(self, provider: str, model: str):
        if provider == self.primary_provider:
            raise _CandidateUnavailable("当前提供方缺少可用的模型连接配置")
        if cli_agents.is_cli_agent_provider(provider):
            if not cli_agents.find_agent_binary(provider):
                raise _CandidateUnavailable("接力所需的本地 CLI Agent 尚未安装")
            return cli_agents.CLIAgentClient(provider=provider, model=model)
        raise _CandidateUnavailable("接力提供方缺少本机模型连接配置")

    def _client(self, provider: str, model: str):
        key = provider, model
        client = self._clients.get(key)
        if client is None:
            client = self._factory(provider, model)
            if client is None:
                raise _CandidateUnavailable("接力提供方缺少可用的模型客户端")
            self._clients[key] = client
        return client

    def snapshot(self) -> dict:
        with self._state_lock:
            return {
                "active_provider": self.active_provider,
                "active_model": self.active_model,
                "spent_tokens": self.spent_tokens,
                "budget_state": deepcopy(self.last_budget_decision),
                "relay_events": deepcopy(self.relay_events),
                "role": self.role,
            }

    def _emit(self) -> None:
        if self._on_event is not None:
            snapshot = self.snapshot()
            if snapshot == self._last_emitted:
                return
            self._last_emitted = deepcopy(snapshot)
            try:
                self._on_event(snapshot)
            except Exception:
                _LOG.debug("预算状态回调失败", exc_info=True)

    def _record(self, provider, model, system, user, result, started, status="ok") -> None:
        total, prompt, output, thinking, source = _usage(
            result, system, user, estimate=status == "ok" or bool(result.get("text") or result.get("thinking")),
        )
        with self._state_lock:
            self.spent_tokens += total
            if status == "ok":
                text = str(result.get("text") or "").strip()
                self.stagnant_rounds = self.stagnant_rounds + 1 if not text or text == self._last_text else 0
                self._last_text = text or self._last_text
        if total > 0:
            with suppress(Exception):
                self.governor.record_provider_usage(provider, total)
        with suppress(Exception):
            usage_analytics.record_usage(
                caller_agent=self._context.get("caller_agent", "workflow"),
                software_runtime=provider, model_name=model, project_id=self._context.get("project_id", ""),
                task_type=self._context.get("task_type", "workflow"), input_tokens=prompt,
                output_tokens=output, thinking_tokens=thinking, usage_source=source,
                latency_ms=(time.monotonic() - started) * 1000, status=status,
            )

    def _remaining_quota(self, provider: str) -> int | None:
        now = time.time()
        with suppress(StorageCorruptError):
            return next((quota.remaining_tokens for quota in self.governor.load_quota_pool()
                         if quota.provider == provider and not quota.reset_due(now)), None)
        return None

    def _budget_state(self) -> dict:
        if not self._quota_captured:
            if self.policy.mode != "standard":
                self._starting_quota = self._remaining_quota(self.primary_provider)
            self._quota_captured = True
        return {
            "provider_remaining_tokens": self._starting_quota,
            "spent_tokens": self.spent_tokens,
            "elapsed_s": time.monotonic() - self.started_monotonic,
            "stagnant_rounds": self.stagnant_rounds,
        }

    def _execute(self, invoke, system: str, user: str, options: dict, *, stream_methods=()):
        control = options.get("stream_control")
        if control is not None:
            control.check()
        state = self._budget_state()
        decision = evaluate_step_controls(self.policy, provider_kind=self.primary_provider, **state)
        with self._state_lock:
            self.last_budget_decision = decision
        self._emit()
        if decision["stage"] == "HARD_STOP":
            raise BudgetHardStopError(decision)

        chain = [{"provider": self.primary_provider, "model": self.primary_model}]
        chain.extend(entry for entry in self.router.provider_chain if entry["provider"] != self.primary_provider)
        router = _CallRouter(self.router, chain, self.governor)
        last_error = None
        landing_error = None
        landing_attempted = False
        updated_decision = None
        published_handoffs = 0
        secrets = tuple(getattr(client, "api_key", None) for client in self._clients.values())

        def call(provider, model, packet, controls=None):
            nonlocal last_error, landing_error, landing_attempted, updated_decision, published_handoffs
            last_error = None
            try:
                if control is not None:
                    control.check()
                if self.spent_tokens != state["spent_tokens"]:
                    # 失败的请求也可能报告用量，接手前需重新执行硬停和收尾判断。
                    updated_decision = evaluate_step_controls(
                        self.policy, provider_kind=provider, provider_available_tokens=self._remaining_quota(provider),
                        **self._budget_state(),
                    )
                    if updated_decision["stage"] == "HARD_STOP":
                        raise BudgetHardStopError(updated_decision)
                    controls = updated_decision["controls"]
                client = self._client(provider, model)
                method, native_stream = _candidate_method(client, stream_methods)
                landing = bool(controls and controls["final_only"])
                if landing and not _supports_landing(client, method):
                    router.landing_skips.add(provider)
                    raise _LandingControlsUnavailable(_LANDING_STOP)
                with self._state_lock:
                    self.active_provider, self.active_model, self._active_client = provider, model, client
                    self.relay_events.extend(router.handoffs[published_handoffs:])
                    published_handoffs = len(router.handoffs)
                    if controls is not None:
                        self.last_budget_decision = updated_decision or dict(decision, controls=controls)
                self._emit()
                prompt, task = system, user
                if provider != self.primary_provider:
                    backup_secrets = (*secrets, getattr(client, "api_key", None))
                    task = redact_relay_secrets(user, known_secrets=backup_secrets)
                    prompt = redact_relay_secrets(system, known_secrets=backup_secrets)
                    if packet and packet.get("markdown"):
                        markdown = redact_relay_secrets(packet["markdown"], known_secrets=backup_secrets)
                        prompt = "\n\n".join(filter(None, (markdown, prompt)))
                if landing:
                    prompt = "\n\n".join(filter(None, (prompt, _LANDING_PROMPT)))
                request = _limited_options(options, controls, client) if controls else options
                landing_attempted |= landing
                try:
                    return invoke(client, method, native_stream, provider, model, prompt, task, request)
                except Exception as exc:
                    if landing:
                        landing_error = exc
                    raise
            except Exception as exc:
                last_error = exc
                raise

        outcome = router.execute_with_relay(
            call, role=self.role, budget_policy=self.policy,
            handoff_context=dict(_handoff_context(self._context, user, secrets), budget_state=state),
        )
        final_decision = updated_decision or outcome.get("budget", decision)
        if (not outcome["ok"] and not isinstance(last_error, StreamStopped)
                and final_decision["stage"] == "LANDING" and not landing_attempted):
            final_decision = evaluate_step_controls(
                self.policy, provider_kind=self.primary_provider, provider_available_tokens=0, **self._budget_state(),
            )
            final_decision["reason"] = final_decision["checkpoint"]["reason"] = _LANDING_STOP
        with self._state_lock:
            self.last_budget_decision = final_decision
            self.relay_events.extend(outcome["handoff_events"][published_handoffs:])
            if outcome["ok"]:
                self.active_provider, self.active_model = outcome["active_provider"], outcome["active_model"]
        self._emit()
        if outcome["ok"]:
            return outcome["result"], router
        if isinstance(last_error, StreamStopped):
            raise last_error
        kind = outcome.get("error_kind", "")
        if self.last_budget_decision["stage"] == "HARD_STOP" or kind in ("budget_exhausted", "budget_hard_stop"):
            raise BudgetHardStopError(self.last_budget_decision)
        if outcome.get("paused_for_sut_integrity") or outcome.get("paused_for_sut") or kind == "sut_fail_closed":
            raise SutFailClosedError(outcome)
        if isinstance(last_error, _LandingControlsUnavailable) and landing_error is not None:
            last_error = landing_error
            kind = classify_relay_error(str(last_error), exc=last_error)["error_kind"]
        raise _public_error(kind, last_error) from None

    def _chat_candidate(self, client, method, _stream, provider, model, system, user, options) -> dict:
        started = time.monotonic()
        previous_usage = getattr(client, "_last_usage", None)
        previous_counts = dict(previous_usage) if isinstance(previous_usage, Mapping) else None
        try:
            raw = _invoke(method, system, user, options)
        except StreamStopped:
            raise
        except Exception as exc:
            self._record(provider, model, system, user, {"usage": getattr(exc, "usage", None)}, started, status="error")
            raise
        result = dict(raw) if isinstance(raw, Mapping) else {"text": raw or ""}
        reported = getattr(client, "_last_usage", None)
        if (not result.get("usage") and isinstance(reported, Mapping)
                and (reported is not previous_usage or reported != previous_counts)):
            result["usage"] = dict(reported)
        self._record(provider, model, system, user, result, started)
        return result

    def chat_full(self, system: str, user: str, temperature: float = 0.0, **kwargs) -> dict:
        with self._call_lock:
            result, _ = self._execute(self._chat_candidate, system, user, dict(kwargs, temperature=temperature))
            return result

    def chat(self, system: str, user: str, temperature: float = 0.0, **kwargs) -> str:
        return self.chat_full(system, user, temperature, **kwargs).get("text") or ""

    def _stream(self, system: str, user: str, options: dict, *, native_stream: bool) -> Iterator:
        def candidate(client, method, streamed, provider, model, prompt, user, request):
            if not streamed:
                result = self._chat_candidate(client, method, streamed, provider, model, prompt, user, request)
                return iter((dict(result, done=True, completion_observed=True),))

            def measured():
                started = time.monotonic()
                text, thinking, usage = [], [], {}
                recorded = False
                status = "cancelled"

                def record():
                    self._record(provider, model, prompt, user, {
                        "text": "".join(text), "thinking": "".join(thinking), "usage": usage,
                    }, started, status)

                try:
                    for item in _invoke(method, prompt, user, request):
                        if isinstance(item, Mapping):
                            if item.get("text"):
                                text.append(str(item["text"]))
                            if item.get("thinking"):
                                thinking.append(str(item["thinking"]))
                            usage = item.get("usage") or usage
                            if item.get("done"):
                                status = "error" if item.get("completion_observed") is False else "ok"
                                if item.get("stop_reason") == "cancelled":
                                    status = "cancelled"
                                recorded = True
                                record()
                                yield item
                                return
                        elif isinstance(item, str):
                            text.append(item)
                        yield item
                    status = "ok" if text or thinking else "error"
                except StreamStopped:
                    raise
                except Exception as exc:
                    usage = getattr(exc, "usage", None) or usage
                    status = "error"
                    raise
                finally:
                    if not recorded and (text or thinking or usage or status == "error"):
                        record()

            # 在发布正文前先试读。已经向调用方交付增量后，不再换模型拼接答案。
            stream = measured()
            metadata = None
            for item in stream:
                if isinstance(item, Mapping) and not (item.get("text") or item.get("thinking") or item.get("done")):
                    metadata = item
                    continue

                def remainder():
                    try:
                        if metadata is not None:
                            yield metadata
                        yield item
                        yield from stream
                    finally:
                        stream.close()

                return remainder()
            return iter(({"text": "", "done": True, "completion_observed": False},))

        with self._call_lock:
            method_order = ("stream", "iter_chat_full") if native_stream else ("iter_chat_full", "stream")
            stream, router = self._execute(candidate, system, user, options, stream_methods=method_order)
            try:
                yield from stream
            except StreamStopped:
                raise
            except Exception as exc:
                fault = classify_relay_error(str(exc), exc=exc)
                if fault["failover"]:
                    router._record_failure(self.active_provider, fault, time.monotonic, time.time())
                    if self.role == "sut":
                        raise SutFailClosedError(dict(
                            fault, active_provider=self.active_provider, active_model=self.active_model,
                        )) from None
                raise _public_error(fault["error_kind"], exc) from None
            finally:
                self._emit()

    def iter_chat_full(self, system: str, user: str, temperature: float = 0.0, **kwargs) -> Iterator[dict]:
        plain = False
        with closing(self._stream(system, user, dict(kwargs, temperature=temperature), native_stream=False)) as stream:
            for item in stream:
                if isinstance(item, str):
                    plain = True
                    yield {"text": item}
                else:
                    yield item
        if plain:
            yield {"done": True, "completion_observed": True}

    def stream(self, system: str, user: str, temperature: float = 0.0, **kwargs) -> Iterator:
        yield from self._stream(system, user, dict(kwargs, temperature=temperature), native_stream=True)
