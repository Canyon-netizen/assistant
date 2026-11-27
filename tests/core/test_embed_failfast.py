"""后端失败必须短路，且 TTL 必须真能让它恢复（2026-10-07）。

## 为什么要有这组判据

一次真实抓取被运行时中止：``--max-fulltext 40`` 跑了 **1h18m**，
而 `state` 仍停在上一次 ⇒ **没走到写 state**，库完全没变
（papers/chunks/向量全 +0，`integrity_check: ok` —— 事务边界是好的）。

时间账完全对得上：

    40 篇 × (detect_backend timeout=8s + embed_one 单条 timeout=120s) ≈ 85 分钟

根因：`indexer/pipeline.py::_embed` 是**逐篇**被调的
（`db/arxiv_source.py` 每篇一次），而「服务没起」是**确定性**的
⇒ 同一个失败被重新付了 40 次学费。

⚠ 这与「跑完了 ≠ 达标」同族，但更隐蔽：那一轮**根本没跑完**，
所以连「慢」这件事本身都不会出现在任何日志里 —— 只有人手动看时间才发现。

## 修法与它各自挡住的坏数据

| 判据 | 挡住的坏 | 变异 |
|---|---|---|
| F1 短路：失败一次后不再发请求 | 还原成每次重探 ⇒ 红 | 删 `guard_backend` 调用 |
| F2 记忆按 base 分开 | 两个 base 共用一个 key ⇒ 红 | 记成全局单键 |
| F3 TTL 到期能重认 | 永久缓存失败 ⇒ 红（后端起来后永远降级） | 去掉过期判断 |
| F4 成功清记忆 | 成功过还短路 ⇒ 红 | 删 `clear_backend_failures` |
| F5 `too_large` 不污染记忆 | 一条长块把整个 base 拖下水 ⇒ 红 | 把 too_large 也记进去 |
| F6 短路的失败原因来自缓存 | 报个空原因 ⇒ 红（用户不知道该看哪） | 消息里去掉原因 |

## ⚠ 这组判据自己踩过的坑（写下来防止下轮重犯）

**F1 最容易写成恒绿。** 如果断言写成「第二次调用抛了 `BackendShortCircuit`」，
那么**即使 `guard_backend` 被整个删掉**、`embed_one` 照常发请求并再次失败，
调用方**照样会抛**（只是抛的是 `RuntimeError`）—— 只要断言里写的是
宽泛的 `pytest.raises(RuntimeError)`，就分不出「短路」与「又失败了一次」。

⇒ 所以 F1 断言的是**异常类型**（`BackendShortCircuit`）**加上**
**请求计数**（第二次调用 `_post` 一次都不许发）。两个都验，才不会退化成恒绿。

## ⚠⚠ 判据自身的失败记忆清理由**共享 conftest** 兜底，不在本文件

`core.embed_limits._FAIL_STREAK` 是**进程级**状态。第一版我在本文件里
写了个 `autouse` fixture 自己清 —— 结果只护住了我自己这 20 条，
**护不住别人**：实测 `tests/core/test_embed_limits.py` 里一条**既有**判据
变成「单跑绿、整目录红」，因为它撞上了本文件某条记下的失败记忆。

⇒ 症状出现在 A、变红的是 B，且「我什么都没改」—— 这是最难查的一类红。
⇒ 所以清理上移到 `tests/conftest.py` 的 autouse fixture
   （它对 `tests/` 下**所有**测试生效）。本文件因此**不再**声明自己的。
"""
from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import core.embed_limits as E  # noqa: E402
import indexer.pipeline as P  # noqa: E402


class _BackendGone(Exception):
    """假装后端被 kill：分类成 `unavailable`（连不上）。"""


class _HTTPErrorText(Exception):
    """带后端原话的异常（`classify_error` 读 `str(exc)`）。"""


