#!/usr/bin/env python3
# tests/app/test_onboarding_progress_truth.py
#
# 被测对象：`app/backend/onboarding.py` 的索引进度**是不是真的**
#
# 背景（2026-10-03 读码 + 子 agent 实测报告，父会话逐行复现）
# ------------------------------------------------------------
# 一次扫描件 PDF（无文本层）导入，用户看到的是：
#
#     ✅ 索引完成（2/2）。点「刷新」查看新论文。
#
# 实际情况是：
#   · `index_pdf` 遇到 0 块时 `return pid, 0`（不抛、不带原因）
#   · `_run_index` **忽略返回值**，随后 `JOB.done += 1`
#   · `papers.js` 完成分支无条件 `_lib.importError = false` ⇒ 有失败也用 ✅
#
# 三处叠起来 ⇒ **全部失败也能显示 100% 成功**。而那篇论文永远检索不到。
#
# 本文件钉住四个口径（它们曾经是同一个模糊的「完成」）：
#   · `done`    = 尝试数（成功 / 跳过 / 失败都算）—— 进度条走它
#   · `indexed` = 真正可被检索的文件数
#   · `errors`  = 失败数，`failures` 逐条给文件名与原因
#   · 落盘状态里的 `indexed` 必须是**真实成功数**，不是 `done - errors` 的巧合
"""索引进度不许说谎。"""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

fitz = pytest.importorskip("fitz", reason="本机没装 PyMuPDF，造不了真 PDF")

from tests.indexer.test_zero_chunk_is_not_success import (  # noqa: E402
    _blank_pdf, _text_pdf,
)
from app.backend import onboarding  # noqa: E402


@pytest.fixture
def env(tmp_path, monkeypatch):
    """隔离：状态文件 + JOB 单例。真库的 onboarding.json 绝不能被写。"""
    monkeypatch.setattr(onboarding, "STATE_FILE", tmp_path / "onboarding.json")
    onboarding.JOB.reset()
    folder = tmp_path / "papers"
    folder.mkdir()
    good = _text_pdf(folder / "good.pdf")
    bad = _blank_pdf(folder / "scanned.pdf")
    yield {"folder": str(folder), "db": str(tmp_path / "t.db"),
           "good": good.name, "bad": bad.name}
    onboarding.JOB.reset()


def _run(env):
    onboarding._run_index(env["folder"], env["db"])
    return onboarding.JOB.snapshot()


def test_一个好一个坏_成功数是1不是2(env):
    s = _run(env)
    assert s["status"] == "done"
    assert s["total"] == 2
    assert s["done"] == 2, "done 是尝试数"
    assert s["indexed"] == 1, "indexed 必须是真正可被检索的文件数（实测 %d）" % s["indexed"]
    assert s["errors"] == 1


def test_失败必须带文件名和原因(env):
    s = _run(env)
    assert len(s["failures"]) == 1, s["failures"]
    f = s["failures"][0]
    assert f["file"] == env["bad"], "失败明细要指名道姓（实测 %r）" % f
    assert f["reason"], "失败必须有原因，不能只给一个计数"
    assert env["bad"].split(".")[0] in f["reason"] or "文本" in f["reason"] or "正文" in f["reason"], \
        "原因要说清是什么问题：%r" % f["reason"]


def test_落盘的indexed是真实成功数(env):
    """原来写的是 `JOB.done - JOB.errors`。两个数都错的情况下它们能凑对，
    但那是巧合 —— 这里断言的是**语义**：那个 0 块的文件绝不能被算进去。"""
    _run(env)
    st = json.loads(onboarding.STATE_FILE.read_text(encoding="utf-8"))
    assert st["step"] == "first_question"
    assert st["indexed"] == 1, "实测 %r" % st.get("indexed")


