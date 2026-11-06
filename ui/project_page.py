"""① 项目与资料 ——「先有资料，再有内容」。

这一页是整条链路的地基：资料越具体，后面模型能引用的事实越多，
标成「待核实」的就越少。所以版式只服务一件事——**让人一眼看清
现有资料有几条、干净不干净，以及下一步该往哪录**。

改版要点（本次）：
· 页头加读数带（资料条数 / 演示数据 / 检索状态），先看数再看表；
· 项目切换从「散落的下拉」收进 01 段，和新建项目、项目信息排在一起；
· 资料表自绘（发丝线 + mono 编号），替代 canvas 表格，窄屏不挤；
· 五个录入入口按「手工 → 图片 → 检索 → 让 AI 查 → 修改」重排，
  长任务一律 st.status(expanded=False)，不再用 spinner 包 st.stop。
"""

from __future__ import annotations

import hashlib
import re
from uuid import uuid4

import streamlit as st

from config.settings import Settings
from core.enums import ProjectType
from core.ids import new_id, utcnow
from core.schemas import Project, SourceDocument
from services import insight_service, search_digest_service
from services.insight_service import FactCard, FactCardError
from services.research_service import ResearchError, ResearchResult, run_research
from services.search_service import SearchError, SearchHit, search_web
from services.vision_service import (
    VisionError,
    analyze_image,
    guess_title,
    validate_image_upload,
)
from ui.common import footer, mode_banner
from ui.components import (
    empty,
    esc,
    guide_steps,
    hint,
    next_step,
    note,
    page_header,
    plate,
    receipt,
    section,
    table,
)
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
SESSION_SEARCH_DIGEST = "cf_search_digest"
SESSION_RESEARCH = "cf_research_result"
# 事实卡按项目存：切项目时看到的是那个项目自己的卡，不会串。
SESSION_FACTS = "cf_fact_cards"

_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]")


_MD_ESCAPE = re.compile(r"([\\`*_{}\[\]()#+.!|~<>])")


def _md(text: str) -> str:
    """把外部来的文字（检索结果的标题/摘要/链接）转成「只当字面量」的 Markdown。

    审计 S-16：`st.checkbox(label)` 与 `st.caption(text)` 都按 Markdown 渲染，
    而标题与链接来自第三方检索服务——一条 `[点我](http://evil)` 就会在界面里
    变成真链接。这里把 Markdown 元字符全转义，它只能显示成文字。
    """
    return _MD_ESCAPE.sub(r"\\\1", text)


def _widget_stamp() -> str:
    """给"结果 + 可编辑框"面板生成一次性 key 后缀。

    不是业务 ID（不入库、不参与校验），只是让 Streamlit 在结果换代时
    换一组 widget key，避免沿用上一张图/上一轮检索的输入框状态。
    """
    return uuid4().hex[:10]

_SOURCE_ZH = {
    "user_provided": "手工录入",
    "image_analysis": "图片读图",
    "web_search": "联网检索",
    "other": "其它",
}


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


