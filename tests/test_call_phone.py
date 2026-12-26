"""The call list on a phone, over Tailscale: who gets in on which name, what
is run on this computer, and two people saving at once. Tailscale is never
run here: a fake answers for it."""

import asyncio
import json
import signal
import socket
import subprocess
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from sellbird import call_app, local_leads, tailscale
from sellbird import dashboard_auth as auth
from sellbird.state import StateManager

run = asyncio.run
HOST = "demo-machine.example-tailnet.ts.net"
LOCAL = "http://127.0.0.1:3636"
PHONE = f"https://{HOST}"
HEAD = "name,type,area,website,phone,email,source,reason\n"


# ── The guard ──


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(call_app, "live_do_not_contact", lambda config: [])
    state = StateManager(str(tmp_path / "sellbird.db"))
    run(state.init_db())
    rows, _ = local_leads.read_rows(
        HEAD + "Acme,manufacturer,Springfield,,9876543210,info@acme.example,https://listing.example/1,why", "91")
    run(local_leads.add(state, rows, []))
    config = SimpleNamespace(persona=SimpleNamespace(company="Cog Works"),
                             icp=SimpleNamespace(industries=["manufacturer"], geography=["Springfield, IL, USA"]))
    local = auth.TokenStore(tmp_path / "token")
    phone = auth.FreshTokenStore(tmp_path / "phone-token")
    phone.create()

    def build(remote=True):
        app = call_app.create_app(state=state, load_config=lambda: config, drafts_file=tmp_path / "none.csv",
                                  tokens=local, remote=auth.RemoteAccess(HOST, phone) if remote else None)
        return TestClient(app, base_url=LOCAL)

    return SimpleNamespace(state=state, build=build, local=local, phone=phone)


def get(client, host, token, path="/api/leads", **headers):
    headers = {"host": host, **{k.replace("_", "-"): v for k, v in headers.items()}}
    if token:
        headers["authorization"] = f"Bearer {token}"
    return client.get(path, headers=headers)


def test_each_token_works_only_under_its_own_name(setup):
    client = setup.build()
    local, phone = setup.local.get(), setup.phone.get()
    assert local != phone
    assert get(client, "127.0.0.1:3636", local).status_code == 200
    assert get(client, HOST, phone).status_code == 200
    assert get(client, HOST.upper(), phone).status_code == 200
    assert get(client, HOST, local).status_code == 401           # swapped
    assert get(client, "127.0.0.1:3636", phone).status_code == 401
    assert get(client, HOST, None).status_code == 401
    assert get(client, HOST, None, path="/").status_code == 200   # the shell, no data


@pytest.mark.parametrize("host", [
    "other-machine.example-tailnet.ts.net", f"{HOST}.", f"{HOST}:443", f"{HOST}:8443",
    f"{HOST}.attacker.example", f"x.{HOST}", "attacker.example", "192.0.2.7:3636", "100.64.0.1"])
def test_any_other_name_is_still_refused(setup, host):
    client = setup.build()
    for token in (setup.local.get(), setup.phone.get()):
        assert get(client, host, token).status_code == 400
    assert get(client, host, None, path="/").status_code == 400


@pytest.mark.parametrize("headers,status", [
    ({"origin": PHONE, "sec_fetch_site": "same-origin"}, 200),
    ({"origin": PHONE.upper()}, 200),
    ({"origin": f"http://{HOST}"}, 403),
    ({"origin": LOCAL}, 403),
    ({"origin": "https://attacker.example"}, 403),
    ({"origin": f"{PHONE}:8443"}, 403),
    ({"origin": "null"}, 403),
    ({"sec_fetch_site": "cross-site"}, 403),
    ({"sec_fetch_site": "same-site"}, 403),
])
def test_the_phone_follows_the_same_browser_rules_over_https(setup, headers, status):
    assert get(setup.build(), HOST, setup.phone.get(), **headers).status_code == status


def test_an_https_origin_is_not_accepted_on_this_computers_name(setup):
    client = setup.build()
    token = setup.local.get()
    assert get(client, "127.0.0.1:3636", token, origin="https://127.0.0.1:3636").status_code == 403
    assert get(client, "127.0.0.1:3636", token, origin=PHONE).status_code == 403


