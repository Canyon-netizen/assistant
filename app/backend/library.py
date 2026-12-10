"""app.backend.library — 论文库 HTTP 接口（列表 / 检索 / 统计 / 详情 / 全文 / 删除）。

背景
----
这个 App **从来没有论文库 API**：全量扫描后端 112 条路由，`/api/papers` 这类
端点一个都没有，只有 `POST /onboarding/import` 与 `POST /onboarding/index` 两个
一次性入口。`memory_store/papers.db` 的 schema（FTS5 全文索引 + 向量表 + 外键级联）
其实早就写好了，只是没有任何读路径。本模块补的就是这条读路径（写路径由
`scripts/papers/ingest_dpr.py` / `db/dpr_source.py` 负责，本模块只读 + 一条 DELETE）。

路由
----
    GET    /api/papers                    列表 / 检索 + facets
    GET    /api/papers/stats              统计（库不存在时也返回 200）
    GET    /api/papers/{paper_id:path}    详情
    GET    /api/papers/{paper_id:path}/fulltext   全文（可按 section 切片）
    DELETE /api/papers/{paper_id:path}    删除（不可逆，见下方警告）

四条设计约束（都是这个项目的硬要求，不是可选项）
------------------------------------------------
1. **降级优先**（CLAUDE.md 明确要求）：DB 文件不存在 / 文件是随机字节 / 老版本
   schema 缺列，一个都不能变成 500。整个面板必须还能渲染出"还没导入"或
   "库坏了"，而不是变成一个报错页。所有降级都在响应里显式说明原因
   （`degraded` / `degraded_reason`），不静默假装是空库。
2. **正文检索必须走 FTS5，不能 `LIKE '%q%'`**。`chunks_fts` 用 unicode61 分词，
   中文按字索引；查询侧必须构造出与索引侧**完全一致**的分段，否则中文查询静默
   命中 0 条（实测：库侧 `注 意 力`，查询侧写 `注意力` → 0 命中；写成
   `"注 意 力"` → 命中）。构造方式见下面「为什么不复用 PaperRetriever」。
3. **论文 id 里可能有斜杠**。bioRxiv 的 id 就是 DOI 形如
   `10.1101/2025.11.14.688412v3`（`db/dpr_source.paper_id_of` 专门为它写过
   解析分支，实测 1153 篇里有 2 篇）。所以路径参数一律用 `{paper_id:path}`，
   并且**注册顺序**必须是 stats → fulltext → detail：`:path` 是贪婪匹配，
   `/api/papers/{paper_id}/fulltext` 若晚于 detail 注册会被整条吞进 paper_id。
4. **零鉴权**。本 App 没有登录、没有会话、所有端点都在 localhost 裸奔，
   `DELETE /api/papers/{id}` 因此是**无鉴权的破坏性接口**。本模块不自行加鉴权
   （那会与 App 现有形态冲突，且不是我的判断范围），但风险写在这里，见
   `delete_paper()` 的 docstring。

安全
----
论文 id 来自 URL，**全部走参数化查询**（`?` 占位符），模块内不存在任何
f-string 拼接 SQL 的地方；FTS 的 MATCH 表达式也只由
`indexer.search._fts_query` 从 `[A-Za-z0-9_-]+` 与 CJK 字符流里挑词生成，
引号/运算符进不来。
"""
from __future__ import annotations

import copy
import json
import math
import os
import re
import sqlite3
import sys
import threading
import time
import urllib.parse
from datetime import datetime
from pathlib import Path
from typing import (Any, Dict, Iterable, List, Literal, Optional, Sequence, Set, Tuple,
                    Union)

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from fastapi.responses import FileResponse, JSONResponse

# ⚠⚠ 2026-10-20：`chunks_fts` 有两种**形状**（普通 / external content），
# 删索引 / 取命中词都得按形状走 ⇒ 统一走 `db.fts_shape` 的助手。
from db.fts_shape import fts_delete_paper, fts_probe_phrases  # noqa: E402

# 检索表达式构造：必须与索引侧（indexer/search.cjk_segment）用同一套分段，
# 这里直接 import 而不是自己抄一份，见模块 docstring 的「为什么不复用 PaperRetriever」。
from indexer.search import (  # noqa: PLC2701
    PaperRetriever,
    _fts_query,
    _fts_query_bridged,
    _fts_query_phrase,
    # ⚠⚠ 2026-10-22（清 F811）：原先这里还 import 了 `cjk_segment`，
    #   但本文件里**唯一**用它的地方是 `_hit_terms_from_phrases()`，
    #   而那里的**函数内**导入才是活的那一份（见该函数 2026-10-20 的注释：
    #   模块级那一份当时还没提交，跟着走会踩到「这笔提交单独 checkout 就
    #   NameError」—— 2026-10-20 实测踩过）。
    #   ⇒ 模块级这份在本文件里**没有任何调用点**，却会遮蔽函数内那份
    #   ⇒ 删掉它，行为**完全不变**（活的那份一直就是函数内那份）。
    # ⚠ 面板那个健康探针的超时**必须**等于检索侧的超时 ——
    #   探针比查询宽松就会在用户等不到时报「正常」，比查询苛刻就会在
    #   查询其实能用时报「故障」。两种都是拿与用户经历无关的数当结论。
    #   ⇒ 这里 import 检索那一侧的常量，不在本文件再抄一个 15。
    EMBED_QUERY_TIMEOUT,
    is_word_level_or,
    resolve_embed_url,
    # ⚠ 向量腿的状态判定**不在这里实现** —— 与
    #   `PaperRetriever.index_status()` 共用同一个函数。
    #   2026-10-07 实测：两边各写一遍 `rows > 0 ⇒ ok`，
    #   修了一边之后同一个库在面板上显示 partial、在 /health 上显示 ok。
    vector_leg_state,
    zh_query_unsearchable,
)
from core.sections import (MARKDOWN_HEADING_RE,  # noqa: E402
                            is_plausible_section_name,
                            # ⚠⚠ 2026-10-19：面板检索的「只留正文」过滤**直接用这一份**。
                            #   另写一份 SQL 版判据实测**多杀 312 块真文**
                            #   （'Preferences' / '2. A response that uses the exact
                            #   reference' —— 'Preference' 里含 'eference'）。
                            is_reference_section)
from core.chunk_quality import (  # noqa: E402
    CITATION_PREFILTER_GLOB, KIND_BODY, classify_chunk, is_unquotable,
    looks_like_citation, strip_extraction_marks)
# ⚖⚠ 2026-10-21：「发表 venue」这一维的**归一判据**住在 `core/venue_canon.py`
#   （**唯一一份**）—— 同一个会议的多种写法（`ICML 2026 (PMLR v306)` / `ICML`）
#   必须并成**一个桶**，否则「点 ICML 只拿到 309 篇」而桶名就叫 ICML。
#   ⚖ facet 与筛选**共用这一份** ⇒ 桶与筛选不可能分家。
from core.venue_canon import canonical_venue  # noqa: E402
from core import papertext  # noqa: E402  抽取件读时清洗（剥水印/合行/断词）
from core import pull_state  # noqa: E402  「哪个库是当前库」+ 拉取状态判据
from core import directions  # noqa: E402  一次排名复用同一份 active 方向快照
# ⚠⚠ 2026-10-23：「库族在磁盘上到底占了多少」的**唯一一份口径** ——
#   它认快照、算占用、给保留策略（`core/snapshots.py`）
#   ⇒ 面板的「空间占用」那一行、CLI 的回收命令、迁移脚本的保留策略
#   **读同一份** ⇒ 不可能分家。
from core import snapshots as _snapshots  # noqa: E402
# ⚠⚠ 2026-10-19：「研究相关名次」的公式**不在本文件另写一份** ——
#   它与 `scripts/papers/score_papers.py`（CLI 打分榜）共用 `core/research_rank.py`
#   那**唯一一份**定义。
#   ⚖ 抄一份必然漂移（本项目记过不止一次「同一个概念散在两处」的真实事故）。
from core.research_rank import (  # noqa: E402
    BASIS_AXIS,
    BASIS_AXIS_LABEL,
    BODY_FULLTEXT_MIN_CHUNKS,
    MENTION_DISCOUNT,
    W_BASIS,
    W_TAG,
    W_VENUE,
    basis_from_body_grade,
    body_grade_of,
    mention_directions,
    rank_source,
    research_focus_labels,
    research_focus_queries,
    score_paper,
)

# ── 常量 ──

DEFAULT_LIMIT = 20
MAX_LIMIT = 100
#: 全文最长返回字符数。实测 DPR 全文 txt 可达 600KB，直接返回会把响应撑爆；
#: 截断时 `truncated=true`，不静默丢内容。
MAX_FULLTEXT_CHARS = 200_000

#: 命中块正文最多返回多少字符。卡片上一段能读的正文用不了 1 万字，
#: 而正文是 KB 级字段 ⇒ 截断（`truncated=true`）而不是整段塞进响应。
_HIT_TEXT_CHARS = 1200
#: 「最佳命中不是正文」时，往前后找可读上下文的块数范围。
_HIT_CTX_SPAN = 2

#: `sort=interest` 时 SQL 取回的行数上界。语义排序在 Python 里做，
#: 必须一次把候选行拿齐再切页，否则分页会乱。取 10 万是因为真库
#: 18741 篇仍有余量，而 sqlite 的 LIMIT 上界取更大也没有额外好处。
_INTEREST_FETCH_ALL = 100_000

VALID_SORTS = ("date", "relevance", "score", "title", "interest", "research")

#: `meta_json` 里这些键拼出来的 category 维度（DPR frontmatter 的 categories 结构）
CATEGORY_KEYS = ("task", "method", "type", "venue")

#: 可**按维度精确筛选**的四个维度，及其对外的查询参数名。
#:
#: `type` 在 HTTP 查询串里改名成 `ptype`（`type` 语义太泛，容易和别的撞）。
#: 实测这四个维度的规模：method 45 个值（agent 287 / llm 186 / rl 165 /
#: distillation 107 / ppo 51 / fine-tuning 24 …）、task 19 个（rl 241 /
#: mas 212 / multi-agent 183 …）、type 7 个（empirical 647 / analysis 83 /
#: benchmark 43 / theoretical 43 / survey 12 …）、venue 4 个
#: （Nature 13 / Science 7 …）。
#:
#: 为什么不继续把它们混在一个 `category` facet 里：`agent` 同时出现在
#: task 和 method，篇数差 20 倍（10 vs 287），混在一起点它等于抛硬币；
#: 而 Nature（期刊）和 cot（提示方法）并列，压根不在同一个语义轴上。
CATS_DIMS = ("venue", "ptype", "task", "method")
#: 查询参数名 → meta_json 里 `categories` 下的真实键
CAT_PARAM_TO_KEY = {"venue": "venue", "ptype": "type", "task": "task",
                    "method": "method"}

# markdown 小节标题。**同一份正则**现在住在 core.sections：
# 仓库里曾有三份「小节标题长什么样」的判定（这里 / indexer/chunker /
# skills/paper_summarizer），各自演化，中文支持只补到了其中一份。
# 正则逐字相同，行为零变化。
#
# ⚠ 只有 `## ` 这一路走这里。`_section_slice` 还要「到同级或更高级标题为止」
#   的**层级**语义，而 core.sections 是平铺的（无父子），
#   所以只换正则、不换实现 —— 层级判断仍在本文件里。
_SEC_HEAD_RE = MARKDOWN_HEADING_RE


# ── 降级信封 ──


class _Degraded(Exception):
    """内部信号：这个库不可用，按降级返回，绝不当成异常冒到 500。

    ## 为什么多一个 `kind`

    ⚠⚠ 2026-10-03：前端对**所有**降级原因渲染同一句补救
       「库文件在磁盘上，但 sqlite 打不开或 schema 对不上。修好文件
        （或换个 PAPERS_DB 指向正常库）后点重试」
    而本类抛出的原因**至少有 7 种，彼此互斥**：文件不存在 / 读不出 /
    schema 坏 / 缺 `chunks_fts` 索引表 / 缺 `papers` 表 / 查询失败…

    ⇒ 典型后果（真库可复现）：`chunks_fts` 缺失时，后端如实说
      「库里有论文但没有 chunks_fts 全文索引表」，紧接着前端却说
      「sqlite 打不开或 schema 对不上」⇒ **把「缺一张索引表」说成
      「库文件坏了」**，用户会去修一个根本没坏的数据库文件，
      而点「重试」不会有任何变化。

    ⇒ 根因是**错误加工逻辑挂在渲染点上，而不是挂在「知道原因的那一侧」**。
      修法不是在前端猜，而是**让知道原因的后端把补救一起给出**。
      `kind` 就是这个契约；前端**没有对应 kind 时必须什么都不说**，
      绝不能退回一句笼统的猜测。
    """

    def __init__(self, reason: str, kind: str = "unknown",
                 remedy: str = "") -> None:
        super().__init__(reason)
        self.reason = reason
        # 稳定的小写标识，前端拿它选补救文案。
        self.kind = str(kind or "unknown")
        # 后端**知道**的补救。空串 = 「这一种我给不出可靠的下一步」，
        # 前端此时应只显示原因，不给任何指令。
        self.remedy = str(remedy or "")


# `_Degraded` 的 kind 取值表。前端 `papers.js` 有一份同名映射，
# 改这边必须同步改那边（判据 `test_degraded_remedy_honesty.py` 钉住）。
DEGRADED_KINDS = (
    "no_db",        # 文件不存在
    "unreadable",   # 存在但打不开
    "bad_schema",   # 读不出 schema / 列不对
    "no_fts",       # 库是好的，只是缺全文索引表
    "no_papers",    # 库里没有 papers 表
    "query_failed", # 查询本身炸了
)


# ── 连接与能力探测 ──


def db_path() -> Path:
    """论文库路径。优先级：`PAPERS_DB` 环境变量 > `data_root()/papers.db`。

    **每次请求都重新解析**（不在 import 时定死），这样测试用环境变量指临时库、
    打包态 frozen 时走 `core.paths` 的用户数据目录，都是同一套代码路径。

    ⚖⚠ **2026-10-21 第十七轮：规则搬到 `core/pull_state.current_db_path()`** ——
      这条「哪个库是当前库」的规则原先在本文件里写了一份，
      `scripts/papers/doctor_papers.py` 又按 `core.paths` 推了**另一份**
      ⇒ ⇒ **面板看的库与体检看的库可能不是同一个** ⇒
      「这份拉取记录说的是不是这个库」这种判断就没有统一的口径。
      ⇒ 现在**两边都走那一份**。
    """
    return Path(pull_state.current_db_path())


def _connect(path: Path) -> sqlite3.Connection:
    """连库。文件不存在/不是合法 SQLite → 抛 `_Degraded`。

    **为什么不用 `mode=ro` 的 URI 只读连接**（实测踩过）：`db/schema.sql` 第 1 行
    就是 `PRAGMA journal_mode = WAL`，WAL 库要以只读方式打开，前提是同目录的
    `-shm` / `-wal` 旁文件已经存在且可写（要靠它们建共享内存索引）。真实的
    12MB 论文库在只拷 `.db`（没有 -shm）的机器上，`mode=ro` 直接
    `OperationalError: unable to open database file`——整个论文库面板会降级成
    "库坏了"，而库其实好着。所以这里用普通连接：读路径不写，语义上的只读靠
    SQL 本身保证（全模块只有 DELETE 一个写语句）。
    """
    if not path.is_file():
        raise _Degraded("论文库文件不存在（尚未导入或路径不对）",
                         kind="no_db",
                         remedy="点右上角「导入 PDF」，或用「配置」里的库路径指向已导入的 papers.db。")
    conn = None
    try:
        conn = sqlite3.connect(str(path), timeout=60.0)
        conn.execute("PRAGMA busy_timeout = 60000")
        conn.row_factory = sqlite3.Row
        # 数字字符串与 JSON 数字共用解析，不能用 SQLite CAST 把坏值变成 0 分。
        conn.create_function("assistant_score", 1, _score_from_json, deterministic=True)
        conn.create_function("assistant_score_group", 1, _score_group_from_json, deterministic=True)
        # ⚠⚠ 2026-10-19：面板检索的「只留正文」过滤。
        #   参考文献条目整段都是「作者+标题+年份+会议」⇒ 天然富含检索词
        #   ⇒ BM25 给它极高分。实测真库面板 FTS 腿「每篇的最佳命中块」里
        #   **22.1% 是参考文献条目**（每 5 篇就有 1 篇给用户看一条文献清单）。
        #   ⇒ 注册成 UDF，让 SQL 直接调用**规范判据那一份**
        #   （`core/sections.py::is_reference_section`），
        #   而不是在这里再抄一份 SQL 版（实测多杀 312 块真文）。
        conn.create_function("assistant_ref_section", 1, is_reference_section,
                             deterministic=True)
        # ⚠⚠ 2026-10-20：面板检索的「只留正文」过滤**只看小节名是不够的**。
        #   实测真库面板 60 条命中里 **7 条（11.7%）**正文是参考文献条目 ——
        #   因为参考文献挂在**别的小节**下面（References 标题没被认出来 ⇒
        #   整段文献列表继承上一节的名字；或文献列表被切成「每条一个标题」
        #   ⇒ 小节名是被引论文的标题）。
        #   ⇒ 再注册一个**内容侧**判据（`core/chunk_quality.py::looks_like_citation`）。
        #   ⚖ 预筛（GLOB）放在 SQL 里 ⇒ 只有 5.7% 的行会进 Python
        #   （实测最重那条查询 0.123 s → 0.215 s，Δ+0.092 s）。
        conn.create_function("assistant_cite", 1, looks_like_citation,
                             deterministic=True)
        # 级联删除靠这个开关（per-connection，删的时候必须重开）
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
    except sqlite3.DatabaseError as e:
        if conn is not None:
            try:
                conn.close()
            except (sqlite3.Error, OSError):
                pass
        raise _Degraded("论文库打不开（%s：%s）" % (type(e).__name__, e),
                         kind="unreadable") from e
    except Exception:
        if conn is not None:
            try:
                conn.close()
            except (sqlite3.Error, OSError):
                pass
        raise
    return conn


