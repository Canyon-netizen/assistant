#!/usr/bin/env python3
"""从 PDF 重新抽取全文，替换「网页阅读器熔行」那份。

## 为什么需要它（2026-10-06 实测）

`memory_store/papers/*.txt` 是**网页阅读器**（产出 `Title:` / `URL Source:` /
`Markdown Content:` 那五行水印）转出来的。它把整篇 PDF **压成超长行**：

| 抽取方式 | 2607.23792v2 行数 | 最长行 | 清洗后残留的行内断词 |
|---|---|---|---|
| 网页阅读器（现状） | 137 | **5,928** | **56** |
| PyMuPDF 直抽 PDF | **580** | **109** | **20** |

全库 836 篇里 **754 篇（90%）**最长行 > 800 字符。熔进单行的损伤
（`mod-els` / `ap-proach` / 卡在词中间的 arXiv 页戳 / 被融进句中的章节标题）
**逐行修复原理上看不见** —— `core/papertext.py` 的跨行合行与断词还原
只对那 10% 规整形态有效。

## 用法

    # 1) 只看会怎么样（默认行为，不写任何文件）
    python3 -m scripts.papers.reextract_pdfs --limit 20

    # 2) 抽到新目录，**不碰**现有 .txt（推荐先这样看）
    python3 -m scripts.papers.reextract_pdfs --limit 20 --out-dir memory_store/papers_pdf

    # 3) 全库抽到新目录
    python3 -m scripts.papers.reextract_pdfs --out-dir memory_store/papers_pdf

    # 4) 覆盖现有 .txt（**不可撤销**，先 --backup）
    python3 -m scripts.papers.reextract_pdfs --out-dir memory_store/papers --backup --apply

## 安全约定

· **默认不写盘**，除非给 `--out-dir`。
· 覆盖必须同时给 `--apply`，且默认配 `--backup`（把原文件挪成 `.txt`，
  重跑时**顺延编号**成 `.bak.2` / `.bak.3`…，**不会**因为「已存在」就跳过备份）。
· **两道闸都要过才允许替换**（见 `core.papertext.may_replace`）：
  1. 字符数闸：抽出来明显更短（掉超 `--max-shrink`，默认 15%）就拒；
  2. 保真度闸：公式 / 标题 / 表格**实质变少**就拒。
  ⚠ 只有第 1 道是不够的 —— 2026-10-06 实测：LaTeX 源版本（25,784 字符 /
    63 处公式 / 14 个标题 / 16 行表格）被 PDF 直抽版（24,985 字符 / 0 处公式）
    替换，字符只掉 **3.1%**、过得了字符闸，**公式全丢**，界面上只表现为
    「文本变短了一点」。
· 确实要拿次品换掉好货，必须显式 `--force`（跳过两道闸）。
· 每篇都过一遍 `core.papertext.clean()` 比对字符数，而不是信任抽取器。
"""

from __future__ import annotations

import argparse
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from core.papertext import clean, may_replace, next_backup_path  # noqa: E402

PAPERS = ROOT / "memory_store" / "papers"
UA = "Mozilla/5.0 (Macintosh) research-assistant/1.0 (local re-extract)"

#: `2607.23792v2` / `2510.18483v1`
ARXIV_FILE = re.compile(r"^(\d{4}\.\d{4,5}v\d+)\.txt$")
#: 正文里挖 arXiv 编号（文件名对不上时用）
ARXIV_ANY = re.compile(r"arxiv\.org/(?:abs|pdf)/(\d{4}\.\d{4,5}v?\d*)", re.I)


def _find_arxiv_id(path: Path) -> Optional[str]:
    m = ARXIV_FILE.match(path.name)
    if m:
        return m.group(1)
    head = path.read_text(encoding="utf-8", errors="replace")[:2000]
    m = ARXIV_ANY.search(head)
    return m.group(1) if m else None


def _fetch_pdf(aid: str, dest: Path, timeout: int) -> Optional[str]:
    """下载 PDF。返回 None 表示成功，字符串表示失败原因。"""
    url = f"https://arxiv.org/pdf/{aid}"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = r.read()
    except (urllib.error.URLError, urllib.error.HTTPError, OSError, TimeoutError) as e:
        return f"下载失败: {type(e).__name__} {e}"
    if not data.startswith(b"%PDF"):
        return f"不是 PDF（前 8 字节 {data[:8]!r}）"
    dest.write_bytes(data)
    return None


def _extract(pdf: Path) -> Optional[str]:
    try:
        import pymupdf  # PyMuPDF >= 1.24
    except ImportError:
        try:
            import fitz as pymupdf  # type: ignore
        except ImportError:
            return None
    try:
        doc = pymupdf.open(pdf)
    except Exception as e:                       # noqa: BLE001
        return f"打开失败: {e}"
    try:
        return "\n".join(page.get_text() for page in doc)
    finally:
        doc.close()


