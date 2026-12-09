# -*- coding: utf-8 -*-
"""**欠账盘点**：库里还有什么问题，要看得见，而不是藏起来。

## 这个功能解决什么

⚠ 界面四件事里，第 ④ 件「**这库里还有什么问题**」一直没有落地面板。
⚠ 而这个库**确实**有一堆欠账（2026-10-20 真库 6.1 GB 实测）：

| 欠账 | 实测 | 后果 |
|---|---:|---|
| 引用未核实 | **3,752 篇**（既无 DOI 也无官方链接） | 自动核验不了出处 ⇒ 引用了也不知道对不对 |
| 正文残缺 | 碎块（<40 字符）**54,296** 块 · 无小节名 **8,693** 块 | 召回时可能把碎片当命中给用户看 |
| 向量缺口 | **129,253 块 / 10,593 篇** | 概念级检索召不回这些块（聊天那条路） |
| 空间占用 | **6.1 GB**（向量 2.5 / 正文 1.5 / FTS 索引 2.1） | 装不下更多论文 |

⚠ 这四笔**以前只有跑脚本的人知道** ⇒ 界面看起来一切正常。
⚖ 面板上原有的统计行给的是**规模**（多少篇/多少块/库多大），
⚖ 而**欠账**是另一件事：不是「有多少」，是「**哪里不完整**」。

## 钉住的八条

1. **四个欠账都要出现**，一个都不能少 —— 少一个就等于把那笔账藏起来。
2. **数字必须精确**（用夹具库逐个核对），且每个欠账都要带
   **口径**（`what` = 这是什么、`basis` = 怎么算的）。
3. ⚠ **「量不到」不许写成 0**：
   - 库里**没有** `embeddings` 表 ⇒ 向量缺口是 **None + `state:"missing"`**，
     ⛔ 不是 0（那是两件事：没有向量腿 vs 有向量腿但有缺口）；
   - 库读不到 ⇒ 整份欠账是 **None** + `degraded`，⛔ 不是全 0。
4. **代价**：全量盘点要扫 100 万块（真库实测约 **2.5 s**）⇒
   必须**缓存**，且响应里要带 `measured_at` / `cached` / `age_seconds`
   ⇒ 界面能说清「这个数是什么时候算的」。
5. **口径写在响应里**（`basis`）⇒ 前端不许自己编一套说法。
6. **补救命令必须真存在**（`scripts/backfill_embeddings`）⇒ 不给空头支票。
7. **路由顺序**：`/api/papers/debts` 必须注册在 `/api/papers/{paper_id:path}` **前面**
   —— 否则会被贪婪匹配吃掉（本项目已经吃过一次「端点写好了界面到不了」的亏）。
8. **降级不许崩**：库不存在也要 200 + `status`（与 `/api/papers/stats` 同一口径）。

## 变异清单（`.runtime/mut_papers_debts.py`）
M1 把 `refs_only` 那类「缺失当 0」的写法套进来   → 判红（缺表时报 0 而不是 missing）
M2 缓存永远不命中                            → 判红（每次都重算 ⇒ 代价失控）
M3 删掉 `basis`                              → 判红（口径不可复核）
M4 路由注册顺序调换                          → 判红（端点被 `{paper_id}` 吃掉）
M5 少报一个欠账                              → 判红（那笔账被藏起来）
"""
import json
import sqlite3
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.backend import library  # noqa: E402

#: 夹具论文的 meta：
#:   q1 有 DOI          ⇒ 可核验
#:   q2 有 url_official ⇒ 可核验
#:   q3 两样都没有      ⇒ **引用未核实**
#:   q4 两样都没有      ⇒ **引用未核实**
META = {
    "q1": {"doi": "10.1000/q1", "categories": {"task": ["rl_agents"]}},
    "q2": {"url_official": "https://example.org/q2",
           "categories": {"task": ["rl_agents"]}},
    "q3": {"categories": {"task": ["rl_agents"]}},
    "q4": {"categories": {"task": ["rl_agents"]}},
}

