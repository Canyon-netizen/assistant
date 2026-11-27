"""「这篇能不能读到全文」必须是**后端的一个事实**，不是前端自己拼条件。

## 这组测试钉的是什么

导入 PDF 的论文**根本不产生 .txt 全文文件** —— 全文被切块存在
`chunks` 表里（真库实测有 3 篇这种，另有 1 篇 .txt 是抓取残骸）。
但列表/详情返回的 `has_fulltext` 只表示「有 .txt 文件」，
前端据此决定「看全文」按钮渲不渲染 ⇒ 那几篇的按钮**永远不出现**，
详情页还如实（但错误地）写着「这篇只有卡片，没有全文文件」。

讽刺的是 `get_fulltext()` 里从 chunks 重建的分支早就写好了 ——
**端点修好了，界面到不了**。这是本项目反复出现的同一族：
消费者/生产者不同步。

所以现在由后端给 `readable` / `fulltext_kind` / `chunk_count`，
前端门控只读 `readable`（外加 `paperReadable()` 的向后兼容兜底）。

## 残骸那一支

`memory_store/papers/2607.29613v1.txt` 只有 208 字节，内容是抓取器
自己留下的告警（`Warning: This page maybe not yet fully loaded`）。
原来只要 `os.path.isfile()` 为真就读它 ⇒ 界面上显示「全文（208 字符）」，
正文是那句英文报错 —— **把「读不到」说成「这篇很短」**，
而该篇在 chunks 里其实有 2501 字真内容被空壳挡住了。

## 真库

本文件**不碰** `memory_store/papers.db`（全项目约定只读）。
自己在 tmp 里造一个同构的小库，所以既能跑得快，也不会被真库状态影响。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.backend import library as L  # noqa: E402


# ── 残骸判定 ──────────────────────────────────────────────────────

STUB_BODY = (
    "Title: \n"
    "URL Source: https://arxiv.org/pdf/2607.29613v1\n"
    "Published Time: Mon, 03 Aug 2026 01:13:52 GMT\n"
    "Warning: This page maybe not yet fully loaded, consider explicitly "
    "specify a timeout.\n"
    "Markdown Content:"
)


def test_抓取残骸被判成残骸(tmp_path):
    """实测那份文件就是 208 字节、内容只有抓取器的告警。"""
    p = tmp_path / "stub.txt"
    p.write_text(STUB_BODY, encoding="utf-8")
    assert p.stat().st_size < 300, "这份样本不再是残骸，判据需要重估"
    assert L._txt_is_stub(str(p)) is True


def test_正文前面有一段元信息也不算残骸(tmp_path):
    """真实抽取件都带 Title / URL Source / Published Time 头部。

    判据不能写成「文件里有 Markdown Content: 就算有正文」——
    残骸文件**也**有这一行，而且它后面是空的。
    """
    p = tmp_path / "real.txt"
    p.write_text("Title: Some Paper\nURL Source: https://arxiv.org/abs/1\n"
                 "Markdown Content:\n" + ("正文内容。" * 600), encoding="utf-8")
    assert len("".join(p.read_text(encoding="utf-8").split())) > 1000
    assert L._txt_is_stub(str(p)) is False


def test_大文件不读内容只按大小放行(tmp_path, monkeypatch):
    """1.1MB 的论文不该为了判残骸被整个读进来。"""
    p = tmp_path / "big.txt"
    p.write_text("x", encoding="utf-8")
    p.write_bytes(b"x" * (2 * L._TXT_STUB_MIN_CHARS))

    def _boom(*a, **k):
        raise AssertionError("大文件不该被读取内容")

    monkeypatch.setattr("builtins.open", _boom)
    assert L._txt_is_stub(str(p)) is False


def test_读不到文件算不可用而不是假装有(tmp_path):
    """stat 失败 = 读不到，必须判残骸（不可用），不能判「不是残骸」。"""
    assert L._txt_is_stub(str(tmp_path / "nope.txt")) is True


def test_残骸不算有全文(tmp_path):
    """`has_fulltext` 现在把残骸判成没有 —— 这一条是界面门控的输入。"""
    stub = tmp_path / "stub.txt"
    stub.write_text(STUB_BODY, encoding="utf-8")
    assert L._has_fulltext({"local_txt": str(stub)}) is False
    real = tmp_path / "real.txt"
    real.write_text("Markdown Content:\n" + ("正文。" * 900), encoding="utf-8")
    assert L._has_fulltext({"local_txt": str(real)}) is True


# ── 「能不能读」作为后端事实 ──────────────────────────────────────

class _Row(dict):
    """sqlite3.Row 的最小替身：只支持 `key in cols` 与下标取列。"""


def _summary_for(meta, chunk_count):
    cols = {"id", "title", "abstract", "year", "venue", "url", "source", "added_at"}
    row = _Row(id="p1", title="T", abstract="a", year=None, venue=None,
               url="", source="manual", added_at="")
    return L._summary(row, cols, meta, [], chunk_count)


def test_有块但没有txt文件_仍要判为可读():
    """★ 这就是导入 PDF 的论文。库里明明有正文，界面不能���有全文。"""
    s = _summary_for({}, chunk_count=1)
    assert s["has_fulltext"] is False          # 确实没有 .txt
    assert s["chunk_count"] == 1
    assert s["fulltext_kind"] == "chunks"
    assert s["readable"] is True               # ← 前端门控读的就是它


def test_既没有txt也没有块_才判读不到():
    s = _summary_for({}, chunk_count=0)
    assert s["readable"] is False
    assert s["fulltext_kind"] == "none"


def test_有txt就用txt并盖过块数(tmp_path):
    """两种都有时优先 txt（内容更完整），但都算可读。"""
    real = tmp_path / "real.txt"
    real.write_text("Markdown Content:\n" + ("正文。" * 900), encoding="utf-8")
    s = _summary_for({"local_txt": str(real)}, chunk_count=99)
    assert s["has_fulltext"] is True
    assert s["fulltext_kind"] == "txt", "有可用 .txt 时不该退回块重建"
    assert s["readable"] is True
    # 块数照样要透出来（不是丢弃，是补充信息）
    assert s["chunk_count"] == 99


def test_老后端没有这些键时前端仍能用_has_fulltext():
    """`paperReadable()` 的向后兼容分支必须有对应的事实。"""
    assert "readable" in _summary_for({}, 1)
    assert "fulltext_kind" in _summary_for({}, 1)
    assert "chunk_count" in _summary_for({}, 1)


# ── 端点层：残骸不许抢占 ──────────────────────────────────────────

@pytest.mark.parametrize("stub_body", [STUB_BODY], ids=["208字节残骸"])
def test_残骸论文的全文端点落回块重建(tmp_path, stub_body, monkeypatch):
    """端到端打一次端点，断言**消费侧拿到的不是那个空壳**。

    直接调 `_fulltext_from_chunks` 只能验「重建这条路能用」，
    验不了「端点会不会绕过它去读空壳」—— 中间隔着那个
    `if isfile` 的优先级判断，正是本缺陷所在。
    """
    import json
    from fastapi.testclient import TestClient

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    stub = data_dir / "stub.txt"
    stub.write_text(stub_body, encoding="utf-8")

    from db import connect
    conn = connect(str(data_dir / "papers.db"))
    conn.execute(
        "INSERT INTO papers (id, title, abstract, source, added_at, meta_json) "
        "VALUES (?,?,?,?,?,?)",
        ("stubbed", "有残骸的论文", "摘要", "arxiv", "2026-10-01",
         json.dumps({"local_txt": str(stub)})))
    real_body = "这是一篇论文的真实正文。" * 300
    for i, chunk in enumerate([real_body[:400], real_body[400:]]):
        conn.execute(
            "INSERT INTO chunks (paper_id, seq, text, section) VALUES (?,?,?,?)",
            ("stubbed", i, chunk, ""))
    conn.commit()
    conn.close()

    mp = pytest.MonkeyPatch()
    mp.setenv("ASSISTANT_DATA_DIR", str(data_dir))
    # ⚠️ 必须连 PAPERS_DB 一起清：根 conftest 为了保护真库**两个变量都设了**，
    #    而 `library.db_path()` 的优先级是 PAPERS_DB > ASSISTANT_DATA_DIR。
    #    只改后者的实测症状是端点返回 404「论文不存在」——
    #    它读的是 conftest 那个沙箱库，我写的 tmp 库它根本没看。
    mp.delenv("PAPERS_DB", raising=False)
    try:
        from app.backend.server import create_app
        c = TestClient(create_app())
        r = c.get("/api/papers/stubbed/fulltext")
        assert r.status_code == 200, r.text
        d = r.json()
        assert d["status"] == "ok"
        assert d["source"] == "chunks", (
            f"端点读了 .txt 残骸而不是块重建：source={d['source']!r}")
        assert d["chars"] > 1000, f"只返回 {d['chars']} 字符，仍是空壳"
        # 断言正文里**没有**抓取器那句告警。
        # ⚠️ 第一版写成 `stub_body.split("Markdown Content:")[1].strip() not in text`
        #    —— 残骸里那个标记后面本来就是空的，切出来是 ''，
        #    而 `'' not in 任何非空字符串` 恒为 False ⇒ 这条断言是**空转**的。
        #    要断的是那句真实的英文告警。
        assert "not yet fully loaded" not in d["text"], (
            "返回的还是抓取器那句告警，不是论文正文")
        # 列表侧也必须说「可读」
        lst = c.get("/api/papers", params={"limit": 10}).json()
        p = (lst.get("papers") or [])[0]
        assert p["readable"] is True and p["fulltext_kind"] == "chunks", (
            f"列表侧仍说读不到：readable={p['readable']!r} "
            f"kind={p['fulltext_kind']!r}")
    finally:
        mp.undo()
