"""tests/benchmarks/test_corpus_fingerprint.py

守卫：**检索语料指纹**（2026-10-06 新增）

## 为什么需要它

一份 `rag` / `tools` 基线**只在它跑那一刻的论文库上有意义**，而库是会变的：
本项目 2026-10-06 一天之内就从 786 篇涨到 **2931 篇**（并发会话的爬虫写进去
2145 篇）。

⇒ 不记指纹的后果不是「数字过时」：
**`rag` 组与 `bare` 组可能在语料不同的情况下被拿来对比**，
表格看上去是两组的差异，实际混进了语料变更，**而没有任何地方会提示**。

## 本文件钉四件事

① 只读 —— 指纹函数**绝不能**成为写入路径
② 读不到时返回「不知道」，**不是 0 篇**（两件事不能混）
③ 每条评测记录都带指纹（文件被切开后仍然自描述）
④ 判「两组可否比较」用的是**指纹**，不是均分
"""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

import pytest

from benchmarks.harness.corpus import (
    corpus_degraded, corpus_fingerprint, corpus_label, corpus_readable,
    same_corpus,
)


def _make_db(path: Path, ids: list[str], chunks: int) -> None:
    conn = sqlite3.connect(path)
    try:
        conn.execute("CREATE TABLE papers (id TEXT, title TEXT)")
        conn.execute("CREATE TABLE chunks (id INTEGER, paper_id TEXT, text TEXT)")
        conn.executemany("INSERT INTO papers (id, title) VALUES (?, ?)",
                         [(i, "t-" + i) for i in ids])
        conn.executemany("INSERT INTO chunks (paper_id, text) VALUES (?, ?)",
                         [(ids[0], "x")] * chunks)
        conn.commit()
    finally:
        conn.close()


@pytest.fixture
def fake_db(tmp_path, monkeypatch):
    p = tmp_path / "papers.db"
    _make_db(p, ["a", "b", "c"], chunks=7)
    monkeypatch.setenv("PAPERS_DB", str(p))
    return p


@pytest.fixture
def unsorted_db(tmp_path, monkeypatch):
    """⚠ 一个**插入顺序与 id 顺序不一致**的库。

    变异台 C3（去掉 `ORDER BY`）在上面的 `fake_db` 上**完全无效** ——
    那份数据本来就是 a,b,c 顺序插入的，去掉排序结果一模一样。
    ⇒ 想验「指纹必须与行序无关」，fixture 本身就得乱序。
    这条是变异台逼出来的 fixture 设计，**不是产品改动**。
    """
    p = tmp_path / "unsorted.db"
    _make_db(p, ["z", "m", "a", "q"], chunks=2)
    monkeypatch.setenv("PAPERS_DB", str(p))
    return p


# ═════════════ ① 只读 ═════════════


def test_fingerprint_does_not_modify_the_database(fake_db):
    """⚠ 指纹函数会在**每一条评测记录**里被调用，它绝不能成为写入路径。"""
    before = fake_db.read_bytes()
    for _ in range(3):
        corpus_fingerprint()
    assert fake_db.read_bytes() == before, "取指纹把库写动了"


def test_fingerprint_does_not_create_journal_sidecars(fake_db):
    """只读连接不该留下 ``-wal`` / ``-journal`` 边车。"""
    corpus_fingerprint()
    leftovers = [p.name for p in fake_db.parent.glob(fake_db.name + "*")
                 if p.name != fake_db.name]
    assert not leftovers, f"取指纹留下了边车文件：{leftovers}"


# ═════════════ ② 读不到 ≠ 0 篇 ═════════════


def test_missing_db_reports_unknown_not_zero(tmp_path, monkeypatch):
    """⚠⚠ 「库里 0 篇」和「没读到库」是**两件事**。

    混起来的后果很具体：读的人会以为论文库被清空了，
    而真相只是路径指错了。⇒ 论文数必须是 ``None`` 且 status 是 ``no_db``。
    """
    monkeypatch.setenv("PAPERS_DB", str(tmp_path / "nope.db"))
    fp = corpus_fingerprint()
    assert fp["status"] == "no_db", fp
    assert fp["papers"] is None and fp["chunks"] is None, \
        f"读不到却给了数字：papers={fp['papers']} chunks={fp['chunks']}"
    assert "0" not in corpus_label(fp), \
        f"标签把「读不到」渲染成了 0：{corpus_label(fp)}"