#: 每篇的块：`(seq, section, text)`
#:   q1：1 个正常块 + 1 个有向量的块 ⇒ 无缺口
#:   q2：2 个块，都**没有**向量 ⇒ 2 块缺口
#:   q3：1 个**碎块**（<40 字符）+ 1 个无小节名的块
#:   q4：1 个空块 + 1 个正常块
CHUNKS = {
    "q1": [
        (0, "1. Introduction",
         "This paper studies multi agent systems and reports the full protocol."),
        (1, "2. Method",
         "The multi agent objective is stated explicitly below with the notation."),
    ],
    "q2": [
        (0, "1. Introduction",
         "Another paper about multi agent coordination with a reasonably long body."),
        (1, "2. Method",
         "We evaluate the multi agent policy on a fixed set of benchmark tasks."),
    ],
    "q3": [
        (0, "2. Related Work", "4.2 Related Work"),
        (1, None, "A block with no section name at all but long enough text."),
    ],
    "q4": [
        (0, "1. Introduction", "   "),
        (1, "3. Experiments",
         "Each agent is evaluated separately on the benchmark suite today."),
    ],
}

#: 有向量的块（chunk_id 从 1 开始，与插入顺序一致）：q1 的两块有向量，其余没有
VECTORIZED = [1, 2]


