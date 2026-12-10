"""workflows.compose — 把「一句话」变成一份**可见、可改、可确认**的执行计划。

## 为什么不直接调 route() 就跑

`route()` 已经在自动路由里工作了（Ultra 档），判准、护栏、参数收敛都齐。
但它的问题是**参数对用户不可见**：`decision.params` 明明算好了，SSE 也推了
`workflow_routing` 事件，前端 `renderWorkflowRouting()` 却只画 name/reason/
confidence —— 参数直接消失了。

后果不是「少个功能」，而是**不可控**：用户看到系统替他决定了检索 8 篇、
用哪个工作流，却看不到、也改不了。跑完才发现参数不对，代价已经付了。

所以 compose 做的是一层**确认**，不是替代 route()：

    一句话
      ↓ compose.plan()      复用 route() 的判准与参数收敛
    计划（模板 + 每个参数的取值与来源）
      ↓ 用户确认 / 改参数
    run_workflow()

## 三条设计约束

1. **不新造判准。** compose 只包装 route()，不自己问 LLM「该用哪个模板」。
   两套判准并存必然漂移 —— 改了一处另一处不认。

2. **参数来源必须标出来。** 计划里每个参数都要说清是模型填的、用默认值
   兜的、还是从消息里抽的。悄悄用默认值而不说，用户无法判断结果对不对。

3. **低置信度也要出计划，只是标出来。** 直接返回空会让用户什么都看不到、
   也没法手动指定模板。给出计划 + 明确的低置信提示，比什么都不给更有用。
"""
from __future__ import annotations

import re
import secrets
from copy import deepcopy
from dataclasses import dataclass, field
from threading import Lock
from typing import Any, Dict, List, Optional, Tuple

from workflows.auto_route import (
    DEFAULT_MIN_CONFIDENCE,
    RouteDecision,
    build_candidates,
    route,
)

# 参数值的来源标记 —— 必须透出，不能悄悄用默认值
SRC_MODEL = "model"      # 模型从用户消息里抽出来的
SRC_DEFAULT = "default"  # 模型没给，用模板默认值兜的
SRC_MISSING = "missing"  # 模型没给、模板也没默认值（会走代码兜底）


@dataclass
class PlanStep:
    """计划里的一步 —— 这里是「运行步骤」，不是「执行步骤」。

    命名区分很重要：workflow 的 step 是真正跑起来的 skill/prompt，
    而这里是**喂给它之前**的待确认项。混用会让「计划有 3 步」被误读成
    「工作流有 3 步」。
    """

    key: str
    label: str
    value: Any
    source: str = SRC_DEFAULT
    editable: bool = True
    # 模板标了 required 的参数是这次任务的主体（要读哪篇论文）。
    # 它靠默认值兜着 = 系统替用户挑了另一个任务，必须让用户确认。
    required: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "value": self.value,
            "source": self.source,
            "editable": self.editable,
            "required": self.required,
        }


