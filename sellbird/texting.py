"""Texts and WhatsApp messages: written, approved, checked, then sent.

The path a message takes:

    draft (you or your agent)  ->  pending_review
    you approve it             ->  approved
    the gate says yes          ->  sent through your own Twilio account
    the gate says no           ->  held, with the reason; or it waits for
                                   quiet hours to end

The gate is ``sellbird.consent.check`` and it runs at the moment of sending,
on the message's own channel, not when it was written, so a STOP that arrives
in between still wins. There is no path around it and no setting that
disables it.

A person approves, with one exception you have to turn on:
``texting.autopilot`` lets what Sellbird's own agent writes
(``queue_from_agent``) go without you. It is still held when it carries what
a planted instruction would add, it stops at ``texting.daily_limit`` a day,
and turning autopilot off brings back whatever hasn't gone. Drafts from you,
your agent or the API (``draft``) always wait.

WhatsApp takes free text only within 24 hours of their last message to you.
Outside that only an approved template goes, and a template message is
queued as one, so what you approve is what is sent.

Inbound messages are read from Twilio each cycle. STOP (and its cousins, and
a plain-words opt-out) opts the number out of every channel at once, cancels
anything queued for it and marks the business "do not contact" on the call
list. Anything that only may be asking us to stop holds the whole business
until a person acts.

What autopilot approved never goes over a reply: not after they wrote, and not
while any channel's messages can't be read.

With ``texting.agent`` on, sellbird.text_agent runs between reading and
sending: it answers, starts and follows up through ``queue_from_agent``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from datetime import datetime, time, timedelta, timezone

import pytz

from sellbird import call_list, consent
from sellbird.config import operator_timezone, texting_autopilot
from sellbird.gate import autopilot_review
from sellbird.integrations.twilio import TwilioClient, TwilioError, connection_problem

logger = logging.getLogger("sellbird.texting")

MAX_LENGTH = 640                 # four SMS segments; a text is not an email
STOP_LINE = "Reply STOP to opt out."
LAST_POLL_KEY = "texting_last_poll"          # WhatsApp adds "_whatsapp"
PAUSE_KEY = "sending_paused"                 # `sellbird sending pause`
TEMPLATES = ("", "first", "followup", "auto")
SERVICE_WINDOW = timedelta(hours=24)         # WhatsApp free text, after their last message
LABELS = {"sms": "SMS", "whatsapp": "WhatsApp"}
AGENT_TIMEOUT = 360              # the agent's share of a cycle, in seconds
AUTOPILOT = "autopilot"
AUTOPILOT_OFF = "texting autopilot was turned off, so this waits for you"
HELD = "held for your review: "

# What a model may not say on its own say-so (see invented_claims).
_WORD = re.compile(r"\d+(?:[,.]\d+)*|[$€£₹¥%]|(?:(?![\d_])[\w\u0900-\u0963\u0971-\u097f])+")
_CURRENCY = {
    "usd": "$ usd dollar dollars bucks", "eur": "€ eur euro euros", "gbp": "£ gbp pound pounds", "yen": "¥",
    "inr": "₹ inr rs rupee rupees rupaye rupay रुपये रुपए"}
_UNIT = {
    "%": "% percent", "month": "month months monthly mo mahina mahine महीना महीने", "day": "day days daily din दिन",
    "week": "week weeks weekly hafta", "year": "year years yearly annually yr saal साल", "hour": "hour hours ghante",
    "minute": "minute minutes mins", "user": "user users", "seat": "seat seats", "job": "job jobs", "k": "k",
    "hundred": "hundred sau सौ", "thousand": "thousand hazar hazaar hajar हज़ार हजार", "million": "million",
    "lakh": "lakh lakhs lac लाख", "crore": "crore crores करोड़"}
_UNITS = {word: unit for unit, words in {**_CURRENCY, **_UNIT}.items() for word in words.split()}
_NUMBER_WORDS = frozenset((
    "two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen "
    "eighteen nineteen twenty thirty forty fifty sixty seventy eighty ninety hundred hundreds thousand thousands "
    "million millions dozen teen chaar paanch panch das bees pachas pachaas sau hazar hazaar hajar lakh lakhs "
    "lac crore crores तीन चार पांच पाँच दस बीस पचास सौ हज़ार हजार लाख करोड़").split())
# Mostly not counting anything ("दो" is also "give"), unless a unit follows.
_COUNT_BEFORE_UNIT = frozenset("one ek do एक दो".split())
_TERMS = re.compile(
    r"\b(?:free|muft|discount\w*|off|half|cashback|refund\w*|waive[ds]?|complimentary|no (?:charge|cost)"
    r"|guarantee\w*|booked|confirmed|scheduled|reserved|locked in|all set|set for|pakka)\b"
    r"|मुफ्त|मुफ़्त|फ्री|छूट|गारंटी|पक्का", re.IGNORECASE)
_TIME = re.compile(r"(?<![\d$€£₹])(?:\d{1,2}(?:[:.]\d\d)?\s?(?:a\.?m\.?|p\.?m\.?|baje|o'?clock|बजे)(?!\w)"
                   r"|\d{1,2}:\d\d(?!\d))", re.IGNORECASE)
def texting_on(config) -> bool:
    return bool(getattr(getattr(config, "texting", None), "enabled", False))


def _setting(config, name: str, default):
    return getattr(getattr(config, "texting", None), name, default)


def agent_on(config) -> bool:
    return texting_on(config) and bool(getattr(_setting(config, "agent", None), "enabled", False))


def _whatsapp_on(config) -> bool:
    return bool(getattr(_setting(config, "whatsapp", None), "enabled", False))


def _utc_naive(moment: datetime | None) -> datetime:
    moment = moment or datetime.now(timezone.utc)
    return moment.astimezone(timezone.utc).replace(tzinfo=None) if moment.tzinfo else moment


def channel_problem(config, channel: str, env=None) -> str:
    """Why messages can't go on ``channel``, or '' when they can (as far as
    Twilio and the WhatsApp switch go; ``texting.enabled`` is separate)."""
    env = os.environ if env is None else env
    if channel == "whatsapp" and not _whatsapp_on(config):
        return "WhatsApp is off: set texting.whatsapp.enabled: true"
    return connection_problem(env, channel)


def status(config, env=None) -> dict:
    """What the Texting screen shows: on or off, and for each channel whether
    it is connected or what's missing."""
    env = os.environ if env is None else env
    senders = {
        "sms": env.get("TWILIO_FROM_NUMBER", "").strip() or
               ("a messaging service" if env.get("TWILIO_MESSAGING_SERVICE_SID", "").strip() else ""),
        "whatsapp": env.get("TWILIO_WHATSAPP_NUMBER", "").strip(),
    }
    channels = {}
    for channel in consent.MESSAGE_CHANNELS:
        problem = channel_problem(config, channel, env)
        channels[channel] = {"ready": not problem, "connected": not connection_problem(env, channel),
                             "problem": problem, "from": senders[channel]}
    connected = any(c["connected"] for c in channels.values())
    start, end = consent.quiet_window(config)
    return {
        "enabled": texting_on(config), "connected": connected,
        "problem": "" if connected else channels["sms"]["problem"],
        "from": senders["sms"], "channels": channels,
        "autopilot": texting_autopilot(config), "daily_limit": _setting(config, "daily_limit", 20),
        "quiet_hours": {"start": f"{start:%H:%M}", "end": f"{end:%H:%M}"},
        "inbound_counts_as_consent": bool(_setting(config, "reply_to_inbound", True)),
    }


