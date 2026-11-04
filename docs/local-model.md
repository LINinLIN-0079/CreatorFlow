# 本地模型（Ollama）落地手册

这份文档只解决一件事：**把 CreatorFlow 从「调 DeepSeek」切到「调这台机器上的模型」，并且能拿数字证明它真的在本地跑。**

代码不用改。所有模型调用都走同一个 OpenAI 兼容出口（`services/llm_client.py`、`services/vision_service.py`），
换后端只是改四行配置（`config/settings.py` 读环境变量，`.env` 只作兜底）。

---

## 0. 先说清为什么这件事值得做

赛道 2–3 考的是「能不能解决企业的真实需求」。企业客户案例这类材料有个特点：
**稿件里每一个数字、每一个客户名称都要能指回验收材料**，而这些东西恰恰是最不该上传到公有云的。
所以「本地跑」不是技术炫技，它是「资料不出门」这条卖点的物理前提——
评审问「凭什么信你不外传」时，答案是「网线拔了它照样跑」。

### 0.1 界面里怎么切（傻瓜化，两步）

不用改文件、不用记环境变量：

1. 左侧「模型连接 · 本次会话」里，点 **切到本机** —— 它会自动填好接口地址 `http://127.0.0.1:11434/v1`、
   模型名（`qwen3-8b-local` / `qwen3:8b`），并打开本地必需的三个开关（关思考、按 schema 出 JSON、挂来源）。
2. 点 **检测本机** —— 问一次 Ollama 端口，成功就显示『本机引擎在跑：已装 N 个模型（…）』，
   把本机的模型名补进主模型下拉；失败会告诉你下一步该做什么（装 Ollama / `ollama pull` / 看本手册）。

同一个面板底下有一个「本地模型怎么装（三步）」的折叠说明，评委不用看这份文档也能自己走完。
状态行会显示「本机模型 · 本地开关 关思考 · schema · 挂来源」，一眼能看出现在是本机还是云端。

---

## 1. 装 Ollama

> 本机实测：GitHub 直连超时，镜像 29–220 KB/s，1.68 GB 的 `OllamaSetup.exe` 走镜像要 2–16 小时。
> 所以安装包**换一条网下**（手机热点 / 家里宽带 / 同学机器 / U 盘拷），这是最快的一条路。

| 路子 | 做法 | 说明 |
| --- | --- | --- |
| 推荐 | 在能连 GitHub 的机器上下 `OllamaSetup.exe`，拷过来双击 | 装完无需重启，托盘出现羊驼图标即可 |
| 备选 | 用实训机（校园网之外的机器）直接装 | 顺便把第 4 节的测速在实训机上重做一遍 |
| 兜底 | 只带 GGUF + 换别的推理引擎 | 见第 3 节「用本地 GGUF 绕开模型仓库」 |

装完在 PowerShell 里验证：

```powershell
ollama --version
curl.exe http://127.0.0.1:11434/api/tags
```

---

## 2. 装模型

```powershell
ollama pull qwen3:8b          # 约 5.2 GB，Q4_K_M 量化
```

- **首选 `qwen3:8b`**：中文与结构化输出都够用，8 GB 显存放得下。
- 显存紧或要更快：`ollama pull qwen3:4b`（约 2.5 GB），质量下降但演示够用。
- 老师提的「Qwen3.5-9B」截至现在没有公开发布版本；提交材料**按实际装的模型写**，别写没跑过的东西。

> 模型仓库 `registry.ollama.ai` 在本机实测 507 KB/s，5.2 GB ≈ 3 小时。
> 嫌慢就走第 3 节的 GGUF 导入，**ModelScope 实测 2.5 MB/s，约 30 分钟**。

---

## 3. 用本地 GGUF 绕开模型仓库（本机推荐路径）

```powershell
# 1) 从 ModelScope 下 GGUF（国内 CDN，实测 2.5 MB/s）
curl.exe -L -C - -o "$env:USERPROFILE\Downloads\Qwen3-8B-Q4_K_M.gguf" `
  "https://modelscope.cn/api/v1/models/Qwen/Qwen3-8B-GGUF/repo?Revision=master&FilePath=Qwen3-8B-Q4_K_M.gguf"

# 2) 同目录放一个 Modelfile.local（内容见下），然后导入
cd "$env:USERPROFILE\Downloads"
ollama create qwen3:8b -f Modelfile.local

