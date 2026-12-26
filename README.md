# Detective Leads

**An open-source outreach program that runs on your own machine, on your Claude or ChatGPT plan.**

> Detective Leads is based on [Sellbird](https://github.com/ethanplusai/sellbird) (formerly Harvey), changed by 36 Project since 23 December 2026. The changes are listed in [CHANGES-FROM-SELLBIRD.md](CHANGES-FROM-SELLBIRD.md). It is a separate project, not run or endorsed by Sellbird's owner.

Detective Leads finds businesses that need what you sell, finds who decides, checks their email address, writes each one a short personal cold email, sends it and handles the replies. By default no email goes out until you approve it.

## What it does

You can run the whole pipeline, or stop at any step.

| Step | What happens | More |
|---|---|---|
| **Find businesses** | Searches free on OpenStreetMap, or on a paid source you pick. Paid searches show their estimated cost first. | [Discovery](docs/signals-and-pipeline.md#1-discover--who-exists) |
| **Learn why they'd buy** | Reads each company's own website for the signals you confirmed, such as no online booking or a role they're hiring for. | [Signals](docs/signals-and-pipeline.md) |
| **Find who decides** | Finds the owner or manager named on the company's own pages. | [Enrich](docs/signals-and-pipeline.md#3-enrich--who-decides) |
| **Check the address** | Learns the company's email pattern and verifies one address. Only deliverable addresses are sent to. | [Verify](docs/signals-and-pipeline.md#4-verify--can-you-reach-them) |
| **Write and send** | Writes a short sequence for each person and sends it from your Gmail, Microsoft 365 or SMTP mailbox. | [Sending](docs/approval-and-sending.md) |
| **Handle replies** | Reads replies, drafts answers, honours opt-outs, and hands you what it shouldn't answer alone. | [Dashboard](docs/dashboard.md) |

Only want the list? Stop after verifying and run `detective-leads export` for a CSV.

It also has a [call list](docs/configuration.md) for businesses that publish only a phone number, [inbound leads](docs/inbound-leads.md), [texting with consent](docs/texting.md), [brand mentions](docs/mentions.md), [social post drafts](docs/social.md) and [events](docs/events.md). You can use it [from inside Claude Code, Claude desktop or Codex](docs/agent-app.md).

## Install

You need:

- **Python 3.11 or newer.**
- **Claude Pro or Max** with the CLI signed in (`claude login`), or a **ChatGPT plan with the Codex CLI** ([Codex setup](docs/codex.md), macOS and Linux only).
- **A mailbox to send from**, ideally on a separate sending domain. [Microsoft 365](docs/microsoft365.md) and SMTP work too.
- **Warmup on that mailbox.** We recommend [TrulyInbox](https://trulyinbox.com/).
- **An address checker.** Without one, found addresses are guesses and are never sent. We recommend [Reoon](https://www.reoon.com/email-verifier/), and [ZeroBounce](https://www.zerobounce.net/members/signup) as well if you write to Microsoft 365 or Google Workspace domains.

Finding businesses and people is free by default. When that runs thin, we recommend [DataForSEO](https://app.dataforseo.com/register) for more businesses and [Hunter](https://hunter.io/users/sign_up) for the right person at each. `detective-leads recommended` lists the one service for each job, and why.

### Let Claude set it up

```bash
git clone <this repository's address> detective-leads
cd detective-leads
claude
```

Then say **"set up Detective Leads for me"**. The repository's `CLAUDE.md` turns Claude Code into the setup guide.

### Or do it yourself

```bash
# 1. Install
python3 -m venv .venv && source .venv/bin/activate && pip install -e .
python -m playwright install chromium

# 2. Add credentials
cp .env.example .env && $EDITOR .env

# 3. Learn your product from your website (writes sellbird.local.yaml)
detective-leads train https://your-company.example

# 4. Confirm what makes a good prospect
detective-leads signals --confirm free

# 5. Find businesses (the default source is free and needs no account)
detective-leads discover

# 6. Open the dashboard and start the loop
detective-leads dashboard     # prints a private link to http://127.0.0.1:5555
detective-leads run
```

On Linux you can also [run it with Docker](docs/docker.md). To add it to your agent, run `detective-leads connect`.

Some internal names are still `sellbird`: the `sellbird/` folder, `sellbird.yaml`, `data/sellbird.db`, `SELLBIRD_*` variables and webhook headers.

## Link a shop CRM

Detective Leads can keep a separate CRM up to date and take work from it:

```bash
detective-leads crm connect https://crm.example.com
```

What is sent, what the CRM can ask for and the wire format: [docs/crm-link.md](docs/crm-link.md).

## What it costs

| | |
|---|---|
| Model calls | Your Claude or ChatGPT subscription. No model API key. |
| Finding businesses | Free on the default source. Paid sources cost money: see [Discovery](docs/signals-and-pipeline.md#1-discover--who-exists). |
| Reading their websites | Free, with no model call. |
| Sending | A mailbox. |
| Warmup, address checks, people lookup | Depends on the service you choose. Some have free tiers. |

## Safety rules

- Every outgoing email waits in the Outbox for your approval until you turn on autopilot yourself.
- A check with no model involved runs before each send and rejects unfilled merge tags, banned phrases, overlong emails, extra links and undeliverable addresses.
- Autopilot still holds back any email that links to a domain that isn't yours or quotes Detective Leads' own instructions.
- Daily send limits, quiet hours and opt-outs apply. `detective-leads sending pause` stops all sending.
- Texts go only to people who said yes.

You are responsible for following the law where you and your recipients are. See [Approval and sending](docs/approval-and-sending.md) and [Legal and deliverability](docs/deliverability.md).

## Coming from Sellbird

Your settings and data keep their names, so they carry over. Run `pip install -e .` once. The `sellbird` command still works.

## Upgrading from Harvey

On first run, `harvey.local.yaml` is renamed to `sellbird.local.yaml` and `data/harvey.db` to `data/sellbird.db`. Nothing already there is overwritten; stop any running Harvey process first. `HARVEY_*` variables still work when the `SELLBIRD_*` one isn't set. If you edited `harvey.yaml` directly, run `git stash`, `git pull`, then `git stash pop`.

## Documentation

| Guide | What's in it |
|---|---|
| [How it works](docs/how-it-works.md) | The heartbeat loop, the subscription budget and the project layout |
| [Signals and the pipeline](docs/signals-and-pipeline.md) | Signals, cohorts, and the discover, profile, enrich and verify stages |
| [Skills and sub-agents](docs/skills-and-agents.md) | The editable sales playbooks |
| [Approval and sending](docs/approval-and-sending.md) | The Outbox, autopilot, office hours and signatures |
| [Dashboard and data](docs/dashboard.md) | The screens, sign-in and storage |
| [Configuration and commands](docs/configuration.md) | `.env`, `sellbird.yaml` and the commands |
| [Extensions](docs/extensions.md) | Adding routes, heartbeat steps and commands |
| [Precleared](docs/precleared.md) | The optional cold-email rules check |
| [Troubleshooting](docs/troubleshooting.md) · [Roadmap](docs/roadmap.md) | Fixing things, and what's next |

## Contributing

Read [CONTRIBUTING.md](CONTRIBUTING.md) first. Questions and bugs: open an issue in this repository. Security problems: see [SECURITY.md](SECURITY.md).

## Licence and credits

Detective Leads is licensed under the [GNU Affero General Public License v3.0](LICENSE) only.

It is built on [Sellbird](https://github.com/ethanplusai/sellbird) (formerly Harvey), and keeps its notices. Harvey releases up to 0.3.x were released under MIT, and that code keeps its MIT notice in [NOTICE](NOTICE), along with the font licences.
