# CreatorFlow 测试与验收计划（02）

> 文档性质：**测试与验收规划**。本轮只做规划：不建测试文件、不装依赖、不运行 pytest。
> 权威需求来源：`D:\QQDownload\CreatorFlow_%E9%A1%B9%E7%9B%AE%E5%8D%8F%E4%BD%9C%.md`（v1.0，2026-10-28，共 259 行）。
> **字段口径：本文件字段名按需求 §9 书写（Project / SourceDocument / StrategyDraft / Claim / ContentDraft / Revision / ReviewEvent）；字段口径以 01-technical-design.md 最终版为准**，冲突时以 §9 为基准并同步修订本文件，用例 ID 不变。
> **已裁决的冲突见 `05-decisions.md §3`（C1–C10）**：C1（覆盖率命令）、C3（环境变量）、C4（主键样例）已在本文修正；C2（测试文件归属）、C5（Revision/ReviewEvent 归一化为 `review_event`）、C6（Claim 项目归属）、C7（Project 字段类型与长度）按裁决于 P0 首日修订，**用例 ID 一律不改**。
> 阶段口径：P0 10-29~10-30 环境｜P1 10-31~11-02 数据模型与示例｜P2 11-03~11-08 生成｜P3 11-09~11-13 审核与编辑｜P4 11-14~11-20 导出/测试/演示｜P5 11-21~11-27 材料与彩排；功能冻结 11-27。
> 枚举：project_type = `intangible_heritage | local_tourism | cultural_product | other`；content_type = `short_video_script | social_post`；review_status = `needs_review | human_confirmed | rejected`。
> 环境前提：Windows 11 + PowerShell 7；CPython 3.12.13（uv 提供）；**无任何 LLM API key、无 Ollama ⇒ 全部测试必须 100% 离线可跑**。
> **⚠️ 执行期降级（2026-10-29，D6 = 1 人，见 `06-solo-scope.md` §4.2）**：本文 98 条用例保留为**设计全集**，本期**执行子集 45 条**——SCH 12 / STOR 8 / SVC 8 / REV 8 / EXP 5 / WF 4（P0 全量 + P1 精选，P2 不执行）；用例 ID 与断言不改，只按此子集打勾。覆盖率门槛降为**整体 ≥70% / `core+storage+services` ≥85%**（只统计这三目录）。`record-replay` 相关用例（SVC 中的 cassette 组）**本期不执行**，夹具规范按 `05 C8` 保留。`UI` 6 条只执行 1 条冒烟（进首页无异常）。§7 指标只产出 3 组：**完成率、总耗时、待核实数与来源支持率**，其余指标不采。

## 1. 测试策略与分层

分层原则：每层只证明自己该证明的，越界断言一律视为设计缺陷；默认零网络；测试数据只写 `tmp_path`，不碰仓库内 `data/`。

| 层级 | 目录 | 证明什么 | **不**证明什么 | 触发时机 |
|---|---|---|---|---|
| L1 Schema | `tests/test_schemas.py` | Pydantic v2 字段、枚举、长度/非空边界、`validated ⊆ candidate` 不变式、中文与 emoji 的 JSON 往返 | 任何业务规则、UI、模型行为 | 每次提交 |
| L2 仓储 | `tests/test_storage.py` | SQLite 建表幂等、项目内 source_id 唯一、版本递增与回滚语义、事务回滚、只读/锁失败、ReviewEvent 只追加 | 提示文案是否友好 | 每次提交 |
| L3 服务 | `tests/test_services.py` | LLM 错误分类（超时/限流/非 JSON/空/拒绝）、prompt 组装、source_id 校验、审核状态机、主张去重、密钥不入日志 | 真实模型输出质量 | 每次提交 |
| L4 流水线集成 | `tests/test_workflow.py` | 七步闭环顺序与状态机、三示例共用同一流程、离线可跑、重复点击只生成一次 | 页面布局与文案 | 每次提交（快集）/ 合并前（全集） |
| L5 Streamlit 冒烟 | `tests/test_ui_smoke.py` | 页面可渲染无 exception、关键控件存在、无 key 时降级提示、生成中按钮 disabled | 视觉美观、真实用户理解 | 合并前 + 发布前 |
| L6 人工可用性 | `docs/plan/usability/` 记录表 | 非开发者能否独立完成创建→导出、卡点分类、真实耗时 | 可自动化回归性 | P4 至少 1 次，P5 复核 |

- 断言必须有需求锚点：每个测试文件顶部写 `# ref: §7 / §9 / §11 / §12`，用例 docstring 写对应条款号。
- 默认零网络：`tests/conftest.py` 提供 autouse fixture `no_network`，对 `socket.socket.connect` 打补丁抛 `OSError("network disabled by test policy")`；所有 LLM 调用走 FakeLLM。
- 唯一例外：`-m live` 标记的用例默认 skip，只有本机显式配置真实 key 且手动执行时才跑，**不计入验收门槛**。
- 不允许为“变绿”放宽断言或删用例（见 §10）；覆盖率门槛：`creatorflow/` 行覆盖 ≥ 80%，`core/ + services/ + storage/` ≥ 90%。
- 干净环境可复现：L1–L5 在全新 `uv venv` + 无网卡环境必须全绿，否则视为 P1 缺陷。

## 2. 测试环境与运行命令

