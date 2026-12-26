"""The call list app: locked without its token, saves results, and drops a
business that must not be contacted from both the leads and the drafts."""

import asyncio
import json
import re
import shutil
import sqlite3
import subprocess
from datetime import datetime, timezone
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from sellbird import call_app, call_list, local_leads
from sellbird.dashboard_auth import TokenStore
from sellbird.models.company import Company
from sellbird.state import MIGRATIONS, StateManager

run = asyncio.run
HEAD = "name,type,area,website,phone,email,source,reason\n"
PAGE = "https://listing.example/1"


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(call_app, "live_do_not_contact", lambda config: [])
    state = StateManager(str(tmp_path / "sellbird.db"))
    run(state.init_db())
    rows, _ = local_leads.read_rows(HEAD + f"Acme,manufacturer,Springfield,,9876543210,info@acme.example,{PAGE},why\n"
                                    f"Bolt,manufacturer,Springfield,,9876543211,,{PAGE},why", "91")
    run(local_leads.add(state, rows, []))
    drafts = tmp_path / "drafts.csv"
    drafts.write_text("approve,to,subject,body\nyes,info@acme.example,Hi,Hello\n,gone@other.example,Hi,Hello\n")
    config = SimpleNamespace(persona=SimpleNamespace(company="Cog Works"),
                             icp=SimpleNamespace(industries=["manufacturer"], geography=["Springfield, IL, USA"]))
    tokens = TokenStore(tmp_path / "token")
    app = call_app.create_app(state=state, load_config=lambda: config, drafts_file=drafts, tokens=tokens)
    client = TestClient(app, base_url="http://127.0.0.1:3636", headers={"Authorization": f"Bearer {tokens.get()}"})
    return state, config, client


def leads(client):
    data = client.get("/api/leads").json()
    return {r["business"]: r for r in data["leads"]}, data["drafts"]


def test_nothing_is_shown_or_saved_without_the_token(setup):
    _, _, client = setup
    acme = leads(client)[0]["Acme"]
    client.headers.pop("Authorization")
    assert client.get("/api/leads").status_code == 401
    assert client.post(f"/api/leads/{acme['id']}", json={"status": "interested", "notes": ""}).status_code == 401
    assert client.get("/").status_code == 200 and "Acme" not in client.get("/").text
    assert client.get("/static/%2e%2e/call_app.py").status_code != 200


def test_a_result_is_saved_and_an_older_spreadsheet_does_not_undo_it(setup):
    state, config, client = setup
    old_sheet = call_list.to_csv(run(call_list.build(state, config, []))[0])
    acme = leads(client)[0]["Acme"]
    assert client.post(f"/api/leads/{acme['id']}", json={"status": "call back", "notes": " Monday "}).json() == {"ok": True}
    assert run(call_list.record(state, old_sheet)) == (0, [])
    row = leads(client)[0]["Acme"]
    assert (row["status"], row["notes"]) == ("call back", "Monday")
    # A row someone did fill in still counts, unless it has changed since.
    changed, problems = run(call_list.record(state, old_sheet.replace("why,not called,", "why,no answer,")))
    assert changed == 1 and "changed since the spreadsheet was made" in problems[0]
    assert leads(client)[0]["Acme"]["status"] == "call back"


@pytest.mark.parametrize("body", [
    {"status": "maybe", "notes": ""}, {"status": "interested"}, {"status": "interested", "notes": "x" * 4001}, [], "x"])
def test_a_bad_result_is_refused(setup, body):
    _, _, client = setup
    acme = leads(client)[0]["Acme"]
    assert client.post(f"/api/leads/{acme['id']}", json=body).status_code == 422
    assert leads(client)[0]["Acme"]["status"] == "not called"


def test_a_business_that_is_gone_says_so(setup):
    assert setup[2].post("/api/leads/nope", json={"status": "interested", "notes": ""}).status_code == 404


