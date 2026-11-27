"""benchmarks/harness/corpus.py —— 检索语料的指纹

## 为什么需要它

一份 `rag` / `tools` 模式的基线，**只在它跑的那一刻的论文库上有意义**。
而论文库是会变的（本项目 2026-10-06 一天之内就从 786 篇涨到 2931 篇，
并发会话的爬虫写进去 2145 篇）。

⇒ 不记录指纹的后果不是「数字过时」这么轻：
**`rag` 组和 `bare` 组可能被拿来对比，而两组的检索语料根本不是同一份**。
表格看上去是两组的差异，实际混进了语料变更 —— 而**没有任何地方会提示**。

这与本仓反复治的那族是同一件事：
「两组数在同一个口径下吗」，而答案不会自己暴露。

## 指纹记什么

只记**能检出增删改**的几样，且不记录任何正文内容：

* ``papers`` / ``chunks`` 的**行数**
* ``papers.id`` 全序列的 sha256（有序 ⇒ 对增删敏感）
* ``db`` —— **实际打开的那个库文件路径**（`PAPERS_DB` 可以重定向，
  记路径才能分清「换了库」和「库内容变了」）
* ⚠⚠ **``searchable_papers`` / ``meta_indexed``**（2026-10-06 补）——
  **rag 真正能用到的论文数**，见下面「行数会撒谎」。

⚠ **不记全文内容**：那会让指纹每次读都变成一次全表扫描，
而我们只要能检出增删就够了。

## ⚠⚠ 行数会撒谎：2931 篇里只有 786 篇检索得到

第一版指纹只有 `papers` / `chunks`，2026-10-06 在真库上**实测抓到它在说谎**：

    papers = 2931        ← 标签读起来像「rag 有 2931 篇可用」
    chunks = 46881
    有正文的论文 = 786    ← 实际只有 26.8% 能被检索到
    papers_fts 行数 = 786 ← 而标题/摘要那条腿**同样是旧的**

用 9 篇「无正文块」的论文做探针（拿标题里的方法名去检索自己）：
**只有 1 篇能召回自己，8 篇召不回** —— 其中一篇是
`arxiv:2610.06243`（RoSA: Rotational Sparse Adaptation），
明明在库里，`retrieve()` 返回的却是别的论文。

⇒ `papers=2931` 这个数字放进基线里，读的人会以为
「这组 rag 是在 2931 篇的语料上跑的」。**标签写着它能做什么，
而实际做不到 —— 比没有这条标签更糟。**

所以现在指纹额外记：

* ``searchable_papers`` —— `count(DISTINCT paper_id) FROM chunks`，
  **正文腿真正能召回的论文数**
* ``meta_indexed`` —— `papers_fts` 的行数，**标题/摘要腿的覆盖数**
  （这张表可能是旧的；它不代表「有元数据」，只代表「索引里有」）

⚠ ``papers_fts`` 可能是**虚拟表**（内容挂在 `papers` 上），
所以它可能 `COUNT(*)` 出来是 0 而**检索仍然完全正常** ——
`count=0` 必须渲染成 ``meta_indexed=?``（**不知道**），
绝不能渲染成 ``meta_indexed=0``（「没索引」）。见 `_meta_count()`。
"""
from __future__ import annotations

import hashlib
import os
import sqlite3
from pathlib import Path
from typing import Any, Dict, Optional

# 拿不到库时的取值。⚠ 必须是「不知道」而不是 0/空 ——
#   「库里 0 篇论文」和「没读到库」是两件事，混起来会让人以为库空了。
UNKNOWN = "unknown"


def _resolve_db_path() -> Optional[Path]:
    """实际使用的库文件；找不到就返回 None。"""
    env = os.environ.get("PAPERS_DB")
    if env:
        p = Path(env)
        return p if p.exists() else None
    try:
        from core.paths import data_root
        p = Path(data_root()) / "papers.db"
        return p if p.exists() else None
    except Exception:
        return None


