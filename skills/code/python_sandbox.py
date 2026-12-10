"""python_sandbox skill — 在子进程中执行 Python 代码。

v1.1.0: AST import 静态预检。
v1.2.0: 子进程运行时守卫（sys.addaudithook + 内建函数净化）。
v1.3.0: 内核级资源限额（RLIMIT_CPU / RLIMIT_AS）。
"""
from __future__ import annotations

import ast
import json
import os
import signal
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SKILL_NAME = "python_sandbox"
SKILL_VERSION = "1.4.0"

# 硬拒绝：提供文件系统 / 进程 / 网络 / 解释器内省能力，白名单也拦不住
DENIED_IMPORTS = frozenset({
    "os", "sys", "subprocess", "socket", "ctypes", "shutil", "pathlib", "importlib",
    "pty", "signal", "multiprocessing", "threading", "urllib", "http", "ftplib",
    "pickle", "marshal", "builtins", "gc", "resource", "tempfile", "platform",
    "sqlite3", "webbrowser", "site",
})

# 默认放行：纯计算 + 科研常用
# time 也在内：只提供计时/睡眠，无文件、网络、进程能力，而"跑多久"由
# 父进程的 wall timeout 与 RLIMIT_CPU 兜底（sleep 不消耗 CPU，因此两者互补）。
SAFE_IMPORTS = frozenset({
    "math", "statistics", "random", "json", "re", "itertools", "functools",
    "collections", "decimal", "fractions", "datetime", "time", "typing", "dataclasses",
    "numpy", "pandas", "matplotlib", "scipy", "sympy", "sklearn",
})


