"""「论文数 ≠ 可检索数」这条不变量，以及它必须被**报告出来**。

## 为什么要钉这条

2026-10-07 实测踩到的事实：真库 `papers` 有 18142 行，但**只有 799 行有
chunk**（4.4%）。那 17343 行只有 title/abstract/venue ——
没有全文、没有 chunk、没有向量，**向量检索召不回**。

而 `scripts/papers/doctor_papers.py` 与 `indexer/pipeline.py::stats` 当时都把
两个数**并排打印**：

    18142 篇 / 47867 chunk / 583.7MB

两个数分母不同，并排出来正好被读成「18142 篇被解析成了 47867 块」。
这是本项目反复在治的假绿灯的第四例：前几例是「跑完了 ≠ 达标」
（工作流 `accept:`），这一例是「入库了 ≠ 能用」。

⇒ 修法不是把 `papers` 改掉（它是真事实），而是**必须显式报覆盖率，
且覆盖率不满时主动说破**，不能只加个数字指望读者自己反应过来
（见 [[恒绿不是绿，是量不到东西]]）。

## ⚠ 本判据最容易犯的错：拿真库那段冒充 fixture

`doctor.check()` 会**同时**体检真库（`active`）和指定库（`dev`）。
早期版本断言 `"解析覆盖率" in txt` —— 而真库恰好也低覆盖率，
于是真库那一段替 fixture 满足了断言，**判据恒绿而毫无分辨力**。

⇒ 所有渲染断言都先**按 fixture 路径切段**，只对该段断言
（见 [[判据的输入与被测对象共用同一个来源]]）。

同理 fixture 库用**生产 schema**（`db.connect`）而不是手写建表 ——
手写的那份会漂移，缺列时抛 `no such column: year` 让判据假红。

## ⚠⚠ 本文件曾经污染了整个 tests/scripts 目录

最早版本有一句：

    if str(_ROOT) not in sys.path:
        sys.path.insert(0, str(_ROOT))     # ← 元凶

它会让**整目录**多一条红：
`test_backfill_embeddings.py::test_批失败必须被计数并报出来`。
而单跑那条是绿的 ⇒ 典型的**测试间干扰**，很容易被误判成
「我改了 pipeline 所以弄坏了 backfill」。

定位靠二分：排除本文件整目录 → 320 零红；只去掉这句 insert → 334 零红。
**去掉之后本文件的 14 条仍然全绿** ⇒ pytest 的 rootdir/conftest 已经
把项目根放进了路径，这句 insert 纯属多余且有害。
（同仓已有 `test_syspath_insert_depth.py` 在盯这件事，我第一版还是踩了。）

⇒ 新写判据时**不要**自己 `sys.path.insert`；需要导入生产模块就走
`importlib.util.spec_from_file_location` 或让 conftest 处理。

## fixture 形状的用意

刻意让**篇数 ≠ 块数 ≠ 总块数**三者互不相同：

    p1: 1 块   p2: 1 块   p3: 3 块   ← parsed=3, chunks=5, papers=6

⇒ 退化「算成 papers=6」、「算成 chunks=5」与正确值 3 三者互不相同，
判据在数学上就能区分。

## 本判据要防的退化

1. `parsed_papers` 被算成 `papers` ⇒ 覆盖率永远 100%
2. `parsed_papers` 被算成 `count(*) FROM chunks`（**块数当篇数**）
3. 渲染层那段警告被删掉，函数还在、报告不再说
4. 警告只在 fixture 造不出的条件下出现
"""
import importlib.util
import json as _json
import sqlite3
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]


def _load(name, relpath):
    """按路径加载脚本模块 —— 不靠 sys.path 注入（守卫会查插入深度）。"""
    spec = importlib.util.spec_from_file_location(name, _ROOT / relpath)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


doctor = _load("doctor_papers_cov", "scripts/papers/doctor_papers.py")


# ---------------------------------------------------------------- fixture

def _make_db(path: Path, papers=6, parsed=3):
    """用**生产 schema** 建一个小库。块数刻意与篇数不同。"""
    from db import connect
    conn = connect(str(path))
    for i in range(papers):
        conn.execute("INSERT INTO papers (id, title, abstract, source) "
                     "VALUES (?,?,?,?)", ("p%d" % i, "T%d" % i, "A" * 200, "arxiv"))
    # parsed=3 -> p0/p1 各 1 块，p2 3 块 ⇒ chunks=5（≠ 篇数 3）
    per = {0: 1, 1: 1, 2: 3}
    cid = 0
    for pid, n in per.items():
        if pid >= parsed:
            break
        for s in range(n):
            cid += 1
            conn.execute("INSERT INTO chunks (paper_id, seq, text) "
                         "VALUES (?,?,?)", ("p%d" % pid, s, "x" * 300))
            # 与 chunk 一一对应的向量 —— 没有它，「库里躺着 N 条向量
            # 却无人使用」那条警告的正确前提就不存在（实测踩过）
            conn.execute("INSERT INTO embeddings (chunk_id, dim, model, vector) "
                         "VALUES (?,?,?,?)", (cid, 1024, "bge-m3", b"\x00" * 8))
    conn.commit()
    conn.close()
    return path


@pytest.fixture()
def lib(tmp_path):
    return _make_db(tmp_path / "papers.db")


def _dev_section(lib: Path) -> str:
    """只取 report 里**指定库**那一段，切不出来就当场失败。

    ⚠ 不能直接对全文断言 `in txt` —— `check()` 会连真库一起体检，
      真库的低覆盖率会替 fixture 满足断言（见模块 docstring）。
    """
    txt = doctor.render(doctor.check(str(lib)))
    marker = str(lib)
    assert marker in txt, (
        "渲染结果里找不到 fixture 库的路径 %s —— 切不出它的段落，"
        "本判据会退化成「拿真库那段冒充 fixture」" % marker)
    start = txt.index(marker)
    rest = txt[start + len(marker):]
    # 该段以「下一个顶格 [标题]」为界
    nxt = rest.find("\n  [")
    return rest if nxt < 0 else rest[:nxt]