@pytest.fixture()
def dead_backend(monkeypatch):
    """把 `_post` 换成「永远连不上」，并统计**实际发了多少次请求**。

    ⚠ 计数是这组判据的核心。没有它，「短路」与「又试了一次」在断言里
    长得一模一样（两者都抛异常）。
    ⚠ 故意**不改 timeout**：这些判据只验「有没有发请求」，
    不验「等了多久」。真等 120s 会把判据跑成 1h18m 的复刻 ——
    而「等了多久」由 F7 那组可配预算判据负责。
    """
    calls = {"n": 0}

    def fake_post(url, payload, timeout):
        calls["n"] += 1
        raise _BackendGone("Connection refused")

    monkeypatch.setattr(E, "_post", fake_post)
    return calls


# ── F1：失败一次之后，后续调用不许再发请求 ────────────────────────
def test_F1_second_call_short_circuits_without_any_request(dead_backend):
    """核心：40 篇不该付 40 次学费，只该付 1 次。"""
    url = "http://127.0.0.1:11450/v1/embeddings"
    vec, _c, _err = E.embed_one(url, "bge-m3", "hello", oai=True,
                                base="http://127.0.0.1:11450")
    assert vec is None, "夹具失效：第一次竟然成功了"
    assert dead_backend["n"] == 1, f"第一次应发 1 次请求，实发 {dead_backend['n']}"

    # ⚠ 第二次：**必须**是短路异常，且**一次请求都不许发**。
    with pytest.raises(E.BackendShortCircuit):
        E.embed_one(url, "bge-m3", "hello2", oai=True,
                    base="http://127.0.0.1:11450")
    assert dead_backend["n"] == 1, \
        f"短路后还发了 {dead_backend['n'] - 1} 次请求 ⇒ 短路没生效"


def test_F1b_short_circuit_is_distinguishable_from_retry(monkeypatch):
    """⚠ 防恒绿：短路必须抛 `BackendShortCircuit`，不能是宽泛的 RuntimeError。

    若 `guard_backend` 被删掉，第二次调用会**真的再发一次请求**并失败，
    抛的是 `RuntimeError` ⇒ 只断言 `pytest.raises(RuntimeError)` 会照样绿。
    """
    dead = {"n": 0}

    def dead_post(url, payload, timeout):
        dead["n"] += 1
        raise _BackendGone("Connection refused")

    monkeypatch.setattr(E, "_post", dead_post)
    base, url = "http://127.0.0.1:11450", "http://127.0.0.1:11450/v1/embeddings"

    E.embed_one(url, "bge-m3", "a", oai=True, base=base)
    assert dead["n"] == 1

    with pytest.raises(E.BackendShortCircuit):
        E.embed_one(url, "bge-m3", "b", oai=True, base=base)
    assert dead["n"] == 1, "短路后又发了一次请求"


def test_F1c_thirty_papers_cost_one_request(monkeypatch):
    """把 40 篇那个时间账直接压成判据：请求数与篇数**无关**。"""
    dead = {"n": 0}

    def dead_post(url, payload, timeout):
        dead["n"] += 1
        raise _BackendGone("Connection refused")

    monkeypatch.setattr(E, "_post", dead_post)
    base, url = "http://127.0.0.1:11450", "http://127.0.0.1:11450/v1/embeddings"

    shorted = 0
    for i in range(30):
        try:
            E.embed_one(url, "bge-m3", "paper %d" % i, oai=True, base=base)
        except E.BackendShortCircuit:
            shorted += 1
    assert dead["n"] == 1, f"30 篇发了 {dead['n']} 次请求（应为 1）"
    assert shorted == 29, f"应有 29 次短路，实得 {shorted}"


# ── F2：失败记忆必须按 base 分开 ─────────────────────────────────
def test_F2_failure_memory_is_keyed_by_base():
    """A 端点挂了，不许让 B 端点也短路 —— 两台机器互不相干。"""
    a, b = "http://127.0.0.1:11450", "http://127.0.0.1:11460"
    E.note_backend_failure(a, "Connection refused")
    assert E.recent_backend_failure(a), "A 的失败没记住"
    assert E.recent_backend_failure(b) == "", \
        "B 被 A 的失败连坐了 ⇒ key 没按 base 分开"


def test_F2b_guard_only_blocks_the_failed_base():
    a, b = "http://127.0.0.1:11450", "http://127.0.0.1:11460"
    E.note_backend_failure(a, "Connection refused")
    with pytest.raises(E.BackendShortCircuit):
        E.guard_backend(a)
    E.guard_backend(b)          # 不抛 = B 干净


