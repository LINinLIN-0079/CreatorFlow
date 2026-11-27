"""视觉层：方向 D「案卷 / Dossier」的令牌与全局皮肤。

为什么单独一层：四页要长成同一份档案，颜色、字号、边框、动效只能有一处定义。
页面里不许再写颜色或 px 值，一律用这里给出的 class（见 ui/components.py）。

约束：不引第三方依赖、不加载外部字体；只用 Streamlit 自带的 markdown 注入 CSS。
配色同时写进 `.streamlit/config.toml` 的 [theme]，让原生控件（复选框、滑块、
弹窗遮罩）跟 CSS 不打架——两处改色时必须一起改。
"""

from __future__ import annotations

import streamlit as st

# 与 .streamlit/config.toml 的 [theme] 段一一对应
PAPER = "#E8E1D2"
PAPER_HI = "#F1EBDE"
PAPER_LO = "#DDD4C0"
INK = "#17140D"
INK_2 = "#2E2A20"
MUTED = "#4F4835"
MUTED_2 = "#57503F"
OXIDE = "#9E2B1B"
OXIDE_INK = "#8A2415"
WARN = "#8A5A0B"
OK = "#2F5D3A"

# 纸纹：内联 SVG 噪点，0 个文件；铺在固定的伪元素上，滚动时不闪
_GRAIN = (
    "url(\"data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='160' "
    "height='160'%3E%3Cfilter id='n'%3E%3CfeTurbulence type='fractalNoise' "
    "baseFrequency='.9' numOctaves='3'/%3E%3C/filter%3E%3Crect width='160' height='160' "
    "filter='url(%23n)'/%3E%3C/svg%3E\")"
)

