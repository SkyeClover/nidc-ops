"""Discord-facing mission adapter.

The durable store and renderer live in ``missions``. This module contains only
Discord interaction plumbing so it can be loaded after the store without an
import cycle.
"""

import re
from dataclasses import dataclass

import discord as d
from discord import app_commands as ac

from errors import Refuse
from missions import (
    DIVISIONS,
    MAX_BRIEF,
    MAX_REPORT,
    TERMINAL,
    MissionService,
    briefing_embed,
    can_act,
    command_member,
    parse_briefing,
    route,
    route_pairs,
)

SERVICE = None
BOT = None


def configure(service):
    global SERVICE
    SERVICE = service
    return service


def current():
    if SERVICE is None:
        raise Refuse("Mission dispatch is not configured.")
    return SERVICE


def setup(bot, config, path=None, guild_id=None):
    """Create the durable service, then register one stable view per active mission."""

    global BOT
    BOT = bot
    service = configure(MissionService(path, config))
    restore_views(bot, service, config)
    return service


async def _ensure(i):
    if not i.response.is_done():
        await i.response.defer(ephemeral=True, thinking=True)


async def _fail(i, error):
    msg = (
        str(error)
        if isinstance(error, Refuse)
        else "Mission action failed. Verify the mission state and Discord permissions before retrying."
    )
    if i.response.is_done():
        await i.edit_original_response(content=msg)
    else:
        await i.response.send_message(msg, ephemeral=True)


async def _reply(i, text):
    await i.edit_original_response(content=text)


async def _fresh_member(i):
    if i.guild is None or i.guild_id != i.guild.id:
        raise Refuse("Use mission commands inside the server.")
    try:
        member = await i.guild.fetch_member(i.user.id)
    except (d.HTTPException, TimeoutError):
        raise Refuse("Could not confirm your server membership. Try again.")
    if member is None or member.bot:
        raise Refuse("Could not confirm your server membership. Try again.")
    return member


def _roles(member):
    return {role.id for role in getattr(member, "roles", ())}


def _in_control(i, config):
    if i.channel_id != config["control_channel"]:
        raise Refuse("Use the configured private operations-control channel.")


def _destinations(config, mission=None):
    items = [
        ("control", config["control_channel"], ()),
        (
            "headquarters",
            config["headquarters_channel"],
            (config["headquarters_ping"],) if config.get("headquarters_ping") else (),
        ),
    ]
    if mission is not None:
        routes = mission.routes
    else:
        routes = [
            (division, subdivision)
            for division, subdivisions in DIVISIONS.items()
            for subdivision in subdivisions
        ]
    grouped = {}
    order = []
    for division, subdivision in routes:
        route_cfg = route(config, division, subdivision)
        channel_id = route_cfg["channel"]
        if channel_id not in grouped:
            grouped[channel_id] = []
            order.append(channel_id)
        if route_cfg["role"] not in grouped[channel_id]:
            grouped[channel_id].append(route_cfg["role"])
    for channel_id in order:
        items.append(("route", channel_id, tuple(grouped[channel_id])))
    return items


async def _channel(guild, channel_id):
    channel = guild.get_channel(channel_id)
    if channel is None:
        try:
            channel = await guild.fetch_channel(channel_id)
        except (d.HTTPException, TimeoutError, d.NotFound):
            raise Refuse("A configured mission channel is missing or hidden from the bot.")
    if channel is None:
        raise Refuse("A configured mission channel is missing or hidden from the bot.")
    return channel


def _audience_roles(config, channel_id):
    """One configured viewer set, shared by preflight, writes and interactions."""
    allowed = set(config.get("command_roles", ()))
    allowed.update(config.get("audience_roles", {}).get(str(channel_id), ()))
    if channel_id == config.get("headquarters_channel") and config.get("headquarters_ping"):
        allowed.add(config["headquarters_ping"])
    for subdivisions in config.get("routes", {}).values():
        for entry in subdivisions.values():
            if entry["channel"] == channel_id:
                allowed.add(entry["role"])
    return allowed


