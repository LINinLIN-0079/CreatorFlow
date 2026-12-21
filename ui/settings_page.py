"""设置页：模型连接、提取偏好、图谱/导出默认值、隐私与数据。

放进来的理由很直接：侧栏只有 ~300px，而"服务商 + 地址 + 密钥 + 模型 + 刷新 + 测试 +
本机引擎 + 出网流水 + 脱敏"有十几个控件，挤在侧栏里每个中文标签都会被截断。
搬出来之后，侧栏只负责一件事——我在流程的第几步。

边界（这一页的价值观）：
- **密钥不落盘**：只存 `st.session_state`，关标签页即失效；工具说"只存内存"就得真的只存内存。
- **偏好落盘**：提取上限、引文严格度、图谱分簇、默认导出格式写进 `data/settings.json`，
  重启后还在；文件写坏一个字段只回退那一个字段，不清空整套。
- **数据操作要二次确认**：清空是输入「清空」两个字才生效，不做"点一下就没了"。
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import streamlit as st

from config import settings as config_settings
from config.settings import Settings
from config.version import __version__
from core.enums import EXPORT_LABEL, ExportFormat
from services import credentials, preferences, review_service, storage_service
from ui import common, components, connection, flash, runtime, security_panel, worker
from services.credentials import mask


def _flash_saved() -> None:
    """兼容旧调用点：保存提示统一走 ui.flash。"""
    flash.show()


def _say_saved(message: str) -> None:
    flash.put(message)
    st.rerun()


_TAB_CONN, _TAB_EXTRACT, _TAB_GRAPH, _TAB_PRIVACY, _TAB_DATA = (
    "01 模型连接",
    "02 提取与审核",
    "03 图谱与导出",
    "04 隐私与出网",
    "05 数据与关于",
)


def _readout(settings: Settings, repo) -> list[tuple[str, str]]:
    from services import net_audit

    summary = net_audit.summary()
    return [
        ("模式", settings.effective_mode),
        ("服务商", settings.llm_provider),
        ("消息", str(repo.count_messages())),
        ("出网", "0" if summary.zero_outbound else str(summary.outbound)),
    ]


# ── 01 模型连接 ─────────────────────────────────────────────────────────
def _connection_tab(base: Settings, effective: Settings, data_dir: Path) -> None:
    stored = credentials.load(data_dir)
    stored_key = stored.api_key if stored else ""

    left, right = st.columns([3, 2], gap="large")
    with left:
        connection.render_panel(base, effective, stored_key)
    with right:
        with components.plate("A", "当前生效", "每次 rerun 重新计算"):
            components.fields(
                [
                    ("模式", effective.effective_mode),
                    ("服务商", effective.llm_provider),
                    ("模型", effective.model),
                    ("接口地址", effective.base_url),
                    ("密钥来源", _key_source(base, effective, stored_key)),
                    ("超时 / 重试", f"{effective.timeout_s}s / {effective.max_attempts} 次"),
                ]
            )
        st.caption(
            "自建大模型响应慢时，把 `CREATORFLOW_LLM_TIMEOUT_S` 调到 120–180（改 `.env` 后重启）。"
        )
        with components.plate("B", "改完没生效？", "三个常见原因"):
            st.markdown(
                "1. 文本框只在下拉框变化或点「应用」后才提交；\n"
                "2. 「刷新模型」拉的是服务商 `/models`，拉不到就手填模型名；\n"
                "3. 开了「完全本机」时，云端地址会被直接拦下——去 04 关掉它。"
            )

    st.divider()
    components.section("02", "密钥持久化", "默认关闭 · 打开后明文保存在本机")
    cols = st.columns([3, 2], gap="large")
    with cols[0]:
        with st.form("cf_credentials"):
            persist = st.toggle(
                "在这台电脑上记住 API Key",
                value=bool(stored),
                help=(
                    "打开并保存后，密钥写进 data/credentials.json，下次启动自动使用；"
                    "关掉并保存会立刻删除这个文件。"
                ),
            )
            st.caption(
                "**它不加密。** 文件是明文 JSON（已加入 .gitignore），同机的其他程序或人读得到。"
                "只在私人电脑上建议打开；公用电脑请保持关闭。"
            )
            key_input = st.text_input(
                "要保存的密钥（可留空）",
                type="password",
                placeholder="留空 = 用当前会话里已应用的密钥",
                help="粘贴到这里最稳：不用先在上面点「应用」，也不会在页面上回显。",
            )
            st.caption(
                "保存后立即按 `live` 调用（不用再改 `.env` 的 MODE）；"
                "若 `.env` 里已配密钥，则以那边的模式为准。"
            )
            st.caption("优先级：本次会话输入 → `.env` / 环境变量 → 本机保存。")
            submitted = st.form_submit_button("保存这一项", type="primary", use_container_width=True)
        if submitted:
            if persist:
                # 三个来源依次兜底：这个框里粘贴的 → 上面刚应用的 → 当前生效的。
                key = (
                    (key_input or "").strip()
                    or connection.current_input_key()
                    or effective.api_key
                )
                if not key:
                    st.error("还没有可保存的密钥：把密钥粘贴到上面的输入框，或先在「API Key」里填好并点「应用」。")
                else:
                    saved = credentials.save(data_dir, key)
                    if saved is None:
                        st.error("写入失败：看看 data/ 目录是否可写。")
                    else:
                        _say_saved(f"已保存到本机：{mask(saved.api_key)}。下次启动会自动使用。")
            else:
                removed = credentials.clear(data_dir)
                _say_saved("已删除本机保存的密钥。" if removed else "本机本来就没有保存密钥。")

    with cols[1]:
        components.fields(
            [
                ("已保存", mask(stored.api_key) if stored else "没有"),
                ("保存时间", _saved_at_text(stored)),
                ("文件", str(credentials.credentials_path(data_dir))),
                ("环境变量", "有（会盖过已保存的密钥）" if base.api_key else "没有"),
            ]
        )
        st.caption("删除文件后，会话里已有的密钥仍可用到关闭标签页为止。")


def _saved_at_text(stored) -> str:
    """saved_at 存的是 UTC，界面要换成本机时间——否则用户会觉得"我刚存的怎么是凌晨"。"""
    if stored is None or not stored.saved_at:
        return "—"
    try:
        return datetime.fromisoformat(stored.saved_at).astimezone().strftime("%m-%d %H:%M")
    except ValueError:
        return stored.saved_at


def _key_source(base: Settings, effective: Settings, stored: str = "") -> str:
    if not effective.api_key:
        return "无（离线演示）"
    if stored and effective.api_key == stored and effective.api_key != base.api_key:
        return "本机保存"
    return "环境变量 / .env" if effective.api_key == base.api_key else "本次会话"


# ── 02 提取与审核 ───────────────────────────────────────────────────────
def _extract_tab(prefs: preferences.Preferences, data_dir: Path) -> None:
    st.caption("这些值会写进 `data/settings.json`，下次启动仍然有效。")
    with st.form("cf_pref_extract"):
        max_entities = st.selectbox(
            "单条消息最多抽几个实体",
            options=list(preferences.MAX_ENTITIES_CHOICES),
            index=list(preferences.MAX_ENTITIES_CHOICES).index(prefs.max_entities),
            help="上限会写进提示词。短消息给太多额度只会让模型硬凑；长纪要可以调到 40。",
        )
        strict = st.toggle(
            "严格引文模式",
            value=prefs.strict_quotes,
            help=(
                "开启后，给了引文但对不上原文的条目直接丢弃（只留一条问题记录）。"
                "没给引文的条目仍会保留——严格模式惩罚的是编引文，不是没写引文。"
            ),
        )
        low = st.slider(
            "低把握阈值",
            min_value=0.0,
            max_value=0.9,
            value=float(prefs.low_confidence),
            step=0.05,
            help="低于这个值的条目在审核页默认折叠（不删除）。0 表示不折叠。",
        )
        advance = st.toggle(
            "审完一条自动跳到下一条待审消息",
            value=prefs.auto_advance,
            help="点「一键采纳」后，自动把选择器切到下一条还有待审项的消息。",
        )
        cascade = st.toggle(
            "采纳实体时，顺带采纳同一句里的关系",
            value=prefs.auto_approve_relations,
            help=(
                "默认关闭。打开后采纳一个实体，会尝试采纳同一条消息里两端都已采纳的关系；"
                "关系本身仍要满足「两端已采纳」的硬约束。"
            ),
        )
        if st.form_submit_button("保存设置", type="primary", use_container_width=True):
            preferences.save(
                data_dir,
                prefs.__class__(
                    **{
                        **_as_dict(prefs),
                        "max_entities": max_entities,
                        "strict_quotes": strict,
                        "low_confidence": low,
                        "auto_advance": advance,
                        "auto_approve_relations": cascade,
                    }
                ),
            )
            _say_saved("已保存。下一次提取/审核就会按新设置走。")

    st.divider()
    st.caption(
        "提醒：这些偏好只影响**本工具**的行为，不会改变「模型不能自封已核实」这条规则——"
        "无论怎么设置，采纳动作只能由人点。"
    )


# ── 03 图谱与导出 ───────────────────────────────────────────────────────
def _graph_tab(prefs: preferences.Preferences, data_dir: Path, settings: Settings) -> None:
    with st.form("cf_pref_graph"):
        label_mode = st.radio(
            "画布上的节点标签",
            options=list(preferences.LABEL_MODES),
            index=list(preferences.LABEL_MODES).index(prefs.node_label_mode),
            format_func=lambda value: "只写名称" if value == "name" else "名称 + 实体类型",
            horizontal=True,
        )
        cluster = st.radio(
            "分簇方式",
            options=list(preferences.CLUSTER_MODES),
            index=list(preferences.CLUSTER_MODES).index(prefs.graph_cluster),
            format_func=lambda value: "按实体类型" if value == "type" else "按来源消息",
            horizontal=True,
            help="按类型看「这批信息里人/机构/地点各占多少」；按消息看「哪条消息贡献了哪一块」。",
        )
        edge_labels = st.toggle("显示关系标签", value=prefs.show_edge_labels,
                                help="关掉后画布更干净，关系类型在下方清单里仍然能看到。")
        formats = st.multiselect(
            "默认勾选的导出格式",
            options=list(ExportFormat),
            default=[item for item in prefs.export_formats],
            format_func=lambda item: EXPORT_LABEL[item],
            help="只影响 ④ 导出页打开时默认勾上的那几个，不会限制你临时改选。",
        )
        full_sources = st.toggle(
            "Markdown 附来源消息全文",
            value=prefs.include_full_sources,
            help="关闭时每条来源只摘前 300 字；打开后全文附上，适合需要逐字回查的场合。",
        )
        if st.form_submit_button("保存设置", type="primary", use_container_width=True):
            if not formats:
                st.error("至少留一种默认导出格式。")
            else:
                preferences.save(
                    data_dir,
                    prefs.__class__(
                        **{
                            **_as_dict(prefs),
                            "node_label_mode": label_mode,
                            "graph_cluster": cluster,
                            "show_edge_labels": edge_labels,
                            "default_formats": tuple(item.value for item in formats),
                            "include_full_sources": full_sources,
                        }
                    ),
                )
                _say_saved("已保存。图谱与导出页会按新默认值显示。")

    st.divider()
    components.fields(
        [
            ("导出目录", str(settings.export_dir)),
            ("命名规则", "graph-YYYYMMDD-HHMMSS.<后缀>，不覆盖旧文件"),
            ("修改导出目录", "改 `.env` 里的 CREATORFLOW_EXPORT_DIR 后重启"),
        ]
    )


# ── 04 隐私与出网 ───────────────────────────────────────────────────────
def _privacy_tab(prefs: preferences.Preferences, data_dir: Path) -> None:
    with st.form("cf_pref_privacy"):
        locked = st.toggle(
            "完全本机（禁止任何外发）",
            value=prefs.local_only,
            help=(
                "打开后，所有发往非本机地址的模型请求会在发出前被拦下并计数。"
                "要用云端模型必须先关掉它。"
            ),
        )
        redact = st.toggle(
            "导出前脱敏",
            value=prefs.redact_export,
            help="把电话、证件、邮箱、IP 与自定义词换成 〔类型N〕，并在导出件旁边落一份反查表。",
        )
        terms = st.text_area(
            "额外要隐藏的词（逗号分隔，可留空）",
            value=prefs.redact_terms,
            height=70,
            placeholder="客户名、项目代号、内部编号（少于 2 个字的词会被忽略）",
        )
        if st.form_submit_button("保存设置", type="primary", use_container_width=True):
            preferences.save(
                data_dir,
                prefs.__class__(
                    **{
                        **_as_dict(prefs),
                        "local_only": locked,
                        "redact_export": redact,
                        "redact_terms": terms,
                    }
                ),
            )
            _say_saved("已保存。下一次请求/导出即按新设置执行。")

    st.divider()
    security_panel.render_audit_block(
        locked=prefs.local_only,
        redact_on=prefs.redact_export,
        term_count=len(prefs.terms),
    )


# ── 05 数据与关于 ───────────────────────────────────────────────────────
def _data_tab(repo, settings: Settings, data_dir: Path) -> None:
    db_path = Path(settings.db_path)
    size = db_path.stat().st_size / 1024 if db_path.exists() else 0
    nodes, edges = repo.graph_counts()
    summary = review_service.summarize(repo)
    components.fields(
        [
            ("数据库", f"{db_path}（{size:.0f} KB）"),
            ("偏好文件", str(preferences.prefs_path(data_dir))),
            ("消息", str(repo.count_messages())),
            ("提取记录", str(repo.count_extractions())),
            ("候选实体", f"{summary.entity_total}（待审 {summary.entity_pending}）"),
            ("候选关系", f"{summary.relation_total}（待审 {summary.relation_pending}）"),
            ("图谱", f"{nodes} 节点 / {edges} 条关系"),
            ("导出记录", str(repo.count_exports())),
        ]
    )

    st.divider()
    st.markdown("**存储位置**")
    origin = "自定义" if settings.data_home is not None else "默认（程序目录下 data/）"
    st.caption(
        f"当前数据目录：`{settings.data_dir}`　·　{origin}。"
        "数据库、偏好设置、导入的原件都在这里；"
        f"导出文件在 `{settings.export_dir}`，日志在 `{settings.log_dir}`。"
    )
    if settings.data_home is not None:
        st.caption(f"由 `{config_settings.home_file()}` 指定；删掉这个文件就回到默认目录。")
    with st.form("cf_data_dir"):
        target = st.text_input(
            "新的数据目录",
            value="",
            placeholder=r"例如 D:\CreatorFlowData",
            help="留空不提交。相对路径按程序目录解析；目录不存在会自动创建。",
        )
        copy_existing = st.checkbox("把现有数据复制过去（推荐）", value=True)
        moved = st.form_submit_button("切换数据目录")
    if moved:
        _switch_data_dir(settings, target.strip(), copy_existing)

    st.divider()
    st.markdown("**清空内容数据**")
    st.caption(
        "删除所有消息、候选、图谱与审核事件；**导出目录里的文件不会动**，"
        "需要时用 `python scripts/reset_data.py --yes` 连文件一起清。"
    )
    confirm = st.text_input("输入「清空」以确认", key="cf_clear_confirm", placeholder="清空")
    if st.button("清空内容数据", disabled=confirm.strip() != "清空"):
        for message in repo.list_messages():
            repo.delete_message(message.id)
        repo.clear_graph()
        repo.clear_events()
        st.session_state.pop(runtime.SELECTED_MESSAGE, None)
        st.session_state.pop("cf_clear_confirm", None)
        flash.put("已清空。偏好设置保留。", tone="warning")
        st.rerun()

    st.divider()
    st.markdown("**四条规则（不随设置改变）**")
    st.markdown(
        "1. 模型输出契约里没有 `review_status`，多写一个字段整份作废；\n"
        "2. `evidence` 必须能在原文里逐字找到，找不到会被标出来；\n"
        "3. 关系两端必须对得上实体，对不上就丢弃并记问题；\n"
        "4. 只有人采纳的条目才进图谱、才进导出。"
    )
    st.caption(f"CreatorFlow v{__version__} · Python {settings.python_version}")


def _as_dict(prefs: preferences.Preferences) -> dict:
    from dataclasses import asdict

    return asdict(prefs)


def _switch_data_dir(settings: Settings, raw: str, copy_existing: bool) -> None:
    """换数据目录：先把旧数据复制过去，再写指针文件（顺序不能反）。"""
    if not raw:
        st.warning("先填一个目录。")
        return
    if worker.busy():
        st.warning("有提取任务在跑，等它结束再换目录——否则正在写的那条会落在旧库里。")
        return
    target = Path(raw).expanduser()
    if not target.is_absolute():
        target = (Path(settings.root) / target).resolve()
    current = Path(settings.data_dir).resolve()
    if target == current:
        st.info("这就是当前目录。")
        return
    try:
        counts = (
            storage_service.migrate_data(current, target, db_name=Path(settings.db_path).name)
            if copy_existing
            else {"uploads": 0}
        )
        config_settings.set_data_dir(target)
    except Exception as exc:  # noqa: BLE001 - 任何失败都要如实显示，而不是白屏
        st.error(f"切换失败：{exc}")
        return
    runtime.repo_for.clear()
    st.session_state.pop(runtime.SELECTED_MESSAGE, None)
    copied = f"，连同 {counts['uploads']} 个原件一起复制" if counts.get("uploads") else ""
    flash.put(f"数据目录已切到 {target}{copied}。")
    st.rerun()


def render(settings: Settings, base: Settings | None = None) -> None:
    repo = runtime.get_repo(settings)
    data_dir = Path(settings.db_path).parent
    prefs = preferences.load(data_dir)
    base = base or settings
    stored = credentials.load(data_dir)
    effective = connection.effective_settings(base, stored.api_key if stored else "")

    components.page_header(
        "设置",
        "模型连接、提取偏好、图谱与导出的默认值、隐私与数据。左侧栏只保留流程导航。",
        eyebrow="CREATORFLOW · 设置",
        readout=_readout(effective, repo),
        page_key="settings",
    )
    common.mode_banner(effective)
    _flash_saved()

    # 用「分段选择」而不是 st.tabs：tabs 的选中项不跨 rerun 保存，
    # 在「04 隐私」点保存会整页重跑并弹回「01 模型连接」——用户会以为没保存成功。
    labels = [_TAB_CONN, _TAB_EXTRACT, _TAB_GRAPH, _TAB_PRIVACY, _TAB_DATA]
    picker = getattr(st, "segmented_control", None)
    if picker is not None:
        picked = picker(
            "设置分组",
            options=labels,
            default=labels[0],
            key="cf_settings_section",
            label_visibility="collapsed",
        )
        section = picked or labels[0]
    else:  # pragma: no cover - 老版本 Streamlit 的兜底
        section = st.radio(
            "设置分组", labels, horizontal=True, key="cf_settings_section",
            label_visibility="collapsed",
        )

    st.divider()
    if section == _TAB_CONN:
        _connection_tab(base, effective, data_dir)
    elif section == _TAB_EXTRACT:
        _extract_tab(prefs, data_dir)
    elif section == _TAB_GRAPH:
        _graph_tab(prefs, data_dir, settings)
    elif section == _TAB_PRIVACY:
        _privacy_tab(prefs, data_dir)
    else:
        _data_tab(repo, settings, data_dir)

    common.footer(settings, __version__, page="设置")
