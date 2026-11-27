# -*- coding: utf-8 -*-
"""中文提问在论文阅读回路上的两条修法（2026-10-04，用户拍板）。

## 起因（真实入口实测，不是读代码得来的）

`retrieve_sources_detailed` 在 10 篇**中位数规模**论文上、逐篇带作用域
各问一次。改前：

    问句                      中文          同篇英文对照
    这篇论文用了什么方法        ⚠降级 ×10     正常 ×10
    这个结论的依据是什么        ⚠降级 ×10     正常 ×10
    基线模型是什么              ⚠降级 ×10     正常 ×10
    怎么复现这个结果            ⚠降级 ×10     正常 ×10
    和之前的做法比提升了多少      ⚠降级 ×10     正常 ×10
    注意力机制                 ⚠降级 ×10     正常 ×9   ← **在 115 条词表里**

「用了什么方法」在 98.4% 是英文的正文里**不可能**被关键词检索到 ——
论文不会逐字写 "this paper uses what method"。但 `3 Method` 那一节就在库里。

## 两处修法

① **正文腿中文对齐词级 OR**（`_fts_query_body_bridged`）
   标题腿 2026-10-03 就修了，正文腿没动 ⇒ 同一个概念因为打字语言不同，
   正文腿结果集差 18 倍。加词级支路，短语那一半留着（排序更强）。

② **标准结构小节定位**（`_wants_named_section` / `_section_by_keyword`）
   问句归到四类（方法/实验/结果/结论），再去找**字面命中**的小节。
   ⚠ 这不是「拿问题匹配小节标题」（那条实测精度 0.00~0.14，是猜）——
     这里是四类固定结构 + 字面查证，找不到就照原样降级。

## ⚠ 这份判据的牙齿在哪

每条都配了变异会红的断言。特别地：

- 「英文逐字节不变」钉住**四条**英文查询 —— 只钉一条的话，
  把 `graph neural network` 碰坏了照样绿。
- 「veto 生效」钉住**两条**误命中问句（为什么/依据）——
  只钉一条的话，去掉 `|依据` 照样绿，而那一条正是第一版的错。
- 「有小节作用域时不走这条」钉住**优先级**：小节作用域是更强的用户意图。
"""
from __future__ import annotations

import os
import re
import sqlite3
import statistics

import pytest

import app.backend.chat as C
import indexer.search as S


# ══════════════════════ ① 正文腿的词级支路 ══════════════════════

EN_QUERIES = ("attention mechanism", "graph neural network",
              "experimental setup", "how much improvement over prior work",
              "diffusion model")


@pytest.mark.parametrize("q", EN_QUERIES)
def test_英文查询逐字节不变(q):
    """⚠ 五条全钉住。英文查询时 `_scan_bridge` 返回空 ⇒ 必须完全一致。

    变异 A1（把 `_add_word_level_branch` 改成无条件加词级支路）⇒ 这五条全红。
    """
    assert S._fts_query_body_bridged(q)[0] == S._fts_query_bridged(q)[0]


@pytest.mark.parametrize("q", EN_QUERIES)
def test_英文查询连改写说明都不变(q):
    """⚠ 单独钉 `note`。第一版只比了表达式。

    ⚠ 这条也能抓住「顺手把 note 也改了」——而 `note` 会一路进接口响应，
      界面上会多出「你的查询被改写成了…」而英文根本没被改写。
    """
    assert S._fts_query_body_bridged(q)[1] == S._fts_query_bridged(q)[1]


def test_中文查询必须多出词级支路():
    """「注意力机制」在词表里、桥接也命中，却只带短语。

    变异 A2（`_fts_exact` 改回 `_fts_query_bridged`）⇒ 红。
    """
    body = S._fts_query_body_bridged("注意力机制")[0]
    assert body != S._fts_query_bridged("注意力机制")[0]
    # 词级支路在，且是析取形态
    assert '("attention" OR "mechanism")' in body


def test_短语那一半必须留着():
    """⚠ 这是「拿精度换召回」与「只补召回」的分界。

    短语支路删掉的话结果集合不变，但 `ORDER BY rank` 下
    真正含 `attention mechanism` 连续短语的块会被稀释。
    变异 A3（把 base 那半丢掉）⇒ 红。
    """
    body = S._fts_query_body_bridged("注意力机制")[0]
    assert '("注 意 力 机 制")' in body
    assert '("attention mechanism")' in body


def test_词级支路不得与已有短语重复():
    """⚠ 实测踩到：`「消融实验结果如何」` 译成 `experiment`（只有一个词），
    补出来的词级支路就是 `… OR ("experiment") OR ("experiment")`。
    OR 幂等所以不会错，但这条腿是按 `rank` 排的，表达式越长名次越糊。
    变异 A4（去掉去重）⇒ 红。
    """
    body = S._fts_query_body_bridged("消融实验结果如何")[0]
    assert body.count('"experiment"') == 1


