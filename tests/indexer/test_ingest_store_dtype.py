"""判据：**入库写路径**的向量精度可配（2026-10-15 加）。

## 为什么要有这条判据

`scripts/papers/backfill_embeddings.py --store-dtype` 只管**回填**那一条路。
两条**实时入库**路都调 `indexer.pipeline._vec_blob`
（`indexer/pipeline.py::index_pdf` 与 `db/arxiv_source.py::_replace_chunks`），
而它此前是 `struct.pack("%df" % len(vec), *vec)` ——
**硬编码 fp32、没有参数、没有开关**。

⇒ 后果：**只迁存量、不接写入路径，收益会被每晚写回来。**
⚠ 实测印证：2026-10-15 05:46 那一轮抓取新增 **7,274 条**向量，
  抽样 2,000 条**全部 4096 B（fp32）**；那一轮库长了 **95.9 MiB**。

## 六条判据的分工（别把它们当同一件事）

| 判据 | 钉的是 |
|---|---|
| S1 | 新实现默认输出 == 旧的 `struct.pack("%df")`，**逐位**（实测，不是推理） |
| S2 | 不设环境变量 ⇒ 仍是 fp32（**默认行为不变**） |
| S3 | 设 `PAPER_EMBED_STORE_DTYPE=fp16` ⇒ 每元素 2 字节 |
| S4 | 设成坏值 ⇒ 退回 fp32 且**不抛**（与 `_env_int` 同一约定） |
| **S5** | **接缝**：`ingest_arxiv` 真写库 ⇒ 库里的 blob 真的变 fp16 |
| **S6** | **扫全模块**：每处 `INSERT INTO embeddings` 都得走 `_vec_blob` |

⚠⚠ S5/S6 才是关键：S1–S4 全绿，只证明**开关建对了**。
⚗ 「开关建对了、但写库那一步压根没调它」是本项目栽过多次的形态
（死开关、单块兜底重试那条路），⇒ 必须有一条真写库的判据。
⚠⚠ S6 用源码扫描而不是「只查我认识的那两处」：
按函数/行号圈定范围，它能漏多少在写下圈定那一刻就被定死了。
"""

from __future__ import annotations


import sqlite3
import struct
from pathlib import Path

import pytest

STUB_DIM = 8
ROOT = Path(__file__).resolve().parent.parent.parent
VAR = "PAPER_EMBED_STORE_DTYPE"


def _vec(text: str) -> list:
    """按文本算出可辨识向量（维度固定 8）。

    ⚠ 用 `len(text)` 当第一维：这样能验「向量配没配错块」。
    """
    return [float(len(text)), float(ord(text[0]) if text else 0)] + \
        [0.0] * (STUB_DIM - 2)


@pytest.fixture
def stub_embed(monkeypatch):
    def fake_embed(texts):
        return [_vec(t) for t in texts]

    import indexer.pipeline as pl
    monkeypatch.setattr(pl, "_embed", fake_embed)
    return fake_embed


def _conn(tmp_path) -> sqlite3.Connection:
    from db import connect
    return connect(str(tmp_path / "p.db"))


_FULLTEXT = """Introduction

Retrieval augmented generation grounds language models in external
evidence, which improves factuality on scientific literature tasks.

Methods

We index each passage separately and score passages against the query
embedding before fusing the ranked lists.

Results

Passage level retrieval reduces hallucination on held out benchmarks.
"""


def _paper(aid="2601.00002v1"):
    return {
        "arxiv_id": aid,
        "title": "Passage Level Retrieval For Scientific Literature",
        "abstract": ("This paper studies retrieval augmented generation for "
                     "scientific literature. " * 4),
        "authors": ["Alice Zhang"],
        "published": "2026-01-02T00:00:00Z",
        "categories": ["cs.IR"],
        "pdf_url": "https://arxiv.org/pdf/%s" % aid,
        "arxiv_url": "https://arxiv.org/abs/%s" % aid,
    }


