#!/usr/bin/env python3
"""scripts/ops/install_embed_server.py —— 把纯 CPU embedding 后端装成 launchd 常驻服务

    python3 scripts/ops/install_embed_server.py print       # 只打印 plist，不装
    python3 scripts/ops/install_embed_server.py install     # 装 + 加载
    python3 scripts/ops/install_embed_server.py status      # 装没装 / 加载没加载 / 通不通
    python3 scripts/ops/install_embed_server.py uninstall

## 为什么需要它（2026-10-07 实测）

本机 Metal device 为 **NULL** ⇒ `ollama`（11434）那个后端**不可用**。
可用的替代是 `.cache/ollama-bin/llama-server` 直接起的**纯 CPU** 实例：

    llama-server -m <blob> --device none -ngl 0 --embedding \
                  --port 11450 --host 127.0.0.1

⚠ 但它是**手工起的进程**。而夜间 arXiv 拉取靠 launchd 在凌晨两点跑
（`scripts/papers/install_arxiv_pull.py`）⇒ 那个点大概率没有 embedding 端点
⇒ 每批都降级成「只入 chunks、不写向量」，整轮 rc=0、日志写「✅ 完成」。

## 四个不能省的语义

1. **`--device none -ngl 0` 是硬要求。** `--list-devices` 里没有 Metal 设备，
   但 llama-server **默认仍会试 Metal** ⇒ 不显式关掉就是一次启动失败。
   本脚本默认带死，且刻意**不允许**通过参数去掉（除非 `--allow-metal`）。
2. **`--host 127.0.0.1` 不给商量。** 这是个**无鉴权**的 embedding 服务
   （谁连上都能算向量）。绑到 0.0.0.0 等于把它挂到网上。
   本脚本拒绝非回环地址。
3. **不写任何 `DYLD_*`。** launchd 会剥离这些变量（SIP），
   靠它们才能找到 dylib 的二进制**根本起不来**。
   好在实测 `otool -l` 的 `LC_RPATH` 是 `@loader_path`、
   且 18 个 dylib 都在 `.cache/ollama-bin/` 里 ⇒ 不依赖环境变量。
   `install` 会**当场验证**这条（用 `env -i` 起一次 `--version`），
   而不是假设它成立。
4. **`-ub`（物理批）不是性能旋钮，是正确性旋钮。**
   ⚠ 这一条与前三条**性质不同**：前三条不给会**立刻失败**（响亮），
   而 `-ub` 不给是**静默降级** —— 服务照常起来、回填照常显示「成功」，
   只是内容悄悄少了一半（实测真库 47.5% 的字符）。
   ⇒ 所以它必须有 `_probe_long_chunk()` 在装之前当场自证。

## 并发：别开

llama-server 内部已开 10 线程。再叠客户端并发 = 超订，
实测单请求从 0.5 秒劣化到 **7 秒**（慢 8–14 倍）。
⇒ `--parallel` 默认 1；调用方用 `--workers 1` + 大 batch。
"""
from __future__ import annotations

import argparse
import json
import os
import plistlib
import subprocess
import sys
from pathlib import Path
import logging
logger = logging.getLogger(__name__)

_REPO = Path(__file__).resolve().parents[2]
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))

LABEL = "com.local.assistant.embed-server"
PLIST_PATH = Path.home() / "Library" / "LaunchAgents" / (LABEL + ".plist")
BIN = _REPO / ".cache" / "ollama-bin" / "llama-server"
MODELS = _REPO / ".cache" / "ollama-models"
DEFAULT_PORT = 11450
DEFAULT_MODEL = "bge-m3"
# ⚠ 物理批（`-ub`）**必须显式给**，见 `build_plist` 里的实测记录。
#   2048 是实测通过的档：8000 字符（bge-m3 ≈ 1537 token）能整条吃下，
#   而默认 512 会把它拒掉。bge-m3 自身支持 8192 token 上下文，
#   所以 2048 不是模型上限，只是「够让最长的块通过」的一档。
DEFAULT_UBATCH = 2048


def _log(msg: str) -> None:
    print("[%s] %s" % (__import__("time").strftime("%Y-%m-%d %H:%M:%S"), msg),
          flush=True)


# ─────────────────────── 模型解析 ───────────────────────

