"""页面共用的运行期对象：数据库连接、LLM 客户端、流程进度。

Streamlit 每次交互都会重跑整个脚本，所以这里用 `st.cache_resource`
把 Repository 与 LLMClient 缓存住；数据库本身每方法开关连接，
不存在跨线程共享的游标问题。

注意分层：本模块不 import `services.llm_client`（UI 层禁止），
客户端一律经 `services.llm_factory.build_llm()` 构造。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

import streamlit as st

from config.settings import Settings
from services.example_service import demo_drafts
from services.llm_factory import build_llm
from storage.repository import Repository

SELECTED_MESSAGE = "cf_selected_message"


@st.cache_resource(show_spinner=False)
def repo_for(db_path: str) -> Repository:
    repo = Repository(db_path)
    repo.init()
    return repo


@st.cache_resource(show_spinner=False)
def llm_for(mode: str, base_url: str, model: str, key_fp: str, flags: str, _settings: Settings):
    """模式/地址/模型/key 指纹/开关 任一变化都会重建客户端。

    缓存键里只放 **key 的指纹**（sha256 前 12 位），不放 key 本身；
    参数带前导下划线的 `_settings` 不参与哈希，用来把真正要用的设置传进去
    —— 否则「换了一个 key」会被判成同一个缓存条目，继续用旧客户端。
    """
    return build_llm(_settings)


def key_fingerprint(api_key: str) -> str:
    if not api_key:
        return ""
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:12]


def get_repo(settings: Settings) -> Repository:
    return repo_for(str(settings.db_path))


def flag_fingerprint(settings: Settings) -> str:
    """进缓存键的"请求参数"短指纹：任何一项变了都要重建客户端。"""
    raw = "|".join(
        str(value)
        for value in (
            settings.llm_mode,
            settings.llm_provider,
            settings.llm_auth_style,
            settings.llm_extra_headers,
            settings.no_think,
            settings.json_schema,
            settings.json_mode,
            settings.temperature,
            settings.max_tokens,
            settings.timeout_s,
            settings.max_attempts,
            settings.backoff_base_s,
        )
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


def get_llm(settings: Settings):
    return llm_for(
        settings.effective_mode,
        settings.base_url,
        settings.model,
        key_fingerprint(settings.api_key),
        flag_fingerprint(settings),
        settings,
    )


def selected_message_id(repo: Repository) -> str | None:
    """记住用户在 ① 页选中的消息；被删掉时自动失效，回到最近一条。"""
    message_id = st.session_state.get(SELECTED_MESSAGE)
    if message_id and repo.get_message(message_id) is not None:
        return message_id
    st.session_state.pop(SELECTED_MESSAGE, None)
    messages = repo.list_messages(limit=1)
    if not messages:
        return None
    st.session_state[SELECTED_MESSAGE] = messages[0].id
    return messages[0].id


def set_selected_message(message_id: str) -> None:
    st.session_state[SELECTED_MESSAGE] = message_id


FLOW_TOTAL = 5


@dataclass(frozen=True)
class Journey:
    """「走到第几步」：只描述事实，不预设用户该做什么。"""

    done: int
    next_label: str
    next_hint: str = ""


def journey(repo: Repository) -> Journey:
    """数一遍库里现在有什么，换算成进度。

    只看「有没有」不看「好不好」：没有消息就别谈提取，这条顺序是数据本身
    决定的，不是我们编的流程。只读，不改任何状态。
    """
    if repo.count_messages() == 0:
        return Journey(0, "先导入一条消息", "① 页：粘贴 / 上传 / 载入示例")
    if repo.count_extractions() == 0:
        return Journey(1, "去 ① 跑一次 AI 提取", "有消息了，下一步让模型抽实体与关系")
    counts = repo.review_counts()
    approved = counts["entity_approved"]
    if counts["entity_needs_review"] + counts["relation_needs_review"] > 0:
        return Journey(2, "去 ② 人工审核", f"还有待审条目；已采纳 {approved} 个实体")
    if repo.graph_counts()[0] == 0:
        return Journey(3, "去 ③ 更新图谱", "审核结果还没录进图谱")
    if repo.count_exports() == 0:
        return Journey(4, "去 ④ 导出", "图谱有了，下一步是变成别人能打开的文件")
    return Journey(FLOW_TOTAL, "五步都走完了", "④ 页的历史里能回看每次导出了什么")


def load_demo(repo: Repository) -> int:
    """载入三条示例消息。返回新增条数（同一批重复载入不重复插入）。"""
    from services.ingest_service import import_messages

    drafts = demo_drafts()
    existing = {message.title for message in repo.list_messages()}
    fresh = [draft for draft in drafts if draft.title not in existing]
    if not fresh:
        return 0
    messages = import_messages(repo, fresh)
    set_selected_message(messages[0].id)
    return len(messages)
