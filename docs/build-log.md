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

---

## P1 · 数据模型与数据访问层（2026-10-29）

目标（06 §5 的 10-31~11-02 段）：10 张表落地、领域模型可校验、数据访问层可读写、
示例数据可灌入，达 **G1**。

### 命令与结果（真实执行）

| 命令 | 结果 |
|---|---|
| `uv run python scripts/init_db.py --db build/p1_check.db` | `schema_version=1 表数量=10`，表名齐全 |
| `uv run python scripts/seed_examples.py --db build/seed_test.db` | 3 个示例项目 + 9 条演示资料入库；重跑跳过 3 个（幂等） |
| `uv run pytest -q` | **65 passed**（P0 的 19 条 + SCH 26 + STOR 12 + EX 8） |
| `uv run pytest -q --cov=. --cov-report=term-missing` | TOTAL **87.3%**（schemas 99.2 / database 100 / repository 76.3 / example_service 89.6） |

### 交付物

| 文件 | 行数 | 说明 |
|---|---|---|
| `storage/schema.sql` | 180 | 10 表 + 10 索引；`PRAGMA journal_mode=WAL`、`foreign_keys=ON`、`user_version=1` |
| `storage/database.py` | 87 | 连接工厂（`isolation_level=None`、Row、FK/WAL/busy_timeout）、`write_tx()` = `BEGIN IMMEDIATE`、幂等 `init_db()` |
| `storage/repository.py` | 764 | 全部读写方法；`add_content_bundle()` 单事务写 内容+主张+来源链接+校验问题；`pending_claims()` 即 01 §5.2 的验收 SQL |
| `core/enums.py` | 155 | 13 个 `StrEnum`；8 类 LLM 错误 + 01 的 14 类映射表；中文提示语 |
| `core/ids.py` | 52 | `prj_/src_/stg_/cnt_/clm_/rev_/prm_/exp_/iss_` + 16 位 hex；UTC ↔ SQLite 文本时间 |
| `core/schemas.py` | 323 | 10 个实体 Pydantic 模型（`extra="forbid"` + `frozen=True`），约束与 SQL 的 CHECK 一一对应 |
| `scripts/init_db.py` | 42 | 手动建库工具，打印版本与表名 |
| `tests/factories.py` | 198 | 造数工厂，默认值全部合法，便于用例聚焦单一约束 |
| `tests/test_schemas.py` | 297 | SCH-01…SCH-26（含"枚举取值必须出现在 schema.sql 里"的交叉核对） |
| `tests/test_storage.py` | 214 | STOR-01…STOR-12（CHECK/FK/UNIQUE/级联/迁移幂等） |
| `examples/intangible_heritage.json` | 32 | 示例 A 非遗：项目输入 + 3 条演示资料（S1 工序 / S2 体验 / S3 小样本访谈） |
| `examples/local_tourism.json` | 32 | 示例 B 文旅：票价/开放时间/交通各一条，逐条可被主张引用 |
| `examples/cultural_product.json` | 32 | 示例 C 文创：规格/纹样来历/价格售后，含"非联名"的否定性事实 |
| `services/example_service.py` | 168 | `load_example()` 严格校验（缺字段/拼错/重复 source_id/key 与文件名不一致都报中文错）；`pipeline_input()` 给三场景同一入参；`load_into_repo()` |
| `scripts/seed_examples.py` | 74 | 灌库工具，同名项目幂等跳过 |
| `tests/test_examples.py` | 137 | EX-01…EX-08（结构等价、演示标记、报错可行动、坏文件 5 种注入） |

### 三个坑

1. **`min_length=1` 挡不住 `"  "`**：`Claim.text = "  "` 照样通过校验，而 SQL 侧
   `length(trim(text)) > 0` 会拒绝。模型与库两套规则不一致时，症状会是"跑测试全绿、
   一落库就 500"。补了 `_text_not_blank` 校验器，让模型层先拒绝。
2. **`addopts = "-q ..."` 叠命令行 `-q` = `-qq`**：pytest 会连 `57 passed` 汇总行都不打
   印，只剩一排点。看起来正常，实际是在给"虚报测试通过"留门。已把 `-q` 从 `addopts`
   移除，命令行的 `-q` 保留。
3. **读模型字段不能落库**：`Claim.candidate_source_ids / validated_source_ids` 由
   `claim_source` 推导，库里没有这两列——写测试时若直接 `INSERT` 这两个字段会撞到
   `no such column`。`_claim_from_row()` 负责回填，这也是"一个事实只有一处存储"的体现。
4. **别让示例文件自己声明"我是演示数据"**：`is_demo_data` 由装载器强制置 `True`，
   JSON 里出现该字段直接算不合规（EX-02 断言）。否则只要有人手滑写成 0，
   演示资料就变成了"看起来像真调研"的东西——这正是需求书 §13 明令禁止的。

### G1 判定

| 判据 | 实测 | 结论 |
|---|---|---|
| 10 张表可创建，重复执行幂等 | `init_db` 两次调用均返回 1；表名集合相等 | ✅ |
| 库层能自己拦住脏数据 | CHECK/FK/UNIQUE 三类各有用例触发 `IntegrityError` | ✅ |
| 领域模型与 SQL 约束一致 | 枚举交叉核对 + 逐条 CHECK 对应用例 57 passed | ✅ |
| 一张内容草稿一次原子写入 | `add_content_bundle` 单事务，STOR-08 验证 3 条主张 + 链接 + 问题同时可见 | ✅ |
| 三示例走同一工作流入参 | `pipeline_input()` 三份键集相同，Project 字段集一致（EX-03）；且都能真落库读回（EX-06） | ✅ |
| 示例资料一律标演示 | 9 条资料 `is_demo_data=1`，文件自带 `disclaimer`，JSON 里不得自述真实性（EX-02） | ✅ |

**G1 通过（2026-10-29）**。下一阶段 P2：`services/llm_client.py` 三模式
（live/mock/replay）+ 提示词模块 + 生成流水线。

---

## P2 · 生成链路（2026-10-29）

### 目标

让"项目 + 资料"真的能产出策略与两类内容，并且**在没有密钥、没有网络的情况下也能演示**。

### 命令

| 目的 | 命令 |
|---|---|
| 全量测试 | `uv run pytest -q` |
| 覆盖率 | `uv run pytest -q --cov=. --cov-report=term-missing` |
| 端到端冒烟（三示例） | `uv run python scripts/demo_generate.py` |
| 单示例 | `uv run python scripts/demo_generate.py --key local_tourism` |

### 交付物

| 文件 | 行数 | 作用 |
|---|---|---|
| `core/prompts.py` | 311 | 四个提示词模块（`strategy_v1` / `video_script_v1` / `social_post_v1` / `claim_repair_v1`）+ 渲染断言 |
| `core/llm_io.py` | 96 | 模型可见的输出 schema，**不含**任何审核状态字段 |
| `core/validation.py` | 243 | 来源校验、去重、状态裁决（纯函数） |
| `core/workflow.py` | 163 | 模型输出 → 内容草稿 + 主张 + 链接 + 问题 |
| `services/mock_llm.py` | 155 | 按规则从输入推导的离线作答（不是写死的假数据） |
| `services/llm_client.py` | 575 | live / mock / replay 三模式、重试、修复重试、录制 |
| `services/prompt_runs.py` | 47 | 把每次尝试落成 `prompt_run` 行（成功与失败都落） |
| `services/strategy_service.py` | 106 | 策略生成编排 + `generated` 事件 |
| `services/content_service.py` | 114 | 内容生成编排 + 原子落库 + `generated` 事件 |
| `scripts/demo_generate.py` | 93 | 三示例端到端冒烟，产出 `build/g2_summary.json` |
| `tests/test_llm_client.py` | 300 | 提示词 8 条 + 客户端 12 条（PR/LC 组） |
| `tests/test_pipeline.py` | 160 | 校验与流水线 10 条（WF 组） |
| `tests/test_services.py` | 175 | 服务编排与失败留痕 9 条（SVC 组） |

### 四个坑

1. **`model_validate_json` 不抛 `JSONDecodeError`**：pydantic v2 把"不是 JSON"也包成
   `ValidationError`，于是所有解析失败都被判成 `SCHEMA_MISMATCH`，走了"带 schema 反馈的
   修复重试"而不是"重问一次"。改成 `json.loads` → `model_validate` 两步判定，
   `INVALID_JSON` 与 `SCHEMA_MISMATCH` 才各归各位（LC-07 / LC-08 断言）。
2. **提示词渲染返回的是 dict 不是对象**：`render()` 给的是
   `[{"role": "system", "content": ...}]`，测试里按 `.content` 取会 `AttributeError`。
   这提醒了一件更重要的事：**"提示词里不许出现 `review_status`"这条断言必须对渲染后的
   文本做**，所以模板正文里连"不要输出审核状态"这类禁止句都不能写——否则断言失败，
   而模型的越界行为只能靠 `extra="forbid"` 兜底判 `SCHEMA_MISMATCH`。
3. **前置条件写太死会挡住正常流程**：最初把"背景与目标必填"设成硬前置，结果
   "只录了资料、还没写目标"的项目连内容生成都点不动。硬前置只留两条：项目存在、
   至少一条资料；质量建议交给 UI 的提示条。
4. **失败也要留痕，但错误对象得带元数据**：`prompt_run.request_hash` 是必填列，
   而 `LlmError` 原本只有错误分类，失败那一刻拿不到请求身份。补了 `LlmRunMeta`
   （module/stage/prompt 版本与指纹/model/mode/request_hash/idempotency_key），
   `LlmResult` 与 `LlmError` 都带 `meta`——失败的行才能完整落库（SVC-07 断言）。

### 真实证据

```
$ uv run pytest -q
104 passed in 8.16s

$ uv run pytest -q --cov=. --cov-report=term-missing
TOTAL   1641   156   262   45   88.0%

$ uv run python scripts/demo_generate.py
数据库：D:\DSH\work output\CreatorFlow\build\g2_demo.db
模式：mock（离线演示模式：不联网，返回固定样例内容）
- cultural_product     策略v1  文案v1(3 主张/3 待核实)  脚本v1(3 主张/3 待核实)  issues=[]
- intangible_heritage  策略v1  文案v1(3 主张/3 待核实)  脚本v1(3 主张/3 待核实)  issues=[]
- local_tourism        策略v1  文案v1(3 主张/3 待核实)  脚本v1(3 主张/3 待核实)  issues=[]
```

### G2 判定

| 判据 | 实测 | 结论 |
|---|---|---|
| 无密钥可生成（mock 模式） | 三示例全部生成，`mode=mock`，`mode_reason` 含"离线演示" | ✅ |
| 三类项目各出 1 策略 + 2 内容 | `g2_summary.json` 三份，每份 1 策略 + 文案 + 脚本 | ✅ |
| 生成即带事实标注 | 每篇 3 条主张，全部 `needs_review`，无一被自动标为已核实 | ✅ |
| 无效来源可追溯 | 注入 `S9` 时落 `source_id_not_found` + `claim_without_source`，原文保留（WF-02 / SVC-08） | ✅ |
| 失败可分类可留痕 | 401 → `AUTH` 不重试且落 `status=failed` 行；503 → 3 次重试后 `TIMEOUT`（LC-05/06、SVC-07） | ✅ |
| 提示词不含审核字段 | 四个模块渲染结果均不含禁词（PR-01） | ✅ |
| 版本自增且不可覆盖 | 策略 1→2、内容同类 1→2，UNIQUE 约束挡住重复版本 | ✅ |