@pytest.mark.parametrize("path", ["/", "/static/app.js", "/api/leads"])
def test_nothing_from_the_public_internet_gets_in(setup, path):
    client = setup.build()
    for host, token in ((HOST, setup.phone.get()), ("127.0.0.1:3636", setup.local.get())):
        assert get(client, host, token, path=path, tailscale_funnel_request="?1").status_code == 403


@pytest.mark.parametrize("header", ["x_forwarded_for", "x_forwarded_host"])
def test_a_proxied_request_cannot_claim_to_be_this_computer(setup, header):
    client = setup.build()
    assert get(client, "127.0.0.1:3636", setup.local.get(), **{header: HOST}).status_code == 400
    assert get(client, HOST, setup.phone.get(), **{header: HOST}).status_code == 200


def test_without_the_setting_nothing_has_changed(setup):
    client = setup.build(remote=False)
    local = setup.local.get()
    for token in (local, setup.phone.get()):
        assert get(client, HOST, token).status_code == 400
    assert get(client, "127.0.0.1:3636", setup.phone.get()).status_code == 401
    # Headers that mean something only with the setting are still ignored.
    assert get(client, "127.0.0.1:3636", local, x_forwarded_for="192.0.2.7",
               tailscale_funnel_request="?1").status_code == 200
    assert get(client, "127.0.0.1:3636", local, origin="https://127.0.0.1:3636").status_code == 403


def test_the_dashboard_never_passes_the_setting():
    from sellbird import dashboard
    guards = [m for m in dashboard.app.user_middleware if m.cls is auth.DashboardGuard]
    assert guards and all("remote" not in m.kwargs for m in guards)


def test_a_replaced_token_locks_the_old_one_out_of_a_running_app(setup):
    client = setup.build()
    old, local = setup.phone.get(), setup.local.get()
    assert get(client, HOST, old).status_code == 200
    new = auth.replace_token(setup.phone.path)
    assert new != old and setup.phone.path.stat().st_mode & 0o777 == 0o600
    assert get(client, HOST, old).status_code == 401
    assert get(client, HOST, new).status_code == 200
    assert get(client, "127.0.0.1:3636", local).status_code == 200
    setup.phone.path.unlink()                      # gone: locked, not recreated
    assert get(client, HOST, new).status_code == 503 and not setup.phone.path.exists()


def test_a_phone_token_copied_from_this_computer_is_refused(setup):
    client = setup.build()
    setup.phone.path.write_text(setup.local.get())
    assert get(client, HOST, setup.local.get()).status_code == 503


# ── Two people at once ──


def lead(client, token):
    return get(client, HOST, token).json()["leads"][0]


def save(client, token, company, **body):
    return client.post(f"/api/leads/{company}", json=body,
                       headers={"host": HOST, "origin": PHONE, "authorization": f"Bearer {token}"})


def seen(row):
    return {k: row[k] for k in ("status", "notes", "follow_up_at")}


def test_a_save_over_someone_elses_is_refused_until_it_is_made_knowingly(setup):
    client, token = setup.build(), setup.phone.get()
    first = lead(client, token)
    assert save(client, token, first["id"], status="call back", notes="mine", seen=seen(first)).status_code == 200
    reply = save(client, token, first["id"], status="interested", notes="theirs", seen=seen(first))
    assert reply.status_code == 409
    current = reply.json()["current"]
    assert current == {"status": "call back", "notes": "mine", "follow_up_at": None}
    assert lead(client, token)["notes"] == "mine"                 # nothing was written
    assert save(client, token, first["id"], status="interested", notes="theirs", seen=current).status_code == 200
    assert lead(client, token)["notes"] == "theirs"


def test_older_callers_and_repeats_still_save(setup):
    client, token = setup.build(), setup.phone.get()
    first = lead(client, token)
    save(client, token, first["id"], status="call back", notes="a")
    assert save(client, token, first["id"], status="no answer", notes="b").status_code == 200    # no "seen"
    # The same result again, say after a reply that never arrived, is not a clash.
    assert save(client, token, first["id"], status="no answer", notes="b", seen=seen(first)).status_code == 200
    assert save(client, token, first["id"], status="interested", notes="b", seen="x").status_code == 422