CSS = f"""
<style>
:root {{
  --cf-paper:{PAPER}; --cf-paper-hi:{PAPER_HI}; --cf-paper-lo:{PAPER_LO};
  --cf-ink:{INK}; --cf-ink-2:{INK_2};
  --cf-muted:{MUTED}; --cf-muted-2:{MUTED_2};
  --cf-rule:rgba(23,20,13,.26); --cf-rule-soft:rgba(23,20,13,.12);
  --cf-oxide:{OXIDE}; --cf-oxide-ink:{OXIDE_INK};
  --cf-oxide-soft:rgba(158,43,27,.09);
  --cf-warn:{WARN}; --cf-ok:{OK};
  --cf-mono:"Cascadia Mono",Consolas,"Courier New",monospace;
  --cf-sans:"Microsoft YaHei UI","Microsoft YaHei","PingFang SC","Hiragino Sans GB",
            "Source Han Sans SC","Noto Sans CJK SC",system-ui,sans-serif;
  --cf-serif:Georgia,"Times New Roman","Songti SC",serif;
  --cf-ease:cubic-bezier(.2,.9,.3,1);
}}

/* ── 底：纸、墨、纸纹 ───────────────────────────────────────── */
.stApp {{ background:var(--cf-paper); color:var(--cf-ink); font-family:var(--cf-sans); }}
.stApp::before {{
  content:""; position:fixed; inset:0; pointer-events:none; z-index:0;
  opacity:.045; mix-blend-mode:multiply; background-image:{_GRAIN};
}}
[data-testid="stMain"] {{ position:relative; z-index:1; }}
[data-testid="stHeader"] {{ background:transparent; }}
[data-testid="stToolbar"] {{ right:8px; }}
[data-testid="stMainBlockContainer"] {{
  padding:1.6rem 2.2rem 1.8rem; max-width:1320px;
  animation:cf-settle .2s var(--cf-ease) both;
}}
[data-testid="stDecoration"] {{ display:none; }}

/* ── 字 ─────────────────────────────────────────────────────── */
.stApp h1, .stApp h2, .stApp h3, .stApp h4 {{ color:var(--cf-ink); letter-spacing:-.005em; }}
.stApp h1 {{ font-size:31px; font-weight:650; line-height:1.18; margin:0 0 .3rem; }}
.stApp h2 {{ font-size:19px; font-weight:650; margin:.2rem 0 .4rem; }}
.stApp h3 {{ font-size:15px; font-weight:650; margin:.2rem 0 .3rem; }}
.stApp p, .stApp li {{ font-size:13.5px; line-height:1.7; }}
[data-testid="stMarkdownContainer"] p {{ color:var(--cf-ink-2); }}
.stApp strong {{ font-weight:650; color:var(--cf-ink); }}
.stApp a {{ color:var(--cf-oxide-ink); text-decoration:none; border-bottom:1px solid var(--cf-rule); }}
.stApp a:hover {{ border-bottom-color:var(--cf-oxide); }}
.stApp code {{ font-family:var(--cf-mono); font-size:12px; background:rgba(23,20,13,.05);
  border:1px solid var(--cf-rule-soft); border-radius:0; color:var(--cf-ink); padding:.05rem .3rem; }}
.stApp pre {{ border-radius:0; }}
/* 代码块（导出预览就是 markdown 源码）：底色压成纸白，逐字 token 统一到墨色，
   否则 Streamlit 自带的深色 token 配色会在纸面上糊成 2:1 的灰字。 */
[data-testid="stCode"] pre, [data-testid="stCodeBlock"] pre,
.stApp pre:has(> code) {{
  background:var(--cf-paper-hi) !important; border:1px solid var(--cf-rule-soft);
  padding:.7rem .8rem !important;
}}
[data-testid="stCode"] pre code, [data-testid="stCode"] pre code span,
.stApp pre code span, .stApp pre .token {{
  color:var(--cf-ink-2) !important; background:transparent !important;
}}
.stApp pre code .token.string, .stApp pre code .token.title {{
  color:var(--cf-oxide-ink) !important;
}}
.stApp hr, .stApp [data-testid="stDivider"] {{ border-color:var(--cf-rule-soft); }}
[data-testid="stCaptionContainer"] p, .stApp .stCaption p {{
  font-size:13px !important; color:var(--cf-muted) !important; line-height:1.66;
  max-width:72ch;
}}
/* 1.66 的 caption 容器自己带 color/opacity，会盖住 p 上的规则——容器一起压平 */
[data-testid="stCaptionContainer"], .stApp .stCaption {{
  opacity:1 !important; color:var(--cf-muted) !important;
}}
[data-testid="stCaptionContainer"] > div, [data-testid="stCaptionContainer"] span,
[data-testid="stCaptionContainer"] em, [data-testid="stCaptionContainer"] strong {{
  opacity:1 !important; color:var(--cf-muted) !important;
}}

/* ── 按钮：印章 ─────────────────────────────────────────────── */
.stButton button, .stDownloadButton button, .stFormSubmitButton button,
[data-testid="stBaseButton-secondary"], [data-testid="stBaseButton-primary"] {{
  border-radius:0; box-shadow:none; font-family:var(--cf-sans); font-size:12.5px;
  letter-spacing:.02em; padding:.42rem .92rem; min-height:0; background:var(--cf-paper-hi);
  color:var(--cf-ink); border:1px solid var(--cf-ink);
  transition:background .18s ease, color .18s ease, border-color .18s ease,
             transform .16s var(--cf-ease);
}}
.stButton button:hover, .stDownloadButton button:hover, .stFormSubmitButton button:hover,
[data-testid="stBaseButton-secondary"]:hover {{
  background:var(--cf-ink); color:var(--cf-paper-hi); border-color:var(--cf-ink);
}}
.stButton button:active, .stDownloadButton button:active, .stFormSubmitButton button:active {{
  transform:scale(.975);
}}
.stButton button:focus:not(:active), .stFormSubmitButton button:focus:not(:active) {{
  box-shadow:0 0 0 2px var(--cf-paper), 0 0 0 3px var(--cf-oxide);
}}
[data-testid="stBaseButton-primary"], .stButton button[kind="primary"],
.stFormSubmitButton button[kind="primary"] {{
  background:var(--cf-ink); color:var(--cf-paper-hi); border-color:var(--cf-ink);
}}
[data-testid="stBaseButton-primary"]:hover, .stButton button[kind="primary"]:hover,
.stFormSubmitButton button[kind="primary"]:hover {{
  background:var(--cf-oxide); border-color:var(--cf-oxide); color:#F4EEE1;
}}
.stButton button:disabled, .stFormSubmitButton button:disabled,
.stDownloadButton button:disabled {{
  background:transparent; color:var(--cf-muted-2); border-color:var(--cf-rule-soft);
  opacity:.55;
}}

/* ── 输入：一格一格填 ───────────────────────────────────────── */
[data-baseweb="input"], [data-baseweb="textarea"], [data-baseweb="select"] > div {{
  border-radius:0 !important; background:var(--cf-paper-hi) !important;
  border-color:var(--cf-rule) !important; box-shadow:none !important;
}}
[data-baseweb="input"]:focus-within, [data-baseweb="textarea"]:focus-within,
[data-baseweb="select"] > div:focus-within {{
  border-color:var(--cf-ink) !important; box-shadow:inset 0 0 0 1px var(--cf-ink) !important;
}}
[data-baseweb="input"] input, [data-baseweb="textarea"] textarea {{
  color:var(--cf-ink) !important; font-size:13px !important; font-family:var(--cf-sans);
}}
[data-baseweb="input"] input::placeholder, [data-baseweb="textarea"] textarea::placeholder {{
  color:var(--cf-muted-2); opacity:.8;
}}
[data-testid="stWidgetLabel"] p, [data-testid="stWidgetLabel"] label {{
  font-size:12px; color:var(--cf-muted); letter-spacing:.01em; margin-bottom:.15rem;
}}
[data-testid="stForm"] {{ border:none; padding:0; }}
[data-baseweb="menu"], [data-baseweb="popover"] [role="listbox"] {{
  border-radius:0; border:1px solid var(--cf-ink); background:var(--cf-paper-hi);
}}
[role="option"]:hover {{ background:var(--cf-oxide-soft) !important; }}
/* 多选标签：默认用 primaryColor 填成一片墨块，改成纸面小票。
   1.66 的 Tag 不带 data-baseweb="tag"，只能从容器 stMultiSelectTagsContainer 里挑。 */
[data-testid="stMultiSelectTagsContainer"] > *,
[data-baseweb="tag"] {{
  border-radius:0 !important; background:var(--cf-paper-hi) !important;
  border:1px solid var(--cf-rule) !important; height:auto !important; padding:1px 5px;
}}
[data-testid="stMultiSelectTagsContainer"] *,
[data-baseweb="tag"] span, [data-baseweb="tag"] div {{
  color:var(--cf-ink) !important; font-size:11.5px; background:transparent !important;
}}
[data-testid="stMultiSelectTagsContainer"] svg,
[data-baseweb="tag"] svg {{ fill:var(--cf-oxide-ink) !important; }}
/* 多选：整行宽度 + 单行横向滚动。1.66 没有 data-baseweb 标记，
   值容器高度是钉死的，硬换行会让第二行压住下面的按钮，所以不换行。 */
[data-testid="stMultiSelect"] {{ max-width:100%; }}
[data-testid="stMultiSelectTagsContainer"] {{
  flex-wrap:nowrap; overflow-x:auto; overflow-y:hidden;
}}
[data-testid="stMultiSelectTagsContainer"] > * {{ flex:0 0 auto; }}
[data-testid="stMultiSelectTagsContainer"] > * span {{
  display:inline-block; max-width:11rem; overflow:hidden; text-overflow:ellipsis;
  white-space:nowrap; vertical-align:bottom;
}}
[data-testid="stMultiSelectTagsContainer"]::-webkit-scrollbar {{ height:6px; }}
[data-testid="stMultiSelectTagsContainer"]::-webkit-scrollbar-track {{ background:transparent; }}
[data-testid="stMultiSelectTagsContainer"]::-webkit-scrollbar-thumb {{ background:var(--cf-muted); }}
[data-baseweb="slider"] [data-testid="stSliderTickBar"] {{ display:none; }}
[data-testid="stCheckbox"] label p {{ font-size:12.5px; }}

/* ── 表格 ───────────────────────────────────────────────────── */
[data-testid="stDataFrame"], [data-testid="stDataFrameResizable"] {{
  border:1px solid var(--cf-rule); border-radius:0;
}}
[data-testid="stDataFrame"] * {{ font-family:var(--cf-sans); }}
[data-testid="stTable"] table {{ border:1px solid var(--cf-rule); }}
[data-testid="stTable"] th {{ font-family:var(--cf-mono); font-size:10px; letter-spacing:.08em;
  text-transform:uppercase; color:var(--cf-muted); background:var(--cf-paper-lo); }}

/* ── 提示条：整框墨线，不做彩色侧边条 ───────────────────────── */
/* 1.66 的真实结构是 stAlertContainer（底色由 emotion 类注入）→ 必须 !important */
[data-testid="stAlertContainer"], [data-testid="stAlert"] {{
  border-radius:0 !important; border:1px solid var(--cf-rule) !important;
  background:var(--cf-paper-hi) !important; color:var(--cf-ink) !important;
  box-shadow:none !important; padding:.62rem .85rem !important;
}}
[data-testid^="stAlertContent"] {{ background:transparent !important; color:var(--cf-ink-2) !important; }}
[data-testid="stAlertContainer"] p, [data-testid^="stAlertContent"] p {{
  font-size:12.5px !important; line-height:1.68 !important; color:var(--cf-ink-2) !important;
  max-width:74ch;
}}
/* 图标保留：类型不能只靠底色区分（色弱/灰度打印下会全变成“一块框”）。
   1.66 的 alert 图标是 span[data-testid="stIconMaterial"]，不是 svg。 */
[data-testid="stAlertContainer"] [data-testid="stIconMaterial"] {{
  color:var(--cf-ink-2) !important; font-size:17px; line-height:1.4;
}}
[data-testid="stAlertContainer"]:has([data-testid="stAlertContentInfo"]) {{
  background-color:var(--cf-paper-lo) !important; border-color:var(--cf-muted) !important;
}}
[data-testid="stAlertContainer"]:has([data-testid="stAlertContentInfo"])
  [data-testid="stIconMaterial"] {{ color:var(--cf-muted) !important; }}
[data-testid="stAlertContainer"]:has([data-testid="stAlertContentWarning"]) {{
  background-color:rgba(138,90,11,.07) !important; border-color:var(--cf-warn) !important;
}}
[data-testid="stAlertContainer"]:has([data-testid="stAlertContentWarning"])
  [data-testid="stIconMaterial"] {{ color:var(--cf-warn) !important; }}
[data-testid="stAlertContainer"]:has([data-testid="stAlertContentError"]) {{
  background-color:rgba(138,36,21,.06) !important; border-color:var(--cf-oxide) !important;
  animation:cf-shake .42s cubic-bezier(.36,.07,.19,.97) both;
}}
[data-testid="stAlertContainer"]:has([data-testid="stAlertContentError"])
  [data-testid="stIconMaterial"] {{ color:var(--cf-oxide-ink) !important; }}
/* 成功框：一条墨绿线从左扫到底，代替"跳一下"那种庆祝感 */
[data-testid="stAlertContainer"]:has([data-testid="stAlertContentSuccess"]) {{
  background-color:rgba(47,93,58,.06) !important; border-color:var(--cf-ok) !important;
  background-image:linear-gradient(90deg,var(--cf-ok),var(--cf-ok));
  background-repeat:no-repeat; background-position:left top;
  background-size:0% 1px; animation:cf-wipe-line .32s var(--cf-ease) forwards;
}}
[data-testid="stAlertContainer"]:has([data-testid="stAlertContentSuccess"])
  [data-testid="stIconMaterial"] {{ color:var(--cf-ok) !important; }}

/* ── 折叠：五个入口是附录，不是按钮堆 ───────────────────────── */
[data-testid="stExpander"] details {{
  border:1px solid var(--cf-rule); border-radius:0; background:var(--cf-paper-hi);
  transition:border-color .18s ease;
}}
[data-testid="stExpander"] details:hover {{ border-color:rgba(23,20,13,.42); }}
[data-testid="stExpander"] summary {{
  padding:.5rem .8rem; font-size:12.5px; font-weight:600; color:var(--cf-ink);
  border-radius:0;
}}
/* 悬停只加深边框 + 一点点墨色底：氧化红是「要人确认」的信号，不该被鼠标蹭亮 */
[data-testid="stExpander"] summary:hover {{ background:rgba(23,20,13,.045); }}
/* 打开的那一格用墨框 + 纸白，一眼能看出「这里现在是展开的」 */
[data-testid="stExpander"] details[open] {{
  border-color:var(--cf-ink); background:var(--cf-paper);
}}
[data-testid="stExpander"] details[open] > summary {{ background:var(--cf-paper-hi); }}
[data-testid="stExpander"] summary svg {{ color:var(--cf-muted); }}
[data-testid="stExpander"] [data-testid="stExpanderDetails"] {{
  border-top:1px solid var(--cf-rule-soft); padding:.7rem .8rem .9rem;
}}

/* ── 分段 / 标签页 ──────────────────────────────────────────── */
.stTabs [data-baseweb="tab-list"] {{ gap:0; border-bottom:1px solid var(--cf-ink); }}
.stTabs [data-baseweb="tab"] {{
  height:auto; padding:.5rem .9rem; background:transparent; border-radius:0;
  font-size:12.5px; color:var(--cf-muted);
}}
.stTabs [data-baseweb="tab"]:hover {{ color:var(--cf-ink); background:var(--cf-oxide-soft); }}
.stTabs [aria-selected="true"] {{ color:var(--cf-ink); font-weight:600; }}
.stTabs [data-baseweb="tab-highlight"] {{ background:var(--cf-oxide); height:2px; }}
.stTabs [data-baseweb="tab-border"] {{ display:none; }}

/* ── 容器、弹窗、状态 ───────────────────────────────────────── */
[data-testid="stVerticalBlockBorderWrapper"] {{ border-radius:0; }}
[data-testid="stVerticalBlockBorderWrapper"]:has(.cf-plate) {{
  border:1px solid var(--cf-rule); background:var(--cf-paper-hi);
}}
[data-testid="stDialog"] > div, div[role="dialog"] {{
  border-radius:0; border:1px solid var(--cf-ink); background:var(--cf-paper-hi);
}}
div[role="dialog"] {{ animation:cf-pop .18s var(--cf-ease) both; }}
[data-testid="stStatusWidget"], [data-testid="stStatus"] {{
  border:1px solid var(--cf-rule); border-radius:0; background:var(--cf-paper);
  overflow:hidden; position:relative;
}}
[data-testid="stStatusWidget"]::after, [data-testid="stStatus"]::after {{
  content:""; position:absolute; left:0; bottom:0; height:1px; width:34%;
  background:linear-gradient(90deg,transparent,var(--cf-oxide),transparent);
  animation:cf-sweep 1.45s linear infinite;
}}
[data-testid="stStatusWidget"]:has(svg[data-testid="stStatusWidgetIcon"]) {{ animation:none; }}

/* ── 侧栏：卷宗索引 ─────────────────────────────────────────── */
[data-testid="stSidebar"] {{
  background:var(--cf-paper-lo); border-right:1px solid var(--cf-ink);
}}
[data-testid="stSidebar"] [data-testid="stSidebarUserContent"] {{ padding-top:.6rem; }}
[data-testid="stSidebar"] h1, .cf-brand {{
  font-family:var(--cf-mono); font-size:15px; font-weight:600; letter-spacing:.22em;
  text-transform:uppercase; margin:0 0 .1rem; color:var(--cf-ink);
}}
[data-testid="stSidebar"] [data-testid="stCaptionContainer"] p {{
  font-size:12.5px !important; color:var(--cf-muted) !important; max-width:none;
}}
/* 文件上传框里的说明是灰的次级信息，压到可读的墨灰 */
[data-testid="stFileUploaderDropzone"] span, [data-testid="stFileUploaderDropzone"] small,
[data-testid="stFileUploaderDropzoneInstructions"] * {{
  color:var(--cf-muted) !important; opacity:1 !important;
}}
/* 1.66 里 caption 有时直接是 p（不经 stCaptionContainer），一刀切保证对比度 */
[data-testid="stSidebar"] p {{ color:var(--cf-muted) !important; }}
.stApp code, [data-testid="stSidebar"] code {{ color:var(--cf-ink) !important; }}
[data-testid="stSidebar"] hr {{ margin:.6rem 0; border-color:var(--cf-rule-soft); }}
[data-testid="stSidebar"] [role="radiogroup"] {{ gap:2px; }}
[data-testid="stSidebar"] [role="radiogroup"] label {{
  padding:.4rem .5rem; border:1px solid transparent;
  /* 悬停时氧化红从左往右铺过去：用 background-size 扫，不动 transform */
  background-image:linear-gradient(90deg, rgba(158,43,27,.16), rgba(158,43,27,.02));
  background-repeat:no-repeat; background-position:left center; background-size:0% 100%;
  transition:background-size .34s var(--cf-ease), border-color .16s ease;
}}
[data-testid="stSidebar"] [role="radiogroup"] label:hover {{ background-size:100% 100%; }}
[data-testid="stSidebar"] [role="radiogroup"] label p {{ font-size:12.5px; }}
/* 原生圆点换成一颗菱形：未选是细线，选中是氧化红实心。
   正文里的横向单选（内容类型）也走同一套，否则一颗颗圆点会破坏纸面质感。 */
[data-testid="stSidebar"] [role="radiogroup"] label [data-baseweb="radio"] > div:first-of-type,
[data-testid="stSidebar"] [role="radiogroup"] label > div > div:first-child:not([data-testid]) {{
  display:none;
}}
/* 正文里那颗单选（内容类型）保留原生圆点，只把尺寸与间距收小：
   试过换成菱形，BaseWeb 的 label 内部结构跟侧栏不同，会多出一条竖线。 */
.stApp [data-testid="stMain"] [role="radiogroup"] label {{
  padding:.25rem .55rem .25rem .1rem; gap:.1rem;
}}
.stApp [data-testid="stMain"] [role="radiogroup"] label p {{ font-size:13px; }}
[data-testid="stSidebar"] [role="radiogroup"] label::before {{
  content:""; width:5px; height:5px; flex:0 0 auto; margin-right:.5rem;
  background:transparent; border:1px solid var(--cf-muted-2); transform:rotate(45deg);
}}
[data-testid="stSidebar"] [role="radiogroup"] label:has(input:checked)::before {{
  background:var(--cf-oxide); border-color:var(--cf-oxide);
}}
[data-testid="stSidebar"] [role="radiogroup"] label {{
  display:flex; align-items:center;
}}
[data-testid="stSidebar"] [role="radiogroup"] label:has(input:checked) {{
  border-color:var(--cf-ink); background:var(--cf-paper-hi);
}}
[data-testid="stSidebar"] [role="radiogroup"] label:has(input:checked) p {{
  font-weight:600; color:var(--cf-ink);
}}
[data-testid="stSidebar"] [data-baseweb="input"], [data-testid="stSidebar"] [data-baseweb="select"] > div {{
  background:var(--cf-paper) !important;
}}

/* ══ 以下 class 由 ui/components.py 生成 ═════════════════════ */
.cf-eyebrow {{
  font-family:var(--cf-mono); font-size:10.5px; letter-spacing:.16em; text-transform:uppercase;
  color:var(--cf-muted); display:flex; align-items:center; gap:8px; margin:0 0 .45rem;
}}
.cf-eyebrow i {{ width:5px; height:5px; background:var(--cf-oxide); display:block; flex:0 0 auto; }}
.cf-sub {{ font-size:12.5px; color:var(--cf-muted); margin:.15rem 0 .1rem; max-width:66ch; }}

.cf-readout {{ display:flex; border:1px solid var(--cf-rule); background:var(--cf-paper-hi); }}
.cf-readout > div {{ flex:1; padding:.42rem .6rem; border-right:1px solid var(--cf-rule-soft); }}
.cf-readout > div:last-child {{ border-right:0; }}
.cf-readout .k {{
  font-family:var(--cf-sans); font-size:11px; letter-spacing:.02em;
  color:var(--cf-muted); white-space:nowrap;
}}
.cf-readout .v {{ font-family:var(--cf-mono); font-size:17px; line-height:1.3; color:var(--cf-ink); }}
.cf-readout .v.alert {{ color:var(--cf-oxide-ink); }}
.cf-readout .v.roll {{ animation:cf-roll .26s var(--cf-ease) both; }}

.cf-sec {{
  display:flex; align-items:baseline; gap:10px; border-bottom:1px solid var(--cf-rule);
  padding:0 0 .3rem; margin:1.1rem 0 .55rem;
}}
.cf-sec .no {{ font-family:var(--cf-mono); font-size:10.5px; letter-spacing:.12em; color:var(--cf-oxide-ink); }}
.cf-sec .t {{ font-size:13.5px; font-weight:650; color:var(--cf-ink); }}
.cf-sec .h {{
  margin-left:auto; font-family:var(--cf-mono); font-size:10px; letter-spacing:.1em;
  text-transform:uppercase; color:var(--cf-muted-2); white-space:nowrap;
}}

.cf-plate-head {{
  display:flex; align-items:baseline; gap:10px; border-bottom:1px solid var(--cf-rule-soft);
  padding-bottom:.35rem; margin-bottom:.1rem;
}}
.cf-plate-head .no {{ font-family:var(--cf-mono); font-size:10.5px; letter-spacing:.12em; color:var(--cf-oxide-ink); }}
.cf-plate-head .t {{ font-size:13px; font-weight:650; }}
.cf-plate-head .h {{
  margin-left:auto; font-family:var(--cf-mono); font-size:10px; letter-spacing:.1em;
  text-transform:uppercase; color:var(--cf-muted-2);
}}

.cf-receipt {{ display:grid; grid-template-columns:repeat(5,1fr); border:1px solid var(--cf-rule);
  background:var(--cf-paper); }}
.cf-receipt > div {{ padding:.45rem .55rem; border-right:1px solid var(--cf-rule-soft); }}
.cf-receipt > div:last-child {{ border-right:0; }}
.cf-receipt .k {{
  font-family:var(--cf-mono); font-size:10px; letter-spacing:.1em; text-transform:uppercase;
  color:var(--cf-muted-2); white-space:nowrap;
}}
.cf-receipt .v {{ font-size:12.5px; color:var(--cf-ink); word-break:break-word; }}

.cf-fields {{ display:grid; grid-template-columns:1fr 1fr; gap:.1rem 1.4rem; }}
.cf-field {{ padding:.35rem 0; border-bottom:1px solid var(--cf-rule-soft); }}
.cf-field .k {{
  font-family:var(--cf-mono); font-size:10px; letter-spacing:.1em; text-transform:uppercase;
  color:var(--cf-muted-2);
}}
.cf-field .v {{ font-size:13px; color:var(--cf-ink-2); line-height:1.6; }}
.cf-field .v.assume::after {{
  content:"假设"; font-family:var(--cf-mono); font-size:10px; letter-spacing:.08em;
  color:var(--cf-oxide-ink); border:1px solid var(--cf-oxide); padding:0 3px;
  margin-left:6px; vertical-align:1px;
}}

/* 段内小标题（内容支柱 / 渠道计划 / 执行清单）：mono 大写微标签 */
.cf-flabel {{
  font-family:var(--cf-sans); font-size:11px; letter-spacing:.02em;
  color:var(--cf-muted-2); border-bottom:1px solid var(--cf-rule-soft);
  padding-bottom:.25rem; margin:.2rem 0 .5rem;
}}
.cf-step {{ display:flex; gap:.6rem; align-items:baseline; padding:.28rem 0;
  border-bottom:1px solid var(--cf-rule-soft); }}
.cf-step .no {{ font-family:var(--cf-mono); font-size:10.5px; color:var(--cf-oxide-ink); }}
.cf-step .t {{ font-size:13px; color:var(--cf-ink-2); flex:1; }}
.cf-step .m {{ font-family:var(--cf-mono); font-size:10.5px; letter-spacing:.02em;
  color:var(--cf-muted-2); white-space:nowrap; }}

.cf-note {{
  border:1px solid var(--cf-oxide); background:var(--cf-oxide-soft); padding:.5rem .7rem;
  font-size:12.5px; color:var(--cf-ink-2); display:flex; gap:.5rem; align-items:flex-start;
}}
.cf-note > span:last-child {{ max-width:74ch; line-height:1.7; }}
.cf-note .dia {{ color:var(--cf-oxide-ink); font-size:10px; line-height:1.7; }}
.cf-note b {{ color:var(--cf-oxide-ink); }}
.cf-note.wipe {{ background-image:linear-gradient(90deg,var(--cf-oxide-soft),var(--cf-oxide-soft));
  background-repeat:no-repeat; background-size:0% 100%; background-position:left; }}
.cf-note.wipe.on {{ animation:cf-wipe .22s var(--cf-ease) forwards; }}
/* 生成成功：换成墨线收口，红线只在"要人注意"的地方出现 */
.cf-note.ok {{
  border-color:var(--cf-rule); background-color:rgba(47,93,58,.05);
  background-image:linear-gradient(90deg,var(--cf-ink),var(--cf-ink));
  background-repeat:no-repeat; background-position:left top; background-size:0% 1px;
  animation:cf-wipe-line .3s var(--cf-ease) forwards;
}}
.cf-note.ok .dia {{ color:var(--cf-ok); }}
.cf-note.ok b {{ color:var(--cf-ok); }}
/* 生成失败：整框抖一下，抖完停在原地（不是无限循环） */
.cf-note.bad {{ animation:cf-shake .42s cubic-bezier(.36,.07,.19,.97) both; }}
.cf-note.bad .dia {{ color:var(--cf-oxide-ink); }}

.cf-hint {{ font-family:var(--cf-mono); font-size:13px; letter-spacing:.01em;
  color:var(--cf-muted); line-height:1.66; max-width:74ch; }}
.cf-empty {{ border:1px dashed var(--cf-rule); background:transparent; padding:.7rem .9rem; }}
.cf-empty .t {{ font-size:13px; font-weight:650; margin-bottom:.15rem; }}
.cf-empty .d {{ font-size:13px; color:var(--cf-muted); line-height:1.7; max-width:70ch; }}

/* 只读小表：用 grid 行，不用 <table>（tr 上的动画会让边框先露出来） */
.cf-table {{ display:block; border:1px solid var(--cf-rule);
  background:var(--cf-paper-hi); font-size:12.5px; }}
.cf-table .tr {{ display:grid; grid-template-columns:var(--cols); column-gap:.7rem;
  padding:.42rem .55rem; border-bottom:1px solid var(--cf-rule-soft);
  color:var(--cf-ink-2); align-items:start; transition:background .12s ease; }}
.cf-table .tr:last-child {{ border-bottom:0; }}
.cf-table .tr:hover {{ background:var(--cf-oxide-soft); }}
.cf-table .tr.th {{
  font-family:var(--cf-mono); font-size:10.5px; font-weight:500; letter-spacing:.09em;
  color:var(--cf-ink-2); border-bottom:1px solid var(--cf-rule); background:var(--cf-paper-lo);
  white-space:nowrap;
}}
/* 状态列里"要人处理"的字用氧化红顶出来（待核实 / 驳回 / 失败），其余保持墨灰 */
.cf-table .st.risk {{ color:var(--cf-oxide-ink); font-weight:650; }}
.cf-em {{ color:var(--cf-oxide-ink); font-weight:650; }}
.cf-table .num {{ font-family:var(--cf-mono); color:var(--cf-ink); white-space:nowrap; }}
.cf-table .st {{ font-family:var(--cf-mono); font-size:10.5px; letter-spacing:.06em;
  color:var(--cf-muted-2); white-space:nowrap; text-align:right; }}
/* 按钮内部的 markdown 会自带 color，导致深底上的字发黑（1.29:1）——一律继承按钮的色 */
[data-testid^="stBaseButton-"] p,
[data-testid^="stBaseButton-"] div,
[data-testid^="stBaseButton-"] span {{ color:inherit !important; }}

.cf-table .tr.cur {{ background:var(--cf-oxide-soft); }}
.cf-table .tr.cur .st {{ color:var(--cf-oxide-ink); }}
.cf-table .tr.cur .num {{ color:var(--cf-oxide-ink); font-weight:600; }}

/* 文字版清单：左索引 + 右阅读面板（与设计稿 C 同构） */
.cf-reader {{
  display:grid; grid-template-columns:392px minmax(0,1fr); border:1px solid var(--cf-rule);
  background:var(--cf-paper-lo); margin-top:.3rem;
}}
.cf-idx {{ display:flex; flex-direction:column; border-right:1px solid var(--cf-rule);
  max-height:620px; min-height:280px; }}
.cf-idx .hd {{ display:flex; align-items:baseline; gap:.5rem; padding:.42rem .65rem;
  border-bottom:1px solid var(--cf-rule); font-size:10.5px; letter-spacing:.04em;
  color:var(--cf-muted); }}
.cf-idx .hd b {{ margin-left:auto; font-family:var(--cf-mono); font-weight:400;
  font-size:10px; color:var(--cf-muted-2); }}
.cf-idx .hd .miss {{ font-family:var(--cf-mono); font-size:10px; padding:0 4px;
  border:1px solid rgba(158,43,27,.5); color:var(--cf-oxide-ink); background:rgba(158,43,27,.07); }}
.cf-idx ul {{ list-style:none; margin:0; padding:0; overflow:auto; flex:1; }}
.cf-idx li {{ display:grid; grid-template-columns:28px minmax(0,1fr); column-gap:.5rem;
  padding:.3rem .65rem .34rem; border-bottom:1px solid var(--cf-rule-soft); }}
.cf-idx li a {{ display:contents; color:inherit; text-decoration:none; }}
.cf-idx li:hover .tx {{ text-decoration:underline; text-decoration-thickness:1px;
  text-decoration-color:rgba(23,20,13,.32); text-underline-offset:2px; }}
.cf-idx li .no {{ font-family:var(--cf-mono); font-size:10.5px; letter-spacing:.04em;
  color:var(--cf-muted-2); }}
.cf-idx li .tx {{ font-size:12.5px; line-height:1.45; color:var(--cf-ink); }}
.cf-idx li .mt {{ grid-column:2; display:flex; align-items:center; gap:.35rem; margin-top:.16rem;
  font-size:10px; color:var(--cf-muted-2); }}
.cf-idx li .mt .dup {{ font-family:var(--cf-mono); font-size:9.5px; color:var(--cf-muted); }}
.cf-idx li .mt .chip-miss {{ font-size:9.5px; padding:0 3px; border:1px solid rgba(158,43,27,.55);
  background:var(--cf-paper-hi); color:var(--cf-oxide-ink); }}
.cf-idx li.miss {{ background:var(--cf-oxide-soft); box-shadow:inset 4px 0 0 rgba(158,43,27,.8); }}
.cf-idx li.miss .no {{ color:var(--cf-oxide-ink); font-weight:600; }}
.cf-idx li.miss .mt {{ color:rgba(23,20,13,.78); }}
.cf-idx li.sel {{ background:var(--cf-paper-hi); box-shadow:inset 3px 0 0 var(--cf-ink); }}
.cf-idx li.sel .no::before {{ content:"▶"; font-size:6px; vertical-align:2.5px; margin-right:2px; }}
.cf-idx li.sel .tx {{ font-weight:650; }}
.cf-idx li.sel .mt .chip-cur {{ font-size:9.5px; padding:0 3px; border:1px solid var(--cf-rule);
  color:var(--cf-muted); margin-left:auto; }}
.cf-idx li .mt .chip-hit {{ font-size:9.5px; padding:0 3px; border:1px solid var(--cf-ink);
  color:var(--cf-ink); font-weight:650; }}
.cf-idx li.miss.sel {{ background:rgba(158,43,27,.17); }}
.cf-idx li.miss.sel .mt .chip-miss {{ background:var(--cf-paper-hi); color:var(--cf-oxide-ink);
  border-color:var(--cf-oxide); font-weight:650; }}
.cf-pane {{ background:var(--cf-paper-hi); padding:.7rem .95rem 1rem; max-height:620px;
  overflow:auto; }}
.cf-pane .top {{ display:flex; align-items:center; gap:.45rem; font-size:12px;
  color:var(--cf-muted); }}
.cf-pane .top .sid {{ font-family:var(--cf-mono); font-size:10px; padding:0 4px;
  border:1px solid var(--cf-oxide); color:var(--cf-oxide-ink); }}
.cf-pane .top .chip-miss {{ font-size:9.5px; padding:0 3px; border:1px solid var(--cf-oxide);
  background:var(--cf-oxide-soft); color:var(--cf-oxide-ink); }}
.cf-pane h2 {{ font-size:19px; line-height:1.55; font-weight:650; color:var(--cf-ink);
  margin:.45rem 0 .5rem; max-width:34em; letter-spacing:-.005em; }}
.cf-pane .srcline {{ border-top:1px solid var(--cf-rule-soft); padding-top:.45rem;
  font-size:12.5px; color:var(--cf-muted); }}
.cf-pane .srcline b {{ color:var(--cf-ink-2); font-weight:650; }}
.cf-pane .srcline.miss b {{ color:var(--cf-oxide-ink); }}
.cf-pane .gap {{ margin:.55rem 0 .1rem; padding:.4rem .6rem; border:1px solid rgba(158,43,27,.5);
  background:rgba(158,43,27,.055); font-size:12.5px; line-height:1.6; color:var(--cf-ink-2); }}
.cf-pane .gap .dia {{ color:var(--cf-oxide); font-size:9px; margin-right:.4rem; }}
.cf-pane .kpi {{ display:inline-flex; margin:.6rem 0 .1rem; border:1px solid var(--cf-rule-soft); }}
.cf-pane .kpi > div {{ padding:.32rem .6rem; border-right:1px solid var(--cf-rule-soft); }}
.cf-pane .kpi > div:last-child {{ border-right:0; }}
.cf-pane .kpi .k {{ font-size:10.5px; color:var(--cf-muted); }}
.cf-pane .kpi .v {{ font-family:var(--cf-mono); font-size:17px; line-height:1.3; color:var(--cf-ink); }}
.cf-pane .kpi .v.miss {{ color:var(--cf-oxide-ink); }}
.cf-pane .kpi .v.zero {{ color:var(--cf-muted-2); }}
.cf-pane .nb {{ margin-top:.7rem; }}
.cf-pane .nb .nbh {{ font-size:11.5px; color:var(--cf-muted); }}
.cf-pane .nb ul {{ list-style:none; margin:.2rem 0 0; padding:0; }}
.cf-pane .nb li {{ display:flex; align-items:baseline; column-gap:.45rem;
  padding:.22rem 0; border-bottom:1px solid var(--cf-rule-soft); font-size:12.5px;
  line-height:1.5; color:var(--cf-ink-2); }}
.cf-pane .nb li .r {{ flex:0 0 58px; font-size:10.5px; color:var(--cf-muted); }}
.cf-pane .nb li .r.conf {{ color:var(--cf-oxide-ink); font-weight:650; }}
.cf-pane .nb li .m {{ flex:0 0 auto; font-family:var(--cf-mono); font-size:9px;
  letter-spacing:.04em; color:var(--cf-muted); border:1px solid var(--cf-rule-soft); padding:0 2px; }}
.cf-pane .nb li .nn {{ flex:0 0 30px; font-family:var(--cf-mono); font-size:10.5px;
  color:var(--cf-muted-2); }}
.cf-pane .nb li .nn::before {{ content:"→"; margin-right:1px; }}
.cf-pane .nb li .tx {{ flex:1 1 auto; min-width:0; }}
.cf-pane .foot {{ margin-top:.6rem; font-size:10.5px; color:var(--cf-muted-2); }}

.cf-chip {{
  font-family:var(--cf-mono); font-size:10px; letter-spacing:.08em; padding:0 4px;
  border:1px solid var(--cf-rule); color:var(--cf-muted); white-space:nowrap;
}}
.cf-chip.warn {{ border-color:var(--cf-warn); color:var(--cf-warn); }}
.cf-chip.ok {{ border-color:var(--cf-ok); color:var(--cf-ok); }}
.cf-chip.bad {{ border-color:var(--cf-oxide); color:var(--cf-oxide-ink); }}

/* 主张卡：序号 + 正文 + 状态章 */
.cf-cl {{ display:flex; gap:.45rem; align-items:baseline; font-size:13.5px;
  color:var(--cf-ink); line-height:1.6; }}
.cf-cl .no {{ font-family:var(--cf-mono); font-size:9.5px; color:var(--cf-muted-2);
  letter-spacing:.06em; }}
.cf-cl-text {{ flex:1; }}
.cf-cl .cf-stamp {{ margin-left:.4rem; }}
.cf-chips {{ display:flex; gap:.3rem; flex-wrap:wrap; margin:.35rem 0 .1rem; }}
.cf-doc-title {{ font-size:15px; font-weight:650; color:var(--cf-ink);
  letter-spacing:-.005em; margin-bottom:.1rem; }}

.cf-stamp {{
  font-family:var(--cf-mono); font-size:9.5px; letter-spacing:.14em; color:var(--cf-oxide-ink);
  border:1px solid var(--cf-oxide); padding:2px 6px; white-space:nowrap;
}}
.cf-stamp.ok {{ color:var(--cf-ok); border-color:var(--cf-ok); }}
.cf-stamp.no {{ color:var(--cf-oxide-ink); border-color:var(--cf-oxide); }}
.cf-stamp.on {{ animation:cf-stamp .15s var(--cf-ease) both; }}
.cf-strike {{ position:relative; display:inline-block; }}
.cf-strike::after {{
  content:""; position:absolute; left:0; top:52%; height:1px; width:100%;
  background:var(--cf-ink); transform:scaleX(0); transform-origin:left;
}}
.cf-strike.on::after {{ animation:cf-draw .2s var(--cf-ease) both; }}

.cf-foot {{
  display:flex; gap:14px; align-items:baseline; border-top:1px solid var(--cf-rule);
  margin-top:1.6rem; padding-top:.4rem; font-family:var(--cf-mono); font-size:9.5px;
  letter-spacing:.06em; color:var(--cf-muted-2);
  /* 右下角常驻一只折纸鱼（96×70 固定定位），留出它的位置，避免压住版本号 */
  padding-right:108px;
}}
.cf-foot .r {{ margin-left:auto; }}

/* ── 导出弹窗：窄栏里的两列事实表 + 长路径换行 ────────────────── */
.cf-dlg-facts {{
  display:grid; grid-template-columns:64px minmax(0,1fr); gap:.3rem .7rem;
  border:1px solid var(--cf-rule); padding:.55rem .7rem; margin:.55rem 0 .7rem;
}}
.cf-dlg-facts .k {{
  font-family:var(--cf-mono); font-size:9.5px; letter-spacing:.1em;
  color:var(--cf-muted-2); text-transform:uppercase; padding-top:2px;
}}
.cf-dlg-facts .v {{ font-size:13px; color:var(--cf-ink-2); line-height:1.6; }}
.cf-dlg-facts .v.alert {{ color:var(--cf-oxide-ink); font-weight:650; }}

/* 路径这类长串在弹窗里换行，别横着切一半 */
[data-testid="stCode"] pre, [data-testid="stCode"] code {{
  white-space:pre-wrap !important; word-break:break-all; overflow-wrap:anywhere;
}}

/* ── 新手引导：三步条 / 下一步 / 侧栏进度 ────────────────────── */
.cf-guide {{
  border:1px solid var(--cf-rule); background:var(--cf-paper-hi);
  padding:.75rem .9rem .8rem;
}}
.cf-guide .hd {{
  display:flex; align-items:center; gap:6px; font-family:var(--cf-mono);
  font-size:10px; letter-spacing:.14em; text-transform:uppercase;
  color:var(--cf-muted); margin-bottom:.55rem;
}}
.cf-guide .hd i {{ width:5px; height:5px; background:var(--cf-oxide); transform:rotate(45deg); }}
.cf-guide .row {{ display:flex; gap:10px; align-items:stretch; }}
.cf-guide .st {{
  flex:1 1 0; display:grid; grid-template-columns:auto 1fr; gap:0 7px;
  padding:.35rem .5rem; border:1px solid transparent;
}}
.cf-guide .st .no {{
  font-family:var(--cf-mono); font-size:10px; color:var(--cf-muted-2);
  grid-row:1 / span 2; align-self:center; padding-top:1px;
}}
.cf-guide .st .t {{ font-size:13px; font-weight:650; color:var(--cf-ink-2); }}
.cf-guide .st .d {{ font-size:12.5px; color:var(--cf-muted); line-height:1.55; }}
.cf-guide .st.on {{ border-color:var(--cf-ink); background:var(--cf-paper); }}
.cf-guide .st.on .no {{ color:var(--cf-oxide-ink); }}
.cf-guide .st.on .t {{ color:var(--cf-ink); }}
.cf-guide .st.done .no::after {{ content:" ✓"; color:var(--cf-ok); }}
.cf-guide .st.done .t {{ color:var(--cf-muted-2); font-weight:600; }}
.cf-guide .ft {{
  margin-top:.6rem; padding-top:.5rem; border-top:1px solid var(--cf-rule-soft);
  font-size:13px; color:var(--cf-muted); line-height:1.65; max-width:74ch;
}}

.cf-next {{
  display:flex; gap:10px; align-items:baseline; flex-wrap:wrap;
  border-top:1px solid var(--cf-rule-soft); margin-top:1.4rem; padding-top:.55rem;
}}
.cf-next .k {{
  font-family:var(--cf-mono); font-size:10px; letter-spacing:.14em;
  color:var(--cf-oxide-ink); text-transform:uppercase;
}}
.cf-next .t {{ font-size:13px; color:var(--cf-ink-2); font-weight:600; }}
.cf-next .h {{ font-size:13px; color:var(--cf-muted); }}

.cf-journey {{
  border:1px solid var(--cf-rule-soft); padding:.45rem .55rem; margin:.55rem 0 .1rem;
}}
.cf-journey .k {{
  display:block; font-family:var(--cf-mono); font-size:9.5px;
  letter-spacing:.12em; color:var(--cf-muted-2); text-transform:uppercase;
}}
.cf-journey .t {{ display:block; font-size:12.5px; color:var(--cf-ink-2); margin-top:.15rem; }}

/* 保密面板：一眼看出这次运行有没有外发。绿灯=零出网，赭线=有外发。 */
.cf-net {{
  border:1px solid var(--cf-rule); padding:.5rem .6rem; margin:.15rem 0 .5rem;
  display:flex; flex-direction:column; gap:.3rem;
}}
.cf-net b {{ font-family:var(--cf-mono); font-size:15px; letter-spacing:.01em; }}
.cf-net span {{ font-size:11.5px; line-height:1.55; color:var(--cf-muted); }}
.cf-net.cf-net-ok {{ border-color:rgba(47,93,58,.5); background-color:rgba(47,93,58,.06); }}
.cf-net.cf-net-ok b {{ color:var(--cf-ok); }}
.cf-net.cf-net-warn {{ border-color:rgba(158,43,27,.45); background-color:rgba(158,43,27,.06); }}
.cf-net.cf-net-warn b {{ color:var(--cf-oxide-ink); }}
.cf-net-list {{ margin:-.2rem 0 .5rem; }}
.cf-net-row {{
  display:flex; gap:.4rem; align-items:baseline; font-size:11px;
  border-bottom:1px solid var(--cf-rule-soft); padding:.2rem 0;
}}
.cf-net-row span {{ color:var(--cf-muted-2); font-family:var(--cf-mono); font-size:10px; }}
.cf-net-row b {{ flex:1; font-family:var(--cf-mono); font-size:11px; color:var(--cf-ink-2); word-break:break-all; }}

/* ── 动效 ───────────────────────────────────────────────────── */
@keyframes cf-settle {{ from {{ opacity:0; transform:translateY(4px); }} to {{ opacity:1; transform:none; }} }}
@keyframes cf-rise {{ from {{ opacity:0; transform:translateY(6px); }} to {{ opacity:1; transform:none; }} }}
@keyframes cf-draw {{ to {{ transform:scaleX(1); }} }}
@keyframes cf-breathe {{ 0%,100% {{ opacity:.35; transform:scale(.9); }} 50% {{ opacity:1; transform:scale(1.25); }} }}
@keyframes cf-sweep {{ 0% {{ transform:translateX(-100%); }} 100% {{ transform:translateX(320%); }} }}
@keyframes cf-stamp {{
  0% {{ opacity:0; transform:rotate(-2deg) scale(1.4); }}
  62% {{ opacity:1; transform:rotate(-2deg) scale(.97); }}
  100% {{ opacity:1; transform:rotate(-2deg) scale(1); }}
}}
@keyframes cf-wipe {{ to {{ background-size:100% 100%; }} }}
@keyframes cf-wipe-line {{ to {{ background-size:100% 1px; }} }}
@keyframes cf-shake {{
  0%,100% {{ transform:translateX(0); }}
  12% {{ transform:translateX(-5px); }}
  28% {{ transform:translateX(4px); }}
  44% {{ transform:translateX(-3px); }}
  62% {{ transform:translateX(2px); }}
  80% {{ transform:translateX(-1px); }}
}}
@keyframes cf-pop {{ from {{ opacity:0; transform:scale(1.015); }} }}
@keyframes cf-roll {{ from {{ opacity:0; transform:translateY(55%); }} to {{ opacity:1; transform:none; }} }}

/* M7 换页出场：只在换页那一次挂 .cf-enter-mark，之后页内点按钮不重播 */
@keyframes cf-line-drop {{
  from {{ opacity:0; transform:translateY(-8px); }}
  to {{ opacity:1; transform:none; }}
}}
.stApp:has(.cf-enter-mark) h1 {{ animation:cf-rise .3s var(--cf-ease) both; }}
/* 逐行落下：每行自带 --i，45ms 一行，最多到第 18 行（总长 ≈ 810ms） */
.stApp:has(.cf-enter-mark) .cf-line {{
  animation:cf-line-drop .34s cubic-bezier(.2,.7,.3,1) both;
  animation-delay:calc(45ms + min(var(--i, 0), 18) * 45ms);
}}

/* ── 减少动效：状态直接到位，信息一项不少 ───────────────────── */
@media (prefers-reduced-motion: reduce) {{
  *, *::before, *::after {{ animation:none !important; transition:none !important; }}
  .cf-note.wipe {{ background-size:100% 100%; }}
  .cf-stamp, .cf-stamp.on {{ opacity:1; transform:rotate(-2deg); }}
  .cf-strike.on::after {{ transform:scaleX(1); }}
}}

/* ── 窄屏 1366：读数带横向滚动、receipt 折两行 ───────────────── */
@media (prefers-reduced-motion: reduce) {{
  /* 小鱼会一直摆尾；系统里关了动效就别再动 */
  #cf-fish, #cf-fish * {{ animation:none !important; }}
  .cf-reveal {{ animation:none !important; }}
}}

@media (max-width:1439px) {{
  [data-testid="stMainBlockContainer"] {{ padding-left:1.4rem; padding-right:1.4rem; }}
  .cf-receipt {{ grid-template-columns:repeat(3,1fr); }}
  .cf-receipt > div:nth-child(3) {{ border-right:0; }}
  .cf-fields {{ grid-template-columns:1fr; }}
}}

/* ── 窄屏 720：表格横向滚动，不把列压成一条线 ────────────────── */
@media (max-width:720px) {{
  /* 手机上这条小鱼正好压在资料表上；它是装饰，先藏起来 */
  #cf-fish {{ display:none; }}
  .cf-table {{ overflow-x:auto; -webkit-overflow-scrolling:touch; scrollbar-width:thin; }}
  .cf-table::-webkit-scrollbar {{ height:8px; }}
  .cf-table::-webkit-scrollbar-thumb {{ background:var(--cf-muted); }}
  .cf-table .tr {{ min-width:34rem; }}
  [data-testid="stMarkdownContainer"] table {{
    display:block; overflow-x:auto; max-width:100%; -webkit-overflow-scrolling:touch;
  }}
  .cf-readout {{ flex-wrap:wrap; }}
  .cf-readout > div {{
    min-width:45%; border-right:0; border-bottom:1px solid var(--cf-rule-soft);
  }}
  .cf-fields {{ grid-template-columns:1fr; }}
  /* 清单：手机上单栏，索引先给一小窗，面板往下接 */
  .cf-reader {{ grid-template-columns:1fr; }}
  .cf-idx {{ max-height:40vh; min-height:0; border-right:0;
    border-bottom:1px solid var(--cf-rule); }}
  .cf-pane {{ max-height:none; padding:.6rem .7rem .9rem; }}
  .cf-pane h2 {{ font-size:16.5px; }}
  .cf-pane .kpi {{ display:flex; flex-wrap:wrap; }}
  .cf-pane .kpi > div {{ min-width:42%; }}
  .cf-pane .nb li {{ grid-template-columns:52px 26px minmax(0,1fr); }}
}}

</style>
"""


def apply_theme() -> None:
    """注入全局皮肤。每次 rerun 都注入：Streamlit 会重建 DOM，样式必须跟着重来。"""
    st.markdown(CSS, unsafe_allow_html=True)
    from ui.components import reset_lines

    reset_lines()


# ── 动效状态：哪些动效只播一次，靠 session_state 记 ──────────────────
_LAST_PAGE = "cf_last_page"


def enter_marker(page_key: str) -> str:
    """换页出场标记：页面变了（或第一次进来）返回 'cf-enter-mark'，页内 rerun 返回空串。

    为什么按「页面变了」而不是「第一次进这一页」：
    要的效果是切卷宗索引时右侧逐行落下，所以第二次回到同一页也该播；
    而点页面里的按钮（同页 rerun）不能播——那不是动效，是闪烁。
    """
    if not page_key:
        return ""
    last = st.session_state.get(_LAST_PAGE)
    st.session_state[_LAST_PAGE] = page_key
    return "" if last == page_key else "cf-enter-mark"
