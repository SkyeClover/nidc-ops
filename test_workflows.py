import unittest
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord as d

import ops

OWNER = 500000000000000001
STAFF = 700000000000000007
OTHER = 800000000000000008

def ts(offset=3600):
    return (datetime.now(UTC) + timedelta(seconds=offset)).strftime("%Y-%m-%d %H:%M")


def msg(text="hello", uid=OWNER, attachments=(), when=None):
    return NS(
        content=text,
        created_at=when or datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC),
        author=NS(id=uid, display_name=f"user{uid}"),
        attachments=[NS(url=u) for u in attachments],
    )


class Role:
    def __init__(self, rid, name="role", pos=0, perms=None, managed=False):
        self.id = rid
        self.name = name
        self.position = pos
        self.permissions = perms if perms is not None else d.Permissions.none()
        self.managed = managed

    def __lt__(self, other):
        return self.position < other.position


class Member:
    def __init__(self, guild, uid, role_ids=(), admin=False, bot=False, dm_error=None):
        self.guild = guild
        self.id = uid
        self.role_ids = set(role_ids)
        self.guild_permissions = NS(administrator=admin)
        self.bot = bot
        self.dm_error = dm_error
        self.dms = []
        self.role_log = []

    @property
    def roles(self):
        return [self.guild.roles[r] for r in self.role_ids if r in self.guild.roles]

    @property
    def top_role(self):
        return max(self.roles or [self.guild.default_role], key=lambda r: r.position)

    @property
    def mention(self):
        return f"<@{self.id}>"

    @property
    def display_name(self):
        return f"user{self.id}"

    async def add_roles(self, *roles, reason=None):
        self.role_ids.update(r.id for r in roles)
        self.role_log.append(("add", [r.id for r in roles]))

    async def remove_roles(self, *roles, reason=None):
        self.role_ids.difference_update(r.id for r in roles)
        self.role_log.append(("remove", [r.id for r in roles]))

    async def send(self, content, **kwargs):
        if self.dm_error:
            raise self.dm_error
        self.dms.append(content)
        return True


class Channel:
    def __init__(self, guild, cid=10, name="apply-1", topic="", overwrites=None):
        self.guild = guild
        self.id = cid
        self.name = name
        self.topic = topic
        self.overwrites = list(overwrites or [])
        self.sent = []
        self.edits = []
        self.messages = []
        self.private = False

    @property
    def mention(self):
        return f"<#{self.id}>"

    def permissions_for(self, who):
        return NS(
            view_channel=not self.private,
            send_messages=True,
            read_message_history=True,
            use_application_commands=True,
        )

    async def send(self, content=None, **kwargs):
        self.sent.append(NS(content=content, kwargs=kwargs))
        return NS(id=self.id + 1, jump_url=f"https://discord.com/channels/1/{self.id}/1")

    async def edit(self, **kwargs):
        self.edits.append(kwargs)
        for key in ("topic", "name"):
            if key in kwargs:
                setattr(self, key, kwargs[key])
        if "overwrites" in kwargs:
            self.overwrites = list(kwargs["overwrites"])
        return self

    async def history(self, limit=100, oldest_first=True):
        for m in self.messages[:limit]:
            yield m


class Guild:
    def __init__(self):
        self.id = ops.G
        self.roles = {1: Role(1, "@everyone", 0)}
        self.default_role = self.roles[1]
        for n, rid in enumerate(ops.CONFIG["ranks"], 1):
            self.roles[rid] = Role(rid, f"R-{n:02d}", 10 + n)
        self.roles[ops.LOA] = Role(ops.LOA, "LOA", 5)
        for rid in ops.PINGS.values():
            self.roles[rid] = Role(rid, "ping", 5)
        for rid, name in ops.CERT.items():
            self.roles[rid] = Role(rid, name, 50 + rid % 20)
        if ops.RECRUIT is not None:
            self.roles[ops.RECRUIT] = Role(ops.RECRUIT, "Recruit", 6)
        self.roles[999] = Role(999, "bot", 100)
        self.members = {}
        self.me = Member(self, 999, [999])
        self.channels = {}
        self.log = Channel(self, ops.LOG, "log")
        self.log.private = True
        self.channels[ops.LOG] = self.log

    def get_role(self, rid):
        return self.roles.get(rid)

    def get_channel(self, cid):
        return self.channels.get(cid) if cid != ops.LOG else self.log

    def add_member(self, uid, role_ids=(), **kw):
        m = Member(self, uid, role_ids, **kw)
        self.members[uid] = m
        return m

    async def fetch_member(self, uid):
        if uid not in self.members:
            self.members[uid] = Member(self, uid)
        return self.members[uid]

    def add_channel(self, channel):
        self.channels[channel.id] = channel
        return channel

    async def fetch_channel(self, cid):
        return self.channels.get(cid)


