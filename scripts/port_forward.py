"""端口转发脚本:7860 -> 7861 (在 7860 被占用无法 kill 时使用)。

用法:
    python3 scripts/port_forward.py
"""
import socket
import threading
import logging
logger = logging.getLogger(__name__)


def forward(src: socket.socket, dst: socket.socket) -> None:
    try:
        while True:
            data = src.recv(4096)
            if not data:
                break
            dst.sendall(data)
    except Exception as _exc:
        logger.debug("Ignored error in scripts/port_forward.py:17: %s", _exc)
    finally:
        try:
            src.shutdown(socket.SHUT_RD)
        except OSError:
            pass
        try:
            dst.shutdown(socket.SHUT_WR)
        except OSError:
            pass


def handle(client: socket.socket) -> None:
    try:
        backend = socket.create_connection(("127.0.0.1", 7861), timeout=5)
        threading.Thread(target=forward, args=(client, backend), daemon=True).start()
        threading.Thread(target=forward, args=(backend, client), daemon=True).start()
    except Exception as e:
        print(f"backend connect failed: {e}")
        client.close()


def main() -> None:
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", 7860))
    server.listen(128)
    print("forwarding 127.0.0.1:7860 -> 127.0.0.1:7861")
    while True:
        client, addr = server.accept()
        threading.Thread(target=handle, args=(client,), daemon=True).start()


if __name__ == "__main__":
    main()