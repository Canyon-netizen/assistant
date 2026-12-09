"""tests/db/test_doctor_orphan_source.py — doctor 的「孤儿全文」探测

`_source_health` 只遍历 papers 行，所以**结构上**发现不了
「有 .txt 却无论文行」的文件。要看见孤儿必须从**目录**这一侧扫。

判据的关键：比对的是「meta_json 声明的 local_txt 集合」与「目录里的文件」，
**不是**解析文件名反推 id —— `_safe_local_name` 对含斜杠的 id
（bioRxiv 的 `10.1101/2025.11.14.688412v3`）会追加 sha1 短哈希防撞名，
那个文件名是**不可逆**的。解析它会把正常的 biorxiv 源误判成孤儿
（2026-10-02 真踩过一次，临时检测器报了 4 个「孤儿」，其中 2 个是误报）。
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from db.dpr_source import _safe_local_name          # noqa: E402
from scripts.papers import doctor_papers                    # noqa: E402


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    """把 data_path('papers') 指到临时目录，并给一份可控的库。"""
    papers_dir = tmp_path / "papers"
    papers_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    db = tmp_path / "papers.db"
    return papers_dir, db


def _add(conn, pid, local_txt=None):
    meta = json.dumps({"local_txt": local_txt} if local_txt else {})
    conn.execute("INSERT INTO papers (id, title, meta_json) VALUES (?,?,?)",
                 (pid, "T " + pid, meta))
    conn.commit()


def _conn(db):
    from db import connect
    return connect(str(db))


class TestOrphanDetection:
    def test_正常情况没有孤儿(self, sandbox):
        papers_dir, db = sandbox
        conn = _conn(db)
        f = papers_dir / "2601.00001.txt"
        f.write_text("full text", encoding="utf-8")
        _add(conn, "2601.00001v1", str(f))
        r = doctor_papers._orphan_source_files(db)
        assert r["total_txt"] == 1
        assert r["orphans"] == 0, r

    def test_有txt无论文行算孤儿(self, sandbox):
        papers_dir, db = sandbox
        conn = _conn(db)
        f = papers_dir / "2601.00001.txt"
        f.write_text("full text", encoding="utf-8")
        _add(conn, "2601.00001v1", str(f))
        (papers_dir / "2609.99999.txt").write_text("orphan", encoding="utf-8")
        r = doctor_papers._orphan_source_files(db)
        assert r["orphans"] == 1
        assert r["sample"] == ["2609.99999.txt"], r

    def test_声明了但文件被删不算孤儿(self, sandbox):
        """反向：论文说有、文件没了 —— 那是 `_source_health` 的活，不是孤儿。"""
        papers_dir, db = sandbox
        conn = _conn(db)
        _add(conn, "2601.00001v1", str(papers_dir / "2601.00001.txt"))
        r = doctor_papers._orphan_source_files(db)
        assert r["orphans"] == 0, "文件不存在不该被算成孤儿：%s" % r

    def test_含斜杠的id不被误判(self, sandbox):
        """bioRxiv 的 id 含斜杠，落地文件名带 sha1 后缀（`_safe_local_name` 防撞名）。
        这条守的是「别把正常的 biorxiv 源报成孤儿」这个用户可见后果。
        注意它**区分不出**「按声明路径」与「按 stem」两种做法（meta_json 里
        存的就是磁盘真实路径，两者都匹配）——别拿它当变异体的克星。"""
        papers_dir, db = sandbox
        conn = _conn(db)
        pid = "10.1101/2025.11.14.688412v3"
        name = _safe_local_name(pid)
        f = papers_dir / (name + ".txt")
        f.write_text("biorxiv full text", encoding="utf-8")
        _add(conn, pid, str(f))
        r = doctor_papers._orphan_source_files(db)
        assert r["orphans"] == 0, (
            "biorxiv 的源被误判成孤儿：%s（文件名 %s 是不可逆的）" % (r, name))

    def test_库存在但为空则全是孤儿(self, sandbox):
        """库**建好了**却一行论文都没有 → 目录里的 .txt 确实没人认领。"""
        papers_dir, db = sandbox
        _conn(db)                      # 建一个空库（表在、无数据）
        (papers_dir / "a.txt").write_text("x", encoding="utf-8")
        r = doctor_papers._orphan_source_files(db)
        assert r["orphans"] == 1, r

    def test_库文件不存在时不算孤儿(self, sandbox, tmp_path):
        """没有库就没有「论文行」，「孤儿」是**未定义**的 ——
        把整个目录报成孤儿是纯噪音（用户可能只是还没导入过）。
        2026-10-02 首轮跑时这条会红：实现原本把目录里每个 .txt 都算成孤儿。"""
        papers_dir, _db = sandbox
        (papers_dir / "a.txt").write_text("x", encoding="utf-8")
        r = doctor_papers._orphan_source_files(tmp_path / "nope.db")
        assert r["orphans"] == 0
        assert r["total_txt"] == 1, "仍然要报出本地存了多少原文"
        assert "note" in r, "要说清为什么没判定，否则像是有 bug"

    def test_目录不存在时优雅返回(self, tmp_path, monkeypatch):
        monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path / "empty"))
        r = doctor_papers._orphan_source_files(tmp_path / "nope.db")
        assert r["total_txt"] == 0 and r["orphans"] == 0
        assert r["dir"]

    def test_坏meta_json不当成孤儿源(self, sandbox):
        papers_dir, db = sandbox
        conn = _conn(db)
        f = papers_dir / "a.txt"
        f.write_text("x", encoding="utf-8")
        conn.execute("INSERT INTO papers (id, title, meta_json) VALUES ('1v1','T','{坏')")
        conn.execute("INSERT INTO papers (id, title, meta_json) VALUES ('2v1','T','[]')")
        conn.commit()
        r = doctor_papers._orphan_source_files(db)
        assert r["total_txt"] == 1
        assert r["orphans"] == 1, "无人声明 local_txt，所以确实没人认领"
        assert "error" not in r

    def test_只扫txt不动别的文件(self, sandbox):
        papers_dir, db = sandbox
        conn = _conn(db)
        (papers_dir / "notes.md").write_text("x", encoding="utf-8")
        (papers_dir / "2601.1.txt.tmp").write_text("x", encoding="utf-8")
        r = doctor_papers._orphan_source_files(db)
        assert r["total_txt"] == 0, r

    def test_接进了check与render(self, sandbox, capsys):
        """守卫本身：光有函数不算数，必须真的出现在体检报告里。"""
        papers_dir, db = sandbox
        conn = _conn(db)
        f = papers_dir / "2609.88888.txt"
        f.write_text("orphan", encoding="utf-8")
        report = doctor_papers.check(str(db))
        assert "orphan_source" in report, sorted(report)
        assert report["orphan_source"]["orphans"] == 1
        out = doctor_papers.render(report)
        assert "孤儿全文" in out, out[-600:]
        assert "2609.88888.txt" in out


class TestOrphanClassify:
    """2026-10-07 加：孤儿必须按「删了安不安全」分类。

    ⚠ 原实现只回答「谁认领」，报告却写「确认无用可删」——
    实测真库 53 个孤儿里 3 个是**该论文唯一在库的全文**，删了丢溯源原文。
    """

    def test_论文已有另一份在库全文_算可删(self, sandbox):
        """v2 的全文在库里，v1 的 txt 无人认领 ⇒ v1 是旧版本，可删。"""
        papers_dir, db = sandbox
        conn = _conn(db)
        keep = papers_dir / "2607.18597v2.txt"
        keep.write_text("new full text", encoding="utf-8")
        _add(conn, "2607.18597v2", str(keep))
        (papers_dir / "2607.18597v1.txt").write_text("old full text", encoding="utf-8")
        r = doctor_papers._orphan_source_files(db)
        assert r["orphans"] == 1, r
        assert r["safe_to_delete"] == 1, r
        assert r["keep_sole_source"] == 0, r

    def test_论文唯一全文未声明_必须说别删(self, sandbox):
        """⚠ 论文在库但没声明任何 local_txt，txt 是它唯一原文 ⇒ 别删。"""
        papers_dir, db = sandbox
        conn = _conn(db)
        f = papers_dir / "2601.00322.txt"
        f.write_text("only full text", encoding="utf-8")
        _add(conn, "arxiv:2601.00322")          # 有论文行，但没声明 local_txt
        r = doctor_papers._orphan_source_files(db)
        assert r["orphans"] == 1, r
        assert r["keep_sole_source"] == 1, (
            "⚠ 这是该论文唯一在库的全文，必须报「别删」，实得 %r" % r)
        assert r["safe_to_delete"] == 0, r
        assert "2601.00322.txt" in r["keep_sample"], r

    def test_库里无对应论文行_算真死重(self, sandbox):
        papers_dir, db = sandbox
        conn = _conn(db)
        _add(conn, "2601.00001v1")               # 库里有别的论文
        (papers_dir / "2610.06830.txt").write_text("downloaded never ingested",
                                                  encoding="utf-8")
        r = doctor_papers._orphan_source_files(db)
        assert r["orphans"] == 1, r
        assert r["no_paper_row"] == 1, (
            "库里无对应论文行 = 下了全文没入库 = 真死重，应计入可删。实得 %r" % r)
