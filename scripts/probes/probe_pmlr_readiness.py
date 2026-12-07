#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""PMLR 正文回填 · 开跑前检查（2026-10-13）

## 为什么要有这个脚本

开跑前有三道闸，任何一道不过都会浪费几小时到几天，而**三道都会变**：

    ① 网络：PMLR 走 GitHub（`raw.githubusercontent.com`），限流与否**随时间变**
       实测 2026-10-12 22:5x 与 10-13 10:2x：raw 0 字节 / Connection reset
    ② 吞吐：同一个 11450 转发，**同一天测出三个差 60 倍的数**
       （10-12 回填 84.8 → 10-12 夜 2.17 → 10-13 上午 132.9 块/s）
       ⇒「两腿合计 N 小时」这种估算**必须当场重算**，不许沿用历史
    ③ 候选：还欠多少篇，是**真库的数字**，不是记忆里的

⇒ 所以这个脚本**只报告当下实测**，不给「上次是…」。

## 三条设计纪律

1. ⚠ **量不到就说量不到**：每道闸是 `True / False / None` 三态，
   `None` 绝不当成 `True`。「把忙说成不在」是本项目栽过的形态
   （`/health` 与 `/v1/models` 都是 0.0 s 的 200，而 `/v1/embeddings`
   要 46~55 s ⇒ 5 s 的探针与 15 s 的查询**必然**踩空）。
2. ⚠ **探网络要探真资源、不探主页**：实测 `github.com` 与
   `raw.githubusercontent.com` 状态**相反**，探主页会给假绿灯。
   同理 **HTTP 200 但 0 字节**判 bad。
3. ⚠ **耗时估算只在两个输入都齐时才给**，且必须带折算系数：
   裸探针 ≠ 脚本实跑（实测 61.1 → 46.5 块/s），不折算会**低估三分之一**。

## 用法

    .venv/bin/python scripts/probes/probe_pmlr_readiness.py
    .venv/bin/python scripts/probes/probe_pmlr_readiness.py --skip-throughput

⚠ `--skip-throughput` 的结论**只能说「网络与候选就绪」**，
不能说「可以开跑」——耗时未知就是未知。
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Dict, List, Optional, Tuple
import logging
logger = logging.getLogger(__name__)

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

DB = _ROOT / "memory_store" / "papers.db"
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"

#: ⚠ 以下三个是**实测常量**，不是拍脑袋的（来源见 CLAUDE.md 与提交信息）。
#: 换机器/换模型/换分段策略时**必须重测**并改这里。
SEC_PER_PAPER = 0.60        # PMLR 正文：50 篇 / 30 秒
BLOCKS_PER_PAPER = 84.5     # PMLR 正文：50 篇样本实测 84.5 块/篇
#: 裸探针 → 脚本实跑的折算系数。实测 2026-10-12：裸探针 200 条 61.1 块/s，
#: 而 `backfill_embeddings.py --workers 32` 实跑 6603 块 / 142 s = 46.5 块/s
#: ⇒ 0.76。差的那部分在写库与逐块记账上。
SCRIPT_EFFICIENCY = 0.76


# ═══════════════════ 纯函数（判据只碰这些）═══════════════════

def http_probe_ok(status: Optional[int], n_bytes: Optional[int]) -> bool:
    """一次 HTTP 探测算不算「通过」。

    ⚠⚠ **200 但 0 字节判失败**：限流/空响应经常回 200，
    拿 `status == 200` 当判据就是**假绿灯**（真库实测踩过）。
    ⚠ 状态码与字节数任一量不到 ⇒ 返回 False（宁可严，不可假装通过）。
    """
    if status is None or n_bytes is None:
        return False
    return int(status) == 200 and int(n_bytes) > 0


def network_verdict(probes: List[dict]) -> Optional[bool]:
    """网络闸：全部通过才 True；**没探** ⇒ None（探了但失败是 False，不是未知）。

    ⚠ 这里「量不到」只对应「压根没探」（`probes` 为空）。
      连接被拒/超时是**探到了、结论是失败** ⇒ False，不是 None ——
      把「连不上」说成「不知道」会让处方治错事情。
    """
    if not probes:
        return None
    return all(http_probe_ok(p.get("status"), p.get("n_bytes")) for p in probes)


