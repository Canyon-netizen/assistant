"""translation_glossary skill — 术语表一致性。"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from skills.media.translate import _mask, _restore, TranslateInput, TranslateOutput, run as _translate_run

SKILL_NAME = "translation_glossary"
SKILL_VERSION = "1.1.0"

DEFAULT_GLOSSARY_PATH = Path(__file__).parents[1] / "glossary.example.json"


def _load_glossary(
    glossary_path: Optional[str] = None,
    glossary: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """加载术语表：inline glossary 优先，其次文件，都没有则返回空表。"""
    if glossary:
        return {"terms": {str(k): str(v) for k, v in glossary.items()}, "source": "inline"}
    path = Path(glossary_path) if glossary_path else DEFAULT_GLOSSARY_PATH
    if not path.exists():
        return {"terms": {}, "source": str(path), "warning": "术语表不存在，按无术语表翻译"}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return {"terms": {}, "source": str(path), "warning": f"术语表解析失败: {e}"}
    if any(isinstance(v, dict) for v in raw.values()):  # {"en->zh": {...}} 形态
        flat: Dict[str, str] = {}
        for pair in raw.values():
            flat.update({str(k): str(v) for k, v in pair.items()})
    else:
        flat = {str(k): str(v) for k, v in raw.items()}
    return {"terms": flat, "source": str(path)}


def _build_glossary_hint(terms: Dict[str, str]) -> str:
    """把术语表渲染成 prompt 里的硬约束段。"""
    if not terms:
        return ""
    lines = [f'- "{src}" MUST be translated as "{tgt}"' for src, tgt in terms.items()]
    return "Glossary (non-negotiable):\n" + "\n".join(lines) + "\n"


def _check_terms(
    source_text: str,
    translated_text: str,
    terms: Dict[str, str],
    enforce: bool = True,
) -> Dict[str, Any]:
    """校验术语命中；enforce=True 时对漏检项做强制替换。"""
    report: List[Dict[str, Any]] = []
    out = translated_text
    for src, tgt in terms.items():
        if src.lower() not in source_text.lower():
            continue  # 原文没出现，不参与统计
        target_hit = tgt in out
        action = "kept" if target_hit else ("forced" if enforce else "missed")
        if not target_hit and enforce:
            out = out.replace(src, tgt)  # LLM 把术语留成原文时兜底
        report.append(
            {
                "source_term": src,
                "required_target": tgt,
                "source_hit": True,
                "target_hit": target_hit,
                "action": action,
            }
        )
    hit = sum(1 for r in report if r["target_hit"])
    return {
        "text": out,
        "term_report": report,
        "term_hit_rate": round(hit / len(report), 3) if report else 1.0,
    }


@dataclass
class TranslationGlossaryInput:
    text: str
    target_lang: str
    source_lang: str = "auto"
    glossary_path: Optional[str] = None
    glossary: Optional[Dict[str, str]] = None
    enforce_terms: bool = True
    preserve_signature: bool = True
    client: Any = None


@dataclass
class TranslationGlossaryOutput:
    result: Any = None
    metadata: Dict[str, Any] = field(default_factory=dict)


def run(input_data: TranslationGlossaryInput) -> TranslationGlossaryOutput:
    """术语表增强版翻译：掩码 -> LLM -> 还原 -> 术语校验。"""
    # First run translation
    translate_input = TranslateInput(
        text=input_data.text,
        target_lang=input_data.target_lang,
        source_lang=input_data.source_lang,
        preserve_signature=input_data.preserve_signature,
        formality="neutral",
        client=input_data.client,
    )
    base_result = _translate_run(translate_input)
    if base_result.result is None:
        return TranslationGlossaryOutput(result=None, metadata=base_result.metadata)

    # Load glossary
    loaded = _load_glossary(input_data.glossary_path, input_data.glossary)

    # Check terms
    checked = _check_terms(
        input_data.text, base_result.result["text"], loaded["terms"], enforce=input_data.enforce_terms
    )

    result = {
        **base_result.result,
        "text": checked["text"],
        "term_report": checked["term_report"],
        "term_hit_rate": checked["term_hit_rate"],
        "glossary_size": len(loaded["terms"]),
        "glossary_source": loaded["source"],
    }
    if "warning" in loaded:
        result["glossary_warning"] = loaded["warning"]

    return TranslationGlossaryOutput(result=result, metadata={})


def to_dict(obj: TranslationGlossaryOutput) -> Dict[str, Any]:
    """Serialize to dict for JSON serialization."""
    if obj.result is None:
        return {"error": obj.metadata.get("error", "unknown error"), **obj.metadata}
    return obj.result


def from_dict(data: Dict[str, Any]) -> TranslationGlossaryOutput:
    """Deserialize from dict."""
    if "error" in data:
        return TranslationGlossaryOutput(result=None, metadata=data)
    return TranslationGlossaryOutput(result=data, metadata={})


def register(router):
    """Register this skill with the router."""
    router.register("translation_glossary", lambda inp: to_dict(run(inp)))
