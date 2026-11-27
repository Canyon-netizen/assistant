#!/usr/bin/env python3
# tests/workflows/test_condition_rejected.py
#
# `condition` 在**引擎加载期**必须响亮拒绝（2026-10-02）。
#
# 实测的现状（修复前）：`condition` 被 `WorkflowParser` 解析进
# `NodeDefinition`、`to_dict()` 也照写回去，但 `run_workflow` **从不读它** ——
# 模板作者写了条件、看到 run 报 ok，**以为条件生效了**。
# 静默忽略比不支持更糟：`on_error: retry:N` 当年也没实现，
# 但它至少在运行期响亮失败（engine.py 的 on_error 策略那段，2026-10-01 定的）。
#
# 放在哪也是踩过弯路的：
#   · 第一版放 `WorkflowParser`（加载期拒绝）→ 打破了既有的
#     `test_parse_dict_node_condition`（它断言 condition 被解析保留）。
#     那条测试是对的：解析器照 `on_error` 的范式**保留字段**是对的。
#   · 第二版挪到运行期 → 与 `engine.py` 里 `type: branch` 那段的既定
#     理由（「跑到一半才失败意味着前面的步骤已经执行过了」）冲突。
#   ⇒ 定稿：**解析器照常解析，引擎加载期拒绝**。两条路径各司其职。
"""condition 不能被静默忽略。"""

import sys
from pathlib import Path

import pytest
import yaml

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from workflows.engine import run_workflow  # noqa: E402
from workflows.parser import WorkflowParser  # noqa: E402

带条件 = {
    "name": "wf",
    "steps": [
        {"id": "a", "type": "prompt", "prompt": "第一步"},
        {"id": "b", "type": "prompt", "prompt": "写了条件的一步",
         "condition": "steps.a.status == 'ok'", "depends_on": ["a"]},
    ],
}

不带条件 = {
    "name": "wf",
    "steps": [
        {"id": "a", "type": "prompt", "prompt": "第一步"},
        {"id": "b", "type": "prompt", "prompt": "第二步", "depends_on": ["a"]},
    ],
}


def _落盘(tmp_path, data, 名="wf.yaml"):
    p = tmp_path / 名
    p.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    return str(p)


# ── 解析器：照常保留字段（与 on_error 同范式）──

def test_解析器照常保留condition():
    """解析器**不该**拒绝。既有 `test_parse_dict_node_condition` 也这么断言。

    拒绝放在引擎，因为引擎才是「不消费这个字段」的那一方。
    """
    sp = WorkflowParser().parse_dict(dict(带条件))
    assert sp.nodes[1].condition == "steps.a.status == 'ok'"


# ── 引擎：加载期响亮拒绝 ──

def test_引擎加载期拒绝condition(tmp_path):
    with pytest.raises(ValueError) as e:
        run_workflow(_落盘(tmp_path, 带条件))
    文 = str(e.value)
    assert "condition" in 文, 文
    # ⚠ 判据必须能区分「点名了 step b」和「只是消息里恰好有小写 b」。
    #   第一版写的是 `"b" in 文`，而消息里引用了 `branching.py` ——
    #   小写 b 天然在，**恒真**。变异实测把 `% s.get("id", ...)` 删掉
    #   之后这条照样绿。改成带前缀的 "step b" 才真的在点名。
    assert "step b" in 文, "没点名是哪个 step：%s" % 文


def test_报错要说明是本引擎没实现而不是你写错了(tmp_path):
    """只说「非法」等于让模板作者去猜是不是自己拼错了。"""
    with pytest.raises(ValueError) as e:
        run_workflow(_落盘(tmp_path, 带条件))
    文 = str(e.value)
    assert "尚未实现" in 文, 文
    # 必须说明「此前是静默忽略」—— 否则老模板作者会以为刚加的功能坏了
    assert "静默" in 文, "没说明它此前一直被静默忽略：%s" % 文
    # 必须指向已实现的原语，否则作者只会以为整个系统没这能力
    assert "branching" in 文, "没指向 workflows/branching.py：%s" % 文


def test_不写condition的照常跑(tmp_path):
    """守卫不能变成「所有工作流都拒绝」—— 那是另一种没修好。

    ⚠ 断言的是「**加载期不抛**」，不是 run 的最终状态。
      测试环境没有 LLM，prompt 步必然 failed（实测
      `WorkflowRun(status='failed', steps=[StepRun(id='a', status='failed'...)])`）
      —— 那个 failed 与本守卫无关，恰恰说明它**已经跑过加载期校验**
      进入执行阶段了。写成断言 `status in ('ok','partial')` 会把
      「没 LLM」误报成「守卫把正常工作流也拒了」。
    """
    run = run_workflow(_落盘(tmp_path, 不带条件))
    # 能拿到 WorkflowRun 对象 = 加载期校验放行了
    assert run is not None
    assert [s.id for s in run.steps] == ["a", "b"], run.steps


def test_拒绝发生在任何步骤执行之前(tmp_path):
    """这是选「加载期」的全部理由。

    跑到一半才失败意味着前面的步骤已经执行过了（花了 LLM 的钱、
    写了文件、发过 bridge 消息），而整条 run 因为后面一个声明级
    问题作废。把拒绝挪到运行期，这条会红。
    """
    import workflows.engine as E
    调用过 = []
    原 = E._execute_step if hasattr(E, "_execute_step") else None
    if 原 is not None:
        E._execute_step = lambda *a, **k: 调用过.append(1)
    try:
        with pytest.raises(ValueError):
            run_workflow(_落盘(tmp_path, 带条件))
    finally:
        if 原 is not None:
            E._execute_step = 原
    assert 调用过 == [], "已经执行过 %d 步之后才拒绝 —— 这不是加载期" % len(调用过)
