"""`skills.research.semantic` 的**入口契约** —— 与 sklearn 装没装**无关**。

## 为什么这一份判据不许被跳过

第三十三轮把 `semantic` 从「非技能排除集」里放出来时，查出来一件事：

⚖ `skills/research/semantic.py` 里有**三处**同一个根因的受害者：

| 位置 | 原来的写法 | 后果 |
|---|---|---|
| `run()` :220 | `if not HAS_SKLEARN:` | `HAS_SKLEARN` 初值是 `None`（「还没试过」）⇒ `not None` 为真 ⇒ **永远**降级 |
| `skills/tests/test_semantic.py` | `pytest.mark.skipif(not HAS_SKLEARN, ...)` | 同上 ⇒ **整份判据永远被跳过** |
| `run()` 里的排序 | `np.argsort`（应为 `_np.argsort`） | 2026-10-22 已修，但**没人验过**（判据从没跑） |

⇒ ⇒ **`semantic` 这个技能从来没工作过，而它的判据从来没执行过** ⇒ ⇒
它登记在 `skills/registry.yaml:121`、有一份完整的技能元数据 yaml ⇒
⇒ **看起来像个技能，其实是个从来没被验证过的影子**。

⚖⚠ **这一族是本项目反复治的「假绿灯」的另一个方向**：
不是「判据红而产品是对的」，而是**「判据绿（跳过）而产品是坏的」**。

⇒ ⇒ 所以这一份判据**故意不放在 sklearn 的跳过条件里** ⇒ ⇒
它必须在**任何机器上**都跑 ⇒ ⇒ 用**假 sklearn** 把「装了」那一支也测到。

## 四条判据

| 判据 | 钉的是 |
|---|---|
| D1 | `run()` 跑过之后**依赖必须已经被解析过**（`HAS_SKLEARN` 不许还是 `None`）⇒ 「**它必须真的去试**」 |
| D2 | 依赖可用时（**用假 sklearn 造出来**）⇒ `run()` **不许**再说「需要 scikit-learn」⇒ 「装了就能用」 |
| D3 | 依赖不可用时 ⇒ 必须返回**结构化的降级**（不抛、不返回 None）⇒ 「没装也要干净降级」 |
| D4 | 那份按 sklearn 跳过的判据文件，**跳过条件必须来自一次真实 import** ⇒ 不许拿「还没试过」的值来跳 |

⚖ **D1 是最关键的一条**：它**在每台机器上都成立**（装没装 sklearn 都一样）⇒ ⇒
D2/D3 那些依赖环境的断言只是补充 ⇒ ⇒ 不靠「本机装了什么」来证明 bug 存在。

⚖ **D2 用假 sklearn**：本机没装 scikit-learn ⇒ 真路由那一支**本机测不了**
⇒ ⇒ 塞一个**够用**的假 `TfidfVectorizer`（numpy 真算）⇒ ⇒
「装了就真的能用」这件事**在任何机器上都能验**。
"""
from __future__ import annotations

import subprocess
import sys
import types
from pathlib import Path

import numpy as np
import pytest

import skills.research.semantic as S

ROOT = Path(__file__).resolve().parents[2]


# ── 假 sklearn：够用就好，但要**真的算** ──────────────────────────────

class _FakeVec:
    """够用的假向量：支持 `@` 与 `.toarray()`（真路由就只用这两个）。"""

    def __init__(self, mat):
        self.mat = np.asarray(mat, dtype=float)

    @property
    def T(self):  # noqa: N802 - 照 numpy 的形状
        return _FakeVec(self.mat.T)

    def __matmul__(self, other):
        return _FakeVec(self.mat @ other.mat)

    def toarray(self):
        return self.mat


