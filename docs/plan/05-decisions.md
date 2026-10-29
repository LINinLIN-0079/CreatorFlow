# CreatorFlow 决策记录与口径裁决（05）

> 编制日期：2026-10-29　｜　状态：规划稿，**无任何代码产出**
> 本文职责：① 声明六份文档的权威边界；② 裁决 `01`（技术设计）与 `02`（测试计划）并行编写时产生的冲突；③ 把散落在各文档的待决事项收敛成一张决策表，供项目负责人一次拍板。
> 读法：只想决策 → 直接看 §4 与 §6；要开工 → 看 §2（冻结口径）+ §3（落地动作）。

---

## 1. 文档权威边界

| 文档 | 唯一权威内容 | 冲突时的地位 |
|---|---|---|
| `00-master-plan.md` | 产品范围、闭环定义、里程碑日历、角色与人力、风险登记册、决策点清单 | 范围与日历的最高口径 |
| `01-technical-design.md` | 目录结构、分层禁令、DDL、Pydantic 契约、环境变量、错误码、提示词版本、导出格式 | **字段/表/配置/错误码的最终口径**；与其它文档冲突时以 01 为准 |
| `02-test-acceptance-plan.md` | 用例 ID 与清单、异常矩阵、指标测量公式、可用性脚本、发布门禁 | 测试口径；用例 ID 一经分配不再改号 |
| `03-wbs.md` | 32 个任务、依赖、人天、逐日排期、DoD 命令 | 排期与任务归属的最高口径 |
| `04-competition-alignment.md` | 评分映射、留痕机制、材料清单、一致性检查 | 赛制与材料的最高口径（评分口径须复核官方原文） |
| `05-decisions.md`（本文） | 冲突裁决与待拍板事项 | 裁决结论高于单份文档的原文表述 |

---

## 2. 已冻结的口径（后续实现不得擅改）

| 编号 | 口径 | 值 | 出处 |
|---|---|---|---|
| F1 | 阶段与日历 | P0 10-29~10-30｜P1 10-31~11-02｜P2 11-03~11-08｜P3 11-09~11-13｜P4 11-14~11-20｜P5 11-21~11-27；功能冻结 11-27 | `00 §4`、`03 §1` |
| F2 | 枚举 | `project_type`=intangible_heritage/local_tourism/cultural_product/other；`content_type`=short_video_script/social_post；`review_status`=needs_review/human_confirmed/rejected | 需求 §9、`01 §5` |
| F3 | 数据表（10 张） | project、source_document、prompt_run、strategy_draft、content_draft、claim、claim_source、validation_issue、review_event、export_record | `01 §5.2` |
| F4 | 主键格式 | `{prefix}_{uuid4().hex[:16]}`，前缀 `prj_ src_ stg_ cnt_ clm_ rev_ prm_ exp_`；`source_id` 为项目内业务编号（如 `S1`，`^[A-Za-z0-9_-]{1,32}$`） | `01 §5` |
| F5 | 环境变量 | 统一前缀 `CREATORFLOW_`；关键默认值：`LLM_MODE=mock`、`LLM_BASE_URL=https://api.deepseek.com/v1`、`LLM_MODEL=deepseek-chat`、`LLM_TIMEOUT_S=30`、`LLM_MAX_ATTEMPTS=3` | `01 §8` |
| F6 | LLM 三模式 | `mock`（默认，零网络）/`replay`（按 request_hash 命中夹具）/`live`；无 key 一律降级为 mock 并显示中文横幅 | `01 §8`、需求 §11 阶段0 |
| F7 | 错误分类 | `CONFIG_MISSING AUTH RATE_LIMIT TIMEOUT NETWORK SERVER_ERROR INVALID_REQUEST CONTENT_FILTER EMPTY_RESPONSE INVALID_JSON SCHEMA_MISMATCH CASSETTE_MISS DB_ERROR UNKNOWN` | `01 §8` |
| F8 | 提示词模块 | `strategy_v1` / `video_script_v1` / `social_post_v1` / `claim_repair_v1`；模块名+版本+`prompt_sha256` 写入 `prompt_run` | `01 §9` |
| F9 | 导出 | Markdown（必出）+ DOCX（`python-docx`）；PDF 只走 `scripts/docx_to_pdf.ps1`（Word COM），不进依赖与测试 | `01 §11`、`00 §8 D2` |
| F10 | 审核状态机 | 三值白名单；`human_confirmed` 唯一入口 `review_service.mark_claim(claim_id, status, *, actor, note)`，`actor != human` 即抛 `HumanConfirmationRequired`；「来源已关联」与「人已确认」是两个字段，不互推 | `01 §7`、需求 §7 |
| F11 | 版本语义 | 历史不可变；编辑＝生成新版本；回滚＝以旧版正文新建版本并写 `review_event(action='edited', note='rollback to vN')` | `01 §10`、`02 §4` |
| F12 | 测试规模 | 98 条单元用例（SCH 22 / STOR 16 / SVC 19 / REV 14 / EXP 11 / WF 10 / UI 6）+ 5 类端到端 + 14 类异常 | `02 §4–§6` |
| F13 | 质量门槛 | 行覆盖整体 ≥80%，`core/ + services/ + storage/` ≥90%；发布前 L1–L5 全绿 + 三示例 eval + 一次可用性复核 | `02 §9` |
| F14 | 文档归档 | 计划期文档留在 `docs/plan/`；P4 定稿时把 `01` → `creatorflow/docs/technical_design.md`、`02` → `creatorflow/docs/test_report.md` 的骨架 | `01 §14`、需求 §8 |
| F15 | 数据层实现 | Pydantic v2 + **裸 `sqlite3`** + 手写 `Repository`，`storage/schema.sql` 是唯一 schema 源；**不引入 ORM**（否决 SQLAlchemy Core/ORM 的理由见 `01 §2`） | `01 §2` |
| F16 | 依赖管理 | `pyproject.toml` 是唯一版本源 → `uv lock`（提交 `uv.lock`）→ `uv export` 产出 `requirements.txt`（他人复现）与 `requirements-dev.txt`（测试依赖） | `01 §2–§3`、`05 C9` |

