# 构建日志（真实的、可核对的过程记录）

> 规则：只记录**实际执行过的命令与真实结果**。没跑过的写"未跑"，失败过就写失败原因。
> 这份文件是参赛材料「AI 使用留痕」与「失败案例」的原始素材，不美化。

---

## P0 · 仓库与环境（2026-10-29）

**目标**：空仓库可启动，无密钥不报错。门禁 G0。

### 实际执行的命令与结果

| 命令 | 结果 |
|---|---|
| `uv venv --python 3.12` | 使用 CPython 3.12.13（uv 管理的解释器） |
| `uv sync --extra dev` | 安装 streamlit 1.66.1 / pydantic 2.14.1 / httpx / pytest 8.4.2 / pytest-cov 6.3.0，共 34 个包 |
| `uv export --format requirements-txt --no-hashes --no-emit-project -o requirements.txt` | 生成 120 行确定性运行时依赖锁 |
| `uv export ... --extra dev -o requirements-dev.txt` | 生成含 pytest/pytest-cov 的超集锁 |
| `python -m pytest -q` | **15 passed**（settings 8 + 分层 6 + 冒烟 4，其中一条参数化展开 3 次） |
| `python -m streamlit run app.py --server.port 8531` | health `200 ok`、index `200`；无 `.env` 时自动进入离线演示模式 |

### 交付物

- `pyproject.toml`（唯一版本源，`requires-python = ">=3.12,<3.13"`，`[tool.uv] package = false`）
- `requirements.txt` / `requirements-dev.txt` / `uv.lock`
- `.gitignore`（data / exports / logs / .env / .venv / *.db 全部排除）
- `.env.example`（全 `CREATORFLOW_*` 键名 + 占位值，不含真实密钥）
- `.coveragerc`、根 `conftest.py`、`tests/conftest.py`
- `config/settings.py`（冻结 dataclass + `.env` 兜底解析 + 版本闸门 + 模式降级）
- `config/logging_conf.py`（JSONL 落盘 + 三处脱敏 + 控制台降级）
- `app.py` + `ui/common.py` + 四页骨架（项目与资料 / 策略工作台 / 内容编辑与审核 / 导出与历史）
- `scripts/phase_check.ps1`（测试 + 无 .env 启动冒烟，一条命令收口）
- `README.md` v1（三步启动、无密钥说明、四条硬规则、已知限制、诚实边界）

### 过程中真实踩到的坑

1. **`_choice` 大小写不一致**：`LOG_LEVEL` 的允许值写成大写元组，函数却先把输入转小写再比较，
   于是默认值 `INFO` 自己被判为非法，6 条用例连带 fixture 全部报错。
   修法不是绕过，而是让 `_choice` 大小写不敏感并返回规范写法（`config/settings.py`）。
   —— 这正是"先跑测试再宣布完成"的价值：肉眼绝对看不出这个 bug。
2. **控制台 GBK**：中文日志与用例名在 cp936 控制台会乱码。做法是日志文件一律 UTF-8、
   控制台 `reconfigure(errors="backslashreplace")`，并设 `PYTHONIOENCODING=utf-8`。
3. **`.env` 与真实环境变量的优先级**：用 `os.environ.setdefault` 让真实环境变量优先，
   避免"改了 .env 却没生效"或反之的经典困惑。

### G0 判定

| 判据 | 实测 | 结论 |
|---|---|---|
| 删 `.env` 后 `streamlit run app.py` 进首页并显示离线提示 | 无 `.env` 状态 health 200；AppTest 断言首页标题与"离线演示"提示 | ✅ |
| 解释器为 3.12.x | `3.12.13` | ✅ |

**G0 通过（2026-10-29）**。下一阶段 P1：`storage/schema.sql`（10 表）+ `scripts/init_db.py`。