def estimate_hours(n_candidates: Optional[int],
                   throughput_raw: Optional[float],
                   sec_per_paper: float = SEC_PER_PAPER,
                   blocks_per_paper: float = BLOCKS_PER_PAPER,
                   efficiency: float = SCRIPT_EFFICIENCY) -> Optional[dict]:
    """耗时估算。**任一输入缺失 ⇒ 返回 None（不编数字）。**

    ⚠ 两腿必须**串行**：同一 SQLite 库上写-写撞 `SQLITE_BUSY`
      （`backfill_embeddings.py` 的写连接连 busy_timeout 都没设）。
      所以这里是**相加**不是取 max。
    """
    if not n_candidates or not throughput_raw or throughput_raw <= 0:
        return None
    blocks = n_candidates * blocks_per_paper
    eff = throughput_raw * efficiency
    body_h = n_candidates * sec_per_paper / 3600.0
    vec_h = blocks / eff / 3600.0
    return {"blocks": blocks, "throughput_eff": eff,
            "body_h": body_h, "vector_h": vec_h, "total_h": body_h + vec_h}


def verdict(checks: List[Tuple[str, Optional[bool]]]) -> Tuple[str, List[str], List[str]]:
    """汇总闸门 → `("go"|"blocked"|"unknown", 卡住的, 量不到的)`。

    ⚠ 顺序有意义：**量不到优先于通过**。
    否则「没测」会被读成「测过了，没问题」。
    ⚠⚠ **空清单必须报 unknown**：一条闸都没跑就返回 `go`，
    意味着脚本若在采集阶段崩掉，结论仍会是「可以开跑」。
    （判据 `test_x5_空清单不许判go` 就是为这条写的。）
    """
    if not checks:
        return "unknown", [], ["（一条闸都没跑）"]
    blocked = [n for n, ok in checks if ok is False]
    unknown = [n for n, ok in checks if ok is None]
    if blocked:
        return "blocked", blocked, unknown
    if unknown:
        return "unknown", blocked, unknown
    return "go", blocked, unknown


# ═══════════════════ 采集（要碰网络/库的地方）══════════════════

def _http(url: str, timeout: float, data: bytes = None):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": UA})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read()
            return {"status": r.status, "n_bytes": len(body),
                    "latency": time.time() - t0, "error": None}
    except Exception as e:                       # noqa: BLE001
        return {"status": None, "n_bytes": None, "latency": time.time() - t0,
                "error": "%s: %s" % (type(e).__name__, str(e)[:60])}


def check_network() -> dict:
    """GitHub（PMLR 的来源）是否可用。

    ⚠ 探的是**真实资源路径**（`raw.githubusercontent.com` 的 mlr/v306 目录）
    而不是 `github.com` 首页 —— 实测两者状态相反。
    """
    probes = []
    for name, url in (
        ("raw.githubusercontent.com",
         "https://raw.githubusercontent.com/mlresearch/v306/main/assets/mlr/v306/"),
        ("github.com", "https://github.com"),
    ):
        r = _http(url, 15)
        r["name"] = name
        r["ok"] = http_probe_ok(r["status"], r["n_bytes"])
        r["detail"] = ("HTTP %s · %s B · %.1fs" % (r["status"], r["n_bytes"], r["latency"])
                       if r["ok"] or r["status"] is not None else "✗ %s" % r["error"])
        probes.append(r)
    return {"ok": network_verdict(probes), "probes": probes,
            "detail": " · ".join("%s %s" % ("✓" if p["ok"] else "✗",
                                            p["name"]) for p in probes)}


