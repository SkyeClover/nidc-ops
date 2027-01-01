import asyncio
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from io import BytesIO
from typing import Literal

import discord as d
from discord import app_commands as ac

import dispatch
import missions
from errors import Refuse
from settings import load

CONFIG, CERT, CODES, G, APP, TOKEN = load(__name__ == "__main__")
scope = d.Object(id=G)
R = dict(enumerate(CONFIG["ranks"], 1))
EC, IC = CODES["EC"], CODES["IC"]
LOA = CONFIG["loa"]
PINGS = CONFIG["pings"]
RECRUIT = CONFIG.get("recruit")
MISSIONS = CONFIG.get("missions")
GRANTABLE = set(CERT) - {EC, IC}
LOG, AAR, BRIDGE = (CONFIG["channels"][n] for n in ("log", "aar", "bridge"))
KINDS = ("apply", "contract", "report", "certify")
SERVICES = ("escort", "combat", "medical", "logistics")
MAX_MSGS = 500
MAX_BYTES = 200_000
MAX_LINE = 2000


def intents_for(mission_config):
    """Enable only the intents the optional mission feature needs."""
    intents = d.Intents(guilds=True, dm_messages=True)
    if mission_config:
        intents.guild_messages = True
        if mission_config.get("allow_plain_intake"):
            intents.message_content = True
    return intents


def staff(kind):
    if kind == "report":
        return {R[k] for k in range(8, 11)}
    if kind == "certify":
        return {R[k] for k in range(7, 11)} | {EC, IC}
    return {R[k] for k in range(7, 11)}


def can_cert(ids):
    return bool(ids & (staff("apply") | {EC}))


def can_schedule(ids):
    return bool(ids & (staff("apply") | {EC, IC}))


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


class Bucket:
    """In-memory per-user rate limit with a bounded number of tracked users."""

    def __init__(self, rate=3, per=60.0, max_users=2048):
        self.rate = rate
        self.per = per
        self.max_users = max_users
        self.hits = OrderedDict()

    def allow(self, key, now=None):
        now = time.monotonic() if now is None else now
        hits = self.hits.get(key)
        if hits is None:
            hits = deque()
        while hits and now - hits[0] >= self.per:
            hits.popleft()
        allowed = len(hits) < self.rate
        if allowed:
            hits.append(now)
            self.hits[key] = hits
            self.hits.move_to_end(key)
            while len(self.hits) > self.max_users:
                self.hits.popitem(last=False)
        elif key in self.hits:
            self.hits.move_to_end(key)
        return allowed


INTAKE_LIMIT = Bucket()


@dataclass(frozen=True)
class Ticket:
    kind: str
    owner: int
    claim: int | None = None
    decision: str | None = None
    schedule: int | None = None
    closed: bool = False


def _member_id(value):
    return (
        int(value)
        if isinstance(value, str) and value.isdecimal() and len(value) in range(17, 21)
        else None
    )


def parse_topic(topic):
    if not isinstance(topic, str):
        return None
    parts = topic.split(":")
    closed = parts[:1] == ["closed"]
    if closed:
        parts = parts[1:]
    if len(parts) < 3 or parts[0] != "nidc" or parts[1] not in KINDS:
        return None
    owner = _member_id(parts[2])
    if owner is None:
        return None
    rest = parts[3:]
    if len(rest) % 2:
        return None
    fields = {}
    for key, value in zip(rest[::2], rest[1::2]):
        if key in fields:
            return None
        fields[key] = value
    if set(fields) - {"claim", "decision", "schedule"}:
        return None
    claim = _member_id(fields["claim"]) if "claim" in fields else None
    if "claim" in fields and claim is None:
        return None
    decision = fields.get("decision")
    if decision is not None and decision not in ("accept", "decline"):
        return None
    schedule = fields.get("schedule")
    if schedule is not None:
        if not schedule.isdecimal() or int(schedule) <= 0:
            return None
        schedule = int(schedule)
    return Ticket(parts[1], owner, claim, decision, schedule, closed)


