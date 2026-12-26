"""The call list: who to call, why, and what came of it, as a spreadsheet.

A business is on the list when it has a published contact with the page it
came from, is in one of the configured areas, and has a reason to be called.
The score is worked out on read, like sellbird.fit:

    type of business  25  one of icp.industries
    phone             25
    email             15
    reason            35  how much work its enquiries look like today

Someone fills in the status and notes; ``record`` reads them back.

The app also gets, per business, a number and a short draft for a WhatsApp
message. A person opens it and presses send in WhatsApp; nothing here sends.
"""

from __future__ import annotations

import csv
import io
import re
from datetime import datetime, time, timedelta, timezone

import pytz

from sellbird.config import operator_timezone
from sellbird.consent import normalise_phone
from sellbird.local_leads import never_contact
from sellbird.register import _cell
from sellbird.state import FREE_MAIL_DOMAINS

NOT_CALLED, DO_NOT_CONTACT = "not called", "do not contact"
STATUSES = (NOT_CALLED, "no answer", "call back", "interested", "demo booked", "not interested", DO_NOT_CONTACT)
CLOSED = {"not interested", "demo booked"}      # nothing left to call about: last on the list
SAID_NO = {"not interested", DO_NOT_CONTACT}    # nothing more is written to them
NOTES_MAX = 4000      # the most the app saves
SUMMARY_MAX = 200
# What a message means for the row. "demo booked" is only for a meeting on
# record ("booked"); someone writing that they booked one is "says_booked".
OUTCOME_STATUS = {
    "interested": "interested", "accepted_offer": "interested", "question": "interested",
    "objection": "interested", "call": "call back", "later": "call back",
    "not_interested": "not interested", "opt_out": DO_NOT_CONTACT, "booked": "demo booked",
    "says_booked": "call back", "no_answer": "no answer",
}
ASKS_FOR_A_TIME = ("call", "later", "says_booked")     # never written over what a person set
HAND_OVER = {"escalate", "wrong_person", "unclear"}     # a person should look today
_AGENT_NOTE = re.compile(r"\d{1,2} [A-Z][a-z]{2} \d{4}, (?:SMS|WhatsApp|email) \(agent\): ")
UNTRAINED = {"", "Your Company", "Your Product"}    # the config template's own values
COLUMNS = ("id", "score", "business", "type", "area", "phones", "emails", "website", "reason",
           "status", "notes", "source pages", "date checked", "missing", "as saved")
NO_WEBSITE = "No website found"
TYPE, PHONE, EMAIL = 25, 25, 15
REASON_POINTS = {"noted": 35, "no_website": 35, "phone_only": 35, "whatsapp_only": 30,
                 "form_and_whatsapp": 25, "form_only": 20}
_METRO_CODES = {"11", "20", "22", "33", "40", "44", "79", "80"}


def _indian_mobile(n: str) -> bool:
    # Raipur and Bhilai-Durg landlines share a first digit with mobiles.
    return n[0] in "6789" and not re.match(r"7(?:71|88)[2-5]", n)


def _display_phone(phone: str) -> str:
    """An Indian number as it is dialled there. Spaces also keep spreadsheet
    apps from turning it into a number."""
    if not phone.startswith("+91"):
        return phone
    n = phone[3:]
    if _indian_mobile(n):
        return f"{n[:5]} {n[5:]}"
    code = 2 if n[:2] in _METRO_CODES else 3
    return f"0{n[:code]} {n[code:]}"


def _whatsapp_number(phones: list[str]) -> str:
    """The number to open WhatsApp on, in E.164, or ''. A number without its
    country code is left alone rather than guessed at. An Indian landline is
    used only when there is nothing else."""
    valid = [n for n in (normalise_phone(p) for p in phones if p.startswith("+")) if n]
    likely = (n for n in valid if not n.startswith("+91") or _indian_mobile(n[3:]))
    return next(likely, valid[0] if valid else "")


def _own(config, section: str, field: str) -> str:
    value = (getattr(getattr(config, section, None), field, "") or "").strip()
    return "" if value in UNTRAINED else value