@pytest.mark.parametrize("status,listed", [("not interested", True), ("do not contact", False)])
def test_a_no_takes_the_draft_away(setup, status, listed):
    _, _, client = setup
    rows, drafts = leads(client)
    assert [(d["lead"], d["approved"]) for d in drafts] == [(rows["Acme"]["id"], True)]
    client.post(f"/api/leads/{rows['Acme']['id']}", json={"status": status, "notes": ""})
    rows, drafts = leads(client)
    assert drafts == [] and ("Acme" in rows) is listed


def test_whatsapp_opens_on_a_published_number_with_a_draft(setup):
    _, config, client = setup
    wa = leads(client)[0]["Acme"]["whatsapp"]
    assert (wa["digits"], wa["phone"]) == ("919876543210", "98765 43210")
    assert wa["message"] == ("Hi, this is Cog Works. I'm getting in touch to see whether we could help Acme. "
                             "May I send you a few details? If you'd rather not hear from me, just say so.")
    config.persona.name, config.product = "Sam Reyes", SimpleNamespace(name="Cog Desk")
    message = leads(client)[0]["Acme"]["whatsapp"]["message"]
    assert message.startswith("Hi, this is Sam Reyes from Cog Works. I'm getting in touch to see whether "
                              "Cog Desk could be useful to Acme.")
    assert len(message.split()) < 60


def test_an_untrained_config_leaves_no_placeholder_in_the_message(setup):
    _, config, client = setup
    config.persona = SimpleNamespace(name="Alex", company="Your Company")
    config.product = SimpleNamespace(name="Your Product")
    message = leads(client)[0]["Acme"]["whatsapp"]["message"]
    assert message.startswith("Hi, I'm getting in touch to see whether we could help Acme.")
    assert "Your" not in message and "Alex" not in message


@pytest.mark.parametrize("status,listed", [("not interested", True), ("do not contact", False)])
def test_no_whatsapp_for_anyone_who_said_no(setup, status, listed):
    _, _, client = setup
    acme = leads(client)[0]["Acme"]
    client.post(f"/api/leads/{acme['id']}", json={"status": status, "notes": ""})
    rows = leads(client)[0]
    assert ("Acme" in rows) is listed and "919876543210" not in client.get("/api/leads").text
    if listed:
        assert rows["Acme"]["whatsapp"] is None
        client.post(f"/api/leads/{acme['id']}", json={"status": "call back", "notes": ""})
        assert leads(client)[0]["Acme"]["whatsapp"]["digits"] == "919876543210"


def test_no_whatsapp_for_a_blocked_number(setup):
    state, _, client = setup
    run(state.block_phone("+919876543210", "manual", "test"))
    assert "Acme" not in leads(client)[0]


@pytest.mark.parametrize("phones,digits", [
    ([], None),
    (["9876543210", "+12", "+0 000"], None),                     # no country code, or too short
    (["+917714012345", "+919876543210"], "919876543210"),        # the mobile, not the landline
    (["+917714012345"], "917714012345"),                         # a landline may still be on WhatsApp
    (["+13035550119"], "13035550119"),
])
def test_whatsapp_only_on_a_valid_number(setup, phones, digits):
    state, _, client = setup
    company = run(state.add_company(Company(name="Cove", industry="manufacturer", location="Springfield",
                                            source="list")))
    run(state.add_company_contact(company, "email", "hi@cove.example", PAGE))
    for phone in phones:
        run(state.add_company_contact(company, "phone", phone, PAGE))
    wa = leads(client)[0]["Cove"]["whatsapp"]
    assert (wa and wa["digits"]) == digits


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_the_message_is_encoded_into_the_link():
    source = (call_app.WEB_DIR / "app.js").read_text(encoding="utf-8")
    function = re.search(r"^const waLink = .*;$", source, re.M).group(0)
    message = "Hi & welcome? 100% #1 + more=\n'quoted' <b> नमस्ते"
    link = subprocess.run(
        ["node", "-e", function + "process.stdout.write(waLink('13035550119', JSON.parse(process.argv[1])))",
         json.dumps(message)], capture_output=True, text=True, check=True, timeout=30).stdout
    url = urlsplit(link)
    assert (url.scheme, url.netloc, url.path, url.fragment) == ("https", "wa.me", "/13035550119", "")
    assert parse_qs(url.query) == {"text": [message]}