def test_removing_a_follow_up_does_not_remove_one_someone_moved(setup):
    client, token = setup.build(), setup.phone.get()
    first = lead(client, token)
    save(client, token, first["id"], status="call back", notes="", follow_up_at="2099-03-02T04:30:00+00:00")
    old = lead(client, token)
    save(client, token, first["id"], follow_up_at="2099-03-09T04:30:00+00:00")
    stale = {"status": old["status"], "follow_up_at": old["follow_up_at"]}
    assert save(client, token, first["id"], follow_up_at=None, seen=stale).status_code == 409
    assert lead(client, token)["follow_up_at"] == "2099-03-09T04:30:00+00:00"


def test_do_not_contact_stays_however_it_is_saved_over(setup):
    client, token = setup.build(), setup.phone.get()
    first = lead(client, token)
    save(client, token, first["id"], status="do not contact", notes="")
    reply = save(client, token, first["id"], status="interested", notes="n", seen=seen(first))
    assert reply.status_code == 409
    current = reply.json()["current"]
    assert save(client, token, first["id"], status="interested", notes="n", seen=current).status_code == 200
    assert run(setup.state.get_calls())[first["id"]]["status"] == "do not contact"


# ── Tailscale ──


OURS = {"TCP": {"443": {"HTTPS": True}},
        "Web": {f"{HOST}:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:3636"}}}}}


class Fake:
    """Stands in for the tailscale program."""

    def __init__(self, state="Running", name=f"{HOST}.", domains=(HOST,), config=None, on="works"):
        self.status = {"BackendState": state, "Self": {"DNSName": name},
                       "CertDomains": None if domains is None else list(domains)}
        self.config, self.on, self.calls = config or {}, on, []

    def __call__(self, args):
        command = args[1:]
        self.calls.append(command)
        out = ""
        if command == ["status", "--json"]:
            out = json.dumps(self.status)
        elif command == ["serve", "status", "--json"]:
            out = json.dumps(self.config)
        elif command == tailscale.on_command(3636):
            if self.on == "works":
                self.config = json.loads(json.dumps(OURS))
            elif self.on == "waits":
                raise subprocess.TimeoutExpired(args, 30, output=b"visit https://login.tailscale.com/f/serve?node=abc\n")
            elif self.on == "denied":
                return subprocess.CompletedProcess(args, 1, "", "Access denied: serve config denied")
            else:
                out = "Serve is not enabled on your tailnet. https://login.tailscale.com/f/serve?node=abc"
        elif command == tailscale.OFF_COMMAND:
            self.config = {}
        return subprocess.CompletedProcess(args, 0, out, "")

    def changes(self):
        return [c for c in self.calls if c[0] == "serve" and c[1] != "status"]


@pytest.mark.parametrize("name", [
    HOST, f"{HOST}.", HOST.upper()])
def test_a_tailnet_name_is_accepted(name):
    assert tailscale.valid_host(name) == HOST


@pytest.mark.parametrize("name", [
    "", None, 5, "ts.net", "example-tailnet.ts.net", "demo.example.com", f"{HOST}.attacker.example",
    f"{HOST}/#x", f"{HOST}:443", f"a b.{HOST}", f"{HOST}\nx", f"-a.{HOST}", "démo.example-tailnet.ts.net",
    "demo..example-tailnet.ts.net", "a" * 64 + ".example-tailnet.ts.net", f"user@{HOST}"])
def test_anything_else_is_not_a_host_name(name):
    assert tailscale.valid_host(name) is None


@pytest.mark.parametrize("fake,says", [
    (Fake(state="NeedsLogin"), "not signed in"),
    (Fake(state="Stopped"), "not connected"),
    (Fake(state="NeedsMachineAuth"), "waiting for approval"),
    (Fake(name=""), "MagicDNS"),
    (Fake(name="evil.example.com."), "MagicDNS"),
    (Fake(domains=None), "HTTPS certificates are not enabled"),
    (Fake(domains=["other.example-tailnet.ts.net"]), "HTTPS certificates are not enabled"),
    (lambda args: subprocess.CompletedProcess(args, 1, "", "no daemon"), "isn't answering"),
    (lambda args: subprocess.CompletedProcess(args, 0, "[]", ""), "isn't answering"),
])
def test_each_state_stops_with_one_next_step(fake, says):
    with pytest.raises(tailscale.Stop, match=says):
        tailscale.host_name("tailscale", fake)


