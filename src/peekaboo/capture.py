"""Taking the screenshots: one picture per monitor, hidden apps blacked out."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from PIL import Image

from . import imaging, winapi


@dataclass
class Shot:
    number: int  # 1-based monitor number
    primary: bool
    screen_size: tuple[int, int]  # real size of the monitor in pixels
    image_size: tuple[int, int]  # size of the picture sent to Claude
    hidden_areas: int
    data: bytes
    fmt: str  # "png" or "jpeg"


class MonitorChoiceError(ValueError):
    pass


def take(monitor: int, settings: dict[str, Any]) -> list[Shot]:
    """Grab monitor N (1-based), or every monitor when monitor is 0."""
    import mss  # imported here so tests can run without a screen

    winapi.set_dpi_aware()
    hidden_rects = winapi.window_rects_for_apps(settings.get("hidden_apps", []))
    with mss.mss() as sct:
        monitors = sct.monitors[1:]  # [0] is the whole desktop combined
        if not monitors:
            raise RuntimeError("Windows didn't report any monitors.")
        if monitor < 0 or monitor > len(monitors):
            raise MonitorChoiceError(
                f"There is no monitor {monitor}. This PC has {len(monitors)} monitor(s); "
                "use 0 for all of them."
            )
        chosen = range(len(monitors)) if monitor == 0 else [monitor - 1]
        budget = max(50_000, settings.get("max_total_kb", 700) * 1024 // len(chosen))
        shots: list[Shot] = []
        for index in chosen:
            mon = monitors[index]
            raw = sct.grab(mon)
            img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
            hidden = imaging.black_out(img, imaging.rects_for_monitor(hidden_rects, mon))
            small = imaging.shrink(img, settings.get("max_image_side", 1568))
            data, fmt, size = imaging.encode(small, budget)
            shots.append(
                Shot(
                    number=index + 1,
                    primary=mon["left"] == 0 and mon["top"] == 0,
                    screen_size=(mon["width"], mon["height"]),
                    image_size=size,
                    hidden_areas=hidden,
                    data=data,
                    fmt=fmt,
                )
            )
    return shots
