"""Build a short motion-graphics advertisement for GlaDO.

The voice-over is kept from the approved audio pack, while the visual layer is
rendered from scratch: animated cards, charts, connection lines, counters and
product UI panels. Rendering at 960x540 and encoding to 1920x1080 keeps the
build local and fast enough for iteration without turning the ad into a static
screen recording.
"""

from __future__ import annotations

import json
import math
import shutil
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps
import imageio_ffmpeg


ROOT = Path(__file__).resolve().parents[1]
PROJECT_ROOT = ROOT.parent
REFERENCES = PROJECT_ROOT / "GlaDO_video_guide" / "references"
VOICE = PROJECT_ROOT / "audio" / "v2-edited" / "audio1.wav"
OUTPUT = PROJECT_ROOT / "GlaDO_video_ad"
WORK = OUTPUT / "_work"
FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()

W, H = 960, 540
OUT_W, OUT_H = 1920, 1080
FPS = 30
SCENE_SECONDS = 8
SCENE_COUNT = 6
TOTAL_SECONDS = SCENE_SECONDS * SCENE_COUNT

PINK = (255, 133, 209)
VIOLET = (181, 102, 255)
CYAN = (109, 220, 255)
LIME = (183, 244, 67)
WHITE = (247, 244, 250)
MUTED = (190, 181, 207)
PANEL = (48, 42, 66)
PANEL_2 = (58, 51, 79)
BG_TOP = (29, 24, 45)
BG_BOTTOM = (18, 15, 31)

