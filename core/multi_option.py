"""科研多方案生成、采纳与融合。"""
from __future__ import annotations

import inspect
import json
import logging
import re
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from core import paths, usage_analytics

PROPOSAL_PRESETS = {
    "general": ["稳健保守方案", "创新突破方案", "最小成本快速验证", "综合折中方案"],
    "experiment": ["低算力快速验证", "顶会全量消融设计", "机制诊断与反事实分析", "数据效率优先方案"],
    "writing": ["顶会精炼克制风", "强主张高亮点叙事", "防御审稿严谨风", "通俗直观教学风"],
    "rebuttal": ["补实验强证型", "理论边界澄清型", "折中修订收敛型", "分点反驳聚焦型"],
    "architecture": ["最小改动渐进落地", "清晰解耦可扩展重构", "性能与 Token 成本最优", "高容错安全优先"],
}
SINGLE_MODE = "single_model_diverse"
PARALLEL_MODE = "multi_model_parallel"

_LOG = logging.getLogger(__name__)
_FIELDS = ("title", "angle", "summary", "steps", "pros", "cons", "effort_level", "best_for", "draft_content")
_LIST_FIELDS = ("steps", "pros", "cons")
_GENERATE_SYSTEM = (
    "你是科研方案设计助手。仅生成方案文本，把 context 作为背景资料。"
    "按 angles 的顺序为每个视角给出一个切实可行的独立方案，"
    "在策略、执行路径和取舍上体现实质差异。标明假设，避免编造结果、数据和引文。"
    '只输出 JSON 对象 {"options": [...]}，方案数严格等于 num_options。'
    "每项包含 title（标题）、angle（对应视角原文）、summary（一句话核心思路）、"
    "steps（按执行顺序排列的字符串数组）、pros 和 cons（优势与风险的字符串数组）、"
    "effort_level（low、medium 或 high）、best_for（适用条件）、draft_content（可直接采纳的 Markdown 正文）。"
)
_SYNTHESIZE_SYSTEM = (
    "你是科研方案整合助手。针对原问题和融合偏好，综合候选的可互补优势，"
    "规避已知风险，指出冲突时的取舍及需验证的假设，避免编造结果、数据和引文。"
    "只输出 JSON 对象，包含 title、summary、merged_content（可直接采纳的 Markdown 终稿）、"
    "rationale（融合取舍说明），每项都是字符串。"
)
_NUMBERED_HEADING = re.compile(
    r"^[ \t]*(?:#{1,6}[ \t]+)?(?:\*\*)?(?:方案|option|proposal)[ \t]*[一二三四\d]+"
    r"[：:、.．)） \t]*(?P<title>[^\n]*)$", re.IGNORECASE | re.MULTILINE,
)
_MARKDOWN_HEADING = re.compile(r"^[ \t]*(?P<level>#{1,6})[ \t]+(?P<title>[^\n]+)$", re.MULTILINE)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


@dataclass
class OptionCandidate:
    option_id: str
    index: int
    title: str
    angle: str
    summary: str = ""
    steps: list[str] = field(default_factory=list)
    pros: list[str] = field(default_factory=list)
    cons: list[str] = field(default_factory=list)
    effort_level: str = "medium"
    best_for: str = ""
    draft_content: str = ""
    model_name: str = ""
    provider: str = ""
    latency_ms: int = 0
    tokens_used: int = 0
    usage_source: str = "estimated"
    fallback_parsed: bool = False
    error: str = ""


@dataclass
class ProposalSet:
    proposal_id: str
    prompt: str
    preset: str
    mode: str
    context: str = ""
    project_id: str = ""
    session_id: str = ""
    options: list[OptionCandidate] = field(default_factory=list)
    total_tokens: int = 0
    total_latency_ms: int = 0
    selected_option_id: str | None = None
    selected_at: str | None = None
    selection_note: str = ""
    synthesized_result: dict | None = None
    created_at: str = field(default_factory=_now)


