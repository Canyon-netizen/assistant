"""聊天这条路的中→英桥接必须**说给用户听**（2026-10-06）。

## 这条链路断在哪

论文库几乎全是英文，用户用中文提问时，检索器会把中文术语换成英文
一起检索（`indexer/search.py::_scan_bridge`）。那是「悄悄替用户做了一件事」，
项目规则第 2 条就是「改写必须可追溯」。

`/api/search` 那条路 2026-10-02 就补上了：`server.py:759` 算
`zh_bridge`，`papers.js` 渲染成「已按英文检索」角标。

**聊天这条路没跟上。** 实测改之前的
`retrieve_sources_detailed("数据泄漏怎么检测", 4)`：

    status 的键 = state · count · query · candidate_chunks ·
                 candidate_papers · unique_papers · merged_chunks ·
                 dropped_refs

**八个键，没有任何桥接字段**，而 `_bridge_note(query)` 实测返回
`'数据泄漏'`。

⇒ 用户打中文、拿到一批英文论文、界面上零解释。

## 为什么是三处一起改

这已经是本项目第 6 次栽在同一个坑上：**载荷算对了却没投递**。
前 5 次分别是 diffuse / scoped_fallback / scoped_section_fallback /
scoped_named_section / scope_papers，每一次都是「生产方算好了、
闸门没挂」，症状完全一样。

三处：

1. **payload** —— `chat.py` 的 `status["zh_bridge"]`
2. **投递闸门** —— `needs_local_search_notice` 要放行它
3. **前端渲染** —— `chat.js` 的 `renderLocalSearchStatus`

⚠ 只改任何一处，这三个文件里都会各留一段**永远执行不到的死代码**，
而状态里明明有个字段用户永远看不到。所以下面三条判据分别盯一处 ——
少改任何一处，对应那条会红。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

CHAT_PY = ROOT / "app/backend/chat.py"
CHAT_JS = ROOT / "app/frontend/js/chat.js"


# ── 1. payload：status 必须真的带上这个字段 ──────────────────────

@pytest.mark.real_library
@pytest.mark.parametrize("query,expect", [
    ("数据泄漏怎么检测", "数据泄漏"),   # 第二批新词
    ("早停什么时候用", "早停"),        # 第二批新词
    ("激活函数有哪些", "激活函数"),      # 第四批新词（静态精度 0.34 也收了）
    ("注意力机制", "注意力机制"),        # 既有词
    ("graph neural network", None),    # 英文查询：不该有桥接
])
def test_真库_中文提问的status带上桥接说明(query, expect):
    """走**产品路径**，且真库只读。"""
    db = ROOT / "memory_store/papers.db"
    if not db.exists():
        pytest.skip("真库不在，跳过（不拿假库冒充真库）")
    import os

    from app.backend import chat

    old = os.environ.get("ASSISTANT_DATA_DIR")
    os.environ["ASSISTANT_DATA_DIR"] = str(ROOT / "memory_store")
    try:
        _src, st = chat.retrieve_sources_detailed(query, 4)
    finally:
        if old is None:
            os.environ.pop("ASSISTANT_DATA_DIR", None)
        else:
            os.environ["ASSISTANT_DATA_DIR"] = old

    if expect is None:
        assert not st.get("zh_bridge"), (
            f"英文查询 {query!r} 不该有桥接说明，却有 {st.get('zh_bridge')!r}")
        return
    assert st.get("zh_bridge"), (
        f"「{query}」中文提问，status 里没有 zh_bridge —— "
        f"payload 这一处还没补。载荷算对了却没进 status，"
        f"用户打中文拿到英文论文、界面上零解释。")
    assert expect in st["zh_bridge"], (
        f"「{query}」的桥接说明是 {st['zh_bridge']!r}，不含 {expect!r}")


# ── 2. 投递闸门：state 是 ok 也必须投递 ──────────────────────────
#
# ⚠ 这是最容易漏的一处：`state == ok` 意味着「确实返回了结果」，
#   而 `needs_local_search_notice` 的第一句是
#   `state not in (RETR_OK, RETR_SKIPPED)` ⇒ 不额外挂标记就一定不投递。
#   实测这一处的语义与 diffuse / scoped_fallback 完全同类。

def test_桥接要触发投递_哪怕state是ok():
    from app.backend import chat

    ok_st = {"state": chat.RETR_OK, "count": 4, "zh_bridge": "数据泄漏"}
    assert chat.needs_local_search_notice(ok_st) is True, (
        "state=ok + 有桥接说明，却没有投递 ⇒ 界面上看不到这一条。"
        "桥接与 diffuse / scoped_fallback 是同一类：结果是好的，"
        "但「悄悄替用户做了一件事」必须说出来。")

    notice = chat.local_search_notice(ok_st)
    assert notice, "投递闸门放行了，local_search_notice 却返回 None"
    assert notice.get("zh_bridge") == "数据泄漏", (
        f"投递的载荷里没有 zh_bridge：{notice}")


def test_没有桥接时不投递_不能凭空说改写过():
    """反方向守卫：不得把「没改写」说成「改写了」。"""
    from app.backend import chat

    plain = {"state": chat.RETR_OK, "count": 4}
    assert chat.needs_local_search_notice(plain) is False, (
        "没有任何降级标记也没有桥接，却要投递 —— "
        "那会让界面在每次普通提问后都挂一条说明")

    empty = {}
    assert chat.needs_local_search_notice(empty) is False, (
        "空 status 被判成「有话说」⇒ 界面会说检索失败。"
        "『不知道』不能渲染成『故障』（同族，本函数第一版就错在这）")


def test_桥接不影响state_不能说成检索失败():
    """桥接不是降级也不是故障 —— `state` 必须仍是 ok。

    ⚠⚠ 第一版这条判据是**假的**，变异台 M7 抓出来了：
    它自己造了个 `{"state": RETR_OK, ..., "zh_bridge": ...}` 传给
    `local_search_notice()` ⇒ 那个 dict 是**判据自己编的**，
    生产代码怎么改都不影响它。
    真实故障是生产代码在算 status 时把 `state` 写成 `RETR_SKIPPED`
    （变异 M7），而我那条判据压根碰不到那行。

    ⇒ 改成走**真库 + 产品路径**，读**真生产代码算出来的** status。
    这也是本文件的通则：判据不许靠自造的输入验证生产代码。
    """
    db = ROOT / "memory_store/papers.db"
    if not db.exists():
        pytest.skip("真库不在，跳过（不拿假库冒充真库）")
    import os

    from app.backend import chat

    old = os.environ.get("ASSISTANT_DATA_DIR")
    os.environ["ASSISTANT_DATA_DIR"] = str(ROOT / "memory_store")
    try:
        _src, st = chat.retrieve_sources_detailed("数据泄漏怎么检测", 4)
    finally:
        if old is None:
            os.environ.pop("ASSISTANT_DATA_DIR", None)
        else:
            os.environ["ASSISTANT_DATA_DIR"] = old

    assert st.get("zh_bridge"), "没有桥接说明，下面这条无从谈起"
    assert st["state"] == chat.RETR_OK, (
        f"生产代码把 state 算成了 {st['state']!r} —— "
        f"原查询仍然保留、中文支路也照发，英文只是**多**发了一条。"
        f"说成失败/跳过是在指控一件没发生的事。")


# ── 3. 前端渲染：payload 与闸门都对了，前端还得真的画出来 ────────
#
# ⚠ 第三处最容易漏：前两处都补齐了、载荷也真的发出去了，
#   而前端没有这一支 ⇒ 后端算的、网关发的，全部无人消费。
#   这就是本项目那句「验了载荷 ≠ 验了投递」在**消费端**的形状。

def _js() -> str:
    return CHAT_JS.read_text(encoding="utf-8")


def test_前端渲染函数里有桥接这一支():
    src = _js()
    assert "payload.zh_bridge" in src, (
        "renderLocalSearchStatus 里没有读 payload.zh_bridge —— "
        "后端算好了、闸门也放行了，前端却没有这一支，"
        "整条链路仍然什么都看不到")


def test_桥接角标挂在ok分支里_不是早退之后():
    """位置必须对：`state === 'ok'` 的早退**之前**。

    真实结构是 `if (st === 'ok') { ...; return; }`，而桥接的 state 正是 ok。
    挂在早退之后 ⇒ 永远执行不到，而代码里看不出这一点。
    """
    src = _js()
    i_ok = src.find("if (st === 'ok') {")
    i_bridge = src.find("payload.zh_bridge")
    assert i_ok != -1 and i_bridge != -1, "找不到 ok 分支或桥接支路"
    # ok 分支的 return 必须在桥接之后
    tail = src[i_bridge:]
    i_ret = tail.find("\n      return;")
    assert i_ret != -1, "桥接支路后面没有 return，ok 分支结构可能变了"
    # 桥接支路与 return 之间**只该隔着一个 box 的构造**，没有别的分支。
    #
    # ⚠ 第一版这里写的是 `i_ret < 400`，实测 423 ⇒ 当场红了。
    #   查下来是**阈值拍错了，不是位置错了** —— 那 423 里绝大部分是
    #   模板字符串本身（`已按英文检索：${escapeHtml(...)}` 那两行）。
    #   位置对不对该由「中间夹了什么」判断，不是夹了多少字符。
    #   ⇒ 阈值按判据**实际要守的性质**重写：夹一整个 `if (...) {` 就是错的。
    between = tail[:i_ret]
    assert "if (" not in between, (
        f"桥接支路与 ok 分支的 return 之间还夹着别的条件分支：\n{between[:200]}")
    assert between.strip().endswith("}"), (
        f"桥接支路结构异常，末尾不是闭合花括号：\n{between[-120:]}")


def test_桥接不用告警色_不能渲染成故障():
    src = _js()
    i = src.find("payload.zh_bridge")
    seg = src[max(0, i - 900):i + 700]
    assert "local-status-broken" not in seg.split("payload.zh_bridge")[-1], (
        "桥接角标带了 local-status-broken —— 那是「库坏了」的告警色。"
        "桥接不是故障：原查询保留、中文支路照发，英文只是多发了一条。"
        "渲染成红色会让用户以为检索失败了。")


def test_两个前端都消费同一个字段名():
    """`/api/search` 与聊天是两条路，但**字段名必须一致**。

    同一个概念在两处各叫一个名 ⇒ 迟早只改一处。
    """
    papers = (ROOT / "app/frontend/js/papers.js").read_text(encoding="utf-8")
    server = (ROOT / "app/backend/server.py").read_text(encoding="utf-8")
    chat_py = CHAT_PY.read_text(encoding="utf-8")
    assert "zh_bridge" in papers, "papers.js 不消费 zh_bridge"
    assert "zh_bridge" in server, "server.py 不产出 zh_bridge"
    assert "zh_bridge" in chat_py, "chat.py 不产出 zh_bridge"
    assert re.search(r'payload\.zh_bridge', _js()), "chat.js 不消费 zh_bridge"
