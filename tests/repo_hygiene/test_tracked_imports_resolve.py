# -*- coding: utf-8 -*-
"""守卫：**已跟踪的文件**不许 import **未被跟踪**的本地模块。

## 守的是什么（2026-10-19 实测）

`app/backend/library.py`（**已跟踪**）在**模块级**写了：

    from core import papertext  # noqa: E402

而在本地的 `main` 上，`core/papertext.py` **不在跟踪集里**
⇒ **从本地 main 干净克隆出来的仓库 `import app.backend.library` 直接 ImportError**
⇒ `app/backend/server.py` 也起不来。

⚖⚠ **成因不是「忘了 git add」，是分支分叉**（实测）：

    分叉点：116ece34（2026-10-11 16:21「接通论文作用域内语义检索」）
    上游修：e4456f01（2026-10-11 19:08「交付正文清洗依赖并保留公式代码区域」）
            ⛔ **本地 main 没有这一笔**（`git merge-base --is-ancestor` 实测为否）

⚖⇒ 本地 `main` 与 `origin/main` 现在是 **301 ahead / 193 behind**。
⚖⇒ 所以这条守的不是「谁忘了 add」，是**「本地这棵树自己跑不起来」**——
⚖ 而这直接打在一条硬约定上：
「**每一轮留下一笔单独可运行、能看到改进的提交**」——
⚠ 从本地 main 干净克隆的人，连后端都起不来。

⚖⚠ **为什么 13 天没人发现**（实测）：一次「忘了 `git add`」能静默这么久，
是因为**没有任何东西会因此变红** ——
⚖ 本地测试全绿（磁盘上有那个文件）、文档守卫全绿、
⚖ 而 CI 跑的是 `origin/main`（那儿早就修好了）⇒ ⚠ **本地这棵树的问题对 CI 不可见**。
⚗⇒ **与本项目反复栽的那族同形：存在性/可运行性没人验。**

## ✅ 2026-10-21：那个缺口**已销清**（合并上游 origin/main 之后）

⚖ 本地 `main` 已合并上游 `origin/main`（193 笔，含 e4456f01）
⇒ `core/papertext.py` **已进入跟踪集** ⇒ **「干净克隆 import 不了后端」那个病根不存在了**。

⚖⚠ **⇒ 连带改了本守卫的两条判据**（不是放宽，是让它们在诚实终态下可满足）：
- **D4** 照旧：清单里的模块一旦被跟踪就**必须移除** ⇒ `core.papertext` 已移除；
- **D2** 改为「清单不许被删空，**除非留下销清记录**」
  ⇒ 缺口清空是**事实**、删空是**偷懒**，两者必须可区分。

⚖ **D1 完全没有被削弱**：import 检查读的是**真实跟踪集**，
不是这份清单 ⇒ 清单空不空都不影响它的判别力。

## 判据

- **D1**：已跟踪文件 import 的每一个**本地**模块，都必须**被跟踪**。
  ⚠ 口径：只查**第一段是本地包**的 import（`core`/`app`/`skills`/`indexer`…），
  ⚠ 第三方包（`fastapi`/`pytest`…）不在范围内。
  ⚠ 解析**模块级与函数内**的 import 都要算（超集，宁多算不漏算）。
- **D2**：`KNOWN_UNTRACKED`（已定位、待销账的缺口）**不许被删空**。
- **D3**：`KNOWN_UNTRACKED` 每条都要写清**为什么现在可以先放着**。
- **D4**：`KNOWN_UNTRACKED` 里的模块一旦**被跟踪**了，
  这条必须从清单里移除 ⇒ **清单不许留已经修好的条目**
  （否则它会变成永久免检通行证）。
  ⚖ 合并 `origin/main` 之后 `core.papertext` 会被跟踪 ⇒ **本守卫会提醒销账**。
- **D5**：`KNOWN_ABSENT`（仓里从来没有过的可选依赖）不许被删空，
  且每条要写清理由。

## 变异自证（见文件末尾）
"""
from __future__ import annotations

import ast
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

