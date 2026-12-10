"""守卫：拉取进度**跨重启**不许说「还没有拉取过」。

## 缺陷（2026-10-21 实测到的界面假话）

`app/backend/arxiv_pull_api.py` 里 `JOB` 是**模块级单例**，
一次拉取的状态全在**进程内存**里：

    JOB = _PullState()          # 进程内唯一
    JOB.reset(subscription)      # 只改内存

⇒ 应用一重启（关机、崩溃、`launchd` 重载、换天重启），
  `GET /api/arxiv/pull/status` 就回到 `{"status": "idle", ...}`；
  而前端 `papers.js` 的 `pullDoneText` 对 `idle` **一律**说：

    「还没有拉取过。填一个订阅名，然后点「开始拉取」。」

⇒ **明明昨天入库了 20 篇，重启后界面说「从来没有拉取过」。**

⚠ 这是本项目的老毛病：**「读不到」被说成「没有」**。
  同一个面板的**扫描结果**是**读磁盘**的（`daily_papers.load_result()`，
  落盘在 `data_root()/…`），重启后照样在
  ⇒ **同一个面板里两个状态源：一个读磁盘、一个只活在内存**，
  后者重启后变成谎话（账本 `docs/knowledge/ledger.md` §1.4 记为 D3）。

## ⚠⚠ 本文件钉的**第二个**东西：一个文件，一个真相

`memory_store/arxiv_pull_state.json` **早就在**，写它的是**夜间任务**
`scripts/papers/arxiv_pull.py`，而读它的消费方有**三个**：

    · scripts/papers/arxiv_pull.py::_due_verdict      （**调度该不该跑**）
    · scripts/papers/install_arxiv_pull.py::cmd_status （装 launchd 前的唯一入口）
    · scripts/papers/doctor_papers.py::_pull_state_health（**日更有没有在跑**）

⇒ 面板**也写这一个文件**（而不是另立一个同名文件 ⇒ 两个写入方 ⇒ 真相分叉），
  按**同一套键**、**读-改-写合并**写 ⇒ 那三个消费方一行都不用改。

⚠⚠ **合并而不是覆盖**：夜间任务靠 `served_labels`（轮转游标）与
  `last_ok_at`（漏跑检测的时钟）⇒ 整体覆盖会把它们抹掉 ⇒ 漏跑检测当场失灵。

⚠⚠ **状态必须绑定到具体那个库**（2026-10-07 踩死过）：拿副本库跑一次
  却把状态写进真库 ⇒ `--if-due` 会让真夜间任务整整 20 小时不拉任何东西
  ⇒ 面板**只往默认库对应的那个状态文件**写。

## 本文件钉的事

1. **终态一定落盘** —— 跑完（done / error）都写一份
2. **重启后仍能报出上次拉取** —— 模拟「进程没了、文件还在」
3. **`idle` 的语义不许变** —— `idle` = **当前没有任务在跑**，
   不是「从来没有拉取过」；后者只能由「落盘记录不存在」支撑
4. **落盘文件坏了不许谎报「从未拉过」** —— 要说「读不出来」
5. **写盘失败不许连累拉取**（降级优先）—— 拉取结果照样报出来
6. **写入是合并** —— 夜间任务的游标与时钟不许被抹掉
7. **非默认库不许写共享状态文件** —— 不许污染真库的漏跑检测

## 跑法
    .venv/bin/python -B -m pytest tests/app/test_arxiv_pull_state_truth.py -q
"""
import ast
import inspect
import json
import sqlite3
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture()
def api(tmp_path, monkeypatch):
    """每个用例一份干净的模块状态 + 一份独立的落盘位置。

    ⚠ **只打桩 `data_root`（今天就存在的那一个）**，不要打桩
      `state_path` —— 后者还不存在，一打桩整个 fixture 就炸，
      于是**所有**用例变成 `error` 而不是 `failed`，
      而 `-q` 的汇总行分不出这两种（CLAUDE.md 记过同族事故：
      「module 级 fixture 挂掉会让整模块用例集体变成 error」）。
      ⇒ 让红落在**断言**上，而不是落在 fixture 上。
    """
    import importlib
    m = importlib.import_module("app.backend.arxiv_pull_api")
    m.JOB.__init__()                       # 每条用例从干净状态开始
    monkeypatch.setattr(m, "data_root", lambda: tmp_path)
    return m


