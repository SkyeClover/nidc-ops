import json
import tempfile
import unittest
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import discord as d

import missions
from errors import Refuse

ROOT = Path(__file__).resolve().parent
CONFIG = json.loads((ROOT / "missions.example.json").read_text())
ACTOR = 900000000000000001
COMMAND = CONFIG["command_roles"][0]
LEAD = CONFIG["field_lead_roles"][1]
ROUTE_ROLE = CONFIG["routes"]["Combat"]["Strike Teams"]["role"]
CONTROL = CONFIG["control_channel"]
LOG = CONFIG["log_channel"]
HQ = CONFIG["headquarters_channel"]
ROUTE_CHANNEL = CONFIG["routes"]["Combat"]["Strike Teams"]["channel"]
FIXED = datetime(2027, 1, 3, 12, 0, 0, tzinfo=UTC)


def parsed(**over):
    values = {
        "Name": "Escort the Meridian haul",
        "Division": "Combat",
        "Subdivision": "Strike Teams",
        "Type": "Escort",
        "Priority": "High",
        "Location": "Hurston • Everus Harbor",
        "Objectives": "Keep the hauler intact.",
        "Personnel": "Two fire teams.",
        "Equipment": "Four fighters.",
        "Time": "2027-01-10 19:30",
        "Payout": "40,000 aUEC",
        "Instructions": "Be early.",
    }
    values.update(over)
    return "\n".join(f"{key}: {value}" for key, value in values.items())


class Message:
    def __init__(self, channel, mid, content="", embed=None, author=None):
        self.channel = channel
        self.id = mid
        self.content = content
        self.embed = embed
        self.author = author or NS(id=999)
        self.edits = []
        self.jump_url = f"https://discord.com/channels/1/{channel.id}/{mid}"

    async def edit(self, content=None, embed=None, allowed_mentions=None, **kwargs):
        if content is not None:
            self.content = content
        if embed is not None:
            self.embed = embed.to_dict() if hasattr(embed, "to_dict") else embed
        self.edits.append(
            {
                "content": content,
                "embed": embed,
                "allowed_mentions": allowed_mentions,
                "view": kwargs.get("view", "unchanged"),
            }
        )
        return self


class Channel:
    def __init__(self, guild, cid, name="channel", private=True):
        self.guild = guild
        self.id = cid
        self.name = name
        self.private = private
        self.type = d.ChannelType.text
        self.overwrites = {}
        self.messages = {}
        self.sent = []
        self.edits = []
        self.fail_send = None
        self._next = cid * 1000

    @property
    def mention(self):
        return f"<#{self.id}>"

    def permissions_for(self, who):
        if who is self.guild.default_role:
            return NS(view_channel=not self.private, send_messages=True, read_message_history=True)
        if who is self.guild.me:
            return NS(
                view_channel=True,
                send_messages=True,
                read_message_history=True,
                embed_links=True,
                manage_messages=True,
            )
        return NS(view_channel=not self.private, send_messages=True, read_message_history=True)

    async def send(self, content=None, embed=None, allowed_mentions=None, **kwargs):
        if self.fail_send:
            raise self.fail_send
        self._next += 1
        message = Message(self, self._next, content, embed.to_dict() if hasattr(embed, "to_dict") else embed, self.guild.me)
        self.sent.append(NS(content=content, embed=embed.to_dict() if hasattr(embed, "to_dict") else embed, allowed_mentions=allowed_mentions, kwargs=kwargs, message=message))
        self.messages[message.id] = message
        return message

    async def fetch_message(self, mid):
        if mid not in self.messages:
            raise d.NotFound(NS(status=404, reason="Not Found"), "missing")
        return self.messages[mid]

    async def history(self, limit=50, oldest_first=False):
        values = list(self.messages.values())
        if not oldest_first:
            values = list(reversed(values))
        for message in values[:limit]:
            yield message


class Role:
    def __init__(self, rid, name="role", pos=0):
        self.id = rid
        self.name = name
        self.position = pos
        self.managed = False
        self.permissions = d.Permissions.none()

    def __lt__(self, other):
        return self.position < other.position


class Member:
    def __init__(self, guild, uid, role_ids=(), admin=False, bot=False):
        self.guild = guild
        self.id = uid
        self.role_ids = set(role_ids)
        self.guild_permissions = NS(administrator=admin)
        self.bot = bot
        self.dms = []

    @property
    def roles(self):
        return [self.guild.roles[r] for r in self.role_ids if r in self.guild.roles]

    @property
    def top_role(self):
        return max(self.roles or [self.guild.default_role], key=lambda r: r.position)

    @property
    def mention(self):
        return f"<@{self.id}>"

    async def send(self, content, **kwargs):
        self.dms.append(content)
        return True


