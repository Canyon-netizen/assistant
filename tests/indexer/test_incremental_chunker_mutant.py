# -*- coding: utf-8 -*-
r"""变异自测：把 db/indexer/incremental.py 的切块器退回 chunk_text，缺陷必须复活。

与 test_incremental_chunker_alignment.py **分文件**（本文件自己会改源码）。

**必须变红的是日常回归**，本文件只负责确认「把修复退回去，回归真的会红」。
写这个文件的原因很直接：修复落地时 `tests/indexer/` 全绿，
而那 189 个用例里**没有任何一条**覆盖 index_single_pdf 的小节行为 ——
把 chunk_by_section 改回 chunk_text，套件照样全绿。绿灯不是证据。

变异点：把 `from indexer.chunker import chunk_by_section` +
`chunks = chunk_by_section(text)` 退回 chunk_text。
"""
import importlib.util
import os
import shutil
import sqlite3
import sys
import textwrap

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SRC = os.path.join(ROOT, "db", "indexer", "incremental.py")
BAK = SRC + ".pre_chunker_mutant"
TMP = os.path.join(ROOT, ".cache", "probe", "mutant_incr_chunk")

fitz = pytest.importorskip("fitz", reason="本机没装 PyMuPDF，造不了真 PDF")

# 与 tests/indexer/test_incremental_chunker_alignment.py 同一份素材
SECTIONS = [
    ("1 Introduction", "Temporal drift is the phenomenon whereby a benchmark "
     "score decays over time as the evaluation set ages."),
    ("2 Related Work", "Earlier work on benchmark decay focused on single "
     "datasets rather than composite harnesses."),
    ("3 Method", "Our harness follows a two stage design where stage one "
     "retrieves candidate passages from the corpus."),
    ("4 Experiments", "We evaluate on fourteen public benchmarks and report "
     "the decay rate observed for each one."),
    ("5 Results", "Decay rates range from zero point three percent to four "
     "point one percent per calendar quarter."),
    ("6 Limitations", "Our results are limited to English benchmarks and to "
     "a two year observation window only."),
    ("7 Conclusion", "Temporal drift is measurable and predictable and is "
     "not yet accounted for in published comparisons."),
]

IMPORT_OLD = "    from indexer.chunker import chunk_by_section"
IMPORT_NEW = "    from indexer.chunker import chunk_text"
CALL_OLD = "    chunks = chunk_by_section(text)"
CALL_NEW = "    chunks = chunk_text(text)"

# 退化变异：把切块器退回旧的按空行切分
MUTATIONS = [
    ("revert_to_chunk_text", [(IMPORT_OLD, IMPORT_NEW), (CALL_OLD, CALL_NEW)]),
]


def _make_pdf(path):
    doc = fitz.open()
    for name, body in SECTIONS:
        page = doc.new_page()
        page.insert_text((60, 60), name, fontsize=14)
        y = 90
        for line in textwrap.wrap(body, width=72):
            page.insert_text((60, y), line, fontsize=10)
            y += 14
    doc.save(str(path))
    doc.close()
    return path


# 本次运行开始时的源码原文 —— 还原正确性的判据。
# 刻意不依赖磁盘上的 .bak：还原完成后 .bak 会被删掉，
# 而「还原后拿到的不是它」正是那个静默还原 bug 的症状。
_PRISTINE = None

def _backup():
    """**每次都重新快照**（2026-10-03 修）。

    原文是 `if not os.path.isfile(BAK): copy` —— 已有 .bak 就不更新，
    于是**上一次运行残留的 .bak 成了本次的还原点**。
    同款 bug 在 `test_exact_match_diffuse_mutant.py` 上已被实测踩到：
    残留的 `indexer/search.py.pre_diffuse_mutant` 让每跑一次
    `pytest tests/indexer` 就把 search.py 还原回旧版本。

    崩溃保护不受影响：每次运行都先落当次快照，进程被 kill 时磁盘上
    仍有 pristine 副本可自愈。
    """
    global _PRISTINE
    with open(SRC, encoding="utf-8") as f:
        _PRISTINE = f.read()
    shutil.copy2(SRC, BAK)
    return BAK


def _restore():
    """还原并逐字复验（不用 copy2 —— copy 失败会留半个文件且不报错）。"""
    if not os.path.isfile(BAK):
        return
    pristine = _PRISTINE
    assert pristine, "本轮没做过备份，无法判断还原是否正确"
    with open(SRC, "w", encoding="utf-8") as f:
        f.write(pristine)
    with open(SRC, encoding="utf-8") as f:
        if f.read() != pristine:
            raise AssertionError("%s 还原失败：内容与快照不一致")
    # 还原已完成，快照没有用途了。留着会成为下一次运行的还原点
    # （那正是 2026-10-03 踩到的静默还原 bug）。
    if os.path.isfile(BAK):
        os.remove(BAK)


