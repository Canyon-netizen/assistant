# -*- coding: utf-8 -*-
"""**可靠备份**：一致快照 + **与源库比对**的自检。

## 为什么要有这个模块（2026-10-20 实测，`.runtime/probe_backup_wal.py`）

本仓原来有两套备份，**都靠「拷主文件」**，而源库是 **WAL 模式**：

| | 做法 | 后果 |
|---|---|---|
| `scripts/papers/doctor_papers.py::backup()` | `shutil.copy2(主文件)` → compact → `integrity_check` | **静悄悄丢数据** |
| `scripts/papers/align_fts_rowids.py` | `shutil.copy2(主文件)` + 拷 `-wal` + 拷 `-shm`（三个文件、非原子） | 同上，且**从不自检** |

⚖⚖ **实测（最小复现）**：源库 5 行，其中 **2 行只在 `-wal` 里**（未 checkpoint）
⇒ 只拷主文件得到的备份 **只有 3 行**
⇒ 而备份的 `PRAGMA integrity_check` 说 **"ok"**。

⇒ ⚖⚖ **「结构完好」≠「内容完整」**：
`integrity_check` 只说「这个文件是个结构良好的 SQLite 库」，
**它不会说「这个库跟你要备份的那个一样」**。
⇒ 「拷完了 + integrity ok」**证明不了备份可用** ——
它甚至可能在**少数据**的情况下说 ok。

⚖⚖ **两条自检缺一不可**：

1. **快照要含 `-wal` 里的提交** ⇒ 用 SQLite 的**在线备份 API**
   （`Connection.backup()`）⇒ 它逐页复制一个**一致**的快照，
   **包含尚未 checkpoint 的提交**，且**不写源库**。
   ⚖ 对照：裸拷主文件**不含**它们。
2. **要与源库比对** ⇒ 拿**源库**的行数当尺子，
   备份的行数**不得少于**它（少了就是丢了）。
   ⚖⚠ 只拿备份自己比自己是**自证** ⇒ 「少数据」这种情况**结构上抓不到**。

⚖ **为什么落成「单个自包含文件」**：WAL 模式下裸拷出来的备份**不自包含**
⇒ 一旦有人打开它，SQLite 会就地重建 `-wal` / `-shm` 边车
⇒ 那些 0 字节的边车会让 `glob("papers.db.*")`、二次复制、
甚至人工判断全部先撞上它们，把好备份误判成损坏
（`tests/scripts/test_doctor_papers.py` 当初抓到的就是这个）。

⚖ **为什么要先写 `.partial` 再改名**：
目标路径上**要么是完整备份、要么什么都没有** ⇒
中途失败不会留下一个「看着像备份、其实只拷了一半」的文件。
"""
from __future__ import annotations

import os
import shutil
import sqlite3
import sys
import time
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence

#: 自检要比对的表（**行数**）。⚠ 只比「数」，不比内容 —— 内容比对太慢。
DEFAULT_TABLES = ("papers", "chunks", "embeddings")

#: 自检档位 → SQLite 的 PRAGMA 名（⚠ **两者不同名**，拼错会得到一个
#: **不存在的 PRAGMA** ⇒ `fetchone()` 返回 None ⇒ `None[0]` 崩）。
#: `none` = 只做行数比对（跳过结构扫描）。
_PRAGMA = {"integrity": "integrity_check", "quick": "quick_check"}


def _行数(conn: sqlite3.Connection, tables: Sequence[str]) -> Dict[str, Optional[int]]:
    """每张表的行数；表不存在 ⇒ `None`（**不是 0**）。"""
    out: Dict[str, Optional[int]] = {}
    try:
        have = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
    except sqlite3.DatabaseError:
        have = set()
    for t in tables:
        if t not in have:
            out[t] = None
            continue
        try:
            out[t] = int(conn.execute(
                "SELECT COUNT(*) FROM %s" % t).fetchone()[0] or 0)
        except sqlite3.DatabaseError:
            out[t] = None
    return out


def _compact(path: Path) -> None:
    """把备份落成**单个自包含文件**（WAL → delete，顺带清掉边车）。"""
    conn = sqlite3.connect(str(path))
    try:
        conn.execute("PRAGMA journal_mode=DELETE")
        conn.commit()
    finally:
        conn.close()
    for suffix in ("-wal", "-shm"):
        side = path.with_name(path.name + suffix)
        try:
            if side.exists():
                side.unlink()
        except OSError:
            pass