def topic_for(t, **changes):
    t = replace(t, **changes)
    parts = ["nidc", t.kind, str(t.owner)]
    if t.claim:
        parts += ["claim", str(t.claim)]
    if t.decision:
        parts += ["decision", t.decision]
    if t.schedule:
        parts += ["schedule", str(t.schedule)]
    return ("closed:" if t.closed else "") + ":".join(parts)


def open_tickets(channels, kind, owner):
    found = []
    for c in channels:
        t = parse_topic(getattr(c, "topic", None))
        if t and not t.closed and t.kind == kind and t.owner == owner:
            found.append(c)
    return found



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
        self.add_view(DecisionView())
        for kind in ("apply", "contract", "report", "certify"):
            self.add_view(panel(kind))
        if MISSIONS:
            self.mission_service = missions.setup(self, MISSIONS)
        await tree.sync(guild=scope)
        synced = await tree.fetch_commands(guild=scope)
        check(
            {c.name for c in synced}
            == {c.name for c in tree.get_commands(guild=scope)},
            "Registration mismatch",
        )
        print("Verified command registration:", len(synced), flush=True)

    async def on_message(self, message):
        if MISSIONS and message.guild is not None:
            service = getattr(self, "mission_service", None)
            if service is not None:
                await missions.handle_message(
                    message,
                    self.get_guild(G),
                    MISSIONS,
                    service,
                    self.user.id if self.user else APP,
                )
        await dispatch.route(message, self.get_guild(G))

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
        await fail(i, getattr(error, "original", error))


client = Bot(
    intents=intents_for(MISSIONS),
    activity=d.Game("Star Citizen | DM for help"),
    max_messages=None,
    allowed_mentions=d.AllowedMentions.none(),
)
tree = Tree(client)
if MISSIONS:
    missions.register_commands(tree, scope, MISSIONS)
lock = asyncio.Lock()


def command(desc):
    def wrap(fn):
        return tree.command(guild=scope, description=desc)(
            ac.checks.cooldown(3, 60)(fn)
        )

    return wrap


async def reply(i, s):
    await i.edit_original_response(content=s)


async def ensure(i):
    if not i.response.is_done():
        await i.response.defer(ephemeral=True, thinking=True)


async def fail(i, e):
    if not isinstance(e, Refuse):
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


async def ticket(i, kind, details, note=""):
    g = i.guild
    tag = f"nidc:{kind}:{i.user.id}"
    async with lock:
        # Gateway cache, not fetch_channels(): discord.py rejects the whole listing
        # when the server has a channel type it does not know, such as a server hub.
        channels = g.text_channels
        existing = next(iter(open_tickets(channels, kind, i.user.id)), None)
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
            f"**{kind.upper()}** • Submitted by {i.user.mention}\n{details}\n\n"
            + (note or "Staff: `/claim` to take this, `/transcript` for an internal copy, "
               "`/close` to archive. Administrators can view this channel."),
            suppress_embeds=True,
            **({"view": DecisionView()} if kind == "apply" else {}),
        )
    await dispatch.receipt(i.user, g.id, c.id, kind, False)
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


def cert_name(code):
    want = f"({str(code).strip().casefold()})"
    return next((n for k, n in CERT.items() if k in GRANTABLE and n.casefold().endswith(want)), None)


@command("Request a private certification assessment. EC, IC or R-07+ staff respond")
async def requestcert(
    i, certification: str, details: ac.Range[str, 0, 800] = ""
):
    await do_request_cert(i, certification, details)


async def do_request_cert(i, certification, details=""):
    name = cert_name(certification)
    check(name, "Select a valid qualification code.")
    body = f"Requested qualification: {name}"
    if details.strip():
        body += "\n" + details.strip()
    await ticket(
        i,
        "certify",
        body,
        note="Staff: `/claim` to take this request, then `/schedule YYYY-MM-DD HH:MM` "
        "(UTC) to book the assessment. `/transcript` exports an internal copy; "
        "`/close` archives. IC/EC schedule; awarding stays with `/certify`.",
    )


@requestcert.autocomplete("certification")
async def request_options(i, current: str):
    return await cert_options(i, current)