def _meta_count(conn: sqlite3.Connection) -> Optional[int]:
    """`papers_fts` 的行数。读不到时返回 ``None``（**不知道**），不是 0。

    ⚠⚠ 关键坑：`papers_fts` 可能是 FTS5 **虚拟表**，内容挂在
      `papers_fts_data` 上。对虚拟表 `SELECT COUNT(*)` 会走一遍全表扫描，
      在老 SQLite 上可能直接抛 `OperationalError`。

    而「读不到」有两种截然不同的含义，必须分开：
      * 表**不存在**（老库没重建过这条腿）⇒ 确实没索引 ⇒ ``None``
      * 表**是虚拟表**、`COUNT(*)` 返回 0，但**检索完全正常** ⇒ 0 是假的

    ⇒ 只有确定是「表不存在」才给 ``None``；
      虚拟表返回 0 时给 ``0`` 会让读者以为标题腿是空的
      （而它其实工作正常），那是同一族的反向造假。
      虚拟表统一给 ``None`` + `meta_fts_virtual=True` 标记。
    """
    try:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE name='papers_fts'"
        ).fetchone()
    except Exception:
        return None
    if rows is None:
        return None                      # 表不存在 = 确实没这条腿
    try:
        sql = conn.execute(
            "SELECT sql FROM sqlite_master WHERE name='papers_fts'"
        ).fetchone()[0] or ""
    except Exception:
        sql = ""
    if "VIRTUAL" in sql.upper():         # 虚拟表 ⇒ COUNT(*) 不可信
        return None
    try:
        return int(conn.execute("SELECT COUNT(*) FROM papers_fts").fetchone()[0])
    except Exception:
        return None


def _searchable_papers(conn: sqlite3.Connection) -> Optional[int]:
    """**正文腿**能召回的论文数（有正文块）。

    ⚠ 必须 DISTINCT：`chunks` 里同一篇论文有很多块，
      `COUNT(*)` 出来是块数（真库 46881），不是论文数（786）。
      那两个数字差 60 倍，放进标签里就是又一次「标签说谎」。

    ⚠⚠⚠ **2026-10-07 更正：这个数不是「rag 能用的论文数」**，
      旧 docstring 写的是「这才是 rag 真正能用的论文数」——**那句话是错的**。

      它是从「有正文块」这个**代理**推出来的，而该代理只在
      **摘要全空**时等价于「能检索」。摘要回填之后就不等价了，
      而且是**反向**：真库实测

          papers=18142 · 有正文块 799（4.4%）· 有摘要 18133
          「有摘要 或 有正文块」= 18134（**99.96%**）

      ⇒ 拿 799 当「rag 能用的论文数」，是把 22.7 倍的覆盖面
        **低报**成 4.4%。真去检索「只有摘要、没有正文块」的论文，
        实测 2/2 都能召回自己且排 top-1（2026-10-07，
        `arxiv:2607.14416` / `arxiv:2603.10211`）。

      ⇒ 语义**刻意保持不变**（仍是正文腿），因为 `same_corpus()`
        拿它判「索引退化」，改了语义会让旧基线与新基线不可比
        （同名不同义 ⇒ 比出来的差是假的）。
        真正的整体可检索数是新增的 `retrievable_papers`。
    """
    try:
        return int(conn.execute(
            "SELECT COUNT(DISTINCT paper_id) FROM chunks"
        ).fetchone()[0])
    except Exception:
        return None


def _has_column(conn: sqlite3.Connection, table: str, column: str) -> bool:
    try:
        return any(r[1] == column
                   for r in conn.execute("PRAGMA table_info(%s)" % table))
    except Exception:
        return False


def _has_table(conn: sqlite3.Connection, table: str) -> bool:
    try:
        return conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name=? LIMIT 1", (table,)
        ).fetchone() is not None
    except Exception:
        return False


