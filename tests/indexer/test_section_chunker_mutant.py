# -*- coding: utf-8 -*-
r"""变异自测：把小节感知切块的修复退回去，缺陷必须复活。

与 test_section_chunker.py **分文件**（变异自测自己会改源码）。

**必须变红的是日常回归**（test_section_chunker.py），本文件只负责确认
「把修复退回去，日常回归真的会红」。本文件自己红/绿没有意义。

坏值全部**实测**（`.cache/probe/chunk_mut_sym.py`），不是从代码推的。
每个变异配**它自己要用的输入**：

  变异                        输入            为什么是它
  -------------------------  --------------  ------------------------------
  no_min_sections            ONE（前言+1节）  需要「具名小节不足」才看得出回退
  no_max_chars               LONG（16段/节）  需要真正触发 flush 才行
  no_overlap                 LONG             需要跨块的相邻块
  line_split_to_ws_split     NOSPACE          需要「一节只有几行超长行」
  section_name_blanked       T7（7 小节）     需要多小节才看得出覆盖
  iter_no_preamble           T7               需要「标题行 + 多个小节」
  preamble_counted_as_section ONE             同 no_min_sections
  iter_gap / iter_coverage   T7               需要多个小节才谈得上首尾相接
"""

import importlib.util
import os
import shutil
import sys

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
CH_SRC = os.path.join(ROOT, "indexer", "chunker.py")
SEC_SRC = os.path.join(ROOT, "core", "sections.py")
TMP = os.path.join(ROOT, ".cache", "probe", "mutant_chunk")

BODY = ("we split documents into overlapping windows and embed each window "
        "independently before fusing the lexical and dense rankings at query time")


def _para(seed, n=46):
    return " ".join("%s%02d" % (w, seed * 100 + i) for i, w in enumerate(BODY.split()[:n]))


def pdf_like(sections, paras=6, width=88, abstract=True):
    out = ["Chunking Granularity Under Scrutiny", "R. One, S. Two"]
    if abstract:
        out.append("Abstract")
    for i, s in enumerate(sections):
        out.append(s)
        for j in range(paras):
            body = " ".join(_para(i * 10 + j) for _ in range(3))
            for k in range(0, len(body), width):
                out.append(body[k:k + width])
    return "\n".join(out)


SEVEN = ("1 Introduction", "2 Related Work", "3 Method", "4 Experiments",
         "5 Results", "6 Limitations", "7 Conclusion")
T7 = pdf_like(SEVEN)
ONE = pdf_like(("1 Introduction",), paras=8, abstract=False)
LONG = pdf_like(SEVEN, paras=16)
NOSPACE = "\n".join(
    ["Title", "R. One", "1 Intro", "a" * 300, "2 Method", "b" * 300,
     "3 Result", "c" * 300, "4 Disc", "d" * 300, "5 End", "e" * 300])


# ── 取值器：全部返回**可比较的标量** ────────────────────────────────
def v_len_one(ch, sec):
    return len(ch.chunk_by_section(ONE))


def v_maxlen_long(ch, sec):
    return max(len(b) for _q, _s, b in ch.chunk_by_section(LONG))


def v_overlap(ch, sec):
    bs = [b for _q, _s, b in ch.chunk_by_section(LONG)]
    a, b = bs[3], bs[4]
    for k in range(min(len(a), len(b)), 0, -1):
        if a[-k:] == b[:k]:
            return k
    return 0


def v_edge_not_src(ch, sec):
    src = {l.strip() for l in NOSPACE.split("\n") if l.strip()}
    for _q, _s, b in ch.chunk_by_section(NOSPACE):
        ls = [l for l in b.split("\n") if l.strip()]
        if ls and ls[0].strip() not in src:
            return 1
    return 0


def v_named_chunks(ch, sec):
    return sum(1 for _q, s, _b in ch.chunk_by_section(T7) if s)


def v_first_sec(ch, sec):
    return ch.chunk_by_section(T7)[0][1]


def v_contiguous(ch, sec):
    p = sec.iter_by_heading(T7)
    return sum(1 for a, b in zip(p, p[1:]) if a[2] == b[1])


def v_cover(ch, sec):
    return sum(e - s for _n, s, e in sec.iter_by_heading(T7))


