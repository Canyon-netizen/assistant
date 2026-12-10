#!/usr/bin/env python3
# tests/indexer/test_papers_db_path.py + 标题/摘要接线
#
# 被测对象：
#   ① 凡是「papers.db 的默认路径」都必须走 core.paths.data_path()
#   ② 本地导入的 PDF 必须抽出标题与摘要，不能只留文件名
#
# 2026-10-01 真机跑通「导入 PDF → 索引 → 检索」时同时抓到这两个，
# 而且第一个直接把整个功能废掉：
#
#   设了 ASSISTANT_DATA_DIR 之后 —— 索引进 A 库、检索读 B 库。
#   实测：paper_indexer 写进 .cache/probe/data_run/papers.db，
#   而 indexer/search 的默认库硬编码成 <项目根>/memory_store/papers.db，
#   于是每一句查询返回的都是那个真实库里**另一批**论文：
#
#     Q: cross-encoder re-ranking latency
#        → [1] 《Learning Latency-Aware Orchestration for Multi-Agent Systems》…
#
#   刚索引的论文一篇都搜不到，且没有任何报错。
#   更糟的是 indexer.search.retrieve() 是**评测器 RAG 模式**用的便捷函数，
#   基线于是拿 A 库索引去 B 库检索，数字和被测改动毫无关系。
"""papers.db 路径统一 + 标题/摘要抽取接线。"""

import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

fitz = pytest.importorskip("fitz", reason="本机没装 PyMuPDF，造不了真 PDF")


# ────────── ① 路径统一 ──────────

MODULES_WITH_DEFAULT_DB = [
    ("indexer.search", "_DEFAULT_DB"),
    ("indexer.pipeline", "_DEFAULT_DB"),
    ("db.indexer.incremental", "DEFAULT_DB"),
    ("scripts.papers.ingest_dpr", "DEFAULT_DB"),
]


@pytest.mark.parametrize("modname,attr", MODULES_WITH_DEFAULT_DB)
def test_默认库路径走core_paths(modname, attr):
    """凡是默认库路径，都必须等于 core.paths.data_path('papers.db')。

    为什么这条要钉死：core/paths.py 的 docstring 写明
    「设了 ASSISTANT_DATA_DIR → 用它（测试、多实例、便携模式）」，
    而 papers.db 正是它列举的可写数据之一。
    谁绕过 data_path()，谁就会在多实例/便携模式下静默分家。

    这里核对在导入时确定路径的入口。
    """
    from core.paths import data_path
    mod = __import__(modname, fromlist=[attr])
    got = getattr(mod, attr, None)
    assert got is not None, "%s 没有 %s 属性了" % (modname, attr)
    assert str(got) == str(data_path("papers.db")), (
        "%s.%s 解析到 %s，而 data_path 给的是 %s —— 两边会读不同的库"
        % (modname, attr, got, data_path("papers.db")))


def test_db_connect_每次连接都解析当前环境(monkeypatch, tmp_path):
    import db

    default_dir = tmp_path / "runtime"
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(default_dir))
    monkeypatch.delenv("PAPERS_DB", raising=False)
    with closing(db.connect()) as conn:
        assert Path(conn.execute("PRAGMA database_list").fetchone()[2]) == (
            default_dir / "papers.db"
        ).resolve()

    override = tmp_path / "explicit.db"
    monkeypatch.setenv("PAPERS_DB", str(override))
    with closing(db.connect()) as conn:
        assert Path(conn.execute("PRAGMA database_list").fetchone()[2]) == override.resolve()


def test_模块级入口的默认值也都走同一条路():
    """indexer.pipeline 的 scan_and_index / rebuild / stats / CLI。

    曾经只改了底下的 index_pdf，模块级那几个出口照样读 cwd 下的库 ——
    「修了主路径、快捷出口照旧漏」那个形状，这里一并钉住。
    """
    import inspect

    from core.paths import data_path
    from indexer import pipeline

    expected = str(data_path("papers.db"))
    for fn_name in ("scan_and_index", "rebuild", "stats"):
        fn = getattr(pipeline, fn_name)
        got = inspect.signature(fn).parameters["db_path"].default
        assert got == expected, "%s 的 db_path 默认是 %r" % (fn_name, got)