def _safe_channel(guild, channel, config=None, extra_roles=()):
    if getattr(channel, "type", d.ChannelType.text) != d.ChannelType.text or isinstance(
        channel, d.Thread
    ):
        raise Refuse("Mission destinations must be text channels.")
    if channel.permissions_for(guild.default_role).view_channel:
        raise Refuse("Mission destinations must be private from @everyone.")
    if guild.me is None:
        raise Refuse("Bot membership is not ready; retry after startup.")
    perms = channel.permissions_for(guild.me)
    if not (
        perms.view_channel
        and perms.send_messages
        and perms.read_message_history
        and getattr(perms, "embed_links", True)
    ):
        raise Refuse("The bot lacks view, send, history or embed permission in a mission channel.")
    config = config or {}
    allowed = _audience_roles(config, channel.id)
    # Only this application's managed role is inherently private to the bot.
    # Shared display/member roles must be explicitly configured as viewers.
    allowed |= {
        role.id for role in getattr(guild.me, "roles", ())
        if getattr(role, "managed", False)
        and getattr(getattr(role, "tags", None), "bot_id", None) == guild.me.id
    }
    overwrites = getattr(channel, "overwrites", None)
    if hasattr(overwrites, "items"):
        items = overwrites.items()
    else:
        items = ((target, None) for target in (overwrites or ()))
    for target, overwrite in items:
        if target is guild.default_role:
            continue
        view = getattr(overwrite, "view_channel", False)
        if not view:
            continue
        if target is guild.me or getattr(target, "id", None) == getattr(guild.me, "id", None):
            continue
        roles = getattr(target, "roles", None)
        if roles is not None:
            if getattr(target, "id", None) in allowed or {
                role.id for role in roles
            } & allowed:
                continue
            if getattr(getattr(target, "guild_permissions", None), "administrator", False):
                continue
            raise Refuse("Mission destination exposes the briefing to an unrelated member.")
        if getattr(target, "id", None) in allowed:
            continue
        if getattr(getattr(target, "guild_permissions", None), "administrator", False):
            continue
        if getattr(getattr(target, "permissions", None), "administrator", False):
            continue
        raise Refuse("Mission destination exposes the briefing to an unrelated role.")


def _route_roles_for(config, mission):
    return tuple(
        route(config, division, subdivision)["role"]
        for division, subdivision in mission.routes
    )


async def check_command_channels(guild, config):
    """Re-verify control/log/headquarters on every command and button click."""

    for channel_id in (
        config["control_channel"],
        config["log_channel"],
        config["headquarters_channel"],
    ):
        _safe_channel(guild, await _channel(guild, channel_id), config)


async def check_destinations(guild, config, division=None, subdivision=None):
    """Refuse missing, public or non-text configured IDs; never create a channel."""

    mission = None
    if division and subdivision:
        mission = type("RouteOnly", (), {"routes": route_pairs(division, subdivision)})()
    for _kind, channel_id, pings in _destinations(config, mission):
        _safe_channel(guild, await _channel(guild, channel_id), config, pings)


@dataclass(frozen=True)
class PublishResult:
    posted: int = 0
    edited: int = 0
    failed: int = 0
    pending: tuple = ()


def _allowed(pings):
    if not pings:
        return d.AllowedMentions.none()
    return d.AllowedMentions(
        everyone=False, users=False, roles=[d.Object(id=p) for p in pings]
    )


def _marker(mission_id, kind):
    return f"[[NIDC-MISSION:{mission_id}:{kind}]]"


async def _find_marker(channel, mission_id, kind, bot_id, marker=None):
    marker = marker or _marker(mission_id, kind)
    try:
        async for message in channel.history(limit=50):
            if getattr(getattr(message, "author", None), "id", None) != bot_id:
                continue
            if marker in str(getattr(message, "content", "") or ""):
                return message
    except (d.HTTPException, TimeoutError):
        return None
    return None


