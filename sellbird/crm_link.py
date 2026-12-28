"""The link to a shop CRM: new leads, replies and drafts go out, work comes in.

Sellbird always does the calling: ``POST {crm.url}/link/v1/sync`` sends what is
new and receives work (a search to cost or run, a draft a person approved, a
number never to contact, a call result). The CRM never reaches this computer.
The wire format is in docs/crm-link.md.

Three things hold it together:

* A message waits in ``crm_outbox`` until the CRM accepts or rejects it, so
  nothing is lost when either end is off. What to send is found by comparing
  with a digest of what was last queued (``crm_sent``).
* Each piece of work is recorded in ``crm_work`` before it is done, so it
  happens once. A search that was running when Sellbird stopped is reported
  failed, never run again: it may have spent money.
* Everything from the CRM is checked for type and length. Its text is never
  logged with the key, never handed to a model as instructions, and the key is
  never written anywhere but ``.env``.

Nothing here sends an email. Approving a draft is the same step as clicking
Approve in the dashboard; the Sender's checks and limits still apply.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import re
import unicodedata
from datetime import datetime, time, timedelta, timezone
from importlib import metadata
from pathlib import Path
from urllib.parse import urlparse

import httpx
import pytz
from dotenv import dotenv_values

from sellbird import call_list, site_contacts
from sellbird.collectors import discover
from sellbird.config import (
    _find_config_file, clean_crm_url, live_do_not_contact, load_config, load_env, operator_timezone,
)
from sellbird.consent import normalise_phone
from sellbird.gate import do_not_contact_match
from sellbird.paths import PROJECT_ROOT
from sellbird.pidfile import hold_loop_lock, release_loop_lock
from sellbird.public_http import public_http_client
from sellbird.state import HELD_FOR_REVIEW

logger = logging.getLogger("sellbird.crm_link")

KEY_ENV = "CRM_LINK_KEY"
CONNECTED_TO = "shop_crm_url"       # the setting that remembers whose CRM this data belongs to
KEY_RE = re.compile(r"dl1_[A-Za-z0-9_-]{43}")
PROTOCOL = 1
MAX_MESSAGES = 15              # the CRM takes 50, but its online database can need seconds for that
MAX_REQUEST = 500_000          # bytes; the CRM takes 512 KB
MAX_ANSWER = 1_000_000
MAX_WORK = 100
BODY_MAX = 20_000              # a longer draft is shown cut and can't be approved
BACKOFF = (60, 300, 900, 3600)
IDLE_SECONDS, BUSY_SECONDS = 60, 10
SAME_COMPUTER_SECONDS = 3            # a CRM on this computer: asking it costs nothing
SITES_SECONDS = 90                   # the longest a search waits for the websites it found
REQUEST_SECONDS = 60
_WORK_ID = re.compile(r"[A-Za-z0-9_.:-]{1,80}")
_EMAIL = re.compile(r"[^@\s<>,;\"]+@[^@\s<>,;\"]+\.[^@\s<>,;\"]+")
_DRAFT_STATUS = {"pending_review": "waiting", "approved": "approved", "sending": "approved",
                 "sent": "sent", "rejected": "rejected", "cancelled": "rejected", "failed": "failed"}
_SAID_NO = "not interested"
_FINAL = ("done", "failed", "estimated")
TOO_LATE = "Too late. Please approve it again."
STOPPED_HALFWAY = "Stopped halfway. Search again if you want the rest."
# The CRM's result codes and the nearest call list status. Any other code is
# only written in the note.
RESULT_STATUS = {
    "no_answer": "no answer", "message_sent": "call back", "call_back": "call back",
    "interested": "interested", "will_visit": "demo booked", "price_too_high": _SAID_NO,
    "bought": "demo booked", "bought_elsewhere": _SAID_NO, "not_interested": _SAID_NO,
    "do_not_contact": call_list.DO_NOT_CONTACT,
}
CONNECT_AGAIN = "The CRM didn't accept the key. Run `detective-leads crm connect` again."
NOT_ON_THE_MAP = ("The free map doesn't know that kind of business. Try one it knows, such as hotel, restaurant, "
                  "hospital, school, architect or real estate, or choose another source.")
MAP_BUSY = "The free map is busy. Try again in a few minutes."
ADDRESS_CHANGED = "The CRM address in the config changed. Run `detective-leads crm connect URL` again."


class LinkError(Exception):
    """A sync that didn't work. The message is ours: it never carries the key
    or anything the CRM sent."""

    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


def lock_path(state) -> Path:
    """Held by whichever process is syncing, so only one does."""
    return Path(state.db_path).parent / "crm-link.lock"


def app_version() -> str:
    try:
        return metadata.version("sellbird")
    except metadata.PackageNotFoundError:
        return ""


def read_key(env_file: Path) -> str:
    """CRM_LINK_KEY from .env as it is now (a running Sellbird must see a new
    pairing), else from the environment. "" unless it looks like a key."""
    import os
    values = dotenv_values(env_file) if env_file.is_file() else {}
    value = values.get(KEY_ENV)
    if value is None:
        value = os.environ.get(KEY_ENV, "")
    value = value.strip()
    return value if KEY_RE.fullmatch(value) else ""


def version_of(to: str, subject: str, body: str) -> str:
    return hashlib.sha256("\n".join((to, subject, body)).encode("utf-8", "replace")).hexdigest()


def _cut(value, limit: int) -> str:
    return str(value or "")[:limit] if isinstance(value, (str, int, float)) else ""


def _line(value, limit: int) -> str:
    """One line of printable text."""
    text = _cut(value, limit * 4)
    return " ".join("".join(c if c.isprintable() else " " for c in text).split())[:limit]


def _moment(value) -> datetime | None:
    """An ISO 8601 time, aware (naive means UTC), or None."""
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _iso(value) -> str:
    """A stored time as ISO 8601 with an offset, or ""."""
    moment = _moment(value)
    return moment.isoformat(timespec="seconds") if moment else ""


def _phrase(value) -> str:
    """A short search phrase from the CRM, or "". Letters, digits and a little
    punctuation, at most eight words: it becomes a business's type or place.
    Hindi and others write vowels as marks (M) and join letters with U+200D."""
    if not isinstance(value, str) or len(value) > 80:
        return ""
    text = " ".join(value.replace("\u200c", "").replace("\u200d", "").split())
    plain = all(c.isalnum() or c in " _&'.,/()+;-" or unicodedata.category(c)[0] == "M" for c in text)
    return text if plain and len(text.split()) <= 8 else ""


def _round_up(amount: float) -> float:
    return math.ceil(amount * 10_000 - 1e-6) / 10_000


class _Recording:
    """The state as discovery sees it, noting which businesses it finds."""

    def __init__(self, state, work_id: str):
        self._state, self._work_id = state, work_id
        self.ids: set[str] = set()

    def __getattr__(self, name):
        return getattr(self._state, name)

    async def add_company(self, company) -> str:
        company_id = await self._state.add_company(company)
        await self._state.crm_write("INSERT OR IGNORE INTO crm_found (company_id, work_id) VALUES (?, ?)",
                                    (company_id, self._work_id))
        self.ids.add(company_id)
        return company_id

    async def get_company_by_domain(self, domain: str):
        return self._known(await self._state.get_company_by_domain(domain))

    async def get_company_by_external_id(self, external_id: str):
        return self._known(await self._state.get_company_by_external_id(external_id))

    def _known(self, company):
        if company:
            self.ids.add(company.id)
        return company

    async def unlisted(self) -> int:
        """How many it found with no way to reach them: those never go to the CRM."""
        published = await self._state.published_contacts()
        return sum(r["id"] in self.ids and r["id"] not in published for r in await self._state.crm_rows(
            "SELECT id FROM companies WHERE phone = '' AND domain = ''"))


class CrmLink:
    def __init__(self, state, *, config_path: str | None = None, env_file: Path | None = None,
                 transport: httpx.AsyncBaseTransport | None = None, clock=None):
        self.state = state
        self.config_path = config_path
        self.env_file = Path(env_file or PROJECT_ROOT / ".env")
        self.transport = transport
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.tasks: set[asyncio.Task] = set()
        self._search = asyncio.Lock()
        self._active: set[str] = set()           # searches with a live task
        self._crm_now: datetime | None = None    # the CRM's clock, from its last answer
        self._heard = self.clock()               # when that was, by this computer's
        self._busy = False
        self.more = False                        # the last batch went, and there is another

    # ── Settings ──

    def settings(self) -> tuple[object, str]:
        """(config, key), read now: connecting, disconnecting and turning
        approvals off all take effect on the next round."""
        config = load_config(self.config_path or _find_config_file())
        return config, read_key(self.env_file)

    def _now(self) -> str:
        return self.clock().isoformat(timespec="seconds")

    # ── The request ──

    async def status_block(self, config) -> dict:
        sources = [{"key": m["key"], "name": m["label"], "cost": _line(m["cost_note"], 200),
                    "ready": bool(m["configured"])}
                   for m in discover.provider_menu(load_env().model_dump())]
        return {"sending_paused": bool(await self.state.get_setting("sending_paused")),
                "approvals": config.crm.approvals, "sources": sources}

    def _body(self, status: dict, messages: list[dict]) -> bytes:
        return json.dumps({"protocol": PROTOCOL, "app": "detective-leads", "app_version": app_version(),
                           "status": status, "messages": messages},
                          ensure_ascii=False).encode("utf-8", "replace")

    async def post(self, url: str, key: str, body: bytes) -> dict:
        """One request. Raises LinkError."""
        url = clean_crm_url(url)
        local = urlparse(url).hostname in ("localhost", "127.0.0.1")

        async def send() -> bytes:
            # A proxy from the environment would see the key on plain http.
            async with httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=10.0), follow_redirects=False,
                                         trust_env=not local, transport=self.transport) as client:
                async with client.stream("POST", url + "/link/v1/sync", content=body, headers={
                        "Authorization": f"Bearer {key}", "Content-Type": "application/json",
                        "Accept-Encoding": "identity"}) as r:
                    if r.status_code != 200:
                        raise LinkError(_http_problem(r.status_code), r.status_code)
                    if r.headers.get("content-encoding", "identity") != "identity":
                        raise LinkError("The CRM sent a compressed answer, which isn't accepted.")
                    got = bytearray()
                    async for chunk in r.aiter_raw():
                        got += chunk
                        if len(got) > MAX_ANSWER:
                            raise LinkError("The CRM's answer is too large.")
                    return bytes(got)

        try:
            raw = await asyncio.wait_for(send(), timeout=REQUEST_SECONDS)
        except LinkError:
            raise
        except Exception as e:  # the type only: a message could quote headers
            raise LinkError(f"Couldn't reach the CRM ({type(e).__name__}).") from None
        try:
            answer = json.loads(raw)
            assert isinstance(answer, dict) and answer.get("protocol") == PROTOCOL
            for name in ("accepted", "rejected", "work"):
                assert isinstance(answer.get(name, []), list)
        except Exception:
            raise LinkError("The address didn't answer like a CRM link.") from None
        return answer

    async def check(self, url: str, key: str, config) -> None:
        """An empty sync, to test an address and key before saving them."""
        if not KEY_RE.fullmatch(key):
            raise LinkError("That isn't a link key: it starts with dl1_ and is 47 characters long.")
        status = {**await self.status_block(config), "approvals": False}
        await self.post(url, key, self._body(status, []))

    # ── One round ──

    async def round(self, *, manual: bool = False) -> str:
        """Collect, send one batch, do the work that came back. Returns "" when
        it worked, "waiting" while backing off, else the problem."""
        self.more = False
        config, key = self.settings()
        if not config.crm.url or not key:
            self._busy = False
            return "Not connected. Run `detective-leads crm connect URL`."
        state = self.state
        if stopped := await state.get_setting("crm_stopped"):
            self._busy = False
            return stopped
        # Connecting sends everything to one shop's CRM. An address changed by
        # hand in the config may be another shop's: `crm connect` asks first.
        if (before := await state.get_setting(CONNECTED_TO)) and before != config.crm.url:
            self._busy = False
            return ADDRESS_CHANGED
        next_try = await state.get_setting("crm_next_try")
        if not manual and next_try:
            wait = datetime.fromisoformat(next_try) - self.clock()
            # Longer than any wait: this computer's clock was put back.
            if timedelta() < wait <= timedelta(seconds=BACKOFF[-1]):
                return "waiting"
        await self.collect(config)

        status = await self.status_block(config)
        limit = int(await state.get_setting("crm_batch") or MAX_MESSAGES)
        messages = []
        base = size = len(self._body(status, []))
        rows = await state.crm_rows(
            "SELECT id, type, data_json, at FROM crm_outbox WHERE status = 'waiting' "
            "ORDER BY type != 'contact.blocked', seq LIMIT ?", (limit + 1,))
        for row in rows[:limit]:
            message = {"id": row["id"], "type": row["type"], "at": row["at"],
                       "data": json.loads(row["data_json"])}
            length = len(json.dumps(message, ensure_ascii=False).encode("utf-8", "replace")) + 2
            if base + length > MAX_REQUEST:          # it would never go: don't hold up the rest
                await state.crm_write("UPDATE crm_outbox SET status = 'rejected', "
                                      "reason = 'Too large to send' WHERE id = ?", (row["id"],))
                continue
            if size + length > MAX_REQUEST:
                break
            size += length
            messages.append(message)

        try:
            answer = await self.post(config.crm.url, key, self._body(status, messages))
        except LinkError as e:
            await self._failed(e, messages, limit)
            return str(e)

        for name in ("crm_failures", "crm_next_try", "crm_error", "crm_batch"):
            await state.delete_setting(name)
        await state.set_setting("crm_last_sync", self._now())
        self._crm_now, self._heard = _moment(answer.get("now")), self.clock()
        sent = {m["id"] for m in messages}
        # Only after some went: a CRM that takes none is not asked again at once.
        self.more = len(rows) > len(messages) and any(
            isinstance(i, str) and i in sent for i in answer.get("accepted", []))
        for message_id in answer.get("accepted", []):
            if isinstance(message_id, str) and message_id in sent:
                await state.crm_write("DELETE FROM crm_outbox WHERE id = ?", (message_id,))
        for item in answer.get("rejected", []):
            if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"] in sent:
                reason = _line(str(item.get("reason") or "").replace(key, "[key]"), 200)
                await state.crm_write("UPDATE crm_outbox SET status = 'rejected', reason = ? WHERE id = ?",
                                      (reason, item["id"]))
        work = await self._save(answer.get("work", [])[:MAX_WORK])
        for wid, kind in work:
            try:
                await self._do(wid)
            except Exception as e:
                logger.warning(f"CRM link: a piece of work failed: {type(e).__name__}")
                # A never-contact request is kept and tried again when it comes back.
                if kind != "contact.block":
                    await self._report(wid, "failed", "Detective Leads couldn't do this. See its log.")
        left = await state.crm_rows("SELECT COUNT(*) AS n FROM crm_outbox WHERE status = 'waiting'")
        self._busy = bool(work or left[0]["n"] or self.tasks)
        return ""

    async def _failed(self, error: LinkError, messages: list, limit: int) -> None:
        state = self.state
        self._busy = False
        await state.set_setting("crm_error", str(error))
        if error.status == 401:
            await state.set_setting("crm_stopped", CONNECT_AGAIN)
            return
        if error.status == 413 and messages:       # send less next time
            if len(messages) > 1:
                await state.set_setting("crm_batch", str(max(1, min(limit, len(messages)) // 2)))
            else:
                await state.crm_write("UPDATE crm_outbox SET status = 'rejected', "
                                      "reason = 'Too large for the CRM' WHERE id = ?", (messages[0]["id"],))
        failures = int(await state.get_setting("crm_failures") or 0) + 1
        await state.set_setting("crm_failures", str(failures))
        wait = BACKOFF[min(failures, len(BACKOFF)) - 1]
        if error.status == 429:                    # too many wrong keys: it waits 15 minutes
            wait = max(wait, 900)
        await state.set_setting("crm_next_try", (self.clock() + timedelta(seconds=wait)).isoformat())

    def interval(self) -> int:
        if self.more:
            return 0
        if urlparse(self.settings()[0].crm.url).hostname in ("localhost", "127.0.0.1"):
            return SAME_COMPUTER_SECONDS
        return BUSY_SECONDS if self._busy or self.tasks else IDLE_SECONDS

    # ── What to send ──

    async def collect(self, config) -> None:
        """Queue whatever is new or changed since it was last queued."""
        state = self.state
        country = call_list.country_code(config)
        dnc = live_do_not_contact(config)
        sent = {(r["type"], r["key"]): r["digest"]
                for r in await state.crm_rows("SELECT * FROM crm_sent")}
        queued_at = self._now()

        async def queue(kind, key, data, at=""):
            digest = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
            if sent.get((kind, key)) != digest:
                await state.crm_queue(kind, key, data, at or queued_at, digest)
                sent[(kind, key)] = digest

        companies = {r["id"]: state._company_from_row(r) for r in await state.crm_rows(
            "SELECT * FROM companies ORDER BY created_at, id")}
        published, calls = await state.published_contacts(), await state.get_calls()
        people: dict[str, list[dict]] = {}
        refs: dict[str, str] = {}                       # prospect id -> lead ref
        for p in await state.crm_rows(
                "SELECT id, company_id, first_name, last_name, email, email_status, phone, score, status, "
                "company, industry, lead_source FROM prospects ORDER BY score DESC, created_at, id"):
            ref = f"c_{p['company_id']}" if p["company_id"] in companies else f"p_{p['id']}"
            refs[p["id"]] = ref
            people.setdefault(ref, []).append(p)
        found = {r["company_id"]: r for r in await state.crm_rows(
            "SELECT f.company_id, f.work_id, w.data_json FROM crm_found f "
            "LEFT JOIN crm_work w ON w.id = f.work_id")}
        about = {r["company_id"]: r["about"] for r in await state.crm_rows("SELECT * FROM crm_about")}
        blocked_phones = await state.blocked_phones()

        leads = []
        for ref in dict.fromkeys([*(f"c_{i}" for i in companies), *people]):
            company = companies.get(ref[2:]) if ref.startswith("c_") else None
            persons = people.get(ref, [])
            contacts = published.get(company.id, []) if company else []
            phones = [c["value"] for c in contacts if c["kind"] == "phone"]
            phones += [company.phone] if company else []
            phones += [p["phone"] for p in persons]
            phones = list(dict.fromkeys(n for n in (normalise_phone(v, country) for v in phones) if n))
            likely = call_list._whatsapp_number(phones)         # a mobile before a landline
            phones.sort(key=lambda n: n != likely)
            listed = [c["value"] for c in contacts if c["kind"] == "email"]
            own = [p["email"] for p in persons if p["email"]]
            emails = list(dict.fromkeys(e.strip().lower() for e in [*listed, *own]))
            usable = {e.strip().lower() for e in listed} | {
                p["email"].strip().lower() for p in persons
                if p["email"] and p["email_status"] not in ("guess", "invalid")}
            domain = company.domain if company else ""
            if not (phones or usable or domain):
                continue
            leads.append((ref, company, persons, phones, emails, usable, domain))

        suppressed = await state.suppressed_among(
            [a for *_, emails, _, domain in leads for a in (*emails, *([f"x@{domain}"] if domain else []))])
        for ref, company, persons, phones, emails, usable, domain in leads:
            call = calls.get(company.id, {}) if company else {}
            addresses = [*emails, *([f"x@{domain}"] if domain else [])]
            barred = (call.get("status") == call_list.DO_NOT_CONTACT
                      or not blocked_phones.isdisjoint(phones)
                      or any(suppressed.get(a, "bounced") != "bounced" or do_not_contact_match(a, dnc)
                             for a in addresses))
            good = [e for e in emails if e in usable and e not in suppressed]
            phone, email = (phones[0] if phones else ""), (good[0] if good else "")
            if barred:
                # Already over there: tell the CRM once that it may not be contacted.
                if ("lead.upsert", ref) in sent:
                    for p, e in [(p, "") for p in phones] + [("", e[:254]) for e in emails]:
                        await queue("contact.blocked", f"lead:{ref}:{p or e}",
                                    {"phone": p, "email": e, "reason": "On Detective Leads' never-contact list"})
                continue
            first = persons[0] if persons else {}
            person = " ".join(x for x in (first.get("first_name"), first.get("last_name")) if x)
            search = found.get(company.id) if company else None
            asked = json.loads(search["data_json"] or "{}") if search else {}
            score, reason = None, ""
            if company:
                score, reason, _ = call_list._score(company, contacts, call, config)
                if not contacts and first.get("score"):
                    score = first["score"]
            elif first.get("score"):
                score = first["score"]
            city = (company.location if company else "") or asked.get("where", "")
            await queue("lead.upsert", ref, {
                "ref": ref,
                "name": _line((company.name if company else "") or person or first.get("company") or email, 200),
                "phone": phone, "email": email[:254],
                "other_phones": phones[1:6], "other_emails": [e[:254] for e in good[1:6]],
                "website": _line((company.website or company.domain) if company else "", 500),
                "city": _line(city.split(",")[0].split(";")[0], 200),
                "category": _line((company.industry if company else first.get("industry"))
                                  or asked.get("what", ""), 200),
                "score": max(0, min(100, int(score))) if score is not None else None,
                "reason": _line(reason, 500),
                "source": _line(company.source if company and company.source else first.get("lead_source"), 100),
                "work_id": search["work_id"] if search else "",
                **({"about": about[company.id]} if company and company.id in about else {})})

        await self._collect_blocks(queue, calls, published, dnc, country)
        known = {key for kind, key in sent if kind == "lead.upsert"}
        await self._collect_drafts(queue, refs, known)
        await self._collect_replies(queue, sent, refs, known, country)
        for m in await state.crm_rows("SELECT id, prospect_id, starts_at, status, created_at FROM meetings "
                                      "ORDER BY created_at, rowid"):
            if m["status"] == "booked" and refs.get(m["prospect_id"]) in known:
                await queue("lead.meeting", m["id"], {"ref": refs[m["prospect_id"]],
                                                      "starts_at": _iso(m["starts_at"]) or None},
                            _iso(m["created_at"]))

    async def _collect_blocks(self, queue, calls, published, dnc, country) -> None:
        # One number can be on two lists with two reasons. The first one counts,
        # or each round would look like a change and be sent again.
        seen = set()

        async def block(key, phone, email, reason):
            if (phone or email) and key not in seen:
                seen.add(key)
                await queue("contact.blocked", key, {"phone": phone, "email": email[:254],
                                                     "reason": _line(reason, 200)})

        # A bounced address is dead, not someone saying no.
        for s in await self.state.crm_rows(
                "SELECT value, reason FROM suppressions WHERE kind = 'address' "
                "AND reason != 'bounced' ORDER BY rowid"):
            await block(f"a:{s['value']}", "", s["value"], s["reason"])
        for b in await self.state.crm_rows("SELECT phone, reason FROM phone_blocks ORDER BY rowid"):
            await block(f"t:{b['phone']}", normalise_phone(b["phone"], country), "", b["reason"])
        for entry in dnc:
            if _EMAIL.fullmatch(entry):
                await block(f"a:{entry}", "", entry, "manual")
        for company_id, call in calls.items():
            if call.get("status") != call_list.DO_NOT_CONTACT:
                continue
            for c in published.get(company_id, []):
                if c["kind"] == "phone":
                    await block(f"t:{c['value']}", normalise_phone(c["value"], country), "", "do not contact")
                else:
                    await block(f"a:{c['value']}", "", c["value"], "do not contact")

    async def _collect_drafts(self, queue, refs, known) -> None:
        for item in await self.state.crm_rows("SELECT * FROM outbox ORDER BY created_at, rowid"):
            ref = refs.get(item["prospect_id"])
            if ref not in known or item["status"] not in _DRAFT_STATUS:
                continue
            status, note = _DRAFT_STATUS[item["status"]], _line(item["error"], 500)
            if status == "waiting" and note.startswith(HELD_FOR_REVIEW):
                status = "held"
            full = (item["to_email"] or "", item["subject"] or "", item["body"] or "")
            to, subject, body = full[0][:254], full[1][:500], full[2][:BODY_MAX]
            if (to, subject, body) != full:
                status, note = "held", "Too long to review here: read and approve it in Detective Leads."
            await queue("draft.upsert", item["id"], {
                "draft_id": item["id"], "ref": ref, "to": to, "subject": subject, "body": body,
                "version": version_of(to, subject, body), "status": status, "note": note})

    async def _collect_replies(self, queue, sent, refs, known, country) -> None:
        state = self.state
        for event in await state.crm_rows(
                "SELECT id, payload_json, created_at FROM events WHERE type = 'reply.received' "
                "AND id NOT IN (SELECT key FROM crm_sent WHERE type = 'lead.reply') ORDER BY created_at, rowid"):
            data = json.loads(event["payload_json"] or "{}")
            ref = refs.get((data.get("person") or {}).get("id"))
            if ref in known:
                await queue("lead.reply", event["id"], {
                    "ref": ref, "channel": "email", "intent": _line(data.get("intent"), 40),
                    "text": _cut(data.get("text"), 4000), "needs_you": bool(data.get("needs_you"))},
                    _iso(event["created_at"]))
        texts = await state.crm_rows("SELECT id, prospect_id, phone, body, held_at, created_at FROM texts "
                                     "WHERE direction = 'in' ORDER BY created_at, rowid")
        if not texts:
            return
        owners, _ = await call_list.phone_book(state, country)
        for text in texts:
            companies = sorted(owners.get(normalise_phone(text["phone"], country), ()))
            ref = refs.get(text["prospect_id"]) or (f"c_{companies[0]}" if companies else None)
            if ref in known:
                await queue("lead.reply", text["id"], {
                    "ref": ref, "channel": "text", "intent": "", "text": _cut(text["body"], 4000),
                    "needs_you": bool(text["held_at"])}, _iso(text["created_at"]))

    # ── Work ──

    async def _report(self, work_id: str, status: str, note: str = "", *, estimate: dict | None = None,
                      found: int = 0, state_as: str = "") -> None:
        """Tell the CRM how a piece of work stands. ``state_as`` is what is
        recorded here when it differs from what is reported."""
        data = {"work_id": work_id, "status": status, "estimate": estimate, "found": int(found),
                "note": _line(note, 500)}
        await self.state.crm_write("UPDATE crm_work SET status = ?, update_json = ? WHERE id = ?",
                                   (state_as or status, json.dumps(data), work_id))
        await self.state.crm_queue("work.update", work_id, data, self._now())

    async def _save(self, items: list) -> list[tuple[str, str]]:
        """Store the work before anything is done or answered. Returns (id,
        type) of each, never-contact requests first."""
        saved = []
        for item in items:
            if not (isinstance(item, dict) and isinstance(item.get("id"), str)
                    and _WORK_ID.fullmatch(item["id"])):
                continue
            kind = _line(item.get("type"), 40)
            data = item.get("data") if isinstance(item.get("data"), dict) else {}
            data = {k: data[k] for k in (
                "what", "where", "source", "limit", "max_spend", "estimate_id", "expires_at", "draft_id",
                "version", "decision", "by", "phone", "email", "ref", "result", "follow_up") if k in data}
            data = {k: v[:300] if isinstance(v, str) else v for k, v in data.items()
                    if v is None or isinstance(v, (str, int, float))}
            await self.state.crm_write(
                "INSERT OR IGNORE INTO crm_work (id, type, data_json, status) VALUES (?, ?, ?, 'claimed')",
                (item["id"], kind, json.dumps(data)))
            saved.append((item["id"], kind))
        return sorted(saved, key=lambda w: w[1] != "contact.block")

    async def _do(self, wid: str) -> None:
        """Do one piece of saved work, or say again how it ended."""
        state = self.state
        row = (await state.crm_rows("SELECT type, data_json, status, update_json FROM crm_work WHERE id = ?",
                                    (wid,)))[0]
        if row["status"] in _FINAL:
            # The CRM still asks, so it hasn't heard.
            if row["update_json"] and not await state.crm_rows(
                    "SELECT 1 FROM crm_outbox WHERE type = 'work.update' AND key = ?", (wid,)):
                await state.crm_queue("work.update", wid, json.loads(row["update_json"]), self._now())
            return
        if row["status"] != "claimed":
            return                      # a search on its way
        data = json.loads(row["data_json"])
        config, _ = self.settings()
        handler = {"search.estimate": self._estimate, "search.run": self._run,
                   "draft.decide": self._decide, "contact.block": self._block,
                   "lead.result": self._result, "lead.won": self._won,
                   "resend.all": self._resend}.get(row["type"])
        if handler is None:
            await self._report(wid, "failed", "Detective Leads doesn't know this kind of work.")
            return
        await handler(wid, data, config)

    def _too_late(self, data: dict) -> bool:
        """A yes runs out. Both times are the CRM's: this computer's clock
        isn't trusted. No ``expires_at`` (a free search) never runs out; one
        that can't be judged has."""
        if data.get("expires_at") in (None, ""):
            return False
        until = _moment(data["expires_at"])
        return (until is None or self._crm_now is None
                or self._crm_now + max(self.clock() - self._heard, timedelta()) >= until)

    async def _resend(self, wid, data, config) -> None:
        await self.state.crm_resend()
        await self._report(wid, "done")

    def _plan(self, data: dict, config) -> tuple[dict | None, str]:
        """A search as discovery takes it, on a copy of the config: the saved
        one is never changed."""
        what, where = _phrase(data.get("what")), _phrase(data.get("where"))
        source, limit = data.get("source"), data.get("limit")
        if not what or not where:
            return None, "Say what to look for and where, in a few plain words."
        if not isinstance(source, str) or source not in discover.PROVIDERS:
            return None, "Detective Leads has no such source."
        if type(limit) is not int or not 1 <= limit <= 200:
            return None, "The number of leads must be from 1 to 200."
        if source == "osm" and not discover.OpenStreetMap()._tags(what):
            return None, NOT_ON_THE_MAP
        places = [p.strip() for p in where.split(";") if p.strip()][:5]
        if not places:
            return None, "Say where to look."
        # The owner's own spelling wins, so their coordinates and scores apply.
        types = {t.lower(): t for t in config.icp.industries}
        areas = {g.lower(): g for g in config.icp.geography}
        search = config.model_copy(deep=True)
        search.icp.industries = [types.get(what.lower(), what)]
        search.icp.geography = [areas.get(p.lower(), p) for p in places]
        search.icp.keyword_variants = {}
        queries = discover.build_queries(search, depth=max(10, min(30, limit)), limit=limit)
        amount = _round_up(discover.estimate_cost(source, queries))
        return {"config": search, "source": source, "queries": queries,
                "estimate": {"amount": amount, "currency": "USD", "searches": len(queries)}}, ""

    async def _estimate(self, wid, data, config) -> None:
        plan, problem = self._plan(data, config)
        if plan is None:
            await self._report(wid, "failed", problem)
            return
        provider = discover.PROVIDERS[plan["source"]]
        missing = provider.missing_keys(load_env().model_dump())
        note = f"Needs {', '.join(k.upper() for k in missing)} in Detective Leads' .env" if missing else ""
        await self._report(wid, "estimated", note, estimate=plan["estimate"])

    async def _run(self, wid, data, config) -> None:
        plan, problem = self._plan(data, config)
        cap = data.get("max_spend")
        if self._too_late(data):
            problem = TOO_LATE
        elif plan and not (type(cap) in (int, float) and math.isfinite(cap) and 0 <= cap <= 10_000):
            problem = "The spending limit is missing or not a number."
        elif plan and plan["estimate"]["amount"] > cap:
            problem = (f"Not run: it would cost ${plan['estimate']['amount']:.4f}, "
                       f"more than the ${cap:.4f} allowed.")
        estimate_id = data.get("estimate_id")
        paid = bool(plan) and plan["estimate"]["amount"] > 0
        if not problem and paid:
            if not data.get("expires_at") or not await self.state.crm_rows(
                    "SELECT 1 FROM crm_work WHERE id = ? AND type = 'search.estimate' AND status = 'estimated'",
                    (str(estimate_id),)):
                problem = "Not run: a paid search needs its estimate and a yes that runs out."
            elif await self.state.crm_rows(
                    "SELECT 1 FROM crm_work WHERE type = 'search.run' AND id != ? AND status IN "
                    "('queued', 'running', 'done') AND json_extract(data_json, '$.estimate_id') = ?", (wid, estimate_id)):
                problem = "Not run: this search was already started."
        if not problem and isinstance(estimate_id, str):
            rows = await self.state.crm_rows(
                "SELECT data_json FROM crm_work WHERE id = ? AND type = 'search.estimate'", (estimate_id,))
            then = json.loads(rows[0]["data_json"]) if rows else None
            if then and any(then.get(k) != data.get(k) for k in ("what", "where", "source", "limit")):
                problem = "Not run: the search differs from the one that was costed."
        if problem:
            await self._report(wid, "failed", problem, estimate=plan and plan["estimate"])
            return
        await self._report(wid, "received", estimate=plan["estimate"], state_as="queued")
        self._launch(wid, plan, data)

    async def spent_today(self, config, but: str = "") -> float:
        """What paid searches from the CRM may have spent since midnight here:
        the limit approved for each that started, however it ended. ``but``
        leaves one out."""
        zone = pytz.timezone(operator_timezone(config))
        today = self.clock().astimezone(zone).date()
        start = zone.localize(datetime.combine(today, time())).astimezone(timezone.utc)
        rows = await self.state.crm_rows("SELECT data_json FROM crm_work WHERE paid_at >= ? AND id != ?",
                                         (start.isoformat(timespec="seconds"), but))
        return sum(float(json.loads(r["data_json"])["max_spend"]) for r in rows)

    async def _over_the_day(self, wid: str, cap: float) -> str:
        """Why a paid search may not start today, or ""."""
        config, _ = self.settings()
        most = config.crm.max_daily_spend
        if not most:
            return "Not run: paid searches from the CRM are off in Detective Leads (crm.max_daily_spend)."
        spent = await self.spent_today(config, but=wid)
        if spent + cap <= most + 1e-9:
            return ""
        return (f"Not run: Detective Leads allows ${most:.2f} a day for searches from the CRM, "
                f"${spent:.2f} is used and this one may cost ${cap:.2f}.")

    def _launch(self, wid: str, plan: dict, data: dict) -> None:
        self._active.add(wid)
        task = asyncio.create_task(self._search_now(wid, plan, data))
        self.tasks.add(task)
        task.add_done_callback(lambda t: (self.tasks.discard(t), self._active.discard(wid)))

    async def _search_now(self, wid: str, plan: dict, data: dict) -> None:
        estimate = plan["estimate"]
        try:
            async with self._search:
                if self._too_late(data):            # it waited behind another search
                    await self._report(wid, "failed", TOO_LATE, estimate=estimate)
                    return
                if estimate["amount"] > 0:
                    if problem := await self._over_the_day(wid, float(data["max_spend"])):
                        await self._report(wid, "failed", problem, estimate=estimate)
                        return
                    await self.state.crm_write("UPDATE crm_work SET paid_at = ? WHERE id = ?", (
                        self.clock().astimezone(timezone.utc).isoformat(timespec="seconds"), wid))
                # Written before anything can be spent: a restart from here on
                # reports it failed instead of running it again.
                await self._report(wid, "running", estimate=estimate)
                recording = _Recording(self.state, wid)
                report = await discover.run_discovery(
                    recording, plan["config"], plan["source"], plan["queries"],
                    max_spend=float(data["max_spend"]))
                if not report.queries_ran:         # it stopped before asking anyone: nothing spent
                    await self.state.crm_write("UPDATE crm_work SET paid_at = '' WHERE id = ?", (wid,))
            await self._read_sites(recording.ids)
            unlisted = await recording.unlisted()
            found = report.new_companies + report.known_companies - unlisted
            failed = report.queries_succeeded == 0
            label = discover.PROVIDERS[plan["source"]].label
            note = {
                "over budget": "Not run: it would cost more than the limit.",
                "not configured": f"{label} isn't set up in Detective Leads.",
                "no confirmed signals": "Confirm signals in Detective Leads first (Set up, Signals).",
                "paused": "Searching is paused in Detective Leads.",
                "budget reached": "Stopped at the spending limit.",
                "": "" if not report.errors else MAP_BUSY if any("Overpass mirror" in e for e in report.errors)
                    else "Some searches failed. See Detective Leads' log.",
            }.get(report.stopped, "The source stopped early. See Detective Leads' log.")
            if failed and not note:
                note = "The search failed. See Detective Leads' log."
            if unlisted:
                note = f"{note} {unlisted} more had no phone, email or website, so they are not in the list.".strip()
            await self._report(wid, "failed" if failed else "done", note, estimate=estimate, found=found)
        except Exception as e:
            logger.warning(f"CRM link: a search failed: {type(e).__name__}")
            await self._report(wid, "failed", "The search failed. See Detective Leads' log.",
                               estimate=estimate)

    async def _read_sites(self, ids: set[str]) -> None:
        """The phones and emails on the websites of the businesses a search
        found, so there is a number to call or message, and what each site says
        about the business. Free, and only a help: what goes wrong here doesn't
        fail the search."""
        about: dict[str, str] = {}
        found = [self.state._company_from_row(r) for r in await self.state.crm_rows("SELECT * FROM companies")
                 if r["id"] in ids]
        try:
            async with public_http_client(timeout=15, headers={"User-Agent": site_contacts.USER_AGENT}) as client:
                await asyncio.wait_for(site_contacts.read_sites(
                    self.state, client, self.settings()[0].texting.default_country_code, companies=found,
                    about=about), SITES_SECONDS)
        except Exception as e:
            logger.warning(f"CRM link: not every website was read: {type(e).__name__}")
        for company_id, said in about.items():
            await self.state.crm_write("INSERT INTO crm_about VALUES (?, ?) ON CONFLICT (company_id) "
                                       "DO UPDATE SET about = excluded.about", (company_id, said))

    async def recover(self) -> None:
        """Call once, holding the lock. Work a stopped Sellbird left unfinished
        is done when the CRM sends it again, with its clock to judge the yes;
        a paid search that had started is never run again by itself."""
        for row in await self.state.crm_rows(
                "SELECT id, type, status, update_json FROM crm_work "
                "WHERE status IN ('queued', 'running') ORDER BY rowid"):
            estimate = json.loads(row["update_json"] or "{}").get("estimate") or {}
            if row["status"] == "running" and estimate.get("amount", 1) > 0:
                await self._report(row["id"], "failed", STOPPED_HALFWAY, estimate=estimate or None)
            else:
                await self.state.crm_write("UPDATE crm_work SET status = 'claimed' WHERE id = ?",
                                           (row["id"],))

    async def _decide(self, wid, data, config) -> None:
        if not config.crm.approvals:
            await self._report(wid, "failed", "Approving from the CRM is off in Detective Leads.")
            return
        decision, draft_id = data.get("decision"), data.get("draft_id")
        if decision not in ("approve", "reject") or not isinstance(draft_id, str):
            await self._report(wid, "failed", "That isn't a decision on a draft.")
            return
        state = self.state
        item = await state.get_outbox_item(draft_id[:80])
        if item is None:
            await self._report(wid, "failed", "There is no such draft.")
            return
        shown = (item["to_email"] or "", item["subject"] or "", item["body"] or "")
        if data.get("version") != version_of(*shown):
            await self._report(wid, "failed", "The text changed since it was read. Read it again.")
            return
        # Already so (a crash after doing it, before saying so)?
        done = (item["status"] in ("approved", "sending", "sent") and item.get("approved_by") == "you"
                if decision == "approve" else item["status"] == "rejected")
        if not done:
            if not data.get("expires_at") or self._too_late(data):
                await self._report(wid, "failed", TOO_LATE)
                return
            if decision == "reject":
                done = await state.reject_outbox_item(item["id"])
            elif len(shown[0]) <= 254 and len(shown[1]) <= 500 and len(shown[2]) <= BODY_MAX:
                # The same step as Approve in the dashboard, refused for a held or
                # changed email; the Sender checks the rest.
                done = await state.approve_outbox(item["id"], expected=shown)
        if not done:
            # The CRM shows it as waiting, so it missed what happened to it
            # (put back from an older copy): say how it stands.
            await state.crm_write("UPDATE crm_sent SET digest = '' WHERE type = 'draft.upsert' AND key = ?",
                                  (item["id"],))
            current = await state.get_outbox_item(item["id"])
            held = (current["error"] or "").startswith(HELD_FOR_REVIEW) or len(shown[2]) > BODY_MAX
            await self._report(wid, "failed", "This email is held. Open it in Detective Leads." if held
                               else "That email is no longer waiting.")
            return
        await state.log_action("crm_decision", "user", {
            "outbox_id": item["id"], "decision": decision, "by": _line(data.get("by"), 100)})
        await self._report(wid, "done")

    async def _never(self, company, config, note: str = "") -> None:
        """"Do not contact" on the call list, which blocks every number and
        address of the business and cancels what is queued."""
        old = (await self.state.get_calls(company.id)).get(company.id, {})
        contacts = (await self.state.published_contacts()).get(company.id, [])
        await call_list.save_outcome(
            self.state, company, contacts, old, call_list.DO_NOT_CONTACT, old.get("notes") or note,
            country=call_list.country_code(config))

    async def _block(self, wid, data, config) -> None:
        state = self.state
        country = call_list.country_code(config)
        phone = normalise_phone(_cut(data.get("phone"), 40), country)
        email = _cut(data.get("email"), 255).strip().lower()
        if len(email) > 254 or not _EMAIL.fullmatch(email):
            email = ""
        if not phone and not email:
            await self._report(wid, "failed", "There is no valid phone number or email address.")
            return
        companies = set()
        if phone:
            await state.block_phone(phone, "manual", "crm")
            await state.cancel_texts_for(phone, "on your do-not-contact list")
            owners, _ = await call_list.phone_book(state, country)
            companies |= owners.get(phone, set())
        if email:
            await state.add_suppression("address", email, "manual", "crm")
            await state.cancel_outbox_to(email, "on your do-not-contact list")
            companies |= {r["company_id"] for r in await state.crm_rows(
                "SELECT company_id FROM prospects WHERE lower(email) = ? "
                "UNION SELECT company_id FROM company_contacts WHERE kind = 'email' AND lower(value) = ?",
                (email, email))}
        for company_id in companies:
            if company := await state.get_company(company_id or ""):
                await self._never(company, config)
        await self._report(wid, "done")

    async def _lead(self, ref):
        """(company or None, its people) for a ref we sent, else (None, [])."""
        if not isinstance(ref, str) or len(ref) > 80:
            return None, []
        if ref.startswith("c_") and (company := await self.state.get_company(ref[2:])):
            return company, await self.state.get_contacts_for_company(company.id)
        if ref.startswith("p_") and (person := await self.state.get_prospect(ref[2:])):
            return None, [person]
        return None, []

    async def _result(self, wid, data, config) -> None:
        state = self.state
        company, people = await self._lead(data.get("ref"))
        if company is None and not people:
            await self._report(wid, "failed", "There is no such lead.")
            return
        code = _cut(data.get("result"), 40).strip().lower()
        if not re.fullmatch(r"[a-z_]{1,40}", code):
            await self._report(wid, "failed", "That isn't a result.")
            return
        line = f"CRM: {code}"
        if code == "bought":
            await self._close(company, people, config, line)
            await self._report(wid, "done")
            return
        status = RESULT_STATUS.get(code, "")
        follow_up = data.get("follow_up")
        try:
            if not status or follow_up in (None, ""):
                when = ...
            elif isinstance(follow_up, str) and re.fullmatch(r"\d{4}-\d\d-\d\d", follow_up):
                zone = pytz.timezone(operator_timezone(config))
                day = datetime.fromisoformat(follow_up).date()
                when = call_list.follow_up_time(zone.localize(datetime.combine(day, time(10))).isoformat())
            else:
                when = call_list.follow_up_time(follow_up)
        except (ValueError, pytz.UnknownTimeZoneError):
            await self._report(wid, "failed", "That isn't a follow-up date.")
            return
        if code == "price_too_high" and when is not ...:
            status = "call back"            # a date to try again isn't a final no
        if company:
            old = (await state.get_calls(company.id)).get(company.id, {})
            contacts = (await state.published_contacts()).get(company.id, [])
            await call_list.save_outcome(
                state, company, contacts, old, status or old.get("status") or call_list.NOT_CALLED,
                _noted(old, line), follow_up_at=when, country=call_list.country_code(config))
        else:
            for person in people:
                if status in (_SAID_NO, call_list.DO_NOT_CONTACT):
                    await state.cancel_pending_outbox_for_prospect(person.id, "said no on a call")
                    await state.update_prospect_status(person.id, "lost")
                if status == call_list.DO_NOT_CONTACT:
                    if person.email:
                        await state.add_suppression("address", person.email, "manual", "call list")
                    if number := normalise_phone(person.phone, call_list.country_code(config)):
                        await state.block_phone(number, "opted_out", "call list")
        await self._report(wid, "done", "" if code in RESULT_STATUS else "Saved as a note.")

    async def _won(self, wid, data, config) -> None:
        company, people = await self._lead(data.get("ref"))
        if company is None and not people:
            await self._report(wid, "failed", "There is no such lead.")
            return
        await self._close(company, people, config, "CRM: won")
        await self._report(wid, "done")

    async def _close(self, company, people, config, line: str) -> None:
        """They bought: mark them won and write no more to them."""
        state = self.state
        for person in people:
            await state.cancel_pending_outbox_for_prospect(person.id, "won in the CRM")
            await state.set_stage(person.id, "won", by="you", reason="won in the CRM", manual=True)
            await state.update_prospect_status(person.id, "closed")     # nothing more is written to them
            if number := normalise_phone(person.phone, call_list.country_code(config)):
                await state.cancel_texts_for(number, "they are a customer now")
        if company:
            old = (await state.get_calls(company.id)).get(company.id, {})
            contacts = (await state.published_contacts()).get(company.id, [])
            await call_list.save_outcome(state, company, contacts, old, "demo booked", _noted(old, line),
                                         follow_up_at=None, country=call_list.country_code(config))
            await state.mark_prospects_checked(company.id)    # no new people to write to there