def _tables(conn: sqlite3.Connection) -> Set[str]:
    try:
        return {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
    except sqlite3.DatabaseError as e:
        raise _Degraded("读取 schema 失败（%s）" % type(e).__name__,
                         kind="bad_schema") from e


def _columns(conn: sqlite3.Connection, table: str) -> Set[str]:
    """列名集合；表不存在返回空集（老库降级用）。"""
    if table not in _tables(conn):
        return set()
    try:
        return {r[1] for r in conn.execute("PRAGMA table_info(%s)" % table)}
    except sqlite3.DatabaseError as e:
        raise _Degraded("读取 %s 列信息失败（%s）" % (table, type(e).__name__)) from e


def _has_json1() -> bool:
    """sqlite 是否带 JSON1（`json_extract` / `json_each`）。缺了就走 LIKE 降级。"""
    global _JSON1
    if _JSON1 is None:
        try:
            conn = sqlite3.connect(":memory:")
            conn.execute("SELECT json_valid('{}')").fetchone()
            conn.close()
            _JSON1 = True
        except sqlite3.Error:
            _JSON1 = False
    return _JSON1


_JSON1: Optional[bool] = None


# ── meta_json 解析 ──


def _meta_of(row: sqlite3.Row, cols: Set[str]) -> Dict[str, Any]:
    """反序列化 meta_json；坏 JSON / 缺列都退化成空 dict（单篇脏数据不拖垮整页）。"""
    if "meta_json" not in cols:
        return {}
    try:
        raw = row["meta_json"] if "meta_json" in row.keys() else None
    except (IndexError, KeyError):
        return {}
    if not raw or not isinstance(raw, str):
        return {}
    try:
        data = json.loads(raw)
    except (ValueError, TypeError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def _dpr_txt(meta: Dict[str, Any]) -> str:
    """这篇论文的全文文件在哪，**优先用应用自带的本地副本**。

    ⚠ 2026-10-02 真库实测（837 篇 / 51958 块）改的顺序。原来只读 `dpr_txt`，
      而 `meta_json` 里其实有**两个**键指向同一份内容（实测 md5 相同）：

          dpr_txt   = /Users/zhourui/code/daily-paper-reader/docs/papers/...
                      ← 仓库外的**另一个项目**，文件名还带 URL slug
          local_txt = /Users/zhourui/code/assistant/memory_store/papers/
                      2607.17560v1.txt
                      ← `local_papers_root()` 底下，应用自带的副本

      834/834 篇两个键都在、两个文件都在、内容一致，而只读 `dpr_txt`
      等于**全文功能完全寄生在那个兄弟项目上**：把它删掉、换台机器、
      或者装成 .app（`data_root()` 变成 `~/Library/Application Support/…`），
      834 篇英文原文在界面上一起消失，而磁盘上明明有一模一样的文件。

    三级解析，每级都先看「文件此刻真的存在」：
      ① `local_txt` 原路径 → ② `dpr_txt` 原路径（老库只有这个键）
      ③ 前两者都失效时，按**文件名**回到 `<data_root>/papers/` 找 ——
         meta 里存的是绝对路径（实测 834/834 全是），换机必然全失效，
         但源文件本身是跟着库走的。

    名字沿用 `_dpr_txt` 是为了不动既有调用方与测试；语义已不是「DPR 的 txt」。
    """
    if not isinstance(meta, dict):
        return ""
    raw = [(meta.get(k) or "") for k in ("local_txt", "dpr_txt")]
    raw = [str(v).strip() for v in raw if isinstance(v, (str, os.PathLike))]
    for p in raw:
        if p and os.path.isfile(p):
            return p
    if not raw:
        return ""
    try:
        from db.dpr_source import local_papers_root
        root = local_papers_root()
    except Exception:      # 拿不到数据目录就如实说没有，不猜
        return ""
    for p in raw:
        cand = root / os.path.basename(p)
        if cand.is_file():
            return str(cand)
    return ""


# 抓取残骸的判据：正文（非空白字符）少于这个数 ⇒ 文件在，但没有论文内容。
# 取 1000 是因为真库里最短的一篇完整论文也有上万字符，
# 而残骸实测是 208 字节（见 _txt_is_stub 的实测记录），两者差两个数量级。
_TXT_STUB_MIN_CHARS = 1000
# 落在 [_STUB_MIN_CHARS, 2000) 这个「说不准」的区间才真去读文件头，
# 避免为一页 100 篇论文各读几 KB（os.path.getsize 是纯 stat，很便宜）。
_TXT_STUB_HEAD_BYTES = 8192


def _txt_is_stub(path: str) -> bool:
    """这个 .txt 是不是「抓取残骸」——文件在，但没有论文正文。

    ## 实测（2026-10-02，真库只读核验）

    `memory_store/papers/2607.29613v1.txt` 只有 **208 字节**，全文是抓取器
    自己留下的告警：

        Title:
        URL Source: https://arxiv.org/pdf/2607.29613v1
        Published Time: Mon, 03 Aug 2026 01:13:52 GMT
        Warning: This page maybe not yet fully loaded, consider explicitly
                 specify a timeout.
        Markdown Content:

    `os.path.isfile()` 对它为真 ⇒ `_has_fulltext()` 返回 True ⇒
    界面上「看全文」按钮出现，点进去头部写「全文（208 字符）」，
    正文是那句英文告警。**这是把「读不到」说成「这篇很短」**，
    而且界面上零提示 —— 用户会以为这篇论文就这点内容。

    该篇在 `chunks` 里其实有正文（2 块 / 2499 字），也就是说
    **有可用的内容被一个空壳文件挡住了**。

    ## 判据为什么要「先看大小再读头」

    列表一次返回上百篇，每篇判一次残骸。若每篇都 read()，
    单是 1.1MB 的那几篇就够卡一下。所以先用 `getsize` 把绝大多数
    明显够大的文件直接判成「不是残骸」（一次 stat），
    只对大小落在 [_TXT_STUB_MIN_CHARS, 2000) 的少数文件才真去读。
    """
    try:
        size = os.path.getsize(path)
    except OSError:
        return True                     # 读不到大小 = 当作不可用，别假装有
    if size >= _TXT_STUB_MIN_CHARS * 2:
        return False                    # 足够大，不可能是残骸（不读它）
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            head = fh.read(_TXT_STUB_HEAD_BYTES)
    except OSError:
        return True
    marker = "Markdown Content:"
    if marker in head:
        head = head.split(marker, 1)[1]
    return len("".join(head.split())) < _TXT_STUB_MIN_CHARS


def _has_fulltext(meta: Dict[str, Any]) -> bool:
    """全文是否**真的可读**：meta 里记了 .txt 路径，该文件此刻存在，
    **且它不是抓取残骸**。

    只判 meta 非空是不够的——`db/dpr_source.iter_unique_papers` 的注释记着
    实测有"208 字节的抓取失败残骸"，路径在但文件是空壳。
    这一条在 2026-10-02 单独加 `_txt_is_stub()`：原来它会把残骸判成
    「有全文」，让用户点进去读一篇抓取器的英文报错。
    """
    p = _dpr_txt(meta)
    return bool(p) and os.path.isfile(p) and not _txt_is_stub(p)


def _chunk_counts(conn, paper_ids: Sequence[str]) -> Optional[Dict[str, int]]:
    """批量统计每篇的块数。查询不可用时返回 None。"""
    ids = [p for p in dict.fromkeys(p for p in paper_ids if p)]
    if not ids:
        return {}
    try:
        rows = conn.execute(
            "SELECT paper_id, COUNT(*) FROM chunks WHERE paper_id IN (%s) "
            "GROUP BY paper_id" % ",".join("?" * len(ids)), ids).fetchall()
    except sqlite3.DatabaseError:
        return None
    return {str(r[0]): int(r[1] or 0) for r in rows}


def _body_grades(conn, paper_ids: Sequence[str]
                 ) -> Optional[Dict[str, str]]:
    """一批论文各自的「**正文档**」档位（`body` / `abstract_only` / `none`）。

    ## ⚖⚠ 返回值的三种含义（⛔ 别混）

    · `None` ⇒ **量不到**（`chunks` 表读不了）⇒ 名次那一轴给 `unknown`
      （权重 0，理由里如实说「量不到块数」）。
      ⛔ **不是**「这批论文都没有正文」—— 那是把「量不到」说成 0。
    · `{}`   ⇒ 量到了，这批论文**一个块都没有**（⇒ 全是 `none`）。
    · dict   ⇒ 每篇一条。

    ⚖ 档位判定在 `core.research_rank.body_grade_of`（**只有一份**）：
    名次那一轴与卡片徽章必须**同源**，否则同一张卡片上会出现
    「徽章说只有摘要、名次说读过正文」。

    ⚖⚠ **分批 IN(900)**：一次 IN(18,962) 会撞 SQLite 的变量上限
    （`SQLITE_MAX_VARIABLE_NUMBER`）⇒ 报错还是「静默少算一批」取决于版本。
    """
    ids = [p for p in dict.fromkeys(p for p in paper_ids if p)]
    if not ids:
        return {}
    out: Dict[str, str] = {}
    try:
        for i in range(0, len(ids), 900):
            batch = ids[i:i + 900]
            rows = conn.execute(
                "SELECT paper_id, COUNT(*) FROM chunks WHERE paper_id IN (%s) "
                "GROUP BY paper_id" % ",".join("?" * len(batch)), batch
            ).fetchall()
            for r in rows:
                out[str(r[0])] = body_grade_of(int(r[1] or 0))
    except sqlite3.DatabaseError:
        return None
    return out


def _body_grade_counts(conn, n_papers: int) -> Optional[Dict[str, int]]:
    """全库「正文档」三档各有多少**篇**（`body` / `abstract_only` / `none`）。

    ## 为什么统计行需要这个数（2026-10-21 第十九轮实测）

    统计行原来只有 `with_fulltext`（数的是**本机磁盘上的 .txt 抽取件**），
    而卡片徽章说的是「读了正文 / 只有摘要」（数的是**库里有多少块**）
    ⇒ 两句话在**同一块屏幕上**互相打架：

    | 口径 | 数的是 | 副本实测（18,962 篇） |
    |---|---|---|
    | `with_fulltext` | 本机可读的 .txt 文件 | **0**（这台机器没有抽取件） |
    | `body_grade` | 库里的块数（≥4 块算读过正文） | 读了正文 **15,963** / 只有摘要 **2,999** |

    ⇒ 「0 篇有全文」与 15,963 张「读了正文」的卡片**放在一起就是自相矛盾**
    （两句话各自都真，但读者只会记住打架的那一对）。

    ⚖⚠ **上面那几个数是 2026-10-21 第十九轮的**当时**实测，已经过期**
    （正文回填一直在跑）⇒ ⇒ **当前值**用 `scripts/probes/probe_body_coverage.py` 量
    ⇒ ⇒ ⛔ **别抄这里的数**，⛔ 引用前重跑那个探针。

    ⚖ 档位判定走 `core.research_rank.body_grade_of`（**只有一份**）
      ⇒ 这一行与徽章说的是**同一件事**，不可能再分家。
    ⚖⚠ **「量不到」不许折成 0**（`None` ⇒ 前端显示「—」）：
      没有 chunks 表 ⇒ 量不到块数 ⇒ 不是「一篇都没有正文」。

    ⚖ 实测代价（副本 · 1,091,555 块）：**0.04 s**
      ⇒ 比 `stats()` 里那趟逐篇 stat .txt（1.4 s）便宜一个数量级。
    """
    if n_papers <= 0:
        return {"body": 0, "abstract_only": 0, "none": 0}
    try:
        rows = conn.execute(
            "SELECT paper_id, COUNT(*) FROM chunks GROUP BY paper_id").fetchall()
    except sqlite3.DatabaseError:
        return None                     # 量不到 ⇒ None（⛔ 不是 0）
    out: Dict[str, int] = {"body": 0, "abstract_only": 0, "none": 0}
    have = 0
    for r in rows:
        have += 1
        out[body_grade_of(int(r[1] or 0))] += 1
    # 一个块都没有的篇 ⇒ `none`（库里没有正文，不是「量不到」）
    out["none"] += max(0, n_papers - have)
    return out


def _vector_counts(conn, paper_ids: Sequence[str]) -> Optional[Dict[str, Dict[str, int]]]:
    """按当页的论文和小节聚合向量覆盖，再按 D31 的判据区分缺口。

    ## 这条查询必须按 `paper_id` 限定

    生产库的 `embeddings.chunk_id` 是主键，可按块查向量。按页限定后，
    只需从 `idx_chunks_paper` 取当页的块，无需遍历全库。

    ⚖ 实测（真库 6.10 GB / 1,091,452 块 / 962,199 向量）：

    | 查询 | 代价 |
    |---|---:|
    | **按当页 20 篇限定**（原版按篇聚合） | **0.1–0.2 ms** |
    | 全库向量缺口（`/api/papers/debts` 那条） | 256.8 ms |
    | 全库 `embeddings` 按 model 取 chunk_id | 246.5 ms |

    `/api/papers` 在面板每次刷新时调用，因此这里按当页聚合。

    ## 返回值的三种含义（⛔ 别混）

    · `None`  ⇒ **量不到**（查询失败）⇒ 界面写「量不到」，
      ⛔ **不是 0**（一条向量都没有 vs 测不到，是两件事）。
    · `{}`   ⇒ 量到了，但这些论文**没有块**。
    · dict  ⇒ 每个有块的论文一条记录。
    """
    ids = [p for p in dict.fromkeys(p for p in paper_ids if p)]
    if not ids:
        return {}
    try:
        rows = conn.execute(
            "SELECT c.paper_id, c.section, COUNT(*) AS n_chunks, "
            "COUNT(e.chunk_id) AS n_vec "
            "FROM chunks c LEFT JOIN embeddings e ON e.chunk_id = c.id "
            "WHERE c.paper_id IN (%s) GROUP BY c.paper_id, c.section"
            % ",".join("?" * len(ids)), ids).fetchall()
    except sqlite3.DatabaseError:
        # ⚠ 表缺 / 查询失败 ⇒ **量不到**（None），⛔ 不是 0、也不是空 dict
        #   （空 dict 会被读成「量到了，这批论文没有块」⇒ 那是编了一个结论）。
        return None
    out: Dict[str, Dict[str, int]] = {}
    for paper_id, section, n_chunks, n_vec in rows:
        counts = out.setdefault(str(paper_id), {
            "chunks": 0, "vectors": 0,
            "fillable_missing": 0, "unfillable_missing": 0,
            "semantic_chunks": 0, "semantic_vectors": 0,
        })
        counts["chunks"] += n_chunks
        counts["vectors"] += n_vec
        if is_reference_section(section):
            counts["unfillable_missing"] += n_chunks - n_vec
        else:
            counts["fillable_missing"] += n_chunks - n_vec
            counts["semantic_chunks"] += n_chunks
            counts["semantic_vectors"] += n_vec
    return out


#: 列表接口与欠账面板共用的向量状态。
#:
#: ⚖⚠ **为什么要有这一份**（2026-10-22 实测）：卡片徽章早就按五态显示
#:   （`ok` / `partial` / `none` / `empty` / `missing`），而欠账面板只给一个
#:   「缺 N 块 / M 篇」的总数 ⇒ 用户**分不出**「329 篇一条向量都没有」
#:   与「10,267 篇缺一部分」⇒ 这两件事的**后果完全不同**
#:   （前者完全召不回，后者只召不回一部分）⇒ ⇒ 欠账那一行必须**分档**。
VECTOR_STATES = ("ok", "partial", "none", "empty")


def _vector_state_of(n_chunks: int, n_vec: int) -> str:
    """一篇论文的向量状态（**档位判定的唯一一份**）。

    ⚖ 四态（`missing` = 「量不到」不在这里判 —— 那是「表读不到」，由调用方给）：

    | state | 含义 |
    |---|---|
    | `ok` | 块块有向量 |
    | `partial` | 部分块缺 |
    | `none` | 一条向量都没有（但它有块） |
    | `empty` | 这篇**没有正文块** ⇒ 无从谈向量（⛔ 不是「缺向量」） |

    列表接口（`_vector_payload`）与欠账面板（`debts()`）共用这份总块数口径。
    """
    n_chunks = int(n_chunks or 0)
    n_vec = int(n_vec or 0)
    if n_chunks <= 0:
        return "empty"
    if n_vec >= n_chunks:
        return "ok"
    if n_vec <= 0:
        return "none"
    return "partial"


def _vector_payload(vec: Optional[Dict[str, Dict[str, int]]],
                    paper_id: str) -> Dict[str, Any]:
    """一篇论文的向量状态（五态 + 口径）。

    ⚠ 口径写在**这里**（`what`）⇒ 前端不许自己数、不许自己编说法。
    ⚖ 五态：

    | state | 含义 |
    |---|---|
    | `ok` | 块块有向量 |
    | `partial` | 部分块缺 |
    | `none` | 一条向量都没有 |
    | `empty` | 这篇**没有正文块** ⇒ 无从谈向量（⛔ 不是「缺向量」） |
    | `missing` | **量不到**（表读不了）⇒ 数字给 `None` |

    ⚖ `state` 用 `_vector_state_of` 按总块数判定，与欠账面板对账。
    `semantic_ok` 表示正文的向量覆盖是否完整，供卡片决定是否告警。
    """
    if vec is None:
        return {"state": "missing", "chunks": None, "vectors": None,
                "missing": None, "fillable_missing": None, "unfillable_missing": None,
                "semantic_ok": False,
                "what": "向量状态量不到（库里的 chunks / embeddings 表读不了）"}
    info = vec.get(str(paper_id)) or {}
    n_chunks = int(info.get("chunks") or 0)
    n_vec = int(info.get("vectors") or 0)
    n_missing = max(0, n_chunks - n_vec)
    fillable_missing = info.get("fillable_missing", 0)
    unfillable_missing = info.get("unfillable_missing", 0)
    semantic_chunks = info.get("semantic_chunks", 0)
    semantic_ok = semantic_chunks > 0 and fillable_missing == 0
    state = _vector_state_of(n_chunks, n_vec)
    if state == "empty":
        what = "这篇没有正文块，无从谈向量"
    elif state == "ok":
        what = "这篇的 %d 块都有向量，概念级检索能覆盖它" % n_chunks
    elif state == "none":
        what = "这篇的 %d 块一条向量都没有，概念级检索完全召不回它" % n_chunks
    elif semantic_ok and unfillable_missing > 0:
        what = ("这篇的正文块（%d 块）已全部生成向量，概念级检索可完整覆盖；"
                "另有 %d 块参考文献段按策略跳过，不影响检索"
                % (semantic_chunks, unfillable_missing))
    elif fillable_missing > 0 and unfillable_missing > 0:
        what = ("这篇正文缺 %d 块向量，概念级检索召不回这些正文块。"
                "另有 %d 块参考文献段按策略跳过"
                % (fillable_missing, unfillable_missing))
    else:
        what = ("这篇 %d 块里有 %d 块没有向量，"
                "这 %d 块概念级检索召不回（聊天那条路）"
                % (n_chunks, n_missing, n_missing))
    return {"state": state, "chunks": n_chunks, "vectors": n_vec,
            "missing": n_missing, "what": what, "fillable_missing": fillable_missing,
            "unfillable_missing": unfillable_missing, "semantic_ok": semantic_ok}


def _categories_of(meta: Dict[str, Any]) -> List[str]:
    """task/method/type/venue 四个维度合并成一个去重列表（保持出现顺序）。"""
    cats = meta.get("categories")
    out: List[str] = []
    if isinstance(cats, dict):
        for key in CATEGORY_KEYS:
            vals = cats.get(key)
            if isinstance(vals, list):
                out.extend(str(v).strip() for v in vals if str(v).strip())
            elif isinstance(vals, str) and vals.strip():
                out.append(vals.strip())
    elif isinstance(cats, list):
        out.extend(str(v).strip() for v in cats if str(v).strip())
    seen: Set[str] = set()
    uniq = []
    for c in out:
        if c not in seen:
            seen.add(c)
            uniq.append(c)
    return uniq


def _score_of(meta: Dict[str, Any]) -> Optional[float]:
    v = meta.get("score")
    if isinstance(v, bool) or v is None:
        return None
    try:
        number = float(v)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError, OverflowError):
        return None


#: `score` 的两种历史量纲（实测真库 786 篇全非空，两种都有）。
#: ⚠ 这不是「格式不同」而是**分制不同** ⇒ 数值不可比。
#:   `ratio`  : 0-1（356 篇，DPR 知识卡的评测分）
#:   `ten`    : 1-10（430 篇）
#:   `unknown`: 不在任何已知区间（含负数 / >10 / **恰好 1.0**）—— 不猜
#:
#: ⚠⚠ 为什么边界是**开区间**（2026-10-06 真库实测，不是拍脑袋）
#:   两档在真库里分得很开：`ratio` 实测 [0, 1.0]、`ten` 实测 [6.0, 10.0]，
#:   中间 (1, 6) 一个值都没有。
#:   而**恰好等于 1.0 的有 2 篇**（`2607.17560v1` / `2607.21120v1`，
#:   都存成字符串 `'1.0'`）—— 它们卡在两档的交界上。
#:
#:   逐条查过能当判别证据的字段，**全都分不开**：
#:     存储类型  : 356 篇 ratio + 430 篇 ten **全是 str** ⇒ 不分
#:     `source`  : ratio = 354 arxiv + 2 biorxiv，ten = 430 arxiv ⇒ 重叠
#:     `dpr_source`: 同上，重叠
#:     meta 键集 : 两档 `set(m)` **完全相同**（21 个键）⇒ 无区分字段
#:
#:   而 1.0 在两档里含义**相反**：0-1 分制是满分，十分制是最差分。
#:   判成 ratio 就是在编一个量纲，且编的方向是「把最差说成完美」。
#:   ⇒ 边界值一律 `unknown`，两档都取开区间。
_SCORE_SCALES = ("ratio", "ten", "unknown")


def _score_scale_of(meta: Dict[str, Any]) -> str:
    """判 `score` 属于哪一档量纲。**判不出就说 unknown，不猜。**"""
    v = _score_of(meta)
    if v is None:
        return "unknown"
    # ⚠ 两处比较都刻意是**开区间**：恰好 1.0 无法判档（见上方实测）。
    if 0.0 <= v < 1.0:
        return "ratio"
    if 1.0 < v <= 10.0:
        return "ten"
    return "unknown"


def _score_from_json(raw: Any) -> Optional[float]:
    """SQL 回调和列表卡片用同一评分解析，坏 JSON 不让整页查询失败。"""
    try:
        meta = json.loads(raw)
        return _score_of(meta) if isinstance(meta, dict) else None
    except (TypeError, ValueError, RecursionError):
        return None


def _score_group_from_json(raw: Any) -> int:
    value = _score_from_json(raw)
    if value is None:
        return 3
    return {"ratio": 0, "ten": 1, "unknown": 2}[_score_scale_of({"score": value})]


_score_coverage_cache: Dict[str, Any] = {"payloads": {}, "lock": threading.Lock()}


def _db_fingerprint(path: Path) -> Tuple[Any, ...]:
    """库文件及 WAL 边车的轻量磁盘指纹（用于只读统计缓存自动失效）。

    任意 SQLite 写入都会改写主库 header 变更计数/mtime（rollback 模式）或
    `-wal` 的 mtime/size（WAL 模式），删库重建会改 `st_ino` ⇒ 写库后立刻失效，
    高并发只读时 100% 命中同一键。
    """
    try:
        real = os.path.realpath(str(path))
    except OSError:
        real = str(path)

    def _stat_part(p: str) -> Optional[Tuple[int, int, int]]:
        try:
            st = os.stat(p)
            return (int(st.st_ino), int(st.st_mtime_ns), int(st.st_size))
        except OSError:
            return None

    main_stat = _stat_part(real)
    wal_stat = _stat_part(real + "-wal")
    # 空的 0 字节 -wal 不含任何未合并帧（只读打开/关闭 WAL 库会反复创建并删除空 -wal），
    # 与无 -wal 状态等价；归一为 None 避免只读连接打开期间误失配缓存。
    if wal_stat is not None and wal_stat[2] == 0:
        wal_stat = None
    change_ctr: Optional[bytes] = None
    if main_stat is not None and main_stat[2] >= 28:
        try:
            with open(real, "rb") as fh:
                fh.seek(24)
                change_ctr = fh.read(4)
        except OSError:
            change_ctr = None
    return (real, main_stat, wal_stat, change_ctr)


def _score_coverage(conn: sqlite3.Connection, cols: Set[str],
                    path: Optional[Path] = None) -> Optional[Dict[str, int]]:
    """全库有限评分覆盖率；缺列或统计失败是未知，不填 0。

    传入 `path` 时按库文件指纹缓存（任意写库即自动失效），
    避免 `sort=score` 翻页或并发请求反复全表 `json.loads`。
    """
    if "meta_json" not in cols:
        return None
    bucket: Optional[str] = None
    fp: Optional[Tuple[Any, ...]] = None
    if path is not None:
        fp = _db_fingerprint(path)
        bucket = str(fp[0])
        hit = _score_coverage_cache["payloads"].get(bucket)
        if hit is not None and hit[0] == fp:
            return dict(hit[1])
    try:
        row = conn.execute("SELECT COUNT(*), COUNT(assistant_score(meta_json)) FROM papers").fetchone()
        cov = {"total": int(row[0]), "scored": int(row[1])}
    except sqlite3.Error:
        return None
    if bucket is not None and fp is not None and path is not None:
        if _db_fingerprint(path) == fp:
            with _score_coverage_cache["lock"]:
                _score_coverage_cache["payloads"][bucket] = (fp, dict(cov))
    return cov


#: DPR 知识卡的字段标签（`db/dpr_source._CARD_FIELDS` 的 (键, 标签)）。
#: `chunk_source` 把它们拼成 "标签\n值" 的块进 chunk 文本，但 `ingest_dpr`
#: 的 meta_json **只抄了 tldr**，motivation/method/result/conclusion 四项没落库。
#: 要让详情端点给出真实内容（而不是四个空串），只能从 chunk 文本里按标签切回来。
_CARD_LABELS = {
    "TLDR": "tldr",
    "研究动机": "motivation",
    "方法": "method",
    "结果": "result",
    "结论": "conclusion",
}
_CARD_KEYS = ("tldr", "motivation", "method", "result", "conclusion")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _card_fields(meta: Dict[str, Any], card_text: str) -> Dict[str, str]:
    """从卡片文本切出五个字段（tldr / motivation / method / result / conclusion）。

    优先读 meta_json（未来 ingest 若补抄了这些键就直接命中）；读不到再按
    `TLDR / 研究动机 / 方法 / 结果 / 结论` 的独立标签行切分——这正是
    `db/dpr_source.chunk_source` 写进索引的形状。

    一处必要的收尾：`chunk_source` 的最后一段是**作者原文英文摘要**（无标签），
    按"标签块"切分时它会粘进最后一个字段（结论）。所以对最后一个字段，
    在遇到第一段不含中日韩字符的空行分段处截断。这是针对当前 ingest 形状的
    约定，**不是通用解析器**；若将来卡片正文里混入整段纯英文，会被一并切掉。
    """
    out = {k: str(meta.get(k) or "").strip() for k in _CARD_KEYS}
    if all(out[k] for k in ("motivation", "method", "result", "conclusion")):
        return out
    if not card_text:
        return out

    # 段落级切分（空行分隔），标签必须独占一段的第一行
    cur_key: Optional[str] = None
    parts: Dict[str, List[str]] = {}
    for para in re.split(r"\n\s*\n", card_text):
        lines = para.splitlines()
        head = lines[0].strip() if lines else ""
        if head in _CARD_LABELS:
            cur_key = _CARD_LABELS[head]
            parts.setdefault(cur_key, []).append("\n".join(lines[1:]).strip())
        elif cur_key:
            parts[cur_key].append(para.strip())

    for key, chunks in parts.items():
        if out[key]:
            continue
        if key == "conclusion" and len(chunks) > 1:
            kept = [chunks[0]]
            for seg in chunks[1:]:
                if not _CJK_RE.search(seg):
                    break      # 后面是作者原文英文摘要，不算结论的一部分
                kept.append(seg)
            chunks = kept
        out[key] = "\n\n".join(c for c in chunks if c).strip()
    return out


# ── 参数解析（非法参数显式报错，不静默取默认值）──


def _parse_int(raw: Optional[str], name: str, lo: int, hi: Optional[int],
               default: int, clamp_lo: bool = False) -> Any:
    """解析整型查询参数。返回 `(值, None)` 或 `(None, 错误信息)`。

    `clamp_lo=True`（offset）时负数归零而不是报错——契约里明确要求；
    limit 则上下界都报 400，避免"我传 500 你给我 100"这种无声改写。
    """
    if raw is None or str(raw).strip() == "":
        return default, None
    try:
        val = int(str(raw).strip())
    except (TypeError, ValueError):
        return None, "%s 必须是整数，收到 %r" % (name, raw)
    if val < lo:
        if clamp_lo:
            return lo, None
        return None, "%s 不能小于 %d，收到 %d" % (name, lo, val)
    if hi is not None and val > hi:
        return None, "%s 最大 %d，收到 %d" % (name, hi, val)
    return val, None


# ── SQL 构造 ──
#
# 论文列表的两条来源：
#   无 q  →  SELECT ... FROM papers p
#   有 q  →  SELECT ... FROM chunks_fts f JOIN papers p ON p.id = f.paper_id
#            WHERE chunks_fts MATCH ? GROUP BY p.id ORDER BY MIN(f.rank)
# 分组后 `MIN(f.rank)` = 这篇论文命中分数最高的那个 chunk（bm25 越小越好），
# 正好满足"按篇浏览"而非"按块浏览"。
#
# ⚠⚠ 2026-10-19：面板这条腿现在**只留正文**（下面两个片段）。
#   实测（真库 6.5 GB / 1,091,452 块 / 18,886 篇）**过滤前**：
#
#       每篇的「最佳命中块」  TEXT 76.4% · REFERENCE 22.1%
#                              · MATHMARK 0.7% · HEADING 0.7%
#
#   ⇒ **每 5 篇里就有 1 篇，界面把一条参考文献条目当「命中」给用户**。
#   而向量腿 `retrieve()` 早就有这道过滤（`indexer/search.py`
#   `_reference_chunk_ids`）—— **面板这条腿没有**，两个口径两种结果。
#
# ⚖⚖ **这两个片段必须被列表 / 计数 / 四个 facet 一起用**：
#   口径分家的后果是「列表 15,507 篇、年份面板 16,858 篇」这种自相矛盾
#   （真库实测：过滤掉参考文献后 'reinforcement learning' 命中篇数
#   16,858 → 15,507，'大语言模型' 6,291 → 2,737）。
#   ⇒ 谁想再加一条检索 SQL，就从这里取片段，别自己拼。
_FTS_CHUNK_JOIN = " JOIN chunks c ON c.id = f.chunk_id"

#: 「这个块算正文」的 SQL 条件 —— **列表 / 计数 / 七个 facet 必须用同一份**。
#:
#: ⚖ 两条腿（2026-10-20 加第二腿）：
#:   ① **小节名**是参考段（`core/sections.py::is_reference_section`）
#:   ② **正文本身**是引文条目（`core/chunk_quality.py::looks_like_citation`）
#:      ⇒ 参考文献挂在别的小节下也拦得住（实测真库 60 条命中里 7 条是文献条目）
#:
#: ⚖⚠ **GLOB 预筛是必要条件，不是判据**（SQLite 没有正则）：
#:   `CITATION_PREFILTER_GLOB` = `*, [A-Z].*`（含一处「, 大写字母」）
#:   ⇒ 只有 5.7% 的块会进 Python 判据（实测最重那条查询 +0.020 s）。
#:   ⚖ **它必须是判据的超集** ⇒ 这条包含关系由
#:     `tests/core/test_chunk_quality_citation.py` 的性质测试钉住。
_FTS_BODY_CONDITION = (
    "assistant_ref_section(c.section) = 0"
    " AND (COALESCE(c.text, '') NOT GLOB '%s' OR assistant_cite(c.text) = 0)"
    % CITATION_PREFILTER_GLOB
)
_FTS_BODY_GUARD = " AND " + _FTS_BODY_CONDITION


def _fts_body_parts(has_chunks: bool) -> Tuple[str, str]:
    """面板检索的「只留正文」过滤：返回 (JOIN 片段, WHERE 片段)。

    `has_chunks=False`（库里没有 `chunks` 表）时返回空串 ⇒ 退化成不过滤，
    ⚠ **不是**报错：那会让一个能用的库整个变成「检索不可用」。
    """
    if not has_chunks:
        return "", ""
    return _FTS_CHUNK_JOIN, _FTS_BODY_GUARD


def _can_body(conn: sqlite3.Connection, tables: Set[str]) -> bool:
    """这个库能不能做「只留正文」过滤 + 块级命中（只看能不能，不看为什么）。"""
    return _body_filter_ready(conn, tables)[0]


def _body_filter_ready(conn: sqlite3.Connection, tables: Set[str]) -> Tuple[bool, str]:
    """这个库能不能做「只留正文」过滤 + 块级命中？返回 (能不能, 不能的原因)。

    ⚠⚠ **老库真的会缺列**（实测）：面板的 `chunks` 表在旧版本里
    ⚠ **没有 `section` 列**，而 `chunks_fts` **没有 `chunk_id` 列**
    ⚠ ⇒ 直接 JOIN 就是 `no such column` ⇒ **整个面板变成「查询失败」**。

    ⚖ 而面板的第一条契约是「**库能用就是能用**」
    ⇒ 缺列就**退回去**（不过滤、无命中块），
    ⚖ 并把「为什么这次没过滤」**如实报给界面**（`hit_summary.body_filter`），
    ⚖ 而不是让用户在错误里猜。

    ⚖ 需要的三样：
      · `chunks.section` —— 判「这是不是参考文献小节」
      · `chunks.seq`     —— 出处要写「第几段」
      · `chunks.text`    —— 命中段落本身
      · `chunks_fts.chunk_id` —— 取块必须靠它（真库的 `rowid` **不等于** `chunk_id`）
    """
    if "chunks" not in tables:
        return False, "库里没有 chunks 表"
    cols = _columns(conn, "chunks")
    missing = sorted({"section", "seq", "text"} - cols)
    if missing:
        return False, "chunks 表缺列：%s" % "、".join(missing)
    if "chunks_fts" not in tables:
        return False, "库里没有 chunks_fts 全文索引表"
    if "chunk_id" not in _columns(conn, "chunks_fts"):
        return False, "chunks_fts 缺 chunk_id 列（这个库是旧版索引）"
    return True, ""


# ── 「发表 venue」这一维：真相来源、归一、并桶 ─────────────────────────
#
# ⚖⚠ 2026-10-21 真库实测（服务器 zju-53 · 副本 6.5 GB · 18,962 篇）：
#
#     来源                                   篇数      不同取值
#     `meta_json.categories.venue`（旧来源）     22        4
#     `papers.venue`（DB 列）                15,229     10
#     `meta_json.venue_status.venue`         17,407     38   ← 真相（accepted 且有名字）
#
# ⚖ 旧 facet 读的那份只覆盖 **22 篇（0.12%）** ⇒ 界面上「发表 venue」几乎是空的。
#   而真相那份有 **38 个原始取值**（同一个会议多种写法）⇒ 不归一就是
#   「点 ICML 只拿到 309 篇、而桶名就叫 ICML」⇒ **看着能用、其实骗人**。
# ⚖ `db/venue_status.py` 的 docstring 早就写明 `papers.venue` **不能用**
#   （抽样 5 篇有 1 篇矛盾）⇒ 那一列不是真相来源。
#
# ⚖⚠ **这一维最终覆盖 17,405 篇 / 25 个桶**（真库实测，拆开看）：
#   · **第 1 档**（`official=True` · 官方 proceedings 索引反查）**15,207**
#   · **第 2 档**（accepted 但 `official` 缺失 · 作者自述）**2,200**
#     ⇒ 归一后成形 **2,198**（**2 篇 `Journal of`** 归一后不成形 ⇒ **丢掉**）
#   · **第 3 档**（只有旧标签 `categories.venue` · **无录用证据**）**22 篇**
#     ⇒ ⛔ **不进这一维**（16 篇真相明说「查不到」· 2 篇与真相**矛盾**
#     ⇒ 塞进来是**过度断言**，且**把已判完的结论重新推翻一次**）
#   · **说不清的 1,549 篇**（**831 篇从没判过** + 650 `unknown` + 68 accepted-没名字）
#     ⇒ 这一维**不覆盖它们**（如实：说不清发表在哪）

#: 取 `meta_json` 的表达式（带 `json_valid` 保护：非法 JSON 会让 `json_extract` 抛）
_META_JSON = "CASE WHEN json_valid(p.meta_json) THEN p.meta_json ELSE '{}' END"


def _venue_canon_map(conn: sqlite3.Connection) -> Dict[str, str]:
    """库里 venue 的**原始取值** → 归一桶名（`core.venue_canon.canonical_venue`）。

    ⚖ **只算一次**：全库只有 38 个原始取值 ⇒ 归一是 38 次纯函数调用，
      不是 18,962 次 ⇒ **常态零额外查询**（真库实测那次 DISTINCT = 0.052 s）。
    ⚖⚠ **只收「录用证据」那一份**（`venue_status.level='accepted'` 且有名字）
      ⇒ **旧的 `categories.venue` 标签不进这里**（见下面 `_venue_facet` 的档位说明）。
    """
    out: Dict[str, str] = {}
    sql = ("SELECT DISTINCT json_extract(%s, '$.venue_status.venue') AS raw "
           "FROM papers p WHERE json_extract(%s, '$.venue_status.level') = 'accepted' "
           "AND COALESCE(json_extract(%s, '$.venue_status.venue'), '') <> ''"
           % (_META_JSON, _META_JSON, _META_JSON))
    try:
        rows = conn.execute(sql).fetchall()
    except sqlite3.DatabaseError:
        return out
    for (raw,) in rows:
        if not raw:
            continue
        c = canonical_venue(raw)
        if c:
            out[str(raw)] = c
    return out


def _venue_raws_by_canon(conn: sqlite3.Connection) -> Dict[str, List[str]]:
    """归一桶名 → 原始取值列表（**反查表**）。

    ⚖ 为什么需要反查：用户点的是**归一后的桶**（'ICML'），而库里存的是
      **原始写法**（'ICML 2026 (PMLR v306)'）⇒ 筛选必须能把桶还原成原始值集合。
    """
    out: Dict[str, List[str]] = {}
    for raw, c in _venue_canon_map(conn).items():
        out.setdefault(c, []).append(raw)
    for v in out.values():
        v.sort()
    return out


def _attach_venue_raws(conn: sqlite3.Connection, filters: Dict[str, Any]) -> None:
    """把 venue 的反查表挂到 `filters` 上（**两处调用方都要调**）。

    ⚖⚠ **常态零额外查询**：没有 venue 筛选时这就是空 dict。
    ⚖ 为什么挂在 `filters` 上而不是现查：`_filters` 一次请求里被调用
      **十几次**（列表 + 各个 facet）⇒ 现查就是十几次 × 0.052 s。
    """
    filters["_venue_raws"] = (_venue_raws_by_canon(conn)
                              if filters.get("venue") else {})


def _venue_filter_sql(filters: Dict[str, Any]) -> Tuple[str, List[Any]]:
    """venue 这一维的 WHERE 片段（桶名 → 原始取值集合）。

    ⚖ **用同一把尺子**（`canonical_venue`）⇒ facet 的桶与筛选不可能分家。
    """
    val = str(filters.get("venue") or "").strip()
    target = canonical_venue(val)
    raws = sorted((filters.get("_venue_raws") or {}).get(target or "", []))
    if not raws:
        # ⚠ 没有这个桶 ⇒ **一篇都不该匹配**
        #   （⛔ 不许「回全库」—— 那是「界面显示已筛选、其实给的是全库」的骗人）
        return ("1=0", [])
    if _has_json1():
        marks = ",".join("?" * len(raws))
        frag = (
            "(json_extract(%s, '$.venue_status.level') = 'accepted' "
            "AND json_extract(%s, '$.venue_status.venue') IN (%s))"
            % (_META_JSON, _META_JSON, marks))
        return (frag, list(raws))
    # ⚖ 无 JSON1 的降级：meta_json 是 JSON 文本，LIKE 只能近似匹配
    #   （⚠ 分不出 `level='accepted'` ⇒ 这条腿是**近似**的，docstring 已记）
    likes = " OR ".join("p.meta_json LIKE ?" for _ in raws)
    return ("(%s)" % likes, ['%"%s"' % r for r in raws])


def _metadata_match(query: str, expr: str) -> Tuple[str, List[Any]]:
    terms = ["p.id = ? COLLATE NOCASE", "p.title = ? COLLATE NOCASE"]
    args = [query, query]
    if expr:
        terms.append("p.id IN (SELECT paper_id FROM papers_fts WHERE papers_fts MATCH ?)")
        args.append(expr)
    return "(" + " OR ".join(terms) + ")", args


def _filters(filters: Dict[str, Any], cols: Set[str],
             skip: Optional[str] = None) -> Tuple[str, List[Any]]:
    """把 year / category / source 翻译成 WHERE 片段。

    `skip` 用于 facets：算某一维度的聚合计数时**跳过它自己**的过滤条件，
    这样点完"2025"之后侧边栏里其他年份的计数还在（标准 faceted search 行为）。
    """
    sql: List[str] = []
    params: List[Any] = []

    if filters.get("metadata_query"):
        condition, args = _metadata_match(filters["metadata_query"], filters.get("metadata_expr") or "")
        sql.append(condition)
        params.extend(args)
    if filters.get("candidate_lookup"):
        statement, args = filters["candidate_lookup"]
        sql.append("p.id IN (" + statement + ")")
        params.extend(args)

    if skip != "year" and filters.get("year") is not None and "year" in cols:
        sql.append("p.year = ?")
        params.append(filters["year"])

    src = filters.get("source")
    if skip != "source" and src and "source" in cols:
        sql.append("p.source = ?")
        params.append(src)

    cat = filters.get("category")
    if skip != "category" and cat and "meta_json" in cols:
        if _has_json1():
            sql.append(
                "EXISTS (SELECT 1 FROM json_each("
                "CASE WHEN json_valid(p.meta_json) THEN p.meta_json ELSE '{}' END, "
                "'$.categories') _ck JOIN json_each(_ck.value) _cv "
                "WHERE _cv.value = ?)")
            params.append(cat)
        else:
            # 无 JSON1 的降级：meta_json 是 JSON 文本，LIKE 只能近似匹配
            sql.append("p.meta_json LIKE ?")
            params.append('%"%s"%' % cat)

    # 按维度精确筛选（venue / ptype / task / method）。
    # 为什么需要它：`category` 把四个维度混成一袋，点 "agent" 分不清是
    # 「任务是 agent」还是「方法是 agent」——而这两个在库里的篇数差 20 倍
    # （task 10 篇 / method 287 篇）。按维度过滤才问得出
    # 「只看用了 PPO 的论文」这种真问题。
    for dim in CATS_DIMS:
        val = filters.get(dim)
        if skip == dim or not val or "meta_json" not in cols:
            continue
        if dim == "venue":
            # ⚖⚠ venue 这一维**不是**按 `categories.venue` 精确匹配的：
            #   那是旧来源（真库只有 22 篇）⇒ 真相在 `meta_json.venue_status`。
            #   ⇒ 用户点的是**归一后的桶**（'ICML'），库里存的是**原始写法**
            #     （'ICML 2026 (PMLR v306)'）⇒ 必须反查（用**同一把尺子**）。
            frag, ps = _venue_filter_sql(filters)
            sql.append(frag)
            params.extend(ps)
            continue
        if _has_json1():
            sql.append(
                "EXISTS (SELECT 1 FROM json_each("
                "CASE WHEN json_valid(p.meta_json) THEN p.meta_json ELSE '{}' END, "
                "'$.categories.%s') _cv WHERE _cv.value = ?)"
                % CAT_PARAM_TO_KEY[dim])
            params.append(val)
        else:
            sql.append("p.meta_json LIKE ?")
            params.append('%"%s"%' % val)

    # 「**正文档**」这一维（界面四件事第 ① 件的浏览维度）。
    # ⚖ 按**库里现在有多少块**分档 —— 不是按 `meta_json.chunk_basis`
    #   （那是入库那一刻记的来源，会与库里现状脱节：真库 9 篇对不上）。
    # ⚖ 算某一维的 facet 时**跳过它自己**（`skip`）⇒ 选中「只有摘要」后，
    #   侧栏里「读了正文 N 篇」仍是全量口径（标准 faceted search 行为）。
    body_grade = filters.get("body_grade")
    if skip != "body_grade" and body_grade in BODY_GRADES:
        if body_grade == "none":
            sql.append("p.id NOT IN (SELECT paper_id FROM chunks)")
        elif body_grade == "body":
            sql.append("p.id IN (SELECT paper_id FROM chunks "
                       "GROUP BY paper_id HAVING COUNT(*) >= ?)")
            params.append(BODY_FULLTEXT_MIN_CHUNKS)
        else:  # abstract_only
            sql.append("p.id IN (SELECT paper_id FROM chunks "
                       "GROUP BY paper_id HAVING COUNT(*) > 0 AND COUNT(*) < ?)")
            params.append(BODY_FULLTEXT_MIN_CHUNKS)

    # 「**入库日期**」这一维（界面四件事第 ③ 件「今天新来了什么」的入口）。
    # ⚖⚠ **必须按本地日**：`papers.added_at` 存的是 **UTC**
    #   （schema 默认 `datetime('now')`，写入路径都不碰这一列 ⇒ 全部 UTC）。
    #   真库实测两种口径**实打实不同**：
    #       10-19：UTC 73 篇  vs  本地 **89** 篇
    #       10-15：UTC 13 篇  vs  本地 **76** 篇
    #   ⇒ 按 UTC 分日会把「昨晚到今早入库的」算到前一天 ⇒ 「今天」答错。
    # ⚖ 算这一维的 facet 时**跳过它自己**（`skip`）⇒ 选中某天后，
    #   侧栏里其它天的计数仍是全量口径（标准 faceted search 行为）。
    added = filters.get("added")
    if skip != "added" and added and "added_at" in cols:
        sql.append("date(p.added_at,'localtime') = ?")
        params.append(added)

    return (" AND ".join(sql) if sql else "1=1"), params


def _pub_expr() -> str:
    """取 `meta_json.published`，并对非法 JSON / 空值做保护。

    ⚠ 没有 `json_valid` 保护时，`json_extract` 遇到一行非法 JSON 就抛
    `malformed JSON`，**整条查询失败**（不是那行降级，是全表查不出）。
    范式与 `_where` 一致。

    ⚠ 库里 `published` 有两种形态，比例差很远（实测 18131 篇）：
    `'2026-06-25'`（日级 2924 篇）与 `'2026'`（年-only 15207 篇）。
    所以**不能**直接 `date(published)`：`date('2026')` 会被 SQLite 当
    儒略日解析成 `-4707-06-11`（负年份），冲掉榜首。
    也不能补 `-01-01`：`date('2026-06-25' ‖ '-01-01')` 直接变 NULL。
    ⇒ 取年份用 `substr(...,1,4)`，两种形态都稳定。
    """
    return ("json_extract(CASE WHEN json_valid(p.meta_json) "
            "THEN p.meta_json ELSE '{}' END, '$.published')")


def _order_by(sort: str, cols: Set[str], has_q: bool) -> str:
    """ORDER BY 子句。缺列/缺 JSON1 时静默回落到默认排序是**不允许**的
    （`sort=score` 悄悄变成按时间排 = 骗人），所以由 `_unsupported_sort` 先拦。"""
    if sort == "title":
        return ("p.title COLLATE NOCASE ASC" if "title" in cols
                else "p.rowid DESC")
    if sort == "score":
        # 分制之间不能比较；未知分制只按 ID 列出，不假装已有优劣顺序。
        group = "assistant_score_group(p.meta_json)"
        return (f"{group} ASC, CASE WHEN {group} < 2 "
                "THEN assistant_score(p.meta_json) END DESC, p.id ASC")
    if sort == "relevance" and has_q:
        return "best_rank ASC, p.id ASC"
    if sort == "date" and "meta_json" in cols and _has_json1():
        pub = _pub_expr()
        # 只认两种形态：'2026' 与 '2026-06-25'（真库实测的全部形态）。
        # ⚠ 其他值（'garbage'/'TBD'/空串…）必须当**无日期**，不能参与排序：
        #   `substr('garbage',1,4)` = 'garg'，字典序 > '2026' ⇒ 垃圾值坐榜首。
        #   （这条是判据 `test_date_sort_is_not_added_at` 抓出来的真 bug）
        ok = ("length(%s) >= 4 AND substr(%s, 1, 4) GLOB '[0-9][0-9][0-9][0-9]'"
              % (pub, pub))
        year = "CASE WHEN %s THEN substr(%s, 1, 4) ELSE '' END" % (ok, pub)
        # 月日：长度 >= 10 且第 5 位是 '-'/'/' 才算日级；否则按 '0101' 当年初
        #（同年内精度丢失但**诚实**，不假装知道具体哪天）
        md = ("CASE WHEN %s AND length(%s) >= 10 "
              "AND substr(%s, 5, 1) IN ('-','/') "
              "THEN substr(%s, 6, 5) ELSE '0101' END" % (ok, pub, pub, pub))
        # 非日期的一律沉底：按发表时间排的意义是先看新的，
        # 把「不知道什么时候的」排最前等于假装它最新。
        # ⚠ 坑：`ORDER BY x ASC` 把 NULL 排在**最前**（不是最后）。
        #   而 `NOT(NULL)` 仍是 NULL ⇒ 直接写 `NOT(ok)` 会让缺失项**排最前**，
        #   正好与意图相反（判据 test_missing_published_sinks_to_bottom 抓到）。
        #   必须用 COALESCE 显式产出 1/0：有效=0（在前），无效/缺失=1（在后）。
        no_date = "COALESCE(NOT (%s), 1)" % ok
        # ⚠ 同为无日期时**回落到 added_at DESC**，不能只靠 p.id ASC：
        #   id 是 DOI/arXiv 号，字典序对用户毫无意义；而整库都没有 published
        #   的旧库，排序会从「最近入库在前」退化成「按 id 排」。
        #   （判据 tests/app/.../test_library_api.py::test_list_default_sort_
        #    added_at_desc 就是被这条抓红的）
        tail = "p.added_at DESC, p.id ASC" if "added_at" in cols else "p.id ASC"
        return "%s ASC, %s DESC, %s DESC, %s" % (no_date, year, md, tail)
    if "added_at" in cols:
        return "p.added_at DESC, p.id ASC"
    return "p.rowid DESC"


def _interest_slice(rows: List[sqlite3.Row], scores: Dict[str, float],
                    limit: int, offset: int) -> List[sqlite3.Row]:
    """把候选行按语义分数重排，再切出当页。

    ⚠ **并列必须稳定**：Python 的 `sorted` 是稳定的，而 `rows` 的顺序
    是 SQL 给的（有 `p.id ASC` 之类的兜底），所以分数相同的论文之间
    仍然按 SQL 的次序 —— 翻页不会让并列项来回跳。

    ⚠ **没有分数的论文不许凭空消失**：库里只有 18741/18749 篇有向量
    （8 篇只有 title/abstract/venue）。它们必须**留在结果里**排到最后，
    而不是被过滤掉 —— 静默丢论文比排后面更坏。
    """
    if not scores:
        # 打分全空（理论上 interest 分支已经拦掉了），原样按 SQL 顺序切页，
        # 而不是返回空列表冒充「没有相关论文」。
        return list(rows)[offset:offset + limit]

    def key(i_row):
        i, r = i_row
        return (-scores.get(str(r["id"]), -1.0), i)   # 分数降序，同分按原序

    ordered = [r for _i, r in sorted(enumerate(rows), key=key)]
    return ordered[offset:offset + limit]


def _research_source(profiles) -> Dict[str, Any]:
    """报告实际使用的来源；空方向快照按 fields 回退。"""
    use_projects = rank_source() == "projects" and bool(profiles)
    return {
        "mode": "projects" if use_projects else "fields",
        "directions": {p["project_id"]: p["version"] for p in profiles
                       if "project_id" in p and "version" in p} if use_projects else None,
    }


def _research_ranks(conn: sqlite3.Connection, rows: List[sqlite3.Row],
                    focus: Sequence[str], profiles=None
                    ) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Any]]:
    """候选行 → (`{paper_id: 名次明细}`, `名次总览`)。

    ⚖⚠ **公式不在这里另写一份** —— 用 `core.research_rank.score_paper`
    （CLI 打分榜与本排序档共用**同一份**定义；
    ⚖ 抄一份必然漂移，这是本项目记过不止一次的真实事故）。

    ⚖ 关注集 = 产品自己的研究方向词表（`research_focus_labels()`），
    ⚖ ⛔ 不是「用户订阅的关键词」—— 订阅里存的是 arXiv 查询串，
    ⚖ 拿它去比标签词表一个都对不上。

    ## ⚖⚖ 那一轴：**正文档**（2026-10-21 用户拍板换轴）

    ⚖ 换轴前 = **证据档**（`meta_json.chunk_basis`，入库那一刻记的来源）；
    ⚖ 换轴后 = **正文档**（按块数现算 ⇒ 与卡片徽章**同源**）。
    ⚖ 换的理由：两条轴在真库上打架 **7 篇** ⇒ 同一张卡片上会出现
    ⚖ 「徽章：只有摘要」＋「名次来源：读过正文」⇒ **自相矛盾**。
    ⚖⚠ 影响面（zju-53 真库实测）：分值变 **11 篇**、名次号变 **90.27%**、
    ⚖   位置变 **83.85%**、先后被调换 **44,540 对**
    ⚖   ⇒ **换轴不是零影响**，是「名次号会整体平移」。

    ## ⚖⚖ 没有标签的论文：走**文本提及**信号（2026-10-21 加）

    ⚖ 真库 **3,650 篇（19.3%）** 没有 task/method 标签 ⇒ 老规矩给
    ⚖ `total=None` ⇒ 没有任何名次（19.3% 的库在排序里沉底）。
    ⚖ 现在它们若在**标题/摘要**里出现了关注方向的**检索式词**
    ⚖ （`mention_directions`）⇒ 也能进排名，但：
    ⚖   ① 按 `MENTION_DISCOUNT`（0.83 = 实测严格精确率）**折算**；
    ⚖   ② `tag_source` 标成 `"mention"`（⛔ 不许冒充 `"label"`）；
    ⚖   ③ 理由里**明说**「这篇没有人工标签」。
    ⚖⚠ 实测（zju-53）：该信号在干净负集（7,506 篇只打非关注标签的论文）上
    ⚖   假阳性率 **6.83%**、严格精确率 **82.65%**；正文那一层掉到
    ⚖   59.84%（≈抛硬币）⇒ **只用标题/摘要**。
    ⚖⚠ 覆盖：3,650 篇里 **388 篇（10.63%）** 命中 ⇒ 其余 3,262 篇
    ⚖   **仍然没有相关性信号**（实测它们是真的不在你的方向里）。

    ⚠ **没有标签的论文没有名次**（`rank=None`）——
    ⚖ 「缺信号 ≠ 0 分」：它们必须**留在结果里排到最后**，而不是消失
    ⚖ （与 `_interest_slice` 同一处置：静默丢论文比排后面更坏）。

    ## ⚠⚠ 为什么用**竞争排名**（1, 2, 2, 4）而不是稠密排名（1, 2, 2, 3）

    ⚖ 真库实测（18,886 篇，关注集 13 个方向）：
    ⚖ **15,236 篇有名次，只有 32 个不同分值**，
    ⚖ **最大同分组 6,137 篇**（`total=0.4` = 标签一条没中 + venue 官方 + 读过正文）。
    ⚖⚠ 稠密排名会把那 6,137 篇渲染成「第 1,234 名」…「第 7,370 名」，
    ⚖ 看上去**各有各的名次**，而它们**一个名次都没有**（全是同一分）。
    ⚖⇒ 竞争排名让「同分的都拿同一个名次」这件事**在数字上可见**，
    ⚖ 而同分组大小（`tied`）另外给出来 ⇒ 界面可以照实说
    ⚖ 「第 3,388 名（同分 6,137 篇）」。
    """
    ids = [str(r["id"]) for r in rows]
    # ⚖⚠ **量块数**（不是「有没有块」）：正文档这一维是**按块数现算**的
    #   ⇒ 「有 2 块」与「有 60 块」是两件事（前者只有摘要级内容）。
    # ⚖⚠ `None` = **量不到**（表读不了）⇒ 那一轴给 `unknown`（权重 0，
    #   理由里如实说「量不到块数」）⇒ ⛔ 不许当成「都没有正文」。
    档位 = _body_grades(conn, ids)
    if profiles is None:
        profiles = directions.active_profiles() if rank_source() == "projects" else []
    检索式 = research_focus_queries(profiles=profiles)
    source = _research_source(profiles)
    keys = set()
    for r in rows:
        try:
            keys = keys.union(r.keys())
        except AttributeError:            # pragma: no cover  防御
            pass
    out: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        pid = str(r["id"])
        mj = r["meta_json"] if "meta_json" in keys else None
        # ⚖⚖ 换轴（2026-10-21 用户拍板）：那一档现在由**正文档**决定
        #   （按块数现算 ⇒ 与卡片徽章**同源** ⇒ 不再出现
        #   「徽章说只有摘要、名次却说读过正文」的自相矛盾）。
        if 档位 is None:
            grade, basis = "unknown", "unknown"     # ⚠ 量不到 ⇒ 不猜
        else:
            grade = 档位.get(pid, "none")
            basis = basis_from_body_grade(grade)
        # ⚖⚖ **先算一遍**：只有**没有标签信号**的论文才需要提及信号
        #   （真库 3,650 篇 / 19.3%）⇒ 提及扫描**只跑那一部分**。
        # ⚖⚠ 全库扫一遍的代价实测（zju-53，3 遍中位数）：**1.26 s**
        #   ⇒ 只扫 3,650 篇 ⇒ 0.2 s 量级 ⇒ 面板那条路不能白付 5 倍。
        br = score_paper(mj, False, focus, paper_id=pid, chunk_basis=basis,
                         basis_axis=BASIS_AXIS)
        提及: List[str] = []
        if br.tag_score is None:
            提及 = mention_directions(r["title"] if "title" in keys else "",
                                      r["abstract"] if "abstract" in keys else "",
                                      检索式)
            if 提及:
                br = score_paper(mj, False, focus, paper_id=pid,
                                 chunk_basis=basis, basis_axis=BASIS_AXIS,
                                 mention_labels=提及)
                if source["mode"] == "projects":
                    # 空关注标签集已能独立用提及打分；仅纠正旧理由的「无人工标签 / x/0」。
                    reason = (
                        "按**文本提及**排（课题方向无对应的关注标签词表）："
                        "标题/摘要里出现了 %d 条 lane 的检索式词：%s（按 %.0f%% 折算）"
                        % (len(提及), "、".join(提及), MENTION_DISCOUNT * 100))
                    br.reasons = [reason if text.startswith("按**文本提及**排") else text
                                  for text in br.reasons]
        out[pid] = {
            "source": source,
            "rank": None,                       # ⛔ 下面按分值统一填
            "tied": 0,                          # 同分组大小（含自己）
            "total": br.total,                  # ⚠ 这才是「名次分」
            # ⚠ 关注集**多大**要跟着名次一起给：界面上要写「标签命中 2/13」，
            #   分母 13 从哪来？⛔ 不能让前端自己去猜（那是把口径藏起来）。
            "focus_size": len(focus),
            "tag_score": br.tag_score,
            "matched_tags": list(br.matched_tags),
            # ⚖⚖ **相关性信号是哪来的**（2026-10-21）：
            #   `label` = 人工标签 · `mention` = 文本提及 · `none` = 没有信号
            #   ⇒ 界面照实说，⛔ 不许把「提及」渲染成「标签」。
            "tag_source": br.tag_source,
            "mention_labels": list(br.mention_labels),
            # ⚖⚠ 折算系数**由后端下发**（前端不许硬编码另一个数 ——
            #   两个数漂了，界面就在骗人）。
            "mention_discount": MENTION_DISCOUNT,
            "venue_level": br.venue_level,
            "venue_weight": br.venue_weight,
            "basis": br.basis,
            "basis_weight": br.basis_weight,
            "body_grade": grade,
            "reasons": list(br.reasons),
        }
    summary = _assign_research_ranks(out)
    return out, summary


