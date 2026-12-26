"""Sellbird working texting leads by itself (``texting.agent``, off by default).

It runs each cycle between reading what arrived and sending what is approved:

1. Answers. Everything unread from one number is one turn. The model says what
   they meant and drafts a short answer; code checks every field before any of
   it is used.
2. Follow-ups on dates it set itself, and one for an unanswered first message.
3. First messages to businesses on the call list that said yes to being
   messaged.

Each result is saved to the call list (sellbird.call_list.save_result). Every
message goes through ``texting.queue_from_agent``, so it is sent only when the
consent check allows it at that moment, and by itself only with
``texting.autopilot`` on. The agent never records a yes, and it cannot phone
anyone: what came of a call made by hand is typed in by hand.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone

import pytz

from sellbird import call_list, consent, texting
from sellbird.agents.handler import _escalates, _flat
from sellbird.brain import BrainUnavailable
from sellbird.config import live_do_not_contact, operator_timezone
from sellbird.untrusted import UNTRUSTED_RULE, fence

logger = logging.getLogger("sellbird.text_agent")

# What the model may say a message meant. Nothing here books a meeting.
INTENTS = ("interested", "accepted_offer", "question", "objection", "call", "later",
           "not_interested", "unsubscribe", "wrong_person", "escalate", "unclear")
ANSWERED = ("interested", "accepted_offer", "question", "objection", "call", "later")
STARTED_BY_AGENT = ("first", "followup", "chaser", "chaser_done")   # not an answer to anything
OPEN_TO_MESSAGE = (call_list.NOT_CALLED, "no answer", "call back")
QUEUED = ("pending_review", "approved", "sending")
TRIES = 3                          # reads of one message before a person gets it
TURNS_PER_CYCLE = 10
CALL_TIMEOUT = 90                  # seconds for one model call
WORK_BUDGET = 240                  # no new answer is started after this long
STALE = timedelta(hours=48)        # older than this is not answered out of the blue
FOLLOW_UP_MAX = timedelta(days=180)
HISTORY = 12                       # earlier messages the model sees


async def run(state, config, brain=None, *, env=None, now: datetime | None = None) -> dict:
    """One cycle of the agent's work. ``now`` is timezone-aware."""
    report = {"answered": 0, "handed_over": 0, "queued": 0}
    if not texting.agent_on(config):
        return report
    now = now or datetime.now(timezone.utc)
    owners, numbers = await call_list.phone_book(state, texting._setting(config, "default_country_code", "1"))
    await _drop_closed(state, owners)
    await _answer(state, config, brain, owners, now, report)
    if await state.get_setting(texting.PAUSE_KEY):
        return report               # nothing new is started while sending is paused
    rows, _ = await call_list.build(state, config, live_do_not_contact(config))
    ready = {row["id"]: row for row in rows}      # best first, and nobody on do-not-contact
    await _follow_up(state, config, ready, owners, numbers, now, report)
    await _chase(state, config, ready, owners, numbers, now, report)
    await _first_messages(state, config, ready, owners, numbers, env, now, report)
    return report


async def _room(state, config, now: datetime) -> int:
    """How many more messages the agent may start today (texting.daily_limit)."""
    day = texting._day_start(config, texting._utc_naive(now))
    return texting._setting(config, "daily_limit", 20) - await state.count_agent_outreach(day)


async def _cancel_queued(state, item: dict, why: str) -> None:
    if await state.set_text_status(item["id"], "cancelled", only_from=("pending_review", "approved")):
        await state.update_text(item["id"], error=why)


async def _cancel_for(state, number: str, why: str) -> None:
    """Drop what the agent had waiting for a number. Your own drafts stay."""
    for item in await state.agent_texts("pending_review", "approved"):
        if item["phone"] == number:
            await _cancel_queued(state, item, why)


