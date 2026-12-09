#!/usr/bin/env python3
"""把 `~/Zotero/storage` 里的 PDF 接进论文库。

**为什么不能直接调 `index_pdf`**：它对 papers 表用 `INSERT OR REPLACE`，
Zotero 里有 **2 篇已经由官方 proceedings 入库**（`acl:radevski-etal-2026-compositional`、
`pmlr:taimeskhanov26a`），直接灌会把它们的 `meta_json` 整个换成
`{} + index_*`，`venue_status` / `published` / `doi` **全丢**。
⇒ 已入库的走「只补正文块 + pdf_path」，不进 papers 表。

**为什么标题匹配要「首 60 字符归一化」而不是精确相等**：官方源入库的标题
来自 BibTeX / PMLR 元数据，Zotero 的来自 PDF，两者常有全角半角、冒号后空格、
`et al.` 之类的差异；精确匹配会把同一篇判成两篇。

用法：
    .venv/bin/python -B -m scripts.papers.import_zotero_pdfs --dry-run
    .venv/bin/python -B -m scripts.papers.import_zotero_pdfs
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import re
import sqlite3
import sys
from typing import Dict, List, Optional, Tuple

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from indexer import pipeline  # noqa: E402
from db.fts_shape import fts_insert_chunk, fts_delete_paper  # noqa: E402

DB_PATH = "memory_store/papers.db"

#: 标题归一化后取这么长做匹配键。官方源与 PDF 抽出的标题差异通常在前段。
MATCH_KEY_LEN = 60


def norm_title(t: Optional[str]) -> str:
    """标题归一化：压空白 + 小写。与库内建索引键口径一致。"""
    return re.sub(r"\s+", " ", (t or "").lower()).strip()[:MATCH_KEY_LEN]


def build_index(con: sqlite3.Connection) -> Dict[str, List[str]]:
    """归一化标题 → 已有 paper id 列表。

    ⚠ 一个标题可能对应多条记录（不同来源重复入库），所以值是**列表**：
    撞上多个时本脚本不猜，全部报告出来交人工判。
    """
    idx: Dict[str, List[str]] = {}
    for pid, title in con.execute("SELECT id, title FROM papers"):
        k = norm_title(title)
        if k:
            idx.setdefault(k, []).append(pid)
    return idx


def find_existing(index: Dict[str, List[str]], title: str) -> List[str]:
    """精确键命中；再退一档：库里标题的前 MATCH_KEY_LEN 也命中。"""
    hits = list(index.get(norm_title(title), []))
    if hits:
        return hits
    # 退化匹配：PDF 抽出的标题可能更长（截断），库里那条更短
    for k, pids in index.items():
        if k and (norm_title(title).startswith(k) or k.startswith(norm_title(title))):
            for pid in pids:
                if pid not in hits:
                    hits.append(pid)
    return hits


def _merge_meta(con: sqlite3.Connection, pid: str, incoming: dict) -> set:
    """把解析出的字段并进**已有** meta_json，返回实际新增的键。

    已有键**一律不覆盖** —— `venue_status` 是查了 18131 篇才写出来的，
    不能被一次 PDF 解析的副产品抹掉。
    """
    try:
        cur = json.loads(con.execute(
            "SELECT meta_json FROM papers WHERE id=?", (pid,)).fetchone()[0] or "{}")
    except (TypeError, json.JSONDecodeError):
        cur = {}
    added = set()
    for k, v in incoming.items():
        if k not in cur and v not in (None, "", [], {}):
            cur[k] = v
            added.add(k)
    con.execute("UPDATE papers SET meta_json=? WHERE id=?", (
        json.dumps(cur, ensure_ascii=False), pid))
    return added


def _index_chunks_only(con: sqlite3.Connection, pid: str, text: str,
                       pdf_path: str) -> Tuple[int, Optional[str]]:
    """给**已有**论文补正文块：只动 chunks / chunks_fts / embeddings，不动 papers 身份列。"""
    chunks = pipeline.chunk_by_section(text)
    if not chunks:
        # ⚠⚠ 2026-10-20：**先删索引、再删内容**（external content 形状下
        # 反序 ⇒ `database disk image is malformed`）。
        fts_delete_paper(con, pid)
        con.execute("DELETE FROM chunks WHERE paper_id=?", (pid,))
        return 0, "no_text_layer"

    # ⚠⚠ 2026-10-20：**先删索引、再删内容**（理由同上）。
    fts_delete_paper(con, pid)
    con.execute("DELETE FROM chunks WHERE paper_id=?", (pid,))
    # ⚠ chunk 形状与写入口径必须与 `indexer/pipeline.index_pdf` **完全一致**：
    #   `chunk_by_section` 返回 `(seq, section, text)` 三元组（不是 dict），
    #   且 FTS 入库前要过 `cjk_segment`（中文按字分段才能被 FTS 命中）。
    #   口径不一致**不会报错**，只是补出来的块在检索侧行为与新建的不同。
    for seq, section, ctext in chunks:
        cur = con.execute(
            "INSERT INTO chunks (paper_id,seq,text,section,tokens) VALUES (?,?,?,?,?)",
            (pid, seq, ctext, section, len(ctext) // 4))
        cid = cur.lastrowid
        # ⚖⚠ 2026-10-20：写入走 `db.fts_shape.fts_insert_chunk` ——
        #   按 `chunks_fts` 的**形状**选语句，并显式给 rowid = chunk_id。
        fts_insert_chunk(con, cid, ctext, pid)
    con.execute("UPDATE papers SET pdf_path=? WHERE id=?", (pdf_path, pid))
    return len(chunks), None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="只解析和匹配，不写库")
    ap.add_argument("--db", default=DB_PATH)
    ap.add_argument("--glob", default=os.path.expanduser("~/Zotero/storage/*/*.pdf"))
    args = ap.parse_args()

    pdfs = sorted(glob.glob(args.glob))
    if not pdfs:
        print(f"没找到 PDF（glob={args.glob}）")
        return 1

    con = sqlite3.connect(args.db)
    con.row_factory = sqlite3.Row
    index = build_index(con)

    print(f"PDF {len(pdfs)} 篇；库内论文 {index and len(index)} 个归一化标题\n")
    stat = {"new": 0, "enriched": 0, "dup_key": 0, "no_text": 0, "err": 0}

    for pdf in pdfs:
        name = os.path.basename(pdf)
        try:
            (text, title, abstract, tsrc, asrc, authors) = pipeline._parse_pdf(pdf)
        except pipeline.NoTextLayerError as e:
            print(f"✗ 无正文层  {name[:56]}  ({e})")
            stat["no_text"] += 1
            continue
        except Exception as e:
            print(f"✗ 解析失败  {name[:56]}  ({type(e).__name__}: {e})")
            stat["err"] += 1
            continue

        hits = find_existing(index, title)

        if len(hits) > 1:
            print(f"⚠ 标题撞多库  {name[:40]} → {hits}  （不猜，交人工）")
            stat["dup_key"] += 1
            continue

        if len(hits) == 1:
            pid = hits[0]
            if args.dry_run:
                print(f"· 已入库[{pid}]  {title[:48]}  {len(text)} 字")
                stat["enriched"] += 1
                continue
            n, err = _index_chunks_only(con, pid, text, pdf)
            added = _merge_meta(con, pid, {
                "index_hash": pipeline._file_fingerprint(pdf),
                "title_source": tsrc, "abstract_source": asrc,
                "authors": authors, "indexed_from_zotero": True,
            })
            con.commit()
            if err:
                print(f"✗ 无正文层  {title[:48]}  → 已清旧块（{err}）")
                stat["no_text"] += 1
            else:
                print(f"✓ 补正文    {title[:48]}  {n} 块  新增键 {sorted(added) or '无'}")
                stat["enriched"] += 1
            continue

        # 新论文：走标准管线
        if args.dry_run:
            pid = hashlib.sha256((title + text[:2000]).encode()).hexdigest()[:16]
            print(f"+ 新入库    {title[:48]}  {len(text)} 字  → id {pid}")
            stat["new"] += 1
            continue
        pid, n = pipeline.index_pdf(con, pdf, embed=False)
        con.commit()
        print(f"✓ 新入库    {title[:48]}  {n} 块  id {pid}")
        stat["new"] += 1

    print(f"\n{'[试运行] ' if args.dry_run else ''}合计: "
          f"新入库 {stat['new']} / 补正文 {stat['enriched']} / "
          f"撞多库 {stat['dup_key']} / 无正文 {stat['no_text']} / 失败 {stat['err']}")
    con.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
