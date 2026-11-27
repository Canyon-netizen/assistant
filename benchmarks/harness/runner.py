"""评测运行器：支持裸模型 / +RAG / +Tools 三种模式。

用法：
    python3 benchmarks/harness/runner.py --mode bare --model qwen3:8b
    python3 benchmarks/harness/runner.py --mode bare --dry-run     # 不调 LLM，验证 harness 管线
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import dataclass, asdict, field
from pathlib import Path
from typing import Any, Dict, List, Optional
import logging
logger = logging.getLogger(__name__)

_HERE = Path(__file__).resolve().parent
_ROOT = _HERE.parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from benchmarks.harness.scorer import score_answer  # noqa: E402


@dataclass
class RunResult:
    qid: str
    mode: str
    model: str
    answer: str
    latency_ms: int
    # ⚠ 未评测的题必须是 None，**不能是 0.0**。
    #   0.0 的含义是「评测跑了，模型答错了」；判分器/judge 挂掉时
    #   这道题**根本没被测**，两者必须能区分。
    #   下游 benchmarks/baselines/scorer.py 的 compute_accuracy 一直写着
    #   `if r.get("score") is not None`（连测试 test_compute_accuracy_skip_none
    #   都在测它），但生产端从来没写过 None —— 那个过滤器因此从未生效，
    #   一条测试是绿的、行为是错的。
    #   2026-10-01 实测：50 题 RAG 基线里 20 道 paper 题 judge 全挂，
    #   全部以 score=0.0 落盘，头条报「平均分 83.3%」。
    score: Optional[float]
    error: str = ""
    # ⚠ 2026-10-02 新增：检索条件**实际有没有生效**。""/ok/empty。
    #   "empty" 表示 RAG 组这道题没拿到任何参考资料，条件退化成了裸模型。
    #   不记它的话，表格上的 RAG 数字可能整组都是裸模型的数字。
    retrieval: str = ""
    # ⚠⚠ 2026-10-06 新增：**谁在判分**（`judge_identity()` 的输出）。
    #   每条记录都带，包括没被判分的那几条。
    #
    #   为什么必须有：**同一个模型自评自判有系统性偏好偏差**，
    #   而本仓库默认就是这种情况（被测与判分都是应用里配的那个模型）。
    #   产物里不写这一行，读的人就会把「自评分」当成「客观分」——
    #   比分数偏高更严重的问题是**结论的可靠性被隐藏了**。
    #
    #   ⚠ `judge_identity()` 绝不含 api_key（产物要进 git）。
    judge: str = ""
    # ⚠⚠ 2026-10-06 新增：**检索语料指纹**（`corpus_fingerprint()`）。
    #   论文库会变（本项目一天内 786 → 2931 篇），
    #   而 `rag` / `tools` 组的分数**只在它跑那一刻的语料上有意义**。
    #   不记的话，`rag` 与 `bare` 两组可能在语料不同的情况下被拿来对比，
    #   表格看上去是两组的差异，实际混进了语料变更 —— **没有任何地方会提示**。
    #   ⚠ 只在真的做检索时才有意义；`bare` 组记了也无害（它能说明
    #   「跑的时候库是什么状态」），且**逐条记**与 `judge` 同理：
    #   文件被切开后仍然自描述。
    #   ⚠ 读不到库时是 ``{"status": "no_db", ...}``，**不是 0 篇**。
    corpus: dict = field(default_factory=dict)


def load_questions(path: Optional[str] = None) -> List[Dict[str, Any]]:
    p = Path(path) if path else _HERE / "questions.jsonl"
    with open(p, encoding="utf-8") as f:
        return [json.loads(ln) for ln in f if ln.strip()]


def _build_prompt(question: Dict[str, Any], mode: str) -> tuple:
    """按模式构造提问（rag/tools 模式在此注入上下文）。

    ⚠ 2026-10-02 改：原来只返回 prompt，检索拿不到东西时**静默** `return q`
    （退化成裸模型），结果文件里一个字都没记。于是「RAG 组」的分数可能
    其实是裸模型组的分数，表格上看不出来。

    现在返回 `(prompt, 检索情况)`，检索情况 ∈
        ""      —— bare 模式 / tools 模式，与检索无关
        "ok"    —— 真的注入了参考资料
        "empty" —— 检索跑了但**一条都没召回**，RAG 条件实际没生效
    「empty」不区分「库里没有」和「FTS 查询挂了」：indexer/search.py 把
    异常吞成 `[]`，到这一层已经分不出来了。把那个区分补上是另一轮的事
    （要动 retrieve() 的返回契约）。这里只如实说「没拿到上下文」。

    返回值改二元组是**接口变更**，`_build_prompt` 原来只在本文件内用。
    """
    q = question["question"]
    if mode == "bare":
        return q, ""
    if mode == "rag":
        try:
            from indexer.search import retrieve as retrieve_ctx
            ctx = retrieve_ctx(q, top_k=5)
            if ctx:
                return f"参考资料：\n{ctx}\n\n问题：{q}", "ok"
        except Exception as _exc:
            # 异常与「空结果」在这一层不可分，统一记 empty —— 但**不能**记 ok
            logger.debug("Ignored error in benchmarks/harness/runner.py:101: %s", _exc)
        return q, "empty"
    if mode == "tools":
        try:
            from skills.router import SkillRouter  # type: ignore
            router = SkillRouter(use_llm=False)          # 规则路由（基线不依赖 LLM）
            plan = router.plan(q)
            if plan and plan.get("selected_skill"):
                # 真实执行 skill，把结果交给模型综合
                result = router.reg.call(plan["selected_skill"],
                                         **(plan.get("params") or {}))
                result_text = json.dumps(result, ensure_ascii=False,
                                         default=str)[:3000]
                return ("工具 %s 的执行结果：\n%s\n\n请基于以上工具结果完成任务：%s"
                        % (plan["selected_skill"], result_text, q)), "ok"
        except Exception as _exc:
            logger.debug("Ignored error in benchmarks/harness/runner.py:118: %s", _exc)
        return q, "empty"
    raise ValueError(f"unknown mode: {mode}")


def _llm_chat(llm, prompt: str) -> str:
    """兼容真实 LLMClient.chat(system, user) 与单参数 mock。"""
    try:
        return llm.chat(system="You are a helpful research assistant. "
                               "Answer precisely.", user=prompt)
    except TypeError:
        return llm.chat(prompt)


def run_one(question: Dict[str, Any], mode: str, llm,
            dry_run: bool = False) -> RunResult:
    """跑一道题。

    score 语义（三态，缺一不可）：
      · 1.0/0.5/0.0 —— 评测了，这是模型答得好/一般/差
      · None + error="dry_run"          —— 管线自检，本来就不打分
      · None + error="judge_unavailable" —— 判分器挂了，**根本没测**
      · None + error="<异常>"            —— 生成答案时就炸了

    ⚠ 「没测」绝不能写成 0.0。0.0 的含义是「测了、答错了」，
    两者混在一起的后果实测过（2026-10-01，50 题 RAG 基线）：
    20 道 paper 题 judge 全挂 → 全部以 0.0 落盘 →
    汇总照样打「平均分 83.3% · 有效 30/50」，
    判分器里 `score is not None` 的过滤器从未触发，
    40% 的题没测被读成了「模型 83.3% 正确」。
    """
    t0 = time.time()
    judge_id = _judge_identity_safe()
    # ⚠ 指纹**整轮取一次**，不是每题一次：它对所有题是同一个事实，
    #   每题重读一遍全表纯属浪费。
    corpus = _corpus_fingerprint_safe()
    try:
        if dry_run:
            return RunResult(question["id"], mode, getattr(llm, "model", "?"),
                        "DRY RUN", int((time.time() - t0) * 1000),
                        None, "dry_run", judge=judge_id, corpus=corpus)
        prompt, retrieval = _build_prompt(question, mode)
        answer = _llm_chat(llm, prompt)
        latency = int((time.time() - t0) * 1000)
        score = score_answer(question, answer)
        # ⚠⚠ 必须是 `score is None or score < 0`，不能只写 `score < 0`：
        #   scorer 现在会在「**没有任何打分信号**」时返回 None
        #   （例如参考答案是纯中文、抽不出可匹配的英文术语）。
        #   只判 `< 0` 的话 `None < 0` 直接 TypeError —— 而那条路径
        #   真库 50 题里 **31 题**会走到这条路径（30 道 exec/exact 没有
        #   reference + 1 道纯中文 rubric），是主路径而不是边角。
        #   ⚠ 其中 30 道本来是真跑代码/精确匹配，判分是**机械且独立**的 ——
        #   正是它们本该有的第二意见，被「无词可查 ⇒ 0.0」这条伪信号顶掉了。
        if score is None or score < 0:
            # judge 没跑成 → 记「没测」，不是「答错」
            # ⚠ 把**失败原因**一并落盘：原来 20 条全是同一个
            #   `judge_unavailable`，读的人只知道「判分器挂了」，
            #   不知道该去配模型（no_endpoint）、查网络（call_failed）
            #   还是查输出格式（unparseable）。三者的下一步动作完全不同。
            from benchmarks.harness.judge import last_failure_reason
            return RunResult(question["id"], mode, getattr(llm, "model", "?"),
                        answer, latency, None,
                        "judge_unavailable:" + (last_failure_reason() or "unknown"),
                        retrieval, judge=judge_id, corpus=corpus)
        return RunResult(question["id"], mode, getattr(llm, "model", "?"),
                   answer, latency, score, "", retrieval, judge=judge_id, corpus=corpus)
    except Exception as e:
        return RunResult(question["id"], mode, getattr(llm, "model", "?"),
                   "", int((time.time() - t0) * 1000), None,
                   f"{type(e).__name__}: {e}", judge=judge_id, corpus=corpus)


def _corpus_fingerprint_safe() -> dict:
    """取检索语料指纹；**取失败不许让整轮评测崩**（同 `_judge_identity_safe`）。

    指纹取不到时返回 ``{"status": "error", ...}`` ——
    **绝不用空 dict 冒充「跑过了」**，下游据此知道这组基线**不能**跨库比较。
    """
    try:
        from benchmarks.harness.corpus import corpus_fingerprint
        return corpus_fingerprint()
    except Exception as e:
        return {"status": "error", "message": "%s: %s" % (type(e).__name__, e)}


def _judge_identity_safe() -> str:
    """取判分身份；**绝不因为取身份而让整轮评测挂掉**。

    它是元信息不是判据 —— 记录它失败就失败，但不能因此让 run_one 抛异常。
    """
    try:
        from benchmarks.harness.judge import judge_identity
        return judge_identity()
    except Exception as e:
        return f"(judge identity unavailable: {type(e).__name__})"


def _field(r, name, default=None):
    """取字段，dataclass 与 dict 都收。

    runner 里是 BaselineResult dataclass，JSONL 读回来是 dict ——
    同一套汇总逻辑要能用在「刚跑完的结果」和「存档的结果文件」上，
    否则两边会各算各的（这仓库已经因为重复实现吃过一次亏）。
    """
    if isinstance(r, dict):
        return r.get(name, default)
    return getattr(r, name, default)


def _mark(r) -> str:
    """区分「答错」和「没测」。

    之前两者都是 ✗：judge 挂掉和模型答错在输出里长得一模一样，
    读的人只能靠下面括号里的 error 才知道，但平均分那里又把它算成了 0。
    """
    if _field(r, "error"):
        return "?"      # 没评测：判分器/judge/LLM 挂了
    score = _field(r, "score")
    if score >= 0.99:
        return "✓"
    return "◐" if score > 0 else "✗"


def summarize(results, mode: str) -> str:
    """汇总行：**先说覆盖了多少，再说分数**。

    2026-10-01 实测踩过的坑：50 题 RAG 基线里 20 道 paper 题 judge 全挂
    （限流），旧汇总照样打「平均分 83.3% · 有效 30/50」——
    一个裸的百分比摆在最前面，「30/50」挂在末尾当补充说明。
    40% 的题没测这件事就这样被读成了「模型 83.3% 正确」。

    所以覆盖率必须排在分数**前面**，并且未评测的比例要单独点出来：
    读者只看第一眼就能知道这个数字建立在多少题之上。
    """
    total = len(results)
    scored = [r for r in results
              if _field(r, "score") is not None and not _field(r, "error")]
    unevaluated = total - len(scored)
    # 「条件没生效」要单独点出来：这些题是**照常计分**的（分数是真的），
    # 但它们跑的不是 rag 条件。混在「有效 N 题」里，读者会以为
    # 这 N 题全都带了参考资料。
    no_ctx = sum(1 for r in results if _field(r, "retrieval") == "empty")
    if not scored:
        why = {}
        for r in results:
            e = _field(r, "error")
            if e:
                why[e] = why.get(e, 0) + 1
        detail = "、".join("%s×%d" % (k, v) for k, v in
                           sorted(why.items(), key=lambda kv: -kv[1]))
        extra = ("；另有 %d 题检索无结果，rag 条件退化为裸模型" % no_ctx) if no_ctx else ""
        return "[%s] 无可计分结果：%d/%d 未评测%s%s" % (
            mode, unevaluated, total, ("（" + detail + "）" if detail else ""), extra)

    avg = sum(_field(r, "score") for r in scored) / len(scored)
    lat = sum(_field(r, "latency_ms", 0) for r in scored) // len(scored)
    head = "[%s] 覆盖 %d/%d（%.0f%%）· 未评测 %d" % (
        mode, len(scored), total, 100.0 * len(scored) / total, unevaluated)
    if no_ctx:
        # 放在**平均分前面**：不这样排，「平均分 83.3%」又会被先读到，
        # 而其中大部分题其实没带参考资料。
        head += " · 其中 %d 题检索无结果（rag 条件退化为裸模型）" % no_ctx
    if unevaluated:
        why = {}
        for r in results:
            e = _field(r, "error")
            if e:
                k = e.split(":")[0]
                why[k] = why.get(k, 0) + 1
        head += "（" + "、".join("%s×%d" % (k, v) for k, v in
                                sorted(why.items(), key=lambda kv: -kv[1])) + "）"
    return "%s · 平均分 %.1f%% · 平均延迟 %dms" % (head, avg * 100, lat)

def run_all(mode: str, llm, out_path: str, dry_run: bool = False) -> List[RunResult]:
    results = []
    questions = load_questions()
    for i, q in enumerate(questions, 1):
        r = run_one(q, mode, llm, dry_run=dry_run)
        results.append(r)
        mark = _mark(r)
        note = f" ({r.error})" if r.error else (
            " (检索无结果，条件退化为裸模型)" if r.retrieval == "empty" else "")
        print(f"  [{i:02d}/{len(questions)}] {r.qid}: {mark} {r.latency_ms}ms{note}")
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        for r in results:
            f.write(json.dumps(asdict(r), ensure_ascii=False) + "\n")
    line = summarize(results, mode)
    print("\n" + line)
    return results


def main():
    ap = argparse.ArgumentParser(description="基线评测运行器")
    ap.add_argument("--mode", choices=["bare", "rag", "tools"], required=True)
    ap.add_argument("--model", default="qwen3:8b")
    ap.add_argument("--out", default=None)
    ap.add_argument("--dry-run", action="store_true", help="不调 LLM，仅验证管线")
    args = ap.parse_args()

    if args.dry_run:
        class _Dry:
            model = "dry-run"
            def chat(self, prompt): return "DRY RUN"
        llm = _Dry()
    else:
        from skills.router import LLMClient
        llm = LLMClient(base_url="http://localhost:11434/v1",
                        api_key="ollama", model=args.model)

    out = args.out or str(_ROOT / "benchmarks" / "results" /
                          f"{args.mode}-{args.model.replace(':', '_')}.jsonl")
    run_all(args.mode, llm, out, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