@dataclass
class Plan:
    """一份待确认的执行计划。"""

    template: Optional[str] = None
    description: str = ""
    items: List[PlanStep] = field(default_factory=list)
    confidence: float = 0.0
    reason: str = ""
    fallback: Optional[str] = None
    # 低于这个置信度时计划不该被直接执行，需要用户确认
    needs_confirmation: bool = False
    # 靠模板默认值兜着的 required 参数（= 任务主体没从用户消息里提取到）
    missing_required: List[str] = field(default_factory=list)
    # 模板名是否真实存在（模型可能编一个不存在的）
    template_exists: bool = False
    # 模型编出来的、不存在的模板名。单独存一份是因为 route() 校验时
    # 会把 name 丢成 None，而这个名字正是排查「模型为什么没干活」的线索。
    hallucinated_name: Optional[str] = None

    @property
    def usable(self) -> bool:
        """能不能执行：有模板名 + 模板真实存在。"""
        return bool(self.template) and self.template_exists

    def params(self) -> Dict[str, Any]:
        """计划里的参数取值 —— 供执行时使用。"""
        return {i.key: i.value for i in self.items}

    def to_dict(self) -> Dict[str, Any]:
        return {
            "template": self.template,
            "description": self.description,
            "items": [i.to_dict() for i in self.items],
            "params": self.params(),
            "confidence": round(float(self.confidence), 2),
            "reason": self.reason,
            "fallback": self.fallback,
            "needs_confirmation": self.needs_confirmation,
            "template_exists": self.template_exists,
            "hallucinated_name": self.hallucinated_name,
            "usable": self.usable,
        }

    def render(self) -> str:
        """人读的文本 —— 走 CLI / 日志 / 无头环境时用这个。"""
        if not self.template:
            base = "没有匹配到工作流。%s" % (self.fallback or "")
            if self.hallucinated_name:
                base += "（模型给的名字是 %r，请手动指定）" % self.hallucinated_name
            return base
        lines = ["计划：%s（置信度 %.2f）" % (self.template, self.confidence)]
        if self.description:
            lines.append("  %s" % self.description)
        lines.append("  待确认参数：")
        for i in self.items:
            mark = {"model": "模型填写", "default": "默认值",
                    "missing": "未提供"}[i.source]
            lines.append("    - %-14s = %-28s [%s]"
                         % (i.label, i.value, mark))
        if self.fallback:
            lines.append("  注意：%s" % self.fallback)
        if self.needs_confirmation:
            lines.append("  ⚠ 置信度偏低，建议确认后再执行")
        return "\n".join(lines)


def _template_index(templates: List[Any]) -> Dict[str, Any]:
    return {getattr(t, "name", ""): t for t in templates or []}


def _param_label(key: str, meta: Dict[str, Any]) -> str:
    """给人看的参数名。优先用 description 里的中文名，否则退回 key。"""
    desc = (meta or {}).get("description") or ""
    if desc:
        # description 常写成"检索主题（中文）"这种，取括号前的主干
        head = re.split(r"[（(]", desc, 1)[0].strip()
        if head and len(head) <= 12:
            return head
    return key


def _value_in_message(value: Any, message: Optional[str]) -> Optional[bool]:
    """这个值在用户原话里出现过吗？None = 无法判断（没传 message）。

    为什么必须有这个判断：光看「值等不等于模板默认值」分不出两种情况 ——
      用户真的说了「精读 1706.03762」，而模板默认值恰好也是 1706.03762；
      用户只说「精读一下这篇」，模型自己编了个默认值出来。
    两种情况下 params 里都是 `arxiv_id: "1706.03762"`，**值一模一样**。
    而这两种情况的处置完全相反：前者该直接跑，后者必须拦下来问。

    唯一能分开它们的事实是：这个值在不在用户说的话里。
    """
    if not message or not isinstance(value, str):
        return None
    v = value.strip().lower()
    if not v:
        return None
    return v in message.lower()


