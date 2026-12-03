"""科研 IM 命令入口。平台连接器负责收发消息，网关负责鉴权、执行与构建回复。"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import html
import json
import logging
import re
import sqlite3
import sys
import threading
import time
from collections import OrderedDict, deque
from contextlib import asynccontextmanager
from contextvars import ContextVar, copy_context
from copy import deepcopy
from dataclasses import dataclass, field
from importlib import import_module
from importlib.util import find_spec
from inspect import isawaitable
from ipaddress import ip_address
from urllib.parse import quote, urlencode
from uuid import uuid4
from weakref import WeakValueDictionary

import httpx
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from agents.bridge.channels import BridgeMessage, MessageType
from core.feishu_card_renderer import (
    build_collapsible_panel, build_feishu_card, linearize_feishu_tables, render_markdown_elements,
)
from core.feishu_catchup import (
    DEFAULT_CATCHUP_WINDOW_SEC, FeishuCatchupStore, parse_create_time_ms, select_missed_messages,
)
from core.feishu_qr_onboarding import FeishuQRBusyError, FeishuQROnboardingManager, FeishuQRStartError
from core.file_io import atomic_json_write
from core.gpu_antiban import SSH_ALIAS
from core.gpu_watchdog import format_gpu_status_report
from core.im_research_chat import reset_im_session, run_im_research_turn, sanitize_im_markdown, split_im_reply
from core.paths import APP_NAME, data_root

_API = "/api/im-bots"
_P3_API = "/api/im-bot"
_FEISHU_QR_API = _P3_API + "/feishu/qr-setup"
_MAX_BODY_BYTES = 65536
_NO_STORE = {"Cache-Control": "no-store"}
_MAX_TEXT = 8000
_MAX_DECISION_RECEIPTS = 512
_DECISION_BUCKET_SECONDS = 60
_STALE_CARD = "该审批卡片已过期或缺少闸门编号，请刷新最新卡片"
_SURROGATES = re.compile(r"[\ud800-\udfff]")
_MASK = "***"
_SECRET_FIELDS = {"verification_token", "bot_token", "webhook_secret", "app_secret", "bridge_token"}
_CONNECTOR_FIELDS = {
    "telegram": {"bot_username": "", "bot_token": "", "webhook_secret": ""},
    "feishu": {"app_id": "", "app_secret": "", "brand": ""},
    "wecom": {"bridge_token": ""},
    "webhook": {"bridge_token": ""},
}
_WEBHOOK_SECRETS = {"telegram": "webhook_secret", "wecom": "bridge_token", "webhook": "bridge_token"}
_DEFAULTS = {
    "enabled": False,
    "verification_token": "",
    "allowed_senders": [],
    "default_project_id": "",
    "push_human_gates": True,
    "push_failover_alerts": True,
}
_PUSH_DEFAULTS = {"push_gpu_alerts": True, "alert_chat_id": ""}
_FEISHU_EXTRA_DEFAULTS = {"catchup_missed_messages": True}
_CHANNELS = {
    "feishu": {"transport": "websocket", "requires_public_ip": False, "card_callbacks": True,
               "guidance": "飞书自建应用可通过 SDK WebSocket 长连接接收文本和卡片回调。普通消息回复由连接器发送。"},
    "wecom": {"transport": "official_bridge", "guidance": "使用支持微信互通的企业微信官方能力，由桥接器完成平台验签和消息收发。"},
    "telegram": {"transport": "long_polling", "requires_public_ip": False,
                 "guidance": "可由连接器长轮询；使用 Webhook 时配置 Telegram 的 secret_token。"},
    "webhook": {"transport": "json_webhook", "guidance": "受信任的中继提交发送者 ID、文本和共享令牌，并转发回复。"},
}
_HELP = (
    "直接发送科研问题或输入 /ask <问题>，即可查本地论文库、精读小节、核验引用和多轮追问。\n"
    "/new 开启新对话\n"
    "/status 状态和待审批节点\n"
    "/approve <run_id> 同意 · /reject <run_id> [原因] 拒绝\n"
    "/metrics <指标草案> 指标审计 · /scoop <研究构想> 碰撞审计\n"
    "/sa <目标> SuperAgent 派单\n"
    "/gpu [节点别名] 查询实验室 GPU 与主机状态\n"
    "/model [引擎/模型] 查看或切换当前底层引擎与模型\n"
    "/agent [名称] [任务] 查看或运行自定义子智能体 · /squad [名称] [目标] 查看或运行智能体小队\n"
    "/arxiv <编号或链接> 添加论文 · /help 命令指南"
)
_ALIASES = {
    "帮助": "/help", "状态": "/status", "同意": "/approve", "批准": "/approve",
    "拒绝": "/reject", "指标": "/metrics", "撞车": "/scoop", "添加论文": "/arxiv",
    "总控": "/sa", "显卡": "/gpu", "卡态": "/gpu", "新对话": "/new",
    "模型": "/model", "切换模型": "/model", "智能体": "/agent", "子智能体": "/agent", "小队": "/squad",
}
_MODEL_PROVIDER_ALIASES = {
    "agy": "antigravity_cli", "antigravity": "antigravity_cli", "antigravity_cli": "antigravity_cli",
    "pi": "pi_cli", "pi_cli": "pi_cli", "hermes": "hermes_cli", "hermes_cli": "hermes_cli",
    "codex": "codex_cli", "codex_cli": "codex_cli", "openai_cli": "codex_cli",
    "mcode": "minimax_code", "minimax": "minimax_code", "minimax_code": "minimax_code",
    "claude": "claude_code", "claude_code": "claude_code",
    "ollama": "ollama", "llama_cpp": "llama_cpp", "openai": "openai", "anthropic": "anthropic",
}
_RUNTIME_COMMANDS = {"/model": "科研助手引擎与模型", "/agent": "子智能体", "/squad": "智能体小队"}


def runtime_footer() -> str:
    """与桌面模型目标使用相同的 provider 和模型解析，离线时也能读取配置。"""
    from app.backend.config import config
    from app.backend.llm_runtime import LLMTarget
    from core.cli_agents import CLI_AGENT_SPECS

    settings = config.llm
    try:
        target = LLMTarget.from_settings(settings)
        provider, model = target.provider, target.model
    except OSError:
        # CLI 安装路径可能不可读，仍显示已配置的运行软件和模型。
        provider = settings.provider.strip().lower() or "ollama"
        model = settings.ollama_model if provider == "ollama" else settings.llm_model
    spec = CLI_AGENT_SPECS.get(provider, {})
    return f"{APP_NAME} · {_software_label(provider, spec)} · {model or spec.get('default_model') or '未配置模型'}"


def _software_label(provider, spec):
    if spec:
        return f"{spec['label']} ({spec['binary']} CLI)" if not spec['label'].endswith(" CLI") else spec['label']
    return {"ollama": "Ollama", "llama_cpp": "llama.cpp", "anthropic": "Anthropic API",
            "openai": "OpenAI API"}.get(provider, provider)


def _obj(value) -> dict:
    return value if isinstance(value, dict) else {}


def _str(value) -> str:
    return value if isinstance(value, str) else ""


def _clean_text(value) -> str:
    return _SURROGATES.sub("\ufffd", _str(value))


def _command_parts(text, *, bot_username=None):
    parts = text.split(maxsplit=1)
    command = parts[0].casefold() if parts else ""
    if bot_username is not None and command.startswith("/"):
        command, separator, target = command.partition("@")
        if separator and bot_username and target != bot_username.removeprefix("@").casefold():
            return None, ""
    if command == "/reset":
        command = "/new"
    return _ALIASES.get(command.removeprefix("/"), command), parts[1] if len(parts) == 2 else ""


def _id(value) -> str:
    if type(value) not in (str, int):
        return ""
    value = str(value)
    return value if len(value) <= 256 and value == value.strip() and value.isprintable() else ""


def _verification_token(channel, payload):
    if channel == "feishu" and payload.get("type") != "url_verification":
        return _str(_obj(payload.get("header")).get("token", payload.get("token")))
    return _str(payload.get("token"))


def _feishu_event(payload):
    header = _obj(payload.get("header"))
    event = _obj(payload.get("event"))
    kind = header.get("event_type")
    action = _obj(event.get("action", payload.get("action")))
    if kind == "card.action.trigger" or (not kind and action):
        operator = _obj(event.get("operator"))
        operator_id = _obj(operator.get("operator_id")) or operator
        context = _obj(event.get("context"))
        value = _obj(action.get("value"))
        text = _str(value.get("command")).strip()
        command, argument = _command_parts(text)
        if "run_id" in value:
            from workflows.history import validate_run_id

            run_id = validate_run_id(value["run_id"])
            if command in ("/approve", "/reject"):
                if argument and argument.split(maxsplit=1)[0] != run_id:
                    raise ValueError("卡片审批标识不一致")
                text = f"{command} {argument or run_id}"
        sender = operator_id.get("open_id", payload.get("open_id"))
        chat = context.get("open_chat_id", payload.get("open_chat_id"))
        event_id = header.get("event_id")
        # 卡片更新凭证可标识同一次点击，去重只用摘要。
        if not event_id:
            nonce = _str((event if kind else payload).get("token"))
            if nonce:
                message_id = _id(context.get("open_message_id", payload.get("open_message_id")))
                event_id = hashlib.sha256(f"{message_id}:{nonce}".encode("utf-8")).hexdigest()
        return sender, chat, text, event_id, {
            "callback": "feishu_v2" if kind else "feishu_v1", "request_id": _str(value.get("request_id")),
        }
    if kind not in (None, "im.message.receive_v1"):
        raise ValueError("不支持的飞书事件类型")
    sender = _obj(event.get("sender"))
    message = _obj(event.get("message"))
    if sender.get("sender_type", "user") != "user" or message.get("message_type", "text") != "text":
        raise ValueError("飞书只接收用户文本或卡片指令")
    content = message.get("content")
    if isinstance(content, str):
        content = json.loads(content)
    text = _str(_obj(content).get("text"))
    # 群机器人收到的文本可能带有飞书生成的 @_user_1 占位符。
    mentions = message.get("mentions")
    for mention in mentions if isinstance(mentions, list) else []:
        key = _str(_obj(mention).get("key"))
        if key:
            text = text.strip().removeprefix(key + " ").lstrip()
    return (_obj(sender.get("sender_id")).get("open_id"), message.get("chat_id"), text,
            header.get("event_id") or message.get("message_id"), {})


def _feishu_message_meta(payload) -> tuple[str, str, int]:
    payload = _obj(payload)
    if _obj(payload.get("header")).get("event_type") != "im.message.receive_v1":
        return "", "", 0
    message = _obj(_obj(payload.get("event")).get("message"))
    return _id(message.get("chat_id")), _id(message.get("message_id")), parse_create_time_ms(message.get("create_time"))


def _telegram_event(payload):
    callback = _obj(payload.get("callback_query"))
    message = _obj(callback.get("message") if callback else payload.get("message"))
    author = _obj((callback or message).get("from"))
    if author.get("is_bot") is True:
        raise ValueError("Telegram 只接收用户指令")
    text = callback.get("data") if callback else message.get("text")
    event_id = payload.get("update_id", callback.get("id"))
    return author.get("id"), _obj(message.get("chat")).get("id"), text, event_id, {
        "inline_message_id": _id(callback.get("inline_message_id")), "callback_query_id": _id(callback.get("id")),
    }


def parse_inbound_event(channel: str, payload: dict) -> BridgeMessage | dict:
    """转换为统一桥接消息。Feishu URL 验证单独返回 challenge。"""
    if channel not in _CHANNELS or not isinstance(payload, dict):
        raise ValueError("未知频道或事件格式")
    if channel == "feishu" and payload.get("type") == "url_verification":
        challenge = _str(payload.get("challenge"))
        if not challenge or len(challenge) > 1024 or _SURROGATES.search(challenge):
            raise ValueError("缺少有效的飞书 challenge")
        return {"challenge": challenge}
    if channel == "feishu":
        sender, chat, text, event_id, metadata = _feishu_event(payload)
    elif channel == "telegram":
        sender, chat, text, event_id, metadata = _telegram_event(payload)
    else:
        sender, chat, text, event_id = (payload.get(k) for k in ("sender_id", "chat_id", "text", "event_id"))
        metadata = {}
    text = _clean_text(text)
    if not text.strip() or len(text) > _MAX_TEXT:
        raise ValueError("缺少有效的指令文本")
    platform_id = _id(event_id)
    metadata.update(sender_id=_id(sender), verification_token=_verification_token(channel, payload),
                    platform_event_id=platform_id)
    telegram_callback = channel == "telegram" and bool(_obj(payload.get("callback_query")))
    kind = MessageType.CARD if metadata.get("callback") or telegram_callback else MessageType.TEXT
    return BridgeMessage(platform_id or uuid4().hex, channel, _id(chat), kind, text.strip(), metadata)


def _is_gpu_query(channel, payload):
    try:
        event = parse_inbound_event(channel, payload)
    except (ValueError, RecursionError):
        return False
    return (isinstance(event, BridgeMessage)
            and _command_parts(event.content, bot_username="" if channel == "telegram" else None)[0] == "/gpu")


def _research_question(event, command, argument, *, natural):
    if command == "/ask":
        return argument
    if natural and event.type is MessageType.TEXT and command and not command.startswith("/"):
        return event.content
    return ""


def _is_research_chat_message(channel, payload):
    try:
        event = parse_inbound_event(channel, payload)
    except (ValueError, RecursionError):
        return False
    if not isinstance(event, BridgeMessage):
        return False
    command, argument = _command_parts(event.content, bot_username="" if channel == "telegram" else None)
    return bool(_research_question(event, command, argument, natural=True))


def _is_async_im_command(channel, payload):
    try:
        event = parse_inbound_event(channel, payload)
    except (ValueError, RecursionError):
        return False
    if not isinstance(event, BridgeMessage):
        return False
    command, argument = _command_parts(event.content, bot_username="" if channel == "telegram" else None)
    return (command in _RUNTIME_COMMANDS or command == "/new"
            or bool(_research_question(event, command, argument, natural=True)))


def _settings_patch(current: dict, patch: dict, *, keep_mask: bool) -> dict:
    if not isinstance(patch, dict) or set(patch) - _CHANNELS.keys():
        raise ValueError("配置须为支持的频道对象")
    result = {}
    for channel, previous in current.items():
        changes = patch.get(channel, {})
        if not isinstance(changes, dict) or set(changes) - previous.keys():
            raise ValueError("频道配置包含无效字段")
        settings = dict(previous)
        for key, value in changes.items():
            if key in _SECRET_FIELDS:
                if value is None and keep_mask:  # 显式清除使用 null。
                    value = ""
                elif value in ("", _MASK) and keep_mask:
                    continue
                elif value == _MASK:
                    raise ValueError("配置文件含掩码令牌")
            if type(previous[key]) is bool:
                valid = type(value) is bool
            elif key == "allowed_senders":
                valid = (isinstance(value, list) and len(value) <= 500
                         and all(isinstance(item, str) and _id(item) for item in value))
                if valid:
                    value = list(dict.fromkeys(value))
            elif key == "bot_username":
                valid = isinstance(value, str) and (not value or re.fullmatch(r"@?[A-Za-z0-9_]{1,32}", value))
            elif key == "brand":
                valid = value in ("", "feishu", "lark")
            else:
                valid = isinstance(value, str) and (value == "" or bool(_id(value)))
            if not valid:
                raise ValueError(f"频道配置字段 {key} 的类型或长度无效")
            settings[key] = value
        result[channel] = settings
    return result


def _token_matches(expected: str, received: str) -> bool:
    try:
        received_bytes = received.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return hmac.compare_digest(expected.encode("utf-8"), received_bytes)


def _pending_approval(run_id):
    from workflows.control import control_snapshot

    live = control_snapshot(run_id)
    gate = live.get("approval") if live and not live["finished"] else None
    return gate if gate and gate["state"] == "waiting" else None


def _status(project_id):
    from app.backend.research_projects import ProjectStore, identifier
    from app.backend.workflows_api import _RUN_PROGRESS

    lines = ["尚未绑定科研项目。"]
    if project_id:
        try:
            store = ProjectStore()
            identifier(project_id)
            if not store.path.exists():
                raise KeyError(project_id)
            project = store.get(project_id)
            lines = [f"项目 {project['title']}（{project_id}）",
                     f"阶段 {project['stage']} · 状态 {project['status']} · {len(project['tasks'])} 项关联任务"]
        except (KeyError, ValueError):
            lines = [f"未找到绑定项目 {project_id}。"]
        except (OSError, sqlite3.Error):
            lines = [f"项目 {project_id} 暂时不可读取。"]
    gates = []
    for run_id, progress in _RUN_PROGRESS.copy().items():
        gate = _pending_approval(run_id)
        if gate and gate["expires_at"] > time.time():
            gates.append((gate["requested_at"], f"{run_id} · {progress.get('name') or gate['step_id']}"))
    if gates:
        lines.extend(["待审批", *(line for _, line in sorted(gates, reverse=True)[:5])])
    else:
        lines.append("暂无待审批节点。")
    return "\n".join(lines)


def _decision(command, argument, request_id, *, is_card_action, simulate):
    from workflows.control import ApprovalConflict, decide_approval
    from workflows.history import validate_run_id

    parts = argument.split(maxsplit=1)
    if not parts or (command == "/approve" and len(parts) != 1):
        return "invalid", f"用法 {command} <run_id>" + (" [原因]" if command == "/reject" else "")
    try:
        run_id = validate_run_id(parts[0])
    except ValueError as exc:
        return "invalid", str(exc)
    gate = _pending_approval(run_id)
    if is_card_action and (gate is None or not request_id or request_id != gate["request_id"]):
        return "conflict", _STALE_CARD
    if gate is None:
        return "not_found", f"未找到待审批的运行 {run_id}。"
    approved = command == "/approve"
    decision = "同意" if approved else "拒绝"
    if simulate:
        return "preview", f"模拟{decision}运行 {run_id} 的节点 {gate['step_id']}。"
    try:
        decide_approval(run_id, gate["step_id"], gate["request_id"], approved)
    except ApprovalConflict:
        return "conflict", "人工确认已过期、已处理或预览不可用，请重新读取运行状态。"
    return "decision_received", f"已{decision}运行 {run_id} 的人工确认。请用 /status 查看后续状态。"


def _metrics(argument):
    from skills.metric_freeze import run

    result = run(text=argument)
    findings = sorted(result["findings"], key=lambda item: {"fail": 0, "warn": 1}.get(item["severity"], 2))
    lines = [f"{result['status'].upper()} · spec_hash {result['spec_hash']}"]
    lines.extend(f"- {item['code']} · {item['message']}" for item in findings[:3])
    return "\n".join(lines)


def _scoop(argument, project_id):
    from skills.scoop_audit import run

    result = run(idea=argument, project_id=project_id)
    counts = f"红 {result['red_count']} / 黄 {result['yellow_count']} / 绿 {result['green_count']}"
    info = next((item["message"] for item in result["findings"] if item["severity"] == "info"), "")
    lines = [f"{result['status'].upper()} · 分析 {result['total_analyzed']} 篇 · {counts}",
             result.get("hint"), info]
    return "\n".join(filter(None, lines))


def _arxiv(argument, simulate):
    from core.paper_ids import parse_arxiv_id

    try:
        paper = parse_arxiv_id(argument) if len(argument) <= 300 else None
    except ValueError:
        paper = None
    if not paper:
        return "invalid", "请提供有效的 arXiv 编号或 arxiv.org 论文链接。"
    key = paper["normalized"]
    if simulate:
        return "preview", f"模拟添加 arXiv 论文 {key}。"
    from app.backend.paper_add import add_arxiv_paper

    try:
        result = add_arxiv_paper(key, fetch_fulltext=False)
    except LookupError:
        return "unavailable", f"无法从 arXiv 取得 {key}，请核对编号或稍后重试。"
    except (OSError, sqlite3.Error):
        return "unavailable", "本机论文库暂时不可用。"
    label = "已在本机论文库中" if result["result"] == "duplicate" else "已添加到本机论文库"
    return "ok", f"{label} · {result['paper_id']}\n{result['title']}"


def _markdown(text):
    # 保留 spec_hash 等单词内部的下划线。
    return re.sub(r"([\\\[\]`*~]|(?<!\w)_|_(?!\w))", r"\\\1", html.escape(text, quote=False))


@dataclass
class _FeishuCommandBody:
    body: str
    extra_elements: list[dict]
    text_body: str | None = None


def _inline_code(value: str) -> str:
    value = " ".join(value.splitlines())
    delimiter = "`" * (max(map(len, re.findall(r"`+", value)), default=0) + 1)
    if "`" in value:
        value = f" {value} "
    return f"{delimiter}{value}{delimiter}"


def _model_inventory(settings, agents, *, feishu=False):
    from core.cli_agents import CLI_AGENT_SPECS

    provider = settings.provider.strip().lower() or "ollama"
    spec = CLI_AGENT_SPECS.get(provider, {})
    model = settings.ollama_model if provider == "ollama" else settings.llm_model
    model = model.strip() or spec.get("default_model") or "未配置模型"
    blocks = [f"**当前生效**\n{_markdown(_software_label(provider, spec))} · {_inline_code(model)}"]
    missing = []
    discovered = []
    total = 0
    has_more = False
    for agent in agents:
        label = _markdown(agent["label"])
        if not agent.get("installed"):
            missing.append(label)
            continue
        models = [_inline_code(name) for name in
                  (agent.get("model_names") or [agent.get("default_model")]) if name]
        block = f"🟢 **{label}** · {_inline_code(agent.get('version') or '—')}"
        if models:
            kind = "默认" if len(models) == 1 else "常用"
            block += f"\n{kind}：{'、'.join(models[:3])}"
            if feishu:
                discovered.append(f"**{label}**\n{'、'.join(models)}")
                total += len(models)
                has_more = has_more or len(models) > 3
        blocks.append(block)
    if missing:
        blocks.append(f"⚪ 未安装：{'、'.join(missing)}")
    blocks.append(
        "**切换示例**\n`/model agy` · `/model agy gemini-4-neon-high`\n"
        "`/model codex` · `/model mcode` · `/model pi` · `/model hermes`\n`/model ollama qwen3:8b` · `/model default`"
    )
    body = "\n\n".join(blocks)
    if has_more:
        elements = render_markdown_elements(sanitize_im_markdown("\n\n".join(discovered)))
        panel = build_collapsible_panel(f"展开查看全部已发现模型（{total} 个）", elements)
        return _FeishuCommandBody(body, [panel])
    return body


def _model_command(argument: str, *, simulate: bool = False, feishu: bool = False) -> tuple[str, str | _FeishuCommandBody]:
    from app.backend import config as cfg_mod
    from app.backend.llm import invalidate_llm_status_cache
    from app.backend.llm_runtime import clear_observations
    from core.cli_agents import CLI_AGENT_SPECS, detect_local_agents, is_cli_agent_provider, probe_agent

    invalid = "invalid", "模型或引擎名称格式无效。"
    if len(argument) > 200 or any(not char.isprintable() for char in argument):
        return invalid
    parts = argument.strip().split(maxsplit=1)
    if not parts:
        agents = detect_local_agents()
        return "ok", _model_inventory(cfg_mod.config.llm, agents, feishu=feishu)

    alias = parts[0].lower()
    explicit_provider = _MODEL_PROVIDER_ALIASES.get(alias)
    if explicit_provider:
        target_model = parts[1].strip() if len(parts) == 2 else ""
    elif len(parts) == 1:
        target_model = parts[0]
    else:
        return "invalid", "未知引擎名称。可选：agy / codex / mcode / claude / pi / hermes / ollama / openai / anthropic / llama_cpp"
    if target_model.lower() == "default":
        target_model = ""
    if ("://" in target_model or target_model.startswith("-")
            or re.match(r"(?i)(?:https?:|sk-|ak-|key-|api[_ -]?key\b|bearer\s)", target_model)):
        return invalid

    current_provider = cfg_mod.config.llm.provider.strip().lower() or "ollama"
    target_provider = explicit_provider or current_provider
    if is_cli_agent_provider(target_provider):
        info = probe_agent(target_provider)
        if not info.get("installed"):
            return "unavailable", info.get("message") or f"{target_provider} 未安装"

    # 与桌面设置共享写锁，探测期间允许继续读取和更新配置。
    with cfg_mod._CONFIG_LOCK:
        cancel = _IM_CANCEL_EVENT.get()
        if cancel is not None and cancel.is_set():
            return "cancelled", "已取消引擎切换。"
        settings = cfg_mod.config.llm
        if not explicit_provider and current_provider != (settings.provider.strip().lower() or "ollama"):
            return "unavailable", "当前引擎已变更，请重新发送 /model 指令。"
        if target_model and target_model == settings.llm_api_key:
            return invalid
        if target_provider in {"openai", "anthropic", "llama_cpp"}:
            if not settings.llm_base_url.strip() or (
                target_provider != "llama_cpp" and not settings.llm_api_key.strip()
            ):
                return "unavailable", "请先在桌面设置 → LLM 配置服务地址及所需的 API Key。"
        if simulate:
            return "ok", f"离线模拟 · 将切换引擎为 {target_provider}，模型：{target_model or '默认模型'}。"
        candidate = deepcopy(cfg_mod.config)
        candidate.llm.provider = target_provider
        if target_provider == "ollama":
            if target_model:
                candidate.llm.ollama_model = target_model
            effective_model = candidate.llm.ollama_model.strip()
        else:
            candidate.llm.llm_model = target_model
            effective_model = target_model
        if cfg_mod.save_config(candidate) is False:
            return "unavailable", "模型配置暂时无法保存，请稍后重试。"
        cfg_mod.config.llm = candidate.llm
        invalidate_llm_status_cache()
        clear_observations()

    spec = CLI_AGENT_SPECS.get(target_provider, {})
    label = _software_label(target_provider, spec)
    effective_model = effective_model or spec.get("default_model") or "未配置模型"
    return "ok", f"已切换科研助手引擎为 **{label}**（模型：`{effective_model}`）。后续桌面对话与飞书问答均立即生效。"


def _subagent_squads_service():
    try:
        from core.subagent_squads import get_subagent_squad_service
    except ModuleNotFoundError as exc:
        if exc.name != "core.subagent_squads":
            raise
        return None
    return get_subagent_squad_service()


def _service_field(record, key, default=""):
    return record.get(key, default) if isinstance(record, dict) else getattr(record, key, default)


def _agent_squad_command(command, argument, *, simulate, feishu=False):
    service = _subagent_squads_service()
    title = _RUNTIME_COMMANDS[command]
    if service is None:
        return "unavailable", f"{title}服务暂未启用。"

    squad = command == "/squad"
    key = "squad_id" if squad else "agent_id"
    usage = "`/squad <小队名> <目标>`" if squad else "`/agent <名称> <任务>`"
    field = _service_field
    records = (list(service.list_squads()) if squad else
               [agent for agent in service.list_agents() if field(agent, "active", field(agent, "enabled", True))])
    if not argument:
        agent_names = None
        rows = []
        for record in records:
            name = _markdown(str(field(record, "name") or field(record, key)))
            if squad:
                members = field(record, "member_names", None)
                if members is None:
                    if agent_names is None:
                        agent_names = {field(agent, "agent_id"): field(agent, "name") for agent in service.list_agents()}
                    member_ids = field(record, "member_ids") or field(record, "member_agent_ids", ())
                    members = [agent_names.get(member) or member for member in member_ids]
                mode = field(record, "coordination_mode") or field(record, "mode")
                detail = f"{mode} · {'、'.join(members) or '暂无成员'}"
            else:
                model = field(record, "model") or "默认模型"
                detail = f"{field(record, 'role')} · {field(record, 'provider') or '当前引擎'} / {model}"
            rows.append(f"- **{name}** · {_markdown(detail)}")
        return "ok", "\n".join([*(rows or [f"暂无可用{title}。"]), "", f"用法 {usage}"])

    parts = argument.split(maxsplit=1)
    record = next((item for item in records if field(item, key) == parts[0]), None)
    if record is None:
        # 支持带空格的显示名称，并优先匹配最长的名称。
        for item in sorted(records, key=lambda item: len(field(item, "name")), reverse=True):
            name = field(item, "name")
            prefix, rest = argument[:len(name)], argument[len(name):]
            if name and prefix.casefold() == name.casefold() and (not rest or rest[0].isspace()):
                record, parts = item, [name, rest.strip()]
                break
    if record is None:
        return "invalid", f"未找到{title}。发送 `{command}` 查看可用名称。"
    if len(parts) < 2 or not parts[1]:
        return "invalid", f"用法 {usage}"
    name = _markdown(str(field(record, "name") or field(record, key)))
    if simulate:
        return "ok", f"离线模拟 · 将运行{title} **{name}**。"

    run = service.run_squad_sync if squad else service.run_agent_sync
    try:
        result = run(field(record, key), parts[1], cancel_event=_IM_CANCEL_EVENT.get())
    except Exception:
        return "error", f"{title}运行失败，请在桌面端查看运行记录。"
    status = field(result, "status", "ok")
    if status == "cancelled":
        return "cancelled", f"已停止{title}运行。"
    run_id = field(result, "run_id")
    lines = [f"**{name}**" + (f" · 运行记录 `{run_id}`" if run_id else "")]
    output = field(result, "final_output") or field(result, "output") or field(result, "reply")
    reply_status = "error" if status in {"error", "failed"} else "ok"
    if squad:
        output = field(result, "synthesis") or field(result, "final_synthesis") or output
    lines.extend(("", output or f"{title}未返回正文，请在桌面端查看运行记录。"))
    if squad:
        members = field(result, "contributions") or field(result, "member_results", ())
        if not members and run_id and hasattr(service, "get_run"):
            try:
                detail = service.get_run(run_id)
                members = [
                    {
                        "name": field(group, "speaker_name") or field(group, "name") or field(group, "agent_id"),
                        "summary": field(msgs[-1], "content") if (msgs := field(group, "messages", ())) else "",
                        "output": "\n\n".join(
                            field(msg, "content") for msg in msgs if field(msg, "phase") != "synthesis"
                        ) if feishu else "",
                    }
                    for group in field(detail, "by_agent", ())
                ]
            except Exception:
                members = ()
        if members:
            summaries = [*lines, "", "**成员贡献**"]
            contributions = []
            for member in members:
                label = field(member, "name") or field(member, "agent_name") or field(member, "agent_id") or "成员"
                summary = field(member, "summary") or field(member, "output") or field(member, "status")
                summary = " ".join(summary.split())
                name_heading = f"**{_markdown(label)}**"
                summaries.append(f"- {name_heading} · {_markdown(summary[:200])}{'…' if len(summary) > 200 else ''}")
                if feishu:
                    detail = field(member, "output") or field(member, "summary") or field(member, "status")
                    contributions.append(f"{name_heading}\n\n{detail}")
            if feishu:
                elements = render_markdown_elements(sanitize_im_markdown("\n\n".join(contributions)))
                panel = build_collapsible_panel(f"查看各成员贡献（{len(contributions)} 位）", elements)
                return reply_status, _FeishuCommandBody("\n".join(lines), [panel], "\n".join(summaries))
            lines = summaries
    return reply_status, "\n".join(lines)


def _reply(channel, title, body, status, *, severity="info", max_chars=750,
           footer=None, research_markdown=False, feishu_extra_elements=None):
    footer = runtime_footer()[:240] if footer is None else footer
    body = body if len(body) <= max_chars else body[:max_chars - 1] + "…"
    text = f"{title}\n{body}\n\n{footer}"
    if channel == "feishu":
        card = build_feishu_card(
            title=title, body=body, footer=footer, severity=severity,
            research_markdown=research_markdown, extra_elements=feishu_extra_elements,
        )
    elif channel == "wecom":
        card = {"msgtype": "markdown", "markdown": {"content": f"**{title}**\n{_markdown(body)}\n\n{_markdown(footer)}"}}
    elif channel == "telegram":
        card = {"text": text}
    else:
        card = {"title": title, "body": body, "footer": footer}
    return {"status": status, "text": text, "card": card, "footer": footer}


def _address_reply(channel, target, sender, reply):
    if channel == "feishu":
        reply["delivery"] = {
            "receive_id_type": "chat_id" if target else "open_id",
            "receive_id": target or sender,
            "msg_type": "interactive", "content": json.dumps(reply["card"], ensure_ascii=False),
        }
    elif channel == "telegram" and target:
        reply.update(method="sendMessage", chat_id=target)


def build_chat_deliveries(channel, target, title, body, status, *, footer=None, sender_id="",
                          feishu_extra_elements=None):
    """构建有序的科研回复载荷，每张卡保留当轮的来源和工具说明。"""
    limit = 3600 if channel == "telegram" else 3400
    markdown = channel == "feishu"
    text = sanitize_im_markdown(body) if markdown else _clean_text(body)
    if markdown and len(text) > limit:
        text = linearize_feishu_tables(text)
    parts = split_im_reply(text, limit=limit)
    footer = (runtime_footer() if footer is None else footer)[:300]
    deliveries = []
    for i, part in enumerate(parts, 1):
        part_title = f"{title} ({i}/{len(parts)})" if len(parts) > 1 else title
        reply = _reply(channel, part_title, part, status, max_chars=limit,
                       footer=footer, research_markdown=markdown,
                       feishu_extra_elements=feishu_extra_elements if i == len(parts) else None)
        _address_reply(channel, target, sender_id, reply)
        deliveries.append(reply)
    return deliveries


def _chat_delivery_reply(event, title, body, status, *, footer=None, feishu_extra_elements=None):
    deliveries = build_chat_deliveries(
        event.source, event.target, title, body, status,
        footer=footer, sender_id=event.metadata["sender_id"], feishu_extra_elements=feishu_extra_elements,
    )
    reply = dict(deliveries[0])
    if len(deliveries) > 1:
        reply["deliveries"] = deliveries
    return reply


class IMBotGateway:
    """单个 FastAPI 实例内共享配置锁、事件审计和审批回执。"""

    def __init__(self, superagent_getter=None, gpu_overview_getter=None, chat_runner=None):
        self.config_path = data_root() / "im_bot_config.json"
        self._superagent_getter = superagent_getter
        self._gpu_overview_getter = gpu_overview_getter
        self._chat_runner = chat_runner
        self._config_lock = threading.Lock()
        self._event_lock = threading.Lock()
        self._decision_lock = threading.Lock()
        self._events = deque(maxlen=50)
        self._decisions = OrderedDict()

    def _load(self):
        defaults = {channel: dict(_DEFAULTS, allowed_senders=[], **_CONNECTOR_FIELDS[channel], **_PUSH_DEFAULTS)
                    for channel in _CHANNELS}
        defaults["feishu"].update(_FEISHU_EXTRA_DEFAULTS)
        try:
            disk = self.config_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return defaults
        return _settings_patch(defaults, json.loads(disk), keep_mask=False)

    def _read_config(self):
        try:
            return self._load()
        except (ValueError, OSError, RecursionError) as exc:
            raise HTTPException(503, "IM Bot 配置不可读取") from exc

    @staticmethod
    def _public_config(settings, *, legacy=False):
        channels = {
            name: {key: (_MASK if value else "") if key in _SECRET_FIELDS else value
                   for key, value in values.items()
                   if not legacy or (key not in _PUSH_DEFAULTS and key not in _FEISHU_EXTRA_DEFAULTS and key != "brand"
                                     and (value or key in _DEFAULTS or key == "bot_username"))}
            for name, values in settings.items()
        }
        readiness = {}
        for name, values in settings.items():
            secret = _WEBHOOK_SECRETS.get(name, "verification_token")
            has_auth = bool(values[secret] or values["verification_token"])
            if name == "feishu" and not legacy and values.get("app_id") and values.get("app_secret"):
                has_auth = True
            elif name == "telegram" and not legacy and values.get("bot_token"):
                has_auth = True
            required = {"enabled": values["enabled"],
                        "verification_token" if legacy else secret: has_auth,
                        "allowed_senders": values["allowed_senders"]}
            missing = [key for key, value in required.items() if not value]
            readiness[name] = {"ready": not missing, "missing": missing}
        return {"channels": channels, "readiness": readiness,
                "capabilities": {name: dict(values) for name, values in _CHANNELS.items()},
                "safety": {"personal_wechat": {"supported": False, "guidance": "为保护账号，禁止个人微信逆向 Hook。"},
                           "require_allowlist": True}}

    def get_config(self, *, legacy=False):
        return self._public_config(self._read_config(), legacy=legacy)

    def update_config(self, payload, *, legacy=False):
        with self._config_lock:
            current = self._read_config()
            try:
                if "channels" in payload:
                    if set(payload) - {"channels", "capabilities", "readiness", "safety"}:
                        raise ValueError("IM Bot 配置包含未知字段")
                    payload = payload["channels"]
                settings = _settings_patch(current, payload, keep_mask=True)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            try:
                # 默认值由 _load 补齐，保留旧版配置文件结构。
                feishu = settings["feishu"]
                disk_feishu = {key: value for key, value in feishu.items()
                               if key not in _FEISHU_EXTRA_DEFAULTS or value != _FEISHU_EXTRA_DEFAULTS[key]}
                atomic_json_write(self.config_path, {**settings, "feishu": disk_feishu})
            except OSError as exc:
                raise HTTPException(503, "IM Bot 配置保存失败") from exc
        return self._public_config(settings, legacy=legacy)

    def _record(self, channel, direction, status, *, simulated=False, interaction_id=None):
        # 只保留操作结果元数据，消息、发送者输入及平台凭证不会进入审计缓冲。
        with self._event_lock:
            self._events.append({"timestamp": time.time(), "channel": channel, "direction": direction,
                                 "status": status, "simulated": simulated, "interaction_id": interaction_id})

    def events(self):
        with self._event_lock:
            return [dict(event) for event in self._events]

    def _decide(self, command, argument, event, simulate):
        request_id = event.metadata.get("request_id", "")
        platform_id = event.metadata.get("platform_event_id")
        is_card_action = event.type is MessageType.CARD
        if simulate or platform_id is None:
            return _decision(command, argument, request_id, is_card_action=is_card_action, simulate=simulate)

        with self._decision_lock:
            if platform_id:
                key = (event.source, platform_id)
            else:
                normalized = " ".join([command, *argument.split()])
                # 同一命令可用于不同闸门，卡片回执必须区分闸门编号及纯文本指令。
                fingerprint = json.dumps((normalized, request_id if is_card_action else None))
                digest = hashlib.sha256(fingerprint.encode("ascii")).digest()
                identity = (event.source, event.metadata["sender_id"], digest)
                bucket = int(time.monotonic() // _DECISION_BUCKET_SECONDS)
                key = (*identity, bucket)
                # 覆盖恰好跨越时间桶边界的重投。
                previous = self._decisions.get((*identity, bucket - 1))
                if previous is not None:
                    return previous
            if key not in self._decisions:
                self._decisions[key] = _decision(command, argument, request_id, is_card_action=is_card_action,
                                                 simulate=False)
                if len(self._decisions) > _MAX_DECISION_RECEIPTS:
                    self._decisions.popitem(last=False)
            return self._decisions[key]

    def _superagent(self, argument, event, project_id, simulate):
        channel = event.source if event.source in ("feishu", "wecom", "telegram") else "api"
        if simulate or not argument:
            from core.superagent import SuperAgentStore

            # Kernel 初始化会恢复排队任务，预览与用法查询只读取概览。
            overview = SuperAgentStore().overview()
            counts = f"运行中 {overview['running_count']} 项，待审批 {overview['pending_approval_count']} 项。"
            if not argument:
                return "ok", f"用法 /sa <目标>\n{counts}"
            return "ok", f"模拟预览（{channel}）\n{counts}\n目标 {argument}"

        kernel = self._superagent_getter() if self._superagent_getter is not None else None
        if kernel is None:
            return "unavailable", "SuperAgent 暂不可用。"

        result = kernel.dispatch(
            argument, channel=channel, thread_id=f"im:{event.source}:{event.target}" if event.target else "",
            sender_id=event.metadata.get("sender_id") or "default", project_id=project_id,
        )
        lines = [result["decision"]]
        lines.extend(f"{task['task_id']} · {task['title'][:64]}" for task in result["tasks"])
        if result["reply_text"]:
            lines.append(result["reply_text"])
        return "ok", "\n".join(lines)

    def _gpu_status(self, argument, simulate):
        alias = argument.strip()
        if alias and not SSH_ALIAS.fullmatch(alias):
            return "invalid", "用法 /gpu [节点别名]，例如 /gpu zju-57。"
        if simulate:
            scope = f"节点 {alias}" if alias else "已登记节点的数量与可用 GPU"
            return "ok", f"离线模拟 · 可查询{scope}，本次未执行 SSH 探查。"
        if self._gpu_overview_getter is None:
            return "unavailable", "GPU 查询暂不可用，请检查本机 GPU 集群配置。"
        try:
            overview = self._gpu_overview_getter(alias=alias or None)
            if overview is not None:
                status = (overview["nodes"][0]["status"] if alias and overview.get("nodes")
                          else overview.get("status", "ok"))
                return status, format_gpu_status_report(overview, requested_alias=alias)
        except Exception:
            pass  # 不将 SSH 异常或本机配置内容传给远端。
        return "unavailable", "GPU 查询暂不可用，请检查本机 GPU 集群配置。"

    def _research_reply(self, question, event, project_id):
        sender = event.metadata["sender_id"]
        try:
            result = (self._chat_runner or run_im_research_turn)(
                question, channel=event.source, chat_id=event.target, sender_id=sender,
                project_id=project_id, cancel_event=_IM_CANCEL_EVENT.get(),
            )
        except Exception:
            result = {"status": "error", "reply": "科研助手暂时无法完成本轮回答，请稍后重试。"}
        footer = runtime_footer()[:160]
        if result.get("sources_count"):
            footer += f" · 本地论文 {result['sources_count']} 篇"
        if result.get("tools_used"):
            footer += f" · 工具：{'、'.join(result['tools_used'])}"
        return _chat_delivery_reply(
            event, result.get("title", "科研助手"), result["reply"], result["status"], footer=footer)

    def _dispatch(self, event, project_id, *, simulate=False, bot_username=None, natural=False):
        command, argument = _command_parts(event.content, bot_username=bot_username)
        if command is None:
            return {"status": "ignored"}
        question = _research_question(event, command, argument, natural=natural and not simulate)
        if question and not simulate:
            return self._research_reply(question, event, project_id)
        if command in _RUNTIME_COMMANDS:
            feishu = event.source == "feishu"
            if command == "/model":
                status, body = _model_command(argument, simulate=simulate, feishu=feishu)
            else:
                status, body = _agent_squad_command(command, argument, simulate=simulate, feishu=feishu)
            if isinstance(body, _FeishuCommandBody):
                title = _RUNTIME_COMMANDS[command]
                reply = _chat_delivery_reply(event, title, body.body, status, feishu_extra_elements=body.extra_elements)
                if body.text_body is not None:
                    reply["text"] = f"{title}\n{sanitize_im_markdown(body.text_body)}\n\n{reply['footer']}"
                return reply
            return _chat_delivery_reply(event, _RUNTIME_COMMANDS[command], body, status)
        status = "ok"
        if command == "/help":
            title, body = "科研 Bot 命令", _HELP
        elif command == "/status":
            title, body = "科研状态", _status(project_id)
        elif command == "/ask":
            title = "科研助手"
            body = (f"离线模拟 · 当前项目 {project_id or '未绑定'}。将把问题交给本机科研助手。"
                    if argument else "用法 /ask <问题>")
        elif command == "/new":
            title = "科研助手"
            if simulate:
                body = "离线模拟 · 将清空当前会话上下文并新建科研对话。"
            else:
                reset_im_session(event.source, event.target, event.metadata["sender_id"])
                body = "已开启新的科研对话上下文，之前的历史记录已保存在桌面端「对话历史」中。"
        elif command in ("/approve", "/reject"):
            title = "工作流人工确认"
            status, body = self._decide(command, argument, event, simulate)
            if status == "decision_received" and command == "/reject":
                # 现有控制器只保存决定，原因仅在本次回复中显示。
                parts = argument.split(maxsplit=1)
                if len(parts) == 2:
                    body += f"\n本次拒绝原因 {parts[1][:200]}"
        elif command == "/metrics":
            title, body = "指标审计", _metrics(argument) if argument else "用法 /metrics <指标草案>"
        elif command == "/scoop":
            title, body = "竞品碰撞审计", _scoop(argument, project_id) if argument else "用法 /scoop <研究构想>"
        elif command == "/arxiv":
            title = "arXiv 论文"
            status, body = _arxiv(argument, simulate)
        elif command == "/gpu":
            title = "实验室 GPU 状态"
            status, body = self._gpu_status(argument, simulate)
        elif command in ("/sa", "/superagent"):
            title = "SuperAgent 总控"
            status, body = self._superagent(argument, event, project_id, simulate)
        else:
            title = "科研 Bot"
            body = f"当前项目 {project_id or '未绑定'}。可用命令\n{_HELP}"
        return _reply(event.source, title, body, status)

    def dispatch_command(self, sender_id, text, *, channel, project_id="", simulate=False, target=""):
        """供已验证身份的本机调用方派发指令。"""
        text = _clean_text(text)
        if channel not in _CHANNELS or not _id(sender_id) or not text.strip() or len(text) > _MAX_TEXT:
            raise HTTPException(422, "请提供有效的频道、发送者和指令文本")
        if not isinstance(project_id, str) or (project_id and not _id(project_id)):
            raise HTTPException(422, "项目 ID 无效")
        if not isinstance(target, str) or (target and not _id(target)):
            raise HTTPException(422, "会话 ID 无效")
        settings = self._read_config()[channel] if not project_id or channel == "telegram" else {}
        project_id = project_id or settings["default_project_id"]
        event = BridgeMessage(uuid4().hex, channel, target, content=text.strip(), metadata={"sender_id": _id(sender_id)})
        return self._run(event, project_id, simulate=simulate, bot_username=settings.get("bot_username"))

    def _run(self, event, project_id, *, simulate=False, bot_username=None, natural=False):
        interaction_id = uuid4().hex
        self._record(event.source, "inbound", "accepted", simulated=simulate, interaction_id=interaction_id)
        try:
            result = self._dispatch(event, project_id, simulate=simulate, bot_username=bot_username, natural=natural)
        except (ValueError, RecursionError):
            result = _reply(event.source, "科研 Bot", "指令参数无法读取，请核对格式。", "invalid")
        except (OSError, sqlite3.Error):
            result = _reply(event.source, "科研 Bot", "本机数据暂时不可用。", "unavailable")
        self._record(event.source, "outbound", result["status"], simulated=simulate, interaction_id=interaction_id)
        return result

    def webhook(self, channel, payload, bridge_token, telegram_secret):
        return self._handle_inbound(channel, payload, bridge_token, telegram_secret)

    def handle_polled_update(self, channel, payload):
        """仅供已由平台认证的本机连接器调用，仍执行频道和白名单检查。"""
        if channel not in ("telegram", "feishu"):
            raise HTTPException(404, "未知本机 IM Bot 频道")
        return self._handle_inbound(channel, payload, None, None, polled=True)

    def _handle_inbound(self, channel, payload, bridge_token, telegram_secret, *, polled=False):
        if channel not in _CHANNELS:
            raise HTTPException(404, "未知 IM Bot 频道")
        settings = self._read_config()[channel]
        secret = _WEBHOOK_SECRETS.get(channel)
        expected = settings.get(secret) or settings["verification_token"]
        handshake = not polled and channel == "feishu" and payload.get("type") == "url_verification"
        if not handshake and not settings["enabled"]:
            self._record(channel, "inbound", "disabled")
            raise HTTPException(403, "频道未启用")
        if not polled:
            received = _verification_token(channel, payload)
            if channel == "telegram" and telegram_secret is not None:
                received = telegram_secret
            elif not handshake and bridge_token is not None:
                received = bridge_token
            if (expected and not _token_matches(expected, received)) or (not expected and not handshake):
                self._record(channel, "inbound", "invalid_token")
                raise HTTPException(403, "频道令牌无效或未配置")
        try:
            event = parse_inbound_event(channel, payload)
            if isinstance(event, dict) and not handshake:
                raise ValueError("本机连接器只接收指令事件")
        except (ValueError, RecursionError) as exc:
            self._record(channel, "inbound", "invalid_payload")
            raise HTTPException(422, "IM Bot 事件格式无效") from exc
        if handshake:
            self._record(channel, "inbound", "url_verification")
            self._record(channel, "outbound", "challenge")
            return event
        if event.metadata["sender_id"] not in settings["allowed_senders"]:
            self._record(channel, "inbound", "sender_denied")
            raise HTTPException(403, "发送者不在白名单中")
        result = self._run(event, settings["default_project_id"], bot_username=settings.get("bot_username"),
                           natural=polled)
        if result["status"] == "ignored":
            return result
        callback = event.metadata.get("callback")
        if channel == "feishu":
            async_gpu_callback = callback and polled and _command_parts(event.content)[0] == "/gpu"
            if "delivery" not in result and ((not callback and event.target) or async_gpu_callback
                    or (polled and _command_parts(event.content)[0] == "/new")):
                _address_reply(channel, event.target, event.metadata["sender_id"], result)
        if callback == "feishu_v2":
            result["card"] = {"type": "raw", "data": result["card"]}
        if channel == "telegram":
            if event.target:
                _address_reply(channel, event.target, event.metadata["sender_id"], result)
            elif event.metadata["inline_message_id"]:
                inline = {"method": "editMessageText", "inline_message_id": event.metadata["inline_message_id"]}
                result.update(inline)
                if deliveries := result.get("deliveries"):
                    deliveries[0].update(inline)
                    for part in deliveries[1:]:
                        _address_reply(channel, event.metadata["sender_id"], "", part)
            # 轮询或中继连接器可在发送完整回复的同时结束客户端的等待动画。
            if event.metadata["callback_query_id"]:
                result["acknowledgement"] = {"method": "answerCallbackQuery",
                                             "callback_query_id": event.metadata["callback_query_id"]}
                if deliveries := result.get("deliveries"):
                    deliveries[0]["acknowledgement"] = result["acknowledgement"]
        return result


def _local(request: Request):
    host = request.url.hostname
    origin = request.headers.get("origin")
    peer = request.client.host if request.client else ""
    # Starlette 的进程内 TestClient 无真实套接字地址。
    in_process = peer == "testclient" and host == "testserver"
    try:
        loopback = ip_address(peer).is_loopback
    except ValueError:
        loopback = False
    if (not (in_process or (loopback and host in {"localhost", "127.0.0.1", "::1"}))
            or (origin is not None and origin != f"{request.url.scheme}://{request.url.netloc}")
            or request.headers.get("sec-fetch-site") in {"cross-site", "same-site"}
            or "forwarded" in request.headers or "x-forwarded-for" in request.headers):
        raise HTTPException(403, "此 IM Bot 接口仅供本机同源页面使用")


class _LocalIMRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request):
            try:
                response = await handler(request)
            except StarletteHTTPException as exc:
                exc.headers = {**(exc.headers or {}), **_NO_STORE}
                raise
            except RequestValidationError as exc:
                response = await request_validation_exception_handler(request, exc)
            except Exception as exc:
                # 内部异常可能携带请求或凭证，日志和响应只使用安全信息。
                logging.getLogger(__name__).error("IM Bot 本机接口执行失败 (%s)", type(exc).__name__)
                response = JSONResponse({"detail": "IM Bot 本机接口执行失败"}, status_code=500)
            response.headers.update(_NO_STORE)
            return response

        return handle


_CONNECTOR_MODES = {"telegram": "long_polling", "feishu": "websocket", "wecom": "webhook_bridge"}
_CONNECTOR_KEYS = {"telegram": ("bot_token",), "feishu": ("app_id", "app_secret")}
_CONNECTOR_NAMES = {"telegram": "Telegram", "feishu": "飞书"}
_PUSH_CHANNELS = ("feishu", "telegram")
_FEISHU_SDK_GUIDANCE = (
    "本机未安装 lark-oapi，可运行 pip install lark-oapi 启用免公网 IP 飞书长连接，"
    "或使用 /api/im-bot/webhook/feishu 桥接模式"
)
_BACKOFF = (2, 5, 15, 30)
_FEISHU_LOOP_LOCK = threading.Lock()
_FEISHU_DISCOVERY_TIMEOUT = 5
_FEISHU_ORIGINS = {"feishu": "https://open.feishu.cn", "lark": "https://open.larksuite.com"}
_TELEGRAM_CHAT = re.compile(r"(?:-?[1-9][0-9]{0,19}|@[A-Za-z][A-Za-z0-9_]{4,31})")
_IM_CANCEL_EVENT: ContextVar[threading.Event | None] = ContextVar("im_cancel_event", default=None)


async def _connector_http(url, *, method, payload, timeout, headers=None):
    # 直接使用 transport，避免 AsyncClient 的请求日志记录含令牌的 Telegram URL。
    request = httpx.Request(method, url, json=payload, headers=headers,
                            extensions={"timeout": httpx.Timeout(timeout).as_dict()})
    platform = "Telegram" if request.url.host == "api.telegram.org" else "Feishu"
    try:
        async with httpx.AsyncHTTPTransport() as transport:
            response = await transport.handle_async_request(request)
            try:
                if not response.is_success:
                    raise RuntimeError(f"{platform} API returned HTTP {response.status_code}")
                await response.aread()
                return response.json()
            finally:
                await response.aclose()
    except (httpx.HTTPError, ValueError):
        pass
    # 在 except 外抛出，避免新异常保留可能含完整 URL 的底层异常。
    raise RuntimeError(f"{platform} API request failed")


@dataclass(repr=False)
class _ConnectorRun:
    state: str = "stopped"
    started_at: float | None = None
    last_poll_at: float | None = None
    last_catchup_at: float | None = None
    last_catchup_count: int = 0
    messages_handled: int = 0
    last_error: str | None = None
    stop: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None
    credentials: tuple[str, ...] = ()
    brand: str = "feishu"
    next_offset: int = 0
    chat_locks: WeakValueDictionary = field(default_factory=WeakValueDictionary)


class _FeishuEvents:
    def __init__(self, handler):
        self._handler = handler

    def _do_without_validation(self, body):
        # SDK 已验证 WebSocket 会话，保留原始事件结构供网关解析文本及卡片回调。
        return self._handler(json.loads(body))


class IMConnectorManager:
    """每个频道最多运行一个线程，停止中的线程退出后才可重启。

    http_fn 接收 URL、method、payload、timeout 及可选 headers，返回 JSON 对象或其 awaitable。
    """

    def __init__(self, gateway: IMBotGateway, *, http_fn=_connector_http):
        self.gateway = gateway
        self._catchup_store = FeishuCatchupStore()
        self._http_fn = http_fn
        self._lock = threading.RLock()
        self._runs = {channel: _ConnectorRun() for channel in _CONNECTOR_MODES}
        self._runs["wecom"].state = "webhook_only"
        self._closing = False

    def _snapshot(self, channel, run):
        active = run.thread is not None
        status = {"state": run.state, "mode": _CONNECTOR_MODES[channel], "active": active,
                  "connecting": active and run.last_poll_at is None and run.last_error is None and not run.stop.is_set(),
                  "stopping": active and run.stop.is_set(), "started_at": run.started_at,
                  "last_poll_at": run.last_poll_at, "messages_handled": run.messages_handled,
                  "last_error": run.last_error}
        if channel == "wecom":
            status["guidance"] = "请使用支持微信互通的企业微信官方桥接 /api/im-bot/webhook/wecom。"
        if channel == "feishu":
            status.update(last_catchup_at=run.last_catchup_at, last_catchup_count=run.last_catchup_count)
        return status

    def status(self):
        with self._lock:
            return {channel: self._snapshot(channel, run) for channel, run in self._runs.items()}

    @staticmethod
    def _push_recipients(channel, settings, require_gpu_flag):
        name = _CONNECTOR_NAMES[channel]
        if not settings["enabled"]:
            return [], f"请先启用{name}频道，并保存 IM 配置。"
        if require_gpu_flag and not settings["push_gpu_alerts"]:
            return [], f"请在{name}频道开启 GPU 持续空转告警。"
        if not all(settings[key] for key in _CONNECTOR_KEYS[channel]):
            credentials = "App ID / App Secret" if channel == "feishu" else "Bot Token"
            return [], f"请填写{name}的 {credentials}，并保存 IM 配置。"
        recipients = [settings["alert_chat_id"]] if settings["alert_chat_id"] else settings["allowed_senders"]
        if channel == "telegram":
            recipients = [value for value in recipients if _TELEGRAM_CHAT.fullmatch(value)]
        if not recipients:
            return [], f"请在{name}白名单或推送目标会话中填写有效的接收人 ID。"
        return list(dict.fromkeys(recipients))[:20], ""

    def ready_push_channels(self, require_gpu_flag: bool = True) -> list[str]:
        try:
            settings = self.gateway._read_config()
        except HTTPException:
            return []
        return [channel for channel in _PUSH_CHANNELS
                if self._push_recipients(channel, settings[channel], require_gpu_flag)[0]]

    def push_alert(self, title: str, body: str, *, severity: str = "info",
                   channels: list[str] | None = None, require_gpu_flag: bool = False) -> dict:
        """主动推送使用本次读取的配置，与收消息的连接器独立运行。"""
        outcomes = {}
        explicit = channels is not None
        requested = _PUSH_CHANNELS if channels is None else dict.fromkeys(channels)
        targets = []
        try:
            settings = self.gateway._read_config()
        except HTTPException:
            settings = {}
        for channel in requested:
            if channel not in _CONNECTOR_NAMES:
                outcomes["unsupported"] = {"sent": 0, "failed": 1, "detail": "该频道不支持主动推送。"}
                continue
            values = settings.get(channel)
            if values is None:
                recipients, detail = [], "IM Bot 配置不可读取。"
            else:
                if not explicit and (not values["enabled"] or (require_gpu_flag and not values["push_gpu_alerts"])):
                    continue
                recipients, detail = self._push_recipients(channel, values, require_gpu_flag)
            if recipients:
                targets.append((channel, values, recipients))
            else:
                outcomes[channel] = {"sent": 0, "failed": 1, "detail": detail}

        cancel = _IM_CANCEL_EVENT.get()

        async def deliver():
            results = await asyncio.gather(*(self._push_channel(
                channel, values, recipients, title, body, severity, cancel,
            ) for channel, values, recipients in targets))
            return dict(zip((channel for channel, _, _ in targets), results))

        if targets:
            if cancel is None:
                outcomes.update(asyncio.run(deliver()))
            else:
                # 守护停止时取消在途请求，系统 DNS 查询由系统自行收尾。
                loop = asyncio.new_event_loop()
                try:
                    outcomes.update(loop.run_until_complete(deliver()))
                finally:
                    loop.close()
        for channel, result in outcomes.items():
            if channel in _CONNECTOR_NAMES:
                self.gateway._record(channel, "push", "ok" if result["sent"] else "failed")
        sent = sum(result["sent"] for result in outcomes.values())
        failed = sum(result["failed"] for result in outcomes.values())
        cancelled = sum(result.get("cancelled", 0) for result in outcomes.values())
        details = [result["detail"] for result in outcomes.values() if result["detail"]]
        detail = " ".join(details) if details else (
            "测试或告警消息已送达。" if sent else "请先启用并配置飞书或 Telegram 推送。"
        )
        return {"status": "ok" if sent else "failed", "sent": sent, "failed": failed, "cancelled": cancelled,
                "detail": detail, "channels": outcomes}

    async def _push_channel(self, channel, settings, recipients, title, body, severity, cancel):
        failure = ("飞书发送失败，请检查网络、应用凭证、机器人发送权限及接收人 ID。"
                   if channel == "feishu" else "Telegram 发送失败，请检查网络、Bot Token 及会话 ID。")
        tasks = []

        async def send():
            reply = _reply(channel, title, body, "ok", severity=severity)
            if channel == "feishu":
                brand = settings["brand"] or "feishu"
                token = await self._feishu_token(settings["app_id"], settings["app_secret"], brand=brand)
                content = json.dumps(reply["card"], ensure_ascii=False)
                messages = [self._feishu_send(token, {
                    "receive_id_type": ("chat_id" if rid.startswith("oc_") else
                                        "open_id" if rid.startswith("ou_") else "user_id"),
                    "receive_id": rid, "msg_type": "interactive", "content": content,
                }, brand=brand) for rid in recipients]
            else:
                endpoint = "https://api.telegram.org/bot" + quote(settings["bot_token"], safe=":")
                messages = [self._telegram_api(endpoint, "sendMessage",
                                           payload={"chat_id": rid, "text": reply["text"]}) for rid in recipients]
            tasks.extend(asyncio.create_task(message) for message in messages)
            await asyncio.gather(*tasks, return_exceptions=True)

        try:
            if cancel is None:
                await send()
            else:
                await self._until_stopped(cancel, send())
        except Exception:
            return {"sent": 0, "failed": len(recipients), "cancelled": 0, "detail": failure}
        cancelled = sum(task.cancelled() for task in tasks) + len(recipients) - len(tasks)
        failed = sum(not task.cancelled() and task.exception() is not None for task in tasks)
        detail = " ".join(message for message in (failure if failed else "", "部分或全部推送已取消。" if cancelled else "")
                          if message)
        return {"sent": len(recipients) - failed - cancelled, "failed": failed, "cancelled": cancelled, "detail": detail}

    def _require_channel(self, channel):
        if channel not in self._runs:
            raise HTTPException(404, "未知 IM Bot 频道")

    def start(self, channel):
        with self._lock:
            self._require_channel(channel)
            previous = self._runs[channel]
            if channel == "wecom" or previous.thread is not None:
                return self._snapshot(channel, previous)
            if self._closing:
                raise HTTPException(503, "IM Bot 正在关闭")
            settings = self.gateway._read_config()[channel]
            name = _CONNECTOR_NAMES[channel]
            keys = _CONNECTOR_KEYS[channel]
            credentials = tuple(settings[key] for key in keys)
            if not settings["enabled"] or not all(credentials):
                raise HTTPException(400, f"请启用{name}频道并保存 {'、'.join(keys)} 后再启动长连接")
            if channel == "feishu" and "lark_oapi" not in sys.modules and find_spec("lark_oapi") is None:
                self._runs[channel] = run = _ConnectorRun(state="sdk_missing", last_error=_FEISHU_SDK_GUIDANCE)
                return self._snapshot(channel, run)
            run = _ConnectorRun(credentials=credentials, brand=settings.get("brand") or "feishu")
            if channel == "telegram" and previous.credentials == credentials:
                run.next_offset = previous.next_offset
            self._runs[channel] = run
            run.started_at = time.time()
            if channel == "telegram":
                run.state = "running"
            run.thread = threading.Thread(target=self._worker, args=(channel, run), daemon=True,
                                          name=f"im-bot-{channel}")
            try:
                run.thread.start()
            except RuntimeError:
                run.thread = None
                run.state = "error"
                run.last_error = "本机连接器线程启动失败"
            return self._snapshot(channel, run)

    def stop(self, channel):
        with self._lock:
            self._require_channel(channel)
            run = self._runs[channel]
            thread = run.thread
            if thread is not None:
                run.stop.set()
            elif channel != "wecom":
                run.state, run.last_error = "stopped", None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1)
        with self._lock:
            return self._snapshot(channel, self._runs[channel])

    def config_changed(self):
        with self._lock:
            settings = self.gateway._read_config()
            for channel, keys in _CONNECTOR_KEYS.items():
                run = self._runs[channel]
                values = settings[channel]
                if run.thread and (not values["enabled"] or tuple(values[key] for key in keys) != run.credentials
                                   or (values.get("brand") or "feishu") != run.brand):
                    run.stop.set()

    def shutdown(self):
        with self._lock:
            self._closing = True
            threads = [run.thread for run in self._runs.values() if run.thread is not None]
            for run in self._runs.values():
                if run.thread is not None:
                    run.stop.set()
        deadline = time.monotonic() + 2
        for thread in threads:
            if thread is not threading.current_thread():
                thread.join(max(0, deadline - time.monotonic()))

    def reopen(self):
        with self._lock:
            self._closing = False

    def auto_start_enabled(self) -> list[str]:
        """应用启动时自动拉起已启用且凭据齐全的本机长连接频道。"""
        started = []
        try:
            settings = self.gateway._read_config()
        except HTTPException:
            return started
        for channel, keys in _CONNECTOR_KEYS.items():
            values = settings.get(channel) or {}
            if not values.get("enabled") or not all(values.get(key) for key in keys):
                continue
            try:
                snap = self.start(channel)
                if snap.get("active") or snap.get("state") == "running":
                    started.append(channel)
            except Exception:
                pass
        return started

    def _worker(self, channel, run):
        try:
            if channel == "feishu":
                try:
                    sdk = import_module("lark_oapi")
                except ModuleNotFoundError as exc:
                    if exc.name != "lark_oapi":
                        raise
                    with self._lock:
                        run.state, run.last_error = "sdk_missing", _FEISHU_SDK_GUIDANCE
                        run.started_at = None
                    return
                loop = asyncio.new_event_loop()
                try:
                    loop.run_until_complete(self._until_stopped(run.stop, self._feishu_loop(run, sdk)))
                finally:
                    try:
                        loop.run_until_complete(loop.shutdown_asyncgens())
                    finally:
                        # 发现任务已取消。原生 DNS 查询可能还在系统执行器中，关闭循环时无需等待它返回。
                        loop.close()
            else:
                asyncio.run(self._until_stopped(run.stop, self._telegram_loop(run)))
        except Exception:
            # SDK 和 HTTP 异常可能含完整 URL、凭证或消息。界面和日志只用固定文案。
            with self._lock:
                run.state, run.last_error = "error", f"{_CONNECTOR_NAMES[channel]} 连接器启动或运行失败"
        finally:
            with self._lock:
                if run.stop.is_set():
                    run.state, run.last_error = "stopped", None
                run.thread = None

    @staticmethod
    async def _until_stopped(stop, operation):
        task = asyncio.create_task(operation)
        while not task.done() and not stop.is_set():
            await asyncio.wait((task,), timeout=0.05)
        if stop.is_set() and task.cancel():
            await asyncio.gather(task, return_exceptions=True)
            return None
        return await task

    async def _request(self, url, *, method="POST", payload=None, timeout=8, headers=None):
        args = {"method": method, "payload": payload, "timeout": timeout}
        if headers is not None:
            args["headers"] = headers
        result = self._http_fn(url, **args)
        return await result if isawaitable(result) else result

    def _poll_ok(self, run):
        with self._lock:
            run.state, run.last_error = "running", None
            run.last_poll_at = time.time()

    def _poll_error(self, run, message):
        with self._lock:
            run.state, run.last_error = "error", message

    def _handle_update(self, channel, run, update):
        if run.stop.is_set():
            return None
        try:
            result = self.gateway.handle_polled_update(channel, update)
        except HTTPException as exc:
            if exc.status_code in (403, 422):  # 已由网关记录禁用、白名单拒绝或格式无效。
                return {}
            raise
        if result.get("status") != "ignored":
            with self._lock:
                run.messages_handled += 1
        return result

    async def _handle_gpu_query(self, channel, run, update, cancel):
        token = _IM_CANCEL_EVENT.set(cancel)
        try:
            if channel == "feishu":
                return await self._feishu_thread_update(run, update, cancel)
            return await asyncio.to_thread(self._handle_update, channel, run, update)
        finally:
            _IM_CANCEL_EVENT.reset(token)

    async def _feishu_thread_update(self, run, payload, cancel):
        loop = asyncio.get_running_loop()
        worker = loop.run_in_executor(None, copy_context().run, self._handle_update, "feishu", run, payload)
        try:
            return await asyncio.shield(worker)
        except asyncio.CancelledError:
            cancel.set()
            # 线程退出前保留消息认领，避免重连或手动补拉同时执行同一条指令。
            while not worker.done():
                try:
                    await asyncio.shield(worker)
                except asyncio.CancelledError:
                    continue
                except Exception:
                    break
            if not worker.cancelled():
                worker.exception()
            raise

    async def _handle_research_chat(self, channel, run, payload, cancel_chats, *, endpoint=None):
        try:
            event = parse_inbound_event(channel, payload)
            # 手动补拉从 HTTP 事件循环运行，asyncio 锁只能在所属循环内使用。
            key = (asyncio.get_running_loop(), channel, event.target or event.metadata["sender_id"])
            lock = run.chat_locks.setdefault(key, asyncio.Lock())
            async with lock:
                if run.stop.is_set() or cancel_chats.is_set():
                    return False
                token = _IM_CANCEL_EVENT.set(cancel_chats)
                try:
                    if channel == "feishu":
                        reply = await self._feishu_thread_update(run, payload, cancel_chats)
                    else:
                        reply = await asyncio.to_thread(self._handle_update, channel, run, payload)
                finally:
                    _IM_CANCEL_EVENT.reset(token)
                if channel == "feishu":
                    return await self._deliver_feishu_update(run, reply, cancel_chats)
                if not reply or reply.get("status") == "cancelled":
                    return
                for part in reply.get("deliveries") or [reply]:
                    if run.stop.is_set() or cancel_chats.is_set():
                        return
                    await self._telegram_reply(endpoint, part, run)
        except Exception:
            self.gateway._record(channel, "delivery", "failed")
            return False

    async def _telegram_api(self, endpoint, method, *, query=None, payload=None):
        url = f"{endpoint}/{method}"
        if query is not None:
            url += "?" + urlencode(query)
        result = await self._request(url, method="GET" if query is not None else "POST",
                                     payload=payload, timeout=25 if query is not None else 8)
        if _obj(result).get("ok") is not True:
            raise ValueError("Telegram API 未确认请求")
        return result.get("result")

    async def _telegram_loop(self, run):
        endpoint = "https://api.telegram.org/bot" + quote(run.credentials[0], safe=":")
        cancel_chats = threading.Event()
        chat_tasks = set()
        try:
            await self._telegram_poll(run, endpoint, cancel_chats, chat_tasks)
        finally:
            cancel_chats.set()
            for task in chat_tasks:
                task.cancel()
            await asyncio.gather(*chat_tasks, return_exceptions=True)

    async def _telegram_poll(self, run, endpoint, cancel_chats, chat_tasks):
        failures = 0
        while not run.stop.is_set():
            try:
                updates = await self._telegram_api(endpoint, "getUpdates", query={
                    "timeout": 20, "offset": run.next_offset,
                    "allowed_updates": json.dumps(["message", "callback_query"]),
                })
                if not isinstance(updates, list):
                    raise ValueError("Telegram 更新格式无效")
                self._poll_ok(run)
                failures = 0
                for update in updates:
                    if run.stop.is_set():
                        break
                    update_id = _obj(update).get("update_id")
                    if type(update_id) is not int or update_id < run.next_offset:
                        continue
                    if _is_async_im_command("telegram", update):
                        task = asyncio.create_task(self._handle_research_chat(
                            "telegram", run, update, cancel_chats, endpoint=endpoint))
                        chat_tasks.add(task)
                        task.add_done_callback(chat_tasks.discard)
                        run.next_offset = update_id + 1
                        continue
                    if _is_gpu_query("telegram", update):
                        callback_id = _id(_obj(update.get("callback_query")).get("id"))
                        if callback_id:
                            await self._telegram_reply(endpoint, {
                                "acknowledgement": {"callback_query_id": callback_id},
                            }, run)
                        reply = await self._handle_gpu_query("telegram", run, update, run.stop)
                        if callback_id and reply:
                            reply.pop("acknowledgement", None)
                    else:
                        reply = self._handle_update("telegram", run, update)
                    if reply is None:
                        break
                    # 指令可能已写入本机工作流，发送失败也不得重放该指令。
                    run.next_offset = update_id + 1
                    await self._telegram_reply(endpoint, reply, run)
                await asyncio.sleep(0)
            except Exception:
                self._poll_error(run, "Telegram 长轮询失败，将自动重试。请检查网络、Bot Token 和 Webhook 设置")
                await asyncio.sleep(_BACKOFF[min(failures, len(_BACKOFF) - 1)])
                failures += 1

    async def _telegram_reply(self, endpoint, reply, run):
        ack = reply.get("acknowledgement")
        requests = []
        if ack:
            requests.append(("answerCallbackQuery", {"callback_query_id": ack["callback_query_id"]}))
        method = reply.get("method")
        if method == "sendMessage":
            requests.append((method, {"chat_id": reply["chat_id"], "text": reply["text"]}))
        elif method == "editMessageText":
            requests.append((method, {"inline_message_id": reply["inline_message_id"], "text": reply["text"]}))
        failed = False
        for method, payload in requests:
            if run.stop.is_set():
                return
            try:
                await self._telegram_api(endpoint, method, payload=payload)
            except Exception:
                failed = True
        if failed:
            with self._lock:
                run.last_error = "Telegram 回复发送失败"
            self.gateway._record("telegram", "delivery", "failed")

    async def _feishu_loop(self, run, sdk):
        # 官方 Client 的 start() 使用模块级事件循环且没有 stop()。
        # 在专属线程内驱动同一 Client 的连接、接收和心跳，关闭时归还 SDK 循环。
        if not _FEISHU_LOOP_LOCK.acquire(blocking=False):
            self._poll_error(run, "已有飞书 SDK 长连接在运行")
            return
        try:
            ws_module = import_module("lark_oapi.ws.client")
            previous = ws_module.loop
            ws_module.loop = asyncio.get_running_loop()
            try:
                failures = 0
                while not run.stop.is_set():
                    connected = await self._feishu_session(run, sdk, ws_module)
                    if connected:
                        failures = 0
                    if run.stop.is_set():
                        break
                    self._poll_error(run, "飞书长连接不可用，将自动重试。请检查网络和应用长连接配置")
                    await asyncio.sleep(_BACKOFF[min(failures, len(_BACKOFF) - 1)])
                    failures += 1
            finally:
                ws_module.loop = previous
        finally:
            _FEISHU_LOOP_LOCK.release()

    async def _feishu_session(self, run, sdk, ws_module):
        cancel_chats = threading.Event()
        query_lock = asyncio.Lock()
        session_tasks: set[asyncio.Task] = set()
        loop = asyncio.get_running_loop()
        previous_factory = loop.get_task_factory()

        def hold(task):
            if task not in session_tasks:
                session_tasks.add(task)
                task.add_done_callback(session_tasks.discard)
            return task

        def track(coro):
            return hold(loop.create_task(coro))

        def task_factory(loop, coro, **kwargs):
            # SDK 的 _connect 和接收循环也会直接调用 loop.create_task。
            task = (previous_factory(loop, coro, **kwargs) if previous_factory else
                    asyncio.Task(coro, loop=loop, **kwargs))
            return hold(task)

        async def reply_to_gpu_query(payload):
            async with query_lock:
                await self._process_feishu_message(run, payload, cancel_chats)

        def finish_delivery(task, meta):
            completed = False
            try:
                if not task.cancelled():
                    completed = task.result()
            except Exception:
                self.gateway._record("feishu", "delivery", "failed")
            finally:
                self._finish_feishu_message(meta, completed)

        def on_event(payload):
            if run.stop.is_set():
                return None
            self._poll_ok(run)
            if _is_gpu_query("feishu", payload):
                # SDK 回调先返回确认，SSH 与发送卡片在事件循环之外或异步执行。
                track(reply_to_gpu_query(payload))
                return None
            if _is_async_im_command("feishu", payload):
                track(self._process_feishu_message(run, payload, cancel_chats))
                return None
            meta = _feishu_message_meta(payload)
            if not self._catchup_store.claim_message(*meta[:2]):
                return None
            try:
                reply = self._handle_update("feishu", run, payload)
                if reply and reply.get("delivery"):
                    task = track(self._deliver_feishu_update(run, reply, cancel_chats))
                    task.add_done_callback(lambda task: finish_delivery(task, meta))
                    return None
                self._finish_feishu_message(meta, reply is not None and reply.get("status") != "cancelled")
            except Exception:
                self._catchup_store.release_message(*meta[:2])
                raise
            if not reply:
                return None
            if _obj(_obj(payload).get("header")).get("event_type") == "card.action.trigger" and reply.get("card"):
                return {"card": reply["card"]}
            return None

        client = sdk.ws.Client(*run.credentials, event_handler=_FeishuEvents(on_event),
                               auto_reconnect=False, log_level=sdk.LogLevel.CRITICAL)
        receive = asyncio.Event()
        original_receive = client._receive_message_loop

        async def receive_until_closed():
            try:
                await original_receive()
            except Exception:
                pass  # 外层循环统一提示可重试的断连，SDK 异常可能含凭证。
            finally:
                receive.set()

        client._receive_message_loop = receive_until_closed
        loop.set_task_factory(task_factory)
        connected = False
        try:
            # SDK 在 _connect() 内同步发现端点。先用可取消的 HTTP 完成发现，再交回 SDK 握手。
            app_id, app_secret = run.credentials
            endpoint = await asyncio.wait_for(self._request(
                f"{_FEISHU_ORIGINS[run.brand]}/callback/ws/endpoint",
                payload={"AppID": app_id, "AppSecret": app_secret},
                headers={"locale": "zh"},
                timeout=_FEISHU_DISCOVERY_TIMEOUT,
            ), timeout=_FEISHU_DISCOVERY_TIMEOUT)
            data = _obj(_obj(endpoint).get("data"))
            url = _str(data.get("URL"))
            if _obj(endpoint).get("code") != 0 or not url.startswith("wss://"):
                raise ValueError("飞书未返回有效的长连接端点")
            if isinstance(data.get("ClientConfig"), dict):
                client._configure(ws_module.ClientConfig(data["ClientConfig"]))
            if run.stop.is_set():
                return False
            client._get_conn_url = lambda: url
            await client._connect()
            connected = True
            self._poll_ok(run)
            track(client._ping_loop())
            try:
                catchup_enabled = self.gateway._read_config()["feishu"]["catchup_missed_messages"]
            except HTTPException:
                catchup_enabled = False
            if catchup_enabled:
                track(self._run_feishu_catchup(run, cancel_chats))
            await receive.wait()
        except Exception:
            pass  # 交由外层循环按退避策略重试。
        finally:
            cancel_chats.set()
            try:
                while session_tasks:
                    tasks = list(session_tasks)
                    for task in tasks:
                        task.cancel()
                    _, pending = await asyncio.wait(tasks, timeout=0.05)
                    for task in pending:
                        task.cancel()  # SDK 心跳的 finally 可再次进入 sleep。
                    await asyncio.gather(*tasks, return_exceptions=True)
                    session_tasks.difference_update(tasks)
            finally:
                loop.set_task_factory(previous_factory)
            try:
                await asyncio.wait_for(client._disconnect(), timeout=1)
            except Exception:
                pass
        return connected

    def _finish_feishu_message(self, meta, completed):
        if completed:
            self._catchup_store.commit_message(*meta)
        else:
            self._catchup_store.release_message(*meta[:2])

    async def _deliver_feishu_update(self, run, reply, cancel_chats):
        if reply is None or reply.get("status") == "cancelled":
            return False
        for part in reply.get("deliveries") or [reply]:
            if delivery := part.get("delivery"):
                if run.stop.is_set() or cancel_chats.is_set():
                    return False
                if await self._feishu_reply(run, delivery) is False:
                    return False
        return True

    async def _process_feishu_message(self, run, payload, cancel_chats):
        """返回 True 表示已处理，False 表示可重试，None 表示重复。"""
        if run.stop.is_set() or cancel_chats.is_set():
            return False
        meta = _feishu_message_meta(payload)
        if not self._catchup_store.claim_message(*meta[:2]):
            return None
        completed = False
        try:
            if _is_gpu_query("feishu", payload):
                reply = await self._handle_gpu_query("feishu", run, payload, cancel_chats)
                completed = await self._deliver_feishu_update(run, reply, cancel_chats)
            elif _is_async_im_command("feishu", payload):
                completed = await self._handle_research_chat("feishu", run, payload, cancel_chats)
            else:
                reply = await self._feishu_thread_update(run, payload, cancel_chats)
                completed = await self._deliver_feishu_update(run, reply, cancel_chats)
        except Exception:
            self.gateway._record("feishu", "delivery", "failed")
        finally:
            self._finish_feishu_message(meta, completed)
        return completed

    async def _feishu_history(self, brand, token, chat_id, start_sec, stop, cancel):
        query = {"container_id_type": "chat", "container_id": chat_id, "start_time": start_sec,
                 "sort_type": "ByCreateTimeAsc", "page_size": 20}
        items = []
        page_tokens = set()
        while not stop.is_set() and not cancel.is_set():
            response = _obj(await self._request(
                f"{_FEISHU_ORIGINS[brand]}/open-apis/im/v1/messages?{urlencode(query)}",
                method="GET", headers={"Authorization": f"Bearer {token}"},
            ))
            data = _obj(response.get("data"))
            if response.get("code") != 0 or not isinstance(data.get("items"), list):
                return None
            items.extend(data["items"])
            if not data.get("has_more"):
                return items
            page_token = _str(data.get("page_token"))
            if not page_token or page_token in page_tokens:
                return None
            page_tokens.add(page_token)
            query["page_token"] = page_token
        return None

    async def _run_feishu_catchup(self, run, cancel_chats=None, *, force=False) -> dict:
        cancel_chats = cancel_chats if cancel_chats is not None else threading.Event()
        skipped = {"status": "skipped", "replayed": 0}
        if run.stop.is_set() or cancel_chats.is_set():
            return skipped
        try:
            settings = self.gateway._read_config()["feishu"]
        except HTTPException:
            return {"status": "error", "replayed": 0}
        credentials = (settings["app_id"], settings["app_secret"])
        if not settings["enabled"] or not all(credentials) or not (force or settings["catchup_missed_messages"]):
            return skipped
        brand = settings["brand"] or "feishu"
        if run.credentials != credentials or run.brand != brand:
            return skipped
        alert_chat_id = settings["alert_chat_id"]
        chat_ids = self._catchup_store.known_chat_ids(extra_chat_ids=[alert_chat_id])
        # 已知会话的游标时间可用于优先补拉近期活跃会话。
        chat_ids = sorted(reversed(chat_ids),
                          key=lambda chat_id: self._catchup_store.get_chat_state(chat_id)["last_create_time_ms"],
                          reverse=True)[:20]
        replayed = 0
        if chat_ids:
            try:
                token = await self._feishu_token(*credentials, brand=brand)
            except Exception:
                self.gateway._record("feishu", "catchup", "failed")
                return {"status": "error", "replayed": 0, "chats": len(chat_ids)}
            for chat_id in chat_ids:
                if run.stop.is_set() or cancel_chats.is_set():
                    break
                state = self._catchup_store.get_chat_state(chat_id)
                now_ms = int(time.time() * 1000)
                start_ms = max(now_ms - DEFAULT_CATCHUP_WINDOW_SEC * 1000, state["last_create_time_ms"])
                start_sec = max(0, start_ms // 1000 - 5)
                try:
                    items = await self._feishu_history(brand, token, chat_id, start_sec, run.stop, cancel_chats)
                except Exception:
                    self.gateway._record("feishu", "catchup", "failed")
                    continue
                if items is None:
                    continue
                for payload in select_missed_messages(items, chat_id=chat_id, allowed_senders=settings["allowed_senders"],
                                                      now_ms=now_ms, **state):
                    payload.pop("_catchup_meta")
                    completed = await self._process_feishu_message(run, payload, cancel_chats)
                    if completed is False:
                        break  # 保留失败消息的重试机会，避免同一批后续消息推进游标。
                    if completed:
                        replayed += 1
        with self._lock:
            run.last_catchup_at = time.time()
            run.last_catchup_count = replayed
        if replayed or force:
            self.gateway._record("feishu", "catchup", f"replayed:{replayed}" if replayed else "ok")
        return {"status": "ok", "replayed": replayed, "chats": len(chat_ids)}

    async def catchup_feishu_now(self) -> dict:
        settings = self.gateway._read_config()["feishu"]
        with self._lock:
            status_run = self._runs["feishu"]
            run = status_run
            if run.thread is None:
                run = _ConnectorRun(credentials=(settings["app_id"], settings["app_secret"]),
                                    brand=settings["brand"] or "feishu")
        result = await self._run_feishu_catchup(run, force=True)
        if run is not status_run and run.last_catchup_at is not None:
            with self._lock:
                status_run.last_catchup_at = run.last_catchup_at
                status_run.last_catchup_count = run.last_catchup_count
        return result

    async def _feishu_token(self, app_id, app_secret, *, brand="feishu"):
        auth = _obj(await self._request(f"{_FEISHU_ORIGINS[brand]}/open-apis/auth/v3/tenant_access_token/internal",
                                        payload={"app_id": app_id, "app_secret": app_secret}))
        token = _str(auth.get("tenant_access_token"))
        if auth.get("code") != 0 or not token:
            raise ValueError("飞书 API 未签发访问令牌")
        return token

    async def _feishu_send(self, token, delivery, *, brand="feishu"):
        payload = {key: value for key, value in delivery.items() if key != "receive_id_type"}
        query = urlencode({"receive_id_type": delivery["receive_id_type"]})
        result = _obj(await self._request(f"{_FEISHU_ORIGINS[brand]}/open-apis/im/v1/messages?{query}", payload=payload,
                                          headers={"Authorization": f"Bearer {token}"}))
        if result.get("code") != 0:
            raise ValueError("飞书 API 未确认发送")

    async def _feishu_reply(self, run, delivery):
        try:
            token = await self._feishu_token(*run.credentials, brand=run.brand)
            if not run.stop.is_set():
                await self._feishu_send(token, delivery, brand=run.brand)
                return True
        except Exception:
            with self._lock:
                run.last_error = "飞书回复发送失败，请检查机器人发送消息权限"
            self.gateway._record("feishu", "delivery", "failed")
        return False


async def _json_body(request: Request, *, allow_empty=False):
    # 手动解析有大小上限的 JSON，错误响应不回显请求体或凭证。
    buffer = bytearray()
    async for chunk in request.stream():
        if len(buffer) + len(chunk) > _MAX_BODY_BYTES:
            raise HTTPException(413, "IM Bot 请求体过大")
        buffer.extend(chunk)
    if allow_empty and not buffer:
        return {}
    try:
        body = json.loads(buffer)
        if not isinstance(body, dict):
            raise ValueError("须提交 JSON 对象")
        # 保留文本中的代理码位供指令解析器清理，结构化字段继续按原值校验。
        json.dumps(body, allow_nan=False)
    except (ValueError, RecursionError) as exc:
        raise HTTPException(422, "IM Bot 请求须为有效的 JSON 对象") from exc
    return body


def _background_service_module():
    try:
        return import_module("core.background_service")
    except ImportError:
        return None


def register_im_bot_routes(app: FastAPI) -> None:
    def gpu_overview(*, alias=None):
        getter = getattr(app.state, "gpu_cluster_overview", None)
        return getter(alias=alias) if getter is not None else None

    gateway = IMBotGateway(superagent_getter=lambda: getattr(app.state, "get_superagent_kernel", lambda: None)(),
                           gpu_overview_getter=gpu_overview)
    connectors = IMConnectorManager(gateway)
    feishu_qr = FeishuQROnboardingManager()
    settings_lock = threading.Lock()
    app.state.im_bot_push_alert = connectors.push_alert
    app.state.im_bot_ready_push_channels = connectors.ready_push_channels
    local = APIRouter(dependencies=[Depends(_local)], route_class=_LocalIMRoute)
    lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def connector_lifespan(application):
        async with lifespan(application) as state:
            connectors.reopen()
            await run_in_threadpool(connectors.auto_start_enabled)
            try:
                yield state
            finally:
                await run_in_threadpool(connectors.shutdown)

    app.router.lifespan_context = connector_lifespan

    @local.get(_P3_API + "/config")
    @local.get(_API + "/config")
    def get_config(request: Request):
        return gateway.get_config(legacy=request.url.path.startswith(_API + "/"))

    @local.put(_P3_API + "/config")
    @local.put(_API + "/config")
    async def put_config(request: Request):
        body = await _json_body(request)
        return await run_in_threadpool(save_config, body, request.url.path.startswith(_API + "/"))

    def save_config(body, legacy):
        with settings_lock:
            result = gateway.update_config(body, legacy=legacy)
            connectors.config_changed()
            return result

    def _apply_feishu_qr_result(*, app_id, app_secret, open_id, brand, auto_start):
        # 与本机配置写入共用锁，确保白名单合并基于最新配置。
        with settings_lock:
            allowed_senders = gateway.get_config()["channels"]["feishu"]["allowed_senders"]
            whitelist_added = bool(_id(open_id) and open_id not in allowed_senders)
            if whitelist_added:
                allowed_senders.append(open_id)
            gateway.update_config({"channels": {"feishu": {
                "enabled": True, "app_id": app_id, "app_secret": app_secret, "brand": brand,
                "allowed_senders": allowed_senders,
            }}})
            refresh_failed = False
            try:
                connectors.config_changed()
                if auto_start and connectors.status()["feishu"].get("stopping"):
                    connectors.stop("feishu")
                connector = connectors.start("feishu") if auto_start else connectors.status()["feishu"]
            except Exception:
                refresh_failed = True
                try:
                    connector = connectors.status()["feishu"]
                except Exception:
                    connector = {}

        message = "飞书机器人已创建，凭证已保存"
        if refresh_failed:
            message += "，长连接状态刷新或启动失败，请在设置中检查连接器"
        elif not auto_start:
            message += "，未请求自动启动长连接"
        elif connector.get("stopping"):
            message += "，旧长连接正在停止，请稍后在设置中启动"
        elif connector.get("state") == "running":
            message += "，免公网 IP 长连接已启动"
        elif connector.get("connecting"):
            message += "，免公网 IP 长连接正在连接"
        elif connector.get("state") == "sdk_missing":
            message += "，本机未安装飞书 SDK，长连接未启动"
        else:
            message += "，长连接尚未就绪，请在设置中查看状态"
        return {"whitelist_added": whitelist_added, "connector": connector, "message": message}

    @local.post(_FEISHU_QR_API + "/start")
    async def start_feishu_qr(request: Request):
        body = await _json_body(request, allow_empty=True)
        brand, auto_start = body.get("brand", "feishu"), body.get("auto_start", True)
        if set(body) - {"brand", "auto_start"} or brand not in ("feishu", "lark") or type(auto_start) is not bool:
            raise HTTPException(422, "仅接受 feishu 或 lark 品牌及布尔型 auto_start")
        try:
            return await run_in_threadpool(feishu_qr.start, brand=brand, auto_start=auto_start)
        except FeishuQRBusyError as exc:
            raise HTTPException(429, str(exc)) from None
        except FeishuQRStartError as exc:
            raise HTTPException(502, str(exc)) from None

    @local.get(_FEISHU_QR_API + "/poll/{session_id}")
    def poll_feishu_qr(session_id: str):
        return feishu_qr.poll(session_id, on_complete=_apply_feishu_qr_result)

    @local.post(_FEISHU_QR_API + "/cancel")
    async def cancel_feishu_qr(request: Request):
        body = await _json_body(request)
        session_id = body.get("session_id")
        if set(body) != {"session_id"} or not isinstance(session_id, str) or not session_id.strip():
            raise HTTPException(422, "请提供有效的扫码会话 ID")
        return feishu_qr.cancel(session_id)

    @app.post(_P3_API + "/webhook/{channel}")
    @app.post(_API + "/webhook/{channel}")
    async def webhook(channel: str, request: Request):
        return await run_in_threadpool(gateway.webhook, channel, await _json_body(request),
                                       request.headers.get("x-im-bot-token"),
                                       request.headers.get("x-telegram-bot-api-secret-token"))

    @local.post(_P3_API + "/test-command")
    @local.post(_API + "/test-command")
    async def test_command(request: Request):
        body = await _json_body(request)
        channel = body.get("channel")
        if not isinstance(channel, str):
            raise HTTPException(422, "请提供有效的频道")
        return await run_in_threadpool(gateway.dispatch_command, body.get("sender_id"), body.get("text"),
                                       channel=channel, project_id=body.get("project_id", ""), simulate=True)

    @local.post(_P3_API + "/push-test")
    async def push_test(request: Request):
        body = await _json_body(request)
        channel = body.get("channel")
        if channel not in ("feishu", "telegram") or set(body) - {"channel", "title", "body"}:
            raise HTTPException(422, "请选择飞书或 Telegram，且仅提交频道、标题和正文。")
        title = body.get("title", "📤 研究助手 · IM 测试推送")
        message = body.get("body", "收到这条消息，表示当前频道的主动推送已连通。")
        if (not isinstance(title, str) or not title.strip() or len(title) > 120
                or not title.isprintable() or not isinstance(message, str)
                or not message.strip() or len(message) > 700 or _SURROGATES.search(message)):
            raise HTTPException(422, "标题须为 1–120 个单行字符，正文须为 1–700 个字符。")
        result = await run_in_threadpool(connectors.push_alert, title.strip(), message, channels=[channel])
        return {"channel": channel, **{key: result[key] for key in ("status", "sent", "failed", "detail")}}

    @local.get(_P3_API + "/events")
    @local.get(_API + "/events")
    def events():
        return {"events": gateway.events()}

    @local.get(_P3_API + "/connectors/status")
    def connector_status():
        mod = _background_service_module()
        background = mod.get_status() if mod is not None else {
            "supported": False, "installed": False, "running": False, "mode": "stopped", "message": "",
        }
        return {"status": "ok", "connectors": connectors.status(), "background_service": background}

    @local.post(_P3_API + "/connectors/feishu/catchup")
    async def catchup_feishu():
        result = await connectors.catchup_feishu_now()
        return {"status": "ok", "channel": "feishu", **result, "connector": connectors.status()["feishu"]}

    def control_background_service(enable):
        mod = _background_service_module()
        if mod is None or not mod.get_status().get("supported"):
            raise HTTPException(501, "当前平台不支持 IM Bot 后台服务")
        action = mod.enable_background_service if enable else mod.disable_background_service
        return action()

    @local.post(_P3_API + "/background-service/enable")
    async def enable_background_service():
        return await run_in_threadpool(control_background_service, True)

    @local.post(_P3_API + "/background-service/disable")
    async def disable_background_service():
        return await run_in_threadpool(control_background_service, False)

    def control(action, channel):
        status = action(channel)
        return {"status": "ok", "channel": channel, "connector": status}

    @local.post(_P3_API + "/connectors/{channel}/start")
    def start_connector(channel: str):
        return control(connectors.start, channel)

    @local.post(_P3_API + "/connectors/{channel}/stop")
    def stop_connector(channel: str):
        return control(connectors.stop, channel)

    app.include_router(local)
