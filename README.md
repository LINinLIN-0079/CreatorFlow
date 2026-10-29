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

### 临时用自己的密钥（不改配置文件）

侧栏「⚙️ 模型连接（本次会话）」可以填一个 key 直接试真实模型：

- key **只存在内存里**（`st.session_state`），不写 `.env`、不写数据库、不写日志；关掉标签页就失效；
- 填完点「应用」→ 侧栏模式变 `live（密钥来自本次会话）`，页头横幅同步变绿；点「清除」回到 `mock`；
- 「测试连接」发一次 `max_tokens=8` 的最小请求，把 401 / 429 / 404 / 超时分别翻译成中文，并给出耗时；
- 界面上只显示遮码（`sk-…abcd`），不回显原值。

适合"评委/老师想现场看一眼真实模型"的场景——不用改任何文件，也不会把密钥留在机器上。

---

## 3. 四个页面

| 页面 | 做什么 |
|---|---|
| ① 项目与资料 | 新建项目（非遗 / 文旅 / 文创）、填目标与受众、录入资料（每条有稳定的 `source_id`），也可一键载入三个演示示例 |
| ② 策略工作台 | 看目标 / 受众洞察 / 核心信息 / 内容支柱 / 渠道 / 执行清单 / 缺失信息，可重新生成新版本 |
| ③ 内容编辑与审核 | 短视频脚本与社交文案；正文可改（保存即产生新版本）；主张逐条显示「来源 / 状态 / 备注」，只有人能点「确认无误」 |
| ④ 导出与历史 | 审核进度总览 + 待核实提醒；一键导出 Markdown（含**待核实清单**）、下载、预览，历史里每次导出都有指纹 |

### 5 分钟演示路径

1. ① 页载入「文旅」示例 → 看清三条演示资料（都标了"演示/虚构"）。
2. ② 页点「生成传播策略」→ 右侧按目标 / 洞察（明确标为假设）/ 核心信息 / 支柱 / 渠道 / 清单分区显示。
3. ③ 页点「生成内容」→ 正文出来，右边每条主张都是 🟡 **待核实**。
4. 点任意一条的「✅ 确认无误」→ ④ 页进度从"仍有待核实"变成部分通过，**时间线里出现一条 `marked_reviewed`，操作者是 human**。
5. 改一句正文 → 保存 → 版本变 v2，旧版本仍在，已确认的判断跟着版本走、没有被重置。
6. ④ 页点「生成 Markdown 导出」→ 下载的文件开头就写着"含 N 条待核实主张"，第 5 节逐条列出。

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
docs/deliverables/  提交材料（AI 应用说明 / 演示脚本 / 答辩卡 / 提交清单 / 案例 / 测试报告）
docs/build-log.md   开发过程与踩坑记录（含每次门禁的实测输出）
```

---

## 6. 两种交付包

| 包 | 给谁 | 怎么用 |
|---|---|---|
| `CreatorFlow-win64-YYYYMMDD.zip`（约 100 MB） | 评审老师、答辩现场机（Windows 64 位） | 解压 → 双击 `start.bat`。自带 Python 运行时，**不需要装任何东西**，断网也能跑 |
| `CreatorFlow-src-YYYYMMDD.zip`（约 250 KB） | 有 Python 环境的人、想读代码的人 | 解压 → `pip install -r requirements.txt` → 双击 `start.bat`；或 `uv run streamlit run app.py` |

`start.bat` 会自己找运行时（包内 `runtime\python.exe` → `.venv\python.exe` → PATH 里的 `python`）、
挑一个空闲端口（8501 → 8510）然后打开浏览器。打包脚本：`uv run python scripts/make_package.py [--portable 运行时目录]`。

## 7. 测试

```powershell
uv run pytest -q                      # 全部用例
uv run pytest --cov=. --cov-report=term-missing
uv run python scripts/demo_generate.py    # 三示例端到端自检（无需密钥）
```

## 8. 已知限制（诚实说明）

- 只支持「短视频脚本」与「社交文案」两类内容，不生成视频、数字人、图片。
- 不自动发布到任何平台，只导出文件供人工使用。
- 不做播放量 / 转化率的预测——没有任何真实投放数据支撑。
- 单用户本地应用，没有登录与权限体系。
- `mock` 模式的文字是按输入拼装的固定样例，不代表模型真实能力；真实效果需要用 `live` 模式跑。
- 只做 Markdown 导出；DOCX/PDF 需装 `python-docx` + 本机 Word（计划里留了口子，本轮没做）。
- `replay` 模式要带录制夹具；换模型或改提示词后原夹具会失效，需要重录。

## 9. 数据与隐私

新建项目、生成的草稿与审核记录都存在本机 `data/creatorflow.db`；导出件在 `exports/`；日志在 `logs/`。
这三个目录都不入库（见 `.gitignore`）。交付包里不包含 `.env`、数据库与日志。