class Guild:
    def __init__(self):
        self.id = 1
        self.roles = {1: Role(1, "@everyone", 0)}
        self.default_role = self.roles[1]
        for index, rid in enumerate(
            [*CONFIG["command_roles"], *CONFIG["field_lead_roles"], ROUTE_ROLE]
        ):
            self.roles.setdefault(rid, Role(rid, f"role{rid}", 10 + index))
        self.roles[999] = Role(999, "bot", 100)
        self.me = Member(self, 999, [999])
        self.members = {}
        self.channels = {}
        for cid, name in (
            (CONTROL, "operations-control"),
            (LOG, "operations-log"),
            (HQ, "headquarters"),
            (ROUTE_CHANNEL, "strike-teams"),
        ):
            self.channels[cid] = Channel(self, cid, name)

    def get_role(self, rid):
        return self.roles.get(rid)

    def get_channel(self, cid):
        return self.channels.get(cid)

    async def fetch_channel(self, cid):
        return self.channels.get(cid)

    def add_member(self, uid, role_ids=(), **kw):
        self.members[uid] = Member(self, uid, role_ids, **kw)
        return self.members[uid]

    async def fetch_member(self, uid):
        if uid not in self.members:
            self.members[uid] = Member(self, uid)
        return self.members[uid]


class Response:
    def __init__(self):
        self.owner = None
        self.done = False
        self.message = None
        self.modal = None

    def _record(self):
        if self.owner is not None:
            return self.owner.edits
        return []

    def is_done(self):
        return self.done

    async def defer(self, **kwargs):
        self.done = True

    async def send_message(self, content=None, **kwargs):
        self.done = True
        self.message = content
        self._record().append(content)

    async def send_modal(self, modal):
        self.done = True
        self.modal = modal


class Interaction:
    def __init__(self, guild, user, channel, message=None):
        self.guild = guild
        self.user = user
        self.guild_id = guild.id
        self.channel = channel
        self.channel_id = channel.id
        self.message = message
        self.response = Response()
        self.response.owner = self
        self.followup = NS(send=AsyncMock())
        self.edits = []

    async def edit_original_response(self, content=None, **kwargs):
        self.edits.append(content)


class Bot:
    def __init__(self):
        self.views = []
        self.user = NS(id=999)

    def add_view(self, view):
        self.views.append(view)


def service():
    tmp = tempfile.TemporaryDirectory()
    path = Path(tmp.name) / "missions.sqlite3"
    return tmp, missions.MissionService(path, CONFIG, clock=lambda: FIXED)


