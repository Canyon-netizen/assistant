"""同步模型流的有限、保序异步桥接；主动取消与读取失败分开。"""
import asyncio
from concurrent.futures import TimeoutError
from inspect import Parameter, signature
import socket
import threading


class StreamStopped(Exception):
    """调用方停止接收，不能据此重发生成请求。"""


def supported_kwargs(function, options):
    """为兼容旧回调，只下发其签名能接受的关键字。"""
    try:
        params = signature(function).parameters
    except (TypeError, ValueError):
        return {}
    if any(param.kind is Parameter.VAR_KEYWORD for param in params.values()):
        return options
    return {name: value for name, value in options.items() if name in params
            and params[name].kind in (Parameter.POSITIONAL_OR_KEYWORD, Parameter.KEYWORD_ONLY)}


class StreamControl:
    def __init__(self):
        self.stopped = threading.Event()
        self._guard = threading.Lock()
        self._socket = None
        self._stop_callbacks = set()
        self._side_event_sink = None

    def bind_side_event_sink(self, sink):
        with self._guard:
            self._side_event_sink = sink

    def emit_side_event(self, item):
        with self._guard:
            sink = self._side_event_sink
        if callable(sink):
            return bool(sink(item))
        return False

    def check(self):
        if self.stopped.is_set():
            raise StreamStopped("生成已停止")

    def bind_response(self, response):
        # urllib 的响应包装随 Python 版本可能不同；不支持此结构时仍在
        # 分片边界合作式停止。绝不在事件循环调用可能等待读取锁的 close。
        raw = getattr(getattr(response, "fp", None), "raw", None)
        transport = getattr(raw, "_sock", None)
        with self._guard:
            self._socket = transport if isinstance(transport, socket.socket) else None
            stopped = self.stopped.is_set()
        if stopped:
            self.stop()

    def unbind_response(self):
        with self._guard:
            self._socket = None

    def _add_stop_callback(self, callback):
        with self._guard:
            if not self.stopped.is_set():
                self._stop_callbacks.add(callback)
                return
        callback()

    def _remove_stop_callback(self, callback):
        with self._guard:
            self._stop_callbacks.discard(callback)

    def stop(self):
        with self._guard:
            self.stopped.set()
            callbacks = tuple(self._stop_callbacks)
            self._stop_callbacks.clear()
            transport = self._socket
        for callback in callbacks:
            callback()
        if transport is not None:
            try:
                transport.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


_WORKERS = set()


def _completed(task):
    _WORKERS.discard(task)
    if not task.cancelled():
        task.exception()


async def stream_in_thread(factory, *, capacity=32, control=None):
    """factory(control) 在工作线程迭代；队列满时等待而不是丢弃增量。"""
    if type(capacity) is not int or capacity < 1:
        raise ValueError("流队列容量必须为正整数")
    control = control or StreamControl()
    loop = asyncio.get_running_loop()
    queue = asyncio.Queue(maxsize=capacity)

    def wake_consumer():
        # 队列非空时消费者已经能醒来。空队列需要一条独立于生产线程的通知。
        if queue.empty():
            queue.put_nowait(("done", None))

    def notify_stopped():
        try:
            loop.call_soon_threadsafe(wake_consumer)
        except RuntimeError:
            pass  # 事件循环已关闭

    def put(item):
        if control.stopped.is_set():
            return False
        delivery = queue.put(item)
        try:
            pending = asyncio.run_coroutine_threadsafe(delivery, loop)
        except RuntimeError:
            delivery.close()
            return False
        try:
            while not control.stopped.is_set():
                try:
                    pending.result(timeout=.05)
                    return True
                except TimeoutError:
                    pass
            return False
        finally:
            if not pending.done():
                pending.cancel()

    def produce():
        iterator = None
        try:
            control.check()
            iterator = iter(factory(control))
            while not control.stopped.is_set():
                try:
                    item = next(iterator)
                except StopIteration:
                    break
                if not put(("item", item)):
                    return
        except StreamStopped:
            pass
        except Exception as exc:
            if not put(("error", exc)):
                return
        finally:
            try:
                if iterator is not None and callable(getattr(iterator, "close", None)):
                    iterator.close()
            except Exception as exc:
                put(("error", exc))
            finally:
                put(("done", None))

    control.bind_side_event_sink(lambda item: put(("item", item)))
    control._add_stop_callback(notify_stopped)
    worker = asyncio.create_task(asyncio.to_thread(produce))
    _WORKERS.add(worker)
    worker.add_done_callback(_completed)
    terminal = False
    try:
        while not control.stopped.is_set():
            kind, value = await queue.get()
            if control.stopped.is_set():
                break
            if kind == "done":
                terminal = True
                break
            if kind == "error":
                terminal = True
                raise value
            yield value
    finally:
        control.bind_side_event_sink(None)
        control._remove_stop_callback(notify_stopped)
        control.stop()
        if terminal:
            # 终态已送达时收尾线程，避免调用方随后关闭事件循环，把已结束
            # 的任务留给其它循环。关闭响应若阻塞，仍须及时把终态交给界面。
            try:
                await asyncio.wait_for(asyncio.shield(worker), timeout=.5)
            except asyncio.TimeoutError:
                pass
            finally:
                if worker.done():
                    _completed(worker)
