"""执行器的静态契约、动态探测与工作区工具循环。"""
from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import inspect
import json
import math
import os
import queue
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import time
from typing import Any, Callable, Literal

from core import cli_agents, custom_cli
from core.file_io import atomic_json_write
from core.paths import data_root
from core.runtime_relay_client import redact_relay_secrets


class _Serializable:
    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class IsolationProfile(_Serializable):
    fs_boundary: Literal['none', 'readonly_tools', 'workdir_sandbox', 'container']
    network_boundary: Literal['unrestricted', 'restricted', 'none']
    process_boundary: Literal['none', 'process_group']
    enforcement: Literal['os_sandbox', 'cli_flags', 'in_process_tools', 'none']
    verified_enforced: bool = True

    def satisfies(self, *, require_workdir_isolation: bool = True, allow_write: bool = False) -> bool:
        if not require_workdir_isolation:
            return True
        if not self.verified_enforced or self.enforcement == 'none':
            return False
        return self.fs_boundary in ('workdir_sandbox', 'container') or (
            not allow_write and self.fs_boundary == 'readonly_tools'
        )


@dataclass(frozen=True)
class ExecutorCapabilities(_Serializable):
    executor_id: str
    kind: Literal['api', 'cli', 'custom_cli']
    label: str
    description: str = ''
    supports_write: bool = False
    supports_streaming: bool = False
    supports_tools: bool = False
    supports_workspace_files: bool = True
    isolation: IsolationProfile = IsolationProfile('none', 'unrestricted', 'none', 'none', False)
    declared_isolation: IsolationProfile | None = None
    non_transferable_state: tuple[str, ...] = ()


@dataclass(frozen=True)
class ExecutorProbeStatus(_Serializable):
    executor_id: str
    installed: bool
    available: bool
    checked_at: str
    reason: str = ''
    binary_path: str = ''
    version: str = ''
    models: tuple[str, ...] = ()


@dataclass
class ExecutionRequest:
    task: str
    workdir: str
    allow_write: bool = False
    model: str = ''
    system_prompt: str = ''
    timeout: float = 240.0
    max_tool_steps: int = 8
    handoff_prompt: str = ''
    env_overrides: dict[str, str] = field(default_factory=dict)
    cancel_event: threading.Event | None = None
    on_chunk: Callable[[str, str], None] | None = None
    on_tool_event: Callable[[dict], None] | None = None
    llm_client: Any = None
    execution_harness: Any = None
    harness_version_hash: str = ''


@dataclass
class ExecutionResult(_Serializable):
    ok: bool
    executor_id: str
    kind: str
    status: Literal['ok', 'error', 'cancelled', 'timeout']
    output: str = ''
    thinking: str = ''
    model: str = ''
    elapsed_s: float = 0.0
    workdir: str = ''
    allow_write: bool = False
    tool_events: list[dict] = field(default_factory=list)
    changed_files: list[str] = field(default_factory=list)
    usage: dict[str, Any] = field(default_factory=dict)
    error: str = ''
    stderr: str = ''
    cancelled: bool = False


def _clean(text: str, limit: int = 16000) -> str:
    text = redact_relay_secrets(str(text))
    text = re.sub(r'(?i)((?:api[_-]?key|token|password|secret)\s*[=:]\s*)[^\s,;]+', r'\1[REDACTED]', text)
    return text[:limit] + ('\n[已截断]' if len(text) > limit else '')


