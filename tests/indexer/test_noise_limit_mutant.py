# -*- coding: utf-8 -*-
r"""变异自测：把噪音门控退回「写死绝对条数」，缺陷必须复活。

与 test_search_relaxed.py **分文件**（变异自测自己会改源码）。

**必须变红的是日常回归**，本文件只负责确认「把修复退回去，回归真的会红」。

⚠ 这个模块的三条约束**只有一条**进门控（`_fts_query_relaxed` 里
   `if len(run) < _MIN_BLOCK: ... continue` 之后），所以：
   · 变异必须配**>= 4 个汉字**的词。2 字词走短 run 分支，压根不进门控 ——
     这一点本轮实测栽了三次，每次都量出「无差异」的假结论。
   · 判据是 `max(各块表达式的命中数)`，不是裸词命中数。
     门控数的是 `'"扩 散 模" *'` 这种**块表达式**，数裸词是另一个东西。
"""
import importlib.util
import os
import shutil
import sys

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SRC = os.path.join(ROOT, "indexer", "search.py")
TMP = os.path.join(ROOT, ".cache", "probe", "mutant_noise")

# 命中 100 块 / 2200 块的库：旧阈值 60 误杀，新阈值 158 放行
# 占库 4.5%，对应原标定「可 控 = 24/837 = 2.9%」那一档的合法词
LEGIT = "学术语料评测"
HIT = 100
BIG = 2200
# 占库 45%：正对原标定的泛用档（强 化 学 = 385/837 = 46%），必须仍被拦
NOISE = "深度学习模型"
NOISE_HIT = 1000


def _load(tag, text):
    if not os.path.isdir(TMP):
        os.makedirs(TMP)
    name = "mutant_noise_%s" % tag
    path = os.path.join(TMP, "%s.py" % name)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def source():
    with open(SRC, encoding="utf-8") as f:
        return f.read()


# (tag, [(锚点, 替换)], 取值器, 正常值, 实测坏值)
# ⚠ 刻意**不收**一条变异：「_fts_relaxed 没把真实库大小传进阈值」。
#   它改的是**调用方**，而本文件所有探针都只调 `_fts_query_relaxed` / `_noise_limit`
#   这两个纯函数 —— 无论调用方写没写对，探针读到的都是同一个值，
#   症状永远是「无差异」。这就是「取样对象不是被检对象」，
#   留一条只会制造一条永远测不出东西的假变异。
#   它由**端到端**用例守：`tests/indexer/test_search_relaxed.py`
#   的 `test_端到端_大库上合法词不被_fts_relaxed误杀`（造 2200 块真库）。
#   套件级变异覆盖率实测：该变异能让日常回归红 1 条。
MUTATIONS = [
    (
        # 退回写死的绝对条数
        "absolute_threshold_again",
        [("    return max(_NOISE_CAPTURE, int(n * _NOISE_CAPTURE_RATIO))",
          "    return _NOISE_CAPTURE")],
        lambda m: bool(m._fts_query_relaxed(
            LEGIT, _count=lambda e: HIT, _noise_limit=m._noise_limit(BIG))),
        True, False,
    ),
    (
        # 比例项反了：库越大越严
        "ratio_inverted",
        [("    return max(_NOISE_CAPTURE, int(n * _NOISE_CAPTURE_RATIO))",
          "    return max(_NOISE_CAPTURE, _NOISE_CAPTURE - int(n * _NOISE_CAPTURE_RATIO))")],
        lambda m: m._noise_limit(20000) > m._noise_limit(1000),
        True, False,
    ),
    (
        # 下界失效：小库阈值被比例压到 0
        "no_floor",
        [("    return max(_NOISE_CAPTURE, int(n * _NOISE_CAPTURE_RATIO))",
          "    return int(n * _NOISE_CAPTURE_RATIO)")],
        lambda m: m._noise_limit(3) >= m._NOISE_CAPTURE,
        True, False,
    ),
    (
        # 比例值改了：0.072 是原标定 60/837，改成别的就不再是同一个语义
        "ratio_wrong_value",
        [("_NOISE_CAPTURE_RATIO = 0.072", "_NOISE_CAPTURE_RATIO = 0.5")],
        lambda m: abs(m._NOISE_CAPTURE / 837.0 - m._NOISE_CAPTURE_RATIO) < 0.001,
        True, False,
    ),
    (
        # 门控整个失效：什么都放行 → 泛用词也被放进来
        "gate_disabled",
        [("            if _count is not None and _count(expr) > _noise_limit:",
          "            if False:")],
        lambda m: bool(m._fts_query_relaxed(
            NOISE, _count=lambda e: NOISE_HIT, _noise_limit=m._noise_limit(BIG))),
        False, True,
    ),
]


@pytest.mark.parametrize("tag, edits, probe, good, bad", MUTATIONS)
def test_mutation_resurrects_defect(source, tag, edits, probe, good, bad):
    text = source
    for old, new in edits:
        assert old in text, (
            "变异锚点失效：%s —— 判据被改写了，这条变异要重做" % tag)
        # ⚠ 必须把结果**写回** text。字符串不可变，只改局部变量的话，
        #   加载的仍是未变异源码，每条变异的症状都是基线值。
        mutated = text.replace(old, new, 1)
        assert mutated != text, "变异没有生效（替换成了自己？）"
        text = mutated

    import indexer.search as real
    try:
        base = _load("base", source)
        assert probe(base) == good, "基线值对不上，变异测了也说明不了问题"
        mut = _load(tag, text)
        assert probe(mut) == bad, (
            "实测症状对不上 —— 先怀疑变异有没有真的打进去，再重跑 "
            ".cache/probe/noise_controlled.py")
    finally:
        sys.modules.pop("mutant_noise_base", None)
        sys.modules.pop("mutant_noise_%s" % tag, None)
        sys.modules["indexer.search"] = real


def test_production_source_untouched(source):
    with open(SRC, encoding="utf-8") as f:
        assert f.read() == source, "变异自测动了 indexer/search 源码"


def test_变异没有泄漏到sys_modules():
    import indexer.search as real
    assert sys.modules["indexer.search"] is real, "indexer.search 被换成了别的模块"
    assert sys.modules["indexer.search"]._NOISE_CAPTURE_RATIO == 0.072


def test_no_residual_backup_files():
    if not os.path.isdir(TMP):
        return
    stale = [f for f in os.listdir(TMP) if f.endswith((".bak", ".orig"))]
    if stale:
        shutil.rmtree(TMP)
        pytest.fail("变异目录有残留备份 %s：请手动 diff 确认源码后重跑" % stale)
