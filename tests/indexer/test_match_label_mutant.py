# -*- coding: utf-8 -*-
"""变异自测：把 `_matched_exactly` 的失败判定退回旧写法，缺陷必须复活。

与 test_match_label_honesty.py **分文件**（变异自测自己会改源码）。

坏值是**实测**的（.cache/probe/matched_exactly_symptom.py +
逐条变异跑一遍），不是从代码推的。
"""

import importlib.util
import os
import shutil
import sys

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SRC = os.path.join(ROOT, "indexer", "search.py")
TMP = os.path.join(ROOT, ".cache", "probe", "mutant_me")

# ⚠⚠ 2026-10-20：锚点**跟着代码搬了家**。
#
#   精确判定从逐条 `_matched_exactly` 改成批量 `_matched_exactly_bulk`
#   （`chunks_fts` 的 `chunk_id` 是 UNINDEXED ⇒ 逐条判 = 每条全扫 2.1 GB
#   索引 ⇒ 生产形状 `retrieve(top_k=48)` 实测 18.850 s）。
#   ⇒ 判定的**语义没变**，变的只是「一次判一批」。
#   ⇒ 下面三个变异**含义不变**、只是锚点文本跟着挪了位置：
#     lie_true            —— 查不出来却报成「精确命中」（谎报高精度）
#     no_diagnostic       —— 查不出来却不留痕迹（静默降级）
#     empty_query_marks_relaxed —— 空查询被标成「已放宽」
#
# ⚖ 锚点失效时本文件会**当场红**（"变异锚点失效"）⇒ 代码再搬一次时，
#   必须回来重做这三个变异，而不是把断言删掉。
DIAG = ('            self._fts_error = "chunks_fts 查询失败（%s）：%s: %s" % (\n'
        '                self.db_path, type(e).__name__, e)\n'
        '            return set()')

# (tag, [(锚点, 替换)], 取值器, 正常值, 实测坏值)
MUTATIONS = [
    (
        "lie_true",
        # 谎报「精确命中」在批量版里的形态 = 把**全部** id 说成精确命中
        [(DIAG, "            return set(ids)")],
        lambda m: m._ret._matched_exactly("retrieval", 1), False, True,
    ),
    (
        # 症状实测：查询失败后 _fts_error 仍是空串。
        # 判据取「有没有留下痕迹」而不是逐字比对那串字 —— 里面带库路径，
        # macOS 上 /var 与 /private/var 的符号链接会让逐字比对随机失败。
        "no_diagnostic",
        [(DIAG, "            return set()")],
        # 必须先触发一次失败查询，否则新实例的 _fts_error 本来就是空串，
        # 基线和变异体会取到同一个值，负控失效。
        lambda m: (m._ret._matched_exactly("retrieval", 1),
                   "chunks_fts" in (m._ret._fts_error or ""))[1],
        True, False,
    ),
    (
        "empty_query_marks_relaxed",
        [("        if not fts_q:\n"
          "            # 查询本来就空，别标成放宽\n"
          "            return set(ids)",
          "        if not fts_q:\n            return set()")],
        lambda m: m._ret._matched_exactly("", 1), True, False,
    ),
]


def _load(tag, text):
    if not os.path.isdir(TMP):
        os.makedirs(TMP)
    path = os.path.join(TMP, "mutant_%s.py" % tag)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    name = "mutant_mod_" + tag
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def source():
    with open(SRC, encoding="utf-8") as f:
        return f.read()


@pytest.fixture
def db_without_fts(tmp_path):
    """库能打开但没有 chunks_fts 表 —— FTS 查询必然抛错。

    本文件自己造，不从 test_match_label_honesty.py 借：
    变异自测与正向用例必须彼此独立，否则一个文件被删就带倒另一个。
    """
    import sqlite3
    p = tmp_path / "no_fts.db"
    conn = sqlite3.connect(str(p))
    conn.execute("CREATE TABLE papers (id TEXT)")
    conn.commit()
    conn.close()
    return str(p)


def _make_retriever(mod, db_path):
    class _Holder:
        pass
    h = _Holder()
    h._ret = mod.PaperRetriever(db_path=db_path)
    return h


@pytest.mark.parametrize("tag, edits, extract, good, bad", MUTATIONS)
def test_mutation_resurrects_defect(source, tag, edits, extract, good, bad,
                                    db_without_fts):
    text = source
    for old, new in edits:
        assert old in text, "变异锚点失效：%s —— 判据被改写了，这条变异要重做" % tag
        text = text.replace(old, new, 1)
    assert text != source, "变异没有生效（替换成了自己？）"

    mut = _load(tag, text)
    base = _load("base_check", source)
    # 负控：原始行为必须是「好」值，否则「变异后是坏值」不说明任何问题
    assert extract(_make_retriever(base, db_without_fts)) == good, (
        "基线值对不上，变异测了也说明不了问题")
    assert extract(_make_retriever(mut, db_without_fts)) == bad, (
        "实测症状对不上，重跑 .cache/probe/matched_exactly_symptom.py")


def test_production_source_untouched(source):
    with open(SRC, encoding="utf-8") as f:
        assert f.read() == source, "变异自测动了生产源码"


def test_no_residual_backup_files():
    """残留备份会让下一次运行把变异态当原文备份 —— 缺陷就此固化。"""
    if not os.path.isdir(TMP):
        return
    stale = [f for f in os.listdir(TMP) if f.endswith((".bak", ".orig"))]
    if stale:
        shutil.rmtree(TMP)
        pytest.fail("变异目录有残留备份 %s：请手动 diff 确认源码后重跑" % stale)