class _FakeTfidfVectorizer:
    """词频向量器（真算，不是恒等）—— 只为验「路由路径通不通」。"""

    def __init__(self, **_kwargs):
        self.vocab: list[str] = []

    def _counts(self, texts):
        rows = []
        for text in texts:
            counts = {}
            for word in str(text).lower().split():
                counts[word] = counts.get(word, 0) + 1
            rows.append([float(counts.get(w, 0)) for w in self.vocab])
        return rows

    def fit_transform(self, texts):
        self.vocab = sorted({w for t in texts for w in str(t).lower().split()})
        return _FakeVec(self._counts(texts))

    def transform(self, texts):
        return _FakeVec(self._counts(texts))


def _install_fake_sklearn(monkeypatch):
    """把一个假的 sklearn 塞进 `sys.modules` ⇒ `_ensure_sklearn()` 会成功。"""
    pkg = types.ModuleType("sklearn")
    feature = types.ModuleType("sklearn.feature_extraction")
    text = types.ModuleType("sklearn.feature_extraction.text")
    text.TfidfVectorizer = _FakeTfidfVectorizer
    feature.text = text
    pkg.feature_extraction = feature
    monkeypatch.setitem(sys.modules, "sklearn", pkg)
    monkeypatch.setitem(sys.modules, "sklearn.feature_extraction", feature)
    monkeypatch.setitem(sys.modules, "sklearn.feature_extraction.text", text)


def _install_broken_sklearn(monkeypatch):
    """塞一个**没有** `TfidfVectorizer` 的 sklearn ⇒ import 必然失败。"""
    pkg = types.ModuleType("sklearn")
    feature = types.ModuleType("sklearn.feature_extraction")
    text = types.ModuleType("sklearn.feature_extraction.text")
    feature.text = text
    pkg.feature_extraction = feature
    monkeypatch.setitem(sys.modules, "sklearn", pkg)
    monkeypatch.setitem(sys.modules, "sklearn.feature_extraction", feature)
    monkeypatch.setitem(sys.modules, "sklearn.feature_extraction.text", text)


def _reset(monkeypatch):
    """把模块全局复位成「还没试过」⇒ 每次调用都从头开始，不受用例顺序影响。"""
    monkeypatch.setattr(S, "HAS_SKLEARN", None)
    monkeypatch.setattr(S, "_np", None)
    monkeypatch.setattr(S, "_TfidfVectorizer", None)


def _one_skill_dir(tmp_path):
    (tmp_path / "registry.yaml").write_text(
        'skills:\n  - {name: x, file: x.yaml}\n', encoding="utf-8")
    (tmp_path / "x.yaml").write_text(
        'name: x\ndescription: exemplar skill\n', encoding="utf-8")
    return str(tmp_path)


# ── D1 ──────────────────────────────────────────────────────────────

def test_D1_run跑过之后依赖必须已经被解析过(monkeypatch):
    """⚠ 这是本文件最关键的一条：**在每台机器上都成立**。

    ⚖ 缺陷本体：`run()` 判 `if not HAS_SKLEARN:`，而那个值的初值是
    `None`（「还没试过」）⇒ ⇒ `not None` 为真 ⇒ ⇒ **永远**降级。

    ⚖ 判据钉的是「**它必须真的去试一次**」，不是「必须能用」
    ⇒ ⇒ 后者在没装 sklearn 的机器上根本测不了。
    """
    _reset(monkeypatch)
    assert S.HAS_SKLEARN is None
    S.run(query="anything")
    assert S.HAS_SKLEARN is not None, (
        "run() 跑完之后依赖状态仍然是 None（「还没试过」）⇒ "
        "⇒ 它**根本没去试** ⇒ ⇒ 永远走降级分支")


# ── D2 ──────────────────────────────────────────────────────────────

def test_D2_依赖可用时必须真的走通路由(monkeypatch, tmp_path):
    """装了就必须能用 —— 不许还挂着「需要 scikit-learn」。

    ⚖ 用**假 sklearn** ⇒ ⇒ 本机没装真 sklearn 也能验这一支。
    """
    _install_fake_sklearn(monkeypatch)
    _reset(monkeypatch)
    r = S.run(query="exemplar query", skills_dir=_one_skill_dir(tmp_path))
    assert "需要 scikit-learn" not in str(r.get("error", "")), (
        "依赖明明可用，却还说要装 scikit-learn ⇒ ⇒ 走的是降级分支")
    assert "results" in r, r
    assert r.get("count", 0) >= 1, r


