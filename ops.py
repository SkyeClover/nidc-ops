import asyncio
from datetime import UTC, datetime
from typing import Literal

import discord as d
from discord import app_commands as ac

from settings import load

CONFIG, CERT, CODES, G, APP, TOKEN = load(__name__ == "__main__")
scope = d.Object(id=G)
R = dict(enumerate(CONFIG["ranks"], 1))
EC, IC = CODES["EC"], CODES["IC"]
LOA = CONFIG["loa"]
PINGS = CONFIG["pings"]
GRANTABLE = set(CERT) - {EC, IC}
LOG, AAR, BRIDGE = (CONFIG["channels"][n] for n in ("log", "aar", "bridge"))


class Refuse(Exception):
    pass


def staff(kind):
    return {R[k] for k in range(8 if kind == "report" else 7, 11)}


def can_cert(ids):
    return bool(ids & (staff("apply") | {EC}))


def next_rank(actor, target):
    ranks = [n for n, r in R.items() if r in target]
    if not actor & staff("apply") or len(ranks) != 1 or ranks[0] >= 6:
        raise Refuse(
            "R-07+ only. Target must have exactly one rank, R-01 through R-05."
        )
    return R[ranks[0] + 1]


def ids(m):
    return {r.id for r in m.roles}


def check(ok, msg="Not authorized for this action."):
    if not ok:
        raise Refuse(msg)


def utc(s):
    try:
        t = datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=UTC)
    except ValueError:
        raise Refuse("Enter UTC as YYYY-MM-DD HH:MM.")
    check(t > datetime.now(UTC), "Choose a future UTC time.")
    return t


class Bot(d.Client):
    async def setup_hook(self):
        check(
            self.user.id == APP,
            "Dedicated application required.",
        )
        await self.fetch_guild(G)
        await tree.sync(guild=scope)
        synced = await tree.fetch_commands(guild=scope)
        check(
            {c.name for c in synced}
            == {c.name for c in tree.get_commands(guild=scope)},
            "Registration mismatch",
        )
        print("Verified command registration:", len(synced), flush=True)

    async def on_ready(self):
        print("Gateway ready", flush=True)


class Tree(ac.CommandTree):
    async def interaction_check(self, i):
        if i.guild_id != G or not isinstance(i.user, d.Member):
            return False
        if i.type != d.InteractionType.autocomplete:
            await i.response.defer(ephemeral=True, thinking=True)
        return True

    async def on_error(self, i, error):
        e = getattr(error, "original", error)
        print("Command failed:", type(e).__name__, getattr(e, "code", None), flush=True)
        msg = (
            str(e)
            if isinstance(e, Refuse)
            else "Check cooldown, bot permissions and role order. Verify any partial action before retrying."
        )
        if i.response.is_done():
            await i.edit_original_response(content=msg)
        else:
            await i.response.send_message(msg, ephemeral=True)


client = Bot(
    intents=d.Intents(guilds=True),
    max_messages=None,
    allowed_mentions=d.AllowedMentions.none(),
)
tree = Tree(client)
lock = asyncio.Lock()


def command(desc):
    def wrap(fn):
        return tree.command(guild=scope, description=desc)(
            ac.checks.cooldown(3, 60)(fn)
        )

    return wrap


async def reply(i, s):
    await i.edit_original_response(content=s)


async def fresh(i):
    return await i.guild.fetch_member(i.user.id)


async def audit(i, s):
    c = i.guild.get_channel(LOG)
    check(
        c and not c.permissions_for(i.guild.default_role).view_channel,
        "Private log unavailable. Ask an admin to check bot access.",
    )
    await c.send(f"Actor {i.user.id} • {s}")


def ticket_acl(g, who, kind):
    access = d.PermissionOverwrite(
        view_channel=True, send_messages=True, read_message_history=True
    )
    acl = {
        g.default_role: d.PermissionOverwrite(view_channel=False),
        who: access,
        g.me: access,
    }
    for rid in staff(kind):
        r = g.get_role(rid)
        check(r is not None, "Missing staff role.")
        acl[r] = access
    return acl


