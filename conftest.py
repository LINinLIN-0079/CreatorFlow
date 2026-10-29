"""根级 pytest 入口：保证 `import config / ui / core ...` 在仓库根可解析。

`pyproject.toml` 里已设 `pythonpath = ["."]`；这里再兜一层，
避免从其它目录调用 pytest 时 import 失败（评审机常见）。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
