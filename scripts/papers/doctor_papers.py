#!/usr/bin/env python3
"""论文库体检：papers.db 在哪、多大、有没有被冻进包里。

## 为什么需要这个工具

2026-10-01 实测发现一个**不会自己暴露**的缺口：

    837 篇论文、17.6MB，只存在于 memory_store/papers.db 这一个文件里。
    - 不在 git（.gitignore:5 忽略整个 memory_store/）
    - 不在 dist（打包只带 frontend / yaml / 图标，不带数据）
    - 源数据也没了：DPR 仓库 docs/papers/ 只剩 4 项，
      库里的 832 篇 source=arxiv 是当初导入时写进去的

也就是说 `ingest_dpr.py` **导不出这 837 篇** —— 源已经空了。
库一旦丢失就没有第二份。

而这类问题最麻烦的地方在于：它**不报错**。app 照常启动，检索照常返回
空数组（papers_available=false 是合法降级），用户只会觉得「搜不到」，
根本想不到是数据没了。

所以把它变成一条能主动跑的体检命令。

Usage::

    python3 scripts/papers/doctor_papers.py            # 全量体检
    python3 scripts/papers/doctor_papers.py --json
    python3 scripts/papers/doctor_papers.py --backup    # 体检通过才备份

退出码：0 = 论文库存在且有内容；1 = 缺失/为空（需要导入）
        2 = 体检脚本自身出错
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sqlite3
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional
import logging
logger = logging.getLogger(__name__)

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))

# ⚠⚖⚠ 2026-10-20：备份走 `db.backup`（一致快照 + 与源库比对的自检）。
# ⚖⚠ 原来这里是「拷主文件 + compact + integrity_check」⇒ **自证**：
#   ① 裸拷主文件**不含源库 `-wal` 里未 checkpoint 的提交**（实测会丢数据）；
#   ② 只拿备份自己比自己是**自证** ⇒ 「少数据」这种情况结构上抓不到。
# ⚖ 详见 `db/backup.py` 的模块 docstring。
from db.backup import make_verified_backup  # noqa: E402

EXIT_OK, EXIT_MISSING, EXIT_ERROR = 0, 1, 2


def _p(path_str: str) -> Path:
    """展开成**绝对路径**。

    必须是绝对路径：后续 backup() 会 shutil.copy2 + sqlite3.connect，
    相对路径会相对于**调用时的 cwd** 解析 —— 于是复制出一个不存在的
    文件、建出空库，备份"成功"了但里面 0 篇。
    这正是测试 test_backup_writes_and_self_checks 抓到的。
    """
    return Path(path_str).expanduser().resolve()


# ⚠⚠⚠ 2026-10-11：**全文件只许用 `_connect()` 开连接**，别再直接 `sqlite3.connect`。
#
# ## 为什么（实测，不是推理）
#
# 本文件原来 7 处裸 `sqlite3.connect`，全部靠 Python 的
# `connect(timeout=5.0)` 默认值 ⇒ `busy_timeout = 5000ms`。
#
# ⚠⚠⚴ **2026-10-18 更正**：这段原来写的是
# 「而真库的 `PRAGMA journal_mode` 是 **delete（不是 WAL）**
#   ⇒ 写者拿排它锁，**真的挡读者**」。
# **那句说错了。** 当天实测 `PRAGMA journal_mode` 返回 **`wal`**
# （`db/__init__.py` 与两个 backfill 脚本的同类说法已先后订正，**本文件漏了**）。
# ⇒ **「读者被写者挡住」这个机制在 WAL 下不成立**；
# ⚖ 但 `busy_timeout` **仍然要留** —— WAL 只放开「读 vs 写」，
# ⚖ **写 vs 写照样互斥**（本脚本与两个 backfill 脚本同库同写就是这一种）。
#
# 撞上的是谁：`scripts/papers/backfill_proceedings.py` 的 `COMMIT_EVERY = 20`，
# 实测 0.9 秒/篇 ⇒ **每个写事务持锁约 18 秒**，远超默认的 5 秒。
#
# ## 实测出来的故障率
#
#     ACL 全量重跑跑着时，`doctor.check()` 连打 60 次：
#         失败 5 次（8.3%），5 次全是 `OperationalError: database is locked`
#     ⇒ `backup()` 于是返回「备份未执行：开发库不存在或不可读」
#     ⇒ `tests/scripts/test_doctor_papers.py` 那条判据单跑绿、跟整目录跑红
#
# ⚠⚠ **这不是「忘了加 busy_timeout」** —— pragma 早就在（就是那个默认值）。
# 是**默认的 5 秒不够长**。我先前修 `score_papers.py` /
# `probe_vector_leg.py` / `rebuild_sections.py` 时也说过「忘了加 pragma」，
# 那个说法同样不准确。
#
# ## 为什么是 60 秒而不是实测的 18 秒
#
# 持锁时长 = `COMMIT_EVERY × 每篇耗时`，而每篇耗时**随网络抖动**。
# 按实测值设阈值 = 把阈值钉在一个会漂的量上。
# ⇒ 体检是**观测**工具：多等一会儿远好过间歇性说「库不可读」。
_BUSY_TIMEOUT_MS = 60_000


def _connect(path) -> sqlite3.Connection:
    """开一个**会等锁**的连接。"""
    conn = sqlite3.connect(str(path))
    conn.execute("PRAGMA busy_timeout=%d" % _BUSY_TIMEOUT_MS)
    return conn


def _non_semantic_labels() -> tuple:
    """无语义段名。**唯一真源**是 `backfill_embeddings.NON_SEMANTIC_SECTIONS`。

    ⚠ 刻意不在本文件另抄一份：两份段名表必然会漂，
    而漂了之后「体检说的」与「回填按什么排除的」就不是同一件事 ——
    那正是「同一个问题几个地方各说各话」那一族。
    """
    try:
        from scripts.papers.backfill_embeddings import NON_SEMANTIC_SECTIONS as n
        return tuple(n)
    except Exception:                                              # noqa: BLE001
        return ()


def _db_stats(db: Path) -> Dict[str, Any]:
    """读库的规模信息。库损坏时返回 ok=False 而不是抛异常。"""
    out: Dict[str, Any] = {
        "path": str(db), "exists": db.exists(), "ok": False,
        "size_mb": 0.0, "papers": 0, "chunks": 0, "sources": {},
        # ⚠ `papers` 数的是**已入库的论文行**，`parsed_papers` 数的是
        #   **真的被解析过（有 chunk、能被检索召回）** 的论文。
        #   两者可以差很远，差的那部分只有 title/abstract/venue。
        "parsed_papers": 0,
        "fulltext_papers": 0,
        "error": "",
    }
    if not db.exists():
        out["error"] = "文件不存在"
        return out
    out["size_mb"] = round(db.stat().st_size / 1e6, 1)
    try:
        # 见 backup()：不用 mode=ro，受限环境下它会误报打不开
        conn = _connect(db)
        try:
            out["papers"] = conn.execute(
                "SELECT count(*) FROM papers").fetchone()[0]
            out["chunks"] = conn.execute(
                "SELECT count(*) FROM chunks").fetchone()[0]
            # ⚠ 解析覆盖率的分母是 papers，分子是**有 chunk 的 distinct 论文**。
            #   不能用 `count(*) FROM chunks`（那是块数不是篇数），
            #   也不能用 embeddings（块数更大，且表可能不存在）。
            try:
                out["parsed_papers"] = conn.execute(
                    "SELECT count(DISTINCT paper_id) FROM chunks"
                ).fetchone()[0]
            except sqlite3.OperationalError:
                out["parsed_papers"] = 0
            try:
                out["sources"] = {
                    r[0]: r[1] for r in conn.execute(
                        "SELECT source, count(*) FROM papers GROUP BY source")}
            except sqlite3.OperationalError:
                pass
            try:
                out["embeddings"] = conn.execute(
                    "SELECT count(*) FROM embeddings").fetchone()[0]
            except sqlite3.OperationalError:
                out["embeddings"] = 0
            # ⚠⚠⚠ 「向量腿能不能用」有两道独立的门，体检原来只守了第二道：
            #
            #   ① **库里**：每个 chunk 都有向量吗？
            #   ② **检索侧**：查询向量拿得到吗？（`_embed_leg_probe`）
            #
            #   原来只查 ②，而且 ① 只在 `embeddings == 0` 时报一句。
            #   ⇒ `embeddings = 40000 / chunks = 67395` 这种**部分覆盖**
            #   **静默通过** —— 而这正是 2026-10-07 真发生过的：
            #   一次带 `--no-embed` 的抓取让「更新」的那 35 篇重切了块，
            #   `embeddings.chunk_id REFERENCES chunks(id) ON DELETE CASCADE`
            #   连带删掉 2329 条向量，当时是**手工查库**才发现的。
            #   ⇒ 覆盖率必须是**常驻检查**，不能靠事后想起来查。
            try:
                out["chunks_without_vector"] = conn.execute(
                    "SELECT count(*) FROM chunks WHERE id NOT IN "
                    "(SELECT chunk_id FROM embeddings)").fetchone()[0]
                # ⚠⚠ 2026-11-11：References/参考文献这类段**按策略就不向量化**
                #   （它们的块内容是引用串，无语义；实测占缺口 20%）。
                #   ⇒ 必须把它们从「缺向量」里**减掉**再报，否则体检会天天
                #   报 59299 条**永远不会被修好**的假缺口 ——
                #   与「告警报的是已不成立的事」同一族（见 CLAUDE.md 第 10 例）。
                # ⚠ 空/NULL 段名**不在**此列：那 10189 篇单块论文的
                #   唯一内容是真摘要，必须照常计入覆盖率的分子分母。
                #
                # ⚠⚠⚠ 2026-10-14 修**导入路径**（原来这里是裸 `from
                #   backfill_embeddings import ...`，只有把 `scripts/` 放进
                #   sys.path 才行 ⇒ **只有 CLI 那条路能 import 成功**）。
                #   后果不是报错，而是 `except: _NSS = ()` **静默把修正关掉**：
                #   `python scripts/papers/doctor_papers.py` 走真名单，
                #   `from scripts.papers.doctor_papers import …` 拿不到 ⇒ **体检报什么
                #   取决于怎么调用它**。与本文件 :45 的 `_ROOT` 插入 + :231/:551
                #   的 `from scripts.papers.score_papers import …` 是同一套写法。
                try:
                    from core.sections import is_reference_section as _is_ref_sec
                except Exception:                                  # noqa: BLE001
                    _is_ref_sec = None
                if _is_ref_sec is not None:
                    # ⚠⚠ 按 distinct section 聚合再走权威精判 `core.sections.is_reference_section`，
                    # 与 `/api/papers/debts` 及 `backfill_embeddings` 保持单一口径
                    # （覆盖 "9. References" / "References 635" 等编号/页码形态）。
                    all_sec_rows = conn.execute(
                        "SELECT section, COUNT(*) FROM chunks GROUP BY section"
                    ).fetchall()
                    out["non_semantic_chunks"] = sum(
                        int(n) for sec, n in all_sec_rows if _is_ref_sec(sec)
                    )
                    # ⚠⚠⚠ 2026-10-14 修**减法**（第二个病根，更隐蔽）：
                    #   `non_semantic_chunks` 数的是名单段的**全部**块
                    #   （**含已经向量化的**），而 `chunks_without_vector` 数的
                    #   是**没向量的**块 —— 两者不是同一个集合的子集关系！
                    #   呈现处 `cw_real = max(0, cw - ns)` 于是**减多了**：
                    #     真库实测 cw=105,602 · ns=170,286
                    #     ⇒ cw_real = 0 ⇒ **「N/M 个块没有向量」告警永不触发**
                    #     ⇒ 体检报「覆盖率 100.0%」，而真值是 90.2%。
                    #   ⚠⚠⚴ 最坏的地方：**这正是本检查被加进来要防的假绿灯**
                    #   （:163-169 明写「部分覆盖静默通过，2026-10-07 真发生过」）。
                    #
                    # ⇒ 该减的必须是「名单段里**真的没向量**的那些」。
                    gap_sec_rows = conn.execute(
                        "SELECT c.section, COUNT(*) "
                        "FROM chunks c LEFT JOIN embeddings e ON e.chunk_id = c.id "
                        "WHERE e.chunk_id IS NULL "
                        "GROUP BY c.section"
                    ).fetchall()
                    out["non_semantic_without_vector"] = sum(
                        int(n) for sec, n in gap_sec_rows if _is_ref_sec(sec)
                    )
                else:
                    out["non_semantic_chunks"] = 0
                    # ⚠⚠ **不许静默归零**：拿不到判据时呈现层必须知道，
                    # ⚠ 否则 `cw_real` 会把「无法判断」当成「没有缺口」。
                    out["non_semantic_without_vector"] = None
                out["orphan_vectors"] = conn.execute(
                    "SELECT count(*) FROM embeddings WHERE chunk_id NOT IN "
                    "(SELECT id FROM chunks)").fetchone()[0]
            except sqlite3.OperationalError:
                out["chunks_without_vector"] = 0
                out["orphan_vectors"] = 0
            # ⚠⚠ 「有 chunk」**不等于**「有全文」——2026-10-07 实测。
            #   抓取脚本对**没有全文的论文也用摘要切块**，于是
            #   `parsed_papers`（有 chunk）会把「只有摘要」的一起算进来：
            #   真库同一时刻 有 chunk 1368(7.3%) 而真正有全文的只有 786(4.2%)。
            #   两个数必须分开报，否则「全文解析率」是虚高 50% 的假数。
            #
            #   判据用 `meta_json.local_txt`（论文自己**声明**的本地全文路径），
            #   **不按文件名反推**：含斜杠的 id（bioRxiv `10.1101/2025…`）会
            #   追加 sha1 短哈希防撞名，落地文件名不可逆（`_orphan_source_files`
            #   的 docstring 已把这条写清楚了）。
            out["fulltext_papers"] = 0
            out["body_chunked_papers"] = 0
            try:
                # ⚠⚠ 「有全文」有**两个不同的数**，它们回答的不是同一个问题
                #   （2026-10-08 实测：真库 871 vs 817，差 54 篇）：
                #
                #   fulltext_papers      = meta_json 声明了 local_txt
                #                          ⇒「磁盘上**有**这个论文的全文文件」
                #   body_chunked_papers  = 索引里的块**确实由正文切出**
                #                          ⇒「检索/打分读到的是**正文**」
                #
                #   差的那部分是「有全文文件，但当初切块用的是摘要」
                #   （真库 59 篇，chunk_basis='api' 却有 local_txt 声明）。
                #
                # ⚠ 两者都合理，但**用户无从知道它们问的不是一回事** ——
                #   `score_papers.py` 的 `basis="fulltext"` 用的是**后者**，
                #   与这里的 871 差 54。⇒ 必须让两个数都出现并说清差在哪，
                #   否则同一个概念在两个工具里给出两个数，谁都觉得对方坏了。
                #
                # ⚠ 判据**只有一个定义**：`scripts.score_papers._basis_of`。
                #   这里复刻一份就会漂移 —— 今天已经因为「有 chunk ≠ 有正文」
                #   在打分器与体检脚本里各犯过一次（判据 871/817）。
                from scripts.papers.score_papers import _basis_of
                body_ids = {r[0] for r in conn.execute(
                    "SELECT DISTINCT paper_id FROM chunks")}
                dist: Dict[str, int] = {}
                for pid, raw in conn.execute("SELECT id, meta_json FROM papers"):
                    b = _basis_of(raw, pid in body_ids)
                    dist[b] = dist.get(b, 0) + 1
                out["basis_counts"] = dist
                out["body_chunked_papers"] = dist.get("fulltext", 0)
                for (raw,) in conn.execute(
                        "SELECT meta_json FROM papers"):
                    try:
                        meta = json.loads(raw or "{}")
                    except (TypeError, ValueError):
                        continue
                    lt = meta.get("local_txt")
                    if (isinstance(lt, str) and lt) or \
                            (isinstance(lt, (list, tuple)) and lt):
                        out["fulltext_papers"] += 1
            except sqlite3.OperationalError:
                pass
            out["ok"] = True
        finally:
            conn.close()
    except sqlite3.Error as e:
        out["error"] = "%s: %s" % (type(e).__name__, e)
    return out


def _embed_leg_probe() -> Dict[str, Any]:
    """向量腿**在生产里是不是开着** —— 端点能不能连通。

    ## 为什么要有这一项（2026-10-07 实测）

    `backfill_embeddings` 跑完会打「100% 完成」，但那说的是
    **库里有多少行向量**。它一个字都没说「检索侧用不用得上」。

    实测真库：47867 行向量、dim 全 1024、模长全 1.0、用库内向量自检索排第 1
    —— 向量本身完全健康。而 `PaperRetriever` 默认端点打
    `http://localhost:11434`，本机 ollama Metal 拿不到 ⇒ 连接被拒 ⇒
    `_embed_query` 返回 None ⇒ **向量腿整条被跳过**，`retrieve()` 静默
    退化成纯 FTS。

    ⚠ 这是「回填完成」的**第五例假绿灯**：东西造出来了、质检也过了、
      覆盖率 100%，但**没有人用它**。
      配对 `PAPER_EMBED_URL` 到真在跑的后端后，同一批查询 top1 立刻改变。

    ## 为什么不自己拼端点

    端点解析是 `indexer.search.resolve_embed_url()`（显式参数 > 环境变量
    `PAPER_EMBED_URL` > 默认 11434）。这里**必须调它**而不是复刻一份 ——
    自己拼的字符串一旦与它漂移，这条检查就会「测着一个端点、用着另一个」。

    ⚠ 探测不可达 **不等于**「向量腿一定关」（别的原因也可能让腿关），
      但它是必要条件，且实测里它是主因 ⇒ 报「当前检索侧用不上」，
      不报「向量索引坏了」。
    """
    out: Dict[str, Any] = {"probed": False, "url": "", "reachable": False,
                           "reason": ""}
    try:
        from indexer.search import resolve_embed_url
        url = resolve_embed_url()
    except Exception as e:                      # noqa: BLE001
        out["reason"] = "拿不到端点解析（%s: %s）" % (type(e).__name__, e)
        return out
    out["url"] = url
    out["probed"] = True
    try:
        import urllib.request
        req = urllib.request.Request(url.rstrip("/") + "/health",
                                     method="GET")
        with urllib.request.urlopen(req, timeout=2) as resp:
            out["reachable"] = 200 <= resp.status < 500
        if not out["reachable"]:
            out["reason"] = "端点有响应但状态码异常"
    except Exception as e:                      # noqa: BLE001
        out["reason"] = "连不上 %s：%s: %s" % (url, type(e).__name__,
                                                str(e)[:80])
    return out


def _in_git_tracked(db: Path) -> bool:
    """库是否被 git 跟踪 —— 没跟踪 = 一次 rm 就永久没了。"""
    import subprocess
    try:
        rel = str(db.resolve().relative_to(_ROOT))
    except ValueError:
        return False          # 不在项目内，git 管不着
    try:
        r = subprocess.run(
            ["git", "ls-files", "--error-unmatch", rel],
            cwd=str(_ROOT), capture_output=True, text=True, timeout=10)
        return r.returncode == 0
    except Exception:
        return False


def _ignored_by_git(db: Path) -> bool:
    import subprocess
    try:
        rel = str(db.resolve().relative_to(_ROOT))
    except ValueError:
        return False
    try:
        r = subprocess.run(["git", "check-ignore", "-q", rel],
                           cwd=str(_ROOT), capture_output=True, timeout=10)
        return r.returncode == 0
    except Exception:
        return False


def _in_dist() -> List[str]:
    dist = _ROOT / "dist"
    if not dist.is_dir():
        return []
    return [str(p.relative_to(_ROOT)) for p in dist.rglob("papers.db")]


def _pull_state(state_path: Optional[Path] = None,
                paper_count: Optional[int] = None) -> Dict[str, Any]:
    """**日更有没有在跑** —— 读 `arxiv_pull_state.json`，只读不写。

    ## 为什么要加（2026-10-09）

    体检报告规模、覆盖率、向量腿、孤儿文件 —— 全都查了，
    偏偏**没查「定时拉取到底跑没跑」**。而这是个靠 launchd 维持的库：
    机器睡着的那个点 `StartCalendarInterval` **不会补跑**，
    于是漏跑在库上**看不出任何痕迹**（没有告警、没有计数变化，
    只是「今天没更新」）。

    ⚠ 实测这一项本该报警：state 里 `last_ok_at = 2026-10-07 19:35`，
    距当时已 ~38 小时，而 `arxiv_pull.py --min-hours` 默认 **20**。

    ⚠ **缺文件不等于健康**：`from-library` 之外的部署方式可能压根不写
    state。所以「没有 state」要**明说**（可能是没配定时），
    而不是安静跳过 —— 安静跳过正是本文件反复治的那族。
    """
    out: Dict[str, Any] = {"present": False, "path": "", "reason": "",
                          "last_ok_at": "", "hours_since": None,
                          "last_new": None, "last_result": "", "stale": None,
                          "db": "", "db_matches": None}
    try:
        from core.paths import data_root
        p = Path(state_path) if state_path else (data_root() / "arxiv_pull_state.json")
    except Exception as e:                                   # noqa: BLE001
        out["reason"] = "取 data_root 失败：%s" % e
        return out
    out["path"] = str(p)
    if not p.exists():
        out["reason"] = ("没有 %s —— 定时拉取**要么没配、要么从没成功跑过一次**"
                        % p.name)
        return out
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:                                   # noqa: BLE001
        out["present"] = True
        out["reason"] = "state 文件**读不出来**：%s" % e
        return out
    out["present"] = True
    out["last_result"] = str(raw.get("last_result") or "")
    out["last_new"] = raw.get("last_new")
    # ⚠⚠ 2026-10-21 第十七轮：**这份记录说的是不是当前这个库，而且那个库还在不在**。
    #   状态文件是**共享**的（夜间任务 / 面板 / 试跑都写它）⇒
    #   一次对着别的库的运行会把「日更跑没跑」的体检也带偏
    #   （实测：生产状态里记着一批写进临时库的 59 篇）。
    #   ⇒ 用**同一把尺子**（`core/pull_state.binding`）⇒ 与调度/面板同一口径。
    #
    #   ⚖⚠ **判决只当附加子句，⛔ 不提前返回**：
    #     「这份记录说的是哪个库」与「上次成功是什么时候 / 漏没漏跑」
    #     是**两件独立的事** ⇒ 绑定不对**不取消**后者的判断。
    #     （既有判据 `tests/scripts/test_parse_coverage_report.py::
    #      test_从没成功过必须说从没成功过` 就要求「没记库」时
    #       照样给 `hours_since` / `stale`。）
    out["db"] = str(raw.get("db") or "")
    bind_note = ""
    try:
        from core import pull_state
        # ⚖ 四档：`ok` / `other_db` / `missing_db` / `unknown_db`
        #   ⇒ 「不知道是哪个库」⛔ 不许说成「另一个库」。
        bind = pull_state.binding(raw, pull_state.current_db_path())
        out["db_matches"] = bind["same"]
        out["db_binding"] = bind
        if bind["verdict"] == pull_state.BINDING_OTHER:
            bind_note = ("state 记的是**另一个库**（%s）⇒ 它说的不是当前这个库的日更；"
                         % out["db"])
        elif bind["verdict"] == pull_state.BINDING_MISSING:
            bind_note = ("state 记的库**现在不存在**（%s）⇒ 那次入库无法在当前库里核实；"
                         % out["db"])
        elif bind["verdict"] == pull_state.BINDING_UNKNOWN:
            bind_note = "state **没记**是哪个库 ⇒ 那次成功是哪个库的不知道；"
    except Exception as e:                                   # noqa: BLE001
        out["reason"] = "判「这份记录是哪个库」失败：%s: %s" % (type(e).__name__, e)
        return out
    ts = raw.get("last_ok_at") or ""
    out["last_ok_at"] = str(ts)
    # ⚖⚠⚠ **时钟永远照判，绑定问题只作附加子句**（2026-10-21 定）。
    #   ⚖ 为什么不能因为「记录说的是别的库」就把漏跑判断**取消**：
    #     那个时钟说的是「**上一次成功的拉取**是什么时候」⇒ 它是**调度健康度**
    #     ⇒ 当前库上一次被成功拉取是什么时候，只能从它推
    #     ⇒ 而且状态文件是**共享**的：对着别的库跑一次会把状态覆盖掉
    #     ⇒ ⇒ 当前库的拉取会被**藏起来** ⇒ 这时更该报警，不是更该安静。
    #   ⚖ 既有判据 `tests/scripts/test_arxiv_pull_rotation_state.py::
    #     test_T7_端到端_失败运行不能把漏跑检测变绿` 要求 `stale is True`
    #     （它的夹具里状态记的库也**不是**当前这个库 ⇒ 取消时钟就会把它打红）。
    #   ⇒ 绑定不对时**照常报漏跑**，并**额外**说清「这条记录说的不是当前这个库」。
    if not ts:
        out["reason"] = bind_note + "state 文件里没有 `last_ok_at` ⇒ **从来没成功过**"
        return out
    try:
        import datetime as _dt
        when = _dt.datetime.strptime(str(ts), "%Y-%m-%d %H:%M:%S")
        hours = (_dt.datetime.now() - when).total_seconds() / 3600.0
    except Exception as e:                                   # noqa: BLE001
        out["reason"] = bind_note + "`last_ok_at` 解析不了（%s）：%r" % (type(e).__name__, ts)
        return out
    out["hours_since"] = round(hours, 1)
    # ⚠ 20 小时是 `arxiv_pull.py --min-hours` 的默认值。真正的调度间隔
    #   取决于用户装 launchd 时传的参数，体检无从得知 ⇒ 措辞说「按默认 20 小时算」。
    out["stale"] = hours > 20.0
    # ⚖⚠ **内容核对**：状态说入库 N 篇，当前这个库里到底有几篇？
    #   ⚠ 这一维**不能靠存在性判**（体检自己会把空库建出来 ⇒ 把「库不见了」洗白）
    #   ⇒ ⇒ 问一个不会被副作用改掉的问题。
    content = pull_state.content_check(raw, paper_count)
    out["content_check"] = content
    notes = []
    if bind_note:
        notes.append(bind_note.rstrip("；"))
    if content and content.get("verdict") == pull_state.CONTENT_CONTRADICTION:
        notes.append(content["reason"])
    if notes:
        # ⚠ 绑定/内容不对**不取消**漏跑判断 ⇒ 但**必须说出来**（否则体检会说「正常」）
        out["reason"] = "；".join(notes)
    return out


def _dpr_source_alive() -> Dict[str, Any]:
    """DPR 源仓库还在不在、**实际能读出多少篇** —— 它决定 ingest 能否重导。

    关键：**别用 ``len(list(docs/papers.iterdir()))`` 判活**。
    实测踩过：`docs/papers/` 顶层只有 4 项（年份目录 + meta），
    看着像「源数据被清空了」，但真正决定能导入多少篇的是
    ``iter_unique_papers()`` 递归后的结果 —— 834 篇，一篇不少。
    按文件数判活会得出「数据不可再生」的错误结论，白白惊动用户。
    """
    info: Dict[str, Any] = {"exists": False, "papers_dir": False,
                            "top_level_files": 0, "readable_papers": 0}
    try:
        from db.dpr_source import DEFAULT_DPR_ROOT, iter_unique_papers
        root = _p(str(DEFAULT_DPR_ROOT))
        info["root"] = str(root)
        info["exists"] = root.is_dir()
        d = root / "docs" / "papers"
        info["papers_dir"] = d.is_dir()
        if d.is_dir():
            info["top_level_files"] = sum(1 for _ in d.iterdir())
        if info["papers_dir"]:
            # 以实际能读出的篇数为准，而不是目录里的文件数
            info["readable_papers"] = len(list(iter_unique_papers(root)))
    except Exception as e:
        info["error"] = "%s: %s" % (type(e).__name__, e)
    return info


def _source_health(db: Path) -> Dict[str, Any]:
    """**源可用性**体检：每篇论文的原文现在还能不能拿到。

    2026-10-01 加。起因是实测发现两件事：

    1. 应用长期只存派生物，源文本留在**仓库外**的 ``../daily-paper-reader``。
       源目录一挪/一删，索引就成了只能读不能修的孤儿：还能检索、还能带引用
       回答，但没法重新分块、没法拿回原文核对。现已改为导入时把源文本复制
       进 ``data_root()/papers/``（``db/dpr_source.localize_source``）。
    2. ``pdf_path`` 列里躺着 38 条指向 macOS 临时目录的**测试残留**，
       其中 35 篇是合成填充文本（标题形如「survey」「paper」），
       曾经占掉 ``retrieval`` 59%、``survey`` 81% 的检索命中。

    所以这个检查问三个问题，缺一不可：
      - 本地源：meta_json.local_txt 指向的文件**真的存在**吗
      - 外部源：DPR 根目录还在吗（老库的论文还没有本地副本）
      - 残留：还有多少 pdf_path 指向已经不存在的路径
    """
    out: Dict[str, Any] = {"checked": 0, "local_ok": 0, "local_missing": 0,
                           "no_local": 0, "stale_pdf_path": 0, "errors": []}
    # ⚠⚠⚠ 2026-10-14 修（**两种病因被混成一个数**）：
    #   「没有本地源」有两类，处方**完全相反**：
    #     · `chunk_basis = api`  ⇒ 本来就只有摘要，**从来不需要**源文本（正常）
    #     · `chunk_basis = fulltext` ⇒ 切块时**有**正文，而本地**拿不到**
    #       ⇒ 这才是 docstring 说的「只能读不能修的孤儿」：
    #         还能检索、还能带引用回答，但**没法重新分块、没法拿原文核对**。
    #   ⚠ 真库实测两者差一个数量级（2026-10-14）：
    #     no_local 里 api 基 **3,012**（正常） vs fulltext 基 **14,871**（真问题）
    #   ⇒ 混报成「尚无本地源 17887」会让那个 14,871 **淹没在正常项里**。
    #
    # ⚠ 成因已查实：`scripts/papers/backfill_proceedings.py` 走「现场下 PDF →
    #   `extract_pdf_text(raw)` → 直接切块」，⚠ **从不把正文写成 .txt**
    #   （对照：`db/arxiv_source.fetch_fulltext` **会**写，所以盘上有 1071 个 .txt）
    #   ⇒ `official_proceedings` 的 14,721 篇 fulltext 基论文是**无法重切块**的。
    out["no_local_with_fulltext"] = 0
    out["no_local_api_only"] = 0
    if not db.is_file():
        return out
    try:
        conn = _connect(db)
        rows = conn.execute("SELECT id, pdf_path, meta_json FROM papers").fetchall()
    except Exception as e:  # noqa: BLE001 - 体检脚本不能自己炸
        out["errors"].append("%s: %s" % (type(e).__name__, e))
        return out
    for _pid, pdf_path, meta_json in rows:
        out["checked"] += 1
        if pdf_path and not _p(pdf_path).is_file():
            out["stale_pdf_path"] += 1
        try:
            meta = json.loads(meta_json) if meta_json else {}
        except (TypeError, ValueError):
            meta = {}
        local = meta.get("local_txt")
        if not local:
            out["no_local"] += 1
            # ⚠⚠ 分两种病因（见函数开头 out 的注释）：
            # ⚗ `api` 基是「本来就只有摘要」＝正常；
            # ⚗ `fulltext` 基是「切块时有正文、本地拿不到」＝**真问题**
            if isinstance(meta, dict) and meta.get("chunk_basis") == "fulltext":
                out["no_local_with_fulltext"] += 1
            else:
                out["no_local_api_only"] += 1
        elif _p(local).is_file():
            out["local_ok"] += 1
        else:
            out["local_missing"] += 1
    return out


def _registered_backfill_sources() -> Optional[List[str]]:
    """`backfill_proceedings.SOURCES` 登记了哪些前缀。

    ⚠⚠ **读生产那份，不重写一份列表** —— 判据与实现的「同一个键」
    必须来自同一处，否则两边漂移时这个检查会安静地变成恒绿
    （与 `test_R12_三个源都要登记` 只查 `set(SOURCES)` 是同一族：
    「键存在」不等于「键对应的能力真的会被行使」）。

    ⚠ 读不到就返回 `None`（**不编**）：体检脚本不能自己炸，
    也不能在读不到源定义时报出一个编出来的前缀清单。
    """
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "_bp_src", str(_ROOT / "scripts" / "papers" / "backfill_proceedings.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return sorted(mod.SOURCES.keys())
    except Exception:                                          # noqa: BLE001
        return None


def _proceedings_coverage(db: Path) -> Dict[str, Any]:
    """**会议正文覆盖**：每个前缀**实际被行使了多少**。

    ⚠⚠ 2026-10-12 加。冲着「能力登记在册却从未行使」去的。

    `backfill_proceedings.SOURCES` 里 `pmlr` / `cvf` **早就登记了**，
    `preflight()` 也能逐源探活 —— 可 `--prefix` 默认 `acl`，
    help 里还写着「本机唯一可达的源」，于是那两条**从未被跑过**：

        ACL 2026  4613 篇 → fulltext 4533（99%）
        ICML 2026 6552 篇 → fulltext    0（0%）
        CVPR 2026  4042 篇 → fulltext    0（0%）

    ⇒ 缺口**不是均匀分布**，而是两个会场整块没有正文，
    而它们的 PDF 公开可下、管线早就在册。挂了数周没人发现。

    ⚠⚠ 这里量的是「**登记了 N 个源，实际行使了几个**」这个**差**。
    「0 篇」和「没试过」在数据上**长得一模一样** ——
    只报 0 篇没人知道该去调什么；显式对照登记才说得清处方。
    """
    out: Dict[str, Any] = {"rows": {}, "idle": [], "checked": 0,
                           "registered": _registered_backfill_sources(),
                           "registered_known": False, "errors": []}
    if not db.is_file():
        return out
    out["registered_known"] = out["registered"] is not None
    try:
        conn = _connect(db)
        try:
            rows = conn.execute(
                "SELECT id, source, meta_json FROM papers").fetchall()
            try:
                body = {r[0] for r in
                        conn.execute("SELECT DISTINCT paper_id FROM chunks")}
            except sqlite3.OperationalError:
                body = set()
        finally:
            conn.close()
    except Exception as e:                                      # noqa: BLE001
        out["errors"].append("%s: %s" % (type(e).__name__, e))
        return out

    # ⚠ 判据**只有一个定义**：`scripts.score_papers._basis_of`。
    #   这里**不重写**一份「什么算有正文」——`_db_stats` 已经是这么做的，
    #   重写会让两个数漂移，而漂移之后没人说得清该信哪个。
    try:
        from scripts.papers.score_papers import _basis_of
    except Exception as e:                                      # noqa: BLE001
        out["errors"].append("拿不到 _basis_of：%s: %s" % (type(e).__name__, e))
        return out

    acc: Dict[str, Dict[str, int]] = {}
    for pid, source, raw in rows:
        out["checked"] += 1
        # ⚠⚠ **arXiv 的 id 里没有冒号**（`2506.00253v3`）——
        #   直接 `pid.split(":")[0]` 会把**整条 id** 当成前缀，
        #   于是变成「每篇论文一行」的垃圾输出（我第一版就踩了，
        #   真库跑出来几百行 `✗ 2512.04752v2 ... = 0.0%`）。
        # ⇒ 只有**真带冒号**的才算前缀，其余归到 `source` 列。
        psid = str(pid or "")
        key = psid.split(":", 1)[0] if ":" in psid else \
            ("source=%s" % (source or "?"))
        d = acc.setdefault(key, {"total": 0, "fulltext": 0})
        d["total"] += 1
        try:
            if _basis_of(raw, pid in body) == "fulltext":
                d["fulltext"] += 1
        except Exception as _exc:                                       # noqa: BLE001
            logger.debug("Skipped item after error in scripts/papers/doctor_papers.py:698: %s", _exc)
            continue
    out["rows"] = acc

    # ⚠ 只有**登记在册**的源，0 覆盖才是「该去跑它」的信号；
    #   未登记的源 0 覆盖是别的问题（多半是没那批论文）。
    reg = out["registered"] or []
    out["idle"] = sorted(p for p in reg
                         if acc.get(p, {}).get("total", 0) > 0
                         and acc[p]["fulltext"] == 0)
    return out


def _orphan_source_files(db: Path, limit: int = 12) -> Dict[str, Any]:
    """**孤儿全文**：`<data_root>/papers/` 里有、却没有任何论文行认领的 .txt。

    2026-10-02 加。起因是实测踩到过：跑 arXiv 拉取的试跑时，全文被下到了
    真实存储，但那次的临时库里没有对应论文行 —— 留下 2 个 161KB 的孤儿，
    而 `_source_health` **结构上就发现不了**：它只遍历 papers 行，
    没有论文行的文件根本不会进入视野。

    判据是「meta_json 里声明的 local_txt **路径集合**」与「目录里实际的文件」
    求差。

    为什么不反过来「按文件名反推 id、再去库里找」：那条路要求我**知道并复现**
    `_safe_local_name` 的命名规则，而那个规则对含斜杠的 id（bioRxiv 的
    `10.1101/2025.11.14.688412v3`）会追加 sha1 短哈希防撞名，落地文件名
    是**不可逆**的 —— 一旦规则改了，探测就会把正常源判成孤儿，而且报错信息
    会指向「数据坏了」而不是「规则变了」。按声明路径比对则完全不依赖命名规则。

    （2026-10-02 实测：把比对改成「按 stem」在当前数据上**完全等价** ——
     meta_json 里存的就是磁盘真实路径，两种做法都必然匹配。撤掉了那条
     自称能区分二者的用例：它区分不了，留着等于文档在说谎。）
    """
    out: Dict[str, Any] = {"dir": None, "total_txt": 0, "orphans": 0,
                           "sample": []}
    from core.paths import data_path
    root = data_path("papers")
    out["dir"] = str(root)
    if not root.is_dir():
        return out
    if not db.is_file():
        # 没有库就没有「论文行」，也就无从判断谁认领谁 —— 把整个目录报成
        # 孤儿是纯噪音（用户可能只是还没导入过）。仍然报 total_txt，
        # 让人知道本地存了多少原文。
        try:
            out["total_txt"] = sum(1 for _ in root.glob("*.txt"))
        except OSError:
            pass
        out["note"] = "论文库不存在，未判定孤儿"
        return out
    try:
        claimed = set()
        if db.is_file():
            conn = _connect(db)
            try:
                for (raw,) in conn.execute("SELECT meta_json FROM papers"):
                    try:
                        meta = json.loads(raw or "{}")
                    except (TypeError, ValueError):
                        continue
                    loc = meta.get("local_txt") if isinstance(meta, dict) else None
                    if loc:
                        try:
                            claimed.add(_p(loc).resolve())
                        except OSError:
                            pass
            finally:
                conn.close()
    except Exception as e:  # noqa: BLE001 - 体检脚本不能自己炸
        out["error"] = "%s: %s" % (type(e).__name__, e)
        return out

    orphans = []
    for f in sorted(root.glob("*.txt")):
        out["total_txt"] += 1
        try:
            if f.resolve() not in claimed:
                orphans.append(f)
        except OSError:
            pass
    out["orphans"] = len(orphans)
    out["sample"] = [f.name for f in orphans[:limit]]
    out.update(_classify_orphans(orphans, db))
    return out


def _classify_orphans(orphans, db):
    """把孤儿分成「可删」与「保留」两类（2026-10-07 加）。

    ⚠⚠ **原实现只回答「谁认领」，不回答「删了安不安全」** ——
    而它在报告里写的是「确认无用可删」，等于给了一条**危险建议**。
    实测（2026-10-07）真库 53 个孤儿里有 **3 个删了会丢溯源原文**：
    那 3 篇论文**在库里、已切块**，但它的 `.txt` 是**唯一在库的全文**
    （`meta_json.local_txt` 没指回来）⇒ 删了就没有原文可复现了。

    分类（全部以 meta 声明路径为准，**不猜命名规则**）：
    · `safe_to_delete`   论文**已有另一份在库全文** ⇒ 本文件是旧版本/冗余，可删。
    · `keep_sole_source` 论文**没有任何在库全文** ⇒ 本文件是该论文唯一原文，**别删**。
    · `no_paper_row`     库里**根本没有对应论文行**（下了全文没入库）⇒ 真死重，可删。
    """
    import re
    result = {"safe_to_delete": 0, "keep_sole_source": 0, "no_paper_row": 0,
              "keep_sample": []}
    if not orphans:
        return result
    try:
        conn = _connect(db)
    except Exception:  # noqa: BLE001
        return result
    try:
        # id -> 声明的 local_txt（可能为 None）；另建 base id 索引（去版本后缀）
        loc_by_id, base_index = {}, {}
        for pid, raw in conn.execute("SELECT id, meta_json FROM papers"):
            try:
                meta = json.loads(raw or "{}")
            except (TypeError, ValueError):
                meta = {}
            loc = meta.get("local_txt") if isinstance(meta, dict) else None
            loc_by_id[pid] = loc
            stem = str(pid).split(":", 1)[-1]
            base_index.setdefault(re.sub(r"v\d+$", "", stem), []).append(pid)

        for f in orphans:
            base = re.sub(r"v\d+$", "", f.stem)
            pids = base_index.get(base, [])
            if not pids:
                result["no_paper_row"] += 1
                continue
            has_other = False
            for pid in pids:
                loc = loc_by_id.get(pid)
                if not loc:
                    continue
                try:
                    other = _p(loc).resolve()
                except OSError:
                    continue
                if other != f.resolve() and other.exists():
                    has_other = True
                    break
            if has_other:
                result["safe_to_delete"] += 1
            else:
                result["keep_sole_source"] += 1
                if len(result["keep_sample"]) < 12:
                    result["keep_sample"].append(f.name)
    except Exception as _exc:  # noqa: BLE001 - 体检脚本不能自己炸
        logger.debug("Ignored error in %s: %s", __name__, _exc)
    finally:
        conn.close()
    return result


#: 抽检全文时在文件里取样的相对位置（避开开头的大段作者/摘要区）
_FULLTEXT_PROBE_FRACS = (0.10, 0.30, 0.50, 0.70, 0.90)
#: 每个取样点取多长的窗口
_FULLTEXT_SNIPPET = 120
#: 体检要快 ⇒ 抽检篇数有上限；**报告里会写明样本量**，不假装是全量。
_FULLTEXT_MAX_PAPERS = 40


def _fulltext_verbatim(db: Path,
                       max_papers: int = _FULLTEXT_MAX_PAPERS
                       ) -> Dict[str, Any]:
    """**磁盘上的全文，有多少逐字进了 chunks。**

    ## ⚠⚠ 2026-10-07 重写：原来这个函数报的比值是**按构造 >100%** 的

    原来是：

        used_ratio = SUM(LENGTH(chunks.text)) / Σ 有 local_txt 的文件大小

    真机实测 **102.9%**，而报告里印的是
    「**只有 102.9% 的已落地全文进了索引**」——
    覆盖率超过 100% 的句子在数学上不成立。

    根因是**分子分母不是同一个集合**：

    | | 覆盖的论文 |
    |---|---|
    | 分子 `SUM(LENGTH(chunks.text))` | 全库**有 chunk** 的 799 篇 |
    | 分母 Σ `local_txt` 文件大小 | **786** 篇（只有它们在盘上） |

    ⚠ 而且就算两边对齐也救不回来：分块是**滑窗**，块间 overlap 会让
      合计字节必然大于文件字节（同口径对齐后实测仍 **101.1%**）。
    ⇒ `avg_chunks_per_paper` 犯的是同一个错：
      47867 块 ÷ 786 篇，两个数来自不同集合。

    ## 它当时为什么看着是对的

    这个函数是 2026-10-02 加的，**当时那批库确实每篇只有 1 个 chunk**
    （摘要级知识卡），结论成立。后来全文切进了索引
    （现在 799 篇 / 47867 块），而**结论被写死在了渲染层**。

    ## 现在量的是那个真问题

    对**同时**有本地全文文件与 chunks 的论文，在文件的 5 个位置取窗口，
    去**该论文自己的** chunks 里逐字找 ——
    「文件中间的一段话，原样进了索引没有」。

    真机实测（抽 80 篇 / 400 个取样点）：**398 命中 = 99.5%**，
    78/80 篇整篇全中。未命中的取样点经核对是
    **公式/作者列表区的切分归一化边界**，不是内容缺失。

    ⚠ 这条量的是**逐字**命中，比检索（FTS5 + embedding 会分词）
      更严 ⇒ 命中率低不等于检索不到，命中率也不能反推「检索得到」。
      报告里只陈述量到的东西。
    """
    out: Dict[str, Any] = {
        "papers_with_text": 0,     # 有本地全文文件且文件在盘的篇数
        "disk_bytes": 0,
        "papers_both": 0,          # 同时还有 chunks 的篇数
        "checked": 0,              # 本次实际抽检的篇数
        "samples_total": 0,
        "samples_hit": 0,
        "misses": [],              # [{paper_id, name, at_pct}]
        "errors": [],
    }
    if not db.is_file():
        return out
    try:
        conn = _connect(db)
        with_chunk = {r[0] for r in conn.execute(
            "SELECT DISTINCT paper_id FROM chunks")}
        rows = conn.execute("SELECT id, meta_json FROM papers").fetchall()
    except Exception as e:  # noqa: BLE001 - 体检脚本不能自己炸
        out["errors"].append("%s: %s" % (type(e).__name__, e))
        return out

    cands: List[tuple] = []
    for pid, meta_json in rows:
        try:
            meta = json.loads(meta_json) if meta_json else {}
        except (TypeError, ValueError):
            meta = {}
        local = meta.get("local_txt")
        if not local:
            continue
        p = _p(local)
        if not p.is_file():
            continue
        out["papers_with_text"] += 1
        try:
            out["disk_bytes"] += p.stat().st_size
        except OSError:
            pass
        if pid in with_chunk:
            cands.append((pid, p))

    out["papers_both"] = len(cands)
    cands.sort()
    if max_papers and len(cands) > max_papers:
        # 等距抽样（不是取前 N 篇 —— 那会偏向前半段）
        step = len(cands) / float(max_papers)
        cands = [cands[int(i * step)] for i in range(max_papers)]

    for pid, p in cands:
        try:
            body = _norm_ws(p.read_text(encoding="utf-8", errors="ignore"))
            # ⚠⚠ **不要 ORDER BY seq**（本轮踩过）。
            #   这里只关心「这段文字在不在」，顺序毫无意义；
            #   而要求 `seq` 列存在，会让**老库/异构库**把整个抽检
            #   推进 except 分支 —— 结果是 `checked=0`、`samples_total=0`，
            #   **看起来像「一篇都没进索引」，实际是查询失败**。
            #   本轮实测就是这样空转的，被 `samples_total > 0` 那条抓住。
            blob = _norm_ws(" ".join(
                r[0] for r in conn.execute(
                    "SELECT text FROM chunks WHERE paper_id=?", (pid,))))
        except Exception as e:  # noqa: BLE001
            out["errors"].append("%s: %s" % (type(e).__name__, e))
            continue
        if not blob:
            continue
        out["checked"] += 1
        for frac in _FULLTEXT_PROBE_FRACS:
            off = int(len(body) * frac)
            snip = body[off:off + _FULLTEXT_SNIPPET]
            if len(snip) < _FULLTEXT_SNIPPET // 2:
                continue          # 文件太短，这个位置没有可取的窗口
            out["samples_total"] += 1
            if snip in blob:
                out["samples_hit"] += 1
            elif len(out["misses"]) < 5:
                out["misses"].append(
                    {"paper_id": pid, "name": p.name, "at_pct": int(frac * 100)})
    conn.close()
    return out


def _norm_ws(s: str) -> str:
    """折叠所有空白 —— 切分器会重排空白，逐字比必须先归一化。"""
    return re.sub(r"\s+", " ", s).strip()


def check(db_path: str) -> Dict[str, Any]:
    dev_db = _p(db_path) if db_path else _ROOT / "memory_store" / "papers.db"
    # dev_db 已由 _p 绝对化；active_db 走 data_root() 本身就是绝对路径
    try:
        from core.paths import data_root
        active_db = data_root() / "papers.db"
    except Exception:
        active_db = dev_db

    # ⚠⚠ 体检**自己**会碰到这个库 ⇒ 它是「内容核对」里那个篇数的来源。
    #   ⚠ `_db_stats` 用 `sqlite3.connect` ⇒ 对不存在的路径会**新建空库**
    #   ⇒ 所以「那个库不见了」**不能靠存在性判**（体检跑完路径就「存在」了）
    #   ⇒ ⇒ 靠**篇数**核对（状态说入库 N 篇，库里到底有几篇）。
    active_stats = _db_stats(active_db)
    report: Dict[str, Any] = {
        "active": active_stats,
        "dev": _db_stats(dev_db),
        "dpr_source": _dpr_source_alive(),
        "source_health": _source_health(active_db),
        "fulltext_verbatim": _fulltext_verbatim(active_db),
        "orphan_source": _orphan_source_files(active_db),
        "embed_leg": _embed_leg_probe(),
        # ⚠ 「登记了 N 个补正文源，实际行使了几个」——2026-10-12 补。
        #   冲的是「能力在册却从未行使」：ICML+CVPR 整块没正文挂了数周。
        "proceedings": _proceedings_coverage(active_db),
        # ⚠ 日更有没有在跑 —— 体检原来**完全不看** state 文件（2026-10-09 补）
        "pull_state": _pull_state(
            paper_count=(active_stats.get("papers")
                        if active_stats.get("ok") else None)),
        "in_git": _in_git_tracked(dev_db) if dev_db.exists() else False,
        "git_ignored": _ignored_by_git(dev_db),
        "in_dist": _in_dist(),
    }
    # 风险判定：能不能重新造出这份数据
    report["regenerable"] = report["dpr_source"].get("readable_papers", 0) > 0
    active = report["active"]
    report["verdict"] = "ok" if (active["ok"] and active["papers"] > 0) \
        else "missing"
    report["exit_code"] = EXIT_OK if report["verdict"] == "ok" else EXIT_MISSING
    return report


def render(r: Dict[str, Any]) -> str:
    L = []
    L.append("论文库体检")
    L.append("")
    for key, title in (("active", "当前生效的库"), ("dev", "仓库内开发库")):
        s = r[key]
        L.append("  [%s] %s" % (title, s["path"]))
        if not s["exists"]:
            L.append("      ✗ 不存在")
            continue
        if not s["ok"]:
            L.append("      ✗ 打不开：%s" % s["error"])
            continue
        L.append("      %d 篇 / %d chunk / %.1fMB"
                 % (s["papers"], s["chunks"], s["size_mb"]))
        if s["sources"]:
            L.append("      来源：%s"
                     % ", ".join("%s=%d" % kv for kv in sorted(s["sources"].items())))
        if s.get("embeddings", 0) == 0 and s["chunks"] > 0:
            L.append("      ⚠ embedding 为空 —— 向量检索这条腿是空的，只靠 FTS")
        # ⚠⚠⚠ 常驻检查：块→向量的**覆盖率**（2026-10-09 补）。
        #   原来只在 `embeddings == 0` 时报一句 ⇒ **部分覆盖完全静默**。
        cw = s.get("chunks_without_vector")
        # ⚠⚠ 2026-11-11：References 这类段**按策略不向量化**，必须从缺口里减掉，
        #   否则体检天天报 59299 条**永远修不好**的假缺口。
        #   ⚠ 但「减掉了」不等于「藏起来了」—— 下一行把它显式说破，
        #   否则又变成一条没人能解释的数（第 N 例假绿灯）。
        ns = s.get("non_semantic_chunks") or 0
        # ⚠⚠⚠ 2026-10-14 修：减法只能用「名单段里**真的没向量**的」那个数。
        #   原来减的是 `ns`（名单段**全部**块，含已向量化的）
        #   ⇒ 真库 cw=105,602 / ns=170,286 ⇒ max(0, −64,684) = **0**
        #   ⇒ 下面这条「⚠⚠ N/M 个块没有向量」**永不触发**，
        #   ⚠ 而它正是本文件为防「部分覆盖静默通过」而加的那一条。
        # ⚠ 拿不到名单时（`None`）**不许当成 0** —— 那会把「判断不了」
        #   渲染成「没有缺口」，正是本仓反复治的那族。
        nsg = s.get("non_semantic_without_vector")
        if nsg is None and ns:
            nsg = 0          # ⚠ 名单拿到了但这个新字段没有（旧 state/旧调用方）
        cw_real = max(0, (cw or 0) - (nsg if nsg is not None else 0))
        denom = max(s["chunks"] - ns, 1)
        ov = s.get("orphan_vectors")
        if cw_real:
            have = denom - cw_real
            # ⚠⚠ 2026-10-14：`%.2f` 会把 99.9992% 打成「100.00%」，而这一行
            #   **正在报警** ⇒ 扫一眼百分比就以为没事（既有判据钉住了 `%.2f%%`
            #   的形状，所以不改成别的格式，只把「等于 100」这一种夹掉）。
            pct = have / denom * 100
            if pct >= 100.0:
                pct = 99.99
            L.append("      ⚠⚠ **%d/%d 个块没有向量**（覆盖 %.2f%%）—— "
                     "这批的语义腿是空的"
                     % (cw_real, denom, pct))
            L.append("        最常见的成因：抓取时用了 `--no-embed`，或后端当时不可用"
                     "而静默降级；")
            L.append("        重切块会经 `ON DELETE CASCADE` **连带删掉**旧向量。")
            L.append("        ⇒ `scripts/papers/backfill_embeddings.py --apply` 补"
                     "（会先备份）。")
        if ns:
            L.append("      · 另有 **%d 个 %s 段的块按策略不向量化**——"
                     "它们装的是「1. 作者, 题名, 刊名, 年份」这类引用串，"
                     "没有可检索语义（向量化了只换来「这里引用了 [12]」的噪声）。"
                     "它们**仍在 FTS 里**，关键词检索照常命中。"
                     % (ns, "/".join(_non_semantic_labels())))
        if ov:
            L.append("      ⚠ **%d 条向量指向不存在的块**（孤儿）—— "
                     "库与索引已经不同步" % ov)

        # ⚠⚠⚠ 第五例假绿灯：向量**造出来了**不等于**有人用它**。
        #   `backfill_embeddings` 报「100% 完成」说的是库里有多少行向量；
        #   这一项问的是检索侧能不能连上后端、拿得到查询向量。
        #   端点不通 ⇒ `_embed_query` 返回 None ⇒ 向量腿整条被跳过，
        #   而 `retrieve()` 照样返回结果（退化成纯 FTS），**不报错、不提示**。
        el = r.get("embed_leg") or {}
        n_vec = s.get("embeddings", 0)
        if el.get("probed"):
            if el.get("reachable"):
                L.append("      ✓ 向量腿端点可达：%s（检索侧能用上那 %d 条向量）"
                         % (el.get("url"), n_vec))
            elif n_vec > 0:
                L.append("      ⚠⚠ 向量腿端点**不可达**：%s" % (el.get("reason") or el.get("url")))
                L.append("        库里躺着 %d 条向量，但**检索侧当前一条都用不上** ——" % n_vec)
                L.append("        `_embed_query` 拿不到查询向量 ⇒ 向量腿整条被跳过，")
                L.append("        `retrieve()` 静默退化成纯 FTS（不报错、不提示）。")
                L.append("        ⇒ 配 `PAPER_EMBED_URL=<真在跑的后端>` 再看这一项。")
        else:
            L.append("        ⚠ 向量腿端点没探成：%s" % (el.get("reason") or "原因未知"))

        # ── 会议正文覆盖：登记了 N 个源，实际行使了几个 ──────────────
        # ⚠⚠⚠ **契约：健康时一个字都不许多打**。
        #   `test_report_quiet_when_fully_parsed` / `..._on_empty_library`
        #   要求「全解析 / 空库时报告里**不得出现**『有全文』这三个字」。
        #   我第一版无条件打印前缀表 + 一行口径说明，而那行说明里
        #   **字面就含「有全文」** ⇒ 直接把两条既有判据打红。
        # ⇒ 三条硬约束：
        #   ① 一切正常 ⇒ **完全静默**（不是「打个勾」）；
        #   ② 只在 `idle` 非空、或**读不到登记**（那本身就是要报的）时才渲染；
        #   ③ 口径说明里**不许出现「有全文」**这三个字 —— 那是既有判据的哨兵词。
        pc = r.get("proceedings") or {}
        prow = pc.get("rows") or {}
        reg = pc.get("registered")
        idle = pc.get("idle") or []
        if reg is None and pc.get("errors"):
            L.append("      ⚠ 会议覆盖检查：读不到 backfill_proceedings.SOURCES ⇒ "
                     "无法判断哪些前缀是「该去跑却没跑」")
        elif idle:
            shown = {k: v for k, v in prow.items() if v.get("total", 0) > 0}
            L.append("")
            L.append("  会议正文覆盖（按前缀；无冒号的 id 归到 source 列）：")
            # 口径说明：⚠ 措辞里**不能出现「有全文」**（既有判据的哨兵词）。
            L.append("      （口径：chunk_basis=fulltext，比下面那个 local_txt "
                     "的窄口径宽 —— 补正文脚本从 PDF 在内存里解析，不落 txt）")
            ordered = sorted(shown.items(), key=lambda kv: -kv[1]["total"])[:15]
            for pfx, v in ordered:
                ratio = v["fulltext"] / v["total"] * 100 if v["total"] else 0.0
                mark = "✓" if ratio > 0 else "✗"
                tag = "（已登记的补正文源）" if reg and pfx in reg else ""
                L.append("      %s %-22s fulltext %-6d/%-6d = %5.1f%%%s"
                         % (mark, pfx, v["fulltext"], v["total"], ratio, tag))
            if len(shown) > len(ordered):
                L.append("      …另有 %d 个前缀未列出" % (len(shown) - len(ordered)))
            L.append("      ⚠⚠ %d 个**已登记却一篇正文都没补上**的源：%s"
                     % (len(idle), " · ".join(idle)))
            L.append("        这不是数据不可得，是**管线没被行使** —— "
                     "`SOURCES` 里早就登记了，`preflight` 也能探活，")
            L.append("        只是 `--prefix` 默认 acl。⇒ 去跑：")
            L.append("          .venv/bin/python scripts/papers/backfill_proceedings.py "
                     "--prefix %s --apply --backup <路径>" % ",".join(idle))
            L.append("        ⚠ 新补的块**没有向量** ⇒ 另一轮 "
                     "`backfill_embeddings.py`（这才是「入库了≠能用」）")
        for e in (pc.get("errors") or [])[:3]:
            L.append("      ⚠ 会议覆盖检查：%s" % e)

        # ⚠⚠ 别把上面那行读成「18142 篇被解析成了 47867 块」。
        #   `papers` 是**入库的论文行**，`chunks` 只来自被解析过的那部分，
        #   两个数分母不同 —— 并排打印出来正好造成这个误读
        #   （2026-10-07 实测：18142 篇里只有 799 篇有 chunk = 4.4%）。
        #
        # ⚠⚠⚠ 更正过一次措辞，别再退回旧说法：这 N 篇**仍然在检索范围内**。
        #   `papers_fts`（标题/摘要那条腿）实测**覆盖全部 18142 篇**，
        #   含这 17343 篇 ⇒ 说它们「检索召不回」是错的，那是把
        #   「没有向量」推广成了「召不回」（`papers_fts` 一直在参与）。
        #   真正丢的是**语义腿**：无 chunk ⇒ 无向量 ⇒ 近义/跨语言查询
        #   （「模型编造事实」vs 论文里的 hallucination）命不中它们。
        parsed = s.get("parsed_papers", 0)
        if s["papers"] > 0 and parsed < s["papers"]:
            unparsed = s["papers"] - parsed
            pct = parsed / s["papers"] * 100
            ft = s.get("fulltext_papers", 0)
            L.append("      ⚠ 有全文 %d/%d = %.1f%% · 有 chunk %d（= %.1f%%）"
                     % (ft, s["papers"], ft / s["papers"] * 100,
                        parsed, pct))
            L.append("        ⚠⚠ 这两个数**不能混**：「有 chunk」里包含"
                     "**只有摘要的论文**（抓取时无全文也切摘要块）")
            L.append("        ⇒ 真正的全文覆盖率是上面那个 %.1f%%，不是 %.1f%%。"
                     % (ft / s["papers"] * 100, pct))
            # ⚠⚠ 这三行原来**只有第三行**，而且它是个**没有主语的悬空片段**
            #   （`title/abstract/venue，**没有全文、没有 chunk、没有向量**。`）。
            #   `unparsed` 算出来却**从没被用过** —— 显然原意就是这里的主语。
            #   ⇒ 危害不在「句子难看」，在**主语丢了它会自动贴到上一个数上**：
            #   紧挨着的上一句是「真正的全文覆盖率是上面那个 4.7%」，
            #   于是读者会以为「没有全文」说的是那 **871 篇** ——
            #   而那 871 篇恰恰**是有全文的**。这是本文件里最危险的一种错。
            L.append("        剩下 %d 篇只有 title/abstract/venue，"
                     "**没有全文、没有 chunk、没有向量**。" % unparsed)
            L.append("        ⚠ 它们**仍在 papers_fts 检索范围内**（仍可被字面词"
                     "命中），丢的是**语义腿**：")
            L.append("        近义/跨语言查询（如「模型编造事实」↔ hallucination）"
                     "召不中它们。")
            L.append("        ⇒ 别拿 %d 当**向量**语料规模，那 %d 篇才是。"
                     % (s["papers"], parsed))
            # ⚠ 「有全文」有两个数，必须都报出来并说清差在哪（见 _db_stats 注释）
            bc = s.get("body_chunked_papers")
            if bc is not None and bc != ft:
                L.append("        ⚠⚠ 「有全文」其实有**两个不同的数**，别混：")
                L.append("           %d 篇**磁盘上有全文文件**（meta_json.local_txt 声明）；"
                         % ft)
                L.append("           %d 篇**索引里的块确实由正文切出** —— "
                         "`score_papers.py` 的 `basis=\"fulltext\"` 用的是**这个**。"
                         % bc)
                L.append("           差 %d 篇：有全文文件，但当初切块用的是摘要。"
                         % (ft - bc))

    # ── 日更有没有在跑 ────────────────────────────────────────────
    # ⚠ 体检原来完全不看 `arxiv_pull_state.json`。而这是个靠 launchd
    #   维持的库：机器睡着的那个点 `StartCalendarInterval` **不会补跑**，
    #   漏跑在库上**不留任何痕迹**（没告警、计数只是没涨）。
    ps = r.get("pull_state") or {}
    reason = str(ps.get("reason") or "")
    content = ps.get("content_check") or {}
    contradicted = content.get("verdict") == "contradiction"
    if ps.get("present") and ps.get("hours_since") is not None and not reason:
        if ps.get("stale"):
            L.append("  ⚠⚠ **日更停了**：上次成功 %s，已过 %.1f 小时"
                     % (ps["last_ok_at"], ps["hours_since"]))
            L.append("      按 `arxiv_pull.py --min-hours` 的**默认 20 小时**算，"
                     "这已经漏跑至少一轮。")
            L.append("      ⚠ launchd 的 `StartCalendarInterval` 在机器关着的"
                     "那个点**不会补跑**")
            L.append("        ⇒ 得手动补一次：`python3 scripts/papers/arxiv_pull.py "
                     "--if-due`")
            if ps.get("last_new") is not None:
                L.append("        （上一次拉取新增 %s 篇）" % ps["last_new"])
        else:
            L.append("  ✓ 日更正常：上次成功 %s（%.1f 小时前，那次新增 %s 篇）"
                     % (ps["last_ok_at"], ps["hours_since"], ps["last_new"]))
    elif ps.get("present") and ps.get("hours_since") is not None:
        # ⚠⚠⚠ **判决说这份记录有问题 ⇒ ⛔ 不许说「日更正常」**
        #   （2026-10-21 实测踩到的正是这一档：状态说「入库 59 篇」，
        #    而当前这个库里一篇都没有 ⇒ 体检原印「✓ 日更正常」，
        #    那 59 篇其实不在任何库里。）
        #   ⚠ 判决**算出来了却没人读** = 另一种假绿灯 ⇒ 这里必须说出来。
        L.append("  ⚠⚠ **日更状态不可信**：%s" % reason.rstrip("；"))
        if contradicted:
            L.append("      上次成功 %s（%.1f 小时前）—— 记录说的**就是这个库**，"
                     "但**那次入库的论文不在里面**"
                     % (ps["last_ok_at"], ps["hours_since"]))
        else:
            L.append("      上次成功 %s（%.1f 小时前）—— 但**那条记录说的不是当前这个库的入库**"
                     % (ps["last_ok_at"], ps["hours_since"]))
        if ps.get("stale"):
            L.append("      ⚠ 按 `arxiv_pull.py --min-hours` 的**默认 20 小时**算，"
                     "这已经漏跑至少一轮 ⇒ 手动补一次："
                     "`python3 scripts/papers/arxiv_pull.py --if-due`")
        L.append("      ⇒ 这一项**查不到对不对**不是「没问题」。"
                 "手动跑一次 `scripts/papers/arxiv_pull.py --if-due` 就会重新生成它。")
    else:
        # ⚠ **缺 state 不等于健康** —— 安静跳过正是本文件反复治的那族
        L.append("  ⚠ **看不出日更有没有在跑**：%s"
                 % (reason or "体检没读到 state 信息"))
        L.append("    ⇒ 这一项**查不到**不是「没问题」。手动跑一次"
                 "`scripts/papers/arxiv_pull.py --if-due` 就会生成它。")

    L.append("")
    d = r["dpr_source"]
    L.append("  DPR 源：%s" % d.get("root", "?"))
    L.append("      docs/papers 顶层 %d 项，实际可读出 %d 篇"
             % (d.get("top_level_files", 0), d.get("readable_papers", 0)))
    L.append("")
    L.append("  git 跟踪：%s   gitignore：%s   dist 内：%s"
             % ("是" if r["in_git"] else "否",
                "已忽略" if r["git_ignored"] else "未忽略",
                r["in_dist"] or "无"))
    L.append("  可重新生成：%s" % ("是" if r["regenerable"] else "**否**"))

    h = r.get("source_health") or {}
    if h.get("checked"):
        L.append("")
        L.append("  源可用性（逐篇核对，共 %d 篇）：" % h["checked"])
        L.append("      本地源在：%d    声明了但文件已不在：%d    尚无本地源：%d"
                 % (h["local_ok"], h["local_missing"], h["no_local"]))
        # ⚠⚠ 2026-10-14：把「尚无本地源」拆成两种病因 —— 只有一种是真问题。
        nwf = h.get("no_local_with_fulltext") or 0
        if nwf:
            L.append("        ⚠ 其中 **%d 篇切块时用的是正文、本地却拿不到源文本**"
                     % nwf)
            L.append("          ⇒ 这批是 docstring 说的「只能读不能修的孤儿」："
                     "能检索、能带引用回答，")
            L.append("          但**没法重新分块、没法拿原文核对**。"
                     "（`backfill_proceedings.py` 切完不落盘 .txt）")
        nap = h.get("no_local_api_only") or 0
        if nap:
            L.append("        · 另 %d 篇本来就只有摘要（chunk_basis=api）—— 正常，"
                     "不需要源文本" % nap)
        L.append("      pdf_path 指向已消失的文件：%d" % h["stale_pdf_path"])

    fv = r.get("fulltext_verbatim") or {}
    if fv.get("papers_with_text"):
        L.append("")
        L.append("  全文是否进了索引（抽检逐字命中）：")
        L.append("      磁盘上有全文的 %d 篇，合计 %.1f MB" % (
            fv["papers_with_text"], fv["disk_bytes"] / 1e6))
        if fv.get("papers_both"):
            L.append("      其中同时有 chunks 的 %d 篇，本次抽检 %d 篇" % (
                fv["papers_both"], fv.get("checked", 0)))
            if fv.get("samples_total"):
                pct = fv["samples_hit"] / float(fv["samples_total"]) * 100
                L.append("      取样点逐字命中：%d/%d = %.1f%%" % (
                    fv["samples_hit"], fv["samples_total"], pct))
                if pct < 50:
                    # ⚠ 只有真的低才告警 —— 这一节以前是**无条件**说
                    #   「全文没进索引」，而实测是 99.5%
                    L.append("      ⚠ **命中率偏低**：多数取样点在索引里找不到原文，")
                    L.append("        重建：python3 scripts/papers/rechunk_fulltext.py")
                elif fv.get("misses"):
                    L.append("      未命中的取样点（多为公式/作者列表处的切分归一化边界）：")
                    for m in fv["misses"]:
                        L.append("        · %s @%d%%" % (m["name"], m["at_pct"]))
            else:
                # ⚠⚠ `papers_both > 0` 却一个取样点都没有 ⇒
                #   **抽检自己没跑起来**，不是「一篇全文都没进索引」。
                #   这两件事共用一个 0，含义完全相反，必须分开说
                #   （本轮就是这样空转过：查询要求 `seq` 列而库里没有）。
                if fv["papers_both"] and not fv.get("checked"):
                    L.append("      ⚠ **抽检没跑起来**：%d 篇有全文也有 chunks，"
                             "却一篇都没检查到" % fv["papers_both"])
                else:
                    L.append("      ⚠ 没有可用的取样点（文件太短或 chunks 为空）")
        else:
            L.append("      ⚠ **有全文文件，但一篇都没有 chunks** —— "
                     "这些全文检索不到")
            L.append("        重建：python3 scripts/papers/rechunk_fulltext.py")
        L.append("      ⚠ 这条量的是**逐字**命中，比检索（FTS5 + embedding 会分词）")
        L.append("        更严：命中率低 ≠ 检索不到，也不能反推「检索得到」。")
    if fv.get("errors"):
        L.append("      ⚠ 抽检读出错：%s" % "; ".join(fv["errors"][:3]))

    o = r.get("orphan_source") or {}
    if o.get("total_txt"):
        L.append("")
        L.append("  孤儿全文（%s）：" % o.get("dir", "?"))
        L.append("      .txt 共 %d 个，其中无人认领：%d"
                 % (o["total_txt"], o["orphans"]))
        if o["orphans"]:
            # 孤儿不是错误（下过一次全文但那次入库失败，下次会命中缓存），
            # 但它意味着「库和本地源对不上」，得能看见。
            L.append("      样例：%s" % ", ".join(o.get("sample") or []))
            # ⚠⚠ 2026-10-07 更正：原来这里写死「确认无用可删」，是**危险建议**——
            #   「无人认领」只说明没有论文行声明这个路径，**不说明删了安全**。
            #   实测真库 53 个孤儿里有 3 个是**该论文唯一在库的全文**（论文在、
            #   已切块，但 local_txt 没指回来）⇒ 删了就失去可复现的原文。
            #   ⇒ 现在按「能不能删」分类报，别再一句话劝人删。
            n_safe = o.get("safe_to_delete", 0) + o.get("no_paper_row", 0)
            n_keep = o.get("keep_sole_source", 0)
            L.append("      → 可删 %d（论文已有另一份在库全文 / 库里无对应论文行）"
                     % n_safe)
            if n_keep:
                L.append("      → ⚠ **别删 %d**：它们是各自论文**唯一在库的全文**"
                         % n_keep)
                L.append("         （论文在库里且已切块，只是 local_txt 没指回来；"
                         "删了就没有可复现的原文）")
                L.append("         样例：%s"
                         % ", ".join(o.get("keep_sample") or []))
        if h.get("errors"):
            L.append("      ⚠ 读取出错：%s" % "; ".join(h["errors"]))
        if h["local_ok"] == 0 and h["no_local"] > 0:
            L.append("      ⚠ **一篇本地源都没有** —— 这份索引只能读不能修：")
            L.append("        重新分块 / 拿回原文都做不到。")
            L.append("        修复：python3 scripts/papers/ingest_dpr.py（会把源复制进 %s）"
                     % "data_root()/papers")
        if h["stale_pdf_path"]:
            L.append("      ⚠ %d 条 pdf_path 是死链，会误导「这篇的原文在哪」"
                     % h["stale_pdf_path"])

    if not r["regenerable"] and r["dev"]["papers"] > 0:
        L.append("")
        L.append("  ⚠ 源数据已空，但库里有 %d 篇 —— 这份数据**无法重新生成**。" % r["dev"]["papers"])
        L.append("    请立刻备份：python3 scripts/papers/doctor_papers.py --backup")

    if r["verdict"] != "ok":
        L.append("")
        L.append("  ✗ 当前生效的库里没有论文，检索会返回空。")
        L.append("    修复：python3 scripts/papers/ingest_dpr.py --db %s" % r["active"]["path"])
    return "\n".join(L)


def _compact_backup(db: Path) -> None:
    """把备份从 WAL 模式落成单文件自包含（见 backup() 里的说明）。"""
    conn = _connect(db)
    try:
        conn.execute("PRAGMA journal_mode=DELETE")
        conn.commit()
    finally:
        conn.close()
    # 边车文件在 journal_mode 切回 delete 后可能被留下，清掉它们
    for suffix in ("-wal", "-shm"):
        side = db.with_name(db.name + suffix)
        try:
            if side.exists():
                side.unlink()
        except OSError:
            pass


def backup(r: Dict[str, Any], dest_dir: str) -> str:
    """复制开发库到备份目录，**并自检**。

    损坏的备份比没有备份更危险 —— 它会让你以为数据有第二份。
    所以复制完必须打开跑一遍 integrity_check，失败就明说。

    目标目录写不进去时（沙箱 / 权限）不抛裸 PermissionError，
    而是返回一句人话让上层决定怎么办。

    ## ⚠⚖⚠ 2026-10-20：这套自检**曾经是自证** ⇒ 现在走 `db.backup`

    ⚖⚖ 实测（`.runtime/probe_backup_wal.py`）：源库 **WAL 模式**，
    而「拷主文件」那套**不含 `-wal` 里尚未 checkpoint 的提交**
    ⇒ 源库 5 行（2 行只在 `-wal` 里）⇒ 备份**只有 3 行**
    ⇒ 而备份的 `PRAGMA integrity_check` 照样说 **"ok"**。

    ⇒ ⚖⚖ **「结构完好」≠「内容完整」**：
    `integrity_check` 只说「这是个结构良好的 SQLite 库」，
    **不会说「这个库跟你要备份的那个一样」**。

    ⇒ 所以现在走 `db.backup.make_verified_backup`：
    ① **在线备份 API** ⇒ 一致快照，**含 `-wal` 里的提交**，且**不写源库**；
    ② **与源库比行数** ⇒ 「少数据」这种情况才抓得到；
    ③ 落成**单个自包含文件**（WAL → delete，顺带清掉边车）。
    """
    src = _p(r["dev"]["path"])
    if not src.exists() or not r["dev"]["ok"]:
        return "备份未执行：开发库不存在或不可读"
    out = Path(dest_dir).expanduser()
    try:
        out.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        return "备份失败：无法创建 %s（%s）。请换一个你有写权限的目录，" \
               "或手动执行：cp %s <目标路径>" % (out, e.strerror or e, src)
    import datetime
    dst = out / ("papers.db.%s" % datetime.date.today().strftime("%Y%m%d"))
    try:
        rec = make_verified_backup(src, dst)
    except Exception as e:          # noqa: BLE001
        return "备份失败：%s（%s）" % (type(e).__name__, e)
    if not rec["ok"]:
        return "备份已写入但**自检失败**：%s —— 别信这个备份" % (rec["reason"],)
    n = rec["backup_counts"].get("papers") or 0
    if n == 0:
        return "%s 损坏（0 篇）—— 别信这个备份" % (dst,)
    return "%s（%d 篇，integrity ok）" % (dst, n)


def main() -> int:
    ap = argparse.ArgumentParser(
        description="论文库体检：papers.db 在哪、有没有被冻进包里、能否重新生成")
    ap.add_argument("--db", default=None, help="指定开发库路径")
    ap.add_argument("--json", action="store_true", help="输出 json")
    ap.add_argument("--backup", action="store_true",
                    help="体检通过时把开发库复制到 --backup-dir")
    ap.add_argument("--backup-dir", default="~/Documents/research-backup",
                    help="备份目录（默认 ~/Documents/research-backup）")
    args = ap.parse_args()

    # ⚠⚠⚠ 2026-10-09 补：**体检自己也得走配置的端点**。
    #   `resolve_embed_url()` 的回退探测**只探 loopback**，
    #   而脚本不在 `AppContext` / `server.lifespan` 那两条路上
    #   ⇒ 跑体检时 `PAPER_EMBED_URL` 从没被落成 ⇒ 探 11434 ⇒
    #   **谎报「向量腿端点不可达」**，而用户明明在 app 里配好了 zju-46。
    #
    #   ⚠ 这是本项目**连续第四次**栽在同一个根因
    #     （「我验过的那条路有 ⇒ 我以为所有路都有」）：
    #     ① 配置桥只接一条入口 → ② 补 arXiv 没回头查 incremental
    #     → ③ 补 incremental 没查脚本 → ④ 脚本里漏了体检。
    #
    #   ⚠ 谎报方向值得注意：体检说「不可达」会让人去排查**已经配好**的
    #     端点，于是要么白折腾，要么更糟——以为向量索引坏了，
    #     而其实只是体检自己没读配置。
    try:
        from app.backend.config import apply_embed_url_env
        apply_embed_url_env()
    except Exception as _exc:
        # ⚠ 体检不该因为读配置失败而起不来
        logger.debug("Ignored error in %s: %s", __name__, _exc)

    try:
        r = check(args.db)
    except Exception as e:
        print("体检脚本自身出错：%s: %s" % (type(e).__name__, e), file=sys.stderr)
        return EXIT_ERROR

    if args.backup and r["dev"]["papers"] > 0:
        msg = backup(r, args.backup_dir)
        if args.json:
            r["backup"] = msg
        else:
            print("备份：%s\n" % msg if msg else "备份未执行（开发库不存在或为空）")

    if args.json:
        print(json.dumps(r, ensure_ascii=False, indent=2))
    else:
        print(render(r))
    return r["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