def test_第一级不得带复数():
    """⚠⚠ 复数只能加在**第二级兜底**，加进第一级就是本末倒置。

    真库实测（51955 块）：

        experiment   1150 块      experiments   **3764 块**（3.3 倍）
        hallucination 235 块      hallucinations   138 块
        graph neural network  57 块   graph neural networks   84 块

    复数是**真命中**（论文正文写的就是 `experiments`），漏掉它是纯损失。
    但它**不能进第一级**：第一级是「精确那一档」，
    `_exact_match_facts` 的 diffuse 门控量的就是它，
    而 OR 查询里 BM25 rank 由词频决定 ⇒ 一条更宽的支路进第一级，
    就可能把逐字短语命中挤出前 N —— 那正是两级设计要防的事
    （见 `test_门控与取回必须用同一条表达式` 里那两次实测打脸）。

    ⇒ 判据成对：这条要求第一级**不含**复数，
      `test_兜底支路必须带复数` 要求第二级**必须含**。
      只钉一条的话，把复数加错级照样绿。
    """
    q = "消融实验"
    level1 = S._fts_query_bridged(q)[0]
    assert '"experiments"' not in level1, (
        "第一级（门控量的那一档）混进了复数：%s" % level1)
    assert '"experiment"' in level1, "第一级连原来的单数都丢了：%s" % level1


def test_兜底支路必须带复数():
    r"""上条的另一半。只写复数的论文现在要能捞得到。

    ⚠ 真库上「译成一个 token」的那 6 个词（`experiment` / `pre-training` /
    `chain-of-thought` / `multimodal` / `hallucination` / `fine-tuning`）
    **兜底完全失效** —— `[A-Za-z0-9\-]+` 把连字符整体当一个词，
    抽不出子词 ⇒ 兜底支路为空 ⇒ `_fts_exact` 的第二级
    `body_q == fts_q`，**根本不发第二条查询**。
    实测作用域口径下这 6 个术语二级 == 一级，一个都没救回。
    ⇒ 复数是这一族里唯一一个**零风险**的补法：
      它不改分支宽度语义（同一个词的单复数），且只加在第二级。
    """
    q = "消融实验"
    level2 = S._fts_query_body_bridged(q)[0]
    assert '"experiment"' in level2
    assert '"experiments"' in level2, (
        "兜底支路没有复数 ⇒ 只写 `experiments` 的论文永远捞不到：%s" % level2)
    # 空格短语也要带（`graph neural networks` 实测 84 块）
    assert '"graph neural networks"' in S._fts_query_body_bridged("图神经网络")[0]


def test_只写复数的论文能被捞到():
    """⚠ 端到端：判上面两条只钉了**表达式长什么样**，
    没钉「第二条查询真的发了、真能捞到东西」。
    只测表达式的话，把 `_fts_exact` 里的第二级短路掉照样绿。
    """
    import tempfile
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT)")
    con.execute("CREATE TABLE chunks (id INTEGER PRIMARY KEY, paper_id TEXT,"
                " seq INTEGER, text TEXT, section TEXT, tokens INTEGER)")
    con.execute("CREATE VIRTUAL TABLE chunks_fts USING fts5("
                "text, chunk_id UNINDEXED, paper_id UNINDEXED)")
    con.execute("INSERT INTO papers VALUES ('p1','T')")
    # 这篇**只**写复数，单数一次都不出现
    con.execute("INSERT INTO chunks VALUES (1,'p1',1,?,?,?)",
                ("We run extensive ablation experiments here.", "3 Exp", 45))
    con.execute("INSERT INTO chunks_fts VALUES (?,1,'p1')",
                ("We run extensive ablation experiments here.",))
    con.commit()
    con.close()
    try:
        r = S.PaperRetriever(path)
        got = r._fts_exact("消融实验", 5, paper_scope="p1")
        assert got, ("库里明明有 `ablation experiments`，却一条都没捞到 —— "
                     "只写复数的论文仍然检索不到")
    finally:
        os.unlink(path)


def test_第一级只发短语那条查询():
    """⚠⚠ 这条是**变异 M1 逼出来的**：把 `_fts_exact` 的第一级改成
    `_fts_query_body_bridged`（含复数），上面两条判据**全部照样绿** ——
    它们只测函数返回的字符串，没钉 `_fts_exact` 真的发的是哪一条。

    症状与原因隔了一处：函数是对的，调用点接错了。
    ⇒ 用**行为**钉，不扫源码：库里放两块 ——
      A 只写复数（`ablation experiments`）
      B 写单数（`one ablation experiment`）
    第一级是短语那一档时它只命中 B 并**就此返回**（有结果就不再兜底）；
    若第一级混进了复数，A 会一起被捞上来。
    """
    import tempfile
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT)")
    con.execute("CREATE TABLE chunks (id INTEGER PRIMARY KEY, paper_id TEXT,"
                " seq INTEGER, text TEXT, section TEXT, tokens INTEGER)")
    con.execute("CREATE VIRTUAL TABLE chunks_fts USING fts5("
                "text, chunk_id UNINDEXED, paper_id UNINDEXED)")
    con.execute("INSERT INTO papers VALUES ('p1','T')")
    rows = [(1, "We run extensive ablation experiments here."),   # 只写复数
            (2, "We run one ablation experiment here.")]           # 写单数
    for cid, txt in rows:
        con.execute("INSERT INTO chunks VALUES (?,?,?,?,?,?)",
                    (cid, "p1", cid, txt, "3 Exp", len(txt)))
        con.execute("INSERT INTO chunks_fts VALUES (?,?,?)", (txt, cid, "p1"))
    con.commit()
    con.close()
    try:
        r = S.PaperRetriever(path)
        got = r._fts_exact("消融实验", 5, paper_scope="p1")
        assert got == [2], (
            "第一级捞回来的是 %r，应当只有 [2]（只写单数的那块）—— "
            "复数混进第一级了" % got)
    finally:
        os.unlink(path)


