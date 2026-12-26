"""When Sellbird writes on its own, what must stop it: opt-outs, replies it
hasn't taken in, what a person set, and what a model made up.

No test here talks to Twilio or a model: fakes record what would have happened."""

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from sellbird import call_list, consent, text_agent, texting
from sellbird import state as state_module
from sellbird.config import texting_autopilot
from sellbird.models.prospect import Prospect
from sellbird.state import StateManager
from tests.test_consent_and_texts import run
from tests.test_outbox_native import FakeProvider, make_handler
from tests.test_text_agent import (  # noqa: F401  (fixtures)
    ACME, BOLT, NOW, PAGE, Brain, business, cycle, fake, later, make_config, outgoing, row,
    says, state, talking, wrote, yes)

SOON = (NOW + timedelta(days=5)).isoformat(timespec="seconds")


def person(state, company_id, email, **fields):
    fields.setdefault("status", "contacted")
    return run(state.add_prospect(Prospect(first_name="Jane", email=email, company="Acme Roofing",
                                           company_id=company_id, **fields)))


def email_says(state, email, text, intent="question"):
    handler = make_handler(state, FakeProvider(), intent=intent)
    handler.config.channels.email.require_approval = True      # shared by every test: another may have left it off
    run(handler._process_reply(email, text, ""))


def queue(state, config, phone=ACME, body="Hi", **kw):
    return run(texting.queue_from_agent(state, config, phone=phone, channel="sms", body=body, **kw))


def status_of(state, queued):
    return run(state.get_text(queued["id"]))["status"]


# ── 1. Opt-outs: clear, ambiguous, and neither ──

@pytest.mark.parametrize("said", [
    "STOP", "UNSUBSCRIBE", "CANCEL", "END", "QUIT", "REVOKE", "opt out", "stop please", "STOP now thanks",
    "stop all", "cancel this", "quit it", "stop texting me", "stop messaging me", "stop contacting me",
    "stop calling me", "please stop", "don't text me", "Don’t message me again", "do not contact me",
    "lose my number", "remove me", "leave me alone", "take me off", "no thanks", "why don't you stop texting me",
    "stop texting", "Stop messaging!", "stop sending me these messages", "don't contact me on this number",
    "message mat karo", "Mujhe msg mat bhejo please", "band karo", "Please band kar do", "whatsapp band karo bhai",
    "call mat karna", "मैसेज मत भेजो", "कृपया बंद करें", "मुझे कॉल मत करो",
    "stop texting", "please stop texting me", "don't message", "do not message again", "don't call me",
    "remove my number", "message mat karo", "message karna band karo", "मैसेज भेजना बंद करो",
])
def test_a_clear_opt_out(state, fake, said):
    assert consent.opt_out_reading(said) == consent.CLEAR
    company_id = business(state, "Acme Roofing", ACME)
    yes(state, ACME)
    wrote(fake, said)
    cycle(state, make_config(agent=False))
    assert run(state.phone_blocked(ACME)) == "opted_out" and row(state, company_id)["status"] == "do not contact"


@pytest.mark.parametrize("said", [
    "Sure, Saturday works", "Haan, details bhejo", "Kal call karo", "हाँ, कल कॉल करो", "Dukaan 9 baje khulti hai",
])
def test_not_an_opt_out(state, fake, said):
    assert consent.opt_out_reading(said) == ""
    business(state, "Acme Roofing", ACME)
    yes(state, ACME)
    wrote(fake, said)
    cycle(state, make_config(agent=False))
    assert run(state.phone_blocked(ACME)) == ""
    assert run(state.current_consent(ACME, "sms"))["status"] == "granted"