class WorkspaceToolSandbox:
    """只开放文件工具；不提供 shell、进程或网络工具。拒绝所有符号链接。"""
    WRITE_TOOLS = frozenset({'write_file', 'replace_in_file'})

    _skip = {'.git', '.venv', 'node_modules'}
    _limit = 1_000_000

    def __init__(self, workdir: str, allow_write: bool = False):
        self.root = Path(workdir).expanduser().resolve(strict=True)
        if not self.root.is_dir():
            raise ValueError('工作目录不存在')
        self.allow_write = allow_write
        self.changed_files: list[str] = []

    def _path(self, path: str) -> Path:
        candidate = self.root / path
        resolved = candidate.resolve()
        if not resolved.is_relative_to(self.root):
            raise ValueError('路径超出工作区')
        # 也拒绝指向工作区内的链接，避免目录遍历循环。
        for part in (candidate, *candidate.parents):
            if part == self.root:
                break
            if part.is_symlink():
                raise ValueError('不允许符号链接')
        if any(part in self._skip for part in resolved.relative_to(self.root).parts):
            raise ValueError('不允许访问内部目录')
        if resolved.exists() and not (resolved.is_file() or resolved.is_dir()):
            raise ValueError('不允许访问特殊文件')
        return resolved

    def _files(self, path: str) -> Iterator[Path]:
        target = self._path(path)
        if target.is_file():
            yield target
            return
        count = 0
        for directory, dirs, files in os.walk(target, followlinks=False):
            dirs[:] = sorted(d for d in dirs if d not in self._skip and not (Path(directory) / d).is_symlink())
            for name in sorted(files):
                count += 1
                if count > 10000:
                    return
                file = Path(directory) / name
                if not file.is_symlink() and file.is_file():
                    yield self._path(str(file))

    def list_files(self, path: str = '.', max_entries: int = 120) -> dict:
        entries = []
        for file in self._files(path):
            if len(entries) >= max(1, min(int(max_entries), 1000)):
                break
            entries.append(str(file.relative_to(self.root)))
        return {'ok': True, 'files': entries}

    def read_file(self, path: str, max_chars: int = 16000) -> dict:
        file = self._path(path)
        if not file.is_file():
            raise ValueError('目标不是普通文件')
        limit = max(1, min(int(max_chars), self._limit))
        if file.stat().st_size > self._limit:
            raise ValueError('文件超过大小限制')
        with file.open(encoding='utf-8') as stream:
            content = stream.read(limit + 1)
        if len(content) > limit:
            raise ValueError('文件超过字符限制')
        return {'ok': True, 'content': content}

    def search_text(self, pattern: str, path: str = '.', max_matches: int = 40) -> dict:
        # 限定正则为无分组、无重复量词的子集，避免不可信模式造成灾难性回溯。
        if len(pattern) > 300 or re.search(r'[(){}+*\\]', pattern):
            raise ValueError('正则仅支持字面文本、字符类、点号、问号、锚点与分支')
        regex = re.compile(pattern)
        matches = []
        for file in self._files(path):
            try:
                content = self.read_file(str(file), self._limit)['content']
            except (ValueError, OSError, UnicodeError):
                continue
            for number, line in enumerate(content.splitlines(), 1):
                if regex.search(line):
                    matches.append({'path': str(file.relative_to(self.root)), 'line': number, 'text': line[:1000]})
                    if len(matches) >= max(1, min(int(max_matches), 200)):
                        return {'ok': True, 'matches': matches}
        return {'ok': True, 'matches': matches}

    def write_file(self, path: str, content: str) -> dict:
        if not self.allow_write:
            return {'ok': False, 'error': '当前任务未授权写入工作区'}
        if not isinstance(content, str) or len(content.encode('utf-8')) > self._limit:
            raise ValueError('写入内容超过大小限制')
        file = self._path(path)
        file.parent.mkdir(parents=True, exist_ok=True)
        temp = ''
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=file.parent, delete=False) as stream:
                temp = stream.name
                stream.write(content)
            self._path(path)
            os.replace(temp, file)
        finally:
            if temp and os.path.exists(temp):
                os.unlink(temp)
        relative = str(file.relative_to(self.root))
        if relative not in self.changed_files:
            self.changed_files.append(relative)
        return {'ok': True, 'path': relative}

    def replace_in_file(self, path: str, old_text: str, new_text: str) -> dict:
        if not self.allow_write:
            return {'ok': False, 'error': '当前任务未授权写入工作区'}
        if not old_text:
            raise ValueError('待替换文本不能为空')
        content = self.read_file(path, self._limit)['content']
        if old_text not in content:
            return {'ok': False, 'error': '未找到精确匹配文本'}
        return self.write_file(path, content.replace(old_text, new_text))

    def tool_specs(self) -> list[dict]:
        definitions = {
            'list_files': ({'path': 'string', 'max_entries': 'integer'}, []),
            'read_file': ({'path': 'string', 'max_chars': 'integer'}, ['path']),
            'search_text': ({'pattern': 'string', 'path': 'string', 'max_matches': 'integer'}, ['pattern']),
            'write_file': ({'path': 'string', 'content': 'string'}, ['path', 'content']),
            'replace_in_file': ({'path': 'string', 'old_text': 'string', 'new_text': 'string'},
                                ['path', 'old_text', 'new_text']),
        }
        return [{'type': 'function', 'function': {'name': name, 'description': f'工作区工具 {name}',
                 'parameters': {'type': 'object', 'properties': {k: {'type': v} for k, v in fields.items()},
                                'required': required, 'additionalProperties': False}}}
                for name, (fields, required) in definitions.items()
                if self.allow_write or name not in ('write_file', 'replace_in_file')]

    def execute(self, name: str, arguments: dict) -> tuple[bool, str, str]:
        try:
            if name not in {'list_files', 'read_file', 'search_text', 'write_file', 'replace_in_file'}:
                raise ValueError('未知工作区工具')
            if not isinstance(arguments, dict):
                raise ValueError('工具参数必须是对象')
            result = getattr(self, name)(**arguments)
            error = _clean(result.get('error', ''))
            text = json.dumps(result, ensure_ascii=False).replace(str(self.root), '[workspace]')
            text = text.replace(str(Path.home()), '[home]')
            return result['ok'], _clean(text), error
        except (OSError, ValueError, TypeError, UnicodeError, re.error) as exc:
            error = _clean(str(exc).replace(str(self.root), '[workspace]').replace(str(Path.home()), '[home]'))
            return False, '', error