# (tag, 目标文件, [(锚点, 替换)], 取值器, 正常值, 实测坏值)
MUTATIONS = [
    ("no_min_sections", "ch", [
        ("    if named < MIN_SECTIONS_FOR_SPLIT:", "    if False:"),
    ], v_len_one, 3, 5),
    ("no_max_chars", "ch", [
        ("        if buf and size + len(line) + 1 > max_chars:", "        if False:"),
    ], v_maxlen_long, 1771, 10830),
    ("no_overlap", "ch", [
        ("            if overlap > 0:", "            if False:"),
    ], v_overlap, 176, 0),
    ("line_split_to_ws_split", "ch", [
        ('    lines = body.split("\\n")', "    lines = body.split()"),
    ], v_edge_not_src, 0, 1),
    ("section_name_blanked", "ch", [
        ("            out.append((seq, name, piece))",
         "            out.append((seq, '', piece))"),
    ], v_named_chunks, 23, 0),
    ("preamble_counted_as_section", "ch", [
        ("    named = sum(1 for n, _s, _e in parts if n != PREAMBLE_NAME)",
         "    named = len(parts)"),
    ], v_len_one, 3, 5),
    ("iter_no_preamble", "sec", [
        ("    if spans and spans[0][0] > 0:\n"
         "        marks.append((PREAMBLE_NAME, 0))", "    pass"),
    ], v_first_sec, "（前言）", "Abstract"),
    ("iter_gap", "sec", [
        ("        nxt = marks[i + 1][1] if i + 1 < len(marks) else len(text)",
         "        nxt = (marks[i + 1][1] + 40) if i + 1 < len(marks) else len(text)"),
    ], v_contiguous, 8, 0),
    ("iter_coverage", "sec", [
        ("        nxt = marks[i + 1][1] if i + 1 < len(marks) else len(text)",
         "        nxt = (marks[i + 1][1] + 40) if i + 1 < len(marks) else len(text)"),
    ], v_cover, 28094, 28414),
]


def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def _load(tag, which, text):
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
    return {"ch": _read(CH_SRC), "sec": _read(SEC_SRC)}


@pytest.mark.parametrize("tag, which, edits, probe, good, bad", MUTATIONS)
def test_mutation_resurrects_defect(sources, tag, which, edits, probe, good, bad):
    ch_text, sec_text = sources["ch"], sources["sec"]
    # ⚠ 必须把结果**写回** ch_text / sec_text。字符串不可变，
    #   只改局部变量 target 的话，变异文本会被丢掉、加载的仍是**未变异**的源码，
    #   于是每条变异的症状都是「基线值」= 断言「症状对不上」。
    for old, new in edits:
        where = ch_text if which == "ch" else sec_text
        assert old in where, (
            "变异锚点失效：%s —— 判据被改写了，这条变异要重做" % tag)
        mutated = where.replace(old, new, 1)
        assert mutated != where, "变异没有生效（替换成了自己？）"
        if which == "ch":
            ch_text = mutated
        else:
            sec_text = mutated

    import core.sections as real_sec
    base_sec = _load("base", "sec", sources["sec"])
    base_ch = _load("base", "ch", sources["ch"])
    # 负控：原始行为必须是「好」值，否则「变异后是坏值」不说明任何问题
    assert probe(base_ch, base_sec) == good, "基线值对不上，变异测了也说明不了问题"

    # ⚠ 必须 try/finally 还原 sys.modules：pytest 一个目录是一个进程，
    #   变异体留在里面会让后面所有测试 import 到它，
    #   症状表现为「别的测试莫名其妙地红」，比变异自测自己红难查得多。
    try:
        sys.modules.pop("core.sections", None)
        if which == "ch":
            mut_ch = _load(tag, "ch", ch_text)
            v = probe(mut_ch, real_sec)
        else:
            mut_sec = _load(tag, "sec", sec_text)
            sys.modules["core.sections"] = mut_sec
            v = probe(_load(tag, "ch", sources["ch"]), mut_sec)
    finally:
        sys.modules.pop("core.sections", None)
        import core.sections as _real
        sys.modules["core.sections"] = _real
    assert v == bad, (
        "实测症状对不上 —— 先怀疑变异有没有真的打进去，再重跑 "
        ".cache/probe/chunk_mut_sym.py")


def test_变异没有泄漏到sys_modules(sources):
    """守卫上面那个 finally：跑完之后 core.sections 必须是**真模块**。"""
    import core.sections as real
    assert sys.modules["core.sections"] is real, "core.sections 被换成了别的模块"
    assert sys.modules["core.sections"].SECTION_RE is real.SECTION_RE
    assert _read(SEC_SRC) == sources["sec"]


def test_production_source_untouched(sources):
    assert _read(CH_SRC) == sources["ch"], "变异自测动了 indexer/chunker 源码"
    assert _read(SEC_SRC) == sources["sec"], "变异自测动了 core/sections 源码"


def test_no_residual_backup_files():
    """残留备份会让下一次运行把变异态当原文备份 —— 缺陷就此固化。"""
    if not os.path.isdir(TMP):
        return
    stale = [f for f in os.listdir(TMP) if f.endswith((".bak", ".orig"))]
    if stale:
        shutil.rmtree(TMP)
        pytest.fail("变异目录有残留备份 %s：请手动 diff 确认源码后重跑" % stale)
