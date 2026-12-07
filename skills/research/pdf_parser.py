"""pdf_parser skill — 解析 PDF 提取文本。

依赖：pip install pymupdf

MVP 只做纯文本提取。tables / figures / metadata 是 P1。
"""
from __future__ import annotations

import csv
import io
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional

# ⚠⚠ 2026-10-22 补：`fitz`（PyMuPDF）是**可选依赖**（模块内懒 import）
#   ⇒ 注解里引用它时，模块作用域里**没有那个名字** ⇒ `get_type_hints()` 会炸
#   ⇒ ⇒ `TYPE_CHECKING` 块：运行期不 import（可选依赖语义不变），工具看得见。
if TYPE_CHECKING:  # pragma: no cover
    import fitz

SKILL_NAME = "pdf_parser"
SKILL_VERSION = "1.5.0"

# 切参考文献时的安全阀：切掉的比例超过它就**不切**。
#
# 方向是「宁可把文献留在证据里，也不要因为一次误判把正文删掉」——
# 删掉是**静默**的（模型只是看不到那段），留着是**可见**的
# （模型会把文献里的数字当实验数字，但人一眼能看出那是引文）。
# 实测 5 篇真实论文（`.cache/probe/probe_ref_detector_on_pdf.py`）都远不到这个比例。
_MAX_REFERENCE_CUT_RATIO = 0.7


def _has_content(block: str) -> bool:
    """这一段里有没有**实质内容**（页码标记不算）。

    ⚠ 不做这一步，「切完正文就空了」那个安全阀是**死代码**：
    每个 chunk 恒以 `f"\\n--- Page {i + 1} ---\\n"` 开头，所以
    `head`（切点之上的那部分）恒含标记行、`body` 恒非空 ⇒ 那个阀永远不触发。
    而那一条判据（`test_切完正文为空时不切且说明是误判`）当时是**绿的** ——
    它被「剔除比例过大」那条分支的文案接住了，两条不同的理由共用一句断言。
    """
    for line in block.splitlines():
        t = line.strip()
        if t and not t.startswith("--- Page "):
            return True
    return False