@pytest.mark.parametrize("said", [
    "Stop by our office tomorrow", "Cancel my earlier order", "End of the month works", "quit my old agency",
    "don't text me at night", "don't contact me until Monday", "Do not message us now",
    "Abhi call mat karo, kal karna", "अभी मैसेज मत करो",
    "call mat karo, message karo", "please stop calling, whatsapp is better", "pdf mat bhejo, seedha price batao",
    "Can customers opt out of reminders?", "not interested, stop", "kripya humein sampark na karein", "mujhe message nahi chahiye",
    "don't stop", "can't opt out of our contract until June", "Can you please stop by at 3?",
    "Dukaan 9 baje band hoti hai", "STOP?", "stop texting me?", "sms mat karo, whatsapp karo",
    "don't message me on whatsapp", "no thanks, call me next week", "पीडीएफ मत भेजो, दाम बताओ", "message na karo", "ek minute, band karo",
])
@pytest.mark.parametrize("agent", [True, False])
def test_an_ambiguous_stop_word_holds_everything_for_a_person(state, fake, said, agent):
    assert consent.opt_out_reading(said) == consent.AMBIGUOUS
    company_id = talking(state, fake)
    config = make_config(agent=agent)
    autopilot = queue(state, config, body="One more thing")
    mine = run(texting.draft(state, config, phone=ACME, body="Mine"))
    run(state.set_text_status(mine["id"], "approved", only_from=("pending_review",), approved_by="you"))
    wrote(fake, said)
    brain = Brain(says("question"), says("question"))
    cycle(state, config, brain)
    saved = row(state, company_id)
    # Nothing permanent.
    assert run(state.phone_blocked(ACME)) == "" and saved["status"] == "not called"
    assert run(state.current_consent(ACME, "sms"))["status"] == "granted"
    # Everything waits, and a person is told.
    assert [status_of(state, q) for q in (autopilot, mine)] == ["pending_review"] * 2
    assert len(fake.sent) == 1 and "May be asking us to stop" in saved["notes"]
    assert call_list.has_come(saved["follow_up_at"])
    wrote(fake, "Hello?", ago=timedelta(seconds=1))
    cycle(state, config, brain)
    assert brain.prompts == [] and queue(state, config)["code"] == "needs_person" and len(fake.sent) == 1
    # A person acting lets Sellbird write again.
    again = run(texting.draft(state, config, phone=ACME, body="Sorry, did you want us to stop?"))
    run(state.set_text_status(again["id"], "approved", only_from=("pending_review",), approved_by="you"))
    assert queue(state, config, body="Thanks")["success"]


# ── 2. A reply Sellbird hasn't taken in ──

def test_autopilot_never_sends_over_a_newer_reply_even_with_the_agent_off(state, fake):
    business(state, "Acme Roofing", ACME)
    yes(state, ACME)
    config = make_config(agent=False)
    stale = queue(state, config)
    wrote(fake, "Who is this?", ago=timedelta(hours=1))       # their clock may be behind ours
    cycle(state, config)
    assert status_of(state, stale) == "pending_review" and fake.sent == []
    assert "they wrote back" in run(state.get_text(stale["id"]))["error"]
    fresh = queue(state, config, body="This is Sam.")           # written knowing what they said
    cycle(state, config)
    assert status_of(state, fresh) == "sent"


# ── 3. Stop before escalation, and silence after one ──

def test_a_complaint_that_says_stop_is_never_ignored(state, fake):
    said = "This is harassment. Please stop texting me."
    assert consent.opt_out_reading(said) == consent.AMBIGUOUS
    company_id = talking(state, fake)
    brain = Brain(says("question"))
    wrote(fake, said)
    cycle(state, make_config(), brain)
    assert brain.prompts == [] and queue(state, make_config())["code"] == "needs_person"
    assert call_list.has_come(row(state, company_id)["follow_up_at"]) and len(fake.sent) == 1


def test_the_agent_looks_for_a_stop_before_a_threat(state, fake, monkeypatch):
    company_id = talking(state, fake)
    monkeypatch.setattr(text_agent, "_escalates", lambda said: True)
    run(state.add_text(phone=ACME, direction="in", body="Please stop texting me.",
                       status="received", needs_agent=True))
    cycle(state, make_config(), Brain())
    assert run(state.phone_blocked(ACME)) == "opted_out" and row(state, company_id)["status"] == "do not contact"


@pytest.mark.parametrize("first, reading", [("My lawyer will hear about this", None), ("Hmm", "escalate")])
def test_after_an_escalation_the_agent_is_silent_until_a_person_acts(state, fake, first, reading):
    company_id = talking(state, fake)
    brain = Brain(*([says(reading)] if reading else []), says("question"), says("question"))
    wrote(fake, first)
    cycle(state, make_config(), brain)
    wrote(fake, "So what does it cost?", ago=timedelta(seconds=30))
    cycle(state, make_config(), brain)
    assert len(outgoing(state)) == 1 and len(brain.answers) == 2
    assert queue(state, make_config())["code"] == "needs_person"
    run(state.set_call(company_id, notes="Rang them, all fine"))
    wrote(fake, "And for how long?", ago=timedelta(seconds=1))
    cycle(state, make_config(), brain)
    assert len(outgoing(state)) == 2


