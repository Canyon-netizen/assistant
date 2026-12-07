"""`--max-fulltext N` 必须是「下 N 篇」，不是「看前 N 篇」。

## 实测到的失效场景

`fetch_fulltexts` 的循环里，`n += 1` 发生在 `fetch_fulltext()` **判定缓存之前**：

    for paper in papers:
        if limit is not None and n >= limit: break
        aid = ...
        n += 1                                   # ← 在这里就占了一个名额
        r = fetch_fulltext(aid, ...)             # ← 才知道是不是 cached
        if r["ok"]:
            if r["cached"]: cached += 1          # ← 命中缓存，一个字节都没下

而 `fetch_fulltext` 命中缓存时**不发请求**（只 `stat` 一下），返回
`{"ok": True, "cached": True, ...}`。于是：

    夜间任务每天重跑 → 前 N 篇昨天已经下过 → 全部命中缓存
    → limit=2 变成「检查前 2 篇」→ **一篇新的都不下**
    → 而 summary 报得漂漂亮亮：downloaded=0, failed=0

`--max-fulltext` 的帮助文本写的是「最多下几篇全文」，拉取器也把它当
下载预算用（`db/arxiv_pull.py: fulltext_limit=...`）。承诺是 N 次**下载**，
实现却是 N 次**检查**。

这条正卡在待办清单上：`python3 scripts/papers/arxiv_pull.py --max-fulltext 2`
——真实库里 834 篇中大量已有缓存，正是最容易踩中的场景。
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from db.arxiv_source import (MIN_CACHED_BYTES, fetch_fulltexts, fulltext_path,
                             ingest_arxiv, base_arxiv_id)

_ROOT = Path(__file__).resolve().parents[2]


def _real_pdf() -> bytes:
    """复用既有测试里的最小真 PDF（PyMuPDF 能抽出字的那种）。"""
    import tests.db.test_arxiv_fulltext as m
    return m._real_pdf()


def _papers(n=5):
    return [{"arxiv_id": "2601.0000%dv1" % i} for i in range(1, n + 1)]


def _precache(dest_root: Path, n: int) -> None:
    """把前 n 篇预置成「已下过」（大小超过 MIN_CACHED_BYTES 就算命中缓存）。"""
    for i in range(1, n + 1):
        d = fulltext_path("2601.0000%dv1" % i, dest_root)
        d.parent.mkdir(parents=True, exist_ok=True)
        d.write_text("x" * (MIN_CACHED_BYTES + 1), encoding="utf-8")


class TestMaxFulltextCountsDownloads:
    def test_缓存命中不占下载预算(self, tmp_path):
        """核心：前 2 篇命中缓存时，limit=2 仍应下满 2 篇新的。"""
        _precache(tmp_path, 2)
        texts, summary = fetch_fulltexts(
            _papers(5), dest_root=tmp_path, limit=2,
            http_get=lambda url: _real_pdf())
        assert summary["cached"] == 2, summary
        assert summary["downloaded"] == 2, \
            "limit=2 却只下了 %d 篇 —— 缓存把预算吃掉了" % summary["downloaded"]
        assert summary["failed"] == 0, summary

    def test_缓存的全文也要能用(self, tmp_path):
        """核心：跳过缓存是为了不占**下载预算**，不是为了丢掉它的全文。

        读本地文件不花钱（不发请求），所以命中缓存的篇目照样要进 `texts`。
        少了这一步，第二轮夜间任务就把库里的英文全文冲成摘要（见下一个文件）。
        """
        _precache(tmp_path, 2)
        texts, summary = fetch_fulltexts(
            _papers(5), dest_root=tmp_path, limit=2,
            http_get=lambda url: _real_pdf())
        assert summary["downloaded"] == 2 and summary["cached"] == 2, summary
        # 2 篇缓存 + 2 篇新下 = 4；第 5 篇没被碰到（预算用完了）
        assert len(texts) == 4, sorted(texts)
        assert "2601.00001" in texts and "2601.00002" in texts, \
            "命中缓存的两篇没进 texts"

    def test_全命中缓存时不会死循环或报错(self, tmp_path):
        """5 篇全缓存 + limit=2：下 0 篇是**正确**的（确实没有新的），
        但不能报错、5 篇的全文一个都不能少。"""
        _precache(tmp_path, 5)
        texts, summary = fetch_fulltexts(
            _papers(5), dest_root=tmp_path, limit=2,
            http_get=lambda url: _real_pdf())
        assert summary["downloaded"] == 0, summary
        assert summary["cached"] == 5, summary
        assert len(texts) == 5, sorted(texts)

    def test_没有缓存时limit语义不变(self, tmp_path):
        """负控：既有行为不能被改坏 —— limit=2 就是检查 2 篇、下 2 篇。"""
        texts, summary = fetch_fulltexts(
            _papers(5), dest_root=tmp_path, limit=2,
            http_get=lambda url: _real_pdf())
        assert summary["attempted"] == 2, summary
        assert summary["downloaded"] == 2, summary
        assert len(texts) == 2, sorted(texts)

    def test_limit为0时一篇都不下(self, tmp_path):
        """边界：0 就是 0，不能因为「跳过缓存」把 0 当成不限。"""
        texts, summary = fetch_fulltexts(
            _papers(3), dest_root=tmp_path, limit=0,
            http_get=lambda url: _real_pdf())
        assert summary["downloaded"] == 0, summary
        assert texts == {}, texts

    def test_failed不占下载预算(self, tmp_path):
        """下载失败也不该把预算吃掉 —— 否则一篇坏 PDF 就能让整晚白跑。"""
        def bad(url):
            # 00001 已被预置成缓存、根本不会走 http_get，所以要挑 00002 来坏
            return b"not a pdf" if "00002" in url else _real_pdf()

        _precache(tmp_path, 1)
        _, summary = fetch_fulltexts(
            _papers(4), dest_root=tmp_path, limit=2, http_get=bad)
        assert summary["downloaded"] == 2, \
            "一篇坏 PDF 就把预算吃光的话，后面的新论文一篇都下不到"
        assert summary["failed"] == 1, summary

    def test_端到端入库仍然拿到全文(self, tmp_path):
        """负控：改的是「下几篇」，不是「下下来的能不能用」。"""
        from db import connect
        conn = connect(str(tmp_path / "p.db"))
        _precache(tmp_path, 1)
        papers = [{"arxiv_id": "2601.0000%dv1" % i,
                   "title": "P%d" % i, "abstract": "abs " * 40,
                   "authors": ["A"], "published": "2026-01-01T00:00:00Z",
                   "categories": ["cs.AI"]} for i in range(1, 5)]
        texts, summary = fetch_fulltexts(
            papers, dest_root=tmp_path, limit=2,
            http_get=lambda url: _real_pdf())
        assert summary["downloaded"] == 2, summary

        stats = ingest_arxiv(conn, papers, fulltexts=texts)
        assert stats["papers"] == 4, stats
        n_chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        assert n_chunks > 0, "全文没进库"
