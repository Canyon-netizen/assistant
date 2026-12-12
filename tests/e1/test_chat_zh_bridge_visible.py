"""验证本地聊天检索的中英语扩展载荷与投递条件。

现用论文工作台与聊天工具卡由 Nexus 的 paper-search / paper-scope
浏览器用例和对应客户端组件用例验证。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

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