def _abstract_papers(conn: sqlite3.Connection) -> Optional[int]:
    """有非空摘要的论文数 —— **标题/摘要腿**能交出载荷的范围。

    ⚠ 只看「有没有」，不看 `papers_fts` 索引建没建 ——
      那一条腿是独立的（`meta_indexed`），两件事不能混。

    ⚠⚠ 「没有 `abstract` 列」**不等于**「没有摘要」（2026-10-07 实测）：
      真库上同时存在 `abstract` 与 `meta_json` 两个摘要来源，
      其中 823 篇的 `meta_json` 里也含摘要内容。
      ⇒ 只在**两处都没有**时，才敢断定「这个 schema 里没有摘要」
        （那时 0 是**推断出来的事实**，不是「不知道」）；
        只缺 `abstract` 列时给 ``None`` —— 因为摘要可能藏在 `meta_json`。
    """
    if not _has_column(conn, "papers", "abstract"):
        if _has_column(conn, "papers", "meta_json"):
            return None          # 摘要可能藏在 meta_json ⇒ 不知道
        return 0                 # 这个 schema 里没地方存摘要 ⇒ 确实 0
    try:
        return int(conn.execute(
            "SELECT COUNT(*) FROM papers "
            "WHERE COALESCE(TRIM(abstract), '') != ''"
        ).fetchone()[0])
    except Exception:
        return None


def _retrievable_papers(conn: sqlite3.Connection) -> Optional[int]:
    """**检索真正能碰到**的论文数 = 有摘要 **或** 有正文块。

    ⚠ 这是「读的人以为的那个可检索数」，口径与
      `app/backend/library.py::_unsearchable_papers` 的**补集**一致：
      那里把「既没摘要也没块」定义为**搜不到」。

    ⚠ 读不到时给 ``None``，**不给 0** —— 与同文件其它字段同一纪律。
      「这个 schema 里两处都没地方存摘要」除外：那时正文腿**就是**
      全部可检索的，答案可算（不是编的）。
    """
    if not _has_column(conn, "papers", "abstract"):
        if _has_column(conn, "papers", "meta_json"):
            return None          # 摘要可能藏在 meta_json ⇒ 不知道
        # ⚠ 没有 chunks 表时 `_searchable_papers` 返回 None ——
        #   「一条正文腿都读不到」和「一条正文都没有」不同，前者要报不知道。
        return _searchable_papers(conn)
    try:
        sql = ("SELECT COUNT(*) FROM papers p "
               "WHERE COALESCE(TRIM(p.abstract), '') != ''")
        if _has_table(conn, "chunks"):
            sql += (" OR EXISTS (SELECT 1 FROM chunks c "
                    "WHERE c.paper_id = p.id)")
        return int(conn.execute(sql).fetchone()[0])
    except Exception:
        return None


