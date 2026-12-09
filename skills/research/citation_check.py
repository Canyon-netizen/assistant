"""citation_check skill — 验证文本中的引用格式 / 链接 / 数字一致性。

依赖 `agents.fact_checker.FactChecker`，把它包装成 skill 接口。
本质上是 **rule-based**：
- arXiv 引用格式
- DOI 格式
- [N] 编号引用
- URL 格式
- 数字一致性（abstract vs body）
- 作者 / 日期一致性

不做：引用真实性（需要外部 KB / Semantic Scholar lookup，留给后续版本）。

返回值里的 `explanation`（可选键）：有 issues 时才有的 markdown 解释，
说明「哪条规则 / 什么严重度 / 命中了什么」，由 `agents.explainer.CheckExplainer`
渲染。issues 为空时**不产出**这个键（详见 `_explanation_for` 的注释）。
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, Optional

SKILL_NAME = "citation_check"
SKILL_VERSION = "1.0.0"


# 把项目根加进 sys.path，让 from agents.xxx 生效
_PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))


def _not_checked(reason: str) -> Dict[str, Any]:
    """「没核查成」的返回形状 —— 刻意与「核查通过」区分开。

    `verdict` 三个取值：
      passed      查了，没问题
      failed      查了，有问题（看 issues）
      not_checked 没查成（上游挂了 / 文本没内容）

    `valid` 置 False 而**不是** True：下游模板和前端都只看 valid，
    置 True 等于凭空造一个正面结论。真正的通过由 verdict=passed 表达。
    """
    return {
        "valid": False,
        "verdict": "not_checked",
        "checks_run": [],
        "issues": [],
        "stats": {"total": 0, "errors": 0, "warnings": 0},
        "error": reason,
    }


# ── 解释层（agents.explainer 接线）──
#
# ⚠ 喂给 explainer 的每个 dict 都**必须自带 verdict**，理由是两条独立的坑：
#
# 1. **两套 verdict 词汇互不相认**。本模块 out["verdict"] 是
#    passed / failed / not_checked，而 agents/explainer 只认
#    pass / fail / uncertain；认不到就静默落进 uncertain ⇒ 把「全部有问题」
#    渲染成「所有检查都不确定」，那是**反向的假问题**，比不接更糟。
#    映射只能做在调用点，形状是 {"passed": "pass", "failed": "fail"}；
#    **不要改 out["verdict"] 的取值**：24 个测试文件断言那三个字符串。
#    ⚠ 本模块压根不把 out["verdict"] 喂给 explainer（issue 的 verdict 走
#    下面按 severity 查表那条路），所以这里**刻意不留映射常量** ——
#    没有调用点的表就是死代码。这条警告的守卫在测试里：判据断言喂进去的
#    每条 verdict 只能是 pass/fail/uncertain，绝不会是 passed/failed。
#
# 2. FactIssue（agents/fact_checker.py）只有 type / severity / message /
#    location / span / details，**没有 verdict 字段**。而 explainer 内部
#    _step_verdict_key() 是在文本里找「矛盾」「不符」「未找到」这类关键词
#    反推 verdict 的 —— message 文案不保证含这些词。
#    ⇒ 按 severity 归：
_SEVERITY_TO_VERDICT: Dict[str, str] = {
    # error   = 规则被违反，这一条检查确实没过
    "error": "fail",
    # warning = 规则查到了可疑处，但自动判定不了对错（fact_checker 自己
    #          对这类只说「可疑」「未在已知集合中」）⇒ 需人工确认
    "warning": "uncertain",
    # info    = 提示而非判负（fact_checker 的原文就是
    #          「可能不是引用文」）⇒ 同上，归 uncertain
    "info": "uncertain",
}
# 认不出来的 severity 一律归 uncertain：宁可说「不确定」，也不猜成 pass。
_SEVERITY_DEFAULT_VERDICT = "uncertain"


def _issue_evidence(issue: Dict[str, Any]) -> list:
    """把 issue 的 location / span / details 压成字符串列表。

    explainer 对没有对应模板的 type 走 `reasoning = result["message"]` 那一支，
    `evidence` 则逐条渲染成 `- 证据: {ev}`，所以这里必须给字符串。
    """
    ev: list = []
    if issue.get("location"):
        ev.append("位置: %s" % issue["location"])
    span = issue.get("span")
    if span:
        ev.append("字符位置: %s" % (tuple(span),))
    details = issue.get("details")
    if isinstance(details, dict):
        for k in sorted(details, key=str):
            ev.append("%s=%s" % (k, details[k]))
    return ev


def _explanation_for(out: Dict[str, Any]) -> Optional[str]:
    """把 issues 翻成一段说明「为什么」的 markdown。返回 None = 不生成。"""
    issues = out.get("issues") or []
    # ⚠ **空 issues 一律不生成**。explainer 对空列表会输出：
    #     「共执行 0 项检查（无）。 所有检查均通过。」配「置信度: 100.0%」
    # 零项检查却报「全部通过 / 100%」—— 这正是本项目最恨的
    # 「故障被渲染成肯定结论」。宁可没有，也不要一段骗人的肯定。
    if not issues:
        return None

    # 函数内 import（刻意不放在模块级）：本模块对 agents 的依赖全在函数内
    # （见 run() 开头的 fact_checker import），沿用同一惯例。三个理由：
    #   1) 解释层是**可选**信息。放模块级等于让「能不能 import 本模块」
    #      取决于 explainer 在不在 —— 违背「explainer 绝不能让
    #      citation_check 挂掉」；
    #   2) agents/__init__.py 会拉 orchestrator → from skills.router import
    #      LLMClient，模块级 import 等于让「import skills.research.citation_check」
    #      顺带初始化整个 LLM 栈；
    #   3) 延迟 import 天然落进调用点的 try/except。
    from agents.explainer import CheckExplainer

    # claim 用**本次核查自己的判定**（out["verdict"]，原样取值，不改词）。
    # explainer 自己那条「**判定**: ✅ 通过」是关键词猜出来的：实测把真实的
    # citation_format / url_malformed warning 喂进去，它判成
    # 「✅ 通过 / 所有检查均通过」—— 又一处假绿。claim 是它少数原样取用的
    # 字段之一，把权威判定放在这里，用户至少不会只看到那个猜出来的结论。
    claim = "引用 / 格式 / 数字一致性核查（本次判定：%s）" % (
        out.get("verdict") or "unknown",)

    results: list = []
    for i in issues:
        if not isinstance(i, dict):
            continue
        sev = str(i.get("severity") or "").lower()
        results.append({
            "claim": claim,
            "type": i.get("type") or "unknown",   # → 渲染成「规则: `xxx`」
            "severity": sev,
            # ↓ 显式 verdict（见上面两张映射表），绝不会是 passed/failed
            "verdict": _SEVERITY_TO_VERDICT.get(sev, _SEVERITY_DEFAULT_VERDICT),
            # explainer 对没有对应模板的 type 直接把 message 当推理文本渲染，
            # 而它自己**不渲染** severity 字段 —— 严重度恰恰是用户最该先
            # 看到的东西，所以在这里带上前缀（纯前缀，不改写原 message）。
            "message": "[%s] %s" % (sev or "unknown", i.get("message") or ""),
            "evidence": _issue_evidence(i),
        })

    if not results:      # issues 全是畸形项（不是 dict）⇒ 同上，不生成
        return None

    # ⚠ **刻意不传 confidence**。FactIssue 里没有置信度，而 explainer 取的是
    #   float(result.get("confidence", 0.5))，于是每条都会印「置信度 50.0%」。
    #   规则匹配（正则 + 字面比对）没有概率估计这个量，按 severity 编一个
    #   0.9/0.6 看着像校准过的概率，注释里写清楚也救不了 —— 用户在屏幕上
    #   只看得到那个数字。⇒ 让它落回那个**无信息量的恒定值 50%**，不编。
    return CheckExplainer().explain_simple(results)


def run(
    text: str,
    context: Optional[Dict[str, Any]] = None,
    known_papers_path: Optional[str] = None,
) -> Dict[str, Any]:
    """对一段文本跑引用 / 数字 / URL 检查。

    Args:
        text: 待检查文本
        context: 可选上下文（paper_authors / paper_date / abstract_numbers）
        known_papers_path: 可选 JSON 路径，包含 {arxiv_id: {title, authors, date}}
    """
    from agents.fact_checker import FactChecker, FactCheckResult

    # ── 守卫：没有实质内容就不要给「核查通过」 ──
    #
    # 2026-10-01 真机实测：citation_audit 工作流里 truth 步骤（semantic_scholar）
    # 被限流跳过后，模板把 `${steps.truth.result.title}` 插成了字符串 "None"，
    # 于是 citation_check 收到的是：
    #     "标题：None\n摘要：None\n年份：None\n作者：None"
    # 它返回 valid=True / issues=[] / stats.total=0 ——
    # **核查了 0 个项目、0 个问题**，被下游当成「引用核查通过」。
    #
    # 「零个问题」和「没问题」是两回事。前者是**没查**，后者才是通过。
    # 一个核查工具对着一段没有内容的东西说「通过」，比直接报错糟糕得多：
    # 它让整份核查报告凭空多出一个正面结论。
    if not (text or "").strip():
        return _not_checked("待检查文本为空")
    # 模板插值会把上游的空值渲染成字符串 "None"/"null"/"{}"，
    # 肉眼看着有内容，实际没有一句是真话
    # ⚠ Python 字符串用**单引号**包：写成 r"...\"\"..." 时那对双引号会
    # 把 raw 字符串提前终止，`""` 那一支根本没进正则（实测该分支静默失效，
    # 而语法上完全合法 —— 拼错和写对长得一模一样）。
    _stripped = _strip_empty_fields(text)
    # 引擎会把解析不了的 ${...} 替换成 «未解析:path»。
    # 模板变量原样传下来时，下面这段文字长得像正文，
    # 检查器会「什么都没找到」→ 报 valid=True。
    if "«未解析:" in text:
        return _not_checked(
            "文本里含未解析的模板变量（上游步骤失败或被跳过）：%s"
            % ", ".join(sorted(set(
                re.findall(r"«未解析:([^»]*)»", text)))))
    if not _stripped.strip():
        return _not_checked(
            "待检查文本里没有实质内容（全是空占位）。"
            "上游步骤可能失败了 —— 模板把空值插成了 None/null。")

    known = None
    if known_papers_path and Path(known_papers_path).exists():
        import json
        try:
            known = json.loads(Path(known_papers_path).read_text(encoding="utf-8"))
        except Exception as e:
            return {"error": f"读 known_papers 失败: {e}"}

    fc = FactChecker(known_paper_metadata=known)
    result = fc.check(text=text, context=context)
    out = result.to_dict()
    # ── 守卫：一个可核查项都没有 = **没查**，不是通过 ──
    #
    # ⚠ 2026-10-01 补。上面那些守卫挡的是「文本是空的 / 全是占位」，
    # 但还有一种它们挡不住的情况：一段有模有样的正文，里面
    # **一个 [N] / arXiv: / DOI / URL 都没有**。最常见的来源是
    # citation_audit 工作流：S2 那步被限流跳过后，模板把剩下的
    # 摘要正文传了进来。
    #
    # 这种文本过得了上面每一道守卫，然后 fc.check() 什么也找不到，
    # 返回 valid=True / issues=[] / checks_run=['citations','urls'] ——
    # 与「查了 10 条引用、都没问题」**逐字节相同**。
    # 而在学术场景里这是最有害的一种假绿：核查报告凭空多出一条
    # 「引用核查通过」。
    #
    # 判据用 FactChecker **自己那几条正则**（从 agents.fact_checker 导入），
    # 不在这里重抄一份 —— 抄一份必然有一天跟那边对不上，
    # 而对不上就意味着「它认得的东西」和「我们数的东西」不是一回事。
    from agents.fact_checker import (ARXIV_RE, BRACKET_CITE_RE,
                                     DOI_RE, URL_RE)
    n_items = (len(ARXIV_RE.findall(text)) + len(BRACKET_CITE_RE.findall(text))
               + len(DOI_RE.findall(text)) + len(URL_RE.findall(text)))
    if n_items == 0:
        return _not_checked(
            "待检查文本里没有任何可核查项（没有 [N] 引用、没有 arXiv:、"
            "没有 DOI、没有 URL）—— 这一轮**没有核查任何东西**，"
            "不能算「引用核查通过」。上游多半是被限流跳过了。")

    # ⚠ 刻意**不**按 stats["total"] == 0 判「没查成」。
    # 实测 FactCheckResult.to_dict() 里 total = len(issues) —— 它是
    # 「发现的问题数」，不是「被检查的项目数」。所以一段干净的文本
    # （查了 10 个引用、0 个有问题）和「什么都没查」都报 total=0，
    # 拿它当判据会把**每一段正常文本**都误判成没核查。
    #
    # 既然 stats.total 靠不住，就**自己把查了几项写出来**：
    # 没有这个计数，调用方仍然只能靠 valid 猜。
    out["items_checked"] = n_items
    out["verdict"] = "failed" if not out.get("valid", True) else "passed"
    # ── 解释层：纯增量，只**新增** explanation 一个键 ──
    # valid / verdict / stats / items_checked / issues 一个都不动。
    # 整段包在 try 里：解释是附加信息，explainer 抛异常时**不产出这个键**，
    # 下面的原返回值一字不变地出去。
    try:
        explanation = _explanation_for(out)
    except Exception:  # noqa: BLE001 —— 附加信息失败不能带倒核查本身
        explanation = None
    if explanation:
        out["explanation"] = explanation
    return out


# ────────────────────────── CLI ──────────────────────────


def main():
    import argparse, json, sys

    ap = argparse.ArgumentParser(description=f"{SKILL_NAME} (v{SKILL_VERSION})")
    ap.add_argument("--input", help="JSON {text, context?, known_papers_path?} 文件")
    ap.add_argument("--text", help="直接传文本（与 --input 二选一）")
    ap.add_argument("--known-papers", dest="known_papers",
                    help="已知论文 metadata JSON 路径")
    args = ap.parse_args()

    if args.input:
        data = json.loads(Path(args.input).read_text(encoding="utf-8"))
        text = data.get("text", "")
        context = data.get("context")
        known = data.get("known_papers_path")
    elif args.text:
        text = args.text
        context = None
        known = args.known_papers
    else:
        # stdin
        data = json.loads(sys.stdin.read())
        text = data.get("text", "")
        context = data.get("context")
        known = data.get("known_papers_path")

    result = run(text=text, context=context, known_papers_path=known)
    print(json.dumps(result, ensure_ascii=False, indent=2))


# ────────────────────────── 注册函数 ──────────────────────────

# router_registry.dispatch 用 `run_fn(**input_data)` 展开调用，所以不能把 run()
# 直接扔给 registry（多传一个 key 就 TypeError）。适配器挑认识的参数转发，
# 缺参 / 异常翻成可读 error dict。
_RUN_KEYS = ("text", "context", "known_papers_path")

METADATA = {
    "description": "对一段论文文本跑引用 / 数字 / URL 检查，输出 issues 列表与 valid 判定",
    "version": SKILL_VERSION,
    "inputs": {
        "text": {"type": "str", "required": True, "description": "待检查文本（论文段落 / 模型生成的回答）"},
        "context": {"type": "dict", "required": False,
                    "description": "可选上下文：paper_authors / paper_date / abstract_numbers"},
        "known_papers_path": {"type": "str", "required": False,
                              "description": "可选 JSON 路径，含 {arxiv_id: {title, authors, date}}，用于消除误报"},
    },
    "outputs": {"type": "dict", "description": "{valid: bool, issues: [...], ...}（FactCheckResult.to_dict()）+ items_checked + verdict；issues 非空时额外带 explanation（markdown 解释，无 issues 时不带）"},
    "notes": "纯本地规则检查，不联网；text 为空会返回 error dict 而不是抛异常",
}


def _dispatch(**kwargs: Any) -> Dict[str, Any]:
    """路由适配器：转发给 run()，缺参与异常都降级成 error dict。"""
    text = kwargs.get("text")
    if not text:
        return {"error": "citation_check 需要 text 参数（必填）", "valid_params": list(_RUN_KEYS)}
    args: Dict[str, Any] = {k: kwargs[k] for k in _RUN_KEYS if k in kwargs}
    args["text"] = text
    try:
        return run(**args)
    except Exception as e:  # noqa: BLE001 —— 依赖/数据异常一律降级，不让 dispatch 冒泡
        return {"error": f"citation_check 执行失败：{type(e).__name__}: {e}"}


def register(router):
    """注册到路由表。"""
    router.register(SKILL_NAME, _dispatch, METADATA)

def _strip_empty_fields(text):
    """仅在线首尝试；失败的连续空白不会被后续空行再次扫描。"""
    field = re.compile(
        r"(?im)^\s*(标题|摘要|年份|作者|正文)[^\S\r\n]*[:：][^\S\r\n]*"
        r"""(?:(None|null|\{\}|\[\]|''|"")\s*)?$""")
    parts, cursor = [], 0
    while cursor < len(text):
        match = field.match(text, cursor)
        if match:
            cursor = match.end()
            continue
        end = cursor
        while (cursor == 0 or text[cursor - 1] == "\n") and end < len(text) and text[end].isspace():
            end += 1
        newline = text.find("\n", end)
        end = len(text) if newline < 0 else newline + 1
        parts.append(text[cursor:end])
        cursor = end
    return "".join(parts)


if __name__ == "__main__":
    main()