def test_not_installed(monkeypatch, tmp_path):
    monkeypatch.setattr(tailscale.shutil, "which", lambda name: None)
    monkeypatch.setattr(tailscale, "MAC_APP", str(tmp_path / "missing"))
    with pytest.raises(tailscale.Stop, match="not installed"):
        tailscale.find()


def test_commands_are_argument_lists_with_a_time_limit(monkeypatch):
    calls = []
    monkeypatch.setattr(tailscale.subprocess, "run", lambda *a, **k: calls.append((a, k)))
    tailscale.run(["tailscale", "status"])
    (args, options), = calls
    assert args == (["tailscale", "status"],)
    assert options["shell"] is False and options["timeout"] and options["stdin"] == subprocess.DEVNULL


@pytest.mark.parametrize("config", [None, {}])
def test_a_free_port_443(config):
    fake = Fake()
    fake.config = config
    assert tailscale.serving("tailscale", HOST, 3636, fake) is False


def test_another_port_being_served_is_left_alone():
    other = {"TCP": {"8443": {"HTTPS": True}},
             "Web": {f"{HOST}:8443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:9000"}}}}}
    assert tailscale.serving("tailscale", HOST, 3636, Fake(config=other)) is False


@pytest.mark.parametrize("config", [
    {"TCP": {"443": {"HTTPS": True}},
     "Web": {f"{HOST}:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8080"}}}}},
    {"TCP": {"443": {"HTTPS": True}},
     "Web": {f"{HOST}:443": {"Handlers": {**OURS["Web"][f"{HOST}:443"]["Handlers"], "/blog": {"Path": "/srv"}}}}},
    {"TCP": {"443": {"TCPForward": "127.0.0.1:22"}}},
    {"Foreground": {"session": OURS}},
    {**OURS, "AllowFunnel": {f"{HOST}:443": True}},
    "not a config",
])
def test_an_existing_serve_setting_is_never_overwritten(config):
    fake = Fake(config=config)
    with pytest.raises(tailscale.Stop):
        tailscale.serving("tailscale", HOST, 3636, fake)
    assert tailscale.turn_off("tailscale", HOST, 3636, fake) is False
    assert fake.changes() == []


@pytest.mark.parametrize("on,says", [
    ("waits", "https://login.tailscale.com/f/serve"), ("prints", "https://login.tailscale.com/f/serve"),
    ("denied", "set --operator")])
def test_serve_that_did_not_take_says_what_to_do(on, says):
    with pytest.raises(tailscale.Stop, match=says):
        tailscale.turn_on("tailscale", HOST, 3636, Fake(on=on))


# ── The command ──


@pytest.fixture
def phone(tmp_path, monkeypatch):
    """`calls open --phone` with its token files and port in a temporary place."""
    local, tokens = auth.TokenStore(tmp_path / "token"), auth.FreshTokenStore(tmp_path / "phone-token")
    monkeypatch.setattr(call_app, "_tokens", lambda: local)
    monkeypatch.setattr(call_app, "_phone_tokens", lambda: tokens)
    monkeypatch.setattr(tailscale, "find", lambda: "tailscale")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    monkeypatch.setattr(tailscale, "on_command", lambda p: ["serve", "on"])
    served = []

    class Tailscale(Fake):
        def __call__(self, args):
            if args[1:] == ["serve", "on"]:
                self.calls.append(args[1:])
                self.config = json.loads(json.dumps(OURS).replace("3636", str(port)))
                return subprocess.CompletedProcess(args, 0, "", "")
            return super().__call__(args)

    async def serving(port, remote, sock):
        served.append((port, remote.host, sock.getsockname()))

    def go(fake, answer=True, serve=serving):
        return call_app.open_phone(port, runner=fake, ask=lambda q: answer, serving=serve)

    return SimpleNamespace(go=go, fake=Tailscale, served=served, port=port, tokens=tokens, local=local)