def _noted(old: dict, line: str) -> str:
    """The call notes with ``line`` under them, once."""
    notes = old.get("notes") or ""
    if line not in notes.split("\n"):
        notes = "\n".join(x for x in (notes, line) if x)[:call_list.NOTES_MAX]
    return notes


def _http_problem(status: int) -> str:
    if status == 401:
        return CONNECT_AGAIN
    if 300 <= status < 400:
        return "The CRM address redirects. Connect with the address it redirects to."
    if status == 426:
        return "The CRM doesn't support this version of the link. Update both."
    return f"The CRM answered with an error (HTTP {status})."


async def sync_once(link: CrmLink) -> str:
    """`sellbird crm sync`: now, until all that waited has gone, waiting for any
    search it starts."""
    lock = hold_loop_lock(lock_path(link.state))
    if lock is None:
        return "Another Detective Leads is already syncing with the CRM."
    try:
        await link.recover()
        problem = await link.round(manual=True)
        while link.more:
            problem = await link.round(manual=True)
        if link.tasks:
            await asyncio.gather(*list(link.tasks), return_exceptions=True)
            problem = await link.round(manual=True)
        return problem
    finally:
        release_loop_lock(lock)


async def run_loop(stop_event: asyncio.Event, link: CrmLink | None = None) -> None:
    """Sync every minute, every ten seconds while busy, at once while there is
    more to send than fits in one request, until ``stop_event``.
    Runs beside the heartbeat (quiet hours and pauses don't stop it: it sends
    no email) and in `sellbird crm sync --watch`. Nothing raises out of it."""
    lock = None
    last = ""
    try:
        while not stop_event.is_set():
            wait = IDLE_SECONDS
            try:
                if link is None:
                    from sellbird.state import StateManager
                    link = CrmLink(StateManager())
                config, key = link.settings()
                if config.crm.url and key:
                    if lock is None and (lock := hold_loop_lock(lock_path(link.state))):
                        await link.state.init_db()
                        await link.recover()
                    if lock:
                        problem = await link.round()
                        if problem not in ("", "waiting", last):
                            logger.warning(f"CRM link: {problem}")
                        if problem != "waiting":
                            last = problem
                        wait = link.interval()
            except Exception as e:
                logger.warning(f"CRM link: this round failed: {type(e).__name__}")
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=wait)
            except asyncio.TimeoutError:
                pass
    finally:
        if link is not None:
            for task in list(link.tasks):
                task.cancel()
        release_loop_lock(lock)