# ── 01 项目 ──────────────────────────────────────────────────────────
def _project_form(settings: Settings, repo) -> None:
    # clear_on_submit=True 会在提交后先清空再校验：名称为空报错时，用户刚填的
    # 背景/目标/受众全没了。改成成功后手动清 key，失败时原样保留。
    with st.form("new_project", clear_on_submit=False):
        name = st.text_input(
            "项目名称 *", placeholder="例如：博山琉璃体验课 秋季推广", key="cf_newp_name"
        )
        project_type = st.selectbox(
            "项目类型 *",
            list(ProjectType),
            format_func=lambda t: TYPE_LABEL[t],
            key="cf_newp_type",
        )
        background = st.text_area(
            "背景",
            height=90,
            placeholder="这次传播的由来、当前状态",
            key="cf_newp_background",
        )
        goals = st.text_area(
            "目标", height=90, placeholder="希望受众知道/记住/做什么", key="cf_newp_goals"
        )
        audiences = st.text_input(
            "目标受众", placeholder="例如：25–35 岁亲子家庭，济南周边", key="cf_newp_audiences"
        )
        platforms = st.text_input(
            "平台", placeholder="例如：抖音、小红书、视频号", key="cf_newp_platforms"
        )
        tone = st.text_input(
            "语感", placeholder="例如：克制、具体、不夸张", key="cf_newp_tone"
        )
        constraints = st.text_area(
            "约束",
            height=80,
            placeholder="不能说什么、必须注明什么、预算与档期",
            key="cf_newp_constraints",
        )
        submitted = st.form_submit_button("创建项目", type="primary")

    if not submitted:
        return
    if not name.strip():
        st.error("项目名称不能为空（其他已填内容不会丢）")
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
    # 只有真的建成了才清空表单，避免"校验失败 → 刚填的内容全没"。
    for _key in (
        "cf_newp_name",
        "cf_newp_type",
        "cf_newp_background",
        "cf_newp_goals",
        "cf_newp_audiences",
        "cf_newp_platforms",
        "cf_newp_tone",
        "cf_newp_constraints",
    ):
        st.session_state.pop(_key, None)
    set_selected_project(project.id)
    st.success(f"项目「{project.name}」已创建，接着往下录入资料吧。")
    st.rerun()


def _project_block(repo, projects: list[Project], settings: Settings) -> str | None:
    """当前项目条：换项目、新建项目、看项目信息。返回选中的项目 id。"""
    with plate("01", "当前项目", "一个项目 = 一次传播任务"):
        if not projects:
            empty("还没有项目", "新建一个，或从页面底部的演示示例载入。")
            with st.expander("新建项目", expanded=True):
                _project_form(settings, repo)
            return None

        labels = {
            p.id: f"{p.name}（{TYPE_LABEL.get(p.project_type, p.project_type)}）" for p in projects
        }
        current = selected_project_id(repo) or projects[0].id
        index = list(labels).index(current) if current in labels else 0
        left, right = st.columns([3, 2], vertical_alignment="bottom")
        choice = left.selectbox(
            "当前项目", list(labels), index=index, format_func=lambda pid: labels[pid]
        )
        right.markdown(
            '<div class="cf-hint" style="padding-bottom:.35rem">换项目不会丢东西；'
            "新建项目后会自动切过去。</div>",
            unsafe_allow_html=True,
        )
        if choice != current:
            set_selected_project(choice)
            st.rerun()

        project = repo.get_project(choice)
        with st.expander("项目信息（背景越具体，生成越少空话）", expanded=False):
            rows = [
                ("背景", project.background or "—"),
                ("目标", project.goals or "—"),
                ("目标受众", project.audiences or "—"),
                ("平台", project.platforms or "—"),
                ("语感", project.tone or "—"),
                ("约束", project.content_constraints or "—"),
            ]
            st.markdown("\n".join(f"- **{k}**：{v}" for k, v in rows))

        with st.expander("新建项目", expanded=False):
            st.caption(
                "只有名称必填；背景、目标、受众、平台、语感越具体，生成的内容越少空话。"
                "建完会切到新项目，接着录资料就行。"
            )
            _project_form(settings, repo)
        return choice


# ── 02 资料表 ────────────────────────────────────────────────────────
def _sources_block(repo, project_id: str, sources: list[SourceDocument]) -> None:
    with plate("02", "资料", f"{len(sources)} 条"):
        if not sources:
            note(
                "还没有资料。没有资料来源，生成出来的每一句话都只能是「待核实」——"
                "这不是系统的毛病，是资料优先原则的必然结果。",
                bold="先录一条。",
            )
        else:
            rows = [
                [
                    s.source_id,
                    s.title,
                    f"{len(s.content)}",
                    _SOURCE_ZH.get(str(s.source_type), str(s.source_type)),
                    "演示数据" if s.is_demo_data else "真实",
                ]
                for s in sources
            ]
            table(["编号", "标题", "字数", "来源", "性质"], rows)
            if any(s.is_demo_data for s in sources):
                hint(
                    "⚠️ 本项目含演示资料（虚构）。正式对外展示前请替换为真实资料，"
                    "或保留演示标识——把虚构资料当真实调研是明令禁止的。"
                )

        if sources:
            with st.expander("查看 / 修改某条资料", expanded=False):
                _source_detail(repo, project_id, sources)


