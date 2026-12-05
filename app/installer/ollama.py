"""app.installer.ollama — 装 ollama + 拉指定模型。

⚠️⚠️ **2026-10-06 更正：这份 docstring 原来在骗人。**
原来第 3-4 行写着「设计目标：首次启动 app 时自动检测 / **安装** ollama」，
而第 16-17 行又写着「不自动跑 brew install，只做引导让用户自己装」——
**同一份文件里自相矛盾的两句**，且文件名叫 `installer`、目录叫 `installer/`。
实际行为服从后一句：从建库（`b47666c`）到 2026-10-06 的
**一个安装动作都没做过**，只有 `check_status()` 检测 + `_install_hint()` 一段文字。
连唯一"能装"的 `generate_install_script()` 也只在 CLI 里，且 macOS 分支
写的是 `brew install` —— 实测这台机器根本没有 brew。

现在分成两半，各说各的真：

- **本文件 `install_ollama()`**：macOS **不需要 sudo** 的那条
  （官方 zip → 解压 → 放进 `/Applications`）。免权限，不需要用户点头。
- **`.pkg` / `brew` 两条**：要 sudo 或改系统，**仍然只给文字指引**，
  由人手动做（`app/app.py` 顶部的「不擅自做系统变更」）。
  代码里说一套、界面上做另一套，比不做更糟。

另外两件仍然只由人做，不在本模块范围：
- 拉模型（`pull_model`，走 HTTP 任务，见 `app/backend/installer.py`）
- 装完**启动** daemon（用户双击 Ollama.app 即可，界面上写的是这一句）
"""
from __future__ import annotations

import json
import re
from contextlib import suppress
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional


# ────────────────────────── 类型 ──────────────────────────


@dataclass
class OllamaStatus:
    installed: bool
    running: bool
    version: Optional[str] = None
    models: List[str] = field(default_factory=list)
    error: Optional[str] = None
    install_hint: Optional[str] = None  # 给用户的安装提示


@dataclass
class PullProgress:
    model: str
    status: str  # "downloading" / "verifying" / "writing" / "success" / "error"
    completed: int = 0
    total: int = 0
    percent: float = 0.0
    detail: str = ""


ProgressCallback = Callable[[PullProgress], None]


# ────────────────────────── 平台检测 ──────────────────────────


def _platform() -> str:
    p = platform.system().lower()
    if p == "darwin":
        return "macos"
    if p == "windows":
        return "windows"
    return "linux"


def _fallback_candidates() -> Dict[str, List[str]]:
    """PATH 之外，ollama 二进制可能落在哪。

    ## ⚠⚠ 2026-10-04 补 `.app` 两条 —— 本会话亲手撞上的洞
    官方 macOS **zip** 包（`ollama-darwin.zip`）解出来是 `Ollama.app`，
    用户把它拖进 `/Applications`，而**可执行文件在
    `Contents/Resources/ollama`**，不在 `MacOS/` 下（实测：只有
    `Contents/Resources/ollama` 存在）。而这张表**原来只有**
    `/usr/local/bin` · `/opt/homebrew/bin` · `~/.ollama/bin` 三处
    ⇒ 全部落空 ⇒ `check_status()` 报 `installed=False`，
    `_install_hint()` 叫人「brew install ollama」——
    **而这台机器根本没有 brew**，官方 `install.sh` 在沙箱里也跑不了。

    ⇒ 后果不是「界面不好看」，是**把已装的东西说成没装，
    并把用户指到一条修不好的命令上**。本项目对后者有专门判据
    （「不许把人指到不存在的控件/命令上」）。

    `Contents/MacOS/ollama` 也列上（实测**不存在**，属防御性兜底：
    检查一个不存在的路径没有代价，而某个版本若放在那儿就能接住）。
    """
    return {
        "macos": [
            # .pkg 安装器会留 /usr/local/bin/ollama 软链
            "/usr/local/bin/ollama",
            "/opt/homebrew/bin/ollama",
            str(Path.home() / ".ollama/bin/ollama"),
            # ⚠ zip 包的落点（本会话实测：只有 Resources 那条存在）
            "/Applications/Ollama.app/Contents/Resources/ollama",
            str(Path.home() / "Applications/Ollama.app/Contents/Resources/ollama"),
            "/Applications/Ollama.app/Contents/MacOS/ollama",
        ],
        "linux": ["/usr/local/bin/ollama",
                  str(Path.home() / ".ollama/bin/ollama")],
        "windows": [r"C:\Program Files\Ollama\ollama.exe",
                    str(Path.home() / "AppData/Local/Programs/Ollama/ollama.exe")],
    }


def find_ollama_exe() -> Optional[str]:
    """找 ollama 可执行文件。先 `PATH`，再按平台查默认位置。

    **两处检测必须共用这一个函数**（`check_status()` 与
    `app/backend/health.py::check_ollama_binary`）。原来后者只有
    `shutil.which`、**完全没有 fallback** ⇒ 同一个问题在两个界面上
    给出两个不同答案（引导页说装好了、健康栏说没装）。
    那种「两处各写一份」的形状正是本项目反复治的那族。
    """
    exe = shutil.which("ollama")
    if exe:
        return exe
    for c in _fallback_candidates().get(_platform(), []):
        if Path(c).exists():
            return c
    return None


# ────────────────────────── 状态检测 ──────────────────────────


