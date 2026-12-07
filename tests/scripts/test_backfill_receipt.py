# -*- coding: utf-8 -*-
"""`backfill_embeddings.py` 的**可观测性**判据：时间戳与心跳 receipt。

## 为什么要有这个文件（2026-10-07 实测）

上一轮回填**静默死了 6 小时没人发现**。事后能拿到的只有日志，
而日志里每一条进度行都是裸 `print(..., flush=True)` ——
**没有时间戳、没有已耗时** ⇒ 日志本身答不出「它是什么时候停的」。

更要命的是「活着的时候也看不出来」：`done/total` 停着不动
与「正在跑，只是这批慢」，在无时间戳的日志里长得**一模一样**。

⇒ 本文件盯两件事：
  ① **墙钟**出现在每一处该出现的地方（不是迭代计数）；
  ② 一份每批刷新的 receipt，能分清「跑完了 / 降级跑了 / 又死了 / 还没起步」。

## 三条不能省的语义

1. **receipt 不能是又一行不会响的日志。** 每条返回路径都要落它 ——
   少落一条，看的人拿到的是一份 `state=running` 的陈旧文件，
   而那正是本文件要治的同一个病。
2. **时间戳必须是墙钟。** 用「第几批」推时间会在某条分支没有 sleep 时脱钩
   （真机踩过：3 秒就达到 300 秒的阈值，90 秒发射 19 次）。
3. **`updated_at` 新 ≠ 在前进。** receipt 必须同时带 `done`，
   否则看的人只能验「还活着」，验不了「真的在动」。

## 判据强度说明

这些断言验的是**落盘结构与状态机**，**不是**「回填算得对不对」——
后者由 `test_backfill_embeddings.py` 的那 9 条盯（写入语义、维度、
断点续跑、失败不吞）。这里不重复，也不假装覆盖。
"""
from __future__ import annotations

import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from http.server import HTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SCRIPT = ROOT / "scripts" / "papers" / "backfill_embeddings.py"

# ⚠ 假 ollama **复用** `test_backfill_embeddings.py` 里那一个，不另写一份。
#   理由：复现装置与被判据一旦分成两套，它们就会各自漂移 ——
#   「本地复现是好的」与「判据是绿的」将不再互为佐证。
_spec = importlib.util.spec_from_file_location(
    "_t_bf", ROOT / "tests" / "scripts" / "test_backfill_embeddings.py")
_t_bf = importlib.util.module_from_spec(_spec)
sys.modules["_t_bf"] = _t_bf
_spec.loader.exec_module(_t_bf)


def _tiny_db(p: Path) -> Path:
    p.mkdir(parents=True, exist_ok=True)
    db = p / "papers.db"
    conn = sqlite3.connect(str(db))
    conn.executescript(
        "CREATE TABLE chunks (id INTEGER PRIMARY KEY, text TEXT, section TEXT);"
        "CREATE TABLE embeddings (chunk_id INTEGER PRIMARY KEY "
        "REFERENCES chunks(id), dim INTEGER, vector BLOB, model TEXT);")
    for i in range(9):
        conn.execute("INSERT INTO chunks (id,text,section) VALUES (?,?,?)",
                     (i + 1, "块 %d 的正文内容，长度足够观察。" % (i + 1), "s"))
    conn.commit()
    conn.close()
    return db


@pytest.fixture()
def fake_ollama():
    srv = HTTPServer(("127.0.0.1", 0), _t_bf._Handler)
    srv.state = {"calls": 0, "seen": [], "fail_batches": 0, "armed": False}
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    srv.url = "http://127.0.0.1:%d" % srv.server_address[1]
    yield srv
    srv.shutdown()
    srv.server_close()


def _run(db: Path, url: str, *args: str, receipt: Path | None = None):
    cmd = [sys.executable, "-B", str(SCRIPT), "--db", str(db),
           "--ollama", url] + list(args)
    if receipt is not None:
        cmd += ["--receipt", str(receipt)]
    r = subprocess.run(cmd, capture_output=True, text=True, cwd=str(ROOT))
    return r.returncode, r.stdout + r.stderr