def test_the_app_has_no_route_that_sends(setup):
    routes = {(route.path, method) for route in setup[2].app.routes for method in route.methods}
    assert {r for r in routes if r[1] not in ("GET", "HEAD")} == {("/api/leads/{company_id}", "POST")}
    assert not [path for path, _ in routes if "send" in path or "whatsapp" in path]


PAST, SOON = "2020-03-02T04:30:00+00:00", "2099-03-02T04:30:00+00:00"


def post(client, lead, **body):
    return client.post(f"/api/leads/{lead['id']}", json=body)


def booked(client, name="Acme"):
    return leads(client)[0][name]["follow_up_at"]


def test_a_follow_up_is_set_kept_in_utc_and_removed(setup):
    _, _, client = setup
    acme = leads(client)[0]["Acme"]
    assert acme["follow_up_at"] is None
    assert post(client, acme, status="call back", notes="n", follow_up_at="2099-03-02T10:00:00+05:30").json() == {"ok": True}
    assert booked(client) == SOON
    post(client, acme, status="call back", notes="more")          # not mentioned: stays
    assert booked(client) == SOON
    post(client, acme, follow_up_at="2099-03-03T04:30:00.000Z")   # the date alone: result and note stay
    row = leads(client)[0]["Acme"]
    assert (row["status"], row["notes"], row["follow_up_at"]) == ("call back", "more", "2099-03-03T04:30:00+00:00")
    post(client, acme, follow_up_at=None)
    row = leads(client)[0]["Acme"]
    assert (row["status"], row["notes"], row["follow_up_at"]) == ("call back", "more", None)


@pytest.mark.parametrize("value", [
    "tomorrow", "2099-03-02", "2099-03-02T10:00:00", "", 5, "0001-01-01T00:00:00+05:00"])
def test_a_follow_up_without_a_real_time_and_offset_is_refused(setup, value):
    _, _, client = setup
    acme = leads(client)[0]["Acme"]
    for body in ({"status": "call back", "notes": "", "follow_up_at": value}, {"follow_up_at": value}):
        reply = client.post(f"/api/leads/{acme['id']}", json=body)
        assert reply.status_code == 422 and "follow-up" in reply.json()["message"]
    row = leads(client)[0]["Acme"]
    assert (row["status"], row["follow_up_at"]) == ("not called", None)


@pytest.mark.parametrize("status", ["not interested", "do not contact"])
def test_a_no_removes_the_follow_up(setup, status):
    state, config, client = setup
    acme = leads(client)[0]["Acme"]
    post(client, acme, status="call back", notes="", follow_up_at=PAST)
    post(client, acme, status=status, notes="", follow_up_at=SOON)     # a date sent along is dropped
    assert run(state.get_calls())[acme["id"]]["follow_up_at"] is None
    post(client, acme, follow_up_at=PAST)
    assert run(state.get_calls())[acme["id"]]["follow_up_at"] is None
    assert run(call_list.due_follow_ups(state, config, [], datetime.now(timezone.utc))) == {"overdue": [], "today": []}


def test_a_new_result_clears_a_follow_up_that_has_come_due(setup):
    _, _, client = setup
    acme = leads(client)[0]["Acme"]
    post(client, acme, status="call back", notes="", follow_up_at=PAST)
    post(client, acme, status="call back", notes="only a note")       # same result: still to do
    assert booked(client) == PAST
    post(client, acme, status="no answer", notes="", follow_up_at=PAST)      # the old date sent back
    assert booked(client) is None
    post(client, acme, status="call back", notes="", follow_up_at=PAST)      # a new result with its own date
    assert booked(client) == PAST
    post(client, acme, status="interested", notes="", follow_up_at=SOON)
    assert booked(client) == SOON
    post(client, acme, status="demo booked", notes="")                       # not due yet: kept
    assert booked(client) == SOON


def at(text):
    return datetime.fromisoformat(text)


