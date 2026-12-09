# -*- coding: utf-8 -*-
"""`scripts/papers/backfill_embeddings.py` 的判据。

## 为什么要有这个文件

脚本第一版写完只能靠真 ollama 验，而本机没装 ollama
（`probe` 实测：11434 连接被拒、ollama CLI 与 python 包都没装）。
⇒ 没有 ollama 就**没有判据**，脚本等于没验过。

所以这里起一个**假 ollama 服务**：`/api/tags` 报「装了 bge-m3」，
`/api/embed` 按文本内容返回**确定性**的定长向量。
⇒ 假服务只验**路径与语义**（写没写、对不对得上、断点续跑、
  失败有没有被吞、维度一不一致），**不用于评价检索质量**。

## 判据要盯的三条

1. **`chunks` 一块都不能动** —— 脚本只加向量。
   上一轮 `rebuild_sections.py` 第一版就把摘要卡的 FTS 行弄丢了，
   这里用**内容指纹**（行数 + 文本总长 + 逐行 sha256）盯死。
2. **失败不能被吞** —— 批处理失败时必须计数并报出来，
   而不是静默跳过后报「已完成」。
3. **断点续跑** —— 第二次跑不应重复插入（`chunk_id` 是主键，
   但 `INSERT OR REPLACE` 仍会让 `total` 不变；关键是**不重算**）。
"""
from __future__ import annotations

import importlib.util
import json
import sqlite3
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SCRIPT = ROOT / "scripts" / "papers" / "backfill_embeddings.py"
DIM = 16


# ─────────────────────────── 假 ollama 服务 ───────────────────────────

