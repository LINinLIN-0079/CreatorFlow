# CreatorFlow · AI 传播工作台

把地方文化 / 文旅 / 文创资料，转成**可执行、可追溯、可人工确认**的传播方案与内容草稿。
本地运行、无需联网、无需密钥也能跑完整流程；所有事实性主张都必须关联到你自己录入的资料。

> 参赛作品：2026 山东省首届大学生 AI 大模型创新传播大赛 · 赛道三（AI 传播工具创新）
> 本 README 只讲怎么跑；设计口径见 `docs/plan/`（9 份规划文档，含字段、DDL、测试与排期）。

---

## 1. 三步启动

```powershell
# ① 建环境（Python 3.12；本机已有 uv 管理的 3.12.13）
uv venv --python 3.12
uv sync --extra dev

# ② 启动（不需要 .env，默认离线演示模式）
.\.venv\Scripts\Activate.ps1
streamlit run app.py
```

浏览器会自动打开 <http://localhost:8501>。若 8501 被占用，Streamlit 会提示端口冲突，改用：

```powershell
streamlit run app.py --server.port 8502
```

**没有装 uv 的评审机**：`pip install -r requirements.txt` 后同样 `streamlit run app.py`。

---

## 2. 关于密钥（没有也能用）

| 模式 | 触发 | 行为 |
|---|---|---|
| `mock`（默认） | 什么都不配 | 零网络，返回固定样例内容，完整流程可走通。界面顶部显示「离线演示模式」横幅 |
| `live` | `.env` 里填 `CREATORFLOW_LLM_API_KEY` 且 `CREATORFLOW_LLM_MODE=live` | 真调模型；超时 / 限流 / 无效 JSON / 空响应都有中文提示与重试 |
| `replay` | 已有录制夹具 | 按请求哈希回放，用于换机器后复现同一结果 |

密钥只从环境变量或 `.env` 读，**不会**写进日志、数据库、导出文件；日志里的 `sk-...` 与 `Bearer ...` 会被替换成 `***`。
不配密钥直接启动不会报错——只会提示「离线演示」。

---

## 3. 四个页面

| 页面 | 做什么 |
|---|---|
| ① 项目与资料 | 新建项目（非遗 / 文旅 / 文创）、填目标与受众、录入资料（每条有稳定的 `source_id`） |
| ② 策略工作台 | 看目标 / 受众洞察 / 核心信息 / 内容支柱 / 渠道 / 执行清单 / 缺失信息，可编辑保存为新版本 |
| ③ 内容编辑与审核 | 短视频脚本与社交文案；正文可改；主张逐条显示「来源 / 状态 / 备注」，只有人能点「确认无误」 |
| ④ 导出与历史 | 导出 Markdown（含**待核实清单**）+ 查看版本历史与操作时间线 |

---

## 4. 三条不能绕过的规则（本项目的核心主张）

1. **模型不能自己说「已核实」**——给模型的输出 schema 里根本没有 `review_status` 字段；新生成的主张一律是 `needs_review`。
2. **来源必须真实存在**——程序校验每个 `source_id`；不存在的不会静默丢弃，而是记一条校验问题并在界面标红显示。
3. **导出必须带走待核实清单**——不能只导出「好看的正文」，把没核实的部分留在系统里。

---

## 5. 目录

```text
app.py              唯一入口：页面配置 + 侧栏路由
config/             settings.py（读 CREATORFLOW_* 环境变量）、logging_conf.py（JSONL + 脱敏）
core/               纯逻辑：枚举、领域模型、提示词、校验、流水线（禁止 import streamlit）
services/           LLM 客户端、策略 / 内容 / 审核 / 导出服务
storage/            schema.sql、database.py、repository.py
ui/                 页面与共用组件
examples/           三个示例项目（标注为演示数据）
tests/              pytest
scripts/            建库、指标、打包辅助
docs/plan/          规划文档（架构 / 测试 / 排期 / 官方要求）
```

---

## 6. 测试

```powershell
uv run pytest -q                      # 全部用例
uv run pytest --cov=. --cov-report=term-missing
uv run python scripts/demo_generate.py    # 三示例端到端自检（无需密钥）
```

## 7. 已知限制（诚实说明）

- 只支持「短视频脚本」与「社交文案」两类内容，不生成视频、数字人、图片。
- 不自动发布到任何平台，只导出文件供人工使用。
- 不做播放量 / 转化率的预测——没有任何真实投放数据支撑。
- 单用户本地应用，没有登录与权限体系。
- `mock` 模式的文字是固定样例，不代表模型真实能力；真实效果需要用 `live` 模式跑。

## 8. 数据与隐私

新建项目、生成的草稿与审核记录都存在本机 `data/creatorflow.db`；导出件在 `exports/`；日志在 `logs/`。
这三个目录都不入库（见 `.gitignore`）。交付包里不包含 `.env`、数据库与日志。
