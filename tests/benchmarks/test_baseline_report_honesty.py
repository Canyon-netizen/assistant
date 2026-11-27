"""基线报告「不许断言它没测过的事实」的守卫。

为什么这一组值得单独存在
------------------------
2026-10-02 实测发现两处**同一个病**：报告的头部和表格在陈述
它没有测量过的东西。

1. 头部写死：`--model` 默认值是 `"qwen3:8b"`，日期是 f-string 里的字面量
   `2026-09-25`。于是**一份纯 --dry-run、根本没调过任何模型的产物**，
   生成的报告照样署着「模型: qwen3:8b / 日期: 2026-09-25」。

2. 表格把管线自检当基线：本仓入库过的
   `benchmarks/results/bare-qwen3_8b.jsonl`（2026-09-20 旧版 runner 产物）
   50 行全是 `model: "dry-run"` 却 `score: 0.0` + `error: ""`，
   `compute_coverage` 只认 `score is None`，于是判成「50/50 全评测过」，
   报告渲染出「裸模型 50/50 · 0.0% · 0ms」。
   读者拿它和 +RAG 的 83.3% 一比，得到的结论是「框架值 83 分」——
   而真实情况是**裸模型那一组根本没跑**。

判据
----
评测报告的每个数字都必须能从产物数据推出来。
凡是数据里推不出来的字段，就该渲染成「—」，而不是一个像模像样的默认值。

**负控是这套测试的关键**：前 7 条全都在测「不该算数的时候别算数」，
如果只写它们，把 `is_evaluated` 改成**恒假** `return False` 会让前 7 条
全部照过 —— 那时这套测试就成了「永远绿」的假象。所以第 8~10 条必须证明
**真被评测过的行仍然算数**。

变异实测（两个方向都得抓，两个方向的抓法不同）：

| 变异 | 抓住它的是谁 |
|---|---|
| `is_evaluated` → `return True` | 5 条「不该算数」用例（dry-run 全被算成评测过） |
| `is_evaluated` → `return False` | **只有 2 条，全在负控里**，其余 7 条照样绿 |

⇒ 负控专门负责「恒假」这一侧。少了它，一份真实评测数据会被静默判成
「一题都没测」，而报告看起来完全正常。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from benchmarks.baselines.report import (  # noqa: E402
    compute_stats, describe_model, generate_markdown, load_results,
)
from benchmarks.baselines.scorer import compute_coverage  # noqa: E402


def _行(qid, *, model, score, error="", answer="x"):
    """造一行结果，字段名与 runner 的 BaselineResult 一致。"""
    return {"qid": qid, "mode": "bare", "model": model, "answer": answer,
            "latency_ms": 10, "score": score, "error": error, "retrieval": ""}


def _写(tmp_path, 名字, 行们):
    p = tmp_path / 名字
    p.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in 行们),
                 encoding="utf-8")
    return str(p)


class Test报告头不许编造:
    def test_纯dryrun不冒模型名(self, tmp_path):
        """50 题全没评测过 ⇒ 头部不能说出一个模型名。"""
        行们 = [_行(f"q{i}", model="dry-run", score=None, error="dry_run")
                for i in range(50)]
        stats = compute_stats(load_results(_写(tmp_path, "d.jsonl", 行们)))
        md = generate_markdown(stats)

        assert "qwen3:8b" not in md, "报告头冒出了一个没测过的模型名"
        assert "没有一题被评测过" in md
        # 也不能把 model 字段的字面值 "dry-run" 当模型名报上去
        assert "**模型**: dry-run" not in md

    def test_模型名从数据里读出来(self, tmp_path):
        """给了真模型名，头部就该是它 —— 证明上一条不是「反正都不写」。"""
        行们 = [_行(f"q{i}", model="MiniMax-M3", score=1.0) for i in range(3)]
        路径 = _写(tmp_path, "r.jsonl", 行们)

        assert describe_model(load_results(路径)) == "MiniMax-M3"
        md = generate_markdown(compute_stats(load_results(路径)))
        assert "**模型**: MiniMax-M3" in md

    def test_日期不再硬编码且可覆盖(self, tmp_path):
        行们 = [_行("q1", model="M", score=1.0)]
        路径 = _写(tmp_path, "r.jsonl", 行们)
        stats = compute_stats(load_results(路径))

        assert "2026-09-25" not in generate_markdown(stats), \
            "日期还是那个写死的字面量"
        assert "2026-10-02" in generate_markdown(stats, date="2026-10-02"), \
            "--date 传了却没生效"


class Test陈旧产物不许冒充基线:
    """2026-09-20 那份入库产物的形状：model=dry-run 却 score=0.0。"""

    @pytest.fixture
    def 旧形状(self, tmp_path):
        return _写(tmp_path, "stale.jsonl",
                   [_行(f"q{i}", model="dry-run", score=0.0, error="",
                         answer="DRY RUN") for i in range(50)])

    def test_零分不等于评测过(self, 旧形状):
        cov = compute_coverage(load_results(旧形状))
        assert cov["evaluated"] == 0, \
            "这 50 行一题都没真跑过，却按 score=0.0 算成评测过了"
        assert cov["unevaluated"] == 50

    def test_未评测要给出原因(self, 旧形状):
        """unevaluated=50 而 reasons={} 会让报告无从解释，必须带原因。"""
        cov = compute_coverage(load_results(旧形状))
        assert cov["reasons"] == {"dry-run": 50}

    def test_表格不渲染成0分基线(self, 旧形状):
        md = generate_markdown(compute_stats(load_results(旧形状)))
        行们 = [ln for ln in md.splitlines() if ln.startswith("| 裸模型")]
        assert 行们, "表格里没有裸模型这一行，报告形状变了，先看渲染结果"
        assert "0/50" in 行们[0] and "未评测" in 行们[0], \
            f"仍然渲染成已评测的 0 分基线：{行们[0]}"


class Test负控_真评测过的仍然算数:
    """**这一类是上面 7 条的判据来源，删掉整套测试就退化成「恒假也全绿」。**

    变异实测：`is_evaluated` 改成 `return False` 时，本类 2 条红、
    其余 7 条全绿 —— 也就是说只靠「不该算数」的用例，一个「把所有行都
    当没测」的 bug 可以完全隐形。真实数据被静默判成「一题都没测」时，
    报告渲染出来是 `0/50 · 未评测`，看上去还挺诚实。
    """

    def test_有分数没报错的行算评测过(self):
        行们 = [
            _行("q1", model="MiniMax-M3", score=1.0),
            _行("q2", model="MiniMax-M3", score=0.0),   # 真答错了
            _行("q3", model="MiniMax-M3", score=None, error="judge_unavailable"),
        ]
        cov = compute_coverage(行们)
        assert cov["evaluated"] == 2, "真跑过的 2 题被误判成没测"
        assert cov["unevaluated"] == 1
        assert cov["reasons"] == {"judge_unavailable": 1}

    def test_真数据的准确率不受影响(self):
        """答错的那题必须按 0 分计入平均，而不是被当成没测而消失。"""
        行们 = [_行("q1", model="M", score=1.0), _行("q2", model="M", score=0.0)]
        stats = compute_stats(行们)
        assert stats["evaluated"] == 2
        assert stats["accuracy"] == 0.5, \
            f"平均分被算成了 {stats['accuracy']}，答错的题不该从分母里消失"

    def test_空输入不崩(self):
        assert compute_coverage([])["total"] == 0
        assert generate_markdown(compute_stats([])).startswith("# 基线报告")
