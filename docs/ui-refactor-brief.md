# UI 重构交接单（给接手重构的模型/人）

> 目标：**只重构界面层**。这个仓库的业务逻辑、数据模型、校验规则都是被 309 条用例钉住的，
> 重构界面时不需要（也不应该）碰它们。下面把"能随便改的"和"碰了会红的"分开写清楚。

---

## 0. 先跑一遍基线，再动手

```powershell
cd "D:\DSH\work output\CreatorFlow"
uv run pytest -q                     # 期望：309 passed
.\scripts\phase_check.ps1            # 期望：解释器 3.12 / pytest 全绿 / health ok
uv run python -m streamlit run app.py --server.port 8501 --server.headless true
```

跑不到 309 passed 就先别改——分不清是重构引入的错还是环境本来就不对。

---

## 1. 界面层的范围（只有这些文件）

| 文件 | 作用 |
| --- | --- |
| `app.py` | 入口：`st.set_page_config`、侧栏四个页面切换、模式横幅 |
| `ui/common.py` | 可视组件：`page_header` / `mode_banner` / `not_ready` / `key_value_table` / `footer` |
| `ui/runtime.py` | `get_repo` / `get_llm` / `selected_project_id` / `require_project`（缓存与选择状态） |
| `ui/project_page.py` | ① 页：新建项目、资料表、资料详情编辑、读图、检索候选、让 AI 查资料 |
| `ui/strategy_page.py` | ② 页：生成策略、按版本回看、导出策略 |
| `ui/editor_page.py` | ③ 页：生成设置、三类内容、分镜可编辑表、主张审核 |
| `ui/export_page.py` | ④ 页：导出设置（部件 + 版本 + 目录）、导出完成弹窗、历史 |
| `ui/connection.py` | 侧栏「模型连接」面板 |
| `ui/html_hints.py` | 零高度组件：把页面声明成 zh-CN 并禁整页翻译 |

**这些之外的文件请当只读。** 特别是 `core/`、`services/`、`storage/`、`config/`。

---

## 2. 十条硬约束（违反了测试会红，或者交付会出事）

1. **分层不许破**（`tests/test_layering.py`）：
   - `core/` 不能 import `streamlit` / `httpx` / `sqlite3` / `storage`
   - `services/` 不能 import `streamlit`
   - `ui/` 不能 import `httpx` / `sqlite3` / `services.llm_client` / `core.validation`
   - `storage/` 不能 import `streamlit` / `httpx` / `services`
   → 页面要用模型客户端，只能走 `services.llm_factory.build_llm()`（这是当初专门为这条约束加的工厂）。
2. **审核状态只有一个入口**：`services/review_service.mark_claim(claim_id, status, *, repo, actor=...)`，
   且 `actor` 必须是 `human`。**不要为了界面顺手直接写数据库**（`repo.set_claim_status` 是低层函数，
   只在 review_service 内部用）。
3. **模型 schema 里没有审核状态**：`core/llm_io.py` 的 `extra="forbid"` + 提示词禁词断言
   （`tests/test_prompts.py` 断言渲染后文本不含 `review_status` / `human_confirmed` / `reviewer_note`）。
   界面上也别新增"让 AI 判断是否属实"的按钮。
4. **无效来源 ID 不能改状态**：来源校验失败只写 `validation_issue` 并保持 `needs_review`；
   界面展示 `issue.code` 与中文说明即可，不要"自动修好"。
5. **密钥只活在会话里**：`st.session_state`。不写 `.env`、不写数据库、不写日志、不显示完整值
   （只显示 `sk-…后四位`）。`tests/test_no_key_startup.py` 会检查脱敏。
6. **Streamlit 1.66 的 API 形态**：
   - `st.dataframe` / `st.button` 等用 `width="stretch"`，**不要用 `use_container_width=True`**（已废弃）
   - 表格编辑用 `st.data_editor(..., num_rows="dynamic")`（分镜表就是这么做的）
   - 弹窗用 `@st.dialog`，长任务用 `st.status(expanded=False)` + `status.update(state=...)`
7. **不要用 `with st.spinner(...): st.stop()`**：`st.stop()` 会跳过 spinner 的收尾，
   页面永远停在「正在生成……」——这是用户真实踩过的 bug（`tests/test_generation_regressions.py` 守着）。
8. **表单与控件的提交语义**：
   - 文本框（API Key、路径等）必须放在 `st.form` 里用 `form_submit_button` 提交，
     否则"点按钮时后端拿到的还是上一次的值"（用户原话：明明填了 key 却说没填）
   - 下拉框（模型、检索服务、版本）放在表单**外面**，用 `on_change` 立即生效
   - 面板不要塞进 `st.expander`：收起时 Streamlit 会回收内部 widget 状态
