"""Contacts read from a business's own website."""

import asyncio

import httpx
import pytest

from sellbird import local_leads, site_contacts
from sellbird import state as state_module
from sellbird.collectors.people import general_address
from sellbird.models.company import Company
from sellbird.state import StateManager

run = asyncio.run
HOME = """<title>Acme</title><p>Springfield. Call 98765 43210 or 0771-4012345. Reg 123456789012345, 2019-2024</p>
<a href="https://wa.me/919876543211?text=hi">Chat</a><a href="/contact-us">Contact</a><a href="/about">About</a>
<a href="/about-team">T</a>"""
CONTACT = """<form><textarea name="m"></textarea></form><a href="mailto:info@acme.example">x</a>
<a href="mailto:help@designer.example">site by</a><a href="tel:+91%2098765%2043210">call</a>"""


@pytest.fixture(autouse=True)
def no_pause(monkeypatch):
    monkeypatch.setattr(site_contacts, "PAUSE_SECONDS", 0)


@pytest.fixture(autouse=True)
def shared_mail_provider(monkeypatch):
    for module in (state_module, site_contacts):
        monkeypatch.setattr(module, "FREE_MAIL_DOMAINS", frozenset({"freemail.example"}))


@pytest.fixture
def state(tmp_path):
    sm = StateManager(str(tmp_path / "sellbird.db"))
    run(sm.init_db())
    return sm


def client(pages, asked=None):
    def answer(request):
        if asked is not None:
            asked.append(request.url.path)
        body = pages.get(request.url.path)
        return httpx.Response(404 if body is None else 200, text=body or "")
    return httpx.AsyncClient(transport=httpx.MockTransport(answer))


def read(pages, asked=None):
    return run(site_contacts.read_site(client(pages, asked), "https://acme.example/", "Acme Forge", "91"))


def test_contacts_come_with_the_page_they_are_on():
    asked = []
    site = read({"/": HOME, "/contact-us": CONTACT, "/about": "", "/about-team": ""}, asked)
    assert site.phones == {"+919876543211": "https://acme.example/", "+919876543210": "https://acme.example/",
                           "+917714012345": "https://acme.example/"}
    assert site.emails == {"info@acme.example": "https://acme.example/contact-us"}
    assert site.reason_code == "form_and_whatsapp"
    assert asked == ["/robots.txt", "/", "/contact-us", "/about"]


@pytest.mark.parametrize("html,code", [
    ("<p>98765 43210</p><form><input type='search' name='q'><input type='email'></form>", "phone_only"),
    ("<a href='https://wa.me/919876543210'>x</a>", "whatsapp_only"),
    ("<form><input type='tel'></form>", "form_only"),
    ("<form><input type='tel'></form><script src='https://embed.tawk.to/1'></script>", ""),
    ("<p>nothing here</p>", ""),
    # Chat from a site builder, a small vendor or the shop's own scripts.
    ("<form><input type='tel'></form><script>x='https://chat.example/chat-widget-server/'</script>", ""),
    ("<form><input type='tel'></form><script src='https://chat.example/webchat-widget.js'></script>", ""),
    ("<form><input type='tel'></form><script>window.aiAssistant = {}</script>", ""),
    # Text pasted from a chatbot isn't one.
    ("<form><input type='tel'></form><p data-message-author-role='assistant'>x</p>", "form_only"),
    # A WhatsApp button a plugin draws, with no link in the page.
    ("<form><input type='tel'></form><script>var ht_ctc_chat_var = {}</script>", "form_and_whatsapp"),
    # Fields a script submits, with no <form> around them.
    ("<a href='https://wa.me/919876543210'>x</a><input id='u-phone' placeholder='Mobile'>", "form_and_whatsapp"),
    # A theme's style rules for a chat widget the site doesn't have.
    ("<style>#intercom-container{left:0}</style><form><input type='tel'></form>", "form_only"),
])
def test_how_a_site_takes_enquiries(html, code):
    assert read({"/": html}).reason_code == code


def test_a_form_on_the_quote_page_is_found():
    site = read({"/": "<p>98765 43210</p><a href='/about'>A</a><a href='/get-quote'>Q</a><a href='/contact'>C</a>",
                 "/get-quote": "<form><textarea></textarea></form>"})
    assert site.reason_code == "form_only"