class MultiOptionStore:
    def __init__(self, db_path: Path | str | None = None):
        self.db_path = Path(db_path) if db_path is not None else paths.data_root() / "multi_options.db"
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db, db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS proposal_sets (
                    proposal_id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    selected_option_id TEXT,
                    selected_at TEXT,
                    selection_note TEXT NOT NULL,
                    synthesized_result TEXT
                );
                CREATE INDEX IF NOT EXISTS proposal_sets_recent ON proposal_sets(created_at);
                CREATE INDEX IF NOT EXISTS proposal_sets_project_recent ON proposal_sets(project_id, created_at);
            """)

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.db_path)
        db.row_factory = sqlite3.Row
        return db

    @staticmethod
    def _decode(row: sqlite3.Row) -> ProposalSet:
        payload = json.loads(row["payload"])
        payload["options"] = [OptionCandidate(**option) for option in payload["options"]]
        result = row["synthesized_result"]
        return ProposalSet(**payload, selected_option_id=row["selected_option_id"], selected_at=row["selected_at"],
                           selection_note=row["selection_note"], synthesized_result=json.loads(result) if result else None)

    def save(self, proposal: ProposalSet) -> None:
        payload = asdict(proposal)
        selected = payload.pop("selected_option_id")
        selected_at = payload.pop("selected_at")
        note = payload.pop("selection_note")
        result = payload.pop("synthesized_result")
        with closing(self._connect()) as db, db:
            db.execute("""INSERT INTO proposal_sets
                (proposal_id, project_id, created_at, payload, selected_option_id, selected_at, selection_note,
                 synthesized_result) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (proposal.proposal_id, proposal.project_id, proposal.created_at, json.dumps(payload),
                 selected, selected_at, note, json.dumps(result) if result is not None else None))

    def get(self, proposal_id: str) -> ProposalSet | None:
        with closing(self._connect()) as db:
            row = db.execute("SELECT * FROM proposal_sets WHERE proposal_id = ?", (proposal_id,)).fetchone()
        return self._decode(row) if row is not None else None

    def list_recent(self, limit: int = 20, project_id: str = "") -> list[ProposalSet]:
        query = "SELECT * FROM proposal_sets"
        parameters = ()
        if project_id:
            query += " WHERE project_id = ?"
            parameters = (project_id,)
        with closing(self._connect()) as db:
            rows = db.execute(query + " ORDER BY created_at DESC, rowid DESC LIMIT ?", (*parameters, limit)).fetchall()
        return [self._decode(row) for row in rows]

    def record_selection(self, proposal_id: str, option_id: str, note: str = "") -> ProposalSet:
        with closing(self._connect()) as db, db:
            row = db.execute("SELECT * FROM proposal_sets WHERE proposal_id = ?", (proposal_id,)).fetchone()
            if row is None:
                raise KeyError("方案记录不存在")
            proposal = self._decode(row)
            option = next((option for option in proposal.options if option.option_id == option_id), None)
            if option is None:
                raise KeyError("候选方案不存在")
            if option.error:
                raise ValueError("此候选没有可采纳的方案正文")
            db.execute("""UPDATE proposal_sets SET selected_option_id = ?, selected_at = ?, selection_note = ?
                WHERE proposal_id = ?""", (option_id, _now(), note, proposal_id))
            return self._decode(db.execute("SELECT * FROM proposal_sets WHERE proposal_id = ?", (proposal_id,)).fetchone())

    def save_synthesis(self, proposal_id: str, result: dict) -> None:
        with closing(self._connect()) as db, db:
            updated = db.execute("UPDATE proposal_sets SET synthesized_result = ? WHERE proposal_id = ?",
                                 (json.dumps(result), proposal_id))
            if not updated.rowcount:
                raise KeyError("方案记录不存在")


def _text(value) -> str:
    if not isinstance(value, str):
        return ""
    # 模型的 JSON 字符串可能带单独的 UTF-16 代理码位。
    return value.encode("utf-8", errors="replace").decode("utf-8").strip()


