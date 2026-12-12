"""`scripts/papers/rechunk_fulltext.py` 的守卫：默认不写、拒绝无备份、写后自检。

这个工具会**替换用户论文库里的 chunk**，所以测试的重点不是「切得对不对」
（那是 `chunk_by_section` 自己的事），而是**「不该写的时候有没有写」**。
"""
from __future__ import annotations

import importlib.util
import json
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_spec = importlib.util.spec_from_file_location(
    "rechunk_fulltext", ROOT / "scripts" / "papers" / "rechunk_fulltext.py")
rt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rt)


def _造库(tmp_path, 篇数=3, 有全文=True, 块数=1, 全文="Introduction\nBody text here.\n"):
    """造一个小库。每篇 `块数` 个 chunk。"""
    库 = tmp_path / "papers.db"
    conn = sqlite3.connect(str(库))
    conn.execute("CREATE TABLE papers (id INTEGER PRIMARY KEY, meta_json TEXT)")
    conn.execute("CREATE TABLE chunks (id INTEGER PRIMARY KEY, paper_id INTEGER, "
                 "seq INTEGER, text TEXT, section TEXT, tokens INTEGER)")
    conn.execute("CREATE VIRTUAL TABLE chunks_fts USING fts5("
                 "text, chunk_id UNINDEXED, paper_id UNINDEXED, tokenize='unicode61')")
    conn.execute("CREATE TABLE embeddings (chunk_id INTEGER PRIMARY KEY, "
                 "dim INTEGER, vector BLOB, model TEXT)")
    for i in range(1, 篇数 + 1):
        meta = {}
        if 有全文:
            f = tmp_path / ("p%d.txt" % i)
            f.write_text(全文 * 3, encoding="utf-8")
            meta["local_txt"] = str(f)
        conn.execute("INSERT INTO papers (id, meta_json) VALUES (?,?)",
                     (i, json.dumps(meta)))
        for j in range(块数):
            cur = conn.execute(
                "INSERT INTO chunks (paper_id, seq, text, section, tokens) "
                "VALUES (?,?,?,?,?)", (i, j, "摘要卡 %d-%d" % (i, j), "", 3))
            conn.execute("INSERT INTO chunks_fts (text, chunk_id, paper_id) "
                         "VALUES (?,?,?)", ("摘要卡", cur.lastrowid, i))
    conn.commit()
    conn.close()
    return 库


def _三元组(库, paper_id):
    c = sqlite3.connect(str(库))
    r = c.execute("SELECT text, section FROM chunks WHERE paper_id=? "
                  "ORDER BY seq", (paper_id,)).fetchall()
    c.close()
    return r


def _块数(库):
    c = sqlite3.connect(str(库))
    n = c.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    c.close()
    return n


def _跑(argv, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["rechunk_fulltext.py"] + argv)
    return rt.main()


class Test默认什么都不做:
    def test_dryrun不写库(self, tmp_path, monkeypatch, capsys):
        库 = _造库(tmp_path)
        monkeypatch.setenv("PAPERS_DB", str(库))
        前 = 库.read_bytes()
        assert _跑([], monkeypatch) == 0
        out = capsys.readouterr().out
        assert "DRY RUN" in out
        assert any("会追加的论文" in line and "3 篇" in line for line in out.splitlines())
        assert 库.read_bytes() == 前, "dry-run 竟然写了库"
        assert _块数(库) == 3

    def test_apply优先使用显式库路径(self, tmp_path, monkeypatch):
        selected_dir = tmp_path / "selected"
        selected_dir.mkdir()
        selected = _造库(selected_dir, 篇数=1)
        configured_dir = tmp_path / "configured"
        configured_dir.mkdir()
        configured = _造库(configured_dir, 篇数=2)
        monkeypatch.setenv("PAPERS_DB", str(configured))
        configured_before = configured.read_bytes()

        backup = tmp_path / "backup.db"
        assert _跑(["--db", str(selected), "--apply", "--backup", str(backup)], monkeypatch) == 0

        assert _块数(selected) > 1
        assert _块数(backup) == 1
        assert configured.read_bytes() == configured_before

    def test_无效库给出清楚的错误(self, tmp_path, monkeypatch, capsys):
        invalid = tmp_path / "invalid # corpus.db"
        invalid.write_text("not a SQLite database", encoding="utf-8")
        monkeypatch.setenv("PAPERS_DB", str(invalid))
        before = invalid.read_bytes()

        assert _跑([], monkeypatch) == 2

        assert "无法读取论文库" in capsys.readouterr().err
        assert invalid.read_bytes() == before

    def test_apply必须配backup(self, tmp_path, monkeypatch):
        库 = _造库(tmp_path)
        前 = 库.read_bytes()
        assert _跑(["--db", str(库), "--apply"], monkeypatch) == 3
        assert 库.read_bytes() == 前, "被拒绝了却还是写了库"

    def test_备份已存在就拒绝(self, tmp_path, monkeypatch):
        库 = _造库(tmp_path)
        前 = 库.read_bytes()
        bak = tmp_path / "already.db"
        bak.write_text("我不是备份，是个占位文件", encoding="utf-8")
        assert _跑(["--db", str(库), "--apply", "--backup", str(bak)],
                   monkeypatch) == 3
        assert 库.read_bytes() == 前
        assert bak.read_text(encoding="utf-8") == "我不是备份，是个占位文件", \
            "已存在的备份被覆盖了"

    def test_库不存在给2(self, tmp_path, monkeypatch):
        assert _跑(["--db", str(tmp_path / "nope.db")], monkeypatch) == 2


