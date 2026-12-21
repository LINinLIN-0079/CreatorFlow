"""② 人工审核：逐条采纳 / 驳回 / 改写，模型说了不算。

界面按"一条消息一张卡"组织，而不是把全库的实体堆成一张大表：
审核是一个上下文动作——你得看着原文才知道"这个「中心」指博物馆还是公司"。
所以每条消息都能展开原文，实体和关系都在同一条消息的原文下审。

按钮只做三件事：采纳、驳回、改回待审。关系额外要求两端先被采纳，
这个约束在服务层兜底，界面上的提示只是提前告知。
"""

from __future__ import annotations

import streamlit as st

from config.settings import Settings
from config.version import __version__
from core.enums import (
    ENTITY_LABEL,
    GRAPH_ENTITY_TYPES,
    RELATION_LABEL,
    RelationType,
    ReviewStatus,
    is_graph_type,
)
from services import preferences, review_service
from services.errors import ServiceError
from ui import common, components, flash, runtime

# 两个 session 键的差别很关键：
# _PICK_KEY 绑在 selectbox 上——控件实例化之后再写它会抛
# StreamlitWidgetAlreadyInstantiatedError（只有删除是允许的）；
# _ADVANCE_KEY 不绑控件，任何时刻都能写，用来表达"采纳完请跳到下一条"。
_PICK_KEY = "cf_review_pick"
_ADVANCE_KEY = "cf_review_advance"

_STATUS_TONE: dict[ReviewStatus, str] = {
    ReviewStatus.needs_review: "",
    ReviewStatus.approved: "ok",
    ReviewStatus.rejected: "risk",
}


def _readout(summary: review_service.ReviewSummary) -> list[tuple[str, str]]:
    return [
        ("待审实体", f"!{summary.entity_pending}" if summary.entity_pending else "0"),
        ("待审关系", f"!{summary.relation_pending}" if summary.relation_pending else "0"),
        ("已采纳", str(summary.entity_approved)),
        ("已驳回", str(summary.entity_rejected)),
    ]


def _chip(status: ReviewStatus) -> str:
    return components.chip(
        review_service.STATUS_ZH[status], _STATUS_TONE.get(status, "")
    )


def _guarded(fn, *args, **kwargs) -> bool:
    try:
        fn(*args, **kwargs)
    except ServiceError as exc:
        st.error(exc.message_zh)
        return False
    return True


def _approve_entity(repo, entity, cascade: bool) -> bool:
    """采纳一个实体；`cascade` 打开时顺带采纳同一条消息里两端已就绪的关系。"""
    if not _guarded(review_service.approve_entity, repo, entity.id):
        return False
    if cascade:
        for relation in repo.list_relations(entity.message_id):
            if relation.review_status is not ReviewStatus.needs_review:
                continue
            if entity.id not in (relation.from_id, relation.to_id):
                continue
            # 关系本身仍要满足"两端已采纳"，这里吞掉失败是故意的：
            # 另一端还没审，不该在采纳实体时弹一串错误。
            try:
                review_service.approve_relation(repo, relation.id, "随实体一并采纳")
            except ServiceError:
                continue
    return True


def _entity_card(repo, entity, names: dict[str, str], *, cascade: bool = False) -> None:
    with st.container(border=True):
        head, evidence, actions = st.columns([3, 4, 2], gap="small")
        with head:
            st.markdown(
                f"**{components.esc(entity.name)}**　{_chip(entity.review_status)}",
                unsafe_allow_html=True,
            )
            st.caption(
                f"{ENTITY_LABEL[entity.etype]} · 把握 {entity.confidence:.2f}"
                + ("　·　属性，不单独成点" if not is_graph_type(entity.etype) else "")
                + ("　·　人工改写过" if entity.edited else "")
            )
            if entity.aliases:
                st.caption("别名：" + "、".join(entity.aliases[:5]))
        with evidence:
            if entity.evidence:
                st.markdown(f"> {components.md_inline(entity.evidence)}")
            else:
                st.caption("（模型没给原文依据——这条要格外小心）")
            if entity.description:
                st.caption(entity.description)
        with actions:
            approve, reject, reset = st.columns(3)
            if approve.button("采纳", key=f"ea_{entity.id}", help="采纳这条实体", use_container_width=True,
                              disabled=entity.review_status is ReviewStatus.approved):
                if _approve_entity(repo, entity, cascade):
                    st.rerun()
            if reject.button("驳回", key=f"er_{entity.id}", help="驳回这条实体", use_container_width=True,
                             disabled=entity.review_status is ReviewStatus.rejected):
                if _guarded(review_service.reject_entity, repo, entity.id):
                    st.rerun()
            if reset.button("撤销", key=f"ez_{entity.id}", help="改回待审", use_container_width=True,
                            disabled=entity.review_status is ReviewStatus.needs_review):
                if _guarded(review_service.reset_entity, repo, entity.id):
                    st.rerun()

        with st.expander("编辑名称 / 类型 / 说明", expanded=False):
            with st.form(f"ef_{entity.id}"):
                new_name = st.text_input("名称", value=entity.name, key=f"en_{entity.id}")
                etype = st.selectbox(
                    "类型",
                    options=list(GRAPH_ENTITY_TYPES),
                    index=(list(GRAPH_ENTITY_TYPES).index(entity.etype)
                           if entity.etype in GRAPH_ENTITY_TYPES else 0),
                    format_func=lambda item: ENTITY_LABEL[item],
                    key=f"et_{entity.id}",
                )
                description = st.text_area("说明", value=entity.description, height=70,
                                           key=f"ed_{entity.id}")
                note = st.text_input("审核备注（可留空）", key=f"em_{entity.id}")
                if st.form_submit_button("保存修改"):
                    if _guarded(
                        review_service.edit_entity,
                        repo,
                        entity.id,
                        name=new_name,
                        etype=etype,
                        description=description,
                        note=note,
                    ):
                        flash.put("已保存。修改过的条目会在导出时标注为「人工改写」。")
                        st.rerun()