TEXT = {
    "brand": "GlaDO SYSTEM",
    "dashboard_kicker": "\u0410\u041d\u0410\u041b\u0418\u0422\u0418\u041a\u0410 \u00b7 \u0420\u0415\u0428\u0415\u041d\u0418\u042f \u0412 \u041e\u0414\u041d\u041e\u041c \u041e\u041a\u041d\u0415",
    "dashboard_title": "\u0423\u043f\u0440\u0430\u0432\u043b\u044f\u0439\u0442\u0435 \u043c\u0430\u0433\u0430\u0437\u0438\u043d\u043e\u043c\n\u043d\u0430 \u043e\u0441\u043d\u043e\u0432\u0435 \u0434\u0430\u043d\u043d\u044b\u0445",
    "dashboard_body": "\u0412\u044b\u0440\u0443\u0447\u043a\u0430, \u043f\u0440\u0438\u0431\u044b\u043b\u044c, \u0440\u0435\u043a\u043b\u0430\u043c\u0430 \u0438 \u0430\u0441\u0441\u043e\u0440\u0442\u0438\u043c\u0435\u043d\u0442 \u2014 \u0440\u044f\u0434\u043e\u043c, \u0432 \u043e\u0434\u043d\u043e\u043c \u0440\u0430\u0431\u043e\u0447\u0435\u043c \u043f\u0440\u043e\u0441\u0442\u0440\u0430\u043d\u0441\u0442\u0432\u0435.",
    "connection_kicker": "\u041f\u041e\u0414\u041a\u041b\u042e\u0427\u0415\u041d\u0418\u0415 \u0414\u0410\u041d\u041d\u042b\u0425",
    "connection_title": "\u0412\u0441\u0435 \u043a\u0430\u0431\u0438\u043d\u0435\u0442\u044b\n\u043f\u043e\u0434 \u043a\u043e\u043d\u0442\u0440\u043e\u043b\u0435\u043c",
    "connection_body": "\u041f\u0440\u0430\u0432\u0430 \u0442\u043e\u043a\u0435\u043d\u043e\u0432, \u0442\u043e\u0432\u0430\u0440\u044b \u0438 \u0430\u043a\u0442\u0443\u0430\u043b\u044c\u043d\u044b\u0435 \u043f\u043e\u043a\u0430\u0437\u0430\u0442\u0435\u043b\u0438 \u0441\u043e\u0431\u0438\u0440\u0430\u044e\u0442\u0441\u044f \u0432 \u0435\u0434\u0438\u043d\u0443\u044e \u043a\u0430\u0440\u0442\u0438\u043d\u0443.",
    "funnel_kicker": "\u041f\u0420\u041e\u0414\u0410\u0416\u0418",
    "funnel_title": "\u041e\u0442 \u043a\u043b\u0438\u043a\u0430\n\u0434\u043e \u0432\u044b\u043a\u0443\u043f\u0430",
    "funnel_body": "\u0421\u0440\u0430\u0437\u0443 \u0432\u0438\u0434\u043d\u043e, \u043d\u0430 \u043a\u0430\u043a\u043e\u043c \u044d\u0442\u0430\u043f\u0435 \u0442\u0435\u0440\u044f\u044e\u0442\u0441\u044f \u043f\u0440\u043e\u0434\u0430\u0436\u0438 \u0438 \u0447\u0442\u043e \u043f\u0440\u043e\u0432\u0435\u0440\u0438\u0442\u044c \u043f\u0435\u0440\u0432\u044b\u043c.",
    "daily_kicker": "\u0414\u0418\u041d\u0410\u041c\u0418\u041a\u0410 \u041f\u041e \u0414\u041d\u042f\u041c",
    "daily_title": "\u0417\u0430\u043c\u0435\u0447\u0430\u0439\u0442\u0435\n\u0442\u043e\u0447\u043a\u0443 \u0438\u0437\u043c\u0435\u043d\u0435\u043d\u0438\u044f",
    "daily_body": "\u0421\u0432\u044f\u0437\u044b\u0432\u0430\u0439\u0442\u0435 \u0440\u0435\u0437\u0443\u043b\u044c\u0442\u0430\u0442 \u0441 \u0446\u0435\u043d\u043e\u0439, \u0440\u0435\u043a\u043b\u0430\u043c\u043e\u0439, \u043e\u0441\u0442\u0430\u0442\u043a\u0430\u043c\u0438 \u0438 \u0434\u0435\u0439\u0441\u0442\u0432\u0438\u044f\u043c\u0438 \u043a\u043e\u043c\u0430\u043d\u0434\u044b.",
    "history_kicker": "\u041a\u0410\u0420\u0422\u041e\u0427\u041a\u0418 \u0422\u041e\u0412\u0410\u0420\u041e\u0412",
    "history_title": "\u041c\u0435\u043d\u044f\u0439\u0442\u0435\n\u043e\u0441\u043e\u0437\u043d\u0430\u043d\u043d\u043e",
    "history_body": "\u041a\u043e\u043d\u0442\u0435\u043d\u0442, \u0444\u043e\u0442\u043e \u0438 \u0432\u0438\u0434\u0435\u043e \u2014 \u0441 \u0438\u0441\u0442\u043e\u0440\u0438\u0435\u0439 \u0438\u0437\u043c\u0435\u043d\u0435\u043d\u0438\u0439, \u0447\u0442\u043e\u0431\u044b \u0432\u0441\u0435\u0433\u0434\u0430 \u043f\u043e\u043d\u0438\u043c\u0430\u0442\u044c \u043a\u043e\u043d\u0442\u0435\u043a\u0441\u0442.",
    "team_kicker": "\u041a\u041e\u041c\u0410\u041d\u0414\u0410 \u0418 \u0410\u0412\u0422\u041e\u041c\u0410\u0422\u0418\u0417\u0410\u0426\u0418\u042f",
    "team_title": "\u0421\u0438\u0433\u043d\u0430\u043b\u044b\n\u0441\u0442\u0430\u043d\u043e\u0432\u044f\u0442\u0441\u044f \u0434\u0435\u0439\u0441\u0442\u0432\u0438\u044f\u043c\u0438",
    "team_body": "\u0417\u0430\u0434\u0430\u0447\u0438, \u0440\u043e\u043b\u0438 \u0438 \u0430\u0432\u0442\u043e\u043c\u0430\u0442\u0438\u0437\u0430\u0446\u0438\u0438 \u043f\u043e\u043c\u043e\u0433\u0430\u044e\u0442 \u043a\u043e\u043c\u0430\u043d\u0434\u0435 \u0434\u0432\u0438\u0433\u0430\u0442\u044c\u0441\u044f \u0441\u0438\u043d\u0445\u0440\u043e\u043d\u043d\u043e.",
    "cta": "GlaDO SYSTEM \u2014 \u0431\u043e\u043b\u044c\u0448\u0435 \u044f\u0441\u043d\u043e\u0441\u0442\u0438. \u0411\u043e\u043b\u044c\u0448\u0435 \u0443\u043f\u0440\u0430\u0432\u043b\u044f\u0435\u043c\u044b\u0445 \u043f\u0440\u043e\u0434\u0430\u0436."
}

SCENES = [
    {"image": "03-dashboard-01.png", "kicker": TEXT["dashboard_kicker"], "title": TEXT["dashboard_title"], "body": TEXT["dashboard_body"]},
    {"image": "02-cabinets-01.png", "kicker": TEXT["connection_kicker"], "title": TEXT["connection_title"], "body": TEXT["connection_body"]},
    {"image": "05-funnel-03.png", "kicker": TEXT["funnel_kicker"], "title": TEXT["funnel_title"], "body": TEXT["funnel_body"]},
    {"image": "06-daily-02.png", "kicker": TEXT["daily_kicker"], "title": TEXT["daily_title"], "body": TEXT["daily_body"]},
    {"image": "19-content-03.png", "kicker": TEXT["history_kicker"], "title": TEXT["history_title"], "body": TEXT["history_body"]},
    {"image": "23-tasks-02.png", "kicker": TEXT["team_kicker"], "title": TEXT["team_title"], "body": TEXT["team_body"]},
]


