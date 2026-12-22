# NIDC Operations

Self-hosted Discord bot for one guild. Python 3.14 and discord.py. One outbound gateway connection; no AI, subscription, web server, or separate database. This repository contains the bot only, not a guild provisioner. The checked-in IDs are deliberately invalid examples.

## Owner setup

1. Create a dedicated application in the [Discord Developer Portal](https://discord.com/developers/applications). Leave the interactions endpoint blank and privileged intents off. Install with `bot` and `applications.commands`. Grant Manage Channels, Manage Roles, View Channels, Send Messages, Read Message History, Connect and Create Events. Do **not** grant Administrator. Put the bot below R-07 and above R-06, certificates, notification and leave roles. Use a dedicated application: startup replaces that application's guild command list.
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

3. In `.env` set the dedicated bot token, application ID and server ID. Never send a token in chat or commit either private file. Use Discord Developer Mode → Copy ID to replace **every** number in `server.json`. `ranks` is ordered R-01 to R-10, `loa` and `pings` are role IDs. `certifications` maps quoted role IDs to exact role names ending in unique uppercase codes. Retain `(EC)` and `(IC)`; other certifications are customizable. Use permission-neutral certificates, leave and ping roles. Never give notification or leave roles private channel grants. Review certification-specific access before enabling awards.
4. `channels.log` and `channels.aar` are private text channels for audit and after-action reports. Deny View Channel to everyone by default; grant the bot view, send and history. Grant the bot View, Connect and Create Events on `channels.bridge` (voice). Enable application commands at intake desks. Test access as an ordinary member, not just an administrator.
5. Run `python ops.py` from the virtual environment. Look for verified command registration and gateway readiness. Use one process only. On transfer, stop the previous instance before starting the replacement. The new operator should control the Discord application and rotate credentials privately. Sharing code does not transfer app ownership.

## Commands and privacy

- `/contract`, `/apply`: one private room per requester per type with R-07+. `/report`: identified, not anonymous, R-08+. Administrators and the bot can see these rooms. `/close` retains a staff archive; administrators must manage retention and channel count. Division assignments are manual.
- `/notifications`: opt into or out of one of three pings. `/loa`: ranked members toggle leave. `/roster`: private lookup by ranked members or administrators.
- `/certify`: EC or R-07+ awards a qualification, never to self; IC and EC remain manual. `/promote`: R-07+ advances a single rank up to R-06. Review logs if a multi-step change fails. Rank permissions through R-06 are limited to the allowlist in `safe_role`.
- `/operation`: R-05+ schedules a voice event using `YYYY-MM-DD HH:MM` UTC. `/aar`: ranked members post to the internal board if they can send there.

Offline tests use only the sample configuration. Before using real data, open a dummy report, verify a second ordinary member and non-admin R-07 cannot access it, close it, then verify exclusion of the requester. Toggle a ping on and off. Verify staff audit delivery and denied grants in a test guild. Discord stores messages and role state. Do not file public issues with real reports, credentials or identifying logs.

MIT license. No endorsement by Discord or any game publisher.
