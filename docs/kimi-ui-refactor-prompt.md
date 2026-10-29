# 给 KIMI 的 UI 重构提示词

两种用法：
- **A（推荐）**：KIMI 能读仓库（本地目录 / GitHub 私有仓库）→ 直接用「提示词 A」。
- **B**：只能粘贴代码 → 用「提示词 B」，按文件逐个喂。

两个提示词都要求它**先出方案再写代码**——直接让它改四个页面，十次有九次会把
`review_status`、`st.stop()`、`use_container_width` 这类东西改回来。

---

## 提示词 A（KIMI 能读仓库文件时）

```
你是资深 Streamlit 前端工程师，接手一个已经能跑的原型做界面重构。先读这三份文件再说话：
docs/ui-refactor-brief.md（硬约束与历史坑）、app.py、ui/common.py。

【项目是什么】
CreatorFlow：本地运行的 AI 传播工作台（参赛作品，评委现场会点）。技术栈 Python 3.12 +
Streamlit 1.66.1 + pydantic 2 + sqlite3。结构：app.py 是入口，侧栏四个页面切换，每个页面
ui/<page>.py 暴露一个 render(settings)；侧栏另有「模型连接」面板（ui/connection.py）。

四页职责：
① ui/project_page.py 项目与资料（新建项目、资料表、资料详情编辑、图片读图入库、检索候选入库、让 AI 查资料）
② ui/strategy_page.py 策略工作台（生成策略、按版本回看、导出策略 Markdown）
③ ui/editor_page.py 内容编辑与审核（生成设置、三类内容切换、可编辑分镜表、逐条主张审核）
④ ui/export_page.py 导出与历史（选部件/选版本/选目录、导出完成弹窗、历史与审核记录）

【你只能改这些文件】
app.py、ui/common.py、ui/runtime.py、ui/project_page.py、ui/strategy_page.py、
ui/editor_page.py、ui/export_page.py、ui/connection.py、ui/html_hints.py。
core/、services/、storage/、config/、tests/、scripts/ 一律当只读，不要改一个字（改了会被测试拦住）。

【十条硬约束（违反会红或交付出事）】
1. 分层：ui/ 不许 import services.llm_client、core.validation、httpx、sqlite3；要模型客户端用 services.llm_factory.build_llm()。
2. 审核状态只能经 services.review_service.mark_claim(..., actor=human)；界面不要直接写数据库、不要批量"全部确认"。
3. 不要给 AI 生成内容加"已核实/已验证"字样，也不要新增"让 AI 判断是否属实"的交互。
4. 无效来源只展示 validation_issue 的中文说明，不要自动修正或隐藏。
5. 密钥只存 st.session_state：不写文件、不进日志、界面只显示 sk-…后四位。
6. Streamlit 1.66 API：表格/按钮用 width="stretch"（不要 use_container_width，已废弃）；
   表格编辑用 st.data_editor(num_rows="dynamic")；弹窗用 @st.dialog；长任务用 st.status(expanded=False)+status.update(state=...)。
7. 不要写 with st.spinner(...): st.stop()（页面会永远停在"正在生成……"）。
8. 文本输入（密钥/路径）放 st.form + form_submit_button；下拉框放表单外用 on_change 立即生效；
   连接面板不要塞进 st.expander（收起会回收 widget 状态）。错误用 st.error/st.warning，不要 try/except 后静默。
9. 导出页必须保留：七个部件勾选、每块按版本选、导出目录可改、导出完成弹窗（可打开文件夹）、
   待核实清单必须跟文件走。章节号是固定槽位，不要重排。
10. 不要新增第三方依赖；不要改 pyproject.toml / requirements*.txt。

【这次重构的目标】
把它从"能跑的 demo"做成"看起来像专业交付工具"：信息层级清楚、重点（待核实条数、
当前版本、这次生成用了什么）一眼可见、四页风格统一、窄屏（1366 宽）不挤。
保留现有中文文案的语气（诚实、不吹），不要换成营销腔。

【工作方式，分三轮】
第 1 轮：只给方案，不写代码。输出：(a) 三套视觉方向（各 5 行，含配色/字体/卡片或表格策略）；
(b) 四页的信息层级重排提案；(c) 你打算复用/新增的 ui/common.py 组件清单；(d) 你认为有风险的点。
第 2 轮：我选定方向后，你按页改，一次一页，一页给完整文件内容（不要给 diff，不要给片段），
        并在每个文件开头用 3 行注释写明这次改了什么。
第 3 轮：自查。逐条回答：分层有没有破、有没有用到废弃 API、连接面板是否仍在表单外、
        导出五件事是否还在、四页是否有任何 try/except 吞异常。

【每轮结束都要给】
改了哪些文件 / 每处改动一句话理由 / 需要我人工点的验证步骤（用"打开①页 → 点 X → 应看到 Y"的格式）。
如果某处你想改但被硬约束挡住，直接说出来，不要偷偷绕过。
```

---

## 提示词 B（只能粘贴代码时）

先粘这一段，再把文件内容按下面顺序逐个给它。

```
你是资深 Streamlit 前端工程师，帮我重构一个 Streamlit 1.66 应用的界面层。我一次只能粘一个文件，
你先不要写代码：读完我粘的文件后，先告诉我每个文件的职责，以及你打算怎么改。

下面是这个项目的固定约束，必须一直遵守（有测试守着，违反就交付失败）：
- 只能改 ui/*.py 与 app.py；core/ services/ storage/ config/ 是只读的，不要提议修改它们。
- ui/ 不许 import services.llm_client、core.validation、httpx、sqlite3。
- 审核状态只能由 services.review_service.mark_claim(actor=human) 写；界面不许直接改数据库，
  不许加"全部确认"，不许给 AI 生成内容标注"已核实"。
- Streamlit 1.66：用 width="stretch"（不要 use_container_width）、st.data_editor、@st.dialog、
  st.status；不要 st.spinner + st.stop。
- 文本输入放 st.form 提交；下拉框放表单外用 on_change；连接面板不要放进 expander。
- 导出页必须保留：七个部件勾选、每块选版本、导出目录可改、导出完成弹窗、待核实清单跟文件走。
- 不要新增依赖，不要改 pyproject.toml。

我会按这个顺序给你文件：
1) app.py            入口与页面切换
2) ui/common.py      可视组件
3) ui/runtime.py     取数据与选择状态
4) ui/connection.py  侧栏模型连接面板
5) ui/project_page.py
6) ui/strategy_page.py
7) ui/editor_page.py
8) ui/export_page.py

每读完一批，先复述你理解的职责与约束要点（不超过 10 行），等我确认再进下一批。
全部读完后按这个节奏来：先给三套视觉方向 → 我选一套 → 你按页给完整文件（不要 diff）→ 最后自查。
```

---

## 拿到结果后你要做的三件事（不要跳过）

1. **贴回仓库后立刻跑测试**：`uv run pytest -q`，基线是 **309 passed**。红了先看是
   `test_layering.py` / `test_prompts.py` / `test_export*.py` 哪一类——这三类红了基本等于
   "它顺手改了业务约定"，不是样式问题。
2. **重启 Streamlit 再看页面**（改 `ui/*.py` 不重启不生效）。
3. **四页各点一遍**：新建项目 → 生成策略 → 切版本 → 生成脚本 → 改一格分镜保存 →
   按分镜生成口播 → 确认/驳回 → 导出（勾部件 + 选旧版本 + 打开文件夹）。

出问题把报错原文发回来，不要自己改 `core/` 去"修好它"。
