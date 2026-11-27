"""① 导入与提取：消息进来，模型抽出实体与关系。

这一页只做两件事，且刻意分成上下两段：
- 上半段：把东西弄进来（粘贴 / 批量 / 文件 / 示例）；
- 下半段：挑一条看原文、跑提取、看这次抽到了什么。

为什么"提取"不放在导入按钮里一起做：导入是可靠的（不看网络），提取是不可靠的
（要看模型）。混在一起，用户会分不清"没导进来"和"没抽出来"。
"""

from __future__ import annotations

from datetime import date

import streamlit as st

from config.settings import Settings
from config.version import __version__
from core.enums import Channel, MessageStatus
from services import extract_service, ingest_service, preferences, review_service
from services.errors import ServiceError
from services.llm_client import LlmError
from ui import common, components, runtime

_FLASH = "cf_import_flash"


def _flash() -> None:
    """把上一轮的成功提示补出来（rerun 会把当轮的 st.success 冲掉）。"""
    message = st.session_state.pop(_FLASH, None)
    if message:
        st.success(message)


def _say(message: str) -> None:
    st.session_state[_FLASH] = message
    st.rerun()


CHANNEL_ZH: dict[Channel, str] = {
    Channel.paste: "粘贴",
    Channel.batch: "批量",
    Channel.file: "文件",
    Channel.demo: "示例",
    Channel.manual: "手动",
}

STATUS_ZH: dict[MessageStatus, str] = {
    MessageStatus.imported: "待提取",
    MessageStatus.extracted: "待审核",
    MessageStatus.reviewed: "已审核",
}


def _readout(repo) -> list[tuple[str, str]]:
    messages = repo.count_messages()
    extracted = repo.count_extractions()
    summary = review_service.summarize(repo)
    pending = f"!{summary.pending}" if summary.pending else "0"
    return [
        ("消息", str(messages)),
        ("已提取", str(extracted)),
        ("待审核", pending),
        ("已采纳", str(summary.entity_approved)),
    ]


def _import_block(repo, settings: Settings) -> None:
    components.section("01", "导入消息", "粘贴 / 批量 / 文件 / 示例")

    left, right = st.columns([3, 2], gap="large")

    with left:
        tab_paste, tab_batch = st.tabs(["粘贴一条", "批量粘贴"])

        with tab_paste:
            with st.form("cf_paste", clear_on_submit=True):
                text = st.text_area(
                    "消息正文",
                    height=170,
                    placeholder="把一段聊天记录、邮件、会议纪要或笔记粘在这里……",
                )
                col_a, col_b = st.columns(2)
                title = col_a.text_input("标题（可留空，自动取第一行）")
                sender = col_b.text_input("发送者（可留空）")
                sent = st.date_input("日期（可留空）", value=None)
                submitted = st.form_submit_button("导入这条消息", type="primary")
            if submitted:
                try:
                    message = ingest_service.import_messages(
                        repo,
                        [
                            ingest_service.Draft(
                                text=text,
                                title=title.strip(),
                                sender=sender.strip(),
                                sent_at=_as_datetime(sent),
                                channel=Channel.paste,
                            )
                        ],
                    )[0]
                except ServiceError as exc:
                    st.error(exc.message_zh)
                else:
                    runtime.set_selected_message(message.id)
                    _say(f"已导入：{message.title}")

        with tab_batch:
            st.caption("每行一条消息。适合把导出的聊天记录、问卷短答一次搬进来。")
            with st.form("cf_batch", clear_on_submit=True):
                bulk = st.text_area("每行一条", height=170)
                batch_sender = st.text_input("统一发送者（可留空）", key="cf_batch_sender")
                submitted = st.form_submit_button("批量导入")
            if submitted:
                lines = ingest_service.split_lines(bulk)
                if not lines:
                    st.warning("没有读到任何非空行。")
                else:
                    try:
                        messages = ingest_service.import_messages(
                            repo,
                            [
                                ingest_service.Draft(
                                    text=line, sender=batch_sender.strip(), channel=Channel.batch
                                )
                                for line in lines
                            ],
                        )
                    except ServiceError as exc:
                        st.error(exc.message_zh)
                    else:
                        runtime.set_selected_message(messages[0].id)
                        _say(f"已导入 {len(messages)} 条消息。")

        st.divider()
        st.markdown("**或上传文件**")
        st.caption(
            "支持：.txt/.log（整篇一条）、.md（剥掉 front matter）、"
            ".json/.jsonl/.ndjson（数组或每行一个对象）、.csv/.tsv（自动识别分隔符与正文列）、"
            ".html（去标签取正文）。Excel/Word/PDF 请先另存为 CSV 或纯文本。"
        )
        uploads = st.file_uploader(
            "选择文件",
            type=[
                "txt", "md", "markdown", "log",
                "json", "jsonl", "ndjson",
                "csv", "tsv",
                "html", "htm",
            ],
            accept_multiple_files=True,
        )
        if st.button("导入文件", disabled=not uploads):
            drafts: list[ingest_service.Draft] = []
            failures: list[str] = []
            for upload in uploads or []:
                try:
                    drafts.extend(ingest_service.parse_upload(upload.name, upload.getvalue()))
                except ServiceError as exc:
                    failures.append(f"{upload.name}：{exc.message_zh}")
            if failures:
                for line in failures:
                    st.error(line)
            if drafts:
                try:
                    messages = ingest_service.import_messages(repo, drafts)
                except ServiceError as exc:
                    st.error(exc.message_zh)
                else:
                    runtime.set_selected_message(messages[0].id)
                    _say(f"已从文件导入 {len(messages)} 条消息。")

    with right:
        with components.plate("A", "没有素材？用示例走一遍", "三条虚构消息"):
            st.markdown(
                "会议纪要、聊天记录、邮件各一条，覆盖了三种常见写法。"
                "导入后会标明「演示数据（虚构）」，可以随时删掉。"
            )
            if st.button("载入三条示例消息", use_container_width=True):
                added = runtime.load_demo(repo)
                if added:
                    _say(f"已载入 {added} 条示例消息。")
                else:
                    st.info("示例已经在库里了。")

        with components.plate("B", "当前模式", ""):
            st.caption(common.MODE_LABEL.get(settings.effective_mode, settings.effective_mode))
            st.caption(f"模型：`{settings.model}`")
            if settings.effective_mode == "mock":
                st.caption("离线演示模式用规则抽取，只用于走通流程；真实效果请配密钥。")