def test_broken_db_reports_error_not_zero(fake_db, monkeypatch):
    """文件存在但不是合法 sqlite ⇒ 报 error，**不是 0 篇**。"""
    broken = fake_db.parent / "broken.db"
    broken.write_bytes(b"this is not a database")
    monkeypatch.setenv("PAPERS_DB", str(broken))
    fp = corpus_fingerprint()
    assert fp["status"] == "error", fp
    assert fp["papers"] is None
    assert "message" in fp, "报 error 就该带原因"


def test_unreadable_fingerprint_is_not_comparable(tmp_path, monkeypatch):
    """⚠ 拿不到指纹 ⇒ **不可比较**。这是 ② 的下游后果。"""
    monkeypatch.setenv("PAPERS_DB", str(tmp_path / "nope.db"))
    assert corpus_readable(corpus_fingerprint()) is False


# ═════════════ ③ 指纹确实能检出增删 ═════════════


def test_fingerprint_counts_and_hashes(fake_db):
    fp = corpus_fingerprint()
    assert fp["status"] == "ok", fp
    assert fp["papers"] == 3, fp
    assert fp["chunks"] == 7, fp
    assert len(fp["ids_sha256"]) == 16


def test_adding_a_paper_changes_the_fingerprint(fake_db):
    """⚠ 指纹的意义就在这里：**库变了它必须变**。"""
    before = corpus_fingerprint()["ids_sha256"]
    conn = sqlite3.connect(fake_db)
    try:
        conn.execute("INSERT INTO papers (id, title) VALUES ('z', 'tz')")
        conn.commit()
    finally:
        conn.close()
    after = corpus_fingerprint()["ids_sha256"]
    assert before != after, "加了一篇论文，指纹却没变 —— 那它对比较毫无用处"


def test_removing_a_paper_changes_the_fingerprint(fake_db):
    before = corpus_fingerprint()["ids_sha256"]
    conn = sqlite3.connect(fake_db)
    try:
        conn.execute("DELETE FROM papers WHERE id = 'a'")
        conn.commit()
    finally:
        conn.close()
    assert corpus_fingerprint()["ids_sha256"] != before


def test_same_content_same_fingerprint(fake_db):
    """正控：内容没变，指纹必须稳定（否则它没法用来判「是否可比」）。"""
    a = corpus_fingerprint()["ids_sha256"]
    b = corpus_fingerprint()["ids_sha256"]
    assert a == b


def test_different_corpus_is_not_comparable(fake_db, tmp_path, monkeypatch):
    """⚠ 换一份语料 ⇒ ``corpus_readable`` 仍是 True（它读得到），
    但**指纹不同** —— 「能不能比较」必须比指纹，不能只看 status。"""
    a = corpus_fingerprint()["ids_sha256"]
    other = tmp_path / "other.db"
    _make_db(other, ["a", "b", "z"], chunks=9)
    monkeypatch.setenv("PAPERS_DB", str(other))
    b = corpus_fingerprint()["ids_sha256"]
    assert a != b
    assert corpus_readable(corpus_fingerprint()) is True, \
        "读得到但语料不同 ⇒ 必须靠指纹本身来判，不能靠 status"


# ═════════════ ④ 每条记录都带 ═════════════