async def _drop_closed(state, owners: dict) -> None:
    """Someone closed the row since the agent wrote: don't send it."""
    calls = await state.get_calls()
    for item in await state.agent_texts("pending_review", "approved"):
        if item["purpose"] not in STARTED_BY_AGENT:
            continue
        statuses = {calls.get(c, {}).get("status") for c in owners.get(item["phone"], ())}
        if statuses & (call_list.CLOSED | call_list.SAID_NO):
            await _cancel_queued(state, item, "the call list says not to write now")


# ── Answers ──

async def _answer(state, config, brain, owners: dict, now: datetime, report: dict) -> None:
    waiting: dict[str, list[dict]] = {}
    for message in await state.texts_awaiting_agent():
        waiting.setdefault(message["phone"], []).append(message)
    started = time.monotonic()
    for number, messages in list(waiting.items())[:TURNS_PER_CYCLE]:
        if time.monotonic() - started > WORK_BUDGET:
            break
        try:
            await _turn(state, config, brain, owners, number, messages, now, report)
        except BrainUnavailable:
            break
        except Exception as e:
            logger.warning(f"Texting agent: could not handle a message: {type(e).__name__}")


async def _leave_for_person(state, number: str, ids: list[str], why: str, report: dict) -> None:
    await _cancel_for(state, number, "they wrote back")
    await state.hold_for_person(ids)
    await state.agent_read_texts(ids)
    await state.log_action("text_needs_you", "agent", {"text_ids": ids, "why": why})
    report["handed_over"] += 1
    logger.warning(f"Texting agent: a message waits for you in Inbound, Texts: {why}.")


async def _turn(state, config, brain, owners, number, messages, now, report) -> None:
    """Everything unread from one number, handled once."""
    ids = [m["id"] for m in messages]
    channel = messages[-1]["channel"] or "sms"
    label = texting.LABELS.get(channel, channel)
    if await state.phone_blocked(number):
        await state.agent_read_texts(ids)
        return
    said = "\n".join(m["body"] for m in messages)
    quoted = '"' + " ".join(said.split())[:120] + '"'
    # Before anything else: a complaint that also says stop is a stop.
    if any(consent.opt_out_reading(m["body"]) == consent.CLEAR for m in messages):
        await texting.opt_out(state, config, number, channel=channel, body=said,
                              person_id=await state.prospect_id_for_phone(number),
                              summary=f"Asked to stop: {quoted}")
        await state.agent_read_texts(ids)
        return
    escalated = _escalates(_flat(said))
    if escalated:
        await state.hold_for_person(ids)     # nothing more from the agent until a person acts
    companies = owners.get(number, set())
    if len(companies) != 1:
        await _leave_for_person(state, number, ids, "the number is on more than one business" if companies
                                else "the number isn't on the call list", report)
        return
    company_id = next(iter(companies))
    if escalated or await texting.held_for_person(state, config, number):
        reading = _handed(f"Needs you, not answered: {quoted}", "escalate" if escalated else "unclear")
    elif texting._utc_naive(now) - texting._utc_naive(_when(messages[-1]["created_at"], now)) > STALE:
        reading = _handed(f"Not answered, it is over two days old: {quoted}")
    else:
        if brain is None or getattr(brain, "paused_reason", ""):
            return                  # unread stays unread, and holds what was queued
        reading = await _read(state, config, brain, company_id, number, channel, messages, now)
        if reading is None:
            if getattr(brain, "paused_reason", "") or await state.count_agent_try(ids) < TRIES:
                return
            reading = _handed(f"Couldn't read their message, please answer it: {quoted}")

    await _cancel_for(state, number, "they wrote again")
    intent = reading["intent"]
    if intent == "unsubscribe":
        await texting.opt_out(state, config, number, channel=channel, body=said,
                              person_id=await state.prospect_id_for_phone(number),
                              summary=f"{reading['summary']} (asked to stop)")
        await state.agent_read_texts(ids)
        return

    row = (await state.get_calls(company_id)).get(company_id, {})
    reply = reading["reply"] if intent in ANSWERED and row.get("status") not in call_list.SAID_NO else ""
    limit = bool(reply) and await _replies_to(state, number) >= config.texting.agent.max_replies
    summary = reading["summary"]
    if intent == "call":
        summary += " (asked for a call: confirm the time with them)"
    if limit:
        summary += " (reply limit reached, so over to you)"
    hand_over = limit or (intent in ANSWERED and not reading["reply"])
    if hand_over or intent in call_list.HAND_OVER:
        await state.hold_for_person(ids)       # nothing more to the business until a person acts
    await call_list.save_result(state, config, company_id, channel=label, summary=summary, outcome=intent,
                                follow_up_at=reading["follow_up_at"], hand_over=hand_over, now=now)
    await state.agent_read_texts(ids)
    report["handed_over" if hand_over or intent in call_list.HAND_OVER else "answered"] += 1
    if not reply or limit:
        return
    queued = await texting.queue_from_agent(state, config, phone=number, channel=channel, body=reply,
                                            purpose="reply", now=now, facts=reading.get("facts", ""),
                                            theirs="\n".join(m["body"] for m in messages))
    if queued["success"]:
        report["queued"] += 1
    problem = "; ".join(queued.get("held") or []) if queued["success"] else queued["message"]
    if problem:
        await call_list.save_result(state, config, company_id, channel=label, outcome="unclear", now=now,
                                    summary=f"The answer didn't go on its own, see Inbound, Texts. {problem}")