```powershell
# 1) 建环境（首次 / 干净复现）
uv venv --python 3.12
.\.venv\Scripts\Activate.ps1
uv pip install -r requirements.txt -r requirements-dev.txt

# 2) 全量单测 + 集成（默认离线，验收主命令）
$env:PYTHONUTF8 = "1"; $env:PYTHONIOENCODING = "utf-8"
python -m pytest -q

# 3) 覆盖率
python -m pytest --cov=. --cov-report=term-missing --cov-report=html:build/coverage   # source 由 .coveragerc 限定（见 05 §3 C1）

# 4) 按层跑
python -m pytest tests/test_schemas.py tests/test_storage.py -q
python -m pytest -m "integration" -q
python -m pytest -m "ui" -q

# 5) 离线守门（断网仍须全绿）
python -m pytest -m "offline_guard" -q

# 6) 真机联调（人工、本机有 key 时；不进门禁）
$env:CREATORFLOW_LLM_MODE = "live"; python -m pytest -m "live" -q
```

- 无网络运行方式：L1–L5 全部依赖 `tests/fixtures/llm/` 录制文件；验收时拔网线/开飞行模式后连续跑两次 `python -m pytest -q`，结果必须与联网时完全一致（用例数、通过数相同）。
- 时间与随机：注入 clock（`freezegun` 或自建 `clock` fixture）+ 固定 seed，禁止断言真实系统时间；文件名时间戳通过依赖注入覆盖。
- Windows 编码：所有 `open()` 显式 `encoding="utf-8"`；`PYTHONUTF8=1` + `PYTHONIOENCODING=utf-8`；控制台 `chcp 65001`；`.gitattributes` 锁定 `*.md *.json *.py text eol=lf`，防止 CRLF 让 diff 断言失真；日志里不打印含 emoji 的断言失败原文时改用 `repr()`。
- 路径与权限：SQLite 与导出目录统一 `pathlib.Path`，在 `tmp_path` 下建库；只读/磁盘满用例用 `icacls` 或 monkeypatch，不改真实系统盘。
- 时长目标：L1–L3 < 20s，L1–L5 < 90s；超时即说明引入了真实 sleep 或网络调用。

## 3. 假 LLM 与录制回放设计

```text
tests/fixtures/
├── MANIFEST.json                      # 每个 fixture 的用途/模型/prompt_version/生成时间/sha256
├── llm/
│   ├── strategy/intangible_heritage__v1.json
│   ├── strategy/local_tourism__v1.json
│   ├── strategy/cultural_product__v1.json
│   ├── content/short_video_script__intangible_heritage__v1.json
│   ├── content/social_post__local_tourism__v1.json
│   └── faults/
│       ├── timeout__sleep2s.py        # FakeLLM 内 sleep(2) 的响应函数
│       ├── rate_limit__429_retry_after3.json
│       ├── non_json__prose.txt        # "好的，以下是传播策略：……"
│       ├── empty__blank.txt           # "" 与 "  \n"
│       └── refusal__zh.txt            # "抱歉，我无法协助该请求。"
└── snapshots/
    ├── export__typical__v1.md         # 导出快照（规范化后比对）
    └── strategy__intangible_heritage__v1.md
examples/*.json                        # 直接引用仓库示例，不复制，避免三处漂移
```

- 命名规则：`<用途>__<场景或内容类型>__<prompt版本>.json`；版本号与 `core/prompts.py` 的 `PROMPT_VERSION` 同步；**prompt 一改就升版本、新增文件，绝不原地覆盖**。
- 生成与刷新：`python scripts/make_llm_fixtures.py --mode live --scenario intangible_heritage`（需 key，人工执行一次）；产物是新 `__v2.json` 并更新 MANIFEST。刷新必须是独立 commit，message 形如 `fixtures: refresh short_video_script v1→v2`，PR 描述附 diff 摘要与变更理由。
- 快照腐化防范：① 每个 fixture 带 `_meta`（prompt_version / model / created_at / prompt_sha256）；② 测试先断言 `_meta.prompt_version == PROMPT_VERSION`，不等则 fail 并提示“prompt 已变更，请重新录制或显式升版”；③ 比对前规范化（键排序、去首尾空白、剔除时间戳与 run_id）；④ `python scripts/check_fixtures.py` 校验 MANIFEST 与磁盘一一对应、无孤儿文件、无 `sk-` 明文；⑤ 快照只存结构与关键片段，不存 8000 字全文，防仓库膨胀。
- 替身唯一入口：`FakeLLM.complete(messages, **kw) -> str`，按 `responses` 列表顺序回放；故障用例直接把某一项换成 `faults/` 内容，不 mock 私有方法。
- 故障注入对照：超时 = `timeout__sleep2s.py` + client `timeout=0.1`；限流 = 抛 `HTTPError(429, headers={"Retry-After": "3"})`；非 JSON = 散文文本；空响应 = `""` 与 `"   \n"`；拒绝 = 中文拒绝话术（client 以固定前缀表识别）；畸形结构 = 合法 JSON 但字段缺失/类型错（`{"key_messages": "字符串"}`）。
- 硬约束：每个故障用例除断言异常类型外，**必须**断言“未落库、无半成品 draft、用户可见中文提示、可恢复路径存在”。

## 4. 单元测试清单（98 条：SCH 22 / STOR 16 / SVC 19 / REV 14 / EXP 11 / WF 10 / UI 6）

模块前缀：SCH / STOR / SVC / REV / EXP / WF / UI（UI 为 Streamlit 冒烟层）。优先级：**P0** = 阻断闭环或涉事实/密钥，必须全绿；**P1** = 影响质量与可恢复性；**P2** = 稳健性与体验。输入列给的是可直接照写的具体值。