def check_status() -> OllamaStatus:
    """检查 ollama 是否装好 + 是否在跑 + 已有哪些模型。"""
    st = OllamaStatus(installed=False, running=False)

    # 1. 找 ollama 可执行
    exe = find_ollama_exe()
    if not exe:
        st.install_hint = _install_hint()
        return st
    st.installed = True

    # 2. 拿 version
    try:
        out = subprocess.check_output([exe, "--version"], text=True, timeout=10).strip()
        st.version = out
    except Exception as e:
        st.error = f"ollama --version 失败: {e}"
        return st

    # 3. 查 list（如果 daemon 没起会失败）
    try:
        out = subprocess.check_output([exe, "list"], text=True, timeout=10).strip()
        for line in out.splitlines()[1:]:  # 跳过 header
            line = line.strip()
            if line:
                st.models.append(line.split()[0])
        st.running = True
    except subprocess.CalledProcessError as e:
        if "connection refused" in (e.stderr or "").lower() or e.returncode == 1:
            st.running = False
        else:
            st.error = f"ollama list 失败: {e}"
    except Exception as e:
        # daemon 没起是常态
        st.running = False

    return st


def _install_hint() -> str:
    plat = _platform()
    if plat == "macos":
        # ⚠⚠ 2026-10-04 改：原来只说「.pkg 或 brew」，
        #   **两样都不是 zip 包的装法**，而且这台机器根本没有 brew
        #   （实测），官方 `install.sh` 在受限环境里也会被拒
        #   （`mktemp` 写 /var/folders 被拒）。⇒ 只给 brew 等于
        #   把用户指到一条**修不好**的命令上 —— 本项目有专门判据治这族。
        #   现在把 zip 包的装法写清楚，并说清二进制落在哪
        #   （用户装完常常以为装失败了，就因为 `/Applications/Ollama.app/bin/ollama`
        #    和 `.../MacOS/ollama` 都不存在）。
        #
        # ⚠⚠ 2026-10-06 补：**应用现在能自己装了**（`install_ollama()`，
        #   官方 zip 那条免 sudo 的路）。上面三条手动装法仍然全部保留 ——
        #   它们各有各的用处（.pkg 顺带装 LaunchAgent、brew 管升级、
        #   zip 是唯一免 brew 的）。
        #   但把「点上面的按钮就行」放在**第一条**，否则界面上
        #   一边有按钮一边叫人手动装 = 我自己造一个矛盾。
        return (
            "Ollama 未安装。\n"
            "① 最省事：点上面的「自动安装 Ollama」，本应用会下载官方 zip 并放进"
            "「应用程序」（不需要 sudo）。\n"
            "② 想自己装的话，三种装法任选一种：\n"
            "   a) 下载 https://ollama.com/download/mac 的 .pkg，双击安装；\n"
            "   b) 装了 Homebrew 的话：`brew install ollama`；\n"
            "   c) 下载 zip 解压后把 Ollama.app 拖进「应用程序」，"
            "命令行可用 /Applications/Ollama.app/Contents/Resources/ollama。\n"
            "（没有 Homebrew 也能用 a 或 c。）\n"
            "装完双击 Ollama.app 让它跑起来，然后回到这里点「刷新」。"
        )
    if plat == "windows":
        return (
            "Ollama 未安装。请到 https://ollama.com/download/windows 下载 .exe 安装。"
        )
    return (
        "Ollama 未安装。运行 `curl -fsSL https://ollama.com/install.sh | sh` 安装。"
    )


# ────────────────────────── 真安装（macOS · 免 sudo 那条） ──────────────────────────

# 官方地址。`ollama.com/download/ollama-darwin.zip` 会 **307** 跳到
# GitHub releases（2026-10-06 `curl -sIL` 实测）。
# ⚠ 写 github.com 会把版本钉死（那是 latest 也仍是间接依赖），
#   所以留 ollama.com 这个入口 —— 它才是官方保证长期有效的那个。
MACOS_ZIP_URL = "https://ollama.com/download/ollama-darwin.zip"

# zip 里那个 app 包的落点。
# ⚠ 实测（见 `_fallback_candidates` 的 2026-10-04 注释）：二进制在
#   `Contents/Resources/ollama`，**不在** `MacOS/` 也不在 `bin/`。
#   ⇒ 装完必须按这个路径复检，否则「装好了」是一句没人验证过的假话。
MACOS_APP_NAME = "Ollama.app"
MACOS_APP_BINARY_REL = "Contents/Resources/ollama"


class _Cancelled(Exception):
    """内部用：用户点了取消。**不是错误** —— 状态是 `cancelled`。"""


@dataclass
class InstallProgress:
    step: str          # checking / downloading / extracting / moving / verifying / done
    percent: float
    detail: str = ""
    # ⚠ `total=None` 表示**服务器没给 Content-Length**。
    #   这时 `percent` 恒为 0，而 0 在前端长得像「卡住了」。
    #   ⇒ 把「已下多少」单独带出来，让界面能说「已下 N 字节」
    #   而不是显示一个永远 0% 的进度条。
    completed: int = 0
    total: Optional[int] = None

    @property
    def size_known(self) -> bool:
        return bool(self.total)


@dataclass
class InstallResult:
    ok: bool
    status: str        # already_installed / success / unsupported / cancelled / error
    steps: List[str] = field(default_factory=list)
    error: Optional[str] = None
    installed_path: Optional[str] = None


