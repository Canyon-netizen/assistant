#!/usr/bin/env python3
"""查「向量腿那 2 块不是 KIND_BODY 的」到底是什么。

⚖ 口径：**仓里唯一那份** `core/chunk_quality`（与探针同源 ⇒ 可对比）。
⚖ 只读打开真库（`mode=ro`）⇒ 真库一个字节不动。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))

from core.chunk_quality import classify_chunk, is_unquotable  # noqa: E402

# ⚖⚠ **第四十三轮：查询集收成唯一一份**（`scripts/probes/probe_queries.py`）
#   ⇒ ⇒ 这里这 2 条是那 15 条的**子集** ⇒ ⇒ 不许另写一份
#   ⇒ ⇒ 守卫：`tests/scripts/test_probe_queries_single_source.py`
from scripts.probes.probe_queries import LEAK_PROBE_QUERIES  # noqa: E402

# ⚠ 这两条在探针输出里可读数是 8/10 ⇒ 正好各有 2 块不是 body
QUERIES = LEAK_PROBE_QUERIES

def main() -> int:
    from indexer.search import PaperRetriever
    db = str(_ROOT / "memory_store/papers.db")
    url = os.environ.get("PAPER_EMBED_URL", "")
    r = PaperRetriever(db_path=db, embed_model="bge-m3", ollama_url=url)
    if r._embed_query("probe") is None:
        print("✗ 嵌入后端不可达")
        return 2
    for q in QUERIES:
        print(f"\n{'='*70}\n查询：{q}\n{'='*70}")
        for leg in ("vector", "fts"):
            hits = r.retrieve(q, top_k=10, legs=[leg])
            print(f"\n--- {leg} 腿：{len(hits)} 块 ---")
            for h in hits:
                text = h.get("text") or ""
                sec = h.get("section")
                k = classify_chunk(text, sec)
                if k == "body":
                    continue
                print(f"  ▸ kind={k}  len={len(text)}  不可引={is_unquotable(text, sec)}")
                print(f"    section={sec!r}")
                print(f"    text={text[:220]!r}")
                print()
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
