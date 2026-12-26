"""The morning email of call follow-ups: once a day, to you, never to a lead,
and never read back as a reply. Every provider here is a fake."""

import argparse
import asyncio
import json
import logging
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from sellbird import call_reminders, cli, local_leads
from sellbird.config import CallRemindersConfig, SellbirdConfig
from sellbird.integrations.mail_provider import InboundMessage, MailIdentity, SendResult
from sellbird.state import StateManager
from tests.test_send_window import BASE, _patch_heartbeat

run = asyncio.run
ZONE = "Asia/Kolkata"
OWN = "you@sender.example"
PAGE = "https://listing.example/1"


def at(day=25, hour=8, minute=0):
    return datetime(2026, 12, day, hour, minute, tzinfo=ZoneInfo(ZONE))


def config(**reminders):
    return SellbirdConfig(
        **{**BASE, "persona": {**BASE["persona"], "email": OWN},
           "icp": {**BASE["icp"], "geography": ["Springfield, IL, USA"]}},
        channels={"email": {"provider": "gmail"}},
        usage={"quiet_hours": {"timezone": ZONE}},
        call_reminders={"enabled": True, **reminders})


class Mailbox:
    identity = MailIdentity(OWN, "You")
    name = "gmail"

    def __init__(self, *outcomes):
        self.sent, self.outcomes, self.inbound = [], list(outcomes), []

    def is_configured(self):
        return True

    async def own_address(self):
        return OWN

    async def send_email(self, to, subject, body, **kwargs):
        self.sent.append((to, subject, body))
        outcome = self.outcomes.pop(0) if self.outcomes else SendResult(True, f"<m{len(self.sent)}@x.example>")
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    async def get_replies(self):
        return self.inbound

    def confirm_read(self):
        pass


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    call_reminders._said.clear()
    monkeypatch.setattr(call_reminders, "live_do_not_contact", lambda c: [])


@pytest.fixture
def mail(monkeypatch):
    box = Mailbox()
    monkeypatch.setattr(call_reminders, "get_mail_provider", lambda c, e: box)
    return box


@pytest.fixture
def state(tmp_path):
    sm = StateManager(str(tmp_path / "sellbird.db"))
    run(sm.init_db())
    return sm


def book(state, name, phone, when, notes=""):
    """A fictional lead with a follow-up time."""
    rows, _ = local_leads.read_rows(
        "name,type,area,website,phone,email,source,reason\n"
        f"{name},clinic,Springfield,,{phone},,{PAGE},why", "91")
    run(local_leads.add(state, rows, []))
    company = next(c for c in run(state.listed_companies()) if c.name == name)
    run(state.set_call(company.id, status="call back", notes=notes,
                       follow_up_at=when.astimezone(ZoneInfo("UTC")).isoformat()))


def tick(state, cfg, now, quiet=False):
    run(call_reminders.tick(state, cfg, SimpleNamespace(), quiet=quiet, now=now))


def progress(state):
    return json.loads(run(state.get_setting(call_reminders.STATE_KEY)) or "{}")


def test_sent_once_a_day_and_not_again_after_a_restart(state, mail, tmp_path):
    book(state, "Acme Clinic", "9876543210", at(24, 15), "asked for a quote")
    book(state, "Bolt Clinic", "9876543211", at(25, 16, 30))
    tick(state, config(), at(25, 7, 59))
    assert not mail.sent
    tick(state, config(), at(25, 8, 0))
    tick(state, config(), at(25, 8, 15))
    tick(StateManager(str(tmp_path / "sellbird.db")), config(), at(25, 9))
    (to, subject, body), = mail.sent
    assert (to, subject) == (OWN, "2 calls to make today")
    assert body.index("Overdue (1)") < body.index("Acme Clinic") < body.index("Due today (1)") < body.index("Bolt Clinic")
    assert "Thu 24 Dec, 15:00 | 98765 43210" in body and "Note: asked for a quote" in body
    assert "  16:30 | " in body and "token" not in body and "http" not in body
    tick(state, config(), at(26, 8))  # both are overdue by the next morning
    assert mail.sent[1][1] == "2 calls to make today"


def test_starting_late_still_sends(state, mail):
    book(state, "Acme Clinic", "9876543210", at(25, 9))
    tick(state, config(), at(25, 23, 30))
    assert mail.sent[0][1] == "1 call to make today"


def test_an_empty_day_sends_nothing_even_if_a_call_is_booked_later(state, mail):
    book(state, "Acme Clinic", "9876543210", at(26, 9))
    tick(state, config(), at(25, 8))
    book(state, "Bolt Clinic", "9876543211", at(25, 17))
    tick(state, config(), at(25, 12))
    assert not mail.sent


