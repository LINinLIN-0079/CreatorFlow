"""页面 ① 项目与资料。

一个项目 = 一次传播任务。这里的输入质量直接决定后面能不能「不编造」：
资料越具体，模型能引用的事实越多，标成「待核实」的就越少。
"""

from __future__ import annotations

import re

import streamlit as st

from config.settings import Settings
from core.enums import ProjectType
from core.ids import new_id, utcnow
from core.schemas import Project, SourceDocument
from services.research_service import ResearchError, ResearchResult, run_research
from services.search_service import SearchError, SearchHit, search_web
from services.vision_service import VisionError, analyze_image, guess_title
from ui.common import footer, page_header, mode_banner
from ui.runtime import (
    examples,
    get_llm,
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

SESSION_IMAGE = "cf_image_result"
SESSION_SEARCH = "cf_search_hits"
SESSION_RESEARCH = "cf_research_result"

_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]")


def _next_source_id(repo, project_id: str) -> str:
    """按项目内现有编号推一个下一个（S1 → S2 …）。人仍然可以改。"""
    used = {sid.upper() for sid in repo.source_ids(project_id)}
    n = 1
    while f"S{n}" in used:
        n += 1
    return f"S{n}"


def _add_source(repo, project_id: str, *, source_id: str, title: str, content: str, source_type: str) -> None:
    repo.add_source(
        SourceDocument(
            project_id=project_id,
            source_id=source_id.strip(),
            title=title.strip(),
            content=content.strip(),
            source_type=source_type,
            is_demo_data=False,
            created_at=utcnow(),
        )
    )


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


def _image_panel(settings: Settings, repo, project_id: str) -> None:
    """导入图片 → 视觉模型转录 → 人确认后入库。

    为什么要"确认"这一步：读图会看错（反光、字体小、手写）。系统能做的就是
    把它读到的**原文**摆出来让人核对，核对过才算资料——这与"事实必须由人确认"
    是同一条原则，只是发生在更早的一环。
    """
    st.caption(
        "把包装标签、价格牌、活动海报、手写笔记拍下来就能变成资料。"
        "识别由**视觉模型**完成（左侧「模型连接」里可选模型），识别结果**必须你核对过**才入库。"
    )
    upload = st.file_uploader(
        "选择一张图片（png / jpg / webp，≤5 MB）",
        type=("png", "jpg", "jpeg", "webp"),
        key="cf_image_upload",
    )
    note = st.text_input(
        "补充说明（可选）",
        key="cf_image_note",
        placeholder="例如：这是门店价签，只看价格和规格",
    )

    col_a, col_b = st.columns([1, 2])
    run = col_a.button("让 AI 读这张图", type="primary", disabled=upload is None, width="stretch")

    if run and upload is not None:
        name = _SAFE_NAME.sub("_", upload.name)[:80] or "upload.png"
        target = settings.upload_dir / f"{new_id('source')}_{name}"
        settings.upload_dir.mkdir(parents=True, exist_ok=True)
        target.write_bytes(upload.getbuffer())
        with st.spinner("正在读图…（首次调用可能要十几秒）"):
            try:
                analysis = analyze_image(settings, image_path=target, note=note)
            except VisionError as exc:
                st.session_state[SESSION_IMAGE] = None
                st.error(exc.message_zh)
            else:
                st.session_state[SESSION_IMAGE] = {
                    "project_id": project_id,
                    "filename": upload.name,
                    "model": analysis.model,
                    "latency_ms": analysis.latency_ms,
                    "text": analysis.text,
                }

    result = st.session_state.get(SESSION_IMAGE)
    if not result or result.get("project_id") != project_id:
        return

    st.success(
        f"读完了（模型 `{result['model']}`，{result['latency_ms']} ms）。下面是它看到的内容，请你核对。"
    )
    source_id = st.text_input("资料编号", value=_next_source_id(repo, project_id), key="cf_image_sid")
    title = st.text_input("资料标题", value=guess_title(result["filename"]), key="cf_image_title")
    content = st.text_area("识别结果（可改，改完才是你认的版本）", value=result["text"], height=260, key="cf_image_text")
    if st.button("确认入库", type="primary", key="cf_image_commit"):
        if not content.strip():
            st.error("内容不能为空")
        else:
            try:
                _add_source(
                    repo,
                    project_id,
                    source_id=source_id,
                    title=title or guess_title(result["filename"]),
                    content=content,
                    source_type="image_analysis",
                )
            except Exception as exc:  # noqa: BLE001 - 约束冲突等，直接告诉人
                st.error(f"入库失败：{exc}")
            else:
                st.session_state[SESSION_IMAGE] = None
                st.success(f"资料 {source_id} 已入库（来源类型：图片识别）")
                st.rerun()