def hello(config) -> str:
    """Who is writing, from the config only."""
    company = _own(config, "persona", "company")
    # An untrained config still carries the template's sender name.
    name = _own(config, "persona", "name") if company else ""
    return f"Hi, this is {name} from {company}." if name else f"Hi, this is {company}." if company else "Hi,"


def _draft_message(business: str, config) -> str:
    """Who is writing and why, from the config only. Says nothing about the
    business itself: what was read off a website may be wrong."""
    company, product = _own(config, "persona", "company"), _own(config, "product", "name")
    why = (f"to see whether {product} could be useful to {business}" if product and product != company
           else f"to see whether we could help {business}")
    return (f"{hello(config)} I'm getting in touch {why}. May I send you a few details? "
            "If you'd rather not hear from me, just say so.")


def _saved(status: str, notes: str) -> str:
    return f"{status} | {notes}"


def _same_lines(saved: str | None) -> str:
    """An "as saved" value however a spreadsheet app rewrote its line ends."""
    return (saved or "").replace("\r\n", "\n").strip()


def _score(company, contacts: list[dict], call: dict, config) -> tuple[int, str, list[str]]:
    """(score, reason, what is missing before it counts as a lead)."""
    kinds = {c["kind"] for c in contacts if c["source_url"]}
    reason, code = call.get("reason") or "", call.get("reason_code") or ""
    if not reason and not company.domain:
        reason, code = NO_WEBSITE, "no_website"
    areas = {g.split(",")[0].strip().lower() for g in config.icp.geography or []}
    missing = []
    if company.location.split(",")[0].strip().lower() not in areas:
        missing.append("in one of your areas")
    if not kinds:
        missing.append("contact with its source page")
    if not reason:
        missing.append("reason")
    types = {t.strip().lower() for t in config.icp.industries or []}
    score = (TYPE * (company.industry.strip().lower() in types) + PHONE * ("phone" in kinds)
             + EMAIL * ("email" in kinds) + REASON_POINTS.get(code, 0))
    return score, reason, missing


async def build(state, config, dnc: list[str]) -> tuple[list[dict], list[dict]]:
    """(the list, best first; businesses that don't qualify yet). Anyone on
    the do-not-contact list is in neither."""
    published, calls = await state.published_contacts(), await state.get_calls()
    companies = await state.listed_companies()

    def values(company, kind):
        return [c["value"] for c in published.get(company.id, []) if c["kind"] == kind]

    reach = [(values(c, "phone"), values(c, "email"), c.domain) for c in companies]
    ready, incomplete = [], []
    for company, (phones, emails, _), barred in zip(companies, reach, await never_contact(state, reach, dnc)):
        contacts, call = published.get(company.id, []), calls.get(company.id, {})
        if barred or call.get("status") == DO_NOT_CONTACT:
            continue
        score, reason, missing = _score(company, contacts, call, config)
        number = "" if call.get("status") in SAID_NO else _whatsapp_number(phones)
        (incomplete if missing else ready).append({
            "id": company.id, "score": score, "business": company.name, "type": company.industry,
            "area": company.location.split(",")[0], "phones": "; ".join(map(_display_phone, phones)),
            "emails": "; ".join(emails), "website": company.website, "reason": reason,
            "status": call.get("status") or NOT_CALLED, "notes": call.get("notes") or "",
            "source pages": "; ".join(dict.fromkeys(c["source_url"] for c in contacts if c["source_url"])),
            "date checked": max((c["checked_at"][:10] for c in contacts), default=""),
            "missing": ", ".join(missing),
            # For the app only: not spreadsheet columns.
            "follow_up_at": shown_date(call),
            "whatsapp": {"digits": number[1:], "phone": _display_phone(number),
                         "message": _draft_message(company.name, config)} if number else None,
            # What was on file when the list was made: record() acts only on
            # rows someone changed, so an old list can't undo a later result.
            "as saved": _saved(call.get("status") or NOT_CALLED, call.get("notes") or "")})
    for rows in (ready, incomplete):
        rows.sort(key=lambda r: (r["status"] in CLOSED, -r["score"], r["business"].lower()))
    return ready, incomplete


