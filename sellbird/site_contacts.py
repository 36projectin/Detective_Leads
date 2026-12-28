"""What a business publishes on its own website: phones, emails, and how it
takes enquiries. Reads at most three pages, only where robots.txt allows.
"""

from __future__ import annotations

import asyncio
import html as htmllib
import re
from dataclasses import dataclass, field
from urllib.parse import unquote, urljoin
from urllib.robotparser import RobotFileParser

import httpx

from sellbird.about import USER_AGENT
from sellbird.collectors.discover import normalize_domain
from sellbird.collectors.people import _strip_code, emails_on_page, general_address
from sellbird.consent import normalise_phone
from sellbird.models.prospect import COMPANY_INBOX_SOURCE, Prospect
from sellbird.state import FREE_MAIL_DOMAINS, _utcnow

MAX_PAGES = 3
PAUSE_SECONDS = 1.0
SITES_AT_ONCE = 5
ABOUT_LENGTH = 1500

_CONTACT_PAGE = re.compile(r"contact|reach-?us|quote|enquir|inquir|about", re.I)
_NOT_A_PAGE = re.compile(r"\.(?:css|js|png|jpe?g|svg|pdf|webp|ico)(?:\?|$)|/wp-(?:content|json|includes)/|/feed/?$", re.I)
_PHONE_LINK = re.compile(
    r"""(?i)href\s*=\s*["']\s*(?:tel:|https?://(?:wa\.me/|(?:api|web)\.whatsapp\.com/send/?\?(?:[^"']*?&)?phone=))([^"'&?]+)""")
_WHATSAPP = re.compile(r"(?i)wa\.me/|(?:api|web)\.whatsapp\.com|whatsapp://|ht_ctc_chat")
# Indian numbers in running text: ten digits, however spaced, with an optional
# +91 or 0. Not part of a longer number, a date or a registration number.
_INDIAN_PHONE = re.compile(
    r"(?<![\w.,/=\-])(?:\+?91[\s\-.]{0,3}|0)?(?:\(0?\d{2,4}\)[\s\-]?)?\d[\d \t\-]{6,13}\d(?![\d/=])")
_CHAT = re.compile(
    r"(?i)tawk\.to|intercom|crisp\.chat|salesiq|tidio|freshchat|wati\.io|interakt|gallabox|aisensy|"
    r"sell\.do|drift\.com|livechat|botpress|dialogflow|landbot|chatbot|"
    r"web-?chat|chat-?widget|ai-?assistant")
_FORM_BUILDER = re.compile(r"""(?i)<form\b[^>]*(?:wpcf7|wpforms|elementor-form)|docs\.google\.com/forms|forms\.gle/""")

# How a business takes enquiries, and what that says in one line.
REASONS = {
    "phone_only": "Website gives a phone number; no enquiry form, WhatsApp link or chatbot seen",
    "whatsapp_only": "Website takes enquiries by WhatsApp and phone; no form or chatbot seen",
    "form_and_whatsapp": "Enquiries arrive by website form, WhatsApp and phone; no chatbot seen",
    "form_only": "Website takes enquiries by form; no WhatsApp link or chatbot seen",
}


@dataclass
class SiteContacts:
    phones: dict[str, str] = field(default_factory=dict)    # number -> page it is on
    emails: dict[str, str] = field(default_factory=dict)
    reason_code: str = ""       # a key of REASONS, or "" when a chatbot is there
    text: str = ""
    about: str = ""            # what its home page says it is, for someone deciding whom to call


def phones_on_page(html: str, country: str) -> list[str]:
    """Phone numbers a page publishes: call and WhatsApp links, and for India
    numbers written in the text."""
    found: list[str] = []

    def add(value: str):
        phone = normalise_phone(value, country)
        # 0000000000 and 9999999999 are placeholders.
        # A number from another country is a site template's sample.
        if phone.startswith("+" + country) and phone not in found and len(set(phone[-8:])) > 1:
            found.append(phone)

    for value in _PHONE_LINK.findall(html):
        add(unquote(htmllib.unescape(value)))
    if country == "91":
        for m in _INDIAN_PHONE.finditer(_text(html)):
            national = (normalise_phone(m.group(), country) or "")[3:]
            # Mobiles start 6-9; a landline is only trusted with its trunk 0 or +91.
            if national.startswith(("6", "7", "8", "9")) or m.group().lstrip().startswith(("0", "+91", "(0")):
                add(m.group())
    return found


