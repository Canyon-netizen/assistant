"""工作流生成 agent 的输入、输出与实际模型边界。意见不能代替实验验收。"""
from __future__ import annotations

import math

from agents import FeedbackAgent, Proposal
from agents.designer import generate_proposals, validate_proposals as _proposals, ValidatedModelClient as _ModelClient

_PERSONAS = {"novice": "初学者", "expert": "领域研究者", "reviewer": "审稿人"}
_NOTE = "当前配置的同一个模型生成方案和多视角意见；分数及置信度是模型自述，未核对全文、实验或独立专家意见。方案尚未选择、批准或执行。"


def _review(value):
    if not isinstance(value, dict) or set(value) != {"score", "confidence", "rationale"}:
        raise ValueError("反馈须有 score、confidence、rationale，不能将缺评分补为 0")
    for key, maximum in (("score", 10), ("confidence", 1)):
        n = value[key]
        if isinstance(n, bool) or not isinstance(n, (int, float)) or not math.isfinite(n) or not 0 <= n <= maximum:
            raise ValueError(f"反馈 {key} 须为 0 至 {maximum} 的有限数值")
    if not isinstance(value["rationale"], str) or not 1 <= len(value["rationale"].strip()) <= 12000:
        raise ValueError("反馈 rationale 须为非空且不超过 12000 字符的理由")
    return value


def run_model_agent(name, task, llm, params=None, ctx=None):
    """显式的节点参数绑定；不从搜索结果或未声明的依赖猜测方案。"""
    if name not in ("designer", "feedback"):
        raise ValueError("未知生成 agent")
    if not isinstance(task, str) or not 1 <= len(task.strip()) <= 12000 or "«未解析:" in task:
        raise ValueError("生成 agent 任务须为 1 至 12000 字符完整文本，不能包含未解析输入")
    if llm is None or getattr(llm, 'degraded', False):
        reason = getattr(llm, '_reason', '模型未配置或不可用')
        raise RuntimeError(f"生成 agent 需要可用模型（{reason}）；请配置本地或云端模型后重试")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise ValueError("生成 agent params 须为对象")
    allowed = {"n"} if name == "designer" else {"proposals", "personas"}
    if set(params) - allowed:
        raise ValueError("生成 agent 包含未知参数，不能覆盖执行上下文")
    if name == "designer":
        n = params.get("n", 2)
        if type(n) is not int or not 1 <= n <= 4:
            raise ValueError("设计方案数 n 须为 1 至 4 的整数")
        return generate_proposals(task, llm, n, max_count=4, note=_NOTE)

    proposals = _proposals(params.get("proposals", (ctx or {}).get("proposals")))
    personas = params.get("personas", ["novice", "expert", "reviewer"])
    if (not isinstance(personas, list) or not 1 <= len(personas) <= 3
            or any(not isinstance(p, str) or p not in _PERSONAS for p in personas)
            or len(set(personas)) != len(personas)):
        raise ValueError("personas 须为 novice、expert、reviewer 中 1 至 3 个不重复视角")
    client = _ModelClient(llm, _review,
        '只输出完整 JSON 对象：{"score":0到10的数字,"confidence":0到1的数字,"rationale":"依据、质疑、缺失证据与改进建议"}；不要额外文字。高分不能批准或执行方案。', task, _NOTE)
    rows = []
    # 复用已有 FeedbackAgent；完整解析才产生分数，不将失败补为零后参与平均。
    for p in proposals:
        for persona in personas:
            try:
                result = FeedbackAgent(client, personas=[persona]).run({"proposals": [Proposal(**p)]})
                f = result["feedback"][0]
                row = dict(proposal_id=p["id"], persona=persona,
                           score=f.score, confidence=f.confidence, rationale=f.rationale)
                _review({k: row[k] for k in ("score", "confidence", "rationale")})
                if {k: row[k] for k in ("score", "confidence", "rationale")} != client.last_value:
                    raise ValueError("反馈解析结果与实际模型 JSON 不一致")
                rows.append(row)
            except Exception as exc:
                raise RuntimeError(f"反馈未完成（已解析 {len(rows)}/{len(proposals)*len(personas)} 条）；"
                                   f"{p['id']}/{persona} 失败：{exc}") from exc
    aggregated = {p["id"]: {"avg_score": sum(r["score"] for r in rows if r["proposal_id"] == p["id"])/len(personas),
        "reviews": len(personas)} for p in proposals}
    markdown = "# 科研方案多视角意见\n\n" + _NOTE + "\n\n"
    for p in proposals:
        markdown += f"## {p['id']} · {p['title']}\n\n{p['content']}\n\n"
        for row in (r for r in rows if r["proposal_id"] == p["id"]):
            markdown += f"### {_PERSONAS[row['persona']]}视角\n\n模型评分：{row['score']}/10；模型自述置信度：{row['confidence']}\n\n{row['rationale']}\n\n"
        markdown += f"模型意见均分：{aggregated[p['id']]['avg_score']:.2f}/10（非实验指标）\n\n"
    return {"feedback": rows, "aggregated": aggregated,
            "coverage": {"expected": len(rows), "completed": len(rows), "personas": personas},
            "generation": {"source": "configured_model", "model_calls_attempted": client.calls},
            "note": _NOTE, "markdown": markdown}
