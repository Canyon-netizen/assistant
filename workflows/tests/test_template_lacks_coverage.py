#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""workflows/tests/test_template_lacks_coverage.py —— **模板层**的 `output_lacks` 覆盖守卫。

# 这个文件守的是什么

`test_output_lacks.py` 守的是**条件本身**（求值语义、空列表报错、命中不中断…）。
但它**没有**回答一个更要紧的问题：**哪些模板该用它？**

⇒ 后果实测到了（2026-10-03）：`output_lacks` 那笔修复覆盖了 3 个模板
  （`citation_audit` / `method_contrast` / `repro_bench`），另外 3 个
  （`paper_deep_read` / `daily_paper_digest` / `literature_map`）**漏了**，
  没有任何测试变红。而漏掉的恰好是最容易翻车的那几个：

  | 模板 | 阈值 | 实测翻车产出 | 长度分得开？ |
  |---|---|---|---|
  | `paper_deep_read` | 500 | 1048, 1257 | ✗ 全在阈值之上 |
  | `daily_paper_digest` | 200 | 214, 227 | ✗ 全在阈值之上 |

  ⇒ 它们的长度守卫是**恒绿的**，两步都判 passed，界面上打 ✅，实际一步没做。

# 为什么判据写成「从结构推导」而不是「列一份名单」

名单会被下一次「加个新模板」绕过。真正的不变量是可从模板结构推出来的：

    **凡是 prompt 步（没有 `type:` 也没有 `skill:`）且在正文里插值了
    `${steps.*.result}` 的，它就可能把字面 `«未解析:` 吃进 prompt。**

`_resolve` 展开失败时不会报错、不会跳过，而是把占位符**原样**替换进 prompt
（`workflows/engine.py` 的 `UNRESOLVED_MARK`）。模型拿到一个自己编出来的
上游结果，照样能写出一份结构完整、语气自信的长文。

⇒ 这类步骤必须声明 `output_lacks` 挡它。判据就按这条推导，不写死名单。

# 两条刻意的设计

1. **标记从引擎导入，不写死字面量。**
   `test_output_lacks.py:55` 把 `"«未解析:"` 写成了字面量，引擎哪天改了
   `UNRESOLVED_MARK` 那份文件不会红 —— 守卫守着的是一个已经不存在的标记。
   本文件 `from workflows.engine import UNRESOLVED_MARK`，引擎改字面量时
   本文件跟着走，模板里写错标记反而会被这里抓住。

2. **只对「会插值上游」的 prompt 步提要求。**
   不给 skill 步、bridge 步、agent 步提要求：它们要么不经 LLM，
   要么不经 prompt 文本。给它们加要求只会制造「看着在防、其实永远不会触发」
   的假安全感 —— 正是本项目在治的病。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from workflows.engine import UNRESOLVED_MARK  # noqa: E402

TEMPLATES = ROOT / "workflows" / "templates"

# `UNRESOLVED_MARK` 是**格式串** `'«未解析:%s»'`（%s 填上游步骤 id），
# 而模板里写的是它的**前缀** `'«未解析:'` —— `output_lacks` 走子串匹配，
# 所以前缀就够用，且比写全串更稳（上游 id 变了也不用改模板）。
#
# ⚠ 这里必须做推导，不能直接拿 `UNRESOLVED_MARK` 跟模板里的值比：
# `'«未解析:%s»' != '«未解析:'`，直接比会让**全部 6 个模板**都判成「没声明」，
# 而失败信息会指向一个完全错误的方向（让人去改模板而不是改判据）。
MARK_PREFIX = UNRESOLVED_MARK.split("%", 1)[0]

# `${steps.<id>.result}` / `.title` / `.markdown` … 任何一种属性都算引用上游
_UPSTREAM_REF = re.compile(r"\$\{\s*steps\.[A-Za-z0-9_]+\.")


def _is_prompt_step(step: dict) -> bool:
    """prompt 步 = 既没写 `type:` 也没写 `skill:`。

    ⚠ 这不是「按 type 字段白名单」判断，而是**按缺省**判断：引擎把
    「有 skill 就当 skill 步、否则有 prompt 就当 prompt 步」，
    所以缺省形态才是模板作者真正在写的那种。
    """
    if not isinstance(step, dict):
        return False
    if step.get("skill"):
        return False
    return bool(step.get("prompt"))