def _as_datetime(value: object):
    if isinstance(value, date):
        from datetime import datetime, time, timezone

        return datetime.combine(value, time(9, 0), tzinfo=timezone.utc)
    return None


def _messages_block(repo, settings: Settings) -> None:
    components.section("02", "消息与提取", "选一条，看原文，跑提取")
    messages = repo.list_messages()
    if not messages:
        components.empty("还没有消息", "在上面粘一段，或者载入示例。")
        return

    progress = repo.message_review_progress()
    options = {message.id: message for message in messages}
    selected = runtime.selected_message_id(repo)
    labels = {
        message.id: f"{STATUS_ZH[message.status]} · {message.title}（{CHANNEL_ZH[message.channel]}）"
        for message in messages
    }
    choice = st.selectbox(
        "选择消息",
        options=list(options),
        index=list(options).index(selected) if selected in options else 0,
        format_func=lambda key: labels[key],
        key="cf_message_pick",
    )
    runtime.set_selected_message(choice)
    message = options[choice]

    meta_cols = st.columns([2, 2, 2, 2])
    meta_cols[0].caption(f"渠道：{CHANNEL_ZH[message.channel]}")
    meta_cols[1].caption(f"发送者：{message.sender or '—'}")
    meta_cols[2].caption(f"字数：{len(message.raw_text)}")
    meta_cols[3].caption(f"状态：{STATUS_ZH[message.status]}")

    with st.expander("查看原文", expanded=False):
        st.text(message.raw_text if len(message.raw_text) <= 4000 else message.raw_text[:4000] + "…")

    latest = repo.latest_extraction(message.id)
    summary = progress.get(message.id)
    if summary and latest and latest.status == "ok":
        st.caption(
            f"已提取 {latest.entity_count} 个实体 · {latest.relation_count} 条关系"
            f"　·　待审 {summary.get('pending', 0)} 条"
        )

    action_cols = st.columns([2, 2, 3])
    if action_cols[0].button("AI 提取这条", type="primary", use_container_width=True):
        _run_extract(repo, [message], settings)
    if action_cols[1].button("提取全部待提取", use_container_width=True):
        pending = [item for item in messages if item.status is MessageStatus.imported]
        if not pending:
            st.info("没有待提取的消息（已提取过的不会重复跑，想重跑请用单个提取）。")
        else:
            _run_extract(repo, pending, settings)
    if action_cols[2].button("删除这条消息", use_container_width=True):
        repo.delete_message(message.id)
        st.session_state.pop(runtime.SELECTED_MESSAGE, None)
        st.warning("已删除。它带来的候选条目与问题清单一并删掉了。")
        st.rerun()

    _show_extraction(repo, message)