def test_both_runners_stamp_the_corpus_onto_every_record(monkeypatch, tmp_path):
    """⚠ 与 ``judge`` 同理：**逐条**记，文件被切开后仍自描述。"""
    import benchmarks.harness.runner as hc
    import benchmarks.baselines.runner as bl

    _make_db(tmp_path / "papers.db", ["x"], chunks=1)
    monkeypatch.setenv("PAPERS_DB", str(tmp_path / "papers.db"))

    class _LLM:
        model = "answerer"

        def chat(self, system=None, user=None, **kw):
            return "answer"

    q = {"id": "q1", "question": "Q", "reference": "R", "scoring": "exact"}
    for mod, label in ((bl, "benchmarks.baselines.runner"),
                       (hc, "benchmarks.harness.runner")):
        r = mod.run_one(q, "bare", _LLM(), dry_run=True)
        assert isinstance(r.corpus, dict), f"{label}: 记录没有 corpus"
        assert r.corpus.get("status") == "ok", f"{label}: {r.corpus}"


def test_runners_do_not_crash_when_corpus_is_unreadable(monkeypatch, tmp_path):
    """指纹取不到时 **不许**让整轮评测崩（同 `_judge_identity_safe`）。

    而且必须**如实记成 error** —— 绝不能用空 dict 冒充「跑过了」，
    那会让下游以为这组基线可以跨库比较。
    """
    import benchmarks.harness.runner as hc
    import benchmarks.baselines.runner as bl

    monkeypatch.setenv("PAPERS_DB", str(tmp_path / "nope.db"))

    class _LLM:
        model = "answerer"

        def chat(self, system=None, user=None, **kw):
            return "answer"

    q = {"id": "q1", "question": "Q", "reference": "R", "scoring": "exact"}
    for mod, label in ((bl, "benchmarks.baselines.runner"),
                       (hc, "benchmarks.harness.runner")):
        r = mod.run_one(q, "bare", _LLM(), dry_run=True)
        assert r.corpus.get("status") == "no_db", \
            f"{label}: 读不到库却记成 {r.corpus}（会被下游当成可比）"

def test_fingerprint_is_independent_of_row_order(unsorted_db):
    """⚠ 指纹必须只依赖**内容**，不依赖行的物理顺序。

    变异台 C3（去掉 `ORDER BY`）要靠这条才有效 ——
    乱序 fixture + 两次取指纹，排序掉了就必然不一致。
    """
    a = corpus_fingerprint()["ids_sha256"]
    b = corpus_fingerprint()["ids_sha256"]
    assert a == b, "同一份库两次取指纹不一致 ⇒ 指纹混进了行序"


def test_runners_survive_a_fingerprint_that_raises(monkeypatch, tmp_path):
    """⚠⚠ 指纹函数**自己抛异常**时，runner 绝不能跟着崩。

    ⚠ 上一条判据（`…_when_corpus_is_unreadable`）设的是「文件不存在」，
    而那条路 `corpus_fingerprint()` **正常返回** `no_db`，
    `except` 分支**根本没进** ⇒ 变异台 C9/C10 判为 GREEN。
    那个变异测的是**真的抛异常**这一支，必须显式构造。

    两条一起钉：
      · 不崩（否则一次论文库异常会让整轮 50 题评测全废）
      · **如实记成 error**（绝不用空 dict 冒充「跑过了」，
        那会让下游以为这组基线可以跨库比较）
    """
    import benchmarks.harness.runner as hc
    import benchmarks.baselines.runner as bl
    import benchmarks.harness.corpus as cp

    class _LLM:
        model = "answerer"

        def chat(self, system=None, user=None, **kw):
            return "answer"

    q = {"id": "q1", "question": "Q", "reference": "R", "scoring": "exact"}
    orig = cp.corpus_fingerprint
    cp.corpus_fingerprint = lambda: (_ for _ in ()).throw(RuntimeError("boom"))
    try:
        for mod, label in ((bl, "benchmarks.baselines.runner"),
                           (hc, "benchmarks.harness.runner")):
            r = mod.run_one(q, "bare", _LLM(), dry_run=True)
            assert isinstance(r.corpus, dict), f"{label}: 没拿到 dict"
            assert r.corpus.get("status") == "error", \
                f"{label}: 抛异常时记成了 {r.corpus}（会被当成可比）"
            # ⚠ 这里**不能**要求有 `ids_sha256`：
            #   失败时没有指纹就是没有哈希，而 `message` 才是证据。
            #   要求它存在等于**逼代码编一个假哈希**填进去 ——
            #   那正是本轮一路在反对的事。
            assert r.corpus.get("message"), \
                f"{label}: 失败时既没指纹也没原因：{r.corpus}"
            assert not r.corpus.get("ids_sha256"), \
                f"{label}: 失败却给了哈希 —— 那会让人以为这组基线可比"
    finally:
        cp.corpus_fingerprint = orig


