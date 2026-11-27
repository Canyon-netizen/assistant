"""paper_indexer skill — 把**本地已有的 PDF** 切块入库，供混合检索召回。

为什么需要它
------------
`indexer/pipeline.py` 里一直有真索引能力（`index_pdf` / `needs_index` /
`scan_and_index` / `stats`），但调用方只有 `app/backend/onboarding.py` 的首次启动
向导 —— **没有 skill 包着它**，所以工作流和 `/api/skills/run/*` 都够不着。

而 `workflows/templates/paper_ingest.yaml` 的 index 步骤原先是 `type: prompt`，
里面写「PDF 已由下载步骤放入 workspace/papers/，请运行索引命令」—— 模板里根本没有
下载步骤，LLM 也没有任何工具。实测 LLM 老老实实回复「我无法访问工作目录，也无法运行
索引命令」，引擎照样判 ok，这段话被当成交付物 `index.md` 落盘。**假绿。**

现在索引是**真的一步**：prompt 步骤已全部删掉，index 步骤直接调本 skill。

只索引本地文件
--------------
本 skill **不下载**。`arxiv_search` 返回的 `pdf_url` 是真实存在的，但下载涉及
arXiv 侧的可用性、限流、以及动辄几十 MB 的落盘带宽 —— 在没验证过之前，
模板里写「已下载」就是本轮要消灭的那种**做不到的承诺**。
所以这里只做「你已经把 PDF 放在本地了 → 我建索引」。

库路径走 core.paths.data_path("papers.db")
--------------------------------------
照抄 `core/app.py:AppContext._init_retriever` 的取法：开发态是
`<项目根>/memory_store/papers.db`，打包态是 `~/Library/Application Support/
ResearchAssistant/papers.db`。**不硬编码** `memory_store/papers.db` —— 那个
默认值在 .app 里指向只读资源根，索引会静默写进 bundle。

降级优先（每种失败都给中文原因，放在 error / errors 键里）
------------------------------------------------
    · 库打不开（损坏 / 不是 SQLite / 无权限 / 路径是目录）→ error
    · 库不存在        → index 时自动新建（首次入库本该如此），
                        stats 时报「库还不存在」
    · PDF 路径不存在    → 该文件一条可读错误
    · PDF 解析失败      → 加密 / 损坏 → 该文件一条可读错误
    · PDF 没有文本层    → 纯扫描件，chunks=0 → 中文说明
    · 库里有 0 个向量   → 默认**不跑** embedding（见下）

⚠ 形状上有一条硬约束（来自 `workflows/engine.py:_has_substantive_output`）：
**全盘失败时返回值里只能留 error / hint / errors 这类说明性键。**
带一个 `path` 字符串的 files 列表会被判成「有产出」→ partial，
那正是「什么都没干成还显示黄色警告」的假绿。所以全失败走
:func:`_failure`，逐文件明细塞进 `errors`（`errors` 在引擎的 _META_KEYS 里，
既产生错误信号、又不被当成产出）。

embedding 的取舍
--------------
`indexer/pipeline.index_pdf` 内部对每个 chunk 调一次 `_embed()`（ollama
`/api/embeddings`，timeout=120）。库里 0 个向量时，这条腿纯属白跑 ——
`indexer/search.py:has_embeddings()` 的注释记的就是这个结论。

本 skill 在 auto 模式下先问 `PaperRetriever.has_embeddings()`：库里 0 向量就不跑
embedding，只建全文索引（FTS 不需要向量，论文立刻可搜），并在返回值里点名
`embeddings.reason`，**不装作向量检索可用**。要显式建向量索引就传
`use_embeddings=True`。
"""
from __future__ import annotations

import contextlib
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

SKILL_NAME = "paper_indexer"
SKILL_VERSION = "1.0.0"

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

_ACTIONS = ("index", "stats")

# 换 embedding/暂不开 ollama 时补向量索引
_REBUILD_HINT = (
    "要补向量索引，显式传 use_embeddings=True（依赖 ollama 起着且已拉 %s），"
    "或对已有论文重建。" % "bge-m3")