def test_the_day_is_the_operators_not_utc(state, mail):
    book(state, "Acme Clinic", "9876543210", at(26, 0, 30))  # 19:00 UTC on the 25th
    tick(state, config(), at(25, 8))
    assert not mail.sent
    tick(state, config(), at(26, 8))
    assert len(mail.sent) == 1


def test_quiet_hours_and_disabled_send_nothing(state, mail):
    book(state, "Acme Clinic", "9876543210", at(24, 9))
    tick(state, config(), at(25, 8), quiet=True)
    tick(state, config(enabled=False), at(25, 8))
    assert not mail.sent and not progress(state)


def test_a_refused_send_is_retried_three_times_a_day_without_logging_addresses(state, mail, caplog):
    book(state, "Acme Clinic", "9876543210", at(24, 9))
    mail.outcomes = [SendResult(False, error=f"refused {OWN} secret")] * 3
    for minute in (0, 15, 30, 45):
        tick(state, config(), at(25, 8, minute))
    assert len(mail.sent) == 3 and progress(state)["closed"]
    assert "giving up" in caplog.text and OWN not in caplog.text and "secret" not in caplog.text
    tick(state, config(), at(26, 8))
    assert len(mail.sent) == 4


@pytest.mark.parametrize("outcome", [SendResult(False, error="?", uncertain=True), RuntimeError(OWN)])
def test_a_send_that_may_have_gone_out_is_not_repeated(state, mail, outcome, caplog):
    book(state, "Acme Clinic", "9876543210", at(24, 9))
    mail.outcomes = [outcome]
    tick(state, config(), at(25, 8))
    tick(state, config(), at(25, 8, 15))
    assert len(mail.sent) == 1 and OWN not in caplog.text


def test_dying_mid_send_does_not_send_twice(state, mail):
    book(state, "Acme Clinic", "9876543210", at(24, 9))
    mail.outcomes = [KeyboardInterrupt()]
    with pytest.raises(KeyboardInterrupt):
        tick(state, config(), at(25, 8))
    tick(state, config(), at(25, 8, 15))
    assert len(mail.sent) == 1


def test_only_the_recipient_that_failed_is_retried(state, mail):
    book(state, "Acme Clinic", "9876543210", at(24, 9))
    cfg = config(to=["one@team.example", "two@team.example"])
    mail.outcomes = [SendResult(True), SendResult(False, error="no")]
    tick(state, cfg, at(25, 8))
    tick(state, cfg, at(25, 8, 15))
    assert [to for to, _, _ in mail.sent] == ["one@team.example", "two@team.example", "two@team.example"]


def test_provider_log_lines_lose_the_address(state, caplog):
    class Noisy(Mailbox):
        async def send_email(self, to, subject, body):
            logging.getLogger("sellbird.smtp").error(f"SMTP send failed to {to}: no")
            return SendResult(False, error="no")

    run(call_reminders.send(state, Noisy(), OWN, "s", "b"))
    assert "SMTP send failed to <address>" in caplog.text and OWN not in caplog.text


def test_pause_holds_it_and_nothing_is_counted_as_prospect_mail(state, mail):
    book(state, "Acme Clinic", "9876543210", at(24, 9))
    run(state.set_setting("sending_paused", "paused manually"))
    tick(state, config(), at(25, 8))
    assert not mail.sent
    run(state.set_setting("sending_paused", ""))
    tick(state, config(), at(25, 9))
    assert len(mail.sent) == 1
    assert run(state.get_outbox()) == [] and run(state.count_outbox_sent()) == 0
    summary = run(state.get_state_summary())
    assert not summary["prospects"] and not summary["open_conversations"]


def test_instantly_or_no_mailbox_says_why_once(state, monkeypatch, caplog):
    book(state, "Acme Clinic", "9876543210", at(24, 9))
    instantly = config()
    instantly.channels.email.provider = "instantly"
    tick(state, instantly, at(25, 8))
    tick(state, instantly, at(25, 9))
    monkeypatch.setattr(call_reminders, "get_mail_provider", lambda c, e: None)
    tick(state, config(), at(25, 8))
    tick(state, config(), at(25, 9))
    assert caplog.text.count("Instantly") == 1 and caplog.text.count("no mailbox") == 1


def test_untrusted_text_stays_on_its_line_and_out_of_the_subject(state, mail):
    book(state, "Acme Clinic", "9876543210", at(24, 9), "one\r\nBcc: x@evil.example\x00\u2028\u202etwo" + "z" * 300)
    tick(state, config(), at(25, 8))
    (_, subject, body), = mail.sent
    note = next(line for line in body.split("\n") if "Note:" in line)
    assert note.startswith("  Note: one Bcc: x@evil.example two") and len(note) < 135
    assert subject == "1 call to make today" and not {"\x00", "\r", "\u2028", "\u202e"} & set(body)


