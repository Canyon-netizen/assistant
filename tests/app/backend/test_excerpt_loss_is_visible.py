# -*- coding: utf-8 -*-
"""摘录面板不许把「丢了东西」渲染成「已保存」。

## 钉的是什么

2026-10-03 之前，摘录这条路上有两处静默丢数据（真库副本 + 真实路由 + TestClient 实测）：

**① 正文被静默截断到 4000 字。**
`mid_term.py` 写 `"text": text[:4000]`，而 POST `/api/memory/notes` 只回
`{"status":"ok","error":None}`，前端 `saveExcerpt` 成功分支无条件
`excerptDraft=''` + `excerptSaved='已保存'`：

    输入 6004 字 -> POST ok -> 响应体全部键 = ['error', 'status']
                    回读 4000 字、尾部标记 TAIL 不在
                    界面：✓ 已保存，草稿被清空

⇒ 2000 字**永久丢失**，且界面上「已保存」是**谎报**。不可恢复。

**② 第 201 条摘录存进磁盘但面板永远看不见。**
`notes_for_paper` 按 ts **升序**（阅读顺序，刻意）排后 `[:limit]`，
前端 `excerptNotesUrl` 硬编码 `limit=200` ⇒ limit 用尽时丢掉的是**最新**那批：

    铺 200 条 -> 记第 201 条 -> POST ok、界面「✓ 已保存」
    面板 count=200、刚记的那条不在列表里、落盘实际 201 条
    响应里没有任何「还有 N 条」的字段

⇒ 「保存成功但读不回来」+「截断不可见」。与本项目治过的
   「产物丢了且记录与产物对不上」是同一族。

## 判据形态与它的边界

打**真实路由**（TestClient + create_app），不重写逻辑 ——
`server.py` 的端点是闭包，重写一遍就是副本，副本测不出真代码的回归。

`add_note` 的 `bool` 返回**不能改**：
`tests/e2e_journeys/test_memory_journey.py:144` 断言 `is True`、
`memory/tests/test_notes_anchor.py:186` 断言 `is False`。
所以真值报告走新增的 `add_note_detailed`，`add_note` 委托它。
判据里专门有一条钉住这个契约，防止下一个人「顺手统一返回类型」。

## 变异清单（每条都要判红）

1. POST 改回 `add_note(...)` 丢掉 info → ① 判红
2. GET 端点不给 `total`（或拿 `len(out)` 冒充）→ ③ 判红
3. `add_note_detailed` 谎报 `truncated: False` → ① 判红
4. `add_note_detailed` 失败时返回 `{}`（truthy = 谎报成功）→ 判红
5. 前端截断分支删掉、恢复无条件「已保存」+ 清空草稿 → 前端判据判红
6. 前端「总数≠返回条数」那段删掉 → 前端判据判红
7. `total` 读不到时给 0（而不是不给键 / None）→ ④ 判红

## ⚠ 一条**无效**变异，以及它教的东西

第一版的第 7 条变异是「把 `(opts.total == null) ? null : …` 改成
`(opts.total == null) ? 0 : …`，即模拟前端把「读不到总数」当成 0」。
实测 **rc=0 —— 判据照样绿**。

原因：守卫是 `total > rows.length`，把缺失当 0 时 `0 > n` 仍不成立，
所以**什么都不会多渲染**。这条变异根本没制造出缺陷，判据绿是对的。

⇒ 换成真会改变行为的那条：`>` 改成 `>=`（总数与显示条数相等时
   也多报一句「只显示最早的」）—— 实测判红。

⇒ **通则：变异必须真的改变行为，否则「没判红」这件事本身没有信息。**
  脚本里「期望名在输出里找不到」和「rc 不为 0」都要看，两者含义不同：
  前者可能是 TAP 只显示 `test()` 的第一个参数（我的用例名分两段传的，
  TAP 把第二段当 message 丢掉了）；后者可能是**变异无效**。
"""
import os
import sys

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.getcwd())

from app.backend.server import create_app  # noqa: E402

from memory.mid_term import MidTermMemory  # noqa: E402

PID = "2607.17560v1"


@pytest.fixture()
def cli(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path / "data"))
    return TestClient(create_app())


def _post(cli, text, project="default", pid=PID):
    return cli.post("/api/memory/notes", json={
        "project": project, "text": text, "paper_id": pid, "section": "Abstract",
    }).json()


# ── ① 截断必须被说出来 ───────────────────────────────────────────

