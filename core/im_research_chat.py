"""IM 科研对话和桌面会话共用同一份历史。"""
from __future__ import annotations

import html
import json
import re
import threading
import time
from concurrent.futures import Future, wait
from contextlib import closing
from datetime import datetime, timezone
from typing import Callable, Optional
from weakref import WeakValueDictionary

from core.async_stream import StreamControl, StreamStopped
from core.file_io import atomic_json_write
from core.generation_provenance import GenerationTrace
from core.paths import data_root

_MAPPING_LOCK = threading.Lock()
_ROOM_LOCKS = WeakValueDictionary()
_TITLE = "科研助手"
_SESSION_TITLES = {"feishu": "飞书科研对话", "telegram": "Telegram 科研对话",
                   "wecom": "企业微信科研对话"}
_TIMEOUT = "科研助手本轮回答超时，请缩小问题范围后重试。"
_CANCELLED = "已停止本轮科研对话。"
_UNAVAILABLE = "本机对话历史暂时无法保存，请稍后重试。"
_IM_FOLLOWUP = re.compile(r"刚才|上[一]?轮|上[一]?段|上一条")
_IM_COMMANDS_CONTEXT = (
    "\n\n[IM 频道说明]\n"
    "当前正在通过飞书 / IM 机器人与用户对话，历史记录自动同步到桌面端「对话历史」。"
    "除直接发送科研问题外，真实支持的斜杠指令及中文别名如下：\n"
    "- /ask <问题>：显式向科研助手提问\n"
    "- /new（别名：新对话、/reset）：开启新的科研对话上下文\n"
    "- /stop（别名：停止、停止回答、中断）：立即中止当前正在生成的对话\n"
    "- /help（别名：帮助）：查看指令指南\n"
    "- /status（别名：状态）：查看绑定科研项目与待审批工作流节点\n"
    "- /approve <run_id>（同意/批准）与 /reject <run_id> [原因]（拒绝）：审批人工确认节点\n"
    "- /metrics <指标草案>（指标）：指标口径审计\n"
    "- /scoop <研究构想>（撞车）：竞品碰撞审计\n"
    "- /sa <目标>（总控）：SuperAgent 任务派单\n"
    "- /gpu [节点别名]（显卡/卡态）：查询实验室 GPU 与主机状态\n"
    "- /model [引擎/模型]（别名：模型、切换模型）：查看或切换引擎与模型；/model order <引擎顺序>（别名：模型顺序、接力顺序、/relay）可设置额度耗尽时的自动接力顺序（如 /model order mcode codex agy）\n"
    "- /agent [名称] [任务]（别名：智能体、子智能体）：查看或运行自定义子智能体\n"
    "- /squad [名称] [目标]（别名：小队）：查看或运行智能体小队\n"
    "- /arxiv <编号或链接>（添加论文）：向本地论文库添加 arXiv 论文\n"
    "- /projects [clean-archived]（课题、项目、清理归档）：查看活跃与归档课题，或发起归档清理确认\n"
    "- /confirm [确认号]（确认、确认删除）：确认永久删除；/cancel [确认号]（取消删除）：取消待删除操作\n"
    "- /briefing [关注重点]（别名：简报、今日简报、昨日简报）：按固定 5 节格式立即生成科研工作简报，并同步推荐事项至桌面端\n"
    "- /template [list | show <模板ID> | preset <模板ID> <预设ID> | style <模板ID> <补充要求> | reset <模板ID>]（别名：模板、模版、格式模板）：查看或自定义简报、日报、组会、论文解读与 Issue 模板\n"
    "调用 manage_format_templates 查看、修改、切换预设、预览或恢复格式化模板。"
    "- /todo [list | add <事项> [HH:MM] | adopt <序号|all> | done <序号> | cal [序号|all] | cal-allow [序号|all] | cal-deny | settings]（别名：待办、今日待办）：查看或自己决定加入今日待办，并控制是否同步到飞书日历\n"
    "- /schedule [daily HH:MM [名称] | pause/resume/run/delete <id>]（别名：定时、定时任务）：查看、创建每日 AI 工作简报或管理定时任务\n"
    "- /issue [list | <标题> | <描述>]（别名：反馈、报错、提issue）：向开发者提交 GitHub Issue 或查看近期反馈\n"
    "调用 manage_scheduled_tasks 管理定时任务（支持 daily_work_briefing 每日模型总结简报并推送飞书）；调用 manage_today_todos 查看/添加/完成今日待办、采纳或忽略简报推荐及修改设置；在用户明确要求向开发者反馈问题或提建议时调用 report_github_issue 提交 GitHub Issue。"
    "当前飞书会话已开启受控写入权限。按用户要求调用 manage_research_project 新建、编辑、归档或恢复课题，"
    "也可为归档课题发起永久删除确认；调用 manage_personal_memory 读写个人研究记忆。\n"
    "[固定简报格式与飞书日历询问规范]\n"
    "当用户要求今日简报、昨日简报、工作简报或今日汇总时，先调用 manage_today_todos(action=\"list\") 查看真实待办与记录，"
    "并按本轮动态读取的简报格式约定输出。无真实记录的板块统一写「暂无记录」，严禁编造。"
    "简报结尾必须主动询问用户：① 想把哪几项（或自己新增什么自定义事项）加入今日待办列表？② 是否允许使用飞书日历将这些待办加入日程？未经用户明确同意不得同步飞书日历。\n"
    "精读范围限制或当前模型能力可能使工具不可用，只有收到工具成功结果才能报告操作已完成。\n"
    "仅在用户询问可用指令或用法时引用以上真实指令，切勿编造不存在的指令。\n"
    "回复会同时在手机端飞书展示：优先使用简短分段（段间空行）、单层要点列表和加粗小标题，避免宽多列表格和多层缩进列表。\n"
)


