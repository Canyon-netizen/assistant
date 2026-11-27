# -*- coding: utf-8 -*-
"""壳：把 `app/frontend/tests/*.test.mjs`（**170 个**）接进 **pytest** 这条路。

## 为什么要有这个壳（2026-10-21 实测，第十八轮）

⚖⚠⚠⚠ **这 170 条判据从来没在 `make test` 里跑过**：

    pytest.ini:  python_files = test_*.py D-*.py   ⇒ pytest **不收 .mjs**
    Makefile:   test-frontend = for f in app/frontend/tests/*.test.mjs
    ci.yml:     make test 之后紧跟一步 `make test-frontend`（**只有 3.11 那一档**）

⇒ ⇒ 只有 CI 的那一步跑它们 ⇒ ⇒ **本机最常走的那条路（`make test`）看不见它们**
⇒ ⇒ 而 `make test` 才是每个开发会话（和每一轮「跑一遍全量回归」）真正跑的那条。

⚖⚠ **这已经害过真东西**（2026-10-21 实测出来的，见账本 §3.1 **D20**）：

    559e06a9  把「能不能引用」的判决搬进前端（`hitQuotable` / `hitQuotableNote`）
    dee51bec  第十五轮接拉取进度 ⇒ **把那两段弄丢了**
    ⇒ ⇒ 界面「不能直接引用」又回到**按分类说** ⇒ ⇒ 那 8/101 张卡片的假话**回来了**
    ⇒ ⇒ 能抓住它的那条判据（`papers_hit_quotable.test.mjs`）**一直在 CI 跑着**
    ⇒ ⇒ **是 CI 红、本机看不见** ⇒ ⇒ 本机这轮把 170 条接进 pytest 之后，它当场就露出来了。

## 这个壳的纪律

⚖ ① **一个 .mjs 一个用例** ⇒ 红了能**点名哪一个文件**（不是一大坨）。
⚖ ② **找不到 node ⇒ 红**（⛔ 不许静默 skip）：「没跑」和「跑过了」长得一样，
   在习惯之后就没区别了（账本反复治的那族病）。
   ⚖ 定位规则只有一份：`tests/nodeenv.py`（⛔ 不许各处再写一遍 `which("node")`）。
⚖ ③ **已知红的文件单列一张表** ⇒ 每条写清楚「为什么红」+「账本在哪一节」
   ⇒ ⇒ **欠账要看得见，而不是藏起来**。
   ⚖⚠ 其中一条是**硬要求**：表里那条**一旦变绿，本壳当场判红**
   ⇒ ⇒ 「债还了却没人更新表」这件事不可能悄悄发生。

## 跑法

    .venv/bin/python -m pytest tests/app/test_frontend_criteria.py -q
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from tests.nodeenv import find_node, node_version  # noqa: E402

#: 前端判据目录（`make test-frontend` 跑的就是这一批）
MJS_DIR = _ROOT / "app" / "frontend" / "tests"

#: ⚖⚠ **已知红**（2026-10-23 实测，**已清空**）—— 每条写清楚「为什么红」+「账本在哪」
#:
#: ⚖ 判据的两种「过期」与产品的两种「坏」**要分清**：
#:   · **判据过期** = 尺子跟不上产品（符号改名 / 签名变了 / 维数变了 / harness 不同步）
#:   · **产品有缺陷** = 尺子是对的，产品说假话或功能被弄丢
#: ⇒ ⇒ 下面这张表里**两种都有**，处置方式不同 ⇒ 别混着看。
#:
#: ⚖⚠ **这张表一路在缩小**（每一轮都还掉几条）：
#:   · 2026-10-21 第十九轮（并发会话）：`papers_hit_quotable.test.mjs` 删除（D20-① 已还 ⇒ 7/7 绿）
#:   · 2026-10-22 第十九轮（我）：**再删 3 条** ⇒ `papers_rank_honesty`（D20-② 已还 ⇒ **20/20**）·
#:     `papers_relevance_sort_truth`（⇒ **7/7**）· `papers_research_rank`（⇒ **16/16**）
#:   · 2026-10-22 第二十轮（我）：**再删 1 条** ⇒ `papers_ui.test.mjs`
#:     （D20-③ 全还 ⇒ **152/152 绿**）
#:   · 2026-10-23 第二十七轮（我）：**再删 1 条** ⇒ `library_search_sort.test.mjs`
#:     （D20-④ 已还 ⇒ **10/10 绿**）—— ⚖⚠ 原来登记的理由是「口径矛盾」，
#:     **那是误判**：两条判据其实**互补**，一度对不上是**共用 DOM 装置读不出
#:     嵌套 id 的 markup** 造成的（`app/frontend/tests/_load_papers_dom.mjs`）
#:     ⇒ `a2ce267d` 修好装置后两条同时绿 ⇒ ⇒ **债已还，行删**。
#:   ⇒ ⇒ **照本表的设计：债还了就要删这一行**，不许「债还了却留着登记」。
KNOWN_RED: dict[str, str] = {
    # ⚖⚠ 2026-10-23 第二十七轮：**已清空**。
    #   最后一条 `library_search_sort.test.mjs`（D20-④）已还 ⇒ 实测 **10/10 绿**。
    #   ⚖⚠ 原来登记的理由是「口径矛盾（⛔ 待人拍板）」—— **那是误判**：
    #     两条判据其实**互补**：
    #       · `papers_relevance_sort_truth` 要的是
    #         「无查询**且没手动选过** ⇒ 相关性那一档 disabled」
    #       · `library_search_sort` 要的是
    #         「用户**手动选过**相关性 ⇒ 就照他选的走」
    #   ⇒ 它们之所以一度对不上，是**共用 DOM 装置读不出嵌套 id 的 markup**
    #     （`app/frontend/tests/_load_papers_dom.mjs`）⇒ **装置缺陷被误读成口径矛盾**；
    #     `a2ce267d` 修好装置后**两条同时绿**（7/7 与 10/10）⇒ ⇒ **债已还，行删**。
    #
    # ⚖⚠ **表空 ≠ 这一层没人管** —— 下面那个壳仍然守着两件事：
    #   ① 任何一个 `.mjs` **变绿** ⇒ 当场判红（叫你把行补回/删掉）
    #   ② 任何一个 `.mjs` **变红** ⇒ 当场判红（不许放过）
}


def _mjs_files() -> list:
    return sorted(MJS_DIR.glob("*.test.mjs"))


def test_前端判据文件都在() -> None:
    """⚖ 装置自证：这一批**不是空跑**（文件被挪走 ⇒ 这里先红）。"""
    files = _mjs_files()
    assert len(files) >= 100, (
        "前端判据只剩 %d 个 ⇒ 目录被挪过或被清空 ⇒ 这一刻是**空跑**" % len(files))


@pytest.mark.parametrize("mjs", _mjs_files(), ids=lambda p: p.name)
def test_前端判据(mjs: Path) -> None:
    """跑一个 `.test.mjs`，把它的红绿**原样**变成 pytest 的红绿。"""
    node = find_node()
    if node is None:
        pytest.fail(
            "找不到 node ⇒ 这批前端判据**根本没跑** ⇒ 这一层**没有证据**。\n"
            "⚠ 本机 node 装在 ~/.local/node/bin/node（不在默认 PATH 上）；"
            "要么把它加进 PATH，要么装一个。\n"
            "⚖ 定位规则只有一份：tests/nodeenv.py::find_node")

    proc = subprocess.run([node, str(mjs)], capture_output=True, text=True,
                          timeout=120, cwd=str(_ROOT))
    name = mjs.name
    if proc.returncode == 0:
        if name in KNOWN_RED:
            pytest.fail(
                "⚠⚠ **「%s」变绿了** ⇒ 它在表里登记的是「已知红」⇒ "
                "**那条债已经还了** ⇒ ⇒ 请把 `%s` 从 `KNOWN_RED` 里删掉，"
                "并去账本里把那条账划掉。\n"
                "（理由登记：%s）" % (name, name, KNOWN_RED[name]))
        return

    if name not in KNOWN_RED:
        pytest.fail(
            "前端判据「%s」**红了**，而它**不在**已知红的表里 ⇒ "
            "要么是新坏的，要么是有人漏登记 ⇒ **不许放过**。\n"
            "node %s\n---- stdout ----\n%s\n---- stderr ----\n%s"
            % (name, node_version(node), proc.stdout[-4000:], proc.stderr[-2000:]))

    # ⚖ 已知红 ⇒ 这条用例**通过**，但理由写在报告里（欠账要看得见）
    print("\n⚠ 已知红（账本 D20）：%s —— %s" % (name, KNOWN_RED[name]))


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
