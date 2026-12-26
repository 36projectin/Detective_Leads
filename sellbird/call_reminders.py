"""A morning email to whoever makes the calls: the follow-ups that are overdue
or due today (``call_reminders`` in the config, off by default).

Internal mail. It goes to the addresses in the config, or to your own mailbox,
never to a lead, and stays out of the Outbox, the send limits and the pipeline.

Sent at most once a day: each recipient is marked before the send, so a crash
in the middle of one loses that day's email rather than sending it twice.
"""

from __future__ import annotations

import json
import logging
import re
import unicodedata
from contextlib import contextmanager
from datetime import datetime

import pytz

from sellbird import call_list
from sellbird.config import live_do_not_contact, operator_timezone
from sellbird.integrations.mail_provider import get_mail_provider

logger = logging.getLogger("sellbird.call_reminders")

STATE_KEY = "call_reminder"           # today's progress
SENT_KEY = "call_reminder_sent_ids"   # so the reply reader knows our own mail
MAX_TRIES = 3
ROWS_PER_SECTION = 25
NOTE_MAX = 120
SUBJECT_RE = re.compile(r"(?:(?:re|fwd?):\s*)*\d+ calls? to make today", re.IGNORECASE)
_ADDRESS_RE = re.compile(r"[^\s<>\"',;:()]+@[^\s<>\"',;:()]+")
_said: set[str] = set()


def _say_once(why: str):
    if why not in _said:
        _said.add(why)
        logger.warning(f"Call reminder not sent: {why}")


def mailbox(config, env):
    """(the mail provider to send from, "") or (None, why there is none)."""
    name = (config.channels.email.provider or "").strip().lower()
    if name == "instantly":
        return None, "Instantly can't send a single email. Set channels.email.provider to gmail, microsoft or smtp."
    # Internal mail goes as plain text: no logo signature.
    plain = config.model_copy(deep=True)
    plain.channels.email.signature.logo = ""
    provider = get_mail_provider(plain, env)
    if provider is None or not provider.is_configured():
        return None, "no mailbox is connected."
    return provider, ""


def _line(value, limit: int = 200) -> str:
    """Text from a website or a note, as one harmless line."""
    text = "".join(" " if unicodedata.category(c) in ("Cc", "Cf", "Cs") and c not in "\u200c\u200d" else c
                   for c in str(value or ""))
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


async def due(state, config, now: datetime | None = None) -> dict[str, list[dict]]:
    now = now or datetime.now(pytz.timezone(operator_timezone(config)))
    return await call_list.due_follow_ups(state, config, live_do_not_contact(config), now)


def compose(rows: dict[str, list[dict]], config) -> tuple[str, str] | None:
    """(subject, body), or None when nothing is due."""
    total = len(rows["overdue"]) + len(rows["today"])
    if not total:
        return None
    zone = pytz.timezone(operator_timezone(config))
    out = []
    for heading, key, form in (("Overdue", "overdue", "%a %d %b, %H:%M"), ("Due today", "today", "%H:%M")):
        if not rows[key]:
            continue
        out += [f"{heading} ({len(rows[key])})", ""]
        for row in rows[key][:ROWS_PER_SECTION]:
            when = datetime.fromisoformat(row["follow_up_at"]).astimezone(zone).strftime(form)
            out += [f"- {_line(row['business'])}",
                    f"  {when} | {_line(row['phones']) or 'no phone on file'}",
                    f"  Last result: {_line(row['status'])}"]
            note = _line(row["notes"], NOTE_MAX)
            out += [f"  Note: {note}", ""] if note else [""]
        more = len(rows[key]) - ROWS_PER_SECTION
        if more > 0:
            out += [f"...and {more} more.", ""]
    out.append(f"Times are {operator_timezone(config)}. To record results: detective-leads calls open")
    return f"{total} call{'' if total == 1 else 's'} to make today", "\n".join(out) + "\n"


async def recipients(config, provider) -> list[str]:
    """call_reminders.to, or else the connected mailbox's own address."""
    if config.call_reminders.to:
        return list(config.call_reminders.to)
    try:
        own = (await provider.own_address()).strip().lower()
    except Exception as e:
        logger.warning(f"Call reminder: couldn't read the mailbox's own address ({type(e).__name__}).")
        return []
    return [own] if "@" in own else []


