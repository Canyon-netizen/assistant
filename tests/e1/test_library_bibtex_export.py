"""论文库导出 BibTeX：这是 D1 —— 库里唯一那条 BibTeX 生成器只吃 arXiv 在线结果。

## 为什么之前没有

`skills/research/arxiv_search.py` 里的 `papers_to_bibtex()` 从不读 `papers` 表，
它吃的是 arXiv API 的在线检索结果。而论文库的 837 篇是
`db/dpr_source.ingest_dpr` 灌进去的 `meta_json` —— 两条路**从没接上**。
结果：用户攒了半年文献，唯一能引用的入口要重新联网搜一遍。

## 取姓规则不在这里重写

`_bibtex_surname` 的"有逗号取逗号前、否则取尾词"规则是 2026-10-02 刚修的
（`b02f45f`：arXiv 的 `"Vaswani, Ashish"` 原来取到的是**名**）。
库里同时有三种 author 格式（实测 837 篇：arXiv Last,First / First Last /
姓与首字母分离）。**本模块直接复用那一个实现**，不复制第二份 ——
两套取姓逻辑迟早分叉，而 D3 那个 bug 就是分叉的产物。

## 不编造

真库实测：`year` 834/837、`url` 834/837、`venue` **只有 22/837**、
`meta_json.authors` 834/837。缺的就**整项不出现**，绝不填占位符。
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.backend.export import (  # noqa: E402
    paper_rows_to_bibtex,
    row_to_bibtex_entry,
    bibtex_entry_type,
    BIBTEX_TRUNCATED_NOTICE,
)
from skills.research.arxiv_search import _bibtex_key  # noqa: E402


# ── 测试夹具：一行论文 ───────────────────────────────────────────

# 哨兵：区分「调用方没传 meta」和「调用方传了 meta=None」。
# ⚠ 少了它，`row(meta=None)` 会落进 `if meta is not None` 的 else 分支拿到
#   默认作者 —— 用例看着在测"meta 为空"，其实测的是"meta 有默认值"。
#   静默替换测试输入的夹具比没有夹具更坏（2026-10-02 实测踩到）。
_DEFAULT = object()


def row(pid="2305.16291v1", title="Attention Is All You Need", year=2017,
        venue=None, url="https://arxiv.org/abs/2305.16291v1",
        source="arxiv", meta=_DEFAULT):
    return {
        "id": pid, "title": title, "year": year, "venue": venue,
        "url": url, "source": source,
        "meta_json": {"authors": ["Ashish Vaswani"]} if meta is _DEFAULT else meta,
    }


# ── 条目类型：不能靠猜 ──────────────────────────────────────────

@pytest.mark.parametrize("venue,expect", [
    (None, "misc"),                 # 815/837 是预印本，没有发表信息
    ("Nature", "article"),
    ("Science", "article"),
    ("ACL", "inproceedings"),
    ("ICLR 2025", "inproceedings"),
    ("NeurIPS", "inproceedings"),
    ("CVPR", "inproceedings"),
    ("Proceedings of the 37th ICML", "inproceedings"),
])
def test_条目类型按venue判(venue, expect):
    assert bibtex_entry_type(venue) == expect


def test_空串venue按没有处理():
    assert bibtex_entry_type("") == "misc"
    assert bibtex_entry_type("   ") == "misc"


# ── 一条 entry 的字段 ───────────────────────────────────────────

def test_预印本有eprint与archivePrefix():
    e = row_to_bibtex_entry(row())
    assert e.startswith("@misc{"), e
    # `{{…}}` 那一对是 BibTeX 的大小写保护约定（与 arXiv 在线导出逐字节一致）
    assert "title = {{Attention Is All You Need}}," in e
    assert "author = {Ashish Vaswani}," in e
    assert "year = {2017}," in e
    assert "eprint = {2305.16291v1}," in e
    assert "archivePrefix = {arXiv}," in e
    assert "url = {https://arxiv.org/abs/2305.16291v1}," in e


def test_期刊用article加journal():
    e = row_to_bibtex_entry(row(venue="Nature"))
    assert e.startswith("@article{"), e
    assert "journal = {Nature}," in e


def test_会议用inproceedings加booktitle():
    e = row_to_bibtex_entry(row(venue="ICLR 2025"))
    assert e.startswith("@inproceedings{"), e
    assert "booktitle = {ICLR 2025}," in e
    assert "journal" not in e, "会议论文不该再挂 journal"


def test_期刊不该写booktitle():
    e = row_to_bibtex_entry(row(venue="Nature"))
    assert "booktitle" not in e


# ── 缺字段：整项不出现，绝不编造 ────────────────────────────────

def test_没有year就不写year字段():
    """真库有 3 篇没有 year。写 `year = {0}` 或 `year = {n.d.}` 都是编的。"""
    e = row_to_bibtex_entry(row(year=None))
    assert "year" not in e, e


def test_没有authors就不写author字段():
    """真库 3 篇 manual 论文的 meta_json 里没有 authors。"""
    e = row_to_bibtex_entry(row(meta={"index_hash": "abc"}))
    assert "author" not in e, e
    # key 也不能因此崩，退回 anon
    assert e.startswith("@misc{anon"), e


def test_没有url就不写url字段():
    e = row_to_bibtex_entry(row(url=None))
    assert "url" not in e


def test_非arXiv来源不写eprint():
    """biorxiv / manual 的 id 不是 arXiv 编号，写 eprint 是假的。"""
    assert "eprint" not in row_to_bibtex_entry(row(pid="10.1101/2025.11.14.688412v3",
                                                   source="biorxiv"))
    assert "archivePrefix" not in row_to_bibtex_entry(row(pid="abc123", source="manual"))


def test_meta_json损坏不崩():
    for bad in ["{不是 json", "", None, "[1,2,3]"]:
        e = row_to_bibtex_entry(row(meta=bad))
        assert e.startswith("@"), bad
        assert "author" not in e, f"损坏的 meta 不该产出作者：{bad}"


# ── 取姓：三种 author 格式都要对（复用 core 修好的那条规则）──────

@pytest.mark.parametrize("authors,expect_key", [
    (["Guanzhi Wang", "Yuqi Xie"], "wang2017attention"),
    (["Chirkov", "V.", "Kurvers"], "chirkov2017attention"),
    (["Vaswani, Ashish"], "vaswani2017attention"),
])
def test_三种author格式都取对姓(authors, expect_key):
    e = row_to_bibtex_entry(row(meta={"authors": authors}))
    assert e.split("{", 1)[1].split(",", 1)[0] == expect_key, e


def test_多个作者用and连接():
    e = row_to_bibtex_entry(row(meta={"authors": ["Ashish Vaswani", "Noam Shazeer"]}))
    assert "author = {Ashish Vaswani and Noam Shazeer}," in e


# ── 转义 ────────────────────────────────────────────────────────

def test_标题里的花括号按BibTeX约定转义():
    r"""`\{GPT\}` 是**对的**：BibTeX 里裸 `{}` 是分组，渲染出来会消失。
    外层 `{{…}}` 那对才是大小写保护。判据钉住这个约定。"""
    e = row_to_bibtex_entry(row(title="{GPT} is great"))
    assert "title = {{\\{GPT\\} is great}}," in e


def test_百分号和下划线被转义():
    e = row_to_bibtex_entry(row(title="Deep Learning: 100% & Better"))
    assert r"\%" in e and r"\&" in e


# ── 批量：key 冲突 + 上限 ───────────────────────────────────────

def test_同姓同年同标题加abc后缀():
    out, info = paper_rows_to_bibtex([row(), row(), row()])
    keys = [l.split("{", 1)[1].split(",", 1)[0]
            for l in out.splitlines() if l.startswith("@")]
    assert keys == ["vaswani2017attention", "vaswani2017attentiona",
                    "vaswani2017attentionb"], keys


def test_不同论文的key不冲突():
    a = row(pid="a", title="Attention", meta={"authors": ["Wang"]})
    b = row(pid="b", title="Graph", meta={"authors": ["Xie"]})
    out, _ = paper_rows_to_bibtex([a, b])
    assert "wang2017attention" in out and "xie2017graph" in out


def test_空列表不崩且说清导出了0篇():
    out, info = paper_rows_to_bibtex([])
    assert out.strip() == "", repr(out)
    assert info["count"] == 0


def test_截断时插入显式说明():
    """超上限必须**说清少导了多少**，不能悄悄只给前 N 篇。"""
    rows = [row(pid=f"p{i}", title=f"Paper {i}",
                meta={"authors": [f"Author{i}"]}) for i in range(10)]
    out, info = paper_rows_to_bibtex(rows, cap=4)
    assert info["count"] == 4
    assert info["total"] == 10
    assert info["truncated"] is True
    # ⚠ 断言格式化**之后**的文本：BIBTEX_TRUNCATED_NOTICE 是带 {kept}/{total}
    #   占位符的模板，拿原串去 in 永远不成立。
    expect = BIBTEX_TRUNCATED_NOTICE.format(kept=4, total=10)
    assert expect in out, out
    assert out.lstrip().startswith("%%"), "说明必须在文件最前面"
    assert "10" in expect and "4" in expect, "要说清总共有多少、只导了几篇"


def test_没截断时不插那句说明():
    out, info = paper_rows_to_bibtex([row()], cap=100)
    assert info["truncated"] is False
    assert BIBTEX_TRUNCATED_NOTICE not in out


def test_条数如实等于entry数():
    rows = [row(pid=f"p{i}", title=f"T{i}", meta={"authors": [f"A{i}"]})
            for i in range(5)]
    out, info = paper_rows_to_bibtex(rows)
    n = sum(1 for l in out.splitlines() if l.startswith("@"))
    assert n == info["count"] == 5, (n, info)


# ── 端点 ────────────────────────────────────────────────────────

def test_端点注册了且在列表端点之前():
    """`/api/papers/export.bib` 必须排在 `/api/papers/{paper_id:path}` **前面** ——
    否则会被那条 `:path` 路由吃掉，返回"论文不存在"。"""
    from app.backend import library

    src = (ROOT / "app/backend/library.py").read_text(encoding="utf-8")
    i_export = src.find('"/api/papers/export.bib"')
    i_path = src.find('"/api/papers/{paper_id:path}"')
    assert i_export > 0, "端点没注册"
    assert i_path > 0
    assert i_export < i_path, (
        "export.bib 声明在 {paper_id:path} 之后 ⇒ 永远匹配不到")
    assert hasattr(library, "export_papers_bibtex"), "导出函数没暴露"


def test_导出的key与arXiv在线路径一致():
    """同一篇论文，走库导出与走 arXiv 检索导出，key 必须一样 ——
    否则用户从两条路拿到同一个 bib 文件却对不上。"""
    meta = {"authors": ["Vaswani, Ashish"]}
    entry = row_to_bibtex_entry(row(meta=meta))
    lib_key = entry.split("{", 1)[1].split(",", 1)[0]
    online = _bibtex_key({"authors": meta["authors"],
                          "title": "Attention Is All You Need",
                          "published": "2017-06-12"})
    assert lib_key == online, (lib_key, online)


# ── 端到端：真的 sqlite ──────────────────────────────────────────
#
# ⚠ 这组是用例存在的**唯一理由**（2026-10-02 实测）：
#   上面 32 条全用纯 dict 夹具，全绿；拿真库一跑立刻 IndexError ——
#   `_query_papers` 的投影只有 8 列（id/title/abstract/year/url/source/
#   meta_json/added_at），**没有 venue**，而我的代码按表的列名去取值。
#   纯 dict 夹具永远给得出所有列，所以碰不到。
#   修完 IndexError 又暴露第二个：venue 恒为 None ⇒ 筛 venue=Nature
#   却把 13 篇期刊全导成 `@misc`。
#
# 所以判据必须有一层**真数据库**，而不是只测纯函数。

def _make_db(tmp_path, papers):
    import json

    # ⚠ 2026-10-22（清 F811）：模块级已有 `import sqlite3`（第 25 行），
    #   这里再 import 一次是**完全等价**的重复 ⇒ 删掉函数内这次。
    db = tmp_path / "papers.db"
    # ⚠⚠⚠ **2026-10-23：先删掉可能残留的旧库**。
    #
    #   `CREATE TABLE papers` **不带 `IF NOT EXISTS`** ⇒ 若 `tmp_path` 里已经
    #   有一份旧的 `papers.db` ⇒ `OperationalError: table papers already exists`
    #   ⇒ 异常发生在**测试体内**（`_make_db` 是直接调的，不是 fixture）
    #   ⇒ pytest 把它记成 **FAILED**（不是 ERROR）⇒
    #   ⇒ **报告里长得跟「断言失败」一模一样**。
    #
    #   ⚖⚠ **如实说：根因未确定。** 本轮**实测偶发红过一次**（改完判据后
    #   第一次整文件跑绿、变异跑红、还原再跑**又红**、随后**连跑 10 次全绿**
    #   ⇒ ⇒ 复现不了 ⇒ ⇒ **不能**把「pytest 的 tmp 编号复用」当结论写下来
    #   （那是推测，仓里的规矩是「不把没查清的事写成已修」）。
    #
    #   ⇒ 这里做的只是**把这一类原因排除掉**：让「目录里有旧库」这件事
    #   **不可能**变成 `CREATE TABLE` 撞车 ⇒ 剩下的原因仍待查。
    if db.exists():
        db.unlink()
    conn = sqlite3.connect(str(db))
    conn.execute(
        "CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT, abstract TEXT,"
        " year INTEGER, venue TEXT, url TEXT, pdf_path TEXT,"
        " citation_count INTEGER, source TEXT, added_at TEXT, meta_json TEXT)")
    for p in papers:
        conn.execute(
            "INSERT INTO papers (id,title,abstract,year,venue,url,pdf_path,"
            "citation_count,source,added_at,meta_json) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (p["id"], p.get("title"), p.get("abstract"), p.get("year"),
             p.get("venue"), p.get("url"), None, 0, p.get("source", "arxiv"),
             "2026-01-01", json.dumps(p.get("meta", {}), ensure_ascii=False)))
    conn.commit()
    conn.close()
    return db


def test_端到端_venue决定条目类型(tmp_path, monkeypatch):
    """筛 venue=Nature ⇒ 导出的必须是 @article，而不是 @misc。

    这条判据是 2026-10-02 那个真 bug 的直接产物。
    """
    from app.backend import library

    # ⚠⚠⚠ **2026-10-23：口径变了**（本条以前红的就是这个）。
    #
    #   旧口径（2026-10-02 写这条时）：venue 筛选读
    #     **meta_json.categories.venue** ⇒ 夹具只写 `categories` 就能命中。
    #   新口径（现在）：venue 这一维**不是**按 `categories.venue` 匹配的 ——
    #     `app/backend/library.py:1114` 写得很清楚：那是旧来源
    #     （真库只有 22 篇）⇒ 真相在 **`meta_json.venue_status`**：
    #       {"level": "accepted", "venue": "<原始写法>"}
    #     而且筛选走**反查表**（桶名 → 原始取值集合，
    #     `_venue_filter_sql` / `_venue_raws_by_canon`）⇒ 用**同一把尺子**。
    #
    #   ⇒ 夹具不写 `venue_status` ⇒ 反查表里没有这个桶
    #     ⇒ `_venue_filter_sql` 返回 `1=0`（**刻意**不许「回全库」）
    #     ⇒ 导出 0 条 ⇒ **这条红不是产品坏了，是尺子的口径过期了**。
    #   ⚖ 判定依据：`app/backend/library.py:1118` 确实调了
    #     `_attach_venue_raws`（导出路径 2222 行也调了）⇒ 不是「漏传」。
    db = _make_db(tmp_path, [
        {"id": "2601.00001v1", "title": "Nature Paper", "year": 2026,
         "venue": "Nature", "url": "https://arxiv.org/abs/2601.00001v1",
         "meta": {"authors": ["Guanzhi Wang"],
                  "categories": {"venue": ["Nature"]},
                  "venue_status": {"level": "accepted", "venue": "Nature"}}},
        {"id": "2601.00002v1", "title": "ICLR Paper", "year": 2025,
         "venue": "ICLR 2025", "url": "https://arxiv.org/abs/2601.00002v1",
         "meta": {"authors": ["Yuqi Xie"],
                  "categories": {"venue": ["ICLR 2025"]},
                  "venue_status": {"level": "accepted", "venue": "ICLR 2025"}}},
        {"id": "2601.00003v1", "title": "Preprint", "year": 2026,
         "venue": None, "url": "https://arxiv.org/abs/2601.00003v1",
         "meta": {"authors": ["Chirkov"]}},
    ])
    mp = pytest.MonkeyPatch()
    mp.setenv("PAPERS_DB", str(db))
    try:
        r = library.export_papers_bibtex(venue="Nature")
        assert r["status"] == "ok", r
        assert r["count"] == 1, r["count"]
        assert "@article{" in r["content"], r["content"]
        assert "@misc{" not in r["content"], "筛了 venue=Nature 却导成预印本"
        assert "journal = {Nature}," in r["content"]

        # ⚖ 这四个维度是**精确匹配 frontmatter 的值**（facet 传下来的就是原值）。
        #   ⚖⚠ **2026-10-23 更正**：旧注释写「要传 'ICLR 2025' 而不是 'ICLR'
        #   —— 传前缀是 0 条」⇒ **现在反了** ——
        #   筛选走**反查表**（桶名 → 原始取值集合）⇒ **桶名也能命中**。
        #   `canonical_venue('ICLR 2025')` = 'ICLR'（归一后的桶）⇒
        #   两个值都该命中同一篇 ⇒ 这里把两种写法都钉住。
        r2 = library.export_papers_bibtex(venue="ICLR 2025")
        assert "@inproceedings{" in r2["content"], r2["content"]
        assert "booktitle = {ICLR 2025}," in r2["content"]

        r2b = library.export_papers_bibtex(venue="ICLR")
        assert r2b["count"] == 1, (
            f"归一后的桶名 'ICLR' 命中了 {r2b['count']} 篇（应 1 篇）—— "
            f"反查表要么失效、要么把别的论文也算进来了")
        assert "@inproceedings{" in r2b["content"], r2b["content"]

        r3 = library.export_papers_bibtex()
        assert r3["count"] == 3
        assert r3["content"].count("@misc{") == 1, r3["content"]
    finally:
        mp.undo()


def test_端到端_库缺venue列时降级而不是崩(tmp_path, monkeypatch):
    """老库 / 别的工具建的库可能没有 venue 列。导出要能跑，类型退成 misc。"""
    import json
    # ⚠ 2026-10-22（清 F811）：模块级已有 `import sqlite3`（第 25 行），
    #   这里再 import 一次是**完全等价**的重复 ⇒ 删掉函数内这次。

    from app.backend import library

    db = tmp_path / "old.db"
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT, year INTEGER,"
                 " url TEXT, source TEXT, meta_json TEXT)")
    conn.execute("INSERT INTO papers VALUES (?,?,?,?,?,?)",
                 ("x1", "A Paper", 2024, "https://a.example", "arxiv",
                  json.dumps({"authors": ["Ann Lee"]})))
    conn.commit()
    conn.close()
    mp = pytest.MonkeyPatch()
    mp.setenv("PAPERS_DB", str(db))
    try:
        r = library.export_papers_bibtex()
        assert r["status"] == "ok", r
        assert r["count"] == 1
        assert "@misc{" in r["content"], r["content"]
    finally:
        mp.undo()


def test_端到端_空库不崩且说清0篇(tmp_path, monkeypatch):
    # ⚠ 2026-10-22（清 F811）：模块级已有 `import sqlite3`（第 25 行），
    #   这里再 import 一次是**完全等价**的重复 ⇒ 删掉函数内这次。

    from app.backend import library

    db = tmp_path / "empty.db"
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT)")
    conn.commit()
    conn.close()
    mp = pytest.MonkeyPatch()
    mp.setenv("PAPERS_DB", str(db))
    try:
        r = library.export_papers_bibtex()
        assert r["count"] == 0
        assert r["content"].strip() == ""
    finally:
        mp.undo()