---

## 3. 01 与 02 的十处冲突及裁决

两份文档由不同作者并行撰写，下列冲突**已裁决**，实现时按「裁决」列执行，被推翻的一侧在 P0 首日改文档（不许只改代码不改文档）。

| # | 冲突点 | 01 的写法 | 02 的写法 | 裁决 | 落地动作 |
|---|---|---|---|---|---|
| C1 | 包布局与覆盖率命令 | 模块直接在仓库根（`app.py`、`core/`…），`streamlit run app.py` | `--cov=creatorflow`，暗示存在 `creatorflow` 包 | **保持 01 的布局**（根目录即模块根，import 路径最短、Streamlit 启动命令最简） | `pyproject.toml` 加 `[tool.pytest.ini_options] pythonpath = ["."]`；覆盖率改 `--cov=. --cov-config=.coveragerc`，`.coveragerc` 限定 source 为 `core,services,storage,config,ui,app`，omit `tests,scripts` |
| C2 | 测试文件清单 | 9 个文件（`test_schemas/test_storage/test_examples/test_workflow/test_review/test_llm_client/test_export/test_layering/test_no_key_startup`） | 5 个（`test_schemas/test_storage/test_services/test_workflow/test_ui_smoke`） | **合并为 10 个测试文件（+ 根 `conftest.py` 与 `tests/conftest.py`）**：取 01 的 9 个 + 02 的 `test_ui_smoke.py`，并把 02 的 `test_services.py` 按 01 拆成 `test_llm_client.py`（模型异常部分）+ `test_review.py`（REV 全部） | 02 §4 的 SVC/REV 用例**只改归属文件、不改用例 ID**；`test_ui_smoke.py` 归 L5，发布前必跑但不计入 80% 行覆盖率分母 |
| C3 | 环境变量名 | `CREATORFLOW_LLM_MODE` | `CF_LLM_MOCK=0` | **以 01 为准**，前缀不得混用 | 02 §2 命令 6 改为 `$env:CREATORFLOW_LLM_MODE = "live"` |
| C4 | 主键样例 | `prj_` + 16 hex | `p_01JABCDEF`（ULID 风） | **以 01 为准** | 02 §7 的 eval JSON 示例 `project_id` 改为 `prj_1f4c9a7b2e6d8053` 格式 |
| C5 | Revision / ReviewEvent 表 | 合并为单一 `review_event` 事件流（含 before/after 文本与状态） | 按需求 §9 分 `Revision` 与 `ReviewEvent` 两表 | **以 01 为准**（两表字段重叠 >60%，单事件流查询更简单，且导出只需一张表） | 02 中所有 `Revision` 表述改为 `review_event`；T-STOR 相关用例断言表名同步改；需求 §9 的两表在实现说明里注记为「已归一化」 |
| C6 | `Claim.project_id` 归属 | 无该列，经 `claim.content_id → content_draft.project_id` 归属 | 认为缺字段，T-REV-011 需要项目归属 | **不改表**：归属用 join 派生；`validation_issue` 表已有 `project_id` 承载项目级问题 | `repository` 提供 `claim_project(claim_id)` / `list_claims(project_id, ...)` 两个派生查询；T-REV-011 断言改为「跨项目 source_id 不可关联」 |
| C7 | Project 字段类型与长度 | `goals/audiences/platforms/tone` 为 `str`；`name` 1..120 | `goals=[]`/`audiences=[]` 为 `list` 且要求非空；`name` 上限 200 | **以 01 为准**（保持可 SQL 查询的标量列，避免为 7 个字段再开 JSON 列） | 02 改 3 条：T-SCH-005 → 120/121；T-SCH-007 → `goals=""`、`audiences="   "` 拒绝；T-SCH-006 保留 8000 上限但注明「Pydantic 层限制，DDL 不设长度」 |
| C8 | 夹具目录与命名 | `tests/fixtures/llm/{prompt_module}__{project_type}__{content_type}.json`，replay 按 `request_hash` | 分目录 `strategy/` `content/` `faults/` + `__v{n}` 后缀 + `MANIFEST.json` + `_meta` | **合并采纳**：目录分级与 `__v{n}` 命名取 02（防原地覆盖），文件内 `_meta.request_hash` 作为 replay 命中键取 01；`MANIFEST.json` 与 `scripts/check_fixtures.py` 采纳 | 01 §8 的 `CASSETTE_DIR` 说明补一行「文件内含 `_meta{request_hash, prompt_version, model, sha256}`」；02 §3 的路径补 `_meta` 字段 |
| C9 | 开发依赖 | 未单列 | `requirements-dev.txt`（pytest-cov、freezegun 等） | **采纳 02**，但运行时与开发依赖必须物理分开 | 01 §3 目录树补 `requirements-dev.txt`；`pyproject.toml` 用 `[project.optional-dependencies] dev`，由 `uv export --extra dev` 产出 |
| C10 | 页面数量 | 6 个 `ui/*` 文件（导出独立成页） | 按「5 页」描述流程（T1–T9 覆盖创建→导出） | **功能口径 5 页**（需求 §6），实现为 6 个文件：`history_page.py` 与 `export_page.py` 同属「导出与历史」页的两个 tab | 文案统一写「导出与历史（同页双 tab）」；不改需求 §6 的 5 页表述 |

