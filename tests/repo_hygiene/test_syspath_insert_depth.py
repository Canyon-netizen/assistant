#!/usr/bin/env python3
# tests/repo_hygiene/test_syspath_insert_depth.py
#
# 被测对象：全仓 `sys.path.insert(..., Path(__file__).resolve().parents[N])`
#           里的 **N 是否等于该文件到仓库根的层数**。
#
# ── 这个 bug 的形状 ──
# 2026-10-02 实测：`pytest tests/b4 -q` 直接 **10 errors during collection**，
# 而且是长期如此、不是偶发：
#
#     ImportError: cannot import name 'yaml_format' from 'skills'
#                  (/Users/zhourui/code/assistant/tests/skills/__init__.py)
#
# 根因：`tests/b4/*.py` 里 10 个文件都写着
#
#     sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
#
# `parents[1]` 只有在「文件直接躺在仓库根」时才是根。
# 对 `tests/b4/test_x.py` 来说它是 **`tests/`**。
# 于是每个 b4 模块一被导入，就把 `tests/` 顶到 `sys.path[0]`，
# 排在仓库根**前面**；接着 `from skills import yaml_format` 命中
# `tests/skills/` 而不是真的 `skills/`。
#
# 为什么难发现：一旦绑定成功就**缓存进 sys.modules**，后面的模块全部跟着错，
# 而且没有任何异常提示「你导入的可能是另一个包」。
#
# 为什么难在本地发现：不是环境相关 —— 这 10 个模块在本机也一直是收不上的。
# 之所以没人看见，是因为 `make test` 早已被 `test_skill_auto.py` 的 mock 泄漏
# 搞得全量数字不可信（见 CLAUDE.md），没人逐目录看退出码。
#
# 所以守卫要钉两件事：
#   1. 静态：所有文件的 parents 索引 == 文件深度（**含负控，证明判定函数不是恒真**）
#   2. 端到端：`tests/b4` 零错误收集（实测结果，而非推断）
"""守卫：测试文件里 sys.path.insert 的 parents 索引必须等于它到仓库根的层数。"""

import ast
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

SKIP_PREFIX = ("sdk/", "dist/", "build/", ".cache/", "node_modules/", ".venv/", "venv/")


def _file_expr(node) -> bool:
    """这个表达式链里有没有 `__file__`（即 `Path(__file__).resolve().parents[N]`）。"""
    for n in ast.walk(node):
        if isinstance(n, ast.Name) and n.id == "__file__":
            return True
    return False


def _parents_index_in(expr):
    """表达式树里第一个 `Path(__file__).resolve().parents[N]` 的 N，没有则 None。"""
    for sub in ast.walk(expr):
        if not (isinstance(sub, ast.Subscript)
                and isinstance(sub.value, ast.Attribute)
                and sub.value.attr == "parents"):
            continue
        if not _file_expr(sub.value):
            continue
        sl = sub.slice
        if hasattr(ast, "Index") and isinstance(sl, ast.Index):  # py3.8/3.9
            sl = sl.value
        if isinstance(sl, ast.Constant) and isinstance(sl.value, int):
            return sl.value
    return None


def _assigned_parents(tree) -> dict:
    """`X = ...parents[N]` → {X: N}。

    ⚠ 存在的理由：真实踩过的**另一种**写法是

        ROOT = Path(__file__).resolve().parents[4]
        sys.path.insert(0, str(ROOT))

    `parents[4]` 不在 insert 的实参子树里，只看实参的规则**完全看不见它** ——
    而它照样把错的目录顶到 `sys.path[0]`。
    实测：`tests/app/backend/test_onboarding_suggest.py` 就是这个形态且索引写错，
    同目录 `test_monitor_ollama_honesty.py` 的同款错误被抓到了，它没被抓到。
    同一个 bug、同一层深度，一个红一个绿 —— 差别只在写法。
    """
    out = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue
        n = _parents_index_in(node.value)
        if n is None:
            continue
        for t in node.targets:
            if isinstance(t, ast.Name):
                out[t.id] = n
    return out