class Response:
    def __init__(self):
        self.done = False
        self.defer_kwargs = None
        self.modal = None
        self.message = None

    def is_done(self):
        return self.done

    async def defer(self, **kwargs):
        self.done = True
        self.defer_kwargs = kwargs

    async def send_message(self, content=None, **kwargs):
        self.done = True
        self.message = content

    async def send_modal(self, modal):
        self.done = True
        self.modal = modal


class Followup:
    def __init__(self):
        self.sent = []

    async def send(self, **kwargs):
        self.sent.append(kwargs)


class Interaction:
    def __init__(self, guild, user, channel):
        self.guild = guild
        self.user = user
        self.guild_id = guild.id
        self.channel = channel
        self.channel_id = channel.id
        self.response = Response()
        self.followup = Followup()
        self.edits = []

    async def edit_original_response(self, content=None, **kwargs):
        self.edits.append(content)


def setup(topic, name="apply-1", owner=OWNER, extra_overwrites=None):
    g = Guild()
    owner_member = g.add_member(owner)
    user = g.add_member(STAFF, [ops.R[7]])
    ch = g.add_channel(
        Channel(
            g,
            10,
            name,
            topic,
            overwrites=[owner_member, g.me, *(extra_overwrites or [])],
        )
    )
    return g, ch, Interaction(g, user, ch), owner_member


class Topics(unittest.TestCase):
    def test_round_trip_and_compatibility(self):
        self.assertEqual(
            ops.parse_topic(f"nidc:apply:{OWNER}"),
            ops.Ticket("apply", OWNER, None, None, None, False),
        )
        claimed = ops.topic_for(ops.parse_topic(f"nidc:apply:{OWNER}"), claim=STAFF)
        self.assertEqual(claimed, f"nidc:apply:{OWNER}:claim:{STAFF}")
        decided = ops.topic_for(
            ops.parse_topic(claimed), decision="accept", schedule=1700000000
        )
        self.assertEqual(
            ops.parse_topic(decided),
            ops.Ticket("apply", OWNER, STAFF, "accept", 1700000000, False),
        )
        closed = "closed:" + decided
        self.assertEqual(ops.parse_topic(closed).closed, True)
        self.assertEqual(ops.parse_topic(closed).claim, STAFF)

    def test_rejects_malformed(self):
        for topic in [
            None,
            "",
            "nidc:admin:500",
            "nidc:apply:5000",
            f"nidc:apply:{OWNER}:claim",
            f"nidc:apply:{OWNER}:claim:{STAFF}:junk",
            f"nidc:apply:{OWNER}:decision:maybe",
            f"nidc:apply:{OWNER}:nope:1",
            f"nidc:report:{OWNER}:claim:{STAFF}:claim:{STAFF}",
        ]:
            self.assertIsNone(ops.parse_topic(topic), topic)

    def test_duplicate_only_open_same_kind_owner(self):
        channels = [
            NS(topic=f"nidc:apply:{OWNER}"),
            NS(topic=f"closed:nidc:apply:{OWNER}"),
            NS(topic=f"nidc:report:{OWNER}"),
        ]
        self.assertEqual(len(ops.open_tickets(channels, "apply", OWNER)), 1)
        self.assertEqual(ops.open_tickets(channels, "contract", OWNER), [])
        claimed = NS(topic=f"nidc:apply:{OWNER}:claim:{STAFF}")
        self.assertEqual(len(ops.open_tickets([claimed], "apply", OWNER)), 1)