async def confirm_modal_user(i):
    if i.guild_id != G or i.guild is None or i.guild.id != G:
        raise Refuse("Use the intake panel inside the server.")
    try:
        m = await i.guild.fetch_member(i.user.id)
    except (d.HTTPException, TimeoutError):
        raise Refuse("Could not confirm your server membership. Try the panel again.")
    check(
        m.id == i.user.id and not m.bot,
        "Could not confirm your server membership. Try the panel again.",
    )


async def guarded_modal(i, action):
    try:
        await confirm_modal_user(i)
        if not i.response.is_done():
            await i.response.defer(ephemeral=True, thinking=True)
        await action()
    except Exception as e:  # noqa: BLE001 - modal callbacks must not raise
        await fail(i, e)


async def open_modal(i, modal):
    try:
        if i.guild is None or i.guild.id != i.guild_id or i.guild.id != G:
            raise Refuse("Use the intake panel inside the server.")
        check(
            INTAKE_LIMIT.allow(i.user.id),
            "Please wait a minute before opening another form.",
        )
        await i.response.send_modal(modal)
    except Exception as e:  # noqa: BLE001 - button callbacks must not raise
        await fail(i, e)


class ApplyModal(d.ui.Modal, title="Private application"):
    def __init__(self, *, interest="", availability="", playstyle=""):
        super().__init__()
        self.interest = d.ui.TextInput(
            label="RSI, experience & role interests",
            placeholder="RSI; experience; division/role; skills/ships; why NIDC; training, feedback & following an op lead.",
            style=d.TextStyle.paragraph,
            max_length=1200,
            default=interest or None,
        )
        self.availability = d.ui.TextInput(
            label="Availability (optional)",
            placeholder="Time zone; usual play times; weekly availability; working microphone?",
            style=d.TextStyle.paragraph,
            max_length=200,
            required=False,
            default=availability or None,
        )
        self.playstyle=d.ui.TextInput(label="Normal play, roleplay, or both?",placeholder="Normal gameplay / Roleplay / Both",max_length=80,default=playstyle or None,required=True)
        self.add_item(self.interest)
        self.add_item(self.availability)
        self.add_item(self.playstyle)

    async def on_submit(self, i):
        async def action():
            interest = self.interest.value.strip()
            availability = self.availability.value.strip()
            check(interest, "Enter your interests.")
            details = (
                f"Interest: {interest}\n"
                f"Play preference: {self.playstyle.value.strip() or 'not provided'}\n"
                f"Availability: {availability or 'not provided'}"
            )
            await ticket(i, "apply", details)

        await guarded_modal(i, action)


class ContractModal(d.ui.Modal, title="Private contract request"):
    def __init__(self, *, service="", brief=""):
        super().__init__()
        self.service = d.ui.TextInput(
            label="Service",
            placeholder="escort, combat, medical or logistics",
            style=d.TextStyle.short,
            max_length=20,
            default=service or None,
        )
        self.brief = d.ui.TextInput(
            label="Brief",
            placeholder="What do you need, where and when?",
            style=d.TextStyle.paragraph,
            max_length=1200,
            default=brief or None,
        )
        self.add_item(self.service)
        self.add_item(self.brief)

    async def on_submit(self, i):
        async def action():
            service = self.service.value.strip().casefold()
            brief = self.brief.value.strip()
            check(
                service in SERVICES,
                "Choose escort, combat, medical or logistics.",
            )
            check(brief, "Enter a brief.")
            await ticket(i, "contract", f"{service} • {brief}")

        await guarded_modal(i, action)


class ReportModal(d.ui.Modal, title="Confidential report (not anonymous)"):
    def __init__(self, *, details=""):
        super().__init__()
        self.details = d.ui.TextInput(
            label="Confidential - R-08+ will see this",
            placeholder="What happened? Do not post this publicly.",
            style=d.TextStyle.paragraph,
            max_length=1200,
            default=details or None,
        )
        self.add_item(self.details)

    async def on_submit(self, i):
        async def action():
            details = self.details.value.strip()
            check(details, "Enter report details.")
            await ticket(i, "report", details)

        await guarded_modal(i, action)