def _split_references(chunks: List[str], page_indices: List[int]):
    """从逐页文本里切出参考文献段。

    返回 `(body_text, references_from_page | None, note)`。
    `note` 是给 prompt 读的一句话，三种结果**措辞互不相同**，因为
    「没找到参考文献」与「找到了但没敢切」是两件事，混成一句就是在骗模型。

    为什么需要它：2026-10-04 实测 5 篇真实 arXiv 论文，References 起始页
    全部落在**第 9-10 页**，而精读链的窗口正好是 `pages: "1-10"`
    ⇒ 该窗口里被剔掉的文献占 **1.9% ~ 23.9%**（均值 **9.9%**、
    最高 11891 字符 / 23.9%，是 BERT 那篇）。

    ⚠ 口径更正两处（都是先断言后测量留下的，已按可复现的数改掉）：
      ① 此前写的「平均 13.8%、最高 24.0%」是**页级**口径算的 ——
         把「文献起始那一页」整页都算成文献，于是混进了同页正文。
         换成行级后是 1.9% ~ 23.9%，均值 9.9%。
      ② 页级口径与行级口径在这 5 篇上**差 5394 个字符**：页级多删掉的
         是真实正文（某篇单篇就多删 2544 字符，是致谢与资助声明）。
         那个 bug 是在判据造了「正文与文献同页」的 PDF 之后才暴露的。
    而拆解 prompt 要求模型判断「表格里的具体数字 / 训练配置 / 可复现性」，
    引文条目里的年份、卷号、页码、会议名与实验数字**长得一模一样**。

    判据用 `core.sections.is_reference_section`（与索引侧同一份，
    不在本文件另抄一份）。它的入参是**小节名**，所以逐行喂。
    实测它在 5/5 篇真实 PDF 上定位到正确页，与独立写的正则一致；
    已有的负控（'Reference Architecture' / 'References and Further Reading'）
    在真实文本上同样不误判。

    ⚠ 切点是**行**不是页。初版记的是页下标、丢弃 `chunks[:cut_page]`
    ⇒ **文献起始那一页整页被丢**，同页在 References 标题之上的正文（致谢、
    资助声明、附录表格）一起没了。5 篇真实 PDF 上页级口径比行级多删
    **5394 个字符**（某篇单篇就多删 2544 字符）。
    ⚠ 为什么第一版探针没抓到：那 5 篇的 References 都在页首，页级≡行级。
    是判据造了一份「正文与文献同页」的 PDF（`batch size 2048` 那条断言）
    才暴露出来的。
    """
    from core.sections import is_reference_section

    total = len("\n".join(chunks))
    cut_page = None
    cut_line = None
    for j, chunk in enumerate(chunks):
        for k, line in enumerate(chunk.splitlines()):
            s = line.strip()
            if s and is_reference_section(s):
                cut_page, cut_line = j, k
                break
        if cut_page is not None:
            break

    if cut_page is None:
        return ("\n".join(chunks), None,
                "这份文档里没有识别到独立的参考文献小节，"
                "下面的证据包含解析到的全部内容。")

    # 保留 References 标题**之上**的同一页内容
    kept = list(chunks[:cut_page])
    head = "\n".join(chunks[cut_page].splitlines()[:cut_line])
    if head.strip():
        kept.append(head)
    body = "\n".join(kept)

    ref_page = page_indices[cut_page] + 1
    removed = total - len(body)

    if not _has_content(body):
        # 切完正文就空了 ⇒ 那多半是**误判**（比如整份文档只有一页且那页就是文献表）。
        # 交一份空证据给模型比交一份含文献的证据坏得多。
        return ("\n".join(chunks), None,
                "检测到第 %d 页起像参考文献，但剔除后正文就空了，"
                "因此**没有剔除**（多半是检测误判）。下面的证据是全文，"
                "请自行留意文末的引文条目：它们不是这篇论文的数字。" % ref_page)

    if total and (removed / total) > _MAX_REFERENCE_CUT_RATIO:
        return ("\n".join(chunks), None,
                "检测到第 %d 页起像参考文献，但剔除比例达 %.0f%%，"
                "超过 %.0f%% 的安全阀，因此**没有剔除**（可能是检测误判）。"
                "下面的证据是全文，请自行留意文末的引文条目。"
                % (ref_page, 100.0 * removed / total,
                   100.0 * _MAX_REFERENCE_CUT_RATIO))

    return (body, ref_page,
            "第 %d 页起是参考文献（共 %d 字符），已从下面的正文证据里剔除。"
            "**引文里的年份 / 卷号 / 页码 / 会议名不是这篇论文的数字**，"
            "不要拿它们判断实验、配置或可复现性；"
            "③ ④ 里若需要文末的表格或附录内容，标「未获取到」。"
            % (ref_page, removed))


