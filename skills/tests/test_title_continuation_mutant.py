# -*- coding: utf-8 -*-
"""变异自测：把 paper_summarizer 的关键判据退回旧写法，缺陷必须复活。

与 test_title_continuation.py **分文件**（变异体自己会改源码，
和被测用例同文件会互相污染）。

三条纪律，都是踩过坑才写下来的：
1. **症状是实测的，不是推的。** 下面每个 expected_bad 都来自
   .cache/probe/title_mutant_symptoms.py 的真实输出。
2. **每个变异配它自己要用的输入。** 第一版把 6 个变异全喂真 PDF，
   结果 5 个变异毫无症状 —— 真 PDF 走的是「续行被合法吸收、下一行是
   作者行被别的规则拦下」的路径，另外 5 处压根没被那条输入走到。
   变异输入必须逐个对号入座。
3. **绝不改生产源码。** 变异体写到临时目录，用 importlib 以
   另一个模块名加载，不碰 skills/research/paper_summarizer.py 本体。
   上一轮踩过「.bak 崩溃保护把变异永久固化」的坑：task_stop 是 SIGKILL，
   还原逻辑不执行，下次运行把**已变异的源码**当原文备份，
   每条锚点校验还照常通过，一份带 bug 的源码从此无人看守。
   现在从根上不让它发生 —— 生产文件一个字节都不动。
"""
import importlib.util
import os
import shutil
import sys

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SRC = os.path.join(ROOT, "skills", "research", "paper_summarizer.py")
TMP = os.path.join(ROOT, ".cache", "probe", "mutant")

# ── 变异输入：逐个对号入座，理由见模块 docstring 第 2 条 ──────────────

REAL = (
    "Cross-Encoder Re-ranking for Dense Retrieval:\n"
    "A Controlled Study on Latency-Accuracy Trade-offs\n"
    "A. Researcher, B. Scientist, C. Engineer\n"
    "Department of Computer Science, Institute for Retrieval Research\n"
    "Oct 2026\n"
    "Abstract\n"
    "Dense retrieval systems achieve strong recall but often miss top-ranked precision. We present\n"
)
HEADER_COMMA = (
    "Preprint — do not distribute\n"
    "Retrieval-Augmented Generation, Revisited: A Survey\n"
    "Jane Doe, John Roe\n"
    "March 2026\n"
)
ABSTRACT_AFTER_COLON = (
    "Efficient Search:\n"
    "Dense retrieval systems achieve strong recall but miss top-ranked precision. We present\n"
    "a controlled study measuring the latency and accuracy trade-off across benchmarks.\n"
)
NAMELIST_AFTER_COLON = (
    "Robust Parsing:\n"
    "Ashish Vaswani, Noam Shazeer\n"
    "Attention Is All You Need\n"
)
LOWERCASE_CONT = "Deep Learning\nfor Sequence Labeling\nOctober 2026\n"
JOINED_CAP = "A Reasonably Long Title:\n%s\nTail Line Here\n" % ("x" * 180)
# 抽不到标题，且第 0 行「能当作者但当不了标题」
NO_TITLE = "alpha beta, gamma delta\nAbstract\n"

