"""scripts/papers/doctor_papers.py 的体检逻辑。

锁住两个真实踩过的坑：

1. **不能按 `docs/papers/` 里的文件数判活**。实测顶层只有 4 项
   （年份目录 + meta），看着像「源数据被清空」，但
   `iter_unique_papers()` 实际能读出 834 篇。按文件数判活会得出
   「数据不可再生」的错误结论。
2. **备份必须自检**。损坏的备份比没有备份更危险 —— 它让你以为
   数据有第二份，于是放心地把原库删掉。
"""
import json
import os
import sqlite3
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import importlib.util  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "doctor_papers", _ROOT / "scripts" / "papers" / "doctor_papers.py")
doctor = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(doctor)


# ────────── 库统计 ──────────

def test_db_stats_on_real_library():
    """真实库必须读得出规模（守卫：别把库改坏了）。

    ⚠ 2026-10-05 下限从 800 降到 700，**不是**为了让判据转绿 ——
    是 `scripts/papers/dedupe_versions.py` 经用户确认删掉了 48 篇**同论文旧版本**
    （`2607.18597v1/v2/v3` 各存一份、检索时同一篇出现三遍），
    834 → 786 是**期望状态**。剩下的 700 仍比实际值高 86 篇，
    留的是「灾难性丢失」那部分余量（这条的意图从来不是钉具体值）。
    """
    # 2026-10-12：真实规模守卫显式选择快照，不把其它测试留下的空库当用户库。
    selected = os.environ.get('ASSISTANT_TEST_REAL_PAPERS_DB')
    if not selected:
        pytest.skip('未指定 ASSISTANT_TEST_REAL_PAPERS_DB，真实规模未验证')
    db = Path(selected)
    s = doctor._db_stats(db)
    assert s["exists"] and s["ok"]
    assert s["papers"] >= 700, "论文数异常下降：%d" % s["papers"]
    assert s["chunks"] >= 800
    assert s["size_mb"] > 1


def test_db_stats_missing_file_is_not_an_exception():
    """库不存在要返回 ok=False，**不能抛异常** ——
    「没数据」是最常见情况，体检工具自己崩了就毫无意义。"""
    s = doctor._db_stats(Path("/nonexistent/papers.db"))
    assert s["exists"] is False
    assert s["ok"] is False
    assert s["error"]


def test_db_stats_detects_empty_embedding_table(tmp_path):
    """embedding 为空要报出来 —— 向量那条腿是空的，混合检索名不副实。

    ## ⚠ 2026-10-07：这条从「真库」搬到临时夹具

    它原来直接读 `memory_store/papers.db` 并断言 `embeddings == 0` ——
    而**向量回填一开跑，真库就有了向量**（实测当时 28944 条），
    于是判据当场判红，而**红的是它的前提，不是被测行为**。

    ⇒ 这与 `tests/indexer/test_search_to_context.py` 里
      `test_no_embeddings_so_retrieve_does_not_call_embed` 是**同一个病**，
      那边已经改成临时夹具了，这边漏了。

    ⚠ 但只把断言改成 `n > 0` 是错的：那样「向量腿空着时体检要报出来」
      这条行为就彻底没人守了。⇒ 让它**自给自足**。

    夹具刻意**建出空的 `embeddings` 表**而不是「没有这张表」：
    前者才是「腿建了但没跑」的忠实形态。
    ⚠ 顺带记录一处**已知的语义合并**（本次未改）：
    `doctor._db_stats:88-89` 在**表不存在**时也返回 `embeddings = 0` ——
    那是「读不到」被渲染成「0」。本次只让判据不再依赖真库，
    那个合并另开一笔。
    """
    库 = tmp_path / "papers.db"
    conn = sqlite3.connect(str(库))
    conn.execute("CREATE TABLE papers (id INTEGER PRIMARY KEY, source TEXT)")
    # ⚠ `seq` 要有 —— 真库的 chunks 表有这一列，夹具必须贴真 schema
    conn.execute("CREATE TABLE chunks (id INTEGER PRIMARY KEY, paper_id INTEGER, "
                 "seq INTEGER, text TEXT, section TEXT, tokens INTEGER)")
    conn.execute("CREATE TABLE embeddings (chunk_id INTEGER, model TEXT, vec BLOB)")
    conn.execute("INSERT INTO papers (id, source) VALUES (1, 'arxiv')")
    conn.execute("INSERT INTO chunks (paper_id, text, section, tokens) "
                 "VALUES (1, 'body text', '1 Intro', 12)")
    conn.commit()
    conn.close()

    s = doctor._db_stats(库)
    assert s["ok"] is True
    assert s["embeddings"] == 0, \
        "夹具前提不成立：临时库本该 0 条向量，实际 %r" % (s.get("embeddings"),)
    assert s["chunks"] > 0, "夹具前提不成立：没有块就谈不上「只靠 FTS」"

    out = doctor.render(doctor.check(str(库)))
    assert "embedding" in out, "向量腿是空的却没报出来：\n%s" % out[-600:]


