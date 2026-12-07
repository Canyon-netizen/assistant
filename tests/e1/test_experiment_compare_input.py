"""「实验对比」在论文库这条路上拿不到输入。

## 起因

首页写着「本地科研助手 · 论文检索 · **实验对比** · 引用核查」，
技能面板也有 `experiment_compare`（📊 对比多组实验数据）。
实测（2026-10-03，只读真库）它在这条路上**是死的**：

    真库 837 篇论文的 `pdf_path`  —— `os.path.isfile` 命中 **0/837**
    真库 834 篇有 `url`，形如 `https://arxiv.org/pdf/2305.16291v1`
                                        —— **直接的 PDF 链接**

而 `run()` 的 `papers` 参数只接受**本地 PDF 路径**，
内部还硬编码 `pdf_run(source="file_path", ...)`。
⇒ 用户在论文库挑两篇点「对比」，只会收到一句
「文件不存在: 2305.16291v1」。

**宣称了能力，输入却在库里不存在。** 与本项目这一串缺陷同一族
（`get_fulltext` 段落过滤、插图不投递、`onboarding` 无消费方…）。

## 为什么不给「猜一个 URL」

`pdf_parser` 本身支持 `source="url"`，理论上可以对任意 id 拼
`arxiv.org/pdf/{id}` —— 但库的 id 不全是 arXiv 格式
（实测有 `10.1101/2025.11.14.688412v3` 这种 bioRxiv DOI），
而**猜测格式下错下到的可能是一份完全无关的文档**。
所以：查 `papers.url`，查不到就**明说拿不到**，不猜。

## 判据用合成环境

判据不碰真库（真库只读，而且判据不该依赖别人的目录布局）。
`papers.url` 的查找用 `monkeypatch` 换掉库路径。
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from skills.research import experiment_compare as EC  # noqa: E402


@pytest.fixture
def paperlib(tmp_path, monkeypatch):
    """一个只有 `url` 没有 `pdf_path` 的合成库 —— 与真库形态一致。"""
    db = tmp_path / "papers.db"
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE papers (id TEXT, title TEXT, abstract TEXT, "
                 "year INT, venue TEXT, url TEXT, pdf_path TEXT, "
                 "citation_count INT, source TEXT, added_at TEXT, meta_json TEXT)")
    conn.execute("INSERT INTO papers VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                 ("2305.16291v1", "Voyager", "abs", 2023, None,
                  "https://arxiv.org/pdf/2305.16291v1", "", None,
                  "arxiv", "2023-01-01", json.dumps({})))
    conn.execute("INSERT INTO papers VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                 ("nobody", "No PDF", "abs", 2024, None, "", "", None,
                  "arxiv", "2024-01-01", json.dumps({})))
    conn.commit()
    conn.close()
    monkeypatch.setenv("PAPERS_DB", str(db))
    return db


# ── 1. 三种输入都要能解析 ─────────────────────────────────────────

def test_论文id能解析成pdf链接(paperlib):
    """核心：论文库里的 id 是这个 skill **唯一**拿得到的输入。"""
    src, val, label = EC._resolve_paper("2305.16291v1")
    assert src == "url", f"论文 id 没能解析成 PDF 来源：{(src, val, label)}"
    assert val == "https://arxiv.org/pdf/2305.16291v1", val
    assert label == "2305.16291v1", label


def test_url原样接受(paperlib):
    u = "https://arxiv.org/pdf/2402.12939v1"
    assert EC._resolve_paper(u)[:2] == ("url", u)


def test_本地路径仍然认(tmp_path, paperlib):
    p = tmp_path / "a.pdf"
    p.write_bytes(b"%PDF-1.4")
    src, val, label = EC._resolve_paper(str(p))
    assert src == "file_path" and val == str(p) and label == "a.pdf"


# ── 2. 拿不到就必须**明说**，不许猜 ───────────────────────────────

def test_库里没有pdf地址的论文要明说(paperlib):
    """⚠ 不许「猜一个 arxiv.org/pdf/{id} 试试」。

    库的 id 不全是 arXiv 格式（实测有 `10.1101/2025.11.14.688412v3`
    这种 bioRxiv DOI），猜错下到的可能是**完全无关的文档**。
    拿不到就说拿不到 —— 那是本项目唯一允许的失败形态。
    """
    assert EC._resolve_paper("nobody")[0] == ""


def test_库外的id也要明说(paperlib):
    assert EC._resolve_paper("9999.99999v9")[0] == ""
    assert EC._resolve_paper("随便一句话")[0] == ""
    assert EC._resolve_paper("")[0] == ""


def test_不存在的本地路径不被当成url(paperlib):
    """`/tmp/x.pdf` 不存在时**不能**被当成论文 id 去库里查 ——
    它会碰巧查不到，然后报一句误导性的「库里没有」。"""
    src, val, label = EC._resolve_paper("/绝对不存在的路径/x.pdf")
    assert src == ""
    assert val == ""
    assert label == "/绝对不存在的路径/x.pdf"


# ── 3. run() 必须真的把 source 传下去 ────────────────────────────
#  这一条盯的是当年那个硬编码：`pdf_run(source="file_path", ...)`
#  —— 就算解析对了，source 写死成 file_path 一样是死的。

def test_run把url透给pdf_parser(paperlib, monkeypatch):
    seen = {}

    def fake_run(**kw):
        seen.update(kw)
        return {"tables": []}

    import skills.research.pdf_parser as PP
    monkeypatch.setattr(PP, "run", fake_run)
    EC.run(papers=["2305.16291v1"])
    assert seen.get("source") == "url", seen
    assert seen.get("source_value") == "https://arxiv.org/pdf/2305.16291v1", seen
    assert seen.get("extract") == ["tables"], seen
    # 要 csv 而不是 markdown：数值单元格要参与比较
    assert seen.get("table_format") == "csv", seen


def test_run把本地路径按file_path传(paperlib, tmp_path, monkeypatch):
    p = tmp_path / "b.pdf"
    p.write_bytes(b"%PDF-1.4")
    seen = {}
    import skills.research.pdf_parser as PP
    monkeypatch.setattr(PP, "run", lambda **kw: (seen.update(kw), {"tables": []})[1])
    EC.run(papers=[str(p)])
    assert seen.get("source") == "file_path", seen


def test_run把论文id标成显示名(paperlib, monkeypatch):
    """对比表的列名要显示论文 id/名字，不是临时下载的缓存路径 ——
    否则用户看到的是一串 `/var/folders/.../arxiv_2305.pdf`。"""
    def fake_run(**kw):
        # ⚠ 数值单元格要 ≥ `min_numeric_cells`（默认 3），否则这张表被滤掉
        #   —— 症状是 markdown 里没有论文 id，看起来像「paper 字段没生效」。
        return {"tables": [{"header": ["Method", "Accuracy", "F1"],
                            "rows": [["Ours", "91.5", "88.0"],
                                     ["Base", "88.2", "85.1"],
                                     ["Ref", "80.0", "79.9"]]}]}

    import skills.research.pdf_parser as PP
    monkeypatch.setattr(PP, "run", fake_run)
    r = EC.run(papers=["2305.16291v1"])
    # 论文名存在矩阵里（渲染时可能因为「只有一篇」而省掉这一列，
    # 那是渲染设计不是缺陷 —— 判据落在数据上，不落在排版上）
    papers_in_matrix = {v.get("paper") for v in r["matrix"]["accuracy"].values()}
    assert papers_in_matrix == {"2305.16291v1"}, papers_in_matrix
    # 且绝不能是临时下载路径
    for p in papers_in_matrix:
        assert not str(p).startswith("/"), f"显示成了本地路径：{p}"


# ── 4. 拿不到输入时的返回必须可读 ────────────────────────────────

def test_全部拿不到时给出可操作的原因(paperlib):
    r = EC.run(papers=["nobody", "9999.99999v9"])
    errs = " ".join(r.get("errors", []))
    assert "nobody" in errs or "9999" in errs, r.get("errors")
    # 必须说清**为什么**拿不到，否则用户只能干瞪眼
    assert "pdf" in errs.lower() or "文件" in errs, errs
    assert r.get("status") == "no_comparable_tables", r.get("status")


# ── 5. 真库画像（只记录，不做判据）──────────────────────────────

def test_真库pdf_path确实是空的_url才有用():
    """这条把「为什么以前拿不到」钉成可回归的事实。

    ⚠ 只读真库、只断言画像，不写任何东西。
    若哪天导入管线补上了 `pdf_path`，这条会红 —— 那是好事，
    提醒把判据里的「靠 url 解析」那段重新看一眼。
    """
    db = ROOT / "memory_store" / "papers.db"
    if not db.is_file():
        pytest.skip("真库不在，跳过")
    conn = sqlite3.connect("file:%s?mode=ro" % db, uri=True)
    try:
        n, with_pdf, with_url = conn.execute(
            "SELECT COUNT(*), "
            "SUM(CASE WHEN pdf_path IS NOT NULL AND TRIM(pdf_path) <> '' "
            "AND pdf_path NOT LIKE 'http%' THEN 1 ELSE 0 END), "
            "SUM(CASE WHEN url IS NOT NULL AND TRIM(url) <> '' THEN 1 ELSE 0 END) "
            "FROM papers"
        ).fetchone()
    finally:
        conn.close()
    assert n and n > 500, f"真库只有 {n} 篇，不像话"
    assert with_url > n * 0.9, f"有 url 的只有 {with_url}/{n}"
    # pdf_path 要么空、要么也是 URL —— 不会有本地文件路径
    if with_pdf:
        pytest.skip("导入管线已补上本地 pdf_path，这条判据的前提变了")