def scan_imports(code: str, allow: List[str] | None = None) -> List[Dict[str, Any]]:
    """AST 静态扫描 import 语句，返回违规项列表（空列表 = 通过）。"""
    allow_set = SAFE_IMPORTS | {a.split(".")[0] for a in (allow or [])}
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        return [{"module": None, "lineno": e.lineno, "reason": f"SyntaxError: {e.msg}"}]

    violations: List[Dict[str, Any]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level > 0:
                violations.append({
                    "module": f"<relative level={node.level}>",
                    "lineno": node.lineno,
                    "reason": "relative imports are not supported in the sandbox",
                })
                continue
            modules = [node.module or ""]
        else:
            continue
        for mod in modules:
            top = mod.split(".")[0]
            if not top:
                continue
            if top in DENIED_IMPORTS:
                violations.append({
                    "module": mod, "lineno": node.lineno,
                    "reason": f"'{top}' is on the hard deny list",
                })
            elif top not in allow_set:
                violations.append({
                    "module": mod, "lineno": node.lineno,
                    "reason": f"'{top}' is not allow-listed; pass allow_imports to permit it",
                })
    return violations


def _truncate(text: str, limit: int, label: str) -> Tuple[str, bool]:
    """超长输出保留头 60% + 尾 40%，中间折叠成一行标记。

    保留尾部很重要：Traceback 和最终结果都在末尾，只留头部会把报错信息全丢。
    按字符数而非字节数截断：目的只是控制回传给 LLM 的上下文体积，而按字节切
    会在多字节字符中间断开。
    """
    if limit <= 0 or len(text) <= limit:
        return text, False
    head, tail = int(limit * 0.6), int(limit * 0.4)
    omitted = len(text) - head - tail
    folded = (
        f"{text[:head]}\n"
        f"... [{label} truncated: {omitted} of {len(text)} chars omitted] ...\n"
        f"{text[-tail:]}"
    )
    return folded, True


# 顶层 error 文本的字符上限：engine 只关心"有没有错误信号"，
# 但错误要能直接给人 / LLM 看，几百字符足够。
_ERROR_TEXT_LIMIT = 400


def _failure_error(stderr: str, returncode: int) -> str:
    """失败时补的顶层 error 文本。

    工作流引擎的三态判定只看返回 dict 顶层 _ERROR_KEYS 里的键，
    `success` 被 _META_KEYS 显式排除、**根本不算错误信号**。
    于是只写 `success=False` 的失败分支（子进程非零退出 / 策略拦截 /
    超时 / 内存超限）在引擎眼里是干净的成功，全绿但零产出。
    这里把 stderr 尾部提成 error —— Traceback、"[sandbox] timeout"、
    "sandbox memory limit exceeded" 都落在尾部 —— stderr 空时退回 returncode。

    只在失败路径加这个键：成功时的返回形状保持逐字节不变。
    """
    tail = (stderr or "").strip()
    if not tail:
        return f"returncode={returncode}"
    if len(tail) > _ERROR_TEXT_LIMIT:
        tail = "..." + tail[-_ERROR_TEXT_LIMIT:]
    return tail


def _run_limited(
    cmd: List[str],
    timeout: int,
    env: Optional[Dict[str, str]],
    max_output_bytes: int,
) -> Dict[str, Any]:
    """Popen + 独立会话执行：超时杀掉整个进程组，输出按预算截断。

    start_new_session=True 让子进程成为新进程组组长，killpg 因而能连带杀掉
    它 fork 出的孙进程（multiprocessing 池、matplotlib 字体缓存等）。
    注意：start_new_session 是 POSIX 专有参数，本 skill 只支持 macOS / Linux。
    """
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
        start_new_session=True,
    )
    timed_out = False
    killed_group = False
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            killed_group = True
        except (ProcessLookupError, PermissionError):
            # 进程可能在 TimeoutExpired 抛出后、SIGKILL 发出前自己退出了（正常竞态）
            proc.kill()
        # 必须再 communicate 一次：回收管道残留输出并避免僵尸进程
        stdout, stderr = proc.communicate()
        stderr = (stderr or "") + f"\n[sandbox] timeout after {timeout}s; process group killed"
    else:
        # 进程在 timeout 内退出，但 returncode < 0 表示被信号杀（常见：SIGXCPU=-24
        # 是 RLIMIT_CPU 触发，SIGKILL=-9 是 watchdog 触发）。这些"因为资源不够"
        # 退出和 TimeoutExpired 同质——标记为 timed_out 让上层感知。
        if proc.returncode < 0:
            timed_out = True
            # returncode < 0 时进程已被信号杀（不一定是我们发的 SIGKILL）；
            # 仍视为"进程组被 kill"，便于上层做兜底判断
            killed_group = True
            # SIGXCU 杀子进程时，text=True 的 TextIOWrapper 可能因 EOF 竞争丢
            # 掉部分缓冲数据。直接用 os.read 在 fd 上排空，绕过 TextIOWrapper。
            try:
                if proc.stdout is not None:
                    fd = proc.stdout.fileno()
                    chunks = []
                    while True:
                        try:
                            data = os.read(fd, 4096)
                        except OSError:
                            break
                        if not data:
                            break
                        chunks.append(data)
                    drained_stdout = b"".join(chunks).decode("utf-8", errors="replace")
                    if len(drained_stdout) > len(stdout or ""):
                        stdout = drained_stdout
            except (OSError, ValueError):
                pass
            stderr = (stderr or "") + f"\n[sandbox] timeout after {timeout}s; killed by signal {-proc.returncode}"

    out, out_cut = _truncate(stdout or "", max_output_bytes, "stdout")
    err, err_cut = _truncate(stderr or "", max_output_bytes, "stderr")
    return {
        "stdout": out,
        "stderr": err,
        "returncode": -1 if timed_out else proc.returncode,
        "timed_out": timed_out,
        "truncated": {"stdout": out_cut, "stderr": err_cut},
        "killed_process_group": killed_group,
    }


