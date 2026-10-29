# CreatorFlow · 测试与验收报告

- 报告版本：v1.0（2026-10-29）
- 代码版本：`c2ca088`（当日 HEAD）；提交冻结版本以 `v1.0-freeze` tag 为准
- 环境：Windows 11 / PowerShell 7.6.7 / Python 3.12.13（uv 管理）/ Streamlit 1.66.1 / Pydantic 2.14.1
- 结论先说：**149 条自动化测试全绿，语句覆盖率 87.5%；三示例端到端跑通；浏览器级真点一遍通过。测试中发现并修复 9 个真实缺陷（含 1 个"有审核记录必崩"的导出 bug）。**

---

## 1 怎么跑

```powershell
cd "D:\DSH\work output\CreatorFlow"
uv sync
uv run pytest -q                                  # 全量
uv run pytest -q --cov=. --cov-report=term-missing # 覆盖率
uv run python scripts/eval_run.py                 # 三指标（mock）
uv run python scripts/ui_browser_check.py --keep  # 浏览器级真点（需 Edge）
.\scripts\phase_check.ps1                         # 门禁三相：解释器 + 测试 + 冒烟
```

实测输出（2026-10-29 13:4x）：

```
149 passed in 19.29s
TOTAL   2357   238   468   75   87.5%
```

`phase_check.ps1` 三相：`Python 3.12.13` / `149 passed` / `/_stcore/health → ok`。

---

## 2 用例分布（149 条）

| 测试文件 | 条数 | 覆盖什么 |
|---|---|---|
| `tests/test_schemas.py` | 26 | 10 个领域模型的字段约束、枚举与建表 SQL 交叉核对 |
| `tests/test_review.py` | 23 | 审核状态机：AI 写入被拒、流转矩阵、幂等、编辑产生新版本 |
| `tests/test_llm_client.py` | 20 | 三模式、重试与退避、INVALID_JSON 与 SCHEMA_MISMATCH 分离、脱敏 |
| `tests/test_export.py` | 18 | 导出七节结构、待核实清单、文件名、sha256、审计事件渲染 |
| `tests/test_storage.py` | 12 | CHECK/FK/UNIQUE、事务原子性、pending 查询口径 |
| `tests/test_no_key_startup.py` | 10 | 无密钥降级、日志脱敏、Python 版本闸门、非法配置报错 |
| `tests/test_pipeline.py` | 10 | 校验流水线：无效 source_id、去重、缺来源、假输出容错 |
| `tests/test_services.py` | 9 | 策略/内容服务：前置校验、版本号递增、失败仍留痕 |
| `tests/test_examples.py` | 8 | 三示例可解析、演示标记强制、坏文件注入 |
| `tests/test_layering.py` | 5 | 分层依赖方向（AST 扫 import，UI 不得直连 httpx/sqlite） |
| `tests/test_ui_flow.py` | 4 | Streamlit AppTest 真点：切页、生成、确认主张 |
| `tests/test_ui_smoke.py` | 4 | 四页可渲染、离线横幅、侧栏模式信息 |

> 与计划的差异：`06 §5` 立项时按 45 条规划（时间约束下的下限），实际做到 149 条。原因：数据层与校验层是纯函数 + mock LLM，写用例的边际成本很低。**这是向上偏离，不是范围蔓延**。

---

## 3 五类端到端

| 类别 | 场景 | 结果 |
|---|---|---|
| 典型 | 三示例各生成策略 v1 + 两类内容 v1 + 导出 | ✅ 18 条主张、18 条有来源、支持率 100%、18 条待核实 |
| 复杂 | 生成后再生成（版本递增）、编辑正文产生 v2、主张与状态随版本复制 | ✅ 旧版本保留，`edited` 事件含前后文本 |
| 边界 | 空资料生成、无内容导出、主张含 `\|` 与换行、超长正文、空标题 | ✅ 分别被前置校验拦下或正确转义 |
| 跨场景 | 同一引擎跑非遗/文旅/文创，`pipeline_input()` 键集一致 | ✅ 差异只在资料与审核提示 |
| 异常 | 无 key、401、429、超时、非法 JSON、多字段、空响应、replay 未命中 | ✅ 8 类错误各有中文提示；可重试类退避后仍失败则明确报错并留痕 |

---

## 4 浏览器级实测（真人可复跑）

`scripts/ui_browser_check.py` 用 CDP 驱动真实 Edge：四页可达 → ① 页有离线提示 → ② 页认得出当前项目 → 生成策略 → ③ 页点「确认无误」并变已确认 → ④ 页导出成功出现下载按钮 → 全程 `[data-testid="stException"]` 为空。**14 项断言全过**，截图在 `build/ui-test/`。

这一步抓到了三条自动化测试漏掉的缺陷：