**G2 通过（2026-10-29）**。下一阶段 P3：审核状态机（`review_service.mark_claim` 单一入口）、
人工编辑、版本与 `review_event` 留痕，以及 UI 的编辑与审核页。

## P3 · 审核状态机、人工编辑与页面接线（2026-10-29）

预算 0.5 人天（06 §5 的 11-09~11-13 压缩版）。这一阶段的目标只有一个：
让「只有人能确认事实」这句话从口号变成**按钮点得动、数据库拦得住、事件查得到**。

### 交付物

| 文件 | 行数 | 作用 |
|---|---|---|
| `services/review_service.py` | 353 | 审核唯一入口：`mark_claim` / `edit_content` / `review_summary` |
| `services/errors.py` | 29 | `ServiceError` 上移，避免三个服务互相 import |
| `services/llm_factory.py` | 19 | UI 只能经此拿客户端（守住 ui 不 import `services.llm_client`） |
| `ui/runtime.py` | 77 | 缓存 Repository / LLMClient、当前项目、示例载入 |
| `ui/project_page.py` | 207 | 建项目、加资料、载入三示例 |
| `ui/strategy_page.py` | 132 | 生成/查看策略，分区渲染七块内容 |
| `ui/editor_page.py` | 238 | 生成内容、改正文产生新版本、逐条确认/驳回、时间线 |
| `ui/export_page.py` | 96 | 审核进度总览 + 操作时间线（导出留到 P4） |
| `tests/test_review.py` | 249 | REV-01~17：状态入口、幂等、非法流转、编辑、留痕 |
| `tests/test_ui_flow.py` | 101 | AppTest 真点按钮：审核、策略生成 |

### 关键实现

- **硬拦在前**：`_require_human()` 是 `mark_claim` 与 `edit_content` 的第一行，
  `ActorType.ai` / `system` / 任意乱字符串一律抛 `HumanConfirmationRequired`，
  连数据库都不会被碰（REV-01/02 断言状态未变）。
- **幂等但留痕**：同一状态重复点击不写第二条事件；只改备注时单独记一条
  `before_status == after_status` 的事件（REV-05/06）。
- **不许退回待核实**：`human_confirmed → needs_review` 直接抛 `ReviewError`，
  否定只能走"驳回"；驳回后可以改判回确认（REV-07/08）。
- **编辑产生新版本**：旧版本原样保留，主张随版本复制、**审核状态与备注一并继承**——
  人做过的判断不该因为改了一句旁白被静默重置（REV-10/11）。
- **事件表就是留痕**：`edited` 记 before/after 正文（截断 8000 字符），
  `marked_reviewed` 记 before/after 状态 + 备注 + actor（REV-04/12）。

### 命令与结果

```bash
$ uv run pytest -q
129 passed in 11.61s

$ uv run pytest -q --cov=. --cov-report=term-missing
TOTAL   2100   309   392    67   82.0%
services/review_service.py   110   2   26   1   97.8%

$ uv run pytest -q tests/test_ui_flow.py
3 passed
```

### 四个坑

1. **AppTest 的元素会过期**：页面切换后仍持有上一棵树的 `radio`，再 `.set_value()` 会触发
   `KeyError: 'st.session_state has no key "$$ID-...-None"'`——报错位置在 Streamlit 内部的
   `get_widget_states`，跟业务代码毫无关系。改成每轮 `app.sidebar.radio[0]` 重新取。
2. **`use_container_width` 已进入废弃倒计时**（1.66 起提示 2025-12-31 移除），
   统一改为 `width="stretch"`，免得 P4 再返工一遍所有表格。
3. **`load_example` 与 `load_into_repo` 是两个函数**：前者只读 JSON 返回 `ExampleSpec`，
   后者才写库。我按"一个函数搞定"写了测试，`TypeError: takes 1 positional argument`。
4. **断言要盯用户真看到的那一版**：审核页默认停在短视频脚本，测试却去断言社交文案，
   于是"功能明明好了"却报失败。测试失败先分辨是代码错还是断言选错了对象。

### G3 判定

| 判据 | 实测 | 结论 |
|---|---|---|
| 审核状态只能人来改 | 非 human 四种入参全部被拒，状态未变（REV-01/02） | ✅ |
| 来源关联不等于事实确认 | 有 `validated` 链接的主张仍是 `needs_review`，不自动提升（REV-03 前置） | ✅ |
| 状态流转受控 | 确认↔驳回可改判、不许退回待核实、未知状态报错（REV-07/08/09） | ✅ |
| 人工编辑产生新版本 | 旧版本保留、新版本 v+1、主张与状态继承（REV-10/11） | ✅ |
| 每次动作用户可回溯 | `review_event` 含 actor/before/after/备注（REV-04/06/12） | ✅ |
| 页面上真能点 | AppTest 点「确认无误」→ 库里变 `human_confirmed` + 事件 actor=human | ✅ |
| 审核进度可汇总 | `review_summary` 输出待核实/已确认/已驳回/总数（REV-16/17） | ✅ |

**G3 通过（2026-10-29）**。下一阶段 P4：Markdown 导出（必须附「仍需核实」清单）、
`eval_run.py` 指标、免安装目录包与 G4/G5。
## P4 · 导出、指标与双交付包（2026-10-29）

目标：把「工作区里的东西」变成「能交上去的东西」——一份带待核实清单的 Markdown 方案、
三组可复现指标、两个别人电脑上能跑的包。

### 命令与结果

| 命令 | 结果 |
|---|---|
| `uv run pytest -q` | **148 passed in 15.87s** |
| `uv run pytest -q --cov=. --cov-report=term-missing` | TOTAL **87.2%**（export_service 94.2%、strategy_page 91.0%） |
| `uv run python scripts/eval_run.py` | 三示例各 6 条主张、来源支持率 100%、待核实 6、总耗时 750 ms（mock） |
| `uv run python scripts/make_package.py` | 源码包 **82 文件 / 271.3 KB** |
| `uv run python scripts/make_package.py --portable ...` | 免安装包 **97.2 MB / 6844 条目**（内嵌 CPython 3.12.10） |

### 交付物

| 文件 | 作用 |
|---|---|
| `services/export_service.py` | 组装 Markdown（7 节）+ 落 `export_record` + 写 `exported` 事件 |
| `tests/test_export.py` | 17 条：清单只含待核实、假数据横幅、同秒不覆盖、`\|` 不破表等 |
| `scripts/eval_run.py` | 来源支持率 / 待核实率 / 耗时与尝试次数 → `build/eval/*.json` |
| `scripts/make_package.py` | 从 `git ls-files` 出包，排除 db/日志/密钥 |
| `scripts/pick_port.py` + `start.bat` | 双击启动，8501 占用自动顺延到 8510 |
| `ui/export_page.py` | 导出按钮 + 下载 + 预览；历史页列出每次导出 |

### 踩到的坑

1. **Pydantic 子模型把界面和导出都污染了**（真 bug，用户可见）：`audience_insights` 这类字段
   在领域模型里被校验成 `AudienceInsight(...)` 子模型，而渲染层只判 `isinstance(item, dict)`，
   于是页面上和 Markdown 里都出现了 `- 〔假设，待验证〕 text='受众关心交通' is_assumption=True`
   和 `- ****：` 这种空行。修法是在 `core/schemas.py` 加 `as_dict()`（dict → 原样；
   有 `model_dump` → 调它；否则退化成文本），**导出与两个页面统一调用它**。
   教训：`isinstance(x, dict)` 不是「键值对」的判据，Pydantic 模型才是这里的主角。
2. **免安装包的 Python 版本要实测**：python.org 上没有 3.12.13 的 embed 包（404），
   实际能下的是 **3.12.10**；`python312._pth` 里的 `#import site` 必须手动取消注释，
   否则 pip 装完也 import 不到。
3. **`LLMClient` 没有 `.mode` 属性**，指标脚本里要用 `settings.effective_mode`；
   这类"我以为有"的属性在脚本里报 `AttributeError` 最快，比在 UI 里猜快十倍。
4. **测试断言要盯"用户看到的那一版"**：审核页默认停短视频，断言却写社交文案 → 假失败。

### G4 判定

| 判据 | 实测 | 结论 |
|---|---|---|
| 导出含正文 + 来源清单 | 7 节齐全，来源表含演示数据标注 | ✅ |
| 待核实项不被隐藏 | 开头横幅 + 第 5 节清单 + `pending_claim_count` 落库 | ✅ |
| 导出可追溯 | `export_record`（sha256/版本/计数）+ `exported` 事件 | ✅ |
| 别人电脑能跑（源码包） | 解压后 health ok、AppTest 无异常 | ✅ |
| 别人电脑能跑（免安装包） | 用包内 `runtime\python.exe` 跑 AppTest：`exceptions=[]`、四页 radio 齐全、自动建 data/logs、`3.12.10` | ✅ |

### 真实导出抽样（数据来自 data/creatorflow.db 的演示项目）

`exports/prj_99072112ed214417_20261029-124756_s1-v1-p1.md`：5413 字符、无 CRLF、
7 个一级小节齐全，第 5 节开头是「**本版仍有 6 条主张未经人工确认**」，
6 行主张全部带已关联来源——这正是"不隐藏待核实项"的可验证据。

**G4 通过（2026-10-29）**。P5：材料、彩排、11-27 冻结、11-28~30 提交。
## P4 补记 · 浏览器级实测（Windows MCP + CDP，2026-10-29）

P4 的功能测试全绿之后，我按用户要求用 Windows MCP 在真实桌面上点了一遍。
结论先说：**Windows MCP 的截图能力可用，但合成输入（点击 / 键盘）没有到达目标窗口**，
所以最终用 CDP（浏览器调试协议）驱动真实 Edge 完成点击，MCP 负责屏幕截图存档。

### MCP 输入为什么没生效（实测证据，不是猜测）

| 步骤 | 现象 |
|---|---|
| `Snapshot` / `Screenshot` | 正常，能拍到 Edge、DHCP、DSH 三个窗口 |
| `ControlStatus` | 从 `user`（用户占用）转到 `ai`（我可以操作）成功 |
| `Click` 点「明白」按钮 | 前后截图 **sha256 完全一致**，弹窗没关 |
| `Shortcut ctrl+r` | 同样零像素变化 |
| `GetForegroundWindow`（pwsh 复核） | 目标窗口**确实是前台窗口**，`App` 反复报 `No windows found` |

前台窗口确认无误、输入却完全无效果，说明 MCP 的输入通道和目标窗口不在同一个会话/桌面上。
这不是项目的问题，也不是我没找到按钮——所以换 CDP 驱动，仍然算"真实浏览器里的点击"。

### 这一轮点出来的 3 个真问题

1. **① 页显示有项目，② 页却说"请先新建项目"**（口径打架）。
   根因：① 页的下拉框默认显示第一个项目，但没写进 `session_state`；
   `require_project()` 拿到 `None` 就提示去建项目。修法：`selected_project_id()` 在没选中时
   默认选中列表第一个项目并写回 session_state（项目被删仍会失效）。
2. **离线演示提示在同一屏出现两次**：页面顶部横幅的标题是「🧪 离线演示模式」，
   说明句又以「离线演示模式：」开头，渲染成 `**🧪 离线演示模式** — 离线演示模式：不联网…`；
   侧栏还有第二个 `st.info`。修法：说明句改成「不联网，用固定样例走完整流程（配置密钥后可切换真实模型）」，
   侧栏那条降级为一行 `st.caption`。
