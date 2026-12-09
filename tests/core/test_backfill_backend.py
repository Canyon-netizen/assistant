"""`scripts/papers/backfill_embeddings.py` 的后端适配与失败粒度 —— 此前零覆盖。

## 这次改的是什么

2026-10-06 为了让「没 GPU 也能把向量补齐」，回填脚本接上了 llama-server。
接的过程中撞出三件**各自独立**的事，本文件各守一条：

1. **端点形状**：ollama 走 `/api/embeddings` + `{"prompt"}`，
   llama-server 走 `/v1/embeddings` + `{"input":[...]}`。
   实测踩过：把 ollama 的 `{"prompt":...}` 发给 llama-server，
   它回 400 `must be provided` —— 而 400 **不是「太长」**，
   所以阶梯降级会立刻停止（行为正确），错的是选错形状。

2. **后端识别只有一份实现**：脚本与 `app/backend/installer.py`
   原本各写一份识别逻辑。已收口到 `core.embed_limits.detect_backend`。

3. ⚠ **失败粒度**（最要紧的一条）：原来一批 16 条里只要有一条失败，
   `except` 就 `n_err += len(part)` —— **把 16 条全记成失败**，
   而实际只有那 1 条真的不行。
   配合「一个字符都没截断」的老问题，回填跑完打印得像成功了，
   而那批块永远缺向量。本文件钉死「失败数只算真的失败的那些」。

## 真机实测的那些原话（逐字，非文档抄写）

    llama-server /v1/embeddings + {"prompt": ...} → 400 must be provided
    /api/tags 在 llama-server 上 → 404（但 /health 是 200）
    超长输入 → input (601 tokens) is too large … current batch size: 512
"""
import ast
import io
import pathlib
import sys

import pytest


ROOT = pathlib.Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "papers" / "backfill_embeddings.py"


@pytest.fixture()
def mod(monkeypatch):
    sys_path_ok = str(ROOT) not in sys.path
    if sys_path_ok:
        sys.path.insert(0, str(ROOT))
    import importlib.util
    spec = importlib.util.spec_from_file_location("_bf_under_test", SCRIPT)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


# ══════════════════════════════════════════════════════════
# 1. 后端识别：一份实现，四种情形
# ══════════════════════════════════════════════════════════