def build_plan(decision: RouteDecision, templates: List[Any],
               *, low_confidence: float = DEFAULT_MIN_CONFIDENCE,
               message: Optional[str] = None,
               ) -> Plan:
    """把 route() 的结果渲染成一份**带来源标注**���计划。

    参数来源是这个函数存在的核心理由：默认值和模型抽取的值在结果里
    长得一模一样，用户没法区分，也就无法判断这份结果该不该信。

    message: 用户原话。传了就用「值有没有出现在原话里」来判定 required
    参数是不是真的从用户消息里提取到了（见 _value_in_message）。
    不传就退回「值等不等于默认值」的弱判断 —— 那会把「用户恰好要读
    默认值那篇论文」误判成「模型编的」，宁可多问一句。
    """
    idx = _template_index(templates)
    plan = Plan(
        confidence=decision.confidence,
        reason=decision.reason,
        fallback=decision.fallback,
    )

    # 置信度不足但模型**选对了模板**时，route() 把 name 置空、只留下
    # tentative_*。这里据此照样出计划 —— 上游据此挂起等用户确认。
    #
    # 不这么做的话「低置信度挂起」永远是死代码：route() 的阈值先一步
    # 把决策变成「不编排」，build_plan 拿到的 name 恒为 None，
    # needs_confirmation 恒为 False。实测过 confidence=0.3 也是 False。
    if not decision.name and decision.tentative_name:
        tpl0 = idx.get(decision.tentative_name)
        if tpl0 is not None:
            decision = RouteDecision(
                use_workflow=False,          # 判准不放行
                name=decision.tentative_name,
                params=dict(decision.tentative_params or {}),
                confidence=decision.confidence,
                reason=decision.reason,
                fallback=decision.fallback,
            )
            plan.fallback = (plan.fallback
                             or "置信度不足，计划待你确认")
            plan.needs_confirmation = True
        else:
            plan.hallucinated_name = decision.tentative_name

    if not decision.name:
        # name 为空有两种情况，处理方式不同：
        #   a) 模型压根没给名字 -> 就是没匹配上
        #   b) 模型给了但校验失败 -> name 被置空，幻觉名在
        #      decision.hallucinated_name 里。**这个必须显示出来**，
        #      否则「模型幻觉」和「没匹配上」在界面上完全一样。
        if decision.hallucinated_name:
            plan.hallucinated_name = decision.hallucinated_name
            plan.fallback = ("模型指定的模板 %r 不存在，可从候选里手动选一个"
                             % decision.hallucinated_name)
        return plan

    plan.template = decision.name
    tpl = idx.get(decision.name)
    plan.template_exists = tpl is not None
    if tpl is not None:
        plan.description = getattr(tpl, "description", "") or ""

    if not plan.template_exists:
        # 模型编了一个不存在的模板名。**必须把编出来的名字显示出来**。
        #
        # route() 在校验时就把 name 丢成了 None，所以决策里已经没有它了；
        # 只能从 fallback 文本里捞回来。丢掉的话用户只看到「未走编排」，
        # 完全不知道模型曾经想干什么 —— 于是「模型幻觉了」和「没匹配上」
        # 在界面上长得一模一样，排查时无从下手。
        plan.template = None
        plan.hallucinated_name = (decision.hallucinated_name or decision.name)
        plan.fallback = ("模型指定的模板 %r 不存在，可从候选里手动选一个"
                         % plan.hallucinated_name)
        return plan

    cands = build_candidates([tpl])
    declared = (cands[0].get("params") or {}) if cands else {}

    for key, meta in declared.items():
        has_default = meta.get("default") is not None
        if key in decision.params:
            value = decision.params[key]
            source = SRC_MODEL if not has_default or value != meta.get("default") \
                else SRC_DEFAULT
        elif has_default:
            value = meta.get("default")
            source = SRC_DEFAULT
        else:
            value = None
            source = SRC_MISSING
        plan.items.append(PlanStep(
            key=key, label=_param_label(key, meta), value=value, source=source,
            required=bool(meta.get("required", False))))

    # 置信度低但模板真实存在时，出计划 + 明确提示，而不是什么都不给。
    # 注意用 or：tentative 分支已经置 True 时不能被这里改回 False。
    plan.needs_confirmation = plan.needs_confirmation or \
        (decision.confidence < low_confidence)

    # ── required 参数兜底：模型没给的主体参数，必须问用户 ──
    #
    # 2026-10-01 实测（tests/workflows/test_route_paper_reading.py 抓到的）：
    # 用户说「帮我精读一下这篇」但没给 arXiv ID 时，模型照样返回
    # arxiv_id=1706.03762（模板默认值 = Attention Is All You Need），
    # 置信度 0.92 → needs_confirmation=False → 直接跑完整条精读，
    # 界面显示「已编排工作流 · paper_deep_read · 置信度 0.92」+ 绿成功。
    #
    # 用户拿到的是**一篇他根本没提的论文**的四维拆解，且没有任何提示。
    # 更糟的是它和低置信度是反的：0.92 不问就跑，0.35 反而挂起问用户 ——
    # 挂起机制恰好在最该拦的场景失效。
    #
    # 所以判据不能只有置信度。模板标了 required 的参数是任务主体，
    # 它靠默认值兜着 = 我们替用户挑了另一个任务。
    #
    # 这条是**结构兜底**，不指望模型听话：ROUTER_SYSTEM 里已经要求
    # 模型缺 required 参数时置 use_workflow=false，但那是提示词，
    # 不是保证。模型抽风时这一条照样拦得住。
    missing_required = []
    for st in plan.items:
        if not st.required:
            continue
        if st.source not in (SRC_DEFAULT, SRC_MISSING):
            continue        # 模型明确给了值，且不是默认值兜的
        # 值和默认值一样时，光看 source 分不出「用户真说了这一篇」和
        # 「模型编了个默认值」。有 message 就能分清 —— 用原话判一次。
        if _value_in_message(st.value, message):
            continue
        missing_required.append(st.key)
    if missing_required:
        plan.needs_confirmation = True
        plan.missing_required = list(missing_required)
        _why = ("%s 没有从你的话里提取到，当前用的是模板默认值，"
                "确认后才会执行" % "、".join(missing_required))
        # 别用 `plan.fallback or ""` 然后拼个「；」开头 —— fallback 为 None 时
        # 拼出来的是「；arxiv_id 没有…」，界面上一句话凭空多个分号。
        plan.fallback = ("%s；%s" % (plan.fallback, _why)) if plan.fallback else _why
    return plan


