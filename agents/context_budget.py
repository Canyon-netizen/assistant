"""上下文预算管理：显式分配 + 超预算裁剪（G-007）。

预算（默认 128k 窗口）：
    system 4k / memory 8k / retrieved 60k / history 20k / output 8k / buffer 28k
裁剪优先级：history → retrieved → memory（system/output 永不裁）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class Budget:
    window: int = 131072
    alloc: Dict[str, int] = field(default_factory=lambda: {
        "system": 4096, "memory": 8192, "retrieved": 61440,
        "history": 20480, "output": 8192, "buffer": 28672,
    })

    def check(self) -> None:
        total = sum(self.alloc.values())
        if total > self.window:
            raise ValueError("预算超窗: %d > %d" % (total, self.window))


def count_tokens(text: str) -> int:
    """粗估 token：中文 ~1.5 字/token，英文 ~3.5 字符/token，宁可高估。"""
    cjk = sum(1 for c in text if "一" <= c <= "鿿")
    other = len(text) - cjk
    return int(cjk / 1.5 + other / 3.5) + 8


def fit_history(history: List[Dict[str, Any]], budget_tokens: int) -> List[Dict[str, Any]]:
    """从新往旧填，超出丢弃最旧的。"""
    kept: List[Dict[str, Any]] = []
    used = 0
    for msg in reversed(history):
        t = count_tokens(str(msg.get("content", "")))
        if used + t > budget_tokens:
            break
        kept.append(msg)
        used += t
    return list(reversed(kept))


def fit_retrieved(chunks: List[Dict[str, Any]], budget_tokens: int) -> List[Dict[str, Any]]:
    """按相关度（列表顺序）截断；单块超长硬截。"""
    kept: List[Dict[str, Any]] = []
    used = 0
    for c in chunks:
        text = c.get("text", "")
        t = count_tokens(text)
        if used + t > budget_tokens:
            remain = budget_tokens - used
            if remain > 500:
                cut = int(remain * 3.5)
                kept.append({**c, "text": text[:cut] + "\n[已截断]"})
            break
        kept.append(c)
        used += t
    return kept


def assemble(system: str, memory: str, retrieved: List[Dict[str, Any]],
             history: List[Dict[str, Any]], user_msg: str,
             budget: Optional[Budget] = None) -> List[Dict[str, str]]:
    """组装最终 messages（含超预算自愈）。"""
    b = budget or Budget()
    b.check()

    mem_budget = b.alloc["memory"]
    if count_tokens(memory) > mem_budget:
        memory = memory[: int(mem_budget * 3.5)] + "\n[记忆已截断]"

    msgs: List[Dict[str, str]] = []
    sys_content = system if not memory else system + "\n\n[长期记忆]\n" + memory
    msgs.append({"role": "system", "content": sys_content})

    msgs += fit_history(history, b.alloc["history"])

    fitted = fit_retrieved(retrieved, b.alloc["retrieved"])
    if fitted:
        ctx = "\n\n".join(c["text"] for c in fitted)
        msgs.append({"role": "system", "content": "[相关论文片段]\n" + ctx})

    msgs.append({"role": "user", "content": user_msg})
    return msgs


def stats(messages: List[Dict[str, str]]) -> Dict[str, int]:
    """组装后审计：各段实际占用。"""
    used = {"system": 0, "history": 0, "retrieved": 0, "user": 0}
    for m in messages:
        t = count_tokens(m["content"])
        role = m["role"]
        if role == "system":
            key = "retrieved" if m["content"].startswith("[相关论文片段]") else "system"
            used[key] += t
        elif role == "user":
            used["user"] += t
        else:
            used["history"] += t
    used["total"] = sum(used.values())
    return used