def _run_extract(repo, messages, settings) -> None:
    from ui.runtime import get_llm  # 局部导入：避免 UI 顶层依赖客户端

    prefs = preferences.load(settings.db_path.parent)
    llm = get_llm(settings)
    bar = st.progress(0.0)

    def on_progress(index: int, total: int, message) -> None:
        bar.progress(index / total)

    results, failures = extract_service.extract_many(
        repo,
        messages,
        llm,
        max_entities=prefs.max_entities,
        strict_quotes=prefs.strict_quotes,
        on_progress=on_progress,
    )
    bar.empty()
    if results:
        total_entities = sum(len(item.entities) for item in results)
        total_relations = sum(len(item.relations) for item in results)
        st.success(
            f"完成 {len(results)} 条：抽出 {total_entities} 个实体、{total_relations} 条关系。"
        )
    for message, reason in failures:
        st.error(f"「{message.title}」提取失败：{reason}")
    st.rerun()


def _show_extraction(repo, message) -> None:
    latest = repo.latest_extraction(message.id)
    if latest is None:
        return
    if latest.status == "failed":
        components.note(f"上一次提取失败：{latest.error}", tone="bad")
        return

    components.section("03", "这次抽到了什么", f"{latest.model_name or '模型'} · {latest.prompt_version}")
    components.receipt(
        [
            ("模型", latest.model_name or "—"),
            ("模式", latest.llm_mode.value),
            ("提示词", latest.prompt_version or "—"),
            ("耗时", f"{latest.latency_ms} ms"),
            ("尝试", f"{latest.attempts} 次"),
            ("摘要", latest.summary or "—"),
        ]
    )

    entities = repo.list_entities(message.id)
    relations = repo.list_relations(message.id)
    node_by_id = {entity.id: entity for entity in entities}
    names = {entity.id: entity.name for entity in entities}

    left, right = st.columns([3, 2], gap="large")
    with left:
        if entities:
            components.table(
                ["实体", "类型", "提及原话", "把握"],
                [
                    [
                        entity.name,
                        _entity_label(entity.etype),
                        _short(entity.evidence or entity.description, 42),
                        f"{entity.confidence:.2f}",
                    ]
                    for entity in entities
                ],
            )
        else:
            components.note("模型没抽出任何实体。可能是这段消息确实没有可结构化的信息，或提示词需要调整。")
    with right:
        if relations:
            st.caption("关系")
            for relation in relations[:12]:
                st.markdown(
                    f"- **{names.get(relation.from_id, '?')}** "
                    f"—{_relation_label(relation.rtype)}→ "
                    f"**{names.get(relation.to_id, '?')}**"
                )
        else:
            st.caption("（没有关系。实体之间还没连起来。）")

    issues = repo.list_issues(message.id)
    if issues:
        with st.expander(f"程序发现 {len(issues)} 条问题（不影响入库，但值得看）", expanded=False):
            for issue in issues[:20]:
                st.markdown(f"- `{issue['code']}` {issue['detail']}")

    components.next_step("去 ② 人工审核，把要进图谱的条目逐条采纳", "一键采纳只在你有把握时用")


def _entity_label(value) -> str:
    from core.enums import ENTITY_LABEL

    return ENTITY_LABEL[value]


def _relation_label(value) -> str:
    from core.enums import RELATION_LABEL

    return RELATION_LABEL[value]


def _short(text: str, limit: int) -> str:
    cleaned = " ".join(str(text or "").split())
    return cleaned if len(cleaned) <= limit else f"{cleaned[:limit]}…"


def render(settings: Settings) -> None:
    repo = runtime.get_repo(settings)
    components.page_header(
        "导入与提取",
        "把聊天记录、邮件、会议纪要或笔记放进来，让模型抽出实体与关系。",
        eyebrow="CREATORFLOW · 01 导入",
        readout=_readout(repo),
        page_key="import",
    )
    common.mode_banner(settings)
    _flash()

    if repo.count_messages() == 0:
        components.guide_steps(current=1, done=0)

    _import_block(repo, settings)
    _messages_block(repo, settings)
    common.footer(settings, __version__, page="导入与提取")
