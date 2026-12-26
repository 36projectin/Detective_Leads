# Configuration and commands

## Configuration

Two files, both plain text.

**`.env`** — credentials. Every variable documented inline with where to get it. The only required one is a mail provider; everything else is optional.

**`sellbird.yaml`** — who Detective Leads is and who it sells to:

```yaml
persona:      { name, company, role, email, tone }
product:      { name, description, pricing, key_benefits, objection_responses, offer }
icp:          { industries, titles, company_size, geography, hiring_signals, geo_coordinates }
channels:
  email:      { provider: gmail | microsoft | smtp | instantly, max_daily_sends, per_inbox_daily_cap,
                require_approval, send_to_risky, min_write_score, max_bounce_rate, follow_ups, warmup, send_window, signature }
usage:        { max_daily_claude_percent, heartbeat_interval_minutes, quiet_hours }
brain:        { provider: claude | codex, model, reasoning_effort }   # optional; claude by default
writer:       { humanizer, site_facts, require_tip }   # optional; humanizer true adds one editing pass per batch using ~/.claude/skills/humanizer/SKILL.md
              # site_facts (default true): the Writer sees what the free homepage signals found (no structured data,
              # a stale or very small site, AI crawlers blocked) so an email can name one concrete thing to change.
              # They come from an automated read of one page and can be wrong, so check a draft's claim
              # against the site before approving it. false keeps them away from the Writer.
              # require_tip (default false): true writes a first email only for a prospect with something concrete to
              # build its one tip on (a site finding, a startup fact, a signal or the Scout's notes). The others are
              # marked "no_tip" and skipped, instead of getting a draft that says it has no advice. The dashboard shows
              # them as "Nothing to write about yet"; `detective-leads retry-writes --no-tip` puts them back in line.
              # email_rules: your own markdown rules for the emails' shape (see The skills library)
```

`min_write_score` (0-100, default 0) is the lowest Scout fit score the writer
drafts for: a prospect below it keeps its deliverable address but gets no
sequence, so Claude calls and sends go to the best matches first.

`follow_ups` (default true) set to `false` makes a campaign stage only its first email on Gmail, Microsoft and SMTP. Steps 2 and 3 are never prepared, so none can go out to someone who has not answered. A reply is still read, and the answer waits in the Outbox for you as usual. The Writer still drafts the whole sequence; the Sender just doesn't stage the later steps.

`max_daily_claude_percent` caps whichever subscription `brain.provider` uses (the name predates Codex support).

If `sellbird.local.yaml` exists it wins. It's gitignored, so a fork can carry real product configuration while the tracked `sellbird.yaml` stays a template — nobody publishes their positioning and pricing by accident.

### Commands

```bash
detective-leads run                   # the heartbeat loop
detective-leads dashboard             # web UI at 127.0.0.1:5555 (--url: print the unlock link)
detective-leads signals               # review/confirm what to prospect against
detective-leads discover              # find businesses; --providers / --estimate
detective-leads profile               # read discovered companies' sites (free)
detective-leads train <url>           # learn a product from its website (--provider codex --model gpt-5.5)
detective-leads status                # pipeline summary
detective-leads usage                 # active provider's quota + per-agent tokens
detective-leads outbox                # review queued email
detective-leads export                # deliverable prospects → CSV
detective-leads import people.csv     # bring your own list in; checks each address, emails nobody
detective-leads calls open             # Call list app: leads, call results and draft emails in your browser (prints a private link)
detective-leads calls open --phone     # The same, plus a private link for a phone on your Tailscale network
detective-leads calls phone-reset      # Replace the phone link; the old one stops working at once
detective-leads calls list             # Call list spreadsheet with score, reason, status and notes; saves the outcomes typed into the last one
detective-leads calls read             # Reads their websites: published phones and emails, and how they take enquiries
detective-leads calls add FILE         # Businesses from a CSV, phone-only ones included; no duplicates, contacts nobody
detective-leads leads [add --email ...]  # leads that came to you; add records one (docs/inbound-leads.md)
detective-leads mentions [watch TERM|check]  # brand mentions: what was found; watch a term; search now (docs/mentions.md)
detective-leads social [on|off PLAYBOOK|approve|skip ID]  # social playbooks and post drafts (docs/social.md)
detective-leads precleared-key        # free key for the cold-email check, saved to .env
detective-leads companies             # company register → CSV: every company, fit, and why it wasn't contacted
detective-leads sending pause|resume  # kill switch
detective-leads suppressions [add|remove <value>]  # addresses and domains never emailed
detective-leads inboxes list|connect|test|pause|resume|cap|name|remove|use  # several sending inboxes
detective-leads tray                  # menu-bar (macOS) / tray (Windows) icon; --status prints the state
detective-leads autostart install|uninstall|status  # start the tray at login
detective-leads connect [claude|claude-desktop|codex]  # add Detective Leads to your agents (all found, by default)
detective-leads mcp install [claude|claude-desktop|codex]  # the same for one agent
detective-leads warmup [domain]       # is the sending domain ready? (SPF/DKIM/DMARC, age, blocklists, warmup)
detective-leads trulyinbox connect    # connect TrulyInbox so Detective Leads reads the mailbox's warmup
detective-leads retry-writes          # retry prospects the Writer gave up on
detective-leads gmail auth            # one-time Gmail OAuth
detective-leads microsoft auth|test  # one-time Microsoft 365 sign-in (docs/microsoft365.md)
```

