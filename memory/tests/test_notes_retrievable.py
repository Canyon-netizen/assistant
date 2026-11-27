# -*- coding: utf-8 -*-
"""摘录的锚点：**记下来了就要找得回来**。

## 缺陷（2026-10-04 三个独立缺口，逐条实测确认）

摘录的**写入**与**单篇查看**都通了（前端判据 `excerpts_panel` 16/16、
`excerpt_delivery` 32/32 都钉着）。但「读回来」这条路上有三处断：

### ① 检索层把锚点扔了

`memory/mid_term.py::search` 构造 hit 时只给
`layer / project / content / ts` 四个键 —— **没有 `paper_id`、没有 `section`**。

⇒ 即便搜到了一条摘录，也**不知道它属于哪篇论文的哪一节**。
而摘录的**全部价值**就是那个锚点（写入侧实带，`papers.js:4021`）。
症状是**静默**的：搜索能用，界面上也没报错。

⚠ 判据缺口：`memory/tests/` 里**没有任何一条**断言这个键集合 ——
所以「键在不在」从来没被守住过。加一条断言很容易，难的是**知道该断言什么**。

### ② 导出再导入，锚点全丢

`memory/manager.py::import_all` 回灌时只搬 `text / tags / source`，
**不搬 `paper_id` / `section`**。

⇒ 导入回 ok、条数一条不少，而导入后的摘录在界面上
是一整条**看着正常**的内容，却**点不回去、也分不出属于哪篇论文**。
「分不出属于哪篇论文的摘录」在读论文时**没有意义**。
⇒ 这是「系统丢数据」在读码上完全看不出来的形态。

### ③ 全局流没有 `total` ⇒ 「显示不全」被渲染成「就这些」

`GET /api/memory/notes` 只在**带 `paper_id`** 时给 `total`。
而走**全局流**（不带 paper_id）那条路时，`count` = 返回条数 = `len(notes)`，
**两者恰好相等** ⇒ 界面看不出「还有更多」。

于是：记了 57 条、界面显示 200 条上限那部分，**没有报错、没有假绿**，
只是**少显示了一部分而不说**。本项目反复治的那族里最安静的一种。

## ⚠⚠ 为什么用自建目录而不是真数据目录

真数据在 `memory_store/mid_term/`（当前为空 —— 那本身是另一件事，
不能由本文件的判据去推断）。而且根 `tests/conftest.py` 会先把
`ASSISTANT_DATA_DIR` 设成沙箱，本文件里的 `setdefault` 什么也不会做。
⇒ 一律 `tmp_path`。
"""
import json
import os
import sys
from pathlib import Path

# ⚠ `parents[2]` 不是 `parents[3]`：本文件在 `memory/tests/`，所以
#   parents[0]=tests · [1]=memory · [2]=**仓库根**。
#   第一版照抄了 `tests/app/backend/` 下那份判据的 `parents[3]` ——
#   而那份在 `tests/app/backend/` 才需要 [3]。
#   症状是**潜伏**的：仓库根本来就在 sys.path 上，测试照样全绿，
#   直到 `tests/repo_hygiene/test_syspath_insert_depth.py` 判红。
#   ⇒ 抄判据里的路径索引之前，先数一遍自己文件到根有几层。
ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402

from memory.mid_term import MidTermMemory  # noqa: E402

ANCHORED = {
    "ts": 1700000000,
    "text": "奖励函数用的是差分回报，不是策略梯度",
    "tags": ["reward"],
    "source": "excerpt",
    "paper_id": "2305.16291v1",
    "section": "3.2 Reward Design",
}
# 另一种「多打/漏打」的锚点：id 里带斜杠（DOI 形态）与超长小节名
ANCHORED_ODD = dict(ANCHORED, paper_id="10.1101/2025.11.14.688412v3",
                    section="2.2 Agent Behavioral Model 155")
# 一条**没有**锚点的笔记（老笔记 / 用户随手记的）
PLAIN = {"ts": 1700000001, "text": "想到一个点子", "tags": [], "source": ""}