def plan(message: str, templates: List[Any], llm: Any = None, *,
         min_confidence: float = DEFAULT_MIN_CONFIDENCE) -> Plan:
    """一句话 → 计划。**不执行**，只出待确认的方案。

    刻意不提供「一步到位直接跑」的封装：那会把刚做出来的可见性又关掉。
    要跑就显式两步 —— plan() 给人看，run_workflow() 负责跑。
    """
    decision = route(message, templates, llm,
                     min_confidence=min_confidence)
    return build_plan(decision, templates, low_confidence=min_confidence,
                      message=message)


def apply_overrides(plan_obj: Plan, overrides: Dict[str, Any]) -> Plan:
    """把用户改过的参数合并进计划，返回新计划（不改原对象）。

    只接受计划里**已声明**的 key：模型或前端塞进来的陌生键必须丢掉，
    否则 `${params.typo}` 这种拼错会一路传到 skill 才炸。
    """
    known = {i.key for i in plan_obj.items}
    merged = []
    for item in plan_obj.items:
        if item.key in overrides and overrides[item.key] is not None:
            merged.append(PlanStep(
                key=item.key, label=item.label, value=overrides[item.key],
                # 用户手动改的值来源标成 user，和模型填的区分开
                source="user", editable=item.editable))
        else:
            merged.append(item)
    new = Plan(
        template=plan_obj.template, description=plan_obj.description,
        items=merged, confidence=plan_obj.confidence, reason=plan_obj.reason,
        fallback=plan_obj.fallback, needs_confirmation=plan_obj.needs_confirmation,
        template_exists=plan_obj.template_exists)
    return new


__all__ = [
    "Plan", "PlanStep", "plan", "build_plan", "apply_overrides",
    "SRC_MODEL", "SRC_DEFAULT", "SRC_MISSING",
]


# ────────── 待确认计划的挂起 / 确认 ──────────
#
# 为什么需要这一层：此前 route() 判准一过就**立即执行**，中间没有任何
# 环节。payload 里的 needs_confirmation 只是句提示文字，改了它不改变
# 任何行为 —— 提示归提示，动作照做。那是典型的「说了等于没说」。
#
# 语义（刻意保守）：
#   * 置信度够（不需要确认）→ 不走这里，直接跑，行为与从前一致
#   * 置信度低 / 显式要确认 → 挂起，等用户点确认
#   * **超时不确认 = 不跑**。宁可没跑，也不能在用户没看见参数的情况下
#     花掉一次检索 + 一次长总结。漏判代价小，误跑代价大（慢、贵、还可能
#     跑偏方向）。

