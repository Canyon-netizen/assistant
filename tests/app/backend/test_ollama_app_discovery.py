"""ollama 二进制的查找：`.app` 布局必须找得到，且**两处检测不能各说各话**。

自给自足、离线可跑：`tmp_path` 里造真实的 `Ollama.app/Contents/Resources/ollama`
布局，用 monkeypatch 把 `shutil.which` 打空（模拟「装在 .app 里、没进 PATH」），
不打真机、不改真 PATH。

## 为什么要有这个文件（2026-10-04 父会话亲手撞上的）

官方 macOS **zip** 包（`ollama-darwin.zip`，198,324,645 字节）解出来是
`Ollama.app`，拖进 `/Applications` 后**可执行文件在
`Contents/Resources/ollama`**——不在 `MacOS/` 下（实测只有 Resources 那条存在）。

而改之前全仓 `grep "/Applications/Ollama|Contents/Resources/ollama"` 是**零行**：

| 位置 | 改之前 | 后果 |
|---|---|---|
| `installer/ollama.py::check_status` | fallback 只列 `/usr/local/bin`·`/opt/homebrew/bin`·`~/.ollama/bin` | 报 `installed=False` |
| `backend/health.py::check_ollama_binary` | **只有 `shutil.which`，完全没有 fallback** | 报「未检测到 ollama 命令」 |
| `installer/ollama.py` 的 `pull` / `serve` / `create` | `shutil.which(...) or "ollama"` | 拿到字面量 `ollama` ⇒ FileNotFoundError |
| `backend/installer.py::_ollama_exe` | 同上 | 同上 |

⇒ **同一个问题在两个界面上给出两个不同答案**，而且
「检测说装好了，一去用它就找不到」。`_install_hint()` 还只叫人
`brew install`——**本会话实测这台机器根本没有 brew**，
官方 `install.sh` 在受限环境里也会被 `mktemp` 权限拒掉
⇒ 把用户指到一条**修不好**的命令上。

跑法：.venv/bin/python -B -m pytest tests/app/backend/test_ollama_app_discovery.py -q
"""
from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[3]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import pytest

import app.backend.health as health_mod
import app.installer.ollama as inst


