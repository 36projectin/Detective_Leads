"""The call list as a small web app of its own: who to call, why, what came of
it, and the email drafts to read. It listens on this computer only, sits
behind the dashboard's guard with a token of its own, and can't send anything.

A phone can reach it through ``tailscale serve`` (``open_phone``), which adds
HTTPS and proxies to the same loopback port: the app still binds 127.0.0.1
only, and nothing is public. The phone has a second token that works only on
this computer's ``*.ts.net`` name, and ``reset_phone`` replaces it.

More than one person can have it open, so a save says what the page last saw
(``seen``). If the stored result has changed since, nothing is written and the
answer is 409 with what is on file.
"""

from __future__ import annotations

import asyncio
import csv
import io
import signal
import socket
import sys
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from sellbird import about, call_list, tailscale
from sellbird import dashboard_auth as auth
from sellbird.config import live_do_not_contact
from sellbird.textio import read_user_text

WEB_DIR = Path(__file__).resolve().parent / "call_web"
HOST, PORT = "127.0.0.1", 3636
NOTES_MAX = 4000
MEDIA_TYPES = {".css": "text/css", ".js": "text/javascript", ".woff2": "font/woff2"}


def read_drafts(path: Path) -> list[dict]:
    """Drafts from a CSV with the columns to, subject, body and approve."""
    if not path.is_file():
        return []
    return [{"to": (r.get("to") or "").strip(), "subject": r.get("subject") or "", "body": r.get("body") or "",
             "approved": (r.get("approve") or "").strip().lower() == "yes"}
            for r in csv.DictReader(io.StringIO(read_user_text(path)))]


def create_app(*, state, load_config, drafts_file: Path, tokens: auth.TokenStore,
               remote: auth.RemoteAccess | None = None) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(auth.DashboardGuard, store=tokens, remote=remote)
    saving = asyncio.Lock()     # nobody else's save lands between the check and the write

    async def leads(config) -> list[dict]:
        ready, _ = await call_list.build(state, config, live_do_not_contact(config))
        return ready

    @app.get("/")
    async def shell():
        return Response((WEB_DIR / "index.html").read_bytes(), media_type="text/html")

    @app.get("/static/{path:path}")
    async def static_file(path: str):
        target = (WEB_DIR / path).resolve()
        if not target.is_file() or not target.is_relative_to(WEB_DIR):
            return Response("not found", status_code=404)
        return Response(target.read_bytes(), media_type=MEDIA_TYPES.get(target.suffix, "text/plain"))

    @app.get("/api/source")
    async def source():
        """This program's own source: the AGPL owes it to everyone who uses the app."""
        return await asyncio.to_thread(about.source_response)

    @app.get("/api/leads")
    async def list_leads():
        config = load_config()
        rows = await leads(config)
        # A draft is shown only while its business may still be written to.
        by_email = {e.lower(): r["id"] for r in rows if r["status"] != "not interested"
                    for e in r["emails"].split("; ") if e}
        drafts = [{**d, "lead": by_email[d["to"].lower()]} for d in read_drafts(drafts_file)
                  if d["to"].lower() in by_email]
        return {"company": config.persona.company, "statuses": call_list.STATUSES, "leads": rows, "drafts": drafts}

    @app.post("/api/leads/{company_id}")
    async def save(company_id: str, request: Request):
        try:
            data = await request.json()
        except (ValueError, RecursionError):    # the second: nested too deeply
            data = None
        data = data if isinstance(data, dict) else {}
        # What the page last saw for this lead. Older callers don't send it.
        seen = data.pop("seen", None)
        if seen is not None and not isinstance(seen, dict):
            return JSONResponse({"error": "invalid", "message": "That result can't be saved."}, 422)
        # {"follow_up_at": ...} alone changes the date and nothing else.
        date_only = set(data) == {"follow_up_at"}
        status, notes = data.get("status"), data.get("notes")
        if not date_only and (status not in call_list.STATUSES or not isinstance(notes, str) or len(notes) > NOTES_MAX
                              or any("\ud800" <= c <= "\udfff" for c in notes)):   # can't be stored
            return JSONResponse({"error": "invalid", "message": "That result or note can't be saved."}, 422)
        try:
            picked = call_list.follow_up_time(data.get("follow_up_at"))
        except ValueError:
            return JSONResponse({"error": "invalid", "message": "That follow-up time can't be saved. "
                                 "It needs a date, a time and a time zone."}, 422)
        async with saving:
            # The guard checked the phone's token before the body arrived, and
            # 'calls phone-reset' may have replaced it since.
            if request.state.principal == "phone" and not auth.phone_token_ok(request.headers, remote):
                return JSONResponse({"error": "unauthorized", "message": auth.PHONE_LOCKED}, 401,
                                    headers={"WWW-Authenticate": auth.BEARER_CHALLENGE})
            company = await state.get_company(company_id)
            if company is None:
                return JSONResponse({"error": "not_found", "message": "This business is no longer on file."}, 404)
            published, calls = await state.published_contacts(), await state.get_calls()
            old = calls.get(company_id, {})
            was, on_file = old.get("status") or call_list.NOT_CALLED, old.get("follow_up_at")
            booked = call_list.shown_date(old)     # what the page shows
            if date_only:
                status, notes = was, old.get("notes") or ""
            else:
                notes = notes.strip()
            follow_up = picked if "follow_up_at" in data else booked
            now = {"status": was, "notes": old.get("notes") or "", "follow_up_at": booked}
            # Saving what is already there overwrites nothing (a reply that got lost, say).
            if (seen is not None and any(k in now and seen[k] != now[k] for k in seen)
                    and (status, notes, follow_up) != (was, now["notes"], booked)):
                return JSONResponse({"error": "changed", "current": now,
                                     "message": "Someone else changed this business since you opened it."}, 409)
            # A new result answers a follow-up that has come due, so it goes unless a new date was picked.
            if status != was and follow_up == booked and call_list.has_come(booked):
                follow_up = None
            # The date on show was Sellbird handing it over: answering that
            # leaves the date that was on file.
            if booked != on_file and follow_up in (booked, None):
                follow_up = on_file
            await call_list.save_outcome(state, company, published.get(company_id, []), old, status, notes, follow_up,
                                         country=call_list.country_code(load_config()))
            if old.get("hold_at"):
                await state.set_call(company_id, hold_at="")    # saved by a person: seen
        return {"ok": True}

    return app