async def _deliver_one(
    guild,
    config,
    service,
    mission,
    kind,
    channel_id,
    pings,
    *,
    announce=False,
    recover=False,
):
    service.ensure_delivery(mission.id, kind, channel_id)
    row = service.delivery(mission.id, kind, channel_id)
    channel = await _channel(guild, channel_id)
    _safe_channel(guild, channel, config, _route_roles_for(config, mission) if kind == "route" else ())
    embed = d.Embed.from_dict(briefing_embed(mission))
    no_ping = d.AllowedMentions.none()
    if row.message_id:
        try:
            message = await channel.fetch_message(row.message_id)
        except (d.NotFound, d.Forbidden, d.HTTPException):
            message = await _find_marker(channel, mission.id, kind, guild.me.id)
        if message is not None:
            try:
                kwargs = {"embed": embed, "allowed_mentions": no_ping}
                if mission.status in TERMINAL:
                    kwargs["view"] = None
                await message.edit(**kwargs)
            except (d.NotFound, d.Forbidden, d.HTTPException, TimeoutError) as error:
                service.mark_delivery(mission.id, kind, channel_id, "failed", error=error)
                return False, False
            service.mark_delivery(
                mission.id, kind, channel_id, "sent", message_id=message.id
            )
            return False, True
        service.mark_delivery(
            mission.id, kind, channel_id, "missing", error="Message no longer exists."
        )
        if not recover:
            return False, False
    else:
        message = await _find_marker(channel, mission.id, kind, guild.me.id)
        if message is not None:
            try:
                kwargs = {"embed": embed, "allowed_mentions": no_ping}
                if mission.status in TERMINAL:
                    kwargs["view"] = None
                await message.edit(**kwargs)
            except (d.NotFound, d.Forbidden, d.HTTPException, TimeoutError) as error:
                service.mark_delivery(mission.id, kind, channel_id, "failed", error=error)
                return False, False
            service.mark_delivery(
                mission.id, kind, channel_id, "sent", message_id=message.id
            )
            return False, True
    content = _marker(mission.id, kind)
    if announce and pings and mission.status not in TERMINAL:
        content = " ".join(f"<@&{ping}>" for ping in pings) + " " + content
    view = None if mission.status in TERMINAL else mission_view(mission.id, config, service)
    try:
        message = await channel.send(
            content=content,
            embed=embed,
            allowed_mentions=_allowed(pings if announce and mission.status not in TERMINAL else ()),
            view=view,
        )
    except (d.HTTPException, TimeoutError, d.Forbidden, RuntimeError) as error:
        service.mark_delivery(mission.id, kind, channel_id, "failed", error=error)
        return False, False
    service.mark_delivery(mission.id, kind, channel_id, "sent", message_id=message.id)
    return True, False


async def _publish(guild, config, service, mission, *, announce=False, recover=False):
    posted = edited = failed = 0
    for kind, channel_id, pings in _destinations(config, mission):
        try:
            was_posted, was_edited = await _deliver_one(
                guild,
                config,
                service,
                mission,
                kind,
                channel_id,
                pings,
                announce=announce,
                recover=recover,
            )
        except Refuse as error:
            service.mark_delivery(mission.id, kind, channel_id, "failed", error=error)
            failed += 1
            continue
        except Exception as error:  # noqa: BLE001 - per-destination partial failure
            service.mark_delivery(mission.id, kind, channel_id, "failed", error=error)
            failed += 1
            continue
        posted += int(was_posted)
        edited += int(was_edited)
        failed += int(not (was_posted or was_edited))
    pending = tuple(service.pending_deliveries(mission.id))
    return PublishResult(posted, edited, failed, pending)


async def publish_mission(guild, mission, config, service):
    return await _publish(guild, config, service, mission)


def _audit_text(event):
    detail = (event.detail or "—").replace("\n", " ")
    if len(detail) > 300:
        detail = detail[:297] + "…"
    return f"[{event.at}] {event.mission_id} • {event.action} by {event.actor} • {detail}"


