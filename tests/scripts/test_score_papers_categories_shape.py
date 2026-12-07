#!/usr/bin/env python3
"""判据：`categories` 的**两种真库形态**都要活，且缺信号仍不给分。

## 这条 bug 的来龙去脉（2026-10-08 真库实测发现）

真库 18698 篇里 `meta_json.categories` 有**两种形态**：

    object   18107 篇   {"task": [...], "method": [...]}
    array      591 篇   ["cs.LG","cs.RO"]      ← arXiv 学科代码

原实现有**两条读同一字段的路径**：

    _categories_of()   有 `isinstance(cats, dict)` 防护  ✅（被 library_vocabulary 用）
    score_paper()      直接 `m.get("categories").get()` ❌（真正打分的那条）

⇒ 真库上跑 `score_papers.py` 直接 `AttributeError:
   'list' object has no attribute has no attribute 'get'`，**打分器完全不可用**。
既有 31 条判据全绿，因为它们的 fixture 里 `categories` **永远是对象形** ——
与真库不同源。

## 钉住的四条
1. 数组形态**不崩**。
2. 数组形态 ⇒ `tag_score is None`（**不是 0.0**）：`cs.LG` 与 `llm_reasoning`
   是两套词表，折算等于凭空造词；按本项目「缺信号 ≠ 0 分」的规矩，缺就是 None。
3. `reasons` 里**说清为什么**没有标签分（否则界面上只是「没分数」，
   用户无从判断是自己没贴标签还是这篇形态特殊）。
4. 两条读同一字段的路径**必须走同一个形状判断** —— 这条是防回归的核心：
   这次的病根就是「一处有防护、一处没有」，只修症状不修结构必然复发。
"""
from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from scripts.papers.score_papers import (  # noqa: E402
    _categories_dict, _categories_of, score_paper,
)

_SRC = _ROOT / "scripts" / "papers" / "score_papers.py"
#: ⚠ 2026-10-19：公式与判据搬进了这里（CLI 与论文库排序档共用一份）
_CORE_SRC = _ROOT / "core" / "research_rank.py"
ARRAY_META = json.dumps({"categories": ["cs.LG", "cs.RO"]})
OBJECT_META = json.dumps({"categories": {"task": ["llm_reasoning"], "method": []}})
WANTED = ["llm_reasoning"]


def test_数组形态不崩():
    r = score_paper(ARRAY_META, True, WANTED, None, "arxiv:2607.12784v1")
    assert r is not None


def test_数组形态给None而不是0():
    """0.0 = 「测过了，不匹配」；None = 「没测过」。处方完全相反。"""
    r = score_paper(ARRAY_META, True, WANTED, None, "arxiv:2607.12784v1")
    assert r.tag_score is None, (
        "数组形态被当成了「标签不匹配」的 0 分，实际是「没有 task/method 标签」—— "
        "cs.LG 与 llm_reasoning 是两套词表，折算等于凭空造词")
    assert r.total is None, "缺标签信号时不该给 total（否则与真 0 分榜单混淆）"


def test_数组形态把原因写进reasons():
    r = score_paper(ARRAY_META, True, WANTED, None, "arxiv:2607.12784v1")
    joined = " ".join(r.reasons)
    assert "数组" in joined, (
        "reasons 必须说清是「categories 是数组」这一形态问题，"
        "否则界面上只显示「没分数」，用户无从判断原因；实测拿到 %r" % joined)
    assert "cs.LG" in joined, "原因里应给出实例，否则用户查不到是哪条数据"


def test_对象形态行为不变():
    r = score_paper(OBJECT_META, True, WANTED, None, "pmlr:x")
    assert r.tag_score == 1.0
    assert r.matched_tags == ["llm_reasoning"]


def test_两条路径共用同一个形状判断():
    """防回归的核心：病根是「一处有防护、一处没有」。

    ⚠⚠ 2026-10-19 改了**读哪个文件**（判定本身没变）：
    `score_paper` 与 `_categories_dict` 搬进了 `core/research_rank.py`
    （CLI 与论文库排序档要共用同一份公式 ⇒ 定义只能有一处）。
    ⚖ 并**顺手把「唯一入口」钉得更强**：全仓**只许有一处**定义
    —— 抄一份必然漂移（本项目的真实事故：向量 blob 编解码也是为此才搬进 core/）。
    """
    defs = []
    for f in (_SRC, _CORE_SRC):
        tree = ast.parse(f.read_text(encoding="utf-8"))
        for n in tree.body:
            if isinstance(n, ast.FunctionDef) and n.name == "_categories_dict":
                defs.append(f)
    assert len(defs) == 1, (
        "_categories_dict 必须**全仓只有一处定义**（现在 %d 处：%s）"
        % (len(defs), [str(f) for f in defs]))
    assert defs[0] == _CORE_SRC, (
        "形状判断的定义应当住在 core/research_rank.py（两边共用），实际在 %s" % defs[0])

    core_fns = {n.name: n for n in ast.parse(
        _CORE_SRC.read_text(encoding="utf-8")).body
        if isinstance(n, ast.FunctionDef)}
    # score_paper 里不得再出现裸的 categories 取值 + .get 连招
    sp = ast.unparse(core_fns["score_paper"])
    assert "_categories_dict" in sp, (
        "score_paper 必须走 _categories_dict；直接 `m.get(\"categories\") or {}` "
        "之后 .get() 就是这次的真因（真库 591 篇是数组）")
    # _categories_of 仍住在脚本里（CLI 的词表查询用它），也必须委托过去
    script_fns = {n.name: n for n in ast.parse(
        _SRC.read_text(encoding="utf-8")).body
        if isinstance(n, ast.FunctionDef)}
    co = ast.unparse(script_fns["_categories_of"])
    assert "_categories_dict" in co, (
        "_categories_of 也要委托给 _categories_dict；两处各判一次就是这次缺陷的形状")


def test_非dict非list不给分也不崩():
    for bad in (["cs.LG"], "cs.LG", 42, None):
        m = json.dumps({"categories": bad}) if bad is not None else "{}"
        r = score_paper(m, True, WANTED, None, "x")
        assert r.tag_score is None or bad is None
        assert r is not None


def test_categories_of数组形态返回空dict():
    assert _categories_of(ARRAY_META) == {}
    assert _categories_dict(json.loads(ARRAY_META))[0] == {}


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok  %s" % name)
    print("全部通过")