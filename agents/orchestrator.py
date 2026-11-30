"""Multi-Agent Orchestrator — 串联 4 Agent + 1 Gate + 1 Fact-Checker。

设计（参考 Agent 3 推荐 + dpr 现有架构）：

    User Request
       ↓
    Designer  → 生成 3-8 proposals (需要 LLM)
       ↓
    Feedback  → 3 personas 评分 (需要 LLM)
       ↓
    Gate      → 阈值分桶 promote/candidate/skip/reject (纯规则)
       ↓
    Modifier  → 写 deliverables (需要 LLM, MVP 可跳过)
       ↓
    FactChecker → 验证引用/数字/URL (纯规则)
       ↓
    Output

MVP 不强制每步都跑 LLM —— 如果某个 agent 未注册或 LLM 不可用，自动降级。
这样可以：
1. 不用装 LLM 也能跑通（Gate + FactChecker 都是规则）
2. 装了 LLM 后渐进接入 Designer / Feedback

Usage:
    from agents import Orchestrator, DesignerAgent, FeedbackAgent

    orch = Orchestrator()
    orch.register(DesignerAgent(orch.llm))
    orch.register(FeedbackAgent(orch.llm))

    result = orch.run(user_request="帮我写一份关于 GRPO 的项目规划")
"""
from __future__ import annotations

import asyncio
import json
import logging
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

logger = logging.getLogger(__name__)


def _extract_json_array(text: str) -> Optional[list]:
    """从 LLM 输出里抠出**第一个平衡的 JSON 数组**。找不到返回 None。

    为什么不能用 `text.find("[") … text.rfind("]")`：
      · 模型正文里常有 markdown 的 `[1]` `[注]` 之类，
        `find` 会命中它们而 `rfind` 命中真数组末尾 ⇒ 截出 `[1] … ]` 的垃圾。
      · 输出里根本没有 `[` 时，`find` 返回 -1，
        `text[-1:0]` 在 Python 里是**空串**（不是「最后到第 0 个」），
        静默变成 `json.loads("")` 必抛 —— 而调用方只会看到一句
        「Expecting value: line 1 column 1」，完全不知道发生了什么。

    ⇒ 这里做**逐字符扫描 + 字符串态跟踪**：
      在字符串内部的 `[`/`]` 不算数，嵌套数组/对象用深度计数。
      同时支持 ```json … ``` 围栏（先剥围栏再扫）。

    ⚠ 只认数组（prompt 要求的就是数组）。真要支持对象得另写一支，
      届时**两条都要有判据** —— 别只测其中一条。
    """
    t = (text or "").strip()

    # ⚠⚠⚠ **刻意没有「先剥 ```json 围栏」这一步**（我第一版写了）。
    #
    # 变异台把它关掉后，形态 B（```json … ```）**仍然解析正确** ——
    # 因为下面的扫描器是在**整段文本**上找平衡数组，
    # 而 ```json 后面的 `[{...}]` 本身就是平衡的，围栏那三个反引号
    # 只是普通字符，压根不影响扫描。
    #
    # ⇒ 那一步是**冗余的**，而且它带着一个真实风险：
    #   `re.search` 找的是**第一个** ``` 块，若模型先写了一个
    #   ```python 的思考代码块、第二个才是 JSON，
    #   剥围栏反而会把 JSON 那一块丢掉，只留下 python 那块。
    # ⇒ 删掉它，让代码只包含**有判据支撑、且实测必要**的逻辑。
    #   （判据 `test_七种真实形态[B ```json 围栏]` 仍在，
    #   它验的是「围栏形态能解析」这个**结果**，不是「专门写了剥离步骤」。）

    # ① 扫描第一个**含 dict 的**平衡数组
    start = -1
    depth = 0
    in_str = False
    esc = False
    for i, ch in enumerate(t):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "[":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "]":
            if depth > 0:
                depth -= 1
                if depth == 0 and start >= 0:
                    try:
                        got = json.loads(t[start:i + 1])
                    except Exception as e:
                        # ⚠ 不是合法 JSON（例如正文里的 `[1, 2, 3]` 反引号引用）
                        #   ⇒ **继续往后找**，不要就此收工 ——
                        #   后面常常才是真数组。
                        logger.debug("这段不是合法 JSON，继续往后找：%s", e)
                        start = -1
                        continue
                    if isinstance(got, list) and got and any(isinstance(x, dict) for x in got):
                        # ⚠ 只要**含** dict 就算 —— 混进一两个字符串的数组
                        #   仍是有用结果，下游会跳过非 dict 的那些。
                        #   若要求「全是 dict」，模型偶尔塞进来的
                        #   一句说明文字就会让整批被拒。
                        return got
                    # ⚠⚠ 两个「不收」的情形，都**继续往后扫**：
                    #   ① `见 [1] 与 [2]` → `[1]` 不是 dict
                    #   ② `["字符串", {...}]` → 混了非 dict
                    # 认死第一个平衡数组等于丢答案（实测形态 D）。
                    start = -1
    return None

