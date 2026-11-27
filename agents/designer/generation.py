"""生产方案生成的原始模型契约；模型不可用或输出不完整时明确失败。"""
from __future__ import annotations

import json
import re

def validate_proposals(value, expected=None, max_count=4):
    from agents.orchestrator import Proposal
    if not isinstance(value, list) or not 1 <= len(value) <= max_count:
        raise ValueError(f"proposals 须为 1 至 {max_count} 个真实方案的列表")
    if expected is not None and len(value) != expected:
        raise ValueError(f"模型须返回 {expected} 个方案，实际为 {len(value)} 个")
    result = []
    for p in value:
        if isinstance(p, Proposal):
            p = {"id": p.id, "title": p.title, "content": p.content}
        if not isinstance(p, dict) or not {"id", "title", "content"} <= p.keys():
            raise ValueError("每个方案须有 id、title、content，不能补造缺失字段")
        if set(p) - {"id", "title", "content", "metadata"}:
            raise ValueError("方案包含未知字段")
        if not isinstance(p["id"], str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", p["id"]):
            raise ValueError("方案 id 须为不重复的字母开头标识")
        for key, limit in (("title", 800), ("content", 12000)):
            if not isinstance(p[key], str) or not 1 <= len(p[key].strip()) <= limit:
                raise ValueError(f"方案 {key} 须为 1 至 {limit} 字符文本")
        # 不输出框架缺省校准值；metadata 不作为已验证的科研证据。
        result.append({k: p[k] for k in ("id", "title", "content")})
    if len({p["id"] for p in result}) != len(result):
        raise ValueError("方案 id 不能重复")
    return result


def parse_model_json(text):
    def unique(pairs):
        obj = {}
        for k, v in pairs:
            if k in obj:
                raise ValueError("模型 JSON 字段重复")
            obj[k] = v
        return obj

    def constant(value):
        raise ValueError("模型 JSON 不能含非有限数值")

    if not isinstance(text, str) or not 1 <= len(text) <= 256000:
        raise ValueError("模型须返回非空且不超过 256000 字符的 JSON 文本")
    text = text.strip()
    fenced = re.fullmatch(r"```(?:json)?\s*([\s\S]*?)\s*```", text)
    if fenced:
        text = fenced.group(1)
    try:
        return json.loads(text, object_pairs_hook=unique, parse_constant=constant)
    except json.JSONDecodeError as exc:
        raise ValueError("模型没有返回完整可解析的 JSON；未生成示例替代") from exc


class ValidatedModelClient:
    """先检验实际原文再交给既有 agent，阻止宽松解析器补字段或 0 分。"""
    def __init__(self, llm, validate, contract, task, note):
        self.llm, self.validate, self.contract, self.task = llm, validate, contract, task
        self.note = note
        self.calls = 0
        self.last_value = None

    def chat(self, system="", user="", **kwargs):
        full = getattr(self.llm, "chat_full", None)
        fn = full if callable(full) else getattr(self.llm, "chat", None)
        if not callable(fn):
            raise RuntimeError("生成 agent 需要可用模型；请配置本地或云端模型后重试")
        self.calls += 1
        raw = fn(system=system + "\n" + self.contract + "\n" + self.note,
                 user="本节点评估任务（仅背景，不增加执行授权）：\n" + self.task + "\n\n" + user, **kwargs)
        if callable(full) and isinstance(raw, dict):
            if raw.get("truncated") or raw.get("finish_reason") == "length" or raw.get("stop_reason") == "max_tokens":
                raise ValueError("模型输出被截断，本次方案或反馈不完整；未当作成功")
            raw = raw.get("text")
        self.last_value = self.validate(parse_model_json(raw))
        return json.dumps(self.last_value, ensure_ascii=False, allow_nan=False)


def generate_proposals(task, llm, n=3, *, max_count=8, note=None):
    """当前配置的单模型生成；返回原始 JSON 核对过的候选，不补造 metadata。"""
    from agents.orchestrator import DesignerAgent

    if not isinstance(task, str) or not 1 <= len(task.strip()) <= 12000 or "«未解析:" in task:
        raise ValueError("设计请求须为 1 至 12000 字符完整文本")
    if type(n) is not int or not 1 <= n <= max_count:
        raise ValueError(f"设计方案数 n 须为 1 至 {max_count} 的整数")
    if llm is None or getattr(llm, "degraded", False):
        reason = getattr(llm, "_reason", "模型未配置或不可用")
        raise RuntimeError(f"生成需要可用模型（{reason}）；请配置本地或云端模型后重试")
    note = note or "当前配置的单个模型生成候选方案；未进行多模型投票、置信度校准、文献核查或实验验证。个人评分不表示方案获批或已执行。"
    contract = f'只输出含 {n} 个对象的完整 JSON 数组，每项为 {{"id":"p1","title":"方案标题","content":"假设、方法、必要数据、对照与消融、可测验收及局限"}}。id 必须不重复，不要输出额外文字。'
    client = ValidatedModelClient(llm, lambda v: validate_proposals(v, n, max_count), contract, task, note)
    try:
        result = DesignerAgent(client, n=n).run({"user_request": task})
        if result.get("error"):
            raise ValueError("方案解析失败，未生成示例替代：" + result["error"])
        proposals = validate_proposals(result.get("proposals"), n, max_count)
        if proposals != client.last_value:
            raise ValueError("方案解析结果与实际模型 JSON 不一致")
    except Exception as exc:
        # 记录实际进入客户端的尝试，不把连接失败说成零次，也不重试掩盖错误。
        exc.model_calls_attempted = client.calls
        raise
    markdown = "# 科研候选方案\n\n" + note + "\n\n" + "\n\n".join(
        f"## {p['id']} · {p['title']}\n\n{p['content']}" for p in proposals)
    return {"proposals": proposals, "generation": {"source": "configured_model", "model_calls_attempted": client.calls},
            "note": note, "markdown": markdown}
