"""守卫：产物指纹的**范围**必须只覆盖「真会被装进 .app 的那批文件」。

## 这条守卫钉的是什么

账本 **D44**：产物指纹原先收的是「**全部 git 跟踪文件**」（只排掉顶层 `tests/`）
⇒ 实测 **2,099 条** ⇒ ⇒ 里面绝大多数**根本不会进 .app**
（`.github/workflows/ci.yml` · `docs/**` · `plans/**` · `benchmarks/**` …）

⇒ **改一次 CI 配置就把入库产物判成「过期」** ⇒ ⇒ 这条判据会**永久红**，
而它指的不是真问题 ⇒ ⇒ 更糟的是：它把「产物确实过期」这条**真信号**淹没了
（每次改 CI 都红 ⇒ 没人再看它）。

⚠⚠ D44 处方②明写：**⛔ 别用「重建一次产物」糊过去** ⇒ ⇒ 下一个改 CI 的人
又会把它弄红 ⇒ ⇒ **必须先收窄口径**。

⇒ 本文件钉的是**口径**，不是「某个具体的文件在不在里面」。

## 为什么口径必须**从 spec 派生**，不能手写清单

D44 处方①：「要按**打包脚本实际拷了什么**来定，不要拍脑袋列」。
手写清单会漂 —— spec 改了、清单没改 ⇒ 判据默默变瞎。

⇒ 真相源是 `packaging/macos/pyinstaller.spec` 里的
`PROJECT_PACKAGES` / `DATA_DIRS` / `DATA_FILES` / `_DROP_*`。
⇒ 本文件**自己重新解析一遍 spec**（`ast`，不用产品的实现）
⇒ ⇒ 口径与实现对不上时，判据会红，而不是默默放过。

## 派生的三条规则（**都有实测支撑**，别凭直觉改）

⚖⚠⚖ 实测依据（解剖产物 PYZ，`PyInstaller.archive.readers`，5,335 个模块）：

| 规则 | 实测 |
|---|---|
| **datas** = `DATA_DIRS` 整树 + `DATA_FILES` | 精确 —— spec 怎么拷，口径就怎么收 |
| **PYZ** 只收「模块名是合法 Python 标识符」的 `.py` | `app/backend/c_c1/C-001-1-lru-eviction.py` 这种带连字符的 **import 不了** ⇒ PyInstaller 收不进 PYZ ⇒ 同类 **556** 个文件 |
| **PYZ** 不收 `tests/` `test/` 目录里的 | `app/backend/tests/**` 共 **211** 个文件 ⇒ PYZ 里 **0** 个 |

⚖⚠⚠⚠ **而 spec 里 `hidden_imports` 的过滤规则不是真相** ——
实测这三个文件**都在 PYZ 里**：

    skills/code/test_runner.py                （test_ 前缀）
    skills/skill_builder/test_runner.py
    skills/code/regex_test.py                 （_test 后缀）

⇒ 原因：`hidden_imports` 只是**补充**，PyInstaller 的**静态 import 分析**
照样会把它们收进来 ⇒ ⇒ 所以口径里**不抄**这两条过滤。

⚖⚠ **软链**：仓库根的 `plugin_sdk` 是软链 → `sdk/plugin_sdk`。
spec 里的包名是 `plugin_sdk`，git 跟踪的路径是 `sdk/plugin_sdk/…`
⇒ ⇒ 指纹的 key 必须是**仓库里真实跟踪的那条路径**。
另有一份 `sdk/plugin/plugin_sdk/`（11 个文件）**不进产物**，也不该进指纹
（账本 D32① 记着「两份 SDK 以哪份为准」还没拍板）。

## 跑法

    .venv/bin/python -m pytest tests/e1/test_artifact_fingerprint_scope.py -q
"""
from __future__ import annotations

import ast
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Dict, List, Set, Tuple

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.write_source_manifest import compute_manifest  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
SPEC_REL = "packaging/macos/pyinstaller.spec"