def _source_detail(repo, project_id: str, sources: list[SourceDocument]) -> None:
    """看某条资料的全文，改它，或者删掉。

    改正文时不悄悄改：`repo.update_source()` 会把这条资料的「已验证」关联清空，
    并把被这条资料支撑、已经 `human_confirmed` / `rejected` 的主张退回待核实
    （返回值里带条数，界面上明确告诉用户）——改资料就得重审，这是刻意的。
    """
    # 选项值用 source_id 而不是"编号 · 标题"文本：两条资料同名时，
    # 按文本反查（labels.index）永远只能取到第一条，改的可能是错的资料。
    label_by_id = {item.source_id: f"{item.source_id} · {item.title}" for item in sources}
    picked_id = st.selectbox(
        "选一条资料",
        list(label_by_id),
        format_func=lambda sid: label_by_id[sid],
        key=f"cf_src_pick_id_{project_id}",
    )
    source = next(item for item in sources if item.source_id == picked_id)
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
        help="改完正文保存后，引用这条资料的句子会重新回到「待核实」（已确认/已驳回的也会退回）——因为支持它的内容变了。",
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
                    # 条数来自 update_source 的返回值：不只说"关联清空了"，还要说清
                    # 有多少条人已经审过的结论被系统退回，免得用户以为审核结论还在。
                    reset_count = getattr(updated, "reset_claim_count", 0)
                    message = (
                        "已保存。正文变了，引用它的「已验证」关联已清空——"
                        "相关句子需要重新确认来源。"
                    )
                    if reset_count:
                        message += f"已把 {reset_count} 条相关主张退回待核实。"
                    st.success(message)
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