def corpus_fingerprint() -> Dict[str, Any]:
    """检索语料的指纹。**任何一步失败都返回「不知道」，绝不编数字。**

    返回形如::

        {"db": "/…/papers.db", "papers": 2931, "chunks": 46881,
         "searchable_papers": 786, "abstract_papers": 2931,
         "retrievable_papers": 2931, "meta_indexed": 786,
         "ids_sha256": "a1b2…", "status": "ok"}

    ``status`` 取值：
      * ``ok``      —— 真读到了
      * ``no_db``   —— 库里没有这个文件
      * ``error``   —— 读失败（message 里带原因）

    ⚠⚠ **三个「能检索几篇」的口径，别混用**（2026-10-07 实测后拆开）：

      ==================  ==========================================
      ``papers``          库里有几篇（**不是**能检索几篇）
      ``searchable_papers``  **正文腿**：有正文块 ⇒ 能召回全文
      ``abstract_papers``    **摘要腿**：有摘要 ⇒ 能交出元数据载荷
      ``retrievable_papers`` **整体**：上面两条腿的并集
      ==================  ==========================================

      旧 docstring 写「``searchable_papers`` 才是 rag 真正能用的论文数」
      —— **那句话是错的**，见 `_searchable_papers` 的更正：
      它只是正文腿，真库上它比真实值低报 22.7 倍。

      ⚠ `retrievable_papers` 读不到时给 ``None``，**不给 0**
        （「一条都检索不到」与「读不到这个数」是两件事）。
    """
    path = _resolve_db_path()
    if path is None:
        return {"db": "", "papers": None, "chunks": None,
                "searchable_papers": None, "abstract_papers": None,
                "retrievable_papers": None, "meta_indexed": None,
                "ids_sha256": "", "status": "no_db"}

    try:
        # ⚠ 必须 `mode=ro` + `query_only`：**本函数只该读**。
        #   它会在每一条评测记录里被调用，绝不能成为写入路径。
        conn = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
        try:
            conn.execute("PRAGMA query_only=ON")
            n_papers = conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
            h = hashlib.sha256()
            for (pid,) in conn.execute("SELECT id FROM papers ORDER BY id"):
                h.update(str(pid).encode("utf-8"))
                h.update(b"\x00")
        finally:
            conn.close()
    except Exception as e:
        return {"db": str(path), "papers": None, "chunks": None,
                "searchable_papers": None, "abstract_papers": None,
                "retrievable_papers": None, "meta_indexed": None,
                "ids_sha256": "", "status": "error",
                "message": "%s: %s" % (type(e).__name__, e)}

    # ⚠⚠⚠ **正文腿 / 摘要腿的四个数字**
    #   （块数 / 正文腿论文数 / 有摘要论文数 / 整体可检索数 / 标题腿行数）
    #   单独再连一次，而不是并进上面那个 try。
    #
    #   判据 `test_unknown_searchable_count_is_not_zero` 抓到的：
    #   一份**没有 chunks 表**的库（极老或建到一半的库）会让整块抛异常，
    #   于是 status=error、`corpus_label()` 只打 `corpus=error` ——
    #   而「库里有论文、但一条正文都检索不到」这条**最关键的信息整条消失**。
    #   （第一版修的时候只把后两个字段挪出来了，`chunks` 行数还留在里面 ——
    #     判据立刻把它抓了出来：**局部降级要做全**。）
    #
    #   ⚠⚠ 2026-10-07 同样纪律应用到新加的两个字段：
    #     它们与旧的三个在**同一个 try** 里，任何一个读不到
    #     ⇒ 五个一起置 None，**不出现「有的降级有的没降级」**。
    #
    #   ⇒ 局部读不到就是局部降级：论文数与 id 指纹照常读，
    #     只把这五个字段置 None。判据要求此时 `status` 仍是 `ok`。
    n_chunks = n_searchable = n_meta = None
    n_abstract = n_retrievable = None
    try:
        conn = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
        try:
            conn.execute("PRAGMA query_only=ON")
            try:
                n_chunks = conn.execute(
                    "SELECT COUNT(*) FROM chunks").fetchone()[0]
            except Exception:
                n_chunks = None
            n_searchable = _searchable_papers(conn)
            n_meta = _meta_count(conn)
            # ⚠ 这两个也各自兜底：老库可能**没有 abstract 列**
            #   （`test_…nochunk` 那条 fixture 就是这种库）。
            #   让它们抛出去会把上面三个已经读到的数字一起带下水。
            n_abstract = _abstract_papers(conn)
            n_retrievable = _retrievable_papers(conn)
        finally:
            conn.close()
    except Exception:
        n_chunks = n_searchable = n_meta = None
        n_abstract = n_retrievable = None

    out = {"db": str(path), "papers": n_papers, "chunks": n_chunks,
           "searchable_papers": n_searchable,
           "abstract_papers": n_abstract,
           "retrievable_papers": n_retrievable,
           "meta_indexed": n_meta,
           "ids_sha256": h.hexdigest()[:16], "status": "ok"}
    # ⚠⚠ 百分比**按名字走**（2026-10-07 更正）。
    #   `coverage` 这个名字说的是「可检索覆盖面」，所以它必须是
    #   `retrievable / papers`。原来它算的是 `n_searchable / n_papers`
    #   —— 正文腿 —— 于是 `_fmt_cov` 把它挂到 retrievable 上时，
    #   真库上打出的是 `retrievable=18134(4.4%)`：
    #   **分子分母都对，比值错**（那是全文覆盖率，不是可检索覆盖率）。
    #   ⇒ 代理错误连百分比一起传下去了，这是它最隐蔽的一形态。
    #   ⇒ 正文腿自己的百分比另存 `body_coverage`，两个数各归各的。
    #
    #   仍然只在「有缺口」时才加（满覆盖不打这个键）——
    #   `test_full_coverage_adds_no_coverage_key` 钉的就是这条。
    if isinstance(n_retrievable, int) and n_papers > 0 and n_retrievable < n_papers:
        out["coverage"] = _pct(n_retrievable, n_papers)
    if isinstance(n_searchable, int) and n_papers > 0 and n_searchable < n_papers:
        out["body_coverage"] = _pct(n_searchable, n_papers)
    return out