def test_due_follow_ups_follow_the_day_where_now_is(setup):
    state, config, client = setup
    rows = leads(client)[0]
    post(client, rows["Acme"], status="call back", notes="", follow_up_at="2099-03-02T18:29:59+00:00")
    post(client, rows["Bolt"], status="call back", notes="", follow_up_at="2099-03-02T18:30:00+00:00")

    def due(now):
        found = run(call_list.due_follow_ups(state, config, [], now))
        return tuple([r["business"] for r in found[k]] for k in ("overdue", "today"))

    kolkata = ZoneInfo("Asia/Kolkata")          # midnight there is 18:30 UTC
    assert due(datetime(2099, 3, 2, 9, tzinfo=kolkata)) == ([], ["Acme"])
    assert due(datetime(2099, 3, 2, 9, tzinfo=timezone.utc)) == ([], ["Acme", "Bolt"])
    assert due(datetime(2099, 3, 1, 23, 59, tzinfo=kolkata)) == ([], [])
    assert due(at("2099-03-02T18:29:59+00:00")) == (["Acme"], ["Bolt"])    # due the very second it comes
    assert due(datetime(2099, 3, 3, 0, 0, tzinfo=kolkata)) == (["Acme", "Bolt"], [])
    assert run(call_list.due_follow_ups(state, config, ["Acme"], at("2100-01-01T00:00:00+00:00")))["overdue"]
    with pytest.raises(ValueError):
        due(datetime(2099, 3, 2, 9))


def test_an_older_spreadsheet_leaves_the_follow_up_alone(setup):
    state, config, client = setup
    old_sheet = call_list.to_csv(run(call_list.build(state, config, []))[0])
    assert "follow" not in old_sheet.splitlines()[0]
    acme = leads(client)[0]["Acme"]
    post(client, acme, status="call back", notes="", follow_up_at=PAST)
    assert run(call_list.record(state, old_sheet)) == (0, [])
    assert booked(client) == PAST
    sheet = call_list.to_csv(run(call_list.build(state, config, []))[0])
    edited = sheet.replace("why,call back,", "why,no answer,").replace("why,not called,", "why,no answer,")
    assert run(call_list.record(state, edited)) == (2, [])                # someone did fill it in
    assert booked(client) == PAST
    sheet = call_list.to_csv(run(call_list.build(state, config, []))[0])
    run(call_list.record(state, sheet.replace("why,no answer,", "why,not interested,")))
    assert booked(client) is None


def test_an_existing_database_gains_the_follow_up_column_and_keeps_its_results(tmp_path):
    path = str(tmp_path / "old.db")
    before = next(i for i, script in enumerate(MIGRATIONS) if "follow_up_at" in script)
    db = sqlite3.connect(path)
    for script in MIGRATIONS[:before]:
        db.executescript(script)
    db.execute(f"PRAGMA user_version = {before}")
    db.execute("INSERT INTO company_calls (company_id, status, notes, reason) VALUES ('c1', 'call back', 'Monday', 'why')")
    db.commit()
    db.close()
    state = StateManager(path)
    run(state.init_db())
    run(state.init_db())
    old = run(state.get_calls())["c1"]
    assert (old["status"], old["notes"], old["reason"], old["follow_up_at"]) == ("call back", "Monday", "why", None)
    run(state.set_call("c1", follow_up_at=SOON))
    assert run(state.get_calls())["c1"]["follow_up_at"] == SOON


@pytest.mark.parametrize("body", ['{"status": "interested", "notes": "a\\ud800"}', "[" * 100_000],
                         ids=["lone surrogate", "nested too deeply"])
def test_a_body_that_cannot_be_stored_or_read_is_refused(setup, body):
    _, _, client = setup
    acme = leads(client)[0]["Acme"]
    reply = client.post(f"/api/leads/{acme['id']}", content=body, headers={"content-type": "application/json"})
    assert reply.status_code == 422 and reply.json()["error"] == "invalid"
    assert leads(client)[0]["Acme"]["status"] == "not called"
