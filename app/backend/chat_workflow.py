"""把同步科研引擎的真实快照送入聊天；连接断开不取消底层执行。"""
import asyncio
import logging

_TASKS = set()


def _finished(task):
    _TASKS.discard(task)
    if not task.cancelled():
        # 已断开连接时仍取出异常，运行账本由引擎负责记录。
        error = task.exception()
        if error:
            logging.getLogger(__name__).warning("聊天工作流执行失败：%s", error)


async def stream_workflow(runner, name, params):
    """产出 (SSE 载荷, 终态运行对象)。中间快照只保留最新一份。"""
    loop = asyncio.get_running_loop()
    queue = asyncio.Queue(maxsize=1)
    connected = True

    def enqueue(snapshot):
        if connected:
            if queue.full():
                queue.get_nowait()
            queue.put_nowait(snapshot)

    def publish(run):
        # 立即在引擎线程复制，不能把仍在变化的 run 交给事件循环。
        snapshot = run.summary()
        if connected:
            loop.call_soon_threadsafe(enqueue, snapshot)

    task = asyncio.create_task(asyncio.to_thread(runner, name, params, on_step=publish))
    _TASKS.add(task)
    task.add_done_callback(_finished)
    waiting = None
    try:
        while not task.done():
            waiting = asyncio.create_task(queue.get())
            done, _ = await asyncio.wait((task, waiting), return_when=asyncio.FIRST_COMPLETED)
            if waiting in done:
                yield ({"type": "workflow_progress", **waiting.result()}, None)
            else:
                waiting.cancel()
                await asyncio.gather(waiting, return_exceptions=True)
            waiting = None
        run = await asyncio.shield(task)
        yield ({"type": "workflow_result", **run.summary()}, run)
    finally:
        connected = False
        if waiting is not None:
            waiting.cancel()
            await asyncio.gather(waiting, return_exceptions=True)
