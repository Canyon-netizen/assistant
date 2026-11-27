#!/usr/bin/env python3
# workflows/tests/test_mutation_guard.py
#
# 变异自测：证明别的测试文件里的用例**真的会因为实现被改回去而变红**。
# 全绿说明不了任何问题，除非能证明它还会红。
#
# ⚠ 为什么「被测用例」和「变异自测」必须分两个文件：
#   子进程跑 pytest 时如果把本文件也包含进去，本文件又会起子进程 → 无限递归。
#   曾经这么写过一次，测试直接挂成永不结束。
#
# ⚠ 为什么必须在子进程里改源码：被测文件顶层
#   `from workflows.engine import _resolve`，importlib.reload 换了模块对象
#   也不会重绑这个名字，测的还是旧函数 —— 那样自测会**恒绿**，比没有更糟。
#
# ⚠ 崩溃保护：这个自测**原地改仓库源码**。进程被 kill / 断电时 finally
#   不会执行，仓库就永久停在变异态，而且症状极阴：别的测试全红，
#   看起来像「代码坏了」，实际只是自测没还原。亲历一次。
#   所以改动前先落 .bak，任何一次进入本文件都先自愈。
"""工作流引擎行为的变异自测。"""

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_ENGINE = ROOT / "workflows" / "engine.py"
_BACKUP = _ENGINE.with_suffix(".py.mutationbak")

# gate 的实现在 agent_runner.py，不在 engine.py。自测必须能改**这个**文件，
# 否则 gate 那一族用例就没人证明它们会因为实现被改回去而变红。
_RUNNER = ROOT / "workflows" / "agent_runner.py"
_RUNNER_BACKUP = _RUNNER.with_suffix(".py.mutationbak")


def _heal_if_left_mutated():
    for target, bak in ((_ENGINE, _BACKUP), (_RUNNER, _RUNNER_BACKUP)):
        if bak.exists():
            target.write_text(bak.read_text(encoding="utf-8"), encoding="utf-8")
            bak.unlink()


_heal_if_left_mutated()


# 被测文件 → {变异名: (要删掉的片段, 替换成的片段)}
CASES = {
    "test_unresolved_variables.py": {
        # 内嵌分支退回 json.dumps(None)
        "内嵌分支退回 json.dumps": (
            "            if cur is None:\n"
            "                return _none_as_unresolved(path, unresolved)\n"
            "            return cur if isinstance(cur, str) else "
            "json.dumps(cur, ensure_ascii=False, default=str)\n",
            "            return cur if isinstance(cur, str) else "
            "json.dumps(cur, ensure_ascii=False, default=str)\n",
        ),
        # 整串分支不再判 None
        "整串分支不再判None": (
            "            if cur is None:\n"
            "                return _none_as_unresolved(path, unresolved)\n"
            "            return cur\n",
            "            return cur\n",
        ),
    },
    "test_meta_keys_classification.py": {
        # 把 verdict / checks_run 从白名单里拿掉 → not_checked 又变回 partial
        "白名单漏掉verdict": ('    "verdict", "checks_run",\n',
                              "    \"checks_run\",\n"),
        "白名单漏掉checks_run": ('    "verdict", "checks_run",\n',
                                 "    \"verdict\",\n"),
        # 回显键漏掉一个 → 硬失败又被撑成 partial
        "白名单漏掉回显键dataset": ('    "dataset", "split", "query", "name", "date",\n',
                                   "    \"split\", \"query\", \"name\", \"date\",\n"),
    },
}