# ────────────────────────── 返回形状 ──────────────────────────
#
# ⚠ 这些键名是**和 workflows/engine.py 约定好的**，别随手改：
#   error / errors → _ERROR_KEYS，产生错误信号（failed / partial）
#   hint / detail  → _META_KEYS，说明性，不算产出
#   files / stats  → 真产出（但全失败时不能出现，见 _failure）

def _failure(reason: str, hint: str = "",
             errors: Optional[List[str]] = None) -> Dict[str, Any]:
    """「完全没干成」的返回形状。

    只用 error / hint / errors 三个键 —— 全都在引擎的 _META_KEYS 里，
    所以 `_has_substantive_output` 判 False，步骤被判 **failed** 而不是
    partial。这里放 db_path / files 之类的「顺手返回」会让判定翻车。
    """
    out: Dict[str, Any] = {"error": reason}
    if hint:
        out["hint"] = hint
    if errors:
        out["errors"] = list(errors)
    return out


def _db_path(explicit: Optional[str] = None) -> Path:
    """库路径。显式入参 > core.paths.data_path("papers.db")。

    绝不硬编码 `memory_store/papers.db`：`core/paths.py` 明确区分只读资源与
    可写数据，打包态下前者指向 .app 内部（无写权限、升级即被覆盖）。
    取法与 `core/app.py:AppContext._init_retriever` 一致。
    """
    if explicit and str(explicit).strip():
        return Path(str(explicit).strip()).expanduser()
    from core.paths import data_path
    return data_path("papers.db")


# ────────────────────────── 入参归一化 ──────────────────────────

def _as_paths(value: Any) -> List[str]:
    """list / 单串 / 逗号或换行分隔的串 → 去重后的路径列表。

    工作流引擎整串命中 `${...}` 时保留原类型，但斜杠命令和 HTTP 调用方
    习惯直接传字符串，所以三种形状都得吃下（照 citation_network._as_seeds 的做法）。
    """
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        items = [str(v) for v in value]
    else:
        items = []
        for chunk in str(value).splitlines():
            items.extend(p.strip() for p in chunk.split(","))
    out: List[str] = []
    seen = set()
    for p in items:
        p = p.strip().strip('"').strip("'")
        if not p or p in seen:
            continue
        seen.add(p)
        out.append(p)
    return out


def _pair_id(pdf_path: str) -> str:
    """与 `scan_and_index` / onboarding 一致的路径 ID。

    查重（needs_index）和写入（index_pdf）**必须**用同一个键，否则同一个文件
    每次都被当成新论文重复入库。
    """
    from indexer.pipeline import _pair_id as _pid
    return _pid(pdf_path)


# ────────────────────────── 库状态 ──────────────────────────

def _connect(db: Path, create: bool):
    """打开论文库。create=True 时允许自动建库（首次入库本该如此）。

    ⚠ 2026-10-03 修：`create` 原来**收了但没用**，`db.connect()` 走默认的
    `ensure_schema=True` ⇒ 每次连库都 `executescript(整份 schema)`。
    而 `action="stats"` 走的是 `_connect(db, create=False)`，那是个**纯读**
    动作（数表 + 探库），照样往用户的库写。

    实测代价（真库 `memory_store/papers.db`）：md5 从
    `35dcceda8edc169ec6580e8f1a078ac7` 变成 `b64b24a7…`，变的恰好是
    **6 张 `papers_fts*` 表**（`db.connect` 会补建 schema 里任何缺表）。
    papers 837 / chunks 51958 / chunks_fts 51958 行数一条没少 ——
    是建表不是改数据，但「只是查个统计」改了用户的库，
    且 `tests/e1` 那条 md5 守卫会当场判红而查不出是谁写的。

    修法是把 `create` 真的传下去。**不要**顺手改成不传
    `ensure_schema`：写路径（`action="index"`）确实需要自动建表，
    而 `db.connect` 的默认值被 20+ 处测试夹具依赖。
    判据见 `skills/tests/test_paper_indexer.py::Test只读不许建表`。
    """
    if not create and not db.exists():
        raise FileNotFoundError("论文库不存在：%s" % db)
    from db import connect
    return connect(str(db), ensure_schema=create)


