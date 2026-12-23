# Remote access: let Claude in the cloud look at your screen

Normally peekaboo only works with Claude apps running on this PC (the Claude desktop app
and Claude Code). **Remote access** lets Claude on the web, on your phone, and Claude Duet
look too, from anywhere.

It uses a free program called **Tailscale** to give peekaboo a private web address. Only
your own Claude account can use it: connecting needs a code shown on this PC **and** a
click on this PC.

Remote access is **off** until you turn it on.

## Set it up (once)

### Part 1: Tailscale

1. Open **https://tailscale.com/download** in your web browser and click **Download
   Tailscale for Windows**. Run the file you downloaded and click through the installer.
2. A Tailscale icon appears by the clock (it may be under the little **^** arrow).
   Click it and choose **Log in**. Sign in with Google, Microsoft or another account
   in the browser window that opens. Then click **Connect**.
3. Open **https://login.tailscale.com/admin/dns** in your browser (this is the Tailscale
   admin console, **DNS** page).
4. Scroll down to **MagicDNS**. If there's a button that says **Enable MagicDNS**, click it.
5. Scroll to **HTTPS Certificates** and click **Enable HTTPS**. Confirm if it asks.

That's all for Tailscale. Funnel (the part that makes the address reachable from the
internet) gets turned on in Part 2, step 2.

### Part 2: peekaboo

1. Right-click the **eye icon** by the clock (it may be under the little **^** arrow).
2. Click **Remote access (Claude in the cloud)** so it has a tick next to it.
   - The very first time, Tailscale may need your OK to allow **Funnel**. peekaboo then
     shows a message with a link starting with `https://login.tailscale.com/`. Open that
     link, sign in if asked, and click to approve. Then come back, click **Remote access**
     again to turn it off, and once more to turn it on.
   - When it works, the eye icon gets a small globe badge.
3. Right-click the eye icon again and click **Remote options**, then **Copy connector address**. The address is now
   copied, ready to paste. It looks like `https://your-pc.your-name.ts.net/mcp`.

### Part 3: Claude

1. Open Claude (on the web at claude.ai, or the desktop app).
2. Click **Customize** (on the left), then **Connectors**.
3. Click **Add custom connector**.
4. Type a name, for example `peekaboo`, and paste the address into the URL box
   (Ctrl + V). Leave any advanced settings as they are. Click **Add**.
5. Find peekaboo in the list of connectors and click **Connect**. A peekaboo sign-in page
   opens in your browser and asks for a code.
6. On the PC, right-click the eye icon and click **Remote options**, then **Connect Claude…**. A small window shows
   a 6-digit code. It works for 5 minutes.
7. Type that code into the sign-in page and click the button to continue.
8. A peekaboo window pops up **on the PC** asking if Claude may connect. Click **Allow**.
9. The browser goes back to Claude, and peekaboo shows as connected.

### Part 4: Try it

1. Start a new chat in Claude (or in Claude Duet) and ask: **"What's on my screen right now?"**
2. The first time, Claude may ask permission to use **Look at screen**. Allow it.
3. The eye icon blinks red and a small Windows notification says Claude looked at your
   screen remotely. Don't want that message each time? Remove the
   tick from **Notify me when Claude looks remotely** in **Settings…** (see Safety below).

## Safety

- **Off by default.** Remote access only runs while **Remote access (Claude in the
  cloud)** has a tick in the eye icon's menu. When it's off, there's nothing to reach.
- **Pause stops remote looks too.** Press **Ctrl + Alt + P** (or click the eye icon) and
  neither local nor remote Claude can see your screen.
- **Hidden apps stay blacked out** for remote looks, exactly like local ones.
- **Only when you're around.** No remote looks while the PC is locked, or when the
  keyboard and mouse haven't been used for 10 minutes. You can change the minutes, or allow
  looks while you're away, in **Settings…**. A locked PC is never shown. Claude gets a short message saying
  why instead.
- **You always know.** Each remote look makes the eye icon blink red, and **Recent looks…**
  in the menu lists the recent ones (they're also in `peekaboo.log`). A Windows
  notification pops up on each look too, unless you remove the tick from **Notify me when
  Claude looks remotely** in **Settings…**. That tick is on for a new install, and peekaboo remembers
  your choice. Turning it off only stops the pop-up: the blink and the record stay.
- **Throw everyone out.** **Disconnect all remote Claude sessions** under **Remote options** signs out
  every connected Claude at once. To use it again, click **Connect** in Claude and enter a
  new code.
- **Turn it off when you don't need it.** Click **Remote access (Claude in the cloud)**
  again to remove the tick.
- Anyone who finds the address still can't get in: they'd need the code from your PC
  screen **and** your click on **Allow**.

## If it doesn't work

- **"Tailscale isn't installed"**: do Part 1 again, then turn remote access off and on.
- **The link to approve Funnel keeps coming back**: open the link, approve it, wait a
  minute, then turn remote access off and on. You can also open
  **https://login.tailscale.com/admin/acls**, find the **Funnel** section and click
  **Add Funnel to policy**.
- **Claude says it can't connect**: check the Tailscale icon by the clock says
  **Connected**, and that remote access has a tick in peekaboo's menu.
- **The code doesn't work**: it only lasts 5 minutes and can only be used once. Click
  **Connect Claude…** for a new one.
- **Claude says the screen can't be seen right now**: peekaboo may be paused, the PC may
  be locked, or it hasn't been used for 10 minutes. Move the mouse and try again.
- **Still stuck**: right-click the eye icon, click **Settings…**, then **Open peekaboo folder**, and look at
  `peekaboo.log`.