def _search_panel(settings: Settings, repo, project_id: str) -> None:
    """联网检索 → 候选列表 → 人勾选 → 入库。"""
    if not settings.search_enabled:
        # 两种"没开"要分开说：服务选成"关闭"，还是选了服务但没点应用/缺端点。
        if settings.search_provider == "none":
            st.caption(
                "联网检索未开启（当前服务选为「关闭（不联网）」）。"
                "需要的话在左侧「模型连接 → 检索服务」选一个服务即可——**下拉选完就生效**，"
                "不用再点「应用」（端点留空会自动用服务商默认地址）。"
                "**不开启也能继续**：用上方的『添加一条资料』把查到的内容粘贴进来，"
                "效果一样，区别只是谁去点那次搜索。"
            )
        else:
            st.warning(
                f"已选「{settings.search_provider}」检索，但没有可用的端点——"
                "端点留空会自动用服务商默认地址，所以通常点一次「应用」就好；"
                "如果是自定义服务，请在「检索端点」里手填完整 URL。"
            )
    else:
        st.caption(
            f"检索服务：`{settings.search_provider}` · 端点 `{settings.search_endpoint_resolved}`。"
            "返回的是**候选**，勾选哪些由你决定——系统不会拿检索结果冒充「市场研究」。"
        )
        query = st.text_input("检索关键词", key="cf_search_query", placeholder="例如：淄博 琉璃 体验课 价格 2026")
        if st.button("检索", type="primary", key="cf_search_run", disabled=not query.strip()):
            with st.spinner("正在检索…"):
                try:
                    outcome = search_web(settings, query)
                except SearchError as exc:
                    st.session_state[SESSION_SEARCH] = None
                    st.error(exc.message_zh)
                else:
                    st.session_state[SESSION_SEARCH] = {
                        "project_id": project_id,
                        "query": query,
                        "hits": outcome.hits,
                        "note": outcome.note,
                        "latency_ms": outcome.latency_ms,
                    }
                    if not outcome.hits:
                        st.warning(outcome.note or "没有检索到结果。")

    # 候选列表独立于上面那块渲染：会话里已有候选时（例如刚检索完、或从别处载入），
    # 即使此刻检索是关闭的，也应让人把已选中的东西入库完。
    stored = st.session_state.get(SESSION_SEARCH)
    if not stored or stored.get("project_id") != project_id or not stored.get("hits"):
        return

    hits: tuple[SearchHit, ...] = stored["hits"]
    st.markdown(f"**{len(hits)} 条候选**（{stored['latency_ms']} ms）——勾选后点下方按钮入库：")
    checks: list[tuple[int, bool]] = []
    for index, hit in enumerate(hits):
        checked = st.checkbox(f"{index + 1}. {hit.title or hit.url}", key=f"cf_hit_{project_id}_{index}")
        if hit.snippet:
            st.caption(hit.snippet[:300] + ("…" if len(hit.snippet) > 300 else ""))
        if hit.url:
            st.caption(f"来源：{hit.url}")
        checks.append((index, checked))

    if st.button("把勾选的加入资料", key="cf_search_commit"):
        selected = [hits[i] for i, ok in checks if ok]
        if not selected:
            st.warning("一条都没勾选。")
            return
        base = _next_source_id(repo, project_id)
        start = int(base[1:]) if base[1:].isdigit() else 1
        added = 0
        for offset, hit in enumerate(selected):
            sid = f"S{start + offset}"
            try:
                _add_source(
                    repo,
                    project_id,
                    source_id=sid,
                    title=hit.title or f"检索结果 {sid}",
                    content=hit.as_source_text(),
                    source_type="web_search",
                )
            except Exception as exc:  # noqa: BLE001
                st.error(f"资料 {sid} 入库失败：{exc}")
                break
            added += 1
        if added:
            st.session_state[SESSION_SEARCH] = None
            st.success(f"已入库 {added} 条检索资料（来源类型：联网检索）")
            st.rerun()