async def audit_event(guild, config, service, event_id):
    event = service.event(event_id)
    if event is None:
        return False
    channel_id = config["log_channel"]
    service.ensure_audit(event_id, channel_id)
    row = service.audit_row(event_id, channel_id)
    if row and row["state"] == "sent":
        service.supersede_audit(event_id, channel_id)
        return True
    if service.audit_sent_elsewhere(event_id, channel_id):
        service.supersede_audit(event_id, channel_id)
        service.mark_audit(event_id, channel_id, "duplicate")
        return True
    marker = f"[audit:{event_id}:{channel_id}]"
    try:
        channel = await _channel(guild, channel_id)
        _safe_channel(guild, channel, config)
        existing = await _find_marker(channel, "", "", guild.me.id, marker=marker)
        if existing is not None:
            service.supersede_audit(event_id, channel_id)
            service.mark_audit(event_id, channel_id, "sent", message_id=existing.id)
            return True
        message = await channel.send(
            f"{marker} {_audit_text(event)}",
            allowed_mentions=d.AllowedMentions.none(),
        )
    except Exception as error:  # noqa: BLE001 - audit failure must not lose the action
        service.mark_audit(event_id, channel_id, "failed", error=error)
        return False
    service.supersede_audit(event_id, channel_id)
    service.mark_audit(event_id, channel_id, "sent", message_id=message.id)
    return True


async def _audit_change(guild, config, service, change):
    if change.event_id:
        await audit_event(guild, config, service, change.event_id)


async def retry_pending_audit(guild, config, service):
    fixed = 0
    for row in service.pending_audit():
        if await audit_event(guild, config, service, row["event_id"]):
            fixed += 1
    return fixed


async def retry_mission(guild, config, service, mission_id):
    mission = service.get(mission_id)
    published = await _publish(guild, config, service, mission, recover=True)
    await retry_pending_audit(guild, config, service)
    pending = tuple(service.pending_deliveries(mission.id))
    return PublishResult(published.posted, published.edited, len(pending), pending)


async def create_mission(guild, config, service, fields, actor):
    await check_destinations(guild, config, fields["division"], fields["subdivision"])
    change = service.create(fields, actor)
    if BOT is not None:
        BOT.add_view(MissionView(change.mission.id, config, service))
    await _publish(guild, config, service, change.mission, announce=True)
    await _audit_change(guild, config, service, change)
    return change


async def do_create(i, config, service, briefing):
    try:
        await _ensure(i)
        _in_control(i, config)
        await check_command_channels(i.guild, config)
        member = await _fresh_member(i)
        if not command_member(_roles(member), config):
            raise Refuse("R-07+ command roles only.")
        fields = parse_briefing(briefing)
        change = await create_mission(i.guild, config, service, fields, member.id)
        pending = service.pending_deliveries(change.mission.id)
        note = (
            f" Delivery copies pending: {len(pending)}; run /missionretry."
            if pending
            else ""
        )
        await _reply(i, f"Created {change.mission.id}.{note}")
    except Exception as error:  # noqa: BLE001 - command callbacks must not raise
        await _fail(i, error)


async def do_status(i, config, service, mission_id):
    try:
        await _ensure(i)
        _in_control(i, config)
        await check_command_channels(i.guild, config)
        member = await _fresh_member(i)
        mission = service.get(mission_id)
        if not can_act("status", _roles(member), config, mission):
            raise Refuse("Not authorized for this mission.")
        events = service.events(mission.id)[-5:]
        lines = [
            f"{mission.id} • {mission.status}",
            f"{mission.name} • {mission.division} / {mission.subdivision}",
            f"Priority {mission.priority} • Time {mission.time} • Payout {mission.payout}",
        ]
        if mission.last_report:
            lines.append("Latest report: " + mission.last_report[:500])
        if events:
            lines.append(
                "Audit: " + " | ".join(f"{e.at} {e.action} by {e.actor}" for e in events)
            )
        await _reply(i, "\n".join(lines))
    except Exception as error:  # noqa: BLE001
        await _fail(i, error)


