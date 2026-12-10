"""app.backend.health — 环境检测模块 (A-014-1)

检测 Python 环境、依赖包、LLM 可用性，为启动时和设置页提供环境状态。

用法：
    checker = HealthChecker()
    results = await checker.run_all()

或者单独检查：
    checker.check_python_version()
    checker.check_dependencies()
    await checker.check_ollama()
"""
from __future__ import annotations

import asyncio
import importlib
import shutil
import subprocess
import sys
from typing import Any, Dict, List, Optional

# 环境探测的异常 → 人话映射器，与 monitor 面板同一份，不另造一套。
# monitor.py 只依赖 `core.paths` + 标准库，import 它不会成环。
from app.backend.monitor import _friendly_check_error
import logging
logger = logging.getLogger(__name__)


class HealthChecker:
    """环境健康检查器。

    检查项：
    - Python 版本（需要 3.8+）
    - 关键依赖包（fastapi / pydantic / requests）
    - Ollama 服务可用性
    - 磁盘空间
    """

    def __init__(self) -> None:
        self.checks: List[Dict[str, Any]] = []

    # ── 单独检查项 ──

    def check_python_version(self) -> Dict[str, Any]:
        """检查 Python 版本（需要 3.8+）。"""
        version = sys.version_info
        ok = version.major == 3 and version.minor >= 8
        return {
            "name": "Python 版本",
            "status": "ok" if ok else "error",
            "message": f"Python {version.major}.{version.minor}.{version.micro}",
            "suggestion": None if ok else "需要 Python 3.8+，请升级 Python",
        }

    def check_dependencies(self) -> Dict[str, Any]:
        """检查关键依赖包是否安装。"""
        required = ["fastapi", "pydantic", "requests"]
        missing: List[str] = []
        for pkg in required:
            try:
                importlib.import_module(pkg)
            except ImportError:
                missing.append(pkg)
        ok = not missing
        return {
            "name": "依赖包",
            "status": "ok" if ok else "warning",
            "message": f"已安装 {len(required) - len(missing)}/{len(required)}",
            "missing": missing,
            "suggestion": None if ok else f"缺少: {', '.join(missing)}，运行 pip install {' '.join(missing)}",
        }

    async def check_ollama(self) -> Dict[str, Any]:
        """检查 Ollama 服务是否可用。"""
        try:
            # 优先用 requests；没有就用 urllib
            try:
                import requests
                loop = asyncio.get_event_loop()
                resp = await loop.run_in_executor(
                    None,
                    lambda: requests.get("http://localhost:11434/api/tags", timeout=3),
                )
                if resp.status_code == 200:
                    data = resp.json()
                    models = data.get("models", [])
                    return {
                        "name": "Ollama",
                        "status": "ok",
                        "message": f"运行中（{len(models)} 个模型）",
                        "models": [m.get("name", "?") for m in models],
                        "suggestion": None,
                    }
                return {
                    "name": "Ollama",
                    "status": "error",
                    "message": f"HTTP {resp.status_code}",
                    "suggestion": "请检查 Ollama 服务状态",
                }
            except ImportError:
                # 退到 urllib
                import urllib.request
                loop = asyncio.get_event_loop()

                def _fetch():
                    with urllib.request.urlopen("http://localhost:11434/api/tags", timeout=3) as r:
                        return r.read()

                await loop.run_in_executor(None, _fetch)
                return {"name": "Ollama", "status": "ok", "message": "运行中", "suggestion": None}
        except Exception as e:
            # ⚠ 这里原来直接交 `str(e)`，实测会漏出
            #   `[Errno 104] Connection reset by peer` 与
            #   `[Errno 13] Permission denied: '/Users/<家目录>/…'`；
            #   `asyncio.TimeoutError` 的 `str(e)` 是**空串** ⇒
            #   前端 `health.js:115` 的 `r.message || ''` 会渲成一行空白 ——
            #   「读不出来」被渲染成「什么都没说」。
            #   出口：`app/frontend/js/health.js:115` 直接 innerHTML。
            return {
                "name": "Ollama",
                "status": "error",
                "message": _friendly_check_error("ollama", e),
                "suggestion": "请安装并启动 Ollama：https://ollama.com",
            }

    def check_disk_space(self, min_gb: float = 5.0) -> Dict[str, Any]:
        """检查磁盘可用空间。"""
        try:
            import os
            if hasattr(os, "statvfs"):
                st = os.statvfs("/")
                free_gb = (st.f_bavail * st.f_frsize) / (1024 ** 3)
            else:
                # Windows
                free_bytes = shutil.disk_usage("C:\\").free
                free_gb = free_bytes / (1024 ** 3)
            ok = free_gb >= min_gb
            return {
                "name": "磁盘空间",
                "status": "ok" if ok else "warning",
                "message": f"可用 {free_gb:.1f} GB",
                "suggestion": None if ok else f"建议至少保留 {min_gb} GB 空间",
            }
        except Exception as e:
            # ⚠ 这里原来写的是 `f"无法检测: {e}"` **且** `suggestion: None` ——
            #   实测（探针 mvs_probe_llm_health_msg.py）得到
            #   `无法检测: [Errno 13] Permission denied: '/'`：原始 errno 交给界面，
            #   而且**没有下一步**。
            #   ⚠ 这里**不**复用 `_friendly_check_error("disk", …)`：
            #     它那句是给 monitor 面板写的（「应用所在目录」「点『重新探测』」），
            #     而本项量的是**根分区**、面板上也没有「重新探测」这个控件 ——
            #     套用过去会让补救指向一个不存在的按钮。
            return {
                "name": "磁盘空间",
                "status": "warning",
                "message": "读不到磁盘剩余空间（%s）—— 路径不可访问或不是挂载点。"
                           % type(e).__name__,
                "suggestion": "确认磁盘已挂载，且当前账户对它有读权限",
            }

    def _active_provider(self) -> str:
        """读取聊天实际使用的配置通道；目录探测不切换客户端。"""
        try:
            from app.backend.chat import llm_status
            st = llm_status() or {}
            return str(st.get("provider") or st.get("configured_provider") or "")
        except Exception:      # noqa: BLE001
            return ""

    def _ollama_is_active(self) -> Optional[bool]:
        """ollama 是不是**当前生效**的通道？

        - True  → 是，那「没装」就是真问题
        - False → 不是，那「没装」**不是**问题
        - None  → 两处都问不到，**不猜**，调用方按原来的口径检查

        判据顺序：先看探测回来的**生效**通道，没有就看**配置里写的**。
        ⚠ 冷启动时探测缓存是空的，而**配置里写着云端**这件事本身就是证据 ——
          那一版只认 active，于是冷启动仍然报「未检测到 ollama 命令」并
          附安装网址（又回到本轮要治的那一眼）。
        """
        try:
            from app.backend.chat import llm_status
            st = llm_status() or {}
            provider = str(st.get("provider")
                           or st.get("configured_provider") or "").lower()
        except Exception:      # noqa: BLE001
            return None
        if not provider:
            return None
        return provider == "ollama"

    def check_llm_service(self) -> Dict[str, Any]:
        """**按实际配置的 provider** 报「模型通不通」，而不是问「ollama 装了吗」。

        ## 为什么必须新增这一项（2026-10-06 实测）

        改之前 `/api/health` 只有一项与模型有关，而它是 `check_ollama_binary`
        —— **只查本机有没有 `ollama` 这个二进制**。于是本会话实测出这样的矛盾：

            /api/llm/status  → ollama: error, openai: ok（8 个模型）, active: openai
            /api/chat/status → available: true, model: MiniMax-M3
            /api/health      → 「Ollama 安装 = warning：未检测到 ollama 命令」
                               suggestion: 装法见 ollama.com/download/mac

        也就是说：**应用完全可用，界面却报「环境有问题」并让用户去装一个
        根本用不到的组件**。而真正该被问的那句「能不能跟模型说话」，
        环境报告里一个字都没有。

        这一族的新形态：前 12 笔治的是「把**没有**渲染成**有**」，
        这里是「把**没在用**的组件报成**坏了**」，同时把**在用的**报成不存在。

        ## 复用已有仪器，不自己探

        探活、探测缓存、`reachable=None` 的「未探测」语义，
        `app.backend.chat.llm_status()` 全都已经做对了
        （它的 docstring 记着 2026-10-03 修的同一族假绿灯）。
        重复实现只会漂成两套口径 ⇒ 直接调它。

        ⚠ `reachable` 为 `None` 时报 **unknown** 而不是 ok ——
          「没探测过」不是「能用」，反过来也不能报成「坏了」。
        """
        try:
            from app.backend.chat import llm_status
            from app.backend.llm_runtime import model_service_recovery_hint
            st = llm_status()
        except Exception as e:      # noqa: BLE001
            return {
                "name": "LLM 服务", "status": "unknown",
                "message": "读不到 LLM 状态（%s）" % type(e).__name__,
                "suggestion": None,
            }
        # provider 取「生效的」，没有就退回「配置里写的」。
        # ⚠ 两者都没有时才显示「未标注」——那是真的读不到，
        #   不是「探测还没跑」就该显示的字样。
        provider = str(st.get("provider")
                       or st.get("configured_provider") or "") or "未标注"
        model = str(st.get("model") or "") or "未标注"
        if not st.get("configured"):
            # 配置都不齐 —— 这时候说「用不了」是对的，且要给出是哪一项缺
            return {
                "name": "LLM 服务", "status": "error",
                "message": "未配置可用模型（%s）" % (st.get("reason") or "原因未给出"),
                "suggestion": model_service_recovery_hint(provider),
            }
        reachable = st.get("reachable")
        if reachable is True:
            return {
                "name": "LLM 服务", "status": "ok",
                "message": "%s · %s：%s" % (provider, model, st.get("reason") or "最近生成成功"),
                "provider": provider, "model": model, "suggestion": None,
            }
        if reachable is False:
            return {
                "name": "LLM 服务", "status": "error",
                "message": "配置是 %s · %s，最近生成未通过：%s" % (
                    provider, model, st.get("reason") or "原因未给出"),
                "provider": provider, "model": model,
                "suggestion": model_service_recovery_hint(provider),
            }
        # reachable is None：探测缓存还没有新鲜结果
        return {
            "name": "LLM 服务", "status": "unknown",
            "message": "已配置 %s · %s：%s" % (provider, model, st.get("reason") or "尚未探测生成能力"),
            "provider": provider, "model": model,
            "suggestion": None,
        }

    def check_ollama_binary(self) -> Dict[str, Any]:
        """检查 ollama 二进制是否安装（不依赖服务是否在跑）。

        ⚠⚠ 2026-10-04 两处修，都是「同一个问题在两个界面上各说各话」：

        1. 原来只有 `shutil.which("ollama")`，**完全没有 fallback**。
           而按官方 zip 装的 macOS 用户，二进制在
           `/Applications/Ollama.app/Contents/Resources/ollama`、**不在 PATH 上**
           ⇒ 这里报「未检测到 ollama 命令」，而引导页
           （`app/installer/ollama.py::check_status`，它有 fallback）
           同时报「已安装」。同一个问题、两个不同答案。
           ⇒ 改为共用 `find_ollama_exe()`，一处定义两处用。

        2. ⚠ 更阴的一处：它找的是 `path`，执行时却用**字面量** `["ollama", ...]`。
           只要 ollama 不在 PATH 上（正是第 1 条新支持的场景），
           版本探测就必然失败 ⇒ 又变回「探测不到」。
           ⇒ 一律用找到的 `path` 绝对路径执行。
        """
        # ⚠ 2026-10-06 补一处**前提判据**。
        #
        # 这一项问的是「本机有没有 ollama 二进制」，可用户**完全可能没在用
        # ollama**（本机实测：provider 配的是云端 Anthropic 兼容端点，模型
        # MiniMax-M3，active=openai）。那时候报「未检测到 ollama 命令」并
        # 附一条安装网址，就是**为一个没在用的组件报故障**，还把用户引去
        # 装它 —— 本会话就是这么差点去装的。
        #
        # ⇒ 只有在「ollama 确实是生效通道」时，未装才算问题。
        #   真的在用但没装 ⇒ 仍然如实报 warning（那时候它真的是问题）。
        #   探测结果未知（active 为空）⇒ **不猜**，继续按原样检查并如实报。
        if self._ollama_is_active() is False:
            return {
                "name": "Ollama 安装", "status": "ok",
                "message": "未使用本地 ollama（当前走 %s），不装也不影响" % (
                    self._active_provider() or "云端端点"),
                "path": None, "suggestion": None,
            }
        try:
            from app.installer.ollama import find_ollama_exe
            path = find_ollama_exe()
        except Exception:      # noqa: BLE001 —— 找不到函数不该让整份健康报告炸
            path = shutil.which("ollama")
        if path:
            version = "unknown"
            try:
                out = subprocess.run(
                    [path, "--version"], capture_output=True, timeout=5, text=True
                )
                if out.returncode == 0:
                    version = out.stdout.strip().split("\n")[0]
            except Exception as _exc:
                logger.debug("Ignored error in %s: %s", __name__, _exc)
            return {
                "name": "Ollama 安装",
                "status": "ok",
                "message": version,
                "path": path,
                "suggestion": None,
            }
        return {
            "name": "Ollama 安装",
            "status": "warning",
            "message": "未检测到 ollama 命令",
            # ⚠ 不再只给 brew：本会话实测这台机器**没有 brew**，
            #   官方 install.sh 在受限环境里也会被 `mktemp` 权限拒掉。
            #   只给一条修不好的命令 = 把用户指到不存在的出路。
            "suggestion": ("装法见 https://ollama.com/download/mac"
                           "（.pkg 双击，或 zip 解压后把 Ollama.app 拖进"
                           "「应用程序」）；没有 Homebrew 也能装。"),
        }

    # ── 组合检查 ──

    async def run_all(self) -> List[Dict[str, Any]]:
        """运行所有检查。"""
        self.checks = [
            self.check_python_version(),
            self.check_dependencies(),
            # ⚠ 2026-10-06：`LLM 服务` 必须排在 `Ollama 安装`**前面**。
            #   顺序是给人读的：先说「模型通不通」，再说那些只在用本地
            #   ollama 时才有意义的项。反过来排，界面第一眼又是
            #   「未检测到 ollama 命令」——正是本轮要治的那一眼。
            self.check_llm_service(),
            self.check_ollama_binary(),
            await self.check_ollama(),
            self.check_disk_space(),
        ]
        return self.checks

    def run_all_sync(self) -> List[Dict[str, Any]]:
        """同步版本（无 Ollama 网络检查）。"""
        self.checks = [
            self.check_python_version(),
            self.check_dependencies(),
            self.check_llm_service(),
            self.check_ollama_binary(),
            self.check_disk_space(),
        ]
        return self.checks

    def summary(self) -> Dict[str, Any]:
        """返回检查结果摘要。"""
        errors = [c for c in self.checks if c.get("status") == "error"]
        warns = [c for c in self.checks if c.get("status") == "warning"]
        unknown = [c for c in self.checks if c.get("status") not in {"ok", "error", "warning"}]
        return {
            "total": len(self.checks),
            "ok": len([c for c in self.checks if c.get("status") == "ok"]),
            "warnings": len(warns),
            "errors": len(errors),
            "unknown": len(unknown),
            "healthy": not errors and not warns and not unknown,
            "issues": [c["name"] for c in errors + warns + unknown],
        }


# ── 全局单例 ──

_health_checker: Optional[HealthChecker] = None


def get_health_checker() -> HealthChecker:
    """获取全局 HealthChecker 单例。"""
    global _health_checker
    if _health_checker is None:
        _health_checker = HealthChecker()
    return _health_checker