def test_英文查询连复数都不许有():
    """⚠ 与 `test_英文查询逐字节不变` 同源，但**单独钉**一条：
    英文查询根本不走桥接（`_scan_bridge` 返回空），
    所以英文那条路上任何形式的补支路都是无中生有。
    钉在一起的话，去掉「英文不进兜底」这个分支也会被上条盖住。
    """
    for q in EN_QUERIES:
        for fn in (S._fts_query_bridged, S._fts_query_body_bridged):
            e = fn(q)[0]
            assert not re.search(r'"[A-Za-z0-9\-]+ [A-Za-z0-9\-]+s"', e), (
                "英文查询 %r 的表达式里冒出了复数短语：%s" % (q, e))


def test_词级与正文腿同形():
    """⚠ 正文腿与标题腿的词级支路**必须**是同一份构造。

    两处各写一遍的话，形状差一个括号就会「同一个词从标题找得到、
    从正文找不到」，而症状完全指不到这里。
    变异 A5（把 `_add_word_level_branch` 改坏）⇒ 红。
    """
    q = "注意力机制"
    assert (S._fts_query_body_bridged(q)[0]
            == S._fts_query_meta_bridged(q)[0])


def test_门控与取回必须用同一条表达式():
    """⚠⚠ 2026-10-04 **改向**：这条最初写反了，被真库实测推翻。

    原断言是「门控必须用 body 版」。实测打出来那是错的：

        门控量短语   命中     58 块 (0.11%)  ⇒ 不触发 diffuse
        门控量 body  命中   7229 块 (13.9%)   ⇒ 越过 noise_limit(51955)=3740
                                                    ⇒ diffuse 丢掉**全部**结果

    连那 58 块里**真的逐字命中**的块也一起丢了 ⇒
    `tests/indexer/test_search_relaxed.py::test_exact_hits_still_marked_exact`
    判红，而它守的是「用户看到『精确命中』却搜不到自己打的字」这条不变式。

    ⇒ 门控量**第一级**（短语）。词级只是**兜底**（短语 0 命中才走），
      不参与 diffuse 判定 —— 它本来就不精确，不该被二次否决。

    ⚠ 第一版还把「一条 OR 表达式」当成正解，实测同样打脸：
      OR 里 BM25 rank 由**词频**决定，`"graph"` 在英文全文里到处都是
      ⇒ 宽支路把逐字短语命中挤出前 N，`exact` 标注一条都标不出。
    """
    import inspect
    src_gate = inspect.getsource(S.PaperRetriever._exact_match_facts)
    assert "_fts_query_body_bridged" not in src_gate, (
        "门控又改回量 body 了 ⇒ diffuse 会丢掉全部结果，"
        "包括那 58 块里真逐字命中的")
    src_exact = inspect.getsource(S.PaperRetriever._fts_exact)
    assert "_fts_query_body_bridged" in src_exact, (
        "取回没有词级兜底那一级 ⇒ 短语 0 命中时依然什么都捞不到")


def test_取回与门控必须引用同一个函数():
    """⚠⚠ 变异台逮到的真实缺口。

    上面那条只检查两个函数里**含不含** `body_bridged` 这个字符串 ——
    把 `_fts_exact` 单独换回 `_fts_query_bridged`（门控不动）它照样绿，
    而那时中文取回路径已经退回短语，整条改动等于没生效。
    ⇒ 这里检查两者**引用同一个符号**。
    """
    import inspect
    import re as _re

    def _code_only(fn):
        """⚠⚠ **必须剥注释**再扫符号名。

        我第一版直接对 `inspect.getsource` 跑正则，而我在 `_fts_exact`
        的注释里写了一句「理由写在 `_fts_query_body_bridged` 的 docstring 里」，
        同一个注释块里还出现了 `_fts_query_bridged` ——
        正则把**注释**当成了引用，于是这条判据自己红了。
        ⇒ 与「注释里写一句 `body.section = ...` 就能让判据变绿」
          是完全同一个坑的两个方向：**注释能造绿，也能造红**。
        """
        src = inspect.getsource(fn)
        src = _re.sub(r'"""[\s\S]*?"""', "", src)
        src = _re.sub(r"(^|[^:])#.*$", r"\1", src, flags=_re.M)
        return src

    pat = r"_fts_query_(?:body_)?bridged"
    a = set(_re.findall(pat, _code_only(S.PaperRetriever._fts_exact)))
    b = set(_re.findall(pat, _code_only(S.PaperRetriever._exact_match_facts)))
    # ⚠⚠ `_fts_exact` **合法地**引用两个：第一级短语 + 兜底词级。
    #   门控只准量**第一级**（diffuse 保护的是「精确」那一档，
    #   兜底那档本来就是词级 OR，不该被 diffuse 二次否决）。
    assert b == {"_fts_query_bridged"}, (
        "门控量的是 %s —— 必须是**第一级**（`_fts_query_bridged`）。"
        "实测它量 body 时：命中 58 → 7229 越过噪音阈值 3740 ⇒ "
        "diffuse 丢掉全部结果，连真逐字命中的 58 块里那些也一起丢，"
        "`test_exact_hits_still_marked_exact` 就是这么红的。" % (b or "-"))
    assert "_fts_query_bridged" in a, "取回的第一级不是短语版"
    assert "_fts_query_body_bridged" in a, (
        "取回没有词级兜底那一级 ⇒ 短语 0 命中时（实测「注意力机制」"
        "在作用域内 10/10 篇）依然什么都捞不到")


