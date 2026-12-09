#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""判据：`scripts/probes/measure_retrieval.py`（论文库检索能力测量工具）。

## 测什么、不测什么

**测**：装置自证能不能变红、只读承诺守不守、口径与分母算得对不对、
      `--expect-md5` 不匹配时是告警还是静默、`--only` 生效不生效。

**不测**：真库上的具体数字。那些数会随去重/重建变（文档已经吃过一次亏），
钉死它们等于给一个**必然过期**的守卫发绿。⇒ 真库的核对靠
`--expect-md5` + 人工比对文档，不进判据。

## 最重要的一条：自证必须能变红

`Device.verify()` 守着 6 条。判据逐条**造出对应的坏库**，
要求脚本 `return 2` 且**一个数字都不报**。

⚠ 这里面藏着本项目最贵的一个教训：守卫如果只会绿，
它给出的「装置没问题」就是**假信心**。所以每条自证都有配对的坏库，
`test_每条装置自证都能变红` 里逐条点名。

## 真库全程不被碰

夹具建在 `tmp_path`；`--db` 显式指过去。
根 `conftest.py` 会把数据根重定向到临时目录，这里不依赖真库。
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "probes" / "measure_retrieval.py"
sys.path.insert(0, str(ROOT))
from scripts.probes.measure_retrieval import DEGRADED_COMPOUNDS
from skills.research.arxiv_search import _ZH_EN_TERMS as _TERMS
from indexer.search import _rewrite_with_hits

# 升序 60 篇那一栏要求池子里有 ≥60 篇 ⇒ 池内给 70 篇
N_IN_POOL = 70        # 每篇 35 块，落在池子区间 31~95 内
N_TOO_FEW = 10        # 每篇 10 块，**低于**下界 31 ⇒ 不该进池
N_TOO_MANY = 10       # 每篇 200 块，**高于**上界 95 ⇒ 不该进池
N_PAPERS = N_IN_POOL + N_TOO_FEW + N_TOO_MANY
N_CHUNKS = 35         # 池内那批的块数
# ⑤ 二级兜底那一档的可观测量：前 N_HIT1 篇正文含**短语** `attention mechanism`
# （一级就命中）；后 N_ONLY2 篇只含**单词** `mechanism`（一级打不中，
# 二级词级支路才捞得到，且块里不含窄短语 ⇒ 必判假命中）。
N_HIT1 = 60
N_ONLY2 = N_PAPERS - N_HIT1
NARROW_PHRASE = "attention mechanism"
# 装置自证用的对照项（`measure_retrieval.py` 拿 `"attention"` 做 FTS 探针；
# 这里额外埋一个不干扰注意力问句的术语，好让「对照项 0 命中」那条能造出来）
CONTROL_TERM = "graph neural network"


def _profile():
    """每篇的块数：前 N_TOO_FEW 篇块少、接着 N_IN_POOL 篇在池内、
    最后 N_TOO_MANY 篇块多。

    ⚠ 这三档是**为了让「池子口径」可观测**。第一版夹具每篇都恰好
    35 块，于是 `HAVING n BETWEEN 1 AND 9999` 与 `BETWEEN 31 AND 95`
    给出**同一个池** —— 变异 M8 因此全程绿，而它测的正是这一条。
    ⇒ 夹具必须造出落在区间外的论文，否则那条判据守的是一个空命题。
    """
    out = [10] * N_TOO_FEW + [N_CHUNKS] * N_IN_POOL + [200] * N_TOO_MANY
    assert len(out) == N_PAPERS
    return out


def md5(p) -> str:
    h = hashlib.md5()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def corpus_id(p) -> str:
    """这份库的**语料身份**，走生产的 `corpus_fingerprint()`，不重写一遍。

    ⚠ 它自己不收路径，先读 `PAPERS_DB`（`harness/corpus.py::_resolve_db_path`）
    ⇒ 这里用临时环境变量喂它。判据里另写一份 sha256 就是副本，
    副本测不出生产代码的回归。
    """
    old = os.environ.get("PAPERS_DB")
    os.environ["PAPERS_DB"] = str(p)
    try:
        from benchmarks.harness.corpus import corpus_fingerprint
        return corpus_fingerprint().get("ids_sha256") or ""
    finally:
        if old is None:
            os.environ.pop("PAPERS_DB", None)
        else:
            os.environ["PAPERS_DB"] = old