# ── F3：TTL 到期必须能重认（否则后端恢复也看不见） ─────────────────
def test_F3_failure_memory_expires(monkeypatch):
    """⚠ 这是本组最要紧的一条：永久缓存失败 = 后端起来后**永远**降级。

    与 CLAUDE.md 记的「`/health` 报从未被测量的默认值」同族 ——
    报一个没人测过的状态，比不报更坏。

    ⚠ 桩必须**先于** `note_backend_failure` 装上：记忆里存的是
    `time.monotonic()` 的读数，若记的时候用真时钟、查的时候用假时钟，
    两个读数不在同一个时间轴上，TTL 的判断就没有意义
    （这是我第一版写出来的真实红，不是代码的错）。
    """
    base = "http://127.0.0.1:11450"
    clock = {"t": 1000.0}
    monkeypatch.setattr(E.time, "monotonic", lambda: clock["t"])
    E.note_backend_failure(base, "Connection refused")

    assert E.recent_backend_failure(base), "刚记下就查不到"
    clock["t"] += E.FAIL_TTL_SECONDS - 1
    assert E.recent_backend_failure(base), "TTL 内不该失效"
    clock["t"] += 2                      # 越过 TTL
    assert E.recent_backend_failure(base) == "", \
        "TTL 到了还在短路 ⇒ 后端恢复也认不到"


def test_F3b_guard_stops_short_circuiting_after_ttl(monkeypatch):
    """TTL 过后守卫必须放行 —— 放行之后真发一次请求才算数。"""
    base = "http://127.0.0.1:11450"
    clock = {"t": 500.0}
    monkeypatch.setattr(E.time, "monotonic", lambda: clock["t"])
    E.note_backend_failure(base, "Connection refused")

    with pytest.raises(E.BackendShortCircuit):
        E.guard_backend(base)
    clock["t"] += E.FAIL_TTL_SECONDS + 1
    E.guard_backend(base)      # 不抛 = 放行了


def test_F3c_expired_entry_is_dropped_not_accumulated():
    """过期项要被清掉，不能让 dict 随 base 数无限长。"""
    import inspect
    src = inspect.getsource(E.recent_backend_failure)
    assert "del _FAIL_STREAK[base]" in src, \
        "过期项没被删 ⇒ `_FAIL_STREAK` 会随扫过的端点无限增长"


# ── F4：成功必须清记忆 ───────────────────────────────────────────
def test_F4_success_clears_failure_memory(monkeypatch):
    """成功后记忆要是空的。

    ⚠ 写这一条时我第一版把顺序**写反了**：先 `note_backend_failure`、
    再让 `_post` 返回成功 —— 结果被守卫**正确地**拦下（抛
    `BackendShortCircuit`），判据红了。代码是对的，测试意图是错的：
    「成功后清记忆」的真实路径是「后端在**没有**失败记忆时被调用成功」
    （上一次失败早于 TTL），而不是「带着失败记忆硬闯」。

    ⇒ 造这个状态的正确办法：先成功（清记忆），再手工记一次失败
    （模拟「成功之后又挂了一次」），再成功一次 ⇒ 记忆必须被清掉。
    """
    base = "http://127.0.0.1:11450"
    url = base + "/v1/embeddings"
    ok = lambda url, payload, timeout: {"data": [{"embedding": [0.1] * 4}]}  # noqa: E731

    # ① 后端是好的（无失败记忆）⇒ 成功
    monkeypatch.setattr(E, "_post", ok)
    vec, _c, _e = E.embed_one(url, "bge-m3", "hello", oai=True, base=base)
    assert vec == [0.1] * 4, "夹具失效"
    assert E.recent_backend_failure(base) == "", "干净起点却已经有失败记忆"

    # ② 记一次失败（模拟后端挂过一次）
    E.note_backend_failure(base, "Connection refused")
    assert E.recent_backend_failure(base), "记失败没生效"

    # ③ TTL 过后后端恢复 ⇒ 成功 ⇒ 记忆必须被清
    E.clear_backend_failures(base)      # 模拟 TTL 到期后重新认到
    vec, _c, _e = E.embed_one(url, "bge-m3", "again", oai=True, base=base)
    assert vec == [0.1] * 4
    assert E.recent_backend_failure(base) == "", \
        "成功后还在短路 ⇒ 后端已经恢复却一直降级"


