"""页面共用的运行期对象：数据库连接、LLM 客户端、当前项目。

Streamlit 每次交互都会重跑整个脚本，所以这里用 `st.cache_resource`
把 Repository 与 LLMClient 缓存住；数据库本身每方法开关连接，
不存在跨线程共享的游标问题。

注意分层：本模块不 import `services.llm_client`（UI 层禁止），
客户端一律经 `services.llm_factory.build_llm()` 构造。
"""

from __future__ import annotations

import streamlit as st

from config.settings import Settings, load_settings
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
def llm_for(mode: str, base_url: str, model: str, has_key: bool):
    """模式/地址/模型/有没有 key 任一变化都会重建客户端。"""
    return build_llm(load_settings())


def get_repo(settings: Settings) -> Repository:
    return repo_for(str(settings.db_path))


def get_llm(settings: Settings):
    return llm_for(
        settings.effective_mode, settings.base_url, settings.model, bool(settings.api_key)
    )


def selected_project_id(repo: Repository) -> str | None:
    """记住用户在上一个页面选中的项目；项目被删掉时自动失效。"""
    project_id = st.session_state.get(PROJECT_KEY)
    if project_id and repo.get_project(project_id) is None:
        st.session_state.pop(PROJECT_KEY, None)
        return None
    return project_id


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


def examples() -> list[ExampleSpec]:
    return list_examples()


def load_example(spec: ExampleSpec, repo: Repository) -> str:
    project = load_into_repo(spec, repo)
    set_selected_project(project.id)
    return project.id
