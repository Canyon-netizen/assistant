"""判据：主机级故障必须**中止整轮**，不能把候选逐个烧掉。

## 事故（2026-10-12 实测）

本地代理 `localhost:7890` 在 16:49 挂掉。脚本继续跑，
把剩下的 **6168 篇 PMLR 在约 1 分钟内全部记成失败**
（全是 `URLError: [Errno 61] Connection refused`）——
**一篇都没下过**，但候选被消耗光了，得等下一轮重新算。

两处病：
1. `_classify` 的「主机不可达」只认 4 个词，**`connection refused` 不在其中**
   ⇒ 掉进通用分支，连分类都没进对
2. 即使分类对了，**没有任何中止逻辑**
   —— 脚本 docstring 写着「四种原因对应四种处方」，而网断了这一种**没有处方**

## 闸门

- A1 `Connection refused` 被归进「主机不可达」
- A2 `_classify` 与 `is_host_down` **同源**（分类说不算，中止逻辑就不能算）
- A3 主机级故障 ⇒ 处理的篇数 **≪ 候选数**，且返回码 4
- A4 **单篇失败（404 / 扫描件 / 截断）不得触发中止**
      —— 否则一篇坏 PDF 就能让整轮停摆
"""
from __future__ import annotations

import io
import socket
import sqlite3
import sys
import urllib.error
from contextlib import redirect_stdout
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from scripts.papers import backfill_proceedings as BP          # noqa: E402

N_PAPERS = 40


def make_db(tmp_path: Path, n: int = N_PAPERS) -> Path:
    db = tmp_path / "papers.db"
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE papers(id TEXT PRIMARY KEY, title TEXT, "
                 "url TEXT, meta_json TEXT, abstract TEXT)")
    conn.executemany(
        "INSERT INTO papers(id,title,url,meta_json,abstract) VALUES(?,?,?,?,?)",
        [("pmlr:t%02d" % i, "T", "https://example.invalid/t%02d" % i,
          '{"chunk_basis":"api"}', "abs") for i in range(n)])
    conn.execute("CREATE TABLE chunks(id INTEGER PRIMARY KEY, paper_id TEXT, "
                 "section TEXT, text TEXT)")
    conn.commit()
    conn.close()
    return db


def run_with(tmp_path: Path, raiser, n: int = N_PAPERS):
    """把下载桩换掉，跑一遍 `main()`，返回 (rc, 调用次数)。

    ⚠⚠ 必须**同时**桩掉 `resolve_pdf_url`：
    它内部用 `urllib.request.urlopen` **直接**发请求
    （`backfill_proceedings.py:142-143`），**绕过 `_http_get`**
    ⇒ 只桩 `_http_get` 的话，第一次网络调用是**真打**，
    会先撞上真 DNS 错误，桩一次都不会被调用（本轮实测 calls=0）。
    判别式：**桩了却没被调用 ⇒ 打错了接缝**，先查调用链，别急着改生产代码。
    """
    db = make_db(tmp_path, n)
    calls = {"n": 0}

    def fake_get(url, timeout=0, retries=0, backoff=0.0):
        calls["n"] += 1
        raise raiser()

    old = (BP._http_get, BP.resolve_pdf_url, sys.argv)
    BP._http_get = fake_get
    BP.resolve_pdf_url = lambda pid, page: "https://example.invalid/fake.pdf"
    sys.argv = ["backfill_proceedings.py", "--db", str(db),
                "--prefix", "pmlr", "--apply", "--no-preflight",
                "--workers", "1", "--retries", "0",
                "--backup", str(tmp_path / "bk.db")]
    try:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = BP.main()
        return rc, calls["n"], buf.getvalue()
    finally:
        BP._http_get, BP.resolve_pdf_url, sys.argv = old


# ── 分类层 ──────────────────────────────────────────────────────
def test_A1_ConnectionRefused被归进主机不可达():
    e = urllib.error.URLError(
        "<urlopen error [Errno 61] Connection refused>")
    assert BP._classify(e) == "主机不可达（网络/防火墙，不是论文的问题）"
    assert BP.is_host_down(e) is True


