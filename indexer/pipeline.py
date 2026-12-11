"""索引管线：增量（默认）或全量重建。

用法：
    python3 -m indexer.pipeline --scan workspace/papers     # 增量扫描
    python3 -m indexer.pipeline --file workspace/papers/a.pdf
    python3 -m indexer.pipeline --rebuild                   # 全量重建（换 embedding 后）
    python3 -m indexer.pipeline --stats
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from typing import List, Optional, Tuple

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from db import connect  # noqa: E402
from core.pull_state import current_db_path  # noqa: E402
from db.indexer.paper_schema import upsert_paper_meta_fts  # noqa: E402
from db.fts_shape import fts_insert_chunk, fts_delete_paper, fts_is_external  # noqa: E402
from indexer.chunker import chunk_by_section  # noqa: E402
# ⚠⚠ `cjk_segment` 在本文件**不再被直接调用**（分段挪进 `fts_insert_chunk` 内部），
# 但它**仍要从这里再导出** —— 外部代码按 `from indexer.pipeline import cjk_segment`
# 取它（实测 `tests/indexer/test_search_relaxed.py` 就是这么取的）
# ⇒ 删掉这一行会让**消费者 ImportError**，而那与「本文件用不用它」无关。
from indexer.search import cjk_segment  # noqa: E402,F401  （再导出，见上）

EMBED_MODEL = "bge-m3"        # G-004 选型后固定
EMBED_DIM = 1024
BATCH = 16


def _embed(texts: List[str], model: str = EMBED_MODEL) -> List[List[float]]:
    """批量 embedding。

    ⚠ 2026-10-06：**截断口径搬去了 `core.embed_limits`**。
    原来这里写死 `t[:6000]`，而实测后端上限是 **512 token**
    （llama-server 会把 `n_batch` 压到 `n_ubatch=512`），
    6000 字符 ≫ 1740 字符（英文）⇒ 超长块一律 500，
    而 `index_pdf(embed=True)` 把它当异常抛出，于是「一批全失败」。
    同一个上限在 `search.py` 写着 `[:2000]`、`backfill_embeddings.py` **压根没写** ——
    三个地方三个数，其中一处零。

    ⚠⚠ 2026-10-07 修：**地址与端点形状也不该硬编码。**
    原来是 `url = "http://localhost:11434/api/embeddings"` 一个常量，
    而检索侧早就有 `resolve_embed_url()` + `detect_backend()`。两侧分家
    的后果不是"风格不一致"，是**入库侧每晚静默降级**：

      · 本机 `11434` 是官方 Ollama.app，Metal 设备拿不到 ⇒ 必失败；
      · 能用的后端是手动起的 llama-server（`--device none`）在 `11450`；
      · 调用方 `indexer/pipeline.py:238` 的 `except Exception` 把失败
        接住，打一行 `⚠️ embedding 不可用` 就**继续走完了入库** ⇒
        论文照进库、块照建、FTS 照建，**只是没有向量**，而界面上
        一个字的提示都没有。launchd 装上之后，这就是**每晚一次**。

    这与「兜底路径救了场，判据就永远绿」是同一条：降级本身是对的
    （FTS 检索不需要向量），但**不该由一个够不着的硬编码地址触发**。

    ⇒ 与检索侧共用同一套解析：`PAPER_EMBED_URL` > 默认 11434，
      端点形状由 `detect_backend()` 认出来（ollama `/api/embeddings`
      vs llama-server `/v1/embeddings`），不再猜。
      后端真不可用时**如实抛**，让调用方那行降级日志能说清是哪一道不过。

    ⚠⚠ 2026-10-07 修：**探测失败不许逐篇重探。**
    这个函数是**逐篇**被调的（`db/arxiv_source.py` 每篇一次），
    而探测失败是**确定性**的。实测后端被 kill 之后：
        40 篇 × (detect 8s + embed_one 单条 120s) ≈ **85 分钟**
    跑满 1h18m 被中止，`state` 都没写，库完全没变 ——
    同样的确定性失败被重新付了 40 次学费。

    ⇒ 两处配合（`core/embed_limits` 提供，本函数消费）：
      1. 探测到不可用 ⇒ **记进失败记忆**再抛；
      2. `embed_one` 每次调用前先看记忆，命中就**不发请求**。
    ⇒ 超时预算也一起从写死的 8 / 120 变成可配（`core.embed_limits`
      的 `detect_timeout()` / `embed_timeout()`），慢机器能调宽。
    """
    from core.embed_limits import (detect_backend, detect_timeout, embed_one,
                                   embed_timeout, guard_backend,
                                   note_backend_failure)
    from indexer.search import resolve_embed_url

    base = resolve_embed_url()
    # ⚠⚠ 守卫必须在 `detect_backend` **之前**，不是 `embed_one` 里。
    #
    # 第一版把它只放在 `embed_one` 入口，于是每篇**仍然**先跑一次
    # `detect_backend`（实测 40 篇仍耗时可观、0 篇短路）——
    # 探测失败时压根走不到 `embed_one`，守卫形同虚设。
    # ⚠ 这与「门开着不等于门后有东西」同族：守卫装在了错误的位置，
    #   而它**自己是绿的**（单测直接调 `embed_one` 全部通过）。
    guard_backend(base)
    be = detect_backend(base, timeout=detect_timeout())
    if be.kind == "unavailable":
        # ⚠ 记下来，让后面几十篇**不再**各等一次 detect 超时。
        note_backend_failure(base, be.error or be.kind)
        raise RuntimeError("embedding 后端 %s 不可用：%s" % (base, be.error))
    url = base + be.endpoint

    out: List[List[float]] = []
    for t in texts:
        vec, _clipped, err = embed_one(url, model, t,
                                       timeout=embed_timeout(), oai=be.oai,
                                       base=base)
        if vec is None:
            raise RuntimeError("embedding 失败（%s %s）：%s"
                               % (base, be.endpoint, err))
        out.append(vec)
    return out


def _vec_blob(vec: List[float], dtype: Optional[str] = None) -> bytes:
    """向量 → blob。**入库打包的唯一入口**，走 `core.embed_codec.pack`。

    ## ⚠⚠ 2026-10-15：原来是 `struct.pack("%df" % len(vec), *vec)`

    ⇒ **硬编码 fp32、无参数、无开关**。而
    `scripts/papers/backfill_embeddings.py --store-dtype` 只管**回填**那一条路
    ⇒ 夜间抓取写入的向量永远是 fp32，
      **只迁存量的话，每晚都会把新的 fp32 灌回来。**

    ## ⚠ 字节序：原来用原生序 `%df`，`pack` 用显式 `<%df`

    本机（darwin arm64，小端）两者**逐位相同** —— 判据 S1 实测比对，
    ⛔ 不是推理出来的。
    ⚗ 但「本机相同」不等于「格式相同」：换个大端平台就会分叉。
    ⇒ 现在统一收敛到 `pack`，字节序也一起变成显式的。
    """
    # ⚠ 懒导入：`core.embed_limits` 与本模块有循环依赖风险
    #   （同文件 `:79` 已经是懒导入 `detect_backend`/`embed_one`）
    from core.embed_codec import pack
    if dtype is None:
        from core.embed_limits import store_dtype
        dtype = store_dtype()
    return pack(vec, dtype)


class NoTextLayerError(RuntimeError):
    """PDF 抽不出任何正文（0 chunk）—— **这是一次失败，不是一次成功**。

    ## 为什么要抛，而不是 `return pid, 0`
    原来 `index_pdf` 在 `chunks` 为空时 `return pid, 0`，**不抛异常、
    不带任何原因**。三个调用方于是各自把「这篇永远搜不到」当成成功：

      · `onboarding._run_index` 忽略返回值 → 界面显示「✅ 索引完成 N/N」
      · `scan_and_index` 直接 `n_new += 1` → 打印「✓ xxx.pdf (0 chunks)」
      · `skills/paper_indexer` 靠 `if not nchunks` 补救（**唯独有补救的那个**）

    扫描件 PDF（纯图片无文本层）100% 落进这条路。用户看到「导入完成」，
    库里也确实多了一行 papers —— 但提问永远检索不到它，且界面上没有任何
    地方说得出为什么。这与本项目反复吃过亏的「载荷正确 ≠ 投递发生」同族：
    **入库成功 ≠ 能被检索到**。

    抛出后每个调用方都必须显式处理，于是「0 块」这件事有了唯一的出口和
    唯一的原因文案。
    """

    def __init__(self, pdf_path: str, n_chars: int) -> None:
        self.pdf_path = pdf_path
        self.n_chars = int(n_chars)
        super().__init__(
            "PDF 里抽不到任何正文（%d 个字符 → 0 块）。常见原因：纯扫描件没有"
            "文本层、正文全是图片、或加密损坏。先用 pdf_parser 确认，"
            "必要时先 OCR 再索引。" % self.n_chars)


def _file_fingerprint(path: str) -> str:
    st = Path(path).stat()
    raw = "%s:%s:%s" % (path, st.st_mtime, st.st_size)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _parse_pdf(pdf_path: str) -> Tuple[str, str, Optional[str], str, str, List[str]]:
    """返回 (文本, 标题, 摘要, 标题来源, 摘要来源, 作者列表)。PyMuPDF。

    ⚠ 2026-10-01 修：原来标题只有 `元数据 or 文件名` 两个来源。
    实测真 2 页 LaTeX 论文（xelatex 产出，元数据里没有 /Title）：
        papers.title = 'paper'
    检索出处也跟着变成《paper》—— 真实标题「Cross-Encoder Re-ranking for
    Dense Retrieval…」明明就在正文第一行。科研用户从 arXiv 批量下的 PDF
    文件名是 2301.12345.pdf 之类，于是整个论文列表全是《2301.12345》。

    抽取器早就存在（skills/research/paper_summarizer.py:_extract_authors_title
    / _extract_abstract），只是没人调用 —— 典型的「写好了没通电」。
    """
    import fitz  # PyMuPDF
    doc = fitz.open(pdf_path)
    text = "\n\n".join(page.get_text() for page in doc)

    meta_title = (doc.metadata or {}).get("title")
    fields, abstract, abstract_source = {}, None, "none"
    try:
        from skills.research.paper_summarizer import (
            _extract_abstract, _extract_authors_title, _split_sections,
        )
        fields = _extract_authors_title(text) or {}
        abstract, abstract_source = _extract_abstract(text, _split_sections(text))
    except Exception:
        # 抽取器不可用不该让整篇论文索引失败 —— 退回文件名即可
        fields, abstract, abstract_source = {}, None, "none"

    if meta_title:
        title, title_source = meta_title, "pdf_meta"
    elif fields.get("title"):
        title, title_source = fields["title"], "text"
    else:
        title, title_source = Path(pdf_path).stem, "filename"
    return text, title, abstract, title_source, abstract_source, _author_list(fields)


def _author_list(fields: dict) -> List[str]:
    """把抽出来的作者串拆成消费端要的 list[str]。

    ⚠ 2026-10-01：authors 之前**根本没落地**。_extract_authors_title
    抽到了，但 _parse_pdf 的返回元组里没有它，于是 fields 里的
    authors 直接被丢在地上 —— 消费端 app/backend/library.py 一直在读
    meta_json['authors']（前端无作者时显示「（无作者信息）」），
    读到的永远是空。

    拆分只按逗号切：'A. Researcher, B. Scientist' → 2 项。
    「Smith, John, Jr.」这种后缀会被切成两项（认下这个副作用）——
    宁可多切，也不要整串塞进一个 list 元素，前端会显示成一行长文本。

    契约：入参来自 _extract_authors_title 的 authors 字段，而那个字段
    **只在含逗号时**才非空。所以这里不必再判逗号 —— 判了反而是在
    给一个没写过的契约补洞。
    """
    raw = str((fields or {}).get("authors") or "").strip()
    if not raw:
        return []
    return [p.strip() for p in raw.split(",") if p.strip()]


def index_pdf(conn, pdf_path: str, paper_id: Optional[str] = None,
              embed: bool = True, *, commit: bool = True) -> Tuple[str, int]:
    """单文件索引：解析 → 切块 → embedding → 入库。返回 (paper_id, chunk 数)。

    embed=False 时跳过 embedding，只建 FTS 全文索引。
    commit=False 时由调用方管理事务，例如全库重建。
    用于「库里 0 个向量」的情况：那时每个 chunk 走一次
    ollama `/api/embeddings`（timeout=120）纯就是白跑，而 FTS 不需要向量，
    论文一根下去就能被搜到。

    为什么是参数而不是在调用方替换 `pipeline._embed`：
    替换是**进程级**的，而本项目的后端是多线程的 FastAPI。
    另一个线程正在正常索引时，会拿到被替掉的 _embed，
    向量静默丢失。劫锁只能串行化「被抑制」的调用，
    护不住未被抑制的那些。
    """
    (text, title, abstract, title_source,
     abstract_source, authors) = _parse_pdf(pdf_path)
    pid = paper_id or hashlib.sha256((title + text[:2000]).encode()).hexdigest()[:16]
    fingerprint = _file_fingerprint(pdf_path)
    meta = {"index_hash": fingerprint,
            "title_source": title_source,
            "abstract_source": abstract_source,
            "authors": authors}

    # ⚠⚠⚠ 2026-10-07 实测 + 修：**必须数在下一行 INSERT OR REPLACE 之前。**
    #
    #   schema 里 `chunks.paper_id REFERENCES papers(id) ON DELETE CASCADE`
    #   ⇒ `INSERT OR REPLACE INTO papers` 会**先删旧行再插新行**，
    #   那一下就已经把这篇的全部 chunks 连带向量清空了。
    #   （我第一版把计数放在 `:297` 那行 `DELETE FROM chunks` 之前，
    #     实测 `掉的向量` 恒为 0 —— 账已经在更早的地方被抹掉了。）
    #
    #   而 `embeddings.chunk_id REFERENCES chunks(id) ON DELETE CASCADE`
    #   ⇒ 向量随之消失；`vecs is None`（后端没起 / `--no-embed`）时**不补回**。
    #
    #   实测（临时库 + 生产同款 `db.connect()`，实测 `PRAGMA foreign_keys=1`）：
    #       重切前 chunks=3 embeddings=3 → 重切后 chunks=5 embeddings=0
    #   真实库代价：一轮带 `--no-embed` 的抓取让「更新 35 篇」那批
    #   向量**净减 2329 条**，而日志只有一行「降级为纯全文索引」。
    #
    #   ⚠ **不能改成「embedding 不可用就别重切」** —— 那会留着指向
    #   **上一个版本文件**的正文块，检索命中的是已不存在的内容
    #   （`:270-274` 的注释正是为此）。该删的还是要删；
    #   要做的是**把丢了多少说破**，并留下可统计的痕迹。
    掉的向量 = 0
    try:
        掉的向量 = int(conn.execute(
            "SELECT COUNT(*) FROM embeddings WHERE chunk_id IN "
            "(SELECT id FROM chunks WHERE paper_id=?)", (pid,)).fetchone()[0])
    except sqlite3.Error:
        掉的向量 = 0

    # ⚠⚠ external content 形状下，`INSERT OR REPLACE INTO papers` 会因
    # `PRAGMA foreign_keys = ON` 先级联删掉该 pid 的 `chunks`；若等到后面才调
    # `fts_delete_paper(conn, pid)`，它查 `chunks` 会得到空集，留下 `chunks_fts` 幽灵行。
    # 因此必须在 `papers` 写操作（可能触发级联删除）之前先清 FTS 索引。
    fts_delete_paper(conn, pid)

    # papers 表**一直有** abstract 列，但这里的 INSERT 从来没带上过 ——
    # arXiv 之外的论文摘要恒为空。正文段落冒充摘要的必须标出来
    # （沿用 paper_summarizer 的来源标记：section / body_para / none）。
    # authors 同样：抽到了就一直没落地，消费端读的一直是空（见 _author_list）。
    conn.execute(
        "INSERT OR REPLACE INTO papers "
        "(id, title, abstract, pdf_path, source, meta_json) "
        "VALUES (?,?,?,?,?,?)",
        (pid, title, abstract, pdf_path, "manual", "{}"))
    # 标题/摘要进检索的第三条腿（`papers_fts`）。原来只有全量重建写那张表，
    # 于是**新导入的论文标题/摘要一个字都进不了索引** —— 与「重建后新的
    # 进不来」同一族失效，且没有任何东西会报它。
    upsert_paper_meta_fts(conn, pid, title, abstract)

    # ⚠ 2026-10-02 换成 chunk_by_section。
    #   原来用 chunk_text，而它按 `\n\s*\n` 切段落 —— **PDF 抽出的文本
    #   几乎没有空行**（实测 7 页 322 行的论文只有 3 个空行，还是页边距伪影），
    #   整篇于是变成 2 个「段落」：<8192 字的论文整篇一块，
    #   更大的按字符偏移硬切，实测每块跨 2~3 个小节、均长 6245 字符。
    #   后果是检索单元失真：问 "temporal drift"（只出现在 6 Limitations）
    #   命中一个 7214 字符的块，注入 prompt 的上下文约 7/8 与问题无关；
    #   并且 chunks.section 恒空 → 前端小节下拉框空、
    #   ?section= 过滤 7 个小节里 5 个报 section_missing。
    #
    #   只在这一条路换。DPR 导入与 db/indexer/incremental 仍走 chunk_text ——
    #   `db/dpr_source.py:chunk_source` 依赖它「1 篇论文恰好 1 块」的性质
    #   来保证 RAG_TOP_K=4 能给出 4 篇不同论文，动它等于动这个前提。
    chunks = chunk_by_section(text)
    if not chunks:
        # 0 块 ⇒ 这篇**搜不到**（chunks_fts 里没有它一个字）。要让这件事
        # 在库里的表示也是真的：把该 pid 的旧正文块删掉。否则「这个文件
        # 换成了扫描件」之后，库里还留着**上一个版本**的正文块，
        # 检索命中的是已经不存在的文件内容 —— 而界面照样说这篇有正文。
        # （embeddings 有 ON DELETE CASCADE，跟着 chunks 一起清。）
        # ⚠⚠ 2026-10-20：**先删索引、再删内容**。
        # external content 形状下 FTS 的正文存在 `chunks` 里 ⇒
        # 先删 chunks 再删索引 ⇒ 引擎回内容表取正文时找不到行
        # ⇒ 实测直接 `database disk image is malformed`（检索整体崩掉）。
        fts_delete_paper(conn, pid)
        conn.execute("DELETE FROM chunks WHERE paper_id=?", (pid,))
        meta["index_state"] = "no_text_layer"
        conn.execute("UPDATE papers SET meta_json=? WHERE id=?",
                     (json.dumps(meta), pid))
        if commit:
            conn.commit()
        raise NoTextLayerError(pdf_path, len(text or ""))

    conn.execute("UPDATE papers SET meta_json=? WHERE id=?",
                 (json.dumps(meta), pid))

    # embedding 不可用（ollama 没起/没拉 bge-m3）时降级为纯全文索引：
    # FTS 检索不需要向量，先让论文可被搜到，向量后续 --rebuild 补
    #
    # ⚠⚠ 2026-10-12：参考文献段**不向量化**，口径与
    # `db/arxiv_source._replace_chunks` 同一份（`core.sections.is_reference_section`，
    # 正则全匹配，真库实测认 17 种段名形态）。
    # 实测库里 104,751 个 references 块有 64,767 条**带着向量**（12.2%），
    # 换来的只是「这里引用了 [12]」这种召回噪声。
    # ⚠ 那里之所以必须改：`vecs` 是**压缩后**的列表，用 `chunks` 的下标
    #   会**错位** —— 实测真库 9,396 篇带 references 的论文里有
    #   **4,658 篇（49.6%）References 之后还有块**，后半篇全部拿到别段的向量。
    #   ⇒ 插入循环必须按 mask 判，且用**只数真被向量化块**的游标。
    from core.sections import is_reference_section
    embed_mask = [not is_reference_section(c[1]) for c in chunks]

    vecs: Optional[List[List[float]]] = None
    if not embed:
        print("  ℹ️ 跳过 embedding（embed=False），只建 FTS 全文索引")
    elif not any(embed_mask):
        # ⚠ 原来这个分支会打上面那句「跳过 embedding（embed=False）」——
        #   而 `embed=True`，**说的是假话**。全文只有参考文献的论文会走到这里。
        print("  ℹ️ 本文各小节都是参考文献段，没有可向量化的正文，跳过 embedding")
    else:
        try:
            vecs = _embed([c[2] for c, m in zip(chunks, embed_mask) if m])
        except Exception as e:
            print("  ⚠️ embedding 不可用（%s: %s），降级为纯全文索引" % (type(e).__name__, str(e)[:80]))

    # ⚠ 丢了就**说破**。原来这里只留一句「降级为纯全文索引」，
    #   读的人以为这篇从此只是没有向量，而事实是它**本来有、现在没了**。
    if 掉的向量 and vecs is None:
        print("  ⚠️⚠️ 这篇原有 %d 条向量，随重切块被 CASCADE 删掉且**不会补回**"
              "（embedding 不可用）。该篇已退出向量检索，只剩 FTS。"
              " 补回：起好嵌入后跑 scripts/papers/backfill_embeddings.py" % 掉的向量)
        meta["vector_lost_at"] = "index_pdf:no-embed-on-rechunk"
        meta["vector_lost_n"] = 掉的向量
        conn.execute("UPDATE papers SET meta_json=? WHERE id=?",
                     (json.dumps(meta, ensure_ascii=False), pid))

    # ⚠⚠ 2026-10-20：**先删索引、再删内容**（理由同上）。
    fts_delete_paper(conn, pid)
    conn.execute("DELETE FROM chunks WHERE paper_id=?", (pid,))
    _v = 0                              # ⚠ 只数**真被向量化**的块（vecs 是压缩后的）
    for i, (seq, section, ctext) in enumerate(chunks):
        cur = conn.execute(
            "INSERT INTO chunks (paper_id, seq, text, section, tokens) VALUES (?,?,?,?,?)",
            (pid, seq, ctext, section, len(ctext) // 4))
        cid = cur.lastrowid
        if vecs is not None and embed_mask[i]:
            vec = vecs[_v]
            conn.execute(
                "INSERT INTO embeddings (chunk_id, dim, vector, model) VALUES (?,?,?,?)",
                (cid, len(vec), _vec_blob(vec), EMBED_MODEL))
            _v += 1
        # ⚖⚠ 2026-10-20：写入走 `db.fts_shape.fts_insert_chunk` ——
        #   它按 `chunks_fts` 的**形状**选语句（普通 / external content），
        #   并**显式给 rowid = chunk_id**（FTS 自分配的 rowid 与 chunk_id
        #   不相等 ⇒ `WHERE rowid IN (...)` 会取回**别的块**；
        #   对齐后那条查询从「全扫索引」变成「索引查找」：0.392 → 0.020 s）。
        #   ⚠ 中文按字分段后才能被 FTS 命中 —— 分段在助手内部做（口径只有一处）。
        fts_insert_chunk(conn, cid, ctext, pid)
    if commit:
        conn.commit()
    return pid, len(chunks)


def needs_index(conn, paper_id: str, pdf_path: str) -> bool:
    row = conn.execute("SELECT meta_json FROM papers WHERE id=?", (paper_id,)).fetchone()
    if not row:
        return True
    try:
        return json.loads(row[0] or "{}").get("index_hash") != _file_fingerprint(pdf_path)
    except (OSError, json.JSONDecodeError, TypeError, ValueError, AttributeError):
        return True


def _pair_id(pdf_path: str) -> str:
    return hashlib.sha256(pdf_path.encode()).hexdigest()[:16]


def scan_and_index(papers_dir: str = "workspace/papers", db_path: Optional[str] = None,
                   embed: bool = True):
    conn = connect(current_db_path() if db_path is None else db_path)
    n_new, n_skip, n_err = 0, 0, 0
    for pdf in sorted(Path(papers_dir).rglob("*.pdf")):
        s = str(pdf)
        try:
            # 统一用路径 ID：查重（needs_index）与写入（index_pdf）必须是同一个键，
            # 否则同一文件每次都被当成新论文重复入库
            pid_pair = _pair_id(s)
            if not needs_index(conn, pid_pair, s):
                n_skip += 1
                continue
            pid, nchunks = index_pdf(conn, s, paper_id=pid_pair, embed=embed)
            n_new += 1
            print("  ✓ %s (%d chunks)" % (pdf.name, nchunks))
        except Exception as e:
            n_err += 1
            print("  ✗ %s: %s" % (pdf.name, e))
    print("完成：新增/更新 %d · 跳过 %d · 失败 %d" % (n_new, n_skip, n_err))


def rebuild(db_path: Optional[str] = None, papers_dir: str = "workspace/papers"):
    """在同一事务中重建正文索引，失败时保留原索引。"""
    pdfs = sorted(pdf for pdf in Path(papers_dir).rglob("*.pdf") if pdf.is_file())
    if not pdfs:
        raise ValueError(f"重建目录 {papers_dir} 中没有 PDF")

    db_path = str(Path(current_db_path()).absolute()) if db_path is None else db_path
    total_chunks = 0
    with closing(connect(db_path)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        if fts_is_external(conn):
            # 外部内容 FTS 必须在删除正文前清空倒排索引。
            conn.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('delete-all')")
        else:
            conn.execute("DELETE FROM chunks_fts")
        conn.execute("DELETE FROM embeddings")
        conn.execute("DELETE FROM chunks")
        for pdf in pdfs:
            path = str(pdf)
            try:
                _, chunks = index_pdf(conn, path, paper_id=_pair_id(path), commit=False)
            except Exception as exc:
                raise RuntimeError(f"无法重建 {pdf.name}：{exc}") from exc
            total_chunks += chunks
    print(f"重建完成：{len(pdfs)} 篇论文 · {total_chunks} 个正文块")


def stats(db_path: Optional[str] = None):
    conn = connect(current_db_path() if db_path is None else db_path)
    for t in ("papers", "chunks", "embeddings"):
        n = conn.execute("SELECT COUNT(*) FROM %s" % t).fetchone()[0]
        print("%s: %d" % (t, n))
    row = conn.execute("SELECT model, COUNT(*) FROM embeddings GROUP BY model").fetchall()
    for m, n in row:
        print("  embedding(%s): %d" % (m, n))

    # ⚠ `papers` 与 `chunks` 分母不同，并排打印会被读成
    #   「papers 篇被解析成了 chunks 块」。实测真库 18142 篇里只有
    #   799 篇有 chunk（4.4%）。
    # ⚠⚠ 但别把这 N 篇说成「检索召不回」—— `papers_fts` 覆盖**全部**
    #   papers（含这批），字面词照样命中；丢的是**向量/语义腿**。
    papers = conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
    parsed = conn.execute(
        "SELECT count(DISTINCT paper_id) FROM chunks").fetchone()[0]
    if papers > 0 and parsed < papers:
        print("  ⚠ 有 chunk %d/%d = %.1f%% —— 其余 %d 篇只有元数据，"
              "无向量（仍在 papers_fts 里可被字面词命中，但语义腿召不回）"
              % (parsed, papers, parsed / papers * 100, papers - parsed))
        print("  ⚠⚠「有 chunk」**不等于**「有全文」：抓取时无全文的论文也会被"
              "用摘要切块。真正的全文覆盖率看 doctor 的「有全文」那一项。")


def main():
    ap = argparse.ArgumentParser(description="论文索引管线")
    ap.add_argument("--scan", metavar="DIR", nargs="?", const="workspace/papers")
    ap.add_argument("--file", metavar="PDF")
    ap.add_argument("--rebuild", action="store_true")
    ap.add_argument("--stats", action="store_true")
    ap.add_argument("--db", help="论文库路径，默认使用 PAPERS_DB 或数据根下的 papers.db")
    args = ap.parse_args()
    db_path = current_db_path() if args.db is None else args.db

    if args.stats:
        stats(db_path)
    elif args.rebuild:
        try:
            rebuild(db_path)
        except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
            print(f"重建索引失败：{exc}", file=sys.stderr)
            sys.exit(1)
    elif args.file:
        conn = connect(db_path)
        try:
            pid, n = index_pdf(conn, args.file)
        except NoTextLayerError as e:
            # 不给它裸 traceback：命令行是给人看的，要给「为什么 + 怎么办」。
            print("✗ %s" % e, file=sys.stderr)
            sys.exit(1)
        print("已索引 %s → %d chunks (id=%s)" % (args.file, n, pid))
    elif args.scan is not None:
        scan_and_index(args.scan, db_path)
    else:
        ap.print_help()


if __name__ == "__main__":
    main()
