"""把页面语言标记成中文，拦住浏览器的"整页自动翻译"。

为什么需要这个文件（2026-10-29 用户实测）：
Streamlit 自带的 `index.html` 写着 `<html lang="en">`，Edge/Chrome 因此会认为这是个
**英文页面**并弹出"翻译 英语 页面?"。用户点了翻译之后，浏览器会复制/替换 DOM 节点，
而 Streamlit 的 React 在下次重渲染时按旧引用去 `removeChild`，于是抛出

    NotFoundError: Failed to execute 'removeChild' on 'Node'

（中文界面里显示为「未找到错误：未能在"节点"上执行 "removeChild"」）。
这不是应用逻辑的错，但用户看到的就是"加个 key 就报错"，所以在本机就地修掉：
组件是**同源**的（同一个 localhost:8501），所以 iframe 里的脚本能改父页面的 `lang`
与 `<head>`。跨域或权限被拒时静默放弃——它只是个尽力而为的兜底。
"""

from __future__ import annotations

import streamlit.components.v1 as components

_HINT = """
<script>
(function () {
  try {
    var doc = parent.document;
    if (!doc || !doc.documentElement) { return; }
    // 1) 声明这是中文页面：浏览器就不会再"建议翻译英文字段"
    doc.documentElement.lang = "zh-CN";
    // 2) 双保险：老的 notranslate 约定
    if (!doc.querySelector('meta[name="google"][content="notranslate"]')) {
      var meta = doc.createElement("meta");
      meta.setAttribute("name", "google");
      meta.setAttribute("content", "notranslate");
      doc.head.appendChild(meta);
    }
  } catch (err) {
    /* 同源策略或父页面不可达：忽略，不影响应用本身 */
  }
})();
</script>
"""


def apply_language_hints() -> None:
    """在页面里插一段零高度组件，尽力把父页面标记成中文、禁止整页翻译。

    每次 rerun 都会插一次，但脚本是幂等的（已有 meta 就不再追加）。
    """
    components.html(_HINT, height=0, scrolling=False)