def _handed(summary: str, intent: str = "unclear") -> dict:
    return {"intent": intent, "summary": summary, "follow_up_at": None, "reply": ""}


def _when(stored: str, fallback: datetime) -> datetime:
    try:
        return datetime.fromisoformat(stored)
    except (TypeError, ValueError):
        return fallback


async def _replies_to(state, number: str) -> int:
    return sum(t["direction"] == "out" and t["purpose"] == "reply"
               and t["status"] not in ("cancelled", "blocked", "failed") for t in await state.texts_with(number))


async def _read(state, config, brain, company_id, number, channel, messages, now) -> dict | None:
    """The model's reading of their messages, checked, or None."""
    try:
        zone = pytz.timezone(operator_timezone(config))
    except pytz.UnknownTimeZoneError:
        zone = pytz.UTC
    local = now.astimezone(zone)
    persona, product = getattr(config, "persona", None), getattr(config, "product", None)
    prompt = brain.load_prompt(
        "text_agent", now=f"{local:%A} {local.isoformat(timespec='minutes')}", timezone=str(zone),
        sender=getattr(persona, "name", ""), company=getattr(persona, "company", ""),
        channel=texting.LABELS.get(channel, channel), max_length=texting.MAX_LENGTH)
    if not prompt:
        return None
    facts = [f"{name}: {value}" for name, value in (
        ("Product", getattr(product, "name", "")), ("What it is", getattr(product, "description", "")),
        ("Pricing", getattr(product, "pricing", "")),
        ("Benefits", "; ".join(getattr(product, "key_benefits", []) or []))) if value]
    skill = brain.load_skill("product_knowledge") if hasattr(brain, "load_skill") else ""
    company = await state.get_company(company_id)
    new = {m["id"] for m in messages}
    earlier = [f"{'Them' if t['direction'] == 'in' else 'Us'}: {' '.join(t['body'].split())}"
               for t in await state.texts_with(number)
               if t["id"] not in new and (t["direction"] == "in" or t["status"] == "sent")][-HISTORY:]
    given = "\n".join(facts + ([skill] if skill else []))
    prompt = "\n\n".join([
        prompt, "PRODUCT FACTS\n" + given, UNTRUSTED_RULE,
        fence(company.name if company else "", "the business name"),
        fence("\n".join(earlier), "earlier messages"),
        fence("\n".join(m["body"] for m in messages), "their new messages")])
    try:
        data = await asyncio.wait_for(brain.think_json(
            prompt, session_id="sellbird-text-agent", agent="text_agent", task="answer_text"), CALL_TIMEOUT)
    except asyncio.TimeoutError:
        return None
    checked = _checked(data, now)
    return checked and {**checked, "facts": given}