def clean_body(body: str) -> str:
    return " ".join(str(body or "").split())


def _figures(text: str) -> set[tuple[str, tuple]]:
    """(number, the currency and unit or period words around it) for each."""
    words, found = _WORD.findall(text.lower()), set()
    for i, word in enumerate(words):
        if word[0].isdigit():      # in any script: "४९" is 49
            number = "".join(c if c == "." else str(int(c)) for c in word if c != ",").removesuffix(".00")
        elif word in _NUMBER_WORDS or (word in _COUNT_BEFORE_UNIT and i + 1 < len(words) and words[i + 1] in _UNITS):
            number = word
        else:
            continue
        units = [_UNITS[words[i - 1]]] if i and _UNITS.get(words[i - 1]) in _CURRENCY else []
        for after in words[i + 1:]:
            if after in _UNITS:
                units.append(_UNITS[after])
            elif after not in ("a", "an", "per", "each", "every", "the"):
                break
        found.add((number, tuple(units)))
    return found


def _times(text: str) -> set[str]:
    return {re.sub(r"[\s.:']", "", t.lower()) for t in _TIME.findall(text)}


def invented_claims(reply: str, facts: str, theirs: str = "") -> list[str]:
    """Why a reply the model wrote must wait for a person: a number that isn't
    in the product facts it was given, with the same unit and period, or a word
    about price terms or commitments. A time they just proposed themselves
    (``theirs``, their new messages) may be said back."""
    proposed = _times(theirs)
    unsaid = _TIME.sub(lambda m: " " if _times(m[0]) <= proposed else m[0], reply)
    new = _figures(unsaid) - _figures(facts)
    reasons = []
    if new:
        numbers = ", ".join(sorted({n for n, _ in new})[:3])
        reasons.append(f"gives a number that isn't in your product facts ({numbers})")
    term = _TERMS.search(reply)
    if term:
        reasons.append(f'says "{term[0].lower()}", a price term or a promise only you can make')
    return reasons


