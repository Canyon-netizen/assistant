#!/usr/bin/env python3
# tests/core/test_pull_state_binding_mutants.py
#
# 变异自测：证明 `tests/core/test_pull_state_binding.py` 的判据**有牙齿**。
#
# ## 为什么要有这一份
#
# ⚠⚠ **全绿说明不了任何问题**，除非能证明它还会红。
#   判据写错了（断言的方向反了、阈值太松、模块名写错）时，
#   它照样绿 —— 而且**比没有判据更坏**（它让人以为这件事被守住了）。
#   ⇒ 每条判据配一条变异：把产品改坏 ⇒ 那条判据必须**当场变红**。
#
# ## ⚖⚠ 这里的变异方式：**子进程里打补丁**，不原地改源码
#
# 仓里既有的变异台（`tests/scripts/test_install_arxiv_pull_mutation_guard.py`）
# 是**原地改生产源码 + .bak 还原**的。
# ⚠⚠ 但这个工作区**有同事在并行改动** ⇒ 原地改源码有两个真实风险：
#   ① 同事在变异窗口内读了源码 ⇒ 看到一份不存在的「产品行为」
#   ② 同事在变异窗口内改了同一个文件 ⇒ 还原时**覆盖掉他的改动**（⚠ 最坏）
# ⇒ ⇒ 这里改成：在**子进程**里替换 `core/pull_state` 的模块属性
#   （`tests/core/pull_state_mutant_plugin.py`）⇒
#   · **一个文件都不碰** ⇒ 风险 ①② 都不存在
#   · 变异态只活在子进程 ⇒ 父进程（同事的会话）完全不受影响
#   · 仍然证明同一件事：**这个变异会让判据变红**
#
# ⚠ 判别式：变异台要证明的是「判据会红」，**不是**「源码被改过」
#   ⇒ 达成同一目的、且不伤人的办法，就用这一种。
#
# ## 跑法
#     .venv/bin/python -m pytest tests/core/test_pull_state_binding_mutants.py -q
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

#: 被守的判据文件
_GUARDED = Path("tests/core/test_pull_state_binding.py")

#: 插件文件（放在 `tests/core/` 下 ⇒ `-p` 用**模块名**加载）
_PLUGIN_DIR = Path("tests/core")
_PLUGIN_MOD = "pull_state_mutant_plugin"

#: 变异名 → 「这条变异应该让哪条判据变红」（人读台架输出时对照）
EXPECTED = {
    "M1_missing_db_当ok": "test_同一个库但那个库已经不在_判missing_db",
    "M2_unknown_当other": "test_没记是哪个库_判unknown_db_不许说成另一个库",
    "M3_fulltext_leg_空dict折成零": "test_全文腿没跑不许折成零",
    "M4_body_split_缺分母也给": "test_缺分母不给拆分",
    "M5_same_db_恒真": "test_调度_另一个库时该跑",
    "M6_other_db_当ok": "test_体检_另一个库时明说且照常判漏跑",
    "M7_content_check_恒None": "test_内容核对_说入库59篇而库里0篇_判矛盾",
}


def _run(mutant: str = "") -> tuple:
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    env["PYTHONPATH"] = os.pathsep.join(
        [str(_ROOT / _PLUGIN_DIR), env.get("PYTHONPATH", "")]).strip(os.pathsep)
    if mutant:
        env["PULL_STATE_MUTANT"] = mutant
    else:
        env.pop("PULL_STATE_MUTANT", None)
    p = subprocess.run(
        [sys.executable, "-B", "-m", "pytest", str(_GUARDED), "-q",
         "-p", _PLUGIN_MOD, "-p", "no:cacheprovider", "--no-header"],
        cwd=str(_ROOT), env=env, capture_output=True, text=True,
    )
    return p.returncode, (p.stdout + p.stderr)


@pytest.mark.parametrize("mutant", sorted(EXPECTED), ids=sorted(EXPECTED))
def test_变异自测_改坏判决_判据必须变红(mutant: str) -> None:
    """⚖⚠ 把产品改坏 ⇒ 判据必须红。

    ⚠ 顺序**不能颠倒**：先确认「不施加变异时是绿的」，
      再施加变异看它红 —— 否则「一直就红」会被误当成「变异打中了」。
    """
    base_code, base_out = _run()
    assert base_code == 0, (
        "判据文件本身就不是全绿 ⇒ 下面那次红不算数：\n%s" % base_out[-2000:])

    code, out = _run(mutant)
    assert code != 0, (
        "把「%s」改坏后判据**照样全绿** ⇒ 这些断言没在守这个行为。\n"
        "要么判据缺一条覆盖，要么这条性质压根不需要判\n"
        "（那就把它从变异台里删掉并写明理由，别留一条永远绿的臂）。"
        "\n%s" % (mutant, out[-2000:]))
    # ⚠ 顺带确认：红的是**判据断言**，不是插件自己崩了
    assert "UsageError" not in out, (
        "变异插件自己报错了 ⇒ 这次红不算数：\n%s" % out[-2000:])
    # ⚠⚠⚠ **「红了」还不够**：红得是**那条对的**判据。
    #   只断言 `code != 0` 时，「因为别的原因红了」也会被算作通过
    #   ⇒ ⇒ 这里点名要求：期望红的那条用例必须出现在 FAILED 名单里。
    want = EXPECTED[mutant]
    failed = [ln for ln in out.splitlines() if ln.startswith("FAILED")]
    assert any(want in ln for ln in failed), (
        "变异「%s」确实让判据变红了，但**红的是别的判据** ⇒ "
        "期望红的是 `%s`，实际 FAILED 名单是：\n%s"
        % (mutant, want, "\n".join(failed) or "(空)"))


def test_变异台不会把父进程的模块改坏() -> None:
    """⚖⚠ 变异只许活在**子进程**里。

    ⚠ 这条是本台架**自己的**安全性质：它既然代替「原地改源码」，
      就必须证明自己**没有**在父进程留下变异态
      （否则同事在同一个工作区里跑测试时，会看到一份不存在的产品行为）。
    """
    from core import pull_state as ps

    assert ps.binding.__module__ == "core.pull_state", \
        "父进程里的 binding 被人换过了：%r" % (ps.binding,)
    assert ps.binding.__name__ == "binding", ps.binding
    assert ps.fulltext_leg.__name__ == "fulltext_leg", ps.fulltext_leg
    assert ps.body_split.__name__ == "body_split", ps.body_split
    assert ps.db_exists.__name__ == "db_exists", ps.db_exists


def test_每条变异都写清了它该打红哪条判据() -> None:
    """⚖ 台架只管「红没红」，「红的是不是**那条对的**判据」靠这张表 + 人的眼睛。

    ⚖⇒ 所以这张表**不许有空项、不许指向不存在的用例**
      ⇒ 否则台架会给人「全都验过了」的错觉。
    """
    sys.path.insert(0, str(_ROOT / _PLUGIN_DIR))
    import pull_state_mutant_plugin as plug  # noqa: E402

    assert sorted(plug.MUTANTS) == sorted(EXPECTED), \
        "插件里的变异与台架的表对不上：%s vs %s" % (
            sorted(plug.MUTANTS), sorted(EXPECTED))

    src = (_ROOT / _GUARDED).read_text(encoding="utf-8")
    for mutant, case in EXPECTED.items():
        assert case in src, \
            "变异「%s」指向的判据 `%s` 在 %s 里不存在" % (mutant, case, _GUARDED)
        assert case.startswith("test_"), case
