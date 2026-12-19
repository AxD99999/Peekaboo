import json
import subprocess

import pytest

from peekaboo import tailscale

EXE = "/fake/tailscale"

STATUS = {"BackendState": "Running", "Self": {"DNSName": "pc.tail1234.ts.net.", "HostName": "pc"}}


def serve_config(port=8765, funnel=True, host="pc.tail1234.ts.net"):
    cfg = {
        "TCP": {"443": {"HTTPS": True}},
        "Web": {f"{host}:443": {"Handlers": {"/": {"Proxy": f"http://127.0.0.1:{port}"}}}},
    }
    if funnel:
        cfg["AllowFunnel"] = {f"{host}:443": True}
    return cfg


class FakeCLI:
    """Stands in for subprocess.run; answers by the command's arguments."""

    def __init__(self, answers):
        self.answers = answers  # {tuple(args): (code, stdout) | Exception}
        self.calls = []

    def __call__(self, cmd, **kwargs):
        assert cmd[0] == EXE
        assert kwargs.get("timeout")
        assert kwargs.get("capture_output") is True
        args = tuple(cmd[1:])
        self.calls.append(args)
        answer = self.answers.get(args, (1, b"unknown command"))
        if isinstance(answer, BaseException):
            raise answer
        code, out = answer
        if isinstance(out, (dict, list)):
            out = json.dumps(out)
        if isinstance(out, str):
            out = out.encode()
        return subprocess.CompletedProcess(cmd, code, out, b"")


@pytest.fixture
def cli(monkeypatch):
    def install(answers):
        fake = FakeCLI(answers)
        monkeypatch.setattr(tailscale, "find_tailscale", lambda: EXE)
        monkeypatch.setattr(tailscale.subprocess, "run", fake)
        return fake

    return install


def test_find_tailscale_uses_path(monkeypatch):
    monkeypatch.setattr(tailscale.shutil, "which", lambda name: "/usr/bin/tailscale")
    assert tailscale.find_tailscale() == "/usr/bin/tailscale"


def test_find_tailscale_program_files(monkeypatch, tmp_path):
    exe = tmp_path / "Tailscale" / "tailscale.exe"
    exe.parent.mkdir()
    exe.write_bytes(b"")
    monkeypatch.setattr(tailscale.shutil, "which", lambda name: None)
    monkeypatch.setattr(tailscale.sys, "platform", "win32")
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "nothing"))
    monkeypatch.setenv("ProgramW6432", str(tmp_path / "nothing"))
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path))
    assert tailscale.find_tailscale() == str(exe)


def test_missing_tailscale(monkeypatch):
    monkeypatch.setattr(tailscale, "find_tailscale", lambda: None)
    assert tailscale.dns_name() is None
    assert tailscale.funnel_url() is None
    assert tailscale.funnel_active(8765) is None
    assert tailscale.start_funnel(8765) == (False, "Tailscale isn't installed. See the remote setup guide.")
    assert tailscale.stop_funnel(8765)[0] is False


def test_dns_name_and_url(cli):
    cli({("status", "--json"): (0, STATUS)})
    assert tailscale.dns_name() == "pc.tail1234.ts.net"
    assert tailscale.funnel_url() == "https://pc.tail1234.ts.net"


def test_dns_name_bad_output(cli):
    cli({("status", "--json"): (0, "not json")})
    assert tailscale.dns_name() is None
    cli({("status", "--json"): (1, "failed to connect to local tailscaled")})
    assert tailscale.dns_name() is None
    cli({("status", "--json"): (0, {"Self": {"DNSName": ""}})})
    assert tailscale.dns_name() is None


def test_run_never_raises(cli):
    cli({("status", "--json"): OSError("boom")})
    assert tailscale.dns_name() is None
    cli({("status", "--json"): subprocess.TimeoutExpired(["x"], 10)})
    assert tailscale.dns_name() is None


def test_funnel_active(cli):
    cli({("funnel", "status", "--json"): (0, serve_config())})
    assert tailscale.funnel_active(8765) is True
    assert tailscale.funnel_active(9999) is False


def test_funnel_active_serve_only_is_not_funnel(cli):
    cli({("funnel", "status", "--json"): (0, serve_config(funnel=False))})
    assert tailscale.funnel_active(8765) is False