def _接源库(src_path: Path) -> sqlite3.Connection:
    """接源库。

    ⚖ 优先**只读**：备份**不该写源库**。
    ⚠ 但 `mode=ro` URI 要求**所在目录**也可读 ⇒ 受限环境下会报
    「unable to open database file」而文件其实是好的
    （`doctor_papers.backup()` 当年就栽在这）⇒ 失败就退回普通连接。
    """
    try:
        conn = sqlite3.connect("file:%s?mode=ro" % src_path, uri=True)
        conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
        return conn
    except sqlite3.Error:
        try:
            conn.close()          # noqa: F821 —— 只有真的建出来过才有
        except (sqlite3.Error, OSError):
            pass
        return sqlite3.connect(str(src_path))


def _比对(源: Dict[str, Optional[int]], 备: Dict[str, Optional[int]]) -> str:
    """备份比源库**少** ⇒ 返回一条人话理由；没少 ⇒ 返回 `""`。

    ⚖⚖ **这一步是「自证」的反面**：
    只拿备份自己比自己（行数 + `integrity_check`）**永远抓不到少数据**
    ⇒ 必须拿**源库**当尺子。

    ⚖ `None` = 那张表不存在 ⇒ **不比**（不是「比成 0」）。
    """
    少: List = []
    for t, s in 源.items():
        b = 备.get(t)
        if s is None or b is None:
            continue
        if b < s:
            少.append((t, s, b))
    if not 少:
        return ""
    return ("备份比源库还少：%s（源 %s → 备份 %s）"
            "⇒ **这个备份不可信**，别用它回退"
            % ("、".join(t for t, _, _ in 少),
               {t: s for t, s, _ in 少},
               {t: b for t, _, b in 少}))