def test_精确入口必须保持短语():
    """⚠ `mode="exact"` 的精确入口**刻意**保持短语（689 vs 38 为它准备）。
    把 `_fts_query_bridged` 本身改成词级 OR 就是把这个入口变成高召回低精度。

    变异 A7（改 `_fts_query_bridged` 本身）⇒ 红。
    """
    b = S._fts_query_bridged("注意力机制")[0]
    assert " OR (\"attention\" OR \"mechanism\")" not in b, (
        "`_fts_query_bridged` 本身被改成词级 OR 了 —— 精确入口被回退")
    lib = open("app/backend/library.py", encoding="utf-8").read()
    assert lib.count("_fts_query_bridged") >= 2, (
        "library.py 的精确入口不再引用 `_fts_query_bridged` 了")


# ══════════════════════ ② 标准结构小节定位 ══════════════════════

@pytest.fixture(scope="module")
def live_copy(tmp_path_factory):
    """真库的**副本**（可读写），判据在它上面跑。

    ## ⚠⚠ 为什么不能直接用真库，也不能直接用「默认路径」

    1. 根 `conftest.py` 把数据根**重定向到临时目录**（那是 2026-10-02 的
       数据隔离结构性修复，见该文件里的事故记录）⇒ `C._papers_db_path()`
       在 pytest 里指向**隔离库**。
       我第一版直接用默认路径，于是池子从真库直连读、查询打在空库上 ——
       判据**看起来**在测真库、实际什么都没测到，症状是
       「定位到 0 篇」，完全指不到隔离这件事。
    2. 真库**只读**。而 `retrieve_sources_detailed` 内部走
       `sqlite3.connect(self.db_path)`，那是**读写模式** ——
       直接连真库会建 `-wal`/`-shm`。那是对用户数据的写入。

    ⇒ 一律 `backup()` 到 tmp 再在副本上跑。真库全程只以
      `mode=ro` URI 打开，md5 不变。
    """
    src_path = os.path.abspath(os.path.join(
        os.path.dirname(__file__), "..", "..", "..",
        "memory_store", "papers.db"))
    if not os.path.exists(src_path):
        pytest.skip("真库不在")
    dst = str(tmp_path_factory.mktemp("live") / "papers.db")
    src = sqlite3.connect("file:%s?mode=ro" % src_path, uri=True)
    try:
        out = sqlite3.connect(dst)
        try:
            src.backup(out)
        finally:
            out.close()
    finally:
        src.close()
    return dst


def _on_live(live_copy, monkeypatch):
    """把检索接缝指到副本上，返回 (pool, restore)。"""
    import pathlib
    monkeypatch.setattr(C, "_papers_db_path", lambda: pathlib.Path(live_copy))
    r = C.PaperRetriever(live_copy) if hasattr(C, "PaperRetriever") else None
    con = sqlite3.connect("file:%s?mode=ro" % live_copy, uri=True)
    try:
        pool = _probe_pool(con)
    finally:
        con.close()
    return pool


def test_短语打不中时词级兜底必须接管():
    """⚠⚠ 变异台 A2 逮到的缺口：去掉兜底那一级，判据**一条都不红**。

    之前所有中文侧的判据要么测 `_fts_query_body_bridged` 这个**函数**
    （它在不在文件里都过），要么走小节定位（不经过检索腿）。
    ⇒ 「`_fts_exact` 真的会去走兜底」这一条从来没被钉过。

    夹具的关键：库里**只有单词** `graph`，**没有**完整短语
    `graph neural network`。于是
        短语版  `("图 神 经 网 络") OR ("graph neural network")` → 0 命中
        词级兜底 `… OR ("graph" OR "neural" OR "network")`          → 命中
    """
    db = _tiny_db({"1 Introduction": ["we build a graph network here." +
                                     " " * 180]})
    try:
        r = S.PaperRetriever(db)
        # ⚠ 期望值我第一版写错了：以为「无作用域时短语 0 ⇒ 也没结果」。
        #   实际兜底是**检索层**的事，与作用域无关 —— 无作用域同样兜底。
        #   （变异期望值填错时改期望值，不改判据。）
        assert r._fts_exact("图神经网络", 5), (
            "夹具不对：短语版就打中了，验不出兜底")
        got = r._fts_exact("图神经网络", 5, paper_scope="p1")
        assert got, (
            "短语 0 命中时词级兜底没有接管 —— 正是实测「注意力机制」"
            "在 10/10 篇论文上降级的那条路")
    finally:
        os.unlink(db)