def test_funnel_active_other_proxy_forms(cli):
    cfg = serve_config()
    cfg["Web"]["pc.tail1234.ts.net:443"]["Handlers"]["/"]["Proxy"] = "localhost:8765"
    cli({("funnel", "status", "--json"): (0, cfg)})
    assert tailscale.funnel_active(8765) is True


def test_funnel_active_other_port_not_ours(cli):
    cfg = serve_config()
    cfg["Web"] = {"pc.tail1234.ts.net:8443": cfg["Web"]["pc.tail1234.ts.net:443"]}
    cfg["AllowFunnel"] = {"pc.tail1234.ts.net:8443": True}
    cli({("funnel", "status", "--json"): (0, cfg)})
    assert tailscale.funnel_active(8765) is False


def test_funnel_active_empty_and_unknown(cli):
    cli({("funnel", "status", "--json"): (0, "{}")})
    assert tailscale.funnel_active(8765) is False
    cli({("funnel", "status", "--json"): (0, "")})
    assert tailscale.funnel_active(8765) is False
    cli({("funnel", "status", "--json"): (1, "error")})
    assert tailscale.funnel_active(8765) is None


def test_start_funnel_ok(cli):
    fake = cli({
        ("funnel", "--bg", "8765"): (0, "Available on the internet:\nhttps://pc.tail1234.ts.net/\n"),
        ("status", "--json"): (0, STATUS),
    })
    ok, msg = tailscale.start_funnel(8765)
    assert ok is True
    assert "https://pc.tail1234.ts.net" in msg
    assert ("funnel", "--bg", "8765") in fake.calls


def test_start_funnel_needs_approval(cli):
    out = ("Funnel is not enabled on your tailnet.\nTo enable, visit:\n\n"
           "         https://login.tailscale.com/f/funnel?node=nABC123\n\n")
    cli({("funnel", "--bg", "8765"): subprocess.TimeoutExpired(["x"], 10, output=out.encode())})
    ok, msg = tailscale.start_funnel(8765)
    assert ok is False
    assert "https://login.tailscale.com/f/funnel?node=nABC123" in msg
    assert "off and on again" in msg


def test_start_funnel_approval_in_finished_output(cli):
    out = "To enable, visit:\n  https://login.tailscale.com/f/serve?node=n1\n"
    cli({("funnel", "--bg", "8765"): (1, out)})
    ok, msg = tailscale.start_funnel(8765)
    assert not ok and "https://login.tailscale.com/f/serve?node=n1" in msg


def test_start_funnel_error(cli):
    cli({("funnel", "--bg", "8765"): (1, "Tailscale is stopped.\n")})
    ok, msg = tailscale.start_funnel(8765)
    assert ok is False and "Tailscale is stopped" in msg


def test_stop_funnel_removes_our_mapping(cli):
    fake = cli({
        ("funnel", "status", "--json"): (0, serve_config()),
        ("funnel", "--https=443", "off"): (0, ""),
    })
    assert tailscale.stop_funnel(8765) == (True, "Tailscale Funnel is off.")
    assert ("funnel", "--https=443", "off") in fake.calls
    assert ("funnel", "reset") not in fake.calls


def test_stop_funnel_leaves_other_things_alone(cli):
    fake = cli({("funnel", "status", "--json"): (0, serve_config(port=3000))})
    ok, _ = tailscale.stop_funnel(8765)
    assert ok is True
    assert ("funnel", "--https=443", "off") not in fake.calls


def test_stop_funnel_error(cli):
    cli({
        ("funnel", "status", "--json"): (1, "error"),
        ("funnel", "--https=443", "off"): (1, "error: handler does not exist"),
    })
    ok, msg = tailscale.stop_funnel(8765)
    assert ok is False and "handler does not exist" in msg


def test_no_console_window_on_windows(cli, monkeypatch):
    seen = {}
    fake = cli({("status", "--json"): (0, STATUS)})

    def run(cmd, **kwargs):
        seen.update(kwargs)
        return fake(cmd, **kwargs)

    monkeypatch.setattr(tailscale.sys, "platform", "win32")
    monkeypatch.setattr(tailscale.subprocess, "run", run)
    tailscale.dns_name()
    assert seen.get("creationflags") == 0x08000000