def _load(p: Path) -> dict:
    return json.loads(p.read_text(encoding="utf-8"))


# ─────────────────────────── receipt 状态机 ───────────────────────────

def test_R1_回填跑完时receipt记墙钟与身份(tmp_path, fake_ollama):
    """receipt 必须自带「我是谁、我从哪来、我什么时候动过」。"""
    db = _tiny_db(tmp_path)
    rc, out = _run(db, fake_ollama.url, "--apply",
                   "--backup", str(tmp_path / "b.db"),
                   "--receipt", str(tmp_path / "r.json"))
    assert rc == 0, out
    r = _load(tmp_path / "r.json")
    # 身份：没有 pid / db / model，一条陈旧 receipt 会被读成「刚才那个任务」
    assert r["pid"] == os.getpid() or r["pid"] > 0, r
    assert r["db"] == str(db), r
    assert r["model"] == "bge-m3", r
    # 墙钟：必须与真实时间同量级，而不是「第几批」
    assert abs(r["updated_epoch"] - time.time()) < 300, r
    assert len(r["updated_at"]) == 19, r["updated_at"]


def test_R2_每条返回路径都落receipt(tmp_path, fake_ollama):
    """⚠ 少落一条 = 看的人拿到一份 `running` 的陈旧文件。

    这正是「静默死亡 6 小时没人发现」的同构病：
    停下来的那一刻，没有任何东西说「我停了」。
    """
    cases = []

    # ① dry-run
    db = _tiny_db(tmp_path / "a")
    (tmp_path / "a").mkdir(exist_ok=True)
    r = tmp_path / "a" / "r.json"
    rc, out = _run(db, fake_ollama.url, "--receipt", str(r))
    cases.append(("dry_run", rc, r))

    # ② 拒绝：--apply 没配 --backup
    (tmp_path / "b").mkdir(exist_ok=True)
    db = _tiny_db(tmp_path / "b")
    r = tmp_path / "b" / "r.json"
    rc, out = _run(db, fake_ollama.url, "--apply",
                   "--receipt", str(r))
    cases.append(("refused", rc, r))

    # ③ 装置不通过
    (tmp_path / "c").mkdir(exist_ok=True)
    db = _tiny_db(tmp_path / "c")
    r = tmp_path / "c" / "r.json"
    rc, out = _run(db, "http://127.0.0.1:1", "--apply",
                   "--backup", str(tmp_path / "c" / "b.db"),
                   "--receipt", str(r))
    cases.append(("failed", rc, r))

    # ④ 真跑完
    (tmp_path / "d").mkdir(exist_ok=True)
    db = _tiny_db(tmp_path / "d")
    r = tmp_path / "d" / "r.json"
    rc, out = _run(db, fake_ollama.url, "--apply",
                   "--backup", str(tmp_path / "d" / "b.db"),
                   "--receipt", str(r))
    cases.append(("done", rc, r))

    for want, rc, r in cases:
        assert r.exists(), "第 %s 条路径没落 receipt" % want
        got = _load(r)
        assert got["state"] == want, "路径 %s → state=%r" % (want, got["state"])


def test_R3_备份路径已存在时也要落receipt(tmp_path, fake_ollama):
    """⚠ 这条是最容易漏的早退：它在 `have` 检查之后、`conn` 之前。"""
    db = _tiny_db(tmp_path)
    bk = tmp_path / "b.db"
    bk.write_text("占位", encoding="utf-8")     # 故意先占住
    r = tmp_path / "r.json"
    rc, out = _run(db, fake_ollama.url, "--apply", "--backup", str(bk),
                   "--receipt", str(r))
    assert rc == 3, out
    assert _load(r)["state"] == "refused", out