from skills.router import LLMClient, get_default_client  # noqa: E402
from agents.gate import Gate, GatePolicy, GateResult  # noqa: E402
from agents.fact_checker import FactChecker, FactCheckResult  # noqa: E402
from agents.bridge import MultiBridgeHub, BridgeMessage, MessageType  # noqa: E402

# Designer submodules (C5)
from agents.designer import (
    TaskType,
    PromptConfig,
    PromptGenerator,
    CoTStyle,
    CoTPromptBuilder,
    MultiLLMVoter,
    VotingStrategy,
    Schema,
    SchemaValidator,
    ConfidenceCalibrator,
)

# C3 advanced fact-check modules
from agents.citation_graph import CitationGraph
from agents.hallucination_detector import HallucinationDetector, HallucinationReport


# ────────────────────────── Types ──────────────────────────

@dataclass
class Proposal:
    id: str
    title: str
    content: str
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class Feedback:
    proposal_id: str
    persona: str
    score: float  # 0-10
    confidence: float = 0.0
    rationale: str = ""


@dataclass
class OrchestratorResult:
    user_request: str
    proposals: List[Proposal] = field(default_factory=list)
    feedback: List[Feedback] = field(default_factory=list)
    gate: Optional[GateResult] = None
    deliverables: List[Dict[str, Any]] = field(default_factory=list)
    fact_checks: List[FactCheckResult] = field(default_factory=list)
    advanced_checks: List[Dict[str, Any]] = field(default_factory=list)  # C3 advanced checks
    final_output: Optional[str] = None
    elapsed_ms: int = 0
    skipped_agents: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "user_request": self.user_request,
            "proposals": [{"id": p.id, "title": p.title, "content": p.content} for p in self.proposals],
            "feedback": [
                {
                    "proposal_id": f.proposal_id,
                    "persona": f.persona,
                    "score": f.score,
                    "confidence": f.confidence,
                    "rationale": f.rationale,
                } for f in self.feedback
            ],
            "gate": self.gate.to_dict() if self.gate else None,
            "deliverables": self.deliverables,
            "fact_checks": [fc.to_dict() for fc in self.fact_checks],
            "advanced_checks": self.advanced_checks,
            "final_output": self.final_output,
            "elapsed_ms": self.elapsed_ms,
            "skipped_agents": self.skipped_agents,
        }


# ────────────────────────── Agent 接口 ──────────────────────────

class Agent:
    """所有 agent 的基类。"""

    name: str = "agent"

    def run(self, ctx: Dict[str, Any]) -> Dict[str, Any]:
        """执行 agent。ctx 包含上游产出；返回结果 dict。"""
        raise NotImplementedError