def _status(api):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    app = FastAPI()
    api.register_arxiv_pull_routes(app)
    return TestClient(app).get("/api/arxiv/pull/status").json()


def _default_db(api, tmp_path, monkeypatch):
    """使用与工作台相同的配置指定隔离数据库。"""
    db_file = tmp_path / "papers.db"
    con = sqlite3.connect(str(db_file))
    con.execute("CREATE TABLE papers (id TEXT PRIMARY KEY, added_at TEXT)")
    con.execute("CREATE TABLE chunks (paper_id TEXT, seq INT, text TEXT)")
    con.commit()
    con.close()
    monkeypatch.setenv("PAPERS_DB", str(db_file))
    return db_file


# ══════════════════════════════════════════════════════════
# 1. 终态落盘
# ══════════════════════════════════════════════════════════

def test_落盘位置跟着data_root_不写死在仓库里(api):
    """⚠ 写死 `memory_store/…` 的话，打包版会写进 .app 里（升级即丢），
    换机器也不跟着走 —— 与 `scripts/papers/arxiv_pull.py::_state_path` 同一处解析。

    ⚠ **只扫代码**：注释里提到 `memory_store/` 是在解释「为什么不能写死」，
      那正是本文件 docstring 记过的那类坑（拿注释当代码 ⇒ 自己判红）。
      ⇒ 用 `ast.unparse` 把注释与 docstring 一起剥掉再查。
    """
    code = ast.unparse(ast.parse(inspect.getsource(api)))
    assert "data_root()" in code, "落盘位置没有走 data_root()"
    assert "memory_store/" not in code, "写死了仓库内路径"


def test_用的是既有那个状态文件的名字(api):
    """⚠⚠ **一个文件，一个真相**。

    `memory_store/arxiv_pull_state.json` 是**夜间任务**（`scripts/papers/arxiv_pull.py`）
    写的那一个，而它有**三个**读它的消费方
    （`_due_verdict` / `cmd_status` / `_pull_state_health`）⇒
    面板若另写一个同名但形状不同的文件 ⇒ 真相分叉。

    ⇒ 名字必须一模一样，且**落在同一处解析**。
    """
    from core import paths as paths_mod
    # ① 同一个**文件名**
    assert api.state_path().name == "arxiv_pull_state.json"
    # ② 落在 `data_root()` 下（⛔ 不是仓库内的相对路径）
    assert api.state_path() == Path(api.data_root()) / "arxiv_pull_state.json"
    # ③ `data_path()` 与 `data_root()` 解析到**同一处**
    #   （既有写入方用 `data_path("arxiv_pull_state.json")`，
    #     `doctor_papers` 用 `data_root() / "arxiv_pull_state.json"` ⇒ 两者必须相等）
    assert paths_mod.data_path("arxiv_pull_state.json") == \
        paths_mod.data_root() / "arxiv_pull_state.json"
    # ④ 既有写入方用的也是这个名字
    src = (ROOT / "scripts" / "papers" / "arxiv_pull.py").read_text(encoding="utf-8")
    assert '"arxiv_pull_state.json"' in src, \
        "既有的写入方改名了？那面板这一侧必须跟着改"


def test_存进去能原样读回来(api):
    rec = {"last_result": "ok", "last_new": 2, "last_errors": [],
           "last_run": 1000.0, "db": "/x/papers.db"}
    assert api.save_state(rec) is True
    got, state, reason = api.load_state()
    assert state == "ok", f"读回来的状态不对：{state}"
    assert not reason, f"读成功了却带原因：{reason}"
    assert got["last_new"] == 2
    assert got["last_result"] == "ok"