> 另有 3 处属于「01 增补、无冲突」，在此登记以免被认为遗漏：① 无效来源落 `validation_issue` 而不写 `claim_source`（避免 FK 与「记录无效」矛盾）；② `constraints` 撞 SQL 关键字 → 列名 `content_constraints`；③ 需求 §8 未列的 `services/export_service.py`、`ui/export_page.py` 为满足 §4「导出」而增补。

---

## 4. 决策点与结果（**2026-10-29 已全部拍板**）

### 4.1 拍板结论（生效，优先于下文原始清单）

| 编号 | 结论 | 落地位置 |
|---|---|---|
| **D0** | **已定 A（2026-10-29）**：本人**只在 CreatorFlow 一队署名**；「鲁策·合规校验台」由原队友报名，本人不署名 | `06-solo-scope.md` §1 / §8 已按 A 改写；官方「一人只能报一队」的冲突随之消解（`08 §2.1`） |
| **D1** | **DeepSeek**：`deepseek-chat`、`https://api.deepseek.com/v1`、预算上限 300 元 | 即 `01 §8` 的默认值，无需修改；`.env.example` 直接固化 |
| **D6** | **1 人开发**（R1–R4 合并为本人） | `06-solo-scope.md` 全文：14.25 人天、45 条用例、8 类错误、4 页 |
| **D2** | **改判为「只做 Markdown」**（DOCX 不写代码） | 若赛制强制 DOCX/PDF，把导出件人工粘进模板，约 30 分钟/份（见 06 §4.1） |
| **D3** | 保持「是」：默认 mock，离线可演示 | `01 §8` 三模式保留 mock + live，**record-replay 不做**（06 §4.1） |
| **D4** | 保持「先虚构并显式标注」 | `source_document.is_demo_data=1`，导出件显式标注 |
| **D5** | 保持「11-27 冻结，11-30 官方截止」 | 06 §5 日历不变 |
| **D7** | **交付形态（2026-10-29 新增）**：Windows 免安装目录包（内嵌 Python 3.12）+ 源码 zip 同时交付；**微信小程序与 .apk 否决** | 全文 [`07-delivery.md`](07-delivery.md)；排期增项见其 §6 |
| **D8** | **提交物以官方附件为准（2026-10-29 新增）**：合规底线 = 附件 1 回执（学校，11-10）+ 附件 2/3/4（Word + 盖章 PDF）+ **AI 大模型应用说明文档（必交）** + 作品本体；命名「学校+赛道三+CreatorFlow」 | 全文 [`08-official-notice.md`](08-official-notice.md) §4 |