def _relation_card(repo, relation, names: dict[str, str], status_by_id: dict[str, ReviewStatus]) -> None:
    left = names.get(relation.from_id, "（已删除）")
    right = names.get(relation.to_id, "（已删除）")
    blocked = (
        status_by_id.get(relation.from_id) is not ReviewStatus.approved
        or status_by_id.get(relation.to_id) is not ReviewStatus.approved
    )
    with st.container(border=True):
        head, evidence, actions = st.columns([3, 4, 2], gap="small")
        with head:
            st.markdown(
                f"**{components.esc(left)}** —{RELATION_LABEL[relation.rtype]}→ "
                f"**{components.esc(right)}**　{_chip(relation.review_status)}",
                unsafe_allow_html=True,
            )
            st.caption(f"把握 {relation.confidence:.2f}" + ("　·　两端需先采纳" if blocked else ""))
        with evidence:
            if relation.evidence:
                st.markdown(f"> {components.md_inline(relation.evidence)}")
            if relation.description:
                st.caption(relation.description)
        with actions:
            approve, reject, reset = st.columns(3)
            if approve.button("采纳", key=f"ra_{relation.id}", help="采纳这条关系", use_container_width=True,
                              disabled=relation.review_status is ReviewStatus.approved or blocked):
                if _guarded(review_service.approve_relation, repo, relation.id):
                    st.rerun()
            if reject.button("驳回", key=f"rr_{relation.id}", help="驳回这条关系", use_container_width=True,
                             disabled=relation.review_status is ReviewStatus.rejected):
                if _guarded(review_service.reject_relation, repo, relation.id):
                    st.rerun()
            if reset.button("撤销", key=f"rz_{relation.id}", help="改回待审", use_container_width=True,
                            disabled=relation.review_status is ReviewStatus.needs_review):
                if _guarded(review_service.reset_relation, repo, relation.id):
                    st.rerun()

        with st.expander("改写关系类型 / 说明", expanded=False):
            with st.form(f"rf_{relation.id}"):
                rtype = st.selectbox(
                    "关系",
                    options=list(RelationType),
                    index=list(RelationType).index(relation.rtype),
                    format_func=lambda item: RELATION_LABEL[item],
                    key=f"rt_{relation.id}",
                )
                description = st.text_area("说明", value=relation.description, height=70,
                                           key=f"rd_{relation.id}")
                note = st.text_input("审核备注（可留空）", key=f"rm_{relation.id}")
                if st.form_submit_button("保存修改"):
                    if _guarded(
                        review_service.edit_relation,
                        repo,
                        relation.id,
                        rtype=rtype,
                        description=description,
                        note=note,
                    ):
                        flash.put("已保存。")
                        st.rerun()


def _next_pending_message(repo, current_id: str) -> str | None:
    """下一条还有待审项的消息（按导入顺序倒序，跳过当前这条）。"""
    progress = repo.message_review_progress()
    for message in repo.list_messages():
        if message.id == current_id:
            continue
        if progress.get(message.id, {}).get("pending", 0) > 0:
            return message.id
    return None