class Claims(unittest.IsolatedAsyncioTestCase):
    async def test_claim_release(self):
        g, ch, i, _ = setup(f"nidc:apply:{OWNER}")
        await ops.do_claim(i)
        self.assertEqual(ops.parse_topic(ch.topic).claim, i.user.id)
        self.assertEqual(i.edits[-1], "Claimed. Topic updated.")

        other = g.add_member(OTHER, [ops.R[8]])
        i2 = Interaction(g, other, ch)
        with self.assertRaises(ops.Refuse):
            await ops.do_claim(i2)

        with self.assertRaises(ops.Refuse):
            await ops.do_release(i2)
        await ops.do_release(i)
        self.assertIsNone(ops.parse_topic(ch.topic).claim)

    async def test_claim_refusals(self):
        g, ch, i, owner = setup(f"nidc:apply:{OWNER}")
        junior = g.add_member(OTHER, [ops.R[6]])
        with self.assertRaises(ops.Refuse):
            await ops.do_claim(Interaction(g, junior, ch))
        owner_i = Interaction(g, owner, ch)
        with self.assertRaises(ops.Refuse):
            await ops.do_claim(owner_i)
        ch.topic = "closed:" + ch.topic
        with self.assertRaises(ops.Refuse):
            await ops.do_claim(i)

    async def test_admin_release_and_idempotent_claim(self):
        g, ch, i, _ = setup(f"nidc:contract:{OWNER}", name="contract-1")
        await ops.do_claim(i)
        await ops.do_claim(i)
        self.assertIn("already", i.edits[-1].lower())
        admin = g.add_member(OTHER, admin=True)
        await ops.do_release(Interaction(g, admin, ch))
        self.assertIsNone(ops.parse_topic(ch.topic).claim)
        with self.assertRaises(ops.Refuse):
            await ops.do_release(Interaction(g, admin, ch))


class Decisions(unittest.IsolatedAsyncioTestCase):
    async def test_accept_grants_recruit_and_persists(self):
        g, ch, i, owner = setup(f"nidc:apply:{OWNER}")
        await ops.do_decide(i, "accept")
        self.assertIn(ops.RECRUIT, g.members[OWNER].role_ids)
        self.assertEqual(ops.parse_topic(ch.topic).decision, "accept")
        self.assertEqual(len(owner.dms), 1)
        self.assertNotIn("Recruit", owner.dms[0])
        with self.assertRaises(ops.Refuse):
            await ops.do_decide(i, "decline")

    async def test_refusals(self):
        g, ch, i, owner = setup(f"nidc:apply:{OWNER}")
        with self.assertRaises(ops.Refuse):
            await ops.do_decide(Interaction(g, g.add_member(OTHER, [ops.R[6]]), ch), "accept")
        with self.assertRaises(ops.Refuse):
            await ops.do_decide(Interaction(g, owner, ch), "accept")
        ranked = g.add_member(OTHER, [ops.R[1]])
        ch_ranked = g.add_channel(
            Channel(g, 11, "apply-2", f"nidc:apply:{OTHER}", overwrites=[ranked])
        )
        with self.assertRaises(ops.Refuse):
            await ops.do_decide(Interaction(g, i.user, ch_ranked), "accept")
        self.assertNotIn(ops.RECRUIT, ranked.role_ids)

    async def test_decline_persists_without_role(self):
        _, ch, i, owner = setup(f"nidc:apply:{OWNER}")
        await ops.do_decide(i, "decline")
        self.assertEqual(ops.parse_topic(ch.topic).decision, "decline")
        self.assertNotIn(ops.RECRUIT, owner.role_ids)

    async def test_blocked_dm_still_decides(self):
        _, _, i, owner = setup(f"nidc:apply:{OWNER}")
        owner.dm_error = TimeoutError()
        await ops.do_decide(i, "accept")
        self.assertIn(ops.RECRUIT, owner.role_ids)
        self.assertEqual(i.edits[-1], "Approved and Recruit granted. No DM delivered.")

    async def test_missing_recruit_config_refuses(self):
        _, ch, i, owner = setup(f"nidc:apply:{OWNER}")
        original = ops.RECRUIT
        ops.RECRUIT = None
        try:
            with self.assertRaises(ops.Refuse):
                await ops.do_decide(i, "accept")
        finally:
            ops.RECRUIT = original
        self.assertNotIn(118, owner.role_ids)
        self.assertIsNone(ops.parse_topic(ch.topic).decision)

    async def test_recruit_role_must_be_permission_neutral(self):
        g, ch, i, owner = setup(f"nidc:apply:{OWNER}")
        g.roles[ops.RECRUIT].permissions = d.Permissions(send_messages=True)
        with self.assertRaises(ops.Refuse):
            await ops.do_decide(i, "accept")
        self.assertNotIn(ops.RECRUIT, owner.role_ids)
        self.assertIsNone(ops.parse_topic(ch.topic).decision)

    async def test_already_holding_recruit_refuses(self):
        _, ch, i, owner = setup(f"nidc:apply:{OWNER}")
        owner.role_ids.add(ops.RECRUIT)
        with self.assertRaises(ops.Refuse):
            await ops.do_decide(i, "accept")
        self.assertIsNone(ops.parse_topic(ch.topic).decision)
        self.assertEqual(owner.role_log, [])


