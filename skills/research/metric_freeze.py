"""冻结实验指标契约，审计方向、代理指标、统计设计与泄漏风险。"""
from __future__ import annotations

import re
import unicodedata

from skills._research_habits import decode, digest, dispatch, entries, integer, table, text as _text

SKILL_NAME = "metric_freeze"
SKILL_VERSION = "1.0.0"

_HIGHER = r"accuracy|f1(?:[- ]score)?|bleu|rouge|m?iou|psnr|ssim|win[ _-]rate|recall|precision|auc"
_LOWER = r"loss|mse|mae|rmse|l1|l2|fid|lpips|error|latency|wer|cer|perplexity"
_PIXEL = r"pixel(?:[-_ ](?:level[-_ ])?consistency)?|psnr|(?:ms[-_ ])?ssim|mse|mae|rmse|l1|l2"
_CATEGORIES = (
    ("human", r"human|preference|mos", r"人工|人评|盲评|人类"),
    ("efficiency", r"latency|throughput|runtime|flops|memory|tokens/s", r"延迟|吞吐|显存"),
    ("structural", r"structure|structural|topology|geometry|m?iou", r"结构|拓扑|几何"),
    ("semantic", r"semantic|clip(?:score)?|task|accuracy|f1|bleu|rouge|pass@\d*|recall|precision|auc",
     r"语义|任务"),
    ("pixel", _PIXEL, r"像素|低层代理"),
)
_SECTION = re.compile(
    r"^(?P<label>primary(?:[_ ]metrics)?|diagnostic(?:[_ ]metrics)?|rejected(?:[_ ]metrics)?|"
    r"主要指标|主指标|诊断指标|拒绝指标|剔除指标)\s*[:：]\s*(?P<value>.*)$", re.I,
)
_DRAFT_FIELD = re.compile(
    r"^(title|version|seeds|significance[ _]test|freeze[ _]timestamp|notes?|标题|版本|种子|统计方案|冻结时间|备注)"
    r"\s*[:：]\s*(.*)$", re.I,
)
_DRAFT_KEYS = {
    "标题": "title", "版本": "version", "种子": "seeds", "统计方案": "significance_test",
    "冻结时间": "freeze_timestamp", "备注": "notes", "note": "notes",
}
_SPEC_FIELDS = {
    "title", "version", "seeds", "significance_test", "notes", "text", "freeze_timestamp",
    "primary_metrics", "diagnostic_metrics", "rejected_metrics", "metrics", "duplicate_metrics",
}
_TEST_TUNING = (r"tun(?:e|ing)\s+(?:(?:the\s+)?hyper[\s_-]*parameters?\s+)?"
                r"on\s+(?:the\s+)?test(?:[\s_-]+(?:set|split))?|test[\s_-]+set[\s_-]+tuning")
_PROTECTIVE = re.compile(
    r"(?:(?<![a-z0-9])(?:zero|no|without|non)[\s_-]+(?:oracle(?:[\s_-]+leakage)?|leakage)(?![a-z0-9])|非\s*oracle|"
    r"(?<![a-z0-9])(?:prevent|avoid|forbid|ban|prohibit)\s+(?:oracle|leakage)(?![a-z0-9])|防泄漏|无泄漏|零泄漏|"
    r"(?:禁止|严禁|不得|不允许|避免|没有|不)[ \t]*(?:在)?测试集(?:上)?调参|"
    r"(?:禁止|严禁|不得|不允许|避免|不)[ \t]*(?:在)?推理阶段使用真值|"
    r"\b(?:no|never|do not|don't|avoid|forbid|prohibit)\s+"
    rf"(?:{_TEST_TUNING}|(?:use )?ground truth at inference)\b)",
    re.I,
)
_RISK = re.compile(
    rf"(?<![a-z0-9])(?:oracle|{_TEST_TUNING}|"
    r"ground truth at inference|leakage)(?![a-z0-9])|在?测试集(?:上)?调参|推理阶段使用真值", re.I,
)
_NEGATED_PREFIX = re.compile(r"(?<![a-z0-9])(?:not|non)[\s_‐‑–-]+$|(?:非|不是)\s*$", re.I)
_DETERMINISM = re.compile(r"\bdeterministic\b|确定性", re.I)
_EXPLICIT_DIRECTIONS = {
    "higher": "higher", "maximize": "higher", "↑": "higher",
    "lower": "lower", "minimize": "lower", "↓": "lower",
}