class _Handler(BaseHTTPRequestHandler):
    """按 `srv.state` 行事，好让每条判据能造出不同的失败。"""

    def log_message(self, *_a):        # 静音
        pass

    def _json(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/api/tags":
            self._json(200, {"models": [{"name": "bge-m3:latest"}]})
        else:
            self._json(404, {})

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        payload = json.loads(self.rfile.read(n) or b"{}")
        st = self.server.state
        st["calls"] += 1
        # ⚠⚠⚠ 2026-10-06 更正：这里原来读 **`inputs`（复数）**。
        #
        # 而 ollama 官方的 `/api/embed` 字段名是 **`input`（单数）**，
        # 文档原文：`input  string | array  required`
        #   https://docs.ollama.com/api/embed
        #   https://docs.ollama.com/capabilities/embeddings（批量也是 `input` 数组）
        #
        # ⇒ `inputs` **从来不是** ollama 的字段名，是生产代码与 mock
        #   **共享了同一个误解**：两边都写 `inputs`，于是判据全绿，
        #   而真接后端时那一批永远对不上数量 → 静默退回逐条。
        #
        # ⚠ 所以这个 mock 现在**只认官方字段名**：生产代码若发 `inputs`，
        #   这里会把它当"没有批量数组" → 逐条回退 → 判据变红。
        #   兼容一个老形状：单条 `/api/embeddings` 用 `prompt`。
        batch = payload.get("input")
        if batch is None:
            batch = [payload["prompt"]] if "prompt" in payload else []
        st["seen"].extend(batch)
        if st.get("armed") and st.get("fail_batches"):
            st["fail_batches"] -= 1
            self._json(500, {"error": "假故障"})
            return
        # ⚠ **第一次调用是装置自证的「试打一条」** —— 它必须成功，
        #   否则脚本在自证阶段就退出，测的就不是「批失败有没有被吞」。
        #   所以 arm 放在成功之后：`fail_batches=N` 自然落在第 N 个批次。
        st["armed"] = True
        # 确定性向量：同样的文本永远给同样的向量
        out = []
        for t in batch:
            seed = sum(ord(c) for c in (t or "")) or 1
            out.append([((seed * (i + 1)) % 97) / 97.0 for i in range(DIM)])
        self._json(200, {"embeddings": out})


@pytest.fixture()
def fake_ollama():
    srv = HTTPServer(("127.0.0.1", 0), _Handler)
    # ⚠ `fail_batches` 只在**探针之后**才生效：`state["armed"]` 之前不失败。
    #   否则 `fail_batches=1` 会被装置自证那一次「试打一条」先吃掉，
    #   脚本在自证阶段就退出，测的就不是「批失败有没有被吞」了。
    srv.state = {"calls": 0, "seen": [], "fail_batches": 0, "armed": False}
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    srv.url = "http://127.0.0.1:%d" % srv.server_address[1]
    yield srv
    srv.shutdown()
    srv.server_close()


@pytest.fixture()
def tiny(tmp_path):
    """3 篇 / 每篇 1 摘要卡 + 2 全文块 = 9 块。"""
    db = tmp_path / "papers.db"
    con = sqlite3.connect(str(db))
    con.executescript("""
        CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT, abstract TEXT,
                             year INTEGER, venue TEXT, url TEXT, pdf_path TEXT,
                             citation_count INTEGER, source TEXT,
                             added_at TEXT, meta_json TEXT);
        CREATE TABLE chunks (id INTEGER PRIMARY KEY AUTOINCREMENT,
                             paper_id TEXT, seq INTEGER, text TEXT,
                             section TEXT, tokens INTEGER);
        CREATE VIRTUAL TABLE chunks_fts USING fts5(
            text, chunk_id UNINDEXED, paper_id UNINDEXED, tokenize='unicode61');
        CREATE TABLE embeddings (chunk_id INTEGER PRIMARY KEY
                                     REFERENCES chunks(id) ON DELETE CASCADE,
                                 dim INTEGER NOT NULL, vector BLOB NOT NULL,
                                 model TEXT NOT NULL);
    """)
    from indexer.search import cjk_segment
    for i in range(3):
        pid = "P%d" % i
        con.execute("INSERT INTO papers (id, title) VALUES (?, ?)",
                    (pid, "Paper %d" % i))
        for seq, (sec, txt) in enumerate([
                ("", "扩散模型的受控生成 第%d篇" % i),
                ("1 Introduction", "intro body %d" % i),
                ("2 Related Work", "related body %d" % i)]):
            cur = con.execute(
                "INSERT INTO chunks (paper_id, seq, text, section, tokens) "
                "VALUES (?, ?, ?, ?, ?)", (pid, seq, txt, sec, len(txt) // 4))
            con.execute("INSERT INTO chunks_fts (text, chunk_id, paper_id) "
                        "VALUES (?, ?, ?)", (cjk_segment(txt), cur.lastrowid, pid))
    con.commit()
    con.close()
    return db


def _run(db, url, *extra, model="bge-m3"):
    cmd = [sys.executable, "-B", str(SCRIPT), "--db", str(db),
           "--ollama", url, "--model", model, *extra]
    p = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True,
                       timeout=300)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def _stats(db):
    con = sqlite3.connect(str(db))
    try:
        return {
            "chunks": con.execute("SELECT COUNT(*) FROM chunks").fetchone()[0],
            "blob": b"".join(r[0].encode() for r in con.execute(
                "SELECT COALESCE(text,'') FROM chunks ORDER BY id")),
            "emb": con.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0],
            "dims": sorted({r[0] for r in con.execute(
                "SELECT dim FROM embeddings")}),
            "models": sorted({r[0] for r in con.execute(
                "SELECT model FROM embeddings")}),
        }
    finally:
        con.close()


# ─────────────────────────── 判据 ───────────────────────────

def test_没有ollama时必须报装置故障且不写库(tiny, tmp_path):
    """⚠ 报任何「已完成」之前必须先自证装置 —— 这是本项目的硬规矩。"""
    db = tiny
    bad = "http://127.0.0.1:1"
    rc, out = _run(db, bad, "--apply",
                   "--backup", str(tmp_path / "b.db"))
    assert rc == 2, out
    assert "装置不通过" in out
    # ⚠ 2026-10-07 更正：原来断言 `"连不上 ollama" in out`，自 2026-10-06
    #   起就一直红。查证：`core/embed_limits.py:273` 的文案是
    #   `"连不上 %s：%s" % (base, ...)` —— 插进去的是**实际端点 URL**，
    #   不是 "ollama" 这个词。
    #   而且那才是对的：这套装置也可能是 llama-server（纯 CPU 那条路就是），
    #   一律叫「ollama」会把人指到错的服务上。
    #   `embed_limits.py:251-253` 写明了这个区分的用意：
    #   「活着的服务返回 404 ⇒ 报连不上」会让处方（去起服务）指错方向。
    # ⇒ 断言改成「消息里点名了那个连不上的端点」，比原来**更强**：
    #   原来只查一个泛泛的词，现在查的是它到底在说哪个地址。
    assert "连不上 %s" % bad in out, out
    assert _stats(db)["emb"] == 0, "装置不过却写了向量"
    assert not (tmp_path / "b.db").exists(), "装置不过却建了备份"


def test_默认dry_run且不写库(tiny, fake_ollama):
    db = tiny
    before = _stats(db)
    rc, out = _run(db, fake_ollama.url)
    assert rc == 0, out
    assert "dry-run" in out
    assert _stats(db) == before, "dry-run 竟然改了库"


def test_apply必须配备份(tiny, fake_ollama, tmp_path):
    db = tiny
    rc, out = _run(db, fake_ollama.url, "--apply")
    assert rc == 3, out
    assert "拒绝执行" in out
    assert _stats(db)["emb"] == 0


def test_备份已存在就拒绝覆盖(tiny, fake_ollama, tmp_path):
    db = tiny
    bk = tmp_path / "exists.db"
    bk.write_bytes(b"not a real backup")
    rc, out = _run(db, fake_ollama.url, "--apply", "--backup", str(bk))
    assert rc == 3, out
    assert bk.read_bytes() == b"not a real backup", "备份被覆盖了"


def test_回填写入向量且chunks逐位不变(tiny, fake_ollama, tmp_path):
    db = tiny
    before = _stats(db)
    rc, out = _run(db, fake_ollama.url, "--apply",
                   "--backup", str(tmp_path / "b.db"), "--batch", "4")
    assert rc == 0, out
    after = _stats(db)
    assert after["emb"] == before["chunks"] == 9
    assert after["chunks"] == before["chunks"], "块数变了"
    assert after["blob"] == before["blob"], "⚠ 块文本被改了 —— 脚本只该加向量"
    assert after["dims"] == [DIM]
    assert after["models"] == ["bge-m3"]
    assert "块文本指纹逐位不变" in out
    assert "[✓] 块文本指纹逐位不变" in out


def test_走批量端点而不是一条一次(tiny, fake_ollama, tmp_path):
    """9 块 / 批 4 ⇒ **3 次**批量调用，不是 9 次。

    ⚠ 另有 **2 次**是装置自证（都走同一个端点 `embed_batch` 内部）：
    「试打一条」+ **「长块容量自证」**（2026-10-07 加，开跑前验会不会截断）。
    所以总数是 1(试打) + 1(长块容量) + 3(批) = **5**。
    ⚠ 第一次更新时我只看到「5 != 4」就以为批量端点坏了 —— 不是：
    **批量调用仍是 3 次**（没变），多出来的只是容量自证那一次。
    ⇒ 这里把「2 + 3」明写出来，别让下一个人再踩同一个坑。
    """
    db = tiny
    rc, out = _run(db, fake_ollama.url, "--apply",
                   "--backup", str(tmp_path / "b.db"), "--batch", "4")
    assert rc == 0, out
    probe_plus_batches = 2 + 3
    assert fake_ollama.state["calls"] == probe_plus_batches, (
        "批量端点没生效：9 块 / 批 4 应 2(自证:试打+长块容量) + 3(批) = %d 次调用，"
        "实得 %d" % (probe_plus_batches, fake_ollama.state["calls"]))
    # 探针各送 1 条(试打+容量)，3 批共 9 条 ⇒ seen 里有 11 条
    assert len(fake_ollama.state["seen"]) == 11


def test_断点续跑不重算(tiny, fake_ollama, tmp_path):
    db = tiny
    rc, _ = _run(db, fake_ollama.url, "--apply",
                 "--backup", str(tmp_path / "b1.db"), "--batch", "4")
    assert rc == 0
    assert _stats(db)["emb"] == 9
    calls_after_first = fake_ollama.state["calls"]

    rc, out = _run(db, fake_ollama.url, "--apply",
                   "--backup", str(tmp_path / "b2.db"), "--batch", "4")
    assert rc == 0, out
    # ⚠ 第二次仍会多 **2 次**自证调用（试打 + 长块容量），但**批量调用必须是 0**
    assert fake_ollama.state["calls"] == calls_after_first + 2, (
        "第二次多出了批量调用（%d → %d，多于自证的 2 次）—— 断点续跑没生效"
        % (calls_after_first, fake_ollama.state["calls"]))
    assert "本轮待补 0 条" in out


def test_reembed会重算(tiny, fake_ollama, tmp_path):
    db = tiny
    rc, _ = _run(db, fake_ollama.url, "--apply",
                 "--backup", str(tmp_path / "b1.db"), "--batch", "4")
    assert rc == 0
    calls = fake_ollama.state["calls"]
    rc, out = _run(db, fake_ollama.url, "--apply", "--reembed",
                   "--backup", str(tmp_path / "b2.db"), "--batch", "4")
    assert rc == 0, out
    assert fake_ollama.state["calls"] > calls, "--reembed 没触发重算"


def test_批失败必须被计数并报出来(tiny, fake_ollama, tmp_path):
    """⚠ 静默跳过后报「已完成」是这项目最恨的一类假绿灯。

    ⚠⚠ 2026-10-07：`fail_batches` 从 1 改成 **2**，是**被新代码逼出来的**，
    不是把判据改松：夹具的 `armed` 在**首次调用（试打）成功后**置位，
    之后 `fail_batches` 才开始计数。2026-10-07 新增的**长块容量自证**是
    「试打之后的第一次请求」，会**消耗掉第一个 fail_budget** ——
    若仍设 1，真正的批反而全成功（rc=0），这条判据就测不到「失败被吞」了。
    ⇒ 设 2。实测调用序列：试打(成功,置 armed) → **容量探针吃 1**（500，
    探针如实报「无法判断会不会截断」并**继续**——它是警告不是闸门）→
    批0 吃 1（失败，4 条不写）→ 批1,2 成功。9 块/批4 ⇒ emb = 4+1 = **5**。
    ⚠ 「批量端点仍生效」由同文件 `test_走批量端点…` 单独守，不靠这条。

    ⚠⚠⚠ 2026-10-08 修一条 **17.5% 的 flake**（实测 40 次：绿 33 / 红 7）。

    ## 机制（读码坐实 + 连跑复现，红时实测值**全部**是 `8 == 5`，无第三个值）

    `backfill_embeddings.py:818` 一次性 `submit` 了**全部**批次：

        _futs = [pool.submit(_one_batch, p) for p in parts]

    而 `--workers` 默认 4、`--slots` 默认 4 ⇒ `worker_count(4, 9, 4) = 4`
    ⇒ 三个批次**真并发**。mock 的 `fail_batches` 是「**谁先到谁扣**」，
    9 块 / 批 4 ⇒ `parts = [4, 4, 1]`：

        预算被 **4 块的批**吃掉 → 那一批 0 写入 → emb = 4+1 = **5**
        预算被 **1 块的末批**吃掉 → 那一批 0 写入 → emb = 4+4 = **8**

    ⚠ **生产代码两种都正确**（哪批失败都如实计数并报出来）——
    说谎的是这条断言：它**偷偷假设了失败的必然是 4 块的批**。

    ## 修法：`--workers 1`，**断言一个字都没改**

    ⚠ 不要改成 `assert emb < 9`（我第一反应就是这个）——
    那是把「不知道该是几」写成「小于某个数」，**判据被改松**，
    而被测性质（批失败被计数并报出来）根本没被碰到。
    并发度不是这条判据的被测变量，去掉它才能让数字确定下来。

    ## ⚠ 附带一条更值得记的发现

    **整目录跑 8/8 全绿，单条跑 17.5% 红。**
    跑全量会把时序改掉、把竞态藏起来 ⇒
    「整目录绿」**不能**证明这条判据是绿的。
    这也是 CLAUDE.md 那条「一把梭的数字不可信」的又一例：
    连**绿**的来源都可能是假象。
    """
    db = tiny
    fake_ollama.state["fail_batches"] = 2
    rc, out = _run(db, fake_ollama.url, "--apply",
                   "--backup", str(tmp_path / "b.db"), "--batch", "4",
                   "--workers", "1")
    assert rc == 2, out
    assert "本批没有静默失败" in out
    assert "[✗] 本批没有静默失败" in out
    assert "失败明细" in out
    assert _stats(db)["emb"] == 5, "失败的批不该写进去（容量探针已消耗 1 次预算）"


def test_模型名与检索侧不一致时向量腿贡献零(tiny, fake_ollama, tmp_path):
    """⚠ `search.py:1300` 是 `WHERE model=?` —— 名字对不上就等于没写。"""
    from indexer.search import PaperRetriever
    db = tiny
    rc, out = _run(db, fake_ollama.url, "--apply",
                   "--backup", str(tmp_path / "b.db"), "--model", "bge-m3",
                   "--batch", "9")
    assert rc == 0, out
    # 换成检索侧用的别的模型名 ⇒ 读不到，且**不是** 0 分噪音
    r = PaperRetriever(db_path=str(db), embed_model="nomic-embed-text",
                       ollama_url=fake_ollama.url)
    assert r.has_embeddings() is False
    assert r._vector_search([0.5] * DIM, limit=5) == []


# ─────────── `--reembed` 与 `--min-chars`（2026-10-07）───────────
#
# ⚠⚠ `--reembed` 以前是**假旋钮**：`--help` 写着「已存在的也重算」，
#   代码里却**没有任何分支消费它** —— 唯一作用是
#   `if have and not args.reembed` 少打印一句警告。
#   ⇒ 传了它不重算任何东西，却因为「不告警」而让人以为在重算。
#   **假旋钮比缺旋钮更坏。**

def _seed(db, lens):
    """造一批不同长度的块，各带一条向量。"""
    import sqlite3, array, struct
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE IF NOT EXISTS chunks "
                 "(id INTEGER PRIMARY KEY, text TEXT)")
    conn.execute("CREATE TABLE IF NOT EXISTS embeddings "
                 "(chunk_id INTEGER, dim INTEGER, vector BLOB, model TEXT)")
    for i, n in enumerate(lens):
        conn.execute("INSERT INTO chunks(id,text) VALUES (?,?)",
                     (i, "x" * n))
        v = array.array('f', [float(i)] * 4).tobytes()
        conn.execute("INSERT INTO embeddings VALUES (?,?,?,?)",
                     (i, 4, v, "bge-m3"))
    conn.commit()
    conn.close()


