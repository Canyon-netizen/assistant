"""基线评测运行器（G1）：三组对比（裸模型 / +RAG / +Tools）。

用法：
    python3 benchmarks/baselines/runner.py --mode bare --model qwen3:8b
    python3 benchmarks/baselines/runner.py --mode bare --dry-run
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
class BaselineResult:
    qid: str
    mode: str  # bare / rag / tools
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
    #   "empty" 表示 rag 组这道题没拿到任何参考资料，条件退化成了裸模型。
    #   不记它的话，表格上的 RAG 数字可能整组都是裸模型的数字。
    retrieval: str = ""
    # ⚠⚠ 2026-10-06 新增：**谁在判分**（`judge_identity()` 的输出）。
    #   每条记录都带，包括没被判分的那几条。
    #
    #   为什么必须有：**同一个模型自评自判有系统性偏好偏差**，
    #   而本仓默认就是这种情况（被测与判分都是应用里配的那个模型）。
    #   产物里不写这一行，读的人就会把「自评分」当成「客观分」——
    #   比分数偏高更严重的问题是**结论的可靠性被隐藏了**。
    #
    #   ⚠⚠ 本字段**必须与 `benchmarks/harness/runner.py` 的那份同源**。
    #     本轮第一次只加了 harness 那份，跑完基线才发现产物里
    #     `judge=None` —— 因为**实际产基线的是本文件**，
    #     两份 runner 并存而我只修了一份。
    #     ⇒ 这正是 `docs/experiments/llm-exp-method.md` 5.15
    #       「同一个量写了两遍、两遍不一样、而哪一个错都不会自己暴露」。
    #     判据 `test_both_runners_record_judge_identity` 钉住两份一起改。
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
    p = Path(path) if path else _HERE.parent / "harness" / "questions.jsonl"
    with open(p, encoding="utf-8") as f:
        return [json.loads(ln) for ln in f if ln.strip()]


def _build_prompt(question: Dict[str, Any], mode: str) -> tuple:
    """按模式构造提问（rag/tools 模式在此注入上下文）。

    ⚠ 2026-10-02 改：原来只返回 prompt，检索拿不到东西时**静默** `return q`
    （退化成裸模型），结果文件里一个字都没记。于是「RAG 组」的分数可能
    其实是裸模型组的分数，表格上看不出来。

    现在返回 `(prompt, 检索情况)`，检索情况 ∈
        ""      —— bare 模式 / 与检索无关
        "ok"    —— 真的注入了参考资料
        "empty" —— 检索跑了但**一条都没召回**，rag 条件实际没生效
    「empty」不区分「库里没有」和「FTS 查询挂了」：indexer/search.py 把
    异常吞成 `[]`，到这一层已经分不出来了。把那个区分补上是另一轮的事
    （要动 retrieve() 的返回契约）。这里只如实说「没拿到上下文」。

    ⚠ 本文件与 benchmarks/harness/runner.py 是两套几乎相同的实现
      （93 行不同），改动必须**两边同时**做 —— 只改一个，
      另一个照样静默降级，而测试只会打到被改的那个。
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
            logger.debug("Ignored error in benchmarks/baselines/runner.py:111: %s", _exc)
        return q, "empty"
    if mode == "tools":
        try:
            from skills.router import SkillRouter  # type: ignore
            router = SkillRouter(use_llm=False)  # 规则路由
            plan = router.plan(q)
            if plan and plan.get("selected_skill"):
                result = router.reg.call(plan["selected_skill"],
                                         **(plan.get("params") or {}))
                result_text = json.dumps(result, ensure_ascii=False,
                                         default=str)[:3000]
                return ("工具 %s 的执行结果：\n%s\n\n请基于以上工具结果完成任务：%s"
                        % (plan["selected_skill"], result_text, q)), "ok"
        except Exception as _exc:
            logger.debug("Ignored error in benchmarks/baselines/runner.py:127: %s", _exc)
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
            dry_run: bool = False) -> BaselineResult:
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
            return BaselineResult(question["id"], mode, getattr(llm, "model", "?"),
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
            return BaselineResult(question["id"], mode, getattr(llm, "model", "?"),
                        answer, latency, None,
                        "judge_unavailable:" + (last_failure_reason() or "unknown"),
                        retrieval, judge=judge_id, corpus=corpus)
        return BaselineResult(question["id"], mode, getattr(llm, "model", "?"),
                   answer, latency, score, "", retrieval, judge=judge_id, corpus=corpus)
    except Exception as e:
        return BaselineResult(question["id"], mode, getattr(llm, "model", "?"),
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

def _筛题(questions, task):
    """按题目 `type` 筛（`--task` 的语义）。

    ⚠ 2026-10-07 新增。`benchmark_runner` 的配置一直有 `tasks` 这一轴，
    而**本 runner 之前根本没有选集的开关** ⇒ 「换个基准跑一遍」做不到。
    ⚠ `paper/code/math` 是 `benchmarks/harness/questions.jsonl` 里真实的
      `type` 取值（实测 20/20/10），不是本仓发明的名字。
    ⚠ 筛不出来时**报错而不是静默跑全部** ——
      静默跑全部会让「我以为只跑了 paper」与实际跑的集合不一致，
      而这种不一致在结果表上看不出来。
    """
    if not task:
        return questions
    hit = [q for q in questions if str(q.get("type", "")) == task]
    if not hit:
        有什么 = sorted({str(q.get("type", "")) for q in questions if q.get("type")})
        raise SystemExit("--task %r 没有匹配的题目；可用的 type：%s" % (task, 有什么))
    return hit


def run_all(mode: str, llm, out_path: str, task: str = "",
            dry_run: bool = False) -> List[BaselineResult]:
    results: List[BaselineResult] = []
    questions = _筛题(load_questions(), task)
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


def _make_llm(args):
    """按参数或 app 的真实配置造 LLM 客户端。

    为什么不再写死 ollama：2026-10-01 实测发现这个 runner 只能跑本地模型，
    而项目早已改用云端模型。

    ⚠ 2026-10-01 修正本注释的诊断：原文写「results/ 里唯一一份基线是
    `bare-qwen3_8b`（9-20，本地模型）」——**这个诊断是错的**。
    逐行读那份文件后发现，它 50 行的 answer 全是字面量 "DRY RUN"，
    而且**记录自己的 model 字段写的就是 "dry-run"**，只有文件名写着 qwen3_8b。
    它是 --dry-run 的管线自检残留，不是任何模型的基线，
    连「旧本地模型的基线」都算不上 —— 文件名在撒谎。

    所以真实情况比原注释说的更糟：**当前实际配置没有任何基线**。
    没有基线就无法回答「这轮改动让答案质量变好了还是变坏了」。

    直接复用 `app.backend.chat.build_llm_client()`：它已经处理了
    ollama / OpenAI 兼容 / Anthropic 原生三种协议与 base_url 归一化，
    评测和线上跑的是同一套连接参数 —— 这才是可比的前提。
    """
    try:
        from app.backend.chat import build_llm_client
    except Exception as e:
        return None, "依赖缺失: %s: %s" % (type(e).__name__, e)

    # ⚠⚠⚠ 2026-10-07 修一个「给了 --model 就静默改掉连接」的坑。
    #
    # 原来：
    #     if args.base_url or args.model:
    #         return LLMClient(base_url=args.base_url or "http://localhost:11434/v1",
    #                          api_key=args.api_key or "ollama", ...)
    # ⇒ **只给 `--model` 也会掉进这条分支**，于是
    #   「换模型名」被翻译成了「换协议 + 换地址 + 换 key」。
    #   本机实测 localhost:11434 是 connection refused，
    #   而真正在用的是远端 provider ⇒ 一条命令静默打到一个不存在的服务上。
    #
    # ⇒ 现在：**只有显式给了 `--base-url` / `--api-key` 才改连接**；
    #   `--model` 只改模型名，连接参数一律来自 app 的真实配置。
    #   这与本函数的 docstring 一致：「评测和线上跑的是同一套连接参数」。
    if args.base_url or args.api_key:
        from skills.router import LLMClient
        return LLMClient(base_url=args.base_url or "http://localhost:11434/v1",
                         api_key=args.api_key or "ollama",
                         model=args.model or "qwen3:8b"), ""

    client, reason = build_llm_client()
    if client is None:
        return None, reason or "build_llm_client() 没给出原因"
    if args.model and getattr(client, "model", None) != args.model:
        # ⚠ 只换模型名，并如实说换过了 ——
        #   悄悄换掉而报告里还写着旧模型名，那张基线表就没法比了。
        try:
            client.model = args.model
        except Exception:                       # noqa: BLE001
            return None, "客户端不接受改 model（%r）" % (args.model,)
    return client, ""


def main():
    ap = argparse.ArgumentParser(description="基线评测运行器")
    ap.add_argument("--mode", choices=["bare", "rag", "tools"], required=True)
    ap.add_argument("--task", default="",
                    help="只跑某一类题（questions.jsonl 的 type：paper/code/math）；"
                         "不给就跑全部 50 题。筛不中会报错，不会静默跑全部")
    ap.add_argument("--model", default=None,
                    help="不给就用 app 的真实配置（推荐，评测和线上才可比）")
    ap.add_argument("--base-url", default=None)
    ap.add_argument("--api-key", default=None)
    ap.add_argument("--out", default=None)
    ap.add_argument("--dry-run", action="store_true", help="不调 LLM，仅验证管线")
    args = ap.parse_args()

    if args.dry_run:
        class _Dry:
            model = "dry-run"

            def chat(self, prompt):
                return "DRY RUN"
        llm = _Dry()
    else:
        llm, reason = _make_llm(args)
        if llm is None:
            print("无法构造 LLM 客户端：%s" % reason)
            print("提示：基线必须跑在**你实际在用的那个模型**上，"
                  "否则数字不能用来判断改动是变好还是变坏。")
            print("  · 用 app 的真实配置：默认行为即可（读 ASSISTANT_DATA_DIR 下的 config.json）")
            print("  · 显式指定：--base-url / --api-key / --model")
            print("  · 先看管线不调模型：--dry-run")
            raise SystemExit(2)

    # 文件名要含模型名，否则不同模型的基线会互相覆盖。
    # 不给 --model 时（用 app 真实配置）从客户端取模型名。
    _m = args.model or getattr(llm, "model", "") or "app-config"
    out = args.out or str(_ROOT / "benchmarks" / "results" /
                          f"{args.mode}-{_m.replace('/', '_').replace(':', '_')}.jsonl")
    run_all(args.mode, llm, out, task=args.task, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