#: **明确不进产物**的顶层目录 —— 指纹里出现它们就是越界。
#: ⚖ 依据：spec 的 `PROJECT_PACKAGES` / `DATA_DIRS` 里一个都没有。
NEVER_PACKAGED_PREFIXES = (
    ".github/",
    ".runtime/",
    "benchmarks/",
    "docs/",
    "memory_store/",
    "packaging/",
    "plans/",
    "scripts/",
    "tests/",
)

#: 已移除的零引用历史目录 —— 绝不应重新出现在指纹或产物中。
NEVER_PACKAGED_EXACT = ("sdk/", "plugin_sdk/", "workflow_editor/")


# ── 独立解析 spec（⛔ 不用产品的实现）─────────────────────────────────
#
# ⚖ 为什么要自己再解析一遍：判据要是和产品共用一份派生逻辑，
#   产品改错了，判据会跟着错 ⇒ ⇒ 判据就成了摆设。
#   这份解析刻意用 `ast` + `Path.rglob`（产品用 `ast` + `os.walk`），
#   两边各写各的 ⇒ 对不上时红。

def _spec_literals(spec_path: Path) -> Dict[str, object]:
    tree = ast.parse(spec_path.read_text(encoding="utf-8"), filename=str(spec_path))
    out: Dict[str, object] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if isinstance(target, ast.Name):
                try:
                    out[target.id] = ast.literal_eval(node.value)
                except (ValueError, SyntaxError):
                    pass
    return out


def _spec_of(root: Path) -> Dict[str, object]:
    return _spec_literals(root / SPEC_REL)


def _git_tracked(root: Path) -> Set[str]:
    out = subprocess.run(["git", "-C", str(root), "ls-files", "-z"],
                         capture_output=True, check=True).stdout
    return {p for p in out.decode("utf-8", "replace").split("\0") if p}


def _repo_prefix(root: Path, rel: str) -> str:
    """把 spec 里的根（包名 / 目录名）换算成**仓库相对路径**。

    ⚠⚠ **必须解析软链**：spec 里写的是包名 `plugin_sdk`，
    而仓库里它落在 `sdk/plugin_sdk/` ⇒ ⇒ 用包名当前缀会误判「越界」。
    """
    p = (root / rel)
    try:
        return p.resolve().relative_to(root.resolve()).as_posix()
    except (ValueError, OSError):
        return rel


def _expected_packaged_files(root: Path) -> Set[str]:
    """按 spec 独立派生出「真会被装进 .app 的那批文件」（仓库相对路径）。

    ⚖⚠ **要再 ∩ git 跟踪**：产物对应的是「**提交进仓库**的那份源码」
    ⇒ 运行时生成的文件（实测：`config/gray_release.json`）不进指纹。
    ⚖ 这一刀少了它 ⇒ 本判据会把「运行时文件」当成漏收 ⇒ 假红。
    """
    spec = _spec_of(root)
    pkg_roots = list(spec["PROJECT_PACKAGES"])
    data_roots = list(spec["DATA_DIRS"])
    data_files = [rel for rel, _dest in spec["DATA_FILES"]]
    drop_dirs = set(spec["_DROP_DIRS"])
    drop_suffix = tuple(spec["_DROP_SUFFIX"])
    drop_files = set(spec["_DROP_FILES"])

    base = root.resolve()
    out: Set[str] = set()

    def _rel(p: Path) -> str | None:
        try:
            return p.resolve().relative_to(base).as_posix()
        except (ValueError, OSError):
            return None

    # datas：整目录
    for rel in data_roots:
        src = root / rel
        if not src.is_dir():
            continue
        for p in src.rglob("*"):
            if not p.is_file():
                continue
            parts = set(p.relative_to(src).parts)
            if parts & drop_dirs:
                continue
            r = _rel(p)
            if r is None:
                continue
            if p.name in drop_dirs or p.name.endswith(drop_suffix) or r in drop_files:
                continue
            out.add(r)

    # datas：单文件
    for rel in data_files:
        p = root / rel
        if p.is_file():
            r = _rel(p)
            if r and r not in drop_files:
                out.add(r)

    # PYZ：包根下的 .py（合法标识符 + 不在 tests/test 目录）
    for pkg in pkg_roots:
        src = root / pkg
        if not src.is_dir():
            continue
        for p in src.rglob("*.py"):
            if not p.is_file():
                continue
            r = _rel(p)
            if r is None:
                continue
            rel_parts = r.split("/")
            if any(x in ("tests", "test") for x in rel_parts):
                continue
            if not p.name[:-3].isidentifier():
                continue
            if p.name.endswith(drop_suffix) or r in drop_files:
                continue
            out.add(r)
    return out & _git_tracked(root)