def get_font(name: str, size: int) -> ImageFont.FreeTypeFont:
    path = Path("C:/Windows/Fonts") / name
    if path.exists():
        return ImageFont.truetype(str(path), size)
    return ImageFont.load_default()


FONT_REGULAR = get_font("segoeui.ttf", 16)
FONT_SMALL = get_font("segoeui.ttf", 12)
FONT_MEDIUM = get_font("segoeuib.ttf", 15)
FONT_LABEL = get_font("segoeuib.ttf", 12)
FONT_TITLE = get_font("segoeuib.ttf", 38)
FONT_BIG = get_font("segoeuib.ttf", 31)
FONT_COUNTER = get_font("segoeuib.ttf", 25)


def ease(value: float) -> float:
    value = max(0.0, min(1.0, value))
    return value * value * (3.0 - 2.0 * value)


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def wrap(draw: ImageDraw.ImageDraw, text: str, typeface: ImageFont.FreeTypeFont, width: int) -> list[str]:
    result: list[str] = []
    for paragraph in text.split("\n"):
        current = ""
        for word in paragraph.split():
            candidate = f"{current} {word}".strip()
            if draw.textbbox((0, 0), candidate, font=typeface)[2] <= width:
                current = candidate
            else:
                if current:
                    result.append(current)
                current = word
        if current:
            result.append(current)
    return result


def lerp(a: float, b: float, amount: float) -> float:
    return a + (b - a) * amount


def rounded(draw: ImageDraw.ImageDraw, box: tuple[float, float, float, float], radius: int, fill, outline=None, width=1) -> None:
    draw.rounded_rectangle(tuple(round(v) for v in box), radius=radius, fill=fill, outline=outline, width=width)


def make_gradient() -> Image.Image:
    image = Image.new("RGB", (W, H))
    pixels = image.load()
    for y in range(H):
        ratio = y / (H - 1)
        color = tuple(round(BG_TOP[i] * (1 - ratio) + BG_BOTTOM[i] * ratio) for i in range(3))
        for x in range(W):
            pixels[x, y] = color
    return image


BASE = make_gradient()
SOURCE_IMAGES: dict[str, Image.Image] = {}


def load_sources() -> None:
    for scene in SCENES:
        path = REFERENCES / scene["image"]
        if not path.is_file():
            raise FileNotFoundError(path)
        SOURCE_IMAGES[scene["image"]] = Image.open(path).convert("RGB")


def background(frame: int, scene_index: int) -> Image.Image:
    canvas = BASE.copy().convert("RGBA")
    phase = frame / FPS
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    glow_draw = ImageDraw.Draw(glow, "RGBA")
    gx = 760 + math.sin(phase * 0.45 + scene_index) * 90
    gy = 70 + math.cos(phase * 0.35) * 50
    glow_draw.ellipse((gx - 180, gy - 180, gx + 180, gy + 180), fill=(*PINK, 42))
    glow_draw.ellipse((120 + math.sin(phase * 0.3) * 50, 390, 390, 660), fill=(*VIOLET, 28))
    canvas = Image.alpha_composite(canvas, glow.filter(ImageFilter.GaussianBlur(75)))
    draw = ImageDraw.Draw(canvas, "RGBA")
    for x in range(-20, W + 30, 48):
        draw.line((x, 0, x, H), fill=(*WHITE, 10), width=1)
    for y in range(30, H + 30, 48):
        draw.line((0, y, W, y), fill=(*WHITE, 10), width=1)
    for i in range(26):
        px = (i * 137 + frame * (1 + i % 3) * 2) % (W + 60) - 30
        py = (i * 71 + math.sin(frame / 31 + i) * 22) % (H + 40) - 20
        radius = 1 + (i % 3)
        draw.ellipse((px - radius, py - radius, px + radius, py + radius), fill=(*PINK, 55 + i % 3 * 20))
    return canvas


def draw_brand(canvas: Image.Image, scene_index: int, scene_t: float) -> None:
    draw = ImageDraw.Draw(canvas, "RGBA")
    draw.text((42, 30), TEXT["brand"], font=FONT_MEDIUM, fill=WHITE)
    draw.text((42, 51), "DATA-DRIVEN WORKSPACE", font=FONT_SMALL, fill=(*PINK, 210))
    draw.text((870, 34), f"0{scene_index + 1} / 06", font=FONT_LABEL, fill=(*MUTED, 210), anchor="ra")
    draw.line((42, H - 27, W - 42, H - 27), fill=(*WHITE, 35), width=2)
    progress = (scene_index + clamp(scene_t / SCENE_SECONDS, 0, 1)) / SCENE_COUNT
    draw.line((42, H - 27, 42 + (W - 84) * progress, H - 27), fill=PINK, width=3)


def draw_glow_line(canvas: Image.Image, points: list[tuple[float, float]], color=PINK, width=3) -> None:
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(glow, "RGBA").line(points, fill=(*color, 170), width=width * 4, joint="curve")
    canvas.alpha_composite(glow.filter(ImageFilter.GaussianBlur(10)))
    ImageDraw.Draw(canvas, "RGBA").line(points, fill=(*color, 240), width=width, joint="curve")