def check_candidates(db_path: Path = DB, prefix: str = "pmlr:%") -> dict:
    """真库只读数候选（块数 < 2 的那些）。

    ⚠⚠ `prefix` **必须带尾部的 `%`**。`LIKE` 没有通配符就是**等值**：
      实测 `LIKE 'pmlr:'` 匹配 **0** 行、`LIKE 'pmlr:%'` 匹配 6552 行
      ⇒ 第一版默认写成 `"pmlr:"`，脚本报「库里一篇 pmlr: 都没有」——
      **一句关于数据库的假话**，还会把人引去查一个不存在的问题。
    ⚠ 这与 `scripts/papers/backfill_proceedings.py::select_candidates` 里记的
      「多前缀用逗号串会让一条都匹配不上」是同一个坑。
    """
    if "%" not in prefix:
        raise ValueError(
            "prefix=%r 没有 LIKE 通配符 ⇒ 它会退化成**等值**匹配、"
            "恒返回 0 行（实测 'pmlr:' vs 'pmlr:%%'）" % prefix)
    try:
        conn = sqlite3.connect("file:%s?mode=ro" % db_path, uri=True)
    except Exception as e:                       # noqa: BLE001
        return {"ok": False, "detail": "打不开真库：%s" % type(e).__name__}
    try:
        rows = conn.execute(
            "SELECT p.id, (SELECT COUNT(*) FROM chunks k WHERE k.paper_id=p.id), "
            "json_extract(p.meta_json,'$.chunk_basis') FROM papers p "
            "WHERE p.id LIKE ?", (prefix,)).fetchall()
    except sqlite3.Error as e:
        return {"ok": False, "detail": "查库失败：%s" % e}
    finally:
        conn.close()
    if not rows:
        return {"ok": False, "detail": "库里一篇 %s 都没有" % prefix}
    from collections import Counter
    basis = Counter(r[2] for r in rows)
    n_cand = sum(1 for r in rows if r[1] < 2)
    return {"ok": bool(n_cand), "candidates": n_cand, "total": len(rows),
            "detail": "%d 篇 · fulltext %d / api %s · 待补候选 **%d** 篇"
                      % (len(rows), basis.get("fulltext", 0),
                         basis.get("api", 0), n_cand)}


def _detect_shape(base: str) -> Optional[dict]:
    """端点形状：ollama(`/api/embeddings`) vs llama-server(`/v1/embeddings`)。

    ⚠⚠ 必须**显式**给超时：`detect_backend()` 的默认探测超时会直接抛
      （实测 `/health` 在慢时要 5.5 s）。
    """
    for name, path, payload in (
        ("ollama", "/api/embeddings",
         json.dumps({"model": "bge-m3", "prompt": "readiness probe"}).encode()),
        ("llama-server", "/v1/embeddings",
         json.dumps({"model": "bge-m3", "input": "readiness probe"}).encode()),
    ):
        r = _http(base + path, 120, payload)
        if http_probe_ok(r["status"], r["n_bytes"]):
            return {"shape": name, "latency": r["latency"]}
    return None


def _embed_once(base: str, shape: str, i: int) -> float:
    body = "probe %d about sparse retrieval over scientific corpora" % i
    path = "/api/embeddings" if shape == "ollama" else "/v1/embeddings"
    payload = json.dumps({"model": "bge-m3", "prompt": body, "input": body}).encode()
    req = urllib.request.Request(base + path, data=payload,
                                 headers={"Content-Type": "application/json"})
    t0 = time.time()
    urllib.request.urlopen(req, timeout=180).read()
    return time.time() - t0


def check_backend(base: Optional[str] = None,
                  skip_throughput: bool = False,
                  conc: Optional[int] = None) -> dict:
    """后端：端口 → 形状 → （可选）聚合吞吐。"""
    base = (base or os.environ.get("PAPER_EMBED_URL")
            or "http://127.0.0.1:11450").rstrip("/")
    host, _, port = base.rsplit("//", 1)[-1].partition(":")
    try:
        s = socket.create_connection((host, int(port or 80)), timeout=3)
        s.close()
    except Exception as e:                       # noqa: BLE001
        return {"ok": False, "base": base,
                "detail": "端口不通（%s）—— 后端没起；"
                          "⚠ 手工起的实例**随机器重启消失**" % type(e).__name__}
    shape = _detect_shape(base)
    if shape is None:
        return {"ok": False, "base": base,
                "detail": "两种端点形状都不通（默认探测超时会抛，必须给 timeout）"}
    if skip_throughput:
        return {"ok": None, "base": base, "shape": shape["shape"],
                "throughput_raw": None,
                "detail": "形状 %s ✓ · ⚠ 加了 --skip-throughput ⇒ "
                          "**耗时未知**，不能说「可以开跑」" % shape["shape"]}
    from concurrent.futures import ThreadPoolExecutor
    conc = int(conc or os.environ.get("PROBE_CONC", "32"))
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=conc) as ex:
        list(ex.map(lambda i: _embed_once(base, shape["shape"], i), range(conc)))
    dt = max(time.time() - t0, 1e-6)
    thr = conc / dt
    return {"ok": True, "base": base, "shape": shape["shape"],
            "throughput_raw": thr, "conc": conc,
            "detail": "形状 %s · 并发 %d 裸探针 **%.2f 块/s** ⇒ "
                      "折算脚本实跑 **%.2f 块/s**（系数 %.2f）"
                      % (shape["shape"], conc, thr, thr * SCRIPT_EFFICIENCY,
                         SCRIPT_EFFICIENCY)}


