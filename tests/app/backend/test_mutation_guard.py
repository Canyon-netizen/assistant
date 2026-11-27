#!/usr/bin/env python3
# tests/app/backend/test_mutation_guard.py
#
# 变异自测：证明 test_search_endpoint_honesty.py 里的用例**真的会因为实现
# 被改回去而变红**。全绿说明不了任何问题，除非能证明它还会红。
#
# ⚠ 与 workflows/tests/test_mutation_guard.py 是两份，不是一份：
#   被守护的源码不同（那边 engine.py + agent_runner.py，这边 server.py），
#   而且它们各自**原地改自己那棵树的源码**。放在一起的话，一次运行要同时
#   动两个互不相干的文件，还原顺序一错就是半个仓库停在变异态。
#
# ⚠ 崩溃保护：本文件原地改仓库源码。task_stop 是 SIGKILL，finally 不执行，
#   被中断就永久停在变异态，而且症状极阴 —— 别的测试全红，看起来像代码坏了，
#   实际只是自测没还原。所以改动前先落 .bak，任何一次进入本文件都先自愈。
"""`/search` 端点行为的变异自测。"""

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_SERVER = ROOT / "app" / "backend" / "server.py"
_BACKUP = _SERVER.with_suffix(".py.mutationbak")
_TARGET_TEST = ROOT / "tests" / "app" / "backend" / "test_search_endpoint_honesty.py"


def _heal_if_left_mutated():
    if _BACKUP.exists():
        _SERVER.write_text(_BACKUP.read_text(encoding="utf-8"), encoding="utf-8")
        _BACKUP.unlink()


_heal_if_left_mutated()


# {变异名: (锚点片段, 替换成)}
MUTATIONS = {
    # 检索抛异常时不再记为 error → 又回到「print 掉就往下走」
    "异常不再上报": (
        '                papers_state = "error"',
        '                papers_state = "empty"',
    ),
    # 跳过索引探针 → 「索引不可用」和「真没命中」重新塌成一个空数组
    "不再探测索引可用性": (
        '                    papers_state = "empty" if probe.get("ok") else "no_index"',
        '                    papers_state = "empty"',
    ),
    # 索引不可用不再拉低 status → 只看 status 的调用方又读成「查了，没有」
    "索引不可用不降级status": (
        '        _papers_broken = papers_state in ("no_index", "error")',
        '        _papers_broken = papers_state == "error"',
    ),
    # papers_available 退回「retriever 对象存在就算可用」——本轮修的原 bug
    "papers_available退回按对象判断": (
        '            "papers_available": papers_state in ("ok", "empty"),',
        '            "papers_available": bool(papers) or retr is not None,',
    ),
}


def _run():
    import subprocess
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    p = subprocess.run(
        [sys.executable, "-B", "-m", "pytest", str(_TARGET_TEST), "-q",
         "-p", "no:cacheprovider", "--no-header"],
        cwd=str(ROOT), env=env, capture_output=True, text=True,
    )
    return p.returncode, (p.stdout + p.stderr)


@pytest.mark.parametrize("name", sorted(MUTATIONS))
def test_变异自测_改回旧实现_必须有用例变红(name):
    new, old = MUTATIONS[name]
    original = _SERVER.read_text(encoding="utf-8")
    mutated = original.replace(new, old, 1)
    assert mutated != original, "变异锚点已失效，server.py 结构变了：%s" % name
    try:
        _BACKUP.write_text(original, encoding="utf-8")
        _SERVER.write_text(mutated, encoding="utf-8")
        code, out = _run()
    finally:
        _SERVER.write_text(original, encoding="utf-8")
        if _BACKUP.exists():
            _BACKUP.unlink()
    # 还原后必须重新变绿，否则「刚才红过」可能只是文件被写坏了
    back, back_out = _run()
    assert back == 0, ("还原源码后仍然不是全绿，测试本身有问题：\n%s"
                       % back_out[-2000:])
    assert code != 0, ("把「%s」改回旧实现后依然全绿 —— "
                       "说明这些断言没在守这个行为" % name)


def test_自测本身不留残骸():
    """上面那个还原动作一旦被后人挪动或删掉，这里会立刻红。

    而不是等到某天测试莫名全崩、还查不出原因。
    """
    assert not _BACKUP.exists(), "遗留了 .mutationbak，说明上次自测没跑完"
    src = _SERVER.read_text(encoding="utf-8")
    assert 'papers_state = "error"' in src, "server.py 少了检索异常上报"
    assert 'if probe.get("ok") else "no_index"' in src, "server.py 少了索引探针"
    assert '_papers_broken = papers_state in ("no_index", "error")' in src, \
        "server.py 的 status 降级判据变了"
    assert '"papers_available": papers_state in ("ok", "empty"),' in src, \
        "server.py 的 papers_available 又退回按对象判断了"