def run(db, *extra, timeout=600):
    cmd = [sys.executable, "-B", str(SCRIPT), "--db", str(db), *extra]
    p = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True,
                       timeout=timeout)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def build_db(path, *, profile=None, fts_rows="all", cjk=True, attention=True,
             control=True):
    """按真库 schema 建一个可测量的小库。

    `profile` 是每篇的块数列表；给 None 时用 `_profile()`。

    `fts_rows="all"` 每块都进 FTS；`"short"` 故意少插摘要卡那几行 ——
    模拟「重建脚本第一版把中文摘要卡从 FTS 里弄丢」那类事故。
    """
    prof = profile if profile is not None else _profile()
    con = sqlite3.connect(str(path))
    con.executescript("""
        CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT, abstract TEXT,
                             year INTEGER, venue TEXT, url TEXT, pdf_path TEXT,
                             citation_count INTEGER, source TEXT,
                             added_at TEXT, meta_json TEXT);
        CREATE TABLE chunks (id INTEGER PRIMARY KEY AUTOINCREMENT,
                             paper_id TEXT, seq INTEGER, text TEXT,
                             section TEXT, tokens INTEGER);
        CREATE VIRTUAL TABLE chunks_fts USING fts5(
            text, chunk_id UNINDEXED, paper_id UNINDEXED, tokenize='unicode61');
        CREATE TABLE embeddings (chunk_id INTEGER PRIMARY KEY
                                     REFERENCES chunks(id) ON DELETE CASCADE,
                                 dim INTEGER NOT NULL, vector BLOB NOT NULL,
                                 model TEXT NOT NULL);
    """)
    from indexer.search import cjk_segment
    for i, n_chunks in enumerate(prof):
        pid = "P%d" % i
        con.execute("INSERT INTO papers (id, title) VALUES (?, ?)",
                    (pid, "Paper %d" % i))
        # ⚠ 前 N_HIT1 篇正文含**短语** `attention mechanism` ⇒ 一级就命中，
        #   永远不会进「二级独占救回」那一档。
        #   后 N_ONLY2 篇只含**单词** `mechanism` ⇒ 一级的整词形式打不中，
        #   二级的词级支路（`"attention" OR "mechanism"`）才捞得到，
        #   而这些块**不含**窄短语 ⇒ 必然判成**假命中**。
        # ⇒ 那个差值就是「二级独占」的可观测量，也是判据钉的数。
        head = ("we adopt attention mechanism throughout" if i < N_HIT1
                else "the underlying mechanism is studied here "
                     "and we report all experiments")
        # ⚠ 后 N_ONLY2 篇的正文里那个 **`experiments`（复数）** 是给
        #   `作者做了哪些消融实验` 用的：它的二级表达式比一级多一个
        #   `("experiments")` 分支，而 FTS 的 `"experiment"` 短语
        #   **不匹配** `experiments`（不同 token）⇒ 正好落在
        #   「二级独占救回」那一档。若没有它，这条问句的 only2 恒为 0，
        #   「降级窄短语的救对要扣掉」那条判据就永远不执行（⇒ 恒真）。
        #   第一版 M13 变异保持绿就是这么来的。
        for seq in range(n_chunks):
            if seq == 0:
                sec = ""
                txt = ("摘要：扩散模型的受控生成方法 %d" % i if cjk
                       else "abstract diffusion model %d" % i)
            else:
                sec = "%d Section %d" % (seq, seq)
                txt = "body %d %d %s" % (i, seq, head)
            if not attention:
                txt = txt.replace("attention", "zzzz")
            if control and seq == 2:
                txt = txt + " with %s baseline" % CONTROL_TERM
            cur = con.execute(
                "INSERT INTO chunks (paper_id, seq, text, section, tokens) "
                "VALUES (?, ?, ?, ?, ?)", (pid, seq, txt, sec, len(txt) // 4))
            if fts_rows == "all" or seq != 0:
                con.execute("INSERT INTO chunks_fts (text, chunk_id, paper_id) "
                            "VALUES (?, ?, ?)",
                            (cjk_segment(txt), cur.lastrowid, pid))
    con.commit()
    con.close()
    return path


@pytest.fixture()
def lib(tmp_path):
    """能通过全部 6 条自证的正常小库。"""
    return build_db(tmp_path / "papers.db")


def jout(db, *extra):
    rc, out = run(db, "--json", *extra)
    return rc, out, (json.loads(out) if rc == 0 and out.strip() else None)


# ============================================================ 正常路径

def test_正常库能跑完且JSON可解析(lib):
    rc, out, data = jout(lib)
    assert rc == 0, out
    # 篇数/块数挂在 `baseline` 下面（每项测量各管各的字段）
    assert data["baseline"]["papers"] == N_PAPERS
    assert data["baseline"]["chunks"] == sum(_profile())
    # 六个分母必须自洽：问句数 × 篇数
    for k in ("A_ascending", "C_stratified", "D_full"):
        d = data["degradation"][k]
        assert d["den"] == d["n"] * data["degradation"]["n_questions"], k


def test_四个测量项都在输出里(lib):
    rc, out = run(lib)
    assert rc == 0, out
    for head in ("① 库基线", "② 18 术语", "③ 15 条问句的降级率",
                 "④ 标准结构小节"):
        assert head in out, head
    assert "口径 A" in out and "口径 B" in out
    assert "口径 C" in out and "口径 D" in out
    assert "无抽样" in out, "口径 D 必须自称无抽样（它得真的是全库）"


def test_只读承诺守得住且md5不变(lib):
    before = md5(lib)
    rc, _ = run(lib)
    assert rc == 0
    assert md5(lib) == before, "⚠ 测量脚本写了库"


def test_降级率输出含比例(lib):
    rc, out = run(lib, "--only", "degradation")
    assert rc == 0, out
    assert "/" in out and "%" in out


# ============================================================ 装置自证

def test_每条装置自证都能变红(tmp_path):
    """⚠ 本文件最重要的一条：守卫必须能变红。

    逐条造坏库，要求 rc=2（装置故障）**且一个数字都不许报**。
    「读不出来」不能渲染成「没有」—— 报一堆 0% 出来，
    下一个会话就会把它当成真结论写进文档。
    """
    cases = [
        ("库是空的", dict(profile=[]), "papers"),
        ("chunks 是空的", dict(profile=[0]), "chunks"),
        ("FTS 探针 0 命中", dict(attention=False), "FTS"),
        ("没有含中文的块", dict(cjk=False), "中文"),
        ("chunks 与 chunks_fts 对不上", dict(fts_rows="short"), "chunks_fts"),
    ]
    for label, kwargs, needle in cases:
        db = build_db(tmp_path / ("bad_%s.db" % abs(hash(label))), **kwargs)
        rc, out = run(db)
        assert rc == 2, "%s ⇒ rc=%d（应 2 = 装置故障）\n%s" % (label, rc, out[-800:])
        assert "装置故障" in out, "%s ⇒ 没说清是装置故障\n%s" % (label, out[-400:])
        assert needle in out, "%s ⇒ 报错没点名是哪一条\n%s" % (label, out[-400:])
        # ⚠ 一个数字都不许报：报了就是「把故障渲染成结果」
        for leak in ("口径 A", "口径 D", "合计  一级", "用时"):
            assert leak not in out, "%s ⇒ 装置坏了却还在报数：%s" % (label, leak)


def test_找不到库是rc3不是rc2(tmp_path):
    """「库不存在」是调用方给错路径（rc=3），不是装置故障（rc=2）。"""
    rc, out = run(tmp_path / "nope.db")
    assert rc == 3, out
    assert "找不到库" in out


def test_库在测量期间被改会报装置故障(lib, monkeypatch):
    """`verify_unchanged` 必须真的能红。"""
    # 直接调函数验逻辑：把 md5 换掉，verify_unchanged 必须抛
    sys.path.insert(0, str(ROOT))
    from scripts.probes.measure_retrieval import Device, DeviceFault
    dev = Device(str(lib))
    try:
        dev.md5_before = "0" * 32
        with pytest.raises(DeviceFault, match="被改了"):
            dev.verify_unchanged()
    finally:
        dev.close()


# ============================================================ md5 告警

def test_md5不匹配时告警但照常报数(lib):
    """⚠ 不匹配**不能**变成拒绝执行。

    论文库本来就会变（去重/重建都改分母）。拒绝执行 = 用户看到「装置故障」
    却不知道该做什么；静默报数 = 他把旧分母当现状。
    ⇒ 正解是：报数 + 顶在最前面的告警。

    ⚠⚠ 2026-10-07 拆掉了一条断言：原版还有 `assert "不可直接比" in out`。
    那句「不可直接比」是从「md5 变了」**推断**出来的，而推断是错的 ——
    补 embedding 向量就会改 md5，而论文/块集合一个字没动。
    ⇒ 「数还能不能比」改由 `--expect-corpus` 回答，见下面两条。
    """
    rc, out = run(lib, "--expect-md5", "0" * 32)
    assert rc == 0, "md5 不该拦住执行：\n%s" % out[-500:]
    assert "⚠⚠" in out and "503856" not in out          # 告警在
    assert "口径 A" in out                              # 数照报


def test_语料指纹常驻输出(lib):
    """md5 会因补向量而变，它**回答不了**「这组数对应哪一套语料」。

    ⚠ 断言的是**真值出现在输出里**，不只是「语料指纹」四个字 ——
      否则把 `corpus_fp()` 改成返回 `{}` 时本条照样绿
      （标签还在，值却是「读不到」）。
    """
    rc, out = run(lib)
    assert rc == 0, out
    ids = corpus_id(lib)
    assert ids, "夹具的语料指纹读不到，前提不成立"
    assert "语料指纹" in out, "输出没给语料身份：\n%s" % out[:600]
    assert ids[:12] in out, (
        "输出里的语料身份不是真值（应是 %s）—— 「读不到」不能长得像「一样」：\n%s"
        % (ids[:12], out[:600])
    )


def test_expect_corpus拿md5来比必须判不一致(lib):
    """⚠⚠ 钉住「比对依据必须是 ids_sha256、不是 md5」。

    传一个**恰好等于库 md5** 的期望值：实现正确时它不等于语料指纹，
    必须告警；而若实现拿 md5 当语料身份，它就会「对上了」而静默。
    """
    rc, out = run(lib, "--expect-corpus", md5(lib))
    assert rc == 0, out
    assert "不可直接比" in out, (
        "把库 md5 当语料指纹传进来居然没判不一致 —— 比对依据用错了对象：\n%s"
        % out[:600]
    )


def test_expect_corpus不一致才算不可直接比(lib):
    """⚠ 核心：**只有语料指纹不一致**才能说「不可直接比」。"""
    rc, out = run(lib, "--expect-corpus", "0" * 64)
    assert rc == 0, "语料对不上也不该拦住执行：\n%s" % out[-500:]
    assert "⚠⚠" in out
    assert "不可直接比" in out, "语料确实换了却没说不可直接比：\n%s" % out[:600]
    assert "口径 A" in out


def test_md5变了但语料没变时不许说不可直接比(lib, tmp_path):
    """⚠⚠ 只写无关字节：复制一份库，只改 `PRAGMA user_version`。

    它动文件头，`papers`/`chunks` 一个字节都不动 ——
    正是补 embedding 向量造成的那种写。
    ⇒ md5 必然变、语料必然不变 ⇒ 守卫可说「文件变过」，
      **绝不能说「不可直接比」** —— 那个数仍然完全可比。
    """
    same = tmp_path / "same_corpus.db"
    same.write_bytes(Path(lib).read_bytes())
    con = sqlite3.connect(str(same))
    con.execute("PRAGMA user_version = 12345")
    con.commit()
    con.close()

    assert md5(same) != md5(lib), "前提不成立：这次写没改 md5"
    assert corpus_id(same) == corpus_id(lib), "前提不成立：语料被改了"

    rc, out = run(same, "--expect-md5", md5(lib))
    assert rc == 0, out
    assert "⚠⚠" in out, "文件确实变过了，得提示"
    assert "不可直接比" not in out, (
        "语料没变却被说成不可直接比 —— 补向量会造成这种假告警：\n%s" % out[:600]
    )


def test_md5匹配时不告警(lib):
    rc, out = run(lib, "--expect-md5", md5(lib))
    assert rc == 0, out
    assert "⚠⚠" not in out


def test_md5常驻输出(lib):
    """不带 md5 的数字没有可比性 —— 每次输出都要有。"""
    rc, out, data = jout(lib)
    assert rc == 0
    assert data["md5"] == md5(lib)
    assert data["md5"] in run(lib)[1]


# ============================================================ --only

def test_only只跑指定项(lib):
    rc, out, data = jout(lib, "--only", "baseline")
    assert rc == 0, out
    assert set(data) >= {"md5", "db", "baseline", "elapsed_s"}
    assert "degradation" not in data
    assert "③" not in out and "④" not in out


def test_非法测量项被argparse拒(tmp_path):
    p = subprocess.run([sys.executable, "-B", str(SCRIPT), "--db",
                        str(build_db(tmp_path / "x.db")),
                        "--only", "no_such_thing"],
                       cwd=str(ROOT), capture_output=True, text=True, timeout=120)
    assert p.returncode != 0
    assert "no_such_thing" in (p.stdout + p.stderr)


# ============================================================ 口径纪律

def test_池子与样本的口径写进输出(lib):
    """'升序 60 篇'这个说法必须同时给出池子大小与样本块数区间。

    ⚠ 池子大小必须是 **N_IN_POOL**（70），不是 N_PAPERS（90）：
    块数 10 与 200 的那 20 篇落在区间外。判据守的就是「区间真的在筛」，
    第一版夹具每篇都 35 块 ⇒ 区间怎么改池子都一样，这条判据守的是空命题。
    """
    rc, out = run(lib, "--only", "terms")
    assert rc == 0, out
    assert "池 %d 篇" % N_IN_POOL in out, "池子没收紧区间外的论文"
    assert "样本块数 %d~%d" % (N_CHUNKS, N_CHUNKS) in out


def test_口径D必须是全库不许偷偷抽样(lib):
    """标签写着「无抽样」就必须是全库。

    ⚠ 变异 M4 把 `allp` 截成前 100 篇：在 90 篇的夹具上是空操作，
    变绿过。⇒ 这条判据必须显式比「口径 D 的篇数 == 基线篇数」。
    """
    rc, out, data = jout(lib, "--only", "degradation")
    assert rc == 0, out
    assert data["degradation"]["D_full"]["n"] == N_PAPERS
    assert data["degradation"]["C_stratified"]["n"] <= N_PAPERS


def test_小库不崩而是照常报数(tmp_path):
    """⚠ 回归：论文数 < 60 时 `random.sample` 会抛 ValueError。

    报数的地方不能因为库小就崩 —— 那是未处理异常，不是装置故障。
    """
    db = build_db(tmp_path / "small.db", profile=[35] * 5)
    rc, out = run(db, "--only", "degradation")
    assert rc == 0, out
    assert "Traceback" not in out
    assert "口径 B" in out


def test_每个口径都带分子分母(lib):
    """只报百分数的话，论文库一变（去重/重建）分母就换了，
    下一个会话会拿着 70.40% 去对 72.22% 然后谁也说不清结论变没变。

    ⚠ 第一版只要求「输出里**有一处**带分子分母」—— 变异 M5 把口径 D
    那一行改掉后，另外三个口径还带着，正则照样命中 ⇒ 变绿过。
    ⇒ 必须**逐行**要求，四个口径一个都不能少。
    """
    import re
    rc, out = run(lib, "--only", "degradation")
    assert rc == 0, out
    # A / C / D 是**单次**比率，必须自带分子分母
    pat = re.compile(r"口径 [ACD].*\d+/\d+ = \d+\.\d\d%")
    for k in "ACD":
        line = [l for l in out.splitlines() if ("口径 %s " % k) in l]
        assert line, "口径 %s 那行不见了" % k
        assert pat.search(line[0]), "口径 %s 没带分子分母：%s" % (k, line[0])
    # B 是 **5 次重复抽样**，没有单一分子 —— 但必须把篇数×次数、
    # 每个样本值、均值与极差都摆出来（分母要能被反推出来）
    b = [l for l in out.splitlines() if "口径 B " in l]
    assert b, "口径 B 那行不见了"
    assert re.search(r"随机 %d×%d" % (60, 5), b[0]), b[0]
    assert len(re.findall(r"\d+\.\d", b[0].split("均值")[0])) == 5, b[0]
    assert "均值" in b[0] and "极差" in b[0], b[0]


def test_降级率的极性钉死_命中不算降级(lib):
    """⚠ 变异 M9 把降级率取反（命中算降级）⇒ 全部变成 100−x。

    分母自洽的断言在取反后**照样成立** —— 第一版判据因此全程绿。
    ⇒ 只能钉一个从夹具内容推出来的**精确值**：

        夹具里每篇正文都含 `attention mechanism`
        ⇒ 「这篇用了什么注意力机制」命中全部 90 篇 ⇒ 降级 0
        其余 14 条问句在夹具里没有任何对应内容 ⇒ 各降级 90
        合计 14 × 90 = 1260，分母 15 × 90 = 1350 ⇒ 93.33%

    ⚠⚠ 断言必须钉 **`pct`** 而不是 `degraded`：`degraded` 走的是
    `raw()` 那条路，压根不过 `rate()`，所以 M9 动不了它。
    第一版钉了 `degraded`，于是 M9 依然绿 —— 又一次「测的不是
    运行时真正消费的那份」。

    ⚠ 这里只钉**逐问句的精确值**，不钉「14×N」这种手算合计 ——
    池子取的是块数 35 的那 70 篇里的前 60 篇，其中「只含单词」的篇数
    取决于它们落在样本里的比例，手算极易错。
    """
    rc, out, data = jout(lib, "--only", "degradation")
    assert rc == 0, out
    d = data["degradation"]
    per = {r["q"]: r["all_degraded"] for r in d["per_question"]}
    # 夹具里只有后 N_ONLY2 篇**不含**窄短语 ⇒ 一级打不中 ⇒ 恰好这么多降级。
    # ⚠ 这就是极性锚：判反的话这里会变成 N_HIT1。
    assert per["这篇用了什么注意力机制"] == N_ONLY2, (
        "含窄短语的 %d 篇不该被算成降级；实测 %d"
        % (N_HIT1, per["这篇用了什么注意力机制"]))
    # 夹具里有内容的概念不止一个（`attention mechanism` / `graph neural
    # network` / `baseline` 都是表内词且被埋进了正文）⇒ 逐条钉数字会变成
    # 打地鼠，夹具一改就过期（已经因此错了三轮）。
    # ⇒ 改成**通用且自证**的口径：每条问句的降级数必须等于
    #    「全库篇数 − 含该问句**任一**术语英文短语的篇数」，那个篇数由
    #    **判据自己**用字面子串数出来（独立于被测物走的那条 FTS 支路）。
    # ⚠ 必须是「任一」而不是「拼接」：一级表达式是各术语短语的 **OR**，
    #   而窄短语是它们拼起来的一个串（`graph neural network training`）。
    #   按拼接串找会得出「一篇都没命中」⇒ 期望 90 降级 ⇒ 与实测 0 冲突。
    # ⚠ 还要算上问句里**本来就有的英文**：`baseline` 不经术语替换，
    #   它直接留在查询里被 FTS 匹配（漏了它就会期望 90 降级、实测 0）。
    # ⚠ 计数必须用**词边界**，不能用 `in` 子串：FTS 的 `"experiment"`
    #   短语**不匹配** `experiments`（不同 token），而 `"experiment" in
    #   "experiments"` 是 True ⇒ 用子串会数出一批「命中」而实测没命中。
    import re as _re
    con = sqlite3.connect(str(lib))
    try:
        texts = {}
        for pid, in con.execute("SELECT DISTINCT paper_id FROM chunks"):
            texts[pid] = [(t or "").lower() for t, in con.execute(
                "SELECT text FROM chunks WHERE paper_id=?", (pid,))]
        for r in d["per_question"]:
            q = r["q"]
            _, hit_zh = _rewrite_with_hits(q)
            phrases = [_TERMS[z].lower() for z in hit_zh if z in _TERMS]
            phrases += [w.lower() for w in _re.findall(r"[A-Za-z][A-Za-z-]{2,}", q)]
            pats = [_re.compile(r"(?<![a-z0-9])%s(?![a-z0-9])"
                               % _re.escape(ph).replace(r"\ ", r"\s+"))
                    for ph in phrases]
            n_with = sum(1 for ts in texts.values()
                         if any(p.search(t) for p in pats for t in ts))
            assert r["all_degraded"] == N_PAPERS - n_with, (
                q, r["all_degraded"], N_PAPERS - n_with, phrases)
    finally:
        con.close()
    assert d["D_full"]["den"] == 15 * N_PAPERS
    # 比例算术：pct 必须等于 degraded/den（取反会破坏这一条）
    for k in ("A_ascending", "D_full"):
        assert round(d[k]["pct"], 2) == round(
            100.0 * d[k]["degraded"] / d[k]["den"], 2), d[k]


# ============================================================ ⑤ 二级兜底

def test_二级兜底能跑完且分母自洽(lib):
    rc, out, data = jout(lib, "--only", "level2")
    assert rc == 0, out
    d = data["level2"]
    assert d["den"] == d["n_questions"] * d["n_papers"]
    # 二级只会比一级命中更多 ⇒ 降级率不可能更高
    assert d["level2_degraded"] <= d["level1_degraded"]
    assert d["rescued"] == d["true"] + d["false"]


def test_救对救错极性钉死(lib):
    """⚠ 这是唯一能抓住「真/假判反」的断言。

    夹具里后 %d 篇只含**单词** `mechanism` ⇒ 一级打不中、二级词级支路
    才捞得到，而那些块**不含**窄短语 `attention mechanism`
    ⇒ 它们**必然**是假命中。

    变异把判据写反时（真/假对调）这里立刻红。
    任何只查「分母自洽」的断言在取反后都照样绿 —— 那版栽过
    （`degraded` 走 `raw()`，取反发生在 `rate()` 算出的 `pct` 上）。
    """
    rc, out, data = jout(lib, "--only", "level2")
    assert rc == 0, out
    d = data["level2"]
    row = [r for r in d["rows"] if r["narrow"] == NARROW_PHRASE]
    assert row, "没量到窄短语为 %s 的问句" % NARROW_PHRASE
    row = row[0]
    assert row["only_level2"] == N_ONLY2, row
    # 块里只有 `mechanism`、没有窄短语 ⇒ 全部假命中
    assert row["true"] == 0 and row["false"] == N_ONLY2, row
    assert row["false_pct"] == 100.0, row
    # ⚠ 聚合**不许**手写常量：夹具里还有别的问句会落进「二级独占」那一档
    #   （`消融实验` 与 `这批实验跑了多久` 都因为那个 `experiments` 复数），
    #   写死 N_ONLY2 会在夹具一改时立刻过期。⇒ 从逐行自己求和。
    assert d["rescued"] == sum(r["only_level2"] for r in d["rows"]), d
    assert d["true"] == sum(r["true"] for r in d["rows"]), d
    assert d["false"] == sum(r["false"] for r in d["rows"]), d
    assert d["true"] + d["false"] == d["rescued"], d


def test_一级已命中的论文不进二级独占那档(lib):
    """前 %d 篇含**短语**，一级就命中 ⇒ 绝不能被算成「二级救回」。

    把一级命中重复计入「救回」会让降级率虚降、假命中率虚高。
    """ % N_HIT1
    rc, out, data = jout(lib, "--only", "level2")
    assert rc == 0, out
    d = data["level2"]
    row = [r for r in d["rows"] if r["narrow"] == NARROW_PHRASE][0]
    assert row["only_level2"] < N_PAPERS, "一级命中的 %d 篇被算进救回了" % N_HIT1
    # 二级降级数不可能多于一级降级数（多发的那一支只会多命中）
    assert d["level2_degraded"] <= d["level1_degraded"], d


def test_降级窄短语的复合词被单独标出(lib):
    """`消融实验` 不在词表里，只因含 `实验` 才被替换 ⇒ 概念已丢。

    ⚠ 第一版试图**自动**检测（术语两侧还有汉字就算降级），结果
    **8/8 问句全部被标红**（3478/3478）—— 句子里任何非句首术语
    两侧都有汉字，包括 `注意力机制` 这种**完整的表内词**。
    ⇒ 恒真的检测器等于没有检测。⇒ 改成逐个核实的显式名单。
    """
    rc, out, data = jout(lib, "--only", "level2")
    assert rc == 0, out
    marked = [r for r in data["level2"]["rows"] if r["degraded_by"]]
    for r in marked:
        assert r["degraded_by"] in DEGRADED_COMPOUNDS
        # 被标记的问句**必须**真的含那个复合词（否则标记是凭空的）
        assert r["degraded_by"] in r["q"], r
    # ⚠ 反向：`注意力机制` 是**完整的表内词**，问句里没有被更长的复合词
    #    顶替它 ⇒ 不许被标成降级。
    attn = [r for r in data["level2"]["rows"]
            if r["narrow"] == NARROW_PHRASE]
    assert attn, "夹具里应当有窄短语为 %s 的问句" % NARROW_PHRASE
    assert all(not r["degraded_by"] for r in attn), (
        "「这篇用了什么注意力机制」的窄短语是完整的表内词，"
        "不该被标成降级：%s" % attn)


def test_降级窄短语的救对不计入可靠数(lib):
    """被降级窄短语撑起来的「救对」必须从可靠数里扣掉。

    ⚠ 那个减法只出现在**人读输出**里（`--json` 没有这行）——
    拿 `jout()` 的输出去找它必然找不到（第一版就这么错的）。
    """
    rc, out, data = jout(lib, "--only", "level2")
    assert rc == 0, out
    d = data["level2"]
    # ⚠ 必须 > 0：夹具里 `作者做了哪些消融实验` 的二级独占救回非零，
    #   否则这条判据整个分支都不执行 ⇒ 恒真（M13 变异就是这么绿的）。
    assert d["degraded_narrow_pairs"] > 0, (
        "夹具造不出「降级窄短语的二级救回」场景，这条判据会变成空命题")
    assert d["degraded_narrow_pairs"] <= d["rescued"]
    rc2, text = run(lib, "--only", "level2")
    assert rc2 == 0, text
    assert ("%d − %d" % (d["true"], d["degraded_narrow_pairs"])) in text, (
        "输出里那个减法必须真的减了降级那部分")
    assert "可靠救对" in text


def test_二级那一行出现在全量输出里(lib):
    rc, out = run(lib)
    assert rc == 0, out
    assert "⑤ 二级" in out
    assert "一级口径" in out and "含二级" in out


def test_排除项三类都报了(lib):
    rc, out = run(lib, "--only", "sections")
    assert rc == 0, out
    for lab in ("基线", "超参", "未来工作"):
        assert lab in out, lab