def _json_values(text: str):
    """从围栏或解释文字中寻找完整的 JSON 值，跳过已解析对象的内部字段。"""
    decoder = json.JSONDecoder()
    end = 0
    for match in re.finditer(r"[\[{]", text):
        if match.start() < end:
            continue
        try:
            value, end = decoder.raw_decode(text, match.start())
        except (ValueError, RecursionError):
            continue
        yield value


def _parse_options_json(text: str) -> list[dict]:
    text = _text(text)
    single = None
    for value in _json_values(text):
        items = value.get("options") if isinstance(value, dict) else value
        if isinstance(items, list) and any(isinstance(item, dict) and set(_FIELDS).intersection(item) for item in items):
            return [item if isinstance(item, dict) else {"draft_content": _text(item)} for item in items]
        if single is None and isinstance(value, dict) and set(_FIELDS).intersection(value):
            single = value
    if single is not None:
        return [single]

    text = re.sub(r"^```(?:json)?[ \t]*\r?\n|\r?\n```$", "", text, flags=re.IGNORECASE).strip()
    headings = list(_NUMBERED_HEADING.finditer(text))
    if not headings and (markdown := list(_MARKDOWN_HEADING.finditer(text))):
        # 用最高级标题划分方案，正文中的小节仍留在同一张卡片。
        first_level = min(len(heading["level"]) for heading in markdown)
        headings = [heading for heading in markdown if len(heading["level"]) == first_level]
    if headings:
        ends = [heading.start() for heading in headings[1:]] + [len(text)]
        return [{"title": heading["title"].strip(" *\r"), "fallback_parsed": True,
                 "draft_content": text[heading.end():end].strip()} for heading, end in zip(headings, ends)]
    return [{"draft_content": text, "fallback_parsed": True}] if text else []


def _candidate(raw: dict, index: int, angle: str) -> OptionCandidate:
    body = {key: _text(raw.get(key)) for key in _FIELDS if key not in _LIST_FIELDS}
    lists = {}
    for key in _LIST_FIELDS:
        value = raw.get(key)
        values = value if isinstance(value, list) else _text(value).splitlines()
        lists[key] = [item for value in values if (item := _text(value))]
    valid_effort = body["effort_level"] in {"low", "medium", "high"}
    fallback = raw.get("fallback_parsed") is True or not valid_effort or not all(body.values()) or any(
        not isinstance(raw.get(key), list) or len(raw[key]) != len(lists[key]) for key in _LIST_FIELDS
    )
    draft = body["draft_content"]
    summary = body["summary"] or (draft.splitlines()[0][:240] if draft else "")
    has_content = bool(summary or draft or any(lists.values()))
    return OptionCandidate(
        option_id=f"opt_{index}", index=index, title=body["title"] or angle, angle=body["angle"] or angle,
        summary=summary, **lists, effort_level=body["effort_level"] if valid_effort else "medium",
        best_for=body["best_for"], draft_content=draft, fallback_parsed=fallback,
        error="" if has_content else "模型未返回此视角的方案内容",
    )


def format_adopted_prompt(option: OptionCandidate) -> str:
    sections = [f"## {option.title}", f"**视角**：{option.angle}"]
    if option.summary:
        sections.append(option.summary)
    if option.steps:
        sections.append("### 执行步骤\n" + "\n".join(f"{i}. {step}" for i, step in enumerate(option.steps, 1)))
    for name, items in (("优势", option.pros), ("风险与局限", option.cons)):
        if items:
            sections.append(f"### {name}\n" + "\n".join(f"- {item}" for item in items))
    if option.best_for:
        sections.append(f"**适用场景**：{option.best_for}")
    if option.draft_content and option.draft_content != option.summary:
        sections.append(option.draft_content)
    return "\n\n".join(sections)


