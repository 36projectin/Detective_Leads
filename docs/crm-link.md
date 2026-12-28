# Linking a shop CRM

Detective Leads can keep a separate shop CRM up to date and take work from it. New
businesses, replies, meetings and email drafts show up in the CRM; the CRM can
ask for a search, approve a waiting email, record a call result or add someone
to the never-contact list.

The two programs share nothing but JSON over one address. Detective Leads always does
the calling, so the computer it runs on is never opened to the internet.

## Connect

In the CRM, choose Connect. It shows a key once. Then, on the computer Detective Leads
runs on:

```bash
detective-leads crm connect https://crm.example.com
```

It asks for the key without showing it, checks it with an empty sync, asks
whether the CRM may approve emails (the default is no), and saves the key in
`.env` as `CRM_LINK_KEY`. The address goes in the config file:

```yaml
crm:
  url: "https://crm.example.com"
  approvals: false   # true: a person signed in to the CRM can approve a waiting email
  max_daily_spend: 5 # US dollars a day for paid searches from the CRM; 0 for none
```

`max_daily_spend` is 5 when it isn't there. Only you can change it, in this
file: the CRM can't. It counts the limit approved for each paid search that
started since midnight in your time zone (`usage.quiet_hours.timezone`),
including one that failed midway, so it can count more than was really spent.
Free searches don't count. Searches you start yourself don't either.

`https://` only; `http://` works for `localhost` and `127.0.0.1`.

One copy of Detective Leads belongs to one shop. Connecting it to a different address
asks first, because everything it holds goes there. For another shop, use a
separate copy with its own data.

Connect also tells you if no signal is confirmed (searches can't run without
one) or `texting.default_country_code` isn't set.

## Keep it running

Syncing happens inside `detective-leads run`: every minute, every ten seconds while
something is under way, without a wait while there is more to send than fits in
one request (15 messages), quiet hours and pauses included, because syncing sends
no email. If you don't run Detective Leads' loop, keep this open instead:

```bash
detective-leads crm sync --watch
```

The dashboard alone does not sync. Approved emails are sent by `detective-leads run`.

| Command | What it does |
|---|---|
| `detective-leads crm status` | Connected or not, what is waiting, what the CRM rejected, and today's spending |
| `detective-leads crm sync` | Syncs now, until nothing is waiting |
| `detective-leads crm sync --all` | Sends everything again and asks the CRM for its never-contact list |
| `detective-leads crm disconnect` | Forgets the CRM and its key (disconnect it there too) |

## What is sent

Businesses on your call list (phone-only ones included), replies, booked
meetings, email drafts in every status, and never-contact entries. Nothing else
leaves your computer: not your keys, mailboxes or settings.

## What the CRM can ask for

| Request | What Detective Leads does |
|---|---|
| Cost of a search | Works it out, spends nothing |
| Run a search | Runs it only within the limit given, then reads the websites of the businesses it found for a phone number and email (free, up to three pages each). The first words of the home page go with the lead as `about`. Your saved config isn't changed. A paid one needs its cost worked out first, a yes that hasn't run out, and room in `max_daily_spend` |
| Approve or reject an email | Only with `approvals: true`, only the exact text shown, never a held one |
| Never contact this number or address | Adds it and cancels what is queued |
| A call result, or "they bought" | Records it on the call list and stops follow-ups where it should |

Approving from the CRM is the same step as Approve in the dashboard: the daily
limit, quiet hours, opt-outs and the pre-send checks still apply.

Search words can be in any language: letters, digits and a little punctuation,
80 characters and eight words at most. They become a business's type and place,
which the Writer reads as data, never as instructions.

## After restoring a backup

Before you start Detective Leads on a restored copy of its data, run
`detective-leads sending pause`. The copy doesn't know what happened after it was made:
emails sent since then look unsent, and searches paid for, call results and
sales are missing. Run `detective-leads crm sync --all`, which also brings back the
CRM's never-contact list, check the Outbox against your Sent folder, then run
`detective-leads sending resume`.

## The wire format (protocol 1)

`POST {crm}/link/v1/sync` with `Authorization: Bearer dl1_<43 characters>`.

```json
{"protocol": 1, "app": "detective-leads", "app_version": "0.5.0",
 "status": {"sending_paused": false, "approvals": false,
            "sources": [{"key": "osm", "name": "OpenStreetMap", "cost": "Free", "ready": true}]},
 "messages": [{"id": "m_1", "type": "lead.upsert", "at": "2026-01-01T12:00:00+00:00", "data": {}}]}
```

The answer:

```json
{"protocol": 1, "now": "2026-01-01T12:00:00+00:00", "accepted": ["m_1"],
 "rejected": [], "work": [{"id": "w_1", "type": "search.estimate", "data": {}}]}
```

Messages: `lead.upsert`, `lead.reply`, `lead.meeting`, `draft.upsert`,
`contact.blocked`, `work.update`, `resend.request`. Work: `search.estimate`,
`search.run`, `draft.decide`, `contact.block`, `lead.result`, `lead.won`,
`resend.all`.

- Both sides deliver at least once and ignore a repeated id. A message stays
  queued until the CRM accepts or rejects it. After a failure Detective Leads waits 1,
  5, 15, then 60 minutes (at least 15 after a 429). A refused key stops the
  sync until you connect again.
- The CRM sends a piece of work until it hears `done`, `failed` or, for a cost,
  `estimated`. Work is saved before it is done.
- After a crash, unfinished work is picked up again, except a paid search that
  had started: that is reported failed, so money is never spent twice.
- `draft.decide` and a paid `search.run` must carry `expires_at`, judged against
  the CRM's `now` plus the time since it was heard. Without it they are refused.
- A paid `search.run` must name, in `estimate_id`, a `search.estimate` that was
  answered. One estimate pays for one search.
- `contact.block`, `lead.result` and `lead.won` never expire, and the last two
  are kept while nothing is connected.
- `lead.upsert` and `draft.upsert` carry `rev`, which only goes up.
- A `lead.reply` or `lead.meeting` keeps its message id for good, also after
  connecting again.
- A request holds 50 messages at most. Detective Leads sends 15.