def _step_blob(step: dict) -> str:
    """把一个步骤里所有可能承载 prompt 文本的字段拼起来。"""
    parts = []
    for key in ("prompt", "params", "content"):
        val = step.get(key)
        if isinstance(val, str):
            parts.append(val)
        elif isinstance(val, dict):
            for v in val.values():
                if isinstance(v, str):
                    parts.append(v)
    return "\n".join(parts)


def _all_templates() -> list[tuple[str, dict]]:
    out = []
    for p in sorted(TEMPLATES.glob("*.yaml")):
        spec = yaml.safe_load(p.read_text(encoding="utf-8"))
        if isinstance(spec, dict):
            out.append((p.stem, spec))
    return out


def _needs_lacks() -> list[tuple[str, str]]:
    """(模板名, 步骤 id) —— 每一条都该有 `output_lacks` 却没找着。"""
    missing = []
    for name, spec in _all_templates():
        for step in spec.get("steps") or []:
            if not _is_prompt_step(step):
                continue
            if not _UPSTREAM_REF.search(_step_blob(step)):
                continue
            acc = step.get("accept") or {}
            lacks = acc.get("output_lacks")
            marks = [lacks] if isinstance(lacks, str) else (lacks or [])
            if not any(MARK_PREFIX in str(m) for m in marks):
                missing.append((name, step.get("id")))
    return missing


# ═════════════ ① 主判据 ═════════════

def test_会插值上游的prompt步必须声明output_lacks():
    """这是本文件存在的全部理由。

    漏声明的后果不是「少一道保险」，是**界面上的假绿**：长度守卫在
    实测翻车长度之上恒绿（见文件头表格），没有 `output_lacks` 时
    上游占位符进 prompt 后产出的长文会被判 passed。
    """
    missing = _needs_lacks()
    assert not missing, (
        "这些 prompt 步插值了 ${steps.*}，却没声明 "
        "`output_lacks: [\"%s\"]` —— 上游展开失败时占位符会原样进 prompt，"
        "模型照样写出一份完整长文被长度守卫判 passed（实测：零误杀 0/21、"
        "翻车命中 3/9）。缺声明的步骤：%s"
        % (MARK_PREFIX, missing)
    )


def test_上游引用的识别不是空跑():
    """**反空跑守卫**，判据本身的守卫。

    变异实测到的洞（2026-10-03，`.cache/probe/mut_template_lacks_coverage.py` M3）：
    把 `_UPSTREAM_REF` 换成永不匹配的正则后，① 变成**恒真**——
    「没有任何步骤插值上游，所以没有任何步骤缺守卫」，全绿通过。
    而 ④ 只钉那三个模板的 `output_lacks` 还在不在，不依赖这个正则，
    于是**一个能让主判据彻底失效的改动，判据整份都不会红**。

    这比模板漏声明更隐蔽：模板漏声明时 ① 会红；而识别逻辑坏掉时
    ① 安静地什么都不检查了，正是本项目反复治的「看着在防」。

    ⇒ 这里钉住「按当前规则确实识别出了 N 个引用上游的 prompt 步」，
    N 取实测值下限。识别结果变 0 ⇒ 有人把推导改坏了。
    """
    found = []
    for name, spec in _all_templates():
        for step in spec.get("steps") or []:
            if _is_prompt_step(step) and _UPSTREAM_REF.search(_step_blob(step)):
                found.append((name, step.get("id")))
    assert len(found) >= 6, (
        "只识别出 %d 个「插值上游的 prompt 步」（%s），实测至少 6 个。"
        "识别结果塌到 0 或个位数，说明 _UPSTREAM_REF / _is_prompt_step / _step_blob "
        "之一被改坏了 —— 那时 ① 变成恒真，会安静地不再检查任何模板。"
        % (len(found), found)
    )


# ═════════════ ② 标记不许写错 ═════════════

def test_模板里写的是引擎真实的标记():
    """守「别拿一个引擎根本不产出的标记来假装有守卫」。

    判据成立的那一刻就会红：模板写 `"«未解析 "`（多个空格）、
    或写成 `UNPARSED`、或从引擎的 `UNRESOLVED_MARK` 抄错字，
    条件永远命中不到，界面照旧打 ✅ —— 与「没写」在界面上完全一样。
    """
    wrong = []
    for name, spec in _all_templates():
        for step in spec.get("steps") or []:
            if not isinstance(step, dict):
                continue
            lacks = (step.get("accept") or {}).get("output_lacks")
            if lacks is None:
                continue
            marks = [lacks] if isinstance(lacks, str) else lacks
            for mk in marks:
                # 允许业务自定义标记（`未复现` 之类），但凡长得像占位符
                # 的（以 `«` 开头）就必须与引擎逐字相等。
                if str(mk).lstrip().startswith("«") and MARK_PREFIX not in str(mk):
                    wrong.append((name, step.get("id"), repr(mk)))
    assert not wrong, (
        "这些 output_lacks 条目长得像占位符标记，却与引擎的 "
        "UNRESOLVED_MARK=%r 的前缀 %r 都对不上 —— 条件永远命中不到：%s"
        % (UNRESOLVED_MARK, MARK_PREFIX, wrong)
    )


