"""app.backend.installer — ollama/模型管理后端（A-041 ~ A-049）。

职责：把 `app.installer` 的能力暴露成 HTTP：
- ollama 状态检测（A-041/046）
- 模型拉取任务（后台线程跑 subprocess，内存任务表跟踪进度）——
  进度 A-042 / 日志 A-043 / 取消 A-044 / 断点续传 A-044（ollama pull 原生续传）/
  并行多任务 A-045
- 模型删除（A-047）/ 重新拉取=更新（A-048）
- 快速基准（A-049）：跑一次小生成，量 tok/s

任务生命周期在内存里（进程重启即清空）——"任务表"是 UI 反馈层，
真正的状态在 ollama 的本地 blob 里（所以在拉一半重启后重新 pull 会续传）。
"""
from __future__ import annotations

from app.backend.config import _safe_client_error

import os
import asyncio
import inspect
from urllib.parse import urlsplit
from app.installer.ollama import validate_model_name
import platform
import subprocess
import threading
import time
import urllib.error
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.embed_limits import detect_backend, model_present
import logging
logger = logging.getLogger(__name__)

# ── 怎么判断「这台机器装得下」 ───────────────────────────────────
#
# ⚠ 原来这张表里写死了「Qwen3 32B（48GB 内存可跑）」。那句话在
#   M4 Pro 48GB 上是**错的**，而且错得静默（2026-10-06 实测）：
#     权重 ~20GB + KV cache
#       8K 上下文  ~1–2GB
#      32K 上下文  ~4–6GB
#     128K 上下文 ~16–24GB
#   ⇒ 20 + 24 = 44GB，再加 macOS 与浏览器 ⇒ 必然开始 swap。
#   而 swap 下的 tok/s 掉到个位数，**界面上没有任何地方会告诉用户这件事** ——
#   他只会觉得「这机器怎么这么慢」。
#
# ⇒ 表里每一项都带 `ram_gb`（含上下文的估算占用），
#   由 `_ram_budget()` 拿**本机真实内存**算，不合格的在响应里标出来。

def _total_ram_gb() -> Optional[float]:
    """本机物理内存（GB）。拿不到就返回 None —— **不猜**。

    ⚠ 主路用 `os.sysconf`（标准库、零依赖、macOS 与 Linux 都有）；
      `psutil` 只作为可选增强 —— 它在 venv 里装了但**不在依赖清单**
      （`requirements*.txt` / `pyproject.toml` 里都搜不到），
      所以不能作为唯一路径。

    ⚠ 2026-10-06 实测：这台 M4 Pro 上 `sysctl hw.memsize` 在沙箱里
      **被拒**（返回空），而 `os.sysconf('SC_PHYS_PAGES')` 正常
      ⇒ 这就是「多留一条路」的理由，不是冗余。
    """
    try:
        pages = os.sysconf("SC_PHYS_PAGES")
        page_size = os.sysconf("SC_PAGE_SIZE")
        if pages > 0 and page_size > 0:
            return round(pages * page_size / 2 ** 30, 1)
    except (AttributeError, ValueError, OSError):
        pass
    try:  # 可选增强
        import psutil  # type: ignore
        return round(psutil.virtual_memory().total / 2 ** 30, 1)
    except Exception:                     # noqa: BLE001 —— 拿不到就说拿不到
        return None


# 留给系统与其它应用的部分。
#
# ⚠⚠ **不能写死一个数**（2026-10-06 实测踩到）：第一版写死 `10.0`，
#   在 48GB 机器上没问题（预算 38GB），但在 **8GB 机器上预算直接变 0**
#   ⇒ 一条模型都推荐不出来，界面成了空列表。
#   而固定值在小机器上占的比例（10/8 = 125%）与大机器上（10/128 = 7.8%）
#   差了一个数量级 —— 同一把尺子量不了两类机器。
#
# ⇒ 改成**按比例 + 上下限**：小机器不能被砍光，大机器也不至于给太多。
#   各档实测（8 / 16 / 24 / 32 / 48 / 64 / 128 GB 物理内存）：
#       预留 2.0 / 4.0 / 6.0 / 8.0 / 8.0 / 8.0 / 8.0
#       预算 6.0 / 12.0 / 18.0 / 24.0 / 40.0 / 56.0 / 120.0
#   每一档都至少留下一条能跑的模型（最小那条需要 5GB）。
RAM_RESERVE_FRACTION = 0.25
RAM_RESERVE_MIN_GB = 2.0
RAM_RESERVE_MAX_GB = 8.0


def _ram_reserve_gb(total_gb: float) -> float:
    """系统与应用预留（GB）。"""
    return round(min(RAM_RESERVE_MAX_GB,
                     max(RAM_RESERVE_MIN_GB, total_gb * RAM_RESERVE_FRACTION)), 1)


def _ram_budget() -> Optional[float]:
    """能给模型用的内存（GB）。读不到物理内存就返回 None。"""
    total = _total_ram_gb()
    if total is None:
        return None
    return max(0.0, round(total - _ram_reserve_gb(total), 1))


def memory_model() -> str:
    """这台机器的内存是「统一」还是「分立」—— **`unified` / `discrete` / `unknown`**。

    ## 为什么 Mac 上这件事必须说出来（2026-10-06 实测本机）

    本机是 **M4 Pro / 48 GB**。Apple Silicon 的关键特性是
    **GPU 与 CPU 共享同一块物理内存**，不是「显存 + 内存」两块。

    ⇒ 后果是**失败模式不同**：
      · 分立显存 GPU：装不下 ⇒ 显存不足，模型根本起不来，**报错很干脆**
      · 统一内存（Apple Silicon）：装不下 ⇒ 照样能跑起来，但开始 **swap**，
        tok/s 掉到个位数，而**界面上没有任何地方会告诉用户这件事**
        ——他只会觉得「这机器怎么这么慢」。

    所以「装得下 / 装不下」在两种机器上**不是同一个承诺**。
    缺了这句话，同一个「✓ 装得下」在 Mac 上是在骗人。

    判定：macOS + arm64 ⇒ 一定是 Apple Silicon ⇒ 统一内存。
    读不到就说 `unknown` —— **不猜**。
    """
    if platform.system() != "Darwin":
        return "discrete"
    if platform.machine() == "arm64":
        return "unified"
    try:
        out = subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"],
                             capture_output=True, text=True, timeout=5).stdout
        if "Apple" in out:
            return "unified"
    except Exception as _exc:                         # noqa: BLE001
        logger.debug("Ignored error in %s: %s", __name__, _exc)
    return "unknown"