def draw_card(canvas: Image.Image, source: Image.Image, box: tuple[float, float, float, float], alpha=255, border=PINK) -> None:
    x, y, right, bottom = box
    width, height = max(2, round(right - x)), max(2, round(bottom - y))
    shadow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    shadow_draw = ImageDraw.Draw(shadow, "RGBA")
    shadow_draw.rounded_rectangle((x + 8, y + 12, right + 8, bottom + 12), radius=18, fill=(0, 0, 0, 145))
    canvas.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(12)))
    panel = Image.new("RGB", (width, height), (245, 245, 247))
    image = ImageOps.fit(source, (width - 10, height - 10), method=Image.Resampling.LANCZOS)
    panel.paste(image, (5, 5))
    mask = Image.new("L", (width, height), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, width - 1, height - 1), radius=18, fill=alpha)
    canvas.paste(panel, (round(x), round(y)), mask)
    ImageDraw.Draw(canvas, "RGBA").rounded_rectangle((round(x), round(y), round(right), round(bottom)), radius=18, outline=(*border, alpha), width=2)


def draw_metric(canvas: Image.Image, x: float, y: float, title: str, value: str, color=PINK, delay=0.0, progress=1.0) -> None:
    draw = ImageDraw.Draw(canvas, "RGBA")
    local = ease(clamp((progress - delay) / 0.35, 0, 1))
    offset = (1 - local) * 12
    rounded(draw, (x, y + offset, x + 172, y + 72 + offset), 14, (*PANEL, round(230 * local)), (*WHITE, round(35 * local)), 1)
    draw.text((x + 14, y + 12 + offset), title, font=FONT_SMALL, fill=(*MUTED, round(255 * local)))
    draw.text((x + 14, y + 31 + offset), value, font=FONT_COUNTER, fill=(*WHITE, round(255 * local)))
    draw.ellipse((x + 146, y + 16 + offset, x + 158, y + 28 + offset), fill=(*color, round(255 * local)))


def draw_text_block(canvas: Image.Image, scene: dict, scene_t: float) -> None:
    draw = ImageDraw.Draw(canvas, "RGBA")
    progress = ease(clamp(scene_t / 1.15, 0, 1))
    offset = (1 - progress) * 30
    draw.text((42, 104 + offset), scene["kicker"], font=FONT_LABEL, fill=(*PINK, round(255 * progress)))
    y = 137 + offset
    for line in scene["title"].split("\n"):
        draw.text((42, y), line, font=FONT_TITLE, fill=(*WHITE, round(255 * progress)))
        y += 45
    y += 23
    for line in wrap(draw, scene["body"], FONT_REGULAR, 360):
        draw.text((42, y), line, font=FONT_REGULAR, fill=(*MUTED, round(255 * progress)))
        y += 24


def draw_dashboard_scene(canvas: Image.Image, scene_t: float) -> None:
    draw_text_block(canvas, SCENES[0], scene_t)
    p = ease(clamp((scene_t - 0.1) / 1.8, 0, 1))
    x = lerp(650, 504, p)
    y = lerp(144, 128, p)
    draw_card(canvas, SOURCE_IMAGES[SCENES[0]["image"]], (x, y, x + 408, y + 235))
    draw_metric(canvas, 520, 390, "\u0412\u044b\u0440\u0443\u0447\u043a\u0430", "3 394 020 \u20bd", PINK, 0.05, clamp(scene_t / 2.1, 0, 1))
    draw_metric(canvas, 704, 390, "\u041f\u0440\u0438\u0431\u044b\u043b\u044c", "282 466 \u20bd", LIME, 0.18, clamp(scene_t / 2.1, 0, 1))
    draw_metric(canvas, 520, 470, "\u041c\u0430\u0440\u0436\u0430", "11,6 %", CYAN, 0.30, clamp(scene_t / 2.1, 0, 1))
    draw_metric(canvas, 704, 470, "\u0417\u0430\u043a\u0430\u0437\u044b", "1 554", VIOLET, 0.42, clamp(scene_t / 2.1, 0, 1))
    points = []
    for i in range(9):
        px = 530 + i * 32
        py = 336 - (math.sin(i * 0.7 + scene_t * 1.7) * 15 + i * 6)
        points.append((px, py))
    draw_glow_line(canvas, points, PINK, 2)