# 3) 验证
ollama list
```

`Modelfile.local`：

```
FROM ./Qwen3-8B-Q4_K_M.gguf
PARAMETER num_ctx 16384
PARAMETER temperature 0.4
```

这样装出来的模型名仍然是 `qwen3:8b`，`start_local.bat` 不用改。

---

## 4. 把上下文提到 16k（不设会悄悄截断）

Ollama 默认上下文 4096 tokens，而本项目一次要喂「项目设定 + 3–8 条资料」，轻松超 4k。
**超了不会报错，只会静默截断**，表现是「模型不知道后面那条资料」。

```powershell
# 永久：系统环境变量，然后重启 Ollama（托盘退出再打开）
[Environment]::SetEnvironmentVariable('OLLAMA_CONTEXT_LENGTH','16384','User')

# 临时：本窗口内启动
$env:OLLAMA_CONTEXT_LENGTH='16384'; ollama serve
```

验证方法不是看日志，是跑自检里的上下文探测（下一节），它灌 ~8k 字符进去看会不会被拒。

---

## 5. 启动与自检

```powershell
# 一次跑完：先自检，再起界面
.\start_local.bat

# 只自检（模型还没接界面时也建议先跑）
python scripts\check_local.py
```

`check_local.py` 只查四件事，全过才算能演示：

1. **服务可达**：`/models` 与 Ollama 的 `/api/tags`；
2. **JSON 服从**：3 个 `response_format=json_object` 任务，从简单到接近真实 prompt；
3. **上下文**：约 8k 字符不被拒；
4. **速度**：整篇耗时与 tok/s —— 8B 在 8 GB 显存上大致 15–35 tok/s，低于 10 就要考虑换 4B。

结果落盘 `build/eval/local_check.json`，可以直接当「跑了什么、多快」的证据附件。

---

## 6. 采证（初赛要交的东西）

```powershell
python scripts\eval_run.py            # 来源支持率 / 待核实主张数 / 耗时与尝试次数
```

这三项是刻意选的：**都跟「核对」有关，都跟「流量」无关**。评委问转化率，答案是「不测，也不承诺」。

录屏顺序（与我们演示稿一致）：导入案例稿和验收摘要 → 生成策略 → 生成文案 → 主张核对（把「全国门店已上线」标成冲突、点开原文）→ 人工逐条确认/驳回 → 导出。

---

## 7. 出问题先看这张表

| 症状 | 原因 | 处置 |
| --- | --- | --- |
| 界面提示「降级为离线演示」 | `api_key` 为空 → `effective_mode` 自动回 mock | 确认 `CREATORFLOW_LLM_API_KEY=ollama` 已生效 |
| `check_local` 连不上 | Ollama 没起，或端口不是 11434 | `ollama serve`；或改 `CREATORFLOW_LLM_BASE_URL` |
| 模型"忘了"后面的资料 | 上下文 4096 被截断 | 第 4 节，设 16384 并重启 |
| JSON 解析失败 / 带 ```json | 小模型不守 `response_format` | 换 qwen3:8b；仍不行则 `CREATORFLOW_LLM_JSON_MODE=0` 并依赖重试 |
| 生成一篇要 3 分钟以上 | 显存不够，部分层跑在 CPU | 换 `qwen3:4b`，或关掉其他占显存的程序 |
| 显存不足报错 | 8B + 16k 上下文吃满 8 GB | 降 num_ctx 到 8192，或换 4B |

---

## 8. 边界（写进材料里，别让评委替我们发现）

- **本地模型不等于更准**：8B 的幻觉率高于 DeepSeek，只是错也错在这台机器里，且必须过人工确认。
- **换模型不改流程**：主张必须绑资料、默认「待核实」、人逐条确认才可导出——这三条与模型无关，这正是卖点。
- **视觉是可选加分**：需要读验收截图/扫描件时才上 `qwen2.5vl:7b` 并在 `.env` 里设 `CREATORFLOW_VISION_MODEL`；读不出来就如实标注「待人工核对」，不要假装读到。
- **本地处理是原型部署方式**：企业是否强制本地处理，以访谈记录为准，别替客户承诺。


## 实测记录（2026-11-04，本机 RTX 5060 Laptop 8GB / i7-14650HX / 15.6GB）

运行口径：`qwen3-8b-local`（Q4_K_M，约 5GB）+ `OLLAMA_CONTEXT_LENGTH=16384` + `CREATORFLOW_LLM_NO_THINK=1` + `CREATORFLOW_LLM_JSON_SCHEMA=1` + `CREATORFLOW_LLM_ATTACH_SOURCES=1` + 温度 0.6 + 超时 300s。