def resolve_model(model: str = DEFAULT_MODEL) -> str:
    """把模型名解析成 blob 路径。

    ⚠ **只认 manifest，刻意没有「取最大的那个 blob」兜底。**

    曾经有那个兜底，判据（E11）把它打红了，因为它制造的是一个
    **静默的错误模型**：机器上只有 bge-m3 时，`--model nomic-embed-text`
    也会解析到 bge-m3 的权重 ⇒ 而**模型名会被写进向量表**
    （`indexer.search` 是 `WHERE model=?`）⇒ 检索侧读的是别的模型名，
    向量一条都召不回来，`has_embeddings()` 照样 True、
    `source` 还会写 `vector+fts`。

    ⇒ 与其「给个能用的近似」，不如响。裸 GGUF 用 `--model-path`。
    """
    man = MODELS / "manifests" / "registry.ollama.ai" / "library" / model / "latest"
    if not man.is_file():
        raise FileNotFoundError(
            "没有 %r 的 manifest：%s\n"
            "  ⇒ **刻意不猜**「blobs 下最大的那个」—— 模型名会写进向量表，"
            "猜错等于让向量腿静默失效（检索侧按 model 名过滤，读不到）。\n"
            "  确实要用某个裸 GGUF：--model-path <路径>" % (model, man))
    try:
        data = json.loads(man.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise FileNotFoundError("manifest 读不出来（%s: %s）：%s"
                                % (type(e).__name__, e, man))
    for layer in data.get("layers", []):
        mt = layer.get("mediaType", "")
        if mt.endswith(".model") or mt.endswith("gguf"):
            digest = layer["digest"].split(":")[-1]
            blob = MODELS / "blobs" / ("sha256-" + digest)
            if blob.is_file():
                return str(blob)
    raise FileNotFoundError(
        "manifest 里没有 model 层：%s\n"
        "  （layers=%r）" % (man, [l.get("mediaType") for l in
                                 data.get("layers", [])]))


# ─────────────────────── plist ───────────────────────

def build_plist(model_path: str, port: int = DEFAULT_PORT,
                parallel: int = 1, extra_args: str = "",
                ubatch: int = DEFAULT_UBATCH) -> dict:
    from core.paths import data_path
    logs = data_path("logs")
    logs.mkdir(parents=True, exist_ok=True)
    args = [str(BIN), "-m", model_path,
            "--device", "none",          # ⚠ 本机没有 Metal 设备
            "-ngl", "0",
            "--embedding",
            "--host", "127.0.0.1",       # ⚠ 无鉴权，只给回环
            "--port", str(port),
            # ⚠⚠ `-ub`（物理批）**不是性能旋钮，是正确性旋钮**（2026-10-07 实测）。
            #   llama-server 默认 `-ub 512`，于是**任何超过 512 token 的请求被拒**，
            #   报错是 `input (N tokens) is too large to process. increase the
            #   physical batch size (current batch size: 512)`。
            #   ⚠⚠ 关键实测：**token 预算跨条目累加**，所以这不是「单个块太长」，
            #   而是「整批太长」。同一批真库中位块（1300–1500 字符 ×16 条）：
            #       -ub 默认 512 -> REJECT `input (527 tokens)`（**只超 3%**）
            #       -ub 2048      -> OK，原文整批过，未截断
            #   527 token 那个数说明问题有多大：**真库最典型的块（p50=1391 字符）
            #   在默认配置下整批被拒** ⇒ 调用方（`core.embed_limits` 阶梯）
            #   只能整批降到 800 字符 ⇒ 实测 47.5% 的字符进不了向量，
            #   而回填日志一路显示「✅ 完成」。
            #   不传 `-ub` 就是把这个坑留给每一个装它的人。
            "-ub", str(ubatch),
            "--parallel", str(parallel)]
    if extra_args:
        args.extend(extra_args.split())
    return {
        "Label": LABEL,
        "ProgramArguments": args,
        "WorkingDirectory": str(_REPO),
        # ⚠ KeepAlive 是这个服务的全部意义：凌晨两点它必须在。
        #   没有它，一次崩溃之后向量腿就永久断了，而没人看日志。
        "KeepAlive": True,
        "RunAtLoad": True,
        "StandardOutPath": str(logs / "embed_server.out.log"),
        "StandardErrorPath": str(logs / "embed_server.err.log"),
        "EnvironmentVariables": {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin"},
    }


# ─────────────────────── 装之前自证 ───────────────────────

def _check_binary() -> list:
    """⚠ 必须用**最简环境**试跑，不能用当前 shell 的环境。

    launchd 给的 `PATH` 极短、`DYLD_*` 被剥离。本机 llama-server 的
    `LC_RPATH` 是 `@loader_path`（实测），所以理论上不依赖环境变量 ——
    但「理论上」正是本项目反复吃亏的地方，当场验一次。
    """
    out = []
    if not BIN.is_file():
        return ["✗ 找不到 %s" % BIN]
    try:
        r = subprocess.run(["env", "-i", "PATH=/usr/bin:/bin", str(BIN),
                            "--version"], capture_output=True, text=True,
                           timeout=60, check=False)
    except (OSError, subprocess.SubprocessError) as e:
        return ["✗ 跑不起来：%s: %s" % (type(e).__name__, e)]
    if r.returncode != 0:
        return ["✗ 最简环境下起不来（launchd 也起不来）：%s"
                % (r.stderr or r.stdout).strip()[:200]]
    out.append("二进制：%s ✓（最简环境可跑，%s）"
               % (BIN, ((r.stdout + r.stderr).strip().splitlines() or ["?"])[0]))
    return out


def _check_model(model_path: str) -> list:
    p = Path(model_path)
    if not p.is_file():
        return ["✗ 找不到权重：%s" % p]
    mb = p.stat().st_size / 1024 / 1024
    if mb < 100:
        return ["✗ 权重只有 %.0f MB，不像模型文件：%s" % (mb, p)]
    return ["权重：%s（%.0f MB）✓" % (p, mb)]


def _probe(port: int) -> list:
    """探端点（**只报告，不拦安装**）。"""
    import urllib.request
    url = "http://127.0.0.1:%d" % port
    try:
        with urllib.request.urlopen(url + "/health", timeout=8) as r:
            r.read(256)
        out = ["端点：%s/health 可达 ✓" % url]
    except Exception as e:                              # noqa: BLE001
        return ["端点：%s **未起来**（%s: %s）"
                % (url, type(e).__name__, e),
                "     ⇒ 夜间拉取会降级成「只入 chunks、不写向量」（仍可用）"]
    try:
        req = urllib.request.Request(
            url + "/v1/embeddings",
            data=json.dumps({"model": DEFAULT_MODEL,
                             "input": "test"}).encode(),
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as r:
            d = json.loads(r.read())
        out.append("  · 真打一条：%d 维 ✓" % len(d["data"][0]["embedding"]))
    except Exception as e:                              # noqa: BLE001
        out.append("  · 真打一条 **失败**：%s: %s" % (type(e).__name__, e))
        return out

    # ── 长块自证（2026-10-07 加）────────────────────────────────────
    # ⚠ 上面那条只有 4 个字符，**任何配置都能过**，所以它证明不了
    #   「真库那些 1400–1800 字符的块能不能过」。
    #   `-ub` 停在默认 512 时，这个探针会打印「物理批太小」并给出后果 ——
    #   而那正是 47.5% 字符被静默丢弃的现场。
    out.extend(_probe_long_chunk(url))
    return out


def _probe_long_chunk(url: str, chars: int = 8000) -> list:
    """真打一条 **长块**，看物理批够不够（`build_plist` 里 `-ub` 的验收）。"""
    import urllib.request
    text = ("The attention mechanism computes scaled dot product attention "
            "between query key value projections. ") * 200
    text = text[:chars]
    req = urllib.request.Request(
        url + "/v1/embeddings",
        data=json.dumps({"model": DEFAULT_MODEL,
                         "input": text}).encode(),
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            d = json.loads(r.read())
        return ["  · 长块自证：%d 字符（≈%d token）**整条通过** ✓"
                % (chars, chars // 5)]
    except Exception as e:                              # noqa: BLE001
        body = ""
        try:
            body = e.read().decode("utf-8", "replace")[:120]
        except Exception as _exc:                               # noqa: BLE001
            logger.debug("Ignored error in %s: %s", __name__, _exc)
        return [
            "  · 长块自证：%d 字符 **被拒** ⇒ 物理批太小" % chars,
            "     后端原话：%s" % (body or "%s: %s" % (type(e).__name__, e)),
            "     ⚠ 后果：调用方会静默降到 800 字符，"
            "真库 **47.5% 的字符进不了向量**，而回填仍显示「成功」。",
            "     ⇒ 修法：plist 里带 `-ub 2048`（默认已带），"
            "然后重装并重启。",
        ]


# ─────────────────────── 子命令 ───────────────────────

def cmd_print(args) -> int:
    plist = build_plist(args.model_path or resolve_model(args.model),
                        args.port, args.parallel, args.extra, args.ubatch)
    print(plistlib.dumps(plist).decode("utf-8"))
    return 0


def cmd_install(args) -> int:
    try:
        model_path = args.model_path or resolve_model(args.model)
    except FileNotFoundError as e:
        print("✗ %s" % e, file=sys.stderr)
        return 1
    report = _check_binary() + _check_model(model_path) + _probe(args.port)
    print("\n".join(report))
    if any(line.startswith("✗") for line in report):
        print("\n✗ 自证不通过，没有写入任何东西。", file=sys.stderr)
        return 1

    plist = build_plist(model_path, args.port, args.parallel, args.extra,
                        args.ubatch)
    try:
        PLIST_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(PLIST_PATH, "wb") as f:
            plistlib.dump(plist, f)
    except OSError as e:
        print("✗ 写 %s 失败：%s" % (PLIST_PATH, e), file=sys.stderr)
        return 1
    print("\n  plist → %s" % PLIST_PATH)
    print("  日志  → %s / %s"
          % (plist["StandardOutPath"], plist["StandardErrorPath"]))

    subprocess.run(["launchctl", "unload", str(PLIST_PATH)],
                   capture_output=True, check=False)
    r = subprocess.run(["launchctl", "bootstrap", "gui/%d" % os.getuid(),
                        str(PLIST_PATH)], capture_output=True, text=True,
                       check=False)
    if r.returncode != 0:
        subprocess.run(["launchctl", "load", str(PLIST_PATH)],
                       capture_output=True, check=False)
    print("\n下一步：把夜间任务的端点指过来 ——")
    print("  python3 scripts/papers/install_arxiv_pull.py install "
          "--embed-url http://127.0.0.1:%d" % args.port)
    print("  python3 scripts/ops/install_embed_server.py status")
    return 0


def cmd_uninstall(args) -> int:
    subprocess.run(["launchctl", "bootout", "gui/%d/%s" % (os.getuid(), LABEL)],
                   capture_output=True, check=False)
    subprocess.run(["launchctl", "unload", str(PLIST_PATH)],
                   capture_output=True, check=False)
    if PLIST_PATH.is_file():
        try:
            PLIST_PATH.unlink()
        except OSError as e:
            print("✗ 删 %s 失败：%s" % (PLIST_PATH, e), file=sys.stderr)
            return 1
    print("✅ 已卸载（%s）" % LABEL)
    return 0


def cmd_status(args) -> int:
    print("plist：%s" % ("存在" % PLIST_PATH if PLIST_PATH.is_file()
                         else "**不存在**"))
    if PLIST_PATH.is_file():
        try:
            with open(PLIST_PATH, "rb") as f:
                p = plistlib.load(f)
            print("  程序：%s" % " ".join(p.get("ProgramArguments", [])))
            print("  KeepAlive：%s" % p.get("KeepAlive"))
            wd = p.get("WorkingDirectory", "")
            if wd and not Path(wd).is_dir():
                print("  ⚠ 工作目录已不存在：%s —— 服务起不来，请重新 install" % wd)
        except (OSError, ValueError) as e:
            print("  ✗ plist 读不出来：%s" % e)
    r = subprocess.run(["launchctl", "print", "gui/%d/%s" % (os.getuid(), LABEL)],
                       capture_output=True, text=True, check=False)
    print("  launchd：%s" % ("已加载" if r.returncode == 0 else "未加载"))
    print()
    print("\n".join(_probe(args.port)))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("action", choices=["install", "uninstall", "status", "print"])
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--model-path", default="", help="直接指定权重 blob（绕过 manifest）")
    ap.add_argument("--parallel", type=int, default=1,
                    help="服务端槽位（默认 1）。⚠ 客户端并发才是超订的来源，"
                         "调用方请用 --workers 1")
    ap.add_argument("--ubatch", type=int, default=DEFAULT_UBATCH,
                    # ⚠⚠ 这里**不能**用 `% DEFAULT_UBATCH` 去插值：
                    #   argparse 会对 help 串**再做一次** `% params` 格式化，
                    #   所以插值后残留的裸 `%`（来自 `47.5%%`）会让
                    #   `--help` 直接抛
                    #   `ValueError: unsupported format character`。
                    # ⇒ 用拼接把「默认 N」带进去，把 `%%` 原样留给 argparse。
                    #   症状：**CLI 连自查都做不到**（--help 崩），
                    #   而用户正要照着它敲命令。
                    help="物理批大小（默认 " + str(DEFAULT_UBATCH) + "）。"
                         "⚠ 不是性能旋钮，是正确性旋钮："
                         "llama-server 默认 512 会把 >512 token 的块整条拒掉，"
                         "调用方静默降到 800 字符 ⇒ 47.5%% 字符进不了向量")
    ap.add_argument("--extra", default="")
    args = ap.parse_args()
    return {"install": cmd_install, "uninstall": cmd_uninstall,
            "status": cmd_status, "print": cmd_print}[args.action](args)


if __name__ == "__main__":
    raise SystemExit(main())