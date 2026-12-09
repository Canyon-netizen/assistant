#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""probe_abstract_sources.py —— 探测会议 proceedings 源的摘要可抓取性（**只读**）。

## 它是什么

2026-10-06 库里有一批 **15207 篇会议录用清单**
（`source='official_proceedings'`），实测：

    有标题 15206 · **有摘要 0** · 有 pdf_path 0 · tldr 全空

⇒ 它们在库里「看得见、检索不到、也没内容可给」。
`app/backend/library.py::_unsearchable_papers` 统计这个数，
论文库面板会显示「其中 15207 篇重建后依然搜不到」。

那个数只回答「有多少篇搜不到」，**不回答「能不能让它们可搜」**。
本脚本回答后者：**这三批的摘要到底抓不抓得到。**

## 为什么必须是「探测」而不是「直接补」

补摘要 = **写生产库**（UPDATE 15207 行的 `abstract`），
按本项目约定那是**人的决定**，不是工具该自己做的。
所以这里只做**只读探测**，把可行性、源、失败原因测清楚，
把选择权交回给人。

## 硬规则

* **只读**：一律 `file:…?mode=ro` 打开库；抓取只发 HTTP GET。
* **不写任何文件**（除非显式 `--out`）。
* 每条结果都带**证据**（抓到多少字 / 报什么错），不给结论不给依据。

## 用法

```bash
# 每源各测 3 条（默认）
python3 -m scripts.probes.probe_abstract_sources

# 每源多测一些、降低请求频率
python3 -m scripts.probes.probe_abstract_sources --per-source 10 --delay 1.5

# 换库
python3 -m scripts.probes.probe_abstract_sources --db /path/to/papers.db

# 导出 JSON 清单（供后续补摘要脚本消费）
python3 -m scripts.probes.probe_abstract_sources --out .cache/probe/abstract_sources.json
```

⚠ **不要**用 `--per-source` 调很大：三个源都是公开学术站点，
本项目对外部服务保持低频访问。
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

UA = "Mozilla/5.0 (research assistant; abstract availability probe)"

# ⚠⚠ 三源的摘要块结构**各不相同**（实测，别照抄别人的解析器）：
#   ACL   : <div class="card-body acl-abstract">…</div>
#   PMLR  : <div id="abstract" …>…</div>
#     ⚠ PMLR 页面上还有一个 `<meta name="citation_abstract_html_url">`，
#       第一版正则误去匹配它 ⇒ 抓到 0 字而**误判成「抓不到」**。
#       那是 URL 不是摘要。这类「匹配到元数据而非正文」的错误
#       症状与「源里没有」**完全一样**，必须靠字数下限区分。
#   CVPR  : 本机 TLS 被阻断（见下面的实测记录）
_PATTERNS = [
    (r'<div class="card-body acl-abstract"[^>]*>(.*?)</div>', "aclanthology"),
    (r'<div id="abstract"[^>]*>(.*?)</div>', "mlr"),
    (r'id="abstract"[^>]*>(.*?)</div>', "cvf"),
]

# 摘要字数的下限。⚠ **低于它就当没抓到** ——
#   抓到 0~80 字通常意味着匹配到了页眉/元数据，不是摘要。
MIN_ABSTRACT_CHARS = 200


def default_db_path() -> Path:
    """真实库路径（复用生产解析器，不自己拼路径）。"""
    from indexer.search import PaperRetriever
    return Path(PaperRetriever().db_path)


def _sources(conn: sqlite3.Connection) -> List[Tuple[str, str]]:
    """(域名标识, url 前缀) —— 按库里真实出现的域分组。

    ⚠⚠⚠ 2026-10-06 判据抓到的真缺陷：前缀原来取 `substr(url, 1, 28)`，
    而那三个域的**域名本身**就有 27~30 字符：

        proceedings.mlr.press        25 字符 ✓（刚好够）
        openaccess.thecvf.com       23 字符 + "https://" = **30** ✗
        aclanthology.org             17 字符 ✓

    ⇒ `openaccess.thecvf.com` 被截成 `openaccess.thecvf.co`
      （少了末尾 m），`in "cvf.com" in d` 判不出来 ⇒ 整源落进
      `unknown` 分支，而那个分支**没有摘要解析器** ⇒
      4042 篇 CVPR 论文会一条都抓不到、且**不报任何错**。

    ⇒ 取 40 字符（覆盖带路径的形式，ACL 的 `2026.acl-long.1` 前缀也够）。
      真正的判别使用解析后的主机名精确或子域匹配，不靠 URL 子串。
    """
    rows = conn.execute(
        "SELECT DISTINCT substr(url, 1, 40) FROM papers "
        "WHERE source='official_proceedings' AND url IS NOT NULL "
        "AND trim(url) <> ''")
    out = []
    for (d,) in rows:
        d = (d or "").rstrip("/")
        try:
            host = (urllib.parse.urlparse(d if "://" in d else "https://" + d).hostname or "").lower()
        except ValueError:
            host = ""
        if host == "aclanthology.org" or host.endswith(".aclanthology.org"):
            out.append(("aclanthology", d))
        elif host == "mlr.press" or host.endswith(".mlr.press"):
            out.append(("mlr", d))
        elif host == "thecvf.com" or host.endswith(".thecvf.com") or host == "cvf.com":
            out.append(("cvf", d))
        else:
            out.append(("unknown", d))
    return out


