"""arXiv API → 本助手论文库的适配层。

与 `dpr_source` 是同一层（源 → papers/chunks/chunks_fts），但源不同：
`dpr_source` 吃本地 DPR 语料，本模块吃 `skills/arxiv_search` 的检索结果，
用于**每天拉新论文**这条链路。

2026-10-01 实测确立的三条硬约束

1. **arXiv 会把同一篇论文的不同版本当成不同的 id。**
   库里存的是 `2305.16291v1`，而 API 现在返回同一篇的 `2305.16291v2`
   （实测反查，标题 "Voyager: An Open-Ended Embodied Agent..."）。
   两者当主键就是**两篇不同的论文** —— 每天拉一次，重复行稳定增长。
   所以查重必须按**去版本号的基 id**（`2305.16291`）做，
   命中已有基 id 就更新那一行，而不是插第二行。

   更新时**保留原有的 id**：`chunks` / `chunks_fts` / `paper_authors` 都按
   `paper_id` 外键关联，改主键等于让这些引用全部悬空。版本差异记进
   meta_json 的 `arxiv_version_seen`，需要时能查到「库里的正文是 v1、
   arXiv 上已出 v2」。

2. **写入顺序受 schema 外键约束**：papers → chunks → chunks_fts，
   且 `chunks_fts.text` 要过 `cjk_segment`（查询侧同样按字切分，
   两侧不一致中文短语匹配就失效）。这里照抄 `dpr_source.ingest_dpr`
   的既有约定，包括「先删后插」保证重跑幂等。

3. **摘要不是全文。** arXiv API 只给 abstract（1 段），而 DPR 语料的
   chunk 是「中文字段 + 英文摘要 + 全文」。所以同一个库里两批论文的
   chunk 粒度天然不同 —— 这是事实，不是 bug，`meta_json["chunk_basis"]`
   如实记下每个 chunk 是基于什么切的，将来检索侧要按来源区别对待。
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from db.dpr_source import local_papers_root
from db.indexer.paper_schema import upsert_paper_meta_fts
from db.fts_shape import fts_insert_chunk, fts_delete_paper  # noqa: E402
import logging
logger = logging.getLogger(__name__)

# 2305.16291v2 → 2305.16291
_VERSIONED_RE = re.compile(r"^(\d{4}\.\d{4,5})v(\d+)$")

#: 记录在 meta_json 里，说明这个 chunk 的文本来源。
#: 目前两种：api（只有标题+摘要）、fulltext（含下载的 PDF 全文）。
CHUNK_BASIS_API = "api"
CHUNK_BASIS_FULLTEXT = "fulltext"


#: 库里有两种 arXiv id 写法（2026-10-07 实测，见 `known_arxiv_ids`）：
#: `2305.16291v1` 与 `arxiv:2601.00388`。前缀必须先摘掉，
#: 否则后面所有「按 arXiv 形态」的判断都会落到地上。
_ARXIV_PREFIX_RE = re.compile(r"^arxiv\s*:\s*", re.IGNORECASE)


def base_arxiv_id(arxiv_id: Any) -> str:
    r"""去前缀去版本号：``arxiv:2305.16291v2`` → ``2305.16291``。

    查重、判「是不是新论文」一律用这个，**不要**用带版本号的原 id。
    非 arXiv 形态（DOI、手工 id）原样返回 —— 去掉不存在的后缀没有意义。

    ⚠⚠ 2026-10-07 补：**必须摘掉 `arxiv:` 前缀**。
    真库里 2929 篇 arXiv 分成两种写法（`2305.16291v1` 784 篇 /
    `arxiv:2601.00388` 2145 篇），而 `_VERSIONED_RE` 是
    `^(\d{4}\.\d{4,5})v(\d+)$` —— 前缀在、带版本号的也匹配不上。

    不摘前缀会连累**两个**地方，各错得不一样：

    1. `pdf_url_of` 拼出 `https://arxiv.org/pdf/arxiv:2601.00388`
       ⇒ **URL 畸形，全部 404**。这正是「正文覆盖率 4.4%」里
       那 2145 篇一个都下不到的原因（实测 `base_arxiv_id` 原样返回）。
    2. 与 `known_arxiv_ids` 建的 key **对不上**：那张表按宽松形态收，
       key 是不带前缀的基 id，而查表用 `base_arxiv_id(新检索到的 id)`。
       两侧口径不一致 ⇒ 认不出自己已经有的行 ⇒ **插重复行**。

    ⇒ 摘前缀放在**最前面**：`_VERSIONED_RE` 本身一个字都不动，
       爆炸半径只有本函数与 `version_of`。
    """
    s = _ARXIV_PREFIX_RE.sub("", str(arxiv_id or "").strip()).strip()
    m = _VERSIONED_RE.match(s)
    return m.group(1) if m else s


def version_of(arxiv_id: Any) -> Optional[int]:
    """``arxiv:2305.16291v2`` → ``2``；没有版本号 → ``None``。

    ⚠ 与 `base_arxiv_id` 同口径摘前缀 —— 否则
    `pdf_url_of('arxiv:2305.16291v2')` 会拿到 `v=None`
    而少拼一个版本号（多一次 302 重定向，正是限流的压力来源）。
    """
    s = _ARXIV_PREFIX_RE.sub("", str(arxiv_id or "").strip()).strip()
    m = _VERSIONED_RE.match(s)
    return int(m.group(2)) if m else None


#: 「arXiv 形态」的**宽松**判据 —— 只用于「这条库内 id 是不是 arXiv 论文」。
#:
#: ⚠ 为什么不能直接用 `_VERSIONED_RE`：它是 `^(\d{4}\.\d{4,5})v(\d+)$`，
#: **版本号是必需的**。于是实测（2026-10-07）`known_arxiv_ids` 只收录
#: **784 / 2929 = 27%** 的 arXiv 论文，漏掉两种形态：
#:
#: | 形态 | 库里条数 | `_VERSIONED_RE` |
#: |---|---|---|
#: | `2305.16291v1`（带版本） | 784 | 收 |
#: | `arxiv:2601.00388`（前缀、无版本） | **2145** | **漏** |
#:
#: 而这两组的划分**恰好等于**「有无正文」那一刀。
#:
#: 漏掉的直接后果：夜间拉取再拉到同一篇时 `known.get(base)` 拿不到
#: ⇒ **插入重复行**。这与 2026-10-01 那次事故同族（那次是 `v1` vs `v2`），
#: 而用户正要装的 launchd 定时任务正是重复行的放大器。
#:
#: ⚠ 刻意**不改** `_VERSIONED_RE` 本身 —— 它同时被 `base_arxiv_id` /
#:    `version_of` 用，把「版本号可选」塞进去会连带改掉那两处的语义
#:    （加白名单会改变下游行为）。这里另起一条，爆炸半径只有本函数。
#:
#: 非 arXiv 形态仍然排除：DOI `10.1101/...` 是 2 位数起头，匹配不上。
_ARXIV_FORM_RE = re.compile(r"^(?:arxiv:)?(\d{4}\.\d{4,5})(?:v(\d+))?$")


def known_arxiv_ids(conn) -> Dict[str, str]:
    """库内已有的 {基 id: 实际主键}。

    收「宽松 arXiv 形态」（见 `_ARXIV_FORM_RE`）：带前缀的、带版本号的、
    两者都没有的都算。DPR 语料里混着 bioRxiv（`10.1101/...`）和手工条目，
    那些不该被 arXiv 拉取链路认领。

    ⚠ 两种形态**同时**存在于库里时，后扫到的覆盖先扫到的。
    实测两组基 id 交集为 0（2026-10-07），所以现在没有歧义；
    一旦将来两种写法指向同一篇，这里会静默取其一 —— 那需要一条
    「库内同基 id 多形态」的判据来兜，本轮没做（如实标注）。
    """
    out: Dict[str, str] = {}
    for (pid,) in conn.execute("SELECT id FROM papers"):
        s = str(pid or "").strip()
        # 判「是不是 arXiv 形态」用宽松正则（要认无版本号的那种），
        # 算 key 一律走 `base_arxiv_id` —— 它是查表那一侧用的同一个函数。
        # ⚠ 两侧各写各的正则就会出现「建了 key 却查不到」的对不上；
        #   判据 test_arxiv_dedup_id_forms.py::test_K5_dedup_key_and_lookup_agree 钉住这一点。
        if _ARXIV_FORM_RE.match(s):
            out[base_arxiv_id(s)] = pid
    return out


def chunk_basis_text(paper: Dict[str, Any], fulltext: Optional[str] = None) -> Tuple[str, str]:
    """给一篇论文决定「切什么文本」，返回 ``(文本, chunk_basis)``。

    有全文就切全文，没有就退回标题 + 摘要 —— 退回不是降级到「什么都没有」，
    摘要本身就是可检索的实质内容，丢掉它等于让今天拉的新论文**一条都搜不到**。
    """
    title = str(paper.get("title") or "").strip()
    abstract = str(paper.get("abstract") or "").strip()
    body = (fulltext or "").strip()
    if body:
        # 标题重复出现在全文首行，去掉一次，免得每篇都白占一个 token 的权重
        if title and body.startswith(title):
            body = body[len(title):].lstrip()
        head = title
        if abstract and abstract not in body:
            head = "%s\n\n%s" % (title, abstract)
        return (head + "\n\n" + body).strip(), CHUNK_BASIS_FULLTEXT
    return (("\n\n".join(x for x in (title, abstract) if x))).strip(), CHUNK_BASIS_API


def _year_of(published: Any) -> Optional[int]:
    s = str(published or "")[:4]
    return int(s) if s.isdigit() and len(s) == 4 else None


def _load_meta(paper: Dict[str, Any]) -> Dict[str, Any]:
    try:
        raw = json.loads(paper.get("meta_json") or "{}")
        return raw if isinstance(raw, dict) else {}
    except (TypeError, ValueError):
        return {}


def _meta_json_for(paper: Dict[str, Any], pid: str, basis: str,
                   existing_meta: Optional[str] = None) -> str:
    """arXiv 元数据 → meta_json。

    **合并**而不是重写：更新已有论文时，`existing_meta` 是库里那一行的
    meta_json，必须先读出来垫底。2026-10-01 实测踩过——第一版只读
    `paper["meta_json"]`（**传入**的那份，新论文根本没有），于是每次
    拉到新版本就把人工补的字段整片冲掉。而 meta_json 里恰恰放着
    「人看过之后补的东西」，冲掉它等于把人工的劳动擦干净。

    传入的 paper 自身也可能带 meta_json（手工构造的调用方），也一并垫底，
    优先级：库里的 > 传入的。
    """
    meta: Dict[str, Any] = {}
    for raw in (existing_meta, paper.get("meta_json")):
        try:
            d = json.loads(raw or "{}")
        except (TypeError, ValueError):
            continue
        if isinstance(d, dict):
            meta.update(d)
    meta.update({
        "arxiv_id": paper.get("arxiv_id"),
        "arxiv_url": paper.get("arxiv_url"),
        "pdf_url": paper.get("pdf_url"),
        "authors": list(paper.get("authors") or []),
        "published": paper.get("published"),
        "pulled_via": "arxiv_api",
        "chunk_basis": basis,
        "arxiv_version_seen": version_of(paper.get("arxiv_id")),
    })
    # ⚠⚠ `categories` **故意不在**上面那个 update 里——它是唯一语义会打架的键：
    # `scripts/papers/tag_papers.py:657` 遇到 arXiv 抓进来的 list 会包成
    # `{"arxiv": [...], "task": [...], "method": [...]}`（受控词表 + 原生学科码**并存**），
    # 而这里原写法无条件用 `list(...)` 盖上去 ⇒ 受控词表整片被抹。
    # docstring 本身就写着「合并而不是重写」「冲掉它等于把人工的劳动擦干净」。
    #
    # 实证（真库 2026-10-15）：727 篇 list 形态里 35 篇同时带 `tagger_version`
    # ⇒ tagger 跑过、被抓取抹回；且**全库 `categories.arxiv` = 0 篇**，
    # 说明那 35 篇连 tagger 特意保留下来的 arXiv 学科码一起没了。
    # ⇒ 修法：只在**空**时填，已有值原样保留。
    if not meta.get("categories"):
        meta["categories"] = list(paper.get("categories") or [])
    return json.dumps(meta, ensure_ascii=False)


def _replace_chunks(conn, pid: str, text: str, embed: bool, *,
                    body_grade: Optional[str] = None) -> int:
    """先删后插，保证同一篇重跑两次结果一致。返回写入的 chunk 数。

    ## ⚠⚠ 丢向量必须**落进 papers.meta_json**，不只是打一行日志（2026-10-09 补）

    `DELETE FROM chunks` 带着 `embeddings.chunk_id REFERENCES chunks(id)
    ON DELETE CASCADE` ⇒ 下面那两行一执行，这篇**原有**的向量就被连带删了。
    而 `embed=False`（`scripts/papers/arxiv_pull.py --no-embed`）或 `_embed` 抛错时，
    新块一条向量都没有 ⇒ 这篇**永久**退出语义检索（只能跑 `backfill_embeddings.py` 补）。

    ⚠ 原来这里只 `print` 一行降级说明。**日志会滚走、库不会**：
      夜间 launchd 任务每跑一次就多一批「本来有向量、现在没了」的论文，
      而事后**没有任何地方**说得清哪几篇掉了。

    ⚠ 与 `indexer/pipeline.py::index_pdf` 是同一条路的两个入口，
      那边早就写了 `vector_lost_at`；**唯独 arXiv 这条漏了** ——
      症状与「判据只测了类、没测那条路由」是同一族：
      **测过的那条路有留痕，不代表所有路都留痕。**

    ⇒ 这里补齐，并遵守两条：
      ① 真丢了才写（`lost > 0`），本来就没向量的论文不冒充「丢过」；
      ② **补回来时必须清掉标记** —— 否则补过之后那个标记会永远挂着，
         而「挂着一条早已不成立的告警」比「没有告警」更坏。
    """
    from indexer.chunker import chunk_by_section

    # ⚠ 必须在 DELETE **之前**数 —— 之后就查不到了（块没了）。
    try:
        lost = conn.execute(
            "SELECT count(*) FROM embeddings WHERE chunk_id IN "
            "(SELECT id FROM chunks WHERE paper_id=?)", (pid,)).fetchone()[0]
    except sqlite3.Error:
        lost = 0

    # ⚠⚠ 2026-10-20：**先删索引、再删内容**。
    # external content 形状下 FTS 的正文存在 `chunks` 里 ⇒
    # 先删 chunks 再删索引 ⇒ 引擎回内容表取正文时找不到行
    # ⇒ 实测直接 `database disk image is malformed`（检索整体崩掉）。
    fts_delete_paper(conn, pid)
    conn.execute("DELETE FROM chunks WHERE paper_id=?", (pid,))

    # ⚠ 2026-10-02 从 chunk_text 换成 chunk_by_section。
    #   理由是实测，不是偏好：拿本机真实落地的全文（12 个最大的，共 5.1 MB）跑一遍
    #
    #       chunk_text       →  684 块，section 非空   2 块（0%）
    #       chunk_by_section → 4749 块，section 非空 4749 块（100%），6.9 倍
    #
    #   根因是 chunk_text 按 `\n\s*\n` 切段落、上限 8192 字符，一块横跨 2~3 个小节，
    # `section` 只能靠 `_guess_section()` 猜 —— 于是**恒空**，而 `?section=` 过滤、
    # 前端小节下拉框、「这篇论文的某节讲了什么」全都失效。
    #   另外两条生产链路早就这么改了：`indexer/pipeline.py:173`（用户导入 PDF）
    #   和 `db/indexer/incremental.py:174`（增量索引），唯独这条 arXiv 新链路漏了。
    pieces = chunk_by_section(text)
    # ⚠⚠⚠ 2026-10-12：**参考文献段不向量化**。
    #
    # 病：这条路径原来对 `pieces` **逐块**调 `_embed` 并逐块 INSERT，
    #     参考文献段（装的是「1. 作者, 题名, 刊名, 年份」这类引用串）
    #     也一起被向量化 ⇒ 换来的只是「这里引用了 [12]」这种召回噪声。
    # ⚠ 而 `scripts/papers/backfill_embeddings.py::NON_SEMANTIC_SECTIONS`
    #   （`360dbaa0` 加的）**只管回填脚本**，管不到这里。
    # 实测库里这类噪声向量从 6,252 条一路涨到 **64,767 条**（占全部向量 12.2%），
    # 涨的来源就是每次 arXiv pull / 正文回填。
    # ⚠ 按来源拆开（2026-10-12 全扫 569,239 块）：
    #     official_proceedings 97,228 个 references 块 → 59,404 条带向量
    #     arxiv                7,458 个 →  5,298 条
    #     manual / biorxiv         65 个 →     65 条
    #   ⇒ **本函数一处修好就覆盖了 100%**：`scripts/papers/backfill_proceedings.py`
    #   与 `backfill_fulltext.py`、`backfill_abstract_chunks.py` 调的
    #   都是它（`ingest_arxiv` 也走它）。
    #
    # 判据用 `core.sections.is_reference_section`（**权威口径**）：
    #   实测它在真库认出 17 种段名形态，而 `NON_SEMANTIC_SECTIONS` 的
    #   等值表只认 4 种 —— 是**严格子集**，漏掉 'References 635'、'8 References'、
    #   '7. References'、'8. REFERENCES' 等带编号/带点的写法。
    #
    # ⚠⚠ 硬要求：**空段名不在此判内**。实测库里 10189 篇「只有 1 块」的论文，
    #   那一块 section 为空、内容是 800+ 字的**真摘要** ——
    #   那是它们唯一的可检索内容，把它一并排除会让这些论文直接归零。
    #   `is_reference_section(None/'')` 返回 False，正是这个要求。
    from core.sections import is_reference_section
    _embed_mask = [not is_reference_section(p[1]) for p in pieces]

    vecs = None
    if embed and any(_embed_mask):
        try:
            from indexer.pipeline import _embed
            vecs = _embed([p[2] for p, m in zip(pieces, _embed_mask) if m])
        except Exception as e:   # ollama 没起 → 纯 FTS，与 ingest_dpr 同策略
            # ⚠⚠ 2026-10-07：这里原来**一行都不打**。降级本身是对的
            # （FTS 检索不需要向量），但完全静默意味着「这批块没有向量」
            # 在产物上、界面上、日志里都看不出来 —— 夜间 launchd 任务
            # 每跑一次就多一批无向量的块，而没有任何地方会说这件事。
            #
            # 与 `indexer/pipeline.py` 的同名降级**必须说一样的话**：
            # 那条已经会打印 `⚠️ embedding 不可用（原因）`。
            # 两处一起改才有效 —— 只改一处的话，夜间走的正是这条安静的。
            vecs = None
            print("  ⚠️ embedding 不可用（%s: %s），降级为纯全文索引"
                  % (type(e).__name__, str(e)[:80]))

    n = 0
    _v = 0                                  # ⚠ 只数**真被向量化**的块
    for i, (seq, section, ctext) in enumerate(pieces):
        cur = conn.execute(
            "INSERT INTO chunks (paper_id, seq, text, section, tokens) "
            "VALUES (?,?,?,?,?)", (pid, seq, ctext, section, len(ctext) // 4))
        cid = cur.lastrowid
        # ⚠⚠ 必须**同时**按 mask 判：`vecs` 是**压缩后**的列表
        #   （只含要向量化的那些块），`vecs[i]` 会错位 ——
        #   一篇论文里只要有一块 References，后面每一块都会拿到
        #   **别篇/别段**的向量。
        if vecs is not None and _embed_mask[i]:
            from indexer.pipeline import EMBED_MODEL, _vec_blob
            conn.execute(
                "INSERT INTO embeddings (chunk_id, dim, vector, model) "
                "VALUES (?,?,?,?)",
                (cid, len(vecs[_v]), _vec_blob(vecs[_v]), EMBED_MODEL))
            _v += 1
        # ⚖⚠ 2026-10-20：写入走 `db.fts_shape.fts_insert_chunk` ——
        #   它按 `chunks_fts` 的**形状**选语句（普通 / external content），
        #   并**显式给 rowid = chunk_id**（FTS 自分配的 rowid 与 chunk_id
        #   不相等 ⇒ `WHERE rowid IN (...)` 会取回**别的块**
        #   ⇒ 「精确命中」标签挂错；对齐后省 0.37 s/次）。
        #   ⚠ 中文按字分段后才能被 FTS 命中 —— 分段在助手内部做（口径只有一处）。
        fts_insert_chunk(conn, cid, ctext, pid)
        n += 1

    if n and body_grade is not None and conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='paper_index_content'"
    ).fetchone():
        conn.execute(
            "INSERT INTO paper_index_content(paper_id, grade) VALUES (?, ?)",
            (pid, body_grade),
        )

    # ⚠ 调用点也兜一层：`_mark_vector_loss` 内部自己 catch 了，
    #   但「记痕迹失败不许连累入库」这条性质不该**依赖**内部那层 try ——
    #   哪天有人把内部简化掉，这条性质就静默失效了。
    #   ⇒ 性质钉在**边界**上，不钉在实现里。
    #
    # ⚠⚠ 2026-10-11 补：`lost` 只数「这次 DELETE 掉了几个向量」，
    #   而**不是**「这篇现在缺几个向量」。实测（2026-10-11 重跑）：

    #       acl:chen-etal-2026-dual        标记_n=1  实际缺向量=129
    #       acl:chen-etal-2026-empowering  标记_n=1  实际缺向量= 63
    #       acl:fan-etal-2026-learning     标记_n=1  实际缺向量= 74
    #       （869 篇全是 vector_lost_n=1，而实际缺口 38587 块）
    #
    #   成因：这些论文**上一轮就没有向量**（回滚把旧的删光了）⇒
    #   本轮开头数到的 `lost` 很小 ⇒ 但 `embed=False`/`_embed` 失败时
    #   **新写的 N 个块一条向量都没有** ⇒ 「这篇整篇退出语义检索」
    #   这件事**没被记下来**。
    #
    #   ⇒ 降级路径要按**实际写入的块数**留痕，不能只报 `lost`。
    _lost_total = max(lost, n if vecs is None else 0)
    try:
        _mark_vector_loss(conn, pid, lost=_lost_total,
                          rebuilt=(vecs is not None))
    except Exception as _exc:
        logger.debug("Ignored error in %s: %s", __name__, _exc)
    return n


def _mark_vector_loss(conn, pid: str, *, lost: int, rebuilt: bool) -> None:
    """在 `papers.meta_json` 上如实记下「这篇的向量被重切块弄丢了」。

    ⚠ 这是**读-改-写**，不是覆盖：`meta_json` 里还有 `chunk_basis`、
    `indexed_at` 等一堆字段，直接赋值会把它们全抹掉。

    ## ⚠⚠ `rebuilt` 的判定**不能**挂在 `lost > 0` 上

    第一版写成 `if not lost: return` 打头，结果**清标记的那一支永远走不到**：
    上一轮已经把向量删光了 ⇒ 这一轮开头数到的 `lost` 就是 **0**
    ⇒ 提前返回 ⇒ 「向量已补回来」这件事永远不落进 meta
    ⇒ 标记**永久**挂着。

    ⚠ 而「挂着一条早已不成立的告警」比「没有告警」更坏：
      体检会一直报「有论文掉过向量」，用户去查发现早就补好了
      ⇒ 于是**下一次**真的掉了，他也不信这条告警了。

    ⇒ 判据：`test_关键_补回来之后必须清掉标记` 就是冲这个形状去的，
      它在第一版实现下**真的红过**。

    ⇒ `rebuilt=True` **无条件**清；`rebuilt=False` 且 `lost==0` 才不写
      （本来就没向量，不冒充「丢过」）。
    """
    try:
        row = conn.execute(
            "SELECT meta_json FROM papers WHERE id=?", (pid,)).fetchone()
        if not row:
            return
        try:
            meta = json.loads(row[0]) if row[0] else {}
        except (TypeError, ValueError):
            meta = {}
        if not isinstance(meta, dict):
            meta = {}

        if rebuilt:
            # ⚠ 无条件清：哪怕这一轮 `lost == 0`（上一轮丢的，这轮补的）
            meta.pop("vector_lost_at", None)
            meta.pop("vector_lost_n", None)
            meta.pop("vector_lost_how", None)
        else:
            if not lost:
                return          # 本来就没向量，不冒充「丢过」
            meta["vector_lost_at"] = "arxiv_source:no-embed-on-rechunk"
            meta["vector_lost_n"] = int(lost)
            # 补回的入口写进库里：用户不必猜该跑哪个脚本
            meta["vector_lost_how"] = (
                "起好嵌入后端后跑 scripts/papers/backfill_embeddings.py --rebuild")
        conn.execute("UPDATE papers SET meta_json=? WHERE id=?",
                     (json.dumps(meta, ensure_ascii=False), pid))
    except Exception as _exc:
        # ⚠ 记痕迹失败**不许**让入库失败 —— 正文块已经写好了，
        #   为一条告警把整篇的入库回滚是本末倒置。
        logger.debug("Ignored error in %s: %s", __name__, _exc)


def _write_authors(conn, pid: str, authors: Iterable[str]) -> None:
    """写 paper_authors。

    先删再插：作者列表可能变（arXiv 补了合作者），留着旧的会越积越多。
    `authors.name` 是 UNIQUE，用 INSERT OR IGNORE 拿 id。
    """
    conn.execute(
        "DELETE FROM paper_authors WHERE paper_id=?", (pid,))
    for pos, name in enumerate(authors or []):
        name = str(name or "").strip()
        if not name:
            continue
        conn.execute("INSERT OR IGNORE INTO authors (name) VALUES (?)", (name,))
        row = conn.execute("SELECT id FROM authors WHERE name=?", (name,)).fetchone()
        if row:
            conn.execute(
                "INSERT OR REPLACE INTO paper_authors (paper_id, author_id, position) "
                "VALUES (?,?,?)", (pid, row[0], pos))


def ingest_arxiv(conn, papers: List[Dict[str, Any]], *,
                 embed: bool = False,
                 limit: Optional[int] = None,
                 progress=None,
                 skip_existing: bool = True,
                 fulltexts: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """把 arXiv 检索结果写进论文库。

    Args:
        conn: 已建好 schema 的连接（`db.connect(..., ensure_schema=True)`）
        papers: `skills/arxiv_search.run` 的返回，每项至少有
            arxiv_id / title / abstract / authors / published / categories
        embed: 是否算向量；不可用时自动降级为纯 FTS（不报错）
        limit: 最多处理多少篇
        progress: 可选回调 progress(papers, chunks, skipped, updated)
        skip_existing: True 时，已在库里的基 id **仍然更新**（新版本会刷新
            标题/摘要/作者），但不会新增行。False 则一律当新论文插。
        fulltexts: {基 id: 全文文本}；给了就用全文切 chunk

    Returns:
        {"papers": 新增行数, "chunks": 写入块数, "skipped": 无 id 被跳过,
         "updated": 命中原有论文并刷新了的行数,
         "ids": 本轮写入或更新的论文 id（供打标使用）,
         "added_ids": 本轮实际新增的论文 id,
         "indexed_content": 每篇已索引内容的类型}
    """
    added = chunks_n = skipped = updated = kept_fulltext = 0
    ingested_ids: List[str] = []
    added_ids: List[str] = []
    indexed_content: Dict[str, str] = {}
    known = known_arxiv_ids(conn)
    fulltexts = fulltexts or {}

    for paper in papers or []:
        if limit is not None and added + updated >= limit:
            break
        arxiv_id = str(paper.get("arxiv_id") or "").strip()
        if not arxiv_id:
            skipped += 1
            continue
        base = base_arxiv_id(arxiv_id)

        existing = known.get(base)
        # 「复用已有主键」和「跳过已有论文」是**两件事**，不能合成一个条件。
        # 2026-10-01 实测踩过：原来写 `if existing and skip_existing:` 去选
        # UPDATE 分支，于是 skip_existing=False 时明明要插新行，却仍去 UPDATE
        # 老行 —— 而后面 _write_authors 拿新 pid 当外键，引用了一个从未创建的
        # 行，SQLite 报 FOREIGN KEY constraint failed。
        # 判据只能是「这一行到底存不存在」，也就是 pid 是否就是已有主键。
        if existing and skip_existing:
            pid = existing          # 保留原主键：改了会打断所有外键引用
        else:
            pid = arxiv_id
        reusing = existing is not None and pid == existing

        text, basis = chunk_basis_text(paper, fulltexts.get(base)
                                       or fulltexts.get(arxiv_id))
        if not text:
            skipped += 1
            continue

        # 复用已有行时先把库里的 meta_json 捞出来垫底（见 _meta_json_for）
        existing_meta = None
        if reusing:
            row = conn.execute(
                "SELECT meta_json FROM papers WHERE id=?", (pid,)).fetchone()
            existing_meta = row[0] if row else None

        # ⚠ 2026-10-02 加：**不许把 fulltext 降级成 api**。
        #   `_replace_chunks` 是先 `DELETE FROM chunks WHERE paper_id=?` 再插入的，
        #   所以「用摘要重切一遍」= **真删除**已有的英文全文。
        #   这一轮的 basis 掉到 api，说明没拿到全文（PDF 删了 / 下失败 / 限流），
        #   而库里那几块全文往往是**仅存的一份**（源文件已经没了）。
        #   宁可这一轮不更新块 —— 下次拿到新全文自然会重切。
        prev_basis = ""
        if existing_meta:
            try:
                prev_basis = str(json.loads(existing_meta).get("chunk_basis")
                                 or "")
            except (TypeError, ValueError):
                prev_basis = ""
        if (prev_basis == CHUNK_BASIS_FULLTEXT
                and basis != CHUNK_BASIS_FULLTEXT):
            basis = prev_basis          # meta 也不许跟着谎称降级
            text = None                # 下面据此跳过 _replace_chunks
            kept_fulltext += 1

        title = str(paper.get("title") or "").strip() or pid
        abstract = str(paper.get("abstract") or "").strip() or None
        url = paper.get("arxiv_url") or ("https://arxiv.org/abs/%s" % arxiv_id)
        # ⚠ 这里**不记 local_txt**，而且 `_meta_json_for` 的 `fulltext_path`
        #   参数已经被**整个删掉**了（2026-10-02）。原来这里传的是
        #   `fulltexts.get(base)`，而 `fulltexts` 的 docstring 写得很清楚：
        #   `{基 id: 全文文本}` —— 是**正文**不是路径。`fetch_fulltexts()` 把 PDF
        #   抽成文本塞进这个 dict 就把 `r["path"]` 丢了，于是整篇英文原文被写进了
        #   `local_txt`（那是全文**文件路径**字段）→ `os.path.isfile()` 恒 False
        #   → 全文视图 404。引信一直在，只是 arXiv 拉取一次都还没跑过 ——
        #   而 `scripts/papers/arxiv_pull.py --max-fulltext N` 就是点火的那一步。
        #
        #   为什么是删参数而不是加个「像不像路径」的守卫：**只加守卫的话，
        #   把参数原样传回去这个变异照样全绿**（守卫会把它默默丢掉）——
        #   实测过，门还开着。删掉参数，这条路在语法上就不存在。
        #
        #   【没做·别记成已做】让 arXiv 论文也能有真正的 `local_txt`：需要
        #   `fetch_fulltexts` 一并返回路径（如改成 `{基id: (path, text)}` 或
        #   多返回一个 `paths` dict），再由 `ingest_arxiv` 接收。它有 2 个生产
        #   调用方（`db/arxiv_pull.py`、`scripts/probes/probe_arxiv_pull.py`）加 6 处测试
        #   调用点，且这条路径**在沙箱里跑不了**（要联网），所以本轮没动。
        #   在那之前 arXiv 论文的全文走 chunks 重建，内容不缺，只是没有文件路径。
        meta_json = _meta_json_for(paper, pid, basis, existing_meta)

        if reusing:
            changed = conn.execute(
                "UPDATE papers SET title=?, abstract=?, year=?, url=?, "
                "source='arxiv', meta_json=? WHERE id=?",
                (title, abstract, _year_of(paper.get("published")), url,
                 meta_json, pid))
            if changed.rowcount == 0:
                skipped += 1
                continue
            updated += 1
        else:
            inserted = conn.execute(
                "INSERT INTO papers "
                "(id, title, abstract, year, venue, url, source, meta_json) "
                "VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING",
                (pid, title, abstract, _year_of(paper.get("published")), None,
                 url, "arxiv", meta_json))
            if inserted.rowcount == 0:
                skipped += 1
                continue
            known[base] = pid
            added += 1
            added_ids.append(pid)

        # 标题/摘要进检索的第三条腿（`papers_fts`）。原来这张表**只有全量
        # 重建一个写入口** ⇒ 每天拉回来的新论文，标题和摘要一个字都进不了
        # 索引（真库实测：那篇标题就叫 Attention Is All You Need 的论文，
        # 只靠正文块排序时被「正文里顺带提了一次」的论文压在后面）。
        # 放在 insert/update 两条分支**之后**：重拉更新了标题/摘要时，
        # 这条腿也跟着更新，否则它会一直停在上一个版本的标题上。
        upsert_paper_meta_fts(conn, pid, title, abstract or "")

        # citation_count / added_at 故意不碰：前者是人工维护的，
        # 后者一 UPDATE 就变，等于每次拉取都把「什么时候入的库」冲掉。
        _write_authors(conn, pid, paper.get("authors") or [])
        ingested_ids.append(pid)
        if text:
            grade = "body" if basis == CHUNK_BASIS_FULLTEXT else "abstract_only" if abstract else "none"
            written = _replace_chunks(conn, pid, text, embed, body_grade=grade)
            chunks_n += written
            has_chunks = written > 0
        else:
            # 更新元数据时保留的旧全文也要确实还有索引块。
            has_chunks = conn.execute(
                "SELECT 1 FROM chunks WHERE paper_id=? LIMIT 1", (pid,)
            ).fetchone() is not None
        if has_chunks and basis == CHUNK_BASIS_FULLTEXT:
            indexed_content[pid] = "fulltext"
        elif has_chunks and abstract:
            indexed_content[pid] = "abstract_only"
        else:
            indexed_content[pid] = "metadata_only"

        if progress is not None:
            progress(added, chunks_n, skipped, updated)

    conn.commit()
    # `kept_fulltext` 单列，不塞进 skipped：skipped 的含义是「这篇没处理」，
    # 而这里的论文元数据**已经刷新了**，只是块没重切。两件事不能混成一个数。
    return {"papers": added, "chunks": chunks_n,
            "skipped": skipped, "updated": updated,
            "kept_fulltext": kept_fulltext,
            "ids": ingested_ids, "added_ids": added_ids,
            "indexed_content": indexed_content}


# ── 全文落地 ──────────────────────────────────────────────────────────────
#
# arXiv 的 API **只给摘要**，没有免费的全文接口（`arxiv` 包要联网下 PDF，
# 本机也没装）。所以「拉原文」的唯一路径是：下 PDF → 抽文本 → 存成 .txt，
# 与 DPR 语料的 .txt 落在同一个目录、同一种命名，检索侧不必区分来源。

#: arXiv Terms of Use：每 3 秒最多 1 个请求。低于这个间隔的请求会被 429。
ARXIV_MIN_INTERVAL = 3.0

#: 抽出来的文本少于这个字节数就当失败。PDF 里只有图片（扫描件、
#: 纯图论文）时 fitz 抽出来是空的，不能拿空串当「全文已落地」。
MIN_FULLTEXT_BYTES = 400

#: 判定「本地已有可用全文」的阈值。比 MIN_FULLTEXT_BYTES 大一档：
#: 宁可明天重下一次，也不要把一份 300 字节的残缺文本当成功。
MIN_CACHED_BYTES = 1000


def pdf_url_of(arxiv_id: str, version: Optional[int] = None) -> str:
    """arXiv 论文的 PDF 直链。

    arXiv 的规范做法是带版本号下（`/pdf/2305.16291v2`）：不带版本号时
    服务器会 302 到最新版，一次重定向多一个请求，而夜间批量拉取的
    请求数正是限流的压力来源。
    """
    base = base_arxiv_id(arxiv_id)
    v = version if version is not None else version_of(arxiv_id)
    return "https://arxiv.org/pdf/%sv%d" % (base, v) if v else \
        "https://arxiv.org/pdf/%s" % base


def _http_get(url: str, timeout: int, retries: int,
              backoff: float) -> bytes:
    """GET 一个 URL，失败时按 ``backoff * 2**n`` 退避重试。

    为什么不直接用 `skills.research.arxiv_search._fetch_with_retry`：那个的退避预算
    是 ``timeout * 2``（默认 15s 超时 → 30s 预算、累计退避 21s），是为
    **对话链路里同步等**设计的——那里多等几十秒就该报错了。
    夜间批量拉取没有人在等，2026-10-01 实测 arXiv 被限流后要**约 3 分钟**
    才恢复，21s 的预算下必然整轮失败。所以这里把预算显式做成参数。
    """
    last: Optional[BaseException] = None
    for attempt in range(max(1, retries + 1)):
        try:
            req = urllib.request.Request(
                url, headers={"User-Agent": "ResearchAssistant/1.0 (local arXiv pull)"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except (urllib.error.URLError, urllib.error.HTTPError, OSError) as e:
            last = e
            # 4xx 里只有 429 值得等；其余（404 不存在、403 禁止）重试没意义
            code = getattr(e, "code", None)
            if code is not None and code not in (429, 500, 502, 503, 504):
                raise
            if attempt < retries:
                time.sleep(backoff * (2 ** attempt))
    raise RuntimeError("下载失败（重试 %d 次）：%s: %s"
                       % (retries, type(last).__name__, last))


def extract_pdf_text(raw: bytes) -> str:
    """PDF 字节 → 纯文本。用 PyMuPDF（fitz），本机实测 1.26.5 可用。

    fitz 缺失时抛 ImportError 而不是静默返回空串 —— 静默返回空串会让
    上层记成「这篇论文没全文」，而真相是**这台机器装不了**。
    """
    try:
        import fitz
    except ImportError as e:
        raise ImportError(
            "抽 PDF 文本需要 PyMuPDF（pip install pymupdf）：%s" % e)
    doc = fitz.open(stream=raw, filetype="pdf")
    try:
        parts = [page.get_text() for page in doc]
    finally:
        doc.close()
    text = "\n\n".join(p for p in parts if p)
    # 抽出来的文本常带大量软换行与页眉页脚残留，压成规整段落再交给分块器
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def fulltext_path(arxiv_id: str, dest_root: Optional[Path] = None) -> Path:
    """全文 .txt 的落地路径。

    命名规则与 `dpr_source._safe_local_name` **刻意一致** —— 同一个
    ``<data_root>/papers/`` 目录里同时躺着 DPR 语料和 arXiv 新拉的论文，
    两套命名会让「这篇论文的原文在哪」这个问题有两套答案。
    """
    from db.dpr_source import _safe_local_name
    root = Path(dest_root) if dest_root is not None else local_papers_root()
    return root / ("%s.txt" % _safe_local_name(base_arxiv_id(arxiv_id)))


def fetch_fulltext(arxiv_id: str, *, dest_root: Optional[Path] = None,
                   timeout: int = 60, retries: int = 3, backoff: float = 5.0,
                   force: bool = False,
                   http_get: Optional[Callable[[str], bytes]] = None) -> Dict[str, Any]:
    """下一篇论文的 PDF，抽成文本，原子落盘。

    返回 ``{"ok", "path", "bytes", "error", "cached"}``：

    - ``ok``  False 时 ``error`` 一定有值，调用方要能把它报给用户。
      **不抛异常**：一篇论文下不到，不该让整轮拉取中断。
    - ``cached`` True 表示本地已有可用全文，本次没发请求。
      夜间任务每天重下一遍 500 篇 PDF 是纯浪费，也是限流的来源。

    原子写：先写 ``.tmp`` 再 ``replace``。中断时目标位置要么是完整的旧文件、
    要么不存在，不会留下半截 —— 半截的 .txt 比没有更糟，它会让
    「已落地全文」变成谎报。
    """
    dest = fulltext_path(arxiv_id, dest_root)
    if not force and dest.is_file():
        try:
            if dest.stat().st_size >= MIN_CACHED_BYTES:
                return {"ok": True, "path": str(dest),
                        "bytes": dest.stat().st_size, "error": None,
                        "cached": True}
        except OSError:
            pass

    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        return {"ok": False, "path": None, "bytes": 0, "cached": False,
                "error": "建目录失败：%s: %s" % (type(e).__name__, e)}

    url = pdf_url_of(arxiv_id)
    try:
        raw = (http_get(url) if http_get is not None
               else _http_get(url, timeout, retries, backoff))
    except Exception as e:            # noqa: BLE001 —— 逐篇降级，见上面 ok 的说明
        return {"ok": False, "path": None, "bytes": 0, "cached": False,
                "error": "%s: %s" % (type(e).__name__, str(e)[:200])}

    if not raw.startswith(b"%PDF"):
        return {"ok": False, "path": None, "bytes": 0, "cached": False,
                "error": "拿到的不是 PDF（前 8 字节 %r），多半是限流页或跳转页"
                          % raw[:8]}
    try:
        text = extract_pdf_text(raw)
    except ImportError as e:
        return {"ok": False, "path": None, "bytes": 0, "cached": False,
                "error": str(e)}
    except Exception as e:            # noqa: BLE001 —— 坏 PDF 不该中断整轮
        return {"ok": False, "path": None, "bytes": 0, "cached": False,
                "error": "PDF 解析失败：%s: %s" % (type(e).__name__, str(e)[:160])}

    if len(text.encode("utf-8")) < MIN_FULLTEXT_BYTES:
        return {"ok": False, "path": None, "bytes": 0, "cached": False,
                "error": "抽出的文本只有 %d 字节（低于 %d），多半是扫描件/纯图论文"
                          % (len(text.encode("utf-8")), MIN_FULLTEXT_BYTES)}

    tmp = dest.with_suffix(dest.suffix + ".tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(dest)             # 原子替换
    except OSError as e:
        try:
            tmp.unlink()
        except OSError:
            pass
        return {"ok": False, "path": None, "bytes": 0, "cached": False,
                "error": "落盘失败：%s: %s" % (type(e).__name__, e)}
    return {"ok": True, "path": str(dest), "bytes": len(text.encode("utf-8")),
            "error": None, "cached": False}


def fetch_fulltexts(papers: List[Dict[str, Any]], *,
                    dest_root: Optional[Path] = None,
                    limit: Optional[int] = None,
                    min_interval: float = ARXIV_MIN_INTERVAL,
                    timeout: int = 60, retries: int = 3, backoff: float = 5.0,
                    progress: Optional[Callable[[int, int, int], None]] = None,
                    sleep: Callable[[float], None] = time.sleep,
                    http_get: Optional[Callable[[str], bytes]] = None,
                    ) -> Tuple[Dict[str, str], Dict[str, Any]]:
    """批量下全文。返回 ``({基 id: 文本}, 汇总)``。

    ``min_interval`` 是**两次请求之间的最小间隔**（秒）。夜间一次可能
    下几百篇，没有节流就是连续几百个请求 —— 实测立刻 429，且要等约
    3 分钟才恢复。节流是硬约束，不是优化。

    下失败的**不进**返回的文本字典，但会进 ``summary["errors"]``：
    调用方必须能把「哪几篇没下到」报给用户。静默跳过等于用户以为
    全文已经齐了。
    """
    texts: Dict[str, str] = {}
    errors: List[Dict[str, str]] = []
    ok = cached = 0
    n = 0
    # ⚠ 哨兵必须是 None，不能是 0.0。`time.monotonic()` 返回的是「自某个
    # 未指定时刻起的秒数」，不保证起点大于任何阈值 —— 2026-10-01 本机实测
    # 首值只有 0.74s，于是用 0.0 当「上次请求时刻」时，第一篇会被算成
    # 「距上次只过了 0.74s」，白等 3 秒才开始下第一篇。
    last_request: Optional[float] = None
    # 只数「真的下载了字节」的篇数（见循环里的注释）
    downloaded_ok = 0

    for paper in papers or []:
        aid = str(paper.get("arxiv_id") or "").strip()
        if not aid:
            continue
        # ⚠ `limit` 是**下载预算**，不是「检查几篇」（2026-10-02 修）。
        #   原来这里在调用 `fetch_fulltext` **之前**就 `n += 1` 并 `break`，
        #   而 `fetch_fulltext` 要到最后才知道是不是命中缓存 —— 命中时它
        #   只 `stat` 一下、一个字节都没下。夜间任务每天重跑，前 N 篇昨天
        #   就下过了，于是 `--max-fulltext 2` 变成「检查前 2 篇」：
        #   两篇都命中缓存 → **一篇新的都不下**，而 summary 报得漂漂亮亮
        #   （downloaded=0, failed=0）。帮助文本承诺的是「最多下几篇全文」。
        #
        #   判据：只有**真的下载了字节**（既非 cached 也非失败）才占预算。
        #   缓存与失败都不占 —— 缓存没花网络，失败更不该让整晚白跑。
        if limit is not None and downloaded_ok >= limit:
            break
        n += 1
        base = base_arxiv_id(aid)
        if http_get is None:
            # 注入的假 fetch 不计节流，否则测试会被 3 秒一个的等待拖垮
            if last_request is not None:
                gap = time.monotonic() - last_request
                if gap < min_interval:
                    sleep(min_interval - gap)
            last_request = time.monotonic()

        r = fetch_fulltext(aid, dest_root=dest_root, timeout=timeout,
                           retries=retries, backoff=backoff,
                           http_get=http_get)
        if r["ok"]:
            if r["cached"]:
                cached += 1
            else:
                ok += 1
                downloaded_ok += 1
            # ⚠ 2026-10-02 修：这一行原来在 `else` 分支里，只有**新下载**的
            #   篇目才进 `texts`。命中缓存的文件明明就在磁盘上、读它不发请求，
            #   却等于不存在。后果不是慢一点，而是**数据丢失**：
            #     夜间任务每天重跑 → 全部命中缓存 → `texts` 为空
            #     → `ingest_arxiv(fulltexts={})` → `chunk_basis_text()` 退回摘要
            #     → `_replace_chunks()` 先 DELETE 再插 → 英文全文被摘要替换。
            #   实测（同库连跑三轮）：
            #     第 1 轮  chunk_basis='fulltext'  chunks=5  有全文 ✓
            #     第 2 轮  chunk_basis='api'       chunks=1  全文消失 ✗
            #   读本地文件是免费的，所以缓存的篇目照样要进 `texts`。
            try:
                texts[base] = Path(r["path"]).read_text(encoding="utf-8")
            except OSError as e:
                errors.append({"arxiv_id": aid,
                               "error": "下载成功但读回失败：%s" % e})
        else:
            errors.append({"arxiv_id": aid, "error": r["error"] or "未知原因"})

        if progress is not None:
            progress(n, ok + cached, len(errors))

    return texts, {"attempted": n, "downloaded": ok, "cached": cached,
                   "failed": len(errors), "errors": errors}