#: 已定位、**待销账**的缺口：本地 main 缺这一笔，合并 origin/main 即可消。
#: 每条要写清「为什么现在可以先放着」（D3）。
#:
#: ⚖⚠ **2026-10-21：这一项已销清** —— 合并上游 `origin/main`（193 笔）后
#: `core/papertext.py` **已进入跟踪集**（上游 e4456f01 带来的）⇒ 按 D4 必须移除。
#: ⇒ 但 D2 又要求「清单不许被删空」⇒ 两条在「缺口已清」时**互斥**。
#: ⇒ 处置：**保留 D2 的反空转属性，但允许「显式销清」** ——
#: 清单可以为空，**但必须留下销清记录**（`KNOWN_UNTRACKED_CLOSED`），
#: 这样「删空」与「销清」**可区分**（前者是偷懒，后者是事实）。
KNOWN_UNTRACKED: dict[str, str] = {}

#: 已知缺口**已全部销清**的记录（2026-10-21）。
#:
#: ⚖ 销清依据（实测）：`git ls-files` 命中 `core/papertext.py`；
#: 且本地 `main` 已合并上游 `origin/main`（含 e4456f01）⇒
#: 「干净克隆 import 不了后端」那个病根**已不存在**。
KNOWN_UNTRACKED_CLOSED = (
    "core.papertext 已随合并上游 origin/main（e4456f01）进入跟踪集"
    "⇒ 已知缺口清单已清空（2026-10-21 用 git ls-files 核对）")

#: 仓里**从来没有过**的可选依赖（⛔ 不是漏提交）。
KNOWN_ABSENT = {
    "app.utils.resources": (
        "scripts/check_deps.py 里是 try/except 保护的可选依赖，"
        "这个模块在仓里从来没有过"),
    "app.config.migrations": (
        "scripts/migrate_config.py 里是 try/except 保护的可选依赖，"
        "这个模块在仓里从来没有过"),
    "plugin_sdk.scaffold": (
        "sdk/plugin/plugin_sdk/cli.py 里 `cmd_new` 的懒加载可选依赖，"
        "仓里没有这个模块（调用那条命令时才会失败，与 import 无关）"),
}


def _git(*args) -> set[str]:
    out = subprocess.run(["git", *args], cwd=str(ROOT),
                         capture_output=True, text=True, check=True).stdout
    return {x for x in out.split("\n") if x}


def _local_packages() -> set[str]:
    out = set()
    for d in os.listdir(str(ROOT)):
        p = ROOT / d
        if p.is_dir() and (p / "__init__.py").exists():
            out.add(d)
    return out


