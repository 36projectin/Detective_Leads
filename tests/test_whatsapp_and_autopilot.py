"""WhatsApp as a second message channel, and texting autopilot.

No test here talks to Twilio: fakes record what would have been sent."""

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from tests.test_consent_and_texts import NOON, PHONE, FakeTwilio, run, state  # noqa: F401  (fixture)
from tests.test_dashboard_signals import client  # noqa: F401  (fixture)
from sellbird import consent, state as state_module, texting
from sellbird.config import TextingConfig
from sellbird.integrations import twilio
from sellbird.state import StateManager

SID = "HX" + "0123456789abcdef" * 2
FOLLOWUP = "HX" + "f" * 32
LATER = NOON + timedelta(days=1, hours=1)


def _config(**fields):
    fields.setdefault("enabled", True)
    fields.setdefault("whatsapp", {
        "enabled": True, "first_template": SID, "first_template_variables": ["business", "sender"],
        "followup_template": FOLLOWUP, "followup_template_variables": ["{company}"]})
    return SimpleNamespace(
        texting=TextingConfig(**fields),
        persona=SimpleNamespace(name="Sam", company="Example Software", email="sam@example.com"),
        channels=SimpleNamespace(email=SimpleNamespace(link_domains=["example.org"], phone_numbers=[])),
        usage=SimpleNamespace(quiet_hours=SimpleNamespace(timezone="America/Denver")))


@pytest.fixture(autouse=True)
def _company(state):  # noqa: F811
    with sqlite3.connect(state.db_path) as conn:
        conn.execute("UPDATE prospects SET company = 'Example Roofing'")


def _yes(state, channel="whatsapp", phone=PHONE):
    run(state.add_consent(phone=phone, channel=channel, status="granted", prospect_id="p1",
                          source="form", evidence="Ticked the box on the quote form"))


def _wrote(state, at=NOON, channel="whatsapp", body="Do you do Saturdays?", sid="SMin", config=None):
    fake = FakeTwilio(inbound=[{"sid": sid, "from": PHONE, "channel": channel, "body": body,
                                "at": at.replace(tzinfo=None).isoformat()}])
    return run(texting.read_inbound(state, config or _config(), client=fake))


def _queue(state, config=None, **kw):
    kw.setdefault("channel", "sms")
    kw.setdefault("body", "" if kw.get("template") else "9:30 Saturday works.")
    return run(texting.queue_from_agent(state, config or _config(), prospect_id="p1", now=NOON, **kw))


def _approve(state, text_id):
    assert run(state.set_text_status(text_id, "approved", only_from=("pending_review",), approved_by="you"))


def _send(state, config=None, fake=None, now=NOON, **kw):
    fake = fake or FakeTwilio()
    return run(texting.send_approved(state, config or _config(), client=fake, now=now, **kw)), fake


def _row(state, result):
    return run(state.get_text(result["id"]))


# ── Consent per channel ──

@pytest.mark.parametrize("yes, others", [("sms", ("whatsapp", "call")), ("whatsapp", ("sms", "call")),
                                         ("call", ("sms", "whatsapp"))])
def test_a_yes_covers_its_own_channel_only(state, yes, others):  # noqa: F811
    _yes(state, yes)
    for channel in others:
        decision = run(consent.check(state, _config(), channel=channel, phone=PHONE, now=NOON))
        assert decision.code == consent.NO_CONSENT
    assert run(consent.check(state, _config(), channel=yes, phone=PHONE, now=NOON)).allowed


def test_a_row_is_sent_only_with_a_yes_for_its_own_channel(state):  # noqa: F811
    _yes(state, "sms")
    text_id = run(state.add_text(phone=PHONE, direction="out", body="Hi", status="approved",
                                 channel="whatsapp", template=SID, approved_by="you"))
    report, fake = _send(state)
    assert report["blocked"] == 1 and fake.sent == []
    assert "WhatsApp message" in run(state.get_text(text_id))["error"]
    call = run(state.add_text(phone=PHONE, direction="out", body="Hi", status="approved", channel="call"))
    _yes(state, "call")
    report, fake = _send(state)
    assert report["blocked"] == 1 and fake.sent == [] and run(state.get_text(call))["status"] == "blocked"


