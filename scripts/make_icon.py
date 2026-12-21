"""生成应用图标：把界面上那只跟随鼠标的墨鱼画成 Windows `.ico`。

几何直接照抄 `ui/html_hints.py` 里的内联 SVG（viewBox 0 0 96 72）：
菱形身体 + 尾巴三角 + 一只纸色的眼睛，整体顺时针歪 6°。
不用 SVG 渲染库，是因为这里只需要几个多边形——用 Pillow 画更可控，
也不会给打包流程多加一个依赖。

    python scripts/make_icon.py

产物：`assets/creatorflow.ico`（16–256 七个尺寸）与 `assets/creatorflow.png`（256 预览）。
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "assets"

PAPER = "#E8E1D2"
INK = "#4A443A"
EYE = "#F1EBDE"
BORDER = (23, 20, 13, 46)  # 极淡的墨色描边，浅色壁纸上也有边界感

# 与 ui/html_hints.py 的 FISH 常量一致；只有尾巴整体左移 4 个单位——
# 屏幕上是 96px 宽、还带位移滤镜，缝看不出来；放大到图标尺寸就成了两块分离的墨点。
BODY = [(40.5, 7.5), (68.0, 35.5), (39.0, 64.5), (12.5, 36.5)]
TAIL = [(76.0, 25.0), (86.5, 36.0), (75.5, 47.0), (67.0, 36.0)]
EYE_CENTER = (33.5, 30.0)
EYE_RADIUS = 6.4

VIEW_W, VIEW_H = 96.0, 72.0
SCALE = 12
CANVAS = 1024
ICON_SIZES = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]


def _fish_layer() -> Image.Image:
    """按 viewBox 比例画一层透明的鱼，再整体逆时针歪 6°（SVG 的 rotate(-6)）。"""
    layer = Image.new("RGBA", (int(VIEW_W * SCALE), int(VIEW_H * SCALE)), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)

    def scaled(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
        return [(x * SCALE, y * SCALE) for x, y in points]

    draw.polygon(scaled(TAIL), fill=INK)
    draw.polygon(scaled(BODY), fill=INK)
    cx, cy = EYE_CENTER
    r = EYE_RADIUS
    draw.ellipse(
        [(cx - r) * SCALE, (cy - r) * SCALE, (cx + r) * SCALE, (cy + r) * SCALE],
        fill=EYE,
    )

    return layer.rotate(6, resample=Image.BICUBIC, expand=False)


def _tile() -> Image.Image:
    """暖纸色圆角方块，和界面的底色同一个值。"""
    tile = Image.new("RGBA", (CANVAS, CANVAS), (0, 0, 0, 0))
    draw = ImageDraw.Draw(tile)
    draw.rounded_rectangle([0, 0, CANVAS - 1, CANVAS - 1], radius=214, fill=PAPER, outline=BORDER, width=6)
    return tile


def build() -> Image.Image:
    icon = _tile()
    fish = _fish_layer()

    target_w = int(CANVAS * 0.82)
    ratio = target_w / fish.width
    fish = fish.resize((int(fish.width * ratio), int(fish.height * ratio)), Image.LANCZOS)

    left = (CANVAS - fish.width) // 2
    top = (CANVAS - fish.height) // 2
    icon.alpha_composite(fish, (left, top))
    return icon


def main() -> int:
    ASSETS.mkdir(exist_ok=True)
    master = build()

    preview = ASSETS / "creatorflow.png"
    master.resize((256, 256), Image.LANCZOS).save(preview)

    ico = ASSETS / "creatorflow.ico"
    master.save(ico, format="ICO", sizes=ICON_SIZES)

    print(f"[ok] {ico}  ({ico.stat().st_size} 字节，{len(ICON_SIZES)} 个尺寸)")
    print(f"[ok] {preview}")

    # 小尺寸检查表：把 16/24/32/48/64 放大到 128 并排，方便肉眼判断还能不能看出是条鱼。
    strip = Image.new("RGBA", (128 * 5 + 40, 140), (245, 245, 245, 255))
    for index, size in enumerate([16, 24, 32, 48, 64]):
        small = master.resize((size, size), Image.LANCZOS)
        strip.alpha_composite(small.resize((128, 128), Image.NEAREST), (index * 128 + 8, 6))
    strip.save(ASSETS / "icon-sizes.png")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
