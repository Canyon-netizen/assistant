"""科研 IM 命令入口。平台连接器负责收发消息，网关负责鉴权、执行与构建回复。"""
from __future__ import annotations

import hashlib
import hmac
import html
import json
import re
import sqlite3
import threading
import time
from collections import OrderedDict, deque
from ipaddress import ip_address
from uuid import uuid4

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from starlette.concurrency import run_in_threadpool

from agents.bridge.channels import BridgeMessage, MessageType
from core.file_io import atomic_json_write
from core.paths import APP_NAME, data_root

_API = "/api/im-bots"
_MAX_BODY_BYTES = 65536
_MAX_TEXT = 8000
_MAX_DECISION_RECEIPTS = 512
_DECISION_BUCKET_SECONDS = 60
_STALE_CARD = "该审批卡片已过期或缺少闸门编号，请刷新最新卡片"
_SURROGATES = re.compile(r"[\ud800-\udfff]")
_MASK = "***"
_DEFAULTS = {
    "enabled": False,
    "verification_token": "",
    "allowed_senders": [],
    "default_project_id": "",
    "push_human_gates": True,
    "push_failover_alerts": True,
}
_CHANNELS = {
    "feishu": {"transport": "websocket", "requires_public_ip": False, "card_callbacks": True,
               "guidance": "飞书自建应用可通过 SDK WebSocket 长连接接收文本和卡片回调。普通消息回复由连接器发送。"},
    "wecom": {"transport": "official_bridge", "guidance": "使用支持微信互通的企业微信官方能力，由桥接器完成平台验签和消息收发。"},
    "telegram": {"transport": "long_polling", "requires_public_ip": False,
                 "guidance": "可由连接器长轮询；使用 Webhook 时配置 Telegram 的 secret_token。"},
    "webhook": {"transport": "json_webhook", "guidance": "受信任的中继提交发送者 ID、文本和共享令牌，并转发回复。"},
}
_HELP = (
    "/status 状态和待审批节点\n"
    "/approve <run_id> 同意 · /reject <run_id> [原因] 拒绝\n"
    "/metrics <指标草案> 指标审计 · /scoop <研究构想> 碰撞审计\n"
    "/arxiv <编号或链接> 添加论文 · /help 命令指南"
)
_ALIASES = {
    "帮助": "/help", "状态": "/status", "同意": "/approve", "批准": "/approve",
    "拒绝": "/reject", "指标": "/metrics", "撞车": "/scoop", "添加论文": "/arxiv",
}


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
            if type(previous[key]) is bool:
                valid = type(value) is bool
            elif key == "allowed_senders":
                valid = (isinstance(value, list) and len(value) <= 500
                         and all(isinstance(item, str) and _id(item) for item in value))
                if valid:
                    value = list(dict.fromkeys(value))
            elif key == "bot_username":
                valid = isinstance(value, str) and (not value or re.fullmatch(r"@?[A-Za-z0-9_]{1,32}", value))
            else:
                valid = isinstance(value, str) and (value == "" or bool(_id(value)))
            if not valid:
                raise ValueError(f"频道配置字段 {key} 的类型或长度无效")
            if key == "verification_token" and value == _MASK:
                if keep_mask:
                    continue
                raise ValueError("配置文件含掩码令牌")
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


def _reply(channel, title, body, status):
    footer = runtime_footer()[:240]
    body = body if len(body) <= 750 else body[:749] + "…"
    text = f"{title}\n{body}\n\n{footer}"
    if channel == "feishu":
        card = {"header": {"template": "blue", "title": {"tag": "plain_text", "content": title}},
                "elements": [{"tag": "div", "text": {"tag": "lark_md", "content": _markdown(body)}},
                             {"tag": "note", "elements": [{"tag": "plain_text", "content": footer}]}]}
    elif channel == "wecom":
        card = {"msgtype": "markdown", "markdown": {"content": f"**{title}**\n{_markdown(body)}\n\n{_markdown(footer)}"}}
    elif channel == "telegram":
        card = {"text": text}
    else:
        card = {"title": title, "body": body, "footer": footer}
    return {"status": status, "text": text, "card": card, "footer": footer}


