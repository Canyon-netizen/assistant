"""增量索引（G2）：避免每次全量重索引。

功能：
- 检测文件变化（mtime + size）
- 只索引新增/修改的文件
- 支持全量重建（--rebuild）
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import struct
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from core.paths import data_path  # noqa: E402
from db.indexer.paper_schema import (  # noqa: E402
    create_connection,
    get_schema_sql,
    upsert_paper_meta_fts,
)
from db.indexer.embedding_selector import get_default_model, select_embedding_model  # noqa: E402
from db.fts_shape import fts_insert_chunk, fts_delete_paper  # noqa: E402

# ⚠ 2026-10-01 修：原来写死相对路径 `memory_store/papers.db`，
# 按**当前工作目录**解析 —— 换个 cwd 就在别处建库；
# 设了 ASSISTANT_DATA_DIR 也完全看不见（paper_indexer 写 data_path，
# 这里写 cwd，两边分家）。统一走 core.paths.data_path()。
DEFAULT_DB = str(data_path("papers.db"))
EMBED_DIM = 1024  # bge-m3 默认维度
_BUSY_TIMEOUT_MS = 60_000


def _resolve_db_path(db_path: Optional[str]) -> str:
    if db_path:
        return str(db_path)
    return os.environ.get("PAPERS_DB") or str(data_path("papers.db"))


def _open_db(db_path: str) -> sqlite3.Connection:
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=_BUSY_TIMEOUT_MS / 1000.0)
    try:
        conn.execute("PRAGMA busy_timeout = %d" % _BUSY_TIMEOUT_MS)
        conn.execute("PRAGMA foreign_keys = ON")
        conn.executescript(get_schema_sql())
    except Exception:
        conn.close()
        raise
    return conn


def _get_file_hash(path: str) -> str:
    """计算文件指纹（mtime + size）。"""
    st = Path(path).stat()
    return hashlib.sha256(
        f"{path}:{st.st_mtime}:{st.st_size}".encode()
    ).hexdigest()[:16]


def _pack_vector(vec: List[float]) -> bytes:
    """将向量打包为 bytes。"""
    return struct.pack(f"{len(vec)}f", *vec)


def _unpack_vector(data: bytes) -> List[float]:
    """从 bytes 解包向量。"""
    return list(struct.unpack(f"{len(data)//4}f", data))


def needs_reindex(conn: sqlite3.Connection, paper_id: str, pdf_path: str) -> bool:
    """判断是否需要重新索引。"""
    row = conn.execute(
        "SELECT meta_json FROM papers WHERE id = ?", (paper_id,)
    ).fetchone()
    if not row:
        return True
    current_hash = _get_file_hash(pdf_path)
    stored = json.loads(row[0] or "{}").get("index_hash", "")
    return stored != current_hash


def get_embedding(text: str, model: str = "bge-m3") -> Optional[List[float]]:
    """通过标准嵌入接口（`core.embed_limits` + `resolve_embed_url`）获取 embedding。
    **失败返回 None**，不返回任何占位向量。

    ⚠ 2026-10-01 改：原来 except 分支写的是

        import random
        return [random.random() for _ in range(EMBED_DIM)]   # 注释：仅用于测试

    但它就在生产路径上（`index_single_pdf` 直接调它），而写库时标的是
    `model='bge-m3'` —— 于是一堆**随机数被当成真的 bge-m3 向量**存进
    `embeddings` 表，`has_embeddings()` 还返回 True。

    后果是向量检索全程在拿随机数比余弦：既不报错也不召回，
    唯一的表现是「语义检索效果很差」，而且查不出是哪一环坏了。
    随机向量比没有向量更糟 —— 没有向量时至少会诚实地退化成纯 FTS。

    拿不到就是拿不到：返回 None，交给调用方走纯 FTS，
    并把「这篇没建向量」记进 papers.meta_json（静默降级会变成
    「说不清为什么这次没召回」）。
    """
    try:
        from core.embed_limits import (
            detect_backend,
            detect_timeout,
            embed_one,
            embed_timeout,
            guard_backend,
            note_backend_failure,
        )
        from indexer.search import resolve_embed_url

        base = resolve_embed_url()
        guard_backend(base)
        be = detect_backend(base, timeout=detect_timeout())
        if be.kind not in ("ollama", "llama-server"):
            note_backend_failure(base, be.error or be.kind)
            raise RuntimeError("embedding 后端 %s 不可用：%s" % (base, be.error or be.kind))
        vec, _clipped, err = embed_one(
            base + be.endpoint,
            model,
            text,
            timeout=embed_timeout(),
            oai=bool(be.oai),
            base=base,
        )
        if vec is None:
            raise RuntimeError("embedding 失败（%s %s）：%s" % (base, be.endpoint, err))
        return vec
    except Exception as e:
        print(f"[incremental] embedding 失败（{type(e).__name__}: {e}）—— 本篇走纯 FTS")
        return None


def index_single_pdf(conn: sqlite3.Connection, pdf_path: str,
                    paper_id: Optional[str] = None) -> Tuple[str, int]:
    """索引单个 PDF 文件。"""
    import fitz  # PyMuPDF

    with fitz.open(pdf_path) as doc:
        text = "\n\n".join(page.get_text() for page in doc)
        pdf_meta_title = (doc.metadata or {}).get("title")

    pid = paper_id or hashlib.sha256(text[:2000].encode()).hexdigest()[:16]

    # ⚠ 2026-10-01 接线：PDF 元数据没有标题时，原来直接退到**文件名**。
    #   实测（真 2 页 LaTeX 论文，xelatex 产出，元数据里根本没有 /Title）：
    #       papers.title = 'paper'
    #   检索结果的出处也跟着变成《paper》—— 真实标题
    #   「Cross-Encoder Re-ranking for Dense Retrieval…」明明就在正文第一行。
    #   科研用户从 arXiv 批量下 PDF，文件名是 2301.12345.pdf 之类，
    #   于是整个论文列表全是《2301.12345》，按标题找论文根本没法用。
    #
    #   抽取器早就存在（skills/research/paper_summarizer.py:_extract_authors_title，
    #   「从首 2000 字里抽 title + authors」）—— 只是没人调用它。
    #   这就是「消费者写好了不代表字段通电」：函数有、测试有、没人用。
    meta = {}
    try:
        from skills.research.paper_summarizer import (
            _extract_abstract, _extract_authors_title, _split_sections,
        )
        meta = _extract_authors_title(text) or {}
    except Exception:
        meta = {}
    title = pdf_meta_title or meta.get("title") \
        or Path(pdf_path).stem
    title_source = ("pdf_meta" if pdf_meta_title
                    else ("text" if meta.get("title") else "filename"))

    # abstract 同样**从来没被写进过**：papers 表有这一列，
    # 但 index_single_pdf 的 INSERT 压根没带上，arXiv 之外的论文摘要恒为空。
    # 只在真抽到 Abstract 章节时写入；退而求其次拿到正文段落的
    # 必须标出来（沿用 paper_summarizer 的来源标记），
    # 否则又变成「正文小节冒充摘要」——那个 2026-10-01 已经修过一次。
    abstract, abstract_source = None, "none"
    if meta:
        try:
            abstract, abstract_source = _extract_abstract(
                text, _split_sections(text))
        except Exception:
            abstract, abstract_source = None, "none"

    # ⚠ 切块必须在写 papers **之前**：原来 index_hash 是先写进去的，
    #   而 chunks 为空（扫描件没有文本层是最常见的原因）时直接
    #   `return pid, 0`。于是 needs_reindex() 永远返回 False ——
    #   这篇永久占位、不可搜、且**不算失败**，再也不重试。

    # ⚠ 2026-10-02：这里从 chunk_text 换成 chunk_by_section，**只为对齐切块器这一处**。
    #
    #   为什么对齐：db/indexer/incremental.py 和 indexer/pipeline.py 是
    #   **同一件事写了两遍**的两份并行实现（两份 schema 拷贝、两份 PDF 解析、
    #   两份 needs_reindex）。a46ded7 只改了 pipeline 那一侧，incremental 这一侧
    #   留在 chunk_text 上 —— 而两边**用的是同一个 paper_id**：
    #     indexer/pipeline.py:218-219 _pair_id(path)    = sha256(pdf_path)[:16]
    #     本文件 incremental_index 里                   = sha256(str(pdf))[:16]
    #   值逐字相同，于是「先 pipeline 后 incremental」不是两份论文，
    #   是**同一行 id 被后写的覆盖**。实测（真 7 小节 PDF，同一个库）：
    #     块数 7 → 1，有 section 的块 7/7 → 1/1
    #   7 个小节块被整体覆成 1 个大块，section 也退化成 1 个。
    #
    #   为什么不能反过来改 chunk_text：db/dpr_source.py:312 的 chunk_source
    #   依赖它「1 篇论文恰好 1 块」的性质 —— 这是 RAG_TOP_K=4 能给出
    #   4 篇不同论文而不是 4 个块的前提。动它等于动 DPR 导入的前提。
    #
    #   元组形状：两个函数的签名与返回**完全一致**，都是
    #     List[Tuple[int, str, str]] == [(seq, section, chunk), ...]
    #   （indexer/chunker.py:84 与 :193 签名相同，构造点 :95、:107 vs :223
    #   顺序同为 seq → section → chunk）。所以下面 `chunk_texts = [c[2] ...]`
    #   和 `for (seq, section, ctext), vec in zip(...)` **零改动**，
    #   不需要在这里做适配。唯一差别是 section 的**语义来源**：
    #   chunk_text 用 `_guess_section()` 猜（常为空串），chunk_by_section 用
    #   标题正则直接落名（认不出时是 PREAMBLE_NAME；具名小节不足
    #   MIN_SECTIONS_FOR_SPLIT 时整体退回 chunk_text 的切分策略，
    #   但仍用本函数的 1800/180，不是 chunk_text 的 8192/512）。
    #
    #   ⚠ 本次**只对齐了这一处**。两份实现仍然是两份：paper_id 的第三种生成
    #     方式（index_pdf 不传 paper_id 时的 sha256(title + text[:2000])）
    #     仍然只存在于 pipeline 一侧；两份 needs_reindex 的指纹算法、
    #     两套 meta_json 字段都还各自演化。**别把这记成「模块已修好」**。
    from indexer.chunker import chunk_by_section
    chunks = chunk_by_section(text)
    if not chunks:
        # 没有可索引的文本：不写 index_hash（留待下轮重试），
        # 但把失败原因写进 meta_json，让「搜不到」有据可查。
        # 用 ON CONFLICT DO UPDATE 避免 INSERT OR REPLACE 触发 ON DELETE CASCADE 抹掉 paper_authors。
        conn.execute("""
            INSERT INTO papers
                (id, title, abstract, pdf_path, source, meta_json)
            VALUES (?, ?, ?, ?, 'manual', ?)
            ON CONFLICT(id) DO UPDATE SET
                title = excluded.title,
                abstract = excluded.abstract,
                pdf_path = excluded.pdf_path,
                meta_json = excluded.meta_json
        """, (pid, title, abstract, pdf_path, json.dumps({
            "index_failed": "切块后 0 chunk（扫描件没有文本层？）",
            "indexed_at": None,
            "title_source": title_source,
            "abstract_source": abstract_source,
        }, ensure_ascii=False)))
        upsert_paper_meta_fts(conn, pid, title or "", abstract or "")
        conn.commit()
        return pid, 0

    # ⚠⚠ 2026-10-09：数出**重切前**这篇有多少向量（**必须在 DELETE 之前**）。
    #   同族三个入口里，`indexer/pipeline.py::index_pdf` 早就数了、
    #   `db/arxiv_source.py::_replace_chunks` 上一笔补上了，**唯独这条漏了**。
    #   ⇒ 症状与「判据只测了类、没测那条路由」完全同源：
    #     **验过的那条路有留痕，不代表所有路都留痕。**
    try:
        lost_before = conn.execute(
            "SELECT count(*) FROM embeddings WHERE chunk_id IN "
            "(SELECT id FROM chunks WHERE paper_id = ?)", (pid,)).fetchone()[0]
    except sqlite3.Error:
        lost_before = 0

    # ⚠ 2026-10-01 补：chunks_fts 是 FTS5 虚表，**没有外键级联**。
    #   原来只删了 chunks/embeddings，于是重索引之后旧块留在 FTS 里
    #   （实测 chunks 1 行 / chunks_fts 2 行）。幽灵行会被噪音门控
    #   `_count_fts` 一起计数，可能把真块顶过阈值而整条被丢。
    #   indexer/pipeline.py:166 与 db/dpr_source.py:454 都显式删了。
    # ⚠⚠ 2026-10-20：**必须先于** `DELETE FROM chunks`。
    #   external content 形状下 FTS 的正文存在 `chunks` 里 ⇒
    #   先删 chunks 再删索引 ⇒ 引擎回内容表取正文时找不到行
    #   ⇒ 实测直接 `database disk image is malformed`（检索整体崩掉）。
    fts_delete_paper(conn, pid)

    # 删除旧 chunks（embeddings 由 ON DELETE CASCADE 连带删）
    conn.execute("DELETE FROM chunks WHERE paper_id = ?", (pid,))
    # ⚠⚠ 2026-10-09：原来这里还有一行
    #     `DELETE FROM embeddings WHERE chunk_id IN (SELECT id FROM chunks …)`
    #   它是**空操作**，已删。理由：
    #     上一行已经把 chunks 删光 ⇒ 那个子查询**必然返回空**
    #     ⇒ 这条 DELETE 一行都删不到，**与外键开没开无关**。
    #   它「看起来对」纯粹是因为 CASCADE 顺手带上了，而一个读代码的人
    #   会以为 embeddings 在这里是**显式**清的，因而漏想
    #   「哪天 schema 改了 / 外键没建，这条静默失效怎么办」。
    #   ⇒ 留着一行证明是多余的删除，比留着一条会误导人的死语句更贵。

    # 批量获取 embedding。**允许失败**：拿不到就只建 FTS 索引，
    # 与 indexer/pipeline.py:116 的 `if vecs is not None` 同一套做法。
    #
    # ⚠⚠ 2026-10-12：参考文献段**不向量化**，与
    # `db/arxiv_source._replace_chunks`、`indexer/pipeline.index_pdf`
    # 同一份口径（`core.sections.is_reference_section`，正则全匹配）。
    # ⚠ 这里**不需要游标**：`vecs` 与 `chunks` 一一对齐、失败填 None，
    #   所以把 references 段直接置 None 即可（下标不变）——
    #   与另两条路径的「压缩列表 + 游标」是不同形状，别照抄。
    from core.sections import is_reference_section
    model = get_default_model()
    chunk_texts = [c[2] for c in chunks]
    vecs: List[Optional[List[float]]] = [
        get_embedding(t, model) if not is_reference_section(c[1]) else None
        for c, t in zip(chunks, chunk_texts)
    ]
    n_vec = sum(1 for v in vecs if v is not None)

    # 写入 papers（切块成功之后才记 index_hash）
    #
    # ⚠⚠ 2026-10-09：`embedded: "n/m"` **分不清「丢过」与「本来就没有」**。
    #   库里 1.7 万篇摘要存根本来就 `0/m`，而一篇曾经 60 条向量、
    #   这轮重切成 `0/m` 的论文，**两者在 meta 里长得一模一样**。
    #   ⇒ 补上 `vector_lost_at` / `vector_lost_n`，与另外两条路对齐。
    #   ⚠ 标记值**必须与前两条不同**，否则看到标记也定位不到是哪条路。
    meta = {
        "index_hash": _get_file_hash(pdf_path),
        # 标题/摘要各自的来源：文件名兜底、正文段落冒充摘要都要能看出来
        "title_source": title_source,
        "abstract_source": abstract_source,
        "indexed_at": datetime.now().isoformat(timespec="seconds"),
        # 没建向量这件事必须留痕，否则「为什么这次没走语义检索」无从查起
        "embedded": "%d/%d" % (n_vec, len(chunks)),
        "embed_model": model if n_vec else None,
    }
    if n_vec:
        # ⚠⚠ 补回来了 ⇒ **无条件清**掉上一轮留下的告警。
        #   注意这里不能写成 `if lost_before:`：上一轮已删光 ⇒
        #   这一轮开头数到的就是 0 ⇒ 那样写会让告警**永久挂着**，
        #   而「挂着早已不成立的告警」比没有告警更坏。
        meta.pop("vector_lost_at", None)
        meta.pop("vector_lost_n", None)
        meta.pop("vector_lost_how", None)
    elif lost_before:
        meta["vector_lost_at"] = "incremental:no-embed-on-reindex"
        meta["vector_lost_n"] = int(lost_before)
        meta["vector_lost_how"] = (
            "起好嵌入后端后跑 scripts/papers/backfill_embeddings.py --rebuild")

    # 用 ON CONFLICT DO UPDATE 避免 INSERT OR REPLACE 级联抹掉 paper_authors 及已有元数据列
    conn.execute("""
        INSERT INTO papers
            (id, title, abstract, pdf_path, source, meta_json)
        VALUES (?, ?, ?, ?, 'manual', ?)
        ON CONFLICT(id) DO UPDATE SET
            title = excluded.title,
            abstract = excluded.abstract,
            pdf_path = excluded.pdf_path,
            meta_json = excluded.meta_json
    """, (pid, title, abstract, pdf_path, json.dumps(meta, ensure_ascii=False)))
    upsert_paper_meta_fts(conn, pid, title or "", abstract or "")

    # 写入 chunks 和 embeddings
    # ⚠⚠ 2026-10-12：**不用 `zip(chunks, vecs)`**。
    #   `zip` 按短的截断 ⇒ 一旦 `vecs` 比 `chunks` 短（有人照抄
    #   `db/arxiv_source` 的「压缩列表 + 游标」形状过来就会这样），
    #   **末尾的块会被整块丢掉**，不报错、块数看着正常、检索也照跑。
    #   实测（变异台 IM3 臂）：5 段只写进 4 段，最后一段凭空消失，
    #   而「有没有向量」「向量配没配错块」两类判据**全都发现不了它** ——
    #   因为那块根本不在库里。
    #   ⇒ 这里按下标取、越界算「没有向量」，丢块这件事于是变成可见的。
    for i, (seq, section, ctext) in enumerate(chunks):
        cur = conn.execute("""
            INSERT INTO chunks (paper_id, seq, text, section, tokens)
            VALUES (?, ?, ?, ?, ?)
        """, (pid, seq, ctext, section, len(ctext) // 4))
        chunk_id = cur.lastrowid
        vec = vecs[i] if i < len(vecs) else None
        if vec is not None:
            conn.execute("""
                INSERT INTO embeddings (chunk_id, dim, vector, model)
                VALUES (?, ?, ?, ?)
            """, (chunk_id, len(vec), _pack_vector(vec), model))

        # FTS5 索引
        # ⚠ 2026-10-01 修：这里曾写的是**裸 ctext**。另两处
        # （indexer/pipeline.py、db/dpr_source.py）都写了
        # `cjk_segment(ctext)` —— 中文按字分段后才能被 FTS 命中。
        # 只有这个写入路径漏了，于是中文 PDF 走这条路径索引后
        # 搜「扩散模型」命中 0 条，而 index_status() 还报 ok。
        # ⚖⚠ 2026-10-20：分段挪进 `fts_insert_chunk` 内部（口径只有一处），
        #   它还按 `chunks_fts` 的**形状**选语句（普通 / external content），
        #   并**显式给 rowid = chunk_id**（FTS 自分配的 rowid 与 chunk_id
        #   不相等 ⇒ `WHERE rowid IN (...)` 会取回**别的块**
        #   ⇒ 「精确命中」标签挂错）。
        fts_insert_chunk(conn, chunk_id, ctext, pid)

    conn.commit()
    return pid, len(chunks)


def incremental_index(papers_dir: str = "workspace/papers",
                     db_path: Optional[str] = None) -> Dict[str, int]:
    """增量索引目录。"""
    resolved_db = _resolve_db_path(db_path)
    papers_path = Path(papers_dir)

    if not papers_path.exists():
        return {"new": 0, "skip": 0, "error": "directory not found"}

    conn = _open_db(resolved_db)
    n_new, n_skip = 0, 0
    try:
        for pdf in papers_path.rglob("*.pdf"):
            try:
                pid = hashlib.sha256(str(pdf).encode()).hexdigest()[:16]
                if not needs_reindex(conn, pid, str(pdf)):
                    n_skip += 1
                    continue
                _, nchunks = index_single_pdf(conn, str(pdf), pid)
                n_new += 1
                print(f"  ✓ {pdf.name} ({nchunks} chunks)")
            except Exception as e:
                print(f"  ✗ {pdf.name}: {e}")
    finally:
        conn.close()
    return {"new": n_new, "skip": n_skip}


def rebuild_index(papers_dir: str = "workspace/papers",
                 db_path: Optional[str] = None) -> Dict[str, int]:
    """全量重建索引。"""
    resolved_db = _resolve_db_path(db_path)
    db_file = Path(resolved_db)
    db_file.parent.mkdir(parents=True, exist_ok=True)

    # 删除数据库及 WAL 边车重建
    for suffix in ("", "-wal", "-shm"):
        target = Path(resolved_db + suffix)
        if target.exists():
            target.unlink()

    conn = _open_db(resolved_db)
    conn.close()

    # 重新索引
    return incremental_index(papers_dir, resolved_db)


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="增量索引")
    ap.add_argument("--scan", default="workspace/papers", help="PDF 目录")
    ap.add_argument("--rebuild", action="store_true", help="全量重建")
    ap.add_argument("--db", default=None, help="数据库路径")
    args = ap.parse_args()

    if args.rebuild:
        result = rebuild_index(args.scan, args.db)
    else:
        result = incremental_index(args.scan, args.db)

    print(f"完成: 新增/更新 {result.get('new', 0)}, 跳过 {result.get('skip', 0)}")
