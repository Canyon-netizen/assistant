"""workflows.engine — 最小可用工作流引擎。

YAML 格式：
    name: daily_digest
    description: 每日论文摘要
    params:
      topic: {default: "machine learning", description: "检索主题"}
    steps:
      - id: search
        skill: arxiv_search          # 调 skill（与 core.contracts.RegistryLike 对接）
        params:
          query: "${topic}"
          max_results: 5
      - id: summarize
        prompt: |                     # 或者纯 LLM 步骤
          总结以下论文：${steps.search.result}
        depends_on: [search]
        on_error: skip                # fail(默认) / skip / fallback:<step_id>

特性（对齐 C7 规划，最小版）：
- 参数绑定：${param} 与 ${steps.<id>.result}
- **按 depends_on 的稳定拓扑序执行**（同层保持 YAML 里的相对顺序；成环 / 依赖不存在 → 显式报错）
- 错误策略：fail / skip / fallback
- 三态结果判定：skill/agent 步骤**没抛异常但返回 {"error": ...}** 也算失败
  （fail/skip/fallback）；带产出又带错误算部分成功（记 warning，run=partial）
- 运行记录（每步状态、耗时、输出、warning）可审计
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import heapq
import inspect
import json
import os
import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

import yaml

from agents.bridge import BridgeMessage, MessageType, MultiBridgeHub

_VAR_RE = re.compile(r"\$\{([^}]+)\}")


# ────────── 数据结构 ──────────

@dataclass
class StepRun:
    id: str
    status: str = "pending"          # pending/running/ok/skipped/failed
    started_at: str = ""
    elapsed_ms: int = 0
    result: Any = None
    error: str = ""
    # 部分成功：结果里带了错误信号但**确有产出**（如论文拿到了、BibTeX 没写成）。
    # 追加在末尾且带默认值 → 老代码按位置构造 StepRun 不受影响。
    warning: str = ""
    # 本步骤产出已落盘的绝对路径（prompt 或含 Markdown 的 agent 步骤）。研究者要的是
    # 完整综述骨架本身，不是聊天框里被截断过的转述。
    output_path: str = ""
    # ── 验收（2026-10-03 新增）────────────────────────────────────
    # `accept` 是**三态**，且 `not_declared` **不是** `passed`：
    #   "passed"        步骤声明了 accept，且每一条都过了
    #   "failed"        声明了，但有条件没过（`accept_detail` 说哪条、实际值多少）
    #   "not_declared"  模板没写 accept —— **沉默不等于通过**
    #
    # 为什么单独一个字段而不是塞进 status：本仓 24 个测试文件断言 status 字符串，
    # 且 `workflows_api.py:380` 把未知值落进 `else "ok"`、
    # 前端 `workflow-client.js:340` 落进 `else "❌ 失败 · 0 步出错"`。
    # ⇒ 新增一个 status 枚举值会在两端都变成「未知渲染成结论」。
    # 验收不过改走**已有的 partial** 语义（「⚠️ 部分完成」），零新增枚举值。
    accept: str = ""
    # 没过时的具体说明，形如「file_min_bytes: 产物 3 字节 < 要求 200」。
    # 说不清是哪条、差多少，验收就只是又一个「看起来对」的结论。
    accept_detail: str = ""
    # 模板**声明**了这一步的验收没有 —— 与 `accept` 是不是有值**无关**。
    #
    # 为什么需要它（2026-10-03 实测）：`acceptance_summary()` 原先写的是
    #     declared = passed + failed
    # 那个式子数的是「**被求值过**的」，不是「**声明过的**」。于是一条 run
    # 全部步骤被跳过时，它报 `declared: 0` —— 而模板明明声明了 2 条。
    # 这与它上一行刚写下的区分自相矛盾：
    #     「skipped_or_failed 是**没验过**的步骤，它和 not_declared 是两回事：
    #       前者是「有机会验但没轮到」，后者是「模板没写验收」」
    # 区分了，转头又用 `passed + failed` 把它合回去了。
    #
    # 后果实测（`repro_bench` 全跳过那条 run）：验收块报 declared=0，
    # 而模板声明了 2 条。只看这一个键的调用方会得出
    # 「这条 run 没有任何验收」—— 与「模板没写验收」完全一样。
    accept_declared: bool = False
    values: Dict[str, Any] = field(default_factory=dict)
    human_decision: Dict[str, Any] = field(default_factory=dict)
    bundle_path: str = ""  # 报告与已验证的原始材料包；追加字段保持旧构造契约。
    research_context: Dict[str, Any] = field(default_factory=dict)
    task_literature: Optional[Dict[str, Any]] = None  # 追加字段，保留旧位置参数；账本不重复原文。


@dataclass
class WorkflowRun:
    name: str
    params: Dict[str, Any]
    status: str = "pending"          # pending/running/ok/partial/failed
    steps: List[StepRun] = field(default_factory=list)
    started_at: str = ""
    elapsed_ms: int = 0
    run_id: str = ""
    history_status: Dict[str, str] = field(default_factory=dict)
    stop_requested: bool = False
    stop_reason: str = ""
    _value_recorder: Any = field(default=None, repr=False, compare=False)

    def step(self, step_id: str) -> Optional[StepRun]:
        for s in self.steps:
            if s.id == step_id:
                return s
        return None

    def acceptance_summary(self) -> Dict[str, int]:
        """三态计数 + 没有 verdict 的那部分。

        `skipped_or_failed` 是**没验过**的步骤（跑挂了 / 被跳过）。
        它和 `not_declared` 是两回事：前者是「有机会验但没轮到」，
        后者是「模板没写验收」。混起来会让「没验」看起来像「验过没问题」。

        `declared` 数的是**模板声明了几条**（`StepRun.accept_declared`），
        **不是**「有几条被求值过」。
        ⚠ 这两个式子长得几乎一样，但只有前者是诚实的：
        `passed + failed` 在「全部步骤被跳过」时会报 0，而模板明明声明了 N 条
        —— 那正是「没验过」被渲染成「没声明」的形态。

        `by_delivery` 单列一桶（2026-10-04）：bridge 步的验收是
        **投递本身**（`_classify_bridge_delivery` 按「每个平台都投成了」判），
        不是 `accept:` 块。
        ⚠ 它**必须**单列：下面的 `else` 分支会把任何不在这三个值里的
        `accept` 记成 `skipped_or_failed`（=「没验过」）——
        而「真的投递成功」落进那个桶，比落进 `not_declared` 更糟。
        ⚠ 不并进 `declared`：那个键答的是「模板写了几条 accept 块」，
        bridge 步一条也没写（既有守卫
        `test_declared在有verdict时与旧口径一致` 钉着 declared == passed+failed）。
        """
        c = {"passed": 0, "failed": 0, "not_declared": 0, "skipped_or_failed": 0,
             "by_delivery": 0}
        for s in self.steps:
            if s.accept in ("passed", "failed", "not_declared", "by_delivery"):
                c[s.accept] += 1
            else:
                c["skipped_or_failed"] += 1
        c["declared"] = sum(1 for s in self.steps if s.accept_declared)
        return c

    def summary(self) -> Dict[str, Any]:
        # warning 恒在（无则为 None），前端可以只判 key 是否存在。
        acc = self.acceptance_summary()
        safe = self._value_recorder.scrub if self._value_recorder else lambda text: text
        return {
            "name": self.name, "status": self.status,
            "run_id": self.run_id, "started_at": self.started_at,
            "history_status": self.history_status,
            "stop_requested": self.stop_requested,
            "stop_reason": self.stop_reason,
            "elapsed_ms": self.elapsed_ms,
            # 验收没过 ⇒ 调用方（前端 / 模型）能只判这一个键，
            # 不用去遍历 steps 自己数。**必须有**：静默混入 ok 就是回到原点。
            "acceptance": {
                "declared": acc["declared"], "passed": acc["passed"],
                "failed": acc["failed"],
                "not_declared": acc["not_declared"],
                # ⚠ 2026-10-04 新增：bridge 步的验收是投递本身，不是 accept 块。
                #   不给这个键，调用方只能把它和「没验过」（skipped_or_failed）
                #   混在一起 —— 而它其实是**验过了**。
                "by_delivery": acc["by_delivery"],
                "skipped_or_failed": acc["skipped_or_failed"],
                "unverified_step_ids": [s.id for s in self.steps
                                        if s.accept == "failed"],
            },
            "steps": [{"id": s.id, "status": s.status,
                       "elapsed_ms": s.elapsed_ms,
                       "error": safe(s.error) or None,
                       "warning": safe(s.warning) or None,
                       "output_path": s.output_path or None,
                       **({"bundle_path": s.bundle_path} if s.bundle_path else {}),
                       **({"task_literature": dict(s.task_literature)} if s.task_literature else {}),
                       # accept 为空（skipped/failed）时，前端只判它会以为
                       # 「模板没写验收」。`accept_declared` 把这件事说清楚。
                       "accept_declared": s.accept_declared,
                       "accept": s.accept or None,
                       "accept_detail": safe(s.accept_detail) or None,
                       "values": copy.deepcopy(s.values) or {"state": "not_recorded"},
                       "human_decision": copy.deepcopy(s.human_decision) or None,
                       **({'research_context': copy.deepcopy(s.research_context)} if s.research_context else {})}
                      for s in self.steps],
        }


# ────────── 结果三态判定 ──────────
#
# skills/ 的全局约定是"永不抛异常"：arxiv_search._dispatch() 把任何失败都
# catch 成 {"error": "..."} 返回（115 个 skill 都这样）。引擎原来只看
# "有没有抛异常"就记 status = "ok"，于是
#     {"error": "arxiv_search 执行失败：URLError: timed out"}
# 被记成成功 → 下游 summarize 拿这段错误文本当"论文列表"照样生成总结 →
# notify_done 把它广播出去 → 前端画成三步全绿。
# 实测 daily_paper_digest 就是这么"全绿但零产出"的。

# 视为"错误信号"的键。write_error 是 arxiv_search 导出 BibTeX 失败时用的键。
_ERROR_KEYS = ("error", "errors", "write_error", "warning", "warnings")

# 与错误信号一起出现的**说明性**键：它们描述的是错误本身，不是产出。
# 全部来自 skills/ 里真实存在的返回形状（grep `return {.*"error"` 逐条核对），
# 例如 arxiv_search 缺参时返回 {"error": ..., "valid_params": [...]} ——
# valid_params 看着像数据，其实是"你应该传什么"的提示，不能算真产出。
_META_KEYS = frozenset({
    "error", "errors", "write_error", "warning", "warnings",
    "valid", "success", "hint", "message", "detail", "reason", "code", "status",
    "valid_params", "valid_actions", "available", "available_skills",
    "missing_params", "ignored_params",
    "repo_dir", "target", "mode", "method", "engine",
    # verdict / checks_run（skills/research/citation_check.py:45 与 agents/fact_checker.py:61）。
    # 加这两个是为了 citation_check 的 _not_checked()：
    #   {"valid": False, "verdict": "not_checked", "checks_run": [], "issues": [], "error": ...}
    # verdict 是非空字符串、且不在白名单里 → _has_substantive_output 判 True
    # → 「一项都没查」被判成 partial（有产出），而它应该是 failed。
    # 它们描述的是「查了没查 / 查了哪些」，不是查出了什么。
    "verdict", "checks_run",
    # raw（2026-10-01，6 个真实模板端到端实跑时抓出来的）。
    #
    # `skills/research/paper_review.py` 两次 schema 校验都失败时返回：
    #     {"valid": False, "errors": [...], "markdown": None, "review": None,
    #      "attempts": 2, "raw": "<LLM 的原始输出>", ...}
    # 也就是说**一个可用产出都没有**（markdown/review 都是 None，
    # attempts 是裸数字不算产出）。但 `raw` 是非空字符串且不在白名单里
    # → _has_substantive_output 判 True → 判成 partial，步骤报 ok。
    #
    # 而 paper_review 自己的 docstring 写得很清楚：
    #     raw: str,  # 最后一次 LLM 输出，**便于调试**
    # 它是调试串，不是交付物。一个「彻底失败」被一条调试串撑成了 partial，
    # 前端画成 ✅ —— 这正是本会话一直在清的那一族。
    #
    # 加之前逐个核对了另外几个返回 raw 的 skill，确认不受影响：
    #   bibtex_manager:103 / experiment_compare:164 —— 嵌在 list 里，
    #       而 _has_substantive_output **刻意不递归 list**，本来就看不到；
    #   postgres_inspect:110 —— 嵌在子 dict 里，旁边还有 total_cost /
    #       plan_rows / seq_scans 等真字段，剔掉 raw 后仍判有产出；
    #   paper_summarizer / router —— 前者是 `source="raw"` 这个**参数值**，
    #       后者键名是 `llm_raw`，都不是本键。
    # 模板与前端里也 grep 过：没有任何一处消费 steps.*.result.raw，
    # 唯一的消费者是一条断言「raw 保留用于调试」的测试。
    "raw",
    # 实际读了哪些段落是诊断信息；有范围记录不等于生成了可用审稿意见。
    "reading_scope",
    # 回显输入的键：dataset / split / query / name / date。
    #
    # 加它们的实测后果（2026-10-01，父会话复现）：四个 skill 的
    # 硬失败被撑成 partial —— 数据集没装、Hub 连不上、arXiv 挂了、
    # 一道引用都没查。因为它们把用户传进来的参数原样抄了回去：
    #   {"error": "需要 datasets 包…", "dataset": "squad", "split": "train"}
    # partial 不触发 on_error，下游 prompt 步骤照样拿错误文本当论文列表。
    #
    # 加之前逐键审过全仓库的顶层返回，确认没有 skill 靠这几个键当唯一产出：
    #   · skills/finance/ledger.py 的 add() 里有 date，但旁边还有 category（非空串）
    #   · skills/research/hf_dataset_loader.py 成功路径里 dataset/split 与 rows 并存
    #   · skills/router_extensions.py 的路由候选里有 name，但还有 description
    #   · 多数技能的 `"name": SKILL_NAME` 在 METADATA 里，不在 run() 返回里
    # ⚠ _META_KEYS 的作用范围（2026-10-01 实测澄清，写错过一次）：
    #   · dict 会递归：{"meta": {"name": "x"}} → False（内层 name 被跳过）
    #   · **list 完全不递归**：{"rows": [{}]} → True（非空 list 无条件算产出）
    #     所以数据行里恰好叫 name/date 的列不受影响（duckdb_query 那张表
    #     有一列叫 name，一直是安全的），但也意味着
    #     `{"results": [{}, {}]}` 这种「一格数据都没拿到」会被判成有产出。
    #     要收紧得先给 list 补递归，那是另一件事，不在本次改动范围内。
    "dataset", "split", "query", "name", "date",
    # 诊断/回显字段。失败时它们填得最满，于是会把 failed 撑成 partial。
    #
    # 2026-10-01 实测：python_sandbox 崩了 / 被策略拦截 / 超时 / OOM，
    # latex_compile 编译失败，引擎全判 partial。判 partial 的元凶是
    # stderr / source / output_dir / stdout_tail —— 它们是**诊断信息**
    # 和**调用方传进来的路径**，不是交付物。
    #
    # ⚠ 刻意**不加** `stdout`：沙箱的 stdout 就是被跑代码的真实产出。
    #   「跑了一半才崩」判 partial 是对的，加进去会把这个区分抹掉。
    #   latex 用的是 `stdout_tail`（编译器日志尾巴），按名字就能分开。
    # 白名单只在**有错误信号**时才被查（_classify_result 先查信号再查产出），
    # 所以成功路径上这些键照常可见，不影响任何正常返回。
    "stderr", "stderr_tail", "stdout_tail",
    "source", "output_dir",
    "sandbox", "blocked_events", "applied_limits",
    "dependencies_requested", "killed_process_group",
    # violations：只有 skills/code/python_sandbox.py:249 一处产生，是 AST 导入
    # 守卫拦下哪些 import 的报告。实测它让「策略拦截 import os」判 partial，
    # 而 stdout 为空、什么都没产出，语义上应该是 failed。
    "violations",
})


def _is_blank(value: Any) -> bool:
    """空 / 零值判定。显式按类型分派，避免对 numpy 之类做 == 触发歧义。"""
    if value is None or value is False:
        return True
    if isinstance(value, bool):
        return False
    if isinstance(value, (str, bytes)):
        return not value.strip()
    if isinstance(value, (list, tuple, set, dict)):
        return len(value) == 0
    if isinstance(value, (int, float)):
        return value == 0
    return False


# status 里表示「成了」的取值。不在其中的非空 status 视为「没干成」。
#
# 2026-10-01 实测踩到：experiment_compare 在「PDF 里抽不到可比表格」时
# 老老实实返回 status="no_comparable_tables" + hint + errors=[]，
# 自己一点都不含糊。但引擎只认 error/errors 字段，于是判它 **ok** ——
# 界面画 ✅，用户以为「实验对比完成」，实际交付物是一张没有行的表：
#   | Metric | |
#   |---|---|
#
# 所以凡是**用 status 表达成败**的 skill，在引擎眼里都是隐形的。
# 全仓库 status 的取值只有 5 种（grep 核对过），4 种都是失败态，
# 所以「不在成功白名单里就是信号」这条规则足够安全。
_STATUS_OK = frozenset({
    "ok", "success", "succeeded", "done", "completed", "pass", "passed", "found", "verified",
})
_SKILL_MARKDOWN_FIELDS = ("markdown", "frozen_spec_markdown", "manual_markdown", "matrix_markdown", "handoff_markdown")


def _render_signal(val: Any, limit: int = 3) -> str:
    """把一个错误信号的值渲染成人读的文字。

    为什么不能直接 str(val)：不少 skill 把错误放在**列表**里，
    而列表的 str() 是 Python repr：

        benchmark_runner  {"errors": ["配置校验失败: ..."]}   → "['配置校验失败: ...']"
        paper_review      {"errors": ["JSON 解析失败: ..."]}      → "['JSON 解析失败: ...']"
        citation_network  {"errors": [{"stage": ..., "message": ...}]}          → "[{'stage': ...}]"

    这些字符串会原样进到 StepRun.warning，再原样进到
    模型的上下文和前端卡片——引号、方括号、Python 字典语法
    对研究者是噪声。这里展平成可读文字。
    """
    if not isinstance(val, (list, tuple)):
        return str(val)
    parts: List[str] = []
    for item in val:
        if isinstance(item, dict):
            # 结构化失败明细：只取有意义的字段，不输出整个 dict
            msg = item.get("message") or item.get("error") or ""
            kind = item.get("type") or item.get("stage") or ""
            if msg and kind:
                parts.append("%s: %s" % (kind, msg))
            elif msg:
                parts.append(str(msg))
            else:
                parts.append(", ".join("%s=%s" % (k, v) for k, v in item.items()))
        else:
            parts.append(str(item))
    if len(parts) > limit:
        parts = parts[:limit] + ["另有 %d 条" % (len(parts) - limit)]
    return "；".join(parts) if parts else str(val)


def _result_error_signals(result: Any) -> List[str]:
    """返回值带哪些错误信号（非 dict 一律没有）。"""
    if not isinstance(result, dict):
        return []
    out: List[str] = []
    for key in _ERROR_KEYS:
        if key not in result:
            continue
        val = result[key]
        if _is_blank(val):          # error: None / 0.0 / "" 都不算信号
            continue
        out.append(_render_signal(val))
    # status 表达「没干成」也算信号（见 _STATUS_OK 的注释）
    st = result.get("status")
    if isinstance(st, str) and st.strip() and st.strip().lower() not in _STATUS_OK:
        hint = str(result.get("hint") or "").strip()
        out.append("步骤自报 status=%r%s" % (st.strip(),
                                             ("：" + hint) if hint else ""))
    return out


def _has_substantive_output(value: Any) -> bool:
    """保守判定：这一步到底有没有真拿到东西。

    - 空容器 / None / 空串 / 空白串 / 0 / False → 没有产出
    - dict → 跳过错误信号键和说明性键，剩下的键递归判
      （{"papers": []} 是空的 → 没产出；{"papers": [{...}]} → 有产出）
    - **裸标量（数字 / 布尔）不算产出**：那多半是计数与标志位。
      例如 latex_render 的
      {"items": [], "rendered": 0, "failed": 3, "error": "matplotlib 缺失"}
      一张图都没渲染出来，failed=3 恰恰说明它没干成
    - 非空字符串 / 非空容器 / 其它对象（Path、dataclass 实例…）→ 算有产出
    """
    if _is_blank(value):
        return False
    if isinstance(value, dict):
        return any(k not in _META_KEYS and _has_substantive_output(v)
                   for k, v in value.items())
    if isinstance(value, (int, float)):     # 含 bool（bool 是 int 子类）
        return False
    return True


def _classify_result(result: Any) -> Tuple[str, str]:
    """把步骤返回值判成三态，返回 (state, message)。

    - "ok"      没有错误信号
    - "partial" 有错误信号**且**确有产出（论文拿到了，只是写盘/补全失败）
    - "failed"  有错误信号**且**没有产出（什么也没拿到）

    单测直接打这个函数，别去 try 块里翻。
    """
    signals = _result_error_signals(result)
    if not signals:
        return "ok", ""
    message = "；".join(signals)
    if _has_substantive_output(result):
        return "partial", message
    return "failed", message or "步骤返回了错误结果且没有产出"


class _ResultError(RuntimeError):
    """步骤没抛异常，但返回值本身就是失败（见 _classify_result）。"""


class _HumanDecisionError(_ResultError):
    """人工确认未放行，不允许 on_error 降级后继续执行。"""


# ────────── bridge 投递真伪判定 ──────────
#
# 缺陷（修复前）：bridge 步骤的 status 完全不看投递结果。
# MultiBridgeHub.broadcast() 的契约恰恰是"**永不抛异常**"：
#   - agents/bridge/channels.py:265 用 gather(return_exceptions=True) 把单个
#     transport 的异常摊平成 False
#   - c6_phase.py:262 一个 transport 都没有时直接 return {}
# 引擎只对 skill/agent 走 _classify_result（见下方分支），bridge 被排除在外，
# 于是 "没配任何平台" 拿到 {}、"三个平台全挂了" 拿到 {"a": False, ...}，
# 两者都照样 sr.status = "ok" → 前端 ✅ + run.status = "ok"。
# 实测 2026-10-01 literature_map 5 步全 ok，而 notify 一步都没发出去：
# 用户没配飞书/Slack，app/backend/workflows_api.py:_hub() 给了空 hub。
#
# 这里把 broadcast 的返回值判成三态。注意**不能**复用 _classify_result：
# bridge 的产出是"消息送到了"，{} 与全 False 都是"没送到"，
# 而 _classify_result 恰恰认为 {} 没有任何错误信号 → ok。


def _fmt_platforms(platforms: Any) -> str:
    """把 target_platforms 规范成给人看的字符串。"""
    if platforms is None:
        return ""
    if isinstance(platforms, str):
        return platforms
    if isinstance(platforms, (list, tuple, set)):
        return "[%s]" % ", ".join(str(p) for p in platforms)
    return str(platforms)


def _classify_bridge_delivery(result: Any, requested: Any = None,
                              available: Optional[List[str]] = None,
                              ) -> Tuple[str, str]:
    """把 broadcast 的返回值判成三态，返回 (state, message)。

    - "ok"      每个目标平台都投递成功（且至少真的投了一个）
    - "partial" 一部分成功、一部分失败 → 记 warning（消息确实送出去了一些）
    - "none"    一个都没投出去：没有可用平台 / 全部平台失败

    单测直接打这个函数，别去 run_workflow 里翻。
    """
    # broadcast 的契约是 {source: bool}。非 dict 的返回值没法按平台核对，
    # 一律不认成功 —— 宁可报"无法确认"，也不静默画绿。
    if isinstance(result, bool):
        return ("ok", "") if result else ("none", "bridge 投递失败（broadcast 返回 False）")
    if not isinstance(result, dict):
        return "none", ("bridge 投递没有返回可核对的结果（broadcast 返回 %r），"
                        "无法确认消息是否送达" % (result,))
    if not result:
        want = _fmt_platforms(requested)
        if available:
            return "none", ("没有可用的通知平台：target_platforms=%s 未匹配到已启用的平台"
                            "（当前已启用：%s），消息未发出" % (want, "、".join(available)))
        return "none", ("未配置任何可用的通知平台%s，消息未发出"
                        % (("（target_platforms=%s）" % want) if want else ""))
    delivered = {str(k): bool(v) for k, v in result.items()}
    ok_list = [k for k, v in delivered.items() if v]
    bad_list = [k for k, v in delivered.items() if not v]
    if not bad_list:
        return "ok", ""
    if not ok_list:
        return "none", "通知投递全部失败：%s（请检查该平台的凭证与网络）" % "、".join(bad_list)
    return "partial", ("通知部分投递成功：成功 %s；失败 %s"
                       % ("、".join(ok_list), "、".join(bad_list)))


# ────────── 产出落盘 ──────────
#
# 为什么：prompt 步骤（综述骨架、四维拆解、方法对比）是花 LLM 算力跑出来的
# **交付物**，不是聊天里的一句回复。但它原本只活在内存里：前端只画步骤状态，
# 注入给模型的上下文又被 WORKFLOW_CONTEXT_CHARS 砍到只剩开头。
# 结果 2026-10-01 实测：outline 生成的综述骨架第 ⑤ 节被截断，
# 用户永远拿不到全文，只能看模型转述 —— 而转述丢了就再也找不回来。
#
# 落盘不是"顺手加个功能"，是让**产出脱离对话**存在。

# prompt 步骤的产出是纯文本，直接存 .md；别的步骤类型不落盘
# （skill 步骤的产出是结构化数据，模板自己负责写盘，如 bibtex_manager）。
_SAVED_STEP_TYPES = ("prompt",)


def _resolve_outputs_dir(run_name: str, params: Dict[str, Any],
                         override: Optional[str] = None) -> Path:
    """产出目录：**恒定**在 `data_path("workflow_runs")` 下，每次 run 一个子目录。

    ## ⚠⚠ 2026-10-03 改：不再用模板的 `workdir` 参数（实测 4 个形态 3 个不可读）

    原来的实现是「显式指定 > 模板 workdir > 数据根默认」。真跑之后发现
    它和「界面上查看产出」那条路**根本对不上**：

        端点允许的根：<data_root>/workflow_runs
        repro_bench      workdir='./repro'          -> repro/<run>            ★拒
        literature_map   workdir='workspace/papers' -> workspace/papers/<run> ★拒
        paper_deep_read  （无 workdir）              -> <data>/workflow_runs/<run> ✓
        workdir 绝对路径（在 data_root 内）          -> <data>/papers/<run>      ★拒

    ⇒ **做实验（`repro_bench`）和文献综述（`literature_map`）两条主线跑完，
    报告在界面上 100% 打不开** —— `report`/`outline` 都是 prompt 步、
    一定落盘，界面显示「✅ 这一步跑完了」，点「查看产出」报「越界拒绝」。

    还多一层：默认 workdir 是**相对**路径（`./repro` / `workspace/papers`）
    ⇒ 产出位置取决于**启动后端时的 cwd**。同一台机器换个方式启动，
    报告就落到别的地方去了。

    ## 为什么不用 workdir（原本的 docstring 写着「刻意优先」）

    那个意图是「综述骨架跟中间产物待在一起」。但产出**位置**是引擎的职责：
    用户要在界面上找到它、端点要能读它。中间产物是模板的中间产物。
    两件事耦合，代价是「引擎写了但用户读不到」——
    界面全绿而交付物拿不到，是比「文件不在同一目录」严重得多的事。

    中间产物仍然写在 `workdir` 下（那本来就是模板自己的事），
    `literature_map` 的报告里会给出两者的相对路径。

    ## `override` 也收敛到 `workflow_runs` 内

    原来它接受任意路径 —— 那是**任意写路径的口子**（本地 API 能传）。
    现在它只能指定 `workflow_runs` 内的子目录；
    给绝对路径时必须是它里面的，否则退回默认基准。
    """
    from core.paths import data_path

    base = data_path("workflow_runs").expanduser()
    if override:
        cand = Path(override).expanduser()
        cand = cand if cand.is_absolute() else (base / cand)
        try:
            inside = cand.resolve().is_relative_to(base.resolve())
        except (AttributeError, OSError, RuntimeError):
            inside = str(cand.resolve()).startswith(str(base.resolve()) + os.sep)
        if inside:
            base = cand
    # 每次 run 单独一个子目录：同名模板反复跑不会互相覆盖
    #
    # ⚠⚠ 2026-10-03 修：原来是**纯时间戳**（`%Y%m%d-%H%M%S`，精确到秒），
    #   实测同一秒内跑两次同名模板 ⇒ **两个 run 拿到同一个目录** ⇒
    #   第二次的产出把第一次**整个覆盖掉**：
    #
    #     run A output_path = …/workflow_runs/dup-20261003-122618/draft.md
    #     run B output_path = …/workflow_runs/dup-20261003-122618/draft.md
    #     两个 run 指向同一个文件 = True
    #     磁盘上现在存的是：'第二次跑出来的正文'
    #     第一次的产出还在吗 = False
    #
    #   界面上两条 run 记录**都显示「✅ 完成」**、都点「查看产出」，
    #   而用户点第一条看到的是**第二次**的内容 ——
    #   产物丢了，而且**记录与产物对不上**。
    #
    #   触发条件不是假想：工作流面板上连点两次「运行」就是；
    #   自动化/批处理里同名模板连跑更快撞上。
    #
    # 每次运行分配随机后缀，包含同秒、同进程并发的运行。
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    # 同进程的异步工作流也能并发；不能靠 exists→写文件之间的时间窗分配。
    safe_name = re.sub(r"[^\w.-]", "_", str(run_name))[:100] or "workflow"
    out = base / f"{safe_name}-{stamp}-{uuid.uuid4().hex}"
    return out


def _save_step_output(run_name: str, step_id: str, content: str,
                      params: Dict[str, Any], out_dir: Path,
                      notice: str = "") -> Tuple[str, str]:
    """把一个步骤的文本产出写成 .md。返回 **(绝对路径, 失败原因)**。

    成功：(".../draft.md", "")
    失败：("", "PermissionError: [Errno 13] Permission denied: '...'")

    notice: 写进文件头部的告警行（markdown blockquote，一行）。
        截断的产出必须自带说明 —— 用户是**直接打开这个文件**的，
        界面上那句 warning 他看不见，只会以为这就是完整交付物。
        空串（正常产出）就不加这行。

    **写盘失败不能让整条工作流失败** —— 产出没存下来是遗憾，
    工作流本身可能已经跑出了宝贵结果。所以这里不抛异常。

    ⚠ 但**不能只返回空串**（2026-10-01 实测缺陷）：
      旧实现 `except Exception: return ""` 把失败原因整个丢掉，
      调用方只有 `if path: sr.output_path = path`，
      于是写盘失败时 output_path 为空、warning 也为空 ——
      run 报 ok、界面全绿，而用户**永远拿不到这个文件**。
      实测：只读目录 + 一个正常跑完的 prompt 步骤，
      run.status=ok / step.status=ok / warning='' / output_path=''，
      产出在内存里好好的。
      这一步的产物是研究者真正要的交付物（综述骨架 / 四维拆解 / 方法对比），
      拿不到文件比报错更糟 —— 所以把原因带回去让调用方记 warning。
    """
    want = str(out_dir)
    try:
        # step_id 来自模板，可能含路径分隔符、点号、盘符之类的脏字符。
        # 开头的点也一并去掉：`..foo` 本身不构成穿越，但文件名叫 `..x.md`
        # 看着就像路径，容易让人以为出了目录。
        safe = re.sub(r"[^A-Za-z0-9_-]+", "_", step_id).strip("._-") or "step"
        target = out_dir / f"{safe}.md"
        want = str(target)
        out_dir.mkdir(parents=True, exist_ok=True)
        head = [f"# {run_name} · {step_id}", ""]
        if notice:
            head += [notice, ""]
        from core.reproduction_repository import artifact_parameters
        head += [
            f"- 生成时间：{datetime.now().isoformat(timespec='seconds')}",
            f"- 参数：`{json.dumps(artifact_parameters(params), ensure_ascii=False)}`",
            "",
            "---",
            "",
        ]
        target.write_text("\n".join(head) + content + "\n", encoding="utf-8")
        return str(target.resolve()), ""
    except Exception as e:
        # 目标路径一并带出去：光说「没写出来」不够，
        # 用户得知道**本来想写到哪**，才能自己换个地方存。
        return "", "本该写到 %s —— %s: %s" % (want, type(e).__name__, e)


# ────────── LLM 产出的截断判定 ──────────
#
# 缺陷（修复前，2026-10-01 实测）：prompt 步骤的产出被 max_tokens 硬截断，
# 但引擎记 ok、无 warning，还把残篇当成交付物落盘。
#     skills/router.py 的 AnthropicClient.chat_full 明明算出了
#         r["truncated"] = (stop_reason == "max_tokens")
#     可 chat() 直接 `return self.chat_full(...)["text"]` —— 信号在第 2 环被扔掉，
#     而 engine 的 prompt 分支调的正是 chat()。
# 撞上上限时正文看起来是一整段（实测被砍在半个词上："...RICE 与 Sachan et al. 显示 L"），
# 于是 run.status=ok、.md 已写盘、模型还在最终回复里说"已成功"并给出 .md 路径。
#
# 语义上是 **partial** 不是 failed：产出确实存在，只是残缺。
# 所以只记 warning（不覆盖已有的），run 由统一的 had_partial 落到 partial。
#
# 这层**不碰** skills/router.py —— 截断信号本来就该由引擎消费，
# 改 router 会牵动 115 个 skill 的调用契约。


def _chat_only(llm: Any, system: str, user: str) -> Any:
    """老路径：llm.chat(system=..., user=...)，不吃关键字就退到位置参数。"""
    try:
        return llm.chat(system=system, user=user)
    except TypeError:
        return llm.chat(user)


def _unpack_chat_full(raw: Any) -> Tuple[Any, Dict[str, Any]]:
    """把 chat_full 的返回值拆成 (产出, 截断元信息)。"""
    if not isinstance(raw, dict):
        # 不是 dict 就没法判断截断（duck-typed stub 可能直接返回正文）。
        # 这里**不**因此判定"没被截断"，只是这层拿不到信号而已。
        return raw, {}
    text = raw.get("text")
    if text is None:
        text = ""
    elif not isinstance(text, str):
        text = str(text)
    return text, {
        "truncated": bool(raw.get("truncated")),
        "output_tokens": raw.get("output_tokens"),
        "max_tokens": raw.get("max_tokens"),
    }


def _llm_prompt(
    llm: Any, system: str, user: str, *,
    reasoning_effort: Optional[str] = None, thinking: Optional[bool] = None,
) -> Tuple[Any, Dict[str, Any]]:
    """跑一次 prompt 步骤的 LLM 调用，返回 (产出, 截断元信息)。

    优先走 chat_full()（能拿到 truncated）。拿不到就走原来的 chat() 路径，
    行为与改动前逐字一致 —— llm 参数在测试和真实调用里可能只有 chat()
    （FakeLLM / duck-typed stub / 别的 provider 客户端）。
    """
    fn = getattr(llm, "chat_full", None)
    if not callable(fn):
        return _chat_only(llm, system, user), {}
    options = {key: value for key, value in (
        ("reasoning_effort", reasoning_effort), ("thinking", thinking),
    ) if value is not None}
    try:
        signature = inspect.signature(fn)
    except (TypeError, ValueError):
        # 签名探不出来（C 扩展 / 装饰器抹掉了 __signature__）：只能盲试一次。
        try:
            raw = fn(system=system, user=user, **options)
        except TypeError:
            return _chat_only(llm, system, user), {}
    else:
        if not any(p.kind == inspect.Parameter.VAR_KEYWORD for p in signature.parameters.values()):
            options = {
                key: value for key, value in options.items()
                if key in signature.parameters and signature.parameters[key].kind in (
                    inspect.Parameter.KEYWORD_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD,
                )
            }
        kwargs = dict(system=system, user=user, **options)
        try:
            signature.bind(**kwargs)
        except TypeError:
            return _chat_only(llm, system, user), {}
        # 签名确认支持后，chat_full 内部的 TypeError 应由工作流按失败处理。
        raw = fn(**kwargs)
    return _unpack_chat_full(raw)


def _truncation_warning(meta: Dict[str, Any]) -> str:
    """截断的 warning 文案：必须说清"被 max_tokens 截断"这个事实。"""
    out_tok, max_tok = meta.get("output_tokens"), meta.get("max_tokens")
    if out_tok is not None and max_tok is not None:
        nums = "（output_tokens=%s / max_tokens=%s）" % (out_tok, max_tok)
    elif max_tok is not None:
        nums = "（max_tokens=%s）" % max_tok
    elif out_tok is not None:
        nums = "（output_tokens=%s）" % out_tok
    else:
        nums = ""
    return ("产出被 max_tokens 截断，内容不完整，不是完整交付物%s，"
            "建议调大 max_tokens 或把该步拆成多段生成" % nums)


def _truncation_notice(meta: Dict[str, Any]) -> str:
    """落盘文件头部的截断告警行。用户是直接打开 .md 的，看不到界面上的 warning。"""
    out_tok, max_tok = meta.get("output_tokens"), meta.get("max_tokens")
    if out_tok is not None and max_tok is not None:
        detail = "（已用满 %s/%s token）" % (out_tok, max_tok)
    elif max_tok is not None:
        detail = "（上限 %s token）" % max_tok
    elif out_tok is not None:
        detail = "（已用 %s token）" % out_tok
    else:
        detail = ""
    return "> ⚠ 本产出被 max_tokens 截断，内容不完整%s" % detail


def _save_failure_warning(reason: str) -> str:
    """产出落盘失败的 warning 文案。

    要说清三件事：**没写成**、**本来想写哪**、**内容还在**。
    第三条最要紧 —— 研究者可能想手动把这段正文存下来，
    告诉他「没落盘」而不告诉他「正文还在这一步的产出里」，
    他会以为这轮的算力白花了。
    """
    return ("产出没能落盘，文件没写出来（这一步的正文还在结果里，"
            "需要的话请手动保存）：%s" % reason)


def _append_warning(sr: StepRun, message: str) -> None:
    """追加一条 warning，**不覆盖**已有的。

    同一步骤可能有多个独立信号（如 ${...} 未解析 + 产出被截断），
    都要看得见 —— 覆盖掉等于把其中一条重新变回假绿灯。
    """
    if not message:
        return
    sr.warning = ("%s；%s" % (sr.warning, message)) if sr.warning else message


# ────────── 验收（accept） ──────────
#
# 借鉴 agency-orchestrator 的 auto-verified acceptance（2026-10-03）。
#
# 本项目反复在治的一族病：「跑完了」被当成「达标了」。实测过的三例：
#   ① 扫描版 PDF 索引报「✅ 索引完成」而库里 0 块，检索永远搜不到
#   ② 「＋ 新建」按钮写着「已就绪」，实际指向 26 个 `Auto-generated placeholder`
#   ③ 模板每步 `on_error: skip` ⇒ 步骤失败被跳过，整条 run 仍报 `ok`
# 三者的共同点不是「有 bug」，是**没有任何一处把「达标」和「跑完」分开**。
#
# 所以验收是**声明式**的：模板作者写下「这一步凭什么算成功」，
# 引擎跑完自动核验，核验不过就不许整条 run 报 ok。

# 已知条件名。**加载期就拒未知键**（理由与 type / condition 同一位置）：
# 条件名打错字时，引擎如果静默忽略它，那这一步就变成「没验收」——
# 而界面上「没验收」和「验收通过」长得一样，正是本项目在治的病。
ACCEPT_CONDITIONS: Dict[str, str] = {
    "output_contains": "步骤输出必须包含该子串",
    "output_matches": "步骤输出必须匹配该正则（re.search）",
    "output_min_chars": "步骤输出的字符数下限",
    # ★ 2026-10-03 新增。它的存在理由是一条**实测**（49 次真实调用），
    #   而那个实测把同文件里 output_min_chars 的作用范围削掉了一大半：
    #   5 个模板里 3 个的长度分布**完全重叠**（method_contrast 的翻车 3339
    #   落在真产出 2346–3801 正中；repro_bench 的翻车 1680 比全部真产出
    #   1071–1595 都长）⇒ 长度对它们零信息量。
    #
    #   根因是**真 LLM 翻车时产出的是结构化礼貌拒绝**（带小标题、有条理、
    #   214–3339 字符），不是短输出。而上游没产出时，字面占位符
    #   «未解析:steps.xxx.result» 会被原样送进 prompt，LLM 基于它写出
    #   一大段「我没收到数据」，然后被 output_min_chars 判 passed。
    #   ⇒ 那条链路的末端是**假绿**。
    #
    #   实测「含 «未解析:」」这个判据：成功产出 **0/21** 含（零误杀），
    #   翻车产出 **3/9** 含 ⇒ 高精度、召回 1/3。长度能抓的继续用长度，
    #   抓不到的这几处用它兜。**不**把它当成长度的替代品。
    #
    #   参数形态：字符串或字符串列表（列表里**任一**命中即不达标）。
    "output_lacks": "步骤输出**不得**包含这些子串（字符串或列表，任一命中即不达标）",
    "file_exists": "产物文件必须存在（路径支持 ${...}）",
    "file_min_bytes": "{path: 路径, min_bytes: 字节下限} —— 治「产物是个占位符」",
    "file_contains": "{path: 路径, contains: [子串…]} —— 全部都要有",
}


def _lacks_marks(val: Any) -> List[str]:
    """把 `output_lacks` 的参数归一成非空字符串列表。

    单值（字符串）视为单元素列表 —— 与 `output_contains` 的形态对称。
    """
    if isinstance(val, str):
        val = [val]
    if not isinstance(val, list) or not val:
        raise ValueError("output_lacks 需要非空字符串或非空字符串列表，收到 %r" % (val,))
    out: List[str] = []
    for v in val:
        if not isinstance(v, str) or not v.strip():
            raise ValueError("output_lacks 的元素必须是非空字符串，收到 %r" % (v,))
        out.append(v)
    return out



def _accept_error(step_id: str, message: str) -> ValueError:
    return ValueError("step %s 的 accept 不合法：%s" % (step_id, message))


def _check_file_cond(step: Dict[str, Any], sid: str, key: str, val: Any,
                     extra: str) -> str:
    """校验 `{path: …, <extra>: …}` 形态并返回展开前的 path。"""
    if not isinstance(val, dict):
        raise _accept_error(sid, "%s 需要 {path: …, %s: …}，收到 %r"
                                   % (key, extra, val))
    unknown = set(val) - {"path", extra}
    if unknown:
        raise _accept_error(sid, "%s 里有多余的键 %s（只允许 path 与 %s）"
                                   % (key, "、".join(sorted(map(str, unknown))), extra))
    path = val.get("path")
    if not isinstance(path, str) or not path.strip():
        raise _accept_error(sid, "%s.path 需要非空字符串，收到 %r" % (key, path))
    n = val.get(extra)
    if extra == "contains":
        if (not isinstance(n, (list, tuple)) or not n
                or not all(isinstance(v, str) and v for v in n)):
            raise _accept_error(sid, "%s.contains 需要非空的字符串列表，收到 %r"
                                       % (key, n))
    else:
        if not isinstance(n, int) or isinstance(n, bool) or n < 0:
            raise _accept_error(sid, "%s.min_bytes 需要非负整数，收到 %r" % (key, n))
    return path


def _accept_refs(path_val: Any) -> List[str]:
    """抽出路径里 `${...}` 的**顶层键**（`${a.b.c}` → `a`）。"""
    text = str(path_val)
    refs, cursor = [], 0
    while (start := text.find("${", cursor)) >= 0:
        end = text.find("}", start + 2)
        if end < 0:
            break
        if end > start + 2:
            refs.append(text[start + 2:end].strip().split(".")[0])
        cursor = end + 1
    return refs


def _check_accept_paths(step: Dict[str, Any], sid: str, spec: Dict[str, Any],
                        param_names: Set[str]) -> None:
    """`file_*` 条件里的 `${...}` 必须引用**真能展开**的东西。

    ## 为什么必须拦
    `_resolve` 展开失败时返回 `UNRESOLVED_MARK`（`«未解析:xxx»`），
    那个字符串当路径去 `is_file()` **永远不存在** ⇒ 验收**永远 failed**。
    而用户看到的只是「⚠️ 1 步未通过验收」，压根不知道是自己把参数名写错了。

    这就是「加了一条让用户正常跑也会红的验收」—— 比不加更坏。

    合法引用只有两种：模板 `params` 的键，或 `${steps.X.result}`（步骤结果）。
    """
    for key, path_val in (("file_exists", spec.get("file_exists")),
                          ("file_min_bytes", (spec.get("file_min_bytes") or {}).get("path")),
                          ("file_contains", (spec.get("file_contains") or {}).get("path"))):
        if not isinstance(path_val, str):
            continue
        for top in _accept_refs(path_val):
            if top == "steps":
                continue
            if top not in param_names:
                raise _accept_error(
                    sid,
                    "%s 的路径里引用了 ${%s}，但模板 params 里没有这个参数"
                    "（可用：%s；或引用 ${steps.X.result}）。"
                    "展开失败会变成 «未解析:%s» 这样的路径，"
                    "文件永远不存在 ⇒ 验收永远判不过。"
                    % (key, top,
                       "、".join(sorted(param_names)) or "（该模板没有声明任何参数）",
                       top))


def check_accept_spec(step: Dict[str, Any],
                      param_names: Optional[Set[str]] = None) -> None:
    """加载期校验 `accept` 块。**未知条件名 / 类型错 / 引用不存在的参数
    一律显式失败**。"""
    spec = step.get("accept")
    if spec is None:
        return
    sid = step.get("id", "<无 id>")
    if not isinstance(spec, dict):
        raise _accept_error(sid, "accept 必须是一个 mapping（条件名 → 参数），"
                                  "收到 %s" % type(spec).__name__)
    for key, val in spec.items():
        if key not in ACCEPT_CONDITIONS:
            raise _accept_error(
                sid, "未知条件 %r。本引擎只支持 %s。"
                     % (key, "、".join(sorted(ACCEPT_CONDITIONS))))
        if key in ("output_contains", "file_exists"):
            if not isinstance(val, str) or not val.strip():
                raise _accept_error(sid, "%s 需要非空字符串，收到 %r" % (key, val))
        elif key == "output_matches":
            if not isinstance(val, str) or not val.strip():
                raise _accept_error(sid, "%s 需要非空正则，收到 %r" % (key, val))
            try:
                re.compile(val)
            except re.error as e:
                raise _accept_error(sid, "output_matches 不是合法正则：%s" % e)
        elif key == "output_min_chars":
            if not isinstance(val, int) or isinstance(val, bool) or val < 0:
                raise _accept_error(sid, "%s 需要非负整数，收到 %r" % (key, val))
        elif key == "output_lacks":
            # ⚠ 加载期就拒错，不能等求值：空列表会让这一步变成
            #   「一个永远通过的条件」—— 而「永远通过」与「没验收」
            #   在界面上长得一样，正是本项目在治的病。
            try:
                _lacks_marks(val)
            except ValueError as e:
                raise _accept_error(sid, str(e))
        elif key == "file_min_bytes":
            _check_file_cond(step, sid, key, val, "min_bytes")
        elif key == "file_contains":
            _check_file_cond(step, sid, key, val, "contains")
    if param_names is not None:
        _check_accept_paths(step, sid, spec, param_names)


def _as_text(value: Any) -> str:
    """步骤结果 → 可匹配的文本。

    非字符串走 JSON / repr，**绝不静默变成空串** —— 空串会让
    `output_contains` 永远「通过」，那比不验收更坏。
    """
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (dict, list, tuple)):
        try:
            return json.dumps(value, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            return str(value)
    return str(value)


def evaluate_acceptance(spec: Optional[Dict[str, Any]], result: Any,
                        ctx: Optional[Dict[str, Any]] = None,
                        base_dir: Optional[Path] = None,
                        ) -> Tuple[str, str]:
    """求值一个 `accept` 块。返回 `(verdict, detail)`。

    `verdict` ∈ `passed` / `failed` / `not_declared`。

    **没有异常出口**：验收器自己坏掉（路径不可读、正则炸了）也返回
    `failed` 并说清原因。抛出去会让整条 run 挂成 `failed`，
    而「验收器坏了」和「这一步没达标」是两回事，混起来会让人查错方向。

    纯函数：只读传入的 result 与磁盘，不修改 ctx。
    """
    if not spec:
        return "not_declared", ""
    ctx = ctx or {}
    text = _as_text(result)
    failures: List[str] = []

    def _locate(raw: Any) -> Tuple[Optional[Path], List[str]]:
        """在**两个基准**下找产物，返回 `(命中的路径, 试过的路径列表)`。

        为什么两个：产物落盘有两个互不相同、且都不该由我拍板统一的地方 ——
          · `base_dir`（引擎的 outputs_dir，`workflow_runs/<run>/`）
          · 当前工作目录（skill 自己写的相对路径落在这里）
        模板里写 `./repro/bench.png` 时，skill 落在 cwd 那一个，
        验收却只看 base_dir ⇒ 永远判 failed，**而且是假的**。
        两边都试是唯一不撒谎的做法；命中哪个会在 detail 里说清。
        """
        s = str(_resolve(str(raw), ctx)).strip()
        if not s:
            return None, ["（空路径）"]
        p = Path(s).expanduser()
        if p.is_absolute():
            return (p, [s]) if p.exists() else (None, [s])
        tried: List[str] = []
        for cand in ([base_dir / p] if base_dir is not None else []) + [p]:
            s2 = str(cand)
            if s2 not in tried:
                tried.append(s2)
            if cand.exists():
                return cand, tried
        return None, tried

    def _try_text(raw: Any) -> Optional[str]:
        p, _ = _locate(raw)
        if p is None or not p.is_file():
            return None
        try:
            return p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None

    for key in sorted(spec):                    # 排序 ⇒ detail 顺序稳定可比对
        val = spec[key]
        if key == "output_contains":
            if val not in text:
                failures.append("output_contains：输出里没有 %r" % val)
        elif key == "output_matches":
            if not re.search(val, text):
                failures.append("output_matches：输出不匹配 /%s/" % val)
        elif key == "output_min_chars":
            n = len(text)
            if n < val:
                failures.append("output_min_chars：输出 %d 字符 < 要求 %d" % (n, val))
        elif key == "output_lacks":
            # 语义：**全部**标记都不得出现，任一命中即不达标。
            # detail 要说清命中的是哪一个 —— 用户看到的下一句是「上游哪一步
            # 没产出」，不告诉他命中哪个标记等于让他自己猜。
            try:
                marks = _lacks_marks(val)
            except ValueError:
                # 加载期已拦过；真走到这里说明 spec 是绕过校验直接送进来的
                # （测试或第三方调用）。不静默放过 —— 静默放过等于
                # 「永远通过」，和没验收一样。
                failures.append("output_lacks：参数不合法 %r" % (val,))
            else:
                for mk in marks:
                    if mk in text:
                        # ⚠ 不在这里**编造**失败原因：同一条件名可能被拿去挡
                        #   业务词（`未复现`）也可能被拿去挡占位符（`«未解析:`），
                        #   引擎不知道模板作者的意图。说「多半是上游没产出」
                        #   在第二种场景对、在第一种场景就是误导。
                        #   只如实报「命中了哪个标记」，原因交给模板注释。
                        failures.append(
                            "output_lacks：输出里出现了禁止的子串 %r" % (mk,))
        elif key == "file_exists":
            p, tried = _locate(val)
            if p is None or not p.is_file():
                failures.append("file_exists：都找不到 %r，试过 %s"
                                % (val, "、".join(tried)))
        elif key == "file_min_bytes":
            p, tried = _locate(val["path"])
            if p is None or not p.is_file():
                failures.append("file_min_bytes：都找不到 %r，试过 %s"
                                % (val["path"], "、".join(tried)))
            else:
                try:
                    n = p.stat().st_size
                except OSError as e:
                    failures.append("file_min_bytes：读 %s 失败（%s）"
                                    % (val["path"], type(e).__name__))
                else:
                    if n < val["min_bytes"]:
                        failures.append("file_min_bytes：%s 只有 %d 字节 < 要求 %d"
                                        % (p, n, val["min_bytes"]))
        elif key == "file_contains":
            body = _try_text(val["path"])
            if body is None:
                _, tried = _locate(val["path"])
                failures.append("file_contains：读不到 %r，试过 %s"
                                % (val["path"], "、".join(tried)))
            else:
                for needle in val["contains"]:
                    if needle not in body:
                        failures.append("file_contains：%s 里没有 %r"
                                        % (val["path"], needle))

    if failures:
        return "failed", "；".join(failures)
    return "passed", ""


# ────────── 加载与校验 ──────────

def load_workflow(path: str) -> Dict[str, Any]:
    spec = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    return validate_workflow_definition(spec)


def validate_workflow_definition(spec: Dict[str, Any]) -> Dict[str, Any]:
    """文件加载和用户编辑共用执行契约；只校验，不执行任何节点。"""
    if not isinstance(spec, dict):
        raise ValueError("工作流 YAML 必须是 mapping")
    # 兼容 "steps"(旧)和 "nodes"(新)两种 key
    steps = spec.get("steps") or spec.get("nodes")
    if not steps:
        raise ValueError("工作流 YAML 缺 steps/nodes")
    spec["steps"] = steps
    ids = [s["id"] for s in steps]
    if len(ids) != len(set(ids)):
        raise ValueError("step id 重复")
    # ── step 类型在**加载期**校验，不留到执行期 ──
    #
    # ⚠ 2026-10-01 实测：`type: branch` 一路跑到主循环才炸
    #   `ValueError: 未知 step 类型: branch`。写这个错的人会以为是
    #   自己打错字了，而真相比那更糟 ——
    #   `workflows/schema.py` 的 NodeDefinition 白纸黑字写着
    #   `type: str = "skill"   # skill/prompt/human/branch/loop`，
    #   还有配套的 `condition` 字段，**声明支持、零实现**。
    #   与 on_error: fallback 同一族（声明+校验都做了，执行侧是空的）。
    #
    # 为什么在加载期拦：跑到一半才失败意味着**前面的步骤已经执行过了**
    # （可能已经花了 LLM 的钱、写了文件、发过 bridge 消息），
    # 而整条 run 因为后面一个语法级问题作废。
    #
    # 为什么不说「未知类型」：那把责任推给用户的拼写。
    # 实话说「本引擎没实现」，用户才知道该改模板还是该等实现。
    for s in steps:
        t = s.get("type") or ("skill" if "skill" in s
                              else ("prompt" if "prompt" in s else "human"))
        if "approval_timeout_seconds" in s:
            timeout = s["approval_timeout_seconds"]
            if t != "human" or type(timeout) is not int or not 1 <= timeout <= 86400:
                raise ValueError("approval_timeout_seconds 仅限 human 节点的 1 至 86400 整数秒")
        if "approval_requirements" in s:
            _validate_approval_requirements(t, s["approval_requirements"], s.get("params", {}))
        if t not in _IMPLEMENTED_STEP_TYPES:
            raise ValueError(
                "step %s 的 type=%r **本引擎尚未实现**（当前只支持 %s）。"
                "注意：workflows/schema.py 的 NodeDefinition 注释里"
                "列的是 skill/prompt/human/branch/loop，但 branch 与 loop "
                "一直只有声明没有实现、agent 又没被列进去（method_contrast "
                "的 verify 步就在用）—— 那份注释两头都对不上代码，"
                "不是你写错了。"
                % (s.get("id", "<无 id>"), t,
                   "、".join(sorted(_IMPLEMENTED_STEP_TYPES))))
    for s in steps:
        for dep in s.get("depends_on", []):
            if dep not in ids:
                raise ValueError("step %s 依赖不存在的 %s" % (s["id"], dep))
    # ── `condition` 在**加载期**拒绝，与上面那个 `type` 检查同一位置 ──
    #
    # ⚠ 2026-10-02 补。现状（修复前）：`condition` 被
    #   `WorkflowParser` 解析进 `NodeDefinition`、`to_dict()` 也照写回去，
    #   但 `run_workflow` **从不读它** ⇒ 模板作者写了条件、看到 run 报 ok，
    #   **以为条件生效了**。静默忽略比不支持更糟。
    #
    # 为什么放加载期而不是运行期：理由与上面 `type` 那段**逐字相同** ——
    # 跑到一半才失败意味着**前面的步骤已经执行过了**（花了 LLM 的钱、
    # 写了文件、发过 bridge 消息），而整条 run 因为后面一个声明级问题作废。
    #
    # 为什么放引擎而不是 `WorkflowParser`：本仓有两条解析路径 ——
    #   `WorkflowParser`（YAML → NodeDefinition，测试
    #   `test_parse_dict_node_condition` 断言 condition 被解析保留）
    #   与这里的 `run_workflow` 原始 dict 校验。
    #   解析器保留字段是对的（照 `on_error` 的范式：解析期接受），
    #   但**引擎不消费**它就必须响亮。把拒绝放在引擎，既守住了
    #   「声明了却静默忽略」这条，又没有砍掉解析器的能力。
    #
    # 为什么现在只拒绝而不顺手接线：`workflows/branching.py` 里
    # `BranchCondition` / `BranchRouter` / `ConditionalNode` **已经实现
    # 并且有测试**（它们至今是孤儿模块，零生产调用方）。缺的只是「接上」，
    # 而接上要先定三件事：条件为假时这一步算 skipped 还是 failed？
    # 被跳过步骤的 `${steps.x.result}` 指向什么？
    # 依赖它而同样该跳过的步骤怎么级联？—— 与 `on_error: fallback`
    # 当年停在同一个地方（见下面 on_error 未实现策略那段）。
    for s in steps:
        if s.get("condition"):
            raise ValueError(
                "step %s 用了 `condition`，但本引擎**尚未实现条件求值**"
                "（声明在 workflows/schema.py 的 NodeDefinition，执行侧是空的）。"
                "它此前被**静默忽略** —— 你写了条件、run 报 ok，条件其实没生效。"
                "已实现且有测试的条件原语在 workflows/branching.py"
                "（BranchCondition / BranchRouter / ConditionalNode），"
                "接上需要先定「条件为假时算 skipped 还是 failed」"
                "以及被跳过步骤的产出如何被下游引用。"
                % s.get("id", "<无 id>"))
    # ── `accept` 同样在**加载期**校验（2026-10-03）──
    #
    # 放这里而不是 `run_workflow` 内部：`load_workflow` 是所有执行路径的
    # 公共入口，`run_workflow` / 模板列表 / 任何将来的入口都会经过它。
    #
    # 为什么未知条件名必须报错而不是忽略：条件名打错字时若静默跳过，
    # 那这一步就变成「没验收」，而界面上「没验收」和「验收通过」
    # **长得一模一样** —— 引擎会亲手造出一个它自己正在治的假绿灯。
    for s in steps:
        check_accept_spec(s, set((spec.get("params") or {}).keys()))
    return spec


# ────────── 执行序（稳定拓扑排序）──────────
#
# 缺陷（修复前）：run_workflow 直接 `for step_spec in spec["steps"]`，
# **按 YAML 里的物理顺序跑，完全不看 depends_on**。后果是把依赖倒着写时
# 引擎不报错、也不按依赖跑，而是静默按文件顺序跑 —— 依赖下游结果的步骤先跑，
# 拿到 None / 占位符照样往下走，最后产出一份"看着全绿、实则全错"的结果。
# 这比直接报错危险得多。
#
# 这里用 Kahn 算法：每轮从"就绪"节点里挑 **YAML 下标最小** 的那个
# （heapq + 下标做 key），因此同层节点的相对顺序 == 文件里的相对顺序。
# 稳定很重要：拓扑排序在同层本可以任意排，那会让同样的输入两次跑出
# 不同顺序，调试时完全没法复现。
#
# 注意 run_workflow 是独立入口（load_workflow 不做环检测，schema.validate_workflow
# 走的是另一条路），所以这里必须自己挡环：宁可明确报错，也不能死循环或静默乱跑。

def _find_cycle_path(steps: List[Dict[str, Any]], remaining: List[str]) -> List[str]:
    """在未排完的子图里找一条真实的环路径（仅用于把错误信息写清楚）。"""
    deps = {s["id"]: [d for d in (s.get("depends_on") or []) if d in set(remaining)]
            for s in steps if s["id"] in set(remaining)}
    path: List[str] = []
    seen: set = set()

    def walk(node: str) -> bool:
        if node in path:                       # 回到栈上的节点 = 找到环
            return True
        if node in seen:
            return False
        seen.add(node)
        path.append(node)
        for dep in deps.get(node, []):
            if walk(dep):
                return True
        path.pop()
        return False

    for sid in remaining:
        if walk(sid):
            loop = path[path.index(sid):]
            return loop + [sid]               # 收尾重复起点，读起来是 a -> b -> a
    return list(remaining)


def _topo_order(steps: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """按 depends_on 排序，返回 step_spec 列表（同层保持 YAML 相对顺序）。

    非法依赖（指向不存在的节点）与环都抛 ValueError —— 显式失败，
    绝不退化成"当作没有依赖"继续跑。
    """
    if not steps:
        return []
    # id 唯一性由 load_workflow 保证，这里只做防御：重复 id 无法定义执行序
    ids = [s["id"] for s in steps]
    if len(ids) != len(set(ids)):
        raise ValueError("step id 重复: %s" % ids)
    pos = {sid: i for i, sid in enumerate(ids)}
    known = set(ids)

    # 收集依赖边。depends_on 写重复（[a, a]）等价于一条边，不能重复计入入度，
    # 否则那个节点永远等不到就绪，会被误报成环。
    deps: Dict[str, List[str]] = {}
    for s in steps:
        uniq: List[str] = []
        for dep in s.get("depends_on") or []:
            if dep not in known:
                raise ValueError("step %s 依赖不存在的 %s" % (s["id"], dep))
            if dep not in uniq:
                uniq.append(dep)
        deps[s["id"]] = uniq

    # 边方向：执行时 dep 必须先跑 → 被依赖者( dep )指向 依赖者( s )。
    indeg = {sid: len(deps[sid]) for sid in ids}
    dependents: Dict[str, List[str]] = {sid: [] for sid in ids}
    for s in steps:
        for dep in deps[s["id"]]:
            dependents[dep].append(s["id"])

    # 就绪堆按 YAML 下标排序 → 稳定；同层谁先跑只由文件里的相对位置决定
    ready: List[Tuple[int, str]] = [(pos[sid], sid) for sid in ids if not indeg[sid]]
    heapq.heapify(ready)
    order: List[Dict[str, Any]] = []
    by_id = {s["id"]: s for s in steps}
    while ready:
        _, sid = heapq.heappop(ready)
        order.append(by_id[sid])
        for nxt in dependents[sid]:
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                heapq.heappush(ready, (pos[nxt], nxt))

    if len(order) != len(steps):
        # 剩下的节点全都在环上（卡在环里的和依赖环的），报出真实路径
        remaining = sorted((sid for sid in ids if indeg[sid] > 0), key=pos.get)
        cycle = _find_cycle_path(steps, remaining)
        raise ValueError("工作流存在循环依赖，无法确定执行顺序: %s" % " -> ".join(cycle))
    return order


# ────────── 变量绑定 ──────────

# 未解析变量的替换标记。刻意**不用**原始的 "${...}"：
# 原样保留看起来像"没匹配到内容"，下游会把它当成一段真实文本
# （2026-10-01 实踩：citation_audit 的 rule_check 收到字面量
#  "${steps.truth.result.title}"，然后报 valid=True「引用核查通过」——
#  上游 truth 步骤被限流跳过了，它实际上什么都没检查）。
#
# 标记要同时满足两点：人一眼看出是「这里本该有值但没有」，
# 下游的规则检查也能把它识别出来。
# 执行侧**真的实现了**的 step 类型。
#
# ⚠ 别和 workflows/schema.py 的 NodeDefinition 注释混为一谈 ——
#   那里写着 `# skill/prompt/human/branch/loop`，但 branch 与 loop
#   一直**只有声明、零实现**（2026-10-01 实测：跑到主循环才炸
#   `未知 step 类型: branch`，而且前面的步骤已经执行过了）。
#   这里是权威清单，load_workflow 拿它做加载期校验。
IMPLEMENTED_STEP_TYPES = frozenset({"skill", "prompt", "human", "bridge", "agent"})
_IMPLEMENTED_STEP_TYPES = IMPLEMENTED_STEP_TYPES   # 内部短名，供上面用


UNRESOLVED_MARK = "«未解析:%s»"


def _none_as_unresolved(path: str,
                        unresolved: Optional[Set[str]]) -> str:
    """解析成功但值是 None —— 当作未解析处理。

    为什么不能让它变成字面量 'null' / 'None'：上游步骤「成功但没产出东西」
    是真实存在的（限流跳过的 truth 步、返回空 dict 的 skill、
    只在失败分支才赋值的 context 键）。字符串化之后它长得像**数据**，
    模型会拿它当内容继续推理，而 warning 也不会点名这件事。

    踩过的两次现场：
      · 内嵌分支 `json.dumps(None)` → 提示词里出现字面量 `null`
      · 整串分支原样返回 None → 拼进列表后渲染成 `[null]`

    两条路径都要判，所以收在这里共用。
    """
    if unresolved is not None:
        unresolved.add(path)
    return UNRESOLVED_MARK % path


def _resolve(value: Any, ctx: Dict[str, Any],
             unresolved: Optional[Set[str]] = None) -> Any:
    """解析 ${param} / ${steps.x.result} 引用。

    unresolved: 收集解析失败的变量路径（就地修改传入的 set）。
    解析失败**不再**静默原样保留 —— 替换成 UNRESOLVED_MARK，
    让「这里没有值」这件事既对人可见、也能被下游规则识别。
    """
    if isinstance(value, str):
        def repl(m):
            path = m.group(1).strip()
            cur: Any = ctx
            for part in path.split("."):
                if isinstance(cur, dict) and part in cur:
                    cur = cur[part]
                else:
                    if unresolved is not None:
                        unresolved.add(path)
                    return UNRESOLVED_MARK % path
            if cur is None:
                return _none_as_unresolved(path, unresolved)
            return cur if isinstance(cur, str) else json.dumps(cur, ensure_ascii=False, default=str)
        # 整串就是一个变量 → 保留原类型
        whole = _VAR_RE.fullmatch(value.strip())
        if whole:
            path = whole.group(1).strip()
            cur = ctx
            for part in path.split("."):
                if isinstance(cur, dict) and part in cur:
                    cur = cur[part]
                else:
                    if unresolved is not None:
                        unresolved.add(path)
                    return UNRESOLVED_MARK % path
            if cur is None:
                return _none_as_unresolved(path, unresolved)
            return cur
        return _VAR_RE.sub(repl, value)
    if isinstance(value, dict):
        return {k: _resolve(v, ctx, unresolved) for k, v in value.items()}
    if isinstance(value, list):
        return [_resolve(v, ctx, unresolved) for v in value]
    return value


def _validate_approval_requirements(kind, requirements, params):
    from workflows.values import MAX_TEXT_CHARS

    if (kind != "human" or not isinstance(requirements, dict)
            or set(requirements) - {"summary_max_chars", "allowed_values"}):
        raise ValueError("approval_requirements 仅限 human 节点的 summary_max_chars 和 allowed_values")
    limit = requirements.get("summary_max_chars")
    if (type(limit) is not int or not 1 <= limit <= MAX_TEXT_CHARS
            or not isinstance(params, dict) or "decision_summary" not in params):
        raise ValueError("人工确认须提供 decision_summary 和有效的 summary_max_chars")
    allowed = requirements.get("allowed_values", {})
    if not isinstance(allowed, dict) or any(
        key not in params or not isinstance(values, list) or not values for key, values in allowed.items()
    ):
        raise ValueError("allowed_values 须引用人工确认参数并为其提供非空许可值列表")


def _approval_block_reason(requirements, resolved, preview, truncated):
    params = resolved["params"]
    for key, allowed in requirements.get("allowed_values", {}).items():
        if params[key] not in allowed:
            return f"{key} 未通过审批前置检查，请核对结果并修订后重跑"
    limit = requirements["summary_max_chars"]
    summary = params["decision_summary"]
    if truncated or not isinstance(summary, str) or not summary.strip() or len(summary) > limit:
        return f"决定简报须完整且不超过 {limit} 字符，请修订后重跑"
    if preview["state"] != "recorded":
        return "审批预览未完整展示，请修订后重跑"
    return ""


# ────────── Bridge 日志处理器 ──────────

import logging as _logging

_bridge_logger = _logging.getLogger("workflows.bridge")

# ⚠ 2026-10-07 补：进度上报的日志走这里。
#   原来 `on_step` 的 except 分支里写的是裸 `logger.warning(...)` ——
#   而本模块**没有** `logger` 这个名字 ⇒ 回调真抛异常时，
#   except 块自己先炸一个 NameError 出去，
#   「回调不得抛穿」这条保证反而**由它自己打破**。
#   ⇒ 判据 `tests/workflows/test_run_progress_channel.py::
#      test_回调抛异常不会打断run` 当场抓到（第一次跑就红）。
_run_logger = _logging.getLogger("workflows.run")


def _make_bridge_log_handler(step_id: str) -> Callable:
    """生成 BridgeMessage 处理器：打印到 stdout + 记录日志。"""
    def handler(msg: "BridgeMessage") -> None:
        print("[workflows.bridge][%s] %s -> %s: %s" % (
            step_id, msg.source, msg.target, msg.content[:80]))
        _bridge_logger.info(
            "step=%s source=%s target=%s type=%s content=%s",
            step_id, msg.source, msg.target, msg.type.value, msg.content[:100],
        )
    return handler


# ────────── 执行 ──────────

def _execute_workflow(path: str, params: Dict[str, Any] | None = None,
                 registry=None, llm=None,
                 on_human_step: Optional[Callable[[str, Dict], bool]] = None,
                 hub: Optional[Any] = None,
                 outputs_dir: Optional[str] = None,
                 on_step: Optional[Callable[[WorkflowRun], None]] = None,
                 run_control=None,
                 capture_values: bool = False,
                 research_background=None,
                 report_material=None,
                 ) -> WorkflowRun:
    """执行工作流。

    registry: core.contracts.RegistryLike（执行 skill 步骤）
    llm: core.contracts.LLMLike（执行 prompt 步骤）
    on_human_step: 人类确认回调（step.type == "human" 时调用，返回 False 则中止）
    hub: agents.bridge.MultiBridgeHub（执行 bridge 步骤时广播消息）
    outputs_dir: prompt 步骤产出的落盘目录。不传则用模板的 workdir 参数，
        再不传用数据根下的 workflow_runs/。传空串可显式关闭落盘。
    on_step: 每跑完一步调用一次 `f(run)`。**不抛**（抛了会被吞掉并记日志）。
        用途只有一个：让**阻塞式** run 的调用方能读到进行中状态
        （前端轮询 / 写状态文件）。不给就完全不影响原有行为。

    抛 ValueError：depends_on 指向不存在的 step，或依赖成环（与 load_workflow
    对非法 YAML 的处理一致，都让调用方显式失败而不是静默跑错序）。
    """
    spec = load_workflow(path)
    if report_material is not None:
        reports = [s for s in spec['steps'] if s.get('skill') == 'report_generator' and (s.get('params') or {}).get('action') == 'generate']
        if spec.get('name') != 'experiment_report' or len(reports) != 1:
            raise ValueError('所选文献材料要求实验报告模板包含一个真实报告生成步骤')
    # 拓扑定序 + 成环/悬空依赖的显式失败（load_workflow 只查 id 重复与悬空依赖，不查环）
    ordered_steps = _topo_order(spec["steps"])
    from workflows.parameters import resolve_parameters
    defaults = resolve_parameters(spec.get("params") or {}, params)
    from workflows.values import ValueRecorder
    values = ValueRecorder(defaults, spec) if capture_values else None

    run = WorkflowRun(name=spec.get("name", Path(path).stem), params=defaults)
    run._value_recorder = values
    run.status = "running"
    run.started_at = datetime.now().isoformat(timespec="seconds")
    t0 = time.time()

    # 产出目录。outputs_dir == "" 表示显式关闭（测试/批量跑时用得上）。
    out_dir: Optional[Path] = None
    if outputs_dir != "":
        out_dir = _resolve_outputs_dir(run.name, defaults, outputs_dir)

    ctx: Dict[str, Any] = dict(defaults)
    ctx["steps"] = {}
    had_skipped = False
    had_partial = False
    truncated_prompts: Set[str] = set()
    # 让整条 run 停下来的那个步骤 id。失败后**不再执行**任何步骤，
    # 但循环要继续走完 —— 只为了给剩下的步骤标一个说得清的终态。
    halted_by: Optional[str] = None

    # 预登记全部步骤（pending）——失败中断后运行记录仍完整可审计。
    # run.steps 也按**执行序**排，前端画进度条时顺序即真实跑法。
    step_runs = {s["id"]: StepRun(id=s["id"],
                                  accept_declared=bool(s.get("accept")))
                  for s in spec["steps"]}
    run.steps = [step_runs[s["id"]] for s in ordered_steps]
    if research_background:
        for sr in run.steps:
            sr.research_context = research_background.status()
    def generation_context(sr):
        def publish_context():
            if on_step:
                try:
                    on_step(run)
                except Exception as exc:
                    _run_logger.warning('科研背景状态回调失败: %s', type(exc).__name__)
        return research_background.bind_step(sr, publish_context)

    def generation_client(sr, client):
        if research_background:
            return generation_context(sr).bind(client)
        from core.model_context import scoped_client
        return scoped_client(client)
    if values:
        for sr in run.steps:
            sr.values = {"state": "not_executed"}

    for step_spec in ordered_steps:
        sr = step_runs[step_spec["id"]]

        # 三种「不执行本步骤」要分开说，合并的话原因就全丢了：
        #
        # ① halted_by —— 整条 run 已经因为前面某步失败而停下。
        #    这条以前是 `break` 之后的受害者：循环直接退出，
        #    剩下的步骤永远停在 `pending`（预登记时就写好的初始值），
        #    没有 error、没有 warning。实测 p8 模板里 a 失败之后
        #    b/c/d 三步全是 pending —— 模型读到这份运行记录，
        #    **分不清「还没轮到」和「永远不会轮到」**。
        #    独立步骤（不依赖任何东西）同样停在 pending，
        #    但它本来是完全有资格跑的。
        # ② blocked —— 依赖的步骤失败（on_error=fallback 已兜底的除外）。
        # ③ 正常执行。
        if halted_by is not None:
            sr.status = "skipped"
            sr.error = ("工作流在「%s」失败后已停止，本步骤未执行"
                        "（不是出错，是不会轮到它）" % halted_by)
            had_skipped = True
            continue

        blocked = any((run.step(d).status in ("failed",) if run.step(d) else True)
                      for d in step_spec.get("depends_on", []))
        if blocked:
            sr.status = "skipped"
            sr.error = "依赖步骤失败"
            continue

        if run_control is not None and not run_control.begin_step(sr.id):
            sr.status = "skipped"
            sr.error = "应用退出，本步骤未执行" if run_control.stop_reason == "shutdown" else "用户请求停止，本步骤未执行"
            had_skipped = True
            continue

        sr.status = "running"
        sr.started_at = datetime.now().isoformat(timespec="seconds")
        st = time.time()
        # bridge 步骤的投递判定结果（try 外可见，try 后的状态判定要用）
        bridge_verdict: Optional[Tuple[str, str]] = None
        bridge_requested: Any = None
        bridge_available: List[str] = []
        # 解析不了的 ${...} 要记成 warning：它意味着这一步拿到的是
        # 标记而不是真数据，上游多半挂了。用例里不记的话，界面和模型
        # 都会以为这一步正常跑完了。
        _unresolved: Set[str] = set()
        try:
            sresolved = _resolve(step_spec, ctx, _unresolved)
            if values:
                sr.values = {"state": "recorded", "inputs": values.snapshot(sresolved)}
            if _unresolved:
                sr.warning = ("模板变量未解析（上游步骤可能失败或被跳过）：%s"
                              % "、".join(sorted(_unresolved)))
            step_type = step_spec.get("type", "skill" if "skill" in step_spec
                                      else ("prompt" if "prompt" in step_spec else "human"))

            if step_type == "skill":
                if registry is None:
                    raise RuntimeError("skill 步骤需要 registry")
                kwargs = sresolved.get("params") or {}
                if research_background and sresolved['skill'] == 'paper_review':
                    # 只给已知生成技能作用域；搜索改写和规则核查不借背景当证据。
                    from core.model_context import use_model_context
                    client_context = generation_context(sr)
                    with use_model_context(client_context):
                        sr.result = registry.call(sresolved['skill'], **kwargs)
                else:
                    sr.result = registry.call(sresolved["skill"], **kwargs)
                if report_material is not None and sresolved['skill'] == 'report_generator':
                    from workflows.report_materials import attach
                    sr.result = attach(sr.result, report_material, research_background.value['id'])
                    if isinstance(sr.result, dict):
                        sr.task_literature = sr.result.get('task_literature')
            elif step_type == "prompt":
                if llm is None:
                    raise RuntimeError("prompt 步骤需要 llm")
                # 鸭子类型协议：llm 主动声明「我不是真模型，我的输出不算产出」。
                #
                # 背景（2026-10-01 实测）：chat 链路在没有配 LLM 时用
                # app/backend/workflows_api.py 的 _DegradableLLM
                # 顶替（`llm=_llm() or _DegradableLLM(...)`）。旧实现让它的
                # chat() 返回一段降级话术当作模型输出，于是
                #   步骤 ok · run ok · warning 空 · 那段话被写进 outline.md
                # 整条 run 界面上全绿，而真正的产出一步都没做。
                #
                # 这里是**通用协议**而不是对某个类的 isinstance 检查 ——
                # 引擎不该知道 app 层的替身类叫什么；任何「我只是占位符」
                # 的 llm 只要设 degraded=True，就会被这样对待。
                if getattr(llm, "degraded", False):
                    reason = (getattr(llm, "_reason", "") or "").strip()
                    sr.result = None
                    raise _ResultError(
                        "没有可用的 LLM，这一步没能生成任何内容%s"
                        % ("（%s）" % reason if reason else ""))
                prompt = sresolved.get("prompt", "")
                sr.result, trunc = _llm_prompt(
                    generation_client(sr, llm), "你是工作流执行器。", prompt,
                    reasoning_effort=sresolved.get("reasoning_effort"), thinking=sresolved.get("thinking"),
                )
                # ⚠ max_tokens 是硬上限，撞上它产出就是**残篇**，可正文看起来
                #   是一整段。2026-10-01 实测 6 个模板里 3 个的 prompt 步骤
                #   被砍在半个词上，run 仍报 ok、.md 已落盘、模型还在回复里
                #   说"已成功"。语义是 partial 不是 failed（产出确实存在，
                #   只是残缺）→ 只记 warning，run 由统一的 had_partial 落 partial。
                #   warning 走追加，不覆盖上面「${...} 未解析」那条。
                notice = ""
                if trunc.get("truncated"):
                    truncated_prompts.add(sr.id)
                    _append_warning(sr, _truncation_warning(trunc))
                    notice = _truncation_notice(trunc)
                # 「模型一个字都没吐」也要说出来 —— 空串 / 纯空白 / None
                # 三种以前全记 **ok**，run 也报 ok，warning 为空。
                # 后果不只是状态好看：下游 `${steps.x.result}` 拿到的是
                # **空字符串且零提示**，下一个步骤拿着「什么都没有」继续生成。
                # （落盘那侧本来就有 `.strip()` 守卫，不会写出几乎空白的 .md
                #   —— 但步骤状态仍在撒谎。）
                #
                # ⚠ 判 failed 的前提是**没被截断**。`chat_full` 返回
                #   `{"truncated": True}` 却没有 `text` 键，是真实场景：
                #   提示词一上来就撞满 max_tokens，一个字都没吐出来。
                #   那种情况下更具体的真相是「被截断」而不是「没有返回」，
                #   所以截断信号优先 —— 上面已经记了截断 warning，
                #   这里不再把它改写成 failed（那会丢掉更有用的信息）。
                # 判 failed 而不是 partial：产出**不存在**，不是不完整。
                # 写了 on_error: skip 的模板会优雅降级成 skipped。
                if (not (isinstance(sr.result, str) and sr.result.strip())
                        and not trunc.get("truncated")):
                    _shape = type(sr.result).__name__
                    sr.result = None
                    raise _ResultError(
                        "模型没有返回任何内容（拿到的是 %s）——"
                        "这一步什么都没产出，不能记成成功" % _shape)
                # 产出落盘。这一步的产物是研究者真正要的交付物
                # （综述骨架 / 四维拆解 / 方法对比），不能只活在内存里
                # 等着被上下文预算砍掉一半。
                # ⚠ 告警行只进文件内容，**不污染 sr.result** —— 下游步骤要
                #   引用 ${steps.x.result}，把告警混进去会跟着流到下一份交付物。
                if out_dir is not None and isinstance(sr.result, str) and sr.result.strip():
                    path, save_err = _save_step_output(
                        run.name, step_spec["id"], sr.result, defaults,
                        out_dir, notice=notice)
                    if path:
                        sr.output_path = path
                    elif save_err:
                        # 产出没存下来。整条 run 仍然可以成功（工作流本身
                        # 跑出了宝贵结果），但**必须**点名 ——
                        # 2026-10-01 实测：旧代码这里什么都不记，
                        # run 报 ok、界面全绿，用户永远拿不到这份交付物。
                        _append_warning(sr, _save_failure_warning(save_err))
            elif step_type == "human":
                interactive = run_control is not None and getattr(run_control, "interactive_human", False)
                requirements = step_spec.get("approval_requirements")
                if (interactive or requirements) and _unresolved:
                    sr.human_decision = {"state": "unavailable", "reason": "人工确认输入含未解析变量"}
                    raise _HumanDecisionError("人工确认输入含未解析变量，不能放行后续节点")
                if interactive or requirements:
                    preview = ValueRecorder(defaults, spec).snapshot(sresolved)
                if requirements:
                    reason = _approval_block_reason(requirements, sresolved, preview,
                                                    truncated_prompts.intersection(step_spec.get("depends_on", [])))
                    if reason:
                        if not interactive:
                            sr.human_decision = {"state": "unavailable", "reason": reason}
                            raise _HumanDecisionError(reason)
                        preview["blocked_reason"] = reason
                        if "value" in preview:
                            preview["value"] = {"approval_blocked": reason, **preview["value"]}
                if interactive:
                    def waiting(metadata):
                        sr.human_decision = metadata
                        if on_step is not None:
                            on_step(run)
                    try:
                        sr.human_decision = run_control.wait_for_approval(sr.id, preview,
                            step_spec.get("approval_timeout_seconds", 1800), waiting)
                    except Exception as exc:
                        sr.human_decision = {"state": "unavailable"}
                        raise _HumanDecisionError("人工确认等待失败，不能放行后续节点") from exc
                    state = sr.human_decision["state"]
                    approved = state == "approved"
                    if state in ("stopped", "interrupted"):
                        sr.result = {"approved": False}
                        sr.status = "skipped"
                        sr.error = "应用退出，人工确认中断" if state == "interrupted" else "用户请求停止，人工确认未完成"
                        had_skipped = True
                        continue
                else:
                    if on_human_step is None:
                        raise RuntimeError("human 步骤需要 on_human_step 回调")
                    approved = on_human_step(step_spec["id"], sresolved)
                sr.result = {"approved": bool(approved)}
                if not approved:
                    if interactive:
                        reason = {"rejected": "用户拒绝人工确认", "expired": "人工确认已过期"}.get(state,
                            sr.human_decision.get("reason", "人工确认不可用"))
                        raise _HumanDecisionError(reason)
                    raise _HumanDecisionError("用户拒绝")
            elif step_type == "bridge":
                if hub is None:
                    raise RuntimeError("bridge 步骤需要 hub (MultiBridgeHub)")
                msg_type_str = sresolved.get("message_type", "notification")
                try:
                    msg_type = MessageType(msg_type_str)
                except ValueError:
                    msg_type = MessageType.NOTIFICATION

                content = sresolved.get("content", "")
                priority = sresolved.get("priority", "normal")

                msg = BridgeMessage(
                    id=uuid.uuid4().hex[:16],
                    source="workflow",
                    target=sresolved.get("target", "broadcast"),
                    type=msg_type,
                    content=str(content),
                    metadata={
                        "step_id": step_spec["id"],
                        "workflow_name": run.name,
                        "priority": priority,
                        "target_platforms": sresolved.get("target_platforms"),
                    },
                )

                # 注册默认处理器（打印 + 日志）到 hub
                _log_handler = _make_bridge_log_handler(step_spec["id"])
                try:
                    hub.subscribe(msg.id, _log_handler)
                except AttributeError:
                    # hub 不支持 subscribe 时静默跳过
                    pass

                # 多平台过滤：若指定了 target_platforms，仅保留对应 transport
                transports = list(hub.transports)
                bridge_available = [str(getattr(t, "source", "")) for t in transports]
                target_platforms = sresolved.get("target_platforms")
                bridge_requested = target_platforms
                filtered = bool(target_platforms and transports)
                if filtered:
                    transports = [t for t in transports
                                  if getattr(t, "source", None) in target_platforms]

                # 构造临时 hub 用于过滤后的广播。
                # ⚠ 过滤后为空时**不能**退回原 hub —— 那样会把消息发给用户用
                # target_platforms 明确排除掉的平台，过滤等于失效。空列表就
                # 真的不投，交给下面的三态判定如实报出来。
                # 没写 target_platforms 时才沿用原 hub，保留自定义 broadcast 实现。
                filtered_hub = (MultiBridgeHub(transports=transports) if filtered
                                else hub)
                sr.result = asyncio.run(filtered_hub.broadcast(msg))
                bridge_verdict = _classify_bridge_delivery(
                    sr.result, requested=bridge_requested,
                    available=bridge_available)
            elif step_type == "agent":
                # agent 步骤：调用 agent_runner
                from workflows.agent_runner import run_agent
                agent_name = sresolved.get("agent")
                if not agent_name:
                    raise ValueError("agent 步骤需要指定 agent 字段")
                task = sresolved.get("task", "")
                # 构建 ctx：合并全局 ctx 和当前步骤的 depends_on 结果
                agent_ctx = dict(ctx)
                # 把依赖步骤的结果合并进来
                for dep_id in step_spec.get("depends_on", []):
                    dep_result = ctx.get("steps", {}).get(dep_id, {}).get("result")
                    if dep_result is not None:
                        # 支持直接引用 ${steps.search.result}
                        agent_ctx[f"step_{dep_id}_result"] = dep_result
                # 生成 agent 才接模型背景；确定性规则不把背景当检查证据。
                client = generation_client(sr, llm) if agent_name in ("designer", "feedback") else None
                sr.result = run_agent(agent_name, task, agent_ctx, llm=client,
                                      params=sresolved.get("params"))
                # ── agent 步也要落盘（2026-10-03 实测加的）────────────
                #
                # 起因是一次真跑：`method_contrast` 的 `verify` 步
                # （`type: agent` / `agent: fact_checker`）跑完 `status=ok`，
                # 而产物目录里**只有 contrast.md，没有 verify.md**。
                #
                # 更要命的是它丢掉了什么。`agent_runner.run_agent` 对
                # fact_checker 返回的是这样一句话（实测）：
                #
                #   fact check: 未发现问题。已核查 2 项规则（citations、urls）；
                #   **未核查**：check_numbers（需要 context 外部参照）；…
                #
                # 也就是说**它明确点名了自己没查什么** —— 而那句话只在内存里
                # 转了一圈就随 run 结束消失了。用户看到的是「verify ✅ 跑完了」，
                # 却永远看不到「数字出处这一项没查」。
                #
                # ⇒ 这就是本项目反复治的那一族：结果算出来了、状态是绿的，
                #   但**没有人看到**。与 `agents/` 那 17 个零调用方模块同源，
                #   只是这次伪装成「跑成功的步骤」。
                #
                # 修法与 prompt 步同一套：写 .md + 失败必须点名。
                # 文本结果直接保存；结构化结果只保存显式 markdown 字段。
                # 验收仍读完整结构化结果，不把任意字典强转成报告。
                #
                # ⚠ `notice` 刻意传空串，不复用 prompt 分支的那个局部变量 ——
                #   它只在 prompt 分支里赋值，在这儿读会 UnboundLocalError
                #   （`test_agent_step.py::test_single_agent` 当场抓到）。
                #   agent 的产出（尤其 fact_checker 那句）自带
                #   「已核查 X / 未核查 Y」的前言，再加一行告警只会噪声。
                artifact_text = sr.result.get("markdown") if isinstance(sr.result, dict) else sr.result
                if (out_dir is not None
                        and isinstance(artifact_text, str) and artifact_text.strip()):
                    path, save_err = _save_step_output(
                        run.name, step_spec["id"], artifact_text, defaults,
                        out_dir, notice="")
                    if path:
                        sr.output_path = path
                    elif save_err:
                        _append_warning(sr, _save_failure_warning(save_err))
            else:
                raise ValueError("未知 step 类型: %s" % step_type)

            if values:
                sr.values["output"] = values.snapshot(sr.result)
            # 结果里带 error 不抛异常 ≠ 成功。
            # skill / agent 步骤都走这条：两者的返回值都可能直接是 {"error": ...}。
            # prompt 步骤返回 str、human 返回 {"approved": bool}，不适用，保持原样。
            # bridge 返回 {source: bool}，走下面那条按真实投递结果判定的分支。
            if step_type in ("skill", "agent"):
                state, message = _classify_result(sr.result)
                if state == "failed":
                    # 别把错误文本喂给下游步骤 —— 下游 prompt 步骤拿到
                    # ${steps.x.result} 就会把错误文本当论文列表去"总结"，
                    # 这正是实测里零产出却全绿的那条链。清成 None 后
                    # ${...} 的行为跟真抛异常时完全一致。
                    sr.result = None
                    raise _ResultError(message)
                if state == "partial":
                    # 有产出就不打断：跑都跑完了，记一笔 warning，
                    # run 状态落到 partial，前端别画成全绿。
                    #
                    # ⚠ 必须**追加**不能覆盖（2026-10-01 修）：
                    # 这一步身上可能同时挂着别的独立信号，最典型的是上面
                    # 那条「模板变量未解析」。旧代码写的是 `sr.warning = message`，
                    # 把它整条冲掉 —— 实测 skill 步 params 里引用了上游不存在的键、
                    # 返回值又判 partial 时，最后只剩下 partial 那句，
                    # 「你传的参数引用了一个不存在的字段」**彻底消失**。
                    # 同一步骤的多个独立信号都要看得见
                    # （同 `_append_warning` 的理由：覆盖掉等于把其中一条
                    # 重新变回假绿灯）。
                    _append_warning(sr, message)
                # 技能可以显式返回 markdown 交付物（如 paper_review）；
                # 与 prompt/agent 产物保存到同一边界，历史读取无需重跑模型。
                # 不把任意字典或原始模型输出强转成报告。
                artifact_text = ""
                artifact_params = defaults
                if step_type == "skill" and out_dir is not None and isinstance(sr.result, dict):
                    for field in _SKILL_MARKDOWN_FIELDS:
                        content = sr.result.get(field)
                        if isinstance(content, str) and content.strip():
                            artifact_text = content
                            if field == "manual_markdown" and sresolved["skill"] == "human_eval_kit":
                                # 标注员手册的文件头也须保盲；输入可含真实方法名和私有样本引用。
                                artifact_params = {}
                            break
                if artifact_text:
                    path, save_err = _save_step_output(
                        run.name, step_spec["id"], artifact_text, artifact_params, out_dir)
                    if path:
                        sr.output_path = path
                        if 'report_delivery' in sr.result:
                            try:
                                from core.report_delivery import save_report_bundle
                                sr.bundle_path = save_report_bundle(path, sr.result['report_delivery'])
                                if sr.result.get('task_literature'):
                                    sr.result['task_literature']['state'] = 'saved'
                            except (OSError, ValueError, RuntimeError) as exc:
                                _append_warning(sr, '报告材料包未保存：' + str(exc))
                    elif save_err:
                        _append_warning(sr, _save_failure_warning(save_err))
            elif step_type == "bridge" and bridge_verdict is not None:
                # bridge 步骤：status 必须反映**真实投递结果**，不能只看
                # "有没有抛异常"（broadcast 永远不抛）。三态分开处理：
                state, message = bridge_verdict
                if state == "partial":
                    # 部分平台真的收到了，跑都跑完了 → 记 warning，
                    # 整体 run 落到 partial（前端按 warning 画 ⚠️）。
                    _append_warning(sr, message)
                elif state == "none":
                    # 一条都没发出去。用 skipped 而不是 failed：
                    # 投递失败不该让整条工作流崩掉（后面还有步骤要跑，
                    # 也不能假设每个模板都写了 on_error: skip）；
                    # 但绝不能塌成 ok —— 前端画 ⏭️ 并带上原因，
                    # run 落到 partial，模型被如实告知"没发出去"。
                    sr.status = "skipped"
                    sr.error = message

            # 只有还停在 running 才置 ok：bridge 可能已把状态改成 skipped
            # （"没发出去"），不能让这行无条件覆盖掉。
            if sr.status == "running":
                sr.status = "ok"
        except Exception as e:
            # 判定出的"结果失败"别加类型前缀，那不是异常，是返回值里的内容。
            sr.error = (str(e) if isinstance(e, _ResultError)
                        else "%s: %s" % (type(e).__name__, e))
            policy = step_spec.get("on_error", "fail")
            if isinstance(e, _HumanDecisionError):
                sr.status = "failed"  # 拒绝/过期不能被模板的 skip 绕开。
            elif policy == "skip":
                sr.status = "skipped"
            elif policy.startswith("fallback:") or policy.startswith("retry"):
                # ⚠⚠ 这两个策略**声明了但从没实现**，以前这里是撒谎（2026-10-01 修）。
                #
                # 旧代码：`fallback:<id>` 直接 `sr.status = "ok"` +
                #   `sr.result = {"fallback": <id>}` —— 失败步被报成成功，
                #   目标步骤**从没被执行过**，目标存不存在也**从不校验**
                #   （实测：fallback: rescue 和 fallback: ghost 产出完全一样），
                #   下游还会把这个空壳当数据接着算。
                #   `retry:N` 则落到 else 分支判 failed —— 结果安全，但静默，
                #   模板作者以为重试了 N 次。
                #
                # workflows/schema.py:18 声明了 `fail / skip / retry:N /
                # fallback:<step_id>` 四种，:88 还校验了 fallback 目标存在，
                # 可 run_workflow 根本不调那套校验，而执行侧两样都没实现。
                #
                # 为什么现在**只让它诚实失败**而不是顺手实现：
                #   · fallback:<step_id> 要真做，得决定兜底步骤的参数从哪来、
                #     它自己的 depends_on 怎么排、跑完之后原本这一步的
                #     ${steps.a.result} 该指向谁 —— 这些是设计决策。
                #   · retry:N 要真做，得决定哪些错误可重试（业务失败重试
                #     有意义吗）、退避策略、LLM 调用要不要重发。
                #   在没人拍板之前，一个**响亮的失败**远好过一个假成功。
                # 6 个真实模板只用 skip / fail，所以这个改动对它们零影响。
                # fallback 的冒号后面是**步骤 id**，retry 的是**重试次数** ——
                # 两者不能混。混了就会写出「声明的兜底步骤「3」不会被执行」
                # 这种把次数当名字的鬼话。
                if policy.startswith("fallback:"):
                    _extra = ("；声明的兜底步骤「%s」不会被执行"
                              % policy.split(":", 1)[1].strip())
                elif policy.startswith("retry"):
                    _extra = "；声明的重试次数不会被执行"
                else:
                    _extra = ""
                sr.status = "failed"
                sr.error = (
                    "on_error 策略 %r **尚未实现**（本引擎只支持 fail / skip）。"
                    "本步骤确实失败了：%s%s" % (policy, sr.error, _extra)
                )
            else:
                sr.status = "failed"
        finally:
            sr.elapsed_ms = int((time.time() - st) * 1000)
            if values:
                if "output" not in sr.values:
                    sr.values["output"] = values.snapshot(sr.result) if sr.result is not None else {"state": "not_returned", "reason": "节点没有返回结果"}

        ctx["steps"][sr.id] = {"status": sr.status, "result": sr.result,
                               "error": sr.error, "output_path": sr.output_path}

        # ⚠⚠⚠ 2026-10-07 新增 `on_step` 回调：**每跑完一步就报一次进行中状态**。
        #
        # ## 为什么需要它
        #
        # `POST /api/workflows/{name}/run` 是 `await asyncio.to_thread(...)`
        # 的**阻塞**调用，而 `repro_bench` 实测 27.1s、`benchmark_runner`
        # 真跑一格约 600s（单格 20 道题）。前端在等整个响应时
        # **没有任何东西可以看** —— `run_id` 早就生成了
        # （`workflows_api.py:311`），但整个 HTTP 响应要等 run 结束才到，
        # 前端拿不到它；`workflow_runs/<run>/` 里只落**产出**，没有实时状态。
        #
        # ⇒ 前端只有两个选择：干等（用户以为卡死），
        #   或者编一个假进度（2026-10-07 那笔已经删掉的那种）。
        #
        # ## 为什么回调点选在这里
        #
        # 这一行之后：`sr` 已有终态与耗时、`ctx["steps"]` 已更新，
        # 而 `run.status` 尚未汇总 —— 正是「现在到哪了」最准确的一刻。
        # 放在循环末尾也覆盖 skipped/blocked/failed 三条早退路径。
        #
        # ⚠ 回调**不得抛**：抛了会把整条 run 打断。
        #   这里显式吞掉并记日志 —— 进度上报是辅助功能，
        #   它坏了不能变成「工作流跑不起来」。
        if on_step is not None:
            try:
                on_step(run)
            except Exception as _on_step_err:   # noqa: BLE001
                _run_logger.warning("on_step 回调抛异常（已忽略，不影响 run）: %s",
                               _on_step_err)

        if sr.status == "failed":
            run.status = "failed"
            # 不再 break —— 后面不再**执行**任何步骤（halted_by 会拦），
            # 但循环要走到头，好让每一步都有说得清的终态。
            # 执行语义没变：失败后不跑任何新东西。
            if halted_by is None:
                halted_by = sr.id
            continue
        if sr.status == "skipped":
            # 记一笔：整体不能还报 ok。
            # 实测踩过：summarize 步骤 URLError 失败后按 on_error=skip 变成
            # skipped，而 run.status 只在"步骤状态恰好是 failed"时才置失败，
            # 于是整个 run 报 "ok" —— 前端画成全绿，而总结那步压根没跑。
            # skipped 的语义就是"这一步没干成"，不该混进成功里。
            had_skipped = True
        if sr.warning:
            # 部分成功同理：产出是真的，但附带了错误信号，整体报 partial。
            had_partial = True
        # ── 验收（2026-10-03）─────────────────────────────────────
        #
        # 只在 `status == "ok"` 时求值：失败的步骤谈不上「达没达标」，
        # 跳过的步骤根本没跑 —— 两者都保持 accept=""（**没有 verdict**），
        # 不写成 `not_declared`（那会变成「声明了却没验」的误导说法）。
        #
        # 验收**不中断**后续步骤，也不参与 on_error：它不是「执行失败」，
        # 是「跑成了但不达标」。中断会让用户看不到后面的信息，而科研工作流里
        # 「这一步没达标、后面那几步的情况」往往正是要看的。
        # ⇒ 只把整体拉成 `partial`（「⚠️ 部分完成」，前端已有这个语义与样式）。
        if sr.status == "ok":
            verdict, detail = evaluate_acceptance(
                step_spec.get("accept"), sr.result, ctx, out_dir)
            # ── 占位符步不许判 passed（2026-10-03 实测加的）────────────
            #
            # 背景是一次**活的假绿**，不是推演：
            # `citation_audit` 跑 `arxiv:1706.03762`，S2 返 429，三路上游
            # 全部 skipped，`report` 拿到的是字面 `«未解析:steps.truth.result.…»`。
            # MiniMax-M3 读到它之后没有复读那个标记，而是**改写**成了
            # 「三条证据通道全部返回未解析（null/占位符未替换）」，
            # 然后写出一份 2441 字节、语义上完全诚实的「不可核实」报告。
            #
            # 结果：`_META_KEYS` 判有产出 → `output_lacks` 查不到字面量 →
            # `output_min_chars` 判长度够 ⇒ **verdict = passed**。
            # 界面上这一步是「✅ 跑完了 + 验收通过」。
            #
            # ⇒ 教训：`output_lacks` 是**依赖模型配合的代理信号**。模型越
            #   聪明（改写而不是复读），守卫越失效 —— 而这恰恰是升级模型
            #   时会发生的事。所以判据不能建在「模型会不会复读」上。
            #   引擎自己就知道 `_unresolved` 非空，那是**真值**不是猜测。
            #
            # 语义归属：这一步**跑成了**（不中断后续、不参与 on_error），
            # 但它拿到的是占位符而不是真数据 ⇒ 「跑成了但不达标」，
            # 正好是既有的 `failed` verdict（→ 整体 `partial`），
            # **不新增 status 枚举值**（与验收未通过同级）。
            #
            # 只在「本来会判 passed」时改写：已经是 failed / not_declared
            # 的不动（它们本来就不是绿）。⇒ 这个改动**只可能把绿变黄**，
            # 不可能造出新的绿，也不可能把黄变绿。
            if verdict == "passed" and _unresolved:
                verdict = "failed"
                detail = (
                    "本步的输入里有 %d 个模板变量未解析（上游步骤失败或被跳过）：%s —— "
                    "这一步拿到的是占位符而不是真数据，判为不达标。"
                    "（模型可能把占位符改写成散文而没有原样复现，所以 "
                    "output_lacks 拦不住；这一条用的是引擎自己的真值。）"
                    % (len(_unresolved), "、".join(sorted(_unresolved)))
                )
            sr.accept = verdict
            sr.accept_detail = detail
            if verdict == "failed":
                had_partial = True
                # 同时挂一条 warning：只看 status 的地方（模型读运行记录、
                # 日志、别的调用方）也能看见验收没过，不必知道新字段。
                _append_warning(
                    sr, "验收未通过（步骤跑完了，但没达标）：%s" % detail)

            # ── bridge 步的「验收」就是投递本身（2026-10-04 补）────────
            #
            # bridge 步在模板里**没有 `accept:` 块**（4/4 都没有），
            # 而它**也不该有** —— 它的产出在外部平台（feishu / slack /
            # telegram…），本地没有文件可验、没有文本可判长度。
            #
            # 但它**确实有验收**，而且机制层早就封死了：
            # `_classify_bridge_delivery`（:437）是按
            # 「每个目标平台都投递成功（且至少真的投了一个）」判 `"ok"` 的。
            # ⇒ 走上面那条 `not_declared` 的话，一个**真的投递成功**的
            #   通知会被渲染成「⚠️ 未声明验收」——
            #   前端 `accNone`（workflow-client.js:218）把 not_declared
            #   画成黄色，而状态图标仍是 ✅，于是同一步骤行上
            #   **图标说成功、颜色和文字说没验过**。
            #   实测（`.cache/probe/mvs_probe_bridge_accept.mjs` 真跑
            #   `stepLineBlock`）：`✅ [OK·未声明验收] notify_done`，cls=warn。
            #
            # ⚠ 这里**不是**去给 bridge 补 `accept:` 块（那会是假的验收：
            #   验什么？产物在哪？）也不是去接 `renderEditTool` 那类假回执
            #   （投递没发生却画成「已投递」）。是把「这次不适用 accept 块」
            #   这件事**单独说出来**。
            #
            # `by_delivery` 这个值在前端**一行都不用改**：
            #   accFailed  = accept === 'failed'              → 不匹配
            #   accNone    = accept === 'not_declared' …      → 不匹配
            #   warnCount  = warning && accept !== 'failed'   → 照常计入
            #   （⚠ 最后一条是**要的**：投递部分成功仍要算警告）
            # ⇒ 自动落到「绿色 + 不加任何后缀」。
            if step_type == "bridge" and verdict == "not_declared":
                sr.accept = "by_delivery"
                sr.accept_detail = "投递即验收：每个目标平台都投递成功"

    if run_control is not None:
        run.stop_requested = run_control.seal()
    if run.status != "failed":
        if run.stop_requested:
            run.status, run.stop_reason = "interrupted", getattr(run_control, "stop_reason", "user") or "user"
        else:
            run.status = "partial" if (had_skipped or had_partial) else "ok"
    run.elapsed_ms = int((time.time() - t0) * 1000)

    # ⚠⚠⚠ 2026-10-07：**收尾后再发布一次**。
    #
    # 循环内的 `on_step` 只在**每步跑完**时触发，而 `run.status` 的最终
    # 汇总在这两行（`partial` / `ok`）—— 也就是说
    # **最后一次发布看到的一定是 `status: "running"`**，
    # 哪怕 run 其实早就结束了。
    #
    # 实测（`.runtime/probe_progress.py`）：run 已返回 HTTP 200、
    # `report` 步是 `ok / 18427ms`，而 `GET /api/workflows/runs/{id}`
    # 返回的仍是 `status: "running"`。
    #
    # ⇒ 前端轮询会永远停在「运行中」，直到它自己放弃 ——
    #   那正好是我们要治的那个病。
    if on_step is not None:
        try:
            on_step(run)
        except Exception as _on_step_err:   # noqa: BLE001
            _run_logger.warning("on_step 收尾回调抛异常（已忽略）: %s",
                           _on_step_err)
    return run


def run_workflow(path: str, params: Dict[str, Any] | None = None,
                 registry=None, llm=None,
                 on_human_step: Optional[Callable[[str, Dict], bool]] = None,
                 hub: Optional[Any] = None, outputs_dir: Optional[str] = None,
                 on_step: Optional[Callable[[WorkflowRun], None]] = None,
                 run_id: Optional[str] = None, recorder=None,
                 run_control=None, capture_values: bool = False) -> WorkflowRun:
    """统一持久化执行入口，面板/聊天/直接调用都记录同一份科研历史。

    recorder 仅供已预登记的 HTTP 运行复用；不传则生成稳定 ID。历史写入
    失败不丢执行产物，通过 history_status 显式报告。模板错误仍抛给调用方。
    """
    import sqlite3
    if not isinstance(capture_values, bool):
        raise ValueError("capture_values 须为布尔值")
    from workflows.history import (
        RunConflict, RunHistory, RunRecord, history_unavailable_reason, validate_run_id,
    )
    from workflows.control import register_run, release_run

    rid = validate_run_id(run_id or (recorder.id if recorder else uuid.uuid4().hex))
    if run_control is not None and run_control.run_id != rid:
        raise ValueError("停止控制器与运行 ID 不一致")
    if recorder is None:
        try:
            recorder = RunHistory().start(Path(path).stem, path, rid)
        except RunConflict:
            raise
        except (OSError, sqlite3.Error) as exc:
            recorder = RunRecord.unavailable(rid, Path(path).stem, history_unavailable_reason(exc))

    def publish(run):
        run.run_id = rid
        run.history_status = recorder.status
        recorder.update(run)
        run.history_status = recorder.status
        if on_step is not None:
            on_step(run)

    try:
        from workflows.research_context import prepare
        research_background = prepare(recorder.payload.get('task_context'))
        from workflows.report_materials import selected
        report_material = selected(recorder.payload['name'], recorder.payload.get('task_context'), recorder.payload.get('report_literature',False))
        run_control = run_control or register_run(rid)
        recorder.begin()
        from core.model_context import use_model_context
        # 嵌套或普通运行从空作用域开始，不继承调用线程的另一份任务背景。
        with use_model_context(None):
            run = _execute_workflow(path, params, registry, llm, on_human_step, hub,
                                    outputs_dir, publish, run_control, capture_values, research_background, report_material)
        run.run_id, run.history_status = rid, recorder.status
        return run
    except Exception as exc:
        recorder.update(error=f"{type(exc).__name__}: {exc}")
        raise
    finally:
        if run_control is not None:
            release_run(run_control)