| 用例ID | 被测模块 | 输入 | 期望结果 | 优先级 |
|---|---|---|---|---|
| T-SCH-001 | Project | `project_type="intangible_heritage"`、`name="淄博琉璃非遗体验"`，其余必填齐全 | 校验通过；`created_at` 为带时区 UTC；可 JSON 往返 | P0 |
| T-SCH-002 | Project | `project_type="folk_custom"` | ValidationError，错误定位到 `project_type` 并列出三个合法枚举 | P0 |
| T-SCH-003 | Project | 不传 `project_type` | ValidationError（必填） | P0 |
| T-SCH-004 | Project | `name=""` 与 `name="   "` 两例 | 均 ValidationError；strip 后长度须 ≥ 1 | P0 |
| T-SCH-005 | Project | `name` 长度 200 / 201 | 200 通过；201 拒绝（max_length=200） | P1 |
| T-SCH-006 | Project | `background` 长度 8000 / 8001 | 8000 通过；8001 拒绝并提示“资料过长，请拆分” | P1 |
| T-SCH-007 | Project | `goals=[]`、`audiences=[]` | 均拒绝：至少 1 个传播目标、1 个受众 | P0 |
| T-SCH-008 | Project | 额外传 `owner="张三"` | 拒绝（`model_config extra="forbid"`），错误含未知字段名 | P1 |
| T-SCH-009 | Project | `name="曹县汉服·非遗工坊 🧵👘"`，`model_dump_json` 后回读 | 中文与 emoji 逐字一致（`ensure_ascii=False`） | P1 |
| T-SCH-010 | SourceDocument | `source_id="src-001"`、`title="淄博琉璃工艺简介"`、`content="琉璃烧制需 1400℃…"` | 通过；`source_type` 缺省 `user_provided` | P0 |
| T-SCH-011 | SourceDocument | `content=""` 与 `content="\n\t "` | 均拒绝，提示“资料正文不能为空” | P0 |
| T-SCH-012 | SourceDocument | `source_id="src 001/号"` | 拒绝：须匹配 `^[A-Za-z0-9_-]{1,32}$` | P1 |
| T-SCH-013 | SourceDocument | `source_type="web_scraped"` | 拒绝；仅 `user_provided` / `other` | P1 |
| T-SCH-014 | Claim | 不传 `review_status` | 默认 `needs_review` | P0 |
| T-SCH-015 | Claim | `review_status="verified"` | 拒绝并列出三枚举 | P0 |
| T-SCH-016 | Claim | `text="   "` / `text=""` | 均拒绝；strip 后 ≥ 1 字 | P0 |
| T-SCH-017 | Claim | `candidate_source_ids=["src-001"]`，`validated_source_ids=["src-999"]` | 拒绝（`validated ⊆ candidate` 不成立） | P0 |
| T-SCH-018 | ContentDraft | `content_type="long_video"` | 拒绝；仅 `short_video_script` / `social_post` | P0 |
| T-SCH-019 | ContentDraft | `structured_sections={"scenes":[{"no":1,"shot":"特写","line":"老匠人拉丝"}],"cta":"到店体验"}` | 通过并可原样 JSON 往返（嵌套不丢键） | P1 |
| T-SCH-020 | Revision | `action="deleted"`；`actor_type="model"` 两例 | 均拒绝；action ∈ generated/edited/marked_reviewed/exported，actor_type ∈ ai/human/system | P1 |
| T-SCH-021 | StrategyDraft | `audience_insights=[{"text":"18-30 岁女性偏好国潮"}]`（缺假设标记） | 拒绝：每条洞察须带 `basis="hypothesis"｜"to_verify"｜"verified"` | P0 |
| T-SCH-022 | StrategyDraft | 显式 `missing_information=[]`；以及完全不传该字段 | 前者通过；后者按默认 `[]`，但序列化结果必须出现 `missing_information` 键 | P2 |
| T-STOR-001 | 仓储 | 建 Project 后 `get_project(id)` | id 非空；读回 `name`、`project_type` 与写入一致 | P0 |
| T-STOR-002 | 仓储 | `get_project("p_not_exist")` | 返回 None，不抛异常 | P1 |
| T-STOR-003 | 仓储 | 同一项目连续插入两次 `source_id="src-001"` | 第二次抛 `DuplicateSourceIdError`，表中仅 1 行 | P0 |
| T-STOR-004 | 仓储 | 项目 A、B 各插 `source_id="src-001"` | 都成功（唯一性限定在项目内） | P0 |
| T-STOR-005 | 仓储 | 删除项目后查询其 sources/drafts/claims/revisions | 计数均为 0（ON DELETE CASCADE 生效） | P1 |
| T-STOR-006 | 仓储 | 同一项目保存 2 份 StrategyDraft | version 依次为 1、2；`latest` 取 2 | P0 |
| T-STOR-007 | 仓储 | 显式插入重复 `(project_id, version)` | `IntegrityError` 被包装成 `VersionConflictError`（中文消息含“版本号已存在”） | P1 |
| T-STOR-008 | 仓储 | v1 正文 “A”，v2 正文 “B”，调 `restore(project, target_version=1)` | **新建 v3**，正文 = “A”，Revision.note 含“回滚至 v1”；v1、v2 原文均未被改写 | P0 |
| T-STOR-009 | 仓储 | 对 claim 连续 mark 2 次 | ReviewEvent 只增不改：旧事件 action/timestamp 不变，总数 +2 | P0 |
| T-STOR-010 | 仓储 | 将 db 文件设为只读（或 `uri=true&mode=ro`）后写入 | `StorageWriteError`，中文含“数据库只读/不可写” | P0 |
| T-STOR-011 | 仓储 | 在“插 claim → 抛异常 → 插 revision”的事务中注入异常 | claims 与 revisions 均无新增行（原子性） | P0 |
| T-STOR-012 | 仓储 | 两连接并发写（WAL + `busy_timeout=5000`） | 两次写均成功或第二次重试后成功；`database is locked` 不外泄到上层 | P2 |
| T-STOR-013 | 仓储 | 3 条 claim 分别为三种状态，`list_claims(review_status="human_confirmed")` | 只返回 1 条且状态正确 | P0 |
| T-STOR-014 | 仓储 | body 为 100000 个 “琉” 字符 | 读回 `len` 与 `sha256` 完全一致 | P2 |
| T-STOR-015 | 仓储 | 连续调用 `init_db()` 两次 | 不报错；`schema_version=1`；表数量不变 | P1 |
| T-STOR-016 | 仓储 | 全部仓储用例跑完后检查 `data/creatorflow.db` 的 mtime | 未变化（测试只写 tmp_path） | P1 |
| T-SVC-001 | LLM client | `mock=False`、`api_key=""` | `LLMConfigError`，消息含“未配置模型 API Key”，且不发起请求 | P0 |
| T-SVC-002 | LLM client | `mock=True`、无 key | 返回 `fixtures/llm/strategy/intangible_heritage__v1.json`，零网络调用 | P0 |
| T-SVC-003 | LLM client | FakeLLM sleep 2s，`timeout=0.1` | `LLMTimeoutError`，提示含“超时”与“重试” | P0 |
| T-SVC-004 | LLM client | 抛 `HTTPError(429, Retry-After: 3)` | `LLMRateLimitError`，`retry_after==3`，提示含“请求过于频繁” | P0 |
| T-SVC-005 | LLM client | 抛 `HTTPError(500)` | `LLMUpstreamError`，提示含“服务暂时不可用” | P1 |
| T-SVC-006 | LLM client | 返回 `"好的，以下是传播策略：核心信息是……"` | `LLMParseError`；`raw_snippet` 为前 200 字且已脱敏 | P0 |
| T-SVC-007 | LLM client | 返回 `""` 与 `"   \n"` | 均 `LLMEmptyResponseError` | P0 |
| T-SVC-008 | LLM client | 返回 `"抱歉，我无法协助该请求。"` | `LLMRefusalError`；`strategy_drafts` 无新增行 | P1 |
| T-SVC-009 | LLM client | 返回合法 JSON `[]` | `LLMShapeError`（空数组不是对象），不落库 | P1 |
| T-SVC-010 | 服务 | 模型 JSON 中 `review_status="human_confirmed"` | 落库后强制为 `needs_review`；Revision.note 记“模型自标已核实，已降级为待核实” | P0 |
| T-SVC-011 | 服务 | 模型返回 `candidate_source_ids=["src-001","src-404"]`，`src-404` 不存在 | `validated_source_ids==["src-001"]`；problems 记录“来源 src-404 不存在，已移除” | P0 |
| T-SVC-012 | 服务 | 请求 `social_post`，模型返回 `content_type="short_video_script"` | 拒绝保存，`SchemaMismatch`，提示“生成结果类型与请求不符，请重试” | P1 |
| T-SVC-013 | 服务 | 两条主张文本 `"琉璃烧制需 1400℃"` 与 `" 琉璃烧制需 1400℃ "` | 去空白后判重：合并为 1 条，两个来源 ID 均保留 | P1 |
| T-SVC-014 | 服务 | 两条主张相似度 0.62（阈值 0.9）的文本对 | 不合并，保留 2 条 | P2 |
| T-SVC-015 | 服务 | 资料合计 12000 字、上限 8000 | prompt 保留前 8000 字并附 `[已截断，原始 12000 字]`，禁止静默丢弃 | P1 |
| T-SVC-016 | 服务 | `api_key="sk-test-1234567890"`，capture 全部日志与异常消息 | 任何日志/异常中不含该明文；出现掩码 `sk-***` | P0 |
| T-SVC-017 | 服务 | 项目含 3 份资料，另有一项目 1 份资料 | prompt 含本项目的 type/goals/audiences 与 3 份 title，不含另一项目任何文本 | P1 |
| T-SVC-018 | 服务 | 生成成功后读 Revision.metadata | 含 `model_name`、`duration_ms`、`prompt_version` 三个键 | P2 |
| T-SVC-019 | 服务 | 模型返回 `{"key_messages": "字符串"}`（类型错） | `LLMShapeError`，消息中指出字段名与期望类型 | P1 |
| T-REV-001 | 审核 | claim 候选含真实 `src-001` | `validated_source_ids=["src-001"]`，`review_status` 仍为 `needs_review`（来源已关联 ≠ 人已确认） | P0 |
| T-REV-002 | 审核 | claim 候选取值为 `["src-404"]`（不存在） | `validated_source_ids==[]`，状态 `needs_review`，产生一条 problem | P0 |
| T-REV-003 | 审核 | claim 无任何候选来源 | 状态 `needs_review`，统计计入“无来源” | P0 |
| T-REV-004 | 审核 | `needs_review → human_confirmed`（actor=human） | 允许；写 ReviewEvent（before/after 状态、actor_type=human） | P0 |
| T-REV-005 | 审核 | `human_confirmed → rejected` 直接调用 | `IllegalTransitionError`，提示“请先撤回为待核实” | P0 |
| T-REV-006 | 审核 | `rejected → human_confirmed` 直接调用 | `IllegalTransitionError`，同上 | P0 |
| T-REV-007 | 审核 | `human_confirmed → needs_review`（撤销确认） | 允许；事件记录 before=human_confirmed、after=needs_review | P1 |
| T-REV-008 | 审核 | `needs_review → needs_review` 同态调用 | 幂等：不抛异常、状态不变、不新增业务事件 | P2 |
| T-REV-009 | 审核 | `actor_type="ai"` 调 `mark(human_confirmed)` | `PermissionDenied`，状态不变，UI 不可能通过模型路径改状态 | P0 |
| T-REV-010 | 审核 | 同一 draft 两条 claim，只确认 A | A=human_confirmed，B 仍 needs_review（不批量扩散） | P1 |
| T-REV-011 | 审核 | 用 `project_id=p2` 去 mark 属于 `p1` 的 claim | `NotFound`（或 `Forbidden`），状态不变 | P1 |
| T-REV-012 | 审核 | 先确认 claim C，再编辑正文删除 C 的原句，再 `validate()` | C 标 `orphaned=True` 且仍在待核实视图可见（不静默消失） | P1 |
| T-REV-013 | 审核 | `reviewer_note` 长度 2000 / 2001 / `""` | 2000 通过；2001 拒绝；空串通过并保存为 `""` | P2 |
| T-REV-014 | 审核 | 12 条主张：9 有 validated、3 无；needs_review 3 / human_confirmed 8 / rejected 1 | 汇总计数与 `metrics` 一致，且 `with_validated==9`、`total==12` | P0 |
| T-EXP-001 | 导出 | 完整项目导出 Markdown | 文件存在且含四个标题：传播方案、内容草稿、来源清单、审核记录 | P0 |
| T-EXP-002 | 导出 | 项目含 2 条 `needs_review` | 导出文本出现 2 处“待核实”与两条主张原文，一条不少 | P0 |
| T-EXP-003 | 导出 | 项目 v2 已导出 | 文本含版本号 `v2`、ISO8601 带时区生成时间、项目名 | P0 |
| T-EXP-004 | 导出 | claim 关联 `src-001`（标题“淄博琉璃工艺简介”） | 导出该主张下附来源标题与 `src-001` | P1 |
| T-EXP-005 | 导出 | 导出文件全量文本 + DB 全表 SQL dump | 不含 `sk-` 前缀、不含 API key 变量值、不含 `.env` 内容 | P0 |
| T-EXP-006 | 导出 | 项目名 `O'Reilly/琉璃:测试*2026?` | 文件名中 `\/:*?"<>|` 被替换，落盘成功且路径可读 | P1 |
| T-EXP-007 | 导出 | 导出目录设为只读 | `ExportError`，提示“导出失败：目标目录不可写，请更换目录” | P1 |
| T-EXP-008 | 导出 | 项目无任何 ContentDraft | `ExportError`，提示“尚未生成内容草稿，请先生成” | P1 |
| T-EXP-009 | 导出 | 注入固定时间后连续导出 2 次 | 除时间字段外正文逐字相同（无随机顺序、无哈希抖动） | P2 |
| T-EXP-010 | 导出 | 导出成功后查 ReviewEvent | 新增 `action="exported"`、`actor_type="human"` 一条 | P0 |
| T-EXP-011 | 导出 | 正文 8000 字导出后读回 | 字符数一致，无截断、无乱码 | P2 |
| T-WF-001 | 流水线 | mock 下：建项目→2 份资料→策略→短视频脚本→社交文案→确认 1 条→导出 | 返回导出路径；`claims.total>0`、`needs_review>0`、`human_confirmed==1` | P0 |
| T-WF-002 | 流水线 | 跳过 `strategy_ready` 直接置 `content_ready` | `InvalidStateError`，状态不变 | P1 |
| T-WF-003 | 流水线 | 未生成策略直接调内容生成 | 报错“请先完成传播策略生成” | P0 |
| T-WF-004 | 流水线 | 项目零份资料直接生成 | 允许继续，但 `missing_information` 非空、全部 claim 为 needs_review、validated 全空 | P0 |
| T-WF-005 | 流水线 | 1.5s 内对同一按钮触发两次相同生成 | 只新增 1 个版本；第二次返回“生成进行中，请勿重复提交” | P1 |
| T-WF-006 | 流水线 | 依次加载 `examples/` 三个 JSON 各跑一遍 T-WF-001 | 三次均通过；`scenario_config.id` 分别为三类型；workflow 调用序列完全一致；`workflow.py` 内无 `if project_type ==` 分支（AST 断言） | P0 |
| T-WF-007 | 流水线 | socket 被 patch 成抛 OSError 的离线环境跑 T-WF-001 | 全部通过（零真实网络依赖） | P0 |
| T-WF-008 | 流水线 | 生成策略后重开 session（新建 client 连同一 DB） | 可从 content 阶段继续，无需重录资料 | P2 |
| T-WF-009 | 流水线 | 回滚到 v1 后导出 | 导出正文对应 v1 内容，版本号显示 v1/回滚后新版本 | P1 |
| T-WF-010 | 流水线 | 完整跑通后按时间排序 ReviewEvent | 顺序为 generated(strategy) → generated(video) → generated(post) → marked_reviewed → exported | P1 |
| T-UI-001 | 冒烟 | `AppTest.from_file("app.py").run()`，无 API key | `at.exception` 为空；页面含“未配置模型 API Key”与“演示模式” | P0 |
| T-UI-002 | 冒烟 | 首页渲染 | 存在“创建新项目”按钮与 3 个示例入口（文案含非遗/文旅/文创） | P0 |
| T-UI-003 | 冒烟 | 项目页必填全空直接提交 | 出现字段级错误提示；DB 无新 project 行 | P1 |
| T-UI-004 | 冒烟 | 打开内容编辑页 | 每条 claim 可见审核状态控件（3 个选项）与来源标签/“待核实”标记 | P1 |
| T-UI-005 | 冒烟 | 生成中状态渲染 | 生成按钮 `disabled=True`；无异常 | P2 |
| T-UI-006 | 冒烟 | 打开导出与历史页 | 列出历史版本：版本号、时间、审核状态；无异常 | P2 |