# ------------------------------------------------- _db_stats 的 parsed_papers

def test_parsed_papers_counts_distinct_papers_not_chunks(lib):
    """核心：parsed 是**篇数**，不是块数。"""
    s = doctor._db_stats(lib)
    assert s["papers"] == 6
    assert s["chunks"] == 5
    assert s["parsed_papers"] == 3, (
        "parsed_papers 应是「有 chunk 的 distinct 论文数」=3；"
        "算成 count(*) FROM chunks 会得 5，算成 papers 会得 6")


def test_parsed_papers_is_never_above_papers(lib):
    s = doctor._db_stats(lib)
    assert s["parsed_papers"] <= s["papers"]


def test_fully_parsed_library_reports_full_coverage(tmp_path):
    """全部论文都有块时，覆盖率是 100%，不该误报。"""
    lib = _make_db(tmp_path / "full.db", papers=2, parsed=2)
    s = doctor._db_stats(lib)
    assert s["parsed_papers"] == 2 == s["papers"]


def test_db_without_chunks_table_does_not_crash(tmp_path):
    """缺 chunks 表时不得抛异常。

    ⚠ 如实记录一处**已知不对称**：`embeddings` 分支有独立的 try 保护
    （见既有用例 `test_db_stats_detects_empty_embedding_table`），
    而 `chunks` 分支没有 ⇒ 缺 chunks 表会让整个 `ok` 变 False。
    这不是本次改动引入的，真实库由 `db.connect` 建全套表也不会出现；
    本判据只保证「返回结构完整、parsed_papers 为 0、不抛异常」。
    """
    lib = tmp_path / "nochunk.db"
    conn = sqlite3.connect(str(lib))
    conn.execute("CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT, "
                 "abstract TEXT, venue TEXT, url TEXT, pdf_path TEXT, "
                 "year INT, citation_count INT, source TEXT, added_at TEXT, "
                 "meta_json TEXT)")
    conn.execute("INSERT INTO papers (id, source) VALUES ('p0','arxiv')")
    conn.commit(); conn.close()
    s = doctor._db_stats(lib)          # 关键：不抛异常
    assert "parsed_papers" in s
    assert s["parsed_papers"] == 0


def test_missing_file_does_not_raise(tmp_path):
    s = doctor._db_stats(tmp_path / "nope.db")
    assert s["parsed_papers"] == 0
    assert s["ok"] is False


# -------------------------------------------------- 报告必须主动说破

def test_report_flags_partial_parse_coverage(lib):
    """覆盖率不满时，报告里必须出现警告 —— 这条判据的主体。"""
    sec = _dev_section(lib)
    # ⚠ 标记词随 2026-10-07 的口径修正从「全文解析率」改成「有全文 … · 有 chunk …」，
    #   这几处 quiet 判据**必须同步**，否则它们会退化成「子串不在 ⇒ 恒绿」。
    assert "有全文" in sec, (
        "指定库那段没报「有全文」的真实数。18142 篇 / 47867 块并排打印会被读成"
        "「18142 篇被解析了」—— 这正是本判据要防的误读")
    assert "有 chunk 3" in sec, "同时必须报「有 chunk」的篇数（两个数不能混）"


def test_report_says_missing_papers_are_still_in_fts(lib):
    """⚠ 更正措辞的回归判据（2026-10-07）。

    早先版本写「其余 N 篇**检索召不回**」，那是**错的**：
    `papers_fts` 实测覆盖**全部 18142 篇**（含这批），字面词照样命中。
    把「没有向量」推广成「召不回」是一次过度推广 —— 同一条
    `retrieve()` 实测里，纯 FTS 8 条结果中就有 5 条来自这批无向量论文。

    ⇒ 报告必须说清「仍在 papers_fts 范围内，只是缺语义腿」。
    """
    sec = _dev_section(lib)
    assert "papers_fts" in sec, (
        "报告没说清这批论文仍在 papers_fts 检索范围内。"
        "「没有向量」≠「召不回」，别退回那个过度推广的说法")
    assert "语义" in sec, "要点明丢的是语义腿，而不是整条检索路径"


def test_report_does_not_claim_them_unretrievable(lib):
    """反向钉：不得出现「整条腿空了 / 完全召不回」这类说法。"""
    sec = _dev_section(lib)
    for bad in ("向量检索召不回", "全部检索召不回", "完全搜不到"):
        assert bad not in sec, "报告出现了过度推广的说法：%r" % bad


def test_report_states_unparsed_papers_are_not_retrievable(lib):
    """只给数字不够：必须说明缺的是向量，否则等于没报。"""
    sec = _dev_section(lib)
    assert "召不回" in sec or "召不中" in sec or "检索召回" in sec


def test_report_warns_papers_count_is_not_vector_corpus(lib):
    sec = _dev_section(lib)
    assert "向量" in sec and "语料规模" in sec, (
        "要点破「篇数 ≠ 向量语料规模」，否则读者仍会拿 6 当语义检索的语料规模")


def test_report_quiet_when_fully_parsed(tmp_path):
    """全解析时不许刷警告（恒红也是错）。"""
    lib = _make_db(tmp_path / "full.db", papers=2, parsed=2)
    assert "有全文" not in _dev_section(lib)


def test_report_quiet_on_empty_library(tmp_path):
    lib = _make_db(tmp_path / "empty.db", papers=0, parsed=0)
    assert "有全文" not in _dev_section(lib)


# ------------------------------------------ pipeline.stats 也必须说破

def _stats_out(lib: Path, capsys) -> str:
    from indexer import pipeline
    pipeline.stats(str(lib))
    return capsys.readouterr().out


def test_pipeline_stats_prints_coverage(tmp_path, capsys):
    """`python -m indexer.pipeline --stats` 是另一个并排报数的地方。"""
    lib = _make_db(tmp_path / "p.db", papers=6, parsed=3)
    out = _stats_out(lib, capsys)
    assert "有 chunk 3/6" in out, "必须报出「有 chunk」的真实数"
    assert "不等于" in out, "必须说清「有 chunk」不等于「有全文」"