# 不在 workflows/tests 下、但同样守护 engine.py 行为的用例。
# 相对路径 + ".." 从 workflows/tests 出发。
CASES_OUTSIDE = {
    "test_debug_field_not_output.py": {
        # raw 从白名单里拿掉 → 一条调试串又把「彻底失败」撑成 partial
        # 把 _META_KEYS 里的 "raw" 删掉 —— 一条调试串会把「彻底失败」
        # 重新撑成 partial。锚点取条目本身而不是它上面的注释。
        "raw又不在白名单里": (
            '    "raw",\n',
            '',
        ),
    },
    "test_step_type_declared_vs_implemented.py": {
        # 加载期校验被摘掉 → 又回到「跑到一半才炸、且措辞说用户打错了」
        "加载期不再校验step类型": (
            '        if t not in _IMPLEMENTED_STEP_TYPES:',
            '        if False:',
        ),
    },
    "test_warning_not_overwritten.py": {
        # 退回 `sr.warning = message` → 覆盖掉「模板变量未解析」
        "partial覆盖未解析警告": (
            "                    # 重新变回假绿灯）。\n"
            "                    _append_warning(sr, message)",
            "                    # 重新变回假绿灯）。\n"
            "                    sr.warning = message",
        ),
        # 空产出不再判失败
        "空产出不再判失败": (
            "                if (not (isinstance(sr.result, str) and sr.result.strip())\n"
            "                        and not trunc.get(\"truncated\")):",
            "                if False:",
        ),
    },
    "test_degraded_llm_not_fake_output.py": {
        # 引擎不再认 degraded 标记 → 又变成「没 LLM 但步骤报 ok」
        "引擎不认degraded标记": (
            '                if getattr(llm, "degraded", False):',
            '                if False:',
        ),
    },
    "test_on_error_unimplemented.py": {
        # 退回「失败步标 ok + 塞假 result」—— P1 那个假成功原样复活
        "退回失败步报ok": (
            '            elif policy.startswith("fallback:") or policy.startswith("retry"):',
            '            elif policy.startswith("fallback:") and False:',
        ),
    },
    "test_run_halt_visible.py": {
        # 退回 break：剩余步骤又全停在 pending
        "退回break剩余步骤停在pending": (
            "            if halted_by is None:\n"
            "                halted_by = sr.id\n"
            "            continue\n",
            "            break\n",
        ),
    },
    "test_save_failure_visible.py": {
        # 调用方不再记 warning → 落盘失败又变回「run 报 ok、界面全绿」
        "调用方不再记warning": (
            "                        _append_warning(sr, "
            "_save_failure_warning(save_err))\n",
            "                        pass\n",
        ),
        # 异常分支退回静默空串 → 失败原因被整个丢掉
        "异常分支退回静默空串": (
            '        return "", "本该写到 %s —— %s: %s" % (want, '
            'type(e).__name__, e)\n',
            '        return "", ""\n',
        ),
    },
    "../../tests/skills/test_paper_deep_read_chain.py": {
        # 内嵌分支退回 json.dumps → 摘要槽位又变回字面量 null
        "内嵌分支退回 json.dumps": (
            "            if cur is None:\n"
            "                return _none_as_unresolved(path, unresolved)\n"
            "            return cur if isinstance(cur, str) else "
            "json.dumps(cur, ensure_ascii=False, default=str)\n",
            "            return cur if isinstance(cur, str) else "
            "json.dumps(cur, ensure_ascii=False, default=str)\n",
        ),
    },
}

# 被测文件 → {变异名: (锚点片段, 替换成)}，目标是 workflows/agent_runner.py
CASES_RUNNER = {
    "test_gate_honesty.py": {
        # 不再拒绝空 candidates → 又回到「对着空气判、然后报 ok」
        "gate不再拒绝空candidates": (
            "        if not candidates:\n            raise ValueError(",
            "        if False:\n            raise ValueError(",
        ),
        # 退回只列三个桶 —— skip 桶的候选再次凭空消失（本轮真实踩过）
        "gate退回只列三个桶": (
            "        verdict: Dict[str, List[Any]] = {\n"
            '            "promote": [], "candidate": [], "skip": [], "reject": [],\n'
            "        }\n"
            "        for d in result.decisions:\n"
            "            verdict.setdefault(d.bucket, []).append(d.candidate_id)\n",
            "        _b = result.buckets\n"
            "        verdict: Dict[str, List[Any]] = {\n"
            '            "promote": [c.get("id") for c in _b.get("promote", [])],\n'
            '            "candidate": [c.get("id") for c in _b.get("candidate", [])],\n'
            '            "reject": [c.get("id") for c in _b.get("reject", [])],\n'
            "        }\n",
        ),
        # 缺 score 不再拦 → 又把「没评分」说成「评了 0 分 → reject」
        "缺score不再拦": (
            "        if unscored:",
            "        if False:",
        ),
        # 对账守卫失效 → 「说评了 N 个、只列得出 M 个」又没人拦
        "对账守卫失效": (
            "        if accounted != len(candidates):",
            "        if False and accounted != len(candidates):",
        ),
        # 谎报已生效
        "enforced谎报为True": (
            '            "enforced": False,',
            '            "enforced": True,',
        ),
    },
}


