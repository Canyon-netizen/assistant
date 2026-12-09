r"""paper_review skill — 结构化论文 review schema 定义、校验、渲染与生成。

依赖 pydantic>=2.0。

定义结构化论文 review schema：
- summary / strengths / weaknesses / questions
- soundness / contribution / presentation (1-4)
- overall (1-10) / confidence (1-5)
- recommendation: accept | weak_accept | borderline | weak_reject | reject

三个核心能力：
1. parse_review() — 校验 LLM 输出为合法 PaperReview（容忍 markdown 围栏）
2. render_markdown() — 把 review dict 渲染为可粘贴的 markdown review
3. generate_review() — 调 LLM 生成 review；校验失败重试一次；支持注入 FakeLLM

v1.0.0: schema + parse_review
v1.1.0: render_markdown + generate_review（注入式 LLM，可独立测试）
v1.3.0: PDF 正文与章节摘录；模型、报告共享可复算的阅读范围
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Callable, Dict, List, Literal, Optional

from pydantic import BaseModel, Field, ValidationError, field_validator

SKILL_NAME = "paper_review"
# 1.2.0（2026-10-02）：system prompt 加语言指令 —— 评审正文中文、
# 术语与编号保留英文原文。修之前 prompt 通篇英文无语言指令，模型用
# 英文写正文、渲染层套中文标签，一份 review 里中英混排。
# 1.1.0：render_markdown 的输出形态（本次改动下逐字不变）
SKILL_VERSION = "1.3.0"

Recommendation = Literal["accept", "weak_accept", "borderline", "weak_reject", "reject"]


class ReviewPoint(BaseModel):
    """单条意见：结论 + 证据 + 建议，强制分开写避免空泛评价。"""
    claim: str = Field(..., min_length=5, description="一句话结论")
    evidence: str = Field("", description="论文中的证据，如 'Sec 4.2 / Table 3'")
    suggestion: str = Field("", description="可执行的修改建议")


class PaperReview(BaseModel):
    """与主流会议 review form 对齐的结构化 review。"""
    summary: str = Field(..., min_length=20)
    strengths: List[ReviewPoint] = Field(..., min_length=1)
    weaknesses: List[ReviewPoint] = Field(..., min_length=1)
    questions: List[str] = Field(default_factory=list)
    soundness: int = Field(..., ge=1, le=4)
    contribution: int = Field(..., ge=1, le=4)
    presentation: int = Field(..., ge=1, le=4)
    overall: int = Field(..., ge=1, le=10)
    confidence: int = Field(3, ge=1, le=5)
    recommendation: Recommendation
    meta: Dict[str, Any] = Field(default_factory=dict)

    @field_validator("questions")
    @classmethod
    def _questions_non_empty_strings(cls, v: List[str]) -> List[str]:
        return [q.strip() for q in v if q and q.strip()]


_FENCE_RE = re.compile(r"^\s*`{3}(?:json)?\s*|\s*`{3}\s*$", re.MULTILINE)


def parse_review(payload: str | Dict[str, Any]) -> Dict[str, Any]:
    """把 LLM 返回的 JSON 文本 / dict 校验成 PaperReview（容忍 markdown 围栏）。

    Args:
        payload: JSON 字符串或 dict

    Returns:
        {valid: bool, errors: List[str], review: Optional[dict]}
    """
    if isinstance(payload, str):
        raw = _FENCE_RE.sub("", payload.strip())
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as e:
            return {"valid": False, "errors": [f"JSON 解析失败: {e}"], "review": None}

    try:
        review = PaperReview.model_validate(payload)
    except ValidationError as e:
        errors = [
            f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}"
            for err in e.errors()
        ]
        return {"valid": False, "errors": errors, "review": None}

    return {"valid": True, "errors": [], "review": review.model_dump()}


# ──────────────────────── B-018-2 生成与渲染 ────────────────────────

# JSON schema 截到 2000 字符嵌入 prompt（避免过长）
SCHEMA_HINT = json.dumps(PaperReview.model_json_schema(), ensure_ascii=False)[:2000]

REVIEW_SYSTEM_PROMPT = (
    "You are a rigorous but constructive peer reviewer. "
    "Return ONLY a JSON object matching this schema (no prose, no markdown fence):\n"
    f"{SCHEMA_HINT}\n"
    "Rules: strengths/weaknesses must cite section or table numbers; "
    "scores must follow the form ranges; never invent citations. "
    "The reading scope and excerpt offsets describe the ONLY evidence you received. "
    "For unread experiments, appendices or missing evidence, explicitly say 无法判断; "
    "do not infer that an unread section or experiment does not exist. "
    "Scores and recommendations based on excerpts are provisional.\n"
    # 语言（2026-10-02 修）：调用方传进来的正文和请求都是中文（见
    # workflows/templates/paper_deep_read.yaml 的 structured_review 步骤），
    # 而这个 system prompt 原本**通篇英文、没有任何语言指令** —— 模型于是
    # 用英文写 summary/claim/evidence/suggestion，渲染层再套上中文的
    # 「证据:」「建议:」，一份 review 里中英混排。
    #
    # 刻意**不**写成「把一切都译成中文」：术语、指标名、模型/数据集名、
    # Sec/Table 编号、引用标记一旦被译或音译，审稿人反而对不上原文，
    # 也就失去了「可核查」这个属性。所以只约束叙述性文字。
    "Language: write the review content in Chinese — summary, claims, "
    "evidence descriptions, suggestions and questions. "
    "Keep these in their original English and do NOT translate or "
    "transliterate them: technical terms, model / metric / dataset names, "
    "section and table numbers (e.g. 'Sec 4.2', 'Table 3'), and citation markers. "
    "The JSON keys and the recommendation enum values must stay exactly as the schema."
)

# LLM 客户端契约：chat(system, user, temperature) -> str
LLMCallable = Callable[[str, str, float], str]


def _default_llm() -> LLMCallable:
    """默认 LLM 客户端；未配置时给出可读错误。"""
    try:
        # 刻意用 get_default_client() 而不是 LLMClient()：
        # 桌面 app 不设 LLM_BASE_URL / LLM_API_KEY / LLM_MODEL 环境变量，
        # 无参 LLMClient() 会落到硬编码的 api.openai.com + gpt-4o-mini，
        # 在真机上稳定 30 秒超时。2026-10-01 实测：paper_deep_read 的
        # structured_review 对所有 app 用户永远是 skipped，审稿人视角的
        # review 一次都没跑出来过。app 侧会把真实客户端注入进来，
        # 且客户端自带协议（OpenAI 兼容 / Anthropic 原生），
        # 这里不需要知道连的是哪一家。
        from skills.router import get_default_client
        client = get_default_client()

        def _chat(system: str, user: str, temperature: float) -> str:
            return client.chat(system, user, temperature=temperature)
        return _chat
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(
            f"未配置 LLM_BASE_URL / LLM_API_KEY / LLM_MODEL（{e}）。"
            "可通过 llm= 参数注入 FakeLLM 进行测试。"
        ) from e


# 渲染层标签表（2026-10-02 修）
#
# 修之前 render_markdown 把「证据:」「建议:」「_无_」写死成中文，
# 而同一份 review 的正文由模型按英文 prompt 生成 —— 一份 review 里中英混排。
# 现在这些标签随 lang 走；**lang="zh" 逐字复刻修之前的输出**，
# 所以现有调用方（generate_review）、workflows 模板和既有测试都零影响。
#
# 「_」占位符两种语种都保留：markdown 里它渲染成斜体，是排版约定不是文案。
_RENDER_LABELS: Dict[str, Dict[str, str]] = {
    "zh": {
        "summary": "Summary",
        "scores": "Scores",
        "recommendation": "Recommendation",
        "strengths": "Strengths",
        "weaknesses": "Weaknesses",
        "questions": "Questions",
        "evidence": "证据",
        "suggestion": "建议",
        "empty": "_无_",
    },
    "en": {
        "summary": "Summary",
        "scores": "Scores",
        "recommendation": "Recommendation",
        "strengths": "Strengths",
        "weaknesses": "Weaknesses",
        "questions": "Questions",
        "evidence": "Evidence",
        "suggestion": "Suggestion",
        "empty": "_None_",
    },
}

DEFAULT_RENDER_LANG = "zh"


def render_markdown(review: Dict[str, Any], lang: str = DEFAULT_RENDER_LANG) -> str:
    """把校验后的 review dict 渲染成可直接粘贴的 markdown review。

    Args:
        review: parse_review() 返回的 review dict（含 summary / scores / strengths / ...）
        lang: 渲染标签语种，"zh"（默认，与 1.1.0 行为逐字一致）或 "en"。
              未知语种降级到默认语种，不抛异常 —— 渲染失败不该让
              一份已经生成成功的 review 拿不到。

    Returns:
        markdown 字符串：Summary / Scores / Recommendation / Strengths / Weaknesses / Questions
    """
    labels = _RENDER_LABELS.get(lang) or _RENDER_LABELS[DEFAULT_RENDER_LANG]

    def _points(items: List[Dict[str, Any]]) -> str:
        if not items:
            return labels["empty"]
        out: List[str] = []
        for p in items:
            line = f"- **{p.get('claim', '')}**"
            if p.get("evidence"):
                line += f" — {labels['evidence']}: {p['evidence']}"
            if p.get("suggestion"):
                line += f"\n  - {labels['suggestion']}: {p['suggestion']}"
            out.append(line)
        return "\n".join(out)

    scores = (
        f"| soundness | contribution | presentation | overall | confidence |\n"
        f"|---|---|---|---|---|\n"
        f"| {review['soundness']}/4 | {review['contribution']}/4 | "
        f"{review['presentation']}/4 | {review['overall']}/10 | "
        f"{review['confidence']}/5 |"
    )
    questions_raw = review.get("questions") or []
    questions = "\n".join(f"{i}. {q}" for i, q in enumerate(questions_raw, 1)) \
        or labels["empty"]
    return (
        f"## {labels['summary']}\n\n{review['summary']}\n\n"
        f"## {labels['scores']}\n\n{scores}\n\n"
        f"**{labels['recommendation']}**: `{review['recommendation']}`\n\n"
        f"## {labels['strengths']}\n\n{_points(review.get('strengths') or [])}\n\n"
        f"## {labels['weaknesses']}\n\n{_points(review.get('weaknesses') or [])}\n\n"
        f"## {labels['questions']}\n\n{questions}\n"
    )


def _select_review_ranges(text: str, budget: int) -> List[Dict[str, Any]]:
    """在原文上选取章节首尾；区间可复算，不把分散摘录伪装成连续正文。"""
    from core.sections import iter_by_heading

    spans = iter_by_heading(text)
    # 标题识别不到时仍覆盖前、中、后；不声称识别到了实验或方法章节。
    if len(spans) <= 1:
        marks = [0, len(text) // 3, 2 * len(text) // 3, len(text)]
        spans = [(name, marks[i], marks[i + 1]) for i, name in enumerate(
            ("前部（章节未识别）", "中部（章节未识别）", "末部（章节未识别）"))
            if marks[i + 1] > marks[i]]
    # 最多 12 个章节，限制摘录标签的额外上下文；跨全文均匀选取，保留原顺序。
    if len(spans) > 12:
        indices = [round(i * (len(spans) - 1) / 11) for i in range(12)]
        spans = [spans[i] for i in indices]
    quotas = [0] * len(spans)
    remaining = budget
    active = list(range(len(spans)))
    while remaining and active:
        share = max(1, remaining // len(active))
        for i in active:
            take = min(share, remaining, spans[i][2] - spans[i][1] - quotas[i])
            quotas[i] += take
            remaining -= take
        active = [i for i in active if quotas[i] < spans[i][2] - spans[i][1]]
    out = []
    for (name, start, end), quota in zip(spans, quotas):
        if not quota:
            continue
        if quota == end - start:
            parts = [(start, end)]
        else:
            head = (quota + 1) // 2
            parts = [(start, start + head)]
            if quota > head:
                parts.append((end - (quota - head), end))
        out.extend({"section": name, "start": a, "end": b} for a, b in parts)
    return out


def _reading_note(scope: Dict[str, Any]) -> str:
    """同一条证据边界进入模型与交付物，内容不由模型决定。"""
    kind = {"abstract": "仅摘要", "pdf_body": "PDF 正文（参考文献已分离）",
            "pdf_text": "PDF 提取文本", "provided_text": "用户提供文本，完整性未证实"}[scope["source_kind"]]
    note = (f"阅读范围：{kind}；选取已提供原文的 {scope['selected_chars']}/{scope['source_chars']} 字符"
            f"（{scope['selected_ratio'] * 100:.1f}%），"
            + ("局部阅读。" if scope["partial"] else "只覆盖所提供文本，不能据此宣称已读论文全文。"))
    pages = scope.get("pages_parsed")
    if scope["source_label"]:
        note += f" 来源：{scope['source_label']}。"
    if pages is not None:
        note += f" PDF 解析页码：{','.join(map(str, pages)) or '无'}；总页数：{scope.get('pages_total') or '未知'}。"
    note += " 未读部分的实验充分性、消融、表格与附录必须写无法判断；评分和推荐仅作初步意见。"
    return note


def _reading_markdown(scope: Dict[str, Any]) -> str:
    lines = ["## 阅读范围", "", _reading_note(scope), "",
             f"- 来源：{scope['source_label'] or '用户提供文本'}",
             "- 字符比例以已提供/已解析文本为分母，不代表整篇论文的覆盖率。",
             f"- 选取方式：{scope['selection']}；字符区间为原文的零基半开区间。",
             f"- 提供/解析文本 SHA-256：`{scope['source_sha256']}`", ""]
    for note in scope["notes"]:
        lines.extend([f"> {str(note).replace(chr(10), ' ')}", ""])
    if scope["ranges"]:
        lines.extend(["| 章节/位置 | 起点 | 终点 |", "|---|---:|---:|"])
        for part in scope["ranges"]:
            label = str(part["section"]).replace("|", "\\|").replace("\n", " ")
            lines.append(f"| {label} | {part['start']} | {part['end']} |")
    return "\n".join(lines) + "\n\n"


def generate_review(
    text: str,
    llm: Optional[LLMCallable] = None,
    max_chars: int = 12000,
    *,
    reading_context: Optional[Dict[str, Any]] = None,
    select_sections: bool = False,
) -> Dict[str, Any]:
    """调 LLM 生成 review；校验失败带 errors 重试一次（最多 2 次）。

    Args:
        text: 论文正文 / abstract
        llm: 可注入的 LLM 客户端（默认从 skills.router.LLMClient）
        max_chars: 喂给 LLM 的正文截断长度（控制 prompt 成本）
        reading_context: 生产入口提供的来源、解析页码与警告（不由模型填写）
        select_sections: 超预算时按章节首尾选取；原文字符总量仍由 max_chars 限制

    Returns:
        {
          valid: bool,
          review: dict | None,
          markdown: str | None,
          raw: str,           # 最后一次 LLM 输出，便于调试
          attempts: int,
          truncated: bool,
          truncated_ratio: float,   # 实际送进 LLM 的比例（1.0 = 没截）
          errors: List[str],
        }
    """
    if (not isinstance(max_chars, int) or isinstance(max_chars, bool) or max_chars <= 0
            or not isinstance(text, str)):
        return {"valid": False, "review": None, "markdown": None, "raw": "",
                "attempts": 0, "errors": ["text 必须是字符串，max_chars 必须是正整数"]}
    context = dict(reading_context or {})
    body = text[:max_chars] if text else ""
    ranges = [{"section": "提供文本", "start": 0, "end": len(body)}] if body else []
    selection = "all" if len(text) <= max_chars else "prefix"
    excerpt = body
    if select_sections and len(text) > max_chars:
        ranges = _select_review_ranges(text, max_chars)
        body = "".join(text[p["start"]:p["end"]] for p in ranges)
        excerpt = "\n\n".join(
            f"[原文摘录：{p['section']}；字符 {p['start']}:{p['end']}]\n"
            + text[p["start"]:p["end"]] for p in ranges)
        selection = "section_excerpts"
    truncated = bool(text) and len(text) > max_chars
    # 截断比例也要给出来：「截了」不如「只读了 0.89%」有用 ——
    # 后者让调用方知道这份 review 的可信度有多低。
    truncated_ratio = (round(len(body) / len(text), 6) if text else 1.0)
    scope = {"source_kind": context.get("source_kind", "provided_text"),
             "source_label": context.get("source_label", ""),
             "source_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
             "source_chars": len(text), "selected_chars": len(body),
             "selected_ratio": truncated_ratio, "selection": selection, "ranges": ranges,
             "partial": truncated or context.get("partial", False),
             "notes": list(context.get("notes") or [])}
    for key in ("pages_total", "pages_parsed", "text_source"):
        if key in context:
            scope[key] = context[key]
    common = {"truncated": truncated, "truncated_ratio": truncated_ratio,
              "reading_scope": scope}
    if scope["partial"]:
        common["warning"] = _reading_note(scope)
        if context.get("warnings"):
            common["warning"] += " " + "；".join(context["warnings"])

    if llm is None:
        try:
            llm = _default_llm()
        except RuntimeError as e:
            return {
                "valid": False,
                "review": None,
                "markdown": None,
                "raw": "",
                "attempts": 0,
                **common,
                "errors": [str(e)],
            }

    evidence_prompt = _reading_note(scope)
    if scope["notes"]:
        evidence_prompt += "\n" + "\n".join(scope["notes"])
    initial_user = f"{evidence_prompt}\n\nReview this paper:\n\n{excerpt}"
    user = initial_user
    last_raw = ""
    errors: List[str] = []

    for attempt in range(2):
        # LLM 调用本身必须兜住。_default_llm() 只在"构造 client"时可能失败，而
        # LLMClient 的 base_url / model 全都有硬编码默认值，构造几乎不会失败 ——
        # 真正会失败的是这次网络调用（连不上 / 超时 / 5xx）。实测本机 ollama 没起时
        # 这里抛 urllib.error.URLError 一路冒出 run()，既没走到 designed 的
        # valid=false 降级，也没进重试。重试对传输层错误没有意义，直接收成降级结果。
        try:
            last_raw = llm(REVIEW_SYSTEM_PROMPT, user, temperature=0.0)
        except Exception as e:  # noqa: BLE001 —— 任何 LLM 故障都降级，不让 run() 抛
            return {
                "valid": False,
                "review": None,
                "markdown": None,
                "raw": "",
                "attempts": attempt + 1,
                **common,
                "errors": [f"LLM 调用失败: {type(e).__name__}: {e}"],
            }
        parsed = parse_review(last_raw)
        if parsed["valid"]:
            review_dict = parsed["review"]
            # 这份范围由实际选取计算；模型 meta 里的自报范围不能覆盖它。
            review_dict["meta"]["reading_scope"] = scope
            return {
                "valid": True,
                "review": review_dict,
                "markdown": _reading_markdown(scope) + render_markdown(review_dict),
                "raw": last_raw,
                "attempts": attempt + 1,
                **common,
                "errors": [],
            }
        errors = parsed["errors"]
        # 把 validator 的报错拼回 prompt，让 LLM 知道上次哪里坏了
        user = (
            f"{initial_user}\n\n"
            "Your previous output failed schema validation:\n"
            + "\n".join(f"- {e}" for e in errors)
            + "\nReturn corrected JSON only."
        )

    return {
        "valid": False,
        "review": None,
        "markdown": None,
        "raw": last_raw,
        "attempts": 2,
        **common,
        "errors": errors + ["两次生成均未通过 schema 校验"],
    }


def run(
    action: str = "schema",
    text: Optional[str] = None,
    path: Optional[str] = None,
    review_json: Optional[str] = None,
    max_chars: int = 12000,
    output: Optional[str] = None,
    document: Optional[Dict[str, Any]] = None,
    text_kind: str = "provided_text",
    source_label: str = "",
) -> Dict[str, Any]:
    """结构化 paper review 入口。

    Args:
        action: schema（仅校验）/ generate（调 LLM 生成）
        text: 论文文本或 abstract（generate 必填；与 path 二选一）
        path: PDF 或文本路径
        review_json: 已生成的 review JSON（schema 模式必填）
        max_chars: generate 模式下正文截断长度
        output: generate 模式下可选的 markdown 落盘路径
        document: pdf_parser 解析结果；优先正文，text 作为下载失败后的备用文本
        text_kind: 备用文本是 provided_text 或 abstract；摘要必须声明无法判断未读实验
        source_label: 论文 ID 或来源名称
    """
    if action == "schema":
        if not review_json:
            return {"error": "schema 动作需要 review_json 参数"}
        if isinstance(review_json, str):
            try:
                review_json_obj = json.loads(review_json)
            except json.JSONDecodeError:
                return {"valid": False, "errors": ["review_json 不是有效的 JSON"]}
        else:
            review_json_obj = review_json
        return parse_review(review_json_obj)

    if action == "generate":
        if text_kind not in ("provided_text", "abstract"):
            return {"error": "text_kind 只支持 provided_text 或 abstract"}
        if not isinstance(source_label, str):
            return {"error": "source_label 必须是字符串"}
        context = {"source_kind": text_kind, "source_label": source_label[:200],
                   "partial": text_kind == "abstract", "notes": [], "warnings": []}
        # 读取正文
        body = text
        # 读了哪些页 / 全文多长 —— 截断信息要建立在**这些**数上
        pages_read: Optional[int] = None
        pages_total: Optional[int] = None
        if not body and path:
            from pathlib import Path
            p = Path(path)
            if p.suffix.lower() == ".pdf":
                from skills.research.pdf_parser import run as pdf_run
                # ⚠ 2026-10-01 修：原来这里是 `pages="1-3"` 紧跟 `[:5000]`，
                # 两层截断叠在一起，而**两层都看不见**：
                #   ① pages="1-3" 读一篇 30 页论文的 1/10；
                #   ② [:5000] 又砍掉 5000 字符；
                #   ③ 然后 generate_review(body, max_chars=12000) 里的
                #      `truncated = len(text) > max_chars` 看到 5000 < 12000，
                #      于是 **truncated 恒为 False** ——
                #      CLI 里那句「⚠️ 正文被截断」永远不打印，
                #      调用方拿到的就是一份「完整的 review」。
                # 实测一篇 30 页论文：全文 564240 字符，
                # 送进 LLM 的是 5000（0.89%），报告说没截断。
                #
                # 改成：只留 `max_chars` 这**一个**看得见的界。
                # 页数不再限制 —— 多花的只是解一次 PDF，
                # 而喂给模型的字数一直由 max_chars 说了算（本来就是它）。
                result = pdf_run(source="file_path", source_value=str(p),
                                  pages="all", extract=["text"])
                if result.get("error") and not (result.get("body_text") or result.get("text")):
                    return {"error": "PDF 解析失败: %s" % result["error"]}
                document = result
                context["source_label"] = source_label[:200] or p.name
            else:
                body = p.read_text(encoding="utf-8", errors="replace")
        if isinstance(document, dict):
            # body_text 存在但为空可能表示材料只有 References；不能退回原始
            # text 把参考文献当成实验正文。只有旧解析结果没这个键才用 text。
            parsed_body = document.get("body_text") if "body_text" in document else document.get("text")
            if isinstance(parsed_body, str) and parsed_body.strip():
                body = parsed_body
                context["source_kind"] = "pdf_body" if document.get("body_text") else "pdf_text"
                context["partial"] = False
                total = document.get("pages_total")
                pages_total = total if isinstance(total, int) and not isinstance(total, bool) and total > 0 else None
                parsed_pages = document.get("pages_parsed")
                page_indices = sorted(set(i for i in (parsed_pages if isinstance(parsed_pages, list) else [])
                                          if isinstance(i, int) and not isinstance(i, bool) and i >= 0
                                          and (pages_total is None or i < pages_total)))
                pages_read = len(page_indices)
                context.update(pages_total=pages_total, pages_parsed=[i + 1 for i in page_indices],
                               text_source=str(document.get("text_source") or "unknown"))
                if pages_total is None or pages_read < pages_total:
                    context["partial"] = True
                if document.get("body_note"):
                    context["notes"].append(str(document["body_note"]))
            else:
                context["partial"] = True
                context["warnings"].append("PDF 正文未获取到，降级使用所提供文本。")
            for key in ("warning", "error"):
                if document.get(key):
                    context["partial"] = True
                    context["warnings"].append(str(document[key]))
        elif document is not None:
            context["partial"] = True
            context["warnings"].append("PDF 正文未获取到，降级使用所提供文本。")
        context["notes"].extend(context["warnings"])
        if (not isinstance(body, str) or not body.strip()
                or re.fullmatch(r"«未解析:[^»]+»", body.strip())):
            return {"error": "generate 动作需要 text 或 path 参数"}

        result = generate_review(body, max_chars=max_chars, reading_context=context,
                                 select_sections=context["source_kind"].startswith("pdf_"))
        result["text_length"] = len(body)
        if pages_total is not None:
            result["pages_total"] = pages_total
            result["pages_read"] = pages_read
            if pages_total and pages_read is not None and pages_read < pages_total:
                result["partial_read"] = True
        if output and result.get("markdown"):
            from pathlib import Path
            out = Path(output)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(result["markdown"], encoding="utf-8")
            result["output"] = str(out)
        return result

    return {"error": f"未知 action: {action}", "valid_actions": ["schema", "generate"]}


# ────────────────────────── 注册函数 ──────────────────────────

# router_registry.dispatch 用 `run_fn(**input_data)` 展开调用，所以不能把 run()
# 直接扔给 registry（多传一个 key 就 TypeError）。适配器挑认识的参数转发，
# 缺参 / 异常翻成可读 error dict。
#
# LLM 侧：action=generate 走 generate_review()，它内部在没配 LLM 时已经返回
# valid=False + errors 的降级结果（见 generate_review），适配器不重复兜一遍，
# 原样转发即可。
_RUN_KEYS = ("action", "text", "path", "review_json", "max_chars", "output",
             "document", "text_kind", "source_label")

METADATA = {
    "description": "结构化论文 review：校验 review JSON schema，或调 LLM 生成符合 schema 的 markdown review",
    "version": SKILL_VERSION,
    "inputs": {
        "action": {"type": "str", "required": False, "default": "schema",
                   "description": "schema（仅校验 review_json）| generate（调 LLM 生成）"},
        "review_json": {"type": "dict | str", "required": False,
                        "description": "待校验的 review JSON（对象或字符串，action=schema 必填）"},
        "text": {"type": "str", "required": False,
                 "description": "论文正文 / abstract（action=generate，与 path 二选一）"},
        "path": {"type": "str", "required": False, "description": "PDF 或文本路径（action=generate）"},
        "max_chars": {"type": "int", "required": False, "default": 12000,
                      "description": "generate 模式下喂给 LLM 的正文截断长度"},
        "output": {"type": "str", "required": False, "description": "generate 模式下可选的 markdown 落盘路径"},
        "document": {"type": "dict", "required": False, "description": "pdf_parser 返回的解析结果，优先使用 body_text"},
        "text_kind": {"type": "str", "required": False, "default": "provided_text",
                      "description": "provided_text 或 abstract；PDF 不可用时声明降级文本的证据类型"},
        "source_label": {"type": "str", "required": False, "description": "论文 ID 或来源名称，用于阅读范围记录"},
    },
    "outputs": {"type": "dict", "description": "schema 模式返回 {valid, review, errors}；generate 模式返回 {valid, review, markdown, raw, attempts, errors}"},
    "needs_llm": "仅 action=generate 需要；未配置 LLM 时返回 valid=false + errors，不抛异常",
    "notes": "action 非法时返回 {'error': '未知 action', 'valid_actions': [...]}",
}


def _dispatch(**kwargs: Any) -> Dict[str, Any]:
    """路由适配器：转发给 run()，缺参与异常都降级成 error dict。"""
    args: Dict[str, Any] = {k: kwargs[k] for k in _RUN_KEYS if k in kwargs}
    try:
        return run(**args)
    except Exception as e:  # noqa: BLE001 —— LLM 不可用/pydantic 异常一律降级，不让 dispatch 冒泡
        return {"error": f"paper_review 执行失败：{type(e).__name__}: {e}"}


def register(router):
    """注册到路由表。"""
    router.register(SKILL_NAME, _dispatch, METADATA)


# ────────────────────────── CLI ──────────────────────────


def main():
    import argparse, json

    ap = argparse.ArgumentParser(description=f"{SKILL_NAME} (v{SKILL_VERSION})")
    ap.add_argument(
        "--action", default="schema", choices=["schema", "generate"],
        help="schema=只校验 review_json; generate=调 LLM 生成 markdown review",
    )
    ap.add_argument("--text", help="论文文本或 abstract")
    ap.add_argument("--path", help="PDF 或文本路径")
    ap.add_argument("--review-json", dest="review_json",
                    help="已生成的 review JSON（schema 模式必填）")
    ap.add_argument("--validate", help="校验指定 JSON 文件（schema 模式）")
    ap.add_argument("--max-chars", dest="max_chars", type=int, default=12000,
                    help="generate 模式下正文截断长度")
    ap.add_argument("--output", help="generate 模式下 markdown 落盘路径")
    args = ap.parse_args()

    # 读取 review_json / 校验文件
    review_input = args.review_json
    if args.validate:
        from pathlib import Path
        review_input = Path(args.validate).read_text(encoding="utf-8")

    result = run(
        action=args.action,
        text=args.text,
        path=args.path,
        review_json=review_input,
        max_chars=args.max_chars,
        output=args.output,
    )

    if "error" in result and "valid" not in result:
        print(f"❌ {result['error']}")
        return

    if args.action == "schema":
        if result.get("valid"):
            print("✅ Review 格式校验通过")
            r = result["review"]
            print(f"\n摘要: {r['summary'][:100]}...")
            print(f"推荐: {r['recommendation']} | overall={r['overall']}/10")
        else:
            print("❌ Review 格式校验失败:")
            for e in result["errors"]:
                print(f"  - {e}")
    else:  # generate
        if result.get("valid"):
            print(f"✅ review 已生成（{result['attempts']} 次调用）")
            if result.get("truncated"):
                print(f"   ⚠️  正文被截断到 {result['text_length']} 字符"
                      f"（{result.get('truncated_ratio', 0) * 100:.1f}%）")
            if result.get("partial_read"):
                print(f"   ⚠️  只读了 {result['pages_read']}/"
                      f"{result['pages_total']} 页")
            if "output" in result:
                print(f"   markdown: {result['output']}")
        else:
            print(f"❌ 两次生成均失败（最后错误：{result['errors'][-1]}）")
            print(f"   最后输出: {result['raw'][:200]!r}...")


if __name__ == "__main__":
    main()
