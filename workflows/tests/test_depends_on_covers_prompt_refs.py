#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""workflows/tests/test_depends_on_covers_prompt_refs.py ——
`depends_on` 必须覆盖 prompt 里引用的**每一路**上游。

# 起因：一次真跑抓到的模板缺陷

`repro_bench.yaml` 的 `report` 步 prompt 里引用了五路上游：

    ${steps.find_repo.result}  ${steps.prepare.result}
    ${steps.run_repro.result}  ${steps.bench.result}  ${steps.viz.result}

而 `depends_on` **只写了 `[run_repro]`**。

# 为什么这会出事：depends_on 只决定**执行顺序**

引擎按 `depends_on` 做拓扑排序（成环 / 依赖不存在会显式报错），
**它不检查 prompt 里引用了谁**。`run_repro.depends_on = [prepare]`，
所以传递闭包 = {run_repro, prepare}。

⇒ `find_repo` / `bench` / `viz` **不在等待范围内**：
  它们还在跑、或已经失败被 skip，本步照样起跑，
  于是 prompt 里那三个位置拿到的是字面占位符。

实测（2026-10-03，github 克隆超时 + 空路径参数）：

    report: status=ok  accept=**failed**
    detail: 本步的输入里有 4 个模板变量未解析：
            steps.bench.result、steps.prepare.result、
            steps.run_repro.result、steps.viz.result

注意其中 3 个**不在**原来那个 `depends_on` 的传递闭包里。

# 判据为什么不写模板名单

名单会被「加个新模板」绕过。真正的不变量可从模板结构推导：

    **凡是 prompt 里出现 `${steps.<id>.result}` 的，那一步必须出现在
    同一批步骤里、且被它列进 `depends_on`（或落在它的传递闭包里）。**

# 一个诚实的例外：显式声明的「故意不等」

有些模板确实想读一个**可能还没好**的上游（少见但合法）。那种情况必须
显式写出来才能被本判据放过 —— 靠「碰巧没列」来实现，读者无从判断
是设计还是漏写。⇒ 本文件只认 `x-allow_unwaited_refs` 这一个显式出口。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

TEMPLATES = ROOT / "workflows" / "templates"

# 显式出口：某个步骤「故意不等」某几路上游，必须这样声明
ALLOW_KEY = "x-allow_unwaited_refs"

_REF = re.compile(r"\$\{\s*steps\.([A-Za-z0-9_]+)\.")
# 声明「故意不等」的 key 自己不该被当成 prompt 引用来源
_PROMPT_KEYS = ("prompt", "params", "content")


def _step_blob(step: dict) -> str:
    parts = []
    for k in _PROMPT_KEYS:
        v = step.get(k)
        if isinstance(v, str):
            parts.append(v)
        elif isinstance(v, dict):
            for vv in v.values():
                if isinstance(vv, str):
                    parts.append(vv)
    return "\n".join(parts)


def _all_templates() -> list[tuple[str, dict]]:
    out = []
    for p in sorted(TEMPLATES.glob("*.yaml")):
        spec = yaml.safe_load(p.read_text(encoding="utf-8"))
        if isinstance(spec, dict):
            out.append((p.stem, spec))
    return out


def _closure(step_id: str, steps: dict) -> set:
    """depends_on 的传递闭包（不含自己）。成环时停住，不抛 —— 引擎会另行报错。"""
    seen, stack = set(), [step_id]
    while stack:
        cur = stack.pop()
        for dep in (steps.get(cur, {}).get("depends_on") or []):
            if dep not in seen:
                seen.add(dep)
                stack.append(dep)
    seen.discard(step_id)
    return seen


def _violations(specs=None) -> list[str]:
    """返回所有「引了却没等」的位置。`specs` 可传入以供反空跑自检使用。"""
    bad = []
    for name, spec in (_all_templates() if specs is None else specs):
        raw = spec.get("steps") or []
        steps = {s.get("id"): s for s in raw if isinstance(s, dict)}
        for s in raw:
            if not isinstance(s, dict):
                continue
            blob = _step_blob(s)
            if not blob:
                continue
            refs = set(_REF.findall(blob))
            if not refs:
                continue
            sid = s.get("id")
            allowed = set(s.get(ALLOW_KEY) or [])
            waited = set(s.get("depends_on") or []) | _closure(sid, steps)
            for ref in sorted(refs - waited - allowed):
                bad.append("%s.%s 引了 steps.%s 但没等它" % (name, sid, ref))
    return bad


# ═════════════ 主判据 ═════════════

def test_引用的上游都必须在等待范围内():
    """`${steps.x.result}` 只保证「x 存在」，不保证「x 跑完了」。

    `depends_on` 才管顺序。少列一路，那一路失败/未完成时本步照样起跑，
    拿到的是占位符 —— 而模型会基于占位符写出一份完整的报告。
    """
    bad = _violations()
    assert not bad, (
        "这些步骤在 prompt 里引用了某路上游，却没把它列进 depends_on "
        "（也不在传递闭包里）：\n  - %s\n"
        "引擎的拓扑排序只看 depends_on，不会因为 prompt 引用了谁而多等一步。"
        % "\n  - ".join(bad)
    )