def test_db_stats_reports_corrupt_db_without_raising(tmp_path):
    """库损坏时也只标记，不崩。"""
    bad = tmp_path / "papers.db"
    bad.write_bytes(b"not a sqlite file at all")
    s = doctor._db_stats(bad)
    assert s["exists"] is True
    assert s["ok"] is False
    assert s["error"]


# ────────── 源数据判活：核心坑 ──────────

def test_source_alive_uses_readable_count_not_file_count():
    """判「能否重新生成」必须看**实际能读出多少篇**，不是目录文件数。

    实测：DPR 的 docs/papers/ 顶层只有 4 项（2025/ 2026/ meta/ 一个 md），
    但 iter_unique_papers() 能读出 834 篇。按文件数判活会误报「不可再生」。
    """
    info = doctor._dpr_source_alive()
    if not info.get("papers_dir"):
        pytest.skip("本机没有 DPR 源仓库")
    assert info["readable_papers"] > 0, \
        "读不出论文 -> ingest 真的导不了，regenerable 判 False 才对"
    # 顶层文件数可以很少，但它不是判活依据
    assert "top_level_files" in info


def test_regenerable_follows_readable_count():
    r = doctor.check(str(_ROOT / "memory_store" / "papers.db"))
    d = r["dpr_source"]
    expected = d.get("readable_papers", 0) > 0
    assert r["regenerable"] is expected, \
        "regenerable 必须由可读篇数决定（顶层文件数 %d，可读 %d）" % (
            d.get("top_level_files", 0), d.get("readable_papers", 0))


# ────────── 备份必须自检 ──────────

@pytest.fixture()
def backup_library(tmp_path):
    # 2026-10-12：自检行为用独立真实 SQLite，与用户规模守卫分开。
    from db.indexer.paper_schema import init_db
    db = tmp_path / 'papers.db'
    with sqlite3.connect(db) as conn:
        init_db(conn)
        conn.execute("INSERT INTO papers(id,title) VALUES ('fixture', 'Backup fixture')")
        conn.execute("INSERT INTO chunks(paper_id,seq,text) VALUES ('fixture', 0, 'original content')")
    return db


def test_backup_writes_and_self_checks(tmp_path, backup_library):
    db = backup_library
    r = doctor.check(str(db))
    msg = doctor.backup(r, str(tmp_path / "bak"))
    assert "integrity ok" in msg, "备份没有自检通过：%s" % msg
    # 备份文件必须真的能打开
    made = list((tmp_path / "bak").glob("papers.db.*"))
    assert made, "备份文件不存在"
    conn = sqlite3.connect(str(made[0]))
    assert conn.execute("SELECT count(*) FROM papers").fetchone()[0] == 1
    assert conn.execute("SELECT text FROM chunks").fetchone()[0] == "original content"
    conn.close()


def test_backup_reports_permission_error_in_plain_language(tmp_path, backup_library):
    """写不进去时要说人话 + 给替代命令，不能抛裸 PermissionError。"""
    db = backup_library
    r = doctor.check(str(db))
    # 用一个必然不可写的路径
    msg = doctor.backup(r, "/System/definitely-not-writable-xyz")
    assert isinstance(msg, str) and msg
    assert not msg.startswith("备份未执行") or "写" in msg
    # 关键是：不能把异常抛给调用方
    assert "Traceback" not in msg


def test_backup_skips_when_dev_db_missing(tmp_path):
    r = {"dev": {"path": "/nonexistent/x.db", "exists": False, "ok": False}}
    assert "未执行" in doctor.backup(r, str(tmp_path))


