"""The little of the ``tailscale`` command line that putting the call list on a
phone needs: is it ready, and ``tailscale serve`` on port 443 for one local
port. Only ever ``serve``, which stays inside the tailnet.

Every command is an argument list with no shell and a time limit, and what it
prints is treated as untrusted: the host name must be a ``*.ts.net`` name, and
nothing is echoed except a Tailscale admin link of the expected shape.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

HTTPS_PORT = "443"
TIMEOUT = 30
MAC_APP = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
# machine.tailnet.ts.net: at least those two names in front of ts.net.
_HOST_RE = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.){2,}ts\.net")
_ADMIN_LINK_RE = re.compile(r"https://login\.tailscale\.com/[A-Za-z0-9/_?=&.-]+")
DNS_PAGE = "https://login.tailscale.com/admin/dns"


class Stop(Exception):
    """Why the phone link can't be set up, with the one thing to do next."""


class Unreadable(Stop):
    """What Tailscale is serving couldn't be read, so it isn't known."""


def run(args: list[str]) -> subprocess.CompletedProcess:
    # The two commands that clean up run in a session of their own, so a Ctrl+C
    # at the terminal doesn't reach them.
    return subprocess.run(args, shell=False, stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=TIMEOUT,
                          start_new_session=args[1:] in (STATUS_COMMAND, OFF_COMMAND))


def find() -> str:
    path = shutil.which("tailscale") or (MAC_APP if Path(MAC_APP).is_file() else None)
    if not path:
        raise Stop("Tailscale is not installed. Install it from https://tailscale.com/download, "
                   "sign in, then run this again.")
    return path


def valid_host(name) -> str | None:
    """A Tailscale machine name as it arrives in a Host header, or None."""
    if not isinstance(name, str):
        return None
    name = name.removesuffix(".").lower()
    return name if len(name) <= 253 and name.isascii() and _HOST_RE.fullmatch(name) else None


def _json(runner, args: list[str]):
    """The command's JSON output; ValueError if it gave none."""
    try:
        done = runner(args)
    except (OSError, subprocess.SubprocessError) as e:
        raise ValueError("the command did not finish") from e
    if not done.stdout.strip():
        raise ValueError("no output")
    return json.loads(done.stdout)


def host_name(exe: str, runner=run) -> str:
    """This computer's https name, once Tailscale is signed in and HTTPS is on."""
    try:
        status = _json(runner, [exe, "status", "--json"])
        state = status["BackendState"]
    except (ValueError, KeyError, TypeError):
        raise Stop("Tailscale isn't answering. Start Tailscale, then run this again.") from None
    if state == "NeedsLogin":
        raise Stop("Tailscale is not signed in. Run 'tailscale up' (on Linux: 'sudo tailscale up'), "
                   "then run this again.")
    if state == "NeedsMachineAuth":
        raise Stop("This computer is waiting for approval. Approve it at "
                   "https://login.tailscale.com/admin/machines, then run this again.")
    if state != "Running":
        raise Stop("Tailscale is not connected. Run 'tailscale up' (on Linux: 'sudo tailscale up'), "
                   "then run this again.")
    me = status.get("Self")
    host = valid_host(me.get("DNSName") if isinstance(me, dict) else None)
    if not host:
        raise Stop(f"This computer has no Tailscale name. Turn on MagicDNS at {DNS_PAGE}, then run this again.")
    domains = status.get("CertDomains")
    if not isinstance(domains, list) or host not in [valid_host(d) for d in domains]:
        raise Stop(f"HTTPS certificates are not enabled. Open {DNS_PAGE}, choose Enable HTTPS, "
                   "then run this again.")
    return host


def serving(exe: str, host: str, port: int, runner=run) -> bool:
    """True if port 443 already serves exactly this app, False if it is free.
    Anything else on it raises Stop: it is never overwritten."""
    unreadable = Unreadable("Couldn't read what Tailscale is serving now, so nothing was changed. "
                      "Run 'tailscale serve status' to see why.")
    try:
        config = _json(runner, [exe, *STATUS_COMMAND]) or {}
        # A serve left running in another terminal is listed under Foreground.
        configs = [config, *(config.get("Foreground") or {}).values()]
        used = []
        for c in configs:
            web = {k: v for k, v in (c.get("Web") or {}).items() if k.endswith(f":{HTTPS_PORT}")}
            tcp = (c.get("TCP") or {}).get(HTTPS_PORT)
            public = any(on for k, on in (c.get("AllowFunnel") or {}).items() if k.endswith(f":{HTTPS_PORT}"))
            if public:
                raise Stop("Port 443 on this computer is open to the public with Tailscale Funnel. "
                           "Nothing was changed. Turn Funnel off for it, then run this again.")
            if web or tcp:
                used.append((c is config, tcp, web))
    except (ValueError, AttributeError, TypeError):
        raise unreadable from None
    if not used:
        return False
    ours = (True, {"HTTPS": True},
            {f"{host}:{HTTPS_PORT}": {"Handlers": {"/": {"Proxy": f"http://127.0.0.1:{port}"}}}})
    if used == [ours]:
        return True
    raise Stop("Tailscale is already serving something else on port 443, so nothing was changed. "
               f"If you don't need it, run 'tailscale serve --https={HTTPS_PORT} off', then run this again.")


def on_command(port: int) -> list[str]:
    return ["serve", "--bg", f"--https={HTTPS_PORT}", f"http://127.0.0.1:{port}"]


STATUS_COMMAND = ["serve", "status", "--json"]
OFF_COMMAND = ["serve", f"--https={HTTPS_PORT}", "off"]


def turn_on(exe: str, host: str, port: int, runner=run) -> None:
    """Run serve, then read the settings back: the command can exit cleanly
    having only printed how to enable Serve."""
    try:
        done = runner([exe, *on_command(port)])
        said = f"{done.stdout}\n{done.stderr}"
    except subprocess.TimeoutExpired as e:      # it waits for Serve to be enabled
        said = "\n".join(s.decode("utf-8", "replace") if isinstance(s, bytes) else s or ""
                         for s in (e.stdout, e.stderr))
    except OSError:
        raise Stop("Couldn't run tailscale, so nothing was changed.") from None
    try:
        if serving(exe, host, port, runner):
            return
    except Unreadable:      # the command did run, so don't say nothing changed
        raise Unreadable("Couldn't read back what Tailscale is serving, so serve may be on. "
                         "Run 'tailscale serve status' to see why.") from None
    if "denied" in said.lower():
        raise Stop("Tailscale didn't allow this user to change what is served. Run once: "
                   "'sudo tailscale set --operator=$USER', then run this again.")
    link = _ADMIN_LINK_RE.search(said)
    raise Stop(f"Serve is not enabled. Open {link.group(0) if link else DNS_PAGE}, enable it, "
               "then run this again.")


def turn_off(exe: str, host: str, port: int, runner=run) -> bool | None:
    """Turn serve off, only if port 443 still serves exactly this app. None if
    nothing was served, so there was nothing to do; False if it couldn't."""
    try:
        if not serving(exe, host, port, runner):
            return None
        return runner([exe, *OFF_COMMAND]).returncode == 0
    except (Stop, OSError, subprocess.SubprocessError):
        return False