class ExecutorAdapter(ABC):
    @abstractmethod
    def capabilities(self) -> ExecutorCapabilities: ...

    @abstractmethod
    def probe(self, timeout: float = 5.0) -> ExecutorProbeStatus: ...

    @abstractmethod
    def execute(self, request: ExecutionRequest) -> ExecutionResult: ...


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _prompt(request: ExecutionRequest) -> str:
    return '\n\n'.join(p for p in (request.handoff_prompt, request.task) if p)


def _bounded(action: Callable[[], Any], check: Callable[[], None]) -> Any:
    """限制等待客户端的时间；后台线程只能访问客户端，不能执行工作区工具。"""
    mailbox: queue.Queue = queue.Queue(maxsize=1)

    def worker() -> None:
        try:
            mailbox.put((True, action()))
        except BaseException as exc:
            mailbox.put((False, exc))

    threading.Thread(target=worker, daemon=True).start()
    while True:
        check()
        try:
            ok, value = mailbox.get(timeout=0.05)
        except queue.Empty:
            continue
        check()
        if not ok:
            raise value
        return value


def _invoke(method: Callable, **kwargs: Any) -> Any:
    signature = inspect.signature(method)
    if not any(p.kind == p.VAR_KEYWORD for p in signature.parameters.values()):
        kwargs = {key: value for key, value in kwargs.items() if key in signature.parameters}
    return method(**kwargs)


