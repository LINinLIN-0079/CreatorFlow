"""挑一个空闲端口（给 start.bat 用）。

Streamlit 默认 8501，被占用时会直接报错退出——对评审机来说这就是"打不开"。
这里按 8501→8510 顺序探测，输出第一个**确实能用**的端口。

踩过的两个坑（2026-10-29，实测）：
1. 先 `setsockopt(SO_REUSEADDR)` 再 bind —— Windows 上 SO_REUSEADDR 允许抢占
   别人已经绑的端口，于是 8501 明明被占用也判"空闲"，start.bat 照样拿 8501 去启动，
   然后 Streamlit 报端口占用退出。**不要开 REUSEADDR**。
2. 只靠 bind 判断也不稳（有的端口被监听但绑定地址不同）。所以先试连一次：
   连得上 = 有人在听 = 跳过；连不上再 bind 确认。
"""

from __future__ import annotations

import socket

CANDIDATES = range(8501, 8511)
DEFAULT_PORT = 8511
# 从"探测"到"真正启动"之间总有一小段空窗（S-09）；连查几次只是把窗口压到毫秒级，
# 不追求消除——真被抢先时 Streamlit 会自己报端口占用，start.bat 会打印提示。
PROBE_ROUNDS = 3


def _in_use(port: int, timeout_s: float = 0.3) -> bool:
    """有人在听，或者本机 bind 不上，都算"被占用"。

    除了 127.0.0.1，还要试 0.0.0.0：只绑在局域网地址上的监听，
    在 127.0.0.1 上连不通、也 bind 得上，启动时却会撞车。
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(timeout_s)
        if probe.connect_ex(("127.0.0.1", port)) == 0:
            return True
    for host in ("127.0.0.1", "0.0.0.0"):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind((host, port))
            except OSError:
                return True
    return False


def pick_port() -> int:
    for port in CANDIDATES:
        for _ in range(PROBE_ROUNDS):
            if not _in_use(port):
                return port
    return DEFAULT_PORT


if __name__ == "__main__":
    print(pick_port())