def _quality(raw: str) -> Dict[str, int]:
    body = clean(raw)["body"]
    inline = re.findall(r"(?<![\w-])[a-z]{1,12}-[a-z]{1,14}(?![\w-])", body)
    return {
        "chars": len(body),
        "inline_dash": len(inline),
        "max_line": max((len(l) for l in raw.split("\n")), default=0),
    }


def run(args: argparse.Namespace) -> int:
    files = sorted(PAPERS.glob("*.txt"))
    if args.limit:
        files = files[: args.limit]
    if not files:
        print("没找到抽取件", file=sys.stderr)
        return 1

    out_dir = Path(args.out_dir) if args.out_dir else None
    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)

    tmp = ROOT / ".cache" / "_pdf_tmp"
    tmp.mkdir(parents=True, exist_ok=True)

    ok = worse = skipped = 0
    deltas: List[Tuple[int, str, int, int]] = []
    written = 0

    for i, f in enumerate(files, 1):
        aid = _find_arxiv_id(f)
        if not aid:
            skipped += 1
            print(f"[{i}/{len(files)}] 跳过 {f.name}（认不出 arXiv 编号）")
            continue

        pdf = tmp / (aid + ".pdf")
        err = _fetch_pdf(aid, pdf, args.timeout)
        if err is None:
            text = _extract(pdf)
            if text is None:
                err = "没装 PyMuPDF"
            elif not text.strip():
                err = "抽出来是空的"
        if err:
            skipped += 1
            print(f"[{i}/{len(files)}] 跳过 {aid}：{err}")
            continue

        old_raw = f.read_text(encoding="utf-8", errors="replace")
        old_q = _quality(old_raw)
        new_q = _quality(text)
        ok_replace, why = may_replace(old_raw, text, args.max_shrink)
        if args.force:
            ok_replace, why = True, "--force：跳过全部闸门"
        if ok_replace:
            ok += 1
            deltas.append((new_q["inline_dash"] - old_q["inline_dash"], f.name,
                           old_q["inline_dash"], new_q["inline_dash"]))
        else:
            worse += 1
            print(f"[{i}/{len(files)}] 拒绝 {aid}：{why}"
                  f"（{old_q['chars']} → {new_q['chars']} 字符）"
                  + ("　要拿更差的换掉请显式 --force" if not args.force else ""))
            continue

        if out_dir is not None:
            dest = out_dir / f.name
            if args.apply and dest == f and args.backup:
                # ⚠ 原来这里是 `and not Path(str(f)+".bak").exists()` ⇒ **重复运行时
                #   备份被跳过**，于是「我留了备份」与磁盘上的事实相反。
                #   实测 2026-10-06：`.bak` 已存在 → 这次覆盖**不留任何备份**，
                #   25,774 字节的 LaTeX 版本被 25,054 字节的 PDF 版本顶掉且无法回退。
                next_backup_path(f, ".bak").write_bytes(f.read_bytes())
            dest.write_text(text, encoding="utf-8")
            written += 1
        time.sleep(args.delay)

    print()
    print(f"处理 {len(files)} 篇：成功 {ok} / 拒绝 {worse} / 跳过 {skipped}")
    if written:
        print(f"已写盘 {written} 个 → {out_dir}"
              + ("（--apply，覆盖原文件）" if args.apply else ""))
    else:
        print("未写盘（没给 --out-dir，或只跑了试算）")
    if deltas:
        gain = sum(d[2] - d[3] for d in deltas)
        print(f"行内断词残留合计 {sum(d[2] for d in deltas)} → {sum(d[3] for d in deltas)}"
              f"（净减 {gain}）")
        deltas.sort()
        print("改善最多的 10 篇：")
        for d, name, o, n in deltas[:10]:
            print(f"   {name:<28} {o:>4} → {n:<4}")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="从 PDF 重新抽取全文（默认不写盘）")
    ap.add_argument("--out-dir", help="写到这个目录；不给就只试算不写")
    ap.add_argument("--apply", action="store_true", help="允许覆盖同名 .txt")
    ap.add_argument("--backup", action="store_true",
                    help="覆盖前把原文件另存为 .txt.bak")
    ap.add_argument("--limit", type=int, default=0, help="只处理前 N 篇")
    ap.add_argument("--timeout", type=int, default=30, help="单篇下载超时秒")
    ap.add_argument("--delay", type=float, default=1.0, help="每篇之间的间隔秒")
    ap.add_argument("--max-shrink", type=float, default=0.15,
                    help="字符数掉超过这个比例就拒绝替换（默认 15%%）")
    ap.add_argument("--force", action="store_true",
                    help="跳过字符数闸与保真度闸，明知会变差也换（默认不换）")
    a = ap.parse_args(argv)
    if a.apply and not a.out_dir:
        ap.error("--apply 必须配 --out-dir")
    if a.apply and not a.backup:
        print("⚠ 没有 --backup：--apply 会直接覆盖原文件且不留备份")
    return run(a)


if __name__ == "__main__":
    raise SystemExit(main())
