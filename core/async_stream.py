"""同步模型流的有限、保序异步桥接；主动取消与读取失败分开。"""
import asyncio
from concurrent.futures import TimeoutError
import socket
import threading


class StreamStopped(Exception):
    """调用方停止接收，不能据此重发生成请求。"""


class StreamControl:
    def __init__(self):
        self.stopped = threading.Event()
        self._guard = threading.Lock()
        self._socket = None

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

    def stop(self):
        self.stopped.set()
        with self._guard:
            transport = self._socket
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

    worker = asyncio.create_task(asyncio.to_thread(produce))
    _WORKERS.add(worker)
    worker.add_done_callback(_completed)
    terminal = False
    try:
        while True:
            kind, value = await queue.get()
            if kind == "done":
                terminal = True
                break
            if kind == "error":
                terminal = True
                raise value
            yield value
    finally:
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
