"""DM directory only. Do not persist, echo, or relay DM bodies."""

import asyncio
import re
import time
from collections import OrderedDict

import discord as d


async def receipt(who, gid, cid, kind, closed):
    if who.bot:
        return False
    label = {
        "report": "request",
        "apply": "application",
        "contract": "contract inquiry",
        "certify": "certification request",
    }[kind]
    status = (
        "was closed and archived for staff."
        if closed
        else f"is open. Continue in your private room: https://discord.com/channels/{gid}/{cid}"
    )
    try:
        async with asyncio.timeout(5):
            await who.send(
                f"NIDC • Your {label} {status}\nReference: {cid}. Replies here go to the directory, not staff.",
                suppress_embeds=True,
            )
        return True
    except (d.HTTPException, TimeoutError):
        return False


async def status(who, gid, cid, label):
    """Generic best-effort status DM. Never includes request bodies or decisions."""
    if who.bot:
        return False
    try:
        async with asyncio.timeout(5):
            await who.send(
                f"NIDC • Your {label} status changed. Open your private room: "
                f"https://discord.com/channels/{gid}/{cid}\n"
                "This is a notice only; replies here do not reach staff.",
                suppress_embeds=True,
            )
        return True
    except (d.HTTPException, TimeoutError):
        return False


recent = OrderedDict()
DESKS = [
    (
        "report abuse harassment safety complaint",
        "recruitment-desk",
        "Confidential, not anonymous • `/report` for R-08+ and admins",
    ),
    (
        "apply application join recruit recruitment",
        "recruitment-desk",
        "Join • `/apply`",
    ),
    (
        "contract contracts hire escort medical logistics combat",
        "request-a-contract",
        "Hire a crew • `/contract`",
    ),
    (
        "training certification certifications cert certs assessment",
        "cert-requests",
        "Training • `/requestcert` an evaluation",
    ),
    (
        "ping pings notifications roster loa operation operations",
        "bot-commands",
        "Crew • `/notifications`, `/roster`, `/loa`, `/operation`",
    ),
    ("rules charter", "company-charter", "Rules"),
]


def guide(g, member, text):
    words = set(re.findall("[a-z]+", text.lower()))
    routes = []
    for keys, name, label in DESKS:
        matches = [c for c in g.text_channels if c.name == name]
        if len(matches) != 1:
            continue
        c = matches[0]
        p = c.permissions_for(member)
        if not p.view_channel or ("`/" in label and not p.use_application_commands):
            continue
        routes.append(
            (
                bool(words.intersection(keys.split())),
                f"{label} → https://discord.com/channels/{g.id}/{c.id}",
            )
        )
    options = [line for hit, line in routes if hit] or [line for _, line in routes]
    return (
        "**NIDC Dispatch** • Directions only. This DM is not sent to staff and does not open a ticket.\n"
        + ("\n".join(options) or "Ask a server moderator for help.")
        + "\nUse slash commands in the server. Never post private details in public chat."
    )


async def route(m, g):
    if m.guild is not None or m.author.bot or g is None:
        return
    now = time.monotonic()
    uid = m.author.id
    if now - recent.get(uid, -100) < 5:
        return
    recent[uid] = now
    recent.move_to_end(uid)
    if len(recent) > 1024:
        recent.popitem(last=False)
    try:
        member = await g.fetch_member(uid)
        await m.channel.send(guide(g, member, m.content), suppress_embeds=True)
    except (d.HTTPException, TimeoutError):
        return