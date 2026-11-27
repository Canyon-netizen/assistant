"""Agent Runner — 工作流引擎的 agent 调用封装。

支持 designer / feedback / gate / fact_checker / reproduction_checker。
指标核对与规则检查无需模型；设计/反馈使用引擎传入的实际模型。
"""
from typing import Any, Dict, List, Optional


# FactChecker 能做的全部检查。用于算出「没跑过」的那部分。
# 不能写成“所有检查”——代码里真正会跑的就这几项，
# 多写一项都是说假话，会让读者默认其余都查过了。
# 这里的原因必须写对：不同项在 fact_checker.check() 里的门不同，
# 统一写成「需要外部参照」是会说假话的
#（citation_graph / hallucination_detection 是模块没接进来，与参照无关）。
_FACT_CHECK_SKIP_REASONS = {
    "numbers": "需要 context 作为数字出处的参照，工作流不会传",
    "metadata_consistency": "需要 context 作为元数据参照，工作流不会传",
    "citation_graph": "C3 citation_graph 模块未接入",
    "hallucination_detection": "C3 hallucination_detector 模块未接入",
}


def run_agent(name: str, task: str, ctx: Optional[Dict[str, Any]] = None,
              *, llm=None, params=None) -> Any:
    """运行指定 agent。

    Args:
        name: agent 名称 (designer / feedback / gate / fact_checker / reproduction_checker)
        task: 任务描述
        ctx: 上下文 dict，可选
        llm: 引擎按当前配置组装的客户端，生成类 agent 必需
        params: 显式绑定的节点参数；不允许覆盖执行上下文

    Returns:
        文本或结构化 agent 结果；结构化结果可包含 markdown 人读产物

    Raises:
        ValueError: 未知 agent 名称
    """
    from agents.gate import Gate, GatePolicy
    from agents.fact_checker import FactChecker

    ctx = dict(ctx or {})
    ctx["user_request"] = task

    if name == "reproduction_checker":
        from agents import ReproductionChecker
        return ReproductionChecker(ctx.get("reference_metrics", "")).check(ctx.get("step_run_repro_result"))

    if name in ("designer", "feedback"):
        from workflows.model_agents import run_model_agent
        return run_model_agent(name, task, llm, params, ctx)

    elif name == "gate":
        # ⚠ 两条 2026-10-01 实测出来的毛病，都记在这儿，别照抄旧写法。
        #
        # ① **没有 candidates 时不许编一个**。旧代码是
        #      `candidates = [{"id": "p1", "title": "方案1", "score": 8.5}]`
        #    也就是说：模板里写 `agent: gate` 却没喂 candidates 时，
        #    门是对着**凭空造出来的**方案判的，然后返回
        #    「promote: 0, candidate: 1, reject: 0」—— 一句关于虚构对象的裁决。
        #    本仓库「降级优先」的原则是降级到**如实说明**，不是降级到假数据。
        #    拿不到候选项就说拿不到。
        candidates = ctx.get("candidates") or []
        if not candidates:
            raise ValueError(
                "gate 需要 ctx 里的 candidates（要评估的方案列表，"
                "每项至少含 score）—— 没有真实候选项就不该给裁决，"
                "旧实现会自己编一个 {'score': 8.5} 然后拿它当评审依据")
        # ② 候选必须**真的各自带一个数字分数**。
        #    Gate.decide_one 写的是 `float(candidate.get("score", 0))`：
        #    缺 score 就默认成 0.0，于是这个候选拿到一句
        #    「score 0.0 < skip_threshold 5.0 → reject」。
        #    那是**关于一个从没被测过的数字**的裁决 —— 把「没评分」说成了「评了 0 分」。
        #    后果不轻：reject 桶里的方案在模板作者眼里是「被否了」，
        #    实际是「压根没有信息可评」，两者的下一步动作完全不同。
        #    这一条是「没有候选项不许编」的直接延伸：没有候选项是凭空造一个，
        #    候选项没分数是拿默认值顶替，性质一样。
        unscored = [
            (c.get("id", "（连 id 都没有）") if isinstance(c, dict) else repr(c))
            for c in candidates
            if not isinstance(c, dict)
            or isinstance(c.get("score"), bool)
            or not isinstance(c.get("score"), (int, float))
        ]
        if unscored:
            raise ValueError(
                "gate 的每个候选都必须自带数字 score，实际有 %d 个没带或不是数字：%s。"
                "（Gate 会把缺失的 score 当 0.0 然后判 reject —— "
                "那是拿一个从没测过的数字当评审依据。）"
                % (len(unscored), "、".join(map(str, unscored))))
        gate = Gate(policy=GatePolicy())
        result = gate.decide(candidates)
        # ③ 返回**结构化**结果而不是一句文本。
        #    旧返回 "promote: 1, candidate: 1, reject: 1" 看着像裁决，
        #    但它只是字符串，下游正则匹配很容易踩空，而且看不出
        #    「reject 到底拦了谁」。逐项列出来才有用。
        #
        # ⚠ 桶必须**从 decisions 重建**，不能直接遍历 buckets 再挑几个键。
        #   Gate 实际有**四个**桶：promote / candidate / skip / reject
        #   （agents/gate.py 的 buckets 字典 + GatePolicy.skip_threshold）。
        #   我第一版只写了 promote/candidate/reject 三个，实测
        #   （4 个候选 9.5/7.5/5.5/1.2 刻意覆盖四桶）结果是
        #   `evaluated: 4` 而 verdict 里只有 3 个 id ——
        #   落在 skip 桶的候选**凭空消失**，读起来像「已经评过了」。
        #   decisions 是 GateResult 里逐个候选的权威记录，按它分桶
        #   才能保证「进多少、出多少」，并且连 Gate 将来新增的桶
        #   也会被 setdefault 自动接住而不是静默丢掉。
        verdict: Dict[str, List[Any]] = {
            "promote": [], "candidate": [], "skip": [], "reject": [],
        }
        for d in result.decisions:
            verdict.setdefault(d.bucket, []).append(d.candidate_id)
        accounted = sum(len(v) for v in verdict.values())
        if accounted != len(candidates):
            # 说明 Gate 漏判或换了桶名，我们的 verdict 没跟上。
            # 宁可响亮炸掉，也不能交一份「声称评了 N 个、只列得出 M 个」
            # 的裁决 —— 那正是本函数自己刚修掉的那个毛病。
            raise ValueError(
                "gate 裁决对不上账：喂进去 %d 个候选，逐桶只列出 %d 个（%s）。"
                "没出现在 verdict 里的候选会被下游当成不存在。"
                % (len(candidates), accounted,
                   {k: len(v) for k, v in verdict.items() if v}))
        # `enforced: False` 是**如实标注**：引擎目前不消费这个裁决，
        # 判出 reject 后续步骤照跑、run 仍可能报 ok ——
        # 这是 agency-orchestrator 那套 eval gate 的核心，
        # 本引擎**尚未实现**（要拦的语义得先定，见 workflows/engine.py
        # 里 on_error 未实现策略那条）。别让下个写模板的人以为它会拦。
        return {
            "verdict": verdict,
            "thresholds": {
                "promote": gate.policy.promote_threshold,
                "candidate": gate.policy.candidate_threshold,
                "skip": gate.policy.skip_threshold,
            },
            "evaluated": len(candidates),
            "enforced": False,
            "note": ("本裁决**尚未生效**：引擎不消费它，判出 reject "
                     "后续步骤照跑。要真正拦，需要先定 on_error 语义。"),
        }

    elif name == "fact_checker":
        # 检查文本中的引用。任务描述里已内嵌上游产出，
        # 所以 text 取到的是报告正文（含 task 前奏）。
        text = ctx.get("text", task)
        checker = FactChecker()
        # 注意：工作流不会传 context（没有「数字出处」的外部参照），
        # 而 check_numbers / check_meta 都以 context 为前提（fact_checker.py:139/142）。
        # 所以它们**从来没跑过**。
        result = checker.check(text)
        issues = list(result.issues or [])
        ran = [str(c) for c in (result.checks_run or [])]
        # 清单里的能力集合。没跑的必须点名，
        # 不能只报跑了的——只报跑了的等于宣称全部通过。
        skipped = [k for k in _FACT_CHECK_SKIP_REASONS if k not in ran]
        if issues:
            head = (f"found {len(issues)} issues: "
                    + "; ".join(i.message for i in issues[:3]))
        else:
            head = "未发现问题"
        scope = "已核查 %d 项规则（%s）" % (
            len(ran), "、".join(ran) or "无")
        if skipped:
            scope += "；**未核查**：" + "；".join(
                "%s（%s）" % (k, _FACT_CHECK_SKIP_REASONS[k]) for k in skipped)
        return f"fact check: {head}。{scope}"

    else:
        raise ValueError(f"未知 agent: {name}")