class _HideAddresses(logging.Filter):
    def filter(self, record):
        record.msg, record.args = _ADDRESS_RE.sub("<address>", record.getMessage()), ()
        return True


@contextmanager
def _quiet_provider_logs():
    """Mail providers name the recipient when a send fails; not for this mail."""
    hide = _HideAddresses()
    loggers = [logging.getLogger(f"sellbird.{n}") for n in ("gmail", "smtp", "microsoft")]
    for log in loggers:
        log.addFilter(hide)
    try:
        yield
    finally:
        for log in loggers:
            log.removeFilter(hide)


async def send(state, provider, to: str, subject: str, body: str) -> str:
    """"sent", "failed" (it did not go out) or "unknown" (it may have)."""
    with _quiet_provider_logs():
        try:
            result = await provider.send_email(to, subject, body)
        except Exception as e:
            logger.warning(f"Call reminder: the send may or may not have gone out ({type(e).__name__}); "
                           "not sending it again.")
            return "unknown"
    if not result.ok:
        if result.uncertain:
            logger.warning("Call reminder: the send may or may not have gone out; not sending it again.")
            return "unknown"
        logger.warning("Call reminder: the mail provider refused the send.")
        return "failed"
    ids = json.loads(await state.get_setting(SENT_KEY) or "[]")
    ids += [i for i in (result.message_id, result.thread_ref) if i]
    await state.set_setting(SENT_KEY, json.dumps(ids[-60:]))
    return "sent"


async def tick(state, config, env, *, quiet: bool = False, now: datetime | None = None) -> None:
    """One heartbeat's step: send today's email if it is time and not yet done."""
    settings = config.call_reminders
    if not settings.enabled or quiet:
        return
    now = now or datetime.now(pytz.timezone(operator_timezone(config)))
    if now.strftime("%H:%M") < settings.time:
        return
    today = now.date().isoformat()
    progress = json.loads(await state.get_setting(STATE_KEY) or "{}")
    if progress.get("day") != today:
        progress = {"day": today, "tries": 0, "claimed": [], "closed": False}
    if progress["closed"]:
        return

    async def save():
        await state.set_setting(STATE_KEY, json.dumps(progress))

    provider, why = mailbox(config, env)
    if provider is None:
        _say_once(why)
        return
    if await state.get_setting("sending_paused"):
        _say_once("sending is paused ('detective-leads sending resume').")
        return
    message = compose(await due(state, config, now), config)
    if message is None:
        progress["closed"] = True
        await save()
        return

    to = await recipients(config, provider)
    failed, sent = not to, 0
    for address in [a for a in to if a not in progress["claimed"]]:
        progress["claimed"].append(address)
        await save()
        outcome = await send(state, provider, address, *message)
        sent += outcome == "sent"
        if outcome == "failed":
            progress["claimed"].remove(address)
            failed = True
    if failed:
        progress["tries"] += 1
    progress["closed"] = not failed or progress["tries"] >= MAX_TRIES
    await save()
    if sent:
        logger.info(f"Call reminder sent to {sent} recipient(s).")
    if failed:
        logger.warning("Call reminder: " + (f"giving up for today after {MAX_TRIES} tries."
                                            if progress["closed"] else "trying again next cycle."))


async def is_own_mail(msg, state, config) -> bool:
    """Is this inbound message a reminder of ours (or its bounce)? The reply
    reader must not take it for a prospect's reply or a form lead."""
    ids = set(json.loads(await state.get_setting(SENT_KEY) or "[]"))
    to = list(getattr(getattr(config, "call_reminders", None), "to", None) or [])
    if msg.message_id and msg.message_id in ids:
        return True
    if msg.is_bounce:
        # The address alone isn't enough: a lead's bounce quotes the sender's
        # address, which may be listed here too, and must still be counted.
        body = msg.body or ""
        return (msg.in_reply_to in ids or msg.thread_ref in ids
                or (any(a in body.lower() for a in to) and SUBJECT_RE.search(body) is not None))
    own = str(getattr(getattr(config, "persona", None), "email", "") or "").strip().lower()
    return (msg.from_email.lower() in {own, *to} - {""}
            and SUBJECT_RE.fullmatch((msg.subject or "").strip()) is not None)
