# peekaboo remote: how the code fits together

This file is for building: which module does
what, and the exact functions the modules use from each other.

Everything new runs **inside the tray app** (`peekaboo.exe`). The local plug-in
(`peekaboo-mcp.exe`, stdio, for the Claude desktop app and Claude Code) is unchanged.

```
tray.py ──starts/stops──> remote_server.RemoteServer (uvicorn thread, 127.0.0.1:<port>)
   │                         ├─ remote_auth.PeekabooAuth   (OAuth server, pairing code, /pair page)
   │                         ├─ remote_guard               (may this remote look happen?)
   │                         └─ mcp_server.build_response  (same screenshot code as local)
   └──> tailscale.py (find the Funnel address, turn Funnel on)
```

## settings.py (done)

New keys, all cleaned in `_clean`:

| key | default | meaning |
| - | - | - |
| `remote_enabled` | `False` | remote access on; remembered across restarts |
| `remote_port` | `8765` | local web server port (1024..65535) |
| `remote_public_url` | `""` | typed public address; empty means ask Tailscale |
| `remote_idle_minutes` | `10` | remote looks only if keyboard/mouse used this recently |
| `remote_when_away` | `False` | skip the idle check (a locked PC, or one we can't tell about, is still refused) |
| `remote_max_looks_per_minute` | `10` | rate limit |

`mcp_server.build_response(monitor, take=None, record=True, area=None, window="")` — pass
`record=False` for remote looks so the local amber blink isn't triggered.

## remote_guard.py (+ winapi additions)

```python
ANTHROPIC_NETWORKS = ["160.79.104.0/21"]

def client_ip_from_headers(headers: Mapping[str, str]) -> str | None
    # Last address in X-Forwarded-For (Tailscale Funnel overwrites it with the visitor's), else None.
def ip_allowed(ip: str | None) -> bool
    # True only if ip is inside ANTHROPIC_NETWORKS. Missing address (None) is refused.
def check_remote_look(client_ip: str | None, now: float | None = None) -> str | None
    # None = allowed. Otherwise a short message for Claude explaining why not, in this order:
    # remote off, paused, tray not running, PC locked, PC idle > remote_idle_minutes,
    # address not Anthropic's, rate limit (remote_max_looks_per_minute in the last 60 s).
def record_remote_look(monitors: int, client: str = "Claude") -> None
    # Append {"time", "monitors", "client"} to remote_looks.json (keep last 50).
def recent_remote_looks(limit: int = 20) -> list[dict]   # newest first
def last_remote_look_time() -> float                      # 0.0 if none
```

`winapi.py` gains `seconds_since_last_input() -> float | None` (GetLastInputInfo) and
`is_workstation_locked() -> bool | None` (None = can't tell; off Windows both return None,
and the guard treats None as "fine").

## remote_auth.py

```python
CLAUDE_CALLBACK = "https://claude.ai/api/mcp/auth_callback"
AskAllow = Callable[[str], bool]   # blocking; shows the Allow window on the PC; True = Allow

class PairingCodes:
    def new_code(self) -> str      # 6 digits, valid 5 minutes, replaces the previous one
    def check(self, code: str) -> bool  # single use; 3 wrong tries kill one sign-in request,
                                         # 10 in total cancel the code
    def active(self) -> bool

class PeekabooAuth:
    def __init__(self, ask_allow: AskAllow, store_path: Path | None = None)
    pairing: PairingCodes
    provider            # mcp.server.auth.provider.OAuthAuthorizationServerProvider
    def routes(self) -> list[starlette Route]   # the /pair page and anything else extra
    def disconnect_all(self) -> int             # drops every client token, returns count
    def connected_clients(self) -> list[str]
```

Tokens are stored hashed (SHA-256) in `%LOCALAPPDATA%\peekaboo\remote_auth.json`.
Access tokens last 1 hour, refresh tokens rotate on every use. Only the redirect URI
`CLAUDE_CALLBACK` is accepted (plus `http://localhost`/`127.0.0.1` ones, for tests only if
the code needs them — prefer not). PKCE S256 required. Clients can register by DCR, and by
CIMD (client_id is an https URL whose JSON document is fetched and checked).

## remote_server.py

```python
DEFAULT_PORT = 8765

class RemoteServer:
    def __init__(self, ask_allow: AskAllow, on_remote_look: Callable[[int], None] | None = None,
                 port: int | None = None, public_url: str | None = None,
                 auth_store: Path | None = None)
    def start(self) -> None          # non-blocking; serves on 127.0.0.1:port in a thread
    def stop(self) -> None
    running: bool                    # property
    local_url: str                   # "http://127.0.0.1:8765"
    public_url: str                  # "https://pc.tailnet.ts.net" or "" if unknown
    connector_url: str               # public_url + "/mcp" (what you paste into Claude)
    def new_pairing_code(self) -> str
    def disconnect_all(self) -> int
    def connected_clients(self) -> list[str]
```

MCP endpoint `/mcp`, Streamable HTTP, `stateless_http=True`, `json_response=True`, one tool
`look_at_screen` (same arguments as local: `monitor`, `area`, `window`). The tool asks `remote_guard.check_remote_look`
first, then `build_response(monitor, record=False)`; when pictures came back it calls
`remote_guard.record_remote_look` and `on_remote_look(number_of_monitors)`.

## tailscale.py

```python
def find_tailscale() -> str | None          # path to tailscale.exe, or None
def dns_name() -> str | None                 # "pc.tail1234.ts.net" from `tailscale status --json`
def funnel_url() -> str | None               # "https://" + dns_name()
def funnel_active(port: int) -> bool | None  # from `tailscale funnel status --json`; None = can't tell
def start_funnel(port: int) -> tuple[bool, str]   # `tailscale funnel --bg <port>`; message for the person
def stop_funnel(port: int) -> tuple[bool, str]
```

## Tray (tray.py, icons.py, dialogs.py)

- Menu: **Remote access** (separate from pause), and under **Remote options**: **Connect
  Claude…** (shows the pairing code), **Copy connector address**, **Disconnect all remote
  Claude sessions**, **Remote setup guide**.
- Icon: badge (small globe) while remote is on; red blink for a remote look (amber stays
  for local looks); Windows notification "Claude looked at your screen remotely."
- `dialogs.ask_allow(client_name: str, timeout: float = 120) -> bool`,
  `dialogs.show_pairing_code(code: str, minutes: int = 5) -> None`,
  `dialogs.show_looks(looks: list[dict]) -> None`.
