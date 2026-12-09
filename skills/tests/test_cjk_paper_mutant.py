# -*- coding: utf-8 -*-
"""变异自测：把中文论文的修复退回旧写法，缺陷必须复活。

与 test_cjk_paper.py **分文件**（变异自测自己会改源码）。

## 变异目标分两个文件了

2026-10-02 小节标题的正则从 `skills/research/paper_summarizer.py` 收敛到了
`core/sections.py`（三份拷贝合成一份）。于是**模式类变异**必须打在
`core/sections.py` 上，打在 paper_summarizer 里已经锚点失效 ——
`assert old in text` 会直接报「锚点失效」，不会假装通过。

**必须变红的是日常回归**（test_cjk_paper.py），本文件只负责确认
「把修复退回去，日常回归真的会红」。本文件自己红/绿没有意义。

坏值全部**实测**（`.cache/probe/sections_mut_sym.py`），不是从代码推的。
每个变异配**它自己要用的输入**。
"""

import importlib.util
import os
import shutil
import sys

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
PS_SRC = os.path.join(ROOT, "skills", "research", "paper_summarizer.py")
SEC_SRC = os.path.join(ROOT, "core", "sections.py")
TMP = os.path.join(ROOT, ".cache", "probe", "mutant_cjk")

CJK_TITLE = "基于深度学习的跨模态检索方法研究"
# ⚠ 日期那一行必须是**裸年份** '2026年'，不能是 '2026年10月'。
#   编号式模式改成「编号后必须有非数字文字」之后，'2026年10月' 压根不再匹配
#   模式（'年10月' 含数字，回溯不出纯文字尾巴）→ 日期过滤退成**第二道**防线。
#   两道防线里任一都能防的 bug，必须换一个**另一道挡不住**的输入去测，
#   而 '2026年' 正是那种输入（'年' 是非数字，模式照样匹配）。
CJK = ("%s\n张三, 李四, 王五\n北京大学计算机学院\n"
       "2026年\n摘要\n跨模态检索旨在给定一种模态的查询时从另一模态找回候选。"
       "近年来基于深度学习取得显著提升。\n1 引言\n传统做法依赖人工特征。\n"
       "2 方法\n我们提出一个联合编码框架。" % CJK_TITLE)
EN_NO_BLANK = ("Neural Retrieval for Scientific Literature\nAlice Alpha, Bob Beta\n"
               "MIT\n2026\nIntroduction\nDense retrieval replaced sparse "
               "lexical matching in systems.\nRelated Work\nWe propose a novel "
               "approach that improves nDCG by 12 points and beats baselines.\n"
               "Method\nOur method jointly encodes queries and documents.")
EN_ABS = "T\n\nAbstract\n\n" + ("This paper presents a new method. " * 10) + \
    "\n\n1 Intro\n\nb\n"
# 用 '1' 而不是 '2026' 开头：'2026' 会被 is_date_line 挡掉（另一道防线），
# 那样就测不出「模式里能不能吃换行」了。
CROSS_LINE = ("Some Paper Title\nA. Alpha\nMIT\n1\nIntroduction\n"
              "Dense retrieval replaced sparse matching.")


def _titles(sec_mod, text):
    return [s["title"] for s in sec_mod.split_sections(text)]


def _abs_src(m, text):
    return m._extract_abstract(text, m._split_sections(text))[1]


# (tag, 目标文件, [(锚点, 替换)], 取值器, 正常值, 实测坏值)
MUTATIONS = [
    (
        "no_cjk_title", PS_SRC,
        [("    return l[0].isupper() or _is_cjk_initial(l)",
          "    return l[0].isupper()")],
        lambda s, m: m._extract_authors_title(CJK)["title"], CJK_TITLE, None,
    ),
    (
        # 目标已搬到 core/sections.py
        "no_cjk_sections", SEC_SRC,
        [('    r"^[ \\t]*((?:[一二三四五六七八九十]+[、.．]|\\d+(?:\\.\\d+)*[、.． \\t]?)[ \\t]*"\n'
          '    r"[^\\n\\d\\s.．、:：]{1,24})$",\n'
          '    # 中文：具名小节\n'
          '    r"^[ \\t]*(摘要|引言|绪论|前言|相关工作|背景|方法|模型|实验|实验设置|"\n'
          '    r"结果与分析|结果|讨论|结论|总结|致谢|参考文献|附录)[ \\t：:]*[ \\t]*$",\n', "")],
        lambda s, m: len(s.split_sections(CJK)), 3, 0,
    ),
    (
        "date_not_filtered", SEC_SRC,
        [("        if is_date_line(title):\n            continue\n", "")],
        lambda s, m: any("年" in t for t in _titles(s, CJK)), False, True,
    ),
    (
        "pattern_allows_newline", SEC_SRC,
        [("(\\d+(?:\\.\\d+)*\\.?[ \\t]+[A-Z]", "(\\d+(?:\\.\\d+)*\\.?\\s+[A-Z]")],
        lambda s, m: any("\n" in t for t in _titles(s, CROSS_LINE)), False, True,
    ),
    (
        # 编号式模式：编号后面必须有非数字文字
        "numeric_lines_become_sections", SEC_SRC,
        [('r"[^\\n\\d\\s.．、:：]{1,24})$",', 'r"[^\\n]{2,24})$",')],
        lambda s, m: sorted({t for t in _titles(s, "Results\n41.2\n137\nb\n")}),
        ["Results"], ["137", "41.2", "Results"],
    ),
    (
        "abstract_heading_english_only", PS_SRC,
        [('_ABSTRACT_HEADINGS = ("abstract", "摘要", "摘 要", "摘  要", "内容摘要")',
          '_ABSTRACT_HEADINGS = ("abstract",)')],
        lambda s, m: _abs_src(m, CJK), "section", "none",
    ),
    (
        "no_chunk_lstrip", PS_SRC,
        [('            chunk = text[sec["start"]:hi].lstrip()',
          '            chunk = text[sec["start"]:hi]')],
        lambda s, m: _abs_src(m, EN_ABS), "section", "body_para",
    ),
    (
        # 坏值 298 = 整篇文档的长度（无空行、无小节边界的英文文本）
        "no_paragraph_clip", PS_SRC,
        [("            got = _clip_around_cue(got)", "            pass")],
        lambda s, m: len(m._extract_abstract(
            EN_NO_BLANK, m._split_sections(EN_NO_BLANK))[0] or ""), 0, 298,
    ),
]