def make_verified_backup(src_path, dst_path,
                         tables: Iterable[str] = DEFAULT_TABLES,
                         check: str = "integrity") -> Dict:
    """做一个**一致快照**并**与源库比对**自检，返回一张收据。

    ## `check`：自检级别（默认 `integrity`）

    | 级别 | 查什么 | 代价 |
    |---|---|---|
    | `integrity` | **全库**逐页验（含索引） | 6.5 GB 上 ≈ **60 s**（本地 SSD） |
    | `quick` | 只验页结构与 b-tree 内容（**不验索引**） | 比上者便宜，⚠ 但不验索引 |
    | `none` | 跳过结构扫描，**只与源库比行数** | 几乎为零 |

    ⚖⚖ **为什么要有这一档**（2026-10-20 实测）：
    `integrity_check` 要**再读一遍整库** ⇒ 库越大越贵。
    ⚖ 本机本地 SSD：拷贝 + 自检整库 = **97 s**（`doctor_papers` 既有实测）⇒ 可接受。
    ⚖⚖ **网络盘上没有可信的单一数字** —— 见下面那段「别急着给 NFS 定性」。
    ⇒ ⇒ **默认仍是 `integrity`**（备份是安全网，宁可慢）；
    但**把论文库放在网络盘上的人**可以选 `quick`。

    ### ⚠⚠⚠ 别急着给「NFS」定性（2026-10-20 实测踩到，本条是本轮最贵的教训）

    ⚖ 当时在服务器（zju-53，`/home` 在 NFS4 上）量到 `integrity_check` 读速
    **0.51~0.55 MB/s** ⇒ 6.5 GB 约 **3.3 小时** ⇒ 我据此写了
    「NFS 上自检要 ~35 分钟」。

    ⛔ **这个归因是错的**：**同一台机器**在**低负载**时跑完**整趟真库迁移**
    （拷贝 + 重建 + VACUUM）只用了 **615.6 s** ⇒ 与「3.3 小时」差 **20 倍**。

    ⇒⚖⚖ **差 20 倍的是当时的负载（`load average` 14.6 ~ 17.5，同机别人在压），
    不是文件系统、也不是代码。**
    ⚗⇒ **单次测量不能给一台机器定性** —— 这是本仓第 N 次同款坑
    （页大小 A/B 那次也是：采到了运气）。

    ⇒⚖ **能写进账本的只有这句话**：
    **自检代价随机器当时的负载起伏很大**（同一台机、同一文件，差 20 倍）。
    ⚗ **不能**写成「NFS 上要 X 分钟」⇒ 要给网络盘用户一个数字，
    **得在他自己的机器上量一次**。

    ⇒ 这也正是**分档**的理由：分档是**按需的出口**，不是因为 NFS 慢。

    ⚖ 用了哪一档**必须记在收据里** ⇒ 不许默默换档。

    ## 返回的收据

    | 字段 | 含义 |
    |---|---|
    | `ok` | 备份**可用**吗（快照成功 ∧ 结构完好 ∧ 行数不少于源库） |
    | `reason` | 不可用时的人话原因（**不抛异常**：调用方自己决定怎么措辞） |
    | `check` | 用了哪一档自检 |
    | `integrity` | 自检结果 |
    | `source_counts` / `backup_counts` | 两侧的行数（`None` = 那张表不存在） |
    | `delta` | `backup - source`（**负数 = 丢了数据**） |
    | `bytes` / `elapsed` | 备份体积与耗时 |

    ⚖⚠ **调用方必须检查 `ok`**：为 False 时**不许**继续做危险操作
    （例如迁移）—— 「备份不可用」时继续改库 = 没有安全网。
    """
    src_path = Path(src_path)
    dst_path = Path(dst_path)
    tbls = list(tables)
    if check not in ("integrity", "quick", "none"):
        raise ValueError(
            "check 只能是 'integrity' / 'quick' / 'none'，收到 %r" % (check,))
    rec: Dict = {
        "ok": False, "reason": None, "path": str(dst_path),
        "integrity": None, "check": check,
        "source_counts": {}, "backup_counts": {},
        "delta": {}, "bytes": 0, "elapsed": 0.0,
        "method": "sqlite-backup-api",
    }
    t0 = time.perf_counter()
    if not src_path.is_file():
        rec["reason"] = "源库不存在：%s" % src_path
        return rec

    tmp = dst_path.with_name(dst_path.name + ".partial")
    src = None
    try:
        src = _接源库(src_path)
        rec["source_counts"] = _行数(src, tbls)

        # ── ① 一致快照（含 -wal 里未 checkpoint 的提交）──
        for suffix in ("-wal", "-shm"):
            side = tmp.with_name(tmp.name + suffix)
            if side.exists():
                try:
                    side.unlink()
                except OSError:
                    pass
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
        dst = sqlite3.connect(str(tmp))
        try:
            # ⚖⚖ **在线备份 API**：逐页复制一个**一致**的快照。
            # ⚠ 裸拷主文件**不含**尚未 checkpoint 的提交（实测会丢数据）。
            src.backup(dst)
            dst.commit()
        finally:
            dst.close()

        # ── ② 落成单个自包含文件 ──
        _compact(tmp)

        # ── ③ 自检：结构 + **与源库比行数** ──
        chk = sqlite3.connect(str(tmp))
        try:
            if check == "none":
                # ⚖⚖ **`none` 只跳过「结构扫描」，行数比对照做**
                # ⚖ 因为真正的内容证据是**行数**（与源库比），
                # 而结构扫描只是「这个文件是不是个合法的 SQLite 库」。
                rec["integrity"] = None
            else:
                # ⚖⚖ **档位名 ≠ PRAGMA 名**：`integrity` → `integrity_check`、
                # `quick` → `quick_check`（拼错会得到一个**不存在的 PRAGMA**
                # ⇒ `fetchone()` 返回 None ⇒ `None[0]` 崩）。
                rec["integrity"] = chk.execute(
                    "PRAGMA %s" % _PRAGMA[check]).fetchone()[0]
            rec["backup_counts"] = _行数(chk, tbls)
        finally:
            chk.close()

        for t, s in rec["source_counts"].items():
            b = rec["backup_counts"].get(t)
            rec["delta"][t] = None if (s is None or b is None) else b - s

        少了 = [t for t, d in rec["delta"].items()
                if d is not None and d < 0]
        理由 = _比对(rec["source_counts"], rec["backup_counts"])
        if 理由:
            # ⚖ 源库可能**正在被写**（并发删行 ⇒ 行数会降）⇒ 再读一次源库
            src2 = _接源库(src_path)
            try:
                now = _行数(src2, tbls)
            finally:
                src2.close()
            还是少 = _比对(now, rec["backup_counts"])
            if 还是少:
                rec["reason"] = 还是少
                return rec

        if rec["integrity"] is not None and rec["integrity"] != "ok":
            rec["reason"] = "备份结构坏了（%s=%s）⇒ 别信这个备份" % (
                check, rec["integrity"])
            return rec

        # ── ④ 改名 ⇒ 目标路径上要么是完整备份、要么什么都没有 ──
        os.replace(str(tmp), str(dst_path))
        rec["bytes"] = dst_path.stat().st_size
        rec["ok"] = True
        return rec
    except sqlite3.Error as e:
        rec["reason"] = "备份失败：%s（%s）" % (type(e).__name__, e)
        return rec
    except OSError as e:
        rec["reason"] = "备份失败：%s（%s）" % (type(e).__name__, e)
        return rec
    finally:
        if src is not None:
            try:
                src.close()
            except sqlite3.Error:
                pass
        rec["elapsed"] = time.perf_counter() - t0
        # ⚠ 失败时把半成品清掉 ⇒ 不留「看着像备份」的东西
        if not rec.get("ok"):
            for p in (tmp, tmp.with_name(tmp.name + "-wal"),
                      tmp.with_name(tmp.name + "-shm")):
                try:
                    if p.exists():
                        p.unlink()
                except OSError:
                    pass