# 每个变异：(tag, [(锚点, 替换)], 输入, 取值键, 正常值, 实测坏值)
MUTATIONS = [
    (
        "no_continuation",
        [("def _title_continuation(lines: List[str], idx: int) -> List[str]:",
          "def _title_continuation(lines: List[str], idx: int) -> List[str]:\n"
          "    return []\n\n\ndef _dead(lines, idx):")],
        REAL, "title",
        "Cross-Encoder Re-ranking for Dense Retrieval: "
        "A Controlled Study on Latency-Accuracy Trade-offs",
        "Cross-Encoder Re-ranking for Dense Retrieval:",
    ),
    (
        "authors_scan_reset",
        # ⚠ 锚点必须**逐字**退回旧写法。拿 substring 去顶替
        # `scan_from = ... if title_idx >= 0 else 1` 那一行是不行的 ——
        # 它照样含 scan_from，替换后行为没变，症状是「测例全绿」而不是
        # 「变异没生效」。变异和测例必须互相独立地指向**具体行**。
        [("    scan_from = title_idx + 1 + len(continuation) if title_idx >= 0 else 1",
          "    scan_from = 1")],
        HEADER_COMMA, "authors",
        "Jane Doe, John Roe",
        "Retrieval-Augmented Generation, Revisited: A Survey",
    ),
    (
        "no_sentence_veto",
        [("    if re.search(r\"\\.\\s+[A-Z]\", l) or l.endswith(\".\"):\n        return True\n", "")],
        ABSTRACT_AFTER_COLON, "title",
        "Efficient Search:",
        "Efficient Search: Dense retrieval systems achieve strong recall but miss top-ranked "
        "precision. We present a controlled study measuring the latency and accuracy "
        "trade-off across benchmarks.",
    ),
    (
        "no_namelist_veto",
        [("    if _TITLE_NAME_LIST_RE.match(l):\n        return True\n", "")],
        NAMELIST_AFTER_COLON, "title",
        "Robust Parsing:",
        "Robust Parsing: Ashish Vaswani, Noam Shazeer Attention Is All You Need",
    ),
    (
        "no_lowercase_anchor",
        [("        or (look[:1].islower() and look[:1].isalpha())\n", "")],
        LOWERCASE_CONT, "title",
        "Deep Learning for Sequence Labeling",
        "Deep Learning",
    ),
    (
        "no_joined_cap",
        [("        if len(grown) > 200:                  # 越吃越长 = 吃错了\n            break\n", "")],
        JOINED_CAP, "title",
        "A Reasonably Long Title:",
        "A Reasonably Long Title: %s Tail Line Here" % ("x" * 180),
    ),
    (
        # 症状实测：None → 'alpha beta, gamma delta'（作者凭空冒出来）
        "no_title_scan_starts_at_zero",
        [("if title_idx >= 0 else 1", "if title_idx >= 0 else 0")],
        NO_TITLE, "authors",
        None,
        "alpha beta, gamma delta",
    ),
]


def _load(tag, text):
    """以**另一个模块名**加载 —— reload 共享模块会打穿同一次 pytest 会话里的其他用例。"""
    if not os.path.isdir(TMP):
        os.makedirs(TMP)
    path = os.path.join(TMP, "mutant_%s.py" % tag)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    spec = importlib.util.spec_from_file_location("mutant_mod_" + tag, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def source():
    with open(SRC, encoding="utf-8") as f:
        return f.read()


def test_production_source_untouched(source):
    """每次跑完必须确认生产源码逐字节没变过。"""
    with open(SRC, encoding="utf-8") as f:
        assert f.read() == source, "变异自测动了生产源码"


@pytest.mark.parametrize("tag, edits, payload, key, good, bad", MUTATIONS)
def test_mutation_resurrects_defect(source, tag, edits, payload, key, good, bad):
    text = source
    for old, new in edits:
        assert old in text, "变异锚点失效：%s —— 判据被改写了，这条变异要重做" % tag
        text = text.replace(old, new, 1)
    assert text != source, "变异没有生效（替换成了自己？）"

    mut = _load(tag, text)
    # 负控：原始行为必须仍是「好」值，否则「变异后是坏值」不说明任何问题
    base = _load("base_check", source)
    assert base._extract_authors_title(payload)[key] == good
    # 实测症状。症状变了就得重跑 .cache/probe/title_mutant_symptoms.py 更新
    assert mut._extract_authors_title(payload)[key] == bad


def test_no_residual_backup_files():
    """残留 .bak 会让下一次运行把**变异态**当成原文备份 —— 缺陷就此固化。"""
    if not os.path.isdir(TMP):
        return
    stale = [f for f in os.listdir(TMP) if f.endswith((".bak", ".orig"))]
    if stale:
        shutil.rmtree(TMP)
        pytest.fail(
            "变异目录有残留备份 %s：上一次运行被 SIGKILL 打断，没能还原。"
            "已清空该目录，请手动确认 skills/research/paper_summarizer.py 是否正常 "
            "（git diff 即可）后重跑。" % stale
        )
