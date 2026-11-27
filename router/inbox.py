"""本地收件箱；消息标记让写文件后、回填送达前的重试保持幂等。"""
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from router.records import now_ts


def prepare(state_dir, message) -> Path | None:
    """锁外准备完整临时文件；None 表示标记已存在，上次已发布过。"""
    directory = Path(state_dir)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "inbox.md"
    marker = f"<!-- message_id: {message.message_id} -->"
    try:
        content = path.read_bytes()
    except FileNotFoundError:
        content = b""
    if marker.encode("utf-8") in content.splitlines():
        return
    label = "问你" if message.purpose == "ask" else "通知"
    sent_at = message.sent_at or now_ts()
    text = (f"## {sent_at} · {label} · 工单 {(message.ticket_id or '')[:8]}\n"
            f"{marker}\n\n{message.text.replace('<!--', '&lt;!--')}\n\n")
    temporary = None
    try:
        with NamedTemporaryFile(dir=directory, prefix="inbox.md.tmp-", delete=False) as destination:
            temporary = Path(destination.name)
            destination.write(content + text.encode("utf-8"))
            destination.flush()
            os.fsync(destination.fileno())
        return temporary
    except BaseException:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
        raise


def publish(state_dir, temporary) -> None:
    """调用方在短事务内确认消息仍待送后才发布；收件箱只有常驻进程写入。"""
    if temporary is not None:
        os.replace(temporary, Path(state_dir) / "inbox.md")
