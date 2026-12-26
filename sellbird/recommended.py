"""The services Sellbird recommends, and the one link for each.

Every link to a recommended service comes from here: the dashboard, the CLI,
and the checks that say what to do next. The README, CLAUDE.md and
.env.example repeat the same links, and a test keeps them in step.

One service per job, chosen for being the best fit for that job. The links are
plain ones: nobody is paid when you follow them.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Service:
    name: str
    url: str


SERVICES = {
    "trulyinbox": Service("TrulyInbox", "https://trulyinbox.com/"),
    "hunter": Service("Hunter", "https://hunter.io/users/sign_up"),
    "dataforseo": Service("DataForSEO", "https://app.dataforseo.com/register"),
    "zerobounce": Service("ZeroBounce", "https://www.zerobounce.net/members/signup"),
    "reoon": Service("Reoon", "https://www.reoon.com/email-verifier/"),
}

# The free way each job is done with no account, where there is one.
FREE = {
    "businesses": "OpenStreetMap, built in: no account, no cost. Thin for trades that work from a van "
                  "(roofers, plumbers), because it maps premises.",
    "people": "Built in: Detective Leads reads each company's own site for the owner and the address pattern. "
              "No account, no cost.",
}

# What each job is, the one service recommended for it, and why that one.
JOBS = {
    "warmup": {
        "label": "Warm up your mailbox",
        "service": "trulyinbox",
        "why": "It warms a new mailbox before cold email and keeps it out of spam after, and Detective Leads "
               "reads its inbox rate to tell you when you are ready.",
    },
    "verify": {
        "label": "Check addresses before sending",
        "service": "reoon",
        "why": "The best free tier for cold-email checks: 600 a month. For Microsoft 365 and Google "
               "Workspace domains that accept any address, add ZeroBounce too.",
    },
    "verify_catchall": {
        "label": "Check addresses at Microsoft 365 and Google Workspace domains",
        "service": "zerobounce",
        "why": "The one that tells real addresses from fake ones at domains that accept everything. "
               "100 free a month.",
    },
    "businesses": {
        "label": "Find more businesses",
        "service": "dataforseo",
        "why": "The most complete list of local businesses for the price: about $0.37 per 1,000, with "
               "phone, rating and whether they have a website. $1 of free credit to try it.",
    },
    "people": {
        "label": "Find the right person at each one",
        "service": "hunter",
        "why": "Its domain search learns a company's address pattern in one lookup, so Detective Leads checks "
               "one address instead of guessing. 25 searches a month free.",
    },
}

def link(service: str) -> str:
    return SERVICES[service].url


def job(name: str) -> dict:
    """One job, with its service's name and link."""
    entry = JOBS[name]
    service = SERVICES[entry["service"]]
    return {"job": name, **entry, "name": service.name, "url": service.url,
            "free": FREE.get(name, "")}


def all_jobs() -> dict:
    """Every job, for the dashboard."""
    return {"jobs": {name: job(name) for name in JOBS}}