def _briefing_template_context() -> str:
    """每轮读取生效模板；存储不可用时回退默认五节。"""
    from core.briefing_format import build_briefing_system_prompt, BRIEFING_TEMPLATE_SPEC
    try:
        prompt = build_briefing_system_prompt(for_im_chat=True)
    except Exception:
        prompt = BRIEFING_TEMPLATE_SPEC.replace("{max_tasks}", "3")
    return "\n\n[当前简报格式约定]\n" + prompt


def _runtime_capabilities_note() -> str:
    from app.backend.config import config
    from core.cli_agents import CLI_AGENT_SPECS

    settings = config.llm
    provider = settings.provider.strip().lower() or "ollama"
    spec = CLI_AGENT_SPECS.get(provider, {})
    label = spec.get("label") or {
        "ollama": "Ollama", "llama_cpp": "llama.cpp",
        "openai": "OpenAI API", "anthropic": "Anthropic API",
    }.get(provider, provider)
    model = settings.ollama_model if provider == "ollama" else settings.llm_model
    model = model.strip() or spec.get("default_model") or "未配置模型"
    return (
        "科研助手支持 Antigravity CLI (agy)、Codex CLI、MiniMax Code、Claude Code、"
        "Pi Agent (pi)、Hermes Agent (hermes)、Ollama、llama.cpp 和云端 API。\n"
        f"当前配置为 {label}（{provider}）/ {model}，可随时在飞书发送 /model 或打开桌面设置 → LLM"
        "查看已安装的本地 CLI 并切换引擎。\n"
    )


def _room(channel, chat_id, sender_id):
    key = f"{channel}:{chat_id or sender_id}"
    with _MAPPING_LOCK:
        lock = _ROOM_LOCKS.setdefault(key, threading.Lock())
    return key, lock


def _mapped_session(store, key, channel, *, reset=False):
    path = data_root() / "im_bot_sessions.json"
    with _MAPPING_LOCK:
        try:
            mapping = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            mapping = {}
        if not isinstance(mapping, dict):
            raise ValueError("IM 会话映射无效")
        previous = mapping.get(key)
        session = None
        if not reset and isinstance(previous, dict):
            session = store.load(previous.get("session_id"))
        if session is None:
            session = store.create(title=_SESSION_TITLES.get(channel, "IM 科研对话"))
        if session is None:
            raise OSError(_UNAVAILABLE)
        sid = session["id"]
        mapping[key] = {"session_id": sid, "updated_at": datetime.now(timezone.utc).isoformat()}
        atomic_json_write(path, mapping)
        return sid


def reset_im_session(channel, chat_id, sender_id) -> dict:
    from app.backend.session import get_store

    key, lock = _room(channel, chat_id, sender_id)
    with lock:
        return {"status": "ok", "session_id": _mapped_session(get_store(), key, channel, reset=True)}


def _report_progress(callback, stage, text, **details):
    if callback is not None:
        try:
            callback({"stage": stage, "text": text, **details})
        except Exception:
            pass


