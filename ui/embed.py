"""零高度的同源 iframe 注入：把脚本塞进页面，但不占版面的高。

为什么要单独一层（Streamlit 1.66 起）：
`st.components.v1.html` 已标记弃用，官方指定的替代是 `st.iframe`。但 `st.iframe`
的 `height` 要过 `validate_height()`，传 `<= 0` 会直接抛 `StreamlitInvalidHeightError`；
而本项目的三处注入全是「零高度的纯脚本」——语言标记（`ui/html_hints.py`）、小鱼引擎
（同文件）、索引跟随与快捷键（`ui/graph_view.py`）——它们借同源 iframe 去改
`parent.document`，视觉上一格都不该占。

为什么不能只写 `height="content"`（2026-11-11 实测，CDP 量的）：
官方文档说 `content` 会按内容自适应，但 `<script>` 文档实测被兜底成 **150px**，
页面上就是一条空白带（`height` 属性写的是 `150px`，`html/body` 压到 0 也没用）。
所以这里两手一起上：
1. `height=1`（校验要求必须 > 0），占位尽可能小；
2. 片段开头自带一段收尾脚本，从 iframe 内部把**自己**压平：`height:0 !important`
   盖掉 `.stIFrame` 的类样式，`display:block` 去掉 inline 带来的基线间隙
   （实测 7.59px），`margin/border:0` 让父容器 `stElementContainer` 跟着塌到 0。

安全边界：`st.iframe` 会**原样执行**片段里的脚本，还能碰父页面 DOM，所以
`fragment` 只能是本仓库里写死的字符串，绝不接受资料、模型输出、query 参数之类的外部内容。
"""

from __future__ import annotations

import streamlit as st

# 收尾脚本 + 压平文档。顺序有讲究：先让文档 0 高（避免加载瞬间闪一下滚动条），
# 再把 iframe 元素本身压平。整段包在 try 里：父页面不可达时静默放弃，不影响业务。
_COLLAPSE = (
    "<style>html,body{margin:0;padding:0;height:0;overflow:hidden}</style>"
    "<script>(function(){try{"
    "var f=window.frameElement;if(!f){return;}"
    "var s=f.style;"
    "s.setProperty('height','0','important');"
    "s.setProperty('min-height','0','important');"
    "s.setProperty('margin','0','important');"
    "s.setProperty('padding','0','important');"
    "s.setProperty('border','0','important');"
    "s.setProperty('display','block','important');"
    "var box=f.parentElement;"
    "if(box&&box.getAttribute('data-testid')==='stElementContainer'){"
    "box.style.setProperty('height','0','important');"
    "box.style.setProperty('min-height','0','important');"
    "box.style.setProperty('overflow','hidden','important');"
    "}"
    "}catch(e){}})();</script>"
)


def push_script(fragment: str) -> None:
    """注入一段写死的 HTML/脚本，且不占版面高度。"""
    if not hasattr(st, "iframe"):
        # requirements.txt 钉了 streamlit==1.66.1，到这里说明环境被换过。
        # 给一句能照着查的中文，而不是让 AttributeError 冒到界面上。
        raise RuntimeError(
            "当前 Streamlit 没有 st.iframe（需要 1.63 及以上）。"
            "请按 requirements.txt 重新安装依赖：pip install -r requirements.txt"
        )
    st.iframe(_COLLAPSE + fragment, height=1)
