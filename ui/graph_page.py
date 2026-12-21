"""③ 信息图谱：把"已采纳"的条目连成一张网。

这一页只做三件事，对应三个层次：

1. **更新**：整张图按审核结果重算（幂等，同样的审核结果得到同一张图）；
2. **挑着更新**：先算"如果现在重算会变成什么样"，跟当前图逐条比对，
   勾中的才落库——图谱是长时间维护的东西，不该被一次全量覆盖推平；
3. **档案**：单个节点可以改名、改类型、写说明与自定义字段。这些改动存在
   `node_profile` 上，下次重建会盖在自动结果之上，不会被冲掉。

版本快照把这三个动作串起来：重建、应用变更、恢复版本之前都先存一份，
随时可以回看当时那张图。

（旧版的"文字版清单"已经删掉了：节点本身就是唯一的浏览入口，
清单只会与图各自为政、慢慢失步。）
"""

from __future__ import annotations

import streamlit as st

from config.settings import Settings
from config.version import __version__
from core.enums import ENTITY_LABEL, GRAPH_ENTITY_TYPES, RELATION_LABEL
from services import graph_service, preferences, review_service
from services.errors import ServiceError
from ui import common, components, flash, graph_view, runtime

_PLAN_KEY = "cf_graph_plan"
_DIFF_KEY = "cf_graph_diff"
_PICK_KEY = "cf_node_pick"
_VERSION_KEY = "cf_version_view"
_GEN_KEY = "cf_generate_open"

# 整页共用一套列宽：每一排按钮都从同样的 x 开始、同样宽，右边缘也落在同一条线上。
_GRID = [1.0, 1.0, 1.0, 1.6]


def _row():
    """按钮行：前三格放按钮，第四格放说明文字。"""
    return st.columns(_GRID, gap="small")


def _readout(stats: dict, summary) -> list[tuple[str, str]]:
    return [
        ("节点", str(stats["nodes"])),
        ("关系", str(stats["edges"])),
        ("来源消息", str(stats["messages"])),
        ("可入库", str(summary.entity_approved)),
    ]


def _say(message: str, tone: str = "success", *, rerun: bool = True) -> None:
    """先排队再重跑：直接 st.success 会被紧跟着的 rerun 冲掉。"""
    flash.put(message, tone=tone)
    if rerun:
        st.rerun()


# ── 工具栏：生成 / 预览 / 清空 ────────────────────────────────────────────
def _toolbar(repo, view, summary) -> None:
    bars = _row()
    if bars[0].button("生成图谱", type="primary", use_container_width=True):
        st.session_state[_GEN_KEY] = True
        st.rerun()
    if bars[1].button("预览更新", use_container_width=True):
        _preview(repo, view)
    if bars[2].button("清空图谱", use_container_width=True, disabled=view.empty):
        st.session_state["cf_graph_confirm_clear"] = True
    bars[3].caption(
        f"已采纳 {summary.entity_approved} 个实体 / {summary.relation_approved} 条关系"
        + (f"；还有 {summary.pending} 条待审" if summary.pending else "")
    )

    # 清空是不可逆的，先问一句。
    if st.session_state.get("cf_graph_confirm_clear"):
        st.warning("清空图谱会删掉图上的节点与关系。审核结果不受影响，随时可以点「生成图谱」重建。")
        confirm = _row()
        if confirm[0].button("确认清空", type="primary", use_container_width=True):
            graph_service.clear(repo)
            st.session_state.pop("cf_graph_confirm_clear", None)
            _say("图谱已清空。审核结果没动，点「生成图谱」可以按同样的结果重建。", tone="warning")
        if confirm[1].button("取消", use_container_width=True):
            st.session_state.pop("cf_graph_confirm_clear", None)
            st.rerun()