def _parents_indexes(src: str):
    """取出**所有 `__file__` 链上的 `parents[N]`** 里的 N。

    ⚠ 为什么必须走 ast 而不是正则 —— 这条守卫被自己的注释绊倒过一次：
      本文件头部把错误写法当例子**原样引用**在注释里
      （`sys.path.insert(0, str(Path(__file__).resolve().parents[1]))`），
      正则扫全文时把自己判成了「parents[1] 错位」，于是测试红。
      而这个仓库的注释密度极高（到处解释「为什么这么写」），
      任何一处举例都可能触发同一个假阳性。
      **断言「不许出现某串」时，注释是头号敌人** —— 只有 ast 能只认代码。

    第一版 ast 写错过一次：只找 `sys.path.insert(...)` 的**直接参数**里的
    `Subscript`，而真实写法是 `str(Path(__file__).resolve().parents[2])`
    —— `parents[N]` 包在 `str()` 里面，不是直接参数。于是扫出 **0 处**，
    是守卫自带的「规则本身失效了？」（断言匹配数 > 10）当场抓住的。
    教训：**给检查器加"它自己还活着吗"的断言**，否则失效是静默的。

    ⚠ 规则**故意只覆盖 `sys.path.insert/append` 的实参**，不覆盖所有
      `__file__.parents[N]`。试过更宽的版本（扫全文所有 `parents[N]`），
      立刻多出 14 条，其中大部分是**假阳性** —— 比如
      `db/dpr_source.py` 的 `parents[2]`、`workflow_editor/*.py` 的 `parents[2]`
      未必是想定位仓库根，可能刻意指向仓库**之上**。
      只有「把错的目录顶到 `sys.path[0]`」才会造成遮蔽，
      把规则放宽到会误报真代码，守卫就会被当成噪声忽略 —— 那比漏报更糟。
    """
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        if not (isinstance(f, ast.Attribute) and f.attr in ("insert", "append")):
            continue
        if not (isinstance(f.value, ast.Attribute) and f.value.attr == "path"):
            continue
        for arg in node.args:
            for sub in ast.walk(arg):
                if not (isinstance(sub, ast.Subscript)
                        and isinstance(sub.value, ast.Attribute)
                        and sub.value.attr == "parents"):
                    continue
                if not _file_expr(sub.value):
                    continue
                sl = sub.slice
                if hasattr(ast, "Index") and isinstance(sl, ast.Index):  # py3.8/3.9
                    sl = sl.value
                if isinstance(sl, ast.Constant) and isinstance(sl.value, int):
                    yield sl.value

    # 第二遍：「先赋值给变量、再 insert 那个变量」的形态（见 _assigned_parents）
    names = _assigned_parents(tree)
    if not names:
        return
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        if not (isinstance(f, ast.Attribute) and f.attr in ("insert", "append")):
            continue
        if not (isinstance(f.value, ast.Attribute) and f.value.attr == "path"):
            continue
        for arg in node.args:
            for sub in ast.walk(arg):
                if isinstance(sub, ast.Name) and sub.id in names:
                    yield names[sub.id]


def _index_for(rel: str) -> int:
    """文件在 rel 路径下时，仓库根是 parents[几]。

    tests/b4/test_x.py -> 3 段 -> parents[2]
    tests/test_x.py    -> 2 段 -> parents[1]
    test_x.py          -> 1 段 -> parents[0]
    """
    return len(Path(rel).parts) - 1


def _wrong(rel: str, used: int) -> bool:
    return used != _index_for(rel)


# ── 1. 判定函数自证（有已知答案，不是恒真/恒假）──

@pytest.mark.parametrize("rel,used,expected", [
    ("tests/b4/test_x.py", 1, True),      # 本次真实踩的坑
    ("tests/b4/test_x.py", 2, False),     # 修好之后
    ("tests/test_x.py", 1, False),
    ("tests/test_x.py", 0, True),
    ("test_x.py", 0, False),
    ("test_x.py", 1, True),
])
def test_判定函数本身有已知答案(rel, used, expected):
    """负控：把判定函数单独拎出来喂已知答案。

    不这么做的话，一个恒返回 False 的 `_wrong` 也能让下面那条全仓扫描
    永远绿 —— 守卫最典型的失效方式。
    """
    assert _wrong(rel, used) is expected


def test_先赋值再insert的写法也必须被抓到():
    """负控：守卫新加的那一遍**不是死代码**。

    真实踩过的就是这个形态 —— `parents[N]` 不在 insert 的实参里，
    只扫实参的规则看不见它，于是同一个 bug、同一层深度，
    一个文件判红、另一个文件静悄悄绿着。
    """
    src = (
        "from pathlib import Path\n"
        "import sys\n"
        "ROOT = Path(__file__).resolve().parents[4]\n"
        "sys.path.insert(0, str(ROOT))\n"
    )
    got = list(_parents_indexes(src))
    assert 4 in got, \
        "「先赋值再 insert」这个形态没被抓到，扫出的是 %r（守卫第二遍是死的？）" % (got,)

    # 反向：索引写对时不应再报，且只报一次（防重复计数把 total 灌水）
    ok = list(_parents_indexes(src.replace("parents[4]", "parents[3]")))
    assert ok == [3], "写对时不该再报，且不应重复计数，实际 %r" % (ok,)

    # 纯赋值、从不 insert 的，**不该**报 —— 放宽松规则后最容易冒出来的假阳性
    only_assign = (
        "from pathlib import Path\n"
        "ROOT = Path(__file__).resolve().parents[9]\n"
        "print(ROOT)\n"
    )
    assert list(_parents_indexes(only_assign)) == [], \
        "只赋值不 insert 就该放过，放宽后的规则会误报真代码"