def _checked(data, now: datetime) -> dict | None:
    """The model's answer when every field of it holds up, else None."""
    if not isinstance(data, dict):
        return None
    intent, summary, reply, at = (data.get(k) for k in ("intent", "summary", "reply", "follow_up_at"))
    if intent not in INTENTS or not isinstance(summary, str) or not summary.strip() \
            or not isinstance(reply or "", str):
        return None
    reply = texting.clean_body(reply or "")
    if len(reply) > texting.MAX_LENGTH:
        return None
    if at:
        try:
            at = call_list.follow_up_time(at)      # needs a time zone
        except ValueError:
            return None
        if not now < datetime.fromisoformat(at) <= now + FOLLOW_UP_MAX:
            return None
    return {"intent": intent, "summary": texting.clean_body(summary)[:call_list.SUMMARY_MAX],
            "follow_up_at": at or None, "reply": reply}


# ── What it starts itself ──

async def _send_later(state, config, *, number: str, channel: str, body: str, business: str,
                      purpose: str, template: str, now: datetime) -> dict:
    return await texting.queue_from_agent(
        state, config, phone=number, channel=channel, body=body, business=business, purpose=purpose,
        template=template if channel == "whatsapp" else "", now=now)


def _queued_note(queued: dict, what: str) -> str:
    return f"Queued {what}." if queued["status"] == "approved" \
        else f"Drafted {what}; it waits for your approval in Inbound, Texts."


async def _follow_up(state, config, ready, owners, numbers, now, report) -> None:
    """One message on each follow-up date the agent set and that has come."""
    for company_id, call in (await state.get_calls()).items():
        if call.get("follow_up_by") != "agent" or not call_list.has_come(call.get("follow_up_at"), now):
            continue
        row = ready.get(company_id)
        if row is None or row["status"] not in (*OPEN_TO_MESSAGE, "interested"):
            continue
        theirs = [t for n in numbers.get(company_id, []) if len(owners[n]) == 1
                  for t in await state.texts_with(n)]
        # Queued for this date already, but the list wasn't told: finish that.
        due = texting._utc_naive(datetime.fromisoformat(call["follow_up_at"]))
        done = next((t for t in theirs if t["direction"] == "out" and t["purpose"] == "followup"
                     and texting._utc_naive(_when(t["created_at"], now)) >= due), None)
        if done:
            await call_list.save_result(state, config, company_id, outcome="sent_followup", now=now,
                                        channel=texting.LABELS.get(done["channel"], done["channel"]),
                                        summary="Queued a follow-up.")
            continue
        history = [t for t in theirs if t["direction"] == "in" or t["status"] == "sent"]
        if history:
            last = max(history, key=lambda t: (t["direction"] == "in", t["created_at"]))
            number, channel = last["phone"], last["channel"] or "sms"
            if any([await state.awaits_agent(n) for n in numbers.get(company_id, [])]) or any(
                    t["direction"] == "out" and t["status"] in QUEUED for t in await state.texts_with(number)):
                continue
            if await _room(state, config, now) <= 0:
                return
            queued = await _send_later(
                state, config, number=number, channel=channel, business=row["business"], purpose="followup",
                template="auto", now=now,
                body=f"{call_list.hello(config)} Getting back to you as you asked. Is now a good time?")
        else:
            channel, queued = "sms", {"success": False, "message": "There is no message thread with them."}
        label = texting.LABELS.get(channel, channel)
        if queued["success"]:
            report["queued"] += 1
            await call_list.save_result(state, config, company_id, channel=label, outcome="sent_followup",
                                        summary=_queued_note(queued, "a follow-up"), now=now)
        else:
            await call_list.save_result(state, config, company_id, channel=label, outcome="not_sent",
                                        summary=f"Couldn't follow up, over to you. {queued['message']}", now=now)