def _preview(repo, view) -> None:
    try:
        plan = graph_service.preview(repo)
    except ServiceError as exc:
        flash.put(exc.message_zh, tone="error")
        st.rerun()
        return
    changes = graph_service.diff(view, plan)
    if changes.empty:
        _say("重算的结果和现在这张图一样，没有要更新的。", tone="info")
    st.session_state[_PLAN_KEY] = plan
    st.session_state[_DIFF_KEY] = changes
    st.rerun()


def _auto_snapshot(repo, reason: str) -> None:
    """重要动作之前先留一份：忘存了就再也回不到"改之前"的那张图。"""
    nodes = repo.list_nodes()
    if not nodes:
        return
    label = f"自动 · {reason} · {graph_service.moment()}"
    repo.add_version(label, "", nodes, repo.list_edges())


# ── 生成图谱：挑实体，只生成勾中的 ───────────────────────────────────────
def _batch_value(intent: str, current: bool, is_new: bool) -> bool:
    """把「全选 / 反选 / 只选新增」翻成每个候选该不该勾。"""
    if intent == "all":
        return True
    if intent == "none":
        return False
    if intent == "invert":
        return not current
    if intent == "only_new":
        return is_new
    return current


def _generate_panel(repo, view) -> None:
    if not st.session_state.get(_GEN_KEY):
        return
    try:
        plan = graph_service.preview(repo)
    except ServiceError as exc:
        flash.put(exc.message_zh, tone="error")
        st.session_state.pop(_GEN_KEY, None)
        st.rerun()

    existing = {node.key for node in view.nodes}
    with st.container(border=True):
        st.markdown(
            "**生成图谱**　勾中的会成为这张图的全部节点，没勾的从图上移走"
            "（**人工档案按实体名存着，不会被删**，勾回来改名与说明还在）。"
            "想保留现有的、只把几个新实体补进去，用下面的「只补勾中的」。"
        )
        filters = st.columns([1.2, 1.2, 1.2, 1.6], gap="small")
        keyword = filters[0].text_input(
            "只看包含…", placeholder="名字里有这个词", key="cf_gen_filter"
        ).strip()
        types = filters[1].multiselect(
            "类别",
            options=list(GRAPH_ENTITY_TYPES),
            default=list(GRAPH_ENTITY_TYPES),
            format_func=lambda etype: ENTITY_LABEL[etype],
            key="cf_gen_types",
        )
        only_new = filters[2].checkbox("只看没进图的", key="cf_gen_only_new")

        candidates = [
            node
            for node in plan.nodes
            if node.etype in types
            and (not only_new or node.key not in existing)
            and (not keyword or keyword in node.name or keyword in node.key)
        ]
        candidates.sort(key=lambda node: (node.etype.value, -node.mention_count, node.name))

        # 批量选择：浏览器一旦为某个 key 存下控件状态，value= 就不再起作用。
        # 所以批量操作后换一批 key（epoch +1），让浏览器当成新控件重画。
        epoch = int(st.session_state.get("cf_gen_epoch", 0) or 0)
        pending = st.session_state.pop("cf_gen_pending", None) or {}
        batch = st.session_state.pop("cf_gen_batch", None)

        for stale in [
            key
            for key in list(st.session_state)
            if key.startswith("cf_gen_")
            and key[len("cf_gen_"):].split("_", 1)[0].isdigit()
            and not key.startswith(f"cf_gen_{epoch}_")
        ]:
            st.session_state.pop(stale, None)

        def _widget(node) -> str:
            return f"cf_gen_{epoch}_{node.key}"

        current = {
            # 默认全勾：点「生成图谱」是要"这张图就长这样"，得先让人看见全部候选，
            # 想少要点就自己取消——而不是默认什么都不勾、点下去什么也没发生。
            node.key: bool(st.session_state.get(_widget(node), True))
            for node in candidates
        }
        if batch:
            st.session_state["cf_gen_pending"] = {
                node.key: _batch_value(batch, current[node.key], node.key not in existing)
                for node in candidates
            }
            st.session_state["cf_gen_epoch"] = epoch + 1
            st.rerun()

        def _default(node) -> bool:
            if node.key in pending:
                return bool(pending[node.key])
            return current.get(node.key, True)

        bars = _row()
        for index, (text, intent) in enumerate(
            (("全选", "all"), ("反选", "invert"), ("只选新增", "only_new"))
        ):
            if bars[index].button(text, use_container_width=True, key=f"cf_gen_do_{intent}"):
                st.session_state["cf_gen_batch"] = intent
                st.rerun()
        if not candidates:
            bars[3].caption("这个筛选下没有可生成的实体。")
        else:
            bars[3].caption(f"候选 {len(candidates)} 个 · 图上已有 {len(existing)} 个")

        picked: list[str] = []
        if not plan.nodes:
            st.caption("还没有可进图的实体。先去 ② 把候选条目采纳几条。")
        for node in candidates:
            mark = "已在图上" if node.key in existing else "还没进图"
            detail = f"　·　{node.description}" if node.description else ""
            if st.checkbox(
                f"{node.name}（{ENTITY_LABEL[node.etype]} · 提及 {node.mention_count} · {mark}）{detail}",
                value=_default(node),
                key=_widget(node),
            ):
                picked.append(node.key)

        actions = _row()
        count = len(picked)
        label = f"按勾选生成（{count} 个节点）" if count else "按勾选生成这张图"
        if actions[0].button(label, type="primary", use_container_width=True, disabled=not count):
            _auto_snapshot(repo, "生成前")
            try:
                result = graph_service.rebuild_selected(repo, picked)
            except ServiceError as exc:
                flash.put(exc.message_zh, tone="error")
                st.rerun()
            fresh = sum(1 for node in result.nodes if node.key not in existing)
            dropped = len(existing) - (count - fresh)
            st.session_state.pop(_GEN_KEY, None)
            _say(
                f"这张图现在有 {result.node_count} 个节点、{result.edge_count} 条关系"
                f"（新进 {fresh} 个、沿用 {count - fresh} 个"
                + (f"、移走 {dropped} 个" if dropped > 0 else "")
                + "）；移走的只是图上的点，档案还在，勾回来就恢复。"
            )
        if actions[1].button("只补勾中的", use_container_width=True, disabled=not count):
            _auto_snapshot(repo, "补齐前")
            try:
                result = graph_service.build_selected(repo, picked)
            except ServiceError as exc:
                flash.put(exc.message_zh, tone="error")
                st.rerun()
            fresh = sum(1 for node in result.nodes if node.key not in existing)
            st.session_state.pop(_GEN_KEY, None)
            _say(
                f"已补进 {result.node_count} 个节点、{result.edge_count} 条关系"
                f"（新进 {fresh} 个）；图上原有的一个没动。"
            )
        if actions[2].button("关闭", use_container_width=True):
            st.session_state.pop(_GEN_KEY, None)
            st.rerun()
        actions[3].caption("左边按勾选重建整张图；右边只往现有图里补，不删东西。关系只在两端都被勾中时才写。")