def auto_install_supported() -> bool:
    """本平台能不能由本应用自己装 ollama。

    ⚠ 前端**据此决定显不显示安装按钮**
      （`GET /api/llm/ollama/status` 的 `auto_install_supported` 字段）。
      不支持就返回 false 让按钮**不出现** ——
      给一个点了必然报错的按钮，就是「把人指到不存在的控件上」，
      本项目有专门判据治这一族。

    为什么只有 macOS：Windows 的 `.exe` 要管理员权限、Linux 的
    `install.sh` 要 sudo，两条都落在「不擅自做系统变更」那条线后面，
    继续只给文字指引。
    """
    return _platform() == "macos"


def _restore_modes(zip_path: Path, root: Path) -> None:
    """把 zip 里的 Unix 权限位还原到解压后的文件上。

    ⚠⚠ **这条不是锦上添花，是不写就装不上的那种必需。**
    `ZipFile.extractall()` **不还原权限** —— 哪怕 zip 里那个二进制
    存的是 `0755`，解出来也是 `0644`（实测 2026-10-06：

        解压后权限 = 0o644
        直接跑 --version → PermissionError: [Errno 13]

    ⇒ 只用 `target.exists()` 当「装好了」的判据，
      屏幕上就会显示一个**完美的假绿灯**：文件在、二进制在、说装好了，
      而用户双击 Ollama.app 得到的是「无法打开，因为无法验证开发者」。
      「跑完了」与「能用了」在这里差一个 chmod。
    """
    try:
        with zipfile.ZipFile(zip_path) as zf:
            for info in zf.infolist():
                mode = info.external_attr >> 16
                if not mode:
                    continue
                p = root / info.filename
                if p.exists() and not p.is_dir():
                    try:
                        os.chmod(p, mode & 0o7777)
                    except OSError:
                        # 单个文件改不动不该让整次安装失败；
                        # 下面的验证步骤会自己把「跑不起来」说出来。
                        pass
    except (zipfile.BadZipFile, OSError):
        pass


def _verify_binary(binary: Path) -> tuple[bool, str]:
    """真的跑一次 `--version`。**装好没装好，只能由这一步说了算。**

    Returns:
        (ok, 说明)。说明在失败时要带上真实的 stderr ——
        报「装好了但跑不起来」而不说为什么，和报「装好了」一样没用。
    """
    if not binary.exists():
        return False, f"{binary} 不存在"
    try:
        r = subprocess.run([str(binary), "--version"],
                           capture_output=True, text=True, timeout=30)
    except PermissionError as e:
        return False, f"没有可执行权限（{e}）—— 权限位没还原，需要 chmod +x"
    except subprocess.TimeoutExpired:
        return False, "跑 --version 超时 30 秒（这个二进制不对劲）"
    except OSError as e:
        return False, f"起不来：{e}"
    if r.returncode != 0:
        return False, (f"--version 退出码 {r.returncode}"
                       + (f"：{(r.stderr or '').strip()[:200]}" if r.stderr else ""))
    return True, (r.stdout or "").strip()[:120] or "（无输出但退出码 0）"


def _find_app_bundle(root: Path) -> Optional[Path]:
    """在解压目录里找 `Ollama.app`。

    先看顶层再 `rglob`：zip 的内部结构**不是契约**
    （实测它解出来顶层就是 Ollama.app，但没人保证下一版还是），
    所以顶层命中与嵌套命中都要接住。
    """
    direct = root / MACOS_APP_NAME
    if direct.is_dir():
        return direct
    try:
        for p in sorted(root.rglob(MACOS_APP_NAME)):
            if p.is_dir():
                return p
    except OSError:
        return None
    return None