# ────────── 输出与退出码 ──────────

def test_render_mentions_all_key_facts():
    out = doctor.render(doctor.check(str(_ROOT / "memory_store" / "papers.db")))
    for token in ("当前生效的库", "开发库", "DPR 源", "git 跟踪", "可重新生成"):
        assert token in out, "体检输出缺 %r" % token


def test_check_returns_serialisable_dict():
    r = doctor.check(str(_ROOT / "memory_store" / "papers.db"))
    json.dumps(r, ensure_ascii=False)      # 不抛异常即可
    assert r["verdict"] in ("ok", "missing")
    assert r["exit_code"] in (0, 1)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v", "--no-header"]))


# ────────── 全文在磁盘上 vs 索引里有没有它 ──────────

def _造库(tmp_path, 全文列表):
    """造一个库：给定每篇是否有全文，以及 chunk 的正文长度。

    ⚠⚠ **文件里必须是「像正文」的文本，不能是 `"x" * 10000`。**
    `_fulltext_verbatim` 会折叠所有空白再取窗口，
    `"x"*10000` 归一化后塌成**一个字符** ⇒ 每个取样点都因
    「窗口不足 60 字」被跳过 ⇒ `samples_total == 0` ⇒ 判据空转。
    这个坑本轮踩过一次（`samples_total > 0` 那条断言抓到的）。
    """
    库 = tmp_path / "papers.db"
    conn = sqlite3.connect(str(库))
    conn.execute("CREATE TABLE papers (id INTEGER PRIMARY KEY, meta_json TEXT)")
    # ⚠ `seq` 要有 —— 真库的 chunks 表有这一列，夹具必须贴真 schema
    conn.execute("CREATE TABLE chunks (id INTEGER PRIMARY KEY, paper_id INTEGER, "
                 "seq INTEGER, text TEXT, section TEXT, tokens INTEGER)")
    for i, (有全文, 块长列表) in enumerate(全文列表, 1):
        meta = {}
        if 有全文:
            f = tmp_path / ("p%d.txt" % i)
            f.write_text("".join("原文第%d段第%d句 padding " % (i, j)
                                 for j in range(1, 300)), encoding="utf-8")
            meta["local_txt"] = str(f)
        conn.execute("INSERT INTO papers (id, meta_json) VALUES (?, ?)",
                     (i, json.dumps(meta)))
        for j, 长 in enumerate(块长列表):
            conn.execute(
                "INSERT INTO chunks (paper_id, seq, text, section, tokens) "
                "VALUES (?, ?, ?, '', ?)", (i, j, "y" * 长, 长))
    conn.commit()
    conn.close()
    return 库