async def business_of(state, config, number: str) -> tuple[set, set]:
    """(the businesses a number belongs to, every number of theirs)."""
    owners, numbers = await call_list.phone_book(state, call_list.country_code(config))
    companies = owners.get(number, set())
    return companies, {number, *(n for c in companies for n in numbers.get(c, []))}


async def held_for_person(state, config, number: str) -> bool:
    """Does this number's business wait for a person before Sellbird writes to
    it again? A hold on one of its numbers covers them all."""
    companies, numbers = await business_of(state, config, number)
    return any([await state.held_for_person(n, companies) for n in numbers])


async def window_open(state, phone: str, now: datetime | None = None) -> bool:
    """May free text go to ``phone`` on WhatsApp: did they write in the last 24 hours?"""
    last = await state.last_inbound_text_at(phone, "whatsapp")
    try:
        at = _utc_naive(datetime.fromisoformat(last))
    except ValueError:
        return False
    return _utc_naive(now) - at < SERVICE_WINDOW


def _fill_template(config, person, which: str, business: str = "") -> tuple[str, dict, str]:
    """(template SID, {"1": value, ...}, why not) for "first" or "followup".
    ``business`` names one that has no person on file."""
    whatsapp = _setting(config, "whatsapp", None)
    sid = getattr(whatsapp, f"{which}_template", "")
    if not sid:
        return "", {}, f"there is no {which} template: set texting.whatsapp.{which}_template"
    persona = getattr(config, "persona", None)
    known = {"business": business or getattr(person, "company", ""), "sender": getattr(persona, "name", ""),
             "company": getattr(persona, "company", "")}
    variables = {}
    for place, name in enumerate(getattr(whatsapp, f"{which}_template_variables"), start=1):
        value = clean_body(known[name])
        if not value:
            return "", {}, f"the template needs {{{name}}} and there is none for them"
        variables[str(place)] = value
    return sid, variables, ""


def _refused(message: str, code: str = "") -> dict:
    return {"success": False, **({"code": code} if code else {}), "message": message}


async def _prepare(state, config, *, prospect_id: str, phone: str, body: str, channel: str,
                   template: str, now: datetime | None,
                   business: str = "") -> tuple[dict | None, dict | None]:
    """(row to queue, None) or (None, refusal). Refused outright when there is
    no stored yes, so nobody approves something that could never be sent."""
    if channel not in consent.MESSAGE_CHANNELS:
        return None, _refused('The channel is "sms" or "whatsapp".')
    if template not in TEMPLATES:
        return None, _refused('The template is "first", "followup", "auto" or left empty.')
    if template and channel != "whatsapp":
        return None, _refused("Templates are for WhatsApp only.")
    person = await state.get_prospect(prospect_id) if prospect_id else None
    if prospect_id and person is None:
        return None, _refused("No such person.")
    country = _setting(config, "default_country_code", "1")
    number = consent.normalise_phone(phone or (person.phone if person else ""), country)
    if not number:
        return None, _refused("There is no valid phone number for them.")
    if person is None:
        # A bare number may be someone who opted out of email.
        prospect_id = await state.prospect_id_for_phone(number)
        person = await state.get_prospect(prospect_id) if prospect_id else None
    # Quiet hours are judged when it sends, not when it is written.
    decision = await consent.check(state, config, channel=channel, phone=number, prospect_id=prospect_id)
    if not decision.allowed and decision.code != consent.QUIET_HOURS:
        return None, _refused("Not drafted: " + decision.reason + ".", decision.code)

    if template == "auto":
        if await window_open(state, number, now):
            template = ""
        else:
            template = "followup" if await state.has_texted(number, channel) else "first"
    row = {"prospect_id": prospect_id, "phone": number, "channel": channel,
           "template": "", "template_variables": "", "check": ""}
    if template:
        sid, variables, problem = _fill_template(config, person, template, business)
        if problem:
            return None, _refused(f"Not drafted: {problem}.")
        filled = ", ".join(f"{k}: {v}" for k, v in variables.items())
        row.update(template=sid, template_variables=json.dumps(variables) if variables else "",
                   body=f"WhatsApp {template} template {sid}" + (f" ({filled})" if filled else ""),
                   check=" ".join(variables.values()))
        return row, None
    text = clean_body(body)
    if not text:
        return None, _refused("The text is empty.")
    if len(text) > MAX_LENGTH:
        return None, _refused(f"The text is {len(text)} characters; keep it under {MAX_LENGTH}.")
    row.update(body=text, check=text)
    return row, None