9. **导出契约**（`tests/test_export*.py` 守着）：
   - 七个部件可勾选；章节号是**固定槽位**（2 脚本 / 3 口播 / 4 社交 / 5 来源 / 6 待核实 / 7 审核 / 8 说明）
   - 「待核实清单」**必须**跟着文件走，待核实条数写在文件开头
   - 每一块能选版本；文件名 `{project_id}_{YYYYMMDD-HHMMSS}_s{策略}-v{脚本}-p{文案}.md`
   - 落盘必须写 `export_record`（含 `copy_version`）+ 一条 `exported` 审核事件
10. **数据库结构变更要走迁移**：只改 `storage/schema.sql` 不改 `storage/database.py` 的
    `SCHEMA_VERSION` 与 `_migrate_*`，老用户的库会直接崩。当前版本 **4**。

---

## 3. 可以随便改的

布局、间距、配色、字体、图标、卡片/表格的呈现方式、页面内分区顺序、文案措辞、
把一页拆成多个 `st.tabs`、增加"空状态"提示、加使用说明折叠块、移动端窄屏适配（`st.columns` 的
堆叠行为）、`ui/common.py` 里的可视组件实现。

**文案可以改，但两句话别删**：
- mock 模式的「生成的是固定样例，不代表模型真实能力」
- 导出文件里的「N 条待核实主张」

---

## 4. 历史上真踩过的坑（照抄这份能省几小时）

| 现象 | 真因 |
| --- | --- |
| 页面报 `removeChild: 被移除的节点不是该节点的子节点` | 浏览器把 `lang="en"` 的页面当英文整页翻译，替换了 DOM。已由 `ui/html_hints.py` + 启动器 `--disable-features=Translate` 解决，别删 |
| 填了 API Key 仍提示"没填密钥" | 文本框在表单外，普通按钮拿不到未提交的值 |
| 「正在生成……」永远不结束 | `st.spinner` + `st.stop()` |
| 生成失败率高、报"写得太单薄（Unterminated string…）" | 输出被 `max_tokens` 截断却报成内容问题。已修（截断自动放宽上限 + 明确文案） |
| 连续两次失败报 `UNIQUE constraint failed: prompt_run.idempotency_key` | 幂等键带版本号，而版本号失败不前进。已改为每次生成带随机后缀 |
| 分镜表显示 `text='…' is_assumption=True` 这类 repr | 子结构是 pydantic 模型不是 dict，渲染前要 `core.schemas.as_dict()` |
| 分镜只有 3 个、口播一句话 | 提示词 + 严格档校验 + 修复重试三层，缺一层就会退化成"一句话也算完成" |
| 改了 `ui/*.py` 但页面没变 | Streamlit 进程没重启（模块已加载）。**每次改完 UI 都要重启** |
| 导出选 v1 却导出了 v2 | 版本必须同时体现在正文、`export_record`、文件名三处，缺一处就无法自证 |
| 打包后用户双击 `start.bat` 没反应 | `.bat/.ps1` 必须是 CRLF；`scripts/make_package.py` 会强制转换，别手改回去 |

---

## 5. 改完怎么验收（按顺序）

```powershell
uv run pytest -q                     # 309 passed（新增用例会更多）
.\scripts\phase_check.ps1            # 三相关卡全绿
# 重启服务后再看页面
uv run python -m streamlit run app.py --server.port 8501 --server.headless true
```

页面级自查（四页都要过一遍）：

1. ① 页：切换项目 / 新建项目 / 添加资料 / 点开「查看·修改某条资料」改一个字并保存
2. ② 页：生成策略 → 用「查看哪一版策略」切到旧版 → 导出这一版策略
3. ③ 页：生成脚本（8–12 镜）→ 改一格分镜保存为新版本 → 点「按这一版分镜生成口播文案」→ 确认 → 驳回
4. ④ 页：勾选部件、选旧版本、导出，弹出「导出完成」并能打开文件夹

浏览器自动化（可选）：`scripts/ui_connection_check.py`（AppTest + CDP 两种都能跑），
截图落在 `build/ui-test/`。

---

## 6. 打包与提交

```powershell
uv run python scripts/make_package.py            # 源码包
uv run python scripts/make_package.py --portable build\portable\runtime   # 免安装包
```

`make_package.py` 走 `git ls-files`——**没提交的文件不会进包**。重构完先 commit 再打包。

---

## 7. 可以直接粘给重构模型的提示

```
这是一个 Streamlit 应用（Python 3.12），业务逻辑已稳定，你只重构 ui/ 目录与 app.py 的界面层。
硬约束见 docs/ui-refactor-brief.md 的「十条硬约束」，违反会导致 tests/test_layering.py、
tests/test_prompts.py、tests/test_export*.py、tests/test_generation_regressions.py 变红。
不要修改 core/、services/、storage/、config/ 下任何文件。
改完必须：uv run pytest -q 全绿（当前基线 309 passed），并用 st.data_editor / st.status /
@st.dialog / width="stretch" 这些 1.66 的正确 API；不要用 use_container_width。
每次改完 ui/*.py 要重启 streamlit 再验证页面。
```