def corpus_scope_line(fp: Dict[str, Any]) -> str:
    """给报告脚本用的一行「语料规模」文案。**两条腿必须分开报。**

    ⚠ 这段文案原来在两个脚本里各抄了一份：

        "语料指纹 %s · %s 篇 / %s 块 · 可检索 %s 篇"
                                             ↑ 取 `searchable_papers`

    那个「可检索」是**正文腿** ⇒ 真库上打出「可检索 799 篇」，
    而实际检索能碰到 18134 篇（见 `_searchable_papers` 的更正）。
    两处抄两份还有个附加问题：改一处忘了另一处，
    两边就会开始互相矛盾。

    ⇒ 现在：整体数与全文数**都打**，各自读不到就打 `?`，
      **绝不拿一条腿顶替另一条**（老指纹没有 `retrievable_papers`
      时这里就是 `?`，不是 799）。
    """
    def _n(key):
        v = fp.get(key)
        return "?" if v is None else v

    retr = fp.get("retrievable_papers")
    if isinstance(retr, int) and isinstance(fp.get("papers"), int) \
            and fp["papers"] > 0:
        retr_txt = "%s 篇（%.1f%%）" % (retr, _pct(retr, fp["papers"]))
    elif "retrievable_papers" not in fp:
        retr_txt = "? 篇（这份指纹没有该口径，2026-10-07 才加）"
    else:
        retr_txt = "? 篇"
    return ("%s 篇 / %s 块 · 整体可检索 %s · 全文腿 %s 篇"
            % (_n("papers"), _n("chunks"), retr_txt, _n("searchable_papers")))


def _pct(n: int, total: int) -> float:
    """百分比，但**不许把「差一点满」四舍五入成满**。

    ⚠⚠ 真库踩过：18134/18142 = 99.9556% ⇒ ``round(..., 1)`` = **100.0**。
      于是标签打出 ``retrievable=18134(100.0%)``，
      而同一行后面就写着 ``body=799(4.4%)`` ——
      读的人看到「可检索 100%」会以为**没有缺口**，
      恰恰是这个键**只在该有缺口时才出现**（见上面的 if）。
      ⇒ 一个四舍五入把「有缺口」渲染成「没缺口」，与
        「读不到渲染成 0」是同一族，只是方向相反。

    ⇒ 未满时封顶 99.9；真的满了才给 100.0。
    """
    pct = 100.0 * n / total
    if pct >= 100.0:
        return 100.0
    return min(round(pct, 1), 99.9)