3. **导出在某一种情况下直接崩**：`AttributeError: 'str' object has no attribute 'value'`
   （页面 ④ 点「生成 Markdown 导出」必现）。根因：`ReviewEvent.before_status/after_status`
   在领域模型里是 `str`，而 `_events_section()` 一律按枚举取 `.value`。
   只要有任何一次人工审核（`marked_reviewed`），导出就崩——**单元测试没抓到**，
   因为导出用例里没人先点过一次"确认"。修法：加 `_code()`（有 `.value` 取它，否则 `str()`），
   补一条回归用例 `test_有审核事件时导出不崩且记录状态变化`。

顺带把 Streamlit 的 `Deploy` 按钮藏掉了（`.streamlit/config.toml` → `[client] toolbarMode = "minimal"`），
评审现场不应出现开发入口。

### 可复跑的脚本

```powershell
# 需要浏览器以调试端口启动；脚本会自己拉起一个独立窗口（不影响你正在用的浏览器）
uv run python scripts/ui_browser_check.py --keep
```

14 项断言：四页可达、② 页认得出当前项目、生成策略、③ 页可确认主张、④ 页导出成功并出现下载按钮、
全程无前端异常。截图落在 `build/ui-test/`。

### 判定

| 判据 | 实测 | 结论 |
|---|---|---|
| 真实浏览器能跑通全流程 | Edge 里 ①→②→③→④ 点完，导出文件生成 | ✅ |
| 前端无异常 | `[data-testid="stException"]` 全程为空 | ✅ |
| 修复后回归 | `pytest -q` → **149 passed** | ✅ |
| 演示环境干净 | 无 Deploy 按钮、无重复横幅 | ✅ |

**G4 复验通过（2026-10-29）**。

## P5 · 材料与彩排（2026-10-29）

材料包落在 `docs/deliverables/`（6 份），不写代码，只把已有事实整理成可提交/可答辩的文本。

| 文档 | 来源事实 | 关键约束 |
|---|---|---|
| `ai-usage.md` | 运行时 DeepSeek deepseek-chat + 三模式；开发期用 AI 编程助手并如实披露；9 个 AI 写出的缺陷记在本文档与 build-log | 必须写不利信息（示例虚构、mock 不代表能力） |
| `demo-script.md` | 180 秒时间轴、旁白约 800 字、点击路径与兜底 | 不切项目、不现场改 `.env` |
| `qa-prep.md` | 12 问答题卡，全部指向仓库里的可核查证据 | 回答只讲机制，不吹质量 |
| `submission-checklist.md` | 官方 7 项 + 命名 + 200 字简介（实测 185 字）+ 邮件模板 | 附件 1/3 不归本人；附件 2/4 需签章 |
| `case-a.md` | 真实 DB 与 `exports/prj_99072112ed214417_20261029-133418_s1-v1-p1.md` | 明确"证明/没证明"两栏 |
| `test-report.md` | 149 条用例分布、覆盖率 87.5%、mock 指标、9 个缺陷 | 不宣称效率提升 |

数字核对（写文档时现场重跑）：

```
uv run pytest -q --cov=. --cov-report=term-missing   -> 149 passed / TOTAL 87.5%
uv run pytest --collect-only -q                       -> 149 nodes（schemas 26 / review 23 / llm_client 20 / export 18 / storage 12 / no_key 10 / pipeline 10 / services 9 / examples 8 / layering 5 / ui_flow 4 / ui_smoke 4）
build/eval/eval_20261029-123438.json                  -> 18/18 有来源、支持率 100%、9 次尝试、750 ms
```

**坑**：`--collect-only -q` 的节点行要用 Python 统计（PowerShell 里 `Where-Object '::'` 会漏行，第一次算出 139 差点写进报告；149 是 python 复核后的数）。

踩过的口径错误：`ai-usage.md` 初稿写"14 条错误码"，实际 `core/enums.py` 只有 8 类 `LlmErrorClass`（01 文档的 14 类是设计稿，落地时合并为 8 类 + 中文提示映射）——已按代码改正。

---

## P5 补记 · 会话级「模型连接」面板（2026-10-29 15:1x）

起因：用户问「是不是需要添加一个输入 API Key 的窗口」——mock 下全流程能点通，
但 live 一次都没跑过，这是演示缺口。

做法：**会话级**面板，不碰 `.env`。

| 关注点 | 实现 |
|---|---|
| 密钥存哪 | `st.session_state`（`cf_session_api_key`），关标签页即失效 |
| 怎么合成设置 | `Settings` 是 frozen dataclass → `dataclasses.replace()` 造临时实例，带会话 key 时模式一并切成 `live` |
| 缓存不能骗人 | `llm_for()` 的缓存键里放 **sha256 指纹前 12 位**，不放 key；真正要用的 `Settings` 以 `_settings`（下划线前缀，Streamlit 约定不参与哈希）传入 |
| 自检 | `services/llm_probe.py` 发一次 `max_tokens=8` 请求，401/429/404/超时分别翻译成中文并给耗时；文案统一过 `redact()` |
| 界面 | 只显示遮码 `sk-…abcd`；「应用 / 清除 / 测试连接」三个动作 |

新增文件：`ui/connection.py`、`services/llm_probe.py`、`tests/test_llm_probe.py`（11 条）、
`tests/test_connection_panel.py`（9 条）；改动 `app.py`（侧栏接线）、`ui/runtime.py`（缓存键与 `key_fingerprint`）。

三个坑（都是真跑才发现的）：

1. `core/enums.py` 只有 **8 类** `LlmErrorClass`，设计稿里的 `INVALID_REQUEST` 并不存在 →
   404 与其它 4xx 统一归 `UNKNOWN`，但文案仍写清 "地址或模型名不对（HTTP 404）：base_url / model"。
2. Streamlit 里同时给 `value=` 和 `key=` 会报「default value + session state」警告 →
   改成先 `st.session_state.setdefault(...)` 播种，再只传 `key=`。
3. 浏览器实测两个**提交时机**问题：
   - `st.text_input` 的值只在 Enter/失焦时提交给服务端；我用 CDP `Input.insertText` 后直接点「应用」，
     回调读到的是空串 → 必须补一次 `Input.dispatchKeyEvent(Enter)`；
   - expander 每次 rerun 会收起，收起后 `innerText` 为空 → 按文字找按钮会假失败，改用 `textContent`。

证据：

```powershell
uv run pytest -q                          # 169 passed（149 → 169，+20 条）
uv run python build/cdp_panel.py          # CDP 实跑：RESULT live: True masked: True cleared: True
```

截图：`build/ui-test/08-connection-filled.png`、`09-connection-applied.png`（侧栏 `模式：live（密钥来自本次会话）`、
页头绿色「真实模型模式」横幅）、`10-connection-cleared.png`。

边界：面板不写任何文件；测试用的是假 key（`sk-demo-fake-key-…`），**真实联网探测仍未做过**——
机器上没有可用密钥，这一点在 `docs/deliverables/ai-usage.md` §6 已如实写明。


## P5 补记二 · 用户实测三条反馈的处置（2026-10-29 下午）

用户原话（保留）：「1：在 项目与资料处，我希望能够导入图片，由ai分析输出、也可以输入基本内容，让ai使用联网功能搜索资料并由用户选择 2：策略工作台处无法切换之前生成的策略 3：模型连接处明明已经填写apikey，但是会显示：还没填密钥…… 不过api是可以正常使用的」

### 第 3 条：填了 key 却说没填 —— 三个根因叠在一起

| # | 根因 | 证据 | 修法 |
|---|---|---|---|
| 1 | `st.text_input` 的值只在**回车/失焦**时才提交给服务端；普通 `st.button` 点下去，服务端拿到的还是上一轮的值 | CDP 实测：输入后直接点「测试连接」，后端读到的 key 是空串 | 三个动作改成 `st.form` + `st.form_submit_button`，一次性提交表单里的所有值 |
| 2 | `_candidate_settings()`（测试连接用）只换 `api_key`，没换 `llm_mode`；env 里默认是 `mock`，于是 `effective_mode` 仍是 `mock`，走进"还没填密钥"分支 | AppTest 复现：`st.session_state["cf_key_input"]` 里明明有 key，却仍然提示没填 | 有 key 时一并把 `llm_mode` 切成 `live` |
| 3 | 面板放在 `st.expander` 里；expander 收起时里面的 widget 不参与本轮渲染，Streamlit 会**回收它们的 widget state**，`cf_key_input` 随之消失 | 点「应用」后面板自动收起，再点「测试连接」→ widget 已空 | 面板移出 expander（始终可见）；`_candidate_settings` 额外回退到会话里的 `cf_session_api_key` |

修完在真实浏览器里走了一遍（CDP 真鼠标 + 真键盘，**不按回车**）：输入 → 点「应用」→ 侧栏 `模式：live（密钥来自本次会话）` → 点「测试连接」→ 真实打到 `api.deepseek.com`，用假 key 拿到 `HTTP 401`，界面显示"密钥无效或无权限（HTTP 401）。请到模型控制台确认密钥是否可用、是否欠费。"截图 `build/ui-test/12-connection-probe-result.png`。

### 第 2 条：策略无法回看历史版本

- 原来 ② 页只渲染 `repo.latest_strategy()`，旧版本在库里但界面上摸不到。
- 现在：`st.selectbox("查看哪一版策略", ...)`（v4（最新）/ v3 / v2 / v1），选中非最新时明确写「正在查看历史版本 v{n}（最新为 v{m}）。另外两个页面的『生成内容』默认引用最新一版策略。」；版本历史 expander 里给当前查看项标「← 正在查看」。
- 生成完不再就地渲染，而是写 flash + `st.rerun()`，保证新版本立即出现在选择器第一位。
- 浏览器实测：库里 4 版，选 v1 → 正文确实换成 v1 的内容，提示同步出现（截图 `build/ui-test/13-strategy-old-version.png`）。

### 第 1 条：图片分析与联网检索 —— 未做，先要定两个外部依赖

- 图片分析需要一个**视觉模型**（DeepSeek 的 `deepseek-chat` 不支持图片；要么换 Qwen-VL / GLM-4V / GPT-4o 系，要么接本地模型）。
- 联网检索需要一个**搜索 API**（Bing / Tavily / 博查 / 自建爬虫），并且要处理"检索结果是外部数据、需要人挑"的交互与留痕。
- 这两项都会改动"资料从哪来"的链路，牵到 `source_document` 的 `is_demo_data` / 来源类型口径，所以先问清依赖再动手。

### 教训（已能复用到下一次）

1. **普通按钮 + `text_input` 是陷阱**：要读用户刚输入的值，就必须走 form 提交（或 `on_change` 回调）。
2. **widget 只在被渲染的那一轮活着**：放进 expander / 条件分支里，收起就没了；关键状态要另存一份在 session_state。
3. **CDP 点长侧栏先 `scrollIntoView`**：按钮在折叠线以下时，坐标点击会落到别处（本次曾误点到桌面）。
4. **AppTest 能复现"提交时机"类 bug**：把假 probe 塞进去，断言"后端收到的 key"，比截图可靠。

---

## P5 补记三 · 模型可切换、图片读图、联网检索（用户第 1 条反馈的落地）

用户口径（2026-10-29）：「deepseekV4.1flash 就是视觉模型，因此模型连接栏需要可切换模型的功能；deepseek 的搜索功能也上线了」。

### 做了什么