def _word(pattern, value):
    return re.search(rf"(?<![a-z0-9])(?:{pattern})(?![a-z0-9])", value, re.I)


def _direction(value):
    if "↑" in value or _word("higher|maximize", value):
        return "higher"
    if "↓" in value or _word("lower|minimize", value):
        return "lower"
    if _word(_LOWER, value):
        return "lower"
    if _word(_HIGHER, value) or re.search(r"\bpass@", value, re.I):
        return "higher"
    return "unknown"


def _metric(item):
    data = item if isinstance(item, dict) else {"name": item}
    name = _text(data.get("name") or data.get("metric"))
    label = re.sub(r"\s*[↑↓]\s*$", "", name).strip()
    if not label:
        return None
    classified_name = unicodedata.normalize("NFKC", name)
    category = _text(data.get("category")).casefold()
    if category == "task":
        category = "semantic"
    if category not in {"pixel", "semantic", "structural", "human", "efficiency"}:
        category = next((label for label, pattern, chinese in _CATEGORIES
                         if _word(pattern, classified_name) or re.search(chinese, classified_name)), "other")
    explicit = _text(data.get("direction")).casefold()
    has_direction = "direction" in data
    direction = _EXPLICIT_DIRECTIONS.get(explicit, "unknown") if has_direction else _direction(classified_name)
    metric = {
        "name": label,
        "direction": direction,
        "unit": _text(data.get("unit")),
        "formula_or_script": _text(data.get("formula_or_script") or data.get("formula") or data.get("script")),
        "category": category,
        "notes": _text(data.get("notes") or data.get("rationale")),
    }
    if data.get("invalid_direction") is True or (has_direction and explicit != "unknown" and explicit not in _EXPLICIT_DIRECTIONS):
        metric.update(direction="unknown", invalid_direction=True)
    return metric


def _draft(value, *, override_primary=False):
    if value is None:
        return {}
    decoded = decode(value)
    if isinstance(decoded, dict) and (_SPEC_FIELDS & decoded.keys()) and not ({"name", "metric"} & decoded.keys()):
        return dict(decoded)
    lines = entries(decoded)
    sections, unlabelled = {}, []
    active = None
    for line in lines:
        match = _SECTION.fullmatch(line) if isinstance(line, str) else None
        if match:
            label = match["label"].casefold()
            if label.startswith(("primary", "主")):
                active = "primary_metrics"
            elif label.startswith(("diagnostic", "诊断")):
                active = "diagnostic_metrics"
            else:
                active = "rejected_metrics"
            sections.setdefault(active, [])
            if match["value"]:
                sections[active].extend(re.split(r"[,，、]", match["value"]))
        elif isinstance(line, str) and (field := _DRAFT_FIELD.fullmatch(line)):
            label = field[1].casefold().replace(" ", "_")
            active = _DRAFT_KEYS.get(label, label)
            sections[active] = field[2]
            active = "notes" if active == "notes" else None
        elif active == "notes" and isinstance(line, str):
            sections[active] += "\n" + line
        elif active:
            sections[active].append(line)
        else:
            unlabelled.append(line)
    if not override_primary and not any(key.endswith("_metrics") for key in sections):
        sections["primary_metrics"] = unlabelled
    elif unlabelled:
        sections["text"] = "\n".join(line for line in unlabelled if isinstance(line, str))
    return sections


def _metrics(values):
    items = []
    for item in entries(values):
        if isinstance(item, dict) and not ({"name", "metric"} & item.keys()):
            for name in sorted(item, key=str):
                fields = item[name]
                if isinstance(fields, dict):
                    items.append(dict(fields, name=name))
                elif isinstance(fields, str):
                    items.append({"name": name, "direction": fields})
        else:
            items.append(item)
    return [metric for item in items if (metric := _metric(item))]


def _metric_key(metric):
    return " ".join(unicodedata.normalize("NFKC", metric["name"]).casefold().split())