def test_短语有命中时不得被词级挤掉():
    """⚠⚠ 这是「标 exact 的必须逐字命中」那条不变式的**根因**。

    实测打出来的（2026-10-04）：一条 OR 表达式下

        短语版命中     58 块 (0.11%)
        加词级 OR   7229 块 (13.9% 库，噪音阈值 3740)

    OR 里 BM25 rank 由**词频**决定，`"graph"` 在英文全文里到处都是
    ⇒ 宽支路把逐字短语命中**挤出前 N**，
    `tests/indexer/test_search_relaxed.py::test_exact_hits_still_marked_exact`
    判红（那条守的是「用户看到『精确命中』却搜不到自己打的字」）。

    ⇒ 所以**短语有结果就直接返回**，词级只在短语 0 命中时兜底。
    """
    db = _tiny_db({"1 Introduction": [
        # ⚠ 夹具要点：**有中文逐字**、**有单词 graph**，
        #   但 `"graph neural network"` 三个词**不相邻**
        #   （`cjk_segment` 只给汉字插空格，英文原样保留），
        #   于是短语版只可能靠中文那一半命中，词级才会多召回别的。
        "图神经网络 " * 12 + "graph " * 40 + "neural " * 20,
    ]})
    try:
        r = S.PaperRetriever(db)
        got = r._fts_exact("图神经网络", 5, paper_scope="p1")
        assert got, "短语有命中却没取到"
        con = sqlite3.connect("file:%s?mode=ro" % db, uri=True)
        try:
            texts = [t[0] for t in con.execute(
                "SELECT text FROM chunks WHERE id IN (%s)"
                % ",".join("?" * len(got)), got)]
        finally:
            con.close()
        assert any("图神经网络" in t for t in texts), (
            "逐字短语命中被词级挤掉了 ⇒ exact 标注会全丢")
    finally:
        os.unlink(db)


@pytest.mark.parametrize("q,label", [
    ("这篇论文用了什么方法", "方法"),
    ("方法是什么", "方法"),
    ("实验是怎么做的", "实验"),     # ⚠ 同时含「实验」与「怎么…做的」
    ("实验结果如何", "实验"),
    ("结果是什么", "结果"),
    ("结论是什么", "结论"),
    ("怎么复现这个结果", "结果"),    # ⚠ 复现步骤在实验/结果节，实测定位正确
])
def test_该定位的问句要定位(q, label):
    assert C._wants_named_section(q) is not None, (
        "「%s」该归到「%s」却没归 —— 定位这条路对它不生效" % (q, label))
    assert C._wants_named_section(q)[1] == label


def test_实验类问句不得被方法抢走():
    """⚠ `_NAMED_SECTIONS` 的**顺序**不能调换。

    「实验是怎么做的」同时含「实验」和 `怎么(?:做|实现|复现)的`，
    而后者挂在「方法」那条上。方法在前 ⇒ 判成「方法」类，
    用户问实验却拿到方法那一节。判据从 `test_该定位的问句要定位`
    里单列出来，是为了在期望值那一处改掉时它还能独立报红。
    """
    assert C._wants_named_section("实验是怎么做的")[1] == "实验"


@pytest.mark.parametrize("q", [
    "为什么用这个方法而不是别的",     # 方法是**被问及的对象**，焦点是「为什么」
    "这个结论的依据是什么",          # 依据在引言/实验，不在结论节
    "基线模型是什么",                # 没有 baseline 标准小节
])
def test_veto_不许定位(q):
    """⚠⚠ 这四条是**实测打出来的**，不是想当然。

    第一版把「为什么用这个方法」定位到 `3 Method`、
    把「这个结论的依据」定位到 `6 Conclusion` ——
    界面说「已定位到方法那一节」，而那一节里根本没有回答为什么。
    比退回开篇更糟：用户会以为「论文只说了方法、没解释为什么」。

    ⚠ 四条全钉住：只钉一条的话，去掉 `|依据` 照样绿。
    """
    assert C._wants_named_section(q) is None, (
        "「%s」被定位到小节了，但焦点不在「哪一节」上 —— 那是误命中" % q)


def test_veto_不得误伤结果类问句():
    """⚠ 刻意**不收** `对比|相比|和…比`：「和之前的做法比提升了多少」
    实测定位到 `5 Results and Analysis` / `5.2 Main Results` —— **那是对的**。
    把它一起 veto 掉会修坏这一条。
    """
    assert C._wants_named_section("和之前的做法比提升了多少") is not None
    assert C._wants_named_section("消融实验结果如何") is not None


def test_定位必须挑最外层那一节():
    """`3 Method` 与 `3.1 Method Details` 同时存在时给 `3 Method`。

    顶层那节通常带一句总述，深层子节只讲一个细节。
    """
    import tempfile, os, pathlib
    db = _tiny_db({"3 Method": ["A" * 200, "B" * 200],
                   "3.1 Method Details": ["C" * 200, "D" * 200]})
    try:
        r = S.PaperRetriever(db)
        got, name = C._section_by_keyword(r, "p1", ("METHOD",), 4)
        assert name == "3 Method", "挑了 %r，应该挑最外层的 '3 Method'" % name
        assert got, "取不到内容"
    finally:
        os.unlink(db)


def test_定位不到就返回空而不是猜():
    db = _tiny_db({"1 Introduction": ["A" * 200], "2 Related Work": ["B" * 200]})
    try:
        r = S.PaperRetriever(db)
        got, name = C._section_by_keyword(r, "p1", ("METHOD",), 4)
        assert got == [] and name == "", (
            "这一篇没有方法节却定位到了 %r —— 那是猜" % name)
    finally:
        os.unlink(db)


