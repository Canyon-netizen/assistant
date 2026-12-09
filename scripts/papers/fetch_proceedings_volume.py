#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""scripts/papers/fetch_proceedings_volume.py —— 用 **codeload** 整卷取会议 PDF（默认 dry-run）

    python3 scripts/papers/fetch_proceedings_volume.py --volume v306 --limit 0
    python3 scripts/papers/fetch_proceedings_volume.py --volume v306 --apply \
        --dest .runtime/pmlr_v306

## 它解决的是什么（2026-10-13 实测）

PMLR 的 PDF 托管在 `raw.githubusercontent.com`。**那台机器上它连不上**：

    raw.githubusercontent.com   curl 000   ← 连根路径都连不上
    github.com                 curl 200   ← 同刻、同网络
    api.github.com             curl 200   ← rate_limit: 60/60，但**单文件仍 404**

⚠ 所以「换个 API 拿」这条路是**堵死的**：`api.github.com` 不带认证时
`core` 配额只有 **60 次/小时**，而要 6063 篇 —— 差两个数量级。

✅ 真正通的是 **`codeload.github.com`** —— 它是**另一个主机**，走 tarball：

    codeload.github.com/mlresearch/v306/tar.gz/refs/heads/main
    ⇒ HTTP 200，478 MB / 25 s（~19 MB/s），2026-10-13 实测

⇒ 于是「每篇发一次 HTTP」变成「一次取全量 + 本地读盘」。
后续入库用 `scripts/papers/backfill_proceedings.py --pdf-dir <dest>`。

## 三道闸，各自验的不是同一件事

1. **`curl` 退出码** —— ⚠ **我一开始写的是「被 `--max-time` 掐断时退出码仍是 0」，
   那是错的**。2026-10-13 实测：截断时 curl 返回 **28**
   （`curl: (28) Operation timed out after 6004 ms with 93445473 bytes received`），
   落盘 93.45 MB。**别照着一句没测过的话去改代码。**
2. **`gzip -t` 完整性** —— 它验的是**磁盘上那个文件本身**，不是一串退出码。
   退出码链（curl rc、断点续传的 Range 是否被忽略、上次残留的半截包）
   任何一个说谎，这一条都会红：实测截断包 `gzip -t` 返回 1。
   ⚠ 断点续传是这里最可疑的一环 —— `--continue-at -` 拼出来的包
   字节数「看着对」但 gzip 读不出来，是完全可能的。
3. **解包后数文件** —— 不能只看「tar 返回 0」。顶层目录名一旦不是
   `<volume>-main`，`tar` 的模式匹配会**静默匹配 0 个**然后返回 0。

## 磁盘

峰值约 **2×PDF 体积**（tarball + 解出的目录），解完自动删 tarball。

