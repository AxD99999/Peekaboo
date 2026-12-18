"""The tray icon pictures, drawn in code so there are no image files to ship."""

from __future__ import annotations

from PIL import Image, ImageDraw

COLORS = {
    "on": (37, 99, 235),  # blue: sharing is on
    "paused": (120, 120, 120),  # grey: paused
    "looking": (245, 158, 11),  # amber: Claude just looked
}


def make_icon(state: str = "on", size: int = 64) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    s = size / 64
    d.rounded_rectangle([1 * s, 1 * s, 63 * s, 63 * s], radius=14 * s, fill=COLORS.get(state, COLORS["on"]))
    white = (255, 255, 255)
    if state == "paused":
        # closed eye: a curved lid with lashes
        d.arc([10 * s, 14 * s, 54 * s, 44 * s], start=20, end=160, fill=white, width=max(2, int(5 * s)))
        for x1, x2 in ((20, 16), (32, 32), (44, 48)):
            d.line([x1 * s, 42 * s, x2 * s, 51 * s], fill=white, width=max(2, int(4 * s)))
    else:
        # open eye
        d.ellipse([8 * s, 18 * s, 56 * s, 46 * s], fill=white)
        d.ellipse([22 * s, 18 * s, 42 * s, 46 * s], fill=COLORS.get(state, COLORS["on"]))
        d.ellipse([28 * s, 25 * s, 36 * s, 39 * s], fill=(15, 23, 42))
    return img


def save_ico(path: str) -> None:
    make_icon("on", 256).save(path, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (256, 256)])