## 5. 集成与端到端用例（5 类）

| 类别 | 输入构造 | 断言点 | 通过标准 |
|---|---|---|---|
| **典型** | 载入 `examples/intangible_heritage.json`，补 2 份资料（“淄博琉璃工艺简介” / “传承人王师傅口述史”），目标“提升年轻受众认知”，受众“18-30 岁国潮人群”，平台“抖音+小红书” | 策略 6 段字段齐全；短视频脚本含 scenes 且 ≥3 镜；社交文案 body ≤ 800 字；claims ≥ 5 条且初始全 needs_review | 全流程无人工干预跑通并导出；导出含四段；耗时 ≤ 90s（mock） |
| **复杂** | 同一项目：5 份资料、3 个受众（学生/亲子/外地游客）、3 个目标（认知/到访/预约） | 每条 claim 的 validated 来源都属于本项目（无跨项目串号）；audience_insights 3 组分别对应 3 受众，不互相混入；key_messages 与 goals 一一对应；导出按受众分节 | 结构清晰可读：断言 3 受众内容互不包含对方关键词；0 条跨项目来源；编辑负担 char_diff 记录在案 |
| **边界** | 资料只写“琉璃烧制需 1400℃”，故意缺活动日期、票价、传承历史；模型输出含“门票 60 元”“始于明代” | `missing_information` 同时列出“活动日期/票价/传承历史”；“门票 60 元”“始于明代”对应 claim 无 validated、状态 needs_review；导出保留这些待核实项 | 0 条无来源主张被标 human_confirmed；缺失项 ≥ 3 类；导出文本含“待核实”原句 |
| **跨场景** | 依次运行三个示例（非遗/文旅/文创），其余操作完全相同 | ① 三次都通过同一 `run_workflow(config)` 入口（spy 记录调用序列一致）；② `scenario_config` 仅三处不同：system 前缀、审核重点字段、示例资料；③ `workflow.py`/`review_service.py` 无项目类型分支；④ 三次 prompt 的“审核重点”文本两两不同 | 三个示例共用同一流程，仅场景配置不同；去掉 scenario_config 差异后其余调用参数逐字段相同 |
| **异常** | 选 3 个代表：① `timeout__sleep2s` 后重试成功；② `non_json__prose` 后放弃；③ 无 key 启动 | ① 失败后点重试成功，仅 1 个最终版本；② DB 无 draft 且提示含“无法解析”；③ 页面可操作、生成入口置灰 | 无未捕获异常；每条异常都有中文提示 + 恢复路径；DB 无半成品数据 |