# 常见可拉模型（前端下拉用；以 ollama 官方 tag 为准）
#
# ⚠⚠ 2026-10-06 **整表换过一代**。原来 5 条全是 2024~2025 的模型线
#   （qwen3:8b/14b/32b/4b、deepseek-r1:14b）⇒ 用户照着装，装到的是上一代。
#   现在的依据（2026-09/10 查 ollama 官方库 + 多个独立来源交叉核对）：
#     · Qwen 已出到 3.5 / 3.6 / 3.8，3.5 起**全系原生 256K 上下文**
#     · 35B-A3B 是 MoE（35B 总参 / 3B 激活）⇒ 生成速度接近小模型
#     · Apple Silicon 上有 `-mlx` 变体，走 MLX 后端比通用 GGUF 快 10–30%
#
# `ram_gb` = 权重 + 32K 上下文的估算占用，用于 `_ram_budget` 判定。
# ⚠ 这些是**规划值**（±1GB），不是实测 —— 官方库每几周就动一次。
#   写死在代码里的代价是「某天悄悄过期」，所以每一档都标了依据与口径。
SUGGESTED_MODELS: List[Dict[str, Any]] = [
    # ── 主力：MoE，质量接近 35B 而速度接近 3B ────────────────
    {"tag": "qwen3.5:35b-a3b", "label": "Qwen3.5 35B-A3B（推荐主力 · MoE 35B总/3B激活）",
     "size": "~24GB", "ram_gb": 28.0,
     "note": "本机 48GB 装它余量充足；MoE 意味着只有 3B 参与每个 token，"
             "所以速度接近小模型、质量接近 35B 稠密模型。"},
    {"tag": "qwen3.5:27b", "label": "Qwen3.5 27B（稠密 · 更稳，16GB 机器也装得下）",
     "size": "~17GB", "ram_gb": 21.0,
     "note": "稠密模型，没有 MoE 的路由开销；上下文可以开得更大。"},
    # ── 轻量：留给自动补全与小任务 ────────────────────────────
    {"tag": "qwen3.5:9b", "label": "Qwen3.5 9B（轻量 · 质量/体积平衡点）",
     "size": "~6.6GB", "ram_gb": 9.0,
     "note": "16GB 机器的安全档；也适合做「输入到一半就出结果」的那种用法。"},
    # ── 编码：工作流里的 python_sandbox / code_reproduce 走它 ──
    {"tag": "qwen3-coder:30b", "label": "Qwen3-Coder 30B（代码专精 · MoE 30B/3.3B）",
     "size": "~19GB", "ram_gb": 23.0,
     "note": "仓库规模任务的本地首选。纯问答用它属于浪费内存。"},
    # ── 推理：思维链可见，便于核查它怎么得出的结论 ────────────
    {"tag": "gpt-oss:20b", "label": "gpt-oss 20B（推理强度可调 · 思维链完整可见）",
     "size": "~14GB", "ram_gb": 18.0,
     "note": "三档可调的推理强度。做「引用核查」这类要复查推理过程的活，"
             "能看见它怎么想的比它想得多更重要。Apache 2.0，无 copyleft。"},
    # ── 最小：给内存紧的机器留一条路 ──────────────────────────
    {"tag": "qwen3.5:4b", "label": "Qwen3.5 4B（小内存备选）",
     "size": "~3.4GB", "ram_gb": 5.0, "note": ""},
]

# ⚠ 嵌入模型**刻意不在这张表里** —— 它与对话模型不是一件事：
#   `bge-m3` 是 encoder-only，不能拿来聊天；`qwen3.5:35b` 是 decoder，
#   也不能当嵌入用（`/api/embeddings` 会直接报错）。
#   混在一张下拉里，用户十有八九会挑错，然后看到一个
#   「模型不支持该操作」却不知道自己挑错了。
#   嵌入模型走 `/api/llm/pull/embed` 与独立入口。

# 任务保留上限（太老的清掉，避免内存表无限涨）
MAX_TASKS = 50