async def ticket(i, kind, details):
    g = i.guild
    tag = f"nidc:{kind}:{i.user.id}"
    async with lock:
        channels = await g.fetch_channels()
        existing = next((c for c in channels if getattr(c, "topic", None) == tag), None)
        if existing:
            return await reply(i, f"Use your existing room {existing.mention}.")
        room = await g.create_text_channel(
            f"{kind}-{i.id}",
            overwrites=ticket_acl(g, i.user, kind),
            topic=tag,
            reason="NIDC private intake",
        )
        c = await g.fetch_channel(room.id)
        check(
            not c.permissions_for(g.default_role).view_channel
            and c.permissions_for(i.user).view_channel
            and {x.id for x in c.overwrites}
            == {x.id for x in ticket_acl(g, i.user, kind)},
            "Room permission mismatch; no details posted.",
        )
        await c.send(
            f"**{kind.upper()}** • Submitted by {i.user.mention}\n{details}\n\nStaff: use `/close` to archive. Administrators can view this channel.",
            suppress_embeds=True,
        )
    await reply(
        i,
        f"Private room: {c.mention}. Staff and administrators can see your submission.",
    )


@command("Request a private contract briefing with command")
async def contract(
    i,
    service: Literal["escort", "combat", "medical", "logistics"],
    brief: ac.Range[str, 1, 1200],
):
    await ticket(i, "contract", service + " • " + brief)


@command("Apply privately with your interests and availability, no personal details")
async def apply(i, interest: ac.Range[str, 1, 1200]):
    await ticket(i, "apply", interest)


@command("Confidential, not anonymous: R-08+ and administrators can see your report")
async def report(i, details: ac.Range[str, 1, 1200]):
    await ticket(i, "report", details)


@command("Staff: archive the current intake room and remove requester access")
async def close(i):
    async with lock:
        c = await i.guild.fetch_channel(i.channel_id)
        tag = (getattr(c, "topic", None) or "").split(":")
        check(
            len(tag) == 3
            and tag[0] == "nidc"
            and tag[1] in ("apply", "contract", "report")
            and c.name.startswith(tag[1] + "-")
        )
        check(
            ids(await fresh(i)) & staff(tag[1])
            or i.user.guild_permissions.administrator
        )
        acl = ticket_acl(i.guild, i.guild.me, tag[1])
        await c.edit(
            overwrites=acl,
            topic="closed:" + c.topic,
            name="closed-" + c.name,
            reason=f"Closed by {i.user.id}",
        )
        v = await i.guild.fetch_channel(c.id)
        check(
            v.topic.startswith("closed:")
            and not any(
                x.id == int(tag[2]) and x.id != i.guild.me.id for x in v.overwrites
            )
        )
    await reply(i, "Archived for staff. Administrator and staff access still applies.")


def safe_role(g, rid):
    r = g.get_role(rid)
    check(r and not r.managed and r < g.me.top_role, "Check bot role placement.")
    if rid in CERT:
        check(r.name == CERT[rid])
    allowed = (
        d.Permissions(
            attach_files=True,
            create_public_threads=True,
            send_messages_in_threads=True,
            priority_speaker=True,
            manage_threads=True,
            create_events=True,
        )
        if rid in R.values()
        else d.Permissions.none()
    )
    check(
        r.permissions <= allowed,
        "Role gained unexpected permissions. Ask an admin to review.",
    )
    return r


async def switch(i, rid, enabled):
    async with lock:
        m = await fresh(i)
        r = safe_role(i.guild, rid)
        if rid == LOA:
            check(ids(m) & set(R.values()))
        if enabled != (rid in ids(m)):
            await (m.add_roles if enabled else m.remove_roles)(
                r, reason="NIDC self-service"
            )
        check((rid in ids(await fresh(i))) == enabled)
    await reply(i, f"{r.name}: {'on' if enabled else 'off'}")


@command("Opt into or out of one notification role")
async def notifications(
    i, group: Literal["contract", "training", "industrial"], enabled: bool
):
    await switch(i, PINGS[group], enabled)


@command("Ranked personnel: set or clear your leave flag without losing rank")
async def loa(i, away: bool):
    await switch(i, LOA, away)


