"""Starts the built plug-in exactly like Claude does and asks it for a screenshot.

Usage: python ci/smoke_mcp.py path\\to\\peekaboo-mcp.exe
"""

import base64
import io
import json
import os
import sys
import tempfile
import time
from pathlib import Path

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from PIL import Image


async def main(exe: str) -> None:
    home = Path(tempfile.mkdtemp(prefix="peekaboo-smoke-"))
    env = dict(os.environ, PEEKABOO_HOME=str(home))
    params = StdioServerParameters(command=exe, args=[], env=env)

    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            init = await session.initialize()
            print("server:", init.serverInfo.name, init.serverInfo.version)
            tools = await session.list_tools()
            assert [t.name for t in tools.tools] == ["look_at_screen"], tools

            # 1. No tray app running: must refuse.
            res = await session.call_tool("look_at_screen", {})
            text = " ".join(c.text for c in res.content if c.type == "text")
            assert "isn't running" in text and not any(c.type == "image" for c in res.content), text
            print("ok: refuses without the tray app")

            # 2. Pretend the tray app is running and paused.
            (home / "heartbeat.json").write_text(json.dumps({"time": time.time(), "pid": 1}))
            (home / "settings.json").write_text(json.dumps({"paused": True}))
            res = await session.call_tool("look_at_screen", {})
            assert "paused" in res.content[0].text, res
            print("ok: refuses while paused")

            # 3. Running and not paused: real screenshot of every monitor.
            (home / "settings.json").write_text(json.dumps({"paused": False}))
            res = await session.call_tool("look_at_screen", {})
            images = [c for c in res.content if c.type == "image"]
            texts = [c.text for c in res.content if c.type == "text"]
            print("\n".join(texts))
            assert images, f"no image returned: {texts}"
            total = 0
            for c in images:
                raw = base64.b64decode(c.data)
                total += len(raw)
                img = Image.open(io.BytesIO(raw))
                print(f"image: {c.mimeType} {img.size} {len(raw)} bytes")
            assert total <= 700 * 1024, total
            assert (home / "last_capture.json").exists()
            print("ok: screenshot works")


if __name__ == "__main__":
    anyio.run(main, sys.argv[1])
