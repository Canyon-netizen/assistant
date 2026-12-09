#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""workflows/tests/test_find_repo_zero_results.py —— 「搜了但一个候选都没有」不许画绿灯。

# 这个文件守的是什么

`repro_bench.yaml` 的第 ① 步 `find_repo` 调 `github_search`，
产出就是「候选仓库」。实测（`.cache/probe/probe_find_repo_zero.py`，
走真 `_classify_result`）：

    搜到 3 个          {"total": 3, ..., "data": [3 条]}        判 ok  → ✅
    一个都没搜到      {"total": 0, ..., "data": []}            判 ok  → ✅  ← 问题在这
    网络失败          {"error": "HTTP 403 rate limited"}        判 failed

⇒ 用户填了论文标题，搜完一个候选都没有，步骤行照样 ✅。
  与 `method_contrast` 的 `papers_a`（`arxiv_search` 0 篇）是同一族，
  那里已经有 `output_contains: '"arxiv_id"'`，这里原本没有。

# 三条判据各管一件不能互相替代的事

  ① 0 条 ⇒ 验收判红、3 条 ⇒ 判绿（用真 `evaluate_acceptance` + 真返回形状）
  ② **默认路径根本不求值验收**（`paper_title` 空 ⇒ error ⇒ failed）
     —— 这一条是拿来排除「假红」的，与 ① 同样重要。
     守卫只有在**不会恒红**的前提下才配加上。
  ③ 报告把「没找」与「没给」分开说（用户给了标题却没搜到，
     不许写成「未提供仓库地址」）

⚠ 这份文件**不测** github_search 本身（那是 skill 的事），
  它守的是「模板有没有把 skill 的 0 结果当成成功」。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from skills.research import github_search as gs  # noqa: E402
from workflows.engine import _classify_result, evaluate_acceptance  # noqa: E402

TEMPLATE = ROOT / "workflows" / "templates" / "repro_bench.yaml"