@pytest.mark.parametrize("channel", ["sms", "whatsapp"])
def test_stop_on_either_channel_revokes_every_channel(state, channel):  # noqa: F811
    for each in consent.CHANNELS:
        _yes(state, each)
    queued = [_queue(state, channel="sms"), _queue(state, channel="whatsapp", template="first")]
    assert _wrote(state, body="STOP", channel=channel)["opted_out"] == 1
    assert [_row(state, q)["status"] for q in queued] == ["cancelled", "cancelled"]
    for each in consent.CHANNELS:
        assert run(state.current_consent(PHONE, each))["status"] == "revoked"
    assert run(state.phone_blocked(PHONE)) == "opted_out"


def test_writing_to_you_is_a_yes_on_that_channel_only(state):  # noqa: F811
    _wrote(state)
    assert run(state.current_consent(PHONE, "whatsapp"))["status"] == "granted"
    assert run(state.current_consent(PHONE, "sms")) is None
    assert run(state.get_texts())[0]["channel"] == "whatsapp"


# ── Twilio ──

def test_the_whatsapp_prefix_is_not_part_of_the_number():
    assert consent.normalise_phone("whatsapp:+919876543210", "91") == "+919876543210"
    assert consent.normalise_phone("whatsapp:+13035550119", "91") == PHONE