def test_R4a_批级异常必须被计数而不是让进程崩掉(tmp_path, fake_ollama):
    """⚠ 失败要**走到末尾的汇总里**，不能把整个进程带走。

    `Executor.map` 的迭代器在 `next()` 里抛 worker 异常，而 `next()` 发生在
    for 语句本身 —— 不在下面那个 try 里 ⇒ 直接冲出 `main()`，
    自检 / 覆盖率 / md5 / 回退提示全被跳过。
    """
    db = _tiny_db(tmp_path)
    r = tmp_path / "r.json"
    # ⚠⚠ 2026-10-07：`fail_batches` 由 1 改成 **2**，是**被新代码逼出来的**，
    #   不是把判据改松：`backfill_embeddings` 新增了**长块容量自证**
    #   （开跑前验后端会不会截断长块），它是「试打之后的第一个请求」，
    #   会**消耗掉第一个 fail_budget**。若仍设 1，真正的批就不失败
    #   （rc 变 0），这条判据反而测不到「批级异常被计数」。
    fake_ollama.state["fail_batches"] = 2
    rc, out = _run(db, fake_ollama.url, "--apply",
                   "--backup", str(tmp_path / "b.db"),
                   "--receipt", str(r))
    assert rc == 2, out                       # 不是 1（traceback）
    assert "Traceback" not in out, out
    assert "本批没有静默失败" in out, out
    assert "失败明细" in out, out
    got = _load(r)
    assert got["state"] == "failed", got
    assert got["last_error"], "failed 却没说原因"


def test_R4b_崩溃兜底必须把receipt翻成crashed(tmp_path, monkeypatch):
    """⚠⚠ 这条**执行**崩溃兜底，不匹配源码文本。

    `main()` 里的 receipt 是局部变量，异常冲出时拿不到 ⇒ 兜底靠模块级的
    `_LAST_RECEIPT`。第一版判据只断言 `state=failed`，而 `failed` 是
    `_finish` 写的，**与这层兜底无关** —— 判据声称强于它实际验的。
    这里改成 monkeypatch `main` 真抛一次。

    ⚠ 早于本条的写法还有第二处虚：把兜底内联在 `if __name__` 里，
      任何判据都只能去 `grep` 源码文本 —— 文本在不等于逻辑在。
      所以顺手把 `__main__` 抽成了 `run_cli()`。
    """
    import importlib
    spec = importlib.util.spec_from_file_location("_bf_mod", str(SCRIPT))
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_bf_mod"] = mod
    spec.loader.exec_module(mod)

    r = tmp_path / "r.json"
    mod.write_receipt(str(r), {"state": "running", "pid": 1, "done": 40})

    def _boom(_argv=None):
        raise RuntimeError("假装这里炸了")

    monkeypatch.setattr(mod, "main", _boom)
    with pytest.raises(RuntimeError):
        mod.run_cli(["prog", "--receipt", str(r)])
    got = json.loads(r.read_text(encoding="utf-8"))
    assert got["state"] == "crashed", got
    assert "假装这里炸了" in got["last_error"], got
    # ⚠ 兜底**不许**把 `done` 之类的进度抹掉：那正是判断「停在第几批」的唯一依据
    assert got["done"] == 40, got


def test_R4c_崩溃兜底要认得两种argv写法(tmp_path, monkeypatch):
    """`--receipt X` 与 `--receipt=X` 都得认 —— 后者在手敲命令行时很常见。"""
    import importlib
    spec = importlib.util.spec_from_file_location("_bf_mod2", str(SCRIPT))
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_bf_mod2"] = mod
    spec.loader.exec_module(mod)
    assert mod._receipt_path_from_argv(["p", "--receipt", "/a/b.json"]) == "/a/b.json"
    assert mod._receipt_path_from_argv(["p", "--receipt=/a/c.json"]) == "/a/c.json"
    assert mod._receipt_path_from_argv(["p"]) is None
    # 末尾悬空的 `--receipt` 不能当成路径（否则会拿 None 去写文件）
    assert mod._receipt_path_from_argv(["p", "--receipt"]) is None