async def do_cancel(i, config, service, mission_id, reason):
    try:
        await _ensure(i)
        _in_control(i, config)
        await check_command_channels(i.guild, config)
        member = await _fresh_member(i)
        if not command_member(_roles(member), config):
            raise Refuse("R-07+ command roles only.")
        if not str(reason or "").strip():
            raise Refuse("A cancellation reason is required.")
        change = service.transition(mission_id, "cancel", member.id, reason)
        await publish_mission(i.guild, change.mission, config, service)
        await _audit_change(i.guild, config, service, change)
        await _reply(i, f"{change.mission.id} cancelled and logged.")
    except Exception as error:  # noqa: BLE001
        await _fail(i, error)


async def do_retry(i, config, service, mission_id):
    try:
        await _ensure(i)
        _in_control(i, config)
        await check_command_channels(i.guild, config)
        member = await _fresh_member(i)
        if not command_member(_roles(member), config):
            raise Refuse("R-07+ command roles only.")
        result = await retry_mission(i.guild, config, service, mission_id)
        await _reply(
            i,
            f"{mission_id} reconciled. Posted {result.posted}, edited {result.edited}, "
            f"pending {len(result.pending)}.",
        )
    except Exception as error:  # noqa: BLE001
        await _fail(i, error)


BUTTON_SPECS = (
    ("acknowledge", "acknowledge", "Acknowledge", "✅", d.ButtonStyle.secondary),
    ("accept", "accept", "Accept", "📥", d.ButtonStyle.success),
    ("begin", "begin", "Begin", "▶️", d.ButtonStyle.primary),
    ("request_support", "support", "Request Support", "🆘", d.ButtonStyle.secondary),
    ("complete", "complete", "Complete", "🏁", d.ButtonStyle.success),
    ("fail", "fail", "Fail", "⛔", d.ButtonStyle.danger),
)
REPORT_MODAL_ACTIONS = {"request_support", "complete", "fail"}


def _custom(mission_id, suffix):
    return f"nidc:mission:{mission_id}:{suffix}"


async def _authorize_binding(interaction, mission, config, service, kind=None, channel_id=None, message_id=None):
    """Require the clicked component to belong to a recorded mission copy."""

    if interaction.guild is None or interaction.guild.me is None:
        raise Refuse("Button binding could not be verified inside the server.")
    message = getattr(interaction, "message", None)
    if message is None:
        # Modal submissions may omit the originating message. The binding is
        # held by the server-created modal, never supplied in user form fields.
        if kind is None or channel_id is None or message_id is None:
            raise Refuse("Button binding is unavailable; use the current mission message.")
        if getattr(interaction, "channel_id", None) != channel_id:
            raise Refuse("Button binding does not match this delivery channel.")
        known = any(
            row.kind == kind and row.channel_id == channel_id
            and row.message_id == message_id and row.state == "sent"
            for row in service.deliveries(mission.id)
        )
        if not known:
            raise Refuse("Button binding does not match a recorded mission copy.")
        try:
            origin = await _channel(interaction.guild, channel_id)
            message = await origin.fetch_message(message_id)
        except (d.HTTPException, TimeoutError):
            raise Refuse("The original mission briefing could not be verified.")
    author = getattr(message, "author", None)
    if getattr(author, "id", None) != interaction.guild.me.id:
        raise Refuse("Button binding does not belong to this bot.")
    actual_channel = getattr(interaction, "channel_id", None)
    actual_message = getattr(message, "id", None)
    if channel_id is not None and actual_channel != channel_id:
        raise Refuse("Button binding does not match this delivery channel.")
    if message_id is not None and actual_message != message_id:
        raise Refuse("Button binding does not match this delivery message.")
    matches = [
        delivery
        for delivery in service.deliveries(mission.id)
        if delivery.channel_id == actual_channel
        and delivery.message_id == actual_message
        and delivery.state == "sent"
    ]
    if not matches:
        raise Refuse("Button binding does not match a recorded mission copy.")
    delivery = matches[0]
    if kind is not None and delivery.kind != kind:
        raise Refuse("Button binding has the wrong delivery kind.")
    allowed = {
        (candidate_kind, channel)
        for candidate_kind, channel, _pings in _destinations(config, mission)
    }
    if (delivery.kind, delivery.channel_id) not in allowed:
        raise Refuse("Button binding no longer matches a configured destination.")
    channel = await _channel(interaction.guild, delivery.channel_id)
    extra = _route_roles_for(config, mission) if delivery.kind == "route" else ()
    _safe_channel(interaction.guild, channel, config, extra)
    return delivery