# ── 变更集：勾选后才写 ───────────────────────────────────────────────────
_KIND_LABEL = {"new": "新增", "updated": "有变动", "removed": "已消失"}


def _diff_panel(repo) -> None:
    changes = st.session_state.get(_DIFF_KEY)
    if changes is None:
        return
    with st.container(border=True):
        st.markdown("**待更新清单**　重算结果与当前图的差异，勾中的才会写进去。")
        node_counts = changes.node_counts()
        edge_counts = changes.edge_counts()
        st.caption(
            f"节点：新增 {node_counts['new']} · 变动 {node_counts['updated']} · 消失 {node_counts['removed']}"
            f"　｜　关系：新增 {edge_counts['new']} · 变动 {edge_counts['updated']} · 消失 {edge_counts['removed']}"
        )

        filters = st.columns([2, 2])
        keyword = filters[0].text_input(
            "只看包含…", placeholder="名字里有这个词的条目", key="cf_diff_filter"
        ).strip()
        kinds = filters[1].multiselect(
            "变更类型",
            options=["new", "updated", "removed"],
            default=["new", "updated", "removed"],
            format_func=lambda kind: _KIND_LABEL[kind],
            key="cf_diff_kinds",
        )

        selected_nodes: set[str] = set()
        selected_edges: set[str] = set()
        for change in changes.nodes:
            if change.kind not in kinds:
                continue
            if keyword and keyword not in change.node.name:
                continue
            label = f"{_KIND_LABEL[change.kind]}　{change.node.name}（{ENTITY_LABEL[change.node.etype]}）"
            if change.fields:
                label += "　·　" + "、".join(change.fields)
            if st.checkbox(label, value=True, key=f"cf_dn_{change.node.id}_{change.kind}"):
                selected_nodes.add(change.node.id)

        if changes.edges:
            by_id = {node.id: node for node in repo.list_nodes()}
            for change in changes.edges:
                if change.kind not in kinds:
                    continue
                left = by_id.get(change.edge.from_node)
                right = by_id.get(change.edge.to_node)
                name = (
                    f"{(left.name if left else '?')} —{RELATION_LABEL[change.edge.rtype]}→ "
                    f"{(right.name if right else '?')}"
                )
                if keyword and keyword not in name:
                    continue
                if st.checkbox(
                    f"{_KIND_LABEL[change.kind]}　{name}",
                    value=True,
                    key=f"cf_de_{change.edge.id}_{change.kind}",
                ):
                    selected_edges.add(change.edge.id)

        actions = _row()
        if actions[0].button("应用选中", type="primary", use_container_width=True):
            if not selected_nodes and not selected_edges:
                flash.put("一条都没勾，先选几项再应用。", tone="warning")
                st.rerun()
            _auto_snapshot(repo, "应用变更前")
            applied = graph_service.apply_diff(
                repo, changes, node_ids=selected_nodes, edge_ids=selected_edges
            )
            st.session_state.pop(_DIFF_KEY, None)
            st.session_state.pop(_PLAN_KEY, None)
            _say(
                f"已写入 {applied['nodes']} 个节点、{applied['edges']} 条关系"
                + (f"（{applied['skipped']} 条关系因为端点没写入而跳过）" if applied["skipped"] else "")
                + "。没勾的保持原样。",
                tone="success",
            )
        if actions[1].button("放弃这批", use_container_width=True):
            st.session_state.pop(_DIFF_KEY, None)
            st.session_state.pop(_PLAN_KEY, None)
            _say("已放弃这批变更，图没有动。", tone="warning")
        actions[2].caption("只写勾中的；没勾的保持原样。")