# ── 4. A crash while taking a STOP in ──

def test_a_crash_during_an_opt_out_does_not_lose_it(state, fake, monkeypatch):
    business(state, "Acme Roofing", ACME)
    yes(state, ACME)
    real = texting.opt_out

    async def crash(*a, **k):
        monkeypatch.setattr(texting, "opt_out", real)
        raise RuntimeError("boom")

    monkeypatch.setattr(texting, "opt_out", crash)
    wrote(fake, "STOP")
    with pytest.raises(RuntimeError):
        cycle(state, make_config(agent=False))
    cycle(state, make_config(agent=False))
    assert run(state.phone_blocked(ACME)) == "opted_out"


# ── 5. An opt-out covers the business ──

def test_an_emailed_opt_out_blocks_every_number_without_a_call_list_row(state, fake):
    company_id = business(state, "Acme Roofing", ACME)
    person(state, company_id, "jane@acme.example")
    person(state, company_id, "bo@acme.example", phone="(303) 555-0102")
    yes(state, BOLT)
    queued = run(texting.draft(state, make_config(), phone=BOLT, body="Hi"))
    assert row(state, company_id) == {}
    email_says(state, "jane@acme.example", "Please remove me")
    assert row(state, company_id)["status"] == "do not contact"
    assert run(state.phone_blocked(ACME)) and run(state.phone_blocked(BOLT))
    assert status_of(state, queued) == "cancelled"


# ── 6. One emailed no ──

def test_an_emailed_no_does_not_end_a_colleagues_thread(state, fake):
    company_id = business(state, "Acme Roofing", ACME)
    run(state.set_call(company_id, notes="Rang once"))
    person(state, company_id, "jane@acme.example")
    person(state, company_id, "bo@acme.example")
    meeting = person(state, company_id, "max@acme.example", status="meeting")
    email_says(state, "bo@acme.example", "How does it work?")
    email_says(state, "jane@acme.example", "no", intent="not_interested")
    assert row(state, company_id)["status"] == "not interested"
    assert run(state.get_prospect(meeting)).status == "meeting"
    assert [e["status"] for e in run(state.get_outbox())] == ["pending_review"]   # Bo's answer


def test_not_interested_typed_into_the_call_app_still_stops_the_business(state):
    company_id = business(state, "Acme Roofing", ACME)
    colleague = person(state, company_id, "max@acme.example", status="meeting")
    company = run(state.get_company(company_id))
    run(call_list.save_outcome(state, company, [], {}, "not interested", ""))
    assert run(state.get_prospect(colleague)).status == "lost"


# ── 7. Autopilot turned off, or unreadable ──

def test_autopilot_turned_off_during_a_run_stops_the_next_message(state, fake, tmp_path, monkeypatch):
    for name, phone in (("Acme Roofing", ACME), ("Bolt Roofing", BOLT)):
        business(state, name, phone)
        yes(state, phone)
    path = tmp_path / "sellbird.yaml"
    path.write_text("texting: {autopilot: true}\n")
    config = make_config(agent=False)
    config._source_path = str(path)
    queued = [queue(state, config, ACME), queue(state, config, BOLT)]
    send = fake.send

    async def send_then_turn_off(*a, **k):
        path.write_text("texting: {autopilot: false}\n")
        return await send(*a, **k)

    monkeypatch.setattr(fake, "send", send_then_turn_off)
    cycle(state, config)
    assert [status_of(state, q) for q in queued] == ["sent", "pending_review"] and len(fake.sent) == 1


@pytest.mark.parametrize("text", [None, "", "texting: [", "texting: {autopilot: maybe}\n",
                                  "texting: {autopilot: }\n", "texting: 3\n"])
def test_an_autopilot_setting_that_cannot_be_read_is_off(tmp_path, text):
    path = tmp_path / "sellbird.yaml"
    if text is not None:
        path.write_text(text)
    config = make_config()                              # running with autopilot on
    config._source_path = str(path)
    assert texting_autopilot(config) is False


# ── 8. Their messages can't be read ──