# ── 2. 全仓静态扫描 ──

def _tracked_py() -> list:
    git = subprocess.run(["git", "rev-parse", "--git-dir"],
                         capture_output=True, cwd=str(ROOT))
    if git.returncode != 0:
        pytest.skip("不在 git 仓库里（tarball 场景）")
    # ⚠ -z 不可省：`git ls-files` 默认对非 ASCII 路径做 C 风格转义并加引号
    #   （core.quotepath=true）。本仓有中文目录
    #   （app/skills/B多模态/…），不加 -z 拿回来的是
    #   '"app/skills/B\\345\\244\\232\\345\\252\\225/B-101-1-image-ocr.py"'，
    #   读文件直接 FileNotFoundError 被 except 吞掉 ——
    #   **那些文件从来没被这条守卫扫过**，而且是静默的。
    p = subprocess.run(["git", "ls-files", "-z", "*.py"],
                       capture_output=True, cwd=str(ROOT))
    assert p.returncode == 0, p.stderr
    return [f for f in p.stdout.decode("utf-8").split("\0")
            if f and not f.startswith(SKIP_PREFIX)]


def test_全仓没有索引错位():
    """真正区分好坏的守卫：扫所有**被 git 跟踪**的 .py。

    用 git ls-files 而不是 rglob：dist/ build/ 里那份打包拷贝不算数，
    而未入库的新文件在 CI 上也不存在。
    """
    bad = []
    total = 0
    for rel in _tracked_py():
        try:
            text = (ROOT / rel).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for used in _parents_indexes(text):
            total += 1
            if _wrong(rel, used):
                bad.append("%s: parents[%d]，但根是 parents[%d]"
                           % (rel, used, _index_for(rel)))
    assert total > 10, (
        "只匹配到 %d 处 sys.path.insert(...__file__.parents[N])，规则本身失效了？"
        "（2026-10-02 实测：1536 个文件里 20 处。掉到 10 以下先查是不是 ast 写坏了 —— "
        "第一版 ast 因为只找直接参数、没处理 str(...) 嵌套，扫出的是 **0 处**，"
        "全靠这条断言当场抓住）" % total)
    assert not bad, "parents 索引错位，会把 tests/ 顶到 sys.path[0] 遮蔽生产包：\n  " \
                    + "\n  ".join(bad)


# ── 3. 机制：遮蔽是真的 ──

def test_tests目录确实会遮蔽生产包():
    """负控：证明「parents[1] 插进来就会遮蔽」不是推理，是可复现的事实。"""
    code = "import sys; sys.path.insert(0, %r); import skills; print(skills.__file__)" \
        % str(ROOT / "tests")
    p = subprocess.run([sys.executable, "-c", code],
                       capture_output=True, text=True, timeout=60, cwd=str(ROOT))
    assert p.returncode == 0, p.stderr
    assert p.stdout.strip().startswith(str(ROOT / "tests")), (
        "tests/ 插到 sys.path[0] 居然没遮蔽 skills（解析到 %r）—— "
        "遮蔽机制变了，这个守卫还成不成立要重新评估" % p.stdout.strip())


# ── 4. 端到端：真的能收 ──

def test_tests_b4能零错误收集():
    """最强的守卫：让 pytest 自己在子进程里收一遍。

    前面都是对机制的推断，这条是**实测结果**。
    改之前这条是红的（10 errors during collection）。

    ⚠ 但它**只抓得住「全部错」**：实测把其中 1 个文件单独改回 parents[1]，
      这条仍然绿 —— 因为按字母序它排在最后，`skills` 早被前面的模块
      正确导入并缓存进 sys.modules 了。真正的逐处检测靠上面那条静态扫描。
      别因为这条绿就以为索引都对。
    """
    import os
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    p = subprocess.run(
        [sys.executable, "-m", "pytest", "tests/b4", "-q",
         "-p", "no:cacheprovider", "--co"],
        capture_output=True, text=True, timeout=300,
        cwd=str(ROOT), env=env,
    )
    assert p.returncode == 0, (
        "tests/b4 收集失败，10 个模块一个都没跑：\n"
        + "\n".join(p.stdout.strip().splitlines()[-15:]))