def test_open_turns_serve_on_after_a_yes_and_off_on_the_way_out(phone, capsys):
    fake = phone.fake()
    assert phone.go(fake) == 0
    assert phone.served == [(phone.port, HOST, ("127.0.0.1", phone.port))]
    assert fake.changes() == [["serve", "on"], tailscale.OFF_COMMAND]
    out = capsys.readouterr().out
    assert f"{PHONE}/#token={phone.tokens.get()}" in out and "like a password" in out
    assert f"http://127.0.0.1:{phone.port}/#token={phone.local.get()}" in out
    assert phone.tokens.get() not in json.dumps(fake.calls) and phone.local.get() not in json.dumps(fake.calls)


def test_ctrl_c_and_a_crash_turn_serve_off_too(phone):
    for error in (KeyboardInterrupt, RuntimeError):
        async def stop(*args):
            raise error

        fake = phone.fake()
        if error is RuntimeError:
            with pytest.raises(RuntimeError):
                phone.go(fake, serve=stop)
        else:
            assert phone.go(fake, serve=stop) == 0
        assert fake.changes()[-1] == tailscale.OFF_COMMAND


def test_a_serve_that_fails_to_start_runs_no_app_and_says_so(phone, capsys):
    fake = Fake(on="prints")
    assert phone.go(fake) == 2
    out = capsys.readouterr().out
    assert "Serve is not enabled" in out and "off again" not in out and "/#token=" not in out
    assert phone.served == [] and tailscale.OFF_COMMAND not in fake.changes()


def test_no_means_nothing_is_run(phone):
    fake = phone.fake()
    assert phone.go(fake, answer=False) == 1
    assert fake.changes() == [] and phone.served == []


def test_nobody_to_ask_means_no(monkeypatch):
    monkeypatch.setattr(call_app.sys, "stdin", SimpleNamespace(isatty=lambda: False))
    assert call_app._yes("Run it?") is False


def test_a_serve_that_was_already_on_stays_on(phone):
    fake = phone.fake(config=json.loads(json.dumps(OURS).replace("3636", str(phone.port))))
    assert phone.go(fake, answer=False) == 0                     # nothing to ask
    assert fake.changes() == [] and phone.served


def test_a_taken_port_is_never_put_on_the_tailnet(phone):
    fake = phone.fake()
    with socket.socket() as other:
        other.bind(("127.0.0.1", phone.port))
        other.listen()
        assert phone.go(fake) == 2
    assert fake.changes() == [] and phone.served == []


def test_the_dashboards_port_is_refused(phone):
    assert call_app.open_phone(5555, runner=phone.fake()) == 2


def test_reset_replaces_the_link_and_says_so_first(phone, capsys):
    old = phone.tokens.create()
    assert call_app.reset_phone(runner=phone.fake()) == 0
    new = phone.tokens.get()
    out = capsys.readouterr().out
    assert new != old and old not in out
    assert out.index("stops working") < out.index(f"{PHONE}/#token={new}")


# ── Stopping ──


SIGNALS = [n for n in ("SIGINT", "SIGTERM", "SIGHUP") if hasattr(signal, n)]


def handlers():
    return {n: signal.getsignal(getattr(signal, n)) for n in SIGNALS}


@pytest.fixture
def default_signals():
    """Python's own handlers, even when pytest was started with some ignored."""
    before = handlers()
    for name in SIGNALS:
        signal.signal(getattr(signal, name), signal.default_int_handler if name == "SIGINT" else signal.SIG_DFL)
    yield handlers()
    for name, handler in before.items():
        signal.signal(getattr(signal, name), handler)


@pytest.mark.parametrize("off_works", [True, False])
@pytest.mark.parametrize("name", SIGNALS)
def test_a_second_signal_does_not_cut_the_cleanup_short(phone, capsys, default_signals, name, off_works):
    class Interrupted(phone.fake):
        def __call__(self, args):
            if args[1:] == tailscale.OFF_COMMAND:
                signal.raise_signal(getattr(signal, name))
                if not off_works:
                    return subprocess.CompletedProcess(args, 1, "", "")
            return super().__call__(args)

    fake = Interrupted()
    try:
        assert phone.go(fake) == 0
    except (KeyboardInterrupt, SystemExit):
        pytest.fail(f"{name} stopped the cleanup")
    out = capsys.readouterr().out
    assert ("off again" if off_works else "tailscale serve --https=443 off") in out
    assert handlers() == default_signals