def _run(target_test, *extra):
    import subprocess
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    p = subprocess.run(
        [sys.executable, "-B", "-m", "pytest", str(target_test), "-q",
         "-p", "no:cacheprovider", "--no-header"] + list(extra),
        cwd=str(ROOT), env=env, capture_output=True, text=True,
    )
    return p.returncode, (p.stdout + p.stderr)


@pytest.mark.parametrize("target_test", sorted(CASES))
def test_变异自测_改回旧实现_必须有用例变红(target_test):
    _assert_mutation_red(ROOT / "workflows" / "tests" / target_test,
                         CASES[target_test])


@pytest.mark.parametrize("target_test", sorted(CASES_OUTSIDE))
def test_变异自测_跨目录的守护用例同样要红(target_test):
    _assert_mutation_red((ROOT / "workflows" / "tests" / target_test).resolve(),
                         CASES_OUTSIDE[target_test])


@pytest.mark.parametrize("target_test", sorted(CASES_RUNNER))
def test_变异自测_gate族改回旧实现必须变红(target_test):
    _assert_mutation_red(ROOT / "workflows" / "tests" / target_test,
                         CASES_RUNNER[target_test], target=_RUNNER)


def _assert_mutation_red(path, mutations, target=None):
    target = target or _ENGINE
    bak = target.with_suffix(".py.mutationbak")
    for name, (new, old) in sorted(mutations.items()):
        original = target.read_text(encoding="utf-8")
        mutated = original.replace(new, old, 1)
        assert mutated != original, "变异锚点已失效，源码结构变了：%s" % name
        try:
            bak.write_text(original, encoding="utf-8")
            target.write_text(mutated, encoding="utf-8")
            code, out = _run(path)
        finally:
            target.write_text(original, encoding="utf-8")
            if bak.exists():
                bak.unlink()
        # 还原后必须重新变绿，否则「刚才红过」可能只是文件被写坏了
        back, back_out = _run(path)
        assert back == 0, ("还原源码后仍然不是全绿，测试本身有问题：\n%s"
                           % back_out[-2000:])
        assert code != 0, ("把「%s」改回旧实现后，%s 依然全绿 —— "
                           "说明这些断言没在守这个行为" % (name, path.name))


def test_自测本身不留残骸():
    """变异自测跑完之后，仓库必须回到原样。

    单独钉一条：上面那个还原动作一旦被后人挪动或删掉，
    这里会立刻红，而不是等到某天测试莫名全崩。
    """
    assert not _BACKUP.exists(), "遗留了 .mutationbak，说明上次自测没跑完"
    assert not _RUNNER_BACKUP.exists(), "agent_runner 遗留了 .mutationbak"
    runner = _RUNNER.read_text(encoding="utf-8")
    assert "if not candidates:" in runner, "agent_runner 少了 gate 的空候选检查"
    assert "for d in result.decisions:" in runner, "agent_runner 少了 decisions 分桶"
    assert "if unscored:" in runner, "agent_runner 少了 score 校验"
    assert '"enforced": False,' in runner, "agent_runner 的 enforced 谎报了"
    src = _ENGINE.read_text(encoding="utf-8")
    assert src.count("return _none_as_unresolved(path, unresolved)") == 2, \
        "engine.py 的两条 None 判定少了一条"
    assert '"verdict", "checks_run",' in src, "_META_KEYS 少了 verdict/checks_run"
    assert '    "raw",' in src, "_META_KEYS 少了 raw —— 调试串又会被当产出了"
    assert "_save_failure_warning" in src, "engine.py 少了落盘失败的 warning"
    assert "halted_by" in src, "engine.py 少了 halt 标记"
    assert "尚未实现" in src, "engine.py 少了 on_error 未实现的说明"
    assert 'getattr(llm, "degraded", False)' in src, "engine.py 少了 degraded 协议"
    assert "_IMPLEMENTED_STEP_TYPES" in src, "engine.py 少了 step 类型清单"