# ── 03 录入入口 ──────────────────────────────────────────────────────
def _source_form(repo, project_id: str) -> None:
    # 与新建项目同理：提交失败时不能把正文清掉，否则用户粘的一整段资料就没了。
    with st.form("new_source", clear_on_submit=False):
        cols = st.columns([1, 2])
        source_id = cols[0].text_input(
            "资料编号 *",
            placeholder="S4",
            help="字母/数字/下划线/短横线，1–32 位；生成内容时靠它引用",
            key="cf_srcf_id",
        )
        title = cols[1].text_input(
            "资料标题 *",
            placeholder="例如：琉璃烧制工序说明（馆方提供）",
            key="cf_srcf_title",
        )
        content = st.text_area(
            "资料正文 *",
            height=160,
            placeholder="把原文或整理后的要点贴进来。越具体越好：时间、价格、工序、规格、限制条件。",
            key="cf_srcf_body",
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
        # 唯一键冲突（同项目里编号重复）换成中文提示，别把 SQLite 的英文原文甩给用户。
        if "UNIQUE constraint failed" in str(exc):
            st.error(f"资料编号 {source_id.strip()} 在这个项目里已存在，换一个编号再试。")
        else:
            st.error(f"添加失败：{exc}")
        return
    for _key in ("cf_srcf_id", "cf_srcf_title", "cf_srcf_body"):
        st.session_state.pop(_key, None)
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
        key=f"cf_image_upload_{project_id}",
    )
    note_text = st.text_input(
        "补充说明（可选）",
        key=f"cf_image_note_{project_id}",
        placeholder="例如：这是门店价签，只看价格和规格",
    )

    col_a, col_b = st.columns([1, 2])
    run = col_a.button("让 AI 读这张图", type="primary", disabled=upload is None, width="stretch")

    if run and upload is not None:
        name = _SAFE_NAME.sub("_", upload.name)[:80] or "upload.png"
        data = upload.getvalue()
        # 先校验再落盘：超过 5 MB / 空文件 / 后缀不对，直接挡在写文件之前，
        # 不给 data/uploads 留孤儿文件（审计 S-05）。
        try:
            validate_image_upload(upload.name, data)
        except VisionError as exc:
            st.session_state[SESSION_IMAGE] = None
            st.error(exc.message_zh)
        else:
            target = settings.upload_dir / f"{new_id('source')}_{name}"
            settings.upload_dir.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            with st.status("正在读图…（首次调用可能要十几秒）", expanded=False) as status:
                try:
                    analysis = analyze_image(settings, image_path=target, note=note_text)
                except VisionError as exc:
                    st.session_state[SESSION_IMAGE] = None
                    target.unlink(missing_ok=True)
                    status.update(label="读图失败，原因见下方", state="error")
                    st.error(exc.message_zh)
                else:
                    st.session_state[SESSION_IMAGE] = {
                        "project_id": project_id,
                        # 每张图一个戳：下面三个输入框的 key 都要带上它，
                        # 否则 Streamlit 会复用上一张图的 widget 状态（编号/标题/识别正文）。
                        "stamp": _widget_stamp(),
                        "filename": upload.name,
                        "model": analysis.model,
                        "latency_ms": analysis.latency_ms,
                        "text": analysis.text,
                    }
                    status.update(
                        label=f"读完了，用时 {analysis.latency_ms:.0f} ms", state="complete"
                    )

    result = st.session_state.get(SESSION_IMAGE)
    if not result or result.get("project_id") != project_id:
        return

    st.success("下面是它看到的内容，请你核对——改完才是你认的版本。")
    receipt([("模型", result["model"]), ("耗时", f"{result['latency_ms']:.0f} ms")])
    stamp = result.get("stamp") or result["filename"]
    source_id = st.text_input(
        "资料编号",
        value=_next_source_id(repo, project_id),
        key=f"cf_image_sid_{project_id}_{stamp}",
    )
    title = st.text_input(
        "资料标题",
        value=guess_title(result["filename"]),
        key=f"cf_image_title_{project_id}_{stamp}",
    )
    content = st.text_area(
        "识别结果（可改，改完才是你认的版本）",
        value=result["text"],
        height=260,
        key=f"cf_image_text_{project_id}_{stamp}",
    )
    if st.button("确认入库", type="primary", key=f"cf_image_commit_{project_id}_{stamp}"):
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
                "**不开启也能继续**：用上方的『＋ 添加一条资料』把查到的内容粘贴进来，"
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
        query = st.text_input(
            "检索关键词",
            key=f"cf_search_query_{project_id}",
            placeholder="例如：淄博 琉璃 体验课 价格 2026",
        )
        if st.button(
            "检索",
            type="primary",
            key=f"cf_search_run_{project_id}",
            disabled=not query.strip(),
        ):
            with st.status("正在检索…", expanded=False) as status:
                try:
                    outcome = search_web(settings, query)
                except SearchError as exc:
                    st.session_state[SESSION_SEARCH] = None
                    status.update(label="检索失败，原因见下方", state="error")
                    st.error(exc.message_zh)
                else:
                    st.session_state[SESSION_SEARCH] = {
                        "project_id": project_id,
                        "query": query,
                        "hits": outcome.hits,
                        "note": outcome.note,
                        "latency_ms": outcome.latency_ms,
                    }
                    status.update(
                        label=f"检索完成，{len(outcome.hits)} 条候选",
                        state="complete",
                    )
                    if not outcome.hits:
                        st.warning(outcome.note or "没有检索到结果。")

    # 候选列表独立于上面那块渲染：会话里已有候选时（例如刚检索完、或从别处载入），
    # 即使此刻检索是关闭的，也应让人把已选中的东西入库完。
    stored = st.session_state.get(SESSION_SEARCH)
    if not stored or stored.get("project_id") != project_id or not stored.get("hits"):
        return

    hits: tuple[SearchHit, ...] = stored["hits"]
    st.markdown(f"**{len(hits)} 条候选**（{stored['latency_ms']:.0f} ms）——勾选后点下方按钮入库：")
    checks: list[tuple[int, bool]] = []
    for index, hit in enumerate(hits):
        # 勾选状态不能只按序号存：换一个关键词、换一批结果后，序号会重新从 0 开始，
        # 新结果的第 2 条会继承上一条结果第 2 条的勾选。用「关键词 + 链接 + 序号」做指纹。
        stamp = hashlib.sha1(
            f"{stored.get('query', '')}|{hit.url}|{index}".encode("utf-8")
        ).hexdigest()[:10]
        checked = st.checkbox(
            f"{index + 1}. {_md(hit.title or hit.url)}",
            key=f"cf_hit_{project_id}_{stamp}",
        )
        if hit.snippet:
            snippet = hit.snippet[:300] + ("…" if len(hit.snippet) > 300 else "")
            st.caption(_md(snippet))
        if hit.url:
            st.caption(f"来源：{_md(hit.url)}")
        checks.append((index, checked))

    if st.button("把勾选的加入资料", key=f"cf_search_commit_{project_id}"):
        selected = [hits[i] for i, ok in checks if ok]
        if not selected:
            st.warning("一条都没勾选。")
            return
        added = 0
        for hit in selected:
            # 每次入库前重新取下一个编号：项目里存在空号（比如删过 S2）时，
            # 用 base+offset 算出来的编号会在中途撞上已有资料，导致只入了一半。
            sid = _next_source_id(repo, project_id)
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

    project = repo.get_project(project_id)
    if project is None:  # 理论上不会发生：面板是在项目上下文里打开的
        st.caption("先选一个项目。")
        return
    _search_digest_block(settings, repo, project, hits, checks, stored.get("query", ""), project_id)