def _research_panel(settings: Settings, repo, project, sources) -> None:
    """AI 查资料：拆检索词 → 抓正文 → 总结 → 人改完入库（一条资料，带出处表）。"""
    if not settings.search_enabled:
        st.caption(
            "这一步需要联网检索：到左侧「模型连接 → 检索服务」选一个服务（下拉选完就生效）。"
            "不开也能用上面的「联网检索候选资料」或「添加一条资料」。"
        )
        return

    question = st.text_input(
        "要查什么（一句话，越具体越好）",
        key=f"cf_research_q_{project.id}",
        placeholder="例如：博山琉璃体验课的价格、时长和预约方式",
    )
    col1, col2 = st.columns(2)
    with col1:
        per_query = st.slider("每个检索词取几条", 1, 6, 4, key="cf_research_per")
    with col2:
        fetch_top = st.slider("读几篇正文", 1, 5, 3, key="cf_research_fetch")

    if st.button("开始查", key=f"cf_research_run_{project.id}", type="primary"):
        if not question.strip():
            st.warning("先写一句要查什么。")
        else:
            llm = get_llm(settings)
            try:
                with st.spinner("拆检索词 → 检索 → 读正文 → 总结…（真实模式可能要十几秒）"):
                    result = run_research(
                        settings,
                        llm,
                        project=project,
                        question=question,
                        sources=sources,
                        per_query=per_query,
                        fetch_top=fetch_top,
                    )
                st.session_state[SESSION_RESEARCH] = {
                    "project_id": project.id,
                    "result": result,
                }
            except ResearchError as exc:
                st.error(exc.message_zh)
            except Exception as exc:  # noqa: BLE001
                st.error(f"这一轮没跑完：{type(exc).__name__}：{exc}")

    stored = st.session_state.get(SESSION_RESEARCH)
    if not stored or stored.get("project_id") != project.id:
        return
    result: ResearchResult = stored["result"]

    st.divider()
    st.markdown(f"**问题**：{result.question}")
    st.caption(
        f"检索词：{' / '.join(result.queries)} · 候选 {result.searched_count} 条 · "
        f"读了 {len(result.docs)} 篇 · 用时 {result.elapsed_ms} ms · 服务 {result.provider}"
    )
    if result.note:
        st.warning(result.note)

    st.markdown(result.brief.summary)
    if result.brief.key_points:
        st.markdown("**关键要点**")
        for point in result.brief.key_points:
            st.markdown(f"- {point}")
    if result.brief.caveats:
        st.warning("仍需核实：\n" + "\n".join(f"- {c}" for c in result.brief.caveats))

    with st.expander(f"看了哪些网页（{len(result.docs)} 篇）", expanded=False):
        for doc in result.docs:
            flag = "" if doc.fetched else "（未抓到正文，用的是检索摘要）"
            st.markdown(f"- **[{doc.label}] {doc.title or '（无标题）'}**{flag} — {doc.url}")
            if doc.note:
                st.caption(doc.note)

    st.markdown("**入库前可以改**（正文会带上网页出处表，方便以后核对）")
    title = st.text_input("资料标题", value=result.title, key=f"cf_research_title_{project.id}")
    body = st.text_area(
        "资料正文",
        value=result.as_source_text(),
        height=260,
        key=f"cf_research_body_{project.id}",
    )
    if st.button("把这条存为资料", key=f"cf_research_commit_{project.id}"):
        sid = _next_source_id(repo, project.id)
        try:
            _add_source(
                repo,
                project.id,
                source_id=sid,
                title=title or result.title,
                content=body,
                source_type="web_search",
            )
        except Exception as exc:  # noqa: BLE001
            st.error(f"入库失败：{exc}")
        else:
            st.session_state[SESSION_RESEARCH] = None
            st.success(f"已入库为资料 {sid}（来源类型：联网检索）。")
            st.rerun()


