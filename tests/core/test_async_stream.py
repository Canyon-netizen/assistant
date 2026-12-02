"""真实线程与有限队列：保序、背压、错误、取消和资源收尾。"""
import asyncio
import threading
import pytest
from core.async_stream import stream_in_thread, StreamControl, _WORKERS


async def settled():
    pending = list(_WORKERS)
    if pending: await asyncio.wait_for(asyncio.gather(*pending), 2)
    await asyncio.sleep(0)


def test_all_fragments_and_usage_survive_slow_consumer_in_order():
    values=[{'text':str(i),'thinking':str(i % 3)} for i in range(100)] + [{'usage': {'completion_tokens':100}}]
    async def go():
        got=[]
        async for value in stream_in_thread(lambda control: iter(values), capacity=2):
            got.append(value);await asyncio.sleep(.001)
        await settled();assert got==values and not _WORKERS
    asyncio.run(go())


def test_full_queue_applies_backpressure_and_cancel_closes_generator():
    produced=[];closed=threading.Event()
    def factory(control):
        try:
            for i in range(10000):produced.append(i);yield i
        finally:closed.set()
    async def go():
        gen=stream_in_thread(factory,capacity=2)
        assert await anext(gen)==0
        await asyncio.sleep(.03)
        assert 1 <= len(produced) <= 4, '不能在消费者暂停时把全部内容存入无界队列'
        await gen.aclose();await settled()
        assert closed.is_set() and len(produced)<=4
    asyncio.run(go())


def test_external_stop_wakes_waiting_consumer_before_blocked_producer_exits():
    reading = threading.Event()
    release = threading.Event()
    control = StreamControl()

    def factory(_):
        yield "第一段"
        reading.set()
        assert release.wait(2)
        yield "停止后不再交付"

    async def go():
        first = asyncio.Event()

        async def consume():
            received = []
            async for value in stream_in_thread(factory, capacity=1, control=control):
                received.append(value)
                first.set()
            return received

        consumer = asyncio.create_task(consume())
        try:
            await asyncio.wait_for(first.wait(), 1)
            assert await asyncio.to_thread(reading.wait, 1)
            assert not consumer.done()
            await asyncio.to_thread(control.stop)
            assert await asyncio.wait_for(consumer, 0.5) == ["第一段"]
        finally:
            release.set()
            await settled()

    asyncio.run(go())


def test_external_stop_exits_with_full_queue():
    full = threading.Event()
    control = StreamControl()

    def factory(_):
        yield "已读取"
        yield "尚在队列"
        full.set()
        yield "等待入队"

    async def go():
        stream = stream_in_thread(factory, capacity=1, control=control)
        try:
            assert await anext(stream) == "已读取"
            assert await asyncio.to_thread(full.wait, 1)
            control.stop()
            with pytest.raises(StopAsyncIteration):
                await asyncio.wait_for(anext(stream), 0.5)
        finally:
            await stream.aclose()
            await settled()

    asyncio.run(go())


def test_error_after_partial_content_is_forwarded_once_and_closed():
    closed=threading.Event()
    def factory(control):
        try:yield '保留';raise OSError('读取中断')
        finally:closed.set()
    async def go():
        gen=stream_in_thread(factory)
        assert await anext(gen)=='保留'
        with pytest.raises(OSError,match='读取中断'):await anext(gen)
        await settled();assert closed.is_set()
    asyncio.run(go())


def test_close_error_ends_consumer_instead_of_waiting_forever():
    class Iterator:
        def __iter__(self):return self
        def __next__(self):raise StopIteration
        def close(self):raise RuntimeError('关闭失败')
    async def go():
        with pytest.raises(RuntimeError,match='关闭失败'):
            await asyncio.wait_for(anext(stream_in_thread(lambda control:Iterator())),1)
        await settled()
    asyncio.run(go())


@pytest.mark.parametrize('failed', [False, True])
def test_terminal_event_cleans_worker_before_caller_closes_loop(failed):
    """调用方收到终态就关闭事件循环，不额外等待私有后台任务。"""
    closed=threading.Event()
    def factory(control):
        try:
            yield '保留'
            if failed:raise OSError('读取中断')
        finally:closed.set()
    async def go():
        gen=stream_in_thread(factory)
        assert await anext(gen)=='保留'
        if failed:
            with pytest.raises(OSError,match='读取中断'):await anext(gen)
        else:
            with pytest.raises(StopAsyncIteration):await anext(gen)
        assert closed.is_set() and not _WORKERS
    for _ in range(3):
        loop=asyncio.new_event_loop()
        try:loop.run_until_complete(go())
        finally:
            loop.run_until_complete(loop.shutdown_default_executor())
            loop.close()


def test_terminal_error_does_not_wait_indefinitely_for_blocked_close():
    release=threading.Event();closing=threading.Event()
    class Iterator:
        def __iter__(self):return self
        def __next__(self):raise OSError('读取中断')
        def close(self):closing.set();assert release.wait(2)
    async def go():
        try:
            with pytest.raises(OSError,match='读取中断'):
                await asyncio.wait_for(anext(stream_in_thread(lambda c:Iterator())),.9)
            assert closing.is_set()
        finally:release.set();await settled()
        assert not _WORKERS
    asyncio.run(go())


@pytest.mark.parametrize('capacity',[0,-1,True,1.2,None])
def test_invalid_capacity_is_rejected(capacity):
    async def go():
        with pytest.raises(ValueError):await anext(stream_in_thread(lambda c:iter([]),capacity=capacity))
    asyncio.run(go())
