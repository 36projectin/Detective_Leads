"""Sellbird CLI — simple commands to install, setup, run, and manage Sellbird."""

import argparse
import asyncio
import subprocess
import sys
import textwrap
from pathlib import Path


MIN_PYTHON = (3, 11)


def _check_python_version():
    """Refuse to install on a Python that cannot run Sellbird.

    `python3 -m venv .venv` on macOS builds the venv from /usr/bin/python3,
    which is 3.9 — old enough that Sellbird's `X | Y` type syntax fails at
    import. The install itself appears to succeed and the failure surfaces
    later as an unrelated-looking ImportError, so check up front and name the
    fix.
    """
    if sys.version_info >= MIN_PYTHON:
        return

    have = f"{sys.version_info.major}.{sys.version_info.minor}"
    want = f"{MIN_PYTHON[0]}.{MIN_PYTHON[1]}"
    print(f"\n  Detective Leads needs Python {want} or newer. This is Python {have}.")
    print(f"  ({sys.executable})\n")
    print("  On macOS, `python3` is usually the system 3.9, so a venv built")
    print("  with it is 3.9 too. Build the venv from a newer Python instead:\n")
    print("    brew install python@3.13")
    print("    rm -rf .venv")
    print("    $(brew --prefix)/bin/python3.13 -m venv .venv")
    print("    source .venv/bin/activate && pip install -e .\n")
    sys.exit(1)


def cmd_install(args):
    """Install all dependencies including Playwright browsers."""
    _check_python_version()
    print("\n  Installing Detective Leads dependencies...\n")

    # An installed app (pipx, pip) already has its packages; only a checkout
    # installs them, from the checkout (not the home folder).
    from sellbird.paths import PACKAGE_ROOT, is_checkout
    checkout = is_checkout(PACKAGE_ROOT)
    if checkout:
        print("  [1/2] Installing Python packages...")
        requirements = PACKAGE_ROOT / "requirements.txt"
        # Fall back to an editable install from pyproject.toml
        pip_args = ["-r", "requirements.txt"] if requirements.exists() else ["-e", "."]
        result = subprocess.run(
            [sys.executable, "-m", "pip", "install", *pip_args],
            cwd=str(PACKAGE_ROOT),
        )
        if result.returncode != 0:
            print("\n  Failed to install Python packages.")
            print("  Tip: make sure you're inside a virtualenv "
                  "(python3 -m venv .venv && source .venv/bin/activate).")
            sys.exit(1)
        print("  ✓ Python packages installed.\n")
    else:
        print("  [1/2] Python packages: already part of this install.")

    # Install Playwright browsers
    print("  [2/2] Installing Playwright browsers...")
    try:
        result = subprocess.run(
            [sys.executable, "-m", "playwright", "install", "chromium"],
            timeout=600,
        )
        playwright_ok = result.returncode == 0
    except (subprocess.TimeoutExpired, OSError):
        playwright_ok = False
    if not playwright_ok:
        print("\n  Playwright browser install failed (optional — needed for LinkedIn).")
    else:
        print("  ✓ Playwright browsers installed.\n")

    if checkout:
        _ensure_importable(str(PACKAGE_ROOT))
    print("  Detective Leads is installed. Run 'detective-leads setup' next.\n")


def _ensure_importable(project_root: str):
    """Make sure `import sellbird` works outside the repo directory.

    Python 3.13 silently skips .pth files carrying the macOS 'hidden'
    file flag, and some Macs propagate that flag to everything inside
    dot-directories like .venv — which breaks editable installs. When
    that happens, fall back to symlinking the package into site-packages
    (imports don't check the hidden flag; only .pth parsing does).
    """
    check = subprocess.run(
        [sys.executable, "-c", "import sellbird"],
        cwd="/", capture_output=True,
    )
    if check.returncode == 0:
        return

    try:
        import site
        site_packages = Path(site.getsitepackages()[0])
        link = site_packages / "sellbird"
        target = Path(project_root) / "sellbird"
        if not link.exists() and target.is_dir():
            link.symlink_to(target)
            recheck = subprocess.run(
                [sys.executable, "-c", "import sellbird"],
                cwd="/", capture_output=True,
            )
            if recheck.returncode == 0:
                print("  ✓ Fixed package visibility (editable .pth was being "
                      "ignored; linked the package directly).\n")
                return
    except OSError as e:
        print(f"  Could not apply import fix: {e}")

    print("\n  Warning: 'import sellbird' fails outside the project directory.")
    print("  Run detective-leads commands from the project root, or reinstall with:")
    print("    pip install -e . --config-settings editable_mode=compat\n")


def cmd_setup(args):
    """Run the interactive setup wizard."""
    from sellbird.setup import run_setup

    asyncio.run(run_setup())


def cmd_run(args):
    """Start Sellbird's heartbeat loop."""
    from sellbird.main import main

    main()


def cmd_train(args):
    """Train Sellbird on a website."""
    from sellbird.trainer import Trainer

    url = args.url.strip()
    if not url.startswith(("http://", "https://")):
        url = f"https://{url}"
        print(f"  No scheme given — using {url}")

    if args.max_pages < 1:
        print("  max_pages must be at least 1.")
        sys.exit(2)

    from pydantic import ValidationError
    from sellbird.config import BrainConfig, ConfigError, load_brain_config

    try:
        brain_config = load_brain_config()
        overrides = {
            k: v for k, v in (
                ("provider", args.provider),
                ("model", args.model),
                ("reasoning_effort", args.reasoning_effort),
            ) if v is not None
        }
        if overrides:
            if "provider" in overrides and overrides["provider"] != brain_config.provider:
                # A different provider never inherits the other one's model.
                brain_config = BrainConfig(**overrides)
            else:
                brain_config = BrainConfig(**{**brain_config.model_dump(), **overrides})
    except (ConfigError, ValidationError) as e:
        print(f"  {e}")
        sys.exit(2)

    trainer = Trainer(brain_config=brain_config)
    asyncio.run(trainer.train(url, max_pages=args.max_pages))


def cmd_mcp(args):
    """Serve MCP over stdio for the user's coding agent. Prints nothing else."""
    # `sellbird mcp install|uninstall [claude|codex]` and --print.
    if getattr(args, "mcp_action", None):
        from sellbird import mcp_install
        sys.exit(mcp_install.run_command(args.mcp_action, args.client,
                                         print_only=args.print_config, yes=args.yes))
    if getattr(args, "print_config", False) or getattr(args, "yes", False):
        print("  --print and --yes go with install or uninstall, "
              "e.g. detective-leads mcp install --print", file=sys.stderr)
        sys.exit(2)
    from sellbird.mcp_server import run_stdio

    run_stdio()


def cmd_connect(args):
    """Add Sellbird to every agent on this machine (Claude Code, Claude desktop, Codex)."""
    from sellbird import connect
    sys.exit(connect.run_command(args.agent, remove=args.remove, yes=args.yes))


def cmd_dashboard(args):
    """Launch the local web dashboard."""
    from sellbird.dashboard import DashboardSetupError, dashboard_url, start_dashboard
    from sellbird.dashboard_auth import TokenError

    if not 1 <= args.port <= 65535:
        print(f"  Invalid port: {args.port}. Must be 1-65535.")
        sys.exit(2)

    try:
        if getattr(args, "url", False):
            # The unlock link for an already-running dashboard.
            print(dashboard_url(host=args.host, port=args.port))
            return
        start_dashboard(host=args.host, port=args.port)
    except (DashboardSetupError, TokenError) as e:
        print(f"\n  Dashboard not started: {e}\n")
        sys.exit(2)