@pytest.mark.parametrize("msg", [
    "<urlopen error [Errno 61] Connection refused>",
    "<urlopen error [Errno 8] Cannot assign requested address>",
    "<urlopen error [Errno 65] No route to host>",
    "Connection reset by peer",
    "<urlopen error [Errno 8] nodename nor servname provided>",
])
def test_A1b_各类断网措辞都归主机不可达(msg):
    assert BP.is_host_down(urllib.error.URLError(msg)) is True, msg


def test_A2_分类与中止同源_分类说不算的就不算():
    """⚠ 防的是「分类说主机故障、中止逻辑不认」这种半修。"""
    for e in (urllib.error.URLError("Connection refused"),
              socket.timeout("timed out"),
              urllib.error.URLError("reset by peer")):
        assert BP.is_host_down(e) == ("主机不可达" in BP._classify(e))


def test_A2b_单篇失败不算主机故障():
    assert BP.is_host_down(urllib.error.HTTPError(
        "u", 404, "Not Found", {}, None)) is False
    assert BP.is_host_down(ValueError("抽出正文只有 120 字符（扫描件？）")) is False
    assert BP.is_host_down(ConnectionError(
        "IncompleteRead(10501488 bytes read, 2546374 more expected)")) is False


# ── 行为层 ──────────────────────────────────────────────────────
def test_A3_主机级故障中止整轮且返回码4(tmp_path):
    rc, calls, out = run_with(
        tmp_path, lambda: urllib.error.URLError(
            "<urlopen error [Errno 61] Connection refused>"))
    assert rc == 4, "中止的返回码必须是 4（与「有论文失败」区分），实得 %d" % rc
    assert calls < N_PAPERS, \
        "处理了 %d/%d 篇 ⇒ **候选被烧掉了**，等于没修" % (calls, N_PAPERS)
    assert calls <= BP.HOST_DOWN_STREAK + 2, \
        "连着 %d 篇才停，阈值 %d 形同虚设" % (calls, BP.HOST_DOWN_STREAK)
    assert "中止" in out and "原样留给下次" in out, "中止时必须说清候选没被消耗"


def test_A4b_非主机故障必须打断连续计数(tmp_path):
    """「连续」这两个字的对侧：中间夹一个单篇失败就该**清零重来**。

    ⚠⚠ 上一版只测「全 404」，测不出**清零语义** ——
    `host_streak` 只在主机故障分支里自增，纯 404 场景下它恒为 0，
    所以「每次清零」与「从不清零」**行为完全一样**（实测等价变异，恒绿）。
    ⇒ 必须用**混合序列**：连着 8 次都不断 ⇒ 若不清零就会误中止。
    """
    db = make_db(tmp_path, 24)
    state = {"n": 0}

    def alternating(url, timeout=0, retries=0, backoff=0.0):
        state["n"] += 1
        if state["n"] % 2 == 1:
            raise urllib.error.URLError("<urlopen error [Errno 61] Connection refused>")
        raise urllib.error.HTTPError("u", 404, "Not Found", {}, None)

    old = (BP._http_get, BP.resolve_pdf_url, sys.argv)
    BP._http_get = alternating
    BP.resolve_pdf_url = lambda pid, page: "https://example.invalid/f.pdf"
    sys.argv = ["x", "--db", str(db), "--prefix", "pmlr", "--apply",
                "--no-preflight", "--workers", "1", "--retries", "0",
                "--backup", str(tmp_path / "bk.db")]
    try:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = BP.main()
    finally:
        BP._http_get, BP.resolve_pdf_url, sys.argv = old
    assert rc != 4, ("主机故障与 404 **交替**出现 ⇒ 连续计数应被打断，"
                     "不该中止（实得 rc=%d）" % rc)
    assert state["n"] == 24, "应逐篇走完 24 篇，实得 %d" % state["n"]


def test_A4_单篇失败不触发中止(tmp_path):
    """一篇坏 PDF 不能让整轮停摆。"""
    rc, calls, _ = run_with(
        tmp_path, lambda: urllib.error.HTTPError(
            "u", 404, "Not Found", {}, None), n=12)
    assert calls == 12, "404 应逐篇继续，实得 %d 次调用" % calls
    assert rc != 4, "单篇失败不该返回「因主机不可达中止」"
