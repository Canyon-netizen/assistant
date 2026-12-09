#!/usr/bin/env python3
"""scripts/papers/backfill_embeddings.py —— 给**已有**的块补建向量（默认 dry-run）。

## 为什么需要它（2026-10-05 实测）

真库 786 篇 / 46881 块，`embeddings` 表 **0 行** ⇒ `has_embeddings()` 返回
False ⇒ 检索是**纯 FTS**。而 `indexer/pipeline --rebuild` 解决不了这个：

    它是**扫 PDF 目录**的全量重建，而这个库的块来自 arXiv 的 `.txt`。
    跑它会产出**另一套 chunk**，把已经重建好的 46881 块整个冲掉。

⇒ 所以此前**没有任何一条命令能给现有块补向量** —— 这就是本工具。

## 三条不能省的语义

1. **绝不动 `chunks` 表。** 只往 `embeddings` 插行。
   `embeddings.chunk_id` 是 `chunks(id)` 的主键 + 级联，删块才会级联删向量；
   我们只加不减，所以 `chunks` 的 id / text / section **逐位不变** ——
   判据 `test_块与FTS逐位不变` 盯着这一条。
2. **`model` 必须与检索侧一致。** `indexer/search.py:1300` 是
   `SELECT ... WHERE model=?`，`embed_model` 默认 `bge-m3`
   ⇒ 写成别的名字，向量**写进去了也读不到**，
   而 `has_embeddings()` 照样 True、`source` 还会写 `vector+fts`。
3. **维度不符必须跳过而不是记 0 分**（`search.py:1310` 那条 2026-10-01 的修复）。
   本脚本写入的 `dim` 全部来自同一次模型调用，天然一致；
   判据里有一条负控专门验「换模型名后向量腿贡献 0 而不是 30 条 0 分」。

## 批量端点

`_embed_query` 走的是**单条** `/api/embeddings`（`{"model","prompt"}`）。
回填 46881 块时一条一次要 46881 次 HTTP 往返，量级不对 ⇒ 这里用
`/api/embed` 的 **`inputs` 数组**（`{"model","inputs":[...]}`），
并保留对旧端点的回退（老版本 ollama 没有 `/api/embed`）。

## 安全设计（与 `rebuild_sections.py` / `dedupe_versions.py` 同范式）
------------------------------------------------------------------
1. **默认 dry-run**，必须显式 `--apply`
2. **`--apply` 必须配 `--backup`**，备份已存在就拒绝覆盖
3. 装置自证：ollama 能不能连上 · 模型在不在 · 试打**一条**拿到维度
   —— 任一条不过 `return 2`（**不写一个字节**），不报「已完成」
4. **断点续跑**：`LEFT JOIN embeddings` 跳过已算过的块
5. 写完自检：覆盖率 · `dim` 一致性 · 抽样余弦 · `chunks` 逐位不变
6. 批量大小 `--batch` 可调；单条失败**不吞**：计数并在末尾报出来
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple
import logging
logger = logging.getLogger(__name__)

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

# ⚖⚠ 粗筛模式**只有一份**（`core/sections.py`）⇒ 别再抄第二遍。
# ⚠⚠ **这一行必须在上面那三行之后** ⛔ —— 本脚本是可以**独立**跑的
#   （`python3 scripts/papers/backfill_embeddings.py` ⇒ `sys.path` 里只有 `scripts/`）
#   ⇒ ⚠ 把它放在 path 引导**之前** ⇒ `ModuleNotFoundError: No module named 'core'`
#   ⇒ ⇒ 判据 `tests/scripts/test_backfill_embeddings.py` 当场 10 条红。
from core.sections import REFERENCE_SECTION_LIKE

DEFAULT_URL = "http://127.0.0.1:11434"
DEFAULT_MODEL = "bge-m3"
# ⚠ 只读**基线**连接等的时长（2026-10-11）。理由见 main() 里那段注释：
#   要跨过 `backfill_proceedings.COMMIT_EVERY=20` 造成的 ~18 秒写锁，
#   而那个时长随网络抖动 ⇒ 阈值取够大的值，不按实测值钉。
BASELINE_BUSY_TIMEOUT_MS = 60_000          # ⚠ 必须与 `PaperRetriever.embed_model` 一致


def md5(p: Path) -> str:
    h = hashlib.md5(usedforsecurity=False)
    with p.open("rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


#: 备份完整性自证要核的行数。挑「够大且便宜」的表：
#: `chunks` 覆盖全部正文（`papers` 可能被在线抓取单独改动）。
_BACKUP_PROBE_SQL = "SELECT COUNT(*) FROM chunks"


def _snapshot_backup(db_path: Path, bk: Path) -> None:
    """把整库拷成一份**含 WAL 内容**的一致快照。

    ⚠⚠ 为什么不能用 `shutil.copy2`：真库是 `journal_mode=wal`，
    未 checkpoint 的页只在 `papers.db-wal` 里。主库拷出来可能是空壳。
    判据 `tests/scripts/test_backup_wal_completeness.py`。

    ⚖⚠ **2026-10-23（D62）：实现已收进 `db/backup.py`** ——
    这里原来有**自己的一份**（`Connection.backup()` 那一套）
    ⇒ ⇒ 与 `db/backup.py` 是**同一个策略的两份实现** ⇒ ⇒ 将来必然漂
    ⇒ ⇒ **收成那一份**，本函数只做转发（名字保留 ⇒ 判据与调用点不用改）。

    `Connection.backup()` 是 SQLite 自己的页级拷贝 API：
    · 会把 WAL 里的页一并写进目标
    · 对并发读者**不阻塞**（不像 `wal_checkpoint(TRUNCATE)` 要等读者）
    · 产出的是**逻辑相同**的文件（不是字节相同）
    """
    from db.backup import snapshot_backup as _impl
    _impl(db_path, bk)



def verify_backup_snapshot(db_path: Path, bk: Path) -> tuple:
    """判备份**逻辑**上够不够格当回滚点。返回 ``(ok, 说明)``。

    ⚠⚠ 为什么不能比字节 md5：`backup()` 产出的文件与源**逻辑相同、
    字节不同**（页序、freelist、页头计数都可能不同）
    ⇒ 拿 md5 比必然不等 ⇒ 那道守卫要么恒红要么被绕过。

    判据三条，任一不过就是「备份不能用」：
      1. `PRAGMA integrity_check` = ok（文件本身没坏）
      2. 备份能读到 `chunks` 表（**这一条直接抓 copy2 的空壳**）
      3. 行数与源一致（内容没少）

    ⚖⚠ **2026-10-23（D62）：实现已收进 `db/backup.py`** ——
    这里原来有**自己的一份**（三条判据）⇒ ⇒ 两份实现必然漂
    ⇒ ⇒ **收成那一份**，本函数只做转发（名字保留 ⇒ 判据与调用点不用改）。
    """
    from db.backup import verify_backup_snapshot as _impl
    return _impl(db_path, bk, probe_sql=_BACKUP_PROBE_SQL)


def _stamp(epoch: Optional[float] = None) -> str:
    """墙钟时间戳。**所有**进度行与 receipt 都用它。"""
    return time.strftime("%Y-%m-%d %H:%M:%S",
                         time.localtime(epoch if epoch is not None else time.time()))


# 最近一次成功写出的 receipt 载荷。给顶层兜底用 ——
# `main()` 里的 `receipt` 是局部变量，异常冲出时拿不到，
# 于是崩溃就只能靠人去读 traceback 猜「停在第几批」。
_LAST_RECEIPT: dict = {}


def write_receipt(path: Optional[str], payload: dict) -> None:
    """原子写心跳 receipt（写临时文件再 `replace`，读者永远看不到半截文件）。

    ## 为什么要有它（2026-10-07 实测）

    上一轮回填**静默死了 6 小时没人发现**。事后能拿到的只有日志，
    而日志里每一条进度行都是裸 `print(..., flush=True)` ——
    **没有时间戳、没有已耗时** ⇒ 日志本身答不出「它是什么时候停的」，
    只能靠文件 mtime 反推，而 mtime 只给「最后一次写」，
    与「最后一次**前进**」在刷不出批的卡死场景下是两件事。

    更要紧的是**活着的时候也看不出来**：`done/total` 一直停着不动
    和「正在跑，只是这批慢」，在无时间戳的日志里长得一模一样。

    ⇒ receipt 每批刷新一次，携带**墙钟**与 `done`，看的人一眼能分：
      `updated_at` 距今多久（还活着吗）+ `done` 变没变（真的在前进吗）。

    ⚠ **`updated_at` 新 ≠ 在前进**。所以 `done` / `elapsed_s` 必须在里面，
      让人能自己算「上一批到这一批用了多久」，而不是只看一个心跳时间。
    """
    if not path:
        return
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    body = dict(payload)
    body["updated_at"] = _stamp()
    body["updated_epoch"] = round(time.time(), 3)
    _LAST_RECEIPT.clear()
    _LAST_RECEIPT.update(body)
    tmp = p.with_name(p.name + ".tmp")
    try:
        tmp.write_text(json.dumps(body, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        tmp.replace(p)          # 同一文件系统上的 rename 是原子的
    except OSError as e:
        # receipt 写不出去**不能**让回填停下来 —— 它是诊断件，不是数据。
        print("    ⚠ receipt 写不出去（%s: %s），继续" % (type(e).__name__, e),
              file=sys.stderr, flush=True)


def fingerprint(conn: sqlite3.Connection) -> Tuple[int, int, str]:
    """`chunks` 的可复现指纹：行数 / 文本总长 / 内容哈希。

    ⚠ 用**内容**而不是行数：只删一行再加一行，行数不变。
    """
    import hashlib as _h
    n, total = 0, 0
    dig = _h.sha256()
    for cid, text in conn.execute("SELECT id, text FROM chunks ORDER BY id"):
        n += 1
        total += len(text or "")
        dig.update(("%d\x00" % cid).encode())
        dig.update((text or "").encode())
        dig.update(b"\x01")
    return n, total, dig.hexdigest()


def post_json(url: str, payload: dict, timeout: int = 180) -> dict:
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _unpack(data: dict, n_want: int, oai: bool) -> List[List[float]]:
    """从批量响应里取出向量列表，**按请求顺序**。

    ⚠⚠ OpenAI 形状（`/v1/embeddings`）每条带 `index`，**不能假设响应顺序
    等于请求顺序**。真要错了就是：把 A 的向量写进 B 的 chunk_id，
    **一条错都不报**，只是检索质量莫名其妙变差 —— 而这种错在库里
    长得和正确的向量一模一样（维度对、非零、L2=1）。
    ⇒ 显式按 `index` 归位；没有 `index` 才信任数组顺序。
    """
    if oai:
        items = data.get("data") or []
        if len(items) != n_want:
            return []
        if all(isinstance(it, dict) and "index" in it for it in items):
            items = sorted(items, key=lambda it: it["index"])
            if [it["index"] for it in items] != list(range(n_want)):
                return []      # index 不是 0..n-1 的排列 ⇒ 别猜，报失败
        vecs = [it.get("embedding") if isinstance(it, dict) else None
                for it in items]
    else:
        vecs = data.get("embeddings") or []
        if len(vecs) != n_want:
            return []
    if not vecs or any(not v for v in vecs):
        return []
    return vecs


def _trunc_reason(base: str) -> str:
    """截断到底该归因给谁。

    ⚠⚠ 2026-10-07 实测推翻了这句旧文案「后端上限 512 token」——
    **512 是 llama-server 的 `-ub` 物理批默认值，不是模型上限**。
    而且 **token 预算跨条目累加**，所以它也不是「单个块太长」：
    实测真库中位块（1300–1500 字符 ×16 条）整批只要 **527 token**，
    只比默认 512 多 3% 就被拒 ⇒ 真库最典型的块在默认配置下**全被拒**。

    ⇒ 归因错了，后果是**没法处置**：说「模型上限」会让人以为无解，
    说「部署参数」就有一条命令能修（`-ub 2048`，
    见 `scripts/ops/install_embed_server.py`）。
    """
    port = str(base.rsplit(":", 1)[-1]).split("/")[0] if ":" in base else "?"
    return ("整批 %s token 超后端物理批（-ub）；"
            "这不是模型上限 —— 服务端带 -ub 2048 即可"
            "（端口 %s）" % (_probe_ubatch_hint(base), port))


def _probe_ubatch_hint(base: str) -> str:
    """尽量报出后端当前的物理批。

    ⚠ 实测：`/props` 里**根本没有 batch 字段**（只有 `total_slots` 等），
    所以这里**不能报 batch 值** —— 报了就是编的。
    ⇒ 退回报 `total_slots`，那才是 `/props` 真的给的。
    """
    try:
        import json as _json
        import urllib.request
        with urllib.request.urlopen(base + "/props", timeout=3) as r:
            d = _json.loads(r.read())
        slots = d.get("total_slots")
        if slots is not None:
            return "端点 total_slots=%s（/props 不暴露 batch 值）" % slots
    except Exception as _exc:                                        # noqa: BLE001
        logger.debug("Ignored error in %s: %s", __name__, _exc)
    return "?（/props 不可用）"


def embed_batch(base: str, model: str, texts: Sequence[str],
                timeout: int = 180, oai: bool = False,
                force_cpu: bool = False,
                path: str = "") -> List[List[float]]:
    """批量取向量。

    ⚠⚠⚠ 2026-10-10 修：`path` 是**探测出来的真实端点**。
      原来端点是从 `oai` **反推**的
      （`"/v1/embeddings" if oai else "/api/embed"`），
      而 `core.embed_limits.detect_backend` **早就给出了**
      `endpoint` 字段 —— 实测 zju-46 的 `emb_server_v2.py`：

          /api/embeddings  -> 200      /api/embed  -> 404

      `detect_backend` 判 `kind=ollama`（⇒ `oai=False`）
      ⇒ 反推出 `/api/embed` ⇒ **每批都 404**，
      只有某块失败才走那条带正确路径的 `embed_one` 兜底。
      ⇒ 探测到的答案被主路径丢掉了；变量甚至叫 `_path`，读起来像在用。

      不传 `path` 时才退回旧的 `oai` 反推（保持旧调用方行为不变）。

    ⚠ 端点形状按 `oai` 分（`core.embed_limits.detect_backend` 给出）：
      · `oai=False` = ollama 原生：`/api/embed`（**`input`** 数组）
      · `oai=True`  = llama-server：`/v1/embeddings`（OpenAI 形状，
        `{"input": [...]}` 数组，**同样支持批量**）

      ⚠ 2026-10-06 更正：原来这里写成「llama-server 只有单条端点，
      逐条回退仍然打同一个口」—— 那是**想当然**。实测它同样吃 `input`
      数组：逐条 4.70 条/s vs 批量 n=16 **12.43 条/s**（2.6×）。

    ⚠ 回退是**逐条**的，所以一旦发生回退要明确告诉用户，
    否则「46881 块 40 分钟」会被误读成批量端点也这么慢。

    ## 截断口径（2026-10-06 改）

    原来这里**一个字符都没截**，而后端的真实上限是 **512 token** ——
    实测真库 46881 个块里 **9.8%（4600 条）**超过它，于是这批 100% 500，
    然后被调用方的 `except` 计成「这一批失败」继续下一批。
    ⇒ 回填跑完看起来「成功」，而那 4600 条**永远缺向量**。

    现在两条路都走 `core.embed_limits` 的**阶梯降级**，
    并把实际用掉的字符上限报出来 —— **不静默丢内容**。

    ## `force_cpu`（2026-10-06 补）

    ollama 的 Metal 分配失败时，请求级 `options: {"num_gpu": 0}` 是**唯一
    不用重启 ollama 就能试的办法**，所以由这里试、而不是让用户去猜。

    ⚠ 但**它经常不生效**，原因要说清：新版 ollama 把推理放进一个内部
    llama-server 子进程，报错是 `llama-server process has terminated`
    ⇒ **崩在启动时**，请求里的 `num_gpu` 还没被读到。
    实测 2026-10-06（M4 Pro 48GB）：`/api/embed` 默认、`/api/embed` +
    `num_gpu=0`、`/api/embeddings` + `num_gpu=0`、`keep_alive=0` + `num_gpu=0`
    —— **四种全挂，报错逐字相同**。那种情形下只能带 `OLLAMA_NUM_GPU=0`
    重启 ollama，`selfcheck` 会把这两件事分开报。
    """
    from core.embed_limits import (TRUNCATION_LADDER, classify_error, clip,
                                   embed_one)

    extra = {"options": {"num_gpu": 0}} if force_cpu else {}
    if extra:
        print("    ⚠ 强制 CPU 推理（options.num_gpu=0）", file=sys.stderr)

    # ── 批量端点（两条后端都走）────────────────────────────────────────
    # ⚠⚠ 2026-10-06 实测：原来 `if not oai:` 把 llama-server 排除在批量之外，
    #   而它**同样支持** `/v1/embeddings` 的 `input` 数组
    #   （实测 M4 Pro 纯 CPU：逐条 4.70 条/s vs 批量 n=16 **12.43 条/s**，
    #   2.6×；全量 47701 块 2.82 小时 → **1.07 小时**）。
    #   「llama-server 只有单条端点」是**想当然**，不是实测。
    #   ⇒ 现在两种形状都先试批量，失败才逐条回退。
    # ⚠ 2026-10-10：`path` 优先（探测出来的真实端点）；不给才按 oai 反推。
    endpoint = path or ("/v1/embeddings" if oai else "/api/embed")
    for limit in TRUNCATION_LADDER:
        clipped = [clip(t, limit) for t in texts]
        try:
            data = post_json(base + endpoint,
                             dict({"model": model, "input": clipped}, **extra),
                             timeout)
            vecs = _unpack(data, len(texts), oai)
            if vecs:
                n = sum(1 for a, b in zip(texts, clipped) if len(a) != len(b))
                if n:
                    print("    ⚠ 这一批 %d/%d 条被截到 %d 字符"
                          "（%s）" % (n, len(texts), limit, _trunc_reason(base)),
                          file=sys.stderr)
                return vecs
            raise ValueError("embeddings 数量对不上")
        except Exception as e:                                  # noqa: BLE001
            if classify_error(e) != "too_large":
                break            # 不是「太长」⇒ 再截也没用
    print("    ⚠ 批量端点不可用，回退逐条", file=sys.stderr)

    # ⚠ 2026-10-10：逐条兜底也优先用探测出的 `path`。
    #   原来这里硬编码 `oai ? "/v1/embeddings" : "/api/embeddings"` ——
    #   对 zju-46 恰好对，但对「只有 /api/embed 的 ollama」会 404。
    _fallback_path = path or ("/v1/embeddings" if oai else "/api/embeddings")
    out: List[List[float]] = []
    for t in texts:
        vec, _clipped, err = embed_one(base + _fallback_path,
                                       model, t, timeout, oai=oai)
        if vec is None:
            raise RuntimeError("embedding 失败：%s" % err)
        out.append(vec)
    return out


def probe_ollama(base: str, model: str) -> Tuple[bool, str, Optional[int]]:
    """装置自证：后端是哪种 · 服务通吗 · 模型在吗 · 试打一条拿到维度。

    ⚠ 2026-10-06：认后端用 `core.embed_limits.detect_backend`，与
    `app.backend.installer.probe_embed_backend` **同一份实现** ——
    这两处原本各写一份，恰好是「同一个问题几个地方各说各话」那一族。
    """
    from core.embed_limits import detect_backend, model_present

    be = detect_backend(base)
    if be.kind not in ("ollama", "llama-server"):
        return False, "装置不通过：%s" % (be.error or be.kind), None
    present, why = model_present(be, model)
    if not present:
        return False, why, None
    try:
        v = embed_batch(base, model, ["装置自证：gradient descent"], oai=be.oai,
                        path=be.endpoint)
    except Exception as e:                                  # noqa: BLE001
        from core.embed_limits import classify_error, looks_like_gpu_failure
        detail = str(e)
        if classify_error(e) != "load_failed" or not looks_like_gpu_failure(detail):
            return False, "试打一条失败：%s: %s" % (type(e).__name__, detail), None
        # ② 请求级 CPU 回落：唯一不用重启 ollama 就能试的办法
        try:
            v = embed_batch(base, model, ["装置自证：gradient descent"],
                            oai=be.oai, force_cpu=True, path=be.endpoint)
        except Exception as e2:                             # noqa: BLE001
            d2 = str(e2)
            # ⚠⚠ 两种失败要分开说，它们要用户做的事**完全不同**：
            #   崩在 `llama-server process has terminated` ⇒ 崩在**启动时**，
            #   请求级 num_gpu 根本没被读到 ⇒ 只能带 `OLLAMA_NUM_GPU=0` 重启 ollama；
            #   只是这一条 500 ⇒ 才可能还有别的读法。
            #   合成一句「换小模型/调上下文/调量化都没用」会把用户
            #   支到「换个更小的嵌入模型」上 —— 而实测真因是 Metal **设备**不可用
            #   （连 4096 字节都分不出来），换模型一点用没有。
            if "llama-server process has terminated" in d2:
                return False, (
                    "试打一条失败：**Metal 设备不可用**（不是模型太大）——"
                    "实测连 `failed to allocate Metal buffer of 4096 bytes` 都分不出来。\n"
                    "  已试过并**都无效**：`/api/embed` 默认、`/api/embed` + options.num_gpu=0、"
                    "`/api/embeddings` + num_gpu=0、keep_alive=0 + num_gpu=0。\n"
                    "  无效的原因：报错是 `llama-server process has terminated` ⇒ "
                    "**崩在启动时**，请求里的 num_gpu 还没被读到。\n"
                    "  ⇒ 只能带环境变量重启 ollama：`OLLAMA_NUM_GPU=0 ollama serve`\n"
                    "  原始报错：%s" % detail), None
            return False, ("试打一条失败：GPU 分配失败，"
                           "且请求级 CPU 回落也没救回来：%s" % d2), None
        return True, ("%s %s · 模型 %s · 维度 %d"
                      "（**已自动切到 CPU 推理** options.num_gpu=0）"
                      % (be.kind, base, model, len(v[0]))), len(v[0])
    if not v or not v[0]:
        return False, "试打一条返回空向量", None
    return True, ("%s %s · 模型 %s · 维度 %d%s"
                  % (be.kind, base, model, len(v[0]),
                     "（纯 CPU 后端）" if be.oai else "")), len(v[0])


def pack(vec: Sequence[float], dtype: str = "fp32") -> bytes:
    """向量 → blob。

    ⚠ 原来写的是 `struct.pack("%df", *vec)` —— **没有字节序前缀**，
    那是**本机**字节序。本机是小端所以一直对，但换个机器读就是垃圾，
    而行数 / dim / 模长自检**全都还是绿的**。
    ⇒ 交给 `core.embed_codec`，字节序在此固定为小端。
    """
    from core.embed_codec import pack as _pack
    return _pack(vec, dtype)


def _oai_hint(base: str) -> bool:
    """这个端点是不是 OpenAI 形状（`/v1/embeddings` + `input`）。

    ⚠ **故意容错**：`detect_backend` 可能抛（如判据里用异常中断流程）。
    拿不到就按 ollama 原生形状猜——猜错的后果**只是这条容量提示不准**，
    不该让整轮回填崩掉。⚠ 这一点是被判据 K1 逼出来的：它用
    `detect_backend` 抛异常来中断 `main()`，而容量检查若无条件调它，
    会在 `--reembed` 删除向量**之前**就炸掉 ⇒ 那条判据直接测不到删除。
    """
    try:
        from core.embed_limits import detect_backend
        return bool(detect_backend(base).oai)
    except Exception:                                       # noqa: BLE001
        return False


def probe_long_chunk_capacity(base: str, model: str,
                              oai: bool, timeout: int,
                              conn=None) -> List[str]:
    """⚠⚠ **开跑前**说破「这个后端会不会把长块截断」（2026-10-07 加）。

    ## 为什么必须有这条

    `probe_ollama` 的自证文本是「装置自证：gradient descent」（**11 字符**）。
    它验的是「服务通吗/模型在吗/维度对吗」，**对这个后端能吃多长一无所知**。
    ⇒ 于是脚本对着「能吃 11 字符」的后端，放心把 2068 字符的真实块
    全截到 800 去跑——**跑 3 小时才有人发现全是废向量**。

    ⚠ **不能用「后端拒收」来判**：`embed_one`/`embed_batch` 沿
    `TRUNCATION_LADDER` 降级（8000→2000→800→500），后端拒收 8000 时它
    **不抛异常，而是静默降到 800 然后成功返回** ⇒ 拒收永远测不出来。
    唯一能反映真实行为的信号是 `clipped_at`：`clipped_at < len(text)`
    才算**真被截断**（`clipped_at` 记的是当级 limit 本身，
    文本短于该级时它也记那个 limit，所以不能只看它非零）。

    实测（2068 字符真实块）：
        默认 `-ub` 实例  -> clipped_at=800  ⇒ 真截断
        `-ub 2048` 实例 -> clipped_at=8000 ⇒ 原样通过
    """
    from core.embed_limits import embed_one
    # ⚠⚠ 探针文本必须**取自真库的真实块**，且**足够长**（2026-10-07 实测栽过两次）：
    #   ① 合成短串会**系统性高估**后端能力 —— 2000 字符的合成文本在
    #      默认 `-ub` 实例上「原样通过」，而同样长度附近的**真实**块被截到 800。
    #      （token 密度不同 ⇒ 合成文本的 token 数偏少 ⇒ 探针偏乐观。）
    #   ② 探针长度必须**长于后端真实上限**，否则测出来的是「没触发降级」
    #      而不是「能吃多长」——2000 字符测不出默认实例（它 4000 才降级）。
    # ⇒ 取真库里最长的那条真实块（上限附近），这才是生产数据的真实形状。
    text = _probe_text_from_db(conn) if conn is not None else None
    if not text:
        # ⚠ 必须**够长**（6000 字符）：太短（如 2000）在默认 -ub 实例上
        #   会「恰好通过」，测不出真上限 —— 探针长度必须长于被测上限。
        text = ("The attention mechanism computes scaled dot product attention "
                "between query key and value projections in the decoder layer. ") * 120
    try:
        vec, clipped_at, err = embed_one(
            base + ("/v1/embeddings" if oai else "/api/embeddings"),
            model, text, timeout, oai=oai)
    except Exception as e:                                  # noqa: BLE001
        return ["  · 长块容量：试打失败（%s: %s）——**无法判断会不会截断**"
                % (type(e).__name__, str(e)[:80])]
    if vec is None:
        return ["  · 长块容量：试打失败（%s）——**无法判断会不会截断**"
                % (str(err)[:100])]
    if clipped_at and clipped_at < len(text):
        return _truncation_report(conn, len(text), clipped_at)
    return ["  · 长块容量：%d 字符真实块 **整条通过** ✓（不截断）" % len(text)]


def _truncation_report(conn, probe_len: int, clipped_at: int) -> List[str]:
    """截断报告：**说清有几个块受影响**，不把一条探针的性质推广到全体。

    ## ⚠⚠ 2026-10-12 重写：分界线是 `clipped_at` **本身**，不是「被拒的那一档」

    `embed_one` 的循环是 `for limit in ladder: body = clip(text, limit); 发出去`
    ⇒ **实际送进后端的文本永远是 `clip(text, clipped_at)`**，无论有没有降级：

        clipped_at=8000（不降级）⇒ 实际上限 8000 ⇒ `len>8000` 的块被截
        clipped_at=2000（降级过）⇒ 实际上限 2000 ⇒ `len>2000` 的块被截

    之前这里用 `_rejected_rung(clipped_at)` 返回「被拒的更长档」，**两个场景都不是**：
        8000 → None（说「谁都不受影响」）· 2000 → 8000（说只有 `len>8000`）

    ⚠ 后者在「降级」场景下会**少报 63 倍**（`len>2000`=3290 被说成 53）；
    ⚠ 前者在本轮这个**真实场景**里报「**没有任何块会因它被截断**」——
    ⚠⚠ 而 `embed_one` 的入口已经判过 `clipped_at < len(text)`，**截断明明发生了**
    （探针 14880 字符 → 只吃到 8000）。真库实测 `len>8000` 有 **53** 个块，
    ⚠⚠ 且**全都已有向量**（全是半截向量）。
    ⚠⚠ 更糟的是同一个文件的 docstring 里写着「真正受影响的 `len>8000` 只有 54 个」
    ⇒ 那句话**当场否掉了这条报告**。
    ⚠ 这是本项目「假绿灯」的第 N 例：**探针测出了坏信号，结论字段把它翻译成了好消息。**

    ## ⚠⚠ 所以**不要建议「重算就好」**

    `--reembed` 走的是**同一条阶梯** ⇒ 后端还这样拒收就会落在同一档
    ⇒ 重算一遍结果逐位相同，只是白花时间。要真修只能让后端吃更长
    （ollama 侧是服务/模型的上下文上限，客户端改不了）。
    """
    lines = [
        "  · 长块容量：⚠ **会截断** —— %d 字符的真实块最终只吃到 %d 字符"
        % (probe_len, clipped_at),
        "     ⇒ `embed_one` 是 `clip(text, %d)` **先砍再发** ⇒ **实际上限就是 %d**，"
        % (clipped_at, clipped_at),
        "     ⇒ 受影响的是 **`LENGTH(text) > %d`** 的块（`len<=%d` 原样通过）。"
        % (clipped_at, clipped_at),
    ]

    n_affected = n_total = n_have_vec = None
    if conn is not None:
        # ⚠⚠ 两个 try，**不能合成一个**：
        #   `embeddings` 表在某些 fixture / 老库里可能不存在，
        #   而一个子查询抛异常会把**同 try 里的另外两个数一起拖成 None**
        #   ⇒ 连「有多少块受影响」都报不出来（实测踩到）。
        #   各自独立降级：拿不到半截数 ≠ 拿不到受影响数。
        try:
            n_affected = conn.execute(
                "SELECT count(*) FROM chunks WHERE LENGTH(text) > ?",
                (clipped_at,)).fetchone()[0]
            n_total = conn.execute(
                "SELECT count(*) FROM chunks").fetchone()[0]
        except Exception:                                   # noqa: BLE001
            n_affected = n_total = None
        try:
            n_have_vec = conn.execute(
                "SELECT count(*) FROM chunks ch WHERE LENGTH(ch.text) > ? "
                "AND EXISTS(SELECT 1 FROM embeddings e WHERE e.chunk_id=ch.id)",
                (clipped_at,)).fetchone()[0]
        except Exception:                                   # noqa: BLE001
            n_have_vec = None

    if n_affected is not None:
        pct = (n_affected / n_total * 100) if n_total else 0.0
        lines.append("     ⇒ 库里 `LENGTH(text) > %d` 的块共 **%d 个**"
                     "（占 %.3f%%）。" % (clipped_at, n_affected, pct))
        if n_have_vec is not None:
            lines.append("     ⇒ 其中 **%d 个已经带向量** ⇒ 这些是"
                         "**半截向量**（维度对、chunk_id 对得上，"
                         "但语义只覆盖前 %d 字符）。"
                         % (n_have_vec, clipped_at))
        if n_affected == 0:
            lines.append("     ⇒ 实际上一个都没有 ⇒ 本条不影响任何东西。")
        else:
            lines.append(
                "     ⇒ ⚠ **重算救不了**：`--reembed` 走的是**同一条阶梯**，"
                "只要后端还这样拒收就会落在同一档 %d，结果逐位相同。"
                "要真修只能让**后端**吃更长。" % clipped_at)
    else:
        lines.append("     ⇒ ⚠ 统计不到受影响块数（拿不到库连接），"
                     "**别据此决定任何事**。")
    return lines


def _probe_text_from_db(conn) -> Optional[str]:
    """取真库里**最长的一条真实块**当探针（与生产数据同分布）。"""
    try:
        row = conn.execute(
            "SELECT text FROM chunks WHERE text IS NOT NULL "
            "ORDER BY LENGTH(text) DESC LIMIT 1").fetchone()
    except Exception:                                       # noqa: BLE001
        return None
    return (row[0] if row else None)


def worker_count(requested: int, n_rows: int, server_slots: int = 4,
                 kind: str = "llama-server") -> int:
    """并发批数。

    ⚠ 2026-10-06：变异台把 `max_workers` 改成 1 时**一条判据都没红** ——
    并发度退化是完全静默的，而它正是「14 小时」与「2 小时」的区别。
    那个坑的成因是：`main()` 里内联算的 worker 数没法被单测碰到。
    ⇒ 抽成函数，于是「至少并发几路」变成一条可断言的事实。

    上限取 `server_slots`：llama-server 的 `--parallel N` 就 N 个槽，
    多发的请求只是排队。超过槽位数并不会更快，只会多占内存。

    ## ⚠⚠ 2026-10-09：**槽位上限只对 llama-server 成立**
    原来无脑 `min(requested, n_rows, server_slots)`，理由就是上面那句。
    **那个理由对 ollama 是错的** —— ollama 没有槽位这回事，而本项目在
    zju-46 上跑的是 `emb_server_v2.py`（ollama 形状、内部自带微批）。
    那台服务按 `EMB_BATCH` 攒批（默认 16），**并发越高、批次越容易攒满**，
    多发的请求不是排队，而是**正好喂满 GPU**。

    实测（zju-46，600 条真实块，同一台服务，只改客户端并发）：

        并发 4（当时的默认）   30 秒    20 条/秒
        并发 8                20 秒    30 条/秒
        并发 16               16 秒    38 条/秒
        并发 32               14 秒    43 条/秒
        并发 64 / 128         13 秒    46 条/秒   ← 拐平

    ⇒ 被 `server_slots=4` 夹掉的那一半吞吐，**是判据钉出来的**：
    `tests/core/test_backfill_backend.py` 里那句
    `assert wc(8, 100) == 4, "8 路请求应当被槽位数（4）夹住"`
    对 ollama 而言是一条**建立在错误前提上**的判据。

    ⇒ 现在按后端分流：`llama-server` 保留槽位上限；其余（ollama / 其它
    HTTP 后端）**不按槽位夹**，只受请求数与行数约束。
    """
    if requested <= 0:
        return 1
    if n_rows <= 0:
        return 1
    cap = max(1, server_slots) if kind == "llama-server" else requested
    return max(1, min(requested, n_rows, cap))


#: **不参与向量化**的段名（按小写比较）。
#:
#: ⚠ 为什么有这张表：参考文献列表里装的是
#: 「1. Rescorla, R. A. & Wagner, A. R. A Theory of Pavlovian Conditioning...」
#: 这类**引用串**，没有可检索的语义。实测（2026-10-11，zju-46 单卡 A6000）
#: 它们占 ACL 缺口的 **59299/297026 = 20.0%**、91.8 M 字符。
#: 向量化它们 = 拿算力和空间换一堆「这里引用了 [12]」这种召回噪声。
#: ⚠ 而且这不是「优化」而是**已在发生的缺陷**：库里已有 6252 条这样的向量，
#: 其中 6095 条来自 arxiv。
#:
#: ⚠⚠ **空/NULL 段名不在此表内，这是硬要求不是偏好**：
#: 实测库里 10189 篇「只有 1 块」的论文，那一块 section 是空名、内容是
#: 800+ 字的**真摘要** —— 那是它们唯一的可检索内容。
#: 把空段名一并排除，这 10189 篇会直接归零
#: （与「`clear_healed` 把 `if not lost: return` 提前、告警永久挂着」同族）。
NON_SEMANTIC_SECTIONS: Tuple[str, ...] = (
    "references", "reference", "bibliography", "参考文献",
)

#: ⚠⚠ **这只是粗筛，不是权威口径。**（2026-10-12）
#:
#: `SQL ... NOT IN (...)` 只能做**等值**匹配，而论文的参考文献小节常写成
#: 「23 References」「8. REFERENCES」「7. References」「References 635」
#: 这种**带编号/带页码尾巴**的形态 —— 等值表一条都匹配不上。
#:
#: 权威口径是 `core.sections.is_reference_section`（正则全匹配，
#: 真库实测认 **17 种**形态，本表只有 4 种，是**严格子集**）。
#:
#: ⚠⚠ 这不是「差 0.07%」的小事，它是一条**回归通道**：
#:   `db/arxiv_source._replace_chunks` 等三条入库路径已改用权威正则，
#:   那些块入库时**没有**向量；而本脚本的候选选择仍按等值表
#:   ⇒ 下一轮回填会把它们**重新灌上噪声向量**，
#:   刚修好的入库排除被自己undo。真库实测：等值表漏掉 76 个块，
#:   其中 **33 个段名是「23 References」**这种带编号形态。
#:
#: ⇒ 真正的判据在 Python 侧（`_refine_non_semantic_rows` / `non_semantic_chunk_ids`），
#:   这里的 SQL 只负责**少读**。
#:   ⇒ 下面的 `LIKE` 模式**不能照抄字面**再抄错一次。
#:     ⚠⚠ 第一版我把 `%ibliograph%` 写成了 `%ibliiograph%`（多一个 i），
#:     而 "bibliography" 在 "bibl" 与 "ography" 之间**只有一个 i**
#:     ⇒ 粗筛一条都匹配不上 ⇒ count 少报 1 条。
#:     既有判据 `test_count_matches_prune` 当场抓住（count=2 但期望 3）。
#:     ⚠ 粗筛是「少读」的那一层，但它**必须真能读到** ——
#:     写错一个字符，它就从「优化」变成「静默漏判」。
#:     三个模式与 `indexer/search.py::_reference_chunk_ids` 的同一份保持一致。
#: ⚠⚠ 2026-10-22：**粗筛模式只有一份** ⇒ 这里不再自己抄。
#:   以前这份表在 `indexer/search.py` 与这里各抄过一遍
#:   ⇒ 而本文件自己的注释写着：「两处各写一套段名判据必然漂 —— 实测正是这么漂的」
#:   ⇒ 现在三处（检索腿 · 本脚本 · 欠账面板）都读 `core/sections.py` 那一份。
_COURSE_SECTION_LIKE: Tuple[str, ...] = REFERENCE_SECTION_LIKE


def _refine_non_semantic_rows(rows, section_index: int = -1) -> List:
    """SQL 粗筛出来的行，再用**权威**口径精判一遍。

    ⚠ 沿用 `PaperRetriever._reference_chunk_ids` 的同一套两段式
    （SQLite 没有正则，精判必须在 Python 里做；粗筛只负责少读）。
    两处各写一套段名判据必然漂 —— 实测正是这么漂的。

    ⚠⚠ `section_index` 必须**显式**传。第一版默认取 `r[-1]`，
    而候选查询 SELECT 的是 `(c.id, c.section, c.text)` ⇒ `r[-1]` 取到的
    是 **text** ⇒ 精判在**正文**上跑 ⇒ 一条 references 都过滤不掉，
    **且不报错**（返回一切正常，正是最坏的那种）。
    「取最后一项」这种写法在 SELECT 列一多就会静默取错列。
    """
    if not rows:
        return []
    from core.sections import is_reference_section
    out = []
    for r in rows:
        try:
            sec = r[section_index]
        except (IndexError, KeyError, TypeError):
            raise ValueError(
                "段名列下标 %r 越界（行长 %d）—— 精判会**静默失效**"
                % (section_index, len(r)))
        if not is_reference_section(sec):
            out.append(r)
    return out


def _rows_matching_non_semantic(rows, section_index: int) -> List:
    """精判：**是**参考文献的那些行（`_refine_non_semantic_rows` 的反面）。

    ⚠ 同样必须**显式**给 `section_index`，理由见上面那个函数。
    """
    if not rows:
        return []
    from core.sections import is_reference_section
    out = []
    for r in rows:
        try:
            sec = r[section_index]
        except (IndexError, KeyError, TypeError):
            raise ValueError(
                "段名列下标 %r 越界（行长 %d）—— 精判会**静默失效**"
                % (section_index, len(r)))
        if is_reference_section(sec):
            out.append(r)
    return out


def non_semantic_chunk_ids(conn: sqlite3.Connection,
                           sections: Optional[Sequence[str]] = None) -> List[int]:
    """库里哪些 chunk 落在参考文献小节里（**权威**口径）。

    ⚠ `sections=()` ⇒ 返回空（显式要求「一个都不排除」，
    留给「全量重算」类调用方）。
    ⚠ 拿不到 `section` 列时降级成空 —— 与 `chunks_have_column` 同一契约。
    """
    use = effective_non_semantic_sections(conn, sections)
    if not use or not chunks_have_column(conn, "section"):
        return []
    where = " OR ".join(["LOWER(COALESCE(c.section,'')) LIKE ?"]
                        * len(_COURSE_SECTION_LIKE))
    try:
        rows = conn.execute(
            "SELECT c.id, c.section FROM chunks c WHERE " + where,
            [p.lower() for p in _COURSE_SECTION_LIKE]).fetchall()
    except sqlite3.Error:
        return []
    # ⚠ section_index=1：行是 (c.id, c.section)
    return [r[0] for r in _rows_matching_non_semantic(rows, 1)]


def section_exclusion_sql(alias: str = "c",
                          sections: Sequence[str] = NON_SEMANTIC_SECTIONS) -> str:
    """按段名排除的 SQL 片段（含前导 AND）。

    ⚠ `COALESCE(...,'')` 让 NULL 落成空串 ⇒ `'' NOT IN (...)` 为真
    ⇒ **空段名的块一律保留**。上面那条硬要求的落点就在这里。
    """
    if not sections:
        return ""
    marks = ", ".join("?" * len(sections))
    return (" AND LOWER(TRIM(COALESCE(%s.section,''))) NOT IN (%s)"
            % (alias, marks))


def chunks_have_column(conn: sqlite3.Connection, column: str) -> bool:
    """`chunks` 表有没有这一列。

    ⚠⚠ 2026-11-11 实测栽在这：排除 References 的 SQL 直接写死
    `COALESCE(c.section,'')`，而 `tests/scripts/test_backfill_embeddings.py`
    造过一个**只有 (id, text) 两列**的精简 schema ⇒ `no such column: c.section`
    把整条判据打红。

    ⚠ 这里的教训不是「fixture 写错了」，而是**新代码不许假设列存在**：
    真实库里 `chunks.section` 是后来加的，老库/迁移中的库未必有。
    拿不到该列时**降级成「不排除」**（旧口径，仍能跑完），
    而不是崩 —— 崩掉的是「体检 + 回填 + 判据」三件事。

    ⚠⚠⚠ 而「拿不到」有**两种**截然不同的成因，必须分开，否则就是假绿灯：
      ① `PRAGMA` 正常返回、`section` 不在里面 ⇒ 老库，**降级是对的**
      ② `PRAGMA` 自己抛异常（连接已关 / 文件不存在 / 权限）
         ⇒ **这是「量不到」，不是「没有」**
    ⚠ 第一版把两种都 `return False`，结果连接被 `ro.close()` 关掉之后
      静默报「已存在 0 条向量」，而真值是 **64691**。
      与「恒绿不是绿，是量不到东西」同一族：
      **「没检查」和「检查了、没有」在输出里必须长得不一样。**
    """
    try:
        return any(r[1] == column
                   for r in conn.execute("PRAGMA table_info(chunks)"))
    except sqlite3.Error as e:
        # ⚠ 量不到 ⇒ 显式说出来，绝不冒充「没有这一列」
        raise RuntimeError(
            "读 chunks 表结构失败（%s: %s）——"
            "这**不是**「库没有 section 列」，而是量不到。"
            "降级成「不排除」会把真值悄悄变成 0。" % (type(e).__name__, e))


def effective_non_semantic_sections(
        conn: sqlite3.Connection,
        sections: Optional[Sequence[str]] = None) -> Tuple[str, ...]:
    """按库的实际 schema 决定要不要排除 —— 缺 `section` 列就退回旧口径。"""
    use = NON_SEMANTIC_SECTIONS if sections is None else tuple(sections)
    if use and not chunks_have_column(conn, "section"):
        return ()
    return use


def select_missing_chunk_candidates(
        conn: sqlite3.Connection, model: str = DEFAULT_MODEL,
        sections: Optional[Sequence[str]] = None) -> List:
    """选出「该模型下还没有向量」的块，按 chunk id 升序。

    ⚠ 抽成函数的原因：`main()` 里内联的 SQL **没法被单测碰到** ——
    并发度退化那次就是这么静默通过的（见 `worker_count` docstring）。
    这次要在判据里钉「References 块不进候选集」，它必须先可测。

    `sections=None` ⇒ 用 `NON_SEMANTIC_SECTIONS` 默认表；
    `sections=()` ⇒ **一个都不排除**（留给「旧口径重算」这类调用方）。
    """
    use = effective_non_semantic_sections(conn, sections)
    # ⚠⚠ **不许假设 `section` 列存在**（`chunks_have_column` 的 docstring
    #   记的就是这一刀）：老库/迁移中的库只有 (id, text)。
    #   所以选列与精判都要跟着降级，而不是直接 SELECT c.section。
    has_sec = bool(use) and chunks_have_column(conn, "section")
    sql = ("SELECT c.id, %s c.text FROM chunks c "
           "LEFT JOIN embeddings e ON e.chunk_id = c.id AND e.model = ? "
           "WHERE e.chunk_id IS NULL"
           % ("c.section, " if has_sec else "")
           + section_exclusion_sql("c", use)
           + " ORDER BY c.id")
    rows = conn.execute(sql, [model] + list(use)).fetchall()
    if not has_sec:
        return [(r[0], r[1]) for r in rows]
    # ⚠⚠ SQL 的等值表只是**粗筛**：带编号的形态（"23 References"、
    #   "8. REFERENCES"、"References 635"）一条都匹配不上 ⇒ 必须在这里
    #   用**权威**正则再筛一遍，否则它们会被向量化成噪声向量。
    # ⚠ section_index=1：行是 (c.id, c.section, c.text)
    return [(r[0], r[2]) for r in _refine_non_semantic_rows(rows, 1)]


def gap_counts(conn: sqlite3.Connection,
               model: str = DEFAULT_MODEL) -> Dict[str, int]:
    """量出「缺口」的**两个数** —— 它们**不是**一回事。

    ⚖⚠⚖ **第四十五轮实测（真库）**：旧版头条打的是 `n_chunks - have`
    ⇒ ⇒ 那个数是**全量缺口**，却**被标成了「待补」**
    ⇒ ⇒ 真库实测：全量缺口 **122,407** 而本轮待补 **11,767**
    ⇒ ⇒ **差 11 倍** ⇒ ⇒ 差的 **110,640** 条是**按设计不向量化**的
    参考文献段（见 D31）⇒ ⇒ **不是漏**。

    ⚖⚠⚖⚖ **为什么必须是两个数（后果都是实的）**：
    ① **估工作量会高估一个数量级**（按 22 块/秒算：1.5 小时 vs **9 分钟**）；
    ② ⚠⚠ 更坏：那个数让人以为**参考文献段漏了向量** ⇒ ⇒ 于是想去补它们
    ⇒ ⇒ 而本脚本自己的注释写着「否则它们会被向量化成**噪声向量**」
    ⇒ ⇒ 那是在给一个**假缺口**干活。

    ⚖⚠⚖ **同款病，第二次**：第四十五轮同一天，
    `scripts/papers/backfill_fulltext.py` 报「已有正文 3749 篇（**100.0%**）
    · 待补 **0** 篇」⇒ ⇒ 真值是 **2,512 篇待补**
    ⇒ ⇒ 两条腿、两个脚本、**同一个病**：报出来的数不是它要干的活
    ⇒ ⇒ 所以它是**这一族工具**的通病，不是某个脚本写错了。

    ⚖ **口径（唯一一份）**：
    · `gap_all`  = 该模型下**一条向量都还没有**的块数（`LEFT JOIN embeddings`）
    · `gap_todo` = **本轮真会去做**的块数（策略排掉 References 等无语义段）
      ⇒ ⇒ 用的是 `select_missing_chunk_candidates`（**同一把尺子**）
    ⇒ ⇒ 两者之差 == 「按设计不向量化且还缺向量」的块数。

    ⚠ **不许**把 `gap_all` 写成「待补」⇒ ⇒ 判据
    `tests/scripts/test_backfill_embeddings_gap_count.py` 会当场判红。
    """
    n_chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    have = conn.execute("SELECT COUNT(*) FROM embeddings WHERE model=?",
                        (model,)).fetchone()[0]
    gap_all = conn.execute(
        "SELECT COUNT(*) FROM chunks c "
        "LEFT JOIN embeddings e ON e.chunk_id=c.id AND e.model=? "
        "WHERE e.chunk_id IS NULL", (model,)).fetchone()[0]
    # ⚠⚠ **必须走 `select_missing_chunk_candidates`**（不是另写一遍 SQL）
    #   ⇒ ⇒ 「本轮待补」与真正开跑的候选集**同一个来源**
    #   ⇒ ⇒ 两处各写一遍口径 ⇒ ⇒ 必然漂（这正是本文件 docstring 记的老毛病）。
    gap_todo = len(select_missing_chunk_candidates(conn, model, sections=None))
    return {
        "chunks": int(n_chunks),
        "have": int(have),
        "gap_all": int(gap_all),
        "gap_todo": int(gap_todo),
        "non_semantic_skipped": int(gap_all) - int(gap_todo),
    }


def count_non_semantic_vectors(conn: sqlite3.Connection,
                               model: str = DEFAULT_MODEL) -> int:
    """数一数无语义段（References 等）**已经存在**多少条向量。

    ⚠⚠ 用权威口径（`non_semantic_chunk_ids`）而不是 SQL 等值表：
      等值表漏掉「23 References」「8. REFERENCES」这类带编号形态
      ⇒ 它会**低报**要删的条数（实测 64,691 vs 权威 64,767）。
      一个破坏性操作对外报的数偏小 ⇒ 用户以为删干净了，其实没删。
    ⚠ 分批 `IN`（每批 500）：真库有 10 万+ 个 id，SQLite 的绑定变量
      上限（999 / 32766）会被一次 IN 撑爆。
    """
    ids = non_semantic_chunk_ids(conn)
    if not ids:
        return 0
    total = 0
    for i in range(0, len(ids), 500):
        batch = ids[i:i + 500]
        total += conn.execute(
            "SELECT COUNT(*) FROM embeddings WHERE model=? AND chunk_id IN (%s)"
            % ",".join("?" * len(batch)), [model] + batch).fetchone()[0]
    return total


def prune_non_semantic_vectors(conn: sqlite3.Connection,
                               model: str = DEFAULT_MODEL) -> int:
    """删掉无语义段**已存在**的向量，返回删掉的条数。

    ⚠⚠ 只删**权威口径**认出来的块（`non_semantic_chunk_ids`）：
      空/NULL 段名（实测 10189 篇单块论文的唯一内容是真摘要）绝不会被波及，
      而「Reference Architecture」这种**正文**小节也不会被误杀
      （`is_reference_section` 是整名匹配，实测前缀匹配会误杀 27 块）。
    ⚠ 分批删（同上，绑定变量上限）。
    ⚠ 与「按段名**排除**新增」是两件事 —— 排除只管将来，
      已经躺在库里的噪声必须显式清掉，口径才统一。
    """
    ids = non_semantic_chunk_ids(conn)
    if not ids:
        return 0
    before = conn.execute("SELECT COUNT(*) FROM embeddings WHERE model=?",
                          (model,)).fetchone()[0]
    for i in range(0, len(ids), 500):
        batch = ids[i:i + 500]
        conn.execute(
            "DELETE FROM embeddings WHERE model=? AND chunk_id IN (%s)"
            % ",".join("?" * len(batch)), [model] + batch)
    conn.commit()
    after = conn.execute("SELECT COUNT(*) FROM embeddings WHERE model=?",
                         (model,)).fetchone()[0]
    return before - after


def clear_healed_vector_lost_markers(
        conn: sqlite3.Connection, model: str = DEFAULT_MODEL) -> int:
    """回填补齐后，把 `vector_lost_*` 告警清掉，返回真正清掉的篇数。

    ## 为什么这个函数必须存在（第 10 例假绿灯：**修好了但告警还挂着**）

    `vector_lost_how` 是 `db/arxiv_source.py::_mark_vector_loss` 和
    `db/indexer/incremental.py` 写进 `papers.meta_json` 的，内容明明白白
    指向**本脚本**当补救入口：

        "起好嵌入后端后跑 scripts/papers/backfill_embeddings.py --rebuild"

    ⚠ 而本脚本原先**从头到尾没碰过这三个键** ⇒ 用户照做跑完补救，
    告警原样挂着，下一次体检照样报「这篇缺向量」——
    **而向量早就补齐了**。用户查第三次就再也不信这条告警了。

    ## 判定条件为什么比 `incremental.py` 严

    `db/indexer/incremental.py` 是 `if n_vec:`（**有任何一条向量就清**）。
    照抄过来会造出新的假绿灯：

        一篇 68 块的论文，本轮只补上 5 条 ⇒ n_vec=5 > 0 ⇒ 告警被清
        ⇒ 而它仍然缺 63 条向量

    ⇒ 这里用**严格条件**：该论文**再没有任何一块缺 `model` 的向量**才清。
    `embeddings.model` 是分母的一部分 —— 库里躺着别的模型的向量
    （换过嵌入模型）不算本模型补齐。

    ## 两条硬约束

    ① **只清真的清掉的**：还有缺口的论文标记**留着**（告警仍然成立）。
    ② **读-改-写**：不许整块盖回 `meta_json` ——
       同一篇里还住着 `chunk_basis` / `embedded` / `authors` 等字段。
    """
    rows = conn.execute(
        "SELECT id, meta_json FROM papers "
        "WHERE meta_json LIKE '%vector_lost%'").fetchall()
    n_cleared = 0
    for pid, raw in rows:
        try:
            meta = json.loads(raw) if raw else {}
        except (TypeError, ValueError):
            continue
        if not isinstance(meta, dict):
            continue
        gap = conn.execute(
            "SELECT count(*) FROM chunks c "
            "LEFT JOIN embeddings e ON e.chunk_id = c.id AND e.model = ? "
            "WHERE c.paper_id = ? AND e.chunk_id IS NULL",
            (model, pid)).fetchone()[0]
        if gap:
            # 还有缺口 ⇒ 告警仍然成立。**不许**清。
            continue
        for k in ("vector_lost_at", "vector_lost_n", "vector_lost_how"):
            meta.pop(k, None)
        conn.execute("UPDATE papers SET meta_json=? WHERE id=?",
                     (json.dumps(meta, ensure_ascii=False), pid))
        n_cleared += 1
    if n_cleared:
        conn.commit()
    return n_cleared


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--db", default=None, help="论文库路径（默认真实库）")
    ap.add_argument("--model", default=DEFAULT_MODEL,
                    help="嵌入模型（必须与检索侧 embed_model 一致，默认 bge-m3）")
    ap.add_argument("--store-dtype", default="fp32", choices=("fp32", "fp16"),
                    help="向量**存成什么精度**（默认 fp32 = 保持既有行为不变）。"
                         "⚠⚠ 存成 fp16 在 8K 页的库上省 **约 4/5** 的向量空间："
                         "实测 fp32 行约 1 行/页（8192B 页只装下 1 条），"
                         "fp16 行约 3.9 行/页 ⇒ 同样的库小一大截。"
                         "检索质量代价**已实测**：top-10 重合 1.00、"
                         "余弦漂移最大 1.51e-05（预登记阈值 1e-3，低两个数量级）。"
                         "⚠ 读路径 `core.embed_codec` 两种都认（靠 len(blob) 判），"
                         "存量行**不用重算**、混存期间完全可读 —— 见 "
                         "scripts/papers/migrate_embeddings_fp16.py")
    ap.add_argument("--ollama", default=None,
                    help="嵌入后端地址（默认按「显式参数 > 环境变量 "
                         "PAPER_EMBED_URL > 默认 11434」解析，与 "
                         "indexer/search.py::resolve_embed_url 同一条优先级链）")
    ap.add_argument("--batch", type=int, default=16, help="每批条数")
    # ⚠ 2026-10-06 加：串行打等于浪费 llama-server 的 `--parallel` 槽位。
    # ⚠⚠ 2026-10-09 默认 4 → 32：实测那条「槽位上限」只对 llama-server 成立，
    #   而 zju-46 上跑的是 ollama 形状的 emb_server_v2（按 EMB_BATCH 攒批，
    #   并发越高越容易攒满）。真机实测 600 条真实块：
    #       4 → 30s(20/s) · 8 → 20s · 16 → 16s · 32 → 14s(43/s) · 64/128 → 13s
    #   32 已吃到平台期的 93%，再往上没有意义。
    #   ⇒ 对 llama-server 无副作用：那条路的槽位上限仍然生效。
    ap.add_argument("--workers", type=int, default=32,
                    help="并发批数（llama-server 用 --parallel N 配合）")
    ap.add_argument("--timeout", type=int, default=180, help="单次请求超时秒")
    ap.add_argument("--slots", type=int, default=4,
                    help="后端并发槽位（llama-server 用 --parallel N 配合）")
    ap.add_argument("--limit", type=int, default=None, help="只补前 N 块（试水用）")
    ap.add_argument("--min-chars", type=int, default=0,
                    help="⚠ 只重算文本长于此值的块（换截断口径时用）。"
                         "短块的向量对新口径**完全一样**，重算是纯浪费"
                         "（实测省 13%%）。⚠ 短块的**已有向量原样留着**，"
                         "不会被删成无向量")
    ap.add_argument("--include-non-semantic", action="store_true",
                    help="连 References/参考文献这类**无语义**段也一起向量化"
                         "（旧口径）。⚠ 默认排除：它们占实测缺口 20%%，"
                         "向量化只换来「这里引用了 [12]」这种召回噪声。"
                         "⚠ 排除只影响**新增**；库里已存在的向量要清请用 "
                         "--prune-non-semantic")
    ap.add_argument("--prune-non-semantic", action="store_true",
                    help="删掉 NON_SEMANTIC_SECTIONS 段**已存在**的向量，"
                         "让库口径与默认策略一致（需配 --apply）")
    ap.add_argument("--apply", action="store_true", help="真的写入（默认只预演）")
    ap.add_argument("--backup", default=None, help="写入前的整库备份路径")
    ap.add_argument("--reembed", action="store_true",
                    help="已存在的也重算（换模型时用；默认跳过）")
    ap.add_argument("--receipt", default=None,
                    help="心跳 receipt 路径（JSON，每批刷新；给看的人判死活用）")
    args = ap.parse_args()

    # ⚠⚠⚠ 2026-10-09 补：**这个脚本是 `vector_lost_how` 写给用户的那条补救命令**
    #   （`db/arxiv_source.py` / `db/indexer/incremental.py` 在论文掉向量时
    #   会往 `papers.meta_json` 里写「跑 scripts/papers/backfill_embeddings.py --rebuild」）。
    #   ⇒ 而本脚本**既没有 `--embed-url`**、也**不调 `resolve_embed_url()`**，
    #     它靠 `indexer/pipeline._embed` 内部读**环境变量** ——
    #     而脚本不在 `AppContext` / `server.lifespan` 那两条路上
    #     ⇒ `PAPER_EMBED_URL` 从没被落成 ⇒ 打默认 11434（多半不通）
    #     ⇒ **补救命令本身跑不通**。
    #
    #   ⚠ 这就是「**补救说明本身是坏的**」：库里的告警指着一个
    #     照做也修不好的命令，用户查两次就再也不信这条告警了。
    #     ⇒ 与「挂着早已不成立的告警比没告警更坏」同一族。
    #
    #   ⚠ 本项目**连续第五次**栽在同一个根因
    #     （「我验过的那条路有 ⇒ 我以为所有路都有」）：
    #     ① 配置桥只接一条入口 → ② 补 arXiv 没回头查 incremental
    #     → ③ 补 incremental 没查脚本 → ④ 脚本里漏了回填与体检
    #     → ⑤ **回填脚本读到了配置、打印了，却从头到尾没用它**。
    #
    # ⚠⚠⚠ ⑤ 的实测（2026-10-11 dry-run 逮到，直接挡住阶段2）：
    #     [embed] 端点：http://10.130.138.46:11434（配置 llm.embed_url …）
    #     装置自证：装置不通过：连不上 http://127.0.0.1:11434
    #   ⇒ 下面 `probe_ollama` / `probe_long_chunk_capacity` / `detect_backend` /
    #     `embed_batch` 全部用 `args.ollama`，而它的 default 写死 `DEFAULT_URL`
    #     ⇒ **配置只被打印，从未被使用**。
    #   ⇒ 而 `df37471` 修的是**端点形状**（`_path = _be.endpoint`），
    #     `_be` 自己也是拿 `args.ollama` 探的 ⇒ **主机部分照样是丢的**：
    #     只修了「打哪个 API」，没修「打哪台机器」。
    _cfg_url = ""
    try:
        from app.backend.config import apply_embed_url_env
        _cfg_url = apply_embed_url_env() or ""
    except Exception:
        _cfg_url = ""
    # ⚠ 桥失败时仍认环境变量本体 —— 那正是 `resolve_embed_url` 的第二优先级。
    _env_url = os.environ.get("PAPER_EMBED_URL") or ""
    # ⚠⚠ 优先级与 `indexer/search.py::resolve_embed_url` **保持一致**：
    #     显式 `--ollama` > 环境变量 `PAPER_EMBED_URL` > 默认 11434。
    #     （脚本不做本机探测：环境变量可能指向远程机器，
    #       挨个探等于替用户刷别人的服务 —— 理由见 `degradation.py:376`。）
    embed_base = (args.ollama or _cfg_url or _env_url or DEFAULT_URL).rstrip("/")
    if _cfg_url:
        print("[embed] 端点：%s（配置 llm.embed_url 或已有环境变量）" % _cfg_url)
    if embed_base != _cfg_url:
        print("[embed] 实际使用：%s%s"
              % (embed_base, "（显式 --ollama 覆盖了配置）" if args.ollama else ""))

    from core.paths import resource_root
    db_path = (Path(args.db) if args.db
               else resource_root() / "memory_store" / "papers.db")
    if not db_path.exists():
        print("✗ 找不到库：%s" % db_path, file=sys.stderr)
        return 3

    t0 = time.time()
    before_md5 = md5(db_path)
    ro = sqlite3.connect("file:%s?mode=ro" % db_path.resolve().as_uri()
                         .replace("file://", ""), uri=True)
    ro.execute("PRAGMA query_only=ON")
    # ⚠⚠ 必须**会等锁**（2026-10-11）。这条基线读取是阶段2 最容易起步失败的地方：
    #   它在**做任何别的事之前**就跑；而库里正被写时（夜间任务 / 抓取 / 另一次回填）
    #   `scripts/papers/backfill_proceedings.py` 的 `COMMIT_EVERY=20` 会让写锁持到 ~18 秒
    #   ⇒ Python 默认的 `timeout=5.0`（即 `busy_timeout=5000ms`）**等不住**
    #   ⇒ 直接 `OperationalError: database is locked` 抛出去，
    #      **连「装置自证」都到不了**，用户只看到一句 traceback + receipt crashed。
    #
    # ⚠⚠⚠ 2026-10-12 更正：原来这里写的是
    #   「真库 `journal_mode=delete` ⇒ 写者拿排他锁，**真的挡读者**，WAL 不会」。
    #   **那句话说错了** —— 当天实测 `PRAGMA journal_mode` 返回 **`wal`**。
    #   ⇒ 「读者被写者挡住」这个机制在 WAL 下**不成立**，
    #   但**这条 busy_timeout 仍然要留**：WAL 只放开「读 vs 写」，
    #   **写 vs 写照样互斥**（本脚本与 `backfill_proceedings` 同库同写就是这种）。
    #   ⚠ 删注释请连同上面两段一起看，别只把「delete」两个字改掉。
    #
    # 判据 `tests/scripts/test_backfill_baseline_waits_lock.py`（子进程端到端）。
    ro.execute("PRAGMA busy_timeout=%d" % BASELINE_BUSY_TIMEOUT_MS)
    # ⚠⚠⚖ **缺口的两个数要在这里算**（第四十五轮）：
    #   · 必须**在 `ro.close()` 之前** —— 关了连接就算不了
    #   · 必须**同一把尺子**（`gap_counts` 内部用 `select_missing_chunk_candidates`）
    #   ⇒ ⇒ 而**不许**再单独查一遍块数 / 向量数 ⇒ ⇒ 否则那两次读是**两个快照**
    #   ⇒ ⇒ 库在动的时候（第四十五轮全量回填就正在跑）两个数会**合法地不同**
    #   ⇒ ⇒ 打印出来自相矛盾 ⇒ ⇒ 那就是本轮治的**同一个病**。
    gap = gap_counts(ro, args.model)
    n_chunks = gap["chunks"]
    have = gap["have"]
    fp_before = fingerprint(ro)
    # ⚠⚠⚠ 2026-11-11：**必须放在 `ro.close()` 之前**。
    #   第一版把它排在 `ro.close()` 下面 62 行，于是查的是**已关闭的连接**；
    #   而 `chunks_have_column` 里的 `except Exception: return False`
    #   把 `ProgrammingError: Cannot operate on a closed database`
    #   静默降级成「库里没有 section 列」⇒ **报 0 条，而真值是 64691**。
    #   ⚠ 这是「恒绿不是绿，是量不到东西」那一族：
    #     「查不到」被解读成了「没有」，且外层兜底让它看起来一切正常。
    #   ⚠ 判据测不出来：它们拿到的是**活连接**。
    if args.prune_non_semantic:
        _n = count_non_semantic_vectors(ro, args.model)
        print("  --prune-non-semantic：%s 段**已存在** %d 条向量，"
              "加 --apply 后会删掉它们（空段名不在此列）"
              % ("/".join(NON_SEMANTIC_SECTIONS), _n))
    ro.close()

    print("[%s] 库 %s（%d 字节）\n  md5 %s"
          % (_stamp(t0), db_path, db_path.stat().st_size, before_md5))
    # ⚠⚠⚖ **第四十五轮改**：原来这里打的是 `n_chunks - have`
    #   ⇒ ⇒ 那是**全量缺口**，却**被标成了「待补」** ⇒ ⇒ 真库实测差 **11 倍**
    #   ⇒ ⇒ 详见 `gap_counts` 的 docstring。
    print("  块 %d · 已有 %s 向量 %d 条 · 全量缺口 %d 条 · 本轮待补 %d 条"
          % (n_chunks, args.model, have, gap["gap_all"], gap["gap_todo"]))
    if gap["non_semantic_skipped"]:
        print("  ⚠ 全量缺口里有 %d 条落在**按设计不向量化**的段（%s）"
              " ⇒ ⇒ 那**不是漏** ⇒ ⇒ 别去补（补了是噪声向量）"
              % (gap["non_semantic_skipped"],
                 "/".join(NON_SEMANTIC_SECTIONS)))

    # 心跳 receipt 的底稿。`pid`/`db`/`url`/`model` 是**这一次运行的身份** ——
    # 没有它们，一条陈旧的 receipt 会被误读成「刚才那个任务还在跑」。
    receipt = {"state": "starting", "pid": os.getpid(), "db": str(db_path),
               "model": args.model, "url": embed_base, "batch": args.batch,
               "workers": args.workers, "started_at": _stamp(t0),
               "done": 0, "total": 0, "n_ok": 0, "n_err": 0,
               "last_error": "", "chunks": n_chunks, "have": have,
               # ⚖⚠⚖ **第四十五轮加**：缺口**两个数**都进收据
               #   ⇒ ⇒ 收据是**机器可读**的那份 ⇒ ⇒ 判据读它，不读人眼
               "gap_all": gap["gap_all"], "gap_todo": gap["gap_todo"],
               "non_semantic_skipped": gap["non_semantic_skipped"],
               "elapsed_s": 0.0, "rate": 0.0, "eta_min": None}
    write_receipt(args.receipt, receipt)

    def _finish(state: str, note: str = "") -> None:
        """早退/收尾都走这里，保证**每一条返回路径**都落一个 receipt。

        ⚠ 早退不写 receipt 的话，看的人只会拿到一份 `state=running` 的
        陈旧文件 —— 那正是本次要治的同一个病（分不清「停了」与「跑完了」）。
        """
        receipt["state"] = state
        receipt["elapsed_s"] = round(time.time() - t0, 1)
        if note:
            receipt["last_error"] = note
        write_receipt(args.receipt, receipt)

    ok, msg, dim = probe_ollama(embed_base, args.model)
    print("\n  装置自证：%s" % msg)
    if not ok:
        print("\n✗ 装置不通过，**没有写入任何字节**。", file=sys.stderr)
        _finish("failed", "装置自证不通过：" + msg[:200])
        return 2

    # ⚠⚠ 装置自证只验了「能不能算」，**没验「能算多长」**（自证文本仅 11 字符）。
    #    这条在**开跑前**说破长块会不会被截断 —— 否则长块静默降级成半截向量，
    #    跑几小时才发现全是废品（2026-10-07 实测：默认 -ub 实例把长真实块
    #    截到 800，剩余待补里 75% 因此注定作废）。
    # ⚠ **必须放在 dry-run 早退之前** —— 恰恰是「跑之前」最该看到这条。
    # ⚠ 这里还没开 conn，探针用足够长的合成文本（4000+，够长于后端真上限）；
    #    真正 apply 时 conn 已开，会改用**真库最长的真实块**（同分布、更准）。
    _cap_lines = probe_long_chunk_capacity(
        embed_base, args.model, _oai_hint(embed_base), args.timeout, None)
    for _line in _cap_lines:
        print(_line)
    if any("会截断" in _line for _line in _cap_lines):
        print("  ⚠ 这**不是错误**（回填照常能跑完），但长块向量会是半截的。",
              file=sys.stderr)

    if have and not args.reembed:
        print("\n  ⚠ 已经有 %d 条 %s 向量了。默认**跳过**已存在的块"
              "（断点续跑语义）。要重算请加 --reembed。" % (have, args.model))

    if not args.apply:
        print("\n  这是 dry-run（只读，md5 不会变）。加 --apply 才真的写入：")
        print("    python3 scripts/papers/backfill_embeddings.py --apply --backup <备份.db>")
        print("  建议先小批试水：--apply --backup <备份.db> --limit 32")
        _finish("dry_run")
        return 0

    if not args.backup:
        print("✗ 拒绝执行：--apply 必须配 --backup <路径>。", file=sys.stderr)
        _finish("refused", "--apply 缺 --backup")
        return 3
    bk = Path(args.backup)
    if bk.exists():
        print("✗ 拒绝执行：备份路径已存在，不覆盖 —— %s" % bk, file=sys.stderr)
        _finish("refused", "备份路径已存在：" + str(bk))
        return 3
    bk.parent.mkdir(parents=True, exist_ok=True)
    # ⚠⚠⚠ 这里**不能**用 `shutil.copy2`（2026-10-12 修的真实 bug）。
    #
    # 真库实测 `journal_mode=wal`，且 `papers.db-wal` 长期有 100MB+ 且在增长。
    # `copy2` **只拷主库文件** ⇒ 未 checkpoint 的页不在里面
    # ⇒ 备份可能是**空壳**（判据实测：连 `no such table` 都读得到）。
    #
    # ⚠⚠ 而紧接着那道 `md5(bk) != before_md5` 自证**照样会通过** ——
    #   `before_md5` 也是主库的 md5，两边逐位相同 ⇒ **虚假的安全感**，
    #   比没有这道守卫更坏（人以为有回滚路径，真出事时才发现是空的）。
    #
    # 改用 SQLite 自己的 backup API：按页语义拷，WAL 内容一并带上，
    # 且对并发读者安全（不阻塞、不会拷到撕裂快照）。
    # 判据 `tests/scripts/test_backup_wal_completeness.py`（正控 + 负对照）。
    _snapshot_backup(db_path, bk)
    ok, why = verify_backup_snapshot(db_path, bk)
    if not ok:
        print("✗ 备份自证不过（%s），中止。" % why, file=sys.stderr)
        _finish("failed", "备份自证不过：" + why)
        return 2
    print("\n  已备份 → %s（%s）" % (bk, why))

    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA foreign_keys=ON")


    # ⚠⚠ `--reembed` 以前是个**假旋钮**（2026-10-07 修）：
    #   `--help` 写着「已存在的也重算」，但代码里**没有任何分支消费它** ——
    #   唯一的作用是 `if have and not args.reembed` 少打印一句警告。
    #   ⇒ 传了它不会重算任何东西，却因为「不告警」而让人以为在重算。
    #   **假旋钮比缺旋钮更坏**：缺旋钮会让人手动删，没有会让人以为做过了。
    #
    # 现在它真的删掉旧向量（按 `--model` 限定，别的模型不受影响），
    # 并且**先删后补**—— 与 `--backup` 一起构成可回滚的一对。
    if args.reembed:
        if args.min_chars:
            # ⚠ 只删**会被重算**的那些（长块）。
            #   短块的旧向量**原样留着** —— 它们对新口径完全一样
            #   （实测真库 26.5% 的块本来就 <800 字符），
            #   删掉只会让它们变成永久无向量（比「半截」更糟）。
            n_model = conn.execute(
                "SELECT COUNT(*) FROM embeddings e JOIN chunks c "
                "ON c.id=e.chunk_id WHERE e.model=? AND LENGTH(c.text)>?",
                (args.model, args.min_chars)).fetchone()[0]
            conn.execute(
                "DELETE FROM embeddings WHERE model=? AND chunk_id IN "
                "(SELECT c.id FROM chunks c WHERE LENGTH(c.text)>?)",
                (args.model, args.min_chars))
        else:
            n_model = conn.execute(
                "SELECT COUNT(*) FROM embeddings WHERE model=?",
                (args.model,)).fetchone()[0]
            conn.execute("DELETE FROM embeddings WHERE model=?", (args.model,))
        conn.commit()
        left = conn.execute("SELECT COUNT(*) FROM embeddings WHERE model=?",
                            (args.model,)).fetchone()[0]
        print("\n  --reembed：已删除 %d 条 %s 向量，剩 %d 条（%s）"
              % (n_model, args.model, left,
                 "短块（<=%d 字符）原样留着" % args.min_chars
                 if args.min_chars else "全部删除"))

    if args.prune_non_semantic:
        _del = prune_non_semantic_vectors(conn, args.model)
        print("  --prune-non-semantic：删掉 %d 条无语义段向量（口径已统一）"
              % _del)

    # ⚠ 2026-10-11：候选选择抽成 `select_missing_chunk_candidates`，
    #   并在那里**默认排除 References 段**（见 NON_SEMANTIC_SECTIONS）。
    #   `--include-non-semantic` 保留旧口径，供「全量重算」类操作使用。
    rows = select_missing_chunk_candidates(
        conn, args.model,
        sections=() if args.include_non_semantic else None)
    if not args.include_non_semantic:
        _all = conn.execute(
            "SELECT COUNT(*) FROM chunks c "
            "LEFT JOIN embeddings e ON e.chunk_id=c.id AND e.model=? "
            "WHERE e.chunk_id IS NULL", (args.model,)).fetchone()[0]
        print("  按策略排除无语义段 %s：待补 %d 条（全量缺口 %d 条，"
              "省掉 %d 条）"
              % ("/".join(NON_SEMANTIC_SECTIONS), len(rows), _all, _all - len(rows)))

    # ⚠⚠ `--min-chars`：**只重算文本比截断档长的块**（2026-10-07 加）
    #
    # 为什么需要它：换截断口径重算时，**短块的向量和新口径一模一样** ——
    # 实测真库 26.5% 的块本来就 <800 字符，`clip=2000` 对它们**没有任何区别**，
    # 重算它们 = 纯浪费（实测能省 13%：47867 条 → 31784 条）。
    #
    # ⚠ 它必须**跳过短块而不是给它们写旧向量** ——
    #   若跳过时把旧向量删了，那些块就变成永久无向量（比半截更糟）。
    #   所以这里只**不把它们放进本轮待补集合**，短块的旧向量原样留着。
    if args.min_chars:
        before = len(rows)
        rows = [r for r in rows if len(r[1] or "") > args.min_chars]
        print("  --min-chars %d：跳过 %d 条短块（<%d 字符，换口径对它们没区别）"
              % (args.min_chars, before - len(rows), args.min_chars))
    if args.limit:
        rows = rows[:args.limit]
    # ⚠⚠ 必须**先**认后端再算并发：槽位上限只对 llama-server 成立，
    #   而本项目在用的 ollama 形状服务（emb_server_v2）靠并发把批次攒满
    #   —— 用错口径就等于自己把自己的吞吐夹掉一半（见 worker_count docstring）。
    from core.embed_limits import detect_backend as _detect
    _be = _detect(embed_base)          # ⚠ 认一次就够，别在上面再认一遍
    workers = worker_count(args.workers, len(rows), args.slots, _be.kind)
    print("  本轮待补 %d 条 · 批大小 %d · 并发 %d（后端 %s）"
          % (len(rows), args.batch, workers, _be.kind))

    from concurrent.futures import ThreadPoolExecutor
    # ⚠ `embed_one` 必须在这里导入：下面 `_flush_safe` 用到它，
    #   而它在 `embed_batch` 内部是**函数局部** import ——
    #   真机上表现为 32/32 全失败 `NameError`，而兜底逻辑
    #   又把批次原始错误盖住了，看不出是哪一层坏的。
    from core.embed_limits import embed_one
    _oai = _be.oai
    _path = _be.endpoint

    n_ok = n_err = 0
    errs: List[str] = []

    def _one_batch(part):
        # ⚠⚠ 2026-10-10：把 `_path`（detect_backend 探出的真实端点）传进去。
        #   原来只传 `oai`，而 `embed_batch` 内部按 oai 反推 ⇒ 对只支持
        #   `/api/embeddings` 的 zju-46 每批都 404（实测）。
        return embed_batch(embed_base, args.model, [r[1] or "" for r in part],
                           timeout=args.timeout, oai=_oai, path=_path)

    def _flush(part, vecs):
        for (cid, _txt), v in zip(part, vecs):
            # ⚠⚠ `--store-dtype` 在这里生效（2026-10-12 加）。
            #   原来写死 `pack(v)` = fp32，而**没有开关** ——
            #   于是库里 369597 条向量里只有 64384 条是 fp16
            #   （那 64384 条来自 `migrate_embeddings_fp16.py` 迁过的那批）。
            # ⚠ 实测空间代价（本库 page_size=8192，dbstat）：
            #     fp32 行 ≈ **1.13 行/页** ⇒ 一条 4KB 向量独占 8KB
            #     fp16 行 ≈ **3.9 行/页**
            #   ⇒ 全量回填若用 fp32，57 万条要多花约 **3.3 GB**。
            # ⚠ 默认仍是 fp32：**不传这个开关，逐字节不变** ——
            #   存储精度是运维口径，不是检索语义（读路径两种都认）。
            conn.execute(
                "INSERT OR REPLACE INTO embeddings (chunk_id, dim, vector, model) "
                "VALUES (?, ?, ?, ?)",
                (cid, len(v), pack(v, args.store_dtype), args.model))
        conn.commit()

    def _flush_safe(cid):
        """单块兜底：批里某块实在算不出来时，逐块重试一次，
        **不许整批 16 块一起丢掉**。
        ⚠ 这是「一个长块拖垮一批」的老问题：原来一批 16 条里
        只要有一条失败，`except` 就把 **16 条全记成失败** ——
        而实际只有那 1 条真的不行。
        """
        _v, _c, _e = embed_one(embed_base + _path, args.model, cid[1] or "",
                               args.timeout, oai=_oai)
        return _v

    parts = [rows[i:i + args.batch] for i in range(0, len(rows), args.batch)]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        # ⚠⚠⚠ 2026-10-06 修一个**从加进来就一直是红的** bug。
        #
        # 原来写的是：
        #     for i, (part, fut) in enumerate(zip(parts, pool.map(_one_batch, parts))):
        #         vecs = fut.result()
        #
        # 但 `Executor.map` 返回的是**结果的迭代器**，不是 `Future` ——
        # `.result()` 是 `Future` 的方法，而迭代器元素已经是算好的 list ⇒
        # 每批必抛 `AttributeError: 'list' object has no attribute 'result'`，
        # 然后被下面的 `except` 兜住，**静默退化成逐块 `_flush_safe`**。
        #
        # ⇒ 后果不是「报不出来」，是**批量端点从来没真正走过**：
        #   每批浪费一次异常，再逐条重打一遍。实测 32 块试水 108 秒
        #   = 0.30 块/s；同样这 32 条走批量约 1 秒。
        #
        # ⚠ 它一直没被发现的机制：兜底路径救了场（逐条也写得进去），
        #   于是自检照样全绿、退出码照样 0。
        #   「判据断言能写进去」≠「走了该走的路」—— 同一族：
        #   错的和对的在最终产物上不可区分，差别只在耗时。
        # ⚠ 批级异常必须在**取结果的那一层**接住（2026-10-07 修）。
        #
        # 原来写的是：
        #     for i, (part, vecs) in enumerate(zip(parts, pool.map(_one_batch, parts))):
        #         try:  _flush(part, vecs)
        #         except Exception:  <逐块兜底>
        #
        # 那个 try **够不着**批级异常：`Executor.map` 的迭代器在 `next()`
        # 里把 worker 的异常原样抛出，而 `next()` 发生在 **for 语句本身**，
        # 不在 try 里面 ⇒ 直接冲出 `with`、冲出 `main()`。
        #
        # ⇒ 后果：自检（块数/dim/逐位不变/失败数）、覆盖率、md5、**回退提示**
        #   全被跳过，进程带 traceback 死掉。实测判据
        #   `test_批失败必须被计数并报出来` 就是这么红的 ——
        #   它期待「失败被计数并报出来」，实际拿到的是一段 traceback。
        #
        # ⚠ 这与本文件顶部那条「单条失败**不吞**」是同一个承诺：
        #   失败要**走到末尾的汇总里**，而不是把整个进程带走。
        # ⚠ 用显式 `submit` + 按序 `result()`，**不用** `pool.map` 的迭代器。
        #   两个原因，都是实测撞出来的：
        #
        #   ① 迭代器在 `next()` 里抛 worker 异常，而 `next()` 在 for 语句本身，
        #      不在下面那个 try 里 ⇒ 直接冲出 `main()`，
        #      自检 / 覆盖率 / md5 / 回退提示全被跳过。
        #   ② 更阴：那个异常会**连带把迭代器本身带走**。实测复现里
        #      进度行只打到 `4/9` 就结束 —— 后面两批**根本没被处理**，
        #      而 `map` 的惰性语义让它看起来像「跑完了」。
        #      ⇒ 「接住异常」不等于「继续跑完剩下的」。
        #
        #   `submit` 一次提交全部、逐个 `result()`：某批炸了只脏它自己那一格。
        _futs = [pool.submit(_one_batch, p) for p in parts]
        for i, part in enumerate(parts):
            vecs, e_batch = None, None
            try:
                vecs = _futs[i].result()
            except Exception as e:                          # noqa: BLE001
                e_batch = e
            try:
                if e_batch is not None:
                    raise e_batch
                _flush(part, vecs)
                n_ok += len(part)
            except Exception as e:                          # noqa: BLE001
                # ⚠ 单批失败**不吞**：逐块重试，只把真的失败的那些记上。
                #   原来这里直接 `n_err += len(part)`，一条长块能带走 15 条好块。
                n_bad = 0
                first = ""
                for one in part:
                    try:
                        v = _flush_safe(one)
                        if v is None:
                            raise RuntimeError("embedding 返回空")
                        conn.execute(
                            "INSERT OR REPLACE INTO embeddings "
                            "(chunk_id, dim, vector, model) VALUES (?, ?, ?, ?)",
                            (one[0], len(v), pack(v, args.store_dtype),
                             args.model))
                    except Exception as e2:                 # noqa: BLE001
                        n_bad += 1
                        if not first:
                            first = "chunk %d: %s" % (one[0], type(e2).__name__)
                conn.commit()
                n_err += n_bad
                n_ok += len(part) - n_bad
                if n_bad:
                    # ⚠ **原始错误必须一起报出来**。只报逐块重试的错误，
                    #   会让人去查错的那一层，而真正坏的是上一层
                    #   （真机踩过：批次层 NameError，逐块层也 NameError，
                    #   看到的却是逐块那个）。
                    errs.append("批 %d（chunk %d…）%d/%d 块失败｜"
                                "批级原话：%s｜逐块首条：%s"
                                % (i, part[0][0], n_bad, len(part),
                                   type(e).__name__ + ": " + str(e)[:120], first))
            done = sum(len(p) for p in parts[:i + 1])
            rate = done / max(time.time() - t0, 1e-6)
            eta_min = (len(rows) - done) / max(rate, 1e-6) / 60
            # ⚠ 时间戳是**墙钟**，不是「第几批」。
            #   上一轮这里只有 `done/total`，6 小时静默死亡后日志答不出
            #   「什么时候停的」，只能靠文件 mtime 反推。
            print("    [%s] +%5.0fs  %6d/%d  %5.2f 块/s  剩约 %.0f 分钟"
                  % (_stamp(), time.time() - t0, done, len(rows), rate, eta_min),
                  flush=True)
            receipt.update({"state": "running", "done": done,
                            "total": len(rows), "n_ok": n_ok, "n_err": n_err,
                            "last_error": errs[-1] if errs else "",
                            "elapsed_s": round(time.time() - t0, 1),
                            "rate": round(rate, 3),
                            "eta_min": round(eta_min, 1)})
            write_receipt(args.receipt, receipt)
            if n_err and n_err > done:                      # 连错就别刷屏了
                print("    ⚠ 已连续 %d 条失败，停下来" % n_err, file=sys.stderr)
                break

    # ---------------- 自检 ----------------
    total = conn.execute("SELECT COUNT(*) FROM embeddings WHERE model=?",
                         (args.model,)).fetchone()[0]
    dims = [r[0] for r in conn.execute(
        "SELECT DISTINCT dim FROM embeddings WHERE model=?", (args.model,))]
    fp_after = fingerprint(conn)
    # ⚠⚠ 补齐了就把告警清掉 —— 必须在 `conn.close()` **之前**。
    #   `vector_lost_how` 指向的补救入口就是本脚本，而本脚本原先
    #   从不清这三个键 ⇒ 用户照做跑完，告警原样挂着
    #   （第 10 例假绿灯：修好了但还挂着，比没告警更坏）。
    #   判据 `tests/scripts/test_backfill_clears_healed_markers.py`
    #   用 AST 钉住「调用点在 close 之前」——写成之后等于静默无效。
    try:
        n_cleared = clear_healed_vector_lost_markers(conn, model=args.model)
    except Exception as e:                                   # noqa: BLE001
        n_cleared = -1
        print("\n  ⚠ 清告警失败（%s: %s）—— 向量已补齐，"
              "但 meta_json 里的 vector_lost_* 还挂着"
              % (type(e).__name__, e), file=sys.stderr)
    conn.close()

    print("\n  自检：")
    checks = [
        ("块数没变（只加向量，不动 chunks）", fp_after[0] == fp_before[0],
         "%d → %d" % (fp_before[0], fp_after[0])),
        ("块文本指纹逐位不变", fp_after[2] == fp_before[2],
         "内容哈希 %s" % ("一致 ✓" if fp_after[2] == fp_before[2] else "变了 ✗")),
        ("向量维度唯一", len(dims) <= 1, "dim 取值 %r" % (dims[:5],)),
        ("本批没有静默失败", n_err == 0, "失败 %d 条" % n_err),
    ]
    allok = True
    for label, cond, detail in checks:
        print("    [%s] %s（%s）" % ("✓" if cond else "✗", label, detail))
        allok = allok and cond
    if errs:
        print("\n  ⚠ 失败明细（前 3 条）：")
        for e in errs[:3]:
            print("     %s" % e)
    print("    向量覆盖 %d/%d = %.1f%%" % (total, n_chunks,
                                        100.0 * total / n_chunks))
    if n_cleared > 0:
        print("    清掉 vector_lost 告警 %d 篇（这几篇已经补齐）" % n_cleared)
    elif n_cleared == 0:
        print("    vector_lost 告警：本轮没有新补齐的（还缺向量的仍留着告警）")
    print("    md5 %s → %s" % (before_md5[:8], md5(db_path)[:8]))
    # ⚠⚠ 回滚命令**不许**再写 `cp 备份 库` —— 那条**退不回去**
    #   （旧 `-wal` 会被重放到新主库上 ⇒ 数据还是坏的）
    print("\n[%s] 耗时 %.0f s · 出问题就整体回退：python3 -m db.backup --restore %s %s"
          % (_stamp(), time.time() - t0, bk, db_path))
    # ⚠ 收尾 receipt 必须落 `state`：**光看 `updated_at` 分不出
    #   「跑完了」与「又死了」。`state=done` 才代表这一轮真的走完。
    # ⚠ `written` 与 `done` 是**两件事**，不能混用同一个键：
    #   `done` 是「处理过多少块」（断点续跑的进度），
    #   `written` 是「库里现在这个模型有多少条向量」（含本轮之前就有的）。
    #   原来收尾时把 `done` 改写成向量数，于是 receipt 里
    #   「处理过 31211 块」和「写了 18880 条向量」互相覆盖 ——
    #   两个数在真实回填里差得很远，混成一个字段就再也分不开了。
    receipt.update({"state": "done" if allok else "failed",
                    "elapsed_s": round(time.time() - t0, 1),
                    "checks_ok": bool(allok), "written": total})
    write_receipt(args.receipt, receipt)
    return 0 if allok else 2


def _receipt_path_from_argv(argv: List[str]) -> Optional[str]:
    """从 argv 里取 `--receipt` 的值（支持 `--receipt X` 与 `--receipt=X`）。"""
    for i, a in enumerate(argv):
        if a == "--receipt" and i + 1 < len(argv):
            return argv[i + 1]
        if a.startswith("--receipt="):
            return a.split("=", 1)[1]
    return None


def run_cli(argv: Optional[List[str]] = None) -> int:
    """`__main__` 的真身。**抽出来是为了让崩溃兜底可被执行地验证** ——
    判据能 monkeypatch `main` 抛异常，真跑一遍这条路径；
    内联在 `if __name__` 里的话，任何判据都只能去匹配源码文本。

    ⚠ 崩溃也必须留下 receipt。
      2026-10-07 实测：批级异常冲出 `main()` 时，自检与回退提示全被跳过，
      而修复前连 receipt 都没有 —— 事后只能靠人读 traceback 猜停在第几批。
      这与「静默死亡 6 小时没人发现」是同一族：**没人能一眼看出它停在哪**。
    """
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        return main()
    except (SystemExit, KeyboardInterrupt):
        # ⚠⚠ 2026-10-07 修：`--help` 的**正常**路径就是
        #   `argparse` 打完 usage 后 `sys.exit(0)`。
        #   而下面那个 `except BaseException` 会把它当崩溃 ⇒
        #   往 receipt 写 `state=crashed` + 往 stderr 打「回填崩了」。
        #   实测：`python -m scripts.papers.backfill_embeddings --help`
        #   打出 usage 之后紧跟一句
        #   「✗ 回填崩了（已落 receipt state=crashed）：SystemExit: 0」。
        #
        #   ⚠ 那不是「无害的噪音」：**它会真的改写 receipt**。
        #     在回填跑着的时候敲一次 `--help --receipt <同一个>`，
        #     那个 job 的状态就被标成 crashed 了。
        #
        #   `KeyboardInterrupt` 同理 —— Ctrl-C 不是「崩」，是用户叫停。
        #
        # ⚠ 必须**排在 `except BaseException` 前面**：Python 按顺序匹配，
        #   放后面就永远轮不到。
        raise
    except BaseException as exc:                # noqa: BLE001
        p = _receipt_path_from_argv(argv)
        if p and _LAST_RECEIPT:
            _LAST_RECEIPT["state"] = "crashed"
            _LAST_RECEIPT["last_error"] = "%s: %s" % (type(exc).__name__,
                                                       str(exc)[:300])
            write_receipt(p, _LAST_RECEIPT)
        print("\n✗ 回填崩了（已落 receipt state=crashed）：%s: %s"
              % (type(exc).__name__, exc), file=sys.stderr, flush=True)
        raise


if __name__ == "__main__":
    sys.exit(run_cli())