class Test只动单块论文:
    """已经是多块的那些是 PDF/全文索引，section 本来就有意义，重灌只会改坏。

    ⚠ 这组第一版**恒真**：它在 dry-run 下断言「多块论文没被改」，
    而 dry-run 本来就不写库 —— 无论跳不跳过都会过。
    变异实测：把 `HAVING n = 1` 去掉（等于不跳过）后，**8 条全绿**。
    ⇒ 跳过这种行为**只能在真的写入时验**，所以这里走 `--apply`，
      并逐字比对该论文的 (seq, section, text) 三元组。
    """

    def test_apply也不碰多块论文(self, tmp_path, monkeypatch):
        库 = _造库(tmp_path, 篇数=3, 块数=1)
        c = sqlite3.connect(str(库))
        # 注意：FTS 行必须一起插。第一版这里只插了 chunks 没插 chunks_fts，
        # 工具的自检如实报出 2 个孤儿行并返回 rc=1 —— 那不是工具的 bug，
        # 是我的 fixture 自己不一致。**自检抓对了。**
        for seq, txt, sec in ((1, '已有全文块 A', 'Method'),
                              (2, '已有全文块 B', 'Results')):
            cur = c.execute(
                "INSERT INTO chunks (paper_id, seq, text, section, tokens) "
                "VALUES (3, ?, ?, ?, ?)", (seq, txt, sec, 3))
            c.execute("INSERT INTO chunks_fts (text, chunk_id, paper_id) "
                      "VALUES (?,?,?)", (txt, cur.lastrowid, 3))
        c.commit(); c.close()

        原始 = _三元组(库, 3)
        assert len(原始) == 3, "测试前提错了：第 3 篇应当有 3 个块"

        assert _跑(["--db", str(库), "--apply",
                    "--backup", str(tmp_path / "b.db")], monkeypatch) == 0
        assert _三元组(库, 3) == 原始, \
            "多块论文被重灌了：%s" % (_三元组(库, 3),)
        # 单块论文确实被追加了 —— 否则上面那条同样可以恒真。
        # ⚠ 2026-10-02 语义从「替换」改成「追加」，这里的判定随之从
        #   `!= [("摘要卡 1-0", "")]`（整篇被换掉）
        # 变成「**摘要卡还在**（元组 0 必须逐字不变）且后面多了块」。
        # 原来那个判定在追加语义下会**误报** —— 因为摘要卡确实还在。
        新 = _三元组(库, 1)
        assert 新[0] == ("摘要卡 1-0", ""), \
            "摘要卡被顶掉了 —— 这正是中文检索失效的那个事故：%s" % (新[:2],)
        assert len(新) > 1, "单块论文没有被追加任何块"



class Test摘要卡必须活下来:
    """⚠ 这一类是 2026-10-02 那次事故的守门人。

    真实后果：回填把摘要卡换成全文块之后，**中文检索整体失效**。

        查询                  替换版    追加版
        注意力机制            0 条  →   3 条
        图神经网络            0 条  →   3 条
        联邦学习              0 条  →   3 条
        transformer attention 3 条     3 条

    根因：DPR/arXiv 的摘要卡是**中文**（实测 837 块 100% 含非 ASCII），
    arXiv 全文是**英文**。`cjk_segment()` 让中文查询去匹配汉字，
    英文全文里没有那些汉字。**英文查询照样能回 —— 只测英文发现不了。**

    所以下面第一条断言的不是「块数」，是**逐字比对那块中文文本还在**。
    """

    def test_中文摘要卡逐字保留(self, tmp_path, monkeypatch):
        库 = _造库(tmp_path, 篇数=1, 块数=1)
        assert _跑(["--db", str(库), "--apply",
                    "--backup", str(tmp_path / "b.db")], monkeypatch) == 0
        全部 = [t for t, _s in _三元组(库, 1)]   # _三元组 返回 (text, section)
        assert "摘要卡 1-0" in 全部, \
            "中文摘要卡被顶掉了（这会让中文查询全灭）：%s" % 全部

    def test_摘要卡与全文块共存而不是二选一(self, tmp_path, monkeypatch):
        """追加的语义要点：同一篇里两种文本**都在**。"""
        库 = _造库(tmp_path, 篇数=1, 块数=1)
        assert _跑(["--db", str(库), "--apply",
                    "--backup", str(tmp_path / "b.db")], monkeypatch) == 0
        全部 = [t for t, _s in _三元组(库, 1)]   # _三元组 返回 (text, section)
        assert "摘要卡 1-0" in 全部 and len(全部) > 1, \
            "要么摘要卡没了，要么全文块没进来：%s" % 全部

    def test_重复跑一次不会灌两遍(self, tmp_path, monkeypatch):
        """幂等性靠的是「只动恰好 1 块」那道门槛，追加之后自然成立。"""
        库 = _造库(tmp_path, 篇数=1, 块数=1)
        一次 = _块数(库)
        assert _跑(["--db", str(库), "--apply",
                    "--backup", str(tmp_path / "b1.db")], monkeypatch) == 0
        灌完 = _块数(库)
        assert 灌完 > 一次
        # 第二轮：每篇已不止 1 块 ⇒ 全部跳过
        assert _跑(["--db", str(库), "--apply",
                    "--backup", str(tmp_path / "b2.db")], monkeypatch) == 0
        assert _块数(库) == 灌完, "第二轮又灌了一遍 —— 不幂等"