def safe_backup(src_path, dst_path, *,
                check: str = "integrity",
                refuse_if_exists: bool = False,
                stream=None) -> Optional[Dict]:
    """做一份**真的能回滚**的备份；**不可用 ⇒ 返回 `None`**（调用方必须中止）。

    ⚖⚖⚠ **为什么要有这个入口（2026-10-23 实测 · 债 D62）**：
    本仓有 **11 个脚本**会改论文库，**每一个都必须先留一份能退回去的备份**。
    ⚖ 而「拷主文件」在 WAL 库上**会丢未 checkpoint 的提交** ⇒ 那份「备份」
    **可能是空壳** ⇒ ⇒ 出了事**退不回去**，而**当场没有任何报错**。
    ⚖⚠ 更阴的一点：`md5(备份) != md5(源)` 那类守卫**照样通过**
    （比的都是主库）⇒ ⇒ **虚假的安全感比没有守卫更坏**。

    ⚖ **三条不许**（策略只此一份 ⇒ 9 个脚本不许各写一套）：

    ① ⛔ **不许**裸拷主文件 ⇒ 一律走 SQLite 的备份 API（一致快照，含 WAL 内容）
    ② ⛔ 备份**不可用**（`ok=False`）⇒ **不许**继续改库（没有安全网）
    ③ ⛔ 目标**已存在** ⇒ **不许**覆盖（那是上一轮的回退点）

    ## 返回

    | 返回 | 含义 | 调用方该做什么 |
    |---|---|---|
    | `Dict`（收据） | 备份**可用** | 照常继续 |
    | `None` | **不可用**（已存在 / 备份失败 / 不可信） | ⛔ **中止**，别改库 |

    ⚖ `refuse_if_exists=True` ⇒ 目标已存在就**直接拒绝**（不覆盖）。
    ⚖ `check` 档位：默认 `integrity`（备份是安全网，宁可慢）；网络盘可选 `quick`。
    """
    src_path = Path(src_path)
    dst_path = Path(dst_path)
    out = stream if stream is not None else sys.stderr

    if refuse_if_exists and dst_path.exists():
        print("✗ 拒绝执行：备份路径已存在，不覆盖 —— %s（那是上一轮的回退点）"
              % dst_path, file=out)
        return None

    rec = make_verified_backup(src_path, dst_path, check=check)
    if not rec.get("ok"):
        print("✗ 备份不可用 ⇒ **中止**（没有安全网就不许改库）：%s"
              % (rec.get("reason") or "未知原因"), file=out)
        return None

    print("✅ 备份可用：%s（%.1f MiB · %.1f s · 自检档 %s）"
          % (dst_path, rec.get("bytes", 0) / float(1 << 20),
             rec.get("elapsed", 0.0), rec.get("check")), file=out)
    return rec


