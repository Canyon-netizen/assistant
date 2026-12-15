# -*- coding: utf-8 -*-
"""守卫：**node 的位置只有一个测量点**（`tests/nodeenv.py`）。

## 为什么要有这一条（2026-10-21 实测，第十八轮）

⚖⚖⚖ 这一轮本来是给**前端那 170 条判据**接线的。接完线跑全量回归，
⇒ ⇒ **冒出来 8 条红**，红的方式是：

    FileNotFoundError: [Errno 2] No such file or directory: 'node'

⚖⚠ 查下去才发现**根子不在那 8 条上**，在于**「node 在哪」这件事本仓散在各处**：

| 位置 | 原来怎么找 node | 后果 |
|---|---|---|
| `tests/app/test_workflow_warning_visible.py:147,158` | 硬写 `["node", "-e", …]` | ⛔ **硬报错**（不是 skip）⇒ 8 条红 |
| `tests/e1/test_health_badge_mounted.py:52` | **自己**写一份 `shutil.which("node")` | ⚠ **静默 skip** ⇒ 「没跑」长得像「跑过了」 |
| `Makefile` 的 `test-frontend` | 硬写 `node "$$f"` | ⚠ node 不在 PATH ⇒ 整步全红，且报的是「node 不存在」 |
| `tests/app/test_frontend_criteria.py`（本轮新加） | `tests/nodeenv.py::find_node()` | ✅ |

⚖⚖⚖ **「静默 skip」那一条最毒**：本项目反复治的病就是「读不到」被说成「没有」
⇒ ⇒ 一条判据因为找不到 node 而跳过 ⇒ ⇒ 报告里「1 passed, 1 skipped」
⇒ ⇒ 那条结构断言**从来没在本机跑过**，而没人知道。

⚖⚖ **实测（本轮，2026-10-21）**：

    node 不在 PATH：test_workflow_warning_visible.py ⇒ **8 failed** / 7 passed
    node 在 PATH  ：test_workflow_warning_visible.py ⇒ **15 passed**（全绿）

⇒ ⇒ 这 8 条红**不是产品缺陷**，是**找 node 的规则散在各处**漏网
⇒ ⇒ 修法只有一个：**把规则收成一份，谁都别自己找**。

## 本文件钉的事

1. **`.py` 里不许自己找 node** ⇒ `which("node")` / `["node", …]` 只能出现在
   `tests/nodeenv.py` 里（AST 扫描 ⇒ 注释和文档字符串不算）
2. **`Makefile` 不许硬写 node 命令** ⇒ 它必须去问那份规则
3. **扫描器自己有牙齿** ⇒ 喂它一段带 `which("node")` 的代码，它必须报出来
   （否则第 1 条就是「一个永远绿的守卫」）
4. **那份规则真的找得到 node** ⇒ 免得规则本身被掏空

## 跑法
    .venv/bin/python -m pytest tests/repo_hygiene/test_node_lookup_single_source.py -q
"""
from __future__ import annotations

import ast
import re
import subprocess
import warnings
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]

#: ⚖ **唯一允许自己找 node 的地方**（规则本体）
ALLOWED = ("tests/nodeenv.py",)

#: ⚖ 本文件**自己**是扫描器 ⇒ 里面必然写着那些模式（"nodejs" 等等）
#: ⇒ ⇒ 扫的时候**排除自己**（与本仓既有守卫同一做法：
#: `test_frontend_e2e_is_runnable.py` 里那句「本守卫只扫指定的那几个 .mjs，不扫自己」）。
#: ⚖⚠ 代价：有人往**这个文件**里塞一份 `which("node")` ⇒ 守卫看不见。
#:    ⇒ 那就靠 review（这个文件每轮都会被改到）。
SELF = "tests/repo_hygiene/test_node_lookup_single_source.py"

#: ⚖ 要扫的文本文件（`.py` 走 AST；其余走文本扫描）
_TEXT_SUFFIXES = (".py",)

#: ⚠ 不许扫的目录（虚拟环境 / 依赖 / 构建产物）
_SKIP_DIRS = {".git", ".venv", "node_modules", "__pycache__", ".pytest_cache",
              "dist", "build", ".mypy_cache", ".ruff_cache", ".runtime"}

#: ⚖ 文本扫描用的词边界（`nodeenv.py` 这种**不是** node）
_WORD = r"(?<![\w./-])node(?![\w./-])"