class Publish(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp, self.service = service()
        self.guild = Guild()
        self.user = self.guild.add_member(ACTOR, [COMMAND])
        self.control = self.guild.channels[CONTROL]
        self.interaction = Interaction(self.guild, self.user, self.control)
        self.fields = missions.parse_briefing(parsed())

    async def asyncTearDown(self):
        self.tmp.cleanup()

    async def test_hq_ping_audience_is_consistent_before_and_during_publish(self):
        import missions_adapters as adapter
        config = deepcopy(CONFIG)
        config.pop("audience_roles", None)
        role = Role(config["headquarters_ping"], "HQ notifications")
        self.guild.roles[role.id] = role
        self.guild.channels[HQ].overwrites = {role: d.PermissionOverwrite(view_channel=True)}
        await adapter.check_command_channels(self.guild, config)
        await missions.check_destinations(self.guild, config, "Combat", "Strike Teams")
        change = await missions.create_mission(self.guild, config, self.service, self.fields, ACTOR)
        self.assertTrue(all(row.state == "sent" for row in self.service.deliveries(change.mission.id)))

    async def test_shared_human_bot_role_is_not_implicit_audience(self):
        import missions_adapters as adapter
        shared = Role(7654321, "Verified humans and bots")
        self.guild.roles[shared.id] = shared
        self.guild.me.role_ids.add(shared.id)
        self.control.overwrites = {shared: d.PermissionOverwrite(view_channel=True)}
        with self.assertRaises(Refuse):
            adapter._safe_channel(self.guild, self.control, CONFIG)

    async def test_check_destinations_refuses_missing_public_and_wrong_type(self):
        await missions.check_destinations(self.guild, CONFIG, "Combat", "Strike Teams")
        self.guild.channels.pop(ROUTE_CHANNEL)
        with self.assertRaises(Refuse):
            await missions.check_destinations(self.guild, CONFIG, "Combat", "Strike Teams")
        self.guild.channels[ROUTE_CHANNEL] = Channel(self.guild, ROUTE_CHANNEL, "route")
        self.guild.channels[ROUTE_CHANNEL].private = False
        with self.assertRaises(Refuse):
            await missions.check_destinations(self.guild, CONFIG, "Combat", "Strike Teams")
        self.guild.channels[ROUTE_CHANNEL].private = True
        self.guild.channels[ROUTE_CHANNEL].type = d.ChannelType.voice
        with self.assertRaises(Refuse):
            await missions.check_destinations(self.guild, CONFIG, "Combat", "Strike Teams")

    async def test_create_posts_control_hq_route_once_with_allowlisted_ping(self):
        change = await missions.create_mission(
            self.guild, CONFIG, self.service, self.fields, ACTOR
        )
        self.assertEqual(change.mission.id, "NIDC-OPS-0001")
        for cid in (CONTROL, HQ, ROUTE_CHANNEL):
            self.assertEqual(len(self.guild.channels[cid].sent), 1)
        route = self.guild.channels[ROUTE_CHANNEL].sent[0]
        self.assertIn(f"<@&{ROUTE_ROLE}>", route.content)
        ids = [r.id for r in route.allowed_mentions.roles]
        self.assertEqual(ids, [ROUTE_ROLE])
        self.assertFalse(route.allowed_mentions.everyone)
        self.assertFalse(route.allowed_mentions.users)
        self.assertIn("NIDC-OPS-0001", route.content)
        self.assertEqual(route.embed["title"], "NIDC-OPS-0001 • Escort the Meridian haul")
        self.assertEqual(
            [b.custom_id for b in route.kwargs["view"].children][:2],
            [
                "nidc:mission:NIDC-OPS-0001:acknowledge",
                "nidc:mission:NIDC-OPS-0001:accept",
            ],
        )
        deliveries = self.service.deliveries(change.mission.id)
        self.assertEqual({d.kind for d in deliveries}, {"control", "headquarters", "route"})
        self.assertTrue(all(d.state == "sent" and d.message_id for d in deliveries))

    async def test_update_edits_every_copy_without_new_posts(self):
        change = await missions.create_mission(
            self.guild, CONFIG, self.service, self.fields, ACTOR
        )
        self.service.transition(change.mission.id, "acknowledge", ACTOR)
        mission = self.service.get(change.mission.id)
        result = await missions.publish_mission(self.guild, mission, CONFIG, self.service)
        self.assertFalse(result.failed)
        for cid in (CONTROL, HQ, ROUTE_CHANNEL):
            channel = self.guild.channels[cid]
            self.assertEqual(len(channel.sent), 1)
            self.assertIn("Assigned", channel.messages[next(iter(channel.messages))].embed["description"])

    async def test_create_registers_persistent_view_for_new_mission(self):
        bot = Bot()
        missions.setup(bot, CONFIG, path=self.service.path)
        await missions.create_mission(
            self.guild, CONFIG, self.service, self.fields, ACTOR
        )
        self.assertEqual(len(bot.views), 1)
        self.assertTrue(bot.views[0].is_persistent())

    async def test_multi_route_posts_each_distinct_channel_and_updates_all(self):
        self.guild.channels[632] = Channel(self.guild, 632, "search-rescue")
        fields = missions.parse_briefing(
            parsed(
                Division="Combat, Medical",
                Subdivision="Combat/Strike Teams; Medical/Search and Rescue",
            )
        )
        change = await missions.create_mission(
            self.guild, CONFIG, self.service, fields, ACTOR
        )
        self.assertEqual(len(self.guild.channels[ROUTE_CHANNEL].sent), 1)
        self.assertEqual(len(self.guild.channels[632].sent), 1)
        combat = self.guild.channels[ROUTE_CHANNEL].sent[0]
        medical = self.guild.channels[632].sent[0]
        self.assertIn(f"<@&{ROUTE_ROLE}>", combat.content)
        self.assertIn(f"<@&{CONFIG['routes']['Medical']['Search and Rescue']['role']}>", medical.content)
        self.assertEqual(
            [r.id for r in combat.allowed_mentions.roles], [ROUTE_ROLE]
        )
        self.assertEqual(
            [r.id for r in medical.allowed_mentions.roles],
            [CONFIG["routes"]["Medical"]["Search and Rescue"]["role"]],
        )
        self.service.transition(change.mission.id, "acknowledge", ACTOR)
        await missions.publish_mission(
            self.guild, self.service.get(change.mission.id), CONFIG, self.service
        )
        self.assertEqual(len(self.guild.channels[ROUTE_CHANNEL].sent), 1)
        self.assertEqual(len(self.guild.channels[632].sent), 1)
        for cid in (ROUTE_CHANNEL, 632):
            message = next(iter(self.guild.channels[cid].messages.values()))
            self.assertIn("Assigned", message.embed["description"])

    async def test_shared_route_channel_is_sent_once_and_pings_all_roles(self):
        cfg = deepcopy(CONFIG)
        cfg["routes"]["Combat"]["Armored Teams"]["channel"] = ROUTE_CHANNEL
        fields = missions.parse_briefing(
            parsed(Division="Combat", Subdivision="Strike Teams; Armored Teams")
        )
        change = await missions.create_mission(
            self.guild, cfg, self.service, fields, ACTOR
        )
        channel = self.guild.channels[ROUTE_CHANNEL]
        self.assertEqual(len(channel.sent), 1)
        pings = [role.id for role in channel.sent[0].allowed_mentions.roles]
        self.assertEqual(
            pings,
            [
                cfg["routes"]["Combat"]["Strike Teams"]["role"],
                cfg["routes"]["Combat"]["Armored Teams"]["role"],
            ],
        )
        self.assertEqual(len(change.mission.routes), 2)
        route_rows = [
            row
            for row in self.service.deliveries(change.mission.id)
            if row.kind == "route"
        ]
        self.assertEqual(len(route_rows), 1)

    async def test_audience_roles_reject_unrelated_overwrites(self):
        unrelated = Role(777, "unrelated")
        self.guild.roles[777] = unrelated
        self.guild.channels[ROUTE_CHANNEL].overwrites = {
            unrelated: NS(view_channel=True)
        }
        with self.assertRaises(Refuse):
            await missions.check_destinations(
                self.guild, CONFIG, "Combat", "Strike Teams"
            )
        allowed = dict(CONFIG, audience_roles={str(ROUTE_CHANNEL): [777]})
        await missions.check_destinations(
            self.guild, allowed, "Combat", "Strike Teams"
        )
        outsider = self.guild.add_member(700000000000000010, [])
        self.guild.channels[ROUTE_CHANNEL].overwrites = {
            unrelated: NS(view_channel=False),
            outsider: NS(view_channel=True),
        }
        with self.assertRaises(Refuse):
            await missions.check_destinations(
                self.guild, CONFIG, "Combat", "Strike Teams"
            )
        insider = self.guild.add_member(700000000000000011, [ROUTE_ROLE])
        self.guild.channels[ROUTE_CHANNEL].overwrites = {
            insider: NS(view_channel=True)
        }
        await missions.check_destinations(
            self.guild, CONFIG, "Combat", "Strike Teams"
        )

    async def test_command_channels_are_rechecked_for_unrelated_roles(self):
        unrelated = Role(778, "unrelated")
        self.guild.roles[778] = unrelated
        self.guild.channels[LOG].overwrites = {unrelated: NS(view_channel=True)}
        with self.assertRaises(Refuse):
            await missions.check_command_channels(self.guild, CONFIG)

    async def test_partial_failure_keeps_mission_and_retry_only_resends_failed(self):
        self.guild.channels[ROUTE_CHANNEL].fail_send = RuntimeError("boom")
        change = await missions.create_mission(
            self.guild, CONFIG, self.service, self.fields, ACTOR
        )
        self.assertEqual(change.mission.status, missions.STATUS_PENDING)
        self.assertEqual(len(self.guild.channels[CONTROL].sent), 1)
        self.assertEqual(len(self.guild.channels[HQ].sent), 1)
        self.assertEqual(len(self.guild.channels[ROUTE_CHANNEL].sent), 0)
        failed = [d for d in self.service.deliveries(change.mission.id) if d.state == "failed"]
        self.assertEqual([d.kind for d in failed], ["route"])
        self.guild.channels[ROUTE_CHANNEL].fail_send = None
        result = await missions.retry_mission(self.guild, CONFIG, self.service, change.mission.id)
        self.assertEqual(result.failed, 0)
        self.assertEqual(len(self.guild.channels[ROUTE_CHANNEL].sent), 1)
        self.assertEqual(len(self.guild.channels[CONTROL].sent), 1)
        self.assertEqual(len(self.guild.channels[HQ].sent), 1)

    async def test_pending_row_recovers_existing_marker_instead_of_duplicating(self):
        change = await missions.create_mission(
            self.guild, CONFIG, self.service, self.fields, ACTOR
        )
        channel = self.guild.channels[CONTROL]
        message = channel.sent[0].message
        decoy = Message(
            channel,
            990001,
            f"Created {change.mission.id}.",
            author=self.guild.me,
        )
        channel.messages[decoy.id] = decoy
        self.service.ensure_delivery(change.mission.id, "control", CONTROL)
        with self.service._write() as conn:
            conn.execute(
                "UPDATE deliveries SET message_id = NULL, state = 'pending' WHERE mission_id = ?",
                (change.mission.id,),
            )
        result = await missions.publish_mission(
            self.guild, self.service.get(change.mission.id), CONFIG, self.service
        )
        self.assertFalse(result.failed)
        self.assertEqual(len(channel.sent), 1)
        self.assertEqual(self.service.delivery(change.mission.id, "control", CONTROL).message_id, message.id)

    async def test_audit_posts_actor_time_and_retries_pending(self):
        change = await missions.create_mission(
            self.guild, CONFIG, self.service, self.fields, ACTOR
        )
        event = self.service.events(change.mission.id)[0]
        self.assertEqual(len(self.guild.channels[LOG].sent), 1)
        body = self.guild.channels[LOG].sent[0].content
        self.assertIn(change.mission.id, body)
        self.assertIn(str(ACTOR), body)
        self.assertIn("Created", body)
        self.assertIn(FIXED.isoformat(timespec="seconds"), body)
        self.service.ensure_audit(event.id, LOG)
        with self.service._write() as conn:
            conn.execute(
                "UPDATE audit_deliveries SET state = 'failed' WHERE event_id = ? AND channel_id = ?",
                (event.id, LOG),
            )
        result = await missions.retry_mission(self.guild, CONFIG, self.service, change.mission.id)
        self.assertEqual(result.failed, 0)
        self.assertEqual(len(self.guild.channels[LOG].sent), 1)
        row = self.service.audit_row(event.id, LOG)
        self.assertEqual(row["state"], "sent")
        self.assertEqual(row["message_id"], self.guild.channels[LOG].sent[0].message.id)

    async def test_audit_channel_change_does_not_duplicate_sent_event(self):
        change = await missions.create_mission(
            self.guild, CONFIG, self.service, self.fields, ACTOR
        )
        event = self.service.events(change.mission.id)[0]
        new_log = Channel(self.guild, 999, "new-log")
        self.guild.channels[999] = new_log
        cfg = dict(CONFIG, log_channel=999)
        self.assertTrue(await missions.audit_event(self.guild, cfg, self.service, event.id))
        self.assertEqual(new_log.sent, [])
        self.assertEqual(self.service.audit_row(event.id, LOG)["state"], "sent")


class Buttons(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp, self.service = service()
        self.guild = Guild()
        self.actor = self.guild.add_member(ACTOR, [COMMAND])
        self.person = self.guild.add_member(700000000000000001, [ROUTE_ROLE])
        self.lead = self.guild.add_member(700000000000000002, [LEAD, ROUTE_ROLE])
        self.control = self.guild.channels[CONTROL]
        self.change = await missions.create_mission(
            self.guild,
            CONFIG,
            self.service,
            missions.parse_briefing(parsed()),
            ACTOR,
        )
        self.mission = self.change.mission

    async def asyncTearDown(self):
        self.tmp.cleanup()

    def button(self, action):
        view = missions.mission_view(self.mission.id, CONFIG, self.service)
        return next(b for b in view.children if b.custom_id.endswith(":" + action))

    async def click(self, action, member, channel=None, message=None, view=None):
        if message is None:
            message = next(iter(self.control.messages.values()), None)
        interaction = Interaction(
            self.guild, member, channel or self.control, message=message
        )
        target = view or self.button(action)
        await target.callback(interaction)
        return interaction

    async def test_button_binding_matches_delivery_message_and_channel(self):
        delivery = self.service.delivery(self.mission.id, "control", CONTROL)
        message = self.guild.channels[CONTROL].messages[delivery.message_id]
        view = missions.mission_view(
            self.mission.id,
            CONFIG,
            self.service,
            kind="control",
            channel_id=CONTROL,
            message_id=delivery.message_id,
        )
        button = next(b for b in view.children if b.custom_id.endswith(":acknowledge"))
        bad_channel = await self.click(
            "acknowledge",
            self.person,
            channel=self.guild.channels[ROUTE_CHANNEL],
            message=message,
            view=button,
        )
        self.assertIn("binding", bad_channel.edits[-1].lower())
        bad_message = Interaction(
            self.guild,
            self.person,
            self.control,
            message=NS(id=delivery.message_id + 999, author=self.guild.me),
        )
        await button.callback(bad_message)
        self.assertIn("binding", bad_message.edits[-1].lower())
        good = await self.click(
            "acknowledge",
            self.person,
            message=message,
            view=button,
        )
        self.assertEqual(self.service.get(self.mission.id).status, missions.STATUS_ASSIGNED)
        self.assertIn(missions.STATUS_ASSIGNED, good.edits[-1])

    async def test_modal_binding_rechecks_channel_message(self):
        self.service.transition(self.mission.id, "acknowledge", ACTOR)
        self.service.transition(self.mission.id, "accept", ACTOR)
        self.service.transition(self.mission.id, "begin", ACTOR)
        click = await self.click("complete", self.lead)
        modal = click.response.modal
        route_message = next(
            iter(self.guild.channels[ROUTE_CHANNEL].messages.values())
        )
        submit = Interaction(
            self.guild,
            self.lead,
            self.guild.channels[ROUTE_CHANNEL],
            message=route_message,
        )
        modal.report._value = "Should not apply."
        await modal.on_submit(submit)
        self.assertEqual(
            self.service.get(self.mission.id).status, missions.STATUS_IN_PROGRESS
        )
        self.assertIn("binding", submit.edits[-1].lower())

    async def test_terminal_transition_removes_buttons_and_restart_skips(self):
        self.service.transition(self.mission.id, "acknowledge", ACTOR)
        self.service.transition(self.mission.id, "accept", ACTOR)
        self.service.transition(self.mission.id, "begin", ACTOR)
        change = self.service.transition(
            self.mission.id, "complete", self.lead.id, "Done."
        )
        await missions.publish_mission(
            self.guild, change.mission, CONFIG, self.service
        )
        for cid in (CONTROL, HQ, ROUTE_CHANNEL):
            message = next(iter(self.guild.channels[cid].messages.values()))
            self.assertIsNone(message.edits[-1]["view"])
        bot = Bot()
        missions.restore_views(bot, self.service, CONFIG)
        self.assertEqual(bot.views, [])
        closed = await self.click("acknowledge", self.person)
        self.assertIn("closed", closed.edits[-1].lower())

    async def test_custom_ids_are_stable_and_restart_safe(self):
        view = missions.mission_view("NIDC-OPS-0001", CONFIG, self.service)
        self.assertIsNone(view.timeout)
        self.assertEqual(
            [b.custom_id for b in view.children],
            [
                "nidc:mission:NIDC-OPS-0001:acknowledge",
                "nidc:mission:NIDC-OPS-0001:accept",
                "nidc:mission:NIDC-OPS-0001:begin",
                "nidc:mission:NIDC-OPS-0001:support",
                "nidc:mission:NIDC-OPS-0001:complete",
                "nidc:mission:NIDC-OPS-0001:fail",
            ],
        )
        bot = Bot()
        restarted = missions.MissionService(self.service.path, CONFIG)
        missions.restore_views(bot, restarted, CONFIG)
        self.assertEqual(len(bot.views), 1)
        self.assertTrue(bot.views[0].is_persistent())
        restarted.transition(self.mission.id, "cancel", ACTOR, "withdrawn")
        after = Bot()
        missions.restore_views(after, restarted, CONFIG)
        self.assertEqual(len(after.views), 0)

    async def test_ack_and_accept_require_fresh_route_role(self):
        interaction = await self.click("acknowledge", self.person)
        self.assertEqual(self.service.get(self.mission.id).status, missions.STATUS_ASSIGNED)
        self.person.role_ids.remove(ROUTE_ROLE)
        interaction = await self.click("accept", self.person)
        self.assertIn("Not authorized", interaction.edits[-1])
        self.assertEqual(self.service.get(self.mission.id).status, missions.STATUS_ASSIGNED)
        interaction = await self.click("accept", self.lead)
        self.assertEqual(self.service.get(self.mission.id).status, missions.STATUS_ACCEPTED)

    async def test_begin_and_finish_require_field_lead_or_command(self):
        self.service.transition(self.mission.id, "acknowledge", ACTOR)
        self.service.transition(self.mission.id, "accept", ACTOR)
        interaction = await self.click("begin", self.person)
        self.assertIn("Not authorized", interaction.edits[-1])
        await self.click("begin", self.lead)
        self.assertEqual(self.service.get(self.mission.id).status, missions.STATUS_IN_PROGRESS)

        interaction = await self.click("complete", self.person)
        self.assertIn("Not authorized", interaction.edits[-1])
        interaction = await self.click("complete", self.lead)
        self.assertIsInstance(interaction.response.modal, missions.CompleteModal)
        modal = interaction.response.modal
        submit = Interaction(
            self.guild,
            self.lead,
            self.control,
            message=next(iter(self.control.messages.values())),
        )

        modal.report._value = "Objective secured."
        await modal.on_submit(submit)
        self.assertEqual(self.service.get(self.mission.id).status, missions.STATUS_COMPLETED)
        self.assertIn("Objective secured.", self.service.get(self.mission.id).last_report)

    async def test_support_and_fail_use_required_report_modal(self):
        self.service.transition(self.mission.id, "acknowledge", ACTOR)
        self.service.transition(self.mission.id, "accept", ACTOR)
        self.service.transition(self.mission.id, "begin", ACTOR)
        interaction = await self.click("support", self.person)
        self.assertIsInstance(interaction.response.modal, missions.SupportModal)
        submit = Interaction(
            self.guild,
            self.person,
            self.control,
            message=next(iter(self.control.messages.values())),
        )
        interaction.response.modal.report._value = "Need medical."
        await interaction.response.modal.on_submit(submit)
        self.assertEqual(self.service.get(self.mission.id).status, missions.STATUS_SUPPORT)
        interaction = await self.click("fail", self.lead)
        self.assertIsInstance(interaction.response.modal, missions.FailModal)
        submit = Interaction(
            self.guild,
            self.lead,
            self.control,
            message=next(iter(self.control.messages.values())),
        )

        interaction.response.modal.report._value = "Ambushed."
        await interaction.response.modal.on_submit(submit)
        self.assertEqual(self.service.get(self.mission.id).status, missions.STATUS_FAILED)

    async def test_modal_submit_without_message_uses_server_binding(self):
        self.service.transition(self.mission.id, "accept", ACTOR)
        self.service.transition(self.mission.id, "begin", ACTOR)
        click = await self.click("complete", self.lead)
        modal = click.response.modal
        modal.report._value = "Objective secured without a message payload."
        submit = Interaction(self.guild, self.lead, self.control, message=None)
        await modal.on_submit(submit)
        self.assertEqual(self.service.get(self.mission.id).status, missions.STATUS_COMPLETED)

    async def test_modal_without_message_rejects_unrecorded_binding(self):
        self.service.transition(self.mission.id, "accept", ACTOR)
        self.service.transition(self.mission.id, "begin", ACTOR)
        click = await self.click("complete", self.lead)
        modal = click.response.modal
        modal.binding = ("control", CONTROL, 123456789)
        modal.report._value = "Must refuse an unrecorded binding."
        await modal.on_submit(Interaction(self.guild, self.lead, self.control))
        self.assertEqual(self.service.get(self.mission.id).status, missions.STATUS_IN_PROGRESS)

    async def test_empty_report_is_refused(self):
        self.service.transition(self.mission.id, "acknowledge", ACTOR)
        self.service.transition(self.mission.id, "accept", ACTOR)
        self.service.transition(self.mission.id, "begin", ACTOR)
        interaction = await self.click("complete", self.lead)
        submit = Interaction(
            self.guild,
            self.lead,
            self.control,
            message=next(iter(self.control.messages.values())),
        )

        interaction.response.modal.report._value = "  "
        await interaction.response.modal.on_submit(submit)
        self.assertIn("report is required", submit.edits[-1].lower())
        self.assertEqual(self.service.get(self.mission.id).status, missions.STATUS_IN_PROGRESS)


class Commands(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp, self.service = service()
        self.guild = Guild()
        self.command = self.guild.add_member(ACTOR, [COMMAND])
        self.junior = self.guild.add_member(700000000000000003, [CONFIG["command_roles"][0] - 1])
        self.control = self.guild.channels[CONTROL]

    async def asyncTearDown(self):
        self.tmp.cleanup()

    async def test_create_requires_control_channel_and_command(self):
        wrong = self.guild.channels[ROUTE_CHANNEL]
        interaction = Interaction(self.guild, self.command, wrong)
        await missions.do_create(interaction, CONFIG, self.service, parsed())
        self.assertIn("control channel", interaction.edits[-1].lower())
        interaction = Interaction(self.guild, self.junior, self.control)
        await missions.do_create(interaction, CONFIG, self.service, parsed())
        self.assertIn("R-07", interaction.edits[-1])
        self.assertEqual(self.service.active(), [])

    async def test_create_status_cancel_and_retry(self):
        interaction = Interaction(self.guild, self.command, self.control)
        await missions.do_create(interaction, CONFIG, self.service, parsed())
        self.assertIn("NIDC-OPS-0001", interaction.edits[-1])
        mission = self.service.get("NIDC-OPS-0001")
        status = Interaction(self.guild, self.command, self.control)
        await missions.do_status(status, CONFIG, self.service, mission.id)
        self.assertIn(missions.STATUS_PENDING, status.edits[-1])
        cancel = Interaction(self.guild, self.command, self.control)
        await missions.do_cancel(cancel, CONFIG, self.service, mission.id, "Command withdrew.")
        self.assertEqual(self.service.get(mission.id).status, missions.STATUS_CANCELLED)
        self.assertIn("Cancelled", self.guild.channels[CONTROL].messages[next(iter(self.guild.channels[CONTROL].messages))].embed["description"])
        retry = Interaction(self.guild, self.command, self.control)
        await missions.do_retry(retry, CONFIG, self.service, mission.id)
        self.assertIn("reconciled", retry.edits[-1].lower())

    async def test_cancel_requires_command_and_control_channel(self):
        mission = self.service.create(missions.parse_briefing(parsed()), ACTOR).mission
        interaction = Interaction(self.guild, self.guild.add_member(700000000000000004, [ROUTE_ROLE]), self.control)
        await missions.do_cancel(interaction, CONFIG, self.service, mission.id, "No.")
        self.assertIn("R-07", interaction.edits[-1])
        interaction = Interaction(self.guild, self.command, self.guild.channels[ROUTE_CHANNEL])
        await missions.do_cancel(interaction, CONFIG, self.service, mission.id, "No.")
        self.assertIn("control channel", interaction.edits[-1].lower())

    async def test_register_only_adds_four_commands(self):
        class Tree:
            def __init__(self):
                self.names = []

            def command(self, **kwargs):
                def wrap(fn):
                    self.names.append(kwargs.get("name") or fn.__name__)
                    return fn

                return wrap

        tree = Tree()
        missions.register_commands(tree, object(), CONFIG)
        self.assertEqual(
            sorted(tree.names),
            ["mission", "missioncancel", "missionretry", "missionstatus"],
        )


class MessageIntake(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp, self.service = service()
        self.guild = Guild()
        self.author = self.guild.add_member(ACTOR, [COMMAND])
        self.control = self.guild.channels[CONTROL]

    async def asyncTearDown(self):
        self.tmp.cleanup()

    def message(self, content, channel=None, mentions_bot=True, author=None):
        text = content
        if mentions_bot:
            text = f"<@999> {text}"
        return NS(
            guild=self.guild,
            channel=channel or self.control,
            content=text,
            author=author or self.author,
            mentions=[NS(id=999)] if mentions_bot else [],
            reply=AsyncMock(),
        )

    async def test_mention_intake_creates_in_control_channel(self):
        message = self.message(parsed())
        result = await missions.handle_message(message, self.guild, CONFIG, self.service, 999)
        self.assertTrue(result)
        self.assertEqual(len(self.service.active()), 1)
        self.assertIn("NIDC-OPS-0001", message.reply.await_args.args[0])
        self.assertIn("NIDC-OPS-0001", self.guild.channels[ROUTE_CHANNEL].sent[0].content)

    async def test_plain_message_ignored_unless_explicitly_enabled(self):
        message = self.message(parsed(), mentions_bot=False)
        result = await missions.handle_message(message, self.guild, CONFIG, self.service, 999)
        self.assertFalse(result)
        self.assertEqual(self.service.active(), [])
        enabled = dict(CONFIG, allow_plain_intake=True)
        message = self.message(parsed(), mentions_bot=False)
        self.assertTrue(await missions.handle_message(message, self.guild, enabled, self.service, 999))

    async def test_wrong_channel_bot_author_and_dm_are_ignored(self):
        self.assertFalse(
            await missions.handle_message(
                self.message(parsed(), channel=self.guild.channels[ROUTE_CHANNEL]),
                self.guild,
                CONFIG,
                self.service,
                999,
            )
        )
        bot = self.guild.add_member(700000000000000005, [COMMAND], bot=True)
        self.assertFalse(
            await missions.handle_message(
                self.message(parsed(), author=bot), self.guild, CONFIG, self.service, 999
            )
        )
        dm = self.message(parsed())
        dm.guild = None
        self.assertFalse(await missions.handle_message(dm, self.guild, CONFIG, self.service, 999))

    async def test_mention_intake_requires_command_role(self):
        outsider = self.guild.add_member(700000000000000009, [])
        event = type(
            "M",
            (),
            {
                "guild": self.guild,
                "channel": self.control,
                "content": f"<@999> {parsed()}",
                "author": outsider,
                "mentions": [NS(id=999)],
                "reply": AsyncMock(),
            },
        )()
        self.assertTrue(
            await missions.handle_message(event, self.guild, CONFIG, self.service, 999)
        )
        self.assertEqual(self.service.active(), [])
        self.assertIn("R-07", event.reply.await_args.args[0])

    async def test_mentions_in_briefing_are_suppressed(self):
        message = self.message(parsed(Objectives="@everyone and <@123456789012345678>"))
        await missions.handle_message(message, self.guild, CONFIG, self.service, 999)
        sent = self.guild.channels[CONTROL].sent[0]
        self.assertNotIn("@everyone", str(sent.embed))
        self.assertFalse(sent.allowed_mentions.everyone)


if __name__ == "__main__":
    unittest.main()