def test_the_cleanup_commands_get_a_session_of_their_own(monkeypatch):
    calls = []
    monkeypatch.setattr(tailscale.subprocess, "run", lambda args, **options: calls.append(options))
    for command in (["serve", "status", "--json"], tailscale.OFF_COMMAND):
        tailscale.run(["tailscale", *command])
    assert [(o.get("start_new_session"), o["timeout"]) for o in calls] == [(True, tailscale.TIMEOUT)] * 2


def unreadable_after_on(base, times):
    """A Tailscale whose settings can't be read ``times`` times once serve is on."""
    class Blind(base):
        left = times

        def __call__(self, args):
            if args[1:] == ["serve", "status", "--json"] and ["serve", "on"] in self.calls and self.left:
                self.left -= 1
                return subprocess.CompletedProcess(args, 1, "", "")
            return super().__call__(args)

    return Blind()


def test_serve_that_cannot_be_read_back_is_not_called_unchanged(phone, capsys):
    fake = unreadable_after_on(phone.fake, times=99)
    assert phone.go(fake) == 2
    out = capsys.readouterr().out
    assert "tailscale serve --https=443 off" in out and "nothing was changed" not in out.lower()
    assert phone.served == [] and fake.changes() == [["serve", "on"]]    # not blindly off


def test_serve_that_could_not_be_read_back_is_still_undone(phone, capsys):
    fake = unreadable_after_on(phone.fake, times=1)
    assert phone.go(fake) == 2
    assert fake.changes() == [["serve", "on"], tailscale.OFF_COMMAND] and phone.served == []
    assert "off again" in capsys.readouterr().out


def test_someone_elses_serve_found_after_on_is_checked_and_left_alone(phone, capsys):
    class Taken(phone.fake):
        def __call__(self, args):
            done = super().__call__(args)
            if args[1:] == ["serve", "on"]:
                self.config = {"TCP": {"443": {"TCPForward": "127.0.0.1:22"}}}
            return done

    fake = Taken()
    assert phone.go(fake) == 2
    assert fake.changes() == [["serve", "on"]]
    assert "Couldn't turn Tailscale serve off" in capsys.readouterr().out


# ── A link replaced or unreadable ──


@pytest.mark.parametrize("revoke", [lambda path: auth.replace_token(path), lambda path: path.unlink()],
                         ids=["replaced", "removed"])
def test_a_save_still_arriving_when_the_link_is_revoked_is_refused(setup, revoke):
    client, old = setup.build(), setup.phone.get()
    company = lead(client, old)["id"]
    body = json.dumps({"status": "interested", "notes": "late"}).encode()
    sent = []

    async def receive():
        revoke(setup.phone.path)            # the guard has already let the request in
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "scheme": "http",
             "path": f"/api/leads/{company}", "query_string": b"", "root_path": "", "client": ("127.0.0.1", 50000),
             "server": ("127.0.0.1", 3636),
             "headers": [(b"host", HOST.encode()), (b"authorization", f"Bearer {old}".encode()),
                         (b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]}
    run(client.app(scope, receive, send))
    assert sent[0]["status"] == 401
    assert (b"www-authenticate", b'Bearer realm="sellbird"') in sent[0]["headers"]
    assert run(setup.state.get_calls())[company]["status"] == "not called"


@pytest.mark.parametrize("broken,content", [("phone-token", None), ("phone-token", "not a token"),
                                            ("token", "not a token")])
def test_the_phone_is_never_told_where_the_token_files_are(setup, tmp_path, broken, content):
    client, path = setup.build(), tmp_path / broken
    if content is None:
        path.unlink()
    else:
        path.write_text(content)
        path.chmod(0o600)
    reply = get(client, HOST, "x" * 43)
    assert reply.status_code == 503
    assert str(tmp_path) not in reply.text
    if broken == "token":                    # on this computer the reason is still given
        assert str(path) in get(client, "127.0.0.1:3636", "x" * 43).json()["message"]