def draw_connection_scene(canvas: Image.Image, scene_t: float) -> None:
    draw_text_block(canvas, SCENES[1], scene_t)
    draw = ImageDraw.Draw(canvas, "RGBA")
    p = ease(clamp((scene_t - 0.2) / 2.0, 0, 1))
    left_x = lerp(470, 510, p)
    right_x = lerp(760, 684, p)
    rounded(draw, (left_x, 190, left_x + 205, 319), 18, (*PANEL, 245), (*PINK, 180), 2)
    draw.text((left_x + 20, 210), "\u041a\u0410\u0411\u0418\u041d\u0415\u0422\u042b WB", font=FONT_LABEL, fill=PINK)
    draw.text((left_x + 20, 246), "Demo Seller", font=FONT_BIG, fill=WHITE)
    draw.text((left_x + 20, 284), "2 \u043a\u0430\u0431\u0438\u043d\u0435\u0442\u0430 \u00b7 1 \u043a\u043e\u043d\u0442\u0443\u0440", font=FONT_SMALL, fill=MUTED)
    rounded(draw, (right_x, 190, right_x + 205, 319), 18, (*PANEL, 245), (*CYAN, 180), 2)
    draw.text((right_x + 20, 210), "API TOKEN", font=FONT_LABEL, fill=CYAN)
    draw.text((right_x + 20, 246), "\u0414\u043e\u0441\u0442\u0443\u043f \u0433\u043e\u0442\u043e\u0432", font=FONT_BIG, fill=WHITE)
    draw.text((right_x + 20, 284), "\u043f\u0440\u0430\u0432\u0430 \u043f\u0440\u043e\u0432\u0435\u0440\u0435\u043d\u044b", font=FONT_SMALL, fill=MUTED)
    link_progress = clamp((scene_t - 1.1) / 1.8, 0, 1)
    mid = lerp(left_x + 205, right_x, ease(link_progress))
    draw_glow_line(canvas, [(left_x + 205, 255), (mid, 255)], CYAN, 3)
    draw.ellipse((mid - 7, 248, mid + 7, 262), fill=CYAN)
    for i, (title, value, color) in enumerate((("\u0422\u043e\u0432\u0430\u0440\u044b", "2 000", PINK), ("\u0418\u0441\u0442\u043e\u0440\u0438\u044f", "730 \u0434\u043d.", VIOLET), ("\u041f\u0440\u0430\u0432\u0430", "read / write", LIME))):
        offset = ease(clamp((scene_t - 2.0 - i * 0.22) / 0.6, 0, 1))
        draw_metric(canvas, 500 + i * 132, 374, title, value, color, 0, offset)
    if scene_t > 3.2:
        draw_card(canvas, SOURCE_IMAGES[SCENES[1]["image"]], (594, 38, 858, 174), alpha=225, border=CYAN)


def draw_funnel_scene(canvas: Image.Image, scene_t: float) -> None:
    draw_text_block(canvas, SCENES[2], scene_t)
    draw = ImageDraw.Draw(canvas, "RGBA")
    labels = [("\u041f\u043e\u043a\u0430\u0437\u044b", "24 800", PINK), ("\u041a\u043b\u0438\u043a\u0438", "3 420", VIOLET), ("\u041a\u043e\u0440\u0437\u0438\u043d\u044b", "1 120", CYAN), ("\u0417\u0430\u043a\u0430\u0437\u044b", "704", LIME)]
    progress = clamp((scene_t - 0.4) / 2.5, 0, 1)
    for i, (label, value, color) in enumerate(labels):
        y = 170 + i * 76
        p = ease(clamp((progress - i * 0.13) / 0.55, 0, 1))
        width = 300 - i * 48
        start = 485 + (i * 18)
        rounded(draw, (start, y, start + width * p, y + 44), 12, (*color, round(210 * p)))
        draw.text((start + 14, y + 12), label, font=FONT_MEDIUM, fill=BG_TOP)
        draw.text((start + width + 15, y + 10), value, font=FONT_BIG, fill=WHITE)
        if i < len(labels) - 1:
            draw_glow_line(canvas, [(start + width * 0.5, y + 47), (start + width * 0.5, y + 69)], color, 2)
    if scene_t > 4.5:
        draw_card(canvas, SOURCE_IMAGES[SCENES[2]["image"]], (623, 405, 864, 500), alpha=205, border=PINK)
        rounded(draw, (470, 450, 600, 494), 12, (*PANEL_2, 235), (*PINK, 180), 1)
        draw.text((486, 462), "\u0440\u0430\u0437\u0432\u0435\u0440\u043d\u0443\u0442\u044c \u043d\u0430 \u0432\u0435\u0441\u044c \u044d\u043a\u0440\u0430\u043d", font=FONT_SMALL, fill=PINK)