> **一句话**：技术口径（字段、表、环境变量、提示词版本、错误码映射）全部按 `01` 执行；**交付范围与日程全部按 `06` 执行**。凡 `00 §5`、`03` 的三人员假设与本文 §4.2 的「推荐列」一律作废。

### 4.2 原始决策清单（保留备查，推荐列已非当前结论）

| 编号 | 决策 | 选项 | 原推荐 | 若不定则按此执行 | 不拍板的后果 |
|---|---|---|---|---|---|
| **D0** | CreatorFlow 与既有「鲁策·合规校验台」的关系 | A 替换（只做 CreatorFlow）｜B 并列（两项目同提交，团队分工）｜C 换赛道/不参赛 | ~~A 替换~~ → **已拍板：B 并列** | 按 B 执行：两项目共用模板，CreatorFlow 压到 14.25 人天 | **最高风险**：若实际是 B，30 天日历与 30.25 人天全部作废（两项目合计需 ≥55 人天） |
| **D1** | 模型供应商、模型名、预算与限速 | DeepSeek / 通义千问 / 其他 OpenAI 兼容端点；预算上限 | **DeepSeek `deepseek-chat`，预算 ≤300 元** | 按此默认值写入 `.env.example`，代码不依赖具体厂商 | 无法测 live 模式与重试；mock 演示仍可做，但「真实模型效果」材料缺失 |
| **D2** | 导出格式优先级 | 仅 MD｜MD+DOCX｜再加 PDF | ~~MD + DOCX，PDF 走脚本~~ → **已改判：仅 MD** | MD 由应用产出；DOCX/PDF 人工转 | 若赛制强制 PDF 而只做 MD，P5 需临时补，成本约 1 人日 |
| **D3** | 是否必须完全离线演示 | 是 / 否 | **是** | 按「是」执行：默认 mock、三个示例夹具随仓库提交 | 若实际要求联网 live 演示，需额外准备网络与额度，且失败率上升 |
| **D4** | 三示例用真实资料还是标注虚构的演示资料 | 真实（需负责人提供）｜虚构（标注） | **先虚构并显式标注**，P3 后若拿到真实资料再替换 | 按虚构执行，`source_document.is_demo_data=1`，导出件显式标注 | 不阻塞开工；但材料中不能宣称「真实调研」 |
| **D5** | 功能冻结与交付日 | 11-27 冻结 / 其他 | **11-27 冻结，11-30 官方截止** | 按此排期 | 若官方截止不是 11-30，整个日历需重排（影响 §3 全部 DoD 日期） |
| **D6** | 团队人数与角色归属 | 3 人（推荐）/ 2 人 / 1 人 | **3 人**：R1 产品与内容、R2 后端与算法、R3 前端与交互，R4 测试与留痕由 3 人分摊 | 按 3 人；若 2 人则按 `00 §5` 删除 DOCX、eval 脚本、diff 视图 | 2 人须砍到 ≤22 人天；1 人须砍到 ≈12 人天并顺延短视频脚本 |