def _audit(spec):
    primary = spec["primary_metrics"]
    duplicates = spec.get("duplicate_metrics", {})
    metrics = [metric for group in (primary, spec["diagnostic_metrics"], spec["rejected_metrics"], *duplicates.values())
               for metric in group]
    findings = []

    def add(code, severity, message, fix, metric=""):
        findings.append(dict(code=code, severity=severity, metric=metric, message=message, fix=fix))

    if not primary:
        add("EMPTY_PRIMARY", "fail", "未声明主指标。", "至少冻结一项主指标。")
    if len(primary) > 4:
        add("METRIC_BLOAT", "warn", "主指标超过 4 项。", "保留至多 4 项，其余移入诊断指标。")
    for group in duplicates.values():
        for name in dict.fromkeys(_metric_key(metric) for metric in group):
            add("DUPLICATE_METRIC", "warn", "同名指标只计一次。", "合并重复的指标声明。", name)
    for metric in metrics:
        if metric.get("invalid_direction"):
            add("INVALID_DIRECTION", "fail", "显式优化方向无效。", "标注 higher 或 lower。", metric["name"])
    for metric in primary:
        if metric["direction"] == "unknown" and not metric.get("invalid_direction"):
            add("MISSING_DIRECTION", "fail", "主指标的优化方向未知。", "标注 higher 或 lower。", metric["name"])
    if primary and all(metric["category"] == "pixel" for metric in primary):
        add("SINGLE_PIXEL_PROXY_TRAP", "warn" if len(primary) >= 2 else "fail",
            "纯像素代理在视角变化或错位时会惩罚合理结果，也可能漏掉语义漂移。",
            "加入结构或下游任务指标，或采用盲评人工偏好。",
            ", ".join(metric["name"] for metric in primary))
    seeds = spec["seeds"]
    prose = (spec["title"], spec["notes"], spec["text"])
    deterministic = any(not _NEGATED_PREFIX.search(value[:match.start()])
                        for value in prose for match in _DETERMINISM.finditer(value))
    if seeds == 2 or (seeds <= 1 and not deterministic):
        add("LOW_SEED_COUNT", "warn" if seeds == 2 else "fail",
            f"{seeds} 个随机种子难以评估结果的稳定性。", "使用至少 3 个种子，或记录确定性依据。")
    if seeds >= 3 and not spec["significance_test"]:
        add("MISSING_SIGNIFICANCE_PLAN", "warn", "未预先声明统计比较方案。",
            "声明配对 t 检验、Wilcoxon 检验或 Bootstrap 95% CI。")

    sources = [("", value) for value in (*prose, spec["significance_test"])]
    sources.extend((metric["name"], metric[field]) for metric in metrics
                   for field in ("name", "notes", "formula_or_script"))
    reported = set()
    for metric, value in sources:
        cleaned = _PROTECTIVE.sub(
            lambda match: match[0] if _NEGATED_PREFIX.search(value[:match.start()]) else " ", value
        )
        for match in _RISK.finditer(cleaned):
            phrase = match[0].casefold()
            if (metric, phrase) not in reported:
                reported.add((metric, phrase))
                add("LEAKAGE_OR_ORACLE_RISK", "fail", f"检测到泄漏或 Oracle 风险措辞「{match[0]}」。",
                    "改用独立验证集调参，并限制推理输入为部署时可获得的信息。", metric)
    return findings


def _render(spec, spec_hash, status, findings):
    lines = [f"# 冻结评估指标契约 / Metric Contract — {spec['title']}", "",
             f"- 版本 / Version `{spec['version']}`",
             f"- 契约哈希 / Spec hash `{spec_hash}`", f"- 审计 / Audit **{status}**"]
    sections = (
        ("primary_metrics", "主指标 / Primary Metrics"),
        ("diagnostic_metrics", "诊断指标 / Diagnostic Metrics"),
        ("rejected_metrics", "拒绝与质疑指标 / Rejected/Challenged Metrics"),
    )
    cols = ("name", "direction", "unit", "formula_or_script", "category", "notes")
    for key, header in sections:
        lines.extend(["", f"## {header}", ""])
        lines.extend(table(["指标", "方向", "单位", "公式或脚本", "类别", "说明"],
                           ([metric[col] or "—" for col in cols] for metric in spec[key])))
    lines.extend([
        "", "## 报告约束 / Reporting Invariants", "",
        f"- 随机种子 / Seeds **{spec['seeds']}**",
        f"- 置信区间或显著性 / CI or significance **{spec['significance_test'] or '未声明'}**",
        f"- 冻结时间 / Freeze timestamp **{spec['freeze_timestamp'] or '未提供'}**",
    ])
    if spec["notes"]:
        lines.append(f"- 备注 / Notes {spec['notes']}")
    if spec["text"]:
        lines.extend(["", spec["text"]])
    lines.extend(["", "## 审计发现 / Audit Findings", ""])
    lines.extend(f"- **{entry['severity']} · {entry['code']}** {entry['message']} {entry['fix']}"
                 for entry in findings)
    if not findings:
        lines.append("- 未发现触发的审计规则。")
    return "\n".join(lines) + "\n"