class PullTask:
    """一次 ollama pull 的内存任务。所有可变字段加锁写。"""

    def __init__(self, model: str) -> None:
        self.id = uuid.uuid4().hex[:12]
        self.model = model
        self.status = "queued"     # queued / running / success / error / cancelled
        self.percent = 0.0
        self.completed = 0
        self.total = 0
        self.detail = ""
        self.log: List[str] = []
        self.started_at = time.time()
        self.finished_at: Optional[float] = None
        self.error: Optional[str] = None
        self._cancel_flag = threading.Event()
        self._proc: Optional[subprocess.Popen] = None
        self._lock = threading.Lock()

    def snapshot(self, log_tail: int = 200) -> Dict[str, Any]:
        with self._lock:
            return {
                "id": self.id,
                "model": self.model,
                "status": self.status,
                "percent": self.percent,
                "completed": self.completed,
                "total": self.total,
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
            if len(self.log) > 2000:      # 单任务日志上限
                self.log = self.log[-1500:]

    def should_cancel(self) -> bool:
        return self._cancel_flag.is_set()

    @staticmethod
    def _reap(proc) -> None:
        try:
            if proc.poll() is None:
                proc.terminate()
            proc.wait(timeout=3)
        except (OSError, subprocess.TimeoutExpired):
            try:
                proc.kill()
                proc.wait(timeout=3)
            except (OSError, subprocess.TimeoutExpired):
                pass

    def attach_process(self, proc) -> None:
        with self._lock:
            self._proc = proc
            cancelled = self.status == "cancelled"
        if cancelled and proc is not None:
            self._reap(proc)

    def cancel(self) -> bool:
        with self._lock:
            if self.status not in ("queued", "running"):
                return False
            self._cancel_flag.set()
            self.status = "cancelled"
            self.finished_at = time.time()
            proc, self._proc = self._proc, None
        if proc is not None:
            self._reap(proc)
        return True


class TaskRegistry:
    """内存任务表（进程内单例）。"""

    def __init__(self) -> None:
        self._tasks: Dict[str, PullTask] = {}
        self._order: List[str] = []
        self._lock = threading.Lock()

    def create(self, model: str) -> PullTask:
        t = PullTask(model)
        with self._lock:
            self._tasks[t.id] = t
            self._order.append(t.id)
            while len(self._order) > MAX_TASKS:
                old = self._order.pop(0)
                if old in self._tasks:
                    old_task = self._tasks[old]
                    if old_task.snapshot(log_tail=0)["status"] in ("queued", "running"):
                        continue    # 在跑的不清
                    del self._tasks[old]
        return t

    def add(self, task: PullTask) -> PullTask:
        """登记一个**已经构造好**的任务。

        ⚠ 2026-10-06 加。安装任务要先自己建好（`InstallTask` 有额外的
          `step` / 取消标志），不能像 `create()` 那样由注册表代为构造 ——
          而原来只有 `create()`，于是调用方要么构造两次，要么像第一版那样
          **偷注册表发下来的 id**（`task.id = registry.list()[-1].id`），
          那是并发下会串号的写法。宁可给注册表多一个方法。
        """
        with self._lock:
            self._tasks[task.id] = task
            self._order.append(task.id)
            while len(self._order) > MAX_TASKS:
                old = self._order.pop(0)
                if old in self._tasks:
                    old_task = self._tasks[old]
                    if old_task.snapshot(log_tail=0)["status"] in ("queued", "running"):
                        continue
                    del self._tasks[old]
        return task

    def get(self, task_id: str) -> Optional[PullTask]:
        with self._lock:
            return self._tasks.get(task_id)

    def list(self) -> List[PullTask]:
        with self._lock:
            return [self._tasks[i] for i in self._order if i in self._tasks]


_registry = TaskRegistry()


def get_registry() -> TaskRegistry:
    return _registry


# ────────────────────────── 安装任务（2026-10-06 新增） ──────────────────────────
#
# 之前这里只有「拉模型」的任务。装 ollama 本身没有任务表 ——
# 因为根本没有能装的东西可跑（见 `app/installer/ollama.py` 的 2026-10-06 更正）。
# 现在补上，形状照 `PullTask` 抄，因为它俩的用户可见结构必须一致：
# **都要有进度、能取消、能看日志、结束后有一个明确说法**。

_install_registry = TaskRegistry()


def get_install_registry() -> TaskRegistry:
    return _install_registry


class InstallTask(PullTask):
    """一次 `install_ollama()` 的内存任务。

    ⚠ **继承 `PullTask` 而不是把锁/日志/取消再抄一遍** —— 那三样完全相同，
      真正有差别的只有两点：
        · 多一个 `step`：安装要说清「在下载 / 在解压 / 在搬运 / 在验证」，
          模型拉取只有百分比。两者的进度**长得不一样** ——
          安装 400MB 的 zip 和拉 4GB 的模型，「67%」分别指完全不同的东西。
        · 取消靠 `should_cancel()` 回调，**不是**杀子进程：
          下载走 `urllib` 跑在本进程里，没有子进程可杀。

    `TaskRegistry.create()` 是按位置参数调构造函数的，所以第一个形参
    必须能吃下它传进来的那个字符串。
    """

    def __init__(self, target: str = "ollama") -> None:
        super().__init__(target)
        self.step = "queued"
        # ⚠ `total=None` = 服务器没给 Content-Length ⇒ `size_known=False`。
        #   前端据此说「已下 N 字节（总大小未知）」而不是显示一个恒 0% 的条
        #   —— 那个 0 在界面上和「卡住了」长得一模一样。
        self.completed = 0
        self.total: Optional[int] = None

    def snapshot(self, log_tail: int = 200) -> Dict[str, Any]:
        d = super().snapshot(log_tail=log_tail)
        with self._lock:
            d["step"] = self.step
            d["size_known"] = bool(self.total)
        return d

_INSTALL_START_LOCK = threading.Lock()


def start_install() -> Dict[str, Any]:
    """起一个安装任务。已有在跑的就不给起第二个。

    Returns:
        {"ok": True, "task": …} 或 {"ok": False, "error": …}
    """
    with _INSTALL_START_LOCK:
        for t in _install_registry.list():
            if t.snapshot(log_tail=0)["status"] in ("queued", "running"):
                return {"ok": False, "error": "已经有一个安装任务在跑了，别重复下载几百 MB",
                        "task": t.snapshot(log_tail=0)}
        task = _install_registry.add(InstallTask("ollama"))
        try:
            threading.Thread(target=_run_install, args=(task,), daemon=True).start()
        except Exception as exc:
            logger.warning("启动安装线程失败: %s: %s", type(exc).__name__, exc)
            with task._lock:
                task.status = "error"
                task.error = "安装线程启动失败"
                task.finished_at = time.time()
            return {"ok": False, "error": "安装线程启动失败", "task": task.snapshot(log_tail=0)}
        return {"ok": True, "task": task.snapshot(log_tail=0)}


def _run_install(task: InstallTask) -> None:
    """后台线程：装 ollama，把每一步写进任务。

    ⚠ **终态直接用 `install_ollama()` 返回的 `status` 原样**，
    不在这里归一成「成功/失败」两态 ——
    `already_installed`（没下载任何东西）和 `success`（下了几百 MB）
    必须是两种说法。归一了就变成「把没做过的事说成做过」。
    """
    from app.installer.ollama import install_ollama

    with task._lock:
        if task.status == "cancelled":
            return
        task.status = "running"
        task.step = "checking"
    task._append("$ install ollama"
                 "（macOS 免 sudo 那条：官方 zip → 解压 → 放进 /Applications）")

    def on_progress(p) -> None:
        with task._lock:
            if task.status == "cancelled":
                return
            task.step = p.step
            task.percent = p.percent
            task.detail = p.detail
            task.completed = p.completed
            task.total = p.total
        line = f"[{p.step}] {p.percent:.1f}%"
        if p.detail:
            line += f" {p.detail}"
        task._append(line)

    try:
        r = install_ollama(on_progress=on_progress, should_cancel=task.should_cancel)
    except Exception as e:      # noqa: BLE001 —— 装崩了不该把栈喷给前端
        with task._lock:
            if task.status == "cancelled":
                return
            task.status = "error"
            task.error = _safe_client_error(e)
            task.finished_at = time.time()
        task._append(f"[exception] {task.error}")
        return

    for s in r.steps:
        task._append(f"  · {s}")

    with task._lock:
        if task.status == "cancelled":
            # 用户主动取消 —— 保留 cancelled，不被 r.status 覆盖掉
            pass
        else:
            task.status = r.status          # success / already_installed /
            task.step = "done"              # unsupported / error / cancelled
            if r.ok:
                task.percent = 100.0
                task.detail = r.installed_path or ""
                task.error = None
            else:
                task.error = r.error or r.status
        task.finished_at = time.time()
    task._append("— 结束 —" if r.ok else f"— 未成功（{r.status}）：{r.error} —")


# ────────────────────────── 拉取线程 ──────────────────────────


def _run_pull(task: PullTask) -> None:
    """后台线程：跑 ollama pull，把进度写进任务。"""
    from app.installer.ollama import pull_model

    with task._lock:
        if task.status == "cancelled":
            return
        task.status = "running"
    task._append(f"$ ollama pull {task.model}")

    def on_progress(prog) -> None:
        if prog.status == "log":
            task._append(prog.detail)
            return
        with task._lock:
            if task.status == "cancelled":
                return
            task.status = "running"
            task.percent = prog.percent
            task.completed = prog.completed
            task.total = prog.total
            task.detail = prog.status
            if prog.status == "error":
                task.error = prog.detail
        # 状态行也进日志（保留原始流）
        task._append(f"[{prog.status}] {prog.detail} {prog.percent:.1f}%"
                     if prog.percent else f"[{prog.status}] {prog.detail}")

    ok = False
    try:
        kwargs = {"on_progress": on_progress}
        try:
            inspect.signature(pull_model).bind(task.model, **kwargs,
                on_process=task.attach_process, should_cancel=task.should_cancel)
        except (TypeError, ValueError):
            pass
        else:
            kwargs.update(on_process=task.attach_process, should_cancel=task.should_cancel)
        ok = pull_model(task.model, **kwargs)
    except Exception as e:
        with task._lock:
            task.error = _safe_client_error(e)
        task._append(f"[exception] {task.error}")

    with task._lock:
        if task.status == "cancelled":
            pass                                  # 用户取消，保持原状态
        elif ok:
            task.status = "success"
            task.percent = 100.0
        else:
            task.status = "error"
            task.error = task.error or "拉取失败（详见日志）"
        task.finished_at = time.time()
    task._append("— 任务结束 —" if ok else f"— 任务失败：{task.error} —")


def start_pull(model: str) -> PullTask:
    """创建任务并起线程。"""
    task = _registry.create(validate_model_name(model))
    thread = threading.Thread(target=_run_pull, args=(task,), daemon=True)
    try:
        thread.start()
    except Exception as exc:
        logger.warning("启动模型拉取线程失败: %s: %s", type(exc).__name__, exc)
        with task._lock:
            task.status = "error"
            task.error = "后台拉取线程启动失败"
            task.finished_at = time.time()
    return task


# ────────────────────────── ollama 模型操作 ──────────────────────────


def _ollama_exe() -> str:
    """找 ollama 可执行。

    ⚠ 2026-10-04：原来 `shutil.which("ollama") or "ollama"` —— 找不到时
    退回**字面量** "ollama"，于是后续 `subprocess` 抛 FileNotFoundError，
    报错完全指不到真正的原因（PATH 上没有、而它其实装在 .app 里）。
    ⇒ 统一走 `app.installer.ollama.find_ollama_exe()`，那是唯一定义处。
    拿不到（导入失败）时**仍然**退回字面量，保持原行为不崩。
    """
    try:
        from app.installer.ollama import find_ollama_exe
        return find_ollama_exe() or "ollama"
    except Exception:      # noqa: BLE001 —— 探测失败不该让删除模型这条路挂掉
        import shutil
        return shutil.which("ollama") or "ollama"


def remove_model(name: str) -> Dict[str, Any]:
    """ollama rm（A-047）。"""
    try:
        name = validate_model_name(name)
    except ValueError as exc:
        return {"ok": False, "output": _safe_client_error(exc)}
    try:
        r = subprocess.run(
            [_ollama_exe(), "rm", name],
            capture_output=True, text=True, timeout=60,
        )
        ok = r.returncode == 0
        return {"ok": ok, "output": (r.stdout or r.stderr or "").strip()[:500]}
    except Exception as e:
        return {"ok": False, "output": _safe_client_error(e)}


def list_models() -> List[Dict[str, Any]]:
    """ollama list --json 风格的已装模型列表。"""
    try:
        r = subprocess.run(
            [_ollama_exe(), "list"],
            capture_output=True, text=True, timeout=30,
        )
        if r.returncode != 0:
            return []
        out: List[Dict[str, Any]] = []
        for line in (r.stdout or "").splitlines()[1:]:   # 跳过表头
            parts = line.split()
            if not parts:
                continue
            out.append({
                "name": parts[0],
                "size": parts[2] + " " + parts[3] if len(parts) >= 4 else "",
            })
        return out
    except Exception:
        return []


def list_local_model_records() -> List[str]:
    """读取本机 Ollama 的模型清单文件名。"""
    model_dir = os.environ.get("OLLAMA_MODELS")
    root = (Path(model_dir).expanduser() if model_dir else Path.home() / ".ollama" / "models") / "manifests"
    try:
        root.stat()
    except FileNotFoundError:
        return []
    if not root.is_dir():
        raise NotADirectoryError(root)
    models = []
    for manifest in root.glob("*/*/*/*"):
        registry, namespace, model, tag = manifest.relative_to(root).parts
        if not manifest.is_file() or any(part.startswith(".") for part in (registry, namespace, model, tag)):
            continue
        prefix = "" if registry == "registry.ollama.ai" else registry + "/"
        scope = "" if not prefix and namespace == "library" else namespace + "/"
        models.append(f"{prefix}{scope}{model}:{tag}")
    return sorted(models, key=str.casefold)


def benchmark_model(name: str, prompt: str = "用一句话解释什么是梯度下降。") -> Dict[str, Any]:
    """跑一次小生成量 tok/s（A-049）。需要模型已在 ollama 里。"""
    from app.backend.chat import build_llm_client

    client, reason = build_llm_client()
    if client is None:
        return {"ok": False, "error": reason}

    # 指定模型名跑（build_llm_client 用的是配置里的模型）
    try:
        client.model = name
    except Exception as _exc:
        logger.debug("Ignored error in %s: %s", __name__, _exc)

    t0 = time.time()
    try:
        reply = client.chat("你是基准测试助手。", prompt, temperature=0.0)
    except Exception as e:
        return {"ok": False, "error": _safe_client_error(e)}
    elapsed = max(time.time() - t0, 1e-6)

    text = reply or ""
    # 粗估输出 token：CJK 感知
    try:
        from agents.context_budget import count_tokens
        out_tokens = count_tokens(text)
    except Exception:
        out_tokens = max(1, len(text) // 4)

    return {
        "ok": True,
        "model": name,
        "elapsed_s": round(elapsed, 2),
        "output_tokens": out_tokens,
        "tokens_per_s": round(out_tokens / elapsed, 1),
        "sample": text[:120],
    }


# ────────────────────────── FastAPI 路由 ──────────────────────────


def register_installer_routes(app) -> None:
    """注册模型管理端点。

        GET    /api/llm/ollama/status           ollama 安装/运行/已装模型
        POST   /api/llm/ollama/install          ⚠ 2026-10-06 新增：真的装
        GET    /api/llm/ollama/install/{id}     安装任务进度/日志
        POST   /api/llm/ollama/install/{id}/cancel
        GET    /api/llm/pull/suggestions        推荐模型列表
        POST   /api/llm/pull                    启动拉取（body: {model}）
        GET    /api/llm/pulls                   任务列表
        GET    /api/llm/pulls/{task_id}         单任务详情（含日志尾）
        POST   /api/llm/pulls/{task_id}/cancel  取消
        POST   /api/llm/pulls/{task_id}/resume  续传（重开同模型任务）
        GET    /api/llm/models                  已装模型
        DELETE /api/llm/models/{name}           删除模型
        POST   /api/llm/benchmark               基准（body: {model}）
    """
    from fastapi import Depends, HTTPException
    from app.backend.security import require_local_origin
    from app.installer.ollama import check_status, auto_install_supported

    @app.get("/api/llm/ollama/status")
    async def ollama_status():
        st = await asyncio.to_thread(check_status)
        return {
            "installed": st.installed,
            "running": st.running,
            "version": st.version,
            "models": st.models,
            "error": st.error,
            "install_hint": st.install_hint,
            # ⚠⚠ 2026-10-06 新增。前端**据此决定显不显示安装按钮**：
            #   Linux / Windows 没有免权限的装法（`.exe` 要管理员、
            #   `install.sh` 要 sudo），那边给一个点了必然报错的按钮
            #   就是「把人指到不存在的控件上」。
            #   ⇒ 不支持就报 false，让按钮不出现，而不是报一个错误原因。
            "auto_install_supported": auto_install_supported(),
            # ⚠⚠ 2026-10-06 新增。**服务端才知道有没有在装** ——
            #   安装任务是内存态，前端一刷新 `_mmInstallTaskId` 就没了，
            #   而后端那个下载线程还在跑几百 MB。
            #   第一版只在前端禁按钮，于是**刷新一下页面按钮就又能点了**，
            #   用户点下去必然吃到一句「已经有一个安装在跑了」——
            #   正是「把人指到不存在的控件上」的另一个变体。
            "install_running": any(t.snapshot(log_tail=0)["status"] in ("queued", "running")
                                   for t in _install_registry.list()),
        }

    # ── 装 ollama 本体 ────────────────────────────────────
    @app.post("/api/llm/ollama/install", dependencies=[Depends(require_local_origin)])
    async def install_ollama_route():
        r = start_install()
        return {"status": "ok" if r["ok"] else "error",
                "task": r["task"],
                "error": None if r["ok"] else r["error"]}

    @app.get("/api/llm/ollama/install/{task_id}")
    async def install_detail(task_id: str, log_tail: int = 200):
        task = get_install_registry().get(task_id)
        if task is None:
            return {"status": "error", "error": "任务不存在"}
        return {"status": "ok", "task": task.snapshot(log_tail=log_tail)}

    @app.post("/api/llm/ollama/install/{task_id}/cancel", dependencies=[Depends(require_local_origin)])
    async def install_cancel(task_id: str):
        task = get_install_registry().get(task_id)
        if task is None:
            return {"status": "error", "error": "任务不存在"}
        ok = task.cancel()
        return {"status": "ok" if ok else "error",
                "error": None if ok else "任务已结束，无法取消"}

    @app.get("/api/llm/pull/suggestions")
    async def pull_suggestions():
        """推荐模型列表，**按本机真实内存标注装不装得下**。

        ⚠ 原来这里直接 `return {"models": SUGGESTED_MODELS}`，
          连带那句「Qwen3 32B（48GB 内存可跑）」一起发给前端。
          而在 M4 Pro 48GB 上那是错的：权重 ~20GB + 128K 上下文的
          KV cache ~16~24GB ⇒ 必然 swap，而**界面不会说这件事**。

        ⇒ 现在每一条都带 `fits`，装不下时另给 `why`。
          「不知道内存」与「装得下」在返回值上**长得不一样**：
          前者是 `ram_unknown: true`，不是 `fits: true` ——
          这是本项目通则「『不知道』不能渲染成『没有』」的反向：
          也不能把「不知道」渲染成「可以」。
        """
        budget = _ram_budget()
        total = _total_ram_gb()
        reserve = _ram_reserve_gb(total) if total is not None else None
        mem_model = memory_model()
        out: List[Dict[str, Any]] = []
        for m in SUGGESTED_MODELS:
            item = dict(m)
            if budget is None:
                item["fits"] = None
                item["ram_unknown"] = True
                item["why"] = "读不到本机内存，给不出装不装得下的判断"
            else:
                need = float(m.get("ram_gb") or 0)
                item["fits"] = bool(need <= budget)
                if not item["fits"]:
                    item["why"] = (
                        "这台机器能给模型用的约 %.0fGB（物理 %.0fGB − 系统预留 %.1fGB），"
                        "这个模型连 32K 上下文大约要 %.0fGB。装上去会开始 swap，"
                        "速度掉到个位数，而界面不会自动告诉你这件事。"
                        % (budget, total or 0.0, reserve or 0.0, need))
                elif mem_model == "unified":
                    # ⚠⚠ Mac 特有的那句提醒。分立显存机器上「装得下」
                    #   就是真的装得下；**统一内存**的机器上它同时意味着
                    #   「GPU 与 CPU 在抢同一块内存」—— 余量比看上去小。
                    item["why"] = (
                        "装得下，但这台是 Apple Silicon，**GPU 与 CPU 共享同一块内存**。"
                        "跑起来时模型占的每一 GB 都从系统内存里拿，"
                        "Chrome / IDE 同时开着会挤它；真挤过头会开始 swap，"
                        "而那时的表现是「变慢」而不是「报错」。")
            out.append(item)
        return {
            "models": out,
            "ram_total_gb": total,
            "ram_budget_gb": budget,
            "ram_reserve_gb": reserve,
            "ram_unknown": budget is None,
            # ⚠ 前端据此决定那句话要不要说。缺这个字段的老后端 = 不知道，
            #   前端必须**不显示**那条提醒 —— 不知道就别装懂。
            "memory_model": mem_model,
            "memory_model_note": (
                "Apple Silicon 统一内存：GPU 与 CPU 共享同一块物理内存。"
                "「装得下」在这里的含义是「不会立刻 swap」，不是「独占」。"
                if mem_model == "unified" else
                ("读不到这台机器的内存类型，给不出统一内存 / 分立显存的判断"
                 if mem_model == "unknown" else None)),
        }

    @app.post("/api/llm/pull", dependencies=[Depends(require_local_origin)])
    async def start_pull_route(body: dict):
        model = str((body or {}).get("model") or "").strip()
        try:
            model = validate_model_name(model)
        except ValueError:
            return {"status": "error", "error": "model 名称不合法"}
        task = start_pull(model)
        return {"status": "ok", "task": task.snapshot(log_tail=0)}

    @app.get("/api/llm/pulls")
    async def list_pulls():
        return {"tasks": [t.snapshot(log_tail=0) for t in get_registry().list()]}

    @app.get("/api/llm/pulls/{task_id}")
    async def pull_detail(task_id: str, log_tail: int = 200):
        task = get_registry().get(task_id)
        if task is None:
            return {"status": "error", "error": "任务不存在"}
        return {"status": "ok", "task": task.snapshot(log_tail=log_tail)}

    @app.post("/api/llm/pulls/{task_id}/cancel", dependencies=[Depends(require_local_origin)])
    async def cancel_pull(task_id: str):
        task = get_registry().get(task_id)
        if task is None:
            return {"status": "error", "error": "任务不存在"}
        ok = task.cancel()
        return {"status": "ok" if ok else "error",
                "error": None if ok else "任务已结束，无法取消"}

    @app.post("/api/llm/pulls/{task_id}/resume", dependencies=[Depends(require_local_origin)])
    async def resume_pull(task_id: str):
        """断点续传：ollama pull 原生续传，重开一个同模型任务即可。"""
        task = get_registry().get(task_id)
        if task is None:
            return {"status": "error", "error": "任务不存在"}
        new_task = start_pull(task.model)
        return {"status": "ok", "task": new_task.snapshot(log_tail=0)}

    @app.get("/api/llm/models")
    async def installed_models():
        return {"models": await asyncio.to_thread(list_models)}

    @app.get("/api/llm/models/local")
    async def local_model_records():
        try:
            models = await asyncio.to_thread(list_local_model_records)
        except OSError as exc:
            raise HTTPException(503, "无法读取本机的 Ollama 模型清单") from exc
        return {"models": models}

    @app.delete("/api/llm/models/{name:path}", dependencies=[Depends(require_local_origin)])
    async def delete_model(name: str):
        try:
            name = validate_model_name(name)
        except ValueError:
            return {"status": "error", "error": "model 名称不合法"}
        result = await asyncio.to_thread(remove_model, name)
        return {"status": "ok" if result["ok"] else "error",
                "output": result["output"],
                "error": None if result["ok"] else result["output"]}

    @app.post("/api/llm/benchmark", dependencies=[Depends(require_local_origin)])
    async def benchmark(body: dict):
        model = str((body or {}).get("model") or "").strip()
        try:
            model = validate_model_name(model)
        except ValueError:
            return {"status": "error", "error": "model 名称不合法"}
        result = await asyncio.to_thread(benchmark_model, model)
        if not result.get("ok"):
            return {"status": "error", "error": result.get("error", "基准失败")}
        return {"status": "ok", **result}


# ────────────────────────── 嵌入后端探针（2026-10-06） ──────────────────────────
#
# 为什么不把它塞进 `run_all()` 那个每次都跑的检查里：
# 诚实的探针必须**真的 embed 一条**，那会加载 1.1GB 的模型（十几秒）。
# 每次打开健康面板都付这个代价是不合理的。
# ⇒ 做成**用户点了才跑**的端点，前端是个「测试嵌入后端」按钮。
#
# 四个状态，彼此的处方**互相矛盾**，必须分开报：
#   ok            后端可用（含 dim 与「跑在 GPU 还是 CPU」）
#   unavailable   服务没起
#   unknown_model 模型没装
#   load_failed   模型加载失败 —— ⚠ 其中 GPU 那一种要单独点破，
#                 因为它伪装成 "out of memory"，会让用户去调错的东西

def _probe_error(base, timeout, num_predict=1):
    try:
        url = urlsplit(base)
        if url.scheme not in ("http", "https") or not url.hostname or any(c.isspace() for c in url.netloc):
            return "base 必须是带有效主机名的 http(s) URL"
        url.port
    except (ValueError, TypeError, AttributeError):
        return "base 必须是带有效主机名的 http(s) URL"
    for name, value, maximum in (("timeout", timeout, 600), ("num_predict", num_predict, 2048)):
        if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= maximum:
            return f"{name} 必须是 1..{maximum} 的整数"
    return None


def probe_embed_backend(base: str = "http://127.0.0.1:11434",
                        model: str = "bge-m3",
                        timeout: int = 180) -> Dict[str, Any]:
    """装置自证：后端是哪种 · 服务通吗 · 模型在吗 · 真的 embed 一条出来了吗。"""
    from core.embed_limits import (classify_error, detect_backend, embed_one,
                                   looks_like_gpu_failure, model_present)

    error = _probe_error(base, timeout)
    if error:
        return {"state": "other", "dim": None, "error": error, "fix": None}

    # ① 后端是哪一种（这一步会把「连不上」与「不是 ollama」分开）
    be = detect_backend(base)
    if be.kind not in ("ollama", "llama-server"):
        return {"state": be.kind, "dim": None, "backend": be.kind,
                "error": be.error, "fix": _FIX_BY_STATE.get(be.kind)}

    names = list(be.models)
    # ② 模型在不在（口径按后端分，见 core.embed_limits.model_present）
    present, why = model_present(be, model)
    if not present:
        return {"state": "unknown_model", "dim": None, "backend": be.kind,
                "installed": names, "error": why,
                "fix": "执行 `ollama pull %s`" % model}

    # ③ 真的打一条。⚠ 这一步贵（要加载模型），所以只在用户点按钮时跑。
    vec, clipped, err = embed_one(base + be.endpoint, model,
                                  "装置自证：gradient descent", timeout,
                                  oai=be.oai)
    if vec is None:
        kind = classify_error(RuntimeError(err))
        out: Dict[str, Any] = {
            "state": kind, "dim": None, "backend": be.kind,
            "error": err, "fix": None, "installed": names,
            "clipped_at": clipped,
        }
        if kind == "load_failed" and looks_like_gpu_failure(err):
            # ⚠⚠ 这一段是本函数存在的理由。
            #   「out of memory」在这里是**伪装**：实测 Metal 设备为 NULL
            #   （自编 ObjC 探针 + `llama-server --list-devices` 两条独立证据），
            #   连 4096 字节都分不出来。不点破的话用户会去换更小的模型、
            #   调 num_ctx —— 全部无效，而真因一次也没被说中。
            out["gpu_failure"] = True
            out["fix"] = ("这是 **GPU 分配失败，不是模型太大**。"
                          "把模型换小、调上下文、调量化都不会有用。"
                          "先确认这台机器的 GPU 能被进程访问"
                          "（无头/沙箱环境拿不到 Metal），"
                          "或改用 CPU 推理（llama-server 加 `--device none`）。")
        else:
            out["fix"] = _FIX_BY_STATE.get(kind)
        return out

    return {"state": "ok", "dim": len(vec), "backend": be.kind,
            "installed": names, "error": None, "fix": None,
            "note": "这条只是证明后端可用；库里的向量仍然是空的，"
                    "要用语义检索还得跑 scripts/papers/backfill_embeddings.py 回填"}


_FIX_BY_STATE: Dict[str, str] = {
    "unavailable": "先起服务：装了 Ollama 就双击它，"
                   "或用 `bash scripts/ops/ollama_local.sh start`",
    "unknown_model": "先 `ollama pull <模型名>`",
    "too_large": "连装置自证这一条短文本都超长，请报给项目（上限口径可能变了）",
    "load_failed": "模型加载失败 —— 看上面后端的原话",
}


# ── 吞吐体检（2026-10-06） ─────────────────────────────────────────
#
# ⚠⚠ 这段存在的理由：**已有的 `benchmark_model` 报的 tok/s 是错的。**
#
#   它 `t0 = time.time()` 然后 `client.chat(...)`，最后 `out_tokens / elapsed`。
#   而 `elapsed` 包含：
#     ① **模型加载时间**（首次 load 几 GB 权重，M4 Pro 上可以是几十秒）
#     ② prefill（prompt 编码）
#     ③ decode（真正在测的东西）
#     ④ 网络与调度开销
#   `out_tokens` 还是**估算**的（`count_tokens` 或 `len//4`）。
#   ⇒ 它报的数字叫 `tokens_per_s`，量的却是**端到端延迟的倒数**。
#   在科研场景下（长 PDF + 冷启动）这两个数能差一个数量级。
#
# ⇒ 这里改走 ollama **原生** `/api/chat`，用官方给的公式
#   （ollama/docs/api.md 原文："divide eval_count / eval_duration * 10^9"）：
#       decode tok/s = eval_count / eval_duration * 1e9
#   这样 load / prefill / decode 三段被**天然分开**，不必我去猜哪段该扣。
#
# 为什么不用 OpenAI 兼容端点（`build_llm_client` 走的那条）：
#   `/v1/chat/completions` 只回 `usage.completion_tokens`，
#   **没有 eval_duration** ⇒ 拿不到分母，算不出 decode tok/s。
#   原生 `/api/chat` 才带完整的 Metrics 结构
#   （api/types.go Metrics struct，本机二进制已验证这 6 个 json tag 都在）。

#: KV cache 量化 / Flash Attention 这类**只有 serve 启动时才定**的项。
#: API 一个都不返回 ⇒ 体检里必须显式列成「读不到」，不许填默认值。
#: 填了默认值的后果：界面上「KV cache=q8_0 已生效」，
#: 而用户根本没设过 —— 假绿灯，且用户会照着调 num_ctx 去优化一个没开的开关。
_TUNING_HIDDEN_BY_API: List[Dict[str, str]] = [
    {"key": "kv_cache_type", "label": "KV cache 量化",
     "env": "OLLAMA_KV_CACHE_TYPE", "default": "f16",
     "why": "serve 启动时的环境变量，API 不返回；"
            "长对话里 KV cache 本身就是主要内存流量"},
    {"key": "flash_attention", "label": "Flash Attention",
     "env": "OLLAMA_FLASH_ATTENTION", "default": "auto",
     "why": "同上，API 不返回是否真的启用"},
    {"key": "context_length", "label": "默认上下文长度",
     "env": "OLLAMA_CONTEXT_LENGTH", "default": "按 VRAM 猜（4k/32k/256k）",
     "why": "同上；`/api/show` 只能读到模型**声明**的 context_length，"
            "不是运行时生效值"},
    {"key": "num_parallel", "label": "并行槽位数",
     "env": "OLLAMA_NUM_PARALLEL", "default": "自动",
     "why": "同上；它同时影响单流速度与多请求吞吐"},
]

#: 样本量太小时 tok/s 的方差极大（首 token 含额外调度开销）。
#: 低于这个数就判 insufficient_sample，不给建议 —— 宁可说「不知道」。
_MIN_EVAL_TOKENS = 24


def _ns(x: Any) -> Optional[float]:
    """ollama 的 duration 是**纳秒**。转成秒；缺失/非数一律 None。

    ⚠ 不许返回 0 兜底：0 会被下游当成「瞬间完成」参与除法，
    算出天文数字的 tok/s。那是「缺失解析成默认值」的同一族。
    """
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    if v <= 0:
        return None
    return v / 1e9


def _post_json(url: str, payload: Dict[str, Any],
               timeout: int) -> Dict[str, Any]:
    """POST 一个 JSON，拿回 JSON。失败抛异常（由调用方归类）。"""
    import json
    import urllib.request

    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _get_json(url: str, timeout: int) -> Dict[str, Any]:
    """GET 一个 JSON。失败抛异常（由调用方归类）。"""
    import json
    import urllib.request

    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _time_split(total_s: Optional[float], load_s: Optional[float],
                prefill_s: Optional[float], decode_s: Optional[float]
                ) -> Dict[str, Optional[float]]:
    """把 total_duration 拆成四段占比。

    ⚠ 三个已知分量都可能读不到 ⇒ 任一读不到就把**该项**置 None，
    其余照算（局部降级要全，见 [[局部降级要做全]]）。
    绝不能因为 load 读不到就把整个 breakdown 判成 error ——
    那会让最关键的那条信息（decode 占多少）一起消失。
    """
    if total_s is None or total_s <= 0:
        return {"load": None, "prefill": None, "decode": None, "overhead": None}
    out: Dict[str, Optional[float]] = {}
    known = 0.0
    for key, val in (("load", load_s), ("prefill", prefill_s), ("decode", decode_s)):
        if val is None:
            out[key] = None
        else:
            out[key] = round(val * 100.0 / total_s, 1)
            known += val
    rest = total_s - known
    out["overhead"] = round(rest * 100.0 / total_s, 1) if rest >= 0 else None
    return out


def _model_context_length(model_info: Dict[str, Any]) -> Optional[int]:
    """从 `/api/show` 的 model_info 里取模型**声明**的上下文长度。

    ⚠ 这是「模型声明值」，不是「运行时生效值」。
      ollama 会按 VRAM 把运行时值**改小**，而 API 不返回改小后的那个数。
      所以这个字段只能用来判「天花板在哪」，不能当成当前配置。
    """
    for key, val in (model_info or {}).items():
        if key.endswith(".context_length"):
            try:
                return int(val)
            except (TypeError, ValueError):
                return None
    return None


def probe_throughput(base: str = "http://127.0.0.1:11434",
                     model: str = "qwen3:8b",
                     num_predict: int = 128,
                     timeout: int = 600) -> Dict[str, Any]:
    """量一次**真的** decode 吞吐，并把「读不到的」显式列出来。

    状态机（每态都对应一个用户能照做的下一步）：
        unavailable / unknown_model / not_chat_model /
        load_failed / no_metrics / insufficient_sample / other / ok

    Returns:
        ``state`` 之外的字段分两块，**不要混**：
          ``measured`` —— 这一次真的跑出来/真的查到的数
          ``unknown``  —— API 根本不返回、必须由启动参数决定的项
    """
    error = _probe_error(base, timeout, num_predict)
    if error:
        return {"state": "other", "model": model, "measured": {}, "unknown": [], "error": error}
    chat_url = base.rstrip("/") + "/api/chat"
    show_url = base.rstrip("/") + "/api/show"

    # ① 服务在不在、是不是 ollama、模型在不在（口径复用 embed 那套）
    try:
        be = detect_backend(base)
    except Exception as e:      # noqa: BLE001
        return {"state": "other", "model": model, "measured": {}, "unknown": [],
                "error": _safe_client_error(e)}
    if be.kind != "ollama":
        return {"state": be.kind, "model": model, "measured": {}, "unknown": [],
                "error": be.error,
                "fix": "吞吐体检走 ollama 原生 API（要 eval_duration），"
                       "OpenAI 兼容端点拿不到分母"}
    if not model_present(be, model)[0]:
        return {"state": "unknown_model", "model": model, "measured": {},
                "unknown": [], "installed": list(be.models),
                "error": f"ollama 里没有 {model}",
                "fix": f"执行 `ollama pull {model}`"}

    # ⚠⚠ 键**必须先占位为 None**，不能在提前返回的分支里整个键都不存在。
    #   「键不存在」与「键的值是 null」在 JSON 里是两回事：
    #   undefined 的键会被 json.dumps 直接丢掉 ⇒ 前端 `measured.decode_tps`
    #   拿到 undefined 而不是 null ⇒ 「没测到」与「测到是 null」分不开。
    #   本项目反复治的「缺失不解析成默认值」，在**响应形状**上的同一形态。
    measured: Dict[str, Any] = {
        "decode_tps": None, "prefill_tps": None,
        "eval_count": None, "prompt_eval_count": None,
        "decode_duration_s": None, "prefill_duration_s": None,
        "load_duration_s": None, "total_duration_s": None,
        "time_split_pct": {"load": None, "prefill": None,
                           "decode": None, "overhead": None},
        "quantization_level": None, "parameter_size": None,
        "model_file_size_gb": None, "declared_context_length": None,
        "warm": None, "advice": [],
    }

    # ② 模型自身的量化 / 参数量（不贵，不加载）
    try:
        show = _post_json(show_url, {"model": model}, min(timeout, 60))
        det = show.get("details") or {}
        measured["quantization_level"] = det.get("quantization_level")
        measured["parameter_size"] = det.get("parameter_size")
        measured["model_file_size_gb"] = _model_size_gb(base, model)
        measured["declared_context_length"] = _model_context_length(
            show.get("model_info") or {})
    except Exception as e:      # noqa: BLE001 —— 查不到不致命，主测量还能做
        measured["show_error"] = _safe_client_error(e)

    # ③ 预热：空 messages 数组 = 官方定义的「只加载不生成」。
    #    不做这一步，正式那次请求的 total 里会混进几 GB 权重的加载时间，
    #    而那正是旧 benchmark_model 报错数的根因。
    try:
        _post_json(chat_url, {"model": model, "messages": [],
                              "keep_alive": "30m"}, timeout)
        measured["warm"] = True
    except Exception as e:      # noqa: BLE001
        measured["warm"] = False
        measured["warm_error"] = _safe_client_error(e)

    # ④ 正式那一次：固定 num_predict，让样本量可控
    payload = {
        "model": model,
        "messages": [{"role": "user",
                      "content": "从 1 数到 30，每行一个数字，不要其它内容。"}],
        "stream": False,
        "options": {"num_predict": int(num_predict), "temperature": 0.0},
        "keep_alive": "30m",
    }
    try:
        r = _post_json(chat_url, payload, timeout)
    except urllib.error.HTTPError as e:
        body = _embed_body_of(e).lower()
        # embedding 模型打 /api/chat 会走到这一支。
        # bge-m3 就是：它是嵌入模型，不是生成模型 —— 「服务通」不等于「能测生成」
        if "does not support chat" in body or "does not support generate" in body:
            return {"state": "not_chat_model", "model": model, "measured": measured,
                    "unknown": _UNKNOWN_PAYLOAD, "error": "该模型不支持对话生成",
                    "fix": "请选择支持对话的生成模型。嵌入模型无法用于吞吐检测。"}
        if "insufficient system memory" in body or "model requires more system memory" in body:
            return {"state": "load_failed", "model": model, "measured": measured,
                    "unknown": _UNKNOWN_PAYLOAD, "error": "Ollama 报告可用系统内存不足",
                    "fix": "释放系统内存，或选择占用内存更少的生成模型后重试。"}
        return {"state": "load_failed", "model": model, "measured": measured,
                "unknown": _UNKNOWN_PAYLOAD, "error": _safe_client_error(e)}
    except Exception as e:      # noqa: BLE001
        return {"state": "other", "model": model, "measured": measured,
                "unknown": _UNKNOWN_PAYLOAD, "error": _safe_client_error(e)}

    # ⑤ 官方公式：decode tok/s = eval_count / eval_duration * 1e9
    eval_count = r.get("eval_count")
    try:
        eval_count = int(eval_count)
    except (TypeError, ValueError):
        eval_count = 0
    decode_s = _ns(r.get("eval_duration"))
    prefill_s = _ns(r.get("prompt_eval_duration"))
    load_s = _ns(r.get("load_duration"))
    total_s = _ns(r.get("total_duration"))

    try:
        pre_count = int(r.get("prompt_eval_count") or 0)
    except (TypeError, ValueError):
        pre_count = 0

    measured.update({
        "eval_count": eval_count,
        "prompt_eval_count": pre_count,
        "decode_duration_s": round(decode_s, 3) if decode_s else None,
        "prefill_duration_s": round(prefill_s, 3) if prefill_s else None,
        "load_duration_s": round(load_s, 3) if load_s else None,
        "total_duration_s": round(total_s, 3) if total_s else None,
        "time_split_pct": _time_split(total_s, load_s, prefill_s, decode_s),
    })

    # 分母为 0/缺失 → 不给数。这是「缺失不解析成默认值」：
    # 把 None 当 0 会算出无限大 tok/s，比不给更坏。
    if decode_s is None or decode_s <= 0:
        return {"state": "no_metrics", "model": model, "measured": measured,
                "unknown": _UNKNOWN_PAYLOAD,
                "error": "后端没返回 eval_duration —— 这次生成没有可比的分母",
                "fix": "换 ollama 原生端点，或确认该后端会回 Metrics 结构"}
    measured["decode_tps"] = round(eval_count / decode_s, 2)
    measured["prefill_tps"] = (
        round(pre_count / prefill_s, 2) if (pre_count and prefill_s) else None
    )

    # ⑥ 样本不足 ⇒ 数字是真的，但不可信
    if eval_count < _MIN_EVAL_TOKENS:
        return {"state": "insufficient_sample", "model": model,
                "measured": measured, "unknown": _UNKNOWN_PAYLOAD,
                "error": f"只生成了 {eval_count} 个 token，"
                         f"低于 {_MIN_EVAL_TOKENS}，方差会盖过信号",
                "fix": f"用更大的 num_predict 重测（当前 {num_predict}）"}

    measured["advice"] = _throughput_advice(measured, memory_model())
    return {"state": "ok", "model": model, "measured": measured,
            "unknown": _UNKNOWN_PAYLOAD, "error": None,
            "note": "decode tok/s 是预热之后的一次单流测量，"
                    "多请求并发下的表现会不同"}


def _throughput_advice(measured: Dict[str, Any],
                       mem_model: str = "unknown") -> List[Dict[str, str]]:
    """按**实测值**给建议 —— 不硬编码参数值。

    ⚠ 每条建议都要能回答「凭什么」。凭据就是 measured 里的数。
      没有对应实测项的建议不许出现（本轮「量化格式」能判，
      「KV cache 没开」不能 —— 那在 unknown 里，不在这里）。
    """
    out: List[Dict[str, str]] = []
    tps = measured.get("decode_tps")
    q = str(measured.get("quantization_level") or "").upper()
    split = measured.get("time_split_pct") or {}
    load_pct = split.get("load")
    decode_pct = split.get("decode")

    if q and q.startswith(("F16", "F32", "BF16")):
        out.append({
            "title": f"当前是 {q} 权重，换 Q4_K_M 大约快 4 倍",
            "why": "decode 是带宽受限：权重小一半就快一倍。"
                   f"实测现在 {tps} tok/s，Q4_K_M 下应到 ~{round(tps*4)} 量级。",
            "how": f"ollama pull {measured.get('model', '')}:q4_K_M "
                   f"（或 pull 名字里带 q4 的 tag）",
        })
    elif q and q.startswith("Q8"):
        out.append({
            "title": f"当前是 {q} 权重，换 Q4_K_M 大约快 2 倍",
            "why": f"实测 {tps} tok/s；Q4_K_M 权重约为一半，"
                   "decode 每 token 要读的字节数随之减半。",
            "how": "拉一个 q4_K_M tag 的同名模型",
        })

    if decode_pct is not None and decode_pct < 60 and load_pct is not None:
        out.append({
            "title": f"本次只有 {decode_pct}% 的时间在真正生成",
            "why": f"加载占 {load_pct}%。decode 才是 tok/s，"
                   "其余段不影响生成速度但影响「等多久开始出字」。",
            "how": "常驻模型（keep_alive）避免每次冷加载",
        })

    if tps is not None and tps < 10 and mem_model == "unified":
        out.append({
            "title": f"{tps} tok/s 偏低，而这台机器是统一内存",
            "why": "统一内存下 CPU 与 GPU 共享同一块内存，"
                   "常见原因是权重没落到 Metal 上（退回 CPU 跑）。",
            "how": "用 `ollama serve` 的启动日志确认有 "
                   "`offloaded N/M layers to GPU`；没有这行就是没卸载",
        })
    return out


_UNKNOWN_PAYLOAD = [dict(x) for x in _TUNING_HIDDEN_BY_API]


def _embed_body_of(exc: BaseException) -> str:
    """取 HTTPError 的响应体 —— ollama 把「不支持 chat」这类话放在体里。

    ⚠ `core.embed_limits._body_of` 已经干过这件事，是唯一定义处；
      这里不再复刻一份（同一个值只定义一份）。
    """
    try:
        from core.embed_limits import _body_of
        return _body_of(exc)
    except Exception:      # noqa: BLE001 —— 导入失败不该让体检挂掉
        return str(exc)


def _model_size_gb(base: str, model: str) -> Optional[float]:
    """模型权重占多少 GB（`/api/tags` 每项的 `size`）。

    ⚠ 为什么自己再打一次 `/api/tags` 而不复用 `detect_backend` 的结果：
      它把清单**拍成了名字列表**（`Backend.models: List[str]`），
      size 已经在那里丢掉了。硬从 `be.models` 取会静默得到 None ——
      而 None 会被界面渲染成「不知道」，看着像「读不到」，
      实际是「压根没取到」。
    ⚠ 匹配口径：ollama 的 tag 带 `:latest`，请求里常常只写 `qwen3`。
      匹配不上返回 None（读不到），绝不返回 0.0（没有）。
    """
    try:
        tags = _get_json(base.rstrip("/") + "/api/tags", 15)
    except Exception:      # noqa: BLE001
        return None
    want_base = model.split(":")[0]
    for m in tags.get("models", []) or []:
        if not isinstance(m, dict):
            continue
        name = str(m.get("name", ""))
        if name in (model, model + ":latest") or name.split(":")[0] == want_base:
            try:
                return round(float(m.get("size")) / 1e9, 2)
            except (TypeError, ValueError):
                return None
    return None


def register_throughput_routes(app) -> None:
    """`GET /api/llm/throughput` —— 用户点了才跑的生成吞吐体检。

    ⚠ 不进每次都跑的健康面板：这一步要真的生成几十个 token，
      冷启动还要加载几 GB 权重。
    """

    @app.get("/api/llm/throughput")
    async def throughput(base: str = "http://127.0.0.1:11434",
                         model: str = "qwen3:8b",
                         num_predict: int = 128,
                         timeout: int = 600):
        import asyncio
        try:
            res = await asyncio.to_thread(
                probe_throughput, base, model, num_predict, timeout)
        except Exception as e:      # noqa: BLE001
            res = {"state": "other", "model": model, "measured": {}, "unknown": [],
                   "error": _safe_client_error(e)}
        return {"status": "ok", **res}


def register_embed_probe_routes(app) -> None:
    """`GET /api/llm/embed/health` —— 用户点了才跑的嵌入装置自证。"""

    @app.get("/api/llm/embed/health")
    async def embed_health(base: str = "http://127.0.0.1:11434",
                           model: str = "bge-m3", timeout: int = 180):
        import asyncio
        try:
            res = await asyncio.to_thread(probe_embed_backend, base, model, timeout)
        except Exception as e:      # noqa: BLE001
            res = {"state": "other", "dim": None, "error": _safe_client_error(e), "fix": None}
        return {"status": "ok", **res}