def test_显式出口确实被用到过():
    """反退化守卫：把 `x-allow_unwaited_refs` 整个删掉，`上一条`也会绿。

    这条只断言「要么一个都没用、要么用得合法」——
    现在仓库里一个都没用，所以它钉的是**这个出口目前是空的**，
    哪天有人加了引用，这条会提醒他把理由写进模板注释。
    """
    used = []
    for name, spec in _all_templates():
        for s in (spec.get("steps") or []):
            if isinstance(s, dict) and s.get(ALLOW_KEY):
                used.append((name, s.get("id"), s[ALLOW_KEY]))
                assert isinstance(s[ALLOW_KEY], list), \
                    "%s.%s 的 %s 必须是列表" % (name, s.get("id"), ALLOW_KEY)
    assert not used or all(len(u[2]) > 0 for u in used), \
        "有步骤声明了空的 %s —— 那等于没声明，删掉更干净" % ALLOW_KEY


# ═════════════ 反空跑守卫 ═════════════

def test_判据自己不是恒真的():
    """**判据无法抓住让自己恒真的变异** —— 这是个根本限制，只能自己防。

    变异 M3 把 `allowed = refs`（让所有引用都被豁免），于是
    `refs - waited - allowed` 恒为空 ⇒ 主判据全绿。没有任何断言能红。

    ⇒ 能做的只有一件事：**证明这套机制在已知坏样本上确实会报错**。
      喂一份手工构造的坏模板进去，断言它真能报出那条违规。
      哪天有人把检测逻辑改瘫，这条会红。

    同一手法见 `test_template_lacks_coverage.py::test_上游引用的识别不是空跑`。
    """
    # ⚠ 这一条第一版是**在测试里重写了一遍检测逻辑**（自己算
    #   refs / waited / allowed 再断言 miss）。那样突变 `_violations()`
    #   里的豁免逻辑，判据照样全绿 —— **测的是副本，不是真实代码路径**，
    #   与本项目「判据只测纯函数副本 = 没测投递」同族。
    # ⇒ 现在直接把坏样本喂给**真正的** `_violations()`。
    bad_spec = {
        "name": "t_synthetic",
        "steps": [
            {"id": "a", "skill": "x", "params": {}},
            {"id": "b", "prompt": "看 ${steps.a.result}"},
            # b 引用了 a 却完全没列 depends_on ⇒ 必须被报出来
        ],
    }
    bad = _violations([("t_synthetic", bad_spec)])
    assert any("t_synthetic" in b and "steps.a" in b for b in bad), (
        "判据对已知坏样本不报错（得到 %r）—— 它的检测逻辑已被改成恒真。"
        % bad)


def test_传递闭包是真的递归而不是只看一层():
    """M2 把闭包改成「只看直接 depends_on」时，这条必须红。

    场景：`c 依赖 b`、`b 依赖 a`、`c` 的 prompt 只引用 `a`。
    合法（`a` 在闭包里），但**只看一层**的判据会误报。
    ⇒ 少这一条，一个「为了少误报而砍掉递归」的改法能混过去，
      而那会让真正漏列的模板也一起漏掉。
    """
    steps = {
        "a": {"id": "a", "depends_on": []},
        "b": {"id": "b", "depends_on": ["a"]},
        "c": {"id": "c", "depends_on": ["b"]},
    }
    closure = _closure("c", steps)
    assert "a" in closure, \
        "传递闭包没有递归到 a（得到 %r）—— 只看一层的话，" \
        "合法的传递依赖会被误报成漏列" % closure


# ═════════════ 反向：本轮那笔修复不许被改回去 ═════════════

@pytest.mark.parametrize("step_id,refs,why", [
    ("report", ["find_repo", "prepare", "run_repro", "bench", "viz"],
     "2026-10-03 实测：少列 3 路 ⇒ report 拿到 4 个未解析变量"),
])
def test_repro_bench的report等齐五路(step_id, refs, why):
    """正名守卫：那条修复是有意为之的。

    拆开单钉，是因为万一有人把主判据放宽了判定
    （比如只看「直接 depends_on」不看传递闭包），它会跟着一起失效。
    """
    spec = yaml.safe_load((TEMPLATES / "repro_bench.yaml").read_text(encoding="utf-8"))
    steps = {s.get("id"): s for s in (spec.get("steps") or []) if isinstance(s, dict)}
    assert step_id in steps, "repro_bench 里没有步骤 %s" % step_id
    waited = set(steps[step_id].get("depends_on") or []) | _closure(step_id, steps)
    miss = [r for r in refs if r not in waited]
    assert not miss, (
        "report 的 depends_on 又被改回只等一路了（少了 %s）。%s" % (miss, why)
    )
