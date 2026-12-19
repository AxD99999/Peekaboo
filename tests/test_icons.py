import pytest

from peekaboo import icons

STATES = ["on", "paused", "looking", "remote_looking"]
SIZES = [16, 32, 64]


@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("remote", [False, True])
def test_every_state_renders(state, size, remote):
    img = icons.make_icon(state, size, remote=remote)
    assert img.size == (size, size)
    assert img.mode == "RGBA"
    assert img.getbbox() is not None  # something was drawn


def test_old_calls_still_work():
    assert icons.make_icon().size == (64, 64)
    assert icons.make_icon("paused").size == (64, 64)
    assert icons.make_icon("looking", 32).size == (32, 32)
    assert icons.make_icon("unknown-state", 16).size == (16, 16)


@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("size", SIZES)
def test_remote_badge_changes_bottom_right_corner(state, size):
    plain = icons.make_icon(state, size)
    badged = icons.make_icon(state, size, remote=True)
    left, top, right, bottom = icons.badge_box(size)
    assert right < size and bottom < size and left > size // 3 and top > size // 3
    corner = (left, top, right + 1, bottom + 1)
    assert plain.crop(corner).tobytes() != badged.crop(corner).tobytes()
    # much of the badge is the green globe colour
    box = badged.crop(corner)
    green = sum(1 for x in range(box.width) for y in range(box.height)
                if box.getpixel((x, y)) == (*icons.BADGE_COLOR, 255))
    assert green >= box.width * box.height // 4


@pytest.mark.parametrize("size", SIZES)
def test_badge_leaves_top_left_alone(size):
    plain = icons.make_icon("on", size)
    badged = icons.make_icon("on", size, remote=True)
    half = (0, 0, size // 2, size // 2)
    assert plain.crop(half).tobytes() == badged.crop(half).tobytes()


@pytest.mark.parametrize("size", SIZES)
def test_remote_looking_is_red(size):
    img = icons.make_icon("remote_looking", size)
    r, g, b, a = img.getpixel((max(1, size // 16), size // 2))  # left edge of the rounded square
    assert a == 255
    assert (r, g, b) == icons.COLORS["remote_looking"]
    assert r > 200 and g < 80 and b < 80


def test_remote_looking_differs_from_local_looking():
    assert icons.COLORS["remote_looking"] != icons.COLORS["looking"]
    a = icons.make_icon("remote_looking", 32)
    b = icons.make_icon("looking", 32)
    assert a.tobytes() != b.tobytes()
