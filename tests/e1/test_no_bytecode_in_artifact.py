r"""守卫：入库产物里**不许有字节码**，打包脚本必须真的在剔。

背景（2026-10-04 实测，三条都是数出来的不是猜的）
------------------------------------------------
`pyinstaller.spec` 的 DATA_DIRS 循环原本是 `datas.append((src, rel))`
—— 整棵目录树原样拷，`__pycache__` 跟着进产物。后果：

    git ls-files | grep -c '\.pyc$'   →  175
    其中 skills/tests/ 下的测试字节码 →   89

① `git status` 永远脏。2026-10-04 我用 `git add dist/…` 只想要本笔构建产物，
   结果把 89 个未跟踪 `.pyc` 一起扫进提交（`git add <目录>` 在该目录内
   与 `git add -A` 无差别 —— 那笔提交后来靠 amend 才纠正）。
② 产物里多出 175 个**只会被拒绝**的文件。实测产物里那份
   `skills/__pycache__/pdf_parser.cpython-311.pyc` 头部记录的源 size 是
   **30214**，并排的 `pdf_parser.py` 是 **32471** 字节 ⇒ 每次都被 Python
   的字节码校验判过期并重编译。
③ `.gitignore` 的 `__pycache__/` 与 `*.pyc` 对 bundle 内部无效
   （`.gitignore` 注释自己记着「这类规则会顺着路径前缀命中 bundle 内部」），
   所以这 175 个是靠 force-add 进去的。

## ⚠ 这条**不是**在说「产物会加载到旧字节码」

那是**可能的**但**今天没发生**：Python 的字节码缓存只比
(mtime 秒级整数, 字节长度)、不看内容，所以「等长 + 同秒」的 .pyc 能遮蔽 .py
（`896b597` 那笔踩的就是它）。而产物里这份的长度已经对不上，校验每次都拦。
换句话说：**今天靠的是运气（长度恰好对不上），不是机制。**

⇒ 修法是让产物根本不带 `.pyc`，把「靠运气」变成「结构上不可能」。

## 为什么第 3 条测试要**真跑一遍 spec**

只断言「产物里现在没有 .pyc」是不够的：源树一干净它就恒绿，
下一次有人把过滤删掉它也不会红。所以这里**执行 spec 自己的 datas 收集逻辑**，
用一棵**造出来的**脏树（`__pycache__/*.pyc` / `.DS_Store` / `tests/`）喂它，
断言该剔的剔了、该留的留了。

这比正则匹配 spec 文本强：spec 改写法（`Tree()` 换成别的）测试照样成立，
它验的是**行为**。
"""
import json
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import types
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent


def _plist_value(key):
    with (PROJECT_ROOT / "packaging/macos/Info.plist").open("rb") as stream:
        return plistlib.load(stream)[key]


APP = Path(os.environ.get("ASSISTANT_RELEASE_APP_PATH") or PROJECT_ROOT / "dist" / f"{_plist_value('CFBundleName')}.app")
RESOURCES = APP / "Contents" / "Resources"
SPEC = PROJECT_ROOT / "packaging" / "macos" / "pyinstaller.spec"


# ═══════════════ ① 产物里不许有字节码 ═══════════════


def test_产物里一个字节码都不许有():
    if not RESOURCES.is_dir():
        if os.environ.get("ASSISTANT_RELEASE_APP_PATH"):
            pytest.fail(f"指定产物缺少Resources: {APP}")
        pytest.skip("产物不存在，先 ./packaging/macos/build_app.sh")
    bad_pyc = [p for p in RESOURCES.rglob("*.pyc")]
    bad_dir = [p for p in RESOURCES.rglob("__pycache__") if p.is_dir()]
    assert not bad_pyc, (
        f"产物里有 {len(bad_pyc)} 个 .pyc：\n"
        + "\n".join(f"  {p.relative_to(RESOURCES)}" for p in bad_pyc[:10])
        + (f"\n  …共 {len(bad_pyc)} 个" if len(bad_pyc) > 10 else "")
        + "\n成因：pyinstaller.spec 的 DATA_DIRS 循环整树拷贝。"
          "修：过滤掉 __pycache__/*.pyc 后重建。"
    )
    assert not bad_dir, (
        f"产物里还有 {len(bad_dir)} 个 __pycache__ 目录：\n"
        + "\n".join(f"  {p.relative_to(RESOURCES)}" for p in bad_dir[:10])
    )


def test_git里不许跟踪任何字节码():
    """这一条管的是**仓库**，不是产物 —— 上一次事故就发生在这里。

    `git ls-files` 会把 175 个 `.pyc` 全列出来。断言的是「一个都没有」。
    """
    out = subprocess.run(["git", "-C", str(PROJECT_ROOT), "ls-files"],
                         capture_output=True, text=True, timeout=300)
    assert out.returncode == 0, f"git ls-files 失败：{out.stderr[:200]}"
    tracked = [p for p in out.stdout.splitlines()
               if p.endswith(".pyc") or p.endswith(".pyo")
               or "/__pycache__/" in p]
    assert not tracked, (
        f"仓库跟踪着 {len(tracked)} 个字节码文件：\n"
        + "\n".join(f"  {p}" for p in tracked[:10])
        + (f"\n  …共 {len(tracked)} 个" if len(tracked) > 10 else "")
        + "\n这些是 force-add 进去的（.gitignore 对 bundle 内部无效）。"
          "修：git rm --cached 之后重建，别再 force-add。"
    )