⚠ 本机实测：整卷约 20 GB，`codeload` 实测速率在 6–19 MB/s 之间浮动
（与对端负载有关，**不是常数**）⇒ 落盘耗时不可按单次测量外推。
"""
from __future__ import annotations

import argparse
import hashlib
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

#: 仓库名 → 会议全名。**只登记实测过的**，不猜。
VOLUMES = {
    "v306": "PMLR（ICML 2026）",
    "v235": "PMLR（ICML 2024）",
    "v202": "PMLR（ICML 2023）",
}

_UA = "ResearchAssistant/1.0 (proceedings tarball fetch)"


def codeload_url(volume: str) -> str:
    """`v306` → codeload tarball 地址。

    ⚠ 分支名是 `main`，而页面/索引在 `gh-pages` ——
    PDF 资产在 `main`（实测 tarball 里是 `v306-main/assets/<slug>/<slug>.pdf`）。
    写错分支会拿到一个「HTTP 200 但没有 PDF」的包。
    """
    if volume not in VOLUMES:
        raise ValueError("未登记的卷 %r（已登记：%s）"
                         % (volume, ", ".join(sorted(VOLUMES))))
    return ("https://codeload.github.com/mlresearch/%s/"
            "tar.gz/refs/heads/main" % volume)


def tar_stem(volume: str) -> str:
    """tarball 解包出来的顶层目录名，如 `v306-main`。"""
    return "%s-main" % volume


def extract_command(tarball: Path, dest: Path, volume: str) -> list:
    """解包命令。**抽成纯函数**是为了让判据能验它，而不是去跑 20 GB。

    ⚠ `--strip-components 1` 把 `v306-main/` 去掉 ⇒ 落成 `assets/<slug>/<slug>.pdf`，
    正是 `backfill_proceedings.LocalPdfIndex` 认得的形状。
    ⚠ 模式必须**带 `<slug>/`**：只写 `assets/*` 会把 `_config.yml`
    这类无关文件也放出来（无害，但会让「文件数」这个判据失去意义）。
    """
    return ["tar", "-xzf", str(tarball), "-C", str(dest),
            "--strip-components", "1",
            "%s/assets/*/*.pdf" % tar_stem(volume)]


def probe(url: str, timeout: int = 20) -> dict:
    """取**前 1 MB** 看主机通不通 —— 绝不为一次预探下完整个包。

    ⚠ 量不到就报 `?`，不报 `ok`。本项目反复吃亏的就是「把没测的说成好」。
    ⚠ `Range` 头**可能**被忽略（codeload 实测忽略，直接回全量）——
      所以这里必须带 `--max-time`，否则「取 1 MB」会变成「下 20 GB」。
    """
    t0 = time.time()
    tmp = Path(_ROOT) / ".runtime" / "_codeload_probe.bin"
    tmp.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["curl", "-sL", "-o", str(tmp), "-w", "%{http_code} %{size_download}",
           "--max-time", str(timeout), "-H", "Range: bytes=0-1048575", url]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout + 15)
    except subprocess.TimeoutExpired:
        return {"state": "?", "note": "探测超时（%ds）" % timeout, "seconds": timeout}
    dt = round(time.time() - t0, 2)
    parts = (r.stdout or "").split()
    if len(parts) != 2:
        return {"state": "?", "note": "curl 无输出 rc=%d" % r.returncode, "seconds": dt}
    code, size = int(parts[0] or 0), int(parts[1] or 0)
    if code == 200 and size > 0:
        return {"state": "ok", "note": "HTTP 200 · %.1f MB/%.0fs"
                % (size / 1e6, max(dt, 1e-9)), "seconds": dt}
    return {"state": "fail", "note": "HTTP %s · %d 字节" % (code, size), "seconds": dt}


def md5(p: Path) -> str:
    h = hashlib.md5(usedforsecurity=False)
    with p.open("rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--volume", default="v306",
                    help="PMLR 卷号（已登记：%s）" % ", ".join(sorted(VOLUMES)))
    ap.add_argument("--dest", default="",
                    help="PDF 解到哪（默认 .runtime/pmlr_<volume>）")
    ap.add_argument("--timeout", type=int, default=20, help="预探超时（秒）")
    ap.add_argument("--apply", action="store_true", help="真的下（默认只预探）")
    args = ap.parse_args()

    try:
        url = codeload_url(args.volume)
    except ValueError as e:
        print("✗ %s" % e, file=sys.stderr)
        return 2

    dest = Path(args.dest) if args.dest else _ROOT / ".runtime" / ("pmlr_" + args.volume)
    tarball = dest.parent / ("pmlr_%s.tar.gz" % args.volume)

    print("卷 %s（%s）" % (args.volume, VOLUMES[args.volume]))
    print("  取源  %s" % url)
    print("  解到  %s" % dest)
    print("  落地  %s" % tarball)

    print("\n=== 预探（只取前 1 MB，不下全包）===")
    pf = probe(url, timeout=args.timeout)
    print("  [%s] codeload.github.com · %s"
          % ({"ok": "✓", "fail": "✗", "?": "?"}[pf["state"]], pf["note"]))
    if pf["state"] != "ok":
        print("\n✗ 取源不通。**不要**改去逐篇 HTTP ——", file=sys.stderr)
        print("  raw.githubusercontent.com 本机实测 curl 000，", file=sys.stderr)
        print("  api.github.com 不带认证只有 60 次/小时（要 6063 篇）。", file=sys.stderr)
        return 1

    if not args.apply:
        print("\n这是 dry-run（只预探）。加 --apply 才真的下载。")
        print("  下完用：scripts/papers/backfill_proceedings.py --prefix %s "
              "--pdf-dir %s --apply --backup <路径>" % (args.volume, dest))
        return 0

    dest.mkdir(parents=True, exist_ok=True)
    print("\n=== 下载（可断点续传）===")
    rc = subprocess.run([
        "curl", "-fL", "--retry", "5", "--retry-delay", "3",
        "--continue-at", "-", "--connect-timeout", "20",
        "--speed-time", "120", "--speed-limit", "10240",
        "-o", str(tarball), url]).returncode
    if rc != 0:
        print("✗ 下载失败 rc=%d。包**保留在原处**，重跑同一条命令即可续传。" % rc,
              file=sys.stderr)
        return 1
    gb = tarball.stat().st_size / 1e9
    print("  下载完成 %.2f GB" % gb)

    # ⚠⚠ 完整性闸：curl 被掐断时**退出码仍是 0**。
    print("\n=== gzip 完整性自检 ===")
    if subprocess.run(["gzip", "-t", str(tarball)]).returncode != 0:
        print("✗ gzip 尾部读不到 —— 包是**截断**的（curl 退出码骗人）。", file=sys.stderr)
        print("  处方：删掉 %s 重下，或直接重跑（--continue-at 会续传）。" % tarball,
              file=sys.stderr)
        return 2
    print("  OK")

    print("\n=== 解出 PDF ===")
    cmd = extract_command(tarball, dest, args.volume)
    print("  %s" % " ".join(cmd))
    if subprocess.run(cmd).returncode != 0:
        print("✗ 解包失败 rc≠0。", file=sys.stderr)
        return 2
    n = sum(1 for _ in dest.rglob("*.pdf"))
    print("  文件数 %d" % n)
    if n == 0:
        print("✗ 一个 PDF 都没有。⚠ 先查 tarball 里的顶层目录名是不是 `%s`"
              % tar_stem(args.volume), file=sys.stderr)
        return 2

    print("\n=== 删除 tarball 回收空间 ===")
    tarball.unlink(missing_ok=True)
    print("  暂存区 %.1f GB" % (sum(f.stat().st_size for f in dest.rglob('*')
                                   if f.is_file()) / 1e9))
    print("\n下一步：")
    print("  .venv/bin/python scripts/papers/backfill_proceedings.py --prefix %s \\"
          % args.volume)
    print("      --pdf-dir %s --apply --backup .runtime/_bk/papers.db" % dest)
    return 0


if __name__ == "__main__":
    sys.exit(main())