def _message_section(repo, message, prefs: preferences.Preferences) -> None:
    entities = repo.list_entities(message.id)
    relations = repo.list_relations(message.id)
    names = {entity.id: entity.name for entity in entities}
    status_by_id = {entity.id: entity.review_status for entity in entities}
    pending = sum(1 for entity in entities if entity.review_status is ReviewStatus.needs_review)
    pending += sum(1 for item in relations if item.review_status is ReviewStatus.needs_review)

    with components.plate(
        "M",
        message.title,
        f"{len(entities)} 实体 · {len(relations)} 关系 · 待审 {pending}",
    ):
        if pending:
            if st.button("本条一键采纳", key=f"bulk_{message.id}", type="primary"):
                approved_e, approved_r = review_service.approve_message(repo, message.id)
                flash.put(f"已采纳 {approved_e} 个实体、{approved_r} 条关系。")
                if prefs.auto_advance:
                    nxt = _next_pending_message(repo, message.id)
                    if nxt:
                        # 只记意图，不碰 selectbox 的 key（它本轮已经实例化了）。
                        st.session_state[_ADVANCE_KEY] = nxt
                st.rerun()
        else:
            st.caption("本条已审完。")

        with st.expander("原文（审核时对照用）", expanded=False):
            st.text(message.raw_text[:3000] + ("…" if len(message.raw_text) > 3000 else ""))

        issues = repo.list_issues(message.id)
        if issues:
            st.markdown(
                "　".join(
                    components.chip(f"{issue['code']}", "risk") for issue in issues[:4]
                ),
                unsafe_allow_html=True,
            )
            with st.expander(f"程序发现的 {len(issues)} 条问题", expanded=False):
                for issue in issues:
                    st.markdown(f"- `{issue['code']}` · {components.md_inline(issue['detail'])}")

        st.markdown("**实体**")
        if entities:
            low = [item for item in entities if item.confidence < prefs.low_confidence]
            normal = [item for item in entities if item.confidence >= prefs.low_confidence]
            for entity in normal:
                _entity_card(repo, entity, names, cascade=prefs.auto_approve_relations)
            if low:
                with st.expander(
                    f"低把握条目 {len(low)} 条（低于 {prefs.low_confidence:.2f}，默认折叠，可展开处理）",
                    expanded=False,
                ):
                    for entity in low:
                        _entity_card(repo, entity, names, cascade=prefs.auto_approve_relations)
        else:
            st.caption("这条消息没有抽到实体。")

        st.markdown("**关系**")
        if relations:
            for relation in relations:
                _relation_card(repo, relation, names, status_by_id)
        else:
            st.caption("这条消息没有抽到关系。")


def render(settings: Settings) -> None:
    repo = runtime.get_repo(settings)
    prefs = preferences.load(settings.db_path.parent)
    summary = review_service.summarize(repo)
    components.page_header(
        "人工审核",
        "模型只负责提，你负责定。采纳的才进图谱，驳回的不会出现在任何导出里。",
        eyebrow="CREATORFLOW · 02 审核",
        readout=_readout(summary),
        page_key="review",
    )
    flash.show()

    if summary.entity_total + summary.relation_total == 0:
        components.empty("还没有待审内容", "先去 ① 导入一条消息并跑一次 AI 提取。")
        common.footer(settings, __version__, page="人工审核")
        return

    st.progress(summary.progress)
    st.caption(
        f"审核进度 {summary.progress * 100:.0f}%　·　还剩 {summary.pending} 条"
        f"（实体 {summary.entity_pending} / 关系 {summary.relation_pending}）"
    )

    # 这一份进度同时供"全部采纳"循环和下面的下拉框用，别在循环里反复查库。
    progress = repo.message_review_progress()
    top_left, top_right = st.columns([2, 3])
    if top_left.button("全部采纳（所有待审）", type="primary", use_container_width=True):
        total_e = total_r = 0
        for message in repo.list_messages():
            if progress.get(message.id, {}).get("pending", 0) == 0:
                continue
            approved_e, approved_r = review_service.approve_message(repo, message.id)
            total_e += approved_e
            total_r += approved_r
        flash.put(f"已采纳 {total_e} 个实体、{total_r} 条关系。")
        st.rerun()
    top_right.caption(
        "「全部采纳」= 相信这一批提取结果。只有在消息本身可信、"
        "且你打算稍后逐条抽查时才这么用；否则一条条点更稳。"
    )

    candidates = [m for m in repo.list_messages() if progress.get(m.id, {}).get("total", 0) > 0]
    if not candidates:
        components.empty("没有可审核的候选", "所有消息都还没提取，去 ① 跑一次。")
        common.footer(settings, __version__, page="人工审核")
        return

    def label(message) -> str:
        slot = progress.get(message.id, {})
        return f"{message.title}（待审 {slot.get('pending', 0)}）"

    option_ids = [item.id for item in candidates]
    default_index = 0
    advance = st.session_state.pop(_ADVANCE_KEY, None)
    if advance in option_ids:
        default_index = option_ids.index(advance)
        # selectbox 只要还有旧状态，传进去的 index 就不生效；删掉它再重建。
        # 删除 step 没有"控件已实例化"的守卫（只有赋值才有），所以这是安全的。
        st.session_state.pop(_PICK_KEY, None)

    picked_id = st.selectbox(
        "选择消息",
        options=option_ids,
        index=default_index,
        format_func=lambda key: label(next(item for item in candidates if item.id == key)),
        key=_PICK_KEY,
    )
    picked = next(item for item in candidates if item.id == picked_id)
    _message_section(repo, picked, prefs)

    with st.expander("最近发生了什么（审核事件流）", expanded=False):
        events = review_service.recent_events(repo, limit=15)
        if events:
            for line in events:
                st.caption(line)
        else:
            st.caption("还没有记录。")

    common.footer(settings, __version__, page="人工审核")