def _造库_全文进索引(tmp_path, 篇数=2):
    """造一个库：**全文逐字进了 chunks**。

    与 `_造库` 的区别就在这一点 ——
    `_造库` 造的是「文件在盘上、chunks 里是另一段文字」，
    也就是 2026-10-02 那批库的样子；这个造的是现在的样子。

    ⚠ 全文要够长（≥5k 字符），否则 `_fulltext_verbatim` 的
      取样点会因为「窗口不足 60 字」被全部跳过，
      `samples_total` 就是 0 ⇒ 判据空转（本轮踩过这个坑）。
    """
    库 = tmp_path / "papers.db"
    conn = sqlite3.connect(str(库))
    conn.execute("CREATE TABLE papers (id INTEGER PRIMARY KEY, meta_json TEXT)")
    # ⚠ `seq` 要有 —— 真库的 chunks 表有这一列，夹具必须贴真 schema
    conn.execute("CREATE TABLE chunks (id INTEGER PRIMARY KEY, paper_id INTEGER, "
                 "seq INTEGER, text TEXT, section TEXT, tokens INTEGER)")
    for i in range(1, 篇数 + 1):
        # 有区分度的正文，避免「归一化后仍然相同」这种假命中
        正文 = "".join("第%d段第%d句 abcdefghij %d " % (i, j, j)
                       for j in range(1, 400))
        f = tmp_path / ("full%d.txt" % i)
        f.write_text(正文, encoding="utf-8")
        conn.execute("INSERT INTO papers (id, meta_json) VALUES (?, ?)",
                     (i, json.dumps({"local_txt": str(f)})))
        # 切成 5 段连续块：拼起来能还原全文（真实切分也是这样覆盖的）
        每 = max(1, len(正文) // 5)
        for k in range(5):
            段 = 正文[k * 每:(k + 1) * 每]
            conn.execute(
                "INSERT INTO chunks (paper_id, seq, text, section, tokens) "
                "VALUES (?, ?, ?, ?, ?)", (i, k, 段, "S%d" % k, len(段)))
    conn.commit()
    conn.close()
    return 库


class Test全文有没有进索引:
    """⚠⚠⚠ 2026-10-07 **整组重写**：原函数报的那个比值是**按构造 >100%** 的。

    ## 原来报的是什么

        used_ratio = SUM(LENGTH(chunks.text)) / Σ 有 local_txt 的文件大小

    真机实测 **102.9%**，而报告里印的是
    「**只有 102.9% 的已落地全文进了索引**」——
    覆盖率超过 100% 的句子在数学上不成立。

    根因是**分子分母不是同一个集合**：

    | | 覆盖的论文 |
    |---|---|
    | 分子（全库 chunk 字节） | 有 chunk 的 **799** 篇 |
    | 分母（`local_txt` 文件字节） | 在盘的 **786** 篇 |

    且滑窗分块的块间 overlap 让合计字节必然大于文件字节
    （同口径对齐后实测仍 **101.1%**）。
    `avg_chunks_per_paper` 犯的是同一个错（47867 ÷ 786）。

    ## 它当初为什么看着是对的

    这个函数 2026-10-02 加，**当时那批库确实每篇只有 1 个 chunk**
    （摘要级知识卡），结论成立。后来全文切进了索引
    （现在 799 篇 / 47867 块 ≈ 每篇 60 块），而**结论被写死在渲染层**。

    实测真值（抽 80 篇 / 400 个取样点）：**逐字命中 398/400 = 99.5%**。

    ## 现在量的是什么

    对同时有全文文件与 chunks 的论文，在文件 5 个位置取窗口，
    去**该论文自己的** chunks 里逐字找。
    ⚠ 代价不再是「只 stat」：体检从 0.8 秒起（40 篇抽检）。
      报告里**必须给出样本量**，不假装是全量。
    """

    def test_抽检能分辨全文到底进没进索引(self, tmp_path):
        """⚠ 正控：文件内容逐字进了 chunks ⇒ 命中率必须是 100%。

        这条要是恒 0，抽检就等于一个不会报警的哑巴。
        """
        库 = _造库_全文进索引(tmp_path, 篇数=2)
        r = doctor._fulltext_verbatim(库)
        assert r["papers_both"] == 2, r
        assert r["samples_total"] > 0, "一个取样点都没产生，判据等于没跑"
        assert r["samples_hit"] == r["samples_total"], r
        assert not r["misses"], r

    def test_抽检能发现摘要级知识卡(self, tmp_path):
        """⚠⚠ **负控，也是这条指标存在的全部理由**。

        `_造库` 造的正是 2026-10-02 那种情况：文件在盘上，
        但 chunks 里是**另一段文字**（`y`），全文一个字节都没进去。
        ⇒ 命中率必须是 0，而**不是**某个介于 0 和 1 的数。
        """
        库 = _造库(tmp_path, [(True, [2000]), (True, [2000])])
        r = doctor._fulltext_verbatim(库)
        assert r["papers_with_text"] == 2 and r["papers_both"] == 2, r
        assert r["samples_hit"] == 0, \
            f"chunks 里根本没有原文，却报命中 {r['samples_hit']}/{r['samples_total']}"
        assert r["samples_total"] > 0, "取样点为 0 ⇒ 这条判据是空转"

    def test_命中率在数学上不可能超过100(self, tmp_path):
        """⚠⚠ 钉住「**不可能出现 102.9% 的覆盖率**」。

        旧实现实测就是 102.9%。本条用两份数据同时进库来复现那个条件：
        分子侧有**没有全文文件**的论文的 chunk，分母侧没有它们
        —— 旧公式必然算出 >100%。
        """
        库 = _造库(tmp_path, [
            (True, [100_000]),    # 有全文，chunk 是别的文字
            (False, [100_000]),   # ⚠ 没有全文文件，但也有 chunk
        ])
        r = doctor._fulltext_verbatim(库)
        if r["samples_total"]:
            assert r["samples_hit"] <= r["samples_total"], r

    def test_没有全文文件时不炸也不渲染(self, tmp_path):
        """负控：除零必须安静。"""
        库 = _造库(tmp_path, [(False, [2000])])
        r = doctor._fulltext_verbatim(库)
        assert r["disk_bytes"] == 0 and r["papers_with_text"] == 0
        assert r["samples_total"] == 0

    def test_库不存在不抛异常(self):
        r = doctor._fulltext_verbatim(Path("/nonexistent/papers.db"))
        assert r["papers_with_text"] == 0 and r["disk_bytes"] == 0

    def _报告(self, tmp_path, **覆盖):
        库 = 覆盖.pop("库")
        report = {
            "active": {"ok": True, "exists": True, "path": str(库), "papers": 2,
                       "chunks": 2, "size_mb": 0.1, "sources": {}, "embeddings": 0,
                       "error": ""},
            "dev": {"ok": True, "exists": True, "path": str(库), "papers": 2,
                    "chunks": 2, "size_mb": 0.1, "sources": {}, "embeddings": 0,
                    "error": ""},
            "dpr_source": {"root": "?", "readable_papers": 1},
            "source_health": {"checked": 2, "local_ok": 2, "local_missing": 0,
                              "no_local": 0, "stale_pdf_path": 0, "errors": []},
            "fulltext_verbatim": doctor._fulltext_verbatim(库),
            "orphan_source": {"total_txt": 0, "orphans": 0, "dir": "?"},
            "in_git": False, "git_ignored": True, "in_dist": [],
            "regenerable": True, "verdict": "ok", "exit_code": 0,
        }
        report.update(覆盖)
        return doctor.render(report)

    def test_报告不得再出现那句已被证伪的话(self, tmp_path):
        """⚠⚠⚠ **本组存在的理由**：钉住「不能悄悄改回去」。

        旧渲染层无条件印「⚠ 全文在磁盘上，但索引里没有它」和
        「这是摘要级知识卡，不是全文」。
        那是 2026-10-02 的库状况，被**写死**了下来，
        真机实测已经反了（逐字命中 99.5%）。

        ⇒ 判据直接扫**渲染结果**里不许出现的字串，
          不去读源码找那个字符串还在不在
          （源码里留着当历史注释是合理的）。
        """
        库 = _造库_全文进索引(tmp_path, 篇数=2)
        文本 = self._报告(tmp_path, 库=库)
        for 禁 in ("索引里没有它", "摘要级知识卡", "已落地全文进了索引"):
            assert 禁 not in 文本, \
                f"报告里又出现了已被证伪的结论 {禁!r}"

    def test_报告必须给出样本量与取样点口径(self, tmp_path):
        """⚠ 抽检是**抽样**，不写样本量就等于假装是全量。"""
        库 = _造库(tmp_path, [(True, [2000])])
        文本 = self._报告(tmp_path, 库=库)
        assert "逐字命中" in 文本, "抽检结果没被渲染"
        assert "抽检" in 文本 and "取样点" in 文本, 文本
        assert "逐字" in 文本, \
            "必须说明这是逐字命中 —— 比检索（FTS5+embedding 会分词）更严，" \
            "否则读的人会把低命中率当成检索不到"

    def test_有全文却一篇chunks都没有时必须告警(self, tmp_path):
        """⚠⚠ 这才是真问题，且旧实现报不出来。

        旧公式这时算出 `used_ratio=0`，渲染成「只有 0.0% 进了索引」——
        数字没错，但没有一句说「这些全文一篇都检索不到」。
        """
        库 = _造库(tmp_path, [(True, [])])       # 有全文，零 chunk
        r = doctor._fulltext_verbatim(库)
        assert r["papers_with_text"] == 1 and r["papers_both"] == 0, r
        文本 = self._报告(tmp_path, 库=库)
        assert "一篇都没有 chunks" in 文本, \
            "零 chunk 的极端情况没有告警：\n" + 文本
        assert "rechunk_fulltext.py" in 文本, \
            "告警必须给出可执行的下一步，而不是只报问题"