class CertificationModal(d.ui.Modal, title="Certification request"):
    def __init__(self, *, code="", details=""):
        super().__init__()
        self.code = d.ui.TextInput(
            label="Qualification code",
            placeholder="For example BCT",
            style=d.TextStyle.short,
            max_length=32,
            default=code or None,
        )
        self.details = d.ui.TextInput(
            label="Details (optional)",
            style=d.TextStyle.paragraph,
            max_length=900,
            required=False,
            default=details or None,
        )
        self.add_item(self.code)
        self.add_item(self.details)

    async def on_submit(self, i):
        async def action():
            await do_request_cert(i, self.code.value, self.details.value)

        await guarded_modal(i, action)


class ApplyPanel(d.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @d.ui.button(
        label="Apply",
        emoji="📝",
        style=d.ButtonStyle.primary,
        custom_id="nidc:intake:apply",
    )
    async def apply(self, i, _):
        await open_modal(i, ApplyModal())


class ContractPanel(d.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @d.ui.button(
        label="Request contract",
        emoji="📦",
        style=d.ButtonStyle.primary,
        custom_id="nidc:intake:contract",
    )
    async def contract(self, i, _):
        await open_modal(i, ContractModal())


class ReportPanel(d.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @d.ui.button(
        label="Report",
        emoji="🚨",
        style=d.ButtonStyle.danger,
        custom_id="nidc:intake:report",
    )
    async def report(self, i, _):
        await open_modal(i, ReportModal())


class CertificationPanel(d.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @d.ui.button(
        label="Request certification",
        emoji="🎓",
        style=d.ButtonStyle.secondary,
        custom_id="nidc:intake:certify",
    )
    async def certify(self, i, _):
        await open_modal(i, CertificationModal())


PANEL_TYPES = {
    "apply": ApplyPanel,
    "contract": ContractPanel,
    "report": ReportPanel,
    "certify": CertificationPanel,
}

PANEL_COPY = {
    "apply": "**Apply to NIDC**\nPress **📝 Apply** to open a private form. "
    "Staff and administrators will see your answers; public chat will not.",
    "contract": "**Request a contract**\nPress **📦 Request contract** to open a "
    "private form. Choose escort, combat, medical or logistics.",
    "report": "**Confidential report**\nPress **🚨 Report** to open a private form. "
    "This is identified, not anonymous, and visible to R-08+ and administrators.",
    "certify": "**Request certification**\nPress **🎓 Request certification** to "
    "open a private form for EC, IC or R-07+ staff.",
}


def panel(kind):
    cls = PANEL_TYPES.get(kind)
    if cls is None:
        raise Refuse("Unknown intake panel.")
    return cls()


async def ticket_at(i, kinds=KINDS):
    c = await i.guild.fetch_channel(i.channel_id)
    t = parse_topic(getattr(c, "topic", None))
    check(t is not None and t.kind in kinds, "Use this in a private ticket room.")
    return c, t


async def do_claim(i):
    async with lock:
        c, t = await ticket_at(i)
        check(not t.closed, "This ticket is closed.")
        m = await fresh(i)
        check(
            ids(m) & staff(t.kind) or m.guild_permissions.administrator,
            "Ticket staff or an administrator only.",
        )
        if t.claim == m.id:
            return await reply(i, "You already claimed this ticket.")
        check(t.claim is None, "Already claimed by another staff member.")
        await c.edit(topic=topic_for(t, claim=m.id), reason=f"Claimed by {m.id}")
        v = await i.guild.fetch_channel(c.id)
        check(parse_topic(v.topic).claim == m.id, "Claim was not persisted; verify the topic.")
    await reply(i, "Claimed. Topic updated.")


@command("Staff: claim this ticket. Persisted in the channel topic")
async def claim(i):
    await do_claim(i)


async def do_release(i):
    async with lock:
        c, t = await ticket_at(i)
        m = await fresh(i)
        check(t.claim is not None, "This ticket is not claimed.")
        check(
            t.claim == m.id or m.guild_permissions.administrator,
            "Only the claimer or an administrator can release.",
        )
        await c.edit(topic=topic_for(t, claim=None), reason=f"Released by {m.id}")
        v = await i.guild.fetch_channel(c.id)
        check(parse_topic(v.topic).claim is None, "Release was not persisted; verify the topic.")
    await reply(i, "Released.")


@command("Staff: release the claim on this ticket, or an administrator may clear it")
async def release(i):
    await do_release(i)


class DecisionView(d.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @d.ui.button(
        label="Accept application",
        style=d.ButtonStyle.success,
        custom_id="nidc:apply:accept",
    )
    async def accept(self, i, _):
        await ensure(i)
        try:
            await do_decide(i, "accept")
        except Exception as e:  # noqa: BLE001 - button callbacks must not raise
            await fail(i, e)

    @d.ui.button(
        label="Decline",
        style=d.ButtonStyle.danger,
        custom_id="nidc:apply:decline",
    )
    async def decline(self, i, _):
        await ensure(i)
        try:
            await do_decide(i, "decline")
        except Exception as e:  # noqa: BLE001 - button callbacks must not raise
            await fail(i, e)


async def do_decide(i, decision):
    check(decision in ("accept", "decline"))
    async with lock:
        c, t = await ticket_at(i, ("apply",))
        check(not t.closed, "This application is closed.")
        m = await fresh(i)
        check(
            ids(m) & staff("apply") or m.guild_permissions.administrator,
            "R-07+ staff or an administrator only.",
        )
        check(t.owner != m.id, "You cannot decide your own application.")
        check(t.decision is None, "This application is already resolved.")
        target = await i.guild.fetch_member(t.owner)
        check(not target.bot)
        check(
            not ids(target) & set(R.values()),
            "Target already holds a rank; assign Recruit manually after review.",
        )
        if decision == "accept":
            check(RECRUIT is not None, "Recruit role is not configured in server.json.")
            role = safe_role(i.guild, RECRUIT)
            check(role.id not in ids(target), "Target already has the Recruit role.")
            line = f"{target.id} • application → {role.name}"
            await audit(i, "Requested application accept " + line)
            await target.add_roles(role, reason=f"Application approved by {m.id}")
            check(
                role.id in ids(await i.guild.fetch_member(target.id)),
                "Recruit grant was not verified; inspect the member before retrying.",
            )
        await c.edit(topic=topic_for(t, decision=decision), reason=f"Application {decision} by {m.id}")
        v = await i.guild.fetch_channel(c.id)
        check(
            parse_topic(v.topic).decision == decision,
            "Decision was not persisted; verify the topic before retrying.",
        )
        if decision == "accept":
            await audit(i, "Verified application accept " + line)
    try:
        delivered = await dispatch.status(target, i.guild.id, c.id, "application")
    except (d.HTTPException, TimeoutError):
        delivered = False
    word = "Approved and Recruit granted." if decision == "accept" else "Declined."
    await reply(i, word + ("" if delivered else " No DM delivered."))


@command("R-07+: accept this application and grant the Recruit role")
async def accept(i):
    await do_decide(i, "accept")


@command("R-07+: decline this application")
async def decline(i):
    await do_decide(i, "decline")


def transcript_text(name, kind, owner, messages):
    head = (
        "NIDC ticket transcript (staff export)\n"
        f"Channel: {name} • Kind: {kind} • Requester: {owner}\n"
        f"Exported: {datetime.now(UTC):%Y-%m-%d %H:%M:%S} UTC\n"
        "PARTIAL EXPORT: Discord may withhold member text/attachments without Message Content access.\n"
        "At most 500 oldest messages. This is not a permanent backup; links may expire.\n"
        "Contains private request content: share only with authorized staff.\n\n"
    )
    chunks = []
    size = len(head.encode("utf8"))
    count = 0
    budget = MAX_BYTES - 128  # reserve room for the truncation notice
    for m in messages:
        count += 1
        when = m.created_at.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S")
        body = " ".join(str(m.content).splitlines()).strip() or "(no text)"
        if len(body) > MAX_LINE:
            body = body[:MAX_LINE] + "…[clipped]"
        line = f"[{when} UTC] {m.author.display_name} ({m.author.id}): {body}"
        links = [r.url for r in getattr(m, "attachments", ())]
        if links:
            line += " | attachments: " + " ".join(links)
        block = (line + "\n").encode("utf8")
        if size + len(block) > budget:
            chunks.append(f"[transcript truncated at output limit after {count - 1} messages]\n")
            break
        chunks.append(line + "\n")
        size += len(block)
    if not count:
        chunks.append("(no messages)\n")
    return head + "".join(chunks)


async def do_transcript(i):
    c, t = await ticket_at(i)
    m = await fresh(i)
    check(
        ids(m) & staff(t.kind) or m.guild_permissions.administrator,
        "Ticket staff only.",
    )
    await ensure(i)
    messages = []
    async for x in c.history(limit=MAX_MSGS, oldest_first=True):
        messages.append(x)
    text = transcript_text(c.name, t.kind, t.owner, messages)
    f = d.File(BytesIO(text.encode("utf8")), filename=f"nidc-transcript-{c.name}.txt")
    await i.followup.send(
        content="Staff-only transcript. Not a permanent backup; attachment links may expire.",
        file=f,
        ephemeral=True,
    )


@command("Staff: receive an ephemeral text transcript of this private ticket")
async def transcript(i):
    await do_transcript(i)


async def do_schedule(i, when):
    async with lock:
        c, t = await ticket_at(i, ("certify",))
        check(not t.closed, "This request is closed.")
        m = await fresh(i)
        check(
            can_schedule(ids(m)) or m.guild_permissions.administrator,
            "EC, IC, R-07+ or an administrator only.",
        )
        at = utc(when)
        await c.edit(
            topic=topic_for(t, schedule=int(at.timestamp())),
            reason=f"Assessment scheduled by {m.id}",
        )
        v = await i.guild.fetch_channel(c.id)
        check(
            parse_topic(v.topic).schedule == int(at.timestamp()),
            "Schedule was not persisted; verify the topic before retrying.",
        )
        await c.send(
            f"Assessment scheduled for **{at:%Y-%m-%d %H:%M} UTC** by {m.mention}. "
            "This is a booking notice, not an award.",
            suppress_embeds=True,
        )
    delivered = False
    try:
        who = await i.guild.fetch_member(t.owner)
        delivered = await dispatch.status(who, i.guild.id, c.id, "certification request")
    except (d.HTTPException, TimeoutError):
        pass
    await reply(
        i,
        f"Scheduled for {at:%Y-%m-%d %H:%M} UTC."
        + ("" if delivered else " No DM delivered."),
    )


@command("Staff: book this certification assessment. Use YYYY-MM-DD HH:MM UTC")
async def schedule(i, when: str):
    await do_schedule(i, when)


@command("Staff: archive the current intake room and remove requester access")
async def close(i):
    await do_close(i)


async def do_close(i):
    async with lock:
        c, t = await ticket_at(i)
        check(not t.closed and c.name.startswith(t.kind + "-"), "Not an open ticket.")
        m = await fresh(i)
        check(
            ids(m) & staff(t.kind) or m.guild_permissions.administrator,
            "Ticket staff or an administrator only.",
        )
        requester = next(
            (
                x
                for x in c.overwrites
                if x.id == t.owner and not isinstance(x, d.Role)
            ),
            None,
        )
        acl = ticket_acl(i.guild, i.guild.me, t.kind)
        await c.edit(
            overwrites=acl,
            topic="closed:" + c.topic,
            name="closed-" + c.name,
            reason=f"Closed by {i.user.id}",
        )
        v = await i.guild.fetch_channel(c.id)
        vt = parse_topic(v.topic)
        check(
            vt is not None
            and vt.closed
            and not any(
                x.id == t.owner and x.id != i.guild.me.id for x in v.overwrites
            ),
            "Archive not verified; check the channel permissions.",
        )
    delivered = False
    if requester is not None:
        try:
            who = await i.guild.fetch_member(requester.id)
            delivered = await dispatch.receipt(who, i.guild.id, c.id, t.kind, True)
        except (d.HTTPException, TimeoutError):
            pass
    await reply(
        i,
        "Archived for staff. "
        + ("Requester notified." if delivered else "No DM delivered."),
    )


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
    await reply(
        i,
        f"{v.url}\nReminders use Discord's native event notifications: "
        "members select **Interested** on the event. The bot sends no custom "
        "reminder DMs and needs no extra intents.",
    )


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
