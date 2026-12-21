# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包描述：把 CreatorFlow 收成**单文件** exe。

用法（仓库根）：

    .\.venv\Scripts\pyinstaller.exe CreatorFlow.spec --noconfirm --distpath dist_exe --workpath build\pyi

两条关键决定：

1. **把 app.py 也交给 Analysis 分析**。启动器只是转发给 Streamlit，真正的依赖
   （httpx / pydantic / streamlit 全家桶）都在 app.py 那一侧；只分析启动器会漏。
2. **项目目录同时作为 datas 打进包**。`app.py` 里用 `__import__` 按名字加载
   五个页面，静态分析看不见这种导入；源码在包内、`_MEIPASS` 又在 sys.path 上，
   这些动态导入才能成立。
"""

from pathlib import Path

from PyInstaller.utils.hooks import collect_all

ROOT = Path(SPECPATH)
datas, binaries, hiddenimports = collect_all("streamlit")


def _source_tree(folder: str) -> list[tuple[str, str]]:
    """把项目目录里的 .py 按原层级收进来（跳过 __pycache__：不该把旧字节码打进包）。"""
    items: list[tuple[str, str]] = []
    for path in (ROOT / folder).rglob("*.py"):
        if "__pycache__" in path.parts:
            continue
        items.append((str(path), str(path.parent.relative_to(ROOT))))
    return items


# 运行时需要的项目源码：Streamlit 以「脚本」方式执行 app.py，五个页面靠 __import__ 加载。
for name in ("config", "core", "services", "storage", "ui"):
    datas.extend(_source_tree(name))
datas += [
    (str(ROOT / "app.py"), "."),
    (str(ROOT / "examples"), "examples"),
    (str(ROOT / "scripts" / "pick_port.py"), "."),
    (str(ROOT / "scripts" / "open_browser.py"), "."),
    (str(ROOT / ".streamlit" / "config.toml"), ".streamlit"),
    # schema.sql 不是 .py，_source_tree 收不到；少它一个，冻结后的 init_db 会直接抛
    # FileNotFoundError，而健康检查照样返回 ok——只在浏览器连上、第一次访问数据库时才炸。
    (str(ROOT / "storage" / "schema.sql"), "storage"),
]

hiddenimports += [
    "ui.import_page",
    "ui.review_page",
    "ui.graph_page",
    "ui.export_page",
    "ui.settings_page",
    "ui.connection",
    "ui.theme",
    "ui.components",
    "ui.html_hints",
    "ui.graph_view",
    "ui.embed",
    "ui.runtime",
    "ui.common",
    "ui.flash",
    "ui.security_panel",
    "ui.worker",
    "services.mock_llm",
    "services.llm_client",
    "services.llm_probe",
    "services.example_service",
]

a = Analysis(
    [str(ROOT / "scripts" / "exe_launcher.py"), str(ROOT / "app.py")],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "pytest", "IPython", "PyQt5", "PySide6"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="CreatorFlow",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ROOT / "assets" / "creatorflow.ico"),
)