def test_写入是合并而不是覆盖(api):
    """⚠⚠ **夜间任务的游标与时钟不许被面板那一写抹掉。**

    `served_labels` = 轮转游标（`queries_from_library` 靠它避免饿死方向），
    `last_ok_at` = 漏跑检测的时钟（`doctor_papers._pull_state_health` 靠它报警）。
    面板整体覆盖 ⇒ 这两样当场失灵 ⇒ 而它们失效时**没有任何报错**。
    """
    api.save_state({
        "last_result": "ok", "last_new": 36, "last_errors": [],
        "last_ok_at": "2026-10-19 02:39:00", "last_ok": 1760000000.0,
        "served_labels": ["a", "b"], "db": "/x/papers.db",
        "last_fulltext": {"attempted": 36, "downloaded": 36},
    })
    api.save_state({"last_result": "failed", "last_new": 0,
                    "last_errors": ["限流"], "last_run": 1760900000.0})

    st, state, _ = api.load_state()
    assert state == "ok"
    assert st["served_labels"] == ["a", "b"], "轮转游标被抹掉了"
    assert st["last_ok_at"] == "2026-10-19 02:39:00", "漏跑检测的时钟被抹掉了"
    assert st["last_fulltext"] == {"attempted": 36, "downloaded": 36}, \
        "夜间任务的全文腿观测被覆盖了"
    assert st["last_result"] == "failed", "面板那一轮的结果没写进去"


def test_跑完之后终态一定落盘(api, tmp_path, monkeypatch):
    """⚠ 端到端：`_run` 真的跑一遍（网络与真库都打桩），
    跑完磁盘上必须有一份记录。

    这条是「界面跨重启还能说真话」的**唯一**依据 ——
    只测 `save_state` 的话，忘了在 `_run` 里调它照样全绿。"""
    import db
    import db.arxiv_pull as ap

    class FakeConn:
        def execute(self, *a, **k):
            raise sqlite3.OperationalError("打桩：没有真库")

        def close(self):
            pass

    monkeypatch.setattr(db, "connect", lambda *a, **k: FakeConn())
    monkeypatch.setattr(ap, "run_pull", lambda *a, **k: {
        "ok": True,
        "ingest": {"papers": 2, "ids": ["2501.00001", "2501.00002"]},
        "fulltext": {"attempted": 3, "downloaded": 1},
        "errors": [],
    })
    db_file = _default_db(api, tmp_path, monkeypatch)

    api._run([{"name": "smoke"}], fulltext_limit=None, embed=False,
             db_path=str(db_file))

    p = api.state_path()
    assert p.is_file(), f"跑完了但没有落盘：{p}"
    data = json.loads(p.read_text(encoding="utf-8"))
    assert data["last_new"] == 2, data
    assert data["last_result"] == "ok", data
    assert data["last_source"] == "gui", data
    assert data["db"] == str(db_file), data


def test_负控_跑失败也要落盘(api, tmp_path, monkeypatch):
    """失败的那次**也是一次拉取** ⇒ 界面上要能看到「上次拉取失败了」，
    而不是回到「还没有拉取过」。"""
    import db
    import db.arxiv_pull as ap

    class FakeConn:
        def execute(self, *a, **k):
            raise sqlite3.OperationalError("打桩")

        def close(self):
            pass

    monkeypatch.setattr(db, "connect", lambda *a, **k: FakeConn())

    def boom(*a, **k):
        raise RuntimeError("检索全线失败")

    monkeypatch.setattr(ap, "run_pull", boom)
    db_file = _default_db(api, tmp_path, monkeypatch)

    api._run([{"name": "smoke"}], fulltext_limit=None, embed=False,
             db_path=str(db_file))

    data = json.loads(api.state_path().read_text(encoding="utf-8"))
    assert data["last_result"] == "failed", data
    assert data["last_errors"], "失败原因没记下来：%r" % (data,)
    # ⚠⚠ **失败不许推进「上次成功」的时钟**（2026-10-14 的纪律）：
    #   推进了 ⇒ `doctor_papers._pull_state_health` 的漏跑检测当场失灵。
    assert "last_ok_at" not in data, \
        "失败的运行把「上次成功」刷成了「刚刚成功过」：%r" % (data,)