def _search_digest_block(
    settings: Settings,
    repo,
    project,
    hits: tuple[SearchHit, ...],
    checks: list[tuple[int, bool]],
    query: str,
    project_id: str,
) -> None:
    """「先普通搜索、再让本机模型整理成资料」这一段。

    和上面的「原样入库」是两条路，各自独立：
    · 原样入库：标题 + 摘要 + 出处照搬，最省事，但摘要常常只有半句话；
    · 整理入库：模型把摘要润成一段可引用的资料——**只用搜索给的文字**，
      不抓网页、不联网、不新增事实，所以本机模型也跑得动。
    """
    st.caption(
        "整理这一步只用搜索结果里的标题与摘要，不抓网页、不联网、不新增事实；"
        "整理完仍要你看一眼再入库。"
    )
    picked = [hits[i] for i, ok in checks if ok]
    clicked = st.button(
        f"用模型整理勾选的 {len(picked)} 条",
        key=f"cf_search_digest_run_{project_id}",
        disabled=not picked,
    )
    if clicked:
        try:
            result = search_digest_service.digest_hits(
                project=project,
                hits=tuple(picked),
                query=query,
                llm=get_llm(settings),
            )
        except search_digest_service.SearchDigestError as exc:
            st.error(str(exc))
        else:
            st.session_state[SESSION_SEARCH_DIGEST] = {
                "project_id": project_id,
                "items": [dict(index=i.index, title=i.title, body=i.body, url=i.url) for i in result.items],
                "note": result.note,
            }
            st.rerun()

    stored = st.session_state.get(SESSION_SEARCH_DIGEST)
    if not stored or stored.get("project_id") != project_id or not stored.get("items"):
        return
    if stored.get("note"):
        st.warning(stored["note"])

    st.markdown("#### 整理结果（可改，改完再入库）")
    edited = st.data_editor(
        stored["items"],
        key=f"cf_search_digest_edit_{project_id}",
        num_rows="dynamic",
        width="stretch",
        hide_index=True,
        column_config={
            "index": st.column_config.NumberColumn("来源编号", width="small"),
            "title": st.column_config.TextColumn("资料标题", width="medium"),
            "body": st.column_config.TextColumn("资料正文", width="large"),
            "url": st.column_config.TextColumn("出处链接", width="medium"),
        },
    )
    rows = [row for row in edited if str(row.get("body", "")).strip()]
    col_a, col_b = st.columns([1, 2])
    if col_a.button("确认入库", key=f"cf_search_digest_commit_{project_id}"):
        if not rows:
            st.warning("没有可入库的正文。")
            return
        added = 0
        for row in rows:
            sid = _next_source_id(repo, project_id)
            url = str(row.get("url", "")).strip()
            body = str(row.get("body", "")).strip()
            try:
                _add_source(
                    repo,
                    project_id,
                    source_id=sid,
                    title=str(row.get("title", "")).strip() or f"检索整理 {sid}",
                    content=f"{body}\n\n（出处：{url}）" if url else body,
                    source_type="web_search_digest",
                )
            except Exception as exc:  # noqa: BLE001
                st.error(f"资料 {sid} 入库失败：{exc}")
                break
            added += 1
        if added:
            st.session_state[SESSION_SEARCH_DIGEST] = None
            st.success(f"已入库 {added} 条整理后的资料（来源类型：检索整理）")
            st.rerun()
    col_b.caption(
        "入库后它和手打资料完全一样：参与策略、参与生成、也能被主张引用。"
        "被模型写偏的地方，现在改最省事。"
    )


