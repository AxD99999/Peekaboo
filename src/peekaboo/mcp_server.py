"""The plug-in (MCP server) that the Claude desktop app and Claude Code start.

It offers one tool, look_at_screen. Claude decides when to call it.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Annotated, Any

from mcp.server.fastmcp import FastMCP, Image
from mcp.types import ToolAnnotations
from pydantic import Field

from . import __version__, capture, winapi
from . import settings as st

TOOL_DESCRIPTION = """\
Takes a fresh screenshot of the user's screen and returns it as images (one per monitor).

Use this whenever the user's message refers to something they can see, even if they
don't say "screen" or "look": for example "this", "here", "what I just wrote", "this
error", "this page", "does this look right?", "what do you think of this?", "how do I
fix this?". When in doubt and the question seems to be about something on their screen,
look rather than asking them to describe or paste it. Take a new screenshot for each new
question, since the screen changes.

Black boxes are apps the user chose to hide. If the tool says screen sharing is paused or
not running, tell the user you can't see their screen right now and why, in a short
sentence, and don't guess what's on it."""

SERVER_INSTRUCTIONS = (
    "peekaboo lets you see the user's Windows screen. Call look_at_screen yourself whenever "
    "a request implies you should look at what is on their screen; the user expects you to "
    "infer this without being told to look."
)

PAUSED_MESSAGE = (
    "Screen sharing is paused by the user, so no screenshot was taken. Tell the user you "
    "can't see their screen right now. They can turn it back on from the peekaboo icon by "
    "the clock, or with their pause shortcut."
)

NOT_RUNNING_MESSAGE = (
    "peekaboo's tray app isn't running, so screen sharing is off for safety and no "
    "screenshot was taken. Tell the user to start peekaboo from the Start menu (it shows an "
    "eye icon by the clock), then ask again."
)

mcp = FastMCP("peekaboo", instructions=SERVER_INSTRUCTIONS)

Taker = Callable[[int, dict[str, Any]], list[capture.Shot]]


def build_response(
    monitor: int = 0, take: Taker = capture.take, record: bool = True
) -> list[Any] | str:
    """Everything the tool does, separated out so it can be tested without a screen.

    ``record=False`` skips writing last_capture.json (the amber blink); the remote server
    uses it because it shows its own signs for remote looks.
    """
    if not st.tray_is_running():
        st.log("screenshot refused: tray app not running")
        return NOT_RUNNING_MESSAGE
    settings = st.load_settings()
    if settings["paused"]:
        st.log("screenshot refused: paused")
        return PAUSED_MESSAGE
    try:
        shots = take(monitor, settings)
    except capture.MonitorChoiceError as exc:
        return str(exc)
    except Exception as exc:  # report the problem to Claude instead of crashing
        st.log(f"screenshot failed: {exc!r}")
        return f"peekaboo couldn't take a screenshot: {exc}"
    if record:
        st.record_capture()
    st.log(f"screenshot taken: {len(shots)} monitor(s)")

    when = time.strftime("%H:%M:%S")
    total = len(shots) if monitor == 0 else None
    intro = f"Screenshot taken at {when} (user's local time)."
    if total:
        intro += f" The user has {total} monitor(s); one picture each follows."
    parts: list[Any] = [intro]
    for shot in shots:
        label = f"Monitor {shot.number}"
        if shot.primary:
            label += " (main screen)"
        label += f": real size {shot.screen_size[0]}x{shot.screen_size[1]}"
        if shot.image_size != shot.screen_size:
            label += f", shown here at {shot.image_size[0]}x{shot.image_size[1]}"
        if shot.hidden_areas:
            label += f". {shot.hidden_areas} area(s) blacked out because the user hides those apps"
        parts.append(label + ".")
        parts.append(Image(data=shot.data, format=shot.fmt))
    return parts


@mcp.tool(
    name="look_at_screen",
    title="Look at screen",
    description=TOOL_DESCRIPTION,
    annotations=ToolAnnotations(
        title="Look at screen",
        readOnlyHint=True,
        destructiveHint=False,
        idempotentHint=False,
        openWorldHint=False,
    ),
)
def look_at_screen(
    monitor: Annotated[
        int,
        Field(
            description="0 (the default) for every monitor. 1, 2, ... for just that monitor, "
            "for example to look again at one screen.",
            ge=0,
            le=16,
        ),
    ] = 0,
):
    return build_response(monitor)


def main() -> None:
    winapi.set_dpi_aware()
    st.log(f"plug-in started (version {__version__})")
    mcp.run()  # talks to Claude over stdin/stdout


if __name__ == "__main__":
    main()