@pytest.mark.parametrize("n", [4001, 4004, 6000, 20000])
def test_超上限的正文必须报截断(cli, n):
    # ⚠ 精确造 n 个字：`"摘录正文" * (n // 4)` 在 n 不是 4 的倍数时会
    #   **短于** n（4001//4=1000 ⇒ 恰好 4000 字，压根没超上限），
    #   判据会「因为夹具没造出场景」而误报判据坏了。
    text = ("摘录正文" * (n // 4 + 1))[:n]
    assert len(text) == n
    body = _post(cli, text)
    assert body.get("status") == "ok"
    assert body.get("truncated") is True, \
        "%d 字超上限却没报截断 ⇒ 界面会说「已保存」，而磁盘上只剩前 4000 字" % n
    assert body.get("stored_chars") == 4000
    assert body.get("total_chars") == n
    assert body.get("limit") == 4000, "必须报出上限，否则界面无法说明白"


def test_未超上限时不得报截断(cli):
    body = _post(cli, "很短的一条摘录")
    assert body.get("status") == "ok"
    assert body.get("truncated") is False, \
        "没超上限却报截断 ⇒ 界面会无端吓用户一跳"
    assert body.get("stored_chars") == body.get("total_chars")


def test_截断时磁盘上的内容确实是前limit字(cli):
    _post(cli, "A" * 5000)
    rows = cli.get("/api/memory/notes",
                   params={"project": "default", "paper_id": PID}).json()["notes"]
    assert len(rows[-1]["text"]) == 4000, "存储上限这一层没生效？"


# ── ② 存储上限的契约：add_note 必须继续返回 bool ──────────────────

def test_add_note_仍然返回_bool_不许改成_dict(tmp_path):
    """既有判据钉着 `is True` / `is False`（两处，见本文件 docstring）。

    截断事实走新增的 `add_note_detailed`；`add_note` 只委托。
    谁要是「顺手统一返回类型」，这两条既有判据会红。
    """
    mem = MidTermMemory(tmp_path)
    assert mem.add_note("p", "x") is True
    assert mem.add_note("p", "   ") is False
    assert mem.add_note("p", "") is False


def test_add_note_detailed_失败时返回_None(tmp_path):
    mem = MidTermMemory(tmp_path)
    assert mem.add_note_detailed("p", "   ") is None, \
        "失败必须返回 None（falsy），不能返回带 0 的 dict（truthy）"


# ── ③ 总数必须能被端点说出来 ─────────────────────────────────────

def test_总数与返回条数不等时端点必须说得出(cli):
    for i in range(200):
        _post(cli, "旧摘录%03d" % i, project="p201")
    g = cli.get("/api/memory/notes",
                params={"project": "p201", "paper_id": PID, "limit": 200}).json()
    assert g.get("count") == 200
    assert g.get("total") == 200

    _post(cli, "最新记的这一条", project="p201")
    g2 = cli.get("/api/memory/notes",
                 params={"project": "p201", "paper_id": PID, "limit": 200}).json()
    assert g2.get("count") == 200, "返回条数不该变（取舍未改）"
    assert g2.get("total") == 201, (
        "端点必须能说出「只显示 200 条、共 201 条」—— 缺了它，"
        "「保存成功但读不回来」在用户眼里就等于「系统丢数据」")


def test_总数小于等于返回条数时不需要额外提示(cli):
    _post(cli, "只有一条", project="small")
    g = cli.get("/api/memory/notes",
                params={"project": "small", "paper_id": PID}).json()
    assert g.get("total") == g.get("count") == 1


# ── ④ 「读不到」不能渲染成「一共 0 条」 ──────────────────────────

def test_不按篇查时total必须是真总数(cli):
    """⚠⚠ 2026-10-04 改判据（改的是**理由**，不是放松要求）。

    原来这里写的是：

        assert "total" not in g, "不按 paper_id 查时 total 没有意义"

    那句「没有意义」**当时就是没量过的断言**，而它为真与否取决于
    一个可测的事实：全局流会不会截断。实测（300 条 / limit=200）：

        count_notes('p')          = 300
        len(notes('p',200))       = 200
        两者相等？                 False

    ⇒ **全局流照样截断**，只是方向与按篇那条相反：
      · `notes()`        ts **降序** ⇒ 丢的是**最早**那批
      · `notes_for_paper` ts **升序** ⇒ 丢的是**最新**那批
    ⇒ `total` 对两条路**一样有意义**，「没有意义」不成立。
    ⇒ 而缺了它，界面上「只显示 200 条、你一共记了 300 条」这句话
      **说不出来** —— 没有报错、没有假绿，只是少显示了一部分而不说。

    下面这一条**替代**了原来那条，但不是把要求改小：
    原来只断言「没有 total」，现在断言「total 必须是真总数」
    （`count` 恒等于返回条数，所以拿 count 冒充 total 也会被抓出来）。
    """
    for i in range(300):
        _post(cli, "摘录%03d" % i, project="gall")
    g = cli.get("/api/memory/notes",
                params={"project": "gall", "limit": 200}).json()
    assert g.get("count") == 200, g.get("count")
    assert g.get("total") == 300, (
        "全局流截断了却报 total=%r —— 「显示不全」被渲染成「就这些」：%r"
        % (g.get("total"), g))


def test_全局流total读不到时必须是None而不是0(cli, monkeypatch):
    """这一条是**原来那条判据的真正意图**，现在被单独钉住。

    原来那条 docstring 里有一句是对的：
    「给一个 0 会让界面说『一共 0 条』」——
    「读不到」渲染成「一共 0 条」= 故障说成了结论。
    ⚠ 这条**不因**给全局流补 total 而失效：
    真正的解法是**读不到时给 None**，不是「不给这个键」
    ——「不给」与「给 0」在消费端 `.get(k, 0)` 之后完全一样。
    """
    from memory import mid_term as MT

    def boom(self, project_id):
        raise OSError("读不动")
    monkeypatch.setattr(MT.MidTermMemory, "count_notes", boom)
    _post(cli, "x", project="gboom")
    g = cli.get("/api/memory/notes", params={"project": "gboom"}).json()
    assert g.get("total", "缺键") is None, (
        "读不到时给了 %r —— 0 会被渲染成「一共 0 条」" % g.get("total"))


def test_磁盘上没有这篇的摘录时_total_是_0_不是_缺席(cli):
    g = cli.get("/api/memory/notes",
                params={"project": "empty", "paper_id": "不存在的一篇"}).json()
    assert g.get("total") == 0, "确实没有 ⇒ 0 是事实"
    assert g.get("count") == 0