def test_全部失败时成功数是0(env, tmp_path, monkeypatch):
    """最关键的一格：两个都是坏文件。旧代码这时 `done=2, errors=2`，
    界面印「✅ 索引完成（2/2）」—— 全绿。"""
    folder = tmp_path / "allbad"
    folder.mkdir()
    _blank_pdf(folder / "a.pdf")
    _blank_pdf(folder / "b.pdf")
    env["folder"] = str(folder)
    s = _run(env)
    assert s["total"] == 2
    assert s["indexed"] == 0, "一篇都没进去，不能是 2"
    assert s["errors"] == 2
    assert {f["file"] for f in s["failures"]} == {"a.pdf", "b.pdf"}


def test_第二次导入同一批_跳过路径也不许把0块算成成功(env):
    """「文件没变所以跳过」**不等于**「这篇能被检索到」。

    同一个扫描件第二次导入会走 `needs_index == False` 的跳过分支 ——
    照旧算成功，就等于把「搜不到」继续说成「已完成」，而且是**每次**都这样。
    """
    _run(env)
    s = _run(env)          # 同一批文件第二次：好文件跳过、坏文件仍 0 块
    assert s["indexed"] == 1, "跳过的那个 0 块文件被算成成功了（实测 %d）" % s["indexed"]
    assert s["errors"] == 1
    assert any("跳过" in f["reason"] for f in s["failures"]), \
        "跳过路径的 0 块要说清为什么：%r" % s["failures"]


def test_snapshot字段是前端契约(env):
    """前端 `importDoneText` 读的就是这几个键。少一个键，界面就会在
    「后端没给」和「真实值」之间默默选一个 —— 所以把字段钉死。"""
    _run(env)
    s = onboarding.JOB.snapshot()
    for k in ("status", "total", "done", "indexed", "errors", "failures",
              "failures_truncated", "current", "error", "elapsed_s"):
        assert k in s, "snapshot 缺字段 %r" % k
    assert isinstance(s["failures"], list)


def test_失败明细被截断且会说明被截断(env, tmp_path):
    """一次几千个坏文件的扫描不能把轮询响应撑爆。"""
    folder = tmp_path / "manybad"
    folder.mkdir()
    n = onboarding.IndexJob.MAX_FAILURES + 7
    for i in range(n):
        _blank_pdf(folder / ("s%03d.pdf" % i))
    env["folder"] = str(folder)
    s = _run(env)
    assert s["errors"] == n
    assert len(s["failures"]) == onboarding.IndexJob.MAX_FAILURES
    assert s["failures_truncated"] is True


def test_真的能检索到的那篇确实落了块(env):
    """对照组：不是把所有导入都判成失败。"""
    s = _run(env)
    assert s["indexed"] == 1
    from db import connect
    conn = connect(env["db"])
    try:
        n = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        assert n > 0, "好文件必须真落了块（实测 %d）" % n
    finally:
        conn.close()


def test_端点真的把失败明细送出去了(env, monkeypatch):
    """**最后一米**：前端 `importDoneText` 读的是 HTTP 响应里的字段。

    `snapshot()` 对了不代表用户看得到 —— 中间还隔着路由。
    「载荷正确 ≠ 投递发生」是本项目反复吃过亏的那一类，所以这里走真的
    HTTP 出口打一次，而不是只断言 `JOB.snapshot()`。
    """
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    _run(env)                                   # 先跑出一次带失败的结果
    app = FastAPI()
    onboarding.register_onboarding_routes(app)
    r = TestClient(app).get("/onboarding/index-progress")
    assert r.status_code == 200
    body = r.json()
    for k in ("indexed", "errors", "failures", "failures_truncated"):
        assert k in body, "端点没把 %r 送出去：%s" % (k, sorted(body))
    assert body["indexed"] == 1
    assert body["errors"] == 1
    assert body["failures"][0]["file"] == env["bad"]
    # 前端就是拿这个 failures 数组列文件名的 ⇒ 它必须是真数组不是字符串
    assert isinstance(body["failures"], list) and body["failures"][0]["reason"]