def _make_db(path, with_embeddings=True):
    c = sqlite3.connect(str(path))
    c.executescript(
        "CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT, abstract TEXT, "
        "year INTEGER, url TEXT, source TEXT, meta_json TEXT, added_at REAL);"
        "CREATE TABLE chunks (id INTEGER PRIMARY KEY, paper_id TEXT, seq INTEGER, "
        "text TEXT, section TEXT, tokens INTEGER);"
        "CREATE TABLE extra_notes (id INTEGER PRIMARY KEY, note TEXT);"
    )
    if with_embeddings:
        c.execute("CREATE TABLE embeddings (chunk_id INTEGER, dim INTEGER, "
                  "vector BLOB, model TEXT)")
    # ⚠⚠ `extra_notes` 存在的唯一理由：让**「其它」这一组非零**。
    #   没有它，夹具库里每个对象都落在已知分组里 ⇒「其它」恒为 0 字节
    #   ⇒「归不到的一律进其它，不许丢」这条判据**恒真、没有牙齿**
    #   （实测踩到：变异「把其它的字节数改成 0」在夹具下判据死活不红）。
    for i in range(20):
        c.execute("INSERT INTO extra_notes VALUES (?, ?)",
                  (i, "note %d " % i * 40))
    for i, pid in enumerate(sorted(META)):
        c.execute("INSERT INTO papers VALUES (?,?,?,?,?,?,?,?)",
                  (pid, "论文 %s" % pid, "摘要", 2025, "u", "arxiv",
                   json.dumps(META[pid], ensure_ascii=False), float(10 - i)))
        for seq, section, text in CHUNKS[pid]:
            cur = c.execute(
                "INSERT INTO chunks (paper_id, seq, text, section, tokens)"
                " VALUES (?,?,?,?,?)", (pid, seq, text, section, len(text) // 4))
            if with_embeddings and cur.lastrowid in VECTORIZED:
                c.execute("INSERT INTO embeddings VALUES (?,?,?,?)",
                          (cur.lastrowid, 4, b"\x00" * 16, "bge-m3"))
    c.commit()
    c.close()


@pytest.fixture()
def db(tmp_path, monkeypatch):
    p = tmp_path / "papers.db"
    _make_db(p)
    monkeypatch.setenv("PAPERS_DB", str(p))
    library._reset_debt_cache()
    yield p
    library._reset_debt_cache()


@pytest.fixture()
def db_no_embeddings(tmp_path, monkeypatch):
    p = tmp_path / "noemb.db"
    _make_db(p, with_embeddings=False)
    monkeypatch.setenv("PAPERS_DB", str(p))
    library._reset_debt_cache()
    yield p
    library._reset_debt_cache()


#: NUL 开头的那条块：抽取器给公式区加的 `\x00` 标记 + 真实正文
#: ⚠ SQLite 的 `length()` 遇 NUL 即停 ⇒ 这条块的 `length(text)` 是 **0**，
#:   而 `trim(text)` 非空、`cast(text as blob)` 约 200 字节。
NUL_TEXT = "\x00" + ("z(k) - mu(s, a) 2 , (21) where sigma(s, a) is the "
                      "uncertainty of the return distribution. " * 4)


@pytest.fixture()
def db_nul(tmp_path, monkeypatch):
    """一个只含三块的库：**NUL 开头的整块** + 空白块 + 真碎块。"""
    p = tmp_path / "nul.db"
    c = sqlite3.connect(str(p))
    c.executescript(
        "CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT, abstract TEXT, "
        "year INTEGER, url TEXT, source TEXT, meta_json TEXT, added_at REAL);"
        "CREATE TABLE chunks (id INTEGER PRIMARY KEY, paper_id TEXT, seq INTEGER, "
        "text TEXT, section TEXT, tokens INTEGER);"
        "CREATE TABLE embeddings (chunk_id INTEGER, dim INTEGER, vector BLOB, model TEXT);"
    )
    c.execute("INSERT INTO papers VALUES ('n1','T','A',2025,'u','arxiv','{}',1.0)")
    c.execute("INSERT INTO chunks VALUES (1,'n1',0,?,'1. Sec',50)", (NUL_TEXT,))
    c.execute("INSERT INTO chunks VALUES (2,'n1',1,'   ','1. Sec',1)")
    c.execute("INSERT INTO chunks VALUES (3,'n1',2,'4.2 Related Work','1. Sec',4)")
    c.commit()
    c.close()
    monkeypatch.setenv("PAPERS_DB", str(p))
    library._reset_debt_cache()
    yield p
    library._reset_debt_cache()


def _payload(monkeypatch, db_path):
    from fastapi.testclient import TestClient
    from fastapi import FastAPI
    app = FastAPI()
    library.register_library_routes(app, db_path_override=str(db_path))
    client = TestClient(app)
    r = client.get("/api/papers/debts")
    assert r.status_code == 200, r.text
    return r.json()


# ── 1. 端点存在且形状对 ─────────────────────────────────────────────
def test_端点返回四笔欠账(db, monkeypatch):
    d = _payload(monkeypatch, db)
    assert d.get("status") == "ok", d
    assert d.get("degraded") is False, d
    debts = d.get("debts")
    assert isinstance(debts, dict), d
    for key in ("citations_unverified", "body_incomplete", "vector_gap", "space"):
        assert key in debts, "少了「%s」这一笔欠账 —— 少一笔就等于把它藏起来" % key
        item = debts[key]
        for field in ("label", "what", "basis"):
            assert item.get(field), "「%s」缺 %s（口径不可复核）" % (key, field)


# ── 2. 数字必须精确 ────────────────────────────────────────────────
def test_引用未核实的篇数算准(db, monkeypatch):
    d = _payload(monkeypatch, db)
    item = d["debts"]["citations_unverified"]
    # q3 / q4 两篇既无 DOI 也无官方链接
    assert item["papers"] == 2, item
    assert item["of_papers"] == 4, item


def test_正文残缺按块算准(db, monkeypatch):
    d = _payload(monkeypatch, db)
    item = d["debts"]["body_incomplete"]
    # q3 有一个碎块（"4.2 Related Work" 15 字符）与一个无小节名的块；
    # q4 有一个空块（"   " trim 后为空）
    assert item["short_blocks"] == 1, item
    assert item["empty_blocks"] == 1, item
    assert item["no_section_blocks"] == 1, item
    assert item["of_blocks"] == 8, item


def test_碎块与空块互斥(db, monkeypatch):
    """⚠ 空白块**只**算空块，不能同时算碎块（两笔账重叠 ⇒ 界面自相矛盾）。"""
    d = _payload(monkeypatch, db)
    item = d["debts"]["body_incomplete"]
    # 夹具里 q4 有一个 "   "（长度 3、trim 后为空）
    assert item["empty_blocks"] == 1, item
    # 碎块只有 q3 那个 "4.2 Related Work" ⇒ 空白块**没有**被算进去
    assert item["short_blocks"] == 1, item


def test_NUL开头的整块不算短块(db_nul, monkeypatch):
    """⚠⚠ 回归：**SQLite 的 `length()` 遇 NUL 字节即停**。

    文档原话：length(X) 返回 "the number of characters in X **prior to the
    first NUL character**"。⇒ 抽取器给公式区块加的 `\\x00` 标记会让
    `length(text)` 读成 **0**，而 `trim()` 看到的仍是非空串。

    后果（实测，真库 6.1 GB）：
      · 口径写成 `trim(...) <> '' AND length(text) < 40`
        ⇒ **407 个整块正文**（每块约 1.7 KB）被错算成「碎块」
        ⇒ 碎块数从正确的 54,296 虚增到 54,703。
      · 这不是小数点问题：**用户会以为库里多了 407 段碎片**，
        而那些其实是正常的公式区正文。

    ⇒ 口径必须是三个子句：`length(text) > 0`（排除 NUL 开头）
      且 `length(text) < 40` 且 `trim(...) <> ''`。
    """
    d = _payload(monkeypatch, db_nul)
    item = d["debts"]["body_incomplete"]
    # 夹具：n1 = NUL 开头 + 200 字正文（整块）、n2 = 空白、n3 = 真碎块
    assert item["of_blocks"] == 3, item
    assert item["short_blocks"] == 1, ("NUL 开头的整块被算成短块了吗？" , item)
    assert item["empty_blocks"] == 1, item


def test_向量缺口按块与篇算准(db, monkeypatch):
    d = _payload(monkeypatch, db)
    item = d["debts"]["vector_gap"]
    # 8 块里只有 q1 的 2 块有向量 ⇒ 6 块缺；q2/q3/q4 都有缺口 ⇒ 3 篇
    assert item["blocks"] == 6, item
    assert item["papers"] == 3, item
    assert item["of_blocks"] == 8, item


def test_空间占用带得出各部分(db, monkeypatch):
    d = _payload(monkeypatch, db)
    item = d["debts"]["space"]
    assert item["total_bytes"] > 0, item
    parts = item.get("parts")
    assert isinstance(parts, list) and parts, item
    names = [p["name"] for p in parts]
    assert "chunks" in names, item
    total = sum(int(p["bytes"]) for p in parts)
    assert total <= item["total_bytes"], item


def test_空间分组加起来等于各部分之和(db, monkeypatch):
    """分组是给人看的那一层 ⇒ 它**不能**把任何对象弄丢。"""
    d = _payload(monkeypatch, db)
    item = d["debts"]["space"]
    groups = item.get("groups")
    assert isinstance(groups, list) and groups, item
    grouped = sum(int(g["bytes"]) for g in groups)
    parts_total = sum(int(p["bytes"]) for p in item["parts"])
    assert grouped == parts_total, (
        "分组之和 %d ≠ 各对象之和 %d ⇒ 有对象被悄悄丢掉了" % (grouped, parts_total))
    labels = [g["label"] for g in groups]
    assert "其它" in labels, (
        "归不到任何一类的必须进「其它」，不许丢掉：%s" % labels)


# ── 2b. 空间那一笔账必须报**库族实占**（2026-10-23 加）──────────────
#
# ⚠⚠ 为什么加这一层：
#   原来「空间占用」只报 `total_bytes`（**主库文件**大小）
#   ⇒ 而同目录下的历史快照（本机真库实测 **26.00 GiB / 11 份**）**一个字都没报**
#   ⇒ ⇒ 真实占用被**少报 7.06 倍** ⇒ ⇒ 那正是目标说的
#   「空间占用这些欠账要看得见，而不是藏起来」被违反的那一处。
#
# ⚖ 口径住在 `core/snapshots.py`（**仓里唯一一份**）⇒ 面板 / CLI / 迁移脚本同一份。


@pytest.fixture()
def db_with_snapshots(db, tmp_path):
    """夹具库旁边放**三份**历史快照（新的在前 ⇒ mtime 可控）。"""
    import os
    import time
    snaps = []
    for name, age in (("papers.db.pre-a", 3), ("papers.db.pre-b", 2), ("papers.db.pre-c", 1)):
        p = tmp_path / name
        p.write_bytes(b"s" * 2048)
        t = time.time() - age * 86400
        os.utime(p, (t, t))
        snaps.append(p)
    return db


def test_空间那笔账报的是库族实占_不只是主库文件(db_with_snapshots, monkeypatch):
    d = _payload(monkeypatch, db_with_snapshots)
    item = d["debts"]["space"]
    assert item["footprint_bytes"] > item["total_bytes"], (
        "实占必须大于主库文件大小（快照同样在占磁盘）：%s" % item)
    assert item["footprint_bytes"] == item["live_bytes"] + item["snapshot_bytes"], item


def test_快照清单与可回收量对得上(db_with_snapshots, monkeypatch):
    d = _payload(monkeypatch, db_with_snapshots)
    item = d["debts"]["space"]
    snaps = item.get("snapshots")
    assert isinstance(snaps, list) and len(snaps) == 3, item
    assert item["reclaimable_bytes"] == sum(
        int(s["bytes"]) for s in snaps if s["reclaimable"]), item
    # ⚖ 保留 2 份 ⇒ 3 份里**恰好 1 份**可回收
    assert sum(1 for s in snaps if s["reclaimable"]) == 1, item
    assert item["keep_snapshots"] == 2, item


def test_没有快照时实占等于活库(db, monkeypatch):
    d = _payload(monkeypatch, db)
    item = d["debts"]["space"]
    assert item["snapshots"] == [], item
    assert item["reclaimable_bytes"] == 0, item
    assert item["footprint_bytes"] == item["live_bytes"], item


def test_空间那笔账的补救命令真存在(db, monkeypatch):
    """补救命令必须**真能跑**（本文件已有一条同款规矩）。"""
    d = _payload(monkeypatch, db)
    remedy = str(d["debts"]["space"].get("remedy") or "")
    assert "core.snapshots" in remedy, remedy
    import subprocess
    import sys
    from pathlib import Path as _P
    root = _P(__file__).resolve().parents[3]
    out = subprocess.run(
        [sys.executable, "-m", "core.snapshots", "--db", str(db), "--keep", "2"],
        cwd=str(root), capture_output=True, text=True, timeout=120)
    assert out.returncode in (0, 1), out.stderr[-2000:]
    assert "论文库族占用" in out.stdout, out.stdout[-2000:]


# ── 3. 「量不到」不许写成 0 ─────────────────────────────────────────
def test_缺embeddings表时报missing而不是0(db_no_embeddings, monkeypatch):
    d = _payload(monkeypatch, db_no_embeddings)
    item = d["debts"]["vector_gap"]
    assert item.get("state") == "missing", (
        "库里没有 embeddings 表 ⇒ 向量缺口是**量不到**，不是 0：%s" % item)
    assert item.get("blocks") is None, item
    assert item.get("papers") is None, item


def test_库读不到时整份欠账是None(db_no_embeddings, monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from fastapi import FastAPI
    app = FastAPI()
    missing = tmp_path / "nope.db"
    library.register_library_routes(app, db_path_override=str(missing))
    library._reset_debt_cache()
    client = TestClient(app)
    r = client.get("/api/papers/debts")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d.get("degraded") is True, d
    assert d.get("debts") is None, (
        "库读不到 ⇒ 欠账是**量不到**（None），不是全 0：%s" % d)


# ── 4. 缓存与「算于何时」 ───────────────────────────────────────────
def test_第二次调用走缓存且带measured_at(db, monkeypatch):
    from fastapi.testclient import TestClient
    from fastapi import FastAPI
    app = FastAPI()
    library.register_library_routes(app, db_path_override=str(db))
    library._reset_debt_cache()
    client = TestClient(app)
    first = client.get("/api/papers/debts").json()
    second = client.get("/api/papers/debts").json()
    assert first.get("measured_at"), first
    assert second.get("cached") is True, (
        "第二次调用应当走缓存（真库全量盘点约 2.5 s）：%s" % second)
    assert second.get("measured_at") == first.get("measured_at"), (
        "缓存命中时 measured_at 必须还是上一次算的时间：%s vs %s"
        % (second.get("measured_at"), first.get("measured_at")))
    assert isinstance(second.get("age_seconds"), (int, float)), second


def test_缓存可被清掉(db, monkeypatch):
    from fastapi.testclient import TestClient
    from fastapi import FastAPI
    app = FastAPI()
    library.register_library_routes(app, db_path_override=str(db))
    library._reset_debt_cache()
    client = TestClient(app)
    client.get("/api/papers/debts")
    library._reset_debt_cache()
    again = client.get("/api/papers/debts").json()
    assert again.get("cached") is False, again


# ── 5. 补救命令必须真存在 ───────────────────────────────────────────
def test_补救命令指向真存在的脚本(db, monkeypatch):
    d = _payload(monkeypatch, db)
    item = d["debts"]["vector_gap"]
    remedy = item.get("remedy")
    assert remedy, "向量缺口给了可执行的下一步吗"
    # 命令里提到的脚本必须在仓库里真的存在
    import re as _re
    names = _re.findall(r"scripts[./]([A-Za-z0-9_]+(?:[./][A-Za-z0-9_]+)*)", remedy)
    assert names, "补救命令里没解析出脚本名：%s" % remedy
    for name in names:
        rel = name.replace(".", "/")
        assert (ROOT / "scripts" / (rel if rel.endswith(".py") else rel + ".py")).exists(), (
            "补救命令提到的脚本不存在：scripts/%s" % rel)


# ── 6. 路由顺序：不能被 {paper_id} 吃掉 ────────────────────────────
def test_路由不被paper_id吃掉(db, monkeypatch):
    from fastapi.testclient import TestClient
    from fastapi import FastAPI
    app = FastAPI()
    library.register_library_routes(app, db_path_override=str(db))
    client = TestClient(app)
    r = client.get("/api/papers/debts")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d.get("status") == "ok", (
        "端点被 `/api/papers/{{paper_id}}` 吃掉了（注册顺序反了）：%s" % d)


# ── 7. 代价：不许每次都重算 ─────────────────────────────────────────
def test_盘点代价不会随调用次数线性涨(db, monkeypatch):
    from fastapi.testclient import TestClient
    from fastapi import FastAPI
    app = FastAPI()
    library.register_library_routes(app, db_path_override=str(db))
    library._reset_debt_cache()
    client = TestClient(app)
    t0 = time.perf_counter()
    for _ in range(5):
        client.get("/api/papers/debts")
    per_call = (time.perf_counter() - t0) / 5
    assert per_call < 0.5, (
        "5 次调用平均每次 %.3f s ⇒ 缓存没生效（真库上这是 2.5 s/次）" % per_call)


def test_并发等锁后age_seconds不为负数(db, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event, local
    from types import SimpleNamespace

    writer_in_payload = Event()
    reader_waiting = Event()
    release_writer = Event()
    reader = local()
    reader_times = []
    now = 1000.0
    real_lock = library._debt_cache["lock"]
    real_payload = library._debts_payload

    def fake_time():
        if getattr(reader, "active", False):
            reader_times.append(now)
        return now

    class ObservedLock:
        def __enter__(self):
            nonlocal now
            if getattr(reader, "active", False):
                assert real_lock.locked(), "读线程应当遇到已持有的锁"
                reader_waiting.set()
                real_lock.acquire()
                now = 1005.5
            else:
                real_lock.acquire()

        def __exit__(self, *exc):
            real_lock.release()

    def paused_payload(*args, **kwargs):
        writer_in_payload.set()
        assert release_writer.wait(timeout=5)
        return real_payload(*args, **kwargs)

    def read_debts():
        reader.active = True
        return library.debts()

    monkeypatch.setattr(library, "time", SimpleNamespace(time=fake_time))
    monkeypatch.setitem(library._debt_cache, "lock", ObservedLock())
    monkeypatch.setattr(library, "_debts_payload", paused_payload)

    with ThreadPoolExecutor(max_workers=2) as pool:
        writer = pool.submit(library.debts)
        try:
            assert writer_in_payload.wait(timeout=5)
            now = 1001.0
            waiter = pool.submit(read_debts)
            assert reader_waiting.wait(timeout=5)
            now = 1005.0
        finally:
            release_writer.set()
        first = writer.result(timeout=5)
        second = waiter.result(timeout=5)

    assert first["cached"] is False
    assert first["library"]["papers"] == 4
    assert library._debt_cache["payloads"][str(db)][1] == 1005.0
    assert second["cached"] is True
    assert second["age_seconds"] == 0
    assert reader_times == [1001.0, 1005.5]


def test_delete_paper显式清理embeddings并失效debts缓存(db):
    from contextlib import closing

    first = library.debts()
    assert first["library"]["papers"] == 4
    assert first["library"]["vectors"] == 2
    assert str(db) in library._debt_cache["payloads"]

    result = library.delete_paper("q1")
    assert result["status"] == "ok"
    assert result["deleted"] is True
    with closing(sqlite3.connect(str(db))) as conn:
        assert conn.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM chunks WHERE paper_id = 'q1'"
        ).fetchone()[0] == 0
    assert str(db) not in library._debt_cache["payloads"]

    second = library.debts()
    assert second["cached"] is False
    assert second["library"]["papers"] == 3
    assert second["library"]["vectors"] == 0


def test_delete_paper设置60s_busy_timeout(db, monkeypatch):
    import re

    statements = []
    real_connect = sqlite3.connect

    def connect_with_trace(path, *args, **kwargs):
        assert Path(path) == db
        conn = real_connect(path, *args, **kwargs)
        conn.set_trace_callback(statements.append)
        return conn

    monkeypatch.setattr(library.sqlite3, "connect", connect_with_trace)
    assert library.delete_paper("q2")["deleted"] is True
    busy_timeout = re.compile(r"\s*PRAGMA\s+busy_timeout\s*=\s*(\d+)\s*;?\s*", re.I)
    assert any(
        int(match[1]) >= 60000
        for sql in statements
        if (match := busy_timeout.fullmatch(sql))
    ), statements


def test_doctor与debts在编号参考文献小节口径一致(tmp_path, monkeypatch):
    from contextlib import closing

    from db import connect
    from db.indexer import paper_schema
    from scripts.papers.doctor_papers import _db_stats

    path = tmp_path / "parity.db"
    with closing(connect(str(path))) as conn:
        paper_schema.insert_paper(conn, {"id": "p1", "title": "Section parity"})
        sections = (
            "9. References",
            "23 References",
            "References 635",
            "VII. Bibliography",
            "4 Reference Architecture",
            "1. Introduction",
            "References",
        )
        for seq, section in enumerate(sections):
            chunk_id = paper_schema.insert_chunk(
                conn, "p1", seq, f"Body text for section {section} in the parity fixture.", section
            )
            if section == "References":
                paper_schema.insert_embedding(conn, chunk_id, b"\x00" * 16, 4, "test")
        conn.commit()

    monkeypatch.setenv("PAPERS_DB", str(path))
    library._reset_debt_cache()
    try:
        stats = _db_stats(path)
        gap = library.debts()["debts"]["vector_gap"]
        assert stats["non_semantic_without_vector"] == gap["unfillable_blocks"] == 4
        assert (
            stats["chunks_without_vector"] - stats["non_semantic_without_vector"]
            == gap["fillable_blocks"] == 2
        )
        assert stats["non_semantic_chunks"] == 5
    finally:
        library._reset_debt_cache()