def _research_bundle(conn: sqlite3.Connection,
                     rows: List[sqlite3.Row], profiles=None) -> Dict[str, Any]:
    """候选行 → `{ranks, summary, focus, source}`；profiles 可注入方向快照。

    ⚖ 关注集在这里取一次（`research_focus_labels()`），
    ⚖ 名字也在这里取 —— 界面上「名次来源」要说清是**哪 13 个方向**算的，
    ⚖ 不说的话用户无从判断这个名次对自己的研究方向意味着什么。
    """
    if profiles is None:
        profiles = directions.active_profiles() if rank_source() == "projects" else []
    focus = research_focus_labels(profiles=profiles)
    ranks, summary = _research_ranks(conn, rows, focus, profiles=profiles)
    return {"ranks": ranks, "summary": summary, "focus": list(focus),
            "source": _research_source(profiles)}


def _assign_research_ranks(entries: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """给每篇填 `rank`（竞争排名）与 `tied`（同分组大小），并给一份总览。

    ⚠⚠ **只给有名次的论文排名**（`total is None` ⇒ 缺标签信号 ⇒ 不排）。
    ⚖ 理由与 `_research_ranks` 同一句：「缺信号 ≠ 0 分」。

    ⚖ 竞争排名 = 「严格比我分高的篇数 + 1」⇒ 同分同名次，
    ⚖ 下一个不同分值的名次直接跳号（1, 2, 2, 4）——
    ⚖ 这是标准竞赛排名，与「并列就该占两个位置」的直觉一致。
    """
    scored = [(pid, e) for pid, e in entries.items() if e.get("total") is not None]
    # ⚠ 排序**必须稳定**：同分的论文之间要保持 `entries` 的插入序
    #   （= SQL 给的序）⇒ 翻页时并列项不跳来跳去。
    scored.sort(key=lambda pe: -float(pe[1]["total"]))

    # ⚠ 分组：相邻同分归一组（排序已保证同分相邻）。
    groups: List[Tuple[float, List[str]]] = []
    for pid, e in scored:
        total = float(e["total"])
        if groups and groups[-1][0] == total:
            groups[-1][1].append(pid)
        else:
            groups.append((total, [pid]))

    # ⚠ 名次 = 「前面各组人数之和 + 1」⇒ 组内同分共享一个名次号。
    offset = 0
    for _total, pids in groups:
        real_rank = offset + 1
        offset += len(pids)
        for pid in pids:
            entries[pid]["rank"] = real_rank
            entries[pid]["tied"] = len(pids)
    return _research_summary(entries, groups)


def _research_summary(entries: Dict[str, Dict[str, Any]],
                      groups: List[Tuple[float, List[str]]]) -> Dict[str, Any]:
    """名次总览：界面上那一行「名次是怎么算的」要用它。

    ⚖⚠⚖ 2026-10-21：**轴的名字由这里下发**（`basis_axis_label`）。
    ⚖ 起因：名次那一轴换过（证据档 → 正文档）⇒ 而前端的口径行里
    ⚖ **硬写**了「0.15×证据档」⇒ ⇒ 换轴时忘了改前端 ⇒
    ⚖ ⇒ **界面说的名字与算的轴不是一回事**（判据 `papers_rank_honesty` 6 条红）。
    ⚖ ⇒ 同一个事实**不许散在两处** ⇒ ⇒ 前端渲染**后端给的**名字。
    """
    ranked = sum(1 for e in entries.values() if e.get("rank") is not None)
    largest = max((len(g[1]) for g in groups), default=0)
    return {
        "candidates": len(entries),
        "ranked": ranked,
        "unranked": len(entries) - ranked,
        "distinct_scores": len(groups),
        "largest_tie": largest,
        # ⚖⚠ **这一轴是哪一轴、叫什么名字** ⇒ 由**唯一那份**常量说了算。
        "basis_axis": BASIS_AXIS,
        "basis_axis_label": BASIS_AXIS_LABEL[BASIS_AXIS],
    }


def _research_slice(rows: List[sqlite3.Row], ranks: Dict[str, Dict[str, Any]],
                    limit: int, offset: int) -> List[sqlite3.Row]:
    """按「研究相关名次」排，再切出当页。

    ⚠ **并列必须稳定**：Python 的 `sorted` 是稳定的，而 `rows` 的顺序
    是 SQL 给的 ⇒ 分数相同的论文之间仍按 SQL 的次序 ⇒ 翻页不跳。

    ⚠ **没有名次的论文不许凭空消失**（`rank=None` ⇒ 排在最后），
    ⚖ 与 `_interest_slice` 同一处置。

    ⚠ 排序键用 `total`（名次分）而不是 `rank`（名次号）：
    ⚖ 竞争排名下同一组的 `rank` 相同 ⇒ 用 `rank` 排会**丢掉组内次序**，
    ⚖ 而组内次序正是翻页稳定性的来源。
    """
    def key(i_row):
        i, r = i_row
        info = ranks.get(str(r["id"])) or {}
        total = info.get("total")
        if total is None:
            return (1, 0.0, i)             # 无名次 ⇒ 沉底，但**不丢**
        return (0, -float(total), i)

    ordered = [r for _i, r in sorted(enumerate(rows), key=key)]
    return ordered[offset:offset + limit]


def _semantic_scores(db_path: str, query_text: str
                     ) -> Tuple[Dict[str, float], Dict[str, Any]]:
    """查询文本 → `{paper_id: 最佳块余弦}`；打分逻辑**不在本文件另写一份**。

    直接用 `PaperRetriever.semantic_paper_scores`：
    「怎么把 blob 解成向量、怎么判 fp32/fp16、怎么跳维度不符的行」
    这些规则索引侧已经有一份且挂着判据，抄一份必然漂移
    （本项目记过的一个概念散在三处、每处都要修一遍的真实事故）。

    打分只在这一个函数里出现 ⇒ `sort=interest` 与聊天侧检索
    用的是**同一套**相似度定义，不会出现「面板说 0.7 相关、
    聊天说不是」的情况。
    """
    r = PaperRetriever(db_path=db_path, embed_model=_configured_embed_model())
    return r.semantic_paper_scores(query_text)


def _unsupported_sort(sort: str, cols: Set[str]) -> Optional[str]:
    """`sort` 在当前库上做不到时返回一句原因；做得到返回 None。"""
    if sort == "score" and "meta_json" not in cols:
        return "当前库无法按 score 排序（缺 meta_json 列）"
    if sort == "title" and "title" not in cols:
        return "当前库无法按 title 排序（papers 表缺 title 列）"
    # ⚠ 2026-10-19：研究相关名次要读 `meta_json` 里的标签 / venue_status /
    #   chunk_basis ⇒ 缺这一列就**算不出来**。
    # ⚖ 这里**必须**如实拦下（400 + 原因），⛔ 不能悄悄退成时间序 ——
    #   那正是本项目反复治的「静默降级成骗人的顺序」。
    if sort == "research" and "meta_json" not in cols:
        return ("当前库无法按研究相关名次排序（缺 meta_json 列，"
                "标签与证据档都在这一列里）")
    return None


_ARXIV_LIBRARY_ID = re.compile(
    r"(?:arxiv\s*:\s*)?(\d{4}\.\d{4,5}|[a-z][a-z0-9.-]*/\d{7})(v\d+)?",
    re.IGNORECASE,
)


def _arxiv_library_filter(query: str) -> Optional[Tuple[str, List[str]]]:
    match = _ARXIV_LIBRARY_ID.fullmatch(query)
    if match is None:
        return None
    identifier, version = match.group(1).lower(), match.group(2)
    if version:
        versioned = identifier + version.lower()
        return "LOWER(p.id) IN (?, ?)", [versioned, "arxiv:" + versioned]
    return (
        "(LOWER(p.id) IN (?, ?) OR LOWER(p.id) GLOB ? OR LOWER(p.id) GLOB ?)",
        [identifier, "arxiv:" + identifier,
         identifier + "v[0-9]*", "arxiv:" + identifier + "v[0-9]*"],
    )


def _author_search_key(name: Optional[str]) -> str:
    return " ".join(name.casefold().split()) if isinstance(name, str) else ""


def _library_author_lookup(conn: sqlite3.Connection, query: str, where: str,
                           params: List[Any], cols: Set[str]) -> Optional[Tuple[str, List[Any]]]:
    """Select author matches with the same source precedence as the paper cards."""
    relation = None
    predicates = []
    if ({"id", "name"} <= _columns(conn, "authors")
            and {"paper_id", "author_id", "position"} <= _columns(conn, "paper_authors")):
        relation = (
            "FROM paper_authors pa JOIN authors a ON a.id=pa.author_id "
            "WHERE pa.paper_id=p.id"
        )
        predicates.append(
            "EXISTS (SELECT 1 %s AND instr(library_author_key(a.name), ?) > 0)" % relation
        )
    if "meta_json" in cols and _has_json1():
        safe_meta = "CASE WHEN json_valid(p.meta_json) THEN p.meta_json ELSE '{}' END"
        fallback = (
            "json_type(%s, '$.authors') = 'array' AND EXISTS ("
            "SELECT 1 FROM json_each(%s, '$.authors') author WHERE author.type='text' "
            "AND instr(library_author_key(author.value), ?) > 0)" % (safe_meta, safe_meta)
        )
        if relation:
            fallback = "NOT EXISTS (SELECT 1 %s AND a.name <> '') AND %s" % (relation, fallback)
        predicates.append("(" + fallback + ")")
    if not predicates:
        return None

    conn.create_function("library_author_key", 1, _author_search_key, deterministic=True)
    statement = "SELECT p.id FROM papers p WHERE %s AND (%s)" % (where, " OR ".join(predicates))
    key = _author_search_key(query)
    args = params + [key] * len(predicates)
    return (statement, args) if conn.execute(statement + " LIMIT 1", args).fetchone() else None


def _query_papers(conn: sqlite3.Connection, filters: Dict[str, Any], sort: str,
                   limit: int, offset: int, cols: Set[str],
                   has_fts: bool, db_path: str = "",
                   has_chunks: bool = True) -> Dict[str, Any]:
    """返回 `{"rows", "total", "total_all", "mode", "zh_bridge", "research", "expr"}`。

    ⚖⚖ 2026-10-19：返回**字典**而不是位置元组 —— 这里要带的东西已经有 7 个
    （行 / 命中总数 / 未过滤总数 / 档位 / 桥接说明 / 名次包 / **最终表达式**），
    位置元组迟早会把「总数」和「未过滤总数」搞反。

    `total` 是**正文命中**的篇数（分页按它算），
    `total_all` 是**含参考文献命中**的篇数 ⇒ 差值 = 只在参考文献里命中的篇数，
    ⚠ 这个差值必须如实告诉用户，否则「命中 16,858 → 15,507」看起来像系统吞了结果。

    ⚖⚖ `expr` 是**最终用的那条检索表达式**：取命中块必须用**同一条**。
    ⚠ 面板这条腿会在三种表达式之间切换（精确短语 / 词级 OR / 放宽），
    ⚠ 取块时若用错一条，拿回来的段落就不是用户看到的那批结果里的段落
    （项目里记过同一个坑：`test_门控与取回必须用同一条表达式`）。

    `匹配档位` 是 `None`（无查询）/ `"exact"` / `"or"` / `"relaxed"`，
    必须**如实回传**：静默放宽等于让界面显示「精确匹配」，
    而用户拿到的是一批只沾边的结果。

    ⚠ 2026-10-04 加了第四档 `"or"`：拉丁词级 OR（`"a" OR "b"`）回退后的口径。
      它与 `"relaxed"` 是**两件不同的事**——`relaxed` 是换了一条**更宽的检索路**
      （切块 + 前缀通配），`or` 是**同一条精确路**、只是这批结果里
      没有任何一篇同时含全部词。所以文案不能混用：
      `relaxed` 说「没找到完全匹配的查询」，`or` 说「这些论文没有同时写全你的词」。
      实测 796 篇里有 33 篇真的写了 `graph neural network` 连在一起，
      差的那 763 篇只是**各含一个词**。

    `桥接说明` 是被改写掉的中文词（`"注意力机制"`），没发生桥接时是 `None`。
    它和档位是**同一类义务**：同样是「我们悄悄替你做了一件事」。

    ⚠ 2026-10-19 加了第五个返回值 `研究名次包`：
    ⚖ `sort=research` 时是 `{ranks, summary, focus}`，其余档是 `None`。
    ⚖ ⚠ **只有这一档会算名次** —— 别的一档不算，
    ⚖ 因为算名次要读全库 meta_json（真库 0.2 s 量级），
    ⚖ 每次列表请求都付一次不划算，而用户没选那一档时它也用不上。
    项目自己的规则第 2 条就是「改写必须可追溯」
    （`skills/tests/test_arxiv_zh_bridge.py:15`），联网那条路每条结果都带
    `query_rewritten_from`；本地库这条桥接一度把说明算出来就扔掉
    （接收时给它起了个下划线开头的变量名，从此没人引用），
    用户问中文拿到英文命中的结果，
    却不知道自己查的是被翻译过的 —— 那和「静默放宽」是同一种骗人。

    ⚠ 2026-10-02 补的放宽兜底。真实库 837 篇实测 15 个查询分三档：

        档位            查询数   只走精确路时 0 条
        关键词          5        0
        名词短语        4        3
        自然语言问题    4        4

    成因是 `_fts_query` 是**高精度路**：中文按逐字短语要求字字连续出现。
    论文摘要里几乎只写「扩散模型」，不会写完整的「扩散模型可控生成」，
    于是多加一个限定词就断掉 —— 而科研用户正是在搜索框里**打问题**。
    `indexer/search.py` 里早就写好了高召回那一路 `_fts_query_relaxed`
    （切块 + 前缀通配 + 噪音门控），聊天侧一直在用，面板这条路没接。

    **只在精确路一条都拿不到时才换路**：精确有结果就必须保持精确，
    否则用户搜「注意力机制」可能被换成一批只沾边的论文，而界面还说
    「精确匹配」—— 那比搜不到更坏（见测试的反向用例）。

    实测过**不需要**把面板改成 `PaperRetriever`：面板天然按论文去重
    （`GROUP BY p.id`），不存在「5 条里只有 3.7 篇不同」的问题；
    top5 里「只在参考文献小节命中」的也是 0/70（我原本以为有，被数据否掉了）。
    """
    search_text = str(filters.get("q") or "").strip()
    has_q = bool(search_text)
    where, params = _filters(filters, cols)

    # ── `sort=relevance`：BM25 相关性 —— 同样**必须**带 `q` ────────────
    #
    # ⚠⚠ 2026-10-19 补上这道门。它是**唯一漏掉**的那一档：
    #   · `sort=score`     → `_unsupported_sort` 先拦（缺列时 400 + 原因）  ✅
    #   · `sort=interest`  → 下面那道 `_Degraded` 如实报错                  ✅
    #   · `sort=relevance` → ⛔ 原来**静默落回 `p.added_at DESC`**          ❌
    #
    # ⚖ 后果：用户点了「相关性」，拿到的却是**时间序**，
    #   而下拉框仍显示「相关性」⇒ **界面在说假话**。
    #   18,886 篇里一篇都排不出「相关性」（没有查询词就没有相关性），
    #   但每一次无查询下点「相关性」都会拿到一份骗人的列表。
    #
    # ⚗ 判据：`tests/app/backend/test_papers_relevance_sort_truth.py`
    #   （前端那份在 `app/frontend/tests/papers_relevance_sort_truth.test.mjs`，
    #   ⛔ 前端那道门会被直连 API 绕过去 ⇒ 两边都要有）
    if sort == "relevance" and not has_q:
        raise _Degraded(
            "「按相关性排序」需要一个查询词：相关性是相对于查询的",
            kind="relevance_needs_query",
            remedy="在搜索框里输入你感兴趣的主题；不想搜就切回「时间」。")

    # ── `sort=interest`：按语义相似度排，而不是按时间/BM25 ──────────────
    #
    # ⚠⚠ **没有查询词就没有「兴趣」**，所以这一档必须带 `q`。
    #   这里**不回落到 date 排序**：用户点了「按相关度」，结果按时间排，
    #   而界面一个字都不提示 —— 那与 `sort=score` 悄悄变时间排是同一种骗人
    #   （`_order_by` docstring 已经为后者写过规矩）。
    _research: Optional[Dict[str, Any]] = None
    if sort == "interest":
        if not has_q:
            raise _Degraded(
                "「按语义相关度排序」需要一个查询词：你打的是什么，它就按什么排",
                kind="interest_needs_query",
                remedy="在搜索框里输入你感兴趣的主题（例如「多智能体协作」），"
                       "排序方式就会自动可选；不想搜就切回「最新」。")
        if not db_path:
            raise _Degraded("语义排序需要库路径，当前未提供",
                            kind="interest_no_db")
        _interest_scores, _interest_status = _semantic_scores(
            db_path, str(filters["q"]))
        if _interest_status["state"] != "ok":
            # ⚠ 后端不可用时**不给**一个按时间排的结果：那会让用户以为
            #   「按相关度搜过了，最新的就是最相关的」。
            raise _Degraded(
                "语义排序不可用：%s" % (_interest_status["error"] or "未知原因"),
                kind="interest_no_backend",
                remedy="检查嵌入服务地址与模型配置。后端不可用时，可把排序切回"
                       "「相关性」进行关键词查询；这不会替代语义检索。")
        # 语义排序在 Python 里做 ⇒ SQL 必须把**全部**候选行取回来再切页。
        # 否则「先取前 20 条再按相似度排」= 只在第一页里挑，翻页会乱。
        # ⚠ 上界而不是「无限」：真库 18741 篇全取回 1~2 秒，面板量级不会更大；
        #   写清楚含义比留个魔法大数好。
        _sql_limit = _INTEREST_FETCH_ALL
        _sql_offset = 0
    elif sort == "research":
        # ── `sort=research`：按「研究相关名次」排 ─────────────────────────
        #
        # ⚖⚠ **这一档不需要查询词** —— 它排的是「与我的研究方向有多相关」，
        # ⚖ 不是「与**这句查询**有多相关」。
        # ⚖ 关注集 = 产品自带的 13 个研究方向（`research_focus_labels()`）。
        #
        # ⚖ 名次在 Python 里算 ⇒ SQL 必须把**全部**候选行取回来再切页，
        # ⚖ 否则「先取前 20 条再算名次」= 只在第一页里排名次 ⇒ 翻页会乱。
        # ⚖ 真库实测：取全库 18,886 行 **0.031 s** + 算名次 **0.170 s**
        # ⚖ ⇒ 合计 0.2 s 量级，与 `sort=interest` 同一档成本。
        _sql_limit = _INTEREST_FETCH_ALL
        _sql_offset = 0
    else:
        _sql_limit, _sql_offset = limit, offset

    arxiv_filter = _arxiv_library_filter(search_text) if has_q else None
    author_lookup = (
        _library_author_lookup(conn, search_text, where, params, cols)
        if has_q and arxiv_filter is None else None
    )
    fq, zh_note = None, None
    if has_q and has_fts and arxiv_filter is None:
        fq, zh_note = _fts_query_bridged(search_text)
    if arxiv_filter is not None:
        id_condition, id_args = arxiv_filter
        where += " AND " + id_condition
        params += id_args
    elif author_lookup and not fq:
        author_sql, author_args = author_lookup
        where += " AND p.id IN (" + author_sql + ")"
        params += author_args

    proj = ", ".join(
        ("p.%s" % c) if c in cols else "NULL AS %s" % c
        for c in ("id", "title", "abstract", "year", "url", "source", "meta_json", "added_at")
    )

    if has_q and arxiv_filter is None and (fq or not author_lookup):
        if not has_fts:
            # ⚠ kind/remedy 与上面那句**刻意不同**：库文件本身是好的，
            #   缺的只是一张索引表。2026-10-03 实测过：前端原来对这里说
            #   「sqlite 打不开或 schema 对不上」，用户会去修一个没坏的库。
            #   而本项目**没有**重建 chunks_fts 的命令
            #   （只有 rebuild_meta_fts.py，它只重建 papers_fts），
            #   ⇒ 唯一可靠的下一步是重新导入。
            raise _Degraded(
                "库里有论文但没有全文索引表（chunks_fts），无法检索",
                kind="no_fts",
                remedy="这个库文件本身没坏，缺的只是一张全文索引表。"
                       "本项目没有重建它的命令，只有重新导入能恢复："
                       "点右上角「导入 PDF」把这批论文重新导一遍。")
        # ⚠ 2026-10-02：中→英桥接。面板这个搜索框是用户**最直接**的
        #   提问入口，而库是英文的。原来直接进 `_fts_query`，
        #   中文提问在英文正文里几乎打不中（实测注意力机制 5 篇 vs
        #   英文 689 篇，差 138 倍）。桥接是「原查询 OR 英文改写」，
        #   只增不减；英文查询和查不到术语的中文查询逐位不变。
        if not fq:
            return {"rows": [], "total": 0, "total_all": 0, "mode": "exact",
                    "zh_bridge": zh_note, "research": _research, "expr": ""}
        cjoin, cguard = _fts_body_parts(has_chunks)
        base_from = ("chunks_fts f JOIN papers p ON p.id = f.paper_id" + cjoin)
        match = "chunks_fts MATCH ?"
        # MATCH 的表名不能写别名 f，必须用表名
        #
        # ⚖⚖ 2026-10-19：命中块字段靠 SQLite 的「裸列取 min/max 那一行」规则
        #   自动来自**这一篇分数最高的那一块**（实测 5/5 与独立查询一致：
        #   chunk_id / rowid / text 全对得上）。
        #   ⚠ 因此列表查询**不取正文** —— 正文是 KB 级字段，每刷新一次最优
        #   就复制一段（实测多花 0.06~0.17 s）—— 正文单独按 chunk_id 取。
        if has_chunks:
            hit_cols = ("MIN(f.rank) AS best_rank, COUNT(*) AS n_hits, "
                        "c.section AS hit_section, c.seq AS hit_seq, "
                        "f.chunk_id AS hit_chunk_id, f.rowid AS hit_rowid")
        else:
            hit_cols = "MIN(f.rank) AS best_rank"
        order = _order_by(sort, cols, True)
        if author_lookup and "p.rowid" in order:
            proj += ", p.rowid AS rowid"
        fts_rows = ("SELECT %s, %s FROM %s WHERE %s%s AND %s GROUP BY p.id"
                    % (proj, hit_cols, base_from, match, cguard, where))
        sql = fts_rows + " ORDER BY %s LIMIT ? OFFSET ?" % order
        # ⚖ 一次扫描出两个数：`n_all`（含参考文献命中）与 `n_body`（只算正文命中）。
        #   差值 = **只在参考文献里命中的篇数**。
        #   ⚠ 用条件聚合而不是跑两条查询：真库 'reinforcement learning'
        #   匹配 23.8 万行，第二条查询要多扫一遍（+0.2 s）。
        # ⚖⚠ 2026-10-20：这里必须用**与列表同一份**正文条件
        #   （`_FTS_BODY_CONDITION`）⇒ 否则「列表 15,507 篇、
        #   计数却报 16,858 篇」这种自相矛盾会重新出现。
        total_sql = ("SELECT COUNT(DISTINCT p.id) AS n_all, "
                     "COUNT(DISTINCT CASE WHEN %s "
                     "THEN p.id END) AS n_body "
                     "FROM %s WHERE %s AND %s"
                     % (_FTS_BODY_CONDITION, base_from, match, where))
        if not has_chunks:
            total_sql = ("SELECT COUNT(DISTINCT p.id) AS n_all, "
                         "COUNT(DISTINCT p.id) AS n_body "
                         "FROM %s WHERE %s AND %s" % (base_from, match, where))
        author_args = []
        if author_lookup:
            author_sql, author_args = author_lookup
            author_cte = "WITH author_hits(id) AS (%s)" % author_sql
            author_hit_cols = "0.0 AS best_rank"
            if has_chunks:
                author_hit_cols += (
                    ", 0 AS n_hits, NULL AS hit_section, NULL AS hit_seq, "
                    "NULL AS hit_chunk_id, NULL AS hit_rowid"
                )
            # Keep body-hit details when the same paper also matches an author.
            sql = (
                "%s, body_hits AS (%s) SELECT * FROM ("
                "SELECT * FROM body_hits UNION ALL "
                "SELECT %s, %s FROM author_hits a JOIN papers p ON p.id=a.id "
                "WHERE NOT EXISTS (SELECT 1 FROM body_hits b WHERE b.id=p.id)"
                ") p ORDER BY %s LIMIT ? OFFSET ?"
                % (author_cte, fts_rows, proj, author_hit_cols, order)
            )
            body_condition = _FTS_BODY_CONDITION if has_chunks else "1"
            total_sql = (
                "%s SELECT COUNT(DISTINCT id), COUNT(DISTINCT CASE WHEN is_body THEN id END) "
                "FROM (SELECT p.id, (%s) AS is_body FROM %s WHERE %s AND %s "
                "UNION ALL SELECT id, 1 FROM author_hits)"
                % (author_cte, body_condition, base_from, match, where)
            )
    else:
        sql = ("SELECT %s FROM papers p WHERE %s ORDER BY %s LIMIT ? OFFSET ?"
               % (proj, where, _order_by(sort, cols, False)))
        total_sql = ("SELECT COUNT(*) AS n_all, COUNT(*) AS n_body "
                     "FROM papers p WHERE %s" % where)
        args = list(params)
        try:
            rows = conn.execute(sql, args + [_sql_limit, _sql_offset]).fetchall()
            row = conn.execute(total_sql, args).fetchone()
        except sqlite3.OperationalError as e:
            raise _Degraded("查询失败（%s）" % type(e).__name__,
                         kind="query_failed") from e
        total = int((row[1] or 0) if row else 0)
        total_all = int((row[0] or 0) if row else 0)
        if sort == "interest":
            rows = _interest_slice(rows, _interest_scores, limit, offset)
        elif sort == "research":
            _research = _research_bundle(conn, rows)
            rows = _research_slice(rows, _research["ranks"], limit, offset)
        return {"rows": rows, "total": total, "total_all": total_all,
                "mode": "exact" if has_q else None, "zh_bridge": None,
                "research": _research, "expr": ""}

    # ── 检索：先精确，空手才放宽 ─────────────────────────────────────
    def _run(expr: str):
        a = author_args + [expr] + params
        try:
            r = conn.execute(sql, a + [_sql_limit, _sql_offset]).fetchall()
            row = conn.execute(total_sql, a).fetchone()
        except sqlite3.OperationalError as e:
            raise _Degraded("查询失败（%s）" % type(e).__name__,
                         kind="query_failed") from e
        # ⚖ 位置取值不用列名：判据里自造的连接有时没设 `row_factory`。
        t = int((row[1] or 0) if row else 0)
        ta = int((row[0] or 0) if row else 0)
        return r, t, ta

    rows, total, total_all = _run(fq)
    expr_used = fq
    mode = "exact"
    # ⚠⚠ 2026-10-04 修：拉丁词级 OR 被标成 `exact`，而界面一个字都不显示。
    #
    #   真实库 837 篇，同一端点 `GET /api/papers?q=`：
    #
    #       查询                    实际表达式                       命中    旧档位
    #       graph neural network    "graph" OR "neural" OR ...        796    exact ← 假
    #       attention mechanism     "attention" OR "mechanism"        689    exact ← 假
    #       dense retrieval         "dense" OR "retrieval"            464    exact ← 假
    #       图神经网络              ("图 神 经 网 络") OR (...)        33    exact ← 真
    #       注意力机制              ("注 意 力 机 制") OR (...)        38    exact ← 真
    #
    #   689 是「**含 attention 这个词**的论文」，不是「讲注意力机制的论文」，
    #   差 18 倍。而中文那条支路早就在用短语（`indexer/search.py`
    #   `_fts_query_bridged` 的 docstring 里 689 vs 38 那组数就是为它准备的），
    #   **用户直接打英文时没走那条路** ⇒ 同一个概念因为打字语言不同
    #   给出 18 倍的结果集，界面还都说「精确匹配」。
    #
    #   两件事一起做（缺一件就是半个修复）：
    #   ① **短语优先**：词级 OR 时先试整串短语，命中就用它（33/38/11/283），
    #      中英两边逐位相同 —— 实测 `attention mechanism` 38 = 「注意力机制」38；
    #   ② **OR 口径必须说出来**：短语一条都不中时回退词级 OR，档位是 `or`，
    #      界面挂「≈ OR 匹配 · N 篇」。静默回退仍然是假精确，只是换了个人看不出来。
    #
    #   ⚠ 为什么用 `is_word_level_or(fq)` 而不是「表达式里有 OR 就算」：
    #     桥接那条路的两片**都是短语**（`("注 意 力 机 制") OR ("attention mechanism")`），
    #     冤判成 OR 口径会训练用户忽略这个标记 —— 标记一旦撒谎就没有价值了。
    if is_word_level_or(fq):
        mode = "or"
        pq = _fts_query_phrase(str(filters["q"]))
        if pq and pq != fq:
            p_rows, p_total, p_all = _run(pq)
            if p_total:
                # ⚠⚠ `total_all` **必须跟着换**。
                #   漏了它 ⇒ `refs_only = total_all - total` 会拿
                #   **OR 表达式的未过滤数**去减**短语表达式的正文数**
                #   ⇒ 报出「只在参考文献命中 11,968 篇」这种
                #   **把两条表达式混起来算出来的假数**（真库实测）。
                # ⚠ 写成两行而不是一个五元组：既有守卫
                #   `tests/repo_hygiene/test_search_match_wiring.py` 盯的是
                #   **源码字面量** `rows, total, mode = r_rows, r_total`
                #   ⇒ 它的意图（档位必须被真改写）保住了，判据一个字不用动。
                rows, total, mode = p_rows, p_total, "exact"
                total_all, expr_used = p_all, pq
    # ⚠⚠ 2026-10-03 修：原来判的是 `if not rows:`，而 `rows` 是**当页**行
    #   （已经过 LIMIT ? OFFSET ?）。于是「翻到精确结果的最后一页之后」
    #   被判成「精确路一条都拿不到」，**整体换成放宽路**。
    #
    #   真库实测（`list_papers(q='人类反馈强化学习', limit=20)`）：
    #       offset=0   count=20 total=57  match='exact'
    #       offset=20  count=20 total=57  match='exact'
    #       offset=40  count=17 total=57  match='exact'
    #       offset=57  count=20 total=385 match='relaxed'   ← 同一查询，第 4 页
    #   第 4 页与第 1 页**零重叠**。三条后果同时发作：
    #     ① 界面把「已按英文检索」那行换成「≈ 已放宽」—— 57 篇精确匹配就在前 3 页，
    #        这是**谎报**（而且 7ca52a5 刚把那个徽章接上，等于给谎报配了个醒目标识）；
    #     ② 分页器从 3 页长成 20 页，第 4~20 页全是放宽结果，却被当成同一列表的延续；
    #     ③ 同一查询因翻页而返回两套 `total` 和两套档位。
    #
    #   判据必须是 `total`（全局命中数，`_run` 里已经算好，零额外开销）：
    #   「精确路有没有命中」是全局问题，不是当页问题。
    if not total:
        # 放宽只在**全库一条都拿不到**时启用。精确有结果就保持精确 ——
        # 换成放宽结果而界面还标着精确，比搜不到更坏。
        from indexer.search import _fts_query_relaxed
        rq = _fts_query_relaxed(str(filters["q"]))
        if rq and rq != fq:
            r_rows, r_total, r_all = _run(rq)
            if r_rows:
                rows, total, mode = r_rows, r_total, "relaxed"
                total_all, expr_used = r_all, rq
    if sort == "interest":
        rows = _interest_slice(rows, _interest_scores, limit, offset)
    elif sort == "research":
        _research = _research_bundle(conn, rows)
        rows = _research_slice(rows, _research["ranks"], limit, offset)
    return {"rows": rows, "total": total, "total_all": total_all,
            "mode": mode, "zh_bridge": zh_note, "research": _research,
            "expr": expr_used}


def _hit_payloads(conn: sqlite3.Connection, expr: str,
                  rows: Sequence[sqlite3.Row],
                  has_chunks: bool = True) -> Dict[str, Dict[str, Any]]:
    """当页每篇论文的**命中块**：原文段落 + 出处 + 分数 + 命中词。

    ## 为什么要有这个

    ⚖ 面板原来只给**篇级**的 `MIN(f.rank)`：用户看到的是「搜到了这篇」，
    ⚖ 看不到「**是哪一段**命中、在哪一节、为什么是这个名次」。
    ⚖ 而检索质量的第一道闸就是「返回的必须是能直接读下去、能直接引用的正文段落」。

    ## 三次查询，各有理由（实测真库 6.5 GB / 1,091,452 块）

    ① 按 `chunk_id` 取正文 —— 当页 20 篇 ⇒ 20 次主键查表，**0.0000 s**。
       ⚠ 正文**不放进列表查询**：那是 KB 级字段，GROUP BY 每刷新一次最优
       就复制一段（实测多花 0.06~0.17 s）。
    ② 按 `rowid` 取 `highlight()` —— 命中词的**权威来源**（引擎自己说
       哪些词命中了，而不是我们在 Python 里猜），**0.0003 s**。
       ⚠⚠ **必须带 `MATCH`**：实测不带时 `highlight()` 返回**空串** ——
       查询成功、行数对、结果却是空的（典型的「看起来成功其实没数据」）。
    ③ 就近的可读上下文 —— 只对「最佳命中不是正文」的那几篇做（实测 ~1/20）。

    ## 命中词的取舍

    `highlight()` 作用在 `chunks_fts.text` 上，那是**空白归一化 + CJK 逐字切分**
    的副本（中文会被切成 '集 体 觅 食'），⚠ 所以单个汉字的命中词**没有信息量**
    ⇒ 只保留非单字的命中词；中文查询若命中的是英文桥接词，命中词就是那些英文词。
    """
    if not rows or not expr or not has_chunks:
        return {}
    # ── 从行里取出「这一篇的最佳命中块」 ──────────────────────────
    picks: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        keys = set(r.keys())
        if "hit_chunk_id" not in keys:
            continue
        cid = r["hit_chunk_id"]
        if cid is None:
            continue
        pid = str(r["id"])
        picks[pid] = {
            "paper_id": pid,
            "chunk_id": int(cid),
            "rowid": int(r["hit_rowid"]) if r["hit_rowid"] is not None else None,
            "section": r["hit_section"] or "",
            "seq": r["hit_seq"],
            "rank": r["best_rank"],
            "n_hits": int(r["n_hits"] or 0) if "n_hits" in keys else 0,
        }
    if not picks:
        return {}

    # ── ① 取正文 ─────────────────────────────────────────────────
    cids = sorted({p["chunk_id"] for p in picks.values()})
    texts: Dict[int, Tuple[str, str, Any]] = {}
    try:
        marks = ",".join("?" * len(cids))
        for row in conn.execute(
                "SELECT id, text, section, seq FROM chunks WHERE id IN (%s)" % marks,
                cids).fetchall():
            texts[int(row[0])] = (row[1] or "", row[2] or "", row[3])
    except sqlite3.DatabaseError:
        return {}

    # ── ② 取命中词 ───────────────────────────────────────────────
    # ⚠⚠ 2026-10-20：**不再用 `highlight()`**。
    #
    # external content 形状下（FTS 的正文存在 `chunks` 里），
    # 索引是按**分段文本**建的、而内容表给的是**原文**
    # ⇒ `highlight()` 的字节偏移**对不上** ⇒ 标记位置乱
    # ⇒ 实测中文查询的命中词从 12 条变成 40 条**错位碎片**
    #   （「强 化 学 习」被切成原文里毫不相干的一段）。
    #
    # ⇒ 改成「**逐短语探针**」：把表达式拆成短语，**每条短语单独问 FTS**
    #   「哪些 rowid 命中它」⇒ **命中与否仍由 FTS 决定**（不是 Python 猜），
    #   再回原文里取片段（带原文的大小写）。
    # ⚖ 两种形状都能用 ⇒ 这条路径**不依赖**库是哪种形状。
    rids = [p["rowid"] for p in picks.values() if p["rowid"] is not None]
    hit_phrases: Dict[int, List[str]] = {}
    if rids:
        hit_phrases = fts_probe_phrases(conn, _expr_phrases(expr), rids)

    out: Dict[str, Dict[str, Any]] = {}
    need_ctx: List[Tuple[str, Dict[str, Any]]] = []
    for pid, p in picks.items():
        text, section, seq = texts.get(p["chunk_id"], ("", p["section"], p["seq"]))
        kind = classify_chunk(text, section or p["section"])
        # ⚖⚠ **判决**（能不能直接引用）与**分类**（这一段是什么）是**两件事**
        #   （2026-10-21 实测后分开，第十三轮）。
        #
        #   ⚖ `kind` 是**事实**：这一段确实含公式区标记 ⇒ 标签照实写「公式区」。
        #   ⚖ `quotable` 是**判决**：**剥掉抽取标记后**，用户读它一眼能不能直接抄。
        #     ⇒ 用的是**聊天腿那把尺子**（`core/chunk_quality.py::is_unquotable`）
        #       ⇒ 两条腿**不许分家**。
        #
        #   ⚖⚠ **为什么必须分开**（真库实测，2026-10-21）：
        #     全库含 C0 控制字符的块 **87,049（7.97%）**；以 `\x00` 开头的 407 块里
        #     **401 块（98.5%）剥掉标记后是正常散文**（闭标记在同一块里）
        #     ⇒ 「含公式区」**不等于**「读不下去」。
        #     面板腿 6 条查询 × 20 张卡片 = **101 张**里 **8 张（7.92%）**的命中块
        #     含公式区标记 ⇒ 照分类说「**不能直接引用**」= **对用户说假话**
        #     （那 8 段逐条读过：7 段确实是散文，1 段是图注文字流）。
        quotable = not is_unquotable(text, section or p["section"])
        terms = _hit_terms_from_phrases(
            hit_phrases.get(p["rowid"], []) if p["rowid"] is not None else [],
            text)
        payload = {
            "kind": kind,
            "quotable": quotable,
            "text": strip_extraction_marks(text)[:_HIT_TEXT_CHARS],
            "truncated": len(text) > _HIT_TEXT_CHARS,
            "section": section or p["section"] or "",
            "seq": p["seq"],
            "rank": p["rank"],
            "terms": terms,
            "n_hits": p["n_hits"],
            "context": None,
        }
        out[pid] = payload
        # ⚠ 最佳命中**不是可读正文**时，另找一段就近的可读正文。
        # ⚠ 那段**不带分数** —— 分数是命中块自己的，不能挂到别的段头上。
        if kind != KIND_BODY:
            need_ctx.append((pid, p))
    if need_ctx:
        for pid, ctx in _hit_contexts(conn, need_ctx).items():
            if pid in out:
                out[pid]["context"] = ctx
    return out


#: ⚠⚠ **2026-10-21 删**：这里原来有一份**私抄的**剥标记实现
#:   （`_CTRL_RE` + `_strip_ctrl`，正则与 `core/chunk_quality.py::_MATH_MARK_RE`
#:   **逐字相同**）。
#:   ⚖ 两份同样的尺子 = 将来必然漂移（本仓记过不止一次「同一个概念散在两处」）。
#:   ⇒ 统一用 `core.chunk_quality.py::strip_extraction_marks`（**唯一一份**），
#:     聊天腿（`app/backend/chat.py`）、探针、判据用的也是它。
#:   ⚖ 剥标记的**理由**（抽取痕迹不该以不可见字符的形式端到用户）：
#:     `chunks.text` 里带着 `\x00…\x01` 这类标记，原样送到前端会在卡片里
#:     显示成不可见字符 —— 界面看着「有一段乱码」，而用户不知道那是抽取痕迹。
#:     剥掉的是**标记**，公式本身还在（那本来就是好内容，见账本
#:     「短块在占召回席位」那节的更正）。


def _hit_terms(marked: str) -> List[str]:
    """从 `highlight()` 的标记里取出命中词（去重、丢掉单个汉字）。

    ⚠ 这是**旧路径**（只有普通 FTS5 形状下 `highlight()` 的偏移才对得上），
    现在只作为「等价性判据的参照物」留着 ——
    产品走的是 `_hit_terms_from_phrases()`（逐短语探针）。
    """
    if not marked:
        return []
    return _归一命中词(re.findall("\x01(.+?)\x02", marked, flags=re.S))


#: MATCH 表达式里的**短语探针**：`"短语"` 或 `"短语" *`（前缀查询）。
#: ⚠ 必须**原样**带着尾随的 `*` ⇒ 前缀查询的命中范围才和原表达式一致。
_EXPR_PHRASE_RE = re.compile(r'"([^"]*)"(?:\s*\*)?')


def _expr_phrases(expr: str) -> List[str]:
    """把 MATCH 表达式拆成短语探针列表（**去重、保序**）。

    ⚖ 表达式都是「引号短语」的 OR 组合（`"a" OR "b"`、`("x") OR ("y z")`）
    ⇒ 正则抽得出全部短语。
    ⚠ 抽不出的部分（理论上不存在）**不猜** ⇒ 宁可少一条命中词，
    也不能编一条出来。
    """
    out: List[str] = []
    seen = set()
    for m in _EXPR_PHRASE_RE.finditer(expr or ""):
        probe = m.group(0)
        if probe in seen:
            continue
        seen.add(probe)
        out.append(probe)
    return out


def _hit_terms_from_phrases(phrases: Sequence[str], raw_text: str) -> List[str]:
    """从「命中的短语」+ 原文算出命中词（与 `highlight()` 路径**同口径**）。

    ⚖ 短语是 FTS 说的（探针查询的结果）⇒ 这里只负责
    **把短语还原成原文里的写法**（大小写照原文）。
    ⚠ 还原不出来（原文与分段文本的标点差异等）⇒ **退回查询里的写法**，
    ⛔ 绝不编一个片段出来。
    """
    if not phrases:
        return []
    # ⚠⚠ 2026-10-20：**函数内**导入，不要用模块级的那个。
    #   模块级那一份是别人正在改的 import 块 ⇒ 跟着走会踩到
    #   「我这笔提交单独 checkout 出来就 NameError」——
    #   2026-10-20 实测踩过：暂存区那一版验出来 9 条红，根因就是这里
    #   依赖了一个**还没提交**的 `cjk_segment` 导入。
    #   ⚖ 本仓已有同款做法（`db/fts_shape.py` 也是函数内延迟导入）。
    from indexer.search import cjk_segment
    seg = cjk_segment(raw_text or "")
    low = seg.lower()
    raws: List[str] = []
    for probe in phrases:
        inner = re.findall(r'"([^"]*)"', probe)
        p = inner[0] if inner else probe
        if not p:
            continue
        i = low.find(p.lower())
        if i >= 0:
            raws.append(seg[i:i + len(p)])
        else:
            raws.append(p)
    return _归一命中词(raws)


def _归一命中词(raws: Iterable[str]) -> List[str]:
    """命中词的共同口径：去重、丢掉单个汉字、最多 6 条。

    ⚖ 单个汉字没有信息量（中文被逐字切分，逐字命中是常态）⇒ 丢掉。
    """
    seen = set()
    out: List[str] = []
    for raw in raws:
        t = (raw or "").strip()
        if not t:
            continue
        # ⚠ 单个汉字没有信息量（中文被逐字切分，逐字命中是常态）。
        if len(t) == 1 and ("\u4e00" <= t <= "\u9fff"):
            continue
        key = t.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(t)
        if len(out) >= 6:
            break
    return out


def _hit_contexts(conn: sqlite3.Connection,
                  items: Sequence[Tuple[str, Dict[str, Any]]]
                  ) -> Dict[str, Dict[str, Any]]:
    """给「最佳命中不是正文」的那几篇，各找一段**就近的可读正文**。

    ⚠ 不带分数、不带命中词 —— 它不是命中块本身，只是「能读下去」的上下文。

    ⚠⚠⚠ **这里的闸门为什么按「带标记的原文」分类**（2026-10-21 实测后**刻意不改**）

    ⚖ 候选方案：改成「按**剥掉标记后**的内容分类」⇒ 带公式区标记的正文块
      就能当就近正文。
    ⚖ **实测（真库 · 8 例需要就近正文的卡片）：新闸门改了 4 例，其中 ≥2 例
      选到了更差的块** —— 旧闸门选的是
      `2.2 H-step: Failure-Conditioned Harness Search…`（可读），
      新闸门选的是 `gFM7BgyuoQwOa0AICY3iGV3hzhPivDsfi9aCk8cwx84nz8hBo2o</latexit>…`
      （base64 残渣）⇒ **净亏** ⇒ 这条路**不走**。
    ⚖ **两个问题的判据本来就不同**：
      · 「这段能不能直接引用」⇒ 剥掉标记后判（用户**读**它）
      · 「拿哪一块当就近正文」⇒ 按**原文**分类（界面要一段**干净**的正文，
        公式区不是正文）
    ⚖⇒ 判决（`quotable`）与**上下文选取**各用各的尺子，**不许互相套用**。
    """
    out: Dict[str, Dict[str, Any]] = {}
    for pid, p in items:
        seq = p.get("seq")
        if seq is None:
            continue
        try:
            rows = conn.execute(
                "SELECT text, section, seq FROM chunks "
                "WHERE paper_id = ? AND seq BETWEEN ? AND ? AND id != ? "
                "ORDER BY ABS(seq - ?) LIMIT 6",
                (p["paper_id"], int(seq) - _HIT_CTX_SPAN, int(seq) + _HIT_CTX_SPAN,
                 p["chunk_id"], int(seq))).fetchall()
        except sqlite3.DatabaseError:
            continue
        # ⚠⚠ 不能 `LIMIT 1` 完事：最近的那块**可能也是公式区**
        #   （实测 seq=9 与 seq=10 都是 math 块）⇒ 取回几块再挑第一段可读的。
        for row in rows:
            text, section, cseq = row[0] or "", row[1] or "", row[2]
            if classify_chunk(text, section) != KIND_BODY:
                continue
            out[pid] = {"text": strip_extraction_marks(text)[:_HIT_TEXT_CHARS],
                        "section": section or "", "seq": cseq}
            break
    return out


def _author_map(conn: sqlite3.Connection, paper_ids: Sequence[str],
                tables: Set[str]) -> Dict[str, List[str]]:
    """一批论文的作者，**一次查询**取回（不是每篇查一次）。

    拿不到时返回空 dict，调用方回落到 meta_json 里的 authors
    ——`db/dpr_source.ingest_dpr` 实际只写 meta_json，不写 authors/paper_authors。
    """
    if not paper_ids or not {"paper_authors", "authors"} <= tables:
        return {}
    marks = ",".join("?" * len(paper_ids))
    try:
        rows = conn.execute(
            "SELECT pa.paper_id, a.name FROM paper_authors pa "
            "JOIN authors a ON a.id = pa.author_id "
            "WHERE pa.paper_id IN (%s) ORDER BY pa.paper_id, pa.position" % marks,
            list(paper_ids)).fetchall()
    except sqlite3.DatabaseError:
        return {}
    out: Dict[str, List[str]] = {}
    for pid, name in rows:
        if name:
            out.setdefault(pid, []).append(str(name))
    return out


def export_papers_bibtex(q: Optional[str] = None, year: Optional[str] = None,
                         category: Optional[str] = None, source: Optional[str] = None,
                         venue: Optional[str] = None, ptype: Optional[str] = None,
                         task: Optional[str] = None, method: Optional[str] = None,
                         body_grade: Optional[str] = None,
                         added: Optional[str] = None,
                         cap: Optional[int] = None, download: int = 0) -> Any:
    """GET /api/papers/export.bib —— 把**当前筛选结果**导成 BibTeX。

    ## 为什么走 `_query_papers` 而不是自己写 SQL

    「导出当前筛选结果」必须和界面上看到的**完全一致**：同一个 `q`、
    同样的四个维度筛选、同样的中→英桥接。自己另写一条查询必然和
    `list_papers` 分叉，然后用户会发现「导出来的比屏幕上多/少」。

    唯一刻意的差别是**不分页**：`list_papers` 受 `MAX_LIMIT = 100` 限制
    （列表端点的分页上限），而导出要的是整个筛选结果，所以走独立的
    `cap`，默认 `BIBTEX_MAX_ROWS`。

    ## 如实回传
    `count` / `total` / `truncated` 一并返回。被上限截断时 .bib 顶部
    也会插一行 `%%` 注释说明少了多少 —— 悄悄只给前 N 篇是最难发现的骗人。
    """
    from app.backend.export import (BIBTEX_MAX_ROWS, paper_rows_to_bibtex)
    from fastapi.responses import Response
    from urllib.parse import quote

    cap_n, err = _parse_int(cap, "cap", 1, BIBTEX_MAX_ROWS, BIBTEX_MAX_ROWS)
    if err:
        return JSONResponse(status_code=400, content={"status": "error", "error": err})

    filters = {"q": (q or "").strip() or None, "year": _parse_int(year, "year", 1000, 9999, None)[0],
               "category": (category or "").strip() or None,
               "source": (source or "").strip() or None}
    for dim in CATS_DIMS:
        raw = {"venue": venue, "ptype": ptype, "task": task, "method": method}[dim]
        filters[dim] = (raw or "").strip() or None
    # ⚖⚠⚠ **导出必须与列表同一套筛选**（本轮修的缺口）：
    #   前端 `addFilterParams` 把**全部**维度写进 query 串（列表与导出共用）
    #   ⇒ 后端导出若不接这两个维度，用户在界面上筛了「只有摘要」/某个入库日，
    #   导出的 BibTeX 却还是**全库** ⇒ 屏幕上是 3 篇、文件里是 18,962 篇。
    #   ⚖ 本函数自己的 docstring 就写着「必须和界面上看到的**完全一致**」
    #   ⇒ 上一轮加了 `body_grade` 却没有接这里 ⇒ 那是**自己破了自己的承诺**。
    bg = (str(body_grade).strip() if body_grade is not None else "")
    if bg and bg not in BODY_GRADES:
        return JSONResponse(status_code=400, content={
            "status": "error",
            "error": "body_grade（正文档这一维）只能是 %s 之一，收到 %r"
                      % (" / ".join(BODY_GRADES), bg)})
    filters["body_grade"] = bg or None
    ad, ad_err = _parse_added_date(added)
    if ad_err:
        return JSONResponse(status_code=400, content={
            "status": "error", "error": ad_err})
    filters["added"] = ad

    try:
        conn = _connect(db_path())
    except _Degraded as d:
        return _degraded_envelope(d.reason, d.kind, d.remedy, papers=[], count=0, total=0,
                                  offset=0, limit=cap_n, match=None, zh_bridge=None,
                                  facets={"year": {}, "category": {}, "source": {},
                                          "cats": {d: {} for d in CATS_DIMS},
                                          # ⚖ 「正文档」这一维在降级路径**没有真的查**
                                          #   ⇒ 给空 dict（前端看到空就不画这一组）；
                                          #   ⛔ 不给 0 —— 0 会被读成「查过，确实 0 篇」。
                                          "body_grade": {},
                                          # ⚖ 「入库日期」这一维同理（没查 ⇒ 空 dict）
                                          "added": {}})
    try:
        tables = _tables(conn)
        cols = _columns(conn, "papers")
        if "papers" not in tables or not {"id", "title"} <= cols:
            raise _Degraded("库里没有可用的 papers 表",
                             kind="no_papers",
                             remedy="这个文件不是本应用建的库（或已损坏）。"
                                    "点右上角「导入 PDF」重建一份。")
        # ⚖⚠ venue 这一维的**反查表**：导出必须与列表**同一套筛选**
        #   （否则「筛了 venue=ICML、导出的却是全库」⇒ 自己破了自己的承诺）。
        _attach_venue_raws(conn, filters)
        _q = _query_papers(
            conn, filters, "date", cap_n, 0, cols,
            has_fts="chunks_fts" in tables, has_chunks=_can_body(conn, tables))
        rows, total, match_mode, zh_bridge = (
            _q["rows"], _q["total"], _q["mode"], _q["zh_bridge"])
        authors = _author_map(conn, [r["id"] for r in rows], tables)
        nchunks = _chunk_counts(conn, [r["id"] for r in rows]) or {}
        # ⚠ `venue` 不在 `_query_papers` 的投影里（它固定只选 8 列，
        #   `list_papers` 也在用，改它会动到列表端点的行为）。
        #   不补这一次查询的话 venue 恒为 None ⇒ 所有 Nature / ACL 的论文
        #   都会被导成 `@misc`，**筛选 venue=Nature 却导出成预印本**。
        #   那是拿真库跑出来的，纯 dict 夹具测不到。
        venues = _venue_map(conn, [r["id"] for r in rows], cols)
        payload = []
        for r in rows:
            meta = _meta_of(r, cols)
            names = authors.get(r["id"]) or [
                str(a).strip() for a in (meta.get("authors") or [])
                if isinstance(meta.get("authors"), list) and str(a).strip()]
            # ⚠ 按**行自己的键**取，不是按 `cols`（表的全部列）。
            #   `_query_papers` 的 SELECT 只选了一部分列，
            #   拿表列名去 `r[c]` 会 IndexError —— 这是拿真库跑出来的，
            #   纯 dict 夹具的单元测试永远碰不到（2026-10-02）。
            have = set(r.keys())
            d = {c: r[c] for c in ("id", "title", "year", "url", "source")
                 if c in have}
            d["venue"] = venues.get(r["id"])
            d["meta_json"] = meta
            d["_authors"] = names
            d["_readable"] = _has_fulltext(meta) or nchunks.get(r["id"], 0) > 0
            payload.append(d)
    finally:
        try:
            conn.close()
        except (sqlite3.Error, OSError):
            pass

    from app.backend.export import (build_incomplete_notice, bibtex_entry_gaps,
                                    row_to_bibtex_entry)
    entries: List[str] = []
    seen: Dict[str, int] = {}
    gaps: List[Tuple[str, str]] = []
    for d in payload:
        row = {k: v for k, v in d.items() if not k.startswith("_")}
        e = row_to_bibtex_entry(row, authors=d["_authors"])
        missing = bibtex_entry_gaps(row, authors=d["_authors"])
        m = re.match(r"@\w+\{([^,]+),", e)
        base = m.group(1) if m else "untitled"
        seen[base] = seen.get(base, 0) + 1
        if seen[base] > 1:
            e = e.replace(f"{{{base},", f"{{{base}{chr(ord('a') + seen[base] - 2)},", 1)
            base = f"{base}{chr(ord('a') + seen[base] - 2)}"
        if missing:
            # ⚠ key 要记**去重之后**的那个：同一标题同年的两篇会拿到
            #   `x2020foo` / `x2020fooa`，说明里写前者会让用户在文件里搜不到。
            gaps.append((base, "、".join(missing)))
        entries.append(e)
    kept = len(entries)
    text = "\n\n".join(entries)
    truncated = total > kept
    if truncated:
        from app.backend.export import BIBTEX_TRUNCATED_NOTICE
        text = BIBTEX_TRUNCATED_NOTICE.format(kept=kept, total=total) + "\n" + text
    # ⚠⚠ 2026-10-04：「有 N 条引用是残的」这件事必须跟着 .bib 走。
    #   用户点了导出之后，界面上那行字**已经不在他视线里**了 ——
    #   他打开的是编辑器里那个文件。静默交付一份含残条目的参考文献表，
    #   等于把「[?] / Anonymous」推到他的稿子里才发现。
    #   实测真库 837 篇里有 3 条（无作者无年份，条目退化成 @misc）。
    notice = build_incomplete_notice(gaps, kept)
    if notice:
        text = notice + "\n" + text

    if download:
        fname = "papers.bib"
        return Response(
            content=text.encode("utf-8"),
            media_type="application/x-bibtex; charset=utf-8",
            headers={"Content-Disposition":
                     f'attachment; filename="{fname}"; filename*=UTF-8\'\'{quote(fname, safe="")}'})
    return {
        "status": "ok", "filename": "papers.bib", "content": text,
        "media_type": "application/x-bibtex; charset=utf-8",
        "count": kept, "total": total, "truncated": truncated,
        "match": match_mode, "zh_bridge": zh_bridge,
        # ⚠ 2026-10-04：与 .bib 里的说明块**同源**（同一个 gaps 列表）。
        #   界面上那行字让用户在**下载之前**就知道，.bib 里的说明让用户在
        #   **打开文件之后**也知道 —— 两个时刻都要说，缺一个就有一处静默。
        "incomplete": len(gaps),
        "incomplete_entries": [{"key": k, "missing": m} for k, m in gaps[:8]],
    }


def _venue_map(conn: sqlite3.Connection, paper_ids: Sequence[str],
               cols: Set[str]) -> Dict[str, str]:
    """一批论文的 venue，**一次查询**取回（不是每篇查一次）。

    单独存在是因为 `_query_papers` 的投影里没有 `venue`（它固定只选
    8 列，`list_papers` 也在用）。BibTeX 导出需要它判条目类型，
    缺了会把期刊论文导成预印本。
    """
    if not paper_ids or "venue" not in cols:
        return {}
    marks = ",".join("?" * len(paper_ids))
    try:
        rows = conn.execute(
            "SELECT id, venue FROM papers WHERE id IN (%s)" % marks,
            list(paper_ids)).fetchall()
    except sqlite3.DatabaseError:
        return {}
    return {r["id"]: str(r["venue"]).strip() for r in rows
            if r["venue"] and str(r["venue"]).strip()}


#: ⚖⚖ **「正文档」这一维的阈值搬去了 `core/research_rank.py`**（2026-10-21）：
#:   名次那一轴换成「正文档」之后，「按块数现算档位」有**两个**调用方
#:   （卡片徽章 `body_grade` 与名次那一轴）⇒ 阈值与档位判定必须**只有一份**
#:   （抄一份必然漂 —— 本项目记过不止一次「同一个概念散在两处」的事故）。
#: ⚖ 阈值仍是量出来的那个 **4**（真库块数分布双峰，谷底在 4~19 块之间），
#:   理由与实测数据见 `core/research_rank.py::BODY_FULLTEXT_MIN_CHUNKS`。
#: ⚖ 本文件**继续用这个名字**（下面还有多处引用）⇒ 外部 import 不断。

#: 「**正文档**」这一维的三个取值。
#:
#: ⚖⚠ **与前端同一套词**（不引入第二套词表）：`body_grade` 字段、URL 参数
#:   `body_grade=`、facet 维度名 `body_grade`、前端映射 `bodyGradeLabel`
#:   ⇒ 全部用这三个值。
#:
#: ⚖⚠ **为什么叫「正文档」而不是「证据档」**（2026-10-20 查实）：
#:   仓库里「证据档」**早就有**明确含义 —— `core/research_rank.py` 的
#:   `chunk_basis`（fulltext / abstract / metadata / unknown），
#:   是研究相关名次三轴之一（权重 0.15）。
#:   ⇒ 两个词各指一件事，别混：
#:     · **正文档**（本维 / `body_grade`）= **库里现在有没有正文**（按块数现算）
#:     · **证据档**（`chunk_basis`）    = **入库那一刻**的抽取来源（记在 meta_json）
#:   真库实测两者 **99.96% 一致**（18,962 篇里 9 篇错位，错位处正文档全对），
#:   但机制不同 ⇒ 筛选按「库里现在有什么」说。
BODY_GRADES = ("body", "abstract_only", "none")

#: 「**入库日期**」这一维的取值格式（`YYYY-MM-DD`，**本地日**）。
#:
#: ⚖⚠ **为什么必须是本地日**：`papers.added_at` 存的是 **UTC**
#:   （schema 默认 `datetime('now')`；实测本机 08:34 UTC = 16:34 本地，差 8 小时）
#:   ⇒ 用户说的「今天」是**本地日** ⇒ 按 UTC 分日会把
#:   「昨晚到今早入库的」算到前一天（真库实测 10-19：UTC 73 篇 vs 本地 89 篇）。
#: ⚖ **形状与日历都要过**（`2026-13-40` 过得了正则、却不是存在的日期）
#:   ⇒ 由 `_parse_added_date` 用 `datetime.strptime` 判 ⇒ 明确 400。
#:   ⚖ 若放它过去，SQLite 的 `date()` 会把它当成**匹配不到任何论文**的一天
#:   ⇒ 界面显示 0 篇 ⇒ 用户以为自己筛的那天「一篇都没有」，其实是**非法输入**。
_ADDED_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _parse_added_date(value: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    """校验「入库日期」这一维的取值 ⇒ 返回 `(日期, 错误信息)`。

    ⚖⚠ **列表与导出必须同一套校验**（前端两个入口共用同一份 query 串）
    ⇒ 校验逻辑**只写这一处**，两处都调它
    ⇒ 否则「列表拒了、导出放行」⇒ 同一份筛选在两个出口**两套口径**。
    ⚖ 空值 = **不筛**（与其它维度一致）⇒ 不报错。

    校验两件事：
      ① **形状**：`YYYY-MM-DD`；
      ② **日历**：形状对 ≠ 日期存在（`2026-13-40` 过得了正则）⇒ 也要拒。
    """
    raw = (str(value).strip() if value is not None else "")
    if not raw:
        return None, None
    if not _ADDED_DATE_RE.match(raw):
        return None, ("added（入库日期这一维）必须是 YYYY-MM-DD，收到 %r" % (value,))
    try:
        datetime.strptime(raw, "%Y-%m-%d")
    except ValueError:
        return None, ("added（入库日期这一维）不是存在的日期：%r" % (value,))
    return raw, None


def _summary(row: sqlite3.Row, cols: Set[str], meta: Dict[str, Any],
             authors: Sequence[str], chunk_count: Optional[int] = 0) -> Dict[str, Any]:
    """Row + 已解析的 meta → PaperSummary。**不含全文**（全文是独立端点）。

    `chunk_count` 让「这篇能不能读到全文」成为**后端的一个事实**，
    而不是让前端去猜（2026-10-02）。

    为什么必须由后端给：导入 PDF 的论文**根本没有 .txt 文件**，
    全文被切块存在 `chunks` 表里（实测真库有 3 篇这种）。
    原来只有 `has_fulltext`（= 有 .txt 文件），前端据此决定
    「看全文」按钮渲不渲染 ⇒ 那 3 篇的按钮**永远不出现**，
    详情页还如实（但错误地）写着「这篇只有卡片，没有全文文件」。

    讽刺的是 `get_fulltext()` 里从 chunks 重建的分支 2026-10-01 就写好了
    （`library.py:1337-1346` 的注释记着实测过程）——**端点修好了，
    界面到不了**，又是一次「消费者写好了不代表用户能用」。
    """
    has_ft = _has_fulltext(meta)
    n_chunks = int(chunk_count or 0)
    if has_ft:
        kind = "txt"
    elif n_chunks > 0:
        kind = "chunks"
    else:
        kind = "none"
    # ⚠⚠ 2026-10-20 补：**正文档**（界面四件事第 ① 件的第一档）。
    #   用户原话：「每张标明这篇是**读了正文**、**只有摘要**，还是还缺向量」。
    #   ⇒ 前两档在这里，第三档（向量）是 `vector` 字段。
    #
    # 🔴🔴 **病根：原来的 `kind` 只看「块数 > 0」** ⇒
    #   真库实测：全库 18,962 篇里 **2,999 篇（15.8%）** 的块数只有 1~3 块，
    #   块内容**就是标题 + 摘要**（抽样逐条看过：`arxiv:2605.07821` 1 块 1,614 字；
    #   `cvf:Han_TV2TV_…` 3 块 = 标题 72 字 + 摘要两段 1,800/416 字）。
    #   而其余 15,939 篇（84.1%）块数 ≥ 20、正文完整。
    #   ⇒ 那 2,999 篇被 `kind = "chunks"` 算成「**有正文**」
    #   ⇒ 论文库卡片上的「有全文 / 仅片段 / 仅卡片」徽章对它们**不亮警示档**
    #   ⇒ 界面上**看不出**这 15.8% 的论文其实只有摘要可引。
    #
    # ⚖ **阈值是量出来的**（块数分布是双峰，谷底极清晰）：
    #   1 块 2,278 · 2 块 367 · 3 块 354 · **4~19 块只有 24 篇** · ≥20 块 15,939
    #   ⇒ 阈值取 4（块数 < 4 ⇒ 摘要级）。换「块总字符 < 5,000 / 10,000 / 20,000」
    #     三档口径算出来是 3,001 / 3,001 / 3,009 篇 ⇒ 最多差 8 篇（0.27%）⇒ 结论稳。
    #   ⚖ **按块数判、不按磁盘 .txt 判**：那 2,999 篇里有 23 篇另有磁盘全文
    #     （全文可读但**库里只索引了摘要**）⇒ 检索侧能引的仍然只有摘要
    #     ⇒ 正文档要按**库里有什么**说，不是按磁盘上有什么。
    # ⚖⚖ 档位判定**只有一份**（`core.research_rank.body_grade_of`）：
    #   卡片徽章与名次那一轴共用 ⇒ 同一张卡片上不可能出现
    #   「徽章说只有摘要、名次说读过正文」（2026-10-21 换轴前真库有 7 篇打架）。
    body_grade = body_grade_of(n_chunks) if chunk_count is not None else None
    return {
        "id": row["id"] if "id" in cols else "",
        "title": (row["title"] if "title" in cols and row["title"] else ""),
        "title_zh": str(meta.get("title_zh") or "").strip(),
        "authors": list(authors),
        "year": row["year"] if "year" in cols else None,
        "abstract": (row["abstract"] if "abstract" in cols and row["abstract"] else ""),
        "url": (row["url"] if "url" in cols and row["url"] else ""),
        "source": (row["source"] if "source" in cols and row["source"] else ""),
        "score": _score_of(meta),
        # ⚠ `score` 是**历史遗留字段，量纲不统一**（2026-10-06 实测真库 786 篇）：
        #     0-1 分制 354 篇（DPR 知识卡的评测分）
        #     1-10 分制 430 篇
        #     恰好 1.0、判不出档的 2 篇 → unknown
        #   前端若统一标「评分 N」，同一列里 0.8 与 9.0 并排 ⇒ 无法比较。
        #   ⇒ 这里**只加标记、不改原值**（改 `score` 会打破既有消费者与判据），
        #     由前端按量纲选说法。
        "score_scale": _score_scale_of(meta),
        "categories": _categories_of(meta),
        "has_fulltext": has_ft,
        # 「能不能读到全文」——前端门控只看这个，不再自己拼条件
        "readable": kind != "none",
        # 全文从哪来：txt 文件 / 由 chunks 重建 / 什么都没有
        "fulltext_kind": kind,
        # ⚠⚠ 2026-10-20 补：**正文档**（body / abstract_only / none）。
        #   ⛔ 与 `fulltext_kind` 是**两件事**，不许合并：
        #     fulltext_kind = 全文能从哪来（txt / chunks / 什么都没有）
        #     body_grade    = 库里**有没有正文**（读了正文 / 只有摘要 / 什么都没有）
        #   「有块」≠「有正文」—— 那 2,999 篇只有 1~3 块，块内容就是摘要。
        "body_grade": body_grade,
        "chunk_count": n_chunks,
        "added_at": (row["added_at"] if "added_at" in cols and row["added_at"] else ""),
    }


# ── 全文切片 ──


def _section_slice(text: str, section: str, *, exact: bool = False) -> Optional[str]:
    """从 markdown 全文里切出某个 `## 小节` 的正文（到同级或更高级标题为止）。

    返回 None = 没这个标题。标题比对先精确（忽略大小写），再退化到包含。
    """
    heads = [(m.start(), m.end(), len(m.group(0)) - len(m.group(0).lstrip("#")),
              m.group(1).strip()) for m in _SEC_HEAD_RE.finditer(text)]
    if not heads:
        return None
    want = section.strip()
    hit = None
    for h in heads:
        if h[3].casefold() == want.casefold():
            hit = h
            break
    if hit is None and not exact:
        for h in heads:
            if want.lower() in h[3].lower():
                hit = h
                break
    if hit is None:
        return None
    level = hit[2]
    body_start = hit[1]
    body_end = len(text)
    for h in heads:
        if h[0] >= hit[1] and h[2] <= level:
            body_end = h[0]
            break
    return text[body_start:body_end].strip()


def _match_section_rows(rows: List[Any], want: str, *, exact: bool = False) -> Tuple[List[str], List[str]]:
    """在 chunks 行里找 `want` 那一节。返回 `(正文片段列表, 命中的小节名列表)`。

    ## 为什么先精确后包含（2026-10-02）

    原来只有一层 `want.lower() in section.lower()`，也就是**单向子串**。
    后果（真库实测 107 篇中招）：列表里给的是**精确名**，用户点下来
    原样传回，却会多带出别的节：
      · `2305.16291v1` 点 `Method`  →  同时命中 `2 Method`
      · `2507.16473v1` 点 `Abstract` → 命中 6 个不同小节
      · `2606.31320v1` 一个两字母名 `it` → 命中 8 个小节
    界面上标题写着 `Method`，正文里混着别的小节，不报错、不提示，
    看起来像「这一节本来就这么长」。

    现在：**先按名字精确匹配（忽略大小写与首尾空白）**，
    精确命中就用精确的那一个；一个都没命中才退回包含 ——
    这样用户手输片段仍然能用，但「点列表里的名字」不再多给东西。
    返回命中的**名字列表**而不是个数，是为了让上层能把
    「这次合并了哪几节」如实显示出来。
    """
    wl = str(want).strip().lower()

    def _usable(r: Any) -> bool:
        # r 是 `SELECT seq, text, section FROM chunks`：1=text 2=section
        return bool(r[2] and str(r[1]).strip()
                    and is_plausible_section_name(r[2]))

    matches = [r for r in rows if _usable(r) and str(r[2]).strip().lower() == wl]
    picked = matches if matches or exact else [
        r for r in rows if _usable(r) and wl in str(r[2]).strip().lower()]
    # 保持首次出现的顺序（rows 已按 seq 排序），去重保序
    seen: Set[str] = set()
    names: List[str] = []
    for r in picked:
        n = str(r[2]).strip()
        if n not in seen:
            seen.add(n)
            names.append(n)
    return [str(r[1]) for r in picked], names


def _pick_section(full: str, want: str,
                  rows: Optional[List[Any]] = None, *, exact: bool = False
                  ) -> Tuple[str, bool, List[str]]:
    """按小节名切正文。返回 `(正文, section_missing, 命中的小节名列表)`。

    ⚠ 为什么提成共用函数（2026-10-02）：这两级过滤**必须**同时作用于
    两条全文路径（chunks 重建 / .txt），而第一版只写在 chunks 那条上，
    于是两条路径对同一个 section 名给出不同答案。

    真库实测的现场：`meta_json` 的 834 篇全部是「英文正文 + 末尾中文卡」的
    .txt，全文只有 3 个 `##` 标题（TL;DR / 研究背景与动机 / 方法），
    英文正文 900+ 行一个标题都没有。而小节列表来自 `chunks.section`
    （2607.17560v1 有 94 个真名：Abstract / Introduction / Method…）。
    列表用 `chunks.section`、过滤用 markdown `^#{1,6}`，两个真相源 ——
    界面上列出 94 个小节，用户点 `Abstract` 得到 `section_missing=true`、
    `chars=0`。只有摘要卡恰好也叫 `## Abstract` 时才碰巧命中。

    两级顺序不能反：
      ① `chunks.section`（`_sections_of` 列的就是它 —— **列表与过滤必须同源**）
      ② markdown `## 小节`（老库 chunks.section 全空时的兜底）

    ① 的匹配口径见 `_match_section_rows`：**先精确后包含**
    （这份 docstring 原来写「双向包含」，而代码是单向子串 —— 文档与实现分家了）。
    页码尾巴那种（`4 Discussion 506`）名字原样传回来即可精确命中。
    """
    if not want:
        return full, False, []
    # ⚠ 闸门必须落在**被请求的名字本身**上，不能只落在 chunks 行上。
    #   否则会留下一处不一致：`is_plausible_section_name` 拒掉的名字不在列表里，
    #   而用户手输 `?section=100%` 却还能通过 markdown 兜底取到内容
    #   （实测 2607.17560v1 返回 1920 字）——「列表里没有、却能取到」，
    #   比脏名字本身更怪。列表与过滤必须是同一套判据，一条也不差。
    if not is_plausible_section_name(want):
        return "", True, []
    if rows:
        # rows 是 `SELECT seq, text, section FROM chunks ...` 的结果，
        # 下标固定：0=seq 1=text 2=section（与 `_fulltext_from_chunks` 同一条 SQL）。
        #
        # ⚠ `is_plausible_section_name` 这一层是**必需**的，不能省：
        #   列表（`_sections_of`）已经滤掉脏名字，如果过滤时还认它们，
        #   就会出现「列表里没有、但你手输 ?section=100% 却能取到内容」——
        #   比脏名字本身更怪。**列表与过滤必须同一套判据。**
        picked, names = _match_section_rows(rows, want, exact=exact)
        if picked:
            return "\n\n".join(x.strip() for x in picked), False, names
    if exact and rows and any(is_plausible_section_name(row[2]) for row in rows):
        return "", True, []
    sliced = _section_slice(full, want, exact=exact)
    if sliced is None:
        return "", True, []
    return sliced, False, [str(want).strip()]


# ── 端点实现 ──


def _degraded_envelope(reason: str, kind: str = "unknown",
                       remedy: str = "", **extra: Any) -> Dict[str, Any]:
    base = {
        "status": "ok",
        "degraded": True,
        "degraded_reason": reason,
        # ⚠ 2026-10-03：`kind` + `remedy`。
        #   `remedy` 为**空串**是有意义的信号 =「这一种我给不出可靠的下一步」，
        #   前端此时**只显示原因、不给任何指令** ——
        #   那比编一句「重试一下」或「换个库」诚实得多。
        "degraded_kind": str(kind or "unknown"),
        "degraded_remedy": str(remedy or ""),
        "db_exists": db_path().is_file(),
        # 把"本进程实际在读哪个文件"告诉前端。
        #
        # 为什么必须给：打包成 .app 后 data_root() 变成
        # ~/Library/Application Support/ResearchAssistant/，而
        # `python3 scripts/papers/ingest_dpr.py` 在项目根跑时写的是 memory_store/papers.db
        # —— **两处不是同一个文件**。不给路径的话，用户照着空态提示导入完，
        # app 依然显示空库，而且会以为是自己操作错了。
        "db_path": str(db_path()),
    }
    base.update(extra)
    return base


def _metadata_search_filters(filters: Dict[str, Any], tables: Set[str]
                             ) -> Tuple[Dict[str, Any], Optional[str]]:
    query = filters["q"]
    result = {**filters, "q": None, "metadata_query": query}
    if "papers_fts" in tables:
        result["metadata_expr"] = _fts_query_phrase(query) or _fts_query(query)
        return result, None
    return result, "缺少题名和摘要索引，当前只能按完整题名或论文 ID 匹配"


def _combined_research_search(
    conn: sqlite3.Connection, filters: Dict[str, Any], cols: Set[str], tables: Set[str],
    has_chunks: bool, limit: int, offset: int,
) -> Tuple[Dict[str, Any], Dict[str, Any], Optional[str]]:
    """Rank the union once and reuse the effective searches for facet counts."""
    query = filters["q"]
    metadata_filters, reason = _metadata_search_filters(filters, tables)
    try:
        body = _query_papers(conn, filters, "date", -1, 0, cols,
                            has_fts="chunks_fts" in tables, has_chunks=has_chunks)
    except _Degraded as exc:
        body = None
        reason = exc.reason

    try:
        metadata = _query_papers(conn, metadata_filters, "date", -1, 0, cols,
                                has_fts=False, has_chunks=has_chunks)
    except _Degraded as exc:
        if body is None:
            raise
        metadata = None
        reason = exc.reason

    # A paper in both sets keeps its body-hit columns and takes only one rank.
    rows = {str(row["id"]): row for row in (body or {}).get("rows", [])}
    for row in (metadata or {}).get("rows", []):
        rows.setdefault(str(row["id"]), row)
    candidates = list(rows.values())
    research = _research_bundle(conn, candidates)

    # Facets may omit their own filters, so reuse the queries, not the filtered IDs.
    lookups: List[Tuple[str, List[Any]]] = []
    if metadata is not None:
        condition, args = _metadata_match(query, metadata_filters.get("metadata_expr") or "")
        lookups.append(("SELECT p.id FROM papers p WHERE " + condition, args))
    if body is not None:
        arxiv = _arxiv_library_filter(query)
        if arxiv:
            condition, args = arxiv
            lookups.append(("SELECT p.id FROM papers p WHERE " + condition, args))
        else:
            if body["expr"]:
                join, guard = _fts_body_parts(has_chunks)
                lookups.append(("SELECT f.paper_id FROM chunks_fts f" + join
                                + " WHERE chunks_fts MATCH ?" + guard, [body["expr"]]))
            author = _library_author_lookup(conn, query, "1=1", [], cols)
            if author:
                lookups.append(author)
    lookup_sql = " UNION ALL ".join(statement for statement, _ in lookups)
    lookup_args = [arg for _, args in lookups for arg in args]
    facet_filters = {**filters, "q": None,
                     "candidate_lookup": (lookup_sql or "SELECT NULL WHERE 0", lookup_args)}
    return {
        **(body or {"expr": "", "mode": None, "zh_bridge": None}),
        "body_total": (body or {}).get("total", 0),
        "total": len(candidates),
        "research": research,
        "rows": _research_slice(candidates, research["ranks"], limit, offset),
    }, facet_filters, reason


def list_papers(q: Optional[str] = None, year: Optional[str] = None,
                category: Optional[str] = None, source: Optional[str] = None,
                sort: str = "date", limit: Optional[str] = None,
                offset: Optional[int] = None, venue: Optional[str] = None,
                ptype: Optional[str] = None, task: Optional[str] = None,
                method: Optional[str] = None,
                body_grade: Optional[str] = None,
                added: Optional[str] = None,
                scope: Literal["fulltext", "metadata", "combined"] = "fulltext") -> Any:
    """GET /api/papers —— 列表 / 检索 + facets。

    scope=metadata 使用独立的题名和摘要索引，并接受精确论文 ID。默认正文
    检索的命中片段与统计口径保持独立。scope=combined 与研究排序配合，
    对题名、摘要和正文搜索的去重结果统一排名。

    ⚖ `body_grade` = 「**正文档**」这一维（`body` / `abstract_only` / `none`）：
    用户原话「可按主题、venue、证据档浏览」⇒ 这一维要**能筛**，
    不能只在卡片上挂一枚徽章。

    ⚖ `added` = 「**入库日期**」这一维（`YYYY-MM-DD`，**本地日**）：
    界面四件事第 ③ 件「今天新来了什么」的入口 ⇒ 用户能筛到
    **某一天入库的那批论文**（而不只是看见一个数）。
    ⚖ 事实源是**库**（`papers.added_at`）⇒ 进程重启后仍然答得出来
    （拉取作业的状态只活在进程内存里）。
    """
    if sort not in VALID_SORTS:
        return JSONResponse(status_code=400, content={
            "status": "error",
            "error": "sort 只能是 %s 之一，收到 %r" % ("/".join(VALID_SORTS), sort)})

    if scope == "combined" and sort != "research":
        return JSONResponse(status_code=400, content={
            "status": "error", "error": "scope=combined 需要 sort=research"})

    # ⚖⚠ 「正文档」这一维的取值校验（2026-10-20）：
    #   ⛔ **静默忽略非法值 = 骗人**：用户点了「只有摘要」却拿到**全库**，
    #   界面上还显示「已筛选」⇒ 用户以为自己看的是摘要级论文。
    #   ⇒ 明确 400，并把合法取值列出来。
    bg = (str(body_grade).strip() if body_grade is not None else "")
    if bg and bg not in BODY_GRADES:
        return JSONResponse(status_code=400, content={
            "status": "error",
            "error": "body_grade（正文档这一维）只能是 %s 之一，收到 %r"
                      % (" / ".join(BODY_GRADES), bg)})
    bg = bg or None

    # ⚖⚠ 「**入库日期**」这一维的取值校验（2026-10-20）：
    #   ⛔ **静默忽略非法值 = 骗人**：用户点了一个日期却拿到**全库**，
    #   界面上还显示「已筛选」⇒ 用户以为自己看的是那一天的论文。
    #   ⇒ 明确 400，并说清格式。
    # ⚖ 校验逻辑住在 `_parse_added_date`（列表与导出**共用**）⇒ 不会两处漂。
    ad, ad_err = _parse_added_date(added)
    if ad_err:
        return JSONResponse(status_code=400, content={
            "status": "error", "error": ad_err})

    lim, err = _parse_int(limit, "limit", 1, MAX_LIMIT, DEFAULT_LIMIT)
    if err:
        return JSONResponse(status_code=400, content={"status": "error", "error": err})
    off, err = _parse_int(offset, "offset", 0, None, 0, clamp_lo=True)
    if err:
        return JSONResponse(status_code=400, content={"status": "error", "error": err})
    yr, err = _parse_int(year, "year", 1000, 9999, None)
    if err:
        return JSONResponse(status_code=400, content={"status": "error", "error": err})

    filters = {"q": (q or "").strip() or None, "year": yr,
               "category": (category or "").strip() or None,
               "source": (source or "").strip() or None}
    # 四个维度的精确筛选。空串按"没筛"处理（?task= 与不传等价），
    # 但 **大小写原样保留**：这些值来自 DPR frontmatter，库内是原样小写，
    # 顺手 lower() 会把用户输入的 "PPO" 变成 "ppo" 匹配不上而静默返回 0 条。
    for dim in CATS_DIMS:
        raw = {"venue": venue, "ptype": ptype, "task": task,
               "method": method}[dim]
        filters[dim] = (raw or "").strip() or None
    # ⚖ 「正文档」这一维（见签名处的说明）
    filters["body_grade"] = bg
    # ⚖ 「入库日期」这一维（见签名处的说明）
    filters["added"] = ad

    path = db_path()
    try:
        conn = _connect(path)
    except _Degraded as d:
        return _degraded_envelope(d.reason, d.kind, d.remedy, papers=[], count=0, total=0,
                                  offset=off, limit=lim, match=None, zh_bridge=None,
                                  # ⚠ 降级路径**没有真的查**，所以这个值不是测量结果。
                                  #   给 False 而不是 None：字段必须始终存在（调用方不用猜），
                                  #   而 False 在这里**读不到** —— `emptyStateKind` 先判
                                  #   `degraded` / `db_exists === false` / `total > 0`，
                                  #   三条都在本分支之前就返回了。
                                  zh_unbridged=False, score_coverage=None,
                                  # ⚠ 名次**没算**（降级路径压根没查）⇒ None，
                                  #   不是空 dict —— 空 dict 会被读成「算了但没有名次」。
                                  research_rank=None, research_focus=None,
                                  facets={"year": {}, "category": {}, "source": {},
                                          "cats": {d: {} for d in CATS_DIMS},
                                          # ⚖ 「正文档」这一维在降级路径**没有真的查**
                                          #   ⇒ 给空 dict（前端看到空就不画这一组）；
                                          #   ⛔ 不给 0 —— 0 会被读成「查过，确实 0 篇」。
                                          "body_grade": {},
                                          # ⚖ 「入库日期」这一维同理（没查 ⇒ 空 dict）
                                          "added": {}})

    try:
        tables = _tables(conn)
        if "papers" not in tables:
            raise _Degraded("库里没有 papers 表（可能是空文件或非本应用的库）")
        cols = _columns(conn, "papers")
        missing = {"id", "title"} - cols
        if missing:
            raise _Degraded("papers 表缺少必需列：%s" % "、".join(sorted(missing)))
        metadata_reason = None
        if scope == "metadata" and filters["q"]:
            filters, metadata_reason = _metadata_search_filters(filters, tables)

        # ⚖⚠ venue 这一维的**反查表**（桶名 → 原始取值）。
        #   ⚖ 只有真的按 venue 筛时才查（**常态零额外查询**）；
        #   ⚖ 列表与导出**都要调** ⇒ 否则「界面上筛了、导出的却是全库」。
        _attach_venue_raws(conn, filters)

        # ⚖⚠ 「正文档」这一维**依赖正文块** ⇒ 库里没有 chunks 表时这一维不存在。
        #   ⛔ 不许默默回全库（用户以为筛了，其实筛了个空）⇒ 明确 400 + 说清缺什么。
        if bg and "chunks" not in tables:
            return JSONResponse(status_code=400, content={
                "status": "error",
                "error": "当前库没有正文块（缺 chunks 表），无法按「正文档」筛选"})

        # ⚖⚠ 「入库日期」这一维**依赖入库时间** ⇒ 老库没有 `added_at` 列时
        #   这一维**不存在** ⇒ 同样不许默默回全库（那会让用户以为筛了今天）。
        if ad and "added_at" not in cols:
            return JSONResponse(status_code=400, content={
                "status": "error",
                "error": "当前库没有入库时间（papers 表缺 added_at 列），"
                          "无法按「入库日期」筛选"})

        bad_sort = _unsupported_sort(sort, cols)
        if bad_sort:
            return JSONResponse(status_code=400, content={
                "status": "error", "error": bad_sort})

        # ⚖⚖ 「只留正文」过滤 + 块级命中**能不能做**，取决于库的 schema
        #   （老库缺 `chunks.section` 或 `chunks_fts.chunk_id`）。
        #   ⚖ 缺了就**退回去**（面板照常用），并把原因如实报给界面。
        _body_ok, _body_why = _body_filter_ready(conn, tables)
        facet_filters = filters
        if scope == "combined" and filters["q"]:
            _q, facet_filters, metadata_reason = _combined_research_search(
                conn, filters, cols, tables, _body_ok, lim, off)
        else:
            _q = _query_papers(
                conn, filters, sort, lim, off, cols,
                has_fts="chunks_fts" in tables, db_path=path,
                has_chunks=_body_ok)
        rows, total, match_mode, zh_bridge = (
            _q["rows"], _q["total"], _q["mode"], _q["zh_bridge"])
        _research = _q.get("research")
        research_summary = (_research or {}).get("summary")
        if scope == "combined" and research_summary is not None:
            research_summary = {**research_summary,
                                "weights": {"tag": W_TAG, "venue": W_VENUE, "basis": W_BASIS}}
        # ⚖⚖ 2026-10-19：命中块（**块级**命中 + 原文出处 + 分数 + 为什么）。
        #   ⚖ 表达式必须用 `_query_papers` **最终用的那一条**（`_q["expr"]`）——
        #   面板这条腿会在精确短语 / 词级 OR / 放宽之间切换，
        #   用错一条就会把「不是这批结果里的段落」端到用户面前。
        _hits = _hit_payloads(conn, _q.get("expr") or "", rows,
                               has_chunks=_body_ok)
        # 这次 FTS 手里有没有拉丁词。**只算正常路径** —— 降级路径压根没查，
        # 那三个出口一律给 False（见那里的注释：那个值不会被读到）。
        try:
            zh_unbridged = zh_query_unsearchable(str(filters.get("q") or ""))
        except Exception:                       # noqa: BLE001
            # 判别式坏掉不许把整个列表打成故障：缺了这个键，前端退回
            # 原来的「没搜到」措辞（少说一句真话，好过整页报错）。
            zh_unbridged = False
        authors = _author_map(conn, [r["id"] for r in rows], tables)
        nchunks = _chunk_counts(conn, [r["id"] for r in rows])
        # 每篇的向量状态和正文覆盖只聚合当页论文。
        vecs = _vector_counts(conn, [r["id"] for r in rows])
        out = []
        # ⚠ 名次明细挂在**每张卡片**上（`research` 键）：
        # ⚖ 用户要的是「卡片上逐项显示名次来源」⇒ 名次不能只活在总览里。
        _ranks = (_research or {}).get("ranks") or {}
        for r in rows:
            meta = _meta_of(r, cols)
            names = authors.get(r["id"]) or [
                str(a).strip() for a in (meta.get("authors") or [])
                if isinstance(meta.get("authors"), list) and str(a).strip()
            ]
            count = nchunks.get(r["id"], 0) if nchunks is not None else None
            s = _summary(r, cols, meta, names, count)
            # ⚖ 每篇的向量状态（后端给状态与口径，前端只原样显示）
            s["vector"] = _vector_payload(vecs, r["id"])
            if _research:
                s["research"] = _ranks.get(str(r["id"]))
            # ⚖ 命中块挂在**每张卡片**上：用户要看到的是「哪一段命中」，
            #   不是「哪一篇命中」。没有查询词就没有命中块（不放空壳）。
            _hit = _hits.get(str(r["id"]))
            if _hit:
                s["hit"] = _hit
            out.append(s)

        return {
            "status": "degraded" if metadata_reason else "ok",
            "degraded": metadata_reason is not None,
            "degraded_reason": metadata_reason,
            "db_exists": True,
            # 同上：列表响应也要带 db_path，空态由它驱动
            "db_path": str(path),
            "papers": out,
            "count": len(out),
            "total": total,
            "offset": off,
            "limit": lim,
            "score_coverage": _score_coverage(conn, cols, path) if sort == "score" else None,
            "score_order": "scale_groups_v1" if sort == "score" else None,
            # ⚠ 2026-10-19：「研究相关名次」的**总览**（`sort=research` 时才有）。
            # ⚖ 界面那一行「名次是怎么算的」要用它：
            # ⚖ 多少篇有信号、多少篇沉底、最大同分组多大 ⇒ 名次号有多粗。
            # ⚖⚠ **不许在别的一档也伪造它** —— 没算就是没算（None）。
            "research_rank": research_summary,
            "research_focus": (_research or {}).get("focus"),
            # ⚖⚖ 2026-10-19：本次检索的**命中总览**（有查询词时才有）。
            #   `refs_only` = 只在参考文献里命中、**已被排除**的篇数。
            #   ⚠ 不说这个数，用户会以为系统吞了结果
            #   （实测 'reinforcement learning' 16,858 → 15,507 篇，
            #   '大语言模型' 6,291 → 2,737 篇）。
            "hit_summary": ({
                "q": str(filters.get("q") or ""),
                "mode": match_mode,
                "papers": _q.get("body_total", total),
                "refs_only": max(0, int(_q.get("total_all") or 0)
                                 - int(_q.get("body_total", total) or 0)),
                "zh_bridge": zh_bridge,
                # ⚖⚖ **为什么这次没过滤**（老库缺列时）—— 不说的话，
                # ⚖ 用户看到「参考文献也进了结果」却不知道为什么。
                "body_filter": "on" if _body_ok else _body_why,
            } if (filters.get("q") and _q.get("expr")) else None),
            # 检索档位：None=没查询 / "exact" / "relaxed"。前端要靠它
            # 告诉用户「没找到完全匹配，已放宽」—— 静默放宽就是骗人。
            "match": match_mode,
            # 中→英桥接说明：本次把哪些中文词换成了英文检索。
            # 没有发生桥接就是 None（字段始终存在，调用方不用猜）。
            "zh_bridge": zh_bridge,
            # ⚠ 2026-10-06：`zh_unbridged` = 这次查询**一个拉丁词都没进 FTS**，
            #   整条表达式只有逐字短语（"怎 么 复 现 这 个 结 果"），
            #   也就是「要求这一整串字在库里连续出现」。
            #   它和 `zh_bridge` 是**两件事**：桥接为空可能还留着英文词
            #   （"attention 怎么调" 能搜），所以不能拿 `zh_bridge is None` 顶替。
            #   前端只在 `total == 0` 时用它改空态措辞 —— 单凭这个键判不出
            #   「没搜到」，理由与实测反例见 indexer/search.py 的同名函数。
            "zh_unbridged": zh_unbridged,
            "facets": _facets(conn, facet_filters, cols, tables, _q.get("expr") or "",
                              _body_ok),
        }
    except _Degraded as d:
        return _degraded_envelope(d.reason, d.kind, d.remedy, papers=[], count=0, total=0,
                                  offset=off, limit=lim, match=None, zh_bridge=None,
                                  # ⚠ 降级路径**没有真的查**，所以这个值不是测量结果。
                                  #   给 False 而不是 None：字段必须始终存在（调用方不用猜），
                                  #   而 False 在这里**读不到** —— `emptyStateKind` 先判
                                  #   `degraded` / `db_exists === false` / `total > 0`，
                                  #   三条都在本分支之前就返回了。
                                  zh_unbridged=False, score_coverage=None,
                                  # ⚠ 名次**没算**（降级路径压根没查）⇒ None，
                                  #   不是空 dict —— 空 dict 会被读成「算了但没有名次」。
                                  research_rank=None, research_focus=None,
                                  facets={"year": {}, "category": {}, "source": {},
                                          "cats": {d: {} for d in CATS_DIMS},
                                          # ⚖ 「正文档」这一维在降级路径**没有真的查**
                                          #   ⇒ 给空 dict（前端看到空就不画这一组）；
                                          #   ⛔ 不给 0 —— 0 会被读成「查过，确实 0 篇」。
                                          "body_grade": {},
                                          # ⚖ 「入库日期」这一维同理（没查 ⇒ 空 dict）
                                          "added": {}})
    except Exception as e:  # 兜底：脏数据不许把面板变成报错页
        return _degraded_envelope("查询时出现未预期错误：%s" % type(e).__name__,
                                  papers=[], count=0, total=0,
                                  offset=off, limit=lim, match=None, zh_bridge=None,
                                  # ⚠ 降级路径**没有真的查**，所以这个值不是测量结果。
                                  #   给 False 而不是 None：字段必须始终存在（调用方不用猜），
                                  #   而 False 在这里**读不到** —— `emptyStateKind` 先判
                                  #   `degraded` / `db_exists === false` / `total > 0`，
                                  #   三条都在本分支之前就返回了。
                                  zh_unbridged=False, score_coverage=None,
                                  # ⚠ 名次**没算**（降级路径压根没查）⇒ None，
                                  #   不是空 dict —— 空 dict 会被读成「算了但没有名次」。
                                  research_rank=None, research_focus=None,
                                  facets={"year": {}, "category": {}, "source": {},
                                          "cats": {d: {} for d in CATS_DIMS},
                                          # ⚖ 「正文档」这一维在降级路径**没有真的查**
                                          #   ⇒ 给空 dict（前端看到空就不画这一组）；
                                          #   ⛔ 不给 0 —— 0 会被读成「查过，确实 0 篇」。
                                          "body_grade": {},
                                          # ⚖ 「入库日期」这一维同理（没查 ⇒ 空 dict）
                                          "added": {}})
    finally:
        conn.close()


def _facets(conn: sqlite3.Connection, filters: Dict[str, Any], cols: Set[str],
            tables: Set[str], expr: str = "",
            can_body: bool = False) -> Dict[str, Dict[str, int]]:
    """年份 / 分类 / 来源的聚合计数，全部用 SQL GROUP BY，**不逐篇查库**。

    算某一维时跳过该维自己的过滤条件（见 `_filters` 的 `skip`）。

    ⚖⚖ `expr` = 列表**最终用的那条检索表达式**（`_query_papers` 回传）。
    ⚠⚠ 少了它，facet 会用「桥接后」那条，而列表可能已经换成了
    **短语**或**放宽**那条 ⇒ 面板自己跟自己打架：
    真库实测 'reinforcement learning' 列表 4,890 篇、facet 却数 16,858 篇
    （差 3.5 倍）—— 用户点年份筛选会得到一个**自己解释不了**的结果集。
    """
    out: Dict[str, Dict[str, int]] = {"year": {}, "category": {}, "source": {}}
    has_q = bool(filters.get("q"))
    # 这里的 q 过滤必须和上面的列表用**同一个表达式**（含中→英桥接），
    # 否则会出现「列表有 12 篇、年份面板却只数到 3 篇」这种自相矛盾。
    fq = expr or (_fts_query_bridged(str(filters["q"]))[0] if has_q else "")
    if has_q and (not fq or "chunks_fts" not in tables):
        return out

    def _grouped(dim: str, select: str, group_by: str) -> Dict[str, int]:
        where, params = _filters(filters, cols, skip=dim)
        try:
            if has_q:
                # ⚖⚖ 与列表**同一个口径**（含「只留正文」过滤）——
                #   否则会出现「列表 15,507 篇、年份面板却数到 16,858 篇」。
                cjoin, cguard = _fts_body_parts(can_body)
                sql = (("SELECT %s AS k, COUNT(DISTINCT p.id) AS n "
                        "FROM chunks_fts f JOIN papers p ON p.id = f.paper_id" + cjoin +
                        " WHERE chunks_fts MATCH ?" + cguard + " AND %s GROUP BY %s")
                       % (select, where, group_by))
                args: List[Any] = [fq] + params
            else:
                sql = ("SELECT %s AS k, COUNT(DISTINCT p.id) AS n "
                       "FROM papers p WHERE %s GROUP BY %s"
                       % (select, where, group_by))
                args = list(params)
            return {str(k): int(n) for k, n in conn.execute(sql, args) if k is not None}
        except sqlite3.DatabaseError:
            return {}

    if "year" in cols:
        out["year"] = _grouped("year", "p.year", "p.year")
    if "source" in cols:
        out["source"] = _grouped("source", "p.source", "p.source")
    out["category"] = _category_facet(conn, filters, cols, tables, fq, has_q,
                                     can_body)
    out["cats"] = _cats_facet(conn, filters, cols, tables, fq, has_q, can_body)
    # ⚖ 「正文档」这一维（界面四件事第 ① 件的浏览维度）：
    #   用户原话「可按主题、venue、**证据档**浏览」⇒ 这一维必须**能点**，
    #   不能只在卡片上挂一枚徽章。
    out["body_grade"] = _body_grade_facet(conn, filters, cols, tables, fq,
                                           has_q, can_body)
    # ⚖ 「**入库日期**」这一维（界面四件事第 ③ 件「今天新来了什么」的入口）：
    #   侧栏能直接点某一天 ⇒ 用户能筛到**那批论文**，而不只是看见一个数。
    out["added"] = _added_date_facet(conn, filters, cols, tables, fq,
                                     has_q, can_body)
    return out


def _venue_raws_of_meta(meta: Dict[str, Any]) -> List[str]:
    """一篇论文的**有效 venue 原始取值**（**只认录用证据**）。

    ⚖ 口径必须与 SQL 那条腿**逐位一致**（`_venue_facet` / `_venue_filter_sql`）：

    · `venue_status.level='accepted'` **且**有 venue 名 ⇒ 用它（=「发表在」）；
    · 否则（`mentioned` / `unknown` / 键缺失 / accepted 但没名字）⇒ **没有** venue 桶。
    ⚖⚠ **旧的 `categories.venue` 标签一律不用**（哪怕真相说「查不到」）——
      那一档是**没有录用证据**的（DPR frontmatter 的分类标签，其中两篇还与真相矛盾）
      ⇒ 把它显示成「发表在 X」= **过度断言**
      ⇒ ⚖ **曾经反过来做过一次**（那 20 篇被当成「真相没给答案 ⇒ 用旧标签」）
      ⇒ 实测：其中 16 篇真相是 `level='unknown'`（**明确说查不到**）
      ⇒ ⇒ 那是**把已判完的结论重新推翻一次** ⇒ 去掉（见账本 §4 第 10 步）。
    """
    vs = meta.get("venue_status")
    if isinstance(vs, dict) and vs.get("level") == "accepted" and vs.get("venue"):
        return [str(vs["venue"])]
    return []


def _venue_facet(conn: sqlite3.Connection, filters: Dict[str, Any],
                 cols: Set[str], tables: Set[str], fq: str,
                 has_q: bool, can_body: bool = False) -> Dict[str, int]:
    """「**发表 venue**」这一维的聚合计数。

    ⚖⚠ **读的不是 `categories.venue`**（旧来源，真库只有 22 篇）⇒
      读 `meta_json.venue_status`（`level='accepted'` ⇒ 17,4xx 篇）。

    ⚖⚖ **三档证据强度（真库实测 2026-10-21）** —— 这一维**只收前两档**：

    | 档 | 判据 | 篇数 | 证据强度 |
    |---|---|---:|---|
    | **1** | `venue_status.official = True` | **15,207** | **最强**：在官方 proceedings 索引里 |
    | **2** | `level='accepted'` 但 `official` 缺失 | **2,200** | 次之：作者在 arXiv `comment` 自述 |
    | **3** | 只有旧标签 `categories.venue`（**无录用证据**） | 22（其中 **21 篇真相说「查不到」**） | **最弱** ⇒ ⛔ **不进这一维** |

    ⚖⚠ **第 3 档为什么被剔除**：那 22 篇的旧标签是 DPR frontmatter 的**分类标签**
      （不是「发表在哪」的证据）⇒ 16 篇真相明说 `level='unknown'`（**查不到**）、
      2 篇与真相**矛盾**（旧 `ACL` / 真相 `IROS`）⇒ ⇒ 把它们显示成「发表在 Nature」
      = **过度断言**，而且**把已判完的结论重新推翻一次**。
      ⚖ **旧 facet 显示的恰好就是这一档** ⇒ 换掉它才是这次的目的。

    ⚖ **只算 accepted**：`mentioned`（只是提到/投稿过）与 `unknown`（查不到）
      都不是「发表在」⇒ 混进来会让这一维说假话。
    ⚖ **归一后合并**：`ICML 2026 (PMLR v306)` / `ICML` / `ICML 2026` 合成一个桶
      ⇒ 桶里的篇数 = 点进去的篇数（判据 `test_筛选与facet同口径` 钉住这一点）。
    """
    if "meta_json" not in cols or "papers" not in tables:
        return {}
    if has_q and (not fq or "chunks_fts" not in tables):
        return {}
    where, params = _filters(filters, cols, skip="venue")
    cjoin, cguard = _fts_body_parts(can_body)
    raw_counts: Dict[str, int] = {}

    if _has_json1():
        acc_sql = ("SELECT json_extract(%s, '$.venue_status.venue') AS k, "
                   "COUNT(DISTINCT p.id) AS n FROM papers p" % _META_JSON)
        if has_q:
            acc_sql += (" JOIN chunks_fts f ON f.paper_id = p.id" + cjoin +
                        " WHERE chunks_fts MATCH ?" + cguard + " AND %s AND " % where)
            args: List[Any] = [fq] + list(params)
        else:
            acc_sql += " WHERE %s AND " % where
            args = list(params)
        acc_sql += ("json_extract(%s, '$.venue_status.level') = 'accepted' "
                    "AND COALESCE(json_extract(%s, '$.venue_status.venue'), '') <> '' "
                    "GROUP BY k" % (_META_JSON, _META_JSON))
        try:
            for k, n in conn.execute(acc_sql, args):
                if k:
                    raw_counts[str(k)] = raw_counts.get(str(k), 0) + int(n)
        except sqlite3.DatabaseError:
            raw_counts = {}
    else:
        # ⚖ 无 JSON1 的降级：把 meta_json 拉回 Python 统计（单次查询）
        if has_q:
            sql = ("SELECT p.meta_json AS m FROM chunks_fts f JOIN papers p "
                   "ON p.id = f.paper_id" + cjoin +
                   " WHERE chunks_fts MATCH ?" + cguard + " AND %s GROUP BY p.id"
                   % where)
            args = [fq] + list(params)
        else:
            sql = "SELECT p.meta_json AS m FROM papers p WHERE %s" % where
            args = list(params)
        try:
            for (raw_meta,) in conn.execute(sql, args):
                if not raw_meta:
                    continue
                try:
                    meta = json.loads(raw_meta)
                except (ValueError, TypeError):
                    continue
                if not isinstance(meta, dict):
                    continue
                for v in _venue_raws_of_meta(meta):
                    raw_counts[v] = raw_counts.get(v, 0) + 1
        except sqlite3.DatabaseError:
            raw_counts = {}

    out: Dict[str, int] = {}
    for raw, n in raw_counts.items():
        c = canonical_venue(raw)
        if not c:
            continue
        out[c] = out.get(c, 0) + n
    return out


def _cats_facet(conn: sqlite3.Connection, filters: Dict[str, Any],
                cols: Set[str], tables: Set[str], fq: str,
                has_q: bool, can_body: bool = False) -> Dict[str, Dict[str, int]]:
    """按 venue / type / task / method **四个维度分别**聚合。

    与 `_category_facet` 的区别只在一个字：**分组**。`category` 把四维压成一袋，
    于是 "agent"（task 10 篇）和 "agent"（method 287 篇）变成同一个可点项，
    Nature（期刊）会和 cot（提示方法）并排 —— 用户点之前根本不知道自己筛的是什么。

    每个维度算自己的计数时跳过**自己**的过滤条件（`skip=dim`），所以点完
    "method=ppo" 后，task 的计数仍是全量口径（标准 faceted search 行为）。
    """
    out: Dict[str, Dict[str, int]] = {d: {} for d in CATS_DIMS}
    if "meta_json" not in cols or "papers" not in tables:
        return out
    if has_q and (not fq or "chunks_fts" not in tables):
        return out

    # ⚖ 片段在**两条路径**上都要用 ⇒ 定义必须在分支外面
    #   （第一版放在 `if _has_json1():` 里面 ⇒ 无 JSON1 的库一走降级路径
    #   就是 NameError —— 而那条路径平时根本没人跑）。
    cjoin, cguard = _fts_body_parts(can_body)
    if _has_json1():
        for dim in CATS_DIMS:
            # ⚖⚠ venue 这一维**特判**：读 `meta_json.venue_status` 并归一
            #   （旧的 `categories.venue` 真库只有 22 篇 ⇒ 界面几乎是空的）。
            if dim == "venue":
                out[dim] = _venue_facet(conn, filters, cols, tables, fq, has_q,
                                        can_body)
                continue
            key = CAT_PARAM_TO_KEY[dim]
            where, params = _filters(filters, cols, skip=dim)
            if has_q:
                sql = (("SELECT _cv.value AS k, COUNT(DISTINCT p.id) AS n "
                        "FROM papers p "
                        "JOIN json_each(CASE WHEN json_valid(p.meta_json) "
                        "THEN p.meta_json ELSE '{}' END, '$.categories.%s') _cv "
                        "JOIN chunks_fts f ON f.paper_id = p.id" + cjoin +
                        " WHERE chunks_fts MATCH ?" + cguard + " AND %s GROUP BY _cv.value")
                       % (key, where))
                args: List[Any] = [fq] + params
            else:
                sql = ("SELECT _cv.value AS k, COUNT(DISTINCT p.id) AS n "
                       "FROM papers p "
                       "JOIN json_each(CASE WHEN json_valid(p.meta_json) "
                       "THEN p.meta_json ELSE '{}' END, '$.categories.%s') _cv "
                       "WHERE %s GROUP BY _cv.value" % (key, where))
                args = list(params)
            try:
                out[dim] = {str(k): int(n) for k, n in conn.execute(sql, args) if k}
            except sqlite3.DatabaseError:
                out[dim] = {}
        return out

    # 无 JSON1 的降级：单次查询把命中集的 meta_json 拉回 Python 分组计数
    for dim in CATS_DIMS:
        # ⚖ venue 这一维**特判**（口径与 JSON1 那条腿逐位一致 ⇒ 降级不换口径）
        if dim == "venue":
            out[dim] = _venue_facet(conn, filters, cols, tables, fq, has_q,
                                    can_body)
            continue
        where, params = _filters(filters, cols, skip=dim)
        if has_q:
            sql = (("SELECT p.meta_json AS m FROM chunks_fts f JOIN papers p "
                    "ON p.id = f.paper_id" + cjoin +
                    " WHERE chunks_fts MATCH ?" + cguard + " AND %s "
                    "GROUP BY p.id") % where)
            args: List[Any] = [fq] + params
        else:
            sql = "SELECT p.meta_json AS m FROM papers p WHERE %s" % where
            args = list(params)
        key = CAT_PARAM_TO_KEY[dim]
        counter: Dict[str, int] = {}
        try:
            for (raw,) in conn.execute(sql, args):
                if not raw:
                    continue
                try:
                    meta = json.loads(raw)
                except (ValueError, TypeError):
                    continue
                cats = (meta.get("categories") or {}) if isinstance(meta, dict) else {}
                for v in (cats.get(key) or []):
                    v = str(v)
                    if v:
                        counter[v] = counter.get(v, 0) + 1
        except sqlite3.DatabaseError:
            counter = {}
        out[dim] = counter
    return out


def _body_grade_facet(conn: sqlite3.Connection, filters: Dict[str, Any],
                      cols: Set[str], tables: Set[str], fq: str,
                      has_q: bool,
                      can_body: bool = False) -> Dict[str, int]:
    """「**正文档**」这一维的聚合计数（`body` / `abstract_only` / `none`）。

    ⚖⚠ **为什么不能套用 `_grouped`**：其它维度的分组键是**列**（`p.year`、
    `p.source`）或 `meta_json` 里的**值**；而正文档这一维的键是**算出来的**
    （按每篇有多少块分档）⇒ 必须自己 JOIN 一张块数子表。

    ⚖ **代价实测**（真库 1,091,555 块 / 18,962 篇）：
    `SELECT paper_id, COUNT(*) FROM chunks GROUP BY paper_id` = **0.037 s**
    （走 `idx_chunks_paper` 索引）⇒ 加进面板这条每次都打的路放得下。

    ⚖ **三档都返回**（含 0 篇的那档）：真库「无正文」是 0 篇，
    界面上写「无正文 0 篇」是**如实**（库里没有一篇是死的），
    比「这一档不存在」更能让用户放心。
    """
    out: Dict[str, int] = {g: 0 for g in BODY_GRADES}
    if "papers" not in tables or "chunks" not in tables:
        return {}
    if has_q and (not fq or "chunks_fts" not in tables):
        return {}
    where, params = _filters(filters, cols, skip="body_grade")
    cjoin, cguard = _fts_body_parts(can_body)
    grade_expr = ("CASE WHEN COALESCE(_bc.n, 0) = 0 THEN 'none' "
                  "WHEN _bc.n < ? THEN 'abstract_only' ELSE 'body' END")
    bc_join = (" LEFT JOIN (SELECT paper_id, COUNT(*) n FROM chunks "
               "GROUP BY paper_id) _bc ON _bc.paper_id = p.id")
    if has_q:
        sql = ("SELECT %s AS k, COUNT(DISTINCT p.id) AS n "
               "FROM chunks_fts f JOIN papers p ON p.id = f.paper_id" + cjoin +
               bc_join + " WHERE chunks_fts MATCH ?" + cguard +
               " AND " + where + " GROUP BY k") % grade_expr
        args: List[Any] = [BODY_FULLTEXT_MIN_CHUNKS, fq] + params
    else:
        sql = ("SELECT %s AS k, COUNT(DISTINCT p.id) AS n "
               "FROM papers p" + bc_join + " WHERE " + where +
               " GROUP BY k") % grade_expr
        args = [BODY_FULLTEXT_MIN_CHUNKS] + params
    try:
        for k, n in conn.execute(sql, args):
            out[str(k)] = int(n)
    except sqlite3.DatabaseError:
        return {}
    return out


def _added_date_facet(conn: sqlite3.Connection, filters: Dict[str, Any],
                      cols: Set[str], tables: Set[str], fq: str,
                      has_q: bool,
                      can_body: bool = False) -> Dict[str, int]:
    """「**入库日期**」这一维的聚合计数（按**本地日**分组）。

    ⚖ 界面四件事第 ③ 件「今天新来了什么」的入口 ⇒ 侧栏要能直接点某一天。

    ⚖⚠⚠ **为什么必须按本地日**（本轮真库实测）：
    `papers.added_at` 存的是 **UTC**（schema 默认 `datetime('now')`，
    写入路径都不碰这一列）⇒ 用户说的「今天」是**本地日**。
    真库实测两种口径**实打实不同**：
        10-19：UTC 73 篇  vs  本地 **89** 篇
        10-15：UTC 13 篇  vs  本地 **76** 篇
    ⇒ 按 UTC 分日会把「昨晚到今早入库的」算到前一天 ⇒ 「今天」答错。

    ⚖ **代价实测**（真库 18,962 篇）：本地日分组 **0.0229 s**
    vs UTC 日分组 0.0129 s（+10 ms）⇒ 放得下面板这条每次都打的路。
    ⚖ 没有 `added_at` 列 ⇒ 这一维**不存在** ⇒ 给空 dict（前端不画这一组）。
    """
    out: Dict[str, int] = {}
    if "papers" not in tables or "added_at" not in cols:
        return {}
    if has_q and (not fq or "chunks_fts" not in tables):
        return {}
    where, params = _filters(filters, cols, skip="added")
    expr = "date(p.added_at,'localtime')"
    if has_q:
        cjoin, cguard = _fts_body_parts(can_body)
        sql = ("SELECT %s AS k, COUNT(DISTINCT p.id) AS n "
               "FROM chunks_fts f JOIN papers p ON p.id = f.paper_id" + cjoin +
               " WHERE chunks_fts MATCH ?" + cguard +
               " AND " + where + " GROUP BY k") % expr
        args: List[Any] = [fq] + params
    else:
        sql = ("SELECT %s AS k, COUNT(DISTINCT p.id) AS n "
               "FROM papers p WHERE " + where + " GROUP BY k") % expr
        args = list(params)
    try:
        for k, n in conn.execute(sql, args):
            # ⚠ 空串（added_at 为空的老行）**不算一天** ⇒ 不进这一档
            if k:
                out[str(k)] = int(n)
    except sqlite3.DatabaseError:
        return {}
    return out


def _category_facet(conn: sqlite3.Connection, filters: Dict[str, Any],
                    cols: Set[str], tables: Set[str], fq: str,
                    has_q: bool, can_body: bool = False) -> Dict[str, int]:
    """分类维度的聚合计数。

    meta_json 的 `categories` 是 `{维度: [值]}` 的两层结构，SQL 里要用两层
    `json_each` 展开才能拿到叶子的值；没有 JSON1 的 sqlite 退化为"把命中集
    的 meta_json 拉回 Python 计数"（834 篇量级，可接受，且仍是单次查询）。
    """
    if "meta_json" not in cols:
        return {}
    if _has_json1():
        join = ("papers p JOIN json_each(CASE WHEN json_valid(p.meta_json) "
                "THEN p.meta_json ELSE '{}' END, '$.categories') _ck "
                "JOIN json_each(_ck.value) _cv")
        where, params = _filters(filters, cols, skip="category")
        cjoin, cguard = _fts_body_parts(can_body)
        if has_q:
            sql = (("SELECT _cv.value AS k, COUNT(DISTINCT p.id) AS n FROM %s "
                    "JOIN chunks_fts f ON f.paper_id = p.id" + cjoin +
                    " WHERE chunks_fts MATCH ?" + cguard + " AND %s GROUP BY _cv.value")
                   % (join, where))
            args = [fq] + params
        else:
            sql = ("SELECT _cv.value AS k, COUNT(DISTINCT p.id) AS n FROM %s "
                   "WHERE %s GROUP BY _cv.value" % (join, where))
            args = list(params)
        try:
            return {str(k): int(n) for k, n in conn.execute(sql, args) if k}
        except sqlite3.DatabaseError:
            return {}

    # 无 JSON1：单次查询把命中集的 meta_json 拉回来 Python 计数
    where, params = _filters(filters, cols, skip="category")
    cjoin, cguard = _fts_body_parts(can_body)
    sql = "SELECT p.meta_json AS m FROM papers p WHERE %s" % where
    args: List[Any] = [fq] + params if has_q else list(params)
    if has_q:
        sql = (("SELECT p.meta_json AS m FROM chunks_fts f JOIN papers p "
                "ON p.id = f.paper_id" + cjoin +
                " WHERE chunks_fts MATCH ?" + cguard + " AND %s "
                "GROUP BY p.id") % where)
    try:
        counter: Dict[str, int] = {}
        for (raw,) in conn.execute(sql, args):
            if not raw:
                continue
            try:
                meta = json.loads(raw)
            except (ValueError, TypeError):
                continue
            for c in _categories_of(meta if isinstance(meta, dict) else {}):
                counter[c] = counter.get(c, 0) + 1
        return counter
    except sqlite3.DatabaseError:
        return {}


def _configured_embed_model() -> str:
    """当前配置里的嵌入模型名 —— 与 `chat.py` 建检索器时读的是**同一个**字段。

    两处必须一致，否则统计端点报的「向量腿对不对得上」和聊天那条路
    实际用哪个模型会各说各话。用错字段会让本函数变成**测另一个配置的探针**，
    报出「对得上」而实际那条腿一条都召不回来。
    """
    try:
        from app.backend import config as cfg_mod
        return (str(getattr(cfg_mod.config.llm, "embed_model", "") or "")
                .strip() or "bge-m3")
    except Exception:      # noqa: BLE001 —— 读不到配置就退回出厂默认
        return "bge-m3"


def _unsearchable_papers(conn: Any, tables: Set[str],
                         cols: Set[str]) -> Optional[int]:
    """**无论重建哪条腿都搜不到**的论文数（2026-10-06 新增）。

    ## 为什么要有这个数
    `index_legs` 报的是「索引表的状态」，而那只说**表**坏没坏。
    真库上有一类论文它**救不了**：既没有正文块、也没有摘要 ——
    重建 `papers_fts` 会把它们收进索引，可检索那条腿**交不出任何载荷**
    （`PaperRetriever._fts_meta` 的 `meta_only` 通道要求有摘要）。

    2026-10-06 真库实测：
        official_proceedings 15207 篇 · 有标题 15206 · **有摘要 0**
        （`meta_json` 里有 `venue_status` 收录证据，那是**元数据**、
          不是论文内容。）

    ⇒ 界面上 `⚠ 标题/摘要索引未建，重建：python3 -m scripts.papers.rebuild_meta_fts`
      这句话对那 15207 篇是**假的**：重建完它们照样搜不到。
      而用户会以为重建能解决全部问题 ⇒ **指了一条治不好病的路**。

    ⚠ 本项目反复治的那族：「后端算出来了，消费端没建」——
      以及它的镜像「界面给的补救命令治不了全部问题」。
      `LEG_BODY` 那段注释明写着「没有能修它的命令就不给命令」，
      同一条纪律在这里的形态是：**给命令之前先说清它治不了哪些**。

    ## 口径
    一篇论文「搜不到」= **既没有正文块**（`chunks` 里没有它的行）
    **也没有摘要**（`papers.abstract` 空/空白）。

    ⚠ **只有标题的不算有载荷** —— 交出「载荷 = 标题本身」
      对用户零信息量（实测 78 字），那不是检索，是复述。
      见 `indexer/search.py::_fts_meta` 里 `if not str(abstract or "")` 那道闸。

    ⚠ 读不到时返回 **None**，不是 0：「一条都搜不到」与「读不到这个数」
      是两件事，混起来会让人以为库空了。
    """
    if "chunks" not in tables or "abstract" not in cols:
        # 老库没有这两张表/列 ⇒ **真的搜不到**一篇（比 0 还确定）
        # ⚠ 但这不是「读不到」，所以给 0 是对的。
        try:
            n = int(conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0] or 0)
        except Exception:
            return None
        return n
    try:
        return int(conn.execute(
            "SELECT COUNT(*) FROM papers p "
            "WHERE COALESCE(TRIM(p.abstract), '') = '' "
            "AND NOT EXISTS (SELECT 1 FROM chunks c WHERE c.paper_id = p.id)"
        ).fetchone()[0] or 0)
    except Exception:
        return None


# ⚠ 这里**不再**有 `_VECTOR_COVERAGE_MIN`。
#   2026-10-07 删：判定已收敛到 `indexer.search.vector_leg_state`（全仓唯一实现），
#   阈值常量也跟着搬过去（`indexer.search.VECTOR_COVERAGE_MIN`）。
#   本文件留一份副本的直接后果已经发生过一次：判据临时收紧阈值时，
#   改的是**本文件**那份，而判定读的是**另一个模块**那份 ⇒ 判据恒绿。

#: 向量腿后端探针的缓存时长（秒）。
#:
#: ⚠ 为什么必须有 TTL：探针是**真的网络请求**，而 `/api/papers/stats` 是
#:   面板每次刷新都打的那个端点。实测后端卡死时 `/v1/embeddings`
#:   要 25 秒才超时 ⇒ 不缓存的话，打开面板会挂住 25 秒。
_EMBED_PROBE_TTL = 60.0

#: `(ts, ok, detail)`；进程内缓存，不落盘（重启自然重新探）。
_EMBED_PROBE_CACHE: Optional[Tuple[float, bool, str]] = None

#: 探针的 **single-flight** 锁（⚠⚠ 2026-10-23 · 第四十九轮 · 账本 **D69** 加的）。
#:
#: ⚖⚠ **为什么必须有**：只有 TTL 缓存、**没有锁** ⇒ ⇒ N 个并发调用
#:   ⇒ **N 次探针**（实测 8 个并发跑了 8 次）⇒ ⇒ 排在**单线程**的嵌入后端
#:   后面 ⇒ ⇒ 队列越过前端那 8 秒的上限 ⇒ ⇒ 界面「① 库里有什么」变成
#:   「⚠ 统计接口失败」（而后端那次回应**是 `200 OK`**）。
#: ⚖ **锁的用法是双检**：拿锁后**再查一次缓存** ⇒ ⇒ 否则排队的人还是各探一次。
_EMBED_PROBE_LOCK = threading.Lock()


def _probe_embed_backend() -> Tuple[Optional[Union[bool, str]], str]:
    """探一下嵌入后端**能不能及时服务一次查询**。

    返回 `(state, detail)`，`state` ∈ `True` / `False` / `"busy"` / `None`：

    | 值 | 含义 | 界面上的后果 |
    |---|---|---|
    | `True` | 这次探针算出了一条向量 | 向量腿照覆盖率判 |
    | `False` | **连不上**（`detect_backend` 自己失败） | `unreachable` |
    | `"busy"` | **连上了、也认出后端了，但算不出向量** | `busy` |
    | `None` | 没探过（探针自己炸了） | 退化成纯库口径 |

    ## ⚠⚠⚠ `False` 与 `"busy"` 必须分开（2026-10-07 真机实测）

    这一版之前只有一个 `False`，于是下面这个形态会被说成「连不上后端」：

        起好 PAPER_EMBED_URL=http://127.0.0.1:11450（**配对了**）
        → 状态 unreachable
        → remedy:「用环境变量把检索指向它 —— PAPER_EMBED_URL=<后端地址>」
        → 处方是让用户去配一个**他已经配好了**的东西。

    取证（11450 上的真实 llama-server，5 轮采样逐轮一致）：

        GET  /health          HTTP 200  0.0s
        GET  /v1/models       HTTP 200  0.0s
        POST /v1/embeddings   8s 内无响应（5/5 轮都超时）
        同一条另测三次：46.2s / 50.5s / 54.9s 才返回，dim=1024 全对

    ⇒ 后端**活着**（健康与清单都是 0.0 秒），只是**单条要 50 秒**。
    ⇒ 把这个渲染成「连不上」＝把「忙」说成「不在」，
      而「故障不能渲染成另一个原因」还只是轻的那一半 ——
      **给的处方治的是用户没做错的那件事**，那一半更坏。

    ## 为什么超时用 `EMBED_QUERY_TIMEOUT` 而不是随手挑个数

    探针**必须与查询用同一个超时**（`indexer.search.EMBED_QUERY_TIMEOUT`）：

      · 探针比查询宽松 ⇒ 它报「正常」，而用户照样等不到
      · 探针比查询苛刻 ⇒ 它报「故障」，而查询其实能用

    两种都是拿一个**跟用户经历无关的数**当结论。所以这个数只留一份，
    探针 import 检索那一侧的。

    ⚠ 代价要认：一次探针最坏 `5s（detect）+ 15s（embed_one）` ＝ 20s，
      而 `/api/papers/stats` 是面板刷新就打的那个端点。
      `_EMBED_PROBE_TTL = 60` 保证一分钟最多一次。
      不缓存的代价更大 —— 实测后端算不出时 `embed_one` 要 50 秒，
      打开面板会挂 50 秒。⚠ 这 20s 不是可以顺手调小的常数：
      调小它就是把「忙」说成「连不上」，正是本函数要治的病。

    ## 为什么探 `/v1/embeddings` 而不是 `/v1/models`

    实测（2026-10-07，后端卡死那次）：`/v1/models` **秒回**，
    `/v1/embeddings` 25 秒无响应。⇒ 拿 `/v1/models` 当健康检查会
    在最需要报警的时候报「正常」—— 那个端点根本不碰推理。
    ⚠ 但**只用**它也不够：那正是本函数要区分「活着」与「等得到」的原因。

    ## 为什么用 `detect_backend` 认后端

    ollama 原生是 `/api/embeddings` + `{"prompt"}`，
    llama-server 是 `/v1/embeddings` + `{"input":[...]}`。
    打错形状会拿到 404，看起来像「后端不在」，而真相是「形状不对」。
    """
    global _EMBED_PROBE_CACHE
    now = time.monotonic()
    if _EMBED_PROBE_CACHE and now - _EMBED_PROBE_CACHE[0] < _EMBED_PROBE_TTL:
        return _EMBED_PROBE_CACHE[1], _EMBED_PROBE_CACHE[2]
    # ⚠⚠⚖ **single-flight**（2026-10-23 · 第四十九轮 · 账本 **D69**）
    #
    #   **为什么**：实测（真库 18,962 篇 / 1,179,227 块）——
    #     · 单发 `/api/papers/stats` = **0.82 s**
    #     · **8 个并发**打同一个端点 = **每个 14.3 s**（吞吐掉到 0.56 req/s）
    #     · 8 个并发**直连 SQLite**（同一批查询）= **总墙钟 0.70 s**
    #       ⇒ ⇒ **不是数据库慢**
    #     · 8 个并发**进程内**调 `stats()` = **14.3 s**
    #       ⇒ ⇒ **排队发生在端点内部**
    #     · 打桩计数 = **8 个并发把探针跑了 8 次**
    #       ⇒ ⇒ **根因就是这里没有 single-flight**
    #
    #   **为什么它会疼**：探针最坏 `5s（detect）+ 15s（embed_one）＝ 20s`
    #   ⇒ ⇒ N 个并发调用 ⇒ N 次探针 ⇒ ⇒ 排在**单线程**的嵌入后端后面
    #   ⇒ ⇒ 队列轻易越过前端那 8 秒的上限 ⇒ ⇒ **前端自己放弃**
    #   ⇒ ⇒ 而后端那次请求的回应**是 `200 OK`**
    #   ⇒ ⇒ 界面上「① 库里有什么」那一格变成「⚠ 统计接口失败」。
    #
    # ⚖⚠⚠ **拿锁之后必须再查一次缓存** ⇒ ⇒ 否则 N 个并发调用会排成 N 次探针
    #   （那正是加锁**之前**的样子）⇒ ⇒ 所以这是**双检锁**。
    with _EMBED_PROBE_LOCK:
        now = time.monotonic()
        if _EMBED_PROBE_CACHE and now - _EMBED_PROBE_CACHE[0] < _EMBED_PROBE_TTL:
            return _EMBED_PROBE_CACHE[1], _EMBED_PROBE_CACHE[2]
        try:
            from core.embed_limits import detect_backend, embed_one
            url = resolve_embed_url()
            model = _configured_embed_model()
            be = detect_backend(url, timeout=5)
            if be is None or be.kind not in ("ollama", "llama-server"):
                # ⚠ 只有走到这里才叫「连不上」。`detect_backend` 内部打的是
                #   `/api/tags`（ollama）或 `/health`+`/v1/models`（llama-server），
                #   实测都是 0.0 秒的 200 ⇒ 它过不了，就是**真的**连不上。
                detail = "认不出 %s 上的后端（%s）" % (url, getattr(be, "kind", "?"))
                _EMBED_PROBE_CACHE = (now, False, detail)
                return False, detail
            vec, _n, err = embed_one(url + be.endpoint, model, "探针",
                                     timeout=EMBED_QUERY_TIMEOUT,
                                     ladder=(16,), oai=bool(be.oai))
            if vec:
                _EMBED_PROBE_CACHE = (now, True, "%s（%s）可用" % (url, be.kind))
                return True, _EMBED_PROBE_CACHE[2]
            # ⚠⚠ 到了这里，后端**已经证明自己是活的**（上面 `detect_backend`
            #   过了）而向量算不出来 ⇒ 这是 `busy`，**不是** `unreachable`。
            #   reason 要**逐字**带给界面：超时、HTTP 404、槽被占满
            #   是三种不同的处境，用户该做的事也不同。
            detail = "%s 连着（%s），但 %ds 内算不出向量：%s" % (
                url, be.kind, EMBED_QUERY_TIMEOUT, err or "（后端没给原因）")
            _EMBED_PROBE_CACHE = (now, "busy", detail)
            return "busy", detail
        except Exception as e:                     # noqa: BLE001
            # 探针自己坏了 ⇒ `None`（没探过），不是 False（探了不通）。
            _EMBED_PROBE_CACHE = (now, None, "探针自身异常：%s" % e)  # type: ignore[assignment]
            return None, "探针自身异常：%s" % e


def _index_legs(conn: Any, tables: Set[str],
                n_chunks: int, n_papers: int) -> Dict[str, Any]:
    """检索三条腿各自的状态：正文（`chunks_fts`）、标题/摘要（`papers_fts`）、
    向量（`embeddings`）。**第三条的口径与前两条不同**，见 `_vector_leg`。

    ## 为什么统计端点要报它
    `PaperRetriever.index_status()` 从 2026-10-02 起就会报 `meta_fts`，
    `/health` 与聊天那条路都读得到 —— 但**论文库面板读的是这个统计端点**，
    而它以前一个腿的状态都不给。结果就是：用户在这个面板里看到
    「🔍 关键词检索 · 库：837 篇」，检索一切正常，
    而「标题就叫 Attention Is All You Need 的那篇搜不到」这件事
    **界面上没有任何地方说得出**。

    这与本项目反复出现过的那一类失效同族：后端算出来了，
    消费端没建（或建了但没人调）⇒ 用户永远不知道该做什么。

    前两条腿的口径与 `index_status()` 一致：
      missing  表不存在（老库；2026-10-02 之前建的都没这张表）
      stale    表在但行数与源表对不上（导入路径漏了写）
      ok       行数一致
    """
    def _leg(table: str, want: int) -> Dict[str, Any]:
        if table not in tables:
            return {"state": "missing", "rows": 0}
        try:
            if table == "chunks_fts":
                from db.fts_shape import fts_index_count
                rows = int(fts_index_count(conn) or 0)
            else:
                rows = int(conn.execute(
                    "SELECT COUNT(*) FROM %s" % table).fetchone()[0] or 0)
        except Exception:
            return {"state": "unknown", "rows": 0}
        return {"state": "ok" if rows == want else "stale", "rows": rows}

    def _vector_leg() -> Dict[str, Any]:
        """向量腿：口径与前两条**不同**，因为它多一个「对不对得上」。

        `indexer/search.py` 的 `has_embeddings()` 与 `_vector_search` 都是
        `WHERE model=?` 过滤的 —— 配置里的模型名与库里 `embeddings.model`
        对不上时，向量腿一条都召不回来，`retrieve()` **静默退化成纯 FTS**。
        而本函数上面那个 `n_emb` 数的是**全部行**、不问 model，
        所以面板那行「库内向量 N 条」在这种情况下照样显示 N：
        **库存有、当前配置一条都用不上**，而界面上看不出这件事。

        这正是本项目反复治的那族：后端知道，界面不说。
        所以这里问的是「**当前配置**能不能用上向量」，不是「表里有没有向量」：
          missing  连 `embeddings` 表都没有（老库）
          none     表在，但**当前模型**一条向量都没有
          mismatch 表里有向量，但都不是当前配置的模型 ⇒ **静默退化成纯 FTS**
          ok       当前模型有向量
          unknown  读不出来（不是「没有」）
        `models` 带上库里实际存着的模型名，让用户知道该配成什么。
        """
        if "embeddings" not in tables:
            return {"state": "missing", "rows": 0, "models": [],
                    "configured": _configured_embed_model()}
        try:
            models = [str(r[0]) for r in conn.execute(
                "SELECT DISTINCT model FROM embeddings").fetchall()
                if r and r[0]]
            want = _configured_embed_model()
            rows = int(conn.execute(
                "SELECT COUNT(*) FROM embeddings WHERE model=?",
                (want,)).fetchone()[0] or 0)
        except Exception:
            # 「读不到」不能渲染成「没有」—— 与另外两条腿同一个口径。
            return {"state": "unknown", "rows": 0, "models": [],
                    "configured": _configured_embed_model()}
        if rows:
            # ⚠⚠ 状态判定**不在这里写** —— 走 `indexer.search.vector_leg_state`
            #   （全仓唯一实现）。
            #
            #   2026-10-07 实测过一次「只修一半」的后果：这个函数与
            #   `PaperRetriever.index_status()` 各写了一遍 `rows > 0 ⇒ ok`，
            #   我先改了面板这一份，于是**同一个库、同一时刻**，
            #   面板说 partial 而 `/health` 说 ok —— 用户看到哪一半都像真的。
            #
            #   `rows > 0` 不等于「这条腿开着」：`_vector_search` 是
            #   `SELECT … FROM embeddings WHERE model=?` ⇒ 只有**有向量的那些块**
            #   能被语义腿捞上来。实测 47867 块里 17056 块有向量（36%）时，
            #   报 `ok` 就是把「语义腿只开了三分之一」渲染成正常。
            #
            # ⚠⚠ 第三维：探后端。`rows`/`n_chunks` 都不回答
            #   「检索这条腿连不连得上后端」。两次实测，两个不同的真因：
            #   ① 库里有 27520 条向量、覆盖 57% ⇒ 面板只说「覆盖不足」，
            #      而真因是 `PAPER_EMBED_URL` 没设、检索打 11434（空）
            #      ⇒ 照「补回填」治不好那个。
            #   ② 把 `PAPER_EMBED_URL` **配对之后**（2026-10-07 晚），
            #      `/health` 与 `/v1/models` 都是 0.0 秒的 200，
            #      而 `/v1/embeddings` 要 46~55 秒 ⇒ 查询等不到。
            #      那个形态**不是**「连不上」，得说成 `busy`，
            #      处方也不是「去配 URL」（用户配好了）。
            #      详见 `_probe_embed_backend` 的取证表。
            backend_ok, backend_detail = _probe_embed_backend()
            state = vector_leg_state(rows, n_chunks, backend_ok=backend_ok)
            covered_pct = (100.0 * rows / n_chunks) if n_chunks else 0.0
            payload = {"state": state, "rows": rows, "models": models,
                       "configured": want,
                       "covered": rows, "total": n_chunks,
                       "covered_pct": round(covered_pct, 2),
                       "backend": resolve_embed_url(),
                       "backend_reachable": backend_ok,
                       # ⚠ `backend_reachable` 现在**可能**是字符串 "busy"
                       #   （`backend_ok` 不再是布尔量）。前端要分流的话读
                       #   `state` 本身，别猜 `backend_reachable` 是布尔。
                       "backend_state": ("busy" if backend_ok == "busy"
                                         else ("unknown" if backend_ok is None
                                               else ("ok" if backend_ok
                                                     else "unreachable"))),
                       "backend_detail": backend_detail}
            if state == "partial":
                payload["remedy"] = ("运行 `python3 -m scripts.papers.backfill_embeddings` "
                                     "把剩下的块补齐")
            elif state == "busy":
                # ⚠⚠ 处方**不能**是「配 PAPER_EMBED_URL」：那个已经配对了，
                #   不然就把用户送去改一个没问题的配置 —— 见上面 ②。
                #   也不能是「补回填」：那是 `partial` 的处方。
                # ⚠⚠ 第三条我原本写的是「等 `scripts.backfill_embeddings` 跑完
                #   把单槽让出来」，**被自己的实测否证了**（2026-10-07 晚）：
                #     11450（回填占着单槽）：46.2 / 50.5 / 54.9 秒
                #     11451（**完全空闲**，无任何客户端）：    59.4 秒
                #   ⇒ 慢**不是**因为槽被占，而是这台机器纯 CPU 算一条 bge-m3
                #     就要 ~50 秒。回填跑完只能让你**插得上队**，单条仍要 46 秒
                #     以上 —— 而检索只等 15 秒，**光等回填解不了 busy**。
                #   ⇒ 若留着那条，用户会白等 10 小时（回填 ETA）然后发现没变好。
                payload["remedy"] = (
                    "后端在跑，但算一条向量比检索的 %d 秒超时还慢"
                    "（实测本机纯 CPU 46~55 秒/条，空闲端口也是 59 秒）"
                    "—— 检索侧等不到它，库里那批向量一条都用不上。"
                    "真办法只有两条：给后端开 GPU（`OLLAMA_NUM_GPU`，或 "
                    "llama-server 去掉 `--device none -ngl 0`）、"
                    "或换一个算得更快的嵌入模型。"
                    "⚠ 等回填跑完解不了这个（空闲端口实测同样要 59 秒），"
                    "它只是让查询能插队"
                    # ⚠ 后端这段是**纯文本**、前端只过一遍 `esc()`
                    #   （转义 `& < > "`），Markdown 的 `**` 会原样显示成星号。
                    #   ⇒ 别在这里写 Markdown 强调，要强调就用括号或 ⚠。
                    % EMBED_QUERY_TIMEOUT)
            elif state == "unreachable":
                # ⚠ 补回填**治不了**这个：库里已经有向量了，缺的是「能连上后端」。
                #   给出可照抄的配法，因为 `resolve_embed_url` 只读
                #   `PAPER_EMBED_URL`（默认 11434）。
                payload["remedy"] = (
                    "让嵌入后端可达：确认它在跑，并用环境变量把检索指向它 —— "
                    "`PAPER_EMBED_URL=<后端地址> python3 -m app.backend.server`"
                    "（检索侧的地址只认这个变量，不读界面配置）")
            return payload
        # 表里有向量却都不是当前配置 ⇒ 必须说「对不上」而不是「没建」：
        # 「没建」会把用户指去重新导入论文（治不好这个），
        # 而真正要做的是把嵌入模型配成库里那个名字。
        state = "mismatch" if models else "none"
        return {"state": state, "rows": 0, "models": models, "configured": want}

    return {"body": _leg("chunks_fts", n_chunks),
            "meta": _leg("papers_fts", n_papers),
            "vector": _vector_leg()}


#: `/api/papers/stats` 的短 TTL 缓存（D70 并发放大治理）。
#:
#: 按 `(realpath, main_stat, wal_stat, change_ctr, embed_model, embed_url, probe_fn)`
#: 分键：库有任何写入、换库、切换嵌入模型或测试打桩时立刻自动失效；
#: 高并发只读时双检锁保证一次只算一遍，其余并发请求直接复用结果。
_STATS_TTL_SECONDS = 30.0
_stats_cache: Dict[str, Any] = {"payloads": {}, "lock": threading.Lock()}


def _reset_stats_cache() -> None:
    """测试/写入钩子：清空 `/api/papers/stats` 与 `_score_coverage` 缓存。"""
    with _stats_cache["lock"]:
        _stats_cache["payloads"].clear()
    with _score_coverage_cache["lock"]:
        _score_coverage_cache["payloads"].clear()


def _invalidate_stats_cache(path: Optional[Path] = None) -> None:
    """写库后立刻清除对应库（或全部库）的统计与评分覆盖率缓存。"""
    if path is None:
        _reset_stats_cache()
        return
    try:
        real = os.path.realpath(str(path))
    except OSError:
        real = str(path)
    keys = {real, str(path)}
    with _stats_cache["lock"]:
        for k in keys:
            _stats_cache["payloads"].pop(k, None)
    with _score_coverage_cache["lock"]:
        for k in keys:
            _score_coverage_cache["payloads"].pop(k, None)


def _stats_cache_key(path: Path) -> Tuple[str, Tuple[Any, ...]]:
    fp = _db_fingerprint(path)
    bucket = str(fp[0])
    key = (fp, _configured_embed_model(), resolve_embed_url(), id(_probe_embed_backend))
    return bucket, key


def stats() -> Any:
    """GET /api/papers/stats —— 库级统计。**库不存在时也必须是 200 + status ok**，
    前端靠 `db_exists` / `papers` 决定显示"还没导入"还是"有数据"。"""
    path = db_path()
    bucket, key = _stats_cache_key(path)
    now = time.monotonic()
    hit = _stats_cache["payloads"].get(bucket)
    if hit is not None:
        cached_key, payload, at = hit
        if cached_key == key and (now - at) < _STATS_TTL_SECONDS:
            out = copy.deepcopy(payload)
            out["cached"] = True
            out["age_seconds"] = max(0, int(now - at))
            return out

    with _stats_cache["lock"]:
        now = time.monotonic()
        bucket, key = _stats_cache_key(path)
        hit = _stats_cache["payloads"].get(bucket)
        if hit is not None:
            cached_key, payload, at = hit
            if cached_key == key and (now - at) < _STATS_TTL_SECONDS:
                out = copy.deepcopy(payload)
                out["cached"] = True
                out["age_seconds"] = max(0, int(now - at))
                return out

        exists = path.is_file()
        size = path.stat().st_size if exists else 0
        # 降级时 db_exists/db_size_bytes 要如实反映磁盘状态：文件在（哪怕是坏的）
        # 就是 true + 真实字节数，前端据此区分"还没导入"与"库坏了"
        empty = {
            "papers": 0, "chunks": 0, "embedded": 0, "with_fulltext": 0,
            # ⚖⚠ 2026-10-21 第十九轮：降级时**量不到**正文档档位 ⇒ None（⛔ 不是 0）
            #   —— 0 会让界面说「一篇都没读过正文」，而真相是「整个数都没算出来」。
            "body_grades": None,
            "sources": {}, "year_range": [None, None],
            # ⚠⚠ 降级时给 **None** 不是 0（2026-10-06）：
            #   「库读不到，所以不知道有几篇搜不到」与「一篇都搜不到」是**两件事**。
            #   给 0 会让界面显示「0 篇搜不到」，读起来像「库里都有内容」——
            #   而真相是**整个数都没算出来**。这与 `index_legs` 的 `unknown`
            #   同一口径：读不到就说读不到。
            "unsearchable": None,
            # 检索的三条腿各自的状态。降级时一律 unknown：不是「缺」，
            # 是「不知道」—— 前端要能把「表不存在」和「读不到」分开显示。
            "index_legs": {"body": {"state": "unknown", "rows": 0},
                           "meta": {"state": "unknown", "rows": 0},
                           "vector": {"state": "unknown", "rows": 0,
                                      "models": [],
                                      "configured": _configured_embed_model()}},
            "db_exists": exists, "db_size_bytes": size,
            # 前端空态要告诉用户"往哪个文件导"才有用 —— 打包后 data_root()
            # 和项目根不是同一处，见 _degraded_envelope 的注释
            "db_path": str(path),
        }
        try:
            conn = _connect(path)
        except _Degraded as d:
            payload = _degraded_envelope(d.reason, d.kind, d.remedy, **empty)
        else:
            try:
                tables = _tables(conn)
                if "papers" not in tables:
                    raise _Degraded("库里没有 papers 表（可能是空文件或非本应用的库）")
                cols = _columns(conn, "papers")
                n_papers = int(conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0] or 0)
                n_chunks = (int(conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] or 0)
                            if "chunks" in tables else 0)
                n_emb = (int(conn.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0] or 0)
                         if "embeddings" in tables else 0)

                sources: Dict[str, int] = {}
                if "source" in cols:
                    sources = {str(k): int(n) for k, n in
                               conn.execute("SELECT p.source, COUNT(*) FROM papers p "
                                            "WHERE p.source IS NOT NULL AND p.source <> '' "
                                            "GROUP BY p.source")}
                year_range: List[Any] = [None, None]
                if "year" in cols and n_papers:
                    r = conn.execute("SELECT MIN(p.year), MAX(p.year) FROM papers p "
                                     "WHERE p.year IS NOT NULL").fetchone()
                    year_range = [r[0], r[1]]

                n_full = 0
                if "meta_json" in cols:
                    for (raw,) in conn.execute("SELECT p.meta_json FROM papers p"):
                        if not raw:
                            continue
                        try:
                            meta = json.loads(raw)
                        except (ValueError, TypeError):
                            continue
                        if isinstance(meta, dict) and _has_fulltext(meta):
                            n_full += 1

                payload = {
                    "status": "ok", "degraded": False, "degraded_reason": None,
                    "papers": n_papers, "chunks": n_chunks, "embedded": n_emb,
                    "with_fulltext": n_full, "sources": sources, "year_range": year_range,
                    # ⚖ 2026-10-21 第十九轮：与卡片徽章**同源**的正文档档位篇数
                    #   （`body_grade_of`，唯一一份）⇒ 统计行与徽章不可能再互相打架。
                    "body_grades": _body_grade_counts(conn, n_papers),
                    "unsearchable": _unsearchable_papers(conn, tables, cols),
                    "index_legs": _index_legs(conn, tables, n_chunks, n_papers),
                    "db_exists": True, "db_size_bytes": size,
                    # 前端空态要拼导入命令，必须知道往哪个文件导（见 _degraded_envelope）
                    "db_path": str(path),
                }
            except _Degraded as d:
                payload = _degraded_envelope(d.reason, d.kind, d.remedy, **empty)
            except Exception as e:
                payload = _degraded_envelope("统计时出现未预期错误：%s" % type(e).__name__, **empty)
            finally:
                conn.close()

        payload["measured_at"] = datetime.now().astimezone().isoformat(
            timespec="seconds")
        payload["cached"] = False
        payload["age_seconds"] = 0
        if not payload.get("degraded"):
            post_bucket, post_key = _stats_cache_key(path)
            if post_key == key:
                _stats_cache["payloads"][post_bucket] = (
                    post_key, copy.deepcopy(payload), time.monotonic(),
                )
        return payload


