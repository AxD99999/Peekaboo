import io
import random

from PIL import Image

from peekaboo import imaging


def test_rects_for_monitor_offsets_and_clips():
    mon = {"left": 1920, "top": 0, "width": 1920, "height": 1080}
    rects = [(1800, 100, 2100, 300), (0, 0, 100, 100), (3700, 1000, 4000, 1200)]
    assert imaging.rects_for_monitor(rects, mon) == [(0, 100, 180, 300), (1780, 1000, 1920, 1080)]


def test_negative_monitor_position():
    mon = {"left": -1280, "top": -200, "width": 1280, "height": 1024}
    assert imaging.rects_for_monitor([(-100, -100, 50, 50)], mon) == [(1180, 100, 1280, 250)]


def test_black_out():
    img = Image.new("RGB", (100, 100), (255, 255, 255))
    assert imaging.black_out(img, [(10, 10, 20, 20), (200, 200, 300, 300)]) == 1
    assert img.getpixel((15, 15)) == (0, 0, 0)
    assert img.getpixel((20, 20)) == (255, 255, 255)


def test_shrink():
    img = Image.new("RGB", (3840, 1080))
    small = imaging.shrink(img, 1568)
    assert max(small.size) == 1568
    assert imaging.shrink(small, 2000) is small


def test_encode_prefers_png_for_simple_images():
    img = Image.new("RGB", (800, 600), (240, 240, 240))
    data, fmt, size = imaging.encode(img, 500_000)
    assert fmt == "png" and size == (800, 600)
    Image.open(io.BytesIO(data)).verify()


def test_encode_stays_in_budget_for_noisy_images():
    rnd = random.Random(1)
    img = Image.frombytes("RGB", (1568, 882), bytes(rnd.getrandbits(8) for _ in range(1568 * 882 * 3)))
    data, fmt, size = imaging.encode(img, 200_000)
    assert len(data) <= 200_000
    assert fmt == "jpeg"
    assert Image.open(io.BytesIO(data)).size == size
