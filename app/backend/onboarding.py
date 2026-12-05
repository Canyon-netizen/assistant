"""app.backend.onboarding — 首次价值闭环（G-016）。

状态机：welcome → import → indexing → first_question → done
价值链：导入你的 PDF → 建索引 → 问第一个问题 → 得到带引用的回答。

- 状态落盘 `memory_store/onboarding.json`（重启不丢进度）
- 索引在后台线程跑，进度用模块级状态暴露（轮询端点）
- 绝不默认全量索引：只索引用户在 import 里确认的那个文件夹
- 无 PDF 的降级路径：跳过导入，直接聊天（提示"导入后回答会带引用"）
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.cli_agents import is_cli_agent_provider
from core.paths import data_root

logger = logging.getLogger(__name__)
APP_ROOT = Path(__file__).resolve().parents[2]
STATE_FILE = data_root() / "onboarding.json"
DEFAULT_DB = data_root() / "papers.db"
_INITIAL_DEFAULT_DB = DEFAULT_DB


def _active_db() -> Path:
    """统一论文库路径：测试覆盖 DEFAULT_DB 优先，其次 PAPERS_DB / current_db_path。"""
    if DEFAULT_DB != _INITIAL_DEFAULT_DB:
        return Path(DEFAULT_DB)
    env_db = (os.environ.get("PAPERS_DB") or "").strip()
    if env_db:
        return Path(env_db).expanduser()
    try:
        from core.pull_state import current_db_path
        return Path(current_db_path())
    except Exception:
        return Path(DEFAULT_DB)


# ────────────────────────── 状态存取 ──────────────────────────


_STATE_LOCK = threading.RLock()


def read_state():
    """缺失与损坏分开；损坏文件不能被一次跳过操作静默覆盖。"""
    try:
        text = STATE_FILE.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {"step": "welcome", "pdf_count": 0, "indexed": 0}
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("引导状态不是对象")
    data.setdefault("step", "welcome")
    return data


def get_state() -> Dict[str, Any]:
    try:
        return read_state()
    except (OSError, ValueError) as exc:
        return {"step": "unknown", "state_status": "unavailable", "reason": f"引导状态不可读：{type(exc).__name__}"}


def set_state(**kw: Any) -> Dict[str, Any]:
    from core.file_io import atomic_json_write
    with _STATE_LOCK:
        state = read_state()
        state.update(kw)
        state["updated_at"] = time.time()
        atomic_json_write(STATE_FILE, state)
        return state


# ────────────────────────── 扫描 / 索引 ──────────────────────────


def scan_folder(folder: str) -> Dict[str, Any]:
    """扫描文件夹里的 PDF（递归）。不做索引。"""
    from app.backend.security import validate_agent_workdir
    try:
        p = validate_agent_workdir(str(folder or ""))
    except Exception:
        return {"status": "error", "error": "文件夹路径无效"}
    if p is None:
        return {"status": "error", "error": "文件夹路径不能为空"}
    if not p.exists() or not p.is_dir():
        return {"status": "error", "error": f"文件夹不存在: {folder}"}
    pdfs = sorted(str(x) for x in p.rglob("*.pdf"))
    titles = [Path(x).stem for x in pdfs[:5]]
    return {"status": "ok", "folder": str(p), "count": len(pdfs), "titles": titles}


class IndexJob:
    """一次索引任务的进度（模块内单例，同一时间只跑一个）。"""

    #: 失败明细最多回传这么多条（界面只显示前几条；全量回传会让
    #: 一次几千个坏文件的扫描把轮询响应撑爆）
    MAX_FAILURES = 50

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.reset()

    def reset(self) -> None:
        with self.lock:
            self.status = "idle"       # idle / running / done / error / cancelled
            self.total = 0
            self.done = 0             # ⚠ 尝试数（含失败与跳过），不是成功数
            self.indexed = 0          # 真正可被检索的文件数
            self.errors = 0
            self.current = ""
            self.error: Optional[str] = None
            self.started_at: Optional[float] = None
            self.finished_at: Optional[float] = None
            self._cancel = False
            # 失败明细：原来只有 `errors: int`。用户看到「失败 3」既不知道
            # 是哪三个、也不知道为什么 —— 于是「N/N 完成 ✅」那张绿灯背后
            # 可能是「3 篇永远搜不到」。明细必须跟着计数一起出去。
            self.failures: List[Dict[str, str]] = []

    def record_failure(self, name: str, reason: str) -> None:
        with self.lock:
            self.errors += 1
            self.failures.append({"file": name, "reason": reason})

    def snapshot(self) -> Dict[str, Any]:
        with self.lock:
            return {
                "status": self.status,
                "total": self.total,
                "done": self.done,
                "indexed": self.indexed,
                "errors": self.errors,
                # 失败明细（截断）。字段始终存在，前端不用猜有没有这个键。
                "failures": [dict(f) for f in self.failures[:self.MAX_FAILURES]],
                "failures_truncated": len(self.failures) > self.MAX_FAILURES,
                "current": self.current,
                "error": self.error,
                "elapsed_s": int((self.finished_at or time.time()) - self.started_at)
                if self.started_at else 0,
            }

    def cancel(self) -> bool:
        with self.lock:
            if self.status != "running":
                return False
            self._cancel = True
            return True


JOB = IndexJob()


def _chunk_count(conn: Any, paper_id: str) -> int:
    """这篇在库里有多少正文块（0 = 提问永远检索不到它）。"""
    try:
        row = conn.execute("SELECT COUNT(*) FROM chunks WHERE paper_id=?",
                           (paper_id,)).fetchone()
        return int(row[0]) if row else 0
    except Exception:
        return 0


def _run_index(folder: str, db_path: str) -> None:
    """后台线程：逐文件索引，及时更新进度。

    ## 三个计数器的口径（别再把它们混成一个「完成」）
      · `done`    = 尝试数（成功 / 跳过 / 失败都算）—— 进度条走它
      · `indexed` = 真正可被检索的文件数
      · `errors`  = 失败数，`failures` 里逐条给文件名与原因

    原来只有 `done` 和 `errors`，界面把 `done/total` 印成「✅ 索引完成 N/N」，
    而 `done` 在失败时也会 +1 ⇒ **全部失败也能显示 100% 成功**。
    """
    from db import connect
    from indexer.pipeline import NoTextLayerError, _pair_id, index_pdf, needs_index

    pdfs = sorted(str(x) for x in Path(folder).rglob("*.pdf"))
    with JOB.lock:
        JOB.total = len(pdfs)
        # ⚠ 计数器是**本函数**的，不变量放在这里，不依赖调用方记得重置。
        #   原来只有 `start_index` 调了 `JOB.reset()`，于是任何直接调
        #   `_run_index` 的新入口（脚本 / 测试 / 以后别的路由）都会在上一轮
        #   的数字上**累加** —— 「这次索引了 2 篇」会被说成 4 篇。
        #   （不清 `_cancel`：那是「取消」信号，不是计数，且窗口在
        #   `status=running` 之后、清零之前，被误清就丢掉一次取消。）
        JOB.done = 0
        JOB.indexed = 0
        JOB.errors = 0
        JOB.failures = []
        JOB.error = None
        JOB.status = "running"

    conn = None
    try:
        conn = connect(db_path)
        for pdf in pdfs:
            name = Path(pdf).name
            with JOB.lock:
                if JOB._cancel:
                    JOB.status = "cancelled"
                    JOB.finished_at = time.time()
                    return
                JOB.current = name
            try:
                try:
                    pid_pair = _pair_id(pdf)
                    if not needs_index(conn, pid_pair, pdf):
                        # ⚠ 「文件没变所以跳过」**不等于**「这篇能被检索到」。
                        #   同一个扫描件第二次导入会走这里，而它永远 0 块 ——
                        #   照旧算成功，就等于把「搜不到」继续说成「已完成」。
                        if _chunk_count(conn, pid_pair) > 0:
                            with JOB.lock:
                                JOB.indexed += 1
                        else:
                            JOB.record_failure(
                                name, "文件自上次索引没变已跳过，但库里 0 块"
                                      "（没有正文）——提问检索不到它，"
                                      "多半是扫描件，需要先 OCR")
                    else:
                        index_pdf(conn, pdf, paper_id=pid_pair)
                        with JOB.lock:
                            JOB.indexed += 1
                except NoTextLayerError as e:
                    # 抽不到正文（扫描件 / 全图片 / 加密损坏）—— 必须说人话
                    print(f"[onboarding] 无文本层 {pdf}: {e}")
                    JOB.record_failure(name, str(e))
                except Exception as e:
                    # 单个文件失败不中断整批
                    print(f"[onboarding] 索引失败 {pdf}: {type(e).__name__}: {e}")
                    JOB.record_failure(name, "%s: %s" % (type(e).__name__, e))
            finally:
                with JOB.lock:
                    JOB.done += 1

        with JOB.lock:
            JOB.status = "done"
            JOB.finished_at = time.time()
            indexed, errors = JOB.indexed, JOB.errors
        set_state(step="first_question", indexed=indexed, import_folder=folder)
        if errors:
            print("[onboarding] 完成，但有 %d 个文件没进去（见 /onboarding/index-progress 的 failures）" % errors)
    except Exception as e:
        with JOB.lock:
            JOB.status = "error"
            JOB.error = f"{type(e).__name__}: {e}"
            JOB.finished_at = time.time()
    finally:
        try:
            if conn is not None:
                conn.close()
        except OSError:
            pass


def start_index(folder: str, db_path: str = "") -> Dict[str, Any]:
    with JOB.lock:
        if JOB.status == "running":
            return {"status": "error", "error": "已有索引任务在跑（可先取消）"}

    scan = scan_folder(folder)
    if scan.get("status") != "ok":
        return scan
    if scan["count"] == 0:
        return {"status": "error", "error": "这个文件夹里没有 PDF"}

    target_db = db_path or str(_active_db())
    with JOB.lock:
        if JOB.status == "running":
            return {"status": "error", "error": "已有索引任务在跑（可先取消）"}
        JOB.reset()
        JOB.status = "running"
        JOB.total = scan["count"]
        JOB.started_at = time.time()
        set_state(step="indexing", pdf_count=scan["count"], import_folder=scan["folder"])
        thread = threading.Thread(
            target=_run_index,
            args=(scan["folder"], target_db),
            daemon=True,
        )
        try:
            thread.start()
        except Exception as exc:
            logger.warning("启动后台索引线程失败: %s: %s", type(exc).__name__, exc)
            JOB.status = "error"
            JOB.error = "后台索引线程启动失败"
            JOB.finished_at = time.time()
            return {"status": "error", "error": "后台索引线程启动失败"}
    return {"status": "ok", "total": scan["count"]}


# ────────────────────────── 示例问题 ──────────────────────────


def suggest_questions(sample_titles: Optional[List[str]] = None) -> List[str]:
    """从库里的论文标题生成 3 个示例首问（rule 版，无需 LLM）。"""
    titles = [t for t in (sample_titles or []) if t]
    if not titles:
        titles = _titles_from_db()
    out: List[str] = []
    for t in titles[:2]:
        out.append(f"介绍一下《{t[:40]}》的核心方法")
    out.append("我库里有哪些论文？")
    return out[:3]


def _titles_from_db(limit: int = 5) -> List[str]:
    """取几篇**真的检索得到**的论文标题去做示例首问。

    ⚠ 2026-10-03 修。原来只 `SELECT title FROM papers ORDER BY rowid DESC`
    —— 而 `indexer/pipeline.py::index_pdf` 是**先 INSERT papers 行**（:183）
    **再**做切块，0 块时抛 `NoTextLayerError`（:218）。于是：

        扫描件 PDF 导入 → 抛错、JOB 记 failures
                       → 但 papers 行已经在了
                       → 完成页把它的标题当示例问题推给用户
                       → 用户照着问 → 一条 chunk 都检索不到 → 拿到无出处的回答

    「这个示例问题一定问不出东西」不是好的默认值。
    ⇒ 用 `EXISTS (SELECT 1 FROM chunks …)` 把不可检索的挡在外面。
      宁可少推几篇，也不要推一篇注定答不出来的。
    """
    try:
        from db import connect
        db_file = _active_db()
        if not db_file.exists():
            return []
        conn = connect(str(db_file))
        try:
            rows = conn.execute(
                "SELECT p.title FROM papers p "
                "WHERE EXISTS (SELECT 1 FROM chunks c WHERE c.paper_id = p.id) "
                "ORDER BY p.rowid DESC LIMIT ?", (limit,)).fetchall()
        finally:
            conn.close()
        return [r[0] for r in rows if r and r[0]]
    except Exception:
        return []


# ────────────────────────── 配置一致性校验 ──────────────────────────


def _collect_config_issues() -> List[Dict[str, str]]:
    """检查当前 LLM 配置里 base_url / provider / model 的常见不匹配。

    设计原则：只检查最常见的几种"用户配错"模式，避免噪音。
    - 云端模型名（如 MiniMax-M3 / gpt-4 / claude / gemini）配到 localhost:11434
    - provider=ollama 但模型名看起来像云端
    """
    issues: List[Dict[str, str]] = []
    try:
        from app.backend import config as cfg_mod
        llm = cfg_mod.config.llm
    except Exception as e:
        logger = __import__("logging").getLogger(__name__)
        logger.warning("读取配置失败：%s", type(e).__name__)
        issues.append({
            "severity": "low",
            "code": "config_unreadable",
            "msg": "读取当前 LLM 配置失败，请检查本机配置",
        })
        return issues

    provider = (getattr(llm, "provider", "") or "").strip().lower()
    if is_cli_agent_provider(provider):
        return issues
    base = (getattr(llm, "llm_base_url", "") or "").strip().lower()
    model = (
        getattr(llm, "llm_model", "") or getattr(llm, "ollama_model", "") or ""
    ).strip()
    model_l = model.lower()

    # 常见云端模型前缀（用于嗅探是否疑似云端模型）
    cloud_prefixes = (
        "gpt-", "claude", "gemini", "minimax", "deepseek", "ernie",
        "chatglm", "doubao", "kimi", "glm-", "abab", "hunyuan",
    )
    # 常见 Ollama 本地模型家族前缀
    local_prefixes = (
        "llama", "qwen", "mistral", "gpt-oss", "phi", "gemma",
        "deepseek-coder", "codellama", "yi", "llava", "command-r",
        "nomic", "mxbai", "snowflake",
    )

    is_11434 = ":11434" in base

    # 1) 云端模型配 Ollama 本地地址（用户最常踩的坑：MiniMax-M3 + localhost:11434）
    if model_l and any(model_l.startswith(p) for p in cloud_prefixes) and is_11434:
        issues.append({
            "severity": "high",
            "code": "cloud_model_on_localhost",
            "msg": (
                f"模型 `{model}` 看起来是云端模型，但 base_url 是 Ollama 本地地址"
                f"（{base or 'http://localhost:11434'}）。"
                "常见错误：把云端模型名（如 MiniMax-M3 / gpt-4）配到 localhost:11434，"
                "会导致 LLM 永远连不上但前端以为成功（走降级文本）。"
                "建议把 provider 改成 `openai` 并填正确的云端 base_url + API Key。"
            ),
        })

    # 2) provider=ollama 但模型名不像 ollama 本地模型
    if provider == "ollama" and is_11434 and model_l and not any(
            model_l.startswith(p) for p in local_prefixes):
        issues.append({
            "severity": "high",
            "code": "ollama_provider_suspicious_model",
            "msg": (
                f"provider 是 `ollama`，base_url 是 Ollama 本地地址，"
                f"但模型名 `{model}` 不像常见的本地模型（llama / qwen / mistral / phi 等）。"
                "如果是云端模型，请把 provider 改成 `openai` 并填正确的云端 base_url。"
            ),
        })

    # OpenAI/Anthropic 是请求协议，回环地址也可以提供兼容服务；不能仅凭地址判错。

    return issues


# ────────────────────────── FastAPI 路由 ──────────────────────────

# 注意：模型必须定义在模块级——本文件用了 `from __future__ import annotations`，
# 函数内定义的模型注解是字符串，FastAPI 解析不到会降级成查询参数（踩过）。
try:
    from pydantic import BaseModel

    class ImportBody(BaseModel):
        folder: str = ""
except ImportError:      # pydantic 缺失时退回普通类（FastAPI 自带依赖里通常有）
    class ImportBody:    # type: ignore
        def __init__(self, folder: str = "") -> None:
            self.folder = folder


def register_onboarding_routes(app) -> None:
    """注册首启引导端点（G-016）。"""
    from fastapi import Depends
    from app.backend.security import require_local_origin
    from app.backend.first_use import register_first_use_routes, setup_summary
    register_first_use_routes(app)

    @app.get("/onboarding/status")
    async def onboarding_status():
        state = get_state()
        return {"status": "ok", "state": state, "setup": setup_summary(state, _active_db()), "index_job": JOB.snapshot(),
                "paper_titles": _titles_from_db(3)}

    @app.get("/onboarding/validate-config")
    async def onboarding_validate_config():
        """检查 LLM 配置里 base_url / provider / model 是否自洽。

        只读，不修改任何配置。前端在 Step 2 → 3 保存后调用，发现 high 级别 issue 时
        弹警告让用户确认是否继续。

        Returns:
            {"ok": bool, "issues": [{"severity", "code", "msg"}]}
        """
        issues = _collect_config_issues()
        return {"ok": len(issues) == 0, "issues": issues}

    @app.post("/onboarding/import", dependencies=[Depends(require_local_origin)])
    async def onboarding_import(body: ImportBody):
        result = await asyncio.to_thread(scan_folder, body.folder)
        if result.get("status") == "ok":
            set_state(step="import", folder=result["folder"],
                      pdf_count=result["count"])
        return result

    @app.post("/onboarding/index", dependencies=[Depends(require_local_origin)])
    async def onboarding_index(body: ImportBody):
        return await asyncio.to_thread(start_index, body.folder)

    @app.get("/onboarding/index-progress")
    async def onboarding_progress():
        return JOB.snapshot()

    @app.post("/onboarding/index-cancel", dependencies=[Depends(require_local_origin)])
    async def onboarding_index_cancel():
        ok = JOB.cancel()
        return {"status": "ok" if ok else "error",
                "error": None if ok else "没有在跑的任务"}

    @app.get("/onboarding/suggest-questions")
    async def onboarding_suggest():
        return {"questions": suggest_questions()}

    @app.post("/onboarding/reset", dependencies=[Depends(require_local_origin)])
    async def onboarding_reset():
        """重新走一遍引导（调试/重装用）。"""
        JOB.reset()
        set_state(step="welcome", indexed=0)
        return {"status": "ok"}
