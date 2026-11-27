#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""workflows/tests/test_output_lacks.py —— `output_lacks` 条件的守卫。

# 为什么要有这个条件（实测依据，不是「感觉更严谨」）

49 次真实调用（MiniMax-M3，`.cache/probe/calib_runs.jsonl`）把
`output_min_chars` 的作用范围量出来了：

| 模板 | 成功产出 | 翻车产出 | 长度可分？ |
|---|---|---|---|
| `method_contrast` | 2346–3801 | 3339 | ✗ 落在正中 |
| `repro_bench` | 1071–1595 | 985, **1680** | ✗ 比全部真产出都长 |
| `citation_audit` | 1451, 1479 | 1123, **1451** | ✗ 完全重叠 |
| `daily_paper_digest` | 346–444 | 214, 227 | ✓ |
| `paper_deep_read` | 2688, 3714 | 1048, 1257 | ✓ |

⇒ 真 LLM 翻车时产出的是**结构化礼貌拒绝**（带小标题、有条理），
不是短输出。模板注释里「翻车约 80 字符」那个前提不成立
（那个形态更像 `_DegradableLLM` 的降级话术，不是真模型翻车）。

而 `«未解析:` 这个标记是可分的：

| | 成功产出 | 翻车产出 |
|---|---|---|
| 含 `«未解析:` | **0 / 21** | 3 / 9 |

⇒ 高精度（零误杀）、召回 1/3。**不是长度的替代品**，是补那 1/3 的。

# 最要紧的语义（都有判据守着）

1. **不得**引入「永远通过」的条件：空列表必须在**加载期**报错。
   「永远通过」与「没验收」在界面上长得一样，正是本项目在治的病。
2. 命中时 detail 必须**说清命中哪个标记** —— 下一句是「上游哪步没产出」，
   不告诉他命中了什么等于让他自己猜。
3. detail **不许编造原因**：同一个条件名可能被拿去挡占位符，也可能被拿去
   挡业务词（`未复现`），引擎不知道模板作者的意图。
4. `output_lacks` 命中**不中断**后续步骤、不参与 `on_error`
   —— 它是「跑成了但不达标」，和 `output_min_chars` 同级。
5. 参数非法时求值器**不许抛**，返回 failed（整个模块的契约）。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from workflows.engine import (ACCEPT_CONDITIONS, check_accept_spec,  # noqa: E402
                              evaluate_acceptance)

UNRESOLVED = "«未解析:"


# ═════════════ ① 基本语义 ═════════════

def test_不含标记时通过():
    v, d = evaluate_acceptance({"output_lacks": UNRESOLVED},
                               "这是一份正常的分析报告，说了很多话。")
    assert v == "passed", d
    assert d == ""


def test_含标记时不达标_并说清命中哪个():
    body = "# 论文复现报告\n\n## 1. 仓库与环境\n未提供官方仓库地址。\n" \
           "三路核查均返回 `«未解析:steps.*.result»`。\n"
    v, d = evaluate_acceptance({"output_lacks": UNRESOLVED}, body)
    assert v == "failed", d
    # detail 必须带出**命中的那个标记**本身
    assert UNRESOLVED in d, "detail 没说是哪个标记命中了：%r" % d
    assert "output_lacks" in d, "detail 没说是哪条条件没过：%r" % d


def test_列表里任一命中即不达标():
    v, _ = evaluate_acceptance({"output_lacks": ["未复现", UNRESOLVED]},
                               "本次未复现，因为缺少环境。")
    assert v == "failed"

    # ⚠ 这里的**测试数据**第一版写成「含占位符但不写未复现：…」——
    #   而「未复现」正是被测标记之一，子串命中，判据红。
    #   **判据造的数据不能污染它自己要测的维度**（同族：判据造的数据必须
    #   和它守护的阈值同量级）。现在测试文本里完全不出现「未复现」三个字。
    v2, d2 = evaluate_acceptance({"output_lacks": ["未复现", UNRESOLVED]},
                                 "只有占位符：«未解析:steps.a.result»")
    assert v2 == "failed"
    assert UNRESOLVED in d2, "报的应该是实际命中的那个：%r" % d2
    assert "未复现" not in d2, "把没命中的标记也报出来了：%r" % d2


def test_单串与单元素列表等价():
    a = evaluate_acceptance({"output_lacks": "未复现"}, "未复现")
    b = evaluate_acceptance({"output_lacks": ["未复现"]}, "未复现")
    assert a[0] == b[0] == "failed"


# ═════════════ ② 不得引入「永远通过」的条件 ═════════════

@pytest.mark.parametrize("bad", [
    [],                    # 空列表 = 永远不会失败 = 恒通过
    ["", ],                # 空串在所有文本里都命中，形同虚设
    ["   "],               # 只有空白，模板作者多半手滑
    "",                    # 空串
    "   ",
    123,                   # 数字
    {"a": 1},              # 映射
    ["ok", 42],            # 列表里混进非字符串
])
def test_非法参数在加载期就报错(bad):
    """加载期报错，不是求值期 —— 模板作者跑一次就知道自己写错了。

    ⚠ 这条是**反退化**守卫：`output_lacks: []` 若被接受，那一步就变成
      「一个永远通过的条件」。而界面上「永远通过」与「没验收」一样，
      正是本项目在治的病（静默忽略 = 假绿）。"""
    with pytest.raises(ValueError) as e:
        check_accept_spec({"id": "s", "accept": {"output_lacks": bad}})
    assert "output_lacks" in str(e.value), str(e.value)


def test_非法参数在求值期返回failed而不是抛():
    """绕过加载期直接送进来的 spec（第三方调用/测试）不许把求值器炸掉。"""
    v, d = evaluate_acceptance({"output_lacks": []}, "任何输出")
    assert v == "failed", "参数非法却判成通过 = 恒通过条件"
    assert "output_lacks" in d, d


# ═════════════ ③ detail 不许编造原因 ═════════════

def test_detail不许编造原因():
    """`未复现` 是业务词，不是占位符。

    detail 若写死「多半是上游步骤没产出」，那对用这个条件挡业务词的模板
    就是误导 —— 引擎并不知道模板作者的意图。"""
    v, d = evaluate_acceptance({"output_lacks": "未复现"},
                               "仓库地址未提供，未复现。")
    assert v == "failed"
    for wrong in ("占位符", "上游步骤", "多半"):
        assert wrong not in d, \
            "detail 掺了引擎无从知道的原因 %r：%r" % (wrong, d)


# ═════════════ ④ 条件表自身的约定 ═════════════

def test_新条件在表里且有说明():
    assert "output_lacks" in ACCEPT_CONDITIONS
    assert ACCEPT_CONDITIONS["output_lacks"].strip()


def test_条件表顺序不影响加载():
    # 未知键必须报错（含本文件刚加的这条 —— 防止有人把 ACCEPT_CONDITIONS
    # 改成一个普通 dict 的副本，绕开登记）
    with pytest.raises(ValueError):
        check_accept_spec({"id": "s", "accept": {"output_lacks_typo": "x"}})