| 能力 | 落点 | 关键约束 |
| --- | --- | --- |
| 主模型可切换 | 侧栏「主模型（生成用）」selectbox：选项 = `GET {base_url}/models` 拉到的真实清单 + 预设 + 当前值；选「自定义…」出现手填框 | **不硬编码模型 id**：哪个模型叫什么由服务商决定，本项目只负责拉取与兜底 |
| 视觉模型单独指定 | 「视觉模型（读图用）」selectbox，默认「跟随主模型」 | 读图与生成可以不同模型（`Settings.effective_vision_model`） |
| 图片 → 资料 | ① 页「🖼 导入图片（AI 读图成资料）」：上传 → 视觉模型转录 → **人核对/可改** → 确认入库 | 入库 `source_type = image_analysis`；提示词只允许写"图上可见的内容"，看不清必须写「看不清」 |
| 联网检索 → 候选资料 | ① 页「🔎 联网检索候选资料」：关键词 → 检索 → 候选逐条勾选 → 入库 | 入库 `source_type = web_search`，正文带出处 URL；**没勾的只是看过**，不冒充市场研究 |
| 检索服务配置 | 「检索服务」下拉（关闭 / DeepSeek / Tavily / 自定义端点）+ 端点输入 | 默认**关闭**；关闭时界面给"粘贴资料"的替代路径，流程照样跑完 |

### 动到的底层

- `core/enums.py`：`SourceType` 新增 `image_analysis`、`web_search`。
- `storage/schema.sql`：`source_document.source_type` 的 CHECK 放宽为四值，`user_version` 1 → 2。
- `storage/database.py`：新增 `_migrate_v1_to_v2()`——SQLite 改不了 CHECK，只能「建新表 → 搬数据 → 换名」；迁移期间关 FK，搬完用 `PRAGMA foreign_key_check` 复核，有孤儿就整体回滚。新表结构用 `_table_ddl()` 从 `schema.sql` 里抠出来，**不另写一份**，避免两边漂移。
- `config/settings.py`：新增 `vision_model`、`search_provider`/`search_endpoint`/`search_api_key`/`search_max_results`、`upload_dir`；`search_enabled` 与 `effective_vision_model` 两个派生属性。
- `services/vision_service.py`：OpenAI 兼容 multimodal（base64 data URL），错误全部翻译成中文动作（404 → "换成支持图片的模型"、空内容 → "该模型可能不支持图片"、无 key → "去模型连接里填"）。
- `services/search_service.py`：三种服务形状（tavily 把 key 放 body、deepseek/custom 用 Bearer），结果解析对 `results`/`data`/`items`/`organic_results` 都兼容；解析不出结果时给的是"换关键词或换服务"而不是假装成功。
- `ui/connection.py`：面板加两个模型下拉 + 检索配置 + 「刷新模型」按钮（拉清单成功会 `st.rerun()`，否则下拉框的选项还是旧的）。

### 测试

- `tests/test_vision_service.py`（11 条）：data URL 形状与 Authorization、跟随主模型、离线拒绝、超限/空文件、404/401/空内容/网络异常的中文文案、错误里不带明文 key、标题猜测。
- `tests/test_search_service.py`（12 条）：关闭时的开启指引、deepseek 与 tavily 两种请求体、解析变体、`max_results` 截断、401/404/非 JSON/空关键词/网络/超时、custom 端点同形状。
- `tests/test_sources_panels.py`（6 条）：① 页两个入口都在、检索关闭时给粘贴兜底、读图后核对并入库（`source_type=image_analysis`）、勾选候选按勾选数量入库（`web_search` + 出处）、新配置默认值。
- 全量：**202 passed**（原 173 + 29）；`--cov=.` → TOTAL **85.1%**（vision 90.5% / search 95.2%）。

### 仍然没验的（必须由人用真 key 走一遍）

1. **真实的模型清单**：`GET /models` 在这个服务商上返回什么 id，我无从得知（本机没有可用 key）。面板会把返回的 id 直接排序进下拉；拉不到就落回预设 + 手填。
2. **哪个模型真的吃图片**：读图走的是 OpenAI 兼容的 `image_url` 形式。如果服务商要求别的字段（例如 `image_base64`），会返回 4xx/空内容——界面会明确说"该模型可能不支持图片"，此时把「视觉模型」换成 Flash 系列即可。
3. **检索端点**：DeepSeek 检索的默认地址我按 `{base_url}/search` 猜了一版（`DEFAULT_ENDPOINTS`）；若 404，请把控制台给的真实检索路径填进「检索端点」，形状是 `{"query": ..., "max_results": ...}` + `Authorization: Bearer`。

### 教训

1. **"能切换模型"必须是拉清单，不是写死几个名字**：写死的那一刻就注定了用户手里的新模型用不上。
2. **CHECK 约束的迁移要一次做对**：SQLite 只能重建表，所以迁移函数必须复制数据 + 复核外键，且新表 DDL 从 schema.sql 抠出来，别手抄。
3. **新入口要提供"关闭时也能用"的路径**：检索默认 `none`，界面就说"粘贴资料照样跑"——否则没配 API 的人会以为功能坏了。

---

## P5 补记四 · 在浏览器里真的点一遍（模型切换 / 读图 / 检索）

### 为什么补这一遍

单元用例是 AppTest（进程内、无浏览器、无渲染），它能证明"状态转对了"，但不能证明"按钮看得见、点得动、文字没被挤成省略号"。这一轮补的是后者。

### 工具与坑

- 复用 `scripts/ui_connection_check.py` 的 `Driver`（CDP：`Runtime.evaluate` + `Page.captureScreenshot`），临时脚本放 `build/cdp_*.py`。
- **坑 1（真的浪费了两轮）**：`click_button()` 精确匹配 `textContent.trim() === text`，但 Streamlit 每次 rerun 会先渲染一帧骨架占位（按钮 textContent 是空串），恰好在那一帧调用就会报"找不到按钮"——而同一时刻手工 `querySelectorAll` 又能列出按钮。修法：`click_button()` 改成 40×100ms 轮询，找到才点。
- **坑 2**：`Page.reload` 后立刻断言会读到**半渲染**的页面（selectbox/dataframe 是空白灰框）。必须 `wait("document.body.textContent.includes('主模型')")` 再等 1s。
- **坑 3**：`Driver.shot()` 返回的路径不带 `.png` 后缀，直接喂给 `read_image` 会报"二进制文件"。

### 真的验到了什么（截图在 `build/ui-test/`）

| 步骤 | 结果 | 证据 |
|---|---|---|
| 侧栏面板 | `主模型（生成用）` / `视觉模型（读图用）` / `联网检索` / `检索服务` / `刷新模型` 全部可见 | `22-panel-models-ready.png` |
| ① 页新入口 | `🖼 导入图片（AI 读图成资料）`、`🔎 联网检索候选资料（勾选后入库）` | `21-page1-image-search.png` |
| 不填 key 点「刷新模型」 | 提示「先填密钥，才能拉取该服务商的模型清单。」 | `23-refresh-model-no-key` |
| 填假 key 点「应用」 | 侧栏与页头同时变 `live`（密钥来自本次会话） | `24-refresh-model-auth-error.png` |
| 填假 key 点「刷新模型」 | **真的发出了 GET /models**，返回 `HTTP 401`，界面显示「拉取模型列表失败（HTTP 401）；可以直接手填模型名。」没有崩 | `24-…png`、`25-…png` |
| 「清除」 | 回到 `mock（未配置密钥）`，页头横幅恢复离线样式 | 脚本断言 |

### 顺手修的一个可见问题

四个按钮放在 `st.columns(4)` 里，侧栏宽度不够，中文标签被截成「应…」「测…」「刷…」「清…」（截图 `25-…png` 就是这个状态）。改成两行两列后标签完整（截图 `26-panel-buttons-two-rows.png`）。

**教训**：紧凑容器里放中文按钮，按"列数"排版就要按"最窄可用宽度"验一遍，`width="stretch"` 不会自动换行。

### 仍然没有验的（只有真 key 能验）

1. 真实 `/models` 返回哪些 id；
2. 哪个模型真的吃 `image_url`（Flash 系列按用户说明应该是）；
3. DeepSeek 检索端点的真实路径与返回形状。

这三条在界面上都留了手填/换服务/换模型的出口，失败会给出中文原因而不是崩。

### P5 补记五 · 用户实测「检索开了却搜不了」的两个根因与空密钥坑（2026-10-29 16:16）

用户反馈：侧栏选了 `DeepSeek 检索`、`deepseek-flash` 也在模型列表里，但 ① 页仍写「联网检索未开启」；同一轮确认**识图可用**。

| # | 现象 | 根因 | 修法 |
| --- | --- | --- | --- |
| 1 | 端点留空时被判未开启 | `search_enabled` 只认 `search_endpoint`，而输入框的 placeholder 承诺「留空用服务默认地址」 | `SEARCH_DEFAULT_ENDPOINTS` 进 `config/settings.py`，新增 `search_endpoint_resolved`；`search_enabled` 改判它 |
| 2 | 选了下拉不点「应用」不生效 | 三个 selectbox 都在 `st.form` 里，表单提交才写 state；脏检测方案也无效（表单内 widget 值提交前不在 session_state） | 下拉移出表单、各带 `on_change` 立即写 state；表单只留文本框。caption 明写「下拉选完就生效」 |
| 3 | 点「检索」只报 `LocalProtocolError` | 空密钥拼出 `Authorization: Bearer `（尾部空格），h11 判非法头；文案又被 `redact` 的 `(?i)bearer\s+\S+` 吃掉线索 | 发请求前拦：无密钥 → 「检索需要密钥…」；含非 ASCII → 「密钥里混入了非 ASCII 字符…」；`except httpx.HTTPError` 附带异常文本 |

- 证据：`uv run pytest -q` → **210 passed in 22.25s**；`--cov=.` → **85.1%**（`TOTAL 2978 372 648 96`）。
- 浏览器侧：以 `CREATORFLOW_SEARCH_PROVIDER=deepseek` 起服务，① 页展开检索后显示 `检索服务：deepseek · 端点 https://api.deepseek.com/v1/search` + 「检索关键词」输入框 + 「检索」按钮（`build/ui-test/29-search-panel-open.png`）。
- 端点与请求形状已用真实地址验过：`POST https://api.deepseek.com/v1/search` 带假 key → **HTTP 401**，`search_web` 抛「检索服务拒绝了这个密钥（HTTP 401）。」⇒ 404 才需要手填端点，401 就是 key 的问题。
- 教训：**CDP 驱动 Streamlit 有两个死区**——`[role="option"]` 点击不生效（下拉需要真实鼠标事件）、`Input.insertText` 后续焦点丢失会把中文追加进上一个输入框（表现为非 ASCII HTTP 头）。自动化脚本要么绕开下拉，要么每次输入前先 `focus()` 并清空。

### P5 补记六 · 检索端点按官方文档改正（2026-10-29 16:3x）

用户真机复验：`检索端点不存在（HTTP 404）：https://api.deepseek.com/v1/search` —— 说明我上一版按 OpenAI 兼容形状**推断**的路径是错的（这条在 `.env.example`、AI 说明与答辩卡里都标注过是推断值，这次正好被证实）。

查官方文档（`api-docs.deepseek.com/api/search/`）确认：

- 路径：`POST /v1/tools/search`
- 请求体：`query`（≤128 字）、`count`（1–50，默认 10）、`ori_question`、`localization`、`need_content`
- 响应：`results[]`，每条 `rerank_score / title / url / snippet / summary / content / site_name / site_icon / date / authority`；`summary` 是给模型读的长摘要（600–800 字），`snippet` 只适合给 UI 看

改动：