# ── D3 ──────────────────────────────────────────────────────────────

def test_D3_依赖不可用时必须干净降级(monkeypatch):
    """反向自证：没装的时候不许炸，也不许装作没事。

    ⚖ 守卫不能变成「永远说能路由」—— 那在没装 sklearn 的机器上是假绿灯。
    """
    _install_broken_sklearn(monkeypatch)
    _reset(monkeypatch)
    r = S.run(query="anything")
    assert isinstance(r, dict), type(r)
    assert "需要 scikit-learn" in str(r.get("error", "")), r
    assert r.get("suggestion"), "降级必须给一条可执行的下一步：%r" % (r,)


# ── D4 ──────────────────────────────────────────────────────────────

def test_D4_那份判据文件的跳过条件必须来自一次真实import():
    """⚠ 缺陷本体：`pytest.mark.skipif(not HAS_SKLEARN, ...)`
    ⇒ 那个值是「还没试过」⇒ ⇒ **整份判据永远被跳过** ⇒ ⇒ 21 条用例从来没执行过。

    ⚖ 判据钉的是「**跳过条件来自一次真实的 import**」⇒ ⇒
    不接受「拿一个还没解析的哨兵值来跳」。

    ⚖⚠ **用 AST 判，不用文本判**：注释里提到 `HAS_SKLEARN` 是**正常的**
    （要讲清楚这段历史）⇒ ⇒ 文本判会把注释也当成代码 ⇒ ⇒ 那是另一类假红。
    ⇒ ⇒ 只看**代码**：`skipif(...)` 的条件里有没有引用那个哨兵值。
    """
    import ast
    src = (ROOT / "skills" / "tests" / "test_semantic.py").read_text(encoding="utf-8")
    tree = ast.parse(src)

    bad = []
    has_importorskip = False
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        # `pytest.importorskip(...)` ⇒ 真的去 import
        if isinstance(func, ast.Attribute) and func.attr == "importorskip":
            has_importorskip = True
        # `pytest.mark.skipif(<条件>)` ⇒ 条件里不许引用哨兵值
        if isinstance(func, ast.Attribute) and func.attr == "skipif" and node.args:
            if any(isinstance(n, ast.Name) and n.id == "HAS_SKLEARN"
                   for n in ast.walk(node.args[0])):
                bad.append("skipif 的条件里引用了 HAS_SKLEARN"
                           "（那个值的初值是 None「还没试过」）")

    assert has_importorskip, (
        "skills/tests/test_semantic.py 没有用 pytest.importorskip ⇒ "
        "⇒ 它的跳过条件不是来自一次真实 import")
    assert not bad, (
        "skills/tests/test_semantic.py 的跳过条件还是错的：\n  · %s"
        % "\n  · ".join(bad))


def test_D5_装了sklearn时那份判据必须真跑():
    """⚖ D4 是静态的（钉「机制」）；这一条是行为的（钉「效果」）。

    ⚖ 本机没装 scikit-learn ⇒ 这一支在本机**测不了** ⇒ ⇒ 明确 skip
    （「没检查」与「检查了、没有」必须长得不一样）。
    """
    import importlib.util
    if importlib.util.find_spec("sklearn") is None:
        pytest.skip("本机没装 scikit-learn ⇒ 「它真跑起来」这一支本机测不了")
    r = subprocess.run(
        [sys.executable, "-B", "-m", "pytest",
         "skills/tests/test_semantic.py", "-q", "--no-header",
         "-p", "no:cacheprovider", "--tb=no"],
        cwd=str(ROOT), capture_output=True, text=True, timeout=300)
    tail = r.stdout.strip().splitlines()[-1] if r.stdout.strip() else ""
    assert "passed" in tail, (
        "装了 scikit-learn，那份判据却一条都没跑（最后一行：%r）⇒ "
        "⇒ 它的跳过条件还是错的" % tail)
