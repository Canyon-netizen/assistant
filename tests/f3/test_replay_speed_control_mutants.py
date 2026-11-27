#!/usr/bin/env python3
# tests/f3/test_replay_speed_control_mutants.py
#
# 变异自测：证明 `tests/f3/test_replay_speed_control.py` 的判据**有牙齿**。
#
# ## 为什么要有这一份
#
# ⚠⚠ **全绿说明不了任何问题**，除非能证明它还会红。
#   判据写错了（断言方向反了、阈值太松、可观测量选错）时，它照样绿 ——
#   而且**比没有判据更坏**（它让人以为这件事被守住了）。
# ⇒ 每条判据配一条变异：把产品改坏 ⇒ 那条判据必须**当场变红**。
#
# ⚖⚠ 本轮这一份尤其重要，因为被守的三条**全部是「整条路径从未跑通」级别**的错：
#   · 慢速重放一调就 NameError（`original_executor` 没绑定）；
#   · 节点崩了工作流仍报 COMPLETED（异常被当成了成功）；
#   · 调度器把 pydantic 模型塞进 set ⇒ 跑不了任何工作流；
#   · 合法 DAG 被判成「存在环」。
# ⇒ ⇒ 它们能长期藏着，靠的正是「没人跑」+「判据没覆盖」。
#
# ## 跑法
#     .venv/bin/python -m pytest tests/f3/test_replay_speed_control_mutants.py -q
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
_GUARDED = Path("tests/f3/test_replay_speed_control.py")

#: 插件文件（放在 `tests/f3/` 下 ⇒ `-p` 用**模块名**加载）
_PLUGIN_DIR = Path("tests/f3")
_PLUGIN_MOD = "replay_mutant_plugin"

#: 变异名 → 「这条变异应该让哪条判据变红」（人读台架输出时对照）
EXPECTED = {
    "M1_replay_名字对不上": "test_慢速重放走到真执行器时不崩",
    "M2_scheduler_异常不当失败": "test_节点崩了工作流不许报成功",
    "M3_scheduler_set节点不可哈希": "test_慢速重放走到真执行器时不崩",
    "M4_scheduler_只减最后一个后继": "test_菱形工作流不许被误判成环",
}


def _run(mutant: str = "") -> tuple:
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    env["PYTHONPATH"] = os.pathsep.join(
        [str(_ROOT / _PLUGIN_DIR), env.get("PYTHONPATH", "")]).strip(os.pathsep)
    if mutant:
        env["REPLAY_MUTANT"] = mutant
    else:
        env.pop("REPLAY_MUTANT", None)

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
    # ⚠ 顺带确认：红的是**判据断言**，不是插件自己崩了。
    #   插件崩掉的两种样子：`UsageError`（未知变异名）与
    #   `INTERNALERROR`（锚点没找到 ⇒ 在 pytest_configure 里抛了）——
    #   后者**也会让退出码非零** ⇒ 不挡住它就会把「插件坏了」当成「判据红了」。
    assert "UsageError" not in out, (
        "变异插件自己报错了 ⇒ 这次红不算数：\n%s" % out[-2000:])
    assert "INTERNALERROR" not in out, (
        "变异插件在 pytest_configure 里崩了（多半是锚点没找到）"
        "⇒ 这次红不算数：\n%s" % out[-2000:])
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
    from workflow_editor import replay as rp
    from workflow_editor import scheduler as sch

    # ⚖ 变异后的函数是 `exec` 出来的 ⇒ `__qualname__` 只有方法名（"replay"），
    #   而原版是 "ReplayEngine.replay" ⇒ 用它分辨父进程有没有被污染。
    assert rp.ReplayEngine.replay.__qualname__ == "ReplayEngine.replay", \
        "父进程里的 replay 被人换过了：%r" % (rp.ReplayEngine.replay,)
    assert sch.ParallelScheduler.run.__qualname__ == "ParallelScheduler.run", \
        "父进程里的 run 被人换过了：%r" % (sch.ParallelScheduler.run,)
    assert sch.ParallelScheduler._topological_sort.__qualname__ == \
        "ParallelScheduler._topological_sort", \
        "父进程里的 _topological_sort 被人换过了：%r" % (
            sch.ParallelScheduler._topological_sort,)


def test_每条变异都写清了它该打红哪条判据() -> None:
    """⚖ 台架只管「红没红」，「红的是不是**那条对的**判据」靠这张表 + 人的眼睛。

    ⚖⇒ 所以这张表**不许有空项、不许指向不存在的用例**
      ⇒ 否则台架会给人「全都验过了」的错觉。
    """
    sys.path.insert(0, str(_ROOT / _PLUGIN_DIR))
    import replay_mutant_plugin as plug  # noqa: E402

    assert sorted(plug.MUTANTS) == sorted(EXPECTED), \
        "插件里的变异与台架的表对不上：%s vs %s" % (
            sorted(plug.MUTANTS), sorted(EXPECTED))

    src = (_ROOT / _GUARDED).read_text(encoding="utf-8")
    for mutant, case in EXPECTED.items():
        assert case in src, \
            "变异「%s」指向的判据 `%s` 在 %s 里不存在" % (mutant, case, _GUARDED)
        assert case.startswith("test_"), case