def test_结论类不得被future_work小节拖累():
    """⚠⚠ 2026-10-05 实测打出来的：结论类的 key 里多带一个 `FUTURE WORK`，
    净效果是**负的**。

    真库 834 篇逐篇按产品口径（纯子串 + 最浅层唯一才给）量：

        key 集合                          有小节   可用(唯一)   可用率
        ('CONCLUSION','DISCUSS')          633/834    518/834     62%
        ('CONCLUSION','DISCUSS','FUTURE WORK') 635/834 507/834   61%
        净效应：变得可用 **+2** 篇 · 变得不可用 **13** 篇

    变得不可用的长这样（真库原文）：

        2305.16291v1   4 Limitations and Future Work | 6 Conclusion
        2607.00796v1   4.4 Discussions | 7 Conclusion | 8 Limitations and Future Work
        2607.04044v1   5 Conclusion | 6 Future work

    用户问「这篇的结论是什么」，界面本来能说「已定位到 6 Conclusion 那一节」，
    因为论文里还挂着一个 `8 Limitations and Future Work`，两个都在最浅层 ⇒
    撞上「不猜」原则 ⇒ **退回开篇**。

    而那 +2 篇的收益是假的：它们是**只有 Future Work、没有 Conclusion/
    Discussion** 的论文 —— 未来工作是独立类别，`docs/experiments/
    llm-exp-method.md` 1.C 已实测它精度 0.14 并列为排除项。
    同一份文档里「未来工作」既是排除项、又是结论类的 key，自相矛盾。

    ⚠ key 集合从 `_wants_named_section` 现取，**不在这里另抄一份** ——
      抄一份就会漂移，而漂移出来的数没人知道是哪个口径
      （2026-10-05 就踩过：文档第 7 节的 2-key 版本量出 518，
      产品的 3-key 版本量出 507，差 11 篇）。
    """
    keys, label = C._wants_named_section("这篇的结论是什么")
    assert label == "结论", "这条问句没归到结论类，场景不成立"

    db = _tiny_db({"4 Limitations and Future Work": ["A" * 200, "B" * 200],
                   "6 Conclusion": ["C" * 200, "D" * 200]})
    try:
        r = S.PaperRetriever(db)
        got, name = C._section_by_keyword(r, "p1", keys, 4)
        assert name == "6 Conclusion", (
            "论文里明明有 `6 Conclusion`，却因为 %r 里带了别的小节名而定位到 %r"
            " —— 用户问结论却拿不到结论那节" % (keys, name or "空"))
        assert got, "取不到内容"
    finally:
        os.unlink(db)


def test_只有未来工作时不许当结论给():
    """上条的另一半：真库那 +2 篇「变得可用」的论文正是这一种。

    论文里只有 `6 Future Work`、没有 Conclusion 时，用户问「结论是什么」
    **不该**被告知「已定位到 6 Future Work」—— 那是另一件事。
    退回开篇是对的：开篇通常真的会写「本文的结论是…」。
    """
    keys, _ = C._wants_named_section("这篇的结论是什么")
    db = _tiny_db({"1 Introduction": ["A" * 200],
                   "6 Future Work": ["B" * 200, "C" * 200]})
    try:
        r = S.PaperRetriever(db)
        got, name = C._section_by_keyword(r, "p1", keys, 4)
        assert name == "", (
            "只有 `6 Future Work` 却定位到 %r —— 未来工作不是结论，"
            "而它的精度实测只有 0.14" % name)
    finally:
        os.unlink(db)


def test_该节只有标题行时照旧降级():
    """⚠ `section_overview` 的 80 字下限滤掉小节标题行与表格残片
    （实测 1986 个小节全是那种东西）。此时必须返回空 ⇒ 降级到开篇，
    **不能**拿标题行冒充正文。

    这是「显然的一行修复常是错的」那族：第一版想让短块也返回，
    量完才发现那 1986 个节装的是 `## 5. Reconstruction Fidelity` 和
    `1 +65.0 [+47.9, +82.1]` 这种东西。80 字下限**是对的**。
    """
    db = _tiny_db({"3 Method": ["## 3 Method", "Abstract"]})   # 每块都 < 80 字
    try:
        r = S.PaperRetriever(db)
        got, name = C._section_by_keyword(r, "p1", ("METHOD",), 4)
        assert got == [], "把标题行当正文返回了：%r" % got
    finally:
        os.unlink(db)


# ── 真实入口的端到端（含 status 投递）──

# ⚠⚠ 2026-10-18：**夹具与判据必须共用同一个问句**。
# ⚖ 原来 `_probe_pool` 不知道判据问的是什么（它压根不筛目标小节），
# ⚖ 而判据把「这篇论文用了什么方法」写死在调用处 ⇒ 两处各有一份、必然分叉。
_NAMED_QUERY = "这篇论文用了什么方法"