def test_pipeline_stats_quiet_when_full(tmp_path, capsys):
    lib = _make_db(tmp_path / "full.db", papers=2, parsed=2)
    assert "有全文" not in _stats_out(lib, capsys)


# ============================ 第五例：向量腿是不是真开着 ==================
#
# 「回填 100% 完成」说的是**库里有多少行向量**，一个字都没说
# 「检索侧用不用得上」。实测真库：47867 行向量、dim 全 1024、模长全 1.0、
# 库内向量自检索排第 1 —— 向量本身完全健康；而 `PaperRetriever` 默认端点
# 打 `localhost:11434`，本机连不上 ⇒ `_embed_query` 返回 None ⇒
# **向量腿整条被跳过**，`retrieve()` 静默退化成纯 FTS，不报错不提示。
#
# ⚠ 判据**不真连网络**（会 flaky）：`_embed_leg_probe` 只测「不崩、
#   返回结构完整、probed 标志对」，连通与否由 render 层注入 report 来测。

def _render_with_leg(tmp_path, leg, papers=6, parsed=3):
    lib = _make_db(tmp_path / "leg.db", papers=papers, parsed=parsed)
    report = doctor.check(str(lib))
    report["embed_leg"] = leg
    txt = doctor.render(report)
    marker = str(lib)
    assert marker in txt
    rest = txt[txt.index(marker) + len(marker):]
    nxt = rest.find("\n  [")
    return rest if nxt < 0 else rest[:nxt]


def test_unreachable_leg_warns_vectors_are_unused(tmp_path):
    """端点不通 + 库里有向量 ⇒ 必须报「无人使用」。"""
    sec = _render_with_leg(tmp_path, {
        "probed": True, "url": "http://localhost:11434",
        "reachable": False, "reason": "连不上 http://localhost:11434：Connection refused"})
    assert "不可达" in sec
    assert "一条都用不上" in sec, (
        "必须说清「向量躺在库里但检索侧用不上」—— 只说「端点不可达」"
        "读者会以为向量有问题，而实测向量完全健康")
    assert "静默退化成纯 FTS" in sec
    assert "PAPER_EMBED_URL" in sec, "要给出可执行的处方"


def test_unreachable_leg_but_no_vectors_stays_quiet(tmp_path):
    """没有向量时，端点不可达不该刷「无人使用」警告（恒红也是错）。"""
    lib = _make_db(tmp_path / "novec.db", papers=2, parsed=0)
    for i in range(0):
        pass
    # 直接把 embeddings 清掉，模拟「还没回填」
    import sqlite3 as _s
    conn = _s.connect(str(lib)); conn.execute("DELETE FROM chunks")
    conn.execute("DELETE FROM embeddings"); conn.commit(); conn.close()
    report = doctor.check(str(lib))
    report["embed_leg"] = {"probed": True, "url": "http://x",
                           "reachable": False, "reason": "连不上"}
    txt = doctor.render(report)
    assert "一条都用不上" not in txt


def test_reachable_leg_reports_ok(tmp_path):
    sec = _render_with_leg(tmp_path, {
        "probed": True, "url": "http://127.0.0.1:11450",
        "reachable": True, "reason": ""})
    assert "端点可达" in sec
    assert "不可达" not in sec and "一条都用不上" not in sec


def test_unprobeable_leg_is_said_not_hidden(tmp_path):
    """探不到端点时也要说出来，不能静默跳过。"""
    sec = _render_with_leg(tmp_path, {
        "probed": False, "url": "", "reachable": False, "reason": "拿不到端点解析"})
    assert "没探成" in sec, "探测失败必须说破（降级优先）"


def test_embed_leg_probe_returns_structured_result(monkeypatch):
    """探测函数本身：结构完整，且不会抛异常。"""
    out = doctor._embed_leg_probe()
    assert set(out) >= {"probed", "url", "reachable", "reason"}
    assert isinstance(out["probed"], bool)
    assert isinstance(out["reachable"], bool)
    if not out["probed"]:
        assert out["reason"], "探不到时必须写明原因"

# ================= 「有 chunk」≠「有全文」（2026-10-07 抓取后新增）=========
#
# 抓取脚本对**没有全文的论文也用摘要切块** ⇒ `parsed_papers`（有 chunk）
# 会把「只有摘要的」一起算进来。真库实测同一时刻：
#     有 chunk 1368（7.3%）而真正有全文的只有 786（4.2%）—— 虚高 50%。
#
# ⇒ 报告必须**同时给出两个数**并说清区别；只给一个就是假数。
# 判据用 `meta_json.local_txt` 声明，**不按文件名反推**（含斜杠的 id 会追加
# sha1 短哈希防撞名，落地文件名不可逆）。

def _db_with_meta(path: Path, specs):
    """specs: [(paper_id, abstract_len, local_txt_declared), ...]"""
    from db import connect
    conn = connect(str(path))
    import json as _json
    for pid, alen, has_local in specs:
        meta = {"local_txt": "papers/%s.txt" % pid.replace("/", "_")} if has_local else {}
        conn.execute("INSERT INTO papers (id,title,abstract,source,meta_json) "
                     "VALUES (?,?,?,?,?)",
                     (pid, "T" + pid, "A" * alen, "arxiv", _json.dumps(meta)))
    conn.commit(); conn.close()
    return path


def test_db_stats_separates_fulltext_from_parsed(tmp_path):
    """`_db_stats` 必须把两个数分开，不能只给 parsed。"""
    lib = _db_with_meta(tmp_path / "meta.db", [
        ("p0", 200, True),    # 有全文
        ("p1", 200, True),    # 有全文
        ("p2", 200, False),   # 无全文
        ("p3", 200, False),   # 无全文
    ])
    s = doctor._db_stats(lib)
    assert s["fulltext_papers"] == 2, "有全文的论文数应等于声明 local_txt 的篇数"
    assert s["papers"] == 4