def _reset_debt_cache() -> None:
    """测试钩子：清掉欠账缓存（**按库路径**分桶，见 `_debt_cache`）。"""
    _debt_cache["payloads"].clear()


#: 欠账盘点的缓存：{库路径: (payload, 算于的 monotonic 时刻)}。
#:
#: ⚠ **必须按库路径分桶**：测试会拿不同的临时库依次调用同一个模块
#:   ⇒ 不分桶就会把 A 库的数报给 B 库（这是**报错数**，比报错更坏）。
#: ⚠ 缓存 TTL = 300 s：真库全量盘点约 **2.5 s**（实测 2026-10-20），
#:   而欠账只在「导入/回填之后」才变 ⇒ 5 分钟内复用是安全的。
_DEBT_TTL_SECONDS = 300.0
_debt_cache: Dict[str, Any] = {"payloads": {}, "lock": threading.Lock()}


#: 空间分组：把 dbstat 的每个对象归到四类里。
#:
#: ⚠⚠ **为什么要有这一层**：dbstat 会给出 **20 个**对象（真库实测），
#:   逐个印在界面上没人看得懂；而「空间都被谁占了」这个问题真正要回答的是
#:   「向量占多少 · 正文占多少 · 索引占多少」。
#: ⚖ 分组表写在**这里**（不是前端）⇒ 前端不许自己拼一套归类。
#: ⚠ 归不到任何一组的进「其它」，⛔ 不许悄悄丢掉（否则加起来对不上）。
_SPACE_GROUPS: Tuple[Tuple[str, str, Tuple[str, ...]], ...] = (
    ("vectors", "向量", ("embeddings", "idx_embeddings_model")),
    ("body", "正文块", ("chunks", "idx_chunks_paper")),
    ("fts", "全文索引", (
        "chunks_fts_content", "chunks_fts_data", "chunks_fts_docsize",
        "chunks_fts_idx", "chunks_fts_config", "papers_fts_content",
        "papers_fts_data", "papers_fts_docsize", "papers_fts_idx",
        "papers_fts_config")),
    ("meta", "元数据", (
        "papers", "authors", "paper_authors", "retrieval_log",
        "idx_papers_venue", "idx_papers_year")),
)


