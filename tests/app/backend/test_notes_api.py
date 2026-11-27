"""`/api/memory/notes` 的端点测试：锚点写入 + 读回 + 锚点存在性三态 + 批量。

## 为什么必须有 GET

2026-10-03 实测：改之前 `/api/memory/notes` **只有 POST，没有 GET**
（`grep -n '@app\\.(get|post).*memory/notes' app/backend/server.py` 只有一条）。
所以「记笔记」是**只写不读**的 —— 能存进去，没有任何接口取得出来。
那不是「前端没接」，是端点本身不存在。

## 这个文件最值钱的一条

`paper_exists` 必须是**三态**：在 / 不在 / **查不到**。
把「查不到」渲染成「不存在」会���用户以为自己的摘录白记了，
进而删掉重记 —— 那比报错糟糕得多。

## 夹具为什么必须打真库（末尾那组元判据）

⚠ 本文件的夹具第一版让替身 `get_paper` 返回 `None` 表示「论文不存在」，
判据**全绿**。根因不是判据松，是**替身比真实实现规整**：

`library.get_paper` 真实返回值表（2026-10-03 打真库实测）：

| 情形                | 真实返回                                            |
|---------------------|-----------------------------------------------------|
| 论文存在            | **裸 dict**（含 `id`、`status="ok"`）               |
| 论文不存在          | `JSONResponse` **404**，body 键 `[error,id,status]`  |
| 空 `paper_id`       | `JSONResponse` **404**                              |
| 库文件不存在        | `JSONResponse` **200** + `degraded=True` 降级信封     |
| 库文件损坏 / 空文件 | `JSONResponse` **200** + `degraded=True` 降级信封     |

两个必须记住的点：

1. **它从不返回 `None`**，也**从不抛异常**（内部 `except Exception` 全兜住
   转成降级信封了）。⇒ `get_paper(...) is not None` **恒为 True**。
2. 降级信封的 `status_code` 是 **200**。只看状态码会把「库打不开」
   判成「找到了」⇒ 故障渲染成肯定结论。

## 「降级」是**库级**状态，不是按 id 的

所以夹具里**不能**有「这一篇降级、那一篇不降级」的设计 —— 真实实现里
降级是 `_connect()` 整个失败，一次调用决定**全部** id 的答案。
⚠ 第一版的 `DEGRADED_PID` 就是照着「逐条 get_paper」脑补出来的，
真实实现里根本不存在这种状态。

⇒ 元判据 `test_真实两个接口语义必须一致` 直接打两个真函数逐条核对，
真实实现改形状时它会红。
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[3]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import pytest
from fastapi.testclient import TestClient

import app.backend.library as library

EXISTING_PID = "2401.00001v1"      # 假论文，但被替身认作存在
MISSING_PID = "2401.99999v9"       # 不在库里


@pytest.fixture()
def client(tmp_path, monkeypatch):
    """自给自足的 app。

    ⚠ 隔离的是**数据根**，不是 `_mem` 本身 ——
      `server.py:806` 的 `_mem()` 是注册函数内部的**闭包**，不是模块全局，
      `monkeypatch.setattr(srv, "_mem", ...)` 会新建一个没人用的属性
      （第一版就是这么写的，结果笔记全落到了真实 memory_store，
       跨用例串状态 —— 症状是「上一个用例的笔记出现在下一个用例里」）。
      正确做法是让 `ensure_data_root()` 指向 tmp_path，记忆用**真实的**
      MidTermMemory，这样测的才是真代码路径。
    """
    from app.backend import server as srv

    monkeypatch.setattr(srv, "ensure_data_root", lambda: str(tmp_path / "mem"),
                        raising=True)

    def _fake_existing_paper_ids(pids):
        """返回值形状照真实 `existing_paper_ids`：`(集合, None)` 或 `(None, 原因)`。

        降级是**整体**的（一个理由管全部 id），不是逐个 id 判的 ——
        真实实现里 `_connect()` 失败就没有任何 id 可查。
        """
        return {EXISTING_PID}, None

    monkeypatch.setattr(library, "paper_identities",
                        _identities_adapter(_fake_existing_paper_ids))

    app = srv.create_app()
    return TestClient(app)


def _identities_adapter(fn):
    """把一个「返回 (命中集合, 降级原因)」的替身，包成 `paper_identities` 的形状。

    ## 为什么需要这个适配器（2026-10-04）

    端点原来调 `library.existing_paper_ids`，本文件有 **6 处**
    monkeypatch 那个名字。2026-10-04 端点改调 `library.paper_identities`
    （一次查询把存在性**和标题**一起带出来）⇒ 那 6 处替身会**静默失效**：
    monkeypatch 的是**没人再调的函数**，真实现被调走，
    替身却老老实在实生效 —— 判据测的是一个**真实代码走不到的分支**，
    而且症状是「判据全绿」。

    ⚠ 这正是本文件 docstring 里记着的第一代元判据踩过的坑
      （`return library.get_paper(pid) is not None` 恒为 True）。
    ⇒ 与其把 6 处替身逐个改写（6 个形状、6 份意图，容易抄错），
      不如**一个适配器**保住它们**原来的意图**：
      形状、降级、计数都不变，只有名字换了。
    """
    def _wrapped(pids):
        found, reason = fn(pids)
        if reason is not None:
            return None, reason
        # `paper_identities` 只回**命中**的 id（缺席 = 不在库里），
        # 与真实实现一致；调用方按 `p in dict` 推 `exists`。
        return ({p: {"title": "", "title_zh": ""} for p in (found or set())}, None)
    _wrapped.__name__ = getattr(fn, "__name__", "wrapped")
    return _wrapped


# ───────────────── ① 端点存在（这次修复的主体）─────────────────


def test_notes端点必须有GET(client):
    """改之前只有 POST。**只写不读**的功能等于没有。"""
    assert client.get("/api/memory/notes").status_code == 200


def test_空项目也能读(client):
    r = client.get("/api/memory/notes")
    assert r.status_code == 200
    assert r.json()["notes"] == []


# ───────────────── ② 锚点写得进、读得回 ─────────────────


def test_锚点原样往返(client):
    client.post("/api/memory/notes", json={
        "project": "p", "text": "这段是核心贡献",
        "paper_id": EXISTING_PID, "section": "3. Method"})
    r = client.get("/api/memory/notes", params={"project": "p"}).json()
    assert r["count"] == 1
    n = r["notes"][0]
    assert n["paper_id"] == EXISTING_PID
    assert n["section"] == "3. Method"
    assert n["text"] == "这段是核心贡献"


def test_按论文过滤只回那篇的(client):
    client.post("/api/memory/notes", json={"project": "p", "text": "A 的", "paper_id": EXISTING_PID})
    client.post("/api/memory/notes", json={"project": "p", "text": "B 的", "paper_id": MISSING_PID})
    r = client.get("/api/memory/notes",
                   params={"project": "p", "paper_id": EXISTING_PID}).json()
    assert [n["text"] for n in r["notes"]] == ["A 的"]


def test_响应必须自报排序方向(client):
    """界面得知道这批是按什么排的。方向不同是刻意的（见 mid_term 注释）。"""
    a = client.get("/api/memory/notes", params={"project": "p"}).json()
    b = client.get("/api/memory/notes",
                   params={"project": "p", "paper_id": EXISTING_PID}).json()
    assert a["ordered_by"] == "recent", "无过滤应是「最新在前」"
    assert b["ordered_by"] == "reading", "按论文应是「阅读顺序」"


# ───────────────── ②b 全局流也必须有 total（2026-10-04 补）────────
#
# 原来 `total` 只在**带 paper_id** 的分支给。而全局流（不带 paper_id）时
# `count` = 返回条数 = `len(notes)` —— **两者恰好相等** ⇒ 界面看不出
# 「还有更多」，于是「显示 200 条」被读成「一共就 200 条」。
# 没有报错、没有假绿，只是少显示了一部分而不说。
# 走这条路的正是「我记过的摘录都在哪」——最需要知道「是不是全的」。


def test_全局流必须带total(client):
    r = client.get("/api/memory/notes", params={"project": "p"}).json()
    assert "total" in r, \
        "★ 全局流没有 total ⇒ 界面无法知道是不是全的（count 恒等于返回条数）"


def test_全局流的total必须是真总数而不是返回条数(client):
    for i in range(5):
        client.post("/api/memory/notes", json={"project": "p", "text": f"x{i}"})
    r = client.get("/api/memory/notes",
                   params={"project": "p", "limit": 2}).json()
    assert r["count"] == 2, r["count"]
    assert r["total"] == 5, \
        f"total 报的是返回条数（{r['total']}）而不是真总数 ⇒ 与 count 恒等，等于没给"


def test_全局流空项目total为0(client):
    """⚠ 与「读不到」严格分开：项目**一条都没记过**是肯定结论，给 0。"""
    r = client.get("/api/memory/notes", params={"project": "nobody"}).json()
    assert r["total"] == 0, r


def test_总数读不到时必须是None而不是0(client, monkeypatch):
    """「读不到」渲染成「一共 0 条」= 故障说成了结论。

    这条与带 paper_id 那条分支的既有约定**完全一致**（那里早就是
    `except: env["total"] = None`）—— 两边行为不许漂。
    """
    from memory import mid_term as MT
    def boom(self, project_id):
        raise OSError("读不动")
    monkeypatch.setattr(MT.MidTermMemory, "count_notes", boom)
    client.post("/api/memory/notes", json={"project": "p", "text": "x"})
    r = client.get("/api/memory/notes", params={"project": "p"}).json()
    assert r.get("total", "缺键") is None, \
        f"读不到时给了 {r.get('total')!r} —— 0 会被渲染成「一条都没有」"


# ───────────────── ③ 锚点存在性：三态 ─────────────────


def test_锚点存在时标True(client):
    client.post("/api/memory/notes", json={
        "project": "p", "text": "x", "paper_id": EXISTING_PID})
    n = client.get("/api/memory/notes", params={"project": "p"}).json()["notes"][0]
    assert n["paper_exists"] is True


def test_论文不在库里标False而不是不标(client):
    """论文被删了 / 从没导入过 —— 这条摘录点进去什么也没有。
    界面必须能说出这件事，否则它看起来就是一条正常摘录。"""
    client.post("/api/memory/notes", json={
        "project": "p", "text": "x", "paper_id": MISSING_PID})
    n = client.get("/api/memory/notes", params={"project": "p"}).json()["notes"][0]
    assert n["paper_exists"] is False


def test_库降级时全部必须是None而不是False(client, monkeypatch):
    """**降级是库级状态**：库打不开时，任何 id 是不是在库里都不可知。

    这时若因为「没在命中集合里」就推成 `False`，界面就会对着一篇
    明明导入过的论文说「已不在库里」⇒ 用户重新导入、以为摘录白记了。
    """
    monkeypatch.setattr(
        library, "paper_identities",
        _identities_adapter(lambda pids: (None, "论文库文件不存在（尚未导入或路径不对）")))
    client.post("/api/memory/notes", json={
        "project": "p", "text": "x", "paper_id": EXISTING_PID})
    n = client.get("/api/memory/notes", params={"project": "p"}).json()["notes"][0]
    assert n["paper_exists"] is None, \
        "库降级被渲染成了肯定或否定结论 —— 故障不能渲染成结论"


def test_查库抛异常也必须是None(client, monkeypatch):
    """库整个读不出来（含 import 失败）同样是**查不到**，不是「不存在」。"""

    def _boom(pids):
        raise RuntimeError("库打不开")

    monkeypatch.setattr(library, "paper_identities",
                        _identities_adapter(_boom))
    client.post("/api/memory/notes", json={
        "project": "p", "text": "x", "paper_id": EXISTING_PID})
    n = client.get("/api/memory/notes", params={"project": "p"}).json()["notes"][0]
    assert "paper_exists" in n, "查不到时也不能把这个键删掉"
    assert n["paper_exists"] is None, \
        "查不到被渲染成了「不存在」—— 故障不能渲染成否定结论"


def test_降级和删除必须能被界面区分开(client, monkeypatch):
    """两条摘录，一条锚的论文没了，一条是库读不出来。
    界面必须给得出不同文案 —— 数据上就靠 `False` vs `None`。"""
    client.post("/api/memory/notes", json={
        "project": "p", "text": "A", "paper_id": MISSING_PID})
    client.post("/api/memory/notes", json={
        "project": "p", "text": "B", "paper_id": EXISTING_PID})
    got = {n["text"]: n["paper_exists"]
           for n in client.get("/api/memory/notes", params={"project": "p"}).json()["notes"]}
    assert got["A"] is False
    assert got["B"] is True

    monkeypatch.setattr(
        library, "paper_identities",
        _identities_adapter(lambda pids: (None, "库坏了")))
    got2 = {n["text"]: n["paper_exists"]
            for n in client.get("/api/memory/notes", params={"project": "p"}).json()["notes"]}
    assert got2["A"] is None and got2["B"] is None
    assert got2["A"] != got, "库一坏，「论文被删」和「查不到」就折叠成同一种了"


def test_没锚点的笔记不许带paper_exists字段(client):
    """一条普通笔记没有锚点。给它标 paper_exists 会让人以为它指向某篇。"""
    client.post("/api/memory/notes", json={"project": "p", "text": "随手记的"})
    n = client.get("/api/memory/notes", params={"project": "p"}).json()["notes"][0]
    assert "paper_exists" not in n


# ───────────────── ④ 批量：N 条笔记不许开 N 次库 ─────────────────


def test_批量只开一次库而不是每条一次(client, monkeypatch):
    """**这条是性能守卫，也是有牙齿的那种。**

    真库实测（2026-10-03）：逐条 `get_paper` 单次 **1.04ms**（404 分支 0.69ms），
    因为每次都要 `_connect()`：

        N= 10 →  10ms      N= 50 →  52ms
        N=200 → 208ms      N=500 → 520ms

    520ms 只为了画几个旗标，而这个端点一次返回整个项目的笔记流 ——
    科研用户一次项目记几百条摘录是现实的。

    判据用**调用次数**而不是耗时：耗时会随机器/负载飘，次数不会。
    """
    calls = []

    def _counting(pids):
        calls.append(list(pids))
        return set(pids), None          # 全部当作存在，省得判据关心具体 id

    monkeypatch.setattr(library, "paper_identities",
                        _identities_adapter(_counting))
    for i in range(50):
        client.post("/api/memory/notes",
                    json={"project": "p", "text": f"摘录{i}", "paper_id": f"pid{i}"})

    r = client.get("/api/memory/notes", params={"project": "p"}).json()
    assert r["count"] == 50
    assert len(calls) == 1, f"开了 {len(calls)} 次库，应当 1 次（50 条笔记）"
    assert len(calls[0]) == 50, f"一次查询只收到 {len(calls[0])} 个 id，应当 50 个"


def test_重复id只查一次(client, monkeypatch):
    """50 条笔记锚同一篇论文，不是 50 个 id。"""
    calls = []
    monkeypatch.setattr(
        library, "paper_identities",
        _identities_adapter(lambda pids: (calls.append(list(pids)) or set(), None)))
    for i in range(20):
        client.post("/api/memory/notes",
                    json={"project": "p", "text": f"x{i}", "paper_id": EXISTING_PID})
    client.get("/api/memory/notes", params={"project": "p"})
    assert calls[0] == [EXISTING_PID], f"重复 id 没去重：{calls[0]}"


# ───────────────── ⑤ 元判据：真实实现不许漂移 ─────────────────


def _make_db(path: Path, n_papers: int = 3) -> None:
    conn = sqlite3.connect(path)
    conn.execute("""CREATE TABLE papers (
        id TEXT PRIMARY KEY, title TEXT, year INTEGER, meta_json TEXT,
        readable INTEGER DEFAULT 1, chunk_count INTEGER DEFAULT 0)""")
    for i in range(n_papers):
        conn.execute("INSERT INTO papers (id, title, year, meta_json) VALUES (?,?,?,?)",
                     (f"REAL{i}", f"真库论文{i}", 2024, '{"authors": ["A"]}'))
    conn.commit()
    conn.close()


def test_批量接口真实降级时返回原因而不是空集合(tmp_path, monkeypatch):
    """最容易写错的一种：降级时返回 `set()` 而不是 `(None, 原因)`。

    两者在「有没有这个 id」上**完全一样**（空集合也是不命中），
    只有分开才能区分「库打不开」和「论文不在」。"""
    monkeypatch.setenv("PAPERS_DB", str(tmp_path / "nope.db"))
    found, reason = library.existing_paper_ids(["REAL0"])
    assert found is None, "降级时返回了空集合 —— 调用方会把它当成「都不在」"
    assert isinstance(reason, str) and reason


def test_批量接口正常时只返回命中的(tmp_path, monkeypatch):
    _make_db(tmp_path / "papers.db")
    monkeypatch.setenv("PAPERS_DB", str(tmp_path / "papers.db"))
    found, reason = library.existing_paper_ids(["REAL0", "REAL1", "NOPE"])
    assert reason is None
    assert found == {"REAL0", "REAL1"}, f"多召或漏召了：{found}"


def test_真实两个接口语义必须一致(tmp_path, monkeypatch):
    """`get_paper`（详情端点）与 `existing_paper_ids`（本端点）判的必须是同一件事。

    两者一个走单条 SELECT、一个走 `IN (...)`，一旦漂移，界面上就会出现
    「点进去说不在，摘录旗标说在」这种自相矛盾的状态。"""
    _make_db(tmp_path / "papers.db")
    monkeypatch.setenv("PAPERS_DB", str(tmp_path / "papers.db"))

    for pid in ("REAL0", "REAL2", "NOPE_XYZ"):
        r = library.get_paper(pid)
        by_get_paper = isinstance(r, dict) and bool(r.get("id"))
        found, reason = library.existing_paper_ids([pid])
        by_batch = reason is None and pid in (found or set())
        assert by_get_paper == by_batch, \
            f"{pid!r}：get_paper 说 {by_get_paper}，批量说 {by_batch}"


# ───────────────── ⑤b 端点到底调的是哪个库函数（2026-10-04）─────
#
# 2026-10-04 端点从 `existing_paper_ids` 改调 `paper_identities`
# （一次查询把存在性**和标题**一起带出来）。本文件原有 6 处
# monkeypatch 旧名字 —— 改接缝之后它们会**静默失效**：
# 替身挂在一个**没人再调**的函数上，判据却照样全绿。
#
# ⚠ 这与本文件 docstring 里记着的第一代元判据是同一族
#   （`return get_paper(pid) is not None` 恒为 True）。
# ⇒ 所以必须有一条判据**直接盯接缝**，而不是只盯行为。


def test_端点用的库函数必须真的被调用(client, monkeypatch):
    """**运行时打桩**盯接缝，而不是扫源码。

    ## 为什么必须是运行时（我第一版写错了）
    第一版是「取 `server.py` 源码、围绕某行切 ±3000 字符、看窗口里有没有
    `paper_identities`」—— 而调用在 `_paper_identity_map`（另一个函数）里、
    回填在端点函数里，两处相距远超 3000 ⇒ **判据当场红**，
    而产品是对的。这就是我同一笔里刚写下的那条教训
    「源码正则必须先把范围切出来」自己又犯了一次：
    切出来了，但**切错了函数**。

    ⇒ 源码扫描在这里本质不可靠：函数重排、抽出、内联都会让它变红，
      而行为一点没变。改用打桩：两个库函数都替换成「被调用就记账」，
      打一次端点，看**谁被调了**。与源码怎么排版无关。
    """
    seen = {"paper_identities": 0, "existing_paper_ids": 0}
    orig_ident = library.paper_identities
    orig_exist = library.existing_paper_ids

    def _spy_ident(pids):
        seen["paper_identities"] += 1
        return orig_ident(pids)

    def _spy_exist(pids):
        seen["existing_paper_ids"] += 1
        return orig_exist(pids)

    monkeypatch.setattr(library, "paper_identities", _spy_ident)
    monkeypatch.setattr(library, "existing_paper_ids", _spy_exist)
    client.post("/api/memory/notes", json={
        "project": "seam", "text": "x", "paper_id": EXISTING_PID})
    client.get("/api/memory/notes", params={"project": "seam"})

    assert seen["paper_identities"] >= 1, \
        "端点没调 paper_identities —— 本文件那些替身挂在一个没人调的函数上"
    # ⚠ 旧函数**也要断言没被调**：只断言「新的被调了」的话，
    #   哪天有人在中间又加回一次旧调用，**两次开库**的性能回归就溜过去了。
    assert seen["existing_paper_ids"] == 0, \
        ("端点同时调了旧函数 ⇒ 同一批 id 开了两次库。"
         "真库实测 500 个 id：identities 3.75ms / 两个都跑 4.52ms")


def test_paper_identities与get_paper语义必须一致(tmp_path, monkeypatch):
    """端点现在依赖的是 `paper_identities` ⇒ 元判据必须盯**它**。

    原来那条盯的是 `existing_paper_ids`（现在端点不再用它了）
    —— 照着不搬，那条元判据就变成**在测一个真实代码走不到的分叉**。
    """
    _make_db(tmp_path / "papers.db")
    monkeypatch.setenv("PAPERS_DB", str(tmp_path / "papers.db"))
    for pid in ("REAL0", "REAL2", "NOPE_XYZ"):
        r = library.get_paper(pid)
        by_get_paper = isinstance(r, dict) and bool(r.get("id"))
        found, reason = library.paper_identities([pid])
        by_batch = reason is None and pid in (found or {})
        assert by_get_paper == by_batch, \
            f"{pid!r}：get_paper 说 {by_get_paper}，批量说 {by_batch}"


def test_paper_identities必须带回中文标题(tmp_path, monkeypatch):
    """全局摘录列表靠标题认论文（97.6% 的论文有中文标题）。

    ⚠ 这条是 2026-10-04 真机跑出来的：列表里只显示 `paper_id` 时，
    一屏就是一列 `10.64898/2026.07.13.738284v1` ——
    **对研究者等于没说这是哪篇**。
    """
    path = tmp_path / "papers.db"
    conn = sqlite3.connect(str(path))
    conn.execute("""CREATE TABLE papers (
        id TEXT PRIMARY KEY, title TEXT, year INTEGER, meta_json TEXT,
        readable INTEGER DEFAULT 1, chunk_count INTEGER DEFAULT 0)""")
    conn.execute("INSERT INTO papers (id,title,year,meta_json) VALUES (?,?,?,?)",
                 ("ZH", "English Title", 2024,
                  '{"title_zh": "中文标题"}'))
    conn.execute("INSERT INTO papers (id,title,year,meta_json) VALUES (?,?,?,?)",
                 ("EN", "Only English", 2024, "{}"))
    conn.commit()
    conn.close()
    monkeypatch.setenv("PAPERS_DB", str(path))
    found, reason = library.paper_identities(["ZH", "EN", "NOPE"])
    assert reason is None, reason
    assert found["ZH"]["title_zh"] == "中文标题", found
    assert found["ZH"]["title"] == "English Title", found
    # ⚠ 没有中文标题的那篇**不许丢英文**：否则 20/834 篇又退化成裸 id
    assert found["EN"]["title_zh"] == "" and found["EN"]["title"] == "Only English", found
    assert "NOPE" not in found, "不存在的 id 不该出现在返回里（缺席 = 不在库里）"


def test_paper_identities遇到坏meta不许崩(tmp_path, monkeypatch):
    """`meta_json` 坏掉时标题仍要拿得到 —— 坏的是可选字段，不是整条记录。"""
    path = tmp_path / "papers.db"
    conn = sqlite3.connect(str(path))
    conn.execute("""CREATE TABLE papers (
        id TEXT PRIMARY KEY, title TEXT, year INTEGER, meta_json TEXT,
        readable INTEGER DEFAULT 1, chunk_count INTEGER DEFAULT 0)""")
    conn.execute("INSERT INTO papers (id,title,year,meta_json) VALUES (?,?,?,?)",
                 ("BAD", "Still Fine", 2024, "{not json"))
    conn.commit()
    conn.close()
    monkeypatch.setenv("PAPERS_DB", str(path))
    found, reason = library.paper_identities(["BAD"])
    assert reason is None, reason
    assert found["BAD"]["title"] == "Still Fine", found


def test_端点必须把标题给前端(client):
    """前端 `allNotesHtml` 读的是 `n.paper_title` —— 端点不给就是死字段。

    ⚠ 这一条钉的是**投递**：2026-10-04 前端已经写好了
    `esc(n.paper_title || pid)`，而端点当时**根本不返回这个键**
    ⇒ 前端永远退化成裸 id，看着「正常」但认不出论文。
    真机跑出来才发现。

    这里用**真端点 + 真响应**验，而不是扫源码：
    前端渲染的输入就是这个 JSON，键在不在直接决定它走哪一支。
    """
    client.post("/api/memory/notes", json={
        "project": "ttl", "text": "x", "paper_id": EXISTING_PID})
    n = client.get("/api/memory/notes", params={"project": "ttl"}).json()["notes"][0]
    assert "paper_title" in n, \
        "端点没给 paper_title ⇒ 前端的标题分支是死代码（界面退化成裸 id）"
    assert "paper_title_zh" in n, "中文标题也要单独给（97.6% 的论文有）"
    # 替身返回的是空标题 ⇒ 值可以为空，但**键必须在**，
    # 否则前端分不清「这篇没标题」与「后端没实现」。
    assert n["paper_title"] == "", n


def inspect_src(mod):
    import inspect
    return inspect.getsource(mod)


def test_get_paper真实形状不许漂移(tmp_path, monkeypatch):
    """`get_paper` 的**具体形状**也要钉住，不只是「和批量接口一致」。

    为什么这两条判据都要：`test_真实两个接口语义必须一致` 只断
    「get_paper 返的是 dict 且有 id」，所以把 404 改成 200 它**照样绿**
    —— 两者都变成「不是 dict」，反而"一致"了。
    ⇒ 一致性判据只在一侧漂移时有牙齿，形状判据补上另一半。
    变异 M6（404→200）就是靠这条抓住的。
    """
    _make_db(tmp_path / "papers.db", n_papers=2)
    monkeypatch.setenv("PAPERS_DB", str(tmp_path / "papers.db"))

    # ① 存在 → **裸 dict**（不是 JSONResponse，FastAPI 自己序列化）
    r_ok = library.get_paper("REAL0")
    assert isinstance(r_ok, dict), f"存在时返的是 {type(r_ok).__name__}，不是 dict"
    assert r_ok.get("id") == "REAL0"

    # ② 不存在 → 404 JSONResponse
    r_404 = library.get_paper("NOPE_XYZ")
    assert not isinstance(r_404, dict), "不存在时返了 dict"
    assert getattr(r_404, "status_code", None) == 404, \
        "不存在的 404 被改成了别的状态码"

    # ③ 库打不开 → **200** + degraded=True。status_code 是 200 这点尤其要紧：
    #    只看状态码的实现会把故障当成「找到了」。
    monkeypatch.setenv("PAPERS_DB", str(tmp_path / "nope.db"))
    r_deg = library.get_paper("REAL0")
    assert getattr(r_deg, "status_code", None) == 200, "降级信封的 status_code 不是 200"
    body = json.loads(bytes(r_deg.body).decode("utf-8"))
    assert body.get("degraded") is True
    assert body.get("paper") is None


def test_超大批量不炸SQLite变量上限(tmp_path, monkeypatch):
    """**数据量必须真的超过阈值**，否则测的是空气。

    我第一版这里放的是 1500 个 id，注释写「超过常见的 999 上限」——
    两处都错：实测本机 `SQLITE_LIMIT_VARIABLE_NUMBER = 32766`
    （sqlite 3.53.1），1500 远在阈值之下，变异 M4（去掉分批）**保持绿**。
    ⇒ 判据的数据量要和它守护的阈值同量级。
    这里放 33000（已实测 32767 个就报 too many SQL variables）。
    """
    _make_db(tmp_path / "papers.db", n_papers=5)
    monkeypatch.setenv("PAPERS_DB", str(tmp_path / "papers.db"))
    n_real = 5
    n_gone = 33000 - n_real
    ids = [f"REAL{i}" for i in range(n_real)] + [f"GONE{i}" for i in range(n_gone)]
    found, reason = library.existing_paper_ids(ids)
    assert reason is None, f"{len(ids)} 个 id 反而降级了：{reason}"
    assert found == {f"REAL{i}" for i in range(n_real)}, \
        f"{len(ids)} 个 id 命中 {len(found)} 个（分批时结果必须仍然完整）"


def test_空输入不连库(tmp_path, monkeypatch):
    """没有锚点的笔记不该为了它们去开库。"""
    monkeypatch.setenv("PAPERS_DB", str(tmp_path / "nope.db"))
    found, reason = library.existing_paper_ids([])
    assert found == set() and reason is None, "空输入不该返回「查不到」"


# ───────────────── ⑥ 既有契约不许被改坏 ─────────────────


def test_空文本仍然报错(client):
    r = client.post("/api/memory/notes", json={"project": "p", "text": "  "})
    assert r.json()["status"] == "error"


def test_默认项目是default(client):
    client.post("/api/memory/notes", json={"text": "不指定项目"})
    assert client.get("/api/memory/notes").json()["count"] == 1