# ── 装置 ────────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def scope_keys() -> Set[str]:
    return set(compute_manifest(ROOT).keys())


# ── S1 ──────────────────────────────────────────────────────────────

def test_指纹不许包含明确不进产物的路径(scope_keys):
    """`.github/` `docs/` `plans/` … 改了它们与产物新不新鲜**无关**。

    ⚠ 这正是 D44 的病：收进指纹 ⇒ 任何 CI 改动都把入库产物判成「过期」。
    """
    bad = sorted(k for k in scope_keys
                 if k.startswith(NEVER_PACKAGED_PREFIXES)
                 or k.startswith(NEVER_PACKAGED_EXACT))
    assert not bad, (
        "这些路径**根本不会进 .app**，却进了产物指纹：\n"
        + "\n".join("  · " + b for b in bad[:30])
        + (f"\n  …共 {len(bad)} 个" if len(bad) > 30 else "")
        + "\n⇒ 改一个 CI 配置就把入库产物判成「过期」⇒ 这条判据会永久红，"
          "而它指的不是真问题（账本 D44）"
    )


# ── S2 ──────────────────────────────────────────────────────────────

def test_指纹必须覆盖spec会装的每个文件(scope_keys):
    """正方向：spec 说要装的，指纹里一个都不许少。"""
    expected = _expected_packaged_files(ROOT)
    missing = sorted(expected - scope_keys)
    assert not missing, (
        "这些文件**会被装进 .app**，却不在指纹里 ⇒ 改了它们不会触发重建：\n"
        + "\n".join("  · " + m for m in missing[:30])
        + (f"\n  …共 {len(missing)} 个" if len(missing) > 30 else "")
    )


# ── S3 ──────────────────────────────────────────────────────────────

def test_指纹不许超出spec的打包范围(scope_keys):
    """反方向：指纹里的每个文件都得在 spec 的某个根底下。

    ⚖ 与 S2 是一对：S2 管「不许少」，S3 管「不许多」。
    只有单向的话，口径可以往一个方向漂而没人发现。

    ⚖⚠ **根要解析软链**：spec 里写的是包名 `plugin_sdk`，
    仓库里它落在 `sdk/plugin_sdk/` ⇒ 用包名当前缀会**误判越界**。
    """
    spec = _spec_of(ROOT)
    roots = tuple([_repo_prefix(ROOT, r)
                   for r in list(spec["PROJECT_PACKAGES"]) + list(spec["DATA_DIRS"])])
    files = set(spec["DATA_FILES"] and [rel for rel, _d in spec["DATA_FILES"]])
    loose = sorted(k for k in scope_keys
                   if not (k in files or k.startswith(roots)))
    assert not loose, (
        "这些文件不在 spec 的任何打包根底下，却进了指纹：\n"
        + "\n".join("  · " + x for x in loose[:30])
        + (f"\n  …共 {len(loose)} 个" if len(loose) > 30 else "")
    )


# ── S4 ──────────────────────────────────────────────────────────────