def cmd_status(args):
    """Show current pipeline status."""
    from sellbird.state import StateManager

    async def _status():
        state = StateManager()
        await state.init_db()
        summary = await state.get_state_summary()

        print("\n  Detective Leads Pipeline Status")
        print("  " + "=" * 40)
        by_status = summary.get("prospects") or {}
        total = sum(by_status.values())
        detail = ", ".join(f"{status} {n}" for status, n in sorted(by_status.items()) if n)
        print(f"  Prospects:            {total}" + (f" ({detail})" if detail else ""))
        print(f"  Ready to write for:   {summary.get('writable_prospects', 0)} "
              "(new, with a verified or catch-all email)")
        write_failed = (summary.get("prospects") or {}).get("write_failed", 0)
        if write_failed:
            print(f"  Couldn't write for:   {write_failed} (the model's drafts kept coming back "
                  "unusable; `detective-leads retry-writes` tries again)")
        no_tip = (summary.get("prospects") or {}).get("no_tip", 0)
        if no_tip:
            print(f"  Nothing to write about: {no_tip} (writer.require_tip skipped them; "
                  "`detective-leads retry-writes --no-tip` tries again once more is known)")
        print(f"  Draft campaigns:      {summary['draft_campaigns']}")
        print(f"  Active campaigns:     {summary['active_campaigns']}")
        print(f"  Open conversations:   {summary['open_conversations']}")
        by_provider = summary.get("usage_today_by_provider", {})
        print(f"  Claude calls today:   {by_provider.get('claude', summary['usage_today'])}")
        print(f"  Codex calls today:    {by_provider.get('codex', 0)}")
        from sellbird.config import compliance_notice, load_config, sending_notice
        loaded = None
        try:
            loaded = load_config()
            notice = sending_notice(loaded)
            address_notice = compliance_notice(loaded)
        except Exception:
            # Status must still print when sellbird.yaml is broken; that's
            # when people run it. The --check path reports config errors.
            notice = address_notice = ""
        from sellbird.main import unusable_backlog_notice
        backlog = unusable_backlog_notice(summary)
        if backlog:
            print("  Prospecting:          PAUSED")
            print(textwrap.fill(backlog, width=72, initial_indent="                        ",
                                subsequent_indent="                        ", break_on_hyphens=False))
        if notice:
            print("  Sending:              HELD")
            print(textwrap.fill(notice, width=72, initial_indent="                        ",
                                subsequent_indent="                        ", break_on_hyphens=False))
        from sellbird.agents.writer import EMAIL_RULES_PROBLEM_KEY
        rules_problem = await state.get_setting(EMAIL_RULES_PROBLEM_KEY)
        if rules_problem:
            print(f"  Writing:              STOPPED (writer.email_rules: {rules_problem})")
        hold = await state.current_sends_held()
        if hold:
            from sellbird.sending_mode import held_message
            waiting = len(await state.get_outbox(status="approved", limit=500))
            title, detail = held_message(hold, waiting=waiting)
            print(f"  Sending:              NOT SENDING ({title.split(': ', 1)[-1]})")
            print(textwrap.fill(detail, width=72, initial_indent="                        ",
                                subsequent_indent="                        ", break_on_hyphens=False))
        from sellbird.integrations.precleared import current_hold, hold_message
        precleared_hold = await current_hold(state, loaded)
        if precleared_hold:
            message = hold_message(precleared_hold)
            print(f"  Precleared:           HOLDING COLD EMAIL since {precleared_hold.get('since', '?')}")
            print(textwrap.fill(f"{message['title']}. {message['detail']}", width=72,
                                initial_indent="                        ",
                                subsequent_indent="                        ", break_on_hyphens=False))
        if address_notice:
            print("  Postal address:       MISSING")
            print(textwrap.fill(address_notice, width=72, initial_indent="                        ",
                                subsequent_indent="                        ", break_on_hyphens=False))
        from sellbird.brain import BRAIN_STATUS_KEY, Brain, active_brain_status
        from sellbird.config import ConfigError, load_brain_config
        try:
            brain_config = load_brain_config()
        except ConfigError as e:
            brain_config, config_error = None, e
        # Only the configured provider's health: an old Codex pause says
        # nothing once sellbird.yaml has switched to Claude.
        brain_status = active_brain_status(
            await state.get_setting(BRAIN_STATUS_KEY),
            brain_config.provider if brain_config else "")
        healthy = True
        if getattr(args, "check", False):
            if brain_config is None:
                print(f"  Brain:                config error: {config_error}")
                healthy = False
            else:
                brain = Brain(state, brain_config)
                problem = await brain.preflight()
                label = brain.provider_label + (f" ({brain.model})" if brain.model else "")
                if problem:
                    healthy = False
                    print(f"  Brain:                {label} NOT READY")
                    print(f"                        {problem}")
                elif brain.provider == "codex":
                    print(f"  Brain:                {label} ready (CLI, isolation, login, "
                          "model and account checked; no prompt sent)")
                else:
                    print(f"  Brain:                {label} CLI isolation flags present "
                          "(login not checked: Claude is checked by its first call)")
        elif brain_status.get("status") == "paused":
            label = {"claude": "Claude", "codex": "Codex"}.get(brain_status.get("provider"), "Brain")
            print(f"  Brain:                {label} PAUSED since {brain_status.get('since', '?')}")
            print(f"                        {brain_status.get('reason', '')}")
        print()
        return healthy

    if not asyncio.run(_status()):
        # `sellbird status --check` failing is something scripts can act on.
        raise SystemExit(1)


def cmd_usage(args):
    """Show brain usage: active provider's quota, totals, breakdowns."""
    from sellbird.state import StateManager
    from sellbird.config import ConfigError, load_brain_config

    async def _usage():
        state = StateManager()
        await state.init_db()

        try:
            brain_config = load_brain_config()
        except ConfigError as e:
            print(f"  {e}")
            brain_config = None

        # Live quota for the ACTIVE provider only (best-effort). Each
        # subscription's gauge is read from its own source and labelled as
        # such; one is never shown as the other.
        windows = None
        provider = brain_config.provider if brain_config else None
        try:
            if provider == "codex":
                from sellbird.codex import CodexClient, CodexQuotaClient
                windows = await CodexQuotaClient(
                    CodexClient(model=brain_config.model)).get_utilization()
            elif provider == "claude":
                from sellbird.integrations.quota import QuotaClient
                windows = await QuotaClient().get_utilization()
        except Exception:
            pass

        label = {"claude": "Claude", "codex": "Codex"}.get(provider, "Brain")
        print(f"\n  {label} Usage")
        print("  " + "=" * 52)
        if windows:
            labels = {"five_hour": "5-hour window", "seven_day": "Weekly",
                      "limit_reached": "Usage limit"}
            for key, w in windows.items():
                resets = f"  (resets {w['resets_at']})" if w.get("resets_at") else ""
                print(f"  {labels.get(key, key):<16} {w['utilization']:5.1f}% used{resets}")
        elif provider == "codex":
            print("  Quota gauge unavailable (check 'codex login', the Codex CLI "
                  "version, and network).")
        elif provider == "claude":
            print("  Quota gauge unavailable (run 'claude login' or check network).")

        totals = await state.usage_totals()
        print()
        print(f"  {'Period':<10} {'Calls':>7} {'Input':>12} {'Output':>10} {'Cache read':>12}")
        for label, key in (("Today", "today"), ("7 days", "week"), ("30 days", "month")):
            t = totals.get(key) or {}
            print(
                f"  {label:<10} {t.get('calls', 0):>7} "
                f"{t.get('input_tokens', 0):>12,} {t.get('output_tokens', 0):>10,} "
                f"{t.get('cache_read_tokens', 0):>12,}"
            )

        by_provider = await state.usage_by_provider(days=args.days)
        if len(by_provider) > 1 or (by_provider and by_provider[0]["provider"] != "claude"):
            print(f"\n  By provider (last {args.days} days):")
            for row in by_provider:
                print(
                    f"    {row['provider']:<14} {row['calls']:>5} calls  "
                    f"{row['output_tokens']:>10,} out tokens"
                )

        by_agent = await state.usage_by_agent(days=args.days)
        if by_agent:
            print(f"\n  By agent (last {args.days} days):")
            for row in by_agent:
                print(
                    f"    {row['agent']:<14} {row['calls']:>5} calls  "
                    f"{row['output_tokens']:>10,} out tokens"
                )

        by_task = await state.usage_by_task(days=args.days)
        if by_task:
            print(f"\n  By task (last {args.days} days):")
            for row in by_task[:10]:
                print(
                    f"    {row['task']:<22} {row['calls']:>5} calls  "
                    f"{row['output_tokens']:>10,} out tokens"
                )
        print(
            "\n  Subscription plans aren't billed per token — these are usage"
            "\n  counts, not costs.\n"
        )

    asyncio.run(_usage())


def cmd_companies(args):
    """Write the company register to a CSV and summarise it."""
    from collections import Counter
    from datetime import date
    from sellbird.config import load_config
    from sellbird.paths import PROJECT_ROOT
    from sellbird.register import build_register, sqlite_query, to_csv
    from sellbird.state import DB_PATH

    if not DB_PATH.exists():
        print("\n  No database yet: run 'detective-leads discover' or 'detective-leads run' first.\n")
        return
    rows = asyncio.run(build_register(sqlite_query(DB_PATH), load_config()))
    out = Path(args.out) if args.out else (
        PROJECT_ROOT / "data" / "exports" / f"company-register-{date.today():%Y-%m-%d}.csv")
    out.parent.mkdir(parents=True, exist_ok=True)
    # utf-8-sig so spreadsheet apps open non-ASCII company names correctly.
    out.write_text(to_csv(rows), encoding="utf-8-sig")
    print(f"\n  Company register: {len(rows)} companies → {out}")
    for status, n in Counter(r["status"] for r in rows).most_common():
        print(f"    {status:<18} {n}")
    print()


def _dnc_or_exit(config) -> list[str]:
    from sellbird.config import ConfigError, live_do_not_contact

    try:
        return live_do_not_contact(config)
    except ConfigError as e:
        print(f"\n  {e}\n")
        sys.exit(1)