class Transcripts(unittest.IsolatedAsyncioTestCase):
    def test_bounded_and_labelled(self):
        many = [msg("x" * 500, attachments=("https://cdn.example/a.png",))] * 1000
        text = ops.transcript_text("apply-1", "apply", OWNER, many)
        self.assertLessEqual(len(text.encode("utf8")), ops.MAX_BYTES)
        self.assertIn("not a permanent backup", text)
        self.assertIn("https://cdn.example/a.png", text)
        self.assertIn("[2026-01-02 03:04:05 UTC]", text)
        self.assertIn(f"user{OWNER} ({OWNER})", text)
        self.assertIn("truncated", text)

    def test_empty(self):
        text = ops.transcript_text("apply-1", "apply", OWNER, [])
        self.assertIn("(no messages)", text)

    def test_small_limit_is_strict(self):
        original = ops.MAX_BYTES
        ops.MAX_BYTES = 1200
        try:
            text = ops.transcript_text(
                "apply-1", "apply", OWNER, [msg("y" * 300)] * 50
            )
        finally:
            ops.MAX_BYTES = original
        self.assertLessEqual(len(text.encode("utf8")), 1200)

    async def test_auth_and_ephemeral_file(self):
        g, ch, i, owner = setup(f"nidc:apply:{OWNER}")
        ch.messages = [msg("secret body")]
        await ops.do_transcript(i)
        sent = i.followup.sent[-1]
        self.assertTrue(sent["ephemeral"])
        self.assertFalse(sent["file"].fp.closed)
        self.assertTrue(sent["file"].filename.endswith(".txt"))
        body = sent["file"].fp.read().decode("utf8")
        self.assertIn("secret body", body)
        self.assertIn(f"({OWNER})", body)
        self.assertNotIn("secret body", sent["content"])
        self.assertEqual(ch.sent, [])
        self.assertEqual(g.log.sent, [])

        with self.assertRaises(ops.Refuse):
            await ops.do_transcript(Interaction(g, owner, ch))
        with self.assertRaises(ops.Refuse):
            await ops.do_transcript(Interaction(g, g.add_member(OTHER, [ops.R[6]]), ch))


