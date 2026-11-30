"""科研运行的协作停止控制；不取消包装协程，不强杀正在执行的同步步骤。"""
from __future__ import annotations

import threading
import copy
import time
import uuid

from workflows.history import validate_run_id

_APPROVAL_SLOTS = threading.BoundedSemaphore(8)


class ApprovalConflict(ValueError):
    """当前运行不存在可接受这个决定的人工确认。"""


class RunControl:
    def __init__(self, run_id: str, interactive_human: bool = False):
        if type(interactive_human) is not bool:
            raise ValueError("interactive_human 须为布尔值")
        self.run_id = validate_run_id(run_id)
        self._lock = threading.Lock()
        self._condition = threading.Condition(self._lock)
        self.interactive_human = interactive_human
        self._requested = False
        self._stop_reason = ""
        self._finished = False
        self._current_step = ""
        self._approval = None
        self._approval_deadline = 0.0

    def _resolve_approval(self, state):
        self._approval.update(state=state, resolved_at=time.time())
        self._condition.notify_all()

    def wait_for_approval(self, step_id, preview, timeout, on_wait):
        if type(timeout) is not int or not 1 <= timeout <= 86400:
            raise ValueError("人工确认时限须为 1 至 86400 整数秒")
        if not _APPROVAL_SLOTS.acquire(blocking=False):
            return {"state": "unavailable", "reason": "同时等待人工确认已达 8 次，请结束已有运行后重试"}
        try:
            with self._condition:
                if self._requested or self._finished:
                    return {"state": "interrupted" if self._stop_reason == "shutdown" else "stopped"}
                if not self.interactive_human or self._current_step != step_id:
                    raise ApprovalConflict("人工确认须绑定正在执行的交互节点")
                self._approval_deadline = time.monotonic() + timeout
                self._approval = {"request_id": uuid.uuid4().hex, "step_id": step_id,
                    "state": "waiting", "requested_at": time.time(),
                    "expires_at": time.time() + timeout, "preview": copy.deepcopy(preview)}
                metadata = self._approval_metadata()
            # 发布在锁外：状态查询、停止和确认可并发，不锁住 HTTP 线程。
            on_wait(metadata)
            with self._condition:
                while self._approval["state"] == "waiting":
                    remaining = self._approval_deadline - time.monotonic()
                    if remaining <= 0:
                        self._resolve_approval("expired")
                        break
                    self._condition.wait(remaining)
                return self._approval_metadata()
        except Exception:
            with self._condition:
                if self._approval and self._approval["state"] == "waiting":
                    self._resolve_approval("unavailable")
            raise
        finally:
            _APPROVAL_SLOTS.release()

    def _approval_metadata(self):
        # 历史默认只保留决定与时间，不复制待审核的论文文本。
        return {k: v for k, v in self._approval.items() if k != "preview"}

    def decide(self, step_id, request_id, approved):
        if type(approved) is not bool:
            raise ApprovalConflict("approved 须为布尔值")
        with self._condition:
            pending = self._approval
            if (self._requested or self._finished or not pending
                    or pending["state"] != "waiting" or pending["step_id"] != step_id
                    or pending["request_id"] != request_id):
                raise ApprovalConflict("人工确认已改变或结束，请重新读取运行状态")
            if time.monotonic() >= self._approval_deadline:
                self._resolve_approval("expired")
                raise ApprovalConflict("人工确认已过期，不能继续执行")
            if approved and pending["preview"].get("blocked_reason"):
                raise ApprovalConflict(pending["preview"]["blocked_reason"])
            if approved and (pending["preview"].get("state") not in ("recorded", "partial") or "value" not in pending["preview"]):
                raise ApprovalConflict("人工确认输入预览不可用，不能同意执行")
            self._resolve_approval("approved" if approved else "rejected")
            return self._approval_metadata()

    def request_stop(self) -> bool:
        with self._lock:
            if self._finished:
                return False
            self._requested = True
            self._stop_reason = "user"
            if self._approval and self._approval["state"] == "waiting":
                self._resolve_approval("stopped")
            return True

    def interrupt_for_shutdown(self):
        with self._lock:
            if self._finished or self._requested or not self.interactive_human:
                return False
            self._requested, self._stop_reason = True, "shutdown"
            if self._approval and self._approval["state"] == "waiting":
                self._resolve_approval("interrupted")
            return True

    @property
    def stop_reason(self):
        with self._lock:
            return self._stop_reason

    def begin_step(self, step_id: str) -> bool:
        # 与请求共用锁：被接收的停止请求之后，不准放行新的步骤。
        with self._lock:
            if self._requested or self._finished:
                return False
            self._current_step = step_id
            return True

    def seal(self) -> bool:
        # 执行结束先封口，随后保存终态；迟到的停止不能篡改已完成结果。
        with self._lock:
            self._finished = True
            self._current_step = ""
            if self._approval and self._approval["state"] == "waiting":
                self._resolve_approval("stopped")
            return self._requested

    def snapshot(self) -> dict:
        with self._lock:
            return {"stop_requested": self._requested,
                    "current_step": self._current_step,
                    "finished": self._finished,
                    "approval": copy.deepcopy(self._approval) if self._approval and self._approval["state"] == "waiting" else None}


_LOCK = threading.Lock()
_ACTIVE: dict[str, RunControl] = {}


def register_run(run_id: str, interactive_human: bool = False) -> RunControl:
    control = RunControl(run_id, interactive_human)
    with _LOCK:
        if run_id in _ACTIVE:
            raise ValueError("运行 ID 已有执行中的控制器")
        _ACTIVE[run_id] = control
    return control


def release_run(control: RunControl) -> None:
    control.seal()
    with _LOCK:
        if _ACTIVE.get(control.run_id) is control:
            del _ACTIVE[control.run_id]


def request_stop(run_id: str) -> dict | None:
    with _LOCK:
        control = _ACTIVE.get(run_id)
        if control is None or not control.request_stop():
            return None
        return control.snapshot()


def control_snapshot(run_id: str) -> dict | None:
    with _LOCK:
        control = _ACTIVE.get(run_id)
        return control.snapshot() if control else None


def decide_approval(run_id, step_id, request_id, approved):
    with _LOCK:
        control = _ACTIVE.get(run_id)
    if control is None:
        raise ApprovalConflict("这条运行没有活动的人工确认；结束或重启后不能放行")
    return control.decide(step_id, request_id, approved)


def interrupt_interactive_runs():
    """关服时唤醒待确认线程，排队的交互运行也不再开始后续步骤。"""
    with _LOCK:
        controls = list(_ACTIVE.values())
    return [c.run_id for c in controls if c.interrupt_for_shutdown()]