def cmd_calls(args):
    """Businesses to call or write to. Contacts nobody."""
    from sellbird import local_leads
    from sellbird.config import load_config
    from sellbird.state import StateManager
    from sellbird.textio import read_user_text

    config = load_config()

    def say(problems):
        for line in problems:
            print(f"  {line}")

    async def _add(path: Path):
        rows, problems = local_leads.read_rows(
            read_user_text(path), config.texting.default_country_code)
        say(problems)
        state = StateManager()
        await state.init_db()
        counts = await local_leads.add(state, rows, _dnc_or_exit(config))
        print(f"\n  Added {counts['added']}, already here {counts['known']}, "
              f"never to be contacted {counts['never_contact']}.\n")

    async def _read():
        from sellbird.config import load_env
        from sellbird.integrations.email_finder import verify_published_address
        from sellbird.public_http import public_http_client
        from sellbird.site_contacts import USER_AGENT, read_sites

        state, env = StateManager(), load_env()
        await state.init_db()

        async def check(email: str) -> str:
            return await verify_published_address(email, env)

        async with public_http_client(timeout=20, headers={"User-Agent": USER_AGENT}) as client:
            read, problems = await read_sites(
                state, client, config.texting.default_country_code, check, only_new=not args.again)
        say(problems)
        print(f"\n  Read {read} websites.\n")

    async def _list(out: Path):
        from sellbird import call_list

        state = StateManager()
        await state.init_db()
        if out.is_file():
            # Outcomes typed into the last list are saved before it is replaced.
            changed, problems = await call_list.record(state, read_user_text(out),
                                                       call_list.country_code(config))
            say(problems)
            if problems:
                print(f"\n  Saved {changed} outcomes. Fix the rows above in {out}, then run this again; "
                      "it was not replaced.\n")
                sys.exit(1)
            print(f"\n  Saved {changed} outcomes from the last list.")
        ready, incomplete = await call_list.build(state, config, _dnc_or_exit(config))
        out.parent.mkdir(parents=True, exist_ok=True)
        # utf-8-sig so spreadsheet apps open non-ASCII names correctly.
        out.write_text(call_list.to_csv(ready + incomplete if args.all else ready), encoding="utf-8-sig")
        print(f"\n  {len(ready)} businesses → {out}")
        print(f"  {len(incomplete)} more are missing something"
              + ("." if args.all else "; --all lists them too.") + "\n")

    async def _remind():
        from sellbird import call_reminders
        from sellbird.config import load_env

        state = StateManager()
        await state.init_db()
        _dnc_or_exit(config)
        message = call_reminders.compose(await call_reminders.due(state, config), config)
        if message is None:
            print("\n  Nothing is overdue or due today, so there is no email.\n")
            return
        to = ", ".join(config.call_reminders.to) or "the connected mailbox's own address"
        print(f"\nTo: {to}\nSubject: {message[0]}\n\n{message[1]}")
        if not args.send:
            print("  Preview only, nothing was sent. Add --send to send it now.\n")
            return
        provider, why = call_reminders.mailbox(config, load_env())
        if provider is not None and await state.get_setting("sending_paused"):
            why = "sending is paused ('detective-leads sending resume')."
        addresses = [] if why else await call_reminders.recipients(config, provider)
        outcomes = [await call_reminders.send(state, provider, a, *message) for a in addresses]
        if not outcomes:
            print(f"  Not sent: {why or 'the mailbox address could not be read.'}\n")
            sys.exit(1)
        print(f"  Sent {outcomes.count('sent')} of {len(outcomes)}.\n")
        if outcomes.count("sent") != len(outcomes):
            sys.exit(1)

    if args.calls_action == "remind":
        asyncio.run(_remind())
        return
    if args.calls_action == "list":
        from sellbird.paths import PROJECT_ROOT

        asyncio.run(_list(Path(args.out).expanduser() if args.out
                          else PROJECT_ROOT / "data" / "exports" / "call-list.csv"))
        return
    if args.calls_action == "read":
        asyncio.run(_read())
        return
    if args.calls_action == "phone-reset":
        from sellbird import call_app

        sys.exit(call_app.reset_phone())
    if args.calls_action == "open":
        from sellbird import call_app
        from sellbird.dashboard_auth import TokenError

        if args.phone:
            sys.exit(call_app.open_phone(args.port))
        try:
            url = call_app.link(args.port)
        except TokenError as e:
            print(f"\n  Not started: {e}\n")
            sys.exit(2)
        print(f"\n  Open this private link:\n\n    {url}\n\n  Press Ctrl+C to stop.\n", flush=True)
        asyncio.run(call_app.serve(args.port))
        return
    path = Path(args.file).expanduser()
    if not path.is_file():
        print(f"\n  No such file: {path}\n")
        sys.exit(1)
    asyncio.run(_add(path))


def cmd_export(args):
    """Export the prospect list as a sequencer-ready CSV."""
    from sellbird.state import StateManager
    from sellbird.export import export_prospects_csv

    async def _export():
        state = StateManager()
        await state.init_db()

        email_statuses = None
        if args.email_status:
            email_statuses = [s.strip() for s in args.email_status.split(",") if s.strip()]
        statuses = None
        if args.status:
            statuses = [s.strip() for s in args.status.split(",") if s.strip()]

        count, _ = await export_prospects_csv(
            state,
            out_path=args.out,
            email_statuses=email_statuses,
            min_score=args.min_score,
            statuses=statuses,
            include_all=args.all,
        )
        scope = "all prospects" if args.all else (
            f"email status {email_statuses or ['verified', 'risky']}"
            + (f", score >= {args.min_score}" if args.min_score else "")
        )
        print(f"\n  Exported {count} prospect(s) to {args.out}  ({scope})")
        if count == 0 and not args.all:
            print("  Tip: no deliverable emails yet? Add a REOON_API_KEY to .env so")
            print("  Detective Leads can verify addresses, or use --all for the raw list.\n")
        else:
            print("  The CSV imports directly into Instantly, Smartlead, or any sequencer.\n")

    asyncio.run(_export())


def cmd_gmail(args):
    """Gmail provider utilities (auth / test)."""
    from sellbird.config import load_env

    env = load_env()
    if args.gmail_action == "auth":
        from sellbird.integrations.gmail import run_auth_flow
        ok = run_auth_flow(env.gmail_client_id, env.gmail_client_secret)
        sys.exit(0 if ok else 1)

    if args.gmail_action == "test":
        from sellbird.config import load_config
        from sellbird.integrations.gmail import GmailProvider

        async def _test():
            provider = GmailProvider(load_config(), env)
            ok, detail = await provider.test_connection()
            print(f"\n  {'✓' if ok else '✗'} {detail}\n")
            sys.exit(0 if ok else 1)
        asyncio.run(_test())


def cmd_microsoft(args):
    """Microsoft 365 provider utilities (auth / test)."""
    from sellbird.config import load_env

    env = load_env()
    if args.microsoft_action == "auth":
        from sellbird.integrations.microsoft import run_auth_flow
        ok = run_auth_flow(env.m365_client_id, env.m365_tenant_id)
        sys.exit(0 if ok else 1)

    if args.microsoft_action == "test":
        from sellbird.config import load_config
        from sellbird.integrations.microsoft import MicrosoftProvider

        async def _test():
            provider = MicrosoftProvider(load_config(), env)
            ok, detail = await provider.test_connection()
            print(f"\n  {'✓' if ok else '✗'} {detail}\n")
            sys.exit(0 if ok else 1)
        asyncio.run(_test())


def cmd_outbox(args):
    """Review and approve queued outgoing emails."""
    from sellbird.state import StateManager

    async def _outbox():
        state = StateManager()
        await state.init_db()

        if args.approve_all:
            n = await state.approve_outbox()
            print(f"\n  Approved {n} email(s). They'll send on schedule.")
            held = await state.count_held_for_review()
            if held:
                print(f"  {held} email(s) Detective Leads held for review were left out: read each one,")
                print("  then approve it with --approve <id>.")
            print()
            return
        if args.approve:
            n = await state.approve_outbox(args.approve)
            print(f"\n  {'Approved.' if n else 'No pending item with that id.'}\n")
            return
        if args.reject:
            n = await state.reject_outbox_item(args.reject)
            print(f"\n  {'Rejected.' if n else 'Nothing waiting to send with that id (already sending or sent?).'}\n")
            return

        paused = await state.get_setting("sending_paused")
        if paused:
            print(f"\n  ⚠ SENDING PAUSED: {paused}")
            print("  Resume with: detective-leads sending resume")

        pending = await state.get_outbox(status="pending_review", limit=50)
        approved = await state.get_outbox(status="approved", limit=10)
        print(f"\n  Outbox — {len(pending)} awaiting approval, "
              f"{len(approved)}+ approved/scheduled")
        print("  " + "=" * 60)
        for item in pending:
            print(f"\n  [{item['id']}] step {item['step']} ({item['kind']}) "
                  f"→ {item['to_email']}  (send {item['send_at'][:16]})")
            print(f"  Subject: {item['subject']}")
            body_preview = (item["body"][:200] + "...") if len(item["body"]) > 200 else item["body"]
            for line in body_preview.splitlines():
                print(f"    {line}")
        if pending:
            print("\n  Approve: detective-leads outbox --approve <id>   |   all: detective-leads outbox --approve-all")
            print("  Reject:  detective-leads outbox --reject <id>\n")
        else:
            print("  Nothing awaiting review.\n")

    asyncio.run(_outbox())


def cmd_profile(args):
    """Read what companies' own websites say about them. Free, no Claude calls."""
    from sellbird.state import StateManager
    from sellbird.pipeline import run_profile_stage

    async def _profile():
        state = StateManager()
        await state.init_db()

        pending = await state.count_companies_needing_profile(args.stale_days)
        if not pending:
            print("\n  Nothing to profile. Every company with a website has "
                  "been read recently.\n")
            return

        print(f"\n  {pending} companies need profiling. Reading up to "
              f"{args.limit}...\n")
        try:
            from sellbird.config import load_config
            config = load_config()
        except Exception:
            config = None   # still profiles; no role is singled out as hiring intent
        companies, observations, _ = await run_profile_stage(
            state, limit=args.limit, stale_days=args.stale_days, config=config)
        print(f"  Read {companies} sites → {observations} observations (free)")
        print("\n  See what turned up: detective-leads dashboard → Signals\n")

    asyncio.run(_profile())