- 集成用例统一用 `-m integration` 标记，单条 ≤ 10s；三条不同示例共用同一测试函数参数化（`@pytest.mark.parametrize` 三示例），禁止为每个场景复制一份测试。
- 每类至少要有一条用例进入 §7 的 eval 统计（输出 `runs/` JSON），断言点同时作为指标采集点。

## 6. 异常矩阵

| 异常场景 | 注入方式 | 用户可见提示（中文） | 恢复路径 | 断言方式 |
|---|---|---|---|---|
| 无 API key | 清空 `CF_API_KEY` 且 `mock=False` | “未配置模型 API Key。可继续使用演示模式（预置样例），或填写 .env 后重启。” | 切演示模式或填 .env 重启 | 页面无 exception；日志无 key；生成入口置灰 |
| 超时 | FakeLLM sleep 2s + `timeout=0.1` | “模型响应超时（0.1s）。请重试，或缩短资料后重试。” | 点“重试” | `LLMTimeoutError` 被捕获；该阶段 revision 未落库 |
| 限流 429 | 抛 `HTTPError(429, Retry-After: 3)` | “请求过于频繁（3 秒后可重试）。” | 倒计时结束后重试 | `retry_after==3`；按钮禁用至倒计时结束 |
| 模型非 JSON | 返回散文“好的，以下是传播策略：……” | “模型返回了无法解析的内容，已保留原始片段供排查。” | 查看片段后重试 | 落库失败；`raw_snippet` ≤200 字且脱敏 |
| 空响应 | 返回 `""` 与 `"  \n"` | “模型返回空内容，请重试或更换模型。” | 重试 / 换模型 / 演示模式 | `LLMEmptyResponseError`；无 draft 行 |
| 模型拒绝 | 返回“抱歉，我无法协助该请求。” | “模型拒绝生成（可能触发安全策略）。请调整资料表述后重试。” | 改资料或换模型 | `LLMRefusalError`；不落库；提示含“拒绝” |
| DB 写入失败（只读） | `icacls <db> /deny %USERNAME%:W` 或 `mode=ro` | “保存失败：数据库不可写。请检查 data 目录权限。” | 修复权限后再次保存 | `StorageWriteError`；内存态数据保留可重试 |
| DB 写入失败（磁盘满） | monkeypatch `shutil.disk_usage` 返回 `free=0`，或写前抛 `ENOSPC` | “磁盘空间不足，保存已中止。” | 清理空间后重试 | 无半写文件；临时文件被清理；提示含“磁盘空间不足” |
| 导出失败 | 导出目录只读 / 文件名含非法字符 | “导出失败：目标目录不可写，请更换目录。” | 换目录重试 | `ExportError`；不产生 0 字节文件；不记 exported 事件 |
| 空输入 | 项目名 `""` + 资料正文 `""` 提交 | “请填写项目名称和至少一份资料内容。” | 补齐后提交 | 字段级提示；DB 无新行 |
| 纯空格 | 名称 `"   "`、资料 `"\t\n "` | “内容不能只包含空格。” | 输入有效文本 | strip 后校验失败；无落库 |
| 超长文本 >8000 字 | background 粘贴 12000 字 | “资料过长（12000 字，上限 8000），已保留前 8000 字并标注截断。” | 拆成多份来源 | 入库带截断标记；prompt 含截断说明 |
| 大量 emoji | 正文塞 500 个 😀 与 ZWJ emoji（👨‍👩‍👧） | 正常保存，导出不乱码 | 无需恢复 | SQLite/JSON/md 导出 UTF-8 往返一致；无 `UnicodeEncodeError` |
| 粘贴表格残留 | content 含 `a\tb\tc\n\| x \| y \|` 的 Excel/Markdown 残留 | “检测到表格内容，已按原文保留，可手动整理。” | 无需恢复 | 原文逐字保存，不被静默转成 JSON 或丢列 |
| 断网 | monkeypatch `socket.connect` 抛 OSError，`mock=False` | “网络不可用，无法调用模型。可使用演示模式或恢复网络后重试。” | 恢复网络 / 演示模式 | 错误被捕获、无堆栈直出；页面其余功能可用 |
| 重复点击生成 | 1.5s 内两次触发同一生成 | “正在生成中，请勿重复提交。” | 等待完成 | 仅 1 个新版本；按钮 disabled；无并发写冲突 |