class CertificationFlow(unittest.IsolatedAsyncioTestCase):
    async def test_ic_and_staff_can_schedule_with_receipt(self):
        g, ch, i, owner = setup(f"nidc:certify:{OWNER}", name="certify-1")
        when = ts()
        await ops.do_schedule(i, when)
        self.assertEqual(
            ops.parse_topic(ch.topic).schedule,
            int(datetime.strptime(when, "%Y-%m-%d %H:%M").replace(tzinfo=UTC).timestamp()),
        )
        self.assertIn("scheduled", i.edits[-1].lower())
        self.assertEqual(len(owner.dms), 1)

        ic = g.add_member(OTHER, [ops.IC])
        ch2 = g.add_channel(Channel(g, 12, "certify-2", f"nidc:certify:{OWNER}"))
        i2 = Interaction(g, ic, ch2)
        await ops.do_schedule(i2, ts())
        self.assertIsNotNone(ops.parse_topic(ch2.topic).schedule)
        self.assertNotIn(ops.EC, ic.role_ids)

    async def test_schedule_refusals(self):
        g, ch, _, _ = setup(f"nidc:certify:{OWNER}", name="certify-1")
        for who, when in [
            (g.add_member(OTHER, [ops.R[6]]), ts()),
            (g.add_member(OTHER + 1, [ops.R[7]]), "bad"),
            (g.add_member(OTHER + 2, [ops.R[7]]), "2000-01-01 00:00"),
        ]:
            with self.assertRaises(ops.Refuse):
                await ops.do_schedule(Interaction(g, who, ch), when)
        self.assertIsNone(ops.parse_topic(ch.topic).schedule)
        with self.assertRaises(ops.Refuse):
            await ops.do_schedule(Interaction(g, g.add_member(OTHER + 3, [ops.R[7]]), g.add_channel(Channel(g, 13, "apply-9", f"nidc:apply:{OWNER}"))), ts())

    async def test_request_only_for_grantable_known_code(self):
        _, _, i, _ = setup(f"nidc:contract:{OWNER}", name="contract-1")
        with self.assertRaises(ops.Refuse):
            await ops.do_request_cert(i, "nope", "please")
        with self.assertRaises(ops.Refuse):
            await ops.do_request_cert(i, "EC", "please")


class Buttons(unittest.IsolatedAsyncioTestCase):
    async def test_persistent_view_and_callback_auth(self):
        view = ops.DecisionView()
        self.assertIsNone(view.timeout)
        ids = {b.custom_id for b in view.children}
        self.assertEqual(ids, {"nidc:apply:accept", "nidc:apply:decline"})

        _, _, i, owner = setup(f"nidc:apply:{OWNER}")
        btn = next(b for b in ops.DecisionView().children if b.custom_id.endswith("accept"))
        await btn.callback(i)
        self.assertIn(ops.RECRUIT, owner.role_ids)

        g2, ch2, _, owner2 = setup(f"nidc:apply:{OWNER}", name="apply-2")
        junior = g2.add_member(OTHER, [ops.R[6]])
        i2 = Interaction(g2, junior, ch2)
        await btn.callback(i2)
        self.assertNotIn(ops.RECRUIT, owner2.role_ids)
        self.assertIn("R-07+", i2.edits[-1])


class CloseCompatibility(unittest.IsolatedAsyncioTestCase):
    async def test_close_claimed_ticket(self):
        g, ch, i, _ = setup(f"nidc:apply:{OWNER}:claim:{STAFF}:decision:accept")
        await ops.do_close(i)
        t = ops.parse_topic(ch.topic)
        self.assertTrue(t.closed)
        self.assertEqual(t.claim, STAFF)
        self.assertEqual(t.decision, "accept")
        self.assertEqual(ch.name, "closed-apply-1")
        self.assertNotIn(OWNER, {x.id for x in ch.overwrites})
        self.assertIn("Archived", i.edits[-1])
        self.assertEqual(len(g.members[OWNER].dms), 1)