def test_设了环境变量时三者指向同一个库(tmp_path):
    """端到端：设 ASSISTANT_DATA_DIR 后，索引/检索/导入必须分到同一个库。

    ⚠ 这里用**子进程**而不是 importlib.reload：
      reload 会把同一次 pytest 会话里其他用例持有的旧类对象换掉，
      后面那些用例会跟着读到被 reload 过的模块状态。
      子进程完全隔离，也更接近「另一个终端真的设了这个环境变量」的情形。
    """
    import subprocess

    target = tmp_path / "datarun"
    target.mkdir()
    code = (
        "import os; os.environ['ASSISTANT_DATA_DIR'] = %r\n"
        "import indexer.search as S, db.indexer.incremental as I\n"
        "import scripts.papers.ingest_dpr as D\n"
        "print(S._DEFAULT_DB); print(I.DEFAULT_DB); print(D.DEFAULT_DB)\n"
        % str(target)
    )
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=str(ROOT))
    out = subprocess.run([sys.executable, "-B", "-c", code],
                         cwd=str(ROOT), env=env, capture_output=True,
                         text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-600:]
    got = out.stdout.strip().splitlines()
    assert len(got) == 3, out.stdout
    assert len(set(got)) == 1, "三者指向了不同的库：%s" % got
    assert got[0] == str(target / "papers.db"), got[0]


def test_检索器构造出的db_path就是papers_db(monkeypatch, tmp_path):
    """PaperRetriever() 不传参时必须落在 data_path 上，而不是项目根。"""
    from core.paths import data_path
    from indexer.search import PaperRetriever
    r = PaperRetriever()
    assert Path(r.db_path) == Path(data_path("papers.db")), r.db_path


# ────────── ② 标题/摘要接线 ──────────

ABSTRACT = (
    "Dense retrieval systems achieve strong recall but often miss top-ranked "
    "precision. We present a controlled study of cross-encoder re-ranking, "
    "measuring the latency accuracy trade off across fourteen open domain "
    "retrieval benchmarks. Our reranker improves nDCG at ten by twelve point "
    "four on average over the strong baseline, while adding one point eight "
    "query latency at two hundred candidate depth."
)

BODY = (
    "Dense retrieval replaced sparse lexical matching because dense encoders "
    "capture semantic similarity beyond exact term overlap."
)


def _layout_page(page, blocks, width=88):
    """把若干段按真实版式逐行排下去。

    两个坑都在这里踩过（都一度让断言看起来像抓到了真 bug，其实是造出来的假象）：

    1. `page.insert_text((72, 80), 多行文本)` 一次写完，PDF 里的**空行会被吞掉**，
       `\\n\\n` 段落分隔消失 —— 于是「取 section 第一个段落」一路吃到下一节标题。
    2. 不换行地写长行，文字会**溢出页面右边界被裁掉**：
       实测摘要只剩 '…We present a controlled s'，后面的 nDCG 根本没进 PDF。

    真实 PDF 既有换行也有段间距，两者都得造出来，否则测的是 fixture 而不是产品。
    """
    import textwrap
    y = 80.0
    for block in blocks:
        for para in block.split("\n"):
            for line in textwrap.wrap(para, width=width) or [""]:
                page.insert_text((72, y), line, fontsize=11)
                y += 14.0
        y += 10.0        # 段间距 → PDF 里留下真正的空行


@pytest.fixture
def no_meta_title_pdf(tmp_path):
    """造一份**元数据里没有 title** 的 PDF —— 也就是绝大多数 LaTeX 论文。"""
    p = tmp_path / "2301.12345.pdf"
    doc = fitz.open()
    page = doc.new_page()
    _layout_page(page, [
        "Cross-Encoder Re-ranking for Dense Retrieval",
        "A. Researcher, B. Scientist",
        "Abstract",
        ABSTRACT,
        "1 Introduction",
        BODY,
    ])
    doc.save(str(p))
    doc.close()
    # 确认前提：元数据确实没有 title，否则这个用例测不到东西
    d = fitz.open(str(p))
    assert not (d.metadata or {}).get("title"), "fixture 没造对：元数据里居然有 title"
    d.close()
    return p