# ═══════════════ ③ spec 的过滤必须真的存在且真的在剔 ═══════════════
#
# 做法：把 spec 里**采集 datas 的那一段**抽出来真跑一遍。
# 不 stub 整个 Analysis（那会引入无关的失败面），只取到
# 「datas 已经收完」为止，所以按 `datas += collect_data_files` 那行切。

def _collect_datas_via_spec(root: Path) -> list:
    """真跑 spec 的 datas 收集逻辑，返回它会给 PyInstaller 的 [(src, dest)]。

    `root` 顶替项目根：spec 里 `ROOT_DIR` 是从 `__file__` 推的，
    这里直接改写那一行，让它在造出来的假树上跑。
    """
    src_text = SPEC.read_text(encoding="utf-8")
    lines = src_text.splitlines(keepends=True)
    cut = None
    for i, ln in enumerate(lines):
        if ln.startswith("datas += collect_data_files"):
            cut = i
            break
    if cut is None:
        raise AssertionError(
            "spec 里找不到 `datas += collect_data_files` —— "
            "采集段的切分锚点变了，判据的取法不成立"
        )
    body = "".join(lines[:cut])
    # ROOT_DIR / SPEC_DIR 用 spec 自己推的那两行改写成测试给的假根
    patched = []
    for ln in lines[:cut]:
        if ln.startswith("ROOT_DIR = "):
            patched.append('ROOT_DIR = %r\n' % str(root))
        elif ln.startswith("SPEC_DIR = "):
            patched.append('SPEC_DIR = %r\n' % str(root / "packaging" / "macos"))
        else:
            patched.append(ln)
    body = "".join(patched)

    fake = types.ModuleType("PyInstaller")
    utils = types.ModuleType("PyInstaller.utils")
    hooks = types.ModuleType("PyInstaller.utils.hooks")
    hooks.collect_data_files = lambda *a, **k: []
    hooks.collect_submodules = lambda *a, **k: []
    utils.hooks = hooks
    fake.utils = utils
    saved = {k: sys.modules.get(k) for k in ("PyInstaller", "PyInstaller.utils",
                                             "PyInstaller.utils.hooks")}
    sys.modules["PyInstaller"] = fake
    sys.modules["PyInstaller.utils"] = utils
    sys.modules["PyInstaller.utils.hooks"] = hooks
    try:
        ns: dict = {"SPEC": str(SPEC), "__name__": "spec_probe"}
        exec(compile(body, str(SPEC), "exec"), ns)
    finally:
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
    return list(ns.get("datas", []))


@pytest.fixture
def dirty_tree(tmp_path):
    """一棵**造出来的**脏树，形状照着 spec 的 DATA_DIRS 摆。

    ⚠ `Info.plist` / `entitlements.plist` 用**真文件**拷进去：spec 在采集 datas
      之前就会 `_load_info_plist()`，造假 plist 会让判据测在别的地方。
    """
    mac = tmp_path / "packaging" / "macos"
    mac.mkdir(parents=True)
    (tmp_path / "app").mkdir(parents=True)   # spec 开头断言 app/app.py 存在
    (tmp_path / "app" / "app.py").write_text("# entry\n", encoding="utf-8")
    real_mac = PROJECT_ROOT / "packaging" / "macos"
    for name in ("Info.plist", "entitlements.plist"):
        shutil.copy2(real_mac / name, mac / name)

    sk = tmp_path / "skills"
    (sk / "__pycache__").mkdir(parents=True)
    (sk / "tests" / "__pycache__").mkdir(parents=True)
    fe = tmp_path / "app" / "frontend" / "js"
    fe.mkdir(parents=True)
    (fe / "chat.js").write_text("window.__probe = 1;\n", encoding="utf-8")
    # 该留的
    (sk / "pdf_parser.py").write_text("SKILL_VERSION = '1.5.0'\n", encoding="utf-8")
    (sk / "pdf_parser.yaml").write_text("name: pdf_parser\n", encoding="utf-8")
    (sk / "tests" / "test_pdf_parser.py").write_text("def test_x(): pass\n", encoding="utf-8")
    # 该剔的
    (sk / "__pycache__" / "pdf_parser.cpython-311.pyc").write_bytes(b"\x00\x01fake")
    (sk / "__pycache__" / "router.cpython-311.pyc").write_bytes(b"\x00\x01fake")
    (sk / "tests" / "__pycache__" / "test_pdf_parser.cpython-311-pytest-9.1.1.pyc").write_bytes(b"\xfake")
    # ⚠ `.DS_Store` 要种在**某个 DATA_DIR 里面**。第一版种在 `app/` 下，
    #   而 DATA_DIRS 列的是 `app/frontend` / `app/assets` …，`app` 本身
    #   不在列表里 ⇒ walk 根本走不到 ⇒ 判据恒绿（变异 M4 就是这么溜过去的）。
    (sk / ".DS_Store").write_bytes(b"\x00\x00\x00\x01Bud1")
    (fe / ".DS_Store").write_bytes(b"\x00\x00\x00\x01Bud1")
    # ⚠ **`__pycache__` 里放一个非 .pyc 文件**。
    #   目录过滤与后缀过滤本来**冗余**：只要后缀过滤在，`__pycache__` 里的
    #   `.pyc` 就进不来 ⇒ 断言「产物里没有 .pyc」根本看不见目录过滤，
    #   把它删掉判据照样绿。这里放一个 .txt，目录过滤坏掉时它会被收进来。
    (sk / "__pycache__" / "notes.txt").write_text("not bytecode\n", encoding="utf-8")
    # ⚠ **不在 `__pycache__` 里的野字节码**：让后缀过滤单独可测（理由同上）。
    (sk / "stray.pyc").write_bytes(b"\x00\x01stray")
    (fe / "leftover.pyc").write_bytes(b"\x00\x01stray")
    return tmp_path