def _ensure_pdf(source: str, source_value: str, cache_dir: Optional[Path] = None) -> bytes:
    """把 source+source_value 转成 PDF bytes。"""
    if source == "url":
        req = urllib.request.Request(
            source_value, headers={"User-Agent": "research-assistant/1.0"}
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = resp.read()
        if cache_dir:
            cache_dir.mkdir(parents=True, exist_ok=True)
            cache_path = cache_dir / Path(source_value).name
            cache_path.write_bytes(data)
        return data
    if source == "file_path":
        return Path(source_value).read_bytes()
    if source == "base64":
        import base64
        return base64.b64decode(source_value)
    raise ValueError(f"unknown source: {source}")


def _detect_scanned(page_texts: List[str], min_chars: int = 50) -> Dict[str, Any]:
    """判断 PDF 是否为扫描件：逐页统计去空白后的字符数。

    只要有一页达到 min_chars 就认为存在文本层。
    """
    counts = [len((t or "").strip()) for t in page_texts]
    with_text = sum(1 for c in counts if c >= min_chars)
    return {
        "is_scanned": bool(counts) and with_text == 0,
        "pages_sampled": len(counts),
        "pages_with_text": with_text,
        "avg_chars_per_page": round(sum(counts) / len(counts), 1) if counts else 0.0,
        "min_chars_threshold": int(min_chars),
    }


_OCR_INSTALL_HINT = (
    "no OCR engine available; scanned PDFs cannot be parsed. Install one of:\n"
    "  macOS: brew install ocrmypdf\n"
    "  macOS: brew install tesseract && pip install pytesseract pillow\n"
    "  Linux: apt-get install ocrmypdf"
)


def _detect_ocr_engines() -> Dict[str, Any]:
    """探测可用 OCR 后端：ocrmypdf（整篇，优先）> pytesseract（逐页）> None。"""
    import shutil

    has_ocrmypdf = bool(shutil.which("ocrmypdf"))
    has_tesseract = bool(shutil.which("tesseract"))
    try:
        import pytesseract  # noqa: F401
        has_module = True
    except ImportError:
        has_module = False

    if has_ocrmypdf:
        preferred: Optional[str] = "ocrmypdf"
    elif has_tesseract and has_module:
        preferred = "pytesseract"
    else:
        preferred = None
    return {
        "ocrmypdf": has_ocrmypdf,
        "tesseract": has_tesseract,
        "pytesseract_module": has_module,
        "preferred": preferred,
    }


def _ocr_page(pdf_bytes: bytes, page_index: int, lang: str = "eng", dpi: int = 200) -> str:
    """pytesseract 逐页 OCR：fitz 渲染位图 → PIL → 识别文本（不落盘中间文件）。"""
    import io

    import fitz
    import pytesseract
    from PIL import Image

    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    try:
        pix = doc[page_index].get_pixmap(dpi=dpi)
        img = Image.open(io.BytesIO(pix.tobytes("png")))
        return pytesseract.image_to_string(img, lang=lang)
    finally:
        doc.close()


def _ocr_page_texts(
    pdf_bytes: bytes,
    page_indices: List[int],
    engines: Dict[str, Any],
    lang: str = "eng",
    dpi: int = 200,
) -> Dict[int, str]:
    """对指定页做 OCR，返回 {page_index: text}。

    引擎缺失时抛 RuntimeError（消息含安装命令），由 run() 捕获后降级为 warning。
    """
    if engines.get("preferred") != "pytesseract":
        raise RuntimeError(f"{_OCR_INSTALL_HINT}\nengine probe: {engines}")
    return {i: _ocr_page(pdf_bytes, i, lang=lang, dpi=dpi) for i in page_indices}


# ── Table Extraction ─────────────────────────────────────────────────────────

def _table_to_markdown(rows: List[List[Any]]) -> str:
    """二维表 → GitHub 风格 markdown 表格。"""
    if not rows:
        return ""
    width = max(len(r) for r in rows)
    norm = [
        list((str(c or "").replace("\n", " ").replace("|", "\\|").strip() for c in row)
             ) + [""] * (width - len(row))
        for row in rows
    ]
    header, *body = norm
    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join(["---"] * width) + " |",
    ]
    lines += ["| " + " | ".join(row) + " |" for row in body]
    return "\n".join(lines)


def _extract_tables(
    # ⚠⚠ 2026-10-22 补：`fitz`（PyMuPDF）是**可选依赖**（模块内是懒 import 的）
    #   ⇒ 注解里写 `"fitz.Document"` 时，模块作用域里**没有那个名字**
    #   ⇒ ⇒ 同样用 `TYPE_CHECKING` 声明 ⇒ 运行期不 import（可选依赖的语义不变）。
    doc: "fitz.Document",
    page_indices: List[int],
    table_format: str = "markdown",
) -> List[Dict[str, Any]]:
    """抽取选中页的表格。

    Args:
        doc: 已打开的 fitz 文档
        page_indices: 0-based 页码
        table_format: markdown | csv
    """
    if table_format not in ("markdown", "csv"):
        raise ValueError(f"unknown table_format: {table_format} (expect markdown | csv)")

    out: List[Dict[str, Any]] = []
    for i in page_indices:
        page = doc[i]
        finder = getattr(page, "find_tables", None)
        if finder is None:
            raise RuntimeError(
                "find_tables() unavailable; upgrade with: pip install -U 'pymupdf>=1.23'"
            )
        for idx, table in enumerate(finder().tables):
            rows = table.extract() or []
            item: Dict[str, Any] = {
                "page": i + 1,
                "index_on_page": idx,
                "n_rows": len(rows),
                "n_cols": len(rows[0]) if rows else 0,
                "bbox": [round(float(v), 1) for v in table.bbox],
            }
            if table_format == "csv":
                buf = io.StringIO()
                csv.writer(buf).writerows([[str(c or "") for c in row] for row in rows])
                item["csv"] = buf.getvalue()
            else:
                item["markdown"] = _table_to_markdown(rows)
            out.append(item)
    return out