class DirectLLMAdapter(ExecutorAdapter):
    executor_id = 'direct_llm'

    def __init__(self, client_factory: Callable[[], Any] | None = None):
        self.client_factory = client_factory

    def capabilities(self) -> ExecutorCapabilities:
        return ExecutorCapabilities(self.executor_id, 'api', 'HTTP LLM', supports_write=True,
                                    supports_streaming=True, supports_tools=True,
                                    isolation=IsolationProfile(
                                        'workdir_sandbox', 'restricted', 'none', 'in_process_tools'))

    def probe(self, timeout: float = 5.0) -> ExecutorProbeStatus:
        configured = self.client_factory is not None
        return ExecutorProbeStatus(self.executor_id, True, configured, _now(),
                                   '' if configured else '未配置 HTTP LLM 客户端')

    def execute(self, request: ExecutionRequest) -> ExecutionResult:
        started = time.monotonic()
        result = ExecutionResult(False, self.executor_id, 'api', 'error', model=request.model,
                                 workdir=request.workdir, allow_write=request.allow_write)
        sandbox = None
        def check() -> None:
            if request.cancel_event and request.cancel_event.is_set():
                raise InterruptedError('任务已取消')
            if time.monotonic() - started >= request.timeout:
                raise TimeoutError('任务超时')
        try:
            if not math.isfinite(request.timeout) or request.timeout <= 0 or request.max_tool_steps < 0:
                raise ValueError('超时须为有限正数，工具步数不可为负')
            if request.env_overrides:
                raise ValueError('HTTP 执行器不支持进程环境覆盖')
            check()
            client = request.llm_client
            if client is None and self.client_factory:
                client = _bounded(self.client_factory, check)
            if client is None:
                raise ValueError('未配置 HTTP LLM 客户端')
            cfg = request.execution_harness
            eff_max_steps = request.max_tool_steps
            token_budget_limit = 0
            tool_policies = {}
            extra_sys = []
            if cfg is not None:
                if isinstance(getattr(cfg, 'max_steps', None), int) and cfg.max_steps >= 1:
                    eff_max_steps = min(eff_max_steps, cfg.max_steps)
                if isinstance(getattr(cfg, 'token_budget_limit', None), int) and cfg.token_budget_limit > 0:
                    token_budget_limit = cfg.token_budget_limit
                tool_policies = getattr(cfg, 'tool_policies', None) or {}
                if getattr(cfg, 'identity_prompt', ''):
                    extra_sys.append(str(cfg.identity_prompt))
                if getattr(cfg, 'custom_rules', None):
                    extra_sys.append('Harness 规则：\n' + '\n'.join(f'- {r}' for r in cfg.custom_rules))
            sandbox = WorkspaceToolSandbox(request.workdir, request.allow_write)
            visible_specs = []
            for sp in sandbox.tool_specs():
                sp_name = sp.get('name') or (sp.get('function') or {}).get('name')
                pol = tool_policies.get(sp_name) if isinstance(tool_policies, dict) else None
                if isinstance(pol, dict) and pol.get('enabled') is False:
                    continue
                if isinstance(pol, dict) and sp_name in WorkspaceToolSandbox.WRITE_TOOLS and pol.get('allow_write') is False:
                    continue
                visible_specs.append(sp)
            sys_prefix = '\n\n'.join(p for p in [request.system_prompt, *extra_sys] if p)
            system = sys_prefix + '\n仅使用提供的工作区工具。文本工具协议：```tool_call\n' + (
                '{"tool":"read_file","arguments":{"path":"file.txt"}}\n```\n工具定义：'
                + json.dumps(visible_specs, ensure_ascii=False)
            )
            messages = [{'role': 'user', 'content': _prompt(request)}]
            steps = 0
            total_tokens_used = 0
            while True:
                check()
                method = getattr(client, 'iter_turn_with_tools', None) or getattr(client, 'chat_with_tools', None)
                native = callable(method)
                if native:
                    response = _bounded(lambda: _invoke(
                        method, system=system, messages=messages, tools=visible_specs,
                        model=request.model, timeout=max(0.01, request.timeout - (time.monotonic() - started)),
                        cancel_event=request.cancel_event,
                    ), check)
                else:
                    method = getattr(client, 'chat_full', None) or getattr(client, 'chat', None)
                    if not callable(method):
                        raise ValueError('客户端未实现支持的聊天协议')
                    user = '\n\n'.join(str(message.get('content', '')) for message in messages)
                    response = _bounded(lambda: method(system, user), check)
                parts = [response] if isinstance(response, (str, dict)) else response
                text, calls = '', []
                iterator = iter(parts)
                sentinel = object()
                while True:
                    part = _bounded(lambda: next(iterator, sentinel), check)
                    if part is sentinel:
                        break
                    check()
                    part = {'text': part} if isinstance(part, str) else part
                    if part.get('error'):
                        raise RuntimeError(str(part['error']))
                    fragment = str(part.get('text') or part.get('output') or part.get('content') or '')
                    text += fragment
                    thought = str(part.get('thinking') or '')
                    result.thinking += thought
                    part_usage = part.get('usage') or {}
                    result.usage.update(part_usage)
                    if isinstance(part_usage.get('total_tokens'), int):
                        total_tokens_used += part_usage['total_tokens']
                    else:
                        total_tokens_used += sum(
                            int(part_usage.get(k, 0)) for k in ('prompt_tokens', 'completion_tokens', 'input_tokens', 'output_tokens')
                            if isinstance(part_usage.get(k), int)
                        )
                    result.model = part.get('model') or result.model
                    calls.extend(part.get('tool_calls') or [])
                    if request.on_chunk:
                        if fragment:
                            request.on_chunk('stdout', _clean(fragment))
                        if thought:
                            request.on_chunk('thinking', _clean(thought))
                check()
                if not calls:
                    for match in re.finditer(r'```tool_call\s*\n(.*?)\n```', text, re.DOTALL):
                        try:
                            call = json.loads(match[1])
                        except json.JSONDecodeError:
                            continue
                        if isinstance(call, dict) and isinstance(call.get('tool'), str):
                            calls.append({'id': f'tool_{steps}_{len(calls)}', 'function': {
                                'name': call['tool'], 'arguments': call.get('arguments', {})}})
                if not calls:
                    result.output = _clean(text, 100000)
                    result.ok, result.status = True, 'ok'
                    break
                if token_budget_limit > 0 and total_tokens_used >= token_budget_limit:
                    raise ValueError(f'已超出 Unified Harness Token 预算上限（{token_budget_limit}）')
                messages.append({'role': 'assistant', 'content': text,
                                 **({'tool_calls': calls} if native else {})})
                for call in calls:
                    check()
                    if steps >= eff_max_steps:
                        raise ValueError('已达到工具调用步数上限')
                    function = call.get('function', call)
                    name = function.get('name') or function.get('tool')
                    arguments = function.get('arguments', {})
                    if isinstance(arguments, str):
                        arguments = json.loads(arguments)
                    pol = tool_policies.get(name) if isinstance(tool_policies, dict) else None
                    is_write_tool = name in WorkspaceToolSandbox.WRITE_TOOLS
                    if pol is not None and pol.get('enabled') is False:
                        ok, output, error = False, '', f'Harness 策略已禁用工具：{name}'
                    elif pol is not None and is_write_tool and pol.get('allow_write') is False:
                        ok, output, error = False, '', f'Harness 策略禁止写工具 {name} 执行写入操作'
                    elif pol is not None and pol.get('require_approval') is True:
                        ok, output, error = False, '', f'Harness 策略要求审批后方可执行工具：{name}'
                    else:
                        ok, output, error = sandbox.execute(name, arguments)
                    steps += 1
                    event = {'tool': name, 'arguments': _clean(json.dumps(arguments, ensure_ascii=False)),
                             'ok': ok, 'output': output, 'error': error}
                    result.tool_events.append(event)
                    if request.on_tool_event:
                        request.on_tool_event(dict(event))
                    payload = json.dumps({'ok': ok, 'output': output, 'error': error}, ensure_ascii=False)
                    messages.append({'role': 'tool' if native else 'user', 'tool_call_id': call.get('id', ''),
                                     'content': payload if native else f'<tool_result>{payload}</tool_result>'})
        except InterruptedError as exc:
            result.status, result.cancelled, result.error = 'cancelled', True, str(exc)
        except TimeoutError as exc:
            result.status, result.error = 'timeout', str(exc)
        except Exception as exc:
            result.error = _clean(str(exc))
        finally:
            result.elapsed_s = time.monotonic() - started
            if sandbox:
                result.changed_files = list(sandbox.changed_files)
        return result