def test_软链必须解析成仓库里真实跟踪的那条路径(scope_keys, tmp_path):
    """确认已移除的零引用目录不在指纹中，且 compute_manifest 能正确解析包目录软链。"""
    assert not any(k.startswith(("sdk/", "plugin_sdk/", "workflow_editor/")) for k in scope_keys), (
        "已删除的零引用目录仍出现在指纹中"
    )
    repo = tmp_path / "repo"
    (repo / "packaging" / "macos").mkdir(parents=True)
    (repo / "packaging" / "macos" / "pyinstaller.spec").write_text(
        'PROJECT_PACKAGES = ["pkg_alias"]\nDATA_DIRS = []\nDATA_FILES = []\n'
        '_DROP_DIRS = ()\n_DROP_SUFFIX = ()\n_DROP_FILES = ()\n',
        encoding="utf-8",
    )
    (repo / "vendor_pkgs" / "real_pkg").mkdir(parents=True)
    (repo / "vendor_pkgs" / "real_pkg" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "pkg_alias").symlink_to("vendor_pkgs/real_pkg")
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    manifest = compute_manifest(repo)
    assert "vendor_pkgs/real_pkg/__init__.py" in manifest
    assert "pkg_alias/__init__.py" not in manifest


# ── S5 ──────────────────────────────────────────────────────────────

def test_导入不了的模块名不进指纹(scope_keys):
    """`C-001-1-lru-eviction` 不是合法 Python 标识符 ⇒ import 不了。

    ⇒ PyInstaller 收不进 PYZ ⇒ 产物里根本没有它
    ⇒ ⇒ 改了它要重建 .app 是**白费力气**（而且会让这条判据误报）。

    ⚖⚠ **只看「只可能经 PYZ 进产物」的那一段**（在包根下、且**不在任何数据目录**下）：
    datas 段里的 .py 是**当数据拷**的（实测 `app/frontend/ui/A-001-1.py`
    —— 它既在包根 `app` 下，也在数据目录 `app/frontend` 下）
    ⇒ 它们**本来就在产物里** ⇒ ⇒ 用标识符规则去卡它们是**假红**。
    """
    spec = _spec_of(ROOT)
    pkg_prefixes = tuple(_repo_prefix(ROOT, r) for r in spec["PROJECT_PACKAGES"])
    data_prefixes = tuple(_repo_prefix(ROOT, r) for r in spec["DATA_DIRS"])
    bad = sorted(k for k in scope_keys
                 if k.endswith(".py")
                 and k.startswith(pkg_prefixes)
                 and not k.startswith(data_prefixes)
                 and not Path(k).name[:-3].isidentifier())
    assert not bad, (
        "这些文件名不是合法 Python 标识符 ⇒ import 不了 ⇒ 进不了 PYZ：\n"
        + "\n".join("  · " + b for b in bad[:20])
    )


# ── S6 / S7：作用域不变式（在临时夹具上做，⛔ 不碰真仓库）──────────────

FIXTURE_SPEC = '''\
PROJECT_PACKAGES = ["pkg"]
DATA_DIRS = ["data"]
DATA_FILES = [("single/one.txt", "single")]
_DROP_DIRS = {"__pycache__"}
_DROP_SUFFIX = (".pyc",)
_DROP_FILES = {"data/generated.json"}
'''