@pytest.fixture
def mem(tmp_path):
    # ⚠ `MidTermMemory.__init__` 自己会拼一层 `mid_term` ——
    #   传 root=tmp_path 得到 tmp_path/mid_term。第一版这里传
    #   `tmp_path / "mid_term"`，实际落在 tmp_path/mid_term/mid_term，
    #   于是「造一个读不动的 notes.jsonl」那条**装置失败**：
    #   路径不存在 ⇒ count_notes 走「一条都没记过」返回 0 ⇒
    #   判据报 DID NOT RAISE，而症状长得完全像产品坏了。
    return MidTermMemory(root=tmp_path)


def _seed(m, notes):
    for n in notes:
        m.add_note("default", n["text"], tags=n.get("tags"),
                   source=n.get("source", ""),
                   paper_id=n.get("paper_id", ""),
                   section=n.get("section", ""))


# ── ① 检索层必须把锚点带出来 ────────────────────────────────────

def test_搜到的摘录必须能回答属于哪篇论文(mem):
    _seed(mem, [ANCHORED])
    hits = mem.search("差分回报")
    assert len(hits) == 1, hits
    h = hits[0]
    assert h.get("paper_id") == ANCHORED["paper_id"], \
        "★ 搜到了却不知道属于哪篇论文 —— 摘录的全部价值就是这个锚点：%r" % h
    assert h.get("section") == ANCHORED["section"], \
        "小节锚点丢了 ⇒ 找不回记下那句话的地方：%r" % h


def test_锚点带出来之后正文仍要截断到300(mem):
    """`content` 的既有约定不许被这次改动破坏。"""
    _seed(mem, [dict(ANCHORED, text="x" * 500)])
    h = mem.search("x")[0]
    assert len(h.get("content", "")) == 300, len(h.get("content", ""))