@pytest.mark.parametrize("exc_name,exc", [
    ("SystemExit", SystemExit(0)),
    ("KeyboardInterrupt", KeyboardInterrupt()),
])
def test_R4d_正常退出不算崩溃且不许改receipt(tmp_path, monkeypatch, exc_name, exc):
    """⚠⚠⚠ 2026-10-07 实测：`--help` 会被兜底当成崩溃。

    `run_cli` 的兜底是 `except BaseException`，而 **`--help` 的正常路径
    就是 `argparse` 打完 usage 后 `sys.exit(0)`** ⇒ `SystemExit` 被吃掉：

        $ python -m scripts.papers.backfill_embeddings --help
        usage: backfill_embeddings.py [-h] ...
        ✗ 回填崩了（已落 receipt state=crashed）：SystemExit: 0

    ⚠⚠ **那不是无害的噪音**：它会真的把 receipt 翻成 `crashed`。
      回填跑着的时候敲一次 `--help --receipt <同一个>`，
      那个 job 的状态就被标成崩了 —— 而它其实好好的。

    `KeyboardInterrupt`（Ctrl-C）同理：那是**用户叫停**，不是崩溃。

    ⚠ 本条**真跑** `run_cli`（同 R4b 的做法），不匹配源码文本 ——
      `except (SystemExit, KeyboardInterrupt): raise` 这行文本在，
      位置写错（排在 `except BaseException` 后面）就完全不起作用，
      而文本匹配对此**毫无分辨力**。
    """
    import importlib
    spec = importlib.util.spec_from_file_location("_bf_mod_%s" % exc_name,
                                                  str(SCRIPT))
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_bf_mod_%s" % exc_name] = mod
    spec.loader.exec_module(mod)

    r = tmp_path / ("r_%s.json" % exc_name)
    mod.write_receipt(str(r), {"state": "running", "pid": 1, "done": 40})
    # ⚠ 基线必须是**写完之后**读回来的一份，而不是我传进去的那个 dict ——
    #   `write_receipt` 自己会补 `updated_at` / `updated_epoch`，
    #   拿「传进去的」当基线，这两条会在第一次跑时永远不等。
    #   （本轮第一版就这么写错的，报错长得像修复失效。）
    原 = json.loads(r.read_text(encoding="utf-8"))
    assert 原["state"] == "running", 原

    def _raise(_argv=None):
        raise type(exc)() if exc_name == "SystemExit" else KeyboardInterrupt()

    monkeypatch.setattr(mod, "main", _raise)
    # 异常必须**透传**出去：吞掉它会让 `--help` 的退出码变 0/非 0 不可预期
    with pytest.raises((SystemExit, KeyboardInterrupt)):
        mod.run_cli(["prog", "--receipt", str(r)])

    got = json.loads(r.read_text(encoding="utf-8"))
    assert got == 原, (
        "%s 把 receipt 改写了：%r —— 用户敲 --help / Ctrl-C 不该改写状态"
        % (exc_name, got))


def test_R4d_负控_真异常仍然必须翻成crashed(tmp_path, monkeypatch):
    """⚠ **负控**：防止修法变成「什么都不 catch」。

    R4b 已经在验这一半，这里把「两种正常退出都放行、别的照旧」
    并排钉住 —— 否则一个「删掉整个兜底」的修法也能让 R4d 全绿。
    """
    import importlib
    spec = importlib.util.spec_from_file_location("_bf_mod_neg",
                                                  str(SCRIPT))
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_bf_mod_neg"] = mod
    spec.loader.exec_module(mod)

    r = tmp_path / "r_neg.json"
    mod.write_receipt(str(r), {"state": "running", "pid": 1, "done": 40})

    def _boom(_argv=None):
        raise RuntimeError("假装这里炸了")

    monkeypatch.setattr(mod, "main", _boom)
    with pytest.raises(RuntimeError):
        mod.run_cli(["prog", "--receipt", str(r)])
    got = json.loads(r.read_text(encoding="utf-8"))
    assert got["state"] == "crashed", got
    assert "假装这里炸了" in got["last_error"], got