def _space_groups(parts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """把 dbstat 的对象归成四类（+ 其它）。

    ⚠ 归类表在 `_SPACE_GROUPS`；**归不到的一律进「其它」**，
    ⛔ 不许丢掉（否则「各类之和 ≠ 库大小」，界面就会自己跟自己打架）。
    """
    by_name = {str(p["name"]): int(p["bytes"]) for p in parts}
    used = set()
    out: List[Dict[str, Any]] = []
    for key, label, names in _SPACE_GROUPS:
        total = 0
        for n in names:
            if n in by_name:
                total += by_name[n]
                used.add(n)
        out.append({"key": key, "label": label, "bytes": total,
                    "objects": [n for n in names if n in by_name]})
    other = sum(v for k, v in by_name.items() if k not in used)
    out.append({"key": "other", "label": "其它", "bytes": other,
                "objects": sorted(k for k in by_name if k not in used)})
    out.sort(key=lambda g: -int(g["bytes"]))
    return out


def _fmt_bytes(n: Optional[int]) -> str:
    """字节数 → 人话。⚖ **量不到（None）⇒ "?"**，⛔ 不是 "0 B"。

    ⚖ 单位用 **GiB / MiB**（与账本里那些数的口径一致）⇒
    免得「GB（10^9）」与「GiB（2^30）」两个口径在同一个句子里打架。
    """
    if n is None:
        return "?"
    v = float(n)
    if v >= (2 ** 30):
        return "%.2f GiB" % (v / float(2 ** 30))
    if v >= (2 ** 20):
        return "%.1f MiB" % (v / float(2 ** 20))
    return "%d B" % int(v)


def _space_parts(conn: sqlite3.Connection) -> Optional[List[Dict[str, Any]]]:
    """空间被谁占了（`dbstat` 按对象）。

    ⚠ **dbstat 不可用时给 None**，不是空列表 ——
      「量不到每一块占多少」与「没有任何对象占空间」是两件事。
    """
    try:
        rows = conn.execute(
            "SELECT name, SUM(pgsize) FROM dbstat GROUP BY name").fetchall()
    except sqlite3.Error:
        return None
    parts: List[Dict[str, Any]] = []
    for name, size in rows:
        if not name or str(name).startswith("sqlite_"):
            continue
        parts.append({"name": str(name), "bytes": int(size or 0)})
    parts.sort(key=lambda p: -int(p["bytes"]))
    return parts or None


def _debts_payload(conn: sqlite3.Connection, tables: Set[str], cols: Set[str],
                    size_bytes: int, db_path: Optional[Path] = None
                    ) -> Dict[str, Any]:
    """欠账盘点的正文（**四笔账**）。

    ⚠⚠ 三条硬规矩（本项目的老规矩，不是新发明）：
    1. **量不到 ⇒ None**，⛔ 不是 0（缺表 / 缺 JSON1 / dbstat 不可用都要说清）。
    2. **每个数都要带口径**（`what` = 这是什么、`basis` = 怎么算的）
          ⇒ 前端不许自己编一套说法。
    3. **口径要诚实地写出它的粗糙处**
       （例如碎块用的是长度阈值，不是精确分类）。

    ⚠⚠ `db_path` 是**库族占用**的口径入口（2026-10-23 加）：
       空间那一笔账原来**只量主库文件** ⇒ 而同目录下的历史快照
       （本机真库实测 **26.00 GB / 11 份**）**一个字都没报**
       ⇒ ⇒ 真实占用被**少报 7.06 倍** ⇒ ⇒ 那正是目标说的
       「空间占用这些欠账要看得见，而不是藏起来」被违反的那一处。
    """
    n_papers = int(conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0] or 0)
    has_chunks = "chunks" in tables
    has_emb = "embeddings" in tables
    n_chunks = (int(conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] or 0)
                if has_chunks else None)
    n_emb = (int(conn.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0] or 0)
             if has_emb else None)

    # ── ① 引用未核实：既没有 DOI、也没有官方链接 ⇒ 自动核验不了出处 ──
    # ⚠ `json_valid` 兜底：库里若有一条 meta_json 是坏的，
    #   `json_extract` 会让**整条查询报错**（而不是只跳过那一条）。
    if "meta_json" in cols:
        n_unver = int(conn.execute(
            "SELECT COUNT(*) FROM papers WHERE "
            "coalesce(json_extract(CASE WHEN json_valid(meta_json) THEN meta_json "
            "ELSE '{}' END, '$.doi'), '') = '' AND "
            "coalesce(json_extract(CASE WHEN json_valid(meta_json) THEN meta_json "
            "ELSE '{}' END, '$.url_official'), '') = ''"
        ).fetchone()[0] or 0)
        cit_state, cit_papers = "ok", n_unver
    else:
        cit_state, cit_papers = "missing", None

    # ── ② 正文残缺：块级 ──
    # ⚠ 碎块用**长度阈值**（<40 字符）⇒ 它**包含真小节标题**，
    #   不是精确的「残缺」⇒ `basis` 里写明这一点（不许把粗口径说成细口径）。
    if has_chunks:
        # ⚠⚠⚠ **碎块与空块必须互斥**（实测踩到两次）：
        #   ① 原来写的是 `length(text) > 0 AND length(text) < 40`
        #      ⇒ 一条**只有空白**的块（长度 3、trim 后为空）**同时**被算成
        #      「碎块」与「空块」⇒ 两笔账重叠，界面上两个数会互相矛盾。
        #   ② 只把 `length(text) > 0` 换成 `trim(...) <> ''` **还不对**：
        #      ⚠ **SQLite 的 `length()` 遇 NUL 字节即停**（文档原话：
        #      "the number of characters in X prior to the first NUL character"）
        #      ⇒ 抽取器给公式区块加的 `\x00` 标记会让 `length(text)` 变成 **0**，
        #      而 `trim()` 看到的仍是非空串 ⇒ 这种**整块正文**（实测 407 块、
        #      每块约 1.7 KB）会被错算成「碎块」，实测多算 407 块
        #      （54,703 vs 正确的 54,296）。
        #      ⇒ 三个子句缺一不可：
        #        `length(text) > 0`        —— 排除 NUL 开头（length 读成 0）的整块
        #        `length(text) < 40`       —— 短
        #        `trim(coalesce(text,'')) <> ''` —— 不是纯空白（与空块互斥）
        short_blocks = int(conn.execute(
            "SELECT COUNT(*) FROM chunks WHERE "
            "length(text) > 0 AND length(text) < 40 "
            "AND trim(coalesce(text,'')) <> ''").fetchone()[0] or 0)
        empty_blocks = int(conn.execute(
            "SELECT COUNT(*) FROM chunks WHERE trim(coalesce(text,'')) = ''"
        ).fetchone()[0] or 0)
        no_section_blocks = int(conn.execute(
            "SELECT COUNT(*) FROM chunks WHERE section IS NULL OR trim(section) = ''"
        ).fetchone()[0] or 0)
        body_state = "ok"
    else:
        short_blocks = empty_blocks = no_section_blocks = None
        body_state = "missing"

    # ── ③ 向量缺口：块级 + 篇级 + **分档篇数** ──
    # ⚖⚠ **一趟聚合代替两趟**（2026-10-22 改）：
    #   原来两条 SQL（缺块数 / 缺篇数）**各扫一遍** `chunks LEFT JOIN embeddings`
    #   ⇒ 现在一趟 `GROUP BY paper_id` 顺带得出**每篇的档位**
    #   ⇒ 代价**不增**（一趟换两趟），而欠账面板能分得出三档。
    # ⚖ 档位用 `_vector_state_of`，与列表接口的 `vector.state` 对账。
    # ⚖⚠ **口径逐位保持**（老字段不许变）：
    #   · 缺块数 = Σ(n_chunks − n_vec) ≡ 旧口径「没有向量行的块数」
    #   · 缺篇数 = 「至少缺一块」的篇数 = `partial` + `none` ≡ 旧口径
    if has_chunks and has_emb:
        state_counts = {s: 0 for s in VECTOR_STATES}
        miss_blocks = 0
        n_papers_with_chunks = 0
        vec_rows = conn.execute(
            "SELECT c.paper_id, COUNT(*) AS n_chunks, COUNT(e.chunk_id) AS n_vec "
            "FROM chunks c LEFT JOIN embeddings e ON e.chunk_id = c.id "
            "GROUP BY c.paper_id").fetchall()
        for r in vec_rows:
            # ⚠⚠⚠ **变量名不许与外层的 `n_chunks` 撞**（2026-10-22 实测踩到）：
            #   循环里写成 `n_chunks = int(r[1] or 0)` ⇒ 循环一结束，外层的
            #   「全库总块数」就被**最后一篇的块数覆盖** ⇒ 响应里的
            #   `of_blocks` 变成 2（而不是 8）⇒ **分母被改坏**。
            #   ⇒ 这里的局部量一律叫 `n_c` / `n_v`。
            n_c = int(r[1] or 0)
            n_v = int(r[2] or 0)
            n_papers_with_chunks += 1
            miss_blocks += max(0, n_c - n_v)
            state_counts[_vector_state_of(n_c, n_v)] += 1
        # ⚠ 压根没有块的论文（`empty` 档）不在 `chunks` 表里 ⇒ 从总篇数里补
        state_counts["empty"] += max(0, n_papers - n_papers_with_chunks)
        miss_papers = state_counts["partial"] + state_counts["none"]
        vec_state = "ok"
    else:
        miss_blocks = miss_papers = None
        state_counts = None
        vec_state = "missing"

    # ── ③b 缺口拆两档（D31 · 2026-10-22）────────────────────────────
    # ⚖⚠⚠ **一笔「按策略永远不会还」的欠账，不该和「能还的欠账」混成一个数**
    #
    # ⚖ 事实（真库实测 · 2026-10-22 · 本机 `memory_store/papers.db`）：
    #   缺向量的块 **108,652** ⇒ **全部**落在参考文献小节（`is_reference_section`）
    #   ⇒ 而回填脚本**按策略不补参考文献段**（`--include-non-semantic` 默认关）
    #   ⇒ ⇒ **真正「该补而没补」= 0 块 / 0 篇**
    #   ⇒ ⇒ 面板原来报的那个「108,652 块缺口」是一笔**永远还不上**的账
    #   ⇒ ⇒ 用户看到的是「还差十万多块」⇒ 而它**永远补不上** ⇒ **假红灯**。
    #
    # ⚖⚠ **口径不许自己写 SQL**（账本原话）：
    #   「口径的权威来源是回填脚本那一份（`non_semantic_chunk_ids`）⇒ 不是自己写的 SQL」
    #   ⇒ 而那份口径的**精判**就是 `core.sections.is_reference_section`
    #   ⇒ 粗筛模式现在**只有一份**（`core/sections.py::REFERENCE_SECTION_LIKE`）
    #   ⇒ 检索腿 · 回填脚本 · 本面板 **三处读同一份** ⇒ 不会分家。
    #
    # ⚖ 实测代价：这条 GROUP BY（1,091,555 行）**0.27 s**（热页缓存）⇒
    #   面板本来就要跑一趟同量级的聚合 ⇒ **代价不增**。
    fillable_blocks = fillable_papers = None
    unfillable_blocks = unfillable_papers = None
    if vec_state == "ok":
        gap_rows = conn.execute(
            "SELECT c.paper_id, c.section, COUNT(*) "
            "FROM chunks c LEFT JOIN embeddings e ON e.chunk_id = c.id "
            "WHERE e.chunk_id IS NULL "
            "GROUP BY c.paper_id, c.section").fetchall()
        # ⚖ 精判在 Python 侧（SQLite 没有正则）⇒ 先把**段名**判准，
        #   再拿它去分块数（段名只有几十种 ⇒ 精判只跑几十次，不是十万次）。
        ref_sections = {sec for _pid, sec, _n in gap_rows
                        if is_reference_section(sec)}
        fillable_blocks = unfillable_blocks = 0
        fillable_pids = set()
        unfillable_pids = set()
        for pid, sec, n in gap_rows:
            if sec in ref_sections:
                unfillable_blocks += n
                unfillable_pids.add(pid)
            else:
                fillable_blocks += n
                fillable_pids.add(pid)
        fillable_papers = len(fillable_pids)
        unfillable_papers = len(unfillable_pids)

    # ⚖⚠⚖ **「这是什么」不许写死**（2026-10-22 改）：
    #   原来那句是**静态**的：「这些块没有向量 ⇒ 概念级检索召不回它们（聊天那条路）」
    #   ⇒ ① **缺口为 0 时它仍然说「这些块没有向量」** ⇒ 那是**假话**
    #   ⇒ ② 它把「329 篇完全召不回」与「10,267 篇只召不回一部分」**混成一句**
    #      ⇒ 用户分不出**后果完全不同**的两件事（前者整篇召不回，后者只召不回一部分）
    #   ⇒ 现在**按真实情况说话**（⛔ 口径归后端 ⇒ 前端原样显示，不自己编）。
    # ⚖⚠ **这一句不许带篇数**（2026-10-22 定）：篇数由前端那一行按档排版
    #   （`vectorGapText`：一条向量都没有 N 篇 · 缺一部分 N 篇 · 向量齐 N 篇）
    #   ⇒ 同一行里**不许**出现两遍数字或两套说法（同一个决定的两张脸）。
    # ⚖ `state` 的语义**不动**（`ok` = 量到了 · `missing` = 量不到）⇒
    #   「量不到」与「有欠账」**不许混成一个词**（那会让真库守卫变红）。
    if vec_state == "missing":
        vec_what = "向量腿量不到 ⇒ 说不清有没有缺口（⛔ 这不是「没有缺口」）"
    elif not miss_blocks:
        vec_what = "所有块都有向量 ⇒ 概念级检索能覆盖全库（没有缺口）"
    elif fillable_blocks:
        vec_what = ("真正能还的缺口：%d 块（回填能补）；"
                    "另有 %d 块落在参考文献小节 ⇒ 按策略不补 ⇒ 不是欠账。"
                    "概念级检索（聊天那条路）召不回这些块："
                    "一条向量都没有的整篇召不回，"
                    "缺一部分的只召不回缺的那几块"
                    % (fillable_blocks, unfillable_blocks))
    else:
        vec_what = ("真正能还的缺口 = 0 块 ⇒ 回填已把能补的都补上了；"
                    "另有 %d 块落在参考文献小节 ⇒ 按策略不补 ⇒ 不是欠账。"
                    "概念级检索（聊天那条路）召不回这些块："
                    "一条向量都没有的整篇召不回，"
                    "缺一部分的只召不回缺的那几块"
                    % (unfillable_blocks,))

    # ── ④ 空间占用 ──
    parts = _space_parts(conn)
    space_state = "ok" if parts is not None else "unknown"

    # ⚠⚠ 2026-10-23：**库族在磁盘上的真实占用**（不只是主库文件）
    #   ⇒ 原来这里只报主库大小 ⇒ 而同目录的历史快照（本机实测 26.00 GB）
    #   **一个字都没报** ⇒ ⇒ 真实占用被少报 **7.06 倍**
    #   ⇒ ⇒ 那正是目标说的「空间占用这些欠账要看得见，而不是藏起来」
    #   被违反的那一处。
    # ⚖ 口径住在 `core/snapshots.py`（**唯一一份**）⇒ 面板 / CLI / 迁移脚本同一份。
    footprint: Dict[str, Any] = {
        "live_bytes": None, "snapshot_bytes": None, "total_bytes": None,
        "snapshots": None, "reclaimable_bytes": None,
        "keep": _snapshots.SNAPSHOT_KEEP_DEFAULT, "scope": None,
    }
    if db_path is not None:
        try:
            footprint = _snapshots.library_footprint(
                Path(db_path), keep=_snapshots.SNAPSHOT_KEEP_DEFAULT)
        except OSError:
            pass  # ⚖ 量不到 ⇒ 保持 None（⛔ 不是 0）

    n_snap = len(footprint.get("snapshots") or []) if footprint.get("snapshots") is not None else None
    reclaimable = footprint.get("reclaimable_bytes")
    if footprint.get("total_bytes") is None:
        space_what = "量不到这个库族在磁盘上占了多少"
    elif reclaimable:
        space_what = ("这个库族在磁盘上共占 %s，其中 %s 是 %d 份历史快照"
                      "（迁移脚本留下的回退网）⇒ 按保留 %d 份的策略，"
                      "%s 可以回收 ⇒ **磁盘真正被占住的是报出来的这个数**，"
                      "不是主库文件那么大"
                      % (_fmt_bytes(footprint["total_bytes"]),
                         _fmt_bytes(footprint["snapshot_bytes"]), int(n_snap or 0),
                         int(footprint.get("keep") or 0),
                         _fmt_bytes(reclaimable)))
    else:
        space_what = ("这个库族在磁盘上共占 %s（活库 %s + 历史快照 %s）"
                      % (_fmt_bytes(footprint["total_bytes"]),
                         _fmt_bytes(footprint["live_bytes"]),
                         _fmt_bytes(footprint["snapshot_bytes"])))

    return {
        "status": "ok", "degraded": False, "degraded_reason": None,
        "library": {
            "papers": n_papers,
            "blocks": n_chunks,
            "vectors": n_emb,
            "size_bytes": int(size_bytes or 0),
        },
        "debts": {
            "citations_unverified": {
                "label": "引用未核实",
                "state": cit_state,
                "papers": cit_papers,
                "of_papers": n_papers,
                "what": "既没有 DOI 也没有官方链接 ⇒ 自动核验不了这篇的出处",
                "basis": "papers.meta_json 里 doi 与 url_official 都取不到就算一篇",
                "remedy": None,
            },
            "body_incomplete": {
                "label": "正文残缺",
                "state": body_state,
                "short_blocks": short_blocks,
                "empty_blocks": empty_blocks,
                "no_section_blocks": no_section_blocks,
                "of_blocks": n_chunks,
                "what": "碎块与无小节名的块 —— 召回时可能被当命中端给用户",
                "basis": "碎块 = length(text) > 0 且 < 40 且 trim 后非空的**粗口径**"
                         "（含真小节标题，不是精确分类，且与空块互斥；"
                         "⚠ SQLite 的 length() 遇 NUL 即停，所以公式区的整块"
                         "不会被误算成短块）；空块 = trim 后为空",
                "remedy": None,
            },
            "vector_gap": {
                "label": "向量缺口",
                "state": vec_state,
                "blocks": miss_blocks,
                "papers": miss_papers,
                # ⚖⚠ **D31（2026-10-22）：一个总数说不了「后果」** ——
                #   `blocks`/`papers` 是**毛缺口**（含按策略不会补的那部分）
                #   ⇒ 而用户看到的是「还差十万多块」⇒ 而它**永远补不上**
                #   ⇒ ⇒ 于是**另给两个数**：
                #   · `fillable_*` = 回填**能还**的（真正的欠账）
                #   · `unfillable_*` = 落在参考文献小节、**按策略不补**的（不是欠账）
                # ⚖⚠ **量不到时是 None**（⛔ 不是 0 —— 「量不到」≠「没有」）。
                "fillable_blocks": fillable_blocks,
                "fillable_papers": fillable_papers,
                "unfillable_blocks": unfillable_blocks,
                "unfillable_papers": unfillable_papers,
                # ⚖⚠ **分档篇数**（2026-10-22 加）：一个总数说不了「后果」——
                #   「329 篇一条向量都没有」（完全召不回）与「10,267 篇缺一部分」
                #   （只召不回一部分）**处理方式完全不同** ⇒ 必须分开报。
                #   ⚖ 档位判定与列表接口的 `vector.state` 共用 `_vector_state_of`。
                #   ⚖ 量不到时是 **None**（⛔ 不是全 0 —— 「没有向量腿」≠「有缺口」）。
                "states": state_counts,
                "of_blocks": n_chunks,
                "of_papers": n_papers,
                "what": vec_what,
                "basis": "chunks LEFT JOIN embeddings ON chunk_id，"
                         "没有对应向量行的块算缺；"
                         "分档按每篇的块数与有向量的块数比（ok/partial/none/empty）；"
                         "⚖⚠ 缺口两档的**精判**是 `core.sections.is_reference_section`"
                         "（与回填脚本 `non_semantic_chunk_ids` **同一份**）⇒ "
                         "「按策略不补」= 落在参考文献小节 ⇒ **不是欠账**",
                "remedy": "python3 -m scripts.papers.backfill_embeddings"
                          "（默认 dry-run，加 --apply 才写库；需本地 ollama 跑着）",
            },
            "space": {
                "label": "空间占用",
                "state": space_state,
                # ⚖⚠ `total_bytes` = **主库文件**大小（历史语义，守卫钉着）
                #   ⇒ 真正占住磁盘的那个数是 `footprint_bytes`（含全部历史快照）
                #   ⇒ 两个数**都在**，不许拿其中一个冒充另一个。
                "total_bytes": int(size_bytes or 0),
                "parts": parts,
                "groups": (_space_groups(parts) if parts is not None else None),
                # ⚖⚠ 2026-10-23 新增：**库族在磁盘上的真实占用**
                #   （活库 + 全部历史快照 + 各自的边车）
                "footprint_bytes": footprint.get("total_bytes"),
                "live_bytes": footprint.get("live_bytes"),
                "snapshot_bytes": footprint.get("snapshot_bytes"),
                "reclaimable_bytes": footprint.get("reclaimable_bytes"),
                "snapshots": footprint.get("snapshots"),
                "keep_snapshots": footprint.get("keep"),
                "what": space_what,
                "basis": "dbstat 按对象统计（sqlite_* 内部对象已剔除）；"
                         "分组口径见 _SPACE_GROUPS。"
                         "⚖⚠ total_bytes **只算主库文件**；"
                         "footprint_bytes 才是**这个库族在磁盘上的实占**"
                         "（活库 + 全部历史快照，各带自己的边车）——"
                         "口径见 `core/snapshots.py`（仓里唯一一份）；"
                         "reclaimable_bytes = 按保留 %s 份的策略可回收的量"
                         % (footprint.get("keep"),),
                "remedy": "python3 -m core.snapshots --keep %s"
                          "（默认只报告；加 --apply 才删）"
                          % (footprint.get("keep"),),
            },
        },
    }