def draw_daily_scene(canvas: Image.Image, scene_t: float) -> None:
    draw_text_block(canvas, SCENES[3], scene_t)
    draw = ImageDraw.Draw(canvas, "RGBA")
    chart = (490, 170, 875, 395)
    rounded(draw, chart, 18, (*PANEL, 235), (*WHITE, 35), 1)
    draw.text((514, 190), "\u0414\u0438\u043d\u0430\u043c\u0438\u043a\u0430 \u00b7 7 \u0434\u043d\u0435\u0439", font=FONT_MEDIUM, fill=WHITE)
    values = [0.26, 0.42, 0.38, 0.56, 0.51, 0.73, 0.86, 0.72, 0.95]
    visible = clamp((scene_t - 0.5) / 3.1, 0, 1) * (len(values) - 1)
    points = []
    for i, value in enumerate(values):
        x = 520 + i * 38
        y = 350 - value * 116
        if i <= visible:
            points.append((x, y))
    if len(points) > 1:
        draw_glow_line(canvas, points, PINK, 3)
    for i, value in enumerate(values):
        x = 520 + i * 38
        y = 350 - value * 116
        if i <= visible + 0.2:
            draw.ellipse((x - 5, y - 5, x + 5, y + 5), fill=PINK)
        draw.line((x, 350, x, y), fill=(*PINK, 28), width=1)
    draw.text((516, 370), "12.12", font=FONT_SMALL, fill=MUTED)
    draw.text((820, 370), "20.12", font=FONT_SMALL, fill=MUTED)
    for i, (title, value, color) in enumerate((("\u0412\u044b\u0440\u0443\u0447\u043a\u0430", "3,39 \u043c\u043b\u043d \u20bd", PINK), ("\u0414\u0420\u0420", "16,0 %", CYAN))):
        draw_metric(canvas, 490 + i * 196, 424, title, value, color, i * 0.2, clamp((scene_t - 1.1) / 2.4, 0, 1))
    if scene_t > 4.2:
        draw_card(canvas, SOURCE_IMAGES[SCENES[3]["image"]], (706, 52, 866, 142), alpha=210, border=CYAN)


def draw_history_scene(canvas: Image.Image, scene_t: float) -> None:
    draw_text_block(canvas, SCENES[4], scene_t)
    draw = ImageDraw.Draw(canvas, "RGBA")
    p = ease(clamp((scene_t - 0.3) / 1.8, 0, 1))
    draw_card(canvas, SOURCE_IMAGES[SCENES[4]["image"]], (500, lerp(180, 118, p), 748, lerp(360, 298, p)), alpha=245, border=PINK)
    draw.text((786, 150), "\u0418\u0421\u0422\u041e\u0420\u0418\u042f \u0418\u0417\u041c\u0415\u041d\u0415\u041d\u0418\u0419", font=FONT_LABEL, fill=PINK)
    events = [("\u0421\u0435\u0433\u043e\u0434\u043d\u044f", "\u0418\u0437\u043c\u0435\u043d\u0435\u043d\u0430 \u0446\u0435\u043d\u0430", "\u041c\u0430\u0440\u0438\u043d\u0430 \u00b7 14:32", PINK), ("\u0412\u0447\u0435\u0440\u0430", "\u041e\u0431\u043d\u043e\u0432\u043b\u0435\u043d\u043e \u0444\u043e\u0442\u043e", "\u0410\u043b\u0435\u043a\u0441\u0435\u0439 \u00b7 09:18", CYAN), ("12.12", "\u0414\u043e\u0431\u0430\u0432\u043b\u0435\u043d\u043e \u0432\u0438\u0434\u0435\u043e", "\u041c\u0430\u0440\u0438\u043d\u0430 \u00b7 17:05", VIOLET)]
    for i, (date, title, author, color) in enumerate(events):
        y = 188 + i * 82
        e = ease(clamp((scene_t - 0.9 - i * 0.28) / 0.55, 0, 1))
        draw.ellipse((774, y + 8, 790, y + 24), fill=(*color, round(255 * e)))
        if i < len(events) - 1:
            draw.line((782, y + 24, 782, y + 79), fill=(*WHITE, round(45 * e)), width=2)
        rounded(draw, (804, y, 906, y + 58), 12, (*PANEL, round(230 * e)), (*WHITE, round(35 * e)), 1)
        draw.text((820, y + 8), date, font=FONT_SMALL, fill=(*color, round(255 * e)))
        draw.text((820, y + 25), title, font=FONT_SMALL, fill=(*WHITE, round(255 * e)))
        draw.text((820, y + 42), author, font=FONT_SMALL, fill=(*MUTED, round(255 * e)))
    if scene_t > 4.5:
        rounded(draw, (500, 395, 906, 460), 16, (*PANEL_2, 235), (*LIME, 150), 1)
        draw.text((524, 414), "\u041a\u043e\u043d\u0442\u0435\u043a\u0441\u0442 \u0432\u0441\u0435\u0433\u0434\u0430 \u043f\u043e\u0434 \u0440\u0443\u043a\u043e\u0439", font=FONT_MEDIUM, fill=LIME)