_ISOLATION = {
    'codex_cli': IsolationProfile('workdir_sandbox', 'restricted', 'process_group', 'os_sandbox'),
    'claude_code': IsolationProfile('readonly_tools', 'restricted', 'process_group', 'cli_flags'),
    'antigravity_cli': IsolationProfile('workdir_sandbox', 'restricted', 'process_group', 'os_sandbox'),
    'pi_cli': IsolationProfile('readonly_tools', 'unrestricted', 'process_group', 'cli_flags'),
    'minimax_code': IsolationProfile('none', 'unrestricted', 'process_group', 'cli_flags'),
    'hermes_cli': IsolationProfile('none', 'unrestricted', 'process_group', 'cli_flags'),
}


def _probe(executor_id: str, raw: dict) -> ExecutorProbeStatus:
    models = raw.get('model_names', raw.get('models', ()))
    if not isinstance(models, (tuple, list)):
        models = ()
    installed = bool(raw.get('installed'))
    return ExecutorProbeStatus(executor_id, installed,
                               bool(raw.get('available', installed and raw.get('status', 'ok') == 'ok')),
                               _now(), _clean(raw.get('reason') or raw.get('message', '')),
                               raw.get('path') or raw.get('binary', ''), _clean(raw.get('version', '')), tuple(models))


