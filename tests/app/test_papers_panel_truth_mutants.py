"""在隔离的 Python 子进程中验证论文库统计判据的反例。

工作台的筛选、索引计数和引用提示由
harness/packages/client/ui-nexus-workbench/tests/workbench-ux.client.spec.tsx
直接验证。这里只对 Python 统计判据施加变异。
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

#: ⚖ 后端变异：名字 → （守它的判据 / 期望红的那条用例）
BACKEND_MUTANTS = {
    "M1_body_grade_counts_恒零": {
        "criterion": "tests/app/backend/test_papers_stats_body_grades.py",
        "expect": "test_统计行的正文档档位篇数_与卡片徽章逐篇一致",
    },
    "M2_量不到折成零": {
        "criterion": "tests/app/backend/test_papers_stats_body_grades.py",
        "expect": "test_没有chunks表时档位是None_不是零",
    },
    "M3_阈值另写一套": {
        "criterion": "tests/app/backend/test_papers_stats_body_grades.py",
        "expect": "test_统计行的正文档档位篇数_与卡片徽章逐篇一致",
    },
}


def _run_pytest(criterion: str, mutant: str = "") -> tuple:
    """跑一个判据 `.py`（后端变异走子进程插件）。"""
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    env["PYTHONPATH"] = os.pathsep.join(
        [str(_ROOT / "tests" / "app"), env.get("PYTHONPATH", "")]).strip(os.pathsep)
    if mutant:
        env["PAPERS_STATS_MUTANT"] = mutant
    else:
        env.pop("PAPERS_STATS_MUTANT", None)
    p = subprocess.run(
        [sys.executable, "-B", "-m", "pytest", criterion, "-q",
         "-p", "papers_stats_mutant_plugin", "-p", "no:cacheprovider", "--no-header"],
        cwd=str(_ROOT), env=env, capture_output=True, text=True, timeout=300)
    return p.returncode, (p.stdout + p.stderr)


@pytest.mark.parametrize("mutant", sorted(BACKEND_MUTANTS), ids=sorted(BACKEND_MUTANTS))
def test_后端变异_改坏产品_判据必须变红(mutant: str) -> None:
    """⚖⚠ 把后端改坏 ⇒ 判据必须红，且红的是**指定的那条**。"""
    spec = BACKEND_MUTANTS[mutant]
    base_code, base_out = _run_pytest(spec["criterion"])
    assert base_code == 0, (
        "判据文件本身就不是全绿 ⇒ 下面那次红不算数：\n%s" % base_out[-2000:])

    code, out = _run_pytest(spec["criterion"], mutant)
    assert code != 0, (
        "把「%s」改坏后判据**照样全绿** ⇒ 这些断言没在守这个行为。\n%s"
        % (mutant, out[-2000:]))
    assert "UsageError" not in out, (
        "变异插件自己报错了 ⇒ 这次红不算数：\n%s" % out[-2000:])
    failed = [ln for ln in out.splitlines() if ln.startswith("FAILED")]
    assert any(spec["expect"] in ln for ln in failed), (
        "变异「%s」确实让判据变红了，但**红的是别的判据** ⇒ 期望红的是 `%s`，"
        "实际 FAILED 名单是：\n%s"
        % (mutant, spec["expect"], "\n".join(failed) or "(空)"))


# ══════════════ 台架自身的安全性质 ══════════════


def test_变异台不会把父进程的产品改坏() -> None:
    """⚖⚠ 变异只许活在**子进程**里。

    ⚠ 这条是本台架**自己的**安全性质：它既然代替「原地改源码」，
      就必须证明自己**没有**在父进程留下变异态
      （否则同事在同一个工作区里跑测试时，会看到一份不存在的产品行为）。
    """
    from app.backend import library

    assert library._body_grade_counts.__module__ == "app.backend.library", \
        "父进程里的 _body_grade_counts 被人换过了：%r" % (library._body_grade_counts,)
    assert library._body_grade_counts.__name__ == "_body_grade_counts", \
        library._body_grade_counts


def test_每条变异都写清了它该打红哪条判据() -> None:
    """⚖ 台架只管「红没红」，「红的是不是**那条对的**判据」靠这张表 + 人的眼睛。

    ⚖⇒ 所以这张表**不许有空项、不许指向不存在的用例**
      ⇒ 否则台架会给人「全都验过了」的错觉。
    """
    sys.path.insert(0, str(_ROOT / "tests" / "app"))
    import papers_stats_mutant_plugin as plug  # noqa: E402

    assert sorted(plug.MUTANTS) == sorted(BACKEND_MUTANTS), \
        "插件里的变异与台架的表对不上：%s vs %s" % (
            sorted(plug.MUTANTS), sorted(BACKEND_MUTANTS))

    for mutant, spec in BACKEND_MUTANTS.items():
        src = (_ROOT / spec["criterion"]).read_text(encoding="utf-8")
        assert spec["expect"] in src, \
            "变异「%s」指向的判据「%s」在 %s 里不存在" % (
                mutant, spec["expect"], spec["criterion"])