class IMBotGateway:
    """单个 FastAPI 实例内共享配置锁、事件审计和审批回执。"""

    def __init__(self):
        self.config_path = data_root() / "im_bot_config.json"
        self._config_lock = threading.Lock()
        self._event_lock = threading.Lock()
        self._decision_lock = threading.Lock()
        self._events = deque(maxlen=50)
        self._decisions = OrderedDict()

    def _load(self):
        defaults = {channel: dict(_DEFAULTS, allowed_senders=[]) for channel in _CHANNELS}
        defaults["telegram"]["bot_username"] = ""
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
    def _public_config(settings):
        channels = {name: dict(values, verification_token=_MASK if values["verification_token"] else "")
                    for name, values in settings.items()}
        readiness = {}
        for name, values in settings.items():
            missing = [field for field in ("enabled", "verification_token", "allowed_senders") if not values[field]]
            readiness[name] = {"ready": not missing, "missing": missing}
        return {"channels": channels, "readiness": readiness,
                "capabilities": {name: dict(values) for name, values in _CHANNELS.items()},
                "safety": {"personal_wechat": {"supported": False, "guidance": "为保护账号，禁止个人微信逆向 Hook。"},
                           "require_allowlist": True}}

    def get_config(self):
        return self._public_config(self._read_config())

    def update_config(self, payload):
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
                atomic_json_write(self.config_path, settings)
            except OSError as exc:
                raise HTTPException(503, "IM Bot 配置保存失败") from exc
        return self._public_config(settings)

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

    def _dispatch(self, event, project_id, *, simulate=False, bot_username=None):
        command, argument = _command_parts(event.content, bot_username=bot_username)
        if command is None:
            return {"status": "ignored"}
        status = "ok"
        if command == "/help":
            title, body = "科研 Bot 命令", _HELP
        elif command == "/status":
            title, body = "科研状态", _status(project_id)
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
        else:
            title = "科研 Bot"
            body = f"当前项目 {project_id or '未绑定'}。可用命令\n{_HELP}"
        return _reply(event.source, title, body, status)

    def dispatch_command(self, sender_id, text, *, channel, project_id="", simulate=False):
        """供已验证身份的本机调用方派发指令。"""
        text = _clean_text(text)
        if channel not in _CHANNELS or not _id(sender_id) or not text.strip() or len(text) > _MAX_TEXT:
            raise HTTPException(422, "请提供有效的频道、发送者和指令文本")
        if not isinstance(project_id, str) or (project_id and not _id(project_id)):
            raise HTTPException(422, "项目 ID 无效")
        settings = self._read_config()[channel] if not project_id or channel == "telegram" else {}
        project_id = project_id or settings["default_project_id"]
        event = BridgeMessage(uuid4().hex, channel, "", content=text.strip(), metadata={"sender_id": _id(sender_id)})
        return self._run(event, project_id, simulate=simulate, bot_username=settings.get("bot_username"))

    def _run(self, event, project_id, *, simulate=False, bot_username=None):
        interaction_id = uuid4().hex
        self._record(event.source, "inbound", "accepted", simulated=simulate, interaction_id=interaction_id)
        try:
            result = self._dispatch(event, project_id, simulate=simulate, bot_username=bot_username)
        except (ValueError, RecursionError):
            result = _reply(event.source, "科研 Bot", "指令参数无法读取，请核对格式。", "invalid")
        except (OSError, sqlite3.Error):
            result = _reply(event.source, "科研 Bot", "本机数据暂时不可用。", "unavailable")
        self._record(event.source, "outbound", result["status"], simulated=simulate, interaction_id=interaction_id)
        return result

    def webhook(self, channel, payload, bridge_token, telegram_secret):
        if channel not in _CHANNELS:
            raise HTTPException(404, "未知 IM Bot 频道")
        settings = self._read_config()[channel]
        expected = settings["verification_token"]
        handshake = channel == "feishu" and payload.get("type") == "url_verification"
        if not handshake and not settings["enabled"]:
            self._record(channel, "inbound", "disabled")
            raise HTTPException(403, "频道未启用")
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
        result = self._run(event, settings["default_project_id"], bot_username=settings.get("bot_username"))
        if result["status"] == "ignored":
            return result
        if event.metadata.get("callback") == "feishu_v2":
            result["card"] = {"type": "raw", "data": result["card"]}
        elif channel == "feishu" and not event.metadata.get("callback") and event.target:
            result["delivery"] = {"receive_id_type": "chat_id", "receive_id": event.target,
                                  "msg_type": "interactive", "content": json.dumps(result["card"], ensure_ascii=False)}
        if channel == "telegram":
            if event.target:
                result.update(method="sendMessage", chat_id=event.target)
            elif event.metadata["inline_message_id"]:
                result.update(method="editMessageText", inline_message_id=event.metadata["inline_message_id"])
            # 轮询或中继连接器可在发送完整回复的同时结束客户端的等待动画。
            if event.metadata["callback_query_id"]:
                result["acknowledgement"] = {"method": "answerCallbackQuery",
                                             "callback_query_id": event.metadata["callback_query_id"]}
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


async def _json_body(request: Request):
    # 手动解析有大小上限的 JSON，错误响应不回显请求体或凭证。
    buffer = bytearray()
    async for chunk in request.stream():
        if len(buffer) + len(chunk) > _MAX_BODY_BYTES:
            raise HTTPException(413, "IM Bot 请求体过大")
        buffer.extend(chunk)
    try:
        body = json.loads(buffer)
        if not isinstance(body, dict):
            raise ValueError("须提交 JSON 对象")
        # 保留文本中的代理码位供指令解析器清理，结构化字段继续按原值校验。
        json.dumps(body, allow_nan=False)
    except (ValueError, RecursionError) as exc:
        raise HTTPException(422, "IM Bot 请求须为有效的 JSON 对象") from exc
    return body


def register_im_bot_routes(app: FastAPI) -> None:
    gateway = IMBotGateway()
    local = [Depends(_local)]

    @app.get(_API + "/config", dependencies=local)
    def get_config(response: Response):
        response.headers["Cache-Control"] = "no-store"
        return gateway.get_config()

    @app.put(_API + "/config", dependencies=local)
    async def put_config(request: Request, response: Response):
        response.headers["Cache-Control"] = "no-store"
        return await run_in_threadpool(gateway.update_config, await _json_body(request))

    @app.post(_API + "/webhook/{channel}")
    async def webhook(channel: str, request: Request):
        return await run_in_threadpool(gateway.webhook, channel, await _json_body(request),
                                       request.headers.get("x-im-bot-token"),
                                       request.headers.get("x-telegram-bot-api-secret-token"))

    @app.post(_API + "/test-command", dependencies=local)
    async def test_command(request: Request):
        body = await _json_body(request)
        channel = body.get("channel")
        if not isinstance(channel, str):
            raise HTTPException(422, "请提供有效的频道")
        return await run_in_threadpool(gateway.dispatch_command, body.get("sender_id"), body.get("text"),
                                       channel=channel, project_id=body.get("project_id", ""), simulate=True)

    @app.get(_API + "/events", dependencies=local)
    def events(response: Response):
        response.headers["Cache-Control"] = "no-store"
        return {"events": gateway.events()}
