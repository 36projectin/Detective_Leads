"""The call list: score with a reason, outcomes read back, and a no that stays."""

import asyncio
import csv
import io
from types import SimpleNamespace

import pytest

from sellbird import call_list, local_leads
from sellbird.models.prospect import COMPANY_INBOX_SOURCE, Prospect
from sellbird.state import StateManager

run = asyncio.run
PAGE = "https://listing.example/1"
HEAD = "name,type,area,website,phone,email,source,reason\n"
CONFIG = SimpleNamespace(icp=SimpleNamespace(industries=["manufacturer"], geography=["Springfield, IL, USA"]))


@pytest.fixture
def state(tmp_path):
    sm = StateManager(str(tmp_path / "sellbird.db"))
    run(sm.init_db())
    return sm


def add(state, *lines):
    rows, _ = local_leads.read_rows(HEAD + "\n".join(lines), "91")
    return run(local_leads.add(state, rows, []))


def build(state, dnc=()):
    return run(call_list.build(state, CONFIG, list(dnc)))


def save(state, rows, **changes):
    """The spreadsheet as someone would hand it back, first row edited."""
    rows = list(csv.DictReader(io.StringIO(call_list.to_csv(rows))))
    rows[0].update(changes)
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=call_list.COLUMNS)
    writer.writeheader()
    writer.writerows(rows)
    return run(call_list.record(state, buf.getvalue()))


def test_best_lead_first_each_with_a_reason(state):
    add(state, f"Bolt,shop,Springfield,,9876543211,,{PAGE},",
        f"Acme,manufacturer,Springfield,,9876543210,info@acme.example,{PAGE},Asked for a demo")
    ready, incomplete = build(state)
    assert [(r["business"], r["score"], r["reason"]) for r in ready] == [
        ("Acme", 100, "Asked for a demo"), ("Bolt", 60, call_list.NO_WEBSITE)]
    assert ready[0]["phones"] == "98765 43210" and ready[0]["source pages"] == PAGE
    assert not incomplete


@pytest.mark.parametrize("line,missing", [
    (f"Acme,x,Shelbyville,,9876543210,,{PAGE},", "in one of your areas"),
    ("Acme,x,Springfield,,9876543210,,,", "contact with its source page"),
    (f"Acme,x,Springfield,https://acme.example,9876543210,,{PAGE},", "reason"),
])
def test_what_does_not_count_as_a_lead_says_why(state, line, missing):
    add(state, line)
    ready, (row,) = build(state)
    assert not ready and row["missing"] == missing


def test_outcomes_and_notes_are_kept(state):
    add(state, f"Acme,x,Springfield,,9876543210,,{PAGE},", f"Bolt,x,Springfield,,9876543211,,{PAGE},")
    assert save(state, build(state)[0], status="Call-back ", notes="=after 5") == (1, [])
    rows = {r["business"]: r for r in build(state)[0]}
    assert (rows["Acme"]["status"], rows["Acme"]["notes"]) == ("call back", "=after 5")
    assert rows["Bolt"]["status"] == "not called"
    assert "'=after 5" in call_list.to_csv(list(rows.values()))      # never runs as a formula
    assert save(state, build(state)[0]) == (0, [])                   # nothing new, nothing changes


def test_an_unknown_status_is_reported_and_changes_nothing(state):
    add(state, f"Acme,x,Springfield,,9876543210,,{PAGE},")
    changed, problems = save(state, build(state)[0], status="maybe", notes="n")
    assert changed == 0 and "maybe" in problems[0]
    assert build(state)[0][0]["notes"] == ""
    assert run(call_list.record(state, "a,b\n1,2"))[1]


def _with_draft(state):
    company, = run(state.listed_companies())
    pid = run(state.add_prospect(Prospect(email="acme.forge@freemail.example", company_id=company.id, company="Acme",
                                          title="General inbox", source=COMPANY_INBOX_SOURCE)))
    assert run(state.add_outbox_item(prospect_id=pid, to_email="acme.forge@freemail.example", subject="s",
                                     body="b", send_at="2030-01-01T10:00:00"))
    return company.id, pid


