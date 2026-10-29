"""挑一个空闲端口（给 start.bat 用）。

Streamlit 默认 8501，被占用时会直接报错退出——对评审机来说这就是"打不开"。
这里按 8501→8510 顺序探测，输出第一个能 bind 的端口。
"""

from __future__ import annotations

import socket

CANDIDATES = range(8501, 8511)


def pick_port() -> int:
    for port in CANDIDATES:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind(("127.0.0.1", port))
            except OSError:
                continue
            return port
    return 8511


if __name__ == "__main__":
    print(pick_port())