class TestStoreDtypeSwitch:
    def test_s1_默认输出与旧的原生序pack逐位相同(self, monkeypatch):
        """⛔ 这是**实测**，不是「本机小端所以相同」的推理。

        ⚠ 原实现 `struct.pack("%df")` 是**原生序**，而 `core/embed_codec._FMT`
        用的是 `<%df`（显式小端）⇒ 换个大端平台两者会分叉。
        ⇒ 这条把「本机逐位相同」变成**每台机器上都会跑的**证据。
        """
        monkeypatch.delenv(VAR, raising=False)
        from indexer.pipeline import _vec_blob
        for n in (1, 3, 8, 1024):
            vec = [0.5 + i * 0.001 for i in range(n)]
            legacy = struct.pack("%df" % n, *vec)
            assert _vec_blob(vec) == legacy, (
                "维度 %d 的默认输出与旧实现不逐位相同 ⇒ 这是**格式**变了，"
                "不只是精度" % n)

    def test_s2_不设环境变量时仍是fp32(self, monkeypatch):
        monkeypatch.delenv(VAR, raising=False)
        from core.embed_limits import store_dtype
        from indexer.pipeline import _vec_blob
        assert store_dtype() == "fp32"
        assert len(_vec_blob([0.0] * STUB_DIM)) == 4 * STUB_DIM

    def test_s3_设成fp16时每元素2字节(self, monkeypatch):
        monkeypatch.setenv(VAR, "fp16")
        from indexer.pipeline import _vec_blob
        blob = _vec_blob([0.0] * STUB_DIM)
        assert len(blob) == 2 * STUB_DIM, (
            "期望 fp16（%d 字节），实际 %d" % (2 * STUB_DIM, len(blob)))

    def test_s4_坏值退回fp32且不抛(self, monkeypatch):
        """与 `_env_int` 同一约定：**读坏退回默认而不是抛。**

        ⚠⚠ 这条同时钉住「不抛」—— 因为本模块是在**最不该崩的时候**
        被调（后端已经出问题了），在这里抛会把真因盖住。
        ⚠ 静默回落是**已知**的代价（拼错变量名会安静按 fp32 写），
        ⛔ 别把它改成抛，那会把「配置笔误」变成「整轮抓取失败」。
        """
        for bad in ("fp8", "FP32X", "int8", "  ", "true"):
            monkeypatch.setenv(VAR, bad)
            from core.embed_limits import store_dtype
            assert store_dtype() == "fp32", "坏值 %r 应退回 fp32" % bad


class TestStoreDtypeReachesTheDb:
    """⚠⚠ 接缝判据：开关**建对了**不等于**接上了**。"""

    def test_s5_ingest_arxiv真写库时用的是fp16(self, tmp_path, stub_embed,
                                               monkeypatch):
        monkeypatch.setenv(VAR, "fp16")
        conn = _conn(tmp_path)
        from db.arxiv_source import ingest_arxiv
        p = _paper()
        ingest_arxiv(conn, [p], fulltexts={p["arxiv_id"]: _FULLTEXT},
                     embed=True)
        rows = conn.execute(
            "SELECT dim, LENGTH(vector) FROM embeddings").fetchall()
        conn.close()
        assert rows, "一条向量都没写 ⇒ 判据空转（先看 ingest 有没有真的嵌入）"
        for dim, blen in rows:
            assert blen == 2 * dim, (
                "库里的 blob 是 %d 字节 / dim=%d ⇒ 期望 fp16 的 %d。"
                "开关建了但写库那一步没走到它" % (blen, dim, 2 * dim))

    def test_s5b_同一篇在默认下是fp32(self, tmp_path, stub_embed, monkeypatch):
        """对照组：默认必须还是 fp32（否则上一条可能在测「一直就是 fp16」）。"""
        monkeypatch.delenv(VAR, raising=False)
        conn = _conn(tmp_path)
        from db.arxiv_source import ingest_arxiv
        p = _paper(aid="2601.00003v1")
        ingest_arxiv(conn, [p], fulltexts={p["arxiv_id"]: _FULLTEXT},
                     embed=True)
        rows = conn.execute(
            "SELECT dim, LENGTH(vector) FROM embeddings").fetchall()
        conn.close()
        assert rows, "一条向量都没写 ⇒ 对照组空转"
        for dim, blen in rows:
            assert blen == 4 * dim, "默认应是 fp32（%d 字节）" % (4 * dim)


