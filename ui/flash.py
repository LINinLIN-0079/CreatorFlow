"""一次性提示条：先排队，下一轮再显示。

Streamlit 的页面是"从上到下执行一遍"：`st.success("已保存")` 后面紧跟
`st.rerun()`，那条提示在本轮写完就随重跑一起消失，用户什么也看不到。
所以凡是"先干活、再刷新"的地方都得先排队，等下一轮渲染到页面头部时再弹。

用法：
    flash.put("已采纳 12 个实体。")     # 干活的分支里，后面跟 st.rerun()
    flash.show()                        # 每个页面 render() 开头调一次
"""

from __future__ import annotations

import streamlit as st

_KEY = "cf_flash"

_TONES = {
    "success": st.success,
    "warning": st.warning,
    "error": st.error,
    "info": st.info,
}


def put(message: str, tone: str = "success") -> None:
    """排一条提示，等下一次 rerun 时显示。同一轮可以排多条，按顺序出现。"""
    if not message:
        return
    queue = st.session_state.get(_KEY)
    if not isinstance(queue, list):
        queue = []
        st.session_state[_KEY] = queue
    queue.append((tone, message))


def show() -> None:
    """显示并清空排队的提示。放在页面正文的最前面调用。"""
    queue = st.session_state.pop(_KEY, [])
    for tone, message in queue:
        _TONES.get(tone, st.info)(message)