def corpus_label(fp: Dict[str, Any]) -> str:
    """一行可读的指纹摘要，嵌进评测记录。

    例：``papers=2931 searchable=786(26.8%) meta=786 chunks=46881 8f3a…@papers.db``
    ⚠ 「读不到」时给 ``corpus=unknown``，**不编数字**。

    ⚠⚠⚠ **2026-10-07 把 ``searchable=`` 改名成 ``body=``**，
      并新增 ``retrievable=`` / ``abstract=``。

      原来打的是 ``searchable=799(4.4%)``。token 叫 searchable（可检索），
      读的人**必然**理解成「只有 4.4% 的论文能检索到」——
      而实测是 **99.96%**（见 `retrievable_papers`）。

      根因不是笔误，是 `searchable_papers` 这个**字段本身就是正文腿**，
      名字说的却是整体。⇒ 改名让 token 与语义对齐，
      并把真正的整体数用 `retrievable=` 打出来。

      ⚠ 老记录里存着带 `searchable=` 的标签字符串，那些**不重写**
        （那是历史测量结果，不是可改的显示层）。
        缺新字段的记录**不打**新 token —— 与原纪律一致：
        没有这个口径就不打，不打 `?` 去冒充存在。
    """
    if not fp or fp.get("status") != "ok":
        return "corpus=%s" % (fp.get("status", UNKNOWN) if fp else UNKNOWN)
    parts = ["papers=%s" % fp.get("papers")]
    # ⚠ 缺 `retrievable_papers`（老记录 / 中间版本）时**不打这一段**，
    #   也不打 `retrievable=?` 去冒充存在 —— 老记录就是没有这个口径。
    #   ⇒ 此时 `body=` 仍然打：那个口径老记录里有，只是名字改了。
    if "retrievable_papers" in fp:
        parts.append("retrievable=%s" % _fmt_cov(fp, "retrievable_papers"))
    if "searchable_papers" in fp:
        parts.append("body=%s" % _fmt_cov(fp, "searchable_papers",
                                          "body_coverage"))
    if "abstract_papers" in fp:
        parts.append("abstract=%s" % (fp.get("abstract_papers")
                                      if fp.get("abstract_papers") is not None
                                      else "?"))
    if "meta_indexed" in fp:
        parts.append("meta=%s" % (fp.get("meta_indexed")
                                  if fp.get("meta_indexed") is not None
                                  else "?"))
    parts.append("chunks=%s" % fp.get("chunks"))
    return "corpus=%s %s@%s" % (
        " ".join(parts), fp.get("ids_sha256"), Path(fp["db"]).name)


def _fmt_cov(fp: Dict[str, Any], key: str = "retrievable_papers",
             cov_key: str = "coverage") -> str:
    """覆盖率一栏的可读形式。

    ⚠ 读不到（``None``）时给 ``?``，**绝不给 0** ——
      「一条都检索不到」与「读不到这个数」是两件事。

    ⚠⚠⚠ **百分比必须和它自己的分子配对**（2026-10-07 踩过）。
      原来只有一个 ``coverage`` 键，它是拿**正文腿**算的，
      却挂到了**整体**那一栏上 ⇒ 真库上打出
      ``retrievable=18134(4.4%)``：分子分母各自成立，
      **比值错**，而且越是被误解的那一栏越显得可信。
      ⇒ 现在每栏带自己的 cov_key：整体用 ``coverage``，
        正文腿用 ``body_coverage``。宁可两个数都打，也不共用一个。
    """
    s = fp.get(key)
    if s is None:
        return "?"
    cov = fp.get(cov_key)
    if isinstance(cov, (int, float)):
        return "%s(%s%%)" % (s, cov)
    return str(s)


def corpus_readable(fp: Dict[str, Any]) -> bool:
    """两份基线的语料是不是同一份。**判据/报告该用它，而不是只比均分。**"""
    if not fp or not isinstance(fp, dict):
        return False
    if fp.get("status") != "ok":
        return False
    return bool(fp.get("ids_sha256"))