def check_disk(min_free_gib: int = 40) -> dict:
    st = os.statvfs(str(_ROOT))
    free_gib = st.f_bavail * st.f_frsize / 1024 ** 3
    return {"ok": free_gib > min_free_gib,
            "detail": "余量 %.0f GiB（回填 6000 篇约需 30~60 GiB）" % free_gib}


def check_writers(db_path: Path = DB) -> dict:
    """有没有别的进程在写库 —— 两条腿同时写会撞 `SQLITE_BUSY`。

    ⚠ 判活写者**不许用 `kill -0`**（沙箱里它报「已死」是权限假象），
    `pgrep` 也不可用 ⇒ 用 lsof，且必须看它**有没有 socket**。
    """
    try:
        pids = subprocess.run(["lsof", "-t", str(db_path)], capture_output=True,
                              text=True, timeout=30).stdout.split()
    except Exception as e:                       # noqa: BLE001
        return {"ok": None, "detail": "lsof 不可用（%s）⇒ 判活**量不到**"
                                      % type(e).__name__}
    writers = []
    for p in pids:
        try:
            if subprocess.run(["lsof", "-p", p, "-a", "-i"], capture_output=True,
                              text=True, timeout=15).stdout.count("TCP"):
                writers.append(p)
        except Exception as _exc:                        # noqa: BLE001
            logger.debug("Skipped item after error in scripts/probes/probe_pmlr_readiness.py:305: %s", _exc)
            continue
    return {"ok": not writers,
            "detail": "持有者 %d 个，其中带 socket 的写者 %d 个%s"
                      % (len(pids), len(writers),
                         ("（%s）⇒ 别与它同时写" % ",".join(writers)) if writers else "")}


def check_local(pdf_dir, db_path: Path = DB, prefix: str = "pmlr:%") -> dict:
    """⚠⚠⚠ **本地取源模式下，网络这一闸要整条换掉，不是「跳过」**（2026-10-13 加）。

    ## 为什么不能只是把它跳过

    PMLR 的 `raw.githubusercontent.com` 本机实测 curl 000，而 codeload 通。
    所以本地模式下**网络根本不是取源路径** ——
    拿「网络不通」当闸门，结论会是「先别开跑」，
    而实际上 PDF 就在本地目录里躺着。
    ⇒ **闸门报出与事实相反的结论，比没有闸门更坏**：
    它会让下一个会话据此做出错误决策（继续干等 GitHub 解限）。

    ## 这一闸验三件事（对应网络版的三种失败）

    1. **目录里有 PDF 吗**（数量 = 0 ⇒ 顶层目录名猜错，或包是空的）
    2. **库里的论文能不能对上**（抽真库里一条真 id 去查索引；
       不验这条 ⇒ 无法区分「目录是空的」与「映射规则错了」）
    3. **抽到的那份是不是真 PDF**（`%PDF-` magic ——
       GitHub 限流时存下来的是 HTML 错误页，文件名却还是 `.pdf`）

    ⚠ 三条都能**独立**返回 False，而症状同形（都是「这批全失败」）
    ⇒ 必须逐条报，不许合并成一句。
    """
    from scripts.papers.backfill_proceedings import LocalPdfIndex

    pdf_dir = Path(pdf_dir)
    if not pdf_dir.is_dir():
        return {"ok": False, "detail": "✗ 不是目录：%s" % pdf_dir}
    idx = LocalPdfIndex(pdf_dir)
    out = {"pdf_count": idx.pdf_count, "probes": []}

    if idx.pdf_count == 0:
        out["ok"] = False
        out["detail"] = ("✗ %s 里一个 PDF 都没有（顶层目录名是不是 `v306-main`？"
                         "tar 的模式匹配落空时**返回码仍是 0**）" % pdf_dir)
        return out

    import sqlite3
    try:
        c = sqlite3.connect("file:%s?mode=ro" % db_path, uri=True)
        try:
            row = c.execute(
                "SELECT id, url FROM papers WHERE id LIKE ? AND url IS NOT NULL "
                "AND url<>'' ORDER BY id LIMIT 1", (prefix,)).fetchone()
        finally:
            c.close()
    except sqlite3.Error as e:
        out["ok"] = None                    # ⚠ 量不到 ⇒ 报 ?，不当「好」也不当「坏」
        out["detail"] = "? 读库失败（%s）—— 不能据此说「本地源就绪」" % type(e).__name__
        return out

    if not row:
        out["ok"] = None
        out["detail"] = "? 库里没有 %s 前缀的论文，映射无从验证" % prefix
        return out

    pid, url = row
    path, how = idx.lookup(pid, url)
    if path is None:
        out["ok"] = False
        out["detail"] = ("✗ 目录里有 %d 个 PDF，但 %s（url=%s）**对不上**"
                         % (idx.pdf_count, pid, url))
        return out
    magic_ok = path.open("rb").read(5) == b"%PDF-"
    out["ok"] = bool(magic_ok)
    out["detail"] = ("%s · %d 个 PDF · 样本 %s 命中 %s（%s）"
                     % ("✓" if magic_ok else "✗ 非 PDF", idx.pdf_count,
                        pid, how, path.name))
    if not magic_ok:
        out["detail"] += " ⚠ 限流时存下的是 HTML 错误页，文件名却还是 .pdf"
    return out