| # | 缺陷 | 严重度 | 根因 |
|---|---|---|---|
| 1 | ② 页说"请先新建项目"，而 ① 页明明有项目 | 高（首次使用即劝退） | 下拉框默认显示但没写 `session_state` |
| 2 | 「离线演示模式」同屏出现两遍 | 低（观感） | 横幅标题与说明句重复 + 侧栏另有一条 |
| 3 | **只要有人审核过，导出必崩** | **致命（演示当场翻车）** | 审计事件状态字段是 `str`，导出按枚举取 `.value` |

第 3 条的教训写在报告里：**149 条测试全绿时它就在**——因为导出用例从没先点过一次"确认"。人工走一遍完整链路不可替代。

---

## 5 指标（`scripts/eval_run.py`，mock 模式）

| 指标 | 定义 | cultural_product | intangible_heritage | local_tourism |
|---|---|---|---|---|
| 事实性主张数 | 两类内容的主张合计 | 6 | 6 | 6 |
| 有有效来源 | 关联到真实存在的 source_id | 6 | 6 | 6 |
| **来源支持率** | 有来源 / 总主张 | 100% | 100% | 100% |
| 待核实数 | 导出时仍 `needs_review` | 6 | 6 | 6 |
| 尝试次数 | 3 次生成（策略 + 2 内容） | 3 | 3 | 3 |
| 端到端耗时 | 生成 + 导出（mock，无网络） | 242 ms | 243 ms | 265 ms |

合计 18/18 条主张有来源、支持率 100%、9 次尝试、750 ms。

**口径说明**：以上是 mock 模式的数字，只说明"流水线与校验在跑"，**不代表真实模型的生成质量或真实环境的耗时**。真实耗时需在 live 模式实测，本报告不做该项宣称。

---

## 6 性能与稳定性

| 项目 | 数值 |
|---|---|
| 全量测试耗时 | 19.29 s（149 条，mock，无网络） |
| 单次生成（mock） | 策略 ≈ 0 ms；单篇内容 ≈ 0 ms（规则合成） |
| 导出（12 KB Markdown） | < 100 ms（含 sha256 与两次入库） |
| 冷启动 | 解压即用包双击 → 首屏 ≈ 3–5 s（内嵌 Python 3.12.10） |
| 稳定性 | 连续 3 次全量测试与 3 次导出无失败；同一秒两次导出自动追加 `_n` 不覆盖 |

---

## 7 失败与修复记录（全部真实发生）

| # | 现象 | 根因 | 修复 |
|---|---|---|---|
| 1 | 默认 `LOG_LEVEL=INFO` 被判非法 | 允许值写成大写元组，输入先转小写再比较 | 大小写不敏感并返回规范写法 |
| 2 | 主张文本 `"  "` 通过校验 | Pydantic `min_length=1` 不管空白 | 加 `_text_not_blank`，与 SQL 的 `trim` 对齐 |
| 3 | 非法 JSON 被误判成 SCHEMA_MISMATCH | `model_validate_json` 把语法错误也包成 `ValidationError` | 拆成 `json.loads` → `model_validate` 两步 |
| 4 | 测试"通过"但看不到汇总行 | `addopts="-q"` 叠命令行 `-q` = `-qq` | 只留 `--strict-markers` |
| 5 | 生成结果渲染出 `text='…' is_assumption=True` 这种 repr | 渲染层只判 `isinstance(dict)`，而值是 Pydantic 子模型 | 统一 `as_dict()` |
| 6 | ② 页不认项目（见 §4-1） | `session_state` 未写 | `selected_project_id` 默认选中并回写 |
| 7 | 导出必崩（见 §4-3） | 状态字段类型不一致 | `_code()` + 回归用例 |
| 8 | `use_container_width` 已废弃 | Streamlit 1.66 于 2025-12-31 移除 | 换 `width="stretch"` |
| 9 | 切页后 AppTest 报 `session_state has no key "$$ID-…"` | 复用旧控件对象 | 每轮重新取控件 |

---

## 8 没有覆盖到的（如实列出）

| 缺口 | 说明 |
|---|---|
| live 模式真调 API | 本机无密钥，**未做过一次真实 API 调用**；错误分类来自单元测试的注入 |
| 多人并发 | 单机单用户，未做并发写压测 |
| 大文件/超长资料 | 资料正文按 1500 字截断进提示词，未测 >100 KB 输入 |
| docx/PDF 导出 | 未实现 |
| 可用性 | 仅 1 名非开发者走通一次，样本不足以支撑任何效率结论 |

---

## 9 结论

1. 功能层面：需求书 §4 的七项"必须做"全部落地，需求书 §4 的六项"不做"全部没做。
2. 质量层面：149 条自动化 + 14 项浏览器断言 + 3 示例端到端，覆盖率 87.5%。
3. 风险层面：最危险的一类问题（导出在有人审核后崩溃）已被发现并加了回归用例。
4. **不做超出口径的宣称**：不声称效率提升比例、不声称模型质量、不声称真实用户验证。