def _pure_check(monkeypatch, lib):
    """让 `doctor.check()` 只剩 `_db_stats` 这一个真读库的动作。

    ## 为什么要打桩

    `check()` 除了 `_db_stats` 还会做**真实 IO**：连网探 embedding 端点、
    扫 `<data_root>/papers/` 目录、读真库、跑 git。在同一测试目录里调它，
    会给别的测试引入不可预期的全局副作用
    （实测让 `test_backfill_embeddings::test_批失败必须被计数并报出来`
    单跑绿、整目录红）。

    ⇒ 这里把那几个 IO 函数换成常量桩，让 `check()` 变成**纯函数**，
    于是 `render()` 的输入形状由 `check()` 保证，
    断言就可以落在**行为**上而不是源码文本上。
    """
    monkeypatch.setattr(doctor, "_dpr_source_alive",
                        lambda: {"root": "x", "top_level_files": 0,
                                 "readable_papers": 0})
    monkeypatch.setattr(doctor, "_source_health", lambda db: {"ok": True, "rows": 0})
    monkeypatch.setattr(doctor, "_fulltext_verbatim", lambda db: {"ok": True})
    monkeypatch.setattr(doctor, "_orphan_source_files",
                        lambda db, limit=12: {"ok": True, "total_txt": 0,
                                              "orphans": 0, "sample": []})
    monkeypatch.setattr(doctor, "_embed_leg_probe",
                        lambda: {"probed": False, "url": "", "reachable": False,
                                 "reason": "桩：不连网"})
    # ⚠ `_pull_state` 也是真 IO（读 data_root 下的 state 文件）。
    #   不 stub 的话，判据会读到**开发者本机**的拉取状态 ——
    #   别人机器上要么没这个文件、要么刚跑过 ⇒ 判据依赖环境。
    monkeypatch.setattr(doctor, "_pull_state",
                        lambda *a, **k: {"present": False, "path": "x",
                                         "reason": "桩：未提供", "last_ok_at": "",
                                         "hours_since": None, "last_new": None,
                                         "last_result": "", "stale": None})
    monkeypatch.setattr(doctor, "_in_git_tracked", lambda db: False)
    monkeypatch.setattr(doctor, "_ignored_by_git", lambda db: False)
    monkeypatch.setattr(doctor, "_in_dist", lambda: [])
    return doctor.check(str(lib))


def _db_mixed(tmp_path):
    """3 篇：有全文+3 块 / 只有摘要 1 块 / 完全无块。"""
    from db import connect
    import json as _json
    lib = tmp_path / "mixed.db"
    conn = connect(str(lib))
    for pid, has_local in (("p0", True), ("p1", False), ("p2", False)):
        meta = {"local_txt": "papers/x.txt"} if has_local else {}
        conn.execute("INSERT INTO papers (id,title,abstract,source,meta_json) "
                     "VALUES (?,?,?,?,?)", (pid, "T" + pid, "A" * 200,
                                            "arxiv", _json.dumps(meta)))
    for i in range(3):
        conn.execute("INSERT INTO chunks (paper_id,seq,text) VALUES (?,?,?)",
                     ("p0", i, "x" * 900))
    conn.execute("INSERT INTO chunks (paper_id,seq,text) VALUES ('p1',0,?)",
                 ("y" * 1300,))
    conn.commit(); conn.close()
    return lib


def test_pure_check_shape_is_stable(monkeypatch, tmp_path):
    """先确认桩化后的 `check()` 真的能产出可渲染的 report。"""
    lib = _db_mixed(tmp_path)
    r = _pure_check(monkeypatch, lib)
    for k in ("active", "dev", "dpr_source", "source_health", "fulltext_verbatim",
              "orphan_source", "embed_leg", "in_git", "git_ignored", "in_dist",
              "regenerable", "verdict", "exit_code"):
        assert k in r, "check() 少了一个键：%s" % k
    doctor.render(r)          # 不抛异常即算形状可用


def test_report_prints_both_numbers_and_says_they_differ(monkeypatch, tmp_path):
    """**行为级**：报告里两个数都在、不相等，且说清不能混。

    这条替代此前那条「源码文本断言」—— 后者只证明模板里有这几个字，
    不能证明真的算对了。抓取脚本对无全文的论文也切摘要块，
    于是「有 chunk」会把只有摘要的一起算进来（真库 1368 vs 真全文 786）。
    """
    lib = _db_mixed(tmp_path)
    txt = doctor.render(_pure_check(monkeypatch, lib))
    marker = str(lib)
    assert marker in txt
    sec = txt[txt.index(marker) + len(marker):]
    nxt = sec.find("\n  [")
    sec = sec if nxt < 0 else sec[:nxt]

    assert "有全文 1/3" in sec, "必须给「有全文」的真实数（1 篇声明了 local_txt）：\n%s" % sec
    assert "有 chunk 2" in sec, "必须同时给「有 chunk」的篇数（2 篇有块）：\n%s" % sec
    assert "不能混" in sec, "必须说清两个数不能混"


# ── 「有全文」有两个数 + 悬空片段要有主语（2026-10-08 用户视角读输出）──
#
# ## 为什么要加这两条
# 体检脚本的输出里，原文只有一行：
#     title/abstract/venue，**没有全文、没有 chunk、没有向量**。
# 它**没有主语**（`unparsed` 那个变量算出来却从没被用过）。
# ⚠ 危害不是「句子难看」，是**主语丢了会自动贴到上一个数上**：
#   紧挨着的上一句是「真正的全文覆盖率是上面那个 4.7%」，
#   读者会以为「没有全文」说的是那 871 篇 —— 而那 871 篇**恰恰是有全文的**。
#
# ## 另一条：「有全文」其实有两个数
#   fulltext_papers     = 声明了 local_txt ⇒「磁盘上有全文文件」  871
#   body_chunked_papers = 块确实由正文切出 ⇒「读到的是正文」      817
# 两者都合理，但同一个概念在体检脚本与 `score_papers.py` 里给出两个数，
# 谁都没提对方 ⇒ 用户只会以为其中一个坏了。