def test_autopilot_waits_on_a_channel_that_could_not_be_read(state, fake):
    business(state, "Acme Roofing", ACME)
    yes(state, ACME)
    config = make_config(agent=False)
    own = queue(state, config)
    mine = run(texting.draft(state, config, phone=ACME, body="Mine"))
    run(state.set_text_status(mine["id"], "approved", only_from=("pending_review",), approved_by="you"))
    fake.down = ("sms",)
    cycle(state, config)
    assert (status_of(state, own), status_of(state, mine)) == ("approved", "sent")
    fake.down = ()
    cycle(state, config)
    assert status_of(state, own) == "sent"


# ── 9. A follow-up that was queued but not written down ──

def test_a_follow_up_is_not_queued_twice_when_saving_it_failed(state, fake, monkeypatch):
    company_id = talking(state, fake)
    wrote(fake, "Message me in two days")
    cycle(state, make_config(), Brain(says("later", follow_up_at=(NOW + timedelta(days=2)).isoformat())))
    real = call_list.save_result

    async def crash(*a, **k):
        monkeypatch.setattr(call_list, "save_result", real)
        raise RuntimeError("boom")

    monkeypatch.setattr(call_list, "save_result", crash)
    with pytest.raises(RuntimeError):
        later(state, make_config(), 3, fake)
    run(texting.send_approved(state, make_config(), client=fake, now=NOW + timedelta(days=3)))
    later(state, make_config(), 4, fake)
    assert [t["purpose"] for t in outgoing(state)].count("followup") == 1
    assert row(state, company_id)["follow_up_at"] is None


# ── 10. What a person set wins ──

def test_no_first_message_to_a_row_with_a_persons_date(state, fake):
    company_id = business(state, "Acme Roofing", ACME)
    yes(state, ACME)
    run(state.set_call(company_id, follow_up_at=SOON))
    cycle(state, make_config())
    assert outgoing(state) == []


def test_a_person_changing_the_status_ends_the_chase(state, fake):
    company_id = talking(state, fake)
    run(state.set_call(company_id, status="call back"))
    later(state, make_config(), 4, fake)
    later(state, make_config(), 9, fake)
    assert len(outgoing(state)) == 1 and row(state, company_id)["status"] == "call back"


def test_no_answer_never_replaces_a_persons_status(state, fake):
    company_id = business(state, "Acme Roofing", ACME)
    yes(state, ACME)
    run(state.set_call(company_id, status="call back"))
    cycle(state, make_config())
    later(state, make_config(), 4, fake)
    later(state, make_config(), 8, fake)
    saved = row(state, company_id)
    assert len(outgoing(state)) == 2 and saved["status"] == "call back"
    assert "No answer to two messages." in saved["notes"]


@pytest.mark.parametrize("intent", ["later", "call"])
@pytest.mark.parametrize("theirs", [{"status": "interested"}, {"follow_up_at": SOON},
                                    {"status": "interested", "follow_up_at": SOON}])
def test_asking_for_a_time_never_replaces_what_a_person_set(state, fake, intent, theirs):
    company_id = talking(state, fake)
    run(state.set_call(company_id, **theirs))
    before = row(state, company_id)
    wrote(fake, "Tomorrow at nine?")
    when = (NOW + timedelta(days=1)).isoformat(timespec="seconds")
    cycle(state, make_config(), Brain(says(intent, follow_up_at=when, summary="Asked for tomorrow.")))
    saved = row(state, company_id)
    assert (saved["status"], saved["follow_up_at"]) == (before["status"], before["follow_up_at"])
    assert "Asked for tomorrow." in saved["notes"].split("\n")[-1]


def test_statuses_and_dates_from_before_the_upgrade_count_as_a_persons(tmp_path, monkeypatch):
    path = str(tmp_path / "old.db")
    every = state_module.MIGRATIONS
    monkeypatch.setattr(state_module, "MIGRATIONS", every[:25])
    run(StateManager(path).init_db())
    with sqlite3.connect(path) as conn:
        conn.execute("INSERT INTO company_calls (company_id, status, follow_up_at, updated_at) "
                     "VALUES ('c1', 'call back', ?, '2026-01-01T00:00:00')", (SOON,))
    monkeypatch.setattr(state_module, "MIGRATIONS", every)
    run(StateManager(path).init_db())
    saved = run(StateManager(path).get_calls("c1"))["c1"]
    assert saved["status_person_at"] and saved["date_person_at"]


