#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""backfill_abstracts.py —— 从会议 proceedings 源补 `papers.abstract`（**默认 dry-run**）。

## 背景

真库里有一批会议录用清单（`source='official_proceedings'`），
2026-10-06 实测 **15207 篇**：

    有标题 15206 · **有摘要 0** · 有 pdf_path 0 · tldr 全空 · url 15207（100%）

它们在库里「看得见、检索不到、也没内容可给」
（`app/backend/library.py::_unsearchable_papers` 统计这个数）。

`scripts/probes/probe_abstract_sources.py`（只读探测）已实测三条路径：

| 源 | 篇数 | 实测 |
|---|---|---|
| aclanthology.org | 4613 | ✓ |
| proceedings.mlr.press | 6552 | ✓ |
| openaccess.thecvf.com | 4042 | ✗ 本机 TLS 被阻断 |

## ⚠⚠ 这个脚本**默认不写库**

`--apply` 是**唯一**能写库的开关，且必须显式给出。
理由：本项目对真库的约定是「写入生产库是**人的决定**」，
而「探测可行」与「现在就跑」是**两件事**。

⇒ 三层保护：
  1. 不给 `--apply` ⇒ 只读，`mode=ro` + `query_only`
  2. 给了 `--apply` ⇒ 仍先**备份**（`--backup-dir`，默认 `.runtime/_mutbak`）
  3. 每 `WRITE_BATCH`(200) 行**提交一次**，中途被打断时已写的部分
     仍在库里，配合 `--skip-filled` 可以直接续跑

⚠⚠⚠ **长跑批必须用能托管后台进程的方式启动**（本运行时的
`run_in_background`），不要用 shell 的 `nohup … &` ——
后者会随启动它的那次 Bash 调用结束而被回收：第一次全量跑批就是这么
**静默死掉的**（日志只有表头一行、库里 0/6552、**没有任何报错**）。

## 抓取礼仪

三个源都是公开学术站点。本脚本：

* 默认**单线程**；`--concurrency N` 显式提高
* 默认每条之间 `--delay 0.6s`
* 尊重 `Retry-After`（429/503 时退避）
* **不重试 4xx**（除 429）：404/403 重试只是浪费对方带宽

## 用法

```bash
# 1) 先看会改什么（默认 dry-run，不写任何东西）
python3 -m scripts.papers.backfill_abstracts --limit 20

# 2) 试写 5 条（仍会先备份）
python3 -m scripts.papers.backfill_abstracts --limit 5 --apply

# 3) 跑 ACL 全部（4613 篇，路径已实测验证）
python3 -m scripts.papers.backfill_abstracts --source aclanthology --apply

# 4) 跳过已有摘要的（补完一轮后用）
python3 -m scripts.papers.backfill_abstracts --source mlr --skip-filled --apply

# 回滚（⚠⚠ **不许**用 `cp 备份 库` —— 那条退不回去：
#   旧的 `-wal` 会被重放到新主库上 ⇒ 数据还是坏的）
# python3 -m db.backup --restore .runtime/_mutbak/papers.db.bak-<stamp> memory_store/papers.db
```