def _fetch(url: str, timeout: float) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    return urllib.request.urlopen(req, timeout=timeout).read().decode(
        "utf-8", "replace")


def _extract(html: str) -> Tuple[str, int]:
    """从页面里抽摘要。返回 (文本, 命中哪个模式名)。"""
    for pat, name in _PATTERNS:
        m = re.search(pat, html, re.S | re.I)
        if m:
            txt = re.sub(r"\s+", " ",
                         re.sub(r"<[^>]+>", " ", m.group(1))).strip()
            return txt, name
    return "", ""


def probe_one(url: str, timeout: float = 25.0) -> Dict[str, Any]:
    """探一条 URL。**任何失败都如实报，不编造**。"""
    out: Dict[str, Any] = {"url": url}
    try:
        html = _fetch(url, timeout)
    except urllib.error.URLError as e:
        reason = getattr(e, "reason", e)
        out["ok"] = False
        out["error"] = "%s: %s" % (type(e).__name__, reason)
        # ⚠⚠ 区分「TLS/证书被拦」与「源不可达」——
        #   前者是**本机环境**问题，不是「那个网站没有摘要」。
        #   把装置故障记成被测物结论，会把排查方向整个带偏。
        s = str(reason).lower()
        if "certificate" in s or "ssl" in s:
            out["failure_kind"] = "tls_blocked"
            out["note"] = ("本机 TLS 被阻断（证书不匹配/校验失败），"
                           "**不能据此说这个源没有摘要**")
        else:
            out["failure_kind"] = "unreachable"
        return out
    except Exception as e:
        out["ok"] = False
        out["error"] = "%s: %s" % (type(e).__name__, e)
        out["failure_kind"] = "other"
        return out

    txt, pattern = _extract(html)
    out["html_bytes"] = len(html)
    out["pattern"] = pattern
    out["abstract_chars"] = len(txt)
    if len(txt) >= MIN_ABSTRACT_CHARS:
        out["ok"] = True
        out["sample"] = txt[:160]
    else:
        # ⚠ 抓到但太短 ⇒ **判为没抓到**，并说明抓到的是什么。
        out["ok"] = False
        out["failure_kind"] = "no_abstract_block"
        out["note"] = ("页面能抓（%d 字节）但没匹配到摘要块，"
                       "抓到 %d 字（<%d 的下限）—— 多半是匹配到元数据/页眉"
                       "而不是摘要，**不能记成「源里没有摘要」**"
                       % (len(html), len(txt), MIN_ABSTRACT_CHARS))
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="探测会议源摘要可抓取性（只读）")
    ap.add_argument("--db", default=None)
    ap.add_argument("--per-source", type=int, default=3)
    ap.add_argument("--delay", type=float, default=1.0,
                    help="同源两条之间的间隔秒（对公开站点保持低频）")
    ap.add_argument("--timeout", type=float, default=25.0)
    ap.add_argument("--out", default=None, help="把结果写成 JSON")
    args = ap.parse_args(argv)

    db = Path(args.db) if args.db else default_db_path()
    if not db.exists():
        print("✗ 找不到库：%s" % db)
        return 1

    conn = sqlite3.connect("file:%s?mode=ro" % db, uri=True)
    try:
        conn.execute("PRAGMA query_only=ON")
        total = conn.execute(
            "SELECT COUNT(*) FROM papers WHERE source='official_proceedings'"
        ).fetchone()[0]
        print("库：%s" % db)
        print("official_proceedings 合计 %d 篇（探测每源 %d 条）\n"
              % (total, args.per_source))
        report = {"db": str(db), "total": total, "sources": {}}
        for name, prefix in _sources(conn):
            rows = [r[0] for r in conn.execute(
                "SELECT url FROM papers WHERE source='official_proceedings' "
                "AND url LIKE ? LIMIT ?", ("%" + prefix + "%", args.per_source))]
            if not rows:
                continue
            print("── %s ──" % prefix)
            results = []
            for i, u in enumerate(rows):
                if i:
                    time.sleep(args.delay)
                r = probe_one(u, args.timeout)
                if r.get("ok"):
                    print("   ✓ %s  摘要 %d 字" % (u[-46:], r["abstract_chars"]))
                else:
                    print("   ✗ %s  %s" % (u[-46:], r.get("note") or r.get("error")))
                results.append(r)
            ok = sum(1 for r in results if r.get("ok"))
            kinds = sorted({r.get("failure_kind") for r in results
                            if not r.get("ok")})
            print("   ⇒ %d/%d 可抓%s\n"
                  % (ok, len(results),
                     ("　失败类型：" + "、".join(kinds)) if kinds else ""))
            report["sources"][prefix] = {
                "name": name, "ok": ok, "probed": len(results),
                "failure_kinds": kinds, "results": results,
            }
    finally:
        conn.close()

    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print("已写：%s" % args.out)

    # 退出码：**有源抓不到就是非 0**（让脚本在 CI/流程里能当门禁用）
    any_bad = any(not all(r.get("ok") for r in v["results"])
                  for v in report["sources"].values())
    return 1 if any_bad else 0


if __name__ == "__main__":
    raise SystemExit(main())