def _generate(question, session, project_id, control, *, channel="", chat_id="", sender_id="", on_progress=None):
    from app.backend import chat
    from app.backend.generation_attempts import ModelGenerationFailed, public_failure
    from app.backend.personal_memory import personal_context
    from app.backend.project_chat import project_context

    messages = session["messages"]
    history = chat.prior_user_messages(messages, exclude_last_user=True)
    search_query = chat.build_search_query(question, history)
    if search_query == question and history and _IM_FOLLOWUP.search(question):
        search_query = f"{history[-1]['content']} {question}"
    control.check()
    _report_progress(on_progress, "retrieving", "正在检索本地论文与课题上下文…")
    try:
        sources, retrieval = chat.retrieve_sources_detailed(
            search_query, **chat._current_request_options(question, search_query))
    except Exception:
        sources, retrieval = [], {"state": chat.RETR_ERROR}
    control.check()
    scoped = chat._query_reading_scope(retrieval)
    context_text = chat.build_context_text(sources, scoped=scoped, local_status=retrieval, question=question)
    memory_text, memory_status = personal_context()
    if project_id and "research_project" not in session:
        session = dict(session, research_project={"id": project_id, "title_at_bind": project_id})
    project_text, project_status = project_context(session)
    effective_project_id = project_status.get("project_id", "") or project_id
    memory_text = chat._append_domain_evolution_context(memory_text, effective_project_id)
    tool_context = {
        "allow_coding_delegate": False, "allow_write": True,
        "im_channel": channel, "im_chat_id": chat_id, "im_sender_id": sender_id,
        "web_search_enabled": chat.resolve_web_search(None),
        "project_text": project_text, "project_status": project_status,
        "memory_text": memory_text, "memory_status": memory_status,
        "scoped_paper": str(retrieval.get("scoped_paper") or "") if scoped else "",
    }
    provenance = GenerationTrace()
    pieces, think_pieces, tool_trace = [], [], {}
    tool_fallback = None
    generating = False
    seen_attempts = 0
    previous_provider = None
    control.check()
    _report_progress(on_progress, "thinking", "正在思考并组织回答…")
    with closing(chat.iter_reply_deltas(
        messages, context_text=project_text + memory_text + context_text + _IM_COMMANDS_CONTEXT
        + _briefing_template_context() + _runtime_capabilities_note(),
        stream_control=control, provenance=provenance, project_id=effective_project_id,
        enable_tools=True, tool_context=tool_context, session_handoff=session.get("handoff_summary"),
        **chat._paper_reply_options(question, sources, scoped),
    )) as stream:
        for event in stream:
            control.check()
            if on_progress is not None:
                attempts = provenance.snapshot()["attempts"]
                for attempt in attempts[seen_attempts:]:
                    first = attempts[0]["provider"]
                    current = attempt["provider"]
                    if first and current and current not in {first, previous_provider}:
                        _report_progress(on_progress, "relay", f"已自动接力至 {current} 继续处理…",
                                         from_provider=first, to_provider=current)
                    previous_provider = current
                seen_attempts = len(attempts)
            pieces.append(event.get("text") or "")
            think_pieces.append(event.get("thinking") or "")
            tool_fallback = event.get("tool_fallback") or tool_fallback
            tool = event.get("tool_event") or {}
            phase = tool.get("phase")
            name, label = tool.get("tool", ""), tool.get("label", "")
            if phase == "start":
                _report_progress(on_progress, "tool", f"正在调用工具：{label or name}…", tool=name, label=label)
            if event.get("text") and not generating:
                generating = True
                _report_progress(on_progress, "generating", "正在生成回答…")
            if phase in {"start", "end"} and (call_id := tool.get("call_id")):
                trace = tool_trace.setdefault(call_id, {
                    "call_id": call_id, "tool": name, "label": label,
                    "ok": None, "summary": "工具结果未确认", "duration_ms": None,
                })
                trace["arguments_preview"] = tool.get("arguments_preview", "")
                if phase == "end":
                    trace.update(ok=tool.get("ok"), summary=tool.get("summary", ""),
                                 duration_ms=tool.get("duration_ms"))
    reply = "".join(pieces).strip()
    if not reply:
        raise ModelGenerationFailed(public_failure("empty_reply"))
    extra = {
        "sources": sources, "thinking": "".join(think_pieces), "tool_trace": list(tool_trace.values()),
        "generation_provenance": provenance.snapshot(), "personal_memory": memory_status,
        "research_project": project_status, "scoped": scoped,
        "citation_audit": chat._citation_audit(reply, sources, question=question, scoped=scoped),
    }
    if notice := chat.local_search_notice(retrieval):
        extra["local_search"] = notice
    if tool_fallback:
        extra["tool_fallback"] = tool_fallback
    return reply, extra