def draw_team_scene(canvas: Image.Image, scene_t: float) -> None:
    draw_text_block(canvas, SCENES[5], scene_t)
    draw = ImageDraw.Draw(canvas, "RGBA")
    nodes = [(500, 190, "\u0421\u0438\u0433\u043d\u0430\u043b", PINK), (680, 125, "\u0417\u0430\u0434\u0430\u0447\u0430", CYAN), (680, 270, "\u041a\u043e\u043c\u0430\u043d\u0434\u0430", VIOLET), (846, 195, "\u0420\u0435\u0437\u0443\u043b\u044c\u0442\u0430\u0442", LIME)]
    for i, (x, y, label, color) in enumerate(nodes):
        p = ease(clamp((scene_t - i * 0.35) / 1.0, 0, 1))
        rounded(draw, (x, y, x + 135, y + 62), 16, (*PANEL, round(240 * p)), (*color, round(210 * p)), 2)
        draw.ellipse((x + 16, y + 22, x + 28, y + 34), fill=(*color, round(255 * p)))
        draw.text((x + 38, y + 20), label, font=FONT_MEDIUM, fill=(*WHITE, round(255 * p)))
    for a, b, color in [((635, 221), (680, 156), PINK), ((635, 221), (680, 301), PINK), ((815, 156), (846, 221), CYAN), ((815, 301), (846, 221), VIOLET)]:
        p = ease(clamp((scene_t - 1.2) / 1.8, 0, 1))
        draw_glow_line(canvas, [a, (lerp(a[0], b[0], p), lerp(a[1], b[1], p))], color, 3)
    for i, label in enumerate(("\u041f\u0440\u043e\u0432\u0435\u0440\u0438\u0442\u044c \u043e\u0441\u0442\u0430\u0442\u043e\u043a", "\u041e\u0431\u043d\u043e\u0432\u0438\u0442\u044c \u0441\u0442\u0430\u0432\u043a\u0443", "\u0421\u043e\u0433\u043b\u0430\u0441\u043e\u0432\u0430\u0442\u044c \u043e\u0442\u0432\u0435\u0442")):
        y = 390 + i * 39
        p = ease(clamp((scene_t - 2.4 - i * 0.2) / 0.6, 0, 1))
        rounded(draw, (500, y, 754, y + 28), 10, (*PANEL_2, round(230 * p)), (*WHITE, round(25 * p)), 1)
        draw.ellipse((514, y + 8, 528, y + 22), outline=(*LIME, round(255 * p)), width=2)
        if p > 0.9:
            draw.line((517, y + 15, 521, y + 19), fill=LIME, width=2)
            draw.line((521, y + 19, 526, y + 10), fill=LIME, width=2)
        draw.text((540, y + 6), label, font=FONT_SMALL, fill=(*WHITE, round(255 * p)))
    if scene_t > 4.8:
        p = ease(clamp((scene_t - 4.8) / 1.0, 0, 1))
        rounded(draw, (42, 437, 918, 500), 16, (*PINK, round(245 * p)))
        draw.text((480, 456), TEXT["cta"], font=FONT_MEDIUM, fill=BG_TOP, anchor="mm")