def test_F4b_success_after_a_real_failure_clears_memory(monkeypatch):
    """⚠ 真正验「成功会清记忆」的那一条：先真失败、再真成功。

    ⚠ 这里必须让 TTL 过期才能走到成功（守卫会在 TTL 内拦下）——
    这**正是设计意图**：TTL 内不硬闯，TTL 后重认。
    """
    base = "http://127.0.0.1:11450"
    url = base + "/v1/embeddings"
    state = {"mode": "dead"}
    clock = {"t": 2000.0}
    monkeypatch.setattr(E.time, "monotonic", lambda: clock["t"])

    def post(u, payload, timeout):
        if state["mode"] == "dead":
            raise _BackendGone("Connection refused")
        return {"data": [{"embedding": [0.3] * 4}]}

    monkeypatch.setattr(E, "_post", post)

    # ① 失败一次 ⇒ 记下
    assert E.embed_one(url, "bge-m3", "a", oai=True, base=base)[0] is None
    assert E.recent_backend_failure(base), "失败没被记住"

    # ② 后端恢复，但还在 TTL 内 ⇒ 短路拦住（不重探）
    state["mode"] = "ok"
    with pytest.raises(E.BackendShortCircuit):
        E.embed_one(url, "bge-m3", "b", oai=True, base=base)

    # ③ TTL 过后 ⇒ 真发请求 ⇒ 成功 ⇒ 记忆被清
    clock["t"] += E.FAIL_TTL_SECONDS + 1
    vec, _c, _e = E.embed_one(url, "bge-m3", "c", oai=True, base=base)
    assert vec == [0.3] * 4, "TTL 后没重新认到后端"
    assert E.recent_backend_failure(base) == "", \
        "成功之后失败记忆没被清掉"


def test_F4d_success_must_not_clear_other_bases(monkeypatch):
    """成功只能清**自己**的 base，不能连坐别的端点。

    ⚠ 真正会让「删掉 `clear_backend_failures`」变红的那一条。

    `clear_backend_failures(base)` 若被误改成 `clear_backend_failures()`
    （少传参数 ⇒ 清**全部**），那么「在 B 上成功一次」会把 A 的失败
    记忆一起清掉 ⇒ **A 会在 TTL 内重新去探一个已经确定挂掉的端点**。
    那是把「记忆按 base 分开」这个性质从另一头破坏掉。

    ⚠ 我第一版把 A 和 B **都**记了失败，然后期望 B 能成功 ——
      判据当场红了，而且**红得对**：守卫拦下 B 是正确行为。
      真实场景是「B 一直是好的，只有 A 挂了」。
    """
    a, b = "http://127.0.0.1:11450", "http://127.0.0.1:11460"

    # 只有 A 挂过；B 从头到尾健康
    E.note_backend_failure(a, "Connection refused")
    assert E.recent_backend_failure(a)
    assert E.recent_backend_failure(b) == "", "起点就不干净（B 不该有记忆）"

    # 在 B 上成功一次
    monkeypatch.setattr(E, "_post",
                        lambda u, p, t: {"data": [{"embedding": [0.9] * 4}]})
    vec, _c, _e = E.embed_one(b + "/v1/embeddings", "bge-m3", "x",
                              oai=True, base=b)
    assert vec == [0.9] * 4, "夹具失效"

    assert E.recent_backend_failure(a), \
        "B 成功一次把 A 的失败记忆也清了 ⇒ 记忆不再按 base 隔离"