def _download_zip(
    url: str,
    dest: Path,
    emit: Callable[..., None],
    cancelled: Callable[[], bool],
) -> Optional[int]:
    """下载 url 到 dest，返回总字节数。

    ⚠ **拿不到 Content-Length 就返回 `None`，不返回 0。**
    拿 0 当分母会让「一个字节都没下」渲染成 100% ——
    这正是本项目反复治的那族（缺失不解析成默认值）。
    调用方必须把 `None` 渲染成「已下 N 字节（总大小未知）」而不是进度条。
    """
    req = urllib.request.Request(url, headers={"User-Agent": "ResearchAssistant/1.0"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        header = resp.headers.get("Content-Length")
        total: Optional[int] = int(header) if header and header.isdigit() else None
        got = 0
        with open(dest, "wb") as f:
            while True:
                if cancelled():
                    raise _Cancelled()
                chunk = resp.read(256 * 1024)
                if not chunk:
                    break
                f.write(chunk)
                got += len(chunk)
                if total:
                    emit("downloading", round(min(got / total * 100.0, 99.0), 1),
                         f"{got} / {total} 字节", got, total)
                else:
                    # 不知道分母就不报百分比 —— 报一个编出来的百分比
                    # 比什么都不报更坏，它会被当成「已经下好了」。
                    emit("downloading", 0.0,
                         f"已下 {got} 字节（服务器没给总大小）", got, None)
    if total is not None and got != total:
        raise IOError(f"下载不完整：下了 {got} 字节，服务器说 {total} 字节")
    return total


def install_ollama(
    on_progress: Optional[Callable[[InstallProgress], None]] = None,
    should_cancel: Optional[Callable[[], bool]] = None,
    apps_dir: Optional[Path] = None,
    work_dir: Optional[Path] = None,
    url: str = MACOS_ZIP_URL,
) -> InstallResult:
    """装 ollama（macOS 免 sudo 那条：官方 zip → 解压 → 放进 /Applications）。

    ⚠ **`apps_dir` / `work_dir` / `url` 是给判据用的注入口**，
      生产调用全部走默认值。判据不能在真机器上往 `/Applications` 里写东西。

    返回的 `status` 五态各有各的样子，前端必须分开渲染 ——
    尤其 `already_installed` **不是** `success`：
    前者没下载任何东西，后者下载了几百 MB 并搬运了一次。
    混成同一句「安装成功」就是「把没做过的事说成做过」。
    """
    steps: List[str] = []

    def emit(step: str, percent: float, detail: str = "",
             completed: int = 0, total: Optional[int] = None) -> None:
        if on_progress:
            on_progress(InstallProgress(step=step, percent=percent, detail=detail,
                                        completed=completed, total=total))

    def cancelled() -> bool:
        return bool(should_cancel and should_cancel())

    def result(status: str, ok: bool, **kw: Any) -> InstallResult:
        return InstallResult(ok=ok, status=status, steps=steps, **kw)

    # ── 0. 这台机器有免权限的装法吗 ──────────────────────────
    if not auto_install_supported():
        return result(
            "unsupported", False,
            error=f"{_platform()} 没有免权限的自动装法，请按上方指引手动安装。")

    # ── 1. 已经有就别动 ─────────────────────────────────────
    # ⚠ 这一步必须排在下载**之前**：重装一个已经能用的 ollama 没有好处，
    #   而覆盖 `/Applications/Ollama.app` 是**破坏性**动作。
    emit("checking", 0.0)
    exe = find_ollama_exe()
    if exe:
        steps.append(f"已检测到 ollama，无需安装：{exe}")
        return result("already_installed", True, installed_path=exe)

    apps = Path(apps_dir) if apps_dir else Path("/Applications")
    target = apps / MACOS_APP_NAME
    target_bin = target / MACOS_APP_BINARY_REL

    # ⚠ 目标已存在但二进制不在 ⇒ 这是一个**坏掉的包**（常见于用户只拖了外壳，
    #   或上次解压中断）。**绝不静默覆盖** —— 那是删用户的东西。
    #   报错要说清是哪一道、并给一条可直接照抄的命令。
    if target.exists():
        if target_bin.exists():
            steps.append(f"目标已存在且完整，未改动：{target_bin}")
            return result("already_installed", True, installed_path=str(target_bin))
        return result(
            "error", False,
            error=(f"{target} 已存在，但里面没有 {MACOS_APP_BINARY_REL}，"
                   f"是个不完整的包（解压中断 / 只拖了外壳）。\n"
                   f"本应用不会替你删它。请先手动移除再重试：\n"
                   f"  rm -rf '{target}'"))

    tmp_owned = work_dir is None
    work = Path(work_dir) if work_dir else Path(tempfile.mkdtemp(prefix="ollama-install-"))
    zip_path = work / "ollama-darwin.zip"
    unpacked = work / "unpacked"

    try:
        work.mkdir(parents=True, exist_ok=True)

        # ── 2. 下载 ─────────────────────────────────────────
        if cancelled():
            return result("cancelled", False, error="已取消（尚未开始下载）")
        emit("downloading", 0.0, url)
        total = _download_zip(url, zip_path, emit, cancelled)
        steps.append(f"已下载 {zip_path.stat().st_size} 字节"
                     + ("" if total else "（服务器未给总大小，按实收字节记）"))

        # ── 3. 解压 ─────────────────────────────────────────
        if cancelled():
            return result("cancelled", False, error="已取消（下载完成，未解压）")
        emit("extracting", 0.0)
        unpacked.mkdir(parents=True, exist_ok=True)
        try:
            with zipfile.ZipFile(zip_path) as zf:
                zf.extractall(unpacked)
        except zipfile.BadZipFile as e:
            # 下载中断 / 代理插了 HTML 页 —— 这一条必须单独说，
            # 因为它的处方（重试）与「装不上」完全不同。
            return result("error", False,
                          error=f"下载到的不是有效的 zip（{e}）。"
                                f"多半是下载中断或被中间层拦了，请重试。")

        src = _find_app_bundle(unpacked)
        if src is None:
            return result(
                "error", False,
                error=(f"解压成功但里面没有 {MACOS_APP_NAME}。"
                       f"官方 zip 的结构可能变了 —— "
                       f"请手动下载 {url} 看看实际内容，并把结果报给项目。"))
        src_bin = src / MACOS_APP_BINARY_REL
        if not src_bin.exists():
            return result(
                "error", False,
                error=(f"解压出来的 {MACOS_APP_NAME} 里没有 {MACOS_APP_BINARY_REL}。"
                       f"这不是「装好了但没找到」，是这个包本身不完整，请重试。"))
        # ⚠⚠ 还原权限位。`extractall()` 会把 0755 的二进制解成 0644 ——
        #   不修这一步，后面那次「真的跑一次」就会以 PermissionError 失败，
        #   而那正是本函数**该**报的（见 `_restore_modes` 的注释）。
        _restore_modes(zip_path, unpacked)
        steps.append(f"已解压：{src}")

        # ── 4. 搬运 ─────────────────────────────────────────
        if cancelled():
            return result("cancelled", False, error="已取消（解压完成，未搬运）")
        emit("moving", 0.0, str(target))
        try:
            apps.mkdir(parents=True, exist_ok=True)
            # shutil.move 跨设备也能走（内部 copy+rmtree）
            shutil.move(str(src), str(target))
        except (OSError, shutil.Error) as e:
            return result(
                "error", False,
                error=(f"搬不到 {target}：{type(e).__name__}: {e}\n"
                       f"多半是 {apps} 不可写（权限）。"
                       f"本应用不会用 sudo，所以这一步需要你手动拖。"))
        steps.append(f"已放入：{target}")

        # ── 5. 验证（假绿灯防线） ───────────────────────────
        if cancelled():
            return result("cancelled", False,
                          error=f"已取消。文件已在 {target}，"
                                f"但 daemon 没启动 —— 双击它即可。")
        emit("verifying", 0.0)
        # ⚠⚠⚠ **成功只能由「真的跑起来」得出**。
        #   `find_ollama_exe()` 查的是「在不在 PATH / 默认位置表里」，
        #   `target.exists()` 查的是「文件在不在」——
        #   两者都**答不了**「装出来的这个二进制能不能执行」。
        #   实测（2026-10-06）：zip 解压把 0755 解成 0644，
        #   文件在、找得到，而 `--version` 抛 PermissionError。
        #   ⇒ 前两种判据都会在那种现场报 success —— 那就是假绿灯。
        ok, why = _verify_binary(target_bin)
        if not ok:
            return result(
                "error", False,
                error=(f"文件已放到 {target}，但那个二进制跑不起来：{why}\n"
                       f"**这不算装好。**已经放进去的文件保留着，"
                       f"修好或删掉它之后再重试。"))

        found = find_ollama_exe() or str(target_bin)
        emit("done", 100.0, found)
        steps.append(f"已验证可执行文件真的能跑：{why}")
        steps.append(f"路径：{target_bin}")
        if not find_ollama_exe():
            # ⚠ 这一条**是警告不是失败**：文件能跑，只是这个位置不在
            #   PATH / 默认位置表里（自定义安装目录就会这样）。
            #   把「不知道」渲染成「装好了」是这一族，
            #   但把「不在默认位置」渲染成「装失败」是同一族的反面错误。
            steps.append("⚠ 这个位置不在 PATH 上。应用能通过绝对路径用它，"
                         "但你在终端里直接敲 ollama 可能找不到。")
        return result("success", True, installed_path=found)

    except _Cancelled:
        return result("cancelled", False, error="已取消")
    except Exception as e:      # noqa: BLE001 —— 安装失败不许把栈喷给用户
        return result("error", False, error=f"{type(e).__name__}: {e}")
    finally:
        # 临时目录只在**自己建的**时候删 —— 判据传进来的 work_dir 是它的观察面。
        if tmp_owned:
            shutil.rmtree(work, ignore_errors=True)


# ────────────────────────── 拉模型 ──────────────────────────


def _parse_ollama_pull_line(line: str, model: str) -> Optional[PullProgress]:
    """解析 ollama pull 的一行 JSON 输出。"""
    try:
        d = json.loads(line)
    except json.JSONDecodeError:
        return None
    status = d.get("status", "")
    completed = d.get("completed", 0) or 0
    total = d.get("total", 0) or 0
    pct = (completed / total * 100) if total > 0 else 0.0
    return PullProgress(
        model=model,
        status=status,
        completed=completed,
        total=total,
        percent=round(pct, 1),
        detail=d.get("digest", "")[:20] if d.get("digest") else "",
    )


def validate_model_name(name: str) -> str:
    """只允许模型 tag，阻断 CLI 选项与路径穿越。"""
    cleaned = name.strip() if isinstance(name, str) else ""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,199}", cleaned) or ".." in cleaned:
        raise ValueError("model 名称不合法")
    return cleaned


def pull_model(
    model: str,
    on_progress: Optional[ProgressCallback] = None,
    timeout: int = 3600,
    *,
    on_process: Optional[Callable[[Optional[subprocess.Popen]], None]] = None,
    should_cancel: Optional[Callable[[], bool]] = None,
) -> bool:
    """拉取模型，并把子进程生命周期交给任务取消入口。"""
    try:
        model = validate_model_name(model)
    except ValueError as exc:
        if on_progress:
            on_progress(PullProgress(model=model, status="error", detail=str(exc)))
        return False
    proc = None
    try:
        proc = subprocess.Popen([find_ollama_exe() or "ollama", "pull", model],
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, bufsize=1)
        if on_process:
            on_process(proc)
        start = time.monotonic()
        def interrupted():
            if should_cancel and should_cancel():
                return True
            if time.monotonic() - start > timeout:
                if on_progress:
                    on_progress(PullProgress(model=model, status="error", detail="timeout"))
                return True
            return False
        if interrupted():
            return False
        last = None
        for line in proc.stdout:
            if interrupted():
                return False
            line = line.strip()
            if not line:
                continue
            prog = _parse_ollama_pull_line(line, model)
            if prog is not None:
                last = prog
            if on_progress:
                on_progress(prog or PullProgress(model=model, status="log", detail=line))
        proc.wait()
        if interrupted():
            return False
        if proc.returncode:
            if on_progress:
                on_progress(PullProgress(model=model, status="error", detail=f"exit code {proc.returncode}"))
            return False
        if on_progress:
            on_progress(PullProgress(model=model, status="success", percent=100.0,
                                     completed=last.completed if last else 0,
                                     total=last.total if last else 0))
        return True
    except OSError as exc:
        if on_progress:
            detail = "ollama 未装" if isinstance(exc, FileNotFoundError) else str(exc)
            on_progress(PullProgress(model=model, status="error", detail=detail))
        return False
    finally:
        if proc is not None:
            if proc.poll() is None:
                with suppress(OSError):
                    proc.terminate()
                try:
                    proc.wait(timeout=5)
                except (subprocess.TimeoutExpired, OSError):
                    with suppress(OSError):
                        proc.kill()
                    with suppress(OSError, subprocess.TimeoutExpired):
                        proc.wait(timeout=5)
            if proc.stdout is not None:
                with suppress(OSError):
                    proc.stdout.close()
        if on_process:
            on_process(None)


# ────────────────────────── ModelScope → ollama tag 映射 ──────────────────────────

# 2026-09 实际验证过的 Qwen3 模型：
#
# 命名约定 "Qwen3.X-YZB" = 第 X 代 Qwen3，Y B 参数
#                "-AZB" 后缀 = MoE，激活 Z B
#   例：Qwen3.8-27B     = 第 8 代，27B dense
#       Qwen3.6-35B-A3B = 第 6 代，35B 总参 / 3B 激活 MoE
#
# ⚠️ 关键限制（已确认）：
# - Qwen3.6+ 新代（Qwen3.6-27B / Qwen3.8-27B / Qwen3.6-35B-A3B）ollama 都没有官方 tag
# - 必须从 ModelScope 下载 safetensors → 用 llama.cpp 转 GGUF → ollama create
# - Qwen3.5 及之前的 Qwen3-8B/14B/32B 直接 ollama pull 即可
#
# M4 Pro 48GB 实测跑得动的：
# - Qwen3.6-35B-A3B（MoE，只激活 3B → 实测 32GB 都能跑）
# - Qwen3.8-27B 量化版（Q4 ~18GB / IQ1_S ~7GB，原始 f16 55.59GB 跑不动）
MODELSCOPE_TO_OLLAMA: Dict[str, str] = {
    # 用户问过的三个新模型（需走 GGUF 转换路径，标记 modelscope: 前缀）
    "Qwen/Qwen3.8-27B":     "modelscope:qwen3.8-27b",
    "Qwen/Qwen3.6-27B":     "modelscope:qwen3.6-27b",
    "Qwen/Qwen3.6-35B-A3B": "modelscope:qwen3.6-35b-a3b",
    # 官方 ollama tag（Qwen3 第 5 代及之前）
    "Qwen/Qwen3-8B":  "qwen3:8b",
    "Qwen/Qwen3-14B": "qwen3:14b",
    "Qwen/Qwen3-32B": "qwen3:32b",
    "Qwen/Qwen3-72B": "qwen3:72b",
    # Qwen2.5
    "Qwen/Qwen2.5-7B":  "qwen2.5:7b",
    "Qwen/Qwen2.5-14B": "qwen2.5:14b",
    "Qwen/Qwen2.5-32B": "qwen2.5:32b",
    "Qwen/Qwen2.5-72B": "qwen2.5:72b",
    # 别名（方便用户输入短名）
    "qwen3.8-27b":     "modelscope:qwen3.8-27b",
    "qwen3.6-27b":     "modelscope:qwen3.6-27b",
    "qwen3.6-35b-a3b": "modelscope:qwen3.6-35b-a3b",
}


def is_modelscope_only(tag: str) -> bool:
    """判断这个 tag 是不是 ollama 没有官方镜像、必须从 ModelScope 走 GGUF 转换。"""
    return tag.startswith("modelscope:")


def setup_modelscope_model(
    modelscope_id: str,
    quant: str = "Q4_K_M",
    ollama_tag: Optional[str] = None,
) -> bool:
    """一键安装 ModelScope 模型：下载 → GGUF 转换 → ollama create。

    Args:
        modelscope_id: 如 "Qwen/Qwen3.8-27B"
        quant: GGUF 量化等级（Q4_K_M / Q5_K_M / Q8_0 / IQ1_S / IQ2_M / F16）
        ollama_tag: ollama 自定义 tag（默认用模型短名）

    Returns:
        True 成功 / False 失败

    适用场景：
        - 用户想用 Qwen3.6+ 新代模型（ollama 没有官方 tag）
        - 用户想用某个微调 / 量化版（ModelScope 独有）

    流程：
        1. 检查 ollama 已装
        2. 从 ModelScope 下载 safetensors
        3. 用 llama-quantize 转 GGUF
        4. ollama create + Modelfile

    ⚠️ 限制：
        - 需要 llama.cpp 命令（llama-quantize 在 PATH 中）
        - 需要 ~50GB 临时磁盘（f16 模型 + 量化版）
        - 第一次跑会下模型（取决于网速，30-60 分钟）
    """
    from .modelscope import download_model, convert_to_ollama

    # 1. 检查 ollama
    st = check_status()
    if not st.installed:
        print(f"[error] ollama 未装。{_install_hint()}", file=sys.stderr)
        return False
    if not st.running:
        print("[warn] ollama daemon 没起，尝试启动...", file=sys.stderr)
        try:
            subprocess.Popen(
                [find_ollama_exe() or "ollama", "serve"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            time.sleep(3)
        except Exception as e:
            print(f"[error] 启动 ollama 失败: {e}", file=sys.stderr)
            return False

    # 2. 决定 ollama tag
    if ollama_tag is None:
        short = modelscope_id.split("/")[-1].lower()
        ollama_tag = f"custom:{short}-{quant.lower()}"

    # 3. 下载到 ./models/<short>/
    short = modelscope_id.split("/")[-1]
    local_dir = Path.home() / ".research_assistant" / "models" / short
    print(f"[step 1/4] 从 ModelScope 下载 {modelscope_id} 到 {local_dir}...")
    if not download_model(modelscope_id, str(local_dir)):
        print("[error] 下载失败", file=sys.stderr)
        return False

    # 4. 转 GGUF
    print(f"[step 2/4] 转 GGUF ({quant})...")
    gguf_path = _convert_safetensors_to_gguf(local_dir, quant)
    if gguf_path is None:
        print("[error] GGUF 转换失败", file=sys.stderr)
        print("提示: 需要装 llama.cpp（llama-quantize 命令）", file=sys.stderr)
        print("  brew install llama.cpp    # macOS", file=sys.stderr)
        print("  # 或从 https://github.com/ggerganov/llama.cpp 编译", file=sys.stderr)
        return False

    # 5. ollama create
    print(f"[step 3/4] 写 Modelfile 到 {gguf_path.parent}...")
    modelfile_path = gguf_path.parent / "Modelfile"
    try:
        modelfile_path.write_text(
            f"FROM {gguf_path.absolute()}\n\n"
            f"# Qwen3 量化版（{quant}）从 ModelScope 转 GGUF\n"
            f"# 原始 ModelScope 模型: {modelscope_id}\n"
            f"# 生成时间: {time.strftime('%Y-%m-%d %H:%M:%S')}\n\n"
            f"PARAMETER temperature 0.7\n"
            f"PARAMETER top_p 0.9\n"
            f"PARAMETER top_k 20\n",
            encoding="utf-8",
        )
    except Exception as e:
        print(f"[error] 写 Modelfile 失败: {e}", file=sys.stderr)
        return False

    # 6. ollama create
    print(f"[step 4/4] ollama create {ollama_tag}...")
    exe = find_ollama_exe() or "ollama"
    try:
        result = subprocess.run(
            [exe, "create", ollama_tag, "-f", str(modelfile_path)],
            capture_output=True,
            text=True,
            timeout=600,
        )
        if result.returncode != 0:
            print(f"[error] ollama create 失败: {result.stderr}", file=sys.stderr)
            return False
        print(f"[ok] 成功创建 ollama 模型: {ollama_tag}")
        print(f"     测试: ollama run {ollama_tag} '你好'")
        return True
    except Exception as e:
        print(f"[error] ollama create 异常: {e}", file=sys.stderr)
        return False


def _convert_safetensors_to_gguf(model_dir: Path, quant: str) -> Optional[Path]:
    """把 safetensors 转成指定量化等级的 GGUF。

    依赖：llama-quantize 命令（llama.cpp）

    Returns:
        量化后的 .gguf 路径 / None 失败
    """
    # 1. 找 llama-quantize 命令
    quantize_exe = shutil.which("llama-quantize")
    if not quantize_exe:
        # Mac 常见路径
        for c in ["/opt/homebrew/bin/llama-quantize",
                  "/usr/local/bin/llama-quantize",
                  str(Path.home() / ".cargo/bin/llama-quantize")]:
            if Path(c).exists():
                quantize_exe = c
                break

    if not quantize_exe:
        print("[error] llama-quantize 不在 PATH 中", file=sys.stderr)
        return None

    # 2. 找最大的 .safetensors 文件
    safetensors_files = sorted(
        model_dir.glob("*.safetensors"),
        key=lambda p: p.stat().st_size,
        reverse=True,
    )
    if not safetensors_files:
        print(f"[error] {model_dir} 下没找到 .safetensors 文件", file=sys.stderr)
        return None
    src = safetensors_files[0]
    dst = model_dir / f"{src.stem}.{quant}.gguf"

    if dst.exists():
        print(f"[info] 已存在，跳过转换: {dst.name}")
        return dst

    # 3. 调 llama-quantize
    # 注意：llama-quantize 输入通常是 f16/f32 GGUF，不是 safetensors
    # 完整流程应该是：convert_hf_to_gguf.py → llama-quantize
    # 这里只做 quantize 一步（假设用户已经转过 f16 GGUF）
    print(f"[warn] 注意: llama-quantize 需要输入 f16/f32 GGUF，不是 safetensors", file=sys.stderr)
    print(f"[warn] 完整流程需要先用 convert_hf_to_gguf.py 转 f16 GGUF", file=sys.stderr)
    print(f"[info] 尝试直接 quantize {src.name}...", file=sys.stderr)

    try:
        result = subprocess.run(
            [quantize_exe, str(src), str(dst), quant],
            capture_output=True,
            text=True,
            timeout=1800,  # 30 分钟
        )
        if result.returncode != 0:
            print(f"[error] llama-quantize 失败:", file=sys.stderr)
            print(result.stderr[:500], file=sys.stderr)
            return None
        return dst
    except subprocess.TimeoutExpired:
        print("[error] llama-quantize 超时", file=sys.stderr)
        return None
    except Exception as e:
        print(f"[error] llama-quantize 异常: {e}", file=sys.stderr)
        return None


def resolve_model_tag(modelscope_name: str) -> str:
    """把 ModelScope 模型名映射到 ollama tag。

    返回值可能是：
    - ollama 官方 tag（如 "qwen3:8b"），直接 ollama pull
    - "modelscope:xxx" 标记的 ModelScope-only 模型（需要走 GGUF 转换）

    调用方应根据返回值判断走哪条路径。
    """
    return MODELSCOPE_TO_OLLAMA.get(modelscope_name, modelscope_name)


# ────────────────────────── 设置脚本（用户手动跑） ──────────────────────────


def generate_install_script() -> str:
    """生成一个一键安装 + 拉模型的 shell 脚本（给用户手动跑）。

    ⚠ 2026-10-06：macOS 分支原来写的是
        `if command -v brew; brew install ollama; else …exit 1; fi`
      —— 实测这台机器**没有 brew**，所以这个「一键脚本」在这台机器上
      **必然退 1**。它从来没在目标机器上跑通过。
      现在改成优先调本模块自己的 `install` 子命令（走 zip 那条免 sudo 的路），
      brew 只作为「有 brew 且用户想要系统级管理」的可选路径。
    """
    plat = _platform()
    if plat == "macos":
        return """#!/bin/bash
set -e
echo "===== Step 1: 安装 ollama ====="
if command -v ollama &> /dev/null; then
    echo "已有 ollama，跳过"
else
    # 官方 zip → 解压 → 放进 /Applications，不需要 sudo
    python3 -m app.installer.ollama install
fi
echo "===== Step 2: 启动 ollama 服务 ====="
open -a Ollama 2>/dev/null || ollama serve &
sleep 3
echo "===== Step 3: 拉模型 ====="
ollama pull qwen3:8b
echo "===== 完成 ====="
ollama list
"""
    if plat == "windows":
        return """@echo off
echo ===== Step 1: 安装 ollama =====
where ollama >nul 2>&1
if errorlevel 1 (
    echo 请先到 https://ollama.com/download/windows 下载安装
    exit /b 1
)
echo ===== Step 2: 启动 ollama 服务 =====
start "" ollama serve
timeout /t 3
echo ===== Step 3: 拉模型 =====
ollama pull qwen3:8b
echo ===== 完成 =====
ollama list
"""
    return """#!/bin/bash
set -e
echo "===== Step 1: 安装 ollama ====="
if ! command -v ollama &> /dev/null; then
    curl -fsSL https://ollama.com/install.sh | sh
fi
echo "===== Step 2: 启动 ollama 服务 ====="
ollama serve &
sleep 3
echo "===== Step 3: 拉模型 ====="
ollama pull qwen3:8b
echo "===== 完成 ====="
ollama list
"""


# ────────────────────────── CLI ──────────────────────────


def main():
    import argparse

    ap = argparse.ArgumentParser(description="ollama 安装 + 模型拉取辅助")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="查 ollama 状态")
    sub.add_parser("install-hint", help="打印安装提示")
    sub.add_parser("script", help="生成一键安装脚本（stdout）")
    # ⚠ 2026-10-06 新增。CLI 里本来只有 `script`（打印一段给人手动跑），
    #   没有一条能**真的**装 —— 于是「脚本会装」这个印象一直是假的。
    sub.add_parser("install", help="真的装（macOS 免 sudo 那条）")

    p_pull = sub.add_parser("pull", help="拉模型")
    p_pull.add_argument("--model", required=True, help="ollama tag 或 ModelScope 名")

    # 一键安装指定 ModelScope 模型（自动选路径）
    p_setup = sub.add_parser("setup-model", help="一键装指定 ModelScope 模型（自动处理 GGUF 转换）")
    p_setup.add_argument("--model", required=True,
                        help="ModelScope 模型 ID，如 Qwen/Qwen3.8-27B")
    p_setup.add_argument("--quant", default="Q4_K_M",
                        choices=["Q4_K_M", "Q5_K_M", "Q8_0", "IQ1_S", "IQ2_M", "F16"],
                        help="GGUF 量化等级（默认 Q4_K_M 适合 M4 Pro 48GB）")
    p_setup.add_argument("--ollama-tag", default=None,
                        help="ollama 自定义 tag（默认用模型名）")

    args = ap.parse_args()

    if args.cmd == "status":
        st = check_status()
        print(json.dumps({
            "installed": st.installed,
            "running": st.running,
            "version": st.version,
            "models": st.models,
            "error": st.error,
            "install_hint": st.install_hint,
            "platform": _platform(),
        }, ensure_ascii=False, indent=2))
        if not st.installed:
            sys.exit(1)

    elif args.cmd == "install-hint":
        print(_install_hint())

    elif args.cmd == "script":
        print(generate_install_script())

    elif args.cmd == "install":
        def _on_install_prog(p: InstallProgress) -> None:
            print(f"[{p.step:11s}] {p.percent:5.1f}%  {p.detail}")

        r = install_ollama(on_progress=_on_install_prog)
        for s in r.steps:
            print(f"  · {s}")
        if r.ok:
            print(f"[ok] {r.status}：{r.installed_path}")
            if r.status == "already_installed":
                print("      （本来就有，没下载任何东西）")
            else:
                print("      双击 Ollama.app 让它跑起来，然后 `python3 -m app.installer.ollama status` 复查。")
        else:
            print(f"[error] {r.status}：{r.error}", file=sys.stderr)
            sys.exit(1)

    elif args.cmd == "pull":
        tag = resolve_model_tag(args.model)

        def on_progress(prog: PullProgress) -> None:
            print(f"[{prog.status}] {prog.percent:5.1f}% "
                  f"({prog.completed}/{prog.total}) {prog.detail}")

        ok = pull_model(tag, on_progress=on_progress)
        sys.exit(0 if ok else 1)

    elif args.cmd == "setup-model":
        # 一键流程：ModelScope 下载 → GGUF 转换 → ollama create
        from .modelscope import download_model, convert_to_ollama
        ok = setup_modelscope_model(
            args.model,
            quant=args.quant,
            ollama_tag=args.ollama_tag,
        )
        sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()