def _bf_module():
    """按**生产的** `backfill_embeddings.py` 载入一份。"""
    # ⚠ 2026-10-22（清 F811）：模块级已有 `import importlib.util`（第 27 行），
    #   这里再 import 一次是**完全等价**的重复 ⇒ 删掉函数内这次。
    spec = importlib.util.spec_from_file_location(
        "_bf_k", str(ROOT / "scripts" / "papers" / "backfill_embeddings.py"))
    m = importlib.util.module_from_spec(spec)
    sys.modules["_bf_k"] = m
    spec.loader.exec_module(m)
    return m


def test_K1_reembed必须真的删掉已存在的向量(tmp_path, monkeypatch):
    """⚠⚠ 核心：`--reembed` 以前是**假旋钮**。

    `--help` 写着「已存在的也重算」，代码里却没有分支消费它 ——
    唯一作用是少打印一句警告 ⇒ 传了它不重算，却像在重算。

    ⚠ 这条**调生产的 `main()`**（不是复刻它的 SQL）：
    复刻的话，「生产代码里没有删除」这件事判据永远看不见。
    """
    db = tmp_path / "k.db"
    _seed(db, [2000, 2000, 2000])
    m = _bf_module()

    monkeypatch.setattr(m, "probe_ollama", lambda *a, **k: (True, "ok", 4))
    monkeypatch.setattr(m, "md5", lambda *a, **k: "x" * 32)
    # 删完之后就开始打端点；让它立刻炸，避免真网络往返
    import core.embed_limits as real
    def boom(*a, **k):
        raise RuntimeError("stop-here")
    monkeypatch.setattr(real, "detect_backend", boom)

    monkeypatch.setattr(sys, "argv", [
        "backfill_embeddings.py", "--db", str(db),
        "--ollama", "http://127.0.0.1:1", "--apply",
        "--backup", str(tmp_path / "k.bak.db"),
        "--reembed", "--batch", "1", "--workers", "1", "--limit", "1",
    ])
    try:
        m.main()
    except Exception:
        pass

    import sqlite3
    conn = sqlite3.connect(str(db))
    try:
        left = conn.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0]
    finally:
        conn.close()
    assert left < 3, ("--reembed 之后仍有 %d 条向量 ⇒ 它没有真的删，"
                      "就是那个假旋钮" % left)