def _run_expectation(module, db_path, pid):
    """在给定模块上跑一遍「同一行 paper_id 先 pipeline 后 incremental」。"""
    import importlib as _il
    _il.invalidate_caches()
    con = module.sqlite3.connect(str(db_path))
    con.executescript(module.get_schema_sql())
    module.index_single_pdf(con, str(_PDF), pid)
    con.commit()
    n = con.execute(
        "SELECT count(*) FROM chunks WHERE paper_id=?", (pid,)).fetchone()[0]
    con.close()
    return n


@pytest.fixture(scope="module")
def pdf(tmp_path_factory):
    global _PDF
    _PDF = _make_pdf(tmp_path_factory.mktemp("pdf") / "drift.pdf")
    return _PDF


def _load(tag, text):
    if not os.path.isdir(TMP):
        os.makedirs(TMP)
    name = "mutant_incr_%s" % tag
    path = os.path.join(TMP, "%s.py" % name)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    try:
        spec.loader.exec_module(mod)
    finally:
        # ⚠ 必须还原：pytest 一个目录一个进程，泄漏会污染同进程后续用例
        sys.modules.pop(name, None)
    return mod


@pytest.fixture
def mutant_env():
    _backup()
    try:
        yield
    finally:
        _restore()


def test_负控_原版切出7块(mutant_env, pdf, tmp_path):
    """未变异时必须切出 7 块 —— 否则后面的红没有意义。"""
    import hashlib
    from db.indexer.incremental import index_single_pdf, get_schema_sql
    pid = hashlib.sha256(str(pdf).encode()).hexdigest()[:16]
    con = sqlite3.connect(str(tmp_path / "n.db"))
    con.executescript(get_schema_sql())
    try:
        index_single_pdf(con, str(pdf), pid)
        con.commit()
        n = con.execute("SELECT count(*) FROM chunks WHERE paper_id=?",
                        (pid,)).fetchone()[0]
    finally:
        con.close()
    assert n == len(SECTIONS), "负控就红了：原版只切出 %d 块" % n


@pytest.mark.parametrize("tag,edits", MUTATIONS)
def test_变异_退回chunk_text后块数降级(mutant_env, pdf, tmp_path, tag, edits):
    """变异后块数必须从 7 掉下来 —— 这就是日常回归会红的原因。"""
    with open(SRC, encoding="utf-8") as f:
        text = f.read()
    for old, new in edits:
        assert old in text, "锚点找不到，变异没打进去：%r" % old
        text = text.replace(old, new, 1)
    # ⚠ 变异生效了吗 —— 紧挨着替换就断言，别等症状对不上再回头找
    assert CALL_NEW in text and IMPORT_NEW in text, "替换后源码里没有变异体"

    mod = _load(tag, text)
    try:
        import hashlib
        pid = hashlib.sha256(str(pdf).encode()).hexdigest()[:16]
        con = sqlite3.connect(str(tmp_path / ("m_%s.db" % tag)))
        con.executescript(mod.get_schema_sql())
        try:
            mod.index_single_pdf(con, str(pdf), pid)
            con.commit()
            n = con.execute("SELECT count(*) FROM chunks WHERE paper_id=?",
                            (pid,)).fetchone()[0]
        finally:
            con.close()
    finally:
        sys.modules.pop("mutant_incr_%s" % tag, None)

    assert n < len(SECTIONS), \
        ("变异没造成降级：退回 chunk_text 后仍是 %d 块，"
         "说明日常回归抓不住这个漂移" % n)


def test_源码完整性_变异后已还原(mutant_env, pdf):
    """跑完必须复验源码：`.bak` 还原失败的话，后面所有用例都在测变异体。"""
    with open(SRC, encoding="utf-8") as f:
        after = f.read()
    with open(BAK, encoding="utf-8") as f:
        pristine = f.read()
    assert after == pristine, "db/indexer/incremental.py 没还原成功"
    assert CALL_OLD in after, "还原后的源码里找不到 chunk_by_section 调用"


def test_bak快照本身没被污染(mutant_env):
    """负控快照必须不带变异，否则它永远绿，正是它存在的目的所反对的。"""
    snap = _PRISTINE
    assert snap, "本轮没做过备份，无法判断快照是否被污染"
    assert CALL_OLD in snap, "`.pre_chunker_mutant` 快照已被污染，删掉重开"
    assert CALL_NEW not in snap, "`.pre_chunker_mutant` 快照里就有变异体"
