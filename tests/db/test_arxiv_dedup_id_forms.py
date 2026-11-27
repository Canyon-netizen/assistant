r"""arXiv 去重必须认得库里的**两种 id 形态**（2026-10-07）。

## 缺口是什么

`db/arxiv_source.py::known_arxiv_ids` 原来用 `_VERSIONED_RE` 判
「这条库内 id 是不是 arXiv 论文」，而它是 `^(\d{4}\.\d{4,5})v(\d+)$`
—— **版本号是必需的**。

真库实测（2026-10-07，18142 行 / 2929 篇 arXiv）：

| 形态 | 条数 | `_VERSIONED_RE` | 有正文 |
|---|---:|---|---|
| `2305.16291v1`（带版本、无前缀） | 784 | 收 | ✅ |
| `arxiv:2601.00388`（前缀、无版本） | **2145** | **漏** | ❌ |

去重集合只覆盖 **784 / 2929 = 27%**。划分线**恰好就是「有无正文」那一刀**
—— 换句话说：**凡是缺正文的那批，正好全都是去重认不出的那批。**

## 后果不是理论上的

1. **重复行已经在库里**：真库有 **13 对**同基 id 重复，标题逐字相同
   （`2606.27527v1` 与 `arxiv:2606.27527`，…）。这与 2026-10-01 那次
   事故（`v1` vs `v2`）同族，那次修的是版本号，这次漏的是**前缀**。
2. **用户正要装的 launchd 定时任务是放大器**：每晚重新检索到的任何
   一篇落进这 2145 篇里，`known.get(base)` 就拿不到 ⇒ **再插一行**。

## 修法与它的边界

另起一条宽松正则 `_ARXIV_FORM_RE` 只给本函数用，
**刻意不改** `_VERSIONED_RE` —— 后者同时被 `base_arxiv_id` /
`version_of` 使用，把「版本号可选」塞进去会连带改掉那两处的语义。

⚠ **本笔只堵住「将来不再长」，不清理已有的 13 对。** 合并行要动
`chunks` / `embeddings` / `paper_authors` 的外键，属另一个决定。

| 判据 | 守什么 | 变异 |
|---|---|---|
| K1 | `arxiv:` 前缀形态被认领 | 换回 `_VERSIONED_RE` ⇒ 红 |
| K2 | 无版本号的裸 id 被认领 | 同上 ⇒ 红 |
| K3 | bioRxiv DOI **不得**被认领（负控） | 放宽过头 ⇒ 红 |
| K4 | **下游**：`ingest_arxiv` 认领已有行 ⇒ 更新而不是插新行 | 同 K1 ⇒ 红 |
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from db.arxiv_source import (  # noqa: E402
    base_arxiv_id,
    ingest_arxiv,
    known_arxiv_ids,
)

_ABSTRACT = ("This paper studies reinforcement learning for large language "
             "model agents in multi-agent environments. " * 3)


@pytest.fixture()
def conn(tmp_path) -> sqlite3.Connection:
    from db import connect
    return connect(str(tmp_path / "p.db"))


def _insert(conn, pid, title="T", source="arxiv"):
    conn.execute("INSERT OR IGNORE INTO papers (id, title, abstract, source) "
                 "VALUES (?,?,?,?)", (pid, title, _ABSTRACT, source))
    conn.commit()


def _fresh(pid="2601.00388"):
    """一次新鲜检索的结果 —— 库里的 arXiv 论文都会被 arXiv 返回**不带前缀**的 id。"""
    return [{"arxiv_id": pid, "title": "Refreshed Title", "abstract": _ABSTRACT,
             "authors": ["A"], "published": "2026-01-05T00:00:00Z",
             "categories": ["cs.LG"]}]


# ── K1 / K2：两种形态都要被认领 ──────────────────────────────────
def test_K1_prefixed_id_is_claimed(conn):
    _insert(conn, "arxiv:2601.00388")
    known = known_arxiv_ids(conn)
    assert "2601.00388" in known, (
        f"带前缀的 id 没被认领：{known} ⇒ 拉取时查不到已知，"
        f"同一篇会被**再插一行**")
    assert known["2601.00388"] == "arxiv:2601.00388", known


def test_K2_versionless_bare_id_is_claimed(conn):
    _insert(conn, "2601.00388")
    assert "2601.00388" in known_arxiv_ids(conn), \
        "无版本号的裸 id 没被认领（_VERSIONED_RE 要求 vN）"


def test_K2b_versioned_still_claimed(conn):
    """负向：不能把「收得更宽」做成「收错」—— 带版本的仍要对。"""
    _insert(conn, "2305.16291v1")
    known = known_arxiv_ids(conn)
    assert known.get("2305.16291") == "2305.16291v1", known


# ── K3：非 arXiv 形态不得被认领（负控，必须一直绿）───────────────
@pytest.mark.parametrize("pid", [
    "10.1101/2025.11.14.688412v3",   # bioRxiv DOI
    "10.1101/2025.11.14.688412",
    "dpr_00001",                      # DPR 手工条目
    "Some Manual Entry",
    "",
])
def test_K3_non_arxiv_never_claimed(conn, pid):
    _insert(conn, pid, source="biorxiv" if "1101" in pid else "manual")
    assert known_arxiv_ids(conn) == {}, \
        f"{pid!r} 被 arXiv 链路认领了 ⇒ 拉取会去改一篇非 arXiv 论文"


# ── K4：下游 —— 认领之后是「更新」而不是「插新行」───────────────
def test_K4_pull_updates_prefixed_row_instead_of_inserting(conn):
    """这条才是承重的：K1 只是集合，K4 才是「重复行不再增长」。"""
    _insert(conn, "arxiv:2601.00388", title="Old Title")

    r = ingest_arxiv(conn, _fresh("2601.00388"))

    rows = conn.execute(
        "SELECT id, title FROM papers WHERE source='arxiv'").fetchall()
    assert len(rows) == 1, f"同一篇插了两行：{rows}"
    assert rows[0][0] == "arxiv:2601.00388", f"主键被换掉了：{rows}"
    assert r["papers"] == 0 and r["updated"] == 1, \
        f"没有走更新分支而是走了新增：{r}"
    title = conn.execute("SELECT title FROM papers WHERE id=?",
                         ("arxiv:2601.00388",)).fetchone()[0]
    assert title == "Refreshed Title", f"标题没被刷新：{title}"


def test_K4b_realistic_db_dedup_coverage(conn):
    """按真库的形态比例（784 带版本 / 2145 带前缀）建库，去重必须全覆盖。"""
    rows = [(f"26{i:02d}.{10000 + i}v1", "versioned") for i in range(20)]
    rows += [(f"arxiv:26{i:02d}.{20000 + i}", "prefixed") for i in range(55)]
    for pid, _ in rows:
        _insert(conn, pid)
    known = known_arxiv_ids(conn)
    # ⚠ key 是**基 id**：带前缀的要去前缀，带版本的要去版本。
    #   我第一版只做了 `pid.replace("arxiv:", "")`，于是 `2600.10000v1`
    #   原样去查表 —— 而表里从来没有带版本的 key ⇒ 20 篇假红。
    #   差点读成「去重修复只覆盖了 73%」。
    missing = [pid for pid, _ in rows if base_arxiv_id(pid) not in known]
    assert not missing, \
        f"{len(missing)}/{len(rows)} 篇认不出（去重覆盖率 " \
        f"{100 * (len(rows) - len(missing)) / len(rows):.0f}%）：{missing[:5]}"


# ── K5：建 key 的一侧与查 key 的一侧必须同口径 ────────────────────
@pytest.mark.parametrize("stored", [
    "2305.16291v1",
    "arxiv:2601.00388",
    "arxiv:2501.00001v2",
    "2601.00388",
])
def test_K5_dedup_key_and_lookup_agree(conn, stored):
    """⚠ 承重的一条：**建表用**的函数与**查表用**的函数必须是同一个。

    这个漏洞真实发生过：`known_arxiv_ids` 按宽松形态建 key（不带前缀），
    而 `ingest_arxiv` 用 `base_arxiv_id(新检索到的 id)` 查
    —— 当时 `base_arxiv_id` 不摘前缀，两侧口径不一致，
    于是「表里有 key」却「查不到」，重复行照长不误。

    本条直接断言：对库里每一种形态，
    `known_arxiv_ids` 产出的 key 集合 == `{base_arxiv_id(检索到的形态)}`。
    """
    _insert(conn, stored)
    known = known_arxiv_ids(conn)

    # 模拟一次检索：arXiv 会把前缀写法还回**不带前缀**的形式
    fetched = stored.replace("arxiv:", "")
    key = base_arxiv_id(fetched)
    assert key in known, \
        f"库内存 {stored!r}，但检索到 {fetched!r} 时算出的 key {key!r} " \
        f"查不到 —— 两侧口径不一致，会插重复行"


def test_K5b_prefixed_id_yields_usable_pdf_url():
    """前缀写法不得拼出畸形 URL（那会让 2145 篇全部 404）。"""
    from db.arxiv_source import pdf_url_of
    url = pdf_url_of("arxiv:2601.00388")
    assert url == "https://arxiv.org/pdf/2601.00388", \
        f"URL 里带着前缀 ⇒ 服务器 404：{url}"
    assert "arxiv:" not in url, url


def test_K5c_prefixed_versioned_keeps_version():
    """带前缀**且**带版本号时，版本号不能被前缀吃掉（少一次 302 = 限流压力）。"""
    from db.arxiv_source import pdf_url_of
    assert pdf_url_of("arxiv:2501.00001v2") == \
        "https://arxiv.org/pdf/2501.00001v2", pdf_url_of("arxiv:2501.00001v2")


def test_K5d_non_arxiv_ids_still_pass_through_untouched():
    """摘前缀**不得**波及非 arXiv 形态（这是本函数唯一的排除规则）。"""
    from db.arxiv_source import base_arxiv_id, version_of
    for s in ["10.1101/2025.11.14.688412v3", "dpr_00001", ""]:
        assert base_arxiv_id(s) == s, f"{s!r} 被改写了：{base_arxiv_id(s)!r}"
        assert version_of(s) is None, f"{s!r} 被认出版本号：{version_of(s)}"