| 文件 | 改动 |
| --- | --- |
| `config/settings.py` | `SEARCH_DEFAULT_ENDPOINTS["deepseek"]` → `https://api.deepseek.com/v1/tools/search` |
| `services/search_service.py` | deepseek 走独立分支：body `{"query", "count", "need_content": False}`；`_parse_hits` 的摘要优先级改为 `summary → snippet → content → description → text`（入库正文要用长摘要，否则存进去只有一句话） |
| `.env.example` | 默认地址注释同步 |
| `docs/deliverables/ai-usage.md` | 缺口表：检索「上一次打在旧路径返回 404，改正后尚未复验」；默认地址行改为「取自官方文档」 |
| `tests/test_search_service.py` | 形状断言改为 `{"query":…, "count":5, "need_content":False}`；新增 1 条官方响应形状用例（`summary` 入库） |

- 证据：`uv run pytest -q` → **211 passed in 21.86s**。
- 探测经验：`api.deepseek.com` **先鉴权再路由**，所以用假 key 探测不同路径全返回 401，无法据此区分路径是否存在——只能靠文档或真实 key 试。这条已写进教训，避免下次再用"401 说明路径对"的错误推理。

### P5 补记七 · 「让 AI 查资料」：搜索 → 读正文 → 总结（2026-10-29 17:0x）

用户原话：「检索没问题了，但是我需要的是 ai 搜索、查看内容、总结内容」。
上一版只做到"给词 → 退候选链接"，人得自己点开每一条看。这一版补上后半段：

| 步骤 | 实现 | 落点 |
| --- | --- | --- |
| 拆检索词 | 新增提示词模块 `research_plan_v1`（输出 `{"queries": [...]}`，最多 3 条） | `core/prompts.py`、`core/llm_io.py::QueryPlanOut` |
| 读正文 | 新增 `fetch_page()` 走官方 `POST /v1/tools/fetch`，返回 `{title, content(Markdown)}`；正文上限 20000 字 | `services/search_service.py` |
| 总结 | 新增 `research_summary_v1`：把 `[W1] 标题 + 链接 + 正文` 交给模型，输出 `summary / key_points / caveats / used_ids` | `core/llm_io.py::ResearchBriefOut` |
| 入库 | `ResearchResult.as_source_text()` 生成"AI 检索整理（未逐条核实）+ 摘要 + 要点 + 仍需核实 + 网页出处表" | `services/research_service.py` |

- 新增 `services/research_service.py`（约 300 行）：`ResearchDoc` / `ResearchResult` / `ResearchError` / `run_research(...)`。失败降级三档——拆词失败用原问题、抓正文失败退回检索摘要（标注"未抓到正文"）、总结失败退回摘要原文并写明"模型总结失败"。
- `LLMClient` 与 `PromptRegistry.render()` 增加 `extra: dict[str,str]` 形参（只给研究类模板吃 `question` / `web_block`，不另造一套参数表）；`_STAGE_BY_MODULE` 把两个新模块归到 `content` 阶段（`prompt_run.stage` 的 CHECK 只有三值）。
- mock 模式同步实现 `_research_plan_out` / `_research_summary_out`，离线演示也能看到"拆词 + 摘要"两步，且摘要里明确写"离线演示，不是任何真实网页内容"。
- ① 页新增 expander「🧠 让 AI 查资料（搜索 → 读正文 → 总结）」：问题输入 + 每个检索词取几条 + 读几篇正文 + 「开始查」；结果区展示摘要/要点/仍需核实/看了哪些网页，并给可编辑的标题与正文，确认后存为 `source_type=web_search` 的资料。
- 证据：`uv run pytest -q` → **223 passed in 21.87s**（新增 `tests/test_research_service.py` 10 条 + ① 页入口 2 条）；浏览器实测面板可见（`build/ui-test/32-research-panel.png`）。
- 边界（必须写进材料，别当已验）：`research_plan/summary` 在**真实模型**下的效果尚未真机验证；检索与抓取已在真实密钥下打通（用户实测）。

### P5 补记八 · 漏 import 的 `NameError`：为什么 223 条用例没拦住（2026-10-29 16:4x）

用户实测截图：点「开始查」→ `NameError: name 'get_llm' is not defined`（`ui/project_page.py:335`，
`_research_panel` 里调用 `get_llm(settings)` 但 `from ui.runtime import (...)` 的清单漏了它）。

**为什么测试全绿却能用崩**：那一轮新增的 2 条面板用例只断言"入口在不在、文案对不对"，
**没有任何一条真正按下「开始查」**。按钮分支（拿 llm → 调 run_research → 渲染结果）在测试里
一次都没被执行过，于是漏 import 属于"代码路径从未被走过"，而不是"断言写松了"。

修法与防复发：
- `ui/project_page.py` 的 `from ui.runtime import (...)` 补上 `get_llm`。
- 新增 `tests/test_sources_panels.py::test_点开始查能真正跑起来`：以 `SEARCH_PROVIDER=deepseek` 起页面，
  monkeypatch `ui.project_page.run_research` 返回固定 `ResearchResult`，**真的点一次按钮**，
  断言无异常 + 收到问题 + 摘要出现在页面上。
- 反向验证这条用例真的有效：把 `get_llm` 从 import 里删掉再跑 → 用例以完全相同的
  `NameError: name 'get_llm' is not defined` 失败；恢复后通过。**用例是真能拦住的，不是摆设。**
- 顺带用 `pyflakes` 把 `app.py config core services storage ui scripts` 全扫了一遍：
  没有其它"未定义名字"，只有 8 处未使用的 import 与 1 个无占位符的 f-string（不影响行为，未动）。

证据：`uv run pytest -q` → **224 passed in 22.80s**。
教训（第 5 条，进材料口述版）：**"控件在不在"和"按下去会不会炸"是两件事**；凡是按钮背后有分叉逻辑的，
测试必须把按钮按一次，否则覆盖率数字好看、路却是断的。

### P5 补记九 · 双击 `start.bat` 没反应：三个叠在一起的原因（2026-10-29 16:5x）

用户原话：「`D:\DSH\work output\CreatorFlow\start.bat` 无法通过此文件启动」。

三个原因全是真的，而且都不在 Python 代码里，所以 233 条用例一条都拦不住：

| # | 原因 | 证据 | 修法 |
| --- | --- | --- | --- |
| 1 | **`start.bat` 是 LF-only**（之前那次"行尾归一化"把它变成了 LF） | 读字节：`LF=49 · CRLF=0` | 重写为 CRLF；`make_package.py` 增加 `add_file()`，`.bat/.cmd/.ps1` 进包前强制 `to_crlf()` |
| 2 | **Streamlit 首次运行问邮箱**，评审机第一次双击就卡在 `Email:` 那一行 | 包内实测日志出现 `Welcome to Streamlit! … Email:` | 启动加 `--server.headless true`（跳过提问），浏览器改由 `scripts/open_browser.py` 等 `/_stcore/health` 200 后再开 |
| 3 | **`pick_port.py` 在 Windows 上判断失真**：先 `SO_REUSEADDR` 再 bind，Windows 允许抢占已占端口 → 8501 被占还返回 8501，Streamlit 随即报端口占用退出 | 8501 有实例在跑时仍 `pick_port → 8501` | 去掉 REUSEADDR，改成"先 connect 探活，再 bind 确认"；实测有占用时返回 8502 |

新增回归用例（`tests/test_packaging.py`，9 条）：脚本一律 CRLF（含 `.ps1`）、`start.bat` 无 BOM 且含 `streamlit run app.py`、`.bat` 打包进 zip 后仍是 CRLF、包里没有 `.env`/数据库、`pick_port` 会跳过已占用端口、`start.bat` 必须带 `--server.headless true` 与 `open_browser.py`、`wait_ready` 对关着的端口必须返回 False。

包内真机验证（解压后用自带 `runtime\python.exe` 跑）：`--server.headless true --server.port 8595` → `/_stcore/health` **1.6s 返回 200**，不再出现邮箱提问。

教训（第 6 条）：**"Python 层面全绿"和"双击能不能用"是两层事**。交付包的门禁必须有一条"从包里真跑一次启动脚本"，否则坏的是外壳，测试永远看不见。

### P5 补记十 · 点「应用」后浏览器报 `removeChild`：浏览器整页翻译 + Streamlit（2026-10-29 17:2x）

用户截图：「未找到错误：未能在"节点"上执行 "removeChild"：被移除的节点不是该节点的子节点」，
发生在**填入 API Key 之后**。

排查结论（不是我们的业务逻辑错误，但必须在本机兜住）：
1. Streamlit 自带的 `index.html` 是 `<html lang="en">`，Edge/Chrome 因此把这一页判成**英文**，
   弹出「翻译 英语 页面?」（本项目早前的桌面截图里就拍到过这个气泡，当时没意识到后果）。
2. 用户点了翻译之后，浏览器会复制/替换 DOM 节点；Streamlit 下一次重渲染按旧引用
   `removeChild`，于是 `NotFoundError`。**任何状态变化都会触发**，所以"加了个 key 就报错"完全对得上。
3. 我们的面板里还有两处"条件渲染的输入框"（自定义模型名 / 检索端点），会额外造成 widget 增删，
   在翻译场景下最容易踩到这一步。

处置（三层，都不改变产品行为）：
| 层 | 做法 | 验证 |
| --- | --- | --- |
| 入口 | 新增 `ui/html_hints.py`：零高度 `components.html` 里用同源 iframe 把父页面 `lang` 改成 `zh-CN`、并插入 `<meta name="google" content="notranslate">`；`app.main()` 开头调用，失败静默 | CDP 实测 `document.documentElement.lang === "zh-CN"`、`meta notranslate` 存在、`stException` 为空 |
| 面板 | 两个条件渲染的 `text_input` 改成**常驻 + disabled**（widget 集合跨 rerun 恒定） | 新增用例：切「检索服务」前后，面板里「自定义模型名」「检索端点」各恰好 1 个 |
| 说明 | README §8 与 `docs/deliverables/qa-prep.md` 加 Q14：报错来源、页面已做的兜底、"不翻译此网站"的操作 | — |

证据：`uv run pytest -q` → **235 passed**（新增 2 条：输入框数量恒定、页面声明中文）。
教训（第 7 条）：**浏览器本身会改你的 DOM**。依赖前端框架的应用，一定要显式声明页面语言，
并把"条件渲染"改成"常驻 + 禁用"，否则用户在浏览器里点一个翻译按钮，你的应用就"挂了"。

### P5 补记十一 · 用户第三轮反馈：资料可编辑 / 策略选资料 / 视频文案（2026-10-29 17:4x）

用户原话（m03182）：「项目与资料处，只能看到资料标题，无法点击进去，详细查看、修改 / 策略工作台只能看到资料数量，无法选择应该用什么资料 / 内容编辑与审核需要不止生成短视频脚本，还要有搭配的视频文案」。

三条都成立，分别处理：

