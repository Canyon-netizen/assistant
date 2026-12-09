"""判据：预探的结果必须**被当回事**。

## 事故（2026-10-12 实测）

18:55:44 预探明确报 `[✗] PMLR（走页面取 href）· 主机不可达`，
脚本**照样跑了 75 分钟**，6154 篇候选约 97% 失败。

## 三个缺陷（叠在一起）

① `if bad and len(bad) == len(prefixes)` —— **只有全挂才中止**
   ⇒ `--prefix pmlr,cvf` 时 cvf 可用就把 pmlr 的死亡**完全遮住**
② `preflight()` 被调了**两次**（打印用第一次、判定用第二次）
   ⇒ 白探一遍网络，且**打印的**与**判定的**可能不是同一批结果
③ 没有「只跑能用的那个」的开关

## 闸门

- P1 `preflight` 只被调**一次**
- P2 一个源不可达 ⇒ **中止**（rc 5），候选一条都不被消耗
- P3 `--skip-unreachable` ⇒ 剔掉坏的，候选**只按能用的前缀算**
- P4 全挂 ⇒ 仍是 rc 1（旧行为不许被改掉）
- P5 `--no-preflight` 仍能完全绕过预探（运维的逃生口）
"""
from __future__ import annotations

import io
import sqlite3
import sys
import urllib.error
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from scripts.papers import backfill_proceedings as BP          # noqa: E402


def make_db(tmp_path: Path):
    db = tmp_path / "papers.db"
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE papers(id TEXT PRIMARY KEY, title TEXT, url TEXT, "
                 "meta_json TEXT, abstract TEXT)")
    rows = []
    for pfx, n in (("pmlr", 6), ("cvf", 4)):
        rows += [("%s:t%02d" % (pfx, i), "T", "https://x/%s%d" % (pfx, i),
                 '{"chunk_basis":"api"}', "a") for i in range(n)]
    conn.executemany("INSERT INTO papers VALUES(?,?,?,?,?)", rows)
    conn.execute("CREATE TABLE chunks(id INTEGER PRIMARY KEY, paper_id TEXT, "
                 "section TEXT, text TEXT)")
    conn.commit()
    conn.close()
    return db


def run(tmp_path, pf_result, extra_argv=(), prefetch_fail=False):
    """`pf_result`: {前缀: (state, msg)}。返回 (rc, stdout, preflight被调次数)。"""
    db = make_db(tmp_path)
    calls = {"pf": 0, "get": 0, "local": "未设置"}

    # ⚠⚠ 2026-10-13：桩的签名必须**跟得上**生产签名。
    #   `preflight` 多了 `local=None`（本地 PDF 目录取源），
    #   而这里原来写死三参 ⇒ 生产侧一传 `local=` 就 `TypeError`，
    #   4 条判据（P1–P4）一起红。
    # ⚠ 现场看着像「我把生产代码改坏了」，其实**是桩过期** ——
    #   判据红先归因到最便宜的那一层：桩 → fixture → 断言 → 生产代码。
    def fake_preflight(conn, prefixes, timeout, local=None):
        calls["pf"] += 1
        calls["local"] = local
        return dict(pf_result)

    def fake_get(url, timeout=0, retries=0, backoff=0.0):
        calls["get"] += 1
        raise urllib.error.HTTPError("u", 404, "Not Found", {}, None)

    old = (BP.preflight, BP._http_get, BP.resolve_pdf_url, sys.argv)
    BP.preflight = fake_preflight
    BP._http_get = fake_get
    BP.resolve_pdf_url = lambda pid, page: "https://example.invalid/f.pdf"
    sys.argv = ["backfill_proceedings.py", "--db", str(db), "--prefix", "pmlr,cvf",
                "--apply", "--workers", "1", "--retries", "0",
                "--backup", str(tmp_path / "bk.db")] + list(extra_argv)
    try:
        buf = io.StringIO()
        # ⚠⚠ 必须**同时**捕 stderr：中止理由是发到 stderr 的（CLI 的惯例）。
        #   只捕 stdout 会让「中止理由」这条判据恒红 —— 而那条红长得
        #   很像「实现没写」，很容易照着去改生产代码。
        #   判别式：**实现是对的、判据红了** ⇒ 先问「红的是哪一侧的输出」。
        with redirect_stdout(buf), redirect_stderr(buf):
            rc = BP.main()
        return rc, buf.getvalue(), calls
    finally:
        BP.preflight, BP._http_get, BP.resolve_pdf_url, sys.argv = old