# ── 11. What a model made up ──

@pytest.mark.parametrize("reply", [
    "It is $49 a month.", "Plans are 2,000 rupees.", "We can take 20% off.", "I can offer a discount.",
    "You're booked for Tuesday.", "Your slot is confirmed.", "Results are guaranteed.",
    "Sirf pachas hazaar.", "It is 2k.", "Two lakh only.", "Just sau rupaye.", "कीमत ४९ रुपये है।", "दो लाख लगेंगे।",
    "Setup takes 2 days.", "It is free.", "Bilkul muft hai.", "Half price this week.", "You're set for Tuesday.",
    "See you at 5pm.",
    "Ready in one month.", "Sirf do din lagenge.",
])
def test_an_invented_price_or_promise_waits_for_you(state, fake, reply):
    company_id = talking(state, fake)
    wrote(fake, "How much?")
    cycle(state, make_config(), Brain(says("question", reply=reply)))
    assert outgoing(state)[-1]["status"] == "pending_review" and len(fake.sent) == 1
    assert "didn't go on its own" in row(state, company_id)["notes"]


@pytest.mark.parametrize("reply", [
    "It is $49 a month.", "That's 49 dollars per month.", "Someone will confirm the time.",
])
def test_a_price_from_the_product_facts_goes(state, fake, reply):
    talking(state, fake)
    config = make_config()
    config.product.pricing = "$49 per month, 10% off paid yearly"
    wrote(fake, "How much?")
    cycle(state, config, Brain(says("question", reply=reply)))
    assert outgoing(state)[-1]["status"] == "sent"


# ── 12. "I booked a time" ──

@pytest.mark.parametrize("recorded, status", [(False, "call back"), (True, "demo booked")])
def test_a_booking_claimed_by_email_is_a_demo_only_with_a_record(state, recorded, status):
    company_id = business(state, "Acme Roofing", ACME)
    run(state.set_call(company_id, notes="Rang once"))
    jane = person(state, company_id, "jane@acme.example")
    if recorded:
        run(state.record_booking(jane, by="you"))
    email_says(state, "jane@acme.example", "I booked a time for Tuesday", intent="interested")
    saved = row(state, company_id)
    assert saved["status"] == status and ("confirm it" in saved["notes"]) is not recorded
    assert run(state.get_prospect(jane)).status == "meeting"       # the Handler's own record, as before


# ── 13. A time they proposed may be said back ──

@pytest.mark.parametrize("theirs, reply, held", [
    ("Can we talk at 5pm?", "5 pm it is, someone will ring.", False),
    ("Kal 4 baje call karo", "Theek hai, 4 baje.", False),
    ("Can we talk at 5pm?", "How about 6pm?", True),
    ("Is it 3 lakh?", "Yes, 3 lakh.", True),
])
def test_only_their_own_time_is_repeated(theirs, reply, held):
    assert bool(texting.invented_claims(reply, "Pricing: $49 per month", theirs)) is held


def test_their_time_goes_back_to_them_on_its_own(state, fake):
    talking(state, fake)
    wrote(fake, "Can you ring at 5pm?")
    cycle(state, make_config(), Brain(says("call", reply="Sure, someone will ring at 5pm.")))
    assert outgoing(state)[-1]["status"] == "sent"


# ── 14. An opt-out half written down ──

