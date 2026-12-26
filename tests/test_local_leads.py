"""Businesses kept without a person or an email, and matched without duplicates."""

import asyncio

import pytest

from sellbird import local_leads
from sellbird.collectors.discover import Business, DiscoveryQuery, _upsert
from sellbird.state import StateManager

run = asyncio.run
HEAD = "name,type,area,website,phone,email,source,reason\n"
LISTING = "https://listing.example/acme"


@pytest.fixture
def state(tmp_path):
    sm = StateManager(str(tmp_path / "sellbird.db"))
    run(sm.init_db())
    return sm


def add(state, *lines, dnc=()):
    rows, problems = local_leads.read_rows(HEAD + "\n".join(lines), "91")
    assert not problems
    return run(local_leads.add(state, rows, list(dnc)))


def contacts(state):
    return {c["value"]: c["source_url"] for cs in run(state.published_contacts()).values() for c in cs}


def test_a_phone_only_business_is_kept_with_its_source(state):
    counts = add(state, f"Acme Forge,manufacturer,Springfield,,098765 43210,,{LISTING},")
    assert counts == {"added": 1, "known": 0, "never_contact": 0}
    assert contacts(state) == {"+919876543210": LISTING}


@pytest.mark.parametrize("again", [
    "Other Name,x,Elsewhere,,+91 98765 43210,,,",                       # phone
    "Other Name,x,Elsewhere,http://www.acme.example/about,,,,",          # website
    '"ACME Forge Pvt. Ltd.",x,"springfield, IL",,,office@acme.example,,',  # name and area
])
def test_the_same_business_is_not_added_twice(state, again):
    add(state, "Acme Forge,manufacturer,Springfield,https://acme.example,9876543210,,,")
    assert add(state, again) == {"added": 0, "known": 1, "never_contact": 0}


def test_phone_wins_over_website_when_they_disagree(state):
    add(state, "Acme,x,A,https://acme.example,9876543210,,,", "Bolt,x,B,https://bolt.example,9876543211,,,")
    add(state, f"Bolt,x,B,https://bolt.example,9876543210,new@acme.example,{LISTING},")
    by_company = {frozenset(c["value"] for c in cs) for cs in run(state.published_contacts()).values()}
    assert frozenset({"+919876543210", "new@acme.example"}) in by_company


def test_same_name_in_another_area_is_another_business(state):
    add(state, "Acme,x,Springfield,,9876543210,,,")
    assert add(state, "Acme,x,Shelbyville,,9876543211,,,")["added"] == 1


def test_a_known_business_gains_its_website(state):
    add(state, "Acme,x,Springfield,,9876543210,,,")
    add(state, "Acme,x,Springfield,https://acme.example,9876543210,,,")
    assert run(state.get_company_by_domain("acme.example")).name == "Acme"


def test_blocked_businesses_are_not_added(state):
    run(state.block_phone("+919876543210"))
    run(state.add_suppression("domain", "bolt.example"))
    counts = add(state, "Acme,x,A,,9876543210,,,", "Bolt,x,A,https://bolt.example,,,,",
                 "Cog,x,A,,9876543212,hi@cog.example,,", dnc=["cog.example"])
    assert counts == {"added": 0, "known": 0, "never_contact": 3}


def test_rows_that_cannot_be_used_are_reported(state):
    rows, problems = local_leads.read_rows(
        HEAD + ",x,A,,9876543210,,,\nAcme,x,A,,12345,,,\nBolt,x,A,,9876543210;123,,,", "91")
    assert [r["name"] for r in rows] == ["Bolt"]
    assert len(problems) == 4 and problems[0].startswith("Row 2")
    assert local_leads.read_rows("a,b\n1,2", "91")[1]


def test_search_results_match_on_phone_and_keep_it(state):
    query = DiscoveryQuery(term="forge", location="Springfield")
    first = Business(name="Acme", phone="098765 43210", provider="osm", external_id="osm:1", source_url=LISTING)
    again = Business(name="Acme Works", phone="+919876543210", provider="serper", domain="acme.example")
    one, new = run(_upsert(state, first, query, "91"))
    assert new and contacts(state) == {"+919876543210": LISTING}
    assert run(_upsert(state, again, query, "91")) == (one, False)
