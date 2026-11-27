# -*- coding: utf-8 -*-
"""`docs/dev/index.md` 的每一条相对链接都必须真的能打开。

## 为什么要这条（2026-10-15 实测发现）

`docs/dev/index.md` 是**开发者入口**（`README.md:246` 就指着它），
而它自己的 13 条链接里 **7 条是断链**：

    ./api/index.md          ./architecture/overview.md
    ./skill-dev/index.md    ./workflow-dev/index.md
    ./agent-dev/index.md    ./release-sop.md
    ./security/index.md

⚠⚠ **七条全是因为相对路径漏了一层 `../`** ——
目标文件**其实都在** `docs/` 上层（`docs/api/index.md` 等），
而链接是从 `docs/dev/` 算的。

⚗ 这类断链的特点是**不会让任何东西报错**：Markdown 渲染器只是把
链接画出来，点进去 404。⚠ 没有守卫的话它能烂几个月没人发现。

## 本判据的边界（⚠ 故意只管链接，不管内容）

⚠⚠ `docs/` 下**有两套并存的同题材文档**：

    docs/dev/api-docs.md(109行, 09-21)      vs  docs/api/index.md(67行, 09-25)
    docs/dev/architecture-diagram.md(83)     vs  docs/architecture/overview.md(50)
    docs/dev/skill-dev-guide.md(93)          vs  docs/skill-dev/index.md(189)
    docs/dev/workflow-dev-guide.md(106)      vs  docs/workflow-dev/index.md(190)
    docs/dev/agent-dev-guide.md(86)          vs  docs/agent-dev/index.md(224)
    docs/dev/security-whitepaper.md(109)     vs  docs/security/whitepaper.md(85)

⚗ 合并/删哪一套是**内容决策**，⛔ 本判据**不碰**。
⚠ 这里只回答一个机械问题：**你写的链接指向的东西存在吗。**
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
INDEX = ROOT / "docs" / "dev" / "index.md"

#: 跳过外链与页内锚点
_SKIP = ("http://", "https://", "mailto:", "#")
_LINK = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")


def _links():
    """⚠ 从**真文件**里读，不在测试里复刻一份链接表。"""
    text = INDEX.read_text(encoding="utf-8")
    return [(m.group(1), m.group(2))
            for m in _LINK.finditer(text)
            if not m.group(2).startswith(_SKIP)]


def test_D1_索引文件本身在():
    assert INDEX.exists(), "开发者入口不见了：%s" % INDEX


def test_D2_每条相对链接都能打开():
    """⚠ 断链不报错、只是点进去 404 ⇒ 必须有守卫。

    2026-10-15 实测：7/13 条断链，全部是漏了 `../`。
    """
    bad = []
    for label, href in _links():
        target = (INDEX.parent / href).resolve()
        if not target.exists():
            bad.append("%s → %s" % (label, href))
    assert not bad, (
        "docs/dev/index.md 有 %d 条断链（目标不存在）：\n  %s\n"
        "⚠ 相对路径要从 docs/dev/ 起算；指向上层要写 ../"
        % (len(bad), "\n  ".join(bad)))


def test_D3_链接数不能悄悄变少():
    """⚠ 防「删掉链接让判据变绿」——那是把问题藏起来，不是修好。"""
    assert len(_links()) >= 13, (
        "docs/dev/index.md 的链接只剩 %d 条（原先 13 条）"
        "⇒ 有人删链接而不是修链接" % len(_links()))


def test_D4_交接文档必须在索引里():
    """⚠ `handoff-colleague-2026-10-14.md` 此前**根本没进索引** ——
    同事拿到仓库看不到它，而它是目前唯一一份「给你未提交改动的发现」。"""
    hrefs = [h for _l, h in _links()]
    assert any("handoff-colleague" in h for h in hrefs), \
        "交接文档没被索引 ⇒ 拿到仓库的人看不到它"