def _table_counts(conn) -> Dict[str, int]:
    out: Dict[str, int] = {}
    for table in ("papers", "chunks", "embeddings", "chunks_fts"):
        try:
            out[table] = int(conn.execute(
                "SELECT COUNT(*) FROM %s" % table).fetchone()[0])
        except Exception:  # noqa: BLE001 —— 表缺失就当 0，不让统计本身炸掉
            out[table] = 0
    return out


def _library_probe(db: Path) -> Dict[str, Any]:
    """库现状：`has_embeddings()` + `index_status()`（indexer/search.py 已有）。

    复用现成探针而不是自己写 SQL：它们已经把「库不存在 / schema 不对 /
    库是空的 / FTS 没建 / FTS 过期」五种情况分开了，而那五种情况的修法
    完全不同（重新导入 vs 正常空结果），合并成一个空列表只会让人猜。
    """
    from indexer.search import PaperRetriever
    r = PaperRetriever(db_path=str(db))
    return {"has_embeddings": bool(r.has_embeddings()),
            "index_status": r.index_status()}


# ────────────────────────── 单文件索引 ──────────────────────────

def _index_one(conn, path: Path, *, force: bool, embed: bool = True) -> Dict[str, Any]:
    """索引一个 PDF。返回该文件的明细（成功/失败都在这一条里说清）。"""
    from indexer.pipeline import NoTextLayerError, index_pdf, needs_index

    rec: Dict[str, Any] = {"path": str(path)}
    try:
        stat = path.stat()
    except OSError as e:
        rec["error"] = "读不到文件：%s: %s" % (type(e).__name__, e)
        return rec
    if not path.is_file():
        rec["error"] = "不是文件（是目录？）：%s" % path
        return rec
    if stat.st_size == 0:
        rec["error"] = "PDF 是空文件（0 字节）：%s" % path
        return rec
    rec["bytes"] = stat.st_size

    pid = _pair_id(str(path))
    rec["paper_id"] = pid
    try:
        if not force and not needs_index(conn, pid, str(path)):
            rec["chunks"] = 0
            rec["skipped"] = True
            rec["reason"] = "文件自上次索引以来没变，跳过（用 force=true 可强制重建）"
            return rec
    except Exception as e:  # noqa: BLE001 —— 查重失败不该挡住索引
        rec["needs_index_error"] = "%s: %s" % (type(e).__name__, e)

    try:
        pid, nchunks = index_pdf(conn, str(path), paper_id=pid, embed=embed)
    except ImportError as e:
        rec["error"] = "索引需要 PyMuPDF：%s" % e
        return rec
    except NoTextLayerError as e:
        # index_pdf 已经把 papers 行写进去了（只是没有 chunk），所以这一条
        # 既不是成功也不是彻底失败 —— 说清楚是「没有文本层」。
        # ⚠ 这个分支以前是靠调用返回 0 再补救的（`if not nchunks`）。
        #   index_pdf 改成直接抛（2026-10-03），那边一抛，那段补救代码就
        #   永远不会执行 —— 留着会让人以为「0 块还有第二条防线」。
        rec["paper_id"] = pid
        rec["chunks"] = 0
        rec["skipped"] = False
        rec["error"] = "%s。先用 pdf_parser 确认（它能报 is_scanned），必要时先 OCR 再索引。" % e
        return rec
    except Exception as e:  # noqa: BLE001 —— 加密 / 损坏 / 非 PDF 都在这里落
        rec["error"] = "PDF 解析或入库失败：%s: %s" % (type(e).__name__, e)
        return rec

    rec["paper_id"] = pid
    rec["chunks"] = int(nchunks)
    rec["skipped"] = False
    return rec