async def _queue(state, row: dict, *, by: str, status: str = "pending_review",
                 approved_by: str = "", note: str = "", purpose: str = "",
                 created_at: str | None = None) -> str:
    text_id = await state.add_text(
        prospect_id=row["prospect_id"], phone=row["phone"], direction="out", body=row["body"],
        status=status, drafted_by=by, channel=row["channel"], template=row["template"],
        template_variables=row["template_variables"], approved_by=approved_by, error=note,
        purpose=purpose, created_at=created_at)
    await state.log_action("text_drafted", "user" if by == "you" else "agent",
                           {"prospect_id": row["prospect_id"], "text_id": text_id, "by": by,
                            "channel": row["channel"]})
    return text_id


async def _window_note(state, row: dict, now: datetime | None) -> str:
    """A warning for free text WhatsApp would not take right now."""
    if row["channel"] != "whatsapp" or row["template"] or await window_open(state, row["phone"], now):
        return ""
    return (" They haven't messaged you on WhatsApp in the last 24 hours, so this only goes "
            "if they do; otherwise use a template.")


async def draft(state, config, *, prospect_id: str = "", phone: str = "", body: str = "",
                channel: str = "sms", template: str = "", by: str = "you",
                now: datetime | None = None) -> dict:
    """Queue one message for approval. It waits for a person, autopilot or not.

    Returns {"success", "id", "status", "message"} or {"success": False,
    "message", "code"?}. ``template`` (WhatsApp) sends an approved template
    in place of ``body``."""
    row, refusal = await _prepare(state, config, prospect_id=prospect_id, phone=phone, body=body,
                                  channel=channel, template=template, now=now)
    if refusal:
        return refusal
    text_id = await _queue(state, row, by=by)
    return {"success": True, "id": text_id, "status": "pending_review",
            "message": "Drafted. It waits for approval in Inbound, Texts."
                       + await _window_note(state, row, now)}


async def queue_from_agent(state, config, *, prospect_id: str = "", phone: str = "", channel: str,
                           body: str = "", template: str = "", now: datetime | None = None,
                           business: str = "", purpose: str = "", facts: str | None = None,
                           theirs: str = "") -> dict:
    """Queue a message Sellbird's own agent wrote. Not for the dashboard, the
    API or MCP: those use ``draft``.

    The same refusals as ``draft``, and none to a number that waits for a
    person. With ``texting.autopilot`` on it is approved at once, unless it
    (or what fills its template) has a link, number or payment request that
    isn't yours, or repeats Sellbird's instructions: then it waits for you,
    with the reasons in ``held``. ``facts``, given for a reply a model wrote
    with ``theirs`` (what it answers), also holds what it can't know
    (invented_claims).

    Returns {"success", "id", "status", "held", "message"}."""
    row, refusal = await _prepare(state, config, prospect_id=prospect_id, phone=phone, body=body,
                                  channel=channel, template=template, now=now, business=business)
    if refusal:
        return refusal
    if await held_for_person(state, config, row["phone"]):
        return _refused("Not drafted: their last message needs you first, see Inbound, Texts.",
                        "needs_person")
    autopilot = texting_autopilot(config)
    held = autopilot_review("", row["check"], config) if autopilot else []
    if autopilot and facts is not None:
        held += invented_claims(row["check"], facts, theirs)
    approve = autopilot and not held
    status_ = "approved" if approve else "pending_review"
    text_id = await _queue(state, row, by="sellbird", status=status_,
                           approved_by=AUTOPILOT if approve else "",
                           note=(HELD + "; ".join(held))[:300] if held else "", purpose=purpose,
                           created_at=_utc_naive(now).isoformat())
    message = "Approved by autopilot; it goes on the next cycle." if approve \
        else "It waits for approval in Inbound, Texts."
    return {"success": True, "id": text_id, "status": status_, "held": held,
            "message": message + await _window_note(state, row, now)}