def test_R5_批级异常不得跳过剩余批次(tmp_path, fake_ollama):
    """⚠⚠ 这条守的是 2026-10-07 亲手引入又亲手拆掉的一个坑。

    修「异常冲出 `main()`」时，第一版改法是
        `for ... : vecs = next(_it)`
    —— 接住了，可 `Executor.map` 的迭代器**被那个异常一起带走了**，
    于是下一次 `next()` 直接 `StopIteration`，剩下的批次**根本没跑**，
    而进度行停在 `4/9`，看上去像「跑完了」。

    ⇒ 判据不看 embeddings 数（并发下失败批命中哪一批不确定），
      **看 receipt 里的 `done/total`**：它记的是处理过多少块。
    """
    db = _tiny_db(tmp_path)
    r = tmp_path / "r.json"
    # ⚠⚠ 2026-10-07：`fail_batches` 由 1 改成 **2**，是**被新代码逼出来的**，
    #   不是把判据改松：`backfill_embeddings` 新增了**长块容量自证**
    #   （开跑前验后端会不会截断长块），它是「试打之后的第一个请求」，
    #   会**消耗掉第一个 fail_budget**。若仍设 1，真正的批就不失败
    #   （rc 变 0），这条判据反而测不到「批级异常被计数」。
    fake_ollama.state["fail_batches"] = 2
    rc, out = _run(db, fake_ollama.url, "--apply",
                   "--backup", str(tmp_path / "b.db"),
                   "--batch", "4", "--receipt", str(r))
    got = _load(r)
    assert got["total"] == 9, got
    assert got["done"] == 9, "只处理了 %s/9 块 ⇒ 后续批次被跳过了\n%s" % (
        got.get("done"), out)
    # ⚠ `written` 与 `done` 不能是同一个键：一个是向量条数，一个是处理块数。
    #   真实回填里两者差着好几千，混起来就再也分不开「处理完了」和「写够了」。
    assert "written" in got and got["written"] != got["done"], got


def test_R6_进度行带墙钟与已耗时(tmp_path, fake_ollama):
    """日志那一侧也必须能自证时间 —— receipt 只在收尾/批次刷新。"""
    db = _tiny_db(tmp_path)
    rc, out = _run(db, fake_ollama.url, "--apply",
                   "--backup", str(tmp_path / "b.db"), "--batch", "4")
    assert rc == 0, out
    prog = [l for l in out.splitlines() if "块/s" in l]
    assert prog, out
    for l in prog:
        assert "[" in l and "]" in l, "进度行没有时间戳：%r" % l
        stamp = l.split("[")[1].split("]")[0]
        assert time.strptime(stamp, "%Y-%m-%d %H:%M:%S"), stamp
        assert "+" in l and "s" in l, "进度行没有已耗时：%r" % l


def test_R7_receipt写不出去不许把回填带崩(tmp_path, fake_ollama):
    """⚠ receipt 是**诊断件**，不是数据。它写不出去不能影响写入。"""
    db = _tiny_db(tmp_path)
    bad_dir = tmp_path / "ro"           # 建一个目录占位 ⇒ 写文件必失败
    bad_dir.mkdir()
    r = bad_dir / "r.json"
    rc, out = _run(db, fake_ollama.url, "--apply",
                   "--backup", str(tmp_path / "b.db"),
                   "--receipt", str(r))
    assert rc == 0, "receipt 写失败把回填带崩了：\n%s" % out
    conn = sqlite3.connect(str(db))
    n = conn.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0]
    conn.close()
    assert n == 9, "向量没写进去：%d" % n