def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def _load(tag, text, which):
    """把（可能被改过的）源码当独立模块加载。

    `sections` —— 直接加载 core/sections.py 的副本，它不依赖别的本仓库模块。
    `ps`      —— 加载 paper_summarizer.py 的副本。它会 `from core.sections import ...`，
                所以**必须先把变异后的 core.sections 装进 sys.modules**，
                否则它 import 到的是未变异的真模块，变异等于没生效。
    """
    if not os.path.isdir(TMP):
        os.makedirs(TMP)
    name = "mutant_%s_%s" % (which, tag)
    path = os.path.join(TMP, "%s.py" % name)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def sources():
    return {"ps": _read(PS_SRC), "sec": _read(SEC_SRC)}


@pytest.mark.parametrize("tag, target, edits, extract, good, bad", MUTATIONS)
def test_mutation_resurrects_defect(sources, tag, target, edits, extract, good, bad):
    which = "ps" if target == PS_SRC else "sec"
    # paper_summarizer 变异的场景：sections 不变，但仍要让 paper_summarizer
    # import 到**同一个**（未变异的）core.sections，否则测的就不是这个变异了。
    sec_text = sources["sec"]
    ps_text = sources["ps"]
    if which == "ps":
        for old, new in edits:
            assert old in ps_text, (
                "变异锚点失效：%s —— 判据被改写了，这条变异要重做" % tag)
            ps_text = ps_text.replace(old, new, 1)
    else:
        for old, new in edits:
            assert old in sec_text, (
                "变异锚点失效：%s —— 判据被改写了，这条变异要重做" % tag)
            sec_text = sec_text.replace(old, new, 1)
    assert sec_text != sources["sec"] or ps_text != sources["ps"], \
        "变异没有生效（替换成了自己？）"

    # 负控：原始行为必须是「好」值，否则「变异后是坏值」不说明任何问题
    base_sec = _load("base", sources["sec"], "sec")
    sys.modules["core.sections"] = base_sec
    base_ps = _load("base", sources["ps"], "ps")
    assert extract(base_sec, base_ps) == good, "基线值对不上，变异测了也说明不了问题"

    sys.modules.pop("core.sections", None)
    mut_sec = _load(tag, sec_text, "sec")
    # ⚠ 必须 try/finally 还原：pytest 整个目录是**一个进程**，
    #   把变异体留在 sys.modules 里，后面所有测试都会 import 到它 ——
    #   症状不是「变异自测失败」而是「别的测试莫名其妙地红」，
    #   查起来极难定位（本轮真踩到：整棵 skills/tests 跑得异常慢且结果不可信）。
    try:
        sys.modules["core.sections"] = mut_sec
        mut_ps = _load(tag, ps_text, "ps")
        assert extract(mut_sec, mut_ps) == bad, (
            "实测症状对不上 —— 先怀疑变异有没有真的打进去，再重跑 "
            ".cache/probe/sections_mut_sym.py")
    finally:
        sys.modules.pop("core.sections", None)
        import core.sections as _real
        sys.modules["core.sections"] = _real


def test_变异没有泄漏到sys_modules(sources):
    """守卫上面那个 finally：跑完一遍后 core.sections 必须是**真模块**。"""
    import core.sections as real
    assert sys.modules["core.sections"] is real, "core.sections 被换成了别的模块"
    assert sys.modules["core.sections"].SECTION_RE is real.SECTION_RE
    # 顺带确认真模块没被文件层面的变异改过
    assert _read(SEC_SRC) == sources["sec"]


def test_production_source_untouched(sources):
    assert _read(PS_SRC) == sources["ps"], "变异自测动了 paper_summarizer 源码"
    assert _read(SEC_SRC) == sources["sec"], "变异自测动了 core/sections 源码"


def test_no_residual_backup_files():
    """残留备份会让下一次运行把变异态当原文备份 —— 缺陷就此固化。"""
    if not os.path.isdir(TMP):
        return
    stale = [f for f in os.listdir(TMP) if f.endswith((".bak", ".orig"))]
    if stale:
        shutil.rmtree(TMP)
        pytest.fail("变异目录有残留备份 %s：请手动 diff 确认源码后重跑" % stale)