def run(
    code: str,
    timeout: int = 30,
    dependencies: list[str] | None = None,
    allow_imports: list[str] | None = None,
    block_unsafe: bool = True,
    runtime_guard: bool = True,
    strict_builtins: bool = False,
    max_memory_mb: int = 512,
    cpu_seconds: int | None = None,
    max_output_bytes: int = 200000,
) -> Dict[str, Any]:
    """执行 Python 代码。

    Args:
        code: Python 代码字符串
        timeout: 挂钟超时秒数（默认 30s，上限 60s）
        dependencies: 需要的 pip 包（仅记录，不自动安装）
        allow_imports: 额外的允许模块名（追加到默认白名单）
        block_unsafe: 是否拦截危险 import（默认 True）
        runtime_guard: 是否在子进程内安装审计钩子（默认 True）
        strict_builtins: 是否屏蔽 open/__import__（会影响 numpy/matplotlib）
        max_memory_mb: 子进程内存上限（RLIMIT_AS/DATA，默认 512MB）
        cpu_seconds: CPU 时间上限（RLIMIT_CPU），默认与 timeout 一致
        max_output_bytes: stdout / stderr 各自的字符预算，超出部分折叠
    """
    timeout = max(1, min(int(timeout), 60))
    max_memory_mb = max(32, min(int(max_memory_mb), 8192))
    cpu_seconds = max(1, min(int(cpu_seconds or timeout), 600))
    max_output_bytes = max(1024, min(int(max_output_bytes), 2_000_000))

    # AST 预检（在写磁盘之前拦截）
    violations = scan_imports(code, allow=allow_imports)
    if violations and block_unsafe:
        detail = "\n".join(
            f"  line {v['lineno']}: {v['module']} - {v['reason']}" for v in violations
        )
        stderr = f"Import blocked by python_sandbox policy:\n{detail}"
        return {
            "stdout": "",
            "stderr": stderr,
            "returncode": -2,
            "success": False,
            "error": _failure_error(stderr, -2),
            "timed_out": False,
            "truncated": {"stdout": False, "stderr": False},
            "killed_process_group": False,
            "violations": violations,
            "timeout_s": timeout,
            "max_output_bytes": max_output_bytes,
            "sandbox": "ast-import-guard",
        }

    # 写临时文件
    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".py", delete=False, encoding="utf-8"
    ) as f:
        f.write(code)
        tmp_path = f.name

    try:
        cmd: list[str]
        limits_json = json.dumps({"memory_mb": max_memory_mb, "cpu_seconds": cpu_seconds})
        if getattr(sys, "frozen", False):
            # 打包成 .app 后 sys.executable 是 app 自己的可执行文件，
            # `它 -c "用户代码"` 等于把用户代码当命令行参数喂给 GUI
            # → 会再弹一个窗口（甚至触发单实例锁把当前 app 顶掉）。
            # 这里明确降级：告诉用户这个能力只在源码态可用。
            #
            # ⚠ 顶层 `error` 不能少（2026-10-01 补）：这条分支只写
            #   `ok: False` + `degraded`，而工作流引擎的 _ERROR_KEYS 只认
            #   error/errors/write_error/warning/warnings —— 一个都没有
            #   就被判成**干净的成功**。`ok: False` 不是引擎认识的失败信号
            #   （`success` 才在 _META_KEYS 白名单里，ok 不在），
            #   布尔值本身也不算实质产出。
            #   这条正是**打包版 .app** 走的路径，源码态永远走不到。
            _frozen_msg = (
                "Python 沙箱在打包版 .app 里不可用："
                "它需要调用外部 python 解释器执行代码，而打包后没有独立解释器。\n"
                "如需运行，在项目源码目录执行 `python3 main.py --user \"...\"`。"
            )
            return {
                "ok": False,
                "stdout": "",
                "stderr": _frozen_msg,
                "error": _frozen_msg,
                "exit_code": -1,
                "blocked": [],
                "limits_applied": {},
                "memory_exceeded": False,
                "degraded": "sandbox_unavailable_frozen",
            }
        if runtime_guard:
            # 按文件加载守卫，避免在设置限额前导入整套科研技能。
            # 保留解释器的模块搜索路径，避免 skills/math 等遮蔽标准库。
            repo_dir = Path(__file__).resolve().parents[2]
            runtime = repo_dir / "skills" / "_sandbox_runtime.py"
            env = {
                **os.environ,
                "PYTHONPATH": str(repo_dir),
                "SANDBOX_LIMITS": limits_json,
            }
            strict_flag = "1" if strict_builtins else "0"
            cmd = [
                sys.executable,
                "-c",
                "import runpy, sys; runpy.run_path(sys.argv.pop(1), run_name='__main__')",
                str(runtime),
                tmp_path,
                strict_flag,
            ]
        else:
            env = None
            cmd = [sys.executable, tmp_path]

        limited = _run_limited(cmd, timeout=timeout, env=env, max_output_bytes=max_output_bytes)

        # 从 stderr 解析被拦截的事件与生效的限额
        blocked: list[str] = []
        applied_limits: Dict[str, Any] = {}
        memory_exceeded = False
        if runtime_guard and limited["stderr"]:
            for line in limited["stderr"].splitlines():
                if "sandbox blocked" in line:
                    blocked.append(line.strip())
                elif line.startswith("sandbox limits applied: "):
                    try:
                        applied_limits = json.loads(line.split(": ", 1)[1])
                    except (json.JSONDecodeError, IndexError):
                        pass
                elif line.startswith("sandbox memory limit exceeded"):
                    memory_exceeded = True

        guard_suffix = "+runtime-guard+rlimit" if runtime_guard else ""
        result = {
            "stdout": limited["stdout"],
            "stderr": limited["stderr"],
            "returncode": limited["returncode"],
            "success": (not limited["timed_out"]) and limited["returncode"] == 0,
            "timed_out": limited["timed_out"],
            "truncated": limited["truncated"],
            "killed_process_group": limited["killed_process_group"],
            "timeout_s": timeout,
            "max_output_bytes": max_output_bytes,
            "dependencies_requested": dependencies or [],
            "blocked_events": blocked,
            "applied_limits": applied_limits,
            "memory_exceeded": memory_exceeded,
            "sandbox": f"ast-import-guard{guard_suffix}+output-limit",
        }
        if not result["success"]:
            # returncode != 0（含 -1 超时 / -2 被信号杀 / 137 内存超限）就是
            # 失败铁证，必须有顶层 error 键，否则引擎判 ok（见 _failure_error）
            result["error"] = _failure_error(limited["stderr"], limited["returncode"])
        return result
    finally:
        Path(tmp_path).unlink(missing_ok=True)