def _day_start(config, moment: datetime) -> str:
    """Midnight today on your clock, as naive UTC, ISO."""
    try:
        zone = pytz.timezone(operator_timezone(config))
    except pytz.UnknownTimeZoneError:
        zone = pytz.UTC
    local = moment.replace(tzinfo=timezone.utc).astimezone(zone)
    return _utc_naive(zone.localize(datetime.combine(local.date(), time()))).isoformat()


async def _hold_back(state, item: dict, status: str, reason: str, code: str) -> None:
    await state.update_text(item["id"], status=status, error=reason[:300], approved_by="")
    await state.log_action("text_blocked", "main", {"text_id": item["id"], "code": code})


async def send_approved(state, config, *, client: TwilioClient | None = None,
                        now: datetime | None = None, limit: int = 25, unread=()) -> dict:
    """Send every approved message the gate allows right now, ``limit`` at most.

    Held back (and left approved) during quiet hours, a sending pause, the
    daily limit, or while its channel isn't ready; marked ``blocked`` with the
    reason when the answer is a plain no.

    What autopilot approved also waits while any channel is in ``unread``
    (their messages weren't all read just now), and goes back to you when their
    business wrote after it was queued, or waits for a person."""
    report = {"sent": 0, "blocked": 0, "waiting": 0, "failed": 0}
    autopilot = texting_autopilot(config)
    if not autopilot:
        back = await state.requeue_autopilot_texts(AUTOPILOT_OFF)
        if back:
            logger.warning(f"Texting autopilot is off: {back} queued message(s) wait for you.")
    if not texting_on(config):
        return report
    # All of them: ones that have to wait must not hold up the other channel.
    due = await state.get_texts(status="approved", limit=1000)
    if not due:
        return report

    async def wait(item, reason):
        report["waiting"] += 1
        await state.update_text(item["id"], error=reason)

    if await state.get_setting(PAUSE_KEY):
        for item in due:
            await wait(item, "sending is paused")
        return report
    client = client or TwilioClient.from_env()
    if client is None:
        report["waiting"] = len(due)
        return report
    moment = _utc_naive(now)
    holding = agent_on(config)
    for item in due:
        if report["sent"] + report["failed"] >= limit:
            break
        channel = item["channel"] or "sms"
        if channel not in consent.MESSAGE_CHANNELS:
            report["blocked"] += 1
            await _hold_back(state, item, "blocked", "messages don't go out on this channel", "bad_channel")
            continue
        decision = await consent.check(state, config, channel=channel, phone=item["phone"],
                                       prospect_id=item["prospect_id"] or "", now=now)
        if not decision.allowed:
            if decision.retry:
                await wait(item, decision.reason)
            else:
                report["blocked"] += 1
                await _hold_back(state, item, "blocked", decision.reason, decision.code)
            continue
        problem = client.problem(channel)
        if channel == "whatsapp" and not _whatsapp_on(config):
            problem = "WhatsApp is off: set texting.whatsapp.enabled: true"
        if problem:
            await wait(item, problem)
            continue
        if channel == "whatsapp" and not item["template"] \
                and not await window_open(state, item["phone"], now):
            report["blocked"] += 1
            await _hold_back(state, item, "blocked",
                             "they haven't messaged you on WhatsApp in the last 24 hours, so only an "
                             "approved template can go", "window_closed")
            continue
        variables = json.loads(item["template_variables"] or "{}")
        own = item["approved_by"] == AUTOPILOT
        if own:
            # A STOP may be sitting on the channel that couldn't be read.
            if unread:
                await wait(item, "their messages haven't all been read just now")
                continue
            _, theirs = await business_of(state, config, item["phone"])
            # It was approved before they wrote: the agent reads that first.
            if holding and any([await state.awaits_agent(n) for n in theirs]):
                await wait(item, "they wrote back, and the agent hasn't read it yet")
                continue
            # Nothing took account of what they wrote since: yours to decide.
            if await state.inbound_after(item["id"], theirs):
                await _hold_back(state, item, "pending_review",
                                 "they wrote back after this was queued, so it waits for you", "wrote_back")
                continue
            if await held_for_person(state, config, item["phone"]):
                await _hold_back(state, item, "pending_review",
                                 "something they sent needs you first, so this waits", "needs_person")
                continue
            # Nobody read this one: the list of your domains may have changed since.
            found = autopilot_review("", " ".join(variables.values()) if item["template"]
                                     else item["body"], config)
            if found:
                await _hold_back(state, item, "pending_review", HELD + "; ".join(found), "review")
                continue
        # Read again each time: it may have been turned off during this run.
        if own and not texting_autopilot(config):
            await state.requeue_autopilot_texts(AUTOPILOT_OFF)
            continue
        # Claim it first: a crash after Twilio accepted must not send it twice.
        claimed = await state.claim_text(
            item["id"], sent_at=moment.isoformat(), day_start=_day_start(config, moment),
            daily_limit=_setting(config, "daily_limit", 20) if own else None)
        if not claimed:
            if own and (await state.get_text(item["id"]) or {}).get("status") == "approved":
                await wait(item, "today's limit for messages sent on their own is reached "
                                 "(texting.daily_limit); it goes another day")
            continue
        body = item["body"]
        # A template is sent as approved; its own wording has to say how to stop.
        if not item["template"] and not await state.has_texted(item["phone"], channel) \
                and "stop" not in body.lower():
            body = f"{body} {STOP_LINE}"
        try:
            if item["template"]:
                result = await client.send(item["phone"], channel=channel,
                                           content_sid=item["template"], variables=variables)
            elif channel == "whatsapp":
                result = await client.send(item["phone"], body, channel=channel)
            else:
                result = await client.send(item["phone"], body)
        except TwilioError as e:
            report["failed"] += 1
            await state.update_text(item["id"], status="failed", error=str(e)[:300], sent_at=None)
            continue
        report["sent"] += 1
        await state.update_text(item["id"], status="sent", body=body, provider_sid=result["sid"], error="")
        await state.log_action("text_sent", "sender", {"text_id": item["id"], "prospect_id": item["prospect_id"],
                                                       "channel": channel})
    return report