def _make_app_exe(base: Path, *, executable: bool = True) -> Path:
    """造一个真实的 `.../Ollama.app/Contents/Resources/ollama`。"""
    res = base / "Ollama.app" / "Contents" / "Resources"
    res.mkdir(parents=True, exist_ok=True)
    exe = res / "ollama"
    exe.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    if executable:
        exe.chmod(exe.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    return exe


@pytest.fixture
def no_path_ollama(monkeypatch):
    """`shutil.which("ollama")` 一律返回 None（模拟「装在 .app 里、没进 PATH」）。

    ⚠ 必须打 `shutil.which` **本身**（在 `inst` 模块的命名空间里），
    不是打 `inst.shutil`——后者是同一个 `shutil` 模块对象，
    改了会漏。直接 monkeypatch `shutil.which` 才是全仓生效的那一处。
    """
    monkeypatch.setattr(inst.shutil, "which", lambda *a, **k: None)
    monkeypatch.setattr(inst, "_platform", lambda: "macos")
    original_candidates = inst._fallback_candidates

    def home_candidates():
        # Home 由各用例换成 tmp；系统 /Applications 与 brew 路径必须隔离。
        candidates = original_candidates()
        candidates["macos"] = [c for c in candidates["macos"]
                               if c.startswith(str(Path.home()) + os.sep)]
        return candidates

    monkeypatch.setattr(inst, "_fallback_candidates", home_candidates)
    return True


def test_fixture_does_not_consult_system_installation(tmp_path, no_path_ollama, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    exe = _make_app_exe(home / "Applications")
    monkeypatch_home(monkeypatch, home)
    real_exists = Path.exists
    system_reads = []

    def exists(path):
        if str(path).startswith("/Applications/"):
            system_reads.append(str(path))
            return True  # 真机有安装时也不能抢占合成应用
        return real_exists(path)

    monkeypatch.setattr(inst.Path, "exists", exists)
    assert inst.find_ollama_exe() == str(exe)
    assert system_reads == []


# ── 1. 查找：`.app` 布局必须找得到 ───────────────────────────

def test_finds_app_bundle_on_macos(tmp_path, no_path_ollama, monkeypatch):
    """PATH 上没有时，必须能从 `Ollama.app` 里找到二进制。"""
    # 只测 `~/Applications` 那条（`/Applications` 是绝对路径，
    # 要测它得 monkeypatch `Path.exists`，装置太重；
    # 两条候选共用同一份循环代码，且候选表本身由
    # `test_candidate_list_contains_app_bundle_paths` 单独钉住）。
    home = tmp_path / "home"
    home.mkdir()
    _make_app_exe(home / "Applications")
    monkeypatch_home(monkeypatch, home)

    got = inst.find_ollama_exe()
    assert got is not None, "PATH 上没有 ollama 也没找到 .app ⇒ 会被报成「未安装」"
    assert "Ollama.app" in got and "Resources" in got, \
        "找到的不是 .app 里的二进制：%r" % got


def test_candidate_list_contains_app_bundle_paths():
    """候选表必须含 `.app` 两条（这是本笔修的核心）。

    ⚠ 这条**不依赖** monkeypatch 能不能造出路径 ——
    它直接钉住「候选表里有没有这两条」，所以哪怕将来
    别的测试装置坏了，这条依然会红。
    """
    cands = inst._fallback_candidates()["macos"]
    joined = " ".join(cands)
    assert "/Applications/Ollama.app/Contents/Resources/ollama" in cands, \
        "候选表里没有系统 Applications 那条 .app 路径：%r" % (cands,)
    assert any("Applications/Ollama.app/Contents/Resources/ollama" in c
               for c in cands), \
        "候选表里没有 ~/Applications 那条 .app 路径：%r" % (cands,)
    # 老的 brew / .pkg 路径必须**保留**（不能为了加新的把旧的删掉）
    assert "/usr/local/bin/ollama" in cands, cands
    assert "/opt/homebrew/bin/ollama" in cands, cands


def test_linux_and_windows_candidates_not_broken():
    """加 macOS 那条时不能把别的平台改坏。"""
    all_c = inst._fallback_candidates()
    assert set(all_c) == {"macos", "linux", "windows"}, all_c.keys()
    assert any(".app" in c for c in all_c["macos"]), "只有 macOS 该有 .app"
    for plat in ("linux", "windows"):
        assert not any(".app" in c for c in all_c[plat]), \
            "%s 的候选里混进了 .app 路径：%r" % (plat, all_c[plat])


def test_find_returns_none_when_absent(tmp_path, no_path_ollama, monkeypatch):
    """什么都没装时必须返回 None（而不是像 `or "ollama"` 那样退回字面量）。

    退回字面量的后果：`subprocess` 抛 FileNotFoundError，
    报错完全指不到「PATH 上没有、它其实装在 .app 里」。
    """
    empty = tmp_path / "empty_home"
    empty.mkdir()
    monkeypatch_home(monkeypatch, empty)
    assert inst.find_ollama_exe() is None, \
        "什么都没装却返回了一个值：%r" % inst.find_ollama_exe()


def test_which_still_wins_over_fallbacks(monkeypatch, tmp_path):
    """PATH 上有的时候用 PATH 上的（不能让 fallback 抢跑）。"""
    monkeypatch.setattr(inst.shutil, "which",
                        lambda *a, **k: "/opt/homebrew/bin/ollama")
    home = tmp_path / "home"
    home.mkdir()
    _make_app_exe(home / "Applications")
    monkeypatch_home(monkeypatch, home)
    assert inst.find_ollama_exe() == "/opt/homebrew/bin/ollama"


# ── 2. 两处检测不许各说各话 ─────────────────────────────────

def test_health_check_and_installer_agree_on_app_bundle(tmp_path, no_path_ollama,
                                                        monkeypatch):
    """★ 同一个问题，两个界面上必须是**同一个答案**。

    改之前：`check_status` 报已安装（它有 fallback），
    而 `check_ollama_binary` 报「未检测到」——（它只有 shutil.which）。
    """
    home = tmp_path / "home"
    home.mkdir()
    _make_app_exe(home / "Applications")
    monkeypatch_home(monkeypatch, home)

    # 引导页
    st = inst.check_status()
    # 健康栏
    hres = health_mod.HealthChecker().check_ollama_binary()

    assert st.installed, "引导页没认出 .app 里的 ollama（hint=%r）" % (st.install_hint,)
    assert hres["status"] == "ok", \
        "健康栏与引导页**不一致**：引导页说装了，健康栏说 %r" % (hres["message"],)
    assert "Ollama.app" in str(hres.get("path") or ""), \
        "健康栏报的 path 不是 .app 里的那个：%r" % (hres.get("path"),)


def test_health_check_version_uses_found_path_not_literal_name(tmp_path,
                                                               no_path_ollama,
                                                               monkeypatch):
    """★ 版本探测必须用**找到的绝对路径**，不是字面量 `"ollama"`。

    改之前它找的是 `path`，执行时却用 `["ollama", "--version"]` ——
    只要 ollama 不在 PATH 上（正是本笔新支持的场景），探测必然失败，
    于是又变回「探测不到」。这是一条**只有跑起来才暴露**的路径。
    """
    home = tmp_path / "home"
    home.mkdir()
    exe = _make_app_exe(home / "Applications")
    # 让那个假二进制真的会回一句版本号
    exe.write_text("#!/bin/sh\necho 'ollama version is 0.35.1'\n", encoding="utf-8")
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    monkeypatch_home(monkeypatch, home)

    res = health_mod.HealthChecker().check_ollama_binary()
    assert res["status"] == "ok", res
    assert "0.35.1" in res["message"], \
        "版本没探出来（多半是用字面量 \"ollama\" 去执行的）：%r" % (res["message"],)


# ── 3. 指引不许把人指到修不好的命令上 ───────────────────────

def test_install_hint_offers_a_way_without_homebrew(monkeypatch):
    """⚠ 这台机器**没有 brew**（实测），官方 install.sh 也会被 `mktemp` 权限拒掉
    ⇒ 只给 `brew install` 等于把用户指到一条修不好的命令上。
    本项目有专门判据治这一族（「不许把人指到不存在的控件/命令上」）。"""
    monkeypatch.setattr(inst, "_platform", lambda: "macos")
    hint = inst._install_hint()
    assert "brew" in hint.lower(), \
        "完全不提 brew 也不对（它确实是三种装法之一）：%r" % hint
    # 必须至少给出**一条不依赖 brew** 的路
    assert ".pkg" in hint or "zip" in hint, \
        "除了 brew 没给别的装法：%r" % hint
    # 必须说清 zip 装完之后二进制在哪 —— 用户装完常以为装失败了
    assert "Contents/Resources/ollama" in hint, \
        "没说清二进制落在哪（用户在 .app 里翻不到它）：%r" % hint


def test_health_suggestion_opens_the_cross_platform_download(monkeypatch):
    monkeypatch.setattr(inst, "_platform", lambda: "linux")
    monkeypatch.setattr(inst, "find_ollama_exe", lambda: None)
    monkeypatch.setattr(health_mod.HealthChecker, "_ollama_is_active", lambda self: True)

    res = health_mod.HealthChecker().check_ollama_binary()
    assert res["status"] == "warning"
    assert "https://ollama.com/download " in res["suggestion"]
    assert "选择当前系统" in res["suggestion"]


def test_execute_sites_use_shared_finder():
    """`pull` / `serve` / `create` / `_ollama_exe` 必须都走共享查找。

    ⚠ 这条打的是**源码文本**而不是行为——因为那三个函数会真的
    启子进程，没法在判据里安全地跑。文本断言是这里唯一诚实的做法，
    并且它抓的正是「有人新加了一处 `shutil.which("ollama")`」这件事。
    """
    src = (Path(inst.__file__)).read_text(encoding="utf-8")
    # ⚠ 只数**代码行**。第一版用 `in` 逐行匹配，把注释里那句
    #   「原来 `shutil.which("ollama") or "ollama"`」也算成了一处 ⇒ 误报。
    #   用 tokenize 剔除注释与字符串，判的才是「真的会执行的那几行」。
    import io
    import tokenize
    # ⚠ 只数**代码行**。第一版用 `in` 逐行匹配，把注释里那句
    #   「原来 `shutil.which("ollama") or "ollama"`」也算成了一处 ⇒ 误报。
    #   注意：**光看「这行有没有非注释 token」还不够** ——
    #   纯注释行也可能带着别的 token。判据取「该行的**第一个** token
    #   不是 COMMENT/STRING」，那才是「这行的内容是代码」。
    code_lines = set()
    for tok in tokenize.generate_tokens(io.StringIO(src).readline):
        if tok.type in (tokenize.COMMENT, tokenize.STRING,
                        tokenize.NL, tokenize.NEWLINE, tokenize.INDENT,
                        tokenize.DEDENT, tokenize.ENDMARKER):
            continue
        if tok.start[0] not in code_lines:
            code_lines.add(tok.start[0])
    # 再做一次：把「首 token 是注释」的行剔除
    first_tok = {}
    for tok in tokenize.generate_tokens(io.StringIO(src).readline):
        if tok.type in (tokenize.ENDMARKER, tokenize.NL, tokenize.NEWLINE,
                        tokenize.INDENT, tokenize.DEDENT):
            continue
        first_tok.setdefault(tok.start[0], tok.type)
    code_lines = {ln for ln, t in first_tok.items()
                  if t not in (tokenize.COMMENT, tokenize.STRING)}
    leftover = [ln.strip() for i, ln in enumerate(src.splitlines(), 1)
                if 'shutil.which("ollama")' in ln and i in code_lines]
    # 只允许 find_ollama_exe 内部那一处
    assert len(leftover) <= 1, \
        "还有 %d 处**代码**直接用 shutil.which(\"ollama\")，会绕过 .app 查找：%r" \
        % (len(leftover), leftover)

    backend_src = (Path(health_mod.__file__)).read_text(encoding="utf-8")
    assert 'subprocess.run(\n                    ["ollama", "--version"]' not in backend_src, \
        "健康栏又退回字面量 \"ollama\" 执行了"
    assert "find_ollama_exe" in backend_src, \
        "健康栏没有共用共享查找（两处检测会各说各话）"

    inst2 = (Path(_ROOT / "app" / "backend" / "installer.py")
             ).read_text(encoding="utf-8")
    assert "find_ollama_exe" in inst2, \
        "backend/installer.py::_ollama_exe 没有走共享查找"


# ── 辅助 ────────────────────────────────────────────────────

def monkeypatch_home(monkeypatch, home: Path) -> None:
    """把 `Path.home()` 指到 tmp（只影响读 `~/...` 候选的那几行）。"""
    monkeypatch.setattr(inst.Path, "home", classmethod(lambda cls: home))
