"""sandbox — 统一代码执行沙箱（跨切面保障层）。

设计：
- 进程级隔离（subprocess）> 语言级（RestrictedPython）——不可信代码不进主进程
- 资源限制：超时 + POSIX rlimit（CPU/内存/文件大小）
- 统一入口：sandbox.run(...)（skills/python_sandbox 与 F 阶段插件沙箱共用）

用法：
    from sandbox import run_python
    r = run_python("print(1+1)", timeout=5)
    # → {"ok": True, "stdout": "2", "stderr": "", "elapsed_ms": 30, "exit_code": 0}
"""
from sandbox.runner import SandboxResult, run_python  # noqa: F401