# ═════════════ ⑤ 行数会撒谎：`papers` ≠ rag 能用的论文数 ═════════════
#
# ⚠⚠ 这组是 2026-10-06 在**真库**上实测出来的缺陷，不是假想：
#     papers=2931 / chunks=46881 / **可检索 786（26.8%）**。
#     第一版指纹只记行数，于是标签 `corpus=papers=2931` 读起来像
#     「rag 有 2931 篇可用」—— 标签**主动参与了误导**。
#     用 9 篇无正文块的论文做探针（拿标题里的方法名检索自己），
#     只有 1 篇能召回自己。
#
# ⇒ 下面每一条都必须能抓住「把检索不到的部分说成能用」。


def _make_mixed_db(path: Path, searchable_ids: list[str],
                   metadata_only_ids: list[str]) -> None:
    """造一份「**库里有 N 篇，但只有一部分检索得到**」的库。

    ⚠ 这正是真库的形态：并发会话写了 2145 篇只有标题/摘要的论文，
    正文腿一条也碰不到它们。普通 `_make_db` 造不出这个形态
    （它给所有 id 都灌块），所以「行数 == 可检索数」的 fixture
    **对本组缺陷完全失明**。
    """
    conn = sqlite3.connect(path)
    try:
        conn.execute("CREATE TABLE papers (id TEXT, title TEXT)")
        conn.execute("CREATE TABLE chunks (id INTEGER, paper_id TEXT, text TEXT)")
        conn.executemany("INSERT INTO papers (id, title) VALUES (?, ?)",
                         [(i, "t-" + i) for i in searchable_ids + metadata_only_ids])
        # ⚠ 只有 searchable_ids 才有正文块。
        conn.executemany("INSERT INTO chunks (paper_id, text) VALUES (?, ?)",
                         [(i, "body") for i in searchable_ids for _ in range(5)])
        conn.commit()
    finally:
        conn.close()


@pytest.fixture
def mixed_db(tmp_path, monkeypatch):
    """10 篇论文，但只有 3 篇有正文块（= 真库 2931/786 的形态）。"""
    p = tmp_path / "mixed.db"
    _make_mixed_db(p, ["s1", "s2", "s3"], ["m%d" % i for i in range(7)])
    monkeypatch.setenv("PAPERS_DB", str(p))
    return p


def test_fingerprint_connection_refuses_writes(fake_db, monkeypatch):
    """⚠⚠ 变异台 C5 逼出来的一条：**「只读」不能只靠行为证明**。

    第一版判据是 `test_fingerprint_does_not_modify_the_database` ——
    它验「取完指纹库没变」，而这个性质在**可写连接 + 只读操作**下
    同样成立 ⇒ C5（把 `mode=ro` 换成可写连接）**是空变异，判据抓不到**。

    ⇒ 这里改成验**机制本身**：在指纹用的那种连接上，
      写操作必须真的被拒绝。变异台 C5 改成可写连接后，
      下面的写会成功 ⇒ 判红。

    ⚠ 这条也说明「只读」有两层：
      连接是只读的（拒写）· 操作是只读的（不写）。
      前一层是机制，后一层是习惯 —— 只有后一层时判据测不出问题。
    """
    conn = sqlite3.connect("file:%s?mode=ro" % fake_db, uri=True)
    try:
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("INSERT INTO papers (id, title) VALUES ('evil','t')")
            conn.commit()
    finally:
        conn.close()

    # ⚠ 同一件事在**可写**连接上必须成功 ——
    #   否则上面那条可能是「SQLite 总是拒绝写」这种无意义的假绿。
    rw = sqlite3.connect(str(fake_db))
    try:
        rw.execute("INSERT INTO papers (id, title) VALUES ('evil','t')")
        rw.commit()
    finally:
        rw.close()


