"""python_sandbox 子进程运行时守卫 —— 审计钩子 + 内建函数净化 + 资源限额。

由 python_sandbox.run() 在子进程内按文件路径执行，不导入 skills 包。
运行时守卫不与服务进程共享状态
（sys.addaudithook 注册后无法移除，绝不能装到 server 进程上）。

内建净化的设计约束（2026-09-20 实测于 CPython 3.9 / macOS）：
  - importlib 用 `exec` 执行每个纯 Python 模块的字节码，dataclasses 等
    stdlib 模块内部也用 `exec`/`eval`。无条件替换这两个 builtin 会让
    `import json` / `import threading` / `@dataclass` 全部失败。
  - 因此 eval/exec/compile 采用「调用方守卫」：直接调用方位于
    stdlib / site-packages / 冻结模块（<frozen importlib...>）时放行，
    其余（用户脚本、<string> 等）一律拒绝。
  - 同理，本模块内部的辅助代码必须使用模块级绑定的 _REAL_EXEC /
    _REAL_EVAL / _REAL_COMPILE，不要走 builtins。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from typing import Any, Dict, Tuple

try:
    import resource  # Unix only
except ImportError:  # pragma: no cover - Windows
    resource = None  # type: ignore[assignment]

# 审计钩子拦截的运行时事件
BLOCKED_EVENTS = frozenset({
    "os.system", "os.remove", "os.rename", "os.chdir", "os.putenv",
    "os.unlink", "os.rmdir",
    "subprocess.Popen", "subprocess.run",
    "socket.connect", "socket.bind",
    "ctypes.dlopen", "ctypes.dlsym",
    "shutil.rmtree", "shutil.move",
    "webbrowser.open",
    "ftplib.connect",
})
# 需要前缀匹配的事件（防止 "os.spawn*" 等变体）
BLOCKED_PREFIXES = (
    "os.exec", "os.spawn", "os.symlink", "os.link",
    "ctypes.", "socket.", "urllib.",
)
# 无条件屏蔽：沙箱里无意义且可能挂起/逃逸
UNCONDITIONAL_BANNED_BUILTINS = ("input", "help", "exit", "quit", "breakpoint")
# strict 模式额外屏蔽（会打断 import 机制与文件读取，仅纯数学场景）
STRICT_BANNED_BUILTINS = ("open", "__import__")

# 在模块加载时绑定原始内建，避免被 sanitize_builtins() 替换后自己也挂掉
_REAL_EXEC = exec
_REAL_EVAL = eval
_REAL_COMPILE = compile


def install_audit_hook(log=None):
    """注册审计钩子；命中危险事件时抛 PermissionError 终止用户代码。"""
    def _hook(event: str, args: tuple) -> None:
        if event in BLOCKED_EVENTS or event.startswith(BLOCKED_PREFIXES):
            msg = f"sandbox blocked runtime event: {event}"
            if log:
                log(msg)
            raise PermissionError(msg)

    sys.addaudithook(_hook)


def _internal_prefixes() -> Tuple[str, ...]:
    """可信内部代码的路径前缀：stdlib 与 site-packages。

    兼容 venv（os.__file__ 指向实际加载的 stdlib）与冻结 os
    （__file__ 不存在或形如 "<frozen os>" 时跳过）。
    """
    prefixes = []
    os_file = getattr(os, "__file__", None)
    if os_file and not os_file.startswith("<"):
        prefixes.append(os.path.dirname(os_file) + os.sep)
    for p in sys.path:
        if p.endswith(("site-packages", "dist-packages")):
            prefixes.append(p + os.sep)
    return tuple(prefixes)


def _make_blocked(name: str):
    def _blocked(*_args, **_kwargs):
        raise PermissionError(f"sandbox blocked builtin: {name}()")
    return _blocked


def _make_caller_guarded(name: str, real, prefixes: Tuple[str, ...]):
    """构造调用方守卫版内建：仅允许 stdlib / site-packages / 冻结模块调用。"""
    def _guarded(*args, **kwargs):
        try:
            caller_file = sys._getframe(1).f_code.co_filename or ""
        except ValueError:  # 极深调用栈
            caller_file = ""
        if caller_file.startswith("<frozen") or caller_file.startswith(prefixes):
            return real(*args, **kwargs)
        raise PermissionError(
            f"sandbox blocked builtin: {name}() called from "
            f"{caller_file or '<unknown>'}"
        )
    return _guarded


def sanitize_builtins(strict: bool = False) -> None:
    """就地净化 builtins：

    - input/help/exit/quit/breakpoint 无条件替换（实测不影响任何导入）；
    - eval/exec/compile 走调用方守卫（importlib/dataclasses 依赖它们）；
    - strict 模式追加无条件屏蔽 open/__import__（会打断所有导入，慎用）。
    """
    import builtins

    prefixes = _internal_prefixes()  # 必须在替换之前算好（用到 os/sys.path）

    for name in UNCONDITIONAL_BANNED_BUILTINS:
        if hasattr(builtins, name):
            setattr(builtins, name, _make_blocked(name))

    for name, real in (("eval", _REAL_EVAL), ("exec", _REAL_EXEC), ("compile", _REAL_COMPILE)):
        setattr(builtins, name, _make_caller_guarded(name, real, prefixes))

    if strict:
        for name in STRICT_BANNED_BUILTINS:
            if hasattr(builtins, name):
                setattr(builtins, name, _make_blocked(name))


def _apply_rlimits(memory_mb: int | None, cpu_seconds: int | None) -> Dict[str, Any]:
    """在当前进程内设置内核级资源上限，返回实际生效的项（供排障与测试断言）。

    注意：CPU 上限不在这里应用 —— runtime 自身 import 要 ~3.8s CPU，
    提前 setrlimit 会在 import 中途 SIGXCU 杀掉进程。CPU 上限推迟到
    _apply_cpu_rlimit() 在 user code 执行前调用。
    """
    applied: Dict[str, Any] = {}
    if resource is None:  # pragma: no cover - Windows
        return applied

    if cpu_seconds and int(cpu_seconds) > 0:
        applied["cpu_seconds"] = int(cpu_seconds)
        applied["cpu_rlimit_deferred"] = True

    if memory_mb and int(memory_mb) > 0:
        limit = int(memory_mb) * 1024 * 1024
        applied["memory_mb"] = int(memory_mb)
        applied["memory_rlimits"] = []
        for res_name in ("RLIMIT_AS", "RLIMIT_DATA", "RLIMIT_RSS"):
            res_id = getattr(resource, res_name, None)
            if res_id is None:
                continue
            try:
                resource.setrlimit(res_id, (limit, limit))
                applied["memory_rlimits"].append(res_name)
            except (ValueError, OSError) as e:
                applied.setdefault("memory_errors", []).append(f"{res_name}: {e}")
    return applied


def limits_from_env() -> Dict[str, Any]:
    """从 SANDBOX_LIMITS 环境变量（JSON）读取配额；缺失或损坏时返回空 dict（不限）。"""
    raw = os.environ.get("SANDBOX_LIMITS") or ""
    if not raw:
        return {}
    try:
        cfg = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return cfg if isinstance(cfg, dict) else {}


def _current_rss_mb() -> float | None:
    """当前进程 RSS（MB）。

    ru_maxrss 是累计峰值（单调不减），Python 启动即 ~80MB，
    任何低于此的内存限制都误杀。改用 ps -o rss 拿当前用量。
    """
    try:
        out = subprocess.run(
            ["ps", "-o", "rss=", "-p", str(os.getpid())],
            capture_output=True, text=True, timeout=1,
        )
        if out.returncode != 0 or not out.stdout.strip():
            return None
        kb = int(out.stdout.strip())
        return kb / 1024.0  # macOS ps returns KB
    except Exception:
        return None


def _start_memory_watchdog(limit_mb: int, interval: float = 0.05) -> None:
    """内存限额兜底：轮询当前 RSS，超限即硬退出（exit 137）。

    为什么需要它（Darwin 25 实测）：macOS 对 RLIMIT_AS/RLIMIT_DATA 一律
    EINVAL —— 一个空 Python 进程的虚拟地址空间就有 ~415GB（dyld 共享缓存
    等保留区），任何合理的限额都低于"当前用量"，内核直接拒绝。Linux 上
    RLIMIT_AS 生效，本看门狗不会启动。

    为什么不用 ru_maxrss：那是累计峰值（单调不减）。Python 启动后即使
    RSS 降到 30MB，ru_maxrss 也保持 80MB+。改用 ps -o rss 取当前用量。
    """
    if resource is None:  # pragma: no cover - Windows
        return

    limit_bytes = int(limit_mb) * 1024 * 1024

    def _watch() -> None:
        # 启动宽限期：sandbox runtime 自身要 ~80MB（导入 + 审计钩子 +
        # 净化 builtins + watchdog 线程），用 ps -o rss 立即测也会 80MB>64MB
        # 误杀。让用户代码先跑，grace 内不做限制。
        grace_until = time.monotonic() + 1.0
        while True:
            now = time.monotonic()
            if now >= grace_until:
                rss_mb = _current_rss_mb()
                if rss_mb is not None and rss_mb * 1024 * 1024 > limit_bytes:
                    print(
                        f"sandbox memory limit exceeded: {int(rss_mb)}MB > {limit_mb}MB",
                        file=sys.stderr,
                        flush=True,
                    )
                    os._exit(137)
            time.sleep(interval)

    threading.Thread(target=_watch, daemon=True, name="sandbox-mem-watchdog").start()


def _apply_cpu_rlimit(cpu_seconds: int) -> None:
    """在 user code 执行前最后一刻设置 RLIMIT_CPU。

    为什么不在 _apply_rlimits 里：runtime guard 自身 import 要 ~3.8s CPU，
    若在 setup 阶段就 setrlimit，SIGXCU 会在 import 中途杀掉进程，
    user code 永远跑不到 print()。这里把 cpu 上限推迟到 exec 前。
    """
    if resource is None:  # pragma: no cover - Windows
        return
    cpu = int(cpu_seconds)
    # soft < hard 留出默认行为：SIGXCU 触发后进程可以清理（但默认 action 还是杀）
    resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu + 2))


def _check_peak_memory(limit_mb: int) -> None:
    """退出前终检：单次巨额分配可能快于看门狗轮询窗口（分配完即退出），
    此时进程虽"正常结束"，内存上限事实上已被击穿——如实上报而不是报 success。

    阈值：peak > 1.5× limit 才报警。Python 启动自身要 ~80MB，若用户传 64MB
    限制，硬比 ru_maxrss 必然触发；用 1.5× 比例留出 runtime overhead 缓冲。
    """
    if resource is None or not limit_mb:  # pragma: no cover - Windows
        return
    scale = 1 if sys.platform == "darwin" else 1024
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * scale
    limit_bytes = int(limit_mb) * 1024 * 1024
    if peak > limit_bytes * 1.5:
        print(
            f"sandbox memory limit exceeded: {peak // (1024 * 1024)}MB > {limit_mb}MB (peak)",
            file=sys.stderr,
            flush=True,
        )
        os._exit(137)


def main():
    """子进程入口：先读并编译用户脚本（此时内建仍完好），再装守卫并执行。"""
    if len(sys.argv) < 2:
        print(
            "usage: python skills/_sandbox_runtime.py <script.py> [strict=0|1]",
            file=sys.stderr,
        )
        raise SystemExit(2)

    script = sys.argv[1]
    strict = len(sys.argv) > 2 and sys.argv[2] == "1"

    # 收集被拦截的事件，用于回报父进程
    blocked: list = []

    # 顺序敏感：读文件 + 编译必须发生在净化 builtins 之前（compile 也会被守卫）
    try:
        with open(script, "rb") as f:
            source = f.read()
        code_obj = _REAL_COMPILE(source, script, "exec")
    except (OSError, SyntaxError) as e:
        print(f"sandbox: cannot load script: {e}", file=sys.stderr)
        raise SystemExit(2)

    install_audit_hook(log=blocked.append)

    # 资源上限先于内置净化（看门狗线程/限额逻辑依赖 import 正常工作）
    cfg = limits_from_env()
    applied = _apply_rlimits(cfg.get("memory_mb"), cfg.get("cpu_seconds"))
    mem_mb = cfg.get("memory_mb")
    linux_address_space_limited = (
        sys.platform.startswith("linux") and "RLIMIT_AS" in applied.get("memory_rlimits", ())
    )
    if mem_mb and (sys.platform == "darwin" or not applied.get("memory_rlimits")):
        # macOS 上内核不接受内存 rlimit，用轮询看门狗兜底
        applied["memory_watchdog"] = True
    # 必须在 watchdog 启动前先打印 applied，否则 watchdog 在 print 之前就把
    # 进程杀掉（Python 启动已 ~80MB peak RSS > 32MB 默认下限），applied 测试
    # 永远拿不到 dict。
    if applied:
        print("sandbox limits applied: " + json.dumps(applied), file=sys.stderr, flush=True)
    if mem_mb and (sys.platform == "darwin" or not applied.get("memory_rlimits")):
        # macOS 上内核不接受内存 rlimit，用轮询看门狗兜底
        # 推迟到 sanitize_builtins 之后再启动（Python 启动 RSS 已 80MB+，
        # 用 ru_maxrss 峰值会立即触发）
        pending_watchdog_mb = int(mem_mb)
    else:
        pending_watchdog_mb = None

    sanitize_builtins(strict=strict)

    if pending_watchdog_mb is not None:
        _start_memory_watchdog(pending_watchdog_mb)

    # CPU 上限在 user code 执行前最后一步应用。
    # runtime guard 自身要 ~3.8s CPU（import + audit hook + sanitize），
    # 所以低于 5s 的 cpu_seconds 等价于 0（runtime 已用尽），不如不设。
    # 真正短时任务用 subprocess timeout=（wall clock）兜底，CPU 限制对长任务才有意义。
    MIN_CPU_FOR_RLIMIT = 5
    if applied.get("cpu_seconds") and int(applied["cpu_seconds"]) >= MIN_CPU_FOR_RLIMIT:
        _apply_cpu_rlimit(int(applied["cpu_seconds"]))

    try:
        _REAL_EXEC(code_obj, {"__name__": "__main__", "__file__": script})
    except PermissionError as e:
        print(f"sandbox blocked: {e}", file=sys.stderr)
        raise SystemExit(3)
    except MemoryError:
        if not linux_address_space_limited:
            raise
        print(
            f"sandbox memory limit exceeded: allocation failed under the {mem_mb}MB address-space limit",
            file=sys.stderr,
        )
        raise SystemExit(137) from None
    finally:
        # Linux 已有内核硬限额。ru_maxrss 可能含 exec 前的峰值，不能据此误报。
        # 其他平台或内核限额不可用时，仍用退出峰值补充看门狗。
        if mem_mb and not linux_address_space_limited:
            _check_peak_memory(int(mem_mb))
        # 把被拦截的事件写入 stderr，父进程可以解析
        for event in blocked:
            print(event, file=sys.stderr)


if __name__ == "__main__":
    main()