| 案例（`eval_run.py --it-cases`） | 短视频脚本 body | 社交文案 body | 主张数 | 其中挂上来源 | 来源支持率 |
|---|---|---|---|---|---|
| it_case_ok（依据齐全） | 587 字 | 317 字 | 9 | 9 | 100.0% |
| it_case_conflict（材料冲突） | 493 字 | 296 字 | 8 | 6 | 75.0% |
| it_case_missing（资料缺失） | 428 字 | 240 字 | 11 | 11 | 100.0% |
| 合计 | — | — | 28 | 26 | **92.9%** |

- 三案例总耗时 379s（策略 + 脚本 + 社交文案 + 挂来源 + 导出）；同一份代码关掉 `CREATORFLOW_LLM_ATTACH_SOURCES` 时，33 条主张**挂上来源 0 条**（0%），耗时 383s —— 差别就在这一轮。
- 挂来源是**单独一轮模型调用**（`services/claim_source_service.py`）：把主张按序号列出来问「这条是哪份资料支持的」。同样的 8B 在长提示里几乎不写来源，单独问却答得准（离线实验 4/4 命中）。挂上 ≠ 已核实：核查状态一律保持「待核实」，由人逐条确认。
- 生成速度约 **26.8 tok/s**（中位），单条脚本 43–92s，社交文案 17–35s。云端 DeepSeek 同一批案例合计 100s（每案例约 30–37s，其中策略平均要 2 次修复）。
- 云端对照：`deepseek-chat` 47 条主张 **47 条挂上（100%）**，单轮即可，不需要挂来源轮；四列完整对照见 `D:\DSH\work output\CreatorFlow-模型对账表.md`。
- **边界（必须如实写进材料）**：单次长提示下，本地 8B 会写 `claim_kind=factual` 但 `candidate_source_ids` 留空（支持率 0%）；开启挂来源轮（`CREATORFLOW_LLM_ATTACH_SOURCES=1`）后升到 **92.9%**，剩下 2 条仍落「待核实」。口径只能是「本地模型会把主张指回具体资料，指不回去的如实标待核实」，不能说「本地模型说的都对」——挂上来源只说明有资料可查，不等于资料支持这条结论。
- 试过用 Pydantic 校验强制“factual 必须带 source_ids”，8B 连续两次修复仍然给不出，导致整体生成失败，已回退——**强制引证需要更强模型或人工环节**。

## 实训机复测清单（老师要求「在实训机上选模型并做验证」）

拷过去的东西（一个 U 盘够）：

| 文件 | 大小 | 作用 |
|---|---|---|
| `Qwen3-8B-Q4_K_M.gguf` | 4.79 GB | 模型权重（`D:\DSH\work output\ollama-models\` 里那份） |
| `Modelfile.local` | 1 KB | `FROM ./Qwen3-8B-Q4_K_M.gguf` + `num_ctx 16384` + `temperature 0.4` |
| `start_local.bat` | 2 KB | 一键起（会先自检，通不过就报错退出，不会静默回 mock） |
| 整个项目目录 | ~100 MB | 不含 `.venv` 更省事，到岸再 `python -m venv` |

顺序（每步留证据）：

1. 装 Ollama（实训机若能上外网，直接官网安装包；不能就带 `OllamaSetup.exe`，1.68 GB）。
2. `ollama create qwen3-8b-local -f Modelfile.local` → `ollama list` 应看到 5.0 GB。
3. `set OLLAMA_CONTEXT_LENGTH=16384`（用户级环境变量，改完重启 Ollama）。
4. `python scripts\check_local.py --no-think` → **截图**：JSON 服从 3/3、8k 上下文可用、tok/s 数字。结果自动落 `build/eval/local_check.json`。
5. `start_local.bat` → 浏览器开 8501，用手上那三条 IT 案例走一遍，**录屏 60–90 秒**。
6. 记下这台机器的显卡型号与 tok/s，写进材料「四、在实训机上选模型并做验证」——老师要看的是实训机上的实测，不是我这台。

兜底：实训机显存 < 6 GB 就换 `Qwen3-4B-GGUF` 的 Q4_K_M（2.38 GB），`start_local.bat qwen3-4b-local` 传参即可；装不上 Ollama 就退回云端 DeepSeek 演示，但材料里要如实写「本地部署已在 X 型号机器实测，实训机待复测」。