class DesignerAgent(Agent):
    """生成 3-8 proposals。需要 LLM。

    支持 designer 子模块（C5）：
    - prompt_generator: 任务特化 prompt 生成
    - cot_prompt: CoT 推理链构建
    - voter: 多 LLM 投票
    - validator: JSON Schema 校验
    - confidence: 置信度校准
    """

    name = "designer"

    DESIGNER_PROMPT = """你是研究助手的设计师。给定用户请求，生成 {n} 个不同的提案（每个提案是一个角度/方案/步骤）。

用户请求："{user_request}"

只输出 JSON 数组（不要任何其他文字）：
[
  {{
    "id": "p1",
    "title": "...",
    "content": "...",  // 2-4 句话描述方案
    "metadata": {{}}
  },
  ...
]}"""

    def __init__(
        self,
        llm: LLMClient,
        n: int = 4,
        prompt_generator: Optional[PromptGenerator] = None,
        cot_builder: Optional[CoTPromptBuilder] = None,
        voter: Optional[MultiLLMVoter] = None,
        validator: Optional[SchemaValidator] = None,
        confidence: Optional[ConfidenceCalibrator] = None,
    ):
        self.llm = llm
        self.n = n
        # Designer submodules (C5)
        self._prompt_gen = prompt_generator or PromptGenerator()
        self._cot_builder = cot_builder or CoTPromptBuilder(CoTStyle.STRUCTURED)
        self._voter = voter
        self._validator = validator
        self._confidence = confidence or ConfidenceCalibrator()

    def set_prompt_generator(self, pg: PromptGenerator) -> None:
        """替换 prompt 生成器。"""
        self._prompt_gen = pg

    def set_cot_builder(self, cb: CoTPromptBuilder) -> None:
        """替换 CoT 构建器。"""
        self._cot_builder = cb

    def set_voter(self, voter: MultiLLMVoter) -> None:
        """替换多 LLM 投票器。"""
        self._voter = voter

    def set_validator(self, validator: SchemaValidator) -> None:
        """替换 Schema 校验器。"""
        self._validator = validator

    def set_confidence(self, confidence: ConfidenceCalibrator) -> None:
        """替换置信度校准器。"""
        self._confidence = confidence

    def run(self, ctx: Dict[str, Any]) -> Dict[str, Any]:
        user_request = ctx["user_request"]

        # 1. Build task-specific prompt using prompt_generator
        prompt_cfg = PromptConfig(
            task_type=TaskType.QUESTION_ANSWER,
            requirement=f"生成 {self.n} 个不同的提案。用户请求：{user_request}",
        )
        task_prompt = self._prompt_gen.generate(prompt_cfg)

        # 2. Build CoT version if cot_builder is set
        cot_result = self._cot_builder.build(user_request)
        if cot_result.prompt:
            full_prompt = f"{task_prompt}\n\n{cot_result.prompt}"
        else:
            full_prompt = task_prompt

        # 3. Use voter if set (multi-LLM voting)
        if self._voter:
            return self._run_with_voting(full_prompt, ctx)

        # 4. Call LLM
        raw = self.llm.chat(
            system="你是研究助手的设计师。",
            user=full_prompt,
            temperature=0.7,
        )

        # 5. Validate if validator is set
        if self._validator:
            validation = self._validator.validate(raw)
            if not validation.valid:
                return {
                    "proposals": [],
                    "error": f"Schema validation failed: {validation.errors}\nraw={raw[:300]}",
                    "validation_errors": validation.errors,
                }
            raw = validation.raw

        # 6. Parse proposals
        return self._parse_proposals(raw, ctx)

    def _run_with_voting(self, prompt: str, ctx: Dict[str, Any]) -> Dict[str, Any]:
        """Run with multi-LLM voting."""
        import asyncio

        async def vote_task():
            return await self._voter.vote(prompt)

        vote_result = asyncio.run(vote_task())

        if not vote_result.passed:
            return {"proposals": [], "error": f"Voting failed: no consensus", "vote_result": vote_result.to_dict()}

        raw = vote_result.winner
        return self._parse_proposals(raw, ctx)

    def _parse_proposals(self, raw: str, ctx: Dict[str, Any]) -> Dict[str, Any]:
        """Parse LLM output into proposals.

        ⚠⚠⚠ 2026-10-07 修一个「LLM 不守指令就直接崩成降级」的缺陷。

        原来的写法：

            text = raw.strip()
            a, b = text.find("["), text.rfind("]")
            items = json.loads(text[a:b + 1])

        prompt 里明明白白写着「只输出 JSON 数组（**不要任何其他文字**）」，
        但**模型不守它是常态**。实测（2026-10-07 真打 /api/design/vote）：
            LLM 输出解析失败: Expecting value: line 1 column 1 (char 0)
            raw=# 思考过程

            ## 步骤 1 — 分析（子问题拆解）
            …
        ⇒ `find("[")` 返回 **-1**，`text[-1:0]` 在 Python 里是**空串**，
          `json.loads("")` 必抛 ⇒ 整条设计链降级成 fallback，
          而用户看到的是「生成失败」，**完全不知道模型其实答了、只是格式没对上**。

        ⚠ 这与本项目反复治的「一格没跑却判 ok」是同一族，只是方向相反：
          那次是「没做却说做了」，这次是「做了却因为格式没对上而说没做」。
          **两种都在骗用户，只是方向不同。**

        ⇒ 现在按**真实会遇到的形态**逐层试：
          1. 扫描出**第一个平衡的 `[...]`**，且**含 dict 元素**
             （`见 [1] 与 [2]` 这种 markdown 引用会被跳过，继续往后找）
          2. 字符串内部的 `[`/`]` 不参与深度计算
             （模型爱在 title 里写「用 [数组] 存」）
          3. 找不到 ⇒ 报「模型没给出可解析的 JSON」，并把 raw 头一段带出来
             （错误信息里必须能看到模型到底答了什么，否则没法排查）

        ⚠ **不刻意剥 ```json 围栏** —— 扫描器本来就能处理，
          而专门剥反而会在「先 ```python 思考块、后 ```json」时丢答案。
          （这是变异台逼出来的：第一版写了剥离，实测发现它不需要。）
        """
        try:
            text = (raw or "").strip()
            items = _extract_json_array(text)
            if items is None:
                return {"proposals": [], "error":
                        "模型没给出可解析的 JSON 数组"
                        "（prompt 要求只输出 JSON，但返回的是其它格式）"
                        "\nraw=%s" % text[:300]}
            proposals = []
            for i, it in enumerate(items):
                if not isinstance(it, dict):
                    # ⚠ 数组里混进非对象（模型偶尔会给字符串）时，
                    #   原来会 `it.get` 抛 AttributeError → 整批降级。
                    #   跳过这一条比丢掉整批好。
                    continue
                prop = Proposal(
                    id=str(it.get("id", f"p{i+1}")),
                    title=it.get("title", ""),
                    content=it.get("content", ""),
                    metadata=it.get("metadata", {}) if isinstance(it.get("metadata"), dict) else {},
                )
                # Apply confidence calibration
                # ⚠⚠ 2026-10-07：这一行原来直接
                #     `it.get("metadata", {}).get("confidence", 0.5)`，
                #     紧跟在上面那行**已经加了防护**的 `metadata=` 之后 ——
                #     而它自己没加。metadata 是字符串时（模型偶尔会给
                #     `"metadata": "高置信"`）⇒ 上面那行挡住了，
                #     **这一行照样抛** `'str' object has no attribute 'get'`。
                # ⇒ 「防了一处 ≠ 防了整条路径」：同一个 `it.get("metadata")`
                #   在函数里出现两次，只改一次等于没改。
                #   （判据 test_parse_proposals对非dict的metadata不崩 就是它抓出来的。）
                _md = it.get("metadata")
                _md = _md if isinstance(_md, dict) else {}
                calibrated_confidence = self._confidence.apply_calibration(
                    _md.get("confidence", 0.5)
                )
                prop.metadata["confidence"] = calibrated_confidence
                proposals.append(prop)
        except Exception as e:
            return {"proposals": [], "error": f"LLM 输出解析失败: {e}\nraw={raw[:300]}"}
        return {"proposals": proposals}

    def design_with_voting(self, llms: List[LLMClient], strategy: VotingStrategy = VotingStrategy.MAJORITY) -> None:
        """便捷封装：设置多 LLM 投票器。

        用法：
            agent.design_with_voting([llm1, llm2, llm3], VotingStrategy.MAJORITY)
        """
        self._voter = MultiLLMVoter(llms=llms, strategy=strategy)

    def design_with_schema(self, schema: Schema) -> None:
        """便捷封装：设置 Schema 校验器。

        用法：
            agent.design_with_schema(Schema({...}))
        """
        self._validator = SchemaValidator(schema)

    def get_stats(self) -> Dict[str, Any]:
        """返回 designer 子模块启用状态。"""
        return {
            "prompt_generator_enabled": self._prompt_gen is not None,
            "cot_builder_enabled": self._cot_builder is not None,
            "voter_enabled": self._voter is not None,
            "validator_enabled": self._validator is not None,
            "confidence_enabled": self._confidence is not None,
        }