def test_非默认库不许写共享状态文件(api, tmp_path, monkeypatch):
    """⚠⚠ 2026-10-07 踩死过的那条纪律的延续。

    拿副本库跑一次却把状态写进真库 ⇒ `--if-due` 只认 `db` 相符的那条
    ⇒ 真库的漏跑检测/调度当场失灵。
    """
    _default_db(api, tmp_path, monkeypatch)     # 默认库 = tmp/papers.db
    api.JOB.db_path = str(tmp_path / "copy.db")  # 这一轮跑在副本上
    api.JOB.ingested = 5
    api.JOB.status = "done"
    assert api._persist_state() is False
    assert not api.state_path().exists(), \
        "往共享状态文件里写了副本库的记录"


# ══════════════════════════════════════════════════════════
# 2. 重启后仍能报出上次拉取
# ══════════════════════════════════════════════════════════

def test_重启后仍然报得出上次拉取(api):
    """⚠ 本文件的核心那条。

    「重启」= 进程内的 JOB 归零，落盘文件还在。
    """
    api.save_state({
        "last_result": "ok", "last_new": 2, "last_errors": [],
        "last_run": 1000.0, "db": "/x/papers.db",
        "last_body_split": {"with_fulltext": 1, "abstract_only": 1},
    })
    api.JOB.__init__()                      # ← 模拟重启：内存清零

    d = _status(api)
    assert d["status"] == "idle", "重启后当前确实没有任务在跑"
    assert d.get("last_run"), "重启后把上次的拉取记录弄丢了"
    assert d["last_run"]["ingested"] == 2, d["last_run"]
    assert d["last_run"]["with_fulltext"] == 1, d["last_run"]
    assert d.get("last_run_state") == "ok"


def test_状态文件那套键被映射成面板能用的形状(api):
    """⚠ 状态文件的键是**夜间任务那套契约**（`last_result` / `last_new` / …）
    ⇒ 面板要说的是「上次拉取」⇒ **显式映射**，⛔ 不把原始 dict 塞给前端
    （那样前端就得知道两套键名，而两套会各自漂）。"""
    api.save_state({
        "last_result": "ok", "last_new": 36, "last_errors": [],
        "last_run": 1000.0, "db": "/x/papers.db", "last_ok_at": "2026-10-19 02:39:00",
    })
    api.JOB.__init__()
    lr = _status(api)["last_run"]
    assert lr["status"] == "done", lr
    assert lr["ingested"] == 36, lr
    assert lr["errors"] == 0, lr
    assert lr["finished_at"] == 1000.0, lr
    # ⚠ 没有 `last_body_split`（那是面板自己那轮写的）⇒ **不给**那两个数
    #   （前端会说「后端未报告全文篇数」，⛔ 不许 fallback 成「全文 = 入库数」）。
    assert "with_fulltext" not in lr, lr
    assert "abstract_only" not in lr, lr


def test_从来没有拉过时必须说missing(api):
    """⚠ 没有落盘记录 ⇒ 只能说「从来没有拉取过」，
    **不能**伪造一条 `last_run` 出来。"""
    d = _status(api)
    assert d["status"] == "idle"
    assert not d.get("last_run"), "凭空多出一条上次拉取记录：%r" % (d,)
    assert d.get("last_run_state") == "missing"


def test_正在跑时last_run是上一次已结束的那次(api, tmp_path, monkeypatch):
    """⚠ 当前正在跑的这次**不算**「上次」——
    否则界面会在拉取过程中报一个还没结束的数字。"""
    api.save_state({"last_result": "ok", "last_new": 7, "last_errors": [],
                    "last_run": 1000.0, "db": "/x/papers.db"})
    api.JOB.reset("这次的")
    api.JOB.status = "running"
    api.JOB.ingested = 1

    d = _status(api)
    assert d["status"] == "running"
    assert d["ingested"] == 1, "当前这一轮的进度被上次那条盖掉了"
    assert d["last_run"]["ingested"] == 7, "last_run 说的不是上一次已结束的那次"


# ══════════════════════════════════════════════════════════
# 3. 语义不许塌
# ══════════════════════════════════════════════════════════