@command("EC or R-07+: award a qualification by code. IC and EC are manual.")
async def certify(i, member: d.Member, certification: str):
    async with lock:
        check(
            can_cert(ids(await fresh(i))) and member.id != i.user.id and not member.bot
        )
        rid = next(
            (
                k
                for k in GRANTABLE
                if CERT[k]
                .casefold()
                .endswith("(" + certification.strip().casefold() + ")")
            ),
            None,
        )
        check(rid, "Select a valid qualification code.")
        r = safe_role(i.guild, rid)
        check(
            rid not in ids(await i.guild.fetch_member(member.id)), "Already certified."
        )
        msg = f"{member.id} • {r.name}"
        await audit(i, "Requested certification " + msg)
        await member.add_roles(r, reason=f"Certified by {i.user.id}")
        check(rid in ids(await i.guild.fetch_member(member.id)))
        await audit(i, "Verified certification " + msg)
    await reply(i, "Certification verified and logged.")


@certify.autocomplete("certification")
async def cert_options(i, current: str):
    return [
        ac.Choice(name=n, value=n.split("(")[-1][:-1])
        for k, n in CERT.items()
        if k in GRANTABLE and current.casefold() in n.casefold()
    ][:25]


@command("R-07+: advance one rank through R-06, preserving other roles")
async def promote(i, member: d.Member):
    async with lock:
        check(member.id != i.user.id and not member.bot)
        m = await i.guild.fetch_member(member.id)
        check(not m.guild_permissions.administrator)
        rid = next_rank(ids(await fresh(i)), ids(m))
        r = safe_role(i.guild, rid)
        old = safe_role(i.guild, next(iter(ids(m) & set(R.values()))))
        msg = f"{m.id} • {old.name} → {r.name}"
        await audit(i, "Requested promotion " + msg)
        reason = f"Promotion by {i.user.id}"
        await m.add_roles(r, reason=reason)
        try:
            await m.remove_roles(old, reason=reason)
        except d.HTTPException:
            if old.id in ids(await i.guild.fetch_member(m.id)):
                await m.remove_roles(r, reason="Incomplete promotion rollback")
            raise
        check(ids(await i.guild.fetch_member(m.id)) & set(R.values()) == {rid})
        await audit(i, "Verified promotion " + msg)
    await reply(i, "Promotion verified and logged.")


@command("Look up a member’s rank and qualification codes privately")
async def roster(i, member: d.Member):
    check(ids(i.user) & set(R.values()) or i.user.guild_permissions.administrator)
    labels = [
        r.name if r.id in R.values() else r.name.split("(")[-1].rstrip(")")
        for r in member.roles
        if r.id in R.values() or r.id in CERT or r.id == LOA
    ]
    await reply(
        i,
        member.mention
        + " • "
        + (", ".join(labels) or "No qualifications or rank on file."),
    )


@command("R-05+: schedule a Command Bridge event. Use YYYY-MM-DD HH:MM UTC")
async def operation(i, title: ac.Range[str, 2, 90], start_utc: str):
    check(ids(await fresh(i)) & {R[k] for k in range(5, 11)})
    room = i.guild.get_channel(BRIDGE)
    check(isinstance(room, d.VoiceChannel), "Bot needs Command Bridge access.")
    event = await i.guild.create_scheduled_event(
        name=title,
        start_time=utc(start_utc),
        channel=room,
        entity_type=d.EntityType.voice,
        privacy_level=d.PrivacyLevel.guild_only,
    )
    v = await i.guild.fetch_scheduled_event(event.id)
    await reply(i, v.url)


@command("Post an internal after-action summary. Do not include private details.")
async def aar(i, summary: ac.Range[str, 1, 1500]):
    c = i.guild.get_channel(AAR)
    check(
        ids(i.user) & set(R.values())
        and c
        and c.permissions_for(i.user).send_messages
        and not c.permissions_for(i.guild.default_role).view_channel
    )
    msg = await c.send(
        f"**After-action report** • {i.user.mention}\n" + summary, suppress_embeds=True
    )
    await reply(i, msg.jump_url)


if __name__ == "__main__":
    client.run(TOKEN, log_handler=None)
