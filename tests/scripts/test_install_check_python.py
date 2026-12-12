# -*- coding: utf-8 -*-
"""`tests/scripts/test_install_check_python.py` — 安装前的解释器自检不许**读错行**

## 为什么要有这个文件（2026-10-12 实测抓到）

用户真要跑 `install_arxiv_pull.py install` 时，第一眼看到的是
`_check_python()` 的输出。而它长这样：

    解释器 …/.venv/bin/python（Python warning: The `fitz` API is deprecated
    and will be removed in future. Use `import pymupdf` instead.）
      · 3.11.15

⚠⚠ **「Python 版本号」里是一行警告**，而「依赖」那行是**版本号本身**。

机制：被测脚本里有 `import fitz`，而 **PyMuPDF 的弃用提示走 stdout**
（不是 stderr）⇒ 它排在 `print(sys.version…)` 之前 ⇒ `lines[0]` 是警告、
`lines[1]` 是版本、真正的 `mods` 行在 `lines[2]` —— 而代码**只读到 `lines[1]`**。

⇒ 后果：**PyMuPDF 装好的时候反而报不出它**，而读起来像出了故障。
⚠ 讽刺的是：只有**没装** fitz 时（不产生警告）输出才正常 ⇒
   这道自检恰恰在**它该正常工作的那个分支上失灵**。

修法：输出改成**带 `@@VER@@` / `@@MODS@@` 前缀**，解析只认带前缀的行，
⇒ 被测程序往 stdout 打什么都影响不到解析。

## 判据强度说明

⚠ 不联网、不写 LaunchAgents；只跑 `_check_python`（它是一次 `subprocess`）。
⚠ 用**真解释器**跑（venv 与一个已知缺 fitz 的），
  因为缺陷的成因就是「那个解释器的 stdout 上多了一行」——
  用假解释器模拟不出这个成因。
"""
from __future__ import annotations

import importlib.util
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
INSTALLER = ROOT / "scripts" / "papers" / "install_arxiv_pull.py"


@pytest.fixture()
def m():
    spec = importlib.util.spec_from_file_location("_iap", str(INSTALLER))
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_iap"] = mod
    spec.loader.exec_module(mod)
    return mod


def _txt(lines):
    return "\n".join(lines)


# ── C1/C2 解释器正常时必须**报得出** PyMuPDF ──────────────────────────

def test_C1_依赖齐全时必须报出fitz(m):
    """⚠ 本条就是那个 bug 的正面对立面。

    缺陷版本下，`import fitz` 产生的弃用警告占了 `lines[0]`，
    `mods` 落到 `lines[2]` 而无人读取 ⇒ **这里必然失败**。
    """
    out = _txt(m._check_python(sys.executable))
    assert "fitz(PyMuPDF)" in out, out
    assert "缺 fitz" not in out, out


def test_C2_版本号那一栏必须是真版本号(m):
    """⚠ 版本号里混进任何解释器的 stdout 噪声都是错的
    （本例是 PyMuPDF 那行 Deprecation warning）。"""
    out = m._check_python(sys.executable)
    head = out[0]
    assert head.startswith("解释器 "), head
    assert "（Python " in head and head.rstrip().endswith("）"), head
    v = head.split("（Python ", 1)[1].rstrip("）")
    assert v[0].isdigit() and "." in v, \
        "「Python 版本」那一栏不是版本号，而是：%r" % v


# ── C3 排除对照：缺 fitz 时**必须**报出来（这道闸不能被修坏）────────

@pytest.fixture()
def no_fitz_python(tmp_path):
    """造一个**真的**装不下 PyMuPDF 的解释器。

    ⚠⚠⚠ 第一版这里写的是「用 `/usr/bin/python3` 当缺 fitz 的替身」——
    **那是个事实错误，本机实测推翻了它**：

        /usr/bin/python3 → Python 3.9.6
        import fitz → OK（~/Library/Python/3.9/lib/python/site-packages/fitz）

    ⇒ 本机**两个**解释器（venv 3.11 与系统 3.9）**都装了** PyMuPDF
    ⇒ 「缺 fitz」分支在本机**从未被走到过** ⇒ 那条判据是**恒绿**，
    而我以为它在守着闸门。

    ⇒ 改用 `PYTHONPATH` 注入一个会 `raise ImportError` 的 `fitz` 垫片。
    这不是「伪造输出」：被测脚本真的执行了 `import fitz` 且真的抛了
    `ImportError`，走的是**与真缺依赖完全相同**的那条 `except` 分支
    （理由不同，控制流相同）。
    ⚠ 且不依赖机器上装了什么解释器 —— 换台机器照样成立。
    """
    blk = tmp_path / "blk"
    blk.mkdir()
    (blk / "fitz.py").write_text(
        "raise ImportError('blocked on purpose')\n", encoding="utf-8")
    fake = tmp_path / "nofitz_python"
    fake.write_text(
        "#!/bin/sh\nPYTHONPATH=%s exec %s \"$@\"\n"
        % (shlex.quote(str(blk)), shlex.quote(sys.executable)),
        encoding="utf-8")
    fake.chmod(0o755)
    return fake


def test_C3_缺fitz时必须报出且只报出它(m, no_fitz_python):
    """⚠⚠ 排除对照：`install` 的硬闸是
    `if any("缺 fitz" in line for line in report)`。
    修 C1 时若把这条修没了，等于**把闸门拆了**。

    ⚠ 顺带钉住「垫片只挡 fitz、别把 sqlite3 一起挡了」——
    否则一个「什么 import 都失败」的替身也能让这条变绿（恒绿）。
    """
    out = _txt(m._check_python(str(no_fitz_python)))
    assert "缺 fitz" in out, out
    assert "fitz(PyMuPDF)" not in out, out
    assert any(line.startswith("  · sqlite3") for line in out.splitlines()), out
    # ⚠ 版本号那栏在负控上也必须正常（噪声没有把它顶掉）
    v = out.splitlines()[0].split("（Python ", 1)[1].rstrip("）")
    assert v[0].isdigit() and "." in v, out