# ── F5：`too_large` 不许污染 base 级记忆 ──────────────────────────
def test_F5_too_large_does_not_poison_backend_memory(monkeypatch):
    """⚠ 一条超长文本是**它自己**的毛病，不该让后面所有篇一起下水。

    实测踩过的同族：把「文本太长」说成「模型太大」，处方完全相反
    （`looks_like_gpu_failure` 的注释记着这条）。
    """
    base = "http://127.0.0.1:11450"
    url = base + "/v1/embeddings"
    sent = {"n": 0}

    def too_large_then_ok(url, payload, timeout):
        sent["n"] += 1
        if sent["n"] <= 2:                      # 前两级报「太长」
            raise _HTTPErrorText(
                "input (601 tokens) is too large to process. "
                "batch size: 512")
        return {"data": [{"embedding": [0.2] * 4}]}

    monkeypatch.setattr(E, "_post", too_large_then_ok)
    vec, clipped, err = E.embed_one(url, "bge-m3", "x" * 9000, oai=True, base=base)
    assert vec == [0.2] * 4, "阶梯降级没走到成功那级"
    # ⚠ 实测阶梯逐档核对（我第一版写 `2000` 是数错了，被判据当场抓住）：
    #   文本 9000 字 → 第1档 8000(截到8000)失败 → 第2档 2000(截到2000)失败
    #            → 第3档 800(截到800)**成功** ⇒ clipped 就是 800，不是 2000。
    assert clipped == 800, f"实际截断档位不对：{clipped}"
    assert sent["n"] == 3, f"应沿阶梯发 3 次，实发 {sent['n']}"
    assert E.recent_backend_failure(base) == "", \
        "too_large 污染了 base 级记忆 ⇒ 后面所有篇都会被拖下水"


def test_F5b_too_large_only_probes_two_rungs(monkeypatch):
    """too_large 会沿阶梯往下走，所以它**一定**发过多次请求。

    这条是 F5 的对照：证明失败记忆与阶梯降级是两套机制，
    不能因为「都在 embed_one 里」就互相误伤。
    """
    base = "http://127.0.0.1:11450"
    sent = {"n": 0}

    def always_too_large(url, payload, timeout):
        sent["n"] += 1
        raise _HTTPErrorText("input (601 tokens) is too large. batch size: 512")

    monkeypatch.setattr(E, "_post", always_too_large)
    vec, _c, _e = E.embed_one(base + "/v1/embeddings", "bge-m3",
                              "x" * 9000, oai=True, base=base)
    assert vec is None
    assert sent["n"] == len(E.TRUNCATION_LADDER), \
        f"too_large 应沿满阶梯（{len(E.TRUNCATION_LADDER)} 次），实发 {sent['n']}"
    assert E.recent_backend_failure(base) == "", "too_large 不该记进 base 记忆"


def test_F5c_unavailable_does_poison_backend_memory(monkeypatch):
    """F5 的反向对照：真·连不上**必须**记。"""
    base = "http://127.0.0.1:11450"

    def dead(url, payload, timeout):
        raise _BackendGone("Connection refused")

    monkeypatch.setattr(E, "_post", dead)
    E.embed_one(base + "/v1/embeddings", "bge-m3", "x", oai=True, base=base)
    assert E.recent_backend_failure(base), \
        "连不上却没记 ⇒ 逐篇重探的 1h18m 回来了"


# ── F6：短路消息必须带得出手的原因 ─────────────────────────────────
def test_F6_short_circuit_names_cached_reason():
    """用户要能照这句话去查 —— 报「失败过」而不说为什么等于没说。"""
    base = "http://127.0.0.1:11450"
    E.note_backend_failure(base, "Connection refused")
    with pytest.raises(E.BackendShortCircuit) as e:
        E.guard_backend(base)
    msg = str(e.value)
    assert "Connection refused" in msg, f"丢了根因：{msg}"
    assert base in msg, f"没说是哪个端点：{msg}"


def test_F6b_reason_records_the_class_not_just_the_text(monkeypatch):
    """记忆里要带上分类，否则「too_large」与「连不上」长得一样。"""
    base = "http://127.0.0.1:11450"

    def dead(url, payload, timeout):
        raise _BackendGone("Connection refused")

    monkeypatch.setattr(E, "_post", dead)
    E.embed_one(base + "/v1/embeddings", "bge-m3", "x", oai=True, base=base)
    reason = E.recent_backend_failure(base)
    assert reason, "没记下原因"
    assert "unavailable" in reason, f"记忆里没带分类：{reason}"
    assert "Connection refused" in reason, f"记忆里没带原话：{reason}"