def _build_client(*, provider: str = "", model: str = ""):
    from app.backend import chat, config
    from app.backend.llm_runtime import LLMTarget
    from core.cli_agents import is_cli_agent_provider

    if not provider:
        return chat.build_llm_client()
    provider = provider.lower()
    settings = config.config.llm
    configured = (settings.provider or "ollama").strip().lower()
    if provider == configured:
        overrides = {"llm_base_url": settings.llm_base_url, "llm_api_key": settings.llm_api_key,
                     "llm_model": settings.llm_model, "ollama_model": settings.ollama_model}
    elif is_cli_agent_provider(provider) or provider == "ollama":
        overrides = {"ollama_model": settings.ollama_model}
    else:
        return None, "该提供方未在 LLM 设置中配置"
    if model:
        overrides["ollama_model" if provider == "ollama" else "llm_model"] = model
    return LLMTarget.from_settings({**overrides, "provider": provider}).build_client(settings.max_tokens)


class _ModelUnavailable(RuntimeError):
    """可展示给用户的模型错误。"""


@dataclass
class _Reply:
    text: str
    provider: str
    model_name: str
    latency_ms: int
    tokens_used: int
    usage_source: str
    truncated: bool


def _usage(receipt: dict, system: str, user: str, text: str) -> tuple[int, int, int, str]:
    usage = receipt.get("usage")
    usage = usage if isinstance(usage, dict) else {}
    source = usage.get("source", "exact_api")
    count_in = usage.get("input_tokens", usage.get("prompt_tokens"))
    count_out = usage.get("output_tokens", usage.get("completion_tokens"))
    count_thinking = usage.get("thinking_tokens", usage.get("reasoning_tokens", 0))
    if (all(type(count) is int and count >= 0 for count in (count_in, count_out, count_thinking))
            and (usage.get("available") is not False or source == "estimated")):
        details = usage.get("completion_tokens_details")
        reasoning = details.get("reasoning_tokens") if isinstance(details, dict) else None
        if source == "exact_api" and "completion_tokens" in usage and type(reasoning) is int and 0 <= reasoning <= count_out:
            count_out -= reasoning
            count_thinking = reasoning
        return count_in, count_out, count_thinking, source if source in ("exact_api", "exact_cli_json") else "estimated"
    estimate_in = usage_analytics.estimate_tokens(system + "\n" + user)
    estimate_out = usage_analytics.estimate_tokens(text)
    estimate_thinking = usage_analytics.estimate_tokens(_text(receipt.get("thinking")))
    total = usage.get("total_tokens", receipt.get("total_tokens"))
    if type(total) is int and total >= 0 and (usage.get("available") is not False or source == "estimated"):
        # 总数已知时，按文本估算比例还原账本所需的三项计数，保证加总与回执一致。
        weight = estimate_in + estimate_out + estimate_thinking
        count_in, count_thinking = total * estimate_in // weight, total * estimate_thinking // weight
        return count_in, total - count_in - count_thinking, count_thinking, "estimated"
    return estimate_in, estimate_out, estimate_thinking, "estimated"


def _record_feedback(proposal: ProposalSet, options: list[OptionCandidate]) -> None:
    try:
        from core.token_efficiency import record_efficiency_feedback
    except ImportError:
        return
    for option in options:
        try:
            record_efficiency_feedback(
                kind="proposal_selected", model_name=option.model_name, provider=option.provider,
                tokens_used=option.tokens_used, option_count=len(proposal.options), selected_index=option.index,
                proposal_id=proposal.proposal_id, option_id=option.option_id,
                project_id=proposal.project_id, session_id=proposal.session_id, task_type=proposal.preset,
            )
        except Exception as exc:
            _LOG.debug("采纳效率记录失败（%s）", type(exc).__name__)


