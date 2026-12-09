"""embedding 调用的截断与错误分类 —— 2026-10-06 之前**一条判据都没有**。

## 缺口是怎么被撞出来的

真机查「ollama 能不能用」，一路量到底，发现两件事：

1. **llama-server 把 `n_batch` 压到 `n_ubatch=512`**，于是
   `input (601 tokens) is too large to process` 是个 500 而不是向量。
2. 查截断口径时发现**同一个上限散在三处、三个数**：

   | 位置 | 写的 | 实测 |
   |---|---|---|
   | `indexer/pipeline.py` | `t[:6000]` | 6000 ≫ 实际上限 |
   | `indexer/search.py` | `query[:2000]` | 靠查询短才没炸 |
   | `scripts/papers/backfill_embeddings.py` | **没有截断** | 9.8% 的块直接 500 |

⇒ 而 `backfill_embeddings.py` 的批处理是 `except: n_err += len(part); continue`
—— **长块被计入「失败」然后继续下一批**，跑完打印得像成功了。
那 4600 条（9.8%）于是永远缺向量，语义检索对它们静默失效。

「入库成功 ≠ 能被检索到」这一族又来了一次。

## 本文件守什么

`core/embed_limits.py` 的三件事，每一件都有变异的余地：

1. **阶梯降级**（不是一刀切的常量）
2. **六类错误分类**，尤其「GPU 崩了伪装成 out of memory」那一条
3. **不静默丢内容** —— 截断了要说截到了哪一级
"""
import json
import urllib.error
import urllib.request
from unittest.mock import MagicMock

import pytest

from core import embed_limits as E


def _mock_http_response(status, body):
    response = MagicMock(status=status, reason="backend response", headers={})
    response.__enter__.return_value = response
    response.read.return_value = body
    return response


