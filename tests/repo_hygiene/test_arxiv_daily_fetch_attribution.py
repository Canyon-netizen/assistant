#!/usr/bin/env python3
"""判据：「0 篇新论文」必须可归因 —— 而不只是显示一个数字。

## 本轮踩的坑（2026-10-07）

`--action digest` 报「新论文: 0 篇」，我据此一路查到网络层，
中途得出两个**都错**的结论：

1. 「代码硬编码 `http://`，arXiv 转 HTTPS 后静默 301」
   ⇒ **假的**。生产代码（`skills/research/arxiv_search.py:18`）本来就是 https。
      用 http 的是**我自己的 curl 探针**，而 curl **不跟随 301** ——
      于是我测出「连 `all:electron` 都是 0 条」这个假象，
      还差点据此去改一行根本没坏的代码。
2. 「seen 去重吃掉了新论文」
   ⇒ 也不对。seen 里的 `2609.*` 与当天返回的 `2610.06576v1` 等
      **确实重叠**，实测「去重后 0 篇 · 问题 0」—— **0 篇就是正确答案**。

## 「0 篇」至少有四种成因，处方互相矛盾

| 成因 | 怎么区分 | 处方 |
|---|---|---|
| 探针自己用错协议/没跟随重定向 | 换 https + `curl -L` 复测 | 改**探针**，别改生产代码 |
| 请求全失败（限流 / DNS / 沙箱禁网） | `problems` 非空 | 重试；**不许推进 seen** |
| 全被 seen 去重 | `problems` 空 **且** 原始条数 > 0 | **什么都不用做**，这是正常结果 |
| 订阅检索式本身写错 | 原始条数就是 0 | 改 keywords |

⇒ 只看「新论文 0 篇」这一个数字，四种病因**表现一模一样**。

## 为什么本判据不碰真网络

实测跑真网络时踩到第二个坑：`skills/tests` 里有测试会**临时往真配置里
加 `smoke` 订阅**，跑完不清理。于是判据读到 `smoke`、
再报 `KeyError: 'steering'` —— 它量到的是**别人测试的残留**。

⇒ 本判据**全程注入 fake runner**：只验「0 篇能否归因」这件事，
不依赖 arXiv 在线、不读真配置内容。
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Dict, List

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from skills.research.arxiv_daily import fetch_new_detailed, queries_of  # noqa: E402

SUB = {"keywords": 'abs:"activation steering"', "max_results": 50}


def _paper(i: int) -> Dict[str, Any]:
    return {"arxiv_id": "2610.%05dv1" % i, "title": "P%d" % i,
            "abstract": "x" * 200, "published": "2026-10-07"}


# ── 四种成因，每一种都要能被区分 ──────────────────────────────────

def test_原始条数非零且被seen全吃掉时_0篇是正常的():
    """最容易被误判的一种：抓取其实**成功**了，只是没有新增。

    ⚠ 变异台实测（2026-10-07）：把下面的 `assert problems == []` 删掉，
    本用例**照样全绿** —— 因为 `assert papers == []` 覆盖了同一事实。
    ⇒ 那条断言没有**独立**判别力，记下来免得下一个人以为它守着什么。
      真正有判别力的是下面那条「全失败必须报错误」。
    """
    seen = {"2610.00000v1", "2610.00001v1"}
    papers, problems = fetch_new_detailed(
        SUB, seen=seen,
        arxiv_runner=lambda **kw: [_paper(0), _paper(1)])
    assert papers == [], "都该被 seen 去重掉"
    assert problems == [], "⚠ 去重不是错误，problems 必须为空"
    # ⇒ 「0 篇 + 无错误」= 正常，不需要任何处置


def test_请求全失败时必须报错误而不是0篇():
    """第二种：0 篇是因为一条都没拉到。**这是失败**，不能记成「没新论文」。"""
    def boom(**kw):
        raise RuntimeError("arXiv 请求失败：域名解析不通")

    papers, problems = fetch_new_detailed(SUB, seen=set(), arxiv_runner=boom)
    assert papers == []
    assert problems, "⚠ 抓取全失败却没报错 —— run_digest 会把它记成 0 篇并推进 seen，那批论文**永久丢失**"
    assert "域名解析" in problems[0]["error"]


def test_原始条数为0时才是检索式本身的问题():
    """第四种：arXiv 真的没匹配上 —— 与「全去重」在输出上可以完全一样，
    区分办法只有一个：**拿去掉重前的条数**。"""
    papers, problems = fetch_new_detailed(
        SUB, seen=set(), arxiv_runner=lambda **kw: [])
    assert papers == [] and problems == []
    # ⚠ 注意：这与「全被去重」在 papers/problems 上**完全相同**
    #    ⇒ 所以判据必须显式去查「不带 seen 时的原始条数」，别指望它自己会说话。
    raw, _ = fetch_new_detailed(
        SUB, seen=set(), arxiv_runner=lambda **kw: [_paper(7)])
    assert raw, "注入 1 篇就应当拿到 1 篇 —— 否则说明 runner 没被真的用上"


def test_部分失败也要报出来():
    """一条坏词不该拖垮其余，但**失败必须可见**。

    ⚠ 多查询式走的是 `keywords` **列表**，没有 `extra_queries` 这个键
    —— 写错键名时本条立刻变红（它量的是「多查询式真的被逐条执行」，
    而不是「有个叫 extra_queries 的东西」）。
    """
    calls = {"n": 0}

    def flaky(**kw):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("这一条坏了")
        return [_paper(calls["n"])]

    sub = {"keywords": ["q1", "q2", "q3"], "max_results": 10}
    assert queries_of(sub) == ["q1", "q2", "q3"], \
        "keywords 传列表时应拆成多条检索式"

    papers, problems = fetch_new_detailed(
        sub, seen=set(), arxiv_runner=flaky)
    assert problems, "⚠ 有条目失败却没记录 —— 用户看不到哪条订阅坏了"
    assert papers, "⚠ 一条坏词不该拖垮其余"


def test_配置解析不出检索式时必须明确报():
    """空 keywords 不是「今天没新论文」，是订阅坏了。"""
    papers, problems = fetch_new_detailed(
        {"keywords": "", "max_results": 10}, seen=set(),
        arxiv_runner=lambda **kw: [])
    assert problems, "⚠ 订阅没有 keywords 却静默返回 0 篇"
    assert queries_of({"keywords": ""}) == []


def test_判据文件记录了两种假结论():
    src = Path(__file__).read_text(encoding="utf-8")
    assert "301" in src, "必须记下 curl 不跟随 301 这个具体坑"
    assert "不跟随" in src, "必须写明探针的错误在探针自己身上"
    assert "四种" in src, "必须列全 0 篇的四种成因，否则无法归因"
    assert "别人测试的残留" in src, "必须记下真配置会被别人的测试污染"


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-v"]))