@pytest.mark.parametrize("status", ["not interested", "do not contact"])
def test_a_no_cancels_waiting_drafts(state, status):
    add(state, f"Acme,x,Springfield,https://acme.example,9876543210,,{PAGE},why")
    _, pid = _with_draft(state)
    save(state, build(state)[0], status=status)
    assert run(state.cancel_pending_outbox_for_prospect(pid)) == 0     # none left waiting
    assert run(state.get_prospect(pid)).status == "lost"


def test_do_not_contact_is_permanent(state):
    line = f"Acme,x,Springfield,https://acme.example,9876543210,hi@acme.example,{PAGE},why"
    add(state, line)
    cid, _ = _with_draft(state)
    before = build(state)[0]
    save(state, before, status="do not contact")
    assert build(state) == ([], [])
    save(state, before, status="interested")            # an old copy of the list comes back
    assert build(state) == ([], [])
    assert run(state.phone_blocked("+919876543210"))
    for address in ("acme.forge@freemail.example", "hi@acme.example", "anyone@acme.example"):
        assert run(state.is_suppressed(address)), address
    assert not run(state.is_suppressed("someone@freemail.example"))
    # Found again under another name, by phone alone.
    assert add(state, f"Acme Two,x,Springfield,,9876543210,,{PAGE},")["never_contact"] == 1


def test_a_phone_only_business_can_be_never_contacted(state):
    add(state, f"Acme,x,Springfield,,9876543210,,{PAGE},")
    save(state, build(state)[0], status="do not contact")
    assert build(state) == ([], []) and run(state.phone_blocked("+919876543210"))


def test_the_configured_do_not_contact_list_applies(state):
    add(state, f"Acme,x,Springfield,https://acme.example,9876543210,,{PAGE},why")
    assert build(state, ["acme.example"]) == ([], [])


@pytest.mark.parametrize("phone,shown", [
    ("+919876543210", "98765 43210"), ("+917880112345", "78801 12345"), ("+917714012345", "0771 4012345"),
    ("+917882312345", "0788 2312345"), ("+911141512345", "011 41512345"), ("+13035550119", "+13035550119"),
])
def test_numbers_are_shown_as_dialled(phone, shown):
    assert call_list._display_phone(phone) == shown


def test_do_not_contact_cannot_be_written_over(state):
    add(state, f"Acme,manufacturer,Springfield,,9876543210,,{PAGE},why")
    company_id = build(state)[0][0]["id"]
    run(state.set_call(company_id, status="do not contact", notes="asked us"))
    # What a caller does who read the record before that no was saved.
    company = run(state.get_company(company_id))
    run(call_list.save_outcome(state, company, [], {}, "interested", "later"))
    saved = run(state.get_calls())[company_id]
    assert (saved["status"], saved["notes"]) == ("do not contact", "later")


def test_an_import_reads_each_row_again_before_saving_it(state, monkeypatch):
    add(state, f"Acme,manufacturer,Springfield,,9876543210,,{PAGE},why",
        f"Bolt,manufacturer,Springfield,,9876543211,,{PAGE},why")
    rows = build(state)[0]
    first, second = (r["id"] for r in rows)
    sheet = call_list.to_csv(rows).replace(",not called,,", ",no answer,,")
    booked, write = "2099-03-02T04:30:00+00:00", state.set_call

    async def meanwhile(company_id, **fields):
        await write(company_id, **fields)
        if company_id == first:         # the app books a follow-up for the other one mid-import
            await write(second, follow_up_at=booked)

    monkeypatch.setattr(state, "set_call", meanwhile)
    assert run(call_list.record(state, sheet)) == (2, [])
    saved = run(state.get_calls())[second]
    assert (saved["status"], saved["follow_up_at"]) == ("no answer", booked)
