"""Сборка PNG-слоёв лица из SVG-пакета (assets/face/svg) — запускается на ПК, не на приставке.

Каждый SVG = общий корпус + блок `<!-- expression details -->`, в котором 1-я строка — глаза,
2-я — рот, 3-я (не всегда) — значок/эффект. Корпус одинаков во всех файлах — рендерится один раз.
Дополнительно генерируются: закрытые глаза (моргание) и кадры открытого рта для речи.

Результат — assets/face/png/*.png (слои обрезаны по непрозрачной области) и manifest.json
с координатами слоёв. На приставке нужен только pygame: SVG-рендер (cairosvg) там не ставим.

Запуск из ~/robot/client: ../.venv/bin/python tools/build_face_assets.py [--size 660]
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
from pathlib import Path

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")

import cairosvg  # noqa: E402  (только на ПК)
import pygame  # noqa: E402

ROOT = Path(__file__).resolve().parents[1] / "assets" / "face"
SVG_DIR = ROOT / "svg"
OUT_DIR = ROOT / "png"
VIEW = 512
MARKER = "<!-- expression details -->"

# файл SVG -> имя эмоции в программе
FILES = {
    "01_neutral": "neutral", "02_joy": "happy", "03_laughter": "laugh", "04_sarcasm": "sarcastic",
    "05_confidence": "smug", "06_thinking": "thinking", "07_curiosity": "curious",
    "08_surprise": "surprised", "09_confusion": "confused", "10_realization": "insight",
    "11_anger": "angry", "12_irritation": "irritated", "13_disgust": "disgust", "14_sadness": "sad",
    "15_disappointment": "disappointed", "16_fatigue": "tired", "17_boredom": "bored",
    "18_sleep": "sleep", "19_attention": "alert", "20_error": "error",
}

BLINK_EYES = ('<g fill="none" stroke="#FFE58A" stroke-width="10" stroke-linecap="round">'
              '<path d="M156 246 H224 M288 246 H356"/></g>')
SPEAK_GAPS = (5, 10, 15, 20)  # щель между рядами зубов, единицы SVG; кадр 0 — рот neutral


def speak_mouth(gap: int) -> str:
    h = (38 - gap) / 2
    teeth = " ".join(f"M{x} 326 V364" for x in (208, 232, 256, 280, 304))
    return (f'<rect x="184" y="322" width="144" height="46" rx="13" fill="#050B10"/>'
            f'<rect x="188" y="326" width="136" height="{h:g}" rx="8" fill="url(#glow)"/>'
            f'<rect x="188" y="{364 - h:g}" width="136" height="{h:g}" rx="8" fill="url(#glow)"/>'
            f'<path d="{teeth}" stroke="#101820" stroke-width="5"/>'
            f'<rect x="184" y="322" width="144" height="46" rx="13" fill="none" stroke="#101820" '
            f'stroke-width="8"/>')


def split(svg: str) -> tuple[str, str, list[str]]:
    """-> (шапка с <defs>, корпус, строки выражения)."""
    head_end = svg.index("</defs>") + len("</defs>")
    body, expr = svg[head_end:].split(MARKER, 1)
    lines = [ln for ln in expr.replace("</svg>", "").splitlines() if ln.strip()]
    header = re.sub(r"<title.*?</desc>", "", svg[:head_end], flags=re.S)
    return header, body, lines


def render(header: str, content: str, size: int) -> pygame.Surface:
    png = cairosvg.svg2png(bytestring=(header + content + "</svg>").encode(), output_width=size,
                           output_height=size)
    return pygame.image.load(io.BytesIO(png), "x.png")


def save_layer(name: str, surf: pygame.Surface, manifest: dict) -> None:
    rect = surf.get_bounding_rect(min_alpha=1)
    if rect.w == 0:
        return
    pygame.image.save(surf.subsurface(rect), str(OUT_DIR / f"{name}.png"))
    manifest["layers"][name] = [rect.x, rect.y]


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--size", type=int, default=1000, help="сторона квадрата робота в пикселях")
    size = p.parse_args().size
    pygame.display.init()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for old in OUT_DIR.glob("*.png"):
        old.unlink()
    k = size / VIEW
    manifest: dict = {"size": size, "view": VIEW, "layers": {}, "emotions": {},
                      "antenna": [round(256 * k), round(35 * k)],
                      "eyes_center": [round(256 * k), round(246 * k)]}
    header = body0 = None
    for stem, emo in FILES.items():
        header, body, lines = split((SVG_DIR / f"{stem}.svg").read_text(encoding="utf-8"))
        if body0 is None:
            body0 = body
            save_layer("base", render(header, body, size), manifest)
        elif body != body0:
            raise SystemExit(f"{stem}: корпус отличается от остальных — слои не совместимы")
        parts = {}
        for role, line in zip(("eyes", "mouth", "extra"), lines):
            save_layer(f"{emo}_{role}", render(header, line, size), manifest)
            parts[role] = f"{emo}_{role}"
        manifest["emotions"][emo] = parts
    save_layer("blink_eyes", render(header, BLINK_EYES, size), manifest)
    manifest["speak"] = ["neutral_mouth"]
    for i, gap in enumerate(SPEAK_GAPS, 1):
        save_layer(f"speak_{i}", render(header, speak_mouth(gap), size), manifest)
        manifest["speak"].append(f"speak_{i}")
    (OUT_DIR / "manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    total = sum(f.stat().st_size for f in OUT_DIR.glob("*.png"))
    print(f"{len(manifest['layers'])} слоёв, {total / 1024:.0f} КБ -> {OUT_DIR}")


if __name__ == "__main__":
    main()