def cmd_discover(args):
    """Find businesses. The only stage that spends money, so it estimates first."""
    from sellbird.state import StateManager
    from sellbird.config import load_config, load_env
    from sellbird.collectors.discover import (
        PROVIDERS, build_queries, preset_problem, provider_menu, run_discovery,
    )

    async def _discover():
        if args.providers:
            print("\n  Discovery providers")
            print("  " + "=" * 68)
            for m in provider_menu(load_env().model_dump()):
                mark = "ready" if m["configured"] else "needs setup"
                print(f"\n  {m['label']}  [{m['key']}]  ({mark})")
                print(f"    {m['blurb']}")
                print(f"    Cost: {m['cost_note']}")
                print(f"    Free: {m['free_tier']}")
                if m["env_keys"]:
                    print(f"    Needs: {', '.join(m['env_keys'])} in .env. Sign up: {m['signup_url']}")
                if m["caveat"]:
                    print(f"    Note: {m['caveat']}")
            print("\n  Run one with: detective-leads discover --provider <key> --estimate\n")
            return

        if args.provider not in PROVIDERS:
            print(f"\n  Unknown provider {args.provider!r}. "
                  f"See: detective-leads discover --providers\n")
            return

        # Fail before collection; estimates need no credentials.
        # An unconfigured provider used to end in one quiet "stopped
        # early" line and exit code 0: a silent no-op that reads as
        # success.
        provider = PROVIDERS[args.provider]
        missing = provider.missing_keys(load_env().model_dump())
        if missing and not args.estimate:
            names = ", ".join(k.upper() for k in missing)
            print("\n  " + "!" * 68)
            print(f"  ERROR: provider skipped: missing key - "
                  f"{provider.label} is not configured, 0 queries can run.")
            print(f"  Missing or empty: {names}")
            print("  Put a real value in .env (template placeholders don't"
                  " count), then retry.")
            print("  All providers and their keys: detective-leads discover --providers")
            print("  " + "!" * 68 + "\n")
            raise SystemExit(1)

        config = load_config()
        state = StateManager()
        await state.init_db()

        # Semicolons, not commas: "Denver, CO" is one city, not two.
        cities = [c.strip() for c in args.city.split(";") if c.strip()] or None
        preset = getattr(args, "preset", "") or ""
        problem = preset_problem(preset, args.provider, config=config)
        if problem:
            print(f"\n  {problem}\n")
            sys.exit(2)
        queries = build_queries(config, cities=cities,
                                depth=args.depth, limit=args.limit, preset=preset)

        report = await run_discovery(state, config, args.provider, queries,
                                     max_spend=args.max_spend, dry_run=True)
        print(f"\n  {len(queries)} queries via {PROVIDERS[args.provider].label}")
        for q in queries[:8]:
            print(f"    - {q.keyword()}" + ("" if q.coordinate else
                  "   (no coordinates — add icp.geo_coordinates for radius search)"))
        if len(queries) > 8:
            print(f"    ... and {len(queries) - 8} more")
        print(f"\n  Estimated cost: ${report.estimated_cost:.4f}"
              f"   (cap: ${args.max_spend:.2f})")

        if args.estimate:
            print("\n  Estimate only. Re-run without --estimate to collect.\n")
            return

        print("\n  Running...\n")
        from sellbird.pipeline import run_prospecting

        result = await run_prospecting(
            state, config, args.provider, queries,
            max_spend=args.max_spend, profile=not args.no_profile,
        )
        r = result.discover or {}
        ran = r.get("queries_ran", 0)
        print(f"  DISCOVER — {r.get('found', 0)} results across "
              f"{ran} of {r.get('queries', 0)} queries")
        print(f"    {r.get('new_companies', 0)} new companies, "
              f"{r.get('known_companies', 0)} already known")
        print(f"    {r.get('junk', 0)} filtered out as directories/aggregators")
        # Only when it happened: a "0 skipped" line every run teaches people to
        # stop reading the block, and this is the line worth noticing.
        if r.get("excluded"):
            print(f"    {r['excluded']} skipped — on your do-not-contact list")
        print(f"    {r.get('observations', 0)} observations recorded")
        print(f"    actual cost: ${r.get('actual_cost', 0):.4f}")
        if r.get("stopped"):
            print(f"    stopped early: {r['stopped']}")

        if args.no_profile:
            print("\n  PROFILE — skipped (--no-profile)")
        else:
            print(f"\n  PROFILE — {result.profiled_companies} sites read, "
                  f"{result.profile_observations} observations  (free)")

        for err in result.errors[:5]:
            print(f"    ! {err}")

        # Empty successful searches are valid; no successful requests is not.
        # Partial success remains usable and exits zero.
        if r.get("queries_succeeded", 0) == 0:
            print("\n  " + "=" * 68)
            print(f"  DISCOVERY COMPLETED NO QUERIES ({r.get('stopped') or 'no queries succeeded'})"
                  " — exiting non-zero")
            for err in (r.get("errors") or [])[:3]:
                print(f"    - {err}")
            print("  " + "=" * 68 + "\n")
            raise SystemExit(1)

        print("\n  Next: detective-leads dashboard → Signals → cohort builder\n")

    asyncio.run(_discover())


def cmd_signals(args):
    """Review the signal vocabulary — Sellbird proposes, you confirm.

    Nothing is collected until a signal is confirmed, so a fresh install
    prospects against nothing until someone makes these decisions.
    """
    from sellbird.state import StateManager
    from sellbird.signals import seed_signal_catalog

    async def _signals():
        state = StateManager()
        await state.init_db()
        await seed_signal_catalog(state)

        codes = [a.strip().upper() for a in (args.confirm or args.reject or "").split(",")
                 if a.strip()]
        if codes:
            status = "confirmed" if args.confirm else "rejected"
            if codes == ["ALL"]:
                codes = [c["code"] for c in await state.get_signal_codes()]
            elif codes == ["FREE"]:
                # Only signals whose cost note STARTS with free/included. A
                # substring match would sweep in "1 credit (free tiers
                # available)", which is not free.
                codes = [c["code"] for c in await state.get_signal_codes()
                         if (c["cost_note"] or "").lower().startswith(("free", "included"))]
            changed = sum(
                [1 for c in codes if await state.set_signal_status(c, status)]
            )
            print(f"\n  {changed} signal(s) {status}.\n")
            return

        rows = await state.get_signal_codes()
        counts = {c["signal_code"]: c for c in await state.signal_counts()}
        by_status = {"confirmed": 0, "proposed": 0, "rejected": 0}
        for r in rows:
            by_status[r["status"]] = by_status.get(r["status"], 0) + 1

        print(f"\n  Signals — {by_status['confirmed']} confirmed, "
              f"{by_status['proposed']} awaiting you, {by_status['rejected']} off")
        print("  " + "=" * 66)
        mark = {"confirmed": "[on] ", "proposed": "[ ? ]", "rejected": "[off]"}
        current = None
        for r in rows:
            if r["category"] != current:
                current = r["category"]
                print(f"\n  {current.upper()}")
            seen = counts.get(r["code"], {}).get("companies", 0)
            seen_txt = f"  ({seen} companies)" if seen else ""
            print(f"    {mark.get(r['status'], '     ')} {r['code']:<22} "
                  f"{r['label']}{seen_txt}")
            print(f"          {r['cost_note']}")

        if by_status["proposed"]:
            print("\n  Confirm with: detective-leads signals --confirm CODE[,CODE...]")
            print("  Everything free: detective-leads signals --confirm free")
            print("  Details and descriptions: detective-leads dashboard → Signals\n")
        else:
            print("")

    asyncio.run(_signals())


def cmd_retry_writes(args):
    """Put prospects the Writer gave up on back in line for another try."""
    from sellbird.agents.writer import MAX_WRITE_ATTEMPTS
    from sellbird.state import StateManager

    async def _run():
        state = StateManager()
        await state.init_db()
        if getattr(args, "no_tip", False):
            count = await state.retry_no_tip()
            if count:
                print(f"\n  {count} prospect(s) are back in line. With writer.require_tip "
                      "on, anyone still without something concrete is skipped again.\n")
            else:
                print("\n  No prospects were skipped for having nothing to write about.\n")
            return
        count = await state.retry_write_failed()
        if count:
            print(f"\n  {count} prospect(s) are back in line. The Writer will try each "
                  f"up to {MAX_WRITE_ATTEMPTS} more times.\n")
        else:
            print("\n  No prospects are waiting on a retry.\n")

    asyncio.run(_run())


def cmd_warmup(args):
    """Check whether the sending domain is ready for cold email."""
    import os

    from dotenv import load_dotenv

    from sellbird import deliverability as d
    from sellbird.agents.handler import BOUNCE_COUNT_KEY
    from sellbird.config import ConfigError, load_config
    from sellbird.paths import PROJECT_ROOT
    from sellbird.state import StateManager

    load_dotenv(PROJECT_ROOT / ".env")
    try:
        config = load_config()
    except ConfigError as e:
        print(f"\n  {e}\n")
        raise SystemExit(1)
    email = config.channels.email
    smtp_user = os.getenv("SMTP_USERNAME", "").strip() if email.provider == "smtp" else ""
    sender = smtp_user if "@" in smtp_user else config.persona.email
    domain = (args.domain or sender.rpartition("@")[2]).strip().lower().rstrip(".")
    if not args.domain and domain == "yourcompany.com":     # the template's placeholder, not yours
        print("\n  No sending address set yet (persona.email is still the example)."
              "\n  Run 'detective-leads setup', or pass your domain: detective-leads warmup yourdomain.com\n")
        raise SystemExit(1)
    if not d.DOMAIN_RE.match(domain):
        print("\n  No valid sending domain found. Pass one: detective-leads warmup yourdomain.com\n")
        raise SystemExit(1)

    async def _history():
        state = StateManager()
        await state.init_db()
        return (await state.count_outbox_sent(),
                int(await state.get_setting(BOUNCE_COUNT_KEY) or 0))

    smtp_host = os.getenv("SMTP_HOST", "").strip() if email.provider == "smtp" else ""
    print(f"\n  Deliverability check - {domain}")
    print("  " + "=" * 56)
    sections = [
        ("Authentication", [d.check_mx(domain), d.check_spf(domain),
                            d.check_dkim(domain, email.warmup.dkim_selector),
                            d.check_dmarc(domain)]),
        ("Reputation", [d.check_domain_age(domain), *d.check_domain_blocklists(domain)]
         + (d.check_ip_blocklists(smtp_host) if smtp_host else [])),
        ("Warmup & sending", [d.check_warmup(email.warmup, email.max_daily_sends,
                                             provider=email.provider),
                              _warmup_service_check(sender, email.warmup),
                              d.check_send_history(*asyncio.run(_history()))]),
    ]
    icons = {d.OK: "OK  ", d.WARN: "WARN", d.FAIL: "FAIL", d.INFO: "info"}
    failed = warned = unknown = 0
    for title, checks in sections:
        print(f"\n  {title}")
        for c in checks:
            failed += c.status == d.FAIL
            warned += c.status == d.WARN
            unknown += c.unknown and title == "Authentication"
            print(f"    [{icons[c.status]}] {c.name:<26} {c.detail}")

    print("\n  " + "=" * 56)
    if failed:
        print(f"  NOT READY - fix the {failed} FAIL item(s) before any cold email.")
    elif unknown:
        print(f"  NOT CHECKED - {unknown} authentication lookup(s) failed; run again.")
    elif warned:
        print(f"  READY WITH CAVEATS - {warned} warning(s); keep volume low.")
    else:
        print("  READY - send within today's cap and watch bounces.")
    print("\n  What DNS can't tell you (the real reputation signal):")
    print("    - Google Postmaster Tools: https://postmaster.google.com - add the domain;")
    print("      it shows Gmail's spam rate and domain reputation once you send volume.")
    print("    - Inbox placement: send one email to a seed test (mail-tester.com is free)")
    print("      and aim for 9/10+. TrulyInbox shows the warmup inbox rate, and with it")
    print("      connected (detective-leads trulyinbox connect) Detective Leads reads it into this report.")
    print("      Wait for ~95%+ inbox for a week before relying on cold sends.\n")
    if failed or unknown:
        raise SystemExit(1)


