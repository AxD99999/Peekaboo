# peekaboo

peekaboo lets Claude look at your Windows screen when you ask. Ask something like
"does this sentence read OK?" in the Claude desktop app or Claude Code, and Claude takes
a screenshot by itself and answers.

- It only looks when Claude decides your question needs it. It never watches all the time.
- It sees the window you're in, sharp enough to read, plus a small overview of each monitor.
  It can look closer at any part by itself.
- Where the app allows it, it also gets the exact text you've selected, or the text in view.
  Password boxes are never read, and you can turn this off in **Settings…**.
- **Pause anytime** with **Ctrl + Alt + P**, or by clicking the eye icon by the clock.
- **Hidden apps:** pick apps whose windows get blacked out before Claude sees anything.
- Free: it works on your normal Claude plan, with no API key.


## Install

1. On this repo's GitHub page, click **Releases** on the right, open the newest one, and
   download **peekaboo-setup.exe**. After that, **Check for updates…** in the eye icon's
   menu installs new versions for you.
2. Run it. Windows may show a blue "Windows protected your PC" box, because the installer
   isn't signed. Click **More info**, then **Run anyway**.
3. Click through the installer. It connects peekaboo to the Claude desktop app and to
   Claude Code (if you have it), and starts the eye icon by the clock.
4. **Fully quit the Claude desktop app** (right-click the Claude icon by the clock, then
   **Quit**) and open it again. Closing the window isn't enough.

## Try it

1. In the Claude desktop app, start a new chat and ask: "What's on my screen right now?"
2. The first time, Claude asks for permission to use **Look at screen**. Allow it
   (pick the "always" option if you don't want to be asked each time).
3. Now try something where you don't mention the screen, like typing a sentence in
   Notepad and asking "does this sentence read OK?"
4. The eye icon blinks orange each time Claude looks.
5. Press **Ctrl + Alt + P**. The icon turns grey and Claude can't see your screen.
   Press it again to turn sharing back on.

In Claude Code, peekaboo shows up as the `peekaboo` tool once you start a new session.

## The eye icon's menu

Right-click the eye icon by the clock (it may be under the little ^ arrow):

- **Pause / Resume screen sharing** (a left click does the same)
- **What Claude sees…**: shows exactly what a look would send right now, without sending it.
  Good for checking your hidden apps.
- **Recent looks…**: when Claude looked, on this PC or remotely. The pictures aren't saved.
- **Settings…**: hidden apps, the pause shortcut, whether to send text, remote options, and
  **Connect to Claude again** (use it if Claude stops seeing peekaboo, then fully quit and
  reopen Claude)
- **Remote access** and **Remote options**: see below
- **Check for updates…**: looks for a newer peekaboo. If there is one, it asks first,
  then downloads it, checks it against its SHA-256 checksum and installs it. peekaboo
  closes for a moment and starts again. Nothing is downloaded or installed without your click.
- **Quit peekaboo**: while it's closed, Claude can't see your screen at all

## Remote access

Want Claude on the web, on your phone or Claude Duet to look too? Turn on **Remote access
(Claude in the cloud)** in the eye icon's menu. It's off until you turn it on, needs the
free Tailscale app, and only your own Claude account can connect (a code shown on the PC
plus an **Allow** click on the PC). Pause and hidden apps work the same as always.

Step-by-step guide: [docs/remote-setup.md](docs/remote-setup.md).

## Good to know

- If the eye icon isn't running, Claude can't take screenshots. That's on purpose.
- A hidden app is covered while its window is open. Small previews that Windows itself draws
  (Alt + Tab, or pointing at the taskbar) aren't covered.
- If a hidden window is moving, Claude gets no picture at all until it holds still.
- Some apps from the Microsoft Store (like Photos) all run under one name,
  `applicationframehost.exe`, so hiding one of them hides all of them.
- Uninstall from **Settings > Apps > Installed apps > peekaboo**. That also disconnects it
  from Claude.

## For developers

```
pip install -e ".[dev]"
python -m pytest
python -m peekaboo              # tray app
python -m peekaboo.mcp_server   # the plug-in, talks over stdin/stdout
```

GitHub Actions (`.github/workflows/build.yml`) tests everything on Windows, builds the
installer on every push. Releases publish themselves: when a push to `main` carries a
version (`__version__` in `src/peekaboo/__init__.py`) that has no release yet, the workflow
publishes `v<version>` with `peekaboo-setup.exe` and `peekaboo-setup.exe.sha256` attached.
To ship a new version, bump `__version__` and merge to `main`.

**Check for updates** reads the latest release through GitHub's public API, without a
sign-in (peekaboo carries no GitHub token), so this repository has to stay public for it
to work. The address is `UPDATE_REPO` in `src/peekaboo/updater.py`.