def test_spec真的剔掉字节码而留下真源码(dirty_tree):
    datas = _collect_datas_via_spec(dirty_tree)
    assert datas, "spec 一个数据文件都没收 —— 判据的取法坏了"

    names = [os.path.relpath(src, str(dirty_tree)) for src, _ in datas]
    kept = [n for n in names if n.endswith(".pyc") or "__pycache__" in n
            or n.endswith(".DS_Store")]
    assert not kept, (
        f"spec 仍然会把这些构建垃圾打进产物：{kept}\n"
        f"取法验证：它一共收了 {len(names)} 个文件，其中"
        f" .py 文件 {sum(1 for n in names if n.endswith('.py'))} 个"
    )
    # ⚠ 两层过滤**各自**都要有判据。它们是冗余的：任一层在，`.pyc` 就进不来，
    #   所以只看「产物里没有 .pyc」时，删掉**任何一层**判据都照样绿。
    #   下面两条把层拆开测（夹具里对应放了 `__pycache__/notes.txt` 与
    #   `skills/stray.pyc` 两个探针）。
    assert "skills/__pycache__/notes.txt" not in names, (
        "目录过滤失效了：walk 走进了 __pycache__（后缀过滤挡住了 .pyc，"
        "所以只看「没有 .pyc」发现不了这一层坏掉）"
    )
    assert "skills/stray.pyc" not in names and \
        "app/frontend/js/leftover.pyc" not in names, (
        "后缀过滤失效了：不在 __pycache__ 里的野字节码被收了进来"
    )
    # ⚠ 负控：**必须证明它真的在收**。
    #   只断言「没有 .pyc」的话，一棵空树也能过。
    #   ⚠ 取的是 `app/frontend/js/chat.js` 而不是 `app/app.py` ——
    #     DATA_DIRS 里列的是 `app/frontend` / `app/assets` …，
    #     `app/app.py` 是 PyInstaller 的**入口**，只进 PYZ，不进 datas。
    #     第一次写成 `app/app.py` 时它报「漏收了」，那是我的负控写错了，
    #     不是 spec 过滤过头。
    for must in ("skills/research/pdf_parser.py", "skills/research/pdf_parser.yaml",
                 "skills/tests/test_pdf_parser.py", "app/frontend/js/chat.js"):
        assert must in names, f"spec 把该收的 {must} 漏掉了 —— 过滤过头了：{sorted(names)[:20]}"


def test_spec的排除表不许被改空():
    """守卫自己：`__pycache__` 与 `.pyc` 必须在排除表里，且表不许是空的。"""
    src = SPEC.read_text(encoding="utf-8")
    ns: dict = {}
    # 只取排除表那一段
    start = src.index("_DROP_DIRS = ")
    end = src.index("_DROP_SUFFIX = ")
    end2 = src.index("\n", src.index(")", end))
    exec(compile(src[start:end2], str(SPEC), "exec"), ns)
    assert "__pycache__" in ns["_DROP_DIRS"], f"排除目录表里没有 __pycache__：{ns['_DROP_DIRS']}"
    assert any(s.endswith(".pyc") for s in ns["_DROP_SUFFIX"]), (
        f"排除后缀表里没有 .pyc：{ns['_DROP_SUFFIX']}"
    )
    assert len(ns["_DROP_DIRS"]) >= 1 and len(ns["_DROP_SUFFIX"]) >= 1, "排除表被改空了"


def test_spec_excludes_machine_registry_cache_without_dropping_source(dirty_tree):
    (dirty_tree/'skills/registry.json').write_text('{"metadata":{"local":"cache"}}')
    (dirty_tree/'skills/registry.yaml').write_text('skills: []')
    names=[os.path.relpath(src,str(dirty_tree)) for src,_ in _collect_datas_via_spec(dirty_tree)]
    assert 'skills/registry.json' not in names and 'skills/registry.yaml' in names