def test_idle的语义不许变(api):
    """⚠ `idle` = **当前没有任务在跑**，不是「从来没有拉取过」。

    这两个是**不同的事实**，前端要分开说。
    """
    p = api.JOB.payload()
    assert p["status"] == "idle"
    assert p["ingested"] == 0
    assert p["started_at"] is None


def test_状态接口仍然给的是当前作业_不是上次那条(api):
    """⚠ `last_run` 是**附加**信息，不能顶掉顶层字段的语义。"""
    api.save_state({"last_result": "ok", "last_new": 99, "last_errors": [],
                    "last_run": 1000.0, "db": "/x/papers.db"})
    d = _status(api)
    assert d["ingested"] == 0, "上次那条把当前作业的计数顶掉了"
    assert d["last_run"]["ingested"] == 99


# ══════════════════════════════════════════════════════════
# 4. 落盘文件坏了不许谎报「从未拉过」
# ══════════════════════════════════════════════════════════

def test_落盘文件损坏时不谎报从未拉过(api):
    """⚠ 记录在、但读不出来（写到一半被断电截断等）——
    这时**不能说**「从来没有拉取过」。

    「读不到」与「没有」是**两件事**，混起来界面就会说错话。"""
    api.state_path().write_text("{ 这不是合法 JSON", encoding="utf-8")
    d = _status(api)
    assert d["status"] == "idle"
    assert d.get("last_run_state") == "unreadable", d
    assert d.get("last_run_error"), "没给出读不出来的原因"
    assert not d.get("last_run"), "读不出来时不该编一条记录出来"


def test_负控_合法文件不该被判成unreadable(api):
    api.save_state({"last_result": "ok", "last_new": 1, "last_errors": [],
                    "last_run": 1000.0, "db": "/x/papers.db"})
    d = _status(api)
    assert d["last_run_state"] == "ok", d


# ══════════════════════════════════════════════════════════
# 5. 降级优先：写盘失败不许连累拉取
# ══════════════════════════════════════════════════════════

def test_写盘失败不抛且如实说失败(api, tmp_path, monkeypatch):
    """⚠ 磁盘满 / 目录建不出来 ⇒ 拉取本身**已经成功**了，
    绝不能因为写不下一份记录就把整次拉取判成失败。

    ⚠ 打桩方式是「让 data_root 指向一个**普通文件**」——
      往文件底下建目录必然失败 ⇒ 真的写不进去，
      而不是靠打桩 `save_state` 假装失败。"""
    blocker = tmp_path / "blocker"
    blocker.write_text("我是一个文件，不是目录", encoding="utf-8")
    monkeypatch.setattr(api, "data_root", lambda: blocker)
    assert api.save_state({"last_result": "ok", "last_new": 1}) is False


def test_写盘失败后拉取结果照样报得出来(api, tmp_path, monkeypatch):
    blocker = tmp_path / "blocker2"
    blocker.write_text("我是一个文件，不是目录", encoding="utf-8")
    monkeypatch.setattr(api, "data_root", lambda: blocker)
    api.save_state({"last_result": "ok", "last_new": 1})   # 失败但不抛
    d = _status(api)
    assert d["status"] == "idle"
    # 写不进去 ⇒ 没有记录可读 ⇒ 如实说「没有」
    assert d.get("last_run_state") in ("missing", "unreadable"), d


def test_current_empty_import_replaces_previous_body_counts(api):
    api.save_state({
        "last_result": "ok", "last_new": 1, "last_run": 1000.0,
        "last_body_split": {"with_fulltext": 1, "abstract_only": 0},
        "last_fulltext": {"attempted": 1, "downloaded": 1, "cached": 0, "failed": 0},
    })
    api.JOB.reset("empty subscription")
    api.JOB.status = "done"
    assert api._persist_state()
    api.JOB.__init__()
    last_run = _status(api)["last_run"]
    assert last_run["status"] == "done"
    assert last_run["ingested"] == 0
    assert "with_fulltext" not in last_run
    assert "abstract_only" not in last_run
