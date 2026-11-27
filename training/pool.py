"""训练池：反馈信号 → 可训练样本（G-011）。

样本类型：
    sft_positive  好评对话 → SFT 正样本
    sft_negative  差评对话 → 负样本（DPO rejected）
    skill_ok      skill 成功执行
    skill_fix     skill 失败 + 人工修复 → 修复样本（最有价值）

格式（jsonl，对齐 rsi/00-rsi-loop-design.md 的 Training Pool）：
    {"type": ..., "messages": [...], "meta": {...}, "hash": ..., "added_at": ...}

铁律：hash 去重、来源可追溯、整池可导出/删除、与评测集物理隔离。
注意：入池内容含对话，须在用户同意遥测（telemetry.enabled）后才启用。
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

POOL_DIR = Path(os.environ.get(
    "TRAINING_POOL_DIR", os.path.expanduser("~/.assistant/training_pool")))


def _hash(messages: List[Dict[str, Any]]) -> str:
    blob = json.dumps(messages, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def _consent_ok() -> bool:
    """复用遥测同意门：用户没同意就不入池。"""
    try:
        from telemetry.consent import is_consent_given
        return is_consent_given()
    except Exception:
        return False


def add_sample(sample_type: str, messages: List[Dict[str, Any]],
               meta: Optional[Dict[str, Any]] = None,
               require_consent: bool = True) -> bool:
    """入池（去重）。返回是否新增。"""
    if require_consent and not _consent_ok():
        return False
    POOL_DIR.mkdir(parents=True, exist_ok=True)
    h = _hash(messages)
    path = POOL_DIR / ("%s.jsonl" % sample_type)

    if path.exists():
        with open(path, encoding="utf-8") as f:
            for ln in f:
                if ('"hash": "%s"' % h) in ln:
                    return False

    entry = {
        "type": sample_type,
        "messages": messages,
        "meta": meta or {},
        "hash": h,
        "added_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return True


def from_feedback(session_messages: List[Dict[str, Any]], rating: str,
                  reason: str = "") -> bool:
    """从点赞/点踩生成样本。rating: like / dislike。"""
    if len(session_messages) < 2:
        return False
    t = "sft_positive" if rating == "like" else "sft_negative"
    return add_sample(t, session_messages,
                      {"reason": reason, "source": "user_feedback"})


def from_skill_outcome(skill: str, inputs: Dict[str, Any], output: str,
                       ok: bool, fixed_output: Optional[str] = None) -> bool:
    """从 skill 执行结果生成样本。"""
    inp = json.dumps(inputs, ensure_ascii=False)
    if ok:
        return add_sample("skill_ok", [
            {"role": "user", "content": inp},
            {"role": "assistant", "content": output},
        ], {"skill": skill})
    if fixed_output:
        return add_sample("skill_fix", [
            {"role": "user", "content": inp},
            {"role": "assistant", "content": fixed_output},
        ], {"skill": skill, "failed_output": output[:500]})
    return False


def stats() -> Dict[str, int]:
    out: Dict[str, int] = {}
    if not POOL_DIR.exists():
        return out
    for p in POOL_DIR.glob("*.jsonl"):
        with open(p, encoding="utf-8") as f:
            out[p.stem] = sum(1 for ln in f if ln.strip())
    return out


def export_all(dest: str) -> int:
    """整池导出（数据用户所有权）。返回导出文件数。"""
    import shutil
    if not POOL_DIR.exists():
        return 0
    n = 0
    for p in POOL_DIR.glob("*.jsonl"):
        shutil.copy2(p, dest)
        n += 1
    return n