class FeedbackAgent(Agent):
    """3 personas 评分。需要 LLM。"""

    name = "feedback"

    FEEDBACK_PROMPT = """你是 {persona}。对以下提案评分（0-10）：
- 0-3：完全不可行
- 4-6：可考虑但有重大问题
- 7-8：好方案，值得推进
- 9-10：优秀，必须执行

提案：
{proposal_json}

只输出 JSON（不要其他文字）：
{{
  "score": <0-10>,
  "confidence": <0-1>,
  "rationale": "<一句话>"
}}"""

    DEFAULT_PERSONAS = ["novice", "expert", "reviewer"]

    def __init__(self, llm: LLMClient, personas: Optional[List[str]] = None):
        self.llm = llm
        self.personas = personas or self.DEFAULT_PERSONAS

    def run(self, ctx: Dict[str, Any]) -> Dict[str, Any]:
        proposals: List[Proposal] = ctx.get("proposals", [])
        feedback: List[Feedback] = []
        for prop in proposals:
            for persona in self.personas:
                prompt = self.FEEDBACK_PROMPT.format(
                    persona=persona,
                    proposal_json=json.dumps(
                        {"id": prop.id, "title": prop.title, "content": prop.content},
                        ensure_ascii=False,
                    ),
                )
                raw = self.llm.chat(
                    system=f"你是 {persona} 视角的评审员。",
                    user=prompt,
                    temperature=0.3,
                )
                try:
                    text = raw.strip()
                    a, b = text.find("{"), text.rfind("}")
                    parsed = json.loads(text[a:b + 1])
                    feedback.append(Feedback(
                        proposal_id=prop.id,
                        persona=persona,
                        score=float(parsed.get("score", 0)),
                        confidence=float(parsed.get("confidence", 0.5)),
                        rationale=parsed.get("rationale", ""),
                    ))
                except Exception:
                    feedback.append(Feedback(
                        proposal_id=prop.id,
                        persona=persona,
                        score=0,
                        confidence=0,
                        rationale=f"parse fail: {raw[:80]}",
                    ))
        # 聚合：每 proposal 的 score = 3 personas 平均
        aggregated: Dict[str, Dict[str, Any]] = {}
        for f in feedback:
            if f.proposal_id not in aggregated:
                aggregated[f.proposal_id] = {"scores": [], "confidences": [], "details": []}
            aggregated[f.proposal_id]["scores"].append(f.score)
            aggregated[f.proposal_id]["confidences"].append(f.confidence)
            aggregated[f.proposal_id]["details"].append({
                "persona": f.persona, "score": f.score, "rationale": f.rationale,
            })
        return {
            "feedback": feedback,
            "aggregated": {
                pid: {
                    "avg_score": sum(d["scores"]) / len(d["scores"]),
                    "avg_confidence": sum(d["confidences"]) / len(d["confidences"]),
                    "details": d["details"],
                } for pid, d in aggregated.items()
            },
        }