def _db_declared_but_abstract(tmp_path):
    """3 篇：p0 声明了全文但块是摘要切出 / p1 真·全文 / p2 完全无块。

    ⚠ 刻意造出 `declared(2) != body_chunked(1)` —— 真库正是这个形态
       （59 篇 `chunk_basis='api'` 却有 `local_txt` 声明）。
    """
    import json as _json
    from db import connect
    lib = tmp_path / "gap.db"
    conn = connect(str(lib))
    spec = (("p0", {"local_txt": "papers/x.txt", "chunk_basis": "api"}),
            ("p1", {"local_txt": "papers/y.txt", "chunk_basis": "fulltext"}),
            ("p2", {}))
    for pid, meta in spec:
        conn.execute("INSERT INTO papers (id,title,abstract,source,meta_json) "
                     "VALUES (?,?,?,?,?)",
                     (pid, "T" + pid, "A" * 200, "arxiv", _json.dumps(meta)))
    for pid, n in (("p0", 1), ("p1", 2)):
        for i in range(n):
            conn.execute("INSERT INTO chunks (paper_id,seq,text) VALUES (?,?,?)",
                         (pid, i, "x" * 900))
    conn.commit(); conn.close()
    return lib


def _section_for(txt, lib):
    """按 fixture 路径切段 —— 绝不让真库那段替 fixture 满足断言。"""
    marker = str(lib)
    assert marker in txt, "报告里找不到 fixture 库的路径"
    sec = txt[txt.index(marker) + len(marker):]
    nxt = sec.find("\n  [")
    return sec if nxt < 0 else sec[:nxt]


def test_db_stats给出正文块的篇数且只有一个定义(monkeypatch, tmp_path):
    """判据只有一个定义：`scripts.score_papers._basis_of`，不许复刻一份。"""
    lib = _db_declared_but_abstract(tmp_path)
    s = doctor._db_stats(lib)
    assert s["fulltext_papers"] == 2, \
        "声明 local_txt 的应是 2 篇（p0/p1），实测 %r" % s["fulltext_papers"]
    assert s["body_chunked_papers"] == 1, \
        "块真正由正文切出的只有 p1 一篇，实测 %r" % s["body_chunked_papers"]
    assert s.get("basis_counts", {}).get("abstract") == 1, \
        "p0 声明了全文但块是摘要切出 ⇒ basis 应为 abstract，实测 %r" % s.get("basis_counts")


def test_两个有全文的数都被报出并说清差在哪(monkeypatch, tmp_path):
    lib = _db_declared_but_abstract(tmp_path)
    txt = doctor.render(_pure_check(monkeypatch, lib))
    sec = _section_for(txt, lib)
    assert "两个不同的数" in sec, "两个口径不一致时必须说破：\n%s" % sec
    assert "2 篇" in sec and "1 篇" in sec, \
        "两个数（声明 2 / 正文切出 1）都必须出现：\n%s" % sec
    assert "差 1 篇" in sec, "必须点出差值并说清是什么：\n%s" % sec
    assert 'basis="fulltext"' in sec, \
        "必须点明打分器用的是哪一个，否则用户无从对账：\n%s" % sec


def test_没有全文那句必须带主语(monkeypatch, tmp_path):
    """⚠ 这条钉的是**形状**，不只是这三个字。

    原实现那行是 `title/abstract/venue，**没有全文、没有 chunk、没有向量**。`
    —— 没有主语。它不会让任何 `in` 断言变红，但会让读者把这句话
    贴到上一个数（871 篇有全文的）上。⇒ 这里扫整段，凡是说
    「没有全文」的句子都必须自带主语。
    """
    lib = _db_declared_but_abstract(tmp_path)
    txt = doctor.render(_pure_check(monkeypatch, lib))
    sec = _section_for(txt, lib)
    offenders = [ln.strip() for ln in sec.splitlines()
                 if "没有全文" in ln and "篇" not in ln and "两个不同的数" not in ln]
    assert not offenders, \
        "这些句子提到「没有全文」却没有主语（篇数），会贴到上一个数上：%r" % offenders
    assert "剩下 1 篇只有 title/abstract/venue" in sec, \
        "必须说清「剩下几篇」：\n%s" % sec


# ── 块→向量的覆盖率（2026-10-09 补的常驻检查）──────────────────────
#
# ## 为什么要补
# 「向量腿能不能用」有**两道独立的门**：
#   ① 库里：每个 chunk 都有向量吗？
#   ② 检索侧：查询向量拿得到吗？（`_embed_leg_probe`，那是第五例假绿灯）
# 体检原来**只守 ②**，而 ① 只在 `embeddings == 0` 时报一句
# ⇒ `embeddings = 40000 / chunks = 67395` 这种**部分覆盖完全静默**。
#
# 而这正是 2026-10-07 真发生过的事：一次带 `--no-embed` 的抓取让
# 「更新」的那 35 篇重切了块，`embeddings.chunk_id REFERENCES chunks(id)
# ON DELETE CASCADE` 连带删掉 2329 条向量 —— 当时是**事后手工查库**才发现的。
# ⇒ 覆盖率必须是常驻检查，不能靠想起来。

def _db_partial_vectors(tmp_path, name="part.db", with_vec=2, chunks=4):
    """4 个块，只给 2 个块配向量 ⇒ 50% 覆盖。

    ⚠ 插入顺序必须是 papers → chunks → embeddings：
       `chunks.paper_id REFERENCES papers(id)`，
       先插块会 IntegrityError（我第一版就是这么炸的）。
    """
    import struct as _struct
    from db import connect
    lib = tmp_path / name
    conn = connect(str(lib))
    for i in range(chunks):
        conn.execute("INSERT INTO papers (id,title,abstract,source,meta_json) "
                     "VALUES (?,?,?,?,?)", ("p%d" % i, "T%d" % i, "A" * 200,
                                            "arxiv", _json.dumps({})))
    for i in range(chunks):
        conn.execute("INSERT INTO chunks (paper_id,seq,text) VALUES (?,?,?)",
                     ("p%d" % i, i, "x" * 900))
    ids = [r[0] for r in conn.execute("SELECT id FROM chunks ORDER BY id")]
    for cid in ids[:with_vec]:
        conn.execute("INSERT INTO embeddings (chunk_id,dim,vector,model) "
                     "VALUES (?,?,?,?)",
                     (cid, 2, _struct.pack("<2f", 1.0, 0.0), "bge-m3"))
    conn.commit(); conn.close()
    return lib