def debts() -> Any:
    """GET /api/papers/debts —— **欠账盘点**：库里还有什么问题。

    ⚠⚠ 为什么要单独一个端点（而不是塞进 `/api/papers/stats`）：
    `/api/papers/stats` 是**面板每次刷新就打**的，而全量盘点要扫 100 万块
    ⇒ 塞进去会把面板拖死。
    ⇒ 这里**缓存 300 s**，并在响应里带 `measured_at` / `cached` / `age_seconds`
    ⇒ 界面能说清「这个数是什么时候算的」。
    ⚖⚠ **代价必须带口径**（2026-10-21 第十九轮实测更正）：
    同一进程里连算两次 ⇒ **冷 6.77 s / 热 2.64 s**（副本 4.96 GB · 1,091,555 块 ·
    本机 M4 Pro 沙箱）⇒ ⇒ **「约 2.5 s」是热缓存那一趟**，
    而**用户第一次点要等的是冷的那一趟**（本机 6.8～8.3 s，含 HTTP 往返）。
    ⇒ 引用这个数时必须写明是冷是热，否则界面会低估用户实际等待。
    ⚖ **真库就是本机这份**（`memory_store/papers.db` ⇒ 账本 §1.1）
      ⇒ ⇒ 本机跑出来的数**是真库的数**，可复算
      ⇒ ⇒ ⚠⚠ 但**服务器副本**上的数**不可迁移**（索引形状不同 ⇒ D19）
      ⇒ ⇒ ⇒ 引用前看清是哪一份库。

    ⚠ 库读不到时**照样 200**（与 `/api/papers/stats` 同一口径），
    且 `debts` 是 **None** —— ⛔ 不是全 0（「量不到」不是「没有欠账」）。
    """
    path = db_path()
    key = str(path)
    now = time.time()
    hit = _debt_cache["payloads"].get(key)
    if hit is not None:
        payload, at = hit
        if (now - at) < _DEBT_TTL_SECONDS:
            out = dict(payload)
            out["cached"] = True
            out["age_seconds"] = max(0, int(now - at))
            return out

    lock = _debt_cache["lock"]
    with lock:
        # ⚠ 拿到锁后再查一次：等锁期间可能已经有人算好了；重新取 now 避免负数 age_seconds。
        now = time.time()
        hit = _debt_cache["payloads"].get(key)
        if hit is not None:
            payload, at = hit
            if (now - at) < _DEBT_TTL_SECONDS:
                out = dict(payload)
                out["cached"] = True
                out["age_seconds"] = max(0, int(now - at))
                return out

        exists = path.is_file()
        size = path.stat().st_size if exists else 0
        if not exists:
            payload = {
                "status": "ok", "degraded": True,
                "degraded_reason": "论文库文件不存在（还没导入？）",
                "debts": None,
                "library": {"papers": 0, "blocks": None, "vectors": None,
                            "size_bytes": 0},
            }
        else:
            try:
                conn = _connect(path)
            except _Degraded as d:
                payload = {
                    "status": "ok", "degraded": True,
                    "degraded_reason": d.reason,
                    "degraded_kind": d.kind, "degraded_remedy": d.remedy,
                    "debts": None,
                    "library": {"papers": 0, "blocks": None, "vectors": None,
                                "size_bytes": size},
                }
            else:
                try:
                    tables = _tables(conn)
                    if "papers" not in tables:
                        raise _Degraded("库里没有 papers 表")
                    payload = _debts_payload(conn, tables,
                                             _columns(conn, "papers"), size,
                                             db_path=path)
                except _Degraded as d:
                    payload = {
                        "status": "ok", "degraded": True,
                        "degraded_reason": d.reason,
                        "degraded_kind": d.kind, "degraded_remedy": d.remedy,
                        "debts": None,
                        "library": {"papers": 0, "blocks": None, "vectors": None,
                                    "size_bytes": size},
                    }
                except Exception as e:
                    payload = {
                        "status": "ok", "degraded": True,
                        "degraded_reason": "盘点欠账时出现未预期错误：%s"
                                           % type(e).__name__,
                        "debts": None,
                        "library": {"papers": 0, "blocks": None, "vectors": None,
                                    "size_bytes": size},
                    }
                finally:
                    conn.close()

        payload["measured_at"] = datetime.now().astimezone().isoformat(
            timespec="seconds")
        payload["cached"] = False
        payload["age_seconds"] = 0
        _debt_cache["payloads"][key] = (payload, time.time())
        return payload