def restore_backup(backup_path, db_path, *,
                   tables: Iterable[str] = DEFAULT_TABLES) -> Dict:
    """用备份**退回去**（⚠⚠ 这是**唯一**该用的退法）。

    ⚠⚠⚠ **为什么不能只 `cp 备份 库`**（2026-10-23 实测）：
      WAL 模式下，旧库的 `-wal` 里还留着**旧事务** ⇒
      ⇒ 只换主库文件、**不动边车** ⇒ SQLite 会在新主库上**重放旧 WAL**
      ⇒ ⇒ **退回去之后数据是坏的** ⇒ ⇒ 「备份能回滚」这句话**不成立**。
      ⚖ 本仓有两个脚本**教的就是这条错命令**（`cp 备份 库`）⇒ ⇒ 已改走本函数。

    ⚖ **顺序**（每一步都在保护「目标路径上要么是旧库、要么是新库」）：

      ① 备份先落成临时文件（`db.restore-tmp`）⇒ 源备份不动
      ② **清掉**旧库的 `-wal` / `-shm`（否则旧 WAL 会被重放到新主库上）
      ③ `os.replace` 原子替换主库
      ④ **复核**：打开新库比行数（与备份比）

    ⚖ ④ 这一步是**自证**：退回去之后必须**验一遍** ⇒
      「退回去了」这句话本身也要有证据。
    """
    backup_path = Path(backup_path)
    db_path = Path(db_path)
    rec: Dict = {"ok": False, "reason": None, "path": str(db_path),
                 "counts": {}, "backup_counts": {}}
    if not backup_path.is_file():
        rec["reason"] = "备份不存在：%s" % backup_path
        return rec

    # ⚖ ① 备份先落成临时文件
    tmp = db_path.with_name(db_path.name + ".restore-tmp")
    try:
        shutil.copy2(str(backup_path), str(tmp))
    except OSError as e:
        rec["reason"] = "拷备份失败：%s" % type(e).__name__
        return rec

    try:
        # ⚖ ② 清掉边车（⚠ 这一步**不能省** ⇒ 旧 WAL 会被重放到新主库上）
        for suffix in ("-wal", "-shm"):
            side = db_path.with_name(db_path.name + suffix)
            if side.exists():
                try:
                    side.unlink()
                except OSError:
                    pass
        # ⚖ ③ 原子替换
        os.replace(str(tmp), str(db_path))
    except OSError as e:
        rec["reason"] = "替换失败：%s" % type(e).__name__
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        return rec

    # ⚖ ④ 复核：退回去的库必须**与备份一致**
    try:
        chk = sqlite3.connect("file:%s?mode=ro" % db_path, uri=True)
    except sqlite3.Error as e:
        rec["reason"] = "退回去的库打不开：%s" % e
        return rec
    try:
        rec["counts"] = _行数(chk, list(tables))
        chk2 = sqlite3.connect("file:%s?mode=ro" % backup_path, uri=True)
        try:
            rec["backup_counts"] = _行数(chk2, list(tables))
        finally:
            chk2.close()
    except sqlite3.Error as e:
        rec["reason"] = "复核失败：%s" % e
        return rec
    finally:
        chk.close()

    理由 = _比对(rec["backup_counts"], rec["counts"])
    if 理由:
        rec["reason"] = "退回去之后与备份对不上：%s" % 理由
        return rec
    rec["ok"] = True
    return rec


