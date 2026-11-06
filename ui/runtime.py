"""页面共用的运行期对象：数据库连接、LLM 客户端、当前项目。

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
from services.example_service import ExampleSpec, list_examples, load_into_repo
from services.llm_factory import build_llm
from storage.repository import Repository

PROJECT_KEY = "creatorflow_project_id"


@st.cache_resource(show_spinner=False)
def repo_for(db_path: str) -> Repository:
    repo = Repository(db_path)
    repo.init()
    return repo


@st.cache_resource(show_spinner=False)
def llm_for(mode: str, base_url: str, model: str, key_fp: str, flags: str, _settings: Settings):
    """模式/地址/模型/key 指纹/本地开关 任一变化都会重建客户端。

    缓存键里只放 **key 的指纹**（sha256 前 12 位），不放 key 本身；
    参数带前导下划线的 `_settings` 不参与哈希，用来把真正要用的设置传进去
    —— 否则「换了一个 key」会被判成同一个缓存条目，继续用旧客户端。

    `flags` 是本地模型的三个开关（关思考/schema/挂来源）拼成的短指纹：
    它们不改变地址与模型名，但换一组开关就必须换成新客户端，否则点了
    「一键切到本机」之后真正跑的仍是带旧开关的那个实例。
    """
    return build_llm(_settings)


def key_fingerprint(api_key: str) -> str:
    """key 变了就要重建客户端，但 key 本身不进缓存键。"""
    if not api_key:
        return ""
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:12]


def get_repo(settings: Settings) -> Repository:
    return repo_for(str(settings.db_path))


def flag_fingerprint(settings: Settings) -> str:
    """进缓存键的"请求参数"短指纹：任何一项变了都要重建客户端（含视觉模型与超时）。

    不含密钥——密钥只以 sha256 指纹形式进 key_fp。
    """
    raw = "|".join(
        str(value)
        for value in (
            settings.llm_mode,
            settings.no_think,
            settings.json_schema,
            settings.json_mode,
            settings.attach_sources,
            settings.vision_model,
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


def selected_project_id(repo: Repository) -> str | None:
    """记住用户选中的项目；没选过时默认第一个项目，项目被删掉时自动失效。

    ① 页的下拉框本来就默认显示第一个项目，如果这里返回 None，② 页会提示
    「请先在①页新建项目」——同一次会话里两页说法打架，这是真实的体验 bug。
    """
    project_id = st.session_state.get(PROJECT_KEY)
    if project_id and repo.get_project(project_id) is not None:
        return project_id
    st.session_state.pop(PROJECT_KEY, None)
    projects = repo.list_projects()
    if not projects:
        return None
    st.session_state[PROJECT_KEY] = projects[0].id
    return projects[0].id


def set_selected_project(project_id: str) -> None:
    st.session_state[PROJECT_KEY] = project_id


def require_project(repo: Repository):
    """返回 (project_id, project)；没有选中项目时返回 (None, None)。"""
    project_id = selected_project_id(repo)
    if not project_id:
        return None, None
    project = repo.get_project(project_id)
    if project is None:
        return None, None
    return project_id, project


FLOW_TOTAL = 4


@dataclass(frozen=True)
class Journey:
    """「走到第几步」：只描述事实，不预设用户该做什么。

    done 是已经走完的步数（0–4）；next_label 是下一句该干什么的话，
    由页面自己决定放在哪（侧栏 / 页脚上方），这里不碰渲染。
    """

    done: int
    next_label: str
    next_hint: str = ""


def journey(repo: Repository) -> Journey:
    """数一遍库里现在有什么，换算成进度。

    只看「有没有」不看「好不好」：没有资料就别谈策略，这条顺序是数据本身
    决定的，不是我们编的流程。只读，不改任何状态。
    """
    project_id = selected_project_id(repo)
    if not project_id:
        return Journey(0, "先建一个项目", "① 页上半截：填名字 + 一句背景")
    if not repo.list_sources(project_id):
        return Journey(0, "加一条资料", "① 页下半截：粘贴正文、读一张图，或联网检索")
    if not repo.list_strategies(project_id):
        return Journey(1, "去 ② 生成第一版策略", "资料已经在了，策略台会按资料写")
    if not repo.list_contents(project_id):
        return Journey(2, "去 ③ 生成一版内容", "策略有了，下一步是把它写成能发的东西")
    if not repo.list_exports(project_id):
        return Journey(3, "去 ⑤ 导出", "导出会把待核实清单一起写进文件")
    return Journey(FLOW_TOTAL, "四步都走完了", "「⑤ 历史与审核记录」里能回看每次导出了什么")


def examples() -> list[ExampleSpec]:
    return list_examples()


def load_example(spec: ExampleSpec, repo: Repository) -> str:
    project = load_into_repo(spec, repo)
    set_selected_project(project.id)
    return project.id