#: 挂起计划的存活时间。过了就当过期 —— 留着会让「三小时前那条消息」
#: 还能被确认执行，那是幽灵状态。
PLAN_TTL_SECONDS = 600

#: 最多同时挂起多少个。防止内存无界增长（每条消息都可能挂一个）。
PLAN_MAX = 32

_pending: "Dict[str, Dict[str, Any]]" = {}
_pending_lock = Lock()


class PlanRunConflict(ValueError):
    """提供的运行 ID 与挂起时绑定的 ID 不一致。"""


def _now() -> float:
    import time
    return time.time()


def hold_plan(plan_obj: Plan, *, run_id: Optional[str] = None,
              max_age: int = PLAN_TTL_SECONDS) -> str:
    """保存待确认参数，并保留会话已经公布的运行 ID。"""
    entry = {
        "at": _now(),
        "template": plan_obj.template,
        "params": deepcopy(plan_obj.params()),
        "items": deepcopy([i.to_dict() for i in plan_obj.items]),
        "template_exists": plan_obj.template_exists,
    }
    if run_id is not None:
        from workflows.history import validate_run_id
        entry["run_id"] = validate_run_id(run_id)
    pid = secrets.token_hex(16)
    with _pending_lock:
        _evict_expired(max_age=max_age)
        if len(_pending) >= PLAN_MAX:
            oldest = min(_pending, key=lambda key: _pending[key]["at"])
            del _pending[oldest]
        _pending[pid] = entry
    return pid


def _evict_expired(max_age: int = PLAN_TTL_SECONDS) -> int:
    now = _now()
    dead = [pid for pid, v in _pending.items() if now - v["at"] > max_age]
    for pid in dead:
        _pending.pop(pid, None)
    return len(dead)


def _live_plan(plan_id: str, max_age: int) -> Optional[Dict[str, Any]]:
    """在持有 _pending_lock 时读取计划并清除已过期的记录。"""
    plan = _pending.get(plan_id)
    if plan is not None and _now() - plan["at"] > max_age:
        del _pending[plan_id]
        return None
    return plan


def peek_plan(plan_id: str, max_age: int = PLAN_TTL_SECONDS
              ) -> Optional[Dict[str, Any]]:
    """返回仍有效的计划快照。"""
    with _pending_lock:
        return deepcopy(_live_plan(plan_id, max_age))


def confirm_plan(plan_id: str, overrides: Optional[Dict[str, Any]] = None,
                 max_age: int = PLAN_TTL_SECONDS, *, run_id: Optional[str] = None
                 ) -> Optional[Dict[str, Any]]:
    """确认执行：取出计划、合并用户改动、消费掉这条计划。

    返回 ``{"template": str, "params": dict}`` 或 None（不存在/已过期）。

    **消费即删除**：同一条消息不该能被确认两次 —— 重复执行一次检索 +
    一次长总结是真的花钱，而「点两下按钮」是极常见的误操作。
    """
    with _pending_lock:
        v = _live_plan(plan_id, max_age)
        if v is None:
            return None
        bound_run_id = v.get("run_id")
        if bound_run_id is not None and run_id is not None and run_id != bound_run_id:
            raise PlanRunConflict("run_id 与待确认计划不一致")
        del _pending[plan_id]
    params = dict(v["params"])
    if overrides:
        known = {i["key"] for i in v["items"]}
        for k, val in (overrides or {}).items():
            # 陌生键直接丢：模型/前端塞进来的多余键会一路传到 skill 才炸
            if k in known and val is not None and val != "":
                params[k] = val
    confirmed = {"template": v["template"], "params": params}
    if bound_run_id is not None:
        confirmed["run_id"] = bound_run_id
    return confirmed


def pending_count() -> int:
    with _pending_lock:
        _evict_expired()
        return len(_pending)


def clear_pending() -> None:
    """测试与手动清空用。"""
    with _pending_lock:
        _pending.clear()
