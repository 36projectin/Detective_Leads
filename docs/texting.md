# Texting, WhatsApp and the consent check

Detective Leads can send texts and WhatsApp messages through **your own Twilio
account**, and it has one check, in code, that every message and every call has
to pass first. Texting is off until you turn it on. The check has no off
switch. You approve each message unless you turn on
[texting autopilot](#autopilot), which is off by default.

## The consent check

`sellbird/consent.py` answers one question: may we contact this number, on
this channel (`sms`, `whatsapp` or `call`), right now? The answer is no unless
all of these hold:

1. **It is a real phone number.**
2. **They have not opted out.** Someone who opted out of email is not messaged
   or called, and neither is a number on the do-not-contact list (a number
   that replied STOP, or one you added).
3. **There is a stored yes for that channel.** Who agreed, when and how. A yes
   to texts is not a yes to WhatsApp or to calls, and the other way round.
   With no stored yes there is no first message, ever.
4. **It is not quiet hours for them.** 21:00 to 08:00 by default, on their
   clock when Detective Leads knows their time zone and on yours when it does not.
   Quiet hours only delay: the message goes when they end.

The check runs at the moment of sending, so a STOP that arrives after a message
was approved still wins. A message that fails is held with the reason.

A yes is evidence, so consent is a record that is never edited. Taking a yes
back adds a new row, and the newest row for a number and channel is the
answer. Record one in the dashboard under **Set up → Texting and consent**,
with a sentence saying how they agreed ("Ticked the box on the quote form on
March 3"). Your agent cannot record a yes.

Detective Leads has no calling feature. The check covers calls so that anything
built on top of the engine uses the same gate: ask it with
`POST /api/consent/check` or the `consent_check` MCP tool.

## Connect Twilio

Detective Leads registers no numbers of its own. Use the Twilio account that already
has your number and its carrier registration (A2P 10DLC in the US). In `.env`:

```
TWILIO_ACCOUNT_SID=AC...
TWILIO_AUTH_TOKEN=...
TWILIO_FROM_NUMBER=+13035550100
# or, in place of the number:
# TWILIO_MESSAGING_SERVICE_SID=MG...
# for WhatsApp:
TWILIO_WHATSAPP_NUMBER=+13035550100
```

Set up SMS, WhatsApp or both: each works without the other, and one failing
does not stop the other. **Set up → Texting and consent** says what is missing
for each.

Then in `sellbird.yaml` (or `sellbird.local.yaml`):

```yaml
texting:
  enabled: true
  quiet_hours: {start: "21:00", end: "08:00"}
  reply_to_inbound: true        # someone who messages you first may be answered
  default_country_code: "1"     # for numbers written without one
  autopilot: false              # see Autopilot below
  daily_limit: 20               # applies to what autopilot sends
  whatsapp:
    enabled: false
    first_template: ""          # HX..., an approved template's SID
    first_template_variables: []      # from business, sender, company
    followup_template: ""
    followup_template_variables: []
```

Sending SMS to Indian numbers needs the sender's DLT registration. Detective Leads
does not handle it; arrange it with Twilio and the Indian operators yourself.

## WhatsApp

WhatsApp needs a **WhatsApp sender** set up in your Twilio account and, for
most messages, **templates WhatsApp has approved**.

- Within 24 hours of the person's last WhatsApp message to you, free text may
  go.
- Outside that, only an approved template goes. A free-text message is held
  with the reason; Detective Leads never sends it anyway, and never swaps a template
  in for words you approved.

A template message is queued as one (`template`: `first`, `followup`, or
`auto`, which picks free text inside the 24 hours, else `first` until you have
written to them on WhatsApp and `followup` after). What you approve shows the
template's SID and what fills it, not its wording, which lives in Twilio.

`first_template_variables` fills the template's `{{1}}`, `{{2}}` and so on, in
order: `business` is their company, `sender` is `persona.name`, `company` is
`persona.company`. A message with a value missing is not queued.

Detective Leads adds "Reply STOP to opt out." to the first free-text message on a
channel. It does not alter a template, so **write how to stop into the template
itself**.

## How a message goes out

1. You or your agent **draft** it (`text_draft`, or `POST /api/texts`, with
   `channel` `sms` or `whatsapp`). A draft is refused when there is no stored
   yes for that number on that channel.
2. It waits under **Inbound → Texts** until **you approve it**. An agent can
   draft and read; it cannot approve.
3. Each cycle, approved messages that pass the check are sent. The first
   free-text one on a channel ends with "Reply STOP to opt out." unless it
   already says so.

`detective-leads sending pause` (or **Pause all sending**) holds texts and WhatsApp
messages along with email.

Inbound messages are read from Twilio each cycle (polled, so nothing has to be
reachable from the internet). When `reply_to_inbound` is on, a first message
from a new number is kept as the record that lets you answer them on the channel
they wrote on; it is never a yes to another channel.

## Opt-outs

Each message in is judged in code, so this works with the texting agent off and
with the model down. The rule leans one way: a mistake should only ever cost a
message waiting for you.

**A clear opt-out** is a message that is unmistakably just that:

- a stop word (STOP, UNSUBSCRIBE, CANCEL, END, QUIT, REVOKE, "opt out") on its
  own, or with only words such as "please", "now", "all", "thanks", "it" or
  "this";
- one plain request to stop messages or contact, and nothing else: "stop
  texting me", "don't message", "do not message again", "don't call me",
  "remove my number", "lose my number", "remove me", "leave me alone";
- the same in Hindi, in either script: "message mat karo", "band karo",
  "message karna band karo", "मैसेज मत भेजो";
- a reply the email rules read as nothing else, such as "no thanks".

A question mark, a time ("today", "kal"), another thing ("pdf mat bhejo") or
what to do instead ("call mat karo, message karo") makes it not clear.

A clear opt-out puts the number on the do-not-contact list, records the no for
texts, WhatsApp and calls, cancels anything queued and marks the business "do
not contact" on the call list, which also blocks the business's other numbers
and its people's phones. Only the person can undo that.

**Anything else that may be asking you to stop** is held for you: any other
message with a stop word, "remove", "delete", "mat", "nahi", "band", "मत",
"नहीं" or "बंद" in it, a "no", "not" or "don't" beside a word such as message,
call, contact, send or number, or a phrase an email reply would count. So
"Stop by our office tomorrow", "don't contact me until Monday", "Can customers
opt out of reminders?" and "This is harassment. Please stop texting me." all
wait for you, as does the odd message that had nothing to do with stopping.
Nothing permanent happens, and the model is not asked about it.

## Holds

A held message, a complaint or threat, or a message the agent left for you holds
the **whole business**, not just the number it came from: Detective Leads writes no
more to any of its numbers on its own (no autopilot message, reply, follow-up
or first message) until you act. Approve a message to that number under
**Inbound → Texts**, or save the business on the call list. A message the agent
hasn't read yet holds the business's numbers the same way until it has.

The business shows as due now on the call list. When it already has a follow-up
date you set, your date stays as it is and the row is due all the same; saving
the business, or pressing **Done**, clears the hold and leaves your date.

## Autopilot

`texting.autopilot` is **off by default**. With it on, messages written by
**Detective Leads' own agent** (`sellbird.texting.queue_from_agent`) are approved at
once. Drafts from you, your MCP agent or the API still wait for you.

It does not loosen the consent check, and:

- A message with a link outside your own domains
  (`channels.email.link_domains`), a phone number that isn't yours
  (`channels.email.phone_numbers`), a request for money, or a run of words from
  Detective Leads' instructions waits for you, with the reason. The same test email
  autopilot uses.
- What it approved never goes over a reply. If anyone at the business writes
  after a message was queued and nothing has taken that into account, it waits
  for you, with the texting agent on or off. If any channel's messages can't be
  read in a cycle, all of autopilot's messages wait for the next one; so do
  they when you approve a message in the dashboard, which reads nothing first.
  Messages are read again just before autopilot's go, so a STOP that arrived
  while the model was thinking still wins.
- Once `daily_limit` messages have gone today (both channels, counted in
  `usage.quiet_hours.timezone`), what autopilot approved waits for another day.
  Messages you approved yourself still go.
- Turn it off and whatever it approved that hasn't gone waits for you. A running
  Detective Leads notices before the next message, without a restart. A config file
  that can't be read, or an `autopilot` value that isn't true or false, counts
  as off.

## The texting agent

With `texting.agent` on, Detective Leads works texting leads by itself and saves each
result to the [call list](configuration.md), with nothing typed in by hand. It
is **off by default**. To have it send without you, both switches must be on:

```yaml
texting:
  enabled: true
  autopilot: true          # without this, everything it writes waits for you
  daily_limit: 20          # the most messages a day, and the most it starts
  agent:
    enabled: true
    follow_up_days: 3      # one follow-up to an unanswered first message
    max_replies: 6         # answers to one number before it is yours
```

Restart `detective-leads run` after changing `agent`. It works while `detective-leads run`
is running, once each cycle, and not during your quiet hours
(`usage.quiet_hours`).

**First messages** go to businesses on the call list that are "not called", "no
answer" or "call back", have no message yet either way, and have a stored yes.
Best score first. WhatsApp when they agreed to it and `first_template` is set,
else SMS, never both.

**Replies** are read by your model, which returns what they meant, a one-line
summary, a time if they named one and a short answer. Code checks every field.
An answer that doesn't hold up is tried three times, then left for you.

With autopilot on, an answer also waits for you when it has a number (in digits
of any script, or words such as "lakh", "hazaar" or "2k") that isn't in your
product facts with the same currency, unit and period, or a word about price
terms or promises ("free", "muft", "discount", "off", "half", "guarantee",
"booked", "confirmed", "set for" and the like). A time they just proposed
("5pm", "4 baje") may be said back. Expect some answers to wait that would have
been fine.

| They | Call list | Answered |
|---|---|---|
| are interested, say yes, ask something | interested | yes |
| object | interested, with a note | yes |
| ask for a call or meeting | call back, on the time named, else now | yes |
| ask to be messaged later | call back, on the time named | yes |
| say no | not interested | no |
| say stop, in any of the ways above | do not contact | no |
| are angry, are the wrong person, or are unclear | unchanged, due for you now | no |

A clear stop wins over anger. A message that both complains and asks you to
stop is held for you, not answered. After a complaint, a threat or an answer
left to you, Detective Leads sends that business nothing more until you act (see
[Holds](#holds)).

It never marks a demo as booked from a message: agreeing to a time is "call
back" with a note to confirm it. A row that is "demo booked", "not interested"
or "do not contact" keeps that status and only gets the note (an opt-out still
makes it "do not contact"). Your notes are never changed; the agent adds a dated
line under them, and when a row is full its own oldest lines make room.

**What you set wins.** A status or follow-up date you set is never written over,
whatever a message says, unless it is an opt-out: the agent adds its note only.
When what they wrote needs you (or they said no to a row whose status or date is
yours), the row is due now without your date moving. A business with a follow-up
date you set gets no first message. Once you change a row's status or date, the
agent doesn't chase an unanswered first message, and never marks your status "no
answer". Check the notes.

**Follow-ups.** It messages on a follow-up date only when it set that date
itself, because someone asked to be messaged later. It never acts on a date you
set, or on a row whose status, notes or date you have changed since. A call
they asked for stays in your reminders: it cannot phone anyone. An unanswered
first message gets one follow-up after `follow_up_days`, and after the same wait
again the business is "no answer". A reply from any of the business's numbers
ends that.

**Left for you**, under Inbound → Texts: a message from a number that isn't on
the call list, or that two businesses share (no row is changed, since it can't
tell which). Calls you make yourself can't be filled in by the agent; save those
in the call list app.

If the model can't be used, nothing is guessed: messages wait unread, what
autopilot had queued for those businesses is held, and STOP and plain-words
opt-outs still work. Turn the agent off and replies are only recorded, as
before.

**Email replies** are saved the same way, agent on or off, when the person's
company has a call list row. Only words like "remove me" make it "do not
contact", and those are saved with or without a row, blocking the business's
numbers too. A no the model read is "not interested"; an emailed "not
interested" only updates the row, and cancels nothing else for the business.
"I booked a time" is the sender's claim: it is "call back" with a note to
confirm it, and "demo booked" only when you or your agent recorded a meeting
with someone there. A status or date you set on the row stays, as for texts.

## What Detective Leads does not do

It does not buy or register numbers or WhatsApp senders, does not create or
submit templates, does not handle DLT registration, does not place calls, does
not send a message nobody approved unless you turned autopilot on, and does not
message a list of people who haven't each said yes. Whether your use of texting
or WhatsApp is lawful where you and your customers are is yours to check: the
gate enforces consent, quiet hours and opt-outs, not every rule of every
country or of WhatsApp.
