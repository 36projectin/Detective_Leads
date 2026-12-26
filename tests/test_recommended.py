"""The recommended services: one plain link each, and the same
links in every place a person or an agent reads them."""

import re

import pytest

from sellbird import recommended as rec
from sellbird.integrations import trulyinbox as ti
from sellbird.paths import PROJECT_ROOT
from tests.test_dashboard_signals import client  # noqa: F401  (fixture)
from tests.test_suite_screens import agent  # noqa: F401  (fixture)

DOCS = ("README.md", "CLAUDE.md", ".env.example")


def _text(name):
    return (PROJECT_ROOT / name).read_text(encoding="utf-8")


def test_each_job_has_one_service_and_every_service_a_web_link():
    assert set(rec.JOBS) == {"warmup", "verify", "verify_catchall", "businesses", "people"}
    for name, entry in rec.JOBS.items():
        assert entry["service"] in rec.SERVICES, name
        assert entry["why"] and entry["label"], name
    for key, service in rec.SERVICES.items():
        assert service.url.startswith("https://"), key
    # Finding businesses and people is free first.
    assert rec.job("businesses")["free"] and rec.job("people")["free"]


def test_every_link_is_a_plain_one():
    """Nobody is paid for a recommendation: no referral codes, and nothing to disclose."""
    assert rec.link("trulyinbox") == "https://trulyinbox.com/"
    for key, service in rec.SERVICES.items():
        assert not re.search(r"[?#]", service.url), key
    assert not {"affiliate", "disclosure"} & (set(rec.all_jobs()) | set(rec.job("warmup")))


def test_trulyinbox_and_discovery_take_their_links_from_here():
    from sellbird.collectors.discover import provider_menu
    assert ti.SIGNUP_URL == rec.link("trulyinbox")
    menu = {m["key"]: m for m in provider_menu({})}
    dfs = [m for k, m in menu.items() if k.startswith("dataforseo")]
    assert dfs and all(m["signup_url"] == rec.link("dataforseo") for m in dfs)


def test_no_source_file_but_this_one_spells_out_a_link():
    src = [p for p in (PROJECT_ROOT / "sellbird").rglob("*") if p.suffix in (".py", ".js", ".html")]
    for service in rec.SERVICES.values():
        holders = [p.name for p in src if service.url in p.read_text(encoding="utf-8")]
        assert holders == ["recommended.py"], (service.name, holders)


@pytest.mark.parametrize("name", DOCS)
def test_the_docs_carry_the_current_links_and_no_referral_code(name):
    text = _text(name)
    assert not re.search(r"[?&]via=|affiliate", text, re.I), name
    # Wherever a doc points at TrulyInbox's own site, it is this link.
    links = {u.rstrip(".") for u in re.findall(r"https://(?:www\.)?trulyinbox\.com[^\s)>\"'`,]*", text)}
    assert links == {rec.link("trulyinbox")}, name
    if name != "CLAUDE.md":     # CLAUDE.md sends the agent to `sellbird recommended` instead
        for key in ("reoon", "zerobounce", "hunter", "dataforseo"):
            assert rec.link(key) in text, (name, key)


def test_claude_md_tells_the_agent_how_to_recommend():
    text = _text("CLAUDE.md")
    assert "`detective-leads recommended`" in text and "affiliate" not in text
    assert "one service per job" in text


def test_today_suggests_how_to_find_people_and_never_blocks(client):  # noqa: F811
    setup = client.get("/api/setup-status").json()
    step = next(c for c in setup["checks"] if c["id"] == "find_sources")
    assert step["required"] is False and step["shown"] is True and step["done"] is False
    assert [j["name"] for j in step["recommend"]] == ["DataForSEO", "Hunter"]
    assert "disclosure" not in step
    verifier = next(c for c in setup["checks"] if c["id"] == "verifier")
    assert [j["name"] for j in verifier["recommend"]] == ["Reoon"]
    assert client.post("/api/finding-choice").json()["success"]
    again = next(c for c in client.get("/api/setup-status").json()["checks"] if c["id"] == "find_sources")
    assert again["done"] is True


def test_the_agent_can_read_the_recommendations_but_not_choose_for_you(client, agent):  # noqa: F811
    listed = agent.get("/api/recommended").json()
    assert listed["jobs"]["people"]["url"] == rec.link("hunter") and "disclosure" not in listed
    assert agent.post("/api/finding-choice").status_code == 403


def test_the_command_prints_each_job_once(capsys):
    from types import SimpleNamespace
    from sellbird.cli import cmd_recommended
    cmd_recommended(SimpleNamespace())
    out = capsys.readouterr().out
    for name in rec.JOBS:
        assert rec.JOBS[name]["label"] in out
    assert out.count("https://") == len(rec.JOBS) and "affiliate" not in out