def run(*, title=None, version=None, primary_metrics=None, diagnostic_metrics=None,
        rejected_metrics=None, seeds=None, significance_test=None, notes=None,
        text=None, metrics=None, freeze_timestamp=None):
    """冻结显式指标或一份文本/JSON 草案。冻结时间由调用方传入以便重放。"""
    alias = _draft(metrics)
    draft = _draft(text, override_primary=primary_metrics is not None or "primary_metrics" in alias)
    draft.update({key: value for key, value in alias.items() if key not in draft})
    spec = {
        "title": _text(title or draft.get("title")) or "Untitled Experiment Metric Contract",
        "version": _text(version or draft.get("version")) or "v1.0-LEAN-FROZEN",
        "seeds": integer(seeds if seeds is not None else draft.get("seeds"), 3),
        "significance_test": _text(significance_test if significance_test is not None else draft.get("significance_test")),
        "notes": "\n".join(dict.fromkeys(filter(None, (_text(draft.get("notes")), _text(notes))))),
        "text": _text(draft.get("text")),
        "freeze_timestamp": _text(freeze_timestamp or draft.get("freeze_timestamp")) or None,
    }
    duplicates = {}
    saved_duplicates = draft.get("duplicate_metrics")
    for key, value in (("primary_metrics", primary_metrics), ("diagnostic_metrics", diagnostic_metrics),
                       ("rejected_metrics", rejected_metrics)):
        if value is None:
            value = alias.get(key) if metrics is not None and key in alias else draft.get(key)
            if key == "primary_metrics" and value is None:
                value = draft.get("metrics")
        unique = {}
        repeated = _metrics(saved_duplicates.get(key)) if isinstance(saved_duplicates, dict) else []
        for metric in _metrics(value):
            name = _metric_key(metric)
            if name in unique:
                repeated.append(metric)
            else:
                unique[name] = metric
        spec[key] = list(unique.values())
        if repeated:
            duplicates[key] = repeated
    if duplicates:
        spec["duplicate_metrics"] = duplicates
    findings = _audit(spec)
    severities = {entry["severity"] for entry in findings}
    status = "fail" if "fail" in severities else "warn" if "warn" in severities else "pass"
    signal = {"hint": next(entry["message"] for entry in findings if entry["severity"] == status)} if findings else {}
    spec_hash = digest(spec)
    summary = f"{spec['title']} · {status} · {len(spec['primary_metrics'])} 项主指标 · {len(findings)} 条发现"
    return dict(status=status, version=spec["version"], spec_hash=spec_hash, summary=summary, findings=findings,
                normalized_spec=spec, frozen_spec_markdown=_render(spec, spec_hash, status, findings),
                summary_markdown=f"**{summary}**（`{spec_hash}`）", **signal)


METADATA = {
    "description": "冻结精简实验指标契约，检查像素代理、种子、统计方案与数据泄漏。",
    "version": SKILL_VERSION,
    "inputs": {
        key: {"type": kind, "required": False, "description": description}
        for key, kind, description in (
            ("title", "str", "契约标题"), ("version", "str", "契约版本"),
            ("primary_metrics", "list", "主指标，接受列表、JSON 或分行文本"),
            ("diagnostic_metrics", "list", "诊断指标"), ("rejected_metrics", "list", "质疑或剔除指标及理由"),
            ("seeds", "int", "随机种子数"), ("significance_test", "str", "显著性检验或置信区间"),
            ("notes", "str", "补充备注"), ("text", "str", "指标草案"),
            ("metrics", "list", "主指标或指标草案别名"), ("freeze_timestamp", "str", "调用方记录的冻结时间"),
        )
    },
    "outputs": {"type": "dict", "description": "审计结果、契约哈希与 Markdown 契约"},
    "notes": "纯本地规则检查。",
}


def _dispatch(**kwargs):
    return dispatch(SKILL_NAME, run, METADATA["inputs"], kwargs)


def register(router):
    router.register(SKILL_NAME, _dispatch, METADATA)