# ────────────────────────── Orchestrator ──────────────────────────

class Orchestrator:
    """串联 agents。"""

    def __init__(
        self,
        llm_client: Optional[LLMClient] = None,
        gate_policy: Optional[GatePolicy] = None,
        fact_checker: Optional[FactChecker] = None,
        bridge_hub: Optional[MultiBridgeHub] = None,
        citation_graph: Optional[CitationGraph] = None,
        hallucination_detector: Optional[HallucinationDetector] = None,
    ):
        self.llm = get_default_client() if llm_client is None else llm_client
        self.gate = Gate(policy=gate_policy or GatePolicy())
        self.fact_checker = fact_checker or FactChecker()
        self._agents: Dict[str, Agent] = {}
        self.bridge_hub = bridge_hub
        # C3 advanced fact-check modules (optional)
        self.citation_graph = citation_graph
        self.hallucination_detector = hallucination_detector

    def register(self, agent: Agent) -> None:
        self._agents[agent.name] = agent

    def has(self, name: str) -> bool:
        return name in self._agents

    def run(self, user_request: str, skip_llm_agents: bool = False) -> OrchestratorResult:
        """跑完整流程。skip_llm_agents=True 时跳过 designer/feedback，仅跑 gate + fact_check。"""
        t0 = time.time()
        result = OrchestratorResult(user_request=user_request)
        ctx: Dict[str, Any] = {"user_request": user_request}

        # 1. Designer
        if "designer" in self._agents:
            if skip_llm_agents:
                result.skipped_agents.append("designer (skipped via --skip-llm)")
            else:
                try:
                    r = self._agents["designer"].run(ctx)
                    ctx["proposals"] = r.get("proposals", [])
                    result.proposals = ctx["proposals"]
                    if r.get("error"):
                        result.skipped_agents.append(f"designer: {r['error']}")
                except Exception as e:
                    result.skipped_agents.append(f"designer: {e}")
        else:
            result.skipped_agents.append("designer (not registered)")

        # 2. Feedback
        if "feedback" in self._agents and ctx.get("proposals"):
            if skip_llm_agents:
                result.skipped_agents.append("feedback (skipped via --skip-llm)")
            else:
                try:
                    r = self._agents["feedback"].run(ctx)
                    ctx["feedback"] = r.get("feedback", [])
                    ctx["feedback_agg"] = r.get("aggregated", {})
                    result.feedback = ctx["feedback"]
                except Exception as e:
                    result.skipped_agents.append(f"feedback: {e}")
        else:
            if not ctx.get("proposals"):
                result.skipped_agents.append("feedback (no proposals)")
            else:
                result.skipped_agents.append("feedback (not registered)")

        # 3. Gate（必须有 proposals；fallback 用 score=0 全 reject）
        candidates = []
        for prop in result.proposals:
            agg = ctx.get("feedback_agg", {}).get(prop.id, {})
            candidates.append({
                "id": prop.id,
                "title": prop.title,
                "score": agg.get("avg_score", 0),
                "confidence": agg.get("avg_confidence", 0),
            })
        if candidates:
            result.gate = self.gate.decide(candidates)

        # 4. Modifier（promoted proposals → deliverables）MVP 暂跳过 LLM
        dec_by_id = {d.candidate_id: d for d in (result.gate.decisions if result.gate else [])}
        for prop in result.proposals:
            dec = dec_by_id.get(prop.id)
            if dec and dec.bucket == "promote":
                agg = ctx.get("feedback_agg", {}).get(prop.id, {})
                result.deliverables.append({
                    "proposal_id": prop.id,
                    "title": prop.title,
                    "content": prop.content,
                    "score": agg.get("avg_score", 0),
                })

        # 5. Fact-Check：对每个 deliverable 跑 fact_checker
        for d in result.deliverables:
            fc_result = self.fact_checker.check(text=d["content"])
            result.fact_checks.append(fc_result)

        # 5b. C3 Advanced Fact-Check: CitationGraph + HallucinationDetector
        if self.citation_graph is not None or self.hallucination_detector is not None:
            for d in result.deliverables:
                text = d.get("content", "")
                check_result: Dict[str, Any] = {"deliverable_id": d.get("proposal_id")}

                # CitationGraph: extract claims for traceability
                if self.citation_graph is not None:
                    claim_nodes = []
                    # 简单按句号分句提取 claim
                    sentences = [s.strip() for s in text.split("。") if len(s.strip()) > 5]
                    for sent in sentences:
                        node_id = self.citation_graph.add_claim(
                            claim=sent,
                            metadata={"source": "deliverable", "proposal_id": d.get("proposal_id")},
                        )
                        claim_nodes.append(node_id)
                    check_result["citation_claims"] = claim_nodes
                    check_result["citation_graph_stats"] = self.citation_graph.stats()

                # HallucinationDetector: check for hallucinations
                if self.hallucination_detector is not None:
                    report = self.hallucination_detector.detect(text)
                    check_result["hallucination_report"] = report.to_dict()

                result.advanced_checks.append(check_result)

        # 6. Final output
        if result.deliverables:
            top = result.deliverables[0]
            fc_ok = all(fc.valid for fc in result.fact_checks)
            result.final_output = (
                f"[{'OK' if fc_ok else 'FAIL fact-check'}]\n\n"
                f"## {top['title']}\n\n{top['content']}\n\n"
                f"score: {top['score']:.1f}"
            )
        else:
            result.final_output = "[no promoted proposals]"

        result.elapsed_ms = int((time.time() - t0) * 1000)

        # 7. Bridge broadcast (if bridge_hub configured)
        if self.bridge_hub is not None:
            status = "success" if result.deliverables else "failure"
            summary = result.final_output[:200] if result.final_output else ""
            content = f"{summary}\n\n[Status: {status}]"
            msg = BridgeMessage(
                id=f"orchestrator-{time.time()}",
                source="orchestrator",
                target="broadcast",
                type=MessageType.NOTIFICATION,
                content=content,
                metadata={
                    "task_id": user_request[:50],
                    "deliverable_count": len(result.deliverables),
                    "agent_count": len(self._agents),
                },
            )
            try:
                asyncio.run(self.bridge_hub.broadcast(msg))
            except Exception as e:
                logger.warning("Bridge broadcast failed: %s", e)

        return result