_SOURCE_ZH = {
    "user_provided": "手工录入",
    "image_analysis": "图片读图",
    "web_search": "联网检索",
    "other": "其它",
}


def _source_detail(repo, project_id: str, sources: list[SourceDocument]) -> None:
    """看某条资料的全文，改它，或者删掉。

    改正文时不悄悄改：`repo.update_source()` 会把这条资料的「已验证」关联清空，
    受影响的主张会退回待核实——改资料就得重审，这是刻意的。
    """
    labels = [f"{item.source_id} · {item.title}" for item in sources]
    picked = st.selectbox("选一条资料", labels, key=f"cf_src_pick_{project_id}")
    source = sources[labels.index(picked)]
    st.caption(
        f"来源类型：{_SOURCE_ZH.get(str(source.source_type), source.source_type)} · "
        f"{len(source.content)} 字 · "
        + ("**演示数据（虚构）**" if source.is_demo_data else "真实资料")
    )
    title = st.text_input(
        "标题", value=source.title, key=f"cf_src_title_{project_id}_{source.source_id}"
    )
    content = st.text_area(
        "正文",
        value=source.content,
        height=240,
        key=f"cf_src_body_{project_id}_{source.source_id}",
        help="改完正文保存后，引用这条资料的句子会重新回到「待核实」——因为支持它的内容变了。",
    )
    left, right = st.columns([1, 1])
    if left.button(
        "保存修改",
        type="primary",
        key=f"cf_src_save_{project_id}_{source.source_id}",
    ):
        try:
            updated = repo.update_source(
                project_id, source.source_id, title=title, content=content
            )
        except Exception as exc:  # noqa: BLE001
            st.error(f"保存失败：{exc}")
        else:
            if updated is None:
                st.error("这条资料已经不在了，刷新页面再试。")
            else:
                if content != source.content:
                    st.success(
                        "已保存。正文变了，引用它的「已验证」关联已清空——"
                        "相关句子需要重新确认来源。"
                    )
                else:
                    st.success("已保存。")
                st.rerun()
    confirm = right.checkbox(
        "确认删除", key=f"cf_src_del_ok_{project_id}_{source.source_id}"
    )
    if right.button(
        "删除这条资料",
        key=f"cf_src_del_{project_id}_{source.source_id}",
        disabled=not confirm,
    ):
        if repo.delete_source(project_id, source.source_id):
            st.warning("已删除。引用它的句子会失去来源，需要在审核页重新确认。")
            st.rerun()
        else:
            st.error("删除失败：这条资料可能已经被删了。")


def _render_project(repo, project, settings: Settings) -> None:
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

    if sources:
        with st.expander("📄 查看 / 修改某条资料", expanded=False):
            _source_detail(repo, project.id, sources)

    with st.expander("🖼 导入图片（AI 读图成资料）", expanded=False):
        _image_panel(settings, repo, project.id)

    with st.expander("🔎 联网检索候选资料（勾选后入库）", expanded=False):
        _search_panel(settings, repo, project.id)

    with st.expander("🧠 让 AI 查资料（搜索 → 读正文 → 总结）", expanded=False):
        _research_panel(settings, repo, project, sources)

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

    # 「新建项目」放在最前面：它是这一页的第一个动作，不该埋在示例和资料之后。
    with st.expander("＋ 新建项目", expanded=not projects):
        st.caption(
            "只有名称必填；背景、目标、受众、平台、语感越具体，生成的内容越少空话。"
            "建完会切到新项目，接着录资料就行。"
        )
        _project_form(settings, repo)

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
        _render_project(repo, repo.get_project(choice), settings)
    else:
        st.info("还没有项目。用上面的「＋ 新建项目」开一个，或从演示示例载入一个看看流程。")

    st.divider()
    with st.expander("从演示示例开始（三场景，同一个引擎）", expanded=False):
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

    footer(settings, VERSION)