def verify_backup_snapshot(db_path, bk_path,
                           probe_sql: str = "SELECT COUNT(*) FROM chunks"
                           ) -> tuple:
    """判备份**逻辑**上够不够格当回滚点。返回 `(ok, 说明)`。

    ⚖⚖ **为什么不能比字节 md5**：`backup()` 产出的文件与源**逻辑相同、
    字节不同**（页序、freelist、页头计数都可能不同）
    ⇒ 拿 md5 比必然不等 ⇒ 那道守卫要么恒红要么被绕过。
    ⚖⚠ **这正是本仓栽过的那一跤**：`dedupe_versions` 与 `rebuild_sections`
    曾用 `md5(备份) != md5(源)` 当守卫 ⇒ 而它比的是**主库文件**
    ⇒ ⇒ WAL 库上「备份少了 WAL 里的提交」它**照样通过**
    ⇒ ⇒ **虚假的安全感比没有守卫更坏**。

    ## 判据三条，任一不过就是「备份不能用」

    1. `PRAGMA integrity_check` = ok（文件本身没坏）
    2. 备份能读到那张表（**这一条直接抓 copy2 的空壳**）
    3. 行数与源一致（内容没少）

    ⚖⚠ **2026-10-23：这三条原先住在 `scripts/papers/backfill_embeddings.py` 里**
    ⇒ ⇒ 与 `db/backup.py` 是**同一个策略的两份实现** ⇒ ⇒ 将来必然漂
    ⇒ ⇒ **收成这一份**，脚本那边改成转发。
    """
    def probe(p: Path):
        c = sqlite3.connect("file:%s?mode=ro" % p, uri=True)
        try:
            ic = c.execute("PRAGMA integrity_check").fetchone()[0]
            n = c.execute(probe_sql).fetchone()[0]
            return ic, n
        except sqlite3.Error as e:
            return "error:%s" % type(e).__name__, -1
        finally:
            c.close()

    sic, sn = probe(Path(db_path))
    bic, bn = probe(Path(bk_path))
    if bic != "ok":
        return False, "备份 integrity_check=%s" % bic
    if bn < 0:
        return False, "备份读不出 %s（空壳？）" % probe_sql.split()[-1]
    if sn >= 0 and bn != sn:
        return False, "备份行数 %d ≠ 源 %d" % (bn, sn)
    return True, "integrity=ok · %s %d 行（与源一致）" % (
        probe_sql.split()[-1], bn)


def snapshot_backup(db_path, bk_path) -> None:
    """做一份**一致快照**（含 WAL 内容）；失败 ⇒ 抛异常。

    ⚖⚠ **这是 `db/backup.py` 的一份** —— 2026-10-23 之前
    `scripts/papers/backfill_embeddings.py` 有**自己的一份** ⇒ ⇒ 两份实现必然漂
    ⇒ ⇒ 收成这一份，脚本那边改成转发。
    """
    rec = make_verified_backup(Path(db_path), Path(bk_path), check="none")
    if not rec.get("ok"):
        raise RuntimeError("备份不可用：%s" % (rec.get("reason") or "未知原因"))


__all__ = ["DEFAULT_TABLES", "make_verified_backup", "safe_backup",
           "restore_backup", "verify_backup_snapshot", "snapshot_backup",
           "main"]


# ── CLI（脚本打印给用户的回滚命令必须**真能跑**）──────────────────────


def main(argv: Optional[Sequence[str]] = None) -> int:
    """`python3 -m db.backup --backup 源 目标` / `--restore 备份 库`

    ⚖⚠ **为什么要有这个 CLI**：
      脚本过去打印的回滚命令是 `cp 备份 库` ⇒ ⇒ **那条命令是错的**
      （旧 `-wal` 会被重放到新主库上 ⇒ 退回去之后数据还是坏的）
      ⇒ ⇒ 打印的命令必须指向**唯一**那条正确的路 ⇒ ⇒ 就是这里。
    """
    import argparse
    ap = argparse.ArgumentParser(
        prog="python3 -m db.backup",
        description="论文库的可回滚备份 / 回退")
    ap.add_argument("--backup", nargs=2, metavar=("SRC", "DST"),
                    help="做一份可回滚的备份")
    ap.add_argument("--restore", nargs=2, metavar=("BACKUP", "DB"),
                    help="用备份退回去（会清掉旧的 -wal/-shm）")
    ap.add_argument("--check", default="integrity",
                    choices=("integrity", "quick", "none"),
                    help="自检档位（默认 integrity）")
    args = ap.parse_args(argv)

    if bool(args.backup) == bool(args.restore):
        print("请给 --backup SRC DST 或 --restore BACKUP DB（只能给一个）")
        return 2

    if args.backup:
        rec = safe_backup(args.backup[0], args.backup[1], check=args.check)
        return 0 if rec else 1

    rec = restore_backup(args.restore[0], args.restore[1])
    if rec.get("ok"):
        print("✅ 已退回去：%s" % rec.get("path"))
        return 0
    print("✗ 退回去失败：%s" % rec.get("reason"))
    return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