def _probe_pool(con, n=6):
    r"""挑「有真实结构、且规模在该候选总体中位数附近」的论文。

    ## ⚠⚠⚠ 中位数必须算在**候选总体**上，不能算在「所有有 chunk 的论文」上

    这是 2026-10-09 修的。判据原本把中位数算在全体上，而 2026-10-07 的
    日更补跑灌进来 **17343 篇只有摘要的存根**（每篇 1 块）⇒

        有 chunk 的论文 18741 · 中位块数 **1** · 窗口 `[int(1*0.6), int(1*1.8)]` = `[0, 1]`

    窗口退化到 `[0,1]` 之后两个条件**互不可满足**：窗口内 17080 篇里
    **没有一篇**有 ≥4 个小节 —— 一篇 1 块的论文最多只有 1 个小节。
    ⇒ 池子空 ⇒ 判据红在 `assert len(pool) >= 4`，**对生产代码零覆盖**。

    ## 为什么不是「干脆去掉窗口」

    窗口的意图是「中位规模、不挑食的那一批」（见文件头「10 篇中位数规模论文」）
    —— 避免专挑超大篇或专挑只有摘要的篇。直接去掉窗口会退化成「随便取 6 篇」，
    那是把意图换掉而不是修好。这里保留窗口，只把它**挪到候选总体之后**：

        候选（有 ≥4 个非空小节且含 ABSTRACT）645 篇 · 其中位块数 **56**
        ⇒ 窗口 `[33, 100]` · 窗口内 551 篇

    实测端到端命中率在窗口内外都是稳定的 **50%**（4/8 · 4/8 · 10/20），
    另一半走降级是**正确行为**（那些论文真的没有字面叫 Method 的小节）。

    ## ⚠ 排序加 `paper_id` 是为了可复现

    原来只有 `ORDER BY n`，块数并列时 SQLite 返回哪几篇**不确定**
    ⇒ 同一条判据两次跑可能是不同的 6 篇。加上 `paper_id` 兜底排序。
    """
    rows = con.execute(
        "SELECT paper_id, count(*) n FROM chunks GROUP BY paper_id "
        "ORDER BY n, paper_id"
    ).fetchall()
    # ① 先按**结构**条件筛出候选总体
    # ⚠⚠⚴ 2026-10-18 修（第三次同类）：还得要求「**有目标小节**」。
    #
    # 原来只筛「≥4 个非空小节 + 含 ABSTRACT」，⛔ 而这条判据要验的是
    # **小节定位**能不能命中 —— 那要求池子里真的有字面叫 Method 的小节。
    # ⚖ 实测（2026-10-18，同一天的库）：
    #     原口径  候选 15538 篇 · 窗口内 13838 · 取前 6 篇 ⇒ **只有 1 篇**有 `Method`
    #     加筛选  候选 12112 篇 · 窗口内 10899 · 取前 6 篇
    # ⇒ 原口径下 `assert named >= 2` 红在 **1**，而那一篇恰恰是**唯一该命中**的
    #   ⇒ 红的原因是**夹具选错了总体**，不是「定位这条路没接通」。
    #
    # ⚠⚠ 而失败消息写的是「定位这条路没接通」⇒ **它把夹具的病因说成了生产缺陷**，
    # ⚖ 按它去查 `retrieve_sources_detailed` 会**查不到任何东西**
    # （那篇论文确实没有 Method 小节，走降级是正确行为）。
    #
    # ⚖ 这与文件头记的第一次（2026-10-09）是**同一个病**：中位数算错总体
    # ⇒ 那次池子空、这次池子里没有目标结构。
    # ⚗⇒ **夹具必须筛出「这条判据要验的那个总体」**，不然它验的是别的东西。
    from app.backend import chat as _C
    _keys, _ = _C._wants_named_section(_NAMED_QUERY)
    cands = []
    for pid, cnt in rows:
        secs = [x[0] for x in con.execute(
            "SELECT DISTINCT section FROM chunks WHERE paper_id=? "
            "AND section IS NOT NULL AND section != ''", (pid,))]
        if (len(secs) >= 4
                and any("ABSTRACT" in s.upper() for s in secs)
                and any(k in s.upper() for s in secs for k in _keys)):
            cands.append((pid, cnt))
    if not cands:
        return []
    # ② 中位数与窗口都算在**候选**上（候选每篇 ≥4 个小节 ⇒ med ≥ 4 ⇒
    #    窗口不可能再退化成 [0,1]）
    med = statistics.median(sorted(c for _p, c in cands))
    lo, hi = int(med * 0.6), int(med * 1.8)
    return [pid for pid, cnt in cands if lo <= cnt <= hi][:n]


def test_端到端_问方法要能定位到方法那一节(live_copy, monkeypatch):
    """⚠ 走**真实入口**，因为这条路的价值全在 `status` 挂对了标记。
    只测 `_wants_named_section` 的话，把「取到了却不标」也照样放过。
    """
    pool = _on_live(live_copy, monkeypatch)
    # ⚠ 消息要能**自诊断**：2026-10-09 这条红过一次，红在 `0 >= 4`，
    #   而「0」既可能是夹具算错、也可能是真库没有这种结构的论文，
    #   两种原因要查的地方完全不同 —— 消息必须指向该查哪一处。
    assert len(pool) >= 4, (
        "论文池不足，场景不成立。分两种，别混："
        "① 夹具退化（`_probe_pool` 的中位数算错总体）—— "
        "看 `_probe_pool` docstring 里「中位数必须算在候选总体上」那节；"
        "② 真库里真的没有「≥4 个非空小节 + 含 ABSTRACT」的论文 —— "
        "那是数据问题，不是判据问题。用真库跑 "
        "`SELECT count(*) FROM (SELECT paper_id FROM chunks "
        "WHERE section IS NOT NULL AND section!='' GROUP BY paper_id "
        "HAVING count(DISTINCT section)>=4)` 与「其中含 ABSTRACT 的篇数」"
        "两个数来分辨")
    named = 0
    for pid in pool:
        srcs, st = C.retrieve_sources_detailed(
            _NAMED_QUERY, top_k=4, paper_id=pid)
        if st.get("scoped_named_section"):
            named += 1
            # ⚠ 定位到的那一节**必须**真的在返回的块上
            sec = st["scoped_named_section"]
            assert all((s.get("section") or "") == sec for s in srcs), (
                "标了「定位到 %r」但返回的块里有别的小节" % sec)
            # ⚠ 必须不是降级标记：那是用户要的那一节
            assert not st.get("scoped_fallback"), "定位到了却还标成降级"
    # ⚠⚠ 2026-10-18 消息也一起改：原来写「定位这条路没接通」，
    # ⚖ 而这次红的真因是**夹具选错总体**（见 `_probe_pool` 那段）——
    # ⚖ 那条消息把**夹具的病说成了生产缺陷**，按它去查
    # ⚖ `retrieve_sources_detailed` 会查不到任何东西。
    # ⚗⇒ 消息必须说清「哪种病因查哪里」，两种都列出来，不替读者选。
    assert named >= 2, (
        "%d 篇里只定位到 %d 篇（实测健康值是 5/6，2026-10-18）。分两种，别混："
        "① **夹具退化** —— `_probe_pool` 筛出的论文没有字面 Method 小节，"
        "   查它 docstring 里「还得要求有目标小节」那节（2026-10-09 与 2026-10-18 各栽过一次）；"
        "② **生产退化** —— 论文确实有 `Method` 小节却没命中，"
        "   查 `chat.py:1298 _wants_named_section` 与 `@1741` 那条设置分支。"
        "  ⚖ 实测当日是 ①：5 篇有 Method 的里有 1 篇真没有同名小节，走降级是正确行为"
        % (len(pool), named))