def _text(html: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", htmllib.unescape(_strip_code(html))))


def about_page(html: str) -> str:
    """A home page's title, its description and its first words."""
    title = re.search(r"(?is)<title\b[^>]*>(.*?)</title>", html)
    said = [title.group(1)] if title else []
    for tag in re.findall(r"(?i)<meta\b[^>]*>", html):
        if re.search(r"""(?i)\b(?:name|property)\s*=\s*["']?(?:og:)?description\b""", tag):
            said += [m[1] for m in re.findall(r"""(?is)\bcontent\s*=\s*(["'])(.*?)\1""", tag)]
    said = [_text(s).strip() for s in said]
    body = _text(re.sub(r"(?is)<(head|style|nav|noscript)\b.*?</\1>", " ", html)).strip()
    return "\n".join(dict.fromkeys(s for s in (*said, body) if s))[:ABOUT_LENGTH]


def _has_enquiry_form(html: str) -> bool:
    """Fields that ask for a phone number or a message, in a <form> or
    submitted by a script. A search box, a newsletter sign-up and a login ask
    for neither, and a shop's order note is not an enquiry."""
    if _FORM_BUILDER.search(html):
        return True
    return any(not re.search(r"""(?i)name\s*=\s*["']?note""", f)
               and (f[1:9].lower() == "textarea" or re.search(r"(?i)\btel\b|phone|mobile|message|enquir", f))
               for f in re.findall(r"""(?i)<(?:input|textarea)\b(?![^>]*type\s*=\s*["']?hidden)[^>]*>""", html))


async def read_site(client: httpx.AsyncClient, website: str, name: str, country: str) -> SiteContacts:
    """Read a business's home page and up to two contact or about pages.
    Raises httpx.HTTPError when the home page can't be read, PermissionError
    when robots.txt doesn't allow it."""
    robots = RobotFileParser()
    answer = await client.get(urljoin(website, "/robots.txt"))
    is_rules = answer.status_code == 200 and "<html" not in answer.text[:500].lower()
    robots.parse(answer.text.splitlines() if is_rules else [])
    if not robots.can_fetch(USER_AGENT, website):
        raise PermissionError("its robots.txt does not allow reading it")
    home = await client.get(website)
    home.raise_for_status()
    base = str(home.url)
    domain = normalize_domain(base)
    pages = [(base, home.text)]
    links = dict.fromkeys(urljoin(base, htmllib.unescape(h).strip()).split("#")[0]
                          for h in re.findall(r"""(?i)<a\b[^>]*?href\s*=\s*["']([^"']+)""", home.text))
    wanted = [u for u in links if u.startswith("http") and normalize_domain(u) == domain
              and _CONTACT_PAGE.search(u) and not _NOT_A_PAGE.search(u)
              and u.rstrip("/") != base.rstrip("/") and robots.can_fetch(USER_AGENT, u)]
    wanted.sort(key=lambda u: "about" in u.lower())     # contact pages first
    for url in wanted[:MAX_PAGES - 1]:
        await asyncio.sleep(PAUSE_SECONDS)
        try:
            page = await client.get(url)
        except httpx.HTTPError:
            continue
        if page.status_code == 200:
            pages.append((url, page.text))

    out = SiteContacts(about=about_page(home.text))
    brand = next(iter(re.findall(r"[a-z0-9]{4,}", name.lower())), "")
    # Someone's own mailbox, or the web designer's: used when it's all there is.
    others: dict[str, str] = {}
    for url, html in pages:
        for phone in phones_on_page(html, country):
            out.phones.setdefault(phone, url)
        for email in emails_on_page(html):
            host = email.partition("@")[2]
            # Any other domain is a web designer's or a partner's address.
            if host in FREE_MAIL_DOMAINS:
                (out.emails if general_address([email], domain, name) else others).setdefault(email, url)
            elif host == domain or host.endswith("." + domain) \
                    or brand and brand in host:
                out.emails.setdefault(email, url)
    out.emails = out.emails or others
    everything = re.sub(r"(?is)<style\b.*?</style>", " ", "\n".join(html for _, html in pages))
    out.text = _text(everything)
    if not _CHAT.search(everything):
        form, whatsapp = _has_enquiry_form(everything), bool(_WHATSAPP.search(everything))
        out.reason_code = ("form_and_whatsapp" if form and whatsapp else "form_only" if form
                           else "whatsapp_only" if whatsapp else "phone_only" if out.phones else "")
    return out


async def read_sites(state, client, country: str, check=None, only_new: bool = True,
                     companies: list | None = None, about: dict | None = None) -> tuple[int, list[str]]:
    """Read the website of every business added with `calls add`, or of
    ``companies``, record its contacts and why to call, and add its general
    address as someone to write to. ``check(email)`` grades that address; without
    it nobody is added. ``about`` is filled with what each home page says, by
    company id. Returns (sites read, problems)."""
    calls = await state.get_calls()
    if companies is None:
        companies = await state.listed_companies()
    gate = asyncio.Semaphore(SITES_AT_ONCE)
    problems: list[str] = []

    async def one(company) -> int:
        async with gate:
            try:
                site = await read_site(client, company.website or f"https://{company.domain}",
                                       company.name, country)
            except (httpx.HTTPError, PermissionError) as e:
                problems.append(f"{company.name}: website not read ({e or type(e).__name__})")
                return 0
        for kind, found in (("phone", site.phones), ("email", site.emails)):
            for value, page in found.items():
                await state.add_company_contact(company.id, kind, value, page)
        fields = {"site_read_at": _utcnow().isoformat()}
        if calls.get(company.id, {}).get("reason_code") != "noted":
            fields |= {"reason": REASONS.get(site.reason_code, ""), "reason_code": site.reason_code}
        await state.set_call(company.id, **fields)
        if about is not None and site.about:
            about[company.id] = site.about
        area = company.location.split(",")[0].strip()
        if area and area.lower() not in site.text.lower():
            problems.append(f"{company.name}: its website does not mention {area}; check the area")
        email = check and general_address(list(site.emails), company.domain, company.name)
        if email and not await state.get_contacts_for_company(company.id):
            status = await check(email)
            await state.add_prospect(Prospect(
                email=email, email_status=status, email_verified=status == "verified",
                company=company.name, company_id=company.id, title="General inbox",
                industry=company.industry, source=COMPANY_INBOX_SOURCE, source_url=site.emails[email]))
        return 1

    said_no = {cid for cid, call in calls.items()
               if call["status"] in ("not interested", "do not contact")}
    todo = [c for c in companies if c.domain and c.id not in said_no
            and not (only_new and calls.get(c.id, {}).get("site_read_at"))]
    return sum(await asyncio.gather(*(one(c) for c in todo))), problems
