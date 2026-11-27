#!/usr/bin/env python3
"""依赖声明必须与**打包产物**一致 —— 尤其 numpy。

## 为什么要有这条（2026-10-22 实测）

`numpy` 在**打包产物**里本来就有：

    dist/ResearchAssistant.app/Contents/Frameworks/numpy   （2.4.6）

（PyInstaller 静态扫到 `indexer/search.py` 里的 `import numpy` 就打进去了。）

但 `requirements-app.txt`（**本仓唯一的依赖声明**）里**没有它**
⇒ **按文档装的源码路径上没有 numpy** ⇒ 向量腿静默退回逐条 Python 余弦。

真库实测（96 万向量 × 1024 维）：

    源码安装（缺 numpy）    **约 94 秒/查询**
    装上 numpy              约 7 秒 → 修完分块后约 2.5 秒

⇒ **慢 38 倍**，而**界面上一个字都看不到**（面板只报「库里有没有向量」）。
⇒ 更阴的是**打包版快、源码版慢**：同一份代码两种行为，而两边自检都是绿的。

## 这条判据防的是什么

**不是**防「有人偷懒不装」—— 那是用户的事。
防的是**「代码依赖了某个包，而依赖声明里没有它」** ⇒
源码路径与打包路径**行为不一致**，而 CI 全绿。

⇒ 所以判据盯的是**声明**，不是环境。

## 为什么放在 repo_hygiene

它守的是**仓库结构**（依赖声明与代码实际用的包一致），
不是某个函数的行为 ⇒ 与 `test_tracked_imports_resolve.py`（导入能找到）
是同一族：**引用了但没声明 / 声明了但找不到**。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

REQ = ROOT / "requirements-app.txt"

#: 依赖声明里「声明了某个包」的样子：`name>=1.0` / `name[extra]>=1.0` / `name`
_LINE = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)(\[[^\]]*\])?\s*[=<>!~]")


def _declared_names(text: str):
    """从依赖声明文本里取出**包名**（去掉注释行、去掉 `name[extra]` 的 extra）。"""
    out = []
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        m = _LINE.match(line)
        if m:
            out.append(m.group(1).lower().replace("_", "-"))
    return out


def _numpy_declared(text: str) -> bool:
    return "numpy" in _declared_names(text)


def _referenced_files(text: str):
    """文档里提到的 `-r <文件>` —— 那些文件**必须存在**。"""
    return re.findall(r"-r\s+([^\s#]+)", text)


# ───────────────── 判据 ─────────────────


def test_依赖声明文件在():
    assert REQ.exists(), "找不到依赖声明文件：%s" % REQ


def test_numpy必须被声明():
    """代码里 `import numpy`（`indexer/search.py` 的向量腿）⇒ 必须声明。

    ⚠ 这是**补上本来就存在的那个依赖**，不是新增依赖：
      打包产物里已经有 numpy 2.4.6 了。
    """
    names = _declared_names(REQ.read_text(encoding="utf-8"))
    assert "numpy" in names, (
        "requirements-app.txt 里没有 numpy ⇒ 按文档装的源码路径上"
        "向量腿会退回逐条 Python 余弦（实测真库约 94 秒/查询，"
        "而有 numpy 时约 2.5 秒），而界面不报这件事。\n"
        "已声明的包：%s" % (names,))


def test_文档里提到的依赖文件必须真的存在():
    """`-r xxx.txt` 指向的文件必须存在。

    ⚠ 2026-10-22 实测抓到过一条断的：`requirements-app.txt` 的安装说明里
      让人 `pip install -r requirements-app-min.txt`，而**本仓没有那个文件**
      ⇒ 那条命令必然失败。已改成「把可选段注释掉再装」。
    """
    text = REQ.read_text(encoding="utf-8")
    for ref in _referenced_files(text):
        target = (REQ.parent / ref).resolve()
        assert target.exists(), (
            "requirements-app.txt 让人装 %s，但这个文件不在仓里" % ref)


# ───────────────── 变异台：这条判据有牙齿吗 ─────────────────


def test_变异_把numpy那行删掉时判据必须能分辨():
    """**变异体**：从依赖声明里去掉 numpy 那一行。

    ⇒ 判据必须在它上面红。若哪天判据分辨不出，说明它已经退化成摆设。
    """
    text = REQ.read_text(encoding="utf-8")
    assert _numpy_declared(text), "前提不成立：当前文本里本来就没有 numpy"
    mutated = "\n".join(
        line for line in text.splitlines()
        if not re.match(r"^\s*numpy\b", line.split("#", 1)[0]))
    assert not _numpy_declared(mutated), (
        "去掉 numpy 那行之后判据仍然说「已声明」⇒ 这条判据没有牙齿")


def test_变异_把依赖文件换成不存在的那个时判据必须能分辨():
    """**变异体**：把安装说明改回指向 `requirements-app-min.txt`（那个文件不存在）。"""
    text = REQ.read_text(encoding="utf-8")
    mutated = text.replace(
        "#   pip install -r requirements-app.txt          # 全部（包含可选）",
        "#   pip install -r requirements-app-min.txt      # 只装核心 + 桌面")
    refs = _referenced_files(mutated)
    assert "requirements-app-min.txt" in refs, "变异没生效"
    assert not (REQ.parent / "requirements-app-min.txt").exists(), (
        "前提变了：那个文件居然存在了 ⇒ 这条变异需要重挑")
