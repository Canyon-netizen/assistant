"""sandbox.runner — 进程级沙箱执行。

安全边界（对齐 G 阶段合规与 F 阶段插件沙箱需求）：
1. 独立子进程执行（崩溃/死循环不拖垮主进程）
2. 超时强杀
3. POSIX 平台加 rlimit：CPU 秒数 / 地址空间 / 单文件大小 / 禁用 fork 炸弹
4. 工作目录限定在 cwd 参数（默认临时目录）
注意：这是"防误伤"级别的隔离，不是"防恶意逃脱"的容器级隔离；
插件市场（F2）的不可信代码需要更强隔离（后续接 firejail/容器）。
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


@dataclass
class SandboxResult:
    ok: bool
    stdout: str
    stderr: str
    elapsed_ms: int
    exit_code: int
    truncated: bool = False

    def as_dict(self) -> dict:
        return {"ok": self.ok, "stdout": self.stdout, "stderr": self.stderr,
                "elapsed_ms": self.elapsed_ms, "exit_code": self.exit_code,
                "truncated": self.truncated}


MAX_OUTPUT = 100_000        # 输出截断上限（字符）


def _limit_resources(cpu_sec: int, mem_mb: int, fsize_mb: int):
    """子进程 preexec：POSIX rlimit（Windows 下为 no-op）。

    每个 limit 独立 try：macOS 的 RLIMIT_AS 硬上限偏低会拒绝设置，
    单点失败不应拖垮整个沙箱（best-effort）。
    """
    if os.name != "posix":
        return None

    def _set():
        import resource
        def _try(name, soft, hard=None):
            try:
                resource.setrlimit(getattr(resource, name),
                                   (soft, hard if hard is not None else soft))
            except (ValueError, OSError):
                pass
        _try("RLIMIT_CPU", cpu_sec, cpu_sec + 2)
        mem = mem_mb * 1024 * 1024
        _try("RLIMIT_AS", mem)                       # macOS 可能拒绝 → 跳过
        _try("RLIMIT_FSIZE", fsize_mb * 1024 * 1024)
        _try("RLIMIT_NPROC", 64)                     # 防 fork 炸弹
    return _set


def run_python(code: str, timeout: float = 10.0, mem_mb: int = 1024,
               fsize_mb: int = 100, cwd: Optional[str] = None) -> SandboxResult:
    """在沙箱子进程中执行 Python 代码。"""
    workdir = cwd or tempfile.mkdtemp(prefix="sandbox_")
    Path(workdir).mkdir(parents=True, exist_ok=True)
    script = Path(workdir) / "_sandbox_main.py"
    script.write_text(code, encoding="utf-8")

    t0 = time.time()
    try:
        proc = subprocess.run(
            [sys.executable, "-I", str(script)],      # -I = isolated 模式（不读用户 site/env）
            capture_output=True, text=True,
            timeout=timeout, cwd=workdir,
            preexec_fn=_limit_resources(int(timeout), mem_mb, fsize_mb),
            env={"PATH": os.environ.get("PATH", ""), "LANG": "zh_CN.UTF-8"},
        )
        elapsed = int((time.time() - t0) * 1000)
        out, err = proc.stdout, proc.stderr
        truncated = len(out) > MAX_OUTPUT or len(err) > MAX_OUTPUT
        return SandboxResult(
            ok=(proc.returncode == 0),
            stdout=out[:MAX_OUTPUT], stderr=err[:MAX_OUTPUT],
            elapsed_ms=elapsed, exit_code=proc.returncode,
            truncated=truncated)
    except subprocess.TimeoutExpired as e:
        elapsed = int((time.time() - t0) * 1000)
        partial = (e.stdout or b"")
        if isinstance(partial, bytes):
            partial = partial.decode("utf-8", "replace")
        return SandboxResult(ok=False, stdout=partial[:MAX_OUTPUT],
                             stderr="执行超时（%.0fs）已强制终止" % timeout,
                             elapsed_ms=elapsed, exit_code=-9)
    except Exception as e:
        return SandboxResult(ok=False, stdout="",
                             stderr="%s: %s" % (type(e).__name__, e),
                             elapsed_ms=int((time.time() - t0) * 1000),
                             exit_code=-1)
