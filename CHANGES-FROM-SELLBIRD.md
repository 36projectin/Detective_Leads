# Changes from Sellbird

Detective Leads is based on [Sellbird](https://github.com/ethanplusai/sellbird) (formerly Harvey), changed by 36 Project since 23 December 2026. It starts from Sellbird's commit `b9787e4`. Changes made to Sellbird before that are in [CHANGELOG.md](CHANGELOG.md).

## 27 December 2026

- Renamed the product to Detective Leads. The command is `detective-leads`; `sellbird` still works. Internal names (the `sellbird/` folder, settings files, database, variables and webhook headers) are unchanged.
- Removed Sellbird's logo, screenshots, social and website links, affiliate codes and contributor agreement.
- Added a link to a separate CRM: `detective-leads crm connect`, `status`, `sync` and `disconnect` ([docs/crm-link.md](docs/crm-link.md)).

## 25 December 2026

- Added an agent that messages opted-in leads by SMS and WhatsApp through your own Twilio account and saves the results. Off by default.
- Call list app: phone access over Tailscale, follow-up dates with pop-ups, a WhatsApp button with a draft, and an optional morning email of follow-ups.
- Closed gaps a security review found in phone access.
- Fixed tests that depended on other settings or on the order they ran in.

## 24 December 2026

- The call list became an app of its own on your computer.
- Fixed a test's settings.

## 23 December 2026

- Indian phone numbers are read however they are usually written.
- Businesses that publish only a phone number are kept, and can be added from a CSV.
- Published phones and emails are read from business websites.
- Call list with a score, a reason and saved outcomes.
- Better reading of enquiry forms, chat widgets and numbers on real websites.
- Added fonts for the call list app, with their licences in [NOTICE](NOTICE).
- Removed the contributor agreement bot and reduced the test matrix to Linux.
