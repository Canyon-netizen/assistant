#!/usr/bin/env python3
"""scripts/papers/dryrun_fulltext_chunk.py 的测试。

这个脚本是**只读**分析工具，唯一不能出错的地方就是「它绝不写库」——
一个标称 dry-run 的脚本偷偷改了用户真实论文库，比没有这个脚本糟糕得多。
所以这里的重点不是「算得对不对」，而是**「它没碰库」**。
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "papers" / "dryrun_fulltext_chunk.py"


@pytest.fixture
def 小库(tmp_path):
    """造一个带 2 篇论文 + 落地全文的小库。"""
    from db import connect
    from db.dpr_source import _safe_local_name

    papers_dir = tmp_path / "papers"
    papers_dir.mkdir(parents=True, exist_ok=True)

    conn = connect(str(tmp_path / "p.db"))
    rows = []
    for aid, title in (("2301.00001v1", "First Paper"), ("2301.00002v1", "Second Paper")):
        txt = (
            "%s\n\nAbstract\nShort abstract here.\n\n"
            "1 Introduction\n%s\n\n"
            "2 Method\n%s\n\n"
            "3 Conclusion\n%s\n"
        ) % (title, "Intro body. " * 200, "Method body. " * 200, "Done. " * 200)
        local = papers_dir / (_safe_local_name(aid) + ".txt")
        local.write_text(txt, encoding="utf-8")
        meta = json.dumps({"local_txt": str(local), "dpr_txt": str(local)})
        conn.execute(
            "INSERT INTO papers (id, title, abstract, url, pdf_path, source, meta_json)"
            " VALUES (?,?,?,?,?,?,?)",
            (aid, title, "Short abstract here.", "https://arxiv.org/abs/" + aid,
             "", "arxiv", meta))
        rows.append(aid)
    conn.commit()
    conn.close()
    return tmp_path / "p.db"


def _md5(p: Path) -> str:
    return hashlib.md5(p.read_bytes()).hexdigest()


class TestScriptExists:
    def test_脚本存在(self):
        assert SCRIPT.is_file(), "scripts/papers/dryrun_fulltext_chunk.py 不存在"

    def test_能当模块导入(self):
        """import 而不执行 —— 确认没有把逻辑写在 import 期。"""
        out = subprocess.run(
            [sys.executable, "-c",
             "import sys; sys.path.insert(0, %r);"
             "import importlib.util as u;"
             "s=u.spec_from_file_location('d', %r); m=u.module_from_spec(s);"
             "s.loader.exec_module(m); print('ok')"
             % (str(ROOT / "scripts"), str(SCRIPT))],
            capture_output=True, text=True, timeout=60, cwd=str(ROOT))
        assert out.returncode == 0, out.stderr
        assert "ok" in out.stdout


class TestReadOnly:
    """核心守卫：这个脚本碰用户的库时必须是只读的。"""

    def test_只读打开拒绝写入(self, 小库):
        """mode=ro 在驱动层就拒写，不靠「脚本记得别写」。"""
        uri = "file:%s?mode=ro" % 小库.resolve().as_uri().replace("file://", "")
        conn = sqlite3.connect(uri, uri=True)
        try:
            with pytest.raises(sqlite3.OperationalError):
                conn.execute("UPDATE papers SET title='x'")
        finally:
            conn.close()

    def test_跑完库逐位不变(self, 小库):
        """端到端：真跑一次，比对前后 md5。"""
        before = _md5(小库)
        out = subprocess.run(
            [sys.executable, str(SCRIPT), "--db", str(小库), "--json"],
            capture_output=True, text=True, timeout=180, cwd=str(ROOT))
        assert out.returncode == 0, out.stderr
        assert _md5(小库) == before, "这个脚本改了论文库 —— 它是 dry-run，不许写"

    def test_只读打开被误删时干净失败(self, tmp_path):
        """库不存在时给可读错误，不要抛栈。"""
        out = subprocess.run(
            [sys.executable, str(SCRIPT), "--db", str(tmp_path / "nope.db")],
            capture_output=True, text=True, timeout=60, cwd=str(ROOT))
        assert out.returncode == 2
        assert "找不到论文库" in out.stderr


class TestStats:
    def test_按篇报出切块数(self, 小库):
        out = subprocess.run(
            [sys.executable, str(SCRIPT), "--db", str(小库), "--json"],
            capture_output=True, text=True, timeout=180, cwd=str(ROOT))
        assert out.returncode == 0, out.stderr
        data = json.loads(out.stdout[out.stdout.index("{"):])
        assert len(data["items"]) == 2
        # 每篇有 Abstract/1 Introduction/2 Method/3 Conclusion 四节，应切出多块
        for it in data["items"]:
            assert it["chunks"] >= 3, "小节没有被切开：%s" % it
            assert it["sectioned"] > 0, "section 一个都没认出来：%s" % it

    def test_两个切分器结果不同(self, 小库):
        """同一批全文，chunk_by_section 必须比 chunk_text 切得更碎。

        这条钉的是「两个切分器真的不同」——万一哪天 chunk_by_section
        悄悄退化成 chunk_text，预演报告的对比就失去意义了。
        """
        def run(chunker):
            out = subprocess.run(
                [sys.executable, str(SCRIPT), "--db", str(小库),
                 "--chunker", chunker, "--json"],
                capture_output=True, text=True, timeout=180, cwd=str(ROOT))
            assert out.returncode == 0, out.stderr
            data = json.loads(out.stdout[out.stdout.index("{"):])
            return sum(i["chunks"] for i in data["items"]), \
                sum(i["sectioned"] for i in data["items"])

        n_sec, s_sec = run("section")
        n_txt, s_txt = run("text")
        assert n_sec > n_txt, "section 版没有切得更碎（%d vs %d）" % (n_sec, n_txt)
        assert s_sec > s_txt, "section 版没认出来（%d vs %d）" % (s_sec, s_txt)


class TestHumanReport:
    def test_报告里有回填决策需要的四个数(self, 小库):
        out = subprocess.run(
            [sys.executable, str(SCRIPT), "--db", str(小库)],
            capture_output=True, text=True, timeout=180, cwd=str(ROOT))
        assert out.returncode == 0, out.stderr
        for needle in ("预计切出块数", "section 非空", "库体积外推", "只读"):
            assert needle in out.stdout, "报告缺 %r" % needle


class TestFromChunksMode:
    """`--from-chunks`：量的是「把现有知识卡重切一遍」。

    这和默认模式问的是**两件事**：默认量磁盘上的全文（全文回填的代价），
    这个量 chunks 表里现在那段知识卡（换切分器的代价）。实测 837 篇：
    837 块 → 3514 块，section 覆盖率 0% → 100%。
    """

    @pytest.fixture
    def 卡库(self, tmp_path):
        """一篇带小节标题的知识卡（就是真实库里那种结构）。"""
        from db import connect
        card = ("Agentic-DPO: 智能体策略优化\nTLDR\n一句话总结。\n\n"
                "方法\n我们把专家轨迹转成状态条件偏好对。\n\n"
                "结果\n在三个基准上超过基线。\n\n"
                "结论\n智能体 DPO 有效。\n")
        p = tmp_path / "card.db"
        conn = connect(str(p))
        conn.execute("INSERT INTO papers (id,title,abstract,url,pdf_path,source)"
                     " VALUES (?,?,?,?,?,?)",
                     ("2607.09999v1", "Agentic-DPO", "摘要", "u", "", "arxiv"))
        conn.execute("INSERT INTO chunks (paper_id,seq,text,section,tokens)"
                     " VALUES (?,?,?,?,?)", ("2607.09999v1", 0, card, "", len(card) // 4))
        conn.commit()
        conn.close()
        return p

    def _run(self, db, *extra):
        out = subprocess.run(
            [sys.executable, str(SCRIPT), "--db", str(db), "--from-chunks", "--json",
             *extra],
            capture_output=True, text=True, timeout=180, cwd=str(ROOT))
        assert out.returncode == 0, out.stderr
        return json.loads(out.stdout[out.stdout.index("{"):])

    def test_知识卡按小节切开且section有值(self, 卡库):
        data = self._run(卡库)
        it = data["items"][0]
        assert it["chunks"] == 4, "4 个小节没被切开：%s" % it
        assert it["sectioned"] == it["chunks"], "section 全空：%s" % it

    def test_两种切分器结果不同(self, 卡库):
        a = self._run(卡库, "--chunker", "section")
        b = self._run(卡库, "--chunker", "text")
        assert sum(i["chunks"] for i in a["items"]) > sum(i["chunks"] for i in b["items"])

    def test_跑完库逐位不变(self, 卡库):
        before = _md5(卡库)
        self._run(卡库)
        assert _md5(卡库) == before, "--from-chunks 改库了，它是只读预演"

    def test_报告里写明输入源(self, 卡库):
        out = subprocess.run(
            [sys.executable, str(SCRIPT), "--db", str(卡库), "--from-chunks"],
            capture_output=True, text=True, timeout=180, cwd=str(ROOT))
        assert out.returncode == 0, out.stderr
        assert "现有知识卡" in out.stdout, "报告没写明这次量的是知识卡还是全文"