def test_K2_min_chars必须跳过短块且不删它们的旧向量(tmp_path, monkeypatch):
    """⚠ 短块的向量对新口径**一样** ⇒ 跳过是对的，
    但**删掉它们**会让它们变成永久无向量（比「半截」更糟）。

    ⚠⚠ 第一版这条判据是**自证的**（2026-10-07 修）：它把生产 `main()` 里
    那条 DELETE 的 SQL **原样抄进测试跑了一遍**，然后断言「短块还在」。
    ⇒ 复刻逻辑的判据，**改生产代码它永远绿** —— 变异 M2（把 DELETE 改成删
    全部）打不红，M3（过滤反了）打不红，正是这个原因。
    ⇒ 现在它**调生产的 `main()`**：打桩 `embed_batch` 观测**实际送了哪些块**，
    并比对短块的**向量 blob 逐位不变**。
    """
    # ⚠ 2026-10-22（清 F811）：模块级已有 `import importlib.util`（第 27 行），
    #   这里再 import 一次是**完全等价**的重复 ⇒ 删掉函数内这次。
    import sqlite3, sys as _s
    db = tmp_path / "k2.db"
    _seed(db, [500, 500, 2000, 2000])   # 2 短 2 长

    # 记下短块**改写前**的向量 blob，稍后逐位比对
    conn = sqlite3.connect(str(db))
    try:
        short_before = {
            cid: vec for cid, vec in conn.execute(
                "SELECT e.chunk_id, e.vector FROM embeddings e JOIN chunks c "
                "ON c.id=e.chunk_id WHERE LENGTH(c.text)<=800")}
    finally:
        conn.close()
    assert len(short_before) == 2, short_before

    m = _bf_module()
    # ⚠ 打桩必须能**区分输入**（不是恒返回同一个向量）：
    #   这里按文本长度返回不同向量，dim 与 _seed 一致（4）。
    sent = []
    def fake_embed_batch(base, model, texts, **k):
        sent.extend(texts or [])
        return [[float(len(t or ""))] * 4 for t in (texts or [])]
    monkeypatch.setattr(m, "embed_batch", fake_embed_batch)
    monkeypatch.setattr(m, "probe_ollama", lambda *a, **k: (True, "ok", 4))
    monkeypatch.setattr(m, "md5", lambda *a, **k: "x" * 32)
    import core.embed_limits as real
    # ⚠⚠ 桩的形状必须跟 `Backend` 对齐。2026-10-09 `main()` 开始读
    #   `_be.kind`（决定该不该按 --parallel 槽位夹并发），而这里原来写的是
    #   `class _BE: oai = False; endpoint = "/api/embed"` ——
    #   少一个字段 ⇒ 生产 `main()` 抛 `AttributeError: no attribute 'kind'`。
    #   症状极像「生产代码坏了」，真因是**桩过期**。
    #   ⇒ 凡是主流程会读的字段，桩都得有；改生产逻辑时先看这里。
    class _BE: oai = False; endpoint = "/api/embed"; kind = "ollama"
    monkeypatch.setattr(real, "detect_backend", lambda *a, **k: _BE())

    monkeypatch.setattr(sys, "argv", [
        "backfill_embeddings.py", "--db", str(db),
        "--ollama", "http://127.0.0.1:1", "--apply",
        "--backup", str(tmp_path / "k2.bak.db"),
        "--reembed", "--min-chars", "800",
        "--batch", "2", "--workers", "1",
    ])
    assert m.main() == 0, "生产 main() 自检没过"

    # ① 只能送**长块**（>800）—— 反了就是 M3
    sent_lens = sorted(len(t) for t in sent)
    assert sent_lens == [2000, 2000], (
        "--min-chars 800 只该重算长块，实际送了长度 %r" % (sent_lens,))

    # ② 短块的旧向量**逐位不变** —— 被删就是 M2
    conn = sqlite3.connect(str(db))
    try:
        short_after = {
            cid: vec for cid, vec in conn.execute(
                "SELECT e.chunk_id, e.vector FROM embeddings e JOIN chunks c "
                "ON c.id=e.chunk_id WHERE LENGTH(c.text)<=800")}
    finally:
        conn.close()
    assert short_after == short_before, (
        "短块的旧向量必须原样留着（逐位不变），实测 %r != %r"
        % (sorted(short_after), sorted(short_before)))