# ────────────────────────── CLI ──────────────────────────


def main():
    import argparse
    import json

    ap = argparse.ArgumentParser(description=f"{SKILL_NAME} (v{SKILL_VERSION})")
    ap.add_argument("--code", required=True, help="Python 代码（字符串）")
    ap.add_argument("--timeout", type=int, default=30)
    ap.add_argument("--dependencies", nargs="+", default=None)
    ap.add_argument("--allow-imports", dest="allow_imports", nargs="+", default=None)
    ap.add_argument("--no-block-unsafe", dest="block_unsafe", action="store_false")
    ap.add_argument("--no-runtime-guard", dest="runtime_guard", action="store_false",
                    help="关闭子进程运行时守卫（仅本地调试用）")
    ap.add_argument("--strict-builtins", action="store_true",
                    help="屏蔽 open/__import__（会影响 numpy，仅纯数学场景）")
    ap.add_argument("--max-memory-mb", dest="max_memory_mb", type=int, default=512,
                    help="子进程内存上限 MB（默认 512）")
    ap.add_argument("--cpu-seconds", dest="cpu_seconds", type=int, default=None,
                    help="CPU 时间上限秒（默认与 timeout 一致）")
    ap.add_argument("--max-output-bytes", dest="max_output_bytes", type=int, default=200000,
                    help="stdout / stderr 各自的字符预算（超出折叠中间段）")
    args = ap.parse_args()
    result = run(
        code=args.code,
        timeout=args.timeout,
        dependencies=args.dependencies,
        allow_imports=args.allow_imports,
        block_unsafe=args.block_unsafe,
        runtime_guard=args.runtime_guard,
        strict_builtins=args.strict_builtins,
        max_memory_mb=args.max_memory_mb,
        cpu_seconds=args.cpu_seconds,
        max_output_bytes=args.max_output_bytes,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
