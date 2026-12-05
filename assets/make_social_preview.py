"""生成 GitHub social preview（1280x640）。

为什么用脚本而不是直接放一张图：文案与配色会和 README 一起变，留一份可重跑的生成器，
改文字重跑一次即可，不用再找设计。

用法：
    python assets/make_social_preview.py

依赖：Pillow（只在生成时用，与项目运行时的 requests / pycryptodome 无关）
输出：assets/social-preview.png
"""

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

W, H = 1280, 640
S = 2  # 先按 2 倍画再缩，边缘更干净

BG_TOP = (15, 23, 42)
BG_BOTTOM = (17, 28, 51)
FG = (248, 250, 252)
MUTED = (148, 163, 184)
DIM = (100, 116, 139)
GREEN = (34, 197, 94)
FRAME = (226, 232, 240)

FONT_BOLD = "C:/Windows/Fonts/msyhbd.ttc"
FONT_REG = "C:/Windows/Fonts/msyh.ttc"

TITLE = "checkin"
TAGLINE = ["把每天两次签到，交给一台", "不上云的 Windows 机器"]
BULLETS = [
    "WorkBuddy + Trae，多账号一次跑完",
    "签到前后余额对比，邮件日报",
    "凭据不出本机，请求只发官方接口",
]
FOOTER = "Windows 10/11 · Python 3.9+ · MIT · github.com/edrin09/checkin"


def font(path: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(path, size * S)


def gradient(w: int, h: int) -> Image.Image:
    img = Image.new("RGB", (1, h))
    px = img.load()
    for y in range(h):
        t = y / max(h - 1, 1)
        px[0, y] = tuple(round(a + (b - a) * t) for a, b in zip(BG_TOP, BG_BOTTOM))
    return img.resize((w, h))


def draw_logo(d: ImageDraw.ImageDraw, x: int, y: int, size: int) -> None:
    """按 assets/logo.svg 的几何关系重画一遍（坐标除以 512 再乘 size）。"""
    k = size / 512

    def p(*pts):
        return [(x + px * k, y + py * k) for px, py in pts]

    d.rounded_rectangle([x + 8 * k, y + 8 * k, x + 504 * k, y + 504 * k],
                        radius=108 * k, fill=(17, 28, 51), outline=(30, 41, 59), width=max(1, int(2 * k)))
    d.rounded_rectangle([x + 96 * k, y + 120 * k, x + 416 * k, y + 392 * k],
                        radius=28 * k, outline=FRAME, width=max(2, round(14 * k)))
    for cx in (136, 168, 200):
        r = 9 * k
        d.ellipse([x + cx * k - r, y + 152 * k - r, x + cx * k + r, y + 152 * k + r], fill=(71, 85, 105))
    d.line(p((152, 236), (184, 262), (152, 288)), fill=(148, 163, 184), width=max(2, round(16 * k)), joint="curve")
    d.line(p((208, 262), (352, 262)), fill=(71, 85, 105), width=max(2, round(14 * k)))
    d.line(p((152, 336), (178, 362), (226, 314)), fill=GREEN, width=max(2, round(18 * k)), joint="curve")
    d.line(p((256, 338), (376, 338)), fill=(71, 85, 105), width=max(2, round(14 * k)))


def main() -> None:
    img = gradient(W * S, H * S).convert("RGB")
    d = ImageDraw.Draw(img)

    # 左侧 logo
    draw_logo(d, 96 * S, 168 * S, 300 * S)

    # 右侧文案
    x = 470 * S
    d.text((x, 150 * S), TITLE, font=font(FONT_BOLD, 84), fill=FG)

    y = 268 * S
    f_tag = font(FONT_REG, 38)
    for line in TAGLINE:
        d.text((x, y), line, font=f_tag, fill=(203, 213, 225))
        y += 58 * S

    # 分隔线
    d.line([(x, 402 * S), (x + 660 * S, 402 * S)], fill=(45, 58, 82), width=max(1, 2 * S))

    y = 430 * S
    f_bullet = font(FONT_REG, 27)
    for item in BULLETS:
        d.ellipse([x, y + 15 * S, x + 8 * S, y + 23 * S], fill=GREEN)
        d.text((x + 26 * S, y), item, font=f_bullet, fill=MUTED)
        y += 48 * S

    d.text((x, 592 * S), FOOTER, font=font(FONT_REG, 20), fill=DIM)

    out = Path(__file__).with_name("social-preview.png")
    img.resize((W, H), Image.LANCZOS).save(out, "PNG", optimize=True)
    print(f"{out}  {out.stat().st_size / 1024:.0f} KB")


if __name__ == "__main__":
    main()