# --------------------------------------------------------------------------
# 扫描器
# --------------------------------------------------------------------------
def _node_resolution_in_py(text: str) -> list:
    """在 **Python 源码**里找「自己找 node」的地方。

    ⚖ 走 **AST**（不是正则）⇒ ⇒ 注释与文档字符串里的字样**不算**
    ⇒ ⇒ 守卫自己那几行解释性文字不会把自己误伤。

    认得这两种形状：
      · `shutil.which("node")` / `which('node')`
      · `["node", "-e", …]`（命令表里的字面量）
    返回 `[(行号, 片段)]`。
    """
    hits = []
    try:
        with warnings.catch_warnings():
            # ⚖ 别家文件里的老式正则（"\d" 这种）不该让**本守卫**满屏告警
            warnings.simplefilter("ignore", DeprecationWarning)
            tree = ast.parse(text)
    except SyntaxError:                                       # pragma: no cover
        return hits

    for node in ast.walk(tree):
        # ① which("node")
        if isinstance(node, ast.Call):
            func = node.func
            name = getattr(func, "attr", None) or getattr(func, "id", None)
            if name == "which" and node.args:
                first = node.args[0]
                if isinstance(first, ast.Constant) and first.value == "node":
                    hits.append((node.lineno, ast.get_source_segment(text, node) or ""))
        # ② ["node", ...]
        elif isinstance(node, ast.List) and node.elts:
            first = node.elts[0]
            if isinstance(first, ast.Constant) and first.value == "node":
                hits.append((node.lineno, ast.get_source_segment(text, node) or ""))
        # ③ "nodejs"
        elif isinstance(node, ast.Constant) and node.value == "nodejs":
            hits.append((node.lineno, ast.get_source_segment(text, node) or ""))
    return hits


def _node_resolution_in_text(text: str) -> list:
    """在 **shell / Makefile / YAML** 里找「把 node 当命令直接调」的地方。

    ⚖ 只看**非注释行** ⇒ ⇒ 注释里解释「node 在哪」不算数。
    ⚖ `nodeenv.py` 这种**不是一个词** ⇒ 不算（用了 `(?<!\\w)` 的词边界）。
    ⚖⚠ **先剥掉引号里的内容** ⇒ ⇒ `echo "找不到 node ⇒ ..."` 这种
    **话里提到 node** 的行不算（那是解释，不是调用）。
    """
    hits = []
    for i, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        # ⚖ 剥掉双引号与单引号里的内容（只看命令与变量）
        bare = re.sub(r'"[^"]*"', '""', line)
        bare = re.sub(r"'[^']*'", "''", bare)
        # ⚖ Makefile 的续行反斜杠不算注释
        for m in re.finditer(_WORD + r"\s+\S", bare):
            hits.append((i, line[:120]))
            break
    return hits


def _repo_files() -> list:
    """要扫的仓库文件（`.py` + `Makefile` + CI 的 yml）。

    ⚖⚠⚠ **只扫「被 git 跟踪」的文件**（2026-10-22 修）：
    原来用 `_ROOT.rglob("*")` ⇒ 把**本地未跟踪**的文件也扫进来
    ⇒ ⛔ 而 `.cache/`（本地探针/变异台的落地处，**已被 gitignore**）里的
    脚本会**直接调 `node`** ⇒ ⇒ 这条守卫在**这台机器**上变红
    ⇒ ⇒ 但那些文件**根本不在仓库里** ⇒ ⇒ **红的是「本地环境」，不是「仓库事实」**
    ⇒ ⇒ 同族坑：账本 **D23**「判据把环境事实写进断言」。

    ⇒ 现在用 `git ls-files -z`（⚠ `-z` 不可省：本仓有中文路径，
    不加 `-z` 拿到的是 C 风格转义 + 引号 ⇒ 读文件直接 FileNotFoundError
    ⇒ **那些文件从来没被扫过**，而且是静默的）。
    """
    git = subprocess.run(["git", "rev-parse", "--git-dir"],
                         capture_output=True, cwd=str(_ROOT))
    if git.returncode != 0:
        pytest.skip("不在 git 仓库里（tarball 场景）")
    p = subprocess.run(["git", "ls-files", "-z"],
                       capture_output=True, cwd=str(_ROOT))
    assert p.returncode == 0, p.stderr
    out = []
    for rel in p.stdout.decode("utf-8").split("\0"):
        if not rel:
            continue
        # 仅排除仓库顶层独立子树 `harness/`，避免误伤 `core/harness/`、`benchmarks/harness/`
        if rel.startswith("harness/"):
            continue
        if any(part in _SKIP_DIRS for part in rel.split("/")):
            continue
        f = _ROOT / rel
        if not f.is_file():
            continue
        if f.suffix in _TEXT_SUFFIXES:
            out.append((rel, f))
        elif f.name == "Makefile" or (rel.startswith(".github/workflows/") and
                                     f.suffix in (".yml", ".yaml")):
            out.append((rel, f))
    return out