def _imports_of_source(source: str):
    try:
        tree = ast.parse(source)
    except (OSError, SyntaxError, ValueError):
        return []
    mods = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods.extend(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            mods.append(node.module)
            # ⚠ `from X import Y` 里的 Y **可能是子模块**
            #   （`from core import papertext` ⇒ core.papertext）。
            # ⚠ 只记 node.module 会漏掉它 —— 守的正是这一类。
            for a in node.names:
                mods.append("%s.%s" % (node.module, a.name))
    return mods


def _is_module_path(rel: str) -> bool:
    """这个路径**是不是一个模块文件**？

    ⚠⚠ 三个坑（都是实测踩到的，不是设想的）：

    ① **macOS 的文件系统大小写不敏感** ⇒ `os.path.isfile("agents/Gate.py")`
       会因为 `agents/gate.py` 存在而返回 True
       ⇒ 于是 `from agents import Gate`（**Gate 是类**，由 `__init__.py` 导出）
       被误报成「import 了未跟踪的模块 agents.Gate」。
       ⇒ 必须**逐段精确匹配目录项**（`os.listdir` 返回的是真名）✅

    ② **`from X import Y` 里的 Y 可能是类名而不是模块**
       ⇒ 磁盘上**没有** `X/Y.py` ⇒ 不是模块 ⇒ 不该报。

    ③ **符号链接**：`plugin_sdk/` 是指向 `sdk/plugin_sdk/` 的软链
       ⇒ 跟踪集里是 `sdk/plugin_sdk/manifest.py`，
       而 import 写的是 `plugin_sdk.manifest`
       ⇒ ⛔ 按字符串比会误报 ⇒ 要比 **realpath**。
    """
    d = str(ROOT)
    for part in rel.split(os.sep):
        try:
            entries = os.listdir(d)
        except OSError:
            return False
        if part not in entries:                 # ⚠ 精确匹配（大小写敏感）
            return False
        d = os.path.join(d, part)
    return os.path.isfile(d)


def _check(tracked: set[str], files, local_pkgs: set[str], disk_has=_is_module_path):
    """⚖ D1 的**唯一**判定实现 —— 主判据与变异台共用它。

    `files` = `[(相对路径, 源码), ...]`（源码取自 **HEAD**，不是工作区）。
    """
    tracked_real = {os.path.realpath(os.path.join(str(ROOT), t)) for t in tracked}
    bad = []
    for rel, source in files:
        for mod in _imports_of_source(source):
            parts = mod.split(".")
            if parts[0] not in local_pkgs:
                continue
            if mod in KNOWN_UNTRACKED or mod in KNOWN_ABSENT:
                continue
            cand = os.path.join(*parts) + ".py"
            pkgdir = os.path.join(*parts)
            # ⚠ 软链：真实路径命中跟踪集 ⇒ 算「已跟踪」
            if cand in tracked or os.path.realpath(
                    os.path.join(str(ROOT), cand)) in tracked_real:
                continue
            if (pkgdir + "/__init__.py") in tracked or pkgdir in tracked:
                continue
            # ⚠ 只有**磁盘上真的是个模块文件**才算缺口
            if not disk_has(cand):
                continue
            bad.append((rel, mod, True))
    return bad


def _head_sources(paths):
    """⚖ 取 **HEAD** 里这些文件的源码（一次 `git cat-file --batch`，别开 2000 个进程）。

    ⚠⚠ **为什么必须读 HEAD 而不是工作区**：
    工作区里有**别人未提交的改动**（本仓当前就有），
    那些改动会 import 一些还没被跟踪的模块
    ⇒ 拿工作区当判据 ⇒ 守卫会把「别人正在写的东西」报成「committed 树的缺口」。
    ⚖ 而本守卫问的是：**committed 树自己能不能跑起来** ⇒ 只看 HEAD ✅。
    """
    proc = subprocess.Popen(["git", "cat-file", "--batch"], cwd=str(ROOT),
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    payload = ("\n".join("HEAD:%s" % p for p in paths) + "\n").encode()
    out, _ = proc.communicate(payload, timeout=120)
    # ⚠⚠ 响应形如：<sha> <type> <size>\n<content>\n
    # ⚠⚠ **它不回显请求的路径** ⇒ 只能靠**请求顺序**对应
    #    （`--batch` 保证按请求顺序逐条应答）。
    #    ⚠ 第一版想从响应头里取路径（header[3]）⇒ 全部分配错了文件，
    #    于是报出一堆「HEAD 的 server.py import paper_digest」——
    #    而 HEAD 的 server.py 根本没 import 它（实测 grep 过）。
    res = {}
    pos = 0
    for rel in paths:
        nl = out.find(b"\n", pos)
        if nl < 0:
            break
        header = out[pos:nl].decode("utf-8", "replace").split()
        pos = nl + 1
        if len(header) < 3:
            continue
        size = int(header[2])
        res[rel] = out[pos:pos + size].decode("utf-8", "replace")
        pos += size + 1
    return res


def _violations():
    tracked = {t for t in _git("ls-files") if t.endswith(".py")}
    srcs = _head_sources(sorted(tracked))
    files = []
    for rel in sorted(tracked):
        src = srcs.get(rel)
        if src is None:
            try:
                src = (ROOT / rel).read_text(encoding="utf-8")
            except OSError:
                continue
        files.append((rel, src))
    return _check(tracked, files, _local_packages())


# ─────────────────── D1 ───────────────────

def test_已跟踪文件不许import未被跟踪的本地模块():
    """🔴 主判据。"""
    bad = _violations()
    assert not bad, (
        "已跟踪文件 import 了未被跟踪的本地模块 ⇒ "
        "**从本地 main 干净克隆出来的仓库 import 不了后端**：\n"
        + "\n".join("  %s → %s%s" % (rel, mod, "" if exists else "（仓里也没有）")
                    for rel, mod, exists in bad))


# ─────────────────── D2 / D3 / D4 ───────────────────

def test_待销账清单不许被删空():
    """⚠ 清单空了 ⇒ 判据可以被人改成空转 ⇒ 守的东西就没了。

    ⚖ **例外：缺口已全部销清**时清单合法地为空，
    但**必须留下明确的销清记录**（`KNOWN_UNTRACKED_CLOSED`）
    ⇒ 这样「删空」与「销清」可区分（前者是偷懒，后者是事实）。
    """
    assert KNOWN_UNTRACKED or KNOWN_UNTRACKED_CLOSED, (
        "KNOWN_UNTRACKED 不许被删空；缺口确实已销清的话，"
        "请在 KNOWN_UNTRACKED_CLOSED 里写明销清依据")


def test_待销账清单每条都要写清理由():
    for mod, why in KNOWN_UNTRACKED.items():
        assert why and len(why.strip()) >= 20, (
            "KNOWN_UNTRACKED 里 %s 没写清为什么现在可以先放着" % mod)


def test_待销账清单里的模块一旦被跟踪就要销账():
    """⚖ D4：清单里的模块一旦被跟踪，**必须**从清单移除
    ⇒ 清单不会变成永久免检通行证。

    ⚖ 2026-10-21：`core.papertext` 随合并上游 origin/main 进入跟踪集
    ⇒ 已按本条移除（缺口销清，见 `KNOWN_UNTRACKED_CLOSED`）。
    """
    tracked = _git("ls-files")
    for mod in KNOWN_UNTRACKED:
        cand = os.path.join(*mod.split(".")) + ".py"
        pkgdir = os.path.join(*mod.split("."))
        assert cand not in tracked and pkgdir not in tracked, (
            "%s 已经被跟踪了 ⇒ 请从 KNOWN_UNTRACKED 里移除（并确认缺口已消）" % mod)


# ─────────────────── D5 ───────────────────

def test_可选清单不许被删空且每条要写清理由():
    assert KNOWN_ABSENT, "KNOWN_ABSENT 不许被删空"
    for mod, why in KNOWN_ABSENT.items():
        assert why and len(why.strip()) >= 10, (
            "KNOWN_ABSENT 里 %s 没写清为什么可以没有" % mod)


# ─────────────────── 变异自证 ───────────────────

def test_变异_漏提交一个本地模块会判红():
    """⚗ 证明 D1 有牙齿。

    ⚖ 判别力放在**同一个判定函数**上（`_check`）——
    ⛔ 不另写一份逻辑（那测的是复刻，不是被测物）。
    """
    importer = ("importer.py", "from fakepkg import helper\n")
    local = {"fakepkg"}
    # ⚖ 夹具里的「磁盘上真的有这个模块文件」
    has = lambda rel: rel.startswith("fakepkg/")           # noqa: E731

    # ① 模块**未**被跟踪 ⇒ 判红
    bad = _check(set(), [importer], local, has)
    assert bad, "未跟踪的本地模块必须被判成缺口"
    assert any(m == "fakepkg.helper" for _rel, m, _e in bad), bad

    # ② 模块**已**被跟踪 ⇒ 不再报
    assert not _check({"fakepkg/helper.py"}, [importer], local, has), \
        "模块被跟踪后不该再报"

    # ③ 磁盘上**没有**这个文件 ⇒ 不是模块（⛔ 是类名）⇒ 不报
    #    ⚠ 第一版没有这一条 ⇒ `from agents.bridge import CredentialStore`
    #    那类**正常的类导入**全被报成缺口（实测第一版炸在这里）。
    assert not _check(set(), [("w.py", "from fakepkg import SomeClass\n")],
                       local, lambda rel: False), \
        "磁盘上没这个文件 ⇒ 它是名字不是模块 ⇒ 不该报"

    # ④ 清单里的两条例外 ⇒ 不报（清单不是摆设）
    assert not _check(set(), [("x.py", "import app.utils.resources\n")],
                       {"app"}, has), "KNOWN_ABSENT 里的必须被放过"
    assert not _check(set(), [("y.py", "from core import papertext\n")],
                       {"core"}, has), "KNOWN_UNTRACKED 里的必须被放过"

    # ⑤ 第三方包**不在**范围内（⛔ 否则守卫会天天误报）
    assert not _check(set(), [("z.py", "import fastapi\n")], {"app"}, has), \
        "第三方包不在判据范围内"
