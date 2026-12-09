#!/usr/bin/env python3
# skills/tests/test_mutation_guard.py
#
# 变异自测：证明守护用例**真的会因为实现被改回去而变红**。
# 全绿说明不了任何问题，除非能证明它还会红。
#
# 这是**第四份**独立的变异自测（另外三份在 workflows/tests、
# tests/app/backend、tests/indexer）。必须分开：每份原地改自己那几棵树的源码，
# 合成一份的话一次运行要同时动四个互不相干的文件，还原顺序一错就是
# 半个仓库停在变异态 —— 症状极阴（别的测试全红，看起来像代码坏了，
# 实际只是自测没还原）。
#
# ⚠ 崩溃保护：改动前先落 .bak，任何一次进入本文件都先自愈。
"""论文阅读类 skill 的变异自测。"""

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_SRC = {
    "pdf_parser": ROOT / "skills" / "research" / "pdf_parser.py",
    "paper_review": ROOT / "skills" / "research" / "paper_review.py",
    "semantic_scholar": ROOT / "skills" / "research" / "semantic_scholar.py",
}
_BAK = {k: v.with_suffix(".py.mutationbak") for k, v in _SRC.items()}


def _heal_if_left_mutated():
    for k, bak in _BAK.items():
        if bak.exists():
            _SRC[k].write_text(bak.read_text(encoding="utf-8"), encoding="utf-8")
            bak.unlink()


_heal_if_left_mutated()


# (被测文件, 变异名, 目标源文件键, 锚点, 替换成)
MUTATIONS = [
    # ── pdf_parser：越界页静默丢弃 ──
    ("test_pdf_parser.py", "越界页又被静默丢弃",
     "pdf_parser",
     "        if not page_indices:\n",
     "        if False:\n"),
    ("test_pdf_parser.py", "部分越界不再警告",
     "pdf_parser",
     '    if dropped:\n        out["pages_dropped"] = dropped\n',
     "    if False:\n        out[\"pages_dropped\"] = dropped\n"),

    # ── paper_review：看不见的双重截断 ──
    ("test_review_generate.py", "退回只读前三页",
     "paper_review",
     '                result = pdf_run(source="file_path", source_value=str(p),\n'
     '                                  pages="all", extract=["text"])',
     '                result = pdf_run(source="file_path", source_value=str(p),\n'
     '                                  pages="1-3", extract=["text"])\n'
     '                body = (body or "")[:5000]'),
    # 这一条踩过一个坑：初版我写成 `bool(body) and len(body) >= max_chars`，
    # 实测**改回去测试依然全绿** —— 因为 body 恰好等于 max_chars，
    # `>=` 还是 True，等于没改。
    # 原缺陷的真正形状是「拿**截断后**的长度去比截断阈值」：
    # body 长度永远不会超过 max_chars，所以 `>` 恒为 False。
    ("test_review_generate.py", "truncated拿截断后的长度比阈值",
     "paper_review",
     "    truncated = bool(text) and len(text) > max_chars",
     "    truncated = bool(body) and len(body) > max_chars"),
    ("test_review_generate.py", "truncated_ratio变成写死的常量",
     "paper_review",
     "    truncated_ratio = (round(len(body) / len(text), 6) if text else 1.0)",
     "    truncated_ratio = 1.0"),
    # ── semantic_scholar：分页游标被丢掉 ──
    ("test_semantic_scholar.py", "next游标又被丢掉",
     "semantic_scholar",
     '        "truncated": bool(nxt),',
     '        "truncated": False,'),
]


def _run(target):
    import subprocess
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    p = subprocess.run(
        [sys.executable, "-B", "-m", "pytest",
         str(ROOT / "skills" / "tests" / target), "-q",
         "-p", "no:cacheprovider", "--no-header"],
        cwd=str(ROOT), env=env, capture_output=True, text=True,
    )
    return p.returncode, (p.stdout + p.stderr)


@pytest.mark.parametrize("target,name,key,new,old",
                         MUTATIONS, ids=[m[1] for m in MUTATIONS])
def test_变异自测_改回旧实现_必须有用例变红(target, name, key, new, old):
    src, bak = _SRC[key], _BAK[key]
    original = src.read_text(encoding="utf-8")
    mutated = original.replace(new, old, 1)
    assert mutated != original, "变异锚点已失效，源码结构变了：%s" % name
    try:
        bak.write_text(original, encoding="utf-8")
        src.write_text(mutated, encoding="utf-8")
        code, out = _run(target)
    finally:
        src.write_text(original, encoding="utf-8")
        if bak.exists():
            bak.unlink()
    back, back_out = _run(target)
    assert back == 0, ("还原源码后仍然不是全绿，测试本身有问题：\n%s"
                       % back_out[-2000:])
    assert code != 0, ("把「%s」改回旧实现后依然全绿 —— "
                       "说明这些断言没在守这个行为" % name)


def test_自测本身不留残骸():
    for k, bak in _BAK.items():
        assert not bak.exists(), "遗留了 %s，说明上次自测没跑完" % bak
    pp = _SRC["pdf_parser"].read_text(encoding="utf-8")
    assert '"pages_dropped": dropped' in pp, "pdf_parser 又不报丢弃的页了"
    assert "if not page_indices:" in pp, "pdf_parser 全越界时不再失败"
    pr = _SRC["paper_review"].read_text(encoding="utf-8")
    assert 'pages="all"' in pr, "paper_review 又只读前三页了"
    assert "truncated_ratio" in pr, "paper_review 不再报截断比例"
    assert "len(text) > max_chars" in pr, \
        "truncated 又改成看截断后的长度 —— 那会恒为 False"
    s2 = _SRC["semantic_scholar"].read_text(encoding="utf-8")
    assert '"truncated": bool(nxt)' in s2, "semantic_scholar 又不报分页截断了"
    assert '"next_offset": nxt' in s2, "semantic_scholar 又不给出翻页游标了"