def _research_panel(settings: Settings, repo, project, sources) -> None:
    """AI 查资料：拆检索词 → 抓正文 → 总结 → 人改完入库（一条资料，带出处表）。"""
    if not settings.search_enabled:
        st.caption(
            "这一步需要联网检索：到左侧「模型连接 → 检索服务」选一个服务（下拉选完就生效）。"
            "不开也能用上面的「联网检索」或「添加一条资料」。"
        )
        return

    question = st.text_input(
        "要查什么（一句话，越具体越好）",
        key=f"cf_research_q_{project.id}",
        placeholder="例如：博山琉璃体验课的价格、时长和预约方式",
    )
    col1, col2 = st.columns(2)
    with col1:
        per_query = st.slider(
            "每个检索词取几条", 1, 6, 4, key=f"cf_research_per_{project.id}"
        )
    with col2:
        fetch_top = st.slider(
            "读几篇正文", 1, 5, 3, key=f"cf_research_fetch_{project.id}"
        )

    if st.button("开始查", key=f"cf_research_run_{project.id}", type="primary"):
        if not question.strip():
            st.warning("先写一句要查什么。")
        else:
            llm = get_llm(settings)
            with st.status(
                "拆检索词 → 检索 → 读正文 → 总结…（真实模式可能要十几秒）", expanded=False
            ) as status:
                try:
                    result = run_research(
                        settings,
                        llm,
                        project=project,
                        question=question,
                        sources=sources,
                        per_query=per_query,
                        fetch_top=fetch_top,
                    )
                except ResearchError as exc:
                    status.update(label="这一轮没跑完，原因见下方", state="error")
                    st.error(exc.message_zh)
                except Exception as exc:  # noqa: BLE001
                    status.update(label="这一轮没跑完，原因见下方", state="error")
                    st.error(f"这一轮没跑完：{type(exc).__name__}：{exc}")
                else:
                    st.session_state[SESSION_RESEARCH] = {
                        "project_id": project.id,
                        # 每轮一个戳：标题/正文框的 key 带上它，避免第二轮沿用第一轮的稿子。
                        "stamp": _widget_stamp(),
                        "result": result,
                    }
                    status.update(
                        label=f"查完了：读了 {len(result.docs)} 篇，用时 {result.elapsed_ms / 1000:.1f}s",
                        state="complete",
                    )

    stored = st.session_state.get(SESSION_RESEARCH)
    if not stored or stored.get("project_id") != project.id:
        return
    result: ResearchResult = stored["result"]

    st.divider()
    st.markdown(f"**问题**：{result.question}")
    receipt(
        [
            ("检索词", " / ".join(result.queries) or "—"),
            ("候选", f"{result.searched_count} 条"),
            ("读了", f"{len(result.docs)} 篇"),
            ("用时", f"{result.elapsed_ms / 1000:.1f}s"),
            ("服务", result.provider),
        ]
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
    stamp = stored.get("stamp")
    if not stamp:
        stamp = _widget_stamp()
        stored["stamp"] = stamp  # 写回，保证同一轮里 rerun 不换 key
    title = st.text_input(
        "资料标题",
        value=result.title,
        key=f"cf_research_title_{project.id}_{stamp}",
    )
    body = st.text_area(
        "资料正文",
        value=result.as_source_text(),
        height=260,
        key=f"cf_research_body_{project.id}_{stamp}",
    )
    if st.button("把这条存为资料", key=f"cf_research_commit_{project.id}_{stamp}"):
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


def _insight_block(settings: Settings, repo, project: Project, sources: list[SourceDocument]) -> None:
    """把资料拆成「事实卡」，再找「还讲不清什么」。

    这一段是这个版本的重心：不生成任何新文案，只做三件事——
    把每句话拦回原文、把两份资料对不上的地方摆出来、把还缺的那块列出来。
    """
    state_key = f"{SESSION_FACTS}_{project.id}"
    stored = st.session_state.get(state_key) or {}
    cards: tuple[FactCard, ...] = tuple(stored.get("cards", ()))

    with plate("03", "读懂这批资料", "一句一句拦回原文；对不上的地方标出来"):
        if not sources:
            hint("先在 02 加一条资料——没有原文，事实卡无从核对。")
            return

        cols = st.columns([1, 1, 3], vertical_alignment="center")
        run_cards = cols[0].button(
            "提炼事实",
            type="primary",
            width="stretch",
            key=f"fact_cards_{project.id}",
            help="把每份资料拆成「谁 / 哪一项 = 什么值」，每张卡附原文那一句。",
        )
        run_gaps = cols[1].button(
            "找缺口",
            width="stretch",
            key=f"fact_gaps_{project.id}",
            disabled=not cards,
            help="照现有事实卡问：哪句话现在还写不了。",
        )
        cols[2].caption(
            f"这次用前 {min(len(sources), insight_service.SOURCE_LIMIT)} 条资料（最多 "
            f"{insight_service.SOURCE_LIMIT} 条）；卡的原文会逐条回查，查不到就丢。"
        )

        if run_cards:
            card_error = ""
            with st.status("正在读资料……（失败会自动重试，最多 5 次）", expanded=False) as status:
                try:
                    result = insight_service.extract_cards(
                        project=project, sources=sources, llm=get_llm(settings)
                    )
                except FactCardError as exc:
                    status.update(label="提炼失败", state="error")
                    card_error = str(exc)
                else:
                    st.session_state[state_key] = {
                        "cards": result.cards,
                        "conflicts": result.conflicts,
                        "attempts": result.attempts,
                        "note": result.note,
                        "gaps": stored.get("gaps", ()),
                    }
                    status.update(
                        label=f"读完 {len(sources)} 条资料，得到 {len(result.cards)} 张卡",
                        state="complete",
                    )
                    st.rerun()
            # 错误要留在 status 外面：status 收起时里面的话看不到。
            if card_error:
                st.error(card_error)

        if run_gaps:
            gap_error = ""
            with st.status("正在看还缺什么……", expanded=False) as status:
                try:
                    gaps = insight_service.find_gaps(
                        project=project, cards=cards, llm=get_llm(settings)
                    )
                except FactCardError as exc:
                    status.update(label="没找到缺口", state="error")
                    gap_error = str(exc)
                else:
                    st.session_state[state_key] = {**stored, "cards": cards, "gaps": gaps}
                    status.update(label=f"列出 {len(gaps)} 处缺口", state="complete")
                    st.rerun()
            if gap_error:
                st.error(gap_error)

        stored = st.session_state.get(state_key) or {}
        cards = tuple(stored.get("cards", ()))
        conflicts = tuple(stored.get("conflicts", ()))
        gaps = tuple(stored.get("gaps", ()))

        if not cards:
            empty(
                "还没有事实卡",
                "点上面「提炼事实」，模型会把资料拆成一条条能被核对的说法；"
                "每张卡都能指回原文那一句，查不到的会被丢并计数。",
            )
            return

        table(
            ["来源", "类型", "事项", "值", "原文"],
            [
                (
                    card.source_id,
                    card.kind,
                    card.subject,
                    card.value,
                    card.quote if len(card.quote) <= 44 else card.quote[:44] + "…",
                )
                for card in cards
            ],
        )
        dropped = stored.get("note") or ""
        hint(f"共 {len(cards)} 张卡" + (f"；{dropped}" if dropped else "；没有丢弃的卡"))

        if conflicts:
            lines = [
                f"**{esc(conflict.subject)}**ː"
                + "／".join(f"{esc(card.value)}（{esc(card.source_id)}）" for card in conflict.cards)
                for conflict in conflicts
            ]
            note(
                f"有 {len(conflicts)} 处对不上——两份资料对同一件事给了不同说法，"
                f"先定哪个准，再往下写：<br>" + "<br>".join(lines),
                tone="bad",
                bold="矛盾",
            )
        else:
            hint("没有发现互相矛盾的说法。")

        if gaps:
            table(
                ["缺什么", "具体缺", "为什么卡住"],
                [(gap.topic, gap.missing, gap.why) for gap in gaps],
            )
        else:
            hint("点「找缺口」，看照这些事实还写不了哪一段。")


def _intake_block(settings: Settings, repo, project: Project, sources: list[SourceDocument]) -> None:
    """四个录入入口，按「最省事 → 最费事」排。"""
    with plate("04", "继续录入", "四个入口都会先把内容摆给你看，确认后才入库"):
        with st.expander("添加一条资料", expanded=not sources):
            st.caption("手边已有的资料（文档摘录、访谈记录、报价单）直接贴进来最快。")
            _source_form(repo, project.id)

        with st.expander("导入图片（AI 读图成资料）", expanded=False):
            _image_panel(settings, repo, project.id)

        with st.expander("联网检索候选资料（勾选后入库）", expanded=False):
            _search_panel(settings, repo, project.id)

        with st.expander("让 AI 查资料（搜索 → 读正文 → 总结）", expanded=False):
            _research_panel(settings, repo, project, sources)


def render(settings: Settings) -> None:
    repo = get_repo(settings)
    projects = repo.list_projects()
    current_id = selected_project_id(repo) or (projects[0].id if projects else None)
    sources = repo.list_sources(current_id) if current_id else []

    demo_count = sum(1 for s in sources if s.is_demo_data)
    page_header(
        "项目与资料",
        "先有资料，再有内容——资料越具体，后面能引用的句子越多。",
        eyebrow=f"CREATORFLOW · ① 项目与资料 · V{VERSION}",
        readout=[
            ("资料", f"{len(sources)} 条"),
            ("演示数据", f"{demo_count} 条" if demo_count else "0 条"),
            ("联网检索", "已开启" if settings.search_enabled else "关闭"),
        ],
        page_key="project",
    )
    mode_banner(settings)
    # 三步条只在「还没有资料」时出现：有资料说明这一步已经过去了，不必再教。
    if not sources:
        guide_steps(current=1, done=0)

    chosen = _project_block(repo, projects, settings)
    if chosen:
        project = repo.get_project(chosen)
        sources = repo.list_sources(chosen)
        _sources_block(repo, chosen, sources)
        _insight_block(settings, repo, project, sources)
        _intake_block(settings, repo, project, sources)
    else:
        st.info("还没有项目。用上面的「＋ 新建项目」开一个，或从下面的演示示例载入一个看看流程。")

    st.divider()
    with st.expander("从演示示例开始（三场景，同一个引擎）", expanded=False):
        st.caption(
            "示例资料全部是标注过的虚构内容，只为演示流程；"
            "换成你自己的资料，走的是一模一样的路径。"
        )
        for spec in examples():
            cols = st.columns([3, 1], vertical_alignment="center")
            cols[0].markdown(f"**{esc(spec.display_name)}**")
            cols[0].caption(esc(spec.disclaimer))
            if cols[1].button("载入", key=f"load_{spec.key}"):
                load_example(spec, repo)
                st.rerun()

    if chosen and repo.list_sources(chosen):
        next_step(
            "资料够了就可以去 ② 生成第一版策略",
            "策略台会按这些资料写；没资料时它会标「假设」让你自己确认",
        )
    else:
        next_step(
            "先加一条资料，再谈策略",
            "粘贴一段正文、读一张产品图，或联网检索候选（都能复核后再入库）",
        )
    footer(settings, VERSION)