# ── 画布 ────────────────────────────────────────────────────────────────
def _canvas_block(view, prefs: preferences.Preferences, repo) -> tuple[set[str], object | None]:
    """画全图；如果正在回看某个版本，就画那个版本。返回 (命中集合, 只读提示)。"""
    snapshot = _snapshot_view(repo)
    if snapshot is not None:
        version, nodes, edges = snapshot
        st.info(
            f"正在回看「{version.label}」的只读快照（{version.node_count} 节点 / {version.edge_count} 关系）。"
            "图上的改动不会影响当前图谱。"
        )
        if st.button("回到当前图谱", key="cf_version_back"):
            st.session_state.pop(_VERSION_KEY, None)
            st.rerun()
        graph_view.render(
            nodes,
            edges,
            repo=repo,
            cluster=prefs.graph_cluster,
            label_mode="name",
        )
        return set(), version

    matched: set[str] = set()
    query = st.text_input(
        "在图里找", placeholder="输入名字或关键词，命中的会亮起来", label_visibility="collapsed"
    )
    if query.strip():
        hits = graph_service.search(list(view.nodes), query, limit=8)
        matched = {node.id for node in hits}
        if hits:
            st.caption("命中：" + "、".join(f"**{components.md_inline(node.name)}**" for node in hits))
        else:
            st.caption("没有命中。换个词，或者这条信息还没被采纳。")

    graph_view.render(
        list(view.nodes),
        list(view.edges),
        repo=repo,
        cluster=prefs.graph_cluster,
        label_mode="name",
        matched=matched,
    )
    return matched, None


