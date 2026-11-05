"""S-09：端口探测也要看"只绑在局域网地址"的监听。"""

from __future__ import annotations

import socket

from scripts.pick_port import _in_use, pick_port


def test_只绑在局域网地址上的端口也算被占用() -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("0.0.0.0", 0))
        sock.listen(1)
        port = sock.getsockname()[1]
        assert _in_use(port) is True
    finally:
        sock.close()


def test_挑出来的端口当时确实能绑() -> None:
    port = pick_port()

    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.bind(("127.0.0.1", port))
    finally:
        probe.close()