def _cli_execute(adapter: ExecutorAdapter, request: ExecutionRequest, run: Callable[[], dict]) -> ExecutionResult:
    started = time.monotonic()
    caps = adapter.capabilities()
    result = ExecutionResult(False, caps.executor_id, caps.kind, 'error', model=request.model,
                             workdir=request.workdir, allow_write=request.allow_write)
    try:
        if request.cancel_event and request.cancel_event.is_set():
            result.status, result.cancelled = 'cancelled', True
            return result
        if not math.isfinite(request.timeout) or request.timeout <= 0:
            raise ValueError('超时须为有限正数')
        if not Path(request.workdir).expanduser().is_dir():
            raise ValueError('工作目录不存在')
        if request.env_overrides:
            raise ValueError('底层 CLI 接口不支持环境覆盖')
        raw = run()
        result.ok = bool(raw.get('ok'))
        result.cancelled = bool(raw.get('cancelled') or raw.get('status') == 'cancelled')
        status = raw.get('status')
        result.status = ('cancelled' if result.cancelled else 'timeout' if status == 'timeout'
                         else 'ok' if result.ok else 'error')
        result.ok = result.status == 'ok'
        result.output = _clean(raw.get('output', raw.get('text', '')), 100000)
        result.thinking = _clean(raw.get('thinking', ''), 100000)
        result.model = raw.get('model', request.model)
        result.usage = raw.get('usage') or {}
        result.stderr = _clean(raw.get('stderr', ''))
        result.error = _clean(raw.get('error') or (result.stderr if not result.ok else ''))
        result.changed_files = list(raw.get('changed_files') or [])
        result.tool_events = list(raw.get('tool_events') or [])
    except (TimeoutError, subprocess.TimeoutExpired) as exc:
        result.status, result.error = 'timeout', _clean(str(exc))
    except Exception as exc:
        result.error = _clean(str(exc))
    finally:
        result.elapsed_s = time.monotonic() - started
    return result


class BuiltinCLIAdapter(ExecutorAdapter):
    def __init__(self, provider: str):
        if provider not in _ISOLATION:
            raise ValueError(f'未知内置执行器：{provider}')
        self.executor_id = provider

    def capabilities(self) -> ExecutorCapabilities:
        spec = cli_agents.CLI_AGENT_SPECS[self.executor_id]
        return ExecutorCapabilities(self.executor_id, 'cli', spec['label'], spec.get('description', ''),
                                    supports_write=True, supports_streaming=True, supports_tools=True,
                                    isolation=_ISOLATION[self.executor_id],
                                    non_transferable_state=('native_session', 'local_cache'))

    def probe(self, timeout: float = 5.0) -> ExecutorProbeStatus:
        return _probe(self.executor_id, cli_agents.probe_agent(self.executor_id, timeout=timeout))

    def execute(self, request: ExecutionRequest) -> ExecutionResult:
        task = '\n\n'.join(p for p in (request.system_prompt, _prompt(request)) if p)
        return _cli_execute(self, request, lambda: cli_agents.run_agent_task(
            self.executor_id, task, workdir=request.workdir, allow_write=request.allow_write,
            timeout=request.timeout, model=request.model, cancel_event=request.cancel_event,
            on_chunk=request.on_chunk,
        ))