# --------------------------------------------------------------------------
# 判据
# --------------------------------------------------------------------------
def test_仓库里只有一份找node的规则() -> None:
    """⚖⚖ **本文件的主体**：除了 `tests/nodeenv.py`，谁都不许自己找 node。

    ⚖⚠ 2026-10-21 实测：改之前**三处**自己找
    （`test_workflow_warning_visible.py` 硬写、`test_health_badge_mounted.py` 自写一份
    + 静默 skip、`Makefile` 硬写）⇒ ⇒ 三处各有各的下场。
    """
    offenders = []
    for rel, path in _repo_files():
        if rel in ALLOWED or rel == SELF:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if path.suffix == ".py":
            hits = _node_resolution_in_py(text)
        else:
            hits = _node_resolution_in_text(text)
        for lineno, snippet in hits:
            offenders.append("%s:%d  %s" % (rel, lineno, snippet.strip()))

    assert not offenders, (
        "⚠⚠ **node 的位置被复制成了 %d 份**（规则本体只有一份：%s）⇒ "
        "⇒ 「找不到 node」这件事会在每个地方**各自**表现成不同症状"
        "（硬报错 / 静默 skip / 整步全红）⇒ ⇒ 「没跑」和「跑过了」分不开。\n"
        "⇒ 请改成 `from tests.nodeenv import find_node`。\n%s"
        % (len(offenders), "、".join(ALLOWED), "\n".join(offenders)))


def test_Makefile去问那份规则() -> None:
    """⚖ `make test-frontend` 必须走 `tests/nodeenv.py`，不许硬写 `node "$$f"`。"""
    text = (_ROOT / "Makefile").read_text(encoding="utf-8")
    assert "tests/nodeenv.py" in text, (
        "Makefile 的 `test-frontend` **没去问那份规则** ⇒ "
        "⇒ node 不在默认 PATH 上时整步全红，且报的是「node 不存在」")
    hits = _node_resolution_in_text(text)
    # ⚖ 允许的那一处：它自己就是「问规则」的那一行（`$(PY) tests/nodeenv.py`）
    assert not hits, (
        "Makefile 里还有把 node 当命令直接调的地方：\n%s"
        % "\n".join("%d  %s" % (n, s) for n, s in hits))


def test_扫描器自己有牙齿() -> None:
    """⚖⚖ **扫描器必须能报出东西** ⇒ 否则第 1 条守卫是「永远绿」。

    ⚖ 判据的两端来自不同来源：本文件读的是**仓库现状**，
    期望值是**手写的样例**（不来自仓库）⇒ ⇒ 两端互相独立。
    """
    dirty = '''
import shutil
NODE = shutil.which("node")
import subprocess
subprocess.run(["node", "-e", "1"])
'''
    hits = _node_resolution_in_py(dirty)
    assert len(hits) == 2, (
        "扫描器**没认出**「自己找 node」的两种形状（which(\"node\") / [\"node\", …]）"
        "⇒ ⇒ 守卫是空的 ⇒ 什么都能过。实测只认出 %d 处。" % len(hits))

    clean = '''
from tests.nodeenv import find_node
NODE = find_node()
subprocess.run([NODE, "-e", "1"])
'''
    assert _node_resolution_in_py(clean) == [], (
        "扫描器**把合规写法也报出来了** ⇒ ⇒ 守卫会一直红 ⇒ 人就会开始绕过它")

    # ⚖ 注释与文档字符串里的字样**不算**（AST 的好处）
    commented = '''
# 以前这里写的是 shutil.which("node")
"""
doc: ["node", "-e", "1"]
"""
'''
    assert _node_resolution_in_py(commented) == [], (
        "扫描器把**注释/文档字符串**里的字样也报出来了 ⇒ ⇒ 守卫不可用")


def test_那份规则本身找得到node() -> None:
    """⚖ 规则本体不许被掏空 ⇒ `find_node()` 得真的返回一条可执行文件的路径。"""
    import sys
    if str(_ROOT) not in sys.path:
        sys.path.insert(0, str(_ROOT))
    from tests.nodeenv import find_node, node_version

    exe = find_node()
    assert exe, (
        "tests/nodeenv.py::find_node() 找不到 node ⇒ "
        "⇒ 那份「唯一的规则」**自己失灵了** ⇒ 全仓都跟着瞎")
    assert Path(exe).is_file(), "find_node() 返回的不是一个文件：%s" % exe
    assert node_version(exe), "拿不到 node 的版本号 ⇒ 那条规则可能报的是假路径"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
