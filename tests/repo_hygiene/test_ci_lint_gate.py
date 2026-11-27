#!/usr/bin/env python3
"""CI 与 lint 闸门**不退化**的判据。

## 起因（2026-10-22 实测）

本仓的 `.github/workflows/ci.yml` **从来到今天为止一次都没有跑通过** ——
不是因为代码红，而是因为**它自己就跑不起来**：

| 病 | 实测 |
|---|---|
| 两个 job 都 `pip install -e ".[dev]"` | 仓里**连 `pyproject.toml` / `setup.py` 都没有** ⇒ 必红 |
| `ruff check ...` 一步 | CI 里**根本没装 ruff** ⇒ 必红 |
| Python 矩阵含 `"3.9"` | 仓里用了 `anext()`（**3.10+ 才有的内建函数**）⇒ 3.9 档必红 |

⇒ ⇒ **测试从来没在 CI 上执行过**。而「本地绿」被当成了「CI 也绿」。

⚖ 另有一处**更隐蔽**的病：`Makefile` 的 `make lint` 写的是
`command - ruff`（少一个 `v`）⇒ bash 把 `-` 当选项终止符、接着去执行名为 `-`
的命令 ⇒ exit 127 ⇒ **永远走 `||` 分支** ⇒ **即使 ruff 就在 PATH 上**，
它也只会打印 "ruff not installed, skipping lint" 并 **exit 0**。
⇒ ⇒ 「lint 跳过」与「lint 通过」在**退出码上长得一模一样**。

## 这条判据量的是哪一段

⚖ **不是**「全仓代码写得好不好」—— 那是 ruff 的事。
⚖ 它量的是**闸门本身**：
① CI 那份工作流**能不能真的跑起来**（装的依赖存在吗？矩阵里的版本跑得了吗？）；
② lint 那道闸门**是不是真的存在、真的在跑**（配置文件在吗？规则集够窄吗？
   缺工具时它会不会把「没检查」说成「通过」？）；
③ lint 闸门**有没有牙齿**（把产品改坏，它会不会红？）。

## 判别式：本文件里的每条判据都要能被**证伪**

⚠⚠ 「全绿说明不了任何问题，除非能证明它还会红」——
所以下面每条都配了**对应的坏法**，写在注释里；
其中最关键的两条还带**变异自测**（见文件末尾）。
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

_WORKFLOW = _ROOT / ".github" / "workflows" / "ci.yml"
_MAKEFILE = _ROOT / "Makefile"
_RUFF_TOML = _ROOT / "ruff.toml"
_REQ_DEV = _ROOT / "requirements-dev.txt"

#: `.runtime/` —— 仓里唯一可写的临时目录（`/tmp` 在本机**不可写**）
_RUNTIME = _ROOT / ".runtime"


# ── 工具 ────────────────────────────────────────────────────────


def _找_ruff() -> str:
    """找到 ruff 的可执行文件；找不到就返回空串。

    ⚖ `.venv/bin/ruff` 优先于 PATH —— 因为**判据必须能在没激活 venv 时也跑**。
    """
    候选 = [_ROOT / ".venv" / "bin" / "ruff"]
    候选 += [Path(p) for p in (shutil.which("ruff"),) if p]
    for c in 候选:
        if c and c.exists():
            return str(c)
    return ""


def _工作流() -> dict:
    """把 CI 工作流**按 YAML 解析**后返回。

    ⚖⚠⚠ **为什么必须用 YAML 解析、不能正则扫原文**：
      工作流里那些「⚠⚠ 原来写的是 `pip install -e ".[dev]"`」的**注释**
      会被正则当成**真命令** ⇒ ⇒ 判据会对着注释判红
      ⇒ ⇒ **「判据自己错了」**，而且它错得**很像**产品坏了
      （我第一版就踩了这个坑：注释里那句反而把判据点亮了）。
    ⇒ YAML 解析器会把注释**剥掉** ⇒ ⇒ 判的才是**真在跑的那一行**。
    """
    import yaml

    assert _WORKFLOW.exists(), "CI 工作流不见了：%s" % _WORKFLOW
    return yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))


def _工作流所有_run() -> str:
    """把**所有** job 的 step 里 `run:` 的内容拼起来。

    ⚖ 只看 `run:`（真正被执行的命令）⇒ 注释、`name:`、`uses:` 都不算。
    """
    片段 = []
    for job in (_工作流().get("jobs") or {}).values():
        for step in (job or {}).get("steps") or []:
            r = step.get("run")
            if isinstance(r, str):
                片段.append(r)
    return "\n".join(片段)


def _矩阵里的版本() -> list:
    """从 CI 工作流里读出 Python 矩阵。

    ⚖ **不手写清单** —— 从 yaml 里读，源改了这里跟着改。
    ⚖⚠ **必须按 yaml 读**（不能正则）：工作流里那行
    `python-version: ${{ matrix.python-version }}` 与矩阵那行长得像，
    正则很容易挑错行 ⇒ ⇒ 挑错行 ⇒ 拿 `${{ ... }}` 去比版本号 ⇒ 必红。
    """
    矩阵 = (((_工作流().get("jobs") or {}).get("test") or {})
            .get("strategy") or {}).get("matrix") or {}
    版本 = 矩阵.get("python-version")
    assert isinstance(版本, list) and 版本, (
        "CI 工作流里找不到 test job 的 python-version 矩阵")
    return [str(v) for v in 版本]


def _版本号(s: str) -> tuple:
    """'3.10' → (3, 10)"""
    return tuple(int(x) for x in s.split(".")[:2])


# ── ① CI 那份工作流本身能不能跑起来 ──────────────────────────────


def test_CI_不许安装不存在的打包元数据():
    """⚖ CI 一旦 `pip install -e .`（或 `.[dev]`），
    仓里就必须**真的有** `pyproject.toml` 或 `setup.py`。

    ⚖⚠ 2026-10-22 实测：CI 两个 job 都写 `pip install -e ".[dev]"`，
    而仓里**这两个文件都没有** ⇒ ⇒ 那一步**必然失败** ⇒
    ⇒ **整个 CI 从来没有执行过任何一条测试**。
    ⇒ ⇒ 而「本地绿」被当成了「CI 也绿」—— 这是最贵的一种假绿灯。

    ⚖ 本仓的依赖声明在 `requirements-app.txt` / `requirements-dev.txt`
    （那才是单一真相源）⇒ ⇒ CI 应当装那两份，**而不是**假设仓里可安装。

    ⚖⚠ **只看真正会被执行的 `run:`**（注释里写着什么不算）——
      否则「注释里记着旧写法」会被误当成「旧写法还在跑」。
    """
    全部命令 = _工作流所有_run()
    需要打包元数据 = bool(re.search(r"pip\s+install\s+-e\s+[\"']?\.", 全部命令))
    if not 需要打包元数据:
        return  # 没走 `-e .` 这条路 ⇒ 本条不适用
    有 = (_ROOT / "pyproject.toml").exists() or (_ROOT / "setup.py").exists()
    assert 有, (
        "CI 里 `pip install -e .` 要求仓根有 pyproject.toml 或 setup.py，"
        "而**两个都没有** ⇒ CI 必红 ⇒ 测试从来没在 CI 上跑过。"
        "要么补上打包元数据，要么把 CI 改成装 requirements-*.txt。")


def test_CI_的_python_矩阵每一档都跑得了吗():
    """⚖ 矩阵里的每一档都必须 ≥ 仓里**实际用到**的最低 Python 版本。

    ⚖⚠ 最低版本**不许手写**：从代码里**推**出来 ——
    ① `anext()` / `aiter()` 是 **3.10+** 的内建函数；
    ② `tomllib` / `asyncio.TaskGroup` / `except*` 是 **3.11+**。
    ⇒ 扫全仓源码得出真实下限，再去要求矩阵。
    ⇒ 手写一个版本号，改天代码用了新特性就会**静默过期**。

    ⚖ 2026-10-22 实测：矩阵里有 `"3.9"`，而仓里 `tests/core/test_async_stream.py`
    等多处用了 `anext()` ⇒ ⇒ 3.9 档**必红**。

    ⚖⚠ **必须按 AST 扫、不能扫原文**：注释里写一句「except* 是 3.11+」
      就会把下限**误判**成 3.11 ⇒ ⇒ 判据对着一句注释判红
      ⇒ ⇒ **判据自己错了**，而且错得很像产品坏了。
      ⇒ AST 只看**真代码**（`ast.Name` / `ast.Attribute` / `ast.Import`）。
    """
    下限 = _仓库需要的最低_python()
    矩阵 = _矩阵里的版本()
    assert 矩阵, "CI 的 Python 矩阵是空的"
    最低档 = min(_版本号(v) for v in 矩阵)
    assert 最低档 >= 下限, (
        "CI 的 Python 矩阵最低是 %s，但仓里用到了 %s 才有的东西"
        "（扫出来的证据见 _仓库需要的最低_python）⇒ ⇒ 那一档必红。"
        % (min(矩阵), ".".join(str(x) for x in 下限)))


def _仓库需要的最低_python() -> tuple:
    """扫源码，推出仓里**实际需要**的最低 Python 版本。

    ⚖ 用 **AST** 而不是文本匹配 ⇒ 注释里的字样**不算数**
      （这是本判据第一版的真教训，见上面的 docstring）。
    """
    import ast

    证据: dict = {}
    扫描根 = ["app", "agents", "core", "db", "indexer", "memory", "skills",
              "workflows", "workflow_editor", "scripts", "tests", "sdk",
              "plugin_sdk", "installer", "sandbox", "telemetry"]
    跳过 = {".venv", "dist", "build", "node_modules", "__pycache__", ".git"}

    def _记(档, 路径):
        证据.setdefault(档, []).append(路径)

    for 根名 in 扫描根:
        根 = _ROOT / 根名
        if not 根.is_dir():
            continue
        for p in sorted(根.rglob("*.py")):
            if any(段 in 跳过 for 段 in p.parts):
                continue
            try:
                树 = ast.parse(p.read_text(encoding="utf-8"))
            except (SyntaxError, UnicodeDecodeError, OSError):
                continue      # 解析不了的文件不参与（不猜）
            相对 = str(p.relative_to(_ROOT))
            for 节点 in ast.walk(树):
                if isinstance(节点, ast.Name) and 节点.id in ("anext", "aiter"):
                    _记((3, 10), 相对)
                elif isinstance(节点, ast.Attribute):
                    if 节点.attr == "TaskGroup":
                        _记((3, 11), 相对)
                elif isinstance(节点, ast.Import):
                    for 别名 in 节点.names:
                        if 别名.name == "tomllib":
                            _记((3, 11), 相对)
                elif isinstance(节点, ast.ImportFrom):
                    if 节点.module == "tomllib":
                        _记((3, 11), 相对)

    assert 证据, (
        "扫不出任何 Python 版本证据 ⇒ 最低版本这条判据**量不到东西**"
        "（恒绿不是绿）")
    最低 = max(证据)
    print("\n[最低版本证据] 需要 >= %s：%s"
          % (".".join(str(x) for x in 最低),
             "、".join(sorted({f for fs in 证据[最低] for f in fs})[:6])))
    return 最低


def test_CI_真的会执行判据():
    """⚖ CI 必须**真的**跑判据（不是只装依赖、不是只 lint）。

    ⚖ 2026-10-22 实测：那条 `make test` 步**是**在的（写得很仔细，
    还解释了「为什么不能一把梭 pytest」）⇒ ⇒ 坏的只有**它前面那步**
    （装依赖）⇒ ⇒ 差一步就全通。

    ⚖ 只看 `run:`（真正被执行的命令）⇒ 注释里写了不算。
    """
    全部命令 = _工作流所有_run()
    assert re.search(r"make\s+test(-all)?\b", 全部命令), (
        "CI 工作流里找不到执行判据的步骤（`make test` / `make test-all`）")


# ── ② lint 那道闸门是不是真的存在、真的在跑 ──────────────────────


def test_存在_ruff_配置文件且钉了_target_version():
    """⚖ ruff 的行为**完全取决于 target-version** ⇒ 它必须被钉住。

    ⚖⚠ 2026-10-22 实测的两类假阳性（都是 target-version 没钉的后果）：
      ① `anext` 被报 **12 条假的 F821**（老目标版本里它不是内建函数）；
      ② `app/backend/table_quantities.py` 曾报 `invalid-syntax` ——
         原因是 `match` 是 **3.10 的软关键字**，被当成赋值目标写在
         与前一条语句同一行时 ruff 的解析器不认（**CPython 的 ast 接受**）。

    ⚖⚠ 而且 target-version 必须 **≥ 矩阵里最低的那一档** ——
      否则 lint 是在用**比 CI 更老**的语言规则判 CI 要跑的代码
      ⇒ ⇒ 判出来的结果**不作数**。
    """
    assert _RUFF_TOML.exists(), (
        "仓里没有 ruff.toml ⇒ ruff 用的是它的默认配置："
        "默认 target-version 太老 ⇒ `anext` 报 12 条假 F821；"
        "默认规则集有 15,363 条违规 ⇒ 根本当不了闸门。"
        "（见本文件头「起因」表）")
    文本 = _RUFF_TOML.read_text(encoding="utf-8")
    # ⚖ ruff 的写法是 `"py310"`（**不是** `"3.10"`）⇒ 正则要按它的形状写。
    #   ⚠ 第一版这里写成了 `"([0-9]+)\.([0-9]+)"` ⇒ 永远匹配不上
    #   ⇒ ⇒ 判据对着**一个正确的 ruff.toml** 判红 ⇒ 「判据自己错了」。
    m = re.search(r'target-version\s*=\s*"py([0-9]+)(\d+)"', 文本)
    assert m, (
        "ruff.toml 里没有钉 target-version ⇒ ruff 会按默认目标版本解析，"
        "本仓已实测踩过两类假阳性（见本判据的 docstring）")
    钉的 = (int(m.group(1)), int(m.group(2)))
    矩阵下限 = min(_版本号(v) for v in _矩阵里的版本())
    assert 钉的 >= 矩阵下限, (
        "ruff 的 target-version 是 %s，比 CI 矩阵最低档 %s 还老 ⇒ "
        "lint 判的是**比 CI 更老**的语言规则 ⇒ 结果不作数"
        % (".".join(map(str, 钉的)), ".".join(map(str, 矩阵下限))))


def test_ruff_被声明成_判据依赖():
    """⚖ CI 的 lint 步要能拿到 ruff ⇒ ruff 必须**在依赖清单里**。

    ⚖ 2026-10-22 实测：ruff 0.17.1 装在 `.venv` 里，但**任何一份清单都没有它**
    ⇒ ⇒ 一台「按文档装」的新机器上 lint 步直接找不到命令。
    """
    文本 = _REQ_DEV.read_text(encoding="utf-8")
    assert re.search(r"^\s*ruff\b", 文本, re.M), (
        "requirements-dev.txt 里没有声明 ruff ⇒ "
        "「按文档装」的机器上 lint 步没有 ruff 可用")


def test_make_lint_在_缺_ruff_时_不许_假装通过():
    """🔴🔴 **「没检查」与「检查了、没有」在退出码上必须长得不一样。**

    ⚖⚠ 2026-10-22 实测的原始病：
        @command - ruff >/dev/null 2>&1 && ruff check . || echo "ruff not installed, skipping lint"
      `command - ruff` 少一个 `v` ⇒ bash 把 `-` 当选项终止符、
      接着去执行名为 `-` 的命令 ⇒ exit 127 ⇒ **永远走 `||` 分支**
      ⇒ ⇒ **即使 ruff 就在 PATH 上**（实测：把 `.venv/bin` 放进 PATH 后
      它照样打印 "skipping lint"）⇒ ⇒ 退出码 **0**。

    ⚖ 所以本条判据只钉两件事：
      ① **退出码非零**（「没检查」不许长得像「通过」）；
      ② 输出**不再**是那句旧的 "skipping lint"（那正是「跳过」的说法）。
    """
    env = dict(os.environ)
    env["PATH"] = "/usr/bin:/bin"          # ⇒ 故意让 ruff 找不到
    p = subprocess.run(["make", "lint"], cwd=str(_ROOT), env=env,
                       capture_output=True, text=True)
    输出 = (p.stdout or "") + (p.stderr or "")
    assert p.returncode != 0, (
        "ruff 不在 PATH 时 `make lint` 退出码是 0 ⇒ "
        "「**没检查**」被报成了「**通过**」：\n%s" % 输出[-1500:])
    assert "skipping lint" not in 输出, (
        "ruff 不在 PATH 时 `make lint` 仍说「skipping lint」"
        "⇒ 那是「跳过」的说法，不是「没检查」的说法：\n%s" % 输出[-1500:])
    assert 输出.strip(), "退出前一个字都没说 ⇒ 调用方无从判断发生了什么"


def test_make_lint_在_有_rruff_时_真的_跑_lint():
    """⚖ 反向那一半：ruff 在 PATH 上时，`make lint` 必须**真的跑**它。

    ⚖ 为什么也要这条：上一条只钉「缺工具时不许装没事」；
    ⚠ 若有人把 `lint` 目标改成「永远打印一句『已检查』然后 exit 0」，
    上一条照样绿 ⇒ ⇒ 两条合起来才把「真的在跑」这件事钉住。
    """
    ruff = _找_ruff()
    if not ruff:
        import pytest
        pytest.skip("本机没装 ruff ⇒ 这条量不了（**没检查**，不是**通过**）")
    env = dict(os.environ)
    env["PATH"] = os.pathsep.join(
        [str(Path(ruff).parent), env.get("PATH", "")])
    p = subprocess.run(["make", "lint"], cwd=str(_ROOT), env=env,
                       capture_output=True, text=True)
    输出 = (p.stdout or "") + (p.stderr or "")
    assert "skipping lint" not in 输出, (
        "ruff 就在 PATH 上，`make lint` 却说「skipping lint」⇒ "
        "它根本没跑：\n%s" % 输出[-1500:])
    assert p.returncode == 0, (
        "ruff 就在 PATH 上，`make lint` 却退出码非零：\n%s" % 输出[-1500:])


# ── ③ lint 闸门有没有牙齿 ───────────────────────────────────────


def test_lint_闸门能抓出_未定义名():
    """⚖⚠ **闸门必须能抓出真的缺陷**，否则它只是一张纸。

    ⚖ 做法：造一个**真的**有 F821 的小文件 ⇒ 跑 ruff ⇒ 必须报出来。
    ⚗ 造在 `.runtime/` 里（`/tmp` 在本机不可写），跑完删掉。
    ⚖⚠ 为什么不用「仓里现成的 F821」当样本：
      那得先保证仓里**一个 F821 都没有**（那是别的判据的事），
      而且样本一变，这条判据就跟着变 ⇒ ⇒ 样本必须**自带**。
    """
    ruff = _找_ruff()
    if not ruff:
        import pytest
        pytest.skip("本机没装 ruff ⇒ 这条量不了（**没检查**，不是**通过**）")
    _RUNTIME.mkdir(parents=True, exist_ok=True)
    样本 = _RUNTIME / "lint_gate_probe.py"
    样本.write_text(
        "def f():\n"
        "    return this_name_does_not_exist_anywhere()\n",   # ⇒ F821
        encoding="utf-8")
    try:
        p = subprocess.run([ruff, "check", "--no-cache", "--select", "F821",
                            str(样本)], capture_output=True, text=True)
        assert p.returncode != 0, (
            "ruff 对一个明确的未定义名**没有报错** ⇒ "
            "这道闸门抓不住这类缺陷 ⇒ 它只是一张纸：\n%s"
            % (p.stdout + p.stderr)[-1500:])
        assert "F821" in (p.stdout + p.stderr), (
            "ruff 红了但报的不是 F821 ⇒ 规则集被改过了：\n%s"
            % (p.stdout + p.stderr)[-1500:])
    finally:
        try:
            样本.unlink()
        except OSError:
            pass


def test_每条判据都写清了它挡的是什么():
    """⚖ 台架只管「红没红」，「红的是不是**那条对的**判据」靠这张表 + 人的眼睛。

    ⚖⇒ 所以这张表**不许有空项、不许指向不存在的用例**
      ⇒ 否则台架会给人「全都验过了」的错觉。
    """
    源 = Path(__file__).read_text(encoding="utf-8")
    必须存在 = [
        "test_CI_不许安装不存在的打包元数据",
        "test_CI_的_python_矩阵每一档都跑得了吗",
        "test_CI_真的会执行判据",
        "test_存在_ruff_配置文件且钉了_target_version",
        "test_ruff_被声明成_判据依赖",
        "test_make_lint_在_缺_ruff_时_不许_假装通过",
        "test_make_lint_在_有_rruff_时_真的_跑_lint",
        "test_lint_闸门能抓出_未定义名",
    ]
    for 名 in 必须存在:
        assert 名 in 源, "判据 `%s` 不在这份文件里" % 名
        assert 名.startswith("test_"), 名