---

## 5. 技术待确认项（01 §14）与决策的映射

| 技术问题 | 归属决策 | 未确认时的默认执行 |
|---|---|---|
| Q1 模型提供方/模型名/预算 | **D1** | `deepseek-chat`，30s 超时，3 次尝试 |
| Q2 是否必须 DOCX/PDF | **D2** | 已改判：应用只产出 MD；DOCX/PDF 人工转 |
| Q3 决赛是否完全离线 | **D3** | 是：默认 mock + 三示例夹具 |
| Q4 示例资料真实性 | **D4** | 虚构并标注 `is_demo_data=1` |
| Q5 数据与产物是否入库 | 无需拍板 | `data/`、`exports/`、`logs/` 全部 gitignore |
| Q6 是否需要多用户/权限 | 无需拍板 | 不需要；`actor_label` 固定 `local_user` |

---

## 6. 最小决策集（三问已于 2026-10-29 答完，保留备查）

> **答复（m00195，2026-10-29）**：1 → **并列**；2 → **DeepSeek**；3 → **一人开发**。三问已闭环，结论见 §4.1 与 `06-solo-scope.md`。

| # | 问题 | 为什么必须现在答 |
|---|---|---|
| 1 | **CreatorFlow 是替换「鲁策」还是与之并列参赛？**（D0） | 决定 30 天日历、30.25 人天与材料清单是否成立；答错则全部规划作废 |
| 2 | **用哪家模型、给多少预算？**（D1） | 决定 live 模式能否验证、`docs/ai_usage.md` 的「工具清单」怎么写 |
| 3 | **有几个人、能不能凑 3 人？**（D6） | 决定砍哪些功能；2 人与 3 人的交付物不同 |

其余 D2–D5 可先按推荐值执行，不必等。

---

## 7. 本轮未做的事（明确边界）

- 未创建 `creatorflow/` 仓库目录、未 `git init`、未写任何 `.py`、未安装任何依赖、未运行与项目相关的 `pytest`。
- 未调用任何模型 API；未生成示例业务内容（三示例的具体文案留到 P1 由 R1 撰写）。
- 未下载或引用任何外部素材、未使用第三方图片。
- 未改动既有「鲁策」相关资产（台账 xlsx、计划书 docx、`build/` 脚本），仅读取与复用其模板/情报范式。

---

## 8. 若批准，P0 首日（10-29）动作清单

1. 负责人回答 §6 的三个问题（D0/D1/D6）。
2. 建目录与 `git init`，`.gitignore` 先落 `.env`、`data/`、`exports/`、`logs/`、`.venv/`。
3. 按 `01 §3` 写 `pyproject.toml`（唯一版本源）+ `[tool.pytest.ini_options] pythonpath=["."]` + `.coveragerc`，再 `uv venv --python 3.12`、`uv lock`、`uv export -o requirements.txt`（含 dev extra）。
4. 落实 §3 的 C1/C2/C3/C4/C7/C9 六条文档修订（改 `02` 与 `01 §3`），保证文档与代码同一天对齐。
5. 跑 `scripts/phase_check.ps1` 的雏形（venv + `pytest -q`（空集）+ `streamlit run app.py` 冒烟），把输出原样记入 `docs/plan/day-1-check.md`。
