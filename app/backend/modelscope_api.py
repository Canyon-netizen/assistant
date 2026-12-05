"""app.backend.modelscope_api — ModelScope 小模型市场（搜索 + 下载 + 转 ollama）

为什么有这个模块
----------------
`app/installer/modelscope.py` 里已经有一整条 ModelScope 管线（搜索 / 下载 /
转 GGUF / 导入 ollama），但它**从来没有被后端接线路由、也没有前端入口** ——
548 行的能力代码在整个 app 里是死代码。用户想装模型只有 ollama pull 一条路，
而 ollama 自己又没装，于是「配模型」这件事彻底走不通。

这个模块把那套已有能力接出来：

    GET  /api/modelscope/status              能不能用（SDK / HTTP / 都不能）
    GET  /api/modelscope/models              搜模型（带体积过滤，默认只给小模型）
    POST /api/modelscope/install             开始下载 + 转换（后台任务）
    GET  /api/modelscope/tasks               任务列表
    GET  /api/modelscope/tasks/{id}          单个任务（含日志）
    POST /api/modelscope/tasks/{id}/cancel   取消

设计取舍
--------
1. **默认只给小模型**（`max_gb` 默认 8）。M4 Pro 48GB 能舒服跑 8B~14B，
   但用户手滑点一个 400B 的模型会直接吃掉几百 GB 磁盘 —— 搜索结果里带上体积、
   默认过滤掉大的，比事后失败友好。`max_gb=0` 表示不过滤。
2. **任务在进程内的后台线程跑**，不像 ollama pull 那样起子进程：
   modelscope 的下载/转换是 Python 调用，进程内跑能直接拿到进度回调。
3. **任何一步失败都写进任务的 error 字段**并正常返回，不抛穿到路由 ——
   安装失败是用户预期内的结果，不是服务崩溃。
4. 转换 ollama 依赖 ollama 本身在跑；没装 ollama 时仍然允许把模型下下来，
   只是最后一步跳过并如实说明（降级优先）。

"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from app.installer.ollama import validate_model_name
from core.paths import data_root

logger = logging.getLogger(__name__)

# 单个任务保留的日志行数上限（和 installer.PullTask 保持一致）
MAX_LOG = 2000

# 下载目录：放在数据根下，和用户数据同生命周期
MODELS_DIRNAME = "models"

_MODELSCOPE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}/[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SAFE_SLUG_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def validate_modelscope_id(model_id: str) -> str:
    """跨平台严格校验 ModelScope 模型标识（org/name），阻断反斜杠、盘符与路径穿越。"""
    cleaned = model_id.strip() if isinstance(model_id, str) else ""
    if (not cleaned or "\\" in cleaned or ":" in cleaned or ".." in cleaned
            or not _MODELSCOPE_ID_RE.fullmatch(cleaned)):
        raise ValueError("model_id 格式不合法")
    return cleaned


def _safe_model_target_dir(model_id: str) -> Path:
    """将已校验的 model_id 映射为受控数据根目录下的单一安全目录。"""
    safe_id = validate_modelscope_id(model_id)
    slug = safe_id.replace("/", "__")
    if not _SAFE_SLUG_RE.fullmatch(slug) or ".." in slug:
        raise ValueError("model_id 格式不合法")
    models_root = (data_root() / MODELS_DIRNAME).resolve()
    target = Path(os.path.normpath(os.path.join(str(models_root), slug))).resolve()
    if not str(target).startswith(str(models_root) + os.sep):
        raise ValueError("model_id 目标目录越界")
    return target


# ────────────────────────── 依赖探测 ──────────────────────────


def _modelscope_available() -> Dict[str, Any]:
    """探测 ModelScope 访问方式。失败不抛，返回结构化结果。"""
    try:
        from app.installer import modelscope as ms
    except Exception as e:
        return {
            "available": False,
            "mode": None,
            "hint": f"modelscope 模块导入失败：{type(e).__name__}: {e}",
        }
    try:
        mode = ms._check_dependency()
    except Exception as e:
        return {"available": False, "mode": None, "hint": f"探测失败：{e}"}

    if mode == "sdk":
        return {"available": True, "mode": "sdk", "hint": "已安装 modelscope SDK"}
    if mode == "http":
        return {
            "available": True,
            "mode": "http",
            "hint": "走 ModelScope 公开 API（未装 SDK，功能可用但略慢）",
        }
    return {
        "available": False,
        "mode": None,
        "hint": "连不上 modelscope.cn。装 SDK 或检查网络：pip install modelscope",
    }


# ────────────────────────── 任务 ──────────────────────────


class InstallTask:
    """一次「下载 + 转换」的内存任务。字段加锁写。"""

    def __init__(self, model_id: str, tag: Optional[str] = None) -> None:
        self.id = uuid.uuid4().hex[:12]
        self.model_id = model_id
        self.tag = tag or self._default_tag(model_id)
        self.status = "queued"      # queued / running / success / error / cancelled
        self.percent = 0.0
        self.completed = 0
        self.total = 0
        self.stage = ""             # download / convert / import / done
        self.detail = ""
        self.log: List[str] = []
        self.error: Optional[str] = None
        self.started_at = time.time()
        self.finished_at: Optional[float] = None
        self._cancel = threading.Event()
        self._lock = threading.Lock()

    @staticmethod
    def _default_tag(model_id: str) -> str:
        """qwen/Qwen3-8B → qwen3:8b（小写 + 冒号，符合 ollama 命名习惯）"""
        name = model_id.split("/")[-1]
        lowered = name.lower()
        for sep in ("-", "_"):
            if sep in lowered:
                head, _, tail = lowered.rpartition(sep)
                tail = tail.split("-")[-1] if "-" in tail else tail
                if tail.isdigit() and head:
                    return f"{head}:{tail}"
        return lowered.replace("-", ":")

    def snapshot(self, log_tail: int = 200) -> Dict[str, Any]:
        with self._lock:
            return {
                "id": self.id,
                "model_id": self.model_id,
                "tag": self.tag,
                "status": self.status,
                "percent": self.percent,
                "completed": self.completed,
                "total": self.total,
                "stage": self.stage,
                "detail": self.detail,
                "error": self.error,
                "log": self.log[-log_tail:],
                "log_lines": len(self.log),
                "started_at": self.started_at,
                "finished_at": self.finished_at,
                "elapsed_s": int((self.finished_at or time.time()) - self.started_at),
            }

    def _append(self, line: str) -> None:
        with self._lock:
            self.log.append(line)
            if len(self.log) > MAX_LOG:
                self.log = self.log[-MAX_LOG // 2:]

    def _set(self, **kw: Any) -> None:
        with self._lock:
            for k, v in kw.items():
                setattr(self, k, v)

    def cancel(self) -> bool:
        with self._lock:
            if self.status not in ("queued", "running"):
                return False
            self.status = "cancelled"
            self.detail = "用户取消"
            self.finished_at = time.time()
        self._cancel.set()
        return True

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()


class TaskRegistry:
    """进程内任务表（单例）。"""

    def __init__(self) -> None:
        self._tasks: Dict[str, InstallTask] = {}
        self._order: List[str] = []
        self._lock = threading.Lock()

    def create(self, model_id: str, tag: Optional[str] = None) -> InstallTask:
        t = InstallTask(model_id, tag)
        with self._lock:
            self._tasks[t.id] = t
            self._order.append(t.id)
            # 清理过多的历史任务（在跑的永远不清）
            while len(self._order) > 30:
                old = self._order.pop(0)
                old_task = self._tasks.get(old)
                if old_task and old_task.status in ("queued", "running"):
                    self._order.append(old)     # 放回去，别清正在跑的
                    break
                self._tasks.pop(old, None)
        return t

    def get(self, task_id: str) -> Optional[InstallTask]:
        with self._lock:
            return self._tasks.get(task_id)

    def list(self) -> List[InstallTask]:
        with self._lock:
            return [self._tasks[i] for i in self._order if i in self._tasks]


_registry = TaskRegistry()


def get_registry() -> TaskRegistry:
    return _registry


# ────────────────────────── 搜索 ──────────────────────────


def _format_size(n: Optional[int]) -> str:
    if not n:
        return "—"
    gb = n / (1024 ** 3)
    if gb >= 1:
        return f"{gb:.1f} GB"
    return f"{n / (1024 ** 2):.0f} MB"


def _search(query: str, limit: int, max_gb: float) -> Dict[str, Any]:
    """搜模型并做体积过滤。max_gb<=0 表示不过滤。"""
    avail = _modelscope_available()
    if not avail["available"]:
        return {"models": [], "count": 0, "available": False,
                "mode": None, "hint": avail["hint"]}

    from app.installer import modelscope as ms

    # 体积过滤要靠排序拿全量，所以比 limit 多取一些
    fetch = min(limit * 4, 100) if max_gb > 0 else limit
    try:
        raw = ms.list_models(query=query, limit=fetch)
    except SystemExit:
        # _require_dependency 里有 sys.exit(1)，包一下免得把 uvicorn 干掉
        return {"models": [], "count": 0, "available": False,
                "mode": avail["mode"], "hint": "ModelScope 依赖不可用"}
    except Exception as e:
        return {"models": [], "count": 0, "available": False,
                "mode": avail["mode"], "hint": f"搜索失败：{type(e).__name__}: {e}"}

    limit_bytes = int(max_gb * (1024 ** 3)) if max_gb > 0 else 0
    kept: List[Dict[str, Any]] = []
    dropped = 0
    for m in raw:
        size = m.get("size")
        # 过滤：超体积的直接剔除；体积未知的保留（宁可让用户看到也不要漏）
        if limit_bytes and isinstance(size, int) and size > limit_bytes:
            dropped += 1
            continue
        kept.append({
            "model_id": m.get("model_id", ""),
            "name": m.get("name") or m.get("model_id", "").split("/")[-1],
            "raw_name": m.get("raw_name", ""),
            "size": size,
            "size_text": _format_size(size),
            "size_gb": round(size / (1024 ** 3), 2) if size else None,
            "downloads": m.get("downloads", 0),
            "likes": m.get("likes", 0),
            "task": m.get("task", ""),
            "tasks": m.get("tasks", []),
            # GGUF 变体能直接喂 ollama；safetensors 需要先转，而转换常常失败。
            # 前端据此把"能直接装"排在前面、并对非 GGUF 加说明。
            "is_gguf": bool(m.get("is_gguf")),
            "description": (m.get("description") or "")[:160],
        })
        if len(kept) >= limit:
            # 达到 limit 就停，但后面还有多少被体积滤掉的我们不知道 —— 记个下限
            break

    # 「全部被体积滤掉」是个很容易被误读成"功能坏了"的空结果。
    # 把过滤前的数量一起给出去，前端就能说"有 N 个结果都超过 X GB，
    # 放宽限制或换个关键词试试"，而不是甩一个空列表给用户。
    return {
        "models": kept,
        "count": len(kept),
        "total_unfiltered": len(raw),
        "dropped_by_size": dropped,
        "available": True,
        "mode": avail["mode"],
        "hint": avail["hint"],
        "filtered_by_gb": max_gb,
    }


# ────────────────────────── 安装 ──────────────────────────


def _run_install(task: InstallTask) -> None:
    """下载 → 转 GGUF → 导入 ollama。全程写日志，失败写 error。"""
    from app.installer import modelscope as ms

    try:
        target_dir = _safe_model_target_dir(task.model_id)
    except ValueError:
        task._set(status="error", error="model_id 格式不合法", detail="安装异常", finished_at=time.time())
        task._append("✗ model_id 格式不合法")
        return
    task._set(status="running", stage="download", detail="准备下载")
    task._append(f"目标目录: {target_dir}")

    def on_progress(status: str, done: int, total: int) -> None:
        if task.cancelled:
            return
        pct = (done / total * 100.0) if total else 0.0
        task._set(completed=done, total=total, percent=round(pct, 1), detail=status)
        # 进度回调很密，按 1% 一条记日志，否则日志会被刷爆
        if int(pct) % 5 == 0:
            task._append(f"{_format_size(done)} / {_format_size(total)}  ({pct:.0f}%)")

    try:
        # 1) 下载
        ok = ms.download_model(
            model_id=task.model_id,
            local_dir=str(target_dir),
            on_progress=on_progress,
        )
        if not ok:
            task._set(status="error", error="下载失败（详见日志）", stage="download")
            task._append("✗ 下载未成功")
            return
        if task.cancelled:
            task._set(status="cancelled")
            return

        # 2) 转 ollama
        task._set(stage="convert", percent=0.0, detail="转换为 ollama 可用格式")
        conv = ms.convert_to_ollama(model_path=str(target_dir), tag=task.tag)
        if not conv:
            # 降级：模型文件已经在本地，只是没进 ollama。
            # 如实告诉用户去哪儿拿，而不是报成整体失败。
            task._set(
                status="error",
                stage="convert",
                detail=f"已下载到 {target_dir}，但转换 ollama 格式失败",
                error=(
                    "模型已下载到本地，但没有成功转换成 ollama 可用格式"
                    "（safetensors 格式需要 llama.cpp 转 GGUF）。"
                    f"文件位置：{target_dir}"
                ),
            )
            task._append(f"⚠ 已下载但转换失败，文件在 {target_dir}")
            return

        task._set(stage="import", percent=95.0, detail="导入 ollama")
        task._append(f"✓ 已导入 ollama，tag = {task.tag}")
        task._set(status="success", stage="done", percent=100.0,
                  detail=f"安装完成，模型名 {task.tag}", finished_at=time.time())
    except Exception as e:
        logger.exception("ModelScope 模型安装异常 (%s)", task.model_id)
        task._set(status="error", error=f"安装异常（{type(e).__name__}）",
                  detail="安装异常", finished_at=time.time())
        task._append(f"✗ 异常: {type(e).__name__}")


def _start_install(model_id: str, tag: Optional[str] = None) -> InstallTask:
    safe_id = validate_modelscope_id(model_id)
    safe_tag = validate_model_name(tag) if tag is not None else None
    task = _registry.create(safe_id, safe_tag)
    th = threading.Thread(target=_run_install, args=(task,),
                          name=f"ms-install-{task.id}", daemon=True)
    try:
        th.start()
    except Exception as exc:
        logger.warning("启动 ModelScope 安装线程失败: %s", type(exc).__name__)
        task._set(status="error", error="安装线程启动失败", detail="安装异常", finished_at=time.time())
    return task


# ────────────────────────── 路由注册 ──────────────────────────


def register_modelscope_routes(app) -> None:
    """把 ModelScope 市场接到 FastAPI 上。

    注册方式与其它模块一致（见 server.py 的 _register_module_routes）。
    所有异常都转成结构化返回值 —— 装模型失败是预期内结果。
    """
    from fastapi import Depends
    from app.backend.security import require_local_origin

    @app.get("/api/modelscope/status")
    async def modelscope_status():
        return await asyncio.to_thread(_modelscope_available)

    @app.get("/api/modelscope/models")
    async def modelscope_models(q: str = "qwen3", limit: int = 20,
                                max_gb: float = 8.0):
        # max_gb=0 → 不过滤；前端可以把"全部"映射成 0
        if max_gb is not None and max_gb < 0:
            max_gb = 0.0
        try:
            return await asyncio.to_thread(
                _search,
                query=(q or "qwen3").strip() or "qwen3",
                limit=max(1, min(int(limit), 50)),
                max_gb=float(max_gb or 0.0),
            )
        except Exception as e:
            logger.warning("搜索 ModelScope 失败: %s: %s", type(e).__name__, e)
            return {"models": [], "count": 0, "available": False,
                    "hint": "搜索 ModelScope 失败，请稍后重试"}

    @app.post("/api/modelscope/install", dependencies=[Depends(require_local_origin)])
    async def modelscope_install(body: dict):
        model_id = str((body or {}).get("model_id") or "").strip()
        tag = str((body or {}).get("tag") or "").strip() or None
        if not model_id:
            return {"error": "model_id 不能为空", "ok": False}
        try:
            model_id = validate_modelscope_id(model_id)
            if tag is not None:
                tag = validate_model_name(tag)
        except ValueError:
            return {"error": "model_id 或 tag 格式不合法", "ok": False}
        avail = await asyncio.to_thread(_modelscope_available)
        if not avail["available"]:
            return {"error": "ModelScope 当前不可用（见 /api/modelscope/status）",
                    "ok": False}
        task = _start_install(model_id, tag)
        snap = task.snapshot(log_tail=0)
        return {"ok": True, "task_id": snap["id"], "model_id": snap["model_id"],
                "tag": snap["tag"], "status": snap["status"]}

    @app.get("/api/modelscope/tasks")
    async def modelscope_tasks():
        return {"tasks": [t.snapshot(log_tail=0) for t in _registry.list()]}

    @app.get("/api/modelscope/tasks/{task_id}")
    async def modelscope_task_detail(task_id: str, log_tail: int = 200):
        task = _registry.get(task_id)
        if task is None:
            return {"error": "任务不存在", "ok": False}
        return task.snapshot(log_tail=max(0, min(int(log_tail), 2000)))

    @app.post("/api/modelscope/tasks/{task_id}/cancel", dependencies=[Depends(require_local_origin)])
    async def modelscope_task_cancel(task_id: str):
        task = _registry.get(task_id)
        if task is None:
            return {"error": "任务不存在", "cancelled": False}
        return {"cancelled": task.cancel()}