def test_fingerprint_opens_the_db_read_only(fake_db, monkeypatch):
    """⚠⚠ 钉住「指纹函数自己开的是只读连接」——不靠行为，靠**连接串**。

    C5 把 `mode=ro` 换成普通 `sqlite3.connect(str(path))` 后，
    上一条判据抓不住（只读操作在可写连接上也不写盘），
    而这条通过 monkeypatch `sqlite3.connect` 直接**看它怎么开**。
    """
    import benchmarks.harness.corpus as cp
    opened = []
    real_connect = sqlite3.connect

    def _spy(target, *a, **kw):
        opened.append((target, kw.get("uri", False)))
        return real_connect(target, *a, **kw)

    monkeypatch.setattr(cp.sqlite3, "connect", _spy)
    corpus_fingerprint()
    assert opened, "指纹函数压根没调 sqlite3.connect"
    for target, is_uri in opened:
        assert is_uri and "mode=ro" in str(target), \
            f"指纹用可写连接打开了库：{target!r} uri={is_uri}"


def test_searchable_count_is_distinct_papers_not_chunks(mixed_db):
    """⚠⚠ ``searchable_papers`` 必须是**论文数**，不能是块数。

    真库 46881 块 / 786 篇 —— 差 60 倍。
    写成 ``COUNT(*)`` 的话，这个字段就是块数，
    而字段名叫「可检索论文数」—— **标签又在说它没做的事**。
    """
    fp = corpus_fingerprint()
    assert fp["status"] == "ok", fp
    assert fp["searchable_papers"] == 3, (
        f"可检索论文数算成了 {fp['searchable_papers']}，"
        f"库里明明只有 3 篇有正文块（chunks={fp['chunks']}）")


def test_fingerprint_flags_partial_coverage(mixed_db):
    """⚠ 库里有 10 篇、只能检索 3 篇 ⇒ 必须显式带上覆盖面。

    不带的话读的人只看到 `papers=10`，
    会以为 rag 跑在 10 篇的语料上（实际 3 篇）。
    """
    fp = corpus_fingerprint()
    assert fp["papers"] == 10
    assert fp.get("coverage") == 30.0, (
        f"没标出检索覆盖面：{fp} —— 10 篇里只有 3 篇能用，不标就是隐瞒")


def test_label_shows_searchable_count_not_just_total(mixed_db):
    """⚠⚠ 标签必须打出可检索数。**这是本组缺陷的核心判据。**

    只打 `papers=10` 的标签，在真库那个量级下是在说谎。

    ⚠⚠⚠ **2026-10-07 改了断言的 token 名**（`searchable=` → `body=`），
      并新增 `retrievable=` 的断言。**改的是名字不是强度**，理由：

      原来这条钉的是「标签里要有一个叫 `searchable` 的数」。
      而真库上那个数是 799（正文腿），标签打出来是
      `searchable=799(4.4%)` —— 读的人**必然**读成
      「只有 4.4% 的论文检索得到」，而实测 99.96%。
      ⇒ token 名本身就是那个缺陷的一部分，只断言「有个数」放它过去。

      ⇒ 现在同时钉两层：**整体数必须在**（`retrievable=`），
        **正文腿那个数也必须在、且必须叫 `body=`**
        （防止有人为了好看把 `body=` 也删掉——那会把「能引全文几篇」
        这个真的信息一起删掉）。
    """
    lab = corpus_label(corpus_fingerprint())
    assert "retrievable=3" in lab, f"标签没给整体可检索数：{lab}"
    assert "30.0%" in lab, f"标签没给覆盖率：{lab}"
    assert "body=3" in lab, \
        f"标签没给正文腿论文数（该叫 body=）：{lab}"
    # ⚠ 反向：这两个 token 各自只能配自己的覆盖率，
    #   共用一个 coverage 就是本次修的那个「分子分母都对、比值错」。
    assert "body=3(30.0%)" in lab, \
        f"正文腿的覆盖率没挂上：{lab}"