# ────────────────────────── CLI ──────────────────────────


def main():
    import argparse

    ap = argparse.ArgumentParser(description="Multi-Agent Orchestrator")
    ap.add_argument("request", help="用户请求")
    ap.add_argument("--designer", action="store_true",
                    help="启用 designer agent（需要 LLM）")
    ap.add_argument("--feedback", action="store_true",
                    help="启用 feedback agent（需要 LLM）")
    ap.add_argument("--skip-llm", action="store_true",
                    help="跳过所有 LLM agent，仅跑 gate + fact-check")
    ap.add_argument("--base-url", dest="base_url", default=None)
    ap.add_argument("--api-key", dest="api_key", default=None)
    ap.add_argument("--model", default=None)
    ap.add_argument("--promote", type=float, default=9.0)
    ap.add_argument("--candidate", type=float, default=7.0)
    args = ap.parse_args()

    llm = LLMClient(
        base_url=args.base_url,
        api_key=args.api_key,
        model=args.model,
    ) if (args.base_url or args.api_key or args.model) else get_default_client()

    policy = GatePolicy(
        promote_threshold=args.promote,
        candidate_threshold=args.candidate,
    )
    orch = Orchestrator(llm_client=llm, gate_policy=policy)
    if args.designer:
        orch.register(DesignerAgent(orch.llm))
    if args.feedback:
        orch.register(FeedbackAgent(orch.llm))

    result = orch.run(args.request, skip_llm_agents=args.skip_llm)
    print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