class MissionView(d.ui.View):
    def __init__(
        self,
        mission_id,
        config,
        service,
        *,
        kind=None,
        channel_id=None,
        message_id=None,
    ):
        super().__init__(timeout=None)
        self.mission_id = mission_id
        self.config = config
        self.service = service
        self.binding = (kind, channel_id, message_id)
        for action, suffix, label, emoji, style in BUTTON_SPECS:
            button = d.ui.Button(
                label=label,
                emoji=emoji,
                style=style,
                custom_id=_custom(mission_id, suffix),
            )
            button.callback = self._callback(action)
            self.add_item(button)

    def _callback(self, action):
        async def callback(interaction):
            await self.act(interaction, action)

        return callback

    async def act(self, i, action):
        try:
            if i.guild is None or i.guild_id != i.guild.id:
                raise Refuse("Use mission buttons inside the server.")
            mission = self.service.get(self.mission_id)
            await check_command_channels(i.guild, self.config)
            member = await _fresh_member(i)
            delivery = await _authorize_binding(
                i, mission, self.config, self.service, *self.binding
            )
            if mission.status in TERMINAL:
                raise Refuse("This mission is already closed.")
            if not can_act(action, _roles(member), self.config, mission):
                raise Refuse("Not authorized for this mission action.")
            binding = (delivery.kind, delivery.channel_id, delivery.message_id)
            if action in REPORT_MODAL_ACTIONS:
                await i.response.send_modal(
                    report_modal(
                        action,
                        self.mission_id,
                        self.config,
                        self.service,
                        binding=binding,
                    )
                )
                return
            await _ensure(i)
            change = self.service.transition(mission.id, action, member.id)
            await publish_mission(i.guild, change.mission, self.config, self.service)
            await _audit_change(i.guild, self.config, self.service, change)
            await _reply(i, f"{change.mission.id} • {change.mission.status}.")
        except Exception as error:  # noqa: BLE001 - button callbacks must not raise
            await _fail(i, error)


def mission_view(mission_id, config, service, **binding):
    return MissionView(mission_id, config, service, **binding)


def restore_views(bot, service, config):
    for mission in service.active():
        bot.add_view(MissionView(mission.id, config, service))


class ReportModal(d.ui.Modal):
    action = ""
    title_text = "Mission report"
    label_text = "Report"

    def __init__(self, mission_id, config, service, action=None, binding=None):
        super().__init__(title=self.title_text)
        self.mission_id = mission_id
        self.config = config
        self.service = service
        self.action = action or self.action
        self.binding = binding or (None, None, None)
        self.report = d.ui.TextInput(
            label=self.label_text,
            style=d.TextStyle.paragraph,
            max_length=MAX_REPORT,
            required=True,
        )
        self.add_item(self.report)

    async def on_submit(self, i):
        try:
            await _ensure(i)
            await check_command_channels(i.guild, self.config)
            mission = self.service.get(self.mission_id)
            member = await _fresh_member(i)
            await _authorize_binding(i, mission, self.config, self.service, *self.binding)
            if not can_act(self.action, _roles(member), self.config, mission):
                raise Refuse("Not authorized for this mission action.")
            change = self.service.transition(
                mission.id, self.action, member.id, self.report.value
            )
            await publish_mission(i.guild, change.mission, self.config, self.service)
            await _audit_change(i.guild, self.config, self.service, change)
            await _reply(i, f"{change.mission.id} • {change.mission.status}.")
        except Exception as error:  # noqa: BLE001 - modal callbacks must not raise
            await _fail(i, error)


class SupportModal(ReportModal):
    action = "request_support"
    title_text = "Request mission support"
    label_text = "Support report (required)"