# ── Image Extraction ────────────────────────────────────────────────────────────

def _default_image_dir(cache_dir: Optional[Path], source_value: str) -> Path:
    """落盘目录优先级：显式 image_out_dir > <cache_dir>/images > ./<pdf 名>_images。"""
    if cache_dir:
        return cache_dir / "images"
    stem = Path(source_value).stem or "pdf"
    return Path(f"{stem}_images")


def _extract_images(
    doc: "fitz.Document",
    page_indices: List[int],
    out_dir: Path,
    min_bytes: int = 1024,
) -> List[Dict[str, Any]]:
    """把页面内嵌位图落盘，返回 manifest。

    min_bytes 用来滤掉图标、分隔线这类碎片图。
    单个 xref 抽取失败只记 error 继续，不让整篇解析失败。
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest: List[Dict[str, Any]] = []
    for i in page_indices:
        for img in doc[i].get_images(full=True):
            xref = int(img[0])
            try:
                info = doc.extract_image(xref)
            except Exception as e:
                manifest.append({"page": i + 1, "xref": xref, "error": str(e)})
                continue
            data = info.get("image") or b""
            if len(data) < min_bytes:
                continue
            ext = str(info.get("ext") or "png")
            name = f"p{i + 1}_x{xref}.{ext}"
            (out_dir / name).write_bytes(data)
            manifest.append({
                "page": i + 1,
                "xref": xref,
                "file": name,
                "path": str((out_dir / name).resolve()),
                "ext": ext,
                "width": info.get("width"),
                "height": info.get("height"),
                "colorspace": info.get("colorspace"),
                "bytes": len(data),
            })
    return manifest


def _sniff_not_pdf(pdf_bytes: bytes, source: str = "") -> Optional[str]:
    """下载/读到的不是 PDF 时，说清楚**那是什么**。

    ⚠ 为什么这道必须放在 PyMuPDF 之前（2026-10-04 实测）
    ----------------------------------------------------
    把一张 arXiv 的限流 HTML 页面喂给 `fitz.open(stream=..., filetype="pdf")`，
    它**不报错** —— 它会当成一个 1 页、没有文本层的文档打开。
    于是下游 `_detect_scanned` 判 `is_scanned=True`，
    紧接着给出一句：

        no OCR engine available; scanned PDFs cannot be parsed.
        Install one of: macOS: brew install ocrmypdf ...

    实测那一档（`.cache/probe/probe_fulltext_failure_modes.py` 形态 ③）：
        判级 partial，原因 = 「装 OCR 引擎」，
        同时还产出了一个 `text` 字段（全是 `--- Page N ---` 空页标记）
        喂进下游 prompt。

    ⇒ 真相是「你下载到的根本不是 PDF」，而给出的原因是「这是扫描件，请装 OCR」。
      **报错指向的对象错了，比不说更糟** ——
      用户会去装一个他不需要的 OCR 引擎，而真正的问题（限流/404）还在。

    同族：`skills/research/code_reproduce.py::_friendly_git_error` 里那条
    「`git clone not-a-url` 报 does not exist，而 "does not exist"
    正是 GitHub 分支的关键词 ⇒ 排错顺序错了会说出「GitHub 返回…」，
    而对方压根不是 GitHub」。

    `source` 决定后半句给什么建议：对 url 说「arXiv 限流」是对的，
    对本地文件说同一句就是**指错了对象**（本地文件不会限流）。

    PDF 规范允许 `%PDF-` 之前有至多 1024 字节的垃圾（有的生成器会塞 BOM/元数据），
    所以不能要求它在偏移 0 —— 在前 1024 字节里找。
    """
    head = pdf_bytes[:1024]
    if b"%PDF-" in head:
        return None
    is_html = (b"<html" in head.lower()) or (b"<!doctype" in head.lower())
    kind = "HTML 页面" if is_html else "不是 PDF 的内容"

    # 预览只留一行、至多 60 字符。曾经按 200 字节截，
    # 结果一段重复的垃圾文本能把错误信息撑到四行。
    first_line = pdf_bytes[:200].split(b"\n", 1)[0]
    shown = first_line.decode("utf-8", "replace").strip()
    if len(shown) > 60:
        shown = shown[:60] + "…"
    if not shown:
        shown = "(空)"

    if source == "url" and is_html:
        why = ("常见原因：arXiv 限流或论文编号不存在时会返回 HTML 页面而不是 PDF。"
               "先在浏览器里打开这个地址，确认能下到 PDF，再重跑。")
    elif source == "url":
        why = ("这个地址返回的不是 PDF。先在浏览器里打开它看看拿到的是什么，"
               "再决定是换地址还是换来源。")
    else:
        why = ("这个文件不是 PDF（可能是网页另存、扫描图片、或选错了文件）。"
               "确认路径指向的是论文 PDF 本身。")

    return ("读取到的内容不是 PDF：%s，共 %d 字节，开头是 %r。\n"
            "**它不是扫描件 PDF，也与 OCR 无关** —— 那种情况会明确说「没有文本层」，"
            "而不是走到这里。%s" % (kind, len(pdf_bytes), shown, why))


def run(
    source: str,
    source_value: str,
    pages: str = "all",
    extract: List[str] | None = None,
    cache_dir: Optional[str] = None,
    ocr: str = "auto",
    ocr_min_chars: int = 50,
    ocr_lang: str = "eng",
    ocr_dpi: int = 200,
    table_format: str = "markdown",
    image_out_dir: Optional[str] = None,
    min_image_bytes: int = 1024,
) -> Dict[str, Any]:
    """解析 PDF。

    Args:
        source: url | file_path | base64
        source_value: 对应的 URL / 文件路径 / base64 字符串
        pages: 页码范围，如 "1-5" / "all" / "1,3,5"
        extract: 要抽取的内容，默认 ["text"]；可加 "metadata" / "tables" / "images"
        cache_dir: 缓存目录（仅 url 模式有效）
        ocr: auto | off | force
        ocr_min_chars: 单页算"有文本层"的最小非空白字符数
        ocr_lang: Tesseract 语言包
        ocr_dpi: OCR 渲染 DPI
        table_format: markdown | csv
        image_out_dir: 图片输出目录
        min_image_bytes: 最小图片字节数（过滤碎片图）
    """
    if ocr not in ("auto", "off", "force"):
        raise ValueError(f"unknown ocr mode: {ocr} (expect auto | off | force)")

    extract = extract or ["text"]
    cache_path = Path(cache_dir) if cache_dir else None

    pdf_bytes = _ensure_pdf(source, source_value, cache_path)

    # 先认「这是不是 PDF」，再交给 PyMuPDF。顺序反了会把限流页说成扫描件
    # （见 _sniff_not_pdf 的说明与实测）。
    not_pdf = _sniff_not_pdf(pdf_bytes, source=source)
    if not_pdf:
        return {"error": not_pdf, "bytes": len(pdf_bytes),
                "source": source_value, "is_pdf": False}

    try:
        import fitz  # PyMuPDF
    except ImportError:
        raise RuntimeError("pdf_parser 需要 PyMuPDF：pip install pymupdf")

    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    n_pages = len(doc)

    # 解析 pages 范围
    dropped: List[int] = []
    if pages == "all":
        page_indices = list(range(n_pages))
    else:
        page_indices = []
        for part in pages.split(","):
            part = part.strip()
            if "-" in part:
                a, b = part.split("-", 1)
                a, b = int(a) - 1, int(b) - 1
                page_indices.extend(range(a, b + 1))
            else:
                page_indices.append(int(part) - 1)
        # ⚠ 2026-10-01 修：原来这一行是
        #     page_indices = sorted(set(p for p in page_indices if 0 <= p < n_pages))
        # 越界页被**静默丢掉**。`pages="50-60"` 打在一个 10 页 PDF 上 →
        # pages_parsed=[] / text="" / **没有任何 error 或 warning**。
        #
        # 后果特别坏：调用方（paper_review 就是其中之一）拿到空的正文，
        # 而返回值里既没有错误也没有提示 —— 它会拿着这个空字符串
        # 继续往下走，生成一份「基于空正文的 review」。
        # 「请求了 50-60 页、这份 PDF 只有 10 页」是**调用方的错**，
        # 必须响亮说出来，不能悄悄换个结果。
        requested = list(page_indices)
        in_range = [p for p in requested if 0 <= p < n_pages]
        dropped = sorted(set(requested) - set(in_range))
        page_indices = sorted(set(in_range))
        if not page_indices:
            # 全部越界：没有任何可解析的页。这是失败，不是「恰好是空的」。
            doc.close()
            return {
                "error": ("请求的页码 %s 全部越界：这份 PDF 只有 %d 页"
                          "（合法范围 1-%d）。pages=%r"
                          % (dropped, n_pages, n_pages, pages)),
                "pages_total": n_pages,
                "pages_parsed": [],
                "pages_dropped": dropped,
            }

    out: Dict[str, Any] = {"pages_total": n_pages, "pages_parsed": page_indices}
    if dropped:
        out["pages_dropped"] = dropped
        out["warning"] = (
            "请求的页码中 %d 页越界已被丢弃（%s）；这份 PDF 共 %d 页。"
            "解析结果不包含那些页的内容。"
            % (len(dropped), ", ".join(str(p + 1) for p in dropped), n_pages))

    if "metadata" in extract:
        meta = doc.metadata or {}
        out["metadata"] = {k: v for k, v in meta.items() if v}

    if "text" in extract:
        # 先提取所有页的文本（用于检测），再拼装
        page_texts: Dict[int, str] = {}
        for i in page_indices:
            page = doc[i]
            page_texts[i] = page.get_text("text") or ""
        text_chunks: List[str] = []
        # 扫描版检测
        engine_report = _detect_ocr_engines()
        if ocr != "off":
            report = _detect_scanned(list(page_texts.values()), ocr_min_chars)
            report["mode"] = ocr
            report["required"] = ocr == "force" or (ocr == "auto" and report["is_scanned"])
            report["engine_report"] = engine_report
            out["ocr"] = report
            if report["required"] and engine_report["preferred"]:
                # 执行 OCR
                try:
                    ocr_texts = _ocr_page_texts(
                        pdf_bytes, page_indices, engine_report,
                        lang=ocr_lang, dpi=ocr_dpi,
                    )
                    out["ocr"]["engine"] = engine_report["preferred"]
                    out["ocr"]["ocr_pages"] = sorted(ocr_texts)
                    # 文本层 + OCR 文本合并（以 OCR 为主，填补空页）
                    final_chunks = []
                    for i in page_indices:
                        primary = page_texts[i] if page_texts[i].strip() else ocr_texts.get(i, "")
                        final_chunks.append(f"\n--- Page {i + 1} ---\n{primary}")
                    out["text"] = "\n".join(final_chunks)
                    out["text_source"] = "text+ocr"
                    text_chunks = final_chunks
                except RuntimeError as e:
                    out["warning"] = str(e)
                    out["ocr"]["engine"] = None
                    chunks = [f"\n--- Page {i + 1} ---\n{page_texts[i]}" for i in page_indices]
                    out["text"] = "\n".join(chunks)
                    out["text_source"] = "text_only"
                    text_chunks = chunks
            elif report["required"]:
                out["warning"] = f"{_OCR_INSTALL_HINT}\nengine probe: {engine_report}"
                chunks = [f"\n--- Page {i + 1} ---\n{page_texts[i]}" for i in page_indices]
                out["text"] = "\n".join(chunks)
                out["text_source"] = "text_only"
                text_chunks = chunks
            else:
                chunks = [f"\n--- Page {i + 1} ---\n{page_texts[i]}" for i in page_indices]
                out["text"] = "\n".join(chunks)
                out["text_source"] = "text_only"
                text_chunks = chunks
        else:
            chunks = [f"\n--- Page {i + 1} ---\n{page_texts[i]}" for i in page_indices]
            out["text"] = "\n".join(chunks)
            out["text_source"] = "text_only"
            text_chunks = chunks
        out["char_count"] = len(out["text"])
        # 切参考文献。所有分支（含 OCR 成功/失败、ocr=off）都走这一处 ——
        # 少一个分支就少一处「有的路切了有的路没切」，而那正是本项目反复治的那族。
        body_text, ref_page, body_note = _split_references(text_chunks, page_indices)
        out["body_text"] = body_text
        out["body_char_count"] = len(body_text)
        out["references_from_page"] = ref_page
        out["body_note"] = body_note

    if "tables" in extract:
        out["tables"] = _extract_tables(doc, page_indices, table_format)
        out["table_count"] = len(out["tables"])

    if "images" in extract:
        img_dir = Path(image_out_dir) if image_out_dir else _default_image_dir(cache_path, source_value)
        out["images"] = _extract_images(doc, page_indices, img_dir, min_image_bytes)
        out["image_count"] = len(out["images"])
        out["image_dir"] = str(img_dir.resolve())

    doc.close()
    return out


# ────────────────────────── CLI ──────────────────────────


def main():
    import argparse, json

    ap = argparse.ArgumentParser(description=f"{SKILL_NAME} (v{SKILL_VERSION})")
    ap.add_argument("--source", required=True, choices=["url", "file_path", "base64"])
    ap.add_argument("--source-value", required=True, dest="source_value",
                    help="URL / 路径 / base64 字符串")
    ap.add_argument("--pages", default="all")
    ap.add_argument("--extract", nargs="+", default=["text"],
                    choices=["text", "metadata", "tables", "images"],
                    help="可组合：text metadata tables images")
    ap.add_argument("--table-format", dest="table_format", default="markdown",
                    choices=["markdown", "csv"],
                    help="表格序列化格式（仅 extract 含 tables 时生效）")
    ap.add_argument("--image-out-dir", dest="image_out_dir", default=None,
                    help="图片输出目录（仅 extract 含 images 时生效）")
    ap.add_argument("--min-image-bytes", dest="min_image_bytes", type=int, default=1024,
                    help="最小图片字节数（过滤碎片图）")
    ap.add_argument("--cache-dir", dest="cache_dir", default=None)
    ap.add_argument("--ocr", default="auto", choices=["auto", "off", "force"],
                    help="OCR 模式：auto=检测扫描件并标记, off=关闭, force=强制")
    ap.add_argument("--ocr-min-chars", dest="ocr_min_chars", type=int, default=50,
                    help="单页最小字符数阈值（判定有文本层）")
    ap.add_argument("--ocr-lang", dest="ocr_lang", default="eng",
                    help="Tesseract 语言包，如 eng / chi_sim / eng+chi_sim")
    ap.add_argument("--ocr-dpi", dest="ocr_dpi", type=int, default=200,
                    help="OCR 渲染 DPI（200-300 最佳）")
    args = ap.parse_args()
    result = run(
        source=args.source,
        source_value=args.source_value,
        pages=args.pages,
        extract=args.extract,
        cache_dir=args.cache_dir,
        ocr=args.ocr,
        ocr_min_chars=args.ocr_min_chars,
        ocr_lang=args.ocr_lang,
        ocr_dpi=args.ocr_dpi,
        table_format=args.table_format,
        image_out_dir=args.image_out_dir,
        min_image_bytes=args.min_image_bytes,
    )
    if "text" in result:
        # text 太长时只输出前 500 字符
        text = result["text"]
        if len(text) > 500:
            result["text_preview"] = text[:500] + f"... [+{len(text)-500} more chars]"
            del result["text"]
    print(json.dumps(result, ensure_ascii=False, indent=2))


# ────────────────────────── 注册函数 ──────────────────────────

# router_registry.dispatch 用 `run_fn(**input_data)` 展开调用，所以不能把 run()
# 直接扔给 registry（多传一个 key 就 TypeError）。适配器挑认识的参数转发，
# 缺参 / 异常翻成可读 error dict。
_RUN_KEYS = (
    "source", "source_value", "pages", "extract", "cache_dir", "ocr",
    "ocr_min_chars", "ocr_lang", "ocr_dpi", "table_format", "image_out_dir",
    "min_image_bytes",
)

METADATA = {
    "description": "解析 PDF（URL / 本地路径 / base64），抽正文、元数据、表格、图片，扫描件自动走 OCR",
    "version": SKILL_VERSION,
    "inputs": {
        "source": {"type": "str", "required": True, "description": "url | file_path | base64"},
        "source_value": {"type": "str", "required": True,
                         "description": "对应的 URL / 文件路径 / base64 字符串"},
        "pages": {"type": "str", "required": False, "default": "all",
                  "description": "页码范围，如 '1-5' / 'all' / '1,3,5'"},
        "extract": {"type": "list[str] | str", "required": False, "default": ["text"],
                    "description": "要抽取的内容，可选 text / metadata / tables / images；也接受逗号分隔字符串"},
        "cache_dir": {"type": "str", "required": False, "description": "缓存目录（仅 url 模式有效）"},
        "ocr": {"type": "str", "required": False, "default": "auto",
                "description": "auto | off | force（扫描件 OCR 策略）"},
        "ocr_min_chars": {"type": "int", "required": False, "default": 50,
                          "description": "单页算『有文本层』的最小非空白字符数"},
        "ocr_lang": {"type": "str", "required": False, "default": "eng", "description": "Tesseract 语言包"},
        "ocr_dpi": {"type": "int", "required": False, "default": 200, "description": "OCR 渲染 DPI"},
        "table_format": {"type": "str", "required": False, "default": "markdown",
                         "description": "markdown | csv（extract 含 tables 时生效）"},
        "image_out_dir": {"type": "str", "required": False, "description": "图片输出目录"},
        "min_image_bytes": {"type": "int", "required": False, "default": 1024,
                            "description": "最小图片字节数（过滤图标等碎片图）"},
    },
    "outputs": {"type": "dict", "description": "解析结果 dict（text / metadata / tables / images…）；失败时含 error"},
    "notes": "需要 PyMuPDF；ocr=auto 时探测 ocrmypdf > pytesseract，都没有就跳过 OCR",
}


def _as_list(value: Any) -> Optional[List[str]]:
    """把单值 / 逗号分隔字符串规整成 list（HTTP 调用方常直接传字符串）。"""
    if value is None:
        return None
    if isinstance(value, str):
        return [v.strip() for v in value.split(",") if v.strip()]
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def _dispatch(**kwargs: Any) -> Dict[str, Any]:
    """路由适配器：转发给 run()，缺参与异常都降级成 error dict。"""
    missing = [k for k in ("source", "source_value") if not kwargs.get(k)]
    if missing:
        return {"error": f"pdf_parser 需要 {'、'.join(missing)} 参数（必填）",
                "valid_params": list(_RUN_KEYS)}
    args: Dict[str, Any] = {k: kwargs[k] for k in _RUN_KEYS if k in kwargs}
    if "extract" in kwargs:
        args["extract"] = _as_list(kwargs["extract"])
    try:
        return run(**args)
    except Exception as e:  # noqa: BLE001 —— 缺依赖/文件损坏一律降级，不让 dispatch 冒泡
        return {"error": f"pdf_parser 执行失败：{type(e).__name__}: {e}"}


def register(router):
    """注册到路由表。"""
    router.register(SKILL_NAME, _dispatch, METADATA)


if __name__ == "__main__":
    main()