## 7. 验收指标测量方法与口径（§12）

| 指标 | 口径（公式，分母务必写清） | 采集方式 | eval JSON 字段 |
|---|---|---|---|
| 任务完成率 | 走完七步并产出导出文件的运行数 / 总运行数 | `eval_run.py` 自动判定 | `metrics.completion` |
| 完成耗时 | 程序侧 `Σstages.duration_ms`；人工侧独立计时（分钟），两者分开报告 | 自动 + 人工计时表 | `total_duration_ms`、`human_minutes` |
| 编辑负担 | `edit_event_count` = human 触发的 edited 事件数；`char_diff` = difflib opcodes 中 insert+delete 字符总数；`claims_rewritten` = 被整句重写的主张数 | Revision 表 + diff | `edits.*` |
| 来源支持率 | `with_validated_source / total`（分母含 rejected 与待核实） | DB 查询 | `claims.with_validated_source`、`claims.total` |
| 待核实率 | `needs_review / total` | DB 查询 | `claims.needs_review` |
| 人工确认率 | `human_confirmed / total`；rejected 单独计数，不并入分子 | DB 查询 | `claims.human_confirmed`、`claims.rejected` |
| 稳定性 | 通过用例数/总用例数（pytest 汇总）+ 异常注入用例“恢复成功数/注入总数” | pytest + eval | `stability.*` |