async def read_inbound(state, config, *, client: TwilioClient | None = None) -> dict:
    """Read messages that arrived since the last look, one channel at a time,
    so one failing doesn't stop the other; one that failed is listed in
    "unread". STOP opts the number out and
    cancels what was queued for it. A first message from a new number can
    count as their yes to a reply on that channel (``texting.reply_to_inbound``)."""
    report = {"received": 0, "opted_out": 0}
    if not texting_on(config):
        return report
    client = client or TwilioClient.from_env()
    if client is None:
        return report
    for channel in consent.MESSAGE_CHANNELS:
        if client.problem(channel):
            continue
        key = LAST_POLL_KEY if channel == "sms" else f"{LAST_POLL_KEY}_{channel}"
        last = await state.get_setting(key)
        try:
            since = datetime.fromisoformat(last) - timedelta(days=1) if last else None
        except ValueError:
            since = None
        try:
            messages = await client.inbound_since(since, channel=channel)
        except TwilioError as e:
            logger.warning(f"Texting: could not read inbound {channel} messages: {e}")
            report.setdefault("unread", []).append(channel)
            continue
        for message in messages:
            await _take_inbound(state, config, message, report)
        await state.set_setting(key, _utc_naive(None).isoformat())
    return report


async def opt_out(state, config, number: str, *, channel: str, body: str, person_id: str = "",
                  source: str = "reply", why: str = "they opted out", summary: str = "") -> None:
    """They asked to stop: block the number, take back every yes, cancel what
    is queued, and mark the business on the call list."""
    await state.block_phone(number, reason="opted_out", source=source)
    for each in consent.CHANNELS:
        await state.add_consent(phone=number, channel=each, status="revoked", prospect_id=person_id,
                                source="inbound_text", evidence=body[:200], recorded_by="sellbird")
    cancelled = await state.cancel_texts_for(number, why)
    await state.log_action("text_opt_out", "handler", {"prospect_id": person_id, "cancelled": cancelled})
    await _mark_do_not_contact(state, config, number, channel, summary or f'Asked to stop: "{body}"')