In the call list app, a business with a published number also gets an **Open
WhatsApp** button with a short draft you can edit first. You press send yourself
in WhatsApp; Detective Leads sends nothing. There is no button for anyone marked "not
interested" or "do not contact".

A lead can also have a follow-up date and time, set in your own time zone with
the result. Overview lists what is overdue and what is due later today; **Done**
removes the date and nothing else. Saving a new result removes a follow-up that
has already come due unless you pick another date, and "not interested" or "do
not contact" always removes it. A business Detective Leads hands to you (see [holds](texting.md#holds)) is
due at once; your own date stays on file and comes back when you save the
business or press **Done**.

The next `detective-leads calls list` reads back what you typed in the last
spreadsheet. A row whose status or notes changed on file since that spreadsheet
was made is not applied: it is reported, so type it again into the new one.
"Do not contact" always counts.

**Turn on pop-ups** asks your browser to notify
you when one comes due. Pop-ups work only while the app is open, a background
tab may be up to a minute late, and browsers that can't show them get a banner
in the app. The app itself emails and texts nothing, and the spreadsheet has no
follow-up column.

Detective Leads can also email the day's follow-ups to you, and to whoever calls with
you. It is off unless you turn it on:

```yaml
call_reminders:
  enabled: true
  to: []          # empty: the connected mailbox's own address
  time: "08:00"   # HH:MM in usage.quiet_hours.timezone
```

While `detective-leads run` is running, the first cycle at or after `time` sends one
email listing what is overdue and what is due today, with phone, last result and
note; a day with nothing due gets none. A time inside quiet hours waits for them
to end, and starting late in the day still sends it. It goes from your Gmail,
Microsoft 365 or SMTP mailbox (not Instantly), to the addresses above and never
to a lead. It skips the Outbox and needs no approval, doesn't count toward the
daily send limit, and stops with `detective-leads sending pause`. A send the provider
refuses is tried three times that day; one that may have gone out is not
repeated, so a crash mid-send can cost you that day's email but not double it.
Restart Detective Leads after changing these settings.

`detective-leads calls remind` shows the email without sending it; `--send` sends it
now, leaving the day's automatic one as it was.

### The call list on a phone