class MultiOptionEngine:
    def __init__(self, store: MultiOptionStore | None = None, client_factory=None):
        """默认模型以无参调用工厂，指定模型时传入 provider 和 model 两个关键字。"""
        self.store = store if store is not None else MultiOptionStore()
        self.client_factory = client_factory if client_factory is not None else _build_client

    def _ask(self, system: str, payload: dict, project_id: str, task_type: str, max_tokens: int,
             provider: str = "", model: str = "") -> _Reply:
        started = time.monotonic()
        try:
            built = self.client_factory(provider=provider, model=model) if provider else self.client_factory()
            client, reason = built if isinstance(built, tuple) else (built, "")
        except Exception as exc:
            raise _ModelUnavailable("无法创建模型客户端，请检查 LLM 设置") from exc
        if client is None or getattr(client, "degraded", False) is True:
            raise _ModelUnavailable("没有可用模型，请检查 LLM 设置" + (f"（{reason}）" if reason else ""))
        runtime = _text(getattr(client, "_runtime_provider", "")) or _text(getattr(client, "provider", "")) or provider
        model_name = _text(getattr(client, "model", "")) or model
        user = json.dumps(payload, ensure_ascii=False)
        try:
            chat = getattr(client, "chat_full", None) or client.chat
            params = inspect.signature(chat).parameters
            accepts_keywords = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
            settings = {"max_tokens": max_tokens, "track_usage": False}
            if runtime in {"ollama", "llama_cpp", "minimax_code", "antigravity_cli", "pi_cli", "hermes_cli"}:
                settings["thinking"] = False
            response = chat(system, user, **{k: v for k, v in settings.items() if accepts_keywords or k in params})
        except Exception as exc:
            raise _ModelUnavailable("模型调用超时" if isinstance(exc, TimeoutError) else "模型调用失败，请检查模型连接或登录状态") from exc
        receipt = response if isinstance(response, dict) else {}
        text = _text(receipt.get("text") if isinstance(response, dict) else response)
        model_name = _text(receipt.get("reported_model")) or _text(receipt.get("model")) or model_name
        count_in, count_out, count_thinking, source = _usage(receipt, system, user, text)
        elapsed = round((time.monotonic() - started) * 1000)
        try:
            usage_analytics.record_usage(
                caller_agent="multi_option", software_runtime=runtime, model_name=model_name, project_id=project_id,
                task_type=task_type, input_tokens=count_in, output_tokens=count_out, thinking_tokens=count_thinking,
                usage_source=source, latency_ms=elapsed, status="ok" if text else "error",
            )
        except Exception as exc:
            _LOG.debug("多方案模型用量记录失败（%s）", type(exc).__name__)
        if not text:
            raise _ModelUnavailable("模型未返回正文，请检查模型设置后重试")
        return _Reply(text, runtime, model_name, elapsed, count_in + count_out + count_thinking,
                      source, receipt.get("truncated") is True)

    def _generate_candidates(self, prompt: str, context: str, angles: list[str], start: int, project_id: str,
                             provider: str = "", model: str = "") -> list[OptionCandidate]:
        reply = self._ask(_GENERATE_SYSTEM, {"prompt": prompt, "context": context, "angles": angles,
                                           "num_options": len(angles)}, project_id, "proposal_generation",
                          1024 * len(angles), provider, model)
        parsed = _parse_options_json(reply.text)
        options = [_candidate(parsed[position] if position < len(parsed) else {}, start + position, angle)
                   for position, angle in enumerate(angles)]
        if all(option.error for option in options):
            options[0] = _candidate({"draft_content": reply.text, "fallback_parsed": True}, start, angles[0])
        usable = sum(not option.error for option in options)
        share, remainder = divmod(reply.tokens_used, usable)
        for option in options:
            option.model_name, option.provider = reply.model_name, reply.provider
            option.latency_ms, option.usage_source = reply.latency_ms, reply.usage_source
            option.fallback_parsed |= reply.truncated or len(parsed) != len(angles)
            if not option.error:
                option.tokens_used = share + int(remainder > 0)
                remainder -= int(remainder > 0)
        return options

    def generate(self, prompt: str, *, num_options: int = 3, preset: str = "general", mode: str = SINGLE_MODE,
                 models: list[dict] | None = None, context: str = "", project_id: str = "",
                 session_id: str = "") -> ProposalSet:
        prompt = prompt.strip()
        if not prompt:
            raise ValueError("科研问题不能为空")
        if type(num_options) is not int or not 2 <= num_options <= 4:
            raise ValueError("方案数量须为 2 至 4")
        if preset not in PROPOSAL_PRESETS:
            raise ValueError("未知的方案预设")
        started = time.monotonic()
        angles = PROPOSAL_PRESETS[preset]
        if mode == SINGLE_MODE:
            options = self._generate_candidates(prompt, context, angles[:num_options], 1, project_id)
        elif mode == PARALLEL_MODE:
            if not isinstance(models, list) or not 2 <= len(models) <= 4:
                raise ValueError("并行对比须选择 2 至 4 个模型")
            if any(not isinstance(item, dict) or not _text(item.get("provider")) or not isinstance(item.get("model"), str)
                   for item in models):
                raise ValueError("并行模型须提供 provider 和 model")
            with ThreadPoolExecutor(max_workers=len(models)) as pool:
                requests = [pool.submit(self._generate_candidates, prompt, context, [angle], index, project_id,
                                        item["provider"], item["model"])
                            for index, (angle, item) in enumerate(zip(angles, models), 1)]
                options = []
                for index, (request, item) in enumerate(zip(requests, models), 1):
                    try:
                        options.extend(request.result())
                    except _ModelUnavailable as exc:
                        options.append(OptionCandidate(
                            f"opt_{index}", index, "模型生成失败", angles[index - 1],
                            model_name=item["model"], provider=item["provider"], usage_source="unavailable", error=str(exc),
                        ))
            if all(option.error for option in options):
                raise _ModelUnavailable("所有模型均不可用，请检查 LLM 设置或连接状态")
        else:
            raise ValueError("未知的方案生成模式")

        proposal = ProposalSet(uuid4().hex[:16], prompt, preset, mode, context, project_id, session_id, options,
                               sum(option.tokens_used for option in options), round((time.monotonic() - started) * 1000))
        self.store.save(proposal)
        return proposal

    def select_option(self, proposal_id: str, option_id: str, note: str = "") -> ProposalSet:
        proposal = self.store.record_selection(proposal_id, option_id, note)
        selected = next(option for option in proposal.options if option.option_id == option_id)
        _record_feedback(proposal, [selected])
        return proposal

    def synthesize_options(self, proposal_id: str, option_ids: list[str], instruction: str = "") -> dict:
        proposal = self.store.get(proposal_id)
        if proposal is None:
            raise KeyError("方案记录不存在")
        available = {option.option_id: option for option in proposal.options if not option.error}
        if len(set(option_ids)) < 2 or any(option_id not in available for option_id in option_ids):
            raise ValueError("请选择至少两个不同且有效的候选方案")
        chosen = [available[option_id] for option_id in dict.fromkeys(option_ids)]
        payload = {"prompt": proposal.prompt, "context": proposal.context, "instruction": instruction,
                   "options": [{"option_id": option.option_id, **{key: getattr(option, key) for key in _FIELDS}}
                               for option in chosen]}
        reply = self._ask(_SYNTHESIZE_SYSTEM, payload, proposal.project_id, "proposal_synthesis", 4096)
        merged = next((value for value in _json_values(reply.text)
                       if isinstance(value, dict) and _text(value.get("merged_content"))), {})
        rationale = _text(merged.get("rationale"))
        if not merged or reply.truncated:
            rationale = "模型输出格式不完整，请核对原文后采纳。" + ("\n" + rationale if rationale else "")
        result = {
            "title": _text(merged.get("title")) or "融合终稿", "summary": _text(merged.get("summary")),
            "merged_content": _text(merged.get("merged_content")) or reply.text, "rationale": rationale,
            "source_option_ids": [option.option_id for option in chosen], "tokens_used": reply.tokens_used,
            "latency_ms": reply.latency_ms, "model_name": reply.model_name,
        }
        self.store.save_synthesis(proposal_id, result)
        _record_feedback(proposal, chosen)
        return result
