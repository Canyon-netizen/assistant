"""单篇/少量 PDF 上传：原始字节 API + 撞库提示 + 真实入库。

为什么不用 multipart：本项目 .venv 没有 python-multipart，而为了一个上传端点
引入新运行时依赖不值得。改为：

    POST /api/papers/import?filename=x.pdf&force=0&embed=1
    body: application/pdf 原始字节

前端用 fetch(body: file) 直接发 File，浏览器会带 Content-Type。

撞库分两层：
1. 内容 sha256 台账（data_root/paper_imports.db）：同一文件重复上传不产生第二行；
2. 归一化标题索引（前 60 字符，口径与 scripts/import_zotero_pdfs.norm_title 一致）：
   抓「同一篇论文换了文件名/来源」的重复。
两层都只在 force=0 时拦截；force=1 是用户明确确认后的继续。

边界：
- 只接受 .pdf 扩展名 + %PDF- 魔数；流式限量 50MB；
- 扫描件（无文本层）显式失败，不写台账、不谎报成功；
- embedding 不可用时由 index_pdf 自身降级为纯 FTS，接口如实报告 embedded=0。
"""
from __future__ import annotations

from app.backend.config import _safe_client_error

import hashlib
import logging
import os
import re
import sqlite3
import threading
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import Depends, Query, Request

from core.paths import data_path

logger = logging.getLogger(__name__)

MAX_BYTES = 50 * 1024 * 1024
TITLE_KEY_LEN = 60
PDF_MAGIC = b"%PDF-"
MAX_TITLE_MATCHES = 5

_LOCK = threading.Lock()


class UploadError(ValueError):
    """上传请求本身不成立（扩展名/魔数/文件名/解析失败）。"""


def _safe_name(name: str) -> str:
    base = os.path.basename(str(name or "").replace("\\", "/")).strip()
    base = re.sub(r"[\x00-\x1f]", "", base)
    if not base.lower().endswith(".pdf"):
        raise UploadError("只接受 .pdf 文件")
    if len(base) > 200:
        stem = base[:-4][:190]
        base = stem + ".pdf"
    return base or "upload.pdf"


def _norm_title(title: str) -> str:
    """标题归一化：压空白 + 小写 + 前 60 字符（与 Zotero 导入脚本同口径）。"""
    return re.sub(r"\s+", " ", str(title or "").lower()).strip()[:TITLE_KEY_LEN]


def _papers_db():
    from app.backend import library
    return library.db_path()


def _title_index() -> Dict[str, List[Dict[str, str]]]:
    """归一化标题 → 已有论文。读不到库就当空索引（导入会新建库）。"""
    path = _papers_db()
    if not Path(path).is_file():
        return {}
    try:
        conn = sqlite3.connect(str(path), timeout=3)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute("SELECT id,title,source FROM papers").fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        return {}
    index: Dict[str, List[Dict[str, str]]] = {}
    for row in rows:
        key = _norm_title(row["title"])
        if not key:
            continue
        index.setdefault(key, []).append({
            "paper_id": str(row["id"]),
            "title": str(row["title"] or ""),
            "source": str(row["source"] or ""),
        })
    return index


def _ledger_path() -> Path:
    return data_path("paper_imports.db")


def _ledger(sha: str, paper_id: str = "", title: str = "") -> Optional[Dict[str, str]]:
    """查/写内容台账；paper_id 为空时只查。"""
    path = _ledger_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        conn = sqlite3.connect(str(path), timeout=5)
        try:
            conn.execute("""CREATE TABLE IF NOT EXISTS paper_imports (
                sha256 TEXT PRIMARY KEY, paper_id TEXT NOT NULL, title TEXT NOT NULL,
                imported_at REAL NOT NULL)""")
            if not paper_id:
                row = conn.execute("SELECT paper_id,title FROM paper_imports WHERE sha256=?",
                                   (sha,)).fetchone()
                return {"paper_id": row[0], "title": row[1]} if row else None
            conn.execute("INSERT INTO paper_imports VALUES(?,?,?,strftime('%s','now')) "
                         "ON CONFLICT(sha256) DO UPDATE SET paper_id=excluded.paper_id,"
                         "title=excluded.title,imported_at=excluded.imported_at",
                         (sha, paper_id, title))
            conn.commit()
            return {"paper_id": paper_id, "title": title}
        finally:
            conn.close()
    except sqlite3.Error:
        # 台账不可用不阻塞导入；但调用方会看到 warning（不谎称已记录）。
        return None if paper_id else None


def _pdf_title(path: Path, fallback: str) -> Tuple[str, str]:
    """解析一次拿到标题；解析失败直接失败（index_pdf 也会失败）。"""
    from indexer.pipeline import _parse_pdf

    try:
        parsed = _parse_pdf(str(path))
    except Exception as exc:  # noqa: BLE001 —— 加密/损坏 PDF 一律显式失败
        raise UploadError(_safe_client_error(exc)) from exc
    title = str(parsed[1] or "").strip() or Path(fallback).stem
    return title, str(parsed[0] or "")