def test_端到端_英文对照不被影响(live_copy, monkeypatch):
    """⚠ 中文问法变好不得**牺牲**英文问法。

    只测中文会漏掉「为了修中文把英文改坏了」——而那正是
    「单篇路径必须逐字节不变」那条不变式的同族。
    """
    pool = _on_live(live_copy, monkeypatch)
    for pid in pool:
        for q in EN_QUERIES[:3]:
            srcs, _st = C.retrieve_sources_detailed(
                q, top_k=4, paper_id=pid)
            # ⚠⚠ 这里**不能**断言「英文必须有结果」：
            #   实测 2607.03978v1 含 `attention` 的块是 **0** 条 ——
            #   那一篇真的没写 attention，0 条是**正确**的检索结果。
            #   我第一版写了 `assert srcs`，它红的真正原因不是英文路径坏了，
            #   是根 conftest 的数据隔离让查询打在了空库上。
            #   ⇒ 英文路径的正向不变式在「表达式逐字节相同」那条里，
            #     这里只钉它**不跑出作用域**。
            for s in srcs:
                assert s.get("paper_id") == pid, (
                    "英文「%s」在 %s 上跑出了作用域" % (q, pid))


def test_投递门必须认新标记():
    """⚠⚠ 「验了载荷 ≠ 验了投递」：后端算好了、前端不认 ⇒ 状态里
    明明有个 `reason` 用户永远看不到，而这一支还是条死代码。

    变异 A8（把投递门里那一项删掉）⇒ 红。
    """
    import inspect
    src = inspect.getsource(C.needs_local_search_notice)
    assert "scoped_named_section" in src, (
        "`scoped_named_section` 没进投递门 —— 前端那一支永远执行不到")


def test_有小节作用域时不走标准小节定位(monkeypatch):
    """⚠ 优先级：小节作用域是**更强的用户意图**。
    用户已经指明在读哪一节，那一节里没有就是没有 ——
    不该跳去别的小节，那是他没要的。

    ⚠⚠ 夹具必须让那一节**取不出正文**（每块 < 80 字），
    否则变异不可观测：
    `section_overview` 只要那节有够长的块就**一定**返回内容 ⇒
    `hits` 非空 ⇒ 后面那个 `if not hits:` 根本到不了 ⇒
    无论 `not sec_scope` 写不写，行为一模一样。
    我第一版用 `'A'*200` 造夹具，变异台 A11 因此保持绿 ——
    根因在夹具，不在产品代码。
    """
    import pathlib
    db = _tiny_db({
        # 每块都 < 80 字 ⇒ `section_overview` 返回空（滤掉标题行/残片）
        "1 Introduction": ["## 1 Introduction", "Abstract"],
        # 另一节**有**可读正文，且含方法关键词
        "3 Method": ["M" * 200, "N" * 200],
    })
    saved = C._papers_db_path
    try:
        monkeypatch.setattr(C, "_papers_db_path", lambda: pathlib.Path(db))
        srcs, st = C.retrieve_sources_detailed(
            "这篇论文用了什么方法", top_k=4, paper_id="p1",
            section="1 Introduction")
        assert not st.get("scoped_named_section"), (
            "在小节取不出正文时跳去了别的小节 %r —— "
            "用户点的是 Introduction，不是 Method"
            % st.get("scoped_named_section"))
    finally:
        C._papers_db_path = saved
        os.unlink(db)


# ── 夹具 ──

def _tiny_db(sections):
    """造一个极小的库：`sections` = {小节名: [块文本, ...]}。"""
    import tempfile
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT)")
    con.execute("CREATE TABLE chunks (id INTEGER PRIMARY KEY, paper_id TEXT,"
                " seq INTEGER, text TEXT, section TEXT, tokens INTEGER)")
    con.execute("CREATE VIRTUAL TABLE chunks_fts USING fts5("
                "text, chunk_id UNINDEXED, paper_id UNINDEXED)")
    con.execute("INSERT INTO papers VALUES ('p1','Tiny Paper')")
    cid = 0
    for sec, texts in sections.items():
        for t in texts:
            cid += 1
            con.execute("INSERT INTO chunks VALUES (?,?,?,?,?,?)",
                        (cid, "p1", cid, t, sec, len(t)))
            con.execute("INSERT INTO chunks_fts VALUES (?,?,?)", (t, cid, "p1"))
    con.commit()
    con.close()
    return path