def _collect_files(pdf_paths: List[str], scan_dir: Optional[str],
                   max_files: int) -> Any:
    """显式路径 + 目录扫描 → (文件列表, 目录说明)。"""
    files: List[Path] = []
    seen = set()
    for raw in pdf_paths:
        p = Path(raw).expanduser()
        key = str(p)
        if key in seen:
            continue
        seen.add(key)
        files.append(p)
    note = ""
    if scan_dir and str(scan_dir).strip():
        d = Path(str(scan_dir).strip()).expanduser()
        if not d.is_dir():
            # 目录不存在不是错误：用户可能只想索引显式给的几个文件。
            note = "扫描目录不存在，已忽略：%s" % d
        else:
            for p in sorted(d.rglob("*.pdf")):
                key = str(p)
                if key in seen:
                    continue
                seen.add(key)
                files.append(p)
    truncated = 0
    if max_files and len(files) > max_files:
        truncated = len(files) - max_files
        files = files[:max_files]
    return files, note, truncated


# ────────────────────────── 主入口 ──────────────────────────

def run(
    pdf_paths: Union[str, List[str], None] = None,
    db_path: Optional[str] = None,
    scan_dir: Optional[str] = None,
    action: str = "index",
    force: bool = False,
    use_embeddings: Union[bool, str] = "auto",
    max_files: int = 50,
) -> Dict[str, Any]:
    """把本地 PDF 切块写进论文库，或查询库统计。

    Args:
        pdf_paths: 本地 PDF 路径（list / 单串 / 逗号分隔串均可）
        db_path: 论文库路径。默认 `core.paths.data_path("papers.db")`
        scan_dir: 额外扫描这个目录下的全部 *.pdf（不存在则忽略）
        action: index（默认，建索引）| stats（只报库统计）
        force: 忽略 needs_index，强制重建
        use_embeddings: auto（默认，库里 0 向量就不跑 embedding）| True 强制跑 | False 不跑
        max_files: 单次最多索引多少个文件（防止一次扫出几百个跑几小时）
    """
    action = (action or "index").strip().lower()
    if action not in _ACTIONS:
        return _failure(
            "paper_indexer 不认识的 action：%r" % action,
            "可选：index（建索引）/ stats（查库统计）")

    db = _db_path(db_path)

    # ── stats ──
    if action == "stats":
        try:
            conn = _connect(db, create=False)
        except FileNotFoundError as e:
            return _failure(
                "论文库还不存在，查不到统计：%s" % db,
                "先跑一次 paper_indexer(action=index) 建库，或用 app/backend/onboarding.py "
                "的首次启动向导导入 PDF。",
                errors=[str(e)])
        except Exception as e:  # noqa: BLE001
            return _failure(
                "打不开论文库（%s）：%s" % (type(e).__name__, e),
                "库路径：%s" % db)
        try:
            counts = _table_counts(conn)
            probe = _library_probe(db)
        finally:
            with contextlib.suppress(Exception):
                conn.close()
        return {
            "action": "stats",
            "db_path": str(db),
            "stats": counts,
            "has_embeddings": probe["has_embeddings"],
            "index_status": probe["index_status"],
            "summary": "papers=%(papers)d chunks=%(chunks)d embeddings=%(embeddings)d"
                       % counts,
        }

    # ── index ──
    paths = _as_paths(pdf_paths)
    files, note, truncated = _collect_files(paths, scan_dir, max_files)
    if not files:
        return _failure(
            "没有待索引的 PDF：pdf_paths 为空，scan_dir 也没扫到文件",
            "本 skill **只索引本地已有文件，不下载**。请先把你下载好的 PDF 路径传进 "
            "pdf_paths（或把文件放进 scan_dir 指定的目录），再跑一次。",
            errors=[note] if note else None)

    existed = db.exists()
    try:
        conn = _connect(db, create=True)
    except Exception as e:  # noqa: BLE001 —— 损坏 / 无权限 / 路径是目录
        return _failure(
            "打不开论文库（%s）：%s" % (type(e).__name__, e),
            "库路径：%s（%s）" % (db, "已存在但不可用" if existed else "将新建"))

    # embedding 决策（见模块 docstring）。必须**在**建索引前定，
    # 因为 index_pdf 内部是逐 chunk 调 _embed 的。
    note_embed = ""
    suppress = False
    if use_embeddings is True:
        embed_decision = "forced"
    elif use_embeddings is False:
        embed_decision = "off"
    else:
        embed_decision = "auto"
    if embed_decision != "forced":
        try:
            has_vec = _library_probe(db)["has_embeddings"]
        except Exception:  # noqa: BLE001 —— 探针自己炸了按「没有向量」处理
            has_vec = False
        if has_vec:
            embed_decision = "on"
        else:
            embed_decision = "off"
            note_embed = ("库里 embeddings 表 0 行，本次不跑 embedding（只建全文索引）。"
                          + _REBUILD_HINT)
    suppress = embed_decision == "off"

    records: List[Dict[str, Any]] = []
    try:
        # embed=False 走 index_pdf 自己的参数，**不替换 pipeline._embed**。
        # 替换是进程级的，而本项目后端是多线程 FastAPI：
        # 另一个线程正在正常索引时会拿到被替掉的 _embed，
        # 向量静默丢失。劫锁只能串行化被抑制的调用，护不住未被抑制的。
        records = [_index_one(conn, p, force=force, embed=not suppress)
                   for p in files]
        counts = _table_counts(conn)
    finally:
        with contextlib.suppress(Exception):
            conn.close()

    indexed = [r for r in records if r.get("chunks") and not r.get("error")]
    skipped = [r for r in records if r.get("skipped")]
    failed = [r for r in records if r.get("error")]
    errors = ["%s → %s" % (r["path"], r["error"]) for r in failed]
    if note:
        errors.append(note)
    if truncated:
        errors.append("超出 max_files，本次只处理前 %d 个，剩下 %d 个没索引"
                      % (max_files, truncated))

    # ⚠ 全失败 / 零产出 → 只回 error/hint/errors。
    # 带 path 的 records 会被 _has_substantive_output 当成「有产出」，
    # 把 failed 翻成 partial —— 那就是又一层假绿。
    if not indexed and not skipped:
        return _failure(
            "索引失败：%d 个 PDF 全部没建出索引" % len(records),
            "；".join(errors) or None,
            errors=errors)

    out: Dict[str, Any] = {
        "action": "index",
        "db_path": str(db),
        "db_created": not existed,
        "files": records,
        "summary": "新增索引 %d 个文件 / %d 个 chunk；跳过 %d 个（已是最新）；失败 %d 个"
                   % (len(indexed), sum(int(r["chunks"]) for r in indexed),
                      len(skipped), len(failed)),
        "stats": counts,
        "embeddings": {
            "attempted": not suppress,
            "mode": embed_decision,
            "reason": note_embed or ("按参数执行" if not suppress else ""),
        },
    }
    if failed:
        # 有产出 + 有错误信号 → 引擎判 partial（而不是把整批判死）
        out["error"] = "部分 PDF 未能索引（%d/%d 成功，%d 失败）" % (
            len(indexed) + len(skipped), len(records), len(failed))
        out["errors"] = errors
    elif errors:
        # 没有文件失败，但有目录/截断之类的说明：不算错误信号
        out["notes"] = errors
    return out