The app listens on this computer only. With [Tailscale](https://tailscale.com),
you or a colleague can open it on a phone from anywhere, over HTTPS, without
making anything public.

On the computer, once:

1. [Install Tailscale](https://tailscale.com/download) and sign in
   (`sudo tailscale up` on Linux).
2. In the admin console's [DNS page](https://login.tailscale.com/admin/dns), turn
   on MagicDNS and
   [HTTPS certificates](https://tailscale.com/kb/1153/enabling-https). The
   certificate puts your machine and tailnet names in a public log, so rename the
   machine first if its name says something private.
3. On Linux, so no `sudo` is needed later: `sudo tailscale set --operator=$USER`.

Then run `detective-leads calls open --phone`. It shows the
[`tailscale serve`](https://tailscale.com/kb/1242/tailscale-serve) command,
asks before running it, and prints a link for this computer and one for the
phone. It stops, changing nothing, if port 443 is already serving something else.
Ctrl+C stops the app and turns serve off again, if this run turned it on. If the
app is ever killed outright, turn it off with `tailscale serve --https=443 off`.

On the phone, once: install the Tailscale app, sign in (see sharing below), keep
it connected, and open the phone link. The link unlocks the browser tab it is
opened in, so keep it somewhere private to open again.

- **The computer has to be on and awake, with the app running.** A page already
  open says it can't reach the app; a page opened fresh shows the browser's own
  error.
- **The phone link works like a password.** It only works from your tailnet, on
  this computer's `*.ts.net` name, and not on the computer's own address.
  `detective-leads calls phone-reset` replaces it: the old link locks at once, also in
  an app that is running. To cut off a person altogether, also remove them from
  your tailnet or revoke their share.
- **Sharing.** Either invite the person to your tailnet, or
  [share just this machine](https://tailscale.com/kb/1084/sharing) with them.
  Per Tailscale, sharing needs you to be an Owner, Admin or IT admin, they need
  to be one in their own tailnet to accept, they see only that machine and must
  use its full `*.ts.net` name, and your access rules still apply. A shared
  machine is reachable on all the ports those rules allow, not only this app, so
  check the rules first.
- **Two people at once** is fine: if someone else saved the same business since
  you opened it, nothing is overwritten. The page shows what is on file, keeps
  what you typed, and lets you save again.

Don't use `tailscale funnel` for this. It would put the app on the public
internet, and the app refuses requests that arrive that way.

Prospect CSV exports exclude opted-out contacts, including when using
`--status` or `--email-status` filters. `detective-leads export --all` is an unfiltered
raw-data export for inspection: it includes opted-out and unverified contacts
and should not be imported as an outreach list. The dashboard's prospect CSV
download follows the same policy; `?all=true` selects its raw export.

## Texting and WhatsApp

Off until you turn it on. Messages go through your own Twilio account, only to
people with a stored yes for that channel; see [texting.md](texting.md).

| Setting under `texting` | Default | What it does |
|---|---|---|
| `enabled` | `false` | Read inbound messages and send approved ones |
| `quiet_hours` | 21:00 to 08:00 | Nothing sends in these hours, their time |
| `reply_to_inbound` | `true` | A first message from them counts as a yes on that channel |
| `default_country_code` | `"1"` | For numbers written without one |
| `autopilot` | `false` | Messages Detective Leads' own agent writes go without approval; a value that can't be read counts as off |
| `daily_limit` | `20` | Messages a day, both channels, before autopilot's wait |
| `agent.enabled` | `false` | Detective Leads works texting leads itself and saves results to the call list; see [the texting agent](texting.md#the-texting-agent) |
| `agent.follow_up_days` | `3` | Days before an unanswered first message gets its one follow-up |
| `agent.max_replies` | `6` | Answers to one number before it is left for you |
| `whatsapp.enabled` | `false` | Send on WhatsApp |
| `whatsapp.first_template`, `followup_template` | `""` | Approved template SIDs (`HX...`) |
| `whatsapp.first_template_variables`, `followup_template_variables` | `[]` | `business`, `sender`, `company`, in the template's order |

In `.env`: `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, then `TWILIO_FROM_NUMBER`
or `TWILIO_MESSAGING_SERVICE_SID` for SMS, and `TWILIO_WHATSAPP_NUMBER` for
WhatsApp. WhatsApp needs a Twilio WhatsApp sender and approved templates. SMS to
Indian numbers needs the sender's DLT registration, which Detective Leads does not
handle.

## Several sending inboxes

The main mailbox is the one `channels.email.provider` sets up. You can send
from more inboxes you already own, besides it:

```bash
detective-leads inboxes connect gmail --address two@yourdomain.co      # browser sign-in
detective-leads inboxes connect microsoft --address three@yourdomain.co
detective-leads inboxes connect smtp --address four@yourdomain.co --smtp-host smtp.example.com
detective-leads inboxes list                                           # each inbox and today's cold sends
```

- **Where sign-ins live.** In your system keychain (service `sellbird`), never
  in the database or a file. A Gmail or Microsoft inbox keeps only its refresh
  token; an SMTP inbox's password is asked for at the prompt, never on the
  command line. Signing in as a different account than `--address` connects
  nothing. Docker and other headless machines have no keychain, so extra
  inboxes can't be connected there yet.
- **Which inbox sends what.** A prospect's first email goes from the inbox
  with the most room left today. Once anything in a thread has gone out, its
  follow-ups and Detective Leads' replies leave from that same inbox. A reply is
  answered from the inbox it arrived in.
- **Caps.** Each inbox, the main one included, sends up to
  `per_inbox_daily_cap` cold emails a day (default 30), or the number you set
  with `detective-leads inboxes cap <address> <n>`. An inbox connected with
  `--warmup-started YYYY-MM-DD` ramps up from that day like
  `channels.email.warmup` describes; the main mailbox ramps from
  `warmup.start_date`. `max_daily_sends` stays the ceiling on everything sent
  in a day, so raise it when you add inboxes.
- **Pausing and removing.** `detective-leads inboxes pause <address>` stops one inbox.
  Its unsent first emails move to the others, and threads it started wait for
  it. `remove` stops using it for good: threads it started end. Its sign-in
  stays in your keychain until you delete it there.
- **Choosing inboxes per campaign.** `detective-leads inboxes use <campaign>
  <address>...` limits a campaign's new threads to those inboxes (`main` is
  the main mailbox); with no addresses it uses every inbox again.
- Replies are read from every inbox each cycle. If one can't be read,
  nothing is sent that cycle, as with one inbox, and the Today page says
  which inbox.
- The dashboard's **Inboxes** screen (under Set up) shows every inbox with today's cold sends
  against its cap. Click one to pause, resume, cap, rename, check or remove
  it. **Add inbox** connects one: Gmail and Microsoft 365 open their sign-in
  in the browser on the computer running Detective Leads (it needs the same
  `GMAIL_CLIENT_ID`/`M365_CLIENT_ID` setup as the main mailbox), and an SMTP
  password goes straight to your system keychain and is never shown again.
  On a server with no browser, use `detective-leads inboxes connect` instead.
- Your coding agent can list inboxes and pause one (`inboxes_list`,
  `inbox_pause`); only you resume one or change its cap.
- An extension can add another way to connect an inbox with
  `registry.add_mailbox_connection` ([docs/extensions.md](extensions.md)).

## The menu-bar app

`detective-leads tray` puts Detective Leads in the macOS menu bar (the Windows tray). It
starts the dashboard if it isn't running, then lets you start and stop
Detective Leads, pause and resume sending, and open the dashboard, already unlocked.
Quitting the icon leaves Detective Leads running. `detective-leads autostart install` starts
the icon when you log in: a LaunchAgent on macOS, a Startup-folder shortcut on
Windows. It only ever touches its own entry, and refuses if something else is
at that path. Linux has no tray: run `detective-leads dashboard` and `detective-leads run`
as services instead.

## Your coding agent (MCP)

`detective-leads connect` adds Detective Leads to every agent it finds here: Claude Code,
Claude desktop and Codex, on one yes (`detective-leads connect --remove` takes it out).
`detective-leads mcp install` does one agent: Claude Code by default,
`detective-leads mcp install claude-desktop` or `codex` for the others. Both show the exact change to your agent's config first and applies it
only on a yes, touches only its own entry, and refuses if a Detective Leads entry it
didn't write is already there. `--print` shows the entry to add by hand to any
other MCP client; `detective-leads mcp uninstall` takes it out again.

Your agent then talks to the running dashboard (`detective-leads dashboard`) with its
own token, `data/agent-token`, never yours. With it the agent can read
everything Detective Leads knows (Today, campaigns, prospects, companies,
conversations, the Outbox, signals, usage, setup), estimate what a discovery
run would cost, and pause sending. It can't approve or send email, resume
sending, confirm signals, start discovery, change settings or keys, or delete
anything: the dashboard answers 403 to the agent's token for every route that
isn't on its short allowlist (`sellbird/agent_policy.py`).

It can also open the dashboard in its app's browser pane, signed in, with a
one-use link (`dashboard_open`), and show cards in the chat. See
[Detective Leads inside your agent app](agent-app.md).