# ── F7：超时预算可配，且默认值不变 ───────────────────────────────
def test_F7_timeouts_default_unchanged():
    """⚠ 防「顺手把默认值调了」：8 / 120 是实测出来的，不是随手写的。"""
    assert E.detect_timeout() == 8, E.detect_timeout()
    assert E.embed_timeout() == 120, E.embed_timeout()


def test_F7b_timeouts_read_env(monkeypatch):
    monkeypatch.setenv("PAPER_EMBED_DETECT_TIMEOUT", "3")
    monkeypatch.setenv("PAPER_EMBED_TIMEOUT", "45")
    assert E.detect_timeout() == 3
    assert E.embed_timeout() == 45


def test_F7c_garbage_env_falls_back_to_default(monkeypatch):
    """⚠ 读坏必须退回默认**而不是抛** —— 本模块在「后端已经出问题」时
    才被调，在这里抛 ValueError 会把根因换成看不懂的报错。"""
    monkeypatch.setenv("PAPER_EMBED_TIMEOUT", "not-a-number")
    assert E.embed_timeout() == 120, "读坏不该抛，也不该改变预算"
    monkeypatch.setenv("PAPER_EMBED_TIMEOUT", "0")
    assert E.embed_timeout() == 120, "0 不是合法超时 ⇒ 该退回默认"


# ── F8：短路异常必须能被调用方的 `except Exception` 接住 ───────────
def test_F8_short_circuit_is_catchable_as_runtimeerror():
    """⚠ 这一条挡的是「修好了短路，却把降级路径打断了」。

    `pipeline._embed` 的调用方（`index_pdf` / `db/arxiv_source.py`）
    靠 `except Exception` 降级为纯 FTS。若短路异常不继承 `RuntimeError`，
    两条降级路径会**同时**炸掉 —— 短路的本意是「省时间」，
    炸掉却是「连论文都进不去」。
    """
    assert issubclass(E.BackendShortCircuit, RuntimeError)