class CustomCLIAdapter(ExecutorAdapter):
    def __init__(self, executor_id: str, cli_binary: str, cli_args: list[str] | tuple[str, ...] = (), *,
                 label: str = '', description: str = '', cli_input_mode: str = 'stdin',
                 cli_output_mode: str = 'text', isolation: IsolationProfile | None = None):
        if not executor_id.startswith('custom:') or not executor_id[7:].strip():
            raise ValueError('自定义执行器 ID 须以 custom: 开头并含名称')
        self.executor_id = executor_id
        self.config = custom_cli.validate_custom_cli_config(cli_binary, cli_args, cli_input_mode, cli_output_mode)
        self.label = label or executor_id[7:]
        self.description = description
        # 请求者自报隔离等级仅作声明元数据，绝不作为实际强制隔离依据；
        # custom_cli 启动器当前仅做进程组管理，未部署 OS 沙箱，强制隔离恒为 none。
        raw_decl = isolation or IsolationProfile('none', 'unrestricted', 'process_group', 'none', False)
        self.declared_isolation = IsolationProfile(
            fs_boundary=raw_decl.fs_boundary,
            network_boundary=raw_decl.network_boundary,
            process_boundary=raw_decl.process_boundary,
            enforcement=raw_decl.enforcement,
            verified_enforced=False,
        )
        self.isolation = IsolationProfile('none', 'unrestricted', 'process_group', 'none', verified_enforced=False)

    def capabilities(self) -> ExecutorCapabilities:
        return ExecutorCapabilities(
            self.executor_id, 'custom_cli', self.label, self.description,
            supports_write=True, supports_tools=True,
            isolation=self.isolation,
            declared_isolation=self.declared_isolation,
            non_transferable_state=('native_session', 'local_cache'),
        )

    def probe(self, timeout: float = 5.0) -> ExecutorProbeStatus:
        return _probe(self.executor_id, custom_cli.probe_custom_cli(self.config['cli_binary'], timeout=timeout))

    def execute(self, request: ExecutionRequest) -> ExecutionResult:
        def run() -> dict:
            if not request.allow_write and not self.isolation.satisfies(require_workdir_isolation=True, allow_write=False):
                raise ValueError('自定义 CLI 无宿主强制隔离（enforced_isolation=none），拒绝在只读模式执行')
            raw = custom_cli.run_custom_cli(
                self.config['cli_binary'], self.config['cli_args'], prompt=_prompt(request),
                system_prompt=request.system_prompt, model=request.model, workdir=request.workdir,
                input_mode=self.config['cli_input_mode'], output_mode=self.config['cli_output_mode'],
                cancel_event=request.cancel_event, timeout=request.timeout,
            )
            if request.on_chunk and raw.get('text'):
                request.on_chunk('stdout', _clean(raw['text'], 100000))
            return raw
        return _cli_execute(self, request, run)