def test_a_template_number_from_another_country_is_left_out():
    assert read({"/": "<a href='tel:+61 3 5550 0123'>x</a><a href='tel:9876543210'>y</a>"}).phones.keys() \
        == {"+919876543210"}


def test_an_unrelated_mailbox_is_kept_only_when_it_is_all_there_is():
    both = "<a href='mailto:webguy@freemail.example'>x</a><a href='mailto:acmeforge@freemail.example'>y</a>"
    assert list(read({"/": both}).emails) == ["acmeforge@freemail.example"]
    assert list(read({"/": both.replace("acmeforge@", "webgirl@")}).emails) == ["webguy@freemail.example", "webgirl@freemail.example"]


def test_robots_txt_is_obeyed():
    asked = []
    with pytest.raises(PermissionError):
        read({"/robots.txt": "User-agent: *\nDisallow: /", "/": HOME}, asked)
    assert asked == ["/robots.txt"]
    asked.clear()
    read({"/robots.txt": "User-agent: *\nDisallow: /contact-us", "/": HOME}, asked)
    assert "/contact-us" not in asked


@pytest.mark.parametrize("addresses,expect", [
    (["jane@acmeforge.example", "sales@acmeforge.example", "info@acmeforge.example"], "info@acmeforge.example"),
    (["acmeforge1@freemail.example"], "acmeforge1@freemail.example"),
    (["acmeforgecg@freemail.example"], "acmeforgecg@freemail.example"),       # a state or town code
    (["enquiry.acmeforge@freemail.example"], "enquiry.acmeforge@freemail.example"),
    (["jane.acmeforge@freemail.example", "jane1987@freemail.example"], ""),
    (["info@other.example"], ""),
    ([], ""),
])
def test_a_general_address_is_the_businesss_not_a_persons(addresses, expect):
    assert general_address(addresses, "acmeforge.example", "Acme Forge") == expect


async def _verified(email):
    return "verified"


def test_reading_sites_records_contacts_reason_and_inbox(state):
    rows, _ = local_leads.read_rows(
        "name,area,website,reason\nAcme,Springfield,https://acme.example,\n"
        "Bolt,Shelbyville,https://bolt.example,Asked us for a demo", "91")
    run(local_leads.add(state, rows, []))
    done, problems = run(site_contacts.read_sites(
        state, client({"/": HOME, "/contact-us": CONTACT}), "91", _verified))
    assert done == 2 and problems == ["Bolt: its website does not mention Shelbyville; check the area"]
    reasons = {c["reason_code"] for c in run(state.get_calls()).values()}
    assert reasons == {"form_and_whatsapp", "noted"}      # a reason someone wrote is kept
    acme = run(state.get_company_by_domain("acme.example"))
    inbox, = run(state.get_contacts_for_company(acme.id))
    assert (inbox.email, inbox.is_company_inbox, inbox.email_status) == ("info@acme.example", True, "verified")
    assert run(site_contacts.read_sites(state, client({}), "91", _verified)) == (0, [])


def test_a_business_that_said_no_is_not_read_again(state):
    cid = run(state.add_company(Company(name="Acme", domain="acme.example", source="list")))
    run(state.set_call(cid, status="not interested"))
    assert run(site_contacts.read_sites(state, client({"/": HOME}), "91", _verified, only_new=False)) == (0, [])


def test_a_site_that_fails_is_reported_and_tried_again(state):
    run(state.add_company(Company(name="Acme", domain="acme.example", source="list")))
    done, problems = run(site_contacts.read_sites(state, client({}), "91", _verified))
    assert done == 0 and problems[0].startswith("Acme: website not read")
    assert run(site_contacts.read_sites(state, client({"/": HOME}), "91", _verified))[0] == 1


def test_what_a_home_page_says_it_is():
    page = ("<html><head><title>Example Inn &amp; Suites</title><meta name='description' content=\"The city's quiet hotel\">"
            "<meta property=\"og:description\" content=\"The city's quiet hotel\"><style>p{}</style></head>"
            "<body><nav>Home Rooms</nav><script>var x</script><p>Forty   rooms near the station.</p></body></html>")
    assert site_contacts.about_page(page) == "Example Inn & Suites\nThe city's quiet hotel\nForty rooms near the station."
    assert site_contacts.about_page("") == ""
    assert len(site_contacts.about_page("<p>" + "word " * 2000)) == site_contacts.ABOUT_LENGTH