class Test写后自检:
    def test_apply后FTS与chunks一致(self, tmp_path, monkeypatch):
        库 = _造库(tmp_path, 篇数=2)
        assert _跑(["--db", str(库), "--apply",
                    "--backup", str(tmp_path / "b.db")], monkeypatch) == 0
        c = sqlite3.connect(str(库))
        块 = c.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        fts = c.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0]
        孤儿 = c.execute(
            "SELECT COUNT(*) FROM chunks c LEFT JOIN chunks_fts f "
            "ON f.chunk_id=c.id WHERE f.chunk_id IS NULL").fetchone()[0]
        c.close()
        assert 块 == fts, "chunks/FTS 数量不一致"
        assert 孤儿 == 0, "有块没有对应的 FTS 行"
        # 追加语义：2 张摘要卡保留 + 每篇 N 块全文。
        # 初版断言是「块数 > 2」—— 那在替换语义下是「比原来多」，
        # 追加语义下 4 块也是 >2，所以它照样能过。
        # 真正要钉的是「**旧块一个都没少**」：备份里是 2，
        # 写完必须是 2 + 新增。少一块就是又删了摘要卡。
        assert 块 > 2, "追加后块数没有增加"
        备份块 = _块数(tmp_path / "b.db")
        assert 块 >= 备份块, \
            "写完的块数(%d)少于写入前(%d) —— 有块被删了" % (块, 备份块)

    def test_apply后备份里是写入前的块数(self, tmp_path, monkeypatch):
        库 = _造库(tmp_path, 篇数=2)
        assert _跑(["--db", str(库), "--apply",
                    "--backup", str(tmp_path / "b.db")], monkeypatch) == 0
        assert _块数(tmp_path / "b.db") == 2, "备份里不是写入前的状态"


class Test向量不会被级联删除:
    """⚠ 2026-10-02 整类重写。

    初版叫 `Test向量级联代价会被报出来`，断言输出里有「连带删掉」——
    那时工具是**替换**语义，`embeddings.chunk_id REFERENCES chunks(id)
    ON DELETE CASCADE` 真的会连带删向量，报告必须提前告知。

    改成**追加**之后这个前提整个不成立：追加不删块 ⇒ 不级联删向量。
    真实存在的代价换了一个形状：旧向量仍指向旧摘要卡，
    **覆盖不到新灌的全文块**。所以断言也跟着换成那个形状 ——
    不是把测试删掉，也不是让它继续守一个已经不存在的风险。
    """

    def test_有向量时如实说明它覆盖不到新块(self, tmp_path, monkeypatch, capsys):
        库 = _造库(tmp_path, 篇数=2)
        c = sqlite3.connect(str(库))
        c.execute("INSERT INTO embeddings (chunk_id, dim, vector, model) "
                  "VALUES ((SELECT id FROM chunks LIMIT 1), 8, X'00', 'm')")
        c.commit(); c.close()
        _跑(["--db", str(库)], monkeypatch)
        出 = capsys.readouterr().out
        assert "覆盖不到" in 出, \
            "有向量却没说清它覆盖不到新块，等于隐瞒：\n%s" % 出

    def test_不再谎称会级联删向量(self, tmp_path, monkeypatch, capsys):
        """反向钉：追加不删块，说「会连带删掉」是**谎报**。"""
        库 = _造库(tmp_path, 篇数=2)
        c = sqlite3.connect(str(库))
        c.execute("INSERT INTO embeddings (chunk_id, dim, vector, model) "
                  "VALUES ((SELECT id FROM chunks LIMIT 1), 8, X'00', 'm')")
        c.commit(); c.close()
        _跑(["--db", str(库)], monkeypatch)
        出 = capsys.readouterr().out
        assert "连带删掉" not in 出, \
            "追加不删块，却还在说会级联删向量：\n%s" % 出