`scripts/eval_run.py` 输出 JSON（每个示例一轮，写到 `build/eval/<run_id>.json`，并汇总到 `build/eval/latest.json`）：

```json
{
  "eval_version": "1.0",
  "run_id": "20261110T091233+0800__intangible_heritage__mock",
  "started_at": "2026-11-10T09:12:33+08:00",
  "git_commit": "a1b2c3d",
  "llm_mode": "mock",
  "llm_model": "deepseek-chat",
  "example_id": "intangible_heritage",
  "scenario_config_id": "intangible_heritage",
  "project_id": "prj_1f4c9a7b2e6d8053",
  "stages": [{"name": "strategy", "status": "ok", "duration_ms": 812, "attempts": 1, "error_code": null}],
  "total_duration_ms": 4120,
  "human_minutes": 7.5,
  "claims": {"total": 12, "with_validated_source": 9, "without_source": 3,
             "needs_review": 3, "human_confirmed": 8, "rejected": 1},
  "edits": {"edit_event_count": 4, "char_diff": 231, "claims_rewritten": 1,
            "edit_types": {"事实订正": 2, "语气调整": 1, "删句": 1}},
  "metrics": {"completion": true, "source_support_rate": 0.75,
              "needs_review_rate": 0.25, "human_confirm_rate": 0.667},
  "export": {"format": "md", "path": "exports/…md", "sha256": "…", "size_bytes": 5321,
             "needs_review_items_included": 3},
  "errors": [{"stage": "content", "code": "LLM_TIMEOUT", "message": "模型响应超时（0.1s）", "recovered": true}],
  "known_limits": []
}
```

- 字段约束：`completion` 只看是否产出导出文件且四段齐全；比率保留 3 位小数，分母为 0 时输出 `null` 而非 0；`errors` 必须记录每次失败（含已恢复），禁止只记最终状态；JSON 由脚本生成，**禁止手工编辑**。
- 取样：每个示例跑 3 次取中位数并附离散度（max-min）；mock 与 live 分开报告，绝不混算。
- 基线/实测记录表模板（无真实用户数据前，实测列留空，不得预填估算值）：

| 指标 | 人工基线（不用工具，Word/纸笔） | 工具实测（mock，n=3 中位） | 工具实测（live，n=3 中位） | 记录日期 | 备注 |
|---|---|---|---|---|---|
| 完成耗时（分钟） |  |  |  |  | 含读数时间 |
| 总操作步骤数 |  |  |  |  | 人工断点计数 |
| 编辑负担 char_diff |  |  |  |  | 越高说明越需重写 |
| 来源支持率 |  |  |  |  | 无工具时人工核对 |
| 待核实率 / 人工确认率 |  |  |  |  | 两列必须同时出现 |
| 重做次数 |  |  |  |  | 版本回滚次数 |

## 8. 人工可用性测试脚本

- 招募条件：≥1 名（建议 2–3 名），**非本项目开发者、非测试作者**；日常用浏览器与 Office 即可；不要求懂提示词工程。建议 1 名有宣传/传播背景、1 名完全外行。记录设备（Windows 11 + Edge/Chrome）与是否用过类似 AI 工具。
- 场次安排：40 分钟/人；主持人只念任务卡，不指路、不解释术语；全程录屏 + 秒表；结束时做 5 分钟访谈（最有用功能 / 最难一步 / 是否信任“待核实”标记）。
- 任务清单（从创建到导出，逐任务计时）：