# ═══════════════════ 入口 ═══════════════════

def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--skip-throughput", action="store_true",
                    help="不打后端（快）—— 结论只能说「网络与候选就绪」")
    ap.add_argument("--conc", type=int, default=None,
                    help="吞吐探针的并发度（默认 32，与 backfill 的 workers 同量级）")
    ap.add_argument("--pdf-dir", default="",
                    help="本地 PDF 目录（`scripts/papers/fetch_proceedings_volume.py` 的产物）。"
                         "⚠⚠ 给了它，**「网络」那一闸被整条换成「本地源」** —— "
                         "不是跳过：本地模式下网络根本不是取源路径，"
                         "拿「网络不通」当闸门会让下个会话据此继续干等。")
    args = ap.parse_args(argv)

    print("PMLR 正文回填 · 开跑前检查")
    print("=" * 74)
    if args.pdf_dir:
        net, net_name = check_local(Path(args.pdf_dir)), "取源（本地 PDF 目录）"
    else:
        net, net_name = check_network(), "网络（GitHub raw）"
    cand = check_candidates()
    be = check_backend(skip_throughput=args.skip_throughput, conc=args.conc)
    disk = check_disk()
    writers = check_writers()

    named = [(net_name, net), ("候选量（真库只读）", cand),
             ("嵌入后端", be), ("磁盘余量", disk), ("判活写者", writers)]
    for name, r in named:
        state = {True: "✓", False: "✗", None: "?"}.get(r.get("ok"), "?")
        print("[%s] %-18s %s" % (state, name, r.get("detail", "")))

    est = estimate_hours(cand.get("candidates"), be.get("throughput_raw"))
    if est:
        print("=" * 74)
        print("估算（⚠ 依赖**本次**实测；共享后端随时会变，别沿用）：")
        print("  正文腿：%d 篇 × %.2f s/篇 ≈ %.1f h" % (
            cand["candidates"], SEC_PER_PAPER, est["body_h"]))
        print("  向量腿：%d 块 ÷ %.1f 块/s ≈ %.1f h" % (
            est["blocks"], est["throughput_eff"], est["vector_h"]))
        print("  ⇒ **合计 ≈ %.1f 小时**（两腿必须**串行**，同库写-写撞 SQLITE_BUSY）"
              % est["total_h"])

    v, blocked, unknown = verdict([(n, r.get("ok")) for n, r in named])
    print("=" * 74)
    if v == "blocked":
        print("⇒ ✗ **先别开跑**，卡在：%s" % "、".join(blocked))
    elif v == "unknown":
        print("⇒ ? 有量不到的项（%s）⇒ 只能说「已知的都过了」，"
              "**不能说「可以开跑」**" % "、".join(unknown))
    else:
        print("⇒ ✓ 四道闸都过了。⚠ 仍建议 --limit 20 小样本试跑再放全量")
    return 1 if v != "go" else 0


if __name__ == "__main__":
    sys.exit(main())