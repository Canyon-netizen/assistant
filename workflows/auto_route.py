"""workflows.auto_route — 判断一条用户消息该不该走工作流编排、跑哪一个。

## 为什么单独一个模块

「Ultra 档 = 推理 + 工作流编排」里，"该不该编排"这一步必须**可解释、可失败、
可退回**。把判断逻辑散进 chat.py 的流式循环里，会出现最难排查的一类问题：
某一轮对话莫名其妙走了检索+总结，用户不知道为什么，也关不掉。

所以这里把三件事分开：
  1. 挑候选：哪些模板值得考虑（按描述/标签粗筛，不调 LLM）
  2. 判���定：调一次**便宜**的 LLM 要 JSON 决策
  3. 兜底：任何一步出问题都返回"不编排"，退回普通对话

## 三条护栏（都是踩过坑之后加的，不是预防性设计）

1. **判不准就不编排。** 只有 confidence 达到阈值才走流程。宁可漏判，
   也不能把"你好"变成"检索 5 篇论文 + 总结"。漏判的代价是少用了一个功能；
   误判的代价是变慢、变贵、结果还不相关。

2. **编排失败不牵连对话。** 路由判断、模板执行任一环节抛异常，都退回
   普通对话链路。用户永远能正常提问，只是这次没享受编排。

3. **决策必须可见。** 返回的 reason 会随 SSE 推给前端渲染，
   不做黑盒。用户在界面上能看到"为什么这次走了/没走流程"。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

# 判定的置信度阈值。低于它一律不编排。
# 为什么卡在 0.6：0.5 是"模型自己说有多确定"，没有校准意义；
# 编排一次的成本（一次检索 + 一次长总结）明显高于直接回答，
# 门槛应该偏向"宁可不做"。
DEFAULT_MIN_CONFIDENCE = 0.6

# 这些消息无论模型怎么说都不编排 —— 它们没有"任务"可言。
_TRIVIAL = re.compile(
    r"^\s*(hi|hello|hey|你好|您好|在吗|在么|test|测试|"
    r"谢谢|thanks|thank you|ok|好的|嗯|嗯嗯|"
    r"你怎么样|你是谁|你能做什么)[\s!！。.?？]*$",
    re.IGNORECASE,
)

# 一次编排的粗筛关键词命中不了任何模板时，直接不调 LLM（省 token + 省延迟）
_MIN_SUBSTANTIVE_LEN = 6


@dataclass
class RouteDecision:
    """一次路由判断的结果。"""

    use_workflow: bool = False
    name: Optional[str] = None
    params: Dict[str, Any] = field(default_factory=dict)
    reason: str = ""
    confidence: float = 0.0
    # 为什么不编排/为什么退回普通对话（给界面看，不要藏）
    fallback: Optional[str] = None
    # 模型给出但**不在候选里**的模板名。
    #
    # 为什么要单独留：校验失败时 name 会被置空，于是「模型幻觉了」和
    # 「压根没匹配上」在界面上长得一模一样，排查时无从下手。而这个名字
    # 恰恰是最有价值的线索 —— 它告诉你模型当时想干什么。
    # 之前只把它写进 fallback 文本，调用方要靠正则去刨文本才能拿到。
    hallucinated_name: Optional[str] = None
    # 模型**选对了模板、但置信度不够**时，模板名与参数。
    #
    # 为什么要留：置信度不足本来就把 name 置空，于是上游完全看不到
    # 「模型其实想跑 literature_map，只是拿不准」。而这恰好是
    # 「挂起计划让用户确认」最该用的场景 —— 与其直接丢弃用户的意图，
    # 不如把计划摆出来让用户点确认。
    # 留空 = 模型压根没选（幻觉或明确说不编排），语义完全不同。
    tentative_name: Optional[str] = None
    tentative_params: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "use_workflow": self.use_workflow,
            "name": self.name,
            "params": dict(self.params),
            "reason": self.reason,
            "confidence": round(float(self.confidence), 2),
            "fallback": self.fallback,
            "hallucinated_name": self.hallucinated_name,
            "tentative_name": self.tentative_name,
        }


def _parse_json_object(text: str) -> Optional[Dict[str, Any]]:
    """从模型输出里抠出 JSON 对象。

    小模型经常在 JSON 外面套 ```json 或加一句解释，所以不能直接 json.loads。
    抠不出就返回 None —— 调用方会退回普通对话。
    """
    if not text:
        return None
    s = text.strip()
    # 去掉 ```json ... ``` 包裹
    m = re.search(r"```(?:json)?\s*(.+?)\s*```", s, re.DOTALL)
    if m:
        s = m.group(1).strip()
    # 抠第一个 {...}（允许前后有别的字）
    depth = 0
    start = -1
    for i, ch in enumerate(s):
        if ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0 and start >= 0:
                try:
                    obj = json.loads(s[start:i + 1])
                    return obj if isinstance(obj, dict) else None
                except json.JSONDecodeError:
                    return None
    return None


def build_candidates(templates: List[Any]) -> List[Dict[str, Any]]:
    """把模板压成给模型看的精简描述（省 token，也降低模型跑偏空间）。"""
    out = []
    for t in templates or []:
        spec = getattr(t, "spec", None) or {}
        params = {}
        for k, v in (spec.get("params") or {}).items():
            if isinstance(v, dict):
                params[k] = {
                    "default": v.get("default"),
                    "description": v.get("description", ""),
                    # required 必须透传：它同时给模型看（"这个参数没有就别选"）
                    # 和给 compose 的兜底判定看（compose 从这里读 meta）。
                    # 少透传一个键，兜底就永远看不到它 —— 静默失效。
                    "required": bool(v.get("required", False)),
                }
            else:
                params[k] = {"default": v, "description": "", "required": False}
        steps = [
            s.get("type") or ("skill" if "skill" in s
                              else "prompt" if "prompt" in s else "human")
            for s in (spec.get("steps") or [])
        ]
        out.append({
            "name": getattr(t, "name", ""),
            "description": getattr(t, "description", "") or "",
            "tags": list(getattr(t, "tags", []) or []),
            "params": params,
            "step_types": steps,
        })
    return out


ROUTER_SYSTEM = """你是科研助手的工作流路由器。只判断"这条消息该不该走现成的工作流编排"。

规则：
- 只有当消息明确对应某个工作流的用途时才选它。宁可回答"不编排"。
- 闲聊、问候、简单概念解释、写代码、改代码、单步计算 → 不编排。
- 置信度要诚实：拿不准就给低分，不要为了"有用"而虚高。
- **标记 required 的参数是这次任务的主体**（要读哪篇论文、要扫哪个方向）。
  用户消息里找不到它时，**不要用默认值**，把 use_workflow 置 false，
  并在 reason 里写清楚缺什么 —— 拿默认值顶替等于替用户挑了另一个任务，
  跑完还会显示成功。
- 只输出 JSON，不要任何解释文字。

输出格式：
{"use_workflow": true/false, "name": "模板名或null", "params": {}, "confidence": 0.0-1.0, "reason": "一句话"}"""


def _call_llm(llm: Any, system: str, user: str) -> str:
    """尽最大努力调一次 LLM，三种常见签名依次尝试。

    ⚠ 之前这里写的是 `except TypeError: llm.chat(user)` —— 把提示词当成了
    **system** 位置参数传过去（chat(system, user) 的第一个位置是 system）。
    结果是第二次调用同样 TypeError，最后整个路由判断抛异常退回，
    一次都没成功过。修法：按签名逐级降级，且**始终用关键字传参**。
    """
    for attempt in (
        lambda: llm.chat(system=system, user=user),
        lambda: llm.chat(user=user),
        lambda: llm.chat(system, user),    # 只认位置参数的客户端
        lambda: llm.chat(user),            # 单参签名的客户端
    ):
        try:
            return attempt()
        except TypeError:
            continue
    raise TypeError("LLM 客户端签名都不匹配")


def route(message: str, templates: List[Any], llm: Any = None, *,
          min_confidence: float = DEFAULT_MIN_CONFIDENCE,
          ) -> RouteDecision:
    """判断这条消息该不该走工作流。

    任何异常都返回"不编排"，绝不向上抛 —— 编排是加分项，不该让它拖垮对话。
    """
    try:
        text = (message or "").strip()
        if not text:
            return RouteDecision(fallback="空消息")

        # 护栏 1：寒暄/过短的消息没有任务可言，不值得为它调一次 LLM
        if _TRIVIAL.match(text) or len(text) < _MIN_SUBSTANTIVE_LEN:
            return RouteDecision(
                fallback="消息过短或属于寒暄，没有可编排的任务")

        cands = build_candidates(templates)
        if not cands:
            return RouteDecision(fallback="没有可用的工作流模板")

        # 没有 LLM 就直接不编排，不猜
        if llm is None or not hasattr(llm, "chat"):
            return RouteDecision(fallback="没有可用的 LLM，无法判断")

        user = (
            f"可选工作流：\n{json.dumps(cands, ensure_ascii=False, indent=2)}\n\n"
            f"用户消息：\n{text}\n\n"
            f"输出 JSON。"
        )
        raw = _call_llm(llm, ROUTER_SYSTEM, user)

        # 护栏 2：抠不出 JSON 就当作"不编排"
        obj = _parse_json_object(raw or "")
        if not obj:
            return RouteDecision(fallback="路由模型输出不是合法 JSON")

        conf = _as_float(obj.get("confidence"), 0.0)
        name = obj.get("name")
        known = {c["name"] for c in cands}

        if not obj.get("use_workflow"):
            return RouteDecision(
                reason=str(obj.get("reason") or "")[:200],
                confidence=conf,
                fallback="模型判断不需要编排")

        # 护栏 3：模型编了一个不存在的模板名，或置信度不够 → 不编排
        if not name or name not in known:
            return RouteDecision(
                reason=str(obj.get("reason") or "")[:200],
                confidence=conf,
                fallback=f"模型指定的模板不在候选里（{name!r}），按不编排处理",
                hallucinated_name=str(name) if name else None)
        if conf < min_confidence:
            # 置信度不够，但**模型选对了模板、参数也填好了**。
            # 保留成 tentative_* 而不是整个丢掉：上游（compose）可以把它
            # 挂起成一份待确认计划，让用户点一下确认。
            # 判准仍是「不编排」—— 这里只是把信息带出去，不改变放行策略。
            return RouteDecision(
                reason=str(obj.get("reason") or "")[:200],
                confidence=conf,
                fallback=f"置信度 {conf:.2f} 低于阈值 {min_confidence:.2f}",
                tentative_name=str(name),
                tentative_params=_sanitize_params(obj.get("params"), cands, name),
            )

        params = _sanitize_params(obj.get("params"), cands, name)
        return RouteDecision(
            use_workflow=True,
            name=name,
            params=params,
            reason=str(obj.get("reason") or "")[:200],
            confidence=conf,
        )

    except Exception as e:
        # 兜底：路由判断本身出错时，绝不能影响正常对话
        return RouteDecision(
            fallback=f"路由判断异常：{type(e).__name__}")


def _as_float(v: Any, default: float = 0.0) -> float:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    # 模型偶尔给 85（百分数）或 "0.85"（字符串），都归一
    if f > 1.0:
        f = f / 100.0 if f <= 100.0 else 1.0
    return max(0.0, min(1.0, f))


def _sanitize_params(raw: Any, cands: List[Dict[str, Any]], name: str) -> Dict[str, Any]:
    """把模型给的参数收敛到模板声明的 schema 里。

    多余的键丢掉（模型很爱自己加），缺的用默认值补上。
    不校验类型：模板里的 max_results 该是 int，模型给 "5" 也能被
    skill 的 Python 签名接住，硬转反而可能弄坏。
    """
    spec = next((c for c in cands if c["name"] == name), {})
    declared = spec.get("params") or {}
    out: Dict[str, Any] = {}
    raw = raw if isinstance(raw, dict) else {}
    for k, meta in declared.items():
        if k in raw and raw[k] is not None:
            out[k] = raw[k]
        elif meta.get("default") is not None:
            out[k] = meta["default"]
    return out


__all__ = ["RouteDecision", "route", "build_candidates",
           "DEFAULT_MIN_CONFIDENCE", "ROUTER_SYSTEM"]