| # | 问题 | 做法 | 关键取舍 |
| --- | --- | --- | --- |
| 1 | 资料只能看标题 | `Repository.update_source()` + ① 页「查看 / 修改某条资料」：选一条 → 看全文/来源类型/字数/是否演示 → 改标题、改正文 → 保存；删除要勾「确认删除」 | **改正文会清空这条资料的「已验证」关联**（`DELETE FROM claim_source WHERE link_status='validated'`）。理由：关联的含义是"这句主张引用过这条资料"，正文一改就可能不再成立，继续挂着旧的"已验证"就是假证据。只改标题不动关联 |
| 2 | 策略只能用全部资料 | ② 页加 `st.multiselect("这次用哪些资料")`（默认全选），`generate_strategy(..., source_ids=[...])` 只把选中的喂给模型；传了不存在的 id 报中文错 | 模型看不到的资料它不可能引用——这是最省事也最诚实的"限定事实边界"，比事后过滤主张可靠 |
| 3 | 只有脚本没有口播文案 | 新增第三类内容 `ContentType.video_copy`（「视频文案（口播稿）」）：独立版本、独立主张、独立审核；`structured_sections["segments"]` 必须非空（与脚本的 `shots` 同规格）；③ 页脚本视图多一个「顺手生成配套口播文案」 | 不塞进脚本里当附属字段：口播稿的每句话也要能逐条标来源、逐条确认，混在一篇里会让"哪句没核实"被体裁差异糊掉 |

配套改动：
- `core/enums.py::ContentType` 加 `video_copy`；`storage/schema.sql` 的 CHECK 放宽并把 `user_version` 抬到 **3**；`storage/database.py` 新增 `_migrate_v2_to_v3()`（重建 `content_draft` 表；**必须先关 `foreign_keys`**，否则 `claim.content_id ON DELETE CASCADE` 会在 DROP 表时把全部主张级联删掉——这是本轮最危险的一处）。
- `core/prompts.py` 加 `video_copy` 的体裁提示、`PromptSpec("video_copy", "video_copy_v1", ...)` 与形态约束；`services/llm_client.py::_STAGE_BY_MODULE` 加映射（`prompt_run.stage` 的 CHECK 只有三值，归 `content`）；`services/mock_llm.py` 加离线分支。
- `services/export_service.py` 章节号改成**固定槽位**：2 短视频脚本 / 3 视频口播文案 / 4 社交平台文案 / 5 来源清单 / 6 待核实清单 / 7 审核记录 / 8 说明。缺哪类就空着——不同项目的导出件章节号一致，横向比对不会错位（试过"按存在顺序动态编号"，会让只有脚本的项目把来源清单压到 5，反而更难对）。
- 页面文案同步：③ 页副标题改「三类内容」、④ 页导出说明、README §8 限制、`ai-usage.md` 调用点 5 → **6 处**。

证据：新增 `tests/test_feedback_fixes.py` 8 条 + `tests/test_sources_panels.py` 2 条（资料详情可展开、策略页有选资料控件且默认全选）；全量 **245 passed in 36.60s**，TOTAL **84.2%**。浏览器实测截图：`build/ui-test/33-source-detail.png`（资料详情）、`34-strategy-source-picker.png`（选资料）、`35-editor-video-copy.png`（三类内容）、`37-video-copy-view.png`（口播文案成品，含 4 条待核实主张）。

教训（第 8 条）：**给用户"改数据"的能力，就要同时定义"改完之后旧结论怎么办"**。改资料正文如果不撤销旧关联，整个"可溯源"的主张会在一次编辑后变成假话。

### P5 补记十二 · 真 API 输出"完全不够详尽"（2026-10-29 18:1x）

用户（m03421）：「短视频脚本出现重大问题，完全不够详尽 / 视频文案也出现问题，要增强字数与相关性」，并说明是**用 API 生成的**（m03524）。截图里的口播稿正文只有一句「这条口播按分镜顺序讲清四件事…」。

根因不是模型不行，是**我们没有设门槛**：

| 层 | 旧状态 | 现在 |
| --- | --- | --- |
| 提示词 | 「3–5 个分镜」「每段标出镜号」——模型照做了，3 镜一句话也算完成 | 脚本要求 8–12 镜、每镜 vo 25–60 字、body 500–900 字并含「60 秒结构 + 逐镜 + 拍摄剪辑注意」；口播稿要求与分镜一一对应、每段 30–70 字、body 350–700 字；都明确禁止「本条视频讲清了…」这类元描述 |
| 机器校验 | `_check_content_shape` 只查"有没有 shots/segments"，一句正文、1 个分镜也能过 | 新增 strict 档：脚本 <6 镜或 body <300 字、口播 <4 段或任一段 <20 字或 body <250 字、社交 <80 字，一律判不合格 |
| 失败处置 | 校验在生成返回之后，出来什么就存什么 | 把 strict 校验作为 `check` 回调**塞进 LLM 客户端的修复重试环**：不合格 → 带着中文原因（如「只给了 1 个分镜，至少要 6 个」）再问一次，最多 2 次；仍不达标才报错，不落库 |

关键设计：`check_content_detail()` 抛 `ValueError` 而不是 `PipelineError`，客户端据此走既有 `SCHEMA_MISMATCH` 修复路径——不用给"内容太少"新造一套重试机制；错误文案也分了叉（「写得太单薄（原因），正在重写」/「重写后仍不达标」），用户一眼能看懂是被质量门槛拦下的，而不是"格式错误"。

离线演示同步升级（`services/mock_llm.py`）：`_SHOT_PLAN` 固定 8 镜（钩子/场景/细节一/细节二/流程/对比/价格规则/收尾动作），并从资料里切句组成事实池（`_fact_pool`，≥20 字的句子才要），所以 mock 也能出 8 镜 970 字脚本、8 段 521 字口播——离线演示与真实交付是同一个标准。

证据：`test_lc13_thin_content_is_sent_back_for_repair` 用 MockTransport 先回"一句话脚本"再回合格稿，断言 `attempts == ["failed","ok"]` 且首条 `error_class == SCHEMA_MISMATCH`；`test_严格模式拒收只有三个分镜的脚本` 等 4 条守住门槛，`test_非严格模式保留旧的宽松行为` 保住单元级流程测试不被交付门槛打翻。全量 **250 passed**。截图 `build/ui-test/38-detailed-script.png`（8 镜分镜表）。

教训（第 9 条）：**提示词决定下限，校验才决定底线**。只写"要详细"没用，必须让"不够详细"变成一次失败——而且要把失败原因喂回模型，否则它只会重复同一句话。

### P5 补记十三 · 按《短视频脚本 Agent 预设》重做脚本提示词（2026-10-29 18:2x）

用户（m03588）贴出一份《短视频脚本 Agent 预设》：黄金四段式（带时间码与占比）、七种钩子库（必须声明用了哪种 + 备选变体）、分镜表最小字段集（镜号/时间码/景别/画面/口播/音效/时长）、字段硬约束（口播单句 ≤18 字、景别只能五级、音效精确到类型、首镜与转场 1 秒、每镜 ≤5 秒）、节奏规则、输出前自检清单 8 条。上一轮（P5 补记十二）只做到"长度门槛"，这一轮把**结构**也写进提示词与校验。

| 位置 | 改了什么 |
| --- | --- |
| `core/llm_io.py` | `ShotOut` 从 5 字段扩到 8 字段（新增 `timecode` / `shot_size` / `audio`）；新增 `SHOT_SIZES` 常量与 `shot_size` 校验器，`中近景偏特` 这类混合词直接被 pydantic 拒掉 |
| `core/prompts.py` | 新增 `VIDEO_SCRIPT_SYSTEM`（编导角色 + 5 条硬性边界 + 四段式 + 钩子库 + 节奏规则）；`video_script` 提示词版本抬到 **v2**、`video_copy` 到 **v2**（语义变了，旧记录必须能区分）；`_shape_hint` 列出 8 个字段与 5 条约束 |
| `core/workflow.py` | 严格档逐镜检查：时间码必须匹配 `^\d{2}:\d{2}-\d{2}:\d{2}$`、景别必须五级之一、`audio` 必填、`vo` ≤18 字，任一条不满足给中文原因（会被喂回模型重写） |
| `services/mock_llm.py` | 离线演示改成 12 镜 × 5 秒的完整骨架（钩子→场景→全貌→两个细节→过程→对比→卖点动作→规则→价格→出处→CTA），每镜带时间码/景别/音效；body 含「钩子声明 + 四段分配 + 分镜 + 自检结论 + 拍摄注意」 |
| `services/export_service.py` | 导出分镜表列改为「镜号/时间码/景别/画面/口播/音效/BGM/时长」 |
| `ui/editor_page.py` | 页面分镜表列同步为同一套 |

实测（mock）：脚本 body **1709 字 / 12 镜**、口播稿 body **717 字 / 12 段**；真机截图 `build/ui-test/41-shot-table-final.png` 可见时间码 00:00-00:05 → 00:45-00:50 连续递增、景别五级、音效到类型。

新增用例：`test_严格模式拒收缺时间码或景别不规范的分镜`（三种坏分镜各断言一条中文原因）。全量 **251 passed**。

一个操作教训（第 10 条）：改 `ui/*.py` 后必须重启 Streamlit 进程——第一版截图仍显示旧列名（镜头/时长/旁白/字幕），因为进程里还是旧模块；"代码改了但截图没变"先怀疑进程，再怀疑代码。

### P5 补记十四 · 用户实测三个新问题（2026-10-29 18:3x）

用户连发三张截图：① 点「再生成一版」报 `sqlite3.IntegrityError: UNIQUE constraint failed: prompt_run.idempotency_key, prompt_run.attempt`；② 口播稿「只有 241 字，至少要 250 字…重写后仍不达标」；③ 生成失败后页面还停在「正在生成……」。

| 问题 | 根因 | 修法 |
| --- | --- | --- |
| 唯一键冲突 | `idempotency_key` 只由「版本号」构成（`content:{pid}:{type}:v{version}`），而**版本号只在成功落库后才前进**。生成失败 → 版本号不变 → 再点一次还是同一个 key、attempt 又从 1 开始 → 撞 `UNIQUE(idempotency_key, attempt)` | key 末尾加运行期随机后缀（`uuid4().hex[:12]`）。同一次生成内部的重试仍共享 key（幂等语义没变），两次独立生成不再相撞 |
| 241 字被判不合格 | 门槛写死 250；但 8 段 × 30 字 = 240，是模型在"每段 30–70 字"约束下的**合规下限**——门槛比下限还高，于是合规输出被打回，修两轮也过不去 | 抽出常量 `VIDEO_COPY_MIN_CHARS = 200`（给"段数少但每段足量"留余量），错误文案改成带缺口的引导：「至少要 200 字（还差 X 字）：请把每段补到 30–70 字，逐段给具体信息，不要只写一句概括」 |
| 失败后一直"正在生成" | `with st.spinner(...)` 里 `st.stop()`：StopException 让 spinner 的收尾没跑完，状态容器停在进行中 | 改用 `st.status(expanded=False)` + 三处显式 `status.update(state="complete"/"error")`，失败时**同时** `st.error(...)`（状态标签收起来后仍看得见原因）；抽成 `_generate()` 一个函数，三个生成入口共用 |

顺手修的显示 bug：脚本标题写死「（8 镜）」、口播标题写死「（8 段）」，与实际的 12 镜 / 12 段不一致 → 改成 `len(shots)` / `len(segments)`。

新增 `tests/test_generation_regressions.py` 两条：`test_连续两次失败生成不会撞_prompt_run_的唯一键`（用一个必失败的假 LLM 连跑两次，断言两次幂等键不同、且不抛 IntegrityError——这条在修之前会红）、`test_生成失败后界面不会停在正在生成`（AppTest 真点按钮，断言行内 `st.error` 有「生成失败」、`st.status` 的 state 是 error 且没有「正在生成」的 label）。

真机复验：浏览器连点两次「再生成一版」→ v10 正常生成、`stException` 为空、页面无「正在生成」。全量 **253 passed**。

