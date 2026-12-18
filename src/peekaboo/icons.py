"""The tray icon pictures, drawn in code so there are no image files to ship."""

from __future__ import annotations

from PIL import Image, ImageDraw

COLORS = {
    "on": (37, 99, 235),  # blue: sharing is on
    "paused": (120, 120, 120),  # grey: paused
    "looking": (245, 158, 11),  # amber: Claude just looked (on this PC)
    "remote_looking": (220, 38, 38),  # red: Claude just looked remotely (from the cloud)
}

BADGE_COLOR = (22, 163, 74)  # green globe: remote access is on
WHITE = (255, 255, 255)


def badge_box(size: int) -> tuple[int, int, int, int]:
    """Where the remote badge goes (bottom-right corner), as (left, top, right, bottom)."""
    radius = max(3, int(size * 0.22))
    outline = max(1, round(size / 32))
    edge = size - 1
    return (edge - 2 * (radius + outline), edge - 2 * (radius + outline), edge, edge)


def _draw_globe(d: ImageDraw.ImageDraw, size: int) -> None:
    left, top, right, bottom = badge_box(size)
    outline = max(1, round(size / 32))
    # white ring so the badge stands out on any background colour
    d.ellipse([left, top, right, bottom], fill=WHITE)
    inner = [left + outline, top + outline, right - outline, bottom - outline]
    d.ellipse(inner, fill=BADGE_COLOR)
    cx = (left + right) / 2
    cy = (top + bottom) / 2
    line = max(1, round(size / 40))
    r = (inner[2] - inner[0]) / 2
    pad = max(1.0, r * 0.25)
    if size < 24:
        # at 16 px the lines would read as "+" or "-": a plain green dot instead
        return
    # equator
    d.line([inner[0] + pad, cy, inner[2] - pad, cy], fill=WHITE, width=line)
    if size >= 32:
        # meridian drawn as a narrow ellipse, so it reads as a globe
        d.ellipse([cx - r * 0.45, inner[1] + pad * 0.5, cx + r * 0.45, inner[3] - pad * 0.5],
                  outline=WHITE, width=line)
    else:
        d.line([cx, inner[1] + pad, cx, inner[3] - pad], fill=WHITE, width=line)


def make_icon(state: str = "on", size: int = 64, remote: bool = False) -> Image.Image:
    """Draw the eye. ``remote=True`` adds a small globe badge (remote access is on)."""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    s = size / 64
    color = COLORS.get(state, COLORS["on"])
    d.rounded_rectangle([1 * s, 1 * s, 63 * s, 63 * s], radius=14 * s, fill=color)
    if state == "paused":
        # closed eye: a curved lid with lashes
        d.arc([10 * s, 14 * s, 54 * s, 44 * s], start=20, end=160, fill=WHITE, width=max(2, int(5 * s)))
        for x1, x2 in ((20, 16), (32, 32), (44, 48)):
            d.line([x1 * s, 42 * s, x2 * s, 51 * s], fill=WHITE, width=max(2, int(4 * s)))
    else:
        # open eye
        d.ellipse([8 * s, 18 * s, 56 * s, 46 * s], fill=WHITE)
        d.ellipse([22 * s, 18 * s, 42 * s, 46 * s], fill=color)
        d.ellipse([28 * s, 25 * s, 36 * s, 39 * s], fill=(15, 23, 42))
    if remote:
        _draw_globe(d, size)
    return img


def save_ico(path: str) -> None:
    make_icon("on", 256).save(path, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (256, 256)])
