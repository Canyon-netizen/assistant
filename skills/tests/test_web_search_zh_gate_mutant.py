# -*- coding: utf-8 -*-
"""变异自测：把 web_search 的闸门退回旧写法，缺陷必须复活。

与 test_web_search_zh_gate.py **分文件**（变异自测自己会改源码）。

三条纪律，都是踩过坑才写下来的：
1. **症状是实测的，不是推的**（.cache/probe/ws_mutant_symptoms.py）。
2. **每个变异配它自己要用的输入**：第一版三个变异全喂「词元很多」的论文，
   `note_uses_original_query` 毫无症状 —— 闸门判 ok 不判 weak，
   拿原话还是拿改写后的 query 都不出提示。
3. **变异体绝不改生产源码**：写到临时目录、以另一个模块名加载。
   含 @dataclass 的模块必须先 `sys.modules[name] = mod` 再 exec_module，
   否则 dataclass 内部 `sys.modules.get(cls.__module__)` 拿到 None 报 AttributeError。
"""
import importlib.util
import os
import shutil
import sys

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SRC = os.path.join(ROOT, "skills", "network", "web_search.py")
TMP = os.path.join(ROOT, ".cache", "probe", "mutant_ws")

ZH = "大语言模型 检索增强生成"
EN = "large language model retrieval-augmented generation"

RICH = [{
    "title": "Paper %d" % i, "arxiv_id": "2601.0000%d" % i,
    "arxiv_url": "https://arxiv.org/abs/2601.0000%d" % i,
    "abstract": "we study retrieval augmented generation with large language models " * 3,
    "query_used": EN, "query_rewritten_from": ZH,
} for i in range(1, 4)]

THIN = [{
    "title": "Only Mentions RAG", "arxiv_id": "2604.00001",
    "arxiv_url": "https://arxiv.org/abs/2604.00001",
    "abstract": "rag rag rag",
    "query_used": "rag", "query_rewritten_from": "检索增强 论文",
}]

def 只看相关性提示(errors):
    """只取相关性闸门产生的那些说明。

    ⚠ 2026-10-02：这里原本是 `list(o.errors)` 全等比较。
    `o.errors` 是一个**共享队列**，不同特性往里各写各的说明：
    2026-10-02 给 safesearch 补上「这个源不支持、你传的值没生效」的实话之后，
    本文件的 `note_uses_original_query` 立刻红了 —— 失败原因是 errors 里
    **多了一条与本变异无关的、且是故意加的**说明。

    逐条论证（改测试前必须先确认不是生产代码有 bug）：
    1. 生产行为是对的：本变异把 provider 固定成 arxiv，而 arxiv 没有
       「安全搜索」这个概念，那条说明正是被要求加的诚实上报。
    2. 本测试的意图是「退回 `gate_query_of` 后相关性提示必须消失」，
       变异锚点和 good/bad 语义都没被这次改动碰到。
    3. 错误修法是从 run() 里删掉那条说明去迁就全等断言 ——
       那等于把刚要消除的沉默又装回去。
    ⇒ 所以收窄的是**比较范围**，不是断言强度：闸门提示仍然全等比较，
      多一条少一条照样红；别人的说明不再污染这条判据。
    """
    return [e for e in errors if "安全搜索" not in e]


# (tag, [(锚点, 替换)], 输入, query, 取值器, 正常值, 实测坏值)
MUTATIONS = [    (
        "gate_uses_original_query",
        [('    gate_query = ""\n'
          '    for p in papers:\n'
          '        used = str(p.get("query_used") or "").strip()\n'
          '        if used:\n'
          '            gate_query = used\n'
          '            break\n'
          '    if not gate_query:\n'
          '        gate_query = query\n', '    gate_query = query\n')],
        RICH, ZH, lambda o: (o.ok, len(o.results)), (True, 3), (False, 1),
    ),
    (
        "no_rewrite_disclosure",
        [('    if rewritten:\n'
          '        for r in results:\n'
          '            r["query_used"] = gate_query\n'
          '            r["query_rewritten_from"] = query\n', "")],
        RICH, ZH, lambda o: o.results[0].get("query_used"), EN, None,
    ),
    (
        "note_uses_original_query",
        [('    query = _gate_query_of(results) or query\n', "")],
        THIN, "检索增强 论文", lambda o: 只看相关性提示(o.errors),
        ["结果只靠 1 个词元（rag）匹配上，相关性闸门在这里没有判别力"
         "（覆盖率恒为 100%）。若结果明显不相关，请改用更具体的英文检索式"],
        [],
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
    sys.modules[name] = mod          # 有 @dataclass，必须先注册
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def source():
    with open(SRC, encoding="utf-8") as f:
        return f.read()


def _run(mod, papers, query):
    import skills.research.arxiv_search as arxiv
    orig = arxiv.run
    arxiv.run = lambda query=None, max_results=None, **kw: [dict(p) for p in papers]
    mod._ARXIV_CACHE.clear()
    try:
        return mod.run(mod.WebSearchInput(query=query, provider="arxiv",
                                          deadline_ms=12000))
    finally:
        arxiv.run = orig


@pytest.mark.parametrize(
    "tag, edits, papers, query, extract, good, bad", MUTATIONS)
def test_mutation_resurrects_defect(
        source, tag, edits, papers, query, extract, good, bad):
    text = source
    for old, new in edits:
        assert old in text, "变异锚点失效：%s —— 判据被改写了，这条变异要重做" % tag
        text = text.replace(old, new, 1)
    assert text != source, "变异没有生效（替换成了自己？）"

    mut = _load(tag, text)
    base = _load("base_check", source)
    # 负控：原始行为必须是「好」值，否则「变异后是坏值」不说明任何问题
    assert extract(_run(base, papers, query)) == good
    # 实测症状。症状变了就得重跑 .cache/probe/ws_mutant_symptoms.py
    assert extract(_run(mut, papers, query)) == bad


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


def test_本测试过滤掉的说明确实存在(source):
    """给上面 `只看相关性提示()` 的收窄一个**可证伪**的依据。

    没有这条，收窄就只是「让红变绿」的手段：哪天有人把 safesearch 那条
    说明误删了，本文件会安静地重新变绿，而那个 bug（静默丢弃调用方的请求）
    就此隐形。这里把它钉住，且它**能红**：删掉 run() 里那条说明即失败。
    """
    mut = _load("base_note_check", source)
    errors = _run(mut, THIN, "检索增强 论文").errors
    安全 = [e for e in errors if "安全搜索" in e]
    assert 安全, (
        "errors 里没有 safesearch 的说明 —— 说明 run() 里那条诚实上报被删了，"
        "而 %s 正是靠过滤掉它才通过的" % 只看相关性提示.__name__
    )
    assert 只看相关性提示(errors) == [
        e for e in errors if e not in 安全
    ], "过滤逻辑应当只排除带「安全搜索」字样的那一条"