# ─────── 开跑前长块容量自证（2026-10-07）───────────
#
# ⚠⚠ 为什么必须有：原 `probe_ollama` 的自证文本只有 11 字符
#   （"装置自证：gradient descent"）⇒ 它验「能不能算」，
#   **不验「能算多长」**。于是对着能吃 11 字符的后端把 2068 字符真实块
#   全截到 800 跑，**跑 3 小时才发现 75% 剩余量是废向量**。
#
# ⚠ 判据不能复刻 SQL；它打桩 `embed_one` 的 `clipped_at` 返回值，
#   调生产的 `probe_long_chunk_capacity`，验「真截断(clipped_at<len)」
#   与「没截断」两条分支各自报对结论。

def _bf_module2():
    return _bf_module()


def test_K3_长块会被截断时必须报出来(tmp_path, monkeypatch):
    """后端把长块截到 800 ⇒ 必须**明说会截断**（而不是报「通过」）。"""
    import sqlite3
    m = _bf_module()
    db = tmp_path / "cap.db"
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE chunks (id INTEGER PRIMARY KEY, text TEXT)")
    conn.execute("INSERT INTO chunks(id,text) VALUES (1,?)", ("真" * 3000,))
    conn.commit()

    import core.embed_limits as real
    def truncating(url, model, text, timeout=120, oai=False, **kw):
        return [0.0] * 4, 800, ""      # 截到 800（< len(text)=3000）
    monkeypatch.setattr(real, "embed_one", truncating)
    lines = m.probe_long_chunk_capacity("http://x", "bge-m3", True, 60, conn)
    conn.close()
    txt = "\n".join(lines)
    assert "会截断" in txt, txt
    assert "800" in txt, txt
    assert "整条通过" not in txt, "⚠ 明明截断了却报通过 —— 判据反了"


def test_K4_长块不截断时必须报通过(tmp_path, monkeypatch):
    """`-ub 2048` 实例长块整条过 ⇒ 报「通过」，**不得**误报会截断。"""
    import sqlite3
    m = _bf_module()
    db = tmp_path / "cap2.db"
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE chunks (id INTEGER PRIMARY KEY, text TEXT)")
    conn.execute("INSERT INTO chunks(id,text) VALUES (1,?)", ("真" * 3000,))
    conn.commit()

    import core.embed_limits as real
    def notrunc(url, model, text, timeout=120, oai=False, **kw):
        return [0.0] * 4, 8000, ""     # clipped_at >= len(text) ⇒ 没截断
    monkeypatch.setattr(real, "embed_one", notrunc)
    lines = m.probe_long_chunk_capacity("http://x", "bge-m3", True, 60, conn)
    conn.close()
    txt = "\n".join(lines)
    assert "整条通过" in txt, txt
    assert "会截断" not in txt, "⚠ 没截断却报会截断 —— 判据反了（假警报）"