def _make_fixture(tmp: Path) -> Path:
    """造一个最小的「仓库」：有自己的 spec、包、数据目录、CI 配置。"""
    (tmp / "packaging" / "macos").mkdir(parents=True)
    (tmp / "packaging" / "macos" / "pyinstaller.spec").write_text(
        FIXTURE_SPEC, encoding="utf-8")
    (tmp / "pkg").mkdir()
    (tmp / "pkg" / "__init__.py").write_text("x = 1\n", encoding="utf-8")
    (tmp / "pkg" / "mod.py").write_text("y = 2\n", encoding="utf-8")
    (tmp / "pkg" / "tests").mkdir()
    (tmp / "pkg" / "tests" / "test_x.py").write_text("z = 3\n", encoding="utf-8")
    (tmp / "pkg" / "C-001-bad-name.py").write_text("w = 4\n", encoding="utf-8")
    (tmp / "data").mkdir()
    (tmp / "data" / "x.txt").write_text("hello\n", encoding="utf-8")
    (tmp / "data" / "generated.json").write_text("{}\n", encoding="utf-8")
    (tmp / "single").mkdir()
    (tmp / "single" / "one.txt").write_text("one\n", encoding="utf-8")
    (tmp / ".github" / "workflows").mkdir(parents=True)
    (tmp / ".github" / "workflows" / "ci.yml").write_text("on: push\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(tmp), "add", "-A"], check=True,
                   capture_output=True)
    return tmp


def test_改不进产物的文件不许让指纹变化(tmp_path):
    """反向臂：改 `.github/workflows/ci.yml` ⇒ 指纹必须**一字不变**。

    ⚖ 这是 D44 那条判据的**核心不变量** —— 它坏了的时候，正面症状
    （「产物过期」）会被淹没在这里。
    """
    root = _make_fixture(tmp_path / "repo")
    before = compute_manifest(root)
    assert before, "夹具本身就该产出非空指纹"

    (root / ".github" / "workflows" / "ci.yml").write_text("on: push\n# 改\n",
                                                           encoding="utf-8")
    after = compute_manifest(root)
    assert after == before, (
        "改了 `.github/workflows/ci.yml` 让指纹变了 ⇒ "
        "指纹收了不进产物的文件 ⇒ D44 的病又回来了"
    )


def test_改真源码必须让指纹变化(tmp_path):
    """正向臂：改 `pkg/mod.py` ⇒ 指纹必须变。

    ⚖ 反向臂（S6）单独存在会「恒绿」—— 哪怕指纹什么都不收它也绿。
    ⇒ ⇒ 必须配一条**正向臂**：该收的确实收到了。
    """
    root = _make_fixture(tmp_path / "repo")
    before = compute_manifest(root)
    assert "pkg/mod.py" in before, "夹具里 `pkg/mod.py` 应当进指纹"

    (root / "pkg" / "mod.py").write_text("y = 999\n", encoding="utf-8")
    after = compute_manifest(root)
    assert after.get("pkg/mod.py") != before.get("pkg/mod.py"), (
        "改了 `pkg/mod.py` 而指纹没变 ⇒ 指纹没在按内容算 ⇒ 这条判据恒绿"
    )


# ── S8：变异自证 ────────────────────────────────────────────────────

def test_变异自证_口径退回宽口径时判据必须红(tmp_path, monkeypatch):
    """把口径改回「全部 git 跟踪文件」⇒ S1/S3 必须红。

    ⚠⚠ **每条判据都要能被证伪**：光看 S1-S7 全绿，不能说明它们有牙齿
    ⇒ ⇒ 这里把产品的派生**换成一个故意错的**（宽口径），
    再断言 S1/S3 的检查**抓得住**。
    """
    import scripts.write_source_manifest as wsm

    def _wide(root: Path, scope=None) -> Dict[str, Path]:
        out = {}
        for rel in wsm._git_tracked_files(root) or []:
            p = root / rel
            if p.is_file():
                out[rel] = p
        return out

    assert hasattr(wsm, "_packaged_candidates"), (
        "产品里没有 `_packaged_candidates` ⇒ 口径还是旧的那套"
        "（收的是全部 git 跟踪文件）⇒ D44 的病还在"
    )
    monkeypatch.setattr(wsm, "_packaged_candidates", _wide)

    bad = sorted(k for k in set(compute_manifest(ROOT).keys())
                 if k.startswith(NEVER_PACKAGED_PREFIXES))
    assert bad, (
        "⚠⚠ 把口径换回宽口径后，S1 仍然抓不住越界路径 ⇒ "
        "S1 没有牙齿（它可能只是个恒真的摆设）"
    )
