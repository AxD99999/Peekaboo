"""Starts the built plug-in exactly like Claude does and asks it for a screenshot.

Usage: python ci/smoke_mcp.py path\\to\\peekaboo-mcp.exe
"""

import base64
import io
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from PIL import Image


# A real window with a loud colour and some selected text, run by powershell.exe.
LETTER = """
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
$f = New-Object Windows.Forms.Form
$f.Text = 'Smoke letter'; $f.Width = 700; $f.Height = 500; $f.TopMost = $true
$f.StartPosition = 'Manual'; $f.Location = New-Object Drawing.Point 80, 80
$f.BackColor = [Drawing.Color]::Magenta
$t = New-Object Windows.Forms.TextBox
$t.Multiline = $true; $t.Width = 400; $t.Height = 80; $t.Text = 'before teh cat after'
$f.Controls.Add($t)
$f.Add_Shown({ $f.Activate(); $t.Focus(); $t.Select(7, 7) })
[Windows.Forms.Application]::Run($f)
"""


def magenta(result) -> int:
    total = 0
    for c in result.content:
        if c.type == "image":
            img = Image.open(io.BytesIO(base64.b64decode(c.data))).convert("RGB")
            total += sum(n for n, (r, g, b) in img.getcolors(1 << 24) if r > 200 and g < 60 and b > 200)
    return total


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

            # 4. A real window: found by title, its selected text read, then hidden.
            letter = subprocess.Popen(["powershell.exe", "-NoProfile", "-Command", LETTER])
            try:
                for _ in range(20):
                    await anyio.sleep(1)
                    (home / "heartbeat.json").write_text(json.dumps({"time": time.time(), "pid": 1}))
                    res = await session.call_tool("look_at_screen", {"window": "smoke letter"})
                    if magenta(res):
                        break
                texts = "\n".join(c.text for c in res.content if c.type == "text")
                print(texts)
                assert magenta(res) > 10_000, "the test window didn't show up"
                print("ok: shows one window")
                if "teh cat" not in texts:
                    subprocess.run([sys.executable, str(Path(__file__).with_name("dump_text.py")), "Smoke letter"])
                assert "text selected" in texts and "teh cat" in texts, "selected text not read"
                assert "before" not in texts, "sent more than the selection"
                print("ok: reads the selected text")

                close_up = await session.call_tool("look_at_screen", {"monitor": 1, "area": [0, 0, 50, 50]})
                assert [c.type for c in close_up.content].count("image") == 1, close_up
                print("ok: close-up works")

                (home / "settings.json").write_text(json.dumps({"hidden_apps": ["powershell.exe"]}))
                (home / "heartbeat.json").write_text(json.dumps({"time": time.time(), "pid": 1}))
                res = await session.call_tool("look_at_screen", {})
                texts = "\n".join(c.text for c in res.content if c.type == "text")
                print(texts)
                assert any(c.type == "image" for c in res.content), texts
                assert magenta(res) == 0, "a hidden app's window was visible"
                assert "Smoke letter" not in texts and "teh cat" not in texts, texts
                print("ok: a hidden app's picture, title and text all stay out")
            finally:
                letter.kill()
                log = home / "peekaboo.log"
                print(log.read_text(encoding="utf-8", errors="replace") if log.exists() else "(no log)")


if __name__ == "__main__":
    anyio.run(main, sys.argv[1])