def _warmup_service_check(address: str, warmup):
    """The 'Warmup service' line: TrulyInbox's view of the mailbox, or the recommendation."""
    from sellbird import deliverability as d
    from sellbird.integrations import trulyinbox as ti
    from sellbird.state import StateManager

    async def _run():
        state = StateManager()
        await state.init_db()
        health, error = await ti.current_health(address)
        other = health is None and not error and await ti.get_choice(state) == "other"
        return d.check_warmup_service(health, warmup, error=error, other_service=other)
    return asyncio.run(_run())


def cmd_trulyinbox(args):
    """Connect TrulyInbox, record another warmup service, or show the status."""
    import getpass

    from dotenv import load_dotenv

    from sellbird import deliverability as d
    from sellbird.config import ConfigError, load_config
    from sellbird.integrations import trulyinbox as ti
    from sellbird.paths import PROJECT_ROOT
    from sellbird.state import StateManager

    load_dotenv(PROJECT_ROOT / ".env")
    try:
        config = load_config()
    except ConfigError as e:
        print(f"\n  {e}\n")
        raise SystemExit(1)
    address = ti.sending_address(config)
    warmup = config.channels.email.warmup

    async def _run():
        state = StateManager()
        await state.init_db()
        if args.trulyinbox_action == "other":
            await ti.set_choice(state, "other")
            print("\n  Noted: you use another warmup service. Detective Leads won't ask about "
                  "TrulyInbox again.\n")
            return 0
        if args.trulyinbox_action == "connect":
            print(f"\n  Connect TrulyInbox. Don't have it yet? {ti.SIGNUP_URL}")
            print("  You need Starter or higher. In TrulyInbox, open Settings > API keys and")
            print("  create a workspace key with accounts:read, warmup:read, analytics:read")
            print("  and workspace:read.\n")
            if not address:
                print(f"\n  {ti.NO_ADDRESS}\n")
                return 1
            key = getpass.getpass("  TrulyInbox API key (hidden): ").strip()
            if not key:
                print("\n  No key entered.\n")
                return 1
            workspace = ti.key_from_env()[1]
            ti.forget_rejected(key)
            try:
                client = ti.TrulyInbox(key, workspace)
                health = await client.mailbox_health(address)
            except ti.TrulyInboxError as e:
                print(f"\n  {e}\n")
                return 1
            from sellbird.dashboard import _write_env_file
            updates = {"TRULYINBOX_API_KEY": key}
            if not workspace:
                updates["TRULYINBOX_WORKSPACE_ID"] = client.workspace_id
            try:
                _write_env_file(updates)
            except OSError as e:
                print(f"\n  The key works, but Detective Leads couldn't save it to .env: {e}\n")
                return 1
            await ti.set_choice(state, "connected")
            print("\n  Connected. " + d.check_warmup_service(health, warmup).detail + "\n")
            return 0
        choice = await ti.get_choice(state)
        health, error = await ti.current_health(address)
        print(f"\n  TrulyInbox: {ti.describe_status(health, error, choice)}")
        check = d.check_warmup_service(health, warmup, error=error,
                                       other_service=choice == "other")
        print(f"  {check.detail}\n")
        return 0

    raise SystemExit(asyncio.run(_run()))