def _check_deadline(cancel_event, deadline):
    if cancel_event is not None and cancel_event.is_set():
        raise StreamStopped(_CANCELLED)
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError(_TIMEOUT)
    return remaining


def _bounded_generation(question, session, project_id, cancel_event, deadline, *, channel, chat_id, sender_id,
                        on_progress=None):
    control = StreamControl()
    result = Future()

    def generate():
        try:
            result.set_result(_generate(question, session, project_id, control,
                                        channel=channel, chat_id=chat_id, sender_id=sender_id,
                                        on_progress=on_progress))
        except Exception as exc:
            result.set_exception(exc)

    _check_deadline(cancel_event, deadline)
    # 某些检索或模型客户端正阻塞时也要按时返回，迟到的线程没有会话写入权限。
    threading.Thread(target=generate, name="im-research-turn", daemon=True).start()
    try:
        while True:
            remaining = _check_deadline(cancel_event, deadline)
            if wait((result,), timeout=min(remaining, 0.05)).done:
                _check_deadline(cancel_event, deadline)
                return result.result()
    finally:
        control.stop()


def _failure(exc):
    from app.backend.generation_attempts import public_failure

    if isinstance(exc, StreamStopped):
        return "cancelled", _CANCELLED, "stopped", "cancelled"
    if isinstance(exc, TimeoutError):
        return "error", _TIMEOUT, "failed", "timeout"
    code = public_failure(exc).summary["code"]
    message = {
        "unconfigured": "本机尚未配置可用模型，请在桌面端设置中选择模型后重试。",
        "timeout": _TIMEOUT,
        "auth_failed": "模型服务拒绝访问，请在桌面端检查模型服务凭证。",
        "connection_failed": "暂时连不上模型服务，请检查桌面端的模型设置与服务状态。",
        "empty_reply": "模型没有返回正文，请检查模型后重试。",
        "output_limit": "回答达到模型输出上限，请缩小问题范围后重试。",
        "rate_limited": "模型服务限流，请稍后重试。",
        "quota_exhausted": "模型服务额度已用尽，请检查桌面端的模型设置。",
    }.get(code, "科研助手本轮未能完成回答，请检查桌面端模型配置后重试。")
    return "error", message, "failed", code


def run_im_research_turn(
    question: str, *, channel: str, chat_id: str, sender_id: str, project_id: str = "",
    cancel_event: Optional[threading.Event] = None, timeout: float = 120.0,
    on_progress: Optional[Callable[[dict], None]] = None,
) -> dict:
    from app.backend.session import get_store, message_fingerprint

    result = {"status": "error", "reply": _UNAVAILABLE, "sources_count": 0,
              "tools_used": [], "session_id": "", "title": _TITLE}
    deadline = time.monotonic() + timeout
    key, lock = _room(channel, chat_id, sender_id)
    try:
        while not lock.acquire(timeout=min(_check_deadline(cancel_event, deadline), 0.05)):
            pass
    except (StreamStopped, TimeoutError) as exc:
        status, message, _, _ = _failure(exc)
        return dict(result, status=status, reply=message)
    try:
        store = get_store()
        _check_deadline(cancel_event, deadline)
        sid = result["session_id"] = _mapped_session(store, key, channel)
        session = store.append_message(sid, "user", question)
        if session is None:
            return result
        fingerprint = message_fingerprint(session["messages"][-1])
        try:
            reply, extra = _bounded_generation(
                question, session, project_id, cancel_event, deadline,
                channel=channel, chat_id=chat_id, sender_id=sender_id,
                on_progress=on_progress,
            )
            _check_deadline(cancel_event, deadline)
        except Exception as exc:
            status, message, state, code = _failure(exc)
            store.append_assistant_if_current(
                sid, fingerprint, message, generation_status=state,
                generation_error={"code": code, "message": message, "http_status": None},
            )
            return dict(result, status=status, reply=message)
        if store.append_assistant_if_current(sid, fingerprint, reply, **extra) is None:
            return dict(result, reply="桌面对话已改变或保存失败，请重新发送本轮问题。")
        papers = {source.get("paper_id") or source.get("title") or index
                  for index, source in enumerate(extra["sources"])}
        labels = dict.fromkeys(tool["label"] for tool in extra["tool_trace"] if tool["ok"] is not None)
        attempts = (extra.get("generation_provenance") or {}).get("attempts") or []
        actual_provider = actual_model = relay_from = ""
        if attempts:
            last = attempts[-1]
            actual_provider = str(last.get("provider") or "").strip().lower()
            reported = last.get("reported_models") or []
            actual_model = str((reported[0] if reported else "") or last.get("requested_model") or "").strip()
            first_provider = str(attempts[0].get("provider") or "").strip().lower()
            if len(attempts) > 1 and first_provider and actual_provider and first_provider != actual_provider:
                relay_from = first_provider
        return dict(
            result, status="ok", reply=reply, sources_count=len(papers), tools_used=list(labels),
            actual_provider=actual_provider, actual_model=actual_model, relay_from=relay_from,
        )
    except (StreamStopped, TimeoutError) as exc:
        status, message, _, _ = _failure(exc)
        return dict(result, status=status, reply=message)
    except Exception:
        return result
    finally:
        lock.release()