# ── C4 输出解析不许被 stdout 噪声顶掉 ────────────────────────────────

def test_C4_stdout上的噪声不许顶掉解析(m, tmp_path):
    """⚠ 合成一条「解释器在 `print` 之前先吐一行」的替身：
    那正是 PyMuPDF 的行为。判据必须证明解析**不被行号牵着走**。

    ⚠ 替身必须自己真的在 stdout 上打一行 —— 否则这条测的是
    「没噪声时正常」，而那本来就是好的。

    ⚠⚠ 第一版这里有个**判据自身的 bug**：先 `_txt()` 拼成字符串，
      下一行又写 `out[0]` 当列表用 ⇒ 拿到的是**第一个字符**
      ⇒ `.split("（Python ")` 必然 IndexError。
      ⇒ **红的是判据不是实现**。教训与
      「变异台报『没命中』先看 failed 是否为空」同源：
      断言挂掉时先问「是我要测的东西坏了吗」。
    """
    fake = tmp_path / "noisy_python"
    fake.write_text(
        "#!/bin/sh\n"
        "echo 'warning: some dependency is deprecated; use the new one'\n"
        "exec %s \"$@\"\n" % shlex.quote(sys.executable), encoding="utf-8")
    fake.chmod(0o755)

    lines = m._check_python(str(fake))
    out = _txt(lines)
    assert "fitz(PyMuPDF)" in out, out
    head = lines[0]
    assert head.startswith("解释器 "), head
    v = head.split("（Python ", 1)[1].rstrip("）")
    assert v[0].isdigit() and "." in v, head
    # ⚠ 噪声行**不得**出现在任何一栏里（用整句，避免「deprecated」这种常见词）
    assert "some dependency is deprecated" not in out, out


# ── C5 解析不出标记就必须报错，不许凑成一行「正常」 ─────────────────

def test_C5_解析不出标记时报错而不是报正常(m, tmp_path):
    """⚠ 解析失败若被 `if not lines` 之类的兜底吞掉，
    输出会变成「解释器 …（Python ?）」加一行空依赖 ——
    看起来像「没发现问题」，而实际是**根本没读懂**。

    替身：打印合法 Python 但**不打标记**（模拟旧格式/被裁剪的输出）。
    """
    fake = tmp_path / "unmarked_python"
    fake.write_text(
        "#!/bin/sh\n"
        "exec %s -c \"import sys; print(sys.version.split()[0]); print('sqlite3')\"\n"
        % shlex.quote(sys.executable), encoding="utf-8")
    fake.chmod(0o755)

    out = _txt(m._check_python(str(fake)))
    assert "无法解析" in out, \
        "打不出标记时应明确报错，却报了：%s" % out
    assert "解释器 %s（Python" % fake not in out, out


# ── C6/C7 硬闸本身：缺 fitz 时 `install` 必须**拒绝装** ──────────────
#
# ⚠ C3 只证明 `_check_python` 报得出「缺 fitz」，
#   但**没有一条判据碰过 `cmd_install` 的那道闸**
#   —— 也就是「报出来了 ⇒ 到底拦不拦得住」。
#   把 `if any("缺 fitz" ...)` 整个删掉，C3 照样全绿 ⇒ 那才是真的拆闸门。

def _args(**kw):
    import argparse
    base = dict(hour=2, minute=30, extra="", embed_url="http://x.invalid",
                allow_missing=False)
    base.update(kw)
    return argparse.Namespace(**base)


def _install_env(m, tmp_path, monkeypatch, report):
    """把 `cmd_install` 的三个副作用挪进 tmp_path：探针、落盘、launchctl。"""
    calls = []
    plist = tmp_path / "L" / "com.assistant.arxiv-pull.plist"

    monkeypatch.setattr(m, "_find_launchctl", lambda: "/bin/launchctl")
    monkeypatch.setattr(m, "_check_python", lambda py: list(report))
    monkeypatch.setattr(m, "_probe_embed", lambda url: [])
    monkeypatch.setattr(m, "PLIST_PATH", plist)

    class _SP:
        @staticmethod
        def run(cmd, **kw):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, "", "")
    monkeypatch.setattr(m, "subprocess", _SP)
    return plist, calls


def test_C6_缺fitz时install必须拒绝且不落盘(m, tmp_path, monkeypatch):
    plist, calls = _install_env(m, tmp_path, monkeypatch,
                                ["解释器 x", "  · 缺 fitz -> 全文下载会失败"])
    rc = m.cmd_install(_args())
    assert rc == 1, "缺 PyMuPDF 时必须拒绝安装，却返回了 %r" % rc
    assert not plist.exists(), "拒绝安装却把 plist 写下去了：%s" % plist
    assert not calls, "拒绝安装却仍去动 launchd：%r" % calls


def test_C7_allow_missing时必须放行并落盘(m, tmp_path, monkeypatch):
    """⚠ 正向对照：闸门**只**该拦「没显式确认」的那一种。

    若 C6 的实现是「一律 return 1」，这条会红 ⇒ 证明闸门有牙、不是焊死。
    """
    plist, calls = _install_env(m, tmp_path, monkeypatch,
                                ["解释器 x", "  · 缺 fitz -> 全文下载会失败"])
    rc = m.cmd_install(_args(allow_missing=True))
    assert rc == 0, "显式 --allow-missing 后必须放行，却返回 %r" % rc
    assert plist.is_file(), "放行了却没落盘：%s" % plist
    assert any("load" in c for c in calls), calls