def _snapshot_view(repo):
    version_id = st.session_state.get(_VERSION_KEY)
    if not version_id:
        return None
    return repo.load_version(version_id)


# ── 档案：可编辑 ────────────────────────────────────────────────────────
def _parse_extras(raw: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        for sep in ("=", "："):
            if sep in line:
                key, value = line.split(sep, 1)
                break
        else:
            key, value = line, ""
        key = key.strip()
        if key:
            out[key[:24]] = value.strip()[:80]
    return out


def _extras_text(extras: dict[str, str]) -> str:
    return "\n".join(f"{key}={value}" for key, value in extras.items())


def _profile_block(repo, view) -> None:
    if not view.nodes:
        return
    components.section("02", "节点档案", "改名、换类型、写说明和自定义字段；存了以后重建也不会被冲掉")
    nodes = list(view.nodes)
    labels = {
        node.id: f"{node.name}（{ENTITY_LABEL[node.etype]} · 提及 {node.mention_count}）"
        for node in nodes
    }
    picked = st.selectbox(
        "选择节点",
        options=[node.id for node in nodes],
        format_func=lambda key: labels[key],
        index=0,
        key=_PICK_KEY,
    )
    node = next(item for item in nodes if item.id == picked)
    profile = repo.get_profile(node.key)

    left, right = st.columns([3, 2], gap="large")
    with left:
        with st.form(f"cf_profile_{node.key}"):
            ident = st.columns([1, 1], gap="small")
            name = ident[0].text_input("名称", value=node.name, max_chars=60)
            type_labels = {etype: ENTITY_LABEL[etype] for etype in GRAPH_ENTITY_TYPES}
            etype = ident[1].selectbox(
                "分类",
                options=list(type_labels),
                index=list(type_labels).index(node.etype) if node.etype in type_labels else 0,
                format_func=lambda item: type_labels[item],
            )
            description = st.text_area("说明", value=node.description, height=88, max_chars=300)
            aliases = st.text_input(
                "别名（用、或逗号分隔）", value="、".join(node.aliases), max_chars=200
            )
            extras = st.text_area(
                "自定义字段（每行一条：字段=值）",
                value=_extras_text(profile.extras) if profile else "",
                height=100,
                placeholder="合同金额=48 万\n负责人=周叙",
            )
            # 三个动作放进同一排、同样宽：不再出现"保存档案"窄、下面按钮宽的对不齐。
            buttons = _row()
            saved = buttons[0].form_submit_button("保存档案", type="primary", use_container_width=True)
            cleared = buttons[1].form_submit_button(
                "清掉手改",
                use_container_width=True,
                disabled=profile is None,
                help="删掉这个节点的人工档案，回到模型的自动结果",
            )
            removed = buttons[2].form_submit_button(
                "从图谱删除这个节点", use_container_width=True
            )

        if saved:
            cleaned = [item.strip() for item in aliases.replace(",", "、").split("、") if item.strip()]
            try:
                graph_service.save_profile(
                    repo,
                    node_key=node.key,
                    name=name,
                    etype=etype,
                    description=description,
                    aliases=cleaned,
                    extras=_parse_extras(extras),
                )
            except ServiceError as exc:
                flash.put(exc.message_zh, tone="error")
                st.rerun()
            else:
                _say(f"「{name}」的档案已保存，图上立刻按新档案显示。")

        if cleared:
            graph_service.clear_profile(repo, node.key)
            try:
                graph_service.rebuild(repo)
            except ServiceError as exc:
                flash.put(exc.message_zh, tone="error")
                st.rerun()
            else:
                _say("手改已清掉，图按模型结果重新生成了一次。", tone="warning")
        if removed:
            graph_service.remove_node(repo, node.id)
            _say(
                "已从图谱删除。下次「预览更新」/「生成图谱」会按审核结果重新算——想永久去掉，去 ② 驳回它。",
                tone="warning",
            )

    with right:
        linked = graph_service.neighbours(node.id, view.edges)
        by_id = {item.id: item for item in view.nodes}
        st.caption(f"提及 {node.mention_count} 次 · 连接 {len(linked)} 条" + ("　·　有人工档案" if profile else ""))
        if linked:
            for other, edge, direction in linked:
                st.markdown(
                    f"{'→' if direction == 'out' else '←'} **{components.md_inline(RELATION_LABEL[edge.rtype])}** "
                    f"{components.md_inline(by_id[other].name if other in by_id else '?')}"
                )
        else:
            st.caption("这个节点还没有连线。同一句话里出现两个实体时，模型才有机会给出关系。")

        evidence = graph_service.node_evidence(repo, node)
        with st.expander(f"原文依据（{len(evidence)} 条）", expanded=False):
            for row in evidence:
                st.markdown(
                    f"**{components.md_inline(row['message'])}**　·　写作「{components.md_inline(row['name'])}」"
                    + ("　·　人工改写" if row["edited"] else "")
                )
                st.markdown(f"> {components.md_inline(row['evidence'])}")


# ── 版本：快照与切换 ────────────────────────────────────────────────────
def _versions_block(repo, view) -> None:
    versions = repo.list_versions(limit=20)
    components.section("03", "版本", "重建、应用变更前会自动留一份；也可以手动存")
    with st.expander(f"版本快照（{len(versions)} 个）", expanded=False):
        snap = st.columns([1.2, 1.2, 1.2, 1.6], gap="small")
        label = snap[0].text_input(
            "版本名", value="", placeholder="例如 v1.1 · 补了三个合作方", key="cf_version_label"
        )
        note = snap[1].text_input("说明", value="", placeholder="这次改了什么", key="cf_version_note")
        if snap[2].button("存一个快照", use_container_width=True):
            if view.empty:
                flash.put("图还是空的，没必要存快照。", tone="warning")
            else:
                version = graph_service.snapshot(
                    repo, label.strip() or f"手动 · {graph_service.moment()}", note
                )
                _say(f"已存快照「{version.label}」：{version.node_count} 节点 / {version.edge_count} 关系。")

        if not versions:
            st.caption("还没有版本。点「生成图谱」「应用选中」时会自动留一份。")
            return

        labels = {
            item.id: f"{item.label}　·　{item.node_count} 节点 / {item.edge_count} 关系"
            for item in versions
        }
        picked = st.selectbox("选择版本", options=list(labels), format_func=lambda key: labels[key])
        actions = _row()
        if actions[0].button("只读回看", use_container_width=True):
            st.session_state[_VERSION_KEY] = picked
            st.rerun()
        if actions[1].button("恢复到当前", use_container_width=True):
            loaded = repo.load_version(picked)
            if loaded is None:
                flash.put("这个版本已经不在了。", tone="error")
                st.rerun()
            _auto_snapshot(repo, "恢复版本前")
            nodes, edges = graph_service.restore(repo, picked)
            st.session_state.pop(_VERSION_KEY, None)
            _say(f"已恢复：{nodes} 个节点、{edges} 条关系。恢复前的图也存了一份快照。", tone="warning")
        if actions[2].button("删除这个版本", use_container_width=True):
            repo.delete_version(picked)
            _say("版本已删除。", tone="warning")
        actions[3].caption("回看不改图；恢复会先替当前这一版存一份快照。")


# ── 关系清单：删除用 ────────────────────────────────────────────────────
def _edges_block(repo, view) -> None:
    if not view.edges:
        return
    by_id = {node.id: node for node in view.nodes}
    with st.expander(f"关系清单（{len(view.edges)} 条）", expanded=False):
        st.caption("这里只用来删掉不想要的关系；点球看关联仍然是主要入口。")
        for edge in view.edges:
            left = by_id.get(edge.from_node)
            right = by_id.get(edge.to_node)
            cols = st.columns([4, 1])
            with cols[0]:
                st.markdown(
                    f"**{components.esc(left.name if left else '?')}** —{RELATION_LABEL[edge.rtype]}→ "
                    f"**{components.esc(right.name if right else '?')}**　"
                    f"<span style='color:#8a8271;font-size:11px'>支持 {edge.support} · 把握 {edge.weight:.2f}</span>",
                    unsafe_allow_html=True,
                )
            with cols[1]:
                if st.button("删除", key=f"de_{edge.id}", use_container_width=True):
                    graph_service.remove_edge(repo, edge.id)
                    _say("已删除这条关系。下次「预览更新」还会按审核结果算出来。", tone="warning")


# ── 图谱名称：用户自己起 ────────────────────────────────────────────────
def _name_block(settings: Settings, prefs: preferences.Preferences) -> None:
    home = settings.db_path.parent
    with st.form("cf_graph_name", border=False):
        cols = st.columns([1.2, 1.2, 1.2, 1.6], gap="small")
        name = cols[0].text_input(
            "图谱名称",
            value=prefs.graph_name,
            max_chars=30,
            label_visibility="collapsed",
            placeholder="给这张图起个名字",
        )
        saved = cols[1].form_submit_button("改名", use_container_width=True)
        cols[2].caption("导出件的大标题与文件名都跟着它走。")
    if saved:
        preferences.update(home, graph_name=name.strip() or preferences.Preferences.graph_name)
        _say("图谱名称已更新。")


def render(settings: Settings) -> None:
    repo = runtime.get_repo(settings)
    prefs = preferences.load(settings.db_path.parent)
    summary = review_service.summarize(repo)
    stats = graph_service.stats(repo)
    components.page_header(
        prefs.graph_name,
        "只有被人工采纳的实体与关系才在这里。拖一颗球，连着的会跟着动；点一颗球，看它是什么、连着谁。",
        eyebrow="CREATORFLOW · 03 图谱",
        readout=_readout(stats, summary),
        page_key="graph",
    )
    flash.show()

    view = graph_service.load(repo)
    _toolbar(repo, view, summary)
    _name_block(settings, prefs)
    _generate_panel(repo, view)
    _diff_panel(repo)

    if view.empty:
        if summary.entity_approved:
            components.empty(
                "审核结果还没录进图谱",
                f"已经有 {summary.entity_approved} 个实体被采纳，点上面的「生成图谱」挑一批进去。",
            )
        else:
            components.empty("图谱还是空的", "去 ② 采纳几条实体与关系，再回来点「生成图谱」。")
        _versions_block(repo, view)
        common.footer(settings, __version__, page=prefs.graph_name)
        return

    components.section("01", "全图", "拖动松手即停 · 点球看详情 · 空处取消")
    matched, snapshot = _canvas_block(view, prefs, repo)
    if snapshot is None:
        st.caption(
            "虚线圈 = 同一簇（"
            + ("按类型分簇" if prefs.graph_cluster == "type" else "按来源消息分簇")
            + "）；线 = 模型判定的关系，越粗把握越高，拖动时会转红；"
            "大红球 = 连接最多的一条（带磁场弧）。"
        )

    if snapshot is None:
        _profile_block(repo, view)
    _versions_block(repo, view)
    _edges_block(repo, view)

    components.next_step(
        "去 ④ 导出成 Markdown / JSON / Mermaid / HTML", "一份图谱可以同时导出多种格式"
    )
    common.footer(settings, __version__, page="信息图谱")