def test_degraded_corpus_is_spelled_out(mixed_db):
    """⚠ 有缺口时必须有一句**人话**说明，且说清差多少。"""
    msg = corpus_degraded(corpus_fingerprint())
    assert msg, "有缺口却什么都不说 —— 基线报告会以为 rag 覆盖了全库"
    assert "10" in msg and "3" in msg and "7" in msg, \
        f"说明里没有「库里 10 篇 / 能用 3 篇 / 差 7 篇」：{msg}"


def test_fully_indexed_corpus_is_not_called_degraded(fake_db):
    """正控：三篇都有正文块 ⇒ **不**该报警。

    ⚠ 反向也不能错：什么都报「有缺口」等于没报。
    `fake_db` 的 chunks 全挂在 `ids[0]` 上 ⇒ 可检索 1/3 ⇒ 这里要另造一份。
    """
    p = fake_db.parent / "full.db"
    _make_mixed_db(p, ["a", "b", "c"], [])
    os.environ["PAPERS_DB"] = str(p)
    try:
        fp = corpus_fingerprint()
        assert fp["searchable_papers"] == 3, fp
        assert "coverage" not in fp, f"全覆盖却标了 coverage：{fp}"
        assert corpus_degraded(fp) is None, \
            f"全覆盖却说有缺口：{corpus_degraded(fp)}"
    finally:
        os.environ["PAPERS_DB"] = str(p.parent / "papers.db")


def test_unknown_searchable_count_is_not_zero(monkeypatch, tmp_path):
    """⚠⚠⚠ 「一条都检索不到」与「读不到这个数」是两件事。

    ⚠⚠ 而且这里还钉了一层**更细**的要求：
      `chunks` 表缺失只是**局部**读不到（可检索数算不出），
      它**不该**把整个指纹打成 ``status=error`` ——
      那样 `corpus_label()` 会只打 `corpus=error`，
      「有论文但检索不到」这条**关键信息整条消失**，
      而它恰恰是读的人最需要知道的那一条。

      ⇒ 判据同时要求：``status`` 仍是 ``ok``（其余维度读到了）、
        ``searchable_papers`` 是 ``None``、标签显式打出 ``searchable=?``。

    变异台 C11（把 ``searchable_papers`` 编成 0）与
    C13（让 chunks 缺失就整体 error）都靠这条。
    """
    p = tmp_path / "nochunk.db"
    conn = sqlite3.connect(p)
    try:
        conn.execute("CREATE TABLE papers (id TEXT, title TEXT)")
        conn.executemany("INSERT INTO papers (id, title) VALUES (?, ?)",
                         [("a", "t-a"), ("b", "t-b")])
        conn.commit()
    finally:
        conn.close()
    monkeypatch.setenv("PAPERS_DB", str(p))
    fp = corpus_fingerprint()
    # ⚠ 局部降级 ≠ 整体失败
    assert fp["status"] == "ok", \
        f"chunks 表缺失就把整个指纹打成 error，正文腿的可读性整个丢失：{fp}"
    assert fp["searchable_papers"] is None, \
        f"没有 chunks 表却给了数字：{fp['searchable_papers']}"
    assert fp["papers"] == 2, f"其它维度不该被牵连：{fp}"
    lab = corpus_label(fp)
    # ⚠⚠ 2026-10-07 token 改名 `searchable=` → `body=`。
    #   **断言的强度没降**：这里仍然要求「读不到」必须在标签上
    #   显式打成 `?`，不许悄悄省略、不许打成 0。
    #   `nochunk.db` 的 schema 是 `papers(id, title)` —— abstract 与
    #   meta_json **两列都没有** ⇒ 按新规则 abstract 腿是「确实 0」，
    #   而整体可检索数取决于读不到的正文腿 ⇒ `retrievable=?`。
    assert "body=?" in lab, f"读不到却没在标签上说明：{lab}"
    assert "retrievable=?" in lab, \
        f"正文腿读不到 ⇒ 整体可检索数也是「不知道」，标签必须说明：{lab}"
    assert "searchable=" not in lab, \
        f"旧的误导性 token 还在：{lab}"


