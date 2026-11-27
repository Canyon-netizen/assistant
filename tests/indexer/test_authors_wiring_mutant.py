# -*- coding: utf-8 -*-
"""变异自测：把 authors 从落地路径上撤掉，缺陷必须复活。

与 test_authors_wiring.py **分文件**（变异体自己会改源码）。

缺陷本体：_parse_pdf 抽到了 authors，但返回元组里没有它，
于是消费端读到的永远是空。变异 = 把 meta_json 里的 authors 删掉。
"""
import importlib.util
import os
import shutil

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SRC = os.path.join(ROOT, "indexer", "pipeline.py")
TMP = os.path.join(ROOT, ".cache", "probe", "mutant_idx")

GOOD = ["A. Researcher", "B. Scientist", "C. Engineer"]

# 每个变异：(tag, [(锚点, 替换)], 坏值)
#
# 坏值是**实测**的（.cache/probe/authors_mutant_symptoms.py，真 PDF + 真库），
# 不是从代码推出来的 —— 推出来的「坏值」很容易和真实症状差一截，
# 而那种差一截表现为「变异测不出东西」，看起来像变异无效，其实是断言写错。
MUTATIONS = [
    (
        "authors_dropped_from_meta",
        # ⚠ 2026-10-03 重指锚点：`index_pdf` 原来把 meta 字典**内联**在
        #   `json.dumps({...})` 里，现在抽成了具名的 `meta` 变量（为了让
        #   0 块那条分支能把 `index_state` 一起写进去）。锚点跟着代码形态走。
        #   这条锚点失效时报的是「变异打空了」，不是「判据没牙齿」——
        #   所以要改的是锚点，**判据一个字都不能动**。
        [('            "abstract_source": abstract_source,\n'
          '            "authors": authors}',
          '            "abstract_source": abstract_source}')],
        None,
    ),
    (
        "author_list_returns_blob",
        [('    return [p.strip() for p in raw.split(",") if p.strip()]',
          "    return [raw]")],
        # 整串塞进一个 list 元素：前端 formatAuthors 会显示成一行长文本，
        # 看着像「有作者」但其实是坏的
        ["A. Researcher, B. Scientist, C. Engineer"],
    ),
]


def _load(tag, text):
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


@pytest.fixture
def real_pdf(tmp_path):
    """真 PDF（fitz 现场造，不依赖 TeX）：标题 + 3 个作者 + 摘要。"""
    import textwrap
    fitz = pytest.importorskip("fitz")
    p = tmp_path / "2301.12345.pdf"
    doc = fitz.open()
    page = doc.new_page()
    y = 80.0
    for block in [
        "Cross-Encoder Re-ranking for Dense Retrieval",
        "A. Researcher, B. Scientist, C. Engineer",
        "Abstract",
        "Dense retrieval systems achieve strong recall but miss top-ranked "
        "precision. We present a controlled study across fourteen benchmarks.",
    ]:
        for line in textwrap.wrap(block, width=88) or [""]:
            page.insert_text((72, y), line, fontsize=11)
            y += 14.0
        y += 10.0
    doc.save(str(p))
    doc.close()
    return p


def _meta_authors(mod, pdf, dbpath):
    import json
    from db.indexer.paper_schema import create_connection
    if os.path.exists(dbpath):
        os.unlink(dbpath)
    c = create_connection(str(dbpath))
    mod.index_pdf(c, str(pdf), embed=False)
    c.commit()
    row = c.execute("SELECT meta_json FROM papers").fetchone()
    c.close()
    return json.loads(row[0] or "{}").get("authors")


@pytest.mark.parametrize("tag, edits, bad", MUTATIONS)
def test_mutation_resurrects_defect(source, tag, edits, bad, real_pdf, tmp_path):
    text = source
    for old, new in edits:
        assert old in text, "变异锚点失效：%s —— 判据被改写了，这条变异要重做" % tag
        text = text.replace(old, new, 1)
    assert text != source, "变异没有生效（替换成了自己？）"

    mut = _load(tag, text)
    base = _load("base_check", source)
    # 负控：原始行为必须是「好」值，否则「变异后是坏值」不说明任何问题
    assert _meta_authors(base, real_pdf, str(tmp_path / "b.db")) == GOOD
    # 实测症状。症状变了就得重跑 .cache/probe/authors_mutant_symptoms.py
    assert _meta_authors(mut, real_pdf, str(tmp_path / "m.db")) == bad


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