# ────────────────────────── CLI ──────────────────────────

def main():
    import argparse
    ap = argparse.ArgumentParser(description=f"{SKILL_NAME} (v{SKILL_VERSION})")
    ap.add_argument("--pdf", action="append", dest="pdfs",
                    help="本地 PDF 路径（可重复）")
    ap.add_argument("--scan-dir", dest="scan_dir", default=None,
                    help="扫描该目录下全部 *.pdf")
    ap.add_argument("--db", default=None, help="论文库路径（默认数据根下 papers.db）")
    ap.add_argument("--stats", action="store_true", help="只查库统计")
    ap.add_argument("--force", action="store_true", help="忽略 needs_index 强制重建")
    ap.add_argument("--embeddings", dest="use_embeddings", default="auto",
                    choices=["auto", "true", "false"], help="embedding 策略")
    ap.add_argument("--max-files", dest="max_files", type=int, default=50)
    args = ap.parse_args()

    ue = {"auto": "auto", "true": True, "false": False}[args.use_embeddings]
    result = run(
        pdf_paths=args.pdfs or None,
        db_path=args.db,
        scan_dir=args.scan_dir,
        action="stats" if args.stats else "index",
        force=args.force,
        use_embeddings=ue,
        max_files=args.max_files,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))


# ────────────────────────── 注册函数 ──────────────────────────