class ExecutorRegistry:
    def __init__(self, *, persist_path: str | Path | None = None):
        self._lock = threading.RLock()
        self._adapters: dict[str, ExecutorAdapter] = {}
        self._persist_path = Path(persist_path).expanduser() if persist_path is not None else None
        self.register(DirectLLMAdapter())
        for provider in _ISOLATION:
            self.register(BuiltinCLIAdapter(provider))
        if self._persist_path is not None:
            self._load_persisted_custom_adapters()

    def _load_persisted_custom_adapters(self) -> None:
        if self._persist_path is None or not self._persist_path.is_file():
            return
        try:
            payload = json.loads(self._persist_path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return
        items = payload.get('custom_adapters', []) if isinstance(payload, dict) else []
        if not isinstance(items, list):
            return
        for item in items:
            if not isinstance(item, dict):
                continue
            try:
                iso_raw = item.get('isolation') if isinstance(item.get('isolation'), dict) else {}
                iso = IsolationProfile(
                    fs_boundary=iso_raw.get('fs_boundary', 'none'),
                    network_boundary=iso_raw.get('network_boundary', 'unrestricted'),
                    process_boundary=iso_raw.get('process_boundary', 'process_group'),
                    enforcement=iso_raw.get('enforcement', 'none'),
                )
                adapter = CustomCLIAdapter(
                    str(item.get('executor_id', '')),
                    str(item.get('cli_binary', '')),
                    list(item.get('cli_args') or ()),
                    label=str(item.get('label', '')),
                    description=str(item.get('description', '')),
                    cli_input_mode=str(item.get('cli_input_mode', 'stdin')),
                    cli_output_mode=str(item.get('cli_output_mode', 'text')),
                    isolation=iso,
                )
                self.register(adapter, replace=True)
            except (ValueError, TypeError):
                continue

    def _save_persisted_custom_adapters(self) -> None:
        if self._persist_path is None:
            return
        with self._lock:
            records = [
                {
                    'executor_id': adapter.executor_id,
                    'cli_binary': adapter.config['cli_binary'],
                    'cli_args': list(adapter.config['cli_args']),
                    'label': adapter.label,
                    'description': adapter.description,
                    'cli_input_mode': adapter.config['cli_input_mode'],
                    'cli_output_mode': adapter.config['cli_output_mode'],
                    'isolation': adapter.isolation.to_dict(),
                }
                for adapter in self._adapters.values()
                if isinstance(adapter, CustomCLIAdapter)
            ]
        atomic_json_write(self._persist_path, {'version': 1, 'custom_adapters': records})

    def register(self, adapter: ExecutorAdapter, replace: bool = False) -> None:
        executor_id = adapter.capabilities().executor_id
        if not executor_id:
            raise ValueError('执行器 ID 不能为空')
        with self._lock:
            if executor_id in self._adapters and not replace:
                raise ValueError(f'执行器已注册：{executor_id}')
            self._adapters[executor_id] = adapter

    def register_custom_cli(self, executor_id: str, cli_binary: str,
                            cli_args: list[str] | tuple[str, ...] = (), *, replace: bool = False,
                            **kwargs: Any) -> CustomCLIAdapter:
        adapter = CustomCLIAdapter(executor_id, cli_binary, cli_args, **kwargs)
        self.register(adapter, replace=replace)
        self._save_persisted_custom_adapters()
        return adapter

    def unregister(self, executor_id: str) -> ExecutorAdapter | None:
        with self._lock:
            removed = self._adapters.pop(executor_id, None)
        if isinstance(removed, CustomCLIAdapter):
            self._save_persisted_custom_adapters()
        return removed

    def get(self, executor_id: str) -> ExecutorAdapter | None:
        with self._lock:
            return self._adapters.get(executor_id)

    def list_capabilities(self) -> list[ExecutorCapabilities]:
        with self._lock:
            adapters = list(self._adapters.values())
        return [adapter.capabilities() for adapter in adapters]

    def probe_one(self, executor_id: str, timeout: float = 5.0) -> ExecutorProbeStatus:
        adapter = self.get(executor_id)
        if adapter is None:
            return ExecutorProbeStatus(executor_id, False, False, _now(), '执行器未注册')
        try:
            return adapter.probe(timeout=timeout)
        except Exception as exc:
            return ExecutorProbeStatus(executor_id, False, False, _now(), _clean(str(exc)))

    def probe_all(self, timeout: float = 3.0) -> list[ExecutorProbeStatus]:
        with self._lock:
            ids = list(self._adapters)
        return [self.probe_one(executor_id, timeout) for executor_id in ids]

    def select_executor(self, preferred: str = '', allow_write: bool = False,
                        require_isolation: bool = False, allow_api_fallback: bool = True,
                        candidate_ids: list[str] | tuple[str, ...] | None = None) -> ExecutorAdapter | None:
        with self._lock:
            adapters = dict(self._adapters)
        ids = list(adapters) if candidate_ids is None else list(dict.fromkeys(candidate_ids))
        if preferred in ids:
            ids.remove(preferred)
            ids.insert(0, preferred)
        for executor_id in ids:
            adapter = adapters.get(executor_id)
            if adapter is None:
                continue
            caps = adapter.capabilities()
            if caps.kind == 'api' and not allow_api_fallback and executor_id != preferred:
                continue
            if allow_write and not caps.supports_write:
                continue
            if not caps.isolation.satisfies(require_workdir_isolation=require_isolation, allow_write=allow_write):
                continue
            if self.probe_one(executor_id).available:
                return adapter
        return None

    def set_direct_llm_factory(self, factory: Callable[[], Any] | None) -> None:
        self.register(DirectLLMAdapter(factory), replace=True)


_registry: ExecutorRegistry | None = None
_registry_lock = threading.Lock()


def get_executor_registry() -> ExecutorRegistry:
    global _registry
    with _registry_lock:
        if _registry is None:
            _registry = ExecutorRegistry(persist_path=data_root() / 'custom_executors.json')
        return _registry
