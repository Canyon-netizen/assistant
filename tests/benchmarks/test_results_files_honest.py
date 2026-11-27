"""benchmarks/results/*.jsonl 里的「没测」不许写成 0 分。

## 起因（2026-10-02，审 agency-orchestrator v0.7.0 的评测门禁设计时撞上）

参考设计里 `eval/gate.ts` 的头号原则是「judge 太弱时判 INCONCLUSIVE，绝不当通过」，
它的价值在于**把「没判出来」和「判出来不及格」分成两件事**。

拿我们自己的 `benchmarks/gate.py` 跑仓库里唯一那份真实结果时，拿到的却是：

    评测门禁：无法判定 (INCONCLUSIVE)
      样本数 50   胜率 50.0% (阈值 60%)   均分 0.500
      判分器：50 条中 0 条判不出分（成功率 100%）
      一致率 12%（与退化打分）

「判分成功率 100%」与实际情况矛盾。交叉表显示：

    (无 error, score=1.0) → 25 条     真答对
    (无 error, score=0.0) →  5 条     真答错
    (有 error, score=0.0) → 20 条     **judge 挂掉，根本没判分**

20/50 = 40% 的题**从未被判分**，却被当成 0 分算进胜率分母，于是报出「胜率 50%」。
而 `gate.py` 的判分失败哨兵是 **-1**（`_is_judge_failure`），这 20 条的 0.0
让哨兵从未出现 ⇒ 门禁认为 judge 50/50 健康。

**这正是 `gate.py` 自己 docstring 开篇批评的毛病**（judge 挂掉和答错都产出 0%），
只是它发生在 runner 层而不是 judge 层。

## 代码侧其实早就修好了

`benchmarks/harness/runner.py:117-125` 已经写明三态契约：

    1.0/0.5/0.0 —— 评测了，这是模型答得好/一般/差
    None + error="judge_unavailable" —— 判分器挂了，**根本没测**
    ⚠「没测」绝不能写成 0.0

`tests/g1/test_unevaluated_is_not_zero.py` 也钉住了它（115 passed）。
**漏的只有那份数据文件** —— `rag-MiniMax-M3.jsonl` 生成于 03:23，
runner 修复在 07:07，那份数据比修复早 4 小时，于是污染的分数一直留在仓库里，
谁重跑门禁谁被骗。

## 这条测试做什么

扫 `benchmarks/results/*.jsonl`，逐行验不变量：

1. 有 `error` ⇒ `score` 必须是 `null`
2. `score` 非 null ⇒ 只能是 {0.0, 0.5, 1.0}（runner 声明的三态）
3. 目录里至少有一个非 STALE 的结果文件（否则下面两条全是空过）

被污染的文件已改名成 `*.STALE-*.jsonl`（保留证据，不删），本测试跳过它们；
README.md 记着它为什么被退休。
"""

from __future__ import annotations

import json
from pathlib import Path

RESULTS = Path(__file__).resolve().parent.parent.parent / "benchmarks" / "results"

# runner.py:117-118 声明的三个「真的判过分」的值
VALID_SCORES = {0.0, 0.5, 1.0}


def _live_files() -> list[Path]:
    return sorted(
        p for p in RESULTS.glob("*.jsonl")
        if ".STALE-" not in p.name
    )


def test_there_is_at_least_one_live_results_file():
    """负控防空过：目录里一个结果文件都没有，上面两条断言就永远成立。

    这条本身不是形式主义 —— 目录被清空/改名时它会红，提醒"守卫正在空转"。
    """
    files = _live_files()
    assert files, (
        f"{RESULTS} 下没有任何非 STALE 的 *.jsonl —— "
        "下面的不变量检查会全部空过。守卫正在空转，不是数据干净。"
    )


def test_unevaluated_is_never_written_as_zero():
    offenders = []
    for f in _live_files():
        for i, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            row = json.loads(line)
            err = row.get("error") or ""
            score = row.get("score")
            if err and score is not None:
                offenders.append(f"{f.name}:{i}  error={err!r}  score={score!r}")
    assert not offenders, (
        "这些行「没判分」却被写成了数字分，会让门禁误报判分成功率 100%：\n  "
        + "\n  ".join(offenders[:10])
        + ("\n  …共 %d 条" % len(offenders) if len(offenders) > 10 else "")
    )


def test_scores_are_within_declared_three_states():
    """分值只允许 0.0/0.5/1.0（或 null）。-1 是门禁的失败哨兵，不该出现在结果里。"""
    bad = []
    for f in _live_files():
        for i, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            row = json.loads(line)
            score = row.get("score")
            if score is None:
                continue
            if score not in VALID_SCORES:
                bad.append(f"{f.name}:{i}  score={score!r}")
    assert not bad, (
        "分值超出 runner 声明的三态 {0.0, 0.5, 1.0}：\n  " + "\n  ".join(bad[:10])
    )