# router_registry.dispatch 用 `run_fn(**input_data)` 展开调用，所以不能把 run()
# 直接扔给 registry（多传一个 key 就 TypeError）。适配器挑认识的参数转发，
# 缺参 / 异常翻成可读 error dict。
_RUN_KEYS = ("pdf_paths", "db_path", "scan_dir", "action", "force",
             "use_embeddings", "max_files")

METADATA = {
    "description": (
        "把本地已有的 PDF 切块写进论文库（papers/chunks/FTS，可选向量），"
        "逐文件报告 chunk 数与跳过原因；也可查库统计。只索引本地文件，不下载。"),
    "version": SKILL_VERSION,
    "inputs": {
        "pdf_paths": {"type": "list[str] | str", "required": False, "default": None,
                      "description": "本地 PDF 路径；list、单串、逗号/换行分隔串都接受"},
        "db_path": {"type": "str", "required": False, "default": None,
                    "description": "论文库路径；默认 core.paths.data_path('papers.db')"
                                   "（开发态 memory_store/，打包态 Application Support/）"},
        "scan_dir": {"type": "str", "required": False, "default": None,
                     "description": "额外扫描该目录下全部 *.pdf（不存在则忽略，不算错误）"},
        "action": {"type": "str", "required": False, "default": "index",
                   "description": "index（建索引）| stats（只报库统计）"},
        "force": {"type": "bool", "required": False, "default": False,
                  "description": "忽略 needs_index，强制重建已有条目的 chunk"},
        "use_embeddings": {"type": "bool | str", "required": False, "default": "auto",
                           "description": "auto（默认：库里 embeddings 0 行就不跑 embedding，"
                                          "只建全文索引）| true 强制跑 | false 不跑"},
        "max_files": {"type": "int", "required": False, "default": 50,
                      "description": "单次最多索引多少个文件"},
    },
    "outputs": {
        "type": "dict",
        "description": (
            "index: {action, db_path, db_created, files:[{path, paper_id, chunks, "
            "skipped?, error?}], summary, stats, embeddings}；"
            "stats: {action, db_path, stats:{papers,chunks,embeddings,chunks_fts}, "
            "has_embeddings, index_status}。"
            "全盘失败时只返回 {error, hint?, errors?}（**没有** files / db_path，"
            "否则会被 workflows 引擎判成 partial 而不是 failed）。"),
    },
    "notes": (
        "需要 PyMuPDF。不联网、不下载。auto 模式下库里有 0 个向量就不跑 embedding"
        "（省掉每 chunk 一次、最长 120s 的空转），此时只有全文检索可用，"
        "返回值 embeddings.reason 会写明。"),
}


def _dispatch(**kwargs: Any) -> Dict[str, Any]:
    """路由适配器：转发给 run()，缺参与异常都降级成 error dict。"""
    try:
        args: Dict[str, Any] = {k: kwargs[k] for k in _RUN_KEYS if k in kwargs}
        return run(**args)
    except Exception as e:  # noqa: BLE001 —— 依赖/数据异常一律降级，不让 dispatch 冒泡
        return _failure("paper_indexer 执行失败：%s: %s" % (type(e).__name__, e))


def register(router):
    """注册到路由表。"""
    router.register(SKILL_NAME, _dispatch, METADATA)


if __name__ == "__main__":
    main()