def get_paper(paper_id: str) -> Any:
    """GET /api/papers/{paper_id} —— 详情（PaperSummary + meta + 卡片字段 + 插图）。"""
    if not paper_id:
        return JSONResponse(status_code=404, content={
            "status": "error", "error": "论文不存在"})
    try:
        conn = _connect(db_path())
    except _Degraded as d:
        return JSONResponse(status_code=200, content=_degraded_envelope(
            d.reason, paper=None, meta={}, motivation="", method="", result="",
            conclusion="", figures=[], chunk_count=0, sections=[]))

    try:
        tables = _tables(conn)
        if "papers" not in tables:
            raise _Degraded("库里没有 papers 表（可能是空文件或非本应用的库）")
        cols = _columns(conn, "papers")
        if "id" not in cols:
            raise _Degraded("papers 表缺少 id 列")
        row = conn.execute("SELECT * FROM papers p WHERE p.id = ? LIMIT 1",
                           (paper_id,)).fetchone()
        if row is None:
            return JSONResponse(status_code=404, content={
                "status": "error", "error": "论文不存在", "id": paper_id})
        meta = _meta_of(row, cols)
        names = _author_map(conn, [paper_id], tables).get(paper_id) or [
            str(a).strip() for a in (meta.get("authors") or [])
            if isinstance(meta.get("authors"), list) and str(a).strip()]
        chunk_count = None
        card_text = ""
        if "chunks" in tables:
            n = int(conn.execute(
                "SELECT COUNT(*) FROM chunks c WHERE c.paper_id = ?",
                (paper_id,)).fetchone()[0] or 0)
            chunk_count = n
            if n:
                r = conn.execute(
                    "SELECT c.text FROM chunks c WHERE c.paper_id = ? "
                    "ORDER BY c.seq LIMIT 1", (paper_id,)).fetchone()
                card_text = (r[0] or "") if r else ""
        card = _card_fields(meta, card_text)
        sections = _sections_of(conn, paper_id)

        detail = _summary(row, cols, meta, names, chunk_count)
        detail.update({
            "meta": meta,
            "motivation": card["motivation"],
            "method": card["method"],
            "result": card["result"],
            "conclusion": card["conclusion"],
            "tldr": card["tldr"],
            "figures": _figures_of(meta),
            # 有哪些小节可看。之前**没有任何端点**返回它，
            # 于是前端的「按小节浏览」既没有数据源也没有参数 ——
            # 后端 `?section=` 过滤早就能用，但没人调用。
            "sections": sections,
        })
        # 成功也带 status，和 list / stats / fulltext 保持一致。
        # 同一个端点 404 返 {"status":"error"}、200 却不返 status 的话，
        # 调用方写 `if (r.status === 'error')` 之外的任何判断（比如
        # `if (d.status !== 'ok') throw`）都会在成功路径上炸。
        detail["status"] = "ok"
        return detail
    except _Degraded as d:
        return JSONResponse(status_code=200, content=_degraded_envelope(
            d.reason, paper=None, meta={}, motivation="", method="", result="",
            conclusion="", figures=[], chunk_count=0, sections=[]))
    except Exception as e:
        return JSONResponse(status_code=200, content=_degraded_envelope(
            "查询详情时出现未预期错误：%s" % type(e).__name__,
            paper=None, meta={}, motivation="", method="", result="",
            conclusion="", figures=[], chunk_count=0, sections=[]))
    finally:
        conn.close()


def existing_paper_ids(paper_ids: Sequence[str]) -> Tuple[Optional[Set[str]], Optional[str]]:
    """一批 `paper_id` 里哪些在库里 —— **一次连接、一条 SQL**。

    返回 `(在库里的 id 集合, None)`，或 `(None, 降级原因)`。
    第二个值非 None 表示**查不到**：这时**绝不能**把没命中的 id 判成
    「不在库里」—— 故障渲染成否定结论，用户会以为自己的摘录白记了
    ⇒ 删掉重记，不可逆。

    ## 为什么需要它（2026-10-03 真库实测）

    `GET /api/memory/notes` 一次返回 N 条，每条都要一个 `paper_exists` 旗标。
    逐条调 `get_paper` = N 次开库，而单次实测 **1.04ms**（404 分支 0.69ms）：

        N= 10 →  10ms      N= 50 →  52ms
        N=200 → 208ms      N=500 → 520ms   ← 科研用户记几百条摘录是现实的

    520ms 只为了画几个旗标。这里是 1 次连接 + 1 条 `IN (...)`。

    ## 语义必须与 `get_paper` 一致

    同一张 `papers` 表、同样按 id 精确匹配、不做任何过滤。
    `tests/app/backend/test_notes_api.py` 的元判据直接打**两个真实函数**
    逐条核对返回形状 —— 两者一旦漂移（一边 404、一边 True），
    同一个界面就会在两条路径上给出矛盾的旗标。
    """
    ids = {str(p) for p in paper_ids if str(p or "").strip()}
    if not ids:
        return set(), None
    try:
        conn = _connect(db_path())
    except _Degraded as d:
        return None, d.reason
    try:
        tables = _tables(conn)
        if "papers" not in tables:
            raise _Degraded("库里没有 papers 表（可能是空文件或非本应用的库）")
        cols = _columns(conn, "papers")
        if "id" not in cols:
            raise _Degraded("papers 表缺少 id 列")
        found: Set[str] = set()
        # 分批查：SQLite 的绑定变量上限。**实测本机是 32766**
        # （sqlite3.sqlite_version=3.53.1，SQLITE_LIMIT_VARIABLE_NUMBER=32766，
        #  32767 个就 `OperationalError: too many SQL variables`）——
        # ⚠ 不是常被引用的 999，那是 3.32 以前的默认，我第一版注释就写错了，
        # 连带判据只放了 1500 个 id（远在阈值之下，测的是空气，变异 M4 保持绿）。
        #
        # 那为什么还分批：① 上限**因编译而异**，不能赌每个 Python 构建都是 32766；
        # ② 一条 3 万个占位符的 SQL 本身就不小，分批顺带把峰值内存压下来。
        items = sorted(ids)
        for i in range(0, len(items), 400):
            part = items[i:i + 400]
            q = ",".join("?" * len(part))
            for row in conn.execute(f"SELECT id FROM papers WHERE id IN ({q})", part):
                found.add(str(row[0]))
        return found, None
    except _Degraded as d:
        return None, d.reason
    except Exception as e:
        # 与 get_paper 一致：任何意外都降级成「查不到」，不冒泡成否定结论
        return None, "查询论文存在性时出现未预期错误：%s" % type(e).__name__
    finally:
        conn.close()