def test_config_defaults_and_validation():
    assert CallRemindersConfig().model_dump() == {"enabled": False, "to": [], "time": "08:00"}
    assert CallRemindersConfig(to=None, time=1020).time == "17:00"
    assert CallRemindersConfig(to="A@Team.example").to == ["a@team.example"]
    for bad in ({"to": ["not-an-address"]}, {"to": ["a@x.example\nBcc: b@x.example"]},
                {"time": "8am"}, {"time": "24:00"}):
        with pytest.raises(ValueError):
            CallRemindersConfig(**bad)


def inbound(subject, sender=OWN, **kwargs):
    return InboundMessage(provider_id=subject + sender + str(kwargs), from_email=sender,
                          subject=subject, body=kwargs.pop("body", "Please stop. Unsubscribe."), **kwargs)


def test_our_own_mail_is_not_read_back_as_a_reply_lead_or_bounce(state, mail, monkeypatch):
    from sellbird.agents.handler import BOUNCE_COUNT_KEY, Handler

    book(state, "Acme Clinic", "9876543210", at(24, 9))
    cfg = config(to=["me@team.example"])
    cfg.inbound.form_senders = [OWN]
    tick(state, cfg, at(25, 8))
    handler = Handler(brain=None, state=state, config=cfg, env=SimpleNamespace(instantly_api_key=""))
    seen = []

    async def reply(*a, **k):
        seen.append(a[0])

    async def form(*a, **k):
        seen.append("form")
        return True

    monkeypatch.setattr(handler, "_process_reply", reply)
    monkeypatch.setattr(handler, "_take_form_lead", form)
    mail.inbound = [
        inbound("1 call to make today"),
        inbound("Re: 1 call to make today", sender="me@team.example"),
        inbound("changed", message_id="<m1@x.example>"),
        inbound("Undeliverable", "mailer-daemon@x.example", is_bounce=True, in_reply_to="<m1@x.example>"),
        inbound("Undeliverable again", "mailer-daemon@x.example", is_bounce=True,
                body="Not delivered to me@team.example\nSubject: 1 call to make today"),
    ]
    assert run(handler._read_inbox(mail, None))
    assert seen == [] and run(state.get_setting(BOUNCE_COUNT_KEY, "0")) == "0"
    mail.inbound = [inbound("1 call to make today", sender="lead@acme.example")]
    run(handler._read_inbox(mail, None))
    assert seen == ["lead@acme.example"]


def test_a_leads_bounce_that_quotes_a_reminder_address_still_counts(state):
    bounce = inbound("Undeliverable", "mailer-daemon@x.example", is_bounce=True,
                     body=f"Not delivered to lead@acme.example\nFrom: {OWN}\nSubject: Your bookings")
    assert not run(call_reminders.is_own_mail(bounce, state, config(to=[OWN])))


def test_the_heartbeat_sends_it_outside_quiet_hours_even_with_the_brain_down(state, mail, monkeypatch):
    book(state, "Acme Clinic", "9876543210", at(24, 9))
    cfg = config(time="00:00")

    def beat(quiet):
        async def go():
            stop = asyncio.Event()
            main_mod = _patch_heartbeat(monkeypatch, cfg, state, [], stop)
            monkeypatch.setattr(main_mod, "in_quiet_hours", lambda c: quiet)

            async def down(self):
                return "not signed in."
            monkeypatch.setattr(main_mod.Brain, "preflight", down)
            await asyncio.wait_for(main_mod.heartbeat(stop), timeout=30)
        run(go())

    beat(True)
    assert not mail.sent
    beat(False)
    assert len(mail.sent) == 1


def remind(state, monkeypatch, send):
    monkeypatch.setattr("sellbird.state.StateManager", lambda: state)
    monkeypatch.setattr("sellbird.config.load_config", lambda: config(enabled=False))
    monkeypatch.setattr("sellbird.config.load_env", lambda: SimpleNamespace())
    cli.cmd_calls(argparse.Namespace(calls_action="remind", send=send))


def test_the_command_previews_without_sending_and_send_keeps_todays(state, mail, monkeypatch, capsys):
    book(state, "Acme Clinic", "9876543210", datetime(2020, 1, 1, 9, tzinfo=ZoneInfo(ZONE)))
    remind(state, monkeypatch, send=False)
    out = capsys.readouterr().out
    assert not mail.sent and "Subject: 1 call to make today" in out and "nothing was sent" in out
    remind(state, monkeypatch, send=True)
    assert [to for to, _, _ in mail.sent] == [OWN] and not progress(state)
    run(state.set_setting("sending_paused", "paused manually"))
    with pytest.raises(SystemExit):
        remind(state, monkeypatch, send=True)
    assert len(mail.sent) == 1
