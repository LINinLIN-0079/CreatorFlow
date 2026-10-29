"""页面 ① 项目与资料。

一个项目 = 一次传播任务。这里的输入质量直接决定后面能不能「不编造」：
资料越具体，模型能引用的事实越多，标成「待核实」的就越少。
"""

from __future__ import annotations

import streamlit as st

from config.settings import Settings
from core.enums import ProjectType
from core.ids import new_id, utcnow
from core.schemas import Project, SourceDocument
from ui.common import footer, page_header, mode_banner
from ui.runtime import (
    examples,
    get_repo,
    load_example,
    selected_project_id,
    set_selected_project,
)

VERSION = "0.1.0"

TYPE_LABEL = {
    ProjectType.intangible_heritage: "非遗 · 技艺/传承",
    ProjectType.local_tourism: "文旅 · 目的地/活动",
    ProjectType.cultural_product: "文创 · 产品/联名",
    ProjectType.other: "其他",
}


def _project_form(settings: Settings, repo) -> None:
    with st.form("new_project", clear_on_submit=True):
        name = st.text_input("项目名称 *", placeholder="例如：博山琉璃体验课 秋季推广")
        project_type = st.selectbox(
            "项目类型 *", list(ProjectType), format_func=lambda t: TYPE_LABEL[t]
        )
        background = st.text_area("背景", height=90, placeholder="这次传播的由来、当前状态")
        goals = st.text_area("目标", height=90, placeholder="希望受众知道/记住/做什么")
        audiences = st.text_input("目标受众", placeholder="例如：25–35 岁亲子家庭，济南周边")
        platforms = st.text_input("平台", placeholder="例如：抖音、小红书、视频号")
        tone = st.text_input("语感", placeholder="例如：克制、具体、不夸张")
        constraints = st.text_area(
            "约束", height=80, placeholder="不能说什么、必须注明什么、预算与档期"
        )
        submitted = st.form_submit_button("创建项目", type="primary")

    if not submitted:
        return
    if not name.strip():
        st.error("项目名称不能为空")
        return
    try:
        project = Project(
            id=new_id("project"),
            name=name.strip(),
            project_type=project_type,
            background=background.strip(),
            goals=goals.strip(),
            audiences=audiences.strip(),
            platforms=platforms.strip(),
            tone=tone.strip(),
            content_constraints=constraints.strip(),
            created_at=utcnow(),
            updated_at=utcnow(),
        )
        repo.create_project(project)
    except Exception as exc:  # pydantic 校验或库约束
        st.error(f"创建失败：{exc}")
        return
    set_selected_project(project.id)
    st.success(f"项目「{project.name}」已创建，接着往下录入资料吧。")
    st.rerun()


def _source_form(repo, project_id: str) -> None:
    with st.form("new_source", clear_on_submit=True):
        cols = st.columns([1, 2])
        source_id = cols[0].text_input(
            "资料编号 *", placeholder="S4", help="字母/数字/下划线/短横线，1–32 位；生成内容时靠它引用"
        )
        title = cols[1].text_input("资料标题 *", placeholder="例如：琉璃烧制工序说明（馆方提供）")
        content = st.text_area(
            "资料正文 *",
            height=160,
            placeholder="把原文或整理后的要点贴进来。越具体越好：时间、价格、工序、规格、限制条件。",
        )
        submitted = st.form_submit_button("添加资料")

    if not submitted:
        return
    try:
        repo.add_source(
            SourceDocument(
                project_id=project_id,
                source_id=source_id.strip(),
                title=title.strip(),
                content=content.strip(),
                source_type="user_provided",
                is_demo_data=False,
                created_at=utcnow(),
            )
        )
    except Exception as exc:
        st.error(f"添加失败：{exc}")
        return
    st.success(f"资料 {source_id} 已添加")
    st.rerun()


def _render_project(repo, project) -> None:
    st.subheader(f"当前项目：{project.name}")
    st.caption(
        f"{TYPE_LABEL.get(project.project_type, project.project_type)} · "
        f"创建于 {project.created_at:%Y-%m-%d %H:%M}"
    )

    info_rows = [
        ("背景", project.background or "—"),
        ("目标", project.goals or "—"),
        ("目标受众", project.audiences or "—"),
        ("平台", project.platforms or "—"),
        ("语感", project.tone or "—"),
        ("约束", project.content_constraints or "—"),
    ]
    with st.expander("项目信息（背景越具体，生成越少空话）", expanded=False):
        st.markdown(
            "\n".join(f"- **{k}**：{v}" for k, v in info_rows)
        )

    sources = repo.list_sources(project.id)
    st.markdown(f"### 资料（{len(sources)} 条）")
    if not sources:
        st.warning(
            "还没有资料。**没有资料来源，生成出来的每一句话都只能是「待核实」**——"
            "这不是系统的毛病，是资料优先原则的必然结果。"
        )
    else:
        st.dataframe(
            [
                {
                    "编号": s.source_id,
                    "标题": s.title,
                    "字数": len(s.content),
                    "演示数据": "是" if s.is_demo_data else "否",
                }
                for s in sources
            ],
            width="stretch",
            hide_index=True,
        )

    with st.expander("＋ 添加一条资料", expanded=not sources):
        _source_form(repo, project.id)

    if any(s.is_demo_data for s in sources):
        st.caption(
            "⚠️ 本项目含演示资料（虚构）。正式对外展示前请替换为真实资料，"
            "或保留演示标识——把虚构资料当真实调研是明令禁止的。"
        )


def render(settings: Settings) -> None:
    page_header(
        "项目与资料",
        "先有资料，再有内容。三场景共用一套工作流，差别只在资料与审核重点",
        icon="①",
    )
    mode_banner(settings)
    repo = get_repo(settings)

    projects = repo.list_projects()
    st.divider()

    if projects:
        labels = {p.id: f"{p.name}（{TYPE_LABEL.get(p.project_type, p.project_type)}）" for p in projects}
        current = selected_project_id(repo) or projects[0].id
        index = list(labels).index(current) if current in labels else 0
        choice = st.selectbox(
            "当前项目", list(labels), index=index, format_func=lambda pid: labels[pid]
        )
        if choice != current:
            set_selected_project(choice)
            st.rerun()
        _render_project(repo, repo.get_project(choice))
    else:
        st.info("还没有项目。可以从下面三个演示示例开始，也可以新建一个空白项目。")

    st.divider()
    with st.expander("从演示示例开始（三场景，同一个引擎）", expanded=not projects):
        st.caption(
            "示例资料全部是标注过的虚构内容，只为演示流程；"
            "换成你自己的资料，走的是一模一样的路径。"
        )
        for spec in examples():
            cols = st.columns([3, 1])
            cols[0].markdown(f"**{spec.display_name}**  \n{spec.disclaimer}")
            if cols[1].button("载入", key=f"load_{spec.key}"):
                load_example(spec, repo)
                st.rerun()

    with st.expander("新建空白项目", expanded=not projects):
        _project_form(settings, repo)

    footer(settings, VERSION)