@pytest.fixture(scope="module")
def spec() -> dict:
    return yaml.safe_load(TEMPLATE.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def find_step(spec) -> dict:
    return next(s for s in spec["steps"] if s["id"] == "find_repo")


@pytest.fixture(scope="module")
def report_prompt(spec) -> str:
    return next(s for s in spec["steps"] if s["id"] == "report")["prompt"]


# github_search.run 的三种**真实**返回形状（照抄 skills/research/github_search.py 的返回值，
# 不是另编一份 —— 另编一份就测不到「这个形状里恰好没有 error 键」这件事）
FOUND = {
    "total": 2,
    "query": "attention is all you need",
    "data": [
        {"full_name": "lucidrains/x-transformers", "owner": "lucidrains",
         "description": "X-Transformers", "html_url": "https://github.com/x",
         "stars": 100, "forks": 20, "language": "Python", "topics": [],
         "pushed_at": "2026-01-01", "archived": False},
        {"full_name": "kimiyoung/transformer-xl", "owner": "kimiyoung",
         "description": "Transformer-XL", "html_url": "https://github.com/y",
         "stars": 800, "forks": 100, "language": "Python", "topics": [],
         "pushed_at": "2026-01-01", "archived": False},
    ],
}
EMPTY = {"total": 0, "query": "obscure position paper xyzzy", "data": []}
NETWORK_ERR = {"error": "HTTP 403 rate limited", "data": [], "total": 0,
               "query": "q"}
NO_QUERY = {"error": "需要 query 或 paper_title 参数之一", "data": [],
            "total": 0}


def _dump(result) -> str:
    """验收条件作用在步骤产出的字符串上（引擎把 dict 序列化成这个）。"""
    return json.dumps(result, ensure_ascii=False, default=str)


class TestZeroResultsIsNotSuccess:
    def test_0条判红_3条判绿(self, find_step):
        acc = find_step.get("accept")
        assert acc, "find_repo 没声明验收 —— 搜到 0 个候选会画绿灯"
        verdicts = {}
        for name, result in (("搜到2条", FOUND), ("0条", EMPTY)):
            status, _ = _classify_result(result)
            assert status == "ok", (
                "%s 这一步本身判级不是 ok，下面测的就不是验收而是判级了" % name
            )
            verdict, _why = evaluate_acceptance(acc, result)
            verdicts[name] = verdict
        assert verdicts["搜到2条"] == "passed", "真搜到候选却被判红 ⇒ 守卫过宽"
        assert verdicts["0条"] == "failed", (
            "一个候选都没搜到却被判绿 —— 步骤行会画 ✅，"
            "而这一步的产出就是候选仓库"
        )

    def test_守卫条件不依赖我手抄的键名(self, find_step):
        """条件里的键必须**真的**出现在 `_normalize_repo` 的返回里。

        手抄 `'"full_name"'` 有可能哪天字段改名了而守卫变成永假 ——
        永假的守卫比没有守卫更坏（它让人以为这一步被守住了）。

        ⚠ 第一版这条**没有判别力**：它只断言夹具 `FOUND` 里有这个键，
        而夹具是自己写的 ⇒ 改模板的守卫条件它照样绿。
        ⇒ 现在改成拿**生产函数**的返回去撞守卫条件：
          ① 条目形状由 `gs._normalize_repo` 现场造，不手抄
          ② 再拿守卫条件里的字面量去命中那份现场产物
        这样「字段改名」会真的把这条打红。
        """
        raw = {
            "full_name": "lucidrains/x-transformers", "stargazers_count": 100,
            "forks_count": 20, "language": "Python", "topics": ["nlp"],
            "pushed_at": "2026-01-01", "archived": False,
            "owner": {"login": "lucidrains"},
            "description": "X-Transformers",
            "html_url": "https://github.com/lucidrains/x-transformers",
        }
        produced = gs._normalize_repo(raw)
        cond = find_step["accept"]["output_contains"]
        assert cond.strip('"') in produced, (
            "守卫条件 %r 里的字段名不在 _normalize_repo 的真实返回里 "
            "（实际字段：%s）⇒ 守卫会永假" % (cond, sorted(produced))
        )
        # 且空列表的转储里不该出现同一个字面量
        assert cond.strip('"') not in _dump(EMPTY), (
            "空列表的转储里居然出现了 %r，这条守卫永远判红" % cond
        )

    def test_默认路径不会恒红(self, find_step):
        """`paper_title` 默认空 ⇒ 走 error 路径 ⇒ failed ⇒ 验收不被求值。

        这是本守卫敢加的前提。没有它，「恒红的守卫比没有守卫更坏」
        （method_contrast.metric_table 那个被撤掉的草案就是这个下场）。
        """
        assert spec_default() == "", "paper_title 的默认值不是空串了"
        status, err = _classify_result(NO_QUERY)
        assert status == "failed", (
            "缺 paper_title 时判级变成了 %s ⇒ 验收会被求值 ⇒ 默认路径恒红"
            % status
        )
        assert err, "失败时必须带原因，否则界面上是一条没解释的红"

    def test_0条判partial而不是failed(self, find_step):
        """0 条是**完整的检索结果**，不是故障。

        判 partial（⚠️）⇒ 界面上是「⚠️ 部分完成」，
        意思读作「需要人工介入」；判 failed 会把一次成功的检索说成报错，
        且和 network 失败那种真故障混在一起。
        """
        status, _ = _classify_result(EMPTY)
        assert status == "ok", (
            "0 条不该在 skill 层判 failed（那是 skill 的语义，不是模板的）；"
            "模板用 accept 把它显示成 ⚠️ 就够。当前判级是 %s" % status
        )
        acc = find_step["accept"]
        verdict, _ = evaluate_acceptance(acc, EMPTY)
        assert verdict == "failed", "验收负责把它降级，判级不用动"


class TestReportDistinguishesNotGivenFromNotFound:
    def test_报告必须把没找与没给分开(self, report_prompt):
        assert "未搜到" in report_prompt, (
            "报告提示里没有「搜了但没搜到」这一档"
        )
        assert "一个候选都没搜到" in report_prompt or "一个候选" in report_prompt

    def test_不许把没搜到写成未提供(self, report_prompt):
        """用户给了标题却没搜到 ≠ 用户没给标题。

        两者对使用者的含义不同：后者是「你还没给信息」，
        前者是「系统找了，没找到，你得自己去确认」。
        """
        assert "不要**写成「未提供仓库地址」" in report_prompt or \
               "不要写成「未提供仓库地址」" in report_prompt, (
            "报告提示必须明确禁止把「搜了没搜到」写成「未提供仓库地址」"
        )


def spec_default() -> str:
    return str(yaml.safe_load(
        TEMPLATE.read_text(encoding="utf-8")
    )["params"]["paper_title"]["default"])