def test_the_stop_comes_before_the_status_and_is_repeated(state, monkeypatch):
    company_id = business(state, "Acme Roofing", ACME)
    company = run(state.get_company(company_id))
    contacts = run(state.published_contacts())[company_id]
    real = state.block_phone

    async def crash(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr(state, "block_phone", crash)
    with pytest.raises(RuntimeError):
        run(call_list.save_outcome(state, company, contacts, {}, "do not contact", ""))
    assert row(state, company_id) == {}                       # not written down as done
    monkeypatch.setattr(state, "block_phone", real)
    run(state.set_call(company_id, status="do not contact"))  # written, the blocks never made
    old = row(state, company_id)
    assert run(call_list.save_outcome(state, company, contacts, old, "do not contact", "")) is False
    assert run(state.phone_blocked(ACME)) == "opted_out"


# ── 15. A hold covers every number of the business ──

def two_numbers(state):
    company_id = business(state, "Acme Roofing", ACME)
    run(state.add_company_contact(company_id, "phone", BOLT, PAGE))
    yes(state, ACME)
    yes(state, BOLT)
    return company_id


@pytest.mark.parametrize("said, agent, reading", [
    ("not interested, stop", False, None),
    ("My lawyer will hear about this", True, None),
    ("Hmm", True, "escalate"),
    ("Who is this", True, "unclear"),
])
def test_a_hold_on_one_number_holds_the_others(state, fake, said, agent, reading):
    company_id = two_numbers(state)
    config = make_config(agent=agent)
    other = queue(state, config, phone=BOLT)
    wrote(fake, said)
    cycle(state, config, Brain(*([says(reading)] if reading else [])))
    assert status_of(state, other) == "pending_review" and all(to != BOLT for to, _ in fake.sent)
    assert queue(state, config, phone=BOLT)["code"] == "needs_person"
    assert call_list.has_come(row(state, company_id)["follow_up_at"])
    run(state.set_call(company_id, notes="Rang them"))
    assert queue(state, config, phone=BOLT)["success"]


def test_an_unread_message_on_one_number_holds_the_others(state, fake):
    two_numbers(state)
    config = make_config()
    other = queue(state, config, phone=BOLT)
    wrote(fake, "Who is this?")
    brain = Brain()
    brain.paused_reason = "usage limit"
    cycle(state, config, brain)
    assert status_of(state, other) == "approved" and fake.sent == []
    assert "hasn't read it" in run(state.get_text(other["id"]))["error"]
    off = make_config(agent=False)
    cycle(state, off)
    assert status_of(state, other) == "pending_review" and fake.sent == []


def test_a_reply_on_another_number_ends_the_chase_and_the_follow_up(state, fake):
    company_id = two_numbers(state)
    cycle(state, make_config())                                  # the first message, to one number
    run(state.add_text(phone=BOLT, direction="in", body="Who?", status="received"))
    later(state, make_config(), 4, fake)
    later(state, make_config(), 8, fake)
    assert len(outgoing(state)) == 1 and row(state, company_id)["status"] == "not called"
    run(state.set_call(company_id, by="sellbird", status="call back", follow_up_at=NOW.isoformat(),
                       follow_up_by="agent"))
    with sqlite3.connect(state.db_path) as conn:
        conn.execute("UPDATE texts SET needs_agent = 1 WHERE direction = 'in'")
    run(text_agent.run(state, make_config(), None, now=NOW + timedelta(days=1)))
    assert len(outgoing(state)) == 1


# ── 16. One unreadable channel holds them all ──

def test_autopilot_waits_on_every_channel_when_one_cannot_be_read(state, fake):
    business(state, "Acme Roofing", ACME)
    yes(state, ACME)
    config = make_config(agent=False)
    own = queue(state, config)
    fake.down = ("whatsapp",)
    cycle(state, config)
    assert status_of(state, own) == "approved" and fake.sent == []
    fake.down = ()
    cycle(state, config)
    assert status_of(state, own) == "sent"


# ── 17. A STOP while the model is thinking ──

def test_a_stop_that_arrives_while_the_model_thinks_is_acted_on(state, fake):
    company_id = talking(state, fake)

    class Slow(Brain):
        async def think_json(self, prompt, **kwargs):
            wrote(fake, "STOP", ago=timedelta(seconds=1))
            return await super().think_json(prompt, **kwargs)

    wrote(fake, "What does it do?")
    report = cycle(state, make_config(), Slow(says("question")))
    assert len(fake.sent) == 1 and report["opted_out"] == 1 and report["received"] == 2
    assert run(state.phone_blocked(ACME)) and row(state, company_id)["status"] == "do not contact"


# ── 18. A person's status and date stay ──

@pytest.mark.parametrize("outcome", [*call_list.OUTCOME_STATUS, "escalate", "wrong_person", "unclear",
                                     "sent_followup", "not_sent", ""])
@pytest.mark.parametrize("theirs", [{"status": "no answer"}, {"follow_up_at": SOON},
                                    {"status": "interested", "follow_up_at": SOON}])
def test_only_an_opt_out_writes_over_a_person(state, outcome, theirs):
    company_id = business(state, "Acme Roofing", ACME)
    run(state.set_call(company_id, **theirs))
    before = row(state, company_id)
    run(call_list.save_result(state, make_config(), company_id, channel="SMS", summary="x", outcome=outcome,
                              follow_up_at=(NOW + timedelta(days=1)).isoformat()))
    saved = row(state, company_id)
    if outcome == "opt_out":
        assert (saved["status"], saved["follow_up_at"]) == ("do not contact", None)
        return
    for field, mark in (("status", "status_person_at"), ("follow_up_at", "date_person_at")):
        if field in theirs:
            assert (saved[field], saved[mark]) == (before[field], before[mark]) and saved[mark]


def test_a_hand_over_shows_as_due_without_moving_their_date(state):
    company_id = business(state, "Acme Roofing", ACME)
    run(state.set_call(company_id, status="interested", follow_up_at=SOON))
    config = make_config()
    run(call_list.save_result(state, config, company_id, channel="SMS", summary="Cross.", outcome="escalate",
                              now=NOW))
    assert row(state, company_id)["follow_up_at"] == SOON
    due = run(call_list.due_follow_ups(state, config, [], datetime.now(timezone.utc) + timedelta(seconds=1)))
    assert [r["business"] for r in due["overdue"]] == ["Acme Roofing"]
    run(state.set_call(company_id, notes="Rang them"))
    ready, _ = run(call_list.build(state, config, []))
    assert ready[0]["follow_up_at"] == SOON


@pytest.mark.parametrize("sent", [{"follow_up_at": None}, {"status": "call back", "notes": "Rang"}])
def test_answering_a_hand_over_in_the_app_keeps_their_date(state, tmp_path, sent):
    from starlette.testclient import TestClient
    from sellbird import call_app
    from sellbird.dashboard_auth import TokenStore
    company_id = business(state, "Acme Roofing", ACME)
    run(state.set_call(company_id, status="call back", follow_up_at=SOON))
    config = make_config()
    run(call_list.save_result(state, config, company_id, channel="SMS", summary="Cross.", outcome="escalate",
                              now=NOW))
    tokens = TokenStore(tmp_path / "token")
    app = call_app.create_app(state=state, load_config=lambda: config, drafts_file=tmp_path / "none.csv",
                              tokens=tokens)
    client = TestClient(app, base_url="http://127.0.0.1:3636",
                        headers={"Authorization": f"Bearer {tokens.get()}"})
    lead = client.get("/api/leads").json()["leads"][0]
    assert call_list.has_come(lead["follow_up_at"])
    body = dict(sent, seen={"follow_up_at": lead["follow_up_at"]})
    assert client.post(f"/api/leads/{company_id}", json=body).status_code == 200
    saved = row(state, company_id)
    assert saved["follow_up_at"] == SOON and not saved["hold_at"]
    assert client.get("/api/leads").json()["leads"][0]["follow_up_at"] == SOON


# ── 19. A spreadsheet made before the row changed ──

def test_a_stale_spreadsheet_row_is_refused_and_lifts_no_hold(state):
    company_id = business(state, "Acme Roofing", ACME)
    yes(state, ACME)
    config = make_config()
    sheet = call_list.to_csv(run(call_list.build(state, config, []))[0])
    run(state.add_text(phone=ACME, direction="in", body="stop by?", status="received", held=True))
    run(call_list.save_result(state, config, company_id, channel="SMS", summary="Read this.", outcome="unclear"))
    changed, problems = run(call_list.record(state, sheet.replace("not called,", "interested,", 1)))
    assert changed == 0 and "changed since the spreadsheet was made" in problems[0]
    assert row(state, company_id)["status"] == "not called"
    assert queue(state, config)["code"] == "needs_person"
    # A no still counts, and what was written since stays.
    noted = row(state, company_id)["notes"]
    assert run(call_list.record(state, sheet.replace("not called,", "do not contact,", 1))) == (1, [])
    assert row(state, company_id)["status"] == "do not contact" and row(state, company_id)["notes"] == noted
    assert run(state.phone_blocked(ACME))


def test_a_spreadsheet_without_the_as_saved_column_behaves_as_before(state):
    company_id = business(state, "Acme Roofing", ACME)
    bare = f"id,status,notes\n{company_id},interested,Rang\n"
    assert run(call_list.record(state, bare)) == (1, [])
