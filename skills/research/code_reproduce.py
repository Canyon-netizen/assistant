r"""code_reproduce skill — clone 论文仓库、探测环境声明、生成与执行复现步骤。

依赖 git（系统命令）。

功能：
1. shallow clone 仓库（支持 branch/tag）
2. 探测依赖声明文件（conda/pip）
3. 提取 Python 版本要求
4. 把探测结果转成步骤列表，dry_run 列出，执行时写日志

v1.0.0: prepare（clone + 探测）
v1.1.0: run（build_steps + run_steps + 日志落盘）
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from core.reproduction_repository import (FULL_COMMIT, inspect_repository, normalize_ref,
                                          safe_source_url, verify_binding)

SKILL_NAME = "code_reproduce"
SKILL_VERSION = "1.4.0"

# 字符串里表示「假」的那些写法。⚠ 见 `_as_bool` 的注释：
# 界面上**每一个**参数输入框交出来的都是字符串。
_FALSEY = {"", "0", "false", "no", "off", "none", "null"}


def _as_bool(value: Any) -> bool:
    """把「界面/参数里过来的字符串」正确解析成布尔。

    为什么必须做：Python 里 `bool("false") is True` —— **非空字符串都是真**。
    而 `repro_bench.yaml` 的三个开关就是靠 `${...}` 从模板参数传进来的，
    用户在界面上把它们改成 `false` 时，引擎的 `_resolve` 整串分支
    **保留原类型**，于是 `run_steps` 里的 `if dry_run:` 恒为真。

    ⇒ 现象：「我明明点了真跑，系统还是只打印命令，一个都没执行」，
      而且**没有任何一层说这件事**（`on_error: skip` 只管异常，
      干跑不抛异常）。

    同款实现见 `skills/research/benchmark_runner.py::_as_bool` ——
    那个 skill 的 `validate_only` / `execute` / `dry_run` 是同一族，
    已在 2026-10-04 实测过同样的形态（`"true"` 与 `"false"` 两串
    的 matrix/results/total_runs 逐项相同）。

    ⚠ 守卫必须放在 skill 侧**接受任何来源**（HTTP API / 界面 / CLI /
      工作流），不能指望每个调用方都记得先 `bool()` 一次。
    """
    if isinstance(value, str):
        return value.strip().lower() not in _FALSEY
    return bool(value)


# (文件名, 环境类型, 安装命令) —— 按优先级排序，命中第一个即用
ENV_PROBES: List[Tuple[str, str, str]] = [
    ("environment.yml", "conda", "conda env update -f environment.yml --prune"),
    ("requirements.txt", "pip", "python -m pip install -r requirements.txt"),
    ("pyproject.toml", "pip", "python -m pip install -e ."),
    ("setup.py", "pip", "python -m pip install -e ."),
]
PY_REQ_RE = re.compile(r"requires-python\s*=\s*[\"']([^\"']+)")


def _rev_parse(repo_dir: Path) -> Optional[str]:
    """当前 HEAD 短 hash，日志里用来定位复现的版本。

    ⚠ 只认 repo_dir **自己**的 .git（2026-10-01 修复的假 commit）：
    git rev-parse 会沿目录**向上**找 .git，所以在工作区里它永远能找到东西。
    实测 `_rev_parse('.runtime/xxx/scratch/repro3')`（一个连 .git 都没有的
    普通目录）返回的是**本项目自己的 HEAD**；再经 clone_repo 的「目录非空，
    跳过 clone」幂等分支（:70）原样上报，复现报告里就写着一个看着精确可信、
    实际与被复现代码毫无关系的 hash —— 对「复现」这个功能是主动误导。
    用 `rev-parse --show-toplevel` 校验报出来的顶层目录确实等于 repo_dir，
    对不上就诚实地返回 None：没有 commit 比假装有强。
    """
    try:
        proc = subprocess.run(
            # --show-toplevel 与 --short HEAD 一次问完：输出第 1 行顶层目录、
            # 第 2 行短 hash，省一次进程调用。
            ["git", "rev-parse", "--show-toplevel", "--short", "HEAD"],
            cwd=repo_dir,
            capture_output=True,
            text=True,
            timeout=30,
        )
        if proc.returncode != 0:
            return None  # 不是 git 仓库 / 裸仓库没有 work tree
        top, _, commit = proc.stdout.strip().partition("\n")
        if not commit.strip():
            return None
        if Path(top.strip()).resolve() != Path(repo_dir).resolve():
            return None  # commit 属于**外层**某个仓库，不是这个目录的
        return commit.strip()
    except (OSError, subprocess.SubprocessError):
        return None


# git 失败的常见措辞 → 给用户看的话。
#
# ⚠⚠ 2026-10-03 实测（真跑 git clone，不是凭印象写的）得到的几组原文：
#   不存在的仓库 / 无权限的私有仓库（GitHub 安全设计，两者措辞相同）：
#       remote: Repository not found.
#       fatal: repository 'https://…/nope.git/' not found
#   URL 根本不是 URL：
#       fatal: repository 'not-a-url' does not exist
#   凭据被拒：
#       remote: Invalid username or token. Password authentication is
#               not supported for Git operations.
#       fatal: Authentication failed for 'https://…'
#   而成功路径第一行永远是 `Cloning into '<本地目录>'…`
#
# ⇒ 由这三条定出两条原则：
#
# **原则一：「Repository not found」不许翻译成「地址写错了」。**
#   实测：私有仓库**和**不存在的仓库返回**逐字相同**的一句话 ——
#   那是 GitHub 的安全设计（不告诉探测者某个仓库是否存在）。
#   ⇒ 诚实的说法是「两者之一」，并让用户自己去浏览器确认。
#   把它说成「地址错了」会把用户引向一个**不成立**的结论。
#
# **原则二：`Cloning into '<本地目录>'` 那一行要丢掉。**
#   它不含任何新信息（目标路径我们本来就知道），只泄漏本地文件系统布局
#   （经 `workflow-client.js:208` 原样进步骤行，界面上会出现
#   `⏭ [SKIPPED] prepare — Cloning into '/Users/…/repro/xxx'…`）。
_GIT_ERROR_HINTS = (
    # ① 先看**这个地址根本不是 URL** —— 必须排在 GitHub 那条前面。
    #    2026-10-03 实测：`git clone not-a-url` 报
    #        fatal: repository 'not-a-url' does not exist
    #    而 "does not exist" 正是下面 GitHub 那条的关键词之一
    #    ⇒ 排错了会说出「GitHub 返回…」，而对方压根不是 GitHub。
    #    **报错指向的对象错了，比不说更糟。**
    (("does not exist", "could not read from remote repository",
      "not found"),
     "git 找不到这个仓库：地址可能写错了，或这个仓库不存在。"
     "先在浏览器里打开它确认。"),
    # ② 凭据被拒 —— 这一类是**明确的**，可以说「token 不对」
    (("invalid username or token", "authentication failed",
      "could not read username", "could not read password"),
     "Git 拒绝了凭据：token 无效或已过期。"
     "确认 `repo_url` 里的 token 有该仓库的读权限。"),
    # ③ 网络
    (("could not resolve host", "unable to access", "network is unreachable",
      "failed to connect", "operation timed out", "timed out"),
     "连不上远端（网络不通或需要代理）。检查网络后重试。"),
)


def _friendly_git_error(stderr: str, repo_url: str = "") -> str:
    """把 git 的 stderr 变成一句**可行动**的中文，并丢掉本地路径。

    ## ⚠「Repository not found」为什么不能直接说「地址写错了」

    实测（真跑 git clone，不是凭印象）：

        不存在的仓库  → remote: Repository not found.
        无权限的私有库 → remote: Repository not found.      ← 逐字相同

    那是 GitHub 的**安全设计**：不告诉探测者某个仓库是否存在。
    ⇒ 诚实的说法必须保留「两者之一」这个不确定性，并给一个
      **能自己分辨的办法**（浏览器里打开：打得开=权限，打不开=地址）。
    把它说成「地址错了」会把用户引向一个不成立的结论。

    ## `repo_url` 为什么只是个「像不像 URL」的粗判

    ① 我们**不能**把 URL 原样回显给界面（用户可能把 token 拼在地址里；
       实测 git 自己会把凭据从输出里抹掉，但不该依赖下游库的这条性质）。
    ② 于是只用它判「像不像 URL」—— 判错的后果只是措辞略松，
       而回显的后果是把凭据写进聊天记录。
    """
    raw = str(stderr or "")
    low = raw.lower()

    # 「地址根本不像 URL」要在任何基于 stderr 的判断**之前**判 ——
    # 因为这种失败根本没走到跟远端打交道那一步。
    if repo_url and "://" not in str(repo_url):
        return ("`repo_url` 看起来不是一个网址：%r。应为形如 "
                "https://github.com/<用户名>/<仓库> 的地址。"
                % str(repo_url)[:120])

    for keys, hint in _GIT_ERROR_HINTS:
        if any(k in low for k in keys):
            return hint
    kept = "\n".join(
        ln for ln in raw.strip().splitlines()
        if not ln.startswith("Cloning into")
    ).strip()
    if not kept:
        return "git clone 失败，但 git 没给出原因。"
    return kept[-500:]


def clone_repo(
    repo_url: str,
    workdir: str,
    ref: Optional[str] = None,
    depth: int = 1,
    timeout: int = 300,
) -> Dict[str, Any]:
    """新目录准备指定版本；已有目录只校验复用，不切换或覆盖工作树。"""
    if not shutil.which("git"):
        return {"error": "未找到 git，请先安装（brew install git）"}

    target = Path(workdir).expanduser().resolve()
    cloned = False
    try:
        requested = normalize_ref(ref)
        if target.exists() and not target.is_dir():
            raise ValueError("目标工作目录不是目录；请选择新的工作目录")
        existing = target.exists() and any(target.iterdir())
        if not existing:
            # 校验地址，避免 Git 把以 '-' 开头的地址当作选项。
            from core.reproduction_repository import source_identity
            source_identity(repo_url)
            target.parent.mkdir(parents=True, exist_ok=True)
            depth = str(max(1, int(depth)))
            cmd = ["git", "clone", "--depth", depth]
            pinned = bool(FULL_COMMIT.fullmatch(requested))
            if pinned:
                cmd.append("--no-checkout")
            elif requested:
                cmd += ["--branch", requested]
            cmd += ["--", repo_url, str(target)]
            commands = [cmd]
            if pinned:
                commands += [["git", "-C", str(target), "fetch", "--depth", depth, "--no-tags", "origin", requested],
                             ["git", "-C", str(target), "checkout", "--detach", requested, "--"]]
            for command in commands:
                proc = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
                if proc.returncode != 0:
                    message = _friendly_git_error(proc.stderr, repo_url)
                    return {"error": message.replace(str(repo_url), safe_source_url(repo_url)),
                            "repo_dir": str(target), "cloned": False, "commit": None}
            cloned = True
        binding = inspect_repository(target, repo_url, requested)
    except subprocess.TimeoutExpired:
        return {"error": f"仓库准备超时（>{timeout}s），未绑定请求版本", "repo_dir": str(target),
                "cloned": False, "commit": None}
    except (OSError, ValueError, TypeError) as exc:
        return {"error": str(exc), "repo_dir": str(target), "cloned": False, "commit": None}
    return {"repo_dir": str(target), "cloned": cloned, "commit": _rev_parse(target),
            "repository": binding, **({"note": "来源与版本本地校验后复用，未检查远端最新提交"} if not cloned else {})}


def detect_env(project_dir: str | Path) -> Dict[str, Any]:
    """按优先级探测依赖声明，返回 install_cmd 与 python 版本要求。"""
    root = Path(project_dir)

    for filename, kind, install_cmd in ENV_PROBES:
        candidate = root / filename
        if not candidate.exists():
            continue

        info: Dict[str, Any] = {
            "kind": kind,
            "file": filename,
            "install_cmd": install_cmd,
        }

        # 从 pyproject.toml 提取 python 版本要求
        if filename == "pyproject.toml":
            text = candidate.read_text(encoding="utf-8", errors="replace")
            match = PY_REQ_RE.search(text)
            if match:
                info["python_version"] = match.group(1)

        return info

    return {
        "kind": "unknown",
        "file": None,
        "install_cmd": None,
        "warning": "没有依赖声明文件，需要读 README 手工确认环境",
    }


def run(
    action: str = "prepare",
    repo_url: Optional[str] = None,
    workdir: str = "./repro",
    ref: Optional[str] = None,
    depth: int = 1,
    timeout: int = 300,
    dry_run: bool = True,
    venv: bool = True,
    run_command: Optional[str] = None,
    log_path: str = "repro.log",
    step_timeout: int = 600,
    env: Optional[Dict[str, Any]] = None,
    python_executable: str = "",
    prepared_repository: Optional[Dict[str, Any]] = None,
    require_repository: bool = False,
) -> Dict[str, Any]:
    """统一入口：prepare | run。

    Args:
        action: prepare（clone + 探测）/ run（生成步骤并执行）
        repo_url: git clone URL
        workdir: 克隆目标目录
        ref: branch / tag / 完整 commit SHA
        depth: 浅克隆深度
        timeout: clone 超时秒数
        dry_run: true 只打印步骤，不执行任何命令（默认 true）
        venv: 先建 .venv 再装依赖
        run_command: 用户指定的复现命令
        log_path: 执行日志路径（相对 workdir）
        step_timeout: 单条命令的超时秒数
        env: prepare 阶段的结果可直接传入，省一次探测
        python_executable: 创建虚拟环境的外部 Python；不是 shell 命令
    """
    if action == "prepare":
        if not repo_url:
            return {"error": "prepare 需要 --repo 参数"}
        cloned = clone_repo(repo_url, workdir, ref=ref, depth=depth, timeout=timeout)
        if "error" in cloned:
            return cloned
        return {**cloned, "env": detect_env(cloned["repo_dir"])}

    if action == "run":
        return run_reproduce(
            workdir=workdir,
            env=env,
            dry_run=dry_run,
            venv=venv,
            run_command=run_command,
            log_path=log_path,
            step_timeout=step_timeout,
            python_executable=python_executable,
            repo_url=repo_url, ref=ref, prepared_repository=prepared_repository,
            require_repository=require_repository,
        )

    return {
        "error": f"未知 action: {action}",
        "valid_actions": ["prepare", "run"],
    }


# ──────────────────────── run (B-013-2) ────────────────────────


def _base_python(requested: str = "") -> str:
    """源码态使用当前 Python；打包态必须选外部解释器，不能再次启动 GUI。"""
    if not isinstance(requested, str):
        raise ValueError("python_executable 须为解释器路径或命令名")
    candidate = requested.strip() or (
        shutil.which("python3") if getattr(sys, "frozen", False) else sys.executable)
    if candidate and not Path(candidate).is_absolute() and not any(c in candidate for c in ("/", "\\")):
        candidate = shutil.which(candidate)
    if not candidate:
        raise ValueError("没有可用的外部 Python；请填写 python_executable 的解释器绝对路径")
    path = Path(candidate).expanduser().absolute()
    if not path.is_file() or not os.access(path, os.X_OK):
        raise ValueError("Python 解释器不存在或不可执行：%s" % path)
    if getattr(sys, "frozen", False) and path.resolve() == Path(sys.executable).resolve():
        raise ValueError("打包应用的 GUI 可执行文件不能作为 Python；请指定外部解释器")
    return str(path)


def _venv_bin(root: Path) -> Path:
    return root / ("Scripts" if os.name == "nt" else "bin")


def _step_environment(step):
    """只修改子进程环境；缺环境就失败，不能靠 PATH 回退到系统 Python。"""
    if "venv_dir" not in step:
        return None
    value = step["venv_dir"]
    if not isinstance(value, str) or not Path(value).is_absolute():
        raise ValueError("步骤的 venv_dir 须为绝对路径")
    root = Path(value)
    binary = _venv_bin(root)
    python = binary / ("python.exe" if os.name == "nt" else "python")
    if not (root / "pyvenv.cfg").is_file() or not python.is_file() or not os.access(python, os.X_OK):
        raise ValueError("目标虚拟环境不可用，不回退到全局命令：%s" % root)
    process_env = os.environ.copy()
    for key in ("PYTHONHOME", "PYTHONPATH", "PIP_TARGET", "PIP_PREFIX", "PIP_USER"):
        process_env.pop(key, None)
    process_env.update(PATH=str(binary) + os.pathsep + process_env.get("PATH", os.defpath),
                       VIRTUAL_ENV=str(root), PYTHONNOUSERSITE="1", PIP_REQUIRE_VIRTUALENV="true",
                       PIP_DISABLE_PIP_VERSION_CHECK="1")
    return process_env


def build_steps(
    env: Dict[str, Any],
    workdir: str,
    venv: bool = True,
    run_command: Optional[str] = None,
    python_executable: str = "",
) -> List[Dict[str, Any]]:
    """探测结果 -> 步骤列表，每步带 why 方便用户确认。

    Args:
        env: detect_env() 返回的结构
        workdir: 仓库目录；用于拼 .venv 绝对路径
        venv: 是否追加 venv 建步骤
        run_command: 用户指定的复现命令；缺省时不要伪造训练命令
    """
    root = Path(workdir).expanduser().resolve()
    venv = _as_bool(venv)
    steps: List[Dict[str, Any]] = []
    target_env = {}
    if venv:
        if env.get("kind") == "conda":
            raise ValueError("conda 声明不能装入 Python venv；请先准备目标 conda 环境，"
                             "设置 venv=false，并在实验命令中明确使用该环境")
        base = _base_python(python_executable)
        venv_dir = str(root / ".venv")
        steps.append({
            "cmd": f"{shlex.quote(base)} -I -m venv {shlex.quote(venv_dir)}",
            "why": "隔离环境，避免污染系统 Python",
            "role": "environment",
            "python_executable": base,
        })
        target_env = {"venv_dir": venv_dir}
    if env.get("install_cmd"):
        steps.append({
            "cmd": env["install_cmd"],
            "why": f"安装依赖（来源：{env.get('file')}）",
            **target_env,
        })
    else:
        steps.append({
            "cmd": "cat README.md | head -n 60",
            "why": "没有依赖声明，先读 README 找安装命令",
            **target_env,
        })
    if run_command:
        steps.append({
            "cmd": run_command,
            "why": "用户指定的复现命令",
            "role": "experiment",
            **target_env,
        })
    return steps


def run_steps(
    steps: List[Dict[str, Any]],
    workdir: str = ".",
    dry_run: bool = True,
    step_timeout: int = 600,
    log_path: str = "repro.log",
) -> Dict[str, Any]:
    """顺序执行；失败即停；所有输出追加到 workdir/log_path。

    Args:
        steps: build_steps() 返回的步骤列表
        workdir: 命令的工作目录
        dry_run: true 只把命令写入日志，不执行。**字符串也认**（见 `_as_bool`）
        step_timeout: 单条命令的超时秒数
        log_path: 日志文件名（相对 workdir）
    """
    # ⚠ `bool("false") is True` —— 界面上每个参数都是**字符串**，
    #   而 `repro_bench.yaml` 的 `dry_run: "${dry_run}"` 就是这么传进来的。
    #   不归一化的话，用户在界面上把 dry_run 改成 `false`
    #   ⇒ 字符串非空 truthy ⇒ **干跑关不掉**。
    #   ⇒ 现象是「我明明点了真跑，系统还是只打印命令」，
    #     而 run_reproduce 是 `on_error: skip` 那一族里的一步，
    #     **没有任何一层会说这件事**。
    # 同款处理见 `skills/research/benchmark_runner.py::_as_bool`
    # （与 `execute` / `dry_run` / `validate_only` 三个开关同一族）。
    dry_run = _as_bool(dry_run)

    log_file = Path(workdir) / log_path
    lines: List[str] = [f"# code_reproduce log · {len(steps)} steps", ""]
    executed = 0
    failed: Optional[Dict[str, Any]] = None
    metrics_capture = {"state": "not_executed", "reason": "本次未执行带指标输出的用户实验命令"}
    experiment_commands = sum(step.get("role") == "experiment" for step in steps)

    for index, step in enumerate(steps, start=1):
        cmd = step["cmd"]
        why = step.get("why", "")
        lines.append(f"$ {cmd}  # {why}")
        if step.get("venv_dir"):
            lines.append("[environment] 目标 venv：%s" % step["venv_dir"])
        if dry_run:
            continue

        try:
            if "repository" in step:
                verify_binding(workdir, step["repository"])
        except (OSError, ValueError, TypeError) as exc:
            failed = {"index": index, "cmd": cmd, "phase": "repository", "error": str(exc)}
            lines.append("[repository error] %s" % exc)
            break

        try:
            process_env = _step_environment(step)
            # Reproduction steps are complete shell commands. The caller opts
            # in to execution with dry_run=False and supplies experiment commands.
            proc = subprocess.run(  # nosec B602
                cmd, shell=True, cwd=workdir,
                capture_output=True, text=True,
                timeout=step_timeout,
                env=process_env,
            )
        except subprocess.TimeoutExpired:
            failed = {
                "index": index, "cmd": cmd,
                "error": f"超时（>{step_timeout}s）",
            }
            lines.append(f"[timeout] {failed['error']}")
            break
        except (OSError, ValueError, TypeError) as exc:
            failed = {"index": index, "cmd": cmd, "error": str(exc)}
            lines.append("[environment/command error] %s" % exc)
            break

        executed += 1
        # 只保留尾部 4000 字符，避免长训练输出全部进日志
        if proc.stdout:
            lines.append(proc.stdout[-4000:])
        if proc.stderr:
            lines.append(proc.stderr[-4000:])
        if proc.returncode != 0:
            # 失败步骤不计入 executed；它已被 failed 记录
            executed -= 1
            failed = {
                "index": index, "cmd": cmd,
                "returncode": proc.returncode,
            }
            lines.append(f"[exit {proc.returncode}] 停止后续步骤")
            break
        if step.get("role") == "experiment":
            from core.reproduction_metrics import capture_metrics
            metrics_capture = capture_metrics(proc.stdout)
            if experiment_commands != 1:
                metrics_capture = {"state": "invalid", "reason": "多条实验命令不能唯一绑定本次指标来源"}
            metrics_capture["producer"] = {"step_index": index, "command": cmd, "returncode": proc.returncode}

    try:
        log_file.write_text("\n".join(lines), encoding="utf-8")
    except OSError as e:
        return {
            "dry_run": dry_run,
            "steps": steps,
            "executed": executed,
            "failed": failed,
            "metrics_capture": metrics_capture,
            # 日志没写成 = 排障材料全丢了，优先报它（failed 也一并带出来）
            "error": f"日志写入失败: {e}",
        }

    result: Dict[str, Any] = {
        "dry_run": dry_run,
        "steps": steps,
        "executed": executed,
        "failed": failed,
        "metrics_capture": metrics_capture,
        "log_path": str(log_file),
    }
    # 失败必须出现在**顶层**：workflows/engine.py 的 _ERROR_KEYS 只查返回值
    # 顶层的 error/errors/write_error/warning/warnings，嵌在 failed 里的失败它
    # 一点都看不见（2026-10-01 实测：第一步 exit 3、executed=0、第二步没跑，
    # 引擎照样判 ('ok', '')）。嵌套字典当错误信号在这里是行不通的。
    if failed:
        reason = failed.get("error") or f"exit {failed.get('returncode')}"
        result["error"] = f"第 {failed.get('index')} 步失败：{failed.get('cmd')}（{reason}）"

    # ── 干跑必须自己说出来（2026-10-04 实测修）─────────────────────
    #
    # 干跑的返回形状是本项目治过好几次的那一族
    # ——**状态是绿的、清单看着像跑过的、实际一条命令都没跑**：
    #
    #     {"dry_run": True, "steps": [2 条], "executed": 0,
    #      "failed": None, "log_path": "…/repro.log", "errors": []}
    #
    # 引擎的 `_classify_result` 看不到任何错误信号，
    # 而 `steps` 是非空 list（有产出）⇒ 判 **ok** ⇒ 步骤行画 ✅。
    #
    # 实测（`.cache/probe/mvs_probe_repro_dryrun.py`）：
    #     dry_run=True  → ok        executed=0 / steps=2  ← 假绿灯
    #     dry_run=False → partial（`第 1 步失败：… exit 127`）这一侧是好的
    #
    # ⚠ `repro_bench.yaml` 的 `dry_run` **默认就是 true**（模板头部规则②
    #   「跑别人的代码是危险动作，第一趟必须是干跑」）⇒ 零故障即可触发。
    # ⚠ 与 `skills/research/benchmark_runner.py` 那笔（validate_only 默认 true
    #   却判 ok）是**完全同构**的一个缺陷，两处修法刻意保持一致。
    #
    # ⚠ 措辞是**陈述事实**不是报错：干跑是模板明确设计的合法模式，
    #   用户就是靠它先看步骤清单再决定放不放行。
    #   放 `warnings` 是因为它落在引擎的 `_ERROR_KEYS` 里 ⇒ 判 **partial**
    #   （产出还在，`steps` 与日志仍给下游看）⇒ 前端画 ⚠️ 而不是 ✅。
    #   判 **failed** 才是错的：那会把用户的安全选择渲染成故障，
    #   与本项目 d5fae41 那笔「用户主动停止不能显示成请求失败」同族。
    # ⚠ 只在「**一条都没跑成**」时说。第一条就失败时 `executed` 也是 0，
    #   但那已经有 `error` 抬到顶层了，再补一条「未执行任何命令」是噪音。
    if dry_run and not failed:
        result.setdefault("warnings", []).append(
            "本次为干跑（dry_run=true）：只生成了 %d 条命令清单，"
            "**未执行任何命令**（仅保存清单日志）" % len(steps))
    # `executed_runs` 与返回值里已有的 `executed` 同值，但换个名字是刻意的：
    # 下游（判据 / 界面 / prompt）不该靠猜 `executed=0` 到底是
    # 「干跑的 0」还是「跑了但都失败」，而 `executed_runs` 与
    # benchmark_runner 的同名字段构成同一套读法。
    result["executed_runs"] = executed
    result["dry_run_only"] = bool(dry_run and not failed)
    return result


def _ENV_IGNORED_WARNING(env: Any) -> Dict[str, Any]:
    """env 类型不对时的如实说明（顶层 `warning`，引擎认这个键）。"""
    return {
        "warning": (
            "传入的 env 不是 prepare 阶段的探测结果（收到 %s），已重新探测。"
            "常见原因：上游 prepare 步骤失败或被跳过，"
            "此处拿到的是未解析占位符。"
            % type(env).__name__
        ),
    }


def run_reproduce(
    workdir: str = "./repro",
    env: Optional[Dict[str, Any]] = None,
    dry_run: bool = True,
    venv: bool = True,
    run_command: Optional[str] = None,
    step_timeout: int = 600,
    log_path: str = "repro.log",
    python_executable: str = "",
    repo_url: Optional[str] = None,
    ref: Optional[str] = None,
    prepared_repository: Optional[Dict[str, Any]] = None,
    require_repository: bool = False,
) -> Dict[str, Any]:
    """探测（可复用传入结果）-> 生成步骤 -> dry_run 或执行。

    Args:
        workdir: 仓库目录
        env: 直接传入 detect_env 的结果，避免重复探测
        dry_run: true 只生成步骤
        venv: 是否建 venv
        run_command: 用户指定的复现命令
        step_timeout: 单条命令超时秒数
        log_path: 日志文件名
    """
    # ⚠ 2026-10-03 实测（repro_bench 真跑）：`repro_bench.yaml` 的
    #   `env: "${steps.prepare.result.env}"` 在上游 `prepare` 失败时
    #   拿到的是引擎的未解析标记**字符串** `«未解析:...»`。
    #   原来的 `env or detect_env(workdir)` 只拦**假值**，
    #   而标记字符串非空 ⇒ or 右边不执行 ⇒ 把一个 str 当 dict 用，
    #   下一行 `.get` 抛 `AttributeError: 'str' object has no attribute 'get'`。
    #
    #   用户看到的是一句 Python 类型错误，完全不知道真因是**上游那步失败了**。
    #   而这一模板里 run_repro 是 `on_error: skip` ⇒ AttributeError
    #   被当成「没跑成」，`prepare` 失败这个真因在报告里就消失了。
    #
    # 处理：类型不对就**重新探测**（能力上不比原来弱），
    # 但必须**如实说明**传进来的值被丢弃了 —— 静默丢弃用户参数
    # 是本项目在治的另一个方向。
    #
    # `warning` 必须放在**顶层**而不是塞进 `env_info` 里：
    # 引擎的 `_result_error_signals` 只扫返回值的顶层键
    # （workflows/engine.py:337-355），塞进子 dict 不会被当成错误信号，
    # 那就等于什么都没说 —— 这正是本项目反复踩的「算了但没人看到」。
    repository = {"state": "unverified", "reason": "未绑定用户仓库来源与版本", "scope": "none"}
    try:
        if _as_bool(require_repository):
            bound = verify_binding(workdir, prepared_repository)
            requested = inspect_repository(workdir, repo_url, ref)
            if any(bound[key] != requested[key] for key in ("source_id", "commit", "requested_ref")):
                raise ValueError("准备绑定与本次请求的仓库或版本不一致，未执行")
            repository = requested
        # 直接本地调用可省略或留空来源；原模板由 require_repository 强制绑定。
        elif repo_url is not None and repo_url != "":
            repository = inspect_repository(workdir, repo_url, ref)
    except (OSError, ValueError, TypeError) as exc:
        return {"error": str(exc), "repository": {"state": "blocked", "reason": str(exc), "scope": "none"},
                "dry_run": _as_bool(dry_run), "executed": 0, "executed_runs": 0, "steps": [],
                "failed": None, "metrics_capture": {"state": "not_executed", "reason": "仓库来源或版本未绑定，未执行实验"}}
    ignored_env = not (env is None or isinstance(env, dict))
    env_info = detect_env(workdir) if (env is None or ignored_env) else env
    unknown_env = env_info.get("kind") == "unknown" and not env_info.get("install_cmd")
    if unknown_env and not run_command:
        return {
            "error": "环境未识别，请先跑 action=prepare 或手工指定依赖",
            "env": env_info,
            "repository": repository,
            **(_ENV_IGNORED_WARNING(env) if ignored_env else {}),
        }
    workdir = str(Path(workdir).expanduser().resolve())
    venv = _as_bool(venv)
    try:
        steps = build_steps(env_info, workdir, venv=venv, run_command=run_command,
                            python_executable=python_executable)
        if repository.get("state") == "bound":
            for step in steps: step["repository"] = repository
    except (ValueError, OSError, TypeError) as exc:
        return {"error": str(exc), "env": env_info, "repository": repository,
                "execution_environment": {"mode": "venv" if venv else "current", "state": "unavailable",
                                          "scope": "command_context"},
                **(_ENV_IGNORED_WARNING(env) if ignored_env else {})}
    result = run_steps(steps, workdir=workdir, dry_run=dry_run,
                       step_timeout=step_timeout, log_path=log_path)
    if isinstance(result.get("failed"), dict) and result["failed"].get("phase") == "repository":
        repository = {"state": "blocked", "reason": result["failed"]["error"],
                      "prepared_commit": repository.get("commit"), "scope": "none"}
    if unknown_env:
        result.setdefault("warnings", []).append("环境未识别：按用户明确提供的命令处理，依赖与环境一致性未验证。")
    target = Path(workdir) / ".venv"
    target_python = _venv_bin(target) / ("python.exe" if os.name == "nt" else "python")
    available = (not venv or (result.get("executed", 0) >= 1
                 and (target / "pyvenv.cfg").is_file()
                 and target_python.is_file() and os.access(target_python, os.X_OK)))
    result["execution_environment"] = {
        "mode": "venv" if venv else "current", "scope": "command_context",
        "state": "planned" if result.get("dry_run") else (
            "configured" if available else "unavailable"),
        "venv_dir": str(Path(workdir) / ".venv") if venv else None,
        "base_python": steps[0].get("python_executable") if venv else None,
        "notice": "这里只报告命令上下文；用户指定的绝对解释器或命令内环境覆盖不重写，实际实验环境及论文要求尚未核对。",
    }
    return {
        **result,
        "env": env_info,
        "repository": repository,
        **(_ENV_IGNORED_WARNING(env) if ignored_env else {}),
    }


# ────────────────────────── CLI ──────────────────────────


def main():
    import argparse

    ap = argparse.ArgumentParser(description=f"{SKILL_NAME} (v{SKILL_VERSION})")
    ap.add_argument(
        "--action",
        default="prepare",
        choices=["prepare", "run"],
        help="prepare = clone + 探测; run = 生成步骤并执行（默认 dry-run）"
    )
    ap.add_argument("--repo", dest="repo_url", help="git clone URL")
    ap.add_argument("--workdir", default="./repro", help="克隆目标目录")
    ap.add_argument("--ref", help="branch / tag（论文里常写明用哪个）")
    ap.add_argument("--depth", type=int, default=1, help="浅克隆深度")
    ap.add_argument("--timeout", type=int, default=300, help="clone 超时秒数")

    # run 动作专属
    ap.add_argument(
        "--no-dry-run", dest="dry_run",
        action="store_false", default=True,
        help="真正执行步骤（默认只看清单）",
    )
    ap.add_argument(
        "--no-venv", dest="venv",
        action="store_false", default=True,
        help="不建 .venv，使用当前命令环境（不核对环境是否符合论文要求）",
    )
    ap.add_argument("--python-executable", default="",
                    help="创建 .venv 的外部 Python 解释器路径；打包版不能使用 GUI 可执行文件")
    ap.add_argument(
        "--run-command", dest="run_command",
        help="用户指定的复现命令，如 'python train.py'",
    )
    ap.add_argument(
        "--log-path", dest="log_path", default="repro.log",
        help="执行日志路径（相对 workdir）",
    )
    ap.add_argument(
        "--step-timeout", dest="step_timeout", type=int, default=600,
        help="单条命令的超时秒数",
    )

    args = ap.parse_args()
    result = run(
        action=args.action,
        repo_url=args.repo_url,
        workdir=args.workdir,
        ref=args.ref,
        depth=args.depth,
        timeout=args.timeout,
        dry_run=args.dry_run,
        venv=args.venv,
        run_command=args.run_command,
        log_path=args.log_path,
        step_timeout=args.step_timeout,
        python_executable=args.python_executable,
    )

    if "error" in result:
        print(f"❌ {result['error']}")
        # 步骤跑挂了也不要把日志位置吞掉 —— 排障全靠它
        if result.get("log_path"):
            print(f"   日志: {result['log_path']}")
        return

    if args.action == "prepare":
        if result.get("cloned"):
            print(f"✅ 已克隆到 {result['repo_dir']}")
            if result.get("commit"):
                print(f"   commit: {result['commit']}")
        else:
            print(f"⏭️  跳过（目录已存在）: {result['repo_dir']}")

        env = result.get("env") or {}
        print(f"\n📦 环境检测：")
        print(f"   类型: {env.get('kind', 'unknown')}")
        print(f"   文件: {env.get('file', '无')}")
        if env.get("python_version"):
            print(f"   Python: {env['python_version']}")
        if env.get("install_cmd"):
            print(f"   安装: {env['install_cmd']}")
        if env.get("warning"):
            print(f"   ⚠️  {env['warning']}")
    else:
        # run 动作
        print(f"{'📋' if result['dry_run'] else '🚀'} "
              f"{'dry-run' if result['dry_run'] else '执行'} 共 {len(result['steps'])} 步：")
        for i, step in enumerate(result["steps"], 1):
            print(f"  {i}. $ {step['cmd']}")
            print(f"     └─ {step['why']}")

        if not result["dry_run"]:
            print(f"\n📝 已执行 {result['executed']} 步，日志: {result['log_path']}")
            failed = result.get("failed")
            if failed:
                if failed.get("returncode") is not None:
                    print(f"   ❌ 第 {failed['index']} 步失败 (exit {failed['returncode']})")
                else:
                    print(f"   ❌ 第 {failed['index']} 步失败: {failed.get('error')}")


if __name__ == "__main__":
    main()