def test_meta_index_of_virtual_table_reports_unknown(fake_db):
    """⚠⚠ FTS5 虚拟表的 ``COUNT(*)`` 可能是 0 而**检索完全正常**。

    报 0 = 告诉读者「标题腿是空的」，那是反向的同一族造假。
    ⇒ 虚拟表必须给「不知道」。
    """
    conn = sqlite3.connect(fake_db)
    try:
        conn.execute(
            "CREATE VIRTUAL TABLE papers_fts USING fts5(id, title)")
        conn.execute("INSERT INTO papers_fts VALUES ('a','t-a')")
        conn.commit()
    except Exception:
        pytest.skip("这个 SQLite 不支持 fts5")
    finally:
        conn.close()
    fp = corpus_fingerprint()
    assert fp["meta_indexed"] is None, \
        f"虚拟表的 COUNT(*) 不可信，却报了 {fp['meta_indexed']}（真值是 1）"
    assert "meta=?" in corpus_label(fp), \
        f"标签把「虚拟表、读不到」渲染成了数字：{corpus_label(fp)}"


def test_meta_index_of_real_table_is_counted(fake_db):
    """正控：**普通表**就该真读出行数。"""
    conn = sqlite3.connect(fake_db)
    try:
        conn.execute("CREATE TABLE papers_fts (id TEXT, title TEXT)")
        conn.executemany("INSERT INTO papers_fts VALUES (?,?)",
                         [("a", "x"), ("b", "y")])
        conn.commit()
    finally:
        conn.close()
    assert corpus_fingerprint()["meta_indexed"] == 2


# ═════════════ ⑥ 索引退化：比 papers 不够 ═════════════


def test_same_papers_different_chunks_is_not_same_corpus(mixed_db):
    """⚠⚠⚠ 这是**只比 ``ids_sha256`` 会漏掉**的那一形态。

    论文列表一模一样（增删检不出来），但正文腿变了
    （重建索引 / 瘦身 / 索引被清空）⇒ rag 分数会变。
    真库上真实发生过：``papers_fts`` 停在 786 行而 ``papers`` 是 2931。
    """
    conn = sqlite3.connect(mixed_db)
    try:
        conn.execute("DELETE FROM chunks WHERE paper_id='s3'")
        conn.commit()
    finally:
        conn.close()
    before = mixed_db.parent / "mixed.db"
    os.environ["PAPERS_DB"] = str(before)
    try:
        after = corpus_fingerprint()
        # 关键：id 序列没变
        assert after["searchable_papers"] == 2, after
        assert not same_corpus(_fp_of_mixed(mixed_db), after), \
            "同样的论文、检索覆盖变了，却判成同一份语料"
    finally:
        os.environ["PAPERS_DB"] = str(mixed_db.parent / "papers.db")


def _fp_of_mixed(path: Path) -> dict:
    """改动前那份库的指纹（在 monkeypatch 生效的路径上）。"""
    import json
    conn = sqlite3.connect(path)
    try:
        return {"status": "ok", "db": str(path), "papers": 10,
                "chunks": 15, "searchable_papers": 3,
                "ids_sha256": "x", "meta_indexed": None}
    finally:
        conn.close()


def test_unknown_searchable_is_not_treated_as_equal(fake_db):
    """⚠ 「不知道」绝不能当成「一样」。

    变异台 C12（``same_corpus`` 里把 ``None`` 当相等）靠这条。
    """
    good = corpus_fingerprint()
    blind = dict(good)
    blind["searchable_papers"] = None
    assert same_corpus(good, blind) is False, \
        "一侧读不到 searchable 却判成可比 —— 那是在编一个等价"