def import_pdf_bytes(data: bytes, filename: str, force: bool = False,
                     embed: bool = True) -> Dict[str, Any]:
    """真实入库；返回 ok / duplicate / error 三种结果，不抛未分类异常。"""
    if not isinstance(data, (bytes, bytearray)) or len(data) < 5:
        raise UploadError("上传内容为空或不是 PDF")
    if not bytes(data[:5]).startswith(PDF_MAGIC):
        raise UploadError("内容不是 PDF（缺少 %PDF- 文件头）")
    if len(data) > MAX_BYTES:
        raise UploadError("文件超过 %d MB 上限" % (MAX_BYTES // 1024 // 1024))
    name = _safe_name(filename)
    sha = hashlib.sha256(bytes(data)).hexdigest()

    with _LOCK:
        known = _ledger(sha)
        if known and not force:
            return {"status": "duplicate",
                    "duplicate": {"kind": "same_file",
                                  "paper_id": known["paper_id"],
                                  "title": known["title"],
                                  "sha256": sha},
                    "note": "这个文件此前已导入过；确认要重新索引请带 force=1。"}

        import_dir = data_path("imports")
        import_dir.mkdir(parents=True, exist_ok=True)
        temp = import_dir / ("_tmp_" + uuid.uuid4().hex + ".pdf")
        temp.write_bytes(bytes(data))
        try:
            title, _text = _pdf_title(temp, name)
            matches = _title_index().get(_norm_title(title), [])
            if matches and not force:
                return {"status": "duplicate",
                        "duplicate": {"kind": "same_title",
                                      "title": title,
                                      "sha256": sha,
                                      "matches": matches[:MAX_TITLE_MATCHES],
                                      "match_count": len(matches)},
                        "note": "库里已有同题论文（可能来自其它来源）；确认仍要导入请带 force=1。"}
            final = import_dir / (sha[:12] + "-" + name)
            try:
                temp.replace(final)
            except OSError:
                final.write_bytes(bytes(data))
                try:
                    temp.unlink()
                except OSError:
                    pass
            from db import connect
            from indexer.pipeline import NoTextLayerError, index_pdf

            conn = connect(str(_papers_db()))
            try:
                paper_id, chunks = index_pdf(conn, str(final), embed=embed)
                try:
                    embedded = int(conn.execute(
                        "SELECT COUNT(*) FROM embeddings e JOIN chunks c ON c.id=e.chunk_id "
                        "WHERE c.paper_id=?", (paper_id,)).fetchone()[0])
                except sqlite3.Error:
                    embedded = 0
            finally:
                conn.close()
        except NoTextLayerError as exc:
            try:
                temp.unlink()
            except OSError:
                pass
            return {"status": "error",
                    "error": "PDF 没有可抽取的文本层（可能是扫描件），未建立可检索正文。"
                             "请先 OCR 再导入。",
                    "reason": _safe_client_error(exc)}
        except Exception:
            # 失败要留下可诊断的现场，但不要把半成品当成成功。
            try:
                if temp.exists():
                    temp.unlink()
            except OSError:
                pass
            raise

        recorded = _ledger(sha, paper_id, title)
        result = {"status": "ok", "paper_id": paper_id, "title": title,
                  "chunks": int(chunks), "embedded": embedded,
                  "source": "manual_upload", "file": final.name,
                  "forced": bool(force), "sha256": sha,
                  "embedding_state": "ok" if embedded else "none"}
        if recorded is None:
            result["warning"] = "内容台账不可用：同一文件重复上传仍会被标题检测拦下，但不保证。"
        return result


def register_paper_import_routes(app) -> None:
    """注册单篇/多文件 PDF 上传端点。

    必须早于 library.register_library_routes（贪婪详情路由），理由同 digest/synthesis。
    """
    from fastapi.responses import JSONResponse
    from starlette.concurrency import run_in_threadpool
    from app.backend.security import require_local_origin

    @app.post("/api/papers/import", dependencies=[Depends(require_local_origin)])
    async def import_paper(request: Request, filename: str = Query(""),
                           force: bool = Query(False), embed: bool = Query(True)):
        buffer = bytearray()
        async for chunk in request.stream():
            if not chunk:
                continue
            if len(buffer) + len(chunk) > MAX_BYTES:
                return JSONResponse(status_code=413, content={
                    "status": "error",
                    "error": "文件超过 %d MB 上限，未写入任何内容"
                             % (MAX_BYTES // 1024 // 1024)})
            buffer.extend(chunk)
        if not buffer:
            return {"status": "error", "error": "请求体为空"}
        try:
            result = await run_in_threadpool(import_pdf_bytes, bytes(buffer), filename,
                                            bool(force), bool(embed))
        except UploadError as exc:
            return {"status": "error", "error": _safe_client_error(exc)}
        except Exception as exc:  # noqa: BLE001 —— 导入失败不冒泡成 500
            logger.warning("PDF 导入失败: %s: %s", type(exc).__name__, exc)
            return {"status": "error",
                    "error": "导入失败，请检查 PDF 文件格式或服务日志"}
        return result