# 保护常规链接、图片、引用链接和带平衡括号的 URL，卡片边界只能落在它们之外。
_LABEL = r"\[(?:\\.|[^\[\]\\]|\[[^\[\]]*\])*\]"
_DEST_PART = r"(?:\\.|[^()\\])"
_MARKDOWN_LINK = re.compile(
    rf"(?P<label>!?{_LABEL})(?:\((?P<destination>(?:{_DEST_PART}|\((?:{_DEST_PART}|\({_DEST_PART}*\))*\))*)\)|{_LABEL})"
)
_MARKDOWN_HEADING = re.compile(r"^ {0,3}#{1,6}[ \t]+[^\n]*(?:\n[ \t]*)+", re.MULTILINE)
_REPLY_BOUNDARIES = tuple(re.compile(pattern) for pattern in (
    r"\n(?:[ \t]*\n)+", r"\n",
    r"(?:[。！？；]+[”’」』）\"')\]]*|[.!?]+[”’）\"')\]]*(?=\s|$))[ \t]*",
))
_OMITTED = "…（部分内容过长，完整回答见桌面对话历史）"


_PLATFORM_TAG = re.compile(r"<(/?[a-zA-Z!][^>\n]*)>")
_OPEN_TAG_PREFIX = re.compile(r"<(?=[a-zA-Z/!])")


def sanitize_im_markdown(text: str) -> str:
    """保留标准 Markdown（表格、代码、引用等），过滤平台标签与可执行链接。"""
    def safe_link(match):
        destination = match["destination"]
        if destination is not None:
            url = re.sub(r"[\s\\]+", "", html.unescape(destination)).lstrip("<")
            scheme = re.match(r"([a-z][a-z0-9+.-]*):", url, re.IGNORECASE)
            if scheme and scheme[1].lower() not in {"http", "https", "mailto"}:
                return match["label"].removeprefix("!")[1:-1]
        return match[0]

    cleaned = re.sub(r"[\x00-\x08\x0b-\x1f\x7f\ud800-\udfff]", "", text.replace("\r\n", "\n"))
    linked = _MARKDOWN_LINK.sub(safe_link, cleaned)
    return _OPEN_TAG_PREFIX.sub("&lt;", _PLATFORM_TAG.sub(r"&lt;\1&gt;", linked))


def split_im_reply(text: str, *, limit: int = 3400) -> list[str]:
    """按段、行、句切分，每轮最多投递六张卡。完整正文由桌面历史保存。"""
    if limit < 1:
        raise ValueError("每段字数上限须为正数")
    remaining = text.rstrip().lstrip("\n")
    parts = []
    while remaining and len(parts) < 6:
        if len(remaining) <= limit:
            parts.append(remaining)
            break
        last = len(parts) == 5
        budget = limit - len(_OMITTED) - 2 if last else limit
        protected = [match.span() for match in _MARKDOWN_LINK.finditer(remaining)]
        protected.extend((match.start(), match.end() + 1) for match in _MARKDOWN_HEADING.finditer(remaining))
        cut = 0
        next_boundary = len(remaining)
        for pattern in _REPLY_BOUNDARIES:
            for match in pattern.finditer(remaining):
                end = match.end()
                if any(start < end < finish for start, finish in protected):
                    continue
                if end > budget:
                    next_boundary = min(next_boundary, end)
                    break
                cut = end
            if cut:
                break
        if last and cut:
            parts.append(remaining[:cut].rstrip() + "\n\n" + _OMITTED)
            break
        if not cut:
            parts.append(_OMITTED[:limit])
            remaining = remaining[next_boundary:].lstrip("\n")
        else:
            parts.append(remaining[:cut].rstrip())
            remaining = remaining[cut:].lstrip("\n")
    return parts or [""]