def test_没有锚点的老笔记也能搜到且键不缺(mem):
    """老笔记里**没有**这两个键（`add_note` 的向后兼容说明）——
    读侧必须 `.get()` 兜住，不能 KeyError 也不能把键省掉。"""
    m2 = mem
    # 绕过 add_note 直接落一条**没有锚点键**的笔记，模拟历史数据
    p = Path(m2.root) / "default"
    p.mkdir(parents=True, exist_ok=True)
    with open(p / "notes.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(PLAIN, ensure_ascii=False) + "\n")
    hits = m2.search("点子")
    assert len(hits) == 1, hits
    h = hits[0]
    # ⚠ 键必须在（值可以为空）—— 消费端才能无条件 .get()
    assert "paper_id" in h and "section" in h, \
        "老笔记命中时把两个键**省掉**了 ⇒ 消费端分不清「空」与「没有这个字段」：%r" % h
    assert h.get("paper_id") == "" and h.get("section") == "", h


def test_多条命中各带自己的锚点(mem):
    """⚠ 不能把锚点算在循环外 —— 那会让全部命中都指到同一篇。"""
    _seed(mem, [ANCHORED, dict(ANCHORED_ODD, text="另一条：差分回报的变体")])
    hits = mem.search("差分回报")
    assert len(hits) == 2, hits
    got = {h.get("section") for h in hits}
    assert got == {ANCHORED["section"], ANCHORED_ODD["section"]}, \
        "两条命中的锚点被写成同一个了（循环外算的？）：%r" % got


def test_两个项目的锚点互不串(mem):
    mem.add_note("projA", "差分回报 A", paper_id="A1", section="S-A")
    mem.add_note("projB", "差分回报 B", paper_id="B1", section="S-B")
    hits = mem.search("差分回报")
    assert len(hits) == 2, hits
    by_project = {h["project"]: h["paper_id"] for h in hits}
    assert by_project == {"projA": "A1", "projB": "B1"}, by_project


# ── ② 导出再导入，锚点必须还在 ─────────────────────────────────

def test_导入回灌必须带上锚点(mem, tmp_path):
    _seed(mem, [ANCHORED, ANCHORED_ODD])
    before = mem.search("差分回报")
    bundle = {"mid": {"default": mem.notes("default", limit=None)}}

    fresh = MidTermMemory(root=tmp_path / "restored")
    n = fresh.import_all(bundle) if hasattr(fresh, "import_all") else None
    if n is None:
        # `import_all` 挂在 Manager 上，不是 MidTerm 上 —— 走真实那条路
        from memory.manager import MemoryManager
        mgr = MemoryManager.__new__(MemoryManager)
        mgr.mid = fresh
        mgr.short = None
        mgr.long = None
        try:
            mgr.import_all(bundle)
        except Exception as e:
            pytest.skip("这条装置没搭起来（%s）—— 用下面那条端到端判据" % e)
    after = fresh.search("差分回报")
    assert len(after) == len(before), (len(before), len(after))
    for h in after:
        assert h.get("paper_id"), \
            "★ 导入后锚点没了（导入回 ok、条数不少、但点不回去）：%r" % h
        assert h.get("section"), h


def test_导入后每条仍指向自己那篇(mem, tmp_path):
    _seed(mem, [ANCHORED, ANCHORED_ODD])
    bundle = {"mid": {"default": mem.notes("default", limit=None)}}
    fresh = MidTermMemory(root=tmp_path / "restored2")
    from memory.manager import MemoryManager
    mgr = MemoryManager.__new__(MemoryManager)
    mgr.mid = fresh
    mgr.short = None
    mgr.long = None
    mgr.import_all(bundle)
    after = fresh.search("差分回报")
    got = {h["paper_id"] for h in after}
    assert got == {ANCHORED["paper_id"], ANCHORED_ODD["paper_id"]}, got


def test_导入没有锚点的老bundle不炸(mem, tmp_path):
    """老 bundle 里没有这两个键 ⇒ `note.get(...)` 必须兜住。"""
    bundle = {"mid": {"default": [{"text": "老格式", "ts": 1,
                                   "tags": [], "source": ""}]}}
    fresh = MidTermMemory(root=tmp_path / "restored3")
    from memory.manager import MemoryManager
    mgr = MemoryManager.__new__(MemoryManager)
    mgr.mid = fresh
    mgr.short = None
    mgr.long = None
    mgr.import_all(bundle)
    assert len(fresh.notes("default", limit=None)) == 1


# ── ③ 全局流必须有 total，否则「显示不全」不可见 ─────────────────

def test_count_notes给出项目总数不受limit影响(mem):
    _seed(mem, [dict(ANCHORED, text="摘录 %d" % i) for i in range(7)])
    assert mem.count_notes("default") == 7, mem.count_notes("default")
    assert mem.count_notes("default") != len(mem.notes("default", limit=3))


def test_count_notes与notes长度一致(mem):
    _seed(mem, [dict(ANCHORED, text="摘录 %d" % i) for i in range(5)])
    assert mem.count_notes("default") == len(mem.notes("default", limit=None))


def test_count_notes对空项目给0而不是None(tmp_path):
    """⚠ 项目**一条都没记过**是个**肯定结论**，可以给 0。
    「读不到」必须是异常（由调用方转成 total=None）—— 两者不能混。"""
    m = MidTermMemory(root=tmp_path)
    assert m.count_notes("default") == 0


def test_count_notes读不动时抛异常而不是返回0(tmp_path):
    """把「读不到」渲染成「一条都没有」= 故障说成了结论。
    目录存在但 notes.jsonl 是个**目录** ⇒ 读会失败 ⇒ 必须抛。"""
    m = MidTermMemory(root=tmp_path)
    d = Path(m.root) / "default"           # 跟着真实布局走，别自己拼
    d.mkdir(parents=True)
    (d / "notes.jsonl").mkdir()            # 用目录占位 ⇒ open() 失败
    with pytest.raises(Exception):
        m.count_notes("default")


def test_count_notes含空行时只数有效条目(mem):
    p = Path(mem.root) / "default"
    p.mkdir(parents=True, exist_ok=True)
    with open(p / "notes.jsonl", "w", encoding="utf-8") as f:
        f.write(json.dumps(PLAIN, ensure_ascii=False) + "\n")
        f.write("\n")
        f.write("   \n")
        f.write(json.dumps(dict(PLAIN, ts=2), ensure_ascii=False) + "\n")
    assert mem.count_notes("default") == 2, mem.count_notes("default")