def test_P1_预探只探一次(tmp_path):
    """② `preflight` 原来被调两次（打印一次、判定一次）。"""
    _, out, calls = run(tmp_path, {"pmlr": ("ok", "P 正常"),
                                   "cvf": ("ok", "C 正常")})
    assert calls["pf"] == 1, "预探被调了 %d 次 ⇒ 白探网络" % calls["pf"]


def test_P2_一个源不可达就中止(tmp_path):
    """① 这是事故根因：cvf 可用把 pmlr 的死亡遮住了。"""
    rc, out, calls = run(tmp_path, {"pmlr": ("fail", "P 主机不可达"),
                                    "cvf": ("ok", "C 正常")})
    assert rc == 5, "应中止并返回 5，实得 %d" % rc
    assert calls["get"] == 0, "中止前就下载了 %d 次" % calls["get"]
    assert "主机不可达" in out and "一条都没被消耗" in out


def test_P3_skip_unreachable时只按能用的前缀算候选(tmp_path):
    """③ 剔掉坏前缀后，候选里**不许**再出现它的论文。"""
    rc, out, calls = run(tmp_path, {"pmlr": ("fail", "P 主机不可达"),
                                    "cvf": ("ok", "C 正常")},
                         extra_argv=["--skip-unreachable"])
    assert "候选 4 篇（cvf" in out, "候选没按剔完的前缀算：\n%s" % out[:400]
    assert "pmlr" not in out.split("候选")[1].split("\n")[0]
    assert calls["get"] == 4, "应只下 cvf 那 4 篇，实得 %d" % calls["get"]


def test_P4_全挂仍是rc1(tmp_path):
    """旧行为不许被改掉。"""
    rc, out, calls = run(tmp_path, {"pmlr": ("fail", "P 挂"),
                                    "cvf": ("fail", "C 挂")})
    assert rc == 1, "全挂应返回 1，实得 %d" % rc
    assert calls["get"] == 0


def test_P5_no_preflight仍能绕过(tmp_path):
    """运维逃生口不能被堵死。"""
    rc, out, calls = run(tmp_path, {}, extra_argv=["--no-preflight"])
    assert calls["pf"] == 0, "--no-preflight 仍探了源"
    assert calls["get"] == 10, "绕过预探后应下全部 10 篇，实得 %d" % calls["get"]


def test_P6_网络模式下local必须是None(tmp_path):
    """⚠⚠ 2026-10-13 加：`preflight` 多了 `local` 参数之后，
    「没传 `--pdf-dir` 时它拿到什么」就成了一个**没人看的参数**。

    而 `preflight` 里的分支是 `if local is not None:` ⇒
    一个**非 None 的空索引**会让它以为自己在本地模式，
    于是对每一篇都报「本地目录里找不到」——
    **现场表现是「预探全 fail」**，与「主机真的挂了」完全同形，
    处方却相反（一个是换源，一个是删掉一个参数）。

    ⇒ 把「网络模式必须传 None」钉死（`calls["local"]` 由桩记录）。
    """
    rc, out, calls = run(tmp_path, {"pmlr": ("ok", "P"), "cvf": ("ok", "C")})
    assert calls["local"] is None, \
        "网络模式下 preflight 收到的 local 应为 None，实得 %r" % (calls["local"],)
