"""Businesses to call or write to, from a CSV someone put together.

A business needs a name and one way to look it up: a phone, an email or a
website. No person and no email are required, so a shop that publishes only
a phone number is kept. Nobody is contacted.
"""

from __future__ import annotations

import csv
import io
import re

from sellbird.collectors.discover import is_junk, normalize_domain
from sellbird.consent import normalise_phone
from sellbird.gate import do_not_contact_match
from sellbird.models.company import Company

COLUMNS = ("name", "type", "area", "website", "phone", "email", "source", "reason")
_EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


def _split(value: str) -> list[str]:
    return [v.strip() for v in re.split(r"[;,|\n]", value or "") if v.strip()]


def read_rows(text: str, country: str) -> tuple[list[dict], list[str]]:
    """(businesses, problems). Every row left out, and every contact dropped
    from a row that was kept, has a line in ``problems``."""
    reader = csv.DictReader(io.StringIO(text))
    rows, problems = [], []
    if "name" not in {(f or "").strip().lower() for f in reader.fieldnames or []}:
        return [], [f"The first row must name the columns: {', '.join(COLUMNS)}"]
    for line, raw in enumerate(reader, start=2):
        row = {(k or "").strip().lower(): (v or "").strip()
               for k, v in raw.items() if isinstance(v, str)}
        row = {k: row.get(k, "") for k in COLUMNS}
        phones, emails = [], []
        for value in _split(row["phone"]):
            phone = normalise_phone(value, country)
            if not phone:
                problems.append(f"Row {line}: not a full phone number, left out")
            elif phone not in phones:
                phones.append(phone)
        for value in _split(row["email"].lower()):
            if not _EMAIL.fullmatch(value):
                problems.append(f"Row {line}: not an email address, left out")
            elif value not in emails:
                emails.append(value)
        domain = normalize_domain(row["website"]) if row["website"] else ""
        if domain and is_junk(domain):
            # A directory or social page is a listing, not the business's own site.
            row["source"] = row["source"] or row["website"]
            domain = row["website"] = ""
        if not row["name"]:
            problems.append(f"Row {line}: no name, left out")
        elif not (phones or emails or domain):
            problems.append(f"Row {line}: no phone, email or website, left out")
        else:
            rows.append({**row, "phones": phones, "emails": emails, "domain": domain})
    return rows, problems


async def never_contact(state, businesses: list[tuple[list[str], list[str], str]], dnc: list[str]) -> list[bool]:
    """For each (phones, emails, website domain): is any of them one nobody may use?"""
    # A domain is looked up as an address on it, as the send gate does.
    addresses = [[*emails, *([f"x@{domain}"] if domain else [])] for _, emails, domain in businesses]
    blocked = await state.blocked_phones()
    suppressed = await state.suppressed_among([a for group in addresses for a in group])
    return [not blocked.isdisjoint(phones)
            or any(a.strip().lower() in suppressed or do_not_contact_match(a, dnc) for a in group)
            for (phones, _, _), group in zip(businesses, addresses)]


async def add(state, rows: list[dict], dnc: list[str]) -> dict[str, int]:
    """Record businesses. One already on file (same phone, website, or name
    with area) gains the new contacts instead of a second entry."""
    counts = {"added": 0, "known": 0, "never_contact": 0}
    never = await never_contact(state, [(r["phones"], r["emails"], r["domain"]) for r in rows], dnc)
    for row, barred in zip(rows, never):
        if barred:
            counts["never_contact"] += 1
            continue
        company_id = await state.match_company(row["phones"], row["domain"], row["name"], row["area"])
        if company_id:
            counts["known"] += 1
            if row["domain"]:
                await state.set_company_website(company_id, row["domain"], row["website"])
        else:
            counts["added"] += 1
            company_id = await state.add_company(Company(
                name=row["name"], domain=row["domain"], website=row["website"],
                industry=row["type"], location=row["area"],
                phone=row["phones"][0] if row["phones"] else "",
                source="list", source_url=row["source"]))
        for kind, values in (("phone", row["phones"]), ("email", row["emails"])):
            for value in values:
                await state.add_company_contact(company_id, kind, value, row["source"])
        if row["reason"]:
            await state.set_call(company_id, reason=row["reason"], reason_code="noted")
    return counts