def _tokens() -> auth.TokenStore:
    from sellbird.paths import PROJECT_ROOT
    return auth.TokenStore(PROJECT_ROOT / "data" / "call-app-token")


def _phone_tokens() -> auth.FreshTokenStore:
    from sellbird.paths import PROJECT_ROOT
    return auth.FreshTokenStore(PROJECT_ROOT / "data" / "call-app-phone-token")


def phone_link(host: str, token: str) -> str:
    return f"https://{host}/#token={token}"


def link(port: int = PORT) -> str:
    """The private link. The token rides in the #fragment, which browsers
    never send to the server."""
    return f"http://{HOST}:{port}/#token={_tokens().get()}"


async def serve(port: int = PORT, remote: auth.RemoteAccess | None = None,
                sock: socket.socket | None = None) -> None:
    import uvicorn

    from sellbird.config import load_config
    from sellbird.paths import PROJECT_ROOT
    from sellbird.state import StateManager

    state = StateManager()
    await state.init_db()
    app = create_app(state=state, load_config=load_config, tokens=_tokens(), remote=remote,
                     drafts_file=PROJECT_ROOT / "data" / "exports" / "email-drafts.csv")
    server = uvicorn.Server(uvicorn.Config(app, host=HOST, port=port, log_level="warning", proxy_headers=False,
                                           server_header=False, date_header=False))
    await server.serve(sockets=[sock] if sock else None)


# ── On a phone, over Tailscale ──