def paper_identities(paper_ids: Sequence[str],
                     ) -> Tuple[Optional[Dict[str, Dict[str, str]]], Optional[str]]:
    """一批 `paper_id` → `{id: {"title","title_zh","authors"}}`，**一次连接**。

    返回 `(字典, None)`，或 `(None, 降级原因)` —— 第二个值非 None 表示
    **查不到**，语义与 `existing_paper_ids` **完全一致**（含降级形状）。

    ## 为什么需要它（2026-10-04 真机跑出来的缺口）

    `GET /api/memory/notes` 原来只给 `paper_exists`。接上「我的摘录」
    全局视图后，一屏十几条摘录若只显示 `paper_id`，
    界面上就是一列 `10.64898/2026.07.13.738284v1` ——
    **对研究者等于没说这是哪篇**。他记得的是「那篇讲行为涌现的」，
    而要认出自己记的东西，需要的是**标题**。

    真库实测 834 篇里 **814 篇**（97.6%）带 `meta_json.title_zh`
    （DPR 的中文标题，界面上论文列表显示的就是它），
    另有 `papers.title` 英文原题 ⇒ 中文优先、英文兜底。

    ⚠ **不新增第二个库查询**：存在性与标题来自**同一次** `IN (...)`。
      拆成两个函数 = 两次开库 + 两次分批，而两者问的是同一张表的同一批 id。
    """
    ids = {str(p) for p in paper_ids if str(p or "").strip()}
    if not ids:
        return {}, None
    try:
        conn = _connect(db_path())
    except _Degraded as d:
        return None, d.reason
    try:
        tables = _tables(conn)
        if "papers" not in tables:
            raise _Degraded("库里没有 papers 表（可能是空文件或非本应用的库）")
        cols = _columns(conn, "papers")
        if "id" not in cols:
            raise _Degraded("papers 表缺少 id 列")
        want_meta = "meta_json" in cols
        sel = ["id", "title" if "title" in cols else "'' AS title"]
        sel.append("meta_json" if want_meta else "'' AS meta_json")
        out: Dict[str, Dict[str, str]] = {}
        items = sorted(ids)
        for i in range(0, len(items), 400):
            part = items[i:i + 400]
            q = ",".join("?" * len(part))
            for row in conn.execute(
                    "SELECT %s FROM papers WHERE id IN (%s)" % (", ".join(sel), q), part):
                pid = str(row[0])
                title = str(row[1] or "").strip()
                zh = ""
                if want_meta:
                    try:
                        zh = str((json.loads(row[2] or "{}") or {}).get("title_zh")
                                 or "").strip()
                    except Exception:       # noqa: BLE001 —— meta 坏了不影响标题
                        zh = ""
                out[pid] = {"title": title, "title_zh": zh}
        return out, None
    except _Degraded as d:
        return None, d.reason
    except Exception as e:
        return None, "查询论文标题时出现未预期错误：%s" % type(e).__name__
    finally:
        conn.close()


def _figures_of(meta: Dict[str, Any]) -> List[str]:
    """插图：优先 meta_json.figures_json（字符串或数组都吃），否则列 dpr_figures 目录。

    返回的是**本地绝对路径**：DPR 的图在仓库外的 `docs/assets/figures/arxiv/<id>/`，
    后端没有对应的静态挂载路由，所以这里给路径而不是 URL。
    """
    figs = meta.get("figures_json")
    if isinstance(figs, str) and figs.strip():
        try:
            figs = json.loads(figs)
        except (ValueError, TypeError):
            figs = [figs.strip()]
    if isinstance(figs, list) and figs:
        return [str(f) for f in figs if str(f).strip()]

    fig_dir = meta.get("dpr_figures")
    if isinstance(fig_dir, str) and fig_dir and os.path.isdir(fig_dir):
        try:
            names = sorted(os.listdir(fig_dir))
        except OSError:
            return []
        return [os.path.join(fig_dir, n) for n in names
                if n.startswith("fig-") and not n.startswith(".")]
    return []


# ── 插图出图（2026-10-03）──────────────────────────────────────
#
# 为什么加：`_figures_of` 的 docstring 写着「后端没有对应的静态挂载路由，
# 所以这里给路径而不是 URL」—— 于是详情页一直显示
# 「插图 N 张在后端给的本地目录里…本应用没有静态挂载它们，所以这里不画图」。
#
# 真库实测（2026-10-03）：**826/837 篇有图**，中位 6 张/篇、最多 106 张、
# 共 7570 张，扩展名 7568 webp + 2 png，中位 61 KB。
# 也就是说 99% 的论文**本来就有图**，而论文的架构图和结果图往往就是全文重点。
# 数据在、载荷（路径）对、**投递缺** —— 与本项目这一串缺陷同一族。
#
# 路径穿越防护的要点：出图目录**从这篇论文自己的 meta_json 取**，
# 用户只提供 `{paper_id}` 和 `{name}`，而 `{name}` 必须
#   ① 匹配 `fig-*` 且无任何目录分隔符
#   ② 扩展名在白名单内
#   ③ 解析后的 realpath 仍在该论文的图目录内（含 symlink 逃逸）
# 三条都过才出图。任何一条不过就 400/404，**不回显路径**。

# 扩展名白名单：实测真库 7570 张里 7568 是 .webp、2 是 .png；
# 这两个 + 常见格式够用，不放开 svg（可含脚本）。
FIGURE_EXTS = (".webp", ".png", ".jpg", ".jpeg", ".gif")
# 单张上限。实测最大一张 **36 MB**（2608.00133v1 那类超大图），
# 内联到界面里会直接卡住；超限的走 413 并在列表里标 `oversized`，
# 前端显示「过大未显示」+ 给出用系统看图的方式 —— 绝不静默跳过。
FIGURE_MAX_BYTES = 8 * 1024 * 1024
_FIGURE_NAME_OK = re.compile(r"^fig-[A-Za-z0-9][A-Za-z0-9._-]*$")


def _figure_paths_of_paper(conn, paper_id: str) -> List[str]:
    row = conn.execute("SELECT meta_json FROM papers WHERE id = ?",
                       (paper_id,)).fetchone()
    if not row:
        return []
    # 单篇脏数据不该抛：meta_json 坏掉就当这篇没登记图
    try:
        meta = json.loads(row[0]) if row[0] else {}
    except (ValueError, TypeError):
        meta = {}
    if not isinstance(meta, dict):
        return []
    return _figures_of(meta)


def _figure_dir_of(conn, paper_id: str) -> str:
    """这篇论文的插图目录 —— **只从它自己的 meta_json 取**。

    这是整套安全设计的地基：用户能提供的只有 paper_id，
    而 paper_id 决定目录，目录来自数据库而不是请求。
    """
    paths = _figure_paths_of_paper(conn, paper_id)
    if not paths:
        return ""
    return os.path.dirname(paths[0])


def _figure_resolve(conn, paper_id: str, name: str) -> Optional[str]:
    """把 `{name}` 解析成该论文目录下的真实文件；不合法返回 None。"""
    nm = str(name or "").strip()
    if not nm or not _FIGURE_NAME_OK.match(nm):
        return None
    if not nm.lower().endswith(FIGURE_EXTS):
        return None
    base = _figure_dir_of(conn, paper_id)
    if not base:
        return None
    try:
        real_base = os.path.realpath(base)
        real_path = os.path.realpath(os.path.normpath(os.path.join(real_base, nm)))
    except (OSError, ValueError):
        # ⚠ ValueError 必须一起接：名字里带 NUL 时 realpath 抛的是
        # `ValueError: embedded null byte`，**不是 OSError 子类**。
        # 漏了它 ⇒ 上面任何一道名字校验一旦被绕过，这个端点就返回 500
        # 而不是 400/404（2026-10-03 变异 F1b 抓到的）。
        return None
    # realpath 之后比，symlink 逃逸一并挡住
    if not real_path.startswith(real_base + os.sep) or os.path.dirname(real_path) != real_base:
        return None
    if not os.path.isfile(real_path):
        return None
    return real_path


def list_figures(paper_id: str) -> Any:
    """GET /api/papers/{paper_id}/figures —— 这篇论文有哪些图。

    每一项都带 `missing` / `oversized` 两个诚实标记：
    文件没了就标 missing，超过上限就标 oversized。
    界面上两者都要说出来 —— 静默少几张图，用户会以为这篇论文就只有这几张。
    """
    try:
        conn = _connect(db_path())
    except _Degraded as d:
        __import__("logging").getLogger(__name__).warning("论文库不可用：%s", type(d).__name__)
        return JSONResponse(status_code=503,
                            content={"status": "degraded", "error": "论文库暂不可用"})
    try:
        base = _figure_dir_of(conn, paper_id)
        if not base:
            return {"status": "ok", "paper_id": paper_id, "count": 0,
                    "figures": [], "note": "这篇论文没有登记插图目录"}
        out = []
        for p in _figure_paths_of_paper(conn, paper_id):
            nm = os.path.basename(p)
            # 两条都要：目录里混着别的文件（notes.txt 靠前缀挡），也可能混着
            # 非图片扩展名（fig-x.svg/.exe 靠白名单挡）。只查前缀的话 .svg 会被
            # 列出来、还发 url，点开才 404 —— 界面上就是个点不开的图条目。
            if not _FIGURE_NAME_OK.match(nm) or not nm.lower().endswith(FIGURE_EXTS):
                continue
            item = {"name": nm, "url": None, "bytes": None,
                    "missing": True, "oversized": False}
            p = _figure_resolve(conn, paper_id, nm)
            if p is not None and os.path.isfile(p):
                size = os.path.getsize(p)
                item["bytes"] = size
                item["missing"] = False
                item["oversized"] = size > FIGURE_MAX_BYTES
                if not item["oversized"]:
                    item["url"] = ("/api/papers/%s/figures/%s"
                                   % (urllib.parse.quote(paper_id, safe=""),
                                      urllib.parse.quote(nm, safe="")))
            out.append(item)
        return {"status": "ok", "paper_id": paper_id, "count": len(out),
                "served": sum(1 for x in out if x["url"]),
                "max_bytes": FIGURE_MAX_BYTES, "figures": out}
    finally:
        conn.close()


def get_figure(paper_id: str, name: str) -> Any:
    """GET /api/papers/{paper_id}/figures/{name} —— 出图（或如实说为什么不给）。"""
    try:
        conn = _connect(db_path())
    except _Degraded as d:
        __import__("logging").getLogger(__name__).warning("论文库不可用：%s", type(d).__name__)
        return JSONResponse(status_code=503,
                            content={"status": "degraded", "error": "论文库暂不可用"})
    try:
        # 名字不合法时**不回显**它：回显等于把探测接口变成目录浏览器
        if not _FIGURE_NAME_OK.match(str(name or "").strip()):
            return JSONResponse(status_code=400, content={
                "status": "error",
                "error": "文件名不合法（只接受 fig-* 与图片扩展名）"})
        path = _figure_resolve(conn, paper_id, name)
        if not path:
            return JSONResponse(status_code=404, content={
                "status": "error", "error": "这张图不在库里（或已被移走）"})
        size = os.path.getsize(path)
        if size > FIGURE_MAX_BYTES:
            return JSONResponse(status_code=413, content={
                "status": "error", "error": "这张图太大了（%d KB），界面不内联" % (size // 1024),
                "bytes": size, "max_bytes": FIGURE_MAX_BYTES,
                "path": path})
        return FileResponse(path, media_type=_figure_mime(path))
    finally:
        conn.close()


def _figure_mime(path: str) -> str:
    return {"webp": "image/webp", "png": "image/png", "jpg": "image/jpeg",
            "jpeg": "image/jpeg", "gif": "image/gif"}.get(
                os.path.splitext(path)[1].lower().lstrip("."), "application/octet-stream")


def _formula_reader_view(text: str, limit: int):
    from core.scientific_text import safe_math_window, formula_evidence, math_regions
    left,right,window = safe_math_window(text,0,min(len(text),limit),limit)
    displayed = text[left:right]
    status = formula_evidence(text,left,right,window)
    regions = math_regions(displayed)
    # 浏览器 slice 使用 UTF-16 单元；Python 字符坐标不能直接越过 emoji 等补充字符。
    selected = regions[:512]
    boundaries = {r.start for r in selected} | {r.end for r in selected}
    offsets = {0: 0}
    units = 0
    last_boundary = max(boundaries,default=0)
    for index,char in enumerate(displayed):
        units += 2 if ord(char) > 0xffff else 1
        if index + 1 in boundaries:
            offsets[index + 1] = units
        if index + 1 >= last_boundary:
            break
    status['display_ranges'] = [[offsets[r.start],offsets[r.end]] for r in selected]
    status['offset_unit'] = 'utf16'
    status['ranges_complete'] = len(regions) <= 512
    status['offset_basis'] = 'displayed_text'
    return displayed,status


def _fulltext_from_chunks(conn, paper_id: str, section: Optional[str] = None,
                          max_overlap: int = 1024, *, exact_section: bool = False) -> Optional[Dict[str, Any]]:
    """从 chunks 表按 seq 顺序重建全文。

    为什么不能直接拼接：切块时带 OVERLAP（indexer/chunker.py 里是 512 字），
    朴素 join 会让每两个相邻块之间重复一段。
    所以这里做一次**有界的重叠消解**：拿已拼好的尾部去和下一个 chunk 的
    头部找最长公共前后缀，命中就从那里接着写。

    max_overlap 是上界：只往回找这么多字符，不做无界比较。
    找不到重叠（可能是切块策略变了）就原样追加 —— 宁可重复也不丢内容，
    并把 overlap_trimmed 标成 False，让调用方知道这次没做消解。
    """
    try:
        rows = conn.execute(
            "SELECT seq, text, section FROM chunks WHERE paper_id=? ORDER BY seq ASC",
            (paper_id,)).fetchall()
    except sqlite3.Error:
        return None
    if not rows:
        return None

    parts: List[str] = []
    acc = ""
    trimmed = 0
    # ⚠ 循环变量**不能叫 section** —— 它会遮蔽函数参数 `section`，
    #   循环结束后 `section` 变成「最后一个块的 section」，
    #   于是下面 `want = (section or "")` 拿到的是块的值而不是调用方要的小节，
    #   过滤静默失效（实测：传 section='4 Results' 仍返回整篇 3284 字，
    #   而且 section_missing 还是 False，看起来像「这一节就是全文」）。
    #   这行是修 ?section= 时顺手加的，当场把自己坑了。
    for _seq, text, _sec in rows:
        t = (text or "").strip()
        if not t:
            continue
        if not acc:
            parts.append(t)
            acc = t
            continue
        cut = 0
        for k in range(min(max_overlap, len(acc), len(t)), 0, -1):
            if acc[-k:] == t[:k]:
                cut = k
                break
        if cut:
            trimmed += 1
        parts.append(t[cut:])
        acc = (acc + t[cut:])[-max_overlap:] if (acc + t[cut:]) else acc
    full = "\n\n".join(parts)

    # ?section= 必须在这条路径上**同样生效**。
    # 第一版在这里直接 return，section 参数被静默忽略 ——
    # 调用方点名要「Methods」一节，拿到的是整篇，而且连
    # section_missing 都没有，看起来像是「这一节就是全文」。
    want = (section or "").strip()
    full, section_missing, matched = _pick_section(full, want, rows, exact=exact_section)

    # ⚠ 清洗必须在这一步**之后**，而且只做一次：
    #   `_pick_section` 在 `rows` 命中时返回的是 **chunk 原文**（不是 `full`），
    #   先清洗等于白清洗；而合行之后再跑一遍会把**相邻两段**并成一段。
    #   真库实测：chunks 里的正文同样是硬换行，不洗的话「整篇」干净了
    #   「Abstract」还是碎的 —— 同一篇两种视图两个样。
    #   详见 `core/papertext.py` 模块 docstring。
    cleaned = papertext.clean(full)
    full = cleaned["body"]

    # ⚠ 2026-10-06：补 `title`。两条全文路径的字段集**必须一致**（见下面
    #   同一段注释），而 .txt 那条给 `title`、这条不给 ⇒ 前端任何
    #   「有 title 就显示标题栏」的写法都会在「用户自己导入的 PDF」上
    #   整块消失。判据 `test_两条路径字段集一致` 当场抓到（它先红在 `title`）。
    try:
        trow = conn.execute("SELECT title FROM papers WHERE id = ? LIMIT 1",
                            (paper_id,)).fetchone()
        doc_title = (trow[0] if trow is not None else "") or ""
    except sqlite3.Error:
        doc_title = ""

    displayed,formula_status = _formula_reader_view(full,MAX_FULLTEXT_CHARS)
    truncated = len(displayed) < len(full)
    return {
        "status": "ok",
        "paper_id": paper_id,
        "title": doc_title,
        "text": displayed,
        "chars": len(displayed),
        "formula_evidence": formula_status,
        "total_chars": len(full),
        # source_path 没有对应物（chunks 不来自某个 .txt），
        # 但 source="chunks" 要在 —— 调用方得知道这是重建的全文
        "source": "chunks",
        "source_path": None,
        "chunks": len(rows),
        "overlap_trimmed": trimmed > 0,
        "front_matter": cleaned["front_matter"],
        # 本次**实际**命中的小节名。精确匹配时它就是你要的那一个；
        # 退回包含匹配时可能多于一个（用户手输片段才会发生）——
        # 界面上要能说清「这次合并了哪几节」，否则正文里混着别的小节
        # 看起来就像「这一节本来就这么长」。
        "matched_sections": matched,
        # 这篇论文可按小节浏览的**全部**名字（不只是被选中的那个）。
        # 之前前端拿不到它 —— 没有任何端点返回小节列表，于是「按小节看」
        # 这件事在后端可做、前端无路可走（`papers.js` 也确实从不发 `?section=`）。
        "sections": _sections_of(conn, paper_id),
        "section": (want or None),
        "section_missing": section_missing,
        "truncated": truncated,
    }


def _sections_of(conn, paper_id: str) -> List[str]:
    """这篇论文有哪些小节，**按正文出现顺序**。

    数据来自 `chunks.section` —— 那是切块时记下的**权威**小节名。
    不从正文重新猜：重猜会与切块时的判定不一致，于是前端列出的名字
    在 `?section=` 那里查不到（`section_missing=true`），
    而用户看不出是名字对不上还是那一节真不存在。

    ⚠ 顺序必须用 `MIN(seq)` 而不是 `SELECT DISTINCT`：
      DISTINCT 的默认顺序是字典序，于是 `10 Conclusion` 会排在
      `2 Method` 前面 —— 前端列出来的小节顺序就是乱的。
      同一小节的多个块只出现一次（`GROUP BY section`）。

    空 section（`''` / NULL）不算小节，直接滤掉 ——
    它们对应的块要么是前言，要么是没识别出结构时的兜底块。

    ⚠ 2026-10-02：连**脏名字**一起滤掉。真实库实测 11115 个 distinct 小节名里
      有 1597 个（14.4%）根本不是标题，而是表格/图形残留与提示词：
      '...' 182 块 / '0,' 104 块 / '100%' 37 块 / '∑' 202 块，
      最长一条 4326 字符的 'System Prompt: BDI-II Transcript Scorer…'。
      0e23595 把小节变成了可点的导航项，于是这些会**直接暴露成按钮**。
      判据见 `core.sections.is_plausible_section_name`（含误杀实测）。
      这里只挡**展示**；存的值仍然原样留在 `chunks.section` 里
      （重新分块会按新判据写干净的，见 `indexer.chunker._guess_section`）。
    """
    if not paper_id:
        return []
    try:
        rows = conn.execute(
            "SELECT section, MIN(seq) AS first_seq FROM chunks "
            "WHERE paper_id = ? AND section IS NOT NULL AND section <> '' "
            "GROUP BY section ORDER BY first_seq ASC", (paper_id,)).fetchall()
    except sqlite3.Error:
        return []
    return [(r[0] or "").strip() for r in rows
            if is_plausible_section_name(r[0])]


def get_fulltext(paper_id: str, section: Optional[str] = None, *, exact_section: bool = False) -> Any:
    """GET /api/papers/{paper_id}/fulltext —— 全文（`?section=` 可只取某个小节）。

    全文可达 600KB，超过 `MAX_FULLTEXT_CHARS` 时截断并置 `truncated=true`，
    **不静默丢内容**（前端要能提示用户"已截断"）。
    """
    if not paper_id:
        return JSONResponse(status_code=404, content={
            "status": "error", "error": "这篇论文没有全文"})
    try:
        conn = _connect(db_path())
    except _Degraded as d:
        return JSONResponse(status_code=404, content={
            "status": "error", "error": d.reason})

    try:
        return read_fulltext(conn, paper_id, section, exact_section=exact_section)
    finally:
        conn.close()


def public_fulltext(full, paper_id: str) -> dict:
    """Expose the same reading text and source label without local file paths."""
    if not isinstance(full, dict) or full.get('status') != 'ok':
        return {'status': 'unavailable', 'paper_id': paper_id, 'text': '', 'sections': []}
    return {key: full[key] for key in ('status', 'paper_id', 'text', 'source', 'sections',
                                      'section', 'section_missing', 'truncated') if key in full}


def read_fulltext(conn, paper_id: str, section: Optional[str] = None, *, exact_section: bool = False) -> Any:
    """Read full text with the caller's chosen library connection."""
    try:
        tables = _tables(conn)
        if "papers" not in tables:
            return JSONResponse(status_code=404, content={
                "status": "error", "error": "论文不存在"})
        cols = _columns(conn, "papers")
        if "meta_json" not in cols:
            return JSONResponse(status_code=404, content={
                "status": "error", "error": "这篇论文没有全文"})
        cursor = conn.cursor()
        cursor.row_factory = sqlite3.Row
        row = cursor.execute("SELECT p.id, p.title, p.meta_json FROM papers p "
                             "WHERE p.id = ? LIMIT 1", (paper_id,)).fetchone()
        if row is None:
            return JSONResponse(status_code=404, content={
                "status": "error", "error": "论文不存在"})
        meta = _meta_of(row, cols)
        path = _dpr_txt(meta)
        # ⚠ 2026-10-02：残骸不再抢占优先级。
        #   原来只要 `isfile` 为真就直接读它，于是 208 字节的抓取失败残骸
        #   （正文其实是抓取器那句 "This page maybe not yet fully loaded"）
        #   会挡住下面那条完全可用的 chunks 重建路径，界面上显示成
        #   「全文（208 字符）」——**把「读不到」说成「这篇很短」**。
        #   现在残骸直接落到 chunks；chunks 也没有就如实说读不到。
        # ⚠ 2026-10-02：残骸不再抢占优先级。
        #   原来只要 `isfile` 为真就直接读它，于是 208 字节的抓取失败残骸
        #   （正文其实是抓取器那句 "This page maybe not yet fully loaded"）
        #   会挡住下面那条完全可用的 chunks 重建路径，界面上显示成
        #   「全文（208 字符）」——**把「读不到」说成「这篇很短」**。
        #   现在残骸与「压根没有 txt」走同一条路：落 chunks 重建。
        #
        # ⚠⚠ 2026-10-02 修正：第一版把这个条件写反了（写成
        #   `if path and isfile and not stub:` 却把 **chunks 兜底** 放在
        #   块里）—— 于是 txt 可用时反而去重建 chunks、txt 不可用时反而
        #   直接 `Path(path).read_text()` 崩在空路径上。
        #   判据：改完之后 `2607.29613v1` 必须**不再**返回 chars=208。
        if not (path and os.path.isfile(path) and not _txt_is_stub(path)):
            # ⚠ 2026-10-01 补：原来只有「meta_json 里有 .txt 文件路径」这一条路。
            #   而 G-016 的主流程是**用户自己导入 PDF**（paper_indexer），
            #   那条路根本不产生 .txt 文件 —— 全文被切块后存在 chunks 表里。
            #   实测：导入一篇真论文后 /search 能检索到、出处能显示，
            #   点「看全文」却 404「这篇论文没有全文」。
            #   全文其实就在库里（chunks.text），只是这个函数没去看。
            #
            #   先按 seq 顺序从 chunks 重建，并如实标出是重建的。
            rebuilt = _fulltext_from_chunks(conn, paper_id, section, exact_section=exact_section)
            if rebuilt is not None:
                return rebuilt
            # 两者都没有：说清**到底差什么**，不要笼统说「没有全文」
            if path and os.path.isfile(path) and _txt_is_stub(path):
                return JSONResponse(status_code=404, content={
                    "status": "error",
                    "error": "全文文件是抓取失败留下的空壳（只有 %d 字节，"
                             "正文没抓下来），数据库里也没有可重组的片段"
                             % os.path.getsize(path)})
            return JSONResponse(status_code=404, content={
                "status": "error", "error": "这篇论文没有全文"})

        try:
            text = Path(path).read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            return JSONResponse(status_code=404, content={
                "status": "error", "error": "全文文件读不出来：%s" % type(e).__name__})

        # ⚠ 这一段以前**只**调 `_section_slice`（markdown 标题），
        #   而小节列表 `_sections_of` 给的是 `chunks.section` —— 两个真相源。
        #   抽取出来的 .txt 里英文正文没有 `#`，所以真实论文点任何真小节都是
        #   section_missing=true / chars=0。共用 `_pick_section` 后两条路径同源。
        rows = None
        try:
            rows = conn.execute(
                "SELECT seq, text, section FROM chunks WHERE paper_id=? "
                "ORDER BY seq ASC", (paper_id,)).fetchall()
        except sqlite3.Error:
            rows = None
        text, section_missing, matched = _pick_section(
            text, (section or "").strip(), rows, exact=exact_section)

        # ⚠ 2026-10-06 清洗：这一条路原来是 `Path(path).read_text()` **逐字返回**，
        #   于是界面上「整篇」视图第一屏就是转换器那五行水印
        #   （`Title:` / `URL Source:` / `Published Time:` / `Number of Pages:` /
        #     `Markdown Content:`），正文被切成 `ex-` / `isting`。
        #   真文件实测：`Markdown Content:` 这个分界线**代码里早就认得**
        #   （`_txt_is_stub()` 用它数字符判残骸），只是从来没被用来切正文。
        #   合行 / 断词还原的规则与「为什么不能按行宽判续行」见
        #   `core/papertext.py` 模块 docstring（含三处踩坑实测）。
        # ⚠ 必须在 `_pick_section` 之后：它命中 chunks 时返回的是 chunk 原文。
        cleaned = papertext.clean(text)
        text = cleaned["body"]

        displayed,formula_status = _formula_reader_view(text,MAX_FULLTEXT_CHARS)
        truncated = len(displayed) < len(text)
        return {
            "status": "ok",
            "paper_id": paper_id,
            "title": row["title"] or "",
            "text": displayed,
            "chars": len(displayed),
            "formula_evidence": formula_status,
            "total_chars": len(text),
            "source_path": path,
            "front_matter": cleaned["front_matter"],
            "section": (section.strip() if section and section.strip() else None),
            "section_missing": section_missing,
            "matched_sections": matched,
            "truncated": truncated,
            # 两条全文路径（chunks 重建 / DPR .txt）的字段集**必须一致**。
            # 之前这条路径没有 `source` / `chunks` / `overlap_trimmed` / `sections`，
            # 于是前端只能写「有这些字段就显示、没就不显示」——
            # 换个数据源 UI 就整块消失，看起来像功能坏了。
            "source": "dpr_txt",
            "chunks": 0,
            "overlap_trimmed": False,
            "sections": _sections_of(conn, paper_id),
        }
    except Exception as e:
        return JSONResponse(status_code=404, content={
            "status": "error", "error": "读取全文失败：%s" % type(e).__name__})


def delete_paper(paper_id: str) -> Any:
    """DELETE /api/papers/{paper_id} —— 删除一篇论文及其全部派生数据。

    ⚠️ **不可逆**：没有回收站、没有二次确认、没有软删标记，删掉就是删掉。
    原论文元数据（DPR 卡片）与全文（.txt）都还在磁盘上，但 `papers` 里的
    索引记录没了，重新导入才会回来。

    ⚠️ **无鉴权**：本 App 零登录零会话，端口裸在 localhost。同一台机器上的任何
    进程 / 任何能访问该端口的页面（CSRF 形态的 DELETE 尤其容易）都能调这个
    接口删库里的论文。本模块不自行加鉴权（与 App 现有形态冲突，且超出本次
    交付范围），风险在此明示。

    级联删除的实际情况（`db/schema.sql` 的外键都写了 ON DELETE CASCADE）：
      - chunks / paper_authors / embeddings：靠外键级联，但**依赖连接上
        `PRAGMA foreign_keys = ON`**，所以本函数显式打开
      - chunks_fts：**虚表，外键完全不认它**，必须显式 DELETE
        （`db/dpr_source.ingest_dpr` 的重入库也是这么做的）
    实测级联真的生效见 tests/app/backend/test_library_api.py。
    """
    if not paper_id:
        return JSONResponse(status_code=404, content={
            "status": "error", "error": "论文不存在"})
    path = db_path()
    if not path.is_file():
        return JSONResponse(status_code=200, content=_degraded_envelope(
            "论文库文件不存在（尚未导入或路径不对）", deleted=False, id=paper_id))

    conn = None
    try:
        conn = sqlite3.connect(str(path), timeout=60.0)
        conn.execute("PRAGMA busy_timeout = 60000")
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        tables = _tables(conn)
        if "papers" not in tables:
            raise _Degraded("库里没有 papers 表（可能是空文件或非本应用的库）")
        cols = _columns(conn, "papers")
        if "id" not in cols:
            raise _Degraded("papers 表缺少 id 列")

        # 先开启排他写事务再校验存在性，彻底消除并发删除的 TOCTOU 窗口。
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("SELECT 1 FROM papers p WHERE p.id = ? LIMIT 1",
                        (paper_id,)).fetchone() is None:
            conn.rollback()
            return JSONResponse(status_code=404, content={
                "status": "error", "error": "论文不存在", "id": paper_id})

        # 1) FTS 虚表：外键不认，必须先显式删
        #
        # ⚠⚠ 2026-10-03 补 `papers_fts`：它 2026-10-02 才加进来，
        #   而这份清单当年是照着 `chunks_fts` 写的，加新腿时**没人回来补**。
        #   实测（真库副本 + 真实函数）删一篇论文之后：
        #
        #     删前 {"body": {"state":"ok","rows":51958}, "meta": {"state":"ok","rows":837}}
        #     删后 {"body": {"state":"ok","rows":51874}, "meta": {"state":"stale","rows":837}}
        #     孤儿行 papers_fts=1  chunks_fts=0
        #
        #   ⇒ `papers_fts` 留下 1 行孤儿 ⇒ 行数与 `papers` 对不上 ⇒
        #     `_index_legs` 判 `stale` ⇒ **界面上「标题/摘要索引」从此一直报警**。
        #   而真相是「索引好好地建着，只是多了一行不该在的」。
        #
        #   ⚠ 更阴的是：用户照着界面给的 `scripts.rebuild_meta_fts` 做一遍，
        #     孤儿被洗掉、警告消失 —— **问题被掩盖而不是被报告**。
        #     那条命令本来是为了修「索引没建」，这里被拿来盖「索引多了一行」。
        if "chunks_fts" in tables:
            # ⚠⚠ 2026-10-20：**先删索引、再删内容**（下面才删 chunks）。
            # external content 形状下 FTS 的正文存在 `chunks` 里 ⇒
            # 先删 chunks 再删索引 ⇒ 引擎回内容表取正文时找不到行
            # ⇒ 实测直接 `database disk image is malformed`（检索整体崩掉）。
            fts_delete_paper(conn, paper_id)
        if "papers_fts" in tables:
            conn.execute("DELETE FROM papers_fts WHERE paper_id = ?", (paper_id,))
        # 2) 下面这些本来靠外键级联；显式再删一遍，兼容外键被关掉的连接
        #    （PRAGMA foreign_keys 是 per-connection 的，别人的连接关着）
        if "embeddings" in tables and "chunks" in tables:
            conn.execute(
                "DELETE FROM embeddings WHERE chunk_id IN "
                "(SELECT id FROM chunks WHERE paper_id = ?)",
                (paper_id,),
            )
        if "chunks" in tables:
            conn.execute("DELETE FROM chunks WHERE paper_id = ?", (paper_id,))
        if "paper_authors" in tables:
            conn.execute("DELETE FROM paper_authors WHERE paper_id = ?", (paper_id,))
        cur = conn.execute("DELETE FROM papers WHERE id = ?", (paper_id,))
        if cur.rowcount <= 0:
            conn.rollback()
            return JSONResponse(status_code=404, content={
                "status": "error", "error": "论文不存在", "id": paper_id})
        conn.commit()
        with _debt_cache["lock"]:
            _debt_cache["payloads"].pop(str(path), None)
        _invalidate_stats_cache(path)
        return {"status": "ok", "deleted": True, "id": paper_id,
                "rows": cur.rowcount}
    except _Degraded as d:
        if conn is not None and conn.in_transaction:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
        return _degraded_envelope(d.reason, d.kind, d.remedy, deleted=False, id=paper_id)
    except sqlite3.DatabaseError as e:
        if conn is not None and conn.in_transaction:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
        return _degraded_envelope("删除失败（%s）" % type(e).__name__,
                                  deleted=False, id=paper_id)
    except Exception as e:
        if conn is not None and conn.in_transaction:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
        return _degraded_envelope("删除时出现未预期错误：%s" % type(e).__name__,
                                  deleted=False, id=paper_id)
    finally:
        if conn is not None:
            try:
                conn.close()
            except (sqlite3.Error, OSError):
                pass


# ── 路由挂载 ──


def register_library_routes(app, db_path_override: Optional[str] = None) -> None:
    """注册论文库端点。

        GET    /api/papers                            列表 / 检索 + facets
        GET    /api/papers/stats                      统计
        GET    /api/papers/{paper_id:path}            详情
        GET    /api/papers/{paper_id:path}/fulltext   全文
        DELETE /api/papers/{paper_id:path}            删除

    **注册顺序不可调换**：FastAPI 按注册顺序匹配，而 `{paper_id:path}` 是贪婪
    匹配。`/api/papers/stats` 晚注册就会被 `paper_id="stats"` 吃掉；
    `/api/papers/{id}/fulltext` 晚于详情注册也会被整条吞进 paper_id
    （id 自带斜杠时更明显）。所以顺序固定为 stats → fulltext → detail。

    `db_path_override` 只给测试/多实例用：传了就写进 `PAPERS_DB` 环境变量，
    让所有端点统一走 `db_path()` 这一条解析路径（避免测试和生产两套代码）。
    """
    from fastapi import Depends
    from app.backend.security import require_local_origin

    if db_path_override:
        os.environ["PAPERS_DB"] = str(db_path_override)

    app.get("/api/papers/stats")(stats)
    # ⚠⚠ 必须排在 `/api/papers/{paper_id:path}` **前面**（与 stats 同理：
    #   `:path` 是贪婪匹配，声明在后面就会被 `paper_id="debts"` 吃掉）。
    #   判据：`tests/app/backend/test_papers_debts.py::test_路由不被paper_id吃掉`。
    app.get("/api/papers/debts")(debts)

    # ⚠⚠ 必须排在 `/api/papers/{paper_id:path}` **前面**。
    #   FastAPI 按声明顺序匹配，`{paper_id:path}` 能吞掉任何以 /api/papers/
    #   开头的路径 —— 声明在后面的话这个端点永远匹配不到，
    #   请求会落到 detail 路由上返回「论文不存在」（本项目已经吃过一次
    #   「端点写好了界面到不了」的亏，判据里钉住了这个顺序）。
    @app.get("/api/papers/export.bib")
    def _export_bib(q: Optional[str] = None, year: Optional[str] = None,
                    category: Optional[str] = None, source: Optional[str] = None,
                    venue: Optional[str] = None, ptype: Optional[str] = None,
                    task: Optional[str] = None, method: Optional[str] = None,
                    body_grade: Optional[str] = None,
                    added: Optional[str] = None,
                    cap: Optional[int] = None, download: int = 0):
        return export_papers_bibtex(
            q=q, year=year, category=category, source=source, venue=venue,
            ptype=ptype, task=task, method=method,
            body_grade=body_grade, added=added,
            cap=cap, download=download)

    # ⚠ 插图路由**必须**声明在贪心的 `@app.get("/api/papers/{paper_id:path}")`
    #   之前，理由和下面 fulltext 那条一模一样：`:path` 会把
    #   `/api/papers/2607.00083v1/figures` 整条吞成 paper_id，
    #   请求落到 detail 上返回「论文不存在」——
    #   而界面会显示「这篇论文没有插图」。载荷对、投递位置让它说了假话。
    @app.get("/api/papers/{paper_id:path}/figures")
    def _figures(paper_id: str):
        return list_figures(paper_id)

    @app.get("/api/papers/{paper_id:path}/figures/{name}")
    def _figure(paper_id: str, name: str):
        return get_figure(paper_id, name)

    @app.get("/api/papers/{paper_id:path}/fulltext")
    def _fulltext(paper_id: str, section: Optional[str] = None):
        return get_fulltext(paper_id, section)

    @app.get("/api/papers/{paper_id:path}")
    def _detail(paper_id: str):
        return get_paper(paper_id)

    @app.delete("/api/papers/{paper_id:path}", dependencies=[Depends(require_local_origin)])
    def _delete(paper_id: str):
        return delete_paper(paper_id)

    @app.get("/api/papers")
    def _list(q: Optional[str] = None, year: Optional[str] = None,
              category: Optional[str] = None, source: Optional[str] = None,
              sort: str = "date", limit: Optional[str] = None,
              offset: Optional[str] = None, venue: Optional[str] = None,
              ptype: Optional[str] = None, task: Optional[str] = None,
              method: Optional[str] = None,
              body_grade: Optional[str] = None,
              added: Optional[str] = None,
              scope: Literal["fulltext", "metadata", "combined"] = "fulltext"):
        return list_papers(q=q, year=year, category=category, source=source,
                           sort=sort, limit=limit, offset=offset,
                           venue=venue, ptype=ptype, task=task, method=method,
                           body_grade=body_grade, added=added, scope=scope)