def test_db_stats数出没有向量的块(tmp_path):
    lib = _db_partial_vectors(tmp_path)
    s = doctor._db_stats(lib)
    assert s["chunks"] == 4 and s["embeddings"] == 2, \
        "夹具前提：4 块 2 向量，实测 %d/%d" % (s["chunks"], s["embeddings"])
    assert s["chunks_without_vector"] == 2, \
        "应有 2 个块没有向量，实测 %r" % s["chunks_without_vector"]


def test_部分覆盖必须告警并给出成因与处方(monkeypatch, tmp_path):
    lib = _db_partial_vectors(tmp_path)
    txt = doctor.render(_pure_check(monkeypatch, lib))
    sec = _section_for(txt, lib)
    assert "2/4 个块没有向量" in sec, "必须报出条数：\n%s" % sec
    assert "覆盖 50.00%" in sec, "必须报出覆盖率：\n%s" % sec
    assert "--no-embed" in sec, "必须点名最常见的成因：\n%s" % sec
    assert "CASCADE" in sec, "必须说清连带删除的机制：\n%s" % sec
    assert "backfill_embeddings.py" in sec, "必须给出处方：\n%s" % sec


def test_全覆盖时不得告警(monkeypatch, tmp_path):
    """⚠ **负控**：没有这一条，上面的检查可能恒响 —— 报错了也没人在意。

    ⚠ 也钉住「真的全了就不啰嗦」：库健康时体检不该刷一堆字。
    """
    lib = _db_partial_vectors(tmp_path, name="full.db", with_vec=4, chunks=4)
    s = doctor._db_stats(lib)
    assert s["chunks_without_vector"] == 0, "夹具前提：全覆盖"
    txt = doctor.render(_pure_check(monkeypatch, lib))
    sec = _section_for(txt, lib)
    assert "个块没有向量" not in sec, "全覆盖时不得告警：\n%s" % sec
    assert "指向不存在的块" not in sec, "全覆盖时不得报孤儿：\n%s" % sec


# ── 日更有没有在跑（2026-10-09 补的常驻检查）──────────────────────
#
# ## 为什么要补
# 体检查了规模、覆盖率、向量腿、孤儿文件 —— 偏偏**没查定时拉取跑没跑**。
# 而这是个靠 launchd 维持的库：机器睡着的那个点
# `StartCalendarInterval` **不会补跑**，于是漏跑在库上**不留任何痕迹**
#（没告警、计数只是没涨）。
# ⚠ 实测这一项本该报警：state 里 `last_ok_at = 2026-10-07 19:35`，
#   距当时已 **37.8 小时**，而 `--min-hours` 默认 20。

def _state_file(tmp_path, payload, name="arxiv_pull_state.json"):
    p = tmp_path / name
    p.write_text(payload if isinstance(payload, str) else _json.dumps(payload),
                 encoding="utf-8")
    return p


def _ps(**kw):
    """构造 `_pull_state` 的返回值（用于测**渲染**，不测解析）。

    ⚠⚠ 这里**不能**调 `doctor._pull_state()`：`_pure_check` 已经把那个名字
    换成桩了，`monkeypatch.setattr` 改的是**模块属性** ⇒
    `doctor._pull_state(...)` 调到的仍是桩，会静默返回固定值。
    我第一版就这么写的，症状是「新分支永远不出现」，差点误判成
    「渲染代码没执行」—— 而真因是测试自己把函数换掉了。
    ⚠ 附带一条：pytest 的断言消息会把长字符串**中间省略成 `...`**，
    所以**不能**从失败消息断定「那段文字没渲染」。
    """
    base = {"present": True, "path": "x", "reason": "", "last_ok_at": "",
            "hours_since": None, "last_new": None, "last_result": "", "stale": None}
    base.update(kw)
    return base


def _render_with_ps(monkeypatch, lib, ps):
    r = _pure_check(monkeypatch, lib)
    r["pull_state"] = ps
    return doctor.render(r)


def test_state缺失必须明说而不是安静跳过(monkeypatch, tmp_path):
    """⚠ **缺 state 不等于健康** —— 这一条是本检查最容易犯的错。

    没有 state 文件可能是「没配定时」「从没成功跑过」「换了 data_root」，
    三种都不是「没问题」。安静跳过就等于把「查不到」渲染成「健康」。
    """
    lib = _db_mixed(tmp_path)
    txt = _render_with_ps(monkeypatch, lib,
                          _ps(present=False, reason="没有 arxiv_pull_state.json"))
    assert "看不出日更有没有在跑" in txt, \
        "缺 state 必须明说：\n%s" % txt[txt.index(str(lib)):][:600]
    assert "不是「没问题」" in txt, \
        "必须说清「查不到 ≠ 没问题」：\n%s" % txt[txt.index(str(lib)):][:600]


def test_超过阈值必须报日更停了(monkeypatch, tmp_path):
    lib = _db_mixed(tmp_path)
    old = "2026-10-01 03:00:00"          # 远早于 20 小时
    txt = _render_with_ps(monkeypatch, lib,
                          _ps(last_ok_at=old, hours_since=37.8,
                               last_new=556, stale=True))
    assert "日更停了" in txt, "超过阈值必须报警：\n%s" % txt[-800:]
    assert old in txt, "必须报出上次成功的时间"
    assert "--if-due" in txt, "必须给出可执行的处方：\n%s" % txt[-800:]
    assert "不会补跑" in txt, "必须说清为什么（launchd 不补跑）：\n%s" % txt[-800:]
    assert "556" in txt, "带上一次拉取新增了多少篇，便于判断是'停'还是'没新论文'"


