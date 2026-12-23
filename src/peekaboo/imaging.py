"""Blacking out hidden apps, shrinking and compressing screenshots."""

from __future__ import annotations

import io
from collections.abc import Iterable, Mapping

from PIL import Image, ImageDraw

Rect = tuple[int, int, int, int]  # left, top, right, bottom (right/bottom exclusive)


def rects_for_monitor(rects: Iterable[Rect], monitor: Mapping[str, int]) -> list[Rect]:
    """Move desktop-wide rectangles into one monitor's own coordinates, clipped to it."""
    left, top = monitor["left"], monitor["top"]
    width, height = monitor["width"], monitor["height"]
    out: list[Rect] = []
    for l, t, r, b in rects:
        l2, t2 = max(0, l - left), max(0, t - top)
        r2, b2 = min(width, r - left), min(height, b - top)
        if r2 > l2 and b2 > t2:
            out.append((l2, t2, r2, b2))
    return out


def intersect(a: Rect, b: Rect) -> Rect | None:
    l, t, r, b_ = max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])
    return (l, t, r, b_) if r > l and b_ > t else None


def area(rect: Rect) -> int:
    return max(0, rect[2] - rect[0]) * max(0, rect[3] - rect[1])


def subtract(rects: Iterable[Rect], cover: Rect) -> list[Rect]:
    """What's left of rects once cover is laid over them, as smaller rectangles."""
    out: list[Rect] = []
    for rect in rects:
        cut = intersect(rect, cover)
        if cut is None:
            out.append(rect)
            continue
        l, t, r, b = rect
        cl, ct, cr, cb = cut
        for part in ((l, t, r, ct), (l, cb, r, b), (l, ct, cl, cb), (cr, ct, r, cb)):
            if part[2] > part[0] and part[3] > part[1]:
                out.append(part)
    return out


def black_out(img: Image.Image, rects: Iterable[Rect]) -> int:
    """Paint each rectangle solid black. Returns how many were painted."""
    draw = ImageDraw.Draw(img)
    count = 0
    for l, t, r, b in rects:
        l, t = max(0, l), max(0, t)
        r, b = min(img.width, r), min(img.height, b)
        if r > l and b > t:
            draw.rectangle([l, t, r - 1, b - 1], fill=(0, 0, 0))
            count += 1
    return count


def shrink(img: Image.Image, max_side: int) -> Image.Image:
    longest = max(img.width, img.height)
    if longest <= max_side:
        return img
    scale = max_side / longest
    size = (max(1, round(img.width * scale)), max(1, round(img.height * scale)))
    return img.resize(size, Image.LANCZOS)


def _png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=False, compress_level=6)
    return buf.getvalue()


def _jpeg(img: Image.Image, quality: int) -> bytes:
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=quality, optimize=True)
    return buf.getvalue()


def encode(img: Image.Image, max_bytes: int) -> tuple[bytes, str, tuple[int, int]]:
    """Return (bytes, "png" or "jpeg", final size), as sharp as fits in max_bytes.

    PNG keeps text crisp, so it's used when it fits. Otherwise JPEG at falling quality,
    and as a last resort the picture is made smaller.
    """
    data = _png(img)
    if len(data) <= max_bytes:
        return data, "png", img.size
    current = img
    while True:
        for quality in (85, 75, 65, 55, 45):
            data = _jpeg(current, quality)
            if len(data) <= max_bytes:
                return data, "jpeg", current.size
        if max(current.width, current.height) <= 400:
            return data, "jpeg", current.size
        current = current.resize(
            (max(1, int(current.width * 0.8)), max(1, int(current.height * 0.8))), Image.LANCZOS
        )