class Http:
    def __init__(self, messages=()):
        self.calls, self.messages = [], list(messages)

    async def request(self, method, url, auth=None, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(status_code=200, json=lambda: {"sid": "SM1", "messages": self.messages})


def test_the_client_sends_whatsapp_text_and_templates():
    http = Http()
    tw = twilio.TwilioClient("ACtest", "token", whatsapp_number="whatsapp:+13035550100", http=http)
    run(tw.send(PHONE, "Hello", channel="whatsapp"))
    run(tw.send(PHONE, channel="whatsapp", content_sid=SID, variables={"1": "Example Roofing"}))
    ends = {"To": "whatsapp:" + PHONE, "From": "whatsapp:+13035550100"}
    assert http.calls[0]["data"] == {**ends, "Body": "Hello"}
    sent = http.calls[1]["data"]
    assert json.loads(sent.pop("ContentVariables")) == {"1": "Example Roofing"}
    assert sent == {**ends, "ContentSid": SID}
    with pytest.raises(twilio.TwilioError):
        run(tw.send(PHONE, "Hello"))           # no SMS sender on this one


def test_inbound_messages_are_tagged_by_their_prefix():
    messages = [{"sid": "SM1", "direction": "inbound", "from": "whatsapp:" + PHONE, "body": "a"},
                {"sid": "SM2", "direction": "inbound", "from": PHONE, "body": "b"}]
    http = Http(messages)
    tw = twilio.TwilioClient("ACtest", "token", messaging_service_sid="MGx",
                             whatsapp_number="+13035550100", http=http)
    got = run(tw.inbound_since(channel="sms"))
    assert {(m["sid"], m["from"], m["channel"]) for m in got} == {("SM1", PHONE, "whatsapp"), ("SM2", PHONE, "sms")}
    run(tw.inbound_since(channel="whatsapp"))
    assert "To" not in http.calls[0]["params"]
    assert http.calls[1]["params"]["To"] == "whatsapp:+13035550100"


def test_a_message_two_queries_return_is_recorded_once(state):  # noqa: F811
    message = {"sid": "SMsame", "from": PHONE, "channel": "whatsapp", "body": "Hi", "at": "2026-03-10T17:00:00"}

    class Both(FakeTwilio):
        async def inbound_since(self, since=None, limit=50, channel="sms"):
            return [message]

    assert run(texting.read_inbound(state, _config(), client=Both()))["received"] == 1


def test_either_channel_works_alone_and_says_what_is_missing():
    account = {"TWILIO_ACCOUNT_SID": "ACx", "TWILIO_AUTH_TOKEN": "t"}
    only_whatsapp = {**account, "TWILIO_WHATSAPP_NUMBER": "+13035550100"}
    only_sms = {**account, "TWILIO_FROM_NUMBER": "+13035550100"}
    for env, works, missing, names in ((only_whatsapp, "whatsapp", "sms", "TWILIO_FROM_NUMBER"),
                                       (only_sms, "sms", "whatsapp", "TWILIO_WHATSAPP_NUMBER")):
        made = twilio.TwilioClient.from_env(env)
        assert made.problem(works) == "" and names in made.problem(missing)
        shown = texting.status(_config(), env)
        assert shown["connected"] and shown["problem"] == ""
        assert shown["channels"][works]["ready"] and names in shown["channels"][missing]["problem"]
    assert twilio.TwilioClient.from_env(account) is None
    off = texting.status(_config(whatsapp={}), only_whatsapp)
    assert "texting.whatsapp.enabled" in off["channels"]["whatsapp"]["problem"]


def test_one_channel_failing_does_not_stop_the_other(state):  # noqa: F811
    _yes(state, "sms"), _yes(state)
    _wrote(state)
    first, second = _queue(state, channel="whatsapp"), _queue(state, channel="sms")
    _approve(state, first["id"]), _approve(state, second["id"])
    report, fake = _send(state, fake=FakeTwilio(fail="whatsapp"))
    assert (report["failed"], report["sent"]) == (1, 1)
    assert _row(state, second)["status"] == "sent"
    # A channel that can't be read leaves the other one read.
    inbound = [{"sid": "SMs", "from": PHONE, "body": "stop", "at": "2026-03-10T18:00:00"}]
    assert run(texting.read_inbound(state, _config(), client=FakeTwilio(inbound, down=("whatsapp",))))["opted_out"] == 1


def test_rows_waiting_on_one_channel_do_not_starve_the_other(state):  # noqa: F811
    _yes(state, "sms"), _yes(state)
    held = _queue(state, channel="whatsapp", template="first")
    _approve(state, held["id"])
    sms = _queue(state, channel="sms")
    _approve(state, sms["id"])
    report, _ = _send(state, fake=FakeTwilio(connected=("sms",)), limit=1)
    assert (report["sent"], report["waiting"]) == (1, 1)
    assert "whatsapp number" in _row(state, held)["error"]


# ── The 24 hours and templates ──

def test_free_text_goes_inside_the_24_hours_and_never_outside(state):  # noqa: F811
    _wrote(state)
    inside = _queue(state, channel="whatsapp")
    _approve(state, inside["id"])
    report, fake = _send(state, now=NOON + timedelta(hours=1))
    assert report["sent"] == 1
    assert fake.sent == [("whatsapp", PHONE, "9:30 Saturday works. Reply STOP to opt out.")]
    outside = _queue(state, channel="whatsapp")
    _approve(state, outside["id"])
    report, fake = _send(state, now=LATER)
    assert report["blocked"] == 1 and fake.sent == []
    assert "approved template" in _row(state, outside)["error"]


def test_a_first_text_on_each_channel_says_how_to_stop(state):  # noqa: F811
    _yes(state, "sms")
    _wrote(state)
    for channel in ("sms", "whatsapp", "sms"):
        _approve(state, _queue(state, channel=channel)["id"])
    _, fake = _send(state)
    assert ["STOP" in sent[-1] for sent in fake.sent] == [True, True, False]


def test_a_template_is_sent_as_approved_with_its_variables(state):  # noqa: F811
    _yes(state)
    queued = _queue(state, channel="whatsapp", template="auto")
    row = _row(state, queued)
    assert row["template"] == SID and "1: Example Roofing, 2: Sam" in row["body"]
    _approve(state, queued["id"])
    report, fake = _send(state, now=LATER)
    assert report["sent"] == 1
    assert fake.templates == [(SID, {"1": "Example Roofing", "2": "Sam"})]
    assert fake.sent == [("whatsapp", PHONE, "")]           # no free text with it, no added STOP line
    assert _row(state, queued)["body"] == row["body"]
    assert _row(state, _queue(state, channel="whatsapp", template="auto"))["template"] == FOLLOWUP


def test_templates_are_refused_when_they_cannot_be_filled(state):  # noqa: F811
    _yes(state), _yes(state, "sms")
    assert "first_template" in _queue(state, _config(whatsapp={"enabled": True}),
                                      channel="whatsapp", template="first")["message"]
    assert "WhatsApp only" in _queue(state, channel="sms", template="first", body="x")["message"]
    with sqlite3.connect(state.db_path) as conn:
        conn.execute("UPDATE prospects SET company = ''")
    assert "{business}" in _queue(state, channel="whatsapp", template="first")["message"]
    assert not _queue(state, channel="call")["success"]
    assert run(state.get_texts()) == []


@pytest.mark.parametrize("whatsapp, says", [
    ({"first_template": "hello"}, "not a Twilio template SID"),
    ({"first_template": SID, "first_template_variables": ["name"]}, "business, sender or company"),
    ({"followup_template_variables": ["sender"]}, "followup_template is empty"),
    ({"first_template": SID, "first_template_variables": "sender"}, "Use a list"),
])
def test_whatsapp_settings_are_checked(whatsapp, says):
    with pytest.raises(ValidationError, match=says):
        TextingConfig(whatsapp=whatsapp)


def test_autopilot_is_off_by_default():
    config = TextingConfig()
    assert config.autopilot is False and config.daily_limit == 20 and config.whatsapp.enabled is False


# ── Autopilot ──

def test_the_agent_waits_for_you_unless_autopilot_is_on(state):  # noqa: F811
    assert _queue(state)["code"] == consent.NO_CONSENT          # autopilot or not
    assert _queue(state, _config(autopilot=True))["code"] == consent.NO_CONSENT
    _yes(state, "sms")
    off = _queue(state)
    assert off["status"] == "pending_review" and _send(state)[1].sent == []
    on = _queue(state, _config(autopilot=True))
    assert on["status"] == "approved" and on["held"] == []
    row = _row(state, on)
    assert (row["approved_by"], row["drafted_by"]) == ("autopilot", "sellbird")
    report, fake = _send(state, _config(autopilot=True))
    assert report["sent"] == 1 and len(fake.sent) == 1


def test_a_draft_always_waits_even_on_autopilot(state):  # noqa: F811
    _yes(state, "sms")
    for by in ("you", "agent"):
        drafted = run(texting.draft(state, _config(autopilot=True), prospect_id="p1", body="Hello", by=by))
        assert drafted["status"] == "pending_review" and _row(state, drafted)["approved_by"] == ""
    assert _send(state, _config(autopilot=True))[1].sent == []


@pytest.mark.parametrize("body", [
    "Book here: https://elsewhere.test/pay", "Call 303-555-0177 instead", "Send a wire transfer today",
])
def test_autopilot_holds_what_a_planted_instruction_would_add(state, body):  # noqa: F811
    _yes(state, "sms")
    held = _queue(state, _config(autopilot=True), body=body)
    assert held["status"] == "pending_review" and held["held"]
    assert _row(state, held)["error"].startswith("held for your review")
    own = _queue(state, _config(autopilot=True), body="See https://example.org/times")
    assert own["status"] == "approved"


def test_autopilot_holds_a_template_filled_with_a_foreign_link(state):  # noqa: F811
    _yes(state)
    with sqlite3.connect(state.db_path) as conn:
        conn.execute("UPDATE prospects SET company = 'Visit elsewhere.test/pay'")
    held = _queue(state, _config(autopilot=True), channel="whatsapp", template="first")
    assert held["status"] == "pending_review" and held["held"]


def test_autopilot_turned_off_brings_back_what_has_not_gone(state, tmp_path):  # noqa: F811
    _yes(state, "sms")
    path = tmp_path / "sellbird.yaml"
    path.write_text("texting: {autopilot: true}\n")
    config = _config(autopilot=True)
    config._source_path = str(path)                       # a running Sellbird's config
    queued, mine = _queue(state, config), run(texting.draft(state, config, prospect_id="p1", body="Mine"))
    _approve(state, mine["id"])
    path.write_text("texting: {autopilot: false}\n")
    report, fake = _send(state, config)
    assert [sent[1] for sent in fake.sent] == ["Mine Reply STOP to opt out."] and report["sent"] == 1
    row = _row(state, queued)
    assert (row["status"], row["approved_by"]) == ("pending_review", "")
    assert "autopilot was turned off" in row["error"]
    _approve(state, queued["id"])                           # yours now: it goes
    assert _send(state, config)[0]["sent"] == 1


def test_autopilot_off_is_applied_even_while_texting_is_off(state):  # noqa: F811
    _yes(state, "sms")
    queued = _queue(state, _config(autopilot=True))
    _send(state, _config(enabled=False))
    assert _row(state, queued)["status"] == "pending_review"


def test_the_daily_limit_stops_autopilot_but_not_you(state):  # noqa: F811
    _yes(state, "sms"), _yes(state)
    config = _config(autopilot=True, daily_limit=1)
    first = _queue(state, config)
    second = _queue(state, config, channel="whatsapp", template="first")
    report, _ = _send(state, config)
    assert (report["sent"], report["waiting"]) == (1, 1)     # one limit for both channels
    assert _row(state, first)["status"] == "sent"
    assert _row(state, second)["status"] == "approved" and "daily_limit" in _row(state, second)["error"]
    mine = run(texting.draft(state, config, prospect_id="p1", body="Mine"))
    _approve(state, mine["id"])
    assert _send(state, config)[0]["sent"] == 1
    # 23:30 in Denver is still the same day; after midnight it is a new one.
    assert texting._day_start(config, NOON.replace(tzinfo=None)) == "2026-03-10T06:00:00"
    assert _send(state, config, now=NOON + timedelta(days=1))[0]["sent"] == 1


def test_a_sending_pause_holds_autopilot_and_approved_texts(state):  # noqa: F811
    _yes(state, "sms")
    config = _config(autopilot=True)
    queued = _queue(state, config)
    run(state.set_setting("sending_paused", "paused manually"))
    report, fake = _send(state, config)
    assert report["waiting"] == 1 and fake.sent == []
    assert _row(state, queued)["error"] == "sending is paused"
    run(state.set_setting("sending_paused", ""))
    assert _send(state, config)[0]["sent"] == 1


def test_taking_back_one_yes_cancels_that_channel_only(client):  # noqa: F811
    run(StateManager(str(client.db_path)).init_db())
    sm = StateManager(str(client.db_path))
    ids = {c: run(sm.add_text(phone=PHONE, direction="out", body="Hi", status="pending_review", channel=c))
           for c in consent.MESSAGE_CHANNELS}
    answer = client.post("/api/consent", json={"phone": "+1 303 555 0119", "channel": "whatsapp",
                                               "status": "revoked"})
    assert answer.status_code == 200
    assert run(sm.get_text(ids["whatsapp"]))["status"] == "cancelled"
    assert run(sm.get_text(ids["sms"]))["status"] == "pending_review"


def test_the_api_records_a_whatsapp_yes_and_its_drafts_wait(client):  # noqa: F811
    run(StateManager(str(client.db_path)).init_db())
    number = "+13035550142"
    ok = client.post("/api/consent", json={"phone": number, "channel": "whatsapp",
                                           "evidence": "Ticked the box on the quote form"})
    assert ok.json()["channel"] == "whatsapp"
    drafted = client.post("/api/texts", json={"phone": number, "channel": "whatsapp", "body": "Hello"}).json()
    assert drafted["status"] == "pending_review"
    assert client.post("/api/texts", json={"phone": number, "body": "Hello"}).status_code == 409
    approved = client.post(f"/api/texts/{drafted['id']}/approve").json()
    assert approved["status"] == "approved"
    assert run(StateManager(str(client.db_path)).get_text(drafted["id"]))["approved_by"] == "you"


# ── Existing databases ──

def test_a_v25_database_gains_the_columns_and_its_texts_stay_sms(tmp_path, monkeypatch):
    path = str(tmp_path / "old.db")
    every = state_module.MIGRATIONS
    monkeypatch.setattr(state_module, "MIGRATIONS", every[:25])
    run(StateManager(path).init_db())
    with sqlite3.connect(path) as conn:
        conn.execute("INSERT INTO texts (id, phone, direction, body, status) "
                     "VALUES ('t1', ?, 'out', 'Hi', 'approved')", (PHONE,))
    monkeypatch.setattr(state_module, "MIGRATIONS", every)
    sm = StateManager(path)
    run(sm.init_db())
    row = run(sm.get_text("t1"))
    assert (row["channel"], row["template"], row["approved_by"]) == ("sms", "", "")
    # Approved before autopilot existed means a person approved it.
    assert run(sm.requeue_autopilot_texts("x")) == 0
    with sqlite3.connect(path) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == len(every)