class IntakePanels(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._old_limit = ops.INTAKE_LIMIT
        ops.INTAKE_LIMIT = ops.Bucket(3, 60, max_users=8)

    def tearDown(self):
        ops.INTAKE_LIMIT = self._old_limit

    def test_panel_factory(self):
        expected = {
            "apply": "nidc:intake:apply",
            "contract": "nidc:intake:contract",
            "report": "nidc:intake:report",
            "certify": "nidc:intake:certify",
        }
        for kind, custom_id in expected.items():
            view = ops.panel(kind)
            self.assertIsNone(view.timeout)
            self.assertTrue(view.is_persistent())
            buttons = list(view.children)
            self.assertEqual(len(buttons), 1)
            self.assertEqual(buttons[0].custom_id, custom_id)
            self.assertIsNotNone(buttons[0].emoji)
            self.assertTrue(ops.PANEL_COPY[kind])
        with self.assertRaises(ops.Refuse):
            ops.panel("roles")

    async def test_button_opens_panel_and_rate_limits(self):
        g, ch, _, owner = setup(f"nidc:apply:{OWNER}")
        btn = next(iter(ops.panel("apply").children))
        for _ in range(3):
            i = Interaction(g, owner, ch)
            await btn.callback(i)
            self.assertIsInstance(i.response.modal, ops.ApplyModal)
        i = Interaction(g, owner, ch)
        await btn.callback(i)
        self.assertIsNone(i.response.modal)
        self.assertIn("wait", (i.response.message or "").lower())

    async def test_button_refuses_wrong_guild(self):
        g, ch, _, owner = setup(f"nidc:apply:{OWNER}")
        btn = next(iter(ops.panel("contract").children))
        i = Interaction(g, owner, ch)
        i.guild_id = ops.G + 1
        await btn.callback(i)
        self.assertIsNone(i.response.modal)
        self.assertIn("server", (i.response.message or "").lower())

    async def test_play_preference_question(self):
        form=ops.ApplyModal(playstyle="Both")
        self.assertIn("roleplay",form.playstyle.label)
        self.assertTrue(form.playstyle.required)
        g,ch,_,owner=setup(f"nidc:apply:{OWNER}")
        i=Interaction(g,owner,ch)
        form=ops.ApplyModal(interest="Medical",playstyle="Both")
        with patch.object(ops,"ticket",new=AsyncMock()) as ticket:
            await form.on_submit(i)
        self.assertIn("Play preference: Both",ticket.await_args.args[2])

    async def test_application_copy(self):
        modal=ops.ApplyModal()
        self.assertIn("RSI",modal.interest.label)
        self.assertIn("feedback",modal.interest.placeholder)
        self.assertIn("microphone",modal.availability.placeholder)
        self.assertLessEqual(len(modal.interest.placeholder),100)
        self.assertLessEqual(len(modal.availability.placeholder),100)
        self.assertEqual(modal.availability.style,ops.d.TextStyle.paragraph)

    async def test_apply_modal_submits_private_ticket(self):
        g, ch, _, owner = setup(f"nidc:apply:{OWNER}")
        i = Interaction(g, owner, ch)
        modal = ops.ApplyModal(interest="Trading and escort", availability="Weekends UTC")
        with patch.object(ops, "ticket", new=AsyncMock()) as ticket:
            await modal.on_submit(i)
        ticket.assert_awaited_once()
        args = ticket.await_args.args
        self.assertEqual(args[1], "apply")
        self.assertIn("Trading and escort", args[2])
        self.assertIn("Weekends UTC", args[2])
        self.assertTrue(i.response.defer_kwargs["ephemeral"])
        self.assertEqual(ch.sent, [])

    async def test_modal_rejects_wrong_guild_and_missing_member(self):
        g, ch, _, owner = setup(f"nidc:apply:{OWNER}")
        modal = ops.ApplyModal(interest="x", availability="y")
        i = Interaction(g, owner, ch)
        i.guild_id = ops.G + 1
        with patch.object(ops, "ticket", new=AsyncMock()) as ticket:
            await modal.on_submit(i)
        ticket.assert_not_awaited()
        self.assertIn("server", (i.response.message or "").lower())

        g.fetch_member = AsyncMock(side_effect=TimeoutError())
        i = Interaction(g, owner, ch)
        with patch.object(ops, "ticket", new=AsyncMock()) as ticket:
            await modal.on_submit(i)
        ticket.assert_not_awaited()
        self.assertIn("membership", (i.response.message or "").lower())

    async def test_contract_modal_validates_service(self):
        g, ch, _, owner = setup(f"nidc:contract:{OWNER}", name="contract-1")
        modal = ops.ContractModal(service="Combat", brief="Escort a hauler")
        i = Interaction(g, owner, ch)
        with patch.object(ops, "ticket", new=AsyncMock()) as ticket:
            await modal.on_submit(i)
        args = ticket.await_args.args
        self.assertEqual(args[1], "contract")
        self.assertEqual(args[2], "combat • Escort a hauler")

        bad = ops.ContractModal(service="pizza", brief="Nope")
        i = Interaction(g, owner, ch)
        with patch.object(ops, "ticket", new=AsyncMock()) as ticket:
            await bad.on_submit(i)
        ticket.assert_not_awaited()
        self.assertIn("escort", (i.edits[-1] or "").lower())

    async def test_report_modal_warns_and_submits_privately(self):
        g, ch, _, owner = setup(f"nidc:report:{OWNER}", name="report-1")
        modal = ops.ReportModal(details="Harassment in public chat")
        self.assertIn("Confidential", modal.title)
        labels = " ".join(
            getattr(getattr(x, "_underlying", x), "label", "") for x in modal.children
        )
        self.assertIn("R-08+", labels)
        i = Interaction(g, owner, ch)
        with patch.object(ops, "ticket", new=AsyncMock()) as ticket:
            await modal.on_submit(i)
        ticket.assert_awaited_once()
        self.assertEqual(ticket.await_args.args[1], "report")
        self.assertEqual(ch.sent, [])

    async def test_certification_modal_validates_code(self):
        g, ch, _, owner = setup(f"nidc:certify:{OWNER}", name="certify-1")
        modal = ops.CertificationModal(code="BCT", details="Tuesday evening")
        i = Interaction(g, owner, ch)
        with patch.object(ops, "ticket", new=AsyncMock()) as ticket:
            await modal.on_submit(i)
        args = ticket.await_args.args
        self.assertEqual(args[1], "certify")
        self.assertIn("BCT", args[2])

        bad = ops.CertificationModal(code="NOPE", details="")
        i = Interaction(g, owner, ch)
        with patch.object(ops, "ticket", new=AsyncMock()) as ticket:
            await bad.on_submit(i)
        ticket.assert_not_awaited()
        self.assertIn("valid qualification", (i.edits[-1] or "").lower())

    async def test_modal_replies_never_edit_the_public_panel(self):
        # Without thinking=True Discord treats the panel message as the original
        # response, so replies would overwrite it for everyone.
        for modal in (
            ops.ApplyModal(interest="x", playstyle="Both"),
            ops.ContractModal(service="combat", brief="x"),
            ops.ReportModal(details="x"),
            ops.CertificationModal(code="BCT"),
        ):
            g, ch, _, owner = setup("")
            i = Interaction(g, owner, ch)
            with patch.object(ops, "ticket", new=AsyncMock()):
                await modal.on_submit(i)
            self.assertEqual(
                i.response.defer_kwargs, {"ephemeral": True, "thinking": True}
            )

    async def test_ticket_opens_when_guild_has_unsupported_channel_type(self):
        g, ch, _, owner = setup("")
        g.text_channels = []
        # discord.py rejects the whole listing if any channel type is unknown.
        g.fetch_channels = AsyncMock(side_effect=ops.d.InvalidData("type 20"))
        g.create_text_channel = AsyncMock(side_effect=RuntimeError("reached create"))
        i = Interaction(g, owner, ch)
        i.id = 88
        with patch.object(ops, "ticket_acl", return_value={}):
            with self.assertRaisesRegex(RuntimeError, "reached create"):
                await ops.ticket(i, "apply", "x")

    async def test_ticket_reuses_existing_open_room(self):
        g, ch, _, owner = setup("")
        room = Channel(g, 77, "apply-77", f"nidc:apply:{OWNER}")
        g.text_channels = [room]
        g.fetch_channels = AsyncMock(side_effect=ops.d.InvalidData("type 20"))
        g.create_text_channel = AsyncMock()
        i = Interaction(g, owner, ch)
        await ops.ticket(i, "apply", "x")
        g.create_text_channel.assert_not_awaited()
        self.assertIn(room.mention, i.edits[-1])

    def test_rate_bucket_is_bounded_per_user(self):
        b = ops.Bucket(2, 10, max_users=2)
        self.assertTrue(b.allow("a", 0))
        self.assertTrue(b.allow("a", 1))
        self.assertFalse(b.allow("a", 2))
        self.assertTrue(b.allow("a", 12))
        self.assertTrue(b.allow("b", 0))
        self.assertTrue(b.allow("c", 0))
        self.assertLessEqual(len(b.hits), 2)


if __name__ == "__main__":
    unittest.main()
