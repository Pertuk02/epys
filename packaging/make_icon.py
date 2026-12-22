"""Crea packaging/epys.ico dall'SVG accanto (stessa tessera e stile delle altre app della suite).

Ogni misura si disegna a sé (niente rimpicciolimento della 256), così anche a 16 px resta nitida.
Uso: python packaging/make_icon.py   (serve Pillow e cairosvg)
"""
from __future__ import annotations

import io
from pathlib import Path

import cairosvg
from PIL import Image

HERE = Path(__file__).resolve().parent
SIZES = [16, 20, 24, 32, 40, 48, 64, 128, 256]


def render(size: int) -> Image.Image:
    png = cairosvg.svg2png(url=str(HERE / "epys.svg"), output_width=size, output_height=size)
    return Image.open(io.BytesIO(png)).convert("RGBA")


if __name__ == "__main__":
    imgs = [render(s) for s in SIZES]
    out = HERE / "epys.ico"
    imgs[-1].save(out, format="ICO", sizes=[(s, s) for s in SIZES], append_images=imgs[:-1])
    print(f"scritto {out}")