def _reject_urllib(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("loopback request reached urllib's proxy-aware opener")

    monkeypatch.setattr(urllib.request, "urlopen", unexpected)


def test_loopback_detection_bypasses_opener_and_preserves_404_fallback(monkeypatch):
    _reject_urllib(monkeypatch)
    constructor = MagicMock()
    connection = constructor.return_value
    connection.getresponse.side_effect = [
        _mock_http_response(404, b'{"error":"no tags"}'),
        _mock_http_response(200, b'{"status":"ok"}'),
        _mock_http_response(200, b'{"models":[{"name":"test-embedding"}]}'),
    ]
    monkeypatch.setattr(E.http.client, "HTTPConnection", constructor)
    backend = E.detect_backend("http://127.7.0.2:11450/services/embed", timeout=5)
    assert (backend.kind, backend.endpoint, backend.models) == (
        "llama-server", "/v1/embeddings", ["test-embedding"],
    )
    assert [call.args for call in constructor.call_args_list] == [("127.7.0.2", 11450)] * 3
    assert [call.kwargs for call in constructor.call_args_list] == [{"timeout": 5}] * 3
    assert [call.args for call in connection.request.call_args_list] == [
        ("GET", "/services/embed/api/tags"),
        ("GET", "/services/embed/health"),
        ("GET", "/services/embed/v1/models"),
    ]
    assert connection.close.call_count == 3


def test_loopback_https_embedding_preserves_query_timeout_and_error_body(monkeypatch):
    _reject_urllib(monkeypatch)
    constructor = MagicMock()
    connection = constructor.return_value
    connection.getresponse.side_effect = [
        _mock_http_response(500, b'{"error":"input is too large"}'),
        _mock_http_response(200, b'{"embedding":[0.25,0.75]}'),
    ]
    monkeypatch.setattr(E.http.client, "HTTPSConnection", constructor)
    vector, clipped, error = E.embed_one(
        "https://[::1]:4431/embed?request=local%2Bprobe", "test-embedding", "abcdefghij",
        timeout=9, ladder=(10, 4),
    )
    assert (vector, clipped, error) == ([0.25, 0.75], 4, "")
    constructor.assert_called_with("::1", 4431, timeout=9)
    requests = connection.request.call_args_list
    assert [request.args for request in requests] == [("POST", "/embed?request=local%2Bprobe")] * 2
    assert [json.loads(request.kwargs["body"])["prompt"] for request in requests] == ["abcdefghij", "abcd"]
    assert all(request.kwargs["headers"]["Content-type"] == "application/json" for request in requests)
    assert connection.close.call_count == 2


def test_remote_embedding_keeps_normal_url_opener(monkeypatch):
    constructor = MagicMock(side_effect=AssertionError("remote endpoint used direct loopback transport"))
    monkeypatch.setattr(E.http.client, "HTTPSConnection", constructor)
    opener = MagicMock(return_value=_mock_http_response(200, b'{"embedding":[0.5]}'))
    monkeypatch.setattr(urllib.request, "urlopen", opener)
    url = "https://localhost.embedding.example.invalid/api/embeddings?tenant=example"
    assert E.embed_one(url, "test-embedding", "hello", timeout=11) == ([0.5], E.TRUNCATION_LADDER[0], "")
    req = opener.call_args.args[0]
    assert req.full_url == url and req.get_method() == "POST"
    assert opener.call_args.kwargs == {"timeout": 11}
    constructor.assert_not_called()


def test_search_discovers_local_backend_without_proxy(monkeypatch):
    from indexer import search

    _reject_urllib(monkeypatch)
    constructor = MagicMock()
    connection = constructor.return_value
    connection.getresponse.side_effect = [
        _mock_http_response(404, b"not a health endpoint"),
        _mock_http_response(200, b'{"status":"ok"}'),
    ]
    monkeypatch.setattr(E.http.client, "HTTPConnection", constructor)
    assert not search._embed_endpoint_alive("http://localhost:11450/prefix/", timeout=1.25)
    assert search._embed_endpoint_alive("http://localhost:11450/prefix/", timeout=1.25)
    constructor.assert_called_with("localhost", 11450, timeout=1.25)
    assert [call.args for call in connection.request.call_args_list] == [("GET", "/prefix/health")] * 2
    assert connection.close.call_count == 2


def _http_error(status: int, body: str) -> urllib.error.HTTPError:
    import io
    return urllib.error.HTTPError(
        "http://x/api/embeddings", status, "err", {},
        io.BytesIO(body.encode("utf-8")))


# ══════════════════════════════════════════════════════════
# 1. 错误分类：六类必须互不串味
# ══════════════════════════════════════════════════════════

# ⚠ 这三条原话**逐字来自实测**（不是从文档抄的），
#   分类器认不认它们，就是它有没有在真机上被验过的唯一凭据。
REAL_TOO_LARGE = (
    "llama-server: embeddings enabled with n_batch (2048) > n_ubatch (512) "
    "… E send_error: input (601 tokens) is too large to process. "
    "increase the physical batch size (current batch size: 512)")
REAL_GPU_OOM = (
    "llama-server process has terminated: exit status 1: error: failed to create "
    "command queue error: failed to allocate context "
    "ggml_backend_metal_buffer_type_alloc_buffer: failed to allocate Metal buffer "
    "of 4096 bytes (out of memory) error loading model: unable to allocate "
    "MTL0_Private buffer of size 4096")


def test_real_too_large_message_is_classified_as_too_large():
    assert E.classify_error(RuntimeError(REAL_TOO_LARGE)) == "too_large", \
        "实测那句『too large / batch size』认不出来 ⇒ 阶梯降级不会触发"


def test_real_gpu_oom_is_load_failed_not_too_large():
    """⚠⚠ 本文件最要紧的一条。

    实测真机（两条独立证据：自编 ObjC 探针 `MTLCreateSystemDefaultDevice()`
    返回 NULL、`llama-server --list-devices` 一个 Metal 设备都没有）证明：
    那句 "out of memory / 4096 bytes" 是 **GPU 崩溃的伪装**。
    设备为 NULL 时每次分配都立刻失败，llama.cpp 把最后一次**极小的**
    分配连同 "out of memory" 报出来。

    ⇒ 它必须被归成 `load_failed`。
    **绝不能**归成 `too_large`：那会让阶梯降级一直往下截，
    最后报「文本太长」，而真因（GPU 拿不到）一次也没被说中。
    """
    assert E.classify_error(RuntimeError(REAL_GPU_OOM)) == "load_failed"


def test_gpu_failure_is_recognized_as_gpu_not_just_load_failed():
    assert E.looks_like_gpu_failure(REAL_GPU_OOM) is True
    # ⚠ 否定控制：普通 OOM（真·内存不够）**不能**被当成 GPU 问题
    assert E.looks_like_gpu_failure(
        "Error: could not allocate memory for model of size 20GB") is False


def test_connection_refused_is_unavailable():
    assert E.classify_error(urllib.error.URLError(ConnectionRefusedError())) \
        == "unavailable"
    assert E.classify_error(RuntimeError("Connection refused")) == "unavailable"


def test_missing_model_is_unknown_model():
    assert E.classify_error(
        _http_error(404, '{"error":"model \'bge-m3\' not found"}')) \
        == "unknown_model"


def test_unclassifiable_is_other_never_silently_too_large():
    """⚠ 认不出来就说认不出来 —— 不许默认往「模型太大」上靠。"""
    assert E.classify_error(RuntimeError("什么鬼")) == "other"
    assert E.classify_error(RuntimeError("Error: something entirely new")) == "other"


def test_is_too_large_never_matches_out_of_memory():
    """⚠ 变异防线：`is_too_large` 认 out of memory ⇒ 真 GPU 崩溃会被
    当成「文本太长」一直降级重试 4 次，最后报一个错的原因。"""
    assert E.is_too_large(REAL_GPU_OOM) is False, \
        "GPU 崩溃被当成『文本太长』⇒ 阶梯降级会白降 4 次还报错原因"


# ══════════════════════════════════════════════════════════
# 2. 阶梯降级
# ══════════════════════════════════════════════════════════

def test_ladder_is_monotonically_decreasing():
    """阶梯必须从大到小。顺序反了 = 先用小值再试大值，白丢信息。"""
    L = E.TRUNCATION_LADDER
    assert list(L) == sorted(L, reverse=True), f"阶梯顺序错：{L}"


def test_clip_keeps_head():
    assert E.clip("x" * 5000, 1800) == "x" * 1800
    assert E.clip("short", 1800) == "short"
    assert E.clip("anything", 0) == "anything", "0 应当表示不截"


class _FakeBackend:
    """按「每条的实际字符数」决定成败的假后端。"""

    def __init__(self, max_chars: int):
        self.max_chars = max_chars
        self.seen = []

    def post(self, url, payload, timeout):
        prompt = payload["prompt"]
        self.seen.append(len(prompt))
        if len(prompt) > self.max_chars:
            raise _http_error(500, '{"error":"input is too large to process '
                                  '(current batch size: 512)"}')
        return {"embedding": [0.1] * 1024}


def test_embed_one_falls_down_ladder_only_when_needed(monkeypatch):
    """超长文本才降级；不超的原样送出，不白丢信息。"""
    fake = _FakeBackend(max_chars=2000)
    monkeypatch.setattr(E, "_post", fake.post)

    # ① 恰好在限内 ⇒ 一级就过，且**没有**发生截断
    v, clipped, err = E.embed_one("u", "bge-m3", "a" * 1500)
    assert v is not None and err == ""
    assert clipped == E.TRUNCATION_LADDER[0], \
        "没超限却报截断了 —— 白丢信息"
    assert fake.seen == [1500], "原样送出的长度不对：%r" % fake.seen

    # ② 超长 ⇒ 降到某一级才算过
    fake.seen.clear()
    v, clipped, err = E.embed_one("u", "bge-m3", "a" * 5000)
    assert v is not None, f"阶梯降级后应当成功，实际 {err}"
    assert clipped < E.TRUNCATION_LADDER[0], "超长文本没有被截"
    assert fake.seen[-1] == clipped


def test_embed_one_does_not_retry_when_failure_is_not_too_large(monkeypatch):
    """⚠ 不是「太长」就别重试 —— 否则 GPU 崩了会被重试 4 次，
    每次都报同一个错，白等 4 个 timeout。"""
    calls = []

    def _boom(url, payload, timeout):
        calls.append(1)
        raise _http_error(500, json.dumps({"error": REAL_GPU_OOM}))

    monkeypatch.setattr(E, "_post", _boom)
    v, _c, err = E.embed_one("u", "bge-m3", "short text")
    assert v is None
    assert len(calls) == 1, f"非 too_large 错误被重试了 {len(calls)} 次"
    assert "Metal" in err or "out of memory" in err.lower(), \
        f"失败时必须把后端原话带出来：{err}"


def test_embed_one_returns_backend_wording_on_failure(monkeypatch):
    """失败时给的是**后端原话**，不是我们自己编的概括。"""
    monkeypatch.setattr(E, "_post", lambda u, p, t: (_ for _ in ()).throw(
        _http_error(500, '{"error":"exact backend wording 12345"}')))
    _v, _c, err = E.embed_one("u", "bge-m3", "x")
    assert "exact backend wording 12345" in err


# ══════════════════════════════════════════════════════════
# 3. 三处调用点必须真的走这个口径
# ══════════════════════════════════════════════════════════

def test_no_call_site_keeps_its_own_truncation_number():
    """⚠ 同一个上限散在三处三个数（6000 / 2000 / 没有）——
    那个「没有」正是 9.8% 块静默失败的原因。判据钉住它们**都走共享口径**。

    ⚠⚠ 这条判据的第一版是 `assert "t[:6000]" not in src`，
    于是**当场判红** —— 而那不是回归，是我自己为了说明历史而在
    docstring 里写了 `t[:6000]`。文字匹配分不清「代码」与「注释里提到它」，
    这与本项目记过的老毛病同族（`pat.search` 把注释当成已接线）。
    ⇒ 改用 **AST**：只认真的下标表达式，注释与 docstring 一律不算。

    ## ⚠⚠ 2026-10-09：第三次收窄——排除**异常消息**的截断
    前两次收窄（全文 → 具体函数）都只管住了「**在哪个文件/函数里**」，
    没管住「**切的是不是要送进后端的文本**」。于是抓到
    `indexer/search.py:1776` 的 `str(e)[:120]` ——
    那是把**异常消息**截短好塞进 `_vector_error` 给人看的，
    它**从不发给嵌入后端**，与「嵌入输入的截断上限只能来自
    `core.embed_limits`」这条性质毫无关系。

    ⇒ 现在按**被切对象是不是异常**来豁免：`except ... as e` 处理器里
      对 `e`（或 `str(e)`）的切片一律不算。
      这不是「给测试开后门」：那个值的去向是**日志字符串**，
      它的长度上限归日志口径管，不归 embed_limits 管。

    ⚠ 豁免只认**处理器里 `as` 出来的那个名字**，
      不认「在 except 里随便切个变量」——
      后者仍然会被抓住（那才可能真的是把输入切短后重试）。
    """
    import ast
    import pathlib
    root = pathlib.Path(__file__).resolve().parents[2]
    for rel in ("indexer/pipeline.py", "indexer/search.py",
                "scripts/papers/backfill_embeddings.py"):
        path = root / rel
        src = path.read_text()
        assert "from core.embed_limits import" in src, \
            f"{rel} 还在自己写截断 —— 上限又散开一处"
        tree = ast.parse(src)
        # ⚠⚠ 第二版的坑：扫**整个文件**的 `x[:N]` ⇒ 当场抓到
        #   `pipeline.py:180` 的 `text[:2000]` —— 而那行是
        #   `sha256((title + text[:2000]))` 算**论文 ID** 的，
        #   与 embedding 毫无关系。
        #   ⇒ 范围收到**具体几个 embedding 函数内部**。
        #     「这个文件里不许有字符截断」是个错的要求：
        #     全文检索、存库、算指纹各有各的上限。
        targets = {"_embed", "embed_batch", "_embed_query"}
        funcs = [n for n in ast.walk(tree)
                 if isinstance(n, ast.FunctionDef) and n.name in targets]
        assert funcs, f"{rel} 里找不到 embedding 函数：{targets}"
        for fn in funcs:
            # 本函数里所有 `except ... as X` 的 X
            exc_names = set()
            for h in ast.walk(fn):
                if isinstance(h, ast.ExceptHandler):
                    nm = h.name
                    if nm is None:               # py3.11+ 的 exc_name()
                        try:
                            nm = h.exc_name()
                        except Exception:        # noqa: BLE001
                            nm = None
                    if isinstance(nm, str):
                        exc_names.add(nm)
            for node in ast.walk(fn):
                if not isinstance(node, ast.Subscript):
                    continue
                sl = node.slice
                if not (isinstance(sl, ast.Slice) and sl.upper is not None
                        and isinstance(sl.upper, ast.Constant)
                        and isinstance(sl.upper.value, int)):
                    continue
                if _slices_an_exception(node.value, exc_names):
                    continue                     # 异常消息的截断不算
                base = getattr(node.value, "id",
                               getattr(node.value, "attr", ""))
                raise AssertionError(
                    f"{rel}:{node.lineno} 的 {fn.name}() 里又出现了"
                    f"自己定的字符上限 {base}[:{sl.upper.value}]"
                    f" —— 上限必须只来自 core.embed_limits")


def _slices_an_exception(value, exc_names) -> bool:
    """这个被切的下标，切的是不是**异常对象/它的字符串**。

    认两种写法：
        `e[:120]`            base 是 Name，且在 exc_names 里
        `str(e)[:120]`       base 是 Call(func=str)，实参在 exc_names 里
    ⚠ 其它一律不算豁免 —— 宁可误报，也不要放过「在 except 里切输入」。
    """
    import ast
    if isinstance(value, ast.Name):
        return value.id in exc_names
    if isinstance(value, ast.Call) and isinstance(value.func, ast.Name) \
            and value.func.id == "str" and value.args:
        a = value.args[0]
        return isinstance(a, ast.Name) and a.id in exc_names
    return False


def test_backfill_reports_truncation_instead_of_silently_dropping():
    """⚠ backfill 的批处理原来**一个字符都没截**，
    9.8% 的块 500 后被 `except: n_err += len(part); continue` 吃掉。
    截断了必须说出来。"""
    import pathlib
    root = pathlib.Path(__file__).resolve().parents[2]
    src = (root / "scripts/papers/backfill_embeddings.py").read_text()
    assert "被截到" in src, "backfill 截断了却不说 —— 那就是静默丢内容"
    assert "TRUNCATION_LADDER" in src, "批量路径没走阶梯降级"


# ══════════════════════════════════════════════════════════
# 4. 探针：四种状态要分得开
# ══════════════════════════════════════════════════════════

def test_probe_reports_unavailable_when_service_down(monkeypatch):
    from app.backend import installer as I
    monkeypatch.setattr(E, "open_embed_request", lambda *a, **k: (_ for _ in ()).throw(
        urllib.error.URLError(ConnectionRefusedError())))
    r = I.probe_embed_backend("http://127.0.0.1:11434", "bge-m3", timeout=5)
    assert r["state"] == "unavailable", r
    assert r["fix"], "服务没起必须给出怎么起"


def test_probe_reports_unknown_model_when_not_installed(monkeypatch):
    from app.backend import installer as I
    import io as _io
    resp = _io.BytesIO(json.dumps({"models": [{"name": "qwen3:8b"}]}).encode())

    class R:
        def read(self): return resp.read()
        def __enter__(self): return self
        def __exit__(self, *a): return False

    monkeypatch.setattr(E, "open_embed_request", lambda *a, **k: R())
    r = I.probe_embed_backend("http://127.0.0.1:11434", "bge-m3", timeout=5)
    assert r["state"] == "unknown_model", r
    assert "ollama pull" in r["fix"], r


def test_probe_flags_gpu_failure_and_denies_the_wrong_fix(monkeypatch):
    """⚠⚠ 探针最贵的一次误导就在这里。

    「out of memory」若原样透给用户，他会去换更小的模型 / 调 num_ctx ——
    实测那两条**全都无效**，而真因（GPU 拿不到）一次也没被说中。
    ⇒ 必须 `gpu_failure=True`，且 `fix` 里**明确否掉**换小模型这条路。
    """
    from app.backend import installer as I
    import io as _io

    resp = _io.BytesIO(json.dumps({"models": [{"name": "bge-m3:latest"}]}).encode())

    class R:
        def read(self): return resp.read()
        def __enter__(self): return self
        def __exit__(self, *a): return False

    monkeypatch.setattr(E, "open_embed_request", lambda *a, **k: R())
    monkeypatch.setattr(E, "embed_one", lambda *a, **k: (None, 0, REAL_GPU_OOM))
    r = I.probe_embed_backend("http://127.0.0.1:11434", "bge-m3", timeout=5)
    assert r["state"] == "load_failed", r
    assert r["gpu_failure"] is True, \
        f"GPU 失败没被点破，用户会去调错的东西：{r}"
    assert "不是模型太大" in r["fix"], r["fix"]


def test_probe_ok_says_backfill_still_pending(monkeypatch):
    """⚠ 探针 ok **不等于** 语义检索能用 —— 库里的向量还是空的。
    把这两件事说成一件，就是这一族里最常见的一种。"""
    from app.backend import installer as I
    import io as _io

    resp = _io.BytesIO(json.dumps({"models": [{"name": "bge-m3:latest"}]}).encode())

    class R:
        def read(self): return resp.read()
        def __enter__(self): return self
        def __exit__(self, *a): return False

    monkeypatch.setattr(E, "open_embed_request", lambda *a, **k: R())
    monkeypatch.setattr(E, "embed_one",
                        lambda *a, **k: ([0.1] * 1024, 0, ""))
    r = I.probe_embed_backend("http://127.0.0.1:11434", "bge-m3", timeout=5)
    assert r["state"] == "ok" and r["dim"] == 1024
    assert "backfill" in (r["note"] or ""), \
        f"探针 ok 之后必须说清「向量还是空的」：{r.get('note')!r}"
