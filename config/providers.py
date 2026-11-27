"""服务商档案：中国境内大模型与聚合平台的 OpenAI 兼容接口差异，集中在一处。

**为什么需要这一层**

项目原先只认一条路径假设：`base_url + "/chat/completions"`，且默认服务商是
DeepSeek。接第二家时就暴露出三类问题，而且它们都不在网络层，而在"协议方言"层：

1. **地址形状不同**：硅基流动、Kimi、混元是 `…/v1`；智谱是 `…/api/paas/v4`；
   火山方舟是 `…/api/v3`；通义是 `…/compatible-mode/v1`。用户把地址填成
   `https://api.siliconflow.cn`（漏 `/v1`）或直接粘贴了带 `/chat/completions`
   的完整地址，都会得到 404——而 404 的报错文本看起来很像"模型名写错了"。
2. **可选参数支持面不同**：`response_format` 在 MiniMax、讯飞星火上根本不接受，
   在通义/混元上则要求提示词里出现 "json" 字样；`temperature` 在智谱、阶跃的
   部分推理模型上不支持。这些差异不会体现在 `/models` 里，只能靠"发一次、看报错、
   降级重发"来发现，因此需要一份**能力声明**作为首次尝试的依据。
3. **鉴权与附加头不同**：主流是 `Authorization: Bearer`，但 Azure 风格网关用
   `api-key`，OpenRouter 认 `HTTP-Referer` / `X-Title`。

**设计口径**

- 这里只放**纯数据**与**纯函数**（无 httpx、无日志、无 Settings），所以
  `config.settings` 可以 import 它而不产生循环依赖，`services/` 三处调用方
  （llm_client / llm_probe / vision_service）也能共用同一份判断。
- 能力用三值 `yes / no / unknown`，**不把"不确定"当成"不支持"**：不知道就先发，
  被拒了再降级。反过来（不确定就阉割）会让本来能用的服务商白白退化。
- 模型 id 只作"拉不到 `/models` 时的兜底候选"，不做硬编码契约——模型名由服务商
  决定且更换频繁，界面以真实清单与手填为准。这一点与 `llm_probe.list_models`
  的注释口径一致。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal
from urllib.parse import SplitResult, urlsplit, urlunsplit

__all__ = [
    "AUTH_STYLES",
    "Capability",
    "ProviderProfile",
    "PROVIDERS",
    "PROVIDER_KEYS",
    "auth_headers",
    "detect_provider",
    "get_provider",
    "normalize_base_url",
    "parse_extra_headers",
    "profile_of",
    "provider_choices",
]

# 能力三态：yes=确认支持，no=确认不支持（别发），unknown=不知道（先发，被拒再降级）
Capability = Literal["yes", "no", "unknown"]
# 鉴权头形状。`bearer` 覆盖国内绝大多数厂商；另外两种是 Azure 风格网关的常见写法。
AuthStyle = Literal["bearer", "api-key", "x-api-key", "none"]

AUTH_STYLES: tuple[str, ...] = ("bearer", "api-key", "x-api-key", "none")

# 用户误把"完整请求地址"粘进 base_url 时，需要剥掉的尾巴。
# 顺序有意义：先长后短，避免 `/completions` 抢先把 `/chat/completions` 截成 `/chat`。
_ENDPOINT_TAILS: tuple[str, ...] = (
    "/chat/completions",
    "/completions",
    "/responses",
    "/embeddings",
)

# 版本段：`v1` `v4` `v1beta` `v3.5` 这类。用整段匹配，避免把 `/village` 当成版本。
_VERSION_SEGMENT = re.compile(r"v\d+(?:\.\d+)?(?:beta\d*|alpha\d*)?", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class ProviderProfile:
    """一家服务商的接口方言。字段全部有默认值，新增服务商只写关心的那几项。"""

    key: str
    label: str
    # 规范 base_url：含版本路径、不含 `/chat/completions`。地址规范化以它为准。
    base_url: str
    # 拉不到 `/models` 时给界面用的兜底候选（不是契约，随时可能过时）。
    chat_models: tuple[str, ...] = ()
    vision_models: tuple[str, ...] = ()
    auth_style: AuthStyle = "bearer"
    # `response_format={"type":"json_object"}`
    json_object: Capability = "unknown"
    # `response_format={"type":"json_schema", ...}`：支持面比 json_object 窄得多。
    json_schema: Capability = "unknown"
    # 用 json_object 时提示词里必须出现 "json" 字样，否则服务端 400。
    # 通义、混元、DeepSeek 三家都有这个要求，措辞不同但都能用关键词命中。
    needs_json_keyword: bool = False
    temperature: Capability = "yes"
    # 单次输出上限（token）。None = 未知，不设限。
    max_output_tokens: int | None = None
    extra_headers: tuple[tuple[str, str], ...] = ()
    # 可用于识别的 host；为空时用 base_url 的 host。
    hosts: tuple[str, ...] = ()
    doc_url: str = ""
    note: str = ""

    @property
    def path(self) -> str:
        """规范 base_url 的路径部分，例如 `/api/paas/v4`；根路径返回空串。"""
        path = urlsplit(self.base_url).path.rstrip("/")
        return "" if path == "/" else path

    @property
    def host(self) -> str:
        return (urlsplit(self.base_url).hostname or "").lower()

    @property
    def known_hosts(self) -> tuple[str, ...]:
        """可识别 host 列表：显式声明的优先，否则用 base_url 的 host。"""
        if self.hosts:
            return self.hosts
        return (self.host,) if self.host else ()


PROVIDERS: tuple[ProviderProfile, ...] = (
    ProviderProfile(
        key="auto",
        label="自动识别（按地址判断）",
        base_url="",
        note="不指定服务商，按接口地址的域名推断；推断不出就按最保守的能力发请求。",
    ),
    ProviderProfile(
        key="deepseek",
        label="DeepSeek 深度求索",
        base_url="https://api.deepseek.com/v1",
        chat_models=("deepseek-chat", "deepseek-reasoner"),
        json_object="yes",
        json_schema="no",
        needs_json_keyword=True,
        max_output_tokens=8192,
        doc_url="https://api-docs.deepseek.com/",
        note="官方说 json_object 需提示词含 json 字样；json_schema 不支持。",
    ),
    ProviderProfile(
        key="siliconflow",
        label="硅基流动 SiliconFlow",
        base_url="https://api.siliconflow.cn/v1",
        chat_models=("deepseek-ai/DeepSeek-V3", "Qwen/Qwen2.5-72B-Instruct"),
        vision_models=("Qwen/Qwen2.5-VL-72B-Instruct",),
        json_object="unknown",
        json_schema="unknown",
        doc_url="https://docs.siliconflow.cn/",
        note="模型 id 必须带组织前缀并保持原大小写（以模型广场为准）。",
    ),
    ProviderProfile(
        key="zhipu",
        label="智谱 GLM（BigModel）",
        base_url="https://open.bigmodel.cn/api/paas/v4",
        chat_models=("glm-4-plus", "glm-4-flash"),
        vision_models=("glm-4v-plus",),
        json_object="yes",
        json_schema="no",
        temperature="unknown",
        doc_url="https://open.bigmodel.cn/dev/api",
        note="路径是 /api/paas/v4，不是 /v1；部分推理模型不接受 temperature。",
    ),
    ProviderProfile(
        key="moonshot",
        label="月之暗面 Kimi",
        base_url="https://api.moonshot.cn/v1",
        chat_models=("moonshot-v1-8k", "moonshot-v1-32k"),
        vision_models=("moonshot-v1-8k-vision-preview",),
        json_object="yes",
        json_schema="no",
        doc_url="https://platform.moonshot.cn/docs",
    ),
    ProviderProfile(
        key="dashscope",
        label="通义千问（阿里云百炼）",
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        chat_models=("qwen-plus", "qwen-max", "qwen-turbo"),
        vision_models=("qwen-vl-plus", "qwen-vl-max"),
        json_object="yes",
        json_schema="unknown",
        needs_json_keyword=True,
        doc_url="https://help.aliyun.com/zh/model-studio/",
        note="路径含 compatible-mode；json_object 必须带 json 关键词；"
        "开启 thinking 时不能同时用 response_format。",
    ),
    ProviderProfile(
        key="ark",
        label="火山方舟（豆包）",
        base_url="https://ark.cn-beijing.volces.com/api/v3",
        chat_models=("doubao-pro-32k", "doubao-lite-32k"),
        vision_models=("doubao-vision-pro-32k",),
        json_object="yes",
        json_schema="unknown",
        doc_url="https://www.volcengine.com/docs/82379",
        note="路径是 /api/v3；model 通常要填推理接入点 ID（ep- 开头）或带版本号的模型名。",
    ),
    ProviderProfile(
        key="qianfan",
        label="百度千帆（文心一言）",
        base_url="https://qianfan.baidubce.com/v2",
        chat_models=("ernie-4.0-8k", "ernie-4.0-turbo-8k", "ernie-3.5-8k"),
        json_object="yes",
        json_schema="no",
        temperature="unknown",
        doc_url="https://cloud.baidu.com/doc/WENXINWORKSHOP/",
        note="v2 才是 OpenAI 兼容层；temperature 取值范围与 OpenAI 不同（(0,1]）。",
    ),
    ProviderProfile(
        key="hunyuan",
        label="腾讯混元",
        base_url="https://api.hunyuan.cloud.tencent.com/v1",
        chat_models=("hunyuan-turbos-latest", "hunyuan-lite"),
        vision_models=("hunyuan-vision",),
        json_object="yes",
        json_schema="no",
        needs_json_keyword=True,
        doc_url="https://cloud.tencent.com/document/product/1729",
    ),
    ProviderProfile(
        key="minimax",
        label="MiniMax 稀宇",
        base_url="https://api.minimaxi.com/v1",
        chat_models=("abab6.5s-chat",),
        json_object="no",
        json_schema="no",
        hosts=("api.minimaxi.com", "api.minimax.chat", "api.minimax.io"),
        doc_url="https://platform.minimaxi.com/document",
        note="不接受 response_format：本项目会自动去掉该参数重发，靠提示词约束 JSON。",
    ),
    ProviderProfile(
        key="stepfun",
        label="阶跃星辰 StepFun",
        base_url="https://api.stepfun.com/v1",
        chat_models=("step-2-16k", "step-1-8k"),
        vision_models=("step-1v-8k",),
        json_object="unknown",
        json_schema="unknown",
        temperature="unknown",
        doc_url="https://platform.stepfun.com/docs",
        note="step-1 系列不支持 temperature。",
    ),
    ProviderProfile(
        key="lingyi",
        label="零一万物 Yi",
        base_url="https://api.lingyiwanwu.com/v1",
        chat_models=("yi-large", "yi-medium"),
        vision_models=("yi-vision",),
        json_object="unknown",
        json_schema="unknown",
        doc_url="https://platform.lingyiwanwu.com/docs",
    ),
    ProviderProfile(
        key="baichuan",
        label="百川智能",
        base_url="https://api.baichuan-ai.com/v1",
        chat_models=("Baichuan4", "Baichuan3-Turbo"),
        json_object="unknown",
        json_schema="no",
        doc_url="https://platform.baichuan-ai.com/docs",
    ),
    ProviderProfile(
        key="spark",
        label="讯飞星火",
        base_url="https://spark-api-open.xf-yun.com/v1",
        chat_models=("generalv3.5", "4.0Ultra"),
        json_object="no",
        json_schema="no",
        doc_url="https://www.xfyun.cn/doc/spark/",
        note="HTTP 兼容层不接受 response_format：自动降级为提示词约束。",
    ),
    ProviderProfile(
        key="sensenova",
        label="商汤日日新 SenseNova",
        base_url="https://api.sensenova.cn/compatible-mode/v1",
        chat_models=("SenseChat-5",),
        vision_models=("SenseChat-Vision",),
        json_object="unknown",
        json_schema="unknown",
        doc_url="https://platform.sensenova.cn/doc",
    ),
    ProviderProfile(
        key="openrouter",
        label="OpenRouter（聚合）",
        base_url="https://openrouter.ai/api/v1",
        chat_models=("openai/gpt-4o-mini", "anthropic/claude-3.5-sonnet"),
        extra_headers=(
            ("HTTP-Referer", "https://creatorflow.local"),
            ("X-Title", "CreatorFlow"),
        ),
        json_object="unknown",
        json_schema="unknown",
        doc_url="https://openrouter.ai/docs",
        note="带上 Referer/Title 才能在榜单里归属你的应用（不带也能调）。",
    ),
    ProviderProfile(
        key="ollama",
        label="本机 Ollama（离线）",
        base_url="http://127.0.0.1:11434/v1",
        # 只给一个已知可用的名字（与 llm_probe.LOCAL_DEFAULT_MODELS[0] 同源）：
        # 列一堆"可能有"的模型名，用户选了就 404，比空着更差。
        chat_models=("qwen3-8b-local",),
        json_object="yes",
        json_schema="yes",
        temperature="yes",
        # 刻意不登记 hosts：本机 11434 上跑的也可能是 vLLM / LM Studio / 自建网关，
        # 把 127.0.0.1 一律当成 Ollama 会让"支持 json_schema"这个假设悄悄外溢。
        # 走「切到本机」按钮显式选 ollama 时才用这套能力。
        doc_url="https://github.com/ollama/ollama/blob/main/docs/openai.md",
        note="支持 response_format=json_schema 做语法约束解码，是本地小模型写对字段的关键。",
    ),
    ProviderProfile(
        key="custom",
        label="自定义 / 中转网关",
        base_url="",
        note="任何 OpenAI 兼容地址。地址不带版本段时自动补 /v1；能力一律「先试再降级」。",
    ),
)

PROVIDER_KEYS: tuple[str, ...] = tuple(profile.key for profile in PROVIDERS)

_BY_KEY: dict[str, ProviderProfile] = {profile.key: profile for profile in PROVIDERS}


def _build_host_index() -> dict[str, str]:
    """host → provider key。先写入者优先（`auto`/`custom` 没有 host，不占位）。"""
    index: dict[str, str] = {}
    for profile in PROVIDERS:
        for host in profile.known_hosts:
            index.setdefault(host.lower(), profile.key)
    return index


_HOST_INDEX: dict[str, str] = _build_host_index()


def get_provider(key: str | None) -> ProviderProfile | None:
    """按 key 取档案；`auto` / 空 / 未知 key 一律返回 None（= 不做服务商假设）。"""
    if not key:
        return None
    return _BY_KEY.get(key.strip().lower())


def profile_of(key: str | None) -> ProviderProfile:
    """取档案，未知 key 回落到 `custom`。给"需要一份确定档案"的地方用。"""
    return get_provider(key) or _BY_KEY["custom"]


def provider_choices() -> tuple[ProviderProfile, ...]:
    """界面下拉用的顺序：自动 → 国内厂商 → 聚合/本机 → 自定义（注册表原序）。"""
    return PROVIDERS


def detect_provider(url: str) -> str:
    """按 host 反推服务商 key；认不出返回 `custom`。

    只比 host（精确匹配），不做子串匹配：`https://evil.com/api.deepseek.com`
    这种地址不该被当成 DeepSeek。
    """
    host = _host_of(url)
    if not host:
        return "custom"
    if host in _HOST_INDEX:
        return _HOST_INDEX[host]
    return "custom"


def _host_of(url: str) -> str:
    raw = (url or "").strip()
    if not raw:
        return ""
    try:
        parsed = urlsplit(raw if "://" in raw else f"//{raw}")
    except ValueError:
        return ""
    return (parsed.hostname or "").lower()


def _looks_versioned(path: str) -> bool:
    """路径最后一段是不是版本号（`/v1`、`/api/paas/v4`、`/compatible-mode/v1`）。

    只看最后一段：`/v1/foo` 不算——那多半是用户自己拼错的资源路径，不该被当成
    "已经到版本层"而放弃规范化。
    """
    if not path or path == "/":
        return False
    last = [part for part in path.split("/") if part]
    if not last:
        return False
    return bool(_VERSION_SEGMENT.fullmatch(last[-1]))


def _rebuild(parsed: SplitResult, path: str) -> str:
    return urlunsplit((parsed.scheme, parsed.netloc, path, parsed.query, parsed.fragment))


def _dedupe_version(url: str) -> str:
    """`…/v1/v1` → `…/v1`。重复粘贴 /v1 是最常见的复制粘贴事故。"""
    parsed = urlsplit(url)
    parts = parsed.path.rstrip("/").split("/")
    if len(parts) >= 2 and parts[-1] and parts[-1].lower() == parts[-2].lower():
        if _VERSION_SEGMENT.fullmatch(parts[-1]):
            return _rebuild(parsed, "/".join(parts[:-1]))
    return url


def normalize_base_url(url: str, *, provider_key: str | None = None) -> str:
    """把用户填的接口地址整理成"能直接拼 `/chat/completions`"的形状。

    处理四类真实事故（都来自用户实测，不是假想）：

    1. 漏写 `/v1`：`https://api.siliconflow.cn` → `…/v1`（按服务商档案补，认不出补 `/v1`）；
    2. 粘了完整请求地址：`…/v1/chat/completions` → `…/v1`；
    3. 重复版本段：`…/v1/v1` → `…/v1`；
    4. 尾部多余斜杠：`…/v1/` → `…/v1`。

    **不做的事**：没有 scheme 时原样返回。补 `https://` 会把一个明确的配置错误
    伪装成"能连但连不上"，反而让 `_parse_base_url` 的报错失去线索。
    """
    raw = (url or "").strip()
    if not raw or "://" not in raw:
        return raw

    raw = raw.rstrip("/")
    lowered = raw.lower()
    for tail in _ENDPOINT_TAILS:
        if lowered.endswith(tail):
            raw = raw[: -len(tail)].rstrip("/")
            break

    raw = _dedupe_version(raw)
    parsed = urlsplit(raw)
    path = parsed.path.rstrip("/")

    # 已经带版本段：只做清理，不再加路径（避免 `/api/paas/v4` 被补成两层）。
    if _looks_versioned(path):
        return _rebuild(parsed, path)

    # 用户明确写了自定义资源路径（非空、非版本段）：保留，不动。写错了他自己看得见。
    if path not in ("", "/"):
        return _rebuild(parsed, path)

    key = provider_key or detect_provider(raw)
    profile = get_provider(key)
    suffix = (profile.path if profile and profile.key not in ("auto", "custom") else "") or "/v1"
    return _rebuild(parsed, path + suffix if path else suffix)


def parse_extra_headers(raw: str) -> tuple[tuple[str, str], ...]:
    """解析 `CREATORFLOW_LLM_EXTRA_HEADERS`：`k1:v1,k2:v2`。

    用逗号分隔、冒号分键值（不用 JSON：环境变量里写 JSON 引号很容易被 shell 吃掉）。
    键值任一侧为空则跳过；值里允许出现冒号（只按第一个冒号切）。
    """
    out: list[tuple[str, str]] = []
    for chunk in (raw or "").split(","):
        item = chunk.strip()
        if not item or ":" not in item:
            continue
        name, _, value = item.partition(":")
        name = name.strip()
        value = value.strip()
        if name and value:
            out.append((name, value))
    return tuple(out)


def auth_headers(
    profile: ProviderProfile | None,
    api_key: str,
    *,
    style_override: str = "",
    extra: tuple[tuple[str, str], ...] = (),
) -> dict[str, str]:
    """按服务商方言拼认证头。

    `style_override` 来自 `CREATORFLOW_LLM_AUTH_STYLE`：给"服务商档案没收录、
    但网关偏偏要 `api-key`"的情况留一条不改代码的出路。

    密钥只出现在返回的字典里，本函数不写日志、不拼错误文本。
    """
    style = (style_override or (profile.auth_style if profile else "bearer")).strip().lower()
    if style not in AUTH_STYLES:
        style = "bearer"

    headers: dict[str, str] = {"Content-Type": "application/json"}
    if api_key and style == "api-key":
        headers["api-key"] = api_key
    elif api_key and style == "x-api-key":
        headers["x-api-key"] = api_key
    elif api_key and style == "bearer":
        headers["Authorization"] = f"Bearer {api_key}"
    # style == "none"：本机引擎不需要认证头。

    for name, value in (*((profile.extra_headers) if profile else ()), *extra):
        headers[name] = value
    return headers