async def _chase(state, config, ready, owners, numbers, now, report) -> None:
    """An unanswered first message gets one follow-up; after the same wait
    with still nothing, the business is "no answer". A reply, a person's own
    message or follow-up date, or their changing the status or date since the
    first message, ends it."""
    calls = await state.get_calls()
    wait = timedelta(days=config.texting.agent.follow_up_days)
    moment = texting._utc_naive(now)
    for first in await state.agent_texts("sent"):
        if first["purpose"] != "first":
            continue
        number, channel = first["phone"], first["channel"] or "sms"
        companies = owners.get(number, ())
        row = ready.get(next(iter(companies))) if len(companies) == 1 else None
        if row is None or row["status"] not in OPEN_TO_MESSAGE or row["follow_up_at"]:
            continue
        call = calls.get(row["id"], {})
        if max(call.get("status_person_at") or "", call.get("date_person_at") or "") > first["created_at"]:
            continue
        # A reply from any of the business's numbers ends it.
        history = [t for n in numbers.get(row["id"], []) for t in await state.texts_with(n)]
        if any(t["direction"] == "in" or t["drafted_by"] != "sellbird" for t in history):
            continue
        chasers = [t for t in history if t["purpose"] in ("chaser", "chaser_done")]
        last = chasers[-1] if chasers else first
        if last["purpose"] == "chaser_done" or last["status"] != "sent" \
                or moment - texting._utc_naive(_when(last["sent_at"], now)) < wait:
            continue
        label = texting.LABELS.get(channel, channel)
        if chasers:
            await call_list.save_result(state, config, row["id"], channel=label, outcome="no_answer",
                                        summary="No answer to two messages.", now=now)
            await state.update_text(last["id"], purpose="chaser_done")
            continue
        if await _room(state, config, now) <= 0:
            return
        queued = await _send_later(
            state, config, number=number, channel=channel, business=row["business"], purpose="chaser",
            template="auto", now=now,
            body=f"{call_list.hello(config)} I sent a message a few days ago. Shall I send a few details? "
                 "If not, just say so.")
        if queued["success"]:
            report["queued"] += 1
            await call_list.save_result(state, config, row["id"], channel=label, now=now,
                                        summary=_queued_note(queued, "one follow-up to the first message"))


async def _first_messages(state, config, ready, owners, numbers, env, now, report) -> None:
    """Best score first: businesses nobody has exchanged a message with that
    said yes on a channel that is ready. WhatsApp if they agreed to it, else
    SMS, never both."""
    usable = [c for c in ("whatsapp", "sms") if not texting.channel_problem(config, c, env)
              and (c != "whatsapp" or config.texting.whatsapp.first_template)]
    if not usable:
        return
    room, texted = await _room(state, config, now), await state.texted_phones()
    calls = await state.get_calls()
    for company_id, row in ready.items():
        if room <= 0:
            return
        theirs = numbers.get(company_id, [])
        if row["status"] not in OPEN_TO_MESSAGE or texted.intersection(theirs):
            continue
        # A date a person set means they have this one in hand.
        if row["follow_up_at"] and calls.get(company_id, {}).get("date_person_at"):
            continue
        for channel, number in [(c, n) for c in usable for n in theirs if len(owners[n]) == 1]:
            yes = await state.current_consent(number, channel)
            if not yes or yes["status"] != "granted":
                continue
            queued = await _send_later(
                state, config, number=number, channel=channel, business=row["business"], purpose="first",
                template="first", now=now, body=call_list._draft_message(row["business"], config))
            if not queued["success"]:
                continue
            room -= 1
            report["queued"] += 1
            texted.add(number)
            await call_list.save_result(state, config, company_id, channel=texting.LABELS[channel], now=now,
                                        summary=_queued_note(queued, "a first message"))
            break
