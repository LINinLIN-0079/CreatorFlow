"""交付包的"能不能双击跑起来"这一层。

真实教训（2026-10-29）：`start.bat` 被换行归一化成 LF-only，用户双击直接没反应——
`cmd.exe` 解析 LF-only 的批处理会失败，而 pytest/覆盖率/a-packaging 全绿，因为
没有任何一条用例看的是"文件字节"而不是"Python 行为"。
"""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT_SUFFIXES = (".bat", ".cmd", ".ps1")


def _lf_only(name: str) -> int:
    """返回"只有 LF 没有 CR"的行数（0 表示换行全是 CRLF 或没有换行）。"""
    data = (ROOT / name).read_bytes()
    total_lf = data.count(b"\n")
    crlf = data.count(b"\r\n")
    return total_lf - crlf


def _script_files() -> list[str]:
    out = []
    for path in ROOT.rglob("*"):
        if not path.is_file() or path.suffix.lower() not in SCRIPT_SUFFIXES:
            continue
        rel = path.relative_to(ROOT).as_posix()
        if any(
            part in rel
            for part in (".venv/", "build/", "data/", "logs/", "runtime/", "__pycache__/")
        ):
            continue
        out.append(rel)
    return sorted(out)


@pytest.mark.parametrize("name", _script_files())
def test_脚本一律用CRLF换行(name):
    """cmd.exe 不认 LF-only 的 .bat（双击无反应），PowerShell 也偏爱 CRLF。"""
    assert _lf_only(name) == 0, (
        f"{name} 存在只有 LF 的行（{_lf_only(name)} 行）。"
        "在 Windows 上 .bat/.cmd/.ps1 必须是 CRLF，否则双击可能毫无反应。"
    )


def test_start_bat_是能跑的批处理():
    """最低限度的形状检查：UTF-8 无 BOM、有 app.py 存在性判断、以 CRLF 结尾。"""
    data = (ROOT / "start.bat").read_bytes()
    assert not data.startswith(b"\xef\xbb\xbf"), "start.bat 不应带 UTF-8 BOM（cmd 会把它当命令）"
    text = data.decode("utf-8")
    assert text.startswith("@echo off")
    assert "streamlit run app.py" in text
    assert data.endswith(b"\r\n"), "start.bat 最后一行也应以 CRLF 结束"


def test_打出来的包里面脚本是CRLF(tmp_path):
    """打包器必须把 .bat 归一成 CRLF——仓库里对了不代表包里对。"""
    from scripts.make_package import add_file, to_crlf

    assert to_crlf(b"a\nb\r\nc") == b"a\r\nb\r\nc"

    src = tmp_path / "x.bat"
    src.write_bytes(b"@echo off\nif exist a goto b\n")
    out = tmp_path / "x.zip"
    with zipfile.ZipFile(out, "w") as zf:
        add_file(zf, src, "pkg/x.bat")
    with zipfile.ZipFile(out) as zf:
        data = zf.read("pkg/x.bat")
    assert data == b"@echo off\r\nif exist a goto b\r\n"


def test_包内必需文件齐全(tmp_path):
    """打一次源码包（不跑测试），确认必备文件都在、且没有 .env / 数据库这类私货。"""
    import subprocess
    import sys

    out = tmp_path / "pkg.zip"
    subprocess.run(
        [sys.executable, "scripts/make_package.py", "--out", str(out)],
        cwd=ROOT,
        check=True,
        capture_output=True,
    )
    with zipfile.ZipFile(out) as zf:
        names = zf.namelist()
    joined = "\n".join(names)
    for name in ("app.py", "start.bat", "requirements.txt", ".env.example", "README.md"):
        assert any(n.endswith("/" + name) for n in names), f"包里缺 {name}"
    kinds = {n.rsplit("/", 1)[-1] for n in names}
    assert ".env" not in kinds, "包里不该有 .env（会带出密钥）"
    assert not any(n.endswith(".db") for n in names), "包里不该有数据库"
    assert not any("/logs/" in n or "/data/" in n for n in names), "包里不该有 logs/ 或 data/"

def test_挑端口会跳过已被占用的端口():
    """Windows 上 SO_REUSEADDR 会让 bind 假成功，这条用例守的是那个坑。"""
    import socket

    from scripts.pick_port import pick_port

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen(1)
        taken = busy.getsockname()[1]
        chosen = pick_port()
    assert chosen != taken, f"pick_port 返回了已被占用的端口 {taken}"


def test_start_bat_用headless启动():
    """headless=true 才跳过 Streamlit 首次运行的邮箱提问（评审机第一次双击就卡在这）。"""
    text = (ROOT / "start.bat").read_text(encoding="utf-8")
    assert "--server.headless true" in text
    assert "open_browser.py" in text


def test_开浏览器的小工具不会在服务没起来时乱开():
    from scripts.open_browser import wait_ready

    assert wait_ready(9, timeout_s=1.0) is False


def test_运行时不完整时不留下半成品包(tmp_path):
    """F-24：--portable 指向缺 python.exe 的目录，必须提前失败且不生成 zip。"""
    import subprocess
    import sys

    empty_runtime = tmp_path / "runtime"
    empty_runtime.mkdir()
    out = tmp_path / "portable.zip"
    done = subprocess.run(
        [sys.executable, "scripts/make_package.py", "--out", str(out), "--portable", str(empty_runtime)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert done.returncode == 1
    assert "运行时目录不完整" in (done.stdout + done.stderr)
    assert not out.exists()


def test_包内文件数与实际条目一致(tmp_path):
    """F-24：原来按 len(files)+2 硬算，extras 已在库里时会多报两个。"""
    import json
    import subprocess
    import sys

    out = tmp_path / "pkg2.zip"
    done = subprocess.run(
        [sys.executable, "scripts/make_package.py", "--out", str(out)],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    payload = json.loads(next(line for line in done.stdout.splitlines() if line.startswith("{")))
    with zipfile.ZipFile(out) as zf:
        names = zf.namelist()
    assert payload["files"] == len(names)
    assert not any(n.startswith("_audit/") or "/_audit/" in n for n in names)