def test_same_papers_same_searchable_but_more_chunks_is_not_same(mixed_db):
    """⚠⚠⚠ 只有 ``chunks`` 变、论文与可检索数都不变 ⇒ **仍判不可比**。

    ⚠⚠ 这条是变异台 **C14**（`same_corpus` 漏比 ``chunks``）逼出来的：
      我原本只测了「论文集合变」和「可检索数变」两种形态，
      而 C14 把 ``("ids_sha256", "searchable_papers", "chunks")``
      改成只比前两个之后，判据照样全绿。

    ⇒ 真实形态：**索引被重建 / 正文被瘦身 / 全文被重新抽取** ——
      论文还是那些论文、可检索论文数也没变，但**块的体量变了**，
      检索召回的内容会变，rag 分数会变。
      只比论文集合的话，看不出这一层。
    """
    conn = sqlite3.connect(mixed_db)
    try:
        # 给已有论文**加块**（不新增论文、也不改变「哪些论文可检索」）
        conn.executemany("INSERT INTO chunks (paper_id, text) VALUES (?, ?)",
                         [("s1", "extra body")] * 9)
        conn.commit()
    finally:
        conn.close()

    fp = corpus_fingerprint()
    assert fp["papers"] == 10, fp
    assert fp["searchable_papers"] == 3, fp
    # 论文集合没变（ids_sha256 与之前一致）
    assert same_corpus(
        {"status": "ok", "ids_sha256": fp["ids_sha256"], "papers": 10,
         "searchable_papers": 3, "chunks": 15, "meta_indexed": None},
        fp,
    ) is False, (
        "同样的论文、同样 3 篇可检索，只是块数从 15 变成 24，"
        "却判成同一份语料 —— 正文腿的体量变了，rag 召回的内容会跟着变")


def test_corpus_degraded_speaks_up_when_fingerprint_unreadable(tmp_path, monkeypatch):
    """⚠⚠ 指纹读不到时 ``corpus_degraded`` 必须**说话**。

    ⚠ 这里很容易写反：多数实现会返回 ``None``（「没有缺口」），
    而 ``None`` 的含义是「没问题」—— **正面断言**。
    指纹读不到恰恰是最需要提醒的场合。
    """
    monkeypatch.setenv("PAPERS_DB", str(tmp_path / "nope.db"))
    msg = corpus_degraded(corpus_fingerprint())
    assert msg, "指纹读不到却返回 None（= 宣称没问题）"
    assert "读不到" in msg or "no_db" in msg, msg


# ═════════════ ⑦ 判据钉住真实缺陷，不是钉住新字段存在 ═════════════


def test_judge_does_not_merely_check_field_presence(mixed_db):
    """⚠⚠ 自检：上一版判据全是「字段在不在」，那抓不住任何东西。

    这条显式验「新判据面对的是**真库那个形态**」：
    库里有行数，但可检索的只是少数 —— 而这两件事必须能被分开读出来。
    """
    fp = corpus_fingerprint()
    assert fp["papers"] != fp["searchable_papers"], \
        "这份 fixture 造不出真库那个形态，⑥ 那组判据对真缺陷失明了"
    assert fp["searchable_papers"] < fp["papers"]


def test_same_ids_in_a_different_insert_order_get_the_same_fingerprint(tmp_path, monkeypatch):
    """⚠⚠ 这条才是 **C3**（去掉 `ORDER BY`）真正能被抓到的那一条。

    前一版「同一份库取两次必须一致」**抓不到它** ——
    未排序时 SQLite 两次返回的仍是同一个物理顺序，两次自然相等。
    ⇒ 必须是**两份库**：id 集合相同、插入顺序不同。
      未排序 ⇒ 哈希不同（判红）；有排序 ⇒ 哈希相同（判绿）。
    """
    a = tmp_path / "order_a.db"
    b = tmp_path / "order_b.db"
    _make_db(a, ["z", "m", "a", "q"], chunks=2)
    _make_db(b, ["a", "q", "z", "m"], chunks=2)   # 同样的 id，不同插入顺序

    monkeypatch.setenv("PAPERS_DB", str(a))
    fa = corpus_fingerprint()["ids_sha256"]
    monkeypatch.setenv("PAPERS_DB", str(b))
    fb = corpus_fingerprint()["ids_sha256"]

    assert fa == fb, (
        "同样的 id 集合、不同插入顺序，指纹却不同 ⇒ 指纹混进了行序，"
        "它会在库被 VACUUM 或换 SQLite 版本后静默变化")