教训（第 11 条）：**幂等键必须唯一标识"一次请求"，不能唯一标识"一个位置"**。用版本号当 key 很自然，但失败不推进版本号时，key 就会重复——这是"看起来对、只在失败路径上炸"的典型。

### P5 补记十五 · 口播稿改为脚本的下游产物 + 分镜可编辑（2026-10-29 18:4x）

用户（m03793）：「短视频文案应当是脚本完成后，根据脚本和镜头，生成文案 / 直接在生成完脚本后，出现按钮、点击生成文案 / 镜头也需要可以修改的功能」。三条都在说同一件事：**口播稿不是独立体裁，是脚本分镜的下游**。

| 原来的问题 | 现在 |
| --- | --- |
| 口播稿只看 `sources + strategy`，自己编段数，与脚本的镜数、镜号、信息点都对不上 | `generate_content(..., script_id=...)`：取脚本（或最新一版）→ `script_block_of()` 把 12 个分镜压成文本块塞进提示词 → 要求"段数 = 分镜数、`shot_no` 用脚本镜号" → `check_content_detail(..., expected_shots=N)` 逐条核对段数与镜号覆盖，不合就判不合格并带着原因重写 |
| 按钮在页面顶部，看不见脚本就点了 | 按钮移到脚本正文与分镜表下方：「按这一版分镜生成口播文案」（已有口播稿时显示「…重新生成…」） |
| 没有脚本时点了会生成一篇跟分镜无关的稿子 | 直接拒：`还没有短视频脚本：先在「③ 内容编辑与审核 → 短视频脚本」生成一版脚本，再按那一版的分镜生成口播文案。` |
| 分镜只能看，改一个字都要重生成整篇脚本 | 分镜表换成 `st.data_editor`（可增删行、景别是下拉、时长是数字列），配「这次改了什么」备注 + 「保存分镜为新版本」→ 走 `edit_content(structured_sections={"shots": ...})` 生成新版本，旧版本仍可回看 |

分镜编辑的校验与生成时同一套：时间码 `00:00-00:05`、景别五级、画面非空、音效必填、口播 ≤18 字、时长 0.5–60 秒，任一不合直接指出**第几行**哪个字段——不让人改出"能存进去但导出才炸"的数据。

证据：`generate_content` 的 `script_id` 路径有 3 条用例（无脚本被拒 / 段数与镜数不符被判不合格 / mock 逐镜对应）；真机点「按这一版分镜重新生成口播文案」→ 库里 `video_copy v7` **12 段、`shot_no` 1..12 与脚本 `v10` 的 12 个分镜一一对应、正文 889 字**；截图 `build/ui-test/44-shot-editor-and-copy-btn.png`（可编辑表格 + 备注 + 保存按钮 + 配套口播按钮）。全量 **255 passed**。

一个连带发现：`test_生成失败后界面不会停在正在生成` 因为按钮改名而失败（`ValueError: '顺手生成配套口播文案' is not in list`）——**改按钮文案等于改测试契约**，这次顺手把该用例改成先落一版脚本再造按钮，反而更贴近真实路径。

### P5 补记十六 · 生成时可指定资料 / 策略版本 / 自己的想法，策略可单独导出（2026-10-29 18:5x）

用户（m03887）问「短视频脚本和社交文案是根据什么生成的？有没有参考策略工作台？」，并要求「生成文案的时候可以选择参考的资料和策略工作台，还要有可以添加自己的想法内容」「策略工作台也需要可以导出」。

先答问题（改之前的真实情况）：内容生成的输入是 **项目信息 + 该项目全部资料 + 最新一版策略摘要 + 内容类型预设**（`_CONTENT_USER` 模板里 `$strategy_block` 就是策略摘要：目标 / 核心信息 / 内容支柱 / 待补信息）；口播稿还额外吃「所选脚本的分镜原文」。也就是说**策略一直有被参考，但只有"最新那一版"，资料只有"全部"，而且没有地方写"我想要什么"**。

| 改了什么 | 细节 |
| --- | --- |
| 资料可选 | `generate_content(..., source_ids=[...])`：只把勾选的资料塞进 `sources_block`，模型根本看不到没选的；选到不存在的 id 报「这几条资料已经不在了」；一条不选报「至少要选一条资料」 |
| 策略可选版本 | `strategy_id` 已存在但页面没暴露，现在给出「参考哪一版策略」下拉（默认最新） |
| 自己的想法 | `user_note` 进模板新段「本次作者自己的要求（优先级高于上面的策略，但不得违反资料与事实约束）」；空着给占位「（本次没有额外要求）」；写了会进 `review_event.note`（「含作者自述要求」）——**谁提的要求要留痕** |
| 提示词版本 | 三个内容模板都多了一段输入，版本抬级：`video_script_v3` / `social_post_v2` / `video_copy_v4` |
| 策略导出 | 新增 `build_strategy_markdown()` + `export_strategy()`：8 节（目标/受众洞察（假设标注）/核心信息/内容支柱/渠道计划/执行清单/还缺什么/说明），落 `.md` + 写 `export_record`（`strategy_version=sN`）+ 写一条 `target_type=strategy` 的 `exported` 事件；② 页按钮「导出这一版策略（Markdown）」+ 下载按钮 |

设计取舍：策略导出**只导策略本体**，不含正文与待核实清单（那是 ④ 页的完整方案导出）；文件名沿用 `{prj}_{时间}_s6-v0-p0.md` 规则，前缀 `s6` 就能看出是"第 6 版策略单独导出"。

证据：`tests/test_generation_inputs.py` 9 条（勾选资料才进提示词、不选就不出现、想法原样进提示词、空想法给占位、指定旧版策略不喂最新版、不存在的资料报错、空选择被拒、策略导出 8 节齐全且写事件与记录、无策略时明确拒绝）；真机：生成设置三件套渲染正常（`build/ui-test/46-editor-generation-settings.png`），策略导出落 `exports/prj_99072112ed214417_20261029-184918_s6-v0-p0.md`（5598 字节）并出现下载按钮（`build/ui-test/47-strategy-export.png`）。全量 **264 passed**。

### P5 补记十七 · 「连试 10 次全部失败」：其实是输出被 max_tokens 截断（2026-10-29 19:0x）

用户（m04029）：「我试了10次，没有一次成功的 / 都是这个原因」，截图报：

```
生成失败：模型这次写得太单薄（Unterminated string starting at: line 122 column 18 (char 40)，重写后仍不达标）
错误类型：INVALID_JSON
```

两个独立的错叠在一起：

| # | 根因 | 为什么难看出来 |
| --- | --- | --- |
| 1 | `LLM_MAX_TOKENS` 默认 **2000**，而 12 镜分镜脚本 + 逐镜口播要 4000+ token | 服务端不会报错，只会把 JSON 切在半句（`finish_reason == "length"`），重问同一句必然再截断——所以 10 次全失败，不是模型偶然抽风 |
| 2 | `thin = isinstance(exc, ValueError) and not isinstance(exc, ValidationError)`，而 `json.JSONDecodeError` **是 ValueError 的子类** | 于是"JSON 解析失败"被归到"内容太单薄"的分支，用户看到一句内容评价，完全猜不到是长度上限 |

修法：

1. **认 `finish_reason`**：`_call_live` 把 `finish_reason == "length"` 记成 `_CallResult.truncated`；`generate_json` 在解析 JSON **之前**先判它，命中就 `max_tokens × 2`（4000 → 8000）重问，**不占用修复预算、不把残句喂回模型**；两次仍截断才报错，文案给可操作动作（"把 `CREATORFLOW_LLM_MAX_TOKENS` 调大后重试"）。
2. **按来源分类异常**：`thin` 显式排除 `json.JSONDecodeError`，JSON 语法错误走「模型输出格式异常」，只有业务 `check` 抛的 `ValueError` 才说"写得太单薄"。
3. **默认值抬高**：`LLM_MAX_TOKENS` 2000 → **4000**（`.env.example` 同步），12 镜脚本一次就够。

证据：`tests/test_truncation.py` 3 条——截断后自动放宽上限并成功（断言第一次用 `settings.max_tokens`、第二次是它的两倍）、始终截断时报的是 `max_tokens` 而不是"太单薄"、普通 JSON 错误不会被说成内容问题。全量 **267 passed**。真机（mock）重生成 → v11、12 镜、无异常。

教训（第 12 条）：**错误分类要按"异常从哪来"分，不能按"它是不是某个基类"分**。`ValueError` 太宽，一个子类就把两条完全不同的处置路径合并了；再叠上一个不报错的服务端截断，就成了"每次都失败、原因还是错的"。

### P5 补记十八 · 真实模型的 claims 字段名不规范（SCHEMA_MISMATCH 52 条）（2026-10-29 19:1x）

用户（m04078）：「这是什么原因？仅告诉我原因」，截图 `生成失败：模型输出格式异常，已重试修复仍失败 · SCHEMA_MISMATCH`。上一轮刚修掉"截断被误报成太单薄"，这一轮才是真正的格式问题。

证据来自我们自己的调试留档 `logs/debug/video_script-20261029-190619.txt`（22857 字节），开头就是 `52 validation errors for ContentOut`。模型写的是：

```json
"claims": [{"claim": "帆布包主体为12安棉帆布。", "source_ids": ["S1"], "claim_kind": "fact"}]
```

我们的契约是 `{"text", "evidence_text", "candidate_source_ids", "claim_kind"}`、`claim_kind ∈ factual/inference/missing_info`。因为 `_Out` 是 `extra="forbid"`，每条 claim 至少四类错（缺 text、多 claim、多 source_ids、枚举不符），13 条 claim 就是 52 条。

更关键的是**修复重试为什么没救回来**：我们喂回去的是 pydantic 的英文报错（`Extra inputs are not permitted` 之类），模型不知道自己该把 `claim` 改名叫 `text`，于是两次重试写出一模一样的东西。

处置分两层：

| 层 | 做法 | 理由 |
| --- | --- | --- |
| 解析层 | `ClaimOut` 加 `mode="before"` 归一化：`claim/content/text_/claim_text/statement → text`、`source_ids/sources/source_id/supported_by → candidate_source_ids`、`claim_kind` 收敛（fact/facts/事实 → factual，infer/推断/推测 → inference，missing/待补/缺信息 → missing_info）；别名键从 dict 里 pop 掉，避免再被 `extra="forbid"` 判成多余字段 | 这些别名**语义上毫无歧义**，让整份内容因为叫法不同而作废是拿用户体验换教条 |
| 契约层 | `_CONTENT_USER` 明确列出 claims 四字段 + 示例 JSON + 三值枚举；`_REPAIR_USER` 追加「不接受 claim/content/source_ids 这类别名」 | 光靠英文校验错，模型学不会；得用人话点名 |

**红线没有被放宽**：`review_status` / `reviewer_note` 不在别名表里，模型仍然无法自己写审核状态——`test_模型仍不能自己写审核状态` 与新加的复现脚本都验了这一点（`review_status` 被拒，报错里含字段名）。

模板变了 → 版本抬级：`video_script_v4` / `video_copy_v5` / `social_post_v3` / `claim_repair_v2`（旧记录的产出必须能和新契约区分开）。

证据：
- 新增 `tests/test_llm_io_aliases.py` **11 passed**（别名归一、单个 source_id 收成列表、6 组枚举同义值收敛、review_status 仍被拒、整份 ContentOut 两条别名 claim 一并归一、缺正文仍报错）。
- 用日志里模型真实吐出的形状直接喂 `ContentOut.model_validate(...)` → **校验通过**，两条 claim 都归到 `factual` 且来源正确；同一份数据加 `review_status` 仍被拒。
- 全量 `pytest -q` → **278 passed**（上一轮 267）。