def test_script_uses_shared_backend_detection():
    """⚠ 后端识别只在 `core.embed_limits` 里定义一份。

    第一版我在 `app/backend/installer.py` 写了一份，又在脚本里写一份 ——
    那正是本项目反复治的「同一个问题几个地方各说各话」，
    而它的代价是两边会漂成两套口径。
    """
    src = SCRIPT.read_text()
    assert "from core.embed_limits import detect_backend" in src or \
           "detect_backend as _detect" in src, \
        "脚本没用共享的 detect_backend —— 后端识别又散开一份"
    # 不许自己再打 /api/tags 认后端
    tree = ast.parse(src)
    fns = {n.name: n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
    probe = fns.get("probe_ollama")
    assert probe is not None
    probe_src = ast.get_source_segment(src, probe) or ""
    assert '"/api/tags"' not in probe_src, \
        "probe_ollama 还在自己打 /api/tags 认后端"


def test_shared_detect_distinguishes_404_from_connection_refused():
    """⚠⚠ 本轮撞到的真 bug：只打 `/api/tags`（ollama 专属）+ `except` 一把抓，
    在一个**活着的** llama-server 上拿到 404 ⇒ 报「连不上」。

    ⇒ **连上了却报连不上**：处方（去起服务）把用户带到完全错误的方向，
    而真因（你打的不是这种后端的口）一个字都没被说中。
    """
    from core.embed_limits import detect_backend
    import urllib.error, urllib.request

    class R:
        def __init__(self, payload, status=200):
            self._b = io.BytesIO(payload)
            self.status = status
        def read(self): return self._b.read()
        def __enter__(self): return self
        def __exit__(self, *a): return False

    # ① ollama：/api/tags 200
    def _path(url):
        # ⚠ `urlopen` 收到的是 **Request 对象**，不是 str ——
        #   第一版 fake 直接 `url.endswith(...)` 当场 AttributeError。
        return getattr(url, "full_url", url)

    def fake_ollama(url, timeout=None):
        assert _path(url).endswith("/api/tags"), _path(url)
        return R(json_bytes({"models": [{"name": "bge-m3:latest"}]}))
    orig = urllib.request.urlopen
    urllib.request.urlopen = fake_ollama
    try:
        be = detect_backend("http://x")
    finally:
        urllib.request.urlopen = orig
    assert be.kind == "ollama" and be.oai is False
    assert be.endpoint == "/api/embeddings"

    # ② llama-server：/api/tags 404，/health 200
    def fake_llama(url, timeout=None):
        u = _path(url)
        if u.endswith("/api/tags"):
            raise urllib.error.HTTPError(url, 404, "nf", {}, io.BytesIO(b"404"))
        if u.endswith("/health"):
            return R(b'{"status":"ok"}')
        if u.endswith("/v1/models"):
            return R(json_bytes({"models": [{"name": "/path/to/blob"}]}))
        raise urllib.error.HTTPError(u, 404, "nf", {}, io.BytesIO(b"404"))
    urllib.request.urlopen = fake_llama
    try:
        be = detect_backend("http://x")
    finally:
        urllib.request.urlopen = orig
    assert be.kind == "llama-server", f"404 不该被判成连不上：{be.kind}"
    assert be.oai is True and be.endpoint == "/v1/embeddings"

    # ③ 真连不上
    def fake_dead(url, timeout=None):
        raise urllib.error.URLError(ConnectionRefusedError())
    urllib.request.urlopen = fake_dead
    try:
        be = detect_backend("http://x")
    finally:
        urllib.request.urlopen = orig
    assert be.kind == "unavailable"


def json_bytes(o):
    import json as _j
    return _j.dumps(o).encode()


def test_model_presence_uses_backend_specific_matching():
    """⚠ llama-server 的 `/v1/models` 报的是**文件路径**不是模型名。

    拿 ollama 的「按名匹配」口径去套，会得到一句「模型不在」——
    而它就在那儿加载着。「缺失不解析成默认值」的又一形态。
    """
    from core.embed_limits import Backend, model_present
    # ollama：按名
    ok, why = model_present(Backend("ollama", "/api/embeddings", False,
                                    ["bge-m3:latest"], "names"), "bge-m3")
    assert ok is True and why == ""
    ok, why = model_present(Backend("ollama", "/api/embeddings", False,
                                    ["qwen3:8b"], "names"), "bge-m3")
    assert ok is False and "ollama pull" in why

    # llama-server：报路径 ⇒ 按「服务能起即已加载」
    ok, _ = model_present(Backend("llama-server", "/v1/embeddings", True,
                                  ["/x/blobs/sha256-abc"], "paths"), "bge-m3")
    assert ok is True, "llama-server 报文件路径，按名匹配会误报「模型不在」"


# ══════════════════════════════════════════════════════════
# 2. embed_batch：oai 分支必须打对端点
# ══════════════════════════════════════════════════════════

def test_oai_branch_uses_v1_embeddings(mod, monkeypatch):
    """⚠ llama-server 只认 `/v1/embeddings` + `{"input":[...]}`。"""
    seen = []

    def fake_embed_one(url, model, text, timeout=120, oai=False):
        seen.append((url, oai, text))
        return [0.1] * 1024, 0, ""

    monkeypatch.setattr("core.embed_limits.embed_one", fake_embed_one)
    v = mod.embed_batch("http://x", "bge-m3", ["短文本"], oai=True)
    assert len(v) == 1 and len(v[0]) == 1024
    assert seen[0][0] == "http://x/v1/embeddings", \
        f"oai 分支打错了端点：{seen[0][0]}"
    assert seen[0][1] is True


def test_ollama_branch_falls_back_to_api_embeddings(mod, monkeypatch):
    seen = []

    def fake_embed_one(url, model, text, timeout=120, oai=False):
        seen.append((url, oai))
        return [0.1] * 1024, 0, ""

    def dead_post(*a, **k):
        import urllib.error
        raise urllib.error.HTTPError("u", 500, "e", {},
                                     __import__("io").BytesIO(b"no"))

    monkeypatch.setattr("core.embed_limits.embed_one", fake_embed_one)
    monkeypatch.setattr(mod, "post_json", dead_post)
    mod.embed_batch("http://x", "bge-m3", ["短"], oai=False)
    assert any(u.endswith("/api/embeddings") for u, _ in seen), \
        "ollama 分支的回退端点不对"


# ══════════════════════════════════════════════════════════
# 3. ⚠ 失败粒度：一条长块不许带走整批
# ══════════════════════════════════════════════════════════

def test_failure_count_is_per_item_not_per_batch():
    """⚠⚠ 本文件最要紧的一条。

    原来一批 16 条里只要有一条失败，`except` 就 `n_err += len(part)`
    —— 把 16 条**全**记成失败，而实际只有 1 条真的不行。
    配合「一个字符都没截断」的老问题，回填跑完打印得像成功了。

    ⇒ 现在失败之后要**逐块重试**，只把真的失败的那些记上。
    """
    src = SCRIPT.read_text()
    tree = ast.parse(src)
    main_fn = [n for n in ast.walk(tree)
               if isinstance(n, ast.FunctionDef) and n.name == "main"][0]

    # ⚠⚠ 第一版是 `assert "n_err += len(part)" not in body`（文本匹配），
    #   当场判红 —— 而那行字出现在**我自己写的注释里**（解释这个老 bug）。
    #   这已是本轮第二次栽在同一个坑：文字匹配分不清「代码」与「提到它的注释」。
    #   ⇒ 改用 AST：只看真的 `n_err += …` 加了什么。
    for node in ast.walk(main_fn):
        if (isinstance(node, ast.AugAssign)
                and isinstance(node.target, ast.Name)
                and node.target.id == "n_err"
                and isinstance(node.op, ast.Add)):
            seg = ast.get_source_segment(src, node.value) or ""
            assert "len(part)" not in seg, \
                f"还在按整批计失败（n_err += {seg}）—— 一条长块能带走 15 条好块"

    body = ast.get_source_segment(src, main_fn) or ""
    assert "n_bad" in body, \
        "没有逐块重试的计数 —— 失败粒度仍然是「批」"
    # 且要真的把成功的写进去
    assert "INSERT OR REPLACE INTO embeddings" in body


def test_sqlite_writes_stay_on_one_thread():
    """⚠ 并发只加在**发 HTTP** 上，写库仍在一处。

    `sqlite3.Connection` 不是线程安全的；把 `conn.execute` 甩进
    `ThreadPoolExecutor` 会随机报 `ProgrammingError: SQLite objects
    created in a thread can only be used in that same thread`。

    ## ⚠⚠ 2026-10-09：这条断言原本**恒真**，是本项目记过的「恒绿」又一例
    原来找的是 `pool.map`，而 2026-10-06 起代码已改成显式 `pool.submit`
    （逐个 `result()`，某批炸了只脏自己那一格）⇒ 锚点失效，判据直接红。
    改锚点时又发现**第二个更糟的问题**：

        submitted = {id(n.args[1]) for n in pool_body}

    `pool.map(fn, xs)` 的 `args[1]` 是 **xs**、`pool.submit(fn, x)` 的
    `args[1]` 是 **x** —— 被提交进池的**可调用对象是 `args[0]`**。
    ⇒ 那个集合里装的是「可迭代对象/参数」的 id，跟 writer 的 id 比
    **永远不相等** ⇒ `assert id(writer) not in submitted` 恒真，
    **哪怕把写库函数整个塞进池子它也不会红**。

    ⇒ 现在按名字取 `args[0]`，并且**两种提交 API 都认**。
    """
    src = SCRIPT.read_text()
    tree = ast.parse(src)
    main_fn = [n for n in ast.walk(tree)
               if isinstance(n, ast.FunctionDef) and n.name == "main"][0]
    # 找提交 INSERT 的那个函数体，它必须是个普通函数（不在池里跑）
    funcs = [n for n in ast.walk(main_fn)
             if isinstance(n, ast.FunctionDef)
             and "INSERT OR REPLACE INTO embeddings" in
             (ast.get_source_segment(src, n) or "")]
    assert funcs, "找不到写库的函数"
    # ⚠⚠⚠ 第三层恒真：`ast.walk` 是**广度优先**，不是源码顺序。
    #   这里 `funcs[0]` 拿到的是 **`main` 自己** ——
    #   因为逐块兜底那段的 INSERT 直接写在 main 的函数体里（line 881）。
    #   于是 `writer.name` 是 `"main"`，而进池的永远是 `_one_batch`/`_flush`，
    #   `"main" not in submitted` **恒真**，哪怕把 `_flush` 塞进池子也不红。
    #   ⇒ 改成「**所有**内层写库函数都不许在 submitted 里」，并显式排除 main。
    writers = [f for f in funcs if f is not main_fn]
    assert writers, (
        "除了 main 自己，没有任何内层函数写 embeddings —— "
        "那么「写库在主线程」这件事就没有可校验的落点，请检查这段判据")
    writer_names = {f.name for f in writers}

    # ⚠ 两种提交 API 都要认：只认 `map` 的话，换成 `submit` 就整条空转。
    pool_calls = [n for n in ast.walk(main_fn)
                  if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                  and n.func.attr in ("map", "submit", "imap_unordered")
                  and isinstance(n.func.value, ast.Name)
                  and n.func.value.id == "pool"]
    assert pool_calls, \
        "找不到任何提交进池的调用（认 pool.map / pool.submit / pool.imap_unordered）"

    # ⚠⚠ 可调用对象在 **args[0]**，不是 args[1]。
    submitted = set()
    for n in pool_calls:
        assert n.args, "提交进池却没有可调用对象：%s" % ast.dump(n)[:120]
        fn = n.args[0]
        if isinstance(fn, ast.Name):
            submitted.add(fn.id)
        else:
            # 非名字（属性 / lambda / 调用结果）也认，用源码文本兜住
            submitted.add((ast.get_source_segment(src, fn) or "").strip())
    assert submitted, "提交进池的调用里取不到可调用对象"
    leaked = writer_names & submitted
    assert not leaked, (
        f"写库的 {sorted(leaked)}() 被塞进线程池了 —— "
        f"sqlite 连接不是线程安全的（本函数认得的写库函数：{sorted(writer_names)}）")
    # 提交批次的代码必须在主线程（with 块里）
    body = ast.get_source_segment(src, main_fn) or ""
    assert "ThreadPoolExecutor" in body
    assert "pool.map(_one_batch" in body or "pool.submit(_one_batch" in body, \
        "并发没真正用在发请求上"


def test_truncation_is_reported_not_silent():
    """⚠ 截断了要说。不静默丢内容。"""
    src = SCRIPT.read_text()
    assert "被截到" in src, "批量路径截断了却不报"


# ══════════════════════════════════════════════════════════
# 4. ⚠ 并发度：退化成 1 必须能被发现
# ══════════════════════════════════════════════════════════

def test_worker_count_is_not_silently_serial(mod):
    """⚠⚠ 变异台把 `max_workers` 改成 1 时，**一条判据都没红**。

    原因不是判据松，而是 `main()` 里内联算的 worker 数
    压根没法被单测碰到 —— 于是「并发」这件事在判据里是**不存在的**，
    退化成串行完全静默。而它正是「14 小时」与「2 小时」的区别。

    ⇒ 把并发度抽成 `worker_count()`，于是「至少并发几路」变成可断言的事实。

    ## ⚠ 2026-10-09 改过一次断言的方向（原来那条**建立在错误前提上**）
    原来写的是 `assert wc(8, 100) == 4, "8 路请求应当被槽位数（4）夹住"`。
    「槽位」是 **llama-server `--parallel N`** 的概念；本项目在 zju-46 上
    跑的是 ollama 形状的 `emb_server_v2.py`，**它没有槽位** ——
    它按 `EMB_BATCH` 攒批，**并发越高批次越容易攒满**，多发的请求正好喂满 GPU。

    真机实测（600 条真实块，只改客户端并发）：
        4 → 30s(20/s) · 8 → 20s(30/s) · 16 → 16s(38/s)
        32 → 14s(43/s) · 64/128 → 13s(46/s)
    ⇒ 原来那条断言**亲手把这个项目的吞吐夹掉了一半**，而它还绿着。
    ⇒ 现在按后端分流断言，两种后端都要钉住。
    """
    wc = mod.worker_count
    LS = "llama-server"     # 有 --parallel 槽位
    OL = "ollama"           # 无槽位，靠并发攒批

    # 通用：不许悄悄退化成串行
    assert wc(4, 100, kind=LS) == 4, "请求 4 路却给 1 路 —— 并发没了"
    assert wc(4, 100, kind=OL) == 4, "请求 4 路却给 1 路 —— 并发没了"
    assert wc(4, 2, kind=LS) == 2, "行数比并发还少时，取行数"
    assert wc(4, 2, kind=OL) == 2, "行数比并发还少时，取行数"
    assert wc(1, 100, kind=LS) == 1, "显式要 1 路就给 1 路"
    assert wc(1, 100, kind=OL) == 1, "显式要 1 路就给 1 路"
    assert wc(0, 100, kind=LS) == 1, "0 或负数不许变成 0 路（会直接卡死）"
    assert wc(0, 100, kind=OL) == 1, "0 或负数不许变成 0 路（会直接卡死）"

    # llama-server：槽位上限**保留**（那是它的真实约束）
    assert wc(8, 100, 4, LS) == 4, "llama-server 的 --parallel 槽位上限必须保留"

    # ⚠ ollama：**不许**按槽位夹。那是本项目 2026-10-09 夹掉一半吞吐的原因。
    assert wc(8, 100, 4, OL) == 8, \
        "ollama 没有槽位这回事，被 --slots 夹住就是白白丢掉一半吞吐"
    assert wc(32, 100, 4, OL) == 32, "ollama 下并发应当只受请求数与行数约束"
    # 行数仍然是大自然上限
    assert wc(32, 5, 4, OL) == 5, "行数比并发还少时仍然取行数"


def test_default_workers_is_high_enough_for_batching_backends(mod):
    """⚠ 默认并发 4 对**攒批型**后端是浪费，而且浪费得很安静。

    zju-46 上跑的是 `emb_server_v2.py`：它按 `EMB_BATCH`（默认 16）攒批，
    **并发越高、批次越容易攒满**。默认 4 意味着它永远攒不满
    ⇒ 微批机制等于没开，而 GPU 只用到一小部分。

    真机实测（600 条真实块，只改客户端并发）：
        4 → 30s(20/s) · 8 → 20s(30/s) · 16 → 16s(38/s)
        32 → 14s(43/s) · 64 → 13s(46/s) · 128 → 13s(46/s)
    32 拿到平台期的 93%，再往上没有意义。

    ⇒ 钉住「默认不低于 32」。**不是钉死 32**：平台期位置会随
      后端与卡变，但「默认明显低于攒批批量」这件事必须一直红。
    """
    src = SCRIPT.read_text()
    assert 'ap.add_argument("--workers", type=int, default=' in src, \
        "找不到 --workers 的默认值定义"
    line = [l for l in src.splitlines() if '"--workers"' in l][0]
    assert "default=32" in line, (
        "默认并发应当是 32（攒批型后端的平台期起点），现在这一行是：%s"
        % line.strip())


def test_main_detects_backend_before_computing_concurrency(mod):
    """⚠ 「按后端分流」这件事，`main()` 真的做了吗？

    `worker_count` 有 `kind` 参数还不够 —— 判据必须钉住
    **认出后端发生在算并发之前**。写成
        workers = worker_count(args.workers, len(rows), args.slots)   # 没传 kind
    的话参数会走默认 `"llama-server"`，于是**在 ollama 上仍然按槽位夹**，
    而所有单测照样绿 —— 因为它们直接调函数，没走 `main()`。
    """
    src = SCRIPT.read_text()
    tree = ast.parse(src)
    main_fn = [n for n in ast.walk(tree)
               if isinstance(n, ast.FunctionDef) and n.name == "main"][0]
    body = ast.get_source_segment(src, main_fn) or ""

    assert "worker_count(" in body, "main() 没调 worker_count"
    assert "max_workers=workers" in body, \
        "main() 没用算出来的 worker 数 —— 并发度形同虚设"
    assert '"--workers"' in src, "找不到 --workers 参数"
    assert '"--slots"' in src, "找不到 --slots 参数（后端槽位数）"

    # ⚠ 真正的新约束：必须**认出后端**再算，且把 kind 传进去
    assert "detect_backend" in body, "main() 没认后端 —— 不知道该不该按槽位夹"
    call = [n for n in ast.walk(main_fn)
            if isinstance(n, ast.Call)
            and isinstance(n.func, ast.Name) and n.func.id == "worker_count"]
    assert call, "main() 里找不到 worker_count 的调用"
    n_args = len(call[0].args) + len(call[0].keywords)
    assert n_args >= 4, (
        "worker_count 调用只有 %d 个参数 ⇒ kind 没传进去，"
        "会走默认的 llama-server 口径，在 ollama 上仍然被槽位夹" % n_args)
    # ⚠ 这里必须认 `as _detect` 那个别名：本文件是
    #   `from core.embed_limits import detect_backend as _detect`，
    #   按原名 `detect_backend` 找**永远找不到** —— 判据自己写错就红，
    #   很容易被当成「main() 确实没认后端」。
    det_names = {"detect_backend", "_detect"}
    det = [n for n in ast.walk(main_fn)
           if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
           and n.func.id in det_names]
    assert det, "main() 里没有 detect_backend/_detect 调用"
    # 认出后端的那一行，必须排在 worker_count 之前
    wc_line = call[0].lineno
    det_line = min(n.lineno for n in det)
    assert det_line < wc_line, (
        "必须先认后端再算并发：认后端在 %d 行、算并发在 %d 行"
        % (det_line, wc_line))