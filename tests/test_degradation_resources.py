"""降级矩阵与资源调度的单元测试（G-008 / G-009）。"""
import sys
import threading
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from app.backend.degradation import DegradationState, Mode
from app.backend.resources import ResourceScheduler


# ────────── degradation ──────────

def test_initial_mode_normal():
    """⚠⚠⚠ **2026-10-07 改了这条断言的取值，原断言钉的是错主张。**

    原断言：``DegradationState().mode == Mode.NORMAL``。
    它断言的是「dataclass 的默认 `True` = 一切正常」——
    而那五个 `True` 的真实含义是「**还没被测出故障**」。

    生产事实（2026-10-07 实测）：**没有任何代码驱动这五个探测**
    （`start_background_probe` 只有 `tests/g9/` 调它），
    于是它们永远是默认值。同一时刻本机 ollama 实测 `URLError`，
    `/health` 却在报 `llm: true, mode: "normal"`
    —— **健康端点在自己没量过的东西上报一切正常。**

    ⇒ 新状态是 ``UNKNOWN``。「全部探测过且无故障」才给 ``NORMAL``，
      那一条由 `tests/app/test_degradation_honesty.py::
      test_负控_五个全探测过且无故障必须normal` 守着。
    """
    s = DegradationState()
    assert s.mode == Mode.UNKNOWN, (
        "新起的 DegradationState 一条探测都没跑过，"
        "报 NORMAL 就是把『没量到』说成『一切正常』")


def test_failure_needs_threshold():
    """⚠ 阈值语义不变（防单次抖动），但第一次的期望值跟着改了。

    第一次失败：**测过了、还没坏** —— 其余四个没测过 ⇒ UNKNOWN。
    第二次失败：测出故障 ⇒ RULE_ONLY（已测故障优先于未知）。
    """
    s = DegradationState()
    s.report_failure("llm")               # 第 1 次：不降级（防抖动）
    assert s.mode == Mode.UNKNOWN, s.mode.value
    s.report_failure("llm")               # 第 2 次：降级
    assert s.mode == Mode.RULE_ONLY


def test_success_resets():
    s = DegradationState()
    s.report_failure("llm")
    s.report_success("llm")
    assert s.llm is True
    s.report_failure("llm")
    # ⚠ 2026-10-07：原来这里断言 `Mode.NORMAL`（注释写「计数已清零」）。
    #   计数确实清零了，但**只有 llm 被探测过**，其余四个没测过
    #   ⇒ 新语义下是 UNKNOWN。「全绿 ⇒ NORMAL」那条由
    #   tests/app/test_degradation_honesty.py 的负控钉着。
    assert s.mode == Mode.UNKNOWN, s.mode.value


def test_mode_priority_disk_first():
    s = DegradationState()
    s.disk_ok = False
    s.llm = False
    assert s.mode == Mode.READONLY        # 磁盘优先级最高


def test_embedding_degrades_to_keyword():
    s = DegradationState()
    s.embedding = False
    assert s.mode == Mode.KEYWORD_RETRIEVAL


def test_snapshot_has_all_fields():
    s = DegradationState()
    snap = s.snapshot()
    for k in ("mode", "llm", "embedding", "network", "disk_ok", "memory_ok"):
        assert k in snap


# ────────── resource scheduler ──────────

def test_concurrency_limit():
    sched = ResourceScheduler(max_llm_concurrent=2)
    order = []

    def worker(i):
        with sched.llm_slot(timeout=5):
            order.append(("start", i))
            time.sleep(0.05)
            order.append(("end", i))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    # 检查任意时刻并发不超过 2：数 start 减 end
    cur = 0
    for action, _ in order:
        cur += 1 if action == "start" else -1
        assert cur <= 2, "并发超过上限"
    assert len([a for a, _ in order if a == "start"]) == 4   # 全部完成


def test_slot_timeout():
    sched = ResourceScheduler(max_llm_concurrent=1)
    hold = threading.Event()

    def hog():
        with sched.llm_slot(timeout=5):
            hold.wait(timeout=3)

    t = threading.Thread(target=hog, daemon=True)
    t.start()
    time.sleep(0.1)
    try:
        with sched.llm_slot(timeout=0.2):
            assert False, "应该超时"
    except TimeoutError:
        pass
    hold.set()
    t.join()


def test_mem_guard_rejects_heavy():
    sched = ResourceScheduler(mem_floor_gb=10 ** 6)   # 下限极高 → 必拒
    ok, reason = sched.can_accept(heavy=True)
    assert not ok and "内存" in reason
    ok2, _ = sched.can_accept(heavy=False)            # 轻任务不受限
    assert ok2


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-v"]))
