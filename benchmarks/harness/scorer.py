"""打分器：exec（跑测试）/ exact（精确匹配）/ rubric（LLM 判分）。

纪律（23-rsi-feasibility-assessment §5）：
- rubric 判分必须用独立的 judge prompt，与生成器隔离
- judge 目前用同一个本地模型 + 独立 prompt；未来换更强模型做 judge
"""
from __future__ import annotations

import re
import textwrap
from typing import Any, Dict, Optional


def _extract_code(answer: str) -> str:
    """从回答里提取代码块（若有 ``` 包裹则取内容，否则取全文）。"""
    m = re.search(r"```(?:python)?\s*\n(.*?)```", answer, re.DOTALL)
    if m:
        return m.group(1)
    return answer


def score_exec(question: Dict[str, Any], answer: str) -> float:
    """跑测试断言。测试里引用被测函数名（如 top_k_frequent）。"""
    code = _extract_code(answer)
    test = question.get("test", "")
    if not test:
        return 0.0
    # 归一化：剥掉 markdown 残留与缩进
    code = textwrap.dedent(code)
    env: Dict[str, Any] = {"__builtins__": __builtins__, "__name__": "__candidate__"}
    try:
        exec(code, env)          # 定义候选函数
        exec(test, env)          # 跑断言
        return 1.0
    except Exception:
        return 0.0


def score_exact(question: Dict[str, Any], answer: str) -> float:
    """精确匹配：answer 中是否包含参考答案。"""
    ref = str(question.get("answer", "")).strip()
    if not ref:
        return 0.0
    # 统一全角/半角与空白
    norm = lambda s: re.sub(r"\s+", "", s).replace("，", ",").lower()
    return 1.0 if norm(ref) in norm(answer) else 0.0


def score_rubric(question: Dict[str, Any], answer: str,
                 judge_fn=None) -> Optional[float]:
    """LLM 判分（延迟导入 judge 避免循环依赖）。

    ⚠ 返回类型是 **Optional[float]**：可能返回 ``None``，
    含义是「**没有任何打分信号**」，**不是 0 分**。
    下游（runner 的 `run_one`）必须把 None 记成「未评测」。
    """
    if judge_fn is None:
        try:
            from benchmarks.harness.judge import llm_judge
            judge_fn = llm_judge
        except Exception:
            # judge 不可用（无 LLM）：退化为关键词覆盖率
            return _keyword_coverage(question.get("reference", ""), answer)
    return judge_fn(question["question"], question.get("reference", ""), answer)


def _keyword_coverage(reference: str, answer: str) -> Optional[float]:
    """无 LLM 时的退化打分：参考答案中的英文术语在回答中的覆盖率。

    ⚠⚠⚠ **抽不出术语时返回 ``None``，不是 0.0。**

    这是本轮实测抓到的缺陷。真库 50 题里 **31 题抽不出任何 ≥3 字符的英文词**。

    ⚠⚠ **成因要分清，本轮我第一遍就写错了**（已更正）：
      · **30 题是 `exec` / `exact`**（code / math），它们**根本没有 `reference` 字段**
        —— 评分来自**真跑代码**或精确匹配，本来就是机械的、独立的。
        但 `_keyword_coverage("", answer)` 照样抽出 0 个词 ⇒ 原来 `return 0.0`
        ⇒ 门禁拿一个**必然「不及格」的假意见**去对照一个真跑的结论。
      · **只有 1 题是 `rubric` 且参考答案是纯中文**（`paper-006`）。
    ⇒ 所以「62% 的题被误判」这个说法**是错的**；准确说法是
      **「62% 的题拿到了一个凭空捏造的假第二意见」**。危害不在被误判的题数，
      在于**有 30 道本来独立可信的结论被一个假信号拖下了水**。

    实测后果：门禁的一致率算成 **59%**（阈值 80%）⇒ 判 INCONCLUSIVE，
    而判分器被判成「可能在乱判」。
    修好之后一致率是 **95%**（18/19）——
    ⇒ 否决**完全**来自这个函数在「无物可查」时的退化行为。

    **「没有可检查的东西」不是「检查结果是不合格」**。
    前者是「不知道」，后者是「知道且不及格」，两者混起来会让
    **环境问题伪装成质量结论**。

    ⚠ 另外抽出的术语常常只有 1~2 个（实测 19 题里 6 题 ≤2 个），
      此时覆盖率只能取 0 / 0.5 / 1 —— 判别力很弱。
      **它只能当粗筛，不能当判分器的仲裁者。**
    """
    terms = set(re.findall(r"[A-Za-z][A-Za-z0-9_\-]{2,}", reference))
    if not terms:
        # ⚠ 「无词可查」= 不知道，不是 0 分。见上面那段实测。
        return None
    hit = sum(1 for t in terms if t.lower() in answer.lower())
    return round(hit / len(terms), 3)


def score_answer(question: Dict[str, Any], answer: str, judge_fn=None) -> float:
    kind = question.get("scoring", "rubric")
    if kind == "exec":
        return score_exec(question, answer)
    if kind == "exact":
        return score_exact(question, answer)
    return score_rubric(question, answer, judge_fn)