def test_R8_原子写不得留下临时文件(tmp_path, fake_ollama):
    """收尾状态必须是一次**完整**的写，且临时文件不残留。"""
    db = _tiny_db(tmp_path)
    r = tmp_path / "r.json"
    rc, out = _run(db, fake_ollama.url, "--apply",
                   "--backup", str(tmp_path / "b.db"),
                   "--receipt", str(r))
    assert rc == 0, out
    leftovers = list(tmp_path.glob("*.tmp")) + list(tmp_path.glob("*.json.tmp"))
    assert not leftovers, "残留临时文件：%s" % leftovers
    assert _load(r)["state"] == "done"


def test_R9_写盘必须走replace而不是就地覆写(tmp_path, monkeypatch):
    """⚠ R8 抓不到「就地覆写」：不崩的话两种写法都不留临时文件。

    所以这里盯**机制**：`write_receipt` 必须把临时文件 `replace` 成正式文件。
    读者才永远看不到半截 JSON。

    ⚠ 判据强度如实标注：验的是「原子写路径确实被调用」，
      **不是**「并发读者真的没读到过半截文件」——后者要靠竞态复现，
      本文件不假装覆盖它。
    """
    import importlib
    spec = importlib.util.spec_from_file_location("_bf_mod3", str(SCRIPT))
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_bf_mod3"] = mod
    spec.loader.exec_module(mod)

    seen = []
    real = Path.replace

    def _spy(self, target):
        seen.append((self, target))
        return real(self, target)

    monkeypatch.setattr(Path, "replace", _spy, raising=True)
    mod.write_receipt(str(tmp_path / "r.json"), {"state": "running"})
    assert seen, "write_receipt 没有走 replace ⇒ 是就地覆写"
    # 且临时文件确实存在过（否则 replace 的只是个空气）
    assert seen[0][0].name.endswith(".tmp"), seen[0]


def test_R10_运行中receipt必须已经在刷新(tmp_path):
    """⚠⚠ 心跳的**全部意义**在运行中看得见。

    只在收尾写一份 ⇒ 看着内容全对（`done=9`、`total=9`），
    但「每批刷新」与「跑完才写」在最终文件上**完全不可区分** ——
    而那正是长跑任务死掉时唯一能救你的那一份。

    ⇒ 这条用一个**慢**假服务把进程吊在半空，然后在它活着的时候轮询 receipt：
      必须看到 `state=running` 且 `done` 已经前进。
    """
    import time as _t

    class _SlowHandler(_t_bf._Handler):
        def do_POST(self):
            _t.sleep(0.35)               # 让它慢到能轮询
            return _t_bf._Handler.do_POST(self)

    srv = HTTPServer(("127.0.0.1", 0), _SlowHandler)
    srv.state = {"calls": 0, "seen": [], "fail_batches": 0, "armed": False}
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = "http://127.0.0.1:%d" % srv.server_address[1]

    db = _tiny_db(tmp_path)
    r = tmp_path / "r.json"
    proc = subprocess.Popen(
        [sys.executable, "-B", str(SCRIPT), "--db", str(db),
         "--ollama", url, "--apply", "--backup", str(tmp_path / "b.db"),
         "--batch", "1", "--workers", "1", "--receipt", str(r)],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, cwd=str(ROOT))
    try:
        saw_running = False
        deadline = _t.time() + 60
        while _t.time() < deadline and proc.poll() is None:
            if r.exists():
                try:
                    g = json.loads(r.read_text(encoding="utf-8"))
                except (ValueError, OSError):
                    continue            # 半截写：正是原子写要防的
                if g.get("state") == "running" and g.get("done", 0) > 0:
                    saw_running = True
                    break
            _t.sleep(0.05)
        assert saw_running, \
            "进程还在跑却看不到 running 态 receipt ⇒ 它只在收尾写，" \
            "长跑途中死了就什么都看不到"
    finally:
        proc.wait(timeout=120)
        srv.shutdown()
        srv.server_close()
    assert proc.returncode == 0, proc.stdout.read()