def make_frame(frame: int) -> Image.Image:
    scene_index = min(frame // (SCENE_SECONDS * FPS), SCENE_COUNT - 1)
    scene_frame = frame - scene_index * SCENE_SECONDS * FPS
    scene_t = scene_frame / FPS
    canvas = background(frame, scene_index)
    draw_brand(canvas, scene_index, scene_t)
    if scene_index == 0:
        draw_dashboard_scene(canvas, scene_t)
    elif scene_index == 1:
        draw_connection_scene(canvas, scene_t)
    elif scene_index == 2:
        draw_funnel_scene(canvas, scene_t)
    elif scene_index == 3:
        draw_daily_scene(canvas, scene_t)
    elif scene_index == 4:
        draw_history_scene(canvas, scene_t)
    else:
        draw_team_scene(canvas, scene_t)
    return canvas.convert("RGB")


def run(args: list[str], log: Path | None = None) -> None:
    output = subprocess.PIPE if log is None else log.open("w", encoding="utf-8")
    try:
        subprocess.run([FFMPEG, "-hide_banner", "-nostdin", *map(str, args)], check=True, stdout=output, stderr=subprocess.STDOUT)
    finally:
        if log is not None:
            output.close()


def render_video(path: Path) -> None:
    command = [
        FFMPEG, "-y", "-hide_banner", "-loglevel", "error", "-f", "image2pipe", "-vcodec", "png",
        "-r", str(FPS), "-i", "-", "-vf", f"scale={OUT_W}:{OUT_H}:flags=lanczos,format=yuv420p",
        "-c:v", "libx264", "-preset", "medium", "-crf", "19", "-pix_fmt", "yuv420p", "-t", str(TOTAL_SECONDS),
        "-movflags", "+faststart", str(path),
    ]
    process = subprocess.Popen(command, stdin=subprocess.PIPE)
    assert process.stdin is not None
    try:
        for frame in range(TOTAL_SECONDS * FPS):
            make_frame(frame).save(process.stdin, format="PNG", optimize=False)
    finally:
        process.stdin.close()
    if process.wait() != 0:
        raise RuntimeError("ffmpeg failed while encoding the motion graphics")


def stamp(seconds: int) -> str:
    return f"00:00:{seconds:02d},000"


def main() -> None:
    if not VOICE.is_file():
        raise FileNotFoundError(VOICE)
    load_sources()
    OUTPUT.mkdir(parents=True, exist_ok=True)
    if WORK.exists():
        shutil.rmtree(WORK)
    WORK.mkdir(parents=True)

    silent = WORK / "motion-silent.mp4"
    render_video(silent)
    final = OUTPUT / "GlaDO_ad_ru.mp4"
    run([
        "-y", "-i", silent, "-ss", "0", "-t", str(TOTAL_SECONDS), "-i", VOICE,
        "-map", "0:v:0", "-map", "1:a:0", "-t", str(TOTAL_SECONDS),
        "-af", "loudnorm=I=-16:TP=-1.5:LRA=7,aresample=48000",
        "-c:v", "copy", "-c:a", "aac", "-b:a", "160k", "-ac", "2", "-ar", "48000",
        "-metadata", "title=GlaDO — короткая видеореклама",
        "-metadata", "artist=GlaDO SYSTEM",
        "-metadata", "comment=Motion graphics product advertisement",
        "-movflags", "+faststart", final,
    ], OUTPUT / "GlaDO_ad_ru.log")

    captions = [
        ("\u0410\u041d\u0410\u041b\u0418\u0422\u0418\u041a\u0410 \u00b7 \u0420\u0415\u0428\u0415\u041d\u0418\u042f \u0412 \u041e\u0414\u041d\u041e\u041c \u041e\u041a\u041d\u0415", "\u0423\u043f\u0440\u0430\u0432\u043b\u044f\u0439\u0442\u0435 \u043c\u0430\u0433\u0430\u0437\u0438\u043d\u043e\u043c \u043d\u0430 \u043e\u0441\u043d\u043e\u0432\u0435 \u0434\u0430\u043d\u043d\u044b\u0445"),
        ("\u041f\u041e\u0414\u041a\u041b\u042e\u0427\u0415\u041d\u0418\u0415 \u0414\u0410\u041d\u041d\u042b\u0425", "\u0412\u0441\u0435 \u043a\u0430\u0431\u0438\u043d\u0435\u0442\u044b \u043f\u043e\u0434 \u043a\u043e\u043d\u0442\u0440\u043e\u043b\u0435\u043c"),
        ("\u041f\u0420\u041e\u0414\u0410\u0416\u0418", "\u041e\u0442 \u043a\u043b\u0438\u043a\u0430 \u0434\u043e \u0432\u044b\u043a\u0443\u043f\u0430"),
        ("\u0414\u0418\u041d\u0410\u041c\u0418\u041a\u0410 \u041f\u041e \u0414\u041d\u042f\u041c", "\u0417\u0430\u043c\u0435\u0447\u0430\u0439\u0442\u0435 \u0442\u043e\u0447\u043a\u0443 \u0438\u0437\u043c\u0435\u043d\u0435\u043d\u0438\u044f"),
        ("\u041a\u0410\u0420\u0422\u041e\u0427\u041a\u0418 \u0422\u041e\u0412\u0410\u0420\u041e\u0412", "\u041c\u0435\u043d\u044f\u0439\u0442\u0435 \u043e\u0441\u043e\u0437\u043d\u0430\u043d\u043d\u043e"),
        ("\u041a\u041e\u041c\u0410\u041d\u0414\u0410 \u0418 \u0410\u0412\u0422\u041e\u041c\u0410\u0422\u0418\u0417\u0410\u0426\u0418\u042f", "\u0421\u0438\u0433\u043d\u0430\u043b\u044b \u0441\u0442\u0430\u043d\u043e\u0432\u044f\u0442\u0441\u044f \u0434\u0435\u0439\u0441\u0442\u0432\u0438\u044f\u043c\u0438"),
    ]
    rows = []
    for index, (kicker, title) in enumerate(captions):
        start = index * SCENE_SECONDS
        end = start + SCENE_SECONDS
        rows.append(f"{index + 1}\n{stamp(start)} --> {stamp(end)}\n{kicker}\n{title}")
    (OUTPUT / "GlaDO_ad_ru.srt").write_text("\n\n".join(rows) + "\n", encoding="utf-8")

    manifest = {
        "video": final.name,
        "duration_seconds": TOTAL_SECONDS,
        "resolution": f"{OUT_W}x{OUT_H}",
        "fps": FPS,
        "mode": "generated-motion-graphics",
        "audio": str(VOICE),
        "scenes": [scene["kicker"] for scene in SCENES],
        "visuals": ["animated metrics", "funnel", "daily chart", "change history", "team workflow", "CTA"],
    }
    (OUTPUT / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Created {final} ({TOTAL_SECONDS}s, generated motion graphics)")


if __name__ == "__main__":
    main()