⚠ 跑完 `--apply` 后**还要重建 `papers_fts`**（`python3 -m scripts.papers.rebuild_meta_fts`），
否则新摘要进不了标题/摘要那条腿 —— 那条腿是标题/摘要的索引，
不改它，检索照样看不到。
"""
from __future__ import annotations

import argparse
import json
import re
import socket
import sqlite3
import ssl
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# ⚠ 三源的摘要块结构**各不相同**（实测，见 probe 脚本的同款注释）
_PATTERNS: List[Tuple[str, str]] = [
    (r'<div class="card-body acl-abstract"[^>]*>(.*?)</div>', "aclanthology"),
    (r'<div id="abstract"[^>]*>(.*?)</div>', "mlr"),
    (r'id="abstract"[^>]*>(.*?)</div>', "cvf"),
]
MIN_ABSTRACT_CHARS = 200
# ⚠ 写库分批提交的批大小。⚠ 第一版是「全攒完一次 commit」，
#   而 docstring 写着「每条更新**逐条 commit**」——那句话当时是**假的**，
#   真被撞上时（第一次全量跑批被运行时回收）库里 0/6552 且日志无任何报错。
#   ⇒ 改成小批提交，中断时已写的部分仍在库里，配合 `--skip-filled` 可续跑。
WRITE_BATCH = 200
UA = "Mozilla/5.0 (research assistant; abstract backfill)"

# 域名 → (源标识, url 前缀片段)
_SOURCES = {
    "aclanthology": "aclanthology.org",
    "mlr": "mlr.press",
    "cvf": "cvf.com",
}


def default_db_path() -> Path:
    from indexer.search import PaperRetriever
    return Path(PaperRetriever().db_path)


# ⚠⚠⚠ 标签词在**独立的标题元素**里，不是正文第一个词。
#
# 实测（2026-10-06，`curl --resolve` 绕开本机网关后拿到真页面，
# 抽样 15 篇 ACL，跨 2019–2026 多个年份）：
#
#     <div class="card-body acl-abstract">
#       <h5 class=card-title>Abstract</h5><span>真正的摘要……</span>
#     </div>
#
# ⚠ **结构移除目前没有修掉任何真实观测到的缺陷**：13/13 有摘要的样本里
#   「标签后面」全是**大写句首**，而下面 `_is_label_word` 的兜底启发式
#   对大写句首同样会剥 ⇒ **两条路径在实测数据上结果完全一致**。
#   所以这一层是给**未能验证的 CVF**（本机 TLS 被阻断）买的保险，
#   不是修了一个已知 bug —— 别把它读成后者。
#
# ⚠ 保留它的理由是**代价不对称**：猜错的后果是**削掉真正文的头几个词**
#   （生产库内容损坏，且 `len >= MIN_ABSTRACT_CHARS` 抓不到），
#   而按结构摘标签元素的代价约等于零。
#
# ⚠ 判据在 `tests/benchmarks/test_backfill_abstracts.py::
#   test_structural_removal_does_not_depend_on_next_letter_case`，
#   那条是**稳健性**判据（合成夹具），并**不是**实测形态 ——
#   实测形态里两条路径本来就一致，所以**只有它能区分这两条路径**。
_LABEL_EL = re.compile(r"<h[1-6][^>]*>\s*abstract\s*</h[1-6]\s*>", re.I)


def _is_label_word(txt: str) -> bool:
    """**兜底**：开头那个 ``Abstract`` 是不是页面的标签词、而不是正文第一个词。

    ⚠⚠⚠ 只在 `_LABEL_EL` 摘不到东西时才轮到它。实测 ACL 样本上两条路径
      结果一致，所以这个函数**不是**当前 ACL 数据的关键路径。

    判据只有一条：**标签词后面紧跟的必须是一个句子的开头**。
    裸文本标签形态是 ``Abstract`` 后接内容首句（大写开头），
    正文形态是 ``Abstract reasoning…``（小写词紧跟）。
    ⚠ 判不准就**不剥** —— 留一个多余的 "Abstract" 只是不好看，
      削掉真词是内容损坏。
    """
    m = re.match(r"^abstract\b[\s:.]*", txt, flags=re.I)
    if not m:
        return False
    rest = txt[m.end():].lstrip()
    if not rest:
        return False
    # 标签后接的是**新句** ⇒ 标签词；接的是普通小写词 ⇒ 正文的一部分
    return rest[0].isupper()


def _extract(html: str) -> str:
    for pat, _name in _PATTERNS:
        m = re.search(pat, html, re.S | re.I)
        if m:
            raw = m.group(1)
            # ① 先按结构摘掉标签元素（真实 ACL 页面走这条）
            stripped_el = _LABEL_EL.sub("", raw)
            if stripped_el != raw:
                raw = stripped_el
            txt = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", raw)).strip()
            if len(txt) < MIN_ABSTRACT_CHARS:
                continue
            # ② 兜底：没有标签元素的形态才走文本启发式
            if _is_label_word(txt):
                txt = re.sub(r"^\s*abstract\b[\s:.]*", "", txt,
                             count=1, flags=re.I).strip()
            return txt
    return ""


# ⚠⚠⚠ 本机实测（2026-10-06）：**IPv6 路由是坏的**，三个源全部
#   `v6 → 000`、`v4 → 200`（curl -4/-6 各测 3 次）。
#   而 `getaddrinfo` 把 **IPv6 排在前面**（CVF 实测顺序
#   `['2406:cb42:0:2017::2', '20.127.184.81']`）。
#
# ⚠ 为什么 urllib **不会**自动回退到 IPv4：`socket.create_connection`
#   只在**建连**失败时才试下一个地址，而这里 **TCP 连上了、是 TLS 握手炸**
#   （`UNEXPECTED_EOF_WHILE_READING`）——失败发生在 create_connection
#   **返回之后**，回退逻辑根本没机会跑。
#   ⇒ 同一台机上 PMLR/ACL 能抓、CVF 抓不到，**不是站点差异，是排序运气**。
#
# ⇒ 下面是「自适应开关」：一旦真的撞上 TLS 层失败就**永久切到 IPv4**，
#   并把那一条**原样重试**。仅在 `--no-prefer-ipv4` 下才可能触发。
#   ⚠ **默认是直接开 IPv4**（`--prefer-ipv4` 默认 True）：
#     IPv6 坏是**已实测确认**的事实（不是猜测），让程序每次靠失败去
#     发现已知事实，等于每轮白跑一条请求。
#     保留自适应是为了 IPv6 正常、IPv4 反而不通的机器。
_PREFER_IPV4 = False
_orig_getaddrinfo = socket.getaddrinfo


def _getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    res = _orig_getaddrinfo(host, port, family, type, proto, flags)
    if _PREFER_IPV4:
        v4 = [r for r in res if r[0] == socket.AF_INET]
        if v4:
            return v4
    return res


def install_ipv4_preference() -> None:
    global _PREFER_IPV4
    _PREFER_IPV4 = True
    socket.getaddrinfo = _getaddrinfo


def ipv4_preference_on() -> bool:
    return _PREFER_IPV4


def _attempt_fetch(url: str, timeout: float) -> Tuple[str, str]:
    """抓一次。⚠ 单独拆出来是为了让「切 IPv4 后重试」能**原样再来一遍**，
    而不是在外层的重试计数里绕（绕法在 ``retries=0`` 时根本不成立）。"""
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    html = urllib.request.urlopen(req, timeout=timeout).read().decode(
        "utf-8", "replace")
    txt = _extract(html)
    return (txt, "") if txt else ("", "no_abstract_block")


def fetch_abstract(url: str, timeout: float, retries: int) -> Tuple[str, str]:
    """返回 ``(abstract, failure_kind)``；成功时 failure_kind 为空串。

    ⚠⚠ 「本机环境被拦」与「这个源没摘要」是**两件事**，必须分开：
      记混了会让用户去换源、甚至以为那些论文没摘要。
    """
    last = "unknown"
    for attempt in range(retries + 1):
        try:
            return _attempt_fetch(url, timeout)
        except urllib.error.HTTPError as e:
            if e.code == 429:
                wait = float(e.headers.get("Retry-After") or (5 * (attempt + 1)))
                last = "rate_limited"
                if attempt < retries:
                    time.sleep(min(wait, 60))
                    continue
                break
            # ⚠ 4xx（除 429）重试只是浪费对方带宽
            return "", "http_%d" % e.code
        except urllib.error.URLError as e:
            reason = str(getattr(e, "reason", e)).lower()
            tls_bad = ("certificate" in reason or "ssl" in reason
                       or "unexpected_eof" in reason)
            last = ("tls_blocked" if tls_bad else "unreachable")
            # ⚠⚠⚠ 自适应切 IPv4 并**原样重试一次**。
            #   ⚠ 第一版写成 `continue`，而循环是 `for attempt in range(retries+1)`
            #     —— `retries=0` 时只有一次迭代，`continue` 直接跳出循环，
            #     于是「不吃重试配额」**根本没实现**，判据立刻抓到了。
            #   ⇒ 改成**内层显式重试**：不碰外层的 attempt 计数。
            if tls_bad and not _PREFER_IPV4:
                install_ipv4_preference()
                print("   ⚠ TLS 层失败，已切 IPv4 并重试（本机 IPv6 路由不通）",
                      flush=True)
                try:
                    return _attempt_fetch(url, timeout)
                except urllib.error.HTTPError as e2:
                    return "", "http_%d" % e2.code
                except urllib.error.URLError:
                    pass          # 切了还不行 ⇒ 按下面的原逻辑走
                except Exception as e2:
                    return "", type(e2).__name__
            if attempt < retries and last == "unreachable":
                time.sleep(1.5 * (attempt + 1))
                continue
            break
        except Exception as e:
            last = type(e).__name__
            break
    return "", last


class _RateLimiter:
    """按 ``--delay`` 给**所有 worker 共享**的请求起始节流。

    ⚠⚠⚠ 第一版写的是 ``if args.concurrency <= 1 and args.delay: sleep(delay)``
      ⇒ **``--delay`` 在并发模式下静默失效**。而 docstring 写着
      「默认每条之间 ``--delay 0.6s``」、``--help`` 写着「间隔」——
      于是读文档的人以为 4 个 worker 之间还有 0.6s 间隔，
      实际是 **4 个 worker 不间断地打公开站点**。

    ⚠ 这不是文档瑕疵，是**行为与承诺相反**：礼貌参数在最需要的场景
      （并发抓全量）里正好不起作用。

    实现是「预约下一个可用时刻」：拿锁只做算术，**不持锁 sleep**。

    ⚠⚠⚠ 别把「不持锁 sleep」读成一条必要的护栏：我为此做过变异台
      （把 sleep 挪进 ``with self._lock`` 里），**判据一条都没红** ——
      两种写法的**请求起始时刻完全相同**（都是每 delay 一个），
      节流效果等价。所以保留「锁外睡」是**写法更常见**，不是它更正确。
      ⚠ 曾经在这段注释里写「否则会退化成串行」，那句话**不成立，已删** ——
        注释里归功给某条写法的话，同样要用变异台验过才留。
    """

    def __init__(self, delay: float):
        self._delay = max(float(delay or 0.0), 0.0)
        self._lock = threading.Lock()
        self._next_at = 0.0

    @property
    def delay(self) -> float:
        return self._delay

    def wait(self) -> None:
        if self._delay <= 0:
            return
        with self._lock:
            now = time.monotonic()
            start = now if now > self._next_at else self._next_at
            self._next_at = start + self._delay
        gap = start - now
        if gap > 0:
            time.sleep(gap)


def _pick_rows(conn: sqlite3.Connection, source: Optional[str],
               skip_filled: bool, limit: Optional[int]
               ) -> List[Tuple[str, str]]:
    where = ["source='official_proceedings'",
             "url IS NOT NULL", "trim(url) <> ''"]
    params: List[Any] = []
    if source:
        # ⚠ 必须**参数化**：`"url LIKE '%%%s%%'" % frag` 那种写法
        #   在没有引号时会被 SQLite 当成语法（实测直接
        #   `near "%": syntax error`），而加引号就变成字符串拼接 ——
        #   参数化才是唯一两种毛病都躲开的写法。
        where.append("url LIKE ?")
        params.append("%" + _SOURCES.get(source, source) + "%")
    if skip_filled:
        where.append("COALESCE(TRIM(abstract), '') = ''")
    sql = ("SELECT id, url FROM papers WHERE " + " AND ".join(where) +
           " ORDER BY id")
    if limit:
        sql += " LIMIT %d" % int(limit)     # LIMIT 只能内联整数，安全
    return [(r[0], r[1]) for r in conn.execute(sql, params)]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="从会议源补 papers.abstract（默认 dry-run，不写库）")
    ap.add_argument("--db", default=None)
    ap.add_argument("--source", choices=sorted(_SOURCES) + ["all"], default="all")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--skip-filled", action="store_true",
                    help="跳过已经有摘要的（补完一轮后用）")
    ap.add_argument("--apply", action="store_true",
                    help="⚠ 显式写库。**不给这个开关就只读。**")
    ap.add_argument("--concurrency", type=int, default=1,
                    help="⚠ 对公开站点保持低频；调高请自担被限流的代价")
    ap.add_argument("--delay", type=float, default=0.6)
    ap.add_argument("--timeout", type=float, default=25.0)
    ap.add_argument("--retries", type=int, default=2)
    ap.add_argument("--backup-dir", default=".runtime/_mutbak")
    ap.add_argument("--out", default=None, help="把逐条结果写成 JSONL")
    ap.add_argument("--prefer-ipv4", action=argparse.BooleanOptionalAction,
                default=True,
                help="走 IPv4（默认开）。⚠ 本机实测 IPv6 路由不通"
                     "（三源 v6 全 000 / v4 全 200），所以**默认就是 IPv4**，"
                     "而不是靠第一次失败去发现它——第一条请求不该白跑一轮。"
                     "需要自动发现时用 --no-prefer-ipv4。")
    args = ap.parse_args(argv)
    if args.prefer_ipv4:
        install_ipv4_preference()

    db = Path(args.db) if args.db else default_db_path()
    if not db.exists():
        print("✗ 找不到库：%s" % db)
        return 1

    # ── 1) 先选行（只读连接，即便 --apply 也是先看清单）──
    ro = sqlite3.connect("file:%s?mode=ro" % db, uri=True)
    try:
        ro.execute("PRAGMA query_only=ON")
        rows = _pick_rows(ro, None if args.source == "all" else args.source,
                          args.skip_filled, args.limit)
    finally:
        ro.close()

    total = len(rows)
    print("库：%s" % db)
    print("待处理 %d 条（源=%s%s%s）"
          % (total, args.source,
             " · 跳过已有摘要" if args.skip_filled else "",
             " · 并发 %d · 间隔 %.1fs" % (args.concurrency, args.delay)
             if args.concurrency > 1 or args.delay else ""))
    if not total:
        print("没有待处理的行 ✓")
        return 0

    if not args.apply:
        print("\n⚠ **dry-run：不写库。** 加 --apply 才会真的写。\n")

    # ── 2) 抓取 ──
    done: List[Dict[str, Any]] = []
    stats: Dict[str, int] = {}
    t0 = time.time()

    # ⚠ 节流器**必须**在两种模式下都用：第一版只在 `concurrency <= 1`
    #   时 sleep，而那正是全量抓取最需要限速的场景。
    limiter = _RateLimiter(args.delay)

    def work(item):
        pid, url = item
        limiter.wait()
        txt, kind = fetch_abstract(url, args.timeout, args.retries)
        return {"paper_id": pid, "url": url, "chars": len(txt),
                "ok": bool(txt), "failure_kind": kind, "abstract": txt}

    def _tick(n: int, ok: int) -> None:
        """抓取阶段进度。⚠ 全量 6552 条要跑一小时以上，
        没有进度就只能对着一个不动的日志猜它是死了还是在跑。

        ⚠⚠⚠ 必须**分开报成功与失败**（2026-10-06 修）。
          第一版只打 ``抓取 n/total``，而 ``n`` 数的是**完成数**
          （成功 + 失败都算）⇒ 网络断掉时它照样稳定爬到 4608/4608，
          **看起来像在正常推进**。
          实测就是被这一行骗了：ACL 那轮 4608 条里只成功 4270，
          而「0.4 条/秒」被读成了「慢但在成功」。

          ⚠ 这属于「没做」与「做了是 0」在输出上同形那一族：
            失败必须长得和成功不一样。
        """
        if n % 100 == 0 or n == total:
            el = time.time() - t0
            bad = n - ok
            print("   抓取 %d/%d · 成功 %d · 失败 %d · %.0fs · %.1f 条/秒"
                  % (n, total, ok, bad, el, n / max(el, 0.001)), flush=True)

    results: List[Dict[str, Any]] = []
    if args.concurrency > 1:
        with ThreadPoolExecutor(max_workers=args.concurrency) as ex:
            futures = [ex.submit(work, r) for r in rows]
            for fut in as_completed(futures):
                r = fut.result()
                results.append(r)
                _tick(len(results), sum(1 for x in results if x["ok"]))
    else:
        for n, r in enumerate(rows, 1):
            results.append(work(r))
            _tick(n, sum(1 for x in results if x["ok"]))

    for r in results:
        done.append(r)
        k = "ok" if r["ok"] else r["failure_kind"]
        stats[k] = stats.get(k, 0) + 1
    dt = max(time.time() - t0, 0.001)

    ok = stats.get("ok", 0)
    print("\n抓取完成 %d 条 · 耗时 %.0fs · %.1f 条/秒" % (total, dt, total / dt))
    for k, v in sorted(stats.items(), key=lambda kv: -kv[1]):
        print("   %-18s %5d" % (k, v))
    # ⚠⚠ 第一版这里硬编码着 15207（全库那批录用清单的总数）。
    #   只跑一个源时那行会说「全量 15207 条」——**说的不是这批的量**，
    #   而「估算全量」本来就是**拿刚跑完的这批**去外推，
    #   报一个与本批无关的常数，等于给了一个无法核对的数。
    #   ⇒ 改成按**每万条**给速率，让读者自己乘自己关心的篇数。
    rate = max(total / dt, 0.001)
    print("   → 按当前速率，每 1 万条约需 %.1f 小时"
          "（本批 %d 条 = %.1f 小时）" % (10000 / rate / 3600, total,
                                     total / rate / 3600))

    if not args.apply:
        print("\ndry-run 结束，**库未被修改**。样例：")
        for r in done[:3]:
            print("   %-26s %s" % (r["paper_id"][:26],
                                  (r["abstract"][:60] + "…")
                                  if r["ok"] else r["failure_kind"]))
        return 0

    # ── 3) 写库（只有到这里才写，且先备份）──
    from datetime import datetime
    bdir = Path(args.backup_dir)
    bdir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    bak = bdir / ("papers.db.bak-before-abstract-backfill-" + stamp)
    # ⚠⚠ 2026-10-23（D62）：**不许**裸拷主文件 —— WAL 库上那份「备份」
    #   **可能是空壳** ⇒ ⇒ 统一走 `db.backup.safe_backup`（**唯一**那份策略）
    #   ⇒ ⇒ 备份不可用 ⇒ **不许**继续改库（没有安全网）
    from db.backup import safe_backup
    if safe_backup(db, bak) is None:
        return 3
    print("\n已备份：%s" % bak)
    # ⚠⚠ 回滚命令**不许**再写 `cp 备份 库` —— 那条**退不回去**
    #   （旧 `-wal` 会被重放到新主库上 ⇒ 数据还是坏的）
    print("  回滚：python3 -m db.backup --restore %s %s" % (bak, db))

    updatable = [r for r in done if r["ok"]]
    # ⚠ 写库用**全文**；报告与 JSONL 才截断 ——
    #   截断后再写库会让库里存 100 字的残缺摘要，且**不会报错**。
    if not updatable:
        print("没有可写的行，未修改库。")
        return 1

    conn = sqlite3.connect(str(db))
    try:
        conn.execute("PRAGMA busy_timeout=5000")
        # ⚠ 只写 abstract 一列。⚠ **不动 meta_json**：
        #   那批论文的 meta_json 里有 venue_status / doi / openreview 等
        #   并发会话写入的字段，覆写它会把别人的东西抹掉。
        #
        # ⚠⚠⚠ **分批提交**，不是一次性 executemany + 一次 commit。
        #   第一版是后者，而 docstring 却写着「每条更新**逐条 commit**」——
        #   那是**一句不成立的承诺**：全量 6552 条要抓一小时以上，
        #   全攒在内存里等最后一次提交 ⇒ 中途任何中断（进程被杀、
        #   机器重启、内存吃紧）**一条都写不进去**，而日志上毫无异常。
        #   ⚠ 这个缺陷是**真被撞上的**：第一次全量跑批被运行时回收，
        #     日志只有表头一行、库里 0/6552，没有任何报错。
        #   ⇒ 改成分批提交，中断时已写的部分**仍然在库里**，
        #     配合 `--skip-filled` 可以直接续跑。
        written = 0
        t_w = time.time()
        for i in range(0, len(updatable), WRITE_BATCH):
            chunk = updatable[i:i + WRITE_BATCH]
            cur = conn.executemany(
                "UPDATE papers SET abstract = ? WHERE id = ?",
                [(r["abstract"], r["paper_id"]) for r in chunk])
            conn.commit()
            written += cur.rowcount
            print("   已写入 %d/%d · %.0fs" % (written, len(updatable),
                                        time.time() - t_w), flush=True)
    finally:
        conn.close()
    print("已更新 %d 行（分 %d 批提交）"
          % (written, (len(updatable) + WRITE_BATCH - 1) // WRITE_BATCH))

    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as f:
            for r in done:
                f.write(json.dumps({k: v for k, v in r.items()
                                    if k != "abstract_full"},
                                   ensure_ascii=False) + "\n")
        print("已写：%s" % args.out)

    print("\n⚠ 下一步：**重建 papers_fts** —— 否则新摘要进不了检索"
          "（`python3 -m scripts.papers.rebuild_meta_fts`）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
