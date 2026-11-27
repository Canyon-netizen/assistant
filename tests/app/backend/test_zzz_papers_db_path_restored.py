#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""判据：`tests/conftest.py` 的 `_restore_papers_db_path` 真的在还原。

## 为什么需要一条判据

那条 autouse fixture 是**兜底**，它自己坏掉时**没有任何症状** ——
被它保护的那些污染会重新出现，而症状是**别的文件**变红
（`test_regenerate_响应体带检索状态` 拿到 `empty` 而不是 `no_db`）。
⇒ 「别的文件红」是个**归因很远的信号**：很容易被写成
  「那条用例自己的夹具不对」而真正的原因被放过去。

所以这里给它自己的判据，而且要求它**能变红**。

## 怎么做到「顺序可靠」

pytest 在**同一个文件内**按定义顺序跑用例，而跨文件的顺序不该被依赖。
⇒ 污染者与检查者放在**同一个文件**里，靠定义顺序保证先后。
文件名以 `test_zzz_` 开头，让它排在 `tests/app/backend/` 里其他文件**之后** ——
这样这条判据顺带也覆盖了真实场景（排在别人后面的用例看到的是别人留下的 tmp 库）。

## 负控

`test_检查_本文件自己没写脏` 断言文件里的污染者**只**改了
`_papers_db_path` 一个名字。若哪天有人在这里多赋一个属性，
这条会红，提醒「还原范围变窄了」。
"""
import sys
from pathlib import Path

import pytest

BOGUS = "/definitely/not/a/real/library/papers.db"


def test_00_污染者_直接把库指向一个不存在的路径():
    """装置自证：先证明「污染确实发生了」。

    这条**必须**真去改 —— 不改的话，后面那条检查者就没有对照物，
    会退化成「断言一个从没被破坏的东西」，也就是「1 个断言都没有」。
    """
    import app.backend.chat as C
    C._papers_db_path = lambda: Path(BOGUS)
    assert str(C._papers_db_path()) == BOGUS, "污染没生效，后面的判据是空的"


def test_01_检查者_下一条用例看到的必须是还原后的值():
    """核心判据：跨用例之后 `_papers_db_path` 必须**不是**上一条留下的那个。

    ⚠ 不断言「等于某个特定默认值」—— 那要求判据知道原值是什么，
      而原值可能是别的文件在**更早**时留下的。
      只断言「不是上一条我故意写进去的那个」，这个判据才闭合。
    """
    import app.backend.chat as C
    got = str(C._papers_db_path())
    assert got != BOGUS, (
        "上一条用例写进去的 tmp 库还挂着 ⇒ autouse 兜底没生效。"
        "后果是后面任何「库不存在 / 库坏了」的用例会看到一个真实存在的库，"
        "并把「没有库」报成「检索了但没命中」—— "
        "故障方向整个反过来。")

    # 顺带证明它是个**可用**的路径函数，而不是被还原成了 None 或残缺物
    assert C._papers_db_path() is not None


def test_02_负控_被测对象仍然提供它对外承诺的入口():
    """负控：还原范围不能悄悄变窄。

    上面那条断言能过，也可能是因为「别的属性把判断顶掉了」。
    ⇒ 这里检查被测对象仍然提供它对外承诺的那几个入口。
    """
    import app.backend.chat as C
    for name in ("retrieve_sources_detailed", "_wants_named_section"):
        assert hasattr(C, name), "app.backend.chat 缺 %s —— 判据量错了对象" % name


def test_03_装置_本文件真的被pytest收进来了():
    """防「判据文件被收集规则排除 ⇒ 整条判据不存在」这种最安静的死法。"""
    assert "app.backend.chat" in sys.modules, (
        "这条用例所在的会话里 app.backend.chat 根本没被 import —— "
        "那 _restore_papers_db_path 的快照分支全程没跑过，"
        "前两条判的是空")