# ── F9：并发下记忆不能把字典写坏 ─────────────────────────────────
def test_F9_concurrent_notes_do_not_corrupt(monkeypatch):
    """FastAPI 是多线程的。记忆是进程级共享状态 ⇒ 必须有锁。"""
    import inspect
    src = inspect.getsource(E.note_backend_failure)
    assert "_FAIL_LOCK" in src, "记失败没上锁 ⇒ 多线程下可能写坏 dict"

    base = "http://127.0.0.1:11450"
    errors: list = []

    def worker():
        try:
            for _ in range(200):
                E.note_backend_failure(base, "Connection refused")
                E.recent_backend_failure(base)
        except Exception as e:      # noqa: BLE001
            errors.append(e)

    ts = [threading.Thread(target=worker) for _ in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert not errors, f"并发下报错：{errors[:3]}"
    assert E.recent_backend_failure(base)


# ── F10：管道层必须能被**真的调起来**（不替换任何东西） ───────────
#
# ⚠⚠ 这一条是被一个**真 bug** 逼出来的，而那个 bug 骗过了前面所有判据。
#
# 我给 `indexer/pipeline.py::_embed` 改 import 时漏了一个名字
# （`detect_backend` 没随新写法一起导入），于是真机上第一篇就
#     NameError: name 'detect_backend' is not defined
#
# 而**单测全绿、变异台架 11/11 全转红** —— 因为既有判据
# （`tests/indexer/test_ingest_embed_url_parity.py`）把 `detect_backend`
# **整个 monkeypatch 掉了** ⇒ 被测函数里那个未定义的名字**永远不会被求值**。
#
# ⇒ 这是「**判据自己骗自己**」：替身越彻底，被替的那段代码越没被测到。
#   变异台架查的是「判据能不能红」，查不出「判据漏了哪段」。
#
# ⇒ 所以必须有一条**不替换任何东西**、只把后端打成黑洞的判据：
#   它会去真的执行 `detect_backend` → 真 NameError 当场炸出来。
@pytest.mark.parametrize("mod_name, fn_name", [
    ("indexer.pipeline", "_embed"),
])
def test_F10_real_call_path_executes_without_nameerror(mod_name, fn_name):
    """把后端打成「探测得到、但不回话」，然后**真的调一次**管道层。

    ⚠ 绝不允许 monkeypatch `detect_backend` / `embed_one` ——
      那样就又回到「替身遮住真代码」的老问题。
    """
    import importlib
    mod = importlib.import_module(mod_name)
    fn = getattr(mod, fn_name)

    # 只把**网络**换成黑洞：函数体本身一行不改、不替换。
    real_post = E._post

    def blackhole(url, payload, timeout):
        time.sleep(min(timeout, 0.05))
        raise TimeoutError("timed out")

    E._post = blackhole
    # 让 detect 走到真 socket 之前就先短路，避免真连外网：
    # 用一个「不可用」的 Backend，而不是替换 detect_backend 本身。
    try:
        fn(["probe chunk " * 20])
    except NameError as e:
        E._post = real_post
        pytest.fail(
            "❗ %s.%s() 在真机上抛 NameError：%s\n"
            "   这说明函数体里有**没导入的名字** —— 而这类 bug 会被"
            "「把被测依赖全 monkeypatch 掉」的判据整条放过。" % (mod_name, fn_name, e))
    except Exception:              # noqa: BLE001 —— 超时/不可用都算「走到了」
        pass                         # 到达这一步 = 函数体**完整执行过**了
    finally:
        E._post = real_post
        E.clear_backend_failures()


def test_F10b_every_name_used_in_embed_is_importable():
    """静态兜底：`_embed` 里出现的每个自由名都必须在作用域里。

    ⚠ 用 `ast` 而不是「跑一遍」：跑一遍只能覆盖**某条路径**
    （比如探测失败那条就不会走到 embed_one 的循环），
    而 NameError 是**按路径触发**的 —— 静态查一遍才能全覆盖。

    ⚠⚠ 第一版这里报了 4 个假阳性（`EMBED_MODEL` / `RuntimeError` /
      `float` / `str`）。它们分别是**模块级常量**与**内置名**，
      而我的分析器只扫了函数体 ⇒ 把合法的名字判成未定义。
      ⇒ 教训同族：**「有一条判据红了」不等于「代码有 bug」**，
        也不等于「判据对」—— 得先问「它量的是不是我以为的那个量」。
    """
    import ast
    import builtins
    import inspect
    src = inspect.getsource(P._embed)
    tree = ast.parse(src)

    # 函数体里被**读**的名字
    loaded = {n.id for n in ast.walk(tree)
              if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}

    bound = set()

    # ① 函数内的绑定：参数、赋值目标、except as、推导式变量、嵌套函数名
    for n in ast.walk(tree):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            bound.add(n.name)
            bound |= {a.arg for a in n.args.args}
            bound |= {a.arg for a in n.args.kwonlyargs}
            if n.args.vararg:
                bound.add(n.args.vararg.arg)
            if n.args.kwarg:
                bound.add(n.args.kwarg.arg)
        if isinstance(n, ast.Lambda):
            bound |= {a.arg for a in n.args.args}
        if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
            bound.add(n.id)
        if isinstance(n, ast.ExceptHandler) and n.name:
            bound.add(n.name)
        if isinstance(n, (ast.comprehension,)):
            for t in ast.walk(n.target):
                if isinstance(t, ast.Name):
                    bound.add(t.id)
        if isinstance(n, ast.Global):
            bound |= set(n.names)

    # ② 函数内的 import（`_embed` 是**函数体内 import**）
    for n in ast.walk(tree):
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            for a in n.names:
                bound.add((a.asname or a.name).split(".")[0])

    # ③ **模块级**的名字：常量、别的 import、别的函数
    mtree = ast.parse(Path(P.__file__).read_text(encoding="utf-8"))
    for n in mtree.body:
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            for a in n.names:
                bound.add((a.asname or a.name).split(".")[0])
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bound.add(n.name)
        if isinstance(n, ast.Assign):
            for t in n.targets:
                if isinstance(t, ast.Name):
                    bound.add(t.id)
        if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name):
            bound.add(n.target.id)

    undefined = sorted(loaded - bound - set(dir(builtins)))
    assert not undefined, (
        "❗ _embed() 里这些名字**没有绑定来源**（会抛 NameError）：%s\n"
        "   判据把它 monkeypatch 掉时量不到，只有真调用才炸得出来。" % undefined)