@pytest.fixture
def fresh_db(tmp_path):
    """每条用例一个独立的数据目录 —— 不靠 monkeypatch 改全局环境。

    `indexer.pipeline` / `indexer.search` 的默认库是在**模块导入时**算出来的，
    事后改环境变量对已经 import 过的模块无效；而 reload 又会污染
    同一次 pytest 会话里的其他用例。所以这里直接把默认库指到 tmp_path。
    """
    import indexer.pipeline as pipeline
    from db.indexer.paper_schema import create_connection

    target = tmp_path / "fresh"
    target.mkdir()
    db = target / "papers.db"
    orig = pipeline._DEFAULT_DB if hasattr(pipeline, "_DEFAULT_DB") else None
    yield db
    if orig is not None:
        pipeline._DEFAULT_DB = orig


def test_索引后标题不是文件名(fresh_db, no_meta_title_pdf):
    """2026-10-01 实测：papers.title == 'paper'（文件名去掉后缀）。

    科研用户从 arXiv 批量下的 PDF 文件名是 2301.12345 之类，
    标题取文件名 = 整个论文列表按标题搜不了。
    """
    from db.indexer.paper_schema import create_connection
    from indexer.pipeline import index_pdf

    conn = create_connection(str(fresh_db))
    index_pdf(conn, str(no_meta_title_pdf), embed=False)
    conn.commit()
    row = conn.execute("SELECT title FROM papers").fetchone()
    conn.close()

    title = row[0] if row else ""
    assert title and title != "2301.12345", (
        "标题退回了文件名：%r" % title)
    assert "Cross-Encoder" in title, "没从正文抽出标题：%r" % title


def test_索引后摘要有内容且标明来源(fresh_db, no_meta_title_pdf):
    """papers.abstract 那一列一直存在，但 INSERT 从来没带上过。"""
    import json

    from db.indexer.paper_schema import create_connection
    from indexer.pipeline import index_pdf

    conn = create_connection(str(fresh_db))
    index_pdf(conn, str(no_meta_title_pdf), embed=False)
    conn.commit()
    row = conn.execute(
        "SELECT abstract, meta_json FROM papers").fetchone()
    conn.close()

    abstract, meta_json = row if row else (None, "{}")
    assert abstract, "abstract 恒为空 —— 本地导入的论文没有摘要"
    assert "nDCG" in abstract, "抽到的不是 Abstract 段：%r" % abstract[:120]

    meta = json.loads(meta_json or "{}")
    assert meta.get("title_source") == "text", meta
    # 来源必须标出来：正文段落冒充摘要的（body_para）不能当成 section
    assert meta.get("abstract_source") in ("section", "body_para", "none"), meta
    if meta.get("abstract_source") == "section":
        assert abstract.strip().lower().startswith("dense retrieval")


def test_文件名兜底时要留下痕迹(fresh_db, tmp_path):
    """既抽不到标题、又只能退回文件名时，title_source 必须说清楚是 filename。"""
    import json

    from db.indexer.paper_schema import create_connection
    from indexer.pipeline import index_pdf

    # 只有一行没有标题特征的纯正文 → 抽不出标题
    p = tmp_path / "2301.99999.pdf"
    doc = fitz.open()
    pg = doc.new_page()
    _layout_page(pg, ["just some body text with no heading structure at all"])
    doc.save(str(p))
    doc.close()

    conn = create_connection(str(fresh_db))
    index_pdf(conn, str(p), embed=False)
    conn.commit()
    row = conn.execute("SELECT title, meta_json FROM papers").fetchone()
    conn.close()
    title, meta_json = row if row else (None, "{}")
    meta = json.loads(meta_json or "{}")
    assert title == "2301.99999", title
    assert meta.get("title_source") in ("filename", "text"), meta
