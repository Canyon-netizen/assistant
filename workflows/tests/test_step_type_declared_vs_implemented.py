#!/usr/bin/env python3
# workflows/tests/test_step_type_declared_vs_implemented.py
#
# 被测对象：workflows/engine.py 的 load_workflow 类型校验
#        + IMPLEMENTED_STEP_TYPES 这份权威清单
#
# 为什么钉：2026-10-01 实测 —— 模板里写 `type: branch`，整条工作流
# 一路跑到主循环才炸：
#
#     ValueError: 未知 step 类型: branch
#
# 两条问题：
#   ① 「未知 step 类型」这个措辞把责任推给用户的拼写。真相是
#      **声明支持、零实现**：`workflows/schema.py` 的 NodeDefinition
#      写着 `type: str = "skill"   # skill/prompt/human/branch/loop`，
#      还有配套的 `condition` 字段。而 run_workflow 里 branch/loop
#      零实现 —— 同一族（声明 + 校验都做了、执行侧是空的，
#      与 on_error: fallback 一模一样）。
#   ② 炸在**执行期**而不是加载期。跑到一半才失败意味着前面的步骤
#      已经执行过了 —— 可能已经花了 LLM 的钱、写了文件、发过 bridge
#      消息，而整条 run 因为后面一个语法级问题作废。
#
# 顺带查出 schema 那份注释**两头都对不上代码**：它漏列了 `agent`
# （method_contrast 的 verify 步就在用），又多列了 branch/loop。
"""声明支持但没实现的 step 类型，必须在加载期就说清楚。"""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from workflows.engine import (  # noqa: E402
    IMPLEMENTED_STEP_TYPES, load_workflow,
)

_TEMPLATES = ROOT / "workflows" / "templates"


def _wf(tmp_path, step_type, name="t"):
    p = tmp_path / f"{name}.yaml"
    p.write_text(
        "name: %s\nsteps:\n"
        "  - id: a\n    type: %s\n"
        "  - id: b\n    type: prompt\n    prompt: 'x'\n" % (name, step_type),
        encoding="utf-8")
    return str(p)


# ────────── 没实现的类型：加载期拦下 ──────────

@pytest.mark.parametrize("t", ["branch", "loop"])
def test_branch和loop在加载期被拦(tmp_path, t):
    with pytest.raises(ValueError) as ei:
        load_workflow(_wf(tmp_path, t))
    msg = str(ei.value)
    assert "尚未实现" in msg, "没说清是没实现：%r" % msg
    assert t in msg


def test_错误信息不许说未知类型(tmp_path):
    """「未知 step 类型」会让人以为是自己打错字了。"""
    with pytest.raises(ValueError) as ei:
        load_workflow(_wf(tmp_path, "branch"))
    msg = str(ei.value)
    assert "未知" not in msg, "还在把责任推给用户的拼写：%r" % msg
    assert "不是你写错了" in msg, "没告诉用户真相：%r" % msg


def test_错误信息要点名是schema超前于代码(tmp_path):
    with pytest.raises(ValueError) as ei:
        load_workflow(_wf(tmp_path, "loop"))
    assert "schema.py" in str(ei.value)


# ────────── 已实现的类型：一个都不能误伤 ──────────

@pytest.mark.parametrize("t", ["skill", "prompt", "human", "bridge", "agent"])
def test_已实现的类型照常加载(tmp_path, t):
    """反向自证：守卫不能变成「什么都拦」。"""
    p = tmp_path / f"ok_{t}.yaml"
    body = ("name: ok\nsteps:\n  - id: a\n    type: %s\n" % t)
    if t == "skill":
        body += "    skill: x\n"
    elif t == "prompt":
        body += "    prompt: 'x'\n"
    p.write_text(body + "  - id: b\n    type: prompt\n    prompt: 'x'\n", encoding="utf-8")
    load_workflow(str(p))          # 不抛就算过


def test_不写type时按内容推断(tmp_path):
    """省略 type 的老模板不能被判成未实现。"""
    p = tmp_path / "infer.yaml"
    p.write_text("name: i\nsteps:\n"
                 "  - id: a\n    skill: x\n"
                 "  - id: b\n    prompt: 'y'\n", encoding="utf-8")
    load_workflow(str(p))


def test_nodes写法也兼容(tmp_path):
    p = tmp_path / "nodes.yaml"
    p.write_text("name: n\nnodes:\n  - id: a\n    type: prompt\n    prompt: 'x'\n",
                 encoding="utf-8")
    load_workflow(str(p))


# ────────── 权威清单本身 ──────────

def test_schema的注释已经和实现对齐了():
    """schema.py 那行 type 注释曾经**两头都错**：多列 branch/loop，又漏了 agent。

    之前这里钉的是「它们不同步」——那等于把一个已知错误固化下来。
    正确做法是把注释改对，然后钉住「它现在是对���」。

    真要实现 branch/loop 时，把它们加进 IMPLEMENTED_STEP_TYPES、
    再把这行注释和本用例一起更新，两边始终一致。
    """
    schema = (ROOT / "workflows" / "schema.py").read_text(encoding="utf-8")
    # 不许再把没实现的类型写进「支持的类型」那行
    for t in ("branch", "loop"):
        assert "# skill/prompt/human/bridge/agent" in schema, \
            "schema 的支持类型注释变了，请与 IMPLEMENTED_STEP_TYPES 对齐"
        assert "skill/prompt/human/branch/loop" not in schema, \
            "schema 又把没实现的 branch/loop 列成支持的了"
    # 权威清单本身
    assert IMPLEMENTED_STEP_TYPES == {"skill", "prompt", "human", "bridge", "agent"}
    assert "agent" in IMPLEMENTED_STEP_TYPES, \
        "agent 步是 method_contrast 在用的，漏了会打挂真实模板"


@pytest.mark.parametrize("name", ["paper_deep_read", "literature_map",
                                  "citation_audit", "method_contrast",
                                  "daily_paper_digest", "paper_ingest"])
def test_六个真实模板全部通过加载期校验(name):
    """最要紧的一条反向验证：真实模板一个都不能被新守卫拦下。"""
    load_workflow(str(_TEMPLATES / f"{name}.yaml"))