class CompleteModal(ReportModal):
    action = "complete"
    title_text = "Complete mission"
    label_text = "Final report (required)"


class FailModal(ReportModal):
    action = "fail"
    title_text = "Fail mission"
    label_text = "Failure report (required)"


MODALS = {
    "request_support": SupportModal,
    "complete": CompleteModal,
    "fail": FailModal,
}


def report_modal(action, mission_id, config, service, binding=None):
    cls = MODALS.get(action)
    if cls is None:
        raise Refuse("Unknown report action.")
    return cls(mission_id, config, service, binding=binding)


async def handle_message(message, guild, config, service, bot_id):
    if guild is None or getattr(message, "guild", None) is None:
        return False
    channel = getattr(message, "channel", None)
    if channel is None or channel.id != config["control_channel"]:
        return False
    author = getattr(message, "author", None)
    if author is None or author.bot:
        return False
    text = getattr(message, "content", "") or ""
    mentions = {getattr(m, "id", None) for m in getattr(message, "mentions", ())}
    mentioned = bot_id in mentions or f"<@{bot_id}>" in text or f"<@!{bot_id}>" in text
    if not mentioned and not config.get("allow_plain_intake", False):
        return False
    if mentioned:
        text = re.sub(rf"^\s*<@!?{bot_id}>\s*", "", text, count=1)
    if not text.strip():
        return True
    try:
        await check_command_channels(guild, config)
        member = await guild.fetch_member(author.id)
        if member is None or member.bot:
            raise Refuse("Could not confirm your server membership.")
        if not command_member(_roles(member), config):
            raise Refuse("R-07+ command roles only.")
        fields = parse_briefing(text)
        change = await create_mission(guild, config, service, fields, member.id)
        pending = len(service.pending_deliveries(change.mission.id))
        suffix = f" Copies pending retry: {pending}." if pending else ""
        await message.reply(
            f"Created {change.mission.id}.{suffix}",
            allowed_mentions=d.AllowedMentions.none(),
            mention_author=False,
        )
    except Refuse as error:
        await message.reply(
            str(error),
            allowed_mentions=d.AllowedMentions.none(),
            mention_author=False,
        )
    except Exception:  # noqa: BLE001 - message handlers must not raise
        await message.reply(
            "Mission intake failed. Verify configuration and retry.",
            allowed_mentions=d.AllowedMentions.none(),
            mention_author=False,
        )
    return True


def register_commands(tree, scope, config):
    def command(description):
        def wrap(fn):
            return tree.command(
                name=fn.__name__, guild=scope, description=description
            )(ac.checks.cooldown(3, 60)(fn))

        return wrap

    @command("Create a private mission from a labelled twelve-field briefing")
    async def mission(i, briefing: ac.Range[str, 10, MAX_BRIEF]):
        await do_create(i, config, current(), briefing)

    @command("Show one mission, its reports and recent audit")
    async def missionstatus(i, mission_id: str):
        await do_status(i, config, current(), mission_id)

    @command("R-07+: cancel a mission with a required reason")
    async def missioncancel(
        i, mission_id: str, reason: ac.Range[str, 3, MAX_REPORT]
    ):
        await do_cancel(i, config, current(), mission_id, reason)

    @command("R-07+: reconcile pending briefing copies and audit posts")
    async def missionretry(i, mission_id: str):
        await do_retry(i, config, current(), mission_id)

    return tree


__all__ = [
    "BOT",
    "BUTTON_SPECS",
    "SERVICE",
    "CompleteModal",
    "FailModal",
    "MissionView",
    "PublishResult",
    "ReportModal",
    "SupportModal",
    "audit_event",
    "check_destinations",
    "configure",
    "create_mission",
    "current",
    "do_cancel",
    "do_create",
    "do_retry",
    "do_status",
    "handle_message",
    "mission_view",
    "publish_mission",
    "register_commands",
    "report_modal",
    "restore_views",
    "retry_mission",
    "retry_pending_audit",
    "setup",
]