async def _take_inbound(state, config, m: dict, report: dict) -> None:
    """Record one message someone sent you, and act on a STOP or a first hello."""
    number = consent.normalise_phone(m["from"], _setting(config, "default_country_code", "1"))
    if not number or not m["sid"] or await state.text_exists(m["sid"]):
        return
    channel = m.get("channel") or "sms"
    person_id = await state.prospect_id_for_phone(number)
    reading = consent.opt_out_reading(m["body"])
    # Acted on before the message is saved: once it is, it is never read
    # again, so a crash in between would lose the STOP. Both are safe to repeat.
    if reading == consent.CLEAR:
        stop = consent.is_stop(m["body"])
        await opt_out(state, config, number, channel=channel, body=m["body"], person_id=person_id,
                      source="reply STOP" if stop else "reply",
                      why="they replied STOP" if stop else "they opted out")
        report["opted_out"] += 1
    elif reading == consent.AMBIGUOUS:
        await _hand_to_person(state, config, number, channel, m["body"])
    await state.add_text(prospect_id=person_id, phone=number, direction="in", body=m["body"][:1600],
                         status="received", provider_sid=m["sid"], created_at=m["at"], channel=channel,
                         needs_agent=agent_on(config) and not reading, held=reading == consent.AMBIGUOUS)
    report["received"] += 1
    if reading != consent.CLEAR and _setting(config, "reply_to_inbound", True) \
            and await state.current_consent(number, channel) is None:
        await state.add_consent(phone=number, channel=channel, status="granted", prospect_id=person_id,
                                source="inbound_text", evidence="They texted first: " + m["body"][:160],
                                recorded_by="sellbird")


async def _hand_to_person(state, config, number: str, channel: str, body: str) -> None:
    """It may be asking us to stop, or not. Nothing permanent: what is queued
    waits, and the business comes due on the call list."""
    await state.hold_queued_texts(number, "their last message may ask us to stop: read it first")
    await state.log_action("text_needs_you", "handler", {"why": "may be an opt-out"})
    logger.warning("Texting: a message that may be an opt-out waits for you in Inbound, Texts.")
    await _on_the_call_list(state, config, number, channel=LABELS[channel], hand_over=True,
                            summary=f'May be asking us to stop, please read it: "{clean_body(body)[:120]}"')


async def _mark_do_not_contact(state, config, number: str, channel: str, summary: str) -> None:
    """They opted out: say so on the call list."""
    await _on_the_call_list(state, config, number, outcome="opt_out", channel=LABELS[channel], summary=summary)


async def _on_the_call_list(state, config, number: str, **result) -> None:
    """Save a result on the call list, when the number is one business's."""
    try:
        owners, _ = await call_list.phone_book(state, call_list.country_code(config))
        if len(owners.get(number, ())) == 1:
            await call_list.save_result(state, config, next(iter(owners[number])), **result)
    except Exception as e:
        # What protects the number is done already; only the list is behind.
        logger.warning(f"Texting: could not update the call list: {type(e).__name__}")


async def tick(state, config, *, brain=None, agent: bool = True) -> dict:
    """One cycle's worth: read what arrived, let the agent act on it
    (``texting.agent``; ``agent=False`` in the operator's quiet hours), then
    send what is approved and allowed."""
    if not texting_on(config):
        return {}
    inbound = await read_inbound(state, config)
    unread = inbound.pop("unread", ())
    worked = {}
    if agent and agent_on(config):
        from sellbird import text_agent
        try:
            worked = await asyncio.wait_for(text_agent.run(state, config, brain), timeout=AGENT_TIMEOUT)
        except Exception as e:
            logger.warning(f"Texting agent: this cycle's pass failed: {type(e).__name__}")
    # A STOP may have arrived while the model was thinking: look once more
    # before anything goes on its own.
    if any(t["approved_by"] == AUTOPILOT for t in await state.get_texts(status="approved", limit=1000)):
        again = await read_inbound(state, config)
        unread = {*unread, *again.pop("unread", ())}
        inbound = {k: inbound.get(k, 0) + v for k, v in again.items()}
    outbound = await send_approved(state, config, unread=unread)
    return {**inbound, **worked, **outbound}