def same_corpus(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    """两份指纹是不是**同一份可检索语料**。判「能否横向比」该用它。

    ⚠⚠ 为什么不能只比 ``ids_sha256``（2026-10-06 实测出来的）：
      ``papers`` 一样而 ``chunks`` 变了，``rag`` 组分数会变而指纹**完全相同**。

      这个形态在真库上**真实发生过**：并发会话写了 2145 篇只有标题的论文，
      `papers` 从 786 涨到 2931，而 `papers_fts` 还停在 786 行 ——
      **标题/摘要那条腿是旧的**，那些论文检索不到。
      只比论文 id 的话，看不出「检索覆盖面变了」。

    ⇒ 三个维度都要比：
      · ``ids_sha256``      —— 库里有哪些论文（增删）
      · ``searchable_papers`` —— **正文腿**能碰到几篇（**索引退化**）
      · ``chunks``          —— 正文腿的体量（重建/瘦身）

    ⚠⚠ **刻意不把 ``retrievable_papers`` 加进比对**（2026-10-07）：
      这个字段 2026-10-07 才加，老基线里**没有**它。拿它比对会让
      每一条老基线都判「不是同一份语料」——
      那是一个**由字段加法制造出来的假退化**。
      ⇒ 摘要腿退化改由 `abstract_papers` 的**缺失**体现（缺失即降级），
        真正的跨版本比较仍只依赖既有三个字段。

    ⚠ 任一侧**读不到**（``None``）⇒ **判 False**。
      「不知道」绝不能当成「一样」—— 那正是本文件一路在治的事。
    """
    if not corpus_readable(a) or not corpus_readable(b):
        return False
    for key in ("ids_sha256", "searchable_papers", "chunks"):
        va, vb = a.get(key), b.get(key)
        if va is None or vb is None:
            return False
        if va != vb:
            return False
    return True


def corpus_degraded(fp: Dict[str, Any]) -> Optional[str]:
    """这份语料的检索覆盖有缺口吗？给一句话说明，**没有就返回 None**。

    ⚠ 不是「库是不是空的」—— 而是「**检索真正能碰到几篇**」。

    ⚠⚠⚠ **2026-10-07 修正一处说反的结论**。原来这句话是：

        「库里有 N 篇论文，但只有 s 篇（x%）有正文块能检索到；
          其余 N−s 篇检索不到 —— rag 的覆盖面就是这个 x%」

    **「其余篇数检索不到」是假的，而它当时是真库形态**
    （18142 篇里 17335 篇只有摘要、没有正文块）。
    实测那批论文**能召回**：`arxiv:2607.14416`、
    `arxiv:2603.10211` 用摘要里的词去搜自己，2/2 命中且排 top-1。

    根因：把**正文腿**当成了整体覆盖面。摘要腿能独立交出载荷
    （`indexer/search.py::_fts_meta` 的 `meta_only` 通道），
    两腿是**并集**关系。

    ⇒ 现在按 `retrievable_papers`（并集）判缺口，
      并把「全文覆盖只有 x%」作为**另一件事**单独说出来 ——
      它是真的（能引全文的确实只有那几篇），但它是**全文**口径，
      不是可检索口径。

    ⚠ 老指纹没有 `retrievable_papers` ⇒ **不说那句假话**，
      退回只报正文腿（并明说这是正文腿口径）。

    ⚠ **读不到就说读不到**（返回说明字符串），不返回 None ——
      None 的含义是「没有缺口」，那是**正面断言**。
    """
    if not fp or fp.get("status") != "ok":
        return "语料指纹读不到（status=%s）：这组基线不能横向比较" % (
            fp.get("status", UNKNOWN) if fp else UNKNOWN)
    total = fp.get("papers")
    body = fp.get("searchable_papers")
    retr = fp.get("retrievable_papers")
    if not isinstance(total, int) or total <= 0:
        return None

    parts = []
    if isinstance(retr, int):
        if retr < total:
            parts.append("库里有 %d 篇论文，检索能碰到 %d 篇（%.1f%%）；"
                         "其余 %d 篇既没摘要也没正文块，确实搜不到"
                         % (total, retr, 100.0 * retr / total, total - retr))
    elif "retrievable_papers" not in fp:
        # ⚠ 老指纹：没有这个字段 ⇒ **不编**整体覆盖面，只说正文腿。
        parts.append("⚠ 这份指纹没有「整体可检索数」（2026-10-07 才加），"
                     "无法判断摘要腿的覆盖面")

    if isinstance(body, int) and body < total:
        parts.append("⚠ 其中只有 %d 篇（%.1f%%）有正文块 —— "
                     "**能引全文**的只有这些（这是全文口径，不是可检索口径）"
                     % (body, 100.0 * body / total))
    elif body is None:
        parts.append("⚠ 正文腿的论文数读不到（status 仍是 ok，说明是局部降级）")

    if not parts:
        return None
    return "；".join(parts) + "。"