def test_新鲜state必须说ok且不得报警(monkeypatch, tmp_path):
    """⚠ **负控**：恒响的检查等于没有检查。"""
    import datetime as _dt
    lib = _db_mixed(tmp_path)
    now = _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    txt = _render_with_ps(monkeypatch, lib,
                          _ps(last_ok_at=now, hours_since=2.0,
                               last_new=3, stale=False))
    assert "日更正常" in txt, "新鲜 state 应说正常：\n%s" % txt[-800:]
    assert "日更停了" not in txt, "新鲜的 state 不得报停：\n%s" % txt[-800:]


def test_state坏掉必须说坏掉(monkeypatch, tmp_path):
    """⚠ 解析不了就当「没跑过」是不对的，两者要能分开看。"""
    lib = _db_mixed(tmp_path)
    txt = _render_with_ps(monkeypatch, lib,
                          _ps(reason="state 文件**读不出来**：Expecting value"))
    assert "看不出日更有没有在跑" in txt, "坏掉的 state 也要进「查不到」分支"
    assert "日更停了" not in txt, \
        "⚠ 读不出来**不等于**停了 —— 那是在编一个没测过的结论"


def test_从没成功过必须说从没成功过(monkeypatch, tmp_path):
    lib = _db_mixed(tmp_path)
    st = _state_file(tmp_path, {"last_result": "", "last_new": 0})
    info = doctor._pull_state(st)
    assert "从来没成功过" in (info["reason"] or ""), \
        "有 state 但没 last_ok_at ⇒ 从没成功过，实测 reason=%r" % info["reason"]


def test_state过期边界按20小时判(monkeypatch, tmp_path):
    """`_pull_state` 的解析侧：阈值就是 20 小时，两侧都要有断言。"""
    import datetime as _dt
    # 让 now 可控，避免「刚好 19.9 小时」这类擦边
    class _FakeDT(_dt.datetime):
        @classmethod
        def now(cls):
            return cls(2026, 10, 9, 12, 0, 0)
    monkeypatch.setattr("datetime.datetime", _FakeDT)
    for hours, want in ((19.0, False), (21.0, True)):
        when = _FakeDT(2026, 10, 9, 12, 0, 0) - _dt.timedelta(hours=hours)
        st = _state_file(tmp_path, {"last_ok_at": when.strftime("%Y-%m-%d %H:%M:%S"),
                                    "last_new": 1}, name="s%d.json" % int(hours))
        info = doctor._pull_state(st)
        assert info["present"] and info["hours_since"] is not None, \
            "%.0f 小时前应解析出 hours_since，实测 %r" % (hours, info)
        assert info["stale"] is want, \
            "%.0f 小时 ⇒ stale 应为 %r，实测 %r" % (hours, want, info["stale"])


# ─── 覆盖率减法：必须减「名单段里真缺向量的」，不是「名单段全部」────────
#（2026-10-14）
#
# ⚠⚠⚴ **这正是本文件为防假绿灯而加的那条检查自己变成了假绿灯。**
#   `doctor_papers.py:163-169` 的原文：「原来只查 ②，而且 ① 只在
#   `embeddings == 0` 时报一句 ⇒ `embeddings=40000 / chunks=67395` 这种
#   **部分覆盖静默通过** —— 而这正是 2026-10-07 真发生过的。」
#
# 病根：`non_semantic_chunks` 数的是名单段的**全部**块（**含已向量化的**），
# 而 `chunks_without_vector` 数的是**没向量的**块 —— 两者不是子集关系！
# 呈现处 `cw_real = max(0, cw - ns)` 于是**减多了**：
#
#     真库实测 cw=105,602 · ns=170,286 ⇒ max(0, −64,684) = **0**
#     ⇒ 「⚠⚠ N/M 个块没有向量」**永不触发**，体检报「覆盖 100.0%」
#     ⇒ 而真值是 90.2%，且**真的还有 7 条可修缺口**
#
# ⚠ 触发条件是 `ns > cw`：**名单段里已向量化的块足够多时才会发生**
# ⇒ 小合成库（每段最多一块）永远复现不了，必须造「名单段大部分有向量」。

def _db_refs_mostly_vectorized(tmp_path, name="ref.db",
                               n_ref=10, n_ref_vec=9, n_body=2, n_body_vec=0):
    """造一个 `ns > cw` 的库：10 个 References 块里 9 个**已有向量**。

    ⇒ non_semantic_chunks = 10（全部）
    ⇒ chunks_without_vector = (10-9) + 2 = 3
    ⇒ 旧算法 max(0, 3 - 10) = **0** ⇒ 告警被吞掉
    ⇒ 正确算法 max(0, 3 - 1) = **2** ⇒ 告警必须触发
    """
    import struct as _struct
    from db import connect
    lib = tmp_path / name
    conn = connect(str(lib))
    conn.execute("INSERT INTO papers (id,title,abstract,source,meta_json) "
                 "VALUES (?,?,?,?,?)", ("p0", "T", "A" * 200, "arxiv", _json.dumps({})))
    def _add(section):
        conn.execute("INSERT INTO chunks (paper_id,seq,section,text) VALUES (?,?,?,?)",
                     ("p0", conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0],
                      section, "x" * 900))
    for _ in range(n_ref):
        _add("References")
    for _ in range(n_body):
        _add("Method")
    ids = [r[0] for r in conn.execute("SELECT id FROM chunks ORDER BY id")]
    for cid in ids[:n_ref_vec] + ids[n_ref:n_ref + n_body_vec]:
        conn.execute("INSERT INTO embeddings (chunk_id,dim,vector,model) VALUES (?,?,?,?)",
                     (cid, 2, _struct.pack("<2f", 1.0, 0.0), "bge-m3"))
    conn.commit(); conn.close()
    return lib


