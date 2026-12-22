# NIDC Operations

### Dispatch and receipts
`dispatch.py` handles member DMs only. Try `apply`, `contract`, `report`, `training`, `certification`, `notifications` or `help`. Matching uses unique visible channel names (see `DESKS`). No forwarding, ticket creation or staff replies via DM. Ticket open and close receipts are best effort, with no submission text. Generic status notices for applications and certification requests are also sent by DM when possible; they never include decision details. Test with a consenting member, including blocked DMs. Activity: Playing Star Citizen | DM for help. No privileged intents.

Self-hosted Discord bot for one guild. Python 3.14 and discord.py. One outbound gateway connection; no subscription, web server, separate database or custom scheduler. This repository contains the bot only, not a guild provisioner. The checked-in IDs are deliberately invalid examples.

## Owner setup

1. Create a dedicated application in the [Discord Developer Portal](https://discord.com/developers/applications). Leave the interactions endpoint blank and privileged intents off. Install with `bot` and `applications.commands`. Grant Manage Channels, Manage Roles, View Channels, Send Messages, Read Message History, Connect and Create Events. Do **not** grant Administrator. Put the bot below R-07 and above R-06, certificates, notification, leave and Recruit roles. Create a permission-neutral **Recruit** role for accepted applicants and keep it **below the bot**. Use a dedicated application: startup replaces that application's guild command list.
2. Clone this repository on a trusted host, then run:

```sh
python3.14 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python -m unittest -v
umask 077
cp -n .env.example .env
cp -n server.example.json server.json
```

3. In `.env` set the dedicated bot token, application ID and server ID. Never send a token in chat or commit either private file. Use Discord Developer Mode → Copy ID to replace **every** number in `server.json`. `ranks` is ordered R-01 to R-10, `loa` and `pings` are role IDs. `recruit` is the optional ID of the permission-neutral Recruit role; `/accept` refuses until it is set. Existing configurations without `recruit` still load, but cannot approve applications. `certifications` maps quoted role IDs to exact role names ending in unique uppercase codes. Retain `(EC)` and `(IC)`; other certifications are customizable. Use permission-neutral certificates, leave, ping and Recruit roles. Never give notification or leave roles private channel grants. Review certification-specific access before enabling awards.
4. `channels.log` and `channels.aar` are private text channels for audit and after-action reports. Deny View access to everyone by default; grant the bot view, send and history. Grant the bot View, Connect and Create Events on `channels.bridge` (voice). Enable application commands at intake desks. Test access as an ordinary member, not just an administrator.
5. Run `python ops.py` from the virtual environment. Look for verified command registration and gateway readiness. Use one process only. On transfer, stop the previous instance before starting the replacement. The new operator should control the Discord application and rotate credentials privately. Sharing code does not transfer app ownership.

## Commands and privacy

- `/apply`, `/contract`, `/report` open one private room per requester per kind. `/report` is identified, not anonymous, and visible to R-08+ only. Administrators and the bot can see ticket rooms. `/close` retains a staff archive; administrators must manage retention and channel count. Division assignments are manual.
- Ticket state is stored in the channel topic as `nidc:<kind>:<owner>[:claim:<staff>][:decision:<accept|decline>][:schedule:<unix>]`. A closed topic is prefixed `closed:`. The legacy open form `nidc:<kind>:<owner>` still opens, deduplicates and closes exactly as before. A closed or claimed ticket is never treated as a duplicate of a new request; an open ticket of the same kind still is.
- `/claim` (ticket staff, or an administrator) records the claiming staff member in the topic after verifying the write. `/release` clears it; only the claimer or an administrator may release. Claim and release refuse closed tickets and never create or delete channels.
- `/accept` and `/decline` (R-07+ staff or an administrator) resolve the current application room. The Accept/Decline buttons posted on each new application call the same handler with fresh member/role lookup on every click. Accept refuses self-approval, bot or already-ranked targets, an already-resolved application, and targets that already hold Recruit. It grants **only** the configured permission-neutral Recruit role below the bot, verifies the member afterwards, then persists the decision in the topic. Decline persists without granting a role. A failed write is reported for manual verification. Decision DMs are generic and best effort.
- `/transcript` returns a bounded UTF-8 `.txt` file **ephemerally** to authorized ticket staff or administrators only. It includes timestamps, author display names and IDs, message text and attachment URLs, up to 500 messages or 200,000 bytes. Attachment links are references and may expire; a transcript is not a permanent archive or backup. The command never deletes channels, never posts ticket bodies to a public channel, and never writes transcript contents to the audit log.
- `/notifications`: opt into or out of one of three pings. `/loa`: ranked members toggle leave. `/roster`: private lookup by ranked members or administrators.
- `/certify`: EC or R-07+ awards a qualification, never to self; IC and EC remain manual to award. `/promote`: R-07+ advances a single rank up to R-06. Review logs if a multi-step change fails. Rank permissions through R-06 are limited to the allowlist in `safe_role`.
- `/requestcert` opens a private certification request visible to the requester, EC, IC and R-07+. `/claim` takes the request; `/schedule YYYY-MM-DD HH:MM` (UTC) is available to EC, IC, R-07+ or an administrator. Scheduling validates a future UTC timestamp, persists the epoch in the topic, verifies it, and posts a booking notice plus a generic best-effort DM. Scheduling does **not** award the qualification; award remains `/certify`. IC can schedule but cannot award.
- `/operation`: R-05+ schedules a voice event using `YYYY-MM-DD HH:MM` UTC. `/aar`: ranked members post to the internal board if they can send there.

## Intake panels

Each intake desk can host a persistent emoji button panel instead of relying on slash commands. One click opens a private modal; the modal submission goes through the same `ticket()` path, duplicate lock and visibility rules as the slash commands. No form body is posted in the public channel.

| Panel | Emoji button | Modal fields |
| --- | --- | --- |
| `apply` | 📝 Apply | Interests, optional availability |
| `contract` | 📦 Request contract | Service (escort/combat/medical/logistics), brief |
| `report` | 🚨 Report | Confidential details with R-08+ warning |
| `certify` | 🎓 Request certification | Qualification code, optional details |

Operators post these as the bot from the relevant desk channel, for example:

```python
await channel.send(ops.PANEL_COPY["apply"], view=ops.panel("apply"))
```

`ops.panel(kind)` returns the persistent view; `ops.PANEL_COPY[kind]` is safe public copy. The views are registered during `setup_hook`, so existing posts keep working after a restart. Suggested placement: Apply and Report in the recruitment desk, Request contract in the contract desk, Request certification in the certification desk. Channel names are deployment-specific; resolve the channel rather than hard-coding IDs.

Panels do not bypass exposure rules. A modal checks fresh guild membership before submitting, defers ephemerally, and uses the existing per-user command limits plus a separate in-memory intake limit of three form opens per user per minute (bounded user table) because buttons bypass slash-command cooldowns.

## Operation reminders

Operation reminders use Discord's **native scheduled-event notifications**. Members opt in by selecting **Interested** on the event; Discord then applies each member's own notification settings. The bot does not send reminder DMs, does not request privileged presence/member intents, and does not run a second in-process scheduler. The trade-off is explicit: if a member does not mark Interested or has server/event notifications disabled, the bot will not remind them. This is intentional to keep the host lightweight and avoid duplicate or lost reminders. The `/operation` confirmation says so in-channel.

## Tests and limits

Offline tests use only the sample configuration and in-memory fakes; nothing here has been exercised against a live guild. Run `.venv/bin/python -m unittest -v` and `uvx ruff check --isolated .` before deployment. Before using real data: open a dummy report; verify a second ordinary member and non-admin R-07 cannot access it; close it and verify requester exclusion. Run claim/release, approve a dummy application with Recruit configured, test a blocked-DM applicant, export a transcript as staff and as a non-staff member, and schedule a certification request with a future UTC time. Verify staff audit delivery and denied grants in a test guild. Discord stores messages and role state. Do not file public issues with real reports, credentials or identifying logs.

MIT license. No endorsement by Discord or any game publisher.