class TestNoHandRolledInsertPath:
    """⚠⚠⚴ S6：按**模块**圈定，不按「我认识的那两处」。

    与 `tests/scripts/test_backfill_store_dtype.py::test_D3c` 同一形状：
    ⛔ 若只查 `pipeline.py:366` 与 `arxiv_source.py:329` 两个行号，
      将来新加的第三处写库路径必然漏 —— 而写库路径是**会长的**。

    ## ⚠⚠⚴ 这两条判据用 **AST**，不用文本正则

    第一版是 `src` 里正则找 `struct.pack` / `INSERT INTO embeddings`，
    结果**自己的 docstring 里引用了那两串字就被判红**
    ⇒ 判据量的是**文档**，不是代码。
    ⚗ 而这正是本项目反复栽的形状：守卫扫到「注释里提到的那件事」，
      于是要么假红、要么被注释骗过。
    ⇒ **凡是扫源码的守卫，一律用 AST 量节点，不扫文本。**
    """

    MODULES = ("indexer/pipeline.py", "db/arxiv_source.py")

    def _insert_sites(self, rel):
        """返回该模块里**真正**执行 `INSERT INTO embeddings` 的语句。

        ⚠ 判据是 `execute()` 的第一个实参是不是含
          `INSERT INTO embeddings` 的字符串常量 —— 那是**真代码里的 SQL**。
        """
        import ast
        src = (ROOT / rel).read_text(encoding="utf-8")
        tree = ast.parse(src)
        hits = []
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "execute"):
                continue
            if not node.args:
                continue
            first = node.args[0]
            if not (isinstance(first, ast.Constant)
                    and isinstance(first.value, str)):
                continue
            if "insert into embeddings" not in first.value.lower():
                continue
            seg = ast.get_source_segment(src, node) or ""
            hits.append({"line": node.lineno, "seg": seg})
        return hits

    def test_s6_每处写embeddings的语句都走_vec_blob(self):
        offenders, checked = [], 0
        for rel in self.MODULES:
            for h in self._insert_sites(rel):
                checked += 1
                if "_vec_blob(" not in h["seg"]:
                    offenders.append("%s:%d" % (rel, h["line"]))
        assert checked == 2, (
            "扫到 %d 处 INSERT INTO embeddings，预期 2（两条入库路各一处）"
            "⇒ 判据的扫描范围变了，不是被测物变了" % checked)
        assert not offenders, (
            "这些写库语句没走 `_vec_blob` ⇒ 它们会绕过精度开关：%s"
            % ", ".join(offenders))

    def test_s6b_两个模块里不再有手搓struct打包(self):
        """`_vec_blob` 收敛到 `core.embed_codec.pack` 之后，
        这两个模块里不该再有**代码**里的 `struct.pack`。

        ⚠ 用 AST 找 `struct.pack` 这个**属性访问节点**，
          文档字符串里提到它不算（第一版就栽在这儿）。
        """
        import ast
        for rel in self.MODULES:
            src = (ROOT / rel).read_text(encoding="utf-8")
            tree = ast.parse(src)
            hits = [n.lineno for n in ast.walk(tree)
                    if isinstance(n, ast.Attribute)
                    and n.attr == "pack"
                    and isinstance(n.value, ast.Name)
                    and n.value.id == "struct"]
            assert not hits, (
                "%s 的第 %s 行还有手搓 struct.pack ⇒ "
                "格式与精度都绕过了统一入口" % (rel, hits))