def cmd_precleared_key(args):
    """Get a free Precleared key for an email address and save it to .env.

    The same one-step key as `sellbird setup` offers, for after setup: when the
    keyless allowance runs out, or for a coding agent setting Sellbird up
    (`--email` asks nothing). The key is saved, never printed.
    """
    import os

    from dotenv import load_dotenv

    from sellbird.dashboard import _write_env_file
    from sellbird.integrations.precleared import GET_KEY_URL, create_free_key
    from sellbird.paths import PROJECT_ROOT
    from sellbird.setup import _read_env_file

    load_dotenv(PROJECT_ROOT / ".env")
    if (_read_env_file().get("PRECLEARED_API_KEY", "").strip("'\" ")
            or os.getenv("PRECLEARED_API_KEY", "").strip()):
        print("\n  You already have a Precleared key (PRECLEARED_API_KEY), so Detective Leads kept it.")
        print("  To get a new one, delete that line from .env and run this again.\n")
        raise SystemExit(0)

    enabled, country = None, ""
    try:
        from sellbird.config import load_config
        settings = load_config().compliance.precleared
        enabled = settings.enabled is True
        country = settings.sender_country if enabled else ""
    except Exception:
        pass  # only used for a hint and the key's country

    email = (args.email or "").strip()
    if not email:
        print("\n  Detective Leads can get you a free Precleared key: 100 checks a day for the")
        print("  first 14 days, then 25 a day. Precleared receives your email address")
        print("  to make the key (privacy: https://precleared.dev/privacy).")
        try:
            email = input("\n  → Email address for the key: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            raise SystemExit(1)
        if not email:
            print("\n  No email address entered.\n")
            raise SystemExit(1)

    result = create_free_key(email, country=country)
    if not result.key:
        print(f"\n  Couldn't get a key: {result.error}.")
        print(f"  You can get one at {GET_KEY_URL} and put it in .env as PRECLEARED_API_KEY.\n")
        raise SystemExit(1)
    try:
        _write_env_file({"PRECLEARED_API_KEY": result.key})
    except OSError as e:
        print(f"\n  Precleared made the key, but Detective Leads couldn't save it to .env ({e}).")
        print(f"  Fix that and run this again, or get a key at {GET_KEY_URL}.\n")
        raise SystemExit(1)
    print("\n  Done: your free Precleared key is saved in .env as PRECLEARED_API_KEY.")
    print("  It gives Detective Leads 100 checks a day for 14 days, then 25 a day.")
    if enabled is False:
        print("  The check itself is off: turn it on with `detective-leads setup` or set")
        print("  compliance.precleared.enabled: true in your config.")
    print("  If Detective Leads is running, restart it so it uses the key.\n")
    raise SystemExit(0)


def cmd_sending(args):
    """Pause/resume the sending kill switch."""
    from sellbird.state import StateManager

    async def _run():
        state = StateManager()
        await state.init_db()
        if args.sending_action == "pause":
            await state.set_setting("sending_paused", "paused manually")
            print("\n  Sending paused. Nothing will leave the outbox.\n")
        elif args.sending_action == "resume":
            await state.set_setting("sending_paused", "")
            await state.set_setting("bounce_count", "0")
            print("\n  Sending resumed (bounce counter reset).\n")
        else:
            paused = await state.get_setting("sending_paused")
            print(f"\n  Sending: {'PAUSED — ' + paused if paused else 'active'}\n")

    asyncio.run(_run())


def cmd_crm(args):
    """Link a shop CRM: connect, status, sync, disconnect (docs/crm-link.md)."""
    import getpass

    from sellbird import crm_link
    from sellbird.config import (
        _find_config_file, clean_crm_url, load_config, save_crm_settings,
    )
    from sellbird.paths import PROJECT_ROOT
    from sellbird.pidfile import loop_lock_held
    from sellbird.state import StateManager

    env_file = PROJECT_ROOT / ".env"

    def save_key(key: str) -> None:
        # Here, so that syncing works without the dashboard's packages (scripts/build-portable.sh).
        from sellbird.dashboard import _write_env_file
        _write_env_file({crm_link.KEY_ENV: key})

    async def _run() -> int:
        state = StateManager()
        await state.init_db()
        link = crm_link.CrmLink(state, env_file=env_file)
        path = _find_config_file()

        if args.crm_action == "connect":
            try:
                url = clean_crm_url(args.url)
                if not url:
                    raise ValueError("give the CRM's address")
            except ValueError as e:
                print(f"\n  {e}\n")
                return 1
            # Connecting sends every lead and the whole never-contact list, so
            # one shop's must not reach another's CRM by a slip.
            before = await state.get_setting(crm_link.CONNECTED_TO)
            if before and before != url:
                print(f"\n  This computer was connected to {before}.")
                print(f"  Its leads, emails and never-contact list would all go to {url}.")
                print("  For another shop, use a separate copy with its own data instead.")
                try:
                    same = input("  Is it the same shop, at a new address? Type yes to go on: ").strip().lower() == "yes"
                except (EOFError, KeyboardInterrupt):
                    same = False
                if not same:
                    print("\n  Nothing was changed.\n")
                    return 1
            try:
                key = getpass.getpass("\n  Link key shown by the CRM (not displayed): ").strip()
                await link.check(url, key, load_config(path))
            except (EOFError, KeyboardInterrupt):
                print("\n  Nothing was changed.\n")
                return 1
            except crm_link.LinkError as e:
                print(f"\n  {e}\n  Nothing was changed.\n")
                return 1
            print("  The CRM accepted the key.")
            print("\n  Approving from the CRM lets a signed-in person there approve a waiting email,")
            print("  which is then sent. Daily limits, quiet hours and opt-outs still apply.")
            try:
                approvals = input("  Allow email approval from the CRM? [y/N] ").strip().lower() in ("y", "yes")
            except (EOFError, KeyboardInterrupt):
                approvals = False
                print()
            save_crm_settings(path, url, approvals)
            save_key(key)
            await state.crm_reset()
            await state.set_setting(crm_link.CONNECTED_TO, url)     # kept after disconnecting
            # The CRM sends its never-contact list again.
            await state.crm_queue("resend.request", "all", {}, link._now())
            config = load_config(path)
            if not await state.confirmed_signal_codes():
                print("\n  No signal is confirmed yet, so searches asked for in the CRM can't run.")
                print("  Confirm some first: detective-leads signals --confirm free")
            if "default_country_code" not in config.texting.model_fields_set:
                print("\n  texting.default_country_code isn't set, so numbers without a country code")
                print(f"  are read as +{config.texting.default_country_code}. "
                      "Set yours under texting: in the config file.")
            print(f"\n  Connected to {url}. Approval from the CRM: {'on' if approvals else 'off'}.")
            print("  Keep `detective-leads run` (or `detective-leads crm sync --watch`) open so the two stay in step.\n")
            return 0

        if args.crm_action == "disconnect":
            save_crm_settings(path, "", False)
            if crm_link.read_key(env_file):
                save_key("")
            await state.crm_reset()
            print("\n  Disconnected. Also disconnect it in the CRM, so the old key stops working.\n")
            return 0

        config, key = link.settings()
        if args.crm_action == "sync":
            if args.all and config.crm.url and key:
                await state.crm_resend()
                await state.crm_queue("resend.request", "all", {}, link._now())
            if args.watch:
                if not (config.crm.url and key):
                    print("\n  Not connected. Run `detective-leads crm connect URL`.\n")
                    return 1
                if loop_lock_held(crm_link.lock_path(state)):
                    print("\n  Another Detective Leads is already syncing with the CRM.\n")
                    return 1
                print("\n  Syncing with the CRM. Keep this open; Ctrl+C stops it.\n")
                await crm_link.run_loop(asyncio.Event(), link)
                return 0
            problem = await crm_link.sync_once(link)
            waiting = (await state.crm_rows(
                "SELECT COUNT(*) AS n FROM crm_outbox WHERE status = 'waiting'"))[0]["n"]
            print(f"\n  {problem or 'Synced.'} {waiting} message(s) still waiting.\n")
            return 1 if problem else 0

        if not config.crm.url:
            print("\n  Not connected. Run `detective-leads crm connect URL`.\n")
            return 0
        counts = {r["status"]: r["n"] for r in await state.crm_rows(
            "SELECT status, COUNT(*) AS n FROM crm_outbox GROUP BY status")}
        print(f"\n  CRM: {config.crm.url}")
        print(f"  Key: {'saved' if key else 'missing: connect again'}")
        print(f"  Approval from the CRM: {'on' if config.crm.approvals else 'off'}")
        print(f"  Paid searches from the CRM: ${await link.spent_today(config):.2f} of "
              f"${config.crm.max_daily_spend:.2f} used today")
        print(f"  Last sync: {await state.get_setting('crm_last_sync') or 'never'}")
        print(f"  Syncing now: {'yes' if loop_lock_held(crm_link.lock_path(state)) else 'no'}")
        print(f"  Waiting to be sent: {counts.get('waiting', 0)}")
        if problem := await state.get_setting("crm_stopped") or await state.get_setting("crm_error"):
            print(f"  Problem: {problem}")
        if counts.get("rejected"):
            print(f"  Rejected by the CRM: {counts['rejected']}")
            for row in await state.crm_rows("SELECT type, reason FROM crm_outbox "
                                            "WHERE status = 'rejected' ORDER BY seq DESC LIMIT 5"):
                print(f"    {row['type']}: {row['reason']}")
        print()
        return 0

    code = asyncio.run(_run())
    if code:
        raise SystemExit(code)


def _carry_over_from_harvey():
    """Move a Harvey-era install's files to their new names and say so once."""
    import sellbird
    from sellbird.legacy import migrate_files
    notes = migrate_files()
    if sellbird.LEGACY_ENV:
        notes.append("Using your HARVEY_* settings as "
                     + ", ".join(sellbird.LEGACY_ENV)
                     + ". Rename them when convenient.")
    for note in notes:
        print(f"Detective Leads (formerly Harvey): {note}", file=sys.stderr)


def cmd_import(args):
    """Bring a CSV of people in. They land in People; nobody is emailed."""
    from pathlib import Path

    from sellbird import importer
    from sellbird.config import load_env
    from sellbird.integrations.email_finder import verify_published_address
    from sellbird.state import StateManager
    from sellbird.textio import read_user_text

    path = Path(args.file).expanduser()
    if not path.is_file():
        print(f"\n  No such file: {path}\n")
        sys.exit(1)
    people, problems = importer.read_rows(read_user_text(path))
    for line in problems[:20]:
        print(f"  {line}")
    if len(problems) > 20:
        print(f"  ...and {len(problems) - 20} more rows left out.")
    if not people:
        print("\n  Nothing to import.\n")
        sys.exit(1)

    async def _run():
        state = StateManager()
        await state.init_db()
        env = load_env()

        async def check(email: str) -> str:
            return await verify_published_address(email, env)

        return await importer.import_people(
            state, people, check=None if args.no_check else check, dry_run=args.dry_run)

    counts = asyncio.run(_run())
    verb = "Would add" if args.dry_run else "Added"
    print(f"\n  {verb} {counts['added']} of {len(people)} people.")
    if not args.dry_run and counts["added"]:
        print(f"    {counts['verified']} verified, {counts['risky']} catch-all, "
              f"{counts['guess']} not checked (a guess is never sent to)")
    for key, words in (("already_here", "already in People"),
                       ("never_email", "on your never-email list, left out"),
                       ("invalid", "address does not exist, left out")):
        if counts[key]:
            print(f"    {counts[key]} {words}")
    print("  Nobody was emailed. They are in People with the source \"import\".\n")


def cmd_suppressions(args):
    """See, add or remove suppressed addresses and domains. Removing is yours alone."""
    from sellbird.state import StateManager

    async def _run():
        state = StateManager()
        await state.init_db()
        if args.suppression_action == "add":
            kind = "domain" if "@" not in args.value else "address"
            try:
                added = await state.add_suppression(kind, args.value, "manual", source="cli")
            except ValueError:
                print(f"\n  That isn't an email address or a domain: {args.value}\n")
                return 1
            key = state.suppression_key(kind, args.value)
            print(f"\n  {'Suppressed' if added else 'Already suppressed'}: {key} ({kind}).\n")
        elif args.suppression_action == "remove":
            if await state.remove_suppression(args.value):
                print("\n  Removed. Detective Leads may email them again.\n")
            else:
                print(f"\n  No suppression with id {args.value}. Run `detective-leads suppressions` to see ids.\n")
                return 1
        else:
            rows = await state.list_suppressions(limit=1000)
            if not rows:
                print("\n  Nobody is suppressed.\n")
            for r in rows:
                print(f"  {r['id']}  {r['kind']:<7} {r['value']:<40} {r['reason']:<10} {r['created_at']}")
        return 0

    code = asyncio.run(_run())
    if code:
        sys.exit(code)


def cmd_leads(args):
    """Leads that came to you: list them, or add one by hand."""
    from sellbird import leads
    from sellbird.config import load_config
    from sellbird.state import StateManager

    async def _run():
        state = StateManager()
        await state.init_db()
        if args.lead_action == "add":
            try:
                config = load_config()
            except Exception:
                config = None
            return await leads.add_lead(
                state, config, email=args.email, phone=args.phone, name=args.name, company=args.company,
                message=args.message, form_name=args.form, source=args.source, via="cli")
        return await state.get_leads(limit=args.limit)

    result = asyncio.run(_run())
    if args.lead_action == "add":
        print(f"\n  {result['message']}\n")
        if not result["success"]:
            sys.exit(1)
        return
    if not result:
        print("\n  No leads yet. Add one with 'detective-leads leads add --email ...', or point your form\n"
              "  tool's notification emails at an inbox Detective Leads reads (docs/inbound-leads.md).\n")
        return
    words = {"pending_review": "answer waits for you", "approved": "answer approved", "sent": "answered",
             "rejected": "answer rejected", "cancelled": "answer cancelled"}
    print(f"\n  {len(result)} lead(s), newest first:\n")
    for lead in result:
        who = lead["name"] or " ".join(x for x in (lead.get("first_name"), lead.get("last_name")) if x) \
            or lead["email"] or lead["phone"] or "(nobody found)"
        state_ = words.get(lead.get("answer_status") or "", "") or {
            "unreadable": "could not be read", "held": "held", "dismissed": "set aside"}.get(lead["status"], "no answer yet")
        print(f"  {str(lead['created_at'])[:16]}  {leads.source_label(lead['source']):<9} {who[:40]:<40} {state_}")
    print()


def cmd_mentions(args):
    """Brand mentions: list what was found, watch a term, or check now."""
    from sellbird import mentions
    from sellbird.config import load_config, load_env
    from sellbird.state import StateManager

    async def _run():
        state = StateManager()
        await state.init_db()
        load_env()
        if args.mention_action == "watch":
            return await mentions.add_watch(state, args.term, args.kind, by="you")
        if args.mention_action == "check":
            wait = await mentions.minutes_until_allowed(state)
            if wait:
                return {"success": False, "message": f"A check ran a moment ago. Try again in {wait} minute(s)."}
            if not await state.get_mention_watches(active_only=True):
                return {"success": False, "message": "Nothing is being watched. Add a term: detective-leads mentions watch \"Your Company\""}
            return {"success": True, **await mentions.check(state, load_config())}
        return {"watches": await state.get_mention_watches(), "mentions": await state.get_mentions(limit=args.limit)}

    result = asyncio.run(_run())
    if args.mention_action == "watch":
        print(f"\n  {result['message']}\n")
        sys.exit(0 if result["success"] else 1)
    if args.mention_action == "check":
        if not result["success"]:
            print(f"\n  {result['message']}\n")
            sys.exit(1)
        print(f"\n  {result['found']} new mention(s) from {result['searches']} search(es).")
        for line in result["skipped"]:
            print(f"    Skipped {line}")
        for line in result["problems"]:
            print(f"    Failed  {line}")
        print()
        return
    watches = result["watches"]
    if not watches:
        print("\n  Nothing is being watched. Start with your own name:\n"
              "    detective-leads mentions watch \"Your Company\"\n  See docs/mentions.md.\n")
        return
    print("\n  Watching:")
    for w in watches:
        print(f"    {'on ' if w['active'] else 'off'}  {mentions.WATCH_KIND_WORDS.get(w['kind'], w['kind']):<22} {w['term']}")
    print(f"\n  {len(result['mentions'])} mention(s), newest first:\n")
    for m in result["mentions"]:
        print(f"  {str(m['found_at'])[:16]}  {m['status']:<8} {mentions.SOURCES.get(m['source'], {}).get('label', m['source']):<14} "
              f"{(m['title'] or m['body'])[:60]}")
        print(f"                    {m['url']}")
    print()


def cmd_social(args):
    """Social playbooks and post drafts: list, switch a playbook, approve or skip a post."""
    from sellbird import social
    from sellbird.state import StateManager

    async def _run():
        state = StateManager()
        await state.init_db()
        if args.social_action in ("on", "off"):
            return await social.set_active(state, args.target, args.social_action == "on")
        if args.social_action == "approve":
            return await social.approve(state, args.target)
        if args.social_action == "skip":
            return await social.skip(state, args.target)
        return await social.overview(state)

    result = asyncio.run(_run())
    if args.social_action != "list":
        if not result["success"]:
            print(f"\n  {result['message']}\n")
            sys.exit(1)
        print("\n  " + (result.get("message") or "Done.") + "\n")
        return
    print("\n  Playbooks:")
    for book in result["playbooks"]:
        print(f"    {'on ' if book['active'] else 'off'}  {book['key']:<22} {book['name']}  ({', '.join(book['platforms'])})")
    for title, key in (("Waiting for you", "waiting"), ("Approved, not posted yet", "approved")):
        if result[key]:
            print(f"\n  {title}:")
            for post in result[key]:
                print(f"    {post['id']}  {post['platform_label']:<10} {post['body'][:70]!r}")
    print("\n  detective-leads social on|off PLAYBOOK   ·   detective-leads social approve|skip POST_ID")
    print("  Detective Leads posts nothing itself. See docs/social.md.\n")


def cmd_recommended(args):
    """The service Sellbird recommends for each job, with its link."""
    from sellbird import recommended

    print("\n  What Detective Leads recommends, one service per job. Every job has a free way too.")
    for name in recommended.JOBS:
        j = recommended.job(name)
        print(f"\n  {j['label']}")
        if j["free"]:
            print(f"    Free: {j['free']}")
        print(f"    Recommended: {j['name']}. {j['why']}")
        print(f"    {j['url']}")
    print()


def main():
    from sellbird.textio import utf8_stdio
    utf8_stdio()
    from sellbird.paths import PROJECT_ROOT
    project_root = str(PROJECT_ROOT)

    parser = argparse.ArgumentParser(
        prog="detective-leads",
        description="Detective Leads — the open-source outreach platform. Make the first move.",
    )
    subparsers = parser.add_subparsers(dest="command")

    # sellbird install
    sub = subparsers.add_parser("install", help="Install dependencies")
    sub.set_defaults(func=cmd_install)

    # sellbird setup
    sub = subparsers.add_parser("setup", help="Run the interactive setup wizard")
    sub.set_defaults(func=cmd_setup)

    # sellbird run
    sub = subparsers.add_parser("run", help="Start Detective Leads' heartbeat loop")
    sub.set_defaults(func=cmd_run)

    # sellbird train <url>
    sub = subparsers.add_parser("train", help="Train Detective Leads on a website")
    sub.add_argument("url", help="Website URL to crawl and learn from")
    sub.add_argument(
        "max_pages",
        nargs="?",
        type=int,
        default=100,
        help="Max pages to crawl (default: 100)",
    )
    sub.add_argument(
        "--provider", choices=["claude", "codex"], default=None,
        help="Subscription to think with (default: the one in your config, else claude)",
    )
    sub.add_argument("--model", default=None, help="Model for this provider (default: provider default)")
    sub.add_argument(
        "--reasoning-effort", default=None,
        help="Codex reasoning effort (minimal/low/medium/high/xhigh)",
    )
    sub.set_defaults(func=cmd_train)

    # sellbird dashboard
    sub = subparsers.add_parser("dashboard", help="Open the web dashboard")
    sub.add_argument("--host", default="127.0.0.1",
                     help="Loopback address to listen on (default: 127.0.0.1; "
                          "other addresses are refused)")
    sub.add_argument("--port", type=int, default=5555, help="Port (default: 5555)")
    sub.add_argument("--url", action="store_true",
                     help="Print the unlock link (with its token) and exit")
    sub.set_defaults(func=cmd_dashboard)

    # sellbird status
    sub = subparsers.add_parser("status", help="Show pipeline status")
    sub.add_argument(
        "--check", action="store_true",
        help="Also check the configured brain now (Codex: CLI version, isolation "
             "and login; Claude: CLI isolation flags; no model call)",
    )
    sub.set_defaults(func=cmd_status)

    # sellbird export
    sub = subparsers.add_parser(
        "export", help="Export prospects as a sequencer-ready CSV"
    )
    sub.add_argument("--out", default="prospects.csv", help="Output file (default: prospects.csv)")
    sub.add_argument(
        "--email-status", default="",
        help="Comma-separated statuses to include (default: verified,risky)",
    )
    sub.add_argument("--min-score", type=int, default=0, help="Minimum ICP score")
    sub.add_argument("--status", default="", help="Comma-separated pipeline statuses (e.g. new,queued); opted-out contacts stay excluded")
    sub.add_argument("--all", action="store_true", help="Export the raw list without filters, including opted-out contacts (not for outreach)")
    sub.set_defaults(func=cmd_export)

    # sellbird companies
    sub = subparsers.add_parser(
        "companies", help="Export the company register: every company, why it fits, and why it wasn't contacted"
    )
    sub.add_argument("--out", default="", help="Output file (default: data/exports/company-register-<date>.csv)")
    sub.set_defaults(func=cmd_companies)

    # sellbird calls
    sub = subparsers.add_parser(
        "calls", help="Businesses to call or write to, phone-only ones included (contacts nobody)")
    calls = sub.add_subparsers(dest="calls_action", required=True)
    p = calls.add_parser("open", help="Open the call list in your browser: leads, results and drafts")
    p.add_argument("--port", type=int, default=3636, help="Port (default: 3636)")
    p.add_argument("--phone", action="store_true",
                   help="Also give a private link for a phone on your Tailscale network (asks first)")
    calls.add_parser("phone-reset", help="Replace the phone link, so the old one stops working at once")
    action = calls.add_parser("add", help="Add businesses from a CSV; one already here is not added twice")
    action.add_argument("file", help="Columns: name, type, area, website, phone, email, source "
                                     "(the page the contact is on), reason")
    action = calls.add_parser("read", help="Read their websites for published phones, emails and how they take enquiries")
    action.add_argument("--again", action="store_true", help="Also read the ones already read")
    action = calls.add_parser("list", help="Write the call list as a spreadsheet, saving the outcomes typed into the last one")
    action.add_argument("--out", default="", help="Output file (default: data/exports/call-list.csv)")
    action.add_argument("--all", action="store_true", help="Also list businesses that are missing something")
    action = calls.add_parser("remind", help="Show the follow-up reminder email; nothing is sent without --send")
    action.add_argument("--send", action="store_true",
                        help="Send it now to the configured addresses (today's automatic one still goes)")
    sub.set_defaults(func=cmd_calls)

    # sellbird gmail auth|test
    sub = subparsers.add_parser("gmail", help="Gmail provider setup")
    sub.add_argument("gmail_action", choices=["auth", "test"],
                     help="auth: one-time OAuth; test: verify connection")
    sub.set_defaults(func=cmd_gmail)

    # sellbird microsoft auth|test
    sub = subparsers.add_parser("microsoft", help="Microsoft 365 provider setup")
    sub.add_argument("microsoft_action", choices=["auth", "test"],
                     help="auth: one-time sign-in; test: verify connection")
    sub.set_defaults(func=cmd_microsoft)

    # sellbird outbox
    sub = subparsers.add_parser("outbox", help="Review/approve queued emails")
    sub.add_argument("--approve", metavar="ID", default="", help="Approve one item")
    sub.add_argument("--approve-all", action="store_true", help="Approve all pending")
    sub.add_argument("--reject", metavar="ID", default="", help="Reject one item")
    sub.set_defaults(func=cmd_outbox)

    # sellbird sending pause|resume|status
    sub = subparsers.add_parser("discover", help="Find businesses matching your ICP")
    sub.add_argument("--provider", default="osm",
                     help="Discovery provider (default: osm — free, no account)")
    sub.add_argument("--providers", action="store_true",
                     help="List every provider with cost and setup, then exit")
    sub.add_argument("--estimate", action="store_true",
                     help="Print projected spend and exit without calling anything")
    sub.add_argument("--city", default="",
                     help='Semicolon-separated cities, e.g. "Denver, CO;Dallas, TX" '
                          '(default: icp.geography)')
    sub.add_argument("--depth", type=int, default=30,
                     help="SERP depth (default: 30 — depth 100 costs 10x since Sept 2025)")
    sub.add_argument("--limit", type=int, default=100,
                     help="Max records per query (default: 100)")
    sub.add_argument("--max-spend", type=float, default=1.0,
                     help="Hard cap in dollars (default: 1.00)")
    sub.add_argument("--preset", default="", choices=["", "yc", "hiring", "accelerator", "funding"],
                     help="A built-in search instead of your ICP's industries "
                          "(each needs a search provider like tinyfish, serper or dataforseo_serp). "
                          "yc: startups whose own site says they're YC-backed; "
                          "hiring: companies whose own careers pages list one of "
                          "your hiring_signals roles (else ICP titles); "
                          "accelerator: ones backed by Techstars, Antler, EF, SPC, 500 Global, "
                          "Neo, AI Grant, a16z speedrun or Plug and Play; "
                          "funding: companies announcing a raise on their own site in the last 18 months")
    sub.add_argument("--no-profile", action="store_true",
                     help="Don't profile what was found (profiling is free)")
    sub.set_defaults(func=cmd_discover)

    sub = subparsers.add_parser(
        "profile", help="Read discovered companies' websites (free, no Claude)")
    sub.add_argument("--limit", type=int, default=200,
                     help="Max sites to read (default: 200)")
    sub.add_argument("--stale-days", type=int, default=90,
                     help="Re-read a site after this many days (default: 90)")
    sub.set_defaults(func=cmd_profile)

    sub = subparsers.add_parser(
        "signals", help="Review/confirm which signals Detective Leads prospects against")
    sub.add_argument("--confirm", metavar="CODES", default="",
                     help="Comma-separated codes to confirm ('all' or 'free' accepted)")
    sub.add_argument("--reject", metavar="CODES", default="",
                     help="Comma-separated codes to turn off")
    sub.set_defaults(func=cmd_signals)

    sub = subparsers.add_parser(
        "retry-writes", help="Retry prospects the Writer couldn't write an email for")
    sub.add_argument("--no-tip", action="store_true",
                     help="Retry the prospects writer.require_tip skipped (status no_tip) instead")
    sub.set_defaults(func=cmd_retry_writes)

    sub = subparsers.add_parser("sending", help="Kill switch: pause/resume sending")
    sub.add_argument("sending_action", nargs="?", default="status",
                     choices=["pause", "resume", "status"])
    sub.set_defaults(func=cmd_sending)

    sub = subparsers.add_parser(
        "warmup", help="Check if your sending domain is set up and warmed up for cold email")
    sub.add_argument("domain", nargs="?", default="",
                     help="Domain to check (default: your sending mailbox's domain)")
    sub.set_defaults(func=cmd_warmup)

    sub = subparsers.add_parser(
        "trulyinbox", help="Warmup service: connect TrulyInbox so Detective Leads can read the inbox rate")
    sub.add_argument("trulyinbox_action", nargs="?", default="status",
                     choices=["status", "connect", "other"],
                     help="connect a key, 'other' if you use another warmup service, "
                          "or show the status (default)")
    sub.set_defaults(func=cmd_trulyinbox)

    sub = subparsers.add_parser(
        "precleared-key",
        help="Get a free Precleared key for the cold-email check and save it to .env")
    sub.add_argument("--email", default="",
                     help="Email address for the key (asked if not given)")
    sub.set_defaults(func=cmd_precleared_key)

    # sellbird usage
    sub = subparsers.add_parser("usage", help="Show brain usage and quota (Claude or Codex)")
    sub.add_argument("--days", type=int, default=30, help="Breakdown window (default: 30)")
    sub.set_defaults(func=cmd_usage)

    sub = subparsers.add_parser(
        "mcp", help="MCP server for your coding agent (launched by it, over stdio)")
    sub.add_argument("mcp_action", nargs="?", choices=["install", "uninstall"],
                     help="Add or remove the server in your coding agent's config")
    sub.add_argument("client", nargs="?", choices=["claude", "claude-desktop", "codex"],
                     help="Which agent (default: Claude Code only; detective-leads connect does all)")
    sub.add_argument("--print", dest="print_config", action="store_true",
                     help="Print the config to add by hand; change nothing")
    sub.add_argument("--yes", action="store_true", help="Apply without asking")
    sub.set_defaults(func=cmd_mcp)

    sub = subparsers.add_parser(
        "connect", help="Add Detective Leads to Claude Code, Claude desktop and Codex in one step")
    sub.add_argument("agent", nargs="?", choices=["claude", "claude-desktop", "codex"],
                     help="Just this one (default: every agent found here)")
    sub.add_argument("--remove", action="store_true", help="Take Detective Leads out again")
    sub.add_argument("--yes", action="store_true", help="Apply without asking")
    sub.set_defaults(func=cmd_connect)

    from sellbird.inbox_cli import register as register_inboxes
    register_inboxes(subparsers)

    from sellbird import desktop_cli
    desktop_cli.register_desktop_commands(subparsers)
    desktop_cli.register(subparsers)

    sub = subparsers.add_parser("import", help="Bring your own list in from a CSV (emails nobody)")
    sub.add_argument("file", help="A CSV with a header row; one column must be email")
    sub.add_argument("--no-check", action="store_true",
                     help="Skip checking each address; every one stays a guess and is never sent to")
    sub.add_argument("--dry-run", action="store_true", help="Count what would be added; change nothing")
    sub.set_defaults(func=cmd_import)

    sub = subparsers.add_parser("leads", help="Leads that came to you; 'leads add' records one (emails nobody)")
    sub.add_argument("lead_action", nargs="?", default="list", choices=["list", "add"])
    sub.add_argument("--email", default="")
    sub.add_argument("--phone", default="")
    sub.add_argument("--name", default="")
    sub.add_argument("--company", default="")
    sub.add_argument("--message", default="", help="What they said or asked")
    sub.add_argument("--form", default="", help="The form or place they came from")
    sub.add_argument("--source", default="form", choices=["form", "call", "text", "mention", "referral", "other"])
    sub.add_argument("--limit", type=int, default=50)
    sub.set_defaults(func=cmd_leads)

    sub = subparsers.add_parser("mentions", help="Brand mentions: what was found; 'watch TERM' adds a term; 'check' searches now")
    sub.add_argument("mention_action", nargs="?", default="list", choices=["list", "watch", "check"])
    sub.add_argument("term", nargs="?", default="", help="watch: the name or phrase to look for")
    sub.add_argument("--kind", default="brand", choices=["brand", "competitor", "topic"])
    sub.add_argument("--limit", type=int, default=30)
    sub.set_defaults(func=cmd_mentions)

    sub = subparsers.add_parser("social", help="Social playbooks and post drafts; on|off PLAYBOOK, approve|skip POST_ID")
    sub.add_argument("social_action", nargs="?", default="list", choices=["list", "on", "off", "approve", "skip"])
    sub.add_argument("target", nargs="?", default="", help="A playbook's key, or a post's id")
    sub.set_defaults(func=cmd_social)

    sub = subparsers.add_parser("crm", help="Link a shop CRM: leads and drafts go there, searches and approvals come back")
    crm = sub.add_subparsers(dest="crm_action", required=True)
    action = crm.add_parser("connect", help="Pair with a CRM; asks for its key without showing it")
    action.add_argument("url", help="The CRM's address, e.g. https://crm.example.com")
    crm.add_parser("status", help="Whether it is connected, and what is waiting")
    action = crm.add_parser("sync", help="Sync once now")
    action.add_argument("--watch", action="store_true", help="Keep syncing until Ctrl+C (without 'detective-leads run')")
    action.add_argument("--all", action="store_true",
                        help="Send everything again, and ask the CRM for its never-contact list")
    crm.add_parser("disconnect", help="Forget the CRM and its key")
    sub.set_defaults(func=cmd_crm)

    sub = subparsers.add_parser("recommended", help="The service Detective Leads recommends for each job, with its link")
    sub.set_defaults(func=cmd_recommended)

    sub = subparsers.add_parser("suppressions", help="Addresses and domains Detective Leads never emails")
    sub.add_argument("suppression_action", nargs="?", default="list", choices=["list", "add", "remove"])
    sub.add_argument("value", nargs="?", default="", help="add: an address or domain; remove: its id")
    sub.set_defaults(func=cmd_suppressions)

    # Commands that installed extensions add (sellbird.extensions). A name the
    # built-in CLI already uses is refused, so an extension never hides one.
    from sellbird import extensions
    for name, (help_text, configure) in extensions.registry().cli_commands.items():
        if name in subparsers.choices:
            raise extensions.ExtensionError(
                f"an extension's command {name!r} clashes with a built-in command")
        sub = subparsers.add_parser(name, help=help_text)
        sub.set_defaults(func=configure(sub))

    args = parser.parse_args()
    _carry_over_from_harvey()
    args._project_root = project_root

    # Fill the home folder before any command. Silent: a command's stdout may
    # be a protocol or a file. A failure is one stderr line, and the command
    # still runs where it can.
    from sellbird import home
    from sellbird.paths import PROJECT_ROOT as home_root
    try:
        home.seed_home(home_root, home.bundled_defaults())
    except Exception as e:
        reason = (e.strerror if isinstance(e, OSError) else None) or type(e).__name__
        print(f"  Could not prepare the home folder {home_root}: {reason}", file=sys.stderr)

    if args.command is None:
        parser.print_help()
        print("\n  Quick start:")
        print("    detective-leads install   — Install dependencies")
        print("    detective-leads setup     — Configure Detective Leads (first time)")
        print("    detective-leads run       — Start closing deals")
        print("    detective-leads dashboard — Open the web dashboard")
        print()
        sys.exit(0)

    try:
        args.func(args)
    except KeyboardInterrupt:
        print("\n  Interrupted. Goodbye.")
        sys.exit(130)
    except Exception as e:
        # ConfigError and friends carry actionable messages — show them
        # cleanly instead of a raw traceback.
        from sellbird.config import ConfigError

        if isinstance(e, ConfigError):
            print(f"\n  Configuration problem:\n  {e}\n")
        else:
            print(f"\n  Error running 'detective-leads {args.command}': {e}\n")
        sys.exit(1)


if __name__ == "__main__":
    main()