# ═════════════ ③ 引擎标记本身不许为空 ═════════════

def test_引擎的UNRESOLVED_MARK不为空():
    """上面两条都拿 `UNRESOLVED_MARK` 当基准。基准空了，全套判据一起失效。

    引擎把标记定义成模块级常量，值从 `UNRESOLVED_MARK % key` 来；
    一旦有人把它改成空串，占位符就会变成裸的 `${steps.x.result}`，
    而模板里 `output_lacks: [""]` 加载期就会报空列表错误 ——
    那时是模板全部加载失败，不是「守卫变严」，是**整套工作流起不来**。
    """
    assert UNRESOLVED_MARK, "UNRESOLVED_MARK 为空，模板层的 output_lacks 全部失去意义"


def test_引擎的UNRESOLVED_MARK是格式串():
    """`MARK_PREFIX` 是从它切出来的。切不出来 ⇒ 前缀 == 整串 ⇒ 模板永远匹配不上。

    这条不是洁癖：它是上面 ① ② 两条判据的**共同前提**。
    假如有人把 `UNRESOLVED_MARK` 从 `'«未解析:%s»'` 改成不含 `%` 的整串
    （看起来更"干净"，还顺手把模板里的前缀也一起改了），那时 ① 会绿、
    ② 也会绿，而**占位符的形态已经和模板作者写的东西对不上了** ——
    守卫从"能抓住"退化成"看着能抓住"。这条就是拦那个。
    """
    assert "%" in UNRESOLVED_MARK, (
        "UNRESOLVED_MARK=%r 不含格式占位符。展开后它是一个固定串，"
        "而模板按前缀匹配 —— MARK_PREFIX 会等于整串，"
        "模板里写的前缀将永远匹配不上，output_lacks 静默失效。" % UNRESOLVED_MARK
    )
    assert MARK_PREFIX and MARK_PREFIX != UNRESOLVED_MARK, (
        "MARK_PREFIX 推导失败（MARK_PREFIX=%r, UNRESOLVED_MARK=%r）"
        % (MARK_PREFIX, UNRESOLVED_MARK)
    )


# ═════════════ ④ 钉住这次补上的三个 ═════════════

@pytest.mark.parametrize("name,step_id,why", [
    ("paper_deep_read", "breakdown",
     "实测真产出 3718 字符、翻车 1048/1257，阈值 500 在两者之下 ⇒ 恒绿"),
    ("daily_paper_digest", "summarize",
     "实测翻车 214/227 字符，阈值 200 在两者之下 ⇒ 恒绿"),
    ("literature_map", "outline",
     "阈值 400 远低于实测真产出 3244-3780；三路上游任一展开失败即假绿"),
])
def test_本次补上的三个模板仍然带着守卫(name, step_id, why):
    """反退化守卫：把 ① 那条拆开单钉，是因为这条修复是**有意为之**的。

    ① 是从结构推导的，将来新增模板漏了会自动红。
    但万一有人「按结构推导」放宽了判定（比如把 prompt 步的识别改成只看
    `type == "prompt"`），① 会跟着一起失效，模板里少一道守卫也没人知道。
    ⇒ 显式点名钉一遍，并带上**为什么是这个阈值**的依据。
    """
    spec = yaml.safe_load((TEMPLATES / (name + ".yaml")).read_text(encoding="utf-8"))
    steps = {s.get("id"): s for s in (spec.get("steps") or []) if isinstance(s, dict)}
    assert step_id in steps, "%s 里没有步骤 %s" % (name, step_id)
    lacks = (steps[step_id].get("accept") or {}).get("output_lacks")
    marks = [lacks] if isinstance(lacks, str) else (lacks or [])
    assert any(MARK_PREFIX in str(m) for m in marks), (
        "%s.%s 的 output_lacks 被移除了（现状 %r）。%s —— "
        "移除后界面会重新变成「✅ 跑完了 + 验收通过」而实际一步没做。"
        % (name, step_id, lacks, why)
    )