def shown_date(call: dict) -> str | None:
    """When a business is due: its follow-up date, or sooner, when Sellbird
    handed it to a person (``hold_at``, which leaves their own date alone)."""
    hold = call.get("hold_at")
    booked = None if call.get("status") in SAID_NO else call.get("follow_up_at")
    return hold if hold and not (booked and booked <= hold) else booked


def follow_up_time(value: str | None) -> str | None:
    """An ISO 8601 time with an offset, as it is stored: in UTC, to the second.
    None stays None; anything else raises ValueError."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("a follow-up time is text")
    moment = datetime.fromisoformat(value)
    if moment.utcoffset() is None:
        raise ValueError("a follow-up time needs an offset")
    try:
        return moment.astimezone(timezone.utc).isoformat(timespec="seconds")
    except OverflowError as e:
        raise ValueError("a follow-up time is out of range") from e


def has_come(follow_up_at: str | None, now: datetime | None = None) -> bool:
    return bool(follow_up_at) and datetime.fromisoformat(follow_up_at) <= (now or datetime.now(timezone.utc))


async def due_follow_ups(state, config, dnc: list[str], now: datetime) -> dict[str, list[dict]]:
    """{"overdue": leads whose follow-up time has passed, "today": leads due
    later on ``now``'s calendar day}, soonest first. ``now`` carries the time
    zone that says when that day ends, and must be timezone-aware."""
    if now.utcoffset() is None:
        raise ValueError("now needs a time zone")
    midnight = datetime.combine(now.date() + timedelta(days=1), time(), now.tzinfo)
    ready, _ = await build(state, config, dnc)
    booked = sorted((r for r in ready if r["follow_up_at"]), key=lambda r: r["follow_up_at"])
    return {"overdue": [r for r in booked if has_come(r["follow_up_at"], now)],
            "today": [r for r in booked if not has_come(r["follow_up_at"], now)
                      and datetime.fromisoformat(r["follow_up_at"]) < midnight]}


def to_csv(rows: list[dict]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(COLUMNS)
    writer.writerows([_cell(r[c]) for c in COLUMNS] for r in rows)
    return buf.getvalue()


def country_code(config) -> str:
    """For numbers written without one (texting.default_country_code)."""
    return getattr(getattr(config, "texting", None), "default_country_code", "1")


async def _stop(state, company, contacts: list[dict], everything: bool, country: str) -> None:
    """End outreach to a business: cancel its waiting drafts and write no
    more. ``everything`` also blocks its numbers and addresses for good, its
    people's phones included, and cancels what is queued for those numbers.
    Safe to repeat."""
    phones = []
    for prospect in await state.get_contacts_for_company(company.id):
        await state.cancel_pending_outbox_for_prospect(prospect.id, "said no on a call")
        await state.update_prospect_status(prospect.id, "lost")
        if everything and prospect.email:
            await state.add_suppression("address", prospect.email, "manual", "call list")
        if prospect.phone:
            phones.append(prospect.phone)
    if not everything:
        return
    for c in contacts:
        if c["kind"] == "phone":
            phones.append(c["value"])
        else:
            await state.add_suppression("address", c["value"], "manual", "call list")
    for number in dict.fromkeys(normalise_phone(p, country) for p in phones):
        if number:
            await state.block_phone(number, "opted_out", "call list")
            await state.cancel_texts_for(number, "they are on your do-not-contact list")
    if company.domain and company.domain not in FREE_MAIL_DOMAINS:
        await state.add_suppression("domain", company.domain, "manual", "call list")


async def save_outcome(state, company, contacts: list[dict], old: dict, status: str, notes: str,
                       follow_up_at: str | None = ..., follow_up_by: str = "", *, by: str = "you",
                       country: str = "1", stop_on_no: bool = True, hold_at: str = "") -> bool:
    """Store what came of a call; False when nothing changed. "Do not
    contact" is permanent: nothing later lifts it. ``follow_up_at`` left out
    keeps the one on file; a no always removes it. ``follow_up_by`` is
    "agent" only when sellbird.text_agent set the date, and ``by`` is
    "sellbird" when nobody typed this. With ``stop_on_no`` off, "not
    interested" is only written down: nothing to anyone there is cancelled.
    ``hold_at`` hands the business to a person without moving its date."""
    was, booked = old.get("status") or NOT_CALLED, old.get("follow_up_at")
    if was == DO_NOT_CONTACT:
        status = was
    if follow_up_at is ...:
        follow_up_at = booked
    if status in SAID_NO:
        follow_up_at = None
    # Stopped before it is written down, and again on every later "do not
    # contact": a crash part way leaves nothing that looks done and isn't.
    if status == DO_NOT_CONTACT or (status == "not interested" and status != was and stop_on_no):
        await _stop(state, company, contacts, status == DO_NOT_CONTACT, country)
    if not hold_at and (status, notes, follow_up_at) == (was, old.get("notes") or "", booked):
        return False
    await state.set_call(company.id, by=by, status=status, notes=notes, follow_up_at=follow_up_at,
                         follow_up_by=follow_up_by if follow_up_at else "",
                         **({"hold_at": hold_at} if hold_at else {}))
    return True


def _add_note(notes: str, line: str) -> str:
    """``notes`` with ``line`` under it. When that is more than the app can
    save, the agent's own oldest lines make room; a person's never do."""
    lines = notes.split("\n") if notes else []
    if line in lines:
        return notes
    lines.append(line)
    while len("\n".join(lines)) > NOTES_MAX:
        oldest = next((i for i, each in enumerate(lines[:-1]) if _AGENT_NOTE.match(each)), None)
        if oldest is None:
            return notes
        del lines[oldest]
    return "\n".join(lines)


async def save_result(state, config, company_id: str, *, channel: str, summary: str, outcome: str = "",
                      follow_up_at: str | None = None, hand_over: bool = False,
                      now: datetime | None = None) -> bool:
    """Save what came of a message or an email, with nobody typing it in:
    the status ``outcome`` means (OUTCOME_STATUS), a dated note, and the
    follow-up date. ``channel`` is "SMS", "WhatsApp" or "email". An
    ``outcome`` of "" adds the note only; "sent_followup" also clears the
    agent's date, and "not_sent" leaves the date to a person. ``hand_over``
    books it for a person now.

    Nothing moves a row out of "demo booked", "not interested" or "do not
    contact", except a later do not contact. A status or follow-up date a
    person set stays too, whatever the outcome, unless it is an opt-out: the
    note is added, and a hand-over marks the row (``hold_at``) so it is due
    without their date moving. A "not interested" from an email stops nothing
    else: one person's no doesn't end a colleague's thread."""
    company = await state.get_company(company_id)
    if company is None:
        return False
    now = now or datetime.now(timezone.utc)
    stamp = now.astimezone(timezone.utc).isoformat(timespec="seconds")
    try:
        zone = pytz.timezone(operator_timezone(config))
    except pytz.UnknownTimeZoneError:
        zone = pytz.UTC
    local = now.astimezone(zone)
    summary = " ".join(str(summary or "").split())[:SUMMARY_MAX]
    line = f"{local.day} {local:%b %Y}, {channel} (agent): {summary}"
    contacts = (await state.published_contacts()).get(company_id, [])
    # Read last, so what a person just saved is what gets added to.
    old = (await state.get_calls(company_id)).get(company_id, {})
    was = old.get("status") or NOT_CALLED
    booked, by = old.get("follow_up_at"), old.get("follow_up_by") or ""
    closed = was in CLOSED or was == DO_NOT_CONTACT
    their_status = bool(old.get("status_person_at"))
    their_date = bool(booked and old.get("date_person_at"))
    if outcome in ASKS_FOR_A_TIME and (their_status or their_date):
        outcome, hand_over = "", False
    status = OUTCOME_STATUS.get(outcome, was)
    if status != DO_NOT_CONTACT:
        # A no that can't be written down, because it is theirs to change or
        # would take their date away, goes to them instead.
        if status == "not interested" and status != was and (their_status or their_date):
            status, hand_over = was, True
        elif closed or their_status:
            status = was
    held = stamp if (hand_over or outcome in HAND_OVER) and was != DO_NOT_CONTACT else ""
    when, who = booked, by
    if outcome == "not_sent":
        who = ""
    elif their_date:
        pass                       # it stays exactly as they set it
    elif outcome == "sent_followup":
        when = None
    elif not closed:
        if held:
            when, who = stamp, ""
        elif outcome in ASKS_FOR_A_TIME:
            # The agent may message at a time they asked for, but it can't
            # phone anyone: a call stays with a person.
            when = follow_up_at or stamp
            who = "agent" if outcome == "later" and follow_up_at else ""
        elif outcome and by == "agent":
            when, who = None, ""       # they wrote, so the agent's date is answered
        if booked and by != "agent" and when != booked:
            due = datetime.fromisoformat(booked).astimezone(zone)
            line += f" (the follow-up was set for {due.day} {due:%b %Y, %H:%M})"
    return await save_outcome(state, company, contacts, old, status, _add_note(old.get("notes") or "", line),
                              follow_up_at=when, follow_up_by=who, by="sellbird", country=country_code(config),
                              stop_on_no=channel != "email", hold_at=held)


async def phone_book(state, default_country: str = "1") -> tuple[dict[str, set], dict[str, list[str]]]:
    """({number: the companies it belongs to}, {company: its numbers}), from
    published contacts and people's phones, in E.164."""
    pairs = [(company_id, c["value"]) for company_id, contacts in (await state.published_contacts()).items()
             for c in contacts if c["kind"] == "phone"]
    owners, numbers = {}, {}
    for company_id, phone in pairs + await state.prospect_phones():
        number = normalise_phone(phone, default_country)
        if number:
            owners.setdefault(number, set()).add(company_id)
            if number not in numbers.setdefault(company_id, []):
                numbers[company_id].append(number)
    return owners, numbers


async def record(state, text: str, country: str = "1") -> tuple[int, list[str]]:
    """Read statuses and notes back from the spreadsheet. (rows changed,
    problems). A row with a status that isn't on the list is left as it was,
    and so is a row nobody edited, or one whose status or notes have changed on
    file since the spreadsheet was made. "Do not contact" always counts."""
    reader = csv.DictReader(io.StringIO(text))
    if not {"id", "status", "notes"} <= set(reader.fieldnames or []):
        return 0, ["This is not a call list: it needs the columns id, status and notes"]
    published = await state.published_contacts()
    changed, problems = 0, []
    for line, row in enumerate(reader, start=2):
        company = await state.get_company((row["id"] or "").strip())
        if company is None:
            if any((v or "").strip() for v in row.values() if isinstance(v, str)):
                problems.append(f"Row {line}: its id is not on file")
            continue
        # Read now, not once for the file: the app may have saved since it started.
        old = (await state.get_calls(company.id)).get(company.id, {})
        was = old.get("status") or NOT_CALLED
        status = re.sub(r"[\s_\-]+", " ", row["status"] or "").strip().lower() or was
        if status not in STATUSES:
            problems.append(f"Row {line} ({company.name}): status \"{row['status']}\" is not one of: "
                            + ", ".join(STATUSES))
            continue
        # The quote _cell put before a formula is not part of the note.
        notes = re.sub(r"^'(?=\s*[=+\-@])", "", (row["notes"] or "").strip())
        then = _same_lines(row.get("as saved"))
        if then == _same_lines(_saved(status, notes)):
            continue
        current = old.get("notes") or ""
        if then and then != _same_lines(_saved(was, current)) and (status, notes) != (was, current):
            if status != DO_NOT_CONTACT:
                problems.append(f"Row {line} ({company.name}): not applied, it changed since the spreadsheet "
                                "was made. Make a new list and type it again")
                continue
            notes = current         # a no always counts; what was written since stays
        changed += await save_outcome(state, company, published.get(company.id, []), old, status, notes,
                                      country=country)
    return changed, problems