def _listen(port: int) -> socket.socket:
    """Take the port before serve points at it, so the tailnet is never sent to
    some other program that happens to have it."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if sys.platform != "win32":     # there it would let a second program share the port
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((HOST, port))
        sock.listen()
    except OSError:
        sock.close()
        raise
    return sock


def _yes(question: str) -> bool:
    """No unless a person at a terminal says yes."""
    if not sys.stdin or not sys.stdin.isatty():
        return False
    try:
        return input(question).strip().lower() in ("y", "yes")
    except EOFError:
        return False


def _quit(*_):
    raise SystemExit(0)


def open_phone(port: int = PORT, *, runner=tailscale.run, ask=_yes, serving=serve) -> int:
    """Run the app with a link for a phone too. Returns the exit code."""
    if port == 5555:
        print("\n  Not started: 5555 is the dashboard's port, and the dashboard stays on this computer only.\n")
        return 2
    try:
        exe = tailscale.find()
        host = tailscale.host_name(exe, runner)
        already = tailscale.serving(exe, host, port, runner)
        local, tokens = link(port), _phone_tokens()
        token = tokens.create()
    except (tailscale.Stop, auth.TokenError) as e:
        print(f"\n  Not started: {e}\n")
        return 2
    try:
        sock = _listen(port)
    except OSError:
        print(f"\n  Not started: port {port} is in use. Stop the call app that is already running, "
              "or pick another with --port.\n")
        return 2
    off = "tailscale " + " ".join(tailscale.OFF_COMMAND)
    turned_on, failed, previous = False, False, {}
    with sock:
        if already:
            print(f"\n  Tailscale already serves this app at https://{host}. It stays on after you stop;\n"
                  f"  to turn it off: {off}")
        else:
            print(f"\n  This lets the devices on your tailnet reach the app at https://{host}. "
                  "Nothing is made public.\n  It runs:\n\n"
                  f"    tailscale {' '.join(tailscale.on_command(port))}\n")
            if not ask("  Run it? [y/N] "):
                print("\n  Nothing was changed, and the app was not started. "
                      "'detective-leads calls open' runs it for this computer only.\n")
                return 1
        try:
            # A closed terminal or a kill still turns serve off on the way out.
            for name in ("SIGTERM", "SIGHUP"):
                if hasattr(signal, name):
                    previous[name] = signal.signal(getattr(signal, name), _quit)
            if not already:
                turned_on = True        # from here on, leaving must check and undo
                tailscale.turn_on(exe, host, port, runner)
            print(f"\n  On this computer:\n\n    {local}\n\n  On the phone:\n\n"
                  f"    {phone_link(host, token)}\n\n"
                  "  The phone link works like a password: anyone on your tailnet who has it can read\n"
                  "  and change the call list. Send it privately. 'detective-leads calls phone-reset' replaces it.\n"
                  "  This computer has to stay on and awake. Press Ctrl+C to stop.\n", flush=True)
            asyncio.run(serving(port, auth.RemoteAccess(host, tokens), sock))
        except KeyboardInterrupt:
            pass
        except tailscale.Stop as e:
            failed = True           # still undone below: serve may have taken
            print(f"\n  Not started: {e}\n")
            return 2
        finally:
            # A second Ctrl+C or a closed terminal must not stop this halfway.
            for name in ("SIGINT", "SIGTERM", "SIGHUP"):
                if hasattr(signal, name):
                    previous.setdefault(name, signal.signal(getattr(signal, name), signal.SIG_IGN))
            try:
                if turned_on:
                    done = tailscale.turn_off(exe, host, port, runner)
                    if done is False:
                        print("\n  Couldn't turn Tailscale serve off, or tell whether it is on. Check with\n"
                              f"  'tailscale serve status'; if it still serves this app, run: {off}\n")
                    elif done or not failed:
                        print("\n  Tailscale serve is off again.\n")
            finally:
                for name, handler in previous.items():
                    signal.signal(getattr(signal, name), handler)
    return 0


def reset_phone(*, runner=tailscale.run) -> int:
    """Replace the phone link. Returns the exit code."""
    print("\n  Replacing the phone link. The old one stops working at once, also in an app that is\n"
          "  already running. The link for this computer does not change.")
    tokens = _phone_tokens()
    try:
        token = auth.replace_token(tokens.path)
    except auth.TokenError as e:
        print(f"\n  Not changed: {e}\n")
        return 2
    try:
        host = tailscale.host_name(tailscale.find(), runner)
    except tailscale.Stop:
        print("\n  Done. 'detective-leads calls open --phone' prints the new link.\n")
        return 0
    print(f"\n  Done. The new phone link (it works like a password):\n\n    {phone_link(host, token)}\n")
    return 0