def test_减法必须用名单段里真缺向量的那个数(tmp_path):
    lib = _db_refs_mostly_vectorized(tmp_path)
    s = doctor._db_stats(lib)
    cw, ns, nsg = (s.get("chunks_without_vector"),
                   s.get("non_semantic_chunks"),
                   s.get("non_semantic_without_vector"))
    assert cw == 3 and ns == 10, "合成库造错了：cw=%r ns=%r" % (cw, ns)
    assert nsg == 1, "名单段里真缺向量的应是 1（10-9），实得 %r" % (nsg,)
    # ⚠ 这就是那个假绿灯的算式
    assert max(0, cw - ns) == 0, "旧算法在这个库上确实算出 0（前提不成立则本判据无信息量）"
    assert max(0, cw - nsg) == 2, "正确算法应算出 2 条真实缺口"


def test_覆盖率告警必须真的触发(tmp_path):
    """⚠⚠ **端到端跑 `render()`**，确认「N/M 个块没有向量」这一行真的出现。

    ⚠ 只钉 `_db_stats` 的两个字段**不够** —— 上一版的病根就在**呈现层的减法**，
    ⚗ 两个字段都对照样能把告警吞掉。
    """
    lib = _db_refs_mostly_vectorized(tmp_path)
    st = doctor._db_stats(lib)
    assert st["chunks_without_vector"] == 3 and st["non_semantic_chunks"] == 10, \
        "合成库没造对，这条判据无信息量：%r" % st
    # ⚠ 用 `_dev_section` 而不是对全文断言 —— 模块 docstring 写过：
    #   `check()` 会连真库一起体检，真库的低覆盖率会**替 fixture 满足断言**。
    sec = _dev_section(lib)
    assert "个块没有向量" in sec, "缺口明明有 2 条，体检却一个字都没报：\n%s" % sec
    assert "2/2 个块没有向量" in sec, \
        "必须报出真实缺口 2/2（denom=12-10=2），实测：\n%s" % sec
    assert "100.00%" not in sec, \
        "⚠ 有缺口却报 100.00%% ⇒ 扫一眼百分比就以为没事：\n%s" % sec


# ─── 「没有本地源」必须拆成两种病因（2026-10-14）──────────────────────
#
# ⚠⚠ 原实现只有一个 `no_local` 计数器，于是把两种**处方相反**的情况混报：
#   · `chunk_basis = api`       ⇒ 本来就只有摘要，**从来不需要**源文本（正常）
#   · `chunk_basis = fulltext`  ⇒ 切块时**有**正文，本地**拿不到**
#     ⇒ 这才是「只能读不能修的孤儿」：能检索、能带引用回答，
#       但**没法重新分块、没法拿原文核对**。
#
# ⚠ 真库实测两者差一个数量级：api 基 3,016 vs fulltext 基 **14,871**
# ⇒ 混报成「尚无本地源 17887」会让那个 14,871 **淹没在正常项里**。
#
# ⚠ 成因已查实：`scripts/papers/backfill_proceedings.py` 走「现场下 PDF →
#   `extract_pdf_text` → 直接切块」，⚠ 从不把正文写成 .txt；
#   对照 `db/arxiv_source.fetch_fulltext` **会**写（所以盘上有 1071 个 .txt）。

def _db_two_kinds_of_no_local(tmp_path, name="nosrc.db"):
    """4 篇无本地源：2 篇 fulltext 基（真问题）+ 2 篇 api 基（正常）。"""
    import json as _j
    from db import connect
    lib = tmp_path / name
    conn = connect(str(lib))
    for i, basis in enumerate(["fulltext", "fulltext", "api", "api"]):
        conn.execute("INSERT INTO papers (id,title,abstract,source,meta_json) "
                     "VALUES (?,?,?,?,?)",
                     ("p%d" % i, "T%d" % i, "A" * 200, "arxiv",
                      _j.dumps({"chunk_basis": basis})))
    conn.commit(); conn.close()
    return lib


def test_无本地源必须分两种病因(tmp_path):
    lib = _db_two_kinds_of_no_local(tmp_path)
    h = doctor._source_health(lib)
    assert h["no_local"] == 4, h
    assert h.get("no_local_with_fulltext") == 2, \
        "fulltext 基的 2 篇是「只能读不能修」，必须单独数出来：%r" % h
    assert h.get("no_local_api_only") == 2, \
        "api 基的 2 篇是正常的，不该混进问题项：%r" % h


def test_渲染必须把两种病因分开(tmp_path):
    """⚠ 端到端：不只看字段，⚠ **呈现层**也要分开，否则数对了也没人看见。"""
    lib = _db_two_kinds_of_no_local(tmp_path)
    # ⚠ 走 `check()` 而不是手搓 report dict —— 手搓缺 `dpr_source` 等键，
    # ⚠ `render()` 会 KeyError（我第一版就这么写的，判据红得莫名其妙）。
    # ⚠⚠ 这里**可以**对全文断言，与模块 docstring 的告诫不冲突：
    # ⚠   那条告诫针对的是「真库的低覆盖率会替 fixture 满足断言」，
    # ⚗   而这里的断言串带 **fixture 专属数字**（「2 篇…」），
    # ⚠   真库只会打「14871 篇…」⇒ 不可能被真库满足。
    # ⚠⚠⚠ `check(str(lib))` 的 `source_health` 用的是 **`active_db`**，
    # ⚗ 实测它解析到**真库**（18,758 篇），**不是**这个 4 篇的 fixture
    # ⚠ ⇒ 走 `check()` 渲染出来的永远是「14871 篇」，本判据会拿真库冒充 fixture。
    # ⚠⚠ 这就是模块 docstring 那条告诫的**原样复现**（我第一版就踩了）。
    # ⇒ 以 `check()` 为底（它带齐所有键），**只替换** `source_health`。
    r = doctor.check(str(lib))
    r["source_health"] = doctor._source_health(lib)
    sec = doctor.render(r)
    assert r["source_health"]["checked"] == 4, \
        "fixture 没被用上（checked=%r）⇒ 下面两条会拿真库冒充" % (
            r["source_health"]["checked"],)
    assert "2 篇切块时用的是正文、本地却拿不到源文本" in sec, \
        "真问题那类必须在输出里说破：\n%s" % sec
    assert "2 篇本来就只有摘要" in sec, \
        "正常那类也要说，否则分不开：\n%s" % sec
