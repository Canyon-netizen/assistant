#!/usr/bin/env python3
# tests/app/test_papers_panel_truth_mutants.py
#
# 变异自测：证明第十九轮那批判据**有牙齿**。
#
# ## 为什么要有这一份
#
# ⚠⚠ **全绿说明不了任何问题**，除非能证明它还会红。
#   判据写错了（断言方向反了、阈值太松、函数名写错）时，它照样绿
#   —— 而且**比没有判据更坏**（它让人以为这件事被守住了）。
#   ⇒ 每条判据配一条变异：把产品改坏 ⇒ 那条判据必须**当场变红**。
#
# ## ⚖⚠ 这里的变异方式：**一个文件都不碰**
#
# ⚠ 前端：把 `app/frontend/js/papers.js` **复制**一份到临时目录、在副本上改坏，
#   用环境变量 `PAPERS_JS_PATH` 让同一套判据去跑那一份副本
#   （`app/frontend/tests/_load_papers.mjs` 认这个变量）
#   ⇒ 源码一个字都不动 ⇒ 并行改同一个仓库的两个会话不会互相踩。
# ⚠ 后端：在**子进程**里替换 `app.backend.library` 的模块属性
#   （`tests/app/papers_stats_mutant_plugin.py`）⇒ 变异态只活在子进程。
#
# ⚠ 判别式：**变异台要证明的是「判据会红」，不是「源码被改过」**
#   ⇒ 达成同一目的、且不伤人的办法，就用这一种。
#
# ## 跑法
#     .venv/bin/python -m pytest tests/app/test_papers_panel_truth_mutants.py -q
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from tests.nodeenv import find_node  # noqa: E402

_PAPERS_JS = _ROOT / "app" / "frontend" / "js" / "papers.js"

#: ⚖ 前端变异：名字 → （改哪一段 / 改成什么 / 守它的判据 / 期望红的那条用例）
#:
#: ⚖ `old` 必须**在源码里恰好出现一次** ⇒ 台架每次都验这一点
#:   （改了两处 ⇒ 这个变异就不是「我想改的那个」了 ⇒ 这次红不算数）。
FRONTEND_MUTANTS = {
    "M1_facets_加载中说成后端没返回": {
        "old": "      if (st.loading) {",
        "new": "      if (false) {",
        "criterion": "app/frontend/tests/papers_panel_truth_states.test.mjs",
        "expect": "facets 还在路上",
    },
    "M2_档位量不到折成零": {
        "old": "      ? stats.body_grades : null;",
        "new": "      ? stats.body_grades : { body: 0, abstract_only: 0, none: 0 };",
        "criterion": "app/frontend/tests/papers_panel_truth_states.test.mjs",
        "expect": "正文档档位量不到",
    },
    "M3_判决又回到按分类说": {
        "old": "    if (typeof h.quotable === 'boolean') return h.quotable;",
        "new": "    if (false) return h.quotable;",
        "criterion": "app/frontend/tests/papers_hit_quotable.test.mjs",
        "expect": "判决说能引用",
    },
}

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


def _run_node(criterion: str, papers_js: Path | None) -> tuple:
    """跑一个 `.test.mjs`（TAP 报告 ⇒ 失败项是 `not ok N - <用例名>`）。"""
    node = find_node()
    if node is None:
        pytest.fail(
            "找不到 node ⇒ 前端判据**根本没跑** ⇒ 这一次红不算数。\n"
            "⚖ 定位规则只有一份：tests/nodeenv.py::find_node")
    env = dict(os.environ)
    if papers_js is not None:
        env["PAPERS_JS_PATH"] = str(papers_js)
    else:
        env.pop("PAPERS_JS_PATH", None)
    p = subprocess.run(
        [node, "--test", "--test-reporter=tap", str(_ROOT / criterion)],
        cwd=str(_ROOT), env=env, capture_output=True, text=True, timeout=180)
    return p.returncode, (p.stdout + p.stderr)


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


def _failed_names(tap: str) -> list:
    out = []
    for ln in tap.splitlines():
        s = ln.strip()
        if s.startswith("not ok "):
            out.append(s)
    return out


# ══════════════ 前端变异 ══════════════


@pytest.mark.parametrize("mutant", sorted(FRONTEND_MUTANTS), ids=sorted(FRONTEND_MUTANTS))
def test_前端变异_改坏产品_判据必须变红(mutant: str, tmp_path) -> None:
    """⚖⚠ 把产品改坏 ⇒ 判据必须红。

    ⚠ 顺序**不能颠倒**：先确认「不施加变异时是绿的」，
      再施加变异看它红 —— 否则「一直就红」会被误当成「变异打中了」。
    """
    spec = FRONTEND_MUTANTS[mutant]
    base_code, base_out = _run_node(spec["criterion"], None)
    assert base_code == 0, (
        "判据文件本身就不是全绿 ⇒ 下面那次红不算数：\n%s" % base_out[-2000:])

    src = _PAPERS_JS.read_text(encoding="utf-8")
    old, new = spec["old"], spec["new"]
    assert src.count(old) == 1, (
        "变异「%s」想改的那一段在源码里出现 %d 次（必须恰好 1 次）⇒ "
        "这次变异改的不是你以为的地方 ⇒ 这次红不算数"
        % (mutant, src.count(old)))
    mutated = tmp_path / "papers_mutated.js"
    mutated.write_text(src.replace(old, new), encoding="utf-8")

    code, out = _run_node(spec["criterion"], mutated)
    assert code != 0, (
        "把「%s」改坏后判据**照样全绿** ⇒ 这些断言没在守这个行为。\n"
        "要么判据缺一条覆盖，要么这条性质压根不需要判\n"
        "（那就把它从变异台里删掉并写明理由，别留一条永远绿的臂）。\n%s"
        % (mutant, out[-2000:]))
    failed = _failed_names(out)
    assert any(spec["expect"] in ln for ln in failed), (
        "变异「%s」确实让判据变红了，但**红的是别的用例** ⇒ 期望红的是「%s」，"
        "实际失败名单是：\n%s" % (mutant, spec["expect"], "\n".join(failed) or "(空)"))


# ══════════════ 后端变异 ══════════════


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

    for mutant, spec in FRONTEND_MUTANTS.items():
        src = (_ROOT / spec["criterion"]).read_text(encoding="utf-8")
        assert spec["expect"] in src, \
            "变异「%s」指向的用例「%s」在 %s 里不存在" % (
                mutant, spec["expect"], spec["criterion"])
    for mutant, spec in BACKEND_MUTANTS.items():
        src = (_ROOT / spec["criterion"]).read_text(encoding="utf-8")
        assert spec["expect"] in src, \
            "变异「%s」指向的判据「%s」在 %s 里不存在" % (
                mutant, spec["expect"], spec["criterion"])