| 编号 | 任务（口述原文） | 计时终点 | 目标时长 | 允许提示 |
|---|---|---|---|---|
| T1 | “打开应用，任选一个示例进去看看” | 进入项目页 | ≤ 1 min | 无 |
| T2 | “不用示例，新建一个文旅项目：名称、类型、一个目标、一个受众” | 提交成功 | ≤ 3 min | 无 |
| T3 | “录入 2 份资料，每份有标题和正文” | 两份保存 | ≤ 3 min | 无 |
| T4 | “生成传播策略，并说出其中一条内容支柱” | 能复述一条 | ≤ 4 min | 无 |
| T5 | “生成短视频脚本” | 脚本出现 | ≤ 2 min | 无 |
| T6 | “生成社交平台文案” | 文案出现 | ≤ 2 min | 无 |
| T7 | “找到一条待核实的主张，处理它” | 状态变为已确认 | ≤ 4 min | 第 3 分钟可提示“看审核状态” |
| T8 | “保存一个新版本，再回看上一版” | 看到 v1 | ≤ 2 min | 无 |
| T9 | “导出，并打开文件确认里面有审核记录” | 文件打开 | ≤ 2 min | 无 |

- 观察记录表字段：`时间戳 | 任务号 | 事件(成功/误点/犹豫>10s/求助/报错) | 用户原话 | 截图编号 | 干预(无/口头/代操作) | 卡点分类`。
- 卡点分类（四类，只允许这四类）：**A 找不到**（入口/导航）、**B 看不懂**（术语如“内容支柱/来源关联/待核实”）、**C 不敢点**（怕丢数据、怕不可逆）、**D 报错**（可见错误或白屏）。
- 通过标准：① 非开发者 **15 分钟内独立完成 T1→T9**；② 代操作 ≤ 1 次且不发生在 T7/T9；③ A/B 类卡点每人 ≤ 3 个且无阻断；④ D 类报错 0 个未捕获；⑤ ≥2/3 参与者能正确区分“来源已关联”与“人已确认”；⑥ T7 完成率 100%。
- 记录归档：每人一份 `docs/plan/usability/session-YYYYMMDD-XX.md`（原始观察 + 录屏路径 + 访谈原话），外加一份汇总表（卡点按频次排序 → 进入 P5 修复清单），汇总结论写回 `docs/test_report.md`。

## 9. 回归与发布门禁

提交前 checklist（PR 描述逐条勾选，缺项不合并）：

1. `python -m pytest -q` 全绿，命令与输出原样贴入 PR/交付记录。
2. `python -m pytest --cov=.` 达门槛（整体 ≥80%，core/services/storage ≥90%）。
3. 无新增 `skip`/`xfail`；`-m live` 的 skip 必须写 reason（含“需真实 API key”）。
4. `python scripts/check_fixtures.py` 通过：MANIFEST 与磁盘一一对应、无孤儿、无明文密钥。
5. `git grep -n "sk-"` 在全部受版本控制文件中零命中；`.env` 未入库；`.env.example` 无真实值。
6. 每条新增/变更的需求条款都有对应用例 ID（列在 PR 里），否则视为未完成。
7. 所有用户可见提示为中文，无堆栈直出 UI；错误码与文案在 `docs/` 有对照表。
8. `init_db()` 可重复执行；新增表/字段有迁移说明。
9. README、AI 使用说明、测试报告三处命令与数字一致（用 `scripts/check_docs_consistency.py` 对比 `build/eval/latest.json`）。
10. 从空目录 `uv venv --python 3.12` 复现一次启动（P4 起每次发布必做）。

Definition of Done（用例级 + 功能级）：
- 用例级：有 ID、有需求锚点、断言具体可执行、失败信息能定位（含实际值/期望值）、离线可跑、进对应用例集。
- 功能级：主流程可跑通；失败路径有中文提示与恢复路径；数据不丢；导出保留待核实；文档同步；至少一条集成用例覆盖。

每次变更必须跑的用例集：
- 任意改动 → L1 + L3 + 受影响的 L2 用例。
- 触碰 schema/storage/workflow/export → 全量 L1–L4。
- 触碰 UI 或文案 → 追加 L5。
- 发布前 → 全量 L1–L5 + 三示例 eval + （P4/P5）一次人工可用性复核。

材料一致性检查（P4 起每周 + 发布前）：用例总数、通过率、覆盖率、耗时、来源支持率**只能有一个数据源**（`build/eval/latest.json` + pytest 输出）；测试报告、README、演示脚本、答辩 PPT 引用同一组数字；演示视频里出现的每个功能都能在测试报告找到对应用例 ID；任何“效率提升 X%”类表述必须有基线表支撑，否则删除。

## 10. 记录纪律与失败处理

- 失败必须留在仓库：保留 pytest 原始输出、失败用例 ID、复现命令、最小输入；修复后标 `fixed`，**不得删除原失败用例**。
- 禁止制造通过：不得用 `--deselect`、`xfail`、删断言、放宽阈值、改 fixture 掩盖实现问题来让套件变绿；确因环境限制需 skip，reason 必须含缺陷编号且列入缺陷表。
- “跑过了” ≠ “通过了”：报告必须写清命令、环境、时间、结果与失败清单（需求 §10 第 8 条）；不得口头声称通过。
- 测试报告必须单列“未覆盖 / 已知限制 / 幻觉风险与缓解”，不允许只列通过项。
- 缺陷登记格式：`D-<序号> | 标题 | 发现于用例ID | 严重级 | 状态 | 复现步骤 | 期望/实际 | 影响范围 | 责任人与日期`。
- 缺陷分级：**P0** 阻断闭环 / 数据丢失 / 密钥泄漏 / 无来源主张通过审核 / 错误来源被关联；**P1** 主流程可用但状态或数据不准确、错误不可恢复；**P2** 体验与文案、耗时；**P3** 细节与建议。
- 事实类缺陷一票否决：只要出现一次“无来源主张被标为已核实”或“不存在的 source_id 进入 validated”，即记 P0，冻结发布直到修复并补回归用例。
- 周节奏：每周五更新 `docs/test_report.md`（用例通过率、缺陷分布、覆盖率趋势、指标表），数字取最新 eval JSON 并注明 run_id 与日期。