教训（第 12 条）：**"严格"要放对位置**。对事实与审核状态必须一寸不让；对模型把 `claim` 写成 `text` 这种纯叫法问题，宽容比严格更能保住"可交互验证"——用户要的是能跑通且可核查的结果，不是一场关于字段名的考试。

### P5 补记十九 · 收尾：清空占位数据 + 补齐三个缺失入口（2026-10-29 19:3x）

用户（m04125）：「进入收尾环节，删除所有的测试占位项目。注意：仍然缺少新建项目、选择导出内容、调整导出位置以及缺少导出后可点击进入导出文件位置的弹窗」。

**一、清空占位数据（可复跑）**
新增 `scripts/reset_data.py`：按依赖顺序显式删除 `validation_issue → review_event → export_record → claim_source → claim → content_draft → strategy_draft → prompt_run → source_document → project`（不依赖 `PRAGMA foreign_keys` 是否打开），默认连 `exports/*.md` 一起清，`--keep-exports` 可保留。保留的是表结构、`schema_version=3` 与 `examples/` 里三份演示 JSON——示例是"可载入的素材"，不是占位数据。

清理前实测：3 个项目 / 28 条内容 / 282 条主张 / 7 条导出记录 / 7 个导出文件；清理后：10 张表、0 项目、`user_version=3`、`integrity_check ok`、`exports/` 为空。

**二、三个缺失入口**

| 反馈 | 改动 |
| --- | --- |
| 缺少「新建项目」 | ① 页把「＋ 新建项目」expander 挪到**页面最上方**（原来在示例与资料之后，要滚到底才看见）；没有项目时默认展开 |
| 缺少「选择导出内容」 | `services/export_service.py` 引入部件概念：`PARTS = (strategy, video, copy, post, sources, pending, events)` + `PARTS_ZH` + `DEFAULT_PARTS`；`build_markdown(project_id, *, repo, parts=None)`、`export_markdown(..., parts=None)`；章节号仍是固定槽位（2 脚本 / 3 口播 / 4 社交 / 5 来源 / 6 待核实 / 7 审核 / 8 说明），**少勾哪类就空着**，不同项目横向比对不错位 |
| 缺少「调整导出位置」 | ④ 页新增「导出到哪个文件夹」输入框（默认 `settings.export_dir`，可填绝对路径，不存在会自动建） |
| 缺少「导出后进入文件位置」 | 导出成功后弹 `st.dialog("导出完成")`：文件名、待核实条数、勾选清单、完整路径（`st.code` 可复制）、**「📂 打开所在文件夹」**（`explorer /select,` 定位到文件）、下载、"关闭" |

另外在「历史与审核记录」里给了一条「📂 打开最近一次导出的文件夹」。

**三、证据**
- 新增 `tests/test_export_parts.py` 4 条：默认全含、只勾策略时不含来源/审核、勾脚本+待核实但不勾来源、落盘也只写勾选部分（且 `pending_claim_count` 随勾选变化）。
- 全量 `pytest -q` → **282 passed**。
- 真机截图：`build/ui-test/49-new-project-top.png`（新建项目在顶部）、`50-export-settings.png`（7 个部件已选 + 导出目录输入框）、`51-export-done-dialog.png`（导出完成弹窗，含"打开所在文件夹"）。
- 导出实测：`exports/prj_e99a6a8ec21b4fc3_20261029-192451_s1-v1-p1.md`（21471 字节）。

教训（第 13 条）：**功能"存在"和"找得到"是两件事**。新建项目一直在页面上，只是排在示例与资料之后——用户滚不到就等于没有。收尾阶段要按"用户的视线顺序"重排，而不是按代码的书写顺序。

### P5 补记二十一 · 重试与修复策略（按需求方的八条要求重写，2026-10-29 20:0x）

需求：失败率太高；要求"失败原因喂给模型让它改"，同时明确不许为了成功率放宽校验。

**失败分类（谁来修）**

| 类别 | 错误码 | 处置 | 预算 |
| --- | --- | --- | --- |
| 模型能改 | `INVALID_JSON` / `SCHEMA_MISMATCH`（含"内容不达标"） | 把可操作摘要回喂模型，重生成 | 最多 2 次 |
| 等一等就好 | `TIMEOUT` / `RATE_LIMIT` / `EMPTY_RESPONSE` | 指数退避重试 | 最多 2 次 |
| 只能人改 | `CONFIG_MISSING` / `AUTH` | **直接报配置问题，不重生成** | 0 次 |

总尝试上限 `MAX_TOTAL_ATTEMPTS = 3`（1 首轮 + 2 重试），与 `prompt_run.attempt` 的 CHECK 1..5 相容。

**回喂给模型的内容**（`_repair_messages`）：失败类型 + 该类型的修正要点 + 「必须保持业务目标/资料/事实约束不变，只改被点名的字段或句子」+ 逐条原因（截断 1200 字）。以前只喂 pydantic 英文报错，模型看不懂就不改（真实案例：它一直自造 `claim/source_ids` 字段，52 条校验错误重试两次照旧）。

**重新校验**：每次重生成后都重新走 `json.loads → model_validate → check`，不认模型"我已修正"的声明。

**可观测**：`LlmResult` 新增 `first_error_class`（首次失败类型）、`retry_count`；成功与失败都记一条 `llm outcome module=… ok=… first_error=… retries=… attempts=… elapsed_ms=…`，只记错误码与耗时，不记 prompt/响应正文/密钥。

**没有做的事（重要）**：截断只做了"放宽 max_tokens 重问"（2 次），**没有**做分段生成；`review_status` 仍然不接受模型写入；无效 `source_id` 仍然只进 `validation_issue` + `needs_review`，不会自动换成别的来源。

证据：`tests/test_retry_policy.py` 11 条覆盖首次成功/首次失败二次成功/连续失败到上限/配置错误不重试/无效来源不替换/截断放宽/超时重试/日志不含密钥；`scripts/retry_report.py` 用同一故障模型跑 300 轮，重试前 65.7% → 重试后 99.0%（**模拟故障下的实测**，真实 API 未验证）。

教训（第 13 条）：**"重试"不是把同一句话再问一遍**。要么改条件（放宽上限），要么改内容（带原因），否则只是把同样的失败重复两次。

### P5 补记二十二 · 双击 start.bat 不再落到"会翻译的浏览器"

用户反馈：`start.bat` 打开的是默认浏览器，浏览器弹出「翻译 英语 页面?」，点了之后页面坏掉、模型连接面板用不了。

根因链条：Streamlit 的页面骨架写死 `<html lang="en">` → 中文 Chrome/Edge 判定"英文页" → 自动翻译 → 浏览器替换 DOM → Streamlit 重渲染按旧节点 `removeChild` → 面板失灵。页面里那点 `lang=zh-CN` + `notranslate` 提示来得太晚，救不了已经点过翻译的场景。

改法（`scripts/open_browser.py` 重写）：
- 不再 `webbrowser.open`，改为**优先用 Chrome / Edge 起 app 窗口**：`--app=<url> --lang=zh-CN`；
- 显式关掉翻译与首启弹窗：`--disable-features=Translate,TranslateUI,msEdgeTranslate,EdgeTranslate,msEdgeSyncPromoUI,msEdgeFirstRunExperience`，加 `--disable-sync --no-first-run --no-default-browser-check`；
- 独立配置目录 `data/browser-profile`（随包搬走、不污染用户浏览器）；
- 找不到 Chromium 浏览器或启动失败时，退回 `webbrowser.open`，并由 README 告知"选『不翻译此网站』"。

实测：`python scripts/open_browser.py 8501` → 进程命令行含全部上述开关；用 `--remote-debugging-port=9223` 复核该窗口标题为「CreatorFlow · AI 传播工作台」、URL 为 `http://127.0.0.1:8501/`。

测试：`tests/test_open_browser.py` 5 条（app 窗口 + 关翻译 + 独立配置 + 配置目录在包内 + 两种回退路径）。全量 **302 passed**。

教训（第 14 条）：**"能打开"和"打开得对"是两件事**。默认浏览器不是我们能控制的执行环境——要么显式指定带参数的启动方式，要么接受它随时会改你的页面。

### P5 补记十九 · 导出按版本选（2026-10-29 20:5x）

用户（m04474）：「导出无法选择导出部分的版本 / 只是告诉你导出"传播策略"、"短视频脚本"之类的，无法选择版本」。

上一轮（P5 补记十八之前那次）只做到"选哪些部分"，版本是写死的 `latest_*`。对交付场景这是硬伤：文案改坏了要拿回上一版去发，导出必须能指定版本。

| 层 | 改动 |
| --- | --- |
| 数据层 | `export_record` 增加 `copy_version`（口播稿也有版本号），`SCHEMA_VERSION` 3 → **4**，`_migrate_v3_to_v4()` 用 `ALTER TABLE ADD COLUMN` 而不是重建表——这一列只增不改，重建要搬 10 列还要再防一次 `claim` 级联删除；迁移后 `PRAGMA foreign_key_check` 复核 |
| 服务层 | `build_markdown(..., strategy_version=None, video_version=None, copy_version=None, post_version=None)`，新增 `_pick_versioned(items, version, label)`：`None` 取最新，给了就精确匹配，**匹配不到抛中文错**（`"短视频脚本没有 v99 这一版，请刷新页面重新选择。"`）——绝不静默退回最新，否则用户以为导出了旧版、实际拿到的是刚改坏的新版 |
| 导出层 | `export_markdown()` 透传四个版本；文件名里的 `s{策略}-v{脚本}-p{文案}` 与 `export_record` 的三个（现在四个）版本号都取所选值 |
| 界面层 | ④ 页「导出设置」新增一行**「每一块用哪一版」**：策略/脚本/口播/社交四个下拉（默认「最新」，选项是库里真实存在的版本号）；该块没勾选就不显示；没生成过的显示「还没生成过」。历史表版本列改为 `s1/v2/c3/p4` |

一个我当时想省、后来否掉的方案：只在 `export_markdown` 里挑版本、`build_markdown` 不动 —— 那样"导出前预览"和"真正导出"会是两个版本，预览骗人比不预览更糟。所以预览与导出共用同一个 `build_markdown`，参数一个不少地传下去。

测试分两层，故意都写：
- `tests/test_export_versions.py` 5 条（服务层）：默认最新、能导出旧版策略+旧脚本、落盘记录与文件名一致、**选不存在的版本要报错不能静默退回**、没勾选的部件给版本号也不出错；
- `tests/test_ui_export_versions.py` 2 条（**AppTest 真点**）：在 ④ 页把「短视频脚本」从「最新」改成 v1 再点导出，断言 `export_record.video_version == 1`、文件名含 `-v1-`、文件正文是旧版且不含新版；只勾策略时不应出现脚本的版本下拉。

为什么非要 UI 层也测一遍：单测只证明"函数会挑版本"，而用户点的是下拉框——值有没有真的传到导出，只有把页面跑起来才知道。

证据：migration 实测 `before = 3 → after = 4`、`copy_version` 列已加、`foreign_key_check` 为空；全量 **309 passed**；截图 `build/ui-test/53-export-version-pickers.png`。

教训（第 13 条）：**"选项"和"选项的取值"是两件事**。给用户多了三个控件，不等于他能选到想要的那一版——版本号必须出现在三个地方（正文、记录、文件名），否则事后无法自证导出的到底是哪一版。
