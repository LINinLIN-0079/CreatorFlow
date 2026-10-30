"""把页面语言标记成中文（拦住整页翻译），并把「方块小鱼」挂到真实应用上。

为什么需要这个文件（2026-10-29 用户实测）：
Streamlit 自带的 `index.html` 写着 `<html lang="en">`，Edge/Chrome 因此会认为这是个
**英文页面**并弹出"翻译 英语 页面?"。用户点了翻译之后，浏览器会复制/替换 DOM 节点，
而 Streamlit 的 React 在下次重渲染时按旧引用去 `removeChild`，于是抛出

    NotFoundError: Failed to execute 'removeChild' on 'Node'

（中文界面里显示为「未找到错误：未能在"节点"上执行 "removeChild"」）。
这不是应用逻辑的错，但用户看到的就是"加个 key 就报错"，所以在本机就地修掉：
组件是**同源**的（同一个 localhost:8501），所以 iframe 里的脚本能改父页面的 `lang`
与 `<head>`。跨域或权限被拒时静默放弃——它只是个尽力而为的兜底。

小鱼同理：Streamlit 不给页面放自定义脚本的位置，所以由这个同源 iframe 把一段
**引擎脚本**注入父页面 `<head>`（只注入一次），引擎住在父窗口里，切换页面、
每次 rerun 都不会把鱼弄丢。引擎只做四件事：跟手游、点击吐泡泡、打字时做阅读状、
按 `data-cf-mood` 换表情。全部纯 CSS/DOM，不引第三方库。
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


# 小鱼引擎：注入父页面后常驻。字符串里不能出现 </script，否则会把外层脚本截断。
_ENGINE = r"""
(function () {
  if (window.__cfFishReady) { return; }
  window.__cfFishReady = true;

  var W = 96, H = 70, FW = W, FH = H;

  var CSS = [
    "@keyframes cfFishTail{0%,100%{transform:rotate(-12deg)}50%{transform:rotate(12deg)}}",
    "@keyframes cfFishRoll{0%,100%{transform:rotate(-2.2deg)}50%{transform:rotate(2.2deg)}}",
    "@keyframes cfFishScan{0%,49%{transform:translateX(0)}50%,100%{transform:translateX(4px)}}",
    "@keyframes cfFishHop{0%,100%{translate:0 0}45%{translate:0 -9px}}",
    "@keyframes cfFishSink{to{translate:0 6px;rotate:6deg}}",
    "@keyframes cfFishTremble{0%,100%{margin-left:0}50%{margin-left:-3px}}",
    "@keyframes cfFishHeart{0%{opacity:0;transform:translateY(8px) scale(.7)}22%{opacity:1;transform:none}70%{opacity:1}100%{opacity:0;transform:translateY(-18px) scale(.9)}}",
    "@keyframes cfFishSweat{0%{opacity:0;transform:translate(0,-4px)}30%{opacity:1}100%{opacity:0;transform:translate(-3px,16px)}}",
    "@keyframes cfBubbleUp{0%{opacity:0;transform:translate(0,8px) scale(.94)}7%{opacity:1;transform:translate(0,0) scale(1)}58%{opacity:1;transform:translate(-2px,-30px) scale(1)}90%{opacity:1;transform:translate(-6px,-74vh) scale(1)}100%{opacity:0;transform:translate(-10px,-118vh) scale(1)}}",
    "#cf-fish{position:fixed;left:0;top:0;width:96px;height:70px;z-index:2147482000;pointer-events:none;transform-origin:50% 60%}",
    "#cf-fish svg{display:block;width:100%;height:100%;overflow:visible}",
    "#cf-fish .feye-h,#cf-fish .feye-s{display:none}",
    "#cf-fish.m-happy .feye-n{display:none}#cf-fish.m-happy .feye-h{display:block}",
    "#cf-fish.m-sad .feye-n{display:none}#cf-fish.m-sad .feye-s{display:block}",
    "#cf-fish .ftail{transform-box:fill-box;transform-origin:16% 50%;animation:cfFishTail .52s ease-in-out infinite}",
    "#cf-fish .froll{transform-box:fill-box;transform-origin:50% 50%;animation:cfFishRoll 1.04s ease-in-out infinite}",
    "#cf-fish.swim .ftail{animation-duration:.3s}#cf-fish.swim .froll{animation-duration:.6s}",
    "#cf-fish.read .feye-n{animation:cfFishScan 1.1s steps(1,end) infinite}",
    "#cf-fish.m-happy{animation:cfFishHop .46s cubic-bezier(.22,.61,.36,1) 2}",
    "#cf-fish.m-sad{animation:cfFishSink .5s cubic-bezier(.22,.61,.36,1) 1 forwards,cfFishTremble .12s linear 3}",
    "#cf-fish .fdeco{position:absolute;inset:0;pointer-events:none;opacity:0}",
    "#cf-fish.on .fdeco{opacity:1}",
    "#cf-fish .fhearts{display:flex;justify-content:center;gap:6px}",
    "#cf-fish .fhearts svg{width:12px;height:11px;fill:#9E2B1B;opacity:0}",
    "#cf-fish.m-happy.on .fhearts svg{animation:cfFishHeart 1.5s cubic-bezier(.22,.61,.36,1) forwards}",
    "#cf-fish.m-happy.on .fhearts svg:nth-child(2){animation-delay:.12s}",
    "#cf-fish.m-happy.on .fhearts svg:nth-child(3){animation-delay:.24s}",
    "#cf-fish .fsweat i{position:absolute;width:7px;height:7px;background:#2C5F8A;opacity:0;left:-12px;top:34%}",
    "#cf-fish .fsweat i:nth-child(2){top:46%;left:-4px}",
    "#cf-fish.m-sad.on .fsweat i{animation:cfFishSweat 1.1s cubic-bezier(.22,.61,.36,1) infinite}",
    "#cf-fish.m-sad.on .fsweat i:nth-child(2){animation-delay:.25s}",
    ".cf-bubble{position:fixed;z-index:2147481999;border:1px solid #9E2B1B;border-radius:50%;",
    "background:rgba(241,235,222,.65);pointer-events:none;animation:cfBubbleUp 4.2s linear forwards}"
  ].join("\n");

  var FISH = [
    '<svg viewBox="0 0 96 72" aria-hidden="true">',
    '<defs><filter id="cfFishRough" x="-80%" y="-80%" width="260%" height="260%">',
    '<feTurbulence type="fractalNoise" baseFrequency=".08" numOctaves="2" seed="9" result="n"/>',
    '<feDisplacementMap in="SourceGraphic" in2="n" scale="2.2" xChannelSelector="R" yChannelSelector="G"/>',
    "</filter></defs>",
    '<g transform="rotate(-6 48 36)"><g class="froll" filter="url(#cfFishRough)">',
    '<polygon points="40.5,7.5 68,35.5 39,64.5 12.5,36.5" fill="#9E2B1B"/>',
    '<g class="ftail"><polygon points="80,25 90.5,36 79.5,47 71,36" fill="#9E2B1B"/></g>',
    "</g></g>",
    '<g><rect class="feye-n" x="28" y="24" width="12" height="12" fill="#F1EBDE"/>',
    '<g class="feye-h" fill="none" stroke="#F1EBDE" stroke-width="4.6"><path d="M28 32 L34 25 L40 32"/></g>',
    '<g class="feye-s" fill="none" stroke="#F1EBDE" stroke-width="4.2">',
    '<path d="M28.5 24.5 L39.5 35.5"/><path d="M39.5 24.5 L28.5 35.5"/></g></g>',
    "</svg>",
    '<div class="fdeco fhearts"><svg viewBox="0 0 10 9"><path d="M5 8.6C1.4 6 .1 4.3 .1 2.7 .1 1.3 1.2 .1 2.6 .1c1.1 0 2 .7 2.4 1.6C5.4 .8 6.3 .1 7.4 .1c1.4 0 2.5 1.2 2.5 2.6 0 1.6-1.3 3.3-4.9 5.9Z"/></svg>',
    '<svg viewBox="0 0 10 9"><path d="M5 8.6C1.4 6 .1 4.3 .1 2.7 .1 1.3 1.2 .1 2.6 .1c1.1 0 2 .7 2.4 1.6C5.4 .8 6.3 .1 7.4 .1c1.4 0 2.5 1.2 2.5 2.6 0 1.6-1.3 3.3-4.9 5.9Z"/></svg>',
    '<svg viewBox="0 0 10 9"><path d="M5 8.6C1.4 6 .1 4.3 .1 2.7 .1 1.3 1.2 .1 2.6 .1c1.1 0 2 .7 2.4 1.6C5.4 .8 6.3 .1 7.4 .1c1.4 0 2.5 1.2 2.5 2.6 0 1.6-1.3 3.3-4.9 5.9Z"/></svg></div>',
    '<div class="fdeco fsweat"><i></i><i></i></div>'
  ].join("");

  var style = document.createElement("style");
  style.id = "cf-fish-style";
  style.textContent = CSS;
  document.head.appendChild(style);

  var fish = document.createElement("div");
  fish.id = "cf-fish";
  fish.innerHTML = FISH;
  document.body.appendChild(fish);

  var tail = fish.querySelector(".ftail");
  var pos = { x: window.innerWidth - FW - 44, y: window.innerHeight - FH - 12 };
  var target = { x: pos.x, y: pos.y };
  var facing = false, frame = 0, bob = 0, restTimer = null, moodTimer = null;

  function bounds() { return { w: window.innerWidth, h: window.innerHeight }; }
  /* 歇在右下角那一小块空白里——别停在正文块上碍事 */
  function restSpot() { return { x: window.innerWidth - FW - 44, y: window.innerHeight - FH - 12 }; }

  function setMood(v) {
    fish.classList.remove("m-happy", "m-sad");
    fish.classList.remove("on");
    if (v === "happy" || v === "sad") {
      fish.classList.add("m-" + v);
      fish.classList.add("on");
      clearTimeout(moodTimer);
      moodTimer = setTimeout(function () {
        fish.classList.remove("on", "m-happy", "m-sad");
      }, 2400);
    }
    if (v === "reading") {
      fish.classList.add("read");
      clearTimeout(moodTimer);
      moodTimer = setTimeout(function () { fish.classList.remove("read"); }, 1200);
    }
  }
  window.__cfMood = setMood;

  document.addEventListener("pointermove", function (e) {
    var span = window.innerWidth - FW;
    var leftEdge = Math.min(292, span * .35);
    target.x = Math.max(leftEdge, Math.min(span - 8, e.clientX - FW / 2 + 34));
    target.y = Math.max(12, Math.min(window.innerHeight - FH - 14, e.clientY - FH / 2 + 26));
    clearTimeout(restTimer);
    restTimer = setTimeout(function () {
      var r = restSpot();
      target.x = r.x;
      target.y = r.y;
    }, 4200);
  }, { passive: true });

  document.addEventListener("pointerdown", function (e) {
    var t = e.target;
    if (t && t.closest && t.closest("button, input, textarea, [data-baseweb=select]")) { return; }
    for (var i = 0; i < 3; i++) {
      (function (i) {
        setTimeout(function () {
          var b = document.createElement("div");
          b.className = "cf-bubble";
          var s = 9 + i * 5;
          b.style.width = s + "px";
          b.style.height = s + "px";
          b.style.left = (e.clientX + (i - 1) * 9) + "px";
          b.style.top = (e.clientY - 6) + "px";
          document.body.appendChild(b);
          setTimeout(function () { b.remove(); }, 4400);
        }, i * 90);
      })(i);
    }
  });

  document.addEventListener("input", function (e) {
    var t = e.target;
    if (!t || !t.closest || !t.closest("input, textarea")) { return; }
    fish.classList.add("read");
    clearTimeout(moodTimer);
    moodTimer = setTimeout(function () { fish.classList.remove("read"); }, 900);
  });

  function tick() {
    frame++;
    var dx = target.x - pos.x, dy = target.y - pos.y;
    var speed = Math.sqrt(dx * dx + dy * dy);
    var k = speed > 60 ? .16 : .12;
    pos.x += dx * k;
    pos.y += dy * k;

    if (Math.abs(dx) > .6) {
      /* 原画朝左（眼睛在左、尾巴在右），所以往右游时才镜像 */
      var wantFlip = dx > 0;
      if (wantFlip !== facing) { facing = wantFlip; }
    }
    fish.classList.toggle("swim", speed > 6);
    if (frame % 6 === 0) {
      var beat = Math.max(190, Math.min(520, 560 - speed * 9));
      tail.style.animationDuration = (speed > 6 ? beat * .62 : beat) + "ms";
    }
    bob += .12 + Math.min(speed, 90) * .0016;
    var lift = Math.sin(bob) * Math.min(2.4, .5 + speed * .03);
    fish.style.transform =
      "translate(" + pos.x.toFixed(2) + "px," + (pos.y + lift).toFixed(2) + "px)" +
      (facing ? " scaleX(-1)" : "");
    requestAnimationFrame(tick);
  }
  requestAnimationFrame(tick);
})();
"""

_SHIM = """
<script>
(function () {
  try {
    var doc = parent.document;
    if (!doc || !doc.head) { return; }
    /* 顺带把父页面标成中文、禁掉整页翻译（与本文件顶部同一件事，合并成一次注入） */
    doc.documentElement.lang = "zh-CN";
    if (!doc.querySelector('meta[name="google"][content="notranslate"]')) {
      var meta = doc.createElement("meta");
      meta.setAttribute("name", "google");
      meta.setAttribute("content", "notranslate");
      doc.head.appendChild(meta);
    }
    // 引擎只注入一次；之后每次 rerun 只是把当前心情递过去
    if (!doc.getElementById("cf-fish-engine")) {
      var s = doc.createElement("script");
      s.id = "cf-fish-engine";
      s.textContent = __ENGINE__;
      doc.head.appendChild(s);
    }
    var mood = "__MOOD__";
    if (mood !== "idle" && parent.__cfMood) { parent.__cfMood(mood); }
  } catch (err) {
    /* 父页面不可达（跨域/被拒）：静默放弃，不影响应用功能 */
  }
})();
</script>
"""


def apply_language_hints() -> None:
    """在页面里插一段零高度组件，尽力把父页面标记成中文、禁止整页翻译。

    每次 rerun 都会插一次，但脚本是幂等的（已有 meta 就不再追加）。
    """
    components.html(_HINT, height=0, scrolling=False)


def apply_live_motion(mood: str = "idle") -> None:
    """把「方块小鱼」挂到父页面，并把这次的心情递过去。

    mood 只认四个值：`idle`（默认）、`reading`、`happy`、`sad`。
    传错值不会报错，按 idle 处理——它在装饰层，不该影响业务。
    """
    if mood not in {"idle", "reading", "happy", "sad"}:
        mood = "idle"
    # 引擎源码用 JSON 字面量塞进 script.textContent，避免引号/换行把它截断
    import json

    payload = _SHIM.replace("__ENGINE__", json.dumps(_ENGINE)).replace("__MOOD__", mood)
    components.html(payload, height=0, scrolling=False)
